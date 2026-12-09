import os
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

from longniang_pcr.judge.judge import Judge
from longniang_pcr.maze import depart, team
from longniang_pcr.maze.eyes import Eyes, Joined, ListCard, TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, RunState
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.imgio import imread
from longniang_pcr.ops.names import NameBook
from longniang_pcr.ops.vision.pages import PageBook


TARGET = [101301, 102201, 106001, 112001, 133801]
UID = 120901
REAL = os.environ.get("LNPCR_BOSS_REPLAY_LOCAL")
BOX = (10, 20, 30, 40)


def context(target):
    r = Mock(hands=None, hand_asks=[], last_action_shot="previous.png")
    r.tap.return_value = "tapped"
    c = NS(state=RunState(area=4, col=22, fight=Fight(kind="normal", teams=[target])), r=r,
           eyes=Mock(), log=Mock(), services={}, opts=RunOptions(), judge=Mock())
    c.eyes.names.name.side_effect = str
    c.log.shot.return_value = "conflict.png"
    return c


class TeamIdentityTest(unittest.TestCase):
    def test_join_records_unowned_unit_before_precomputing(self):
        ctx = context(TARGET)
        vision = Eyes(Mock(), Mock(), NameBook({}), {}, account_units={102201, 104401})
        self.assertFalse(vision.unowned(None))
        self.assertFalse(Eyes(Mock(), Mock(), NameBook({}), {}).unowned(UID))
        ctx.eyes.unowned.side_effect = vision.unowned
        ctx.eyes.joined.return_value = [Joined(102201), Joined(104401), Joined(UID)]
        simulation = NS(start_coins=5000, difficulty=5, priors=None)

        def observe_precompute(state, **_):
            self.assertEqual(state.roster, [102201, 104401, UID])
            battle = Judge.situation(simulation, state).battle(770511101, tuple(state.roster), 1)
            self.assertEqual(battle.borrowed, (UID,))

        ctx.judge.precompute.side_effect = observe_precompute
        seen = NS(img=object(), res=NS(name="角色加入"))
        with patch.object(depart, "tap_key", return_value="tapped"):
            depart.on_join(ctx, seen)
            depart.on_join(ctx, seen)  # 重读加入画面时不重复登记借人。
        self.assertEqual(ctx.state.borrowed, [UID])
        self.assertEqual(ctx.log.event.call_args.kwargs["borrowed"], [UID])

    def test_two_equally_matching_versions_wait_for_disambiguation(self):
        v = Eyes(Mock(), Mock(), NameBook({}), {})
        fp = np.ones((16, 17, 3), dtype=np.float32)
        fp /= np.linalg.norm(fp)
        borrowed, _ = v._cid(fp, True, UID, set(), dual=True)
        own, _ = v._cid(fp, False, UID, set(), dual=True)
        self.assertNotEqual(borrowed, own)
        unknown, ambiguous = v._cid(fp, False, UID, set())
        self.assertTrue(ambiguous)
        self.assertIsNone(v._seen_lent[unknown])
        c = context([UID])
        ts = TeamScreen(tab="all", cards=[ListCard(unknown, UID, False, False, BOX, 0, None,
                                                 identity_ambiguous=True)])
        ed = team.Edit(0, phase="apply", pool=[("all", 0, borrowed, UID)], tabs=["all"], queue=[("add", borrowed)],
                       borrow_known={borrowed}, lent={borrowed})
        self.assertFalse(team._apply(c, NS(img=object()), ts, ed))
        c.r.tap.assert_not_called()
        c.r.swipe.assert_not_called()
        ts.cards = [ListCard(borrowed, UID, False, False, BOX, 0, True)]
        self.assertFalse(team._apply(c, NS(img=object()), ts, ed))
        self.assertEqual(c.r.tap.call_args.args[1], BOX)

    def test_dual_card_joins_the_current_member_only(self):
        c = context([UID])
        view = TeamScreen(tab="all", one_screen=True, members=[BOX], member_units=[UID], member_lent=[True],
                          cards=[ListCard(2, UID, False, False, (1, 2, 3, 4), 0, False),
                                 ListCard(7, UID, True, False, (4, 5, 6, 7), 0, None)])
        ed = team.Edit(0, phase="scan")
        seen = NS(img=object())
        self.assertTrue(team._scan(c, seen, view, ed))
        team._plan(c, seen, view, ed)
        self.assertEqual(ed.lent, {7})
        self.assertEqual(c.state.borrowed, [])
        self.assertEqual(ed.queue, [("drop", 7), ("add", 2)])
        team._apply(c, seen, view, ed)
        self.assertEqual(c.r.tap.call_args.args[1], BOX)

    def test_identity_conflicts_and_unknown_never_click_and_report_distinct_evidence(self):
        for unit, lent, reason in ((UID + 1, False, "unit_conflict"), (UID, True, "borrow_conflict"),
                                    (UID, None, "identity_unknown")):
            with self.subTest(reason=reason):
                c = context([UID])
                seen = NS(img=object())
                ed = team.Edit(0, phase="apply", pool=[("all", 0, 4, UID)], tabs=["all"], queue=[("add", 4)],
                               borrow_known={4})
                ts = TeamScreen(tab="all", cards=[ListCard(4, unit, False, False, BOX, 0, lent)])
                self.assertFalse(team._apply(c, seen, ts, ed))
                c.r.tap.assert_not_called()
                args, data = c.log.event.call_args
                self.assertEqual(args[0], "team_identity_conflict")
                self.assertEqual((data["failure"], data["expected_unit"], data["list_card"]["borrowed"]), (reason, UID, lent))
                self.assertEqual((data["shot"], data["previous_action_shot"]), ("shots/conflict.png", "shots/previous.png"))
                c.services["team_reopens"] = 1
                for _ in range(team.CHECK_WAITS - 1):
                    self.assertFalse(team._apply(c, seen, ts, ed))
                with self.assertRaises(team.EditStuck):
                    team._apply(c, seen, ts, ed)
                self.assertEqual(c.log.event.call_args.kwargs["next_action"], "halt")
                c.r.tap.assert_not_called()


@unittest.skipUnless(REAL, "需要本机的编组截图")
class RealTeamIdentityReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(REAL).resolve()
        cls.root = root
        cls.folder = root / "logs/laps/20261209-071006_04_maze"
        cls.vision = Eyes(PageBook(root / "assets/pages"),
                          FaceBook(root / "data/learned/faces.json", seed=root / "data/faces.json"), NameBook({}), {})

    def view(self, prefix):
        return self.read(self.folder, prefix)

    def read(self, folder, prefix):
        shot = next((folder / "shots").glob(prefix + "*"), None)
        if shot is None:
            self.skipTest(f"回放截图已轮转：{folder.name}/{prefix}")
        seen = NS(img=imread(shot), page="dlg_team")
        return seen, self.vision.team(seen.img)

    def test_both_original_failure_frames_emit_correct_first_drop_and_complete_on_controlled_frames(self):
        for prefix in ("0074", "0077"):
            with self.subTest(shot=prefix):
                self.vision.team_reset()
                if prefix == "0077":
                    self.view("0027")  # Reentered list can number cards in a different order.
                seen, ts = self.view(prefix)
                c = context(TARGET)
                ed = team.Edit(0, phase="scan")
                self.assertTrue(team._scan(c, seen, ts, ed))
                team._plan(c, seen, ts, ed)
                self.assertIn(UID, c.state.borrowed)
                self.assertFalse(team._apply(c, seen, ts, ed))
                first = ts.member_units.index(UID)
                self.assertEqual(c.r.tap.call_args.args[1], ts.members[first])
                self.assertEqual(c.r.tap.call_args.args[2], f"下场：{UID}")
                cards = {card.cid: card for card in ts.cards}
                members = {u: (box, lent) for u, box, lent in zip(ts.member_units, ts.members, ts.member_lent) if u}
                for _ in range(12):
                    act, cid = ed.pending
                    card = cards[cid]
                    adding = act == "add"
                    if adding:
                        members[card.unit] = ((card.unit, 600, 10, 10), False)
                    else:
                        del members[card.unit]
                    cards[cid] = replace(card, selected=adding, borrowed=card.unit == UID)
                    following = TeamScreen(tab="all", one_screen=True, members=[m[0] for m in members.values()],
                                           member_units=list(members), member_lent=[m[1] for m in members.values()],
                                           cards=list(cards.values()))
                    if team._apply(c, seen, following, ed):
                        break
                self.assertEqual((ed.phase, set(members)), ("done", set(TARGET)))
                self.assertEqual(c.r.tap.call_count, 6)

    def test_badge_visibility_changes_across_original_sequence(self):
        self.vision.team_reset()
        got = [self.view(prefix)[1] for prefix in ("0027", "0030", "0047", "0051")]
        cards = [next(c for c in ts.cards if c.unit == UID) for ts in got]
        self.assertTrue(cards[0].borrowed)
        self.assertIs(cards[1].borrowed_read, False)
        self.assertTrue(cards[1].borrowed)
        self.assertTrue(cards[2].borrowed)
        self.assertTrue(cards[3].selected)
        self.assertIsNone(got[3].member_lent[got[3].member_units.index(UID)])
        self.assertTrue(cards[3].borrowed)

    def test_opening_unowned_card_first_add_and_team_confirmation(self):
        folder = self.root / "logs/laps/20261209-224709_01_maze"
        trio = [102201, 104401, UID]
        # 原局账号库中另两人自有，120901 缺席。基线只保留画面证据。
        for owned in (None, {102201, 104401}):
            with self.subTest(has_account_library=owned is not None), patch.object(self.vision, "account_units", owned):
                self.vision.team_reset()
                seen, before = self.read(folder, "0023")
                card = next(c for c in before.cards if c.unit == UID)
                self.assertIs(card.borrowed_read, False)
                self.assertIs(card.borrowed, owned is not None)
                ctx = context(trio)
                ed = team.Edit(0, phase="scan")
                self.assertTrue(team._scan(ctx, seen, before, ed))
                team._plan(ctx, seen, before, ed)
                self.assertEqual(ctx.state.borrowed, [UID] if owned is not None else [])
                self.assertFalse(team._apply(ctx, seen, before, ed))
                self.assertEqual(ctx.r.tap.call_args.args[1:3], (card.tap_box, f"上场：{UID}"))

                first_seen, after = self.read(folder, "0024")
                hidden_seen, hidden = self.read(folder, "0025")
                slot = hidden.member_units.index(UID)
                self.assertIs(hidden.member_lent_read[slot], False)
                self.assertIs(hidden.member_lent[slot], True if owned is not None else None)
                if owned is None:
                    self.assertFalse(team._check_pending(ctx, first_seen, after, ed))
                    self.assertFalse(team._check_pending(ctx, hidden_seen, hidden, ed))
                    self.assertEqual(ed.pending, ("add", card.cid))
                    continue

                self.assertTrue(team._check_pending(ctx, hidden_seen, hidden, ed))
                self.assertFalse(team._apply(ctx, hidden_seen, hidden, ed))
                for prefix in ("0031", "0032"):
                    seen, view = self.read(folder, prefix)
                    done = team._apply(ctx, seen, view, ed)
                self.assertTrue(done)
                self.assertEqual(set(view.member_units) - {None}, set(trio))
                self.assertEqual(ctx.r.tap.call_count, 3)

        with patch.object(self.vision, "account_units", set(trio)):
            self.vision.team_reset()
            _, explicit_badge = self.read(folder, "0029")
            self.assertTrue(next(c for c in explicit_badge.cards if c.unit == UID).borrowed)

    def test_unowned_card_keeps_its_identity_when_planning_second_boss_team(self):
        folder = self.root / "logs/laps/20261209-224709_01_maze"
        unit = 115501
        for owned in (None, {102201, 104401}):
            with self.subTest(has_account_library=owned is not None), patch.object(self.vision, "account_units", owned):
                self.vision.team_reset()
                seen, first = self.read(folder, "0260")
                card = next(c for c in first.cards if c.unit == unit)
                self.assertIs(card.borrowed_read, False)
                ctx = context([])
                ed = team.Edit(1, phase="scan", tabs=["wind"])
                team._scan(ctx, seen, first, ed)
                ctx.services["boss_roster"] = ed
                self.read(folder, "0264")  # 原图在换队前露出蓝色徽标。
                seen, second = self.read(folder, "0268")
                next_card = next(c for c in second.cards if c.unit == unit)
                self.assertEqual((second.boss_tab, next_card.cid), (2, card.cid))
                self.assertTrue(next_card.borrowed)
                next_edit, _ = team._edit(ctx, 2)
                self.assertEqual(team._observe_lending(ctx, seen, second, next_edit, [next_card]), owned is not None)

    def test_real_badge_then_level_drives_list_add_and_member_drop(self):
        self.vision.team_reset()
        folder = self.root / "logs/laps/20261209-211851_01_maze"
        badge_seen, badge = self.read(folder, "0035_dlg_team")
        seen, level = self.read(folder, "0038_dlg_team")
        blue = next(c for c in badge.cards if c.unit == UID)
        card = next(c for c in level.cards if c.unit == UID)
        self.assertIs(blue.borrowed_read, True)
        self.assertIs(card.borrowed_read, False)
        self.assertEqual(card.cid, blue.cid)
        self.assertIs(card.borrowed, True)
        members = [u for u in level.member_units if u is not None]
        ctx = context(members + [UID])
        edit = team.Edit(0, phase="scan")
        self.assertTrue(team._scan(ctx, badge_seen, badge, edit))
        team._plan(ctx, seen, level, edit)
        self.assertIn(UID, ctx.state.borrowed)
        self.assertEqual(edit.queue, [("add", card.cid)])
        self.assertFalse(team._apply(ctx, seen, level, edit))
        self.assertEqual((ctx.r.tap.call_args.args[1], ctx.r.tap.call_args.args[2]), (card.tap_box, f"上场：{UID}"))
        slot = level.members.index(None)
        added = replace(level, members=list(level.members), member_units=list(level.member_units),
                        member_lent=list(level.member_lent),
                        cards=[replace(c, selected=True) if c.cid == card.cid else c for c in level.cards])
        added.members[slot], added.member_units[slot], added.member_lent[slot] = BOX, UID, None
        self.assertTrue(team._apply(ctx, seen, added, edit))
        ctx.state.fight.teams = [members]
        edit.phase = "plan"
        team._plan(ctx, seen, added, edit)
        self.assertEqual(edit.queue, [("drop", card.cid)])
        self.assertFalse(team._apply(ctx, seen, added, edit))
        self.assertEqual((ctx.r.tap.call_args.args[1], ctx.r.tap.call_args.args[2]), (BOX, f"下场：{UID}"))
        self.assertTrue(team._apply(ctx, seen, level, edit))

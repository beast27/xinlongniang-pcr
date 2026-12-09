import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

from longniang_pcr.judge import TeamAnswer
from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import Eyes, ListCard, TeamScreen, _selected_cards
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, Hud, INSIDE, RunState
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.imgio import imread
from longniang_pcr.ops.names import NameBook
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.vision.cards import Card
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.sim.gamedata import GameData


QUEST = 770531901
BOX = (1, 2, 3, 4)
SEEN = NS(img=object(), page="dlg_team")
LOCAL = os.environ.get("LNPCR_BOSS_REPLAY_LOCAL")


def context(roster, lineup, *, borrowed=()):
    state = RunState(area=5, col=7, stage=INSIDE, roster=roster[:], roster_hands=0,
                     borrowed=list(borrowed), hud=Hud(chars=len(roster)),
                     fight=Fight(kind="boss", quest=QUEST, teams=[lineup], plan_roster=tuple(roster),
                                 plan_borrowed=tuple(borrowed), sims=0, predicted={"seconds": 55.55, "seeds": 5}))
    ctx = NS(state=state, r=Mock(hands=None, hand_asks=[]), log=Mock(), eyes=Mock(), judge=Mock(),
             opts=RunOptions(), services={})
    ctx.r.tap.return_value = "tapped"
    ctx.eyes.names.name.side_effect = str
    ctx.eyes.tab_box.side_effect = lambda name, _boss: (name, 0, 0, 0)
    ctx.log.shot.return_value = "conflict.png"
    return ctx


class BossRosterTest(unittest.TestCase):
    def test_explicit_owner_and_unreadable_team_tag(self):
        screen = TeamScreen(boss_tab=1, member_units=[101])
        unknown = Card(1, 2, selected=True, busy=True)
        current = replace(unknown, selected=False, team_number=1)
        other = replace(unknown, team_number=2)
        self.assertEqual(_selected_cards([current, other], [101, 102], screen), [True, False])
        self.assertEqual(_selected_cards([unknown, other], [101, 101], screen), [True, False])
        self.assertEqual(_selected_cards([unknown, unknown], [101, 101], screen), [False, False])
        self.assertEqual(_selected_cards([unknown], [102], screen), [False])

    def test_ambiguous_drop_rechecks_attribute_then_confirms_current_team_card(self):
        ctx = context([101], [101])
        ed = team.Edit(1, phase="apply", tabs=["fire"], pool=[("fire", 0, 3, 101)], queue=[("drop", 3)], borrow_known={3})
        unclear = ListCard(3, 101, False, False, BOX, 100, team_unresolved=True)
        view = TeamScreen(boss_tab=1, tab="dark", members=[BOX], member_units=[101], member_lent=[False], cards=[unclear])
        self.assertFalse(team._apply(ctx, SEEN, view, ed))
        self.assertEqual(ctx.r.tap.call_args.args[1], ("fire", 0, 0, 0))
        self.assertEqual(ctx.log.event.call_args.kwargs["next_action"], "verify_attribute_tab")
        other = replace(unclear, busy=True, team_unresolved=False, team_number=2)
        view = replace(view, tab="fire", cards=[other])
        self.assertFalse(team._apply(ctx, SEEN, view, ed))
        self.assertEqual(ctx.r.tap.call_count, 1)
        current = replace(other, selected=True, busy=False, team_number=1)
        self.assertFalse(team._apply(ctx, SEEN, replace(view, cards=[current]), ed))
        self.assertEqual(ctx.r.tap.call_args.args[1:3], (BOX, "下场：101"))
        empty = replace(view, members=[], member_units=[], member_lent=[])
        self.assertFalse(team._check_pending(ctx, SEEN, empty, ed))  # 画面仍显示这张卡属于别队。
        empty.cards = [replace(current, team_number=None, selected=False)]
        self.assertTrue(team._apply(ctx, SEEN, empty, ed))
        self.assertEqual(ctx.r.tap.call_count, 2)

    def incomplete(self):
        roster = list(range(1, 54))
        ctx = context(roster, roster[:5], borrowed=[20, 49])
        ctx.judge.gd.units = {u: NS(talent=1 if u <= 48 else 2) for u in roster}
        ed = team.Edit(1, phase="plan", tabs=team.ATTR_TABS, rescan=True,
                       pool=[("fire", u - 1, u, u) for u in roster[:48]] +
                            [("water", u - 49, u, None) for u in roster[48:]],
                       borrow_known=set(roster[:48]), lent={20})
        team._plan(ctx, SEEN, TeamScreen(boss_tab=1, tab="dark"), ed)
        self.assertEqual(ed.roster_review, ["water"])
        self.assertEqual(ctx.r.tap.call_args.args[1], ("water", 0, 0, 0))
        self.assertEqual(ctx.state.roster, roster)
        self.assertEqual(ctx.state.borrowed, [20, 49])
        self.assertEqual(ctx.state.fight.teams, [roster[:5]])
        ctx.judge.team.assert_not_called()
        return ctx, ed, roster

    def test_only_rechecks_missing_five_and_keeps_precomputed_plan(self):
        ctx, ed, roster = self.incomplete()
        view = TeamScreen(boss_tab=1, tab="water", cards=[ListCard(u, u, False, False, BOX, 100, u == 49) for u in roster[48:]])
        self.assertTrue(team._scan(ctx, SEEN, view, ed))
        team._plan(ctx, SEEN, view, ed)
        self.assertEqual((ctx.state.roster, ctx.state.borrowed, ctx.state.unknown_joins), (roster, [20, 49], 0))
        self.assertEqual(ctx.state.fight.predicted, {"seconds": 55.55, "seeds": 5})
        self.assertEqual(ctx.state.fight.teams, [roster[:5]])
        self.assertEqual(ed.queue, [("add", u) for u in roster[:5]])
        ctx.judge.team.assert_not_called()

    def test_still_incomplete_keeps_roster_and_stops_before_clicking_members(self):
        ctx, ed, roster = self.incomplete()
        view = TeamScreen(boss_tab=1, tab="water", cards=[ListCard(49, None, False, False, BOX, 100, None)])
        self.assertTrue(team._scan(ctx, SEEN, view, ed))
        with self.assertRaises(Halt):
            team._plan(ctx, SEEN, view, ed)
        self.assertEqual(ctx.state.roster, roster)
        self.assertEqual(ctx.state.fight.teams, [roster[:5]])
        self.assertEqual(ctx.r.tap.call_count, 1)
        self.assertEqual(ctx.log.event.call_args.kwargs["why"], "final_roster_unresolved")
        ctx.judge.team.assert_not_called()

    def test_rechecks_judge_after_confirmed_roster_change(self):
        ctx, ed, roster = self.incomplete()
        ctx.judge.team.return_value = TeamAnswer([roster[:5]])
        cards = [ListCard(u, u, False, False, BOX, 100, u == 49) for u in [49, 50, 51, 52, 54]]
        view = TeamScreen(boss_tab=1, tab="water", cards=cards)
        self.assertTrue(team._scan(ctx, SEEN, view, ed))
        team._plan(ctx, SEEN, view, ed)
        self.assertEqual(ctx.state.roster, roster[:-1] + [54])
        ctx.judge.team.assert_called_once()

    def test_level_text_alone_does_not_remove_previous_borrowed_identity(self):
        ctx, ed, roster = self.incomplete()
        view = TeamScreen(boss_tab=1, tab="water", cards=[ListCard(u, u, False, False, BOX, 100, False) for u in roster[48:]])
        self.assertTrue(team._scan(ctx, SEEN, view, ed))
        team._plan(ctx, SEEN, view, ed)
        self.assertEqual(ctx.state.borrowed, [20, 49])
        self.assertEqual(ctx.state.fight.teams, [roster[:5]])
        ctx.judge.team.assert_not_called()


@unittest.skipUnless(LOCAL, "需要本机 21:56 的编组原图和日志")
class RealBossRosterReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(LOCAL)
        cls.lap = cls.root / "logs/laps/20261209-212305_01_maze"
        cls.eyes = Eyes(PageBook(cls.root / "assets/pages"), FaceBook(cls.root / "data/learned/faces.json",
                        seed=cls.root / "data/faces.json"), NameBook({}), {})

    def read(self, prefix):
        file = next((self.lap / "shots").glob(f"{prefix}_*"), None)
        if file is None:
            self.skipTest(f"本机回放截图已轮转：{prefix}")
        frame = NS(img=imread(file), page="dlg_team")
        return frame, self.eyes.team(frame.img)

    def test_real_badges_are_relative_to_the_page_being_edited(self):
        self.eyes.team_reset()
        _, first = self.read("0911")
        _, second = self.read("0912")
        self.assertEqual((first.boss_tab, second.boss_tab), (1, 2))
        for number in (2, 3):
            tags = [card for card in first.cards if card.team_number == number]
            self.assertTrue(tags)
            self.assertTrue(all(card.busy and not card.selected for card in tags))
        tags = [card for card in second.cards if card.team_number == 2]
        self.assertTrue(tags)
        self.assertTrue(all(card.selected and not card.busy for card in tags))

    def test_target_scan_and_first_drop_reuse_original_five_seed_result(self):
        self.eyes.team_reset()
        events_path = self.lap / "events.jsonl"
        battles_path = self.root / "logs/battles.jsonl"
        if not events_path.is_file() or not battles_path.is_file():
            self.skipTest("本机回放日志已轮转")
        events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
        reuse = next(e for e in events if e["kind"] == "team_plan" and e.get("quest") == QUEST)
        previous = next(record for record in map(json.loads, battles_path.read_text(encoding="utf-8").splitlines())
                        if record.get("时间") == "2026-12-09 21:52:09" and record.get("关卡") == 770521401)
        roster = sorted(previous["名单"] + [u for e in events if e["kind"] == "joined" and 1744.416 < e["t"] < reuse["t"]
                                           for u in e["units"]])
        self.assertEqual(len(roster), 53)
        # 本次定向扫描只核对两队实际涉及的角色。日志没有记录其他借用角色的编号。
        ctx = context(roster, reuse["teams"][0], borrowed=[120901])
        ctx.state.fight.predicted = reuse["predicted"]
        ctx.eyes.tab_box.side_effect = self.eyes.tab_box
        ctx.judge.account.units = dict.fromkeys(roster)
        ctx.judge.gd = GameData.load(next((self.root / "data/gamedata").glob("cn_*.json")))
        _seen, entry = self.read("0925")
        ed = team.Edit(1, phase="scan")
        team._target_scan(ctx, entry, ed)
        self.assertEqual(ed.tabs, ["water", "fire", "light", "wind"])

        frames = {"water": ("0926",), "fire": ("0927", "0928"), "light": ("0933",), "wind": ("0931", "0932")}
        for index, tab in enumerate(ed.tabs):
            for prefix in frames[tab]:
                seen, view = self.read(prefix)
                self.assertEqual(view.tab, tab)
                team._scan(ctx, seen, view, ed)
                if ed.ti > index:
                    break
            self.assertEqual(ed.ti, index + 1)
        team._plan(ctx, seen, view, ed)
        self.assertEqual((ed.phase, ed.target_rechecks), ("apply", set()))
        self.assertEqual(ctx.state.roster, roster)
        self.assertEqual(ctx.state.fight.teams, reuse["teams"])
        self.assertEqual(ctx.state.fight.predicted["用时秒"], 55.55)
        self.assertEqual(ctx.state.fight.predicted["复核种子"], 5)
        ctx.judge.team.assert_not_called()
        self.assertFalse(any(call.args[0] in ("team_roster_rescan", "team_reopen") for call in ctx.log.event.call_args_list))

        dropped = 127701
        cid = next(cid for _tab, _k, cid, u in ed.pool if u == dropped)
        self.assertIn(("drop", cid), ed.queue)
        ed.queue = [("drop", cid)]  # 单独回放旧流程报错的第一下。
        seen, stop = self.read("0935")
        slot = stop.member_units.index(dropped)
        self.assertFalse(team._apply(ctx, seen, stop, ed))
        self.assertEqual(ctx.r.tap.call_args.args[1:3], (stop.members[slot], f"下场：{dropped}"))
        gone = replace(stop, members=stop.members[:], member_units=stop.member_units[:], member_lent=stop.member_lent[:])
        gone.members[slot] = gone.member_units[slot] = gone.member_lent[slot] = None
        self.assertTrue(team._apply(ctx, seen, gone, ed))

from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.ops.vision import team as vision
from longniang_pcr.ops.vision.pages import PageBook


def card(uid, col, cy=226, *, chosen=False, busy=False, read=True):
    return ListCard(uid, uid, chosen, busy,
                    (team.PICK_X0 + col * team.PICK_DX - 36, cy - 30, 72, 60),
                    cy, unit_read=uid if read else None)


class Eyes:
    def formation_sort(self, img, view):
        return "front"

    def tab_box(self, _name, _boss):
        return (1, 2, 3, 4)


class FormationOrderTest(unittest.TestCase):
    def test_sort_requires_exact_label_and_both_direction_templates(self):
        book = Mock()
        book.marks = {k: {} for k in vision.SORT_ICONS}
        img = np.full((720, 1280, 3), 246, dtype=np.uint8)
        high = "sort_icon_up"
        book.find_mark.side_effect = lambda _img, key: (.97 if key == high else .55, (1041, 104, 32, 28))
        cache = {}
        with patch.object(vision.ocr, "read_items_or_none", return_value=[("编组顺序", (0, 0, 20, 10), .99)]) as read:
            self.assertEqual(vision.formation_sort(book, img, "normal", cache), "front")
            high = "sort_icon"
            self.assertEqual(vision.formation_sort(book, img, "normal", cache), "back")
            read.assert_called_once()
        with patch.object(vision.ocr, "read_items_or_none", return_value=[("战力", (0, 0, 20, 10), .99)]):
            self.assertEqual(vision.formation_sort(book, img, "normal", {}), "other")
        with patch.object(vision.ocr, "read_items_or_none", return_value=[("编组", (0, 0, 20, 10), .99)]):
            self.assertIsNone(vision.formation_sort(book, img, "normal", {}))
        book.find_mark.side_effect = lambda _img, _key: (.97, (1041, 104, 32, 28))
        self.assertIsNone(vision.formation_sort(book, img, "normal", cache))

    def test_attributes_ties_and_both_directions(self):
        units = {i: NS(talent=t, search_area_width=w)
                 for i, t, w in [(1, 1, 10), (2, 1, 30), (3, 1, 30), (4, 1, 50), (5, 2, 30)]}
        self.assertEqual(team._rank_by_attribute([1, 2, 3, 4, 5], units, "front")["fire"], {1: 0, 4: 3})
        ranks = team._rank_by_attribute([1, 2, 3, 4, 5], units, "back")
        self.assertEqual((ranks["fire"], ranks["water"]), ({4: 0, 1: 3}, {5: 0}))
        self.assertEqual(team._rank_by_attribute([1, 8], units, "front"), {})

    def test_real_opening_normal_and_boss_frames_when_available(self):
        root = Path(__file__).resolve().parents[1]
        portable = root.parent / "xinlongniang-pcr"
        shots = portable / "logs/laps/20261211-050448_01_maze/shots"
        names = [("0014_dlg_pick3_13.jpg", "opening"), ("0024_dlg_team_23.jpg", "normal"),
                 ("0272_dlg_team_185.jpg", "boss")]
        if not all((shots / n).is_file() for n, _ in names) or not vision.ocr.available():
            self.skipTest("本地三种界面的回放或 OCR 不可用")
        book = PageBook(portable / "assets/pages")
        cache = {}
        for name, view in names:
            img = cv2.imdecode(np.frombuffer((shots / name).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(vision.formation_sort(book, img, view, cache), "front", name)

    def fixture(self, target=3):
        ctx = NS(eyes=Eyes(), r=Mock(), log=Mock(), services={},
                 state=NS(roster=list(range(1, 14)), fight=NS(teams=[[target]])))
        ctx.eyes.names = NS(name=str)
        ed = team.Edit(0, phase="formation", formation="front",
                       rank={t: ({i: i-1 for i in range(1, 14)} if t == "fire" else {}) for t in team.ATTR_TABS})
        return ctx, ed, NS(img=None, page="dlg_team")

    def test_one_tip_only_for_known_non_formation_sort(self):
        ctx, _, seen = self.fixture()
        ts = TeamScreen()
        with patch.object(Eyes, "formation_sort", return_value=None):
            self.assertFalse(team._read_formation(ctx, seen, ts, team.Edit(0)))
        ctx.log.say.assert_not_called()
        with patch.object(Eyes, "formation_sort", return_value="other"):
            self.assertFalse(team._read_formation(ctx, seen, ts, team.Edit(0)))
            self.assertFalse(team._read_formation(ctx, seen, ts, team.Edit(0)))
        ctx.log.say.assert_called_once()
        ctx.r.tap.assert_not_called()

    def test_index_uses_current_direction_and_changes_in_roster(self):
        ctx, _, _ = self.fixture()
        ctx.state.roster = [1, 2]
        ctx.judge = NS(gd=NS(units={i: NS(talent=1, search_area_width=10*i) for i in (1, 2, 3)}))
        front = team._formation_index(ctx, "front")
        self.assertIs(team._formation_index(ctx, "front"), front)
        self.assertEqual(team._formation_index(ctx, "back")["fire"], {2: 0, 1: 1})
        ctx.state.roster.append(3)
        self.assertEqual(team._formation_index(ctx, "back")["fire"], {3: 0, 2: 1, 1: 2})

    def test_visible_target_click_and_old_confirmation(self):
        ctx, ed, seen = self.fixture()
        ts = TeamScreen(tab="fire", cards=[card(1, 0), card(2, 1), card(3, 2)])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.pending, ("add", 3))
        self.assertEqual(ctx.r.tap.call_args.args[1], ts.cards[-1].tap_box)
        ts.members, ts.member_units = [(1, 2, 3, 4)], [3]
        ts.cards[-1].selected = True
        self.assertTrue(team._apply_formation(ctx, seen, ts, ed))
        self.assertTrue(ed.changed)
        self.assertEqual(ctx.r.tap.call_count, 1)

    def test_drop_offscreen_uses_member_bar(self):
        ctx, ed, seen = self.fixture()
        ts = TeamScreen(tab="fire", members=[(1, 2, 3, 4)], member_units=[2])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ctx.r.tap.call_args.args[1], ts.members[0])
        self.assertEqual(ed.pending, ("drop", -2))

    def test_only_one_predicted_scroll_then_rescan_from_top(self):
        ctx, ed, seen = self.fixture(10)
        ts = TeamScreen(tab="fire", cards=[card(1, 0), card(2, 1)])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ctx.r.swipe.call_count, 1)
        ctx.r.tap.assert_not_called()
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.phase, "scan")
        self.assertEqual(ctx.r.swipe.call_count, 1)
        self.assertIn("全部", ctx.r.tap.call_args.args[2])

    def test_one_target_found_after_jump_without_second_scan(self):
        ctx, ed, seen = self.fixture(10)
        self.assertFalse(team._apply_formation(ctx, seen, TeamScreen(tab="fire", cards=[card(1, 0), card(2, 1)]), ed))
        ts = TeamScreen(tab="fire", cards=[card(9, 0), card(10, 1)])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.pending, ("add", 10))
        self.assertEqual(ctx.r.swipe.call_count, 1)

    def test_third_boss_each_tab_only_adds_its_own_plan(self):
        ctx, ed, seen = self.fixture()
        ctx.state.area = 3
        ctx.state.fight.kind = "boss"
        ctx.state.fight.teams = [[1], [2], [3]]
        before = [t.copy() for t in ctx.state.fight.teams]
        for tab in (1, 2, 3):
            with self.subTest(tab=tab):
                ed = team.Edit(tab, phase="formation", formation="front", rank={
                    t: ({1: 0, 2: 1, 3: 2} if t == "fire" else {}) for t in team.ATTR_TABS})
                ts = TeamScreen(tab="fire", boss_tab=tab, cards=[card(i, i-1,busy=i<tab) for i in (1,2,3)])
                self.assertTrue(team._formation_scope(ctx, ed))
                self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
                self.assertEqual(ed.pending, ("add", tab))
                self.assertEqual(ctx.r.tap.call_args.args[1], ts.cards[tab-1].tap_box)
        self.assertEqual(ctx.state.fight.teams, before)
        ctx.state.fight.teams = [[1], [1]]
        self.assertIsNone(team._formation_want(ctx, team.Edit(2)))

    def test_third_boss_second_tab_starts_without_replanning(self):
        ctx, _, seen = self.fixture()
        ctx.state.area, ctx.state.unknown_joins, ctx.state.roster_hands = 3, 0, 0
        ctx.state.borrowed, ctx.state.hud = [], NS(chars=len(ctx.state.roster))
        ctx.state.fight.kind, ctx.state.fight.teams = "boss", [[1], [2], [3]]
        ctx.judge = NS(gd=NS(units={i:NS(talent=1, search_area_width=10*i) for i in ctx.state.roster}),
                       account=NS(units={i:True for i in ctx.state.roster}))
        ctx.r = NS(hands=None, hand_asks=[])
        ed = team.Edit(2, formation="front")
        ts = TeamScreen(tab="fire", boss_tab=2, cards=[card(1, 0,busy=True), card(2, 1)])
        with patch.object(team, "decide") as decide:
            team._target_scan(ctx, ts, ed, formation=True)
            self.assertTrue(ed.targets)
            self.assertTrue(team._start_formation(ctx, seen, ts, ed))
            self.assertEqual(ed.phase, "formation")
            decide.assert_not_called()
        self.assertEqual(ctx.state.fight.teams, [[1], [2], [3]])

    def test_third_boss_existing_other_team_occupancy_uses_legacy_wipe_path(self):
        ctx, ed, seen = self.fixture()
        ctx.state.area = 3
        ctx.state.fight.kind = "boss"
        ctx.state.fight.teams = [[1], [2]]
        ed.boss_tab = 1
        ts = TeamScreen(tab="fire", boss_tab=1, cards=[card(1, 0,busy=True), card(2, 1)])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.phase, "scan")
        ctx.r.tap.assert_not_called()
        self.assertEqual(ctx.state.fight.teams, [[1], [2]])

    def test_one_blurry_member_frame_after_confirmed_add_does_not_rescan(self):
        ctx, ed, seen = self.fixture()
        ts = TeamScreen(tab="fire", cards=[card(1, 0), card(2, 1), card(3, 2)])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        ts.members, ts.member_units = [(1,2,3,4)], [None]
        ts.cards[-1].selected = True
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.phase, "formation")
        self.assertIsNone(ed.pending)
        self.assertTrue(ed.changed)
        ts.member_units = [3]
        self.assertTrue(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ctx.r.tap.call_count, 1)

    def test_still_unreadable_after_one_review_falls_back(self):
        ctx, ed, seen = self.fixture()
        ts = TeamScreen(tab="fire", members=[(1,2,3,4)], member_units=[None])
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.phase, "formation")
        self.assertFalse(team._apply_formation(ctx, seen, ts, ed))
        self.assertEqual(ed.phase, "scan")
        ctx.r.tap.assert_not_called()

    def test_opening_frame_and_later_hand_wait_roster_proofs(self):
        ctx, ed, _ = self.fixture()
        ctx.state.roster = [1,2,3,4]
        ctx.state.borrowed, ctx.state.unknown_joins = [], 0
        ctx.state.hud = NS(chars=4)
        ctx.state.roster_hands = -1
        ctx.r = NS(hands=NS(waits=[]), hand_asks=[])
        ts = TeamScreen(tab="all", one_screen=True, cards=[card(i, i-1) for i in range(1,5)])
        self.assertEqual(team._formation_roster_source(ctx, ts, ed), "complete_frame")
        ts.cards.pop()
        self.assertIsNone(team._formation_roster_source(ctx, ts, ed))
        ctx.state.roster_hands = 0
        ctx.services["verified_roster_asks"] = 0
        ctx.r.hands.waits.append(1.5)
        ts.members, ts.member_units = [(1,2,3,4)], [1]
        self.assertEqual(team._formation_roster_source(ctx, ts, ed), "handoff_visible")
        self.assertEqual(ctx.state.roster_hands, 0)
        ts.cards.append(card(99,3))
        self.assertIsNone(team._formation_roster_source(ctx, ts, ed))
        ts.cards.pop()
        ctx.r.hand_asks.append(1.)
        self.assertIsNone(team._formation_roster_source(ctx, ts, ed))

    def test_mismatch_busy_and_cached_identity_never_click(self):
        for cards in ([card(3, 1)], [card(3, 2, busy=True)],
                      [card(1, 0), card(2, 1), card(3, 2, read=False)]):
            with self.subTest(cards=cards):
                ctx, ed, seen = self.fixture()
                self.assertFalse(team._apply_formation(ctx, seen, TeamScreen(tab="fire", cards=cards), ed))
                self.assertEqual(ed.phase, "scan")
                ctx.r.tap.assert_not_called()
                ctx.r.swipe.assert_not_called()

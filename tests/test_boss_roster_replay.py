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
             opts=RunOptions(), services={"expected_borrowed": lambda u: u in borrowed})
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
        ed = team.Edit(1, phase="apply", tabs=["fire"], pool=[("fire", 0, 3, 101)], queue=[("drop", 3)])
        unclear = ListCard(3, 101, False, False, BOX, 100, team_unresolved=True)
        view = TeamScreen(boss_tab=1, tab="dark", members=[BOX], member_units=[101], cards=[unclear])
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
        empty = replace(view, members=[], member_units=[])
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
                            [("water", u - 49, u, None) for u in roster[48:]])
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

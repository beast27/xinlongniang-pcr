import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import INSIDE, Fight, RunState
from longniang_pcr.ops.runner import Halt


UID = 120901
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
    def test_actual_retry_handler_stops_after_two_reopens_and_keeps_plan(self):
        for area, kind in ((4, "normal"), (5, "boss")):
            with self.subTest(area=area), TemporaryDirectory() as dest:
                c = context([1, 2, 3, 4, 5])
                c.state.stage, c.state.area, c.state.fight.kind = INSIDE, area, kind
                c.log.dir = Path(dest)
                c.keep_going = Mock()
                c.eyes.team.return_value = TeamScreen(boss_tab=2 if kind == "boss" else 0,
                                                      member_units=[6, 7, 8, 9, 10])
                seen = NS(page="team", img=object())
                with (patch.object(team, "_edit", side_effect=team.EditStuck("验证冲突")),
                      patch.object(team, "_clear_final_back_teams", return_value=True),
                      patch.object(team, "_reopen") as reopen):
                    for count in (1, 2):
                        team.on_team(c, seen)
                        self.assertEqual(c.services["team_reopens"], count)
                        team.reset(c, preserve_reopens=True)  # 战斗准备页重新进入编队时保留计数
                    with self.assertRaisesRegex(Halt, "保留当前局"):
                        team.on_team(c, seen)
                self.assertEqual(reopen.call_count, 2)
                self.assertEqual(c.state.fight.teams, [[1, 2, 3, 4, 5]])
                evidence = json.loads((Path(dest) / "team_incident.json").read_text(encoding="utf-8"))
                self.assertEqual((evidence["reopens"], evidence["members"]), (2, [6, 7, 8, 9, 10]))
                c.r.tap.assert_not_called()

    def test_unknown_list_identity_is_not_a_click_target(self):
        ts = TeamScreen()
        unknown = ListCard(4, None, False, False, BOX, 0)
        self.assertEqual(team._click_identity(ts, team.Edit(0), "add", 4, UID, unknown, None),
                         "identity_unknown")

    def test_ex_cancel_stuck_keeps_retry_pending_and_does_not_confirm(self):
        c = context([UID])
        ed = team.Edit(1)
        c.services.update(edit=ed, auto_dead=(ed,))
        with patch.object(team, "tap_wait", side_effect=["stuck", "tapped"]):
            team.on_equip(c, NS(img=None))
            self.assertFalse(ed.equipped)
            self.assertIn("auto_dead", c.services)
            team.on_equip(c, NS(img=None))
        self.assertTrue(ed.equipped)
        self.assertNotIn("auto_dead", c.services)

    def test_identity_conflicts_and_unknown_never_click_and_report_distinct_evidence(self):
        cases = ((UID + 1, dict(), "unit_conflict"),
                 (UID, dict(identity_ambiguous=True), "identity_unknown"))
        for unit, extra, reason in cases:
            with self.subTest(reason=reason):
                c = context([UID])
                seen = NS(img=object())
                ed = team.Edit(0, phase="apply", pool=[("all", 0, 4, UID)], tabs=["all"], queue=[("add", 4)])
                ts = TeamScreen(tab="all", cards=[ListCard(4, unit, False, False, BOX, 0, **extra)])
                self.assertFalse(team._apply(c, seen, ts, ed))
                c.r.tap.assert_not_called()
                args, data = c.log.event.call_args
                self.assertEqual(args[0], "team_identity_conflict")
                self.assertEqual((data["failure"], data["expected_unit"]), (reason, UID))
                self.assertEqual((data["shot"], data["previous_action_shot"]), ("shots/conflict.png", "shots/previous.png"))
                c.services["team_reopens"] = team.MAX_REOPENS
                for _ in range(team.CHECK_WAITS - 1):
                    self.assertFalse(team._apply(c, seen, ts, ed))
                with self.assertRaises(team.EditStuck):
                    team._apply(c, seen, ts, ed)
                self.assertEqual(c.log.event.call_args.kwargs["next_action"], "halt")
                c.r.tap.assert_not_called()


if __name__ == "__main__":
    unittest.main()

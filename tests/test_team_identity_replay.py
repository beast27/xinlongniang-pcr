import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, RunState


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
    def test_final_boss_degrades_to_the_member_lineup_instead_of_dropping_the_lap(self):
        c = context([UID])
        c.state.area = 5
        c.state.fight = Fight(kind="boss")
        c.state.roster = [1, 2, 3, 4, 5]
        ts = TeamScreen(member_units=[1, 2, 3, 4, 5])
        self.assertTrue(team._degrade_final(c, NS(img=object()), ts, team.EditStuck("身份对不上")))
        self.assertEqual(c.state.fight.teams, [[1, 2, 3, 4, 5]])
        self.assertIn("编队核对失败", c.state.fight.reason)
        c.log.event.assert_called_with("team_degraded", reason="身份对不上", team=[1, 2, 3, 4, 5], area=5, attempt=0)

    def test_degrade_needs_five_known_members_and_a_final_boss(self):
        c = context([UID])
        c.state.area = 5
        c.state.fight = Fight(kind="boss")
        c.state.roster = [1, 2, 3, 4, 5]
        bad = TeamScreen(member_units=[1, 2, None, None, None])
        self.assertFalse(team._degrade_final(c, NS(img=object()), bad, team.EditStuck("x")))
        c.state.area = 4
        full = TeamScreen(member_units=[1, 2, 3, 4, 5])
        self.assertFalse(team._degrade_final(c, NS(img=object()), full, team.EditStuck("x")))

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
                c.services["team_reopens"] = 1
                for _ in range(team.CHECK_WAITS - 1):
                    self.assertFalse(team._apply(c, seen, ts, ed))
                with self.assertRaises(team.EditStuck):
                    team._apply(c, seen, ts, ed)
                self.assertEqual(c.log.event.call_args.kwargs["next_action"], "halt")
                c.r.tap.assert_not_called()


if __name__ == "__main__":
    unittest.main()

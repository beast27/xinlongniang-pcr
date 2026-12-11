from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import TeamScreen
from longniang_pcr.ops.hands import Hands
from longniang_pcr.ops.runner import Runner
from longniang_pcr.ops.stop import Stopped


BOXES = [(i * 10, 10, 8, 8) for i in range(5)]
SEEN = NS(page="dlg_team", img=None, res=NS(name="队伍编组"))


def screen(tab, ids=()):
    units = [None] * (5 - len(ids)) + list(ids)
    return TeamScreen(boss_tab=tab, tab="all",
                      members=[BOXES[i] if u is not None else None for i, u in enumerate(units)],
                      member_units=units)


class Recorder:
    def __init__(self, response=(5, True), step_mode=False):
        self.step_mode = step_mode
        self.series = Mock(return_value=response)
        self.tap = Mock(return_value="tapped")
        self.pause = Mock()
        self.hand_asks = []
        self.hands = None

    def tap_card_series(self, *args):
        return self.series(*args)


def context(**kw):
    return NS(r=Recorder(**kw), services={}, log=Mock(), eyes=Mock())


def stable(ctx, ts):
    team._clear_final_back_teams(ctx, SEEN, ts)
    return team._clear_final_back_teams(ctx, SEEN, ts)


class TestFinalClearSeries(unittest.TestCase):
    def test_third_floor_enters_standard_formation_without_final_clear(self):
        from longniang_pcr.maze.state import INSIDE, Fight, RunState
        for tab in (1, 2, 3):
            c = context()
            c.state = RunState(area=3, stage=INSIDE, fight=Fight(kind="boss", teams=[[1],[2],[3]]))
            c.keep_going = Mock()
            c.eyes.team.return_value = screen(tab)
            with (patch.object(team, "_clear_final_back_teams") as clear,
                  patch.object(team, "_edit", return_value=(team.Edit(tab), False)) as edit,
                  patch.object(team, "_check_keep", return_value=False)):
                team.on_team(c, SEEN)
            clear.assert_not_called()
            edit.assert_called_once_with(c, tab)
            self.assertEqual(len(c.state.fight.teams), 3)

    def test_final_boss_clears_both_back_teams_and_rechecks_return(self):
        c = context()
        for tab, ids in [(1, (1,)), (2, (1,2,3,4,5)), (2, ()),
                         (3, (6,7,8,9,10)), (3, ()), (2, ())]:
            self.assertFalse(stable(c, screen(tab, ids)))
        self.assertTrue(stable(c, screen(1, (1,))))
        self.assertEqual([(call.args[1], call.args[2]) for call in c.r.series.call_args_list],
                         [(BOXES[4], 5), (BOXES[4], 5)])
        self.assertEqual([call.args[2].split("（")[0] for call in c.r.tap.call_args_list],
                         ["队伍2", "队伍3", "队伍2", "队伍1"])
        self.assertEqual(c.log.event.call_args.kwargs["empty"], [2, 3])

    def test_returns_to_legacy_when_no_progress_or_touch_error(self):
        for sent, ok, after in [(5, True, (1,2,3,4,5)), (1, False, (1,2,3,4))]:
            with self.subTest(ok=ok):
                c = context(response=(sent, ok))
                stable(c, screen(1))
                stable(c, screen(2, (1,2,3,4,5)))
                stable(c, screen(2, after))
                c.r.series.assert_called_once()
                self.assertTrue(c.r.tap.call_args.kwargs["card"])
                self.assertIn(2, c.services["final_clear"].series_disabled)

    def test_partial_progress_allows_only_one_top_up(self):
        c = context(response=(2, True))
        stable(c, screen(1))
        stable(c, screen(2, (1,2,3,4,5)))
        stable(c, screen(2, (1,2,3)))
        stable(c, screen(2, (1,2)))
        self.assertEqual([call.args[2] for call in c.r.series.call_args_list], [5, 3])
        self.assertTrue(c.r.tap.call_args.kwargs["card"])

    def test_gaps_or_step_mode_do_not_batch(self):
        gap = screen(2, (1,2,3))
        gap.members[3] = None
        gap.member_units[3] = None
        for ts, step in [(gap, False), (screen(2,(1,2)), True)]:
            c = context(step_mode=step)
            stable(c, screen(1))
            stable(c, ts)
            c.r.series.assert_not_called()
            self.assertTrue(c.r.tap.call_args.kwargs["card"])

    def test_verified_occupied_slots_can_be_cleared_without_names(self):
        c = context()
        stable(c, screen(1))
        occupied = screen(2, (1,2))
        occupied.member_units[3] = None
        stable(c, occupied)
        self.assertEqual(c.r.series.call_args.args[2], 2)

    def test_fresh_confirmation_rejects_wrong_tab_and_manual_changes(self):
        c = context()
        stable(c, screen(1))
        stable(c, screen(2,(1,2)))
        guard = c.r.series.call_args.args[-1]
        for ts, valid in [(screen(3,(1,2)), False), (screen(2,(1,3)), False), (screen(2,(1,2)), True)]:
            c.eyes.team.return_value = ts
            self.assertEqual(guard(SEEN), valid)
        c.r.hand_asks.append(1.0)
        with self.assertRaises(team.EditStuck):
            stable(c, screen(2))


class TestRunnerSeries(unittest.TestCase):
    def runner(self):
        dev, human, stop, log = NS(size=(1280, 720), last_down=0), Mock(), Mock(), Mock()
        r = Runner(dev, Mock(), human, log, stop, step_mode=False)
        r.look = Mock(return_value=SEEN)
        r._own_touch = Mock()
        r.yield_to_hands = Mock(return_value=False)
        human.tap.return_value = NS(held_ms=75, press_ms=72, up=[0], x=1, y=2, drift=0)
        return r

    def test_five_presses_share_one_confirmation_frame_and_screenshot(self):
        r = self.runner()
        with patch("longniang_pcr.ops.runner._mark"):
            self.assertEqual(r.tap_card_series(SEEN, BOXES[4], 5, "slot", lambda _: True), (5, True))
        r.look.assert_called_once()
        r.log.shot.assert_called_once()
        self.assertEqual(r.stop.sleep.call_count, 4)
        self.assertTrue(all(0 <= c.args[0] <= .180 for c in r.stop.sleep.call_args_list))
        self.assertEqual(r.human.tap.call_count, 5)
        self.assertTrue(all(x.kwargs == {"card": True, "allow_idle": False} for x in r.human.tap.call_args_list))
        self.assertEqual(r.taps, 5)
        self.assertEqual([call.args[0] for call in r._own_touch.call_args_list], [True,False]*5)

    def test_stop_takeover_and_failed_release_stop_remaining_presses(self):
        for mode in ("stop", "hands", "release"):
            r = self.runner()
            with self.subTest(mode=mode), patch("longniang_pcr.ops.runner._mark"):
                if mode == "stop":
                    r.stop.sleep.side_effect = Stopped("stop")
                    with self.assertRaises(Stopped):
                        r.tap_card_series(SEEN, BOXES[4], 5, "slot", lambda _: True)
                else:
                    if mode == "hands":
                        r.yield_to_hands.side_effect = (False, False, True)
                    else:
                        r.human.tap.return_value.up = [1, 1]
                    self.assertEqual(r.tap_card_series(SEEN, BOXES[4], 5, "slot", lambda _: True), (1, False))
                r.human.tap.assert_called_once()
                self.assertEqual(r._own_touch.call_args.args, (False,))

    def test_manual_mouse_is_detectable_during_the_short_own_grace(self):
        h = Hands(probe=lambda: dict(exe="mumu.exe", inside=True, down=True), clock=lambda: 10.)
        h.own(True)
        self.assertFalse(h.sample(between_touches=True))
        h.own(False)
        self.assertFalse(h.sample())
        self.assertTrue(h.sample(between_touches=True))
        self.assertTrue(h.busy())

    def test_no_presses_when_fresh_guard_fails(self):
        r = self.runner()
        self.assertEqual(r.tap_card_series(SEEN, BOXES[4], 5, "slot", lambda _: False), (0, False))
        r.human.tap.assert_not_called()

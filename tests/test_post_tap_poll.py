from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.ops import runner
from longniang_pcr.ops.vision.pages import PageResult


BOX = (10, 20, 30, 40)


def frame(page, kind="page"):
    return runner.Seen(None, PageResult(page, page, kind))


class PostTapPollTest(unittest.TestCase):
    def page_change(self, source, fast, ready=0.34, timeout=2.0, step_mode=False):
        clock, intervals = [0.0], []
        def sleep(seconds):
            intervals.append(seconds)
            clock[0] += seconds
        def look():
            if 0.0 < clock[0] < 0.23:
                return frame("unknown", "unknown")
            return frame("next" if clock[0] >= ready else "reward")
        r = runner.Runner(NS(grabber=NS(name=source)), Mock(), Mock(), Mock(),
                          NS(sleep=sleep, check=Mock()), step_mode=step_mode)
        r.look = look
        with patch.object(runner.time, "monotonic", side_effect=lambda: clock[0]):
            accepted = r.wait_leave("reward", timeout, fast=fast)
        return clock[0], intervals, accepted, r.log

    def test_fast_mumu_observes_same_known_transition_sooner(self):
        slow = self.page_change("MuMu 接口", False)
        fast = self.page_change("MuMu 接口", True)
        self.assertTrue(slow[2] and fast[2])
        self.assertAlmostEqual(slow[0], 0.44)
        self.assertAlmostEqual(fast[0], 0.36)
        self.assertEqual(fast[3].event.call_args.kwargs["next_page"], "next")

    def test_adb_and_step_mode_keep_default_cadence(self):
        for src, step in (("ADB", False), ("MuMu 接口", True)):
            with self.subTest(src=src, step=step):
                at, intervals, accepted, _ = self.page_change(src, True, step_mode=step)
                self.assertTrue(accepted)
                self.assertAlmostEqual(at, 0.44)
                self.assertEqual(intervals, [0.22, 0.22])

    def test_fast_is_bounded_and_does_not_extend_timeout(self):
        at, intervals, accepted, log = self.page_change("MuMu 接口", True, ready=9.0, timeout=1.6)
        self.assertFalse(accepted)
        self.assertAlmostEqual(at, 1.6)
        self.assertIn(0.22, intervals)
        self.assertFalse(log.event.call_args.kwargs["confirmed"])

    def test_member_recheck_can_confirm_early_but_cannot_retap_early(self):
        c = NS(r=Mock(), eyes=NS(names=NS(name=str)), log=Mock())
        c.r.tap.return_value = "tapped"
        ts = TeamScreen(tab="all", cards=[ListCard(4, 123, False, False, BOX, 0)])
        s = frame("dlg_team")
        e = team.Edit(0, pool=[("all", 0, 4, 123)], pending=("add", 4),
                      pending_members=0, pending_fast=True, pending_at=100.0)
        with patch.object(team.time, "monotonic", return_value=101.0):
            for _ in range(7):
                self.assertFalse(team._check_pending(c, s, ts, e))
        c.r.tap.assert_not_called()
        with patch.object(team.time, "monotonic", return_value=103.0):
            self.assertFalse(team._check_pending(c, s, ts, e))
        c.r.tap.assert_called_once()
        onscreen = TeamScreen(members=[BOX], member_units=[123])
        with patch.object(team.time, "monotonic", return_value=103.4):
            self.assertTrue(team._check_pending(c, s, onscreen, e))
        self.assertIsNone(e.pending)
        self.assertEqual(c.log.event.call_args.kwargs["elapsed_ms"], 400)

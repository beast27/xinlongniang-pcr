import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.maze import map
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import RunState, INSIDE
from longniang_pcr.ops.stop import StopFlag, Stopped
from longniang_pcr.ui import console


class FinalTicketTest(unittest.TestCase):
    def fixture(self, *, spend=False, score=51_200, threshold=52_000):
        state=RunState(area=5, stage=INSIDE, final_score=score)
        return NS(state=state, opts=RunOptions(spend=spend, settle=threshold), log=Mock(),
                  r=NS(t0=0., stop=StopFlag()), services={}), NS(img=None)

    def test_explicit_continue_is_one_lap_and_overrides_estimate(self):
        ctx, seen=self.fixture()
        with patch.object(console,"ask_stoppable",return_value="ticket") as ask:
            self.assertIsNone(map._final_gate(ctx,seen))
        self.assertEqual(ctx.state.settled,"fight")
        self.assertFalse(ctx.opts.spend)
        self.assertFalse(ctx.state.retreat)
        self.assertIn("1 张",ask.call_args.args[0])
        self.assertIn("51,200",ask.call_args.args[0])

    def test_stop_blank_and_other_input_keep_the_lap(self):
        for response in ("stop", "", "yes"):
            with self.subTest(response=response):
                ctx,seen=self.fixture()
                with patch.object(console,"ask_stoppable",return_value=response):
                    result=map._final_gate(ctx,seen)
                self.assertTrue(result.hold)
                self.assertEqual(ctx.state.settled,"hold")
                self.assertFalse(ctx.state.retreat)
                self.assertFalse(ctx.opts.spend)

    def test_already_authorized_still_obeys_score_line(self):
        ctx,seen=self.fixture(spend=True)
        with patch.object(console,"ask_stoppable") as ask:
            self.assertIsNone(map._final_gate(ctx,seen))
        ask.assert_not_called()
        self.assertEqual(ctx.state.settled,"redo")
        self.assertTrue(ctx.state.retreat)

    def test_move_confirmation_reobserves_without_using_stale_screenshot(self):
        ctx,seen=self.fixture()
        ctx.eyes=NS(move_kind=lambda img:"boss")
        ctx.r.tap=Mock()
        ctx.keep_going=Mock()
        with patch.object(console,"ask_stoppable",return_value="ticket") as ask:
            self.assertIsNone(map.on_move(ctx,seen))
        ctx.r.tap.assert_not_called()
        ctx.keep_going.assert_called_once()
        self.assertEqual(ctx.state.settled,"fight")
        ask.assert_called_once()

    def test_stop_key_interrupts_blocking_input(self):
        stop=StopFlag()
        release=threading.Event()
        def wait(_prompt):
            stop.set("停止按钮")
            release.wait(2)
            return "ticket"
        with patch.object(console,"ask",side_effect=wait):
            try:
                with self.assertRaisesRegex(Stopped,"停止按钮"):
                    console.ask_stoppable("prompt",stop)
            finally:
                release.set()

from pathlib import Path
from types import SimpleNamespace as NS
import os
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from longniang_pcr.maze import finish, session
from longniang_pcr.maze.state import RunState
from longniang_pcr.ops.vision import settlement_loot as vision


def closed_grid(gold=()):
    img = np.zeros((720, 1280, 3), dtype=np.uint8)
    for slot in range(24):
        tile = vision._templates()["gold" if slot in gold else "silver"]
        x, y = 68+131*(slot%9), 153+132*(slot//9)
        h, w = tile.shape[:2]
        img[y:y+h, x:x+w] = tile
    return img


def seen(img, page="dlg_chest_result"):
    return NS(img=img, page=page, res=NS(known=True, wait=False))


def context(came_from="result"):
    return NS(state=RunState(cleared=True), log=Mock(), r=Mock(),
              eyes=NS(chest_open=lambda img: img == "opened", relic_names_in=lambda _: []),
              services={}, came_from=came_from, keep_going=Mock())


class TestSettlementLoot(unittest.TestCase):
    def test_grid_counts_gold_including_zero_and_rejects_missing_tile(self):
        self.assertEqual(vision.initial_gold_count(closed_grid()), 0)
        img = closed_grid({0, 23})
        self.assertEqual(vision.initial_gold_count(img), 2)
        img[153:213, 68:193] = 0
        self.assertIsNone(vision.initial_gold_count(img))

    def test_real_animation_and_opened_material_do_not_claim_initial_count(self):
        root = Path(__file__).resolve().parents[1]
        port = Path(os.environ.get("PORT", str(root.parent / "xinlongniang-pcr")))
        shots = port / "logs/laps/20261211-070107_01_maze/shots"
        for name in ("0117_dlg_chest_result_45.jpg", "0118_chest_result.png"):
            p = shots / name
            if not p.is_file():
                self.skipTest("缺本机开箱样本")
            img = cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), 1)
            self.assertIsNone(vision.initial_gold_count(img), name)

    def test_uses_existing_transition_frame_without_extra_wait_or_skip(self):
        initial = seen("initial")
        ctx = context()
        ctx.eyes.result_button = lambda _: "close"
        ctx.state.actual_score = 50000
        with patch.object(finish, "tap_key") as tap:
            finish.on_result(ctx, seen("score", "result"))
            tap.call_args.kwargs["on_arrival"](initial)
            tap.call_args.kwargs["on_arrival"](seen("later"))
        with (patch.object(vision, "initial_gold_count", return_value=2) as count,
              patch.object(finish.checkpoint, "save_settlement") as save):
            finish.on_chest(ctx, seen("animating"))
            finish.on_chest(ctx, seen("later"))
        count.assert_called_once_with("initial")
        save.assert_called_once_with(ctx)
        self.assertEqual(ctx.state.initial_gold_chests, 2)
        self.assertEqual(ctx.r.tap.call_count, 2)
        self.assertEqual(ctx.r.pause.call_count, 2)  # original post-tap pacing only
        ctx.r.look.assert_not_called()

    def test_partial_first_frame_never_uses_later_frames(self):
        ctx = context()
        with patch.object(vision, "initial_gold_count", side_effect=[None, 2]) as count:
            finish.on_chest(ctx, seen("partial"))
            finish.on_chest(ctx, seen("later"))
        count.assert_called_once_with("partial")
        self.assertIsNone(ctx.state.initial_gold_chests)

    def test_resume_never_recounts_and_preserves_checkpoint_zero(self):
        ctx = context(came_from="")
        ctx.state.initial_gold_chests = 0
        with patch.object(vision, "initial_gold_count") as count:
            finish.on_chest(ctx, seen("partial"))
        count.assert_not_called()
        self.assertEqual(ctx.state.initial_gold_chests, 0)

    def test_final_summary_distinguishes_zero_from_unknown(self):
        ctx = NS(log=Mock(), judge=None, trips=1)
        state = RunState(cleared=True)
        with patch.object(session.console, "progress") as progress:
            for value, label in ((None, "未确认"), (0, "0 个"), (2, "2 个")):
                state.initial_gold_chests = value
                session.Session._record_game(ctx, state)
                game = progress.call_args.kwargs["stats_game"]
                self.assertEqual(game["initial_gold_chests"], value)
                self.assertNotIn("ex_items", game)
                self.assertIn(label, ctx.log.say.call_args.args[0])

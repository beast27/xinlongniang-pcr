"""Offline acceptance for early third-boss scheduling, failure-only shots and independent settings."""
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from longniang_pcr import config
from longniang_pcr.maze import shop, team
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import RunState
from longniang_pcr.ops import imgio
from longniang_pcr.ui import runlog


class ShopEarlyBoss(unittest.TestCase):
    def context(self):
        state = RunState(area=3, roster=list(range(1, 28)), relics=list(range(13)))
        state.borrowed = [26]
        state.roster_hands = 0
        state.hud.chars, state.hud.relics, state.hud.coins = 24, 7, 305
        state.opening_bosses[3] = (12345, "confirmed")
        log = Mock()
        r = SimpleNamespace(log=log, hands=None, hand_asks=[])
        ctx = Ctx(r, state, RunOptions(), {}, judge=Mock())
        ctx.judge.pre_boss.return_value = ""
        visit = shop.Visit(start_chars=24, start_relics=7, start_hands=0,
                           final_balance_confirmed=True, coins=305,
                           bought=[["relic"]] * 6 + [["random"]] * 3)
        ctx.services["shop"] = visit
        return ctx, visit

    def test_confirmed_exit_once_before_click(self):
        ctx, visit = self.context()
        calls = []
        ctx.judge.pre_boss.side_effect = lambda s, **kw: calls.append(
            ("pre", tuple(s.roster), tuple(s.borrowed), tuple(s.relics), s.hud.coins, kw)) or ""
        with patch.object(shop, "tap_key", side_effect=lambda *a: calls.append(("click",))):
            shop._close(ctx, None, "confirmed")
            shop._close(ctx, None, "retry close")
        self.assertEqual([x[0] for x in calls], ["pre", "click", "click"])
        self.assertEqual(calls[0][2:5], ((26,), tuple(range(13)), 305))
        self.assertEqual(calls[0][-1], {"single": False})
        self.assertTrue(visit.closing)

    def test_unknown_or_changed_inputs_never_start_at_shop(self):
        cases = [
            lambda c,v: setattr(v, "final_balance_confirmed", False),
            lambda c,v: setattr(v, "late_receipt", {"kind":"pending"}),
            lambda c,v: setattr(v, "pending", {"kind":"pending"}),
            lambda c,v: setattr(v, "interrupted_buy", True),
            lambda c,v: setattr(c.state, "unknown_joins", 1),
            lambda c,v: c.state.relics.__setitem__(0, {"系列":"守备"}),
            lambda c,v: c.state.roster.pop(),
            lambda c,v: setattr(c.state.hud, "coins", 999),
            lambda c,v: c.r.hand_asks.append(1),
            lambda c,v: setattr(c.state, "roster_hands", -1),
            lambda c,v: c.state.borrowed.append(999),
            lambda c,v: c.state.opening_bosses.clear(),
            lambda c,v: setattr(c.state, "took_over", True),
            lambda c,v: c.state.wins.__setitem__("boss", 1),
            lambda c,v: setattr(c.state, "area", 5),
        ]
        for change in cases:
            with self.subTest(change=change):
                ctx, visit = self.context()
                change(ctx, visit)
                with patch.object(shop, "tap_key"):
                    shop._close(ctx, None, "leave")
                ctx.judge.pre_boss.assert_not_called()


class ScreenshotRing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def create(self, **kw):
        log = runlog.RunLog("test", root=self.root, echo=False, **kw)
        self.addCleanup(log.close)
        return log

    def files(self, log):
        return list((log.dir / "shots").iterdir())

    def test_normal_and_recovered_screens_do_not_encode_or_write(self):
        log = self.create()
        a = np.zeros((4, 4, 3), np.uint8)
        with patch.object(imgio, "encode", side_effect=AssertionError("normal encode")):
            log.begin_timing()
            log.keep(a)
            self.assertEqual(log.shot(a, "recovered", png=True), "")
            self.assertEqual(log.timing["shots"], 0)
        self.assertEqual(self.files(log), [])
        log.new_lap()
        self.assertEqual(log.dump_recent("next_lap"), [])
        self.assertEqual(self.files(log), [])

    def test_failure_exports_owned_frames_actual_names_and_latest(self):
        log = self.create()
        frame = np.full((4, 4, 3), 32, np.uint8)
        log.keep(frame)
        frame[:] = 55
        log.shot(frame, "error_site", png=True)
        frame[:] = 99
        log.keep(frame)
        frame[:] = 0
        files = log.dump_recent("halt")
        self.assertEqual(len(files), 3)
        self.assertEqual({int(imgio.imread(log.dir / "shots" / name)[0,0,0]) for name in files}, {32,55,99})
        self.assertTrue(any("error_site" in name for name in files))
        self.assertEqual(log.dump_recent("double_halt"), [])
        events = [json.loads(s) for s in (log.dir / "events.jsonl").read_text("utf-8").splitlines()]
        ev = next(e for e in events if e["kind"] == "failure_screenshots")
        self.assertEqual(ev["shots"], files)
        self.assertEqual(ev["cached"], 3)

    def test_limits_and_parallel_log_ownership(self):
        a, b = self.create(), self.create()
        frame = np.zeros((8,8,3), np.uint8)
        with patch.object(runlog, "RING_BYTES", 4 * frame.nbytes), patch.object(runlog, "RING_FRAMES", 3):
            def fill(log, val):
                for i in range(12):
                    f = frame + val
                    log.keep(f)
                    log.shot(f, "tag_" + str(i))
            t1 = threading.Thread(target=fill, args=(a,11))
            t2 = threading.Thread(target=fill, args=(b,22))
            t1.start(); t2.start(); t1.join(); t2.join()
            for log,val in ((a,11),(b,22)):
                files = log.dump_recent("halt")
                self.assertLessEqual(len(files), 3)
                self.assertGreater(len(files), 0)
                for name in files:
                    self.assertEqual(int(imgio.imread(log.dir/"shots"/name)[0,0,0]), val)

    def test_last_incident_survives_normal_retreat_steps_within_the_same_limit(self):
        log = self.create()
        frame = np.ones((8,8,3), np.uint8)
        with patch.object(runlog, "RING_FRAMES", 4), patch.object(runlog, "RING_BYTES", 4*frame.nbytes):
            log.shot(frame*14, "defeat", png=True)
            for _ in range(20):
                log.keep(frame*42)
                log.shot(frame*22, "normal")
            self.assertEqual(self.files(log), [])
            files = log.dump_recent("retry_limit")
        self.assertLessEqual(len(files), 4)
        named = next(name for name in files if "defeat" in name)
        self.assertEqual(int(imgio.imread(log.dir/"shots"/named)[0,0,0]), 14)
        self.assertTrue(any(int(imgio.imread(log.dir/"shots"/name)[0,0,0]) == 42 for name in files))
        log.new_lap()
        self.assertEqual(log.dump_recent("next"), [])

    def test_full_mode_and_failure_io_error(self):
        log = self.create(full_shots=True)
        frame = np.ones((4,4,3), np.uint8)
        name = log.shot(frame, "normal")
        self.assertTrue(name.endswith(".jpg"))
        self.assertTrue((log.dir/"shots"/name).is_file())
        with patch.object(imgio, "imwrite", side_effect=OSError("disk full")):
            self.assertEqual(log.shot(frame, "bad", png=True), "")
            self.assertEqual(log.dump_recent("crash"), [])
        self.assertTrue((log.dir/"log.txt").is_file())

    def test_unhandled_exception_exports_before_closing(self):
        log = self.create()
        with self.assertRaisesRegex(RuntimeError, "late cleanup"):
            with log:
                log.keep(np.ones((4,4,3), np.uint8))
                raise RuntimeError("late cleanup")
        self.assertTrue(log._ev.closed)
        self.assertEqual(len(self.files(log)), 1)
        self.assertIn("late cleanup", (log.dir/"log.txt").read_text("utf-8"))

    def test_crash_and_manual_review_exception(self):
        log = self.create()
        frame = np.ones((4,4,3), np.uint8)
        name = log.manual_review_shot(frame, "unrecognized_portrait")
        self.assertTrue((log.dir/"shots"/name).exists())
        log.keep(frame)
        log.crash(ValueError("original error"))
        self.assertEqual(len(self.files(log)), 2)


class SettingsCompatibility(unittest.TestCase):
    def test_old_notify_is_respected_until_independent_value_is_saved(self):
        self.assertTrue(config.completion_notify(config.DEFAULTS))
        old = config._merge(config.DEFAULTS, {"notify":False})
        self.assertFalse(config.completion_notify(old))
        self.assertTrue(config.completion_notify(config._merge(old, {"notify_end":True})))
        self.assertTrue(config.DEFAULTS["notify"])
        self.assertFalse(config.DEFAULTS["logs"]["full_shots"])

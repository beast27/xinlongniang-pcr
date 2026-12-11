from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.maze import depart
from longniang_pcr.maze.loop import Ctx, Loop, OPENING_UNKNOWN_TIMEOUT, Page
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import LapResult, RunState
from longniang_pcr.ops import afk, runner
from longniang_pcr.ops.vision.pages import PageResult


def frame(page):
    return runner.Seen(None, PageResult(page, page, "unknown" if page == "unknown" else "page"))


class OpeningHandoffTest(unittest.TestCase):
    def setUp(self):
        self.runner = Mock(taps=0, limits=runner.Limits())
        self.runner.tap.return_value = "tapped"
        self.recovery = afk.Recovery(self.runner)
        self.runner.recovery = self.recovery
        self.ctx = Ctx(self.runner, RunState(), RunOptions(), {}, recovery=self.recovery,
                       services={"prepared_opening": True, "refresh_opening": True})
        self.result = LapResult(ok=True)
        self.pages = {**depart.PAGES, "dlg_pick3": Page(Mock()), "map": Page(lambda ctx, seen: self.result)}
        self.pages["dlg_pick3"].handle.return_value = None

    def test_opening_logins_have_their_own_recovery_counts(self):
        self.recovery.on = False
        self.recovery.episodes = afk.MAX_EPISODES
        self.recovery.acts = afk.MAX_ACTS
        self.recovery.net_times = [100.0] * (afk.NET_MAX - 1)
        active_recoveries = []

        def disconnect():
            active = self.runner.recovery
            self.assertTrue(active.on)
            active_recoveries.append(active)
            self.assertTrue(active.try_fix(frame("unknown"), 4.0))
            self.assertEqual(active.episodes, 1)
            self.assertEqual(active.acts, 1)
            return frame("home")

        action = afk.Act("neterr", "确认（连接出错）", afk.CENTER)
        with (patch.object(afk.OCR, "available", return_value=True),
              patch.object(afk, "read_screen", return_value=[]),
              patch.object(afk, "decide", return_value=action),
              patch.object(afk.time, "time", return_value=100.0)):
            for _ in range(afk.MAX_EPISODES + 1):
                self.ctx.state = RunState()
                self.ctx.services["refresh_opening"] = True
                remaining = iter((frame("lab_home"), frame("dlg_pick3"), frame("map")))
                led_back = False

                def next_frame(*, unknown_timeout=0.0):
                    nonlocal led_back
                    if not led_back:
                        led_back = True
                        self.assertEqual(unknown_timeout, OPENING_UNKNOWN_TIMEOUT)
                        return disconnect()
                    seen = next(remaining)
                    if seen.page == "map":
                        self.assertIs(self.runner.recovery, self.recovery)
                        self.assertEqual(unknown_timeout, 0.0)
                    return seen

                self.runner.observe.side_effect = next_frame
                self.assertIs(Loop(self.ctx, self.pages).run(), self.result)

        self.assertEqual(len(set(active_recoveries)), afk.MAX_EPISODES + 1)
        self.assertEqual(self.recovery.episodes, afk.MAX_EPISODES)
        self.assertEqual(self.recovery.acts, afk.MAX_ACTS)
        self.assertEqual(self.recovery.net_times, [100.0] * (afk.NET_MAX - 1))
        with self.assertRaises(runner.Halt):
            self.recovery.begin("真实掉线")

    def test_slow_navigation_keeps_refresh_pending_until_leaving_maze_home(self):
        self.runner.observe.side_effect = [frame(page) for page in
                                           ("lab_home", "lab_home", "adventure", "lab_home", "dlg_pick3", "map")]
        waits = {"n": 0}

        def wait_leave(_page, _timeout=8.0, **_opts):
            waits["n"] += 1
            return waits["n"] > 1                    # 第一次导航超时；补发抬手以后当页面走了
        self.runner.wait_leave.side_effect = wait_leave
        self.assertIs(Loop(self.ctx, self.pages).run(), self.result)
        labels = [call.args[2] for call in self.runner.tap.call_args_list]
        self.assertEqual(labels[:2], ["冒险（重新打开黎明界刷新开局）"] * 2)
        self.assertEqual(labels[2:], ["黎明界迷宫", "出发"])
        nav_waits = [call.args[1] for call in self.runner.wait_leave.call_args_list
                     if call.args[1] == depart.OPENING_NAV_TIMEOUT]
        self.assertEqual(nav_waits, [depart.OPENING_NAV_TIMEOUT] * 4)

    def test_stalled_refresh_stops_without_departing_and_restores_recovery(self):
        self.runner.observe.return_value = frame("lab_home")
        self.runner.wait_leave.return_value = False
        with self.assertRaisesRegex(runner.Halt, "3 步画面都没变"):
            Loop(self.ctx, self.pages).run()
        self.assertNotIn("出发", [call.args[2] for call in self.runner.tap.call_args_list])
        self.assertIs(self.runner.recovery, self.recovery)
        self.assertIs(self.ctx.recovery, self.recovery)
        self.assertFalse(self.ctx.entering_opening)

    def test_recovery_from_a_network_popup_does_not_confirm_refresh(self):
        active = self.recovery.for_opening()
        active.begin("刷开局模拟重登录")
        self.ctx.recovery = active
        self.ctx.entering_opening = True

        depart.on_lab_home(self.ctx, frame("lab_home"))

        self.assertTrue(self.ctx.services["refresh_opening"])
        self.assertTrue(active.recovering)
        self.assertEqual(self.runner.tap.call_args.args[2], "冒险（重新打开黎明界刷新开局）")

    def test_navigation_wait_handles_6002_before_timeout_without_release(self):
        nav, clock = self.navigation_replay()
        with (patch.object(afk, "read_screen", return_value=self.disconnect_ocr("6002")),
              patch.object(afk, "_dialog_body", return_value=(350, 200, 930, 530)),
              patch.object(afk, "_dialog_buttons", return_value=[(550, 470, 180, 55)]),
              patch.object(runner.time, "monotonic", side_effect=lambda: clock.now),
              patch.object(runner.time, "time", side_effect=lambda: clock.now)):
            depart.on_adventure(self.ctx, frame("adventure"))
        labels = [call.args[2] for call in nav.tap.call_args_list]
        self.assertEqual(labels, ["黎明界迷宫", "返回标题（连接中断 6002）"])
        self.assertLess(clock.now - 100, 6)
        self.assertTrue(nav.recovery.recovering)
        nav.release.assert_not_called()
        self.assertEqual(nav.recovery.episodes, 1)
        self.assertEqual(self.recovery.episodes, 0)
        self.assertIn("opening_nav_recover", [e.args[0] for e in nav.log.event.call_args_list])

    def test_unrelated_popup_is_not_clicked_and_slow_transition_still_works(self):
        nav, clock = self.navigation_replay()
        nav.look = lambda: self.unknown_dialog() if clock.now < 117 else frame("lab_home")
        with (patch.object(afk, "read_screen", return_value=self.disconnect_ocr("ordinary")),
              patch.object(runner.time, "monotonic", side_effect=lambda: clock.now),
              patch.object(runner.time, "time", side_effect=lambda: clock.now)):
            depart.on_adventure(self.ctx, frame("adventure"))
        self.assertEqual([call.args[2] for call in nav.tap.call_args_list], ["黎明界迷宫"])
        self.assertGreaterEqual(clock.now - 100, 17)
        self.assertFalse(nav.recovery.recovering)
        nav.release.assert_not_called()

    @staticmethod
    def disconnect_ocr(code):
        return [("连接中断 " + code, (515, 280, 240, 26), 0.9), ("返回标题", (577, 483, 94, 26), 0.9)]

    @staticmethod
    def unknown_dialog():
        from numpy import zeros
        return runner.Seen(zeros((720, 1280, 3), dtype="uint8"),
                           PageResult("unknown", "不认识的对话框", "unknown", bar_y=200))

    def navigation_replay(self):
        clock = SimpleNamespace(now=100.0)
        def sleep(seconds):
            clock.now += seconds
        nav = runner.Runner(None, None, None, Mock(), Mock(sleep=Mock(side_effect=sleep)),
                            limits=runner.Limits(poll=0.25))
        nav.t0 = clock.now
        nav.look = lambda: frame("adventure") if clock.now < 101 else self.unknown_dialog()
        nav.tap, nav.release = Mock(return_value="tapped"), Mock()
        nav.recovery = afk.Recovery(nav, opening=True)
        self.ctx.r, self.ctx.recovery, self.ctx.entering_opening = nav, nav.recovery, True
        return nav, clock

    def test_opening_waits_through_slow_animation_and_temporary_ocr_errors(self):
        clock = SimpleNamespace(now=100.0)

        def sleep(seconds):
            clock.now += seconds

        nav = runner.Runner(None, None, None, Mock(), Mock(sleep=Mock(side_effect=sleep)),
                            limits=runner.Limits(unknown_timeout=20.0, poll=1.0))
        current = afk.Recovery(nav, opening=True)
        current.begin("刷开局模拟重登录")
        nav.recovery = current
        nav.look = lambda: frame("unknown" if clock.now < 155.0 else "adventure")
        with (patch.object(afk, "read_screen", return_value=None),
              patch.object(runner.time, "time", side_effect=lambda: clock.now)):
            nav.t0 = clock.now
            seen = nav.observe(unknown_timeout=OPENING_UNKNOWN_TIMEOUT)
        self.assertEqual(seen.page, "adventure")
        self.assertGreater(current.blind, afk.BLIND_MAX)
        nav.log.dump_recent.assert_not_called()

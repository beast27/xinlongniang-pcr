from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.judge import judge as mod
from longniang_pcr.ops.stop import Stopped


class RelicTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.sim = Mock(ready=True)
        self.sim.decision_issue.return_value = ""
        self.sim.end_decision.return_value = {}
        self.log = Mock()
        self.judge = mod.Judge(self.sim, None, {"judge": {"seconds": {"选遗物": .05}}}, self.log)
        self.judge.gd = NS(relics={11: None, 22: None, 33: None})
        self.judge.relics = {
            11: {"名字": "甲", "星": 4},
            22: {"名字": "乙", "星": 4},
            33: {"名字": "丙", "星": 3},
        }
        self.judge.priors = NS(extra={"relic_table": {"11": .2, "22": .4, "33": .7}})
        self.state = NS(roster=[], relics=[])
        self.ctx = NS(sims=0)
        self.enterContext(patch.object(self.judge, "_ctx", return_value=self.ctx))
        self.enterContext(patch.object(mod.C, "find_bases"))

    def pick(self, **kwargs):
        return self.judge.pick_relic(self.state, [11, 22, 33], **kwargs)

    def test_reply_timeout_uses_prior_and_obeys_high_star(self):
        def timeout(*args):
            self.sim.decision_issue.return_value = mod.DECISION_TIMEOUT
            return [0.0, 0.0]

        with patch.object(mod.C, "relic_values", side_effect=timeout):
            answer = self.pick(high_star=True)
        self.assertEqual((answer.index, answer.by, answer.sims), (1, "默认", 0))
        self.assertIn("没有完成遗物比较", answer.reason)
        self.log.judge_timing.assert_called_once()
        self.assertEqual(self.log.judge_timing.call_args.kwargs["issue"], mod.DECISION_TIMEOUT)

    def test_queue_deadline_uses_first_known_choice_without_prior(self):
        self.judge.priors = None
        self.judge._work.acquire()
        try:
            with patch.object(mod.C, "relic_values") as compute:
                answer = self.judge.pick_relic(self.state, [None, 22, 33])
                compute.assert_not_called()
            self.assertEqual((answer.index, answer.by), (1, "默认"))
            self.assertFalse(self.judge._urgent.is_set())
            self.assertIn("工作锁", answer.reason)
        finally:
            self.judge._work.release()

    def test_successful_comparison_preserves_simulated_selection(self):
        def success(*args):
            self.ctx.sims = 3
            return [.9, .3, .1]

        with patch.object(mod.C, "relic_values", side_effect=success):
            answer = self.pick()
        self.assertEqual((answer.index, answer.sims), (0, 3))
        self.assertNotEqual(answer.by, "默认")

    def test_active_resource_problem_is_not_hidden(self):
        self.sim.decision_issue.return_value = "模拟程序正在下载战斗资源"
        with patch.object(mod.C, "relic_values", return_value=[0.0] * 3):
            with self.assertRaisesRegex(mod.JudgeDown, "下载战斗资源"):
                self.pick()

    def test_simulator_failure_and_manual_stop_still_propagate(self):
        for exc, expected in [(mod.SimDown("模拟进程退出"), mod.JudgeDown),
                              (Stopped("人工停止"), Stopped)]:
            with self.subTest(exception=type(exc).__name__):
                with patch.object(mod.C, "relic_values", side_effect=exc):
                    with self.assertRaises(expected):
                        self.pick()
                self.assertFalse(self.judge._urgent.is_set())


    def test_reward_page_taps_fallback_and_records_relic(self):
        from longniang_pcr.maze import reward
        from longniang_pcr.ops.vision.reward import RewardView
        import numpy as np
        from longniang_pcr.maze.loop import Ctx, Loop, Page
        from longniang_pcr.maze.options import RunOptions
        from longniang_pcr.maze.state import INSIDE, LapResult, RunState

        state = RunState(stage=INSIDE)
        runner, eyes = Mock(), Mock()
        eyes.marks.return_value = [None] * 3
        eyes.relics.return_value = [11, 22, 33]
        eyes.relic_table = self.judge.relics
        eyes.choose_buttons.return_value = [(x, 610, 60, 25) for x in (250, 620, 990)]
        runner.tap.return_value = "tapped"
        eyes.reward_view.return_value = RewardView("relic_pick",1,"relic",(11,22,33),
            (np.ones(1),)*3,((280,622),(650,622),(1020,622)))
        runner.wait_leave.side_effect = lambda _p,_t,**kw: (kw["on_arrival"](NS(page="dlg_items")) or True)
        runner.observe.side_effect = [NS(page="relic_pick", img=Mock(), res=NS(name="relic_pick",known=True,wait=False,busy=False)),
                                      NS(page="finish", img=None, res=NS(name="finish"))]
        ctx = Ctx(runner, state, RunOptions(spend=False), {"maze": {}}, eyes=eyes, judge=self.judge)
        pages = {**reward.PAGES, "finish": Page(lambda _ctx, _seen: LapResult())}

        def late(*args):
            self.sim.decision_issue.return_value = mod.DECISION_TIMEOUT
            return [0.0] * 3

        with patch.object(mod.C, "relic_values", side_effect=late):
            Loop(ctx, pages).run()
        runner.tap.assert_called_once()
        self.assertEqual(state.relics, [33])

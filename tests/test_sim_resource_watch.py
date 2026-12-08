from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.judge.judge import Judge, JudgeDown
from longniang_pcr.judge.onet import Budget
from longniang_pcr.ops.stop import StopFlag, Stopped
from longniang_pcr.sim import gamedata as gd, request as req, simulator as simlib


class SimulationResourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.server_log = self.root / "sim.log"
        self.enterContext(patch.object(simlib, "cache_dir", return_value=self.root / "resources"))
        self.enterContext(patch.object(simlib.paths, "runtime_dir", return_value=self.root))
        self.sim = self.new_sim()
        unit = UnitBuild(100101, 20, 6, 3, [0] * 6, [20] * 4)
        self.account = Account(units={unit.unitId: unit}, source="A")
        self.battle = req.Battle(111, 5, (unit.unitId,), (unit.unitId,), (), 0, 44)
        self.now = 0.

    def new_sim(self):
        sim = simlib.Simulator({}, log=Mock(), cache_path=self.root / "cache.sqlite", server_log=self.server_log)
        self.addCleanup(sim.close)
        sim.status = simlib.SimStatus(simlib.READY, port=11111, program="test", data_versions=["fixture"])
        sim.server = Mock(log_file=self.server_log)
        unit = gd.Unit(100101, "测试角色", 1, 200, (), "", six=True)
        enemy = gd.Enemy(2001, "测试敌人", 2000, 10000)
        sim.gamedata = gd.GameData("fixture", ex_format=gd.EX_FORMAT, units={unit.id: unit},
                                   quests={111: gd.Quest(111, "normal", 1, 111, (enemy,), 511),
                                           222: gd.Quest(222, "normal", 1, 222, (enemy,), 611)})
        return sim

    def line(self, line):
        with self.server_log.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def post_watch(self, watch, seconds, line=None):
        self.now = float(seconds)
        if line is not None:
            self.line(line)
        watch(self.now)

    def call_sim(self, post):
        with patch.object(self.sim, "_post", side_effect=post), patch.object(simlib.time, "monotonic", side_effect=lambda: self.now):
            return self.sim.run([self.battle], self.account, use_cache=False, store=False)

    def test_slow_download_that_progresses_can_take_longer_than_three_minutes(self):
        def post(_body, timeout, watch, net):
            for sec in (45, 100, 205, 301):
                self.post_watch(watch, sec, f"file x{sec} downloaded from https://example.invalid in 200ms, bytes=24")
            return [{"Success": True}]
        self.assertTrue(self.call_sim(post)[0].ok)
        self.assertTrue(any("下载战斗资源" in call.args[0] for call in self.sim.log.say.call_args_list))

    def test_success_after_failure_resets_the_failure_clock(self):
        def post(_body, timeout, watch, net):
            self.post_watch(watch, 3, "download attempt 1/3 failed for https://example.invalid: HttpRequestException: network error")
            self.post_watch(watch, 174, "file resource downloaded from https://example.invalid in 800ms, bytes=24")
            self.post_watch(watch, 195)
            self.post_watch(watch, 225, "download attempt 1/3 failed for https://example.invalid: HttpRequestException: network error")
            self.post_watch(watch, 321, "file later downloaded from https://example.invalid in 700ms, bytes=20")
            return [{"Success": True}]
        self.assertTrue(self.call_sim(post)[0].ok)
        self.assertIsNone(self.sim.live_error)

    def test_continuous_failure_is_reported_to_the_task_at_180_seconds(self):
        def post(_body, timeout, watch, net):
            self.post_watch(watch, 1, "download attempt 1/3 failed for https://example.invalid: HttpRequestException: Connection refused (127.0.0.1:7890)")
            self.post_watch(watch, 120, "download attempt 2/3 failed for https://example.invalid: Exception: The operation was canceled.")
            self.post_watch(watch, 180)
            self.post_watch(watch, 181)
            self.fail("should have stopped the simulation")

        with self.assertRaisesRegex(simlib.SimNet, r"127\.0\.0\.1:7890.*180 秒.*接着打"):
            self.call_sim(post)
        with self.assertRaises(simlib.SimNet):
            self.sim.check_live()

    def test_expired_judgment_budget_and_exited_process_have_distinct_results(self):
        with patch.object(self.sim, "_post") as post:
            self.assertEqual(self.sim.run([self.battle], self.account, deadline=simlib.time.time() - 1), [None])
            post.assert_not_called()
        with (patch.object(simlib, "_send_watched", side_effect=URLError("closed")),
              patch.object(simlib, "RETRY_WAITS", ()),
              patch.object(simlib, "port_in_use", return_value=False)):
            with self.assertRaisesRegex(simlib.SimDown, "模拟程序中途退出") as err:
                self.sim.run([self.battle], self.account)
        self.assertNotIsInstance(err.exception, simlib.SimNet)
        self.assertFalse(self.sim.ready)

    def batch_events(self):
        return [c.kwargs for c in self.sim.log.event.call_args_list if c.args == ("sim_batch",)]

    def test_background_batch_returns_after_four_seconds_without_retrying(self):
        def compute(_request, timeout):
            time.sleep(min(4.0, timeout))
            if timeout < 4.0:
                raise TimeoutError("still computing")
            return [{"Success": True}]

        with patch.object(simlib, "_send", side_effect=compute) as sent:
            result = self.sim.run([self.battle], self.account, deadline=time.time() + .5, interrupt=lambda: False)
        sent.assert_called_once()
        self.assertTrue(result[0].ok)
        self.assertEqual([e["outcome"] for e in self.batch_events()], ["completed"])

    def test_live_decision_preempts_background_without_waiting_for_its_late_reply(self):
        judge = Judge(self.sim, self.account, {})
        waiting, release = threading.Event(), threading.Event()
        background = []
        front = replace(self.battle, seed=99)

        def send(request, _timeout):
            seed = json.loads(request.data)[0]["Settings"]["RandomSeed"]
            if seed == self.battle.seed:
                waiting.set()
                release.wait(3)
                return [{"Success": True}]
            return [{"Success": True}]

        def work():
            with judge._work:
                background.extend(self.sim.run([self.battle], self.account, interrupt=judge._urgent.is_set))

        with patch.object(simlib, "_send", side_effect=send) as sent:
            worker = threading.Thread(target=work)
            worker.start()
            try:
                self.assertTrue(waiting.wait(1))
                t0 = time.monotonic()
                budget = judge._budget("普通战斗", time.time())
                with judge._live(budget, "普通战斗"):
                    self.assertTrue(self.sim.run([front], self.account)[0].ok)
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertFalse(release.is_set())
                self.assertEqual(background, [None])
            finally:
                release.set()
                worker.join(2)
            self.assertTrue(self.sim._background_reply_slot.acquire(timeout=1))
            self.sim._background_reply_slot.release()
            self.assertEqual(sent.call_count, 2)
        self.assertNotIn(self.sim.key(self.battle, self.account, False), self.sim._memo)
        self.assertEqual([e["outcome"] for e in self.batch_events()], ["abandoned", "completed"])

    def test_service_fault_and_stop_are_separate_batch_outcomes(self):
        with (patch.object(simlib, "_send", side_effect=URLError("closed")),
              patch.object(simlib, "RETRY_WAITS", ()),
              patch.object(simlib, "port_in_use", return_value=True)):
            self.sim.begin_decision(time.time() + 1)
            with self.assertRaisesRegex(simlib.SimDown, "模拟程序没回答"):
                self.sim.run([self.battle], self.account)
            self.sim.end_decision()
        stop = StopFlag()
        self.sim.cancel_check = stop.check

        def press_stop(*_args):
            stop.set("你按了 F12")
            return [{"Success": True}]

        with patch.object(simlib, "_send", side_effect=press_stop):
            self.sim.begin_decision(time.time() + 1)
            with self.assertRaisesRegex(Stopped, "F12"):
                self.sim.run([self.battle], self.account)
            self.sim.end_decision()
        self.assertEqual([e["outcome"] for e in self.batch_events()], ["service_fault", "abandoned"])

    def test_unresponsive_background_reports_service_fault_without_redispatching(self):
        def wait_without_progress(_request, watch, **_kwargs):
            self.post_watch(watch, 71)

        with patch.object(simlib, "_send_watched", side_effect=wait_without_progress) as sent:
            with self.assertRaisesRegex(simlib.SimDown, "等了 71 秒没回答"):
                self.sim.run([self.battle], self.account, interrupt=lambda: False)
        sent.assert_called_once()
        self.assertEqual([e["outcome"] for e in self.batch_events()], ["service_fault"])

    def test_live_queue_has_deadline_and_respects_stop(self):
        judge = Judge(self.sim, self.account, {})
        judge._work.acquire()
        try:
            t0 = time.monotonic()
            with self.assertRaisesRegex(JudgeDown, "工作锁"), judge._live(Budget(time.time() + .08), "普通"):
                self.fail("锁被占用时不得开始模型计算")
            self.assertLess(time.monotonic() - t0, .3)
            self.assertFalse(judge._urgent.is_set())
            stop = StopFlag()
            self.sim.cancel_check = stop.check
            stop.set("停止键测试")
            with self.assertRaises(Stopped), judge._live(Budget(time.time() + 2), "普通"):
                self.fail("停止后不得开始模型计算")
            self.assertFalse(judge._urgent.is_set())
        finally:
            judge._work.release()

    def test_late_reply_and_first_resource_download_do_not_store_a_loss(self):
        arrived, release = threading.Event(), threading.Event()

        def slow(_request, _timeout):
            self.line("file fixture downloaded from https://example.invalid in 40ms, bytes=20")
            arrived.set()
            release.wait(1.5)
            return [{"Success": True}]

        with patch.object(simlib, "_send", side_effect=slow):
            self.sim.begin_decision(time.time() + .18)
            start = time.monotonic()
            self.assertEqual(self.sim.run([self.battle], self.account), [None])
            self.assertLess(time.monotonic() - start, .5)
            self.assertTrue(arrived.is_set())
            self.assertIn("下载", self.sim.decision_issue())
            self.assertEqual(self.sim.end_decision()["resource_download_s"], .04)
            self.assertFalse(self.sim._memo)
            self.assertEqual(self.batch_events()[-1]["outcome"], "foreground_expired")
            release.set()
            self.assertTrue(self.sim._reply_slot.acquire(timeout=1))
            self.sim._reply_slot.release()
            self.assertFalse(self.sim._memo)
        with patch.object(simlib, "_send", return_value=[{"Success": True}]):
            self.sim.begin_decision(time.time() + 1.0)
            self.assertTrue(self.sim.run([self.battle], self.account)[0].ok)
            self.sim.end_decision()
        self.sim.begin_decision(time.time() + 1.0)
        self.assertTrue(self.sim.run([self.battle], self.account)[0].ok)
        self.assertEqual(self.sim.end_decision()["cache_hits"], 1)

    def test_ordinary_timeout_is_retryable(self):
        def post(_body, timeout, watch, net):
            self.post_watch(watch, 71)

        with self.assertRaises(TimeoutError):
            self.call_sim(post)
        self.assertTrue(self.call_sim(lambda *_args, **_kwargs: [{"Success": True}])[0].ok)

    def test_http_retry_omits_only_the_request_confirmed_stuck_in_the_log(self):
        other = replace(self.battle, seed=99)
        sent = []

        def simulate(http, _watch):
            body = json.loads(http.data)
            sent.append([r["Settings"]["RandomSeed"] for r in body])
            if len(sent) == 1:
                self.line("battle stuck detected, request = " + json.dumps(body[0]))
                raise TimeoutError("local HTTP response was late")
            return [{"Success": True}]

        with (patch.object(simlib, "_send_watched", side_effect=simulate),
              patch.object(simlib, "port_in_use", return_value=True),
              patch.object(simlib, "RETRY_WAITS", (0.001,))):
            outcomes = self.sim.run([self.battle, other], self.account)
        self.assertEqual(sent, [[44, 99], [99]])
        self.assertEqual([o.ok for o in outcomes], [False, True])

    def test_stuck_deduplicates_only_exact_failed_request_in_a_mixed_batch(self):
        stuck, transient, okay = [replace(self.battle, seed=seed) for seed in (10, 11, 12)]
        error = {"Success": False, "Message": "System.Exception"}

        def post(body, timeout, watch, net):
            logged = {**body[0], "compiled_default": False}
            self.line("battle stuck detected, request = " + json.dumps(logged))
            self.line("battle stuck detected, request = " + json.dumps({**body[1], "LabyrinthAlphaRupee": 900}))
            return [error, error, {"Success": True}]

        with patch.object(self.sim, "_post", side_effect=post):
            outcomes = self.sim.run([stuck, transient, okay], self.account)
        self.assertEqual([o.ok for o in outcomes], [False, False, True])
        self.assertIn("卡", outcomes[0].message)
        self.assertEqual(outcomes[1].message, "System.Exception")
        self.assertTrue(any("约 60 秒后弃算" in c.args[0] for c in self.sim.log.say.call_args_list))
        with patch.object(self.sim, "_post", return_value=[{"Success": True}]) as post_again:
            outcomes = self.sim.run([stuck, transient, okay], self.account)
        self.assertEqual(len(post_again.call_args.args[0]), 1)
        self.assertEqual(post_again.call_args.args[0][0]["Settings"]["RandomSeed"], 11)
        self.assertEqual([o.ok for o in outcomes], [False, True, True])
        self.assertNotEqual(self.sim.key(stuck, self.account, False), self.sim.key(stuck, self.account, False, skills=True))

    def test_stop_interrupts_live_simulation_and_does_not_poison_request(self):
        stop = StopFlag()
        self.sim.cancel_check = stop.check

        def post(_body, timeout, watch, net):
            stop.set("你按了 F12")
            watch(1.)

        with self.assertRaisesRegex(Stopped, "F12"):
            self.call_sim(post)
        self.sim.cancel_check = None
        self.assertTrue(self.call_sim(lambda *_args, **_kwargs: [{"Success": True}])[0].ok)

    def test_old_warm_marker_runs_once_and_new_markers_are_reusable_per_account(self):
        uid = self.battle.team[0]
        data = self.sim.gamedata
        data.npc[uid] = gd.NpcBuild(10, 5, 2, (0,) * 6, 0, 0)
        data.lazy[uid] = ((gd.SUMMON, 101), (gd.MODE_CHANGE, 102))
        data.enemy_lazy[111] = ((2000, gd.SUMMON, 301),)
        data.skill_relics = (305,)
        self.sim.gamedata = gd.GameData.from_json(data.to_json())
        old_key = f"{self.sim.status.program}|{self.sim.data_key()}|{self.sim.account_fp(self.account)}"
        self.sim.state_file.write_text(json.dumps({"warm": old_key, "port": self.sim.status.port}), encoding="utf-8")
        self.assertFalse(self.sim.warm_ready(self.account))
        plan = self.sim.warm_plan(self.account, 5)
        self.assertTrue(all(it.battle.quest == 111 and it.battle.difficulty == 5 for it in plan))
        self.assertEqual(self.sim.warm_plan(self.account, 6), [])
        self.assertEqual({it.check.npc for it in plan if it.check and it.check.unit == uid}, {False, True})
        self.assertTrue(any(it.battle.relics == (305,) for it in plan))
        self.assertTrue(any(it.check and it.check.quest == 111 for it in plan))

        def run(battles, account, *, skills, **_kwargs):
            events = [[uid, 101, 2, 90], [2001, 301, 2, 90]] if skills else None
            return [req.Outcome(ok=True, result=1, frames=400, skills=events) for _ in battles]

        with patch.object(self.sim, "run", side_effect=run) as run_mock:
            self.assertTrue(self.sim.warm_up(self.account, 5))
            tries = [b for call in run_mock.call_args_list if call.kwargs["skills"]
                     for b in call.args[0] if b.team == (uid,)]
            self.assertGreater(len(tries), 3)
            self.assertIn("102", self.sim.warm_report.text())
            self.assertTrue(self.sim.warm_report.relic_ok)
            run_mock.reset_mock()
            self.assertTrue(self.sim.warm_up(self.account, 5))
            self.assertTrue(self.sim.warm_up(self.account, 6))
            run_mock.assert_not_called()
        after_restart = self.new_sim()
        after_restart.status.port += 1
        self.assertTrue(after_restart.warm_ready(self.account))
        self.assertFalse(after_restart.warm_ready(Account(units=self.account.units, source="B")))

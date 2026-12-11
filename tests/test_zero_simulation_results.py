from pathlib import Path
from tempfile import TemporaryDirectory
import json
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.judge import judge as mod, search
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.sim import gamedata as gd, simulator as simlib

IDS = list(range(100101, 100107))
ROWS = {"Success": True, "Result": 0, "BattleFrames": 600}


class ZeroResultsTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.log = Mock()
        self.sim = simlib.Simulator({}, log=self.log, cache_path=folder / "cache.sqlite", server_log=folder / "sim.log")
        self.addCleanup(self.sim.close)
        self.sim.server = Mock(log_file=None)
        self.sim.status = simlib.SimStatus(simlib.READY, port=11111, program="fixture", data_versions=["test"])
        self.sim.gamedata = gd.GameData("fixture", quests={
            q: gd.Quest(q, "normal", 1, q, (gd.Enemy(q, str(q), q, q * 1000),), 511) for q in range(100, 112)})
        account = Account(units={u: UnitBuild(u, 100, 5, 20, [0] * 6, [100] * 4) for u in IDS})
        self.judge = mod.Judge(self.sim, account, {"judge": {"seconds": {"开局": .6}}}, self.log)
        self.judge.gd = self.sim.gamedata
        self.judge.units = {u: str(u) for u in IDS}
        self.enterContext(patch.dict(search._RATE, clear=True))
        self.enterContext(patch.object(simlib, "port_in_use", return_value=True))
        self.enterContext(patch.object(mod, "OPENING_ZERO_RETRY", .8))

    def test_late_opening_first_batch_then_one_real_probe_recovers(self):
        release = threading.Event()
        requests = []
        def send(request, _timeout):
            batch = json.loads(request.data)
            requests.append(batch)
            if len(requests) == 1:
                release.wait(2)
            return [ROWS] * len(batch)
        def event(name, **payload):
            if name == "opening_zero_retry" and payload["phase"] == "start":
                release.set()
        self.log.event.side_effect = event
        with patch.object(simlib, "_send", side_effect=send):
            try:
                result = self.judge.opening("测试", 5000, only=IDS)
            finally:
                release.set()
        probes = [c.kwargs for c in self.log.event.call_args_list if c.args == ("opening_zero_retry",)]
        self.assertEqual([p["phase"] for p in probes], ["start", "done"])
        self.assertEqual(probes[-1]["valid"], 2)
        self.assertEqual(len(result.teams[0]), 3)
        self.assertTrue(set(result.teams[0]) <= set(IDS))
        self.assertIn("未与其它队伍比较", result.reason)
        self.assertEqual(len(requests), 2)

    def test_zero_results_retries_only_once_then_preserves_screen(self):
        baseline = mod.O.QuickResult([])
        with (patch.object(mod.O, "quick_guild", return_value=baseline),
              patch.object(mod.O.Bench, "probe", return_value={"battles": 0}) as probe):
            with self.assertRaisesRegex(mod.JudgeDown, "一次限时补验.*保留选人现场"):
                self.judge.opening("测试", 5000, only=IDS)
        probe.assert_called_once()

    def test_invalid_battle_reply_is_not_an_opening_loss_or_evidence(self):
        bench = mod.O.Bench(self.sim, self.judge.account, self.judge.gd, mod._NoGuild(), 5,
                            [100], members=IDS)
        trio = tuple(IDS[:3])
        bench.ev.memo[(bench.team(trio), 100, mod.O.S0[0])] = NS(ok=False, result=None)
        self.assertIsNone(bench.seconds(trio, 100))
        self.assertEqual(bench.row(trio)["battles"], 0)

    def test_boss_does_not_rank_teams_whose_replies_failed(self):
        bad, good = tuple(IDS[:3]), tuple(IDS[3:])
        seed = mod.B.S0[0]
        book = mod.B.BossBook(NS(memo={
            (bad, 100, seed): NS(ok=False), (good, 100, seed): NS(ok=True), (bad, 101, seed): NS(ok=True),
        }), 100)
        self.assertEqual(book.teams(), [good])

    def test_fatal_simulator_or_user_stop_does_not_fall_back_to_probe(self):
        for exc, expected in ((mod.SimDown("模拟进程退出"), mod.JudgeDown), (Stopped("用户停止"), Stopped)):
            with self.subTest(exc=exc):
                with (patch.object(mod.O, "quick_guild", side_effect=exc),
                      patch.object(mod.O.Bench, "probe") as probe):
                    with self.assertRaises(expected):
                        self.judge.opening("测试", 5000, only=IDS)
                probe.assert_not_called()

    def test_unit_mark_and_event_temporary_zero_result_use_first_valid_option(self):
        state = NS(roster=[], relics=[])
        ctx = NS(sims=0)
        option = NS(pick="random", count=2, describe=lambda: "test")
        with (patch.object(self.judge, "_ctx", return_value=ctx),
              patch.object(mod.C, "find_bases"),
              patch.object(mod.C, "unit_values", return_value=[0., 0.]),
              patch.object(mod.C, "mark_values", return_value=[0., 0.]),
              patch.object(mod.P, "pool", return_value=list(IDS)),
              patch.object(self.sim, "decision_issue", return_value=mod.DECISION_TIMEOUT)):
            picked = [self.judge.pick_unit(state, [None, IDS[0], IDS[1]]),
                      self.judge._mark_like(state, [None, option, option], ["？", "A", "B"], "印记", "印记"),
                      self.judge.pick_event(state, [None, *list(mod.P.ROLES)[:2]])]
        self.assertEqual([(c.index, c.by) for c in picked], [(1, "默认")] * 3)

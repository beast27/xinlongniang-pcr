import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.judge import Judge, JudgeDown, NormalTeamTimeout
from longniang_pcr.judge import judge as judge_module
from longniang_pcr.judge import search
from longniang_pcr.maze import team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, INSIDE, RunState
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.stop import StopFlag, Stopped
from longniang_pcr.sim import gamedata as gd, simulator as simlib


ROSTER = list(range(100101, 100115))
ON_SCREEN = tuple(ROSTER[6:11])
OUTCOME = {"Success": True, "Result": 0, "BattleFrames": 600}


class NormalTeamTimeoutTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.log = Mock()
        self.log_file = folder / "sim.log"
        self.sim = simlib.Simulator({}, log=self.log, cache_path=folder / "cache.sqlite", server_log=self.log_file)
        self.addCleanup(self.sim.close)
        self.sim.status = simlib.SimStatus(simlib.READY, port=11111, program="fixture", data_versions=["test"])
        self.sim.server = Mock(log_file=self.log_file)
        self.sim.gamedata = gd.GameData("fixture", quests={
            q: gd.Quest(q, "normal", 2, q, (gd.Enemy(q, str(q), q, q * 1000),), 521) for q in range(100, 136)})
        account = Account(units={u: UnitBuild(u, 100, 5, 20, [0] * 6, [100] * 4) for u in ROSTER})
        self.judge = Judge(self.sim, account, {"judge": {"seconds": {"普通战斗": .26}}}, self.log)
        self.judge.gd = self.sim.gamedata
        self.state = RunState(stage=INSIDE, area=2, col=1, roster=ROSTER[:], fight=Fight(kind="normal"))
        self.release = threading.Event()
        self.enterContext(patch.dict(search._RATE, clear=True))
        self.enterContext(patch.object(simlib, "port_in_use", return_value=True))
        self.enterContext(patch.object(judge_module, "NORMAL_REPLY_GRACE", .30))
        self.calls = []

    def events(self, name):
        return [call.kwargs for call in self.log.event.call_args_list if call.args == (name,)]

    def record(self, request):
        batch = json.loads(request.data)
        self.calls.append(batch)
        return [OUTCOME] * len(batch)

    def page(self):
        screen = TeamScreen(tab="all", one_screen=True, member_units=list(ON_SCREEN), member_lent=[False] * 5,
                            members=[(500 + i, 600, 10, 20) for i in range(5)],
                            cards=[ListCard(i, u, u in ON_SCREEN, False, (i, 200, 10, 20), 200)
                                   for i, u in enumerate(ROSTER)])
        runner = Mock(log=self.log, hands=None, hand_asks=[])
        runner.tap.return_value = "tapped"
        eyes = Mock()
        eyes.names.name.side_effect = str
        eyes.team.return_value = screen
        return Ctx(runner, self.state, RunOptions(), {}, self.judge, eyes), NS(img=object(), page="dlg_team")

    def test_211818_legacy_batch_expires_then_new_small_probe_is_received_during_recovery(self):
        _, generic = self.judge._fight_quests(self.state)
        t0 = time.time()
        budget = self.judge._budget("普通战斗", t0)

        def legacy_send(request, _timeout):
            result = self.record(request)
            self.release.wait(2)
            return result

        with patch.object(simlib, "_send", side_effect=legacy_send):
            try:
                quests, _ = self.judge._fight_quests(self.state)
                with self.assertRaisesRegex(JudgeDown, "未在本次判断时限内"), self.judge._live(budget, "普通战斗"):
                    self.judge._one(self.judge.situation(self.state), quests, generic, [], budget, t0)
                self.assertEqual([len(b) for b in self.calls], [24])
                self.assertFalse(self.events("sim_team_recovery"))
            finally:
                self.release.set()
            self.assertTrue(self.sim._reply_slot.acquire(timeout=1))
            self.sim._reply_slot.release()
        self.release.clear()
        self.calls.clear()
        self.log.reset_mock()
        ctx, seen = self.page()

        def recovery_event(name, **_data):
            if name == "sim_team_recovery":
                ctx.r.tap.assert_not_called()
                self.release.set()

        self.log.event.side_effect = recovery_event
        with patch.object(simlib, "_send", side_effect=legacy_send):
            team.on_team(ctx, seen)
        ctx.r.tap.assert_not_called()
        self.assertEqual(self.state.fight.teams, [list(ON_SCREEN)])
        self.assertEqual([len(b) for b in self.calls], [6])
        self.assertEqual({r["LabyrinthQuestId"] for r in self.calls[0]}, set(range(130, 136)))
        self.assertEqual({r["Settings"]["RandomSeed"] for r in self.calls[0]}, {search.SEEDS[0]})
        event = self.events("normal_team_decision")[0]
        self.assertEqual((event["first_batch"], event["valid_at_deadline"], event["recovery"]), (6, 0, "verified"))
        self.assertGreater(event["first_valid_seconds"], budget.deadline - t0)
        team.on_team(ctx, seen)
        self.assertIn("战斗开始", ctx.r.tap.call_args.args[2])

    def test_211942_tail_timeout_keeps_verified_team_without_recovery(self):
        def send(request, _timeout):
            result = self.record(request)
            if len(self.calls) > 1:
                self.release.wait(2)
            return result

        with patch.object(simlib, "_send", side_effect=send):
            try:
                answer = self.judge.team(self.state, current=ON_SCREEN)
                self.assertEqual(answer.teams, [list(ON_SCREEN)])
                self.assertEqual(len(self.calls[0]), 6)
                self.assertGreater(len(self.calls[1]), 6)
                self.assertEqual([e["outcome"] for e in self.events("sim_batch")], ["completed", "foreground_expired"])
                self.assertFalse(self.events("sim_team_recovery"))
                diag = self.events("normal_team_decision")[0]
                self.assertEqual((diag["valid_at_deadline"], diag["recovery"]), (1, "none"))
            finally:
                self.release.set()
            self.assertTrue(self.sim._reply_slot.acquire(timeout=1))
            self.sim._reply_slot.release()

    def test_continuous_timeout_waits_once_and_saves_the_page_without_taps(self):
        ctx, seen = self.page()

        def send(request, _timeout):
            result = self.record(request)
            self.release.wait(2)
            return result

        with patch.object(simlib, "_send", side_effect=send):
            try:
                with self.assertRaisesRegex(Halt, "普通战首批和补验均未返回"):
                    team.on_team(ctx, seen)
                ctx.r.tap.assert_not_called()
                ctx.r.swipe.assert_not_called()
                self.log.shot.assert_called_with(seen.img, "team_sim_timeout", png=True)
                self.assertEqual([len(b) for b in self.calls], [6])
                self.assertEqual(len(self.events("sim_team_recovery")), 1)
                self.assertEqual(self.events("normal_team_decision")[0]["recovery"], "expired")
            finally:
                self.release.set()
            self.assertTrue(self.sim._reply_slot.acquire(timeout=1))
            self.sim._reply_slot.release()

    def test_recovery_waits_for_previous_foreground_request_before_sending(self):
        held = self.sim._reply_slot.acquire(timeout=1)
        self.assertTrue(held)

        def event(name, **data):
            nonlocal held
            if name == "sim_team_recovery":
                self.assertEqual(data["waiting"], "slot_or_send")
                self.assertFalse(self.calls)
                self.sim._reply_slot.release()
                held = False

        self.log.event.side_effect = event
        try:
            with patch.object(simlib, "_send", side_effect=lambda request, _timeout: self.record(request)):
                answer = self.judge.team(self.state, current=ON_SCREEN)
            self.assertEqual(answer.teams, [list(ON_SCREEN)])
            self.assertEqual([len(b) for b in self.calls], [6])
        finally:
            if held:
                self.sim._reply_slot.release()

    def test_lost_screen_team_uses_legal_prior_and_rejects_partial_results(self):
        self.state.fight.lost = [list(ON_SCREEN)]
        with patch.object(self.judge, "_prior", return_value={u: 10 for u in ON_SCREEN}):
            with patch.object(simlib, "_send", side_effect=lambda request, _timeout: self.record(request)[:-1] + [{"Success": False}]):
                answer = self.judge.team(self.state, current=ON_SCREEN)
        self.assertFalse(answer.teams)
        self.assertEqual([len(b) for b in self.calls], [6])
        self.assertTrue(all(tuple(p["unitId"] for p in r["PlayerList"]) != ON_SCREEN for r in self.calls[0]))
        diag = self.events("normal_team_decision")[0]
        self.assertEqual((diag["candidate_source"], diag["valid_at_deadline"]), ("prior", 0))

    def test_download_process_exit_and_manual_stop_keep_their_own_errors(self):
        for case, error, message in (("download", JudgeDown, "下载战斗资源"), ("exit", JudgeDown, "模拟程序中途退出"),
                                     ("stop", Stopped, "F12")):
            with self.subTest(case=case):
                self.log.reset_mock()
                self.log_file.write_text("", encoding="utf-8")
                stop = StopFlag()
                self.sim.cancel_check = stop.check
                self.release.clear()

                def send(request, _timeout):
                    result = self.record(request)
                    if case == "download":
                        self.log_file.write_text("download attempt 1/3 failed for https://example.invalid: connection refused\n",
                                                 encoding="utf-8")
                    if case == "stop":
                        stop.set("F12")
                    self.release.wait(2)
                    return result

                with patch.object(simlib, "_send", side_effect=send), patch.object(simlib, "port_in_use", return_value=case != "exit"):
                    try:
                        with self.assertRaisesRegex(error, message) as raised:
                            self.judge.team(self.state, current=ON_SCREEN)
                        self.assertNotIsInstance(raised.exception, NormalTeamTimeout)
                        self.assertFalse(self.events("sim_team_recovery"))
                    finally:
                        self.release.set()
                    self.assertTrue(self.sim._reply_slot.acquire(timeout=1))
                    self.sim._reply_slot.release()

    def test_recorded_runs_distinguish_first_batch_from_tail_timeout(self):
        source = os.environ.get("LNPCR_BOSS_REPLAY_LOCAL")
        if not source:
            self.skipTest("需要本机的 21:18 与 21:19 日志")
        laps = Path(source) / "logs/laps"

        def rows(folder):
            path = laps / folder / "events.jsonl"
            if not path.is_file():
                self.skipTest(f"回放日志已轮转：{folder}")
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

        before = rows("20261209-211703_01_maze")
        hit = [e for e in before if e["kind"] == "sim_batch" and not e["background"]]
        self.assertEqual([(e["battles"], e["outcome"]) for e in hit], [(24, "foreground_expired")])
        self.assertFalse(any(e["kind"] == "team_plan" for e in before))
        next_run = rows("20261209-211851_01_maze")
        retry = next(i for i, e in enumerate(next_run) if e["kind"] == "team_plan" and e["battle"] == "normal")
        hit = [e for e in next_run[:retry] if e["kind"] == "sim_batch" and not e["background"]]
        self.assertEqual((hit[0]["battles"], hit[0]["outcome"]), (24, "completed"))
        self.assertEqual((hit[-1]["battles"], hit[-1]["outcome"]), (72, "foreground_expired"))
        self.assertEqual(next_run[retry]["sims"], 282)

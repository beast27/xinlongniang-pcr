from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from longniang_pcr import config, paths, profiles
from longniang_pcr.account.store import Account
from longniang_pcr.maze import opening_account
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.session import Session
from longniang_pcr.maze.state import CONFIRMED, LapResult, RunState
from longniang_pcr.sim.gamedata import GameData, Relic
from longniang_pcr.ui import console, history, runlog
from tools import features
from tools.gui import Job, Launcher


class ProfileHistoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, "PROJECT_ROOT", self.root))
        self.enterContext(patch.object(opening_account, "runtime_dir", return_value=self.root / "runtime"))
        (self.root / "runtime").mkdir()
        self.gui = Launcher(self.root, prefs_path=self.root / "runtime" / "gui_prefs.json")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_account_selection_changes_role_data_settings_and_stats(self):
        opening_account.save("first", "test-password")
        first = self.gui.profile()
        self.assertEqual(first.key, profiles.LEGACY)
        first.account.parent.mkdir()
        Account(talent_levels={1: 4}, ex5=[{"id": 123}]).save(first.account)
        self.gui.save_prefs(RunOptions(opening_tries=9), {"opening_tries": 9})
        self.gui.set_flag("join_anim")
        (self.root / "config").mkdir()
        (self.root / "config" / "settings.json").write_text('{"sim":{"port":12345},"account":{"alpha_all":true}}', encoding="utf-8")

        self.assertTrue(self.gui.change_opening_account({"username": "second", "password": "test-password"})["ok"])
        second = self.gui.profile()
        self.assertNotEqual(second.root, first.root)
        self.assertFalse(second.account.exists())
        self.assertIsNone(self.gui.sim.account())
        self.assertEqual(self.gui.load_prefs()["opening"], {})
        self.assertTrue(self.gui.load_prefs()["flags"]["join_anim"])
        self.assertFalse(config.load(second)["account"]["alpha_all"])
        self.assertEqual(config.load(second)["sim"]["port"], 12345)
        Account(talent_levels={1: 8}).save(second.account)
        self.gui.save_prefs(RunOptions(opening_tries=4), {"opening_tries": 4})
        runlog.save_run(second.root, {"games": [{"id": "second", "number": 1}], "key": "maze", "started": time.time()})
        self.assertEqual(self.gui.stats()["games"][0]["id"], "second")

        opening_account.select("first")
        self.assertEqual(self.gui.load_prefs()["opening"]["opening_tries"], 9)
        self.assertEqual(self.gui.sim.account().talent_levels[1], 4)
        self.assertEqual(self.gui.sim.account().ex5[0]["id"], 123)
        self.assertEqual(self.gui.stats()["games"], [])
        with patch.dict(os.environ, {profiles.ENV: second.key}):
            self.assertEqual(profiles.current().account, second.account)
            self.assertEqual(runlog.laps_root(), second.root / "logs" / "laps")
        opening_account.select("second")
        self.assertEqual(self.gui.load_prefs()["opening"]["opening_tries"], 4)
        self.assertEqual(self.gui.sim.account().talent_levels[1], 8)

    def test_recovers_old_game_details_and_never_counts_an_estimate_as_actual(self):
        started = datetime(2026, 12, 6, 16, 40, 59).timestamp()
        ended = datetime(2026, 12, 6, 19, 3, 6).timestamp()
        text = ("  第 1 趟 暮光流星群：打通了；31 格，赢 普通 6、极难 7，输 0 场；实得 50,800 分；41 分钟\n"
                "  第 2 趟 暮光流星群：没到分，撤退重打；30 格，赢 普通 6，输 0 场；估分 49,400；32 分钟")
        folder = self.root / "logs" / "laps" / "20261206-190158_03_maze"
        folder.mkdir(parents=True)
        (folder / "events.jsonl").write_text('\n'.join(json.dumps(e) for e in [
            {"kind": "lap", "trip": 3, "guild": "暮光流星群"},
            {"kind": "halt", "why": "没看到出发成功"}
        ]), encoding="utf-8")
        runlog.save_run(self.root, {"key": "maze", "started": started, "ended": ended, "text": text})
        battles = [
            {"时间": "2026-12-06 17:00:00", "局": 1, "层": 3, "结果": True, "种类": "首领战", "敌人": "冰霜魔狼"},
            {"时间": "2026-12-06 18:18:56", "局": 1, "层": 5, "结果": True, "种类": "首领战", "敌人": "炸脖龙",
             "加入人数": 50, "遗物": [1, {"系列": "加速", "标记": 5}]},
        ]
        (self.root / "logs" / "battles.jsonl").write_text("\n".join(json.dumps(e) for e in battles), encoding="utf-8")
        catalog = GameData(version="fixture", marks={1: "加速", 2: "削弱"},
                           mark_thresholds={1: (4, 9, 15), 2: (4, 9, 15)},
                           relics={1: Relic(1, "加速玉饰", 1, 1, 4, 1800, "")})
        games = history.games_for_runs(self.root, runlog.run_records(self.root), catalog)
        self.assertEqual(len(games), 2)
        lost, won = games
        self.assertIsNone(lost["actual_score"])
        self.assertEqual(won["actual_score"], 50800)
        self.assertEqual((won["characters"], won["relics"]), (50, 2))
        self.assertEqual(won["bosses"], {"3": "冰霜魔狼", "5": "炸脖龙"})
        self.assertEqual(won["strength"], {"加速": {"marks": 9, "level": 2}, "削弱": {"marks": 0, "level": 0}})
        self.assertEqual(history.actual_stats(games), {"cleared": 1, "uncleared": 1, "scored": 1, "avg_score": 50800,
                                                       "best_score": 50800, "avg_seconds": 2460, "timed": 1})

    def test_resume_preserves_one_game_and_replaces_an_interrupted_result(self):
        first = {"key": "maze", "started": 100, "ended": 110, "text": "",
                 "games": [{"id": "same", "number": 1, "at": 100, "cleared": False}]}
        second = {"key": "maze", "started": 200, "ended": 220, "text": "",
                  "games": [{"id": "same", "number": 1, "at": 200, "cleared": True, "actual_score": 50000, "seconds": 30}]}
        games = history.games_for_runs(self.root, [second, first])
        self.assertEqual(len(games), 1)
        self.assertEqual(history.actual_stats(games)["uncleared"], 0)
        self.assertEqual(history.actual_stats(games)["avg_seconds"], 30)

    def test_completed_game_reports_settlement_inventory_and_skips_unstarted_attempts(self):
        catalog = GameData(version="fixture", marks={1: "加速"}, mark_thresholds={1: (4, 9, 15)},
                           relics={1: Relic(1, "加速玉饰", 1, 1, 9, 1800, "")})
        log = Mock()
        owner = SimpleNamespace(judge=SimpleNamespace(gd=catalog), log=log, trips=2)
        with patch("longniang_pcr.maze.session.console.progress") as progress:
            Session._record_game(owner, RunState(), reason="尚未出发")
            self.assertFalse(progress.called)
            state = RunState(stage=CONFIRMED, guild="暮光流星群", defeated_bosses={3: "厄勒克特拉夫人", 5: "奇美拉"},
                             settlement_relics=[1], relics=[1, 1], took_over=True, played_before=60)
            state.hud.chars, state.hud.relics = 56, 1
            Session._record_game(owner, state, LapResult(cleared=True, actual_score=51200, seconds=120))
        game = progress.call_args.kwargs["stats_game"]
        self.assertEqual(game["strength"], {"加速": {"level": 2, "marks": 9}})
        self.assertEqual((game["actual_score"], game["characters"], game["relics"], game["seconds"]), (51200, 56, 1, 180))
        self.assertEqual(game["bosses"]["5"], "奇美拉")
        log.event.assert_called_once_with("game_summary", **game)

    def test_gui_saves_game_details_without_relying_on_retained_lap_logs(self):
        profile = profiles.for_key(self.root, profiles.LEGACY)
        job = Job(features.MAZE, Mock(), self.root / "stop.flag", profile)
        self.gui.job = job
        fixture = {"id": "complete", "number": 1, "at": time.time(), "cleared": True,
                   "actual_score": 49700, "seconds": 42, "relics": 15, "bosses": {"3": "冰霜魔狼"}}
        self.gui._take_line(console.PROGRESS_MARK + json.dumps({"stats_game": fixture}))
        self.gui._record(job, 0, 1)
        self.assertNotIn("stats_game", self.gui.facts)
        self.assertEqual(self.gui.stats()["games"], [fixture])

    def test_clear_stats_keeps_raw_logs_and_other_profile_records(self):
        profile = profiles.for_key(self.root, "a" * 32)
        other = profiles.for_key(self.root, "b" * 32)
        runlog.save_run(profile.root, {"key": "maze", "text": "delete", "started": time.time()})
        runlog.save_run(other.root, {"key": "maze", "text": "keep", "started": time.time()})
        profile.guilds.parent.mkdir(parents=True)
        profile.guilds.write_text("{}", encoding="utf-8")
        raw = profile.root / "logs" / "summary.txt"
        raw.write_text("raw log", encoding="utf-8")
        with patch.object(self.gui, "profile", return_value=profile):
            self.assertFalse(self.gui.clear_stats(other.key)[0])
            self.assertTrue(self.gui.clear_stats(profile.key)[0])
        self.assertEqual(runlog.run_records(profile.root), [])
        self.assertFalse(profile.guilds.exists())
        self.assertEqual(raw.read_text(encoding="utf-8"), "raw log")
        self.assertEqual(runlog.run_records(other.root)[0]["text"], "keep")

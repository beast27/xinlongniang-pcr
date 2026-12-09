import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from time import monotonic
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.judge.judge import Judge
from longniang_pcr.maze import battle, map as maze_map, openingmap
from longniang_pcr.maze.eyes import Eyes
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import Fight, INSIDE, RunState
from longniang_pcr.ops.imgio import imread
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.sim.gamedata import GameData


REAL = os.environ.get("LNPCR_BOSS_REPLAY_LOCAL")


@unittest.skipUnless(REAL, "需要本机刷开局日志和起点截图")
class OpeningBossReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(REAL).resolve()
        cls.laps = []
        for name in ("20261209-041635_01_maze", "20261209-060048_02_maze", "20261209-063440_03_maze"):
            folder = root / "logs/laps" / name
            if not folder.is_dir():
                continue
            rows = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            snapshot = next(e["snapshot"] for e in rows if e["kind"] == "opening_map_handoff")
            icons = [e["shot"] for e in rows if e["kind"] == "tap" and "进度条上的首领图标" in e.get("label", "")]
            visual = [e["name"] for e in rows if e["kind"] == "scout"]
            assert len(visual) == len(icons) == 2
            cls.laps.append((name, folder, snapshot, icons, visual))
        if not cls.laps:
            raise unittest.SkipTest("刷开局快照样本已轮转")
        cls.gd = GameData.load(next((root / "data/gamedata").glob("cn_*.json")))
        cls.vision = Eyes(PageBook(root / "assets/pages"), None, None, {})

    def test_real_snapshots_with_missing_ambiguous_stale_and_conflicting_evidence(self):
        for name, folder, snapshot, icons, visual in self.laps:
            for case in ("both", "missing3", "missing5", "ambiguous5", "wrong_lap", "expired", "account_changed",
                         "manual_entry", "rejoin", "visual_conflict"):
                with self.subTest(lap=name, case=case):
                    self.replay(case, folder, snapshot, icons, visual)

    def replay(self, case, folder, snapshot, icons, visual):
        s = RunState(area=1, stage=INSIDE, game_id=snapshot["game_id"], guild=snapshot["guild"])
        first = next(shot for shot in sorted((folder / "shots").glob("*_map_*")) if shot.name < icons[0])
        img = imread(first)
        seen = NS(img=img, page="map")
        view = self.vision.map_view(img)
        supplied = deepcopy(snapshot)
        r = Mock(hands=None, hand_asks=[])
        r.tap.return_value = "tapped"
        judge = Judge(None, None, {}, r.log)
        judge.gd = self.gd
        c = Ctx(r, s, RunOptions(brush_before=True), {"maze": {"difficulty": 5}}, judge, Mock(wraps=self.vision))
        c.eyes.boss_icon.return_value = True
        if case == "wrong_lap":
            supplied["game_id"] = "other"
        if case.startswith("missing"):
            next(b for b in supplied["blocks"] if b["area"] == int(case[-1]) and b["type"] == 8)["quest"] = None
        if case == "ambiguous5":
            node = next(b for b in supplied["blocks"] if b["area"] == 5 and b["type"] == 8)
            supplied["blocks"].append({**node, "id": 99999, "row": node["row"] + 1})
        c.services.update(prepared_opening=True, opening_map=supplied,
                          opening_boss_handoff=("revision", monotonic() - (1000 if case == "expired" else 0)))
        if case == "manual_entry":
            c.services["opening_boss_hands"] = 1
        if case == "rejoin":
            s.rejoin = True
        with patch.object(openingmap, "current_account", return_value=case != "account_changed"):
            maze_map._opening_bosses(c, view)
            have = set(s.opening_bosses)
            expected = {
                "both": {3, 5}, "missing3": {5}, "missing5": {3}, "ambiguous5": {3},
                "wrong_lap": set(), "expired": set(), "account_changed": set(), "manual_entry": set(), "rejoin": set(),
                "visual_conflict": {3, 5},
            }[case]
            self.assertEqual(have, expected)
            c.eyes.boss_icon.side_effect = self.vision.boss_icon
            c.judge.precompute = Mock()
            for _ in range(2):
                if maze_map._wants_scout(c) and maze_map._scout(c, seen):
                    c.eyes.monster.return_value = {"name": visual[s.tmp.scout_step]}
                    maze_map.on_monster(c, seen)
            taps = [call.args[2] for call in r.tap.call_args_list if "进度条上的首领图标" in call.args[2]]
            self.assertEqual(len(taps), 2 - len(have))
            results = {}
            for area, name in zip((3, 5), visual):
                s.area, s.fight = area, Fight(kind="boss")
                expected_quest = judge.quest_of("boss", area, name)
                seen_name = None
                if case == "visual_conflict" and area == 5:
                    other = next(q for q in self.gd.quests_for("boss", 5, 5) if q.id != expected_quest)
                    expected_quest, seen_name = other.id, other.main.name
                c.eyes.enemy.return_value = {"name": seen_name}
                self.assertTrue(battle._read_enemy(c, seen, s.fight))
                self.assertEqual(s.fight.quest, expected_quest)
                results[area] = s.fight.quest
            if case == "visual_conflict":
                self.assertNotIn(5, s.opening_bosses)
            if os.environ.get("LNPCR_REPLAY_REPORT"):
                print(folder.name, case, "snapshot", sorted(have), "icons", len(taps), "quests", results)

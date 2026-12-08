"""离线重放刷开局交接、首领拓扑和第五层路线耗时。"""
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import os
import unittest

from longniang_pcr.maze import map as maze_map, opening, openingmap, route
from longniang_pcr.maze.eyes import Eyes
from longniang_pcr.maze.loop import Ctx, Page
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.session import Session
from longniang_pcr.maze.state import CONFIRMED, INSIDE, LapResult, RunState
from longniang_pcr.maze.survey import Survey
from longniang_pcr.ops import imgio
from longniang_pcr.ops.vision import tiles
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.ops.vision.routes import EDGE_THR
from test_maze_offline_acceptance import frame, mock_runner

LAPS = ("20261208-225806_01_maze", "20261208-233447_02_maze")


def visual_map(row):
    m = route.AreaMap(area=row["area"], complete=True)
    for col, entries in row["rows"].items():
        for ly, kind in entries.items():
            m.set_tile(int(col), int(ly), kind, bool(kind))
    for col, entries in row["edges"].items():
        m.add_edges(int(col), {tuple(map(int, edge.split(">"))): weight for edge, weight in entries.items()})
    return m


class RouteTimeTests(unittest.TestCase):
    def test_common_boss_needs_no_timing_samples(self):
        m = route.AreaMap(area=5, complete=True)
        m.set_tile(1, 316, "extreme", True)
        m.set_tile(1, 516, "normal", True)
        m.set_tile(2, 416, "boss", True)
        m.add_edges(1, {(316, 416): 1, (516, 416): 1})
        values = route.tile_values(None, 0, 5)
        current = route.best_route(m, 1, [316, 516], EDGE_THR, values)
        samples = {"normal": [20, 30], "extreme": [50, 60]}
        kwargs = (m, 1, [316, 516], EDGE_THR, current, route.Need(), values, 50_000, 49_500, 5)
        shadow = route.score_shadow(*kwargs, samples)
        self.assertEqual(shadow["time_comparison"]["same_cells"], [[2, 416, "boss"]])
        self.assertEqual(shadow["time_comparison"]["delta_seconds"], -30)
        self.assertEqual(shadow["proposal"]["path"][0], (1, 516))
        shadow = route.score_shadow(*kwargs, {"normal": [20, 30]})
        self.assertEqual(shadow["proposal"]["path"][0], (1, 316))
        self.assertEqual(shadow["time_comparison"]["missing"], ["extreme"])
        shadow = route.score_shadow(*kwargs[:-3], 48_000, 49_500, 5, samples)
        self.assertEqual(shadow["proposal"]["path"][0], (1, 316))


@unittest.skipUnless(os.environ.get("LNPCR_REPLAY_LOCAL"), "需要指定便携版的实跑日志")
class OpeningMapReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PageBook("assets/pages")
        cls.laps = {}
        for lap in LAPS:
            folder = Path(os.environ["LNPCR_REPLAY_LOCAL"]) / "logs" / "laps" / lap
            events = [json.loads(line) for line in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            handoff = next(e for e in events if e["kind"] == "opening_map_handoff")
            areas = {}
            for i, row in enumerate(events):
                if row["kind"] != "survey_done":
                    continue
                prev = events[:i]
                drags = [e for e in prev if e["kind"] == "swipe" and e.get("page") == "map"][-row["drags"]:]
                after = next(e for e in events[i:] if e["kind"] == "tap" and e.get("page") == "map")
                before = next(e for e in reversed(prev) if e["kind"] == "tiles" and e["area"] == row["area"])
                settled = next(e for e in drags if "把地图拖回" in e["label"])
                last_view = next(e for e in reversed(prev) if e["kind"] == "survey_view" and e["complete"])
                areas[row["area"]] = SimpleNamespace(row=row, before=before, drags=drags, last_view=last_view,
                                                    first=drags[0]["shot"], same_view=after["shot"], end=settled["shot"])
            cls.laps[lap] = folder, events, handoff, areas

    def test_two_laps_preserve_historical_differences_and_verify_boss_entrances(self):
        for lap, (folder, events, handoff, areas) in self.laps.items():
            snapshot = handoff["snapshot"]
            self.assertEqual(handoff["game_id"], snapshot["game_id"])
            self.assertEqual(snapshot["game_id"], next(e["id"] for e in events if e["kind"] == "game_summary"))
            quests = openingmap.quest_coverage(snapshot)
            self.assertEqual({k: (v["provided"], v["nodes"]) for k, v in quests.items()},
                             {"normal": (0, 29), "extreme": (0, 6), "boss": (2, 2)})
            for area, record in areas.items():
                with self.subTest(lap=lap, area=area):
                    visual = visual_map(record.row)
                    historic = next(e for e in events if e["kind"] == "opening_map_shadow" and e["area"] == area)
                    comparison, _ = openingmap.compare(snapshot, visual, record.row["starts"], EDGE_THR)
                    server, _, _ = openingmap.project(snapshot, area)
                    self.assertEqual(historic["visual_drags"], record.row["drags"])
                    self.assertEqual(comparison["matched"], area in (1, 2, 4))
                    if area < 5:
                        self.assertEqual(len(server.exits), 1)
                        self.assertEqual(server.edges.get(server.last), None)
                    if area in (3, 5):
                        expected = next(v for v in comparison["variants"] if v["reverse_rows"])
                        self.assertEqual(expected["diff"], [["edges", visual.last - 1, [], [(240, 416), (592, 416)]]])
                        end = imgio.imread(folder / "shots" / record.end)
                        found = tiles.find_tiles(self.book, end)
                        boss = next(t for t in found if t.kind == "boss")
                        penultimate = [t for t in found if abs(boss.x - t.x - tiles.COL_DX) <= route.GRID_TOL]
                        self.assertEqual([(t.ly, t.kind) for t in penultimate], [(416, "shop")])
                        expected_x, col, _rows = record.last_view["cols"][-2]
                        sv = Survey(SimpleNamespace(book=self.book, log=mock_runner().log), area)
                        sv.x0 = expected_x - col * tiles.COL_DX
                        sv._absorb(end)
                        self.assertEqual(sv.map.edges[col], {(416, 416): 1.0})

    def test_server_graph_rejects_invalid_exits_and_unreachable_end(self):
        _, _, handoff, _ = self.laps[LAPS[0]]
        original = handoff["snapshot"]
        for source_col, destination in ((6, 99999), (6, 30101), (6, 20201), (1, 10301), (1, 20101)):
            with self.subTest(source_col=source_col, destination=destination):
                blocks = [dict(b) for b in original["blocks"]]
                source = next(b for b in blocks if b["area"] == 1 and b["col"] == source_col)
                source["next"] = [destination]
                broken = {**original, "blocks": blocks}
                with self.assertRaises(ValueError):
                    openingmap.project(broken, 1)
                self.assertTrue(openingmap.project(broken, 2)[0].complete)
        blocks = [dict(b) for b in original["blocks"]]
        next(b for b in blocks if b["area"] == 1 and b["col"] == 1)["next"] = []
        with self.assertRaisesRegex(ValueError, "无法到达出口"):
            openingmap.project({**original, "blocks": blocks}, 1)

    def _run_entry(self, lap, mode):
        folder, events, handoff, areas = self.laps[lap]
        snapshot = handoff["snapshot"]
        eyes = Eyes(self.book, None, None, {})
        original_view = eyes.map_view
        reads = Counter()

        def view(img):
            got = original_view(img)
            reads[got.area] += 1
            if mode == "conflict" and got.area == 1 and reads[1] <= 2:
                return replace(got, reachable=got.reachable[:1])
            return got

        def worker(*_args, **kwargs):
            if mode != "missing":
                blocks = [dict(b) for b in snapshot["blocks"]]
                if mode == "dynamic":
                    for b in blocks:
                        if b["area"] == 1 and b["col"] == 2:
                            b["changed"] = opening.TYPES["extreme"]
                kwargs["snapshot"].update({**snapshot, "blocks": blocks})
            return True

        def pick3(ctx, _seen):
            ctx.state.stage = INSIDE

        def survey(sv, _seen):
            record = areas[sv.map.area].row
            sv.drags, sv.starts = record["drags"], record["starts"]
            return visual_map(record)

        class ReplaySession(Session):
            def _prepare_opening(self, ctx):
                super()._prepare_opening(ctx)
                if mode == "stale":
                    ctx.services["opening_map"]["game_id"] = "older-game"

        history_opts = next(e["options"] for e in events if e["kind"] == "lap")
        opts = replace(RunOptions.from_dict(history_opts), queue=[(snapshot["guild"], 1)])
        r = mock_runner()
        r.tap.return_value = "changed"
        shown = []
        for area, record in areas.items():
            may_retry = (area == 2 and lap == LAPS[1]) or (mode == "conflict" and area == 1)
            shown.append(frame("map", imgio.imread(folder / "shots" / record.first)))
            if may_retry or mode != "normal":
                count = 2 if mode == "conflict" and area == 1 else 1
                shown.extend(frame("map", imgio.imread(folder / "shots" / record.same_view)) for _ in range(count))
        r.observe.side_effect = [frame("lab_home"), frame("dlg_pick3"), *shown, frame("lab_home")]
        pages = {**maze_map.PAGES, "dlg_pick3": Page(pick3, CONFIRMED),
                 "lab_home": Page(lambda *_: LapResult(cleared=True))}
        cfg = {"maze": {"difficulty": 5, "max_restarts": 1, "max_restarts_reroll": 1}}
        with (TemporaryDirectory() as tmp, patch.object(opening, "preflight"),
              patch.object(opening, "load_login", return_value=SimpleNamespace(revision="test")),
              patch.object(opening, "run_worker", side_effect=worker) as prepare,
              patch.object(eyes, "passes", return_value=27), patch.object(eyes, "map_view", side_effect=view),
              patch.object(eyes, "hud", return_value={}), patch.object(Survey, "run", autospec=True, side_effect=survey) as scan,
              patch.object(maze_map, "_wants_scout", return_value=False), patch.object(maze_map.status, "needed", return_value=False),
              patch.object(maze_map.team, "pre_route"), patch.object(maze_map.team, "pre_boss"),
              patch("longniang_pcr.ui.console.progress")):
            r.log.dir = Path(tmp) / "laps" / lap
            r.log.dir.mkdir(parents=True)
            outcome = ReplaySession(r, pages, opts, cfg, None, eyes, shared={"enemies": {}}).run()
            prepare.assert_called_once()
            self.assertTrue(prepare.call_args.kwargs["until_match"])
            self.assertEqual(outcome.cleared, 1)
            stats = next(c.kwargs["areas"] for c in r.log.event.call_args_list if c.args == ("opening_map_summary",))
            scans = {"normal": 0, "missing": 5, "stale": 5, "conflict": 1, "dynamic": 1}[mode]
            self.assertEqual(scan.call_count, scans)
            self.assertEqual(sum(s["survey_calls"] for s in stats.values()), scans)
        self.assertEqual(set(stats), set(range(1, 6)))
        r.swipe.assert_not_called()  # 回放只有保留帧，回退的拖动数来自当时真实 Survey 记录
        for area, stats_row in stats.items():
            is_server = mode == "normal" or (mode in ("conflict", "dynamic") and area > 1)
            self.assertEqual(stats_row["source"], "server" if is_server else "visual")
            self.assertEqual(stats_row["scan_drags"], 0 if is_server else areas[area].row["drags"])
            self.assertEqual(stats_row["target_drags"], 0)
            self.assertEqual(bool(stats_row["fallback"]), not is_server)
        if mode == "normal":
            self.assertEqual(r.tap.call_count, 5)  # 点击来自正常地图页面处理器
        if mode == "dynamic":
            self.assertEqual(stats[1]["fallback"], ["服务器标记变格影响所选路线"])
        print(f"{lap} {mode}: {json.dumps(stats, ensure_ascii=False)}")
        if mode == "normal":
            historic = {a: round(record.row["t"] - record.before["t"], 3) for a, record in areas.items()}
            print(f"{lap} original survey seconds: {historic}; total={sum(historic.values()):.3f}")

    def test_main_session_uses_server_map_on_all_five_areas(self):
        for lap in LAPS:
            with self.subTest(lap=lap):
                self._run_entry(lap, "normal")

    def test_main_session_falls_back_and_recovers_by_area(self):
        for mode in ("missing", "stale", "conflict", "dynamic"):
            with self.subTest(mode=mode):
                self._run_entry(LAPS[0], mode)

    def test_saved_move_frames_confirm_visible_targets_through_the_boss_approach(self):
        eyes = Eyes(self.book, None, None, {})
        for lap, (folder, events, handoff, _areas) in self.laps.items():
            opts = replace(RunOptions.from_dict(next(e["options"] for e in events if e["kind"] == "lap")),
                           marks1=False, shop2=False, ex4=False)
            state = RunState(stage=INSIDE)
            ctx = Ctx(mock_runner(), state, opts, {"maze": {}})
            maps = {area: openingmap.project(handoff["snapshot"], area)[0] for area in range(1, 6)}
            used = Counter()
            for e in events:
                if e["kind"] == "move_committed":
                    state.area, state.col, state.cur_ly = e["area"], e["col"], e["ly"]
                if e["kind"] != "tap" or e.get("page") != "map" or not e["label"].startswith("第 "):
                    continue
                view = eyes.map_view(imgio.imread(folder / "shots" / e["shot"]))
                self.assertTrue(view.reachable and view.area, e["shot"])
                if view.area != state.area:
                    state.enter_area(view.area)
                state.area_map, state.map_source = maps[state.area], "server"
                # 道中硬条件已由进层回放检查。这里沿历史人物位置核对实际可点击的目标。
                got = maze_map._choose_tile(ctx, view.reachable, view)
                self.assertIn(got, view.reachable, (lap, e["shot"]))
                used[state.area] += 1
            self.assertEqual(dict(sorted(used.items())), {1: 5, 2: 6, 3: 6, 4: 7, 5: 7 if lap == LAPS[0] else 5})

    def test_route_time_shadow_replays_both_laps(self):
        for lap, (_folder, events, handoff, areas) in self.laps.items():
            entry = areas[5].before["t"]
            prior = [e for e in events if e["t"] <= areas[5].row["t"]]
            hud = next(e for e in reversed(prior) if e["kind"] == "hud")
            samples, wins, last = defaultdict(list), Counter(), None
            for e in prior:
                if e["kind"] == "move_committed":
                    last = e
                if last and e["kind"] == "battle_end" and e["result"] == "win" and last["tile"] == e["battle"]:
                    wins[e["battle"]] += 1
                if last and e["kind"] == "tiles" and e["reachable"] and e["t"] <= entry:
                    samples[last["tile"]].append(e["t"] - last["t"])
                    last = None
            m, _, _ = openingmap.project(handoff["snapshot"], 5)
            starts = areas[5].row["starts"]
            values = route.tile_values(None, hud["coins"], 5)
            current = route.best_route(m, 1, starts, EDGE_THR, values)
            base = score_if_cleared(hud["chars"], hud["relics"], wins["normal"], wins["extreme"])
            original = next(e["options"]["settle"] for e in events if e["kind"] == "lap")
            for threshold in (original, 43000):
                shadow = route.score_shadow(m, 1, starts, EDGE_THR, current, route.Need(), values,
                                            base, threshold, 5, samples)
                timing = shadow["time_comparison"]
                if threshold == original:
                    self.assertIsNone(timing["delta_seconds"])
                else:
                    self.assertGreater(timing["qualified_paths"], 1)
                    self.assertIn([m.last, 416, "boss"], timing["same_cells"])
                    self.assertEqual(timing["delta_seconds"], -56.87 if lap == LAPS[0] else -40.93)
                print(f"{lap} score={base} threshold={threshold}: {json.dumps(timing, ensure_ascii=False)}")

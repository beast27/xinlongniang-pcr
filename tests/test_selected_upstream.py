import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.account import scanpages
from longniang_pcr.maze import checkpoint, map as walking, reward, route, survey
from longniang_pcr.maze import eyes
from longniang_pcr.maze.eyes import MapView
from longniang_pcr.maze.loop import Ctx, Loop, Page
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import INSIDE, LapResult, RunState
from longniang_pcr.ops import afk, human
from longniang_pcr.ops.stop import StopFlag
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.vision.tiles import Tile
from longniang_pcr.ops.vision.reward import RewardView
import numpy as np


def frame(page, img=None):
    return SimpleNamespace(page=page, img=img, res=SimpleNamespace(name=page, known=True, wait=False, busy=False))


def tile(x, y, kind=None, glow=False, color=""):
    label = kind if kind in ("normal", "extreme", "boss") else None
    return Tile(x, y, 1.0, 255, color, glow, label, kind=kind)


def ctx_for(state=None, **opts):
    runner = Mock()
    runner.tap.return_value = "tapped"
    opts.setdefault("spend", False)
    return Ctx(runner, state or RunState(stage=INSIDE), RunOptions(**opts), {"maze": {}}, eyes=Mock(), judge=Mock())


class ChoiceAndScanTests(unittest.TestCase):
    def test_existing_relic_correction_requires_exact_name_and_compatible_series(self):
        vision = eyes.Eyes(Mock(), None, None, {})
        series, wrong = list(eyes.CD.SERIES_CN)[:2]
        vision.relic_table = {11: {"名字": "抗铁护甲", "系列": eyes.CD.SERIES_CN[series], "标记": 1, "星": 1}}
        cards = [(series, 3, 0), (wrong, 3, 0), (series, 1, 0)]
        names = [[("ocr", name)] for name in ("抗铁护甲", "抗铁护甲", "读不到的名字")]
        with (patch.object(eyes.CD, "relic_cards", return_value=cards), patch.object(eyes.ocr, "available", return_value=True),
              patch.object(eyes.ocr, "label_reads", side_effect=names)):
            read = vision.relics(Mock())
        self.assertEqual(read[0], 11)
        self.assertEqual(vision.relic_stars[0], 1)
        self.assertIsInstance(read[1], dict)

    def test_normal_choice_entries_read_only_after_buttons_settle_or_wait_expires(self):
        aligned = [(x, 610, 60, 25) for x in (250, 620, 990)]
        skewed = aligned[:2] + [(990, 640, 60, 25)]
        for kind, page, read, choose in (("unit", "recruit_pick", "recruits", "pick_unit"),
                                          ("relic", "relic_pick", "relics", "pick_relic"),
                                          ("mark", "relic_pick", "marks", "pick_mark")):
            for boxes in ([aligned], [aligned[:2], skewed, aligned], [skewed] * 9):
                with self.subTest(kind=kind, frames=len(boxes)):
                    ctx = ctx_for()
                    data = {"unit": [SimpleNamespace(unit=u) for u in (1, 2, 3)],
                            "relic": [1, 2, 3], "mark": ["甲", "乙", "丙"]}
                    ctx.eyes.marks.return_value = [None] * 3
                    ctx.eyes.names.name.side_effect = str
                    getattr(ctx.eyes, read).return_value = data[kind]
                    getattr(ctx.judge, choose).return_value = SimpleNamespace(index=0, by="默认", reason="", sims=0, seconds=0, ranking=[])
                    ctx.eyes.choose_buttons.side_effect = lambda img: img
                    ctx.eyes.reward_view.return_value = RewardView(page, 1, kind, (1,2,3),
                        (np.ones(1),)*3, ((280,622),(650,622),(1020,622)))
                    ctx.r.wait_leave.side_effect = lambda p, t, **kw: (
                        kw["on_arrival"](frame("dlg_join" if p=="recruit_pick" else "dlg_items")) or True)

                    ctx.r.observe.side_effect = [frame(page, btns) for btns in boxes] + [frame("finish")]
                    pages = {**reward.PAGES, "finish": Page(lambda _ctx, _seen: LapResult())}
                    Loop(ctx, pages).run()
                    actual = getattr(ctx.eyes, read)
                    actual.assert_called_once_with(boxes[-1])
                    self.assertEqual(ctx.r.pause.call_count, len(boxes) - 1)
                    self.assertTrue(all(call.args == (0.25,) for call in ctx.r.pause.call_args_list))
                    ctx.r.tap.assert_called_once()

    def test_ex5_enters_from_open_filter_and_reaches_filtered_list(self):
        def ocr(text, x, y):
            return text, (x, y, 45, 14), 1.0

        shelf = [ocr("道具一览", 20, 24), ocr("特别装备", 510, 44),
                 ocr("全部", 60, 100), ocr("一键分解", 1110, 100)]
        filtered = [i if i[0] != "全部" else ocr("筛选中", 60, 100) for i in shelf]
        overlay = [ocr("特别装备筛选", 550, 60), ocr("取消", 470, 630),
                   ocr("确认", 730, 630), ocr("★5", 1110, 270)]
        pages = object.__new__(scanpages.Pages)
        pages.look = Mock(side_effect=[(None, None, items) for items in (overlay, shelf, overlay, overlay, filtered, filtered, filtered)])
        pages.tap, pages.tap_text, pages.sleep, pages.log = Mock(), Mock(), Mock(), Mock()
        with (patch.object(scanpages.EXS, "star5_names", return_value={"装备": 1}),
              patch.object(scanpages.EXS, "cell_filled", return_value=False) as scan):
            self.assertEqual(pages.ex5(None), {"items": [], "why": "", "rows": 0, "end": "empty"})
        self.assertIn("取消", pages.tap.call_args_list[0].args[1])
        self.assertIn("全部", pages.tap_text.call_args.args[1])
        self.assertIn("确认", pages.tap.call_args_list[-1].args[1])
        self.assertGreaterEqual(scan.call_count, 2)  # 二次确认空位，并检查后面没有装备。


class WalkTests(unittest.TestCase):
    def setUp(self):
        self.state = RunState(stage=INSIDE, guild="美食殿堂", area=1, relics_seen=True)
        self.ctx = ctx_for(self.state)
        self.ctx.eyes.hud.return_value = {"chars": 3, "relics": 0, "chests": 0, "coins": 100}
        self.ctx.eyes.move_kind.return_value = "event"
        self.ctx.services.update(resume_checked=True)
        self.enterContext(patch.object(walking.status, "needed", return_value=False))
        self.enterContext(patch.object(walking.team, "pre_boss"))
        self.enterContext(patch.object(walking, "_wants_scout", return_value=False))
        self.enterContext(patch.object(walking.console, "progress"))

    def show(self, tiles, area=1):
        self.ctx.eyes.map_view.return_value = MapView(tiles, [t for t in tiles if t.glow], area)

    def test_skipped_click_and_failed_confirmation_leave_no_step(self):
        self.state.area_map, self.state.blind = route.AreaMap(area=1), True
        self.show([tile(400, 416, "event", True)])
        self.ctx.r.tap.return_value = "changed"
        walking.on_map(self.ctx, frame("map"))
        walking.observe_move(self.ctx, frame("event"))
        self.assertEqual(self.state.moves, [])
        self.assertIsNone(self.state.tmp.pending_ly)
        self.ctx.r.tap.return_value = "tapped"
        walking.on_map(self.ctx, frame("map"))
        walking.on_move(self.ctx, frame("dlg_move"))
        self.assertTrue(self.state.tmp.arriving)
        self.assertEqual(self.state.col, 0)
        self.ctx.r.limits.max_taps = 100
        rec = afk.Recovery(self.ctx.r, on=False)
        error = SimpleNamespace(img=None, res=SimpleNamespace(bar_y=180))
        text = [("错误代码：4 请求处理异常", (400, 300, 300, 24), .99), ("重试", (740, 465, 50, 16), .99)]
        with patch.object(afk, "read_screen", return_value=text):
            self.assertTrue(rec.try_fix(error, 5.))
        self.show([tile(50, 416, color="player"), tile(400, 416, "event", True)])
        self.ctx.r.tap.reset_mock()
        for _ in range(walking.ARRIVE_WAITS):
            walking.on_map(self.ctx, frame("map"))
        self.ctx.r.tap.assert_not_called()
        # Retry returned to the same position. Even after the wait expires no step is committed.
        self.ctx.r.tap.return_value = "changed"
        walking.on_map(self.ctx, frame("map"))
        self.assertEqual((self.state.col, self.state.moves, self.state.area_moves), (0, [], []))
        self.assertIsNone(self.state.tmp.pending_ly)

    def test_content_page_confirms_move_once_before_handler(self):
        self.state.area_map, self.state.blind = route.AreaMap(area=1), True
        self.show([tile(400, 416, "event", True)])
        self.ctx.r.observe.side_effect = [frame("map"), frame("dlg_move"), frame("event")]

        def event(ctx, _seen):
            self.assertEqual((ctx.state.col, ctx.state.moves), (1, ["event"]))
            self.assertIsNone(ctx.state.tmp.pending_ly)
            return LapResult()

        Loop(self.ctx, {**walking.PAGES, "event": Page(event)}).run()

    def test_mark_delay_keeps_feet_tile_out_of_next_step(self):
        self.state.step_on("mark", 416)
        self.state.area_map, self.state.blind = route.AreaMap(area=1), True
        self.show([tile(400, 416, glow=True)])
        self.ctx.eyes.choose_buttons.return_value = [(x, 610, 60, 25) for x in (250, 620, 990)]
        self.ctx.eyes.marks.return_value = ["甲", "乙", "丙"]
        self.ctx.eyes.reward_view.return_value = RewardView("relic_pick",1,"mark",("甲","乙","丙"),
            (np.ones(1),)*3,((280,622),(650,622),(1020,622)))
        self.ctx.r.wait_leave.side_effect = lambda _p,_t=8,**kw: (kw.get("on_arrival",lambda _:None)(frame("dlg_items")) or True)
        self.ctx.judge.pick_mark.return_value = SimpleNamespace(index=0, by="默认", reason="", sims=0, seconds=0, ranking=[])
        self.ctx.r.observe.side_effect = [frame(p) for p in ("relic_pick", "map", "dlg_join")]
        pages = {**walking.PAGES, **reward.PAGES, "dlg_join": Page(lambda _ctx, _seen: LapResult())}
        Loop(self.ctx, pages).run()
        self.assertEqual((self.state.col, self.state.moves), (1, ["mark"]))
        self.ctx.r.tap.assert_called_once()

    def test_two_frames_correct_position_and_checkpoint_preserves_counters_and_column(self):
        state, ctx = self.state, self.ctx
        state.step_on("normal", 416)
        state.step_on("event", 416)
        state.wins["normal"] = state.score_wins["normal"] = 1
        m = state.area_map = route.AreaMap(area=1, complete=True)
        for col, y, kind in [(1, 416, "normal"), (2, 316, "mark"), (2, 516, "extreme"),
                             (3, 316, "relic"), (3, 516, "event"), (4, 416, "shop")]:
            m.set_tile(col, y, kind, True)
        m.add_edges(2, {(316, 316): 1., (516, 516): 1.})
        m.add_edges(3, {(316, 416): 1., (516, 416): 1.})
        shown = [tile(50, 416, color="player"), tile(400, 316, "mark", True), tile(400, 516, "extreme", True),
                 tile(750, 316, "relic"), tile(750, 516, "event"), tile(1100, 416, "shop")]
        self.show(shown)
        ctx.came_from = "map"
        with TemporaryDirectory() as folder:
            ctx.log.dir = Path(folder) / "logs" / "lap"
            ctx.r.tap.return_value = "changed"
            walking.on_map(ctx, frame("map"))
            self.assertEqual(state.col, 2)
            self.assertFalse((Path(folder) / "maze_resume.json").exists())
            walking.on_map(ctx, frame("map"))
            self.assertEqual((state.col, state.cur_ly, state.moves, state.area_moves), (1, 416, ["normal"], ["normal"]))
            self.assertEqual(state.route.path[0][0], 2)
            key = checkpoint.map_key(ctx.eyes.map_view.return_value, ctx.eyes.hud.return_value)
            saved = Path(folder) / "maze_resume.json"
            data = json.loads(saved.read_text(encoding="utf-8"))
            for version in (2, 1):
                if version == 1:
                    data["version"] = 1
                    del data["col"], data["cur_ly"]
                    saved.write_text(json.dumps(data), encoding="utf-8")
                resumed = ctx_for(RunState(stage=INSIDE, took_over=True), resume=True)
                resumed.log.dir = ctx.log.dir
                checkpoint.restore(resumed, key)
                self.assertEqual((resumed.state.col, resumed.state.moves, resumed.state.area_moves), (1, ["normal"], ["normal"]))
                self.assertEqual(resumed.state.score_wins["normal"], 1)

    def test_single_icon_conflict_does_not_change_position(self):
        self.state.step_on("normal", 416)
        m = self.state.area_map = route.AreaMap(area=1, complete=True)
        m.set_tile(2, 416, "mark", True)
        m.set_tile(3, 416, "shop", True)
        self.show([tile(400, 416, "event", True), tile(750, 416, "shop")])
        self.assertFalse(walking._check_position(self.ctx, frame("map"), self.ctx.eyes.map_view.return_value))
        self.assertEqual(self.state.col, 1)

    def test_dead_end_resurveys_then_degrades_for_one_area(self):
        def incomplete():
            m = route.AreaMap(area=1, complete=True)
            m.set_tile(1, 316, "normal", True)
            m.set_tile(1, 516, "extreme", True)
            m.set_tile(2, 416, "shop", True)
            return m

        ctx = self.ctx
        self.state.area_map = incomplete()
        self.show([tile(400, 316, "normal", True), tile(400, 516, "extreme", True)])
        with patch.object(checkpoint, "save"), patch.object(walking.Survey, "run", return_value=incomplete()) as scan:
            walking.on_map(ctx, frame("map"))
            self.assertIsNone(self.state.area_map)
            walking.on_map(ctx, frame("map"))
            scan.assert_called_once()
            walking.on_map(ctx, frame("map"))
            self.assertIn("极难", ctx.r.tap.call_args.args[2])
            self.assertTrue(self.state.blind)
            self.assertFalse(self.state.retreat)
            self.state.enter_area(2)
            self.assertFalse(self.state.blind)
            self.assertEqual(self.state.resurveys, 0)

    def test_reliable_unmet_restart_condition_still_requests_retreat(self):
        ctx = ctx_for(self.state, marks1=True)
        ctx.eyes, ctx.services = self.ctx.eyes, self.ctx.services
        m = self.state.area_map = route.AreaMap(area=1, complete=True)
        m.set_tile(1, 416, "normal", True)
        m.set_tile(2, 416, "event", True)
        m.add_edges(1, {(416, 416): 1.0})
        self.show([tile(400, 416, "normal", True), tile(750, 416, "event")])
        with patch.object(checkpoint, "save"):
            walking.on_map(ctx, frame("map"))
        self.assertTrue(self.state.retreat)
        self.assertTrue(self.state.restart)
        ctx.r.tap.assert_not_called()

    def test_final_boss_holds_without_ticket_authorization(self):
        self.state.enter_area(5)
        self.show([tile(400, 416, "boss", True)], area=5)
        self.ctx.r.t0 = 0.0
        with (patch.object(checkpoint, "save"),
              patch.object(walking.console, "ask_stoppable", return_value="stop") as ask):
            result = walking.on_map(self.ctx, frame("map"))
        ask.assert_called_once()
        self.assertTrue(result.hold)
        self.ctx.r.tap.assert_not_called()

    def test_survey_reanchors_after_missing_edges_and_filters_false_columns(self):
        runner = Mock()
        sv = survey.Survey(runner, area=3)
        start = frame("map")
        glow = tile(450, 416, "normal", True)
        first = route.AreaMap(area=3, last=2, complete=True)
        second = route.AreaMap(area=3, last=2, complete=True, edges={1: {(316, 516): .85, (516, 316): 1.0}})

        def forward(seen, careful):
            self.assertIs(seen, start)
            sv.map = second if careful else first
            return seen

        with (patch.object(survey.TL, "find_tiles", return_value=[glow]),
              patch.object(sv, "_forward", side_effect=forward) as scans,
              patch.object(sv, "_go_home", return_value=start)):
            self.assertIs(sv.run(start), second)
        self.assertEqual([call.args[1] for call in scans.call_args_list], [False, True])
        runner.log.event.assert_any_call("survey_crossed", area=3, lines=[[1, 316, 516, .85]])
        good, fake = sv._grid([(450, [glow]), (670, [tile(670, 416)]), (800, [tile(800, 416, "boss")]),
                               (1150, [tile(1150, 416, "normal")])], known=True)
        self.assertEqual([x for x, _ in good], [450, 800])
        self.assertEqual([x for x, _ in fake], [670, 1150])

    def test_forward_reads_new_frames_at_the_accumulated_offset(self):
        for careful in (False, True):
            with self.subTest(careful=careful):
                sv = survey.Survey(Mock(), area=5)
                start, middle, boss = [frame("map", label) for label in ("start", "middle", "boss")]
                observed = []

                def absorb(img):
                    observed.append((img, sv.offset))
                    sv.map.complete = img == boss.img
                    return 990, 2

                def drag(seen, *_args):
                    if seen is start:
                        return middle, 340
                    return boss, 350

                with (patch.object(sv, "_absorb", side_effect=absorb),
                      patch.object(sv, "_drag", side_effect=drag) as drags):
                    self.assertIs(sv._forward(start, careful), boss)
                self.assertEqual(observed, [("start", 0), ("middle", 340), ("boss", 690)])
                self.assertEqual([call.args[0] for call in drags.call_args_list], [start, middle])
                self.assertTrue(sv.map.complete)

    def test_forward_ends_on_a_drag_that_barely_moves(self):
        sv = survey.Survey(Mock(), area=5)
        start, end = frame("map"), frame("map")
        with (patch.object(sv, "_absorb", return_value=(990, 2)),
              patch.object(sv, "_drag", return_value=(end, 12)) as drag):
            self.assertIs(sv._forward(start, False), end)
        drag.assert_called_once()
        self.assertEqual(sv.offset, 12)
        self.assertTrue(sv.map.complete)

    def test_capture_latency_does_not_shorten_next_drag_interval(self):
        device = Mock()
        control = human.Human(device, human.HumanParams(step_ms=25), StopFlag(), rng=random.Random(123))
        now = [0.]
        moves = []
        captures = []

        def sleep(seconds):
            now[0] += seconds

        def capture():
            start = now[0]
            sleep(0.14)
            captures.append((start, now[0]))

        device.move.side_effect = lambda *_args: moves.append(now[0])
        with (patch.object(human.time, "perf_counter", side_effect=lambda: now[0]),
              patch.object(human.time, "sleep", side_effect=sleep)):
            control.swipe((800., 420.), (450., 420.), duration=.5, on_tick=capture, tick_s=.05, hold_end=0.)
        self.assertGreater(len(captures), 2)
        self.assertTrue(all(b - a >= .024 for a, b in zip(moves, moves[1:])))
        self.assertGreaterEqual(now[0], .5 + len(captures) * .14 - 0.001)
        device.up.assert_called_once()


class RecoveryTests(unittest.TestCase):
    def test_local_retry_limit_is_independent_of_relogin_and_disconnection(self):
        runner = Mock()
        runner.tap.return_value = "tapped"
        runner.limits.max_seconds = runner.limits.max_taps = 1
        disabled = afk.Recovery(runner, on=False)
        normal = afk.Recovery(runner)
        opening = normal.for_opening()
        dialog = SimpleNamespace(img=None, res=SimpleNamespace(bar_y=180))
        retry = [("错误代码：4 请求处理异常", (400, 300, 300, 24), .99), ("重试", (740, 465, 50, 16), .99)]
        title = [retry[0], ("返回标题", (740, 465, 90, 16), .99)]
        now = [10.]
        with patch.object(afk.time, "time", side_effect=lambda: now[0]), patch.object(afk, "read_screen") as ocr:
            ocr.return_value = title
            self.assertFalse(disabled.try_fix(dialog, 10.))
            ocr.return_value = retry
            for _ in range(afk.NET_MAX - 1):
                now[0] += 3
                self.assertTrue(disabled.try_fix(dialog, 10.))
            now[0] += 3
            with self.assertRaisesRegex(Halt, "原地重试"):
                disabled.try_fix(dialog, 10.)
            self.assertEqual((disabled.episodes, disabled.net_times, disabled.acts), (0, [], 0))
            opening.begin("刷开局后回到标题")
            opening.done("地图")
            self.assertEqual((opening.episodes, normal.episodes), (1, 0))
            self.assertTrue(normal.try_fix(dialog, 10.))
            self.assertEqual((normal.episodes, len(normal.retry_times)), (0, 1))
            ocr.return_value = title
            now[0] += 3
            self.assertTrue(normal.try_fix(dialog, 10.))
            self.assertEqual((normal.episodes, len(normal.net_times), len(normal.retry_times)), (1, 1, 1))

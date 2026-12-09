"""使用用户指定日志时开启的离线回放，以及无设备的状态回归。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import os
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.maze import finish, openingmap, shop, shopplan, team
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx, Page, mark_rejoin
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import AreaMap, best_route, tile_values
from longniang_pcr.maze.session import Session, stop_phase, summary_lines
from longniang_pcr.maze.state import INSIDE, LapResult, RunState
from longniang_pcr.maze.survey import Survey
from longniang_pcr.ops import afk, imgio
from longniang_pcr.ops.runner import Halt, Limits, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.ops.vision.pages import PageBook, PageResult
from longniang_pcr.ops.vision import tiles


def frame(page, img=None):
    return Seen(img, PageResult(page, page, "page"))


def mock_runner():
    r = Mock(limits=Limits())
    r.tap.return_value = "tapped"
    return r


@unittest.skipUnless(os.environ.get("LNPCR_REPLAY_GPU"), "需要旧 GPU 工作树的指定回放")
class PopupReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(os.environ["LNPCR_REPLAY_GPU"]) / "logs/laps/20261208-103351_13_maze/shots"
        cls.book = PageBook("assets/pages")
        img = imgio.imread(folder / "0821_unknown_1626.63s.png")
        cls.seen = Seen(img, cls.book.recognize(img))
        cls.items = afk.read_screen(img)
        cls.buy = imgio.imread(folder / "0210_dlg_buy_6512.jpg")

    def test_real_frame_switches_to_title_only_when_recovery_is_on(self):
        seen = self.seen
        self.assertEqual(seen.page, "unknown")
        self.assertIsNotNone(seen.res.bar_y)
        self.assertTrue(any("购买" in t for t, _, _ in self.items))
        self.assertEqual(afk.decide(self.items, True, False, False, True, seen.res.bar_y, seen.img).kind, "neterr")
        r = mock_runner()
        recovery = afk.Recovery(r)
        self.assertTrue(recovery.try_fix(seen, 7))
        self.assertTrue(recovery.recovering)
        box = r.tap.call_args.args[1]
        self.assertGreater(box[1], 460)
        self.assertLess(box[1] + box[3], 525)
        r.tap.reset_mock()
        self.assertFalse(afk.Recovery(r, on=False).try_fix(seen, 7))
        r.tap.assert_not_called()

    def test_forward_uses_available_successful_return_frames_and_logged_offsets(self):
        lap = Path(os.environ["LNPCR_REPLAY_GPU"]) / "logs/laps/20261208-095744_12_maze"
        entries = [json.loads(line) for line in (lap / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        section = []
        verified = []
        for row in entries:
            section.append(row)
            if row["kind"] != "survey_done":
                continue
            forward = [i for i, e in enumerate(section) if e["kind"] == "swipe" and e["label"].startswith("向左拖动地图")]
            first_home = next(i for i, e in enumerate(section) if e["kind"] == "swipe" and e["label"].startswith("把地图拖回"))
            frames = [frame("map", imgio.imread(lap / "shots" / section[i]["shot"])) for i in [*forward, first_home]]
            moves = [next(e["got"] for e in section[i + 1:] if e["kind"] == "survey_drag") for i in forward]
            r = mock_runner()
            r.book = self.book
            sv = Survey(r, row["area"])
            sv.x0 = tiles.reachable(tiles.find_tiles(r.book, frames[0].img))[0].x - tiles.COL_DX
            with patch.object(sv, "_drag", side_effect=list(zip(frames[1:], moves))) as drag:
                self.assertIs(sv._forward(frames[0], False), frames[-1])
            self.assertEqual([call.args[0] for call in drag.call_args_list], frames[:-1])
            self.assertEqual(sv.offset, sum(moves))
            self.assertEqual(sv.map.last, row["last"])
            verified.append(row["area"])
            section.clear()
        self.assertEqual(verified, [1, 2, 3, 4, 5])

    def test_retry_and_global_protections_with_same_foreground(self):
        items = [("重试" if t == "返回标题" else t, b, sc) for t, b, sc in self.items]
        r = mock_runner()
        recovery = afk.Recovery(r, on=False)
        with patch.object(afk, "read_screen", return_value=items):
            self.assertTrue(recovery.try_fix(self.seen, 7))
        self.assertFalse(recovery.recovering)
        self.assertIn("重试", r.tap.call_args.args[2])
        for word in ("支付", "密码", "验证码"):
            r.tap.reset_mock()
            with patch.object(afk, "read_screen", return_value=[*items, (word, (40, 90, 66, 21), .4)]):
                with self.assertRaisesRegex(Halt, word):
                    afk.Recovery(r).try_fix(self.seen, 7)
            r.tap.assert_not_called()

    def test_real_purchase_never_confirms_via_recovery(self):
        seen = Seen(self.buy, self.book.recognize(self.buy))
        self.assertEqual(seen.page, "dlg_buy")
        self.assertTrue(any("购买" in t for t, _, _ in afk.read_screen(self.buy)))
        r = mock_runner()
        self.assertFalse(afk.Recovery(r).try_fix(seen, 7))
        r.tap.assert_not_called()


class ShopRecovery(unittest.TestCase):
    def test_visit_does_not_purchase_after_uncertain_receipt(self):
        r = mock_runner()
        pending = {"item": ["random", 0, 0, 0, 100, "buy"], "confirmed": True, "left": 900, "text": "印记"}
        for balance, recorded in ((1000, 0), (900, 1)):
            with self.subTest(balance=balance):
                v = shop.Visit(pending={**pending, "waits": shop.BOUGHT_WAITS})
                ctx = Ctx(r, RunState(stage=INSIDE), RunOptions(), {"maze": {"shop": {}}},
                          eyes=Mock(), recovery=SimpleNamespace(recovering=True), services={"shop": v})
                ctx.eyes.shop.return_value = SimpleNamespace(coins=balance)
                mark_rejoin(ctx)
                self.assertTrue(v.interrupted_buy)
                for _ in range(shop.RECEIPT_WAITS + 2):
                    shop.on_shop(ctx, frame("dlg_shop"))
                self.assertEqual(len(v.bought), recorded)
                self.assertEqual(v.spent, recorded * 100)
                self.assertTrue(v.closing)
                self.assertTrue(all("关闭" in call.args[2] for call in r.tap.call_args_list))
                r.tap.reset_mock()


class SettlementReplay(unittest.TestCase):
    def test_takeover_at_result_reads_the_current_score_and_starts_a_new_identity(self):
        for score in (52200, 49400):
            with self.subTest(score=score), TemporaryDirectory() as folder:
                r = mock_runner()
                r.log.dir = Path(folder) / "laps/b"
                r.log.dir.mkdir(parents=True)
                path = Path(folder) / "maze_resume.json"
                path.write_text(json.dumps({"version": 2, "settlement": True, "recorded": True,
                                            "game_id": "old-game", "actual_score": 49400,
                                            "page": "result"}), encoding="utf-8")
                r.observe.side_effect = [frame("result"), frame("lab_home")]
                eyes = Mock()
                eyes.result_button.return_value = "close"
                eyes.result_score.return_value = score

                def home(ctx, _seen):
                    return LapResult(cleared=ctx.state.cleared, actual_score=ctx.state.actual_score)

                session = Session(r, {**finish.PAGES, "lab_home": Page(home)}, RunOptions(resume=True, spend=True),
                                  {}, None, eyes)
                with patch("longniang_pcr.ui.console.progress"):
                    result = session._trip("暮光流星群", 1, 1, True)
                eyes.result_score.assert_called_once()
                self.assertNotEqual(result.state["game_id"], "old-game")
                self.assertEqual(result.actual_score, score)
                self.assertEqual(session.out.cleared, 1)
                rows = [c.kwargs for c in r.log.event.call_args_list if c.args == ("game_summary",)]
                self.assertEqual([(row["id"], row["actual_score"]) for row in rows],
                                 [(result.state["game_id"], score)])

    def test_halt_on_drops_counts_a_confirmed_result_once(self):
        for page in ("dlg_chest_result", "dlg_items"):
            with self.subTest(page=page), TemporaryDirectory() as folder:
                r = mock_runner()
                r.log.dir = Path(folder) / "laps/a"
                r.log.dir.mkdir(parents=True)
                r.observe.side_effect = [frame("result"), frame(page)]
                eyes = Mock()
                eyes.result_button.return_value = "close"
                eyes.result_score.return_value = 52200

                def halt_on_drops(_ctx, _seen):
                    raise Halt("掉落页测试")

                session = Session(r, {**finish.PAGES, page: Page(halt_on_drops, INSIDE)},
                                  RunOptions(resume=True, spend=True), {}, None, eyes)
                with self.assertRaisesRegex(Halt, "掉落页测试"), patch("longniang_pcr.ui.console.progress"):
                    session._trip("暮光流星群", 1, 1, True)
                rows = [c.kwargs for c in r.log.event.call_args_list if c.args == ("game_summary",)]
                self.assertEqual([(row["cleared"], row["actual_score"]) for row in rows], [(True, 52200)])
                self.assertEqual(session.out.cleared, 1)
                self.assertEqual(len(session.out.rows), 1)
                self.assertIn("打通 1 局", summary_lines("测试", 0, session.out)[1])
                receipt = json.loads((Path(folder) / "maze_resume.json").read_text(encoding="utf-8"))
                self.assertTrue(receipt["recorded"])
                self.assertEqual(receipt["game_id"], rows[0]["id"])

    def test_result_then_stop_resume_keeps_identity_and_single_clear(self):
        local = os.environ.get("LNPCR_REPLAY_LOCAL")
        sequence = ["result", "result", "result", "dlg_chest_result", "dlg_chest_result", "dlg_items"]
        if local:
            root = Path(local) / "logs"
            events = [json.loads(line) for line in (root / "laps/20261208-171459_01_maze/events.jsonl").read_text(encoding="utf-8").splitlines()]
            game = json.loads((root / "runs/20261208-171458_maze.json").read_text(encoding="utf-8"))["games"][0]
            self.assertTrue(any(e["kind"] == "result_score" and e["actual"] == game["actual_score"] for e in events))
            start = next(i for i, e in enumerate(events) if e["kind"] == "see" and e["page"] == "result")
            sequence = [e["page"] for e in events[start:] if e["kind"] == "see"]
        else:
            game = {"id": "local-test", "guild": "暮光流星群", "actual_score": 49400}
        with TemporaryDirectory() as folder:
            r = mock_runner()
            r.log.dir = Path(folder) / "laps/a"
            r.log.dir.mkdir(parents=True)
            eyes = Mock()
            eyes.result_button.side_effect = ["next", None, "close"]
            eyes.result_score.return_value = game["actual_score"]
            eyes.chest_open.side_effect = [False, True]
            eyes.relic_names_in.return_value = []
            opts = RunOptions(resume=True, spend=True)

            def stop_on_items(_ctx, _seen):
                raise Stopped("测试停止")

            def home(ctx, _seen):
                return LapResult(cleared=ctx.state.cleared, actual_score=ctx.state.actual_score)

            pages = {**finish.PAGES, "dlg_items": Page(stop_on_items, INSIDE), "lab_home": Page(home)}
            r.observe.side_effect = [frame(page) for page in sequence]
            session = Session(r, pages, opts, {}, None, eyes)
            with self.assertRaises(Stopped), patch("longniang_pcr.ui.console.progress"):
                # 以历史记录的身份模拟从原局正常走进 RESULT。
                def entered(ctx, _seen, _why):
                    ctx.state.stage = INSIDE
                    ctx.state.game_id = game["id"]
                with patch("longniang_pcr.maze.loop.take_over", side_effect=entered):
                    session._trip(game["guild"], 1, 1, True)
            self.assertEqual(session.out.cleared, 1)
            self.assertEqual(len(session.out.rows), 1)
            self.assertIn("49,400", session.out.stop_phase)
            r.observe.side_effect = [frame("dlg_items"), frame("lab_home")]
            resumed = Session(r, {**pages, "dlg_items": Page(lambda *_: None, INSIDE)}, opts, {}, None, eyes)
            with patch("longniang_pcr.ui.console.progress"):
                res = resumed._trip(game["guild"], 1, 1, True)
            self.assertEqual(res.state["game_id"], game["id"])
            self.assertEqual(res.actual_score, game["actual_score"])
            self.assertEqual(resumed.out.cleared, 0)
            self.assertEqual(resumed.out.rows, [])
            self.assertIn("返回迷宫首页", resumed.out.stop_phase)
        self.assertIn("结算状态未知", stop_phase(RunState(last_page="battle")))
        self.assertIn("宝箱页", stop_phase(RunState(last_page="dlg_chest_result", cleared=True)))


class OpeningAndScoreShadow(unittest.TestCase):
    def test_projects_the_same_map_and_detects_dynamic_change(self):
        def tile(i, col, row, kind, following, changed=None):
            return dict(id=i, area=5, col=col, row=row, type=kind, quest=123 if i == 2 else None,
                        next=following, changed=changed)
        snapshot = {"blocks": [tile(1, 1, 0, 1, [2, 3]), tile(2, 2, 1, 2, [4]),
                               tile(3, 2, 2, 4, [4]), tile(4, 3, 0, 8, [])]}
        visual = AreaMap(area=5, complete=True)
        for col, ly, kind in [(1, 316, "normal"), (1, 516, "mark"), (2, 416, "boss")]:
            visual.set_tile(col, ly, kind, True)
        visual.add_edges(1, {(316, 416): 1, (516, 416): 1})
        result, quests = openingmap.compare(snapshot, visual, [316, 516], .5)
        self.assertTrue(result["matched"])
        self.assertEqual(quests, {(1, 316): 123})
        projected, _, _ = openingmap.project(snapshot, 5, False)
        values = tile_values(None, 1000, 5)
        self.assertEqual(best_route(visual, 1, [316, 516], .5, values).path,
                         best_route(projected, 1, [316, 516], .5, values).path)
        snapshot["blocks"][1]["changed"] = 5
        self.assertFalse(openingmap.compare(snapshot, visual, [316, 516], .5)[0]["matched"])

    def test_last_shop_stops_shadow_spend_when_already_qualified(self):
        relic = shopplan.Goods("relic", 1, 1000, 400)
        planner = shopplan.Planner(1000, shelves=[(1, [relic])])
        self.assertEqual(planner.target_shadow([relic], 1000, 0, True, 0, 5)["act"], "leave")
        self.assertEqual(planner.target_shadow([relic], 1000, 0, True, 400, 5)["act"], "buy")


class TeamOperations(unittest.TestCase):
    def test_visible_order_keeps_same_roster_and_avoids_round_trip(self):
        for mode, boss_tab, initial, wanted in (("normal", 0, {1}, {1, 2, 3}),
                ("extreme", 0, {1, 4}, {1, 2, 3}), ("boss_first", 1, {1, 4}, {1, 2, 3}),
                ("boss_second", 2, {4}, {2, 3}), ("retry", 0, {1, 3, 4}, {1, 2, 3})):
            with self.subTest(mode=mode):
                old_order = [("drop", cid) for cid in sorted(initial - wanted)] + [
                    ("add", cid) for cid in (2, 3) if cid in wanted - initial]
                tags = {1: "water", 2: "fire", 3: "water", 4: "water"}
                old_tab, old_switches = "water", 0
                for action, cid in old_order:
                    if action == "add" and old_tab != tags[cid]:
                        old_tab = tags[cid]
                        old_switches += 1
                members, tab, switches = set(initial), "water", []
                boxes = {cid: (cid * 40.0, 100.0, 20.0, 20.0) for cid in tags}
                r = mock_runner()
                ctx = Ctx(r, RunState(), RunOptions(), {}, eyes=Mock())
                ctx.eyes.names.name.side_effect = str
                ed = team.Edit(boss_tab, phase="apply", tabs=["fire", "water"], queue=list(old_order),
                               selected=set(initial), borrow_known=set(tags),
                               pool=[(where, i, cid, cid) for i, (cid, where) in enumerate(tags.items())])

                def change_tab(_ctx, _seen, _ed, name):
                    nonlocal tab
                    tab = name
                    switches.append(name)

                def tap(_seen, box, label, **_kwargs):
                    cid = next(k for k, b in boxes.items() if b == box)
                    if label.startswith("下场"):
                        members.remove(cid)
                    else:
                        members.add(cid)
                    return "tapped"

                r.tap.side_effect = tap
                with patch.object(team, "_tap_tab", side_effect=change_tab):
                    for _ in range(12):
                        frame_view = TeamScreen(tab=tab, boss_tab=boss_tab, members=[boxes[c] for c in sorted(members)],
                                                member_units=sorted(members), member_lent=[False] * len(members),
                                                cards=[ListCard(c, c, c in members, False, boxes[c], 100)
                                                       for c in tags if tags[c] == tab])
                        if team._apply(ctx, frame("dlg_team"), frame_view, ed):
                            break
                self.assertEqual(ed.phase, "done")
                self.assertEqual(members, wanted)
                self.assertEqual(r.tap.call_count, len(old_order))
                self.assertLessEqual(len(switches), old_switches)
                if wanted - initial == {2, 3}:
                    self.assertEqual(len(switches), old_switches - 1)

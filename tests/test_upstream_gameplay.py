import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from longniang_pcr.account import alpha, scanpages
from longniang_pcr.maze import battle, exset, shop, team
from longniang_pcr.maze.eyes import TeamScreen
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import AreaMap
from longniang_pcr.maze.state import INSIDE, Fight, RunState
from longniang_pcr.ops.vision import cards
from longniang_pcr.ops.vision.shop import Item, ShopView


class GameplayRegressionTests(unittest.TestCase):
    def test_crossed_routes_keep_the_stronger_line_and_keep_ties(self):
        area = AreaMap(area=5)
        area.add_edges(2, {(340, 490): 0.80, (490, 340): 1.0, (340, 340): 0.90})
        self.assertEqual(area.nexts(2, 340, 0.75), [340])
        self.assertEqual(area.nexts(2, 490, 0.75), [340])
        area.add_edges(2, {(340, 490): 1.0})
        self.assertEqual(area.nexts(2, 340, 0.75), [340, 490])

    def test_blue_alpha_node_with_gray_icon_or_gold_lock_is_locked(self):
        hsv = np.zeros((200, 200, 3), dtype=np.uint8)
        hsv[70:131, 70:131] = (120, 200, 200)
        hsv[85:115, 85:115] = (0, 0, 160)
        def mark():
            return alpha.mark(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), 100, 100, False)

        self.assertEqual(mark(), "dark")
        hsv[85:115, 85:115] = (0, 0, 255)
        self.assertEqual(mark(), "lit")
        hsv[46:74, 43:71] = (25, 220, 250)
        self.assertEqual(mark(), "dark")

    def test_failed_alpha_scan_saves_every_frame(self):
        first, last = object(), object()
        pages = object.__new__(scanpages.Pages)
        pages.look = Mock(side_effect=[(None, first, []), (None, last, [])])
        pages._alpha_page = Mock(return_value=True)
        pages.swipe, pages.tap, pages.sleep, pages.log = Mock(), Mock(), Mock(), Mock()
        failed = alpha.AlphaRead(None, "有节点看不清")
        with patch.object(alpha, "offset", side_effect=lambda f: 0 if f is first else alpha.END), \
                patch.object(alpha, "read", return_value=failed):
            self.assertIs(pages.alpha(), failed)
        self.assertEqual([c.args for c in pages.log.shot.call_args_list], [(first, "alpha_fail_0"), (last, "alpha_fail_1")])

    def test_autoequip_confirms_attack_priority_with_other_characters_unchecked(self):
        img = np.zeros((720, 1280, 3), dtype=np.uint8)
        items = [(row, (400, y, 40, 16), 1.0) for row, y in zip(exset.AUTO_ROWS, (210, 270, 330, 390))]
        items += [("攻击力", (700, y, 60, 16), 1.0) for y in (210, 270, 330, 390)]
        items.append((exset.AUTO_OTHER, (520, 520, 300, 16), 1.0))
        ctx = SimpleNamespace(services={}, log=Mock())
        with patch.object(team.ocr, "available", return_value=True), patch.object(team.ocr, "read_items", return_value=items), \
                patch.object(team, "tap_key", return_value="tapped") as tap:
            team.on_autoequip(ctx, SimpleNamespace(img=img, page="dlg_autoequip"))
        self.assertEqual(tap.call_args.args[2], "autoequip.ok")
        ctx.log.event.assert_called_once_with("autoequip_settings", rows=dict.fromkeys(exset.AUTO_ROWS, "攻击力"), other=False)

    def test_exact_coin_drop_and_late_receipt_record_one_named_relic(self):
        series = next(iter(cards.SERIES_CN))
        purchase = {"item": ["relic", 2, series, None, 2100, "buy"], "text": "遗物 2100",
                    "coins": 5000, "left": 2900, "confirmed": True}
        visit = shop.Visit(pending=purchase)
        view = SimpleNamespace(rows=[], items=[], coins=2900)
        ctx = self.shop_context(visit, expected=True)
        ctx.eyes.shop.return_value = view
        ctx.eyes.bought_relic.return_value = 123
        ctx.eyes.relic_table = {123: {"名字": "回执遗物", "标记": 3}}
        shelf = SimpleNamespace(img=object(), page="dlg_shop")
        receipt = SimpleNamespace(img=object(), page="dlg_bought")
        with patch.object(shop, "tap_key", return_value="tapped"):
            view.coins = 5000
            shop.on_shop(ctx, shelf)
            self.assertEqual(visit.spent, 0)
            self.assertEqual(visit.misses, 0)
            view.coins = 2900
            shop.on_shop(ctx, shelf)
            self.assertEqual(visit.spent, 2100)
            self.assertEqual(visit.misses, 0)
            ctx.r.look.return_value = receipt
            for _ in range(shop.RECEIPT_WAITS):
                shop.on_shop(ctx, shelf)
            self.assertIs(visit.late_receipt, purchase)
            shop.on_bought(ctx, receipt)
            shop.on_bought(ctx, receipt)
        self.assertEqual(ctx.state.relics, [123])
        self.assertEqual(ctx.state.tmp.fresh_relics, [])
        self.assertEqual(visit.spent, 2100)
        self.assertEqual(len(visit.bought), 1)
        self.assertEqual(visit.bought[0][1], 3)
        self.assertEqual(visit.batch_bought, [("relic", 2, 2100)])

    def test_receipt_first_records_an_existing_strategy_purchase(self):
        item = ["random", 0, None, None, 900, "buy"]
        visit = shop.Visit(pending={"item": item, "text": "随机印记 900", "left": 600, "confirmed": True})
        ctx = self.shop_context(visit)
        with patch.object(shop, "tap_key", return_value="tapped"):
            receipt = SimpleNamespace(img=object(), page="dlg_bought")
            shop.on_bought(ctx, receipt)
            shop.on_bought(ctx, receipt)
        self.assertEqual(visit.bought, [item[:5]])
        self.assertEqual(visit.spent, 900)
        self.assertEqual(ctx.state.hud.coins, 600)
        self.assertEqual(ctx.state.relics, [])

    def test_expected_shop_reads_past_cheaper_first_row(self):
        mark = Item(0, 0, "random", price=900, state="buy")
        relic = Item(1, 0, "relic", stars=1, price=1350, state="buy", box=(10, 20, 30, 40))
        first = ShopView([mark], [330], 1350)
        lower = ShopView([mark, relic], [260, 514], 1350)
        for expected in (False, True):
            with self.subTest(expected=expected), patch.object(shop, "tap_wait", return_value="tapped") as tap:
                visit = shop.Visit()
                ctx = self.shop_context(visit, expected=expected)
                shelf = SimpleNamespace(img=first, page="dlg_shop")
                ctx.r.look.return_value = shelf
                ctx.eyes.shop.side_effect = lambda view: view
                shop.on_shop(ctx, shelf)
                if not expected:
                    self.assertEqual(visit.pending["item"], mark.as_list())
                    continue
                tap.assert_not_called()
                shelf.img = lower
                shop.on_shop(ctx, shelf)
                tap.assert_not_called()
                shop.on_shop(ctx, shelf)
                self.assertEqual(visit.pending["item"], relic.as_list())
                self.assertEqual(sum(map(len, visit.catalog)), 2)
                tap.assert_called_once()

    @staticmethod
    def shop_context(visit, expected=False):
        return SimpleNamespace(services={"shop": visit}, state=RunState(area=5), log=Mock(), r=Mock(), keep_going=Mock(),
                               cfg={"maze": {"shop": {}}}, opts=RunOptions(shop_expected=expected), eyes=Mock())

    def test_only_first_normal_fight_keeps_team_and_loss_excludes_it(self):
        units = [11, 22, 33, 44, 55]
        frame = TeamScreen(members=[(1, 1, 1, 1)] * 5, member_units=units)
        for enabled, kind, attempt in ((False, "normal", 0), (True, "extreme", 0), (True, "boss", 0),
                                       (True, "normal", 1), (True, "normal", 0)):
            with self.subTest(enabled=enabled, kind=kind, attempt=attempt):
                f = Fight(kind=kind, attempt=attempt)
                ctx = SimpleNamespace(state=RunState(stage=INSIDE, fight=f), opts=RunOptions(keep_team=enabled), services={},
                                      keep_going=Mock(), eyes=Mock(), log=Mock(), judge=Mock(),
                                      r=SimpleNamespace(tap=Mock(return_value="tapped"), wait_leave=Mock()))
                ctx.eyes.team.return_value = frame
                ctx.eyes.names.name.side_effect = str
                with patch.object(team, "_scan", return_value=False) as scan:
                    team.on_team(ctx, SimpleNamespace(page="dlg_team", img=object()))
                if enabled and kind == "normal" and not attempt:
                    self.assertEqual(f.teams, [units])
                    scan.assert_not_called()
                    ctx.r.tap.assert_called_once()
                    ctx.judge.team.assert_not_called()
                    with patch.object(battle.console, "progress"):
                        battle._finish(ctx, f, False, 10, None)
                    self.assertEqual(f.lost, [units])
                    self.assertEqual(f.attempt, 1)
                    self.assertFalse(f.kept)
                else:
                    scan.assert_called_once()
                    ctx.r.tap.assert_not_called()
                    self.assertFalse(f.kept)

    def test_new_options_are_remembered_and_passed_to_the_worker(self):
        default = RunOptions.from_dict({"think": 8})
        self.assertFalse(default.shop_expected)
        self.assertFalse(default.keep_team)
        enabled = RunOptions(shop_expected=True, keep_team=True)
        saved = RunOptions.from_dict(enabled.to_dict(remembered_only=True))
        passed, rest = RunOptions.from_args(saved.to_args())
        self.assertEqual(passed, enabled)
        self.assertEqual(rest, [])


if __name__ == "__main__":
    unittest.main()

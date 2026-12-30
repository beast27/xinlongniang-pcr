"""战前地图/挑战的视觉配对和实际点击。默认离线；可另传实机原图，不上传玩家截图。"""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np

from longniang_pcr.maze import battle
from longniang_pcr.maze.state import Fight, INSIDE
from longniang_pcr.ops.human import Human
from longniang_pcr.ops.imgio import imread
from longniang_pcr.ops.runner import Runner, Seen
from longniang_pcr.ops.vision.pages import PageBook


class BattleReadyLayouts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PageBook(Path(__file__).resolve().parents[1] / "assets/pages")

    def buttons(self, fight, map_style):
        # 只构造布局和缺失/混搭反例；不是实机样本。
        img = np.full((720, 1280, 3), 126, np.uint8)
        def paste(key, x, y):
            t = self.book.tmpl[key]
            h, w = t.shape
            img[y:y+h, x:x+w] = t[:, :, None]
        if fight:
            paste("ready_fight", 1050 if fight == "old" else 1080, 592)
        if map_style == "old":
            paste("ready_map", 740, 592)
        elif map_style == "new":
            paste("ready_map_round", 689, 585)
        return Seen(img, self.book.recognize(img))

    def press(self, before, fresh, branch, kind="normal"):
        # 走正式的 on_ready → tap_wait → Runner.tap。只替换设备、计时和最终发出的触摸。
        human = Human(Mock(), idle=False)
        human.wait = Mock()
        run = Runner(NS(size=(1280, 720)), self.book, human, Mock(), Mock(), step_mode=False)
        run.look = Mock(return_value=fresh)
        run.wait_leave = Mock(return_value=True)
        run._press = Mock()
        state = NS(stage=0 if branch == "resume" else INSIDE, retreat=branch == "retreat",
                   took_over=branch == "takeover", relics_trusted=lambda: True,
                   fight=None if branch == "takeover" else Fight(kind=kind, enemy_read=True))
        ctx = NS(r=run, judge=None, log=run.log, state=state, opts=NS(resume=True),
                 services={"team_reopen": True} if branch == "reopen" else {})
        battle.on_ready(ctx, before)
        return run._press

    def test_complete_layout_required(self):
        for a, b in (("new", "new"), ("old", "old")):
            self.assertEqual(self.buttons(a, b).page, "battle_ready")
        for a, b in (("new", "old"), ("old", "new"), ("new", None), (None, "new")):
            with self.subTest(fight=a, map=b):
                self.assertNotEqual(self.buttons(a, b).page, "battle_ready")

    def check_targets(self, seen, layout):
        # 手工量得的按钮内部（不是从模板命中反推的期望值）。新布局「跳过」在 x≈782–995。
        bounds = ({"map": (690, 590, 742, 630), "fight": (1020, 580, 1220, 630)}
                  if layout == "new" else {"map": (690, 588, 900, 626), "fight": (990, 588, 1190, 626)})
        for branch in ("fight", "reopen", "resume", "retreat", "takeover"):
            press = self.press(seen, seen, branch)
            press.assert_called_once()
            x, y, w, h = press.call_args.args[1]
            x0, y0, x1, y1 = bounds["fight" if branch in ("fight", "reopen") else "map"]
            self.assertTrue(x0 <= x < x+w <= x1 and y0 <= y < y+h <= y1, (branch, (x,y,w,h)))
        for kind in ("extreme", "boss"):
            self.press(seen, seen, "fight", kind).assert_called_once()

    def test_all_ready_actions_target_visible_button(self):
        for layout in ("new", "old"):
            self.check_targets(self.buttons(layout, layout), layout)

    def test_layout_changed_between_decision_and_press(self):
        new, old = self.buttons("new", "new"), self.buttons("old", "old")
        for branch in ("fight", "resume"):
            self.press(old, new, branch).assert_not_called()
            self.press(new, old, branch).assert_not_called()
            self.press(new, self.buttons("new", None), branch).assert_not_called()

    @unittest.skipUnless(os.getenv("LNPCR_BATTLE_READY_FRAME"), "可指定当前国服带「跳过」的战前实机图")
    def test_current_real_screenshot(self):
        img = imread(os.environ["LNPCR_BATTLE_READY_FRAME"])
        seen = Seen(img, self.book.recognize(img))
        self.assertEqual(seen.page, "battle_ready")
        self.assertEqual(set(seen.res.hits), {"ready_map_round", "ready_fight"})
        self.check_targets(seen, "new")


if __name__ == "__main__":
    unittest.main()

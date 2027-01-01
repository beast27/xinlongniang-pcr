"""Offline fixtures for the actual V1.21 master-count and long-press flow.
No emulator or account data required; OCR items and frame equality are simulated.
"""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import numpy as np

from longniang_pcr.account import scanread as R
from longniang_pcr.account import scanpages as P


def item(text, x, y):
    return text, (x, y, 30, 20), .99


def frame(popup=False, val=0, close=True):
    items = [item("特别装备", 300, 50), item("筛选中", 90, 110), item("道具详情", 880, 50)]
    if popup:
        items.append(item("道具详情", 610, 50))
        if close:
            items.append(item("关闭", 625, 640))
    img = np.full((720, 1280, 3), val, np.uint8)
    return img, img, items


class TestScanV121(unittest.TestCase):
    def pages(self, frames):
        taps, swipes = [], []
        pp = P.Pages(None, lambda box,label: taps.append(label),
                     lambda *a, **k: swipes.append(a), lambda _s: None,
                     SimpleNamespace(event=lambda *a, **k: None))
        pp.look = lambda: next(frames)
        return pp, taps, swipes

    def test_master_count(self):
        self.assertEqual(R.knight_page([item("公主骑士强化", 30, 30), item("强化数:112/126", 930, 160)]), "master")
        self.assertEqual(R.knight_masters([item("强化数", 920, 160), item("0/126", 1000, 160)]), (0, 126))
        self.assertIsNone(R.knight_masters([item("127/126", 930, 160)]))
        self.assertIsNone(R.knight_masters([item("6/6", 930, 160), item("1000/1000", 960, 200)]))
        self.assertEqual(R.knight_page([item("公主骑士强化", 30, 30), item("6/6", 930, 160)]), "tree")

    def test_knight_prefers_new_screen_but_has_old_fallback(self):
        for new in (True, False):
            img = np.zeros((720,1280,3),np.uint8)
            master = (img,img,[item("公主骑士强化",30,30), item("角色",100,680)])
            if new:
                master[2].append(item("强化数:112/126",930,160))
            pp, _, _ = self.pages(iter([master]))
            pp._goto = lambda want, cur, text, **kw: master if want == "master" else None
            pp._details = lambda cur, into: cur
            old_calls = []
            def missions(cur):
                old_calls.append(True)
                return 107, cur
            pp._missions = missions
            res = pp.knight()
            self.assertEqual(res["大师技能个数"],112 if new else 107)
            self.assertEqual(len(old_calls),0 if new else 1)

    def test_retries_only_after_popup_closes(self):
        base = frame()
        pp, taps, _ = self.pages(iter([frame(True), base, base]))
        self.assertIs(pp._ex_tap_cell(base,(100,200,56,56),"装备"), base)
        self.assertEqual(len(taps),3)
        self.assertTrue(taps[1].startswith("关闭"))

    def test_retries_after_popup_closes_with_stationary_flicker(self):
        rng = np.random.default_rng(116)
        img = rng.integers(24, 205, (720, 1280, 3), dtype=np.uint8)
        base = (img, img, frame()[2])
        after = (img.astype(np.int16) + 7).astype(np.uint8)
        same_view = (after, after, frame()[2])
        self.assertFalse(P.EXS.list_same(img, after))
        self.assertEqual(P._shift(img, after), 0.0)
        pp, taps, _ = self.pages(iter([frame(True), same_view, same_view]))
        self.assertIs(pp._ex_tap_cell(base, (100,200,56,56), "装备"), same_view)
        self.assertEqual(len(taps), 3)
        self.assertTrue(taps[1].startswith("关闭"))
        # Actually scrolling the list upward by 24 pixels means the old cell position
        # no longer selects the same equipment. A nonmatching list is also unsafe.
        moved = np.roll(img,-24,axis=0)
        unrelated = rng.integers(24,205,img.shape,dtype=np.uint8)
        self.assertEqual(P._shift(img, moved), 24.0)
        self.assertIsNone(P._shift(img, unrelated))
        for wrong in (moved, unrelated):
            changed = (wrong, wrong, frame()[2])
            pp, taps, _ = self.pages(iter([frame(True), changed]))
            self.assertIsNone(pp._ex_tap_cell(base, (100,200,56,56), "装备"))
            self.assertEqual(len(taps), 2)
        changed_page = (after, after, [])
        pp, taps, _ = self.pages(iter([frame(True), changed_page]))
        self.assertIsNone(pp._ex_tap_cell(base,(100,200,56,56),"装备"))
        self.assertEqual(len(taps),2)

    def test_no_retry_if_unclosed(self):
        pp, taps, _ = self.pages(iter([frame(True, close=False)]))
        self.assertIsNone(pp._ex_tap_cell(frame(),(100,200,56,56),"装备"))
        self.assertEqual(taps, ["装备"])

    def test_scroll_popup_does_not_count_as_end(self):
        base = frame()
        pp, taps, swipes = self.pages(iter([frame(True), base, base, frame(val=20)]))
        with patch.object(P, "_shift", return_value=24.0):
            _, moved, why = pp._ex_scroll(base)
        self.assertEqual((moved, why), (24.0, ""))
        self.assertEqual(len(swipes), 3)
        self.assertEqual(len(taps),1)

    def test_scroll_bottom_with_flicker_requiring_measured_zero(self):
        # A geometrically stationary but flickering ★5 full last row. Textures deliberately
        # differ between rows, and only brightness changes; not a claimed live screenshot.
        rng = np.random.default_rng(125)
        base_img = rng.integers(24, 205, (720, 1280, 3), dtype=np.uint8)
        def textured(delta):
            img = (base_img.astype(np.int16) + delta).astype(np.uint8)
            return (img, img, frame()[2])
        base, flicker1, flicker2 = textured(0), textured(7), textured(16)
        self.assertFalse(P.EXS.list_same(base[1], flicker1[1]))
        self.assertFalse(P.EXS.list_same(flicker1[1], flicker2[1]))
        self.assertEqual(P._shift(base[1], flicker1[1]), 0.0)
        self.assertEqual(P._shift(flicker1[1], flicker2[1]), 0.0)
        pp, _, swipes = self.pages(iter([flicker1, flicker1, flicker2, flicker2]))
        _, moved, why = pp._ex_scroll(base)
        self.assertEqual((moved, why), (0.0, ""))
        self.assertEqual(len(swipes), 2)

    def test_scroll_unmeasurable_is_not_end_and_small_motion_preserved(self):
        base = frame()
        diff = frame(val=20)
        pp, _, swipes = self.pages(iter([diff, diff]))
        with patch.object(P, "_shift", return_value=None):
            _, moved, why = pp._ex_scroll(base)
        self.assertIsNone(moved)
        self.assertTrue(why)
        self.assertEqual(len(swipes), 1)
        pp, _, swipes = self.pages(iter([diff]))
        with patch.object(P, "_shift", return_value=2.0):
            _, moved, why = pp._ex_scroll(base)
        self.assertEqual((moved, why), (2.0, ""))
        self.assertEqual(len(swipes), 1)

    def test_two_stationary_observations(self):
        base = frame()
        pp, _, swipes = self.pages(iter([base, base]))
        _, moved, why = pp._ex_scroll(base)
        self.assertEqual((moved, why), (0.0, ""))
        self.assertEqual(len(swipes),2)


if __name__ == "__main__":
    unittest.main()

"""Fixed decision delay; page checks and ordinary reactions are independent."""
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace as NS

import numpy as np

from longniang_pcr.ops.human import Human, HumanParams
from longniang_pcr.ops import runner
from longniang_pcr.ops.vision.pages import PageResult


class DecisionDelayTest(unittest.TestCase):
    def test_default_is_fixed_even_after_hours(self):
        h = Human(Mock(), HumanParams.from_dict({}), rng=Mock(), idle=False)
        h.t0 = 100.0
        with patch("longniang_pcr.ops.human.time.time", return_value=10900.0):
            for _ in range(5):
                self.assertEqual(h.react_delay(think=True), 0.1)
            h.rng.uniform.assert_not_called()
            h._lognorm = Mock(return_value=0.32)
            self.assertAlmostEqual(h.react_delay(), 0.32 * 1.21)

    def test_fixed_delay_does_not_inherit_old_floor(self):
        h = Human(Mock(), idle=False)
        r = NS(human=h)
        with patch.object(runner.time, "time", return_value=100.0):
            for t in (100.0, 99.99, 90.0):
                self.assertEqual(runner.Runner._react(r, NS(t=t), True), 0.1)

    def test_click_still_rechecks_page_and_content(self):
        img = np.zeros((720, 1280, 3), np.uint8)
        before = runner.Seen(img, PageResult("recruit_pick", "pick", "page"))
        for page, same, expected in (("other", True, "changed"),
                                     ("recruit_pick", False, "changed"),
                                     ("recruit_pick", True, "tapped")):
            with self.subTest(page=page, same=same):
                h = Human(Mock(), idle=False)
                h.wait = Mock()
                r = runner.Runner(NS(size=(1280, 720)), Mock(), h, Mock(), Mock(), step_mode=False)
                r.human = h
                r.yield_to_hands = Mock(return_value=False)
                r.look = Mock(return_value=runner.Seen(img, PageResult(page, page, "page")))
                r._press = Mock()
                self.assertEqual(r.tap(before, (100, 100, 100, 50), "choose", think=True,
                                       same_content=lambda _: same), expected)
                h.wait.assert_called_once_with(0.1)
                r.look.assert_called_once()
                self.assertEqual(r._press.call_count, int(expected == "tapped"))

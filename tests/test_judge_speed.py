import time
import unittest

from longniang_pcr.judge import choice, search


class JudgeSpeedTest(unittest.TestCase):
    def test_decisive_needs_a_clear_lead(self):
        self.assertTrue(choice._decisive([0.05, 0.01], 2.0))
        self.assertFalse(choice._decisive([0.02, 0.015], 2.0))
        self.assertTrue(choice._decisive([0.01], 2.0))

    def test_piece_never_takes_more_than_three_tenths_of_the_remaining_budget(self):
        old = dict(search._RATE)
        try:
            search._RATE[False] = 30.0               # 每秒 30 场
            now = 1000.0
            self.assertEqual(search.piece_size(96, False, now + 1.0, now), 9)     # 剩 1 秒：三成 = 9 场
            self.assertEqual(search.piece_size(96, False, now + 0.1, now), 0)     # 连 4 场都装不下：不发
            self.assertEqual(search.piece_size(96, False, None, now), 30)         # 没时限：按 1 秒的量
            self.assertEqual(search.piece_size(96, False, now + 0.2, now), 1)     # 不被四场最小值顶穿
            search._RATE.clear()
            self.assertEqual(search.piece_size(96, False, now - 0.1, now), 0)
            self.assertEqual(search.piece_size(96, False, now + 1.0, now), 6)
        finally:
            search._RATE.clear()
            search._RATE.update(old)


if __name__ == "__main__":
    unittest.main()

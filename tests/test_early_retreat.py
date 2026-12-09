import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock

from longniang_pcr.maze import map as walk
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import AreaMap
from longniang_pcr.maze.state import INSIDE, Hud, RunState


def ctx_for(chars: int, relics: int, *, settle: int = 49500, on: bool = True, unseen: bool = False,
            last: int = 7, col: int = 5) -> NS:
    area = AreaMap(area=5, complete=True, last=last)
    area.rows = {last: {416: "boss"}}
    state = RunState(area=5, col=col, stage=INSIDE, hud=Hud(chars=chars, relics=relics),
                     score_wins={"normal": 6, "extreme": 6}, history_unseen=unseen)
    state.area_map = area
    opts = RunOptions(spend=True, settle=settle, early_retreat=on)
    return NS(state=state, opts=opts, cfg={"maze": {"difficulty": 5}}, log=Mock(), services={})


TILE = NS(kind="shop", label=None)


class EarlyRetreatTest(unittest.TestCase):
    def test_retreats_when_even_a_full_shop_cannot_reach_the_line(self):
        ctx = ctx_for(40, 15)                    # 44,400 + 3,600 = 48,000 < 49,500
        self.assertTrue(walk._early_retreat_before_shop(ctx, TILE))
        self.assertTrue(ctx.state.retreat and ctx.state.restart)
        self.assertIn("48,000", ctx.state.why)
        ctx.log.event.assert_called_with("early_retreat", area=5, col=5, chars=40, relics=15,
                                         projected=44400, bound=3600, threshold=49500)

    def test_keeps_going_when_the_shop_can_still_close_the_gap(self):
        ctx = ctx_for(45, 19)                    # 47,000 + 3,600 = 50,600 >= 49,500
        self.assertFalse(walk._early_retreat_before_shop(ctx, TILE))
        self.assertFalse(ctx.state.retreat)

    def test_switch_and_guards(self):
        self.assertFalse(walk._early_retreat_before_shop(ctx_for(40, 15, on=False), TILE))
        self.assertFalse(walk._early_retreat_before_shop(ctx_for(40, 15, unseen=True), TILE))
        self.assertFalse(walk._early_retreat_before_shop(ctx_for(40, 15, last=8), TILE))   # 这一格后面还有一列
        self.assertFalse(walk._early_retreat_before_shop(ctx_for(40, 15), NS(kind="relic", label=None)))
        self.assertFalse(walk._early_retreat_before_shop(ctx_for(40, 15, settle=0), TILE))


if __name__ == "__main__":
    unittest.main()

"""只对可靠的一队模拟预报与实战不符的情况提示核实练度。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.maze import battle
from longniang_pcr.maze.state import Fight, RunState


class DefeatTrainingHintTest(unittest.TestCase):
    def make_run(self, **changes):
        u = [10, 20, 30, 40, 50]
        fields = dict(kind="boss", quest=770531601, teams=[u], plan_roster=tuple(u),
                      plan_borrowed=(20,), verified_hint_key=(770531601, 0, tuple(u)), predicted={"赢": True, "复核种子": 5, "接力": False})
        f = Fight(**(fields | changes))
        ctx = NS(state=RunState(area=5, roster=u, borrowed=[20], fight=f), services={}, log=Mock(),
                 judge=None, eyes=NS(names=NS(name=lambda v: f"角色{v}")))
        return ctx, f

    def finish(self, ctx, f, won=False):
        with patch.object(battle.team, "reset"), patch.object(battle.console, "progress"):
            battle._finish(ctx, f, won, 10.0, 90)

    def hints(self, ctx):
        return [c for c in ctx.log.event.call_args_list if c.args[0] == "battle_training_check"]

    def test_expected_win_but_lost_emits_one_hint_and_keeps_normal_loss_bookkeeping(self):
        ctx, f = self.make_run(sims=0)  # 已复核的第五层预计算可直接用，不需要现场重算
        self.finish(ctx, f)
        events = self.hints(ctx)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kwargs["assumed_npc"], [20])
        self.assertEqual(events[0].kwargs["team"], [10, 20, 30, 40, 50])
        msg = " ".join(c.args[0] for c in ctx.log.say.call_args_list)
        for detail in ("可能", "当前账号档案", "角色10", "角色50", "专一／专二", "实战 EX", "NPC（无 EX）"):
            self.assertIn(detail, msg)
        self.assertEqual(ctx.state.losses, 1)
        self.assertEqual(f.lost, [[10, 20, 30, 40, 50]])
        self.assertEqual(f.attempt, 1)
        battle._late_result(ctx, won=False)
        self.assertEqual(len(self.hints(ctx)), 1)
        self.assertEqual(ctx.state.losses, 1)

    def test_unknown_weak_relay_or_changed_evidence_and_real_wins_do_not_warn(self):
        cases = (
            dict(quest=None),
            dict(predicted={"赢": True, "胜率": 1.0}),
            dict(predicted={"赢": True, "复核种子": 4}),
            dict(predicted={"赢": True, "复核种子": 5, "胜率": 0.8}),
            dict(predicted={"赢": True, "复核种子": 5, "接力": True}),
            dict(predicted={"赢": False, "复核种子": 5}),
            dict(plan_roster=(10, 20, 30, 40, 51)),
            dict(plan_borrowed=()),
            dict(kind="extreme", attempt=1),
            dict(quest=770531602),
            dict(teams=[[50, 40, 30, 20, 10]]),
        )
        for values in cases:
            with self.subTest(values=values):
                ctx, f = self.make_run(**values)
                self.finish(ctx, f)
                self.assertFalse(self.hints(ctx))
        ctx, f = self.make_run()
        self.finish(ctx, f, won=True)
        self.assertFalse(self.hints(ctx))

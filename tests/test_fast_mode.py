"""原前台/后台入口的快速模式回归（无真实游戏或后端）。"""
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.state import RunState, Fight, INSIDE
from longniang_pcr.maze import team, depart, map as maze_map, status, loop
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.judge import judge as J
from longniang_pcr.judge.fast_mode import FastBook, FastGate, group, target, qualifies
from longniang_pcr.judge.search import Evaluator, QuestInfo, Situation, SEEDS, norm
from longniang_pcr.judge.onet import Budget, quick_one
from longniang_pcr.sim.gamedata import Quest, Enemy
from longniang_pcr.sim.request import Outcome, RESULT_WIN, RESULT_LOSE, FPS
from longniang_pcr.sim.resource import ResourceLedger
from longniang_pcr.sim import simulator


def quest(qid,kind="extreme",area=1,units=(304809,),hp=100):
    return Quest(qid,kind,area,qid,tuple(Enemy(qid*10+i,str(u),u,hp) for i,u in enumerate(units)),limit_time=90)

A=quest(101)
B=quest(201,area=2,hp=200)
C=quest(202,area=2,units=(304404,))
N1=quest(301,"normal",1,(1,2,3))
N2=quest(302,"normal",1,(1,3,2))
BOSS=quest(501,"boss",5,(4000,))
ROSTER=tuple(range(1,9))
T1=(1,2,3,4,5);T2=(1,2,3,4,6)


@dataclass
class Account:
    training:int=1
    def to_json(self):return str(self.training)


class Backend:
    ready=True
    def __init__(self, rule=None):
        self.calls=[]
        self.rule=rule or (lambda b,a: (RESULT_WIN,8.))
        self.status=NS(program="test")
        self.version="data1"
    def data_key(self):return self.version
    def run(self,battles,account,**_):
        self.calls.extend((b,account.training) for b in battles)
        return [Outcome(True,result=r,frames=round(sec*FPS),damage=100,players=list(b.team),seed=b.seed)
                for b in battles for r,sec in [self.rule(b,account)]]


def setup(enabled=True,rule=None):
    sim=Backend(rule);acc=Account()
    judge=J.Judge(sim,acc,{"judge":{"fast_mode":enabled,"experimental_speed":True}},Mock())
    ls=[A,B,C,N1,N2,BOSS]
    judge.gd=NS(version="db",quests={q.id:q for q in ls},
                quests_for=lambda kind,area,difficulty:[q for q in ls if q.kind==kind and q.area==area])
    judge.begin_lap()
    return judge,sim,acc


def state(q=A):
    s=RunState(area=q.area,roster=list(ROSTER))
    s.hud.coins=5000
    s.hud.chars=len(s.roster);s.hud.relics=len(s.relics);s.roster_hands=0
    s.fight=Fight(kind=q.kind,quest=q.id)
    return s


def make_ev(sim,q,sit=None):
    return Evaluator(sim,Account(),sit or Situation.of(ROSTER,[],5000,5),
                     {q.id:QuestInfo(q.id,False,sum(e.hp for e in q.enemies))})


class FastModeTest(unittest.TestCase):
    def test_group_and_target_actual_unit_order(self):
        self.assertEqual(group(A),group(B))
        self.assertNotEqual(group(A),group(C))
        self.assertNotEqual(group(N1),group(N2))
        self.assertNotEqual(group(quest(55,units=(304809,304809))),group(A))
        self.assertEqual(target(N1),80)
        self.assertEqual(target(A),70)
        self.assertEqual(target(quest(9,units=(310707,))),60)
        self.assertEqual(target(quest(10,units=(261001,322702))),60)
        self.assertEqual(target(quest(11,units=(265000,313709))),50)
        self.assertEqual(target(quest(12,units=(265000,100))),70)
        self.assertEqual(target(quest(13,units=(261001,100))),70)
        self.assertIsNone(target(BOSS))
        self.assertTrue(qualifies(Outcome(True,result=RESULT_WIN,frames=20*FPS),A))
        self.assertFalse(qualifies(Outcome(True,result=RESULT_WIN,frames=20*FPS+1),A))
        self.assertFalse(qualifies(Outcome(True,result=RESULT_LOSE,frames=1),A))
        self.assertFalse(qualifies(Outcome(False,result=RESULT_WIN,frames=1),A))

    def test_only_five_actual_results_and_distinct_team_are_proof(self):
        sim=Backend();ev=make_ev(sim,A);book=FastBook()
        ev.run(ev.need([T1],[A.id],SEEDS[:1]),None)
        gate=FastGate(book,ev,[A],"build",Budget(max_teams=0))
        self.assertFalse(gate.scores())
        self.assertIsNone(gate.check())
        ev.run(ev.need([T1,T1,tuple(reversed(T1))],[A.id],SEEDS),None)
        gate=FastGate(book,ev,[A],"build",Budget(max_teams=0))
        self.assertEqual(len(gate.scores()),1)
        self.assertIsNone(gate.check())
        ev.run(ev.need([T2],[A.id],SEEDS),None)
        gate=FastGate(book,ev,[A],"build",Budget(max_teams=0))
        self.assertEqual(len(gate.check()),2)
        self.assertEqual(len(book.read(A)),2)

    def test_exact_proof_and_cross_layer_recheck_via_public_team_entry(self):
        j,sim,_=setup()
        s=state(A);ans=j.team(s)
        self.assertTrue(ans.predicted["赢"])
        self.assertEqual(ans.method,"快速模式（达标队）")
        old={p.team for p in j.fast_book.read(A)}
        self.assertEqual(len(old),2)
        n=len(sim.calls);again=j.team(s);self.assertEqual(len(sim.calls),n)
        self.assertIn(norm(again.teams[0]),old)
        cross=state(B);ans=j.team(cross)
        calls=sim.calls[n:]
        self.assertEqual(len(calls),10)
        self.assertEqual({b.quest for b,_ in calls},{B.id})
        self.assertEqual({b.team for b,_ in calls},old)
        self.assertEqual({b.seed for b,_ in calls},set(SEEDS))
        self.assertIn(norm(ans.teams[0]),old)

    def test_all_current_sim_inputs_invalidate_same_quest_proof(self):
        j,sim,acc=setup();s=state();j.team(s)
        mutations=(lambda:setattr(s,"relics",[11]),lambda:setattr(s.hud,"coins",5100),
                   lambda:setattr(s,"borrowed",[1]),lambda:setattr(s,"roster",list(range(1,10))),
                   lambda:setattr(acc,"training",2),lambda:setattr(sim,"version","data2"))
        for change in mutations:
            change();s.hud.chars=len(s.roster);s.hud.relics=len(s.relics);n=len(sim.calls)
            ans=j.team(s)
            self.assertEqual(len(sim.calls)-n,10)
            self.assertTrue(ans.predicted["赢"])
            self.assertEqual({b.quest for b,_ in sim.calls[n:]},{A.id})
        self.assertEqual({a for _,a in sim.calls[-10:]},{2})
        self.assertTrue(all(b.coins==5100 and b.relics==(11,) and b.borrowed==(1,) and 9 in b.owned
                            for b,_ in sim.calls[-10:]))
        # 新阶段同为单敌人可以复验旧队，但不同敌阵不能沿用旧模拟胜利。
        n=len(sim.calls);j.team(state(C))
        self.assertEqual(len(sim.calls)-n,10)
        self.assertEqual({b.quest for b,_ in sim.calls[n:]},{C.id})
        self.assertEqual({b.seed for b,_ in sim.calls[n:]},set(SEEDS))

    def test_same_id_changed_enemy_stats_and_untrusted_inputs(self):
        j,sim,_=setup();s=state();j.team(s)
        j.gd.quests[A.id]=quest(A.id,hp=12345)
        n=len(sim.calls);j.team(s)
        self.assertEqual(len(sim.calls)-n,10) # same ID and build, actual enemy values changed
        self.assertEqual(j.fast_book.read(A)[0].context[-1][0][-1],12345)
        for field in ("unknown_joins","unconfirmed","coins"):
            s=state()
            if field=="unknown_joins":s.unknown_joins=1
            elif field=="unconfirmed":s.synced=False
            else:s.hud.coins=None
            with patch.object(J,"FastGate",side_effect=AssertionError("untrusted input used fast proof")):
                a=j.team(s)
                self.assertTrue(a.predicted["赢"])
                self.assertNotEqual(a.method,"快速模式（达标队）")

    def _context(self, j, s, **kwargs):
        r=NS(hands=None,hand_asks=[])
        return NS(state=s,judge=j,opts=RunOptions(fast_mode=True),cfg={"maze":{}},
                  services={},r=r,log=Mock(),eyes=NS(names=NS(name=str)),**kwargs)

    def _plan(self, ctx, *, incomplete=False, borrowed=(), keep_plan=False):
        if not keep_plan:
            ctx.state.fight.teams=[]
        ed=team.Edit(0,phase="scan")
        ed.tabs=["all"]
        cards=[ListCard(u,u,False,False,(0,0,10,10),220,unit_read=u) for u in ctx.state.roster]
        ts=TeamScreen(tab="all",boss_tab=0,cards=cards,row_full=incomplete)
        if incomplete:
            ed.scroll=team.MAX_LIST_SCROLL
        self.assertTrue(team._scan(ctx,NS(img=None),ts,ed))
        self.assertEqual(ed.full_tabs,{"all"} if incomplete else set())
        ctx.services["expected_borrowed"]=lambda u: u in borrowed
        team._plan(ctx,NS(img=None),ts,ed)

    def test_actual_incomplete_scan_neither_foreground_nor_background_shortcut(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        self.assertEqual(j.team(s).method,"快速模式（达标队）")
        n=len(sim.calls);proofs=j.fast_book.read(A)
        self._plan(ctx,incomplete=True)
        self.assertEqual(s.roster_hands,-1);self.assertFalse(j.situation(s).fast_trusted)
        self.assertNotIn("五种子均达时间线",s.fight.reason)
        self.assertGreater(len(sim.calls),n)
        self.assertEqual(j.fast_book.read(A),proofs)
        j.precompute(s,route_scope={"extreme"})
        self.assertTrue(any(spec[0]=="one" and A.id in spec[2] and not spec[1].fast_trusted for spec in j._queue))
        j.pre_extremes(s,False,priority=A.id)
        self.assertTrue(any(spec[0]=="pre_extreme" and A.id in spec[2] and not spec[1].fast_trusted for spec in j._queue))
        # 真实完整扫描再确认同一名单，不是永久禁用快速模式，也不为同一输入重发。
        n=len(sim.calls);self._plan(ctx)
        self.assertTrue(j.situation(s).fast_trusted)
        self.assertIn("五种子均达时间线",s.fight.reason)
        self.assertEqual(len(sim.calls),n)
        j.pre_extremes(s,False,priority=A.id)
        self.assertFalse(any(spec[0]=="pre_extreme" and A.id in spec[2] for spec in j._queue))
        # 实际定向扫描找人不全会保留原计划然后完整重扫。即便 f.teams 已有值，也要撤掉快速计划。
        self.assertTrue(s.fight.fast_plan)
        self._plan(ctx,incomplete=True,keep_plan=True)
        self.assertFalse(s.fight.fast_plan)
        self.assertNotIn("五种子均达时间线",s.fight.reason)

    def test_hud_mismatch_takeover_and_hand_validity(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        j.fast_hand_count=lambda:team._hands(ctx)
        j.team(s)
        for mut,undo in (
            (lambda:setattr(s.hud,"chars",9),lambda:setattr(s.hud,"chars",8)),
            (lambda:setattr(s.hud,"relics",1),lambda:setattr(s.hud,"relics",0)),
            (lambda:setattr(s,"took_over",True),lambda:setattr(s,"took_over",False)),
        ):
            mut();self.assertFalse(j.situation(s).fast_trusted)
            self.assertFalse(j._fast_cached_pair(j.situation(s),(A.id,),j._final_stamp()))
            with patch.object(J,"FastGate",side_effect=AssertionError("untrusted input used fast proof")):
                self.assertNotEqual(j.team(s).method,"快速模式（达标队）")
            undo();self.assertTrue(j.situation(s).fast_trusted)
        # 人工操作一次，陈旧的完整名单/HUD都不能冒充本次证据。
        ctx.r.hand_asks.append(1.0)
        self.assertFalse(j.situation(s).fast_trusted)
        self._plan(ctx)
        self.assertEqual(s.roster_hands,1)
        self.assertFalse(j.situation(s).fast_trusted)  # 尚欠本次完整 HUD
        maze_map._read_hud(ctx,{"chars":8,"relics":0,"coins":5000})
        self.assertTrue(j.situation(s).fast_trusted)
        # 真实中途接管要求遗物清单额外核对，单有数量不算。
        s.took_over=True;s.relics_seen=False
        self.assertFalse(j.situation(s).fast_trusted)
        status._apply(ctx,[])
        self.assertTrue(j.situation(s).fast_trusted)

    def test_real_join_receipt_borrow_ambiguity_and_pending_hud(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        def receipt(unit,borrowed=False):
            s.tmp.join_done=False
            ctx.eyes.joined=lambda _: [NS(unit=unit,guess="")]
            ctx.services["expected_borrowed"]=lambda u: borrowed and u==unit
            with patch.object(depart,"tap_key",return_value="changed"):
                depart.on_join(ctx,NS(img=None,res=NS(name="角色加入")))
        j.team(s);n=len(sim.calls)
        receipt(9)
        # 收据先于地图 HUD，实际已确认新增角色，保留本次快速补验资格。
        self.assertEqual((s.hud.chars,len(s.roster),s.fast_pending_chars),(8,9,1))
        self.assertTrue(j.situation(s).fast_trusted)
        self.assertTrue(any(spec[0]=="ext_cover" and A.id in spec[2] and spec[1].fast_trusted for spec in j._queue))
        self.assertEqual(j.team(s).method,"快速模式（达标队）")
        self.assertEqual(len(sim.calls)-n,10)
        maze_map._read_hud(ctx,{"chars":9,"relics":0,"coins":5000})
        self.assertEqual(s.fast_pending_chars,0)
        self.assertTrue(j.situation(s).fast_trusted)
        # 真实同名借用身份改变，RunState.join自身宣布名单失效，on_join随即排背景。
        receipt(1,True)
        self.assertEqual(s.roster_hands,-1)
        self.assertFalse(j.situation(s).fast_trusted)
        self.assertTrue(any(spec[0]=="one" and A.id in spec[2] and not spec[1].fast_trusted for spec in j._queue))
        self.assertNotEqual(j.team(s).method,"快速模式（达标队）")
        self._plan(ctx,borrowed=(1,))
        self.assertTrue(j.situation(s).fast_trusted)
        self.assertIn("五种子均达时间线",s.fight.reason)

    def test_first_formation_full_frame_before_decision_and_partial_handoff(self):
        j,sim,a=setup();s=state(N1);s.roster_hands=-1
        ctx=self._context(j,s)
        ctx.services["expected_borrowed"]=lambda u:False
        j.fast_hand_count=lambda:team._hands(ctx)
        j.gd.units={u:NS(talent=1) for u in s.roster}
        a.units={u:True for u in s.roster}
        cards=[ListCard(u,u,False,False,(0,0,10,10),220,unit_read=u) for u in s.roster]
        ts=TeamScreen(tab="all",boss_tab=0,one_screen=True,cards=cards)
        ed=team.Edit(0,formation="front")
        self.assertFalse(j.situation(s).fast_trusted)
        team._target_scan(ctx,ts,ed,formation=True)
        self.assertEqual(s.roster_hands,0)
        self.assertTrue(j.situation(s).fast_trusted)
        self.assertIn("五种子均达时间线",s.fight.reason)
        # 一次普通让手才可能用旧名单做定向定位，但仍不能提前停搜索。
        ctx.r.hands=NS(waits=[1.5])
        s.fight.teams=[];ts.one_screen=False;ts.cards=cards[:4]
        ts.members=[(1,2,3,4)]*5;ts.member_units=[1,2,3,4,5]
        ed=team.Edit(0,formation="front")
        self.assertEqual(team._formation_roster_source(ctx,ts,ed),"handoff_visible")
        team._target_scan(ctx,ts,ed,formation=True)
        self.assertEqual(s.roster_hands,0)
        self.assertFalse(j.situation(s).fast_trusted)
        self.assertNotIn("五种子均达时间线",s.fight.reason)

    def test_recovery_revokes_fast_proofs_but_not_boss_semantics(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        s.stage=INSIDE
        j.team(s)
        ctx.recovery=NS(recovering=True,why="test")
        loop.mark_rejoin(ctx)
        self.assertTrue(s.rejoin)
        self.assertEqual((s.roster_hands,s.fast_hud_hands),(-1,-1))
        self.assertFalse(j.situation(s).fast_trusted)
        s.rejoin=False
        maze_map._read_hud(ctx,{"chars":8,"relics":0,"coins":5000})
        self.assertFalse(j.situation(s).fast_trusted)
        self._plan(ctx)
        self.assertTrue(j.situation(s).fast_trusted)
        # 不因快速模式的名单门闸重建未改动的首领/印记判断局面。
        s.roster_hands=-1
        self.assertTrue(j.situation(s,fast_check=False).fast_trusted)
        self.assertFalse(j.situation(s).fast_trusted)
        s.area=5;s.fight=Fight(kind="boss",quest=BOSS.id)
        expected=j.situation(s,fast_check=False)
        with patch.object(j,"_final_team",return_value=J.TeamAnswer([[1,2,3,4,5]])) as final:
            j.team(s)
        self.assertEqual(final.call_args.args[1],expected)

    def test_stable_map_missing_coin_revokes_fast_pair_and_clear_map_recovers(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        j.fast_hand_count=lambda:team._hands(ctx)
        before={"chars":8,"relics":0,"chests":6,"coins":8675}
        maze_map._read_hud(ctx,before);j.team(s)
        n=len(sim.calls)
        # 来源：真局金币 8675→11675 的可行动地图，遮盖金币字段返回 None；
        # 保留原有旧数不等同于这一眼读到了有效的新数字。
        maze_map._read_hud(ctx,{**before,"coins":None})
        self.assertEqual(s.hud.coins,8675)
        self.assertTrue(s.synced)
        self.assertEqual(s.fast_hud_hands,-1)
        self.assertFalse(j.situation(s).fast_trusted)
        self.assertFalse(j._fast_cached_pair(j.situation(s),(A.id,),j._final_stamp()))
        self.assertNotEqual(j.team(s).method,"快速模式（达标队）")
        self.assertGreater(len(sim.calls),n)
        j.pre_extremes(s,False,priority=A.id)
        self.assertTrue(any(spec[0]=="pre_extreme" and A.id in spec[2] and not spec[1].fast_trusted for spec in j._queue))
        # 再次仅局部读到数字，并没有完整复核，不能以同一人工世代恢复。
        maze_map._read_hud(ctx,{"chars":8,"relics":0})
        self.assertFalse(j.situation(s).fast_trusted)
        maze_map._read_hud(ctx,{**before,"coins":11675})
        n=len(sim.calls)
        self.assertEqual(j.team(s).method,"快速模式（达标队）")
        self.assertEqual(len(sim.calls)-n,10)
        self.assertTrue(j.situation(s).fast_trusted)
        n=len(sim.calls);j.team(s)
        self.assertEqual(len(sim.calls),n)

    def test_stable_map_necessary_field_validity_and_optional_chest(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        s.relics=[44];s.hud.relics=1
        full={"chars":8,"relics":1,"chests":6,"coins":8675}
        maze_map._read_hud(ctx,full);j.team(s)
        n=len(sim.calls)
        for field,value in (("chars",None),("relics",None),("chars",7),("relics",0)):
            maze_map._read_hud(ctx,{**full,field:value})
            self.assertEqual((s.hud.chars,s.hud.relics),(8,1))  # 原流程的保留值不改
            self.assertFalse(j.situation(s).fast_trusted)
            self.assertFalse(j._fast_cached_pair(j.situation(s),(A.id,),j._final_stamp()))
            maze_map._read_hud(ctx,full)
            self.assertTrue(j.situation(s).fast_trusted)
            self.assertEqual(j.team(s).method,"快速模式（达标队）")
            self.assertEqual(len(sim.calls),n)  # 已重新确认同一输入
        # 宝箱只参与结算统计，不是模拟输入；合法的金币减少是商店消费。
        maze_map._read_hud(ctx,{**full,"chests":None})
        self.assertTrue(j.situation(s).fast_trusted)
        j.team(s);self.assertEqual(len(sim.calls),n)
        maze_map._read_hud(ctx,{**full,"coins":6000})
        self.assertTrue(j.situation(s).fast_trusted)
        j.team(s);self.assertEqual(len(sim.calls)-n,10)

    def test_relic_receipt_ahead_of_hud_and_subsequent_mismatch(self):
        j,sim,_=setup();s=state();ctx=self._context(j,s)
        j.team(s);n=len(sim.calls)
        depart.note_relics(ctx,[44])
        self.assertEqual((s.hud.relics,len(s.relics),s.fast_pending_relics),(0,1,1))
        self.assertTrue(j.situation(s).fast_trusted)
        self.assertEqual(j.team(s).method,"快速模式（达标队）")
        self.assertEqual(len(sim.calls)-n,10)
        maze_map._read_hud(ctx,{"chars":8,"relics":1,"coins":5000})
        self.assertEqual(s.fast_pending_relics,0);self.assertTrue(j.situation(s).fast_trusted)
        s.gain_relic(45)
        self.assertTrue(j.situation(s).fast_trusted)
        maze_map._read_hud(ctx,{"chars":8,"relics":1,"coins":5000})
        self.assertEqual(s.fast_pending_relics,0)
        self.assertFalse(j.situation(s).fast_trusted)
        status._apply(ctx,[44])
        self.assertTrue(j.situation(s).fast_trusted)

    def test_one_seed_or_one_recheck_failure_searches_for_replacement(self):
        j,sim,_=setup();s=state();j.team(s)
        prior={p.team for p in j.fast_book.read(A)};bad=sorted(prior)[0]
        sim.rule=lambda b,a:(RESULT_WIN,30. if b.team==bad and b.seed==SEEDS[-1] else 8.)
        s.relics=[99];s.hud.relics=1;n=len(sim.calls)
        ans=j.team(s)
        self.assertTrue(ans.predicted["赢"])
        current={p.team for p in j.fast_book.read(A) if p.context[0].relics==(99,)}
        self.assertEqual(len(current),2)
        self.assertNotIn(bad,current)
        self.assertGreater(len(sim.calls)-n,10)
        self.assertTrue(any(b.team==bad and b.seed==SEEDS[-1] for b,_ in sim.calls[n:]))
        self.assertNotIn(norm(ans.teams[0]),[bad])

    def test_no_threshold_solution_original_fallback_and_budget(self):
        j,sim,_=setup(rule=lambda b,a:(RESULT_WIN,35.))
        s=state();ans=j.team(s)
        self.assertTrue(ans.predicted["赢"])
        self.assertNotEqual(ans.method,"快速模式（达标队）")
        self.assertEqual(j.fast_book.read(A),())
        ev=make_ev(sim,A);book=FastBook()
        n=len(sim.calls)
        gate=FastGate(book,ev,[A],"x",Budget(max_teams=0))
        self.assertIsNone(gate.check())
        self.assertEqual(len(sim.calls),n)

    def test_generic_groups_keep_separate_evidence_require_common_pair(self):
        sim=Backend(lambda b,a:(RESULT_WIN,5. if (b.quest==N1.id and b.team==T1 or b.quest==N2.id and b.team==T2) else 15.))
        sit=Situation.of(ROSTER,[],5000,5)
        ev=Evaluator(sim,Account(),sit,{q.id:QuestInfo(q.id,False,100) for q in [N1,N2]})
        ev.run(ev.need([T1,T2],[N1.id,N2.id],SEEDS),None)
        g=FastGate(FastBook(),ev,[N1,N2],"stamp",Budget(max_teams=0))
        self.assertEqual([p.team for p in g.book.read(N1)],[T1])
        self.assertEqual([p.team for p in g.book.read(N2)],[T2])
        self.assertEqual(g.scores(),[])
        self.assertIsNone(g.check())

    def test_normal_unknown_enemy_uses_common_current_representatives(self):
        j,sim,_=setup()
        s=state(N1);s.fight.quest=None
        ans=j.team(s)
        self.assertTrue(ans.generic)
        self.assertEqual(ans.method,"快速模式（代表关达标队）")
        current1=j.fast_book.read(N1);current2=j.fast_book.read(N2)
        self.assertEqual({p.team for p in current1},{p.team for p in current2})
        n=len(sim.calls)
        j.team(s)
        self.assertEqual(len(sim.calls),n)
        # Scheduling all other route tasks continues, but no fresh generic normal job for the current pair.
        s.bosses=[None,None]
        j.precompute(s,route_scope={"normal"})
        self.assertFalse(any(spec[0]=="one" and N1.id in spec[2] for spec in j._queue))
        s.relics=[12];s.hud.relics=1
        j.precompute(s,route_scope={"normal"})
        self.assertTrue(any(spec[0]=="one" and N1.id in spec[2] for spec in j._queue))
        j.team(s)
        self.assertGreater(len(sim.calls),n)
        self.assertEqual({b.relics for b,_ in sim.calls[n:]},{(12,)})
        self.assertEqual({b.quest for b,_ in sim.calls[n:]},{N1.id,N2.id})

    def test_background_two_teams_stop_and_pre_extreme_done_and_retry(self):
        j,sim,_=setup();s=state()
        spec=("one",j.situation(s),(A.id,),False,())
        for _ in range(6):
            if j._step(spec):break
        self.assertEqual(len(j.fast_book.read(A)),2)
        n=len(sim.calls);self.assertTrue(j._step(spec));self.assertEqual(len(sim.calls),n)
        j.pre_extremes(s,False,priority=A.id)
        pre=("pre_extreme",j.situation(s),(A.id,),False,())
        self.assertNotIn(pre,j._queue)
        self.assertNotIn(pre,j._full)
        self.assertEqual(len(sim.calls),n)
        cross=state(B)
        j.pre_extremes(cross,False,priority=B.id)
        pre2=("ext_cover",j.situation(cross),(B.id,),False,())
        self.assertIn(pre2,j._queue)
        self.assertTrue(j._step(pre2));self.assertTrue(j._step(pre2))
        self.assertEqual(len(sim.calls)-n,10)
        n=len(sim.calls)
        ans=j.team(s);first=norm(ans.teams[0]);s.fight.teams=[list(first)]
        self.assertTrue(j.prepare_retry(s))
        retry=("full_one",j.situation(s),(A.id,),False,(first,))
        self.assertTrue(j._full_step(retry))
        self.assertTrue(j._full[retry].done)
        self.assertEqual(len(sim.calls),n)
        s.fight.lost=[list(first)];s.fight.attempt=1
        answer=j.team(s)
        self.assertNotEqual(norm(answer.teams[0]),first)
        self.assertTrue(answer.predicted["赢"])
        second=norm(answer.teams[0]);s.fight.teams=[list(second)]
        self.assertTrue(j.prepare_retry(s))
        bad=tuple(sorted((first,second)))
        retry2=("full_one",j.situation(s),(A.id,),False,bad)
        with patch.object(J,"full_one",wraps=J.full_one) as search:
            j._full_step(retry2)
            search.assert_called()
        self.assertGreater(len(sim.calls),n)
        s.fight.lost=[list(first),list(second)];s.fight.attempt=2
        third=j.team(s)
        self.assertNotIn(norm(third.teams[0]),bad)

    def test_disable_and_boss_original_path_and_new_lap(self):
        j,sim,_=setup(False);s=state()
        with patch.object(J,"FastGate",side_effect=AssertionError("disabled called gate")):
            a=j.team(s)
        self.assertTrue(a.predicted["赢"])
        self.assertIsNone(j.fast_book)
        j,sim,_=setup();b=state(BOSS)
        with patch.object(j,"_final_team",return_value=J.TeamAnswer([[1,2,3,4,5]])) as final:
            j.team(b);final.assert_called_once()
        self.assertFalse(j._fast_allowed([BOSS.id]))
        j.team(state());self.assertTrue(j.fast_book.read(A))
        j.seal_lap("test");n=len(sim.calls)
        with self.assertRaises(J.JudgeDown):j.team(state())
        self.assertEqual(len(sim.calls),n)
        j.begin_lap();self.assertEqual(j.fast_book.read(A),())

    def test_fast_setting_args_and_keep_team_does_not_bypass_verification(self):
        self.assertFalse(RunOptions().fast_mode)
        opts=RunOptions.from_dict({"fast_mode":True,"keep_team":True})
        self.assertTrue(RunOptions.from_args(opts.to_args())[0].fast_mode)
        self.assertTrue(opts.to_dict(remembered_only=True)["fast_mode"])
        s=state(N1);ctx=NS(state=s,opts=opts,services={})
        ed=NS(keep_checked=False)
        self.assertTrue(team._check_keep(ctx,NS(boss_tab=0),ed))
        self.assertTrue(ed.keep_checked)
        self.assertFalse(s.fight.teams)

    def test_real_background_cancel_before_transport_in_fast_gate(self):
        j,sim,_=setup()
        resources=ResourceLedger();resources.begin()
        sim.work_context=lambda task,area,col,**kw:resources.scope(task,area,col,kw.get("cancel"))
        ready,go=threading.Event(),threading.Event()
        sent=[]
        def run(battles,account,**_kw):
            work=resources.work()
            def dispatch():
                ready.set()
                self.assertTrue(go.wait(4))
                if not resources.dispatch(work,len(battles)):
                    raise simulator._BatchAbandoned("task_cancelled")
            def transport(req,timeout):
                sent.extend(battles)
                return [Outcome(True,result=RESULT_WIN,frames=8*FPS,seed=b.seed) for b in battles]
            try:
                with patch.object(simulator,"_send",side_effect=transport):
                    return simulator._send_watched(object(),lambda _:None,dispatch=dispatch,
                        budget_watch=lambda _: None,returned=lambda ok:resources.returned(work,len(battles),ok))
            except simulator._BatchAbandoned:
                return [None]*len(battles)
        sim.run=run
        s=state(B)
        spec=("one",j.situation(s),(B.id,),False,())
        j._queue.append(spec)
        # Actual route scope cancels the last extreme: current fight has won and only shop remains.
        tags={1:"normal",2:"extreme",3:"shop"}
        qstate=NS(area=2,col=2,cur_ly=0,blind=False,rejoin=False,roster=[],wins={},defeated_bosses={},
                  fight=NS(kind="extreme",result=True,teams=[]),
                  area_map=NS(area=2,last=3,complete=True,kind=lambda x,y:tags.get(x)),
                  route=NS(path=[(1,0),(2,0),(3,0)],kinds=list(tags.values()),ok=True,unsure=False))
        child=threading.Thread(target=j._background,daemon=True);child.start()
        try:
            self.assertTrue(ready.wait(3))
            j.sync_route(qstate)
            self.assertTrue(j._active_cancelled.is_set())
        finally:
            go.set();j._closed.set();child.join(4)
        self.assertEqual(sent,[])
        self.assertGreater(resources.summary()["tasks"][0].get("blocked",0),0)
        self.assertEqual(resources.summary()["tasks"][0].get("sent",0),0)

"""第二阶段精确覆盖及调度：真实判断/路线入口，受控结果，不启动实机。"""
from types import SimpleNamespace as N
from unittest import TestCase
from unittest.mock import Mock,patch
import threading
import time

from test_fast_mode import quest,state,Account,Backend,ROSTER,SEEDS
from longniang_pcr.judge import judge as J
from longniang_pcr.judge.coverage import family, general, CoverGate, Headroom, OPT_PROBES
from longniang_pcr.judge.search import norm
from longniang_pcr.judge.onet import Budget
from longniang_pcr.sim.request import Outcome,RESULT_WIN,RESULT_LOSE,FPS
from longniang_pcr.sim.resource import ResourceLedger
from longniang_pcr.sim import simulator
from longniang_pcr.maze import team as maze_team
from longniang_pcr.maze.eyes import TeamScreen
from longniang_pcr.maze.state import Fight
from longniang_pcr.maze.options import RunOptions

Q=[quest(101,units=(303101,)),quest(102,units=(303102,)),quest(103,units=(303103,)),
   quest(104,units=(303104,)),quest(105,units=(303105,))]
M=[quest(201+i,units=tuple(range(301100+i,301105+i))) for i in range(2)]
X=quest(301,units=(310707,))
H=quest(302,units=(261001,322702))
L=quest(303,units=(265000,313709))
U=quest(304,units=(265000,303123))
CROSS=quest(401,area=2,units=(303101,),hp=333)
NORMAL=quest(501,"normal",1,(1,2,3))
BOSS=quest(601,"boss",3,(4000,))
ALL=Q+M+[X,H,L,U,CROSS,NORMAL,BOSS]
TEAMS=[(1,2,3,4,5),(1,2,3,4,6),(1,2,3,4,7),(1,2,3,4,8),
       (1,2,3,5,6),(1,2,3,5,7),(1,2,3,5,8),(1,2,3,6,7),
       (1,2,3,6,8),(1,2,3,7,8)]


def setup(rule=None,enabled=True):
    sim=Backend(rule)
    j=J.Judge(sim,Account(),{"judge":{"fast_mode":enabled,"experimental_speed":True}},Mock())
    j.gd=N(version="fixture",quests={q.id:q for q in ALL},
           quests_for=lambda kind,area,difficulty:[q for q in ALL if q.kind==kind and q.area==area])
    j.begin_lap()
    return j,sim


def route_state(q=Q[0]):
    s=state(q);s.fight=None
    s.col=0;s.cur_ly=None
    tags={1:"extreme",2:"shop",3:"extreme",4:"boss"}
    s.area_map=N(complete=True,area=s.area,last=4,kind=lambda col,ly:tags[col])
    s.route=N(ok=True,unsure=False,path=[(i,0) for i in tags],kinds=list(tags.values()))
    return s


def prepare(j,s,q,teams):
    sit=j.situation(s)
    ev=j._ev(sit,[q.id])
    ev.run(ev.need(teams,[q.id],SEEDS),None)
    gate=j._fast_gate(ev,[q.id],Budget())
    gate.harvest()
    return gate.matrix


def ready_partial(j,s):
    for i,q in enumerate(Q):
        prepare(j,s,q,TEAMS[2*i:2*i+2])
    for q in M+[X,H,L,U]:
        prepare(j,s,q,TEAMS[:2])
    j.sync_route(s,"extreme")
    return j._cover_matrix(j.situation(s),Q[0].id,j._final_stamp())


class CoverageTest(TestCase):
    def test_classification_identity_and_unknown_not_mixed(self):
        self.assertEqual({family(q) for q in Q},{("general",1)})
        self.assertEqual({family(q) for q in M},{("general",5)})
        self.assertEqual(family(X),("special",(310707,)))
        self.assertEqual(family(H),("special",(322702,)))
        self.assertEqual(family(L),("special",(313709,)))
        self.assertEqual(family(U),("other",(265000,303123)))
        self.assertIsNone(family(NORMAL));self.assertIsNone(family(BOSS))
        self.assertEqual(family(CROSS),family(Q[0]))

    def test_special_to_half_to_common_replaces_weaker_without_losing_unique_proof(self):
        j,sim=setup()
        s=state(Q[0])
        for i,q in enumerate(Q):
            m=prepare(j,s,q,TEAMS[2*i:2*i+2])
        self.assertEqual(m.snapshot()["single"],10)
        self.assertEqual(m.snapshot()["pairs"],5)
        common=TEAMS[2]
        old=TEAMS[0]
        prepare(j,s,Q[0],[common])
        self.assertEqual(len(m.coverage(common)),2)
        self.assertEqual(m.snapshot()["half"],1)
        self.assertIn(common,[p.team for p in m.selected(Q[0].id)])
        self.assertIn(old,[p.team for p in m.all_proofs(Q[0].id)])
        for q in Q[2:]:
            prepare(j,s,q,[common])
        self.assertEqual(len(m.coverage(common)),5)
        self.assertEqual(m.snapshot()["common"],1)
        for q in Q:
            self.assertIn(common,[p.team for p in m.selected(q.id)])
            self.assertEqual(len(set(p.team for p in m.selected(q.id))),2)
        # 正反序不能组成两支队；本组现有证明多于2时仍只发布两个快速解。
        before=m.snapshot()
        prepare(j,s,Q[0],[tuple(reversed(common))])
        self.assertEqual(m.snapshot(),before)

    def test_matrix_storage_rejects_wrong_context_partial_and_noncanonical_proofs(self):
        from longniang_pcr.judge.fast_mode import Proof
        j,_=setup();s=state(Q[0])
        m=j._cover_matrix(j.situation(s),Q[0].id,j._final_stamp());q=Q[0].id
        wins=tuple(Outcome(True,result=RESULT_WIN,frames=8*FPS,seed=seed) for seed in SEEDS)
        late=Outcome(True,result=RESULT_WIN,frames=25*FPS,seed=SEEDS[-1])
        good=Proof(TEAMS[0],m.contexts[q],wins,8.)
        for p in (Proof(TEAMS[0],m.contexts[Q[1].id],wins,8.),
                  Proof(TEAMS[0],m.contexts[q],wins[:-1],8.),
                  Proof(tuple(reversed(TEAMS[0])),m.contexts[q],wins,8.),
                  Proof(TEAMS[0],m.contexts[q],wins[:-1]+(late,),25.)):
            m.remember(q,[p],{})
            self.assertFalse(m.selected(q))
        m.remember(q,[good],{})
        self.assertEqual([p.team for p in m.selected(q)],[TEAMS[0]])

    def test_failed_pair_is_local_and_not_revalidated_until_input_changes(self):
        t=TEAMS[0]
        def rule(b,a):
            if b.quest==Q[1].id and not b.relics and b.team==t and b.seed==SEEDS[-1]:
                return RESULT_WIN,22.0
            return RESULT_WIN,8.
        j,sim=setup(rule);s=state(Q[0])
        m=prepare(j,s,Q[0],[t])
        prepare(j,s,Q[1],[t])
        self.assertTrue(m.failed(Q[1].id,t))
        self.assertEqual(m.coverage(t),frozenset({Q[0].id}))
        ev=j._ev(j.situation(s),[Q[1].id])
        gate=j._fast_gate(ev,[Q[1].id],Budget())
        n=len(sim.calls);self.assertFalse(gate.verify(t));self.assertEqual(len(sim.calls),n)
        # 评估器丢失也不再将已知反例当未测。仅非特快资格失效，正常败/胜原结果可用于谨慎回退。
        j.evs.clear()
        gate=j._fast_gate(j._ev(j.situation(s),[Q[1].id]),[Q[1].id],Budget())
        self.assertFalse(gate.verify(t));self.assertEqual(len(sim.calls),n)
        s.relics=[55];s.hud.relics=1
        gate=j._fast_gate(j._ev(j.situation(s),[Q[1].id]),[Q[1].id],Budget())
        self.assertTrue(gate.verify(t));self.assertEqual(len(sim.calls)-n,5)
        self.assertNotEqual(gate.matrix,m)

    def test_actual_judge_keeps_qualified_current_lineup_otherwise_coverage_wins(self):
        current=TEAMS[0];common=TEAMS[2]
        j,sim=setup(lambda b,a:(RESULT_WIN,18. if b.team==current else 7.))
        s=state(Q[0])
        m=prepare(j,s,Q[0],[current,TEAMS[1],common])
        for q in Q[1:]:
            prepare(j,s,q,[common])
        n=len(sim.calls)
        ans=j.team(s,current=current)
        self.assertEqual(norm(ans.teams[0]),current);self.assertIn("沿用当前编队",ans.reason)
        self.assertEqual(len(sim.calls),n)
        ans=j.team(s,current=TEAMS[-1])
        self.assertEqual(norm(ans.teams[0]),common);self.assertEqual(len(sim.calls),n)
        s.fight.teams=[list(current)]
        self.assertTrue(j.prepare_retry(s))
        retry=next(k for k in j._queue if k[0]=="full_one")
        self.assertTrue(j._step(retry));self.assertEqual(len(sim.calls),n)
        s.fight.lost=[list(current)];s.fight.attempt=1
        self.assertNotEqual(norm(j.team(s,current=current).teams[0]),current)
        # 实际编队入口极难才传递画面已认齐的在场五人，普通和关闭不受影响。
        ts=TeamScreen(tab="all",boss_tab=0,members=[(1,2,3,4)]*5,member_units=list(current))
        s.fight.lost=[];s.fight.teams=[]
        ctx=N(state=s,judge=j,opts=RunOptions(fast_mode=True),cfg={"maze":{}},
              services={},r=N(hands=None,hand_asks=[]),log=Mock(),eyes=N(names=N(name=str)))
        self.assertTrue(maze_team.decide(ctx,screen=ts))
        self.assertEqual(norm(s.fight.teams[0]),current)
        with patch.object(maze_team,"_start_battle"):
            maze_team._finish(ctx,N(),ts,maze_team.Edit(0),True)
        self.assertTrue(any(args and args[0]=="fast_extreme_team_kept" and kw["member_taps"]==0
                            for args,kw in ctx.log.event.call_args_list))

    def test_groups_without_common_solution_still_return_each_local_pair(self):
        good={q.id:set(TEAMS[2*i:2*i+2]) for i,q in enumerate(Q)}
        j,sim=setup(lambda b,a:(RESULT_WIN,9. if b.team in good.get(b.quest,set()) else 35.))
        s=state(Q[0])
        for q in Q:
            s.fight=Fight(kind="extreme",quest=q.id)
            prepare(j,s,q,sorted(good[q.id]))
            ans=j.team(s)
            self.assertIn(norm(ans.teams[0]),good[q.id])
        m=j._cover_matrix(j.situation(s),Q[0].id,j._final_stamp())
        self.assertEqual(m.snapshot()["pairs"],5)
        self.assertEqual(m.snapshot()["common"],0)

    def test_schedule_classifies_all_actual_groups_and_limits_unready_special(self):
        j,sim=setup(lambda b,a:(RESULT_WIN,45. if b.quest in (X.id,H.id,L.id) else 7.))
        s=route_state();j.sync_route(s,"extreme")
        jobs=[k for k in j._queue if k[0]=="ext_cover"]
        self.assertEqual(set(k[2][0] for k in jobs),{q.id for q in Q+M+[X,H,L,U]})
        self.assertTrue(all(len(k[2])==1 for k in jobs))
        self.assertTrue(all(k[2][0] in {q.id for q in [X,H,L]} for k in jobs[-3:]))
        # 逐个真实后台步骤，不用穷举/耗时；特殊无达标不会阻塞一般组。
        for job in jobs:
            j._step(job)
        m=j._cover_matrix(j.situation(s),Q[0].id,j._final_stamp())
        self.assertEqual(m.snapshot()["pairs"],5)
        special=j._cover_matrix(j.situation(s),X.id,j._final_stamp())
        self.assertEqual(special.slices[X.id],1);self.assertFalse(special.can_search(X.id))
        n=len(sim.calls)
        j.sync_route(s,"extreme")
        self.assertFalse(any(k[0]=="ext_cover" and k[2]==(X.id,) for k in j._queue))
        self.assertEqual(len(sim.calls),n)
        # 输入实质变化后特殊组允许一个新的受限后台短片。
        s.hud.coins+=100
        j.sync_route(s,"extreme")
        self.assertTrue(any(k[0]=="ext_cover" and k[2]==(X.id,) for k in j._queue))

    def test_idle_only_when_route_remaining_no_other_work_and_headroom(self):
        allowed={q.id:set(TEAMS[2*i:2*i+2]) for i,q in enumerate(Q)}
        j,sim=setup(lambda b,a:(RESULT_WIN,8. if b.quest not in allowed or b.team in allowed[b.quest] else 35.))
        s=route_state()
        m=ready_partial(j,s)
        self.assertFalse(j._queue)
        j._cover_headroom=Mock();j._cover_headroom.available.return_value=False
        j._cover_opt_next=0
        self.assertIsNone(j._cover_idle_candidate_locked())
        j._cover_headroom.available.return_value=True;j._cover_opt_next=0
        j._queue.append(("one",j.situation(s),(NORMAL.id,),False,()))
        self.assertIsNone(j._cover_idle_candidate_locked());j._queue.clear()
        before=len(sim.calls)
        for i in range(OPT_PROBES):
            j._cover_opt_next=0
            spec=j._cover_idle_candidate_locked()
            self.assertIsNotNone(spec)
            j._queue.append(spec);self.assertTrue(j._step(spec));j._queue.remove(spec)
        # 特解互不兼容；每次早败只发1场，记录反例，不重复；跨输入也不复位本层可选预算。
        self.assertEqual(j._cover_opt_used[s.area][0],OPT_PROBES)
        calls=[(b.quest,b.team,b.seed) for b,_ in sim.calls[before:]]
        self.assertEqual(len(calls),OPT_PROBES);self.assertEqual(len(set(calls)),len(calls))
        j._cover_opt_next=0;self.assertIsNone(j._cover_idle_candidate_locked())
        s.hud.coins+=1;j.sync_route(s,"extreme")
        self.assertEqual(j._cover_opt_used[s.area][0],OPT_PROBES)
        s.col=3;s.cur_ly=0;s.fight=Fight(kind="boss",quest=BOSS.id,teams=[list(TEAMS[0])])
        j.sync_route(s,"boss")
        self.assertFalse(any(x[0] in ("ext_cover","ext_opt") for x in j._queue))
        self.assertIsNone(j._cover_idle_candidate_locked())
        j.seal_lap();self.assertIsNone(j._cover_idle_candidate_locked())

    def test_real_idle_steps_promote_two_common_teams_then_stop(self):
        j,sim=setup();s=route_state();m=ready_partial(j,s)
        self.assertEqual(m.snapshot()["common"],0)
        j._cover_headroom=Mock();j._cover_headroom.available.return_value=True
        before=len(sim.calls)
        for _ in range(OPT_PROBES):
            j._cover_opt_next=0
            spec=j._cover_idle_candidate_locked()
            if spec is None:
                break
            j._queue.append(spec);self.assertTrue(j._step(spec));j._queue.remove(spec)
        self.assertGreaterEqual(m.snapshot()["common"],2)
        self.assertEqual(m.snapshot()["pairs"],5)
        self.assertLessEqual(len(sim.calls)-before,OPT_PROBES*5)
        self.assertTrue(all(b.quest in {q.id for q in Q} for b,_ in sim.calls[before:]))
        self.assertEqual(len(set((b.quest,b.team,b.seed) for b,_ in sim.calls[before:])),len(sim.calls)-before)
        j._cover_opt_next=0
        self.assertIsNone(j._cover_idle_candidate_locked())

    def test_production_map_fallback_and_blind_keep_unknown_extreme_jobs(self):
        from longniang_pcr.maze import map as maze_map
        j,sim=setup();s=route_state()
        ctx=N(state=s,judge=j,opts=RunOptions(fast_mode=True,experimental_speed=True),
              cfg={"maze":{}},services={},log=Mock())
        def known(tags):
            s.area_map=N(complete=True,area=s.area,last=max(tags),kind=lambda col,ly:tags[col])
            s.route=N(ok=True,unsure=False,path=[(i,0) for i in tags],kinds=list(tags.values()))
        def jobs():
            return {k for k in j._queue if k[0]=="ext_cover"}
        s.col=1;s.cur_ly=0
        tags={1:"shop",2:"shop",3:"extreme",4:"shop"};known(tags)
        maze_team.pre_route(ctx,"shop")
        before=jobs();self.assertEqual(len(before),len(Q+M+[X,H,L,U]))
        cancelled=dict(j.resource_cancels)
        maze_map._map_fallback(ctx,"fixture: server and visible maps disagree")
        self.assertFalse(j._route_scope[1]);self.assertTrue(j.situation(s).fast_trusted)
        self.assertEqual(jobs(),before)
        self.assertFalse(j._cover_plan[4])
        maze_team.pre_route(ctx,"shop")   # 只认出眼前商店，不能证明之后无极难。
        self.assertEqual(jobs(),before)
        s.fight=Fight(kind="extreme",quest=Q[1].id)
        maze_team.pre_route(ctx,enemy_quest=Q[1].id)
        self.assertEqual(jobs(),before)
        self.assertEqual(j._queue[0][2],(Q[1].id,))
        maze_map._go_blind(ctx,"fixture: resurvey incomplete")
        self.assertEqual(jobs(),before)
        extreme_cancels=lambda d:sum(n for k,n in d.items() if "/ext_cover/" in k)
        self.assertEqual(extreme_cancels(j.resource_cancels),extreme_cancels(cancelled))
        self.assertFalse(j._cover_plan[4])
        self.assertIsNone(j._cover_idle_candidate_locked())
        # 真实路线恢复且当前敌人已知，才可剪到只剩当前的一题，再在战胜后全部剪掉。
        s.blind=False;s.col=3;s.cur_ly=0;known(tags)
        maze_team.pre_route(ctx,"shop",enemy_quest=Q[1].id)
        self.assertTrue(j._route_scope[1])
        self.assertEqual({k[2] for k in jobs()},{(Q[1].id,)})
        s.fight.result=True;s.fight.teams=[list(TEAMS[0])]
        maze_team.pre_route(ctx,"shop")
        self.assertFalse(jobs());self.assertIsNone(j._cover_plan)

    def test_production_next_tile_contradiction_cannot_reuse_nominal_route_certainty(self):
        j,sim=setup();s=route_state();s.col=0
        ctx=N(state=s,judge=j,opts=RunOptions(fast_mode=True,experimental_speed=True),
              cfg={"maze":{}},services={},log=Mock())
        tags={1:"shop",2:"shop",3:"shop",4:"boss"}
        s.area_map=N(complete=True,area=s.area,last=4,kind=lambda col,ly:tags[col])
        s.route=N(ok=True,unsure=False,path=[(i,0) for i in tags],kinds=list(tags.values()))
        # 眼前实际事件格与旧路线第1格商店矛盾；sync_route 发现不确定，后续 pre_extremes 必须沿用。
        maze_team.pre_route(ctx,"event")
        self.assertFalse(j._route_scope[1])
        current={k for k in j._queue if k[0]=="ext_cover"}
        self.assertEqual(len(current),len(Q+M+[X,H,L,U]))
        self.assertFalse(j._cover_plan[4])
        old=dict(j.resource_cancels)
        maze_team.pre_route(ctx,"event")
        self.assertEqual({k for k in j._queue if k[0]=="ext_cover"},current)
        self.assertEqual(sum(n for k,n in j.resource_cancels.items() if "/ext_cover/" in k),
                         sum(n for k,n in old.items() if "/ext_cover/" in k))
        s.roster_hands=-1
        maze_team.pre_route(ctx,"event")
        self.assertFalse(any(k[0] in ("ext_cover","ext_opt") for k in j._queue))
        self.assertTrue(any(k[0]=="one" and not k[1].fast_trusted and Q[0].id in k[2] for k in j._queue))
        self.assertIsNone(j._cover_plan)

    def test_route_last_identified_extreme_only_current_then_cancels_after_win(self):
        j,sim=setup();s=route_state()
        tags={1:"extreme",2:"shop",3:"extreme",4:"shop"}
        s.area_map=N(complete=True,area=s.area,last=4,kind=lambda col,ly:tags[col])
        s.route=N(ok=True,unsure=False,path=[(i,0) for i in tags],kinds=list(tags.values()))
        s.col=3;s.cur_ly=0;s.fight=Fight(kind="extreme",quest=Q[0].id)
        j.sync_route(s,"shop")  # 当前已进入最后一处极难，确认实际敌人；余下只有商店。
        self.assertEqual([k[2] for k in j._queue if k[0]=="ext_cover"],[(Q[0].id,)])
        self.assertFalse(j._cover_plan[4]);self.assertIsNone(j._cover_idle_candidate_locked())
        s.fight.result=True;s.fight.teams=[list(TEAMS[0])]
        j.sync_route(s,"shop")
        self.assertFalse(any(k[0] in ("ext_cover","ext_opt") for k in j._queue))
        self.assertIsNone(j._cover_plan)
        # 地图恢复不再能确认剩余路线时允许重新安排正常安全预计算、但不开额外优化。
        s.route=None;s.rejoin=True
        j.sync_route(s)
        self.assertTrue(any(k[0]=="ext_cover" or k[0]=="one" for k in j._queue))
        self.assertIsNone(j._cover_idle_candidate_locked())

    def test_optional_early_pressure_does_not_send_later_seeds(self):
        j,sim=setup()
        s=route_state();m=ready_partial(j,s)
        j._cover_headroom=Mock();j._cover_headroom.available.return_value=True
        spec=j._cover_idle_candidate_locked();self.assertIsNotNone(spec)
        real=sim.run
        def pressure(bs,a,**kw):
            result=real(bs,a,**kw)
            j._cover_headroom.available.return_value=False
            return result
        sim.run=pressure;before=len(sim.calls);j._queue.append(spec)
        self.assertTrue(j._step(spec))
        self.assertEqual(len(sim.calls)-before,1)
        self.assertFalse(m.known(spec[2][0],spec[4][0]))

    def test_optional_preempted_at_real_dispatch_by_new_important_job(self):
        j,sim=setup();s=route_state();ready_partial(j,s)
        j._cover_headroom=Mock();j._cover_headroom.available.return_value=True
        resources=ResourceLedger();resources.begin()
        sim.work_context=lambda task,area,col,**kw:resources.scope(task,area,col,kw.get("cancel"))
        ready,go,high=threading.Event(),threading.Event(),threading.Event()
        sent=[]
        def run(bs,acc,**_):
            work=resources.work()
            def dispatch():
                if work[1].startswith("ext_opt"):
                    ready.set()
                    if not go.wait(4):raise AssertionError("barrier")
                if not resources.dispatch(work,len(bs)):
                    raise simulator._BatchAbandoned("task_cancelled")
            def transport(req,timeout):
                sent.append((work[1],len(bs)))
                if work[1].startswith("one"):
                    high.set()
                return [Outcome(True,result=RESULT_WIN,frames=8*FPS,seed=b.seed) for b in bs]
            try:
                with patch.object(simulator,"_send",side_effect=transport):
                    return simulator._send_watched(object(),lambda _:None,dispatch=dispatch,
                        budget_watch=lambda _:None,returned=lambda ok:resources.returned(work,len(bs),ok))
            except simulator._BatchAbandoned:
                return [None]*len(bs)
        sim.run=run
        th=threading.Thread(target=j._background,daemon=True);th.start()
        try:
            self.assertTrue(ready.wait(5))
            j._submit([("one",j.situation(s),(NORMAL.id,),False,())],front=True)
            go.set();self.assertTrue(high.wait(5))
            j.seal_lap("done")
            self.assertFalse(any(task.startswith("ext_opt") for task,_ in sent))
            self.assertTrue(any(task.startswith("one") for task,_ in sent))
        finally:
            go.set();j.close();th.join(5)

    def test_headroom_requires_real_sample_memory_and_no_other_inflight(self):
        guard=Headroom();sim=N(status=N(pid=None),_reply_slot=threading.Lock(),_background_reply_slot=threading.Lock())
        fake=Mock();fake.virtual_memory.return_value=N(available=8*1024**3,total=32*1024**3)
        from collections import namedtuple
        CPU=namedtuple("CPU","user system idle")
        fake.cpu_times.side_effect=[[CPU(1,0,1),CPU(1,0,1)],[CPU(2,0,5),CPU(2,0,5)],
                                    [CPU(6,0,6),CPU(6,0,6)]]
        with patch.dict("sys.modules",{"psutil":fake}),patch("longniang_pcr.judge.coverage.time.monotonic",side_effect=[10.,12.,12.1,14.]):
            self.assertFalse(guard.available(sim))
            self.assertTrue(guard.available(sim))
            sim._reply_slot.acquire()
            self.assertFalse(guard.available(sim))
            self.assertTrue(guard.available(sim,check_inflight=False))
            sim._reply_slot.release()
            self.assertFalse(guard.available(sim))
            fake.virtual_memory.return_value=N(available=100,total=32*1024**3)
            self.assertFalse(guard.available(sim))

    def test_disabled_and_unknown_enemy_preserve_original_fallback(self):
        j,sim=setup(enabled=False);s=route_state()
        j.sync_route(s,"extreme");j.pre_extremes(s,True)
        self.assertFalse(any(k[0] in ("ext_cover","ext_opt") for k in j._queue))
        self.assertIsNone(j.cover_book)
        s.fight=Fight(kind="extreme",quest=Q[0].id)
        self.assertTrue(j.team(s).predicted["赢"])
        j,sim=setup();s=state(Q[0]);s.fight.quest=None
        ans=j.team(s)
        self.assertTrue(ans.generic)
        self.assertEqual(ans.method,"快速模式（代表关达标队）")

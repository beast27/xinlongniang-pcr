"""资源优化的反例：不调用游戏、真实模拟端口或用户数据。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from longniang_pcr.judge.judge import Judge
from longniang_pcr.judge.search import SEEDS
from longniang_pcr.judge.workload import route_kinds
from longniang_pcr.maze import battle, finish, team
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.maze.route import AreaMap, Route
from longniang_pcr.maze.state import Fight, Hud, RunState
from longniang_pcr.ops import perf
from longniang_pcr.sim import simulator
from longniang_pcr.sim.resource import ResourceLedger
from longniang_pcr.sim.request import Outcome, RESULT_WIN
from longniang_pcr.ui.runlog import RunLog
from longniang_pcr.ops import imgio

import test_final_boss as finals
from test_final_boss import TEAMS, QUEST, outcome


def route(s, kinds):
    m = AreaMap(area=s.area, complete=True)
    for c, kind in enumerate(kinds, 1):
        m.set_tile(c, 416, kind, True)
    s.area_map, s.route = m, Route([(c, 416) for c in range(1, len(kinds) + 1)], kinds=list(kinds))
    s.cur_ly = 416 if s.col else None


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.qs = {(kind, area): NS(id=100*area + i, kind=kind, enemies=[NS(hp=100)])
                   for area in range(1, 6) for i, kind in enumerate(("normal", "extreme", "boss"), 1)}
        sim = NS(ready=True, run=Mock(return_value=[]))
        # Scheduler harness assumes these six units have usable builds.
        from longniang_pcr.account.store import UnitBuild
        self.j = Judge(sim, NS(units={u: UnitBuild(u, 100, 5, 20, [0]*6, [100]*4) for u in range(1,7)}), {"judge": {"experimental_speed": True}}, Mock())
        self.j.gd = NS(quests={q.id: q for q in self.qs.values()}, npc={}, units={},
                       quests_for=lambda k, a, d: [self.qs[k, a]])
        self.s = RunState(area=4, roster=list(range(1,7)), hud=Hud(coins=5000))
        self.s.opening_bosses = {3: (303, "third"), 5: (503, "final")}
        self.ctx = NS(state=self.s, opts=RunOptions(experimental_speed=True), judge=self.j, log=Mock(),
                      services={}, cfg={"maze":{"defeat_retries":2}}, r=Mock(hands=None, hand_asks=[]))

    def kinds(self):
        return {(spec[0], self.j._target_kind(spec), spec[2]) for spec in self.j._queue}

    def test_f4_last_extreme_then_unexpected_event_extreme(self):
        route(self.s, ["normal", "extreme", "extreme", "event", "shop"])
        self.j.precompute(self.s)
        team.pre_route(self.ctx)
        self.assertIn(("one", "extreme", (402,)), self.kinds())
        self.s.col, self.s.cur_ly = 3, 416
        self.s.fight = Fight(kind="extreme", quest=402, teams=[[1,2,3,4,5]], result=True)
        team.pre_route(self.ctx)
        self.assertFalse(any(k == "extreme" for _, k, _ in self.kinds()))
        self.assertIn(("boss", "boss", (503,)), self.kinds())
        # 事件战没有增加已走过的极难格，仍必须重新开放正确的判断。
        self.s.col = 4
        self.s.fight = Fight(kind="extreme", quest=402, score_tile=False)
        team.pre_route(self.ctx, enemy_quest=402)
        self.assertIn(("pre_extreme", "extreme", (402,)), self.kinds())
        self.s.fight.teams = [[1,2,3,4,5]]
        team.pre_route(self.ctx)
        self.assertFalse(any(k == "extreme" for _, k, _ in self.kinds()))
        self.assertTrue(self.j.prepare_retry(self.s))
        self.assertTrue(any(t.startswith("full") for t, _, _ in self.kinds()))

    def test_no_ex_is_route_evidence_not_fixed_area_and_uncertain_restores(self):
        self.s.area = 1
        route(self.s, ["extreme", "normal", "shop"])
        self.j.precompute(self.s)
        self.j.sync_route(self.s)
        self.assertIn(("one", "extreme", (102,)), self.kinds())
        self.s.col, self.s.cur_ly = 1, 416
        self.j.sync_route(self.s)
        self.assertFalse(any(k == "extreme" for _, k, _ in self.kinds()))
        self.s.route = None
        self.j.sync_route(self.s)
        self.assertIn(("one", "extreme", (102,)), self.kinds())
        route(self.s, ["extreme", "normal", None])
        self.assertEqual(route_kinds(self.s), (False, frozenset(("normal", "extreme"))))
        self.s.enter_area(2)
        self.j.sync_route(self.s)
        self.assertFalse(any(q[0] in (101, 102) for _, _, q in self.kinds()))
        self.assertIn(("one", "extreme", (202,)), self.kinds())

    def test_third_win_does_not_reopen_third_and_keeps_next_boss(self):
        self.s.area = 3
        self.s.fight = Fight(kind="boss", quest=303, enemy="third", teams=[[1,2,3,4,5]], reserve=[[1,2,3,4,5]])
        self.j.precompute(self.s)
        self.j.sync_route(self.s)
        self.assertFalse(self.j.prepare_retry(self.s))
        self.assertFalse(self.j._queue)
        self.s.fight.result = True
        self.s.defeated_bosses[3] = "third"
        self.s.wins["boss"] = 1
        self.j.sync_route(self.s)
        self.j.precompute(self.s)
        self.assertFalse(self.j._queue)
        self.s.enter_area(4)
        self.j.sync_route(self.s)
        self.assertIn(("boss", "boss", (503,)), self.kinds())

    def test_cancel_active_generic_and_no_reopen_after_result(self):
        self.s.area = 5
        route(self.s, ["normal","boss"])
        self.j.precompute(self.s)
        self.j.sync_route(self.s)
        entered, stopped, release = threading.Event(), threading.Event(), threading.Event()
        def step(spec):
            entered.set()
            stopped.set() if self.j._active_cancelled.wait(2) else None
            release.wait(2)
            return False
        with patch.object(self.j, "_step", side_effect=step):
            self.j._thread = threading.Thread(target=self.j._background, daemon=True)
            self.j._thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.s.col, self.s.cur_ly = 1, 416
                self.s.fight = Fight(kind="boss", quest=503, teams=[[1,2,3,4,5]])
                self.j.sync_route(self.s)
                self.assertTrue(stopped.wait(1))
                tick = time.monotonic()
                self.j.seal_lap("final_win")
                self.assertLess(time.monotonic() - tick, .5)  # 不等在途任务
                self.j.precompute(self.s)
                self.assertFalse(self.j.prepare_retry(self.s))
                self.assertFalse(self.j._queue)
            finally:
                release.set()
                self.j.close()


class VerifyFinalInsurance(unittest.TestCase):
    def test_backup_already_verified_no_further_search_and_loss_can_use_it(self):
        h = finals.FinalJudgeTest()
        h.setUp()
        h.lock()
        h.state.fight.teams = [list(TEAMS[0])]
        h.judge.sync_route(h.state)
        self.assertTrue(h.judge.prepare_retry(h.state))
        spec = h.judge._queue[0]
        ev = h.judge._final_ev(spec[1], QUEST, h.state.game_id)
        for t in TEAMS[:2]:
            for seed in SEEDS:
                ev.memo[t, QUEST, seed] = outcome(t,seed)
        with patch("longniang_pcr.judge.boss.full_boss") as search:
            self.assertTrue(h.judge._full_step(spec))
            search.assert_not_called()
        self.assertEqual(h.judge._full[spec].result.teams, [TEAMS[1]])
        h.state.fight.attempt = 1
        h.state.fight.lost = [list(TEAMS[0])]
        ans = h.judge.team(h.state)
        self.assertEqual(ans.teams, [list(TEAMS[1])])
        h.judge.seal_lap()
        self.assertFalse(h.judge.prepare_retry(h.state))
        h.judge.begin_lap()
        self.assertFalse(h.judge._lap_sealed.is_set())
        self.assertIsNone(h.judge._final_lock)

    def test_real_victory_dispatches_seal_not_new_jobs(self):
        state=RunState(area=5, fight=Fight(kind="boss", quest=QUEST, enemy="boss", teams=[list(TEAMS[0])]))
        j=Mock()
        ctx=NS(state=state, judge=j, opts=RunOptions(), log=Mock(), services={})
        with patch.object(battle,"_record"):
            battle._finish(ctx,state.fight,True,10.,10)
        j.seal_lap.assert_called_once_with("final_win")
        j.precompute.assert_not_called()

    def test_result_confirmation_idempotently_seals_before_read_score(self):
        state = RunState()
        j = Mock()
        ctx = NS(state=state, judge=j, log=Mock())
        with patch.object(finish.checkpoint, "restore_settlement"), patch.object(finish.checkpoint, "save_settlement"):
            finish.confirm_settlement(ctx)
            finish.confirm_settlement(ctx)
        self.assertTrue(state.cleared)
        j.seal_lap.assert_called_with("settlement")


class ResourceDispatchTest(unittest.TestCase):
    def test_late_response_is_old_lap_and_no_new_dispatch(self):
        l = ResourceLedger()
        l.begin()
        l.scope("pre_extreme",4,3)
        old = l.work()
        self.assertTrue(l.dispatch(old,96))
        l.seal()
        self.assertFalse(l.dispatch(old,4))
        l.begin()
        l.scope("normal",1,0)
        new=l.work()
        l.returned(old,96,True)
        self.assertTrue(l.dispatch(new,8))
        ct=l.summary()["tasks"]
        self.assertEqual(ct[0]["sent"],8)
        self.assertNotIn("returned",ct[0])
        self.assertEqual(old[0]["counts"][("pre_extreme",4,3)]["returned_after_seal"],96)

    def test_real_sender_hook_not_called_until_slot_and_no_send_when_sealed(self):
        l=ResourceLedger()
        l.begin()
        work=l.work()
        slot=threading.Lock()
        slot.acquire()
        l.seal()
        slot.release()
        def dispatch():
            if not l.dispatch(work,10):
                raise simulator._BatchAbandoned("lap_sealed")
        with patch.object(simulator,"_send") as send:
            with self.assertRaises(simulator._BatchAbandoned):
                simulator._send_watched(object(), lambda _: None, budget_watch=lambda _: None,
                                        slot=slot, dispatch=dispatch)
            send.assert_not_called()
        self.assertTrue(slot.acquire(timeout=.2))
        slot.release()

    def test_route_cancel_at_real_background_dispatch_boundary(self):
        from longniang_pcr.judge.judge import Judge
        from types import SimpleNamespace as N
        for mode in ("open","route","already_committed"):
            with self.subTest(mode=mode):
                sim=simulator.Simulator.__new__(simulator.Simulator)
                sim.resources=ResourceLedger();sim._lock=threading.Lock();sim.sent=0;sim._memo={}
                sim.status=N(port=12345);sim.cancel_check=None
                sim._background_reply_slot=threading.Lock();sim._reply_slot=threading.Lock();sim._timing=Mock()
                # Judge uses sim.ready property; set the actual status used by the getter.
                sim.status=N(port=12345,state=simulator.READY,owner=False);sim.server=N()
                j=Judge(sim,None,{"judge":{}},None)
                q=N(id=420,kind="extreme")
                j.gd=N(quests={420:q},quests_for=lambda kind,area,diff:[q] if kind=="extreme" else [])
                j.begin_lap()
                spec=("pre_extreme",None,(420,),False,())
                j._queue.append(spec)
                j._route_scope=(4,True,frozenset(("normal","extreme")))
                tags={1:"normal",2:"extreme",3:"shop"}
                state=N(area=4,col=2,cur_ly=0,blind=False,rejoin=False,roster=[],wins={},defeated_bosses={},
                        fight=N(kind="extreme",result=True,teams=[]),
                        area_map=N(area=4,last=3,complete=True,kind=lambda x,y:tags.get(x)),
                        route=N(path=[(1,0),(2,0),(3,0)],kinds=list(tags.values()),ok=True,unsure=False))
                hold,go,done=threading.Event(),threading.Event(),threading.Event()
                accepted=[]
                dispatch=sim.resources.dispatch
                def gate(work,size):
                    if mode!="already_committed":
                        hold.set()
                        if not go.wait(3): raise RuntimeError("barrier timeout")
                    ok=dispatch(work,size);accepted.append(ok);return ok
                def reply(*_):
                    if mode=="already_committed":
                        hold.set()
                        if not go.wait(3): raise RuntimeError("transport barrier timeout")
                    return [{}]*96
                def check(_):
                    if j._active_cancelled.is_set(): raise simulator._BatchAbandoned("abandoned")
                def step(_spec):
                    try:
                        sim._post([{}]*96,2,watch=lambda _:None,budget_watch=check,background=True)
                    except simulator._BatchAbandoned:
                        pass
                    finally: done.set();j._closed.set()
                    return True
                j._step=step
                with patch.object(sim.resources,"dispatch",side_effect=gate),patch.object(simulator,"_send",side_effect=reply) as send:
                    worker=threading.Thread(target=j._background,daemon=True);worker.start()
                    try:
                        self.assertTrue(hold.wait(3))
                        old_token=j._active_cancelled
                        if mode!="open":
                            j.sync_route(state)
                            self.assertTrue(old_token.is_set())
                        if mode=="route":
                            # The caller may already abandon and replace the active token while the
                            # original sender is held. The old sender must still see its own cancellation.
                            self.assertTrue(done.wait(3));worker.join(3)
                            self.assertIsNot(j._active_cancelled,old_token)
                        go.set()
                        self.assertTrue(done.wait(3))
                        self.assertTrue(sim._background_reply_slot.acquire(timeout=3));sim._background_reply_slot.release()
                        worker.join(3)
                        self.assertEqual(send.call_count,0 if mode=="route" else 1)
                        self.assertEqual(accepted,[mode!="route"])
                        ct=sim.resources.summary()["tasks"][0]
                        self.assertEqual(ct.get("sent",0),0 if mode=="route" else 96)
                        self.assertEqual(ct.get("returned",0),0 if mode=="route" else 96)
                        # New work token/foreground is not poisoned by old cancellation.
                        sim.work_context("foreground",4,3)
                        self.assertTrue(sim.resources.dispatch(sim.resources.work(),1))
                    finally:
                        go.set();j._closed.set();worker.join(3)

    def test_cache_stats_distinguish_hits_and_peak(self):
        l = ResourceLedger()
        l.begin();l.scope("普通",1,2)
        l.cache(l.work(), 2,3,1,10,20)
        l.memo_clear(200000)
        s=l.summary()
        self.assertEqual((s["memo_peak"],s["memo_clears"]),(200000,1))
        r=s["tasks"][0]
        self.assertEqual((r["memory_hits"],r["sqlite_hits"],r["stuck"],r["cache_asked"]),(2,3,1,10))


class ProcessMeterTest(unittest.TestCase):
    def test_sum_at_same_sample_and_pid_change_not_claimed_complete(self):
        from longniang_pcr.sim.process_meter import LapProcessMeter
        sim=NS(status=NS(pid=12345, owner=False))
        samples={os.getpid():(os.getpid(),1,10.,2**20,3*2**20),12345:(12345,2,20.,4*2**20,5*2**20)}
        m=LapProcessMeter(sim,lambda:"battle",probe=samples.get)
        m.sample()
        samples[os.getpid()]=(os.getpid(),1,12.,5*2**20,6*2**20)
        samples[12345]=(12345,2,27.,1*2**20,2*2**20)
        m.sample()
        s=m.summary()
        self.assertEqual(s["combined_cpu_s"],9.)
        self.assertEqual(s["memory"]["private_peak_mib"],6.)  # 非各进程分别的 5+4
        self.assertTrue(s["shared_pcr"])
        sim.status.pid=54321
        m.sample()
        self.assertIsNone(m.summary()["combined_cpu_s"])

    @unittest.skipUnless(os.name=="nt","Windows process meter")
    def test_actual_self_only_probe(self):
        from longniang_pcr.sim.process_meter import WindowsProbe
        row=WindowsProbe()(os.getpid())
        self.assertIsNotNone(row)
        self.assertGreater(row[3],0)
        self.assertGreaterEqual(row[2],0.)


class AffinityTest(unittest.TestCase):
    def test_noncontiguous_mask_and_bounds_and_legacy(self):
        self.assertEqual(perf.plan("自定义", custom=2, available_mask=0b1010101)[:2],(0b1010000,2))
        self.assertEqual(perf.plan("自定义", custom=100, available_mask=0b1010101)[:2],(0b1010101,4))
        o=RunOptions.from_dict({"perf":"自定义","custom_cpus":2})
        self.assertEqual(RunOptions.from_dict(o.to_dict(remembered_only=True)),o)
        self.assertEqual(RunOptions.from_args(o.to_args()),(o,[]))
        self.assertEqual(RunOptions.from_dict({"perf":"中"}).perf,"中")

    @unittest.skipUnless(os.name=="nt","Windows affinity")
    def test_readback_on_disposable_idle_process_only(self):
        if perf.cpu_count() < 2:
            self.skipTest("only one logical CPU")
        child=subprocess.Popen([sys.executable,"-B","-c","import time;time.sleep(30)"],
                               creationflags=0x08000000)
        try:
            for level,custom in (("自定义",1),("自定义",2),("高",None)):
                ok,note=perf.apply(child.pid,level,custom=custom)
                self.assertTrue(ok,note)
                mask,prio=perf.read(child.pid)
                self.assertEqual(mask.bit_count(),custom or perf.cpu_count())
                self.assertEqual(prio,perf.NORMAL if level=="高" or custom==perf.cpu_count() else perf.BELOW_NORMAL)
        finally:
            child.terminate()
            child.wait(3)


class FrameOwnershipTest(unittest.TestCase):
    def test_readonly_owned_shared_but_roi_and_reused_copied(self):
        with tempfile.TemporaryDirectory() as folder:
            log=RunLog("test",root=Path(folder),echo=False)
            try:
                own=np.full((12,12,3),11,np.uint8);own.setflags(write=False)
                log.keep(own,owned=True)
                self.assertIs(log._ring[-1][2],own)
                base=np.full((12,12,3),22,np.uint8);roi=base[:6,:6];roi.setflags(write=False)
                log.keep(roi,owned=True)
                self.assertIsNot(log._latest_raw[2],roi)
                base[:]=99
                latest=np.full((6,6,3),33,np.uint8)
                log.keep(latest,owned=True)
                latest[:]=44
                log.shot(base,"marked",png=True)
                base[:]=0
                shots=log.dump_recent("halt")
                self.assertEqual({int(imgio.imread(log.dir/"shots"/p)[0,0,0]) for p in shots},{11,33,99})
            finally:
                log.close()


if __name__ == "__main__":
    unittest.main()

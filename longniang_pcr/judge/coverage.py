"""极难分类覆盖：可靠证明属于实际关卡和当前输入，跨层候选只是复验提示。"""
from __future__ import annotations

from collections import Counter, OrderedDict
from threading import RLock
import time

from longniang_pcr.judge.fast_mode import (
    REQUIRED, TARGETS, VERIFY_PER_CHECK, VERIFY_PER_JUDGMENT,
    Proof, context_key, group, qualifies, usable,
)
from longniang_pcr.judge.search import SEEDS, norm

# 每组正常后台最多8个短片，特殊组仅一次短片。一次判断最多复验4支候选。
COVER_SLICES = 8
SPECIAL_SLICES = 1
COVER_BATCH = 12
COVER_TEAMS = 24
SPECIAL_TEAMS = 16
SPECIAL_BATCH = 8
# 一层内跨输入合计的纯空闲额外工作上限，单次只复验一支队/一关（最多5场）。
OPT_PROBES = 12
OPT_SECONDS = 6.0
OPT_SLICE = 0.6
MAX_CONTEXTS = 18


def family(quest):
    """特殊单位按身份隔离；未知阵容单独处理，不把它当一般极难的通解样本。"""
    key = group(quest)
    if key is None or quest.kind != "extreme":
        return None
    units = key[1]
    special = tuple(sorted(set(units) & TARGETS.keys()))
    if special:
        return ("special", special)
    if len(units) in (1, 5):
        return ("general", len(units))
    return ("other", units)


def general(key):
    return key is not None and key[0] == "general"


def special(key):
    return key is not None and key[0] == "special"


class Matrix:
    def __init__(self, sit, stamp, quests, legacy):
        self.sit, self.stamp, self.legacy = sit, stamp, legacy
        self.quests = {q.id: q for q in quests}
        self.contexts = {q.id: context_key(sit,q,stamp) for q in quests}
        self.kind = family(quests[0])
        self.proofs = {q.id: {} for q in quests}
        self.rejected = {q.id: {} for q in quests}
        self.slices = Counter()
        self.hint_slices = Counter()
        self.exhausted = set()
        self._lock = RLock()
        self.version = 0

    def _rows(self):
        with self._lock:
            rows = {}
            for qid, got in self.proofs.items():
                for team, p in got.items():
                    rows.setdefault(team, {})[qid] = p
            return rows

    @staticmethod
    def _rank(team, rows, qid=None):
        row = rows.get(team, {})
        return (-len(row), max((p.worst for p in row.values()), default=9999),
                row[qid].worst if qid in row else 9999,
                sum(o.seconds for p in row.values() for o in p.results) / max(1, 5*len(row)), team)

    def rank(self, team, qid=None):
        with self._lock:
            return self._rank(team,self._rows(),qid)

    def _selected(self,qid,rows,bad=(),current=()):
        return sorted((p for t,p in self.proofs[qid].items() if t not in bad),
                      key=lambda p:(p.team!=current,self._rank(p.team,rows,qid)))[:REQUIRED]

    def selected(self, qid, bad=(), current=()):
        with self._lock:
            return self._selected(qid,self._rows(),bad,current)

    def all_proofs(self, qid):
        with self._lock:
            return tuple(self.proofs[qid].values())

    def coverage(self, team):
        with self._lock:
            return frozenset(q for q, ps in self.proofs.items() if team in ps)

    def failed(self, qid, team):
        with self._lock:
            return team in self.rejected[qid]

    def known(self, qid, team):
        with self._lock:
            return team in self.rejected[qid] or team in self.proofs[qid]

    def rejected_results(self, qid):
        with self._lock:
            return tuple(self.rejected[qid].items())

    def _mirror(self):
        # 旧普通/未知敌人回退仍用 FastBook。只同步当前有效的前两支，绝不覆盖其它组独有证据。
        # 某组只有一支当前证明时保留一个历史提示；它的上下文不变，不能冒充当前。
        for qid,q in self.quests.items():
            best = self.selected(qid)
            if not best:
                continue
            previous = self.legacy.read(q)
            prior = [p for p in previous if p.team not in {x.team for x in best}
                     and p.context != self.contexts[qid]]
            self.legacy.keep_pair(q, best + prior[:max(0,REQUIRED-len(best))])

    def remember(self, qid, positives, negatives):
        """批次导入，不按单次胜利立证。失败只封锁该队×该关×本输入。"""
        with self._lock:
            q=self.quests[qid]
            roster=set(self.sit.roster)
            def valid(t):
                return len(t)==min(5,len(roster)) and len(set(t))==len(t) and t==norm(t) and set(t)<=roster
            # 存储边界再校验：矩阵只接纳真实、完整、对应本关本输入的规范队伍。
            positives=[Proof(p.team,p.context,p.results,max(o.seconds for o in p.results))
                       for p in positives if valid(p.team) and p.context==self.contexts[qid]
                       and len(p.results)==len(SEEDS) and all(qualifies(o,q) for o in p.results)]
            negatives={t:tuple((seed,o) for seed,o in results if seed in SEEDS and o is not None and o.ok)
                       for t,results in negatives.items() if valid(t)}
            negatives={t:results for t,results in negatives.items()
                       if any(not qualifies(o,q) for _,o in results)}
            rows=self._rows() if positives else {}
            before = {q:tuple(p.team for p in self._selected(q,rows)) for q in self.quests} if positives else {}
            added = rejected = 0
            for team,results in negatives.items():
                if team in self.rejected[qid] or team in self.proofs[qid]:
                    continue
                self.rejected[qid][team] = results
                rejected += 1
            for p in positives:
                if p.team in self.rejected[qid] or p.team in self.proofs[qid]:
                    continue
                self.proofs[qid][p.team] = p
                added += 1
            if added or rejected:
                self.version += 1
            if added:
                self._mirror()
            rows=self._rows() if before else {}
            after = {q:tuple(p.team for p in self._selected(q,rows)) for q in self.quests} if before else {}
            replaced = sum(len(set(before[q])-set(after[q])) for q in before)
            return added,rejected,replaced

    def hints(self, qid, current=(), others=()):
        with self._lock:
            rows = self._rows()
            historical = Counter()
            exact_old = set()
            for q,qdef in self.quests.items():
                for p in self.legacy.read(qdef):
                    historical[p.team] += 1
                    if q == qid:
                        exact_old.add(p.team)
            for t in others:
                historical[t] += 1
            teams = set(rows) | set(historical)
            if current:
                teams.add(current)
            return sorted((t for t in teams if t not in self.rejected[qid] and t not in self.proofs[qid]),
                          key=lambda t:(t != current, -len(rows.get(t,{})), t not in exact_old,
                                        -historical[t], self._rank(t,rows)))[:8]

    def can_search(self,qid):
        with self._lock:
            limit = SPECIAL_SLICES if special(self.kind) else COVER_SLICES
            return (len(self.selected(qid))<REQUIRED and qid not in self.exhausted
                    and self.slices[qid]<limit)

    def step_used(self,qid):
        with self._lock:
            self.slices[qid]+=1

    def finish_search(self,qid):
        with self._lock:
            self.exhausted.add(qid)

    def can_recheck(self,qid):
        # 普通组合搜索曾用完，也应允许后来同类新发现的可靠队补验；仍有硬限额，不反复空试。
        with self._lock:
            return (general(self.kind) and len(self.selected(qid))<REQUIRED and self.hint_slices[qid]<8
                    and any(not self.known(qid,t) for t in self._rows()))

    def hint_used(self,qid):
        with self._lock:
            self.hint_slices[qid]+=1

    def optional_pairs(self):
        """只扩展已验证的部分解；不为凑通解而反复从空白新组合开始。"""
        if not general(self.kind) or len(self.quests)<2:
            return []
        with self._lock:
            rows=self._rows()
            if sum(len(row)==len(self.quests) for row in rows.values())>=REQUIRED:
                return []  # 两支通解已足够，空闲也不为更快的第三支继续耗费资源。
            pairs=[]
            best={q:self._selected(q,rows) for q in self.quests}
            for t, row in rows.items():
                for q in self.quests:
                    if q in row or t in self.rejected[q]:
                        continue
                    # 首选最接近通解的队。相同覆盖优先有可能挤掉低覆盖队的目标。
                    selected=best[q]
                    weak=min((len(rows.get(p.team,{})) for p in selected),default=0)
                    if len(row)+1 < weak:
                        continue
                    pairs.append((self._rank(t,rows),len(selected),weak,q,t))
            return [(q,t) for _,_,_,q,t in sorted(pairs)]

    def snapshot(self):
        with self._lock:
            rows=self._rows()
            return {"family":self.kind,"groups":len(self.quests),
                    "covered":sum(bool(p) for p in self.proofs.values()),
                    "pairs":sum(len(p)>=REQUIRED for p in self.proofs.values()),
                    "common":sum(len(row)==len(self.quests) for row in rows.values()),
                    "half":sum(1<len(row)<len(self.quests) for row in rows.values()),
                    "single":sum(len(row)==1 for row in rows.values()),
                    "known_failed":sum(len(p) for p in self.rejected.values())}


class CoverageBook:
    def __init__(self, legacy):
        self.legacy = legacy
        self._lock = RLock()
        self._matrices = OrderedDict()
        self._history = {}

    def clear(self):
        with self._lock:
            self._matrices.clear()
            self._history.clear()

    def scope(self,sit,stamp,quests):
        qs=tuple(sorted(quests,key=lambda q:q.id))
        key=(sit,stamp,tuple(context_key(sit,q,stamp)[2:] for q in qs))
        with self._lock:
            m=self._matrices.get(key)
            if m is None:
                m=self._matrices[key]=Matrix(sit,stamp,qs,self.legacy)
            self._matrices.move_to_end(key)
            while len(self._matrices)>MAX_CONTEXTS:
                _,old=self._matrices.popitem(last=False)
                self._save(old)
            return m

    def _save(self,m):
        rows=m._rows()
        old=self._history.get(m.kind,[])
        order=sorted(rows,key=lambda t:m._rank(t,rows))
        self._history[m.kind]=list(dict.fromkeys(order+old))[:24]

    def history(self,m):
        with self._lock:
            recent=Counter(self._history.get(m.kind,()))
            for other in self._matrices.values():
                if other is m or other.kind!=m.kind:
                    continue
                for t,row in other._rows().items():
                    recent[t]+=len(row)
            return sorted(recent,key=lambda t:(-recent[t],t))[:24]


class CoverGate:
    """实际极难一关的限量快速验证。保留原评估器、预算与失败回退。"""
    def __init__(self,book,matrix,ev,quest,budget,lost=(),current=(),note=None):
        self.book,self.matrix,self.ev,self.quest,self.budget=book,matrix,ev,quest,budget
        self.ids=[quest.id]
        self.bad={norm(t) for t in lost}
        self.current=norm(current) if current else ()
        if not usable(self.current,ev,self.bad):
            self.current=()
        self.note=note
        self.attempted=set()
        self.rechecked=set()
        self._seen=None
        self.adopt()
        self.harvest()
        self.hints=[t for t in matrix.hints(quest.id,self.current,book.history(matrix))
                    if usable(t,ev,self.bad)]

    def _add(self,t,seed,o):
        k=(t,self.quest.id,seed)
        if k not in self.ev.memo:
            self.ev.memo[k]=o
            self.ev.count[t]=self.ev.count.get(t,0)+1
            self.ev.version+=1

    def adopt(self):
        q=self.quest
        for p in tuple(self.matrix.all_proofs(q.id))+tuple(self.matrix.legacy.read(q)):
            if p.context==self.matrix.contexts[q.id] and usable(p.team,self.ev) and len(p.results)==len(SEEDS)                     and all(qualifies(o,q) for o in p.results):
                for seed,o in zip(SEEDS,p.results):
                    self._add(p.team,seed,o)
        for t,results in self.matrix.rejected_results(q.id):
            if usable(t,self.ev):
                for seed,o in results:
                    self._add(t,seed,o)

    def harvest(self):
        if self._seen==self.ev.version:
            return
        self._seen=self.ev.version
        q=self.quest;positives=[];negatives={}
        for t in self.ev.count:
            if not usable(t,self.ev,self.bad) or self.matrix.known(q.id,t):
                continue
            results=tuple(self.ev.memo.get((t,q.id,s)) for s in SEEDS)
            failed=next((i for i,o in enumerate(results) if o is not None and o.ok and not qualifies(o,q)),None)
            if failed is not None:
                # 保留实际首种子及反例（已有其它结果也留），防止评估器换页后重复试已知坏组合。
                negatives[t]=tuple((s,o) for s,o in zip(SEEDS,results) if o is not None and o.ok)
            elif all(qualifies(o,q) for o in results):
                positives.append(Proof(t,self.matrix.contexts[q.id],results,max(o.seconds for o in results)))
        added,failed,replaced=self.matrix.remember(q.id,positives,negatives)
        if self.note and (added or replaced):
            self.note("coverage",quest=q.id,added=added,replaced=replaced,failed=failed,**self.matrix.snapshot())

    def scores(self):
        self.harvest()
        q=self.quest.id
        rows=[p for p in self.matrix.selected(q,self.bad,self.current) if usable(p.team,self.ev,self.bad)]
        for p in rows:
            for seed,o in zip(SEEDS,p.results):
                self._add(p.team,seed,o)
        return [self.ev.score(p.team,[q],SEEDS) for p in rows]

    def _probe(self,t,seeds):
        if self.budget.done():
            return
        jobs=self.ev.need([t],self.ids,seeds)
        if jobs:
            at=time.time()
            self.ev.run(jobs,self.budget.deadline)
            self.budget.charge(1,time.time()-at)

    def verify(self,t):
        q=self.quest
        if self.budget.done() or not usable(t,self.ev,self.bad) or self.matrix.known(q.id,t):
            return False
        self.attempted.add(t)
        before=self.ev.sims
        self._probe(t,SEEDS[:1])
        if qualifies(self.ev.memo.get((t,q.id,SEEDS[0])),q) and not self.budget.done():
            self._probe(t,SEEDS)
        self.harvest()
        good=any(p.team==t for p in self.matrix.all_proofs(q.id))
        if t in self.hints or t==self.current:
            self.rechecked.add(t)
            if self.note:
                self.note("recheck",quest=q.id,team=list(t),success=good,
                          rejected=self.matrix.failed(q.id,t),sims=self.ev.sims-before)
        return good

    def check(self):
        have=self.scores()
        if len(have)>=REQUIRED:
            return have
        q=self.quest.id
        checks=0
        for t in self.hints:
            if self.budget.done() or len(self.attempted)>=VERIFY_PER_JUDGMENT or checks>=VERIFY_PER_CHECK:
                break
            if t in self.attempted or self.matrix.known(q,t):
                continue
            checks+=1
            self.verify(t)
            if len(have:=self.scores())>=REQUIRED:
                return have
        options=[t for t in self.ev.count if t not in self.attempted and not self.matrix.known(q,t)
                 and usable(t,self.ev,self.bad) and qualifies(self.ev.memo.get((t,q,SEEDS[0])),self.quest)]
        options.sort(key=lambda t:(-len(self.matrix.coverage(t)),self.ev.memo[t,q,SEEDS[0]].seconds,t))
        for t in options[:max(0,min(VERIFY_PER_CHECK,VERIFY_PER_JUDGMENT-len(self.attempted)))]:
            if self.budget.done():
                break
            self.verify(t)
            if len(have:=self.scores())>=REQUIRED:
                return have
        return None

    def finish(self,fallback):
        return self.scores() or fallback


class Headroom:
    """保守低频系统CPU差量和可用内存；信息缺失即不额外优化，正常任务不受影响。"""
    def __init__(self):
        self.last=0.0
        self.cpu=None
        self.sample=None
        self._lock=RLock()

    @staticmethod
    def _times(row):
        v=row._asdict()
        # Linux guest部分已计入user；Windows没有这些字段。
        return sum(v.values())-v.get("guest",0)-v.get("guest_nice",0),v.get("idle",0)+v.get("iowait",0)

    def available(self,sim,*,check_inflight=True):
        with self._lock:
            try:
                import psutil
                mem=psutil.virtual_memory()
                if mem.available<max(2*1024**3,.15*mem.total):
                    return False
                # 已返回的高优先请求才算空闲；在途HTTP不可假装空闲。运行中忽略自己的发送槽。
                if check_inflight and any(lock is not None and lock.locked() for lock in
                       (getattr(sim,"_reply_slot",None),getattr(sim,"_background_reply_slot",None))):
                    return False
                now=time.monotonic()
                if now-self.last>=1.0:
                    sample=[self._times(t) for t in psutil.cpu_times(percpu=True)]
                    before=self.sample
                    self.sample=sample;self.last=now;self.cpu=None
                    if before is not None and len(before)==len(sample):
                        pid=getattr(sim.status,"pid",None)
                        cores=psutil.Process(pid).cpu_affinity() if pid else range(len(sample))
                        total=idle=0.
                        for i in cores:
                            if i<0 or i>=len(sample):
                                continue
                            dt=sample[i][0]-before[i][0];di=sample[i][1]-before[i][1]
                            if dt<=0 or di<0 or di>dt:
                                continue
                            total+=dt;idle+=di
                        self.cpu=(1-idle/total)*100 if total>0 else None
                return self.cpu is not None and self.cpu<50.0
            except Exception:  # 无可靠监测即不追加可选工作
                self.cpu=None
                return False

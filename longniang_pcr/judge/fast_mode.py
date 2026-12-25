"""可选的达标即收手模式。只用于普通/极难；旧阵容只是复验起点，不是新局面的胜利证明。"""
from __future__ import annotations

from dataclasses import dataclass
import math
from threading import Lock
import time
from collections import Counter

from longniang_pcr.judge.search import SEEDS, norm
from longniang_pcr.sim.request import RESULT_WIN

TARGETS = {310707: 60, 322702: 60, 313709: 50}
REQUIRED = 2
# 一次搜索批结束，最多补验两支新候选；不为每个一号种子赢家补齐五种子。
VERIFY_PER_CHECK = 2
VERIFY_PER_JUDGMENT = 4


def group(quest):
    """按完整、仍保留站位顺序及重复数量的实际敌人单位分组。ID/血量不用于跨层匹配。"""
    if quest.kind not in ("normal", "extreme") or not quest.enemies:
        return None
    units = tuple(int(e.unit) for e in quest.enemies)
    return (quest.kind, units) if all(units) else None


def target(quest):
    key = group(quest)
    if key is None:
        return None
    return 80 if quest.kind == "normal" else min((TARGETS[u] for u in key[1] if u in TARGETS), default=70)


def context_key(sit,quest,stamp):
    # 同组不等于同强度：只有同关、同实际输入、同引擎/数据/练度的五种子记账可以直接复用。
    return (sit, stamp, quest.id, quest.limit_time,
            tuple((e.id, e.unit, e.hp) for e in quest.enemies))


def context(ev,quest,stamp):
    return context_key(ev.sit,quest,stamp)


def qualifies(outcome, quest):
    if outcome is None or not outcome.ok or outcome.result != RESULT_WIN:
        return False
    seconds = outcome.seconds
    goal = target(quest)
    return bool(goal is not None and math.isfinite(seconds) and 0 < seconds <= quest.limit_time
                and quest.limit_time - seconds >= goal)


def usable(team, ev, bad=()):
    return len(team) == min(5,len(ev.sit.roster)) and len(set(team)) == len(team) and set(team) <= set(ev.sit.roster) and team == norm(team) and team not in bad


@dataclass(frozen=True)
class Proof:
    team: tuple
    context: tuple
    results: tuple
    worst: float


class FastBook:
    """每局每种阵容最多保存两支可靠先前队伍；新局清空。精确场景证明也是这两支的附属信息。"""
    def __init__(self):
        self._lock = Lock()
        self._groups = {}

    def clear(self):
        with self._lock:
            self._groups.clear()

    def read(self, quest):
        with self._lock:
            return self._groups.get(group(quest), ())

    def remember(self, quest, ctx, proofs):
        if not proofs:
            return
        key = group(quest)
        with self._lock:
            prior = self._groups.get(key, ())
            # 当前输入验证的队优先；保留尚未被新证据替换的旧队当作下次复验起点。
            current = {p.team:p for p in prior if p.context == ctx}
            current.update({p.team:p for p in proofs})
            order = sorted(current.values(), key=lambda p:(p.worst,p.team))
            order += [p for p in prior if p.team not in current]
            self._groups[key] = tuple(order[:REQUIRED])

    def keep_pair(self, quest, proofs):
        # 通用题一旦找到了两支共同达标队，保留这对，而不是让各组别的单关最快队把它挤走。
        with self._lock:
            self._groups[group(quest)] = tuple(proofs[:REQUIRED])

    def exact_teams(self, sit, quests, stamp):
        """当前完整证据的交集；只读小型候选库，不触发搜索或模拟。"""
        size=min(5,len(sit.roster))
        roster=set(sit.roster)
        sets = [{p.team for p in self.read(q) if p.context == context_key(sit,q,stamp)
                 and len(p.team)==size and len(set(p.team))==size and p.team==norm(p.team) and set(p.team)<=roster and len(p.results)==len(SEEDS)
                 and all(qualifies(o,q) for o in p.results)} for q in quests]
        return set.intersection(*sets) if sets else set()


class FastGate:
    """一次现有判断预算中的有限验队与提前终止条件。仅丢失未验证的优化机会，不改变原回退。"""
    def __init__(self, book, ev, quests, stamp, budget, lost=()):
        self.book,self.ev,self.quests,self.stamp,self.budget = book,ev,list(quests),stamp,budget
        self.bad = set(norm(t) for t in lost)
        self.attempted = set()
        self.hint_attempted = set()
        self.ids = [q.id for q in self.quests]
        self.hints = self._hints()[:REQUIRED]
        self._harvest_version = None
        self._score_version = None
        self._cached_scores = []
        self.adopt()
        self.harvest()

    def _hints(self):
        priority = Counter()
        for q in self.quests:
            for p in self.book.read(q):
                if usable(p.team,self.ev,self.bad):
                    priority[p.team]+=1
        return sorted(priority,key=lambda t:(-priority[t], t))

    def adopt(self):
        """只有完全同输入的可靠结果才可直接进入当前评估器（不是额外的模拟场数）。"""
        changed = False
        for q in self.quests:
            ctx = context(self.ev,q,self.stamp)
            for p in self.book.read(q):
                if p.context != ctx or not usable(p.team,self.ev) or len(p.results)!=len(SEEDS):
                    continue
                if not all(qualifies(o,q) for o in p.results):
                    continue
                for seed,o in zip(SEEDS,p.results):
                    k=(p.team,q.id,seed)
                    if k not in self.ev.memo:
                        self.ev.memo[k]=o
                        self.ev.count[p.team]=self.ev.count.get(p.team,0)+1
                        changed=True
        if changed:self.ev.version+=1

    def _proof(self, team, quest):
        results=tuple(self.ev.memo.get((team,quest.id,s)) for s in SEEDS)
        if all(qualifies(o,quest) for o in results):
            return Proof(team,context(self.ev,quest,self.stamp),results,max(o.seconds for o in results))
        return None

    def harvest(self):
        """所有既有五种子可靠结果直接登记；不必为已经可靠的队伍再发验证。"""
        if self._harvest_version == self.ev.version:
            return
        self._harvest_version = self.ev.version
        # 独立按实际敌方阵容记录，即使其它通用代表关不达标，也保留本组的证据。
        roster_teams=[t for t in self.ev.count if usable(t,self.ev,self.bad)]
        for q in self.quests:
            proofs=[p for t in roster_teams if (p:=self._proof(t,q)) is not None]
            self.book.remember(q,context(self.ev,q,self.stamp),proofs)

    def scores(self):
        """只返回当前评估器中所有要求的关、五种子均达目标的不同队。"""
        if self._score_version != self.ev.version:
            teams=[t for t in self.ev.count if usable(t,self.ev,self.bad)
                   and all(self._proof(t,q) is not None for q in self.quests)]
            scores=[self.ev.score(t,self.ids,SEEDS) for t in teams]
            self._cached_scores=sorted(scores,key=lambda sc:sc.sort_key(),reverse=True)[:REQUIRED]
            self._score_version=self.ev.version
        return self._cached_scores

    def _keep_pair(self,scores):
        if len(scores)>=REQUIRED:
            for q in self.quests:
                self.book.keep_pair(q,[self._proof(s.team,q) for s in scores])
        return scores

    def _failed(self,t):
        for q in self.quests:
            for seed in SEEDS:
                o=self.ev.memo.get((t,q.id,seed))
                if o is not None and o.ok and not qualifies(o,q):
                    return True
        return False

    def _first(self,t):
        return all(qualifies(self.ev.memo.get((t,q.id,SEEDS[0])),q) for q in self.quests)

    def _probe(self,t,seeds):
        if self.budget.done():return
        jobs=self.ev.need([t],self.ids,seeds)
        if not jobs:return
        before=time.time()
        self.ev.run(jobs,self.budget.deadline)
        self.budget.charge(1,time.time()-before)

    def check(self):
        """在原预算内优先复验两支旧队；其余新队只挑少量一号种子达标者复核。"""
        self.harvest()
        scores=self.scores()
        if len(scores)>=REQUIRED:return self._keep_pair(scores)
        # 旧队只试有限次首种子，优先跨组都出现过的两支。旧胜利绝不算本场胜利。
        checks=0
        for team in self.hints:
            if self.budget.done() or checks>=VERIFY_PER_CHECK:break
            if team in self.hint_attempted or self._failed(team) or self._first(team):continue
            self.hint_attempted.add(team);checks+=1
            self._probe(team,SEEDS[:1])
        # 先前可靠队（复验成功的一号种子）优先补齐；其余从已有一号种子成绩挑选。
        hinted=set(self.hints)
        options=[t for t in self.ev.count if usable(t,self.ev,self.bad) and t not in self.attempted
                 and not self._failed(t) and self._first(t)
                 and not all(self._proof(t,q) is not None for q in self.quests)]
        options.sort(key=lambda t:(t not in hinted,
                     max(self.ev.memo[t,q.id,SEEDS[0]].seconds-(q.limit_time-target(q)) for q in self.quests),t))
        for team in options[:min(VERIFY_PER_CHECK,max(0,VERIFY_PER_JUDGMENT-len(self.attempted)))]:
            if self.budget.done():break
            self.attempted.add(team)
            self._probe(team,SEEDS)
            self.harvest()
            scores=self.scores()
            if len(scores)>=REQUIRED:return self._keep_pair(scores)
        self.harvest()
        scores=self.scores()
        return self._keep_pair(scores) if len(scores)>=REQUIRED else None

    def finish(self, fallback):
        self.harvest()
        # 达标队未凑齐也不加时；有可靠的单队时可以优先使用，否则沿用原结果。
        return self._keep_pair(self.scores()) or fallback

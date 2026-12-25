"""一队搜索（《黎明界迷宫：各功能怎么判断》第 3 节）：完整方法（FastSearch）、快速判断（爬山 + 高斯过程的混合）、大名单法。

两种判断同一个套路：先打一部分 → 从结果里学 → 只打最有希望的。区别只在打多少：完整方法打到结果稳定为止，快速判断按预算停。
搜索时每支队用第一个种子打（同一支队每次打出来一样，比较时没有运气成分）；最后前几名补齐 5 个种子再按成绩挑。
这里不算任何战斗数值，只比模拟程序给的结果。
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

import numpy as np

from longniang_pcr.judge.gp import KAPPA, VAR_TOP, TeamGP, all_combos
from longniang_pcr.judge.search import SEEDS, Evaluator, Score, value

S0 = SEEDS[:1]
ENUM_CAP_FULL = 2_500_000          # 完整方法：全部组合超过这么多（约 51 人以上）就用大名单法
QUICK_ENUM_CAP = 150_000           # 快速判断：全部组合超过这么多（31 人以上）时，高斯过程只在「重点人」之间列组合
FOCUS = 30
GP_TRAIN_CAP = 300                 # 高斯过程最多拿这么多支打过的队来拟合（最好的一半 + 最近的一半）
GP_CHUNK = 20000
CORE_GATE = 0.85                   # 「每人当一次核心」：包含他的最好预测 ≥ 当前最好真值 × 这个数才试
BIG_CANDS, BIG_RANDOM = 26, 4      # 大名单法：先验前 26 人 + 随机 4 人
BATCH = 48                         # 快速判断一批多少支队（PCRCalculator 一批里自己多线程）
SETTLE_STALL, SETTLE_MIN = 3, 80   # 快速判断提前收手：最好那队的单人替换全打过、连续 3 轮没进步、至少打过 80 支队【我自己定的】
GP_MODE = "hybrid"                 # 调参用：hybrid 混合（默认）/ hill 只爬山 / gp 只用模型
RIDGE = 2.0


# ---------------------------------------------------------------- 预算
@dataclass
class Budget:
    """按时间（deadline）或者按模拟组数（max_teams，离线评估用）停。一组 = 一支队把这道题的关都打一遍（第一个种子）。"""
    deadline: float | None = None
    max_teams: int | None = None
    teams: int = 0
    last_batch: float = 0.0
    stop: Callable[[], bool] | None = None

    def done(self) -> bool:
        if self.stop is not None and self.stop():
            return True
        if self.max_teams is not None and self.teams >= self.max_teams:
            return True
        if self.deadline is not None and time.time() + 0.8 * self.last_batch > self.deadline:
            return True
        return False

    def room(self) -> int | None:
        return None if self.max_teams is None else max(0, self.max_teams - self.teams)

    def part(self, share: float) -> "Budget":
        """从剩下的里分一部分出去（时间或组数按比例）；用掉的组数记回自己。"""
        dl = None if self.deadline is None else time.time() + max(0.0, self.deadline - time.time()) * share
        mt = None if self.max_teams is None else self.teams + int(max(0, self.max_teams - self.teams) * share)
        return _Child(self, dl, mt)

    def charge(self, n: int, seconds: float) -> None:
        self.teams += n
        self.last_batch = seconds


class _Child(Budget):
    def __init__(self, parent: Budget, deadline: float | None, max_teams: int | None):
        super().__init__(deadline=deadline, max_teams=max_teams, teams=parent.teams, last_batch=parent.last_batch, stop=parent.stop)
        self.parent = parent

    def charge(self, n: int, seconds: float) -> None:
        super().charge(n, seconds)
        self.parent.charge(n, seconds)


UNLIMITED = Budget


# ---------------------------------------------------------------- 打几支队
class Shooter:
    """在一个评估器上按预算打队：每支队把这道题的关都打一遍（第一个种子），记账。"""

    def __init__(self, ev: Evaluator, quests: Sequence[int], budget: Budget):
        self.ev, self.quests, self.budget = ev, list(quests), budget

    def has(self, team: tuple) -> bool:
        return all((team, q, S0[0]) in self.ev.memo for q in self.quests)

    def shoot(self, teams: Iterable[tuple]) -> int:
        teams = [t for t in dict.fromkeys(teams) if not self.has(t)]
        if not teams:
            return 0
        t0 = time.time()
        self.ev.run(self.ev.need(teams, self.quests, S0), None)
        self.budget.charge(len(teams), time.time() - t0)
        return len(teams)

    def value(self, team: tuple) -> float | None:
        vals = []
        for q in self.quests:
            o = self.ev.memo.get((team, q, S0[0]))
            if o is None or not o.ok:
                return None
            vals.append(value(o, self.ev.quests[q], self.ev.top.get(q, 0.0)))
        return sum(vals) / len(vals) if vals else None

    def done_teams(self) -> list[tuple]:
        seen = {k[0] for k in self.ev.memo if k[2] == S0[0]}
        return [t for t in seen if self.has(t)]

    def ranked(self, teams: Iterable[tuple] | None = None) -> list[tuple[tuple, float]]:
        pool_ = self.done_teams() if teams is None else [t for t in teams if self.has(t)]
        rows = [(t, self.value(t)) for t in pool_]
        return sorted(((t, v) for t, v in rows if v is not None), key=lambda x: (-x[1], x[0]))

    def finals(self, k: int = 3, budget_check: bool = True, within: Iterable[int] | None = None, size: int | None = None,
               exclude: Iterable[tuple] = ()) -> list[Score]:
        """前 k 名补齐 5 个种子，按成绩排（先比最差那关的胜率，再比中间水平，再比平均）。within / size：只看这个名单里、这么多人的队；
        exclude：不要的队（输过的）。"""
        rs = None if within is None else set(within)
        bad = {norm(t) for t in exclude}
        head = [t for t, _v in self.ranked() if (rs is None or set(t) <= rs) and (size is None or len(t) == size) and t not in bad][:k]
        if head and not (budget_check and self.budget.deadline is not None and time.time() >= self.budget.deadline):
            t0 = time.time()
            self.ev.run(self.ev.need(head, self.quests, SEEDS), None)
            self.budget.last_batch = time.time() - t0
        return sorted((self.ev.score(t, self.quests, SEEDS) for t in head), key=lambda sc: sc.sort_key(), reverse=True)


# ---------------------------------------------------------------- 小工具
def norm(t: Iterable[int]) -> tuple:
    return tuple(sorted(int(u) for u in t))


def balanced(roster: Sequence[int], size: int, count: int, rng: random.Random) -> list[tuple]:
    """均衡开局：名单打乱、切成 size 人一组，重复到够数——每个人出场次数差不多，两两同队的机会也差不多。"""
    roster = list(roster)
    out: list[tuple] = []
    seen: set[tuple] = set()
    guard = 0
    while len(out) < count and guard < count * 20:
        guard += 1
        order = roster[:]
        rng.shuffle(order)
        for i in range(0, len(order), size):
            t = order[i:i + size]
            if len(t) < size:
                t = t + rng.sample([u for u in roster if u not in t], size - len(t))
            t = norm(t)
            if t not in seen:
                seen.add(t)
                out.append(t)
            if len(out) >= count:
                break
    return out


def replacements(team: tuple, roster: Sequence[int]) -> list[tuple]:
    """单人替换：队里每个位置和名单里其余每个人各换一次。"""
    out = []
    outside = [u for u in roster if u not in team]
    for a in team:
        for b in outside:
            out.append(norm([x for x in team if x != a] + [b]))
    return out


class _Combos:
    """全部组合（下标）和「打过没有」的标记；预测按块算。"""

    def __init__(self, roster: Sequence[int], size: int, cap: int):
        self.roster = list(roster)
        self.size = min(size, len(self.roster))
        self.idx = all_combos(self.roster, self.size, cap)
        self.ok = self.idx.shape[0] > 0
        self.pos = {u: i for i, u in enumerate(self.roster)}

    def team(self, i: int) -> tuple:
        return tuple(self.roster[j] for j in self.idx[i])

    def rank(self, team: tuple) -> int | None:
        """组合在列表里的位置（字典序的排名）。不在名单里的人 → None。"""
        try:
            a = sorted(self.pos[u] for u in team)
        except KeyError:
            return None
        n, k = len(self.roster), self.size
        if len(a) != k:
            return None
        r, prev = 0, -1
        for i, x in enumerate(a):
            for y in range(prev + 1, x):
                r += math.comb(n - y - 1, k - i - 1)
            prev = x
        return r

    def predict(self, gp: TeamGP) -> np.ndarray:
        fast = gp._fast_mean(self.idx) if gp.fitted and self.idx.shape[0] > 2000 else None
        if fast is not None:                       # 子集表算法：一次算完全部组合（和逐个算的结果一样）
            return fast
        out = np.empty(self.idx.shape[0])
        for s in range(0, self.idx.shape[0], GP_CHUNK):
            out[s:s + GP_CHUNK] = gp.predict(self.idx[s:s + GP_CHUNK])[0]
        return out


def _fit(gp: TeamGP, rows: list[tuple[tuple, float]]) -> TeamGP:
    """拟合：打过的队太多时，取最好的一半 + 最近打的一半。"""
    if len(rows) > GP_TRAIN_CAP:
        best = sorted(rows, key=lambda r: -r[1])[: GP_TRAIN_CAP // 2]
        keep = {t for t, _v in best}
        rest = [r for r in rows if r[0] not in keep][-(GP_TRAIN_CAP - len(best)):]
        rows = best + rest
    return gp.fit([t for t, _v in rows], [v for _t, v in rows])


# ---------------------------------------------------------------- 完整方法：FastSearch
def full_one(ev: Evaluator, quests: Sequence[int], roster: Sequence[int], size: int, *, rng_seed: int = 0, cores: int = 1,
             patience: int = 2, top_repl: int = 1, repl_rounds: int = 1, starts: Iterable[tuple] = (), max_rounds: int = 30,
             budget: Budget | None = None, prior: dict[int, float] | None = None, exclude: Iterable[tuple] = ()) -> Shooter:
    """完整方法的一队搜索。普通 / 极难用 cores=2、patience=3、top_repl=3、repl_rounds=2（文档「普通战斗和极难战斗」）。
    名单 ≤ 13 人（≤ 1287 组）或组合不多时直接全部打；组合超过 250 万（约 51 人以上）用大名单法。"""
    budget = budget or Budget()
    roster = sorted(set(int(u) for u in roster))
    size = min(size, len(roster))
    sh = Shooter(ev, quests, budget)
    bad = {norm(t) for t in exclude}
    total = math.comb(len(roster), size) if roster else 0
    if total == 0:
        return sh
    if total > ENUM_CAP_FULL:
        return big_one(ev, quests, roster, size, prior or {}, rng_seed=rng_seed, budget=budget, exclude=bad)
    rng = random.Random(rng_seed)
    opening = max(3 * len(roster), 30)
    if total <= max(1287, opening + 10):
        cb = _Combos(roster, size, total + 1)
        sh.shoot(t for t in (cb.team(i) for i in range(total)) if t not in bad)
        return sh
    cb = _Combos(roster, size, ENUM_CAP_FULL)
    gp = TeamGP(roster, size)
    rs = set(roster)
    sh.shoot([t for t in [norm(s) for s in starts if len(s) == size and set(s) <= set(roster)] + balanced(roster, size, opening, rng)
              if t not in bad])
    best_hist: list[tuple] = []
    for _round in range(max_rounds):
        if budget.done():
            break
        rows = [(t, v) for t, v in sh.ranked() if t not in bad and len(t) == size and set(t) <= rs]
        if not rows:
            break
        _fit(gp, rows)
        done = np.zeros(cb.idx.shape[0], dtype=bool)
        for t, _v in rows:
            r = cb.rank(t)
            if r is not None:
                done[r] = True
        for t in bad:
            r = cb.rank(t)
            if r is not None:
                done[r] = True
        pred = cb.predict(gp)
        free = np.where(~done)[0]
        if free.size == 0:
            break
        best_t, best_v = rows[0]
        picks: list[tuple] = []
        order = free[np.argsort(-pred[free])]
        picks += [cb.team(i) for i in order[:10]]
        head = order[:VAR_TOP]
        _m, sd = gp.predict(cb.idx[head], var=True)
        opt = head[np.argsort(-(pred[head] + KAPPA * sd))][:5]
        picks += [cb.team(i) for i in opt]
        for p in range(len(roster)):
            has = free[(cb.idx[free] == p).any(axis=1)]
            if has.size == 0:
                continue
            top = has[np.argsort(-pred[has])][:cores]
            if _round > 0 and pred[top[0]] < CORE_GATE * best_v:
                continue
            picks += [cb.team(i) for i in top]
        reps = [t for t in replacements(best_t, roster) if t not in bad and not sh.has(t)]
        if reps:
            rr = np.array([cb.rank(t) for t in reps])
            picks += [reps[i] for i in np.argsort(-pred[rr])[:10]]
        picks = [t for t in dict.fromkeys(picks) if t not in bad and not sh.has(t)]
        if not picks:
            break
        sh.shoot(picks)
        now = [t for t, _v in sh.ranked() if t not in bad and len(t) == size and set(t) <= rs]
        new_best = now[0] if now else best_t
        best_hist.append(new_best)
        model_top = cb.team(int(np.argmax(np.where(done, -np.inf, pred)))) if (~done).any() else None
        if len(best_hist) > patience and len(set(best_hist[-(patience + 1):])) == 1 and (model_top is None or sh.has(model_top)):
            break
    _finish(sh, roster, cb, gp, rng, bad, top_repl, repl_rounds, budget)
    return sh


def _finish(sh: Shooter, roster: Sequence[int], cb: _Combos | None, gp: TeamGP | None, rng: random.Random, bad: set,
            top_repl: int, repl_rounds: int, budget: Budget) -> None:
    """收尾：最好队（普通 / 极难是前 3 队）的单人替换，不超过 60 支就全打，更多时打模型挑的 40 支 + 随机 10 支；有更好的就换过去再来。"""
    for _r in range(5 * repl_rounds):
        if budget.done():
            return
        rs = set(roster)
        ranked = [(t, v) for t, v in sh.ranked() if t not in bad and set(t) <= rs]
        if not ranked:
            return
        before = ranked[0][1]
        picks: list[tuple] = []
        for t, _v in ranked[:top_repl]:
            reps = [x for x in replacements(t, roster) if x not in bad and not sh.has(x)]
            if len(reps) <= 60 or gp is None or cb is None or not gp.fitted:
                picks += reps if len(reps) <= 60 else rng.sample(reps, 50)
            else:
                rr = [cb.rank(x) for x in reps]
                pr = gp.predict(cb.idx[np.array(rr)])[0]
                order = list(np.argsort(-pr))
                chosen = [reps[i] for i in order[:40]]
                rest = [reps[i] for i in order[40:]]
                picks += chosen + rng.sample(rest, min(10, len(rest)))
        if not picks:
            return
        sh.shoot(picks)
        after = [v for t, v in sh.ranked() if t not in bad and set(t) <= rs]
        if not after or after[0] <= before + 1e-9:
            return


# ---------------------------------------------------------------- 大名单法
def big_one(ev: Evaluator, quests: Sequence[int], roster: Sequence[int], size: int, prior: dict[int, float], *, rng_seed: int = 0,
            budget: Budget | None = None, exclude: Iterable[tuple] = ()) -> Shooter:
    """大名单法：候选 = 先验前 26 人 + 其余随机 4 人，候选里用一队搜索；再做全名单单人替换（最多 3 轮）。"""
    budget = budget or Budget()
    rng = random.Random(rng_seed)
    roster = sorted(set(int(u) for u in roster))
    order = sorted(roster, key=lambda u: (-prior.get(u, -1.0), u))
    cands = order[:BIG_CANDS]
    rest = [u for u in roster if u not in cands]
    cands = sorted(cands + rng.sample(rest, min(BIG_RANDOM, len(rest))))
    sh = full_one(ev, quests, cands, size, rng_seed=rng_seed, budget=budget, exclude=exclude)
    sh2 = Shooter(ev, quests, budget)
    bad = {norm(t) for t in exclude}
    rs = set(roster)
    for _r in range(3):
        if budget.done():
            break
        ranked = [(t, v) for t, v in sh2.ranked() if t not in bad and len(t) == size and set(t) <= rs]
        if not ranked:
            break
        best, bv = ranked[0]
        sh2.shoot([t for t in replacements(best, roster) if t not in bad])
        after = [v for t, v in sh2.ranked() if t not in bad and len(t) == size and set(t) <= rs]
        if not after or after[0] <= bv + 1e-9:
            break
    return sh2


# ---------------------------------------------------------------- 快速判断：爬山 + 高斯过程
def unit_model(rows: list[tuple[tuple, float]], prior: dict[int, float], people: Sequence[int]) -> dict[int, float]:
    """见 unit_model_fit；只要每人的价值（同一题里比较队伍时截距一样，可以不要）。"""
    return unit_model_fit(rows, prior, people)[1]


def unit_model_fit(rows: list[tuple[tuple, float]], prior: dict[int, float], people: Sequence[int]) -> tuple[float, dict[int, float]]:
    """在线单人价值模型：分 ≈ b + c × Σ先验 + Σ每人修正。先用最小二乘拟合 b、c（c ≥ 0），剩下的残差做岭回归（λ = 2）求每人的修正。
    返回每人的价值 = c × 先验 + 修正（开始时基本就是先验，打得越多越按实测修正）。"""
    people = list(people)
    if not rows:
        return 0.0, {u: prior.get(u, -1.0) for u in people}
    pos = {u: i for i, u in enumerate(people)}
    y = np.array([v for _t, v in rows], dtype=np.float64)
    P = np.array([sum(prior.get(u, -1.0) for u in t) for t, _v in rows], dtype=np.float64)
    if len(rows) >= 2 and P.std() > 1e-9:
        c = max(0.0, float(np.cov(P, y, bias=True)[0, 1] / P.var()))
    else:
        c = 0.0
    b = float(y.mean() - c * P.mean())
    r = y - b - c * P
    A = np.zeros((len(rows), len(people)))
    for i, (t, _v) in enumerate(rows):
        for u in t:
            if u in pos:
                A[i, pos[u]] = 1.0
    d = np.linalg.solve(A.T @ A + RIDGE * np.eye(len(people)), A.T @ r)
    return b, {u: c * prior.get(u, -1.0) + float(d[pos[u]]) for u in people}


def quick_one(ev: Evaluator, quests: Sequence[int], roster: Sequence[int], size: int, budget: Budget, prior: dict[int, float], *,
              openings: Iterable[tuple] = (), rng_seed: int = 0, batch: int = BATCH, exclude: Iterable[tuple] = (),
              finals: int = 3, settle: bool = True, finish_if=None) -> tuple[Shooter, list[Score]]:
    """快速判断的一队搜索（single_team_hybrid）。第一批：先验最好的 5 人和几个变体（把第 5 或第 4 名换成第 6～9 名）+ 多种开局；
    之后每轮先拟合在线单人模型，爬山（打过的最好 3 支队的单人替换，按模型排）拿大部分名额，高斯过程平时拿 2 个（预测最好 + 乐观最好），
    连续两轮没进步时给 5 个、再加 2 支「每人当核心」。最后前 3 名补齐 5 个种子。返回（记账的 Shooter, 前几名的成绩）。"""
    rng = random.Random(rng_seed)
    roster = sorted(set(int(u) for u in roster))
    size = min(size, len(roster))
    bad = {norm(t) for t in exclude}
    sh = Shooter(ev, quests, budget)
    if not roster:
        return sh, []
    if finish_if is not None:
        if (ready := finish_if()) is not None:
            return sh, ready
        if budget.done():
            return sh, sh.finals(finals, within=roster, size=size, exclude=bad)
    order = sorted(roster, key=lambda u: (-prior.get(u, -1.0), u))
    first: list[tuple] = []
    top = order[:size]
    first.append(norm(top))
    for k in (size - 1, size - 2):
        if 0 <= k < len(top):
            for alt in order[size:size + 4]:
                first.append(norm([x for i, x in enumerate(top) if i != k] + [alt]))
    first += [norm(t) for t in openings if len(t) == size and set(t) <= set(roster)]
    first = [t for t in dict.fromkeys(first) if t not in bad]
    if len(first) < batch:
        first += [t for t in balanced(roster, size, batch - len(first), rng) if t not in bad]
    if finish_if is None:
        sh.shoot(first[:batch])
    else:
        # 先量原起点列表前12支：强局面常已能凑齐两队，不一口气发完原有大批。
        # 若未达标，仍按原列表补打余下起点，再进入完整原搜索，且不延长预算。
        head=min(12,batch)
        sh.shoot(first[:head])
        if (ready := finish_if()) is not None:
            return sh,ready
        if not budget.done() and len(first)>head:
            sh.shoot(first[head:batch])
            if (ready := finish_if()) is not None:
                return sh,ready
    if budget.stop is not None and budget.stop():
        return sh, []
    total = math.comb(len(roster), size)
    cb_all = _Combos(roster, size, QUICK_ENUM_CAP) if total <= QUICK_ENUM_CAP else None
    focus_key: tuple = ()
    cb = cb_all
    stall, best_v = 0, -1e9
    rs = set(roster)
    while not budget.done():
        rows = [(t, v) for t, v in sh.ranked() if t not in bad and len(t) == size and set(t) <= rs]
        if not rows:
            break
        if rows[0][1] > best_v + 1e-9:
            best_v, stall = rows[0][1], 0
        else:
            stall += 1
        if (settle and stall >= SETTLE_STALL and len(rows) >= SETTLE_MIN
                and all(sh.has(x) or x in bad for x in replacements(rows[0][0], roster))):
            break                                   # 已经收敛：最好那队的单人替换全打过、连续几轮没进步（后台提前算过时很快就到这里）
        val = unit_model(rows[-GP_TRAIN_CAP * 2:], prior, roster)
        gp_slots = 5 if stall >= 2 else 2
        if GP_MODE == "hill":
            gp_slots = 0
        elif GP_MODE == "gp":
            gp_slots = batch
        n_h = 0 if GP_MODE == "gp" else max(1, batch - gp_slots - (2 if stall >= 2 else 0))
        picks: list[tuple] = []
        fill: Any = ()
        fill_cb = None
        for rank_i, (t, _v) in enumerate(rows[:3] if n_h else []):
            reps = [x for x in replacements(t, roster) if x not in bad and not sh.has(x)]
            reps.sort(key=lambda x: -sum(val[u] for u in x))
            picks += reps[: n_h if rank_i == 0 else max(1, n_h // 3)]
        if cb_all is None:                                   # 大名单：只在 30 个重点人之间列组合
            byv: dict[int, float] = {}
            for t, v in rows:
                for u in t:
                    byv[u] = max(byv.get(u, -1e9), v)
            k1 = (FOCUS * 2) // 3
            f1 = sorted(roster, key=lambda u: (-byv.get(u, -1e9), u))[:k1]
            f2 = [u for u in order if u not in f1][: FOCUS - len(f1)]
            fk = tuple(sorted(f1 + f2))
            if fk != focus_key:
                focus_key, cb = fk, _Combos(list(fk), size, QUICK_ENUM_CAP)
        if cb is not None and cb.ok and gp_slots > 0:
            g = TeamGP(cb.roster, size)
            _fit(g, [(t, v) for t, v in rows if set(t) <= set(cb.roster)])
            if g.fitted:
                pred = cb.predict(g)
                done = np.zeros(cb.idx.shape[0], dtype=bool)
                for t, _v in rows:
                    r = cb.rank(t) if set(t) <= set(cb.roster) else None
                    if r is not None:
                        done[r] = True
                free = np.where(~done)[0]
                if free.size:
                    o = free[np.argsort(-pred[free])]
                    fill, fill_cb = o[: batch * 3], cb
                    picks.append(cb.team(int(o[0])))
                    head = o[:VAR_TOP]
                    _m, sd = g.predict(cb.idx[head], var=True)
                    opt = head[np.argsort(-(pred[head] + KAPPA * sd))]
                    if GP_MODE == "gp":                  # 只用模型：一半按预测、一半按乐观估计
                        picks += [cb.team(int(i)) for i in o[1: gp_slots // 2]]
                        picks += [cb.team(int(i)) for i in opt[: gp_slots - gp_slots // 2]]
                    else:
                        picks += [cb.team(int(i)) for i in opt[: gp_slots - 1]]
                    if stall >= 2 and GP_MODE != "gp":
                        for p in rng.sample(range(len(cb.roster)), min(len(cb.roster), 6)):
                            has = free[(cb.idx[free] == p).any(axis=1)]
                            if has.size and pred[has].max() >= CORE_GATE * rows[0][1]:
                                picks.append(cb.team(int(has[np.argmax(pred[has])])))
                            if len(picks) >= batch + 2:
                                break
        picks = [t for t in dict.fromkeys(picks) if t not in bad and not sh.has(t)]
        if len(picks) < batch and fill_cb is not None:     # 爬山的单人替换快用完了：空着的名额按模型的预测往下补（一批打满）
            seen = set(picks)
            for i in fill:
                t = fill_cb.team(int(i))
                if t not in seen and t not in bad and not sh.has(t):
                    picks.append(t)
                    seen.add(t)
                if len(picks) >= batch:
                    break
        if not picks:
            picks = [t for t in balanced(roster, size, batch, rng) if t not in bad and not sh.has(t)]
            if not picks:
                break
        n = sh.budget.room()
        sh.shoot(picks[: batch if n is None else max(1, min(batch, n))])
        if finish_if is not None and (ready := finish_if()) is not None:
            return sh, ready
    return sh, sh.finals(finals, within=roster, size=size, exclude=bad)

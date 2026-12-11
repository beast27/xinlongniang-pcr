"""首领战（《黎明界迷宫：各功能怎么判断》「首领战」一节）：最多 3 队、每队最多 5 人、人不重复。

方案按三档排：一队打死（比用时）> 几队接力打死（比总时间 = 上场各队的秒数相加）> 打不死（比剩下的血）；同一档再比余量
（各队单独伤害合计 ÷ 首领血量）。PCRCalculator 的模拟服务每场都按满血开打，接力只能「各队单独打、伤害加起来」算（近似，偏乐观），
所以几队接力时合计伤害要比血量多出 RELAY_MARGIN 才当打死（2026-12-03 用户同意，以后按实战调）；出场顺序按单队伤害从高到低。
这里不算任何战斗数值，只比模拟程序给的结果。
"""
from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import numpy as np

from longniang_pcr.judge.gp import KAPPA, TeamGP
from longniang_pcr.judge.onet import (ENUM_CAP_FULL, S0, Budget, Shooter, _Combos, _fit, balanced, full_one, norm, quick_one,
                                      replacements)
from longniang_pcr.judge.search import SEEDS, Evaluator
from longniang_pcr.sim.request import RESULT_TIMEOUT, RESULT_WIN

RELAY_MARGIN = 0.15                # 几队接力：合计伤害 ≥ 血量 × (1 + 它) 才当「能打死」
SMALL_ROSTER = 15                  # 名单不到这么多人：全部组合都打，还算 1～4 人的小队
TOP_PLANS = 6
SHARES = (0.50, 0.25, 0.12)        # 快速判断：第一、二、三队的时间
TWO_KILL = (0.85, 1.0)             # 最好的两队单独伤害合计到血量的 85% 以上：修补改成以两队合计为目标
CROSS_SCAN = (25, 3, 0.4, 5)       # 名单 ≥ 25 人、第一队打不死：跨队换人（最多 3 轮、剩下预算的四成、先验最好的 5 个没上场的人）
CHECK_ALL = 16                     # 打不死时自动核对：名单 ≤ 16 人就全部组合再打一遍
LEFTOVER = True                    # 快速判断修补完了还有时间：再给第一 / 二 / 三队的位置找队、重新挑分法、再修补，直到时间用完
                                   # （12-03 终检 v2：13 人的首领只用了 5 秒里的 2.6 秒就交了，有两题只到 0.71 / 0.81）
LEFTOVER_ROUNDS = 8
BIG_ROSTER = 25                    # 名单到这么多人算「大名单」
SHARES_BIG = (0.40, 0.28, 0.20)    # 大名单的快速判断：第一、二、三队的时间（2026-12-03 两轮「调参 · 大名单首领」定的：比 50/25/12 好）
WARM = False                       # 第二、三队热启动：拿第一队那段打过的全部队拟合高斯过程，在剩下的人里挑预测最好的几支先打
WARM_MIN = 20                      # 名单到这么多人才热启动（人少时剩下的人凑不出几队，用不着）
WARM_N, WARM_FOCUS = 24, 18        # 热启动先打预测最好的 24 支；在剩下的人里挑 18 个重点人列组合（C(18,5) = 8568 支）
SPLIT = True                       # 大名单快速判断：第一队找完先试「分刀」——把最强队拆 1～2 人出去当另一队的核心，按模型挑前 SPLIT_N 支打
                                   # （2026-12-03 两轮都是加上更好：+0.020、+0.030，默认开）
SPLIT_N, SPLIT_FOCUS = 16, 14


def need_hp(hp: float, n_teams: int) -> float:
    """要打掉多少才算打死：一队按首领血量；几队接力按血量 × (1 + RELAY_MARGIN)（合计伤害是近似，留一截余量）。"""
    return hp * (1.0 + RELAY_MARGIN) if n_teams > 1 else hp


@dataclass
class Plan:
    teams: list[tuple]
    damages: list[float]
    hp: float
    seconds: list[float | None] = field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(self.damages)

    @property
    def margin(self) -> float:
        """余量 = 各队单独伤害合计 ÷ 首领血量。"""
        return self.total / self.hp if self.hp else 0.0

    @property
    def one_kill(self) -> bool:
        return len(self.teams) == 1 and bool(self.seconds) and self.seconds[0] is not None

    @property
    def relay_kill(self) -> bool:
        return len(self.teams) > 1 and self.hp > 0 and self.total >= need_hp(self.hp, len(self.teams))

    @property
    def kill(self) -> bool:
        return bool(self.one_kill or self.relay_kill)

    @property
    def share(self) -> float:
        """打掉的比例（几队接力按「血量 × (1 + 余量)」算），最多 1。"""
        if self.one_kill:
            return 1.0
        h = need_hp(self.hp, len(self.teams))
        return min(1.0, self.total / h) if h else 0.0

    @property
    def total_seconds(self) -> float | None:
        """一队打死：那一队的秒数；几队接力：前面各队打满 90 秒 + 最后一队按「还要打多少 ÷ 它单独的伤害」估（近似）。"""
        if self.one_kill:
            return self.seconds[0]
        if not self.relay_kill:
            return None
        need = need_hp(self.hp, len(self.teams))
        t = 0.0
        for d in self.damages:
            if d >= need:
                return round(t + 90.0 * need / max(d, 1.0), 2)
            need -= d
            t += 90.0
        return round(t, 2)

    def key(self) -> tuple:
        """越小越好：一队打死（比用时）< 接力打死（比总时间）< 打不死（比打掉多少）；同档再比余量。"""
        if self.one_kill:
            return (0, self.total_seconds, -self.margin)
        if self.relay_kill:
            return (1, self.total_seconds, -self.margin)
        return (2, -round(self.share, 6), -self.margin, len(self.teams))


class BossBook:
    """首领这一关打过的队：单队伤害、能不能一队打死、用时（第一个种子）。"""

    def __init__(self, ev: Evaluator, quest: int):
        self.ev, self.quest = ev, quest
        self._hp = 0.0

    def outcome(self, team: tuple, seed: int = S0[0]) -> Any:
        return self.ev.memo.get((team, self.quest, seed))

    def damage(self, team: tuple, seed: int = S0[0]) -> float:
        o = self.outcome(team, seed)
        if o is None or not o.ok or not o.boss_hp:
            return 0.0
        if o.result == RESULT_WIN:
            return float(o.boss_hp)
        left = o.boss_left if o.boss_left is not None else o.boss_hp
        return float(max(0, o.boss_hp - left))

    def seconds(self, team: tuple, seed: int = S0[0]) -> float | None:
        o = self.outcome(team, seed)
        return round(o.seconds, 2) if o is not None and o.ok and o.result == RESULT_WIN else None

    def survived(self, team: tuple) -> bool:
        o = self.outcome(team)
        return o is not None and o.ok and o.result in (RESULT_WIN, RESULT_TIMEOUT)

    def hp(self) -> float:
        if not self._hp:
            self._hp = float(max([o.boss_hp or 0 for (t, q, s), o in self.ev.memo.items() if q == self.quest and o is not None and o.ok] + [0]))
        return self._hp

    def teams(self) -> list[tuple]:
        return [t for (t, q, s), o in self.ev.memo.items() if q == self.quest and s == S0[0] and o is not None and o.ok]

    def plan(self, teams: Sequence[tuple]) -> Plan:
        order = sorted(teams, key=lambda t: (-self.damage(t), t))
        return Plan(list(order), [self.damage(t) for t in order], self.hp(), [self.seconds(t) for t in order])


def best_plans(book: BossBook, cands: Iterable[tuple], k: int = 3, top: int = TOP_PLANS, values: dict[tuple, float] | None = None,
               cap: int = 20_000) -> list[tuple[list[tuple], float]]:
    """分支定界挑前 top 种「恰好 k 队、人不重复」合计伤害最大的分法（文档「首领战 · 正常判断」第 3 步）。
    队伍按值从高到低排，人记成位掩码；后一队只从前一队后面、和已选的人不重叠的队里找，
    上界 = 当前合计 + 下一支的值 + 再下一支的值 × 还差几队 − 1，不超过已有的第 top 名就整段剪掉；最后一队直接取不重叠的里面最大的几支。
    values：没打过的队用的估计值（预测 + 乐观项）；打过的用真值。名单凑不出 k 队时返回凑得出的最多队数的分法。
    cap：最多展开这么多个节点（值都差不多时可选的分法极多，排在前面的已经够好）。返回 [(分法, 合计)]，合计从大到小。"""
    vals = values or {}
    order = sorted({norm(t) for t in cands}, key=lambda t: (-(vals.get(t, book.damage(t))), t))
    order = [t for t in order if vals.get(t, book.damage(t)) > 0]
    if not order:
        return []
    dmg = np.array([vals.get(t, book.damage(t)) for t in order], dtype=np.float64)
    people = sorted({u for t in order for u in t})
    col = {u: i for i, u in enumerate(people)}
    words = (len(people) + 63) // 64
    M = np.zeros((len(order), words), dtype=np.uint64)
    for i, t in enumerate(order):
        for u in t:
            c = col[u]
            M[i, c // 64] |= np.uint64(1) << np.uint64(c % 64)
    N = len(order)

    negd = -dmg                                            # 从小到大（dmg 从大到小）

    def keep(F: np.ndarray, team: int) -> np.ndarray:
        """F 里和第 team 支队不重叠的。"""
        return F[((M[F] & M[team]) == 0).all(axis=1)] if F.size else F

    def above(F: np.ndarray, x: float) -> int:
        """F（按值从大到小）里值 > x 的有几支。"""
        return int(np.searchsorted(negd[F], -x, side="left")) if F.size else 0

    for kk in range(k, 0, -1):
        found: list[tuple[float, tuple]] = []
        nodes = 0

        def floor_v() -> float:
            return found[-1][0] if len(found) >= top else -np.inf

        def push(total: float, plan: tuple) -> None:
            if len(found) >= top and total <= found[-1][0]:
                return
            found.append((total, plan))
            found.sort(key=lambda x: -x[0])
            del found[top:]

        def dfs(F: np.ndarray, chosen: list[int], total: float, left: int) -> None:
            """F：还能选的队（和已选的人不重叠、排在最后一支已选队后面），按值从大到小。"""
            nonlocal nodes
            nodes += 1
            fl = floor_v()
            if left == 1:
                if np.isfinite(fl):
                    F = F[:above(F, fl - total)]
                for i in F[:top]:
                    push(total + float(dmg[i]), tuple(chosen + [int(i)]))
                return
            for p_ in range(F.size):
                nodes += 1
                if nodes > cap:
                    return
                i = int(F[p_])
                fl = floor_v()
                di = float(dmg[i])
                if total + di * left <= fl:
                    break
                nxt = float(dmg[F[p_ + 1]]) if p_ + 1 < F.size else 0.0
                if total + di + nxt * (left - 1) <= fl:
                    continue
                G = F[p_ + 1:]
                if np.isfinite(fl) and G.size:              # 后面每支队都不超过 G 里最大的那支：值太小的整段去掉
                    G = G[:above(G, fl - total - di - (left - 2) * float(dmg[G[0]]))]
                G = keep(G, i)
                if G.size == 0 and left - 1 > 0:
                    continue
                dfs(G, chosen + [i], total + di, left - 1)

        dfs(np.arange(N), [], 0.0, kk)
        if found:
            return [([order[i] for i in plan], float(v)) for v, plan in found]
    return []


def _gp_damage(book: BossBook, roster: Sequence[int], enumerate_all: bool = False) -> tuple[TeamGP, _Combos | None] | None:
    """按单队伤害拟合的高斯过程。enumerate_all：还要名单的全部组合（完整方法挑分法时用，最多 250 万种）；
    别的地方只预测几支具体的队，用不着列全部组合。"""
    rows = [(t, book.damage(t)) for t in book.teams() if len(t) == 5 and set(t) <= set(roster)]
    if len(rows) < 8:
        return None
    cb = None
    if enumerate_all:
        cb = _Combos(roster, 5, ENUM_CAP_FULL)
        if not cb.ok:
            return None
    gp = _fit(TeamGP(roster, 5), rows)
    return (gp, cb) if gp.fitted else None


def _gp_pred(gp: TeamGP, teams: Sequence[tuple], var: bool = False) -> tuple[np.ndarray, np.ndarray | None]:
    """几支具体的队的预测（不在这个名单里的人不算）。"""
    if not teams:
        return np.zeros(0), (np.zeros(0) if var else None)
    out_m, out_s = [], []
    for s0 in range(0, len(teams), 4000):
        m, sd = gp.predict(gp.rows(teams[s0:s0 + 4000]), var=var)
        out_m.append(m)
        if var:
            out_s.append(sd)
    return np.concatenate(out_m), (np.concatenate(out_s) if var else None)


# ---------------------------------------------------------------- 正常判断（完整方法）
def full_boss(ev: Evaluator, quest: int, roster: Sequence[int], prior: dict[int, float], *, k: int = 3, rng_seed: int = 0,
              budget: Budget | None = None, exclude: Iterable[tuple] = (), starts: Iterable[tuple] = ()) -> Plan | None:
    """完整方法的首领搜索。starts：先打的几队（提前算首领换了局面时，上一个局面最好的几队）。"""
    budget = budget or Budget()
    roster = sorted(set(int(u) for u in roster))
    bad = {norm(t) for t in exclude}
    book = BossBook(ev, quest)
    sh = Shooter(ev, [quest], budget)
    rng = random.Random(rng_seed)
    if not roster:
        return None
    if len(roster) < SMALL_ROSTER:                         # 全部组合，还算 1～4 人的小队
        teams = [norm(c) for n in range(1, min(5, len(roster)) + 1) for c in itertools.combinations(roster, n)]
        sh.shoot(t for t in teams if t not in bad)
        return _final(book, _choose(book, [t for t in book.teams() if t not in bad], k), budget, k, bad)
    rs = set(roster)
    first = [norm(t) for t in starts if t and set(t) <= rs]
    if first:                                              # 带过来的好队先打（几队接力里的小队也算：按原样打）
        sh.shoot(t for t in dict.fromkeys(first) if t not in bad and not sh.has(t))
    full_one(ev, [quest], roster, 5, rng_seed=rng_seed, budget=budget, prior=prior, exclude=bad,
             starts=[t for t in first if len(t) == 5])
    kills = [t for t in book.teams() if book.seconds(t) is not None and t not in bad]
    if kills:                                              # 一队打得死：再多找几轮最快的，直接给一队的方案
        full_one(ev, [quest], roster, 5, rng_seed=rng_seed + 1, cores=2, patience=3, top_repl=3, repl_rounds=2, budget=budget,
                 prior=prior, exclude=bad, starts=sorted(kills, key=lambda t: book.seconds(t))[:5])
        kills = [t for t in book.teams() if book.seconds(t) is not None and t not in bad]
        fastest = min(kills, key=lambda t: (book.seconds(t), t))
        return _final(book, book.plan([fastest]), budget, k, bad)
    tried_special = False
    for _round in range(20):                               # 一队打不死：一轮一轮找三队分法
        if budget.done():
            break
        m = _gp_damage(book, roster, enumerate_all=True)
        vals = {t: book.damage(t) for t in book.teams() if t not in bad}
        cands = list(vals)
        if m is not None:
            gp, cb = m
            pred, _sd = cb.predict(gp), None
            order = np.argsort(-pred)[:6000]
            _mu, sd = gp.predict(cb.idx[order], var=True)
            for i, s_ in zip(order, sd):
                t = cb.team(int(i))
                if t not in vals and t not in bad:
                    vals[t] = float(pred[i] + KAPPA * s_)
                    cands.append(t)
        plans = best_plans(book, cands, k, TOP_PLANS, values=vals)
        if k > 2:
            plans += best_plans(book, cands, 2, 3, values=vals)
        need = [t for plan, _v in plans for t in plan if not sh.has(t)]
        if not tried_special and m is not None:
            need += _special(book, roster, m, rng)
            tried_special = True
        need = [t for t in dict.fromkeys(need) if t not in bad and not sh.has(t)]
        if not need:
            break
        sh.shoot(need)
    plan = _local_search(book, roster, _choose(book, [t for t in book.teams() if t not in bad], k), sh, budget, bad)
    if plan is not None and plan.relay_kill and k > 2:      # 接力能打死：再找两队的分法、围着它局部搜索，一起比总时间
        two = _choose(book, [t for t in book.teams() if t not in bad], 2)
        if two is not None and len(two.teams) == 2:
            two = _local_search(book, roster, two, sh, budget, bad)
        if two is not None and two.key() < plan.key():
            plan = two
    if plan is not None and not plan.kill and not budget.done():   # 打不死：自动核对
        _check_all(book, roster, plan, sh, bad)
        plan = _choose(book, [t for t in book.teams() if t not in bad], k)
    return _final(book, plan, budget, k, bad)


def _choose(book: BossBook, teams: list[tuple], k: int) -> Plan | None:
    """在打过的队里挑方案：一队打死的取最快的；再用分支定界挑 2～k 队互不重叠的分法（每种队数各取前几种），按三档比。"""
    if not teams:
        return None
    kills = [t for t in teams if book.seconds(t) is not None]
    cands: list[Plan] = []
    if kills:
        cands.append(book.plan([min(kills, key=lambda t: (book.seconds(t), t))]))
    best1 = max(teams, key=lambda t: (book.damage(t), t))
    cands.append(book.plan([best1]))
    for kk in range(2, k + 1):
        for plan, _v in best_plans(book, teams, kk, TOP_PLANS):
            cands.append(book.plan(plan))
    return min(cands, key=lambda p: p.key())


def _special(book: BossBook, roster: Sequence[int], model: tuple[TeamGP, _Combos], rng: random.Random) -> list[tuple]:
    """第一次专门试的两种「轴佬式」分法：分刀（把最强队的 1～2 人拆出去当第二队的核心）、每队一个保命核心。"""
    gp, _cb = model
    teams = book.teams()
    if not teams:
        return []
    best = max(teams, key=lambda t: (book.damage(t), t))
    out: list[tuple] = []
    rest = [u for u in roster if u not in best]

    def complete(core: list[int], pool_: list[int], n: int = 2) -> list[tuple]:
        need = 5 - len(core)
        if need <= 0 or len(pool_) < need:
            return [norm(core)] if need <= 0 else []
        cands = [norm(core + list(c)) for c in itertools.combinations(pool_, need)][:4000]
        if not cands:
            return []
        pr = _gp_pred(gp, cands)[0]
        return [cands[i] for i in np.argsort(-pr)[:n]]

    for split in [list(c) for n in (1, 2) for c in itertools.combinations(best, n)]:   # 分刀：15 种拆法
        keep = [u for u in best if u not in split]
        out += complete(keep, rest, 2)
        out += complete(split, [u for u in rest if u not in keep], 2)
    if len(teams) >= 20:                                    # 保命核心：活满抬升超过 0.1 的前 4 人各带一队
        rate = sum(book.survived(t) for t in teams) / len(teams)
        if 0 < rate < 0.9:
            lift = {}
            for u in roster:
                a = [book.survived(t) for t in teams if u in t]
                b = [book.survived(t) for t in teams if u not in t]
                if a and b:
                    lift[u] = sum(a) / len(a) - sum(b) / len(b)
            cores = [u for u in sorted(lift, key=lambda u: -lift[u]) if lift[u] > 0.1][:4]
            if len(cores) >= 2:
                for c in cores:
                    out += complete([c], [u for u in roster if u not in cores], 2)
    return out


def _local_search(book: BossBook, roster: Sequence[int], plan: Plan | None, sh: Shooter, budget: Budget, bad: set) -> Plan | None:
    """前面最好的分法做局部搜索：两队之间换一个人、换上一个没用到的人、三队各转一个人；按模型预测的合计取前 16 种、按乐观合计再取 8 种真打，
    走真实结果最好的那一步，没有变好就停（最多 40 轮）。"""
    if plan is None or len(plan.teams) < 2:
        return plan
    for _r in range(40):
        if budget.done():
            break
        teams = [list(t) for t in plan.teams]
        used = {u for t in teams for u in t}
        unused = [u for u in roster if u not in used]
        moves: list[list[tuple]] = []
        for i, j in itertools.combinations(range(len(teams)), 2):
            for a in teams[i]:
                for b in teams[j]:
                    ti = norm([x for x in teams[i] if x != a] + [b])
                    tj = norm([x for x in teams[j] if x != b] + [a])
                    moves.append([ti if x == i else tj if x == j else norm(teams[x]) for x in range(len(teams))])
        for i in range(len(teams)):
            for a in teams[i]:
                for c in unused:
                    moves.append([norm([x for x in teams[i] if x != a] + [c]) if x == i else norm(teams[x]) for x in range(len(teams))])
        if len(teams) == 3:
            for a in teams[0]:
                for b in teams[1]:
                    for c in teams[2]:
                        moves.append([norm([x for x in teams[0] if x != a] + [c]), norm([x for x in teams[1] if x != b] + [a]),
                                      norm([x for x in teams[2] if x != c] + [b])])
        moves = [mv for mv in moves if not any(t in bad for t in mv)]
        m = _gp_damage(book, roster)
        if m is None or not moves:
            break
        gp, _cb = m
        rs = set(roster)
        new = sorted({t for mv in moves for t in mv if len(t) == 5 and not sh.has(t) and set(t) <= rs})
        mu: dict[tuple, float] = {}
        op: dict[tuple, float] = {}
        if new:
            a, sd = _gp_pred(gp, new, var=True)
            for t, x, y in zip(new, a, sd):
                mu[t], op[t] = float(x), float(x + KAPPA * y)

        def guess(mv: list[tuple], table: dict[tuple, float]) -> float:
            return sum(book.damage(t) if sh.has(t) else table.get(t, 0.0) for t in mv)

        pick = sorted(moves, key=lambda mv: -guess(mv, mu))[:16]
        seen = {tuple(mv) for mv in pick}
        pick += [mv for mv in sorted(moves, key=lambda mv: -guess(mv, op)) if tuple(mv) not in seen][:8]
        sh.shoot(t for mv in pick for t in mv if not sh.has(t))
        better = min((book.plan(mv) for mv in pick), key=lambda p: p.key(), default=None)
        if better is None or not better.key() < plan.key():
            break
        plan = better
    return plan


def _check_all(book: BossBook, roster: Sequence[int], plan: Plan, sh: Shooter, bad: set) -> None:
    """打不死时自动核对：名单 ≤ 16 人就全部组合再打一遍；更多时在「最好分法用到的人 + 其余最有用的人」凑满 16 人里全部组合，
    再拿剩下的人逐个替换（多打 0.1% 血以上才换）。"""
    if len(roster) <= CHECK_ALL:
        sub = list(roster)
    else:
        used = [u for t in plan.teams for u in t]
        useful: dict[int, list[float]] = {}
        for t in book.teams():
            for u in t:
                useful.setdefault(u, []).append(book.damage(t))
        rest = sorted((u for u in roster if u not in used), key=lambda u: -(sum(useful.get(u, [0])) / max(1, len(useful.get(u, [])))))
        sub = (used + rest)[:CHECK_ALL]
    sh.shoot(t for t in (norm(c) for c in itertools.combinations(sorted(sub), 5)) if t not in bad)
    others = [u for u in roster if u not in sub]
    if others:
        best = _choose(book, [t for t in book.teams() if t not in bad], len(plan.teams))
        if best is not None:
            for t in best.teams:
                sh.shoot(r for r in replacements(t, roster) if r not in bad)


def _final(book: BossBook, plan: Plan | None, budget: Budget, k: int = 3, bad: set | None = None) -> Plan | None:
    """接力打得死、队数又没用满时，从打过的队里挑没上场的人组成的最强队补在后面当后备（用时不变、余量更大）；
    然后方案里的队补齐 5 个种子（用来报胜率和成绩；挑方案用的还是第一个种子）。"""
    if plan is None:
        return None
    while plan.relay_kill and len(plan.teams) < k:
        used = {u for t in plan.teams for u in t}
        spare = [t for t in book.teams() if not (set(t) & used) and (bad is None or t not in bad) and book.damage(t) > 0]
        if not spare:
            break
        more = book.plan(list(plan.teams) + [max(spare, key=lambda t: (book.damage(t), t))])
        if not more.key() < plan.key():
            break
        plan = more
    if budget.deadline is None or time.time() < budget.deadline:
        book.ev.run(book.ev.need(plan.teams, [book.quest], SEEDS), None)
    return plan


def verify(book: BossBook, teams: Iterable[tuple], budget: Budget) -> None:
    """把当前决策预算优先用在决定队数的种子上。"""
    pending = [(t, book.quest, seed) for t in dict.fromkeys(teams) for seed in SEEDS
               if not (o := book.outcome(t, seed)) or not o.ok]
    if pending and not budget.done():
        book.ev.run(pending, budget.deadline)


def verified_plan(book: BossBook, plan: Plan | None, roster: Sequence[int], k: int, exclude: Iterable[tuple]) -> Plan | None:
    """挑每个种子都有证据的最少队数。接力沿用满血独立伤害和安全余量。"""
    available, bad = set(roster), set(exclude)
    teams = [t for t in book.teams() if t not in bad and set(t) <= available and all(
        (o := book.outcome(t, seed)) is not None and o.ok for seed in SEEDS)]
    one = [t for t in teams if all((book.seconds(t, seed) or 0.0) > 0.0 for seed in SEEDS)]
    if one:
        return book.plan([min(one, key=lambda t: (max(book.seconds(t, seed) for seed in SEEDS), t))])
    if k < 2 or not teams:
        return None
    damages = {t: tuple(book.damage(t, seed) for seed in SEEDS) for t in teams}
    hp = book.hp()
    if not hp:
        return None
    # 先看原搜索选出的队，再枚举已复核的强队，保留跨种子互补的组合。
    head = tuple(t for t in (plan.teams if plan else ()) if t in damages)
    ranked = sorted(teams, key=lambda t: (-min(damages[t]), -sum(damages[t]), t))[:24]
    sizes = [(t, set(t)) for t in dict.fromkeys((*head, *ranked))]
    for n in range(2, min(3, k) + 1):
        need = need_hp(hp, n)
        for group in itertools.combinations(sizes, n):
            if len(set().union(*(units for _, units in group))) != sum(len(units) for _, units in group):
                continue
            lineups = [t for t, _ in group]
            if all(sum(d) >= need for d in zip(*(damages[t] for t in lineups))):
                return book.plan(lineups)
    return None


# ---------------------------------------------------------------- 快速判断
def quick_boss(ev: Evaluator, quest: int, roster: Sequence[int], budget: Budget, prior: dict[int, float], *, k: int = 3,
               openings: Iterable[tuple] = (), rng_seed: int = 0, exclude: Iterable[tuple] = (), final_boss: bool = False) -> Plan | None:
    """时间按 50% / 25% / 12% 分给第一、二、三队，剩下的做修补（两队打死、跨队换人）；一队能打死就不再组别的队。"""
    roster = sorted(set(int(u) for u in roster))
    bad = {norm(t) for t in exclude}
    book = BossBook(ev, quest)
    sh = Shooter(ev, [quest], budget)
    if not roster:
        return None
    first_share = (SHARES_BIG if len(roster) >= BIG_ROSTER else SHARES)[0]
    quick_one(ev, [quest], roster, 5, budget.part(first_share), prior, openings=openings, rng_seed=rng_seed, exclude=bad, finals=0, settle=False)
    kills = [t for t in book.teams() if book.seconds(t) is not None and t not in bad]
    if kills and final_boss:
        for team in sorted(kills, key=lambda t: (book.seconds(t), t))[:3]:
            verify(book, [team], budget.part(0.35))
            if all(book.seconds(team, seed) is not None for seed in SEEDS):
                return book.plan([team])
    elif kills:                                            # 一队打得死：不给第二、三队留时间，剩下的全用来找更快的
        if not budget.done():
            quick_one(ev, [quest], roster, 5, budget, prior, openings=openings, rng_seed=rng_seed + 7, exclude=bad, finals=0, settle=False)
            kills = [t for t in book.teams() if book.seconds(t) is not None and t not in bad]
        return _final(book, book.plan([min(kills, key=lambda t: (book.seconds(t), t))]), budget, k, bad)
    if len(roster) < SMALL_ROSTER:                         # 先验最好的 4 个人各自单独一队也试一下
        sh.shoot(norm([u]) for u in sorted(roster, key=lambda u: -prior.get(u, -1.0))[:4])
    if SPLIT and len(roster) >= BIG_ROSTER and not budget.done():
        sh.shoot([t for t in _split_quick(book, roster, prior) if t not in bad])
    used: set[int] = set()
    first = max((t for t in book.teams() if t not in bad), key=lambda t: (book.damage(t), t), default=None)
    if first:
        used |= set(first)
    shares = SHARES_BIG if len(roster) >= BIG_ROSTER else SHARES
    for i, share_ in enumerate(shares[1:k], start=1):
        rest = [u for u in roster if u not in used]
        if len(rest) == 0 or budget.done():
            break
        left = sum(shares[i:k]) + (1 - sum(shares))
        ops = _warm(book, roster, rest, prior) if WARM and len(roster) >= WARM_MIN and len(rest) >= 5 else []
        quick_one(ev, [quest], rest, min(5, len(rest)), budget.part(share_ / max(left, 1e-9)), prior, openings=ops, rng_seed=rng_seed + i,
                  exclude=bad, finals=0, settle=False)
        nxt = max((t for t in book.teams() if set(t) <= set(rest) and t not in bad), key=lambda t: (book.damage(t), t), default=None)
        if nxt:
            used |= set(nxt)
    plan = _choose(book, [t for t in book.teams() if t not in bad], k)
    plan = _patch(book, roster, plan, sh, budget, prior, bad)
    if LEFTOVER:
        plan = _leftover(ev, quest, book, roster, plan, sh, budget, prior, bad, k, rng_seed)
    return plan if final_boss else _final(book, plan, budget, k, bad)


def _split_quick(book: BossBook, roster: Sequence[int], prior: dict[int, float]) -> list[tuple]:
    """快速判断用的「分刀」：最强队拆出 1～2 人（15 种拆法），留下的人和拆出去的人各自在 SPLIT_FOCUS 个重点人里补满 5 人，
    按高斯过程预测的伤害各取最好的一支；全部候选再按预测取前 SPLIT_N 支。（完整方法的 _special 在全部剩下的人里补，大名单太慢。）"""
    m = _gp_damage(book, roster)
    teams = book.teams()
    if m is None or not teams:
        return []
    gp, _cb = m
    best_t = max(teams, key=lambda t: (book.damage(t), t))
    if len(best_t) < 5:
        return []
    seen: dict[int, float] = {}
    for t in teams:
        d = book.damage(t)
        for u in t:
            seen[u] = max(seen.get(u, -1.0), d)
    rest = [u for u in roster if u not in best_t]
    by_seen = sorted(rest, key=lambda u: (-seen.get(u, -1.0), u))[: (SPLIT_FOCUS * 2) // 3]
    focus = by_seen + [u for u in sorted(rest, key=lambda u: (-prior.get(u, -1.0), u)) if u not in by_seen][: SPLIT_FOCUS - len(by_seen)]
    out: list[tuple] = []
    for n in (1, 2):
        for split in itertools.combinations(best_t, n):
            keep = [u for u in best_t if u not in split]
            for core in (keep, list(split)):
                need = 5 - len(core)
                cands = [norm(list(core) + list(c)) for c in itertools.combinations(focus, need)]
                if cands:
                    pr = _gp_pred(gp, cands)[0]
                    out.append(cands[int(np.argmax(pr))])
    out = [t for t in dict.fromkeys(out) if t != best_t]
    if not out:
        return []
    pr = _gp_pred(gp, out)[0]
    return [out[i] for i in np.argsort(-pr)[:SPLIT_N]]


def _warm(book: BossBook, roster: Sequence[int], rest: Sequence[int], prior: dict[int, float]) -> list[tuple]:
    """第二、三队的热启动：拿到现在打过的全部 5 人队（大多含第一队的人）拟合高斯过程，在剩下的人里挑 WARM_FOCUS 个重点人
    （三分之二按「打过的队里含他的最好伤害」、其余按先验），列全部 5 人组合，按预测伤害取前 WARM_N 支。数据不够时返回空的。"""
    m = _gp_damage(book, roster)
    if m is None:
        return []
    gp, _cb = m
    best: dict[int, float] = {}
    for t in book.teams():
        d = book.damage(t)
        for u in t:
            best[u] = max(best.get(u, -1.0), d)
    rest = sorted(set(int(u) for u in rest))
    by_seen = sorted(rest, key=lambda u: (-best.get(u, -1.0), u))[: (WARM_FOCUS * 2) // 3]
    by_prior = [u for u in sorted(rest, key=lambda u: (-prior.get(u, -1.0), u)) if u not in by_seen]
    focus = sorted(by_seen + by_prior[: WARM_FOCUS - len(by_seen)])
    if len(focus) < 5:
        return []
    cands = [tuple(c) for c in itertools.combinations(focus, 5)]
    pr = _gp_pred(gp, cands)[0]
    return [cands[i] for i in np.argsort(-pr)[:WARM_N]]


def _leftover(ev: Evaluator, quest: int, book: BossBook, roster: Sequence[int], plan: Plan | None, sh: Shooter, budget: Budget,
              prior: dict[int, float], bad: set, k: int, rng_seed: int) -> Plan | None:
    """修补的邻域打完了、时限还没到（名单小的时候常见）：一轮里轮流给第一队（整个名单）、第二队（第一队以外的人）、
    第三队（前两队以外的人）的位置再找队，各用剩下时间的一部分；找完重新挑分法、再修补。时间用完、或者一轮下来一支新队都没打就停。"""
    for r in range(LEFTOVER_ROUNDS):
        if budget.done() or plan is None:
            break
        before = len(book.teams())
        groups = [list(roster)]
        used: set[int] = set()
        for t in plan.teams[: k - 1]:
            used |= set(t)
            rest = [u for u in roster if u not in used]
            if rest:
                groups.append(rest)
        for i, g in enumerate(groups):
            if budget.done():
                break
            ops = _warm(book, roster, g, prior) if WARM and i > 0 and len(roster) >= WARM_MIN and len(g) >= 5 else []
            quick_one(ev, [quest], g, min(5, len(g)), budget.part(1.0 / (len(groups) - i + 1)), prior, openings=ops,
                      rng_seed=rng_seed + 101 + 7 * r + i, exclude=bad, finals=0, settle=False)
        if len(book.teams()) == before:
            break
        new = _choose(book, [t for t in book.teams() if t not in bad], k)
        if new is not None and new.key() < plan.key():            # 只换更好的（分支定界有节点上限，不能让它把原来的方案丢了）
            plan = new
        plan = _patch(book, roster, plan, sh, budget, prior, bad)
    return plan


def _patch(book: BossBook, roster: Sequence[int], plan: Plan | None, sh: Shooter, budget: Budget, prior: dict[int, float],
           bad: set) -> Plan | None:
    """修补：围着现在的方案换人，按高斯过程预测的收益一批一批打。两队单独伤害合计到血量 85% 以上时以两队合计为目标；
    名单 ≥ 25 人、第一队打不死时，把另外两队的人和先验最好的 5 个没上场的人逐个换进最强那队（跨队换人）。"""
    if plan is None:
        return plan
    cross_left = CROSS_SCAN[1] if len(roster) >= CROSS_SCAN[0] else 0
    cross_budget = budget.part(CROSS_SCAN[2]) if cross_left else None
    while not budget.done():
        hp = book.hp() or 1.0
        teams = list(plan.teams)
        two = len(teams) >= 2 and (book.damage(teams[0]) + book.damage(teams[1])) >= TWO_KILL[0] * hp
        focus = teams[:2] if two else teams
        used = {u for t in teams for u in t}
        unused = [u for u in roster if u not in used]
        moves: list[list[tuple]] = []
        for i, t in enumerate(focus):
            for a in t:
                for c in unused:
                    moves.append([norm([x for x in t if x != a] + [c]) if j == i else teams[j] for j in range(len(teams))])
        if len(focus) >= 2:
            for a in focus[0]:
                for b in focus[1]:
                    moves.append([norm([x for x in focus[0] if x != a] + [b]), norm([x for x in focus[1] if x != b] + [a])] + teams[2:])
        if cross_left and cross_budget is not None and not cross_budget.done():
            outsiders = [u for t in teams[1:] for u in t] + sorted(unused, key=lambda u: -prior.get(u, -1.0))[:CROSS_SCAN[3]]
            for a in teams[0]:
                for c in outsiders:
                    moves.append([norm([x for x in teams[0] if x != a] + [c])] + [norm([x for x in t if x != c]) for t in teams[1:]])
            cross_left -= 1
        m = _gp_damage(book, roster)
        cands: list[tuple] = []
        for mv in moves:
            for t in mv:
                if len(t) == 5 and not sh.has(t) and t not in bad:
                    cands.append(t)
        cands = list(dict.fromkeys(cands))
        if not cands:
            break
        if m is not None:
            gp, _cb = m
            rs = set(roster)
            ok = [t for t in cands if set(t) <= rs]
            if ok:
                pr = _gp_pred(gp, ok)[0]
                cands = [ok[i] for i in np.argsort(-pr)]
        sh.shoot(cands[:24])
        new = _choose(book, [t for t in book.teams() if t not in bad], len(teams))
        if new is None or not new.key() < plan.key():
            if len(cands) <= 24:
                break
        else:
            plan = new
    return plan

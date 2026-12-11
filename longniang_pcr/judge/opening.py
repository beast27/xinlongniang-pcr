"""开局（《黎明界迷宫：各功能怎么判断》「开局」一节）：选哪个公会、从公会成员里挑哪 3 人开局。

口径是玩家定的（2026-12-01）：3 人打第 1 层全部 36 场普通战斗，比平均用时；输了的场按「90 秒 + 30 秒 × 剩余血量比例」算。
能开局的人（规则 2.2）：公会成员里去掉公主版和双人 / 三人角色（18xxxx）、公主庆典限定角色（菈比莉斯塔、克莉丝提娜、矛依未、似似花）。
开局遗物一定带；阿尔法强化解锁了第 31 个节点时再带这个公会的追加遗物；「拉比林斯权能」是菈比莉斯塔开局就加入（3 人 + 她）。
按人数生效的遗物按开局的这几个人算（模拟请求里「招到的全部角色」就是这一组人）。
这里不算任何战斗数值，只比模拟程序给的结果。
"""
from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

import numpy as np

from longniang_pcr.judge.onet import S0, Budget, unit_model_fit
from longniang_pcr.judge.search import Evaluator, QuestInfo, Situation, share
from longniang_pcr.sim import request as R

START_COINS = 5000
PF_LIMITED = (106801, 107101, 106101, 107001)      # 开局不能选的公主庆典限定角色
GUILD_EXTRA_JOIN = {40005: 106801}                 # 拿着「拉比林斯权能」出发：菈比莉斯塔开局就加入
ALPHA_EXTRA_RELIC = 31                             # 阿尔法强化第 31 个节点：开局多带一件遗物（公会的追加遗物）
LOSS_BASE, LOSS_LEFT, MISSING = 90.0, 30.0, 120.0
SCREEN_ALL = 12                                    # 完整方法比 10 个公会时：先用 12 场（每 3 场取 1 场）筛
SCREEN_TOP = 25                                    # 筛完前 25 组打满 36 场
QUICK_SCREEN_SHARE = 0.55                          # 快速判断：粗筛最多用这么多时间
QUICK_FIRST_BALANCED, QUICK_FIRST_PRIOR = 40, 8
QUICK_SCREEN_BATTLES = 2                           # 粗筛只打「最有代表性」的前 2 场
QUICK_ADD = 24                                     # 之后每轮补 24 组预测最好的
QUICK_MIX = 0.5                                    # 排先后：筛选成绩和在线模型各占一半
FINAL_MIN, FINAL_MAX = 2, 6                        # 决赛组数 F
STEP_BATTLES = (4, 8)                              # 逐轮淘汰：留 4F 组各加 4 场，留 2F 组再各加 8 场，最后 F 组打满


# ---------------------------------------------------------------- 谁能开局、带什么
def guild_members(gd: Any, guild: Any) -> list[int]:
    """开局能挑的公会成员：游戏公会表里的成员，去掉公主庆典（fes）角色（游戏自己的表；用户 2026-12-03：开局没有 fes 角色）。"""
    fes = fes_of(gd)
    out = []
    for u in getattr(guild, "members", ()) or ():
        if u not in gd.npc or u in fes:
            continue
        out.append(int(u))
    return sorted(set(out))


def fes_of(gd: Any) -> frozenset[int]:
    """公主庆典（fes）角色（gamedata.fes_units；假的资料没有这个方法时按旧规则：4 个限定角色 + 18 开头的）。"""
    f = getattr(gd, "fes_units", None)
    if callable(f):
        return f()
    return frozenset(set(PF_LIMITED) | {u for u in getattr(gd, "units", {}) if u // 10000 == 18})


def opening_extra(gd: Any, guild: Any) -> list[int]:
    u = GUILD_EXTRA_JOIN.get(int(getattr(guild, "start_relic", 0) or 0))
    return [u] if u and u in gd.npc else []


def opening_relics(guild: Any, acc: Any, add: bool | None = None) -> list[int]:
    """add：None = 看阿尔法强化第 31 个节点；True / False = 强制带 / 不带追加遗物。"""
    rel = [guild.start_relic] if guild.start_relic else []
    has = ALPHA_EXTRA_RELIC in (getattr(acc, "alpha_nodes", None) or []) if add is None else add
    if has and guild.add_relic:
        rel.append(guild.add_relic)
    return rel


def open_seconds(o: Any, info: QuestInfo, top: float) -> float:
    if o is None or not o.ok:
        return MISSING
    if o.result == R.RESULT_WIN:
        return round(o.seconds, 2)
    return round(LOSS_BASE + LOSS_LEFT * (1.0 - share(o, info, top)), 2)


def normals_of(gd: Any, difficulty: int) -> list[int]:
    return [q.id for q in gd.quests_for("normal", 1, difficulty)]


# ---------------------------------------------------------------- 打几组、记账
class Bench:
    """一个公会的开局评估：每组 = 三人组合（加上自动加入的人），只打第一个种子。场数按「一组打一场」记进预算。"""

    def __init__(self, sim: Any, acc: Any, gd: Any, guild: Any, difficulty: int, quests: Sequence[int], budget: Budget | None = None,
                 add: bool | None = None, members: Sequence[int] | None = None, coins: int = START_COINS):
        self.gd, self.guild = gd, guild
        self.members = list(members) if members is not None else guild_members(gd, guild)
        self.extra = opening_extra(gd, guild)
        self.quests = list(quests)
        self.infos = {q: QuestInfo(q, gd.quests[q].kind == "boss", sum(e.hp for e in gd.quests[q].enemies)) for q in self.quests}
        self.relics = opening_relics(guild, acc, add)
        sit = Situation.of(sorted(set(self.members) | set(self.extra)), self.relics, coins, difficulty)
        self.ev = Evaluator(sim, acc, sit, self.infos, chunk=96, owned_for=lambda t: tuple(t))
        self.budget = budget or Budget()

    def team(self, trio: Iterable[int]) -> tuple:
        return tuple(sorted(set(int(u) for u in trio) | set(self.extra)))

    def trios(self) -> list[tuple]:
        m = self.members
        if len(m) >= 3:
            return [tuple(c) for c in itertools.combinations(m, 3)]
        return [tuple(m)] if m else []

    def shoot(self, trios: Iterable[tuple], quests: Iterable[int]) -> int:
        jobs = self.ev.need([self.team(t) for t in trios], list(quests), S0)
        if not jobs:
            return 0
        t0 = time.time()
        self.ev.run(jobs, self.budget.deadline)
        self.budget.charge(len(jobs), time.time() - t0)
        return len(jobs)

    def seconds(self, trio: tuple, q: int) -> float | None:
        o = self.ev.memo.get((self.team(trio), q, S0[0]))
        return None if o is None or not o.ok else open_seconds(o, self.infos[q], self.ev.top.get(q, 0.0))

    def avg(self, trio: tuple, quests: Sequence[int]) -> float | None:
        vals = [self.seconds(trio, q) for q in quests]
        if not vals or any(v is None for v in vals):
            return None
        return sum(vals) / len(vals)

    def row(self, trio: tuple, quests: Sequence[int] | None = None) -> dict[str, Any]:
        qs = list(quests or self.quests)
        per = [self.seconds(trio, q) for q in qs]
        got = [v for v in per if v is not None]
        wins = sum(1 for q in qs if (o := self.ev.memo.get((self.team(trio), q, S0[0]))) is not None and o.ok and o.result == R.RESULT_WIN)
        return {"team": list(trio), "with": list(self.extra), "avg": round(sum(got) / len(got), 3) if got else None,
                "slowest": max(got) if got else None, "wins": wins, "battles": len(got)}


    def probe(self, trio: tuple, quests: Sequence[int], deadline: float) -> dict[str, Any]:
        """零结果后只补验这一支三人队，不重跑整个粗筛，也不把错误回包算成败局。"""
        team = self.team(trio)
        jobs = [(team, q, S0[0]) for q in quests
                if not ((out := self.ev.memo.get((team, q, S0[0]))) and out.ok)]
        self.ev.run(jobs, deadline)
        return self.row(trio, quests)


# ---------------------------------------------------------------- 完整方法
def full_guild(bench: Bench, stop: Callable[[], bool] | None = None, screen: int | None = None, top: int = SCREEN_TOP) -> list[dict[str, Any]]:
    """一个公会：所有三人组合 × 第 1 层全部普通战斗全部模拟（screen 给了时先用每 3 场取 1 场筛，前 top 组再打满）。按平均用时排。"""
    trios = bench.trios()
    if screen:
        qs = bench.quests[::max(1, len(bench.quests) // screen)][:screen]
        bench.shoot(trios, qs)
        trios = sorted(trios, key=lambda t: (bench.avg(t, qs) or MISSING, t))[:top]
    bench.shoot(trios, bench.quests)
    rows = [bench.row(t) for t in trios]
    return sorted(rows, key=lambda r: (r["avg"] if r["avg"] is not None else MISSING, r["team"]))


def full_all(sim: Any, acc: Any, gd: Any, difficulty: int, exact: bool = False, add: bool | None = None) -> list[dict[str, Any]]:
    """10 个公会一起比：每个公会先用 12 场把全部组合筛一遍，前 25 组再打满 36 场（exact 时全部打满）。公会按最好那组排，每个给前 3 组。"""
    quests = normals_of(gd, difficulty)
    out = []
    for g in sorted(gd.guilds.values(), key=lambda g: int(g.id)):
        bench = Bench(sim, acc, gd, g, difficulty, quests, add=add)
        if not bench.members:
            continue
        rows = full_guild(bench, screen=None if exact else SCREEN_ALL)
        out.append({"guild": g.name, "guild_id": int(g.id), "relics": bench.relics, "extra": bench.extra, "top": rows[:3],
                    "trios": len(bench.trios()), "sims": bench.ev.sims})
    return sorted(out, key=lambda x: (x["top"][0]["avg"] if x["top"] and x["top"][0]["avg"] is not None else MISSING, x["guild_id"]))


# ---------------------------------------------------------------- 快速判断
def balanced_trios(members: Sequence[int], count: int, rng: random.Random) -> list[tuple]:
    out: list[tuple] = []
    seen: set = set()
    guard = 0
    while len(out) < count and guard < 50:
        guard += 1
        order = list(members)
        rng.shuffle(order)
        for i in range(0, len(order) - 2, 3):
            t = tuple(sorted(order[i:i + 3]))
            if t not in seen:
                seen.add(t)
                out.append(t)
            if len(out) >= count:
                break
    return out


def quick_order(datasets: Sequence[dict[str, Any]], quests: Sequence[int], n: int | None = None) -> list[int]:
    """「最有代表性」的场次顺序：每一步加一场，让「已选这几场的平均用时」和「全部场的平均用时」的秩相关（各份数据平均）最高。
    datasets：开局完整数据（每份有 quests 和 rows[team, per_quest]）。"""
    quests = list(quests)
    mats = []
    for d in datasets:
        qs = list(d.get("quests") or [])
        pos = [qs.index(q) for q in quests if q in qs]
        if len(pos) != len(quests):
            continue
        per = np.array([[r["per_quest"][p] for p in pos] for r in d.get("rows", []) if len(r.get("per_quest", [])) == len(qs)])
        if per.shape[0] >= 5:
            mats.append(per)
    if not mats:
        return quests[::3] + [q for i, q in enumerate(quests) if i % 3]

    def rank(x: np.ndarray) -> np.ndarray:
        r = np.empty(len(x))
        r[np.argsort(x, kind="stable")] = np.arange(len(x))
        return r

    full = [rank(m.mean(axis=1)) for m in mats]
    chosen: list[int] = []
    left = list(range(len(quests)))
    while left and (n is None or len(chosen) < n):
        best, bv = None, -9.0
        for j in left:
            cols = chosen + [j]
            v = 0.0
            for m, fr in zip(mats, full):
                part = rank(m[:, cols].mean(axis=1))
                v += float(np.corrcoef(part, fr)[0, 1]) if part.std() > 0 else 0.0
            if v > bv:
                best, bv = j, v
        chosen.append(best)
        left.remove(best)
    return [quests[j] for j in chosen] + [quests[j] for j in left]


@dataclass
class QuickResult:
    rows: list[dict[str, Any]]
    screened: int = 0
    finals: int = 0
    final_battles: int = 0
    battles: int = 0
    notes: list[str] = field(default_factory=list)


def quick_guild(bench: Bench, budget: Budget, prior: dict[int, float], order: Sequence[int] | None = None, rng_seed: int = 0) -> QuickResult:
    """快速判断（要先定公会）：粗筛（最多 55% 的时间，前 2 场）→ 在线模型补组合 → 筛选成绩和模型各占一半排先后 →
    逐轮淘汰（留 4F 组各加 4 场、留 2F 组再各加 8 场、最后 F 组打满）。预算按场数或时间。"""
    rng = random.Random(rng_seed)
    t_start = time.time()
    bench.budget = budget
    trios = bench.trios()
    if not trios:
        return QuickResult([])
    qs = [q for q in (order or []) if q in bench.quests] + [q for q in bench.quests if q not in (order or [])]
    if len(trios) == 1:
        bench.shoot(trios, qs)
        return QuickResult([bench.row(trios[0])], 1, 1, len(qs), bench.ev.sims)
    screen_qs = qs[:QUICK_SCREEN_BATTLES]
    screen_b = budget.part(QUICK_SCREEN_SHARE)
    bench.budget = screen_b
    first = balanced_trios(bench.members, QUICK_FIRST_BALANCED, rng)
    by_prior = sorted(trios, key=lambda t: (-sum(prior.get(u, -1.0) for u in t), t))[:QUICK_FIRST_PRIOR]
    first = list(dict.fromkeys(first + by_prior))
    bench.shoot(first, screen_qs)
    done = {t for t in first}

    def screened() -> list[tuple[tuple, float]]:
        out = []
        for t in done:
            a = bench.avg(t, screen_qs)
            if a is not None:
                out.append((bench.team(t), -math.log(max(a, 1.0))))
        return out

    val: dict[int, float] = {}
    while len(done) < len(trios) and not screen_b.done():
        rows = screened()
        _b, val = unit_model_fit(rows, prior, bench.members + bench.extra)
        rest = [t for t in trios if t not in done]
        rest.sort(key=lambda t: (-sum(val.get(u, 0.0) for u in t), t))
        add = rest[:QUICK_ADD]
        bench.shoot(add, screen_qs)
        done |= set(add)
    rows = screened()
    b0, val = unit_model_fit(rows, prior, bench.members + bench.extra)
    bench.budget = budget
    scr = {t: -math.log(max(bench.avg(t, screen_qs) or MISSING, 1.0)) for t in done}

    def mixed(t: tuple) -> float:
        m = b0 + sum(val.get(u, 0.0) for u in bench.team(t))
        return QUICK_MIX * scr[t] + (1 - QUICK_MIX) * m if t in scr else m

    ranked = sorted(trios, key=lambda t: (-mixed(t), t))
    n_left = len(qs) - QUICK_SCREEN_BATTLES
    cost = lambda F: 4 * F * STEP_BATTLES[0] + 2 * F * STEP_BATTLES[1] + F * max(0, n_left - sum(STEP_BATTLES))
    room = budget.room()
    if room is None and budget.deadline is not None:          # 按时间：用粗筛阶段的速度估还能打多少场
        per = (time.time() - t_start) / max(1, bench.ev.sims)
        room = int(max(0.0, budget.deadline - time.time()) / max(per, 1e-5))
    F = FINAL_MAX if room is None else max(FINAL_MIN, min(FINAL_MAX, room // max(1, cost(1))))
    stages = [(4 * F, qs[:QUICK_SCREEN_BATTLES + STEP_BATTLES[0]]), (2 * F, qs[:QUICK_SCREEN_BATTLES + sum(STEP_BATTLES)]), (F, qs)]
    pool_ = ranked[:4 * F]
    last_qs = screen_qs
    for keep, use in stages:
        pool_ = pool_[:keep]
        if budget.done():
            break
        bench.shoot(pool_, use)
        if any(bench.avg(t, use) is None for t in pool_):        # 时间不够：停在这一段，按共同打过的场比
            break
        last_qs = use
        pool_ = sorted(pool_, key=lambda t: (bench.avg(t, use), t))
    common = [q for q in last_qs if all(bench.seconds(t, q) is not None for t in pool_)]
    pool_ = sorted(pool_, key=lambda t: (bench.avg(t, common) if common else -mixed(t), t))
    rows = [bench.row(t) for t in pool_[:3]]
    for r, t in zip(rows, pool_[:3]):
        r["compared_on"] = len(common)
    return QuickResult(rows, len(done), len(pool_), len(common), bench.ev.sims,
                       [f"筛了 {len(done)} / {len(trios)} 组，最后 {len(pool_)} 组比了 {len(common)} 场"])

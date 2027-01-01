"""选择题（《黎明界迷宫：各功能怎么判断》「选遗物」「选人」「招募印记」「事件」几节）：共用一个框架。

要看的关：首领 + 这一层的极难（第 1～3 层看三层首领，第 4～5 层看最终首领；极难从这一层随机取 3 场）。
基准队：每个要看的关各找一支最好的单队。每个选项值多少 = 带上它以后比基准队好多少（平滑分之差），
综合分 = 首领的平均提升 + 0.5 × 极难的平均提升（每只首领的权重 1 / 首领数，每场极难 0.5 / 极难数）。
这里不算任何战斗数值，只比模拟程序给的结果。
"""
from __future__ import annotations

import itertools
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from longniang_pcr.judge.onet import S0, Budget, Shooter, full_one, norm, quick_one, replacements
from longniang_pcr.judge.search import SEEDS, Evaluator, QuestInfo, Situation, value

FULL_SEEDS = SEEDS[:3]             # 完整方法量选项用 3 个种子（快速判断用第一个）
BASE_ALL = 300                     # 基准队：组合不超过这么多就全打
RELIC_SWAP = 6                     # 选遗物（完整方法）：候选不超过这么多件时还要换人
QUICK_UNITS = 8                    # 选人（快速判断）：只留先验差前 8 名
SWAP_TEAMS = 8                     # 选遗物（快速判断）：每关准备至多 8 支「换过的队」
TIE = 0.01                         # 两项差不到这么多算一样


def _decisive(values: Sequence[float], factor: float = 2.0) -> bool:
    """分数已经分得开：第一名领先第二名超过 factor × TIE，不用再花预算细算。"""
    if len(values) < 2:
        return True
    top = sorted(values, reverse=True)
    return top[0] - top[1] > factor * TIE
MARK_ORDER = "base"                # 调参用：印记池里先模拟谁按 base 基准队的先验（默认）/ order 选人的先验
UNIT_TWO_STAGE = False             # 调参用（已否决）：选人先把候选都插进主首领基准队最弱的位置打 1 场，按多打的排出前 4 个再细评
RELIC_CLIMB = False                # 调参用（已否决）：选遗物每件各自带着爬山（单人替换），而不是大家打同一批队


@dataclass
class Target:
    quest: int
    weight: float
    info: QuestInfo
    team: tuple = ()
    base: float = 0.0
    weak: list[int] = field(default_factory=list)          # 基准队里伤害最低的人（从低到高）
    others: list[tuple] = field(default_factory=list)      # 搜索里打得好的别的队（换队轮用）
    top: float = 0.0                                       # 这一关见过的最高伤害（输了时算打掉比例的分母）
    weak_known: bool = True                                # 模拟结果里有每人的伤害（没有时「弱位」认不出，换人就每个位置都换）


class Ctx:
    """一道选择题的现场：账号、这一局此刻的名单 / 遗物 / 金币、要看的关和权重、模拟接入。"""

    def __init__(self, sim: Any, account: Any, sit: Situation, targets: list[tuple[int, float, QuestInfo]], prior: Callable[[int], dict[int, float]],
                 seeds: tuple = FULL_SEEDS, order_prior: Callable[[int], dict[int, float]] | None = None):
        """prior：找基准队、印记池里先模拟谁用的先验（单人分 + 0.5 × 强队常客）；order_prior：选人给候选排先后用的（单人分 + 1 × 强队常客）。"""
        self.sim, self.account, self.sit, self.seeds = sim, account, sit, seeds
        self.targets = [Target(q, w, info) for q, w, info in targets]
        self.prior = prior                                    # 关卡 → {角色: 先验分}
        self.order_prior = order_prior or prior
        self.sims = 0

    def ev(self, sit: Situation, t: Target) -> Evaluator:
        return Evaluator(self.sim, self.account, sit, {t.quest: t.info}, chunk=96)

    def run(self, sit: Situation, jobs: list[tuple[Target, tuple]], seeds: tuple,
            stop: Callable[[], bool] | None = None, deadline: float | None = None) -> dict[tuple[int, tuple], float]:
        """在这个局面下打这些（关, 队），每支队按 seeds 打，返回（关, 队）→ 平均的平滑分。同一关的一起发。"""
        out: dict[tuple[int, tuple], float] = {}
        for t in self.targets:
            if (stop is not None and stop()) or (deadline is not None and time.time() >= deadline):
                break
            teams = list(dict.fromkeys(tm for tg, tm in jobs if tg is t and tm))
            if not teams:
                continue
            ev = self.ev(sit, t)
            ev.halt = stop
            ev.top[t.quest] = t.top
            ev.run(ev.need(teams, [t.quest], seeds), deadline)
            self.sims += ev.sims
            for tm in teams:
                results = [ev.memo.get((tm, t.quest, s)) for s in seeds]
                if all(o is not None and o.ok for o in results):
                    out[(t.quest, tm)] = sum(value(o, t.info, t.top) for o in results) / len(results)
        return out


def targets_for(gd: Any, area: int, difficulty: int, boss: int | None, rng: Any, n_ext: int = 3, n_boss: int | None = None) -> list[tuple[int, float, QuestInfo]]:
    """要看的关：首领（指定了就那一只，不知道就这一层会出现的几只；n_boss 限只看前几只）+ 这一层的极难随机 n_ext 场。"""
    def info(q: int) -> QuestInfo:
        return QuestInfo(q, gd.quests[q].kind == "boss", sum(e.hp for e in gd.quests[q].enemies))
    bosses = [boss] if boss else [q.id for q in gd.quests_for("boss", 3 if area <= 3 else 5, difficulty)]
    if n_boss is not None:
        bosses = bosses[:n_boss]
    exts: list[int] = []
    for a in (area, min(5, area + 1), 5, 4, 3, 2, 1):
        qs = [q.id for q in gd.quests_for("extreme", a, difficulty)]
        if qs:
            exts = sorted(rng.sample(qs, min(n_ext, len(qs))))
            break
    out = [(q, 1.0 / len(bosses), info(q)) for q in bosses]
    out += [(q, 0.5 / len(exts), info(q)) for q in exts]
    return out


# ---------------------------------------------------------------- 基准队
def find_bases(ctx: Ctx, quick: Budget | None, rng_seed: int = 0) -> None:
    """每个要看的关各找一支最好的单队。完整方法：组合不超过 300 就全打，否则一队搜索（少几轮）+ 一轮单人替换；
    快速判断：一队搜索，首领的时间权重是极难的 2 倍。基准队里按这一场每人打出的伤害记下「弱位」。"""
    total_w = sum(2.0 if t.info.boss else 1.0 for t in ctx.targets) or 1.0
    for i, t in enumerate(ctx.targets):
        part = None
        if quick is not None:
            w = (2.0 if t.info.boss else 1.0) / total_w
            left = sum((2.0 if x.info.boss else 1.0) for x in ctx.targets[i:]) / total_w
            part = quick.part(w / max(left, 1e-9))
        find_base(ctx, i, part, rng_seed)


def find_base(ctx: Ctx, i: int, quick: Budget | None, rng_seed: int = 0, openings: Sequence[tuple] = ()) -> None:
    """第 i 个要看的关找基准队（find_bases 里的一关；道中提前算印记时一关一关找，被打断了能接着找）。quick = 这一关能用的时间。"""
    roster = list(ctx.sit.roster)
    if not roster:
        return
    size = min(5, len(roster))
    t = ctx.targets[i]
    ev = ctx.ev(ctx.sit, t)
    prior = ctx.prior(t.quest)
    if quick is None:
        if math.comb(len(roster), size) <= BASE_ALL:
            sh = Shooter(ev, [t.quest], Budget())
            sh.shoot(norm(c) for c in itertools.combinations(roster, size))
        else:
            sh = full_one(ev, [t.quest], roster, size, rng_seed=rng_seed + i, cores=1, patience=2, prior=prior)
    else:
        ev.halt = quick.stop
        sh, _f = quick_one(ev, [t.quest], roster, size, quick, prior, rng_seed=rng_seed + i, finals=0, openings=openings)
    ranked = sh.ranked()
    ctx.sims += ev.sims
    if ranked:
        t.team, t.base = ranked[0]
        t.others = [tm for tm, _v in ranked[1:SWAP_TEAMS + 1]]
        t.top = ev.top.get(t.quest, 0.0)
        o = ev.memo.get((t.team, t.quest, S0[0]))
        if o is not None and o.ok and o.players and o.player_damage:
            dmg = dict(zip(o.players, o.player_damage))
            t.weak, t.weak_known = sorted(t.team, key=lambda u: (dmg.get(u, 0), u)), True
        else:
            t.weak, t.weak_known = list(t.team), False
        if ctx.seeds != S0 and quick is None:                # 完整方法：基准分也按 3 个种子
            got = ctx.run(ctx.sit, [(t, t.team)], ctx.seeds)
            t.base = got.get((t.quest, t.team), t.base)


def swap_in(team: tuple, weak: list[int], u: int, n: int = 2) -> list[tuple]:
    """把 u 换进队里伤害最低的 n 个位置（名单不到 5 人时直接加进去）。"""
    if u in team:
        return [team]
    if len(team) < 5:
        return [norm(list(team) + [u])]
    return [norm([x for x in team if x != w] + [u]) for w in weak[:n]]


def combine(ctx: Ctx, gains: dict[int, float]) -> float:
    return sum(t.weight * gains.get(t.quest, 0.0) for t in ctx.targets)


# ---------------------------------------------------------------- 选遗物
def relic_values(ctx: Ctx, relics: Sequence[int], quick: Budget | None, table: dict[int, float] | None = None) -> list[float]:
    """每件候选的综合分。完整方法：基准队带上这件再打一遍；候选 ≤ 6 件时还把名单里其他人逐个换进基准队（每个位置）带着它各打一次，取最好的。
    快速判断：每件候选带上基准队打一遍，剩下的时间做换队轮（每关第 i 支换过的队带上每一件都打一遍，一轮做完才算）。遗物的提升可以是负的。"""
    seeds = ctx.seeds if quick is None else S0
    best: dict[tuple[int, int], float] = {}

    def measure(r: int, plan: list[tuple[Target, tuple]]) -> bool:
        sit = ctx.sit.plus_relic(r)
        got = ctx.run(sit, plan, seeds, stop=quick.stop, deadline=quick.deadline) if quick is not None else ctx.run(sit, plan, seeds)
        for (q, _tm), v in got.items():
            best[(r, q)] = max(best.get((r, q), -9.0), v)
        # 空批/部分回包不能作为「遥遥领先」的依据。
        return bool(plan) and all((t.quest, tm) in got for t, tm in plan)

    complete = True
    for r in relics:                                       # 第一轮：每件都带上基准队打一遍（快速判断也一定做完）
        t0 = time.time()
        complete = measure(r, [(t, t.team) for t in ctx.targets if t.team]) and complete
        if quick is not None:
            quick.charge(len(ctx.targets), time.time() - t0)

    def collect() -> list[float]:
        vals = [round(combine(ctx, {t.quest: best.get((r, t.quest), t.base) - t.base for t in ctx.targets if t.team}), 5)
                for r in relics]
        if table:                                          # 并列时按单件价值表排（不加进综合分）
            vals = [v + 1e-6 * table.get(r, 0.0) for v, r in zip(vals, relics)]
        return vals

    early = collect()
    if quick is not None and complete and _decisive(early, 3.0):        # 第一轮就拉开了：后面的爬山/换队轮省了
        return early
    if quick is not None and RELIC_CLIMB:                  # 每件各自带着爬山
        for r in relics:
            sit = ctx.sit.plus_relic(r)
            for t in ctx.targets:
                if not t.team or quick.done():
                    continue
                ev = ctx.ev(sit, t)
                ev.top[t.quest] = t.top
                sh, _f = quick_one(ev, [t.quest], list(ctx.sit.roster), len(t.team), quick.part(1.0 / max(1, len(relics) * len(ctx.targets))),
                                   ctx.prior(t.quest), openings=[t.team], finals=0, settle=False)
                ctx.sims += ev.sims
                for tm, v in sh.ranked()[:1]:
                    best[(r, t.quest)] = max(best.get((r, t.quest), -9.0), v)
    elif quick is None and len(relics) <= RELIC_SWAP:
        for r in relics:
            plan = [(t, tm) for t in ctx.targets if t.team for tm in replacements(t.team, ctx.sit.roster)]
            measure(r, plan)
    elif quick is not None:
        swaps: dict[int, list[tuple]] = {}
        for t in ctx.targets:
            if not t.team:
                continue
            prior = ctx.prior(t.quest)
            outs = sorted((u for u in ctx.sit.roster if u not in t.team), key=lambda u: -prior.get(u, -1.0))[:3]
            mine = [tm for w in t.weak[:2] for tm in (norm([x for x in t.team if x != w] + [u]) for u in outs)]
            mixed = []
            for a, b in itertools.zip_longest(t.others, mine):
                for x in (a, b):
                    if x and x not in mixed and x != t.team:
                        mixed.append(x)
            swaps[t.quest] = mixed[:SWAP_TEAMS]
        for i in range(SWAP_TEAMS):
            if quick.done():
                break
            plan_t = [(t, swaps[t.quest][i]) for t in ctx.targets if t.team and i < len(swaps.get(t.quest, []))]
            if not plan_t:
                break
            t0 = time.time()
            for r in relics:
                complete = measure(r, plan_t) and complete
            quick.charge(len(plan_t) * len(relics), time.time() - t0)
            if complete and _decisive(collect(), 2.0):                  # 这一轮以后已经分得开：不再做换队轮
                break
    return collect()


# ---------------------------------------------------------------- 选人 / 印记：池里每个人值多少
def person_gains(ctx: Ctx, people: Sequence[int], quick: Budget | None, positions: int = 2, order: Sequence[int] | None = None,
                 batch: int = 8, deadline: float | None = None) -> dict[int, dict[int, float]]:
    """每个人在每关的提升：换进基准队最弱的 positions 个位置各打一次，取好的；进不了最好的队就是 0（不算负的）。
    快速判断按 order 的先后一批一批打，时间到就停（第一批一定做）；没打到的人不在结果里。"""
    seeds = ctx.seeds if quick is None else S0
    stop = quick.stop if quick is not None else None
    people = list(order if order is not None else people)
    out: dict[int, dict[int, float]] = {}
    for i in range(0, len(people), batch if quick is not None else max(1, len(people))):
        if quick is not None and i > 0 and quick.done():
            break
        chunk = people[i:i + (batch if quick is not None else len(people))]
        t0 = time.time()
        for u in chunk:
            if (stop is not None and stop()) or (deadline is not None and time.time() >= deadline):
                break
            sit = ctx.sit.plus_units([u])
            plan = [(t, tm) for t in ctx.targets if t.team for tm in swap_in(t.team, t.weak, u, positions if t.weak_known else 5)]
            got = ctx.run(sit, plan, seeds, stop, deadline) if deadline is not None else ctx.run(sit, plan, seeds, stop)
            if (stop is not None and stop()) or (deadline is not None and not got and time.time() >= deadline):
                break
            g: dict[int, float] = {}
            for (q, _tm), v in got.items():
                tg = next(x for x in ctx.targets if x.quest == q)
                g[q] = max(g.get(q, 0.0), v - tg.base)
            out[u] = {q: max(0.0, v) for q, v in g.items()}
        if quick is not None:
            quick.charge(len(chunk) * len(ctx.targets) * positions, time.time() - t0)
    return out


def prior_gap(ctx: Ctx, u: int, order: bool = False) -> float:
    """先验差：他的先验分减去基准队里先验最低的人，各关按权重加起来（只算正的）。order：用选人排先后的先验。"""
    tot = 0.0
    for t in ctx.targets:
        p = (ctx.order_prior if order else ctx.prior)(t.quest)
        low = min((p.get(x, -1.0) for x in t.team), default=-1.0)
        tot += t.weight * max(0.0, p.get(u, -1.0) - low)
    return tot


def unit_values(ctx: Ctx, cands: Sequence[int], quick: Budget | None) -> list[float]:
    """选人：完整方法每个候选都量；快速判断按先验差只留前 8 名，一批一批量，没量到的记 0、量出来一样时按先验差排。"""
    if quick is None:
        g = person_gains(ctx, cands, None)
        return [round(combine(ctx, g.get(u, {})), 5) for u in cands]
    order = sorted(cands, key=lambda u: -prior_gap(ctx, u, True))[:QUICK_UNITS]
    if UNIT_TWO_STAGE:
        main = next((t for t in ctx.targets if t.info.boss and t.team), None)
        if main is not None:
            screen: dict[int, float] = {}
            pool_ = sorted(cands, key=lambda u: -prior_gap(ctx, u, True))[:32]
            for u in pool_:
                got = ctx.run(ctx.sit.plus_units([u]), [(main, tm) for tm in swap_in(main.team, main.weak, u, 1)], S0)
                screen[u] = max(got.values(), default=0.0) - main.base
            quick.charge(len(pool_), 0.0)
            order = sorted(pool_, key=lambda u: -screen.get(u, -9.0))[:4]
    g = person_gains(ctx, cands, quick, order=order)
    return [round(combine(ctx, g[u]), 5) + 1e-6 * prior_gap(ctx, u, True) if u in g else 1e-7 * prior_gap(ctx, u, True) for u in cands]


@dataclass(frozen=True)
class MarkSpec:
    pick: str                          # select / random
    count: int
    pool: tuple[int, ...]              # 池里的人（已经在名单里的不算）
    name: str = ""


def mark_value(ctx: Ctx, spec: MarkSpec, gains: dict[int, dict[int, float]]) -> float:
    """选择 ×1 = 池里最好的人；×2 = 先挑最好的，再挑「和他一起补得最多」的第二个（每关取两人里大的）；
    随机 ×1 = 池里所有人的平均；×2 = 池里所有两人组合的平均（每关取两人里大的）。"""
    pool_ = [u for u in spec.pool if u in gains]
    if not pool_:
        return 0.0

    def one(u: int) -> float:
        return combine(ctx, gains[u])

    def two(u: int, v: int) -> float:
        return combine(ctx, {t.quest: max(gains[u].get(t.quest, 0.0), gains[v].get(t.quest, 0.0)) for t in ctx.targets})

    if spec.pick == "select":
        best = max(pool_, key=lambda u: (one(u), -u))
        if spec.count >= 2 and len(pool_) >= 2:
            return max(two(best, v) for v in pool_ if v != best)
        return one(best)
    if spec.count >= 2 and len(pool_) >= 2:
        pairs = list(itertools.combinations(pool_, 2))
        return sum(two(u, v) for u, v in pairs) / len(pairs)
    return sum(one(u) for u in pool_) / len(pool_)


def mark_values(ctx: Ctx, specs: Sequence[MarkSpec], quick: Budget | None) -> list[float]:
    """印记：涉及的池里每个人量一遍（完整方法每人两个弱位；快速判断各池轮流挑人、每人只换进最弱的一个位置，时间到就停），
    没量到的人用「提升 ≈ α × 先验差」估（α 用这一关量到的人拟合，最多不超过量到的最大提升），再按规则合成每个印记的价值。
    并列时：同一个池的选择印记排在随机印记前面，再按先验估的价值排。"""
    people = sorted({u for s in specs for u in s.pool})
    if quick is None:
        gains = person_gains(ctx, people, None)
    else:
        gains = fill_gains(ctx, people, person_gains(ctx, people, quick, positions=1, order=mark_order(ctx, specs)))
    return specs_values(ctx, specs, gains)


def mark_order(ctx: Ctx, specs: Sequence[MarkSpec]) -> list[int]:
    """快速判断先量谁：每个池按先验差从高到低排，几个池轮流各挑一个（同一个人只量一次）。"""
    lists = [sorted(s.pool, key=lambda u: -prior_gap(ctx, u, MARK_ORDER == "order")) for s in specs]
    order: list[int] = []
    seen: set[int] = set()
    for row in itertools.zip_longest(*lists):
        for u in row:
            if u is not None and u not in seen:
                seen.add(u)
                order.append(u)
    return order


def fill_gains(ctx: Ctx, people: Sequence[int], gains: dict[int, dict[int, float]]) -> dict[int, dict[int, float]]:
    """没量到的人用「提升 ≈ α × 先验差」估（α 用这一关量到的人拟合，最多不超过量到的最大提升）。量到的照量的。"""
    est: dict[int, dict[int, float]] = {}
    for t in ctx.targets:
        p = ctx.prior(t.quest)
        low = min((p.get(x, -1.0) for x in t.team), default=-1.0)
        gap = {u: max(0.0, p.get(u, -1.0) - low) for u in set(people) | set(gains)}
        num = sum(gap[u] * gains[u].get(t.quest, 0.0) for u in gains)
        den = sum(gap[u] ** 2 for u in gains)
        alpha = num / den if den > 0 else 0.0
        cap = max((gains[u].get(t.quest, 0.0) for u in gains), default=0.0)
        for u in people:
            if u not in gains:
                est.setdefault(u, {})[t.quest] = min(cap, alpha * gap[u])
    return {**est, **gains}


def specs_values(ctx: Ctx, specs: Sequence[MarkSpec], gains: dict[int, dict[int, float]]) -> list[float]:
    """按每人的提升合成每个印记的价值（mark_value）；并列时同一个池的选择印记排在随机印记前面。"""
    return [round(mark_value(ctx, s, gains), 6) + (1e-6 if s.pick == "select" else 0.0) for s in specs]


class MarkRun:
    """道中提前算连结印记（2026-12-05 你要的）：几个印记一起量。量法和 mark_values 的快速判断一样——先每关找基准队，
    再按 mark_order 一批一批把人换进基准队最弱的位置，没量到的按先验差估——只是拆成能停、能接着算的几段：
    后台算到一半被当场要答的题打断，或者人已经走到印记页面了，都从停下的地方接着算，算过的不重算。"""

    def __init__(self, ctx: Ctx, specs: Sequence[MarkSpec], rng_seed: int = 0, batch: int = 8,
                 starts: dict[int, tuple] | None = None):
        self.ctx, self.specs, self.rng_seed, self.batch = ctx, list(specs), rng_seed, batch
        self.starts = starts or {}
        self.people = sorted({u for s in self.specs for u in s.pool})
        self.next_base = 0                         # 下一个要找基准队的关
        self.order: list[int] | None = None        # 基准队都找好以后排：先量谁
        self.pos = 0                               # order 里量到第几个
        self.gains: dict[int, dict[int, float]] = {}
        self.base_seconds = 0.0                    # 找基准队实际用了多久
        self.seconds = 0.0                         # 一共实际算了多久（让开的时间不算）

    @property
    def bases_done(self) -> bool:
        return self.next_base >= len(self.ctx.targets)

    @property
    def done(self) -> bool:
        return self.bases_done and self.order is not None and self.pos >= len(self.order)

    def focus(self, specs: Sequence[MarkSpec]) -> None:
        """只剩这几个印记要比了（到了印记页面，给的是五个里的三个）：还没量的人里只量这几个池的，别的池不再量（按先验差估）。"""
        keep = {u for s in specs for u in s.pool}
        if self.order is not None:
            self.order = self.order[:self.pos] + [u for u in self.order[self.pos:] if u in keep]

    def step(self, interrupted: Callable[[], bool], base_seconds: float, total_seconds: float, deadline: float | None = None) -> None:
        """接着算，直到算完、interrupted()（被打断：这一关 / 这一批下次接着算）、一共算够 total_seconds，或者到了 deadline。
        base_seconds：找基准队一共用多久，按首领 2、极难 1 的比例分给每一关（和 find_bases 的快速判断一样）。"""
        targets = self.ctx.targets
        weights = [2.0 if t.info.boss else 1.0 for t in targets]

        def out_of_time() -> bool:
            return self.seconds >= total_seconds or (deadline is not None and time.time() >= deadline)

        while not self.bases_done:
            if interrupted() or out_of_time():
                return
            i = self.next_base
            share = max(0.2, (base_seconds - self.base_seconds) * weights[i] / (sum(weights[i:]) or 1.0))
            end = time.time() + share if deadline is None else min(time.time() + share, deadline)
            t0 = time.time()
            find_base(self.ctx, i, Budget(deadline=end, stop=interrupted), self.rng_seed, self.starts.get(targets[i].quest, ()))
            spent = time.time() - t0
            self.base_seconds += spent
            self.seconds += spent
            if interrupted():
                return                             # 这一关下次重找（模拟过的有缓存，重找很快）
            self.next_base += 1
        if self.order is None:
            self.order = mark_order(self.ctx, self.specs)
        while self.pos < len(self.order):
            if interrupted() or out_of_time():
                return
            chunk = self.order[self.pos:self.pos + self.batch]
            t0 = time.time()
            end = t0 + max(0.0, total_seconds - self.seconds)
            if deadline is not None:
                end = min(end, deadline)
            got = person_gains(self.ctx, chunk, Budget(stop=interrupted),
                               positions=1, order=chunk, batch=self.batch, deadline=end)
            self.seconds += time.time() - t0
            self.gains.update(got)
            self.pos += len(got)

    def values(self, specs: Sequence[MarkSpec] | None = None) -> list[float]:
        """每个印记现在值多少（量到的人照量的，没量到的按先验差估）。specs 不给 = 全部。"""
        return specs_values(self.ctx, list(specs) if specs is not None else self.specs, fill_gains(self.ctx, self.people, self.gains))

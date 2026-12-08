"""商店怎么买分数最高：按期望算（2026-12-06 用户：「考虑刷新的钱，每次要确保买的分数最高」「按期望算」）。只有计算，不碰画面。

一件商品值多少分：遗物 400（几星都一样）、随机印记 200（多一名角色）；「选择印记」不买（买了要进一个没见过的选人页面）。
一家店能更新两次，第一次 300、第二次 600（不打折）。更新以后货架上是什么是随机的，按排查包里统计的比例算（见 STAR_P）：
  平常的店：第一排三件遗物，每件 ★1 / ★2 / ★3 的比例 55% / 33% / 12%（排查包 69 件）；第二排三个印记：
           最后一个区域是 1 个选择印记 + 2 个随机印记，前面的区域是 3 个随机印记（排查包 27 批货，没有例外）。
  卖 ★4 遗物的店（货架上有 ★4）：★3 + 五件 ★4 + 1 个选择印记 + 2 个随机印记（排查包 4 次都是这样）。
价格 = 平常的价 × 这家店的价格系数（咲恋救济院打 87 折、墨丘利财团贵三分之一，从货架上读到的价算出来，见 price_factor）。

算法：手里的钱从 0 到现在这么多，一格 10 金币，倒着算：
  离店时剩下的钱值多少分 F：最后一个区域 0（带不走）；前面的区域 = 这些钱带到后面几个区域的商店里能换多少分：
    每过一个区域多挣 INCOME_PER_AREA，每个区域有 SHOP_P 的把握路上有店（没有就接着带着走），区域 4 的店按卖 ★4 的那种算，
    后面每一家店都用同一套算法（见 future_value）。
  更新过两次以后，到了一批新货、手里有 c：买哪几件（每种几件）都试一遍，「买到的分 + 剩下的钱值的分」最大的那个，对所有可能的货架求平均 → G2(c)；
  更新过一次以后：买完以后还能选「离店」或者「花 600 再更新」，取大的 → G1(c)；没更新过的同理（花 300）。
  眼前这一批货是看得见的：买哪几件都试一遍，每种买法后面接「离店 / 更新」里大的那个，挑期望最高的。
这样「刷新了赌两个遗物，赌不到也能买刷新后剩下的角色」和「不刷更好」都是算出来的，不是写死的规则。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from itertools import product
from typing import Sequence

import numpy as np

from longniang_pcr.maze.shoprules import BASE, POINTS, REFRESH_COSTS
from longniang_pcr.maze.score import score

STEP = 10
STAR_P = {1: 0.55, 2: 0.33, 3: 0.12}
INCOME_PER_AREA = 4700       # 按样本中一局五个区域的总金币收入估算
SHOP_P = 0.85                # 后面每个区域的路线上有一家店的把握（排查包里打完的几局，区域 3、4、5 都进了店）
TRAP_AREA = 4                # 这个区域的店是卖 ★4 遗物的那种（排查包 4 次都是）
NEG = -1e18


@dataclass(frozen=True)
class Goods:
    """货架上一种能买的东西（同样价格、同样分值的算一种）。"""
    kind: str
    stars: int
    price: int
    points: int

    @property
    def rate(self) -> float:
        return self.price / self.points

    def label(self) -> str:
        return f"{'★' * self.stars}遗物" if self.kind == "relic" else "随机印记"


def price_factor(items: Sequence[Sequence]) -> float:
    """这家店的价是平常的几倍（咲恋救济院 0.87、墨丘利财团 1.33、平常 1.0）：读到的价 ÷ 平常的价，取最多商品一致的那个比例；
    认不出就当 1.0。items = [(种类, 星数, 系列, 职能, 价格, 状态), …]。"""
    ratios = []
    for kind, stars, _series, _role, price, _state in items:
        base = BASE.get((kind, stars if kind == "relic" else None))
        if base and price and 0.6 <= price / base <= 1.6:
            ratios.append(price / base)
    if not ratios:
        return 1.0
    best = max(ratios, key=lambda r: (sum(1 for x in ratios if abs(x - r) <= 0.015), -abs(r - 1.0)))
    return 1.0 if abs(best - 1.0) <= 0.015 else round(best, 4)


def price_of(kind: str, stars: int | None, f: float) -> int:
    base = BASE[(kind, stars if kind == "relic" else None)]
    return int(round(base * f))


def goods_of(items: Sequence[Sequence], skip: Sequence[tuple] = ()) -> list[Goods]:
    """货架上能买的：遗物（星数认得出来）、随机印记；价格读得出来；「已售罄」、选择印记、skip 里的（核对金额没对上）不算。"""
    out = []
    for kind, stars, series, role, price, state in items:
        if state not in ("buy", "poor") or not price or kind not in POINTS:
            continue
        if kind == "relic" and not stars:
            continue
        if (kind, stars, series, role, price) in skip:
            continue
        out.append(Goods(kind, int(stars) if kind == "relic" else 0, int(price), POINTS[kind]))
    return out


def is_trap(items: Sequence[Sequence]) -> bool:
    return any(it[0] == "relic" and it[1] == 4 for it in items)


def refresh_shelves(trap: bool, area: int, f: float) -> list[tuple[float, list[Goods]]]:
    """更新以后可能出的货架（能买的那几件）和各自的概率。"""
    rnd = Goods("random", 0, price_of("random", None, f), 200)
    n_random = 2 if (trap or area >= 5) else 3
    if trap:
        relics = [Goods("relic", 3, price_of("relic", 3, f), 400)] + [Goods("relic", 4, price_of("relic", 4, f), 400)] * 5
        return [(1.0, relics + [rnd] * n_random)]
    out: dict[tuple[int, ...], float] = {}
    for combo in product(STAR_P, repeat=3):
        key = tuple(sorted(combo))
        p = 1.0
        for s in combo:
            p *= STAR_P[s]
        out[key] = out.get(key, 0.0) + p
    return [(p, [Goods("relic", s, price_of("relic", s, f), 400) for s in key] + [rnd] * n_random) for key, p in out.items()]


def _combos(goods: Sequence[Goods]) -> list[tuple[int, int, tuple[tuple[Goods, int], ...]]]:
    """每种买几件的所有买法：[(花多少, 得几分, ((那种东西, 买几件), …)), …]。"""
    kinds: dict[Goods, int] = {}
    for g in goods:
        kinds[g] = kinds.get(g, 0) + 1
    keys = list(kinds)
    out = []
    for counts in product(*[range(kinds[k] + 1) for k in keys]):
        cost = sum(k.price * n for k, n in zip(keys, counts))
        pts = sum(k.points * n for k, n in zip(keys, counts))
        out.append((cost, pts, tuple((k, n) for k, n in zip(keys, counts) if n)))
    return out


def _best(goods: Sequence[Goods], H: np.ndarray) -> np.ndarray:
    """手里有 c（一格 STEP）时，这一批货买得最好能得的「分 + 剩下的钱值的分」。H 是剩下的钱值的分。"""
    n = len(H)
    out = np.full(n, NEG)
    for cost, pts, _which in _combos(goods):
        shift = -(-cost // STEP)                     # 价格不是整十的（6499）按多花一点算，不会算成买得起其实买不起
        if shift >= n:
            continue
        cand = np.full(n, NEG)
        cand[shift:] = pts + H[:n - shift]
        np.maximum(out, cand, out=out)
    return out


def _shifted(G: np.ndarray, cost: int) -> np.ndarray:
    """花 cost 更新以后接着按 G 算：c 不够更新的是 NEG。"""
    n = len(G)
    k = -(-cost // STEP)
    out = np.full(n, NEG)
    if k < n:
        out[k:] = G[:n - k]
    return out


@dataclass
class Choice:
    act: str                                  # "buy" / "refresh" / "leave"
    goods: Goods | None = None                # 买哪种
    plan: list[tuple[Goods, int]] = field(default_factory=list)   # 这一批货里打算买的全部
    value: float = 0.0                        # 这样做的期望（这家店往后的分 + 离店时剩的钱值的分）
    why: str = ""


def _fit(a: np.ndarray, n: int) -> np.ndarray:
    return a[:n] if len(a) >= n else np.concatenate([a, np.full(n - len(a), a[-1] if len(a) else 0.0)])


def future_value(area: int, f: float, coins: int, income: int = INCOME_PER_AREA, shop_p: float = SHOP_P) -> np.ndarray:
    """从区域 area 的商店出来、手里剩 c（0～coins，一格 STEP）：后面几个区域的商店里还能换多少分（期望）。最后一个区域全是 0。
    W[a](x) = 到了区域 a 手里有 x 的期望 = shop_p × 这一家逛得最好（离店时剩的钱接着按 W[a+1](· + income) 算）+ (1 - shop_p) × W[a+1](x + income)。"""
    n = max(1, int(coins) // STEP + 2)
    if area >= 5:
        return np.zeros(n)
    k = -(-income // STEP)
    W_next = np.zeros(n + (5 - area) * k + 2)                    # W[6] = 0
    for a in range(5, area, -1):
        m = n + (a - area) * k + 2
        F_a = _fit(W_next[k:], m)
        shop = _fit(Planner(m * STEP, f, area=a, trap=a == TRAP_AREA, F=F_a).fresh_value(), m)
        W_next = shop_p * shop + (1.0 - shop_p) * F_a
    return _fit(W_next[k:], n)


class Planner:
    """一家店一个：进店的时候建，算好 F、G1、G2；之后每一步 decide。"""

    def __init__(self, coins: int, f: float = 1.0, area: int = 5, trap: bool = False, F: np.ndarray | None = None,
                 shelves: list[tuple[float, list[Goods]]] | None = None, refresh_costs: Sequence[int] | None = None):
        """F：离店时剩的钱值多少分（不给 = 按区域算，见 future_value）。shelves / refresh_costs：自测用，换掉「更新以后出什么」和更新的价。"""
        self.f, self.area, self.trap = f, area, trap
        self.last = area >= 5
        self.costs = tuple(refresh_costs) if refresh_costs is not None else REFRESH_COSTS
        self.shelves = shelves if shelves is not None else refresh_shelves(trap, area, f)
        self.n = max(1, int(coins) // STEP + 2)
        self.F = _fit(F, self.n) if F is not None else future_value(area, f, int(coins))
        self.G = {}                                     # G[r]：更新过 r 次以后、到了一批新货时的期望
        H = self.F
        for r in range(len(self.costs), 0, -1):
            G = np.zeros(self.n)
            for p, goods in self.shelves:
                G += p * _best(goods, H)
            self.G[r] = G
            H = np.maximum(self.F, _shifted(G, self.costs[r - 1]))
        self.H = {}                                     # H[r]：更新过 r 次、买完这一批以后剩 c 的期望（离店或者接着更新，取大的）
        for r in range(len(self.costs) + 1):
            self.H[r] = np.maximum(self.F, _shifted(self.G[r + 1], self.costs[r])) if r < len(self.costs) else self.F

    def fresh_value(self) -> np.ndarray:
        """一家还没更新过的店、货架随机：手里有 c 时的期望（用来算前面区域留钱值多少）。"""
        out = np.zeros(self.n)
        for p, goods in self.shelves:
            out += p * _best(goods, self.H[0])
        return out

    def _cont(self, refreshes: int, can_refresh: bool, cost: int | None) -> np.ndarray:
        if not can_refresh or refreshes >= len(self.costs):
            return self.F
        if cost is None or cost == self.costs[refreshes]:
            return self.H[refreshes]
        return np.maximum(self.F, _shifted(self.G[refreshes + 1], cost))

    def _at(self, H: np.ndarray, c: int) -> float:
        i = c // STEP
        if i < 0:
            return NEG
        return float(H[min(i, len(H) - 1)])

    def decide(self, goods: Sequence[Goods], coins: int, refreshes: int = 0, can_refresh: bool = True,
               refresh_cost: int | None = None) -> Choice:
        """眼前这批货（全部看过了）、手里 coins、这家店已经更新过几次：下一步做什么。"""
        H = self._cont(refreshes, can_refresh, refresh_cost)
        best: tuple[float, int, int, tuple] | None = None
        for cost, pts, which in _combos(goods):
            if cost > coins:
                continue
            val = pts + self._at(H, coins - cost)
            key = (round(val, 6), pts, -cost)            # 期望一样高时：眼前拿到手的分多的（不去赌），再一样就少花钱的
            if best is None or key > best[0]:
                best = (key, val, pts, which)
        assert best is not None
        _key, val, pts, which = best
        plan = sorted(which, key=lambda kn: (kn[0].rate, kn[0].price))
        if plan:
            g = plan[0][0]
            left = coins - sum(k.price * n for k, n in plan)
            tail = self._tail(left, refreshes, can_refresh, refresh_cost)
            what = "、".join(f"{k.label()}×{n}" for k, n in plan)
            return Choice("buy", g, list(plan), val, f"按期望：这批买 {what}（{pts} 分），剩 {left:,}{tail}；先买{g.label()}（每 1 分 {g.rate:.1f} 金币）")
        stay = self._at(self.F, coins)
        cost = refresh_cost if refresh_cost is not None else (self.costs[refreshes] if refreshes < len(self.costs) else None)
        if can_refresh and cost is not None and coins >= cost and refreshes < len(self.costs):
            go = self._at(self._shifted_g(refreshes, cost), coins)
            if go > stay + 1e-6:
                return Choice("refresh", None, [], go, f"按期望：花 {cost} 更新（更新后期望 {go - self._at(self.F, coins - cost):.0f} 分，"
                                                       f"比不更新多 {go - stay:.0f} 分）")
        if self.last:
            return Choice("leave", None, [], stay, "按期望：剩下的不值得买，也不值得更新" if goods else "按期望：没有要买的了，更新也不划算")
        return Choice("leave", None, [], stay, f"按期望：剩下的不如把 {coins:,} 金币留到后面的商店")

    def _shifted_g(self, refreshes: int, cost: int) -> np.ndarray:
        return _shifted(self.G[refreshes + 1], cost)

    def target_shadow(self, goods: Sequence[Goods], coins: int, refreshes: int, can_refresh: bool,
                      need: int, difficulty: int) -> dict:
        """最后一家店的达标机会。刷新后的存货使用现有货架概率。"""
        points = {"relic": score(0, 0, 0, 1, 0, 0, 0, difficulty),
                  "random": score(0, 0, 1, 0, 0, 0, 0, difficulty)}

        def branches(shelf, money, gap, r):
            for cost, _pts, plan in _combos(shelf):
                if cost > money:
                    continue
                added = sum(points[g.kind] * n for g, n in plan)
                touches = sum(n for _g, n in plan) * 2
                chance = float(added >= gap)
                yield chance, touches, added, plan, False
                left = money - cost
                if can_refresh and not chance and r < len(self.costs) and left >= self.costs[r]:
                    after = [(p, best(tuple(next_goods), left - self.costs[r], gap - added, r + 1))
                             for p, next_goods in self.shelves]
                    yield (sum(p * a[0] for p, a in after), touches + 2 + sum(p * a[1] for p, a in after),
                           added + sum(p * a[2] for p, a in after), plan, True)

        @cache
        def best(shelf, money, gap, r):
            return max(branches(shelf, money, gap, r), key=lambda a: (round(a[0], 9), -a[1], a[2]))

        chance, touches, added, plan, refresh = best(tuple(goods), coins, need, refreshes)
        return {"chance": round(chance, 6), "expected_points": round(added), "expected_actions": round(touches, 2),
                "act": "buy" if plan else ("refresh" if refresh else "leave"),
                "plan": [[g.kind, g.stars, g.price, n] for g, n in plan], "refresh_after": refresh}

    def _tail(self, left: int, refreshes: int, can_refresh: bool, refresh_cost: int | None) -> str:
        if not can_refresh or refreshes >= len(self.costs):
            return ""
        cost = refresh_cost if refresh_cost is not None else self.costs[refreshes]
        if left >= cost and self._at(self._shifted_g(refreshes, cost), left) > self._at(self.F, left) + 1e-6:
            return f"，再花 {cost} 更新"
        return ""

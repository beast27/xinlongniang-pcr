"""商店买什么：按分值购买（规则照 V1.14，不问判断模块——它没有金币这一层）。只有规则，不碰画面。

一件商品值多少分：遗物 400、随机印记 200（多一名角色）。「每 1 分要花多少金币」越少越划算。
和 V1.14 不一样的只有一处：一样划算的几件之间不再按遗物系列、印记职能排先后（那是旧的选遗物、选人规则），按货架上的顺序买。
"""
from __future__ import annotations

from typing import Sequence

POINTS = {"relic": 400, "random": 200}
BASE = {("relic", 1): 1350, ("relic", 2): 2100, ("relic", 3): 2850, ("relic", 4): 7499, ("random", None): 900, ("choose", None): 2100}   # 平常的价
MAX_RATE = 5.0              # 平时只买每 1 分不超过这么多金币的（★1 遗物、随机印记）
LAST_RATE = 8.0             # 最后一个区域金币带不走：这个价以内的（★2、★3 遗物）在更新之前也买，只要不耽误后面买更划算的
REFRESH_COSTS = (300, 600)  # 一家商店能更新两次，第一次 300、第二次 600（实际花多少以「更新确认」上读到的为准）
SET_COST = 4300             # 更新出来的一批里，划算的那几件大约一共要这么多
RELIC_SET = 2000            # 其中 ★1 遗物大约要这么多
BEST_RATE = 3.5             # 每 1 分不超过这么多金币的是最划算的（★1 遗物），见到就买
KEEP = 900                  # 更新以后至少还买得起一件最便宜的（随机印记）才更新
CARRY = 12000               # 不是最后一个区域时，手里留着这么多以外的钱才买贵一点的（★2、★3）
TRAP = 4000                 # 遗物卖到这个价以上的是卖 ★4 遗物的那种店：只买它的印记，不更新
MAX_BUYS = 24               # 一家店最多买这么多件


def rate(kind: str | None, price: int | None) -> float | None:
    """这件商品每 1 分要花多少金币；不算分的（选择印记、不认识的）返回 None。"""
    pts = POINTS.get(kind or "")
    return price / pts if pts and price else None


def discount(items: Sequence[Sequence]) -> float:
    """这家商店的价是平常的几成（不打折 = 1.0）。看货架上认得出来的每一件：读到的价 ÷ 平常的价，取最多商品一致的那个比例
    （个别商品星数认错了会算出离谱的比例，所以不取平均）；一样多时取更接近不打折的。认不出就当不打折。"""
    ratios = []
    for kind, stars, _series, _role, price, _state in items:
        base = BASE.get((kind, stars if kind == "relic" else None))
        if base and price and 0.6 <= price / base <= 1.02:
            ratios.append(price / base)
    if not ratios:
        return 1.0
    best = max(ratios, key=lambda r: (sum(1 for x in ratios if abs(x - r) <= 0.015), r))
    return 1.0 if best >= 0.985 else best


def choose(items: Sequence[Sequence], coins: int | None, can_refresh: bool, refreshes_done: int = 0, last: bool = False,
           skip: Sequence[tuple] = (), max_rate: float = MAX_RATE, factor: float | None = None) -> tuple[str, int | None, str]:
    """商店里下一步做什么。items = [(种类, 星数, 系列, 职能, 价格, 状态), …]，可以只是现在看得见的那几件。
    返回（"buy" / "refresh" / "leave", 买第几件, 说明）。

    1. 先买划算的（每 1 分不超过 max_rate）。★1 遗物见到就买；随机印记要看钱：后面还能更新时先留够买更新出来的 ★1 遗物的钱，
       不够就直接更新（更新完得买得起一个 ★1 遗物才值得更新）。
    2. 划算的买完了，还能更新、更新完还买得起东西 → 更新。
    3. 最后一个区域（last）金币带不走：贵一点的（LAST_RATE 以内）只要不占后面那几批划算货的钱也买；不能再更新以后买得起的都买。
       不是最后一个区域：贵一点的只有钱富余（买完还剩 CARRY 以上）才买。卖 ★4 遗物的店不更新。
    4. 「选择印记」不买（买了要进一个没见过的选人页面）；认不出、价格读不出、skip 里的（上次核对金额没对上）也不买。
    5. 商店打折（factor = 价是平常的几成）：划不划算按平常的价比，要留的钱按折后的算；更新的花费不打折。
    """
    f = float(factor) if factor else discount(items)
    f = f if 0.5 <= f <= 1.0 else 1.0
    cands = []
    for i, (kind, stars, series, role, price, state) in enumerate(items):
        r = rate(kind, price)
        if state == "buy" and r is not None and (kind, stars, series, role, price) not in skip:
            cands.append((r, 0 if kind == "relic" else 1, i))
    cands.sort()
    good = [c for c in cands if c[0] / f <= max_rate]
    left = REFRESH_COSTS[min(refreshes_done, len(REFRESH_COSTS)):] if can_refresh else ()
    if can_refresh and not left:                 # 按钮还亮着但已经更新过两次了：按最后一档的价钱算
        left = REFRESH_COSTS[-1:]
    trap = any(it[0] == "relic" and it[4] and it[4] / f >= TRAP for it in items)
    if trap and not last:
        left = ()
    if good:
        r, _, i = good[0]
        price = items[i][4]
        need = sum(left) + RELIC_SET * f * len(left)             # 后面每更新一次，留够买那一批 ★1 遗物的钱
        if r / f <= BEST_RATE or coins is None or not left or coins - price >= need:
            return "buy", i, f"每 1 分 {r:.1f} 金币"
        if coins - left[0] >= BASE[("relic", 1)] * f:
            return "refresh", None, f"钱不多，{'印记' if items[i][0] == 'random' else '这件'}先不买，花 {left[0]} 更新一批看有没有 ★1 遗物"
        return "buy", i, f"每 1 分 {r:.1f} 金币（更新完也买不起 ★1 遗物，不更新了）"
    if cands and coins is not None:
        r, _, i = cands[0]
        price = items[i][4]
        if last:
            reserve = sum(left) + SET_COST * f * len(left)       # 后面每更新一次，留够买那一批划算货的钱
            if not left or (r / f <= LAST_RATE and coins - price >= reserve):
                return "buy", i, f"最后一个区域，金币带不走（每 1 分 {r:.1f} 金币）"
        elif r / f <= LAST_RATE and coins - price >= (CARRY + SET_COST * len(left)) * f + sum(left):
            return "buy", i, f"钱富余，买完还剩 {coins - price:,}（每 1 分 {r:.1f} 金币）"
    if left and (coins is None or coins >= left[0] + KEEP * f):
        return "refresh", None, f"划算的买完了，花 {left[0]} 更新一批"
    if cands and not last:
        return "leave", None, "剩下的不划算（留着金币去后面的商店买便宜的）"
    return "leave", None, "没有要买的了" if not cands else "剩下的买不起或不划算"

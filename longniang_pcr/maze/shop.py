"""子流程：商店。按原有规则逐排看货，或按 V1.05 期望分数策略先看完整批货，再决定购买、刷新或离店。

「购买确认」先核对再点：花的是阿尔法金币、持有数和买完剩的数读得出来、差额正好是商品上的价格；对不上就「取消」。
「更新确认」同样：花的是阿尔法金币、要花多少读得出来而且不超过上限。买到的遗物当场记进这一局的遗物清单。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from longniang_pcr.maze import events, score, shopplan, shoprules, team
from longniang_pcr.ops import rules
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision import shop as SH
from longniang_pcr.maze.common import BEAT, took, tap_key, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

SHOP_DRAG = ((434.0, 520.0), (434.0, 330.0))     # 把商品列表往上拖一截：从哪到哪
MAX_SWIPES = 24
MAX_MISSES = 4
BLUR_WAITS = 6
BOUGHT_WAITS = 12
RECEIPT_WAITS = 4
HUNT_MAX = 8


@dataclass
class Visit:
    """逛这一家店逛到哪了。"""
    refreshes: int = 0
    bought: list[list] = field(default_factory=list)
    skip: set[tuple] = field(default_factory=set)        # 核对金额没对上的商品，这家店里不再买
    pending: dict[str, Any] | None = None                # 刚点了「购买」的那一件
    late_receipt: dict[str, Any] | None = None            # 货架等待结束的上一笔购买，可能还会收到回执
    interrupted_buy: bool = False                      # 断线前有未核对的购买，这家店只核对这笔
    refresh_wait: bool = False                           # 刚点了「更新」
    no_refresh: bool = False
    blur: int = 0
    swipes: int = 0
    misses: int = 0
    closing: bool = False
    coins: int | None = None
    spent: int = 0
    said: bool = False
    need_top: bool = True                                # 刚进来 / 刚更新完：先确认列表停在最上面
    top_tries: int = 0
    bottom: bool = False
    drag_from: list[int] | None = None
    catalog: list[list[list]] = field(default_factory=list)
    catalog_complete: bool = False
    batch_bought: list[tuple[str, int, int]] = field(default_factory=list)
    missing: set[shopplan.Goods] = field(default_factory=set)
    hunt: int = 0
    hunt_down: bool = False
    coin_waits: int = 0
    planner: shopplan.Planner | None = None
    plan_said: bool = False
    start_chars: int | None = None
    start_relics: int | None = None
    start_hands: int | None = None
    final_balance_confirmed: bool = False


def _visit(ctx: Ctx) -> Visit:
    v = ctx.services.get("shop")
    if v is None:
        v = ctx.services["shop"] = Visit(start_chars=ctx.state.hud.chars, start_relics=ctx.state.hud.relics,
                                         start_hands=team._hands(ctx) if ctx.state.area == 3 else None)
    return v


def _note(v: Visit) -> str:
    n_relic = sum(1 for b in v.bought if b[0] == "relic")
    n_char = len(v.bought) - n_relic
    parts = ([f"遗物 {n_relic} 个"] if n_relic else []) + ([f"随机印记 {n_char} 个（多 {n_char} 名角色）"] if n_char else [])
    return (("买了 " + "、".join(parts)) if parts else "什么都没买") + (f"，更新 {v.refreshes} 次" if v.refreshes else "") \
        + f"，一共花了 {v.spent:,} 金币" + (f"，还剩 {v.coins:,}" if v.coins is not None else "")


def _precompute_before_exit(ctx: Ctx, v: Visit) -> None:
    """只在三层稳定购物结束时提前刷新既有首领任务；不改变求解、采信和编队规则。"""
    s = ctx.state
    if (s.area != 3 or s.ended or s.retreat or s.wins.get("boss", 0)
            or getattr(ctx, "judge", None) is None or not s.roster
            or not (s.opening_bosses.get(3) or s.bosses[0])):
        return
    new_chars = sum(item[0] != "relic" for item in v.bought)
    new_relics = len(v.bought) - new_chars
    # 角色实际落账，遗物已读出精确 ID，双方货架读数一致，最后一笔购买无待核对回执。
    if (not v.final_balance_confirmed or v.coins is None or v.coins != s.hud.coins
            or v.pending is not None or v.late_receipt is not None or v.interrupted_buy
            or v.start_hands != team._hands(ctx) or s.roster_hands != v.start_hands or s.unknown_joins
            or (s.took_over and not s.relics_seen)
            or v.start_chars is None or len(s.roster) != v.start_chars + new_chars
            or v.start_relics is None or len(s.relics) != v.start_relics + new_relics
            or not set(s.borrowed) <= set(s.roster) or any(not isinstance(r, int) for r in s.relics)):
        return
    ctx.log.event("shop_boss_precompute_requested", area=3, roster=len(s.roster), relics=len(s.relics),
                  coins=v.coins, purchased_characters=new_chars)
    # Judge.pre_boss 按准确局面去重；若地图读数变化则旧局面仅提供候选起点。
    team.pre_boss(ctx)


def _close(ctx: Ctx, seen: Seen, why: str) -> None:
    v = _visit(ctx)
    if not v.closing:
        v.closing = True
        ctx.log.say(f"      这家商店：{_note(v)}。（{why}）")
        ctx.log.event("shop_done", area=ctx.state.area, bought=v.bought, refreshes=v.refreshes, spent=v.spent, coins=v.coins,
                      skipped=[list(k) for k in v.skip], why=why)
        _precompute_before_exit(ctx, v)
    tap_key(ctx, seen, "shop.close", "关闭（商店逛完了）")


def _record_purchase(ctx: Ctx, v: Visit, pend: dict[str, Any], how: str) -> None:
    if pend.get("done"):
        return
    pend["done"] = True
    kind, stars, series, _role, price, _state = pend["item"]
    record = pend["record"] = pend["item"][:5]
    v.bought.append(record)
    if ctx.opts.shop_expected:
        v.batch_bought.append((kind, stars if kind == "relic" else 0, price))
    v.spent += price
    v.coins = pend["left"]
    ctx.state.hud.coins = v.coins
    if kind == "relic":
        provisional = {"系列": CD.SERIES_CN.get(series), "标记": max(1, stars)}
        pend["relic"] = provisional
        ctx.state.gain_relic(provisional)
    ctx.log.event("choice", **events.choice(种类="商店", 层=ctx.state.area, 候选=[pend["text"]], 选=0, 谁定的="规则", 模拟=None,
                                            理由=pend.get("why", ""), 耗时=0.0))
    ctx.log.event("shop_buy", item=record, left=v.coins, n=len(v.bought), how=how)


def _wait_purchase(ctx: Ctx, seen: Seen, v: Visit, view: SH.ShopView) -> bool:
    """已点购买确认时，先等回执或检查金币，再继续操作货架。"""
    pend = v.pending
    if pend is None:
        return False
    if pend.get("confirmed"):
        if not pend.get("done"):
            if view.coins == pend["left"]:
                _record_purchase(ctx, v, pend, "金币对上了")
                pend["receipt_waits"] = RECEIPT_WAITS
            else:
                pend["waits"] = pend.get("waits", 0) + 1
                if pend["waits"] <= BOUGHT_WAITS:
                    ctx.r.pause(0.5)
                    return True
                pend["missed"] = True
                v.skip.add(tuple(pend["item"][:5]))
                ctx.log.say(f"      买 {pend['text']} 未收到回执，金币也未对上（读到 {view.coins}，应剩 {pend['left']}）。")
                ctx.log.event("shop_buy_lost", item=pend["item"][:5], coins=view.coins, left=pend["left"])
        if pend.get("receipt_waits", 0) > 0:
            pend["receipt_waits"] -= 1
            ctx.r.pause(0.5)
            return True
        if not pend.get("receipt_seen"):
            v.late_receipt = pend
    if not pend.get("done"):
        v.misses += 1
    v.pending = None
    return False


def interrupt_purchase(ctx: Ctx) -> None:
    v: Visit | None = ctx.services.get("shop")
    if v is None or v.interrupted_buy:
        return
    pend = v.pending or v.late_receipt
    if pend is None or pend.get("receipt_seen"):
        return
    v.interrupted_buy = True
    v.pending = pend if pend.get("confirmed") else None
    ctx.log.event("shop_buy_interrupted", item=pend["item"][:5], confirmed=bool(pend.get("confirmed")))


def _start_purchase(ctx: Ctx, seen: Seen, v: Visit, view: SH.ShopView, it: SH.Item, why: str) -> None:
    v.pending = {"item": it.as_list(), "text": it.text, "coins": view.coins, "tries": 0, "why": why}
    if tap_wait(ctx, seen, it.box, f"购买（{it.text} 金币，{why}）") == "changed":
        v.pending = None


def _scan_down(ctx: Ctx, seen: Seen, v: Visit, view: SH.ShopView, label: str) -> None:
    v.swipes += 1
    v.drag_from, v.said = list(view.rows), False
    ctx.r.swipe(seen, SHOP_DRAG[0], SHOP_DRAG[1], label, duration=0.5, hold_end=0.3)
    ctx.r.pause(BEAT + 0.3)


def _merge_rows(catalog: list[list[list]], view: SH.ShopView) -> None:
    """滚动前后的重叠行只计一次，保留能读到种类和星数的那一眼。"""
    rows = [[it.as_list() for it in sorted(view.items, key=lambda it: it.col) if it.row == row]
            for row in range(len(view.rows))]
    rows = [row for row in rows if row]

    def signatures(batch: list[list[list]]) -> list[list[tuple]]:
        return [[(it[4], it[5]) for it in row] for row in batch]

    old, new = signatures(catalog), signatures(rows)
    overlap = next((n for n in range(min(len(old), len(new)), 0, -1) if old[-n:] == new[:n]), 0)
    for i in range(overlap):
        prior, fresh = catalog[len(catalog) - overlap + i], rows[i]
        for j, (a, b) in enumerate(zip(prior, fresh)):
            if (a[0] is None and b[0] is not None) or (a[0] == "relic" and not a[1] and b[1]):
                prior[j] = b
    catalog.extend(rows[overlap:])


def _remaining(v: Visit) -> list[list]:
    left = [list(it) for row in v.catalog for it in row]
    for kind, stars, price in v.batch_bought:
        for it in left:
            if (it[0], it[1] if kind == "relic" else 0, it[4]) == (kind, stars, price) and it[5] in ("buy", "poor"):
                it[5] = "sold"
                break
    return left


def _expected(ctx: Ctx, seen: Seen, v: Visit, view: SH.ShopView) -> None:
    if not v.catalog_complete:
        _merge_rows(v.catalog, view)
        if not v.bottom and v.swipes < MAX_SWIPES:
            _scan_down(ctx, seen, v, view, "把商品列表往上拖（先看完整批货）")
            return
        v.catalog_complete = True
    coins = v.coins
    if coins is None:
        v.coin_waits += 1
        if v.coin_waits <= BLUR_WAITS:
            ctx.r.pause(0.4)
            return
        _close(ctx, seen, "金币数读不出来，不买了")
        return
    v.coin_waits = 0
    rest = _remaining(v)
    factor = shopplan.price_factor(rest)
    if factor != 1.0 or "shop_factor" not in ctx.services:
        ctx.services["shop_factor"] = factor
    factor = ctx.services["shop_factor"]
    trap = shopplan.is_trap(rest)
    planner = v.planner
    if planner is None or planner.n <= coins // shopplan.STEP or planner.f != factor or planner.trap != trap:
        planner = v.planner = shopplan.Planner(coins, factor, area=ctx.state.area or 3, trap=trap)
    goods = [g for g in shopplan.goods_of(rest, tuple(v.skip)) if g not in v.missing]
    choice = planner.decide(goods, coins, v.refreshes, view.refresh and not v.no_refresh)
    if not v.plan_said:
        v.plan_said = True
        ctx.log.say(f"      商店期望分数策略，手里 {coins:,} 金币。{choice.why}。")
        ctx.log.event("shop_plan", area=ctx.state.area, rest=rest, coins=coins, factor=factor, act=choice.act,
                      refreshes=v.refreshes, plan=[[g.kind, g.stars, g.price, n] for g, n in choice.plan], value=round(choice.value, 1))
        s = ctx.state
        if (s.area == 5 and ctx.opts.spend and ctx.opts.settle and not s.history_unseen and not v.interrupted_buy and v.bottom
                and s.hud.chars is not None and s.hud.relics is not None and s.area_map is not None and s.area_map.complete
                and s.area_map.last == s.col + 1 and set(s.area_map.rows.get(s.col + 1, {}).values()) == {"boss"}):
            difficulty = int(ctx.cfg["maze"].get("difficulty", 5))
            chars = s.hud.chars + sum(p[0] == "random" for p in v.bought)
            relics = s.hud.relics + sum(p[0] == "relic" for p in v.bought)
            base = score.score_if_cleared(chars, relics, s.score_wins["normal"], s.score_wins["extreme"], difficulty)
            shadow = planner.target_shadow(goods, coins, v.refreshes, view.refresh and not v.no_refresh,
                                           ctx.opts.settle - base, difficulty)
            ctx.log.event("shop_score_shadow", current=choice.act, expected_current=round(choice.value),
                          base_score=base, threshold=ctx.opts.settle, proposal=shadow,
                          why="按当前货架和既有刷新概率比较，达标机会相同取购买、刷新动作更少的方案")
    if choice.act == "buy":
        _find_purchase(ctx, seen, v, view, choice)
    elif choice.act == "refresh":
        v.refresh_wait = True
        tap_key(ctx, seen, "shop.refresh", f"更新商品（{choice.why}）")
    else:
        _close(ctx, seen, choice.why)


def _find_purchase(ctx: Ctx, seen: Seen, v: Visit, view: SH.ShopView, choice: shopplan.Choice) -> None:
    target = choice.goods
    for it in view.items:
        identity = (it.kind, it.stars if it.kind == "relic" else 0, it.price)
        if it.state == "buy" and identity == (target.kind, target.stars, target.price) and tuple(it.as_list()[:5]) not in v.skip:
            v.hunt, v.hunt_down, v.plan_said = 0, False, False
            _start_purchase(ctx, seen, v, view, it, choice.why)
            return
    if v.hunt >= HUNT_MAX:
        v.missing.add(target)
        v.hunt, v.hunt_down, v.plan_said = 0, False, False
        ctx.log.say(f"      翻找后仍未看到{target.label()}（{target.price} 金币），重新计算。")
        return
    v.hunt += 1
    v.hunt_down |= abs(view.rows[0] - SH.ROW_TOP) <= 4
    label = f"翻找要买的{target.label()}"
    if v.hunt_down:
        _scan_down(ctx, seen, v, view, label)
    else:
        ctx.r.swipe(seen, SHOP_DRAG[1], SHOP_DRAG[0], label, duration=0.5, hold_end=0.3)
        ctx.r.pause(BEAT + 0.3)


def on_shop(ctx: Ctx, seen: Seen) -> None:
    s, r = ctx.state, ctx.r
    cfg = ctx.cfg["maze"]["shop"]
    if not cfg.get("buy", True):
        tap_key(ctx, seen, "shop.close", "关闭（设置里关了商店购买，不买东西）")
        return
    v = _visit(ctx)
    if v.closing:
        tap_key(ctx, seen, "shop.close", "关闭（商店逛完了）")
        return
    ctx.keep_going()                             # 在这一页上要做很多步，原地不动由下面各自的上限管
    view = ctx.eyes.shop(seen.img)
    if _wait_purchase(ctx, seen, v, view):
        return
    v.final_balance_confirmed = False
    if v.interrupted_buy:
        _close(ctx, seen, "断线前有待核对的购买，结束本次购物")
        return
    v.refresh_wait = False
    r.pause(0.25)                                # 列表拖完会回弹、买完东西会重新排：隔一小会儿再看一眼，两眼一样才动手
    current = r.look()
    if current.page != seen.page:
        return
    again = ctx.eyes.shop(current.img)
    steady = again.rows == view.rows and [it.as_list() for it in again.items] == [it.as_list() for it in view.items]
    if not steady or not view.rows or any(it.state == "unknown" or (it.state != "sold" and it.price is None) for it in view.items):
        v.blur += 1
        if v.blur <= BLUR_WAITS:
            r.pause(0.4)
            return
        ctx.log.shot(seen.img, "shop_unreadable", png=True)
        _close(ctx, seen, "商品看不清，不买了")
        return
    v.blur = 0
    if view.coins is not None:
        v.coins = view.coins
        s.hud.coins = view.coins
        v.final_balance_confirmed = view.coins == again.coins
    # 商品是一排一排的，一眼最多看全两排的价格：从最上面往下扫，这一眼里有要买的就买，没有就往下拖一截；拖到底还没有才考虑更新 / 离开
    if v.need_top:
        if (len(view.rows) == 1 and abs(view.rows[0] - SH.ROW_TOP) <= 4) or v.top_tries >= 3:
            v.need_top = False
        else:
            v.top_tries += 1
            v.swipes += 1
            r.swipe(seen, SHOP_DRAG[1], (SHOP_DRAG[0][0], SHOP_DRAG[0][1] + 70.0), "把商品列表拖回最上面", duration=0.5, hold_end=0.3)
            r.pause(BEAT + 0.3)
            return
    if v.drag_from is not None:                  # 上一步往下拖过：画面一点没动，说明已经到底了
        v.bottom = v.bottom or view.rows == v.drag_from
        v.drag_from = None
    at_bottom = v.bottom or view.rows[-1] >= SH.ROW_BOTTOM - 14
    items = [it.as_list() for it in view.items]
    if not v.said:
        v.said = True
        ctx.log.say("      商店里看到：" + "、".join(it.text + ("" if it.state == "buy" else f"（{SH.STATE_CN[it.state]}）") for it in view.items)
                    + (f"；手里有 {view.coins:,} 金币" if view.coins is not None else "；金币数没读出来"))
        ctx.log.event("shop", area=s.area, items=items, coins=view.coins, refresh=view.refresh, rows=view.rows)
    if len(v.bought) >= shoprules.MAX_BUYS or v.misses >= MAX_MISSES:
        _close(ctx, seen, "买的件数到上限了" if len(v.bought) >= shoprules.MAX_BUYS else "点了几次「购买」都没买成，不买了")
        return
    if ctx.opts.shop_expected:
        _expected(ctx, seen, v, view)
        return
    seen_f = shoprules.discount(items)           # 这家店打了几折（公会效果，一局里不变）；这一眼算不出来就沿用这一局前面算出来的
    known_f = ctx.services.get("shop_factor")
    if seen_f < 1.0 or known_f is None:
        if seen_f < 1.0 and (known_f is None or abs(seen_f - known_f) > 0.02):
            ctx.log.say(f"      这家商店打折：价是平常的 {seen_f * 100:.0f}%。买不买照平常的价来判断，要留的钱按折后的算。")
        known_f = ctx.services["shop_factor"] = seen_f
    act, idx, why = shoprules.choose(items, view.coins, view.refresh and not v.no_refresh, v.refreshes, s.area >= 5, tuple(v.skip),
                                     float(cfg.get("max_rate", shoprules.MAX_RATE)), known_f)
    if act == "buy" and idx is not None:
        _start_purchase(ctx, seen, v, view, view.items[idx], why)
    elif not at_bottom and v.swipes < MAX_SWIPES:        # 这一眼里没有要买的：往下看
        _scan_down(ctx, seen, v, view, "把商品列表往上拖（看下面一排的价格）")
    elif act == "refresh":
        v.refresh_wait = True
        tap_key(ctx, seen, "shop.refresh", f"更新商品（{why}）")
    else:
        _close(ctx, seen, why)


def on_buy(ctx: Ctx, seen: Seen) -> None:
    """购买确认：核对过了才点「确认」，对不上就「取消」。"""
    v: Visit | None = ctx.services.get("shop")
    pend = v.pending if v else None
    if v is None or pend is None or (pend.get("done") and not pend.get("confirmed")):
        ctx.log.shot(seen.img, "buy_unexpected", png=True)
        tap_key(ctx, seen, "buy.cancel", "取消（这个「购买确认」不是工具点出来的）")
        return
    if pend.get("confirmed"):
        ctx.r.wait_leave(seen.page, 0.5)
        return
    price = pend["item"][4]
    d = ctx.eyes.buy_dialog(seen.img)
    have, left = d.get("have"), d.get("left")
    ok = bool(d.get("alpha")) and rules.purchase_ok(price, have, left) and (pend["coins"] is None or pend["coins"] == have)
    if ok:
        what = pend["text"].rsplit(" ", 1)[0]
        if ctx.r.tap(seen, BOX["buy.ok"], f"确认（花 {price:,} {rules.SHOP_COIN}买 {what}，买完剩 {left:,}）") != "changed":
            pend["confirmed"], pend["left"] = True, left
            v.late_receipt = None               # 只有下一笔真正点了确认，才放弃上一笔可能迟到的回执
            ctx.r.wait_leave(seen.page)
        return
    pend["tries"] += 1
    if pend["tries"] <= 4:                       # 数字上可能正盖着点击的光效：等一下再读
        ctx.keep_going()
        ctx.r.pause(0.4)
        return
    ctx.log.shot(seen.img, "buy_mismatch", png=True)
    ctx.log.say(f"      「购买确认」上的数对不上（商品上的价格 {price}，这里读到 持有 {have} → 剩 {left}"
                + ("" if d.get("alpha") else f"，也没看到花的是{rules.SHOP_COIN}") + "），这件不买。")
    ctx.log.event("shop_buy_cancel", item=pend["item"], have=have, left=left, coins=pend["coins"], alpha=bool(d.get("alpha")))
    v.skip.add(tuple(pend["item"][:5]))
    pend["done"] = True                          # 这一件到此为止（不算「没买成」）
    tap_key(ctx, seen, "buy.cancel", "取消（金额对不上）")


def on_bought(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    v: Visit | None = ctx.services.get("shop")
    if v is None:
        tap_key(ctx, seen, "bought.ok", "确认（购买完毕）")
        return
    pend = v.pending if v.pending and v.pending.get("confirmed") else v.late_receipt
    if pend is not None:
        if not pend.get("done"):
            _record_purchase(ctx, v, pend, "购买完毕")
            if pend.pop("missed", False):
                v.misses -= 1
        pend["receipt_seen"], pend["receipt_waits"] = True, 0
        provisional = pend.get("relic")
        if provisional is not None:
            rid = ctx.eyes.bought_relic(seen.img, provisional["系列"])
            if rid is not None and rid not in s.relics:
                for idx, relic in enumerate(s.relics):
                    if relic is provisional:
                        s.relics[idx] = rid
                        s.tmp.fresh_relics[:] = [entry for entry in s.tmp.fresh_relics if entry is not provisional]
                        pend.pop("relic")
                        actual = ctx.eyes.relic_table[rid]
                        stars = actual.get("标记")
                        if stars:
                            pend["record"][1] = stars
                        ctx.log.say(f"      购买回执确认遗物：{actual['名字']}。")
                        ctx.log.event("shop_relic_confirmed", relic=rid, stars=stars)
                        break
    if took(tap_key(ctx, seen, "bought.ok", "确认（购买完毕）")) and pend is v.late_receipt:
        v.late_receipt = None


def on_refresh(ctx: Ctx, seen: Seen) -> None:
    """更新确认：核对花的是阿尔法金币、要花多少读得出来而且不超过上限，才点「确认」。"""
    v: Visit | None = ctx.services.get("shop")
    if v is None or not v.refresh_wait:
        ctx.log.shot(seen.img, "refresh_unexpected", png=True)
        tap_key(ctx, seen, "refresh.cancel", "取消（这个「更新确认」不是工具点出来的）")
        return
    limit = int(ctx.cfg["maze"]["shop"].get("refresh_max", 600))
    d = ctx.eyes.refresh_dialog(seen.img)
    cost, have = d.get("cost"), d.get("have")
    ok = bool(d.get("alpha")) and cost is not None and have is not None and 0 < cost <= limit and have >= cost
    if ok:
        if ctx.r.tap(seen, BOX["refresh.ok"], f"确认（花 {cost} {rules.SHOP_COIN}更新商品，手里有 {have:,}）") != "changed":
            v.refreshes += 1
            v.spent += cost
            v.coins = have - cost
            v.said, v.refresh_wait = False, False
            v.need_top, v.top_tries, v.bottom, v.drag_from = True, 0, False, None
            if ctx.opts.shop_expected:
                v.catalog.clear()
                v.catalog_complete = v.plan_said = False
                v.batch_bought.clear()
                v.missing.clear()
                v.hunt, v.hunt_down, v.swipes = 0, False, 0
            ctx.log.event("shop_refresh", cost=cost, have=have, n=v.refreshes)
            ctx.r.wait_leave(seen.page)
        return
    v.blur += 1
    if v.blur <= 4:
        ctx.keep_going()
        ctx.r.pause(0.4)
        return
    v.blur = 0
    v.no_refresh, v.refresh_wait = True, False
    ctx.log.shot(seen.img, "refresh_mismatch", png=True)
    ctx.log.say(f"      「更新确认」上读到要花 {cost}、手里有 {have}：读不出来或者超过上限（{limit}），这家商店不更新了。")
    ctx.log.event("shop_refresh_cancel", cost=cost, have=have)
    tap_key(ctx, seen, "refresh.cancel", "取消（不更新）")


def on_exit(ctx: Ctx, seen: Seen) -> None:
    """商店确认（要离开商店吗）：确认。这一家逛完了，下一家重新开始记。"""
    if took(tap_key(ctx, seen, "shop_exit.ok", "确认（退出商店）")):
        ctx.services.pop("shop", None)


PAGES = {
    "dlg_shop": Page(on_shop, stage=INSIDE, same_limit=8),
    "dlg_buy": Page(on_buy, stage=INSIDE, same_limit=6),
    "dlg_bought": Page(on_bought, stage=INSIDE),
    "dlg_refresh": Page(on_refresh, stage=INSIDE, same_limit=6),
    "dlg_shop_exit": Page(on_exit, stage=INSIDE),
}

"""子流程：商店。看一眼商品 → 买一件 / 更新一批 / 关闭，每次只做一步。买什么按分值（shoprules.py）。

「购买确认」先核对再点：花的是阿尔法金币、持有数和买完剩的数读得出来、差额正好是商品上的价格；对不上就「取消」。
「更新确认」同样：花的是阿尔法金币、要花多少读得出来而且不超过上限。买到的遗物当场记进这一局的遗物清单。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from longniang_pcr.maze import events, shoprules
from longniang_pcr.ops import rules
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision import shop as SH
from longniang_pcr.maze.common import BEAT, tap_key, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

SHOP_DRAG = ((434.0, 520.0), (434.0, 330.0))     # 把商品列表往上拖一截：从哪到哪
MAX_SWIPES = 24
MAX_MISSES = 4
BLUR_WAITS = 6


@dataclass
class Visit:
    """逛这一家店逛到哪了。"""
    refreshes: int = 0
    bought: list[list] = field(default_factory=list)
    skip: set[tuple] = field(default_factory=set)        # 核对金额没对上的商品，这家店里不再买
    pending: dict[str, Any] | None = None                # 刚点了「购买」的那一件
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


def _visit(ctx: Ctx) -> Visit:
    v = ctx.services.get("shop")
    if v is None:
        v = ctx.services["shop"] = Visit()
    return v


def _note(v: Visit) -> str:
    n_relic = sum(1 for b in v.bought if b[0] == "relic")
    n_char = len(v.bought) - n_relic
    parts = ([f"遗物 {n_relic} 个"] if n_relic else []) + ([f"随机印记 {n_char} 个（多 {n_char} 名角色）"] if n_char else [])
    return (("买了 " + "、".join(parts)) if parts else "什么都没买") + (f"，更新 {v.refreshes} 次" if v.refreshes else "") \
        + f"，一共花了 {v.spent:,} 金币" + (f"，还剩 {v.coins:,}" if v.coins is not None else "")


def _close(ctx: Ctx, seen: Seen, why: str) -> None:
    v = _visit(ctx)
    if not v.closing:
        v.closing = True
        ctx.log.say(f"      这家商店：{_note(v)}。（{why}）")
        ctx.log.event("shop_done", area=ctx.state.area, bought=v.bought, refreshes=v.refreshes, spent=v.spent, coins=v.coins,
                      skipped=[list(k) for k in v.skip], why=why)
    tap_key(ctx, seen, "shop.close", "关闭（商店逛完了）")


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
    if v.pending is not None:
        if not v.pending.get("done"):            # 点了「购买」却没买成（对话框没弹出来，或者取消了）
            v.misses += 1
        v.pending = None
    v.refresh_wait = False
    view = ctx.eyes.shop(seen.img)
    r.pause(0.25)                                # 列表拖完会回弹、买完东西会重新排：隔一小会儿再看一眼，两眼一样才动手
    again = ctx.eyes.shop(r.look().img)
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
    seen_f = shoprules.discount(items)           # 这家店打了几折（公会效果，一局里不变）；这一眼算不出来就沿用这一局前面算出来的
    known_f = ctx.services.get("shop_factor")
    if seen_f < 1.0 or known_f is None:
        if seen_f < 1.0 and (known_f is None or abs(seen_f - known_f) > 0.02):
            ctx.log.say(f"      这家商店打折：价是平常的 {seen_f * 100:.0f}%。买不买照平常的价来判断，要留的钱按折后的算。")
        known_f = ctx.services["shop_factor"] = seen_f
    act, idx, why = shoprules.choose(items, view.coins, view.refresh and not v.no_refresh, v.refreshes, s.area >= 5, tuple(v.skip),
                                     float(cfg.get("max_rate", shoprules.MAX_RATE)), known_f)
    if act == "buy" and idx is not None:
        it = view.items[idx]
        v.pending = {"item": it.as_list(), "text": it.text, "coins": view.coins, "tries": 0, "why": why}
        tap_wait(ctx, seen, it.box, f"购买（{it.text} 金币，{why}）")
    elif not at_bottom and v.swipes < MAX_SWIPES:        # 这一眼里没有要买的：往下看
        v.swipes += 1
        v.drag_from, v.said = list(view.rows), False
        r.swipe(seen, SHOP_DRAG[0], SHOP_DRAG[1], "把商品列表往上拖（看下面一排的价格）", duration=0.5, hold_end=0.3)
        r.pause(BEAT + 0.3)
    elif act == "refresh":
        v.refresh_wait = True
        tap_key(ctx, seen, "shop.refresh", f"更新商品（{why}）")
    else:
        _close(ctx, seen, why)


def on_buy(ctx: Ctx, seen: Seen) -> None:
    """购买确认：核对过了才点「确认」，对不上就「取消」。"""
    v: Visit | None = ctx.services.get("shop")
    pend = v.pending if v else None
    if v is None or pend is None or pend.get("done"):
        ctx.log.shot(seen.img, "buy_unexpected", png=True)
        tap_key(ctx, seen, "buy.cancel", "取消（这个「购买确认」不是工具点出来的）")
        return
    price = pend["item"][4]
    d = ctx.eyes.buy_dialog(seen.img)
    have, left = d.get("have"), d.get("left")
    ok = bool(d.get("alpha")) and rules.purchase_ok(price, have, left) and (pend["coins"] is None or pend["coins"] == have)
    if ok:
        what = pend["text"].rsplit(" ", 1)[0]
        if ctx.r.tap(seen, BOX["buy.ok"], f"确认（花 {price:,} {rules.SHOP_COIN}买 {what}，买完剩 {left:,}）") != "changed":
            pend["confirmed"], pend["left"] = True, left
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
    pend = v.pending if v else None
    if v is not None and pend is not None and pend.get("confirmed") and not pend.get("done"):
        pend["done"] = True
        kind, stars, series, _role, price, _state = pend["item"]
        v.bought.append(pend["item"][:5])
        v.spent += price
        v.coins = pend.get("left", v.coins)
        s.hud.coins = v.coins
        if kind == "relic" and series:
            series_name = CD.SERIES_CN[series]
            rid = ctx.eyes.bought_relic(seen.img, series_name)
            if rid is not None and rid not in s.relics:
                s.gain_relic(rid)
                ctx.log.say(f"      购买回执确认遗物：{ctx.eyes.relic_table[rid]['名字']}。")
                ctx.log.event("shop_relic_confirmed", relic=rid)
            else:
                s.gain_relic({"系列": series_name, "标记": max(1, stars)})
        ctx.log.event("choice", **events.choice(种类="商店", 层=s.area, 候选=[pend["text"]], 选=0, 谁定的="规则", 模拟=None,
                                                理由=pend.get("why", ""), 耗时=0.0))
        ctx.log.event("shop_buy", item=pend["item"][:5], left=pend.get("left"), n=len(v.bought))
    tap_key(ctx, seen, "bought.ok", "确认（购买完毕）")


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
    if tap_key(ctx, seen, "shop_exit.ok", "确认（退出商店）") != "changed":
        ctx.services.pop("shop", None)


PAGES = {
    "dlg_shop": Page(on_shop, stage=INSIDE, same_limit=8),
    "dlg_buy": Page(on_buy, stage=INSIDE, same_limit=6),
    "dlg_bought": Page(on_bought, stage=INSIDE),
    "dlg_refresh": Page(on_refresh, stage=INSIDE, same_limit=6),
    "dlg_shop_exit": Page(on_exit, stage=INSIDE),
}

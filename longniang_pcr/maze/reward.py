"""子流程：三选一。战斗后的招募、遗物、连结印记——选哪个只问判断模块，这里只管读候选、点、当场记账。

候选读不出来的那几项判断模块估不了；能问的候选不到两个时选第 1 项（记成「默认」）。
"""
from __future__ import annotations

import time
from typing import Any
from dataclasses import dataclass

from longniang_pcr.judge.answers import Choice
from longniang_pcr.maze import events
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import StableContent, halt, tap_wait
from longniang_pcr.ops.vision.reward import same_view, slots, visual_group, same_visual, RewardView
from longniang_pcr.maze.loop import Ctx, Page

BUTTON_WAITS = 6            # 页面刚出来时「选择」按钮还在飞进来：最多等这么多轮
CARD_WAITS = 4              # 卡片、图标还没到位：最多等这么多轮
SETTLE_WAITS, SETTLE_PX = 8, 3


def _buttons(ctx: Ctx, seen: Seen, what: str) -> list | None:
    """页面上的「选择」按钮。还没出来就等一等（返回 None）；等了几轮都没有就停。"""
    t = ctx.state.tmp
    btns = slots(ctx.eyes.choose_buttons(seen.img))
    ys = [b[1]+b[3]/2 for b in btns if b is not None]
    if t.settle_tries < SETTLE_WAITS and (len(ys) < 3 or max(ys) - min(ys) > SETTLE_PX):
        t.settle_tries += 1
        ctx.keep_going()
        ctx.r.pause(0.25)
        return None
    if any(b is not None for b in btns):
        missing = ctx.services.get("choice_missing_slot")
        if missing is not None and btns[missing] is None:
            # 上次已计算选中的按钮仍未出现；只等图像，不重复做昂贵的选择判断。
            _defer(ctx, seen, "选中的位置尚无可靠按钮")
            return None
        ctx.services.pop("choice_missing_slot", None)
        return btns
    t.choice_tries += 1
    if t.choice_tries > BUTTON_WAITS:
        halt(ctx, seen, "choice_no_button", f"「{what}」页面上没找到「选择」按钮，停下")
    ctx.keep_going()
    ctx.r.pause(0.6)
    return None


def _not_ready(ctx: Ctx) -> bool:
    """候选一个都没读出来：可能卡片还在飞进来。等一下再看（返回 True）；等够了就照现在读到的来。"""
    t = ctx.state.tmp
    if t.choice_tries >= CARD_WAITS:
        return False
    t.choice_tries += 1
    ctx.keep_going()
    ctx.r.pause(0.5)
    return True


AGAIN = "上一下点了「选择」没成，照刚才选的再点一次（不重新判断）"


@dataclass
class PendingPick:
    page: str
    kind: str
    options: list
    pick: int
    label: str
    view: Any
    checks: int = 0
    hand_hits: int | None = None
    raw: Any = None
    count: int | None = None


def _hand_hits(ctx):
    hits = getattr(getattr(ctx.r, "hands", None), "hits", None)
    return hits if isinstance(hits, int) else None


def _view(ctx, seen):
    fn = getattr(ctx.eyes, "reward_view", None)
    if not callable(fn):
        return None
    if not getattr(seen.res, "known", False) or getattr(seen.res, "wait", False) or getattr(seen.res, "busy", False):
        return None
    value = fn(seen.img, seen.page)
    return value if isinstance(value, RewardView) else None


@dataclass(frozen=True)
class _VisibleReward:
    left: int
    raw: Any
    centers: tuple


def _progress(ctx, original, *, count=None, page=None):
    left = original.left if original is not None else count
    page = original.page if original is not None else page
    if left is None or left <= 1 or page is None:
        return None
    def read(seen):
        current = ctx.eyes.reward_remaining(seen.img)
        if current != left - 1:
            return None
        value = ctx.eyes.reward_view(seen.img, seen.page, count=current)
        if isinstance(value, RewardView):
            return value
        # 次数独立递减时，稳定的三槽图像亦可证实新题；不要求每张无关卡的属性都识别成功。
        boxes = slots(ctx.eyes.choose_buttons(seen.img))
        if any(b is None for b in boxes):
            return None
        centers = tuple((x+w/2,y+h/2) for x,y,w,h in boxes)
        if max(y for x,y in centers)-min(y for x,y in centers) > SETTLE_PX:
            return None
        raw = visual_group(seen.img)
        return _VisibleReward(current,raw,centers) if raw is not None else None
    def equivalent(a,b):
        if isinstance(a, RewardView) and isinstance(b, RewardView):
            return same_view(a,b)
        return (isinstance(a,_VisibleReward) and isinstance(b,_VisibleReward) and a.left==b.left
                and all(abs(x-x2)<=3 and abs(y-y2)<=3 for (x,y),(x2,y2) in zip(a.centers,b.centers))
                and same_visual(a.raw,b.raw))
    return StableContent(page, read, equivalent)


def _commit(ctx, p: PendingPick, *, manual=False):
    """仅在证据确认后记一次；最终角色加入/道具对话按原规则校准。"""
    s, t = ctx.state, ctx.state.tmp
    if p.hand_hits is not None and _hand_hits(ctx) != p.hand_hits:
        manual = True
    if manual:
        s.roster_hands = -1
    unit = p.options[p.pick] if not manual and p.pick < len(p.options) else None
    if p.kind == "选人":
        added = unit is not None and unit not in s.roster
        if unit is None:
            s.roster_hands = -1
            s.synced = False
        if unit is not None:
            borrowed_of = ctx.services.get("expected_borrowed")
            s.join(unit, borrowed=bool(borrowed_of(unit)) if borrowed_of is not None else False)
        # 连续招募共用一个最终「角色加入」对话。暂记来源，不重复累计该对话的未知行。
        ctx.services.setdefault("recruit_commits", []).append((unit, added))
    elif p.kind == "选遗物" and unit is not None:
        s.gain_relic(unit)
    elif p.kind == "印记":
        t.mark_wait_until = time.monotonic() + 4.0
    t.choice_tries = t.settle_tries = 0
    ctx.services.pop("reward_pending", None)


def _advanced(ctx, p, progress, *, late=False):
    ctx.log.event("choice_content_advance", page=p.page, kind=p.kind, before=p.view.left if p.view is not None else p.count,
                  after=progress.confirmed.left, late=late)
    ctx.keep_going()  # 同种页面的下一道题，不计入原地卡死的次数。


def _count(ctx, seen):
    read = getattr(ctx.eyes, "reward_remaining", None)
    if callable(read) and getattr(seen.res, "known", False):
        n = read(seen.img)
        return n if isinstance(n, int) else None
    return None


def _defer(ctx, seen, why):
    checks = ctx.services.get("choice_unread", 0) + 1
    ctx.services["choice_unread"] = checks
    if checks >= BUTTON_WAITS:
        halt(ctx, seen, "choice_guard_uncertain", why + "；保留现场，避免点错。")
    ctx.keep_going()
    ctx.r.pause(.25)


def _unverified(ctx, p, page):
    # 断线/换日/意外离页只结束旧题点击，不构成选中角色或道具的到账证明。
    ctx.services.setdefault("reward_unverified", []).append((p.kind, page))
    ctx.state.roster_hands = -1
    ctx.state.synced = False
    ctx.log.event("choice_receipt_pending", page=p.page, arrival=page, kind=p.kind)
    ctx.services.pop("reward_pending", None)


def _valid_receipt(p, page):
    return (p.kind == "选人" and page in ("dlg_join",)
            or p.kind in ("选遗物", "印记") and page == "dlg_items")


def _perform(ctx, seen, btns, p):
    was_pending = ctx.services.get("reward_pending") is p
    if not was_pending:
        p.hand_hits = _hand_hits(ctx)
        p.raw = visual_group(seen.img)
        p.count = p.view.left if p.view is not None else _count(ctx, seen)
    if not 0 <= p.pick < 3 or btns[p.pick] is None:
        if 0 <= p.pick < 3:
            ctx.services["choice_missing_slot"] = p.pick
        _defer(ctx, seen, "选中的位置尚无可靠按钮")
        return
    if p.view is None and p.raw is None:
        _defer(ctx, seen, "不能核实当前是哪一组奖励")
        return

    def guard(frame):
        if not getattr(frame.res, "known", False) or getattr(frame.res, "wait", False) or getattr(frame.res, "busy", False):
            return False
        if frame.page != p.page:
            return False
        now = slots(ctx.eyes.choose_buttons(frame.img))[p.pick]
        if now is None:
            return False
        old = btns[p.pick]
        if abs((now[0]+now[2]/2)-(old[0]+old[2]/2)) > 3 or abs((now[1]+now[3]/2)-(old[1]+old[3]/2)) > 3:
            return False
        # 完整视图优先；读不出不相关卡片的属性时，三槽原始图像仍可核实同题。
        current = _view(ctx, frame)
        if p.view is not None and current is not None:
            if not same_view(p.view, current):
                return False
            return p.count is not None or p.raw is None or same_visual(p.raw, visual_group(frame.img))
        return p.count == _count(ctx, frame) and same_visual(p.raw, visual_group(frame.img))

    progress = _progress(ctx, p.view, count=p.count, page=p.page)
    arrived_page = None
    def arrived(frame):
        nonlocal arrived_page
        arrived_page = frame.page
    result = tap_wait(ctx, seen, btns[p.pick], p.label, think=True, fast=True,
                      progress=progress, same_content=guard, on_arrival=arrived)
    if result == "changed":
        if was_pending:
            p.checks += 1
            if p.checks >= 3:
                halt(ctx, seen, "choice_retry_changed", "重试前奖励内容反复变化，停下核对")
            ctx.keep_going()
            return
        ctx.services.pop("reward_pending", None)
        _defer(ctx, seen, "奖励内容已变化或证据不足，重新识别和选择")
        return
    ctx.services.pop("choice_unread", None)
    if result == "stuck":
        ctx.services["reward_pending"] = p
        ctx.log.say(f"      这一下尚未确认（补发抬手以后仍无可靠进度）：先不记账；只有确认仍是原题才点第 {p.pick + 1} 个。")
        ctx.log.event("choice_stuck", 种类=p.kind, 选=p.pick)
        return
    if progress is not None and progress.confirmed is not None:
        _advanced(ctx, p, progress)
        _commit(ctx, p, manual=result == "manual")
    elif _valid_receipt(p, arrived_page):
        _commit(ctx, p, manual=result == "manual")
    elif result == "tapped" or arrived_page is not None:
        _unverified(ctx, p, arrived_page)
    else:
        ctx.services.pop("reward_pending", None)


def _pending_before(ctx, seen) -> bool:
    """超时后只重试有证据的同一道题；迟到的计数递减先确认旧题一次再选下一题。
    返回 True 表示本轮已经处理，不能拿旧截图再发一个点击。
    """
    p = ctx.services.get("reward_pending")
    if p is None or p.page != seen.page:
        return False
    current = _view(ctx, seen)
    if ((p.view is not None and p.view.left is not None and same_view(p.view, current))
            or (p.count is not None and p.count == _count(ctx, seen)
                and same_visual(p.raw, visual_group(seen.img)))):
        btns = _buttons(ctx, seen, "上次未确认的奖励")
        if btns is None:
            return True
        ctx.log.say("      仍是原来那组奖励，照刚才选择重试，不重新计算。")
        _record(ctx, p.kind, p.options, p.pick, Choice(p.pick, reason=AGAIN, seconds=0.0))
        _perform(ctx, seen, btns, p)
        return True
    # 页面已不同或仍有动画：不能把不稳定/单帧名字不同当成成功，也不能按旧位置再点。
    progress = _progress(ctx, p.view, count=p.count, page=p.page)
    if progress is not None:
        arrival = []
        if ctx.r.wait_leave(p.page, 1.2, fast=True, progress=progress, on_arrival=lambda f: arrival.append(f.page)):
            if progress.confirmed is not None:
                _advanced(ctx, p, progress, late=True)
                _commit(ctx, p)
            else:
                # 真正离开但点击曾超时：优先由最终加入/道具结果记账，不猜实际点了哪个。
                _unverified(ctx, p, arrival[-1] if arrival else None)
            ctx.keep_going()
            return True
    p.checks += 1
    if p.checks >= 3:
        halt(ctx, seen, "choice_progress_uncertain", "奖励页内容变化但无法确认剩余次数递减，也无法确认仍为原题；保留现场，避免重复点选")
    ctx.keep_going()
    ctx.r.pause(.3)
    return True


def observe_reward_flow(ctx, seen):
    """不把未确认的旧题点击套到另一组；正常回执和地图负责核对。"""
    p = ctx.services.get("reward_pending")
    if p is not None and p.page != seen.page:
        _unverified(ctx, p, seen.page)
    if seen.page not in ("recruit_pick", "relic_pick"):
        ctx.services.pop("choice_unread", None)
        ctx.services.pop("choice_missing_slot", None)
    if seen.page in ("map", "result", "dlg_chest_result") or (seen.page == "lab_home" and not ctx.state.rejoin):
        # 已返回稳定主流程；地图/编队按 HUD 核对遗漏的领取。
        ctx.services.pop("recruit_commits", None)
        ctx.services.pop("join_recheck", None)
        ctx.services.pop("reward_unverified", None)


def _record(ctx: Ctx, kind: str, options: list[Any], pick: int, ch: Any) -> None:
    ctx.log.event("choice", **events.choice(种类=kind, 层=ctx.state.area, 候选=options, 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))


def on_recruit(ctx: Ctx, seen: Seen) -> None:
    """角色加入奖励：三张卡各是谁，问判断模块招哪个。"""
    s, t = ctx.state, ctx.state.tmp
    if _pending_before(ctx, seen):
        return
    btns = _buttons(ctx, seen, "角色加入奖励")
    if btns is None:
        return
    baseline = _view(ctx, seen)
    if baseline is None and visual_group(seen.img) is None:
        _defer(ctx, seen, "不能核实当前是哪一组奖励")
        return
    seats = ctx.eyes.recruits(seen.img)
    if all(seat.unit is None for seat in seats) and _not_ready(ctx):
        return
    cands = [seat.unit for seat in seats]
    ch = ctx.judge.pick_unit(s, cands)
    pick = ch.index
    show = "、".join(ctx.eyes.names.name(u) if u is not None else "（没认出来）" for u in cands)
    who = ctx.eyes.names.name(cands[pick]) if pick < len(cands) and cands[pick] is not None else "没认出来的那个"
    ctx.log.say(f"      招募三选一：{show}。{ch.by}选第 {pick + 1} 个（{who}）。{ch.reason}")
    _record(ctx, "选人", cands, pick, ch)
    _perform(ctx, seen, btns, PendingPick(seen.page, "选人", cands, pick, f"选择第 {pick + 1} 个（{who}）", baseline))


def on_item(ctx: Ctx, seen: Seen) -> None:
    """获得道具的机会：连结印记或者迷宫遗物，三选一。"""
    s, t = ctx.state, ctx.state.tmp
    if _pending_before(ctx, seen):
        return
    btns = _buttons(ctx, seen, "获得道具的机会")
    if btns is None:
        return
    baseline = _view(ctx, seen)
    if baseline is None and visual_group(seen.img) is None:
        _defer(ctx, seen, "不能核实当前是哪一组奖励")
        return
    marks = ctx.eyes.marks(seen.img)
    if any(m is not None for m in marks):
        ch = ctx.judge.pick_mark(s, marks)
        pick = ch.index
        what = marks[pick] if pick < len(marks) and marks[pick] else "没认出来的那个"
        ctx.log.say(f"      印记三选一：{'、'.join(m or '（没认出来）' for m in marks)}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
        chosen = (ch.ranking[0] if ch.ranking else {}).get("选谁") if ch.by == "判断模块" else None
        if chosen:
            ctx.log.say(f"      这个印记要自己选人的话，判断模块说选：{chosen}。")
        _record(ctx, "印记", marks, pick, ch)
        _perform(ctx, seen, btns, PendingPick(seen.page, "印记", marks, pick, f"选择第 {pick + 1} 个（{what}）", baseline))
        return
    relics = ctx.eyes.relics(seen.img)
    if all(r is None for r in relics) and _not_ready(ctx):
        return
    if any(not isinstance(r, int) for r in relics):          # 有名字没读出来的：读到过什么字、当时的画面都留下，好查
        ctx.log.event("relic_unread", reads=getattr(ctx.eyes, "relic_reads", None), relics=[r if not isinstance(r, int) else "ok" for r in relics])
        if not ctx.services.get("relic_unread_shot"):
            ctx.services["relic_unread_shot"] = True
            ctx.log.shot(seen.img, "relic_unread", png=True)
    if getattr(ctx.opts, "high_star", False):          # 「选遗物奖励只选高星」：判断模块只在最高星的几件里挑
        ch = ctx.judge.pick_relic(s, relics, stars=getattr(ctx.eyes, "relic_stars", None), high_star=True)
    else:
        ch = ctx.judge.pick_relic(s, relics)
    pick = ch.index
    show = "、".join(relic_text(ctx, r) for r in relics)
    what = relic_text(ctx, relics[pick]) if pick < len(relics) else "？"
    ctx.log.say(f"      遗物三选一：{show}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
    _record(ctx, "选遗物", relics, pick, ch)
    _perform(ctx, seen, btns, PendingPick(seen.page, "选遗物", relics, pick, f"选择第 {pick + 1} 个（{what}）", baseline))


def relic_text(ctx: Ctx, relic: Any) -> str:
    """一件遗物给人看的写法。"""
    if relic is None:
        return "（没认出来）"
    if isinstance(relic, dict):
        return f"{relic.get('系列', '？')}系列 {relic.get('标记', '？')} 标记（名字没读出来）"
    row = ctx.eyes.relic_table.get(relic) if isinstance(getattr(ctx.eyes, "relic_table", None), dict) else None
    return str(row["名字"]) if row else f"遗物 {relic}"


PAGES = {
    "recruit_pick": Page(on_recruit, stage=INSIDE, same_limit=4),
    "relic_pick": Page(on_item, stage=INSIDE, same_limit=4),
}

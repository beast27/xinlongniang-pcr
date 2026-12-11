"""子流程：三选一。战斗后的招募、遗物、连结印记——选哪个只问判断模块，这里只管读候选、点、当场记账。

候选读不出来的那几项判断模块估不了；能问的候选不到两个时选第 1 项（记成「默认」）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from longniang_pcr.judge.answers import Choice
from longniang_pcr.maze import events
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

BUTTON_WAITS = 6            # 页面刚出来时「选择」按钮还在飞进来：最多等这么多轮
CARD_WAITS = 4              # 卡片、图标还没到位：最多等这么多轮
SETTLE_WAITS, SETTLE_PX = 8, 3


def _buttons(ctx: Ctx, seen: Seen, what: str) -> list | None:
    """页面上的「选择」按钮。还没出来就等一等（返回 None）；等了几轮都没有就停。"""
    t = ctx.state.tmp
    btns = ctx.eyes.choose_buttons(seen.img)
    ys = [y + h / 2 for _x, y, _w, h in btns]
    if t.settle_tries < SETTLE_WAITS and (len(ys) < 3 or max(ys) - min(ys) > SETTLE_PX):
        t.settle_tries += 1
        ctx.keep_going()
        ctx.r.pause(0.25)
        return None
    if btns:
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


def _key(options: list[Any]) -> str:
    return json.dumps(options, ensure_ascii=False, sort_keys=True, default=str)


def _again(ctx: Ctx, kind: str, options: list[Any]) -> Choice | None:
    """上一下点「选择」页面一直没走（补发抬手也没走）：同一道题再见到时照上次选的再点，不重新判断。"""
    last = ctx.state.tmp.stuck_pick
    if last is not None and last[0] == kind and last[1] == _key(options):
        return Choice(last[2], reason=AGAIN, seconds=0.0)
    return None


def _after(ctx: Ctx, kind: str, options: list[Any], pick: int, res: str) -> bool:
    """点完「选择」以后：点成了返回 True（调用的地方接着记账）。
    页面一直没走（"stuck"）：先不记账，记下选的第几个，下一眼照它再点。"""
    t = ctx.state.tmp
    if res == "stuck":
        t.stuck_pick = (kind, _key(options), pick)
        ctx.log.say(f"      这一下没点成（补发抬手以后页面还在）：先不记账，下一眼还点第 {pick + 1} 个，不重新判断。")
        ctx.log.event("choice_stuck", 种类=kind, 选=pick)
        return False
    t.stuck_pick = None
    if res == "changed":
        return False
    t.choice_tries = 0
    return True


def _record(ctx: Ctx, kind: str, options: list[Any], pick: int, ch: Any) -> None:
    ctx.log.event("choice", **events.choice(种类=kind, 层=ctx.state.area, 候选=options, 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))


def on_recruit(ctx: Ctx, seen: Seen) -> None:
    """角色加入奖励：三张卡各是谁，问判断模块招哪个。"""
    s, t = ctx.state, ctx.state.tmp
    btns = _buttons(ctx, seen, "角色加入奖励")
    if btns is None:
        return
    seats = ctx.eyes.recruits(seen.img)
    if all(seat.unit is None for seat in seats) and _not_ready(ctx):
        return
    cands = [seat.unit for seat in seats]
    ch = _again(ctx, "选人", cands) or ctx.judge.pick_unit(s, cands)
    pick = min(ch.index, len(btns) - 1)
    show = "、".join(ctx.eyes.names.name(u) if u is not None else "（没认出来）" for u in cands)
    who = ctx.eyes.names.name(cands[pick]) if pick < len(cands) and cands[pick] is not None else "没认出来的那个"
    ctx.log.say(f"      招募三选一：{show}。{ch.by}选第 {pick + 1} 个（{who}）。{ch.reason}")
    _record(ctx, "选人", cands, pick, ch)
    res = tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{who}）", think=True, fast=True)
    if _after(ctx, "选人", cands, pick, res) and pick < len(cands) and cands[pick] is not None:
        unit = cands[pick]                     # 点成了才记进名单；认不出来的等「角色加入」对话框再认一次
        borrowed_of = ctx.services.get("expected_borrowed")
        s.join(unit, borrowed=bool(borrowed_of(unit)) if borrowed_of is not None else False)


def on_item(ctx: Ctx, seen: Seen) -> None:
    """获得道具的机会：连结印记或者迷宫遗物，三选一。"""
    s, t = ctx.state, ctx.state.tmp
    btns = _buttons(ctx, seen, "获得道具的机会")
    if btns is None:
        return
    marks = ctx.eyes.marks(seen.img)
    if any(m is not None for m in marks):
        ch = _again(ctx, "印记", marks) or ctx.judge.pick_mark(s, marks)
        pick = min(ch.index, len(btns) - 1)
        what = marks[pick] if pick < len(marks) and marks[pick] else "没认出来的那个"
        ctx.log.say(f"      印记三选一：{'、'.join(m or '（没认出来）' for m in marks)}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
        chosen = (ch.ranking[0] if ch.ranking else {}).get("选谁") if ch.by == "判断模块" else None
        if chosen:
            ctx.log.say(f"      这个印记要自己选人的话，判断模块说选：{chosen}。")
        _record(ctx, "印记", marks, pick, ch)
        if _after(ctx, "印记", marks, pick, tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{what}）", think=True, fast=True)):
            t.mark_wait_until = time.monotonic() + 4.0
        return
    relics = ctx.eyes.relics(seen.img)
    if all(r is None for r in relics) and _not_ready(ctx):
        return
    if any(not isinstance(r, int) for r in relics):          # 有名字没读出来的：读到过什么字、当时的画面都留下，好查
        ctx.log.event("relic_unread", reads=getattr(ctx.eyes, "relic_reads", None), relics=[r if not isinstance(r, int) else "ok" for r in relics])
        if not ctx.services.get("relic_unread_shot"):
            ctx.services["relic_unread_shot"] = True
            ctx.log.shot(seen.img, "relic_unread", png=True)
    ch = _again(ctx, "选遗物", relics)
    if ch is None:
        if getattr(ctx.opts, "high_star", False):          # 「选遗物奖励只选高星」：判断模块只在最高星的几件里挑
            ch = ctx.judge.pick_relic(s, relics, stars=getattr(ctx.eyes, "relic_stars", None), high_star=True)
        else:
            ch = ctx.judge.pick_relic(s, relics)
    pick = min(ch.index, len(btns) - 1)
    show = "、".join(relic_text(ctx, r) for r in relics)
    what = relic_text(ctx, relics[pick]) if pick < len(relics) else "？"
    ctx.log.say(f"      遗物三选一：{show}。{ch.by}选第 {pick + 1} 个（{what}）。{ch.reason}")
    _record(ctx, "选遗物", relics, pick, ch)
    res = tap_wait(ctx, seen, btns[pick], f"选择第 {pick + 1} 个（{what}）", think=True, fast=True)
    if _after(ctx, "选遗物", relics, pick, res) and pick < len(relics) and relics[pick] is not None:
        s.gain_relic(relics[pick])               # 点成了当场记下；连系列都没认出来的记不了，之后地图上的遗物数会对不上、照少一件算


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

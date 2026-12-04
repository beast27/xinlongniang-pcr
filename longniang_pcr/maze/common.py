"""各子流程共用的几个小动作。"""
from __future__ import annotations

from typing import Any

from longniang_pcr.ops.layout import BOX, NBox
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.maze.loop import Ctx

BEAT = 0.35                 # 点完一下以后歇这么一小下（等动画）


def tap_wait(ctx: Ctx, seen: Seen, box: NBox, label: str, think: bool = False, timeout: float = 6.0) -> str:
    """点一下，然后等这个页面消失（点击生效的标志）。画面已经变了没点成返回 "changed"。"""
    res = ctx.r.tap(seen, box, label, think)
    if res != "changed":
        ctx.r.wait_leave(seen.page, timeout)
    return res


def tap_key(ctx: Ctx, seen: Seen, key: str, label: str, **kw: Any) -> str:
    """点版面表里的一个按钮。"""
    return tap_wait(ctx, seen, BOX[key], label, **kw)


def halt(ctx: Ctx, seen: Seen, tag: str, why: str) -> None:
    """拿不准：存下这一帧，停下交给人。"""
    ctx.log.shot(seen.img, tag, png=True)
    ctx.log.event("halt", why=tag, page=seen.page)
    raise Halt(why)


def names(ctx: Ctx, units: list[int | None]) -> str:
    """一串角色编号 → 给人看的名字。"""
    book = ctx.eyes.names
    return "、".join(book.name(u) for u in units) or "（没有）"


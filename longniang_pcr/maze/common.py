"""各子流程共用的几个小动作。"""
from __future__ import annotations

from typing import Any, Callable
import time

from longniang_pcr.ops.layout import BOX, NBox
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.maze.loop import Ctx

BEAT = 0.35                 # 点完一下以后歇这么一小下（等动画）
RELEASE_WAIT = 4.0          # 补发抬手以后再等页面走这么久


class StableContent:
    """同类别内容进度：至少两眼、跨越判稳时间，且遇到动画/不可信帧即重置。"""
    def __init__(self, page, read, equivalent=lambda a, b: a == b, *, seconds=.30):
        self.page, self.read, self.equivalent = page, read, equivalent
        self.seconds = seconds
        self.last = self.confirmed = None
        self.since = 0.0
        self.count = 0

    def __call__(self, seen):
        value = (self.read(seen) if seen.page == self.page and seen.res.known
                 and not seen.res.wait and not getattr(seen.res, "busy", False) else None)
        if value is None:
            self.last, self.count = None, 0
            return False
        now = time.monotonic()
        if self.last is None or not self.equivalent(self.last, value):
            self.last, self.since, self.count = value, now, 1
        else:
            # 与第一眼比，不允许小变化逐帧漂移成假稳定。
            self.count += 1
            if self.count >= 2 and now - self.since >= self.seconds:
                self.confirmed = value
                return True
        return False


def tap_wait(ctx: Ctx, seen: Seen, box: NBox, label: str, think: bool = False, timeout: float = 6.0, release: bool = True, *, fast: bool = False, opening_navigation: bool = False,
             on_arrival: Callable[[Seen], None] | None = None,
             progress: Callable[[Seen], bool] | None = None,
             same_content: Callable[[Seen], bool] | None = None,
             arrival_ok: Callable[[Seen], bool] | None = None) -> str:
    """点一下，然后等页面消失，或调用方提供的同类别稳定进度（点击生效的标志）。画面已经变了没点成返回 "changed"。
    等够了页面还在：多半是抬手没送进游戏、游戏还当按着。补发一次抬手（还按着就松开、等于点完；没按着什么也不做），再等一会儿；
    还是没走返回 "stuck"——调用的地方别当点成了记账。release=False：点了本来就还是这一页（比如换页签），不补。"""
    res = ctx.r.tap(seen, box, label, think, **({"same_content": same_content} if same_content is not None else {}))
    if res == "changed":
        return res
    flags = {"fast": True} if fast else {}
    if opening_navigation:
        flags["opening_navigation"] = True

    if on_arrival is not None:
        flags["on_arrival"] = on_arrival
    if progress is not None:
        flags["progress"] = progress
    if arrival_ok is not None:
        flags["arrival_ok"] = arrival_ok

    def wait(seconds):
        return ctx.r.wait_leave(seen.page, seconds, **flags)
    if wait(timeout):
        return res
    if res == "tapped" and release:
        ctx.r.release(seen, label)
        if wait(RELEASE_WAIT):
            ctx.log.event("release_worked", page=seen.page, label=label)
            return res
        return "stuck"
    return res


def took(res: str) -> bool:
    """tap_wait 的结果：这一下算不算点成了（画面先变了没点、点了页面一直没走的都不算）。"""
    return res not in ("changed", "stuck")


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


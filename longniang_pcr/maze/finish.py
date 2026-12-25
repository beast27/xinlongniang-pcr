"""子流程：结算。最终首领打完以后的 RESULT 和宝箱开封结果。

走到这里说明这一局打通了（用掉 1 张通行证）。宝箱开出来的遗物只在读得出名字时记一笔（这一局已经结束，只是留个记录）。
"""
from __future__ import annotations

from longniang_pcr.maze import checkpoint
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Seen
from longniang_pcr.ops.vision import settlement_loot as loot
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import BEAT, StableContent, halt, tap_key
from longniang_pcr.maze.depart import note_relics
from longniang_pcr.maze.loop import Ctx, Page
from longniang_pcr.ui import console

CHEST_TAPS = 4


def confirm_settlement(ctx: Ctx) -> None:
    s = ctx.state
    seal = getattr(getattr(ctx, "judge", None), "seal_lap", None)
    if callable(seal):
        seal("settlement")
    if not s.cleared:
        checkpoint.restore_settlement(ctx)
        s.cleared = True
        s.settlement_relics = list(s.relics) if s.settlement_relics is None else s.settlement_relics
        checkpoint.save_settlement(ctx)
        ctx.log.event("settlement_confirmed", game_id=s.game_id, page=s.last_page)


def on_result(ctx: Ctx, seen: Seen) -> None:
    """RESULT：先是「下一步」，分数数完以后是「关闭」。按钮没出来的时候不点。"""
    s = ctx.state
    confirm_settlement(ctx)
    btn = ctx.eyes.result_button(seen.img)
    def read_button(frame):
        if frame.page == "result" and frame.res.known and not frame.res.wait and not getattr(frame.res, "busy", False):
            return ctx.eyes.result_button(frame.img)
        return None

    if btn is None:
        ctx.keep_going()
        ctx.r.wait_leave(seen.page, 3.0, progress=StableContent("result", read_button))
        return
    if btn == "close":
        ctx.log.shot(seen.img, "result_final", png=True)      # 最后的分数页留一张原图
        if s.actual_score is None:
            s.actual_score = ctx.eyes.result_score(seen.img)
            ctx.log.event("result_score", actual=s.actual_score, estimated=s.final_score)
            if s.actual_score is not None:
                checkpoint.save_settlement(ctx)
                ctx.log.say(f"      本局实得 {s.actual_score:,} 分。")
                console.progress(score=f"{s.actual_score:,}")
    def remember_first_chest(frame: Seen) -> None:
        if frame.page == "dlg_chest_result":
            ctx.services.setdefault("initial_chest_frame", frame)

    kwargs = {"on_arrival": remember_first_chest} if btn == "close" else {}
    progress = (StableContent("result", lambda frame: "close" if read_button(frame) == "close" else None)
                if btn == "next" else None)
    tap_key(ctx, seen, "result.btn", "关闭（结算）" if btn == "close" else "下一步（结算）",
            same_content=lambda frame: read_button(frame) == btn, progress=progress, **kwargs)
    if progress is not None and progress.confirmed:
        ctx.keep_going()


def on_chest(ctx: Ctx, seen: Seen) -> None:
    """宝箱开封结果：宝箱一开始是盖着的，点一下翻开，翻开以后才有「确认」。"""
    confirm_settlement(ctx)
    opened = ctx.eyes.chest_open(seen.img)
    if not ctx.services.get("initial_chest_checked"):
        ctx.services["initial_chest_checked"] = True
        first = ctx.services.pop("initial_chest_frame", None)
        if first is None and ctx.came_from == "result":
            first = seen
        if (ctx.state.initial_gold_chests is None and first is not None
                and not (opened if first is seen else ctx.eyes.chest_open(first.img))):
            count = loot.initial_gold_count(first.img)
            if count is not None:
                ctx.state.initial_gold_chests = count
                checkpoint.save_settlement(ctx)
        ctx.log.event("settlement_initial_gold", count=ctx.state.initial_gold_chests)
    if opened:
        ctx.log.shot(seen.img, "chest_result", png=True)
        note_relics(ctx, ctx.eyes.relic_names_in(seen.img) or [])
        tap_key(ctx, seen, "chest.ok", "确认（宝箱开封结果）")
        ctx.services.pop("chest_taps", None)
        return
    n = ctx.services["chest_taps"] = ctx.services.get("chest_taps", 0) + 1
    if n > CHEST_TAPS:
        halt(ctx, seen, "chest_stuck", f"宝箱开封结果点了 {CHEST_TAPS} 次还没出现「确认」，停下")
    ctx.keep_going()
    ctx.r.tap(seen, BOX["chest.open"], "点一下翻开宝箱")
    ctx.r.pause(1.2 + BEAT)


PAGES = {
    "result": Page(on_result, stage=INSIDE, same_limit=8),
    "dlg_chest_result": Page(on_chest, stage=INSIDE, same_limit=6),
}

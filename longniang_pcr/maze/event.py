"""子流程：事件。公会管理协会二选一问判断模块；其余的事件照事件表（data/events.json）里的默认选法。

没见过的事件、选项个数对不上的事件不乱点：存下画面停下（设置里 unknown_event = "first" 时先选第 1 项往下走）。
「再较量一次」一律选左边收手，不押金币。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from longniang_pcr.maze import events
from longniang_pcr.judge import Choice
from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_key, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

EVENT_NAMES = {"arena": "斗技场", "lost": "迷路", "box": "箱子", "tablet": "石板", "guild_office": "公会管理协会",
               "venue": "活动会场出现了魔物（纯）", "picnic": "郊游做料理", "picnic2": "郊游做料理（做好了）",
               "slot2": "再较量一次", "slot": "老虎机（要挑战吗）", "janken": "石头剪刀布"}
EVENT_OPTIONS = {"arena": 2, "lost": 2, "box": 2, "tablet": 3, "guild_office": 2, "venue": 2, "picnic": 1, "picnic2": 2, "slot2": 2,
                 "janken": 3, "slot": 1}
BUTTON_WAITS = 6


def load_defaults(data_dir: Path) -> dict[str, int]:
    """事件表里每个事件默认选第几项（从 1 数）。表里没写的事件选第 1 项。"""
    out: dict[str, int] = {}
    try:
        for e in json.loads((data_dir / "events.json").read_text(encoding="utf-8")).get("events", []):
            pick = (e.get("default") or {}).get("pick")
            if isinstance(pick, int):
                out[e["id"]] = pick
    except (OSError, ValueError):
        pass
    return out


def _unsure(ctx: Ctx, seen: Seen, btns: list, what: str) -> None:
    """拿不准选哪个：存下画面。设置里 unknown_event = "first" 就先选第 1 项往下走，否则停下。"""
    ctx.log.shot(seen.img, "event_unsure", png=True)
    if ctx.cfg["maze"].get("unknown_event") == "first" and btns:
        ctx.log.say(f"      {what}。先选第 1 项往下走；画面已记录到截图日志缓存。")
        ctx.log.event("choice", **events.choice(种类="事件", 层=ctx.state.area, 候选=[what], 选=0, 谁定的="默认", 模拟=None,
                                                理由="拿不准，选第 1 项", 耗时=0.0))
        tap_wait(ctx, seen, btns[0], f"选择（{what}，先选第 1 项）", think=True)
        return
    halt(ctx, seen, "event_unsure", f"{what}，停下")


def on_event(ctx: Ctx, seen: Seen) -> None:
    s, t = ctx.state, ctx.state.tmp
    btns = ctx.eyes.choose_buttons(seen.img)
    if not btns:
        t.choice_tries += 1
        if t.choice_tries > BUTTON_WAITS:
            halt(ctx, seen, "event_no_button", "「触发事件」页面上没找到「选择」按钮，停下")
        ctx.keep_going()
        ctx.r.pause(0.6)
        return
    ev = ctx.eyes.event(seen.img)
    if ev is None:
        ctx.log.event("event_unknown", options=len(btns))
        _unsure(ctx, seen, btns, "这个事件还没见过")
        return
    name = EVENT_NAMES.get(ev, ev)
    if len(btns) != EVENT_OPTIONS.get(ev, len(btns)):
        halt(ctx, seen, "event_options", f"事件「{name}」应该有 {EVENT_OPTIONS[ev]} 个选项，画面上找到 {len(btns)} 个，停下")
    if ev == "guild_office":
        roles = ctx.eyes.office_roles(seen.img)
        if any(r is None for r in roles):
            _unsure(ctx, seen, btns, "事件「公会管理协会」这一组职能没认出来")
            return
        ch: Any = ctx.judge.pick_event(s, roles)
        pick, why = ch.index, f"{' / '.join(roles)} 里{ch.by}选{roles[ch.index]}。{ch.reason}"
    else:
        defaults = ctx.services.get("event_defaults") or {}
        pick = int(defaults.get(ev, 1)) - 1
        if ev in ("slot2", "picnic2"):
            pick = 0                             # 到这里收手：不押金币、不接着做
        ch = Choice(pick, by="规则", reason="事件表里的默认选法")
        why = f"照事件表选第 {pick + 1} 项"
        roles = [f"第 {i + 1} 项" for i in range(len(btns))]
    if not 0 <= pick < len(btns):
        halt(ctx, seen, "event_pick", f"事件「{name}」要选第 {pick + 1} 项，但画面上只有 {len(btns)} 个选项，停下")
    ctx.log.say(f"      事件「{name}」：{why}")
    ctx.log.event("choice", **events.choice(种类="事件", 层=s.area, 候选=[ev, *roles], 选=pick, 谁定的=ch.by, 模拟=ch.sims, 理由=ch.reason,
                                            耗时=ch.seconds))
    if tap_wait(ctx, seen, btns[pick], f"事件「{name}」：选第 {pick + 1} 项", think=True) != "changed":
        t.choice_tries = 0


def on_scene(ctx: Ctx, seen: Seen) -> None:
    tap_key(ctx, seen, "scene.skip", "跳过演出")


def on_no_reward(ctx: Ctx, seen: Seen) -> None:
    """标题「确认」、正文只有一句「无法获得报酬。」、下面一个「确认」的提示框（事件里选了收手以后弹的）。"""
    tap_key(ctx, seen, "notice.ok", "确认（提示「无法获得报酬」，只有这一个按钮）")


PAGES = {
    "event": Page(on_event, stage=INSIDE, same_limit=6),
    "scene": Page(on_scene, stage=INSIDE),
    "dlg_no_reward": Page(on_no_reward, stage=INSIDE),
}

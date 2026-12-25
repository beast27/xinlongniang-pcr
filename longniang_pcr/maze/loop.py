"""小循环：看一眼 → 认出是哪个页面 → 交给那个页面的处理器做一步 → 再看。

流程不预设下一步该到哪，只看当前画面是什么，所以中途被打断（玩家自己点了几下、换日、掉线）以后能接着走。
这里不认识任何具体的页面：页面归哪个子流程管，由各子流程模块的 PAGES 表登记（见 table.py）。
"""
from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any, Callable

from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Halt, Runner, Seen
from longniang_pcr.maze.state import CONFIRMED, DEPARTED, INSIDE, LapResult, RunState

SAME_DEFAULT = 3            # 同一个页面上做了这么多步画面都没变就停（多半按钮是灰的，或者点的位置不对）
OPENING_UNKNOWN_TIMEOUT = 90.0
PHASES = {
    "map": "map", "dlg_move": "map", "dlg_monster": "map",
    "dlg_team": "team", "battle_ready": "team", "dlg_sort": "team",
    "battle": "battle", "win": "battle", "win_next": "battle", "lose": "battle",
    "dlg_shop": "shop", "dlg_buy": "shop", "dlg_bought": "shop", "dlg_refresh": "shop", "dlg_shop_exit": "shop",
    "result": "settlement", "dlg_chest_result": "settlement",
    "lab_home": "entry", "home": "entry", "adventure": "entry", "dlg_guild": "entry", "dlg_depart_reward": "entry",
}


@dataclass
class Ctx:
    """处理器拿到的全部东西：运行器、这一局的状态、选项、设置，和后面阶段接进来的判断模块。"""
    r: Runner
    state: RunState
    opts: RunOptions
    cfg: dict[str, Any]
    judge: Any = None                            # 判断模块（judge.Judge）：编队、选人、选遗物只问它
    eyes: Any = None                             # 从画面上读东西（maze.eyes.Eyes）
    recovery: Any = None                         # 挂机恢复（afk.Recovery）；None = 没开「换日 / 掉线后自己走回迷宫」
    services: dict[str, Any] = field(default_factory=dict)     # 公会成绩这类一次运行只开一份的东西
    fresh: bool = False                          # 处理器说「这一步画面没变是正常的」（比如在名单里翻页）：这一轮不计入原地不动
    came_from: str = ""                          # 上一步处理的是哪个页面（"" = 这一局的第一步）
    entering_opening: bool = False                # 刷到一局以后，模拟器还在回迷宫的路上

    @property
    def log(self) -> Any:
        return self.r.log

    def keep_going(self) -> None:
        self.fresh = True


Handler = Callable[[Ctx, Seen], "LapResult | None"]


@dataclass(frozen=True)
class Page:
    """一个页面的登记：谁处理、一局走到哪一步以后才许碰它、原地最多做几步。"""
    handle: Handler
    stage: int = 0
    same_limit: int = SAME_DEFAULT


def mark_rejoin(ctx: Ctx) -> None:
    """挂机恢复开始往回走了（换日、连接出错、退回标题画面、闪退重启，哪种原因都一样），而这一局已经出发、还没结束：
    记下「正在走回这一局」——主页、冒险页才许点，回到迷宫首页点「出发」接着打，通行证张数不比（换日会多发一张）。
    以前只有「日期变更」那个页面记这一笔：一局打到一半掉线、闪退回到标题画面，走到主页就当成“没想到会到这里”停下了（2026-12-04 查出来的）。"""
    rec, s = ctx.recovery, ctx.state
    if rec is None or not getattr(rec, "recovering", False) or s.rejoin or s.ended or s.stage < DEPARTED:
        return
    s.rejoin, s.pass_unsure = True, True
    if getattr(getattr(ctx, "opts", None), "fast_mode", False):
        s.invalidate_fast_inputs()
    for key in ("opening_map", "opening_map_shadow", "opening_quest_shadow"):
        ctx.services.pop(key, None)
    if ctx.judge is not None and hasattr(ctx.judge, "invalidate_boss"):
        ctx.judge.invalidate_boss(s.game_id)
    if s.fight is not None and s.fight.kind == "boss" and not s.fight.started and (
            s.area == 5 or s.area in s.opening_bosses):
        s.fight.quest, s.fight.enemy, s.fight.enemy_read = None, None, False
        s.fight.teams, s.fight.reserve = [], []
    if s.opening_bosses:
        s.tmp.scout_step = 1 if s.area > 3 else 0
        s.tmp.scout_wait, s.tmp.scout_miss = False, 0
        ctx.services["scout_after_rejoin"] = True
        s.opening_bosses.clear()
    if s.map_source == "server":
        s.area_map, s.route, s.mid_area, s.map_source = None, None, True, ""
    sync = getattr(ctx.judge, "sync_route", None)
    if callable(sync):
        sync(s, single=ctx.opts.boss3)
    if "shop" in ctx.services:
        from longniang_pcr.maze.shop import interrupt_purchase
        interrupt_purchase(ctx)
    ctx.log.event("rejoin", stage=s.stage, why=getattr(rec, "why", ""))


def take_over(ctx: Ctx, seen: Seen, why: str) -> None:
    """勾了「接着打进行中的一局」、一开始画面就停在一局里面（地图、战斗结果、奖励这些页面）：从这里接手。
    前面走过的格子、手里的遗物和名单都没看到：区域按地图上的数字来，遗物照「现在的状况」重读，名单进了队伍编组再认，通行证不比。"""
    s = ctx.state
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    s.history_unseen = True
    if getattr(getattr(ctx, "opts", None), "fast_mode", False):
        s.invalidate_fast_inputs()
        s.relics_seen = False
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    ctx.log.say(f"      {why}")
    ctx.log.event("takeover", stage=s.stage, page=seen.page)
    ctx.keep_going()


class Loop:
    def __init__(self, ctx: Ctx, pages: dict[str, Page]):
        self.ctx, self.pages = ctx, pages

    def run(self) -> LapResult:
        ctx, r = self.ctx, self.ctx.r
        with ExitStack() as opening:
            if ctx.services.get("prepared_opening"):
                opening.callback(setattr, ctx, "entering_opening", False)
                ctx.entering_opening = True
                if ctx.recovery is not None:
                    opening.callback(setattr, ctx, "recovery", ctx.recovery)
                    opening.callback(setattr, r, "recovery", r.recovery)
                    ctx.recovery = r.recovery = ctx.recovery.for_opening()
            return self._run(opening)

    def _run(self, opening: ExitStack) -> LapResult:
        from longniang_pcr.maze.map import observe_move
        from longniang_pcr.maze.reward import observe_reward_flow

        ctx, r = self.ctx, self.ctx.r
        check_sim = ctx.services.get("check_sim")
        t0, last, same = time.time(), "", 0
        ctx.came_from = prev = ""
        while True:
            if check_sim is not None:
                check_sim()
            seen = r.observe(unknown_timeout=OPENING_UNKNOWN_TIMEOUT) if ctx.entering_opening else r.observe()
            ctx.state.last_page = seen.page
            phase = "settlement" if ctx.state.cleared else PHASES.get(seen.page, "reward_or_event")
            if hasattr(r.log, "game_phase"):
                r.log.game_phase(phase, seen.page)
            mark_rejoin(ctx)
            entry = self.pages.get(seen.page)
            if ctx.services.get("prepared_opening") and seen.page in ("dlg_depart_reward", "dlg_pick3"):
                ctx.state.stage = max(ctx.state.stage, CONFIRMED)
            if (entry is not None and ctx.state.stage < CONFIRMED <= entry.stage and getattr(ctx.opts, "resume", False)
                    and not ctx.state.rejoin):                # 接着打：上次在战斗结果、奖励这些页面上停的（2026-12-04 真机：停止键按在战斗中）
                take_over(ctx, seen, f"有一局正在进行中，画面停在「{seen.res.name}」上；这一次勾了「接着打进行中的一局」，从这里接手："
                                     "前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
            if entry is None or ctx.state.stage < entry.stage:
                r.log.shot(seen.img, f"unexpected_{seen.page}", png=True)
                r.log.event("halt", why="unexpected", page=seen.page, stage=ctx.state.stage)
                raise Halt(f"这一步没想到会出现「{seen.res.name}」，停下")
            ctx.came_from, prev = prev, seen.page
            observe_reward_flow(ctx, seen)
            if seen.page != "dlg_join":
                ctx.state.tmp.join_done, ctx.state.tmp.join_tries = False, 0
                ctx.services.pop("join_receipt", None)
                ctx.services.pop("join_recheck", None)
            if seen.page != "dlg_items":
                ctx.state.tmp.items_read = False
            if seen.page in ("result", "dlg_chest_result"):
                from longniang_pcr.maze.finish import confirm_settlement
                confirm_settlement(ctx)
            elif seen.page == "dlg_items" and ctx.state.took_over and getattr(ctx.opts, "resume", False):
                from longniang_pcr.maze.checkpoint import restore_settlement
                restore_settlement(ctx)
            if check_sim is not None:
                check_sim()
            same = same + 1 if seen.page == last else 1
            last = seen.page
            if same > entry.same_limit:
                r.log.shot(seen.img, f"stuck_{seen.page}", png=True)
                r.log.event("halt", why="same_page", page=seen.page, steps=same - 1)
                raise Halt(f"在「{seen.res.name}」上做了 {same - 1} 步画面都没变（按钮可能是灰的，或者这个页面处理得不对），停下")
            ctx.fresh = False
            if seen.page != ctx.came_from:
                ctx.state.tmp.settle_tries = 0
            observe_move(ctx, seen)
            result = entry.handle(ctx, seen)
            if ctx.entering_opening and (seen.page in ("dlg_depart_reward", "dlg_pick3") or ctx.state.stage >= INSIDE):
                if ctx.recovery is not None and ctx.recovery.recovering:
                    ctx.recovery.done(seen.res.name)
                ctx.services.pop("refresh_opening", None)
                opening.close()
            if ctx.fresh:
                last, same = "", 0
            if result is not None:
                result.seconds = round(time.time() - t0, 1)
                result.state = ctx.state.snapshot()
                r.log.event("lap_end", ok=result.ok, cleared=result.cleared, at_final=result.at_final, restart=result.restart,
                            hold=result.hold, why=result.why, seconds=result.seconds)
                return result

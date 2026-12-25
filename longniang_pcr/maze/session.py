"""外圈：照排队表一局一局打。每一局新建一份状态、跑小循环，再按这一局怎么结束的决定重开、打下一局还是停下。

排队表每行一个公会和局数，打完一行再打下一行；成功打完（打掉最终首领、结算）才算一局。
不勾「使用门票」时只打第一行的一局，走到最终首领跟前停下。「刷分」这一行每一局现挑平均估分最高的公会。
"""
from __future__ import annotations

import dataclasses
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any

from longniang_pcr.ui import console
from longniang_pcr.maze import guilds as GD
from longniang_pcr.maze import checkpoint, opening, openingmap, team
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Halt, Runner
from longniang_pcr.maze.score import shortfall
from longniang_pcr.maze.state import CONFIRMED, LapResult, RunState
from longniang_pcr.maze.loop import Ctx, Loop, Page

KIND_CN = {"normal": "普通", "extreme": "极难", "boss": "首领"}
NO_ANSWER_LIMIT = 2          # 连续这么多局因为判断模块给不出队而撤退：停下（多半是模拟程序或账号数据出了问题）


@dataclass
class Row:
    """一趟（一次出发）一行，最后写小结用。"""
    n: int
    guild: str
    result: str
    minutes: float
    moves: int
    wins: dict[str, int]
    losses: int
    score: int | None
    actual_score: int | None = None


@dataclass
class Outcome:
    code: int = 0                                # 0 = 正常结束；1 = 出了岔子（通行证对不上）
    ending: str = "跑完了"
    rows: list[Row] = field(default_factory=list)
    cleared: int = 0
    stopped: bool = False
    stop_phase: str = "尚未确认本局是否开始或结算"


class Session:
    def __init__(self, runner: Runner, pages: dict[str, Page], opts: RunOptions, cfg: dict[str, Any], judge: Any, eyes: Any,
                 guild_book: Any = None, recovery: Any = None, shared: dict[str, Any] | None = None):
        self.r, self.pages, self.opts, self.cfg = runner, pages, opts, cfg
        self.judge, self.eyes, self.guild_book, self.recovery = judge, eyes, guild_book, recovery
        self.shared = dict(shared or {})         # 每一局都要的不变的东西（事件表的默认选法）
        self.soak = int(self.shared.get("soak") or 0)        # 只在开发时：连跑测试要连着成几次（0 = 不是连跑测试）
        self.out = Outcome()
        self.opening_account_revision: str | None = None
        self.trips = 0                           # 出发过几次（重开的也算）
        self.no_answer = 0                       # 连续几局因为判断模块给不出队而撤退
        self.base = (runner.limits.max_taps, runner.limits.max_seconds) if getattr(runner, "limits", None) else None

    @property
    def log(self) -> Any:
        return self.r.log

    # ---------------------------------------------------------------- 排队表
    def plan(self) -> list[tuple[str, int]]:
        """这一次要打的：[(公会或「刷分」, 局数), …]。没勾「使用门票」只打第一行的一局。"""
        queue = [(str(g), int(n)) for g, n in self.opts.queue] or [(GD.SCORE, 1)]
        return queue if self.opts.spend else [(queue[0][0], 1)]

    def _guild(self, want: str) -> str:
        if want != GD.SCORE:
            self.log.say(f"  公会：{want}。")
            return want
        if self.guild_book is None:
            self.log.say(f"  公会：{GD.SCORE_DEFAULT}（刷分的默认公会）。")
            return GD.SCORE_DEFAULT
        guild, why = self.guild_book.pick_for_score()
        self.log.say(f"  这一局打「{guild}」：{why}。")
        return guild

    # ---------------------------------------------------------------- 一局
    def _prepare_opening(self, ctx: Ctx) -> None:
        opts, state = ctx.opts, ctx.state
        if not opts.brush_before:
            return
        if opts.resume:
            ctx.services["resume_only"] = True
            return
        if hasattr(self.log, "game_phase"):
            self.log.game_phase("opening_reroll", "")
        seen = self.r.observe()
        state.last_page = seen.page
        if seen.page not in ("home", "adventure", "lab_home"):
            raise Halt("请先把游戏切到主页、冒险页或迷宫首页。已有一局时可以选「接着打」")
        if seen.page == "lab_home":
            state.passes_before = self.eyes.passes(seen.img)
        try:
            opening.preflight(opts, self.shared["enemies"], int(self.cfg["maze"]["difficulty"]), require_installed=False)
            if self.opening_account_revision is None:
                self.opening_account_revision = opening.load_login().revision
            snapshot = {}
            if not opening.run_worker(opts, state.guild, self.r.stop, until_match=True,
                                      account_revision=self.opening_account_revision, snapshot=snapshot):
                raise opening.OpeningError("刷开局未成功，请查看上面的输出")
        except (opening.OpeningError, OSError) as exc:
            raise Halt(str(exc)) from exc
        checkpoint.discard(ctx)
        if snapshot:
            snapshot["game_id"] = state.game_id
            ctx.services["opening_map"] = snapshot
            ctx.services["opening_boss_handoff"] = (self.opening_account_revision, time.monotonic())
            ctx.services["opening_boss_hands"] = team._hands(ctx)
        self.log.event("opening_map_handoff", game_id=state.game_id, available=bool(snapshot),
                       nodes=len(snapshot.get("blocks", ())), snapshot=snapshot or None,
                       quest_coverage=openingmap.quest_coverage(snapshot) if snapshot else {})
        ctx.services["prepared_opening"] = True
        ctx.services["refresh_opening"] = seen.page == "lab_home"
        state.pass_unsure = state.passes_before is None
        self._reset_limits()
        self.log.say("  正在进入刷到的一局。刷开局触发的重登录会单独处理。若游戏要求手动登录，请用同一账号。")

    def _trip(self, guild: str, lap: int, laps: int, resume: bool) -> LapResult:
        """出发一次：新的状态、新的记录文件夹，跑到这一局交出结果。"""
        self.trips += 1
        if self.trips > 1:
            self.log.new_lap()
            self.r.last_action_shot = None  # 上一局的截图引用不能进入这一局
            self._reset_limits()
        state = RunState(lap=self.trips, guild=guild)
        self.out.stop_phase = stop_phase(state)
        opts = dataclasses.replace(self.opts, resume=resume)
        ctx = Ctx(self.r, state, opts, self.cfg, judge=self.judge, eyes=self.eyes, recovery=self.recovery, services=dict(self.shared))
        console.progress(guild=guild, lap=lap, laps=laps, area=1, wins=0, losses=0, score="")
        bg_cpu = getattr(self.judge, "background_cpu", 0.0)
        bg_steps = dict(getattr(self.judge, "background_steps", {}))
        if hasattr(self.log, "begin_timing"):
            self.log.begin_timing()
        meter = None
        process_resources = {}
        try:
            from longniang_pcr.sim.process_meter import LapProcessMeter
            from longniang_pcr.sim.simulator import Simulator
            sim = getattr(self.judge, "sim", None)
            if isinstance(sim, Simulator):
                try:
                    meter = LapProcessMeter(sim, lambda: (getattr(self.log, "timing", None) or {}).get("phase"))
                    meter.start()
                except Exception:  # 性能采样失败不影响游戏
                    meter = None
            begin = getattr(self.judge, "begin_lap", None)
            if callable(begin):
                begin()
            if getattr(self.judge, "fast_mode", False):
                self.judge.fast_hand_count = lambda: team._hands(ctx)
            self._prepare_opening(ctx)
            if opts.brush_before and not opts.resume and hasattr(self.log, "game_phase"):
                self.log.game_phase("entry", "")
            self.log.event("lap", guild=guild, lap=lap, of=laps, trip=self.trips, options=opts.to_dict())
            state.game_started, state.game_at = time.monotonic(), time.time()
            res = Loop(ctx, self.pages).run()
        except (Exception, KeyboardInterrupt) as exc:
            self.out.stop_phase = stop_phase(state)
            self._record_game(state, reason=str(exc))
            if state.cleared and not state.settlement_recorded:
                self.out.cleared += 1
                self._row(state.guild, state, LapResult(cleared=True, actual_score=state.actual_score,
                          score=state.final_score, seconds=time.monotonic() - state.game_started))
                checkpoint.save_settlement(ctx, recorded=True)
            raise
        finally:
            if self.judge is not None:
                self.judge.stop_precompute()     # 这一局结束了：没算完的预算作废
                if getattr(self.judge, "fast_mode", False):
                    self.judge.fast_hand_count = None
            if meter is not None:
                try:
                    process_resources = meter.finish()
                except Exception:
                    process_resources = {"error": "资源采样汇总失败"}
            if hasattr(self.log, "end_timing"):
                self.log.end_timing(game_id=state.game_id, guild=state.guild, cleared=state.cleared,
                                    actual_score=state.actual_score, threshold=opts.settle,
                                    background_cpu_s=getattr(self.judge, "background_cpu", 0.0) - bg_cpu,
                                    background_steps={k: n - bg_steps.get(k, 0)
                                                      for k, n in getattr(self.judge, "background_steps", {}).items()},
                                    resource_work=(self.judge.resource_summary() if callable(getattr(self.judge, "resource_summary", None))
                                       else {}), process_resources=process_resources)
            if state.game_started and (opts.brush_before or ctx.services.get("opening_map_areas")):
                quests = ctx.services.get("opening_shadow_counts", {})
                self.log.event("opening_map_summary", game_id=state.game_id,
                               areas=ctx.services.get("opening_map_areas", {}), generic_sims_saved=0,
                               quests={kind: {**counts, "provided_rate": counts["provided"] / counts["seen"],
                                              "match_rate": counts["matched"] / counts["compared"] if counts["compared"] else None}
                                       for kind, counts in quests.items()},
                               seconds=time.monotonic() - state.game_started)
        self._record_game(state, res)
        self.out.stop_phase = stop_phase(state)
        if not state.settlement_recorded:
            if res.cleared and not self.soak:
                self.out.cleared += 1
            self._row(state.guild, state, res)
        return res

    def _record_game(self, state: RunState, result: LapResult | None = None, reason: str = "") -> None:
        if state.settlement_recorded:
            return
        if state.stage < CONFIRMED and not (state.moves or state.cleared or state.hud.chars is not None):
            return
        inventory = state.relics if state.settlement_relics is None else state.settlement_relics
        catalog = getattr(self.judge, "gd", None)
        strength = catalog.relic_strength(inventory) if catalog is not None and state.hud.relics == len(inventory) else None
        elapsed = result.seconds if result is not None else time.monotonic() - state.game_started
        cleared = result.cleared if result is not None else state.cleared
        status = "通关" if cleared else "中断" if result is None else "暂停" if result.hold else "未通关"
        if result is not None:
            reason = ("停在最终首领前" if result.hold else "撤退重打" if state.settled == "redo" else result.why)
        partial = state.took_over and state.played_before is None
        game = {"id": state.game_id, "number": self.trips, "at": state.game_at or time.time() - elapsed, "guild": state.guild,
                "cleared": cleared, "result": status, "reason": reason,
                "actual_score": result.actual_score if result is not None else state.actual_score,
                "characters": state.hud.chars, "relics": state.hud.relics, "strength": strength,
                "seconds": round((state.played_before or 0) + elapsed, 1), "partial": partial,
                "bosses": {str(area): name for area, name in state.defeated_bosses.items()}}
        if cleared:
            gold = state.initial_gold_chests
            game["initial_gold_chests"] = gold
            gold_text = f"{gold} 个" if gold is not None else "未确认（不按 0 计）"
            self.log.say(f"  本局初始金箱：{gold_text}。")
        self.log.event("game_summary", **game)
        console.progress(stats_game=game)

    def _reset_limits(self) -> None:
        """下一局：点击和时间的额度从头算，「疲劳」也清零。"""
        r = self.r
        r.t0, r.taps = time.time(), 0
        if getattr(r, "human", None) is not None:
            r.human.t0 = time.time()
        if self.base is not None:
            r.limits.max_taps, r.limits.max_seconds = self.base

    def _row(self, guild: str, s: RunState, res: LapResult) -> None:
        redo = s.settled == "redo"
        result = ("打通了" if res.cleared else "停在最终首领跟前" if res.hold else "没到分，撤退重打" if redo
                  else f"撤退（{res.why or '没写原因'}）")
        shown = "（接手的一局）" if s.took_over else guild
        self.out.rows.append(Row(len(self.out.rows) + 1, shown, result, res.seconds / 60.0, len(s.moves),
                                 dict(s.wins), s.losses, res.score, res.actual_score))
        route = " → ".join(KIND_CN.get(m, m) for m in s.moves) or "（一格都没走）"
        self.log.say("")
        self.log.say(f"  走过的格子：{route}")
        if res.actual_score is not None:
            self.log.say(f"  实得 {res.actual_score:,} 分，{shortfall(res.actual_score)}。")
        elif (res.cleared or res.at_final) and res.score:
            self.log.say(f"  这一局要是把最终首领打掉，最终分数是 {res.score:,}（角色 {s.hud.chars}、遗物 {s.hud.relics}，"
                         f"普通战 {s.score_wins['normal']} 场、极难 {s.score_wins['extreme']} 场），{shortfall(res.score)}。")
        if (res.cleared or res.at_final) and not s.history_unseen and self.guild_book is not None:
            score = res.actual_score if res.actual_score is not None else res.score
            self.guild_book.record(guild, score, res.seconds / 60.0, "cleared" if res.cleared else "final",
                                   "actual" if res.actual_score is not None else "estimate")
            self.guild_book.save()

    def _rest(self) -> None:
        """局与局之间歇一会儿。"""
        try:
            lo, hi = (float(v) for v in self.cfg["maze"].get("rest_between", [20, 60])[:2])
        except (TypeError, ValueError):
            lo, hi = 20.0, 60.0
        if hi > 0:
            secs = random.uniform(max(0.0, lo), max(lo, hi))
            self.log.say("")
            self.log.say(f"  歇 {secs:.0f} 秒再开下一局。")
            self.r.stop.sleep(secs)

    # ---------------------------------------------------------------- 连跑测试（只在开发时）
    def run_soak(self) -> Outcome:
        """十个公会轮着来，不用门票，每一局走到最终首领跟前就撤退：每个公会至少成一次，而且最后连着 soak 次都没出问题才算完。
        哪些公会成过存在 soak_file 里：中途停下、修好以后接着跑，成过的公会不用重来；连着的次数每次从头数。"""
        out, mz = self.out, self.cfg["maze"]
        path = self.shared.get("soak_file")
        try:
            done = [g for g in json.loads(path.read_text(encoding="utf-8")).get("done", []) if g in GD.NAMES]
        except (AttributeError, OSError, ValueError):
            done = []
        streak = restarts = 0
        resume = bool(self.opts.resume)
        cap = int(mz["max_restarts_reroll"])
        while len(done) < len(GD.NAMES) or streak < self.soak:
            left = [g for g in GD.NAMES if g not in done]
            guild = left[0] if left else GD.NAMES[self.trips % len(GD.NAMES)]
            self.log.say("")
            self.log.say(f"  —— 连跑测试：这一局打「{guild}」（成过的公会 {len(done)} / {len(GD.NAMES)}，连着成了 {streak} 次，要 {self.soak} 次）——")
            res = self._trip(guild, len(done) + 1, len(GD.NAMES), resume)
            resume = False
            s = res.state or {}
            if not res.ok:
                if hasattr(self.log, "dump_recent"):
                    self.log.dump_recent("ticket_mismatch")
                out.code, out.ending = 1, "停下了：门票对不上" + (f"（{res.pass_note}）" if res.pass_note else "")
                return out
            if s.get("settled") == "soak":
                if s.get("took_over"):           # 接手的那一局前面出过问题，是哪个公会也不知道，不算数
                    self.log.say("  连跑测试：接手的这一局走到最终首领跟前了，不计数。")
                else:
                    streak, restarts = streak + 1, 0
                    out.cleared += 1
                    if guild not in done:
                        done.append(guild)
                    self.log.say(f"  ✓ 连跑测试：「{guild}」走到最终首领跟前，没出问题（用时 {res.seconds / 60:.0f} 分钟）。")
                    if path is not None:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps({"done": done, "streak": streak, "at": time.strftime("%Y-%m-%d %H:%M")}, ensure_ascii=False),
                                        encoding="utf-8")
                self._rest()
                continue
            self.log.say(f"  这一趟撤退了：{res.why or '没写原因'}。")
            if not res.restart:
                if hasattr(self.log, "dump_recent"):
                    self.log.dump_recent("soak_failed")
                out.ending = f"连跑测试停下了：{res.why or '撤退了'}"
                return out
            restarts += 1
            if restarts > cap:
                if hasattr(self.log, "dump_recent"):
                    self.log.dump_recent("soak_retry_limit")
                out.ending = f"连跑测试：「{guild}」重开了 {cap} 次还没走到最终首领跟前，停下了"
                return out
        out.ending = f"连跑测试完成：十个公会都走到过最终首领跟前，最后连着 {streak} 次没出问题"
        return out

    # ---------------------------------------------------------------- 一次运行
    def run(self) -> Outcome:
        if self.soak:
            return self.run_soak()
        out, opts, mz = self.out, self.opts, self.cfg["maze"]
        max_restarts = int(mz["max_restarts_reroll"] if opts.any_reroll() else mz["max_restarts"])
        miss_cap = max(1, int(mz.get("settle_max_tries", 30)))
        plan = self.plan()
        total = sum(n for _g, n in plan)
        lap, resume = 1, bool(opts.resume)       # 「接着打进行中的一局」只对这一次的第一局有用
        for want, n in plan:
            done = restarts = misses = 0
            while done < n:
                if lap > 1 or restarts or misses:
                    self.log.say("")
                    self.log.say(f"  —— 第 {lap} 局（这一次一共打 {total} 局，成功打完才算）——" if not (restarts or misses)
                                 else f"  —— 第 {lap} 局再来一次（已经重开 {restarts} 次，上限 {max_restarts}；没到分 {misses} 局，上限 {miss_cap}）——")
                guild = self._guild(want)
                res = self._trip(guild, lap, total, resume)
                resume = False
                s = res.state or {}
                console.progress(restarts=restarts + misses + (1 if res.restart else 0))
                self.no_answer = self.no_answer + 1 if s.get("no_answer") else 0
                if self.no_answer >= NO_ANSWER_LIMIT:
                    self.log.say(f"  ! 连续 {self.no_answer} 局判断模块都拿不出能上场的队，先停下：看一下模拟程序是否正常、账号数据是否需要更新。")
                    if hasattr(self.log, "dump_recent"):
                        self.log.dump_recent("no_answer_limit")
                    out.ending = f"连续 {self.no_answer} 局判断模块没有给出能上场的队，停下了"
                    return out
                if not res.ok:
                    self.log.say("  ! 回到迷宫首页以后门票（通行证）对不上" + (f"：{res.pass_note}" if res.pass_note else "") + "。请看一眼游戏里的门票数量。")
                    if hasattr(self.log, "dump_recent"):
                        self.log.dump_recent("ticket_mismatch")
                    out.code, out.ending = 1, "停下了：门票对不上"
                    return out
                if res.cleared:
                    done, lap, restarts, misses = done + 1, lap + 1, 0, 0
                    if s.get("settlement_recorded"):
                        self.log.say(f"  第 {lap - 1} 局的结算流程已收尾，沿用先前的通关记录。")
                        continue
                    points = (f"实得 {res.actual_score:,}" if res.actual_score is not None
                              else f"估分 {res.score:,}" if res.score is not None else "")
                    if points and opts.settle:
                        points += f"，分数线 {opts.settle:,}"
                    self.log.say(f"  ✓ 第 {lap - 1} 局打完了：最终首领打掉、已经结算，用了 1 张门票"
                                 + (f"（{points}）" if points else "")
                                 + f"；用时 {res.seconds / 60:.0f} 分钟。")
                    if lap <= total:
                        self._rest()
                    continue
                if res.hold:
                    self.log.say(f"  ✓ {res.why}。")
                    self.log.say("    工具到这里就不点了。")
                    out.ending = "停在最终首领跟前，交给你了"
                    return out
                if s.get("settled") == "redo":
                    misses += 1
                    self.log.say(f"  这一局没到分（估分 {res.score or 0:,}，分数线 {opts.settle:,}）：已经撤退，门票没用，不算一局。")
                    if misses >= miss_cap:
                        self.log.say(f"  已经有 {misses} 局没到分了，到上限（设置里的 maze.settle_max_tries）了，先停在这里。分数线是不是定高了？")
                        out.ending = f"{misses} 局都没到 {opts.settle:,} 分，停下了"
                        return out
                    continue
                self.log.say(f"  这一趟撤退了：{res.why or '没写原因'}" + (f"；门票：{res.pass_note}" if res.pass_note else "") + "。")
                if not res.restart:
                    if hasattr(self.log, "dump_recent"):
                        self.log.dump_recent("retreat_failed")
                    out.ending = f"撤退了（{res.why or '没写原因'}），停下了"
                    return out
                restarts += 1
                if restarts > max_restarts:
                    self.log.say(f"  已经重开 {max_restarts} 次，到上限了，先停在这里。")
                    if hasattr(self.log, "dump_recent"):
                        self.log.dump_recent("retry_limit")
                    out.ending = f"重开了 {max_restarts} 次还没打成，停下了"
                    return out
        out.ending = (f"{total} 局都打完了" if total > 1 else "打完了，已经结算") if out.cleared else out.ending
        return out


def stop_phase(state: RunState) -> str:
    if state.last_page == "lab_home":
        return "已结算并返回迷宫首页" if state.cleared else "最后确认的画面是迷宫首页"
    if state.last_page == "dlg_chest_result":
        return "本局已结算，最后确认的画面是宝箱页"
    if state.cleared:
        return "本局已确认结算" + (f"，实得 {state.actual_score:,} 分" if state.actual_score is not None else "，实得分未确认")
    if state.last_page == "battle":
        return "最后确认的画面是战斗中，结算状态未知"
    return "结算状态未知"


def summary_lines(title: str, started: float, out: Outcome) -> list[str]:
    """这一次运行的小结：每一趟一行。"""
    lines = [title, f"从 {time.strftime('%m-%d %H:%M', time.localtime(started))} 到 {time.strftime('%m-%d %H:%M')}，"
                    f"出发 {len(out.rows)} 次，打通 {out.cleared} 局。结束：{out.ending}。"]
    for row in out.rows:
        wins = "、".join(f"{KIND_CN[k]} {v}" for k, v in row.wins.items() if v) or "没打赢过"
        points = f"实得 {row.actual_score:,} 分；" if row.actual_score is not None else f"估分 {row.score:,}；" if row.score else ""
        lines.append(f"  第 {row.n} 趟 {row.guild}：{row.result}；{row.moves} 格，赢 {wins}，输 {row.losses} 场；"
                     + points + f"{row.minutes:.0f} 分钟")
    return lines

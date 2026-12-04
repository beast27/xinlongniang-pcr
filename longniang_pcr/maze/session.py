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
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Runner
from longniang_pcr.maze.score import shortfall
from longniang_pcr.maze.state import LapResult, RunState
from longniang_pcr.maze.loop import Ctx, Loop, Page

KIND_CN = {"normal": "普通", "extreme": "极难", "boss": "首领"}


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


@dataclass
class Outcome:
    code: int = 0                                # 0 = 正常结束；1 = 出了岔子（通行证对不上）
    ending: str = "跑完了"
    rows: list[Row] = field(default_factory=list)
    cleared: int = 0


class Session:
    def __init__(self, runner: Runner, pages: dict[str, Page], opts: RunOptions, cfg: dict[str, Any], judge: Any, eyes: Any,
                 guild_book: Any = None, recovery: Any = None, shared: dict[str, Any] | None = None):
        self.r, self.pages, self.opts, self.cfg = runner, pages, opts, cfg
        self.judge, self.eyes, self.guild_book, self.recovery = judge, eyes, guild_book, recovery
        self.shared = dict(shared or {})         # 每一局都要的不变的东西（事件表的默认选法）
        self.soak = int(self.shared.get("soak") or 0)        # 只在开发时：连跑测试要连着成几次（0 = 不是连跑测试）
        self.out = Outcome()
        self.trips = 0                           # 出发过几次（重开的也算）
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
    def _trip(self, guild: str, lap: int, laps: int, resume: bool) -> LapResult:
        """出发一次：新的状态、新的记录文件夹，跑到这一局交出结果。"""
        self.trips += 1
        if self.trips > 1:
            self.log.new_lap()
            self._reset_limits()
        state = RunState(lap=self.trips, guild=guild)
        opts = dataclasses.replace(self.opts, resume=resume)
        ctx = Ctx(self.r, state, opts, self.cfg, judge=self.judge, eyes=self.eyes, recovery=self.recovery, services=dict(self.shared))
        console.progress(guild=guild, lap=lap, laps=laps, area=1, wins=0, losses=0, score="")
        self.log.event("lap", guild=guild, lap=lap, of=laps, trip=self.trips, options=opts.to_dict())
        try:
            res = Loop(ctx, self.pages).run()
        finally:
            if self.judge is not None:
                self.judge.stop_precompute()     # 这一局结束了：没算完的预算作废
        self._row(guild, state, res)
        return res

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
        self.out.rows.append(Row(len(self.out.rows) + 1, shown, result, res.seconds / 60.0, len(s.moves), dict(s.wins), s.losses, res.score))
        route = " → ".join(KIND_CN.get(m, m) for m in s.moves) or "（一格都没走）"
        self.log.say("")
        self.log.say(f"  走过的格子：{route}")
        if (res.cleared or res.at_final) and res.score:      # 预测分数：和 V1.14 一样，走到最终首领跟前的局说一遍估分、离目标差多少
            self.log.say(f"  这一局要是把最终首领打掉，最终分数是 {res.score:,}（角色 {s.hud.chars}、遗物 {s.hud.relics}，"
                         f"普通战 {s.moves.count('normal')} 场、极难 {s.moves.count('extreme')} 场），{shortfall(res.score)}。")
        if (res.cleared or res.at_final) and not s.took_over and self.guild_book is not None:
            self.guild_book.record(guild, res.score, res.seconds / 60.0, "cleared" if res.cleared else "final")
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
                out.ending = f"连跑测试停下了：{res.why or '撤退了'}"
                return out
            restarts += 1
            if restarts > cap:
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
                if not res.ok:
                    self.log.say("  ! 回到迷宫首页以后门票（通行证）对不上" + (f"：{res.pass_note}" if res.pass_note else "") + "。请看一眼游戏里的门票数量。")
                    out.code, out.ending = 1, "停下了：门票对不上"
                    return out
                if res.cleared:
                    done, lap, restarts, misses = done + 1, lap + 1, 0, 0
                    out.cleared += 1
                    self.log.say(f"  ✓ 第 {lap - 1} 局打完了：最终首领打掉、已经结算，用了 1 张门票"
                                 + (f"（估分 {res.score:,}" + (f"，分数线 {opts.settle:,}" if opts.settle else "") + "）" if res.score else "")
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
                    out.ending = f"撤退了（{res.why or '没写原因'}），停下了"
                    return out
                restarts += 1
                if restarts > max_restarts:
                    self.log.say(f"  已经重开 {max_restarts} 次，到上限了，先停在这里。")
                    out.ending = f"重开了 {max_restarts} 次还没打成，停下了"
                    return out
        out.ending = (f"{total} 局都打完了" if total > 1 else "打完了，已经结算") if out.cleared else out.ending
        return out


def summary_lines(title: str, started: float, out: Outcome) -> list[str]:
    """这一次运行的小结：每一趟一行。"""
    lines = [title, f"从 {time.strftime('%m-%d %H:%M', time.localtime(started))} 到 {time.strftime('%m-%d %H:%M')}，"
                    f"出发 {len(out.rows)} 次，打通 {out.cleared} 局。结束：{out.ending}。"]
    for row in out.rows:
        wins = "、".join(f"{KIND_CN[k]} {v}" for k, v in row.wins.items() if v) or "没打赢过"
        lines.append(f"  第 {row.n} 趟 {row.guild}：{row.result}；{row.moves} 格，赢 {wins}，输 {row.losses} 场；"
                     + (f"估分 {row.score:,}；" if row.score else "") + f"{row.minutes:.0f} 分钟")
    return lines

"""拟人化执行：让每一下点击的落点、按压时长、节奏都像人，而且“随机得有习惯”。

初始参数来自最初的录制（667 次点击）：
- 按压多在 65～108 毫秒，中位数 81 毫秒；
- 画面稳定到点下去，中位数约 0.3 秒。
其余还是计划里的初始值，后面录得多了再换。所有等待都能被紧急停止打断。

2026-12-04 真机：编队时点名单里的人被游戏当成了长按（弹出「角色详情」）。那一下计划按 101 毫秒，实际 152 毫秒才抬手——
电脑忙（模拟程序占满 CPU、后台在算）时工具的线程没按时醒来。所以：按压时长整体缩短（中位 70、最长 110 毫秒，
点名单里的卡最长 90 毫秒）；按下到抬手这一小段让这条线程临时用最高优先级、Python 线程切换间隔调短，等待用高精度计时，
最后几毫秒不睡、盯着时间等（_Urgent、_hold_until）。
"""
from __future__ import annotations

import ctypes
import gc
import math
import os
import random
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import Any

from longniang_pcr.ops import pinned as PN
from longniang_pcr.ops.stop import StopFlag

Box = tuple[float, float, float, float]          # x, y, w, h（设备像素）


@dataclass
class HumanParams:
    press_median_ms: float = 70.0                # 按压时长：对数正态（2026-12-04 从 81 / 55～190 改短，见文件开头）
    press_sigma: float = 0.16
    press_min_ms: float = 45.0
    press_max_ms: float = 110.0
    card_max_ms: float = 90.0                    # 点名单里的卡（编队名单、成员栏）最多按这么久：按久了游戏会当成长按
    drift_prob: float = 0.55                     # 按住时手指轻微挪动的概率
    drift_px: float = 2.5
    spread: float = 1 / 6                        # 落点标准差 = 按钮宽高的 1/6
    margin: float = 0.12                         # 离按钮边缘至少留这么多（比例）
    bias_x: float = 0.0                          # “个人习惯”：落点整体偏移（按钮宽高的比例），每台电脑固定
    bias_y: float = 0.06
    react_median_s: float = 0.32                 # 画面稳定后到点击
    react_sigma: float = 0.38
    react_min_s: float = 0.18
    react_max_s: float = 1.2
    think_min_s: float = 0.1                     # 选路、选遗物等决定完成后固定等待 100 毫秒（默认）
    think_max_s: float = 0.1
    between_min_s: float = 0.2                   # 同一画面连续两次操作之间
    between_max_s: float = 0.7
    idle_prob: float = 0.02                      # 偶尔发呆
    idle_min_s: float = 5.0
    idle_max_s: float = 30.0
    fatigue_per_hour: float = 0.07               # 连续运行越久越慢
    swipe_min_s: float = 0.2
    swipe_max_s: float = 0.6
    step_ms: float = 8.0                         # 滑动时两个触摸点之间的间隔

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "HumanParams":
        p = cls()
        for k, v in (d or {}).items():
            if hasattr(p, k) and isinstance(v, (int, float)):
                setattr(p, k, float(v))
        return p

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TapRecord:
    x: int
    y: int
    press_ms: float
    drift: int
    box: Box | None = None
    label: str = ""
    t: float = field(default_factory=time.time)
    held_ms: float = 0.0                         # 从按下到抬手的调用返回，实际隔了多久（比 press_ms 长很多 = 抬手送晚了）
    up: list[Any] = field(default_factory=list)  # 抬手每次发送的返回值（设备层记的；[0] = 一次成功）
    card: bool = False                           # 这一下点的是名单里的卡
    pinned: bool = False                         # 按下到抬手整段拿着 GIL 点的（ops/pinned.py）；False = 原来的办法


LATE_MS = 120.0                                  # 实际按住超过这么久：记作「抬手晚了」（日志里标出来，运行结束时报个数）


class _Urgent:
    """按下到抬手这一小段：这条线程临时用最高优先级（Windows），Python 线程切换间隔调成 switch，免得别的线程、别的进程把抬手拖晚。
    出了这一段原样改回去。不是 Windows、或者调不成，就只调切换间隔。
    switch：原来的办法（等待时放开 GIL）调短（0.5 毫秒，醒了快点拿回来）；整段拿着 GIL 的办法调大（见 ops/pinned.py）。"""

    TIME_CRITICAL = 15

    def __init__(self, switch: float = 0.0005):
        self.want = switch

    def __enter__(self) -> "_Urgent":
        self.switch = sys.getswitchinterval()
        sys.setswitchinterval(self.want)
        self.prio = None
        if os.name == "nt":
            try:
                k32 = ctypes.windll.kernel32
                old = int(k32.GetThreadPriority(k32.GetCurrentThread()))
                if old != 0x7FFFFFFF and k32.SetThreadPriority(k32.GetCurrentThread(), self.TIME_CRITICAL):
                    self.prio = old
            except Exception:  # noqa: BLE001 —— 调不成就算了，照常点
                self.prio = None
        return self

    def __exit__(self, *_exc: Any) -> None:
        sys.setswitchinterval(self.switch)
        if self.prio is not None:
            try:
                k32 = ctypes.windll.kernel32
                k32.SetThreadPriority(k32.GetCurrentThread(), self.prio)
            except Exception:  # noqa: BLE001
                pass


class _NoGC:
    """这一小段里不做垃圾回收（别的线程分配内存也不会在这一段里触发一次长长的回收）。出了这一段原样改回去。"""

    def __enter__(self) -> "_NoGC":
        self.was = gc.isenabled()
        gc.disable()
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.was:
            gc.enable()


def _hold_until(target: float) -> None:
    """等到 perf_counter() 到 target：先睡到只差两毫秒，最后两毫秒不睡、盯着时间等（睡醒的时刻不准，盯着等准）。"""
    while True:
        left = target - time.perf_counter()
        if left <= 0.002:
            break
        time.sleep(min(left - 0.0015, 0.05))
    while time.perf_counter() < target:
        pass


class Human:
    def __init__(self, dev: Any, params: HumanParams | None = None, stop: StopFlag | None = None,
                 rng: random.Random | None = None, idle: bool = True):
        self.dev = dev
        self.p = params or HumanParams()
        self.stop = stop or StopFlag()
        self.rng = rng or random.Random()
        self.idle = idle                         # 单步模式下关掉“发呆”
        self.t0 = time.time()
        self.taps = 0

    # ---- 时间 ----
    def _fatigue(self) -> float:
        return 1.0 + self.p.fatigue_per_hour * (time.time() - self.t0) / 3600.0

    def _lognorm(self, median: float, sigma: float, lo: float, hi: float) -> float:
        for _ in range(8):
            v = median * math.exp(self.rng.gauss(0.0, sigma))
            if lo <= v <= hi:
                return v
        return min(max(median, lo), hi)

    def react_delay(self, think: bool = False) -> float:
        if think:
            if self.p.think_min_s == self.p.think_max_s:
                return self.p.think_min_s  # 固定等待不随运行时长增加
            base = self.rng.uniform(self.p.think_min_s, self.p.think_max_s)
        else:
            base = self._lognorm(self.p.react_median_s, self.p.react_sigma, self.p.react_min_s, self.p.react_max_s)
        return base * self._fatigue()

    def press_ms(self) -> float:
        return self._lognorm(self.p.press_median_ms, self.p.press_sigma, self.p.press_min_ms, self.p.press_max_ms)

    def wait(self, seconds: float) -> None:
        self.stop.sleep(seconds)

    def between(self) -> None:
        self.wait(self.rng.uniform(self.p.between_min_s, self.p.between_max_s) * self._fatigue())

    # ---- 落点 ----
    def pick_point(self, box: Box) -> tuple[int, int]:
        x, y, w, h = box
        cx = x + w * (0.5 + self.p.bias_x)
        cy = y + h * (0.5 + self.p.bias_y)
        lo_x, hi_x = x + w * self.p.margin, x + w * (1 - self.p.margin)
        lo_y, hi_y = y + h * self.p.margin, y + h * (1 - self.p.margin)
        for _ in range(12):
            px = self.rng.gauss(cx, w * self.p.spread)
            py = self.rng.gauss(cy, h * self.p.spread)
            if lo_x <= px <= hi_x and lo_y <= py <= hi_y:
                return int(round(px)), int(round(py))
        return int(round(min(max(cx, lo_x), hi_x))), int(round(min(max(cy, lo_y), hi_y)))

    # ---- 动作 ----
    def tap(self, box: Box, label: str = "", card: bool = False, *, allow_idle: bool = True) -> TapRecord:
        """在 box 里点一下：按下 →（也许轻微挪一下）→ 抬起。card：点的是名单里的卡（按得再短一点，见 card_max_ms）。"""
        self.stop.check()
        x, y = self.pick_point(box)
        ms = self.press_ms()
        if card:
            ms = min(ms, self.p.card_max_ms)
        moves = self.drift_plan(x, y, ms)
        held: float | None = None
        press, wt = getattr(self.dev, "press", None), PN.waiter()
        if press is not None and wt.ok:              # 按下到抬手整段拿着 GIL（见 ops/pinned.py）：后台在算也拖不晚抬手
            with _Urgent(PN.HOLD_SWITCH), _NoGC():
                wt.flush()
                held = press(x, y, ms, moves, wt)
        pinned = held is not None
        if held is None:                             # 这台电脑用不了：原来的办法（等待时放开 GIL，醒了尽快拿回来）
            t_down = time.perf_counter()
            with _Urgent():
                try:
                    self.dev.down(x, y)
                    t_down = time.perf_counter()
                    for t, mx, my in moves:
                        _hold_until(t_down + t / 1000.0)
                        self.dev.move(mx, my)
                    _hold_until(t_down + ms / 1000.0)    # 按压只有几十毫秒：按时间点等，不按「睡多久」等，挪动的那几下不拖长总时长
                finally:
                    self.dev.up()
                held = (time.perf_counter() - t_down) * 1000.0
        self.taps += 1
        rec = TapRecord(x, y, ms, len(moves), box, label, held_ms=held, up=list(getattr(self.dev, "last_up", None) or []), card=card,
                        pinned=pinned)
        if allow_idle and self.idle and self.rng.random() < self.p.idle_prob:
            self.wait(self.rng.uniform(self.p.idle_min_s, self.p.idle_max_s))
        return rec

    def drift_plan(self, x: int, y: int, ms: float) -> list[tuple[float, float, float]]:
        """按住时手指轻微挪动的计划（按下之前先定好）：[(按下后第几毫秒, x, y)]；不挪就是空的。"""
        if self.rng.random() >= self.p.drift_prob:
            return []
        n = self.rng.choice((1, 1, 2, 3))
        cx, cy, out = float(x), float(y), []
        for frac in sorted(self.rng.uniform(0.15, 0.9) for _ in range(n)):
            cx += self.rng.uniform(-1, 1) * self.p.drift_px / n
            cy += self.rng.uniform(-0.6, 1) * self.p.drift_px / n
            out.append((frac * ms, cx, cy))
        return out

    def swipe(self, start: tuple[float, float], end: tuple[float, float], duration: float | None = None,
              on_tick: Any = None, tick_s: float = 0.05, hold_end: float | None = None) -> None:
        """拖动：轨迹带一点弧度，先加速后减速，结尾稍微过头再回来。

        on_tick：拖动过程中每隔 tick_s 秒调用一次（用来边拖边截图，量画面挪了多少）。
        hold_end：抬手前按住不动这么久（秒），画面就不会被“甩”出去继续滑。
        """
        self.stop.check()
        x0, y0 = start
        x1, y1 = end
        dist = math.hypot(x1 - x0, y1 - y0)
        if duration is None:
            duration = min(self.p.swipe_max_s, max(self.p.swipe_min_s, 0.18 + dist / 2600.0)) * self.rng.uniform(0.9, 1.15)
        nx, ny = (-(y1 - y0) / (dist + 1e-6), (x1 - x0) / (dist + 1e-6))
        bow = self.rng.uniform(-0.06, 0.06) * dist
        over = self.rng.uniform(0.0, 0.025) * dist
        ox, oy = ((x1 - x0) / (dist + 1e-6) * over, (y1 - y0) / (dist + 1e-6) * over)
        steps = max(6, int(duration * 1000.0 / self.p.step_ms))
        last_tick = time.perf_counter()
        try:
            self.dev.down(x0, y0)
            t_start = time.perf_counter()
            for i in range(1, steps + 1):
                u = i / steps
                e = u * u * (3 - 2 * u)              # 先慢、中间快、后慢
                px = x0 + (x1 + ox - x0) * e + nx * bow * math.sin(math.pi * u) + self.rng.uniform(-0.7, 0.7)
                py = y0 + (y1 + oy - y0) * e + ny * bow * math.sin(math.pi * u) + self.rng.uniform(-0.7, 0.7)
                self.dev.move(px, py)
                if on_tick is not None and time.perf_counter() - last_tick >= tick_s:
                    t_in = time.perf_counter()
                    on_tick()
                    last_tick = time.perf_counter()
                    # 截图的这段时间手指停着不动，后面也不为了赶时间一下子挪一大截：电脑忙、截一张图要 0.1～0.2 秒时，
                    # 以前两张截图之间地图会挪出半列以上，边拖边量的相位就量反了（2026-12-07 排查包 160644：37 次拖动 28 次没跟住，一次停下）
                    t_start += last_tick - t_in
                target = t_start + duration * u
                time.sleep(max(0.0, target - time.perf_counter()))
                if self.stop.is_set():
                    break
            if over > 1.0 and not self.stop.is_set():
                for k in range(1, 4):                # 回到真正的终点
                    self.dev.move(x1 + ox * (1 - k / 3), y1 + oy * (1 - k / 3))
                    time.sleep(self.p.step_ms / 1000.0)
            hold = self.rng.uniform(0.03, 0.09) if hold_end is None else hold_end
            t_hold = time.perf_counter() + hold
            while time.perf_counter() < t_hold and not self.stop.is_set():
                if on_tick is not None:
                    on_tick()
                time.sleep(min(tick_s, max(0.0, t_hold - time.perf_counter())))
        finally:
            self.dev.up()
        self.stop.check()

"""按下到抬手这一小段，整段不让出 Python 的 GIL（2026-12-04 真机查出来的）。

迷宫跑的时候判断模块在后台线程里算（发请求给模拟程序、整理结果）。点击的线程按下以后去“睡”几十毫秒，
睡醒了要先拿回 GIL 才能发抬手；这时如果后台线程正在做一件不放开 GIL 的大事（整理一大批结果、垃圾回收），
抬手就被拖到几百毫秒以后——11:58 那一局 159 下里有 4 下按了 150～464 毫秒，464 那一下「选择」游戏没认。
扫描（后台没在算）1765 下一下都没有。

办法：这一小段用 ctypes.PyDLL 调 MuMu 的触摸函数和 Windows 的高精度计时器——PyDLL 调用期间不放开 GIL，
别的 Python 线程这一百来毫秒里都插不进来，抬手就按时发出去。进这一段之前把线程切换间隔调大、先让正在等 GIL 的线程
把它们的请求提完（flush），这一段里就没有“到点交出 GIL”的请求；垃圾回收这一段里也先关掉。
只在 64 位 Windows 上用；别的情况（或者哪一步调不成）就退回原来的做法（human._hold_until）。
"""
from __future__ import annotations

import ctypes
import os
import time

HOLD_SWITCH = 0.25          # 这一段里的线程切换间隔（秒）：比最长的一下（110 毫秒 + 挪动）长，别的线程等不到「到点交出」
FLUSH_S = 0.006             # 进这一段之前先拿着 GIL 等这么久（比默认的切换间隔 5 毫秒长）：还按原来间隔在等 GIL 的线程这时提请求，交出一次以后就都按新间隔等了
TIMER_HIGH_RES = 0x00000002  # CREATE_WAITABLE_TIMER_HIGH_RESOLUTION（Windows 10 1803 起）
TIMER_ALL_ACCESS = 0x1F0003
WAIT_SLACK_MS = 50          # 等计时器最多多等这么久（计时器万一没响也不会一直卡住）


class Waiter:
    """拿着 GIL 等到某个时刻。ok = False 表示这台电脑上用不了（不是 64 位 Windows，或者计时器建不起来）。"""

    def __init__(self) -> None:
        self.ok = False
        self.k = None
        self.h = None
        if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
            return
        try:
            k = ctypes.PyDLL("kernel32")
            vp, ul = ctypes.c_void_p, ctypes.c_ulong
            k.CreateWaitableTimerExW.argtypes = [vp, ctypes.c_wchar_p, ul, ul]
            k.CreateWaitableTimerExW.restype = vp
            k.SetWaitableTimer.argtypes = [vp, ctypes.POINTER(ctypes.c_longlong), ctypes.c_long, vp, vp, ctypes.c_int]
            k.SetWaitableTimer.restype = ctypes.c_int
            k.WaitForSingleObject.argtypes = [vp, ul]
            k.WaitForSingleObject.restype = ul
            h = k.CreateWaitableTimerExW(None, None, TIMER_HIGH_RES, TIMER_ALL_ACCESS) or \
                k.CreateWaitableTimerExW(None, None, 0, TIMER_ALL_ACCESS)
            if not h:
                return
            self.k, self.h, self.ok = k, h, True
        except Exception:  # noqa: BLE001 —— 建不起来就退回原来的做法
            self.ok = False

    def until(self, target: float) -> None:
        """等到 time.perf_counter() 到 target。离得远的那一段让系统计时器等（不放开 GIL），最后一毫秒盯着时间等。"""
        left = target - time.perf_counter()
        if left > 0.0015 and self.ok:
            due = ctypes.c_longlong(-int((left - 0.001) * 1e7))      # 负数 = 相对时间，单位 100 纳秒
            if self.k.SetWaitableTimer(self.h, ctypes.byref(due), 0, None, None, 0):
                self.k.WaitForSingleObject(self.h, int(left * 1000) + WAIT_SLACK_MS)
        while time.perf_counter() < target:
            pass

    def flush(self) -> None:
        self.until(time.perf_counter() + FLUSH_S)


_WAITER: Waiter | None = None


def waiter() -> Waiter:
    """一个进程一份（第一次用的时候建）。"""
    global _WAITER
    if _WAITER is None:
        _WAITER = Waiter()
    return _WAITER

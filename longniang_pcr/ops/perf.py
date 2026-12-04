"""性能档位：模拟程序（PCRCalculator）能用几个 CPU 线程、优先级多高（2026-12-04 12:25 用户要的）。

判断模块每做一次决定，都让模拟程序把能用的线程全部跑满几秒（首领战更久）；训练的时候一直跑满。
- 高：全部逻辑处理器，普通优先级（原来的样子）
- 中：一半（编号大的那一半；编号小的那一半留给你用），优先级「低于正常」
- 低：八分之一（至少 1 个；8 核 16 线程的电脑上是 2 个线程，也就是 1 个核），优先级「低于正常」——开着基本不影响用电脑
迷宫开始时按选项设到模拟程序那个进程上，跑完不改回（2026-12-04 16:01 用户定；以前跑完改回「高」）：模拟程序是界面开着的那一个，
之后一直按这一档跑，直到下次开始跑迷宫时按那时选的档位重设；关掉界面再开，模拟程序重新启动，回到「高」，开始跑时再设上。

档位低了，同样的判断时间里算得少。EQUIV：同样多的模拟，这一档要花高性能的几倍时间（在用户电脑上实测，见开发记录）；
界面上那一行「低性能 X 秒 ≈ 中性能 Y 秒 ≈ 高性能 Z 秒」就照它算。
"""
from __future__ import annotations

import ctypes
import os
from typing import Any

LEVELS = ("低", "中", "高")
DEFAULT = "高"
SHARE = {"低": 0.125, "中": 0.5, "高": 1.0}
EQUIV = {"低": 5.2, "中": 1.5, "高": 1.0}          # 2026-12-04 12:56 用户电脑（8 核 16 线程）实测：高 153.9、中 99.9、低 29.4 场/秒（tools/dev/perf_bench.py）
NORMAL, BELOW_NORMAL = 0x00000020, 0x00004000
PRIORITY = {"低": BELOW_NORMAL, "中": BELOW_NORMAL, "高": NORMAL}
PRIORITY_CN = {NORMAL: "普通", BELOW_NORMAL: "低于正常"}
MAX_MASK_CPUS = 64                                  # 亲和性掩码一次只管一个处理器组（64 个）


def cpu_count() -> int:
    return max(1, min(int(os.cpu_count() or 1), MAX_MASK_CPUS))


def level_of(value: Any) -> str:
    v = str(value or "").strip()
    return v if v in LEVELS else DEFAULT


def plan(level: str, cpus: int | None = None) -> tuple[int, int, int]:
    """(亲和性掩码, 用几个逻辑处理器, 优先级)。用编号最大的那几个。"""
    n = cpus or cpu_count()
    level = level_of(level)
    used = n if level == "高" else max(1, int(round(n * SHARE[level])))
    mask = ((1 << used) - 1) << (n - used)
    return mask, used, PRIORITY[level]


def describe(level: str, cpus: int | None = None) -> str:
    n = cpus or cpu_count()
    _mask, used, prio = plan(level, n)
    if level_of(level) == "高":
        return f"高（模拟程序用全部 {n} 个线程，普通优先级）"
    return f"{level_of(level)}（模拟程序只用 {n} 个线程里的 {used} 个，优先级「{PRIORITY_CN[prio]}」）"


def equivalent(seconds: float, level: str) -> float:
    """高性能下想 seconds 秒，换到这一档要想多久才算得差不多一样多。"""
    return float(seconds) * EQUIV[level_of(level)]


def apply(pid: int | None, level: str, cpus: int | None = None) -> tuple[bool, str]:
    """把档位设到模拟程序那个进程上。返回 (成没成, 说明)。不是 Windows / 没有进程号 / 调不成都返回 False，不抛异常。"""
    if not pid:
        return False, "不知道模拟程序的进程号"
    if os.name != "nt":
        return False, "只在 Windows 上调"
    mask, used, prio = plan(level, cpus)
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(0x0200 | 0x1000, 0, int(pid))      # PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False, f"打不开模拟程序的进程（错误 {ctypes.get_last_error()}）"
        try:
            ok1 = bool(k32.SetProcessAffinityMask(h, mask))
            ok2 = bool(k32.SetPriorityClass(h, prio))
        finally:
            k32.CloseHandle(h)
        if not (ok1 and ok2):
            return False, f"设不上（{'线程数' if not ok1 else '优先级'}没改成，错误 {ctypes.get_last_error()}）"
        return True, describe(level, cpus)
    except Exception as e:  # noqa: BLE001 —— 调不成照常跑，只是档位不起作用
        return False, f"{type(e).__name__}: {e}"


def read(pid: int | None) -> tuple[int, int] | None:
    """(亲和性掩码, 优先级)：核对设上没有（测试用）。读不到返回 None。"""
    if not pid or os.name != "nt":
        return None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
        k32.GetPriorityClass.restype = ctypes.c_ulong
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(0x1000, 0, int(pid))
        if not h:
            return None
        try:
            pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)
            if not k32.GetProcessAffinityMask(h, ctypes.byref(pm), ctypes.byref(sm)):
                return None
            return int(pm.value), int(k32.GetPriorityClass(h))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None

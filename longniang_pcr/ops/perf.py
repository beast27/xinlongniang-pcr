"""PCRCalculator 进程可用的逻辑处理器和优先级。

高、中、低保留旧预设和旧实测时间换算；自定义允许指定可用数量，不控制 worker 数。
按单处理器组的真实系统掩码选择逻辑处理器，设置后读回。运行结束不自动恢复高档。
跨多处理器组、权限不足或读回不符时明确报告失败。
"""
from __future__ import annotations

import ctypes
import os
from typing import Any

LEVELS = ("低", "中", "高", "自定义")
DEFAULT = "高"
SHARE = {"低": 0.125, "中": 0.5, "高": 1.0}
EQUIV = {"低": 5.2, "中": 1.5, "高": 1.0}          # 2026-12-04 12:56 用户电脑（8 核 16 线程）实测：高 153.9、中 99.9、低 29.4 场/秒（tools/dev/perf_bench.py）
NORMAL, BELOW_NORMAL = 0x00000020, 0x00004000
PRIORITY = {"低": BELOW_NORMAL, "中": BELOW_NORMAL, "高": NORMAL}
PRIORITY_CN = {NORMAL: "普通", BELOW_NORMAL: "低于正常"}
MAX_MASK_CPUS = 64                                  # 亲和性掩码一次只管一个处理器组（64 个）


def _kernel():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    k32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    k32.GetPriorityClass.restype = ctypes.c_ulong
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    return k32


def _masks(k32, handle):
    pm, sm = ctypes.c_size_t(), ctypes.c_size_t()
    if not k32.GetProcessAffinityMask(handle, ctypes.byref(pm), ctypes.byref(sm)):
        raise OSError(ctypes.get_last_error(), "读取处理器亲和性失败")
    if not sm.value:
        raise OSError("无法识别单一处理器组的可用掩码")
    return int(pm.value), int(sm.value)


def cpu_count() -> int:
    """界面显示可用的逻辑处理器数（单处理器组）。应用时另查真正目标进程。"""
    if os.name == "nt":
        try:
            k32 = _kernel()
            return _masks(k32, k32.GetCurrentProcess())[1].bit_count()
        except (OSError, AttributeError):
            pass
    return max(1, min(int(os.cpu_count() or 1), MAX_MASK_CPUS))


def level_of(value: Any) -> str:
    v = str(value or "").strip()
    return v if v in LEVELS else DEFAULT


def custom_count(value, maximum=None):
    n = max(1, int(maximum if maximum is not None else cpu_count()))
    try:
        return max(1, min(n, int(value)))
    except (ValueError, TypeError, OverflowError):
        return n


def plan(level: str, cpus: int | None = None, *, custom=None, available_mask=None) -> tuple[int, int, int]:
    """(亲和性掩码, 可用逻辑处理器个数, 优先级)。适应非连续掩码。"""
    n = max(1, min(int(cpus or cpu_count()), MAX_MASK_CPUS))
    available = int(available_mask) if available_mask is not None else (1 << n) - 1
    if not available:
        raise ValueError("无可用逻辑处理器")
    n = available.bit_count()
    level = level_of(level)
    if level == "自定义":
        used = custom_count(custom, n)
        prio = NORMAL if used == n else BELOW_NORMAL
    else:
        used = n if level == "高" else max(1, int(round(n * SHARE[level])))
        prio = PRIORITY[level]
    bits = [i for i in range(available.bit_length()) if available & (1 << i)]
    return sum(1 << i for i in bits[-used:]), used, prio


def describe(level: str, cpus: int | None = None, *, custom=None, available_mask=None) -> str:
    n = int(available_mask).bit_count() if available_mask is not None else cpus or cpu_count()
    _mask, used, prio = plan(level, n, custom=custom, available_mask=available_mask)
    return f"{level_of(level)}（模拟进程可用 {n} 个逻辑处理器中的 {used} 个，优先级「{PRIORITY_CN[prio]}」）"


def equivalent(seconds: float, level: str) -> float:
    """旧预设的实测速率换算；自定义没有经过测速，不推算。"""
    return float(seconds) * EQUIV[level_of(level)]


def apply(pid: int | None, level: str, cpus: int | None = None, *, custom=None) -> tuple[bool, str]:
    """设置目标进程的 CPU 亲和性和优先级，读回核验；处理器组跨组未支持。"""
    if not pid:
        return False, "不知道模拟程序的进程号"
    if os.name != "nt":
        return False, "只在 Windows 上调"
    try:
        k32 = _kernel()
        # >64 CPU 可能存在多个处理器组；单掩码不能声称限制整机线程数。
        groups = getattr(k32, "GetActiveProcessorGroupCount", None)
        if groups is not None and groups() > 1:
            return False, "本机有多个处理器组，当前版本不设跨组亲和性"
        h = k32.OpenProcess(0x0200 | 0x0400, 0, int(pid))
        if not h:
            return False, f"打不开模拟程序的进程（错误 {ctypes.get_last_error()}）"
        try:
            original, available = _masks(k32, h)
            old_priority = int(k32.GetPriorityClass(h))
            mask, used, prio = plan(level, cpus, custom=custom, available_mask=available)
            ok1 = bool(k32.SetProcessAffinityMask(h, mask))
            error = ctypes.get_last_error()
            verified = False
            try:
                if ok1:
                    if not k32.SetPriorityClass(h, prio):
                        error = ctypes.get_last_error()
                    else:
                        verified = _masks(k32, h)[0] == mask and int(k32.GetPriorityClass(h)) == prio
            finally:
                if ok1 and not verified:
                    # 读回异常也尽力恢复原档；失败必须写明，不能当成功。
                    k32.SetProcessAffinityMask(h, original)
                    if old_priority:
                        k32.SetPriorityClass(h, old_priority)
            if not verified:
                return False, f"设置或读回核验失败（错误 {error}）"
            note = describe(level, custom=custom, available_mask=available)
            if level == "自定义" and custom is not None and int(custom) != used:
                note += "；按实际可用范围调整"
            return True, note
        finally:
            k32.CloseHandle(h)
    except Exception as e:  # noqa: BLE001 —— 权限不够照原来跑，明确指出限制未生效
        return False, f"{type(e).__name__}: {e}"


def read(pid: int | None) -> tuple[int, int] | None:
    """(亲和性掩码, 优先级)，读不到返回 None。"""
    if not pid or os.name != "nt":
        return None
    try:
        k32 = _kernel()
        h = k32.OpenProcess(0x0400, 0, int(pid))
        if not h:
            return None
        try:
            return _masks(k32, h)[0], int(k32.GetPriorityClass(h))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None

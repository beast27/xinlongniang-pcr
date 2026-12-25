"""仅本局 Python/PCR 进程：五秒采样，保存汇总，不干预进程。
动态资源调度另议。CPU 是进程累计秒；内存是同时采样的私有字节，不是瞬时 CPU 百分比或工作集。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from statistics import median
from threading import Event, Thread


class _Memory(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize",
         "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
         "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]


def _ticks(value):
    return int(value.dwHighDateTime) << 32 | int(value.dwLowDateTime)


class WindowsProbe:
    def __init__(self):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.OpenProcess.restype = wintypes.HANDLE
        self.k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        self.k.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Memory), wintypes.DWORD]

    def __call__(self, pid):
        if not pid:
            return None
        h = self.k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            start, end, sys, user = (wintypes.FILETIME() for _ in range(4))
            m = _Memory()
            m.cb = ctypes.sizeof(m)
            if (not self.k.GetProcessTimes(h, ctypes.byref(start), ctypes.byref(end), ctypes.byref(sys), ctypes.byref(user))
                    or not self.k.K32GetProcessMemoryInfo(h, ctypes.byref(m), m.cb)):
                return None
            return (int(pid), _ticks(start), (_ticks(sys) + _ticks(user))/10_000_000,
                    int(m.PrivateUsage), int(m.WorkingSetSize))
        finally:
            self.k.CloseHandle(h)


class LapProcessMeter:
    def __init__(self, sim, phase, *, probe=None):
        self.sim, self.phase = sim, phase
        self.probe = probe if probe is not None else WindowsProbe() if os.name == "nt" else lambda _: None
        self.stop_event = Event()
        self.thread = None
        self.totals = []
        self.process_memory = {"python": [], "pcr": []}
        self.by_phase = {}
        self.starts = {}
        self.ends = {}
        self.last_identity = {}
        self.incomplete = set()
        self.n = 0
        self.shared = False

    def sample(self):
        self.n += 1
        try:
            status = getattr(self.sim, "status", None)
            self.shared |= bool(status is not None and not status.owner)
            rows = {"python": self.probe(os.getpid()), "pcr": self.probe(getattr(status, "pid", None))}
            for name, row in rows.items():
                if row is None:
                    self.incomplete.add(name)
                    continue
                identity = row[:2]
                if name in self.last_identity and self.last_identity[name] != identity:
                    self.incomplete.add(name)
                self.last_identity[name] = identity
                key = (name, identity)
                self.starts.setdefault(key, row[2])
                self.ends[key] = row[2]
                self.process_memory[name].append((row[3], row[4]))
            if all(rows.values()):
                private = sum(row[3] for row in rows.values())
                working = sum(row[4] for row in rows.values())
                self.totals.append((private, working))
                phase = str(self.phase() or "unknown")
                self.by_phase.setdefault(phase, []).append((private, working))
        except Exception:  # 采样是诊断，不应影响正常操作
            self.incomplete.update(("python", "pcr"))

    def start(self):
        self.sample()
        def run():
            while not self.stop_event.wait(5):
                self.sample()
        self.thread = Thread(target=run, name="lap-resource-meter", daemon=True)
        self.thread.start()

    def finish(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=.25)
            if self.thread.is_alive():
                return {"error": "采样线程未及时结束；不报告不完整读数"}
        self.sample()
        return self.summary()

    @staticmethod
    def _memory(rows):
        if not rows:
            return {}
        return {"samples": len(rows), "private_peak_mib": round(max(r[0] for r in rows)/2**20, 2),
                "private_median_mib": round(median(r[0] for r in rows)/2**20, 2),
                "working_peak_mib": round(max(r[1] for r in rows)/2**20, 2)}

    def summary(self):
        cpu = {}
        for name in ("python","pcr"):
            keys = [k for k in self.starts if k[0] == name]
            cpu[name] = round(sum(self.ends[k] - self.starts[k] for k in keys), 3) if keys else None
        complete = self.n > 1 and not self.incomplete and all(v is not None for v in cpu.values())
        return {"samples_attempted": self.n, "interval_s": 5, "shared_pcr": self.shared,
                "cpu_s": cpu, "complete_readings": complete, "incomplete": sorted(self.incomplete),
                "combined_cpu_s": round(sum(cpu.values()),3) if complete else None,
                "memory": self._memory(self.totals),
                "per_process_memory": {k:self._memory(v) for k,v in self.process_memory.items()},
                "phases": {k:self._memory(v) for k,v in self.by_phase.items()},
                "note": "仅本进程与当前PCR进程；峰值为采样峰值，共用PCR的其他请求也计入。"}

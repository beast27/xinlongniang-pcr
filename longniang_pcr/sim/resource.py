"""每局的轻量计数。关闭与派发登记使用同一把锁；已登记请求可以自然返回。"""
from __future__ import annotations

from collections import Counter
from threading import Event, Lock, local
from contextlib import nullcontext


class WorkCancellation:
    """一次后台步骤的取消标志。发车承诺与取消共用锁，不能跨步骤清零复用。"""
    def __init__(self):
        self.lock = Lock()
        self.event = Event()

    def set(self):
        with self.lock:
            self.event.set()

    def is_set(self):
        return self.event.is_set()

    def wait(self, timeout=None):
        return self.event.wait(timeout)


class ResourceLedger:
    def __init__(self):
        self.lock = Lock()
        self.tl = local()
        self.record = None

    def begin(self):
        with self.lock:
            self.record = {"sealed": False, "counts": {}, "memo_peak": 0, "memo_clears": 0}
            self.tl.work = (self.record, "entry", 1, 0, None)

    def scope(self, task, area, col, cancel=None):
        # 工作锁保证上一局的前/后台调用退出后才开始新局。
        with self.lock:
            self.tl.work = (self.record, task, int(area), int(col), cancel)

    def work(self):
        return getattr(self.tl, "work", (self.record, "unclassified", 0, 0, None))

    @staticmethod
    def _counts(work):
        record, task, area, col = work[:4]
        if record is None:
            return None
        return record["counts"].setdefault((task, area, col), Counter())

    def dispatch(self, work, size):
        cancel = work[4]
        # 锁的范围仅登记与计数，不涵盖 HTTP。已登记的请求获准自然返回。
        with (cancel.lock if cancel is not None else nullcontext()), self.lock:
            record = work[0]
            if (cancel is not None and cancel.is_set()) or (record is not None and record["sealed"]):
                counts = self._counts(work)
                if counts is not None:
                    counts["blocked"] += size
                return False
            counts = self._counts(work)
            if counts is not None:
                counts["sent_batches"] += 1
                counts["sent"] += size
            return True

    def returned(self, work, size, ok):
        with self.lock:
            counts = self._counts(work)
            if counts is not None:
                counts["returned_batches"] += 1
                counts["returned" if ok else "transport_errors"] += size
                if work[0]["sealed"]:
                    counts["returned_after_seal"] += size

    def cache(self, work, mem_hits, disk_hits, stuck, total, entries):
        with self.lock:
            counts = self._counts(work)
            if counts is not None:
                counts.update(cache_asked=total, memory_hits=mem_hits, sqlite_hits=disk_hits, stuck=stuck)
                work[0]["memo_peak"] = max(work[0]["memo_peak"], entries)

    def peak(self, work, entries):
        with self.lock:
            if work[0] is not None:
                work[0]["memo_peak"] = max(work[0]["memo_peak"], entries)

    def memo_clear(self, entries):
        with self.lock:
            record = self.work()[0]
            if record is not None:
                record["memo_peak"] = max(record["memo_peak"], entries)
                record["memo_clears"] += 1

    def observed(self, work, status, size):
        with self.lock:
            counts = self._counts(work)
            if counts is not None:
                counts["observed_" + status] += size

    def seal(self):
        with self.lock:
            if self.record is not None:
                self.record["sealed"] = True

    def summary(self):
        with self.lock:
            if self.record is None:
                return {}
            record = self.record
            return {"sealed": record["sealed"], "memo_peak": record["memo_peak"], "memo_clears": record["memo_clears"],
                    "tasks": [{"task": k[0], "area": k[1], "col": k[2], **v}
                              for k, v in sorted(record["counts"].items())]}

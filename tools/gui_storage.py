"""Storage panel state. Scans are coalesced in a single background thread;
cache mutations are serialized with the Launcher's normal action lock."""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import config, storage
from longniang_pcr.sim import cache


def _reply(ok: bool, why: str = "", **extra: Any) -> dict[str, Any]:
    return {"ok": ok, "why": why, "msg": why, **extra}


class StoragePanel:
    def __init__(self, root: Path, action_lock: Any, sim_lock: Any, busy: Callable[[], str]):
        self.root = Path(root)
        self._actions = action_lock
        self._sim_lock = sim_lock
        self._busy = busy
        self._mu = threading.Lock()
        self._scanning = self._again = self._clearing = False
        self._usage: dict[str, Any] | None = None
        self._error = ""
        self._usage_at: str | None = None

    def current_limit(self) -> int:
        # Per-installation setting, not selected-account preferences.
        return config.sim_cache_limit_mib(config._read(self.root / "config" / "settings.json"))

    def status(self) -> dict[str, Any]:
        limit = self.current_limit()
        why = self._busy()
        with self._mu:
            why = why or ("正在清理模拟结果缓存" if self._clearing else "")
            return {"busy": bool(why), "busy_reason": why, "scanning": self._scanning,
                    "usage": self._usage, "usage_at": self._usage_at, "error": self._error, "limit_mib": limit,
                    "generation_mib": cache.generation_limit_bytes(limit) // (1024 * 1024)}

    def refresh(self, *, after_clear: bool = False) -> dict[str, Any]:
        with self._mu:
            if self._scanning:
                # A normal refresh needs no duplicate walk. A clear that raced an
                # already-running scan requires one fresh scan after it finishes.
                self._again = self._again or after_clear
                return _reply(True)
            self._scanning = True
            self._error = ""
            try:
                threading.Thread(target=self._scan, name="storage-stats", daemon=True).start()
            except (RuntimeError, OSError):
                self._scanning = False
                self._error = "无法启动空间统计，请重试。"
                return _reply(False, self._error)
        return _reply(True)

    def _scan(self) -> None:
        while True:
            usage, error = None, ""
            try:
                usage = storage.usage(self.root)
            except Exception as exc:  # keep UI responsive if the directory is unavailable
                error = f"空间统计失败（{type(exc).__name__}），请刷新重试。"
            with self._mu:
                if self._again:
                    self._again = False
                    continue
                # Keep the last valid (possibly partial) snapshot on failure,
                # including its original time. It is not a fresh measurement.
                if usage is not None:
                    self._usage = usage
                    self._usage_at = datetime.now().astimezone().isoformat(timespec="seconds")
                self._error, self._scanning = error, False
                return

    def save_limit(self, value: Any) -> dict[str, Any]:
        try:
            mib = config.validate_sim_cache_limit_mib(value)
        except ValueError as exc:
            return _reply(False, str(exc))
        with self._actions, self._sim_lock:
            why = self._busy()
            if why:
                return _reply(False, why + "，请结束任务后修改。")
            try:
                config.save_patch({"sim_cache_limit_mib": mib}, root=self.root, strict=True)
            except (OSError, ValueError, TypeError) as exc:
                return _reply(False, f"设置未保存：{exc}")
        return _reply(True, "缓存预算已保存，下次启动模拟任务时生效。", limit_mib=mib)

    def clear(self, confirmed: Any) -> dict[str, Any]:
        if confirmed is not True:
            return _reply(False, "请先确认仅清理模拟结果缓存。")
        with self._actions, self._sim_lock:
            why = self._busy()
            if why:
                self.refresh()
                return _reply(False, why + "，请结束任务后清理。")
            runtime = self.root / "runtime"
            with self._mu:
                self._clearing = True
            try:
                # Do not resolve a redirected runtime path into an external tree.
                if runtime.resolve() != self.root.resolve() / "runtime":
                    result = _reply(False, "运行目录已重定向，无法安全清理。")
                else:
                    result = cache.clear_cache(runtime / "sim_cache.sqlite")
                    result["msg"] = result.get("why", "")
            except (OSError, ValueError) as exc:
                result = _reply(False, f"缓存无法安全清理（{type(exc).__name__}）。")
            finally:
                with self._mu:
                    self._clearing = False
            # Both successful and partial/failed operations get a fresh scan.
            self.refresh(after_clear=True)
        return result

"""运行日志：每出发一次（一局）一个文件夹，里面有文字记录、逐步事件和截图，出了问题可以回看。

logs/
  laps/<时间>_<第几局>_<名字>/
    log.txt        人能直接读的流水账
    events.jsonl   每一步一行（看到了什么页面、打算做什么、实际点了哪里）
    shots/         默认仅留内存，异常停止导出最近原图；完整诊断可保存逐步 JPG/PNG
  battles.jsonl    每场战斗一条固定结构的记录（见 events.py）。单独按大小轮转
  runs/<开始时间>_<功能>.json   界面「统计 → 运行记录」的一条（每跑一次「黎明界迷宫」「扫描角色和练度」记一条：怎么结束的 + 小结）。
                   单独按数量保留

详细记录按功能保留最近几局，并共享磁盘限额。
"""
from __future__ import annotations

import collections
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import psutil

from longniang_pcr.ops import imgio
from longniang_pcr import paths, profiles

LAP_DIR = re.compile(r"^\d{8}-\d{6}_")


LAPS = "laps"
RUNS = "runs"
RUNS_SHOWN = 200
MIB = 1024 * 1024
RING_FRAMES = 16
RING_BYTES = 96 * MIB
RING_SAMPLE_S = 0.5
# 某些故障会先尝试恢复或撤退，终止时已不在出错画面。保留最近一个此类现场，
# 与普通缓存共用容量，若最终恢复成功亦不写盘。
INCIDENT_TAGS = {"defeat", "defeat_next", "team_identity_conflict", "team_retry", "join_unknown",
                 "enemy_unknown", "relic_unread", "shop_unreadable", "buy_mismatch",
                 "refresh_mismatch", "battle_too_long", "afk_block", "afk_net", "scan_stop"}


def laps_root(root: Path | None = None) -> Path:
    """运行记录放在哪：logs/laps。（开发时单独放 logs/测试版 的那一支，出 V1.0 时删了。）"""
    if root is not None:
        return root
    return project_laps(profiles.current().root)


def project_laps(project: Path) -> Path:
    """某个项目文件夹的运行记录放在哪（界面的「统计」、导出报告用）。"""
    return Path(project) / "logs" / LAPS


class RunLog:
    def __init__(self, name: str, echo: bool = True, root: Path | None = None, keep: int = 0,
                 lap_bytes: int = 0, battle_bytes: int = 0, full_shots: bool = False):
        self.root, self.name, self.keep_laps = laps_root(root), name, keep
        self.lap_bytes, self.battle_bytes = lap_bytes, battle_bytes
        self.echo = echo
        self.brief = False                           # 窗口里只写干了什么（用户要的：不用写到点击坐标这么细）；log.txt 和 events.jsonl 照旧写全
        self.full_shots = bool(full_shots)
        self._shot_lock = threading.RLock()
        self._ring: collections.deque[tuple[float, str, np.ndarray]] = collections.deque()
        self._ring_bytes = 0
        self._last_raw = float("-inf")
        self._latest_raw: tuple[float, str, np.ndarray] | None = None
        self._incident: tuple[float, str, np.ndarray] | None = None
        self._accept_frames = False
        self.lap = 0
        self._log = self._ev = None
        self._active: Path | None = None
        self._event_lock = threading.Lock()
        self.source_id: str | None = None
        self.timing: dict[str, Any] | None = None
        self.new_lap()

    def __enter__(self) -> RunLog:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        # 入口的准备、收尾阶段也可能抛出未捕获的异常；正常停止不留图。
        from longniang_pcr.ops.stop import Stopped
        try:
            if isinstance(exc, Exception) and not isinstance(exc, Stopped) and self._accept_frames:
                self.crash(exc)
        finally:
            if self._accept_frames:
                self.close()

    @classmethod
    def configured(cls, name: str, cfg: dict[str, Any]) -> RunLog:
        logs = cfg.get("logs") or {}
        return cls(name, keep=int(logs.get("keep_laps", 3) or 0),
                   lap_bytes=int(logs.get("lap_mib", 768) or 0) * MIB,
                   battle_bytes=int(logs.get("battle_mib", 8) or 0) * MIB,
                   full_shots=logs.get("full_shots") is True)

    def new_lap(self) -> Path:
        """开新的一局：先把更早的记录删到只剩 keep − 1 局，再换一个新文件夹接着写。"""
        with self._shot_lock:
            self._accept_frames = False
            self._clear_ring()
            # 不允许旧一局的缓存跟着新一局的目录走。
        self._close_files()
        gone = prune_laps(self.keep_laps - 1 if self.keep_laps > 0 else 0, self.root,
                          force=self.keep_laps == 1, name=self.name)
        self.lap += 1
        stamp = paths.stamp()
        self.dir = self.root / f"{stamp}_{self.lap:02d}_{self.name}"
        try:
            self.dir.mkdir(parents=True)
        except FileExistsError:
            self.dir = self.root / f"{stamp}_{self.lap:02d}-{os.getpid()}-{time.time_ns()}_{self.name}"
            self.dir.mkdir()
        self._active = self.dir / ".active"
        self._active.write_text(str(os.getpid()), encoding="ascii")
        (self.dir / "shots").mkdir()
        self.t0 = time.time()
        self._log = open(self.dir / "log.txt", "a", encoding="utf-8")
        self._ev = open(self.dir / "events.jsonl", "a", encoding="utf-8")
        with self._shot_lock:
            self._n = 0
            self._accept_frames = True
        self.event("lap_start", lap=self.lap, at=time.strftime("%Y-%m-%dT%H:%M:%S"), source_id=self.source_id,
                   screenshot_mode="full" if self.full_shots else "failure_only")
        if gone:
            self.event("log_pruned", reason="count", folders=gone)
        self._prune_size()
        return self.dir

    def battle(self, record: dict[str, Any]) -> None:
        """每场战斗的那条记录：另外存在 logs/battles.jsonl，不跟着每局的文件夹删。"""
        self.root.parent.mkdir(parents=True, exist_ok=True)
        path = self.root.parent / "battles.jsonl"
        row = (json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        try:
            if self.battle_bytes > 0 and path.is_file() and path.stat().st_size + len(row) > self.battle_bytes:
                path.replace(path.with_name("battles.1.jsonl"))
        except OSError:
            pass   # 同一文件临时被占用时下次再轮转
        with path.open("ab") as f:
            f.write(row)

    def say(self, text: str = "", detail: bool = False) -> None:
        """写一行。detail=True 是“细节”（点在屏幕哪个坐标、按了多少毫秒、地图挪了几个像素、中途的加载画面）：
        brief 打开时这种行只进 log.txt，不在窗口里（界面的“详细输出”）显示。"""
        if self.echo and not (detail and self.brief):
            print(text, flush=True)
        self._log.write(f"[{time.strftime('%H:%M:%S')}] {text}\n")
        self._log.flush()

    def did(self, text: str) -> None:
        """brief 打开时在窗口里写一行“干了什么”（比如 队伍编组：点「战斗开始」）。不进 log.txt——那里有同一下的细节行。"""
        if self.echo and self.brief:
            print(text, flush=True)

    def event(self, kind: str, /, **data: Any) -> None:
        with self._event_lock:
            rec = {"t": round(time.time() - self.t0, 3), "kind": kind}
            rec.update({(f"{k}_" if k in rec else k): v for k, v in data.items()})     # 数据里的键不许盖掉这条记录是哪一种
            self._ev.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self._ev.flush()

    def _clear_ring(self) -> None:
        self._ring.clear()
        self._latest_raw = None
        self._incident = None
        self._ring_bytes = 0
        self._last_raw = float("-inf")

    def _enforce_limits(self) -> None:
        def over() -> bool:
            extra = [f for f in (self._latest_raw, self._incident) if f is not None]
            return (len(self._ring) + len(extra) > RING_FRAMES or
                    self._ring_bytes + sum(f[2].nbytes for f in extra) > RING_BYTES)
        while self._ring and over():
            self._ring_bytes -= self._ring.popleft()[2].nbytes
        if over():                   # 极大画面或很小的自定义测试上限，先舍弃较旧的故障现场
            self._incident = None

    def _append_frame(self, frame: tuple[float, str, np.ndarray]) -> None:
        self._ring.append(frame)
        self._ring_bytes += frame[2].nbytes
        self._enforce_limits()

    def _frame(self, img: np.ndarray, tag: str, *, owned: bool = False) -> tuple[float, str, np.ndarray] | None:
        # 屏幕接口可以重复使用缓冲区；独立连续副本不持有原图的整块底层内存。
        if img.nbytes > RING_BYTES:
            return None
        try:
            independent = (owned and img.base is None and img.flags.owndata and img.flags.c_contiguous
                           and not img.flags.writeable)
            return (time.time() - self.t0, tag, img if independent else img.copy(order="C"))
        except MemoryError:
            return None

    def keep(self, img: np.ndarray, *, owned: bool = False) -> None:
        """不改变识别采样。保留最后一眼、每半秒一份历史原图及操作证据，统一受帧数/字节数限制。"""
        with self._shot_lock:
            if not self._accept_frames:
                return
            now = time.monotonic()
            sampled = now - self._last_raw >= RING_SAMPLE_S
            # 先决定历史还是最新；真实独占只读图直接持有引用。
            # 未知/可写/ROI 的最新一眼也必须复制，否则异常导出可能变成下一帧。
            frame = self._frame(img, "screen", owned=owned)
            if frame is None:
                return
            self._latest_raw = None
            if sampled:
                self._append_frame(frame)
                self._last_raw = now
            else:
                self._latest_raw = frame
                # 最新帧无论多密集都至少留着；超限时淘汰最旧历史。
                self._enforce_limits()

    def shot(self, img: np.ndarray, tag: str, png: bool = False) -> str:
        """通常留在环形缓存；仅完整诊断写盘。未保存时返回空串，不制造不存在的文件链接。"""
        with self._shot_lock:
            if not self._accept_frames:
                return ""
            # 已缓存的同一张 MuMu 只读原图可以复用；标注、可写图、ROI 等仍复制。
            raw = self._latest_raw or (self._ring[-1] if self._ring else None)
            frame = self._frame(img, tag, owned=raw is not None and raw[2] is img)
            if frame is not None:
                if tag in INCIDENT_TAGS:
                    self._incident = frame
                    self._enforce_limits()
                else:
                    self._append_frame(frame)
            if not self.full_shots:
                return ""
            return self._write_shot(img, tag, png)

    def manual_review_shot(self, img: np.ndarray, tag: str) -> str:
        """扫描结束时明确无法自动辨认、必须由用户查看的头像；非正常流程截图。"""
        with self._shot_lock:
            return self._write_shot(img, tag, True) if self._accept_frames else ""

    def _write_shot(self, img: np.ndarray, tag: str, png: bool) -> str:
        self._n += 1
        name = f"{self._n:04d}_{tag}" + (".png" if png else ".jpg")
        path = self.dir / "shots" / name
        params = imgio.PNG_FAST if png else imgio.JPG_90
        try:
            timing = self.timing
            if timing is None:
                imgio.imwrite(path, img, params)
            else:
                start = time.perf_counter()
                data = imgio.encode(img, path.suffix, params)
                encoded = time.perf_counter()
                path.write_bytes(data)
                timing["shot_encode_s"] += encoded - start
                timing["shot_write_s"] += time.perf_counter() - encoded
                timing["shots"] += 1
        except Exception as error:
            # 证据写入失败不能盖掉原始错误或导致正常游戏中断。
            try:
                path.unlink(missing_ok=True)  # 不留下写到一半的坏图
            except OSError:
                pass
            try:
                self.event("screenshot_write_error", name=name, error=str(error))
            except (OSError, ValueError):
                pass
            return ""
        return name

    def begin_timing(self) -> None:
        now = time.perf_counter()
        self.timing = {"start": now, "since": now, "phase": "entry", "stages": {}, "page": "",
                       "page_changes": 0, "shots": 0, "shot_encode_s": 0.0, "shot_write_s": 0.0,
                       "decisions": {}, "decision_failures": 0}

    def judge_timing(self, task: str, acquired: bool, **data: Any) -> None:
        self.event("judge_timing", task=task, acquired=acquired, **data)
        if self.timing is not None:
            rows = self.timing["decisions"].setdefault(task, [])
            rows.append({k: v for k, v in data.items() if k != "issue"})
            self.timing["decision_failures"] += int(not acquired or bool(data.get("issue")))

    def game_phase(self, phase: str, page: str) -> None:
        stats = self.timing
        if stats is None:
            return
        if page != stats["page"]:
            stats["page_changes"] += bool(stats["page"])
            stats["page"] = page
        now = time.perf_counter()
        stages = stats["stages"]
        stages[stats["phase"]] = stages.get(stats["phase"], 0.0) + now - stats["since"]
        stats["phase"], stats["since"] = phase, now

    def end_timing(self, **result: Any) -> None:
        stats = self.timing
        if stats is None:
            return
        self.game_phase(stats["phase"], stats["page"])
        self.timing = None
        row = {k: v for k, v in stats.items() if k not in ("start", "since", "phase", "page")}
        row.update(result, seconds=stats["since"] - stats["start"], at=time.time(), lap=self.dir.name,
                   source_id=self.source_id)
        self.event("game_timing", **row)
        path = self.root.parent / "maze-timing.jsonl"
        try:
            if path.is_file() and path.stat().st_size > 4 * MIB:
                path.replace(path.with_name("maze-timing.1.jsonl"))
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as error:
            self.say(f"      未能保存单局阶段计时：{error}", detail=True)

    def dump_recent(self, tag: str = "last") -> list[str]:
        with self._shot_lock:
            if not self._accept_frames:
                return []
            frames = list(self._ring)
            if self._latest_raw is not None:
                frames.append(self._latest_raw)
            if self._incident is not None:
                frames.append(self._incident)
            frames.sort(key=lambda frame: frame[0])
            out = []
            for t, label, img in frames:
                name = self._write_shot(img, f"{tag}_{t:07.2f}s_{label}", png=True)
                if name:
                    out.append(name)
            self._clear_ring()
            if frames:
                try:
                    self.event("failure_screenshots", reason=tag, shots=out, cached=len(frames))
                    self.say(f"      已导出异常现场 {len(out)}/{len(frames)} 张截图（{tag}）。")
                except (OSError, ValueError):
                    pass
            return out

    def crash(self, exc: BaseException, **extra) -> None:
        """工具自己出错了（不是游戏画面的问题）：把出错的位置原样写进记录，再把最近几帧画面存下来。

        不这么做的话，错误只会在黑窗口里闪一下，记录里就只是“写到一半没了下文”。
        """
        import traceback
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.say(f"\n  × 工具自己出错了：{type(exc).__name__}: {exc}")
        self.say("  这是程序的毛病，不是你操作的问题。游戏停在当前画面，没有继续点。")
        for line in tb.rstrip().splitlines():
            self.say("    " + line)
        try:
            self.event("crash", error=f"{type(exc).__name__}: {exc}", trace=tb, **extra)
            self.dump_recent("crash")
        except Exception:  # noqa: BLE001
            pass

    def _close_files(self) -> None:
        for f in (self._log, self._ev):
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
        if self._active is not None:
            try:
                self._active.unlink(missing_ok=True)
            except OSError:
                pass
            self._active = None

    def close(self) -> None:
        with self._shot_lock:
            self._accept_frames = False
            self._clear_ring()
        self._prune_size()
        self._close_files()

    def _prune_size(self) -> None:
        if self.lap_bytes > 0 and self._ev is not None and not self._ev.closed:
            gone = prune_by_size(self.root, self.lap_bytes, protect=self.dir)
            if gone:
                self.event("log_pruned", reason="size", folders=gone)


# ---- 记录占的地方：一局的截图有两三百兆 ----
def save_run(project: Path, record: dict[str, Any], keep: int = RUNS_SHOWN) -> Path | None:
    """记一条运行记录（界面「统计 → 运行记录」照 V1.14 的样子列）：logs/runs/<开始时间>_<功能>.json，
    record = {key, title, started, ended, code, head（一句话：怎么结束的）, text（小结）}。写不了返回 None，不影响别的。
    完整的逐步记录和截图照旧只留最近几局（logs/laps），这里只有几行字。"""
    try:
        folder = Path(project) / "logs" / RUNS
        folder.mkdir(parents=True, exist_ok=True)
        started = float(record.get("started") or time.time())
        key = re.sub(r"[^0-9A-Za-z_]", "", str(record.get("key") or "run")) or "run"
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(started))}_{key}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        if keep > 0:
            old = sorted(f for f in folder.glob("*.json") if LAP_DIR.match(f.name))
            for f in old[:-keep]:
                f.unlink(missing_ok=True)
        return path
    except (OSError, TypeError, ValueError):
        return None


def run_records(project: Path, limit: int = RUNS_SHOWN) -> list[dict]:
    """运行记录，新的在前：[{when, title, head, text}]。读不了的那条跳过。"""
    try:
        files = sorted((f for f in (Path(project) / "logs" / RUNS).iterdir() if f.suffix == ".json" and LAP_DIR.match(f.name)),
                       key=lambda f: f.name, reverse=True)
    except OSError:
        return []
    out = []
    for f in files[:limit]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            started = float(d.get("started"))
            ended = float(d.get("ended") or started)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        out.append({"id": f.stem, "key": d.get("key"), "started": started, "ended": ended,
                    "when": time.strftime("%m-%d %H:%M", time.localtime(started)), "title": str(d.get("title") or ""),
                    "head": str(d.get("head") or ""), "text": str(d.get("text") or ""),
                    "games": d.get("games")})
    return out


def clear_run_records(project: Path) -> int:
    folder = project / "logs" / RUNS
    if not folder.resolve().is_relative_to(project.resolve()):
        raise ValueError("运行记录目录不在当前账号档案内。")
    removed = 0
    for file in folder.glob("*.json"):
        if LAP_DIR.match(file.name) and file.is_file():
            file.unlink(missing_ok=True)
            removed += 1
    return removed


def lap_dirs(root: Path | None = None) -> list[Path]:
    base = laps_root(root)
    if not base.is_dir():
        return []
    return sorted(d for d in base.iterdir() if d.is_dir() and LAP_DIR.match(d.name)
                  and not d.is_symlink() and not getattr(d, "is_junction", lambda: False)())


def _in_use(folder: Path) -> bool:
    marker = folder / ".active"
    try:
        pid = int(marker.read_text(encoding="ascii"))
        return psutil.Process(pid).create_time() <= marker.stat().st_mtime + 1.0
    except psutil.AccessDenied:
        return True
    except (OSError, ValueError, psutil.NoSuchProcess):
        return False


def usage(root: Path | None = None) -> tuple[int, int]:
    """现在留着几局的记录、一共占多少字节。"""
    dirs = lap_dirs(root)
    return len(dirs), sum(_folder_bytes(d) for d in dirs)


def _folder_bytes(folder: Path) -> int:
    total = 0
    for f in folder.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def prune_by_size(root: Path, limit: int, protect: Path) -> int:
    """从最旧的完整记录开始清理，当前记录保留。"""
    items = [(d, _folder_bytes(d)) for d in lap_dirs(root)]
    total, gone = sum(size for _, size in items), 0
    for folder, size in items:
        if total <= limit:
            break
        if folder == protect or _in_use(folder):
            continue
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            total -= size
            gone += 1
    return gone


def prune_laps(keep: int, root: Path | None = None, force: bool = False, name: str | None = None) -> int:
    """只留最近 keep 局的文件夹，更早的整个删掉。keep <= 0 = 什么都不删（force：keep 为 0 也照删，留 0 局）。
    name：只数、只删同一种的；不给则按所有功能一起算。
    返回删了几局。只动 logs/laps 下面「日期-时间_名字」这种文件夹，别的不碰。"""
    if keep <= 0 and not force:
        return 0
    dirs = lap_dirs(root)
    if name is not None:
        dirs = [d for d in dirs if d.name.split("_", 2)[-1] == name]
    old = dirs[:-keep] if keep > 0 else dirs
    gone = 0
    for d in old:
        if _in_use(d):
            continue
        shutil.rmtree(d, ignore_errors=True)
        gone += 0 if d.exists() else 1
    return gone

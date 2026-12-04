"""运行日志：每出发一次（一局）一个文件夹，里面有文字记录、逐步事件和截图，出了问题可以回看。

logs/
  laps/<时间>_<第几局>_<名字>/
    log.txt        人能直接读的流水账
    events.jsonl   每一步一行（看到了什么页面、打算做什么、实际点了哪里）
    shots/         每一步操作前的截图（JPG）；出错时最后几帧另存为 PNG
  battles.jsonl    每场战斗一条固定结构的记录（见 events.py）。单独保存，不跟着上面的文件夹一起删
  runs/<开始时间>_<功能>.json   界面「统计 → 运行记录」的一条（每跑一次「黎明界迷宫」「扫描角色和练度」记一条：怎么结束的 + 小结）。
                   只有几行字，也不跟着删

只留最近几局的文件夹（设置 logs.keep_laps，默认 3）：开新的一局前把更早的整个删掉，因为截图太占地方。
"""
from __future__ import annotations

import collections
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np

from longniang_pcr.ops import imgio
from longniang_pcr import paths

LAP_DIR = re.compile(r"^\d{8}-\d{6}_")


LAPS = "laps"
RUNS = "runs"
RUNS_SHOWN = 200          # 「运行记录」最多列这么多次（新的在前）；记录本身不删（「恢复初始状态」才清）


def laps_root(root: Path | None = None) -> Path:
    """运行记录放在哪：logs/laps。（开发时单独放 logs/测试版 的那一支，出 V1.0 时删了。）"""
    if root is not None:
        return root
    return paths.logs_dir() / LAPS


def project_laps(project: Path) -> Path:
    """某个项目文件夹的运行记录放在哪（界面的「统计」、导出报告用）。"""
    return Path(project) / "logs" / LAPS


class RunLog:
    def __init__(self, name: str, echo: bool = True, root: Path | None = None, keep: int = 0):
        self.root, self.name, self.keep_laps = laps_root(root), name, keep
        self.echo = echo
        self.brief = False                           # 窗口里只写干了什么（用户要的：不用写到点击坐标这么细）；log.txt 和 events.jsonl 照旧写全
        self._ring: collections.deque[tuple[float, np.ndarray]] = collections.deque(maxlen=6)
        self.lap = 0
        self._log = self._ev = None
        self.new_lap()

    def new_lap(self) -> Path:
        """开新的一局：先把更早的记录删到只剩 keep − 1 局，再换一个新文件夹接着写。"""
        self._close_files()
        prune_laps(self.keep_laps - 1 if self.keep_laps > 0 else 0, self.root, force=self.keep_laps == 1)     # 不分种类，只留最近几次
        self.lap += 1
        self.dir = self.root / f"{paths.stamp()}_{self.lap:02d}_{self.name}"     # 带上第几局：同一秒里开的两局也按先后排
        (self.dir / "shots").mkdir(parents=True, exist_ok=True)
        self.t0 = time.time()
        self._log = open(self.dir / "log.txt", "a", encoding="utf-8")
        self._ev = open(self.dir / "events.jsonl", "a", encoding="utf-8")
        self._n = 0
        self.event("lap_start", lap=self.lap, at=time.strftime("%Y-%m-%dT%H:%M:%S"))
        return self.dir

    def battle(self, record: dict[str, Any]) -> None:
        """每场战斗的那条记录：另外存在 logs/battles.jsonl，不跟着每局的文件夹删。"""
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with open(self.root.parent / "battles.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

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
        rec = {"t": round(time.time() - self.t0, 3), "kind": kind}
        rec.update({(f"{k}_" if k in rec else k): v for k, v in data.items()})     # 数据里的键不许盖掉这条记录是哪一种
        self._ev.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        self._ev.flush()

    def keep(self, img: np.ndarray) -> None:
        """记住最近几帧（只放内存），出错时一起存下来。"""
        self._ring.append((time.time() - self.t0, img))

    def shot(self, img: np.ndarray, tag: str, png: bool = False) -> str:
        self._n += 1
        name = f"{self._n:04d}_{tag}" + (".png" if png else ".jpg")
        imgio.imwrite(self.dir / "shots" / name, img, imgio.PNG_FAST if png else imgio.JPG_90)
        return name

    def dump_recent(self, tag: str = "last") -> list[str]:
        out = []
        for t, img in list(self._ring):
            out.append(self.shot(img, f"{tag}_{t:07.2f}s", png=True))
        self._ring.clear()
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

    def close(self) -> None:
        self._close_files()


# ---- 记录占的地方：一局的截图有两三百兆 ----
def save_run(project: Path, record: dict[str, Any]) -> Path | None:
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
        return path
    except (OSError, TypeError, ValueError):
        return None


def run_records(project: Path, limit: int = RUNS_SHOWN) -> list[dict[str, str]]:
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
        except (OSError, ValueError, TypeError):
            continue
        out.append({"when": time.strftime("%m-%d %H:%M", time.localtime(started)), "title": str(d.get("title") or ""),
                    "head": str(d.get("head") or "")[:80], "text": str(d.get("text") or "")[:4000]})
    return out


def lap_dirs(root: Path | None = None) -> list[Path]:
    base = laps_root(root)
    if not base.is_dir():
        return []
    return sorted(d for d in base.iterdir() if d.is_dir() and LAP_DIR.match(d.name))


def usage(root: Path | None = None) -> tuple[int, int]:
    """现在留着几局的记录、一共占多少字节。"""
    dirs, total = lap_dirs(root), 0
    for d in dirs:
        for f in d.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
    return len(dirs), total


def prune_laps(keep: int, root: Path | None = None, force: bool = False, name: str | None = None) -> int:
    """只留最近 keep 局的文件夹，更早的整个删掉。keep <= 0 = 什么都不删（force：keep 为 0 也照删，留 0 局）。
    name：只数、只删同一种的（开发版用：训练开了几次，把黎明界那几局连同自动装备前后的截图挤掉了，所以开发版按种类各留各的）。
    正式版不给 name：不分种类，只留最近 keep 次。
    返回删了几局。只动 logs/laps 下面「日期-时间_名字」这种文件夹，别的不碰。"""
    if keep <= 0 and not force:
        return 0
    dirs = lap_dirs(root)
    if name is not None:
        dirs = [d for d in dirs if d.name.split("_", 2)[-1] == name]
    old = dirs[:-keep] if keep > 0 else dirs
    gone = 0
    for d in old:
        shutil.rmtree(d, ignore_errors=True)
        gone += 0 if d.exists() else 1
    return gone

"""Read-only, project-local logical file-size inventory for the GUI.

No content reads, no cache connections or directory creation. Counts each
physical file at most once where an inode/file ID is available. Does not
follow links/reparse points or enumerate external worktree Git metadata.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from longniang_pcr.sim.cache import cache_files


ROWS = (
    ("result_cache", "模拟结果缓存", "当前代、上一代及事务/迁移文件；任务结束且未占用时可清理"),
    ("pcrcalc_data", "PCRCalculator 游戏资料", "模拟数据、模型及本地游戏资料快照"),
    ("pcrcalc", "PCRCalculator 程序", "模拟程序安装、导入及版本文件"),
    ("python", "Python 运行环境", "便携 Python、已安装依赖及 GPU 扩展"),
    ("runtime_cache", "其他运行缓存", "依赖下载缓存、.NET 解包及临时文件"),
    ("opening", "刷开局组件", "刷开局所需的依赖与本地资料"),
    ("profiles", "账号档案", "各独立账号的设置、数据等（日志另计）"),
    ("logs", "运行日志与截图", "含账号档案内的运行记录和导出排查包"),
    ("learned", "本机学习与账号数据", "随游玩学习的头像、公会记录及旧式账号练度"),
    ("training", "随程序附带的资料", "训练、头像、敌人及事件资料"),
    ("program", "程序与资源", "源码、界面资源、文档、测试及启动器"),
    ("runtime_other", "其他运行数据", "运行设置、更新备份、生命周期记录及未单列文件"),
    ("other", "其他文件", "程序目录内未单列的文件；不含外部目录"),
)

# These are the exact cache-owned filenames, not a broad '*.sqlite' wildcard.
CACHE_NAMES = frozenset(p.name for p in cache_files(Path("sim_cache.sqlite")))
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _category(parts: tuple[str, ...]) -> str:
    first, *tail = parts
    second = tail[0] if tail else ""
    if first == "runtime":
        if len(parts) == 2 and second in CACHE_NAMES:
            return "result_cache"
        if second == "pcrcalc_data":
            return "pcrcalc_data"
        if second == "pcrcalc":
            return "pcrcalc"
        if second in ("python", "venv", "gpu"):
            return "python"
        if second in ("cache", "dotnet", "tmp"):
            return "runtime_cache"
        if second == "opening-autopcr":
            return "opening"
        if second == "profiles":
            if len(parts) >= 4 and parts[3] in ("logs", "排查包", "screenshots"):
                return "logs"
            return "profiles"
        return "runtime_other"
    if first == "data":
        if second == "gamedata":
            return "pcrcalc_data"
        if second in ("learned", "account.json", "account.上一份.json"):
            return "learned"
        if second in ("train", "faces.json", "enemies.json", "events.json"):
            return "training"
        return "other"
    if first in ("logs", "排查包", "screenshots"):
        return "logs"
    if first == "导入":
        return "pcrcalc"
    if first in ("assets", "config", "docs", "longniang_pcr", "tools", "tests", "README.md",
                 "CHANGELOG.md", ".gitignore", "AGENTS.md", "新龙娘pcr.exe"):
        return "program"
    return "other"


def _link(s: os.stat_result) -> bool:
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & REPARSE)


def usage(root: Path) -> dict:
    """Return one non-overlapping inventory snapshot (logical file bytes).

    Missing optional rows are reported as absent, not scan failures.
    Unreadable/removed-during-scan paths and ignored links mark the result as
    incomplete. All diagnostic counters/labels avoid revealing personal paths.
    """
    root = Path(root)
    rows = {key: {"key": key, "label": label, "bytes": 0, "detail": detail,
                  "clearable": key == "result_cache", "files": 0, "present": False}
            for key, label, detail in ROWS}
    errors = skipped_links = skipped_git = 0
    # Only track multiply linked file IDs; on Windows lstat supplies file IDs
    # where DirEntry.stat() may return st_ino/st_dev/st_nlink == 0.
    counted: dict[tuple[int, int], tuple[str, int]] = {}

    def add(key: str, s: os.stat_result) -> None:
        row = rows[key]
        row["present"] = True
        size = max(0, int(s.st_size))
        if s.st_nlink > 1 and s.st_ino:
            file_id = (s.st_dev, s.st_ino)
            duplicate = counted.get(file_id)
            if duplicate:
                old_key, old_size = duplicate
                # Do not attribute shared bytes to deletable cache if another
                # (non-cache) hard link in the tree retains those same bytes.
                if old_key != "result_cache" or key == "result_cache":
                    return
                rows[old_key]["files"] -= 1
                rows[old_key]["bytes"] -= old_size
                size = old_size
            counted[file_id] = (key, size)
        row["files"] += 1
        row["bytes"] += size

    def read_root() -> Path | None:
        nonlocal errors, skipped_links
        try:
            s = root.lstat()
            if _link(s):
                skipped_links += 1
                return None
            if not stat.S_ISDIR(s.st_mode):
                errors += 1
                return None
            return root.resolve(strict=True)
        except OSError:
            errors += 1
            return None

    canonical = read_root()
    if canonical is not None:
        stack: list[tuple[Path, tuple[str, ...]]] = [(canonical, ())]
        while stack:
            directory, parts = stack.pop()
            try:
                # Re-check before enumerating, including junctions and directory
                # paths changed while the previous level was being scanned.
                s = directory.lstat()
                if _link(s) or directory.resolve(strict=True) != canonical.joinpath(*parts):
                    skipped_links += 1
                    continue
                if not stat.S_ISDIR(s.st_mode):
                    errors += 1
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if entry.name.casefold() == ".git":
                            skipped_git += 1
                            continue
                        rel = parts + (entry.name,)
                        path = Path(entry.path)
                        try:
                            s = path.lstat()
                            if _link(s):
                                skipped_links += 1
                                continue
                            key = _category(rel)
                            if stat.S_ISDIR(s.st_mode):
                                # A directory merely named sim_cache.sqlite is
                                # not a result-cache file or safe to clear.
                                if key != "result_cache":
                                    rows[key]["present"] = True
                                stack.append((path, rel))
                            elif stat.S_ISREG(s.st_mode):
                                add(key, s)
                            else:
                                errors += 1
                        except OSError:
                            errors += 1
            except OSError:
                errors += 1
    # A hardlinked cache filename may physically be present but contribute
    # zero reclaimable unique bytes, which is intentional.
    return {"rows": list(rows.values()),
            "total_bytes": sum(row["bytes"] for row in rows.values()),
            "incomplete": bool(errors or skipped_links),
            "missing": [key for key, row in rows.items() if not row["present"]],
            "errors": errors, "skipped_links": skipped_links, "skipped_git": skipped_git}

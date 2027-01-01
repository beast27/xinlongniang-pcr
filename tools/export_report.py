"""导出排查包：出了问题的时候点一下，把排查要用的东西打成一个 zip，放在项目文件夹的「排查包」里。只读文件，不碰游戏。

装进去的：最近几局的记录（log.txt、events.jsonl）和截图——停下、拿不准时另存的那几张（PNG）先装，再装最近一局的最后几十张；
每场战斗的记录（logs/battles.jsonl 的最后一段）、设置、公会成绩、账号数据（扫描生成的），模拟程序自己的输出（最后一段），
还有一页环境信息（系统、Python、组件版本、模拟程序的版本和状态）。
不装的：头像库这类大文件；截图超过上限（默认 40 MB）就不再往里放。
注意：截图是游戏画面，上面看得到角色和玩家名字；环境信息里有项目文件夹的路径（带电脑的用户名）。发给别人之前知道一下。
"""
from __future__ import annotations

import json
import os
import platform
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, profiles  # noqa: E402
from longniang_pcr.ui import console, runlog

LAPS = 3                    # 装最近几局
LAST_SHOTS = 40             # 最近一局：最后这么多张截图都装
MAX_MB = 40.0               # 截图一共最多这么大（记录文件不算，它们压得很小）
STOP_PER_GROUP = 2          # 同一次停下连着存的一串（几乎一样）：只装头尾两张
SMALL_MB = 3.0              # data/learned 里比这个大的文件不装（头像库）
BATTLES_TAIL = 400_000      # battles.jsonl 只装最后这么多字节
OUT_DIR = "排查包"


def shots_of(lap: Path) -> list[Path]:
    return sorted((lap / "shots").glob("*.*")) if (lap / "shots").is_dir() else []


def stop_shots(lap: Path) -> list[Path]:
    """这一局里「为什么停下」的截图：停下、拿不准时另存的都是 PNG。连着存的一串（序号挨着）只留头尾，省地方。"""
    out: list[Path] = []
    group: list[Path] = []
    last_no = None
    for p in shots_of(lap):
        if p.suffix.lower() != ".png":
            continue
        head = p.name.split("_", 1)[0]
        no = int(head) if head.isdigit() else None
        if group and not (no is not None and last_no is not None and no == last_no + 1):
            out.extend(group if len(group) <= STOP_PER_GROUP else [group[0], group[-1]])
            group = []
        group.append(p)
        last_no = no
    out.extend(group if len(group) <= STOP_PER_GROUP else [group[0], group[-1]])
    return out


def ordered_shots(laps_newest_first: list[Path]) -> list[tuple[Path, Path]]:
    """要装的截图，按要紧的程度排好（额度从前往后给）：先是每一局里「为什么停下」的（最新的一局在前），再是最近一局的最后几十张。"""
    out: list[tuple[Path, Path]] = []
    seen: set[Path] = set()

    def take(lap: Path, shots: list[Path]) -> None:
        for p in shots:
            if p not in seen:
                seen.add(p)
                out.append((lap, p))

    for lap in laps_newest_first:
        take(lap, list(reversed(stop_shots(lap))))               # 离结束越近的越先装
    if laps_newest_first:
        take(laps_newest_first[0], list(reversed(shots_of(laps_newest_first[0])[-LAST_SHOTS:])))
    return out


def env_info(root: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "system": platform.platform(), "python": sys.version.split()[0],
                            "project": str(root), "path_has_non_ascii": not paths.is_ascii(root)}
    try:
        import longniang_pcr

        info["version"] = str(getattr(longniang_pcr, "__version__", ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib import metadata

        for pkg in ("numpy", "opencv-python", "opencv-python-headless", "rapidocr", "rapidocr-onnxruntime", "onnxruntime"):
            try:
                info.setdefault("packages", {})[pkg] = metadata.version(pkg)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    try:                                             # 模拟程序在哪、什么版本、现在什么状态
        from longniang_pcr.sim import install

        cfg = config.load()
        where = install.server_dir(cfg)
        state = {}
        try:
            state = json.loads((paths.runtime_dir() / "sim_server.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        info["sim"] = {"server_dir": where, "version": install.version_of(where), "state": state.get("state", ""),
                       "reason": state.get("reason", ""), "cn_version": state.get("cn_version", "")}
    except Exception:  # noqa: BLE001
        pass
    try:                                             # 代码有没有被动过：记最新改动的那个文件和时间
        files = [p for d in ("longniang_pcr", "tools") for p in (root / d).rglob("*.py") if "dev" not in p.parts]
        newest = max(files, key=lambda p: p.stat().st_mtime)
        info["code"] = {"files": len(files), "newest": str(newest.relative_to(root)),
                        "newest_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(newest.stat().st_mtime))}
    except Exception:  # noqa: BLE001
        pass
    try:
        from longniang_pcr.sim import cache as result_cache

        rt = paths.runtime_dir() if root == paths.PROJECT_ROOT else root / "runtime"
        info["sim_cache"] = result_cache.disk_usage(rt / "sim_cache.sqlite", limit_mib=config.sim_cache_limit_mib(config.load()))
    except (OSError, ValueError):
        pass
    return info


def build(root: Path | None = None, out: Path | None = None, laps: int = LAPS, max_mb: float = MAX_MB,
          say: Callable[[str], None] = print) -> Path:
    """打包，返回 zip 的路径。"""
    root = Path(root or paths.PROJECT_ROOT)
    profile_root = profiles.current().root if root == paths.PROJECT_ROOT else root
    out_dir = Path(out or root / OUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"新龙娘pcr_排查包_{time.strftime('%Y%m%d-%H%M%S')}.zip"
    budget = max_mb * 1024 * 1024
    used, skipped, counts = 0.0, 0, {"laps": 0, "shots": 0}
    lap_dirs = runlog.lap_dirs(runlog.project_laps(profile_root))[-laps:] if laps > 0 else []
    newest_first = list(reversed(lap_dirs))
    big: list[str] = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        def add(p: Path, arc: str) -> None:
            try:
                z.write(p, arc)
            except OSError:
                pass

        for lap in newest_first:
            counts["laps"] += 1
            for name in ("log.txt", "events.jsonl"):
                if (lap / name).is_file():
                    add(lap / name, f"laps/{lap.name}/{name}")
        for lap, shot in ordered_shots(newest_first):
            try:
                size = shot.stat().st_size
            except OSError:
                continue
            if used + size > budget:
                skipped += 1
                continue
            add(shot, f"laps/{lap.name}/shots/{shot.name}")
            used += size
            counts["shots"] += 1
        for name in ("sim_server.log", "sim_server.1.log", "sim_server.2.log", "模拟安装.log", "窗口.log"):
            f = root / "logs" / name
            if f.is_file():
                try:
                    z.writestr(name, f.read_bytes()[-BATTLES_TAIL:])
                except OSError:
                    pass
        battles = profile_root / "logs" / "battles.jsonl"
        if battles.is_file():
            try:
                data = battles.read_bytes()[-BATTLES_TAIL:]
                z.writestr("battles.jsonl", data[data.find(b"\n") + 1:] if len(data) == BATTLES_TAIL else data)
            except OSError:
                pass
        if profile_root == root:
            if (root / "config" / "settings.json").is_file():
                add(root / "config" / "settings.json", "config/settings.json")
        else:
            z.writestr("config/settings.json", json.dumps(config.load(), ensure_ascii=False, indent=2))
        for rel in ("data/account.json", "logs/soak.json"):
            if (profile_root / rel).is_file():
                add(profile_root / rel, rel)
        learned = profile_root / "data" / "learned"
        for p in sorted(learned.glob("*.json")) if learned.is_dir() else []:
            if p.stat().st_size <= SMALL_MB * 1024 * 1024:
                add(p, f"learned/{p.name}")
            else:
                big.append(f"{p.name}（{p.stat().st_size / 1e6:.1f} MB，没装）")
        info = env_info(root)
        info.update(laps=[lap.name for lap in lap_dirs], shots=counts["shots"], shots_skipped=skipped, big_files=big)
        z.writestr("环境信息.json", json.dumps(info, ensure_ascii=False, indent=1))
    say(f"    装了最近 {counts['laps']} 局的记录、{counts['shots']} 张截图" + (f"（另有 {skipped} 张因为超过 {max_mb:g} MB 没装）" if skipped else "")
        + "，还有战斗记录、设置、公会成绩和环境信息。")
    return target


def main() -> int:
    console.setup()
    print("")
    print("  导出排查包：把最近几局的记录、关键截图、设置和环境信息打成一个 zip。只读文件，不碰游戏。")
    try:
        target = build()
    except Exception as e:  # noqa: BLE001
        print(f"  × 没打成：{type(e).__name__}: {e}")
        return 1
    print(f"  ✓ 打好了：{target}（{target.stat().st_size / 1e6:.1f} MB）")
    print("  提醒：里面有游戏截图（看得到角色和玩家名字）和项目文件夹的路径，发给别人之前知道一下。")
    try:
        os.startfile(str(target.parent))             # noqa: S606  打开那个文件夹，方便拿文件（只在 Windows 上有）
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)

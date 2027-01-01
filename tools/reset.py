"""恢复初始状态：把新龙娘pcr 变回刚拿到手时的样子。

清掉的（都是用的过程中这台电脑上产生的东西）：
  logs/                 运行记录和截图、每场战斗的记录
  data/learned/         边打边学的东西：头像、各公会的成绩
  data/account.json     「扫描角色和练度」写的账号数据
  排查包/               导出过的排查包
  config/settings.json  改回默认设置
  界面记住的选择、临时文件（在 runtime/ 里）
不动的：程序本身（exe、longniang_pcr、tools、assets、data 里随版本带的资料表）、Python 运行环境、判断模块、游戏和模拟器。

清之前把要清的东西列出来；从界面上点的已经在界面上确认过，命令行里会再问一遍（默认是「不」）。清掉以后找不回来。
只删上面写的这几处，别的一概不碰。只用 Python 自带的库。

命令行：python tools/reset.py          列出来、问一遍再清
        python tools/reset.py --yes    不问直接清
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from longniang_pcr.sim import cache as result_cache
# 项目文件夹里要清的：（相对路径, 说明）
IN_ROOT = (("logs", "运行记录和截图、每场战斗的记录"), ("data/learned", "边打边学的东西（头像、各公会的成绩）"),
           ("data/account.json", "「扫描角色和练度」写的账号数据"), ("data/account.上一份.json", "账号数据的上一份"),
           ("排查包", "导出过的排查包"))
# 运行环境那个文件夹里要清的
IN_RT = (("gui_prefs.json", "界面记住的选择"), ("tmp", "临时文件"))
SETTINGS = "config/settings.json"


def default_settings(root: Path) -> str | None:
    """刚拿到手时 config/settings.json 里写的是什么（longniang_pcr/config.py 里定的）。拿不到返回 None。"""
    try:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from longniang_pcr import config

        return config.default_file_text()
    except Exception:  # noqa: BLE001
        return None


def measure(path: Path) -> tuple[int, int]:
    """（几个文件, 一共多少字节）。"""
    if path.is_file():
        return 1, path.stat().st_size
    n = size = 0
    for p in path.rglob("*"):
        try:
            if p.is_file():
                n, size = n + 1, size + p.stat().st_size
        except OSError:
            pass
    return n, size


def plan(root: Path, rt: Path) -> list[tuple[Path, str, int, int]]:
    """现在有哪些要清：（路径, 说明, 几个文件, 多少字节）。只列上面写的那几处里真的存在的。"""
    out = []
    for base, items in ((root, IN_ROOT), (rt, IN_RT)):
        for rel, what in items:
            p = base.joinpath(*rel.split("/"))
            if p.is_symlink() or not p.exists():       # 链接不跟着走、也不删
                continue
            n, size = measure(p)
            if p.is_file() or n or any(p.iterdir()):
                out.append((p, what, n, size))
    for p in result_cache.cache_files(rt / "sim_cache.sqlite"):
        if p.is_file() and not p.is_symlink():
            n, size = measure(p)
            out.append((p, "模拟结果缓存", n, size))
    return out


def settings_changed(root: Path) -> bool:
    """设置文件在、而且和默认的不一样（没有这个文件 = 本来就是默认设置）。"""
    want = default_settings(root)
    f = root.joinpath(*SETTINGS.split("/"))
    if want is None or not f.is_file():
        return False
    try:
        return f.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip() != want.strip()
    except OSError:
        return True


def wipe(path: Path) -> list[Path]:
    """删掉一个文件 / 整个文件夹。正被别的程序开着、删不掉的文件：把里面清空，留个空文件。返回没删掉的。"""
    left: list[Path] = []

    def empty(p: Path) -> None:
        try:
            with open(p, "w", encoding="utf-8"):
                pass
        except OSError:
            pass
        left.append(p)

    if path.is_file():
        try:
            path.unlink()
        except OSError:
            empty(path)
        return left
    for p in sorted(path.rglob("*"), key=lambda x: len(x.parts), reverse=True):      # 先里后外
        try:
            if p.is_dir() and not p.is_symlink():
                p.rmdir()
            else:
                p.unlink()
        except OSError:
            if p.is_file():
                empty(p)
    try:
        path.rmdir()
    except OSError:
        pass
    return left


def human(size: int) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB" if size >= 1e5 else f"{size / 1e3:.0f} KB"


def ask_no(prompt: str) -> bool:
    try:
        s = input(prompt + " [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return s in ("y", "yes", "是", "好", "1")


def run(args: list[str], root: Path = ROOT, rt: Path | None = None, ask: Callable[[str], bool] = ask_no,
        say: Callable[[str], None] = print, from_gui: bool | None = None) -> int:
    rt = rt or root / "runtime"
    from_gui = os.environ.get("LNPCR_GUI") == "1" if from_gui is None else from_gui
    say("")
    say("  恢复初始状态：把新龙娘pcr 变回刚拿到手时的样子。")
    if not (root / "tools" / "gui.py").is_file() or not (root / "longniang_pcr" / "__init__.py").is_file():
        say(f"  × {root} 看着不像新龙娘pcr 的文件夹（里面没有 tools/gui.py），什么都没动。")
        return 1
    profile_root = root
    if root == ROOT and rt == root / "runtime":
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from longniang_pcr import profiles

        profile_root = profiles.current().root
        if profile_root != root:
            rt = profile_root
            say("  本次恢复适用于当前账号档案。")
    todo = plan(profile_root, rt)
    reset_settings = settings_changed(root) if profile_root == root else (profile_root / SETTINGS).is_file()
    if not todo and not reset_settings:
        say("  已经是刚拿到手时的样子了，没有要清的。")
        return 0
    say("  会清掉这些（清掉以后找不回来）：")
    for p, what, n, size in todo:
        say(f"    · {what}：{p}" + (f"（{n} 个文件，{human(size)}）" if p.is_dir() else ""))
    if reset_settings:
        say(f"    · 设置改回默认：{profile_root / SETTINGS}")
    say("  不动的：程序本身、Python 运行环境、判断模块、游戏和模拟器。")
    if "--yes" not in args and not from_gui and not ask("  确定要恢复初始状态吗？"):      # 界面上点的：点之前已经在界面上确认过了
        say("  没有恢复，什么都没动。")
        return 0
    left: list[Path] = []
    disk_cache = rt / "sim_cache.sqlite"
    try:
        owner = result_cache.acquire_owner(disk_cache)
    except OSError as exc:
        say(f"  ! 无法锁定模拟缓存，未恢复初始状态：{exc}")
        return 1
    if owner is None:
        say("  ! 模拟缓存正在被另一进程使用。停止正在运行的程序后再恢复，未删除任何内容。")
        return 1
    try:
        left = result_cache.clear_owned_cache(disk_cache)
        if left:
            say("  ! 模拟缓存无法安全删除。可能仍在使用，请停止其他程序后再恢复。")
            return 1
        cache_files = set(result_cache.cache_files(disk_cache))
        for p, _what, _n, _size in todo:
            if p not in cache_files:
                left += wipe(p)
    finally:
        owner.close()
    if reset_settings:
        f = profile_root / SETTINGS
        try:
            if profile_root == root:
                f.write_text(default_settings(root) or "", encoding="utf-8", newline="\n")
            else:
                f.unlink(missing_ok=True)
        except OSError as e:
            say(f"  ! 设置没改回去（{e}）。")
    if left:
        say(f"  有 {len(left)} 个文件正被开着、删不掉，已经把里面清空了（比如这一次自己的记录）。")
    say("")
    say("  ✓ 恢复好了：运行记录、边打边学的东西、账号数据、界面记住的选择都清掉了。" + ("界面上的选项要关掉重开一次才会变回默认。" if from_gui else ""))
    return 0


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    code = run(sys.argv[1:])
    if os.environ.get("LNPCR_GUI") != "1":
        try:
            input("  按回车继续……")
        except (EOFError, KeyboardInterrupt):
            pass
    return code


if __name__ == "__main__":
    sys.exit(main())

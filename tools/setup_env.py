"""装依赖：新龙娘pcr.exe 第一次准备运行环境、或者发现依赖不全时，用运行环境里的 python 跑这个。只用标准库（依赖还没装的时候也能跑）。

要装的：numpy、opencv-python（看图）、psutil（找 MuMu）、rapidocr + onnxruntime（读字）。
都装进 %LOCALAPPDATA%\\longniang-pcr\\venv，不动电脑上别的 Python。装好以后在 %LOCALAPPDATA%\\xinlongniang-pcr\\deps_ok.json
记一笔（要装的清单），exe 看到这一笔、而且清单没变，就直接打开界面，不再检查。

命令行：python tools/setup_env.py          检查，缺什么装什么
        python tools/setup_env.py --check  只检查（全了返回 0，缺了返回 1），不装
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# （import 时的名字, pip 里的名字）。改了这张表，deps_ok.json 里记的就对不上了，exe 会重新跑一遍这个脚本。
NEEDED = [("numpy", "numpy"), ("cv2", "opencv-python"), ("psutil", "psutil"), ("onnxruntime", "onnxruntime"), ("rapidocr", "rapidocr")]
MARK = "deps_ok.json"


def app_dir() -> Path:
    """新龙娘pcr 自己的运行目录（记「依赖装好了」那一笔的地方）。"""
    base = os.environ.get("LNPCR_RUNTIME") or os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")), "xinlongniang-pcr")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def has(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except Exception:  # noqa: BLE001
        return False


def missing() -> list[str]:
    importlib.invalidate_caches()
    return [pkg for mod, pkg in NEEDED if not has(mod)]


def pip_install(pkgs: list[str]) -> bool:
    """有 uv 用 uv 装（快），没有用 pip。都走 Windows 设置里的代理（pip / uv 自己会读环境变量里的代理）。"""
    uv = os.environ.get("LNPCR_UV") or ""
    if uv and os.path.exists(uv):
        cmd = [uv, "pip", "install", "--python", sys.executable] + pkgs
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"] + pkgs
    try:
        return subprocess.call(cmd) == 0
    except OSError as e:
        print(f"   安装命令没能运行：{e}")
        return False


def write_mark() -> None:
    d = {"needed": [pkg for _mod, pkg in NEEDED], "python": sys.executable, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        (app_dir() / MARK).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        print(f"   （没记上「依赖装好了」：{e}。下次打开还会再检查一遍，不影响用）")


def ensure() -> bool:
    need = missing()
    if not need:
        write_mark()
        return True
    print(f" [3/3] 安装依赖：{'、'.join(need)}（需要联网，几分钟）")
    pip_install(need)
    still = missing()
    if still:
        print("")
        print(f" 这些依赖没装上：{'、'.join(still)}")
        print(" 多半是网络问题（连不上 PyPI）。检查网络（需要的话开着代理）以后，再双击一次“新龙娘pcr.exe”就会接着装。")
        return False
    write_mark()
    print(" 依赖装好了。")
    return True


def main(argv: list[str]) -> int:
    if "--check" in argv:
        need = missing()
        print("缺：" + "、".join(need) if need else "依赖都在。")
        return 1 if need else 0
    ok = ensure()
    if not ok and not os.environ.get("LNPCR_NO_PAUSE"):     # 新龙娘pcr.exe 叫的时候由它等（进度窗口里是等人关窗口），这里不等
        try:
            input(" 按回车关闭这个窗口……")
        except EOFError:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

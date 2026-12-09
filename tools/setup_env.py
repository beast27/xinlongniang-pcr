"""首次启动时准备程序目录内的 Python 依赖和刷开局资料。"""
from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import paths
from longniang_pcr.maze import opening

NEEDED = [("numpy", "numpy"), ("cv2", "opencv-python"), ("psutil", "psutil"),
          ("onnxruntime", "onnxruntime"), ("rapidocr", "rapidocr")]
MARK = "deps_ok.json"


def missing() -> list[str]:
    importlib.invalidate_caches()
    return [pkg for module, pkg in NEEDED if importlib.util.find_spec(module) is None]


def ensure() -> bool:
    runtime = paths.runtime_dir()
    if not Path(sys.prefix).resolve().is_relative_to(runtime):
        print(" 请双击「新龙娘pcr.exe」准备程序内的 Python 环境。")
        return False
    need = missing()
    try:
        if need:
            print(f" 正在准备运行依赖：{'、'.join(need)}", flush=True)
            subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                            "--no-cache-dir", *need], check=True, env=paths.portable_env())
            if missing():
                print(" 运行依赖准备失败。请重新启动程序。")
                return False
        # 刷开局的依赖不在这里装：等第一次真正用「刷开局」时再准备（见 tools/opening.py:setup），
        # 免得联网不通时连主界面都打不开。这里只准备迷宫本身要用的 5 个包。
        marker = runtime / MARK
        if not marker.is_file():
            marker.write_text(json.dumps({"needed": [pkg for _mod, pkg in NEEDED]}), encoding="utf-8")
    except (OSError, opening.OpeningError, subprocess.SubprocessError) as exc:
        print(f" 运行环境准备失败：{exc}")
        return False
    return True


def main(argv: list[str]) -> int:
    if "--check" in argv:
        need = missing()
        if not opening.installed():
            need.append("刷开局运行环境")
        print("缺：" + "、".join(need) if need else "运行环境已准备。")
        return 1 if need else 0
    return 0 if ensure() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

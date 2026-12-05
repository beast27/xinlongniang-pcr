"""项目路径与运行环境目录。

项目本体放在用户指定的文件夹（路径里有中文）。界面记住的选择、临时文件放在纯英文目录
（Windows 上是 %LOCALAPPDATA%\\xinlongniang-pcr-beast27），和原版分开。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_NAME = "xinlongniang-pcr-beast27"


def runtime_dir() -> Path:
    """纯英文的目录（界面记住的选择、临时文件）。"""
    base = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".cache"
    override = os.environ.get("LNPCR_RUNTIME")
    p = Path(override) if override else base / RUNTIME_NAME
    if p == base / "xinlongniang-pcr":  # 随源码附带的原版启动器会传入旧的默认目录
        p = base / RUNTIME_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def tmp_dir() -> Path:
    p = runtime_dir() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def devmode(root: Path | None = None) -> bool:
    """开发版 = 带着 tools/dev 这个文件夹（正式版不带它）。"""
    return ((root or PROJECT_ROOT) / "tools" / "dev").is_dir()


def logs_dir() -> Path:
    p = PROJECT_ROOT / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def is_ascii(s: object) -> bool:
    try:
        str(s).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False

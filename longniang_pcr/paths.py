"""程序可移动，运行数据都从当前程序目录定位。"""
from __future__ import annotations

import os
from hashlib import sha256
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_NAME = "runtime"


def source_id() -> str:
    """记录当前 Python 源码与页面识别模板的内容指纹，便携版也可计算。"""
    files = [*(PROJECT_ROOT / "longniang_pcr").rglob("*.py"),
             *(PROJECT_ROOT / "tools").glob("*.py"),
             PROJECT_ROOT / "assets" / "pages" / "pages.json",
             PROJECT_ROOT / "assets" / "pages" / "templates.npz"]
    digest = sha256()
    for path in sorted(files):
        digest.update(path.relative_to(PROJECT_ROOT).as_posix().encode("utf-8") + b"\0")
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


def runtime_dir() -> Path:
    """运行环境、依赖、缓存、界面设置和临时文件。"""
    p = (PROJECT_ROOT / RUNTIME_NAME).resolve()
    if p == PROJECT_ROOT or not p.is_relative_to(PROJECT_ROOT):
        raise OSError("runtime 必须位于程序目录内")
    p.mkdir(parents=True, exist_ok=True)
    return p


def tmp_dir() -> Path:
    p = runtime_dir() / "tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def portable_env() -> dict[str, str]:
    root, tmp = runtime_dir(), tmp_dir()
    env = dict(os.environ, TMP=str(tmp), TEMP=str(tmp), TMPDIR=str(tmp),
               XDG_CACHE_HOME=str(root / "cache"), UV_CACHE_DIR=str(root / "cache" / "uv"),
               ANDROID_USER_HOME=str(root / ".android"), ANDROID_SDK_HOME=str(root),
               DOTNET_CLI_HOME=str(root), DOTNET_BUNDLE_EXTRACT_BASE_DIR=str(root / "dotnet"),
               PYTHONNOUSERSITE="1", PYTHONUTF8="1", PIP_CONFIG_FILE=os.devnull)
    for key in ("PYTHONHOME", "PYTHONPATH", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        env.pop(key, None)
    return env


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

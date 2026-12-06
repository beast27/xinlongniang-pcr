"""为选中的 B 服账号定位游戏资料、设置和记录。"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re

from longniang_pcr import paths
from longniang_pcr.maze import opening_account

ENV = "LNPCR_PROFILE"
LEGACY = "legacy"
KEY = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Profile:
    key: str
    root: Path

    @property
    def account(self) -> Path:
        return self.root / "data" / "account.json"

    @property
    def guilds(self) -> Path:
        return self.root / "data" / "learned" / "guilds.json"


def for_key(project: Path, key: str) -> Profile:
    if key == LEGACY:
        return Profile(key, project)
    if not KEY.fullmatch(key):
        raise ValueError("无法识别账号档案。")
    base = project / paths.RUNTIME_NAME / "profiles"
    root = (base / key).resolve()
    if root.parent != base.resolve() or not root.is_relative_to(project.resolve()):
        raise ValueError("账号档案必须位于程序目录内。")
    return Profile(key, root)


def active(project: Path | None = None, status: dict | None = None) -> Profile:
    project = paths.PROJECT_ROOT if project is None else project
    if status is None:
        try:
            status = opening_account.account_status()
        except (OSError, ValueError, ImportError):
            status = {"selected_account": None, "accounts": []}
    selected = status["selected_account"]
    base = project / paths.RUNTIME_NAME / "profiles"
    marker = base / "legacy-owner"
    try:
        owner = marker.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        owner = ""
    if selected is None:
        # 旧档案已关联账号时，删除所有登录信息也不会把它变成通用档案。
        return for_key(project, "0" * 32 if owner else LEGACY)
    key = sha256(selected.encode("utf-8")).hexdigest()[:32]
    if not owner and len(status["accounts"]) == 1:
        base.mkdir(parents=True, exist_ok=True)
        try:
            with marker.open("x", encoding="ascii") as stream:
                stream.write(key)
            owner = key
        except FileExistsError:
            owner = marker.read_text(encoding="ascii").strip()
    return for_key(project, LEGACY if key == owner else key)


def current() -> Profile:
    key = os.environ.get(ENV)
    return for_key(paths.PROJECT_ROOT, key) if key else active()

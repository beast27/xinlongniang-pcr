"""认头像：卡片上的头像 → 角色编号。编号和名字跟判断模块的数据库走，认出谁就能直接拿编号去问。

头像库 data/faces.json 按编号存每个角色的几张指纹：seen 是黎明界里见过并且对上了名字的，icon 是从角色头像原图算出来的。
指纹的算法在 vision/cards.py 的 fingerprint。宁可不认，不要认错：相似度不到 SAME、或者卡片上的职能 / 属性和记的对不上，都当不认识。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import numpy as np

VERSION = 1
SAME = 0.85                  # 相似度到这个数算同一张头像（录制里同一个角色 ≥0.93，不同角色 ≤0.80）
MAX_SEEN = 8                 # 一个角色最多存几张见过的指纹（换过头像的几种样子、大小头像之间的细微差别）
FP_SHAPE = (16, 17, 3)


def encode(fp: np.ndarray) -> str:
    return base64.b64encode(np.clip(np.round(fp * 127 * 8), -127, 127).astype(np.int8).tobytes()).decode("ascii")


def decode(text: str) -> np.ndarray | None:
    try:
        a = np.frombuffer(base64.b64decode(text), dtype=np.int8).astype(np.float32).reshape(FP_SHAPE)
    except ValueError:
        return None
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-3 else None


def similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float((a * b).sum())


class FaceBook:
    def __init__(self, path: Path | None = None, seed: Path | None = None):
        """path：读写的那一份（边打边学的存这里）；它还不在时从 seed（随工具带的那一份）读。"""
        self.path = Path(path) if path else None
        self.faces: dict[int, dict[str, Any]] = {}      # 编号 → {"seen": [指纹], "icon": [指纹], "role": …, "attr": …}
        self.dirty = False
        self._allowed: set[int] | None = None
        self._official = None
        if self.path is not None and self.path.is_file():
            self._load(self.path)
        if seed is not None and Path(seed).is_file():
            shipped = FaceBook()
            shipped._load(Path(seed))
            self._refresh(shipped.faces)

    def _refresh(self, shipped: dict[int, dict[str, Any]]) -> None:
        # shipped icons are authoritative; keep all local observations (distinct seed
        # observations fill only missing entries). Merge in memory each startup.
        for unit, new in shipped.items():
            e = self.faces.setdefault(unit, {"seen": [], "icon": [], "role": None, "attr": None})
            e["seen"] = e["seen"] or list(new["seen"])
            e["icon"] = list(new["icon"]) or e["icon"]
            for k in ("role", "attr"):
                e[k] = new.get(k) or e.get(k)

    def limit(self, units) -> None:
        """Future official icons compete, but cannot be recognized until the CN DB includes them."""
        self._allowed = {int(u) for u in units}

    @property
    def hidden(self) -> set[int]:
        return set() if self._allowed is None else set(self.faces) - self._allowed

    def allowed(self, unit: int) -> bool:
        return self._allowed is None or int(unit) in self._allowed

    def _load(self, path: Path) -> None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return                                       # 文件坏了：当成空的头像库，认不出的卡不上场
        for key, e in (raw.get("faces") or {}).items():
            fps = {k: [fp for fp in (decode(t) for t in e.get(k) or []) if fp is not None] for k in ("seen", "icon")}
            if fps["seen"] or fps["icon"]:
                self.faces[int(key)] = dict(fps, role=e.get("role"), attr=e.get("attr"))

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        out = {str(u): {"seen": [encode(f) for f in e["seen"]], "icon": [encode(f) for f in e["icon"]],
                        "role": e.get("role"), "attr": e.get("attr")} for u, e in sorted(self.faces.items())}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": VERSION, "faces": out}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        self.dirty = False

    def _best(self, fp: np.ndarray | None) -> tuple[int | None, float, float]:
        """最像的是谁：(编号, 相似度, 第二像的另一个角色的相似度)。"""
        top: tuple[int | None, float] = (None, 0.0)
        second = 0.0
        if fp is None:
            return None, 0.0, 0.0
        for unit, e in self.faces.items():
            s = max((similarity(fp, f) for f in e["seen"] + e["icon"]), default=0.0)
            if s > top[1]:
                second, top = top[1], (unit, s)
            elif s > second:
                second = s
        return top[0], top[1], second

    def best(self, fp: np.ndarray | None) -> tuple[int | None, float, float]:
        unit, score, second = self._best(fp)
        if unit is not None and self.conflicts(unit, fp):
            return None, score, second
        return (unit if unit is None or self.allowed(unit) else None), score, second

    def conflicts(self, unit: int, fp: np.ndarray | None) -> bool:
        """A confident incompatible official icon vetoes OCR learning, without deleting learned samples."""
        if fp is None or not self.allowed(unit):
            return not self.allowed(unit)
        if self._official is None:
            pairs = [(u, f.ravel()) for u, e in self.faces.items() for f in e["icon"]]
            self._official = (np.array([u for u, _ in pairs]), np.stack([f for _, f in pairs])) if pairs else (None, None)
        owners, matrix = self._official
        if owners is None:
            return False
        values = np.einsum("ij,j->i", matrix, fp.ravel())
        index = int(values.argmax())
        top, uid = float(values[index]), int(owners[index])
        second = float(np.where(owners != uid, values, -1.0).max())
        return uid != unit and top >= SAME and top - second >= 0.03

    def identify(self, fp: np.ndarray | None, role: str | None = None, attr: str | None = None, *, min_gap: float = 0.0) -> tuple[int | None, float]:
        """这张头像是谁（角色编号）。给了卡片上认出的职能 / 属性时再核对一遍：和记的对不上就当不认识。"""
        unit, score, second = self.best(fp)
        if unit is None or score < SAME or score - second < min_gap:
            return None, score
        e = self.faces[unit]
        if (role and e.get("role") and role != e["role"]) or (attr and e.get("attr") and attr != e["attr"]):
            return None, score
        return unit, score

    def learn(self, unit: int, fp: np.ndarray | None, role: str | None = None, attr: str | None = None) -> None:
        """游戏里见到这张头像、并且对上了名字（比如「角色加入」上读到的）：记下来。已经有很像的就不重复记。"""
        if fp is None or not self.allowed(unit) or self.conflicts(unit, fp):
            return
        e = self.faces.setdefault(int(unit), {"seen": [], "icon": [], "role": None, "attr": None})
        if role and not e.get("role"):
            e["role"], self.dirty = role, True
        if attr and not e.get("attr"):
            e["attr"], self.dirty = attr, True
        if any(similarity(fp, f) >= 0.97 for f in e["seen"]):
            return
        e["seen"].append(fp)
        del e["seen"][:-MAX_SEEN]
        self.dirty = True

    def set_icons(self, unit: int, fps: list[np.ndarray], role: str | None = None, attr: str | None = None) -> None:
        """从头像原图算出来的指纹（整套换掉）。"""
        e = self.faces.setdefault(int(unit), {"seen": [], "icon": [], "role": role, "attr": attr})
        e["icon"] = [f for f in fps if f is not None]
        self._official = None
        e["role"], e["attr"] = e.get("role") or role, e.get("attr") or attr
        self.dirty = True

    def known(self) -> set[int]:
        return set(self.faces) - self.hidden

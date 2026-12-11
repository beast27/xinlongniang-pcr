"""Single-frame recognition of the original closed chest grid."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from longniang_pcr import paths
from longniang_pcr.ops.vision.pages import to_norm

CHEST_GRID = (62, 132, 1228, 588)  # opened and unopened reward cards, normalized
# 已核实的布局是左对齐的 9 + 9 + 6；一旦存在翻开或漏读，不补猜。
INITIAL_LAYOUT = frozenset(range(24))


@lru_cache(maxsize=1)
def _templates() -> dict[str, np.ndarray]:
    try:
        with np.load(Path(paths.PROJECT_ROOT) / "assets" / "pages" / "settlement_loot.npz") as data:
            return {k: data[k] for k in data.files}
    except (OSError, ValueError, KeyError):
        return {}


def _hits(img: np.ndarray, key: str, box, threshold: float, gap: int) -> list[tuple[int, int]]:
    tpl = _templates().get(key)
    if tpl is None:
        return []
    x, y, right, bottom = box
    part = img[y:bottom, x:right]
    if part.shape[0] < tpl.shape[0] or part.shape[1] < tpl.shape[1]:
        return []
    scores = cv2.matchTemplate(part, tpl, cv2.TM_CCOEFF_NORMED)
    found = []
    for _ in range(36):
        _, best, _, (ix, iy) = cv2.minMaxLoc(scores)
        if best < threshold:
            break
        found.append((x+ix, y+iy))
        scores[max(0, iy-gap):iy+gap+1, max(0, ix-gap):ix+gap+1] = -1
    return sorted(found, key=lambda xy: (xy[1], xy[0]))


def chest_evidence(img: np.ndarray) -> tuple[set[int], set[int]]:
    """Read closed gold/silver icons at their grid positions; never read loot."""
    if not isinstance(img, np.ndarray) or img.ndim != 3:
        return set(), set()
    norm = to_norm(img)

    def slots(key: str) -> set[int]:
        out = set()
        for x,y in _hits(norm, key, CHEST_GRID, .88, 30):
            col, row = round((x-68)/131), round((y-153)/132)
            if 0 <= col < 9 and 0 <= row < 4 and abs(x-(68+131*col)) <= 14 and abs(y-(153+132*row)) <= 17:
                out.add(row*9+col)
        return out
    gold, silver = slots("gold"), slots("silver")
    return gold - silver, silver - gold



def initial_gold_count(img: np.ndarray) -> int | None:
    """Count only on a fully closed and known grid, including a proven zero."""
    gold, silver = chest_evidence(img)
    return len(gold) if gold | silver == INITIAL_LAYOUT else None

"""扫描 · 黎明界的「阿尔法强化」：哪些节点解锁了（拼请求的 LabyrinthEnhancedNodeIds）。

那一页是一张横着拖的图：17 列，普通节点每列上中下三个（蓝紫色六边形），第 1、5、9、13、17 列中间是金色的大节点。
读法（2026-12-02 用真机截图量的，1280×720 坐标）：
  - 底下滚动条的滑块在哪，就知道这一屏从图的哪里开始（滑块左沿 = 278 + 0.299 × 往右拖过的距离），所以不用拼图；
  - 每个节点在整张图上的位置按数据库的列、行算（第 1 列中心 x = 91，每列 179.75；三行 y = 176 / 341 / 506）；
  - 每个节点挑一屏它在中间附近的，量六边形里蓝紫色（普通）或金色（大节点）的点占多少。

解锁了的节点在真机上都量过（用户的账号 41 个全解锁）：蓝紫色 0.25～0.70，金色 0.41～0.55，背景是 0。
没解锁的样子（2026-12-06 另一位玩家的截图：开到 30 号，31 号以后没开）：普通节点还是蓝紫色的（以前因此被当成解锁了，
32～40 号「亮着」、31 号却没开，前后接不上，整页没用），但是
  - 左上角挂着一把金色的锁（锁那一块金色占 0.65～0.68；解锁了的普通节点是 0）；
  - 中间的图标是灰的（图标那一块又亮又不带颜色的点：解锁了的 0.27～0.64，没解锁的 0）；
  金色大节点没解锁时是暗金色（金色 0，可以解锁了的 31 号也是），照原来的办法就认得出。
普通节点：挂着锁、或者图标是灰的 = 没解锁；不挂锁、图标是白的、蓝紫色够 = 解锁了；介于中间的算「拿不准」，整页不用（沿用上一份）。
节点的排法和数据库对不上（游戏加了节点）也不读。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

# 节点编号 → (第几列, 第几行 2/5/8, 是不是金色大节点, 前置节点)。国服 2026-11 的 labyrinth_enhance_node
LAYOUT: dict[int, tuple[int, int, bool, tuple[int, ...]]] = {
    1: (1, 5, True, ()), 2: (2, 2, False, (1,)), 3: (2, 5, False, (1,)), 4: (2, 8, False, (1,)), 5: (3, 2, False, (2,)),
    6: (3, 5, False, (3,)), 7: (3, 8, False, (4,)), 8: (4, 2, False, (5,)), 9: (4, 5, False, (6,)), 10: (4, 8, False, (7,)),
    11: (5, 5, True, (8, 9, 10)), 12: (6, 2, False, (11,)), 13: (6, 5, False, (11,)), 14: (6, 8, False, (11,)),
    15: (7, 2, False, (12,)), 16: (7, 5, False, (13,)), 17: (7, 8, False, (14,)), 18: (8, 2, False, (15,)),
    19: (8, 5, False, (16,)), 20: (8, 8, False, (17,)), 21: (9, 5, True, (18, 19, 20)), 22: (10, 2, False, (21,)),
    23: (10, 5, False, (21,)), 24: (10, 8, False, (21,)), 25: (11, 2, False, (22,)), 26: (11, 5, False, (23,)),
    27: (11, 8, False, (24,)), 28: (12, 2, False, (25,)), 29: (12, 5, False, (26,)), 30: (12, 8, False, (27,)),
    31: (13, 5, True, (28, 29, 30)), 32: (14, 2, False, (31,)), 33: (14, 5, False, (31,)), 34: (14, 8, False, (31,)),
    35: (15, 2, False, (32,)), 36: (15, 5, False, (33,)), 37: (15, 8, False, (34,)), 38: (16, 2, False, (35,)),
    39: (16, 5, False, (36,)), 40: (16, 8, False, (37,)), 41: (17, 5, True, (38, 39, 40)),
}
COL_X1, COL_DX = 91.0, 179.75
ROW_Y = {2: 176, 5: 341, 8: 506}
BAR_Y = (586, 590)                       # 滚动条那一条
THUMB_X0, THUMB_K = 278.0, 0.299         # 滑块左沿 = 278 + 0.299 × 拖过的距离
END = 1839.0                             # 拖到最右边时拖过的距离（滑块左沿 828）
VIEW_X = (70, 1180)                      # 一屏里节点中心落在这个范围才拿来量
BOTTOM_MAX_X = 1000                      # 下面一行在这以右会被「批量解锁」「前往可解锁地点」两个圆钮挡住
DISK_R = 30
LIT_BLUE, LIT_GOLD, DARK = 0.15, 0.20, 0.03
LOCK_DX, LOCK_DY, LOCK_R = -43, -40, 14       # 没解锁的节点左上角那把金锁：中心相对节点中心的位置、量多大一块
LOCK_ON = 0.40                                # 锁那一块金色占这么多 = 挂着锁（真机：挂锁的 0.65～0.68，解锁了的普通节点 0）
ICON_R = 25                                   # 节点中间图标那一块（边长 2 × ICON_R）
WHITE_ON, WHITE_OFF = 0.15, 0.05              # 图标那一块又亮又不带颜色的点（白色图标）：解锁了的 0.27～0.64，没解锁的 0


@dataclass
class AlphaRead:
    nodes: list[int] | None              # 解锁了的节点；读不出来 / 拿不准是 None（沿用上一份）
    why: str = ""
    marks: dict[int, str] = field(default_factory=dict)        # 每个节点：lit / dark / unsure / unseen
    offsets: list[float | None] = field(default_factory=list)


def offset(norm: np.ndarray) -> float | None:
    """这一屏从图的哪里开始（往右拖过多远）。滚动条滑块找不到返回 None。"""
    row = norm[BAR_Y[0]:BAR_Y[1]].astype(np.int32).mean(axis=0)
    xs = np.where(row[:, 0] - row[:, 2] > 60)[0]
    if len(xs) < 60:
        return None
    runs, start, prev = [], xs[0], xs[0]
    for x in xs[1:]:
        if x != prev + 1:
            runs.append((start, prev))
            start = x
        prev = x
    runs.append((start, prev))
    long = [r for r in runs if r[1] - r[0] >= 120]
    if len(long) != 1:
        return None
    return max(0.0, (float(long[0][0]) - THUMB_X0) / THUMB_K)


def fractions(norm: np.ndarray, x: float, y: float, r: int = DISK_R) -> tuple[float, float]:
    """以 (x, y) 为中心的圆里：蓝紫色的点、金色的点各占多少。"""
    x0, y0 = int(round(x)) - r, int(round(y)) - r
    patch = norm[max(0, y0):y0 + 2 * r + 1, max(0, x0):x0 + 2 * r + 1]
    if patch.shape[0] < r or patch.shape[1] < r:
        return 0.0, 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).astype(np.int32)
    yy, xx = np.ogrid[:patch.shape[0], :patch.shape[1]]
    cy, cx = int(round(y)) - max(0, y0), int(round(x)) - max(0, x0)
    disk = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
    h, s, v = hsv[..., 0][disk], hsv[..., 1][disk], hsv[..., 2][disk]
    blue = ((h >= 105) & (h <= 150) & (s > 100) & (v > 60)).mean()
    gold = ((h >= 12) & (h <= 35) & (s > 110) & (v > 150)).mean()
    return float(blue), float(gold)


def lock_fraction(norm: np.ndarray, x: float, y: float) -> float:
    """节点左上角挂锁的那一块里，亮金色的点占多少。"""
    lx, ly = int(round(x + LOCK_DX)), int(round(y + LOCK_DY))
    p = norm[max(0, ly - LOCK_R):ly + LOCK_R, max(0, lx - LOCK_R):lx + LOCK_R]
    if p.size == 0:
        return 0.0
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV).astype(np.int32)
    return float(((hsv[..., 0] >= 15) & (hsv[..., 0] <= 35) & (hsv[..., 1] > 120) & (hsv[..., 2] > 170)).mean())


def white_fraction(norm: np.ndarray, x: float, y: float) -> float:
    """节点中间图标那一块里，又亮又不带颜色的点（白色的图标）占多少。"""
    xi, yi = int(round(x)), int(round(y))
    p = norm[max(0, yi - ICON_R):yi + ICON_R, max(0, xi - ICON_R):xi + ICON_R]
    if p.size == 0:
        return 0.0
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV).astype(np.int32)
    return float(((hsv[..., 1] < 60) & (hsv[..., 2] > 200)).mean())


def mark(norm: np.ndarray, x: float, y: float, rare: bool) -> str:
    blue, gold = fractions(norm, x, y)
    if rare:                                    # 金色大节点：解锁了是亮金色，没解锁（挂锁的、能解锁还没解锁的）是暗金色
        if gold >= LIT_GOLD:
            return "lit"
        if blue <= DARK and gold <= DARK:
            return "dark"
        return "unsure"
    if lock_fraction(norm, x, y) >= LOCK_ON:    # 左上角挂着金锁：没解锁
        return "dark"
    white = white_fraction(norm, x, y)
    if blue >= LIT_BLUE and white >= WHITE_ON:
        return "lit"
    if (blue <= DARK and gold <= DARK) or white <= WHITE_OFF:      # 没有颜色、或者图标是灰的：没解锁
        return "dark"
    return "unsure"


def read(frames: list[np.ndarray], known_nodes: tuple[int, ...] | None = None) -> AlphaRead:
    """frames：从最左拖到最右的几屏（1280×720）。"""
    if known_nodes is not None and tuple(sorted(known_nodes)) != tuple(sorted(LAYOUT)):
        return AlphaRead(None, f"游戏资料里的阿尔法强化节点（{len(known_nodes)} 个）和这里认得的排法（{len(LAYOUT)} 个）对不上，这一次不读")
    offs = [offset(f) for f in frames]
    out = AlphaRead(None, offsets=offs)
    if not frames or offs[0] is None or offs[0] > 5:
        out.why = "第一屏不是从最左边开始的（或者滚动条没找到）"
        return out
    if max((o for o in offs if o is not None), default=0) < END - 5:
        out.why = "没有拖到最右边"
        return out
    for nid, (col, row, rare, _pre) in LAYOUT.items():
        gx = COL_X1 + (col - 1) * COL_DX
        best = None
        for k, o in enumerate(offs):
            if o is None:
                continue
            x = gx - o
            if VIEW_X[0] <= x <= (BOTTOM_MAX_X if row == 8 else VIEW_X[1]):
                score = abs(x - 560)
                if best is None or score < best[0]:
                    best = (score, k, x)
        out.marks[nid] = "unseen" if best is None else mark(frames[best[1]], best[2], ROW_Y[row], rare)
    bad = [n for n, m in out.marks.items() if m in ("unsure", "unseen")]
    if bad:
        out.why = f"有 {len(bad)} 个节点看不清（{'、'.join(map(str, bad[:8]))}）"
        return out
    lit = sorted(n for n, m in out.marks.items() if m == "lit")
    odd = [n for n in lit if LAYOUT[n][3] and not any(p in lit for p in LAYOUT[n][3])]
    if odd:
        out.why = f"读出来的解锁情况前后接不上（{'、'.join(map(str, odd[:8]))} 解锁了，前面的却没解锁）"
        return out
    out.nodes = lit
    return out


def summary(r: AlphaRead) -> dict[str, Any]:
    return {"nodes": r.nodes, "why": r.why, "offsets": [None if o is None else round(o) for o in r.offsets],
            "marks": {str(k): v for k, v in r.marks.items() if v != "lit"}}

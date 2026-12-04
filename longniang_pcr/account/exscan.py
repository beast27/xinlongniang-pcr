"""读「道具 → 特别装备」里的 ★5 EX（2026-12-03 用户定：只扫描、只考虑 ★5）。

这里只管「看一眼画面、读出一件」：右边详情面板上的名字、装备属性值（主属性）、副属性值（4 条词条）。
走到这一页、筛 ★5、一格一格点、往下拖，在 scanpages.Pages.ex5 里。只点列表里的格子和筛选，
详情面板上的「分解」「卸下」「强化」「上限解锁」「装备」、右上角的「一键分解」和锁（保护）一概不碰。

坐标都是 1280×720（扫描统一缩放到这个大小）。位置按 2026-12-03 真机截图量的，读字时尽量按读到的字找（「副属性值」「装备属性值」
这两个标题在哪，词条就在它下面），不全靠死坐标。
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

import numpy as np

GRADES = "DCBAS"
# 详情面板、角色详情里属性的叫法 → 游戏里的参数编号（gamedata.EX_PARAMS 的第几个 + 1）
PARAM_NAMES = {"生命值": 1, "物理攻击力": 2, "物理防御力": 3, "魔法攻击力": 4, "魔法防御力": 5, "物理暴击": 6, "魔法暴击": 7,
               "回避": 8, "生命值吸收": 9, "生命值自动回复": 10, "技能值自动回复": 11, "物理防御贯穿": 12, "魔法防御贯穿": 13,
               "技能值上升": 14, "回复量上升": 15, "技能值消耗降低": 16, "命中": 17}
RATE_PARAMS = {1, 2, 3, 4, 5}                     # 词条显示成百分比的（值 ÷ 100 是百分数）

# ---- 位置（1280×720）----
COLS = (127, 272, 415, 560, 703)                  # 列表五列格子的中心 x
ROW0, ROW_PITCH = 213, 140                        # 第一行格子的中心 y、行距
CELL = 112                                        # 格子大小（点中间那一块就行）
LIST = (49, 145, 793, 616)                        # 列表的范围 x0, y0, x1, y1（拖动、比较有没有动都在这里面）
PANEL = (820, 100, 1250, 560)                     # 右边详情面板
NAME_Y = (110, 160)                               # 名字那一行
SUBS_X0 = 1015                                    # 副属性值那一栏的左边
DRAG = ((420, 560), (420, 290))                   # 往上拖大约两行（在格子中间那条缝上拖，不长按）


@dataclass
class ExRead:
    id: int | None                                # 认出来的装备编号（★5 里找的）；None = 没认出
    name: str = ""                                # 读到的名字
    subs: list = field(default_factory=list)      # [[参数编号, 档次字母], …]，没炼成的不写
    main: list = field(default_factory=list)      # [[参数编号, 数值文字], …]（核对用）
    why: str = ""                                 # 没认出、有疑问的原因

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "subs": [list(s) for s in self.subs]}


def star5_names(gd: Any) -> dict[str, int]:
    """★5 EX 的名字 → 编号（名字里的空格去掉；同名的取编号小的）。"""
    out: dict[str, int] = {}
    for x in sorted(gd.ex_items.values(), key=lambda x: x.id):
        if x.rarity == 5:
            out.setdefault(_norm(x.name), x.id)
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text)).replace("Ａ", "A").replace("α", "α")


def match_name(text: str, names: dict[str, int]) -> tuple[int | None, float]:
    """读到的名字 → ★5 编号（读字偶尔错一两个字：挑最像的，像到 0.75 以上才算）。"""
    t = _norm(text)
    if not t:
        return None, 0.0
    if t in names:
        return names[t], 1.0
    best, score = None, 0.0
    for n, i in names.items():
        r = difflib.SequenceMatcher(None, t, n).ratio()
        if r > score:
            best, score = i, r
    return (best, score) if score >= 0.75 else (None, score)


def _param(text: str) -> int | None:
    t = _norm(text)
    if t in PARAM_NAMES:
        return PARAM_NAMES[t]
    # 读字把长名字截了一截、或者多读了一个字：挑最像的（要求很像）
    best, score = None, 0.0
    for n, p in PARAM_NAMES.items():
        r = difflib.SequenceMatcher(None, t, n).ratio()
        if r > score:
            best, score = p, r
    return best if score >= 0.8 else None


VALUE = re.compile(r"(\d+(?:\.\d+)?)\s*(%?)")
GRADE = re.compile(r"(?<![A-Za-z])([SABCD])(?![A-Za-z])")


def grade_of(param: int, letter: str | None, value_text: str, item: Any) -> int | None:
    """一条词条的档次（0～4）：先看字母，字母没读到或者和数值对不上，按数值在这件装备的五档里找。"""
    lv = GRADES.index(letter) if letter and letter in GRADES else None
    vals = None
    for p, v in (item.subs if item is not None else ()):
        if p == param:
            vals = v
    if vals is None:
        return lv
    m = VALUE.search(value_text or "")
    if m:
        num = float(m.group(1))
        raw = num * 100 if (m.group(2) == "%" or param in RATE_PARAMS) else num
        hits = [k for k, x in enumerate(vals) if abs(x - raw) < 0.6]
        if lv is not None and lv in hits:
            return lv
        if len(hits) == 1:
            return hits[0]
    return lv


def rows_of(items: list, x0: float, x1: float, y0: float, y1: float, gap: float = 14) -> list[list]:
    """范围里读到的字按行分组（同一行的 y 中心差不到 gap），每行按 x 排好。"""
    inside = [it for it in items if x0 <= it[1][0] + it[1][2] / 2 <= x1 and y0 <= it[1][1] + it[1][3] / 2 <= y1]
    inside.sort(key=lambda it: it[1][1] + it[1][3] / 2)
    rows: list[list] = []
    for it in inside:
        cy = it[1][1] + it[1][3] / 2
        if rows and abs(cy - (rows[-1][0][1][1] + rows[-1][0][1][3] / 2)) < gap:
            rows[-1].append(it)
        else:
            rows.append([it])
    return [sorted(r, key=lambda it: it[1][0]) for r in rows]


def _header(items: list, text: str) -> Any:
    return next((it for it in items if _norm(it[0]) == text and it[1][0] >= PANEL[0] - 20), None)


def parse_panel(items: list, gd: Any, names: dict[str, int] | None = None) -> ExRead:
    """右边详情面板读到的字 → 一件 EX。items：[(字, (x, y, 宽, 高), 把握)]，1280×720。"""
    names = names if names is not None else star5_names(gd)
    top = [it for it in items if PANEL[0] <= it[1][0] <= PANEL[2] and NAME_Y[0] <= it[1][1] + it[1][3] / 2 <= NAME_Y[1]]
    top.sort(key=lambda it: it[1][0])
    name = "".join(it[0] for it in top if it[1][2] > 40)       # 名字那一行（锁的图标、小字不要）
    iid, score = match_name(name, names)
    if iid is None:
        return ExRead(None, name, why=f"名字「{name}」对不上 ★5 的（最像的只有 {score:.2f}）")
    item = gd.ex_items.get(iid)
    head_main, head_sub = _header(items, "装备属性值"), _header(items, "副属性值")
    y_top = (head_sub or head_main)[1][1] + 20 if (head_sub or head_main) else 395
    sub_x0 = head_sub[1][0] - 25 if head_sub else SUBS_X0
    out = ExRead(iid, name)
    # 主属性：左边那一栏（核对用：属性对不上这件装备的主属性就记一句）
    for row in rows_of(items, PANEL[0], sub_x0 - 5, y_top, PANEL[3]):
        text = "".join(it[0] for it in row)
        p = next((PARAM_NAMES[k] for k in sorted(PARAM_NAMES, key=len, reverse=True) if k in text), None)
        if p is not None:
            out.main.append([p, VALUE.search(text).group(0) if VALUE.search(text) else ""])
    if item is not None and out.main and not {p for p, _v in out.main} <= {p for p, _d, _m in item.main}:
        out.why = f"主属性 {out.main} 和「{item.name}」的对不上"
    # 词条：右边那一栏，最多 4 行
    for row in rows_of(items, sub_x0, PANEL[2], y_top, PANEL[3])[:4]:
        text = " ".join(it[0] for it in row)
        if "尚未" in text or "炼成" in text:
            continue
        label = next((it[0] for it in row if re.search(r"[一-鿿]", it[0])), "")
        p = _param(re.sub(r"[^一-鿿]", "", label))
        if p is None:
            out.why = (out.why + "；" if out.why else "") + f"词条「{text}」认不出是什么属性"
            continue
        rest = text.replace(label, " ", 1)
        g = GRADE.search(rest)
        lv = grade_of(p, g.group(1) if g else None, rest[g.end():] if g else rest, item)
        if lv is None:
            out.why = (out.why + "；" if out.why else "") + f"词条「{text}」档次读不出"
            continue
        out.subs.append([p, GRADES[lv]])
    return out


# ---- 列表 ----
def cells(rows: int = 3) -> list[tuple[float, float, float, float]]:
    """列表里完整露出来的格子（行优先）：(x, y, 宽, 高)，点的时候点中间那一块。"""
    out = []
    for r in range(rows):
        cy = ROW0 + r * ROW_PITCH
        for cx in COLS:
            out.append((cx - CELL / 4, cy - CELL / 4, CELL / 2, CELL / 2))
    return out


def cell_filled(norm: np.ndarray, box: tuple) -> bool:
    """这一格有没有装备（空格是一片浅色底，几乎没有变化）。"""
    x, y, w, h = (int(round(v)) for v in box)
    x0, y0 = max(0, x - int(w / 2)), max(0, y - int(h / 2))
    patch = norm[y0:y0 + 2 * int(h), x0:x0 + 2 * int(w)]
    if patch.size == 0:
        return False
    return float(patch.astype(np.float32).std()) > 18.0


def list_same(a: np.ndarray, b: np.ndarray) -> bool:
    """两张图的列表部分是不是一样（往下拖了没动：到底了）。"""
    x0, y0, x1, y1 = LIST
    pa = a[y0:y1, x0:x1].astype(np.int16)
    pb = b[y0:y1, x0:x1].astype(np.int16)
    if pa.shape != pb.shape or pa.size == 0:
        return False
    return float(np.abs(pa - pb).mean()) < 4.0

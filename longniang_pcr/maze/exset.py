"""开打之前：游戏「设定 → 角色 → 特别装备」里的「特别装备一键装备时的排除设定」要是「关闭」。

2026-12-02 14:19 用户定：勾了「编完队自动装备特别装备」、在界面的弹窗里同意以后，开打前到这里看一眼，开着就改成「关闭」
（这样一键装备也能拿 3 队战斗里其他角色、竞技场防卫角色、支援角色身上的特别装备），改完再读一遍确认。

这一段只点这几样：导航栏的「主菜单」「我的主页」、主菜单里的「设定」、页签「角色」、「特别装备」那一行、
「关闭」那个圆钮、设定框底下的「关闭」；再加往上拖设定列表。每一下都是先读到字、位置也对才点，不按死坐标点。
画面上有密码、验证码、实名、支付、充值、付款就停；点了圆钮以后冒出别的框（没见过）也停。
"""
from __future__ import annotations

from typing import Any, Callable

import numpy as np

from longniang_pcr.ops import ocr, rules
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.vision.pages import to_norm

Item = tuple[str, tuple[int, int, int, int], float]

NAV_Y = 668                       # 1280×720 画面上：这条线以下是导航栏
TITLE = "特别装备一键装备时的排除设定"
DRAG = ((640, 560), (640, 260))   # 设定列表往下翻（真机上一下约 300 点）
MAX_DRAGS = 10
LOOKS = 8                         # 点了以后最多看这么多次，等页面换过来
RADIO_DX = -34                    # 圆钮中心在「开启」「关闭」两个字左边这么远（真机样本量的）
BLUE_ON, BLUE_OFF = 70, 35        # 圆钮里「蓝 - 红」的均值：选中的是实心蓝点，没选的是白灰


class NotHere(Exception):
    """现在的画面底下没有导航栏（比如在一局迷宫的地图里），去不了设定。"""


def _clean(text: str) -> str:
    return str(text).replace(" ", "").replace("別", "别")


def find(items: list[Item], text: str, x0: float = 0, y0: float = 0, x1: float = 1280, y1: float = 720, exact: bool = True) -> Item | None:
    """写着 text（exact=False 时是包含）、中心落在这个范围里的那一条。"""
    for it in items:
        t = _clean(it[0])
        x, y, w, h = it[1]
        cx, cy = x + w / 2, y + h / 2
        if (t == text if exact else text in t) and x0 <= cx <= x1 and y0 <= cy <= y1:
            return it
    return None


def blue(norm: np.ndarray, cx: float, cy: float, r: int = 5) -> float:
    """以 (cx, cy) 为中心一小块的「蓝 - 红」均值（BGR 图）。"""
    x, y = int(round(cx)), int(round(cy))
    patch = norm[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1].astype(np.float32)
    if patch.size == 0:
        return 0.0
    return float(patch[..., 0].mean() - patch[..., 2].mean())


def radios(norm: np.ndarray, items: list[Item]) -> dict[str, Any] | None:
    """读「排除设定」那一项：返回 {"on": 选中的是不是「开启」, "off_box": 「关闭」圆钮的位置, "title_y": ...}。
    标题或者两个圆钮不在画面里（还要往下翻）返回 None；两个都像选中、都不像选中时 raise Halt。"""
    title = find(items, "排除设定", exact=False, y1=600)
    if title is None:
        return None
    ty = title[1][1] + title[1][3] / 2
    lo, hi = ty + 120, ty + 260                       # 两个圆钮在标题下面约 185 点（样本）；底下 600 以下是「关闭」按钮那一条
    on = find(items, "开启", x0=560, y0=lo, x1=840, y1=min(hi, 600))
    off = find(items, "关闭", x0=860, y0=lo, x1=1140, y1=min(hi, 600))
    if on is None or off is None:
        return None
    cy_on, cy_off = on[1][1] + on[1][3] / 2, off[1][1] + off[1][3] / 2
    b_on, b_off = blue(norm, on[1][0] + RADIO_DX, cy_on), blue(norm, off[1][0] + RADIO_DX, cy_off)
    if b_on >= BLUE_ON and b_off <= BLUE_OFF:
        sel = True
    elif b_off >= BLUE_ON and b_on <= BLUE_OFF:
        sel = False
    else:
        raise Halt(f"「{TITLE}」看不出选的是「开启」还是「关闭」（两个圆钮的蓝色 {b_on:.0f} / {b_off:.0f}），停下")
    ox = off[1][0] + RADIO_DX
    return {"on": sel, "off_box": (ox - 12, cy_off - 12, 24, 24), "blue": (round(b_on), round(b_off)), "title_y": ty}


class ExSettings:
    """hands：shot() 截图、tap(box, label) 点一下（1280×720 坐标）、swipe(a, b, label) 拖一下、sleep(秒)、say(字)。"""

    def __init__(self, shot: Callable[[], np.ndarray], tap: Callable[..., None], swipe: Callable[..., None],
                 sleep: Callable[[float], None], say: Callable[[str], None]):
        self.shot, self.tap, self.swipe, self.sleep, self.say = shot, tap, swipe, sleep, say
        self.taps: list[str] = []

    def look(self) -> tuple[np.ndarray, list[Item]]:
        img = self.shot()
        norm = to_norm(img)
        items = [(str(t), tuple(int(v) for v in b), float(s)) for t, b, s in ocr.read_items(norm) if float(s) >= 0.5]
        word = rules.blocked_word("".join(t for t, _b, _s in items))
        if word:
            raise Halt(f"画面上有「{word}」，停下")
        return norm, items

    def _tap_item(self, it: Item, label: str) -> None:
        x, y, w, h = it[1]
        self.tap((x + w * 0.2, y + h * 0.2, max(4.0, w * 0.6), max(4.0, h * 0.6)), label)
        self.taps.append(label)

    def _wait(self, ok: Callable[[list[Item]], Any], what: str) -> tuple[np.ndarray, list[Item], Any]:
        for _ in range(LOOKS):
            self.sleep(0.5)
            norm, items = self.look()
            got = ok(items)
            if got:
                return norm, items, got
        raise Halt(f"去设定的路上没等到「{what}」，停下")

    # ---- 一路点过去 ----
    def run(self) -> str:
        """返回 "off"（本来就是关闭）或 "changed"（改成了关闭）。画面底下没有导航栏 raise NotHere；别的不对 raise Halt。"""
        _norm, items = self.look()
        nav = find(items, "主菜单", y0=NAV_Y)
        if nav is None:
            raise NotHere("画面底下没有导航栏")
        self._tap_item(nav, "导航栏「主菜单」")
        _n, items, btn = self._wait(lambda it: find(it, "设定", x0=100, y0=200, x1=400, y1=330), "主菜单里的「设定」")
        self._tap_item(btn, "主菜单「设定」")
        _n, items, tab = self._wait(lambda it: find(it, "设定", x0=540, y1=90, x1=740) and find(it, "角色", x0=640, x1=900, y1=140),
                                    "设定框的「角色」页签")
        self._tap_item(find(items, "角色", x0=640, x1=900, y1=140), "设定页签「角色」")
        norm, items, _ = self._wait(lambda it: find(it, "角色强化", y1=600) or find(it, "特别装备", exact=False, y1=600), "「角色」页签")
        if find(items, "关闭特别装备选择时", exact=False) is None and find(items, "排除设定", exact=False) is None:
            row = find(items, "特别装备", x0=100, x1=400, y1=600)
            if row is None:
                raise Halt("设定的「角色」页签上没找到「特别装备」那一行，停下")
            self._tap_item(row, "设定「特别装备」那一行（展开）")
            self.sleep(0.8)
        got = None
        for k in range(MAX_DRAGS + 1):
            norm, items = self.look()
            got = radios(norm, items)
            if got is not None:
                break
            if k < MAX_DRAGS:
                self.swipe(*DRAG, "往下翻设定列表")
                self.sleep(0.9)
        if got is None:
            raise Halt(f"设定里翻到底也没找到「{TITLE}」，停下")
        if got["on"]:
            self.say(f"  设定里「{TITLE}」现在是「开启」，按你的同意改成「关闭」。")
            self.tap(got["off_box"], "「关闭」圆钮")
            self.taps.append("「关闭」圆钮")
            self.sleep(0.8)
            norm, items = self.look()
            again = radios(norm, items)
            if again is None:
                raise Halt(f"点了「关闭」以后「{TITLE}」那一项不见了（可能冒出了没见过的框），停下")
            if again["on"]:
                raise Halt(f"点了「关闭」以后「{TITLE}」还是「开启」，停下")
            result = "changed"
            self.say(f"  改好了：「{TITLE}」现在是「关闭」（又读了一遍）。")
        else:
            result = "off"
            self.say(f"  设定里「{TITLE}」已经是「关闭」，不用改。")
        close = find(items, "关闭", x0=540, y0=600, x1=740)
        if close is None:
            raise Halt("设定框底下的「关闭」按钮没找到，停下")
        self._tap_item(close, "设定框「关闭」")
        _n, items, home = self._wait(lambda it: None if find(it, "设定", x0=540, y1=90, x1=740) else find(it, "我的主页", y0=NAV_Y),
                                     "设定框关上")
        self._tap_item(home, "导航栏「我的主页」")
        self.sleep(1.5)
        return result


def checker_for(dev: Any, human: Any, log: Any, stop: Any) -> ExSettings:
    """用真的设备和手拼一个 ExSettings（坐标是 1280×720 的，这里换成设备的）。"""
    from longniang_pcr.ops.vision.pages import NORM_H, NORM_W

    def scale() -> tuple[float, float]:
        w, h = dev.size
        return w / NORM_W, h / NORM_H

    def shot() -> np.ndarray:
        stop.check()
        img = dev.screenshot()
        log.keep(img)
        return img

    def tap(box: tuple[float, float, float, float], label: str) -> None:
        sx, sy = scale()
        human.wait(human.react_delay())
        human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label)
        log.event("tap", label=label, box=[round(v) for v in box])

    def swipe(a: tuple[float, float], b: tuple[float, float], label: str) -> None:
        sx, sy = scale()
        human.wait(human.react_delay())
        human.swipe((a[0] * sx, a[1] * sy), (b[0] * sx, b[1] * sy), duration=0.5, hold_end=0.3)
        log.event("swipe", label=label, start=list(a), end=list(b))

    return ExSettings(shot, tap, swipe, stop.sleep, log.say)


# ---------------------------------------------------------------- 「自动特别装备设定」
# 2026-12-06 用户：这个框照玩家自己选的来（四个优先属性值选什么、勾不勾「选择其他角色装备中的特别装备」都跟着玩家），工具只点「确认」。
# 以前要求四个都是「稀有度」、勾着那个勾，不是就停下——玩家选了别的排序就卡在这里。现在只读出来写进记录，不拦。
AUTO_ROWS = ("全部", "武器", "防具", "饰品")
AUTO_OTHER = "选择其他角色装备中的特别装备"
CHECK_DX = -51                     # 勾选框中心在那行字左边这么远（真机截图量的）
CHECK_ON, CHECK_OFF = 0.15, 0.05   # 框里「很蓝」的点占多少：打了勾的约 0.5，没打勾的是白框（约 0）


def tick(norm: np.ndarray, cx: float, cy: float, half: int = 18) -> float:
    """勾选框里面「很蓝」（蓝 - 红 > 60）的点占多少。"""
    x, y = int(round(cx)), int(round(cy))
    p = norm[max(0, y - half):y + half + 1, max(0, x - half):x + half + 1].astype(np.int32)
    if p.size == 0:
        return 0.0
    return float(((p[..., 0] - p[..., 2]) > 60).mean())


def autoequip_settings(norm: np.ndarray, items: list[Item]) -> dict[str, Any]:
    """读「自动特别装备设定」框里玩家选了什么（只读，不改）：{"rows": {"全部": "稀有度", "武器": "攻击力", …}（读不出来的是 None），
    "other": 勾没勾「选择其他角色装备中的特别装备」（True / False，看不出来 None）}。"""
    rows: dict[str, str | None] = {}
    for row in AUTO_ROWS:
        lab = find(items, row, x0=330, y0=200, x1=600, y1=480)
        if lab is None:
            rows[row] = None
            continue
        cy = lab[1][1] + lab[1][3] / 2
        val = [it for it in items if 600 <= it[1][0] + it[1][2] / 2 <= 960 and abs(it[1][1] + it[1][3] / 2 - cy) <= 22]
        rows[row] = "、".join(_clean(it[0]) for it in val) or None
    other: bool | None = None
    lab = find(items, AUTO_OTHER, exact=False, x0=420, y0=470, x1=900, y1=600)
    if lab is not None:
        f = tick(norm, lab[1][0] + CHECK_DX, lab[1][1] + lab[1][3] / 2)
        other = True if f >= CHECK_ON else False if f <= CHECK_OFF else None
    return {"rows": rows, "other": other}


def describe_autoequip(got: dict[str, Any]) -> str:
    """「全部：稀有度，武器：攻击力，……；勾着「选择其他角色装备中的特别装备」」——写进记录用。"""
    rows = "，".join(f"{k}：{v or '没读出来'}" for k, v in got.get("rows", {}).items())
    other = got.get("other")
    tail = {True: f"勾着「{AUTO_OTHER}」", False: f"没勾「{AUTO_OTHER}」", None: f"「{AUTO_OTHER}」看不出勾没勾"}[other]
    return f"{rows}；{tail}"

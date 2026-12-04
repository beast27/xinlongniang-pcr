"""读名字：画面上读到的字 → 角色编号。名单（编号和名字）跟判断模块的数据库走。

只认名单里有的名字：读字会把个别字读错，而且几种读法会错得一模一样，分不出是新角色还是读错了，所以名单里没有的不算读出来。
"""
from __future__ import annotations

import difflib
import re
from typing import Any

import numpy as np

from longniang_pcr.ops import ocr

_CH = r"一-鿿A-Za-z0-9·・＆＝"
_NAME_OK = re.compile(rf"^[{_CH}]{{1,14}}(（[{_CH}]{{1,8}}）)?$")
_NAME_IN = re.compile(rf"[{_CH}]{{1,14}}(（[{_CH}]{{1,8}}）?)?")
_NOT_NAMES = ("以下角色", "角色加入", "关闭", "选择", "邀请", "伙伴", "奖励", "等级", "还剩")
_TAILS = re.compile(r"(成为了同伴|已加入到伙伴中|加入了).*$")


def norm_text(text: str) -> str:
    """去空格，括号、& 和 = 统一成全角。"""
    t = re.sub(r"\s+", "", text or "")
    for a, b in (("(", "（"), (")", "）"), ("〔", "（"), ("〕", "）"), ("［", "（"), ("］", "）"), ("&", "＆"), ("=", "＝")):
        t = t.replace(a, b)
    return t


def clean_name(text: str) -> str:
    """读到的字 → 规整的角色名：去掉「成为了同伴。」这类尾巴、补上没读出来的右括号。读得不像名字就返回空串。"""
    t = _TAILS.sub("", norm_text(text)).strip("。.,，:：!！、|")
    if t.count("（") == 1 and "）" not in t:
        t += "）"
    if not _NAME_OK.match(t) or not re.search(r"[一-鿿]", t) or any(w in t for w in _NOT_NAMES):
        return ""
    return t


def find_name(text: str) -> str:
    """比 clean_name 宽松：前后带了别的东西（边框、花纹被当成字）时，把里面最像名字的那一段找出来。"""
    whole = clean_name(text)
    if whole:
        return whole
    best = ""
    for m in _NAME_IN.finditer(norm_text(text)):
        cand = clean_name(m.group(0))
        if len(re.findall(r"[一-鿿]", cand)) > len(re.findall(r"[一-鿿]", best)):
            best = cand
    return best


class NameBook:
    def __init__(self, units: dict[int, str]):
        """units：角色编号 → 名字（判断模块给的名单）。"""
        self.units = dict(units)
        self.ids = {norm_text(n): u for u, n in units.items()}

    def name(self, unit: int | None) -> str:
        return self.units.get(unit, "？" if unit is None else str(unit))

    def _canon(self, name: str) -> str:
        """读错一个字时：名单里正好有一个只差一个字的，就按那个算；没有、或者不止一个，原样返回。"""
        pool = self.ids
        if not name or name in pool:
            return name
        near = [n for n in pool if len(n) == len(name) >= 3 and sum(a != b for a, b in zip(n, name)) == 1]
        if len(near) == 1:
            return near[0]
        if len(name) < 4:
            return name
        close = difflib.get_close_matches(name, sorted(pool), n=2, cutoff=0.84)
        return close[0] if len(close) == 1 else name

    def match(self, text: str) -> int | None:
        """读到的一串字 → 角色编号（名单里有才算）。「凯露（夏日）」里包着「凯露」不算凯露。"""
        name = self._canon(find_name(text))
        if name in self.ids:
            return self.ids[name]
        t = norm_text(text)
        inside = [n for n in self.ids if len(n) >= 2 and n in t and not re.search(rf"[{_CH}（）]", t.replace(n, "", 1))]
        return self.ids[max(inside, key=len)] if inside else None

    def read(self, img: np.ndarray, box: tuple[int, int, int, int], ink: str | None = "dark", lines: int = 1) -> dict[str, Any]:
        """读画面上某一块里的角色名。几种读法轮着试，读到名单里有的名字就停。
        返回 {"unit": 编号或 None, "raw": [读法:读到的字…], "guess": 名单里没有、但看着像名字的字}。"""
        out: dict[str, Any] = {"unit": None, "raw": [], "guess": ""}
        for how, text in ocr.label_reads(img, box, ink=ink, lines=lines):
            out["raw"].append(f"{how}:{text}")
            unit = self.match(text)
            if unit is not None:
                out["unit"] = unit
                return out
            out["guess"] = out["guess"] or clean_name(text)
        return out

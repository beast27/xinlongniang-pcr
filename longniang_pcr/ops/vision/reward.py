"""三选一页面的内容证据。只读画面，不 OCR、不学习头像、不写盘。

同类别页面并不代表同一道题。实战 20261225-162721 的 0369/0370 中，
标题下红牌由「还剩2次」变为「还剩1次」。白字掩码只含 UI 字形（1280×720），
在其余 15 张招募原图中 1/2 分类差距明显。其它数字未校准，不猜。
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import cv2

from longniang_pcr.ops.vision.pages import PageBook, to_norm
from longniang_pcr.ops.vision import cards as CD

_MASKS = {
    1: "000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000010000038000000e00f001fe0e00000e00000038fff87fe138182038000000601c001c06e0e0e1ffe00000c07000701b8f81c7ffc0000003801ffe6e3e0718060000000e000701b0380c60180000007c004c06c0e00318c0000781f803361b038008630000070f981cde6c0e00018000001c76301361303800060000007118e04d86c0e01018000001c86187769b038040e0000007018207c86c0e0203c000001c06000f013018180f8000007018003f04c0e06063000001c06001f3030183818c00000780800cc60c061c0c18000033000063183018606038000187fff00c00c0000200700006000000300e000010008000000000000000000000000000000000000000000000000000000000000000000000000",
    2: "00000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000008000000e00000703f401ff060080003800001c7ffe3ff09c1fc080e00000380e000e0370e78387ff8000603800380dc707071fff000001e01fff26181c1c6018000007000380d8603031806000003e0026036101c00c618003c0fc019b0d800700218c000387cc0e6e260018000600000e3b1809b09801e000180000188c7066c2600f00406000006430c39b698070010380000380c103e6260700080f00000e03000780983800603e0000180c001f8261c001818c0000e03000f98186000c06300003c0400667061c00703060001980003180187fe1c180e000c1fff806006000000801c00300000018078000004002000000000000000000000000000000000000000000000000000000000000000000000000",
}
_REFS = {n: np.unpackbits(np.frombuffer(bytes.fromhex(raw), np.uint8))[:28*94].reshape(28, 94).astype(bool)
         for n, raw in _MASKS.items()}
# 只许很小的字形平移，不把动画中的模糊字当作递减。
COUNT_MATCH, COUNT_MARGIN = .86, .18
FRAME_MATCH, ICON_CONFIDENCE = .89, .78


def _dice(a, b):
    return 2.0 * np.count_nonzero(a & b) / max(1, np.count_nonzero(a) + np.count_nonzero(b))


def remaining(img: np.ndarray) -> int | None:
    norm = to_norm(img)
    badge = norm[146:180, 570:710].astype(np.int16)
    if badge.shape != (34, 140, 3):
        return None
    b, g, r = badge.transpose(2, 0, 1)
    red = ((r - g > 60) & (r - b > 25) & (r > 140)).mean()
    if red < .65:
        return None
    mask = norm[149:177, 593:687].min(axis=2) >= 195
    if not 300 <= np.count_nonzero(mask) <= 750:
        return None
    scores = {}
    for n, ref in _REFS.items():
        # 常态固定坐标先算；在移位时再尝试小范围。两组比较仍需有明确差距。
        def score(dx, dy):
            aligned = np.roll(np.roll(mask, -dx, axis=1), -dy, axis=0) if dx or dy else mask
            whole = _dice(aligned, ref)
            # 数字本身还必须吻合，不让两个相同的汉字掩盖未校准的其它数字。
            digit = _dice(aligned[:, 52:67], ref[:, 52:67])
            return whole, digit

        best, digit = score(0, 0)
        if best < .96 or digit < .86:
            best, digit = max(score(dx, dy) for dx in range(-2, 3) for dy in range(-2, 3))
        scores[n] = best if digit >= .86 else 0.0
    best, other = sorted(scores, key=scores.get, reverse=True)
    return best if scores[best] >= COUNT_MATCH and scores[best] - scores[other] >= COUNT_MARGIN else None


@dataclass(frozen=True)
class RewardView:
    page: str
    left: int | None
    kind: str
    labels: tuple
    art: tuple
    buttons: tuple


def view(book: PageBook, img: np.ndarray, page: str, *, count: int | None = None) -> RewardView | None:
    """三张卡片的属性/职能或系列与星数、各自头像/图案指纹、三按钮位置均就位才返回。"""
    if page not in ("recruit_pick", "relic_pick"):
        return None
    norm = to_norm(img)
    if count is None:
        count = remaining(norm)
    found = sorted(book.find_all(norm, "btn_choose"), key=lambda item: item[1][0])
    if len(found) != 3 or any(s < .88 for s, _ in found):
        return None
    centers = tuple((x + w / 2, y + h / 2) for _, (x, y, w, h) in found)
    if (max(y for _, y in centers) - min(y for _, y in centers) > 3
            or any(abs(x - (271 + 370*i)) > 8 or not 575 <= y <= 635 for i, (x, y) in enumerate(centers))):
        return None
    if page == "recruit_pick":
        cards = CD.recruit_cards(book, norm)
        if len(cards) != 3 or any(not c.role or not c.attr or c.fp is None
                                 or min(c.role_s, c.attr_s) < ICON_CONFIDENCE for c in cards):
            return None
        kind, labels, art = "recruit", tuple((c.role,c.attr) for c in cards), tuple(c.fp for c in cards)
    else:
        attrs = CD.mark_attrs(book, norm)
        if len(attrs) == 3 and all(attrs):
            kind, labels = "mark", tuple(attrs)
            art = tuple(CD.fingerprint(norm, 271+370*i, 322, 1.26) for i in range(3))
        else:
            cards = CD.relic_cards(book, norm)
            if len(cards) != 3 or any(not series or stars <= 0 for series, stars, _ in cards):
                return None
            kind, labels = "relic", tuple((series,stars) for series,stars,_ in cards)
            art = tuple(CD.fingerprint(norm, 271+370*i, 299+dy, 1.26) for i, (_,_,dy) in enumerate(cards))
        if any(fp is None for fp in art):
            return None
    return RewardView(page, count, kind, labels, art, centers)


def same_view(a: RewardView | None, b: RewardView | None) -> bool:
    """证据不足时宁可说不同；不靠名字 OCR 变化判断是否进了下一题。"""
    return (a is not None and b is not None and a.page == b.page and a.left == b.left
            and a.kind == b.kind and a.labels == b.labels and len(a.art) == len(b.art) == 3
            and all(abs(x-x2) <= 3 and abs(y-y2) <= 3 for (x,y),(x2,y2) in zip(a.buttons,b.buttons))
            and all(CD.same_card(x,y) >= FRAME_MATCH for x,y in zip(a.art,b.art)))


def slots(buttons):
    """选择按钮按游戏固定的左/中/右位置编号；缺失不压紧，重叠歧义无效。"""
    out = [None, None, None]
    duplicate = set()
    for box in buttons:
        x, y, w, h = box
        cx, cy = x + w/2, y + h/2
        i = min(range(3), key=lambda n: abs(cx-(271+370*n)))
        if abs(cx-(271+370*i)) > 45 or not 575 <= cy <= 650:
            continue
        if out[i] is not None:
            duplicate.add(i)
        out[i] = tuple(box)
    for i in duplicate:
        out[i] = None
    return out


def visual_group(img):
    """只供点击前同题复核的原始图案证据。名字/职能没认出不代表画面不可比。

    对三槽分别保留头像与名字区的低分辨率颜色；空白槽/动画不猜。
    该证据不能单独用于确认已领取或确认次数递减。
    """
    if not isinstance(img, np.ndarray):
        return None
    norm = to_norm(img)
    if norm.shape[:2] != (720, 1280):
        return None
    patches = []
    for i in range(3):
        # 各张卡的图像和说明分别比较，不会被公共背景或另两张图像淹没。
        for y0, y1, x0, x1 in ((254, 365, 205, 337), (443, 512, 124, 418)):
            x = i*370
            patch = norm[y0:y1, x0+x:x1+x]
            p = cv2.resize(patch, (48, 24), interpolation=cv2.INTER_AREA)
            if p.std(axis=(0,1)).max() < 6:
                return None
            patches.append(p)
    return tuple(patches)


def same_visual(a, b):
    if a is None or b is None or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        delta = np.abs(x.astype(np.int16)-y.astype(np.int16))
        if delta.mean() > 6 or (delta.max(axis=2)>25).mean() > .10:
            return False
    return True

"""极难多敌：只认确有区分度的角色，不把装置图案冒充人物。"""
from __future__ import annotations

import re
import unicodedata
import cv2
import numpy as np
from longniang_pcr.ops import ocr
from longniang_pcr.ops.vision.enemy import MON_ROI
from longniang_pcr.ops.vision.pages import to_norm

SPECIAL = {313709: "美空", 322702: "黄蜂女王"}
SHADOW = {612301: "栞（魔法少女）的暗影", 618001: "克蕾琪塔的暗影",
          612001: "凯露（新年）的暗影", 602901: "望的暗影",
          606301: "亚里莎的暗影", 602101: "胡桃的暗影"}
NAMES = {**SPECIAL, **SHADOW}
# 仅含能从实机准备画面核验到具体人物的裁片。其余用完整详情名称，不把别的暗影代替它。
MARKS = {313709: "lineup_misora", 322702: "lineup_queen", 612301: "ex_char_612301",
         612001: "ex_char_612001", 602901: "ex_char_602901", 606301: "ex_char_606301"}


def inspect_scene(book, img):
    norm = to_norm(img)
    boxes = [box for _, box in book.find_all(norm, "ex_info")] if "ex_info" in book.marks else []
    # 敌方一人一个 ⓘ，须在同一排。缺了一个图标也不随意凑成一个新的阵型。
    xs = [b[0] for b in boxes]
    gaps = [x - prev for prev, x in zip(xs, xs[1:])]
    aligned = bool(boxes) and max(b[1] for b in boxes)-min(b[1] for b in boxes) <= 5
    if not aligned or (len(gaps)>1 and max(gaps)-min(gaps)>12):
        boxes = []
    matches = {}
    for unit, key in MARKS.items():
        if key in book.marks:
            score, _ = book.find_mark(norm, key)
            matches[unit] = round(score, 4)
    return boxes, matches


def scene_stamp(img, boxes):
    """只截每个敌人身体内部，避开漂浮光点、背景字幕及按钮。供查详情返回后复核。"""
    norm = to_norm(img)
    return [cv2.resize(norm[y-135:y-26, x-86:x-20], (7, 10), interpolation=cv2.INTER_AREA)
            for x,y,_,_ in boxes]


def same_scene(a, b):
    return len(a) == len(b) and all(np.abs(x.astype(float) - y).mean() <= 24 for x,y in zip(a,b))


def identify_art(scores):
    # 绝对阈值 + 次高分差；新角色和已有角色同时强命中时不能抢先选一个。
    ordered = sorted(scores.items(), key=lambda p: -p[1])
    if not ordered or ordered[0][1] < .855:
        return None, "无可靠角色图像"
    if len(ordered)>1 and (ordered[1][1] >= .855 or ordered[0][1] - ordered[1][1] < .10):
        return None, "角色图像冲突"
    return ordered[0][0], "角色图像"


def clean_name(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"^(?:[★☆]+\d*|\d+[★☆]+)", "", re.sub(r"\s+", "", text))


def read_detail(img):
    """仅完整显示名精确一致才认，不模糊匹配普通名、前缀或装置；两种读法交叉确认。"""
    expected = {clean_name(name): uid for uid, name in NAMES.items()}
    reads, hits = [], []
    for method, text in ocr.label_reads(img, MON_ROI, ink="dark"):
        unit = expected.get(clean_name(text))
        reads.append((method, text))
        if unit is not None:
            hits.append(unit)
        if len(hits) >= 2:
            break
    return (hits[0] if len(hits) >= 2 and len(set(hits)) == 1 else None), reads

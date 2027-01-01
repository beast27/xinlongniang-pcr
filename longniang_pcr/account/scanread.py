"""扫描角色和练度 · 怎么读画面（纯计算，不点、不截图）。

每一页都是「整屏读字」的结果（[(字, (x, y, 宽, 高), 把握)]，坐标是 1280×720）再按位置和关键字挑出要的数；
只有装备的强化星数、才能开花的星星是数颜色。位置都是 2026-12-02 在真机截图上量的（tests/data/scan 里留着那几页读到的字）。
读不出来的一律返回 None：调用的人沿用上一份 Box 里的，不猜。
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np

Item = tuple[str, tuple[int, int, int, int], float]

MIN_SCORE = 0.5
TABS = {"equip": "装备", "level": "等级强化", "skill": "技能强化", "star": "才能开花", "ue": "专用装备", "ex": "特别装备"}
TAB_BOX = {"equip": (645, 86, 60, 30), "level": (733, 86, 85, 30), "skill": (836, 86, 86, 30), "star": (942, 86, 86, 30),
           "ue": (1047, 86, 86, 30), "ex": (1152, 86, 86, 30)}       # 右边那一排页签（点中间）
PANEL_X = 620                                    # 右边面板从这里开始
EQUIP_SLOTS = ((175, 185), (487, 185), (127, 305), (535, 305), (175, 420), (487, 420))     # 六个装备格的中心：左上、右上、左中、右中、左下、右下（Box 里 1–6 号位）
EQUIP_STAR_LEFT, EQUIP_STAR_STEP = -43, 12.2     # 强化星星那一排：最左边那颗的左沿（相对格子中心）、一颗多宽
UE2_SLOT = (432, 151)                            # 专用装备页：有两把专武时，专武 2 的图标中心
UE_TWO_LABEL_X = 260                             # 专武 1 图标下面的「等级370」：两把专武时在 x≈200，只有一把时在正中间（x≈300）
EQUIP_GREY = 40                                  # 格子中间的平均饱和度低于这个 = 没有装备（「？」未开放 / 没穿）
STAR_ROW = (170, 428, 310, 40)                   # 才能开花页：人物脚下那一排大星星（x、y、宽、高；六星角色那种排法从 180 开始）
PINK_STAR = 250                                  # 第六星的格子里粉红的像素到这个数算亮着（真机截图上 497；旁边的地面是 0）
STAR_STEP = 49.5                                 # 一颗大星星占多宽（真机截图上 5 颗一共 247 像素）
KNIGHT_ELEMENTS = ("火", "水", "风", "光", "暗")
DETAIL_LABELS = ("HP", "物理攻击力", "物理防御力", "魔法攻击力", "魔法防御力", "物理暴击", "魔法暴击", "技能值上升", "物理暴击伤害", "魔法暴击伤害")


def clean(items: list[Any]) -> list[Item]:
    """读字的结果 / 样本文件里存的 → 统一成 [(字, (x, y, 宽, 高), 把握)]，把握太低的不要。"""
    out: list[Item] = []
    for it in items or []:
        if isinstance(it, dict):
            text, box, score = it.get("text", ""), it.get("box") or (0, 0, 0, 0), float(it.get("score", 1.0))
        else:
            text, box, score = it[0], it[1], float(it[2]) if len(it) > 2 else 1.0
        text = str(text).strip()
        if text and score >= MIN_SCORE:
            out.append((text, tuple(int(v) for v in box), score))
    return out


def _int(text: str) -> int | None:
    digits = re.sub(r"[,，\s]", "", text)
    return int(digits) if digits.isdigit() else None


def _same_row(a: Item, b: Item, tol: int = 14) -> bool:
    return abs((a[1][1] + a[1][3] / 2) - (b[1][1] + b[1][3] / 2)) <= tol


def number_after(items: list[Item], label: str, x0: int, x1: int, y0: int = 0, y1: int = 720) -> int | None:
    """「label」那一行上、x0–x1 之间的那个整数。label 要一字不差；有好几个时取第一个找得到数的。"""
    for lab in items:
        if lab[0] != label or not (y0 <= lab[1][1] <= y1):
            continue
        for it in items:
            if it is not lab and x0 <= it[1][0] <= x1 and _same_row(lab, it):
                v = _int(it[0])
                if v is not None:
                    return v
    return None


# ---------------------------------------------------------------- 角色强化页：哪个页签都有的那几样
def header(items: list[Item]) -> dict[str, Any]:
    """左下角那一栏的好感度、品级、等级、战力，和名字横条上的本名。"""
    base = next((t for t, (x, y, _w, _h), _s in items if 200 <= x <= 480 and 88 <= y <= 110 and not t.startswith("品级")), "")
    return {"base": base,
            "love": number_after(items, "好感度", 300, 420, 480, 560),
            "rank": number_after(items, "品级", 520, 600, 480, 560),
            "level": number_after(items, "等级", 300, 420, 530, 600),
            "power": number_after(items, "战力", 270, 420, 560, 640)}


def which_tab(items: list[Item]) -> str | None:
    """现在右边面板开的是哪个页签（看面板里特有的字）。认不出返回 None。"""
    text = " ".join(t for t, (x, y, _w, _h), _s in items if x >= PANEL_X - 30 and 130 <= y <= 640)
    left = " ".join(t for t, (x, _y, _w, _h), _s in items if x < PANEL_X - 30)
    if "记忆碎片" in text:
        return "star"
    if "强化Lv上限" in text.replace(" ", "") or "专用装备" in text:
        return "ue"
    if "消耗玛那" in text:
        return "skill"
    if "未装备特别装备" in text or ("通常" in text and "团队战" in text):
        return "ex"
    if "一键装备" in left:
        return "equip"
    return None


# ---------------------------------------------------------------- 才能开花
def star_tab(items: list[Item]) -> dict[str, Any]:
    """{"name": 全名（带版本，读不到是空串）, "max": 是不是写着已经开花到最高星}。"""
    name = ""
    for t, (x, y, _w, _h), _s in items:
        m = re.match(r"(.+?)的(?:纯净)?记忆碎片$", t)       # 能开六星的角色这一页写的是「××的纯净记忆碎片」
        if m and x >= PANEL_X and y <= 220:
            name = m.group(1)
            break
    text = "".join(t for t, (x, _y, _w, _h), _s in items if x >= PANEL_X)
    return {"name": name, "max": "最高" in text and "级" in text and "才能开花至" in text}


def count_big_stars(norm: np.ndarray) -> int:
    """才能开花页人物脚下那一排亮着的大星星有几颗。黄的按从最左到最右盖了多宽来数；
    能开到六星的角色是另一种排法：五颗黄的后面跟一颗粉红的（第六星），粉红的那颗亮着就再加一。"""
    x, y, w, h = STAR_ROW
    p = norm[y:y + h, x:x + w].astype(np.int16)
    yellow = (p[..., 2] > 200) & (p[..., 1] > 150) & (p[..., 0] < 130) & (p[..., 2] - p[..., 0] > 90)
    xs = np.where(yellow.sum(axis=0) >= 6)[0]
    if not len(xs):
        return 0
    n = int(round(float(xs.max() - xs.min() + 1) / STAR_STEP))
    x6 = x + int(xs.max()) + 3
    q = norm[y:y + h, x6:x6 + 50].astype(np.int16)
    pink = (q[..., 2] > 235) & (q[..., 1] > 120) & (q[..., 1] < 190) & (q[..., 0] > 195) & (q[..., 2] - q[..., 1] > 60)
    return n + (1 if int(pink.sum()) >= PINK_STAR else 0)


# ---------------------------------------------------------------- 专用装备
# 专用装备页上写着这些字 = 这个角色现在没有专武（国服还没出 / 还没做出来 / 没装上）→ 等级记 0。
# 「此专用装备1预定今后登场。」是真机上见到的（2026-12-02，国服还没有专武的角色）；其余几个是照游戏里的说法预备的。
UE_NONE_WORDS = ("今后登场", "未装备", "未解放", "没有专用装备", "未持有", "尚未")


def ue_tab(items: list[Item]) -> dict[str, Any]:
    """{"name": 专武名, "level": 等级（没读到 None）, "cap": 强化上限, "none": 这一页写着没有 / 没装}。"""
    panel = [it for it in items if it[1][0] >= PANEL_X and 130 <= it[1][1] <= 640]
    out: dict[str, Any] = {"name": "", "level": None, "cap": None, "none": False}
    for t, (x, y, _w, _h), _s in panel:
        flat = t.replace(" ", "")
        m = re.match(r"强化Lv上限(\d+)$", flat)
        if m:
            out["cap"] = int(m.group(1))
            continue
        m = re.match(r"等级(\d+)$", flat)
        if m and y <= 330 and out["level"] is None:
            out["level"] = int(m.group(1))
            continue
        if y <= 180 and x <= 1000 and not out["name"] and not flat.startswith("强化"):
            out["name"] = t
    text = "".join(t for t, _b, _s in panel)
    out["none"] = out["level"] is None and any(k in text for k in UE_NONE_WORDS)
    return out


# ---------------------------------------------------------------- 技能强化
def skill_tab(items: list[Item]) -> dict[str, int]:
    """这一屏上看得见的技能等级：{"UB" / "技能1" / "技能2" / "EX": 等级}。
    每个技能一块：右上角写着是哪一种（连结爆发 / 技能 / 固有技能），下面一行「等级  371」。「技能」第几个按从上到下数；
    名单往下拖过以后第一块可能是技能 2——所以只有这一屏上同时看得见「连结爆发」那一块时，「技能」才编号。"""
    panel = [it for it in items if it[1][0] >= PANEL_X and 130 <= it[1][1] <= 640]
    blocks: list[tuple[int, str, int]] = []
    for lab in panel:
        if lab[0] != "等级" or not (740 <= lab[1][0] <= 810):
            continue
        val = next((_int(it[0]) for it in panel if 950 <= it[1][0] <= 1070 and _same_row(lab, it, 10) and _int(it[0]) is not None), None)
        kind = next((it[0] for it in sorted(panel, key=lambda i: -i[1][1])
                     if it[1][0] >= 1060 and 18 <= lab[1][1] - it[1][1] <= 60 and it[0] in ("连结爆发", "技能", "固有技能")), None)
        if val is not None and kind:
            blocks.append((lab[1][1], kind, val))
    blocks.sort()
    out: dict[str, int] = {}
    has_ub = any(k == "连结爆发" for _y, k, _v in blocks)
    n = 0
    for _y, kind, val in blocks:
        if kind == "连结爆发":
            out.setdefault("UB", val)
        elif kind == "固有技能":
            out.setdefault("EX", val)
        elif has_ub:
            n += 1
            if n <= 2:
                out[f"技能{n}"] = val
    return out


# ---------------------------------------------------------------- 装备
def _slot_stars(norm: np.ndarray, cx: int, cy: int) -> int | None:
    """一个图标格子底下那排小星星亮了几颗（0–5）；格子中间几乎没有颜色（「？」未开放 / 没穿 / 没有）返回 None。
    星星从图标左下角排起、一颗挨一颗：从最左边那颗往右数连着的黄色有多宽（图标右下角有的还带个黄色的小花，不能算进去）。"""
    import cv2

    core = cv2.cvtColor(np.ascontiguousarray(norm[cy - 30:cy + 20, cx - 30:cx + 30]), cv2.COLOR_BGR2HSV)
    if float(core[..., 1].mean()) < EQUIP_GREY:
        return None
    band = norm[cy + 28:cy + 48, cx - 48:cx + 48].astype(np.int16)
    yellow = (band[..., 2] > 190) & (band[..., 1] > 140) & (band[..., 0] < 140) & (band[..., 2] - band[..., 0] > 80)
    cols = yellow.sum(axis=0) >= 3
    start = 48 + EQUIP_STAR_LEFT
    if not cols[start - 3:start + 8].any():
        return 0
    end, gap = start, 0
    for x in range(start, len(cols)):
        if cols[x]:
            end, gap = x, 0
        else:
            gap += 1
            if gap > 4:
                break
    return max(0, min(5, int(round((end - start + 1) / EQUIP_STAR_STEP))))


def equip_slots(norm: np.ndarray) -> list[int | None]:
    """装备页六个格子：穿着的是强化星数（0–5），没有装备（「？」未开放 / 没穿）是 None。"""
    return [_slot_stars(norm, cx, cy) for cx, cy in EQUIP_SLOTS]


def ue2_level(norm: np.ndarray, items: list[Item]) -> int | None:
    """专用装备页：专武 2 的等级（图标底下的星数，0–5）；没有专武 2（左上只有一个图标）返回 None，有那个格子但是灰的返回 -1。
    有两把专武的角色，左上角是并排两个图标：专武 1 在左（下面写着「等级370」，x≈200），专武 2 在右。只有一把时图标在正中间。"""
    two = any(re.match(r"等级\d+$", t.replace(" ", "")) and x <= UE_TWO_LABEL_X and 150 <= y <= 200 for t, (x, y, _w, _h), _s in items)
    if not two:
        return None
    got = _slot_stars(norm, *UE2_SLOT)
    return -1 if got is None else got


# ---------------------------------------------------------------- 公主骑士强化
def knight_page(items: list[Item]) -> str | None:
    """「公主骑士强化」现在开的是哪个页签：level / tree / master / role / detail（强化详情对话框）。不是这个页面返回 None。"""
    text = " ".join(t for t, _b, _s in items)
    if "公主骑士强化" not in text and "公主骑士" not in text:
        return None
    if "的强化详情" in text:
        return "detail"
    if "精通扭蛋" in text or "批量强化" in text or re.search(r"Lv\d", text):      # 「职能精通」四个字每一页的页签上都有，不能拿它认
        return "role"
    if re.search(r"\d+/1000", text) or "属性攻击力" in text:
        return "level"
    if knight_masters(items) is not None or "强化数" in text:
        return "master"
    if re.search(r"(?<!\d)\d/\d(?!\d)", text):
        return "tree"
    return "master"


def knight_masters(items: list[Item]) -> tuple[int, int] | None:
    """新版大师技能页右上角的强化数（已强化/总数）。兼容 OCR 将标签与数字分开。"""
    found = set()
    for t, (x, y, _w, _h), _s in items:
        m = re.search(r"(?<!\d)(\d{1,3})[/／](\d{2,3})$", t.replace(" ", ""))
        if m and x >= 800 and 130 <= y <= 250:
            done, total = map(int, m.groups())
            if 0 <= done <= total:
                found.add((done, total))
    return next(iter(found)) if len(found) == 1 else None


def knight_levels(items: list[Item]) -> dict[str, int] | None:
    """属性等级那一页：五个「1000/1000」从左到右是火水风光暗。读不全返回 None。"""
    got = sorted((x, int(m.group(1))) for t, (x, y, _w, _h), _s in items
                 if 200 <= y <= 290 and (m := re.match(r"(\d{1,4})/\d{3,4}$", t.replace(" ", ""))))
    if len(got) != 5:
        return None
    return {e: lv for e, (_x, lv) in zip(KNIGHT_ELEMENTS, got)}


def knight_tree(items: list[Item]) -> dict[str, Any] | None:
    """属性技能那一页：{"page": 现在第几页, "pages": 一共几页, "full": 看得见的节点是不是都满级}。读不到页码返回 None。"""
    page = next(((int(m.group(1)), int(m.group(2))) for t, (x, y, _w, _h), _s in items
                 if x <= 520 and y >= 540 and (m := re.match(r"(\d)/(\d)$", t.replace(" ", "")))), None)
    if page is None:
        return None
    nodes = [(int(m.group(1)), int(m.group(2))) for t, (x, y, _w, _h), _s in items
             if not (x <= 520 and y >= 540) and (m := re.match(r"(\d)/(\d)$", t.replace(" ", "")))]
    return {"page": page[0], "pages": page[1], "full": bool(nodes) and all(a == b for a, b in nodes)}


def knight_detail(items: list[Item]) -> tuple[str | None, dict[str, float]]:
    """「强化详情」对话框：（这一页是哪个属性, {项目: 数}）。「40%提升」→ 40，「2提升」→ 2，「20000提升」→ 20000。"""
    element = next((m.group(1) for t, _b, _s in items if (m := re.match(r"([火水风光暗])属性的强化详情", t))), None)
    rows: dict[str, float] = {}
    for lab in items:
        if lab[0] not in DETAIL_LABELS:
            continue
        for it in items:
            m = re.match(r"([\d.]+)%?提升$", it[0].replace(" ", ""))
            if m and it[1][0] > lab[1][0] + 200 and _same_row(lab, it, 12):
                rows[lab[0]] = float(m.group(1))
                break
    return element, rows


def knight_role(items: list[Item]) -> dict[str, int] | None:
    """职能精通那一页（当前选中的那个职能）：{"槽位等级": 四个槽里最低的等级, "强化": 写着已经到最高就是 5，否则 0}。"""
    levels = [int(m.group(1)) for t, _b, _s in items if (m := re.match(r"Lv(\d)$", t.replace(" ", "")))]
    if not levels:
        return None
    text = "".join(t for t, _b, _s in items)
    return {"槽位等级": min(levels), "强化": 5 if "强化阶段已达到最高" in text else 0}


ROLE_NAMES = ("攻击型", "破防型", "增益型", "减益型", "强化型", "治疗型", "坦克型", "干扰型")   # 职能精通上面那一排页签的顺序 = 职能编号 1～8
ROLE_TABS = (449, 553, 658, 762, 867, 970, 1075, 1179)    # 职能精通那一排职能页签的中心 x（y 都是 ROLE_TAB_Y）；2026-12-04 真机量的
ROLE_TAB_Y = 172
ROLE_SLOTS = ((506, 333), (650, 333), (506, 466), (650, 466))   # 四个槽的中心：左上、右上、左下、右下 = 槽 1～4
ROLE_STARS = (820, 309, 16, 17)                          # 右边大图标底下那排星：第一颗的左上角、一颗多宽、多高（五颗挨着）
ROLE_STAGE_MAX = 5                                       # 职能精通一个槽的强化阶段最高 5（五颗星）


def missions_page(items: list[Item]) -> bool:
    """「强化任务」（公主骑士强化右上角的「任务」点进去）。"""
    return any(t.replace(" ", "") == "强化任务" and b[1] < 80 for t, b, _s in items)


def knight_missions(items: list[Item]) -> int | None:
    """「强化任务」上「大师技能」那一条的「情况 a/b」→ a：现在点了几个大师技能节点（2026-12-04 用户说的读法）。
    好几条大师技能任务都看得见时取最大的；一条都没读到返回 None。"""
    best = None
    for tag in items:
        if tag[0].replace(" ", "") != "大师技能":
            continue
        tx, ty = tag[1][0], tag[1][1]
        for t, (x, y, _w, _h), _s in items:
            m = re.match(r"^(\d{1,4})/(\d{1,4})$", t.replace(" ", ""))
            if m and ty + 15 <= y <= ty + 80 and tx - 60 <= x <= tx + 320 and int(m.group(1)) <= int(m.group(2)):
                best = int(m.group(1)) if best is None else max(best, int(m.group(1)))
    return best


def role_name(items: list[Item]) -> str | None:
    """职能精通：现在显示的是哪个职能（左边那块上面写的「攻击型」这些字）。"""
    for t, (x, y, _w, _h), _s in items:
        s = t.replace(" ", "")
        if s in ROLE_NAMES and 480 <= x <= 680 and 190 <= y <= 260:
            return s
    return None


def role_panel(items: list[Item]) -> dict[str, Any] | None:
    """职能精通右边的说明（点中的那个槽）：{"职能", "名字", "等级", "满"}。「满」= 写着「该精通的强化阶段已达到最高」。"""
    heads = [it for it in items if it[1][0] >= 860 and it[1][1] <= 250 and re.search(r"[【\[]", it[0])]
    for head in heads:                                   # 标题有时被读成两段（「【攻击型】普通攻击强化」+「LV5」）：同一行的拼起来再认
        row = sorted((it for it in items if it[1][0] >= head[1][0] - 5 and abs(it[1][1] - head[1][1]) <= 12), key=lambda it: it[1][0])
        text = "".join(it[0] for it in row).replace(" ", "")
        m = re.search(r"[【\[]([^】\]]+)[】\]](.+?)[Ll][Vv]\.?(\d)", text)
        if m:
            return {"职能": m.group(1), "名字": m.group(2), "等级": int(m.group(3)),
                    "满": any("强化阶段已达到最高" in s for s, _b, _c in items)}
    return None


def role_stars(norm: np.ndarray) -> int:
    """右边大图标底下亮了几颗星（强化阶段 0～5）：金色的星算亮。"""
    x0, y0, w, h = ROLE_STARS
    lit = 0
    for i in range(5):
        cell = norm[y0:y0 + h, x0 + i * w:x0 + (i + 1) * w].astype(np.int16)
        if cell.size == 0:
            break
        b, g, r = cell[:, :, 0], cell[:, :, 1], cell[:, :, 2]
        gold = (r > 200) & (g > 150) & (b < 120) & (r - b > 100)
        if float(gold.mean()) > 0.18:
            lit += 1
    return lit


def tree_page(items: list[Item]) -> tuple[int, int] | None:
    """属性技能左下角的页码「5/6」→ (5, 6)。"""
    for t, (x, y, _w, _h), _s in items:
        m = re.match(r"^(\d)/(\d)$", t.replace(" ", ""))
        if m and x <= 520 and y >= 540:
            return int(m.group(1)), int(m.group(2))
    return None


def tree_labels(items: list[Item]) -> list[tuple[int, int, int, int]]:
    """属性技能树上看得见的节点等级「a/b」：[(a, b, x, y)]。读歪了的（a 比 b 大、b 不在 1～5）不要。"""
    out = []
    for t, (x, y, w, h), _s in items:
        if x <= 520 and y >= 540:                          # 左下角的页码
            continue
        m = re.match(r"^(\d)/(\d)$", t.replace(" ", ""))
        if m and 380 <= x <= 1250 and 120 <= y <= 640:
            a, b = int(m.group(1)), int(m.group(2))
            if 1 <= b <= 5 and a <= b:
                out.append((a, b, x + w // 2, y + h // 2))
    return out


def find_text(items: list[Item], text: str, x0: int = 0, y0: int = 0, x1: int = 1280, y1: int = 720) -> Item | None:
    """一字不差写着 text、左上角落在这个范围里的那一条（点页签、点「强化详情」都靠它：读到了字才点，不按死坐标点）。"""
    return next((it for it in items if it[0] == text and x0 <= it[1][0] <= x1 and y0 <= it[1][1] <= y1), None)

"""流程的眼睛：处理器要从画面上读的东西都从这里要，一样东西一个函数。

处理器只管「读到了什么就做什么」，怎么读（哪个识别函数、哪块区域、怎么对上编号）都在这里；自测时把它换成假的，
处理器就能不带画面按剧本走一遍。识别函数本身在 vision/ 里，用真机样本截图单独测。
"""
from __future__ import annotations

import difflib
import re
from collections.abc import Container
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from longniang_pcr.maze import guilds as GD
from longniang_pcr.ops import ocr
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.layout import NBox, guild_button
from longniang_pcr.ops.names import NameBook
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision import battle as VB
from longniang_pcr.ops.vision import enemy as EN
from longniang_pcr.ops.vision import hud as HUD
from longniang_pcr.ops.vision import shop as SH
from longniang_pcr.ops.vision import team as TM
from longniang_pcr.ops.vision import tiles as TL
from longniang_pcr.ops.vision.pages import PageBook, to_norm

PASS_BOX = (836, 430, 90, 38)                # 迷宫首页「持有通行证 75/99」
GUILD_NAME_Y = (425, 520)                    # 公会选择页上那一排公会名字的高度范围
GUILD_BTN_Y = 550.0                          # 名字正下方「选择」按钮的高度
BUTTON_LIT = 125.0
BATTLE_BUTTONS = {"set": (1218, 457), "speed": (1218, 655)}     # 战斗中右边两个圆按钮的中心：立即发动（全 SET）、倍速
BATTLE_ON = 0.90                             # 和「开着」的样子至少这么像才算开着（样张里开着的 ≥0.97，别的画面 ≤0.25）
BATTLE_BLUE = 50.0                           # 开着的按钮是蓝底（蓝比红高 100 左右）；灰掉的没有这个差
BATTLE_SLACK = 8
OPTION_NAME = (112, 440, 318, 72)            # 三选一页面：第 0 个选项图标下面那一两行名字（每个选项再加 370×i）
OPTION_DX = 370
ENEMY_HP_BOX = (700, 50, 240, 32)            # 战斗中顶上血条下面的「还剩/总共」（真机截图上这行字在 727–912, 57–77）
READY_TITLE = (56, 52, 340, 44)              # 「战斗准备」左上角的标题（真机截图上「战斗格子（极难）」在 87,73 附近）
RELIC_NAME_CUTOFF = 0.72                     # 读到的遗物名和名单里的名字至少这么像
# 「现在的状况」的迷宫遗物页（2026-12-02 真机）：三列卡片，名字的左边缘在 81 / 460 / 854 附近；说明文字从 185 / 569 / 953 起，不在这几段里
STATUS_NAME_X = ((55, 140), (435, 520), (830, 915))
STATUS_LIST_Y = (150, 600)               # 列表露出来的范围（上面是页签，下面是「关闭」）
STATUS_NAME_H = 27                       # 名字那一行字高 29–34；图标上的星星读出来只有 17–24
_CJK = re.compile(r"[\u4e00-\u9fff]")
_NOT_IN_NAMES = re.compile(r"[0-9０-９★☆]")


def could_be_relic_name(text: str) -> bool:
    """遗物名单里的名字（国服 101 个）都是两个字以上的汉字，没有数字、没有星星（「灿然御缠阿诺拉·贝拉」带一个间隔号）。
    读出来带星星、带数字、或者汉字不到两个的，是图标上的星星和图案连成的一块，不是名字：
    「吉古古」「☆古古」（三颗星，真机 2026-12-02，字矮，按字高就筛掉了）、
    「★★23」（流烈耳饰图标上的两颗星连着旁边的耳钩，真机 2026-12-05，框比名字那一行还高，字高筛不掉）。"""
    t = re.sub(r"\s+", "", text or "")
    return len(_CJK.findall(t)) >= 2 and not _NOT_IN_NAMES.search(t)
EVENT_KEYS = ["ev_arena", "ev_lost", "ev_box", "ev_tablet", "ev_guild_office", "ev_venue", "ev_picnic", "ev_picnic2", "ev_slot2",
              "ev_janken", "ev_slot"]
OFFICE_SIDES = ((190, 380, 60, 180), (190, 750, 60, 180))        # 公会管理协会：左右两边写职能的那一块（y、x、高、宽）
OFFICE_ROLES = {"tank": "role_tank", "heal": "role_heal", "debuff": "role_debuff", "jam": "role_jam", "support": "role_support",
                "buff": "role_buff", "attack": "role_attack", "break": "role_break"}
ROLE_TYPE_CN = {"tank": "坦克型", "heal": "治疗型", "attack": "攻击型", "break": "破防型", "support": "强化型", "buff": "增益型",
                "debuff": "减益型", "jam": "干扰型"}               # 判断模块认的职能写法
IME_ROI = (100, 655, 1000, 60)                 # 弹出输入法时，画面最下面这一条是白的
PICK_KEYS = ["pick_0", "pick_1", "pick_2", "pick_3"]
MOVE_KEYS = ["move_normal", "move_extreme", "move_mark", "move_relic", "move_event", "move_shop", "move_boss"]
DIALOG_TEXT_X, DIALOG_TEXT_Y = (330, 950), (90, 560)


@dataclass
class Seat:
    """名单上的一张卡：第几格、认出来是谁（认不出 = None）、点哪里。"""
    index: int
    unit: int | None
    tap_box: NBox
    role: str | None = None
    attr: str | None = None


@dataclass
class Joined:
    """「角色加入」上的一行。"""
    unit: int | None
    guess: str = ""                          # 没认出来时读到的字
    learned: bool = False


@dataclass
class MapView:
    tiles: list[Any] = field(default_factory=list)
    reachable: list[Any] = field(default_factory=list)
    area: int = 0


@dataclass
class ListCard:
    """队伍编组名单上的一张卡。cid：这张卡在这一次编队里的编号（翻页、换页签以后还是同一个）。"""
    cid: int
    unit: int | None
    selected: bool
    busy: bool                               # 首领战：已经编进别的队伍
    tap_box: NBox
    cy: int
    borrowed: bool | None = False            # 公会借来的角色（右上角蓝色小人 + 转圈箭头）；None = 还没看清过
    unit_read: int | None = None
    borrowed_read: bool | None = None
    identity_ambiguous: bool = False
    team_number: int | None = None
    team_unresolved: bool = False


@dataclass
class TeamScreen:
    ime: bool = False                        # 弹出了输入法（按到了名单顶上的搜索框）
    sort_other: bool = False                 # 右上角的排序不是「等级」（不影响认卡：找卡看卡片本身，认人看头像）
    sort_box: NBox | None = None             # 排序按钮在哪
    boss_tab: int = 0                        # 首领战现在在编第几队（0 = 不是首领战）
    tab: str | None = None                   # 名单现在是哪个页签
    members: list[NBox | None] = field(default_factory=list)   # 成员栏五个位置：有人的是点它下场的位置
    member_units: list[int | None] = field(default_factory=list)
    member_lent: list[bool | None] = field(default_factory=list)
    cards: list[ListCard] = field(default_factory=list)
    row_full: bool = False                   # 看得见的最下面一行是满的（后面可能还有）
    one_screen: bool = False                 # 「全部」页签一屏就放得下
    member_lent_read: list[bool | None] = field(default_factory=list)


def _selected_cards(cards: list[CD.Card], units: list[int | None], screen: TeamScreen) -> list[bool]:
    claims = [c.team_number == screen.boss_tab if c.team_number is not None else c.selected for c in cards]
    selected = []
    for unit, card, claim in zip(units, cards, claims):
        # 有队标但看不清数字时，须同时找到唯一的在场成员和唯一的已选卡。
        agrees = (unit is not None and screen.member_units.count(unit) == 1
                  and sum(uid == unit and marked for uid, marked in zip(units, claims)) == 1)
        selected.append(claim and (not card.busy or card.team_number is not None or agrees))
    return selected


def parse_hp(text: str, top: int | None = None) -> tuple[int, int] | None:
    """「47475238/48000000」→ (47475238, 48000000)。斜杠偶尔会被读成别的字：知道总血量时，从后面把总血量对上、前面剩下的当「还剩」。"""
    flat = "".join(ch for ch in (text or "").replace("O", "0").replace("o", "0") if ch.isdigit() or ch in "/|\\Il")
    if not flat:
        return None
    m = re.fullmatch(r"(\d{1,10})[/|\\Il](\d{4,10})", flat)
    if m:
        cur, tot = int(m.group(1)), int(m.group(2))
        if cur <= tot and (top is None or tot == top):
            return cur, tot
        return None
    digits = "".join(ch for ch in flat if ch.isdigit())
    if top is not None and digits.endswith(str(top)):
        head = digits[:-len(str(top))]
        for cut in (head, head[:-1]):                  # 斜杠被读成了一个数字（多半是 1）：去掉最后一位再试
            if cut and int(cut) <= top and len(cut) <= len(str(top)):
                return int(cut), top
    return None

class Eyes:
    def __init__(self, book: PageBook, faces: FaceBook, names: NameBook, enemies: dict[str, Any],
                 buttons: dict[str, np.ndarray] | None = None, *, account_units: Container[int] | None = None):
        self.book, self.faces, self.names, self.enemies = book, faces, names, enemies
        self.buttons = buttons or {}                 # 战斗按钮「开着」的样子（assets/pages/battle_buttons.npz）
        self.relic_table: dict[int, dict[str, Any]] = {}     # 遗物编号 → {名字, 系列, 标记}（判断模块的名单；判断模块连上以后填）
        self.account_units = account_units
        self.team_reset()

    def unowned(self, unit: int | None) -> bool:
        """角色编号已确认、账号角色库已载入，且库中没有该角色。"""
        return unit is not None and self.account_units is not None and unit not in self.account_units

    def can_read(self) -> bool:
        """读字的组件能不能用。不能用时凡是要读字的都返回「没读出来」。"""
        return ocr.available()

    def words(self, img: np.ndarray) -> str:
        """整个画面上读到的字连成一串（查护栏词用）。读不了返回空串。"""
        if not ocr.available():
            return ""
        return " ".join(t for t, _b, sc in ocr.read_items(to_norm(img)) if sc >= 0.5)

    # ---------------------------------------------------------------- 出发
    def passes(self, img: np.ndarray) -> int | None:
        """迷宫首页上现在有几张通行证。没读出来返回 None。"""
        if not ocr.available():
            return None
        for _how, text in ocr.label_reads(to_norm(img), PASS_BOX, ink=None):
            m = re.search(r"(\d{1,3})/(\d{2,3})", text.replace(" ", "").replace("／", "/"))
            if m and int(m.group(1)) <= int(m.group(2)):
                return int(m.group(1))
        return None

    def pass_patch(self, img: np.ndarray) -> np.ndarray:
        """通行证张数那一小块画面（数字读不出来时，拿它比前后变没变）。"""
        return self.book.crop(img, "pass_count")

    def guild_names(self, img: np.ndarray) -> dict[str, float]:
        """公会选择页上这一屏读得到哪几个公会、各在哪（名字中心的 x）。"""
        out: dict[str, float] = {}
        if not ocr.available():
            return out
        for text, box, sc in ocr.read_items(to_norm(img)):
            if sc < 0.5 or not GUILD_NAME_Y[0] <= box[1] + box[3] / 2.0 <= GUILD_NAME_Y[1]:
                continue
            name = next((n for n in GD.NAMES if GD.matches(n, text)), None)
            if name:
                out.setdefault(name, box[0] + box[2] / 2.0)
        return out

    def guild_button(self, img: np.ndarray, guild: str) -> NBox | None:
        """这个公会的「选择」按钮在哪。名字整个露在画面里才算找到。"""
        mark = GD.mark_of(guild)
        if mark and mark in self.book.marks:
            score, box = self.book.find_mark(img, mark)
            if score >= float(self.book.marks[mark].get("thr", 0.8)):
                return guild_button(box)
        x = self.guild_names(img).get(guild)
        return (x - 70.0, GUILD_BTN_Y, 140.0, 42.0) if x is not None and 110 <= x <= 1170 else None

    def pick3_count(self, img: np.ndarray) -> int | None:
        """开局「角色选择」右上角已经选了几个人。认不出返回 None。"""
        key, _score, sure = self.book.classify(img, PICK_KEYS)
        return int(key[-1]) if key is not None and sure >= 0.3 else None

    def pick3_seats(self, img: np.ndarray) -> list[Seat]:
        """开局「角色选择」名单上的每一张卡。"""
        cells = {c.index: c for c in TM.pick_cells(img)}
        out = []
        for c in CD.pick_cards(self.book, img):
            unit, _s = self.faces.identify(c.fp, c.role, c.attr)
            box = cells[c.index].tap_box if c.index in cells else c.tap_box
            out.append(Seat(c.index, unit, box, c.role, c.attr))
        return out

    def joined(self, img: np.ndarray) -> list[Joined]:
        """「角色加入」对话框上的每一行是谁：先读名字，读不出来再认头像；名字读出来了就把小头像记进头像库。"""
        out = []
        for row in CD.join_rows(img):
            got = self.names.read(img, row["name_box"], ink="dark") if ocr.available() else {"unit": None, "guess": ""}
            unit, learned = got["unit"], False
            if unit is not None:
                known = unit in self.faces.known()
                self.faces.learn(unit, row["fp"])
                learned = not known
            else:
                unit, _s = self.faces.identify(row["fp"])
            out.append(Joined(unit, got.get("guess", ""), learned))
        self.faces.save()
        return out

    def dialog_text(self, img: np.ndarray) -> str:
        """大对话框正文里的字（「迷宫遗物效果」送了什么）。读不了返回空串。"""
        if not ocr.available():
            return ""
        rows = [(b[1], b[0], t) for t, b, sc in ocr.read_items(to_norm(img))
                if sc >= 0.5 and DIALOG_TEXT_X[0] <= b[0] + b[2] / 2 <= DIALOG_TEXT_X[1] and DIALOG_TEXT_Y[0] <= b[1] + b[3] / 2 <= DIALOG_TEXT_Y[1]]
        return " ".join(t for _y, _x, t in sorted(rows))

    # ---------------------------------------------------------------- 地图
    def hud(self, img: np.ndarray) -> dict[str, int | None]:
        """地图上的四个数：角色、遗物、宝箱、金币。读不出来的是 None。"""
        return HUD.read_hud(self.book, img).as_dict()

    def map_view(self, img: np.ndarray) -> MapView:
        tiles = TL.find_tiles(self.book, img)
        return MapView(tiles, TL.reachable(tiles), TL.area_number(self.book, img))

    def boss_icon(self, img: np.ndarray, which: int) -> bool:
        """进度条上第 which 只首领（0 = 区域 3，1 = 最终）的图标在不在。"""
        key = f"map_boss{which + 1}"
        return key in self.book.marks and self.book.has_mark(img, key)

    def monster(self, img: np.ndarray) -> dict[str, Any]:
        """「魔物详情」上写的是哪个敌人：{"name": 名字或 None, "text": 读到的字}。"""
        return EN.read_monster(self.book, img, self.enemies)

    def move_kind(self, img: np.ndarray) -> str | None:
        """「移动目标确认」上写的是哪种格子。认不出返回 None。"""
        key, _score, sure = self.book.classify(img, MOVE_KEYS)
        return key[5:] if key is not None and sure >= 0.25 else None

    def end_dialog(self, img: np.ndarray) -> dict[str, bool]:
        """「结束确认」：refund = 写着「将返还迷宫通行证」；three = 首领战失败后三个按钮的那种，而且也写着返还。"""
        has = lambda k: k in self.book.marks and self.book.has_mark(img, k)      # noqa: E731
        return {"refund": has("end_refund"), "three": has("end3_refund") and has("end3_retreat")}

    # ---------------------------------------------------------------- 队伍编组
    def team_reset(self) -> None:
        """开始一次新的编队：名单上的卡重新编号。"""
        self._seen_cards, self._seen_lent, self._seen_units = [], [], []

    def _cid(self, fp: np.ndarray | None, lent: bool | None, unit: int | None, used: set[int], *,
             dual: bool = False, ambiguous: bool = False) -> tuple[int, bool]:
        """借用徽标一时读不到时沿用卡片身份；同屏两张卡分别编号。"""
        candidates = []
        for i, known in enumerate(self._seen_cards):
            if i in used or (unit is not None and self._seen_units[i] not in (None, unit)):
                continue
            if dual and lent is not None and self._seen_lent[i] not in (None, lent):
                continue
            score = CD.same_card(fp, known)
            if score >= CD.FP_SAME:
                candidates.append((lent is not None and lent == self._seen_lent[i], score, i))
        # 等级出现在借用卡上只是外观变化。同一角色的两种卡都能匹配时，等级本身不足以定身份。
        ambiguous |= lent is not True and len({self._seen_lent[i] for _, _, i in candidates} - {None}) > 1
        if ambiguous:
            candidates = [row for row in candidates if self._seen_lent[row[2]] is None]
            lent = None
        if candidates:
            _, _, i = max(candidates)
            if lent is True or self._seen_lent[i] is None:
                self._seen_lent[i] = lent
            if unit is not None:
                self._seen_units[i] = unit
            return i, ambiguous
        self._seen_cards.append(fp)
        self._seen_lent.append(lent)
        self._seen_units.append(unit)
        return len(self._seen_cards) - 1, ambiguous

    def team(self, img: np.ndarray) -> TeamScreen:
        """「队伍编组」现在的样子。"""
        x, y, w, h = IME_ROI
        strip = to_norm(img)[y:y + h, x:x + w]
        out = TeamScreen(ime=float((strip.min(axis=2) > 235).mean()) > 0.92)
        if out.ime:
            return out
        state, box, _lv = TM.sort_state(self.book, img)
        out.sort_other, out.sort_box = state == "other" and box is not None, box
        out.boss_tab = TM.boss_tab(img)
        boss = out.boss_tab > 0
        out.tab = CD.active_tab(img, boss)
        members = CD.member_cards(self.book, img)
        out.members = [m.tap_box if m is not None else None for m in members]
        out.member_units = [self.faces.identify(m.fp, m.role, m.attr)[0] if m else None for m in members]
        norm = to_norm(img)
        for m, unit in zip(members, out.member_units):
            score = CD.borrow_score(self.book, norm, m.cx, m.cy) if m else None
            raw = None if score is None else score >= CD.BORROW_THR
            out.member_lent_read.append(raw)
            out.member_lent.append(raw)          # 视觉只报读到的徽标；不拿账号状态去覆盖（借来与否由账号规则单独算）
        cards = CD.list_cards(self.book, img, boss)
        used = set()
        indexed = []
        units = [self.faces.identify(c.fp, c.role, c.attr)[0] for c in cards]
        selected = _selected_cards(cards, units, out)
        evidence = []
        for unit, c, in_team in zip(units, cards, selected):
            lent = c.borrowed                    # 同上：视觉只报徽标，不掺账号判断
            if unit is not None and in_team and lent is not True and out.member_units.count(unit) == 1:
                slot = out.member_units.index(unit)
                if out.member_lent[slot] is True and sum(uid == unit and sel for uid, sel in zip(units, selected)) == 1:
                    lent = True
            evidence.append(lent)
        for idx in sorted(range(len(cards)), key=lambda i: (evidence[i] is None, evidence[i] is False)):
            c, unit, lent = cards[idx], units[idx], evidence[idx]
            in_team = selected[idx]
            other_team = c.team_number is not None and c.team_number != out.boss_tab
            unknown_team = c.busy and not in_team and not other_team
            dual = unit is not None and units.count(unit) > 1
            paired = dual and sum(u == unit and e is True for u, e in zip(units, evidence)) == 1
            ambiguous = dual and lent is not True and (not paired or lent is None)
            cid, ambiguous = self._cid(c.fp, lent, unit, used, dual=dual, ambiguous=ambiguous)
            used.add(cid)
            # 名单短暂遮住借用徽标时，可用同一张已选卡的已读徽标核对成员栏。
            if (unit is not None and in_team and out.member_units.count(unit) == 1
                    and (ambiguous or self._seen_lent[cid] is True)):
                slot = out.member_units.index(unit)
                if out.member_lent[slot] is False:
                    out.member_lent[slot] = None
            indexed.append((idx, ListCard(cid, unit if unit is not None else self._seen_units[cid],
                                          in_team, other_team, c.tap_box, c.cy,
                                          self._seen_lent[cid], unit, c.borrowed, ambiguous, c.team_number, unknown_team)))
        out.cards = [card for _, card in sorted(indexed)]
        last_y = max((c.cy for c in cards), default=0)
        out.row_full = sum(1 for c in cards if abs(c.cy - last_y) <= 6) >= CD.COLS
        out.one_screen = out.tab == "all" and len(cards) < CD.page_size(boss)
        return out

    def tab_box(self, name: str, boss: bool) -> NBox:
        return CD.tab_box(name, boss)

    def sort_dialog(self, img: np.ndarray) -> dict[str, bool]:
        """「分类」对话框：level_there = 「等级」这个选项在老地方；level_on = 已经选中了。"""
        return {"level_there": self.book.has_mark(img, "sort_opt_lv"), "level_on": TM.sort_lv_selected(img)}

    def button_lit(self, img: np.ndarray, box: NBox) -> bool:
        """蓝色按钮现在能不能点：能点时是亮蓝底白字（这一块平均亮度 150 左右），灰掉时是暗蓝底暗字（95 左右）。"""
        x, y, w, h = (int(v) for v in box)
        gray = cv2.cvtColor(to_norm(img)[y + 6:y + h - 6, x + 15:x + w - 15], cv2.COLOR_BGR2GRAY)
        return float(gray.mean()) >= BUTTON_LIT

    # ---------------------------------------------------------------- 战斗
    def enemy(self, img: np.ndarray) -> dict[str, Any]:
        """「战斗准备」上是哪个敌人：{"name": 名字或 None, "bar": 有没有血条（一个大敌人）, "text": 读到的字, "how": 怎么认的}。"""
        return EN.read_enemy(self.book, img, self.enemies)

    def ready_kind(self, img: np.ndarray) -> str | None:
        """「战斗准备」左上角的标题写的是哪种战斗：「首领战格子」boss、「战斗格子（极难）」extreme、「战斗格子（普通）」normal。读不出返回 None。"""
        if not ocr.available():
            return None
        text = ocr.read_box(to_norm(img), READY_TITLE)
        return "boss" if "首领" in text else "extreme" if "极难" in text else "normal" if "普通" in text else None

    def timer(self, img: np.ndarray) -> int | None:
        """战斗计时器还剩多少秒。"""
        return VB.read_timer(self.book, img)

    def enemy_hp(self, img: np.ndarray, top: int | None = None) -> tuple[int, int] | None:
        """战斗中画面顶上敌人血条下面那行「47475238/48000000」：（还剩, 总共）。只有一只大敌人的战斗（极难、首领）才有这一行；
        读不出来、读到的数对不上（比总血量还多、总血量和 top 不一样）都返回 None。只看不点，拿来事后核对判断模块算得准不准。"""
        if not ocr.available():
            return None
        norm = to_norm(img)
        for _how, text in ocr.label_reads(norm, ENEMY_HP_BOX, ink="white"):
            got = parse_hp(text, top)
            if got is not None:
                return got
        return None

    def battle_buttons(self, img: np.ndarray) -> dict[str, Any] | None:
        """战斗中「立即发动」（全 SET）和倍速是不是开着：{"set": 开着没有, "speed": 是不是四倍速, "scores": 各自有多像}。
        「开着」的样子没装上（读不了）返回 None。"""
        norm = to_norm(img)
        out: dict[str, Any] = {"scores": {}}
        for key, (cx, cy) in BATTLE_BUTTONS.items():
            tmpl = self.buttons.get(f"{key}_on")
            if tmpl is None:
                return None
            h = tmpl.shape[0] // 2 + BATTLE_SLACK
            roi = norm[cy - h:cy + h, cx - h:cx + h]
            score = float(cv2.matchTemplate(roi, tmpl, cv2.TM_CCOEFF_NORMED).max())
            core = norm[cy - 26:cy + 26, cx - 26:cx + 26].astype(np.float32)
            blue = float(core[..., 0].mean() - core[..., 2].mean())
            out[key] = score >= BATTLE_ON and blue >= BATTLE_BLUE
            out["scores"][key] = [round(score, 2), round(blue)]
        return out

    def defeat_box(self, img: np.ndarray, which: str) -> NBox | None:
        """失败页面上「重新挑战」（retry）/「结束」（end）在哪。首领战的失败页面按钮比普通战低一截，所以现找；找不到返回 None。"""
        key = f"btn_defeat_{which}"
        if key not in self.book.marks:
            return None
        score, (x, y, _w, _h) = self.book.find_mark(img, key)
        if score < float(self.book.marks[key].get("thr", 0.8)):
            return None
        return (x - (60.0 if which == "retry" else 80.0), y - 6.0, 230.0, 40.0)

    # ---------------------------------------------------------------- 三选一：招募、印记、遗物
    def choose_buttons(self, img: np.ndarray) -> list[NBox]:
        """页面上每个「选择」按钮可以点的范围，从左到右。"""
        found = sorted(self.book.find_all(img, "btn_choose"), key=lambda f: f[1][0])
        return [(x - 30.0, y - 6.0, w + 60.0, h + 12.0) for _score, (x, y, w, h) in found]

    def recruits(self, img: np.ndarray) -> list[Seat]:
        """招募三选一的三张卡各是谁：先读卡片下面的名字，读不出来再认头像；名字读出来了就把头像记进头像库。"""
        out = []
        for i, c in enumerate(CD.recruit_cards(self.book, img)):
            unit = self.names.read(img, CD.recruit_name_box(i), ink="dark", lines=2)["unit"] if ocr.available() else None
            if unit is not None and c.fp is not None:
                self.faces.learn(unit, c.fp, c.role, c.attr)
            elif unit is None:
                unit, _s = self.faces.identify(c.fp, c.role, c.attr)
            out.append(Seat(i, unit, c.tap_box, c.role, c.attr))
        self.faces.save()
        return out

    def option_text(self, img: np.ndarray, i: int) -> str:
        """三选一页面第 i 个选项图标下面写的字（读不了返回空串）。"""
        if not ocr.available():
            return ""
        x, y, w, h = OPTION_NAME
        crop = to_norm(img)[y:y + h, x + OPTION_DX * i:x + OPTION_DX * i + w]
        rows = sorted((b[1] // 20, b[0], t) for t, b, sc in ocr.read_items(crop) if sc >= 0.5)
        return "".join(t for _y, _x, t in rows)

    def marks(self, img: np.ndarray) -> list[str | None]:
        """「获得道具的机会」是连结印记时：三个选项各是什么印记，写成判断模块认的文字（「光属性的随机印记×3」）。
        不是印记页（是遗物）时三个都是 None。读不了字时靠属性图标认，只认得出「某属性随机」。"""
        attrs = CD.mark_attrs(self.book, img)
        out: list[str | None] = []
        for i in range(3):
            text = re.sub(r"\s+", "", self.option_text(img, i)).replace("x", "×").replace("X", "×").replace("*", "×")
            if "印记" in text:
                out.append(text)
            elif attrs[i] is not None:
                out.append(f"{CD.ATTR_CN[attrs[i]]}属性随机")
            else:
                out.append(None)
        return out

    def relic_by_name(self, text: str, series: str | None = None, marks: int | None = None) -> int | None:
        """读到的遗物名 → 遗物编号（允许错一两个字）。给了系列、标记数时要对得上才算。"""
        t = re.sub(r"\s+", "", text or "")
        if len(t) < 2 or not self.relic_table:
            return None
        by_name = {r["名字"]: rid for rid, r in self.relic_table.items()}
        close = [t] if t in by_name else [] if len(t) <= 3 else difflib.get_close_matches(t, list(by_name), n=1, cutoff=RELIC_NAME_CUTOFF)
        if not close and len(t) > 3:
            inside = [n for n in by_name if len(n) >= 3 and n in t]
            close = [max(inside, key=len)] if inside else []
        if not close:
            return None
        rid = by_name[close[0]]
        r = self.relic_table[rid]
        if (series and r.get("系列") and r["系列"] != series) or (marks and r.get("标记") and int(r["标记"]) != int(marks)):
            return None
        return rid

    def bought_relic(self, img: np.ndarray, series: str | None) -> int | None:
        """从「购买完毕」的回执里读取实际商品名。"""
        for _, text in ocr.label_reads(img, (476, 278, 328, 40), ink=None):
            match = re.search(r"购买了([^。！]+)", re.sub(r"\s+", "", text))
            if match:
                name = match[1].strip("。.!！")
                rid = self.relic_by_name(name, series)
                if rid is not None and self.relic_table[rid]["名字"] == name:
                    return rid
        return None

    def relics(self, img: np.ndarray) -> list[Any]:
        """遗物三选一：每个选项是哪件。名字读出来、而且和画面上的系列、星数对得上 → 编号；
        名字读不出来 → {"系列": …, "标记": …}；连系列都没认出来 → None。"""
        out: list[Any] = []
        self.relic_reads = []                    # 每个选项名字那一行读到过哪些字（没认出来的时候写进日志，好查是哪里读歪了）
        self.relic_stars = []                    # 每张卡图标上数出来几颗星（0 = 没数出来）：「选遗物奖励只选高星」认不出编号的那几件靠它
        for i, (series, stars, dy) in enumerate(CD.relic_cards(self.book, img)):
            self.relic_stars.append(int(stars or 0))
            cn = CD.SERIES_CN[series] if series else None
            rid, texts = None, []
            for _how, text in (ocr.label_reads(img, CD.relic_name_box(i, dy), ink="white") if ocr.available() else ()):
                name = re.sub(r"\s+", "", text or "")
                if not name or "【" in name or "当前" in name:           # 带【】的是下面系列那一条，不是名字
                    continue
                texts.append(name)
                rid = self.relic_by_name(name, cn, stars or None)
                if rid is None:                 # 全名和系列吻合时，可能是图案被误数为星星
                    exact = self.relic_by_name(name, cn)
                    rid = exact if exact is not None and self.relic_table[exact]["名字"] == name else None
                if rid is not None:
                    row = self.relic_table[rid]
                    self.relic_stars[-1] = int(row.get("星") or row.get("标记") or stars or 0)
                    break
            if rid is None and cn is None and ocr.available():
                rid, cn, stars, more = self._relic_by_text(img, i, stars)
                texts += more
            self.relic_reads.append(texts)
            out.append(rid if rid is not None else ({"系列": cn, "标记": max(1, stars)} if cn else None))
        return out

    def _relic_by_text(self, img: np.ndarray, i: int, stars: int) -> tuple[int | None, str | None, int, list[str]]:
        """系列徽标没认出来的那张卡（浮动得比预想的远，或者徽标被挡住）：把名字和下面「【加速+1】（当前：1）」那一条一起读出来，
        从字里认系列和标记数，再拿名字去对。返回（编号, 系列, 标记数, 读到的字）。"""
        x, y, w, _h = CD.relic_name_box(i, 0)
        crop = to_norm(img)[y - 14:y + 110, x:x + w]
        rows = [t for _y, t in sorted((b[1], re.sub(r"\s+", "", t)) for t, b, sc in ocr.read_items(crop) if sc >= 0.5)]
        cn, marks = None, stars
        for t in rows:
            m = re.search(r"【?(削弱|守备|加速|强化|暴击)\+(\d)", t)
            if m:
                cn, marks = m.group(1), int(m.group(2))
                break
        for t in rows:
            if "【" in t or "当前" in t or len(t) < 2:
                continue
            rid = self.relic_by_name(t, cn, marks or None)
            if rid is not None:
                return rid, cn, marks, rows
        return None, cn, marks, rows

    def relic_names_in(self, img: np.ndarray) -> list[int]:
        """对话框（获得道具、宝箱开封结果）里写着的遗物：读到的每一行字和遗物名单对一遍，对上的编号。读不了字返回空的。"""
        if not ocr.available() or not self.relic_table:
            return []
        out = []
        for text, _box, score in ocr.read_items(to_norm(img)):
            rid = self.relic_by_name(text) if score >= 0.5 else None
            if rid is not None:
                out.append(rid)
        return out

    def status_relics(self, img: np.ndarray) -> list[tuple[int | None, str]] | None:
        """「现在的状况」的迷宫遗物页：这一屏露出来的遗物（一排三张卡，名字在卡片左上角）→ [(编号 / None, 读到的名字)]，
        按从上到下、从左到右排。名字读到了但对不上遗物名单的记 None（上层决定重看还是停下）。读不了字返回 None。"""
        if not ocr.available() or not self.relic_table:
            return None
        items = ocr.read_items_or_none(to_norm(img))
        if items is None:
            return None
        out = []
        for text, (x, y, _w, h), score in items:
            if not (STATUS_LIST_Y[0] <= y and y + h <= STATUS_LIST_Y[1]) or not any(a <= x <= b for a, b in STATUS_NAME_X):
                continue
            raw = re.sub(r"\s+", "", text or "")
            t = re.sub(r"[★☆]", "", raw)             # 星星和名字连在一起读出来的话，去掉星星还能对上
            if len(t) < 2 or t.startswith(("【", "（", "(")) or score < 0.5:
                continue
            rid = self.relic_by_name(t)
            if rid is None and (h < STATUS_NAME_H or not could_be_relic_name(raw)):   # 图标上的星星和图案（见 could_be_relic_name）：不是名字
                continue                              # 真有一件名字没读出来，件数就和地图上的对不上，照样停
            out.append((y, x, rid, t))
        out.sort(key=lambda r: (round(r[0] / 40.0), r[1]))
        return [(rid, t) for _y, _x, rid, t in out]

    # ---------------------------------------------------------------- 事件
    def event(self, img: np.ndarray) -> str | None:
        """「触发事件！」是哪个事件（事件表里的 id）。没见过的返回 None。"""
        key, _score, _sure = self.book.classify(img, [k for k in EVENT_KEYS if k in self.book.marks])
        return key[3:] if key is not None else None

    def office_roles(self, img: np.ndarray) -> list[str | None]:
        """公会管理协会：左右两边各是什么职能（判断模块认的写法，「坦克型」）。认不准的那一边是 None。
        「想要坦克型」和「想要治疗型」五个字里有三个一样，所以每一边把认得的职能各比一遍，取最像的，而且要明显领先。"""
        gray = cv2.cvtColor(to_norm(img), cv2.COLOR_BGR2GRAY)
        out: list[str | None] = []
        for y, x, h, w in OFFICE_SIDES:
            roi = gray[y:y + h, x:x + w]
            scores = sorted(((float(cv2.matchTemplate(roi, self.book.tmpl[key], cv2.TM_CCOEFF_NORMED).max()), role)
                             for role, key in OFFICE_ROLES.items() if key in self.book.tmpl), reverse=True)
            sure = bool(scores) and scores[0][0] >= 0.9 and (len(scores) < 2 or scores[0][0] - scores[1][0] >= 0.08)
            out.append(ROLE_TYPE_CN[scores[0][1]] if sure else None)
        return out

    # ---------------------------------------------------------------- 商店
    def shop(self, img: np.ndarray) -> Any:
        """商店现在看得见的商品、金币、能不能更新（vision.shop.ShopView）。"""
        return SH.read_shop(self.book, img)

    def buy_dialog(self, img: np.ndarray) -> dict[str, Any]:
        """「购买确认」：alpha = 花的是阿尔法金币；have / left = 持有多少、买完剩多少。"""
        have, left = SH.read_buy(self.book, img)
        return {"alpha": self.book.has_mark(img, "buy_alpha"), "have": have, "left": left}

    def refresh_dialog(self, img: np.ndarray) -> dict[str, Any]:
        """「更新确认」：alpha = 花的是阿尔法金币；cost / have = 要花多少、手里有多少。"""
        cost, have = SH.read_refresh(self.book, img)
        return {"alpha": self.book.has_mark(img, "refresh_alpha"), "cost": cost, "have": have}

    # ---------------------------------------------------------------- 结算
    def result_score(self, img: np.ndarray) -> int | None:
        """从分数已经数完的 RESULT 页读取实得分。"""
        for _, text in ocr.label_reads(img, (515, 132, 250, 72), ink=None):
            number = re.sub(r"[,，\s]", "", text)
            if re.fullmatch(r"[0-9]{3,6}", number):
                return int(number)
        return None

    def result_button(self, img: np.ndarray) -> str | None:
        """RESULT 页下面现在是哪个按钮：next「下一步」/ close「关闭」/ None 还没出来。"""
        for key, name in (("result_next", "next"), ("result_close", "close")):
            if key in self.book.marks and self.book.has_mark(img, key):
                return name
        return None

    def chest_open(self, img: np.ndarray) -> bool:
        """「宝箱开封结果」翻开了没有（翻开以后才有「确认」）。"""
        return "chest_ok" in self.book.marks and self.book.has_mark(img, "chest_ok")


def load_buttons(assets: Any) -> dict[str, np.ndarray]:
    """战斗按钮「开着」的样子。文件不在就返回空的（那样战斗里什么都不点，只等结果）。"""
    path = assets / "pages" / "battle_buttons.npz"
    if not path.exists():
        return {}
    with np.load(path) as z:
        return {k: z[k] for k in z.files}

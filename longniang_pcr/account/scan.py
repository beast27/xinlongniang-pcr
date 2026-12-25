"""扫描角色和练度：到「角色强化」页一个一个往后翻，读出账号里有哪些角色和各自的练度，最后读账号的公主骑士强化，
写成账号数据（PCRCalculator 的字段，data/account.json；怎么转见 convert.py）。

走法（和 V1.14 的「读角色」一样）：角色一览 → 点第一张卡 → 「角色强化」页 → 读完点右边的 ▶ 换下一个角色，一直点到又回到第一个为止。
每个角色：横条上的本名、左下角的头像、等级、品级、好感度；带页签的扫描（full）再把右边的四个页签翻一遍——
才能开花（带版本的全名、星级）、专用装备（专武 1 等级）、技能强化（UB、技能 1、技能 2、EX 的等级）、装备（六个格子的强化星数）。
转完一圈以后（account）进底下的「强化」，读公主骑士强化四页，再回「角色」。怎么读每一页见 scanread.py，怎么翻见 scanpages.py。

**只点这几样**：列表里的第一张卡、右边的 ▶、页签、技能名单上拖一下、强化详情和它里面的属性页签、关闭、底下的「强化」「角色」。
品级提升、自动强化、一键装备、一键强化、★变更这类按钮一律不碰；页签和对话框都是先读到字才点那几个字，不按死坐标点。

认人：才能开花页上写着带版本的全名，读到了按全名认；读不到再认左下角的头像，头像不认识再用横条上的本名
（本名只有一个版本、或者职能和属性能分出是哪个版本才算）。名单和编号出自游戏资料（国服数据库里玩家能拥有的角色）。

专武 2 的等级读它图标底下的星数（有两把专武的角色，专用装备页左上并排两个图标）。
角色读完以后：公主骑士强化（scanpages.Pages.knight）、仓库里的 ★5 特别装备（Pages.ex5）、黎明界的阿尔法强化（Pages.alpha）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from longniang_pcr.ops import ocr
from longniang_pcr.account import alpha as AL
from longniang_pcr.account import scanread as R
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.names import NameBook, norm_text
from longniang_pcr.ops.runner import Halt
from longniang_pcr.account.scanpages import Pages, blank_unused
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision.pages import NORM_H, NORM_W, PageBook, to_norm

TITLE_BOX = (76, 14, 180, 48)            # 左上角的页面标题（「角色一览」/「角色强化」）
BANNER_Y = (100, 128)                    # 名字横条里面的上下范围
BANNER_MID = 331                         # 横条左右居中在这
ICON = (98, 568, 0.76)                   # 左下角方头像：中心 x、y，相对黎明界名单卡片的缩放
NEXT_BOX = (1238, 344, 26, 32)           # 右边的 ▶
FIRST_CARD = (110, 160, 230, 70)         # 列表里第一张卡的中间一块
LOVE_BOX = (300, 518, 92, 28)            # 左下角那一栏：好感度后面的数
LEVEL_BOX = (300, 556, 92, 28)           # 等级后面的数
RANK_BOX = (538, 519, 44, 24)            # 红色小条「品级 38」里的数
LIMITS = {"level": (1, 400), "rank": (1, 60), "love": (0, 12)}
MAX_CHARS = 600
UNREAD_RUN = 6                           # 连续这么多个角色都认不出来：不是个别的问题，停下
SAME_FACE = 0.9
DETAIL_KEYS = ("level", "rank", "love", "power", "rarity", "ue1", "ue2", "skills", "equip")     # 续扫时从上一次沿用的几项


# ---------------------------------------------------------------- 名单（出自游戏资料）
@dataclass
class Unit:
    uid: int
    name: str
    cn: bool = True                          # 国服数据里有没有这个角色（名单出自国服数据库，都是 True）
    ue1: bool = False
    ue2: bool = False
    six: bool = False

    @property
    def base(self) -> str:
        return norm_text(re.sub(r"（.*?）$", "", self.name))


def load_units(gd: Any) -> dict[int, Unit]:
    """全部玩家能拥有的角色（游戏资料里 playable 的）。"""
    return {u.id: Unit(u.id, u.name, True, u.ue1, u.ue2, u.six) for u in gd.units.values() if u.playable}


# ---------------------------------------------------------------- 认人
def identify(units: dict[int, Unit], faces: FaceBook, base: str, fp: np.ndarray | None, role: str | None, attr: str | None) -> tuple[int | None, str]:
    """这一页是哪个角色：(编号或 None, 怎么认的)。base：横条上读到的本名（可能是空的）。"""
    uid, _score = faces.identify(fp, role, attr) if fp is not None else (None, 0.0)
    if uid is not None and uid in units and (not base or units[uid].base == base):
        return uid, "头像"
    same = [u for u in units.values() if base and u.base == base]
    if len(same) == 1:
        return same[0].uid, "名字"
    known = [u for u in same if u.uid in faces.faces and faces.faces[u.uid].get("role") == role and faces.faces[u.uid].get("attr") == attr]
    if len(known) == 1 and role and attr:
        return known[0].uid, "名字加职能属性"
    return None, f"本名「{base}」有 {len(same)} 个版本，头像又不认识" if same else ("名字没读出来，头像也不认识" if not base else f"名单里没有「{base}」")


def read_number(img: np.ndarray, box: tuple[int, int, int, int], what: str) -> int | None:
    """读一小块里的数。读不出来、或者数不在这一项可能的范围里，返回 None。"""
    if not ocr.available():
        return None
    for zoom in (2.0, 3.0):
        digits = re.sub(r"\D", "", ocr.read_region(img, box, zoom=zoom) or "")
        if digits:
            lo, hi = LIMITS[what]
            n = int(digits)
            if lo <= n <= hi:
                return n
    return None


def banner_extent(norm: np.ndarray) -> tuple[int, int] | None:
    """名字的蓝色横条从哪到哪（x0, x1）。横条不在（被对话框盖住、变暗、不是这一页）返回 None。横条的宽度跟着名字长短变。"""
    band = norm[BANNER_Y[0]:BANNER_Y[1]].astype(np.int16)
    b, r = band[..., 0], band[..., 2]
    on = ((r < 125) & (b > 140) & (b - r > 70)).mean(axis=0) >= 0.12
    if not on[BANNER_MID - 30:BANNER_MID + 30].any():
        return None
    xs = np.where(on)[0]
    x0 = x1 = int(xs[np.abs(xs - BANNER_MID).argmin()])
    while True:                                   # 从中间往两边长，字盖住的窄缝（8 像素以内）跨过去
        left = xs[(xs < x0) & (xs >= x0 - 9)]
        right = xs[(xs > x1) & (xs <= x1 + 9)]
        if not len(left) and not len(right):
            break
        x0 = int(left.min()) if len(left) else x0
        x1 = int(right.max()) if len(right) else x1
    if x1 - x0 < 120 or not (x0 <= BANNER_MID <= x1) or abs((x0 + x1) / 2 - BANNER_MID) > 25:
        return None
    return x0, x1


# ---------------------------------------------------------------- 一页一页翻
@dataclass
class Seen:
    """扫到的一个角色。"""
    uid: int | None
    text: str = ""                           # 横条上读到的字
    how: str = ""
    level: int | None = None
    rank: int | None = None
    love: int | None = None
    power: int | None = None
    rarity: int | None = None                # 星级（才能开花页）
    ue1: int | None = None                   # 专武 1 的等级；0 = 页面上写着没有 / 没装
    ue2: int | None = None                   # 专武 2 的等级（0–5）；-1 = 有那个格子但没有；None = 没读 / 这个角色没有专武 2
    skills: dict[str, int] = field(default_factory=dict)       # UB / 技能1 / 技能2 / EX
    equip: list[int | None] | None = None    # 六个装备格的强化星数，None = 没穿 / 未开放
    missed: list[str] = field(default_factory=list)            # 没换过去、没读成的页签


@dataclass
class ScanResult:
    done: bool = False                       # 转完一圈回到第一个了（没转完的不拿来写账号数据）
    seen: list[Seen] = field(default_factory=list)
    taps: int = 0
    seconds: float = 0.0
    knight: dict[str, Any] | None = None     # 公主骑士强化四页读到的（scanpages.Pages.knight）；没读是 None
    alpha: Any = None                        # 阿尔法强化（alpha.AlphaRead）；没读是 None
    ex5: dict[str, Any] | None = None        # 仓库里的 ★5 特别装备（scanpages.Pages.ex5 的结果）；没读是 None
    from_list: bool = False
    wrapped: bool = False

    @property
    def unknown(self) -> list[Seen]:
        return [s for s in self.seen if s.uid is None]


class Scan:
    def __init__(self, dev: Any, book: PageBook, human: Any, log: Any, stop: Any, faces: FaceBook, units: dict[int, Unit],
                 max_chars: int = MAX_CHARS, full: bool = False, account: bool = False,
                 cache: dict[int, dict[str, Any]] | None = None, on_unit: Any = None, gd: Any = None):
        """full：每个角色再把才能开花、专用装备、技能强化、装备四个页签读一遍；account：最后读公主骑士强化的四页。
        cache：这一轮前面（上一次中途停下之前）已经读过页签的角色 {编号: 读到的}，再碰到就不重翻页签；on_unit(Seen)：每读完一个角色叫一次。"""
        self.cache, self.on_unit = dict(cache or {}), on_unit
        self.dev, self.book, self.human, self.log, self.stop, self.faces, self.units = dev, book, human, log, stop, faces, units
        self.full, self.account = full, account
        self.gd = gd                                     # 游戏资料：读 ★5 特别装备时认名字、对词条用（没给就不读特别装备）
        self.pages = Pages(self._shot, self._tap_any, self._swipe, stop.sleep, log)
        self.sampled: dict[str, int] = {}
        self.by_name = {norm_text(u.name): uid for uid, u in units.items()}
        bases = sorted({u.base for u in units.values()})
        self.bases = NameBook(dict(enumerate(bases)))
        self.max_chars = max_chars
        self.out = ScanResult()
        self.text = ""                           # 最近一次横条上读到的字
        self.shots, self.shot_ms = 0, 0.0         # 截了几张图、一共用了多少毫秒（扫描记录里每个角色记一笔）

    # ---- 小动作：这一趟只会点两个地方 ----
    def _shot(self) -> np.ndarray:
        self.stop.check()
        t0 = time.perf_counter()
        img = self.dev.screenshot()
        self.shot_ms += (time.perf_counter() - t0) * 1000.0
        self.shots += 1
        self.log.keep(img)
        return img

    def _tap(self, box: tuple[float, float, float, float], label: str) -> None:
        if box not in (FIRST_CARD, NEXT_BOX):
            raise Halt("扫描只许点列表里的第一张卡和右边的 ▶")
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        rec = self.human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label, card=box == FIRST_CARD)
        self.out.taps += 1
        held = getattr(rec, "held_ms", None)
        self.log.event("tap", label=label, box=list(box), **({"held_ms": round(held, 1)} if isinstance(held, (int, float)) else {}))

    def _tap_any(self, box: tuple[float, float, float, float], label: str, *, card: bool = False) -> None:
        """页签、对话框里的字：位置是 scanpages 读到字以后给的（它只许点那几样），这里只管点。"""
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        self.human.tap((box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy), label, card=card)
        self.out.taps += 1
        self.log.event("tap", label=label, box=[round(v) for v in box])

    def _swipe(self, a: tuple[float, float], b: tuple[float, float], label: str, steady: bool = False) -> None:
        """steady：拖到头按住一会儿再抬手，画面不会被“甩”出去接着滑（要量挪了多少的那几种拖动用：特别装备列表、属性技能树）。"""
        w, h = self.dev.size
        sx, sy = w / NORM_W, h / NORM_H
        self.human.wait(self.human.react_delay())
        self.human.swipe((a[0] * sx, a[1] * sy), (b[0] * sx, b[1] * sy), duration=0.45, hold_end=0.35 if steady else None)
        self.out.taps += 1
        self.log.event("swipe", label=label, start=list(a), end=list(b))

    def _title(self, img: np.ndarray) -> str:
        for _how, text in ocr.label_reads(img, TITLE_BOX, ink=None):
            if "览" in text or "强化" in text:
                return text
        return ""

    def _halt(self, img: np.ndarray, why: str) -> None:
        self.log.shot(img, "scan_stop", png=True)
        raise Halt(why)

    def _read(self, img: np.ndarray, norm: np.ndarray, extent: tuple[int, int]) -> tuple[str, dict | None]:
        """横条上的本名（读不出来是空串）和左下角的头像。"""
        box = (extent[0] + 6, BANNER_Y[0], extent[1] - extent[0] - 12, BANNER_Y[1] - BANNER_Y[0])
        got = self.bases.read(img, box, ink="white")
        base = self.bases.units.get(got["unit"], "") if got["unit"] is not None else ""
        self.text = base or got.get("guess", "")
        return base, CD.locate_card(self.book, norm, *ICON)

    # ---- 主流程 ----
    def run(self) -> ScanResult:
        t0 = time.time()
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好，读不了角色名字：" + ocr.why_missing())
        out = self.out
        entered = tapped_first = False
        first = prev = None
        last: tuple[str, np.ndarray] | None = None
        bad = stuck = noname = unread_run = switched = 0
        while True:
            img = self._shot()
            norm = to_norm(img)
            extent = banner_extent(norm)
            if extent is None:                   # 不是「角色强化」页（或者被什么盖住了）：只有还没进去、而且在列表上，才点第一张卡
                title = self._title(img)
                if "览" in title and not entered and not tapped_first:
                    self.log.say("  现在是：角色一览。点第一张卡进去。")
                    self._tap(FIRST_CARD, "列表里的第一张角色卡")
                    out.from_list = True
                    self.stop.sleep(1.2)
                    tapped_first, bad = True, 0
                    continue
                if (entered or "强化" in title) and self.full and switched < 2 and R.which_tab(R.clean(ocr.read_items(blank_unused(norm)))) in ("star", "ue"):
                    # 有两种页面上没有名字横条：能开六星的角色的才能开花页（那里是三个记忆碎片的格子）、专用装备页（那里是专武的图标）。
                    # 换到「装备」页签（一定有横条）再认人
                    self._tap_any(R.TAB_BOX["equip"], "页签「装备」（这一页没有名字横条，换一页认人）")
                    switched += 1
                    self.stop.sleep(0.7)
                    continue
                bad += 1
                if bad <= 6:
                    self.stop.sleep(0.5)
                    continue
                where = "读到一半回到了角色列表" if ("览" in title and entered) else "名字的横条找不到了：不是「角色强化」页，或者有东西盖在上面"
                self._halt(img, f"{where}，停下。请把游戏停在「角色」列表或者某个角色的强化页再来")
            entered, switched = True, 0
            base, icon = self._read(img, norm, extent)
            if icon is None or icon["fp"] is None:
                bad += 1
                if bad <= 4:
                    self.stop.sleep(0.4)
                    continue
                self._halt(img, "「角色强化」页上左下角的头像没找到，停下（画面已记录到截图日志缓存）")
            fp = icon["fp"]
            if not base and noname < 3:          # 名字没读出来：多半是换角色的过渡还没完，等一下再读几次
                noname += 1
                last = None
                self.stop.sleep(0.35)
                continue
            if last is None or last[0] != base or CD.same_card(last[1], fp) < SAME_FACE:      # 同一个名字、同一张头像连着读到两次才算数
                last = (base, fp)
                self.stop.sleep(0.25)
                continue
            bad = noname = 0
            if prev is not None and CD.same_card(prev, fp) >= SAME_FACE:        # ▶ 点了但还是这个角色
                stuck += 1
                if stuck >= 3:
                    self.log.say("  点了几次 ▶ 都还是同一个角色：名单只有这些，结束。")
                    out.done = True
                    break
            else:
                stuck = 0
                if first is not None and CD.same_card(first, fp) >= SAME_FACE:
                    self.log.say("  又回到了第一个角色：全部读完。")
                    out.done = out.wrapped = True
                    break
                unread_run = self._note(img, base, icon, unread_run)
                if first is None:
                    first = fp
                if len(out.seen) >= self.max_chars:
                    self.log.say(f"  已经读了 {len(out.seen)} 个，到上限了，结束。")
                    break
            prev = fp
            self._tap(NEXT_BOX, "▶ 下一个角色")
            last = None
            self.stop.sleep(0.6)
        self.faces.save()
        if out.done and self.account:
            self.log.say("  角色读完了，再看账号的「公主骑士强化」（只翻页签、看强化详情，不点任何强化）。")
            out.knight = self.pages.knight()
            self.log.event("scan_knight", read=out.knight)
            out.alpha = self.read_alpha()
        out.seconds = round(time.time() - t0, 1)
        self.log.event("scan_done", done=out.done, count=len(out.seen), unknown=len(out.unknown), taps=out.taps, seconds=out.seconds)
        return out

    def read_ex5(self) -> dict[str, Any] | None:
        """再去「主菜单 → 道具 → 特别装备」读仓库里全部 ★5 特别装备（2026-12-04 用户定：只读仓库里的 ★5，角色身上装着的也在仓库里）。"""
        if self.gd is None:
            return None
        self.log.say("  再去「道具 → 特别装备」读仓库里全部 ★5 特别装备（筛成只看 ★5，一件一件点开看名字和副属性；"
                     "分解、卸下、强化、上限解锁、装备、一键分解、锁都不碰）。")
        res = self.pages.ex5(self.gd)
        items = res["items"]
        ok = [x for x in items if x.id is not None]
        bad = [x for x in items if x.id is None]
        self.log.say(f"  特别装备：点开了 {len(items)} 件，认出 {len(ok)} 件 ★5"
                     + (f"，{len(bad)} 件名字对不上（{'、'.join(x.name or '？' for x in bad[:5])}）" if bad else "")
                     + (f"；{res['why']}" if res["why"] else "") + "。")
        self.log.event("scan_ex5", read=len(items), ok=len(ok), bad=len(bad), why=res["why"], rows=res.get("rows"))
        return res

    def run_ex5(self) -> ScanResult:
        """只读仓库里的 ★5 特别装备（游戏停在底下有导航栏的页面）。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好：" + ocr.why_missing())
        t0 = time.time()
        self.out.ex5 = self.read_ex5()
        self.out.seconds = round(time.time() - t0, 1)
        return self.out

    def read_alpha(self) -> Any:
        """再去黎明界看「阿尔法强化」（只拖图、看滚动条和节点的颜色，不点节点和「批量解锁」）。"""
        self.log.say("  再去黎明界看「阿尔法强化」解锁了哪些节点（只拖图看颜色，节点和「批量解锁」都不点）。")
        if self.gd and self.gd.enhance_nodes and set(self.gd.enhance_nodes) != set(AL.LAYOUT):
            res = AL.AlphaRead(None, "当前版本的阿尔法强化节点与识屏布局不一致")
        else:
            res = self.pages.alpha()
        self.log.event("scan_alpha", **AL.summary(res))
        if res.nodes is None:
            self.log.say(f"  阿尔法强化没读出来：{res.why}。沿用上一份。")
        else:
            self.log.say(f"  阿尔法强化：读到 {len(res.nodes)}/{len(AL.LAYOUT)} 个节点解锁了。")
        return res

    def run_alpha(self) -> ScanResult:
        """只读阿尔法强化（游戏停在底下有导航栏的页面，或者已经在迷宫首页 / 阿尔法强化页）。试这一段的时候用。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好：" + ocr.why_missing())
        t0 = time.time()
        self.out.alpha = self.read_alpha()
        self.out.seconds = round(time.time() - t0, 1)
        return self.out

    def run_account(self) -> ScanResult:
        """读取公主骑士强化。可以从有底栏的页面或公主骑士强化页面开始。"""
        if not ocr.available():
            raise Halt("这台电脑上读字的组件没装好：" + ocr.why_missing())
        t0 = time.time()
        self.out.knight = self.pages.knight()
        self.out.seconds = round(time.time() - t0, 1)
        self.log.event("scan_knight", read=self.out.knight)
        return self.out

    def run_enhancements(self, scan_alpha: bool = True) -> ScanResult:
        t0 = time.time()
        out = self.run_account()
        if scan_alpha:
            out.alpha = self.read_alpha()
        out.seconds = round(time.time() - t0, 1)
        return out

    def _note(self, img: np.ndarray, base: str, icon: dict, unread_run: int) -> int:
        """记下这一页的角色。返回连续认不出来的个数。"""
        out = self.out
        uid, how = identify(self.units, self.faces, base, icon["fp"], icon["role"], icon["attr"])
        s = Seen(uid, self.text, how, read_number(img, LEVEL_BOX, "level"), read_number(img, RANK_BOX, "rank"), read_number(img, LOVE_BOX, "love"))
        t0, looks0, ocr0, shots0, shot0 = time.perf_counter(), self.pages.looks, self.pages.ocr_ms, self.shots, self.shot_ms
        old = self.cache.get(uid) if uid is not None else None
        if old is not None and not read_whole(old, self.units[uid]):
            old = None                           # 上一次这个角色有哪一项没读出来：这一次重翻一遍，不沿用
        if self.full and old is not None:        # 上一次停下之前读过这个角色的页签了：不重翻，沿用
            for key in DETAIL_KEYS:
                if old.get(key) is not None:
                    setattr(s, key, old[key])
            s.missed = ["页签沿用上一次读的"]
        elif self.full:
            uid, how = self._details(s, uid, how)
            if uid is not None and self.on_unit is not None and not s.missed:
                self.on_unit(s)
        out.seen.append(s)
        n = len(out.seen)
        if uid is not None:
            if how != "头像":                    # 靠名字认出来的：把这张头像记进头像库，黎明界里就认得了
                self.faces.learn(uid, icon["fp"], icon["role"], icon["attr"])
            name = self.units[uid].name
            more = ""
            if self.full:
                q = lambda v: "？" if v is None else v      # noqa: E731
                eq = "".join("·" if e is None else str(e) for e in s.equip) if s.equip else "？"
                sk = "/".join(str(s.skills.get(k, "？")) for k in ("UB", "技能1", "技能2", "EX"))
                tail = "" if not s.missed else "　（页签沿用上一次读的）" if old is not None else f"　（没读成：{'、'.join(s.missed)}）"
                ue = f"{q(s.ue1)}" + ("" if s.ue2 is None else f"+{'无' if s.ue2 < 0 else s.ue2}")
                more = f"　★{q(s.rarity)}　专武 {ue}　技能 {sk}　装备 {eq}{tail}"
            self.log.say(f"  [{n:3d}] {name}　等级 {s.level or '？'}　品级 {s.rank or '？'}　好感 {'？' if s.love is None else s.love}{more}")
            unread_run = 0
        else:
            self.log.say(f"  [{n:3d}] 没认出来：{how}")
            unread_run += 1
            if len(out.unknown) <= 5:
                self.log.shot(img, f"scan_unknown_{n}", png=True)
            if unread_run >= UNREAD_RUN:
                self._halt(img, f"连续 {UNREAD_RUN} 个角色都没认出来，不像是个别的问题，停下")
        self.log.event("scan_unit", n=n, unit=uid, how=how, text=s.text, level=s.level, rank=s.rank, love=s.love,
                       role=icon["role"], attr=icon["attr"], power=s.power, rarity=s.rarity, ue1=s.ue1, ue2=s.ue2, skills=s.skills, equip=s.equip,
                       missed=s.missed,
                       # 读页签这一段用了多久、整页读字几次共多少毫秒、截图几张共多少毫秒（查哪台电脑慢在哪）
                       secs=round(time.perf_counter() - t0, 2), looks=self.pages.looks - looks0, ocr_ms=round(self.pages.ocr_ms - ocr0),
                       shots=self.shots - shots0, shot_ms=round(self.shot_ms - shot0))
        return unread_run

    def _details(self, s: Seen, uid: int | None, how: str) -> tuple[int | None, str]:
        """把这个角色的四个页签读一遍，记到 s 上。才能开花页上写着带版本的全名：读到了就按全名认人（比头像准）。"""
        d = self.pages.unit()
        h = d.get("header") or {}
        for key in ("level", "rank", "love"):
            lo, hi = LIMITS[key]
            v = h.get(key)
            if getattr(s, key) is None and v is not None and lo <= v <= hi:
                setattr(s, key, v)
        s.power, s.missed = h.get("power"), [R.TABS[t] for t in d.get("missed", [])]
        full = self.by_name.get(norm_text(d.get("name") or ""))
        if full is not None and full != uid:
            uid, how = full, "全名"
            s.uid, s.how = uid, how
        unit = self.units.get(uid) if uid is not None else None
        if "stars" in d:                         # 数得出星星就按数的；数不出来、但写着「已开花至最高」的按这个角色的上限
            top = 6 if (unit is not None and unit.six) else 5
            s.rarity = d["stars"] if 1 <= d["stars"] <= 6 else (top if d.get("max") else None)
        ue = d.get("ue")
        if ue is not None:
            s.ue1 = ue["level"] if ue["level"] is not None and 0 <= ue["level"] <= 400 else (0 if ue["none"] else None)
        if d.get("ue2") is not None:
            s.ue2 = d["ue2"]
        elif unit is not None and unit.ue2 and s.ue1 is not None:
            s.ue2 = -1                           # 游戏资料里这个角色有专武 2，可页面上只有一个图标：还没做出来，记成没有
        s.skills = {k: v for k, v in (d.get("skills") or {}).items() if 1 <= v <= 400}
        s.equip = d.get("equip")
        self._samples(s, unit, d)
        return uid, how

    def _samples(self, s: Seen, unit: Unit | None, d: dict[str, Any]) -> None:
        """留样本：头两个角色的四个页签各留一张；以后碰到还没有样本的情况（有专武 2 的角色、没开花到顶的、技能没读全的、
        有没穿的装备格）各留两张。画面和当时读到的字都存，下一版照着它们把没做的几项补上。"""
        why = []
        if len(self.out.seen) < 2:
            why = [("first", t) for t in ("star", "ue", "skill", "equip")]
        if unit is not None and unit.ue2:
            why.append(("ue2", "ue"))
        if "stars" in d and not d.get("max"):
            why.append(("notmax", "star"))
        if d.get("ue") is not None and d["ue"]["level"] is None:
            why.append(("noue", "ue"))
        if len(s.skills) < 4:
            why.append(("skills", "skill"))
        if s.equip and any(e is None for e in (s.equip[1], s.equip[3], s.equip[5])):
            why.append(("bare", "equip"))
        for tag, tab in why:
            view = self.pages.views.get(tab)
            if view is None or self.sampled.get(tag, 0) >= (8 if tag == "first" else 2):
                continue
            self.sampled[tag] = self.sampled.get(tag, 0) + 1
            name = self.log.shot(view[0], f"scan_sample_{tag}_{tab}", png=True)
            self.log.event("scan_sample", why=tag, tab=tab, unit=s.uid, shot=name, items=[[t, list(b)] for t, b, _sc in view[1]])


def read_whole(old: dict[str, Any], unit: Unit) -> bool:
    """续扫时上一次读到的这个角色能不能直接沿用：星级、专武、四个技能、装备都读出来了才算（有专武 2 的角色还要读到专武 2）。
    有一项是空的就重翻一遍——多花十秒，比把没读到的当成读到了强。"""
    if any(old.get(k) is None for k in ("rarity", "ue1", "equip")) or len(old.get("skills") or {}) < 4:
        return False
    return not unit.ue2 or old.get("ue2") is not None

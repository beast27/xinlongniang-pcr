"""从「我的队伍编组」读持有角色，退出时丢弃临时编组。"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

from longniang_pcr.account.scan import Scan, ScanResult, Seen, TITLE_BOX
from longniang_pcr.ops import ocr
from longniang_pcr.ops.names import norm_text
from longniang_pcr.ops.runner import Halt
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.ops.vision import cards as CD
from longniang_pcr.ops.vision.pages import find_title_bar, mask_distance, title_mask, to_norm

MY_TEAMS = (1131, 16, 120, 42)
EDIT_BUTTONS = ((1121, 245, 80, 53), (1121, 402, 80, 53))
CANCEL = (798, 576, 189, 53)
FILTER = (950, 102, 93, 29)
DIALOG_TITLE = (486, 37, 308, 37)
ROW_STEP = 147
ROW_RANGE = (195, 432)     # 指纹和右下角图标都露在名单中，上沿可裁掉卡片的少量边框
DRAG_X, DRAG_Y, DRAG_STEP = 635, 400, 80
MAX_SCROLLS = 130
MIN_FACE_SCORE = 0.88
MIN_FACE_GAP = 0.04
MIN_REVIEW_SCORE = 0.72


@dataclass
class Row:
    y: int
    cards: dict[int, CD.Card]


@dataclass
class PortraitMatch:
    uid: int | None
    candidate: int | None
    column: int
    score: float
    image: np.ndarray


def read_rows(book, norm: np.ndarray) -> list[Row]:
    """按属性图标对齐卡片；图标读不清但有头像的位置也计入，交给日志报告。"""
    gray = cv2.cvtColor(norm, cv2.COLOR_BGR2GRAY)
    rows = []
    for cy in CD.icon_rows(book, norm, boss=False):
        if not ROW_RANGE[0] <= cy <= ROW_RANGE[1]:
            continue
        cards, anchored = {}, 0
        for col in range(CD.COLS):
            cx = CD.PICK_X0 + CD.PICK_DX * col
            if float(gray[cy - 34:cy + 27, cx - 37:cx + 24].std()) < 12:
                continue
            match = CD.locate_card(book, norm, cx, cy, 1.0, slack=7)
            if match is None:
                cards[col] = CD.Card(cx, cy, fp=CD.fingerprint(norm, cx, cy))
                continue
            anchored += 1
            cards[col] = CD.Card(round(match["cx"]), round(match["cy"]), match["role"], match["attr"],
                                 fp=match["fp"])
        if anchored and anchored * 2 >= len(cards):
            rows.append(Row(cy, cards))
    return rows


def same_row(a: Row, b: Row) -> bool:
    """滚动的重叠行按原图确认，包含头像库不认识的角色。"""
    if a.cards.keys() != b.cards.keys():
        return False
    scores = [CD.same_card(card.fp, b.cards[col].fp) for col, card in a.cards.items()]
    return min(scores) >= 0.72 and sum(scores) / len(scores) >= 0.88


def scroll_thumb(norm: np.ndarray) -> tuple[int, int] | None:
    """名单右边细轨道上的蓝色滑块。返回上下沿的 y。"""
    strip = norm[155:491, 1217:1230].astype(np.int16)
    blue = (strip[:, :, 0] > 145) & (strip[:, :, 0] - strip[:, :, 2] > 45)
    ys = np.flatnonzero(blue.sum(axis=1) >= 4)
    if len(ys) >= 7 and ys[-1] - ys[0] <= len(ys) + 4:
        return int(ys[0]) + 155, int(ys[-1]) + 155
    return None


def has_label(norm: np.ndarray, box: tuple[int, int, int, int], word: str,
              *, white: bool = False, prefix: bool = False) -> bool:
    for _method, found in ocr.label_reads(norm, box, ink="white" if white else None):
        value = norm_text(found)
        if value == word or (prefix and value.startswith(word)):
            return True
    return False


def blue_button(norm: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    x, y, w, h = box
    p = norm[y:y + h, x:x + w].astype(np.int16)
    return float(((p[:, :, 0] > 150) & (p[:, :, 0] - p[:, :, 2] > 55)).mean()) >= 0.40


class RosterScan(Scan):
    def run(self) -> ScanResult:
        started = time.monotonic()
        if not ocr.available():
            raise Halt("读字组件不可用，无法确认编组和取消按钮：" + ocr.why_missing())
        norm, title = self._enter_editor()
        try:
            if CD.active_tab(norm) != "all" or not has_label(norm, FILTER, "全部"):
                raise Halt("「我的队伍编组」的属性或右上筛选未处于「全部」，请先在游戏中切回「全部」")
            norm = self._clear_members(norm, title)
            self.out.done, matches = self._read_roster(norm, title)
        except Stopped:
            self.log.say("  请点击「我的队伍编组」下方的「取消」，丢弃临时编组。")
            raise
        except Exception:
            try:
                self._cancel_editor(title)
            except Exception as error:
                self.log.say(f"  未能自动取消编组：{error}。如果仍在编组界面，请手动点击「取消」。")
            raise
        else:
            self._cancel_editor(title)
        self._report_matches(matches)
        self.out.seconds = round(time.monotonic() - started, 1)
        self.log.event("scan_done", done=self.out.done, count=len(self.out.seen),
                       unknown=len(self.out.unknown), taps=self.out.taps, seconds=self.out.seconds)
        return self.out

    def _wait_dialog(self, name: str) -> tuple[np.ndarray, np.ndarray]:
        for _ in range(4):
            self.stop.sleep(0.35)
            norm = to_norm(self._shot())
            y = find_title_bar(norm)
            if y is not None and 28 <= y <= 44 and has_label(norm, DIALOG_TITLE, name, white=True):
                return norm, title_mask(norm, y)
        self._halt(norm, f"没确认到「{name}」")

    def _enter_editor(self) -> tuple[np.ndarray, np.ndarray]:
        norm = to_norm(self._shot())
        if (find_title_bar(norm) is not None or not has_label(norm, TITLE_BOX, "角色一览")
                or not has_label(norm, MY_TEAMS, "我的队", prefix=True)):
            self._halt(norm, "请把游戏停在有「我的队伍」按钮的「角色一览」")
        self._tap_any(MY_TEAMS, "打开「我的队伍」")
        norm, _ = self._wait_dialog("我的队伍一览")
        for button in EDIT_BUTTONS:
            if blue_button(norm, button) and has_label(norm, button, "编组", white=True):
                self._tap_any(button, "打开蓝色「编组」")
                return self._wait_dialog("我的队伍编组")
        self._halt(norm, "右侧没找到可确认的蓝色「编组」按钮")

    def _editor(self, title: np.ndarray) -> np.ndarray:
        norm = to_norm(self._shot())
        y = find_title_bar(norm)
        if y is None or not 28 <= y <= 44:
            self._halt(norm, "「我的队伍编组」画面发生了变化")
        current = title_mask(norm, y)
        if mask_distance(current, title) > 0.008:
            if not has_label(norm, DIALOG_TITLE, "我的队伍编组", white=True):
                self._halt(norm, "「我的队伍编组」画面发生了变化")
            title[:] = current
        return norm

    def _clear_members(self, norm: np.ndarray, title: np.ndarray) -> np.ndarray:
        members = [c for c in CD.member_cards(self.book, norm) if c is not None]
        original = len(members)
        while members:
            self._tap_any(members[-1].tap_box, "取消选中底栏头像", card=True)
            for _ in range(4):
                self.stop.sleep(0.22)
                norm = self._editor(title)
                remaining = [c for c in CD.member_cards(self.book, norm) if c is not None]
                if len(remaining) == len(members) - 1:
                    break
            else:
                self._halt(norm, "底栏仍有选中的角色，暂时无法开始扫描")
            members = remaining
        self.log.event("scan_members_cleared", count=original)
        self.log.say(f"  已取消选中底栏的 {original} 名角色，开始看头像。")
        return norm

    def _cancel_editor(self, title: np.ndarray) -> None:
        norm = self._editor(title)
        if blue_button(norm, CANCEL) or not has_label(norm, CANCEL, "取消"):
            self._halt(norm, "没确认到编组下方的「取消」按钮")
        self._tap_any(CANCEL, "取消编组")
        self._wait_dialog("我的队伍一览")
        self.log.event("scan_editor_cancelled")

    def _scroll_roster(self, title: np.ndarray, distance: int = DRAG_STEP) -> np.ndarray:
        self._swipe((DRAG_X, DRAG_Y), (DRAG_X, DRAG_Y - distance), "滚动角色名单", steady=True)
        self.stop.sleep(0.18)
        return self._editor(title)

    def _collect_matches(self, norm: np.ndarray, rows: list[Row], matches: list[PortraitMatch]) -> None:
        for row in rows:
            for col, card in row.cards.items():
                if len(matches) >= self.max_chars:
                    return
                uid, score = self.faces.identify(card.fp, card.role, card.attr, min_gap=MIN_FACE_GAP)
                uid = uid if card.attr and uid in self.units and score >= MIN_FACE_SCORE else None
                candidate = uid
                if uid is None and score >= MIN_REVIEW_SCORE:
                    closest, _, _ = self.faces.best(card.fp)
                    candidate = closest if closest in self.units else None
                x, y = card.cx, card.cy
                portrait = norm[max(154, y - 64):min(495, y + 64), x - 65:x + 65].copy()
                matches.append(PortraitMatch(uid, candidate, col + 1, score, portrait))

    def _read_roster(self, norm: np.ndarray, title: np.ndarray) -> tuple[bool, list[PortraitMatch]]:
        # 对话框可能记住上次的滚动位置，先用名单本身回到顶部。
        for _ in range(45):
            thumb = scroll_thumb(norm)
            if thumb is None or thumb[0] <= 172:
                break
            norm = self._scroll_roster(title, -212)
        else:
            self._halt(norm, "无法回到角色名单顶部")
        previous = read_rows(self.book, norm)
        if not previous or abs(previous[0].y - 226) > 8:
            self._halt(norm, "没有确认到角色名单的第一行")
        had_scrollbar = thumb is not None
        row_sizes = [len(row.cards) for row in previous]
        matches: list[PortraitMatch] = []
        self._collect_matches(norm, previous, matches)
        stalls = 0
        for _ in range(MAX_SCROLLS):
            if len(matches) >= self.max_chars:
                break
            norm = self._scroll_roster(title)
            rows = read_rows(self.book, norm)
            thumb = scroll_thumb(norm)
            self.log.event("scan_roster_view", rows=[(r.y, len(r.cards)) for r in rows], thumb=thumb)
            overlap = next((n for n in range(min(len(previous), len(rows)), 0, -1)
                            if all(same_row(a, b) for a, b in zip(previous[-n:], rows[:n]))), 0)
            if not overlap or any(abs(b.y - a.y - ROW_STEP) > 8 for a, b in zip(rows, rows[1:])):
                self.log.shot(norm, "roster_gap", png=True)
                self.log.say("  未能确认两屏之间的名单连续，只补登记已确认的角色。")
                break
            new_rows = rows[overlap:]
            before = len(matches)
            self._collect_matches(norm, new_rows, matches)
            row_sizes.extend(len(row.cards) for row in new_rows)
            if len(matches) // 32 > before // 32:
                self.log.say(f"  已检查 {len(matches)} 张头像。")
            stationary = (len(previous) == len(rows) == overlap
                          and abs(previous[-1].y - rows[-1].y) <= 2)
            stalls = stalls + 1 if stationary else 0
            previous = rows
            if stalls >= 2:
                at_bottom = thumb[1] >= 471 if thumb is not None else not had_scrollbar and len(row_sizes) <= 2
                if at_bottom and all(n == CD.COLS for n in row_sizes[:-1]):
                    return True, matches
                self.log.say("  角色名单停止滚动，未能确认已完整覆盖名单。")
                break
        return False, matches

    def _report_matches(self, matches: list[PortraitMatch]) -> None:
        counts = Counter(match.uid for match in matches if match.uid is not None)
        for n, match in enumerate(matches, 1):
            duplicate = counts[match.uid] > 1
            uid = None if duplicate else match.uid
            if uid is not None:
                seen = Seen(uid, self.units[uid].name, "头像")
                self.log.say(f"  [{n:3d}] 持有：{seen.text}", detail=True)
            else:
                seen = Seen(None, f"名单第 {n} 张（第 {match.column} 列）", "头像匹配重复" if duplicate else "头像未确认")
                shot = self.log.manual_review_shot(match.image, f"roster_review_{n:03d}") if hasattr(self.log, "manual_review_shot") else self.log.shot(match.image, f"roster_review_{n:03d}", png=True)
                candidate = self.units[match.candidate].name if match.candidate is not None else ""
                hint = f"，候选「{candidate}」（相似度 {match.score:.0%}）" if candidate else "，无可靠候选"
                self.log.say(f"  待确认：{seen.text}，{seen.how}{hint}。" + (f"头像见 shots/{shot}。" if shot else "头像截图未能保存。"))
                self.log.event("scan_review", n=n, column=match.column, reason=seen.how, shot=shot,
                               candidate=match.candidate, score=round(match.score, 3))
            self.out.seen.append(seen)
            self.log.event("scan_unit", n=n, unit=uid, how=seen.how, text=seen.text,
                           score=round(match.score, 3), column=match.column)

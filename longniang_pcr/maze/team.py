"""子流程：编队换人。「队伍编组」对话框里读名单、问判断模块、点卡，一件事一个函数。

派谁上场只有一条路：问判断模块。名单上认不出的卡不上场；判断模块给几个人就上几个人。
首领战有三个队伍页签：判断模块一次给出编几队、怎么分、谁先上，多出来的页签留空。
按编组顺序时可预测角色位置；不改玩家排序，点卡始终核对画面身份。
"""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from longniang_pcr import paths
from longniang_pcr.judge import NormalTeamTimeout
from longniang_pcr.ops.layout import BOX, IME_OK, LIST_DRAG, LIST_STEP, LIST_TOP, ROW_STEP
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.ui import console
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import BEAT, halt, names, tap_key, tap_wait, took
from longniang_pcr.maze.eyes import ListCard, TeamScreen
from longniang_pcr.maze.loop import Ctx, Page
from longniang_pcr.maze import exset as EXS
from longniang_pcr.ops import ocr
from longniang_pcr.ops.vision.pages import to_norm
from longniang_pcr.ops.vision.cards import PICK_X0, PICK_DX

ATTR_TABS = ["fire", "water", "wind", "light", "dark"]
TAB_CN = {"all": "全部", "fire": "火", "water": "水", "wind": "风", "light": "光", "dark": "暗"}
COLS = 8                    # 名单一行几张卡
MAX_LIST_SCROLL = 10        # 一个页签最多往下翻几次
MAX_SCROLLS = 80            # 一次编队里名单一共最多翻这么多次
MAX_TAB_TAPS = 30
MAX_CLEARS = 8
MAX_SEEK = 14               # 为了找一张卡最多翻这么多次
MEMBER_RETRY_AFTER = 2.55    # 旧最短等待：初停 0.35 + 3 次复查停 0.4 + 4 次页面判稳 0.25
CHECK_WAITS = 3             # 点了卡以后对勾要半秒左右才变：最多等这么多轮，再补点一次，还不变才停
MAX_REOPENS = 2             # 重进两次仍失败：保留当前局并写事故记录
SORT_TAPS = 3
IME_TAPS = 2
EMPTY_WAITS = 3
WIPE_WAITS = 6              # 翻队伍页签：点了以后最多等这么多眼
KEEP_LOOKS = 2              # 普通战斗不换队时，给五人队的成员栏留出渲染时间


@dataclass
class Edit:
    """一次编队做到哪了（一个队伍页签一份）。"""
    boss_tab: int
    phase: str = "clear"                         # clear 清空成员栏 → scan 看名单 → apply 点卡 → done
    tabs: list[str] | None = None                # 要看哪几个页签
    ti: int = 0
    pool: list[tuple[str, int, int, int | None]] = field(default_factory=list)   # (页签, 在页签里排第几张, cid, 角色编号)
    selected: set[int] = field(default_factory=set)      # 看名单时已经盖着对勾的卡
    busy: set[int] = field(default_factory=set)          # 已经编进别的队伍的卡
    queue: list[tuple[str, int]] = field(default_factory=list)   # 还要点的：("add" / "drop", cid)
    pending_at: float | None = None
    pending_fast: bool = False
    pending: tuple[str, int] | None = None       # 刚点了一下，等对勾变
    pending_members: int = 0
    pending_source: str = "list"
    retapped: bool = False
    tries: int = 0
    tab_taps: int = 0
    clears: int = 0
    scroll: int = 0                              # 现在这个页签往下翻了几次
    scrolls: int = 0
    seek: int = 0
    seek_at: tuple | None = None
    changed: bool = False                        # 这一队换过人
    equipped: bool = False                       # 换人以后自动装备过了
    full_tabs: set[str] = field(default_factory=set)
    empty_waits: int = 0
    added: int = 0
    keep_checked: bool = False
    keep_scan: bool = False
    keep_looks: int = 0
    targets: dict[str, set[int]] | None = None   # 已有名单时，只找计划上阵和当前在场的角色
    rescan: bool = False                         # 定向找人没认全，在当前编队页重新核对名单
    views_key: tuple[int, bool] | None = None      # 人工操作次数、当前排序状态
    identity_wait: tuple | None = None
    identity_reads: int = 0
    target_rechecks: set[str] = field(default_factory=set)
    roster_review: list[str] | None = None
    roster_reviewed: bool = False
    formation_checked: bool = False
    formation: str | None = None
    rank: dict[str, dict[int, int]] = field(default_factory=dict)
    rank_slid: set[str] = field(default_factory=set)
    formation_member_reviews: int = 0


def _edit(ctx: Ctx, boss_tab: int) -> tuple[Edit, bool]:
    """这一队的编队进度；第二个值：是不是刚新开的（新开时名单上的卡重新编号，调用的人要把画面重新读一遍）。"""
    ed = ctx.services.get("edit")
    if ed is not None and ed.boss_tab == boss_tab:
        return ed, False
    known = ctx.services.get("boss_roster")
    if boss_tab > 1 and known is not None:
        ctx.services["edit"] = Edit(boss_tab, phase="plan", tabs=known.tabs, pool=known.pool,
                                    busy=set(known.busy) if not ctx.services.get("wiped") else set(),
                                    full_tabs=set(known.full_tabs), targets=known.targets,
                                    views_key=known.views_key)
        return ctx.services["edit"], False
    ctx.services.pop("boss_roster", None)
    ctx.eyes.team_reset()
    ed = ctx.services["edit"] = Edit(boss_tab, phase="scan")
    return ed, True


def reset(ctx: Ctx, *, preserve_reopens: bool = False) -> None:
    """离开「队伍编组」后作废本次画面里的卡片编号和选中状态。"""
    ctx.services.pop("edit", None)
    ctx.services.pop("equip_back", None)
    ctx.services.pop("sort", None)
    ctx.services.pop("ime", None)
    ctx.services.pop("wipe", None)
    ctx.services.pop("wiped", None)
    ctx.services.pop("unit_info", None)
    ctx.services.pop("boss_roster", None)
    ctx.services.pop("team_reopen", None)
    ctx.services.pop("team_advance", None)
    ctx.services.pop("final_clear", None)
    if not preserve_reopens:
        ctx.services.pop("team_reopens", None)


# ---------------------------------------------------------------- 队伍编组
def on_team(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    if s.stage < INSIDE:                         # 一开始游戏就停在一局的「队伍编组」上：点「取消」回战斗准备，再从地图接手
        if not ctx.opts.resume:
            halt(ctx, seen, "running_lap", "游戏停在一局进行中的「队伍编组」上，这一次没点「接着打」，不动它，停下")
        tap_key(ctx, seen, "team.cancel", "取消（接着打进行中的一局：先退出编队，回地图接手）")
        return None
    if s.fight is None:
        if s.took_over and not ctx.services.get("resume_checked"):
            ts = ctx.eyes.team(seen.img)
            if ts.ime:
                return _close_ime(ctx, seen)
            if "team_reopen" not in ctx.services:
                ctx.services["team_reopen"] = {"tab": None, "taps": 0, "at": 0.0}
            return _reopen(ctx, seen, ts)
        halt(ctx, seen, "team_without_battle", "到了「队伍编组」，但不知道这是哪一场战斗（前面的步骤没看到），停下")
    ts: TeamScreen = ctx.eyes.team(seen.img)
    ctx.keep_going()                             # 在这一页上要点很多下，原地不动由下面各自的上限管
    if ts.ime:
        return _close_ime(ctx, seen)
    if "team_reopen" in ctx.services:
        return _reopen(ctx, seen, ts)
    try:
        final = s.area == 5 and s.fight.kind == "boss"
        if final and not _clear_final_back_teams(ctx, seen, ts):
            return None
        advancing = ctx.services.get("team_advance")
        if advancing is not None:
            tab, at, _tries = advancing
            if ts.boss_tab != tab:
                if final and ts.boss_tab != tab + 1:
                    raise EditStuck("最终首领编组未切换到预期队伍")
                ctx.log.event("post_tap_confirm", action="team_tab", elapsed_ms=round((time.monotonic() - at) * 1000),
                              tab=ts.boss_tab, confirmed=True)
                ctx.services.pop("team_advance", None)
            elif time.monotonic() - at < TAB_SETTLE:
                _pause_team_recheck(ctx, seen, 0.35)
                return None
        if ctx.services.get("wipe") is not None and ts.boss_tab:
            return _wipe(ctx, seen, ts, ctx.services["wipe"])
        eb = ctx.services.get("equip_back")
        if eb is not None and eb.get("dir") and ts.boss_tab and eb.get("fight") is s.fight:
            return _equip_back(ctx, seen, ts, eb)
        ed, fresh = _edit(ctx, ts.boss_tab)
        if fresh:
            ts = ctx.eyes.team(seen.img)         # 重新取刚重置后的卡片编号
        views_key = (_hands(ctx), ts.sort_other)
        if ed.views_key is not None and ed.views_key != views_key:
            raise EditStuck("手动操作或排序变化，重新核对成员和名单")
        ed.views_key = views_key
        if not ed.keep_checked and not _check_keep(ctx, ts, ed):
            return None
        if (ed.phase == "scan" and ed.tabs is None and not ed.keep_scan and not ed.rescan
                and not ctx.services.get("team_reopens")):
            fast = _formation_scope(ctx, ed) and _read_formation(ctx, seen, ts, ed)
            if ctx.opts.experimental_speed or final or fast:
                _target_scan(ctx, ts, ed, formation=fast)
            if fast and ed.targets is not None and ed.phase == "scan":
                ed.phase = "formation_init"
        n_teams = _teams_wanted(ctx)
        fill = ts.boss_tab == 0 or n_teams is None or ts.boss_tab <= n_teams
        if final and not fill:
            return _finish(ctx, seen, ts, ed, False)
        if ed.phase == "clear" and not _clear_members(ctx, seen, ts, ed, fill):
            return None
        if ed.phase == "formation_init" and not _start_formation(ctx, seen, ts, ed):
            return None
        if ed.phase == "formation" and not _apply_formation(ctx, seen, ts, ed):
            return None
        if ed.phase == "scan" and not _scan(ctx, seen, ts, ed):
            return None
        if ed.phase == "plan":
            return _plan(ctx, seen, ts, ed)
        if ed.phase == "apply" and not _apply(ctx, seen, ts, ed):
            return None
        _finish(ctx, seen, ts, ed, fill)
    except NormalTeamTimeout as error:
        halt(ctx, seen, "team_sim_timeout", str(error))
    except EditStuck as error:
        s.roster_hands = -1
        edit = ctx.services.get("edit")
        if not final and edit is not None and edit.targets is not None and not s.fight.attempt:
            s.fight.teams, s.fight.reserve = [], []
        reopens = ctx.services.get("team_reopens", 0)
        if reopens >= MAX_REOPENS:
            path = _write_incident(ctx, error, seen, ts)
            halt(ctx, seen, "team_retry_exhausted",
                 f"重新进入编组后仍未恢复：{error}。保留当前局" + (f"（事故记录：{path.name}）" if path else ""))
        ctx.services["team_reopens"] = reopens + 1
        if not final and s.fight.kept:
            s.fight.teams, s.fight.kept = [], False
            s.team_now = None
        ctx.services["team_reopen"] = {"tab": None, "taps": 0, "at": 0.0}
        ctx.log.shot(seen.img, "team_retry", png=True)
        ctx.log.event("team_reopen", reason=str(error), tab=ts.boss_tab, retry=reopens + 1, limit=MAX_REOPENS)
        ctx.log.say(f"      编队需要重试：{error}。退出编组重进（{reopens + 1}/{MAX_REOPENS}）。")
        _reopen(ctx, seen, ts)
    return None


class EditStuck(RuntimeError):
    """当前编队无法继续，可以从战斗准备重进一次。"""


def _write_incident(ctx: Ctx, error: Exception, seen: Seen, ts: TeamScreen) -> Path | None:
    """把这次编队卡住的关键信息单独存一份，方便事后核对（写不进就算了，不影响停下）。"""
    try:
        ed = ctx.services.get("edit")
        payload = {
            "when": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": str(error),
            "area": ctx.state.area,
            "col": ctx.state.col,
            "boss_tab": ts.boss_tab,
            "attribute_tab": ts.tab,
            "members": ts.member_units,
            "planned_teams": getattr(ctx.state.fight, "teams", None),
            "phase": getattr(ed, "phase", None),
            "pending": getattr(ed, "pending", None),
            "battle": getattr(ctx.state.fight, "kind", None),
            "attempt": getattr(ctx.state.fight, "attempt", None),
            "reopens": ctx.services.get("team_reopens", 0),
            "pool_cards": len(getattr(ed, "pool", []) or []),
            "target_tabs": sorted((getattr(ed, "targets", None) or {}).keys()),
            "roster": list(ctx.state.roster),
            "borrowed": list(ctx.state.borrowed),
        }
        path = ctx.log.dir / "team_incident.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except (OSError, AttributeError):
        return None


def _reopen(ctx: Ctx, seen: Seen, ts: TeamScreen) -> None:
    retry = ctx.services["team_reopen"]
    if ts.boss_tab == retry["tab"] and time.monotonic() - retry["at"] < 1.8:
        ctx.r.pause(0.4)
        return
    if retry["taps"] >= 5:
        error = EditStuck("编组未能退回战斗准备，保留当前局")
        path = _write_incident(ctx, error, seen, ts)
        halt(ctx, seen, "team_reopen_stuck", str(error) + (f"（事故记录：{path.name}）" if path else ""))
    label = f"返回队伍 {ts.boss_tab - 1}（重新编队）" if ts.boss_tab > 1 else "取消编组（重新编队）"
    ctx.r.tap(seen, BOX["team.cancel"], label)
    retry.update(tab=ts.boss_tab, taps=retry["taps"] + 1, at=time.monotonic())
    ctx.r.pause(BEAT)


def _teams_wanted(ctx: Ctx) -> int | None:
    """首领战这一次要编几队（问过判断模块以后才知道）。"""
    f = ctx.state.fight
    return len(f.teams) if f.teams else None


def _close_ime(ctx: Ctx, seen: Seen) -> None:
    n = ctx.services["ime"] = ctx.services.get("ime", 0) + 1
    ctx.log.shot(seen.img, "team_ime_open", png=True)
    if n > IME_TAPS:
        raise Halt("队伍编组里弹出了输入法，点「确定」也收不起来，停下")
    ctx.log.say("      名单顶上的搜索框被按到了、弹出了输入法。什么都没输入，点「确定」把它收起来。")
    ctx.r.tap(seen, IME_OK, "确定（收起输入法，搜索框是空的）")
    ctx.r.pause(BEAT + 0.5)


def on_sort(ctx: Ctx, seen: Seen) -> None:
    """「分类」对话框（排序）：工具不再改排序——找卡看卡片本身、认人看头像，按什么排都认得出（2026-12-05 用户定）。
    它开着（不是工具点开的）就点「取消」关掉，什么都不改；关了好几次还在，停下。"""
    st = ctx.services.setdefault("sort", {"closes": 0})
    st["closes"] = st.get("closes", 0) + 1
    if st["closes"] > SORT_TAPS:
        ctx.log.shot(seen.img, "sort_stuck", png=True)
        raise Halt("「分类」对话框点了几次「取消」都关不掉，停下")
    ctx.keep_going()
    ctx.state.roster_hands = -1
    ctx.services.pop("edit", None)
    ctx.services.pop("boss_roster", None)
    tap_key(ctx, seen, "sort.cancel", "取消（「分类」对话框不是工具要开的：什么都不改，关掉）")


# ---------------------------------------------------------------- 清空成员栏、看名单
@dataclass
class _FinalClear:
    hands: int
    current: int = 1
    dest: int | None = None
    back: bool = False
    done: bool = False
    waits: int = 0
    last_view: tuple | None = None
    empty: set[int] = field(default_factory=set)
    verified: set[int] = field(default_factory=set)
    verify_view: tuple | None = None
    verify_waits: int = 0
    clears: dict[int, int] = field(default_factory=dict)
    pending: tuple | None = None
    singles: dict[int, int] = field(default_factory=dict)
    series: dict[int, int] = field(default_factory=dict)
    series_before: tuple[int | None, ...] | None = None
    series_clean: bool = True
    series_disabled: set[int] = field(default_factory=set)
    started: float = field(default_factory=time.monotonic)



def _clear_series_units(ts: TeamScreen) -> tuple[int | None, ...] | None:
    """只在成员占位连续靠右时连点最右槽。下全队不要求认出名字。"""
    if len(ts.members) != 5 or len(ts.member_units) != 5:
        return None
    occupied = [i for i, box in enumerate(ts.members) if box is not None]
    if occupied != list(range(5 - len(occupied), 5)):
        return None
    return tuple(ts.member_units[i] for i in occupied)


def _final_clear_view(ts: TeamScreen) -> tuple:
    return ts.boss_tab, tuple(ts.members), tuple(ts.member_units)


def _clear_final_back_teams(ctx: Ctx, seen: Seen, ts: TeamScreen) -> bool:
    """在读名单以前，按 1→2→3→2→1 核对并清空后两队。"""
    flow = ctx.services.get("final_clear")
    if flow is None:
        flow = ctx.services["final_clear"] = _FinalClear(_hands(ctx))
    if flow.hands != _hands(ctx):
        raise EditStuck("手动操作改变了最终首领编组，重新核对")
    if flow.done:
        return True
    snapshot = _final_clear_view(ts)
    expected = flow.dest if flow.dest is not None else flow.current
    if (ts.boss_tab != expected or len(ts.members) != 5 or ts.tab is None
            or flow.last_view != snapshot or snapshot == flow.pending):
        flow.last_view = snapshot
        flow.waits += 1
        if flow.waits > WIPE_WAITS:
            raise EditStuck("最终首领队伍页签或成员栏未稳定")
        ctx.r.pause(0.45)
        return False
    flow.current, flow.dest, flow.waits, flow.pending = ts.boss_tab, None, 0, None
    flow.last_view = None
    tab = flow.current
    if tab > 1:
        there = [i for i, box in enumerate(ts.members) if box is not None]
        units = _clear_series_units(ts)
        if flow.series_before is not None:
            before = flow.series_before
            flow.series_before = None
            progress = (units is not None and len(units) < len(before)
                        and (None in before or set(units) - {None} <= set(before)))
            if not flow.series_clean or not progress:
                flow.series_disabled.add(tab)
            ctx.log.event("final_team_clear_verify", tab=tab, before=len(before), remaining=len(there),
                          progress=progress, fallback=tab in flow.series_disabled)
        if there:
            if flow.back:
                raise EditStuck(f"队伍 {tab} 清空后又出现成员")
            slot = there[-1]
            label = f"最终首领：清空队伍 {tab} 的成员槽 {slot + 1}"
            # 每队最多两组：一次批量下人，有明确进展才允许补一组。否则回到原逐次确认。
            if (units is not None and len(units) >= 2 and not ctx.r.step_mode
                    and callable(getattr(type(ctx.r), "tap_card_series", None))
                    and tab not in flow.series_disabled and flow.series.get(tab, 0) < 2):
                def still_same(frame: Seen) -> bool:
                    screen = ctx.eyes.team(frame.img)
                    return (not screen.ime and screen.tab == ts.tab and _final_clear_view(screen) == snapshot)

                sent, clean = ctx.r.tap_card_series(seen, ts.members[slot], len(units), label, still_same)
                flow.series[tab] = flow.series.get(tab, 0) + 1
                flow.series_before, flow.series_clean = units, clean
                flow.clears[tab] = flow.clears.get(tab, 0) + sent
                ctx.r.pause(BEAT)
                return False
            flow.singles[tab] = flow.singles.get(tab, 0) + 1
            if flow.singles[tab] > MAX_CLEARS:
                raise EditStuck(f"队伍 {tab} 无法清空")
            flow.clears[tab] = flow.clears.get(tab, 0) + 1
            if ctx.r.tap(seen, ts.members[slot], label, card=True) != "changed":
                flow.pending = snapshot
            ctx.r.pause(BEAT)
            return False
        flow.empty.add(tab)
    if flow.back and tab == 1:
        if flow.empty != {2, 3}:
            raise EditStuck("最终首领后两队未经清空核对")
        flow.done = True
        ctx.services.pop("edit", None)
        ctx.services.pop("boss_roster", None)
        ctx.services["wiped"] = True
        ctx.log.event("final_team_clear", cleared=flow.clears, empty=sorted(flow.empty),
                      series=flow.series, elapsed_ms=round((time.monotonic() - flow.started) * 1000))
        return True    # _edit 会重置视觉卡片编号并重读当前帧。
    flow.back = flow.back or tab == 3
    dest = tab - 1 if flow.back else tab + 1
    button = BOX["team.cancel" if flow.back else "team.start"]
    if ctx.r.tap(seen, button, f"队伍{dest}（最终首领：核对后两队）") != "changed":
        flow.dest = dest
    ctx.r.pause(BEAT + 0.3)
    return False


def _wipe(ctx: Ctx, seen: Seen, ts: TeamScreen, w: dict) -> None:
    """首领战：把 origin 后面的队伍一队一队清空（往后翻用右下角的「队伍 N」，清完用它左边那个「队伍 N-1」翻回来），
    回到 origin 那一队以后从头编。只在队伍页签 2、3 上点左边那个按钮——队伍 1 上同一个位置是「取消」。"""
    k = w["origin"]
    if not w["back"]:
        if ts.boss_tab <= k:                     # 刚点了「队伍 k+1」，画面还没翻过去
            w["waits"] += 1
            if w["waits"] > WIPE_WAITS:
                raise EditStuck("多次点击下一队后页签仍未切换")
            ctx.r.pause(0.5)
            return
        w["waits"] = 0
        there = [i for i, m in enumerate(ts.members) if m is not None]
        if there:
            w["clears"] += 1
            if w["clears"] > 3 * MAX_CLEARS:
                raise EditStuck("为下一队调配时，成员多次点击后仍未下场")
            ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（队伍 {ts.boss_tab} 先清空：前面的队伍要用这里的人）", card=True)
            ctx.r.pause(BEAT)
            return
        if ts.boss_tab < 3:
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ts.boss_tab + 1}（接着清空后面的队伍）")
            ctx.r.pause(BEAT + 0.3)
            return
        w["back"] = True
    if ts.boss_tab > k:
        w["waits"] += 1
        if w["waits"] > 2 * WIPE_WAITS:
            raise EditStuck("后面的队伍清空后，无法回到前一队")
        if ts.boss_tab >= 2:                     # 左边那个按钮：队伍 2、3 上是「回上一队」，队伍 1 上是「取消」，所以只在 2、3 上点
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{ts.boss_tab - 1}（后面的队伍清空了，回去编队伍 {k}）")
        ctx.r.pause(BEAT + 0.3)
        return
    ctx.services.pop("wipe", None)
    ctx.services["wiped"] = True                 # 这一次编队只清一遍：再碰到点不上来的人就不上了，不来回翻
    ctx.services.pop("edit", None)               # 回来了：卡重新编号、名单重新看（暗着的卡现在亮了，样子变了）
    return


def _clear_members(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> bool:
    """把成员栏里的人都点下去。清完了返回 True。"""
    there = [i for i, m in enumerate(ts.members) if m is not None]
    if there:
        ed.clears += 1
        if ed.clears > MAX_CLEARS:
            raise EditStuck("成员栏的角色多次点击后仍未下场")
        ctx.r.tap(seen, ts.members[there[-1]], f"成员栏第 {there[-1] + 1} 个先下场（{'这一队重新编' if fill else '这一队留空'}）", card=True)
        ed.changed = True
        ctx.r.pause(BEAT)
        return False
    ed.selected.clear()
    ed.phase = "scan" if fill and not ed.pool else ("plan" if fill else "done")
    return True


def _tap_tab(ctx: Ctx, seen: Seen, ed: Edit, name: str) -> None:
    ed.tab_taps += 1
    if ed.tab_taps > MAX_TAB_TAPS:
        raise EditStuck("队伍编组上面的页签多次点击后仍未切换")
    if ctx.r.tap(seen, ctx.eyes.tab_box(name, ed.boss_tab > 0), f"名单页签「{TAB_CN.get(name, name)}」") != "changed":
        ed.scroll = ed.seek = 0                  # 换了页签，名单回到最上面
    ctx.r.pause(BEAT)


def _scroll(ctx: Ctx, seen: Seen, ed: Edit, down: bool, dist: float | None = None) -> None:
    """把名单往下翻（或者往上翻回去）。拖完按住一下再抬手，名单不会被甩出去继续滑。"""
    ed.scrolls += 1
    if ed.scrolls > MAX_SCROLLS:
        raise EditStuck("队伍编组的名单多次翻找后仍未完成")
    boss = ed.boss_tab > 0
    x, y = LIST_DRAG
    step = min(float(dist if dist is not None else LIST_STEP[boss]), y - LIST_TOP[boss])
    a, b = ((x, y), (x, y - step)) if down else ((x, y - step), (x, y))
    if ctx.r.swipe(seen, a, b, f"名单往{'下' if down else '上'}翻", duration=0.55, hold_end=0.25) != "changed":
        ed.scroll += 1 if down else -1
    ctx.r.pause(BEAT + 0.3)


def _read_formation(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    if ed.formation_checked:
        return ed.formation in ("front", "back")
    ed.formation_checked = True
    read = getattr(type(ctx.eyes), "formation_sort", None)
    if not callable(read):
        return False
    view = "boss" if ed.boss_tab else "normal"
    ed.formation = read(ctx.eyes, seen.img, view)
    if ed.formation == "other" and not getattr(ctx.eyes, "formation_sort_tip", False):
        ctx.eyes.formation_sort_tip = True
        ctx.log.say("      当前不是按「编组顺序」显示，照常扫描。改用「编组顺序」可加快找人。")
    if ed.formation is not None:
        ctx.log.event("team_formation_sort", view=view, order=ed.formation,
                      opening=getattr(ctx.state, "opening_formation_sort", None))
    return ed.formation in ("front", "back")


def _rank_by_attribute(roster, units, direction: str) -> dict[str, dict[int, int]]:
    """位置以完整局内名单为准；并列者不指定列，但仍占各自的格。"""
    grouped = {tab: [] for tab in ATTR_TABS}
    for uid in roster:
        unit = units.get(uid)
        talent, width = getattr(unit, "talent", 0), getattr(unit, "search_area_width", 0)
        if not 1 <= talent <= len(ATTR_TABS) or not width:
            return {}
        grouped[ATTR_TABS[talent - 1]].append((width, uid))
    ranks = {}
    for tab, entries in grouped.items():
        counts = Counter(width for width, _ in entries)
        rows = sorted(entries, key=lambda p: p[0], reverse=direction == "back")
        ranks[tab] = {uid: pos for pos, (width, uid) in enumerate(rows) if counts[width] == 1}
    return ranks


def _formation_index(ctx: Ctx, direction: str) -> dict[str, dict[int, int]]:
    gd = getattr(ctx.judge, "gd", None)
    roster = tuple(sorted(ctx.state.roster))
    key = (roster, direction, id(gd))
    cached = ctx.services.get("formation_rank")
    if cached is None or cached[0] != key:
        cached = (key, _rank_by_attribute(roster, getattr(gd, "units", {}), direction))
        ctx.services["formation_rank"] = cached
    return cached[1]


def _complete_members(ts: TeamScreen) -> set[int] | None:
    read = [uid for box, uid in zip(ts.members, ts.member_units) if box is not None and uid is not None]
    return set(read) if len(read) == len(set(read)) == sum(box is not None for box in ts.members) else None


def _formation_scope(ctx: Ctx, ed: Edit) -> bool:
    return not ed.boss_tab or _final_first_page(ctx, ed) or (
        ctx.state.area == 3 and ctx.state.fight.kind == "boss")


def _formation_want(ctx: Ctx, ed: Edit) -> set[int] | None:
    teams = ctx.state.fight.teams
    if not teams or (len(teams) > 1 and not (ed.boss_tab and ctx.state.area == 3)):
        return None
    tab = max(0, ed.boss_tab - 1)
    if tab >= len(teams):
        return None
    wanted = teams[tab]
    if not wanted or len(wanted) != len(set(wanted)):
        return None
    if ed.boss_tab and any(set(wanted) & set(t) for i, t in enumerate(teams) if i != tab):
        return None
    return set(wanted)


def _review_formation_members(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """成员栏暂时不全时只再等一帧；重复或名单外的身份不能当闪动。"""
    read = [u for box, u in zip(ts.members, ts.member_units) if box is not None and u is not None]
    if (ed.formation_member_reviews or len(read) != len(set(read)) or
            not set(read) <= set(ctx.state.roster)):
        return False
    ed.formation_member_reviews = 1
    ctx.log.event("team_formation_path", phase="recheck_members", team_tab=ed.boss_tab)
    _pause_team_recheck(ctx, seen, 0.25)
    return True


def _start_formation(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    roster = ctx.state.roster
    want = _formation_want(ctx, ed)
    if want is None:
        ed.phase = "scan"
        return True
    current = _complete_members(ts)
    if current is None and _review_formation_members(ctx, seen, ts, ed):
        return False
    if current is None or not current <= set(roster):
        ed.phase = "scan"
        return True
    ed.formation_member_reviews = 0
    if current == want:
        ed.phase = "done"
        return True
    ed.rank = _formation_index(ctx, ed.formation)
    add = want - current
    rankable = set().union(*ed.rank.values()) if ed.rank else set()
    if not add <= rankable:
        ed.phase = "scan"
        return True  # 同站位的目标或资料不全：保留原定向扫描。
    ed.phase = "formation"
    ctx.log.event("team_formation_path", phase="start", tab=ed.boss_tab, roster=len(roster),
                  add=len(add), drop=len(current-want))
    return True


def _fast_fallback(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, why: str) -> bool:
    ctx.log.event("team_formation_path", phase="fallback", reason=why, tab=ts.tab,
                  scrolls=len(ed.rank_slid))
    ed.phase, ed.ti, ed.scroll = "scan", 0, 0
    ed.pool.clear()
    ed.selected.clear()
    ed.busy.clear()
    ed.queue.clear()
    ed.rank = {}
    if ts.tab in ATTR_TABS and ed.rank_slid:
        # Previously jumped: restore a top-of-page entry before ordinary scans.
        _tap_tab(ctx, seen, ed, "all")
    return False


def _col(card: ListCard) -> int | None:
    x = card.tap_box[0] + card.tap_box[2] / 2
    col = round((x - PICK_X0) / PICK_DX)
    return col if 0 <= col < COLS and abs(x - (PICK_X0 + col * PICK_DX)) <= 10 else None


def _anchor_rows(cards: list[ListCard], ranks: dict[int, int], boss: bool) -> list[int] | None:
    """屏幕实测列与预测一致，并用屏上相邻行的距离核实滚动位置。"""
    evidence = []
    for card in cards:
        uid = card.unit_read
        if uid not in ranks or card.identity_ambiguous:
            continue
        row, col = divmod(ranks[uid], COLS)
        if _col(card) != col:
            return None
        evidence.append((row, card.cy))
    if evidence:
        row, y = evidence[0]
        if any(abs((cy-y) - (r-row)*ROW_STEP[boss]) > 16 for r, cy in evidence[1:]):
            return None
    return sorted(r for r, _ in evidence)


def _apply_formation(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    if ed.pending is not None and not _check_pending(ctx, seen, ts, ed):
        return False
    read = getattr(type(ctx.eyes), "formation_sort", None)
    if (not callable(read) or read(ctx.eyes, seen.img, "boss" if ed.boss_tab else "normal") != ed.formation):
        return _fast_fallback(ctx, seen, ts, ed, "sort_changed_or_unreadable")
    current = _complete_members(ts)
    if current is None and _review_formation_members(ctx, seen, ts, ed):
        return False
    if current is None or not current <= set(ctx.state.roster):
        return _fast_fallback(ctx, seen, ts, ed, "members_unreadable")
    ed.formation_member_reviews = 0
    want = _formation_want(ctx, ed)
    if want is None:
        return _fast_fallback(ctx, seen, ts, ed, "plan_changed")
    if current == want:
        ed.phase = "done"
        ctx.log.event("team_formation_path", phase="done", team_tab=ed.boss_tab,
                      scrolls=len(ed.rank_slid), tab_taps=ed.tab_taps)
        return True
    drop = current - want
    card = None
    box = None
    if drop:
        act, uid, tab = "drop", min(drop), ts.tab or "all"
        box = _member_box(ts, uid)
        cards = [c for c in ts.cards if c.unit == uid]
        if len(cards) > 1 or box is None:
            return _fast_fallback(ctx, seen, ts, ed, "drop_unclear")
        card = cards[0] if cards else None
        rank = 0
    else:
        act, missing = "add", want - current
        tabs = [tab for tab in ATTR_TABS if missing & ed.rank[tab].keys()]
        if not tabs:
            return _fast_fallback(ctx, seen, ts, ed, "no_ranked_target")
        tab = ts.tab if ts.tab in tabs else tabs[0]  # finish an attribute before moving on
        if ts.tab != tab:
            _tap_tab(ctx, seen, ed, tab)
            return False
        ranks = ed.rank[tab]
        anchors = _anchor_rows(ts.cards, ranks, bool(ed.boss_tab))
        if anchors is None:
            return _fast_fallback(ctx, seen, ts, ed, "rank_mismatch")
        cards = [c for c in ts.cards if c.unit_read in missing and c.unit_read in ranks]
        if cards:
            card = min(cards, key=lambda c: ranks[c.unit_read])
            uid, rank = card.unit_read, ranks[card.unit_read]
            if card.unit != uid or sum(c.unit == uid for c in ts.cards) != 1 or _col(card) != rank % COLS:
                return _fast_fallback(ctx, seen, ts, ed, "target_not_confirmed")
        else:
            if len(anchors) < 2 or tab in ed.rank_slid:
                return _fast_fallback(ctx, seen, ts, ed, "target_not_visible")
            target = min((ranks[u] // COLS for u in missing if u in ranks),
                         key=lambda row: min(abs(row-a) for a in anchors))
            lo, hi = anchors[0], anchors[-1]
            if lo <= target <= hi:
                return _fast_fallback(ctx, seen, ts, ed, "expected_row_missed")
            boss = bool(ed.boss_tab)
            ed.rank_slid.add(tab)
            _scroll(ctx, seen, ed, target > hi, ROW_STEP[boss] * min(abs(target-lo), abs(target-hi)))
            return False
    cid = card.cid if card is not None else -uid
    if _click_identity(ts, ed, act, cid, uid, card, box):
        return _fast_fallback(ctx, seen, ts, ed, "identity_or_occupancy")
    ed.pool = [(tab, rank, cid, uid)]
    ed.identity_wait, ed.identity_reads = None, 0
    _team_member_tap(ctx, seen, ts, ed, act, cid, uid, box, card)
    return False


def _formation_roster_source(ctx: Ctx, ts: TeamScreen, ed: Edit) -> str | None:
    """仅使用没有未识别加入且人数对得上的名单，不放宽身份核验。"""
    s = ctx.state
    if not s.roster or len(set(s.roster)) != len(s.roster) or s.unknown_joins or s.hud.chars != len(s.roster):
        return None
    now = _hands(ctx)
    if s.roster_hands == now:
        return "tracked"
    # 开局名单可以直接由全部一屏重新验证，不必翻属性启动。
    roster = set(s.roster)
    visible = [c.unit_read for c in ts.cards]
    sound = all(u in roster and c.unit == u and not c.identity_ambiguous
                for u, c in zip(visible, ts.cards)) and len(visible) == len(set(visible))
    expected = ctx.services.get("expected_borrowed")
    if ts.tab == "all" and ts.one_screen and sound and set(visible) == roster:
        if callable(expected) and {u for u in roster if expected(u)} != set(s.borrowed):
            return None
        return "complete_frame"
    # 一次普通让手后允许用局内记录做定向核验，但不把手动期间的未知页
    # 当成安全事件；也不升级 roster_hands，后续还要核对画面。
    if (ed.boss_tab == 0 and not getattr(s, "took_over", False) and s.roster_hands >= 0
            and now == s.roster_hands + 1 and s.hud.chars == len(roster)
            and ctx.services.get("verified_roster_asks") == len(getattr(ctx.r, "hand_asks", None) or [])
            and ts.tab == "all" and sound and len(visible) >= 3):
        members = _complete_members(ts)
        if members and members <= roster and (not callable(expected) or
                {u for u in roster if expected(u)} == set(s.borrowed)):
            return "handoff_visible"
    return None


def _target_scan(ctx: Ctx, ts: TeamScreen, ed: Edit, *, formation: bool = False) -> None:
    """用本局已核实的名单先定阵容，仅在对应的页签定位角色。"""
    s, f = ctx.state, ctx.state.fight
    if ed.boss_tab > 1 and (not formation or s.area != 3 or not f.teams):
        return
    source = _formation_roster_source(ctx, ts, ed) if formation else None
    if formation and source is None:
        return
    if not formation and (not s.roster or s.unknown_joins or s.hud.chars != len(s.roster)
                          or s.roster_hands != _hands(ctx)):
        return
    gd = getattr(ctx.judge, "gd", None)
    units = getattr(gd, "units", {})
    account_units = getattr(getattr(ctx.judge, "account", None), "units", {})
    if any(u not in account_units and u not in s.borrowed for u in s.roster):
        return
    talents = {u: getattr(units.get(u), "talent", 0) for u in s.roster}
    if any(not 1 <= talent <= len(ATTR_TABS) for talent in talents.values()):
        return
    # 全部名单就在当前一屏且身份已逐张核对，决定前升级本次完整证据；
    # handoff_visible（仅见一部分）仍不升级，也不让快速判断拿旧证据提前停。
    if source == "complete_frame" and getattr(getattr(ctx, "opts", None), "fast_mode", False):
        s.roster_hands = _hands(ctx)
        s.fast_pending_chars = 0
        ctx.services["verified_roster_asks"] = len(getattr(ctx.r, "hand_asks", None) or [])
        if s.hud.chars == len(s.roster) and s.hud.relics == len(s.relics):
            s.check_counts()
    if not f.teams and not decide(ctx, screen=ts):
        if f.kind == "boss" and s.area == 5:
            raise Halt(f.reason or "最终首领队数未经复核，保留当前局")
        return
    wanted = {u for lineup in f.teams for u in lineup}
    if not wanted <= talents.keys():
        return
    current = {u for u in ts.member_units if u is not None}
    if (ed.boss_tab == 0 and current == wanted
            and sum(m is not None for m in ts.members) == len(wanted)):
        ed.phase = "done"
    elif ts.one_screen:
        ed.targets = {"all": wanted}
    else:
        required = wanted | (current & talents.keys())
        ed.targets = {}
        for u in required:
            ed.targets.setdefault(ATTR_TABS[talents[u] - 1], set()).add(u)
    if ed.targets is not None:
        ed.tabs = sorted(ed.targets, key=lambda tab: (tab != ts.tab, len(wanted & ed.targets[tab])))
    if source == "complete_frame":
        s.roster_hands = _hands(ctx)
        ctx.services["verified_roster_asks"] = len(getattr(ctx.r, "hand_asks", None) or [])
    ctx.log.event("team_roster_reuse", roster=len(s.roster), targets=len(wanted), tabs=ed.tabs or [], source=source)


def _scan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """把名单看全：一屏放得下就只看「全部」，放不下就把五个属性页签各翻到底。看完返回 True。"""
    if ed.tabs is None:
        if ed.rescan and ts.tab == ATTR_TABS[0]:
            _tap_tab(ctx, seen, ed, "all")       # 下次切回第一个属性，从名单顶部看
            return False
        if ts.tab is None:
            _tap_tab(ctx, seen, ed, "all")
            return False
        ed.tabs = ["all"] if ts.one_screen and not ed.rescan else list(ATTR_TABS)
    scan_tabs = ed.roster_review if ed.roster_review is not None else ed.tabs
    if ed.ti >= len(scan_tabs):
        ed.phase = "plan"
        return True
    want = scan_tabs[ed.ti]
    if ts.tab != want:
        _tap_tab(ctx, seen, ed, want)
        return False
    known = {cid for tab, _k, cid, _u in ed.pool if tab == want}
    ed.identity_wait, ed.identity_reads = None, 0
    fresh = [c for c in ts.cards if c.cid not in known]
    observed = {c.cid: c.unit for c in ts.cards if c.unit is not None}
    ed.pool = [(tab, k, cid, observed.get(cid) if u is None else u) for tab, k, cid, u in ed.pool]
    for j, c in enumerate(fresh):
        ed.pool.append((want, len(known) + j, c.cid, c.unit))
    _observe_selection(ed, ts.cards)
    # 一个页签里的人要全部看到：看得见的最下面一行是满的，后面就可能还有，往下翻；翻了以后一张新面孔都没有才算到底
    missing = set()
    if ed.targets is not None:
        found = {u for tab, _i, _cid, u in ed.pool if tab == want and u is not None}
        missing = ed.targets[want] - found
    if (ed.targets is None or missing) and ts.row_full and (fresh or not known):
        if ed.scroll < MAX_LIST_SCROLL:
            _scroll(ctx, seen, ed, True)
            return False
        ed.full_tabs.add(want)
    if missing:
        if _final_first_page(ctx, ed) and want not in ed.target_rechecks:
            ed.target_rechecks.add(want)
            _forget_tab(ed, want)
            ctx.log.event("team_roster_rescan", tab=want, missing=sorted(missing), in_place=True, targeted=True)
            _tap_tab(ctx, seen, ed, "all" if want != "all" else ATTR_TABS[0])
            return False
        ctx.log.event("team_roster_rescan", tab=want, missing=sorted(missing), in_place=True)
        ctx.log.say("      定向找人未认全，留在编队画面核对完整名单。")
        ctx.state.roster_hands = -1
        ctx.eyes.team_reset()
        ctx.services["edit"] = Edit(ed.boss_tab, phase="scan", rescan=True, keep_checked=True)
        return False
    ed.ti += 1
    if ed.ti < len(scan_tabs):
        _tap_tab(ctx, seen, ed, scan_tabs[ed.ti])
        return False
    ed.phase = "plan"
    return True


def _forget_tab(ed: Edit, tab: str) -> None:
    removed = {cid for where, _k, cid, _u in ed.pool if where == tab}
    ed.pool = [row for row in ed.pool if row[0] != tab]
    removed.difference_update(cid for _tab, _k, cid, _u in ed.pool)
    ed.selected.difference_update(removed)
    ed.busy.difference_update(removed)
    ed.full_tabs.discard(tab)


def _observe_selection(ed: Edit, cards: list[ListCard]) -> None:
    visible = {c.cid for c in cards}
    ed.selected.difference_update(visible)
    ed.busy.difference_update(visible)
    ed.selected.update(c.cid for c in cards if c.selected)
    ed.busy.update(c.cid for c in cards if c.busy)


def _final_first_page(ctx: Ctx, ed: Edit) -> bool:
    return ed.boss_tab == 1 and ctx.state.area == 5 and ctx.state.fight.kind == "boss"


def _review_final_roster(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, units: dict[int, int],
                         borrowed: list[int], unknown: int) -> bool:
    """完整证据到手前，名单和当前战斗方案都留在原处。"""
    s = ctx.state
    if not _final_first_page(ctx, ed) or not (s.roster or s.fight.teams):
        return False
    missing = set(s.roster) - units.keys()
    incomplete = (bool(unknown or ed.full_tabs)
                  or (s.hud.chars not in (len(units),) if s.hud.chars is not None else bool(missing)))
    if not incomplete and set(s.borrowed) == set(borrowed):
        if ed.roster_reviewed:
            ctx.log.event("team_roster_review", result="confirmed", previous=len(s.roster), observed=len(units),
                          added=sorted(units.keys() - set(s.roster)), missing=sorted(missing),
                          borrowed_changed=sorted(set(s.borrowed) ^ set(borrowed)))
        return False

    diff = missing | (units.keys() - set(s.roster)) | (set(s.borrowed) ^ set(borrowed))
    gd_units = getattr(getattr(ctx.judge, "gd", None), "units", {})
    tabs = set(ed.full_tabs)
    for unit in diff:
        talent = getattr(gd_units.get(unit), "talent", 0)
        if 1 <= talent <= len(ATTR_TABS):
            tabs.add(ATTR_TABS[talent - 1])
    tabs.update(tab for tab, _k, _cid, u in ed.pool if u is None)
    review = [tab for tab in ed.tabs if tab in tabs or tab == "all"]
    ctx.log.event("team_roster_review", result="unresolved" if ed.roster_reviewed else "review",
                  previous=len(s.roster), observed=len(units), unknown=unknown, missing=sorted(missing), tabs=review)
    if ed.roster_reviewed or not review:
        halt(ctx, seen, "final_roster_unresolved", "最终首领名单仍有未核对项，保留本局名单和已验证方案")
    for tab in review:
        _forget_tab(ed, tab)
    ed.roster_review, ed.roster_reviewed = review, True
    ed.ti, ed.phase = 0, "scan"
    _tap_tab(ctx, seen, ed, (ATTR_TABS[0] if ts.tab == "all" else "all") if ts.tab == review[0] else review[0])
    return True


# ---------------------------------------------------------------- 普通战斗不换队
def _hands(ctx: Ctx) -> int:
    return len(getattr(getattr(ctx.r, "hands", None), "waits", None) or []) + len(getattr(ctx.r, "hand_asks", None) or [])


def _check_keep(ctx: Ctx, ts: TeamScreen, ed: Edit) -> bool:
    f = ctx.state.fight
    if (not ctx.opts.keep_team or getattr(ctx.opts,"fast_mode",False) or ts.boss_tab or f.kind != "normal" or f.attempt or f.lost or f.teams
            or ctx.services.get("team_reopens")):
        ed.keep_checked = True
        return True
    members = sum(m is not None for m in ts.members)
    if members < 5 and ed.keep_looks < KEEP_LOOKS:
        ed.keep_looks += 1
        ctx.r.pause(0.4)
        return False
    ed.keep_checked = True
    if members != 5:
        ctx.log.event("team_keep", result="short", members=members)
        return True
    read = [u for u in ts.member_units if u is not None]
    known = ctx.state.team_now
    if len(set(read)) == 5:
        _keep_lineup(ctx, ed, read, "成员栏")
    elif known and len(known) == 5 and set(read).issubset(known) and ctx.state.team_now_hands == _hands(ctx):
        _keep_lineup(ctx, ed, known, "上一场的单队编组")
    else:
        ed.keep_scan = True
    return True


def _keep_lineup(ctx: Ctx, ed: Edit, units: list[int], source: str) -> None:
    s, f = ctx.state, ctx.state.fight
    f.teams, f.predicted, f.sims, f.kept = [list(units)], {}, None, True
    f.reason = f"普通战斗不换队（{source}）"
    ed.phase = "done"
    ed.changed = bool(ctx.opts.equip and s.ex_moved)
    ctx.log.say(f"      普通战斗沿用五人队伍：{names(ctx, units)}。"
                + ("先补装特别装备，再开打。" if ed.changed else "直接开打。"))
    ctx.log.event("team_keep", result="kept", source=source, team=units, area=s.area, reequip=ed.changed)


# ---------------------------------------------------------------- 问判断模块
def _plan(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> None:
    """名单看全了：记下这一局现在有哪些人，问判断模块派谁（一场战斗的一次尝试只问一次），排出要点哪些卡。"""
    s, f = ctx.state, ctx.state.fight
    known = {cid: u for _tab, _k, cid, u in ed.pool}
    visible = [c for c in ts.cards if c.cid in known and c.unit == known[c.cid]]
    if ed.boss_tab:
        _observe_selection(ed, visible)
    units = {u: cid for _tab, _k, cid, u in ed.pool if u is not None}
    unknown = sum(1 for _tab, _k, _cid, u in ed.pool if u is None)
    uncertain = next((u for u in ts.member_units if u is not None and u not in units), None)
    if not ed.boss_tab and uncertain is not None:
        card = next((card for card in ts.cards if card.unit == uncertain and card.selected), None)
        _identity_issue(ctx, seen, ts, ed, "plan", card.cid if card else None, uncertain, card, "identity_unknown", "member")
        return
    if ed.boss_tab == 1:
        ctx.services["boss_roster"] = ed
    if ed.boss_tab <= 1 and ed.targets is None:
        borrowed_of = ctx.services.get("expected_borrowed")
        borrowed = sorted(u for u in units if borrowed_of is not None and borrowed_of(u))
        if _review_final_roster(ctx, seen, ts, ed, units, borrowed, unknown):
            return
        corrected = ((ed.rescan or s.roster_hands >= 0) and
                     (set(s.borrowed) != set(borrowed) or ed.rescan and (set(s.roster) != set(units) or s.unknown_joins != unknown)))
        if f.teams and f.plan_borrowed is not None:
            changed = set(f.plan_borrowed) ^ set(borrowed)
            corrected |= any(changed.intersection(t) for t in f.teams)
        if f.teams and ed.boss_tab == 1 and s.area == 5 and f.plan_roster is not None:
            corrected |= set(f.plan_roster) != units.keys()
        fast_mode = getattr(getattr(ctx, "opts", None), "fast_mode", False)
        keep_receipts = (fast_mode and not unknown and not ed.full_tabs and
                         set(s.roster) == units.keys() and set(s.borrowed) == set(borrowed) and
                         s.fast_inputs_trusted(_hands(ctx)))
        s.roster, s.unknown_joins = sorted(units), unknown
        s.borrowed = borrowed
        s.roster_hands = _hands(ctx) if not unknown and not ed.full_tabs else -1
        if fast_mode:
            # 若完整扫描恰好确认了仍待 HUD 刷新的领取，保留其证据；其他变化重新对账。
            if not keep_receipts:
                s.fast_pending_chars = 0
            if s.roster_hands >= 0 and s.hud.chars == len(s.roster) and s.hud.relics == len(s.relics):
                s.check_counts()
        if s.roster_hands >= 0:
            ctx.services["verified_roster_asks"] = len(getattr(ctx.r, "hand_asks", None) or [])
        if (fast_mode and getattr(f, "fast_plan", False) and f.kind in ("normal", "extreme")
                and not s.fast_inputs_trusted(_hands(ctx))):
            # 定向定位失败会回到完整扫描，原 f.teams 可能还在。新证据已不可靠时，
            # 不能跳过 decide 继续拿之前快速选出的队；这里重新走旧有谨慎判断。
            corrected = True
            f.fast_plan = False
        if corrected or any(u not in units for lineup in f.teams for u in lineup):
            f.teams = []
            if not (f.kind == "boss" and s.area == 5 and f.attempt):
                f.reserve = []
    if ed.keep_scan and not f.teams:
        ed.keep_scan = False
        by_card = {cid: uid for _tab, _k, cid, uid in ed.pool if uid is not None}
        selected = [by_card[cid] for cid in sorted(ed.selected - ed.busy) if cid in by_card]
        verified = {uid for uid in ts.member_units if uid is not None}
        if (sum(m is not None for m in ts.members) == 5 and len(ed.selected - ed.busy) == len(set(selected)) == 5
                and verified.issubset(selected)):
            _keep_lineup(ctx, ed, selected, "名单勾选")
            return
        ctx.log.say("      看不全队里的五名角色，这一场照常编队。")
        ctx.log.event("team_keep", result="unknown", selected=len(selected))
    if not f.teams:
        if not s.roster:
            raise EditStuck("未能读出编组名单")
        if not decide(ctx, ed.full_tabs, screen=ts):
            reason = f.reason if f.kind == "boss" and s.area == 5 else ""
            halt(ctx, seen, "team_no_answer", reason or "判断模块没有给出能上场的队，停下")
    if ed.boss_tab and ed.boss_tab > len(f.teams):
        ed.phase = "clear" if any(ts.members) else "done"
        return
    team = f.teams[max(ed.boss_tab, 1) - 1]
    if ed.targets is not None and any(u not in units for u in team):
        raise EditStuck("计划上场的角色不在名单里")
    want = {units[u] for u in team if u in units}
    lost = [u for u in team if u not in units]
    observed = set()
    unresolved = []
    for box, uid in zip(ts.members, ts.member_units):
        if box is None or uid is None:
            continue
        candidates = {cid for _tab, _k, cid, unit in ed.pool if unit == uid and cid not in ed.busy}
        candidates &= ed.selected
        if len(candidates) == 1:
            observed.update(candidates)
        else:
            unresolved.append(uid)
    members = sum(m is not None for m in ts.members)
    if members == len(observed):
        ed.selected = observed
    # 首领战重打时，上一次编的三队还留在各自的页签里。这一队要的人如果还编在后面的队伍里，名单上那张卡是暗的、写着「队伍3」，
    # 怎么点都上不来（2026-12-02 真机：第 2 队要花音，花音还在上一次的第 3 队里，点了两下对勾不变，停下了）。
    # 先翻到后面把那几队清空，再回来从头编这一队。暗着的卡有时认不出是谁，所以「要的人找不到、名单上又有认不出的暗卡」也这么办。
    held = (ed.busy | {c.cid for c in ts.cards if c.busy}) - ed.selected
    if ed.boss_tab > 1:
        # 最后一队以前安排好的队伍与本队互斥，早先名单中的占用标记可能已经过时。
        earlier = {units[u] for lineup in f.teams[:ed.boss_tab - 1] for u in lineup if u in units}
        held -= earlier
        if ed.boss_tab == 3:
            held &= {c.cid for c in ts.cards if c.busy}
    blocked = sorted(want & held)
    hidden = bool(lost) and any(u is None and cid in held for _tab, _k, cid, u in ed.pool)
    if ed.boss_tab and (blocked or hidden):
        who = names(ctx, [u for u in team if units.get(u) in blocked]) if blocked else names(ctx, lost)
        if ed.boss_tab < 3 and not ctx.services.get("wiped"):
            ctx.log.say(f"      {who} 还编在后面的队伍里（上一次编的），在这一队点不上来：先把后面的队伍清空，再回来编队伍 {ed.boss_tab}。")
            ctx.log.event("team_wipe", tab=ed.boss_tab, blocked=[u for u in team if units.get(u) in blocked], lost=lost)
            ctx.services["wipe"] = {"origin": ed.boss_tab, "back": False, "clears": 0, "waits": 0}
            ctx.services.pop("edit", None)
            ctx.r.tap(seen, BOX["team.start"], f"队伍{ed.boss_tab + 1}（先去把后面的队伍清空）")
            ctx.r.pause(BEAT + 0.3)
            return
        if blocked:
            raise EditStuck(f"{who} 仍被其他队伍占用")
    if lost:
        raise EditStuck(f"名单中未确认 {names(ctx, lost)}")
    if members != len(ed.selected):
        if _final_first_page(ctx, ed):
            uid = next((u for u in unresolved if u is not None), None)
            cid = next((cid for _t, _k, cid, u in ed.pool if uid is not None and u == uid and cid not in ed.busy), None)
            _identity_issue(ctx, seen, ts, ed, "plan", cid, uid, _visible(ts, cid), "identity_unknown", "member")
            return
        ed.phase = "clear"
        ed.selected.clear()
        return
    ed.identity_wait, ed.identity_reads = None, 0
    order = {cid: (ed.tabs.index(tab), k) for tab, k, cid, _u in ed.pool}
    by_place = lambda cid: order[cid]            # noqa: E731  同一个页签、同一屏里的放一起点，少翻
    ed.queue = [("drop", c) for c in sorted(ed.selected - want, key=by_place)] + [("add", c) for c in sorted(want - ed.selected, key=by_place)]
    ed.phase = "apply"


def _forced_teams(ctx: Ctx) -> list[list[int]]:
    """开发用：tools/dev/force_teams.json 里指定的队（[[角色编号 ×5], …]；文件不在、是空列表、发布版里没有 tools/dev 都等于没有）。
    只上这一局名单里有的人；一个都对不上就当没写。"""
    try:
        raw = json.loads((paths.PROJECT_ROOT / "tools" / "dev" / "force_teams.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    have = set(ctx.state.roster)
    teams = [[int(u) for u in t if int(u) in have][:5] for t in raw if isinstance(t, list)]
    return [t for t in teams if t][:3]


def pre_boss(ctx: Ctx) -> None:
    """进入区域 3、区域 5 以后（2026-12-04 你定的节点）：趁道中空闲，后台用现在手上的角色提前把这一层的首领算一遍（完整方法），
    打它的时候直接用算好的，省掉首领判断的时间。每回到地图看一次：名单、遗物、金币变了就换成新局面接着算（上一个局面的好队带过去）。
    区域 3 首领打完了不再算；最终首领只在勾了「使用门票」时算（不用门票不打它，白算）；首领是谁开局没看到就不算。"""
    s = ctx.state
    if ctx.judge is None or s.area not in (3, 5) or s.ended or s.retreat:
        return
    if s.area == 3 and s.wins.get("boss", 0) >= 1:
        return
    if s.area == 5 and not ctx.opts.spend:
        return
    note = ctx.judge.pre_boss(s, single=bool(ctx.opts.boss3) and s.area == 3)
    if note:
        ctx.log.say(f"      {note}")


def pre_marks(ctx: Ctx, urgent: bool = True) -> None:
    """下一格是连结印记格子（2026-12-05 你要的）：趁道中，后台按现在的名单、遗物、金币先把五个属性的随机印记 ×3 都模拟一遍，
    到了「获得道具的机会」直接从给的三个里选，不再当场花判断时间。局面没变就不重复算。"""
    s = ctx.state
    if ctx.judge is None or s.ended or s.retreat or not hasattr(ctx.judge, "pre_marks"):
        return
    note = ctx.judge.pre_marks(s, urgent=urgent)
    if note:
        ctx.log.say(f"      {note}")


def pre_route(ctx: Ctx, next_kind: str | None = None, enemy_quest: int | None = None) -> None:
    """路线确认后就提交后台，战斗和移动期间继续算。"""
    s = ctx.state
    direction = getattr(s, "opening_formation_sort", None)
    if (direction in ("front", "back") and not s.ended and not s.retreat and s.roster
            and not s.unknown_joins and s.hud.chars == len(s.roster) and s.roster_hands == _hands(ctx)):
        _formation_index(ctx, direction)
    if ctx.judge is None or s.ended or s.retreat or getattr(s, "cleared", False):
        return
    sync = getattr(ctx.judge, "sync_route", None)
    if callable(sync):
        sync(s, next_kind, single=ctx.opts.boss3)
    if not ctx.opts.experimental_speed:
        return
    ahead = [kind for (col, _), kind in zip(s.route.path, s.route.kinds) if col > s.col] if s.route else []
    next_kind = next_kind or (ahead[0] if ahead else None)
    f = s.fight
    current_boss = f is not None and f.kind == "boss" and f.result is not True
    if current_boss or next_kind == "boss":
        return
    if next_kind == "mark" or "mark" in ahead:
        pre_marks(ctx, urgent=next_kind == "mark")
    elif s.route:
        ctx.judge.drop_pre_marks()
    current_extreme = f is not None and f.kind == "extreme" and f.result is not True and not f.teams
    priority = enemy_quest
    # 敌人已确认、路线后面再无极难时，不必为所有其它敌人重新排题。
    ctx.judge.pre_extremes(s, upcoming=next_kind == "extreme" or "extreme" in ahead or (current_extreme and not priority),
                          priority=priority)


def is_single(ctx: Ctx) -> bool:
    """这一场是不是只要一队的方案（区域 3 首领，勾了「第三层首领一队过不了就重开」）。"""
    s, f = ctx.state, ctx.state.fight
    return f.kind == "boss" and s.area <= 3 and ctx.opts.boss3


def _current_team(s, screen: TeamScreen | None) -> tuple[int, ...] | None:
    if screen is None or screen.boss_tab or sum(box is not None for box in screen.members) != 5:
        return None
    members = tuple(u for u in screen.member_units if u is not None)
    if len(set(members)) != 5 or not set(members) <= set(s.roster):
        return None
    return members


def decide(ctx: Ctx, full_tabs: set[str] | None = None, *, screen: TeamScreen | None = None) -> bool:
    """问判断模块这一场（这一次打）派谁，记到这一场上。返回 False = 判断模块给不出队（输过的都排除以后凑不出别的了）。"""
    s, f = ctx.state, ctx.state.fight
    f.verified_hint_key = None
    f.fast_plan = False
    forced = _forced_teams(ctx)
    if forced:
        # 只在开发时：tools/dev/force_teams.json 里写了队伍（校准引擎时要拿指定的队去打，好和模拟逐项对），这一次就上它，不问判断模块
        f.teams, f.predicted, f.sims, f.reason = forced, {}, None, "测试指定的队（tools/dev/force_teams.json）"
        ctx.log.say(f"      ！这一场用测试指定的队（tools/dev/force_teams.json），没有问判断模块："
                    + "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(forced)))
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted={}, forced=True)
        return True
    fast_on = bool(getattr(getattr(ctx,"opts",None),"fast_mode",False))
    current = _current_team(s, screen) if f.kind == "normal" or (fast_on and f.kind=="extreme" and f.quest) else None
    kwargs = {"current": current} if current else {}
    fast_plan = bool(getattr(getattr(ctx, "opts", None), "fast_mode", False)
                     and f.kind in ("normal", "extreme") and s.fast_inputs_trusted(_hands(ctx)))
    ans = ctx.judge.team(s, single=is_single(ctx), **kwargs)
    if not ans.teams:
        f.reason = ans.reason
        ctx.log.say(f"      判断模块给不出能上场的队：{ans.reason or '没有说理由'}")
        ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=[], lost=f.lost, reason=ans.reason)
        return False
    f.teams, f.predicted, f.sims, f.reason = [list(t) for t in ans.teams], dict(ans.predicted), ans.sims, ans.reason
    f.plan_roster, f.plan_borrowed = tuple(s.roster), tuple(s.borrowed)
    f.fast_plan = fast_plan
    if f.quest and not ans.generic and len(f.teams) == 1:
        f.verified_hint_key = (f.quest, f.attempt, tuple(f.teams[0]))
    deferred = (ctx.opts.experimental_speed and f.kind == "boss" and f.attempt == 0 and not is_single(ctx)
                and ans.defer_third and int(ctx.cfg.get("maze", {}).get("defeat_retries", 0)) > 0)
    f.reserve = [list(t) for t in ans.reserve] if s.area == 5 and f.kind == "boss" else f.teams if deferred else []
    if deferred:
        f.teams = f.teams[:2]
        f.reason += "；首战编两队，第三队留到重新挑战"
    who = "；".join(f"第 {i + 1} 队 {names(ctx, t)}" for i, t in enumerate(f.teams)) if len(f.teams) > 1 else names(ctx, f.teams[0])
    unknown = s.unknown_joins
    lent = len(getattr(s, "borrowed", []) or [])
    ctx.log.say(f"      名单 {len(s.roster)} 人" + (f"（其中 {lent} 个是借来的，按借来的练度算）" if lent else "")
                + (f"（另有 {unknown} 张卡没认出来，不上场）" if unknown else "")
                + f"。这一场（第 {f.attempt + 1} 次打）判断模块（{ans.method}）派：{who}。" + ("（认不出是哪一关，用的是这一层的通用队）" if ans.generic else ""))
    limit = _think_limit(ctx, f.kind)
    took = float(ans.seconds or 0.0)
    over = limit is not None and took > limit
    if limit is not None:
        ctx.services.setdefault("judge_times", []).append(
            {"kind": f.kind, "area": s.area, "seconds": round(took, 2), "limit": limit, "method": ans.method, "attempt": f.attempt})
    timing = f"判断用了 {took:.1f} 秒" + ("" if limit is None else f"（超过了 {limit:g} 秒的时限）" if over else f"（限 {limit:g} 秒）")
    ctx.log.say(f"      预计{'能赢' if ans.predicted.get('赢') else '打不过'}，用时 {ans.predicted.get('用时秒', '？')} 秒；比了 {ans.sims} 组，{timing}。{f.reason}")
    spare = ans.spare - int(deferred)
    if spare:
        ctx.log.say(f"      最后 {spare} 队是保险队：判断模块的方案没用到它们，万一真打起来前面没打死，它们接着上。")
    if full_tabs:
        ctx.log.say(f"      注意：「{'、'.join(TAB_CN[t] for t in sorted(full_tabs))}」页签翻了 {MAX_LIST_SCROLL} 屏还没到底，后面可能还有没看到的角色。")
    sync = getattr(ctx.judge, "sync_route", None)
    if callable(sync):
        sync(s, single=ctx.opts.boss3)
    ctx.log.event("team_plan", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, teams=f.teams, predicted=f.predicted,
                  sims=ans.sims, generic=ans.generic, roster=len(s.roster), borrowed=lent, unknown=unknown, lost=f.lost, seconds=ans.seconds, spare=spare,
                  method=ans.method, limit=limit, over=over, deferred_third=deferred, reserve=f.reserve)
    return True


THINK_KIND = {"normal": "普通战斗", "extreme": "极难战斗", "boss": "首领战"}


def _think_limit(ctx: Ctx, kind: str | None) -> float | None:
    """这一种战斗的判断时限（秒）：选项里的判断时间 / 首领判断时间（run.py 已经照它设给判断模块）。"""
    what = THINK_KIND.get(kind or "")
    if what is None:
        return None
    try:
        return float(ctx.opts.judge_seconds()[what])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 点卡
def _visible(ts: TeamScreen, cid: int | None) -> ListCard | None:
    return next((c for c in ts.cards if c.cid == cid), None)


def _place(ed: Edit, cid: int) -> tuple[str, int]:
    return next((tab, k) for tab, k, c, _u in ed.pool if c == cid)


def _seek(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, cid: int) -> bool:
    """这张卡现在看不见：看现在看得见的是第几行，往它那一行翻。返回 False = 翻了好多次还是找不到，放弃这张卡。"""
    ed.seek += 1
    if ed.seek > MAX_SEEK:
        return False
    tab, seq = _place(ed, cid)
    boss = ed.boss_tab > 0
    seqs = [k for t, k, c, _u in ed.pool if t == tab and _visible(ts, c) is not None]
    if not seqs:                                 # 一张认识的卡都没看见：往下翻一行试试，再不行放弃
        if ed.seek > 3:
            return False
        _scroll(ctx, seen, ed, True, ROW_STEP[boss])
        return True
    lo, hi, row = min(seqs) // COLS, max(seqs) // COLS, seq // COLS
    down = row > hi
    if not down and lo == 0:                     # 第一行已经看得见了还没找到：不再往上拉（会拉出搜索框）
        return False
    rows = (row - hi) if down else max(1, lo - row)
    at = (tab, down, lo, hi)
    if ed.seek_at == at:                         # 上一下拖完看得见的还是那几行：那一下没拖动，换成只拖一行
        rows = 1
    ed.seek_at = at
    _scroll(ctx, seen, ed, down, max(1, rows) * ROW_STEP[boss])
    return True


def _member_box(ts: TeamScreen, unit: int | None):
    if unit is None or ts.member_units.count(unit) != 1:
        return None
    return ts.members[ts.member_units.index(unit)]


def _identity_issue(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, act: str, cid: int | None, unit: int | None,
                    card: ListCard | None, reason: str, source: str) -> None:
    key = act, cid
    if key != ed.identity_wait:
        ed.identity_wait, ed.identity_reads = key, 0
    ed.identity_reads += 1
    exhausted = ed.identity_reads > CHECK_WAITS
    tab = next((tab for tab, _k, c, _u in ed.pool if c == cid), None)
    seek_tab = (ed.boss_tab and ed.identity_reads == 1 and act in ("add", "drop", "plan")
                and reason == "identity_unknown" and tab is not None and tab != ts.tab)
    if ed.identity_reads == 1 or exhausted:
        shot = ctx.log.shot(seen.img, "team_identity_conflict", png=True)
        previous = getattr(ctx.r, "last_action_shot", None)
        ctx.log.event(
            "team_identity_conflict", failure=reason, area=ctx.state.area, col=ctx.state.col,
            battle=getattr(ctx.state.fight, "kind", None),
            team_tab=ts.boss_tab, attribute_tab=ts.tab,
            scan="targeted" if ed.targets is not None else "rescan" if ed.rescan else "full",
            retries=ctx.services.get("team_reopens", 0), reads=ed.identity_reads,
            next_action=("halt" if ctx.services.get("team_reopens", 0) >= MAX_REOPENS else "reopen") if exhausted
            else "verify_attribute_tab" if seek_tab else "wait_and_verify",
            action=act, source=source, cid=cid, expected_unit=unit,
            list_card=None if card is None else dict(unit=card.unit, box=card.tap_box,
                                                     unit_read=card.unit_read,
                                                     selected=card.selected, busy=card.busy, ambiguous=card.identity_ambiguous,
                                                     team_number=card.team_number, team_unresolved=card.team_unresolved),
            members=[dict(box=box, unit=u) for box, u in zip(ts.members, ts.member_units)],
            shot=f"shots/{shot}" if shot else None, previous_action_shot=f"shots/{previous}" if isinstance(previous, str) and previous else None)
    if exhausted:
        raise EditStuck("成员栏或名单的角色身份无法核对")
    if seek_tab:
        _tap_tab(ctx, seen, ed, tab)
        return
    ctx.r.pause(0.4)


def _click_identity(ts: TeamScreen, ed: Edit, act: str, cid: int, unit: int, card: ListCard | None, box) -> str | None:
    if card is not None and card.unit is not None and card.unit != unit:
        return "unit_conflict"
    if card is not None and (card.identity_ambiguous or card.team_unresolved):
        return "identity_unknown"
    if card is not None and card.busy:
        return "selection_conflict"
    if box is None:
        if card is None or card.unit is None:
            return "identity_unknown"
        if card.selected != (act == "drop"):
            return "selection_conflict"
    elif ts.member_units.count(unit) != 1:
        return "identity_unknown"
    return None


def _pause_team_recheck(ctx: Ctx, seen: Seen, fallback: float, *, arm: bool = False) -> bool:
    # 老回放/替身 Runner 没有快照复查接口时仍走原来的等待。
    wait = getattr(type(ctx.r), "pause_after_team_tap", None)
    if callable(wait):
        return wait(ctx.r, seen.page, fallback, arm=arm)
    ctx.r.pause(fallback)
    return False


def _check_pending(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """先核对成员栏。动作确实未生效时补点一次；队伍状态不明时重新进编组。"""
    act, cid = ed.pending
    unit = next(u for _, _, c, u in ed.pool if c == cid)
    adding = act == "add"
    members = sum(m is not None for m in ts.members)
    member_box = _member_box(ts, unit)
    card = _visible(ts, cid)
    conflicting_card = card is not None and (
        card.busy or card.team_unresolved or card.identity_ambiguous or card.unit not in (None, unit)
        or card.team_number == ts.boss_tab and not adding and card.selected
    )
    count_changed = members == ed.pending_members + (1 if adding else -1)
    if adding:
        member_confirmed = member_box is not None
    else:
        member_confirmed = sum(u is not None for u in ts.member_units) == members and member_box is None
    card_confirmed = card is not None and card.unit == unit and card.selected == adding
    members_known = sum(u is not None for u in ts.member_units) == members
    if count_changed and not conflicting_card and (member_confirmed or card_confirmed and not members_known):
        if ed.pending_at is not None:
            ctx.log.event("post_tap_confirm", action="team_member", op=act, retry=ed.retapped,
                          elapsed_ms=round((time.monotonic() - ed.pending_at) * 1000), confirmed=True)
        ed.pending, ed.pending_at, ed.tries, ed.changed = None, None, 0, True
        (ed.selected.add if adding else ed.selected.discard)(cid)
        return True
    ed.tries += 1
    if ed.tries <= CHECK_WAITS or (ed.pending_fast and ed.pending_at is not None and time.monotonic() - ed.pending_at < MEMBER_RETRY_AFTER):
        _pause_team_recheck(ctx, seen, 0.4)
        return False
    if not ed.retapped and members == ed.pending_members:
        box = member_box if not adding else None
        if box is None and card is not None and card.selected != adding and not card.busy:
            box = card.tap_box
        if box is not None:
            member_target = not adding and box == member_box
            error = _click_identity(ts, ed, act, cid, unit, card, member_box if member_target else None)
            if error:
                _identity_issue(ctx, seen, ts, ed, act, cid, unit, card, error, "member" if member_target else "list")
                return False
            if ctx.r.tap(seen, box, f"重试{'上场' if adding else '下场'}：{ctx.eyes.names.name(unit)}", card=True) != "changed":
                ed.retapped, ed.tries, ed.pending_at = True, 0, time.monotonic()
                ctx.log.event("team_retap", act=act, unit=unit)
                ed.pending_fast = _pause_team_recheck(ctx, seen, BEAT, arm=True)
            else:
                ctx.r.pause(BEAT)
            return False
        tab, _ = _place(ed, cid)
        if ed.phase == "formation":
            _identity_issue(ctx, seen, ts, ed, act, cid, unit, card, "post_click_unconfirmed", ed.pending_source)
            return False
        if ts.tab != tab:
            _tap_tab(ctx, seen, ed, tab)
            return False
        if card is None and _seek(ctx, seen, ts, ed, cid):
            return False
    reason = "identity_unknown" if card is not None and (card.team_unresolved or card.identity_ambiguous) else "post_click_unconfirmed"
    _identity_issue(ctx, seen, ts, ed, act, cid, unit, card, reason, ed.pending_source)
    return False


def _apply(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit) -> bool:
    """照排好的顺序一张一张点。全点完返回 True。"""
    if ed.pending is not None and not _check_pending(ctx, seen, ts, ed):
        return False
    if not ed.queue:
        ed.phase = "done"
        return True
    action = ed.queue[0][0]
    choices = [cid for act, cid in ed.queue if act == action]
    positions = {cid: (tab, seq, unit) for tab, seq, cid, unit in ed.pool}
    visible = {card.cid: card for card in ts.cards}
    where = [positions[cid][1] // COLS for cid in visible if cid in positions and positions[cid][0] == ts.tab]

    def cost(cid):
        tab, seq, unit = positions[cid]
        direct = action == "drop" and _member_box(ts, unit) is not None
        target_row = seq // COLS
        distance = min((abs(target_row - row) for row in where), default=target_row)
        return (not direct, tab != ts.tab, cid not in visible, distance)

    act, cid = action, min(choices, key=cost)
    tab, _k = _place(ed, cid)
    unit = next(u for _t, _k2, c, u in ed.pool if c == cid)
    box = _member_box(ts, unit) if act == "drop" else None
    if box is None and ts.tab != tab:
        _tap_tab(ctx, seen, ed, tab)
        return False
    card = _visible(ts, cid)
    unclear = next((c for c in ts.cards if c.unit == unit and (c.identity_ambiguous or c.team_unresolved)),
                   None) if card is None else None
    if unclear is not None:
        _identity_issue(ctx, seen, ts, ed, act, cid, unit, unclear, "identity_unknown", "member" if box else "list")
        return False
    if box is None and card is None:
        if not _seek(ctx, seen, ts, ed, cid):
            raise EditStuck(f"翻找后仍未看到 {ctx.eyes.names.name(unit)}")
        return False
    error = _click_identity(ts, ed, act, cid, unit, card, box)
    if error:
        _identity_issue(ctx, seen, ts, ed, act, cid, unit, card, error, "member" if box else "list")
        return False
    ed.identity_wait, ed.identity_reads = None, 0
    ed.seek, ed.seek_at = 0, None
    _team_member_tap(ctx, seen, ts, ed, act, cid, unit, box, card)
    return False


def _team_member_tap(ctx, seen, ts, ed, act, cid, unit, box, card) -> None:
    first = act == "add" and ed.added == 0       # 上场要「想一想」的只有这一队的第一个人，后面几个是接着点
    if ctx.r.tap(seen, box or card.tap_box, f"{'上场' if act == 'add' else '下场'}：{ctx.eyes.names.name(unit)}", think=first, card=True) != "changed":
        if (act, cid) in ed.queue:
            ed.queue.remove((act, cid))
        ed.pending, ed.tries, ed.pending_at = (act, cid), 0, time.monotonic()
        ed.pending_source = "member" if box is not None else "list"
        ed.pending_members, ed.retapped = sum(m is not None for m in ts.members), False
        ed.added += act == "add"
        ed.pending_fast = _pause_team_recheck(ctx, seen, BEAT, arm=True)
    else:
        ctx.r.pause(BEAT)


# ---------------------------------------------------------------- 队伍定了
def _finish(ctx: Ctx, seen: Seen, ts: TeamScreen, ed: Edit, fill: bool) -> None:
    """这一队定了：换过人就自动装备一次（勾了的话），然后翻到下一队，或者开打。"""
    f = ctx.state.fight
    members = sum(1 for m in ts.members if m is not None)
    final = ctx.state.area == 5 and f.kind == "boss"
    if final and not _final_lineup_ready(ctx, ts):
        return
    if not final and fill and members == 0:
        ed.empty_waits += 1
        if ed.empty_waits <= EMPTY_WAITS:
            ctx.r.pause(0.5)
            return
        raise EditStuck("队伍编组里的成员栏为空")
    if not final and fill:
        expected = set(f.teams[max(ed.boss_tab, 1) - 1])
        verified = {u for u in ts.member_units if u is not None}
        if members != len(expected) or not verified.issubset(expected):
            raise EditStuck("成员栏与目标阵容不一致")
        kept=ctx.services.get("cover_keep_logged")
        if (f.kind=="extreme" and getattr(f,"fast_plan",False) and not ed.changed and verified==expected
                and "五种子均达时间线" in f.reason
                and (kept is None or kept[0] is not f or kept[1]!=f.attempt)):
            # 不把计划的「想沿用」冒充实机未换队：完成页逐个身份已读齐、无任何换人动作才记一次。
            ctx.services["cover_keep_logged"]=(f,f.attempt)
            ctx.log.event("fast_extreme_team_kept",area=ctx.state.area,quest=f.quest,attempt=f.attempt,
                          team=sorted(expected),member_taps=0)
    back = ed.boss_tab > 0 and ctx.opts.equip and (_teams_wanted(ctx) or 0) > 1   # 几队接力：编队 1→2→3，EX 倒着装 3→2→1（后装的会拿走前面队伍身上的 EX，队伍 1 最后装、装备最好）
    if fill and ed.changed and not ed.equipped and ctx.opts.equip and not back:
        why = "首领编队用过特别装备" if f.kept else "队伍换过人"
        tap_key(ctx, seen, "team.equip", f"特别装备（{why}，重新自动装备一次）")
        return
    if back and fill and ed.changed and members:
        eb = ctx.services.get("equip_back")
        if eb is None or eb.get("fight") is not f:
            eb = ctx.services["equip_back"] = {"fight": f, "todo": set(), "done": set(), "dir": "", "taps": 0}
        eb["todo"].add(ed.boss_tab)
    if 0 < ed.boss_tab < 3:
        advance = ctx.services.get("team_advance")
        tries = advance[2] if advance is not None else 0
        if tries >= 3:
            raise EditStuck("编完当前队伍后无法切换到下一队")
        if ctx.r.tap(seen, BOX["team.start"], f"队伍{ed.boss_tab + 1}（队伍 {ed.boss_tab}：{f'{members} 人' if fill else '留空'}）") != "changed":
            ctx.services["team_advance"] = (ed.boss_tab, time.monotonic(), tries + 1)
            _pause_team_recheck(ctx, seen, BEAT + 0.3, arm=True)
        else:
            ctx.r.pause(BEAT + 0.3)
        return
    eb = ctx.services.get("equip_back")
    if back and eb is not None and eb.get("fight") is f and eb["todo"] - eb["done"]:
        eb["dir"] = "back"
        todo = "、".join(f"队伍 {k}" for k in sorted(eb["todo"], reverse=True))
        ctx.log.say(f"      几队都编好了：EX 倒着装（{todo}），队伍 1 最后装、装备最好；装完翻回队伍 3 开打。")
        ctx.log.event("equip_back", todo=sorted(eb["todo"], reverse=True))
        _equip_back(ctx, seen, ts, eb)
        return
    _start_battle(ctx, seen, ed.boss_tab, members)


def _start_battle(ctx: Ctx, seen: Seen, boss_tab: int, members: int) -> None:
    """点「战斗开始」（首领战在队伍 3 上点）。"""
    f = ctx.state.fight
    if boss_tab and ctx.state.area == 5 and f.kind == "boss" and ctx.services["final_clear"].verified != {1, 2, 3}:
        raise EditStuck("最终首领开打前还未核对全部队伍")
    if _hold_before_start(ctx, seen):
        return
    label = f"战斗开始（首领战，队伍 3：{members} 人）" if boss_tab else f"战斗开始（{members} 人）"
    if ctx.r.tap(seen, BOX["team.start"], label) != "changed":
        if not boss_tab and ctx.opts.keep_team:
            units = f.teams[0] if f.teams else []
            ctx.state.team_now = list(units) if len(units) == members == 5 else None
            ctx.state.team_now_hands = _hands(ctx)
        f.started = time.time()
        reset(ctx)
        ctx.r.wait_leave(seen.page)


EQUIP_BACK_TAPS = 24          # 倒着装 EX 这一段最多点这么多下（装三队 + 来回翻页），再多就停
TAB_SETTLE = 2.0              # 点了翻页以后这么久之内画面上还是原来那一队：当成还没翻过去，等一等，不再点


def _check_final_lineup(ctx: Ctx, ts: TeamScreen) -> None:
    tab = ts.boss_tab
    teams = ctx.state.fight.teams
    if len(ts.members) != 5 or not 1 <= tab <= 3:
        raise EditStuck("最终首领队伍页未确认")
    if tab > len(teams):
        if any(ts.members):
            raise EditStuck("最终首领的闲置队有成员")
        return
    expected = set(teams[tab - 1])
    if (sum(box is not None for box in ts.members) != len(expected) or set(ts.member_units) - {None} != expected):
        raise EditStuck("最终首领成员栏与已复核的队伍不一致")


def _final_lineup_ready(ctx: Ctx, ts: TeamScreen) -> bool:
    flow = ctx.services["final_clear"]
    view = (ts.boss_tab, tuple(ts.members), tuple(ts.member_units))
    try:
        _check_final_lineup(ctx, ts)
        if view != flow.verify_view:
            raise EditStuck("等待最终首领队伍页稳定")
    except EditStuck:
        flow.verify_view = view
        flow.verify_waits += 1
        if flow.verify_waits > CHECK_WAITS:
            raise
        ctx.r.pause(0.4)
        return False
    flow.verify_waits = 0
    flow.verified.add(ts.boss_tab)
    return True


def _equip_back(ctx: Ctx, seen: Seen, ts: TeamScreen, eb: dict) -> None:
    """几队接力、人都编好以后：从队伍 3 往回逐队自动装备 EX（2026-12-04 你定的：编队按 1 2 3，装备按 3 2 1，保证 1 队装备最好），
    装完翻回队伍 3 点「战斗开始」。只在队伍 2、3 上点左边那个按钮（队伍 1 上那个位置是「取消」）。"""
    tab = ts.boss_tab
    ctx.keep_going()
    if eb.get("expect") is not None and tab != eb["expect"] and time.time() - eb.get("at", 0.0) < TAB_SETTLE:
        ctx.r.pause(0.3)                         # 刚点了翻页，画面还没翻过去
        return
    if ctx.state.area == 5:
        if eb.get("expect") is not None and tab != eb["expect"]:
            raise EditStuck("最终首领 EX 装备后未切换到预期队伍")
        if not _final_lineup_ready(ctx, ts):
            return
    eb["expect"] = None
    ed = ctx.services.get("edit")
    if eb.get("pending") == tab and ed is not None and ed.boss_tab == tab and ed.equipped:
        eb["done"].add(tab)                      # 这一队装好了（「装备确定」/ 没变化点了「取消」回来）
        eb["pending"] = None
    eb["taps"] += 1
    if eb["taps"] > EQUIP_BACK_TAPS:
        halt(ctx, seen, "equip_back_stuck", "几队接力倒着装 EX，来回点了很多下还没装完，停下")
    if eb["dir"] == "back":
        if tab in eb["todo"] and tab not in eb["done"]:
            if ed is None or ed.boss_tab != tab or eb.get("pending") != tab:
                ctx.services["edit"] = Edit(tab, phase="done", changed=True)
                eb["pending"] = tab
            tap_key(ctx, seen, "team.equip", f"特别装备（队伍 {tab}：EX 倒着装，队伍 1 最后装）")
            return
        if tab >= 2 and any(k < tab and k not in eb["done"] for k in eb["todo"]):
            ctx.r.tap(seen, BOX["team.cancel"], f"队伍{tab - 1}（EX 倒着装：回到队伍 {tab - 1}）")
            eb["expect"], eb["at"] = tab - 1, time.time()
            ctx.r.pause(BEAT + 0.3)
            return
        eb["dir"] = "fwd"
        ctx.log.event("equip_back_done", done=sorted(eb["done"], reverse=True))
    if tab < 3:
        ctx.r.tap(seen, BOX["team.start"], f"队伍{tab + 1}（EX 装好了，翻回队伍 3 开打）")
        eb["expect"], eb["at"] = tab + 1, time.time()
        ctx.r.pause(BEAT + 0.3)
        return
    members = sum(1 for m in ts.members if m is not None)
    ctx.services.pop("equip_back", None)
    _start_battle(ctx, seen, tab, members)


def _hold_before_start(ctx: Ctx, seen: Seen) -> bool:
    """测试用（选项 pause = 3，只在测试版起作用）：队伍编好、特别装备也装好了，点「战斗开始」之前等你回答。
    这段时间你（或者 Claude）可以去看 EX 装备、遗物（只看不改），看完让画面回到这个队伍编组，再回答 y；回答 q 就停下。
    每场只等一次；回答以后重新看一眼画面再接着走（画面不是队伍编组就照平常的规矩处理）。"""
    if int(getattr(ctx.opts, "pause", 0) or 0) != 3 or not paths.devmode():
        return False
    f = ctx.state.fight
    if ctx.services.get("start_held") is f:
        return False
    ctx.services["start_held"] = f
    ctx.log.shot(seen.img, "hold_start", png=True)
    ctx.log.event("hold_start")
    ans = console.ask("  测试用：队伍编好了，马上就点「战斗开始」。要看 EX 装备、遗物的话现在去看（只看不改，看完让画面回到这个队伍编组），"
                      "回答 y 接着开打，回答 q 停下：", "y")
    if ans.strip().lower() in ("q", "n", "不", "停"):
        raise Stopped("测试用的「开打前等一等」：你回答了不开打")
    ctx.log.say("      （测试）回答了继续：重新看一眼画面再点「战斗开始」")
    ctx.keep_going()
    return True


# ---------------------------------------------------------------- 特别装备
def on_equip(ctx: Ctx, seen: Seen) -> None:
    """「特别装备设定」：点「自动装备」→ 确认 →「装备确定」。自动装备的结果和现在穿的一样时「装备确定」是灰的，只能点「取消」回去。
    「自动装备」按不下去（点了没反应：队里全是 NPC 练度这类、没有能装的特别装备）：点「取消」回队伍编组，不换特别装备，接着开打。"""
    ed = ctx.services.get("edit")
    if not ctx.services.get("auto_equipped"):
        dead = ctx.services.pop("auto_dead", None)
        if dead is not None and dead[0] is ed:      # 同一次编队里刚点过、没反应（别的编队留下的不算）
            ctx.log.say("      「自动装备」点了没反应（按不下去：比如队里全是 NPC 练度、没有能装的特别装备）：点「取消」回队伍编组，这一队不换特别装备。")
            ctx.log.event("equip_auto_dead", tab=ed.boss_tab if ed is not None else None)
            result = tap_wait(ctx, seen, BOX["equip.cancel"], "取消（「自动装备」按不下去）")
            if took(result) and ed is not None:
                ed.equipped = True
            elif result == "stuck":
                ctx.services["auto_dead"] = dead
            return
        ctx.log.shot(seen.img, "ex_before", png=True)   # 自动装备前后各存一张：核对自动装备把哪件装到了谁身上（开发记录「EX 装备自动装备」）
        if tap_key(ctx, seen, "equip.auto", "自动装备") == "stuck":
            ctx.services["auto_dead"] = (ed,)           # 下一眼还是这一页：点「取消」
        return
    ctx.log.shot(seen.img, "ex_after", png=True)
    lit = ctx.eyes.button_lit(seen.img, BOX["equip.ok"])
    key, label = ("equip.ok", "装备确定") if lit else ("equip.cancel", "取消（装备没有变化，「装备确定」是灰的）")
    if took(tap_key(ctx, seen, key, label)):
        ctx.services.pop("auto_equipped", None)
        if ed is not None:
            ed.equipped = True
        if ctx.opts.keep_team:
            boss = (ed is not None and ed.boss_tab > 0) or ctx.services.get("equip_back") is not None
            if lit or not boss:
                ctx.state.ex_moved = boss


def on_autoequip(ctx: Ctx, seen: Seen) -> None:
    """按游戏内选择确认自动装备设定。每次运行首次见到时记录玩家选项。"""
    if not ctx.services.get("autoequip_checked"):
        ctx.services["autoequip_checked"] = True
        norm = to_norm(seen.img)
        items = [(str(t), tuple(int(v) for v in b), float(sc)) for t, b, sc in ocr.read_items(norm) if float(sc) >= 0.5] if ocr.available() else []
        settings = EXS.autoequip_settings(norm, items)
        ctx.log.say(f"      按游戏内选择自动装备：{EXS.describe_autoequip(settings)}。")
        ctx.log.event("autoequip_settings", **settings)
    if took(tap_key(ctx, seen, "autoequip.ok", "确认（自动装备）")):
        ctx.services["auto_equipped"] = True


UNIT_INFO_MAX = 6            # 编一次队里「角色详情」最多关这么多次，再弹就停下


def on_unit_info(ctx: Ctx, seen: Seen) -> None:
    """「角色详情」：编队时点名单里的人被游戏当成了长按（2026-12-04 真机：按了 0.15 秒也弹出来过）。
    点「确认」关掉，回到「队伍编组」；那一下没上场，编队那边会看出来再点一次。离开「队伍编组」时计数清零（见 reset）。"""
    n = ctx.services.get("unit_info", 0) + 1
    ctx.services["unit_info"] = n
    ctx.log.event("unit_info_closed", n=n)
    if n > UNIT_INFO_MAX:
        raise Halt(f"编这一次队，「角色详情」已经关了 {UNIT_INFO_MAX} 次还在弹，停下（点名单里的人老被当成长按）")
    tap_key(ctx, seen, "unit_info.ok", "确认（关掉「角色详情」：刚才点人被当成了长按）")


PAGES = {
    "dlg_unit_info": Page(on_unit_info),
    "dlg_team": Page(on_team, same_limit=90),
    "dlg_sort": Page(on_sort, stage=INSIDE, same_limit=6),
    "dlg_equip": Page(on_equip, stage=INSIDE),
    "dlg_autoequip": Page(on_autoequip, stage=INSIDE),
}

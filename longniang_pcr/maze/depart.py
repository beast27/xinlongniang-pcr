"""子流程：出发。迷宫首页 →「出发」→ 公会选择 → 公会确认 → 出发奖励 → 开局三人 → 角色加入 → 地图；
还有一局结束回到迷宫首页时的通行证核对、换日以后走回迷宫。

开局三人只问判断模块（只在名单上认得出来的人里挑）。通行证：出发时先扣 1 张，撤退时退回；回到首页时核对没有变少。
"""
from __future__ import annotations

import time

import numpy as np

from longniang_pcr.maze import checkpoint, events, joinreceipt
from longniang_pcr.ops import rules
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.maze.state import CONFIRMED, DEPARTED, INSIDE, LapResult
from longniang_pcr.maze.common import BEAT, halt, names, tap_key, tap_wait, took
from longniang_pcr.maze.loop import Ctx, Page

GUILD_ONE_WAY = 10          # 公会选择页上朝一个方向最多拖这么多次（十个公会、一屏三个，五六次就到头了）
REJOIN_TAPS = 3             # 走回迷宫首页以后点「出发」回原来那一局，最多试这么多次
PASS_PATCH_DIFF = 2.5       # 通行证张数那一小块画面，前后平均差到这个数算「变了」
EFFECT_SAY_GAP = 8.0        # 同一个「迷宫遗物效果」对话框只记一次
OPENING_NAV_TIMEOUT = 30.0  # 刷中后回迷宫，等待较慢的切页和连接提示


# ---------------------------------------------------------------- 迷宫首页
def on_lab_home(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, r = ctx.state, ctx.r
    if s.rejoin and not s.ended and not s.cleared:
        if s.stage >= INSIDE:
            return _resume_lap(ctx, seen)
        # 走回来的时候这一局还没真的开始（开局三人还没选完）：回到首页从头出发。
        # 公会已经确认过的（通行证扣了），点「出发」会直接回到那一局：留着 rejoin，到了地图上照接手处理（不用勾「接着打进行中的一局」）
        s.rejoin, s.stage = s.stage >= CONFIRMED, 0
    if s.stage >= CONFIRMED:
        return _lap_over(ctx, seen)
    if ctx.opts.resume and checkpoint.has_settlement(ctx):
        checkpoint.discard(ctx)
    if ctx.recovery is not None and ctx.recovery.recovering:
        if ctx.entering_opening and ctx.recovery.opened_maze:
            ctx.services.pop("refresh_opening", None)
        if not ctx.services.get("refresh_opening"):
            ctx.recovery.done(seen.res.name)
    if ctx.services.get("refresh_opening"):
        tap_key(ctx, seen, "home.adventure", "冒险（重新打开黎明界刷新开局）", timeout=OPENING_NAV_TIMEOUT,
                opening_navigation=ctx.entering_opening)
        return None
    if not ctx.services.get("prepared_opening"):
        s.passes_before = ctx.eyes.passes(seen.img)
        ctx.services["pass_patch"] = ctx.eyes.pass_patch(seen.img)
    r.log.shot(seen.img, "lab_home_before", png=True)
    block = ""
    if s.passes_before is not None:
        r.log.say(f"      通行证：{s.passes_before} 张。")
        r.log.event("passes", n=s.passes_before, spending=ctx.opts.spend)
        if s.passes_before <= 0:
            block = "通行证是 0 张，出发不了，停下"
    can_reenter = ctx.opts.resume or ctx.services.get("prepared_opening")
    if block and not can_reenter:
        raise Halt(block)
    if block:                                    # 勾了「接着打进行中的一局」：那一局的通行证早就扣过了，先点「出发」看是不是直接回到地图
        ctx.services["pass_block"] = block
        r.log.say("      通行证不够再开一局；先点「出发」确认是否有进行中的一局。")
    if r.tap(seen, BOX["lab_home.go"], "出发") != "changed":
        s.stage = max(s.stage, DEPARTED)
        if ctx.entering_opening:
            r.wait_leave(seen.page, OPENING_NAV_TIMEOUT, opening_navigation=True)
        else:
            r.wait_leave(seen.page)
    return None


def _resume_lap(ctx: Ctx, seen: Seen) -> None:
    """换日 / 掉线以后走回来的，原来那一局还没打完：点「出发」直接回到地图。"""
    s = ctx.state
    s.rejoin_taps += 1
    if s.rejoin_taps > REJOIN_TAPS:
        raise Halt(f"回到迷宫首页以后点了 {REJOIN_TAPS} 次「出发」都没回到原来那一局，停下")
    tap_key(ctx, seen, "lab_home.go", "出发（接着打刚才那一局）")
    ctx.keep_going()


def _lap_over(ctx: Ctx, seen: Seen) -> LapResult:
    """一局结束、回到迷宫首页：核对通行证，交出这一局的结果。"""
    s, r = ctx.state, ctx.r
    r.log.shot(seen.img, "lab_home_after", png=True)
    ok, note = _pass_check(ctx, seen)
    if note:
        r.log.say(f"      通行证：{note}。")
    why = "打完最终首领，已结算" if s.cleared else s.why
    checkpoint.discard(ctx)
    return LapResult(ok=ok, cleared=s.cleared, at_final=s.at_final, restart=s.restart, why=why, pass_note=note,
                     score=s.final_score, actual_score=s.actual_score)


def _pass_check(ctx: Ctx, seen: Seen) -> tuple[bool, str]:
    """通行证对不对得上。读得出数字按数字比（只有变少才算对不上：游戏每天会按时间发一张）；
    读不出来时比那一小块画面（撤退：应该没变；打通：应该变了）。换过日、中途接手的不比。"""
    s = ctx.state
    before = ctx.services.get("pass_patch")
    if ctx.services.get("prepared_opening") and not s.pass_unsure and s.passes_before is not None:
        return rules.passes_ok(s.passes_before, ctx.eyes.passes(seen.img), s.cleared)
    if s.pass_unsure or before is None:
        return True, ""
    now = ctx.eyes.pass_patch(seen.img)
    same = float(np.abs(now.astype(np.int16) - before.astype(np.int16)).mean()) < PASS_PATCH_DIFF
    if not s.cleared and same:                   # 撤退回来、那一小块和出发前一模一样：没变
        return True, ""
    after = ctx.eyes.passes(seen.img)
    if s.passes_before is None or after is None:
        return ((not same) if s.cleared else same), "通行证张数没读出来，按那一小块画面变没变核对的"
    return rules.passes_ok(s.passes_before, after, s.cleared)


def on_home(ctx: Ctx, seen: Seen) -> None:
    _outside_only(ctx, seen)
    ctx.services.pop("refresh_opening", None)
    tap_key(ctx, seen, "home.adventure", "冒险", timeout=OPENING_NAV_TIMEOUT if ctx.entering_opening else 6.0,
            opening_navigation=ctx.entering_opening)


def on_adventure(ctx: Ctx, seen: Seen) -> None:
    _outside_only(ctx, seen)
    ctx.services.pop("refresh_opening", None)
    tap_key(ctx, seen, "adventure.lab", "黎明界迷宫", timeout=OPENING_NAV_TIMEOUT if ctx.entering_opening else 6.0,
            opening_navigation=ctx.entering_opening)


def _outside_only(ctx: Ctx, seen: Seen) -> None:
    """主页、冒险页只在还没出发、或者正在走回迷宫的时候才点。"""
    if ctx.state.stage >= DEPARTED and not (ctx.state.rejoin or ctx.entering_opening):
        halt(ctx, seen, f"unexpected_{seen.page}", f"一局打到一半却到了「{seen.res.name}」，这一步前面发生了什么没看到，停下")


# ---------------------------------------------------------------- 公会选择
def on_guild_select(ctx: Ctx, seen: Seen) -> None:
    if ctx.services.get("prepared_opening"):
        halt(ctx, seen, "opening_not_loaded", "模拟器没有加载刷到的一局。请确认是同一账号，重新打开黎明界后点「接着打」")
    if ctx.services.get("resume_only"):
        halt(ctx, seen, "no_lap_to_resume", "游戏里没有可以续打的一局。请回到迷宫首页再点「开始」刷开局")
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    if s.rejoin and s.stage >= INSIDE:
        raise Halt("回到迷宫以后点「出发」到了公会选择页，说明原来那一局已经不在了，停下")
    if ctx.services.get("pass_block"):           # 没有进行中的一局，通行证又不够开新的
        raise Halt("没有进行中的一局可以接着打；" + ctx.services["pass_block"])
    ctx.keep_going()                             # 在这一页上拖着找公会是正常的，不算原地不动
    btn = ctx.eyes.guild_button(seen.img, s.guild)
    if btn is not None:
        t.guild_swipes = t.guild_nudges = t.guild_turns = t.guild_blank = 0
        t.guild_dir, t.guild_view = -1, None
        tap_wait(ctx, seen, btn, f"{s.guild} 的「选择」")
        return
    if not ctx.eyes.can_read():
        halt(ctx, seen, "guild_not_found", f"公会选择页上这一屏没看到「{s.guild}」，这台电脑又没有读字的组件，没法拖着找。请先把它滑到看得见的位置")
    view = ctx.eyes.guild_names(seen.img)
    if not view:                                 # 一个名字都没读出来：可能刚拖完画面还在动，多看两眼
        t.guild_blank += 1
        if t.guild_blank > 3:
            halt(ctx, seen, "guild_not_found", f"公会选择页上一个公会的名字都没读出来，没法找「{s.guild}」，停下")
        r.pause(0.6 + BEAT)
        return
    t.guild_blank = 0
    edge = view.get(s.guild)
    if edge is not None and t.guild_nudges < 4:  # 名字露出来了、但卡片只露出半张：朝那边拖一小段把它拖进来
        t.guild_nudges += 1
        t.guild_view = None
        a, b = ((440.0, 330.0), (760.0, 330.0)) if edge < 640 else ((840.0, 330.0), (520.0, 330.0))
        r.swipe(seen, a, b, f"「{s.guild}」只露出半张，往{'右' if edge < 640 else '左'}拖一点把它拖进来", duration=0.4)
        r.pause(0.8 + BEAT)
        return
    _drag_guilds(ctx, seen, view)


def _drag_guilds(ctx: Ctx, seen: Seen, view: dict[str, float]) -> None:
    """这一屏没有要找的公会：公会横着排成一长条。朝一边拖着找；拖完和拖之前一模一样 = 这边到头了，掉头；两头都到过还没有才算找不到。"""
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    same = t.guild_view is not None and set(view) == set(t.guild_view) and all(abs(view[k] - t.guild_view[k]) <= 30.0 for k in view)
    if same or t.guild_swipes >= GUILD_ONE_WAY:
        t.guild_turns += 1
        if t.guild_turns >= 2:
            halt(ctx, seen, "guild_not_found", f"公会选择页上左右两头都拖到了，没找到「{s.guild}」，停下")
        r.log.say(f"      {'右' if t.guild_dir < 0 else '左'}边到头了，没有「{s.guild}」，掉头去另一边找。")
        t.guild_dir, t.guild_swipes = -t.guild_dir, 0
    t.guild_swipes += 1
    t.guild_view = view
    left = t.guild_dir < 0
    a, b = ((1000.0, 330.0), (520.0, 330.0)) if left else ((440.0, 330.0), (920.0, 330.0))
    r.swipe(seen, a, b, f"这一屏没有「{s.guild}」，往{'左' if left else '右'}拖（第 {t.guild_swipes} 次）", duration=0.5, hold_end=0.25)
    r.pause(0.8 + BEAT)


def on_guild_confirm(ctx: Ctx, seen: Seen) -> None:
    if ctx.r.tap(seen, BOX["guild_confirm.go"], "出发（会先扣 1 张通行证，撤退时退回）") != "changed":
        checkpoint.discard(ctx)
        ctx.state.stage = max(ctx.state.stage, CONFIRMED)
        ctx.r.wait_leave(seen.page)


def on_depart_reward(ctx: Ctx, seen: Seen) -> None:
    tap_key(ctx, seen, "depart_reward.close", "关闭")


def on_relic_effect(ctx: Ctx, seen: Seen) -> None:
    """「迷宫遗物效果」：手里某件遗物生效、送了东西。记一笔，点「关闭」。"""
    t = ctx.state.tmp
    if time.time() - t.effect_said > EFFECT_SAY_GAP:
        t.effect_said = time.time()
        what = ctx.eyes.dialog_text(seen.img)
        ctx.log.say("      迷宫遗物效果" + (f"：{what}" if what else "（有遗物生效，送了东西）"))
        ctx.log.event("relic_effect", text=what)
    tap_key(ctx, seen, "depart_reward.close", "关闭（迷宫遗物效果）")


# ---------------------------------------------------------------- 开局三人
def on_pick3(ctx: Ctx, seen: Seen) -> None:
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    if s.stage < CONFIRMED:                      # 一开始游戏就停在一局刚出发、还没选开局三人的地方
        if not ctx.opts.resume:
            halt(ctx, seen, "running_lap", "游戏停在一局刚出发的「角色选择」上，这一次没点「接着打」，不动它，停下")
        ctx.log.say("      有一局刚出发、还没选开局三人：从这里接手（是哪个公会没看到，按这一次要打的公会来选人）。")
        s.stage, s.took_over, s.pass_unsure = CONFIRMED, True, True
    n = ctx.eyes.pick3_count(seen.img)
    if n is None:
        halt(ctx, seen, "pick3_count_unreadable", "「角色选择」右上角的已选人数没认出来，停下")
    ctx.keep_going()
    if n >= 3:
        if r.tap(seen, BOX["pick3.invite"], "去邀请") != "changed":
            s.stage = INSIDE
            r.wait_leave(seen.page)
        return
    seats = ctx.eyes.pick3_seats(seen.img)
    read_sort = getattr(type(ctx.eyes), "formation_sort", None)
    if callable(read_sort) and getattr(s, "opening_formation_sort", None) is None:
        observed_sort = read_sort(ctx.eyes, seen.img, "opening")
        if observed_sort is not None:
            s.opening_formation_sort = observed_sort
            ctx.log.event("team_formation_sort", view="opening", order=observed_sort)
    if t.opening is None:
        t.opening = _ask_opening(ctx, seen, seats)
    by_unit = {seat.unit: seat for seat in seats if seat.unit is not None}
    want = t.opening[n]
    if want not in by_unit:
        halt(ctx, seen, "pick3_card_lost", f"判断模块选的「{ctx.eyes.names.name(want)}」在名单上找不到了，停下")
    r.tap(seen, by_unit[want].tap_box, f"开局第 {n + 1} 人：{ctx.eyes.names.name(want)}", think=True)
    r.pause(BEAT)


def _ask_opening(ctx: Ctx, seen: Seen, seats: list) -> list[int]:
    """问判断模块开局带哪三个人（只在名单上认得出来的人里挑），记一条选择记录。"""
    s = ctx.state
    known = list(dict.fromkeys(seat.unit for seat in seats if seat.unit is not None))
    if len(known) < len(seats):
        ctx.log.say(f"      名单上 {len(seats)} 张卡里有 {len(seats) - len(known)} 张没认出来，不在候选里。")
    if len(known) < 3:
        halt(ctx, seen, "pick3_unknown", f"开局名单上认得出来的角色只有 {len(known)} 个，不够 3 个，停下")
    ans = ctx.judge.opening(s.guild, ctx.cfg["maze"]["start_coins"], only=known)
    trio = ans.teams[0]
    ctx.log.say(f"      开局三人（判断模块）：{names(ctx, trio)}。{ans.reason}")
    ctx.log.event("choice", **events.choice(种类="开局", 层=1, 候选=known, 选=trio, 谁定的="判断模块", 模拟=ans.sims, 理由=ans.reason, 耗时=ans.seconds))
    return list(trio)


# ---------------------------------------------------------------- 角色加入
def on_join_splash(ctx: Ctx, seen: Seen) -> None:
    ctx.r.tap(seen, BOX["splash.any"], "点一下翻过登场画面")
    ctx.r.pause(BEAT)


def on_join(ctx: Ctx, seen: Seen) -> None:
    """「角色加入」：每一行是谁，当场记进名单；然后点对话框外面关掉。"""
    s, t = ctx.state, ctx.state.tmp
    read_view = getattr(ctx.eyes, "join_view", None)
    receipt = view = None
    if read_view is not None:
        receipt = ctx.services.get("join_receipt")
        if receipt is None:
            receipt = ctx.services["join_receipt"] = joinreceipt.Receipt(read_view)
        view = receipt.stable(ctx, seen)
        if view is None:
            return
        if t.join_done and not joinreceipt.same_view(receipt.handled, view):
            # 同一个标题，实际已经换成下一份名单。不能拿上一框的「已记账」继续关。
            t.join_done, t.join_tries = False, 0
    if not t.join_done:
        rows = ctx.eyes.joined(seen.img)
        if (not rows or any(row.unit is None for row in rows)) and t.join_tries < 2:   # 对话框还在弹出来，字没显示全
            t.join_tries += 1
            ctx.r.pause(0.4)
            ctx.keep_going()
            return
        if receipt is not None:
            rows = receipt.collect(ctx, seen, view, rows)
            if rows is None:
                return
        batch = ctx.services.get("recruit_commits", [])
        known_rows = [row.unit for row in rows if row.unit is not None]
        chosen = {unit for unit, _added in batch if unit is not None}
        complete = bool(batch) and len(rows) == len(batch)
        mismatch = complete and len(known_rows) == len(rows) and not chosen <= set(known_rows)
        if mismatch:
            # 只在同一完整聚合对话、连续两次读到相同明细时校准错误的临时条目；
            # 一次 OCR 抖动或仅看见最后一人的对话不足以认定前面角色并没有加入。
            observed = tuple(known_rows)
            stable = (ctx.services.get("join_recheck") == observed and len(set(known_rows)) == len(rows))
            if not stable and t.join_tries < 4:
                ctx.services["join_recheck"] = observed
                t.join_tries += 1
                ctx.r.pause(.4)
                ctx.keep_going()
                return
            if stable:
                removed = []
                for unit, added in batch:
                    if added and unit not in known_rows and unit in s.roster:
                        s.roster.remove(unit)
                        if unit in s.borrowed:
                            s.borrowed.remove(unit)
                        removed.append(unit)
                ctx.log.event("join_reconciled", removed=removed, granted=known_rows)
            else:
                ctx.log.event("join_reconcile_uncertain", grants=len(batch), rows=len(rows))
            s.roster_hands = -1       # 下次编队重新读名单；不把局部猜测当成已核实。
        borrowed_of = ctx.services.get("expected_borrowed")
        for unit in known_rows:
            borrowed = bool(borrowed_of(unit)) if borrowed_of is not None else False
            s.join(unit, borrowed=borrowed)
        unknown = len(rows) - len(known_rows)
        partial_receipt = bool(batch) and len(rows) < len(batch) or bool(receipt and receipt.partial)
        if partial_receipt:
            # 可能只看见最后一行，确认过的领取仍真实存在。部分未知行不是额外的人。
            unknown = 0
            s.roster_hands = -1
            s.synced = False
            ctx.log.event("join_reconcile_uncertain", grants=len(batch), rows=len(rows))
        elif batch:
            # 回执完整（或实际出现更多行）时，以已确认身份与回执身份的并集去重。
            # 超过已确认数量且无身份的行才是新增未知；已知额外身份仍按实际回执加入。
            known = chosen | set(known_rows)
            if unknown and len(known) > len(rows):
                s.roster_hands = -1
                ctx.log.event("join_reconcile_uncertain", grants=len(batch), rows=len(rows))
            unknown = min(unknown, max(0, len(rows) - len(known)))
        pending = ctx.services.get("reward_unverified", [])
        ctx.services["reward_unverified"] = [(kind, page) for kind, page in pending if kind != "选人"]
        for _ in range(unknown):
            s.join(None)
        ctx.services.pop("recruit_commits", None)
        ctx.services.pop("join_recheck", None)
        t.join_done = True
        if receipt is not None:
            receipt.committed(view)
        if unknown or not rows:
            s.roster_hands = -1
            s.synced = False
        got = [row.unit for row in rows if row.unit is not None]
        if got:
            ctx.log.say(f"      加入的角色：{names(ctx, got)}。")
        if len(got) < len(rows):
            guess = [row.guess for row in rows if row.unit is None and row.guess]
            ctx.log.shot(seen.img, "join_unknown", png=True)
            ctx.log.say(f"      「角色加入」里有 {len(rows) - len(got)} 行没认出来" + (f"（读到的是 {'、'.join(guess)}）" if guess else "") + f"，结合已确认的招募，本次新增 {unknown} 个未知角色。")
        ctx.log.event("joined", units=[row.unit for row in rows], guesses=[row.guess for row in rows],
                      borrowed=[u for u in got if u in s.borrowed],
                      confirmed_picks=[unit for unit, _added in batch], unresolved=unknown, partial_receipt=partial_receipt)
        if ctx.judge is not None:
            ctx.judge.precompute(s, single=ctx.opts.boss3)
    if receipt is None:
        return  # 只有名单、没有可核验的当前画面时，可以记账但不代点。
    progress = receipt.changed(view)
    result = tap_key(ctx, seen, "dialog.outside", f"点对话框外面关掉「{seen.res.name}」",
                     same_content=receipt.current(view), progress=progress)
    if took(result) and progress.confirmed is not None:
        ctx.log.event("join_receipt_changed", previous_rows=len(view[0]), next_rows=len(progress.confirmed[0]))
        ctx.keep_going()
    # 即使反馈 tapped，也保留已入账的签名；换框须由下一张稳定画面证明。


def on_items(ctx: Ctx, seen: Seen) -> None:
    """「获得道具」：上面写着遗物名字的话当场记下（读得出名字才记得了），然后点对话框外面关掉。"""
    s, t = ctx.state, ctx.state.tmp
    if s.stage >= INSIDE and not t.items_read:
        t.items_read = True
        note_relics(ctx, ctx.eyes.relic_names_in(seen.img) or [])
        pending = ctx.services.get("reward_unverified", [])
        if any(kind == "印记" for kind, _ in pending):
            t.mark_wait_until = time.monotonic() + 4.0
        ctx.services["reward_unverified"] = [(kind, page) for kind, page in pending if kind not in ("选遗物", "印记")]
    if took(tap_key(ctx, seen, "dialog.outside", f"点对话框外面关掉「{seen.res.name}」")):
        t.items_read = False


def note_relics(ctx: Ctx, found: list[int]) -> None:
    """对话框上读到的遗物记进清单（已经记过的不重复记）。"""
    s = ctx.state
    table = getattr(ctx.eyes, "relic_table", None) or {}
    new = []
    for rid in found:
        row = table.get(rid) or {}
        if s.name_relic(rid, row.get("系列"), row.get("标记")):
            new.append(rid)
    if new:
        ctx.log.say("      记下遗物：" + "、".join(str((table.get(r) or {}).get("名字") or r) for r in new) + "。")
        ctx.log.event("relics", gained=new, total=len(s.relics))


# ---------------------------------------------------------------- 换日
def on_daychange(ctx: Ctx, seen: Seen) -> None:
    """「日期变更」：国服每天 5 点换日，点「确认」游戏退回标题画面。勾了「换日 / 掉线后自己走回迷宫」才点。"""
    s, rec = ctx.state, ctx.recovery
    ctx.log.event("daychange", stage=s.stage, moves=len(s.moves))
    if rec is None or not rec.on:
        halt(ctx, seen, "daychange", "游戏换日了（每天 5 点）：点「确认」以后会回到标题画面。这一次没勾「换日 / 掉线后自己走回迷宫」，所以停在这里")
    if not rec.can_see():
        halt(ctx, seen, "daychange", "游戏换日了，但这台电脑上读字的组件不可用，看不出标题画面和公告上写的是什么，不敢往回走，停下")
    rec.begin("游戏换日了（每天 5 点）")
    s.rejoin, s.pass_unsure = True, True         # 这一局还没真的开始的，回到迷宫首页时从头出发（见 on_lab_home）
    if getattr(getattr(ctx, "opts", None), "fast_mode", False):
        s.invalidate_fast_inputs()
    tap_key(ctx, seen, "daychange.ok", "确认（日期变更：游戏会回到标题画面）")
    ctx.keep_going()


PAGES = {
    "lab_home": Page(on_lab_home),
    "home": Page(on_home),
    "adventure": Page(on_adventure),
    "guild_select": Page(on_guild_select, stage=DEPARTED),
    "dlg_guild_confirm": Page(on_guild_confirm, stage=DEPARTED),
    "dlg_depart_reward": Page(on_depart_reward, stage=CONFIRMED),
    "dlg_relic_effect": Page(on_relic_effect, stage=CONFIRMED),
    "dlg_pick3": Page(on_pick3, same_limit=10),
    "join_splash": Page(on_join_splash, stage=CONFIRMED, same_limit=8),
    "dlg_join": Page(on_join, stage=CONFIRMED, same_limit=6),
    "dlg_items": Page(on_items, stage=CONFIRMED, same_limit=6),
    "dlg_daychange": Page(on_daychange),
}

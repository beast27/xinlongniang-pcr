"""子流程：战斗。战斗准备（认敌人）→ 编队（team.py）→ 战斗中 → WIN! / 战斗失败。

战斗里只做两件事：把「立即发动」（全 SET）和四倍速点开，然后等结果；别的什么都不点。
输了换队重打：输过的队记在这一场上，问判断模块时排除；重打次数用完还没过就撤退重开。
每打完一次（赢、输都算）写一条固定格式的战斗记录。
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field, replace

from longniang_pcr.ui import console
from longniang_pcr.maze import events
from longniang_pcr import paths
from longniang_pcr.ops import afk, rules
from longniang_pcr.judge import BATTLE_CN
from longniang_pcr.judge.search import SEEDS
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.maze.state import INSIDE, Fight
from longniang_pcr.ops.vision.battle import LIMIT
from longniang_pcr.maze import openingmap, team, extreme_id
from longniang_pcr.maze.common import halt, names, tap_key, tap_wait
from longniang_pcr.maze.loop import Ctx, Page

WIN_PAGES = ("win_crown", "win", "win_next")
LOSE_PAGES = ("defeat", "defeat_next", "defeat_relic")
SET_TAPS = 2                # 「立即发动」是个开关：点一次没亮再补一次，还不亮就不再点
SPEED_TAPS = 3              # 倍速点一下换一档，三档转一圈
OFF_LOOKS = 2               # 连着这么多次看到「没开」才点（放大招的一瞬间按钮会被盖住）
TICK = 20.0                 # 计时器这么久没动过 = 不在走了
LOST_SIGHT = 25.0           # 战斗中连着这么久都是不认识的画面：交回主流程看是不是弹窗
PAUSE_NAME = "战斗暂停菜单"      # 暂停菜单在页面表里没有（认出来是「不认识的对话框」）：记录里按这个名字写，免得看着像出了怪事
PAUSE_LOOK = 2.0            # 战斗中不认识的画面停了这么久：读一下字，是暂停菜单（主菜单）就点「返回」接着打（隔这么久读一次）
GONE = 60.0                 # 离开战斗画面这么久还没出结果就停
MID_EVERY = 0.5             # 极难 / 首领战里隔这么久存一张打着的画面（事后看谁死了、首领身上挂着什么），一场最多 MID_MAX 张
MID_MAX = 240
HP_EVERY = 2.0              # 隔这么久读一次敌人还剩多少血（只读画面顶上那行数，不点任何东西）
HP_KEEP = 2.0               # 记进事件里的血量样本隔这么久留一个
HP_DROP = 0.25              # 两次读数之间掉了总血量的这么多以上、或者反而涨了（HP_UP 以上）：多半是读错了，要连着两次读到差不多的数才算
HP_UP = 0.02
HP_NEAR = 0.10              # 「差不多」= 相差不到总血量的这么多
ENEMY_TRIES = 2
WIN_BUTTON_TIMEOUT = 15.0   # 只限制等待上限；看到按钮即返回，不给点击额外加延迟。


# ---------------------------------------------------------------- 战斗准备

def _named(seen: Seen, name: str) -> Seen:
    """同一眼画面，换个名字写进记录（页面表里没有的画面用）。"""
    try:
        return replace(seen, res=replace(seen.res, name=name))
    except (TypeError, AttributeError):        # 不是那种「一眼」（测试里的替身）：原样用
        return seen


def _tap_ready(ctx: Ctx, seen: Seen, button: str, label: str) -> None:
    """只点本帧确实匹配的地图或挑战。新版中间的「跳过」不是回地图。"""
    def target(frame):
        if frame.page != "battle_ready" or frame.res.wait or frame.res.busy:
            return None
        hits = frame.res.hits
        maps = [k for k in ("ready_map", "ready_map_round") if k in hits]
        if len(maps) != 1 or "ready_fight" not in hits:
            return None
        key = {"map": maps[0], "fight": "ready_fight"}[button]
        x, y = hits[key][1]                 # PageBook 返回归一化的模板左上角
        h, w = ctx.r.book.tmpl[key].shape[:2]
        return maps[0], (x + w / 4, y + h / 4, w / 2, h / 2)

    hit = target(seen)
    if hit is None:
        ctx.log.event("ready_target_missing", button=button)
        return
    layout, box = hit

    def same_button(again):
        fresh = target(again)
        return (fresh is not None and fresh[0] == layout
                and all(abs(a - b) <= 4 for a, b in zip(fresh[1][:2], box[:2])))

    tap_wait(ctx, seen, box, label, same_content=same_button)


def on_ready(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    if s.stage < INSIDE:                         # 一开始游戏就停在一局的战斗准备上：先回地图，从地图接手
        if not ctx.opts.resume:
            halt(ctx, seen, "running_lap", "游戏停在一局进行中的「战斗准备」上，这一次没勾「接着打进行中的一局」，停下")
        _tap_ready(ctx, seen, "map", "查看地图（接着打进行中的一局：先回地图）")
        return
    if s.retreat:                                # 已经决定撤退：不打这一场，回地图撤
        _tap_ready(ctx, seen, "map", "查看地图（不打这一场，回地图撤退）")
        return
    if s.took_over and not ctx.services.get("resume_checked") and s.fight is None:
        _tap_ready(ctx, seen, "map", "查看地图（核对本局续打记录）")
        return
    f = s.fight
    if f is None or f.result is True:            # 不是从地图上走过来的（事件里打起来的那种）：从画面上的敌人看是哪种战斗
        f = s.fight = _guess_fight(ctx, seen)
    if not f.enemy_read and not _read_enemy(ctx, seen, f):
        ctx.keep_going()
        return
    if not s.relics_trusted():                   # 走到这里遗物清单还拿不准（正常情况下地图上已经重读过了）：不带着它问判断模块
        halt(ctx, seen, "relics_unsure", f"要开打了，但遗物清单拿不准（地图上写着 {s.hud.relics} 件，我记的是 {len(s.relics)} 件"
             + ("，接手以后还没核对过" if s.took_over and not s.relics_seen else "") + "），停下")
    team.pre_route(ctx, enemy_quest=f.quest if f.kind == "extreme" and f.quest and not f.attempt else None)
    reopening = "team_reopen" in ctx.services
    team.reset(ctx, preserve_reopens=reopening or bool(ctx.services.get("team_reopens")))
    _tap_ready(ctx, seen, "fight", "挑战（重新编队）" if reopening else "挑战")


def _guess_fight(ctx: Ctx, seen: Seen) -> Fight:
    """没看到是怎么走到这一场的：从画面上的敌人猜是哪种战斗。认不出敌人就当普通战斗（问这一层的通用队）。"""
    got = ctx.eyes.enemy(seen.img) or {}
    where = (ctx.eyes.enemies.get(got.get("name")) or {}).get("where", "") if got.get("name") else ""
    kind = "boss" if where.startswith("boss") else "extreme" if where == "extreme" else "normal"
    how = "画面上的敌人"
    if not where:
        title = ctx.eyes.ready_kind(seen.img)    # 页面左上角写着「首领战格子」「战斗格子（极难）」
        hint = ctx.state.tmp.pending_kind        # 刚在地图上点的那一格看着是什么（接手时点的是人物站着的那一格）
        if title in BATTLE_CN:
            kind, how = title, "页面左上角的标题"
        elif hint in BATTLE_CN:
            kind, how = hint, "地图上那一格的样子"
    ctx.log.say(f"      到了「战斗准备」，但没看到是从哪一格走过来的：按{how}当作{BATTLE_CN[kind]}。")
    ctx.log.event("fight_guessed", battle=kind, enemy=got.get("name"))
    t = ctx.state.tmp
    m = ctx.state.area_map
    mapped = m.kind(ctx.state.col + 1, t.pending_ly) if m is not None and t.pending_ly is not None else None
    return Fight(kind=kind, score_tile=kind in ctx.state.score_wins and kind in (mapped, t.pending_kind))


def _read_enemy(ctx: Ctx, seen: Seen, f: Fight) -> bool:
    """认一下这一场打的是谁，对上判断模块的关卡。返回 False = 名字还没显示出来，等一下再看。"""
    s = ctx.state
    got = ctx.eyes.enemy(seen.img) or {}
    if got.get("bar") and not got.get("name") and f.enemy_tries < ENEMY_TRIES:     # 血条有了、名字没认出来：画面可能还在淡入
        f.enemy_tries += 1
        ctx.r.pause(0.4)
        return False
    f.enemy_read = True
    name = got.get("name")
    may_act = True
    if f.kind == "extreme" and got.get("bar") is False:
        # 认出重复出现的装置不等于确认关卡，即使旧别名表只选到一个主敌。
        visual, feature, may_act = extreme_id.identify(ctx, seen, s.area, name)
        name = feature or name
    else:
        visual = ctx.judge.quest_of(f.kind, s.area, name) if name and f.kind != "normal" else None
    shadow = ctx.services.pop("opening_quest_shadow", None)
    if shadow is not None and shadow[0] is f:
        from longniang_pcr.maze.openingmap import quest_for
        judge = ctx.judge
        quest = (quest_for(judge.gd, shadow[1], f.kind, s.area, judge.difficulty)
                 if shadow[1] and getattr(judge, "gd", None) is not None else None)
        ctx.log.event("opening_quest_shadow", area=s.area, col=s.col, battle=f.kind, game_quest=shadow[1],
                      simulator_quest=quest, visual_quest=visual, match=quest == visual if quest and visual else None)
        counts = ctx.services.setdefault("opening_shadow_counts", {}).setdefault(
            f.kind, {"provided": 0, "mapped": 0, "seen": 0, "compared": 0, "matched": 0})
        counts["seen"] += 1
        counts["provided"] += bool(shadow[1])
        counts["mapped"] += bool(quest)
        counts["compared"] += bool(quest and visual)
        counts["matched"] += bool(quest and quest == visual)
    if f.kind == "normal":                       # 普通战斗的小怪在很多关里都出现，靠名字对不上关卡：问这一层的通用队
        ctx.log.event("enemy", battle=f.kind, name=name, quest=None)
        return True
    snapshot = s.opening_bosses.get(s.area) if f.kind == "boss" else None
    if snapshot:
        revision, _ = ctx.services.get("opening_boss_handoff", (None, None))
        account_ok = openingmap.current_account(revision)
        conflict = name and name != snapshot[1] and visual != snapshot[0]
        if not account_ok or conflict:
            ctx.log.event("opening_boss_invalidated", area=s.area, snapshot_name=snapshot[1], snapshot_quest=snapshot[0],
                          visual_name=name, visual_quest=visual, why="战前视觉冲突" if conflict else "账号归属无法核对")
            areas = [s.area] if account_ok else list(s.opening_bosses)
            for area in areas:
                quest, _ = s.opening_bosses.pop(area)
                ctx.judge.invalidate_boss(s.game_id, quest)
            f.teams, f.reserve = [], []
            if name:
                s.bosses[0 if s.area == 3 else 1] = name
            snapshot = None
        else:
            name, visual = snapshot[1], snapshot[0]
    if not name and f.kind == "boss":            # 战前没认出，回退到本局进度条看到的首领
        name = s.bosses[0 if s.area <= 3 else 1]
        if name:
            ctx.log.say(f"      首领战的页面上认不出是谁，开局看过这一局的{'区域 3 首领' if s.area <= 3 else '最终首领'}是 {name}，按它来。")
            ctx.log.shot(seen.img, "enemy_lineup")
            visual = ctx.judge.quest_of(f.kind, s.area, name)
    f.enemy = name
    f.quest = visual
    if name and f.quest:
        ctx.log.say(f"      敌人：{name}（{BATTLE_CN[f.kind]}）。")
    elif name:
        ctx.log.say(f"      敌人：{name}（{BATTLE_CN[f.kind]}），但判断模块的关卡表里对不上这一层的这个敌人：问这一层的通用队。")
    else:
        ctx.log.shot(seen.img, "enemy_unknown", png=True)
        read = f"读到的字是「{got['text']}」" if got.get("text") else "名字没读出来"
        ctx.log.say(f"      这一场（{BATTLE_CN[f.kind]}）认不出是哪个敌人（{read}）：问这一层的通用队。画面已记录到截图日志缓存。")
    ctx.log.event("enemy", battle=f.kind, name=name, quest=f.quest, how=got.get("how"), text=got.get("text"), bar=got.get("bar"),
                  source="snapshot" if snapshot else "visual")
    return may_act


# ---------------------------------------------------------------- 战斗中
@dataclass
class Buttons:
    """战斗里那两个按钮点到哪了。"""
    taps: dict[str, int] = field(default_factory=lambda: {"set": 0, "speed": 0})
    off: dict[str, int] = field(default_factory=lambda: {"set": 0, "speed": 0})
    gave_up: set[str] = field(default_factory=set)
    done: bool = False
    shot: bool = False                           # 这一场打着的画面存过一张了


BUTTON_SPECS = (("set", rules.BATTLE_TAPS[0], "battle.set", SET_TAPS), ("speed", rules.BATTLE_TAPS[1], "battle.speed", SPEED_TAPS))


def _calib_slow() -> bool:
    """开发用：tools/dev/calib.json 里写了 {"slow": true} 时，这一场用一倍速打（校准引擎要把屏幕上的数字和血条、TP 条一帧一帧对出来，
    四倍速两秒多才存到一帧，太粗）。只动速度按钮（规矩里允许点的两个按钮之一）；文件不在、发布版里没有 tools/dev 都等于没写。"""
    if os.environ.get("LNPCR_NO_DEV"):               # 自测时不看开发用的开关（tests/support.py 里设的）
        return False
    try:
        raw = json.loads((paths.PROJECT_ROOT / "tools" / "dev" / "calib.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and bool(raw.get("slow"))


def _press_buttons(ctx: Ctx, seen: Seen, b: Buttons) -> None:
    """「立即发动」（全 SET）和四倍速：没开的点开。一次只点一个，点完重新看；都开着了（或者点不开）以后就不再管。"""
    state = ctx.eyes.battle_buttons(seen.img)
    if state is None:
        ctx.log.say("      认不了战斗里的按钮（缺「开着」的样子），全 SET 和四倍速不点，只等结果。")
        b.done = True
        return
    if "speed" not in b.gave_up and _calib_slow():
        # 校准用的一倍速：速度按钮是 1 → 2 → 4 → 1 轮着换的，只认得出「四倍速亮着」。亮着就点一下回到一倍速；
        # 没亮（上一场校准留下的一倍速）就不碰它——这样从第一秒起就是一倍速，开场那几秒也能一帧一帧存下来
        b.gave_up.add("speed")
        ctx.log.event("battle_button", key="speed", result="calib_slow", was_fast=bool(state.get("speed")))
        if state.get("speed"):
            ctx.log.say("      ！校准用：这一场用一倍速打（tools/dev/calib.json），速度按钮从四倍速再点一下回到一倍速。")
            ctx.r.tap(seen, BOX["battle.speed"], f"{rules.BATTLE_TAPS[1]}（校准：切回一倍速）")
            ctx.r.pause(0.6)
            return
        ctx.log.say("      ！校准用：这一场不开四倍速（tools/dev/calib.json），速度按钮现在没亮着，不碰它。")
    for key, label, box, limit in BUTTON_SPECS:
        if state.get(key) or key in b.gave_up:
            b.off[key] = 0
            continue
        b.off[key] += 1
        if b.off[key] < OFF_LOOKS:
            return
        if b.taps[key] >= limit:
            b.gave_up.add(key)
            ctx.log.shot(seen.img, f"battle_{key}_stuck", png=True)
            ctx.log.say(f"      「{label}」点了 {limit} 次还是没亮，不再点了，接着等结果。画面已记录到截图日志缓存。")
            ctx.log.event("battle_button", key=key, result="gave_up", scores=state.get("scores"))
            continue
        if b.taps[key] == 0:
            ctx.log.shot(seen.img, f"battle_{key}_off", png=True)
        b.taps[key] += 1
        b.off[key] = 0
        ctx.log.event("battle_button", key=key, n=b.taps[key], scores=state.get("scores"))
        ctx.r.tap(seen, BOX[box], f"{label}（没开，点开）")
        ctx.r.pause(0.6)
        return
    b.done = True


def _cap(ctx: Ctx, f: Fight) -> tuple[float, int]:
    """这场战斗最多等多久。battle_timeout 是一队的时间：首领战派了几队就乘几（一队打完下一队接着上，中间不出 WIN!）。"""
    teams = max(1, len(f.teams)) if f.kind == "boss" else 1
    return float(ctx.cfg["maze"]["battle_timeout"]) * teams, teams


def on_battle(ctx: Ctx, seen: Seen) -> None:
    """战斗中：把全 SET 和四倍速点开，然后只等结果。打太久、画面一直不认识就停。"""
    s, r = ctx.state, ctx.r
    f = s.fight
    if f is None:                                # 接手时就在战斗里：不知道是哪一场，照样等它打完
        f = s.fight = Fight(kind="")
        ctx.log.say("      接手时已经在战斗里了：不知道这是哪一场，等它打完。")
    f.result, f.logged = None, False
    team.pre_route(ctx)
    preparing = ctx.judge is not None and bool(ctx.judge.prepare_retry(s, single=team.is_single(ctx)))
    ctx.log.say("      …战斗中，等它打完" + ("（判断模块趁这段时间跑正常判断：万一打输了，重打用它的结果）" if preparing else ""))
    ctx.log.event("battle_start", battle=f.kind, enemy=f.enemy, attempt=f.attempt, retry_prep=preparing)
    t0 = last_battle = last_tick = time.time()
    f.started = f.started or t0
    cap, teams = _cap(ctx, f)
    buttons, last_tm, left, lost_since, other, said_long = Buttons(), None, None, None, 0, False
    hp_at, hp_kept, hp_curve, hp_odd = 0.0, -HP_KEEP, [], None
    mid_at, mids = t0, 0
    pause_at = 0.0
    f.hp = None
    cur = seen
    while True:
        r.check()
        now = time.time()
        page = cur.page
        if page in WIN_PAGES or page in LOSE_PAGES:
            if hp_curve:
                ctx.log.event("battle_hp", battle=f.kind, enemy=f.enemy, quest=f.quest, attempt=f.attempt, top=f.hp_top, curve=hp_curve[-200:])
            _finish(ctx, f, page in WIN_PAGES, now - t0, LIMIT - left if left is not None else None, waived=page == "defeat_next")
            return
        known = cur.res.known
        lost_since = None if known else (lost_since or now)
        if lost_since is not None and now - lost_since >= PAUSE_LOOK and now - pause_at >= PAUSE_LOOK:
            pause_at = now
            act = afk.battle_pause(afk.read_screen(cur.img))
            if act is not None:                  # 暂停菜单（有人点了「菜单」、游戏切到后台又回来）：点「返回」接着打（2026-12-04 你定的）
                ctx.log.say("      …战斗暂停了（游戏弹出了「主菜单」）：点「返回」接着打。")
                ctx.log.event("battle_resume", seconds=round(now - t0, 1))
                r.tap(_named(cur, PAUSE_NAME), act.box, act.label)
                lost_since, last_battle = None, now
                r.pause(0.5)
                cur = r.look()
                continue
        if lost_since is not None and now - lost_since > LOST_SIGHT:
            ctx.log.say(f"      …战斗画面换成了一个不认识的画面，已经 {LOST_SIGHT:.0f} 秒了：交回去看是不是弹窗")
            ctx.log.event("battle_end", seconds=round(now - t0, 1), result="unknown")
            return
        if page == "battle":
            last_battle, other = now, 0
            tm = ctx.eyes.timer(cur.img)         # 四倍速、放大招动画时现实秒数说明不了打了多久；计时器才是真的
            if tm is not None and tm != last_tm:
                last_tm, last_tick = tm, now
            if tm is not None and (left is None or tm <= left):
                left = tm
            if f.kind != "normal" and mids < MID_MAX and now - mid_at >= MID_EVERY:
                mid_at, mids = now, mids + 1
                ctx.log.shot(cur.img, f"battle_mid_{f.kind}")
            if now - hp_at >= HP_EVERY and f.kind != "normal":
                hp_at = now
                got = ctx.eyes.enemy_hp(cur.img, f.hp_top)
                if got is not None:
                    # 和上一次比变化太大的读数先不信（2026-12-02 真机：有一眼把 1.04 亿读成了 4858，后面对的反而全被挡掉），
                    # 连着两次读到差不多的数才算；开打时按满血起算
                    ok, hp_odd = hp_plausible(f.hp if f.hp is not None else got[1], got[0], got[1], hp_odd)
                    if ok:
                        f.hp, f.hp_top = got[0], got[1]
                        if now - hp_kept >= HP_KEEP:             # [现实秒, 计时器, 还剩]
                            hp_kept = now
                            hp_curve.append([round(now - t0, 1), tm, got[0]])
            if not buttons.done:
                _press_buttons(ctx, cur, buttons)
            elif not buttons.shot and now - t0 > 3.0:   # 每场留一张打着的画面（按钮看完以后）：事后好核对全 SET、倍速到底开没开
                buttons.shot = True
                ctx.log.shot(cur.img, f"battle_view_{f.kind or 'x'}")
                ctx.log.event("battle_view", buttons=ctx.eyes.battle_buttons(cur.img), timer=tm, seconds=round(now - t0, 1))
        elif known and not cur.res.wait:
            other += 1
            if other >= 3:                       # 出现了别的认识的页面：交回主流程处理
                ctx.log.event("battle_end", seconds=round(now - t0, 1), result=page)
                return
        over = now - t0 > cap
        if over and now - last_tick <= TICK and now - t0 <= 2 * cap:
            over = False                         # 计时器还在走：仗是真的还在打，接着等（最多等到两倍）
            if not said_long:
                said_long = True
                ctx.log.say(f"      …这场已经打了 {now - t0:.0f} 秒，比平常久；计时器还在走，接着等（最多等到 {2 * cap:.0f} 秒）")
                ctx.log.event("battle_long", seconds=round(now - t0, 1), cap=cap, teams=teams, timer=last_tm)
        if over or now - last_battle > GONE:
            ctx.log.shot(cur.img, "battle_too_long", png=True)
            ctx.log.event("halt", why="battle", seconds=round(now - t0, 1), cap=cap, teams=teams, timer=last_tm)
            if now - last_battle > GONE:
                raise Halt("离开战斗画面超过 1 分钟还没出结果，停下")
            how = f"首领战派了 {teams} 队，每队按 {cap / teams:.0f} 秒算" if teams > 1 else f"一场按 {cap:.0f} 秒算"
            still = "计时器还在走，但已经等到两倍了" if now - last_tick <= TICK else f"计时器也有 {now - last_tick:.0f} 秒没动过了"
            frozen = ""
            if last_tm is not None and now - last_tick > 0.8 * (now - t0):
                frozen = (f"。计时器从还剩 {last_tm} 秒起就没动过：游戏多半是卡在某个角色的大招动画上了（不是工具点错了），"
                          f"场上是 {names(ctx, [u for t in f.teams for u in t])}。可以手动点一下画面看能不能跳过")
            raise Halt(f"这场战斗打了超过 {now - t0:.0f} 秒还没结束（{how}；{still}）{frozen}")
        r.pause(0.5)
        cur = r.look()


def hp_plausible(prev: int, new: int, top: int, odd: int | None) -> tuple[bool, int | None]:
    """这一次读到的血量信不信。→（信不信, 记着等下一次核对的那个可疑读数）。
    和上一次比掉得不多、也没涨：信。变化太大：第一次不信、记下来；下一次读到的和它差不多，说明是真的（上一次才是错的，或者真掉了这么多）。"""
    if -HP_UP * top <= prev - new <= HP_DROP * top:
        return True, None
    if odd is not None and abs(new - odd) <= HP_NEAR * top:
        return True, None
    return False, new


def hp_share(f: Fight) -> float | None:
    """这一次打掉了敌人总血量的几成（按战斗里最后一次读到的血量；没读到 None）。首领战几队接着打，是几队合起来的。"""
    if f.hp is None or not f.hp_top:
        return None
    return round(max(0.0, min(1.0, 1.0 - f.hp / f.hp_top)), 4)


def _training_hint(ctx: Ctx, f: Fight) -> None:
    """只给同一关卡、整队多种子均胜却实战失败的方案做提示，不改编队或重打。"""
    p = f.predicted
    if not f.quest or p.get("赢") is not True or p.get("接力") or len(f.teams) != 1:
        return
    if p.get("复核种子") != len(SEEDS) or p.get("胜率", 1.0) != 1.0:
        return
    lineup = list(f.teams[0])
    if f.verified_hint_key != (f.quest, f.attempt, tuple(lineup)):
        return                       # 保留队、保险队或重打不能拿旧关卡/旧尝试的预测作证
    if (len(lineup) != 5 or len(set(lineup)) != 5 or f.plan_roster is None or f.plan_borrowed is None
            or not set(lineup) <= set(f.plan_roster) or not set(lineup) <= set(ctx.state.roster)):
        return
    assumed_npc = set(f.plan_borrowed)
    if set(lineup) & (assumed_npc ^ set(ctx.state.borrowed)):
        return                       # 阵容的模拟练度口径已变化，不能说是同一次模拟
    npc = [u for u in lineup if u in assumed_npc]
    use_ex_check = f"；模拟按 NPC（无 EX）计算的是 {names(ctx, npc)}，请核对这些人在游戏里是否也用 NPC 练度" if npc else ""
    ctx.log.say(f"      练度核对提醒：{names(ctx, lineup)} 在这一关模拟 {len(SEEDS)}/{len(SEEDS)} 个种子全胜，"
                "实战却输了。可能是本地资料和游戏不一致，也可能是战斗随机性。请打开当前账号档案的「角色与练度」，"
                "对照这五人的等级、品级、专一／专二及实战 EX 配置"
                f"{use_ex_check}。这条提醒不影响正常重试。")
    ctx.log.event("battle_training_check", area=ctx.state.area, quest=f.quest, enemy=f.enemy,
                  attempt=f.attempt + 1, team=lineup, assumed_npc=npc, verified_seeds=len(SEEDS),
                  actual_result="lose")


def _finish(ctx: Ctx, f: Fight, won: bool, real: float, game: int | None, waived: bool = False) -> None:
    """一次战斗出结果了：记账，写战斗记录。输了的队记到这一场上，下一次问判断模块时排除。"""
    s = ctx.state
    final_win = won and f.kind == "boss" and s.area == 5
    if final_win:
        seal = getattr(ctx.judge, "seal_lap", None)
        if callable(seal):
            seal("final_win")
    took = f"现实 {real:.0f} 秒" + (f"、游戏里约 {game} 秒" if game is not None else "")
    ctx.log.say(f"      …{'打赢了' if won else '打输了'}{'（页面上只有「下一步」：这次败北被遗物免除了）' if waived else ''}，用时{took}")
    if not won and f.hp is not None and f.hp_top:
        pred = f.predicted.get("打掉比例")
        ctx.log.say(f"      敌人最后读到还剩 {f.hp:,} / {f.hp_top:,}：这一队打掉了 {hp_share(f) * 100:.0f}%"
                    + (f"（判断模块预计{'能赢' if f.predicted.get('赢') else f'打掉 {pred * 100:.0f}%' if isinstance(pred, (int, float)) else '赢不了'}）" if f.predicted else ""))
    f.result, f.game_seconds, f.waived = won, game, waived
    ctx.services["battles_this_run"] = int(ctx.services.get("battles_this_run", 0)) + 1
    if not won and not f.logged:
        _training_hint(ctx, f)
    _record(ctx, f, won, real, game)
    if won:
        if f.kind in s.wins:
            s.wins[f.kind] += 1
        if f.kind == "boss" and s.area in (3, 5):
            enemy = f.enemy or s.bosses[0 if s.area == 3 else 1]
            if enemy:
                s.defeated_bosses[s.area] = enemy
        if f.score_tile and f.kind in s.score_wins:
            s.score_wins[f.kind] += 1
        if final_win:
            pass  # 已在识别胜利时封局，不重新派发
        elif f.kind != "normal" and ctx.judge is not None:
            ctx.judge.drop_retry()
            sync = getattr(ctx.judge, "sync_route", None)
            if callable(sync):
                sync(s, single=ctx.opts.boss3)
            ctx.judge.precompute(s, single=ctx.opts.boss3)
        elif ctx.judge is not None:                               # 普通战斗打赢了：战斗时跑的正常判断不用再算了
            ctx.judge.drop_retry()
            sync = getattr(ctx.judge, "sync_route", None)
            if callable(sync):
                sync(s, single=ctx.opts.boss3)
    else:
        s.losses += 1
        if f.kept:
            ctx.log.say("      沿用的队伍未能取胜，重打时排除这队。")
            ctx.log.event("team_keep_lost", team=[list(t) for t in f.teams], waived=waived)
        f.lost.extend(list(t) for t in f.teams if t and t not in f.lost)
        f.attempt += 1
        f.teams, f.started, f.said_defeat, f.kept = [], 0.0, False, False
    team.reset(ctx)
    console.progress(wins=sum(s.wins.values()), losses=s.losses)


def _record(ctx: Ctx, f: Fight, won: bool, real: float | None, game: int | None) -> None:
    if f.logged:
        return
    f.logged = True
    s = ctx.state
    rec = events.battle(时间=time.strftime("%Y-%m-%d %H:%M:%S"), 局=s.lap, 公会=s.guild, 层=s.area, 种类=BATTLE_CN.get(f.kind, ""),
                        敌人=f.enemy, 关卡=f.quest, 第几次=f.attempt + 1, 名单=list(s.roster), 认不出的人数=s.unknown_joins,
                        遗物=list(s.relics), 金币=s.hud.coins, 加入人数=s.joined_count(),
                        首领=[name for i, area in enumerate((3, 5))
                            if (name := s.opening_bosses.get(area, (None, s.bosses[i]))[1])],
                        队伍=[list(t) for t in f.teams], 输过的队=[list(t) for t in f.lost], 预计=dict(f.predicted), 模拟=f.sims,
                        理由=f.reason, 结果=won, 游戏秒=game, 现实秒=None if real is None else round(real, 1),
                        敌人剩余=None if won else f.hp, 敌人总血量=f.hp_top)
    ctx.log.battle(rec)
    ctx.log.event("battle_end", result="win" if won else "lose", battle=f.kind, enemy=f.enemy, area=s.area, quest=f.quest, attempt=f.attempt,
                  teams=rec["队伍"], predicted=rec["预计"], game=game, seconds=rec["现实秒"])


# ---------------------------------------------------------------- 打赢了
def on_win(ctx: Ctx, seen: Seen) -> None:
    """WIN 证明胜利，不证明能点。右下角按钮在点击前的最新一眼也要存在。"""
    _late_result(ctx, True)
    if seen.page == "win":
        if not ctx.r.wait_leave("win", WIN_BUTTON_TIMEOUT):
            latest = ctx.r.look()
            if latest.page != "win":
                return
            halt(ctx, latest, "win_next_missing", "已看到胜利，但一直没有确认到右下角「下一步」。没有尝试盲点。")
        return            # 下一眼重新分派，可能已经被玩家点到了另一张结算页。

    # 两种真正的「下一步」有不同位置。即使仍叫 win_next，版式变了也要重新分派。
    for anchor, key in (("win_next_btn", "win.next"), ("win_next_boss_btn", "win.next_boss")):
        def ready(frame):
            return (frame.page == "win_next" and not frame.res.wait and not frame.res.busy
                    and anchor in frame.res.hits)

        if ready(seen):
            tap_key(ctx, seen, key, "下一步", same_content=ready)
            return


def _late_result(ctx: Ctx, won: bool, waived: bool = False) -> None:
    """战斗中那一页没看到（接手时已经出结果了，或者画面跳得快）：在结果页上补记一次。"""
    f = ctx.state.fight
    if f is None:
        f = ctx.state.fight = Fight(kind="")
    if f.result is None and not f.logged and (f.teams or not won):
        _finish(ctx, f, won, time.time() - f.started if f.started else 0.0, None, waived=waived)
    elif f.result is None:
        f.result = won
        if won and f.kind == "boss" and ctx.state.area == 5:
            seal = getattr(ctx.judge, "seal_lap", None)
            if callable(seal):
                seal("final_win")


# ---------------------------------------------------------------- 打输了
def retries_left(ctx: Ctx, f: Fight) -> int:
    """这一场还能重打几次。勾了「第三层首领一队过不了就重开」时，区域 3 首领输一次就不重打。"""
    s = ctx.state
    if team.is_single(ctx):
        return 0
    return max(0, int(ctx.cfg["maze"]["defeat_retries"]) - f.attempt + 1)


def _tap_defeat(ctx: Ctx, seen: Seen, which: str, label: str, *, dialog: bool = False) -> None:
    """与战前点击同样，目标缺失或刚刚变了不发触摸。"""
    def target(frame):
        if frame.page != seen.page or frame.res.wait or frame.res.busy:
            return None
        if dialog:
            return ctx.eyes.relic_retry_box(frame.img, which)
        # 页面锚本身也应证实相应按钮。避免在无按钮的过场上只靠一个杂散匹配。
        if ("defeat_relic" if which == "relic" else f"defeat_{which}") not in frame.res.hits:
            return None
        box = ctx.eyes.defeat_box(frame.img, which)
        if box is None:
            return None
        x, y = frame.res.hits["defeat_relic" if which == "relic" else f"defeat_{which}"][1]
        # PageBook 的分类锚与同帧按钮定位必须相符。
        return box if x <= box[0] <= x + 50 and y <= box[1] <= y + 14 else None

    box = target(seen)
    if box is None:
        ctx.log.event("defeat_target_missing", page=seen.page, button=which)
        return

    def same_button(again):
        fresh = target(again)
        return fresh is not None and all(abs(a-b) <= 4 for a,b in zip(fresh, box))

    tap_wait(ctx, seen, box, label, same_content=same_button)


def _again(ctx: Ctx, seen: Seen, why: str) -> None:
    if seen.page == "defeat_relic":
        _tap_defeat(ctx, seen, "relic", f"使用迷宫遗物（只打开选择框，{why}）")
    else:
        _tap_defeat(ctx, seen, "retry", f"重新挑战（{why}）")


def on_use_relic(ctx: Ctx, seen: Seen) -> None:
    """星辉吐息：不消耗这件遗物，选择原有的重打；已经决定撤退则先取消弹框。"""
    if ctx.state.stage < INSIDE and not ctx.opts.resume:
        halt(ctx, seen, "running_lap", "游戏停在「发动迷宫遗物」上，没有勾选接着打，不动它")
    if ctx.state.retreat:
        _tap_defeat(ctx, seen, "cancel", "取消（不消耗遗物，回到战斗失败页）", dialog=True)
    else:
        _tap_defeat(ctx, seen, "retry", "重新挑战（不发动迷宫遗物）", dialog=True)


def on_defeat(ctx: Ctx, seen: Seen) -> None:
    """战斗失败：还有重打次数就「重新挑战」（回到编队，问判断模块排除输过的队以后派谁）；用完了就「结束」，回地图撤退重开。"""
    s = ctx.state
    if s.stage < INSIDE:                         # 一开始游戏就停在一场打输了的「战斗失败」上：点「重新挑战」进编队，编队那边会退回地图接手
        if not ctx.opts.resume:
            halt(ctx, seen, "running_lap", "游戏停在一局进行中的「战斗失败」上，这一次没点「接着打」，不动它，停下")
        _again(ctx, seen, "接着打进行中的一局：先进编队，再退回地图接手")
        return
    _late_result(ctx, False)
    f = s.fight
    kind = BATTLE_CN.get(f.kind, "这一场") + (f"·{f.enemy}" if f.enemy else "")
    left = retries_left(ctx, f)
    if not f.said_defeat:
        f.said_defeat = True
        ctx.log.shot(seen.img, "defeat", png=True)
    no_team = False
    if s.area != 5 and left > 0 and not f.teams and f.reserve:
        if all(u in s.roster for lineup in f.reserve for u in lineup):
            f.teams = f.reserve
            f.reason = "两队首战败北，启用第三队重新挑战"
            ctx.log.say(f"      {f.reason}。")
            ctx.log.event("team_reserve_retry", teams=f.teams, attempt=f.attempt)
        f.reserve = []
    if left > 0 and not f.teams and s.roster and f.kind:
        # 点「重新挑战」之前先问好下一次派谁：输过的队都排除以后凑不出别的队，就不用再进编队了
        ctx.log.say(f"      这一场（{kind}）输了，已经打了 {f.attempt} 次，还能再打 {left} 次。问判断模块换哪一队：")
        no_team = not team.decide(ctx)
    if left > 0 and not no_team:
        _again(ctx, seen, "换一队")
        return
    one_shot = team.is_single(ctx)
    if no_team:                                   # fail-fast：判断模块没给出能上场的队就撤退，不补算、不硬打
        s.no_answer = True
        why = f"{kind}：判断模块没有给出能上场的队（{f.reason or '没写原因'}），撤退重开"
    elif one_shot:
        why = f"{kind}一队没打过（勾了「第三层首领一队过不了就重开」）"
    else:
        why = f"{kind}打了 {f.attempt} 次都没打过"
    s.want_retreat(why, restart=True)
    s.tmp.arriving = False
    ctx.log.say(f"      {why}：不打了，撤退重开。")
    ctx.log.event("gave_up_battle", battle=f.kind, attempts=f.attempt)
    _tap_defeat(ctx, seen, "end", "结束（不再打这一场）")


def on_defeat_next(ctx: Ctx, seen: Seen) -> None:
    """「战斗失败」上只有「下一步」：这次败北被遗物免除了。照样记成输了一次，点「下一步」；之后游戏去哪都照平时的处理。"""
    _late_result(ctx, False, waived=True)
    f = ctx.state.fight
    if not f.said_defeat:
        f.said_defeat = True
        ctx.log.shot(seen.img, "defeat_next", png=True)
        ctx.log.say("      「战斗失败」页面上只有「下一步」：这次败北被遗物免除了。点「下一步」接着走。")
        ctx.log.event("defeat_waived", battle=f.kind, enemy=f.enemy, attempt=f.attempt)
    tap_key(ctx, seen, "defeat.next", "下一步（这次败北被遗物免除了）")


PAGES = {
    "battle_ready": Page(on_ready, same_limit=6),
    "battle": Page(on_battle, stage=INSIDE),
    "win": Page(on_win, stage=INSIDE, same_limit=8),
    "win_next": Page(on_win, stage=INSIDE, same_limit=5),
    "defeat": Page(on_defeat, same_limit=6),      # 没进到局里（刚启动）也认：接着打的时候可能就停在这一页
    "defeat_next": Page(on_defeat_next, stage=INSIDE),
    "defeat_relic": Page(on_defeat, same_limit=6),
    "dlg_use_relic": Page(on_use_relic, same_limit=6),
}

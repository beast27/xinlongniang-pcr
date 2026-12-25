"""子流程：地图和走格子。读地图上的数、开局看两只首领、进新区域先看全图排路线、按路线点下一格、移动确认、撤退。

寻路只有一种（route.best_route：整层得分期望最高的路）。勾了的重开选项是路线的硬条件，不满足才撤退重开。
最终首领跟前：没勾「使用门票」先询问；勾了看分数线，到了才打。撤退只走「撤退（无报酬）」。
"""
from __future__ import annotations

import time

from longniang_pcr.ui import console
from longniang_pcr.maze import events, route as RT
from longniang_pcr.maze.survey import Survey, SurveyFailed
from longniang_pcr.ops.layout import BOX
from longniang_pcr.maze.route import KIND_NAMES, AreaMap, Need, Route, best_route, row_name, tile_values
from longniang_pcr import paths
from longniang_pcr.ops.runner import Halt, Seen
from longniang_pcr.ops.stop import Stopped
from longniang_pcr.maze.score import score_if_cleared
from longniang_pcr.maze.state import CONFIRMED, INSIDE, Fight, LapResult, RunState
from longniang_pcr.ops.vision.routes import EDGE_THR
from longniang_pcr.ops.vision import tiles as TL
from longniang_pcr.maze import checkpoint, openingmap, status, team
from longniang_pcr.maze.common import halt, tap_key, tap_wait, took
from longniang_pcr.maze.loop import Ctx, Page

ARRIVE_WAITS = 4            # 发出移动点击后等画面确认的轮数
IDLE_LIMIT = 6              # 地图上连着这么多次没看到发光的格子就停
GLOW_SEARCHES = 2           # 停之前拖地图去找发光的格子，最多找几回
GLOW_RIGHT, GLOW_LEFT = 4, 6    # 找一回：先一列一列往右拖（看左边，人物一般在左边）几次，再一列一列往左拖几次
ROW_SNAP = 12               # 发光格子的行高和看全图时记的差这么多以内，算同一行
MOVE_CONTENT = {"event": "event", "scene": "event", "dlg_shop": "shop", "relic_pick": None,
                "dlg_team": "battle", "battle_ready": "battle", "battle": "battle"}
MARKS_WANTED = 2            # 「第一层没有双角色格就重开」：要踩到几个印记格
EXTREMES_WANTED = 2         # 「第四层没有双极难就重开」：要踩到几个极难
BATTLE_KINDS = ("normal", "extreme", "boss")
MOVE_NAMES = {"normal": "战斗格子（普通）", "extreme": "战斗格子（极难）", "mark": "连结印记格子", "relic": "迷宫遗物格子",
              "event": "事件格子", "shop": "商店格子", "boss": "首领格子"}
OPENING_BOSS_MAX_ENTRY_AGE = 600.0


# ---------------------------------------------------------------- 地图
def on_map(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, r, t = ctx.state, ctx.r, ctx.state.tmp
    if s.stage < CONFIRMED:
        return _found_running_lap(ctx, seen)
    if s.ended:                                  # 已经点了撤退 / 结算：等画面自己走
        r.wait_leave(seen.page, 20.0)
        return None
    if s.rejoin and s.stage >= INSIDE:           # 换日 / 掉线 / 闪退以后走回来了：回到了原来那一局的地图上
        s.rejoin, s.rejoin_taps = False, 0
        if ctx.recovery is not None and ctx.recovery.recovering:
            ctx.recovery.done("地图（原来那一局）")
    if s.stage < INSIDE:                         # 开局三人的对话框弹出来之前，地图会先露一下
        r.wait_leave(seen.page, 4.0)
        return None
    view = ctx.eyes.map_view(seen.img)
    rc = view.reachable
    r.log.event("tiles", area=view.area, reachable=[[x.x, x.ly, x.label] for x in rc], total=len(view.tiles))
    if (t.arriving or t.pending_ly is not None) and _await_move(ctx, seen, view):
        return None
    area_changed = bool(view.area and view.area != s.area and rc)
    if area_changed:
        if s.map_source == "server" and s.area_map is not None:
            dest = s.area_map.exits.get((s.col, s.cur_ly))
            ctx.log.event("opening_map_exit", area=s.area, next_area=view.area, target=dest)
            if view.area == s.area + 1 and dest is not None:
                ctx.services["opening_map_entry"] = (view.area, dest)
        s.enter_area(view.area)
        console.progress(area=s.area)
    if rc and not s.retreat:
        if _waiting_for_mark(ctx, seen, view) or _check_position(ctx, seen, view):
            return None
    key = None
    if rc:                                       # 有发光的格子 = 这一格的内容处理完了，数字是稳定的
        elapsed = ctx.services.pop("route_tile_started", None)
        if elapsed is not None:
            kind, start = elapsed
            ctx.services.setdefault("route_tile_seconds", {}).setdefault(kind, []).append(time.monotonic() - start)
        hud = ctx.eyes.hud(seen.img)
        if view.area:
            key = checkpoint.map_key(view, hud)
            checkpoint.restore(ctx, key)
        _read_hud(ctx, hud)
        if area_changed:
            sync = getattr(ctx.judge, "sync_route", None)
            if callable(sync):
                sync(s, single=ctx.opts.boss3)
        if key is not None and not (s.took_over and not ctx.services.get("resume_checked")):
            checkpoint.save(ctx, key)
        t.fresh_relics.clear()
        if not s.retreat and status.needed(ctx):  # 遗物清单拿不准（接手的一局 / 和地图上的数对不上）：先照「现在的状况」重读
            status.open_from_map(ctx, seen)
            return None
    if rc and not s.retreat:
        _opening_bosses(ctx, view)
    if rc and t.scout_step < 2 and not s.retreat and _wants_scout(ctx) and _scout(ctx, seen):
        return None
    if rc and not s.retreat:                     # 区域 3、区域 5：趁道中空闲提前算这一层的首领（局面变了换新局面接着算）
        team.pre_boss(ctx)
    if rc and not view.area and not s.retreat and (s.area_map is None or s.map_source == "server"):
        r.wait_leave(seen.page, 1.0)
        return None
    if rc and any(x.label == "boss" for x in rc) and s.area == 5 and not s.retreat and s.settled != "fight":
        ctx.services["resume_checked"] = True
        held = _final_gate(ctx, seen)
        if held is not None:
            return held
        if not ctx.opts.spend and s.settled == "fight":
            ctx.keep_going()
            return None  # 等待回答期间画面可能变化，下一轮重新截图定位。
    if s.area_map is None and rc and view.area and not s.retreat:
        loaded = _load_server_map(ctx, view)
        if loaded is not True:
            if loaded is False:
                _survey(ctx, seen, rc)
            ctx.keep_going()
            return None
    if s.retreat:
        _retreat(ctx, seen, bool(rc))
        return None
    if not rc:                                   # 格子内容还没弹出来 / 镜头还在动：等一等
        t.map_idle += 1
        if t.map_idle > IDLE_LIMIT:
            if t.glow_search < GLOW_SEARCHES:        # 多半是地图被拖走了（量拖动量时跟丢、或者有人拖过）：拖地图去找
                t.glow_search += 1
                found = _find_glow(ctx, seen)
                if found is not False:
                    t.map_idle = 0
                    ctx.keep_going()
                    return None
            halt(ctx, seen, "map_no_glow", "地图上一直没看到发光（能走）的格子。如果地图被拖动过，请拖回人物所在的位置再试")
        r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return None
    t.map_idle = 0
    _maybe_pause(ctx, seen)
    tile = _choose_tile(ctx, rc, view)
    if tile is None:
        return None
    if _early_retreat_before_shop(ctx, tile):
        return None
    ctx.services["resume_checked"] = True        # 已经接手路线，战斗准备时无需再回地图
    next_kind = _next_kind(ctx, tile)
    team.pre_route(ctx, next_kind)
    if not ctx.opts.experimental_speed and next_kind == "mark":
        team.pre_marks(ctx)
    r.log.say(f"      能走的格子有 {len(rc)} 个（{'、'.join(x.row_name + ':' + KIND_NAMES.get(x.label, '？') for x in rc)}）"
              + (f"；按路线走{tile.row_name}边，后面是 {s.route.text()}" if s.route and s.route.path else ""))
    result = tap_wait(ctx, seen, tile.tap_box, f"第 {len(s.moves) + 1} 格：{tile.row_name}边那格（{KIND_NAMES.get(tile.label, '？')}）", think=True)
    if took(result):
        # 点成了才算「点了这一格」；画面先变了（changed）或点了没弹确认（stuck）都不记，免得回到地图多记一步
        t.pending_ly, t.pending_kind, t.arrive_wait = tile.ly, next_kind, 0
    return None


def _next_kind(ctx: Ctx, tile) -> str | None:
    """要走的这一格是什么格子：发光格子的图标认得出就照它；认不出（只知道是「非战斗」）就照看全图时记下的。"""
    if tile.kind:
        return tile.kind
    s, m = ctx.state, ctx.state.area_map
    if m is None:
        return None
    known = sorted(m.rows.get(s.col + 1, {}))
    near = min(known, key=lambda y: abs(y - tile.ly), default=None)
    return m.kind(s.col + 1, near) if near is not None and abs(near - tile.ly) <= ROW_SNAP else None


def _find_glow(ctx: Ctx, seen: Seen) -> bool | None:
    """地图上一直没看到发光（能走）的格子：多半是地图被拖走了。一列一列往右拖（看左边，人物一般在左边），
    拖到头还没有就一列一列往左拖。看到发光的格子就停，返回 True（2026-12-04 真机：区域 2 看全图时量错了拖动量，人物被拖出画面）。"""
    r = ctx.r
    rng = r.human.rng
    r.log.say("      地图上一直没看到发光的格子：可能地图被拖走了，一列一列拖着找。")
    cur = seen
    for dist in [-float(TL.COL_DX)] * GLOW_RIGHT + [float(TL.COL_DX)] * GLOW_LEFT:     # 正数 = 往左拖（看右边）
        d = abs(dist)
        sx = rng.uniform(max(d + 90.0, 760.0), 1190.0) if dist > 0 else rng.uniform(90.0, min(1190.0 - d, 520.0))
        sy = rng.uniform(325.0, 480.0)
        res = r.swipe(cur, (sx, sy), (sx - dist, sy + rng.uniform(-20.0, 20.0)), "拖动地图找发光（能走）的格子",
                      duration=max(1.0, d / 400.0), hold_end=0.4)
        if res == "changed":
            return None
        if res == "manual":
            return False
        _map_stats(ctx)["target_drags"] += 1
        r.pause(0.8)
        cur = r.look()
        if cur.page != "map":
            return None
        if ctx.eyes.map_view(cur.img).reachable:
            r.log.say("      发光的格子回到画面里了，接着走。")
            r.log.event("glow_found", drags=ctx.state.tmp.glow_search)
            return True
    return False


def _maybe_pause(ctx: Ctx, seen: Seen) -> None:
    """测试用的「回到地图就停」（选项 pause，只在测试版起作用）：1、3 = 这次运行打完一场战斗以后、第一次回到地图就停；
    2 = 一到地图就停。停在这里时这一格的内容都处理完了，下一格还没点，接着打（勾「接着打进行中的一局」）从这里继续。
    3 另外在每场「战斗开始」之前等你回答（见 team._hold_before_start）。"""
    want = int(getattr(ctx.opts, "pause", 0) or 0)
    if not want or not paths.devmode():
        return
    fought = int(ctx.services.get("battles_this_run", 0))
    if want in (1, 3) and fought < 1:
        return
    ctx.log.shot(seen.img, "pause_map", png=True)
    raise Stopped(f"测试用的「回到地图就停」：{'这次打了 ' + str(fought) + ' 场，' if fought else ''}停在地图上，下一格还没点")


def _found_running_lap(ctx: Ctx, seen: Seen) -> None:
    """点了「出发」直接到了地图（或者游戏本来就停在地图上）：有一局正在进行中。勾了「接着打进行中的一局」才接手。"""
    s = ctx.state
    if not ctx.opts.resume and not s.rejoin:     # rejoin：自己这一局，确认过公会、还没选完开局三人就被换日 / 掉线打断了
        raise Halt("游戏里有一局正在进行中。这一次没有勾「接着打进行中的一局」，所以不动它，停下")
    s.stage, s.took_over, s.pass_unsure, s.mid_area = INSIDE, True, True, True
    ctx.services.pop("pass_block", None)
    ctx.log.shot(seen.img, "takeover", png=True)
    if ctx.opts.resume:
        s.history_unseen = True                  # 中途接手：前面打了几场看不到，到最终首领跟前不估分
        ctx.log.say("      有一局正在进行中，这一次勾了「接着打进行中的一局」，从这里接手：前面走过的格子我没看到，区域按地图上的数字来，名单进了队伍编组再认。")
    else:
        ctx.log.say("      走回来以后点「出发」直接回到了原来那一局的地图（被打断时开局三人还没选完，选了谁我没看到）：照接手的一局处理，名单进了队伍编组再认。")
    ctx.log.event("takeover", stage=s.stage)
    ctx.keep_going()


def _await_move(ctx: Ctx, seen: Seen, view) -> bool:
    """地图露出时用人物位置核对移动。内容页的证据由 observe_move 处理。"""
    s, t = ctx.state, ctx.state.tmp
    player = TL.player_tile(view.tiles)
    if (view.area == s.area and player is not None and t.pending_ly is not None
            and s.area_map is not None and s.area_map.complete):
        same_row = abs(player.ly - t.pending_ly) <= ROW_SNAP
        rc = view.reachable
        next_col = rc and abs(rc[0].x - player.x - TL.COL_DX) <= RT.GRID_TOL
        if same_row and next_col:
            cols = TL.columns(view.tiles)
            got = RT.locate(s.area_map, cols, rc[0].x, s.col + 1, EDGE_THR, snap=ROW_SNAP)
            if got is not None and got.col == s.col + 1 and got.seen_player:
                _commit_move(ctx, t.pending_kind or "unknown")
                return False
    t.arrive_wait += 1
    if t.arrive_wait <= ARRIVE_WAITS:
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()
        return True
    ctx.log.event("move_unconfirmed", col=s.col, kind=t.pending_kind)
    _clear_move(t)
    return False


def _waiting_for_mark(ctx: Ctx, seen: Seen, view) -> bool:
    s, t = ctx.state, ctx.state.tmp
    rc = view.reachable
    if time.monotonic() >= t.mark_wait_until or len(rc) != 1:
        return False
    tile = rc[0]
    player = TL.player_tile(view.tiles)
    own = (player is not None and abs(player.x - tile.x) <= RT.GRID_TOL
           or player is None and (s.cur_ly is None or abs(tile.ly - s.cur_ly) <= ROW_SNAP))
    if not own:
        return False
    ctx.r.wait_leave(seen.page, max(0.0, t.mark_wait_until - time.monotonic()))
    ctx.keep_going()
    return True


def _read_hud(ctx: Ctx, read: dict[str, int | None]) -> None:
    """读地图上的四个数。角色、遗物、宝箱一局里只增不减：读到比上次小的不信。读完和名单、遗物两张清单对一次账。"""
    s = ctx.state
    old = dict(chars=s.hud.chars, relics=s.hud.relics, chests=s.hud.chests, coins=s.hud.coins)
    new = dict(old)
    for k, v in read.items():
        if v is None or (k != "coins" and new[k] is not None and v < new[k]):
            continue
        new[k] = v
    if getattr(getattr(ctx, "opts", None), "fast_mode", False):
        # 已到可走格子的稳定地图；这一轮实际读到的数字替代旧回执差额。
        # 没认出/比历史更小的数字不当作新核对，也不凭旧 HUD 为人工操作后的输入背书。
        fresh = {k for k in ("chars", "relics", "coins") if read.get(k) is not None
                 and (k == "coins" or old[k] is None or read[k] >= old[k])}
        if "chars" in fresh:
            s.fast_pending_chars = 0
        if "relics" in fresh:
            s.fast_pending_relics = 0
        if fresh == {"chars", "relics", "coins"}:
            s.fast_hud_hands = team._hands(ctx)
            if new == old:
                s.check_counts()
        else:
            # 地图已经走完这一格，但本次必要字段未认全或读到失效值。
            # 原判断仍可使用保留的旧数字；它不再是当前局面的快速达标证明。
            s.fast_hud_hands = -1
    if new == old:
        return
    s.hud.chars, s.hud.relics, s.hud.chests, s.hud.coins = new["chars"], new["relics"], new["chests"], new["coins"]
    ctx.log.event("hud", **new, moves=len(s.moves))
    if not s.check_counts():
        # 对不上：人数以地图上的数为准（认不出的人不上场，只影响按人数算的遗物）；遗物少记的那几件判断模块当作没有（偏保守）。
        # 名单本身每场战斗编队时都会照「队伍编组」重读一遍。
        if not s.took_over:
            ctx.log.event("desync", roster=len(s.roster), unknown=s.unknown_joins, relics=len(s.relics), hud=new)
        if s.hud.chars is not None and s.hud.chars >= len(s.roster):
            s.unknown_joins = s.hud.chars - len(s.roster)


# ---------------------------------------------------------------- 开局看首领
def _wants_scout(ctx: Ctx) -> bool:
    """要不要点进度条上的首领图标看首领：新开的一局在区域 1 第一步之前看；接手的一局没看过，在哪个区域接手都补看
    （2026-12-02 真机：接手的一局走到首领跟前，页面上认不出是谁、开局又没看过，只能停下）。"""
    s, t = ctx.state, ctx.state.tmp
    fallback = s.took_over or ctx.services.get("scout_after_rejoin")
    if not fallback and not (s.area == 1 and not s.moves):
        return False
    while t.scout_step < 2:
        area = (3, 5)[t.scout_step]
        if not t.scout_wait and (area in s.opening_bosses or (fallback and (s.area > area or s.bosses[t.scout_step]))):
            t.scout_step += 1
            continue
        return True
    return False


def _scout(ctx: Ctx, seen: Seen) -> bool:
    """刚到区域 1 的地图：点进度条上的首领图标看这一局的两只首领。返回 True = 这一步点了图标。"""
    t = ctx.state.tmp
    which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
    if t.scout_wait:                             # 上一下点了图标，结果还在地图上：没点开
        t.scout_miss += 1
        t.scout_wait = False
    if not ctx.eyes.boss_icon(seen.img, t.scout_step) or t.scout_miss >= 2:
        ctx.log.say(f"      进度条上没找到{which}的图标（或者点了两次都没打开）。")
        ctx.log.event("scout_skip", step=t.scout_step, miss=t.scout_miss)
        t.scout_step += 1
        t.scout_miss = 0
        return _wants_scout(ctx) and _scout(ctx, seen)
    t.scout_wait = True
    tap_key(ctx, seen, f"map.boss{t.scout_step + 1}", f"进度条上的首领图标（看这一局的{which}是谁）", timeout=4.0)
    ctx.keep_going()
    return True


def on_monster(ctx: Ctx, seen: Seen) -> None:
    """「魔物详情」：开局看首领时读一下名字，然后关掉。"""
    s, t = ctx.state, ctx.state.tmp
    if t.scout_wait and t.scout_step < 2:
        got = ctx.eyes.monster(seen.img)
        which = "区域 3 首领" if t.scout_step == 0 else "最终首领"
        s.bosses[t.scout_step] = got["name"]
        if got["name"]:
            ctx.log.say(f"      这一局的{which}：{got['name']}。")
        else:
            ctx.log.shot(seen.img, "boss_unknown", png=True)
            ctx.log.say(f"      这一局的{which}没认出来（读到的字：{got.get('text') or '没读出来'}），画面已记录到截图日志缓存。")
        ctx.log.event("scout", which=t.scout_step, name=got["name"], text=got.get("text", ""))
        t.scout_wait, t.scout_miss = False, 0
        t.scout_step += 1
        if t.scout_step >= 2 and ctx.judge is not None:
            ctx.judge.precompute(s, single=ctx.opts.boss3)
    tap_key(ctx, seen, "monster.close", "关闭（魔物详情）")


# ---------------------------------------------------------------- 路线
def need_for(ctx: Ctx) -> Need:
    """勾了的重开选项给现在这个区域的路线加的硬条件。接手的一局前面走过什么没看到，不加条件。"""
    o, s = ctx.opts, ctx.state
    if s.took_over:
        return Need()
    if s.area == 1 and o.marks1:
        return Need(marks=max(0, MARKS_WANTED - s.area_moves.count("mark")))
    if s.area == 2 and o.shop2:
        return Need(no_shop=True)
    if s.area == 4 and o.ex4:
        return Need(extremes=max(0, EXTREMES_WANTED - s.area_moves.count("extreme")))
    return Need()


def _plan(ctx: Ctx, col: int, starts: list[int]) -> Route:
    s = ctx.state
    values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)
    return best_route(s.area_map, col, starts, EDGE_THR, values, need_for(ctx))


def _accept(ctx: Ctx, route: Route) -> bool:
    """地图有足够证据时才执行用户勾选的重开条件。"""
    s = ctx.state
    s.route = route
    if route.ok:
        if route.unsure:
            ctx.log.say("      这张图上有没认出来的格子，分不清勾的重开选项满不满足：不为这个重开。")
        return True
    option = _reroll_label(ctx)
    if route.dead_end or not option or not s.area_map or not s.area_map.complete:
        _route_lost(ctx, route.why)
        return False
    why = f"区域 {s.area}：{route.why}"
    ctx.log.say(f"      {why}（勾了「{option}」）：撤退重开。")
    ctx.log.event("restart", **events.restart(层=s.area, 列=s.col, 原因=route.why, 选项=option, 第几次重开=ctx.services.get("restarts", 0)))
    s.want_retreat(why, restart=True)
    return False


def _route_lost(ctx: Ctx, why: str) -> None:
    s = ctx.state
    if s.map_source == "server":
        _map_fallback(ctx, why)
        s.mid_area = bool(s.col or s.mid_area)
        ctx.keep_going()
        return
    ctx.services.pop("opening_map_shadow", None)
    if s.resurveys < 1:
        s.resurveys += 1
        s.area_map, s.mid_area, s.route = None, bool(s.col or s.mid_area), None
        team.pre_route(ctx)
        ctx.log.say(f"      区域 {s.area}：{why}。从人物当前位置重新看全图。")
        ctx.log.event("route_lost", area=s.area, col=s.col, then="resurvey", why=why)
        ctx.keep_going()
    else:
        _go_blind(ctx, why)


def _go_blind(ctx: Ctx, why: str) -> None:
    s = ctx.state
    s.area_map, s.mid_area, s.route, s.blind = AreaMap(area=s.area), False, None, True
    s.map_source = _map_stats(ctx)["source"] = "visible"
    team.pre_route(ctx)
    ctx.log.say(f"      区域 {s.area} 全图规划不可用（{why}），本区域按眼前可达格的分值继续，下一区域恢复全图规划。")
    ctx.log.event("survey_failed", area=s.area, col=s.col, why=why)


def _blind_pick(ctx: Ctx, rc: list):
    s = ctx.state
    values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)
    best = max(rc, key=lambda t: (values.get(t.kind or t.label or "unknown", values["unknown"]), -abs(t.ly - 416)))
    ctx.log.event("blind_pick", area=s.area, col=s.col + 1, options=[[t.ly, t.kind or t.label] for t in rc], pick=best.ly)
    return best


def _reroll_label(ctx: Ctx) -> str:
    key = {1: "marks1", 2: "shop2", 4: "ex4"}.get(ctx.state.area)
    if key is None or not getattr(ctx.opts, key):
        return ""
    return next(sp["label"] for sp in type(ctx.opts).specs() if sp["key"] == key)


def _map_stats(ctx: Ctx) -> dict:
    return ctx.services.setdefault("opening_map_areas", {}).setdefault(
        ctx.state.area, {"source": "", "survey_calls": 0, "scan_drags": 0, "target_drags": 0, "fallback": []})


def _map_fallback(ctx: Ctx, why: str) -> None:
    s = ctx.state
    stats = _map_stats(ctx)
    stats["fallback"].append(why)
    ctx.log.event("opening_map_fallback", area=s.area, col=s.col, why=why)
    ctx.services.pop("opening_map_shadow", None)
    ctx.services.pop("opening_map_dynamic", None)
    s.area_map, s.route, s.map_source = None, None, ""
    team.pre_route(ctx)


def _snapshot_reason(ctx: Ctx, snapshot: dict | None) -> str:
    s = ctx.state
    if not snapshot:
        return "没有刷开局地图快照"
    if (not ctx.services.get("prepared_opening") or snapshot.get("game_id") != s.game_id
            or snapshot.get("guild") != s.guild or snapshot.get("difficulty") != int(ctx.cfg["maze"].get("difficulty", 5))
            or not snapshot.get("enter_id") or s.took_over or s.rejoin):
        return "快照无法确认属于当前局"
    return ""


def _opening_bosses(ctx: Ctx, view) -> None:
    """在首层起点用现有屏幕核对确认交接，无需拖图。"""
    handoff = ctx.services.get("opening_boss_handoff")
    if handoff is None or ctx.services.get("opening_boss_checked") or not view.area:
        return
    ctx.services["opening_boss_checked"] = True
    s = ctx.state
    snapshot = ctx.services.get("opening_map")
    revision, received = handoff
    gd = getattr(ctx.judge, "gd", None)
    why = _snapshot_reason(ctx, snapshot)
    if not why and (s.area != 1 or s.col or s.moves or s.mid_area or time.monotonic() - received > OPENING_BOSS_MAX_ENTRY_AGE):
        why = "交接已过期或未在本局起点"
    if not why and "opening_boss_hands" in ctx.services and ctx.services["opening_boss_hands"] != team._hands(ctx):
        why = "进入时有人工操作，无法确认仍是刷到的一局"
    if not why and not openingmap.current_account(revision):
        why = "刷开局账号已更换或无法核对"
    if not why and gd is None:
        why = "游戏资料不可用"
    if not why:
        try:
            projected, _, _ = openingmap.project(snapshot, 1)
            _, why = _server_view(s, projected, view)
            if not why and RT.match_view(projected, TL.columns(view.tiles), view.reachable[0].x, 1, snap=ROW_SNAP)[1]:
                why = "首层起点可见格子与快照冲突"
        except (KeyError, TypeError, ValueError) as error:
            why = str(error)
    for area in (3, 5):
        boss = None if why else openingmap.boss_for(snapshot, gd, area, ctx.judge.difficulty)
        if boss:
            s.opening_bosses[area] = boss
            ctx.log.say(f"      本局刷开局快照确认区域 {area} 首领：{boss[1]}。")
        ctx.log.event("opening_boss", area=area, source="snapshot" if boss else "visual",
                      quest=boss[0] if boss else None, why=why or ("" if boss else "首领关卡未唯一映射"))


def _server_view(s: RunState, m: AreaMap, view) -> tuple[dict, str]:
    col = s.col + 1
    anchor = view.reachable[0].x
    known = m.rows.get(col, {})
    by_row = {}
    for tile in view.reachable:
        row = min(known, key=lambda y: abs(y - tile.ly), default=None)
        if row is None or abs(row - tile.ly) > ROW_SNAP:
            return {}, "实际可达行不在服务器地图中"
        by_row[row] = tile
    previous = m.rows.get(s.col, {})
    player = TL.player_tile(view.tiles)
    row = s.cur_ly if s.col else next(iter(previous), None)
    if player is not None and (abs(anchor - player.x - TL.COL_DX) > RT.GRID_TOL
                               or row is not None and abs(row - player.ly) > ROW_SNAP):
        return {}, "人物位置与服务器地图不一致"
    if row is None:
        return {}, "人物所在行未经确认"
    if set(m.nexts(s.col, row, EDGE_THR)) != by_row.keys():
        return {}, "实际可达格与服务器连线不一致"
    if view.area != s.area:
        return {}, "当前区域未确认"
    if not s.col:
        hits, _, _ = RT.match_view(m, TL.columns(view.tiles), anchor, col, snap=ROW_SNAP)
        if hits < 2 and not (hits and player is not None):
            return {}, "起点附近可核对的格子不足"
    return by_row, ""


def _server_route(ctx: Ctx, view) -> tuple[dict, Route | None, str]:
    s = ctx.state
    m = s.area_map
    by_row, why = _server_view(s, m, view)
    if why:
        return {}, None, why
    route = _plan(ctx, s.col + 1, sorted(by_row))
    if route.dead_end:
        return {}, None, "从当前可达格无法到达服务器地图出口"
    if not route.ok:
        paths = RT.all_paths(m, s.col + 1, list(by_row), EDGE_THR)
        if {p[0][1] for p in paths} != by_row.keys():
            return {}, None, "从部分实际可达格无法到达出口，无法确认重开条件"
    selected = set(route.path)
    if any((c, y) in selected for c, y, *_ in ctx.services.get("opening_map_dynamic", ())):
        return {}, None, "服务器标记变格影响所选路线"
    anchor = view.reachable[0].x
    for tile in view.tiles:
        shift = round((tile.x - anchor) / TL.COL_DX)
        if (shift < 0 or abs(tile.x - anchor - shift * TL.COL_DX) > RT.GRID_TOL
                or tile.color == "player" or not (tile.kind or tile.label)):
            continue
        col = s.col + 1 + shift
        if any(c == col and abs(y - tile.ly) <= ROW_SNAP and m.kind(c, y) != (tile.kind or tile.label)
               for c, y in selected):
            return {}, None, "画面格子类型变化影响所选路线"
    return by_row, route, ""


def _load_server_map(ctx: Ctx, view) -> bool | None:
    s = ctx.state
    stats = _map_stats(ctx)
    if stats["fallback"]:
        return False
    snapshot = ctx.services.get("opening_map")
    why = _snapshot_reason(ctx, snapshot)
    if not why and (s.col or s.mid_area):
        why = "无法确认位于本层起点"
    if not why:
        try:
            m, quests, changes = openingmap.project(snapshot, s.area)
            entry = ctx.services.pop("opening_map_entry", None)
            if entry is not None and entry[0] == s.area:
                if not any(b["area"] == s.area and b["col"] == 1 and b["id"] == entry[1] for b in snapshot["blocks"]):
                    raise ValueError("上一层出口与当前层起点不相接")
        except (KeyError, TypeError, ValueError) as error:
            why = str(error)
        else:
            s.area_map = m
            ctx.services["opening_map_dynamic"] = changes
            by_row, route, why = _server_route(ctx, view)
            if not why:
                s.map_source = stats["source"] = "server"
                ctx.services["opening_map_shadow"] = (s.area, quests)
                ctx.log.event("opening_map_source", area=s.area, source="server", enter_id=snapshot["enter_id"])
                _record_plan(ctx, route, sorted(by_row))
                return True
            s.area_map = None
            if why in ("实际可达格与服务器连线不一致", "起点附近可核对的格子不足") and not stats.get("recheck"):
                stats["recheck"] = True
                ctx.r.pause(0.25)
                return None
    _map_fallback(ctx, why)
    return False


def _survey(ctx: Ctx, seen: Seen, rc: list) -> None:
    """进新区域：拖着把整张图看一遍，排路线。"""
    s, r = ctx.state, ctx.r
    sv = Survey(r, s.area, EDGE_THR, mid=s.mid_area)
    stats = _map_stats(ctx)
    stats["survey_calls"] += 1
    try:
        m = sv.run(seen)
    except SurveyFailed as e:
        stats["fallback"].append(str(e))
        _go_blind(ctx, str(e))
        return
    finally:
        stats["scan_drags"] += sv.drags
    if m is None:                                # 拖的中途画面变了：回小循环重新看
        return
    snapshot = ctx.services.get("opening_map")
    if not _snapshot_reason(ctx, snapshot) and not s.mid_area and not s.col:
        comparison, quests = openingmap.compare(snapshot, m, sv.starts, EDGE_THR)
        ctx.services["opening_map_shadow"] = (s.area, quests)
        r.log.event("opening_map_shadow", area=s.area, visual_drags=sv.drags, **comparison)
    r.log.say(f"      区域 {s.area} 从当前位置起还有 {m.last} 列：")
    for line in m.describe(EDGE_THR):
        r.log.say("        " + line)
    if s.col:
        m.rows = {s.col + c: rows for c, rows in m.rows.items()}
        m.seen = {s.col + c: rows for c, rows in m.seen.items()}
        m.edges = {s.col + c: edges for c, edges in m.edges.items()}
        m.last += s.col
    s.area_map, s.mid_area = m, False
    s.map_source = stats["source"] = "visual"
    r.log.event("opening_map_source", area=s.area, source="visual")
    starts = sorted(x.ly for x in rc)
    route = _plan(ctx, s.col + 1, starts)
    _record_plan(ctx, route, starts)


def _record_plan(ctx: Ctx, route: Route, starts: list[int]) -> None:
    s, r = ctx.state, ctx.r
    if route.ok:
        s.route = route
        r.log.say(f"      路线：{route.text()}（{route.routes} 条走得通的路里得分期望最高的，约 {route.value:.0f} 分）")
        r.log.event("plan", area=s.area, path=[[c, ly] for c, ly in route.path], value=route.value, routes=route.routes, kinds=route.kinds)
        if ctx.opts.spend and ctx.opts.settle and not s.history_unseen and s.hud.chars is not None and s.hud.relics is not None:
            difficulty = int(ctx.cfg["maze"].get("difficulty", 5))
            baseline = score_if_cleared(s.hud.chars, s.hud.relics, s.score_wins["normal"], s.score_wins["extreme"], difficulty)
            values = tile_values(ctx.cfg["maze"].get("route_values"), s.hud.coins, s.area)
            proposal = RT.score_shadow(s.area_map, s.col + 1, starts, EDGE_THR, route, need_for(ctx),
                                       values, baseline, ctx.opts.settle, difficulty, ctx.services.get("route_tile_seconds", {}))
            if proposal is not None:
                r.log.event("route_score_shadow", area=s.area, **proposal)
        team.pre_route(ctx)


def _check_position(ctx: Ctx, seen: Seen, view) -> bool:
    s, t = ctx.state, ctx.state.tmp
    m = s.area_map
    if m is None or s.blind or not m.rows:
        return False
    got = RT.locate(m, TL.columns(view.tiles), view.reachable[0].x, s.col + 1, EDGE_THR, snap=ROW_SNAP)
    if got is None:
        t.position_doubt = None
        return False
    where = (got.col, got.ly)
    if t.position_doubt != where or ctx.came_from != "map":
        t.position_doubt = where
        ctx.log.event("position_doubt", area=s.area, col=s.col, now=got.col, hits=got.hits, misses=got.misses)
        ctx.r.wait_leave(seen.page, 1.0)
        ctx.keep_going()
        return True
    old = s.col
    if got.col < old:
        undone = min(old - got.col, len(s.area_moves), len(s.moves))
        if undone:
            del s.area_moves[-undone:]
            del s.moves[-undone:]
    else:
        skipped = ["unknown"] * (got.col - old)
        skipped[-1] = m.kind(got.col, got.ly) or "unknown"
        s.area_moves.extend(skipped)
        s.moves.extend(skipped)
    s.col, s.cur_ly, s.route = got.col, got.ly, None
    team.pre_route(ctx)
    t.position_doubt = None
    ctx.log.say(f"      核对两帧地图后，修正人物位置：区域 {s.area} 第 {old} 列 → 第 {s.col} 列。")
    ctx.log.event("position_fix", area=s.area, was=old, now=s.col, ly=s.cur_ly, hits=got.hits, misses=got.misses, moves=len(s.moves))
    return False


def _choose_tile(ctx: Ctx, rc: list, view):
    """按全图路线或本区域的可达格分值选下一格。"""
    s, m = ctx.state, ctx.state.area_map
    if s.blind:
        return _blind_pick(ctx, rc)
    if s.map_source == "server":
        by_row, route, why = _server_route(ctx, view)
        if why:
            _route_lost(ctx, why)
            return None
        return by_row[route.row_for(s.col + 1)] if _accept(ctx, route) else None
    _, misses, _ = RT.match_view(m, TL.columns(view.tiles), rc[0].x, s.col + 1, snap=ROW_SNAP)
    if s.col >= m.last or misses >= RT.MISS_TO_DOUBT:
        _route_lost(ctx, "眼前格子与全图冲突，未能可靠定位")
        return _blind_pick(ctx, rc) if s.blind else None
    known = sorted(m.rows.get(s.col + 1, {}))

    def row_of(tile) -> int:
        near = min(known, key=lambda y: abs(y - tile.ly), default=tile.ly)
        return near if abs(near - tile.ly) <= ROW_SNAP else tile.ly

    by_row = {row_of(x): x for x in rc}
    glow = sorted(by_row)
    if s.col >= 1 and s.cur_ly is not None:
        guess = m.nexts(s.col, s.cur_ly, EDGE_THR)
        if guess != glow:
            ctx.services.pop("opening_map_shadow", None)
            ctx.log.say(f"      注意：看全图时判断从这格能去 {'/'.join(row_name(y) for y in guess) or '（无）'}，"
                        f"实际发光的是 {'/'.join(row_name(y) for y in glow)}，以实际为准。")
            ctx.log.event("edge_mismatch", area=s.area, col=s.col, ly=s.cur_ly, guess=guess, glow=glow)
    for ly, x in by_row.items():                 # 走到跟前看得更清楚：补上这一列的格子类型
        m.set_tile(s.col + 1, ly, x.kind, True)
    route = _plan(ctx, s.col + 1, glow)
    if not route.ok and not route.dead_end:
        starts = {path[0][1] for path in RT.all_paths(m, s.col + 1, glow, EDGE_THR)}
        if misses or starts != set(glow):
            _route_lost(ctx, "格子类型或连线存在疑点，无法核对重开条件")
            return _blind_pick(ctx, rc) if s.blind else None
    if not _accept(ctx, route):
        return _blind_pick(ctx, rc) if s.blind else None
    want = route.row_for(s.col + 1)
    return by_row[want] if want in by_row else min(rc, key=lambda x: abs(x.ly - want))


# ---------------------------------------------------------------- 最终首领跟前、撤退
SHOP_BEST = 3600             # 最后一家商店的实战经验阈值，不是理论上限


def _early_retreat_before_shop(ctx: Ctx, tile) -> bool:
    """进最后一家店之前先算一次：按商店经验阈值加分仍到不了分数线，就不进店、直接撤退，省下逛商店的时间。

    只在区域 5、最后一格是首领的那家店、勾了使用门票并设了分数线时生效；不用它断言商店最高可能得分。
    """
    s, o = ctx.state, ctx.opts
    if not getattr(o, "early_retreat", False) or not o.spend or not o.settle:
        return False
    if s.area != 5 or s.history_unseen or (tile.kind or tile.label) != "shop":
        return False
    m = s.area_map
    col = s.col + 1
    if m is None or not m.complete or col != m.last - 1 or set(m.rows.get(m.last, {}).values()) != {"boss"}:
        return False
    chars, relics = s.hud.chars, s.hud.relics
    if chars is None or relics is None:
        return False
    difficulty = int(ctx.cfg["maze"].get("difficulty", 5))
    projected = score_if_cleared(chars, relics, s.score_wins["normal"], s.score_wins["extreme"], difficulty)
    if projected + SHOP_BEST >= o.settle:
        return False
    why = (f"现在 {projected:,} 分，按商店经验阈值加 {SHOP_BEST:,} 分也只有 {projected + SHOP_BEST:,}，"
           f"到不了 {o.settle:,}")
    s.want_retreat(why, restart=True)
    ctx.log.say(f"      {why}：不进商店了，撤退重开。")
    ctx.log.event("early_retreat", area=s.area, col=s.col, chars=chars, relics=relics,
                  projected=projected, bound=SHOP_BEST, threshold=o.settle)
    return True


def _final_score(ctx: Ctx) -> int | None:
    """走到最终首领跟前时估一下分：把它打掉的话最终分数是多少（公式见 score.py，和 V1.14 一样）。"""
    s = ctx.state
    if s.final_score is not None:
        return s.final_score
    if s.history_unseen:                         # 中途接手的：接手以前打了几场普通战、几场极难看不到，估出来只会偏低，干脆不估（2026-12-04 你定的）
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      这一局是中途接手的：接手以前打了几场普通战、几场极难我没看到，不估分。")
            ctx.log.event("final_score", score=None, why="history_unseen", chars=s.hud.chars, relics=s.hud.relics,
                          normal_seen=s.score_wins["normal"], extreme_seen=s.score_wins["extreme"])
        return None
    c, rl = s.hud.chars, s.hud.relics
    n, e = s.score_wins["normal"], s.score_wins["extreme"]
    if c is None or rl is None:
        if not s.tmp.score_said:
            s.tmp.score_said = True
            ctx.log.say("      左下角的角色数 / 遗物数没读出来，这一趟算不了分数。")
        return None
    s.final_score = score_if_cleared(c, rl, n, e)
    ctx.log.say(f"      现在：角色 {c}、遗物 {rl}，普通战 {n} 场、极难 {e} 场" + (f"，金币还剩 {s.hud.coins}" if s.hud.coins is not None else "")
                + f"。把最终首领打掉的话，最终分数是 {s.final_score:,}。")
    ctx.log.event("final_score", score=s.final_score, chars=c, relics=rl, normal=n, extreme=e, coins=s.hud.coins)
    console.progress(score=f"{s.final_score:,}")
    return s.final_score


def _final_gate(ctx: Ctx, seen: Seen) -> LapResult | None:
    """未预授权时只询问当前局；开始时已授权的自动分数线不变。"""
    s, o = ctx.state, ctx.opts
    s.at_final = True
    ctx.log.shot(seen.img, "before_final_boss", png=True)
    score = _final_score(ctx)
    if not o.spend and ctx.services.get("soak"):     # 只在开发时的连跑测试：走到这里就算成了，撤退（不用门票）再跑下一局
        s.settled = "soak"
        ctx.log.say("      连跑测试：走到最终首领跟前了" + (f"（把它打掉能得 {score:,} 分）" if score is not None else "") + "，这一局到此为止，撤退。")
        ctx.log.event("settle", decision="soak", score=score, want=o.settle)
        s.want_retreat("连跑测试：走到最终首领跟前，撤退（不用门票）", restart=False)
        return None
    if not o.spend:
        estimate = f"预计 {score:,} 分。" if score is not None else "估分未确认。"
        prompt = ("【最终首领确认】" + estimate + "继续打完并结算会用掉 1 张迷宫通行证。"
                  "只授权当前这一局；直接回车保留当前局。 [stop/ticket] ")
        ctx.log.event("final_ticket_prompt", score=score, threshold=o.settle)
        waiting = time.monotonic()
        response = console.ask_stoppable(prompt, ctx.r.stop)
        ctx.r.t0 += time.monotonic() - waiting
        if response.casefold() == "ticket":
            s.settled = "fight"
            ctx.log.say("      已确认继续打完本局；通关结算用 1 张门票。不会修改「使用门票」选项。")
            ctx.log.event("settle", decision="fight", score=score, want=o.settle, why="confirmed_final_ticket")
            return None
        s.settled = "hold"
        why = "已在最终首领前停下并保留当前局；未使用门票。"
        ctx.log.event("settle", decision="hold", score=score, want=o.settle, why="final_ticket_not_confirmed")
        return LapResult(ok=True, at_final=True, hold=True, why=why, score=score)
    if o.settle > 0 and score is None and s.history_unseen:
        s.settled = "fight"
        ctx.log.say(f"      这一局是中途接手的，不估分，也不按你定的 {o.settle:,} 分撤退：接着打最终首领。打完游戏会自动结算，用掉 1 张门票（这一次勾了「使用门票」）。")
        ctx.log.event("settle", decision="fight", score=None, want=o.settle, why="history_unseen")
        return None
    if o.settle > 0 and (score is None or score < o.settle):
        s.settled = "redo"
        why = (f"估分 {score:,} 不到你定的 {o.settle:,}" if score is not None else f"分数没算出来，没法和你定的 {o.settle:,} 比") + "，不结算，撤退重打"
        ctx.log.say(f"      {why}。")
        ctx.log.event("settle", decision="redo", score=score, want=o.settle)
        s.want_retreat(why, restart=True)
        return None
    s.settled = "fight"
    ctx.log.say((f"      估分 {score:,}" + (f" 达到你定的 {o.settle:,}" if o.settle > 0 else "") if score is not None
                 else "      中途接手的一局，不估分" if s.history_unseen else "      分数没算出来（你没定分数线）")
                + "：打最终首领。打完游戏会自动结算，用掉 1 张门票（这一次勾了「使用门票」）。")
    ctx.log.event("settle", decision="fight", score=score, want=o.settle)
    return None


def _retreat(ctx: Ctx, seen: Seen, ready: bool) -> None:
    """决定撤退了：等这一格的内容处理完（有发光的格子），点地图上的「撤退（无报酬）」。"""
    t = ctx.state.tmp
    if ready or t.map_idle >= 2:
        tap_key(ctx, seen, "map.retreat", f"撤退（无报酬）——{ctx.state.why}")
        t.map_idle = 0
    else:
        t.map_idle += 1
        ctx.r.wait_leave(seen.page, 3.0)
        ctx.keep_going()


def on_end(ctx: Ctx, seen: Seen) -> None:
    """「结束确认」。首领战失败后三个按钮的那种只点「撤退（无报酬）」；普通的那种要看到「将返还迷宫通行证」才点确认。"""
    s = ctx.state
    marks = ctx.eyes.end_dialog(seen.img)
    if marks["three"]:
        if ctx.r.tap(seen, BOX["end3.retreat"], "撤退（无报酬）——不带报酬、退回通行证") != "changed":
            s.ended = True
    elif marks["refund"]:
        if ctx.r.tap(seen, BOX["end.ok"], "确认（撤退，退回通行证）") != "changed":
            s.ended = True
    else:
        halt(ctx, seen, "end_without_refund", "「结束确认」里没看到「将返还迷宫通行证」这行字，不点确认，停下")
    ctx.r.wait_leave(seen.page)


# ---------------------------------------------------------------- 移动确认
def _clear_move(t) -> None:
    t.pending_ly = t.pending_kind = None
    t.arriving, t.arrive_wait = False, 0


def _commit_move(ctx: Ctx, kind: str) -> None:
    s, t = ctx.state, ctx.state.tmp
    ly = t.pending_ly
    if s.area_map is not None and ly is not None:
        rows = s.area_map.rows.get(s.col + 1, {})
        near = min(rows, key=lambda y: abs(y - ly), default=ly)
        if abs(near - ly) <= ROW_SNAP:
            ly = near
    s.step_on(kind, ly)
    ctx.services["route_tile_started"] = (kind, time.monotonic())
    _clear_move(t)
    prev = s.fight
    s.fight = Fight(kind=kind, score_tile=kind in s.score_wins) if kind in BATTLE_KINDS else None
    area, quests = ctx.services.get("opening_map_shadow", (0, {}))
    ctx.services.pop("opening_quest_shadow", None)
    if s.fight is not None and area == s.area:
        ctx.services["opening_quest_shadow"] = (s.fight, quests.get((s.col, ly)))
    if s.fight is not None and prev is not None and prev.result is False and prev.kind == kind:
        s.fight.lost, s.fight.attempt = prev.lost, prev.attempt
    if s.area_map is not None and ly is not None:
        s.area_map.set_tile(s.col, ly, kind if kind != "unknown" else None, True)
    ctx.log.event("move_committed", area=s.area, col=s.col, tile=kind, ly=ly)
    sync = getattr(ctx.judge, "sync_route", None)
    if callable(sync):
        sync(s, single=ctx.opts.boss3)


def observe_move(ctx: Ctx, seen: Seen) -> None:
    """在处理格子内容前，把已经实际进入的格子记入路线。"""
    s, t = ctx.state, ctx.state.tmp
    if not (t.arriving or t.pending_ly is not None):
        return
    if seen.page in ("home", "adventure", "lab_home", "dlg_daychange"):
        _clear_move(t)
        return
    if seen.page not in MOVE_CONTENT:
        return
    content = MOVE_CONTENT[seen.page]
    kind = t.pending_kind
    if content == "battle":
        if kind in BATTLE_KINDS:
            _commit_move(ctx, kind)
    elif content is not None:
        if kind == content or (not t.arriving and kind is None):
            _commit_move(ctx, content)
    elif kind in ("mark", "relic"):
        _commit_move(ctx, kind)


def on_move(ctx: Ctx, seen: Seen) -> LapResult | None:
    s, t = ctx.state, ctx.state.tmp
    kind = ctx.eyes.move_kind(seen.img)
    if kind is None:
        halt(ctx, seen, "move_type_unreadable", "「移动目标确认」里写的格子类型没认出来，停下")
    ctx.log.say(f"      这一格是：{MOVE_NAMES[kind]}")
    ctx.log.event("move_type", tile=kind)
    if s.map_source == "server" and t.pending_kind and t.pending_kind != kind:
        expected = t.pending_kind
        _clear_move(t)
        _route_lost(ctx, f"移动确认显示格子由 {expected} 变为 {kind}")
        tap_key(ctx, seen, "move.cancel", "取消（重新核对变格后的路线）")
        return None
    if kind == "boss" and s.area == 5 and s.settled != "fight":      # 地图上没认出下一格是首领、到了确认框才知道
        held = _final_gate(ctx, seen) if not s.settled else None
        if s.settled != "fight":
            _clear_move(t)
            tap_key(ctx, seen, "move.cancel", "取消（这一次不打最终首领）")
            return held
        if not ctx.opts.spend:
            ctx.keep_going()
            return None  # 同样不使用询问前的移动确认截图。
    team.pre_route(ctx, kind)
    if not ctx.opts.experimental_speed and kind == "mark":                         # 地图上没认准、到了确认框才知道是印记格
        team.pre_marks(ctx)
    result = ctx.r.tap(seen, BOX["move.ok"], f"确认（移动到{MOVE_NAMES[kind]}）")
    if result == "changed":
        _clear_move(t)
        return None
    t.arriving, t.arrive_wait, t.pending_kind = True, 0, kind
    ctx.r.wait_leave(seen.page)
    return None


PAGES = {
    "map": Page(on_map, same_limit=12),
    "dlg_move": Page(on_move, stage=INSIDE),
    "dlg_monster": Page(on_monster, stage=INSIDE),
    "dlg_end": Page(on_end, stage=INSIDE),
}

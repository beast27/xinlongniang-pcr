"""极难多敌识别。看得到特征才把具体关卡交给编队；否则照旧用本层通用队。"""
from __future__ import annotations

from longniang_pcr.maze.common import tap_wait
from longniang_pcr.ops.layout import BOX
from longniang_pcr.ops.vision import extreme as ex

DETAIL_RETURN_WINDOW = 1.5    # 从关闭点击结束起；等的是原敌阵真正恢复，不是固定延迟。


def resolve(quests, unit, count, slot=None):
    matches = [q for q in quests if any(e.unit == unit for e in q.enemies)] if unit else []
    qids = [q.id for q in matches]
    if len(matches) != 1:
        return None, qids, "本层关卡不唯一" if matches else "本层无匹配"
    q = matches[0]
    expected = 2 if unit in ex.SPECIAL else 5
    if len(q.enemies) != count or count != expected:
        return None, qids, "敌人数不符"
    if sum(e.unit in ex.NAMES for e in q.enemies) != 1:
        return None, qids, "关卡含多个特征"
    if slot is not None and q.enemies[slot].unit != unit:
        return None, qids, "详情位置与关卡不符"
    return q.id, qids, ""


def slots_for(quests, count, hint):
    """按库中实际站位决定看哪个ⓘ；旧装置识别只可减少查阅工夫，不能决定关卡。"""
    from longniang_pcr.judge.judge import ENEMY_ALIASES
    alias = ENEMY_ALIASES.get(hint, hint)
    relevant = [q for q in quests if len(q.enemies) == count]
    relevant.sort(key=lambda q: not any(e.name == alias for e in q.enemies))
    ids = ex.SPECIAL if count == 2 else ex.SHADOW
    return list(dict.fromkeys(i for q in relevant for i,e in enumerate(q.enemies) if e.unit in ids))


def identify(ctx, seen, area, hint):
    """返回 (具体关卡或 None, 确认的名字或 None, 是否仍可在此战前页行动)。"""
    gd = ctx.judge.gd
    qs = gd.quests_for("extreme", area, ctx.judge.difficulty) if gd is not None else []
    boxes, scores = ctx.eyes.extreme_scene(seen.img)
    count = len(boxes)
    unit, why = ex.identify_art(scores)
    detail_log = []
    def finish(quest=None, unit=None, candidates=None, reason="", still=True):
        if not quest:
            ctx.log.say(f"      极难阵容未确认：{reason}。不使用指定敌人的快速解。")
        ctx.log.event("extreme_identification", area=area, difficulty=ctx.judge.difficulty,
                      units_visible=count, scores={str(k):v for k,v in scores.items()}, legacy_hint=hint,
                      unit=unit, candidates=candidates or [], quest=quest, reason=reason, detail=detail_log)
        return quest, ex.NAMES.get(unit) if quest else None, still
    if count == 1 and hint and qs:
        # 有独立信息按钮但没有长血条的单敌布局也保留原来的单敌路径。
        old = ctx.judge.quest_of("extreme", area, hint)
        if any(q.id == old and len(q.enemies) == 1 for q in qs):
            return finish(old, candidates=[old], reason="单敌沿用原识别")
    if count not in (2,5) or not qs:
        return finish(reason="未确认双敌或五敌及当前关卡表")
    if why == "角色图像冲突":
        return finish(reason=why)
    if unit is not None:
        quest, candidates, reason = resolve(qs, unit, count)
        return finish(quest, unit, candidates, reason or why)

    # 战前不显示名字；角色的 ⓘ 可打开「魔物详情」。只点实测识别到的图标，绝不盲点。
    slots = slots_for(qs, count, hint)
    if not slots:
        return finish(reason="本层没有这种人数的已知特征阵容")
    if not ctx.eyes.can_read_detail():
        return finish(reason="缺少可靠图像及详情文字识别")
    probe = seen
    before = ex.scene_stamp(seen.img, boxes)
    hands = len(getattr(ctx.r, "hand_asks", []))
    def same_ready(frame):
        if frame.page != "battle_ready" or frame.res.wait or frame.res.busy:
            return False
        other, _ = ctx.eyes.extreme_scene(frame.img)
        return (len(other) == count and len(getattr(ctx.r, "hand_asks", [])) == hands
                and ex.same_scene(before, ex.scene_stamp(frame.img, other))
                and all(abs(a[0]-b[0]) <= 4 and abs(a[1]-b[1]) <= 4
                                             for a,b in zip(boxes, other)))
    for slot in slots:
        arrival = []
        pressed = tap_wait(ctx, probe, boxes[slot], "核对极难敌人详情", timeout=2.5, release=False,
                           same_content=same_ready, on_arrival=arrival.append)
        if pressed == "changed" or not arrival or arrival[0].page != "dlg_monster" or arrival[0].res.busy:
            return finish(reason="详情没有可靠打开", still=False)
        detail = arrival[0]
        unit, reads = ctx.eyes.extreme_detail(detail.img)
        detail_log.append({"slot":slot+1,"reads":reads,"unit":unit})
        returned = []
        interrupted = False
        def accept_return(frame):
            nonlocal interrupted
            if ctx.r.yield_to_hands(frame.page):
                interrupted = True
                return True
            # 认到其他正常页面，立即交还主循环。battle_ready 的动画中间帧还须继续等同一阵容。
            return frame.page != "battle_ready" or same_ready(frame)

        pressed = tap_wait(ctx, detail, BOX["monster.close"], "关闭（已核对敌人详情）",
                           timeout=DETAIL_RETURN_WINDOW, fast=True, release=False,
                           on_arrival=returned.append, arrival_ok=accept_return)
        confirmed = pressed != "changed" and not interrupted and bool(returned) and same_ready(returned[0])
        detail_log[-1]["return_confirmed"] = confirmed
        if not confirmed:
            return finish(reason="没有确认返回原战前页", still=False)
        probe = returned[0]
        if unit is not None:
            quest, candidates, reason = resolve(qs, unit, count, slot)
            return finish(quest, unit, candidates, reason or "详情完整名字")
    return finish(reason="没有查到有效特征；使用通用队")

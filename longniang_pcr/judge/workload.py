"""只约束背景选队题，不改变临场判断或战力评价使用的关卡。"""
from __future__ import annotations


KINDS = frozenset(("normal", "extreme"))
KNOWN = KINDS | {"boss", "mark", "relic", "event", "shop", "start", "exit", "chest"}


def route_kinds(s, next_kind=None):
    """(是否有完整路线证据, 仍可能直接使用的普通/极难题)。

    事件可能额外触发战斗：在实际看到战斗准备页后纳入当前战斗。
    不用胜场数、区域编号或历史平均数推断余下战斗。
    """
    f = getattr(s, "fight", None)
    current = getattr(f, "kind", None) if f is not None and getattr(f, "result", None) is not True else None
    if getattr(s, "rejoin", False):
        return False, KINDS
    # 进了区域首领且主案已确认，之后不再有本区域普通/极难格。
    # 路线刚丢失且首领身份仍待确定时，不据旧 fight 剪掉回退。
    if ((current == "boss" and (getattr(f, "teams", ()) or getattr(s, "route", None)))
            or (next_kind == "boss" and s.area in (3, 5))
            or (s.area in (3, 5) and getattr(f, "kind", None) == "boss" and getattr(f, "result", None) is True)):
        return True, frozenset()
    m, route = getattr(s, "area_map", None), getattr(s, "route", None)
    if (not m or not m.complete or m.area != s.area or not route or not route.ok or route.unsure
            or getattr(s, "blind", False) or getattr(s, "rejoin", False)
            or len(route.path) != len(route.kinds)):
        return False, KINDS
    if s.col and getattr(s, "cur_ly", None) is None:
        return False, KINDS
    if any(col == s.col and ly != s.cur_ly for col, ly in route.path):
        return False, KINDS
    ahead = [(col, ly, kind) for (col, ly), kind in zip(route.path, route.kinds) if col > s.col]
    if [col for col, _, _ in ahead] != list(range(s.col + 1, m.last + 1)):
        return False, KINDS
    if any(kind not in KNOWN or m.kind(col, ly) != kind for col, ly, kind in ahead):
        return False, KINDS
    if next_kind and ahead and next_kind != ahead[0][2]:
        return False, KINDS
    kinds = {k for _, _, k in ahead if k in KINDS}
    if current in KINDS and (not getattr(f, "teams", ()) or getattr(f, "result", None) is False):
        kinds.add(current)
    if next_kind in KINDS:
        kinds.add(next_kind)
    return True, frozenset(kinds)

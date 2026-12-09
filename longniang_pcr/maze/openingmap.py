"""将刷开局交接的地图投影到屏幕行，并保留视觉影子对照。"""
from __future__ import annotations

from longniang_pcr.maze.opening import TYPES
from longniang_pcr.maze.route import AreaMap, all_paths
from longniang_pcr.ops.vision.tiles import ROWS_1, ROWS_2, ROWS_3

ROWS = {1: ROWS_1, 2: ROWS_2, 3: ROWS_3}
KINDS = {v: k for k, v in TYPES.items()}
REVERSE_ROWS = True    # 国服服务器的行号从屏幕下方往上数。


def quest_coverage(snapshot: dict) -> dict:
    counts = {kind: {"nodes": 0, "provided": 0} for kind in ("normal", "extreme", "boss")}
    for block in snapshot.get("blocks", ()):
        kind = KINDS.get(block.get("type"))
        if kind in counts:
            counts[kind]["nodes"] += 1
            quest = block.get("quest")
            counts[kind]["provided"] += type(quest) is int and quest > 0
    for count in counts.values():
        count["provided_rate"] = count["provided"] / count["nodes"] if count["nodes"] else None
    return counts


def project(snapshot: dict, area: int, reverse: bool = REVERSE_ROWS) -> tuple[AreaMap, dict[tuple[int, int], int], list]:
    if not 1 <= area <= 5:
        raise ValueError("服务器地图区域编号无效")
    blocks = [b for b in snapshot["blocks"] if b["area"] == area]
    targets: dict[int, list[dict]] = {}
    for block in snapshot["blocks"]:
        targets.setdefault(block["id"], []).append(block)
    columns: dict[int, list[dict]] = {}
    starts = [b for b in blocks if b["type"] == TYPES["start"]]
    if len(starts) != 1 or starts[0]["col"] != 1:
        raise ValueError("起点数量不符")
    zero = starts[0]["col"]
    for block in blocks:
        columns.setdefault(block["col"] - zero, []).append(block)
    if len(columns) < 2 or sorted(columns) != list(range(len(columns))):
        raise ValueError("服务器地图列不连续")
    m = AreaMap(area=area)
    coords, quests, changes = {}, {}, []
    for col, group in sorted(columns.items()):
        rows = ROWS.get(len(group))
        if rows is None or any(type(b["row"]) is not int for b in group) or len({b["row"] for b in group}) != len(rows):
            raise ValueError("行映射不明确")
        for ly, block in zip(rows, sorted(group, key=lambda b: b["row"], reverse=reverse)):
            kind = KINDS.get(block["type"])
            if kind is None or len(targets[block["id"]]) != 1:
                raise ValueError("未知格子或重复节点")
            coords[block["id"]] = col, ly
            m.set_tile(col, ly, kind, True)
            if type(block.get("quest")) is int and block["quest"] > 0:
                quests[col, ly] = block["quest"]
            if block.get("changed") not in (None, 0, block["type"]):
                changes.append([col, ly, kind, KINDS.get(block["changed"])])
    next_area_starts = [n for n in snapshot["blocks"] if n["area"] == area + 1 and n["type"] == TYPES["start"]]
    for b in blocks:
        col, ly = coords[b["id"]]
        for dest in b["next"]:
            target = targets.get(dest, ())
            if len(target) != 1:
                raise ValueError(f"连线目标不存在或重复：{b['id']} → {dest}")
            if dest in coords and coords[dest][0] == col + 1:
                m.add_edges(col, {(ly, coords[dest][1]): 1.0})
                continue
            if (1 <= area < 5 and col == m.last and len(next_area_starts) == 1
                    and target[0] == next_area_starts[0] and target[0]["col"] == 1):
                m.exits[col, ly] = dest
                continue
            raise ValueError(f"非法层内边或跨层出口：{b['id']} → {dest}")
    if area < 5 and set(m.exits) != {(m.last, ly) for ly in m.rows[m.last]}:
        raise ValueError("服务器地图末列缺少跨层出口")
    if area == 5 and list(m.rows[m.last].values()) != ["boss"]:
        raise ValueError("服务器地图末列没有唯一的最终首领")
    if not all_paths(m, 0, list(m.rows[0]), 1.0):
        raise ValueError("服务器地图起点无法到达出口")
    m.complete = True
    return m, quests, changes


def compare(snapshot: dict, visual: AreaMap, starts: list[int], edge_thr: float) -> tuple[dict, dict]:
    variants = []
    for reverse in (False, True):
        try:
            projected, quests, changes = project(snapshot, visual.area, reverse)
        except (KeyError, TypeError, ValueError) as error:
            return {"matched": False, "why": str(error)}, {}
        first = projected.nexts(0, 416, edge_thr)
        unknown, diffs = [], []
        if first != sorted(starts):
            diffs.append(["starts", first, sorted(starts)])
        if projected.last != visual.last:
            diffs.append(["last", projected.last, visual.last])
        for col in range(1, max(projected.last, visual.last) + 1):
            a, b = projected.rows.get(col, {}), visual.rows.get(col, {})
            for ly in sorted(a.keys() | b.keys()):
                if ly in a and not b.get(ly):
                    unknown.append([col, ly])
                elif b.get(ly) and a.get(ly) != b[ly]:
                    diffs.append(["tile", col, ly, a.get(ly), b[ly]])
            ae = {(la, lb) for la in a for lb in projected.nexts(col, la, edge_thr)}
            be = {(la, lb) for la in b for lb in visual.nexts(col, la, edge_thr)}
            if ae != be:
                diffs.append(["edges", col, sorted(ae - be), sorted(be - ae)])
        variants.append(({"reverse_rows": reverse, "diff": diffs, "unread": unknown, "dynamic": changes}, quests))
    good = [(row, quests) for row, quests in variants if not row["diff"] and not row["unread"] and not row["dynamic"]]
    expected = good[0][1] if len(good) == 1 else {}
    return {"matched": len(good) == 1, "column_offset": -1, "variants": [row for row, _ in variants],
            "why": "" if len(good) == 1 else "列、行、连线、类型或变格仍有未核对项"}, expected


def quest_for(gd, quest: int, kind: str, area: int, difficulty: int) -> int | None:
    selected = gd.quests_for(kind, area, difficulty)
    if any(q.id == quest for q in selected):
        return quest
    ref = gd.quests.get(quest)
    if ref is not None and ref.kind == kind and kind == "boss":
        matches = [q.id for q in selected if q.wave_group == ref.wave_group]
        if len(matches) == 1:
            return matches[0]
    return None


def boss_for(snapshot: dict, gd, area: int, difficulty: int) -> tuple[int, str] | None:
    """只接受本层可达、无变格且唯一的末列首领。"""
    try:
        projected, quests, changes = project(snapshot, area)
        bosses = [(col, row) for col, rows in projected.rows.items() for row, kind in rows.items() if kind == "boss"]
        if len(bosses) != 1 or bosses[0][0] != projected.last or any(change[:2] == list(bosses[0]) for change in changes):
            return None
        if not any(path[-1] == bosses[0] for path in all_paths(projected, 0, list(projected.rows[0]), 1.0)):
            return None
        quest = quest_for(gd, quests.get(bosses[0]), "boss", area, difficulty)
    except (KeyError, TypeError, ValueError):
        return None
    if quest:
        return quest, gd.quests[quest].main.name


def current_account(revision: str | None) -> bool:
    from longniang_pcr.maze import opening_account
    try:
        return bool(revision and opening_account.load().revision == revision)
    except (OSError, ValueError):
        return False

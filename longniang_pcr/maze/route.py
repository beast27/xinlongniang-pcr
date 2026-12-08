"""一个区域的地图和寻路（纯计算，不碰画面）。

寻路只有一种算法：给每条走得通的路线算整层的得分期望（路上每个格子值多少分加起来），走期望最高的那条；一样高取靠上的。
勾了重开选项时，那个选项同时是路线的硬条件：先在满足条件的路线里按期望挑，没有满足条件的路线才交给流程重开。
格子的分值见 TILE_VALUES（难度 5 的最终分数），可以在设置的 maze.route_values 里改；商店按手里的金币现算。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from longniang_pcr.maze.score import score

ROW_NAMES = {240: "上", 316: "上", 416: "中", 516: "下", 592: "下"}
KIND_NAMES = {"normal": "普通", "extreme": "极难", "boss": "首领", "mark": "印记", "relic": "遗物", "event": "事件", "shop": "商店",
              None: "非战斗"}
# 每种格子大约值多少分。普通 = 战斗 200 + 角色 200 + 金币折 240；极难 = 战斗 2000 + 角色 200 + 遗物 400 + 金币折 290；
# 印记格 = 3 名角色；遗物格 = 1 个遗物；事件 = 十个事件按默认选法的平均；认不出的格子按 unknown 算。
TILE_VALUES = {"normal": 640, "extreme": 2890, "boss": 0, "mark": 600, "relic": 400, "event": 500, "shop": "auto", "unknown": 250}
SHOP_RATE = 4.4            # 商店里划算的东西平均每 1 分要这么多金币
SHOP_CAP = 13700           # 一家商店连更新两次，划算的东西全买下来大约要这么多金币
SHOP_EARLY_MAX = 350       # 区域 1、2 的商店再有钱也排在遗物格后面


def row_name(ly: int) -> str:
    """行高 → 上 / 中 / 下（取最近的一行；只用来写日志）。"""
    return ROW_NAMES[min(ROW_NAMES, key=lambda y: abs(y - ly))]


def shop_value(coins: int | None, area: int) -> float:
    """路过一家商店大约值多少分：手里的金币在这家店能换成多少分，再按区域打折。
    区域 1、2 打 2.5 折（金币留到后面的商店一样花得掉），区域 3、4 打对折，最后一个区域不打折。金币数没读出来按一个保守的数算。"""
    if coins is None:
        return 400.0 if area >= 3 else 200.0
    k = 1.0 if area >= 5 else (0.5 if area >= 3 else 0.25)
    v = round(k * min(max(coins, 0), SHOP_CAP) / SHOP_RATE)
    return float(min(v, SHOP_EARLY_MAX) if area <= 2 else v)


def tile_values(overrides: dict | None, coins: int | None, area: int) -> dict[str, float]:
    """这一刻每种格子值多少分：默认值 + 设置里改的；商店写 "auto"（默认）时按金币和区域现算。"""
    raw = dict(TILE_VALUES)
    raw.update(overrides or {})
    out = {k: float(v) for k, v in raw.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    if "shop" not in out:
        out["shop"] = shop_value(coins, area)
    return out


@dataclass
class AreaMap:
    area: int = 0
    rows: dict[int, dict[int, str | None]] = field(default_factory=dict)       # 列号 → {行: 标签}；第 0 列是出发点
    seen: dict[int, set[int]] = field(default_factory=dict)                    # 列号 → 确实看到格子的行
    edges: dict[int, dict[tuple[int, int], float]] = field(default_factory=dict)   # 列号 c → {(c 列的行, c+1 列的行): 得分}
    last: int = 0                                                               # 最后一列的列号
    complete: bool = False                                                      # 看到了区域的尽头
    exits: dict[tuple[int, int], int] = field(default_factory=dict)              # 末列格子 → 下一层起点的服务器编号

    def set_tile(self, col: int, ly: int, label: str | None, seen: bool) -> None:
        self.rows.setdefault(col, {})
        if label or ly not in self.rows[col]:
            self.rows[col][ly] = label or self.rows[col].get(ly)
        if seen:
            self.seen.setdefault(col, set()).add(ly)
        self.last = max(self.last, col)

    def add_edges(self, col: int, scores: dict[tuple[int, int], float]) -> None:
        cur = self.edges.setdefault(col, {})
        for k, v in scores.items():
            cur[k] = max(v, cur.get(k, 0.0))

    def kind(self, col: int, ly: int) -> str | None:
        return self.rows.get(col, {}).get(ly)

    def extreme_cols(self) -> list[int]:
        return sorted(c for c, r in self.rows.items() if "extreme" in r.values())

    def nexts(self, col: int, ly: int, thr: float) -> list[int]:
        return sorted(lb for (la, lb), score in self.edges.get(col, {}).items()
                      if la == ly and score >= thr and not self._crossed(col, la, lb, score, thr))

    def _crossed(self, col: int, la: int, lb: int, score: float, thr: float) -> bool:
        """两条过阈值的线交叉成 X 时，只弃掉得分较低的线。"""
        return any((a - la) * (b - lb) < 0 and other >= thr and other > score
                   for (a, b), other in self.edges.get(col, {}).items())

    def crossed(self, thr: float) -> list[tuple[int, int, int, float]]:
        """列出因交叉被排除的连线，供地图识别日志使用。"""
        return [(col, la, lb, score) for col, edges in sorted(self.edges.items()) for (la, lb), score in sorted(edges.items())
                if score >= thr and self._crossed(col, la, lb, score, thr)]

    def describe(self, thr: float) -> list[str]:
        out = []
        for c in range(1, self.last + 1):
            r = self.rows.get(c, {})
            shown = sorted(ly for ly in r if ly in self.seen.get(c, set()) or r[ly]
                           or any(lb == ly and s >= thr for (_, lb), s in self.edges.get(c - 1, {}).items()))
            tiles = "、".join(f"{row_name(ly)}={KIND_NAMES.get(r[ly], '？')}" for ly in shown) or "（没看清）"
            links = "；".join(f"{row_name(la)}→{'/'.join(row_name(lb) for lb in self.nexts(c, la, thr)) or '×'}"
                              for la in shown) if c < self.last else ""
            out.append(f"第 {c} 列：{tiles}" + (f"　｜去下一列：{links}" if links else ""))
        return out


@dataclass(frozen=True)
class Need:
    """重开选项给这个区域的路线加的硬条件（没勾就是空的）。数的都是「从现在往后的路上」还要踩到几个。"""
    marks: int = 0             # 还要踩到几个印记格（第一层没有双角色格就重开）
    no_shop: bool = False      # 不过商店，而且这个区域有极难时路上至少有一个（第二层不能既绕开商店又经过极难就重开）
    extremes: int = 0          # 还要踩到几个极难（第四层没有双极难就重开）

    def __bool__(self) -> bool:
        return bool(self.marks or self.no_shop or self.extremes)


@dataclass
class Route:
    path: list[tuple[int, int]]            # [(列号, 行)]，从下一列开始
    value: float = 0.0                     # 这条路上的格子一共值多少分
    ok: bool = True                        # 走得到尽头，而且勾了的条件都满足
    why: str = ""                          # ok 为假时：差在哪（写日志、告诉玩家）
    dead_end: bool = False                 # 从这里根本走不到尽头（地图多半没看准）：不是重开选项的事
    unsure: bool = False                   # 有没认出来的格子，条件满不满足说不准：按满足算，不为这个重开
    kinds: list[str | None] = field(default_factory=list)
    routes: int = 0                        # 一共比了几条走得通的路

    def row_for(self, col: int) -> int | None:
        return next((ly for c, ly in self.path if c == col), None)

    def text(self) -> str:
        return " → ".join(row_name(ly) + (f"({KIND_NAMES.get(k, '？')})" if k else "") for (_c, ly), k in zip(self.path, self.kinds))


def all_paths(m: AreaMap, col: int, starts: list[int], thr: float) -> list[list[tuple[int, int]]]:
    """从第 col 列的 starts 这几格出发、能走到最后一列的全部走法。一个区域最多 7 列、每列最多 3 格，全列出来也只有几百条。"""
    out: list[list[tuple[int, int]]] = []

    def go(c: int, ly: int, path: list[tuple[int, int]]) -> None:
        path = path + [(c, ly)]
        if c >= m.last:
            out.append(path)
            return
        for nb in m.nexts(c, ly, thr):
            go(c + 1, nb, path)

    for ly in sorted(starts):
        go(col, ly, [])
    return out


def _unmet(kinds: list[str | None], need: Need, has_extreme: bool, lenient: bool) -> str:
    """这条路差在哪（空字符串 = 都满足）。lenient：没认出来的格子按「可能正是要的那种」算。"""
    maybe = sum(k is None for k in kinds) if lenient else 0
    if need.marks and kinds.count("mark") + maybe < need.marks:
        return f"踩不到 {need.marks} 个印记格，最多 {kinds.count('mark')} 个"
    if need.no_shop:
        if "shop" in kinds:
            return "绕不开商店"
        if has_extreme and "extreme" not in kinds and not maybe:
            return "不过商店就走不到极难"
    if need.extremes and kinds.count("extreme") + maybe < need.extremes:
        return f"踩不到 {need.extremes} 个极难，最多 {kinds.count('extreme')} 个"
    return ""


def best_route(m: AreaMap, col: int, starts: list[int], thr: float, values: dict[str, float], need: Need = Need()) -> Route:
    """现在站在第 col−1 列，starts 是第 col 列里现在能走的行。返回得分期望最高的路线；need 是这个区域的硬条件。
    有满足条件的路：在它们里面挑期望最高的。没有：返回期望最高的那条，ok = False、why 写明差在哪，由流程决定重开。"""
    paths = all_paths(m, col, starts, thr)
    if not paths:
        return Route([], ok=False, dead_end=True, why="从这里走不到尽头（地图可能没看准）")
    has_extreme = any(c >= col for c in m.extreme_cols())

    def make(path: list[tuple[int, int]]) -> Route:
        kinds = [m.kind(c, ly) for c, ly in path]
        value = sum(values.get(k if k else "unknown", values.get("unknown", 0.0)) for k in kinds)
        return Route(path, value, kinds=kinds, routes=len(paths))

    def rank(r: Route) -> tuple[float, int]:
        return (r.value, -sum(ly for _c, ly in r.path))                       # 分一样取靠上的

    routes = [make(p) for p in paths]
    top = max(routes, key=rank)
    if not need:
        return top
    strict = [r for r in routes if not _unmet(r.kinds, need, has_extreme, False)]
    if strict:
        return max(strict, key=rank)
    loose = [r for r in routes if not _unmet(r.kinds, need, has_extreme, True)]
    if loose:                                                                  # 有没认出来的格子，说不准：不为这个重开
        best = max(loose, key=rank)
        best.unsure = True
        return best
    nearest = max(routes, key=lambda r: (_closeness(r.kinds, need), rank(r)))   # 离条件最近的那条：它差的就是这张图差的
    top.ok, top.why = False, _unmet(nearest.kinds, need, has_extreme, False)
    return top


def score_shadow(m: AreaMap, col: int, starts: list[int], thr: float, current: Route, need: Need,
                 values: dict[str, float], baseline: int, threshold: int, difficulty: int,
                 samples: dict[str, list[float]]) -> dict | None:
    """同一张图上比较可走路径。未知格继续走视觉策略。"""
    if not m.complete or not current.ok or current.unsure:
        return None
    paths = all_paths(m, col, starts, thr)
    has_extreme = any(c >= col for c in m.extreme_cols())
    if any(m.kind(c, ly) is None for path in paths for c, ly in path):
        return None

    def metrics(path):
        kinds = [m.kind(c, ly) for c, ly in path]
        normal, extreme = kinds.count("normal"), kinds.count("extreme")
        direct = score(0, 0, 0, 0, normal, extreme, 0, difficulty)
        expected = direct - score(0, 0, 0, 0, normal, extreme, 0, 5) + sum(values.get(kind, 0.0) for kind in kinds)
        return {"path": path, "direct": direct, "estimate": round(expected), "seconds": None,
                "uncertain": sorted(set(kinds) & {"event", "shop"}), "counts": Counter(kinds)}

    candidates = [metrics(path) for path in paths if not _unmet([m.kind(c, ly) for c, ly in path], need, has_extreme, False)]
    if not candidates:
        return None
    before = metrics(current.path)
    qualified = [item for item in candidates if m.area == 5 and baseline + item["direct"] >= threshold]
    common = Counter()
    varying = set()
    if len(qualified) > 1:
        common = qualified[0]["counts"].copy()
        for item in qualified:
            common &= item["counts"]
        varying = {kind for item in qualified for kind in item["counts"] - common}
    missing = sorted(kind for kind in varying if len(samples.get(kind, ())) < 2)
    times = {kind: median(samples[kind]) for kind in sorted(varying - set(missing))}
    if len(qualified) > 1 and not missing:
        for item in [*qualified, before]:
            if baseline + item["direct"] >= threshold:
                delta = item["counts"] - common
                if delta.keys() <= times.keys():
                    item["seconds"] = sum(times[k] * n for k, n in delta.items())

    def rank(item):
        enough = m.area == 5 and baseline + item["direct"] >= threshold
        return (enough, -item["seconds"] if enough and item["seconds"] is not None else item["estimate"],
                item["estimate"], -sum(ly for _c, ly in item["path"]))

    after = max(candidates, key=rank)
    shared = set(before["path"]) & set(after["path"])
    different = [{p: m.kind(*p) for p in item["path"] if p not in shared} for item in (before, after)]
    counts = [Counter(cells.values()) for cells in different]
    net = [counts[0] - counts[1], counts[1] - counts[0]]
    timing = {
        "qualified_paths": len(qualified),
        "baseline_only": [[*p, kind] for p, kind in different[0].items()],
        "proposal_only": [[*p, kind] for p, kind in different[1].items()],
        "same_cells": [[*p, m.kind(*p)] for p in sorted(shared)],
        "compared": [{"kind": kind, "samples": len(samples.get(kind, ())),
                      "median_seconds": round(times[kind], 2) if kind in times else None,
                      "baseline_count": net[0][kind], "proposal_count": net[1][kind]} for kind in sorted(varying)],
        "missing": missing,
        "delta_seconds": round(after["seconds"] - before["seconds"], 2)
                         if before["seconds"] is not None and after["seconds"] is not None else None,
    }
    before.pop("counts")
    after.pop("counts")
    at = next((i for i, (a, b) in enumerate(zip(before["path"], after["path"])) if a != b), None)
    return {"baseline": before, "proposal": after, "first_difference": at,
            "predicted_delta": after["estimate"] - before["estimate"], "threshold": threshold, "base_score": baseline,
            "time_comparison": timing,
            "why": "只有第五层已覆盖门槛的路线按耗时比较；相同次数的格子类型抵消，差异项按观测中位数估计"}


def _closeness(kinds: list[str | None], need: Need) -> tuple[int, int, int]:
    """离满足条件有多近（只用来挑一句最贴切的「差在哪」）。"""
    return (min(kinds.count("mark"), need.marks), 0 if (need.no_shop and "shop" in kinds) else 1,
            min(kinds.count("extreme"), need.extremes or (1 if need.no_shop else 0)))


# ---------------------------------------------------------------- 人物到底在哪一列
MISS_TO_DOUBT = 2          # 照原来以为的位置，眼前的格子有这么多格对不上，才去找别的位置（一格对不上多半是看全图时认错了一格）
GRID_TOL = 45.0            # 画面上一列的横坐标离整列这么远以内才算数


@dataclass(frozen=True)
class Where:
    col: int                 # 人物站的那一列（0 = 出发点）
    ly: int | None           # 人物站的那一行（看到人物脚下那一格、或者照连线只有一种可能时才知道）
    hits: int                # 照这个位置，眼前有几格和记下的对上了
    misses: int              # 照原来以为的位置，眼前有几格对不上
    seen_player: bool = False    # 发光那一列左边一列里看到了人物脚下那一格（人物确实不在发光的那一格上）


def match_view(m: AreaMap, cols: list, glow_x: float, glow_col: int, dx: float = 350.0, snap: int = 12) -> tuple[int, int, int | None]:
    """假设发光的那一列（画面上横坐标 glow_x）是第 glow_col 列：眼前看到的格子和记下的地图对上几格、对不上几格，人物脚下那格在哪一行。
    cols = [(列的横坐标, [格子])]（格子要有 ly、kind、label、color）。出发点和走过的列（第 0 列及以左）地图里没记，不比；
    超出这个区域最后一列的格子、落不到记下的行上的格子、两边都认得出类型却不一样的格子，都算对不上。"""
    hits = misses = 0
    player = None
    boss_x = min((x for x, tiles in cols if any(t.label == "boss" for t in tiles)), default=None)
    for x, tiles in cols:
        if boss_x is not None and x > boss_x + GRID_TOL:
            continue
        d = (x - glow_x) / dx
        k = round(d)
        if abs(d - k) * dx > GRID_TOL:
            continue
        c = glow_col + k
        for t in tiles:
            if getattr(t, "color", "") == "player":
                if k == -1:
                    player = t.ly
                continue
            if c < 1:
                continue
            if c > m.last:
                misses += 1
                continue
            rows = m.rows.get(c) or {}
            if not rows:
                continue
            near = min(rows, key=lambda y: abs(y - t.ly))
            if abs(near - t.ly) > snap:
                misses += 1
                continue
            was, now = rows[near], ("boss" if t.label == "boss" else t.kind)
            if was and now:
                if was == now:
                    hits += 1
                else:
                    misses += 1
    return hits, misses, player


def locate(m: AreaMap, cols: list, glow_x: float, expect: int, thr: float, dx: float = 350.0, snap: int = 12) -> Where | None:
    """眼前发光的格子和原来以为的位置（发光的是第 expect 列）对不上时，照看全图记下的地图找人物到底在哪一列。
    原来的位置对得上（对不上的不到 MISS_TO_DOUBT 格）→ None，照旧；换一个位置一格都不错、至少对上两格、而且只有它最好
    （对上的格子更多；一样多时离原来的位置更近）→ 返回那个位置；拿不准 → None。
    2026-12-07 排查包 184829：移动时游戏弹「错误代码：4」，这一步没走成，却当成走过了，往后一直差一列，最后当成「走不到尽头」撤退了。"""
    _h, miss, _p = match_view(m, cols, glow_x, expect, dx, snap)
    if miss < MISS_TO_DOUBT:
        return None
    good = []
    for g in range(1, m.last + 1):
        if g == expect:
            continue
        h, ms, player = match_view(m, cols, glow_x, g, dx, snap)
        if ms == 0 and h >= 2:
            good.append((h, -abs(g - expect), g, player))
    if not good:
        return None
    good.sort(reverse=True)
    if len(good) > 1 and good[0][:2] == good[1][:2]:
        return None
    h, _d, g, ly = good[0]
    seen = ly is not None
    if ly is None and g >= 2:                    # 人物脚下那格没看到：照连线，上一列里只有一格连得到眼前这几格发光的，就是它
        glow = sorted({t.ly for x, tiles in cols if abs(x - glow_x) <= GRID_TOL for t in tiles if getattr(t, "glow", False)})
        fits = [la for la in sorted(m.rows.get(g - 1, {})) if glow and set(glow) <= set(m.nexts(g - 1, la, thr))]
        ly = fits[0] if len(fits) == 1 else None
    return Where(col=g - 1, ly=ly, hits=h, misses=miss, seen_player=seen)

"""先验（《黎明界迷宫：各功能怎么判断》「先验：不模拟就能给每个人打的分」）：只决定「先试谁」，答案还是模拟出来的。

- 单人分（规则 11.7）：训练第三版 ① 学出来的每关每人标准分（满练、低练度两张表）。第 1～4 层的普通 / 极难用第 5 层同序号的；表里没有的人记 −1。
  这一局用哪张表按人分：这个人在黎明界里用的是账号里自己的练度（不低于 NPC 标准）就看满练表，换成 NPC 版的就看低练度表【我自己定的】。
- 强队常客分：从训练里打过的「情况」（一份名单打一关的全部 / 大部分组合）学：每个情况取最强的 max(5, 2%) 支队，
  每人的「超出」= 进最强队的比例 − 5 / 名单人数；同一关的所有情况平均，再向 0 收缩（× n / (n + 2)，情况少的人不乱加分），换成标准分。
- 借别的 box 的强队：各情况里最强的几队按出现次数排；名单里凑得出其中至少 3 人的，缺的位置用先验最高的人补，最多 4 支当开局。
- 练度线性修正：单人分 + 这个人在这个账号里的练度（NPC 版 = 0，越接近账号里最高练度越接近 1）× 2 − 1。只给一队搜索当「多种开局」之一。
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

ROOT_DIR = Path("data") / "train" / "v3"
PRIOR_NAME = "先验.json"
MISSING = -1.0
SHRINK = 2.0
ELITE_FRAC, ELITE_MIN = 0.02, 5
BORROW_MAX, BORROW_KEEP = 4, 3
CHOICE_BASE_W = 0.5                 # 选人 / 印记 / 二选一找基准队：单人分 + 0.5 × 强队常客
UNIT_ORDER_W = 1.0                  # 选人给候选排先后：单人分 + 1 × 强队常客
TRAIN_W = 1.0


def floor5_equiv(gd: Any, quest: int, difficulty: int) -> int:
    q = gd.quests.get(quest)
    if q is None or q.kind == "boss" or q.area == 5:
        return quest
    here = [x.id for x in gd.quests_for(q.kind, q.area, difficulty)]
    five = [x.id for x in gd.quests_for(q.kind, 5, difficulty)]
    if quest not in here or not five:
        return quest
    return five[here.index(quest) % len(five)]


def _z(d: dict[int, float]) -> dict[int, float]:
    if not d:
        return {}
    vals = list(d.values())
    mu = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals))
    return {u: ((v - mu) / sd if sd > 1e-12 else 0.0) for u, v in d.items()}


# ---------------------------------------------------------------- 从训练数据里取「情况」
REF_DIRS = ("refs", "big")


def situations(root: Path, keep: Callable[[str], bool] | None = None, dirs: tuple[str, ...] = REF_DIRS) -> list[dict[str, Any]]:
    """训练第三版里能学强队常客的情况：[{id, quest, roster, ranked: [队…]（从强到弱）, total}]。keep：按情况的编号筛（交叉验证用）；
    dirs：另外从哪几段参考答案里取（每份的 situations）。"""
    base = Path(root) / ROOT_DIR
    out: list[dict[str, Any]] = []

    def add(sid: str, quest: int, roster: Sequence[int], teams: list[tuple], total: int) -> None:
        if keep is not None and not keep(sid):
            return
        if teams:
            out.append({"id": sid, "quest": int(quest), "roster": [int(u) for u in roster], "ranked": teams, "total": int(total)})

    for f in sorted((base / "patterns").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            q = d["question"]
            add(q["id"], q["boss"], q["roster"], [tuple(r[0]) for r in d.get("rows", [])], len(d.get("rows", [])))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for f in sorted((base / "scenarios").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            q = d["question"]
            add(q["id"], q["quest"], q["roster"], [tuple(r[0]) for r in d.get("rows_top", [])], int(d.get("teams", 0)))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for f in sorted((base / "floors").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            q = d["question"]
            teams = [tuple(r["team"]) for r in d.get("top", []) if r]
            add(f.stem, q["quest"], q["roster"], teams, max(len(teams), ELITE_MIN))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for sub in dirs:                                          # 参考答案（覆盖开发题、终检 v2……）里存的情况
        for f in sorted((base / sub).glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                for s in d.get("situations", []):
                    add(s["id"], s["quest"], s["roster"], [tuple(t) for t in s["ranked"]], int(s.get("total", len(s["ranked"]))))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return out


def learn_elite(gd: Any, difficulty: int, sits: Iterable[dict[str, Any]]) -> tuple[dict[int, dict[int, float]], dict[int, list[list[int]]]]:
    """强队常客分（每关每人的标准分）和借来的强队（每关按出现次数排的强队）。"""
    excess: dict[int, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    teams: dict[int, Counter] = defaultdict(Counter)
    for s in sits:
        key = floor5_equiv(gd, s["quest"], difficulty)
        roster = s["roster"]
        n_top = max(ELITE_MIN, math.ceil(ELITE_FRAC * max(1, s["total"])))
        top = s["ranked"][:n_top]
        if not top or not roster:
            continue
        cnt = Counter(u for t in top for u in t)
        base = 5.0 / len(roster)
        for u in roster:
            excess[key][u].append(cnt.get(u, 0) / len(top) - base)
        for t in s["ranked"][:BORROW_KEEP]:
            teams[key][tuple(sorted(t))] += 1
    elite = {}
    for key, per in excess.items():
        raw = {u: (sum(v) / len(v)) * len(v) / (len(v) + SHRINK) for u, v in per.items()}
        elite[key] = _z(raw)
    borrowed = {key: [list(t) for t, _n in c.most_common(40)] for key, c in teams.items()}
    return elite, borrowed


def build(root: Path, gd: Any, difficulty: int, keep: Callable[[str], bool] | None = None, dirs: tuple[str, ...] = REF_DIRS) -> dict[str, Any]:
    sits = situations(root, keep, dirs)
    elite, borrowed = learn_elite(gd, difficulty, sits)
    return {"situations": len(sits), "elite": {str(k): {str(u): round(z, 4) for u, z in v.items()} for k, v in elite.items()},
            "borrowed": {str(k): v for k, v in borrowed.items()}}


# ---------------------------------------------------------------- 用的时候
class Priors:
    def __init__(self, gd: Any, difficulty: int, full: dict[int, dict[int, float]], low: dict[int, dict[int, float]],
                 elite: dict[int, dict[int, float]] | None = None, borrowed: dict[int, list[list[int]]] | None = None, account: Any = None,
                 extra: dict[str, Any] | None = None):
        """extra：先验文件里别的表（quick_order 开局「最有代表性」的场次顺序、relic_table 遗物单件价值表）。"""
        self.gd, self.difficulty = gd, difficulty
        self.full, self.low = full, low
        self.elite_z = elite or {}
        self.borrow = borrowed or {}
        self.account = account
        self.extra = dict(extra or {})
        self._own: dict[int, bool] = {}
        self._train: dict[int, float] | None = None
        self.lent: frozenset[int] = frozenset()     # 这一局名单上只有借来的那一张的角色：当 NPC 版（不管账号里有没有）

    def set_lent(self, units: Any) -> None:
        """这一局名单上借来的角色变了：先验里这几个人改按 NPC 版查。"""
        got = frozenset(int(u) for u in units or ())
        if got != self.lent:
            self.lent, self._own, self._train = got, {}, None

    @classmethod
    def load(cls, root: Path, gd: Any, difficulty: int, account: Any = None) -> "Priors":
        base = Path(root) / ROOT_DIR

        def units(which: str) -> dict[int, dict[int, float]]:
            try:
                d = json.loads((base / f"单人分_{which}" / "训练数据.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
            out = {int(q): {int(u): float(z) for u, z in (t.get("z") or {}).items()} for q, t in (d.get("targets") or {}).items()}
            try:                                                   # 补学新角色（11.8 的替代）的结果合进来
                extra = json.loads((base / f"单人分_{which}" / "补学.json").read_text(encoding="utf-8"))
                for q, t in (extra.get("targets") or {}).items():
                    out.setdefault(int(q), {}).update({int(u): float(z) for u, z in (t.get("z") or {}).items()})
            except (OSError, ValueError):
                pass
            return out

        try:
            p = json.loads((base / PRIOR_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            p = {}
        elite = {int(k): {int(u): float(z) for u, z in v.items()} for k, v in (p.get("elite") or {}).items()}
        borrowed = {int(k): v for k, v in (p.get("borrowed") or {}).items()}
        extra = {k: v for k, v in p.items() if k not in ("elite", "borrowed")}
        return cls(gd, difficulty, units("满练"), units("低练度"), elite, borrowed, account, extra)

    def with_account(self, account: Any) -> "Priors":
        return Priors(self.gd, self.difficulty, self.full, self.low, self.elite_z, self.borrow, account, self.extra)

    def with_built(self, built: dict[str, Any]) -> "Priors":
        """强队常客分、借强队换成另学的一份（交叉验证：只用另一半题学的）。"""
        elite = {int(k): {int(u): float(z) for u, z in v.items()} for k, v in (built.get("elite") or {}).items()}
        borrowed = {int(k): v for k, v in (built.get("borrowed") or {}).items()}
        return Priors(self.gd, self.difficulty, self.full, self.low, elite, borrowed, self.account, self.extra)

    def key(self, quest: int) -> int:
        return floor5_equiv(self.gd, quest, self.difficulty)

    def own(self, u: int) -> bool:
        """这个人在黎明界里用账号里自己的练度（True）还是 NPC 版（False）。没有账号时当满练。"""
        if u in self.lent:
            return False
        if self.account is None:
            return True
        got = self._own.get(u)
        if got is None:
            from longniang_pcr.sim.request import below_npc
            own = getattr(self.account, "units", {}).get(u)
            npc = self.gd.npc.get(u)
            got = own is not None and (npc is None or not below_npc(own, npc, self.gd.units.get(u)))
            self._own[u] = got
        return got

    def unit(self, quest: int) -> dict[int, float]:
        k = self.key(quest)
        f, l = self.full.get(k, {}), self.low.get(k, {})
        people = set(f) | set(l)
        return {u: (f if self.own(u) else l).get(u, (l if self.own(u) else f).get(u, MISSING)) for u in people}

    def elite(self, quest: int) -> dict[int, float]:
        return self.elite_z.get(self.key(quest), {})

    def mix(self, quest: int, w: float) -> dict[int, float]:
        u, e = self.unit(quest), self.elite(quest)
        return {x: u.get(x, MISSING) + w * e.get(x, 0.0) for x in set(u) | set(e)}

    def trained(self, u: int) -> float:
        """练度 0～1：NPC 版 = 0；自己的练度按等级、品级在「NPC 标准 → 账号里最高」之间的位置。"""
        if self._train is None:
            self._train = {}
            units = getattr(self.account, "units", {}) or {}
            self._max = (max([b.level for b in units.values()] + [1]), max([b.rank for b in units.values()] + [1]))
        if u in self._train:
            return self._train[u]
        t = 0.0
        if self.account is not None and self.own(u):
            b = self.account.units.get(u)
            npc = self.gd.npc.get(u)
            nl, nr = (npc.level, npc.rank) if npc is not None else (1, 1)
            ml, mr = self._max
            a = (b.level - nl) / max(1, ml - nl)
            c = (b.rank - nr) / max(1, mr - nr)
            t = max(0.0, min(1.0, (a + c) / 2))
        self._train[u] = t
        return t

    def with_training(self, quest: int) -> dict[int, float]:
        u = self.unit(quest)
        return {x: v + TRAIN_W * (2 * self.trained(x) - 1) for x, v in u.items()}

    def openings(self, quest: int, roster: Sequence[int], size: int = 5) -> list[tuple]:
        """一队搜索的「多种开局」：三种先验（单人分；单人分 + 1 × 强队常客；单人分 + 练度线性修正）各自的最好队和 2 个变体，再加借来的强队。"""
        roster = sorted(set(int(u) for u in roster))
        if len(roster) < size:
            return [tuple(roster)] if roster else []
        out: list[tuple] = []
        for p in (self.unit(quest), self.mix(quest, 1.0), self.with_training(quest)):
            order = sorted(roster, key=lambda u: (-p.get(u, MISSING), u))
            top = order[:size]
            out.append(tuple(sorted(top)))
            for k, alt in ((size - 1, size), (size - 2, size)):
                if alt < len(order) and k >= 0:
                    out.append(tuple(sorted([x for i, x in enumerate(top) if i != k] + [order[alt]])))
        out += self.borrowed(quest, roster, self.unit(quest), size)
        return list(dict.fromkeys(out))

    def borrowed(self, quest: int, roster: Sequence[int], prior: dict[int, float], size: int = 5) -> list[tuple]:
        rs = set(int(u) for u in roster)
        out: list[tuple] = []
        for t in self.borrow.get(self.key(quest), []):
            have = [u for u in t if u in rs]
            if len(have) < 3:
                continue
            fill = sorted((u for u in rs if u not in have), key=lambda u: (-prior.get(u, MISSING), u))[: size - len(have)]
            team = tuple(sorted(have[:size] + fill))
            if len(team) == size and team not in out:
                out.append(team)
            if len(out) >= BORROW_MAX:
                break
        return out

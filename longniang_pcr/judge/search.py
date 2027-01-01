"""出候选队伍、批量模拟、按结果选：判断模块里所有「哪一队好」的问题都走这里。

做法（开发文档「判断和训练」）：列出候选 → 交给 PCRCalculator 批量模拟 → 按结果选。每个候选用几个种子各算一遍
（真机的种子看不到），按胜率、再按中间水平的用时和伤害来比。这里不算任何战斗数值，只比模拟程序给的结果。

找队的办法：先放一批起点（之前算得好的队 + 随机凑的队），用第一个种子粗筛；再拿最好的几队一个一个换人试（局部搜索），
有更好的就接着从它换；靠前的几队补齐全部种子再排名。时间到了就停，给出当时最好的。
一次搜索的进度可以留着下一次接着算（空闲时提前算的就是这样接上的）。
"""
from __future__ import annotations

import random
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from longniang_pcr.sim.request import Battle, Outcome, RESULT_WIN

SEEDS = (666, 667, 668, 669, 670)
WIN_BONUS = 1.0                    # 赢了的那一场：1 + 剩下的时间占比 × 这个数 = 1 + (90 − 用时) / 90（同样赢，越快越高；每快 9 秒加 0.1）
LOSE_CAP = 1.0                     # 输了的那一场：打掉的比例（最多 1）。「差一点打死」和「刚好打死」分数相邻，搜索才有方向可走
#                                    （2026-12-03 用户要训练和龙娘pcr2 的视频一致：改回旧的打分，原来是 0.5 / 0.9）

Team = tuple[int, ...]

# 一批发多少场（2026-12-04 性能档位）：低档时模拟程序只用八分之一的线程，一批 96 场要算好几秒——
# 时间快到了还发一整批，判断就超时；后台在算的那一批太大，当场要答的题也要等它算完。所以按这台电脑现在每秒算几场来定一批多大：
# 每批预估不超过 PIECE_SECONDS 秒（冷启动另设探测上限）；有截止时间时留出余量。
PIECE_SECONDS = 1.0
COLD_RATE = 20.0                    # 未测吞吐时先按保守值探测，不承诺真实回包用时
PIECE_SHARE = 0.30                 # 一批最多用掉剩余预算的三成：留出重试、换候选、回包的余地（低性能档尤其重要）
MIN_PIECE = 4
FIRST_PIECE = 24                   # 还不知道这台电脑多快时，第一批先发这么多
RATE_ALPHA = 0.3
_RATE: dict[bool, float] = {}      # 每秒真算几场（首领战 / 别的分开记）；这个进程里所有评估器共用，档位一变几批以后就跟上


def piece_size(chunk: int, boss: bool, deadline: float | None, now: float | None = None) -> int:
    """下一批发几场；0 = 时间不够了，不发。"""
    rate = _RATE.get(boss)
    if deadline is None:
        return min(chunk, FIRST_PIECE if rate is None else max(MIN_PIECE, int(rate * PIECE_SECONDS)))
    left = deadline - (time.time() if now is None else now)
    if left <= 0:
        return 0
    # 未测吞吐时只发保守探测批；有时限不能用最小批量把上限顶穿。
    estimate = rate if rate is not None else COLD_RATE
    return min(chunk, FIRST_PIECE if rate is None else max(1, int(rate * PIECE_SECONDS)),
               int(left * estimate * PIECE_SHARE))



def learn_rate(boss: bool, simulated: int, seconds: float) -> None:
    """记下这一批真算了几场、用了多久（缓存里查到的不算，太少、太快的不记）。"""
    if simulated < MIN_PIECE or seconds < 0.05:
        return
    r = simulated / seconds
    old = _RATE.get(boss)
    _RATE[boss] = r if old is None else old + RATE_ALPHA * (r - old)


def norm(team: Iterable[int]) -> Team:
    return tuple(sorted(int(u) for u in team))


@dataclass(frozen=True)
class Situation:
    """这一局此刻的状态：拼请求要的「招到的全部角色、手里的遗物、金币、难度」。"""
    roster: tuple[int, ...]
    relics: tuple[int, ...]
    coins: int
    difficulty: int
    borrowed: tuple[int, ...] = ()                  # 名单上只有借来的那一张的角色（按 NPC 版的练度算）
    fast_trusted: bool = field(default=True,repr=False)  # 只有快速模式用；关闭时保留原有局面与随机种子表示

    actual_owned: tuple[int, ...] = field(default=(), repr=False)  # only populated when some recognized units cannot be simulated

    @property
    def owned(self) -> tuple[int, ...]:
        return self.actual_owned or self.roster

    @classmethod
    def of(cls, roster: Iterable[int], relics: Iterable[int], coins: int, difficulty: int,
           borrowed: Iterable[int] = (), *, fast_trusted: bool = True, actual_owned: Iterable[int] = ()) -> "Situation":
        return cls(tuple(sorted(set(int(u) for u in roster))), tuple(sorted(int(r) for r in relics)), int(coins), int(difficulty),
                   tuple(sorted(set(int(u) for u in borrowed))), bool(fast_trusted), tuple(sorted(set(int(u) for u in actual_owned))))

    def plus_units(self, units: Iterable[int]) -> "Situation":
        units = set(units)
        return Situation.of(set(self.roster) | units, self.relics, self.coins, self.difficulty, self.borrowed, fast_trusted=self.fast_trusted,
                            actual_owned=set(self.actual_owned) | units if self.actual_owned else ())

    def plus_relic(self, relic: int) -> "Situation":
        return Situation.of(self.roster, self.relics + (int(relic),), self.coins, self.difficulty, self.borrowed, fast_trusted=self.fast_trusted, actual_owned=self.actual_owned)

    def battle(self, quest: int, team: Team, seed: int, owned: tuple[int, ...] | None = None) -> Battle:
        return Battle(int(quest), self.difficulty, tuple(team), self.owned if owned is None else owned, self.relics, self.coins, int(seed),
                      self.borrowed)


@dataclass
class QuestInfo:
    """一关在搜索里要用的：编号、是不是首领战（要算主敌人剩多少血）、敌人血量合计（输了时算打掉比例的分母）。"""
    id: int
    boss: bool
    hp: int


SURVIVE_BONUS = 0.0                # 调参用（已否决的改法）：打不出伤害的队按存活时间给一点分（+ 这个数 × 存活秒数 / 90）


def value(o: Outcome | None, q: QuestInfo, top: float = 0.0) -> float:
    """一场模拟值多少：赢 = 1 + 剩余时间占比 × WIN_BONUS；输 = 打掉比例 × LOSE_CAP（首领战按主敌人的血算）。没算出来 = 0。"""
    if o is None or not o.ok:
        return 0.0
    if o.result == RESULT_WIN:
        left = max(0.0, 1.0 - o.frames / (90 * 60))
        return 1.0 + WIN_BONUS * left
    sh = LOSE_CAP * share(o, q, top)
    if SURVIVE_BONUS and sh <= 0.0:
        return SURVIVE_BONUS * min(1.0, o.frames / (90 * 60))
    return sh


def share(o: Outcome, q: QuestInfo, top: float = 0.0) -> float:
    """打掉了多少（0～1）。首领战按主敌人：(总血量 - 剩下) / 总血量；别的按造成的伤害 / 敌人血量合计。
    敌人的血量按数据库里的写，难度高了实际可能更多：所以分母取「血量合计」和「这一关见过的最高伤害」里大的那个，
    输了的队之间照样分得出高低。"""
    if o.result == RESULT_WIN:
        return 1.0
    if q.boss and o.boss_hp:
        left = o.boss_left if o.boss_left is not None else o.boss_hp
        return max(0.0, min(1.0, (o.boss_hp - left) / o.boss_hp))
    if q.boss:
        return 0.0
    base = max(float(q.hp), float(top), 1.0)
    return max(0.0, min(0.99, o.damage / base))


@dataclass
class Score:
    """一队在一组关卡、一组种子上的成绩。"""
    team: Team
    runs: int = 0                    # 算了多少场
    seeds: int = 0                   # 每一关都算到了几个种子
    win: float = 0.0                 # 胜率（几关里最低的那一关的）
    mean_win: float = 0.0            # 胜率（几关平均）
    mid: float = 0.0                 # 中间水平的值（每关取中位数，再在几关里取最低）
    mean: float = 0.0                # 平均值
    seconds: float | None = None     # 赢了的那几场用时的中位数（秒）
    share: float = 0.0               # 打掉比例的中位数（几关里最低）
    boss_damage: float = 0.0         # 首领战：一队打掉主敌人多少血（中位数）
    boss_hp: int = 0

    def key(self) -> tuple:
        """排名用：先比最差那关的胜率，再比中间水平，再比平均。"""
        return (round(self.win, 4), round(self.mid, 4), round(self.mean, 4))

    def sort_key(self) -> tuple:
        """排名时用的（算过一次就记着）。"""
        k = self.__dict__.get("_k")
        if k is None:
            k = self.__dict__["_k"] = (self.key(), self.team)
        return k


class Evaluator:
    """批量模拟、记账。sim：能 run(battles, deadline, boss_hp) 的模拟接入（Simulator 或测试用的假货）。"""

    def __init__(self, sim: Any, account: Any, situation: Situation, quests: dict[int, QuestInfo], chunk: int = 48,
                 owned_for: Callable[[Team], tuple[int, ...]] | None = None):
        """owned_for：每一队的「招到的全部角色」各不一样时（开局选三个人），按队给出；不给就都用 situation 里的名单。"""
        self.sim, self.account, self.sit, self.quests, self.chunk = sim, account, situation, quests, chunk
        self.owned_for = owned_for
        self.memo: dict[tuple[Team, int, int], Outcome] = {}
        self.count: dict[Team, int] = {}                # 每一队有几场结果了（成绩缓存看它变没变）
        self.top: dict[int, float] = {}                 # 每一关见过的最高伤害（输了的队算打掉比例时用）
        self._scores: dict[tuple, tuple[int, tuple, Score]] = {}
        self.version = 0                                # 结果每多一批加 1（排名缓存看它）
        self.sims = 0                                   # 这个评估器发出去算的场数（缓存里查到的也算）
        self.halt: Callable[[], bool] | None = None     # 后台在算时挂上：有当场要答的题（或者这道题作废了）就在两批之间停下

    def need(self, teams: Iterable[Team], quests: Iterable[int], seeds: Iterable[int]) -> list[tuple[Team, int, int]]:
        out, seen = [], set()
        for t in teams:
            for q in quests:
                for s in seeds:
                    k = (t, q, s)
                    if k not in self.memo and k not in seen:
                        seen.add(k)
                        out.append(k)
        return out

    def run(self, jobs: list[tuple[Team, int, int]], deadline: float | None, *, reply_grace: float = 0.0) -> int:
        """算这些（队, 关卡, 种子）。按关卡是不是首领战分开发（首领战要每一下命中的记录）。时间到了就不发新的一批。返回算了几场。"""
        done = 0
        timed = hasattr(self.sim, "sent_last")         # 真的模拟程序记着每次真算了几场：按它量这台电脑多快（测试用的假货照原来一批 chunk 场）
        for boss in (False, True):
            part = [j for j in jobs if self.quests[j[1]].boss == boss]
            i = 0
            while i < len(part):
                if deadline is not None and time.time() >= deadline:
                    return done
                if self.halt is not None and self.halt():
                    return done
                # 普通战首验只含一支队。即使测速偏低，也要把这支队的代表关卡放在同一批。
                size = len(part) if reply_grace else piece_size(self.chunk, boss, deadline) if timed else self.chunk
                if size <= 0:
                    return done
                piece = part[i:i + size]
                i += len(piece)
                t0 = time.perf_counter()
                options = {"interrupt": self.halt} if self.halt is not None and hasattr(self.sim, "begin_decision") else {}
                if reply_grace and callable(getattr(self.sim, "decision_trace", None)):
                    options["reply_grace"] = reply_grace
                got = self.sim.run([self.sit.battle(q, t, s, self.owned_for(t) if self.owned_for else None) for t, q, s in piece],
                                   self.account, deadline=deadline, boss_hp=boss, **options)
                if timed:
                    learn_rate(boss, self.sim.sent_last(), time.perf_counter() - t0)
                for k, o in zip(piece, got):
                    if o is not None:
                        if k not in self.memo:
                            self.count[k[0]] = self.count.get(k[0], 0) + 1
                        self.memo[k] = o
                        if o.ok and o.result != RESULT_WIN and float(o.damage) > self.top.get(k[1], 0.0):
                            self.top[k[1]] = float(o.damage)
                        done += 1
                self.version += 1
                self.sims += sum(o is not None and o.ok for o in got)
        return done

    def score(self, team: Team, quests: list[int], seeds: Iterable[int]) -> Score:
        """成绩。同一队、同一组关卡和种子，结果没多就用上一次算的（找队时要反复排名，几千队每次重算太慢）。
        输了的队的打掉比例跟着「这一关见过的最高伤害」变，所以它也算在缓存的条件里。"""
        seeds = tuple(seeds)
        qs = tuple(quests)
        key = (team, qs, seeds)
        stamp = (self.count.get(team, 0), tuple(self.top.get(q, 0.0) for q in qs))
        hit = self._scores.get(key)
        if hit is not None and hit[0] == stamp[0] and hit[1] == stamp[1]:
            return hit[2]
        sc = self._score(team, list(qs), list(seeds))
        self._scores[key] = (stamp[0], stamp[1], sc)
        return sc

    def _score(self, team: Team, quests: list[int], seeds: list[int]) -> Score:
        sc = Score(team)
        per_q_win, per_q_mid, per_q_mean, per_q_share, wins_sec, boss_dmg = [], [], [], [], [], []
        full = len(seeds)
        for q in quests:
            info = self.quests[q]
            outs = [self.memo.get((team, q, s)) for s in seeds]
            outs = [o for o in outs if o is not None and o.ok]
            full = min(full, len(outs))
            if not outs:
                per_q_win.append(0.0)
                per_q_mid.append(0.0)
                per_q_mean.append(0.0)
                per_q_share.append(0.0)
                continue
            top = self.top.get(q, 0.0)
            vals = [value(o, info, top) for o in outs]
            per_q_win.append(sum(1 for o in outs if o.result == RESULT_WIN) / len(outs))
            per_q_mid.append(statistics.median(vals))
            per_q_mean.append(sum(vals) / len(vals))
            per_q_share.append(statistics.median(share(o, info, top) for o in outs))
            wins_sec += [o.seconds for o in outs if o.result == RESULT_WIN]
            sc.runs += len(outs)
            if info.boss:
                hp = next((o.boss_hp for o in outs if o.boss_hp), 0)
                if hp:
                    sc.boss_hp = max(sc.boss_hp, hp)
                    boss_dmg.append(statistics.median([hp if o.result == RESULT_WIN else hp - (o.boss_left if o.boss_left is not None else hp)
                                                       for o in outs]))
        sc.seeds = full
        sc.win, sc.mean_win = min(per_q_win), sum(per_q_win) / len(per_q_win)
        sc.mid, sc.mean = min(per_q_mid), sum(per_q_mean) / len(per_q_mean)
        sc.share = min(per_q_share)
        sc.seconds = round(statistics.median(wins_sec), 1) if wins_sec else None
        sc.boss_damage = statistics.median(boss_dmg) if boss_dmg else 0.0
        return sc


@dataclass
class Search:
    """一次找队：在 pool 里挑 size 个人，对 quests 这几关打得最好的队。可以分几次接着算（进度留在这个对象里）。

    每一步只发一小批（deadline 一到就停），没算到的候选留在 pending 里下一步接着算，所以随时可以停下来让给更急的问题。"""
    ev: Evaluator
    pool: tuple[int, ...]                           # 能上场的人
    quests: list[int]
    size: int
    exclude: set[Team] = field(default_factory=set)            # 不许再上的队（输过的）
    seeds: tuple[int, ...] = SEEDS
    rng_seed: int = 0
    starts: list[Team] = field(default_factory=list)          # 起点（之前算得好的队）
    beam: int = 4                                   # 每一轮从最好的几队出发换人
    neighbors: int = 24                             # 每一队每一轮试几种换法
    keep: int = 3                                   # 补齐全部种子的队数
    tried: set[Team] = field(default_factory=set)
    pending: list[Team] = field(default_factory=list)
    rounds: int = 0
    stale: int = 0                                  # 连着几轮没找到更好的
    done: bool = False                              # 能试的都试过了（人少、组合全试完）
    enumerated: bool = False

    def __post_init__(self) -> None:
        self.rng = random.Random(self.rng_seed)
        self.pool = tuple(sorted(set(self.pool)))
        self.size = min(self.size, len(self.pool))
        self.exclude = {norm(t) for t in self.exclude}
        self._best_key: tuple | None = None
        self._ranks: dict[bool, tuple[tuple, list[Score]]] = {}

    # ---- 候选 ----
    def _ok(self, t: Team) -> bool:
        return len(t) == self.size and t not in self.exclude and set(t) <= set(self.pool)

    def _all_small(self) -> list[Team] | None:
        """人不多的时候（组合不超过 60 种）直接全列出来。"""
        from itertools import combinations
        from math import comb
        if comb(len(self.pool), self.size) > 60:
            return None
        return [norm(c) for c in combinations(self.pool, self.size)]

    def _randoms(self, n: int) -> list[Team]:
        out: list[Team] = []
        for _ in range(n * 6):
            t = norm(self.rng.sample(list(self.pool), self.size))
            if self._ok(t) and t not in self.tried and t not in out:
                out.append(t)
            if len(out) >= n:
                break
        return out

    def _swaps(self, t: Team, n: int) -> list[Team]:
        outside = [u for u in self.pool if u not in t]
        moves = [(i, u) for i in range(len(t)) for u in outside]
        self.rng.shuffle(moves)
        out: list[Team] = []
        for i, u in moves:
            c = norm(t[:i] + (u,) + t[i + 1:])
            if self._ok(c) and c not in self.tried and c not in out:
                out.append(c)
            if len(out) >= n:
                break
        return out

    def add(self, teams: Iterable[Team]) -> None:
        for t in teams:
            t = norm(t)
            if self._ok(t) and t not in self.tried:
                self.tried.add(t)
                self.pending.append(t)

    # ---- 排名 ----
    def ranked(self, full_only: bool = False) -> list[Score]:
        """排名（结果没多就用上一次排的）。"""
        stamp = (self.ev.version, len(self.tried), tuple(self.quests))
        hit = self._ranks.get(full_only)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        scores = []
        seeds = self.seeds if full_only else self.seeds[:1]
        for t in self.tried:
            if t in self.exclude:
                continue
            sc = self.ev.score(t, self.quests, seeds)
            if sc.runs == 0 or (full_only and sc.seeds < len(self.seeds)):
                continue
            scores.append(sc)
        scores.sort(key=Score.sort_key, reverse=True)
        self._ranks[full_only] = (stamp, scores)
        return scores

    def best(self) -> Score | None:
        """全部种子都算过的里面最好的；一队都没有算全时，取只算了第一个种子的里面最好的。"""
        full = self.ranked(full_only=True)
        if full:
            return full[0]
        rough = self.ranked()
        return rough[0] if rough else None

    def top(self, n: int) -> list[Team]:
        """按第一个种子排在前面的几队（这几队要补齐全部种子，换人也从它们出发）。"""
        return [s.team for s in self.ranked()[:n]]

    # ---- 算 ----
    def step(self, deadline: float | None) -> bool:
        """算一小步。返回 False = 没有能再试的了。"""
        if self.size <= 0:
            self.done = True
            return False
        first = self.seeds[:1]
        if self.pending:                                # 上一步没算完的候选
            self.ev.run(self.ev.need(self.pending, self.quests, first), deadline)
            self.pending = [t for t in self.pending if any((t, q, first[0]) not in self.ev.memo for q in self.quests)]
            if self.pending:
                return True
            lead = self.top(self.keep)
            self.ev.run(self.ev.need(lead, self.quests, self.seeds), deadline)
            key = self.ranked()[0].key() if self.ranked() else None
            self.stale = 0 if key is not None and (self._best_key is None or key > self._best_key) else self.stale + 1
            self._best_key = key if key is not None and (self._best_key is None or key > self._best_key) else self._best_key
            self.rounds += 1
            return True
        lead = self.top(self.keep)
        if any(self.ev.need([t], self.quests, self.seeds) for t in lead):
            self.ev.run(self.ev.need(lead, self.quests, self.seeds), deadline)
            return True
        if not self.tried:
            small = self._all_small()
            if small is not None:
                self.enumerated = True
                self.add(small)
            else:
                self.add(self.starts)
                self.add(self._randoms(max(0, 16 - len(self.pending))))
        elif not self.enumerated:
            cands: list[Team] = []
            for t in self.top(self.beam):
                cands += [c for c in self._swaps(t, self.neighbors) if c not in cands]
            cands += self._randoms(4)                   # 每轮再混几个随机的，免得只在一处打转
            self.add(cands)
        if not self.pending:
            self.done = True
            return False
        return True

    def run(self, deadline: float | None, max_rounds: int = 1000, should_stop: Callable[[], bool] | None = None,
            stale_stop: int = 6) -> Score | None:
        while self.rounds < max_rounds and not self.done:
            if should_stop is not None and should_stop():
                break
            if deadline is not None and time.time() >= deadline:
                break
            if not self.step(deadline):
                break
            best = self.best()
            if self.stale >= stale_stop and best is not None and best.seeds >= len(self.seeds) and best.win >= 1.0:
                break                                   # 连着几轮没有更好的，而且已经有每个种子都赢的队了
        return self.best()

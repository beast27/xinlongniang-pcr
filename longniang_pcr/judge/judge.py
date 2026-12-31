"""判断模块：开局选谁、这一仗用哪队、选哪件遗物、招谁、印记怎么点、事件怎么选。

照《黎明界迷宫：各功能怎么判断》的「快速判断」做（正常判断 = 完整方法在训练和终检里当参考答案）：
- 普通 / 极难：整段时间给一次一队搜索（爬山 + 高斯过程的混合，onet.quick_one），先验用单人分，开局用三种先验各自的最好队加借来的强队。
- 首领：时间按 50% / 25% / 12% 分给第一、二、三队，剩下的做修补（boss.quick_boss）；一队打得死就不组别的队。
- 选遗物 / 选人 / 印记 / 公会管理协会：先找基准队，再量每个选项「带上它比基准队好多少」（choice）。
- 开局：粗筛 → 在线模型 → 逐轮淘汰（opening.quick_guild）。
- 战斗一开打，后台就对这一场跑正常判断（完整方法：普通 / 极难 onet.full_one，首领 boss.full_boss），把正在打的队和输过的队排除
  （用户 12-02、12-04 定的：快速判断的队先进去打，打的同时跑正常判断，万一因为随机因素打输了，重打用正常判断的结果）。
  打输了要重打时：正常判断算完了就用它的结果；没算完就先用它目前找到的最好的那队打，重打的时候接着算（prepare_retry、_retry_answer）。
都只通过模拟接入问 PCRCalculator，这里不看屏幕、不点游戏，也不算任何战斗数值。每类问题有时限（设置里的 judge.seconds），
按时限的九成收手；等待的空闲时间在后台提前算接下来要打的关（结果记在同一份记账里，到问的时候直接接上）。

几件只能近似的事（结果里写明，实机核对时看）：
- 普通战斗认不出是哪一关：按这一层全部普通关卡里最难的几关找队（「通用队」），时间够再拿全部关卡验一遍。
- 首领战几队接力：模拟程序每场都按满血开打，所以每队单独算打掉主敌人多少血，合计要比血量多出一截（boss.RELAY_MARGIN）才当打死。
"""
from __future__ import annotations

import dataclasses
from copy import deepcopy
from hashlib import sha256
import difflib
import random
import re
import threading
import time
import zlib
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable

from longniang_pcr.judge import boss as B
from longniang_pcr.judge import choice as C
from longniang_pcr.judge import opening as O
from longniang_pcr.judge import pools as P
from longniang_pcr.judge.answers import BATTLE_CN, Choice, TeamAnswer
from longniang_pcr.judge.gp import begin_model_timing, end_model_timing
from longniang_pcr.judge.onet import Budget, Shooter as _Shooter, full_one, quick_one
from longniang_pcr.judge.prior import CHOICE_BASE_W, UNIT_ORDER_W, Priors
from longniang_pcr.judge.search import SEEDS, Evaluator, QuestInfo, Situation, Team, norm
from longniang_pcr.judge.workload import KINDS, route_kinds
from longniang_pcr.sim.simulator import DECISION_TIMEOUT, SimDown, SimNet
from longniang_pcr.sim import request as R
from longniang_pcr.sim.resource import WorkCancellation
from longniang_pcr.judge.fast_mode import FastBook, FastGate, group as fast_group, REQUIRED as FAST_REQUIRED
from longniang_pcr.judge.coverage import (CoverageBook, CoverGate, Headroom, family as extreme_family, general as general_family,
    special as special_family, COVER_BATCH, COVER_TEAMS, SPECIAL_BATCH, SPECIAL_TEAMS, OPT_PROBES, OPT_SECONDS, OPT_SLICE)

# 画面上的敌人名 → 数据库里的名字（黎明界的「装置」在数据库里叫「·遗物」）。都是游戏里的名字对照，实机核对时再看。
ENEMY_ALIASES = {"炸弹装置": "爆炸·遗物", "破防装置": "破坏·遗物", "护盾装置": "护盾·遗物", "回复装置": "治愈·遗物",
                 "攻击装置": "攻击·遗物", "诅咒装置": "诅咒·遗物", "蜂后": "黄蜂女王"}
NAME_CUTOFF = 0.8
DEFAULT_SECONDS = {"开局": 5, "普通战斗": 5, "极难战斗": 5, "首领战": 5, "选遗物": 5, "选人": 5, "印记": 5, "事件": 5}   # 快速判断一律 5 秒（用户 12-03 定）
TIME_SAFETY = 0.9               # 按时限的九成收手（文档：5 秒的题用 4.5 秒）
SCREEN_QUESTS = 6               # 通用队：先在最难的这么多关上找
BOSS_VERIFY_SECONDS = 2.0       # 首战定案前留给缺失种子的一小段时间
OPENING_ZERO_RETRY = 4.0       # 仅开局完全没有有效结果时，另给一支队一次短补验
NORMAL_REPLY_GRACE = 3.0        # 普通战无已复核队伍时，只给首验留一次独立的收包时段
BASE_SHARE = {"选遗物": 0.7, "选人": 0.6, "印记": 0.6, "事件": 0.6}   # 选择题：找基准队用多少时间
BACKGROUND_STEP = 0.6           # 后台一小步算多久
FULL_MAX_SECONDS = 900.0        # 战斗时在后台跑的正常判断：一道题最多算这么久（不算让开的时间），到了就按目前最好的收尾
PRE_KINDS = ("pre_one", "pre_boss", "pre_extreme", "pre_final")
PRE_SLICE = 12.0                # 提前算首领一次连着算多久，到了就排到后台别的题后面（普通战、极难的提前算也轮得到）
FINAL_TARGET = 60.0
WAIT_SLICE = 2.0                # 实验模式：败北预案和道中题轮流使用模拟程序
PRE_CARRY = 8                   # 局面变了（来了人、拿了遗物、金币变了）换新局面接着算：上一个局面最好的几队带过去当起点
PRE_TRUST = 8.0                 # 打首领时提前算的局面就是现在这个、在这个局面上至少算了这么久：几队接力直接用它的方案，不再快速判断
FULL_ONE = {"cores": 2, "patience": 3, "top_repl": 3, "repl_rounds": 2}    # 普通 / 极难的完整方法（文档「普通战斗和极难战斗」）
BACKGROUND_STEPS = 40           # 一道题后台最多算这么多步
# 道中提前算连结印记（2026-12-05 你要的）：下一格是连结印记格子时，后台把五个属性的随机印记 ×3 一起量，到了印记页面直接挑
PRE_MARK_SECONDS = 9.0          # 一个局面一共算这么久（实际算的时间，让开的不算）；当场答题是 4.5 秒、只量给的三个
PRE_MARK_BASE = 4.5             # 其中找基准队用这么久（当场答题是 2.7 秒）
MARK_TILE = tuple(P.MarkOption("random", 3, "talent", i) for i in range(1, 6))    # 连结印记格子给的是这五种里的三个（真机：「火属性的随机印记×3」）


def relic_star(r: Any) -> int:
    """一件遗物几星：游戏资料的稀有度（1～3）；平常卖 9999 的那五件（标记 5）在商店里是 ★4（商店的价目表：★4 平常 7499 = 9999 打七五折）。"""
    return 4 if int(getattr(r, "price", 0) or 0) >= 9999 else int(getattr(r, "rarity", 0) or 0)


class JudgeDown(Exception):
    """判断模块答不了（没接模拟、又没有训练数据）。迷宫流程见到它就停下。"""


class _JudgeQueueTimeout(JudgeDown):
    """现场判断在时限内没等到工作锁。"""


class NormalTeamTimeout(JudgeDown):
    """普通战的首验和补验结束后仍未取得有效队伍。"""


class Judge:
    def __init__(self, sim: Any, account: Any, cfg: dict[str, Any], log: Any = None):
        self.sim, self.account, self.cfg, self.log = sim, account, cfg, log
        jc = dict(cfg.get("judge") or {})
        self.limits = {**DEFAULT_SECONDS, **(jc.get("seconds") or {})}
        self.difficulty = int((cfg.get("maze") or {}).get("difficulty", 5) or 5)
        self.start_coins = int((cfg.get("maze") or {}).get("start_coins", 5000) or 0)
        self.boss_teams = max(1, int(jc.get("boss_teams", 3) or 3))
        self.background_on = bool(jc.get("background", True))
        self.jobs = dict.fromkeys(("retry", "boss", "marks", "quests"), True)
        self.jobs.update({k: bool(v) for k, v in (jc.get("jobs") or {}).items() if k in self.jobs})
        self.background_cpu = 0.0
        self.background_steps: dict[str, int] = {}
        self.experimental_speed = bool(jc.get("experimental_speed", False))
        self.fast_mode = bool(jc.get("fast_mode", False))
        self.fast_book = FastBook() if self.fast_mode else None
        self.cover_book = CoverageBook(self.fast_book) if self.fast_mode else None
        self._cover_plan = None
        self._cover_priority = None
        self._cover_opt_used = {}
        self._cover_opt_next = 0.0
        self._cover_opt_quiet = None
        self._cover_headroom = Headroom() if self.fast_mode else None
        self.fast_hand_count = None  # 实际 Session 每局绑定运行器接手计数；离线无需运行器
        self._fast_account_stamp = None
        self._fast_account_snapshot = None
        self.root = Path(cfg.get("root") or ".")
        self.gd = None
        self.priors: Priors | None = None
        self.units: dict[int, str] = {}
        self._missing_build_reported: set[int] = set()
        self.relics: dict[int, dict[str, Any]] = {}
        self.hello: dict[str, Any] = {}
        self.evs: dict[tuple, Evaluator] = {}
        self._work = threading.Lock()                  # 同一时间只有一道题在用模拟程序
        self._urgent = threading.Event()               # 有当场要答的题：后台先让开
        self._queue: list[tuple] = []
        self._queue_lock = threading.Lock()
        self._closed = threading.Event()
        self._lap_sealed = threading.Event()
        self._route_scope = None
        self._location = (1, 0)
        self._active_spec = None
        self._active_cancelled = WorkCancellation()
        self.resource_cancels = {}
        self.resource_uses = {}
        self._full: dict[tuple, _Full] = {}            # 战斗时在后台跑的正常判断（见 prepare_retry）；进入区域 3 / 5 以后提前算的首领（见 pre_boss）
        self._final_lock: _FinalTeam | None = None
        self._pre_said: set[Any] = set()               # 这一局里已经说过的（「开始提前算」「首领是谁没看到，不提前算」）
        self._marks: dict[tuple, _MarkPre] = {}        # 道中提前算的连结印记（见 pre_marks；只留最新的一个局面）
        self._nudge = threading.Event()                # 排进了提前算印记：正在算的首领一段先停下让它（它要赶在走到印记格之前算完）
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- 开始和结束
    def start(self) -> None:
        if not self.sim.ready:
            raise JudgeDown(f"没接模拟（{self.sim.status.reason}），也还没有训练数据：编队只问判断模块，这一项做不了")
        self.gd = self.sim.gamedata
        self.units = {u.id: u.name for u in self.gd.units.values() if u.playable or u.id in self.gd.npc}
        self.relics = {r.id: {"名字": r.name, "系列": self.gd.marks.get(r.mark, ""), "标记": r.mark_count, "星": relic_star(r)}
                       for r in self.gd.relics.values()}
        if self.priors is None:
            self.priors = Priors.load(self.root, self.gd, self.difficulty, self.account)
        self.hello = {"模拟": self.sim.status.state, "国服数据": self.sim.status.cn_version, "难度": self.difficulty,
                      "账号角色": len(self.account.units), "先验": "有" if (self.priors.full or self.priors.low) else "没有（按随便的顺序试）"}
        if self.background_on and any(self.jobs.values()):
            self._thread = threading.Thread(target=self._background, name="judge-background", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._closed.set()
        end = time.monotonic() + 5.0
        self.stop_precompute()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, end - time.monotonic()))

    # ---------------------------------------------------------------- 查表
    def quest_of(self, kind: str, area: int, enemy: str | None) -> int | None:
        """画面上认出来的敌人 → 这一层、这个难度会出现的关卡编号。普通战斗、认不出来、对不上都返回 None（用通用队）。"""
        if kind == "normal" or not enemy or self.gd is None:
            return None
        name = ENEMY_ALIASES.get(enemy, enemy)
        quests = self.gd.quests_for(kind, area, self.difficulty)
        main = [q for q in quests if q.main.name == name]
        if len(main) == 1:
            return main[0].id
        anyone = [q for q in quests if any(e.name == name for e in q.enemies)]
        if len(anyone) == 1:
            return anyone[0].id
        if main or anyone:
            return None                                 # 好几关都有它：认不准，按通用队
        names = sorted({e.name for q in quests for e in q.enemies})
        close = difflib.get_close_matches(name, names, n=1, cutoff=NAME_CUTOFF)
        return self.quest_of(kind, area, close[0]) if close and close[0] != name else None

    def boss_name(self, text: str) -> str | None:
        names = sorted({q.main.name for q in self.gd.quests.values() if q.kind == "boss"}) if self.gd else []
        close = difflib.get_close_matches(str(text or ""), names, n=1, cutoff=NAME_CUTOFF)
        return close[0] if close else None

    def relic_of(self, text: str) -> int | None:
        by_name = {v["名字"]: k for k, v in self.relics.items()}
        close = difflib.get_close_matches(str(text or ""), list(by_name), n=1, cutoff=NAME_CUTOFF)
        return by_name[close[0]] if close else None

    def unit_of(self, text: str) -> int | None:
        by_name = {v: k for k, v in self.units.items()}
        close = difflib.get_close_matches(str(text or ""), list(by_name), n=1, cutoff=NAME_CUTOFF)
        return by_name[close[0]] if close else None

    def guild(self, name: str) -> Any:
        """公会名（流程里的标准名，例「王宫骑士团」）→ 游戏资料里的公会（「王宫骑士团（NIGHTMARE）」）。"""
        if self.gd is None:
            return None
        bare = re.sub(r"（.*?）|\(.*?\)", "", str(name or ""))
        for g in self.gd.guilds.values():
            if re.sub(r"（.*?）|\(.*?\)", "", g.name) == bare:
                return g
        return None

    def guild_relics(self, guild: str, extra: bool) -> list[int]:
        g = self.guild(guild)
        return [] if g is None else [g.start_relic] + ([g.add_relic] if extra else [])

    # ---------------------------------------------------------------- 状态
    def can_simulate(self, u: int, lent=()) -> bool:
        if self.units and u not in self.units:
            return False
        # Some controlled search harnesses supply a backend rather than a full GameData.
        if not hasattr(self.gd, "npc"):
            return True
        # An actually borrowed card needs the NPC build; never substitute the player's.
        return u in self.gd.npc or (u not in lent and u in (getattr(self.account, "units", {}) or {}))

    def situation(self, s: Any, roster: Iterable[int] | None = None, *, fast_check: bool = True) -> Situation:
        relics = [r for r in s.relics if isinstance(r, int)]
        coins = s.hud.coins if getattr(s.hud, "coins", None) is not None else self.start_coins
        lent = getattr(s, "borrowed", None) or ()
        if self.priors is not None:
            self.priors.set_lent(lent)
        if roster is not None and self.fast_mode and fast_check:
            roster = tuple(roster)
        trusted = True
        if self.fast_mode and fast_check:
            hands = self.fast_hand_count() if self.fast_hand_count is not None else 0
            verify = getattr(s, "fast_inputs_trusted", None)
            trusted = bool(callable(verify) and verify(hands) and
                           (roster is None or set(roster) == set(s.roster)))
        actual = set(s.roster if roster is None else roster)
        usable = {u for u in actual if self.can_simulate(u, lent)}
        # Keep recognized IDs in owned input, but never fabricate a PlayerList build.
        known = {u for u in actual if not self.units or u in self.units}
        missing = known - usable - self._missing_build_reported
        if missing and self.log is not None:
            self.log.event("sim_build_unavailable", units=sorted(missing))
            self.log.say("      角色已识别，但缺少可用模拟练度，暂不派上场：" + "、".join(self.units.get(u, str(u)) for u in sorted(missing)))
            self._missing_build_reported.update(missing)
        return Situation.of(usable, relics, coins, self.difficulty, lent, fast_trusted=trusted and usable == actual,
                            actual_owned=known if known != usable else ())

    def _quest_info(self, ids: Iterable[int]) -> dict[int, QuestInfo]:
        return {q: QuestInfo(q, self.gd.quests[q].kind == "boss", sum(e.hp for e in self.gd.quests[q].enemies)) for q in ids}

    def _hardest(self, ids: list[int], n: int) -> list[int]:
        """敌人血量合计最多的几关（通用队先在这几关上找）。"""
        return sorted(ids, key=lambda q: -sum(e.hp for e in self.gd.quests[q].enemies))[:n]

    def _boss_target(self, s: Any) -> list[int]:
        """接下来要打的首领：区域 1～3 是区域 3 首领，之后是最终首领。开局看过是谁就只算它，没看过就算这一层会出现的全部 5 个。"""
        area = 3 if s.area <= 3 else 5
        confirmed = getattr(s, "opening_bosses", {}).get(area)
        if confirmed:
            return [confirmed[0]]
        name = (s.bosses or [None, None])[0 if area == 3 else 1]
        q = self.quest_of("boss", area, name) if name else None
        return [q] if q else [x.id for x in self.gd.quests_for("boss", area, self.difficulty)]

    def _ready(self) -> None:
        if self._lap_sealed.is_set():
            raise JudgeDown("本局已结束，不再判断")
        if self.gd is None:
            raise JudgeDown("判断模块还没启动")
        if not self.sim.ready:
            raise JudgeDown(f"模拟程序不能用了（{self.sim.status.reason}），也还没有训练数据")

    def _limit(self, what: str) -> float:
        return float(self.limits.get(what, 5))

    def _budget(self, what: str, t0: float) -> Budget:
        return Budget(deadline=t0 + self._limit(what) * TIME_SAFETY)

    def _live(self, budget: Budget | None = None, what: str = "判断") -> "_Live":
        return _Live(self, budget if budget is not None else Budget(), what)

    def _budget_issue(self, budget: Budget) -> str:
        issue = getattr(self.sim, "decision_issue", lambda: "")()
        if issue:
            return issue
        return "判断预算已用完，当前局面没有验证完成的候选" if budget.done() else ""

    def _choice_miss(self, evaluated: int) -> str:
        """纯超时或没有完成比较可以用保底；资源/网络/进程故障照常报出。"""
        if evaluated:
            return ""
        issue = getattr(self.sim, "decision_issue", lambda: "")()
        if issue and issue != DECISION_TIMEOUT:
            raise JudgeDown(issue)
        return issue or "未返回可用于比较的模拟结果"

    def _first_choice_fallback(self, index: int, what: str, why: str, t0: float) -> Choice:
        if self.log is not None:
            self.log.event("choice_no_result", choice=what, index=index, why=why)
        return Choice(index, by="默认", sims=0,
                      reason=f"模拟无结果备用：{why}；{what}选第一个已识别的候选，继续本局",
                      seconds=round(time.time() - t0, 2))

    def _ev(self, sit: Situation, quests: Iterable[int]) -> Evaluator:
        """同一局此刻的状态、同一组关卡共用一份记账（后台提前算的、上一次问的都在里面，不重算）。"""
        qs = tuple(quests)
        fast = sit.fast_trusted and self._fast_allowed(qs)
        stamp = self._final_stamp() if fast else None
        signature = self._fast_signature(qs) if fast else None
        key = (sit, qs, ("fast",stamp,signature)) if fast else (sit, qs)
        ev = self.evs.get(key)
        if ev is None:
            if len(self.evs) > 40:
                self.evs.clear()
            account=self.account
            if fast:
                # 同一练度/数据版本的各关共享唯一只读快照，避免每个评估器都复制整份角色练度。
                if self._fast_account_stamp != stamp:
                    self._fast_account_stamp=stamp
                    self._fast_account_snapshot=deepcopy(self.account)
                account=self._fast_account_snapshot
            ev = self.evs[key] = Evaluator(self.sim, account, sit, self._quest_info(qs), chunk=96)
            if fast:
                ev.fast_stamp = stamp
                ev.fast_quests = signature
        elif self._urgent.is_set() and ev.memo:
            self._use("shared_evaluator_available")
        return ev

    def _fast_allowed(self, quests):
        return bool(getattr(self,"fast_mode",False) and quests and all(
            q in self.gd.quests and fast_group(self.gd.quests[q]) is not None for q in quests))

    def _fast_signature(self, quests):
        return tuple((q.id,q.limit_time,tuple((e.id,e.unit,e.hp) for e in q.enemies))
                     for q in (self.gd.quests[i] for i in quests))

    def _cover_matrix(self,sit,qid,stamp):
        q=self.gd.quests[qid]
        key=extreme_family(q)
        if key is None:
            return None
        allq=[self.gd.quests[x.id] for x in self.gd.quests_for("extreme",q.area,sit.difficulty)
              if x.id in self.gd.quests]
        qs=[x for x in allq if extreme_family(x)==key]
        # 未纳入当前难度关卡列表的未来关卡仍可现场验证，但不能冒充一般同类全覆盖。
        if qid not in {x.id for x in qs}:
            qs=[q]
        return self.cover_book.scope(sit,stamp,qs)

    def _cover_note(self,action,**data):
        if action=="coverage" and data.get("added"):
            self._cover_opt_quiet=None  # 新证明可能提供新的跨组机会。
        if self.log is not None:
            q=self.gd.quests.get(data.get("quest")) if self.gd is not None else None
            area=q.area if q is not None else self._location[0]
            self.log.event("fast_extreme_"+action,area=area,col=self._location[1] if area==self._location[0] else 0,**data)

    def _fast_cached_pair(self, sit, qs, stamp, generic=False):
        if not sit.fast_trusted or not self._fast_allowed(qs):
            return False
        if len(qs)==1 and self.gd.quests[qs[0]].kind=="extreme":
            m=self._cover_matrix(sit,qs[0],stamp)
            if m is not None and len(m.selected(qs[0]))>=FAST_REQUIRED:
                return True
        limited=self._hardest(list(qs),SCREEN_QUESTS) if generic and len(qs)>SCREEN_QUESTS else qs
        return len(self.fast_book.exact_teams(sit,[self.gd.quests[q] for q in limited],stamp))>=FAST_REQUIRED

    def _fast_gate(self, ev, qs, budget, lost=(),current=()):
        if not ev.sit.fast_trusted or not self._fast_allowed(qs):
            return None
        if len(qs)==1 and self.gd.quests[qs[0]].kind=="extreme":
            m=self._cover_matrix(ev.sit,qs[0],ev.fast_stamp)
            if m is not None:
                return CoverGate(self.cover_book,m,ev,self.gd.quests[qs[0]],budget,lost,current,self._cover_note)
        return FastGate(self.fast_book,ev,[self.gd.quests[q] for q in qs],ev.fast_stamp,budget,lost)

    def _fast_note(self, gate, phase):
        if self.log is not None and gate is not None and len(gate.scores()) >= FAST_REQUIRED:
            self.log.event("fast_mode_ready", phase=phase, quests=gate.ids, teams=[list(s.team) for s in gate.scores()])

    # ---------------------------------------------------------------- 先验
    def _prior(self, quests: Iterable[int], w: float = 0.0) -> dict[int, float]:
        """几关的先验取平均（w：强队常客分的权重）。没有训练数据时都是 −1（按名单顺序试）。"""
        qs = list(quests)
        if self.priors is None or not qs:
            return {}
        acc: dict[int, float] = {}
        for q in qs:
            for u, v in (self.priors.mix(q, w) if w else self.priors.unit(q)).items():
                acc[u] = acc.get(u, 0.0) + v / len(qs)
        return acc

    def _good_teams(self, sit: Situation, size: int) -> list[Team]:
        """训练里可以多给几个起点队（TrainJudge 用）。"""
        return []

    def _openings(self, sit: Situation, quests: list[int], size: int) -> list[Team]:
        out: list[Team] = []
        if self.priors is not None:
            for q in quests[:2]:
                out += self.priors.openings(q, sit.roster, size)
        out += self._good_teams(sit, size)
        return [t for t in dict.fromkeys(norm(t) for t in out) if len(t) == size and set(t) <= set(sit.roster)][:16]

    # ---------------------------------------------------------------- 开局
    def opening(self, guild: str, coins: int, only: Iterable[int] | None = None, extra: Any = None) -> TeamAnswer:
        """开局选哪三个人：3 人打第 1 层全部普通战斗，比平均用时（输了的场按 90 秒 + 30 秒 × 剩余血量）。
        候选 = 名单上认出来的人里去掉不能开局的公主庆典（fes）角色（游戏自己的表）。extra：带不带公会的追加遗物（None = 看阿尔法强化第 31 个节点）。"""
        self._ready()
        t0 = time.time()
        fes = O.fes_of(self.gd)
        cands = sorted({int(u) for u in (only or []) if self.can_simulate(int(u)) and int(u) not in fes})
        if len(cands) < 3:
            raise JudgeDown(f"名单上认得出来、能开局的只有 {len(cands)} 个人，保留选人现场")
        g = self.guild(guild) or _NoGuild()
        quests = O.normals_of(self.gd, self.difficulty)
        if not quests:
            raise JudgeDown("开局模拟缺少第一层普通战关卡资料，保留选人现场")
        add = None if extra is None else bool(extra)
        prior = self._prior([quests[i] for i in range(0, len(quests), 3)])
        order = (self.priors.extra.get("quick_order") if self.priors is not None else None) or None
        budget = self._budget("开局", t0)
        bench = O.Bench(self.sim, self.account, self.gd, g, self.difficulty, quests, budget, add=add, members=cands, coins=coins)
        miss = ""
        notes: list[str] = []
        r = None
        try:
            with self._live(budget, "开局"):
                res = O.quick_guild(bench, budget, prior, order, _stable("opening", guild, tuple(cands)))
                r = next((row for row in res.rows if row.get("battles")), None)
                notes = list(res.notes)
                if r is None:
                    issue = getattr(self.sim, "decision_issue", lambda: "")()
                    if issue and issue != DECISION_TIMEOUT:
                        raise JudgeDown(issue)
                    if bench.ev.sims:
                        # 粗筛有真实回包却不在决赛三组里：不能把可用的成绩误报成零结果。
                        rows = [bench.row(t) for t in bench.trios()]
                        r = max((row for row in rows if row["battles"]),
                                key=lambda row: (row["wins"] / row["battles"], row["battles"], -row["avg"]), default=None)
                        if r is not None:
                            notes.append("决赛没有回包，沿用有实际模拟结果的粗筛候选")
                    miss = issue or "正常开局判断未返回有效战斗结果"
        except _JudgeQueueTimeout as exc:
            miss = str(exc)
        if r is None:
            retry = Budget(deadline=time.time() + OPENING_ZERO_RETRY)
            trio = tuple(sorted(sorted(cands, key=lambda u: (-prior.get(u, -1.0), u))[:3]))
            probe_quests = list(dict.fromkeys([q for q in (order or ()) if q in quests] + quests))[:2]
            if self.log is not None:
                self.log.event("opening_zero_retry", phase="start", why=miss, team=trio,
                               quests=probe_quests, budget_s=OPENING_ZERO_RETRY)
                self.log.say(f"      开局模拟暂时没有有效结果，只补验一组已识别的开局三人（最多 {OPENING_ZERO_RETRY:g} 秒）。")
            try:
                with self._live(retry, "开局补验"):
                    r = bench.probe(trio, probe_quests, retry.deadline)
                    miss = self._choice_miss(r["battles"])
            except _JudgeQueueTimeout as exc:
                miss = str(exc)
            if self.log is not None:
                self.log.event("opening_zero_retry", phase="done", valid=r["battles"] if r else 0, why=miss)
            if not r or not r["battles"]:
                raise JudgeDown(f"开局正常判断和一次限时补验均未返回有效结果（{miss}），保留选人现场")
            notes = ["常规判断零结果后仅补验了这一组，未与其它队伍比较"]
        n = r.get("compared_on") or r["battles"]
        pred = {"赢": r["wins"] >= r["battles"] > 0, "用时秒": r["avg"], "最慢一场": r["slowest"], "赢几场": f"{r['wins']}/{r['battles']}"}
        with_ = f"（加上开局就加入的{self.units.get(bench.extra[0], bench.extra[0])}）" if bench.extra else ""
        reason = (f"三个人{with_}打第一层普通战斗：平均 {r['avg']} 秒（输了的场按 90 秒 + 剩下的血算），比了 {n} 场；" + "；".join(notes))
        return TeamAnswer([list(r["team"])], names=[[self.units.get(u, str(u)) for u in r["team"]]], predicted=pred, sims=bench.ev.sims,
                          reason=reason, seconds=round(time.time() - t0, 2))

    # ---------------------------------------------------------------- 这一仗派谁
    def _fight_quests(self, s: Any) -> tuple[list[int], bool]:
        f = s.fight
        kind = f.kind or "normal"
        if f.quest:
            return [int(f.quest)], False
        if kind == "boss":
            return [x.id for x in self.gd.quests_for("boss", s.area, self.difficulty)], True
        allq = [q.id for q in self.gd.quests_for(kind, s.area, self.difficulty)]
        return allq, True

    def team(self, s: Any, single: bool = False, current: Team | None = None) -> TeamAnswer:
        """这一仗派谁。f.quest 是 None（普通战斗、认不出是哪一关）时给这一层的通用队。首领战可以派几队接力（single = 只许一队）。"""
        self._ready()
        t0 = time.time()
        f = s.fight
        if any(not isinstance(r, int) for r in s.relics):
            return TeamAnswer([], reason="遗物清单里有没读出编号的：遗物必须拿到编号才能发请求，不猜", seconds=0.0)
        if not s.roster:
            return TeamAnswer([], reason="名单是空的", seconds=0.0)
        kind = f.kind or "normal"
        what = BATTLE_CN.get(kind, "普通战斗")
        quests, generic = self._fight_quests(s)
        if not quests:
            return TeamAnswer([], reason=f"第 {s.area} 层、难度 {self.difficulty} 的{what}在游戏资料里一关都没有", seconds=0.0)
        lost = [norm(t) for t in (f.lost or []) if t]
        sit = self.situation(s, fast_check=kind != "boss")
        if not sit.roster:
            return TeamAnswer([], reason="名单中的角色均缺少可用模拟练度", seconds=0.0)
        if kind == "boss" and s.area == 5:
            if generic:
                return TeamAnswer([], reason="最终首领的关卡尚未确认，保留当前局", generic=True)
            budget = self._budget(what, t0)
            with self._live(budget, what):
                return self._final_team(s, sit, quests[0], lost, budget, t0)
        boss = kind == "boss" and not generic and not single and self.boss_teams > 1
        if lost:                                 # 打输了重打：用战斗时在后台跑的正常判断（算完了用结果，没算完用目前最好的）
            ans = self._retry_answer(sit, quests, generic, lost, boss, t0)
            if ans is not None:
                self._use("retry_precomputed")
                return ans
        extreme = (self._full.get(("pre_extreme", sit, tuple(quests), False, ()))
                   if self.experimental_speed and kind == "extreme" and not generic and not lost else None)
        if extreme is not None and extreme.done and not extreme.cancel and (not self.fast_mode or not sit.fast_trusted):
            best = next((sc for sc in extreme.result or [] if sc.seeds == len(SEEDS) and sc.win == 1.0), None)
            if best is not None:
                self._use("pre_extreme")
                if self.log is not None:
                    self.log.event("pre_extreme_used", quest=quests[0], sims=extreme.sims, seconds=round(extreme.seconds, 2))
                return self._one_answer(sit, quests, quests, False, best, self._pre_ev(extreme), 0, t0,
                                        lead="沿用等待时算好的阵容：", method="提前算好的极难阵容")
        budget = self._budget(what, t0)
        with self._live(budget, what):
            extra: list[Team] = []
            lead = ""
            if kind == "boss" and not generic and not lost:     # 进入这一层以后后台提前算过这只首领：拿来用（同时停掉它）
                pre = self._pre_take(int(quests[0]))
                if pre is not None:
                    ans = self._pre_answer(sit, quests, boss, pre, t0)
                    if ans is not None:
                        self._use("pre_boss")
                        return ans
                    extra, lead = self._pre_best(pre), self._pre_lead(pre, sit)
            if extreme is not None and not extreme.cancel:
                extra = self._pre_best(extreme if extreme.ev is not None else extreme.prev)
            if boss:
                return self._boss(sit, quests[0], lost, budget, t0, extra=extra, lead=lead)
            if kind == "normal":
                return self._normal_team(sit, quests, generic, lost, budget, t0, current)
            return self._one(sit, quests, generic, lost, budget, t0, extra=extra, lead=lead,
                             **({"current":current} if kind=="extreme" and not generic and self.fast_mode else {}))

    def _normal_team(self, sit: Situation, allq: list[int], generic: bool, lost: list[Team], budget: Budget,
                     t0: float, current: Team | None) -> TeamAnswer:
        quests = self._hardest(allq, SCREEN_QUESTS) if generic and len(allq) > SCREEN_QUESTS else list(allq)
        ev = self._ev(sit, quests)
        size, roster, bad = min(5, len(sit.roster)), set(sit.roster), set(lost)
        prior = self._prior(quests)
        shooter = _Shooter(ev, quests, budget)
        fast = self._fast_gate(ev, quests, budget, lost)

        def usable():
            return [t for t, _ in shooter.ranked() if len(t) == size and t not in bad and set(t) <= roster]

        first_valid = None
        candidate_source = "reused"
        jobs = []
        try:
            ranked = usable()
            if not ranked:
                lineup = norm(current) if current else ()
                if fast is not None and fast.hints:
                    lineup = fast.hints[0]  # 仍保留原首队收包兜底；先用旧达标队作为当次真实首验
                    candidate_source = "fast_recheck"
                if len(lineup) == size and len(set(lineup)) == size and set(lineup) <= roster and lineup not in bad:
                    if candidate_source != "fast_recheck":
                        candidate_source = "screen"
                else:
                    order = sorted(roster, key=lambda u: (-prior.get(u, -1.0), u))
                    lineup = next((norm(t) for t in combinations(order, size) if norm(t) not in bad), ())
                    candidate_source = "prior"
                if lineup:
                    # 只补这支队未成功返回的关卡，再按同一套代表关卡判是否完整。
                    jobs = [(lineup, q, SEEDS[0]) for q in quests
                            if not ((o := ev.memo.get((lineup, q, SEEDS[0]))) and o.ok)]
                    ev.run(jobs, budget.deadline, reply_grace=NORMAL_REPLY_GRACE)
                    ranked = usable()
            if not ranked:
                _, recovery, _ = getattr(self.sim, "decision_trace", lambda: (0, "", 0.0))()
                issue = self._budget_issue(budget)
                if recovery in ("expired", "received"):
                    raise NormalTeamTimeout("普通战首批和补验均未返回有效队伍，已保留当前编队现场")
                if issue:
                    raise JudgeDown(issue)
                return TeamAnswer([], reason="没有完成验证的普通战候选队伍", sims=ev.sims,
                                  seconds=round(time.time() - t0, 2), generic=generic)
            first_valid = time.time() - t0
            best = ev.score(ranked[0], quests, SEEDS[:1])
            if not budget.done():
                _, fin = quick_one(ev, quests, sit.roster, size, budget, prior, openings=self._openings(sit, quests, size),
                                   rng_seed=_stable(tuple(quests), sit.roster, sit.relics), exclude=lost,
                                   **({"finish_if":fast.check} if fast is not None else {}))
                best = next((sc for sc in fin if sc.seeds >= 1), best)
            if fast is not None:
                best = fast.finish([best])[0]
                self._fast_note(fast,"foreground")
            _, recovery, _ = getattr(self.sim, "decision_trace", lambda: (0, "", 0.0))()
            return self._one_answer(sit, allq, quests, generic, best, ev, budget.deadline or 0.0, t0,
                                    lead="快速模式：当前模拟输入的五种子均达时间线；" if fast is not None and fast.scores() else "",
                                    method=("快速模式（代表关达标队）" if generic else "快速模式（达标队）") if fast is not None and fast.scores() else "普通战首队补验" if recovery == "received" else "快速判断")
        finally:
            if self.log is not None:
                batch, recovery, recovery_seconds = getattr(self.sim, "decision_trace", lambda: (0, "", 0.0))()
                count = len(usable())
                self.log.event("normal_team_decision", first_batch=batch, first_probe_jobs=len(jobs), candidate_source=candidate_source,
                               first_valid_seconds=None if first_valid is None else round(first_valid, 3),
                               valid_at_deadline=0 if recovery else count, valid_candidates=count,
                               deadline_hit=bool(recovery or budget.deadline is not None and time.time() >= budget.deadline),
                               recovery=("verified" if count else "no_candidate") if recovery == "received" else recovery or "none",
                               recovery_seconds=round(recovery_seconds, 3))

    def _one(self, sit: Situation, allq: list[int], generic: bool, lost: list[Team], budget: Budget, t0: float,
             extra: list[Team] | None = None, lead: str = "", current: Team | None = None) -> TeamAnswer:
        quests = self._hardest(allq, SCREEN_QUESTS) if generic and len(allq) > SCREEN_QUESTS else list(allq)
        ev = self._ev(sit, quests)
        size = min(5, len(sit.roster))
        prior = self._prior(quests)
        fast = self._fast_gate(ev,quests,budget,lost,current or ())
        fin = None
        if isinstance(fast,CoverGate) and not generic:
            # 已核实的在场队第一优先；其余可靠覆盖队/旧队先复验，避免再搜新组合。
            good=fast.scores()
            if good and (good[0].team==fast.current or len(good)>=FAST_REQUIRED):
                fin=good
            else:
                fast.check()
                good=fast.scores()
                # 若复验确有反例，按原预算补另一支；一支已可靠且未出现反例可直接用。
                if good and (len(good)>=FAST_REQUIRED or good[0].team==fast.current
                             or not any(fast.matrix.failed(quests[0],t) for t in fast.rechecked)):
                    fin=good
            if fin:
                self._cover_note("reuse",quest=quests[0],team=list(fin[0].team),
                                 kept=bool(fast.current and fin[0].team==fast.current),
                                 covered=len(fast.matrix.coverage(fin[0].team)),groups=len(fast.matrix.quests))
        if fin is None:
            _search, fin = quick_one(ev, quests, sit.roster, size, budget, prior, openings=list(extra or []) + self._openings(sit, quests, size),
                                      rng_seed=_stable(tuple(quests), sit.roster, sit.relics), exclude=lost,
                                      **({"finish_if":fast.check} if fast is not None else {}))
        if fast is not None:
            fin=fast.finish(fin)
            self._fast_note(fast,"foreground")
        fin = [candidate for candidate in fin if candidate.seeds >= 1]
        if not fin and (issue := self._budget_issue(budget)):
            raise JudgeDown(issue)
        if not fin:
            return TeamAnswer([], reason="名单里凑不出没输过的队" if lost else "名单里凑不出能上场的队", sims=ev.sims,
                              seconds=round(time.time() - t0, 2), generic=generic)
        if fast is not None and fast.scores():
            lead += "快速模式：当前模拟输入的五种子均达时间线；"
            if isinstance(fast,CoverGate) and not generic:
                cover=len(fast.matrix.coverage(fin[0].team))
                lead += f"同类已核实覆盖 {cover}/{len(fast.matrix.quests)} 组；"
                if fast.current and fin[0].team==fast.current:
                    lead += "沿用当前编队；"
        return self._one_answer(sit, allq, quests, generic, fin[0], ev, budget.deadline or 0.0, t0, lead=lead,
                                **({"method":"快速模式（代表关达标队）" if generic else "快速模式（达标队）"} if fast is not None and fast.scores() else {}))

    def _one_answer(self, sit: Situation, allq: list[int], quests: list[int], generic: bool, best: Any, ev: Evaluator,
                    deadline: float, t0: float, lead: str = "", method: str = "快速判断") -> TeamAnswer:
        """一队的回答：best 是补齐了 5 个种子的成绩。通用队时间够（deadline 之前）再拿这一层全部关卡验一遍。"""
        checked = False
        if generic and len(allq) > len(quests) and time.time() < deadline:     # 时间够：拿这一层全部关卡验一遍（第一个种子）
            wide = self._ev(sit, allq)
            wide.run(wide.need([best.team], allq, SEEDS[:1]), deadline)
            if all((o := wide.memo.get((best.team, q, SEEDS[0]))) is not None and o.ok for q in allq):
                checked = True
                sc = wide.score(best.team, allq, SEEDS[:1])
                best = _replace_win(best, min(best.win, sc.win))
        n = best.seeds
        where = (f"这一层 {len(allq)} 关里最难的 {len(quests)} 关上找的，{'全部关卡也验过了' if checked else '全部关卡没来得及验'}"
                 if generic and len(allq) > len(quests) else f"{len(quests)} 关" if len(quests) > 1 else "这一关")
        pred = {"赢": best.win >= 0.5, "胜率": round(best.win, 2), "用时秒": best.seconds if best.seconds is not None else "？",
                "打掉比例": round(best.share, 3)}
        reason = lead + (f"按模拟 {n} 个种子里赢 {round(best.win * n)} 次（{where}）" if best.win > 0
                         else f"按模拟打不过：最接近的一队打掉 {best.share * 100:.0f}%（{where}）")
        return TeamAnswer([list(best.team)], names=[[self.units.get(u, str(u)) for u in best.team]], predicted=pred, sims=ev.sims,
                          reason=reason, generic=generic, seconds=round(time.time() - t0, 2), method=method)

    def _boss(self, sit: Situation, quest: int, lost: list[Team], budget: Budget, t0: float,
              extra: list[Team] | None = None, lead: str = "") -> TeamAnswer:
        """首领战：最多 boss_teams 队接力。一队打死（比用时）> 接力打死（比总时间）> 打不死（比打掉多少）。"""
        ev = self._ev(sit, [quest])
        prior = self._prior([quest])
        plan = B.quick_boss(ev, quest, sit.roster, budget, prior, k=self.boss_teams,
                            openings=list(extra or []) + self._openings(sit, [quest], 5),
                            rng_seed=_stable(quest, sit.roster, sit.relics), exclude=lost)
        if (plan is None or not plan.teams) and (issue := self._budget_issue(budget)):
            raise JudgeDown(issue)
        return self._boss_answer(ev, quest, plan, lost, t0, lead=lead, verify=not lost)

    def _build_stamp(self) -> tuple:
        version = getattr(self.sim, "data_key", None)
        return (getattr(getattr(self.sim, "status", None), "program", ""),
                version() if callable(version) else self.gd.version)

    def _final_ev(self, sit: Situation, quest: int, game_id: str) -> Evaluator:
        stamp = self._final_stamp()
        key = sit, (quest,), (game_id, stamp)
        if key not in self.evs:
            if len(self.evs) > 40:
                self.evs.clear()
            self.evs[key] = Evaluator(self.sim, deepcopy(self.account), sit, self._quest_info([quest]), chunk=96)
        return self.evs[key]

    def _final_stamp(self) -> tuple:
        return self._build_stamp(), sha256(self.account.to_json().encode("utf-8")).digest()

    def _final_inputs(self, sit: Situation, quest: int, team: Team) -> tuple:
        return (self._build_stamp(), tuple(u for u in team if u in sit.borrowed),
                R.boss_inputs(sit.battle(quest, team, SEEDS[0]), self.account, self.gd))

    def _final_candidate(self, game_id: str, quest: int, sit: Situation) -> _FinalTeam | None:
        locked = self._final_lock
        if locked and (locked.game_id, locked.quest) == (game_id, quest) and set(locked.team) <= set(sit.roster):
            return locked
        return None

    def _final_event(self, action: str, quest: int, t0: float, **data: Any) -> None:
        if self.log is not None:
            self.log.event("final_boss_plan", action=action, quest=quest, seconds=round(time.time() - t0, 3), **data)

    def _final_team(self, s: Any, sit: Situation, quest: int, lost: list[Team], budget: Budget, t0: float) -> TeamAnswer:
        pre = self._pre_take(quest)
        f = s.fight
        locked = self._final_candidate(s.game_id, quest, sit) if not f.attempt and not lost else None
        if locked and locked.inputs == self._final_inputs(sit, quest, locked.team):
            self._use("final_lock")
            self._final_event("reuse", quest, t0, team=locked.order, seeds=len(locked.results), reason="inputs_match")
            return self._confirmed_final([locked.order], [], t0, 0, locked.results, "沿用第五层预计算")
        ev = self._final_ev(sit, quest, s.game_id)
        book = B.BossBook(ev, quest)
        if locked:
            start = time.time()
            B.verify(book, [locked.team], budget.part(0.35))
            results = _wins(book, locked.team)
            self._final_event("recheck", quest, start, team=locked.team, confirmed=bool(results), reason="inputs_changed")
            if results:
                order = tuple(results[0].players) or locked.order
                return self._confirmed_final([order], [], t0, ev.sims, results, "复验第五层预计算")
        self._final_event("search", quest, t0, reason="recheck_failed" if locked else "retry" if f.attempt else "no_valid_lock")
        extra = [tuple(t) for t in f.reserve]
        if pre and pre.game_id == s.game_id:
            extra.extend(pre.starts)
        if locked:
            extra.insert(0, locked.team)
        extra = list(dict.fromkeys(norm(t) for t in extra if set(t) <= set(sit.roster) and norm(t) not in lost))
        search = time.time()
        seeds_needed = [t for t in book.teams() if t not in lost and book.seconds(t) is not None]
        if seeds_needed:
            B.verify(book, [min(seeds_needed, key=lambda t: (book.seconds(t), t))], budget.part(0.25))
        plan = B.verified_plan(book, None, sit.roster, self.boss_teams, lost)
        if plan is not None and lost:
            self._use("final_retry_cached")
        if plan is None:
            plan = B.quick_boss(ev, quest, sit.roster, budget.part(0.8), self._prior([quest]), k=self.boss_teams,
                                openings=extra + self._openings(sit, [quest], 5), exclude=lost, final_boss=True,
                                rng_seed=_stable(quest, sit.roster, sit.relics))
        available = [t for t in book.teams() if t not in lost and set(t) <= set(sit.roster)]
        if plan is not None:
            B.verify(book, plan.teams, budget)
        plan = B.verified_plan(book, plan, sit.roster, self.boss_teams, lost)
        # 保留验证接力的机会，即使最好的单队只在首种子击杀。
        if (plan is None or len(plan.teams) > 1) and not budget.done():
            for n in range(2, min(self.boss_teams, 3) + 1):
                for group, damage in B.best_plans(book, available, n, 3):
                    if len(group) == n and damage >= B.need_hp(book.hp(), n):
                        B.verify(book, group, budget)
                    if budget.done():
                        break
                checked = B.verified_plan(book, plan, sit.roster, n, lost)
                if checked:
                    plan = checked
                    break
        self._final_event("search_done", quest, search, teams=plan.teams if plan else [])
        if plan is None:
            first = max((sum(bool((o := book.outcome(t, seed)) and o.ok) for seed in SEEDS) for t in available), default=0)
            reason = f"最终首领队数置信不足（单队最多复核 {first}/{len(SEEDS)} 个种子），保留当前局"
            self._final_event("insufficient", quest, t0, max_seeds=first, required=len(SEEDS))
            return TeamAnswer([], reason=reason, sims=ev.sims, seconds=round(time.time() - t0, 2))
        used = {u for t in plan.teams for u in t}
        reserve = []
        for _ in range(self.boss_teams - len(plan.teams)):
            other = max((t for t in available if not used.intersection(t) and book.damage(t) > 0),
                        key=lambda t: (book.damage(t), t), default=None)
            if other is None:
                break
            reserve.append(other)
            used.update(other)
        results = _wins(book, plan.teams[0]) if plan.one_kill else ()
        return self._confirmed_final(plan.teams, reserve, t0, ev.sims, results, "最终首领快速判断", plan.total_seconds)

    def _confirmed_final(self, teams, reserve, t0, sims, results, method, seconds=None) -> TeamAnswer:
        if results:
            seconds = max(result.seconds for result in results)
        return TeamAnswer([list(t) for t in teams], names=[[self.units.get(u, str(u)) for u in t] for t in teams],
                          predicted={"赢": True, "复核种子": len(SEEDS), "用时秒": round(seconds, 2) if seconds is not None else "？",
                                     "接力": len(teams) > 1},
                          reason=f"{len(SEEDS)}/{len(SEEDS)} 个种子支持 {'一队击杀' if results else f'{len(teams)} 队接力及伤害余量'}",
                          seconds=round(time.time() - t0, 2), sims=sims, method=method, reserve=[list(t) for t in reserve])

    def _boss_answer(self, ev: Evaluator, quest: int, plan: Any, lost: list[Team], t0: float, lead: str = "",
                     method: str = "快速判断", verify: bool = False) -> TeamAnswer:
        """首领战的回答：plan 是 boss.Plan（几队接力）。一队打得死时从打过的队里配保险队。"""
        if plan is None or not plan.teams:
            return TeamAnswer([], reason="名单里凑不出没输过的队" if lost else "名单里凑不出能上场的队", sims=ev.sims,
                              seconds=round(time.time() - t0, 2))
        book = B.BossBook(ev, quest)
        teams = [list(t) for t in plan.teams]
        hp = plan.hp
        spare = 0
        n = len(SEEDS)
        if plan.one_kill:
            used = set(plan.teams[0])
            for _i in range(self.boss_teams - 1):                 # 一队打得死：从打过的队里配保险队（不再多模拟）
                spare_t = max((t for t in book.teams() if not set(t) & used and t not in lost and book.damage(t) > 0),
                              key=lambda t: (book.damage(t), t), default=None)
                if spare_t is None:
                    break
                teams.append(list(spare_t))
                used |= set(spare_t)
                spare += 1
        else:
            cut = len(plan.teams)
            acc = 0.0
            for i, d in enumerate(plan.damages):
                acc += d
                if hp and acc >= B.need_hp(hp, i + 1):
                    cut = i + 1
                    break
            spare = len(plan.teams) - cut if plan.relay_kill else 0
            parts = "、".join(f"第 {i + 1} 队 {d / hp * 100:.0f}%" for i, d in enumerate(plan.damages)) if hp else ""
            pred = {"赢": plan.kill, "胜率": 0.0, "用时秒": plan.total_seconds if plan.kill else "？", "打掉比例": round(plan.share, 3),
                    "接力": len(plan.teams) > 1, "余量": round(plan.margin, 3)}
            if len(plan.teams) > 1:
                reason = ((f"按模拟几队接力能打死" if plan.kill else "按模拟几队接力也打不死")
                          + f"（近似：每队单独算打掉主敌人多少血再加起来，合计要多出 {B.RELAY_MARGIN:.0%} 才算打死）：{parts}"
                          + (f"；最后 {spare} 队是保险队" if spare else ""))
            else:
                reason = f"按模拟打不过：最接近的一队打掉 {plan.share * 100:.0f}%"
        if verify and self.experimental_speed and len(teams) == 3 and spare and hp:
            # 搜索跑满时间时可能跳过 _final 的复核。这里只补胜负所需的前一／两队。
            candidates = [plan.teams[0]] if plan.one_kill else [tuple(t) for t in teams[:2]]
            pending = ev.need(candidates, [quest], SEEDS)
            if pending:
                ev.run(pending, time.time() + BOSS_VERIFY_SECONDS)
        if plan.one_kill:
            sc = ev.score(plan.teams[0], [quest], SEEDS)
            wins = round(sc.win * sc.seeds)
            pred = {"赢": True, "胜率": round(sc.win, 2), "复核种子": sc.seeds,
                    "用时秒": plan.total_seconds, "打掉比例": 1.0}
            checked = f"{n} 个种子里赢 {wins} 次" if sc.seeds == n else f"已复核 {sc.seeds}/{n} 个种子，赢 {wins} 次"
            reason = f"按模拟第 1 队就能打死（{checked}）" + (f"；另配了 {spare} 队保险队" if spare else "")
        defer_third = bool(self.experimental_speed and len(teams) == 3 and spare and hp and all(
            book.seconds(tuple(teams[0]), seed) is not None
            or sum(book.damage(tuple(t), seed) for t in teams[:2]) >= B.need_hp(hp, 2)
            for seed in SEEDS))
        return TeamAnswer(teams, names=[[self.units.get(u, str(u)) for u in t] for t in teams], predicted=pred, sims=ev.sims,
                          reason=lead + reason, seconds=round(time.time() - t0, 2), spare=spare, method=method,
                          defer_third=defer_third)

    def prepare_retry(self, s: Any, single: bool = False) -> bool:
        """战斗开始时：趁打的这段时间，后台接着找「万一输了换哪一队」（把这一次上的队也当成输过的）。"""
        if self._lap_sealed.is_set() or not self.jobs["retry"] or not self.background_on or self.gd is None or not self.sim.ready or s.fight is None or not s.roster:
            return False
        if any(not isinstance(r, int) for r in s.relics):
            return False
        f = s.fight
        if single or int((self.cfg.get("maze") or {}).get("defeat_retries", 2)) <= f.attempt:
            return False
        final = f.kind == "boss" and s.area == 5
        if f.reserve and not final:                # 第三层旧流程的重打预案
            return False
        kind = f.kind or "normal"
        if kind == "boss" and not f.quest:
            return False
        quests, generic = self._fight_quests(s)
        lost = tuple(sorted({norm(t) for t in list(f.lost or []) + list(f.teams or []) if t}))
        boss = kind == "boss" and not generic and not single and self.boss_teams > 1
        spec = ("full_final" if final else "full_boss" if boss else "full_one", self.situation(s, fast_check=kind != "boss"), tuple(quests), generic, lost)
        if not spec[1].roster:
            return False
        with self._queue_lock:                   # 同一场又打了一次（输过的队多了一支）：上一次的那道作废，算过的都在记账里，接着用
            self._remove_locked([j for j in self._queue if j[0].startswith("full") and j[1:4] == spec[1:4] and j != spec],
                                "retry_refresh")
        if len(self._full) > 60:
            self._full = {k: v for k, v in self._full.items() if not v.cancel}
        self._full.setdefault(spec, _Full(spec, game_id=s.game_id if final else ""))
        self._submit([spec], front=True)
        if self.log is not None:
            self.log.event("full_start", what=spec[0], quests=list(quests), lost=len(lost), roster=len(spec[1].roster))
        return True

    def drop_retry(self) -> None:
        """这一场打赢了：战斗时在后台跑的正常判断不用再算了（提前算首领的那道不动：2026-12-04 真机，普通战一打赢它就被一起停掉、从头再算）。"""
        with self._queue_lock:
            self._remove_locked([j for j in set(self._queue) | set(self._full) if j[0].startswith("full")], "won")

    def _retry_answer(self, sit: Situation, quests: list[int], generic: bool, lost: list[Team], boss: bool, t0: float) -> TeamAnswer | None:
        """打输了重打：战斗时在后台跑的那道正常判断。算完了用它的结果；没算完先用它目前找到的最好的（重打时接着算）。
        后台没跑过这道题（接手的一局、模拟程序不在）：返回 None，照旧快速判断。"""
        spec = ("full_boss" if boss else "full_one", sit, tuple(quests), generic, tuple(sorted({norm(t) for t in lost})))
        st = self._full.get(spec)
        if st is None or st.cancel:
            return None
        if sit.fast_trusted and self._fast_allowed(quests) and st.ev is not None:
            if (getattr(st.ev,"fast_stamp",None) != self._final_stamp()
                    or getattr(st.ev,"fast_quests",None) != self._fast_signature(st.ev.quests)):
                return None
        took = f"比了 {st.sims} 场、算了 {st.seconds:.0f} 秒"
        if st.done and st.ev is not None and st.result:
            lead, method = f"正常判断算完了（战斗时在后台算的：{took}）：", "正常判断（算完了）"
            if boss and st.result.teams:
                return self._boss_answer(st.ev, quests[0], st.result, lost, t0, lead=lead, method=method)
            if not boss and st.result[0].seeds:
                return self._one_answer(sit, quests, list(st.ev.quests), generic, st.result[0], st.ev, 0, t0,
                                        lead=lead, method=method)
        budget = self._budget(BATTLE_CN.get("boss" if boss else self.gd.quests[quests[0]].kind, "普通战斗"), t0)
        with self._live(budget, "重编"):
            if boss:
                ev = self._ev(sit, [quests[0]])
                plan = st.result if st.done else None
                if plan is None:
                    book = B.BossBook(ev, quests[0])
                    bad = {norm(t) for t in lost}
                    plan = B._final(book, B._choose(book, [t for t in book.teams() if t not in bad], self.boss_teams), Budget(), self.boss_teams, bad)
                if plan is None or not plan.teams:
                    return None
                if st.done:
                    return self._boss_answer(ev, quests[0], plan, lost, t0, lead=f"正常判断算完了（战斗时在后台算的：{took}）：",
                                             method="正常判断（算完了）")
                return self._boss_answer(ev, quests[0], plan, lost, t0, lead=f"正常判断还没算完（{took}），先用它目前最好的方案打，打的时候接着算：",
                                         method="正常判断（还没算完，用目前最好的）")
            qs = self._hardest(quests, SCREEN_QUESTS) if generic and len(quests) > SCREEN_QUESTS else list(quests)
            ev = self._ev(sit, qs)
            size = min(5, len(sit.roster))
            fin = st.result if st.done else None
            if not fin:
                fin = _Shooter(ev, qs, Budget()).finals(3, budget_check=False, within=sit.roster, size=size, exclude=lost)
            if not fin:
                return None
            if st.done:
                return self._one_answer(sit, list(quests), qs, generic, fin[0], ev, time.time() + 2.0, t0,
                                        lead=f"正常判断算完了（战斗时在后台算的：{took}）：", method="正常判断（算完了）")
            return self._one_answer(sit, list(quests), qs, generic, fin[0], ev, time.time() + 2.0, t0,
                                    lead=f"正常判断还没算完（{took}），先用它目前最好的这队打，打的时候接着算：",
                                    method="正常判断（还没算完，用目前最好的）")

    # ---------------------------------------------------------------- 选遗物、招人、印记、事件
    def _ctx(self, s: Any, quick: bool = True) -> C.Ctx:
        """选择题的现场：要看的关 = 首领（区域 1～3 看三层首领，之后看最终首领；开局看过是谁就只看它，没看过快速判断只看前 2 只）
        + 这一层的极难随机 3 场。"""
        area = max(1, min(5, int(s.area or 1)))
        bq = self._boss_target(s)
        known = bq[0] if len(bq) == 1 else None
        rng = random.Random(_stable("targets", tuple(s.roster), area))
        targets = C.targets_for(self.gd, area, self.difficulty, known, rng, 3, None if known or not quick else 2)
        if not known:
            want = set(bq)
            targets = [t for t in targets if not self.gd.quests[t[0]].kind == "boss" or t[0] in want] or targets
        pri = (lambda q: self.priors.mix(q, CHOICE_BASE_W)) if self.priors is not None else (lambda q: {})
        order = (lambda q: self.priors.mix(q, UNIT_ORDER_W)) if self.priors is not None else None
        return C.Ctx(self.sim, self.account, self.situation(s, fast_check=False), targets, pri, seeds=SEEDS[:1] if quick else C.FULL_SEEDS, order_prior=order)

    def _decide(self, values: list[float], valid: list[int], labels: list[str], what: str, sims: int, t0: float,
                extra: dict[int, str] | None = None) -> Choice:
        issue = getattr(self.sim, "decision_issue", lambda: "")()
        if sims == 0 and issue:
            raise JudgeDown(issue)
        if not values:
            return Choice(valid[0] if valid else 0, by="默认", reason=f"{what}一个都没算出来，选第 1 个", sims=sims, seconds=round(time.time() - t0, 2))
        order = sorted(range(len(values)), key=lambda i: (-values[i], valid[i]))
        top = order[0]
        same = len(order) > 1 and abs(values[order[1]] - values[top]) < C.TIE
        best_v = values[top]
        how = f"带上它以后（首领 + 0.5 × 极难）平均多 {best_v:+.3f} 分" if abs(best_v) >= 1e-4 else "几个选项量出来都差不多"
        reason = f"选了以后打接下来的首领和这一层的极难：{how}" + ("（前两项相差不到 0.01，取先验更好的）" if same else "")
        if sims == 0:                            # 一场都没模拟（接手的一局还没进编队、名单不知道）：别说成「量出来差不多」
            reason = "名单还不知道（接手的一局，进编队以前），一场都没模拟，按先验选"
        ranking = [{"第几项": valid[i] + 1, "是什么": labels[valid[i]], "价值": round(values[i], 4),
                    **({"选谁": extra[valid[i]]} if extra and valid[i] in extra else {})} for i in order]
        return Choice(valid[top], sims=sims, reason=reason, seconds=round(time.time() - t0, 2), ranking=ranking)

    def pick_relic(self, s: Any, candidates: list[Any], stars: list[int] | None = None, high_star: bool = False) -> Choice:
        """遗物三选一。high_star（「更多选项」里的「选遗物奖励只选高星」，用户 2026-12-03 06:19 要的）：
        只在星数最高的那几件里挑，挑哪件照常模拟着量；stars = 画面上每张卡数出来几颗星（0 = 没数出来），没认出编号的那几件靠它知道几星。"""
        self._ready()
        t0 = time.time()
        keep, note = self._high_star(candidates, stars) if high_star else (None, "")
        lead = note + "；" if note else ""
        valid = [(i, r) for i, r in enumerate(candidates) if isinstance(r, int) and r in self.gd.relics and (keep is None or i in keep)]
        labels = [self.relics[r]["名字"] if isinstance(r, int) and r in self.relics else "没读出名字的那件" for r in candidates]
        if keep is not None and len(keep) == 1:
            return Choice(keep[0], reason=note, seconds=round(time.time() - t0, 2))
        if keep is not None and not valid:
            return Choice(keep[0], by="默认", reason=lead + "这几件都没读出名字，没法模拟，选其中第 1 件（之后会到遗物页核对）",
                          seconds=round(time.time() - t0, 2))
        if not valid:
            return Choice(0, by="默认", reason=lead + "几件遗物都没读出名字，没法模拟，选第 1 件（之后会到遗物页核对）", seconds=0.0)
        if len(valid) == 1:
            return Choice(valid[0][0], reason=lead + "只有这一件读出了名字（读不出名字的遗物没法模拟）", seconds=0.0)
        if any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason=lead + "手里的遗物有没读出编号的，没法模拟，选第一件读出名字的", seconds=0.0)
        budget = self._budget("选遗物", t0)
        table = self.priors.extra.get("relic_table") if self.priors is not None else None
        prior = {int(k): v for k, v in (table or {}).items()}
        fallback = ""
        try:
            with self._live(budget, "选遗物"):
                ctx = self._ctx(s)
                C.find_bases(ctx, budget.part(BASE_SHARE["选遗物"]), _stable("base", tuple(s.roster)))
                prepared = ctx.sims
                vals = C.relic_values(ctx, [r for _i, r in valid], budget, prior)
                evaluated = ctx.sims - prepared
                fallback = self._choice_miss(evaluated)
        except _JudgeQueueTimeout as exc:
            fallback = str(exc)
        if fallback:
            pick, _ = max(valid, key=lambda item: (prior.get(item[1], 0.0), -item[0]))
            basis = "按遗物先验排序" if any(r in prior for _i, r in valid) else "选第一件已识别的候选"
            if self.log is not None:
                self.log.event("choice_no_result", choice="遗物", index=pick, why=fallback)
            return Choice(pick, by="默认", sims=0, reason=f"{lead}超时备用：{fallback}；没有完成遗物比较，{basis}，继续本局",
                          seconds=round(time.time() - t0, 2))
        ch = self._decide(vals, [i for i, _r in valid], labels, "遗物", ctx.sims, t0)
        return dataclasses.replace(ch, reason=lead + ch.reason) if lead else ch

    def _high_star(self, candidates: list[Any], stars: list[int] | None) -> tuple[list[int] | None, str]:
        """「选遗物奖励只选高星」：每件几星——认出编号的按游戏资料（relic_star），没认出编号的按画面上数出来的星。
        返回（星数最高的那几项, 说明）；有一件看不出几星就不用这条规则，返回（None, 说明），照平常选。"""
        got: list[int | None] = []
        for i, r in enumerate(candidates):
            seen = int(stars[i]) if stars is not None and i < len(stars) and stars[i] else 0
            if isinstance(r, int) and r in self.relics:
                got.append(int(self.relics[r]["星"]))
            elif seen > 0:
                got.append(seen)
            elif stars is None and isinstance(r, dict) and r.get("标记"):
                got.append(int(r["标记"]))                 # 没给画面上的星数：名字没读出来时记的「标记」就是数出来的星数
            else:
                got.append(None)
        miss = [str(i + 1) for i, g in enumerate(got) if g is None]
        if not got or miss:
            return None, f"勾了「选遗物奖励只选高星」，但第 {'、'.join(miss) or '1'} 件看不出几星，这次照平常选"
        top = max(g for g in got if g is not None)
        keep = [i for i, g in enumerate(got) if g == top]
        stars_txt = "、".join(f"★{g}" for g in got)
        if len(keep) == 1:
            return keep, f"只选高星（三件是 {stars_txt}），★{top} 的只有第 {keep[0] + 1} 件，选它"
        return keep, f"只选高星（三件是 {stars_txt}），只在 ★{top} 的第 {'、'.join(str(i + 1) for i in keep)} 件里挑"

    def pick_unit(self, s: Any, candidates: list[Any]) -> Choice:
        self._ready()
        t0 = time.time()
        valid = [(i, u) for i, u in enumerate(candidates) if isinstance(u, int) and self.can_simulate(u) and u not in s.roster]
        labels = [self.units.get(u, "没认出来的那个") if isinstance(u, int) else "没认出来的那个" for u in candidates]
        if not valid:
            return Choice(0, by="默认", reason="几个人都没认出来、缺少可用模拟练度或已在队里，选第 1 个", seconds=0.0)
        if len(valid) == 1:
            return Choice(valid[0][0], reason="只有这一人可供模拟选择", seconds=0.0)
        if any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason="手里的遗物有没读出编号的，没法模拟，选第一个认出来的", seconds=0.0)
        budget = self._budget("选人", t0)
        try:
            with self._live(budget, "选人"):
                ctx = self._ctx(s)
                C.find_bases(ctx, budget.part(BASE_SHARE["选人"]), _stable("base", tuple(s.roster)))
                prepared = ctx.sims
                vals = C.unit_values(ctx, [u for _i, u in valid], budget)
                fallback = self._choice_miss(ctx.sims - prepared)
        except _JudgeQueueTimeout as exc:
            fallback = str(exc)
        if fallback:
            return self._first_choice_fallback(valid[0][0], "选人", fallback, t0)
        return self._decide(vals, [i for i, _u in valid], labels, "招人", ctx.sims, t0)

    def _mark_like(self, s: Any, opts: list[P.MarkOption | None], labels: list[str], what: str, limit: str) -> Choice:
        t0 = time.time()
        valid = [(i, o) for i, o in enumerate(opts) if o is not None]
        if not valid:
            return Choice(0, by="默认", reason=f"{what}的选项一个都没认出来，选第 1 个", seconds=0.0)
        if len(valid) == 1 or any(not isinstance(r, int) for r in s.relics):
            return Choice(valid[0][0], by="默认", reason=f"只认出一个{what}选项，或者手里的遗物有没读出编号的，没法模拟", seconds=0.0)
        owned = list(getattr(self.account, "units", {}) or {})
        specs = [C.MarkSpec(o.pick, o.count, tuple(u for u in P.pool(self.gd, owned, o, s.roster) if self.can_simulate(u)), o.describe()) for _i, o in valid]
        budget = self._budget(limit, t0)
        try:
            with self._live(budget, limit):
                ctx = self._ctx(s)
                C.find_bases(ctx, budget.part(BASE_SHARE.get(limit, 0.6)), _stable("base", tuple(s.roster)))
                prepared = ctx.sims
                vals = C.mark_values(ctx, specs, budget)
                fallback = self._choice_miss(ctx.sims - prepared)
        except _JudgeQueueTimeout as exc:
            fallback = str(exc)
        if fallback:
            return self._first_choice_fallback(valid[0][0], what, fallback, t0)
        ch = self._decide(vals, [i for i, _o in valid], labels, what, ctx.sims, t0)
        approx = sorted({o.approx for _i, o in valid if o.approx})
        if approx:
            ch.reason += "（" + "；".join(approx) + "）"
        return ch

    def pick_mark(self, s: Any, marks: list[Any]) -> Choice:
        self._ready()
        opts = [P.parse_mark(m) for m in marks]
        labels = [str(m or "没认出来") for m in marks]
        pre = self._pre_mark_answer(s, opts, labels)
        if pre is not None:
            return pre
        return self._mark_like(s, opts, labels, "印记", "印记")

    # ---------------------------------------------------------------- 道中提前算连结印记
    def _mark_spec(self, s: Any) -> tuple:
        """提前算印记的那道题是哪道：此刻的局面（名单、遗物、金币）+ 所在区域 + 要看的首领（和当场答题用的现场一样）。"""
        area = max(1, min(5, int(s.area or 1)))
        return ("pre_mark", self.situation(s, fast_check=False), (area,) + tuple(self._boss_target(s)), False, ())

    def pre_marks(self, s: Any, urgent: bool = True) -> str:
        """下一格是连结印记格子（2026-12-05 你要的）：趁道中，后台按现在的名单、遗物、金币、所在区域，
        把五个属性的随机印记 ×3 一起量一遍（量法和当场答题一样，时间给到 PRE_MARK_SECONDS），排在后台第一位
        （正在算的首领那一段先停下让它）。到了印记页面直接从给的三个里挑量出来最好的（见 _pre_mark_answer）。
        同一个局面只算一次；局面变了就换成新的（只留最新的一个）。返回要说给你听的一句（开始算的时候），别的时候返回空串。"""
        if self._lap_sealed.is_set() or not self.jobs["marks"] or not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return ""
        if any(not isinstance(r, int) for r in s.relics):
            return ""
        spec = self._mark_spec(s)
        if not spec[1].roster:
            return ""
        with self._queue_lock:
            st = self._marks.get(spec)
            if st is not None and not st.cancel:
                if self.experimental_speed and urgent and not st.urgent and spec in self._queue:
                    st.urgent = True
                    self._queue.remove(spec)
                    self._queue.insert(0, spec)
                    self._nudge.set()
                return ""                                     # 这个局面已经在算 / 算完了
            starts = {}
            for k, v in self._marks.items():
                if self.experimental_speed:
                    starts.update({t.quest: (t.team, *t.others) for t in v.run.ctx.targets if t.team})
                v.cancel = True
                if k == self._active_spec:
                    self._active_cancelled.set()
                if k in self._queue:
                    self._queue.remove(k)
            self._marks.clear()
        owned = list(getattr(self.account, "units", {}) or {})
        specs = [C.MarkSpec(o.pick, o.count, tuple(u for u in P.pool(self.gd, owned, o, s.roster) if self.can_simulate(u)), o.describe()) for o in MARK_TILE]
        run = C.MarkRun(self._ctx(s), specs, rng_seed=_stable("base", tuple(s.roster)), starts=starts)
        st = _MarkPre(spec, run, tuple(f"{P.ELEMENTS[o.value - 1]}属性的随机印记×3" for o in MARK_TILE), urgent=urgent)
        with self._queue_lock:
            self._remove_locked([j for j in self._queue if j[0]=="ext_opt"],"coverage_preempt")
            self._marks[spec] = st
            if urgent:
                self._queue.insert(0, spec)
                self._nudge.set()
            else:
                self._queue.append(spec)
        sit = spec[1]
        if self.log is not None:
            self.log.event("pre_mark", area=spec[2][0], roster=len(sit.roster), relics=len(sit.relics), coins=sit.coins,
                           pools=[len(x.pool) for x in specs])
        when = "下一格是连结印记格子" if urgent else "路线前方有连结印记格"
        return f"{when}，后台提前评估五个属性的随机印记×3（现在 {len(sit.roster)} 个角色）。"

    def drop_pre_marks(self) -> None:
        """路线改走别处时收回已经排队的印记判断。"""
        with self._queue_lock:
            for spec, job in self._marks.items():
                job.cancel = True
                if spec == self._active_spec:
                    self._active_cancelled.set()
                if spec in self._queue:
                    self._queue.remove(spec)
            self._marks.clear()

    def _mark_step(self, spec: tuple) -> bool:
        """后台算提前算印记那道题。返回 True = 算完了 / 作废了；False = 被当场要答的题打断，下一轮接着算。"""
        st = self._marks.get(spec)
        if st is None or st.cancel or st.done:
            return True
        st.rounds += 1
        deadline = time.time() + WAIT_SLICE if self.experimental_speed else None
        st.run.step(lambda: self._urgent.is_set() or self._closed.is_set() or self._lap_sealed.is_set() or self._active_cancelled.is_set() or st.cancel,
                    PRE_MARK_BASE, PRE_MARK_SECONDS, deadline=deadline)
        if st.cancel:
            return True
        if st.run.done or st.run.seconds >= PRE_MARK_SECONDS:
            st.done = True
            self._mark_event(st, "pre_mark_done", st.run.values())
            return True
        return False

    def _mark_event(self, st: "_MarkPre", kind: str, values: list[float]) -> None:
        if self.log is None:
            return
        run = st.run
        self.log.event(kind, seconds=round(run.seconds, 2), base_seconds=round(run.base_seconds, 2), sims=run.ctx.sims,
                       measured=len(run.gains), people=len(run.people), rounds=st.rounds,
                       values={lab: round(v, 4) for lab, v in zip(st.labels, values)})

    def _pre_mark_answer(self, s: Any, opts: list[Any], labels: list[str]) -> Choice | None:
        """道中提前算好的连结印记（见 pre_marks）：局面对得上、给的选项都是五个属性的随机印记 ×3，就直接拿它挑。
        后台还没算完：基准队找好了的，只接着量给的这几个池（不从头算），最多再算「印记」的判断时间；基准队还没找好的照常当场算
        （当场算时已经模拟过的战斗有缓存，不重算）。对不上（局面变了、给的不是这几种）返回 None，照常当场算。"""
        if not self._marks:
            return None
        valid = [(i, o) for i, o in enumerate(opts) if o is not None]
        if len(valid) < 2 or any(not isinstance(r, int) for r in s.relics) or any(o not in MARK_TILE for _i, o in valid):
            return None
        spec = self._mark_spec(s)
        st = self._marks.get(spec)
        if st is None or st.cancel:
            return None
        t0 = time.time()
        offered = [st.run.specs[MARK_TILE.index(o)] for _i, o in valid]
        how = "后台已经算完了"
        people = {u for item in offered for u in item.pool}
        def measured() -> bool:
            return any(st.run.gains.get(u) for u in people)
        fallback = ""
        if not st.done:
            if not st.run.bases_done:
                return None
            budget = self._budget("印记", t0)
            try:
                with self._live(budget, "印记"):
                    before = st.run.seconds
                    st.run.focus(offered)
                    st.run.step(lambda: False, PRE_MARK_BASE, PRE_MARK_SECONDS + self._limit("印记"),
                                deadline=budget.deadline)
                    fallback = self._choice_miss(int(measured()))
                st.done = True
                how = f"后台算了 {before:.1f} 秒，到了这里又只量给的这几个、接着算了 {st.run.seconds - before:.1f} 秒"
            except _JudgeQueueTimeout as exc:
                if not measured():
                    fallback = str(exc)
                else:
                    how = "等锁超时，沿用已经量到的候选"
        elif not measured():
            return None  # 后台只有基准或先验，没有实际量过当前给出的池：交给现场判断
        if fallback:
            with self._queue_lock:
                st.cancel = True
                if spec in self._queue:
                    self._queue.remove(spec)
                self._marks.pop(spec, None)
            return self._first_choice_fallback(valid[0][0], "印记", fallback, t0)
        vals = st.run.values(offered)
        ch = self._decide(vals, [i for i, _o in valid], labels, "印记", st.run.ctx.sims, t0)
        ch.reason = (f"道中提前算好的（五个属性的随机印记×3 一起量，{how}，一共量了 {len(st.run.gains)} 个人、"
                     f"模拟 {st.run.ctx.sims} 场）：" + ch.reason)
        self._use("pre_mark")
        self._mark_event(st, "pre_mark_used", st.run.values())
        with self._queue_lock:
            if spec in self._queue:
                self._queue.remove(spec)
            self._marks.pop(spec, None)
        return ch

    def pick_event(self, s: Any, roles: list[Any]) -> Choice:
        """公会管理协会：两种职能选一种，来 2 个这一职能的随机角色（= 两个「职能随机 ×2」印记二选一）。"""
        self._ready()
        opts = [P.MarkOption("random", 2, "role", r) if r in P.ROLES else None for r in roles]
        return self._mark_like(s, opts, [str(r or "没认出来") for r in roles], "公会管理协会", "事件")

    # ---------------------------------------------------------------- 空闲时提前算
    def begin_lap(self) -> None:
        """上一局已停止；在新一局开始时才重新开放计算入口。"""
        if not self._work.acquire(timeout=5.0):
            raise JudgeDown("上一局的判断尚未退出，请稍后重试")
        try:
            with self._queue_lock:
                self._queue.clear()
                self._full.clear()
                self._marks.clear()
                self._final_lock = None
                self.evs.clear()
                if self.fast_book is not None:
                    self.fast_book.clear()
                    self.cover_book.clear()
                    self._cover_plan = None
                    self._cover_priority = None
                    self._cover_opt_used = {}
                    self._cover_opt_next = 0.0
                    self._cover_opt_quiet = None
                    self._fast_account_stamp = None
                    self._fast_account_snapshot = None
                self._pre_said.clear()
                self._route_scope = None
                self._location = (1, 0)
                self._active_spec = None
                self._active_cancelled = WorkCancellation()
                self._nudge.clear()
                self.resource_cancels = {}
                self.resource_uses = {}
                start = getattr(self.sim, "begin_lap_resources", None)
                if callable(start):
                    start()
                self._lap_sealed.clear()
        finally:
            self._work.release()

    def _remove_locked(self, jobs, reason: str, *, discard: bool = True) -> None:
        """调用方持队列锁。正在执行的一小步也须停止，不能只删队列入口。"""
        gone = set(jobs)
        for spec in gone:
            if spec == self._active_spec:
                self._active_cancelled.set()
            if spec in self._queue:
                self._queue.remove(spec)
                key = f"{reason}/{spec[0]}/{self._location[0]}:{self._location[1]}"
                self.resource_cancels[key] = self.resource_cancels.get(key, 0) + 1
            if discard:
                if spec in self._full:
                    self._full.pop(spec).cancel = True
                if spec in self._marks:
                    self._marks.pop(spec).cancel = True

    def seal_lap(self, reason="finished") -> None:
        """一旦确定本局不再战斗，立即停止派题；不等在途 HTTP，不关闭外部 PCR。"""
        with self._queue_lock:
            if self._lap_sealed.is_set():
                return
            seal = getattr(self.sim, "seal_lap_resources", None)
            if callable(seal):
                seal()
            self._lap_sealed.set()
            self._remove_locked(set(self._queue) | set(self._full) | set(self._marks), reason)
            self._active_cancelled.set()
            self._route_scope = None
            self._cover_plan = None
        if self.log is not None:
            self.log.event("judge_lap_sealed", reason=reason, area=self._location[0], col=self._location[1])

    def resource_summary(self):
        summary = getattr(self.sim, "lap_resource_summary", None)
        return {"tasks_cancelled": dict(self.resource_cancels), "precomputed_used": dict(self.resource_uses),
                "sim": summary() if callable(summary) else {}}

    def _use(self, name):
        self.resource_uses[name] = self.resource_uses.get(name, 0) + 1

    def _target_kind(self, spec):
        return self.gd.quests[spec[2][0]].kind if spec[0] != "pre_mark" and spec[2] and spec[2][0] in self.gd.quests else None

    def sync_route(self, s, next_kind=None, *, single=False):
        """只剪本层失效的选队任务。实际遇到事件战或地图恢复会重新开放。"""
        if self._lap_sealed.is_set() or self.gd is None or not self.background_on:
            return
        area = max(1, min(5, int(s.area or 1)))
        known, needs = route_kinds(s, next_kind)
        old = self._route_scope
        self._location = (area, int(getattr(s, "col", 0)))
        self._route_scope = (area, known, needs)
        # 包括已算完的旧层逐敌任务；已验证结果仍在 evaluator / SQLite，允许复用。
        allowed = {q.id for kind in needs for q in self.gd.quests_for(kind, area, self.difficulty)}
        f = getattr(s, "fight", None)
        boss_now = (getattr(f, "kind", None) == "boss" and f.result is not True)
        boss_plan = boss_now and bool(f.teams)
        boss_done = area == 3 and (3 in getattr(s, "defeated_bosses", {}) or getattr(s, "wins", {}).get("boss", 0) >= 1)
        obsolete_boss = set(q.id for q in self.gd.quests_for("boss", 3, self.difficulty)) if area >= 4 or boss_done else set()
        if boss_plan:
            obsolete_boss.update(q.id for q in self.gd.quests_for("boss", area, self.difficulty))
        if self._lap_sealed.is_set():
            return
        with self._queue_lock:
            gone = []
            for spec in set(self._queue) | set(self._full):
                kind = self._target_kind(spec)
                if ((spec[0] in ("one", "pre_extreme", "ext_cover", "ext_opt") and kind in KINDS and not set(spec[2]) <= allowed)
                        or (spec[0] in ("ext_cover","ext_opt") and (boss_now or next_kind=="boss"))
                        or (spec[0] in ("one", "boss", "pre_one", "pre_boss", "pre_final")
                            and kind == "boss" and set(spec[2]) & obsolete_boss)):
                    gone.append(spec)
            if boss_now or boss_done or next_kind == "boss":
                gone.extend(self._marks)
            self._remove_locked(gone, "route")
        if old != self._route_scope and self.log is not None:
            self.log.event("judge_route_scope", area=area, col=self._location[1], known=known, kinds=sorted(needs))
        # 只有重新开放已剪掉的种类或进入新层才补排，不反复提交已经完成的通用题。
        if old is not None and (old[0] != area or needs - old[2]):
            self.precompute(s, single=single, route_scope=needs)
        if self.fast_mode and self.jobs["quests"]:
            qs,opt,priority=self._cover_route(s,needs,known)
            if boss_now or next_kind=="boss":
                qs,opt,priority=[],False,None
            if qs and getattr(s,"roster",None) and callable(getattr(s,"fast_inputs_trusted",None)):
                sit=self.situation(s)
                if sit.fast_trusted and not any(not isinstance(r,int) for r in s.relics):
                    self._cover_jobs(s,sit,qs,opt,priority,sync=True)
                else:
                    with self._queue_lock:
                        previous=self._cover_plan is not None
                        self._cover_plan=None
                        self._remove_locked([j for j in self._queue if j[0] in ("ext_cover","ext_opt")],"untrusted")
                    # 从可信切为不可信时一次性恢复原通用安全题，不因每次读图无效而重复排。
                    if previous and not any(not isinstance(r,int) for r in s.relics):
                        self._submit([("one",sit,tuple(qs),len(qs)>1,())],front=False)
            else:
                with self._queue_lock:
                    self._cover_plan=None
                    self._remove_locked([j for j in self._queue if j[0] in ("ext_cover","ext_opt")],"route")

    def _cover_route(self,s,needs=None,known=None,priority=None,upcoming=None):
        """只在可用路线内安排精确极难；未知路线仍保留正常安全预计算，禁止额外空闲优化。"""
        if needs is None or known is None:
            known,needs=route_kinds(s)
        f=getattr(s,"fight",None)
        boss=getattr(f,"kind",None)=="boss" and getattr(f,"result",None) is not True
        if boss or getattr(s,"retreat",False) or getattr(s,"ended",False) or getattr(s,"cleared",False):
            return [],False,None
        route=getattr(s,"route",None)
        ahead=bool(route and any(col>s.col and k=="extreme" for (col,_),k in zip(route.path,route.kinds)))
        active=getattr(f,"kind",None)=="extreme" and getattr(f,"result",None) is not True and (
            not getattr(f,"teams",()) or getattr(f,"result",None) is False)
        if priority is None and active and "extreme" in needs:
            priority=getattr(f,"quest",None)
        # 实验提速的 upcoming=False 仅表示它从眼前/route.path 没看到后续极难，
        # 不能替代 route_kinds 的可信路线证据。未知未来保留全层；只有确认没有
        # 后续且实际敌人已认出，才可缩成当前一关。
        upcoming="extreme" in needs and (not known or ahead or not priority)
        qs=[q.id for q in self.gd.quests_for("extreme",s.area,self.difficulty)] if upcoming else []
        if priority and priority in self.gd.quests and self.gd.quests[priority].kind=="extreme" and priority not in qs:
            qs.insert(0,priority)
        return qs,bool(known and ahead and upcoming),priority

    def _cover_jobs(self,s,sit,qs,opt,priority=None,*,sync=False):
        """重建当前局面的一组精确题；已达两解、已用完同输入预算不重新排。"""
        if not self.fast_mode:
            return []
        trusted=bool(sit.fast_trusted and sit.roster and not getattr(s,"unknown_joins",0)
                     and not any(not isinstance(r,int) for r in s.relics))
        stamp=self._final_stamp() if trusted and qs else ()
        good=[q for q in qs if q in self.gd.quests and extreme_family(self.gd.quests[q]) is not None] if trusted else []
        unknown=[q for q in qs if q not in good]
        plan=(s.area,sit,stamp,tuple(good),opt) if good else None
        jobs=[]
        for q in good:
            m=self._cover_matrix(sit,q,stamp)
            if not self._fast_cached_pair(sit,(q,),stamp) and (m.can_search(q) or m.can_recheck(q)):
                # 实际已辨识敌人允许原前台全部搜索；背景特殊预算不因重复显示同一页而复活。
                jobs.append(("ext_cover",sit,(q,),False,()))
        jobs.sort(key=lambda j:(j[2][0]!=priority,special_family(extreme_family(self.gd.quests[j[2][0]])),j[2][0]))
        # 没有可靠敌方单位资料（或己方状态未核实）保留原通用安全回退。
        if unknown:
            jobs.append(("one",sit,tuple(unknown),len(unknown)>1,()))
        with self._queue_lock:
            if self._lap_sealed.is_set():
                return []
            changed=plan!=self._cover_plan
            if changed:
                self._cover_opt_quiet=None
            self._cover_plan=plan
            self._cover_priority=priority
            if changed or jobs:
                self._remove_locked([j for j in self._queue if j[0]=="ext_opt"],"coverage_refresh")
            # 曾有旧策略精确题/通用题时取消，避免同时后台跑两套。
            gone=[j for j in set(self._queue)|set(self._full)
                  if (j[0] in ("ext_cover","pre_extreme") or (j[0]=="one" and self._target_kind(j)=="extreme"))
                  and j not in jobs]
            self._remove_locked(gone,"coverage_refresh")
            if sync:
                for j in jobs:
                    if j not in self._queue:
                        self._queue.append(j)
                urgent=next((j for j in jobs if j[2]==(priority,)),None)
                if urgent is not None and self._queue and self._queue[0]!=urgent:
                    self._queue.remove(urgent)
                    self._queue.insert(0,urgent)
                    self._nudge.set()
        return jobs

    def _cover_idle_candidate_locked(self):
        """仅当原工作队列彻底空、路线确认后还有极难时，按层限额补一次跨组证明。"""
        if (not self.fast_mode or self._cover_plan is None or not self.jobs["quests"]
                or self._queue or self._lap_sealed.is_set() or self._urgent.is_set() or self._closed.is_set()):
            return None
        area,sit,stamp,qids,opt=self._cover_plan
        now=time.monotonic()
        used,seconds=self._cover_opt_used.get(area,(0,0.0))
        if not opt or area!=self._location[0] or used>=OPT_PROBES or seconds>=OPT_SECONDS or now<self._cover_opt_next:
            return None
        if self._cover_opt_quiet==self._cover_plan:
            return None
        self._cover_opt_next=now+1.0
        seen=set()
        for q in qids:
            matrix=self._cover_matrix(sit,q,stamp)
            if matrix is None or id(matrix) in seen or not general_family(matrix.kind):
                continue
            seen.add(id(matrix))
            for target,team in matrix.optional_pairs():
                if target in qids:
                    return ("ext_opt",sit,(target,),False,(team,)) if self._cover_headroom.available(self.sim) else None
        # 没有潜在跨组收益时停止轮询；等输入、路线或真实新证明变化才再考虑。
        self._cover_opt_quiet=self._cover_plan
        return None

    def _cover_step(self,spec):
        what,sit,quests,generic,lost=spec
        qid=quests[0]
        ev=self._ev(sit,[qid])
        if not sit.fast_trusted or not getattr(ev,"fast_stamp",None):
            return True
        matrix=self._cover_matrix(sit,qid,ev.fast_stamp)
        if matrix is None:
            return True
        plan=self._cover_plan
        if what=="ext_opt":
            area=self._location[0]
            used,seconds=self._cover_opt_used.get(area,(0,0.0))
            if (plan is None or plan[0]!=area or plan[1]!=sit or plan[2]!=ev.fast_stamp or qid not in plan[3]
                    or not plan[4] or used>=OPT_PROBES or seconds>=OPT_SECONDS):
                return True
            def halted():
                return (self._urgent.is_set() or self._closed.is_set() or self._lap_sealed.is_set()
                        or self._active_cancelled.is_set() or self._nudge.is_set() or self._cover_plan!=plan
                        or any(j[0]!="ext_opt" for j in tuple(self._queue))
                        or not self._cover_headroom.available(self.sim,check_inflight=False))
            ev.halt=halted
            before=ev.sims;t0=time.monotonic();team=lost[0]
            try:
                budget=Budget(deadline=time.time()+min(OPT_SLICE,max(0,OPT_SECONDS-seconds)),max_teams=2,stop=halted)
                if halted():
                    return True
                fast=CoverGate(self.cover_book,matrix,ev,self.gd.quests[qid],budget,note=self._cover_note)
                if not matrix.known(qid,team):
                    # 即使请求失败、被抢占或未收到回包，也消耗这次空闲额度，避免无限重试。
                    self._cover_opt_used[area]=(used+1,seconds)
                    try:
                        fast.verify(team)
                    finally:
                        self._cover_opt_used[area]=(used+1,seconds+time.monotonic()-t0)
                        self._cover_note("idle",quest=qid,team=list(team),sims=ev.sims-before,
                                         reason="preempted_or_pressure" if halted() else "one_probe",
                                         **matrix.snapshot())
                return True
            finally:
                ev.halt=None
        # 普通后台分组短片；特殊组只试一短片，留时间给一般组和现场题。
        search=matrix.can_search(qid)
        if self._fast_cached_pair(sit,quests,ev.fast_stamp) or not (search or matrix.can_recheck(qid)):
            return True
        end=time.time()+BACKGROUND_STEP
        def halted():
            return (self._urgent.is_set() or self._closed.is_set() or self._lap_sealed.is_set()
                    or self._active_cancelled.is_set() or self._nudge.is_set())
        # 到片时限不再新发；已承诺的一批自然返回，不因短片超时反复发同一批。
        ev.halt=halted
        before=ev.sims
        version=matrix.version
        try:
            budget=Budget(deadline=end,stop=halted,max_teams=SPECIAL_TEAMS if special_family(matrix.kind) else COVER_TEAMS)
            fast=CoverGate(self.cover_book,matrix,ev,self.gd.quests[qid],budget,note=self._cover_note)
            if search:
                matrix.step_used(qid)
                quick_one(ev,[qid],sit.roster,min(5,len(sit.roster)),budget,self._prior([qid]),
                          openings=self._openings(sit,[qid],min(5,len(sit.roster))),
                          rng_seed=_stable(qid,sit.roster,sit.relics),
                          batch=SPECIAL_BATCH if special_family(matrix.kind) else COVER_BATCH,finals=0,finish_if=fast.check)
            else:
                matrix.hint_used(qid)
                # 之前搜索预算用完，仅验证后来在同类其它关已证实的候选，不开新组合。
                for t in fast.hints:
                    if budget.done() or len(fast.attempted)>=2 or len(fast.scores())>=FAST_REQUIRED:
                        break
                    if matrix.coverage(t):
                        fast.verify(t)
            fast.harvest()
            done=len(fast.scores())>=FAST_REQUIRED
            if search and (done or (not halted() and time.time()<end and ev.sims==before)):
                matrix.finish_search(qid)
            # 一组找到新证据后，已停止的同类不足两解组允许限额补验新队。
            if matrix.version!=version and not halted() and plan is not None:
                with self._queue_lock:
                    if self._cover_plan==plan and not self._lap_sealed.is_set():
                        for other in matrix.quests:
                            if other==qid or other not in plan[3] or not matrix.can_recheck(other):
                                continue
                            job=("ext_cover",sit,(other,),False,())
                            if job not in self._queue:
                                self._queue.append(job)
            if done or not (matrix.can_search(qid) or matrix.can_recheck(qid)):
                self._cover_note("stop",quest=qid,reason="two_ready" if done else "bounded",
                                 **matrix.snapshot())
                return True
            return False
        finally:
            ev.halt=None

    def pre_extremes(self, s: Any, upcoming: bool, priority: int | None = None) -> None:
        """为路线上的极难按关卡分别准备阵容，战斗准备页确认敌人后优先补它。"""
        if self._lap_sealed.is_set() or not self.jobs["quests"] or not self.background_on or self.gd is None or not self.sim.ready:
            return
        if self.fast_mode and self.situation(s).fast_trusted:
            known,needs=route_kinds(s)
            # team.pre_route 先调用 sync_route(next_kind)，它能发现眼前格与旧路径的矛盾。
            # 随后的精确题入口没有 next_kind，不能把这次已撤销的路线确定性恢复。
            scope=self._route_scope
            if scope is not None and self._location==(s.area,int(getattr(s,"col",0))) and scope[0]==s.area:
                known=known and scope[1]
                needs=needs | scope[2]
            qs,opt,priority=self._cover_route(s,needs,known,priority,upcoming)
            self._cover_jobs(s,self.situation(s),qs,opt,priority,sync=True)
            return
        if not self.experimental_speed:
            return
        quests = [q.id for q in self.gd.quests_for("extreme", s.area, self.difficulty)] if upcoming else []
        if priority is not None and priority not in quests:
            quests.insert(0, priority)
        if not s.roster or s.unknown_joins or any(not isinstance(r, int) for r in s.relics):
            quests = []
        sit = self.situation(s)
        if not sit.roster:
            quests = []
        build = self._final_stamp() if self.fast_mode and quests else ()
        if self.fast_mode:
            quests=[q for q in quests if not self._fast_cached_pair(sit,(q,),build)]
        jobs = {q: ("pre_extreme", sit, (q,), False, ()) for q in quests}
        stamps = {q:(build,self._fast_signature((q,))) if self.fast_mode else () for q in quests}
        with self._queue_lock:
            if jobs:
                self._remove_locked([j for j in self._queue if j[0]=="ext_opt"],"coverage_preempt")
            previous = {}
            for key in [k for k,v in self._full.items() if k[0] == "pre_extreme" and
                        (k != jobs.get(k[2][0]) or self.fast_mode and v.stamp != stamps.get(k[2][0]))]:
                old = self._full.pop(key)
                old.cancel = True
                self._remove_locked([key], "extreme_refresh", discard=False)
                previous[key[2][0]] = old if old.ev is not None else old.prev
            for q, spec in jobs.items():
                if spec not in self._full:
                    self._full[spec] = _Full(spec, prev=previous.get(q), stamp=stamps[q])
                    self._queue.append(spec)
            urgent = jobs.get(priority)
            if urgent is not None and urgent in self._queue and self._queue[0] != urgent:
                self._queue.remove(urgent)
                self._queue.insert(0, urgent)
                self._nudge.set()

    def precompute(self, s: Any, single: bool = False, route_scope=None) -> None:
        """名单、遗物、所在的层变了：后台按「接下来最可能问的」先后提前算（普通战斗的通用队、接下来的首领、这一层的极难）。"""
        if self._lap_sealed.is_set() or not self.jobs["quests"] or not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return
        if any(not isinstance(r, int) for r in s.relics):
            return
        sit = self.situation(s)
        if not sit.roster:
            self._submit([], front=False, replace=True)
            return
        area = max(1, min(5, int(s.area or 1)))
        single = single and area <= 3            # 「第三层首领一队过不了就重开」只管区域 3 首领；区域 4、5 接下来的是最终首领，照旧几队接力
        jobs = []
        needs = route_kinds(s)[1] if route_scope is None else route_scope
        normal = [q.id for q in self.gd.quests_for("normal", area, self.difficulty)]
        if normal and "normal" in needs:
            jobs.append(("one", sit, tuple(normal), True, ()))
        bq = self._boss_target(s)
        boss_done = area == 3 and (3 in getattr(s, "defeated_bosses", {}) or getattr(s, "wins", {}).get("boss", 0) >= 1)
        f = getattr(s, "fight", None)
        boss_plan = getattr(f, "kind", None) == "boss" and f.result is not True and bool(f.teams)
        if bq and area < 5 and not boss_done and not boss_plan and not (len(bq) == 1 and self._pre_live(int(bq[0]))):
            boss_sit = self.situation(s, fast_check=False) if self.fast_mode else sit
            jobs.append(("boss" if len(bq) == 1 and not single and self.boss_teams > 1 else "one", boss_sit, tuple(bq), len(bq) > 1, ()))
        extreme = [q.id for q in self.gd.quests_for("extreme", area, self.difficulty)]
        if self.fast_mode:
            if sit.fast_trusted:
                qs,opt,priority=self._cover_route(s,needs,route_kinds(s)[0])
                jobs.extend(self._cover_jobs(s,sit,qs,opt,priority))
            else:
                self._cover_jobs(s,sit,[],False)
                if extreme and "extreme" in needs:
                    jobs.append(("one", sit, tuple(extreme), True, ()))
        elif extreme and "extreme" in needs:
            jobs.append(("one", sit, tuple(extreme), True, ()))
        if self.fast_mode and jobs:
            stamp=self._final_stamp()
            jobs=[j for j in jobs if j[0]!="one" or not self._fast_cached_pair(sit,j[2],stamp,j[3])]
        self._submit(jobs, front=False, replace=True)

    # ---------------------------------------------------------------- 进入区域 3 / 区域 5：提前算首领
    def pre_boss(self, s: Any, single: bool = False) -> str:
        """进入区域 3（区域 3 首领）/ 区域 5（最终首领）以后：趁道中空闲，后台用现在手上的角色把接下来的首领用完整方法算一遍，
        排在后台第一位（有当场要答的题照样先让开；一次连着算 PRE_SLICE 秒就让后面的题也算一会儿）。打首领时直接用算好的。
        名单、遗物、金币变了：换成新局面接着算，上一个局面最好的几队带过去当起点（不从头找）。
        single = 只许一队（区域 3 首领勾了「第三层首领一队过不了就重开」）。首领是谁开局没看到就不算。
        返回要说给你听的一句（这一层第一次开始算、或者算不了的时候），别的时候返回空串。"""
        if self._lap_sealed.is_set() or not self.jobs["boss"] or not self.background_on or self.gd is None or not self.sim.ready or not s.roster:
            return ""
        if any(not isinstance(r, int) for r in s.relics):
            return ""
        if s.area == 3 and (3 in getattr(s, "defeated_bosses", {}) or getattr(s, "wins", {}).get("boss", 0) >= 1):
            return ""
        which = "区域 3 首领" if int(s.area or 1) <= 3 else "最终首领"
        bq = self._boss_target(s)
        if len(bq) != 1:
            if which in self._pre_said:
                return ""
            self._pre_said.add(which)
            return f"{which}是谁开局没看到，不提前算（打它的时候照常快速判断）。"
        quest = int(bq[0])
        sit = self.situation(s, fast_check=False)
        if not sit.roster:
            return ""
        relay = not single and self.boss_teams > 1
        final = s.area == 5
        spec = ("pre_final" if final else "pre_boss" if relay else "pre_one", sit, (quest,), False, ())
        game_id = s.game_id if final else ""
        stamp = self._final_stamp() if final else ()
        with self._queue_lock:
            locked = self._final_candidate(game_id, quest, sit) if final else None
            if locked and max(o.seconds for o in locked.results) <= FINAL_TARGET:
                if locked.inputs == self._final_inputs(sit, quest, locked.team):
                    return ""
            st = self._full.get(spec)
            if st is not None and not st.cancel and st.game_id == game_id and st.stamp == stamp:
                return ""                                     # 这个局面已经在算 / 算完了
            olds = [(k, v) for k, v in self._full.items() if k[0] in PRE_KINDS and k[2] == (quest,) and not v.cancel]
            prev = max((v for _k, v in olds if v.game_id == game_id), key=lambda v: v.started, default=None)
            for k, v in olds:
                v.cancel = True                               # 上一个局面的停下（记账留在它身上：带好队过来用）
                if k == self._active_spec:
                    self._active_cancelled.set()
                if k in self._queue:
                    self._queue.remove(k)
                self._full.pop(k, None)
            new = _Full(spec, which=which, first=prev.first if prev is not None else time.time(),
                        changes=prev.changes + 1 if prev is not None else 0, prev=prev, game_id=game_id, stamp=stamp)
            self._remove_locked([j for j in self._queue if j[0]=="ext_opt"],"coverage_preempt")
            self._full[spec] = new
            self._queue.insert(0, spec)
        if self.log is not None:
            self.log.event("pre_boss", which=which, quest=quest, relay=relay, roster=len(sit.roster), relics=len(sit.relics),
                           coins=sit.coins, changes=new.changes)
        if prev is not None or ("start", which) in self._pre_said:      # 这一层已经说过了：换局面只记一笔，不再说
            return ""
        self._pre_said.add(("start", which))
        return (f"进入这一层了：趁道中空闲，后台开始用现在手上的 {len(sit.roster)} 个角色提前算{which}"
                + ("（优先找能稳定击杀的单队）。" if final else
                   f"（{'几队接力' if relay else '只许一队'}，完整方法）；来了人、拿了遗物就换成新的局面接着算，打它的时候直接用算好的。"))

    def invalidate_boss(self, game_id: str, quest: int | None = None) -> None:
        with self._queue_lock:
            if (self._final_lock and self._final_lock.game_id == game_id
                    and quest in (None, self._final_lock.quest)):
                self._final_lock = None
            keys = {k for k in self._full if k[0] in ("pre_final", "pre_boss", "pre_one")
                    and (quest is None or k[2] == (quest,))}
            for key in keys:
                self._full.pop(key).cancel = True
            gone = keys | {job for job in self._queue if job[0] == "boss" and (quest is None or job[2] == (quest,))}
            if self._active_spec in gone:
                self._active_cancelled.set()
            self._queue = [job for job in self._queue if job not in gone]

    def _pre_live(self, quest: int) -> bool:
        with self._queue_lock:
            return any(k[0] in PRE_KINDS and k[2] == (quest,) and not v.cancel for k, v in self._full.items())

    def _pre_take(self, quest: int) -> _Full | None:
        """要打这只首领了：拿走最近一个局面的那道提前算的，后台不再为它算（调用时手里拿着 _work，后台这时不在算）。"""
        with self._queue_lock:
            mine = [(k, v) for k, v in self._full.items() if k[0] in PRE_KINDS and k[2] == (quest,)]
            self._queue = [j for j in self._queue if not (j[0] in PRE_KINDS and j[2] == (quest,))]
            for _k, v in mine:
                v.cancel = True
            for k, _v in mine:
                self._full.pop(k, None)
        if not mine:
            return None
        return max((v for _k, v in mine), key=lambda v: v.started)

    def _pre_ev(self, st: _Full) -> Evaluator:
        what, sit, quests, _generic, _lost = st.spec
        return st.ev if st.ev is not None else self._ev(sit, list(quests))

    def _pre_best(self, st: _Full | None) -> list[Team]:
        """提前算的那道里最好的几队（几队接力：方案里的几队 + 一队打得最好的几支），拿去当起点。要在手里拿着 _work 时调用。"""
        if st is None:
            return []
        what, sit, quests, _generic, _lost = st.spec
        ev = self._pre_ev(st)
        out: list[Team] = list(st.starts)
        try:
            if what == "pre_boss":
                book = B.BossBook(ev, int(quests[0]))
                plan = st.result if st.done and st.result is not None else B._choose(book, book.teams(), self.boss_teams)
                if plan is not None:
                    out = [norm(t) for t in plan.teams] + out
                ranked = sorted(book.teams(), key=lambda t: (book.seconds(t) is None, book.seconds(t) or 0.0, -book.damage(t), t))
                out += ranked[:PRE_CARRY]
            elif what == "pre_extreme":
                out = [sc.team for sc in st.result or []] + out
                out += [t for t, _ in _Shooter(ev, list(quests), Budget()).ranked()[:PRE_CARRY]]
            else:
                size = min(5, len(sit.roster))
                fin = st.result if st.done and st.result else _Shooter(ev, list(quests), Budget()).finals(
                    3, budget_check=False, within=sit.roster, size=size)
                out = [norm(x.team) for x in (fin or [])] + out
                out += [norm(t) for t, _v in _Shooter(ev, list(quests), Budget()).ranked()[:PRE_CARRY]]
        except Exception:  # noqa: BLE001 —— 拿不到就当没有，照常从先验开始
            pass
        return list(dict.fromkeys(norm(t) for t in out if t))[:PRE_CARRY + self.boss_teams]

    def _pre_lead(self, st: _Full, sit: Situation) -> str:
        same = st.spec[1] == sit
        took = f"这个局面算了 {st.seconds:.0f} 秒、比了 {st.sims} 场" if same else "现在这个局面还没来得及算"
        return (f"{st.which or '首领'}进入这一层时就开始提前算了（{time.time() - st.first:.0f} 秒前开始，换过 {st.changes} 次局面，{took}），"
                f"拿它找到的好队当起点快速判断：")

    def _pre_answer(self, sit: Situation, quests: list[int], boss: bool, st: _Full, t0: float) -> TeamAnswer | None:
        """提前算的局面就是现在这个：几队接力算完了、或者在这个局面上已经算了 PRE_TRUST 秒，直接用它的方案（不再花首领判断时间）。
        只许一队的照常快速判断——记账是热的（同一个局面），很快就收敛。返回 None = 照常判断。"""
        if not boss or st.spec[0] != "pre_boss" or st.spec[1] != sit or not (st.done or st.seconds >= PRE_TRUST):
            return None
        quest = int(quests[0])
        ev = self._pre_ev(st)
        plan = st.result if st.done else None
        if plan is None:
            book = B.BossBook(ev, quest)
            plan = B._final(book, B._choose(book, book.teams(), self.boss_teams), Budget(), self.boss_teams, set())
        if plan is None or not plan.teams:
            return None
        head = (f"{st.which or '首领'}进入这一层时就开始提前算了（{time.time() - st.first:.0f} 秒前开始，换过 {st.changes} 次局面；"
                f"现在这个局面算了 {st.seconds:.0f} 秒、比了 {st.sims} 场{'，算完了' if st.done else ''}），直接用它的方案：")
        return self._boss_answer(ev, quest, plan, [], t0, lead=head, verify=True,
                                 method="提前算好的（算完了）" if st.done else "提前算的（还没算完，用目前最好的）")

    def stop_precompute(self) -> None:
        """这一局结束了：没算完的作废，这一局的记账也不留了。"""
        self.seal_lap("lap_end")
        self._pre_said = set()
        for st in list(self._full.values()):
            st.cancel = True
        for mk in list(self._marks.values()):
            mk.cancel = True
        got = self._work.acquire(timeout=5.0)       # 后台可能正卡在一段不可抢占的计算里：等不到就先不清账
        try:
            if got:
                self._final_lock = None
                self.evs.clear()
                self._full.clear()
                self._marks.clear()
        finally:
            if got:
                self._work.release()

    def _submit(self, jobs: list[tuple], front: bool, replace: bool = False) -> None:
        with self._queue_lock:
            if self._lap_sealed.is_set():
                return
            if any(j[0]!="ext_opt" for j in jobs):
                self._remove_locked([j for j in self._queue if j[0]=="ext_opt"],"coverage_preempt")
            if replace:
                for j in self._queue:
                    if j not in jobs and j[0].startswith("full") and j in self._full:
                        self._full[j].cancel = True          # 换了下一场（打赢了、走到下一格）：战斗时的正常判断不用再算
                obsolete = [j for j in self._queue if not (j in jobs or (j[0] in PRE_KINDS and j in self._full and not self._full[j].cancel)
                               or (j[0] == "pre_mark" and j in self._marks and not self._marks[j].cancel))]
                self._remove_locked(obsolete, "replaced", discard=False)
            for j in jobs:
                if j in self._queue:
                    self._queue.remove(j)
                if front:
                    self._queue.insert(0, j)
                else:
                    self._queue.append(j)

    def _step(self, spec: tuple) -> bool:
        """后台算一小步。返回 True = 这道题不用再算了（这一步一场新的都没算出来）。"""
        what, sit, quests, generic, lost = spec
        if what in ("ext_cover","ext_opt"):
            return self._cover_step(spec)
        if what == "pre_mark":
            return self._mark_step(spec)
        if what.startswith("full") or what in PRE_KINDS:
            return self._full_step(spec)
        quests = list(quests)
        qs = self._hardest(quests, SCREEN_QUESTS) if generic and len(quests) > SCREEN_QUESTS else quests
        ev = self._ev(sit, qs)
        before = ev.sims
        ev.halt = lambda: self._urgent.is_set() or self._closed.is_set() or self._lap_sealed.is_set() or self._active_cancelled.is_set() or self._nudge.is_set()
        budget = Budget(deadline=time.time() + BACKGROUND_STEP, stop=ev.halt)
        fast = self._fast_gate(ev,qs,budget,lost)
        try:
            if what == "boss":
                B.quick_boss(ev, qs[0], sit.roster, budget, self._prior(qs), k=self.boss_teams,
                             openings=self._openings(sit, qs, 5), rng_seed=_stable(qs[0], sit.roster, sit.relics), exclude=lost)
            else:
                size = min(5, len(sit.roster))
                quick_one(ev, qs, sit.roster, size, budget, self._prior(qs), openings=self._openings(sit, qs, size),
                          rng_seed=_stable(tuple(qs), sit.roster, sit.relics), exclude=lost, finals=0,
                          **({"finish_if":fast.check} if fast is not None else {}))
                if fast is not None and len(fast.finish([])) >= FAST_REQUIRED:
                    self._fast_note(fast,"background")
                    return True
            if ev.halt is not None and ev.halt():
                return False
        finally:
            ev.halt = None
        return ev.sims == before

    def _full_step(self, spec: tuple) -> bool:
        """战斗时在后台跑的正常判断：一直算到算完；有当场要答的题、或者这道题作废了，就在两批模拟之间停下（返回 False，
        下一轮接着算——算过的都在记账里，不重算）。返回 True = 算完了或者作废了，从队列里拿掉。"""
        st = self._full.get(spec)
        if st is None:
            if spec[0] in PRE_KINDS:                 # 提前算首领的那道已经换掉 / 拿走了：不再算
                return True
            st = self._full[spec] = _Full(spec)
        if st.done or st.cancel:
            return True
        if spec[0] == "pre_final":
            return self._pre_final_step(st)
        what, sit, quests, generic, lost = spec
        halted = threading.Event()
        pre = what in PRE_KINDS
        slice_seconds = WAIT_SLICE if self.experimental_speed or what == "full_final" else PRE_SLICE if pre else FULL_MAX_SECONDS
        if pre and st.prev is not None:          # 换了局面：先从上一个局面那道里拿好队当起点（它的记账还留着），拿完就放掉
            st.starts, st.prev = tuple(self._pre_best(st.prev)), None

        def preempt() -> bool:
            interrupted = self._urgent.is_set() or self._closed.is_set() or self._lap_sealed.is_set() or self._active_cancelled.is_set() or st.cancel or self._nudge.is_set()
            if interrupted:
                halted.set()
            return interrupted

        def stop() -> bool:
            return preempt() or time.time() >= end

        t0 = time.time()
        end = t0 + min(slice_seconds, max(0.0, FULL_MAX_SECONDS - st.seconds))
        budget = Budget(deadline=end, stop=preempt)
        st.rounds += 1
        fast_done = False
        if what in ("full_boss", "full_final", "pre_boss"):
            quest = int(quests[0])
            ev = st.ev = self._final_ev(sit, quest, st.game_id) if what == "full_final" else self._ev(sit, [quest])
            before = ev.sims
            ev.halt = preempt
            try:
                # 最终首领保险：同局同有效输入，且排除已出战队；满足正式重试的五种子门槛就停止。
                book = B.BossBook(ev, quest) if what == "full_final" else None
                confirmed = B.verified_plan(book, None, sit.roster, self.boss_teams, lost) if book is not None else None
                plan = confirmed
                if confirmed is None:
                    plan = B.full_boss(ev, quest, sit.roster, self._prior([quest]), k=self.boss_teams,
                                       rng_seed=_stable("full", quest, sit.roster, sit.relics), budget=budget, exclude=lost,
                                       starts=list(st.starts) + self._openings(sit, [quest], 5))
                    if book is not None:
                        confirmed = B.verified_plan(book, plan, sit.roster, self.boss_teams, lost)
            finally:
                ev.halt = None
            result: Any = confirmed or plan
            if book is not None and confirmed is not None and not st.cancel:
                st.seconds += time.time() - t0
                st.sims += ev.sims - before
                st.done, st.result = True, confirmed
                self._full_event(st, "done")
                return True
        else:
            qs = self._hardest(list(quests), SCREEN_QUESTS) if generic and len(quests) > SCREEN_QUESTS else list(quests)
            ev = st.ev = self._ev(sit, qs)
            size = min(5, len(sit.roster))
            before = ev.sims
            ev.halt = preempt
            try:
                starts = list(st.starts) + self._openings(sit, qs, size)
                # 战斗中的旧保险仍正常工作；已有两支当次达标队且另有未出战队时，无需再搜保险。
                all_fast = self._fast_gate(ev,qs,budget) if what == "full_one" else None
                eligible = self._fast_gate(ev,qs,budget,lost) if all_fast is not None else None
                if all_fast is not None and len(all_fast.scores()) >= FAST_REQUIRED and eligible.scores():
                    result, fast_done = eligible.scores(), True
                    self._fast_note(all_fast,"retry_ready")
                elif what == "pre_extreme":
                    # 留一部分时间给多种子复核，和现场判断共用同一份模拟记录。
                    half=Budget(deadline=min(end,t0 + WAIT_SLICE / 2), stop=preempt) if self.fast_mode else Budget(deadline=t0 + WAIT_SLICE / 2, stop=preempt)
                    fast=self._fast_gate(ev,qs,half,lost)
                    quick_one(ev, qs, sit.roster, size, half, self._prior(qs),
                              openings=starts, rng_seed=_stable(tuple(qs), sit.roster, sit.relics), finals=0,
                              **({"finish_if":fast.check} if fast is not None else {}))
                    if fast is not None and len(fast.finish([])) >= FAST_REQUIRED:
                        result,fast_done=fast.scores(),True
                        self._fast_note(fast,"pre_extreme")
                    else:
                        result = None if stop() else _Shooter(ev, qs, Budget(deadline=end, stop=preempt)).finals(
                            3, budget_check=False, within=sit.roster, size=size, exclude=lost)
                        if fast is not None:
                            result=fast.finish(result or [])
                            fast_done=len(fast.scores())>=FAST_REQUIRED
                            if fast_done:self._fast_note(fast,"pre_extreme")
                else:
                    full_one(ev, qs, sit.roster, size, rng_seed=_stable("full", tuple(qs), sit.roster, sit.relics), budget=budget,
                             prior=self._prior(qs), exclude=lost, starts=starts, **FULL_ONE)
                    result = None if stop() else _Shooter(ev, qs, Budget(deadline=end, stop=preempt)).finals(
                        3, budget_check=False, within=sit.roster, size=size, exclude=lost)
                    if eligible is not None:
                        eligible.harvest()  # 不为了储存候选增加实际失败的重打搜索开销
            finally:
                ev.halt = None
        st.seconds += time.time() - t0
        st.sims += ev.sims - before
        over = st.seconds >= FULL_MAX_SECONDS
        if st.cancel:
            self._full_event(st, "cancelled")
            return True
        if (halted.is_set() or time.time() >= end) and not over and not (fast_done and not halted.is_set()):
            return False
        st.done, st.result = True, result
        self._full_event(st, "timeout" if over else "done")
        return True

    def _pre_final_step(self, st: _Full) -> bool:
        _, sit, (quest,), _, _ = st.spec
        t0 = time.time()
        end = t0 + min(WAIT_SLICE if self.experimental_speed else PRE_SLICE, FULL_MAX_SECONDS - st.seconds)
        ev = st.ev = self._final_ev(sit, quest, st.game_id)
        before = ev.sims
        book = B.BossBook(ev, quest)
        if st.prev is not None:
            st.starts, st.prev = tuple(self._pre_best(st.prev)), None
        ev.halt = lambda: self._urgent.is_set() or st.cancel or self._closed.is_set() or self._lap_sealed.is_set() or self._active_cancelled.is_set() or self._nudge.is_set()
        budget = Budget(deadline=end, stop=ev.halt)
        locked = self._final_candidate(st.game_id, quest, sit)
        candidates = []
        try:
            if locked and locked.inputs != self._final_inputs(sit, quest, locked.team):
                B.verify(book, [locked.team], budget)
                results = _wins(book, locked.team)
                self._final_event("background_recheck", quest, t0, team=locked.team, confirmed=bool(results))
                if results:
                    return self._save_final(st, locked.team, results, t0)
                if not all((o := book.outcome(locked.team, seed)) and o.ok for seed in SEEDS):
                    st.seconds += time.time() - t0
                    return st.seconds >= FULL_MAX_SECONDS
                with self._queue_lock:
                    if self._final_lock is locked and not st.cancel:
                        self._final_lock = None
                st.starts = (locked.team,)
                return False
            if locked and max(o.seconds for o in locked.results) <= FINAL_TARGET:
                return True

            candidates = sorted((team for team in book.teams() if len(team) == 5 and book.seconds(team) is not None),
                                key=lambda team: (book.seconds(team), team))[:8]
            for team in candidates:
                B.verify(book, [team], budget.part(0.4))
                if results := _wins(book, team):
                    if max(o.seconds for o in results) <= FINAL_TARGET:
                        return self._save_final(st, team, results, t0)
                    if locked is None:
                        self._save_final(st, team, results, t0)
                        locked = self._final_lock
            if len(sit.roster) >= 5 and not budget.done():
                full_one(ev, [quest], sit.roster, 5, budget=budget.part(0.75), prior=self._prior([quest]),
                         rng_seed=_stable(quest, sit.roster, st.rounds), starts=list(st.starts) + self._openings(sit, [quest], 5),
                         **FULL_ONE)
                candidates = sorted((team for team in book.teams() if len(team) == 5 and book.seconds(team) is not None),
                                    key=lambda team: (book.seconds(team), team))[:8]
                for team in candidates:
                    B.verify(book, [team], budget)
                    if results := _wins(book, team):
                        if locked is None or max(o.seconds for o in results) <= FINAL_TARGET:
                            if self._save_final(st, team, results, t0):
                                return True
                            locked = self._final_lock
        finally:
            ev.halt = None
        st.starts = tuple(candidates) or st.starts
        st.rounds += 1
        st.seconds += time.time() - t0
        st.sims += ev.sims - before
        st.done = st.seconds >= FULL_MAX_SECONDS or (ev.sims == before and not budget.stop() and time.time() < end)
        return st.done

    def _save_final(self, st: _Full, team: Team, results: tuple, t0: float) -> bool:
        if st.stamp != self._final_stamp():
            return True
        quest = st.spec[2][0]
        done = max(o.seconds for o in results) <= FINAL_TARGET
        order = tuple(results[0].players) or tuple(sorted(team, key=lambda u: (self.gd.units[u].search_area_width, u)))
        candidate = _FinalTeam(st.game_id, quest, team, order, self._final_inputs(st.spec[1], quest, team), results)
        with self._queue_lock:
            if st.cancel:
                return True
            self._final_lock = candidate
        st.done = done
        self._final_event("locked", quest, t0, team=team, order=order, seeds=len(results), target_met=done,
                          game_seconds=[o.seconds for o in results])
        return done

    def _full_event(self, st: _Full, how: str) -> None:
        if self.log is None:
            return
        best: Any = None
        if st.result is not None:
            r = st.result
            best = [list(t) for t in r.teams] if hasattr(r, "teams") else (list(r[0].team) if r else None)
        self.log.event("full_" + how, what=st.spec[0], quests=list(st.spec[2]), lost=len(st.spec[4]), sims=st.sims,
                       seconds=round(st.seconds, 1), rounds=st.rounds, best=best)

    def _background(self) -> None:
        """后台：一小步一小步地算队列里的题；有当场要答的题就让开（最多让它等一小步）。"""
        steps: dict[tuple, int] = {}
        while not self._closed.is_set():
            if self._lap_sealed.is_set() or self._urgent.is_set() or not self.sim.ready:
                time.sleep(0.2)
                continue
            if not self._queue:
                with self._queue_lock:
                    optional=self._cover_idle_candidate_locked() if not self._queue else None
                    if optional is not None:
                        self._queue.append(optional)
                if not self._queue:
                    time.sleep(0.2)
                    continue
            with self._queue_lock:
                if not self._queue:
                    continue
                mark = next((j for j in self._queue if j[0] == "pre_mark" and j in self._marks and self._marks[j].urgent), None)
                if mark is not None and self._queue[0] != mark:      # 提前算印记总是先算（要赶在走到印记格之前）
                    self._queue.remove(mark)
                    self._queue.insert(0, mark)
                spec = self._queue[0]
                if spec[0]=="ext_cover" and self._cover_plan is not None:
                    _area,_sit,stamp,_qids,_opt=self._cover_plan
                    def cover_order(j):
                        q=j[2][0]
                        m=self._cover_matrix(j[1],q,stamp)
                        return (q!=self._cover_priority,special_family(m.kind),len(m.selected(q)))
                    candidates=[j for j in self._queue if j[0]=="ext_cover" and j[1]==_sit]
                    if candidates:
                        picked=min(candidates,key=cover_order)
                        if picked!=spec:
                            self._queue.remove(picked)
                            self._queue.insert(0,picked)
                            spec=picked
                if spec[0] == "pre_mark" or mark is None:
                    self._nudge.clear()                              # 让开就是为了它：轮到它了（或者它已经不在了），别的不用再让
            with self._work:
                if self._urgent.is_set():
                    continue
                with self._queue_lock:
                    if self._lap_sealed.is_set() or spec not in self._queue:
                        continue
                    self._active_spec = spec
                    self._active_cancelled = WorkCancellation()
                context = getattr(self.sim, "work_context", None)
                if callable(context):
                    context(spec[0] + "/" + str(self._target_kind(spec) or "mark"), *self._location, cancel=self._active_cancelled)
                try:
                    cpu_start = time.thread_time()
                    finished = self._step(spec)
                except Exception as e:  # noqa: BLE001 —— 后台出错不影响当场答题：记一笔，丢掉这道题
                    if self.log is not None:
                        self.log.event("judge_background_error", error=f"{type(e).__name__}: {e}")
                    finished = True
                finally:
                    cls = ("retry" if spec[0].startswith("full") else "boss" if spec[0] in ("pre_boss", "pre_final")
                           else "marks" if spec[0] == "pre_mark" else "quests")
                    self.background_cpu += time.thread_time() - cpu_start
                    self.background_steps[cls] = self.background_steps.get(cls, 0) + 1
                    with self._queue_lock:
                        cancelled = self._active_cancelled.is_set()
                        # 即使因为前台抢占/本步截止结束，也禁止这一步尚未登记的迟发线程。
                        # 已登记者正常回包；下一步换新标志，旧队列处理规则不变。
                        self._active_cancelled.set()
                        self._active_spec = None
                        self._active_cancelled = WorkCancellation()
                        # 不保留已离队的旧局面，也不会删除同一时间重新加入的相同题。
                        for old in list(steps):
                            if old not in self._queue:
                                steps.pop(old, None)
                        if cancelled:
                            steps.pop(spec, None)
                        else:
                            steps[spec] = steps.get(spec, 0) + 1
                            if finished or (steps[spec] >= BACKGROUND_STEPS and not spec[0].startswith("full")
                                            and spec[0] not in PRE_KINDS and spec[0] != "pre_mark"):
                                if spec in self._queue:
                                    self._queue.remove(spec)
                                steps.pop(spec, None)
                            elif spec[0] in PRE_KINDS or spec[0]=="ext_cover" or (self.experimental_speed and spec != mark):
                                if len(self._queue) > 1 and self._queue[0] == spec:
                                    self._queue.append(self._queue.pop(0))



@dataclasses.dataclass
class _Full:
    """战斗时在后台跑的一道正常判断（完整方法）：spec = (full_one / full_boss, 局面, 关卡, 是不是通用队, 输过的队)。"""
    spec: tuple
    started: float = dataclasses.field(default_factory=time.time)
    seconds: float = 0.0                         # 实际算了多久（让开的时间不算）
    sims: int = 0                                # 这道题新算了多少场
    rounds: int = 0                              # 跑了几轮（被当场要答的题打断一次算一轮）
    done: bool = False
    cancel: bool = False                         # 这一场打赢了 / 换了下一场：不用再算
    result: Any = None                           # 算完以后：一队 → 前 3 名的成绩（补齐了 5 个种子）；首领 → 方案（boss.Plan）
    which: str = ""                              # 提前算首领：「区域 3 首领」/「最终首领」
    first: float = 0.0                           # 提前算首领：这一层第一次开始算的时刻（换局面也不变）
    changes: int = 0                             # 提前算首领：换过几次局面
    prev: Any = None                             # 提前算首领：上一个局面的那道（后台第一步从它那里拿好队当起点，拿完就放掉）
    starts: tuple = ()                           # 提前算首领：带过来的起点队
    ev: Any = None                               # 这道题用的记账（后台算的时候记下；局面多了记账表清掉时也还拿得到）
    game_id: str = ""
    stamp: tuple = ()


@dataclasses.dataclass(frozen=True)
class _FinalTeam:
    game_id: str
    quest: int
    team: Team
    order: Team
    inputs: tuple
    results: tuple


def _wins(book: B.BossBook, team: Team) -> tuple:
    results = tuple(book.outcome(team, seed) for seed in SEEDS)
    orders = {tuple(o.players) for o in results if o and o.players}
    if all(o and o.won and o.seconds > 0 for o in results) and (
            not orders or len(orders) == 1 and set(next(iter(orders))) == set(team)):
        return results
    return ()


@dataclasses.dataclass
class _MarkPre:
    """道中提前算的一道连结印记题：spec = ("pre_mark", 局面, (区域, 首领…), False, ())，run = choice.MarkRun（五个属性一起量）。"""
    spec: tuple
    run: Any
    labels: tuple                                # 五个印记给人看的写法（和 MARK_TILE 一一对应）
    urgent: bool = True                         # 下一格就是印记，优先完成
    started: float = dataclasses.field(default_factory=time.time)
    rounds: int = 0                              # 后台跑了几轮（被当场要答的题打断一次算一轮）
    done: bool = False
    cancel: bool = False                         # 局面变了 / 这一局结束了：不用再算


class _NoGuild:
    """认不出的公会：没有开局遗物、没有成员表。"""
    start_relic = 0
    add_relic = 0
    members: tuple = ()
    name = ""
    id = 0


def _replace_win(sc: Any, win: float) -> Any:
    import dataclasses
    return dataclasses.replace(sc, win=win)


def _stable(*parts: Any) -> int:
    """每次运行都一样的随机种子（Python 自己的 hash 每次启动都不一样，同一道题会搜出不同的路）。"""
    return zlib.crc32(repr(parts).encode("utf-8"))


class _Live:
    """当场答题：叫后台先让开，拿到模拟程序再算。"""

    def __init__(self, judge: Judge, budget: Budget, what: str):
        self.judge, self.budget, self.what = judge, budget, what

    def __enter__(self) -> "_Live":
        j = self.judge
        j._urgent.set()
        if j.fast_mode:
            with j._queue_lock:
                j._remove_locked([spec for spec in j._queue if spec[0]=="ext_opt"],"coverage_foreground")
        context = getattr(j.sim, "work_context", None)
        if callable(context):
            context(self.what, *j._location)
        check = getattr(j.sim, "check_live", None)
        start = time.monotonic()
        held = False
        try:
            while not held:
                if check is not None:
                    check()
                remaining = self.budget.deadline - time.time() if self.budget.deadline is not None else 0.05
                if remaining <= 0:
                    raise _JudgeQueueTimeout("现场判断超时：等待后台工作锁，当前局面没有可直接使用的候选")
                held = j._work.acquire(timeout=min(0.05, remaining))
            if check is not None:
                check()
            self.queue_s = time.monotonic() - start
            self.started = time.monotonic()
            begin = getattr(j.sim, "begin_decision", None)
            if begin is not None:
                begin(self.budget.deadline)
            begin_model_timing()
        except BaseException:
            if held:
                j._work.release()
            j._urgent.clear()
            self._timing(acquired=False, queue_s=time.monotonic() - start)
            raise
        return self

    def __exit__(self, kind: Any, exc: Any, tb: Any) -> None:
        j = self.judge
        end = getattr(j.sim, "end_decision", None)
        stats = end() if end is not None else {}
        model_s = end_model_timing()
        j._work.release()
        j._urgent.clear()
        active = time.monotonic() - self.started
        total_reply = stats.get("reply_s", 0.0)
        if "reply_s" in stats:
            stats["reply_s"] = max(0.0, total_reply - stats.get("reply_queue_s", 0.0))
        self._timing(acquired=True, queue_s=self.queue_s, **stats,
                     model_s=model_s, other_s=max(0.0, active - model_s - total_reply - stats.get("cache_s", 0.0)),
                     issue=getattr(j.sim, "decision_issue", lambda: "")())
        if isinstance(exc, SimNet):
            raise JudgeDown(str(exc)) from exc
        if kind is not None and issubclass(kind, SimDown):
            raise JudgeDown(f"模拟程序不能用了（{exc}），也还没有训练数据") from exc

    def _timing(self, **data) -> None:
        log = self.judge.log
        if log is not None:
            if hasattr(log, "judge_timing"):
                log.judge_timing(task=self.what, **data)
            else:
                log.event("judge_timing", task=self.what, **data)

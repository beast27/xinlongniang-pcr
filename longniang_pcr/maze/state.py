"""一局的状态：只放在这一个数据类里，各个子流程都读写它，不各自留开关。

名单和遗物两张清单按判断模块的编号记；每次有角色或遗物加入就当场记，回到地图时拿地图上的角色数、遗物数对一次账。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from longniang_pcr.maze.route import AreaMap, Route

# 一局走到哪一步了（页面的处理器按这个把关：没出发过的局里的页面不碰）
OUTSIDE, DEPARTED, CONFIRMED, INSIDE = 0, 1, 2, 3
BATTLE_KINDS = ("normal", "extreme", "boss")


@dataclass
class Hud:
    """地图上的四个数。读不出来是 None；前三个一局里只增不减。"""
    chars: int | None = None
    relics: int | None = None
    chests: int | None = None
    coins: int | None = None


@dataclass
class Fight:
    """正在打的这一场（从走上战斗格到回地图）。"""
    kind: str = ""                               # normal / extreme / boss
    enemy: str | None = None                     # 认出来的敌人名字
    quest: int | None = None                     # 对上的关卡编号（认不出敌人 = None，问这一层的通用队）
    attempt: int = 0                             # 第几次打（0 = 第一次）
    teams: list[list[int]] = field(default_factory=list)       # 这一次上的队，按出场顺序
    lost: list[list[int]] = field(default_factory=list)        # 这一场前几次输过的队（不再上）
    reserve: list[list[int]] = field(default_factory=list)     # 首领两队首战失败后使用的完整三队方案
    predicted: dict[str, Any] = field(default_factory=dict)    # 判断模块预计的输赢、用时、打掉比例
    sims: int | None = None                      # 判断模块这一题比了多少组
    reason: str = ""                             # 判断模块给的一句理由
    started: float = 0.0                         # 战斗开始的时刻（现实时间）
    game_seconds: float | None = None            # 游戏计时器走了多少秒
    enemy_read: bool = False                     # 「战斗准备」上认过敌人了
    enemy_tries: int = 0
    result: bool | None = None                   # 最近一次打的结果（True 赢）；None = 还没打完
    logged: bool = False                         # 最近一次的战斗记录写过了
    waived: bool = False                         # 输了但败北被遗物免除（失败页面上只有「下一步」）
    said_defeat: bool = False                    # 失败页面上该说的话说过了
    hp: int | None = None                        # 这一次打的时候最后读到敌人还剩多少血（战斗画面顶上那行数；没有 / 没读到 None）
    hp_top: int | None = None                    # 敌人的总血量（读到过一次就记着，后面的读数拿它核对）
    kept: bool = False                          # 普通战斗沿用了队伍编组中的五人
    score_tile: bool = False                     # 普通/极难战斗格，活动中的战斗不计入结算分
    plan_roster: tuple[int, ...] | None = None
    plan_borrowed: tuple[int, ...] | None = None
    fast_plan: bool = False  # 这次计划是在已核实输入下按快速模式产生的
    verified_hint_key: tuple[int, int, tuple[int, ...]] | None = None  # 关卡 / 尝试序号 / 单队，避免拿旧模拟提醒


@dataclass
class Scratch:
    """做到一半的小事：只在一两步之间有用，回到地图、换了页面就清掉。放在这里而不是散在各个子流程里。"""
    opening: list[int] | None = None             # 开局三人：判断模块选的三个编号
    scout_step: int = 0                          # 开局看首领：看到第几只了（2 = 看完了）
    scout_wait: bool = False                     # 刚点了进度条上的首领图标
    scout_miss: int = 0
    arriving: bool = False                       # 确认移动后人物正在走过去
    arrive_wait: int = 0
    map_idle: int = 0                            # 地图上连着几次没看到发光的格子
    glow_search: int = 0                         # 一直没看到发光的格子、拖地图去找过几次
    pending_ly: int | None = None                # 已发出点格动作，目标在哪一行
    pending_kind: str | None = None              # 已点目标的类型，仍需等内容页或人物位置确认
    join_tries: int = 0                          # 「角色加入」上名字还没显示全，等了几次
    join_done: bool = False                      # 这一个「角色加入」已经记过了
    choice_tries: int = 0                        # 三选一页面上的字还没显示全，等了几次
    settle_tries: int = 0                        # 等三张卡片对齐的次数
    position_doubt: tuple[int, int | None] | None = None
    mark_wait_until: float = 0.0
    guild_swipes: int = 0                        # 公会选择页：朝一个方向拖了几次
    guild_dir: int = -1
    guild_turns: int = 0
    guild_nudges: int = 0
    guild_blank: int = 0
    guild_view: dict[str, float] | None = None
    win_wait: int = 0                            # WIN! 上「下一步」还没出来，等了几轮
    fresh_relics: list[dict[str, Any]] = field(default_factory=list)     # 刚得到、名字没读出来的遗物（回到地图就不再等名字了）
    items_read: bool = False                     # 这一个「获得道具」对话框上的字读过了
    score_said: bool = False                     # 「算不了分数」说过了
    effect_said: float = 0.0


@dataclass
class RunState:
    # ---- 这一局是谁、走到哪了 ----
    lap: int = 0
    guild: str = ""
    stage: int = OUTSIDE
    took_over: bool = False                      # 接手的进行中的一局（前面走过什么没看到）
    history_unseen: bool = False                 # 中途接手（勾了「接着打」）：接手以前走过的格子、打过几场普通 / 极难没看到，不估分
    mid_area: bool = False                       # 接手以后第一次看全图：是从这个区域的中途开始看的
    area: int = 1
    col: int = 0                                 # 站在这个区域的第几列（0 = 还没走）
    cur_ly: int | None = None                    # 站在哪一行
    moves: list[str] = field(default_factory=list)             # 走过的格子种类，按顺序
    area_moves: list[str] = field(default_factory=list)        # 这个区域里走过的格子种类
    tmp: Scratch = field(default_factory=Scratch)
    bosses: list[str | None] = field(default_factory=lambda: [None, None])   # 开局读到的区域 3 首领、最终首领
    opening_bosses: dict[int, tuple[int, str]] = field(default_factory=dict)
    opening_formation_sort: str | None = None                   # opening screen only; verify again on battle entry
    # ---- 两张清单 ----
    roster: list[int] = field(default_factory=list)            # 已加入的角色编号
    unknown_joins: int = 0                       # 加入了但没认出来的角色有几个
    borrowed: list[int] = field(default_factory=list)          # 名单里只有借来的那一张的角色（公会借的，按 NPC 版的练度算）
    roster_hands: int = -1                                    # 上次扫全时的人工接手次数
    relics: list[Any] = field(default_factory=list)            # 已有遗物：编号；名字没读出来的记 {"系列": …, "标记": …}
    hud: Hud = field(default_factory=Hud)
    synced: bool = True                          # 两张清单和地图上的数对得上
    relics_seen: bool = False                    # 这一局的遗物清单照「现在的状况」核对过（接手的一局一定要核对过才许问判断模块）
    # 快速模式：本局真实回执可领先于下一次稳定地图 HUD。只对确实记账的新条目累计差额，
    # 不能把任意名单长度差或上次 synced=True 当成这次输入已核实。
    fast_pending_chars: int = 0
    fast_pending_relics: int = 0
    fast_hud_hands: int = 0                      # 最近一次完整 HUD 核对时的人工接手次数
    # ---- 地图和路线 ----
    area_map: AreaMap | None = None
    map_source: str = ""
    route: Route | None = None
    blind: bool = False                          # 本区域按眼前能走的格子选
    resurveys: int = 0
    # ---- 战斗 ----
    fight: Fight | None = None
    team_now: list[int] | None = None             # 单队编组最近一次开打时确认的成员
    team_now_hands: int = -1
    ex_moved: bool = False                        # 首领编队可能取走了单队的特别装备
    wins: dict[str, int] = field(default_factory=lambda: {k: 0 for k in BATTLE_KINDS})
    score_wins: dict[str, int] = field(default_factory=lambda: {"normal": 0, "extreme": 0})
    losses: int = 0
    defeated_bosses: dict[int, str] = field(default_factory=dict)
    game_id: str = field(default_factory=lambda: uuid4().hex)
    game_started: float = 0.0
    game_at: float | None = None
    played_before: float | None = None
    settlement_relics: list[Any] | None = None
    settlement_recorded: bool = False
    last_page: str = ""
    # ---- 怎么结束的 ----
    retreat: bool = False                        # 决定撤退：回到地图就点「撤退（无报酬）」
    restart: bool = False                        # 撤退以后重开一局
    why: str = ""                                # 为什么撤退 / 停下
    no_answer: bool = False                      # 这一局是因为判断模块给不出队才撤退的（连续两次就停）
    ended: bool = False                          # 已经点过撤退或结算
    at_final: bool = False                       # 走到最终首领跟前了
    cleared: bool = False                        # 打完最终首领、结算了
    passes_before: int | None = None             # 出发前的通行证张数
    pass_unsure: bool = False                    # 换过日 / 中途接手：通行证张数不比了
    settled: str = ""                            # 最终首领跟前怎么定的：hold 停下等玩家 / redo 分不够撤退重打 / fight 打
    rejoin: bool = False                         # 换日、掉线以后正在走回这一局
    rejoin_taps: int = 0
    final_score: int | None = None               # 走到最终首领跟前时算的「打掉它能得多少分」
    actual_score: int | None = None              # 结算页读到的实得分
    initial_gold_chests: int | None = None    # 只记进入宝箱页时完整闭合的格；None 表示未确认

    # ---- 名单和遗物 ----
    def join(self, unit: int | None, *, borrowed: bool = False) -> None:
        """记已加入的角色和已确定的借用身份。认不出来的只记数。"""
        if unit is None:
            self.unknown_joins += 1
            self.roster_hands = -1
            return
        if borrowed:
            if unit not in self.borrowed:
                self.borrowed.append(unit)
                if unit in self.roster:
                    self.roster_hands = -1
        elif unit in self.borrowed:
            self.roster_hands = -1                            # 新加入的同名角色可能是自有版本
        if unit not in self.roster:
            if (self.synced and self.roster_hands >= 0 and not self.unknown_joins
                    and self.hud.chars is not None
                    and self.hud.chars + self.fast_pending_chars == len(self.roster)):
                self.fast_pending_chars += 1
            self.roster.append(unit)

    def gain_relic(self, relic: Any) -> None:
        """得到一件遗物：编号，或者名字没读出来时的 {"系列": …, "标记": …}。"""
        if (self.synced and self.hud.relics is not None
                and self.hud.relics + self.fast_pending_relics == len(self.relics)):
            self.fast_pending_relics += 1
        self.relics.append(relic)
        if isinstance(relic, dict):
            self.tmp.fresh_relics.append(relic)

    def name_relic(self, relic: int, series: str | None = None, marks: int | None = None) -> bool:
        """对话框上读到了一件遗物的名字。已经记过的不重复记；刚才没读出名字、只记了系列和标记数的那一件就是它 → 换成编号；
        都不是 → 新得的一件。返回 True = 清单变了。"""
        if relic in self.relics:
            return False
        for d in self.tmp.fresh_relics:
            if (series is None or d.get("系列") == series) and (marks is None or int(d.get("标记") or 0) == int(marks)):
                self.tmp.fresh_relics.remove(d)
                self.relics[next(i for i, r in enumerate(self.relics) if r is d)] = relic
                return True
        self.gain_relic(relic)
        return True

    def fast_inputs_trusted(self, hands: int) -> bool:
        """仅确认过的当前输入可在普通/极难停止搜索。领取差额只在下一次对应 HUD 读数前有效。"""
        return (not self.rejoin and self.synced and self.roster_hands >= 0
                and self.roster_hands == hands == self.fast_hud_hands
                and bool(self.roster) and not self.unknown_joins
                and len(set(self.roster)) == len(self.roster) and set(self.borrowed) <= set(self.roster)
                and self.hud.chars is not None and self.hud.chars + self.fast_pending_chars == len(self.roster)
                and self.hud.relics is not None and self.hud.relics + self.fast_pending_relics == len(self.relics)
                and self.hud.coins is not None and all(isinstance(r, int) for r in self.relics)
                and (not self.took_over or self.relics_seen))

    def invalidate_fast_inputs(self) -> None:
        self.roster_hands = self.fast_hud_hands = -1
        self.fast_pending_chars = self.fast_pending_relics = 0

    def relics_trusted(self) -> bool:
        """遗物清单能不能拿去问判断模块：每一件都有编号、件数和地图上的数一样；接手的一局还得照「现在的状况」核对过。"""
        if any(not isinstance(r, int) for r in self.relics):
            return False
        if self.took_over and not self.relics_seen:
            return False
        return self.hud.relics is None or self.hud.relics == len(self.relics)

    def check_counts(self) -> bool:
        """拿地图上的角色数、遗物数对账。对不上（或者没读出来）返回 False：流程要把名单和遗物重读一遍。"""
        chars_ok = self.hud.chars is not None and self.hud.chars == len(self.roster) + self.unknown_joins
        relics_ok = self.hud.relics is not None and self.hud.relics == len(self.relics)
        self.synced = chars_ok and relics_ok
        return self.synced

    def joined_count(self) -> int:
        """加入人数（公主魅惑、缚誓玫瑰按它算）：以地图上的数为准，没读出来用名单的。"""
        return self.hud.chars if self.hud.chars is not None else len(self.roster) + self.unknown_joins

    # ---- 走到哪了 ----
    def enter_area(self, area: int) -> None:
        self.area, self.col, self.cur_ly, self.area_map, self.route = area, 0, None, None, None
        self.map_source = ""
        self.area_moves, self.blind, self.resurveys = [], False, 0

    def step_on(self, kind: str, ly: int | None) -> None:
        """走上了一格。"""
        self.moves.append(kind)
        self.area_moves.append(kind)
        self.col += 1
        self.cur_ly = ly

    def want_retreat(self, why: str, restart: bool) -> None:
        self.retreat, self.why, self.restart = True, why, restart

    def snapshot(self) -> dict[str, Any]:
        """写进日志用：现在的状态（地图和路线只留摘要）。"""
        out = asdict(self)
        out["area_map"] = None if self.area_map is None else {"area": self.area_map.area, "cols": self.area_map.last}
        out["route"] = None if self.route is None else {"path": self.route.path, "value": self.route.value, "ok": self.route.ok}
        return out


@dataclass
class LapResult:
    """一局怎么结束的（外圈按它决定重开、接着打下一局还是停下）。"""
    ok: bool = True                              # 没出岔子（通行证对得上）
    cleared: bool = False
    at_final: bool = False
    restart: bool = False
    hold: bool = False                           # 停在最终首领跟前等玩家（没勾「使用门票」）
    why: str = ""
    pass_note: str = ""
    seconds: float = 0.0
    score: int | None = None
    actual_score: int | None = None
    state: dict[str, Any] = field(default_factory=dict)

"""游戏资料：黎明界要用的几张表（关卡和敌人、遗物、公会、角色、阿尔法强化、NPC 练度），出自国服数据库。

数据库就是 PCRCalculator 自己下载、自己更新的那一份（它的缓存目录里的 prod<版本>.db），所以和模拟用的是同一版数据。
读出来以后存一份快照（JSON）在新龙娘pcr 的数据文件夹里：没装 PCRCalculator 的电脑、或者模拟程序起不来时用快照。
这里只读数据，不改数据库；表名、列名一律按名字取（这个库的列顺序是乱的）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = {1: "normal", 2: "extreme", 3: "boss"}          # labyrinth_quest_data.quest_type
KIND_CN = {"normal": "普通战斗", "extreme": "极难战斗", "boss": "首领战"}
SNAPSHOT_FORMAT = 2
EX_FORMAT = 7                                     # 资料读法的版本（旧快照低于它就重读数据库）：2 = 特别装备主属性、词条、强化上限都读了；3 = 公会成员；4 = 公主庆典角色；
                                                  # 5 = 公会成员按公会名对（黎明界的公会编号和游戏公会表的编号不是同一套，2026-12-03 用户指出对错了）；
                                                  # 6 = 公主庆典（fes）角色照游戏自己的表 labyrinth_unit_highlighting（2026-12-03 用户：开局没有 fes 角色）；
                                                  # 7 = 会召唤、会变身的技能，带战斗技能的遗物（热身要把它们都放一遍，见 sim/simulator.py 的热身）
FES_FALLBACK = (106801, 107101, 106101, 107001)   # 旧快照没有那张表时：菈比莉斯塔、克莉丝提娜、矛依未、似似花 + 18 开头的 + 按扭蛋说明推的
SUMMON, MODE_CHANGE = 15, 14                      # skill_action.action_type：召唤、变身（PCRCalculator 的 eActionType.SUMMON / MODE_CHANGE）
MODE_RELEASE = 3                                  # 变身的 action_detail_1 = 3 是「解除变身」，不读新资源
RELIC_SKILL_EFFECT = 1                            # labyrinth_relic_effect.effect_type = 1：遗物效果是一个战斗技能（PCRCalculator 的 BattleSkillEffectType）


@dataclass(frozen=True)
class Enemy:
    id: int
    name: str
    unit: int                     # 模型编号（unit_id）
    hp: int


@dataclass(frozen=True)
class Quest:
    id: int
    kind: str                     # normal / extreme / boss
    area: int                     # 第几区域（1～5）
    wave_group: int
    enemies: tuple[Enemy, ...]    # 按 enemy_id_1～5 的顺序
    reward_id: int = 0            # 普通和极难关卡：难度 × 100 + 层 × 10 + 奖励类型
    limit_time: int = 90

    @property
    def main(self) -> Enemy:
        """首领战的主敌人：编号和波次编号一样的那个（同一波次有两条关卡记录时，关卡编号对不上主敌人）；没有就取血最多的。"""
        for e in self.enemies:
            if e.id == self.wave_group:
                return e
        return max(self.enemies, key=lambda e: e.hp)


@dataclass(frozen=True)
class Relic:
    id: int
    name: str
    rarity: int
    mark: int                     # 系列编号（1 加速、2 削弱、3 暴击、4 强化、5 守备）
    mark_count: int
    price: int
    effect: str


@dataclass(frozen=True)
class Guild:
    id: int
    name: str
    master: int                   # 会长的角色编号
    start_relic: int              # 出发时带的遗物
    add_relic: int                # 解锁后追加的遗物
    members: tuple[int, ...] = ()  # 公会成员的角色编号（guild 表 member1～30 + guild_additional_member，角色编号 = 成员号 × 100 + 1）


@dataclass(frozen=True)
class Unit:
    id: int
    name: str
    atk_type: int                 # 1 物理、2 魔法
    search_area_width: int        # 站位（越小越靠前）
    roles: tuple[str, ...]        # 职能（攻击型、坦克型……）
    start_time: str
    playable: bool = False        # 玩家能拥有的角色（unit_rarity 里有它的星级数据）
    ue1: bool = False             # 有专武 1
    ue2: bool = False             # 有专武 2
    six: bool = False             # 能开六星
    talent: int = 0               # 属性（1 火、2 水、3 风、4 光、5 暗；0 = 不知道）


@dataclass(frozen=True)
class NpcBuild:
    """黎明界里没有这个角色时借来的 NPC 练度（labyrinth_npc_unit_enhance_data）。"""
    level: int
    rarity: int
    rank: int
    equip: tuple[int, ...]        # 6 个装备格：1 = 装着（强化 0），0 = 没装
    unique1: int
    unique2: int


EX_PARAMS = ("hp", "atk", "def", "magic_str", "magic_def", "physical_critical", "magic_critical", "dodge", "life_steal",
             "wave_hp_recovery", "wave_energy_recovery", "physical_penetrate", "magic_penetrate", "energy_recovery_rate",
             "hp_recovery_rate", "energy_reduce_rate", "accuracy")     # 第几个 = 参数编号 − 1（游戏里的 eParamType）


@dataclass(frozen=True)
class ExItem:
    """一种特别装备（EX 装备，ex_equipment_data）。category：101～110 武器、201～204 防具、301～305 饰品（第几个槽 = category // 100）。
    main：主属性 ((参数编号, 强化 0 级的值, 满级的值), …)，比例类的值是万分之几（267 = 2.67%）；level_max：这个稀有度强化到几级。
    subs：词条能出的属性，顺序和 PCRCalculator 的一样（请求里「第几项」就是这里的下标）：((参数编号, (五档的值)), …)。"""
    id: int
    name: str
    rarity: int
    category: int
    main: tuple = ()
    level_max: int = 0
    subs: tuple = ()
    skill: int = 0


@dataclass(frozen=True)
class UnitTrainingLimit:
    rank: int
    gear: tuple[int, ...]  # -1 表示普通装备槽尚未开放


@dataclass
class GameData:
    version: str                                  # 国服数据版本（例 202611302102）
    quests: dict[int, Quest] = field(default_factory=dict)
    relics: dict[int, Relic] = field(default_factory=dict)
    marks: dict[int, str] = field(default_factory=dict)          # 系列编号 → 「加速」
    guilds: dict[str, Guild] = field(default_factory=dict)       # 公会名（去掉换行）→ 公会
    units: dict[int, Unit] = field(default_factory=dict)
    enhance_nodes: tuple[int, ...] = ()
    npc: dict[int, NpcBuild] = field(default_factory=dict)       # 角色编号 → NPC 练度
    story_links: dict[int, tuple[int, ...]] = field(default_factory=dict)   # 角色 → 剧情加成算到它头上的那几个角色（同一角色的各个版本）
    talent_nodes: dict[int, tuple[int, int]] = field(default_factory=dict)  # 公主骑士属性技能节点 → (第几页, 最高等级)
    master_nodes: dict[int, int] = field(default_factory=dict)              # 大师技能节点 → 最高等级
    mastery_ids: tuple[int, ...] = ()                                       # 职能精通的全部 mastery_id（8 个职能 × 4 个槽）
    # 公主骑士「强化详情」对账用：每一页属性技能全点满时、每个大师技能节点各给五个属性加多少（参数编号 → 数）
    talent_bonus: dict[int, dict[int, dict[int, int]]] = field(default_factory=dict)   # 页 → 属性 → 参数 → 合计
    master_bonus: tuple[dict[int, dict[int, int]], ...] = ()                            # 按节点顺序：属性 → 参数 → 数
    ex_items: dict[int, ExItem] = field(default_factory=dict)                       # 特别装备的种类（编号 → 名字、稀有度、类别）
    ex_slots: dict[int, tuple[int, int, int]] = field(default_factory=dict)         # 角色 → 三个 EX 槽各能装哪一类
    ex_format: int = 0                            # 特别装备这几项是按哪一版读的（EX_FORMAT；旧快照是 0：没有 EX，或者只有名字和种类）
    festival: tuple[int, ...] = ()                # 公主庆典的角色：按公主庆典扭蛋的说明推的【推】（旧的办法，只在没有 fes 时兜底）
    fes: tuple[int, ...] = ()                     # 公主庆典（fes）角色：游戏自己的表 labyrinth_unit_highlighting（开局不能选；「公主庆典」印记的池子）

    training_limits: dict[str, int] = field(default_factory=dict)
    unit_training: dict[int, UnitTrainingLimit] = field(default_factory=dict)
    mastery_limits: dict[int, tuple[int, int]] = field(default_factory=dict)
    mark_thresholds: dict[int, tuple[int, ...]] = field(default_factory=dict)
    lazy: dict[int, tuple[tuple[int, int], ...]] = field(default_factory=dict)
    enemy_lazy: dict[int, tuple[tuple[int, int, int], ...]] = field(default_factory=dict)
    skill_relics: tuple[int, ...] = ()
    relic_scaling: dict[int, tuple[tuple[int, int, int], ...]] | None = None
    unit_roles: dict[int, int] = field(default_factory=dict)
    unit_talents: dict[int, tuple[int, ...]] = field(default_factory=dict)

    def fes_units(self) -> frozenset[int]:
        """公主庆典（fes）角色。有游戏自己的表就照表；旧快照没有时，用 4 个手写的限定角色 + 18 开头的（公主版、双人三人）+ 按扭蛋说明推的。"""
        if self.fes:
            return frozenset(int(u) for u in self.fes)
        return frozenset(set(self.festival) | set(FES_FALLBACK) | {u for u in self.units if u // 10000 == 18})

    # ---------------------------------------------------------------- 查表
    def quests_of(self, kind: str, area: int | None = None) -> list[Quest]:
        return [q for q in self.quests.values() if q.kind == kind and (area is None or q.area == area)]

    def quests_for(self, kind: str, area: int, difficulty: int) -> list[Quest]:
        """这一难度、这一层会出现的关卡（照 PCRCalculator 桌面版选关的规则）。
        普通和极难：按 reward_id 认层和难度，难度 1～5 共用同一批关卡，难度 6 起各有各的。
        首领：这一层的首领波次按编号排好，难度 1、2 共用前 5 个，之后每个难度往后数 5 个；同一波次有两条关卡记录时取编号小的。"""
        if kind == "boss":
            waves = sorted({q.wave_group for q in self.quests.values() if q.kind == "boss" and q.area == area})
            skip = max(0, difficulty - 2) * 5
            picked = waves[skip:skip + 5]
            first = {}
            for q in sorted(self.quests.values(), key=lambda q: q.id):
                if q.kind == "boss" and q.wave_group in picked:
                    first.setdefault(q.wave_group, q)
            return [first[w] for w in picked if w in first]
        out = []
        for q in sorted(self.quests.values(), key=lambda q: q.id):
            if q.kind != kind or q.reward_id <= 0 or q.reward_id // 10 % 10 != area:
                continue
            qd = q.reward_id // 100
            if (1 <= qd <= 5) if difficulty <= 5 else qd == difficulty:
                out.append(q)
        return out

    def guild_relics(self, guild: str, extra: bool) -> list[int]:
        g = self.guilds.get(guild)
        if g is None:
            return []
        return [g.start_relic] + ([g.add_relic] if extra else [])

    def relic_strength(self, inventory: list) -> dict[str, dict[str, int]] | None:
        thresholds = self.mark_thresholds
        # 旧快照没有保存门槛，这个版本的国服主表已核对过。
        if not thresholds and self.version == "202611302102":
            thresholds = {mark: (4, 9, 15) for mark in range(1, 6)}
        if not self.marks or self.marks.keys() != thresholds.keys():
            return None
        totals = dict.fromkeys(self.marks.values(), 0)
        for item in inventory:
            relic = self.relics.get(item) if isinstance(item, int) else None
            if relic is not None:
                series, marks = self.marks.get(relic.mark), relic.mark_count
            elif isinstance(item, dict):
                series, marks = item.get("系列"), item.get("标记")
            else:
                return None
            if series not in totals or not isinstance(marks, int):
                return None
            totals[series] += marks
        return {series: {"marks": totals[series], "level": sum(totals[series] >= n for n in thresholds[mark])}
                for mark, series in self.marks.items()}

    # ---------------------------------------------------------------- 快照
    def to_json(self) -> str:
        d = {"format": SNAPSHOT_FORMAT, "version": self.version,
             "quests": [asdict(q) for q in self.quests.values()], "relics": [asdict(r) for r in self.relics.values()],
             "marks": self.marks, "mark_thresholds": self.mark_thresholds, "guilds": [asdict(g) for g in self.guilds.values()],
             "units": [asdict(u) for u in self.units.values()], "enhance_nodes": list(self.enhance_nodes),
             "npc": {str(k): asdict(v) for k, v in self.npc.items()}, "festival": list(self.festival), "fes": list(self.fes),
             "story_links": {str(k): list(v) for k, v in self.story_links.items()},
             "talent_nodes": {str(k): list(v) for k, v in self.talent_nodes.items()},
             "master_nodes": {str(k): v for k, v in self.master_nodes.items()}, "mastery_ids": list(self.mastery_ids),
             "talent_bonus": {str(p): {str(e): {str(k): v for k, v in m.items()} for e, m in els.items()} for p, els in self.talent_bonus.items()},
             "master_bonus": [{str(e): {str(k): v for k, v in m.items()} for e, m in node.items()} for node in self.master_bonus],
             "ex_items": [asdict(x) for x in self.ex_items.values()],
             "ex_slots": {str(k): list(v) for k, v in self.ex_slots.items()}, "ex_format": self.ex_format,
             "training_limits": self.training_limits,
             "lazy": self.lazy, "enemy_lazy": self.enemy_lazy, "skill_relics": self.skill_relics,
             "relic_scaling": self.relic_scaling, "unit_roles": self.unit_roles, "unit_talents": self.unit_talents,
             "unit_training": {str(k): [v.rank, list(v.gear)] for k, v in self.unit_training.items()},
             "mastery_limits": {str(k): list(v) for k, v in self.mastery_limits.items()}}
        return json.dumps(d, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> "GameData":
        d = json.loads(text)
        if d.get("format") != SNAPSHOT_FORMAT:
            raise ValueError(f"游戏资料快照格式 {d.get('format')} 不认识")
        quests = {}
        for q in d["quests"]:
            enemies = tuple(Enemy(**e) for e in q.pop("enemies"))
            quests[q["id"]] = Quest(enemies=enemies, **q)
        return cls(version=str(d["version"]), quests=quests,
                   relics={r["id"]: Relic(**r) for r in d["relics"]},
                   marks={int(k): v for k, v in d["marks"].items()},
                   mark_thresholds={int(k): tuple(v) for k, v in d.get("mark_thresholds", {}).items()},
                   guilds={g["name"]: Guild(**{**g, "members": tuple(g.get("members", ()))}) for g in d["guilds"]},
                   units={u["id"]: Unit(**{**u, "roles": tuple(u["roles"])}) for u in d["units"]},
                   enhance_nodes=tuple(d["enhance_nodes"]),
                   npc={int(k): NpcBuild(**{**v, "equip": tuple(v["equip"])}) for k, v in d["npc"].items()},
                   festival=tuple(int(u) for u in d.get("festival", ())),
                   fes=tuple(int(u) for u in d.get("fes", ())),
                   story_links={int(k): tuple(v) for k, v in d.get("story_links", {}).items()},
                   talent_nodes={int(k): (int(v[0]), int(v[1])) for k, v in d.get("talent_nodes", {}).items()},
                   master_nodes={int(k): int(v) for k, v in d.get("master_nodes", {}).items()},
                   mastery_ids=tuple(d.get("mastery_ids", ())),
                   talent_bonus={int(p): {int(e): {int(k): int(v) for k, v in m.items()} for e, m in els.items()}
                                 for p, els in d.get("talent_bonus", {}).items()},
                   master_bonus=tuple({int(e): {int(k): int(v) for k, v in m.items()} for e, m in node.items()}
                                      for node in d.get("master_bonus", [])),
                   ex_items={int(x["id"]): ExItem(**{**x, "main": tuple(tuple(m) for m in x.get("main", ())),
                                                      "subs": tuple((int(a), tuple(v)) for a, v in x.get("subs", ()))})
                             for x in d.get("ex_items", [])},
                   ex_slots={int(k): tuple(v) for k, v in d.get("ex_slots", {}).items()},
                   ex_format=int(d.get("ex_format", 0) or 0), training_limits=d.get("training_limits", {}),
                   lazy={int(k): tuple(tuple(x) for x in v) for k, v in d.get("lazy", {}).items()},
                   enemy_lazy={int(k): tuple(tuple(x) for x in v) for k, v in d.get("enemy_lazy", {}).items()},
                   skill_relics=tuple(d.get("skill_relics", ())),
                   relic_scaling=None if d.get("relic_scaling") is None else {
                       int(k): tuple(tuple(effect) for effect in effects) for k, effects in d["relic_scaling"].items()},
                   unit_roles={int(k): v for k, v in d.get("unit_roles", {}).items()},
                   unit_talents={int(k): tuple(v) for k, v in d.get("unit_talents", {}).items()},
                   unit_training={int(k): UnitTrainingLimit(v[0], tuple(v[1])) for k, v in d.get("unit_training", {}).items()},
                   mastery_limits={int(k): tuple(v) for k, v in d.get("mastery_limits", {}).items()})

    def ex_complete(self) -> bool:
        """特别装备是按现在这一版读的（主属性、词条都有）。旧快照里没有 EX、或者只有名字和种类：数据库在就该重读。"""
        return self.ex_format >= EX_FORMAT

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "GameData":
        return cls.from_json(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 从数据库读

def _rows(c: sqlite3.Connection, sql: str, *args) -> list[sqlite3.Row]:
    return c.execute(sql, args).fetchall()


def read_db(db: Path, version: str) -> GameData:
    """从国服数据库读出黎明界要用的表。数据库只读打开。"""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        units = _units(c)
        quests = _quests(c)
        lazy, enemy_lazy = _lazy(c, units, quests)
        training, unit_training = _training_limits(c, units)
        mastery_limits = {r[0]: (r[1], r[2]) for r in _rows(c, "select mastery_id,max(slot_level),max(enhance_level) "
                                                          "from unit_role_mastery_level group by mastery_id")}
        talents: dict[int, list[int]] = {}
        for unit, talent in _rows(c, "select unit_id, talent_id from unit_talent"):
            talents.setdefault(unit, []).append(talent)
        return GameData(version=str(version), quests=quests, relics=_relics(c), marks=_marks(c),
                        mark_thresholds=_mark_thresholds(c),
                        guilds=_guilds(c), units=units, enhance_nodes=_nodes(c), npc=_npc(c), story_links=_story_links(c),
                        talent_nodes=_talent_nodes(c), master_nodes=_master_nodes(c), mastery_ids=_mastery_ids(c),
                        talent_bonus=_talent_bonus(c), master_bonus=_master_bonus(c), ex_items=_ex_items(c), ex_slots=_ex_slots(c),
                        ex_format=EX_FORMAT, festival=_festival(c, units), fes=_fes(c), training_limits=training,
                        unit_training=unit_training, mastery_limits=mastery_limits,
                        lazy=lazy, enemy_lazy=enemy_lazy, skill_relics=_skill_relics(c), relic_scaling=_relic_scaling(c),
                        unit_roles=dict(_rows(c, "select unit_id, unit_role_id from unit_role_data")),
                        unit_talents={u: tuple(ids) for u, ids in talents.items()})
    finally:
        c.close()


def _training_limits(c: sqlite3.Connection, units: dict[int, Unit]) -> tuple[dict[str, int], dict[int, UnitTrainingLimit]]:
    """国服满练。等级经验表最后一行是上限后的占位；品级和开放槽直接用角色装备表。"""
    level = c.execute("select max(unit_level) - 1 from experience_unit").fetchone()[0]
    attribute = c.execute("select max(talent_level) from experience_talent_level").fetchone()[0]
    unique = dict(_rows(c, "select equip_slot,max(enhance_level) from unique_equipment_enhance_data group by equip_slot"))
    equipment = dict(_rows(c, "select d.equipment_id,coalesce(e.stars,0) from equipment_data d left join "
                              "(select promotion_level,max(equipment_enhance_level) as stars from equipment_enhance_data group by promotion_level) e "
                              "on e.promotion_level=d.promotion_level"))
    slots = ",".join(f"p.equip_slot_{i}" for i in range(1, 7))
    rows = _rows(c, f"select p.unit_id,p.promotion_level,{slots} from unit_promotion p join "
                    "(select unit_id,max(promotion_level) as rank from unit_promotion group by unit_id) m "
                    "on p.unit_id=m.unit_id and p.promotion_level=m.rank")
    builds = {uid: UnitTrainingLimit(rank, tuple(equipment.get(eid, -1) if eid not in (0, 999999) else -1 for eid in gear))
              for uid, rank, *gear in rows if uid in units and units[uid].playable}
    return {"level": level or 0, "rank": max((v.rank for v in builds.values()), default=0),
            "uniqueEqLv": unique.get(1, 0), "uniqueEq2Lv": unique.get(2, 0),
            "equip": max(equipment.values(), default=0), "attribute": attribute or 0}, builds


def _quests(c: sqlite3.Connection) -> dict[int, Quest]:
    enemies = {r["enemy_id"]: Enemy(r["enemy_id"], r["name"], r["unit_id"], int(r["hp"]))
               for r in _rows(c, "select enemy_id, name, unit_id, hp from labyrinth_enemy_parameter")}
    waves = {r["wave_group_id"]: [r[f"enemy_id_{i}"] for i in range(1, 6)]
             for r in _rows(c, "select * from labyrinth_wave_group_data")}
    out = {}
    for r in _rows(c, "select quest_id, quest_type, wave_group_id, limit_time, reward_id from labyrinth_quest_data"):
        kind = KINDS.get(r["quest_type"])
        ids = [e for e in waves.get(r["wave_group_id"], []) if e]
        if kind is None or not ids or any(e not in enemies for e in ids):
            continue
        qid = r["quest_id"]
        out[qid] = Quest(qid, kind, qid // 100000 % 10, r["wave_group_id"], tuple(enemies[e] for e in ids),
                         int(r["reward_id"] or 0), int(r["limit_time"] or 90))
    return out


def _relics(c: sqlite3.Connection) -> dict[int, Relic]:
    return {r["relic_id"]: Relic(r["relic_id"], r["name"], r["rarity"], r["relic_mark_id"], r["relic_mark_count"],
                                 r["price"], _text(r["effect_description"]))
            for r in _rows(c, "select * from labyrinth_relic")}


def _relic_scaling(c: sqlite3.Connection) -> dict[int, tuple[tuple[int, int, int], ...]] | None:
    effects = {r[0]: (r[1], r[2], r[3]) for r in _rows(c, "select effect_id,effect_value_2,effect_value_3,effect_value_4 "
               "from labyrinth_relic_effect where effect_type=14 and effect_value_2<>0 and effect_value_3<>0")}
    groups = {r[0]: tuple(effects[i] for i in tuple(r)[1:] if i in effects) for r in
              _rows(c, "select effect_group_id,effect_id_1,effect_id_2,effect_id_3,effect_id_4,effect_id_5 "
                       "from labyrinth_relic_effect_group")}
    if not groups:
        return None
    return {r[0]: groups[r[1]] for r in _rows(c, "select relic_id,effect_group_id from labyrinth_relic") if r[1] in groups}


def _marks(c: sqlite3.Connection) -> dict[int, str]:
    return {r["relic_mark_id"]: r["relic_mark_title"] for r in _rows(c, "select * from labyrinth_relic_mark_series")}


def _mark_thresholds(c: sqlite3.Connection) -> dict[int, tuple[int, ...]]:
    if not _rows(c, "select name from sqlite_master where name='labyrinth_relic_mark_effect'"):
        return {}
    values: dict[int, list[int]] = {}
    for mark, count in _rows(c, "select relic_mark_id,trigger_count from labyrinth_relic_mark_effect order by trigger_count"):
        values.setdefault(mark, []).append(count)
    return {mark: tuple(counts) for mark, counts in values.items()}


def _guilds(c: sqlite3.Connection) -> dict[str, Guild]:
    """黎明界能选的 10 个公会（labyrinth_enter_guild）。成员从游戏的公会表（guild + guild_additional_member）取：
    两张表的公会编号不是同一套（黎明界 1～10，游戏公会表 1～22，只有美食殿堂、破晓之星碰巧一样），所以按公会名对；
    名字对不上时，找会长（guild_master × 100 + 1）是黎明界写的会长、或者成员里有这个会长的那个公会。"""
    start = {r["reward_group_id"]: r["reward_id"]
             for r in _rows(c, "select reward_group_id, reward_id from labyrinth_enter_reward where reward_type = 26")}
    members: dict[int, list[int]] = {}
    names: dict[int, str] = {}
    masters: dict[int, int] = {}
    for table in ("guild", "guild_additional_member"):
        try:
            rows = _rows(c, f"select * from {table}")
        except sqlite3.Error:
            continue
        for r in rows:
            gid = int(r["guild_id"])
            got = members.setdefault(gid, [])
            if table == "guild":
                names[gid] = _bare(_text(r["guild_name"]) if "guild_name" in r.keys() else "")
                if "guild_master" in r.keys() and r["guild_master"]:
                    masters[gid] = int(r["guild_master"]) * 100 + 1
            for i in range(1, 31):
                key = f"member{i}"
                if key in r.keys() and r[key]:
                    uid = int(r[key]) * 100 + 1
                    if uid not in got:
                        got.append(uid)
    by_name = {n: gid for gid, n in names.items() if n}
    out = {}
    for r in _rows(c, "select * from labyrinth_enter_guild"):
        name = _text(r["guild_name"]).replace("\n", "")
        master = int(r["guild_master_id"] or 0)
        gid = by_name.get(_bare(name))
        if gid is None:
            gid = next((g for g, m in masters.items() if m == master), None)
        if gid is None:
            gid = next((g for g, us in members.items() if master in us and names.get(g)), None)
        out[name] = Guild(r["guild_id"], name, r["guild_master_id"], start.get(r["reward_group_id"], 0), r["add_relic_id"],
                          tuple(members.get(gid, ())) if gid is not None else ())
    return out


def _bare(name: str) -> str:
    """公会名去掉换行和空白，用来在两张表之间对名字。"""
    return re.sub(r"\s+", "", str(name or ""))


def _units(c: sqlite3.Connection) -> dict[int, Unit]:
    """角色。能拥有的 = unit_rarity 里有星级数据的；专武看 unit_unique_equipment 的槽位；六星看有没有 6 星的数据。"""
    role_name = {r["unit_role_id"]: r["unit_role_name"] for r in _rows(c, "select * from unit_role_type")}
    roles: dict[int, list[str]] = {}
    for r in _rows(c, "select unit_id, unit_role_id from unit_role_data"):
        roles.setdefault(r["unit_id"], []).append(role_name.get(r["unit_role_id"], str(r["unit_role_id"])))
    rarities: dict[int, set[int]] = {}
    for r in _rows(c, "select unit_id, rarity from unit_rarity"):
        rarities.setdefault(r["unit_id"], set()).add(r["rarity"])
    ue: dict[int, set[int]] = {}
    for r in _rows(c, "select unit_id, equip_slot from unit_unique_equipment where equip_id > 0"):
        ue.setdefault(r["unit_id"], set()).add(r["equip_slot"])
    talent = {r["unit_id"]: r["talent_id"] for r in _rows(c, "select unit_id, talent_id from unit_talent")}
    return {r["unit_id"]: Unit(r["unit_id"], r["unit_name"], r["atk_type"], r["search_area_width"],
                               tuple(roles.get(r["unit_id"], ())), r["start_time"] or "", r["unit_id"] in rarities,
                               1 in ue.get(r["unit_id"], ()), 2 in ue.get(r["unit_id"], ()), 6 in rarities.get(r["unit_id"], ()),
                               int(talent.get(r["unit_id"], 0) or 0))
            for r in _rows(c, "select unit_id, unit_name, atk_type, search_area_width, start_time from unit_data "
                              "where unit_id < 200000")}


def _days(text: str) -> int:
    m = re.match(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", str(text or ""))
    if not m:
        return 0
    from datetime import date
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).toordinal()
    except ValueError:
        return 0


def _festival(c: sqlite3.Connection, units: dict[int, "Unit"]) -> tuple[int, ...]:
    """公主庆典的角色【推】：数据库里没有「庆典」标记。公主庆典扭蛋说明里写的「某某」登场，而且这个角色就是这次扭蛋前后
    （14 天内）登场的，才算庆典角色（说明里也会提到常驻的老角色，那些不算）；同名的有几个版本时，取登场时间最近的那个。"""
    try:
        rows = _rows(c, "select gacha_name, description, start_time from gacha_data where gacha_name like '%公主庆典%'")
    except sqlite3.Error:
        return ()
    by_name: dict[str, list] = {}
    for u in units.values():
        if u.playable:
            by_name.setdefault(u.name, []).append(u)
    out: set[int] = set()
    for r in rows:
        when = _days(r["start_time"])
        for name in re.findall(r"「([^」]+)」", _text(r["description"] or "")):
            cands = by_name.get(name)
            if cands:
                best = min(cands, key=lambda u: (abs(_days(u.start_time) - when), u.id))
                if when and abs(_days(best.start_time) - when) <= 14:
                    out.add(best.id)
    return tuple(sorted(out))


def _fes(c: sqlite3.Connection) -> tuple[int, ...]:
    """公主庆典（fes）角色：labyrinth_unit_highlighting（国服 11-13 的库里 32 个：公主版、双人三人角色、克莉丝提娜、菈比莉斯塔、
    矛依未、似似花、爱梅斯、兰法……和「公主庆典」扭蛋的限定角色一一对得上）。表不在返回空的，调用的地方用旧办法兜底。"""
    try:
        return tuple(sorted(int(r["unit_id"]) for r in _rows(c, "select unit_id from labyrinth_unit_highlighting")))
    except sqlite3.Error:
        return ()


def _nodes(c: sqlite3.Connection) -> tuple[int, ...]:
    return tuple(r["node_id"] for r in _rows(c, "select node_id from labyrinth_enhance_node order by node_id"))


def _npc(c: sqlite3.Connection) -> dict[int, NpcBuild]:
    builds = {}
    for r in _rows(c, "select * from labyrinth_npc_unit_enhance_data"):
        builds[r["enhance_id"]] = NpcBuild(r["unit_level"], r["rarity"], r["promotion_level"],
                                           tuple(r[f"equipment_slot_{i}"] for i in range(1, 7)),
                                           r["unique_equipment_level_1"], r["unique_equipment_level_2"])
    return {r["unit_id"]: builds[r["enhance_id"]] for r in _rows(c, "select unit_id, enhance_id from labyrinth_npc_unit_data")
            if r["enhance_id"] in builds}


def _story_links(c: sqlite3.Connection) -> dict[int, tuple[int, ...]]:
    """角色剧情（chara_story_status）：剧情的主人 = story_id // 1000 * 100 + 1，chara_id_1～20 是吃这段剧情加成的角色
    （4 位的角色号，× 100 + 1 是角色编号）。和 PCRCalculator 读剧情加成的办法一样。"""
    out: dict[int, list[int]] = {}
    for r in _rows(c, "select * from chara_story_status"):
        owner = r["story_id"] // 1000 * 100 + 1
        links = out.setdefault(owner, [])
        for i in range(1, 21):
            cid = r[f"chara_id_{i}"] if f"chara_id_{i}" in r.keys() else 0
            if cid and cid * 100 + 1 not in links:
                links.append(cid * 100 + 1)
    return {k: tuple(v) for k, v in out.items()}


def _levels(r: sqlite3.Row) -> int:
    """一个节点最高几级：enhance_level_id_1～5 里不是 0 的个数。"""
    return sum(1 for i in range(1, 6) if r[f"enhance_level_id_{i}"])


def _talent_nodes(c: sqlite3.Connection) -> dict[int, tuple[int, int]]:
    return {r["node_id"]: (r["page_num"], _levels(r)) for r in _rows(c, "select * from talent_skill_node")}


def _master_nodes(c: sqlite3.Connection) -> dict[int, int]:
    return {r["node_id"]: _levels(r) for r in _rows(c, "select * from team_skill_node order by node_id")}


def _mastery_ids(c: sqlite3.Connection) -> tuple[int, ...]:
    """职能精通的槽：slot_id 从 1 起的才是真的槽（还有一条 99999，没有任何等级数据）。"""
    return tuple(r["mastery_id"] for r in _rows(c, "select mastery_id from unit_role_mastery_id where slot_id > 0 order by mastery_id"))


def _bonus_rows(c: sqlite3.Connection, level_table: str, data_table: str) -> tuple[dict[int, list[int]], dict[int, list[tuple[int, int, set[int]]]]]:
    levels = {r["enhance_level_id"]: [r[f"enhance_id_{i}"] for i in range(1, 6) if r[f"enhance_id_{i}"]]
              for r in _rows(c, f"select * from {level_table}")}
    data: dict[int, list[tuple[int, int, set[int]]]] = {}
    for r in _rows(c, f"select * from {data_table}"):
        data.setdefault(r["enhance_id"], []).append((r["parameter_type"], r["enhance_value"],
                                                      {r[f"talent_id_{i}"] for i in range(1, 6)} - {0}))
    return levels, data


def _add(into: dict[int, dict[int, int]], level_id: int, levels: dict, data: dict) -> None:
    for eid in levels.get(level_id, []):
        for param, value, elements in data.get(eid, []):
            for e in elements:
                into.setdefault(e, {})
                into[e][param] = into[e].get(param, 0) + int(value)


def _talent_bonus(c: sqlite3.Connection) -> dict[int, dict[int, dict[int, int]]]:
    """每一页属性技能全点满时的加成合计。每级的数是到这一级为止的合计（不是这一级多加的），所以只取最高一级那一条。"""
    levels, data = _bonus_rows(c, "talent_skill_enhance_level", "talent_skill_enhance_data")
    out: dict[int, dict[int, dict[int, int]]] = {}
    for r in _rows(c, "select * from talent_skill_node"):
        top = _levels(r)
        if top:
            _add(out.setdefault(r["page_num"], {}), r[f"enhance_level_id_{top}"], levels, data)
    return out


def _master_bonus(c: sqlite3.Connection) -> tuple[dict[int, dict[int, int]], ...]:
    """大师技能按节点顺序（一条链，节点编号就是先后）每个节点满级时的加成。"""
    levels, data = _bonus_rows(c, "team_skill_enhance_level", "team_skill_enhance_data")
    out = []
    for r in _rows(c, "select * from team_skill_node order by node_id"):
        node: dict[int, dict[int, int]] = {}
        top = _levels(r)
        if top:
            _add(node, r[f"enhance_level_id_{top}"], levels, data)
        out.append(node)
    return tuple(out)


def _text(s: object) -> str:
    """数据库里的换行写成了两个字符「\\n」。"""
    return str(s or "").replace("\\n", "\n")


def _ex_items(c: sqlite3.Connection) -> dict[int, ExItem]:
    """特别装备的种类。词条按 ex_equipment_sub_status_group → ex_equipment_sub_status 拼（和 PCRCalculator 读的一样：
    一件装备的几组按表里的先后、一组里的属性按表里的先后，排出「第几项」）。"""
    try:
        rows = _rows(c, "select * from ex_equipment_data")
    except sqlite3.Error:                         # 旧的数据库没有特别装备
        return {}
    level_max: dict[int, int] = {}
    groups: dict[int, list[int]] = {}
    statuses: dict[int, list[tuple[int, tuple[int, ...]]]] = {}
    try:
        for r in _rows(c, "select rarity, enhance_level from ex_equipment_enhance_data"):
            level_max[int(r["rarity"])] = max(level_max.get(int(r["rarity"]), 0), int(r["enhance_level"]))
        for r in _rows(c, "select ex_equipment_id, group_id from ex_equipment_sub_status_group"):
            groups.setdefault(int(r["ex_equipment_id"]), []).append(int(r["group_id"]))
        for r in _rows(c, "select group_id, status, value_1, value_2, value_3, value_4, value_5 from ex_equipment_sub_status"):
            statuses.setdefault(int(r["group_id"]), []).append(
                (int(r["status"]), tuple(int(r[f"value_{i}"]) for i in range(1, 6))))
    except sqlite3.Error:
        pass
    out: dict[int, ExItem] = {}
    for r in rows:
        main = tuple((i + 1, int(r[f"default_{p}"] or 0), int(r[f"max_{p}"] or 0)) for i, p in enumerate(EX_PARAMS)
                     if (r[f"default_{p}"] or 0) or (r[f"max_{p}"] or 0))
        subs: dict[int, tuple[int, ...]] = {}
        for g in groups.get(int(r["ex_equipment_id"]), []):
            for st, vals in statuses.get(g, []):
                subs[st] = vals                      # 同一个属性出现两次：后面的盖前面的（和 PCRCalculator 一样），位置不变
        out[int(r["ex_equipment_id"])] = ExItem(int(r["ex_equipment_id"]), str(r["name"]), int(r["rarity"]), int(r["category"]),
                                                main, level_max.get(int(r["rarity"]), 0), tuple(subs.items()),
                                                int(r["passive_skill_id_1"] or 0))
    return out


def _ex_slots(c: sqlite3.Connection) -> dict[int, tuple[int, int, int]]:
    try:
        rows = _rows(c, "select unit_id, slot_category_1, slot_category_2, slot_category_3 from unit_ex_equipment_slot")
    except sqlite3.Error:
        return {}
    return {int(r["unit_id"]): (int(r["slot_category_1"]), int(r["slot_category_2"]), int(r["slot_category_3"])) for r in rows}



def _lazy(c: sqlite3.Connection, units: dict[int, Unit], quests: dict[int, Quest]) -> tuple[
        dict[int, tuple[tuple[int, int], ...]], dict[int, tuple[tuple[int, int, int], ...]]]:
    """战斗打到一半才读资源的技能：召唤（SUMMON）、变身（MODE_CHANGE，不算解除变身）。
    PCRCalculator 开打时只读上场的角色和敌人；技能里召唤出来的单位、变身后的样子，要等技能放出来那一刻才读
    （它把游戏原来「开打前预读召唤物」的那一行注释掉了：Assets/Scrips/Elements/BattleActions/SummonAction.cs）。
    - 玩家角色：unit_skill_data 里任何一格（UB、技能、SP、EX、强化后的版本）的动作里有召唤或变身；
    - 关卡：敌人召唤的单位在哪一关里都没有直接出现过（出现过的话，热身打那一关时就读过了），或者敌人会变身。
    技能的动作按 skill_data 的 action_1～10 取；编号属于这个技能（动作编号 ÷ 100 = 技能编号）却没列进去的也算上（宁多勿少）。
    召唤：action_detail_1 = 1 召唤角色类的单位、3 分身（编号都在 action_detail_2），2 召唤敌人（action_detail_2 是敌人编号）。"""
    try:
        acts = {int(r["action_id"]): (int(r["action_type"]), int(r["action_detail_1"] or 0), int(r["action_detail_2"] or 0))
                for r in _rows(c, "select action_id, action_type, action_detail_1, action_detail_2 from skill_action "
                                  "where action_type in (?, ?)", SUMMON, MODE_CHANGE)}
        skill_rows = _rows(c, "select * from skill_data")
        unit_rows = _rows(c, "select * from unit_skill_data")
    except sqlite3.Error:                         # 旧的数据库、表不全：热身就照旧（不放召唤、变身）
        return {}, {}
    in_skill: dict[int, set[int]] = {}
    for r in skill_rows:
        for k in r.keys():
            if k.startswith("action_") and r[k] and int(r[k]) in acts:
                in_skill.setdefault(int(r["skill_id"]), set()).add(int(r[k]))
    for a in acts:
        in_skill.setdefault(a // 100, set()).add(a)
    unit_skills = {int(r["unit_id"]): {int(r[k]) for k in r.keys() if k != "unit_id" and r[k]} for r in unit_rows}

    def found(unit: int) -> list[tuple[int, int, int, int]]:
        """(动作类型, 技能, action_detail_1, action_detail_2)"""
        out = []
        for s in sorted(unit_skills.get(unit, ())):
            for a in sorted(in_skill.get(s, ())):
                typ, d1, d2 = acts[a]
                if typ == MODE_CHANGE and d1 == MODE_RELEASE:
                    continue
                out.append((typ, s, d1, d2))
        return out

    lazy = {}
    for u in units:
        got = sorted({(typ, s) for typ, s, _d1, _d2 in found(u)})
        if got:
            lazy[u] = tuple(got)
    try:
        lab = {int(r["enemy_id"]): int(r["unit_id"]) for r in _rows(c, "select enemy_id, unit_id from labyrinth_enemy_parameter")}
        waves = {int(r["wave_group_id"]): [int(r[f"enemy_id_{i}"]) for i in range(1, 6) if r[f"enemy_id_{i}"]]
                 for r in _rows(c, "select * from labyrinth_wave_group_data")}
    except sqlite3.Error:
        return lazy, {}
    try:
        other = {int(r["enemy_id"]): int(r["unit_id"]) for r in _rows(c, "select enemy_id, unit_id from enemy_parameter")}
    except sqlite3.Error:
        other = {}
    try:
        prefab = {int(r["unit_id"]): int(r["prefab_id"] or r["unit_id"]) for r in _rows(c, "select unit_id, prefab_id from unit_enemy_data")}
    except sqlite3.Error:
        prefab = {}
    data = GameData(version="", quests=quests)
    selected = {q.id for kind in KINDS.values() for area in range(1, 6) for q in data.quests_for(kind, area, 5)}
    direct = {prefab.get(lab[e], lab[e]) for qid in selected for e in waves.get(quests[qid].wave_group, []) if e in lab}
    enemy_lazy = {}
    for qid in sorted(selected):
        got = set()
        for e in waves.get(quests[qid].wave_group, []):
            u = lab.get(e)
            if u is None:
                continue
            for typ, s, d1, d2 in found(u):
                if typ == SUMMON:
                    target = (lab.get(d2) or other.get(d2)) if d1 == 2 else d2
                    if target is not None and prefab.get(target, target) in direct:
                        continue                  # 召唤出来的在别的关卡里直接出现过：热身打那一关时已经读过
                got.add((u, typ, s))
        if got:
            enemy_lazy[qid] = tuple(sorted(got))
    return lazy, enemy_lazy


def _skill_relics(c: sqlite3.Connection) -> tuple[int, ...]:
    """效果里有战斗技能的遗物：遗物 → 效果组 → 效果，effect_type = 1 而且这个技能在 relic_skill_exec_time 里有发动时间
    （和 PCRCalculator 的 LabyrinthRelicTempData.CreateBattleSkillSpecs 一样）。带着这样的遗物打，模拟程序会多加一个看不见的
    「迷宫效果用敌人」（敌人 770999901，模型 299900）来放这些技能；国服 11-13 的库里 101 件遗物有 48 件是这样的。"""
    try:
        effects = {int(r["effect_id"]): (int(r["effect_type"]), int(r["effect_value_1"] or 0))
                   for r in _rows(c, "select effect_id, effect_type, effect_value_1 from labyrinth_relic_effect")}
        groups = {int(r["effect_group_id"]): [int(r[k]) for k in r.keys() if k.startswith("effect_id_") and r[k]]
                  for r in _rows(c, "select * from labyrinth_relic_effect_group")}
        timed = {int(r["skill_id"]) for r in _rows(c, "select skill_id from relic_skill_exec_time")}
        relics = [(int(r["relic_id"]), int(r["effect_group_id"] or 0)) for r in _rows(c, "select relic_id, effect_group_id from labyrinth_relic")]
    except sqlite3.Error:
        return ()

    def battle_skill(group: int) -> bool:
        return any(effects.get(e, (0, 0))[0] == RELIC_SKILL_EFFECT and effects[e][1] in timed for e in groups.get(group, ()))
    return tuple(sorted(r for r, g in relics if battle_skill(g)))

"""拼请求、读结果：把「这一仗」变成 PCRCalculator /simulate 的一个请求，把它的回答读成判断模块要的几个数。

一场黎明界战斗的请求由三部分拼成：
  - 不变的账号数据：每个出战角色的练度、公主骑士、职能精通、阿尔法强化（account.Account）；
  - 这一局此刻的状态：招到的全部角色、手里的遗物、金币；
  - 这一仗：出战的人、关卡和难度、随机种子。战斗一律全自动 + 全员立即发动（全 SET），和真机上的打法一样。
字段说明见 PCRCalculator 源码的 PCRCalculatorServer/API.md。这里不算任何战斗数值。
"""
from __future__ import annotations

from dataclasses import replace, asdict, dataclass, field
from typing import Any

import longniang_pcr.account.ex5 as EX5
from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.sim.gamedata import GameData, Quest

RESULT_WIN, RESULT_LOSE, RESULT_TIMEOUT, RESULT_RETREAT = 0, 1, 2, 3
REQUEST_FORMAT = 2                                 # 拼请求的写法改了就加 1（旧的缓存结果自然作废）；2：黎明界的 NPC 替换规则
FPS = 60
CALC_CORE, CALC_HITS = 1, 32                       # CalcStats 的位：基础统计、每一下命中（首领战要用它算主敌人剩多少血）


@dataclass(frozen=True)
class Battle:
    """要模拟的一仗。team 按编号给，顺序不要紧（模拟程序自己按站位排）。"""
    quest: int
    difficulty: int
    team: tuple[int, ...]
    owned: tuple[int, ...]                          # 这一局招到的全部角色（遗物按人数、职能算加成时用）
    relics: tuple[int, ...]
    coins: int
    seed: int
    borrowed: tuple[int, ...] = ()                  # 名单上是公会借来的那一张的角色：按 NPC 版的练度算（不管账号里有没有）


@dataclass
class Outcome:
    """一场模拟的结果里判断模块要用的部分（也是缓存里存的内容）。"""
    ok: bool
    message: str = ""
    result: int = -1                                # 0 赢、1 输、2 超时、3 撤退
    frames: int = 0
    damage: int = 0                                 # 我方造成的总伤害
    player_damage: list[int] = field(default_factory=list)   # 按 players 的顺序
    players: list[int] = field(default_factory=list)          # 模拟程序实际用的出场顺序（编号）
    boss_left: int | None = None                    # 首领战：主敌人剩多少血（没算、或者一下都没打到它就是 None）
    seed: int = 0
    boss_hp: int | None = None                      # 首领战：主敌人开打时有多少血（第一下打到它时的剩余 + 那一下的伤害）

    @property
    def won(self) -> bool:
        return self.ok and self.result == RESULT_WIN

    @property
    def seconds(self) -> float:
        return self.frames / FPS

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Outcome":
        return cls(**d)


def unit_build(account: Account, gd: GameData, unit_id: int) -> UnitBuild:
    """出战角色在黎明界里的练度（《黎明界迷宫_规则》3.1）：
    账号里没有，或者练度低于 NPC 标准（等级低于 NPC 等级、品级低于 NPC 品级、该有专二却没开，占一条就算），
    整个换成 NPC 版——NPC 版专二 ★0（有专二的角色），没有 EX 装备（NPC 表里 EX 槽都是空的）；
    其余用账号里的，配上特别装备（只认 ★5）：训练 box 用它自己随机的那份（ex_loadout），
    你的账号按扫描的 ★5 清单配（ex5，见 account/ex5.py），两样都没有就照练度里原来的（一般是没有）。
    账号里没有、NPC 表里也没有：报错（不能编一个）。账号里有但低于标准、NPC 表里却没有这个人：照账号的算（没有 NPC 版可换）。"""
    own = account.units.get(unit_id)
    npc = gd.npc.get(unit_id)
    if npc is not None and (own is None or below_npc(own, npc, gd.units.get(unit_id))):
        return npc_build(gd, unit_id)
    if own is None:
        raise KeyError(f"角色 {unit_id} 账号里没有，黎明界的 NPC 表里也没有")
    three = ex_of(account, gd, unit_id)
    if three is None:
        return own
    return replace(own, exEquip=[int(t[0]) for t in three], exEquipLevel=[int(t[1]) for t in three],
                   exEquipSubs={str(i): [int(x) for x in t[2]] for i, t in enumerate(three)})


def below_npc(own: UnitBuild, npc: Any, unit: Any) -> bool:
    """自己的角色在黎明界里要不要整个换成 NPC 版：等级 < NPC 等级、品级 < NPC 品级、或者有专二却没开。星级、专一不算。"""
    has_ue2 = bool(getattr(unit, "ue2", False))
    return own.level < npc.level or own.rank < npc.rank or (has_ue2 and own.uniqueEq2Lv < 0)


def npc_build(gd: GameData, unit_id: int) -> UnitBuild:
    """黎明界借来的 NPC 版：练度照 NPC 表；有专二的角色专二 ★0，没有的不装；没有 EX。"""
    npc = gd.npc[unit_id]
    unit = gd.units.get(unit_id)
    ue2 = max(0, int(npc.unique2)) if getattr(unit, "ue2", False) else -1
    return UnitBuild(unitId=unit_id, level=npc.level, rarity=npc.rarity, rank=npc.rank,
                     equipLevel=[0 if e else -1 for e in npc.equip], skillLevel=[npc.level] * 4,
                     uniqueEqLv=npc.unique1, uniqueEq2Lv=ue2)


def ex_of(account: Account, gd: GameData, unit_id: int) -> list | None:
    """这个角色上场时带的三件 EX（None = 不改练度里原来的）。"""
    if account.ex_loadout:
        got = account.ex_loadout.get(int(unit_id))
        return got if got else [[0, 0, [0] * 8] for _ in range(3)]
    if account.ex5:
        return EX5.from_inventory(gd, account.ex5, unit_id)
    return None


def love_dic(account: Account, gd: GameData, unit_id: int) -> dict[int, int]:
    """剧情加成要的好感：吃这个角色剧情加成的每个版本，各填自己的好感（账号里没有的版本填 0）。"""
    links = gd.story_links.get(unit_id) or (unit_id,)
    return {u: account.love_of(u) for u in links}


def build(battle: Battle, account: Account, gd: GameData, hits: bool = False) -> dict[str, Any]:
    quest: Quest = gd.quests[battle.quest]
    players = []
    for u in battle.team:
        b = npc_build(gd, u) if u in battle.borrowed and u in gd.npc else unit_build(account, gd, u)
        players.append(b.request_dict(love_dic(account, gd, u)))
    req: dict[str, Any] = {
        "PlayerList": players,
        "GuildEnemyList": [e.id for e in quest.enemies],
        "WaveGroupId": quest.wave_group,
        "IsGuildBattle": True,
        "LabyrinthQuestId": quest.id,
        "LabyrinthDifficulty": int(battle.difficulty),
        "LabyrinthEnhancedNodeIds": sorted(account.alpha_nodes),
        "LabyrinthRelicIds": sorted(battle.relics),
        "LabyrinthOwnedUnitIds": sorted(set(battle.owned) | set(battle.team)),
        "LabyrinthAlphaRupee": int(battle.coins),
        "BattleTime": int(quest.limit_time),
        "IsAutoMode": True,
        "IsSetMode": True,
        "IsSemanMode": False,
        "IsSkipping": True,
        "ToMaxUnitAttr": False,
        "CalcStats": CALC_CORE | (CALC_HITS if hits else 0),
        "NeedOnceResult": False,
        "RepeatCount": 1,
        "Settings": {"UseFixedRandomSeed": True, "RandomSeed": int(battle.seed),
                     "ForceNoCritical_player": False, "ForceNoCritical_enemy": False,
                     "ForceIgnoreDodge_player": False, "ForceIgnoreDodge_enemy": False,
                     "ForceCritical_player": False, "randomSpecialDatas": []},
    }
    req.update(account.knight_fields())
    return req


def read(response: dict[str, Any], boss_ids: tuple[int, ...] = ()) -> Outcome:
    """模拟程序的一项回答 → Outcome。boss_ids：首领战主敌人的编号（敌人编号和模型编号都给，命中记录里用哪一种都认）。"""
    if not response or not response.get("Success"):
        return Outcome(False, str((response or {}).get("Message") or "模拟程序没有回答这一项"))
    stats = response.get("Stats") or {}
    players = [int(p.get("unitId", 0)) for p in response.get("PlayerList") or []]
    left = top = None
    if boss_ids:
        hits = [h for h in stats.get("HitTraceEvents") or [] if int(h.get("TargetUnitId", 0)) in boss_ids]
        if hits:
            last = max(hits, key=lambda h: (int(h.get("Frame", 0)), -int(h.get("RemainingHp", 0))))
            first = min(hits, key=lambda h: (int(h.get("Frame", 0)), -int(h.get("RemainingHp", 0))))
            left = max(0, int(last.get("RemainingHp", 0)))
            top = int(first.get("RemainingHp", 0)) + int(first.get("Damage", 0))
    return Outcome(True, str(response.get("Message") or ""), int(response.get("Result", -1)),
                   int(response.get("BattleFrames") or 0), int(stats.get("TotalDamage") or 0),
                   [int(x) for x in stats.get("PlayerDamageList") or []], players, left,
                   int(response.get("CurrentSeed") or 0), top)

"""账号数据：账号里有哪些角色、各练到什么程度，还有公主骑士、职能精通、阿尔法强化。

直接按 PCRCalculator 的字段存（data/account.json），发请求时原样放进 PlayerList，练度也由它算，这里不算任何面板。
每个角色的好感按版本分开记（同一角色的不同版本各有各的好感，剧情加成要用）；playLoveDic 在拼请求时按游戏资料里的
剧情关系现组，所以这里只存每个角色自己的那一个好感。
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

FORMAT = 1


def no_subs() -> dict[str, list[int]]:
    """没有 EX 装备词条时的写法（和 PCRCalculator 的默认值一样：三个槽各 8 个 0）。不能写成空的：装了 EX 装备的槽要有这一项。"""
    return {str(i): [0] * 8 for i in range(3)}


@dataclass
class UnitBuild:
    """一个角色的练度，字段名和 PCRCalculator 的 UnitData 一样（love 除外：这里是这个角色自己的好感）。"""
    unitId: int
    level: int
    rarity: int
    rank: int
    equipLevel: list[int]                         # 6 件装备：-1 没装，0～5 强化星数
    skillLevel: list[int]                         # UB、技能 1、技能 2、EX 技能
    love: int = 0
    uniqueEqLv: int = 0                           # 专武 1 等级（0 = 没有）
    uniqueEq2Lv: int = -1                         # 专武 2 等级（-1 = 没有）
    exEquip: list[int] = field(default_factory=lambda: [0, 0, 0])
    exEquipLevel: list[int] = field(default_factory=lambda: [0, 0, 0])
    exEquipSubs: dict[str, list[int]] = field(default_factory=lambda: no_subs())   # EX 装备槽 0～2 的词条（4 条 ×「第几项、几级」）

    def request_dict(self, love_dic: dict[int, int]) -> dict[str, Any]:
        d = asdict(self)
        d.pop("love")
        d["playLoveDic"] = {str(k): int(v) for k, v in love_dic.items()}
        return d


@dataclass
class Account:
    units: dict[int, UnitBuild] = field(default_factory=dict)
    talent_levels: dict[int, int] = field(default_factory=dict)       # 公主骑士：属性 1～5 → 等级
    talent_nodes: dict[int, int] = field(default_factory=dict)        # 属性技能节点 → 等级
    master_nodes: dict[int, int] = field(default_factory=dict)        # 大师技能节点 → 等级
    role_mastery: dict[int, tuple[int, int]] = field(default_factory=dict)   # 职能精通 mastery_id → (槽位等级, 强化)
    alpha_nodes: list[int] = field(default_factory=list)              # 阿尔法强化解锁了的节点
    source: str = ""                                                  # 这份数据从哪来（扫描 / 从旧 Box 转来）
    updated: str = ""
    ex5: list[dict] = field(default_factory=list)                     # 扫描读出的 ★5 EX：[{"id", "subs": [[属性编号, 档次], …]}]
    ex_loadout: dict[int, list] = field(default_factory=dict)         # 训练 box：角色 → 三件 EX（[编号, 强化, 8 个数]），见 account/ex5.py

    # ---------------------------------------------------------------- 请求里的公共部分
    def knight_fields(self) -> dict[str, Any]:
        return {"TalentSkillLevels": {str(k): v for k, v in sorted(self.talent_levels.items())},
                "TalentSkillNodeLevels": {str(k): v for k, v in sorted(self.talent_nodes.items())},
                "MasterSkillNodeLevels": {str(k): v for k, v in sorted(self.master_nodes.items())},
                "RoleMastery": {str(k): [s, e] for k, (s, e) in sorted(self.role_mastery.items())}}

    def love_of(self, unit_id: int) -> int:
        u = self.units.get(unit_id)
        return u.love if u else 0

    # ---------------------------------------------------------------- 存取
    def to_json(self) -> str:
        d = {"format": FORMAT, "source": self.source, "updated": self.updated,
             "units": [asdict(u) for u in sorted(self.units.values(), key=lambda u: u.unitId)],
             "talent_levels": {str(k): v for k, v in sorted(self.talent_levels.items())},
             "talent_nodes": {str(k): v for k, v in sorted(self.talent_nodes.items())},
             "master_nodes": {str(k): v for k, v in sorted(self.master_nodes.items())},
             "role_mastery": {str(k): list(v) for k, v in sorted(self.role_mastery.items())},
             "alpha_nodes": sorted(self.alpha_nodes)}
        if self.ex5:                                  # 没有就不写：没扫描过 EX 的账号，指纹和以前一样（缓存、训练结果不算过期）
            d["ex5"] = [dict(x) for x in self.ex5]
        if self.ex_loadout:
            d["ex_loadout"] = {str(k): v for k, v in sorted(self.ex_loadout.items())}
        return json.dumps(d, ensure_ascii=False, indent=1)

    @classmethod
    def from_json(cls, text: str) -> "Account":
        d = json.loads(text)
        if d.get("format") != FORMAT:
            raise ValueError(f"账号数据格式 {d.get('format')} 不认识")
        return cls(units={u["unitId"]: UnitBuild(**u) for u in d["units"]},
                   talent_levels={int(k): int(v) for k, v in d["talent_levels"].items()},
                   talent_nodes={int(k): int(v) for k, v in d["talent_nodes"].items()},
                   master_nodes={int(k): int(v) for k, v in d["master_nodes"].items()},
                   role_mastery={int(k): (int(v[0]), int(v[1])) for k, v in d["role_mastery"].items()},
                   alpha_nodes=[int(x) for x in d["alpha_nodes"]], source=d.get("source", ""), updated=d.get("updated", ""),
                   ex5=[dict(x) for x in d.get("ex5") or []],
                   ex_loadout={int(k): v for k, v in (d.get("ex_loadout") or {}).items()})

    def save(self, path: Path) -> None:
        """写新的之前把旧的另存成 account.上一份.json。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        self.updated = self.updated or time.strftime("%Y-%m-%d %H:%M:%S")
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            tmp = Path(folder) / path.name
            tmp.write_text(self.to_json(), encoding="utf-8")
            if path.exists():
                backup = tmp.with_name("previous.json")
                shutil.copyfile(path, backup)
                backup.replace(path.with_name(path.stem + ".上一份" + path.suffix))
            tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Account":
        return cls.from_json(path.read_text(encoding="utf-8"))

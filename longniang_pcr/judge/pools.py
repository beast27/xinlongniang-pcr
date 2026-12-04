"""印记和公会管理协会：选了以后会来哪些人。

印记（labyrinth_summon_unit）：「某属性 / 某职能 / 全体的随机印记 ×N」= 从那一类里随机来 N 个人；「选择印记」= 从那一类里自己挑 1 个。
公会管理协会：选一种职能，来 2 个这一职能的随机角色（另给 200 金币）。
能来的人：账号里有的角色，加上黎明界能借来的（NPC 练度表里有的）；这一局已经有的不会再来。
公会的名单按游戏资料里的公会成员；公主庆典按游戏自己的表 labyrinth_unit_highlighting（gamedata.fes_units；旧快照没有这张表时，
按扭蛋说明推出来的庆典角色 + 4 个限定角色 + 18 开头的兜底）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

ELEMENTS = "火水风光暗"
ROLES = ("攻击型", "破防型", "增益型", "减益型", "强化型", "治疗型", "坦克型", "干扰型")


@dataclass(frozen=True)
class MarkOption:
    pick: str                      # random 随机来 / select 自己挑
    count: int                     # 来几个人
    by: str                        # talent / role / all
    value: Any = None              # 属性编号（1～5）或职能名
    approx: str = ""               # 按近似算的地方（给人看）

    def describe(self) -> str:
        what = {"talent": f"{ELEMENTS[self.value - 1]}属性" if self.by == "talent" else "", "role": f"{self.value}职能", "all": "全体",
                "guild": f"【{self.value}】", "festival": "公主庆典"}[self.by]
        return f"{what}{'选择' if self.pick == 'select' else '随机'} ×{self.count}"


def parse_mark(text: str | None) -> MarkOption | None:
    """画面上读到的印记 → MarkOption。读不懂返回 None。"""
    if not text:
        return None
    t = re.sub(r"\s+", "", str(text)).replace("x", "×").replace("X", "×")
    m = re.search(r"×(\d+)", t)
    count = int(m.group(1)) if m else 1
    pick = "select" if "选择" in t else "random"
    e = re.search(r"([火水风光暗])属性", t)
    if e:
        return MarkOption(pick, count, "talent", ELEMENTS.index(e.group(1)) + 1)
    r = next((role for role in ROLES if role in t or role.replace("型", "") + "职能" in t), None)
    if r:
        return MarkOption(pick, count, "role", r)
    if "所有角色" in t or "全体" in t:
        return MarkOption(pick, count, "all")
    g = re.search(r"【([^】]+)】", t)
    if g:
        return MarkOption(pick, count, "guild", g.group(1))
    if "公会" in t:
        return MarkOption(pick, count, "all", approx="看不出是哪个公会，按全体算")
    if "庆典" in t:
        return MarkOption(pick, count, "festival")
    if "印记" in t:
        return MarkOption(pick, count, "all", approx="看不出是哪一类，按全体算")
    return None


FESTIVAL_LIMITED = (106801, 107101, 106101, 107001)   # 菈比莉斯塔、克莉丝提娜、矛依未、似似花（扭蛋说明里没有，手写）


def guild_by_name(gd: Any, name: str) -> Any:
    bare = re.sub(r"（.*?）|\(.*?\)", "", str(name or ""))
    for g in gd.guilds.values():
        if re.sub(r"（.*?）|\(.*?\)", "", g.name) == bare or g.name == name:
            return g
    return None


def pool(gd: Any, owned: Iterable[int], opt: MarkOption, exclude: Iterable[int]) -> list[int]:
    """这一类里这一局还能来的人。"""
    have = set(exclude)
    can = set(owned) | set(gd.npc)
    if opt.by == "guild":
        g = guild_by_name(gd, opt.value)
        can &= set(getattr(g, "members", ()) or ()) if g is not None else set()
    if opt.by == "festival":
        f = getattr(gd, "fes_units", None)
        can &= set(f()) if callable(f) else set(getattr(gd, "festival", ()) or ()) | set(FESTIVAL_LIMITED)
    out = []
    for uid in sorted(can):
        u = gd.units.get(uid)
        if u is None or uid in have or uid >= 190000:
            continue
        if opt.by == "talent" and u.talent != opt.value:
            continue
        if opt.by == "role" and opt.value not in u.roles:
            continue
        out.append(uid)
    return out

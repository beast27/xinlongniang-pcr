"""扫描读到的 → 账号数据（PCRCalculator 的字段）。也管把龙娘pcr2 的旧 Box 转过来（开发时用现成的练度）。

扫到什么写什么；这一次没读出来的沿用上一份账号数据；上一份里也没有的按保守的写，并在说明里列出来：
等级、品级按 1，星级按 3，没有专武，装备按没穿，技能按 1 级。没扫到的角色 = 账号里没有，不写进去。
特别装备（EX 装备）：读仓库里全部 ★5 的（角色身上装着的也在仓库里，不单独读角色），每件读名字、副属性和档次（Account.ex5）；
哪些角色能装哪件按游戏资料里每个角色三个 EX 槽的类别分（ex_fits）。这一次没读成就沿用上一份。
"""
from __future__ import annotations

import time
from typing import Any, Iterable

from longniang_pcr.account import knight as K
from longniang_pcr.account.store import Account, UnitBuild, no_subs
from longniang_pcr.sim.gamedata import GameData

SKILL_KEYS = ("UB", "技能1", "技能2", "EX")


def roster(gd: GameData) -> dict[int, Any]:
    """扫描用的角色名单：玩家能拥有的角色（编号 → gamedata.Unit）。"""
    return {u.id: u for u in gd.units.values() if u.playable}


def merge_owned(account: Account, gd: GameData, seen: Iterable[Any], *, complete: bool) -> tuple[int, int, bool]:
    """完整扫描用已确认角色覆盖名单；中途结束只补录。交集里的角色沿用原练度。"""
    catalog = roster(gd)
    owned = {s.uid for s in seen if s.uid in catalog}
    if not owned:
        return 0, 0, False
    added = owned - account.units.keys()
    removed = account.units.keys() - owned if complete else set()
    for uid in added:
        account.units[uid] = UnitBuild(uid, 1, 3, 1, [-1] * 6, [1] * 4)
    for uid in removed:
        del account.units[uid]
    if added or removed:
        account.source, account.updated = "扫描持有角色", ""
    return len(added), len(removed), complete


def unit_from_seen(seen: Any, prev: UnitBuild | None, unit: Any, blind: list[str]) -> UnitBuild:
    """扫描读到的一个角色（account.scan.Seen）→ UnitBuild。没读出来的项沿用 prev；prev 也没有的按保守的写，记进 blind。"""
    name = unit.name if unit is not None else str(seen.uid)

    def pick(value: Any, old: Any, safe: Any, what: str) -> Any:
        if value is not None:
            return value
        if old is not None:
            return old
        blind.append(f"{name}的{what}")
        return safe

    level = pick(seen.level, prev.level if prev else None, 1, "等级")
    rank = pick(seen.rank, prev.rank if prev else None, 1, "品级")
    love = pick(seen.love, prev.love if prev else None, 0, "好感度")
    rarity = pick(seen.rarity, prev.rarity if prev else None, 3, "星级")
    if seen.equip is not None and len(seen.equip) == 6:
        equip = [-1 if e is None else int(e) for e in seen.equip]
    else:
        equip = pick(None, list(prev.equipLevel) if prev else None, [-1] * 6, "装备")
    skills = list(prev.skillLevel) if prev else [None] * 4
    for i, key in enumerate(SKILL_KEYS):
        if (seen.skills or {}).get(key) is not None:
            skills[i] = int(seen.skills[key])
    if any(s is None for s in skills):
        blind.append(f"{name}的技能等级")
        skills = [1 if s is None else s for s in skills]
    ue1 = seen.ue1 if seen.ue1 is not None else (prev.uniqueEqLv if prev else None)
    if ue1 is None:
        ue1 = 0
        if unit is not None and unit.ue1:
            blind.append(f"{name}的专武")
    ue2 = seen.ue2 if seen.ue2 is not None else (prev.uniqueEq2Lv if prev else -1)
    return UnitBuild(unitId=int(seen.uid), level=int(level), rarity=int(rarity), rank=int(rank), equipLevel=equip,
                     skillLevel=[int(s) for s in skills], love=int(love), uniqueEqLv=int(ue1), uniqueEq2Lv=int(ue2),
                     exEquip=list(prev.exEquip) if prev else [0, 0, 0], exEquipLevel=list(prev.exEquipLevel) if prev else [0, 0, 0],
                     exEquipSubs=dict(prev.exEquipSubs) if prev else no_subs())


def make_account(prev: Account | None, seen: Iterable[Any], gd: GameData, knight_read: dict[str, Any] | None,
                 alpha_all: bool | None = None, when: str = "", alpha: list[int] | None = None,
                 alpha_why: str = "", ex5: list[dict] | None = None, ex5_why: str = "") -> tuple[Account, list[str]]:
    """扫描结果 → 账号数据。返回（账号数据, 给人看的几句说明）。
    alpha：扫描在游戏里读到的阿尔法强化（解锁了的节点）；None = 这一次没读出来（alpha_why 是原因），沿用上一份。
    alpha_all：命令行 --alpha-all（True = 全部节点，比读到的优先）；False = 一个都不算。"""
    names = roster(gd)
    old = prev.units if prev else {}
    acc = Account(source="扫描角色和练度", updated=when or time.strftime("%Y-%m-%d %H:%M:%S"),
                  ex5=[dict(x) for x in ex5] if ex5 is not None else ([dict(x) for x in prev.ex5] if prev else []),
                  ex_loadout=dict(prev.ex_loadout) if prev else {})
    blind: list[str] = []
    fresh: list[str] = []
    detailed = 0
    for s in seen:
        if s.uid is None or s.uid not in names or s.uid in acc.units:
            continue
        acc.units[s.uid] = unit_from_seen(s, old.get(s.uid), names[s.uid], blind)
        if s.uid not in old:
            fresh.append(names[s.uid].name)
        detailed += bool(s.rarity is not None or s.ue1 is not None or s.skills or s.equip is not None)
    notes = [f"账号里有 {len(acc.units)} 个角色（上一份里有 {len(old)} 个）" + (f"，其中 {detailed} 个读了练度的几个页签。" if detailed else "。")]
    gone = [names[u].name if u in names else str(u) for u in old if u not in acc.units]
    if gone:
        notes.append(f"上一份里有、这一次没扫到的 {len(gone)} 个不再算账号里有的：{'、'.join(gone[:12])}{'……' if len(gone) > 12 else ''}。")
    if fresh and prev is not None:
        notes.append(f"新加进来的 {len(fresh)} 个：{'、'.join(fresh[:12])}{'……' if len(fresh) > 12 else ''}。")
    if blind:
        notes.append(f"这几项没读出来、上一份里也没有，按保守的写了（等级品级 1、星级 3、没专武、没穿装备、技能 1 级）："
                     f"{'、'.join(blind[:12])}{'……' if len(blind) > 12 else ''}。")
    if prev:
        acc.talent_levels, acc.talent_nodes = dict(prev.talent_levels), dict(prev.talent_nodes)
        acc.master_nodes, acc.role_mastery = dict(prev.master_nodes), dict(prev.role_mastery)
        acc.alpha_nodes = list(prev.alpha_nodes)
    if knight_read is not None or alpha is not None or alpha_all is not None:
        _, enhancement_notes = merge_enhancements(acc, gd, knight_read, alpha, alpha_why, alpha_all)
        notes.extend(enhancement_notes)
    if ex5 is not None:
        notes.append(ex5_summary(gd, acc.ex5) + (f"（{ex5_why}）" if ex5_why else ""))
    elif ex5_why:
        notes.append(f"特别装备这一次没读成（{ex5_why or '没去读'}），沿用上一份的 {len(acc.ex5)} 件 ★5。")
    else:
        notes.append(f"★5 特别装备库存保留 {len(acc.ex5)} 件，可通过「扫描装备」更新。")
    return acc, notes


def merge_enhancements(account: Account, gd: GameData, read: dict | None, alpha: list[int] | None,
                       alpha_why: str = "", alpha_all: bool | None = None) -> tuple[bool, list[str]]:
    """写回读到的账号强化，保留没有读到的属性和职能槽位。"""
    fit = K.fit(gd, read)
    notes = [line for line in fit.notes if not line.startswith("职能精通")]
    account.talent_levels.update(fit.talent_levels)
    if fit.pages is not None and fit.exact and not ((read or {}).get("属性技能树") or {}).get("partial"):
        account.talent_nodes = fit.talent_nodes
    elif fit.pages is not None:
        account.talent_nodes.update(fit.talent_nodes)
    if fit.masters is not None:
        account.master_nodes = fit.master_nodes
    mastery = {uid: values for uid, values in K.observed_mastery((read or {}).get("职能精通各槽") or {}).items()
               if uid in gd.mastery_ids}
    account.role_mastery.update(mastery)
    if mastery:
        notes.append(f"职能精通：更新 {len(mastery)}/{len(gd.mastery_ids)} 个槽位。")
    if alpha_all is not None:
        alpha = list(gd.enhance_nodes) if alpha_all else []
    if alpha is not None:
        account.alpha_nodes = sorted(set(alpha) & set(gd.enhance_nodes))
        notes.append(f"阿尔法强化：记录 {len(account.alpha_nodes)}/{len(gd.enhance_nodes)} 个节点。")
    elif alpha_why:
        notes.append(f"阿尔法强化：{alpha_why}。保留原值。")
    any_read = bool(fit.talent_levels or fit.pages is not None or fit.masters is not None or mastery or alpha is not None)
    return any_read, notes


CATEGORY_KIND = {1: "武器", 2: "防具", 3: "饰品"}


def ex_fits(gd: GameData, inventory: list[dict], units: Iterable[int]) -> dict[int, list[int]]:
    """仓库里每一种 ★5 EX（编号）→ 能装它的角色（这个角色三个 EX 槽里有这件的类别）。"""
    cats: dict[int, list[int]] = {}
    for uid in sorted(set(int(u) for u in units)):
        for cat in gd.ex_slots.get(uid) or ():
            cats.setdefault(int(cat), []).append(uid)
    out: dict[int, list[int]] = {}
    for it in inventory or ():
        x = gd.ex_items.get(int(it.get("id") or 0))
        if x is not None and x.id not in out:
            out[x.id] = list(cats.get(int(x.category), []))
    return out


def ex5_summary(gd: GameData, inventory: list[dict]) -> str:
    """「仓库里 ★5 特别装备 N 件：武器 a、防具 b、饰品 c；…」"""
    kinds: dict[str, int] = {}
    named = 0
    for it in inventory or ():
        x = gd.ex_items.get(int(it.get("id") or 0))
        if x is None:
            continue
        named += 1
        k = CATEGORY_KIND.get(int(x.category) // 100, "其他")
        kinds[k] = kinds.get(k, 0) + 1
    subs = sum(len(it.get("subs") or []) for it in inventory or ())
    return (f"特别装备：仓库里读到 ★5 {named} 件（" + "、".join(f"{k} {n}" for k, n in kinds.items()) + f"），副属性一共 {subs} 条；"
            "每个角色三个槽能装哪几件按游戏资料分好了，判断模块按这份清单给每个角色配")


def from_old_box(box: dict[str, Any], gd: GameData, alpha_all: bool = False) -> tuple[Account, list[str]]:
    """龙娘pcr2 的 Box（data/box.json）→ 账号数据。开发时用：把已经扫好的练度转过来，不用重扫。"""
    names = roster(gd)
    acc = Account(source="从龙娘pcr2 的 Box 转来", updated=time.strftime("%Y-%m-%d %H:%M:%S"))
    notes: list[str] = []
    skipped = []
    for row in box.get("units", []):
        uid = int(row["unit_id"])
        if uid not in names:
            skipped.append(str(row.get("name") or uid))
            continue
        sk = row.get("skill_levels") or {}
        level = int(row.get("level") or 1)
        acc.units[uid] = UnitBuild(unitId=uid, level=level, rarity=int(row.get("rarity") or 3), rank=int(row.get("rank") or 1),
                                   equipLevel=[-1 if e is None else int(e) for e in (row.get("equip") or [None] * 6)],
                                   skillLevel=[int(sk.get(k) or level) for k in SKILL_KEYS], love=int(row.get("love") or 0),
                                   uniqueEqLv=max(0, int(row.get("ue1") or 0)), uniqueEq2Lv=int(row.get("ue2", -1)))
    if skipped:
        notes.append(f"国服数据里没有、没转过来的 {len(skipped)} 个：{'、'.join(skipped[:12])}。")
    cfg = box.get("公主骑士") or {}
    if cfg:
        fit = K.from_old_config(gd, cfg)
        acc.talent_levels, acc.talent_nodes, acc.master_nodes, acc.role_mastery = (fit.talent_levels, fit.talent_nodes,
                                                                                   fit.master_nodes, fit.role_mastery)
        notes += fit.notes
    if alpha_all:
        acc.alpha_nodes = list(gd.enhance_nodes)
    notes.insert(0, f"转过来 {len(acc.units)} 个角色；公主骑士 属性技能 {len(acc.talent_nodes)} 个节点、大师技能 {len(acc.master_nodes)} 个、"
                    f"职能精通 {len(acc.role_mastery)} 个槽；阿尔法强化 {len(acc.alpha_nodes)} 个节点。")
    return acc, notes

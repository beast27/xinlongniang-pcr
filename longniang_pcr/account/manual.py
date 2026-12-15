"""Edit the owned roster and character builds in the account used by the simulator."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from . import alpha, knight
from .store import Account, UnitBuild
from ..sim.gamedata import GameData

FIELDS = {
    "level": ("等级", 1, 999), "rank": ("品级", 1, 99), "rarity": ("星级", 1, 6),
    "love": ("好感度", 0, 12), "uniqueEqLv": ("专武 1", 0, 999), "uniqueEq2Lv": ("专武 2", -1, 5),
}


def load(path: Path) -> tuple[Account, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Account(), ""
    return Account.from_json(raw.decode("utf-8")), sha256(raw).hexdigest()


def editor_payload(path: Path, gd: GameData | None) -> dict:
    account, revision = load(path)
    catalog = {u.id: u for u in gd.units.values() if u.playable} if gd else {}
    rows = []
    for uid in sorted(catalog.keys() | account.units.keys()):
        unit, build = catalog.get(uid), account.units.get(uid)
        cap = gd.unit_training.get(uid) if gd else None
        training = None
        if build is not None:
            training = {key: getattr(build, key) for key in (*FIELDS, "equipLevel", "skillLevel")}
        rows.append({"id": uid, "name": unit.name if unit else str(uid), "talent": unit.talent if unit else 0,
                     "six": unit.six if unit else True, "ue1": unit.ue1 if unit else True,
                     "ue2": unit.ue2 if unit else True, "training": training,
                     "maxRank": cap.rank if cap else None, "maxGear": cap.gear if cap else None})
    return {"ok": True, "revision": revision, "catalog": bool(catalog), "rows": rows,
            "version": gd.version if gd else "", "limits": gd.training_limits if gd else {}}


def upgrade_training_progress(account: Account, gd: GameData) -> tuple[int, int, int] | None:
    """Owned roster only: (under cap, unopened available UE, cannot verify)."""
    level = gd.training_limits.get("level")
    if type(level) is not int or level <= 0 or not account.units:
        return None
    under = unopened = unknown = 0
    for uid, build in account.units.items():
        unit, cap = gd.units.get(uid), gd.unit_training.get(uid)
        if unit is None or not unit.playable:
            unknown += 1
            continue
        unopened += bool(unit.ue1 and build.uniqueEqLv <= 0 or unit.ue2 and build.uniqueEq2Lv < 0)
        ue1, ue2 = (gd.training_limits.get(k) for k in ("uniqueEqLv", "uniqueEq2Lv"))
        if (cap is None or cap.rank <= 0 or len(cap.gear) != 6
                or unit.ue1 and (type(ue1) is not int or ue1 <= 0)
                or unit.ue2 and (type(ue2) is not int or ue2 < 0)
                or len(build.skillLevel) != 4 or len(build.equipLevel) != 6):
            unknown += 1
            continue
        under += bool(build.level < level or build.rank < cap.rank or build.rarity < (6 if unit.six else 5)
                      or build.love < (12 if unit.six else 8) or min(build.skillLevel) < level
                      or unit.ue1 and build.uniqueEqLv < ue1 or unit.ue2 and build.uniqueEq2Lv < ue2
                      or build.rank == cap.rank and any(a < b for a, b in zip(build.equipLevel, cap.gear)))
    return under, unopened, unknown


def number(value: object, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}须为 {low}～{high} 的整数")
    return value


def levels(data: dict, key: str, count: int, low: int, high: int, label: str) -> list[int]:
    values = data.get(key)
    if not isinstance(values, list) or len(values) != count:
        raise ValueError(f"请填写 {count} 个{label}")
    return [number(value, low, high, label) for value in values]


def update_from_editor(path: Path, gd: GameData | None, revision: object, changes: object) -> int:
    account, saved_revision = load(path)
    if revision != saved_revision:
        raise ValueError("账号数据已变动，请关闭此页后重新打开，再编辑。")
    if not isinstance(changes, dict) or len(changes) > 1000:
        raise ValueError("角色数据格式有误。")
    catalog = gd.units if gd else {}
    for key, data in changes.items():
        if not isinstance(key, str) or not key.isascii() or not key.isdecimal() or len(key) > 9:
            raise ValueError("角色编号有误。")
        uid = int(key)
        unit, old = catalog.get(uid), account.units.get(uid)
        if old is None and (unit is None or not unit.playable):
            raise ValueError(f"角色 {uid} 不在可用角色名单中。")
        if data is None:
            account.units.pop(uid, None)
            continue
        if not isinstance(data, dict):
            raise ValueError(f"角色 {uid} 的练度格式有误。")
        try:
            limits = dict(gd.training_limits) if gd else {}
            cap = gd.unit_training.get(uid) if gd else None
            if cap:
                limits["rank"] = cap.rank
            values = {name: number(data.get(name), low, max(limits.get(name, high), getattr(old, name, low)), label)
                      for name, (label, low, high) in FIELDS.items()}
            if unit is not None:
                if not unit.six and values["rarity"] == 6 and (old is None or old.rarity != 6):
                    raise ValueError("尚未开放六星")
                if not unit.ue1 and (old is None or values["uniqueEqLv"] != old.uniqueEqLv):
                    values["uniqueEqLv"] = 0
                if not unit.ue2 and (old is None or values["uniqueEq2Lv"] != old.uniqueEq2Lv):
                    values["uniqueEq2Lv"] = -1
            values["equipLevel"] = levels(data, "equipLevel", 6, -1, 5, "装备强化值")
            if cap and values["rank"] == cap.rank:
                for i, (equip, maximum) in enumerate(zip(values["equipLevel"], cap.gear)):
                    unchanged = old and old.rank == cap.rank and equip == old.equipLevel[i]
                    if equip > maximum and not unchanged:
                        raise ValueError(f"品级 {cap.rank} 的装备槽 {i + 1} 上限为 {maximum}")
            values["skillLevel"] = levels(data, "skillLevel", 4, 1, values["level"], "技能等级")
        except ValueError as e:
            raise ValueError(f"{unit.name if unit else uid}：{e}。") from e
        account.units[uid] = replace(old, **values) if old else UnitBuild(unitId=uid, **values)
    if changes:
        account.source, account.updated = "手动设置角色练度", ""
        account.save(path)
    return len(account.units)


def enhancement_payload(path: Path, gd: GameData | None) -> dict:
    if gd is None:
        raise ValueError("请先加载 PCRCalculator 的国服资料。")
    account, revision = load(path)
    pages = max((page for page, _ in gd.talent_nodes.values()), default=0)
    completed_pages = next((i for i in range(pages + 1) if knight.tree_nodes(gd, i) == account.talent_nodes), None)
    master_count = len(account.master_nodes)
    roles = [{"name": name, "slots": [{"id": uid, "label": uid % 100,
              "value": account.role_mastery.get(uid, (0, 0)), "limits": gd.mastery_limits.get(uid, (5, 5))}
              for uid in sorted(gd.mastery_ids) if (uid - 10000) // 100 == i]}
             for i, name in enumerate(knight.ROLE_ORDER, 1)]
    alpha_nodes = []
    for uid in sorted(gd.enhance_nodes):
        col, row, *_ = alpha.LAYOUT.get(uid, (None, None))
        label = f"第 {col} 列 · {dict(zip((2, 5, 8), '上中下'))[row]}" if col else f"节点 {uid}"
        alpha_nodes.append({"id": uid, "label": label, "active": uid in account.alpha_nodes})
    return {"ok": True, "revision": revision, "version": gd.version, "attributeMax": gd.training_limits.get("attribute", 1000),
            "attributes": [{"id": i, "name": name, "level": account.talent_levels.get(i, 0)}
                           for i, name in enumerate(knight.ELEMENTS, 1)],
            "pages": pages, "completedPages": completed_pages,
            "talentNodes": [{"id": uid, "page": page, "max": top, "level": account.talent_nodes.get(uid, 0)}
                            for uid, (page, top) in sorted(gd.talent_nodes.items()) if top > 0],
            "masters": len(gd.master_nodes), "masterCount": master_count if account.master_nodes == knight.master_nodes(gd, master_count) else None,
            "roles": [role for role in roles if role["slots"]], "alpha": alpha_nodes}


def update_enhancements(path: Path, gd: GameData | None, revision: object, changes: object) -> None:
    if gd is None:
        raise ValueError("请先加载 PCRCalculator 的国服资料。")
    account, saved_revision = load(path)
    if revision != saved_revision:
        raise ValueError("账号数据已变动，请关闭此页后重新打开，再编辑。")
    if not isinstance(changes, dict) or changes.keys() - {"attributes", "pages", "talentNodes", "masters", "roles", "alpha"}:
        raise ValueError("账号强化数据格式有误。")
    attributes = changes.get("attributes", {})
    nodes = changes.get("talentNodes", {})
    roles = changes.get("roles", {})
    if any(not isinstance(part, dict) for part in (attributes, nodes, roles)):
        raise ValueError("属性、技能节点或职能槽位数据格式有误。")
    attr_max = gd.training_limits.get("attribute", 1000)
    for key, value in attributes.items():
        uid = number(int(key), 1, len(knight.ELEMENTS), "属性编号")
        _set_level(account.talent_levels, uid, number(value, 0, attr_max, "属性等级"))
    if "pages" in changes:
        pages = max((page for page, _ in gd.talent_nodes.values()), default=0)
        account.talent_nodes = knight.tree_nodes(gd, number(changes["pages"], 0, pages, "已点满页数"))
    for key, value in nodes.items():
        uid = int(key)
        if uid not in gd.talent_nodes:
            raise ValueError(f"属性技能节点 {uid} 不在当前版本中。")
        _set_level(account.talent_nodes, uid, number(value, 0, gd.talent_nodes[uid][1], "属性技能等级"))
    if "masters" in changes:
        account.master_nodes = knight.master_nodes(gd, number(changes["masters"], 0, len(gd.master_nodes), "大师技能数量"))
    for key, value in roles.items():
        uid = int(key)
        if uid not in gd.mastery_ids or not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"职能精通槽位 {uid} 无效。")
        max_level, max_stars = gd.mastery_limits.get(uid, (5, 5))
        level = number(value[0], 0, max_level, "槽位等级")
        stars = number(value[1], 0, max_stars if level else 0, "槽位强化")
        _set_level(account.role_mastery, uid, (level, stars) if level else None)
    if "alpha" in changes:
        values = changes["alpha"]
        if not isinstance(values, list) or any(type(n) is not int or n not in gd.enhance_nodes for n in values):
            raise ValueError("阿尔法强化节点不在当前版本中。")
        account.alpha_nodes = sorted(set(values))
    if changes:
        account.updated = ""
        account.save(path)


def _set_level(target: dict, uid: int, value: object) -> None:
    if value:
        target[uid] = value
    else:
        target.pop(uid, None)

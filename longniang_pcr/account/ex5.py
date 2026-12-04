"""五星特别装备（EX 装备）：只认 ★5 的，别的不考虑（2026-12-03 02:16 用户定）。

两种来源：
  - 你的账号：扫描读出的 ★5 EX 清单（Account.ex5：每件 {"id", "subs": [[属性编号, 档次], …]}）。
    每个角色每个槽怎么配（不管自动装备具体会把哪一件给谁——那套逻辑用户说先记着、不做）：
      武器、防具：这一类里你有 ★5 就配一件（有好几件挑词条最好的那件）；
      饰品：自己属性的「黎明 α」（开战 90 秒攻击 +40%）→ 自己属性的「黎明阿尔法」（防御 +20%）→ 别的属性的 ★5（只有主属性和词条）。
    （按自动装备的设定：四个优先属性值都是「稀有度」、可以拿别人身上的；真机 12-03 看到给的都是自己属性的黎明饰品。）
  - 训练用的假账号：每个 box 随机一份（Account.ex_loadout：角色 → 三件），有的全没有、有的全满、多数是随机多少件，好适应各种情况。
请求里一件 EX 是 [装备编号, 强化等级, 8 个数]：4 条词条 ×（这件装备第几项属性、第几档），没炼成的那条是 -1, -1。
★5 强化不了（强化上限 0），主属性固定，所以强化等级一律 0。
"""
from __future__ import annotations

import random
from typing import Any

GRADES = "DCBAS"                  # 词条档次：D 是第 1 档 … S 是第 5 档（真机 12-03：物攻 D 0.4%、S 2%）
NO_SUB = [-1, -1]


def is_accessory(category: int) -> bool:
    return category // 100 == 3


def dawn(category: int, element: int, attack: bool = True) -> int:
    """饰品类别 + 属性（1 火 2 水 3 风 4 光 5 暗）的「黎明」：α 系列（攻击 +40%）编号 4CCC51E，阿尔法系列（防御 +20%）4CCC51(5+E)。"""
    return 4_000_000 + category * 1000 + 500 + (10 if attack else 15) + element


def plain(category: int) -> int:
    """武器、防具这一类的普通 ★5（4CCC501）。"""
    return 4_000_000 + category * 1000 + 501


def element_of(item: int) -> int:
    """黎明饰品是哪个属性的（不是黎明饰品给 0）。"""
    k = item % 100
    return k - 10 if 11 <= k <= 15 else k - 15 if 16 <= k <= 20 else 0


def encode_subs(gd: Any, item: int, subs: list) -> list[int]:
    """[[属性编号, 档次], …]（最多 4 条，档次是字母 D～S 或 0～4；没炼成的不写）→ 请求里的 8 个数。
    属性编号不在这件装备能出的词条里：那一条当没炼成（不编一个）。"""
    x = gd.ex_items.get(int(item))
    params = [p for p, _v in (x.subs if x is not None else ())]
    out: list[int] = []
    for s in list(subs)[:4]:
        try:
            p, g = int(s[0]), s[1]
            lv = GRADES.index(g) if isinstance(g, str) else int(g)
        except (TypeError, ValueError, IndexError):
            out += NO_SUB
            continue
        if p in params and 0 <= lv <= 4:
            out += [params.index(p), lv]
        else:
            out += NO_SUB
    while len(out) < 8:
        out += NO_SUB
    return out


def sub_score(subs: list) -> int:
    """词条好坏的粗分：炼成了几条、档次加起来多少（挑同一类里「最好的一件」用）。"""
    total = 0
    for s in subs or ():
        try:
            g = s[1]
            total += 1 + (GRADES.index(g) if isinstance(g, str) else int(g))
        except (TypeError, ValueError, IndexError):
            pass
    return total


# ---------------------------------------------------------------- 你的账号：从扫描的清单配
def from_inventory(gd: Any, inventory: list[dict], unit_id: int) -> list | None:
    """这个角色三个槽各配哪件（清单里没有合适的 ★5 就空着）。没有 EX 槽的角色给 None。"""
    slots = gd.ex_slots.get(int(unit_id))
    if not slots:
        return None
    u = gd.units.get(int(unit_id))
    element = int(getattr(u, "talent", 0) or 0)
    by_id: dict[int, list[dict]] = {}
    for it in inventory or ():
        x = gd.ex_items.get(int(it.get("id", 0)))
        if x is not None and x.rarity == 5:
            by_id.setdefault(x.id, []).append(it)
    out = []
    for cat in slots:
        if is_accessory(cat):
            order = [dawn(cat, element, True), dawn(cat, element, False)] if element else []
            order += sorted(i for i in by_id if gd.ex_items[i].category == cat and i not in order)
        else:
            order = sorted((i for i in by_id if gd.ex_items[i].category == cat), key=lambda i: (i != plain(cat), i))
        pick = next((i for i in order if i in by_id), None)
        if pick is None:
            out.append([0, 0, [0] * 8])
            continue
        best = max(by_id[pick], key=lambda it: sub_score(it.get("subs") or []))
        out.append([pick, 0, encode_subs(gd, pick, best.get("subs") or [])])
    return out


# ---------------------------------------------------------------- 训练：随机一份
MODES = (("none", 0.2), ("full", 0.2), ("random", 0.6))


def _random_subs(gd: Any, item: int, rng: random.Random, refine: float, good: bool) -> list[int]:
    x = gd.ex_items.get(item)
    params = [p for p, _v in (x.subs if x is not None else ())]
    out: list[int] = []
    for _ in range(4):
        if not params or rng.random() >= refine:
            out += NO_SUB
            continue
        out += [rng.randrange(len(params)), rng.randint(3, 4) if good else rng.randint(0, 4)]
    return out


def random_loadouts(gd: Any, unit_ids: list[int], rng: random.Random, mode: str | None = None,
                    moon: bool = True) -> tuple[str, dict[int, list]]:
    """训练 box 的一份 EX：mode = none（一件都没有）/ full（人人三件 ★5、词条都炼成而且档次高）/ random（每个槽有没有、
    词条炼没炼成、什么档次都随机；box 和 box 之间「有多少件」也不一样）。饰品多数配自己属性的黎明 α，少数配黎明阿尔法或者别的属性的。
    少数 box 里有一个单手剑角色拿到「在月亮之上」（我方全体物攻 +10% 的那把）。"""
    if mode is None:
        r, acc = rng.random(), 0.0
        mode = MODES[-1][0]
        for name, w in MODES:
            acc += w
            if r < acc:
                mode = name
                break
    if mode == "none":
        return mode, {}
    full = mode == "full"
    p_weapon, p_armor, p_acc = (1.0, 1.0, 1.0) if full else (rng.random(), rng.random(), rng.random())
    refine = 1.0 if full else rng.random()
    out: dict[int, list] = {}
    moon_to = None
    swords = [u for u in sorted(unit_ids) if 101 in (gd.ex_slots.get(u) or ())]
    if moon and swords and 4101511 in gd.ex_items and rng.random() < 0.15:
        moon_to = rng.choice(swords)
    for uid in sorted(unit_ids):
        slots = gd.ex_slots.get(uid)
        if not slots:
            continue
        u = gd.units.get(uid)
        element = int(getattr(u, "talent", 0) or 0) or rng.randint(1, 5)
        three = []
        for cat in slots:
            kind = cat // 100
            p = p_weapon if kind == 1 else p_armor if kind == 2 else p_acc
            item = 0
            if rng.random() < p:
                if kind == 3:
                    r = 0.0 if full else rng.random()       # 七成自己属性的 α，一成半自己属性的阿尔法，一成半别的属性的 α
                    e = element if r < 0.85 else rng.choice([x for x in range(1, 6) if x != element])
                    item = dawn(cat, e, attack=(r < 0.7 or r >= 0.85))
                elif cat == 101 and uid == moon_to:
                    item = 4101511
                else:
                    item = plain(cat)
                if item not in gd.ex_items:
                    item = 0
            three.append([item, 0, _random_subs(gd, item, rng, refine, full) if item else [0] * 8])
        if any(t[0] for t in three):
            out[uid] = three
    return mode, out


def full_loadouts(gd: Any, unit_ids: list[int], seed: int = 0) -> dict[int, list]:
    """人人三件 ★5（饰品是自己属性的黎明 α）、词条都炼成而且档次高：单人项「满练」那份先验用。"""
    return random_loadouts(gd, unit_ids, random.Random(seed), "full", moon=False)[1]


def count(loadouts: dict[int, list]) -> int:
    return sum(1 for three in loadouts.values() for t in three if t[0])

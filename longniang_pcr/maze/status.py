"""「现在的状况」：把这一局手里的迷宫遗物照画面重读一遍。

什么时候读（2026-12-02 定的规矩：角色和遗物要实时把握，拿不准的清单不许拿去问判断模块）：
- 接手进行中的一局（包括停下以后再接着打、打输了重开程序再打）：前面拿过什么没看到，一定先读；
- 地图上写的遗物数和自己记的对不上，或者有哪一件当时名字没读出来。
读法：地图左下的「迷宫遗物」→ 一屏一屏往上拖，把名字和遗物名单对上 → 件数和地图上的数一样才算数 →「关闭」。
读不全（件数对不上、有名字认不出）就停下交给人，不带着一份对不上的清单往下打。
名单（角色）不在这里读：每场战斗编队时都会照「队伍编组」重读一遍。
"""
from __future__ import annotations

from longniang_pcr.ops.runner import Seen
from longniang_pcr.maze.state import INSIDE
from longniang_pcr.maze.common import halt, tap_key
from longniang_pcr.maze.loop import Ctx, Page

SWIPE = ((640.0, 500.0), (640.0, 262.0))     # 往上拖一排（一排卡片高 251）：一次只露出一排新的，不会跳过
MAX_SWIPES = 14                              # 一局最多三十来件遗物 = 十来排
BOTTOM_LOOKS = 2                             # 连着这么多次拖完没有新名字 = 到底了
UNREAD_LOOKS = 3                             # 同一屏上有名字认不出来，最多重看这么多次


def needed(ctx: Ctx) -> bool:
    """现在要不要去读一遍遗物。"""
    s = ctx.state
    if s.stage < INSIDE or ctx.services.get("status_gave_up"):
        return False
    return not s.relics_trusted()


def open_from_map(ctx: Ctx, seen: Seen) -> bool:
    """在地图上点「迷宫遗物」。返回 True = 这一步用掉了（点了，或者画面变了）。"""
    s = ctx.state
    why = ("接手的一局，先看手里有哪些遗物" if s.took_over and not s.relics_seen
           else f"地图上写着 {s.hud.relics} 件遗物、我记的是 {len(s.relics)} 件，重读一遍")
    ctx.services["status_read"] = {"found": [], "swipes": 0, "idle": 0, "unread": 0}
    tap_key(ctx, seen, "map.relics", f"迷宫遗物（{why}）")
    return True


def on_status(ctx: Ctx, seen: Seen) -> None:
    s = ctx.state
    job = ctx.services.get("status_read")
    if job is None:                              # 不是我要看的（手动点开的，或者读完了还没关掉）：关掉
        tap_key(ctx, seen, "status.close", "关闭（「现在的状况」看完了）")
        return
    got = ctx.eyes.status_relics(seen.img)
    if got is None:
        _fail(ctx, seen, "「现在的状况」上的字读不了（读字的组件不可用），遗物清单没法核对")
    if not got and not job["found"] and not job.get("tabbed"):
        job["tabbed"] = True                     # 一件都没读到：也许停在「角色」页签上
        tap_key(ctx, seen, "status.tab_relics", "迷宫遗物页签（这一屏上没看到遗物）", release=False)   # 换页签：本来就还是这一页
        return
    bad = [t for rid, t in got if rid is None]
    if bad:
        job["unread"] += 1
        if job["unread"] <= UNREAD_LOOKS:
            ctx.r.pause(0.6)
            ctx.keep_going()
            return
        _fail(ctx, seen, "「现在的状况」里有遗物的名字认不出来：" + "、".join(bad[:4]))
    job["unread"] = 0
    new = [rid for rid, _t in got if rid not in job["found"]]
    job["found"] += new
    want = s.hud.relics
    job["idle"] = 0 if new else job["idle"] + 1
    done = (want is not None and len(job["found"]) >= want) or job["idle"] >= BOTTOM_LOOKS
    if not done and job["swipes"] < MAX_SWIPES:
        job["swipes"] += 1
        ctx.r.swipe(seen, SWIPE[0], SWIPE[1], f"遗物列表往上拖一排（已经读到 {len(job['found'])} 件"
                    + (f"，地图上写着 {want} 件）" if want is not None else "）"), duration=0.55, hold_end=0.3)
        return
    found = job["found"]
    if want is not None and len(found) != want:
        _fail(ctx, seen, f"「现在的状况」里读到 {len(found)} 件遗物，地图上写着 {want} 件，对不上")
    _apply(ctx, found)
    ctx.services.pop("status_read", None)
    tap_key(ctx, seen, "status.close", "关闭（遗物读完了）")


def _apply(ctx: Ctx, found: list[int]) -> None:
    s = ctx.state
    table = getattr(ctx.eyes, "relic_table", None) or {}
    before = list(s.relics)
    s.relics = list(found)
    s.tmp.fresh_relics.clear()
    s.relics_seen = True
    s.fast_pending_relics = 0
    s.check_counts()
    name = lambda r: str((table.get(r) or {}).get("名字") or r)   # noqa: E731
    ctx.log.say(f"      照「现在的状况」核对了遗物，这一局手里有 {len(found)} 件：" + "、".join(name(r) for r in found) + "。")
    ctx.log.event("relics_reread", relics=list(found), before=[r if isinstance(r, int) else "?" for r in before])


def _fail(ctx: Ctx, seen: Seen, why: str) -> None:
    ctx.services.pop("status_read", None)
    halt(ctx, seen, "status_unread", why + "。遗物清单拿不准就不往下打，停下（可以手动关掉这个窗口后重新开始）")


PAGES = {
    # 不限阶段：程序一开始游戏就停在这个窗口上（上次读到一半停下的）也先关掉，回到地图再照常接手。一屏一屏拖着读，同一个页面上要做很多步
    "dlg_status": Page(on_status, same_limit=MAX_SWIPES + 8),
}

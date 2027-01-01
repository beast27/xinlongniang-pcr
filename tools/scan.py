"""扫描持有角色、账号强化或 ★5 特别装备，写入账号数据（data/account.json）。
怎么扫见 longniang_pcr/account/scan.py，怎么转成账号数据见 longniang_pcr/account/convert.py。

请先把游戏停在「角色一览」。持有角色从「我的队伍编组」读取。
命令行：python tools/scan.py [--account 只试公主骑士强化那一段] [数字 = 最多读几个角色，试的时候用]
        [--enhancements 扫描账号强化] [--alpha-all 阿尔法强化按全部点满写] [--alpha 只读阿尔法强化] [--ex5 只扫描 ★5 特别装备]
阿尔法强化（黎明界的强化树）要扫描自己去读（2026-12-02 用户定：不问）；那一页还没有样本截图、还读不出来，读出来之前沿用上一份。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, profiles  # noqa: E402
from longniang_pcr.account import convert, knight, scan  # noqa: E402
from longniang_pcr.account.roster_scan import RosterScan  # noqa: E402
from longniang_pcr.account.store import Account  # noqa: E402
from longniang_pcr.ops.device.device import Device, DeviceError  # noqa: E402
from longniang_pcr.ops.faces import FaceBook  # noqa: E402
from longniang_pcr.ops.human import Human, HumanParams  # noqa: E402
from longniang_pcr.ops.runner import Halt  # noqa: E402
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped  # noqa: E402
from longniang_pcr.ops.vision.pages import PageBook  # noqa: E402
from longniang_pcr.sim.simulator import gamedata_for_tools  # noqa: E402
from longniang_pcr.ui import console  # noqa: E402
from longniang_pcr.ui.runlog import RunLog  # noqa: E402

ACCOUNT = profiles.current().account


def previous_account() -> Account | None:
    try:
        return Account.load(ACCOUNT)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_ex5_fit(gd, items: list, log: RunLog) -> None:
    """记录文件夹里另存一份「仓库里每一种 ★5 特别装备 → 能装它的角色」（给人看，判断模块自己按游戏资料分）。"""
    owned = previous_account()
    units = list(owned.units) if owned is not None else [u.id for u in gd.units.values() if u.playable]
    fits = convert.ex_fits(gd, items, units)
    rows = {}
    for iid, who in sorted(fits.items()):
        x = gd.ex_items.get(iid)
        rows[str(iid)] = {"名字": x.name if x else str(iid), "类别": int(x.category) if x else 0,
                          "几件": sum(1 for it in items if int(it.get("id") or 0) == iid),
                          "能装的角色": [gd.units[u].name if u in gd.units else str(u) for u in who]}
    try:
        (log.dir / "ex5_fit.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        log.say(f"  每一种 ★5 特别装备能装的角色另存在记录文件夹的 ex5_fit.json 里（{len(rows)} 种）。")
    except OSError as e:
        log.say(f"  ! ex5_fit.json 没存上：{e}")


def main() -> int:
    console.setup()
    cfg = config.load()
    ex_only = "--ex5" in sys.argv[1:]
    enhancements = "--enhancements" in sys.argv[1:]
    with RunLog.configured("scan_ex5" if ex_only else "scan_enhancements" if enhancements else "scan", cfg) as log:
        return _main(cfg, ex_only, enhancements, log)


def _main(cfg, ex_only, enhancements, log) -> int:
    log.brief = not bool(cfg.get("detail_output", False))
    log.say("")
    limit = next((int(a) for a in sys.argv[1:] if a.isdigit()), scan.MAX_CHARS)
    alpha_all: bool | None = True if ("--alpha-all" in sys.argv[1:] or (cfg.get("account") or {}).get("alpha_all")) else None
    log.say("  新龙娘pcr · " + ("扫描装备" if ex_only else "扫描账号强化" if enhancements else "扫描持有角色"))
    if "--alpha" in sys.argv[1:]:
        log.say("  只读黎明界的「阿尔法强化」：走到那一页从左拖到右，看每个节点的颜色。节点、「批量解锁」「前往可解锁地点」都不点。")
        log.say("  请先把游戏停在底下有导航栏的页面（主页、角色、冒险……），或者迷宫首页、阿尔法强化页。")
    elif ex_only:
        log.say("  只读仓库里的 ★5 特别装备：主菜单 → 道具 → 特别装备，筛成只看 ★5，一件一件点开看名字和副属性。")
        log.say("  分解、卸下、强化、上限解锁、装备、一键分解、锁都不碰。请先把游戏停在底下有导航栏的页面。")
    elif enhancements or "--account" in sys.argv[1:]:
        log.say("  读取公主骑士的属性等级、属性技能、大师技能和职能精通。请先停在底部有导航栏的页面，或公主骑士强化页。")
        if enhancements:
            log.say("  随后读取黎明界阿尔法强化。只查看现有强化，不操作升级。")
    else:
        log.say("  从「角色一览」打开「我的队伍编组」，清空临时选中角色，再逐行识别头像，结束时点击「取消」。")
        log.say("  扫完整轮后，用确认持有的角色覆盖本地名单，仍持有的角色沿用原练度。")
    gd = gamedata_for_tools(cfg, log)
    if gd is None:
        log.say("  × 没有游戏资料：角色名单和编号都出自它（PCRCalculator 的国服数据）。先在设置里填好模拟程序在哪，让它开一次。")
        log.close()
        return 1
    code = 0
    dev = watcher = None
    faces = FaceBook(paths.PROJECT_ROOT / "data" / "learned" / "faces.json", seed=paths.PROJECT_ROOT / "data" / "faces.json")
    try:
        units = scan.load_units(gd)
        faces.limit(units)
        log.say(f"  国服数据（{gd.version}）里玩家能拥有的角色有 {len(units)} 个。")
        dev = Device.open(log)
        d = dev.describe()
        log.say(f"  已连接 {d['serial']}（{d['size'][0]}×{d['size'][1]}），截图：{d['screenshot']}，触摸：{d['touch']}")
        log.event("device", **d)
        if not dev.can_touch:
            raise Halt("MuMu 的触摸接口没连上，这一项做不了")
        stop = StopFlag()
        watcher = HotkeyWatcher(stop, str(cfg.get("stop_key", "F12"))).start()
        human = Human(dev, HumanParams.from_dict(cfg.get("human")), stop)
        enhancement_probe = "--account" in sys.argv[1:] or "--alpha" in sys.argv[1:]
        scan_type = scan.Scan if enhancements or ex_only or enhancement_probe else RosterScan
        sc = scan_type(dev, PageBook(paths.PROJECT_ROOT / "assets" / "pages"), human, log, stop, faces, units,
                       max_chars=limit, gd=gd)
        if enhancements:
            res = sc.run_enhancements(scan_alpha=not alpha_all)
            try:
                acc = Account.load(ACCOUNT)
            except FileNotFoundError:
                acc = Account()
            al = res.alpha
            ok, notes = convert.merge_enhancements(acc, gd, res.knight, None if al is None else al.nodes,
                                                    "" if al is None else al.why, alpha_all)
            for line in notes:
                log.say("  " + line)
            if not ok:
                log.say("  ! 没有读到可写入的账号强化，保留原数据。")
                log.dump_recent("scan_incomplete")
                return 1
            acc.updated = ""
            acc.save(ACCOUNT)
            log.say(f"  账号强化已保存。用时 {res.seconds:.0f} 秒。")
            return 0
        if ex_only:
            res = sc.run_ex5()
            if res.ex5 is None or res.ex5.get("why"):
                why = (res.ex5 or {}).get("why") or "没有读到特别装备列表"
                log.say(f"  ! 特别装备扫描未完成：{why}。保留原有装备数据。")
                log.dump_recent("scan_incomplete")
                return 1
            read = res.ex5["items"]
            if any(x.id is None for x in read):
                log.say("  ! 有装备没认出来，保留原有装备数据。")
                log.dump_recent("scan_incomplete")
                return 1
            items = [x.to_dict() for x in read]
            summary = convert.ex5_summary(gd, items)
            try:
                prev = Account.load(ACCOUNT)
            except FileNotFoundError:
                prev = Account()
            if res.ex5.get("end") != "empty" and len(items) < len(prev.ex5):
                log.say("  ! 未见列表末尾空格且新记录少于原库存，保留原数据。")
                log.dump_recent("scan_incomplete")
                return 1
            write_ex5_fit(gd, items, log)
            old_n = len(prev.ex5)
            prev.ex5 = items
            prev.updated = ""
            prev.save(ACCOUNT)
            log.say(f"  账号数据里的 ★5 特别装备改好了：{old_n} → {len(items)} 件。{summary}。用时 {res.seconds:.0f} 秒。")
            return 0
        if "--alpha" in sys.argv[1:]:            # 只试阿尔法强化那一段：读到什么打出来；读出来了就只改账号数据里的这一项
            res = sc.run_alpha()
            al = res.alpha
            if al is None or al.nodes is None:
                log.say(f"  阿尔法强化没读出来：{'' if al is None else al.why}。账号数据没动。")
                log.dump_recent("scan_incomplete")
                return 1
            prev = previous_account()
            if prev is None:
                log.say("  还没有账号数据（先完整扫描一次），这一次只报读到的，不写。")
                return 0
            old_n = len(prev.alpha_nodes)
            prev.alpha_nodes = sorted(al.nodes)
            prev.save(ACCOUNT)
            log.say(f"  账号数据里的阿尔法强化改好了：{old_n} → {len(prev.alpha_nodes)} 个节点。用时 {res.seconds:.0f} 秒。")
            return 0
        if "--account" in sys.argv[1:]:          # 只试公主骑士强化那一段：读到什么、对账对成什么都打出来，不写账号数据
            res = sc.run_account()
            log.say(f"  公主骑士强化读到的：{json.dumps(res.knight, ensure_ascii=False)}")
            fit = knight.fit(gd, res.knight)
            log.say(f"  对账：属性技能 {fit.pages} 页、大师技能 {fit.masters} 个、{'对上了' if fit.exact else '没对上'}。")
            for line in fit.notes:
                log.say("  " + line)
            log.say(f"  点了 {res.taps} 下，用时 {res.seconds:.0f} 秒。这一次没有写账号数据。")
            if fit.pages is None:
                log.dump_recent("scan_incomplete")
            return 0 if fit.pages is not None else 1
        res = sc.run()
        log.say("")
        log.say(f"  一共看了 {len(res.seen)} 个角色，确认 {len(res.seen) - len(res.unknown)} 个，用时 {res.seconds:.0f} 秒。")
        if res.unknown:
            log.say(f"  有 {len(res.unknown)} 张头像待确认，详见上方候选和已保存的头像截图。请在「角色与练度」筛选「未持有」核对并补登记。")
            log.dump_recent("scan_review")
        if not res.done:
            log.say("  名单未扫完，本次只补登记已确认的角色。")
            log.dump_recent("scan_incomplete")
        if len(res.seen) == len(res.unknown):
            log.say("  ! 没有确认任何持有角色，保留原名单。")
            log.dump_recent("scan_incomplete")
            return 1
        try:
            acc = Account.load(ACCOUNT)
        except FileNotFoundError:
            acc = Account()
        before = set(acc.units)
        added, removed, replaced = convert.merge_owned(acc, gd, res.seen, complete=res.done)
        added_ids = sorted(acc.units.keys() - before)
        removed_ids = sorted(before - acc.units.keys())
        if added or removed:
            acc.save(ACCOUNT)
        action = "已覆盖持有名单" if replaced else "已补登记持有名单"
        log.say(f"  {action}，{len(before)} → {len(acc.units)} 人。")
        for label, ids in (("新增持有", added_ids), ("从持有名单移出", removed_ids)):
            names = "、".join(gd.units[uid].name if uid in gd.units else f"角色 #{uid}" for uid in ids)
            log.say(f"  {label} {len(ids)} 人" + (f"　{names}。" if names else "。"))
        if removed:
            log.say("  如需找回移出角色的旧练度，可查看账号数据的上一份备份。")
        log.event("account_saved", units=len(acc.units), added=added, removed=removed, replaced=replaced,
                  exact=replaced and not res.unknown, scanned_all=res.done,
                  added_units=added_ids, removed_units=removed_ids)
    except Stopped as e:
        log.say(f"\n  已停止：{e}。")
        code = 1
    except (Halt, DeviceError) as e:
        log.say(f"\n  停下了：{e}")
        log.dump_recent("scan_halt")
        code = 1
    except Exception as e:  # noqa: BLE001 —— 程序自己的错：写进记录再停
        log.crash(e)
        code = 1
    finally:
        faces.save()
        if watcher is not None:
            watcher.close()
        if dev is not None:
            dev.close()
        log.say(f"  记录在：{log.dir}")
        log.close()
    return code


if __name__ == "__main__":
    code = main()
    console.pause()
    sys.exit(code)

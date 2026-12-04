"""扫描角色和练度：读出账号里有哪些角色和练度、公主骑士强化，写成账号数据（data/account.json，PCRCalculator 的字段）。
怎么扫见 longniang_pcr/account/scan.py，怎么转成账号数据见 longniang_pcr/account/convert.py。

请先把游戏停在「角色」列表（角色一览），或者某个角色的「角色强化」页。只翻页签、换角色、看强化详情。
命令行：python tools/scan.py [--quick 只读等级品级好感度] [--account 只试公主骑士强化那一段] [数字 = 最多读几个角色，试的时候用]
        [--alpha-all 阿尔法强化按全部点满写] [--alpha 只读阿尔法强化]
阿尔法强化（黎明界的强化树）要扫描自己去读（2026-12-02 用户定：不问）；那一页还没有样本截图、还读不出来，读出来之前沿用上一份。
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths  # noqa: E402
from longniang_pcr.account import convert, knight, scan  # noqa: E402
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

ACCOUNT = paths.PROJECT_ROOT / "data" / "account.json"
PROGRESS = paths.PROJECT_ROOT / "logs" / "scan_progress.json"     # 扫到一半停下时已经读过的角色（续扫用），扫完就删
PROGRESS_HOURS = 2.0                                              # 进度只在这么久以内算数：隔太久练度可能变了，从头读


def previous_account() -> Account | None:
    try:
        return Account.load(ACCOUNT)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def load_progress() -> dict[int, dict]:
    try:
        d = json.loads(PROGRESS.read_text(encoding="utf-8"))
        if time.time() - float(d.get("when", 0)) > PROGRESS_HOURS * 3600:
            return {}
        return {int(k): v for k, v in (d.get("units") or {}).items() if isinstance(v, dict)}
    except (OSError, ValueError):
        return {}


def save_progress(units: dict[int, dict]) -> None:
    try:
        PROGRESS.parent.mkdir(parents=True, exist_ok=True)
        tmp = PROGRESS.with_suffix(".tmp")
        tmp.write_text(json.dumps({"when": time.time(), "units": {str(k): v for k, v in units.items()}}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(PROGRESS)
    except OSError:
        pass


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
    log = RunLog("scan", keep=int((cfg.get("logs") or {}).get("keep_laps", 3) or 0))
    log.brief = not bool(cfg.get("detail_output", False))
    log.say("")
    quick = "--quick" in sys.argv[1:]
    limit = next((int(a) for a in sys.argv[1:] if a.isdigit()), scan.MAX_CHARS)
    alpha_all: bool | None = True if ("--alpha-all" in sys.argv[1:] or (cfg.get("account") or {}).get("alpha_all")) else None
    log.say("  新龙娘pcr · 扫描角色和练度")
    if "--alpha" in sys.argv[1:]:
        log.say("  只读黎明界的「阿尔法强化」：走到那一页从左拖到右，看每个节点的颜色。节点、「批量解锁」「前往可解锁地点」都不点。")
        log.say("  请先把游戏停在底下有导航栏的页面（主页、角色、冒险……），或者迷宫首页、阿尔法强化页。")
    elif "--ex5" in sys.argv[1:]:
        log.say("  只读仓库里的 ★5 特别装备：主菜单 → 道具 → 特别装备，筛成只看 ★5，一件一件点开看名字和副属性。")
        log.say("  分解、卸下、强化、上限解锁、装备、一键分解、锁都不碰。请先把游戏停在底下有导航栏的页面。")
    elif quick:
        log.say("  到「角色强化」页一个一个往后翻，读每个角色的名字、头像、等级、品级、好感度。只点列表里的第一张卡和右边的 ▶，别的都不碰。")
    else:
        log.say("  到「角色强化」页一个一个往后翻：每个角色读等级、品级、好感度，再翻右边四个页签读星级、专武、技能等级、装备；")
        log.say("  再进底下的「强化」读公主骑士强化：属性等级、属性技能（树从上到下看一遍 + 强化详情对账）、大师技能（看「任务」里写的个数）、")
        log.say("  职能精通（八个职能每个槽都点开看）。只翻页签、拖图、看说明和强化详情，任何强化 / 装备 / 购买 / 扭蛋的按钮都不碰。")
        log.say("  接着去「道具 → 特别装备」读仓库里全部 ★5 特别装备（筛成只看 ★5，一件一件看名字和副属性，分解、装备这些按钮都不碰）。")
        log.say("  角色多的话要一个多小时（三百个角色大约一小时），中途可以随时停，停了这一次就不写账号数据。")
        log.say("  最后再去黎明界读「阿尔法强化」（只拖图看颜色），读完停在迷宫首页。")
    if not {"--alpha", "--ex5"} & set(sys.argv[1:]):
        log.say("  请先把游戏停在「角色」列表，或者某个角色的强化页。")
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
        whole = not quick and limit >= scan.MAX_CHARS and not {"--account", "--alpha", "--ex5"} & set(sys.argv[1:])    # 只有整个账号的全扫才续扫、才记进度
        cache = load_progress() if whole else {}
        if cache:
            log.say(f"  上一次扫到一半停下了，读全了页签的角色这一次不重翻（只认一下是谁就点 ▶），上次记下了 {len(cache)} 个。")

        def keep(seen: scan.Seen) -> None:
            if whole:                            # 试几个 / 只读等级的那种不记：免得下一次全扫把试的时候读的当成刚读的
                cache[seen.uid] = {k: getattr(seen, k) for k in scan.DETAIL_KEYS}
                save_progress(cache)

        sc = scan.Scan(dev, PageBook(paths.PROJECT_ROOT / "assets" / "pages"), human, log, stop, faces, units,
                       max_chars=limit, full=not quick, account=not quick, cache=cache, on_unit=keep, gd=gd)
        if "--ex5" in sys.argv[1:]:              # 只试特别装备那一段：读出来了就只改账号数据里的这一项
            res = sc.run_ex5()
            items = [x.to_dict() for x in ((res.ex5 or {}).get("items") or []) if x.id is not None]
            write_ex5_fit(gd, items, log)
            prev = previous_account()
            if prev is None or not items:
                log.say("  " + ("还没有账号数据（先完整扫描一次），" if prev is None else "一件都没认出来，") + "这一次只报读到的，不写。")
                return 0 if items else 1
            old_n = len(prev.ex5)
            prev.ex5 = items
            prev.save(ACCOUNT)
            log.say(f"  账号数据里的 ★5 特别装备改好了：{old_n} → {len(items)} 件。{convert.ex5_summary(gd, items)}。用时 {res.seconds:.0f} 秒。")
            return 0
        if "--alpha" in sys.argv[1:]:            # 只试阿尔法强化那一段：读到什么打出来；读出来了就只改账号数据里的这一项
            res = sc.run_alpha()
            al = res.alpha
            if al is None or al.nodes is None:
                log.say(f"  阿尔法强化没读出来：{'' if al is None else al.why}。账号数据没动。")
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
            return 0 if fit.pages is not None else 1
        res = sc.run()
        log.say("")
        log.say(f"  一共看了 {len(res.seen)} 个角色，认出 {len(res.seen) - len(res.unknown)} 个，点了 {res.taps} 下，用时 {res.seconds / 60:.1f} 分钟。")
        if res.unknown:
            log.say(f"  没认出来的 {len(res.unknown)} 个（画面存在记录文件夹里）：" + "、".join(s.text or "？" for s in res.unknown[:10]))
        if not res.done:
            log.say("  ! 没有转完一圈，这一次不写账号数据（只读了一半的话，没读到的会被当成没有）。")
            return 1
        prev = previous_account()
        al = res.alpha
        ex = res.ex5 or {}
        items = [x.to_dict() for x in ex.get("items") or [] if x.id is not None]
        acc, notes = convert.make_account(prev, res.seen, gd, res.knight, alpha_all=alpha_all,
                                          alpha=None if al is None else al.nodes, alpha_why="" if al is None else al.why,
                                          ex5=items if items else None,
                                          ex5_why=ex.get("why", "") if res.ex5 is not None else "这一次没读")
        if items:
            write_ex5_fit(gd, items, log)
        acc.save(ACCOUNT)
        PROGRESS.unlink(missing_ok=True)         # 扫完了：续扫用的进度不要了，下一次从头读
        log.say(f"  账号数据写好了：{ACCOUNT}" + ("（没扫的几项沿用上一份）" if prev else ""))
        for line in notes:
            log.say("  " + line)
        log.event("account_saved", units=len(acc.units), notes=notes)
    except Stopped as e:
        log.say(f"\n  已停止：{e}。")
    except (Halt, DeviceError) as e:
        log.say(f"\n  停下了：{e}")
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

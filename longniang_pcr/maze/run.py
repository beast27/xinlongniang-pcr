"""「黎明界迷宫」这一项功能的入口：把设备、识图、模拟程序、判断模块、各子流程装起来，交给外圈去打。

入口只管装配和收尾（连不上、停下、出错时把话说清楚，手指抬起来）；怎么打都在各子流程里。
模拟程序：新龙娘pcr 的窗口开着的话接上它开的那一个；没有就自己开一个，结束时关掉。开打之前先热身（见 Simulator.warm_up）。
"""
from __future__ import annotations

import dataclasses

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from longniang_pcr.ops import afk as AFK
from longniang_pcr import config, paths, profiles
from longniang_pcr.ui import console
from longniang_pcr.ops import gpu, ocr
from longniang_pcr.maze import guilds as GD
from longniang_pcr.ops import hands as HD
from longniang_pcr.ui import notify as NT
from longniang_pcr.ops.device.device import Device, DeviceError
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.ops.human import LATE_MS, Human, HumanParams
from longniang_pcr.ops import perf as PF
from longniang_pcr.account.store import Account
from longniang_pcr.judge import Judge, JudgeDown
from longniang_pcr.sim.simulator import SimDown, SimNet, Simulator, cn_time_text
from longniang_pcr.ops.names import NameBook
from longniang_pcr.maze.options import RunOptions, load_enemies, queue_text
from longniang_pcr.ui.runlog import RunLog
from longniang_pcr.ops.runner import Halt, Limits, Runner
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped
from longniang_pcr.ops.vision.pages import PageBook
from longniang_pcr.maze import battle, depart, event, finish, map, opening, reward, shop, status, table, team
from longniang_pcr.maze.eyes import Eyes, load_buttons
from longniang_pcr.maze import exset as EXS
from longniang_pcr.maze.session import Outcome, Session, summary_lines

TITLE = "新龙娘pcr · 黎明界迷宫"
FLOWS = (depart, map, status, team, battle, reward, event, shop, finish)
TILES = 31                  # 一整局的格子数（五个区域，最后一格是最终首领）


def load_account(log: RunLog) -> Account | None:
    """账号数据（扫描角色和练度写的）。没有、读不了都返回 None，并说清楚。"""
    path = profiles.current().account
    try:
        acc = Account.load(path)
    except FileNotFoundError:
        log.say("  × 还没有账号数据（data/account.json）。请扫描持有角色，或在「角色与练度」登记并填写。")
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.say(f"  × 账号数据读不了（{type(e).__name__}: {e}）。请检查账号文件或恢复其备份。")
        return None
    if not acc.units:
        log.say("  × 账号数据里一个角色都没有。请扫描持有角色，或在「角色与练度」登记。")
        return None
    return acc


def start_sim(cfg: dict[str, Any], log: RunLog, account: Account, stop: StopFlag) -> Simulator | None:
    """接上（或者开）模拟程序，热身。不成功返回 None（已经说清楚原因）。"""
    sim = Simulator(cfg, log)
    log.say("  连接 PCRCalculator 的模拟程序……")
    said = [0.0]

    def tick(waited: float) -> None:
        stop.check()
        if waited - said[0] >= 10:
            said[0] = waited
            log.say(f"    模拟程序还在准备（{waited:.0f} 秒）……")
    try:
        started = sim.start(tick=tick)
    except (KeyboardInterrupt, Stopped):
        sim.close()
        raise
    if not started:
        log.say(f"  × 没接模拟：{sim.status.reason}")
        log.say("    还没有训练数据，编队只问判断模块、判断模块只问模拟，所以这一项做不了。看一下界面上方「模拟」那一行（还没有模拟程序、没接上的时候点它）。")
        sim.close()
        return None
    st = sim.status
    log.say(f"  模拟程序：PCRCalculator {st.version or '（版本认不出）'}，国服数据 {cn_time_text(st.cn_version)}"
            f"{'（接上了窗口开着的那一个）' if not st.owner else ''}。")
    difficulty = int(cfg["maze"].get("difficulty", 5) or 5)
    if difficulty != 5 or sim.warm_ready(account):
        return sim
    total = len(sim.warm_battles(account, difficulty))
    t0 = time.time()
    shown = {"done": 0, "at": t0, "files": 0, "fails": 0}

    def prog(done: int, all_: int) -> None:
        """64 场说一次；在下载资源的时候，每 20 秒说一次下到哪了（下得慢不是卡住了）。"""
        net = sim.net
        files, fails = (net.files, net.tries_failed) if net is not None else (0, 0)
        now = time.time()
        moved = files != shown["files"] or fails != shown["fails"]
        if done - shown["done"] >= 64 or done == all_ or (moved and now - shown["at"] >= 20):
            shown.update(done=done, at=now, files=files, fails=fails)
            extra = f" · {net.brief()}" if net is not None and net.brief() else ""
            log.say(f"    热身 {done}/{all_} 场（{now - t0:.0f} 秒）{extra}")
    log.say(f"  模拟程序热身（{total} 场起）：{sim.warm_outline(account, difficulty)}。下载进度会写在这里。")
    try:
        ok = sim.warm_up(account, difficulty, progress=prog, stop=stop.is_set)
    except KeyboardInterrupt:
        sim.close()
        raise
    except SimDown as e:
        log.say(f"  × 模拟程序热身没做完：{e}")
        if sim.net is not None and sim.net.files:
            log.say(f"    这一次已经下好的（{sim.net.files} 个文件，{sim.net.bytes / 1e6:.0f} MB）存在电脑上了，下次不用再下。")
        sim.close()
        return None
    if not ok:
        log.say("  已停止：热身没做完（已经下好的资源存在电脑上了，下次接着来）。" if stop.is_set() else "  × 模拟程序热身没做完。")
        sim.close()
        return None
    if sim.warm_report is not None and sim.warm_report.text():
        log.say(f"  热身：{sim.warm_report.text()}")
    if sim.warm_failed:
        log.say(f"  热身有 {sim.warm_failed} 场没有成功结果。{sim.net.why if sim.net else ''}")
    return sim


def lap_limits(cfg: dict[str, Any]) -> Limits:
    """一局的点击和时间额度：一格最多大约 55 下点击、5 分多钟（一场打满的战斗加上前后页面、编队翻名单）。"""
    lim = cfg.get("limits", {})
    return Limits(max_taps=60 + 55 * TILES, max_seconds=420.0 + 320.0 * TILES,
                  unknown_timeout=float(lim.get("unknown_timeout", 20)), wait_timeout=float(lim.get("wait_timeout", 90)),
                  unknown_wait=max(0.0, float(lim.get("unknown_wait", 1800))))


def dev_helper(runner: Runner, cfg: dict[str, Any], log: RunLog) -> Any:
    """只在开发用的电脑上：tools/dev/claude_help.py 在、而且设置里开了，才挂上「认不出的画面问 Claude」。发布包里没有 tools/dev。"""
    path = paths.PROJECT_ROOT / "tools" / "dev" / "claude_help.py"
    if not path.is_file() or not (cfg.get("claude_help") or {}).get("on"):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("claude_help", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    helper = mod.Helper(runner, cfg)
    log.say("  认不出的画面会先问 Claude（只在这台电脑上，用你自己的 API 额度）" + ("。" if helper.key else "——但环境变量 ANTHROPIC_API_KEY 是空的，这一次用不上。"))
    return helper


def intro(log: RunLog, opts: RunOptions, cfg: dict[str, Any]) -> None:
    """开工前把这一次会做什么说清楚。"""
    mz = cfg["maze"]
    log.say("")
    log.say(f"  {TITLE}")
    source = log.source_id = paths.source_id()
    log.say(f"  源码版本 {source}")
    log.event("source", source_id=source)
    if opts.brush_before:
        log.say(f"  新开一局前按当前排队任务的公会刷难度 {opening.DIFFICULTY}，刷到符合条件的开局后再打。")
    if opts.spend:
        log.say(f"  排队：{queue_text(opts.queue)}（公会:局数）。每一局五个区域走到最终首领跟前，打掉它、结算——成功打完才算一局，每局用 1 张门票"
                "（这一次勾了「使用门票」）。")
        if opts.settle:
            log.say(f"  分数线 {opts.settle:,}：走到最终首领跟前先算「把它打掉能得多少分」，没到就「撤退（无报酬）」重打——门票不用、不算一局"
                    f"（最多允许 {mz['settle_max_tries']} 局没到分）。")
            if opts.resume:
                log.say("  接着打时若无法恢复此前的战斗计数，本局会继续打最终首领。通关会结算并使用门票，分数以结算页为准。")
    else:
        guild = opts.queue[0][0] if opts.queue else GD.SCORE
        log.say(f"  公会：{guild}。没勾「使用门票」：这一轮只走一局，到了最终首领前再问你。"
                "选择继续才会打最终首领并在结算时用 1 张票；否则保留当前局。")
    log.say("  编队、开局三人、招募、遗物、印记、公会管理协会：都问判断模块。事件照事件表。战斗里只点「立即发动」（全 SET）和四倍速。")
    log.say("  商店购买策略：" + ("看完整批货，按期望分数购买（V1.05）。" if opts.shop_expected else "按原有购买规则。"))
    if opts.keep_team:
        log.say("  普通战斗首次挑战沿用已确认的五人队伍，失败后换队重打。")
    if getattr(opts, "high_star", False):
        log.say("  选遗物奖励只选高星：遗物三选一只在星数最高的几件里挑，挑哪件还是判断模块定（星数看不出来的那次照平常选）。")
    picked = [f.metadata["label"] for f in opts.reroll_fields() if getattr(opts, f.name)]
    cap = mz["max_restarts_reroll"] if picked else mz["max_restarts"]
    log.say("  重开选项：" + ("、".join(picked) if picked else "一个都没勾") + f"；最多重开 {cap} 次（撤退重开不用门票）。")
    log.say(f"  判断时间：普通战斗、极难战斗和各种选择每次最多 {opts.think} 秒，首领战每次最多 {opts.boss_think} 秒（都按九成收手）；"
            f"性能档位：{PF.level_of(opts.perf)}。")
    log.say("  " + ("请把游戏停在「迷宫首页」，或者直接停在进行中那一局的地图上（勾了「接着打进行中的一局」）。" if opts.resume
                    else "请先把游戏停在「迷宫首页」。"))


def judge_time_lines(times: list[dict[str, Any]]) -> list[str]:
    """运行结束时报：每场战斗编队时判断模块（快速判断）想了多久、有没有超过时限（2026-12-04 12:25 用户要的）。
    times 里每一条 {kind 战斗种类, area 区域, seconds 用时, limit 时限, method 哪种判断}，由编队那一步记（team.decide）。"""
    if not times:
        return []
    kinds = {"normal": "普通", "extreme": "极难", "boss": "首领"}
    out = []
    for k in ("normal", "extreme", "boss"):
        got = [j for j in times if j["kind"] == k]
        if got:
            lim = max(j["limit"] for j in got)
            out.append(f"{kinds[k]}战 {len(got)} 场：判断最长 {max(j['seconds'] for j in got):.1f} 秒、平均 {sum(j['seconds'] for j in got) / len(got):.1f} 秒"
                       f"（时限 {lim:g} 秒）。")
    over = [j for j in times if j["seconds"] > j["limit"]]
    head = f"编队时的快速判断一共 {len(times)} 场，" + ("全部在时限内。" if not over else
                                                     f"{len(over)} 场超过了时限：" + "；".join(
                                                         f"区域 {j['area']} {kinds.get(j['kind'], j['kind'])}战 {j['seconds']:.1f} 秒（限 {j['limit']:g} 秒）"
                                                         for j in over[:8]) + "。")
    return [head] + out


def expected_borrowed(account: Account, judge: Any) -> Any:
    """按账号数据算「这个角色在黎明界里是不是 NPC 版」：不在账号，或练度低于 NPC（规则见 `sim.request.below_npc`）。
    视觉层不参与这个判断，它只用于模拟换练度、先验选表和统计。"""
    from longniang_pcr.sim.request import below_npc

    def borrowed(unit: int) -> bool:
        own = account.units.get(unit)
        if own is None:
            return True
        gd = getattr(judge, "gd", None)
        npc = gd.npc.get(unit) if gd is not None else None
        return npc is not None and below_npc(own, npc, gd.units.get(unit))

    return borrowed


def exclusion_path() -> Path:
    return profiles.current().root / "data" / "learned" / "ex_exclude.json"

def _ex_seen() -> dict[str, Any]:
    try:
        d = json.loads(exclusion_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ex_exclude(opts: RunOptions, dev: Any, human: Any, log: RunLog, stop: Any) -> RunOptions:
    """勾了「编完队自动装备特别装备」：去设定里把「特别装备一键装备时的排除设定」改成「关闭」（界面上同意过才勾得上）。
    只在第一次去（2026-12-03 02:16 用户定：正式版只有第一次勾的时候去看、去改，后面就不用了）：在设定里亲眼核对过一次是「关闭」
    （记在 data\\learned\\ex_exclude.json），以后每次开始都不再去。还没核对过、画面底下又没有导航栏（停在一局的地图里）去不了：
    这一次不自动装备，说清楚。别的不对照常停下（Halt）。"""
    seen = _ex_seen()
    if seen.get("result") in ("off", "changed"):
        log.say(f"  勾了「编完队自动装备特别装备」：{seen.get('at', '以前')} 已经在设定里核对过「特别装备一键装备时的排除设定」是「关闭」，"
                "这次不再去看（只在第一次勾的时候去设定看、去改）。")
        log.event("ex_exclude", result="remembered", at=seen.get("at", ""))
        return opts
    log.say("  勾了「编完队自动装备特别装备」（第一次）：先去游戏的「设定 → 角色 → 特别装备」看「特别装备一键装备时的排除设定」。")
    try:
        res = EXS.checker_for(dev, human, log, stop).run()
    except EXS.NotHere:
        log.say("  ! 现在的画面底下没有导航栏（比如停在一局迷宫的地图里），去不了设定：这一次不自动装备特别装备。"
                "想用的话把游戏停在主页、冒险页或者迷宫首页再开始。")
        log.event("ex_exclude", result="not_here")
        return dataclasses.replace(opts, equip=False)
    log.event("ex_exclude", result=res)
    try:
        path = exclusion_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"result": res, "at": time.strftime("%Y-%m-%d %H:%M")}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return opts


def main(argv: list[str] | None = None, soak: int = 0) -> int:
    """soak：只在开发时用的连跑测试——不用门票，走到最终首领跟前就撤退再来，连着成这么多次才算完。"""
    console.setup()
    opts, rest = RunOptions.from_args(list(sys.argv[1:] if argv is None else argv))
    cfg = config.load()
    with RunLog.configured("maze", cfg) as log:
        return _main(opts, rest, soak, cfg, log)


def _main(opts, rest, soak, cfg, log) -> int:
    log.brief = not bool(cfg.get("detail_output", False))
    if rest:
        log.say(f"  ! 这几个参数不认识，没有用上：{' '.join(rest)}")
    enemies = load_enemies(paths.PROJECT_ROOT / "data")
    if opts.brush_before and not opts.resume:
        try:
            opening.preflight(opts, enemies, int(cfg["maze"]["difficulty"]), require_installed=False)
        except opening.OpeningError as exc:
            log.say(f"  × {exc}")
            log.close()
            return 1
    intro(log, opts, cfg)
    if soak:
        log.say(f"  连跑测试：不用门票，十个公会轮着打，每一局走到最终首领跟前就「撤退（无报酬）」再开下一局；"
                f"每个公会至少成一次、最后连着 {soak} 次不出问题才算完。")
    account = load_account(log)
    if account is None:
        log.close()
        return 1
    key = str(cfg.get("stop_key", "F12"))
    stop = StopFlag()
    if opts.gpu_acceleration:
        setup_watcher = HotkeyWatcher(stop, key).start()
        try:
            gpu.configure(True, log, stop)
            stop.check()
        except (KeyboardInterrupt, Stopped) as exc:
            log.say(f"  已停止 GPU 准备（{str(exc) or 'Ctrl+C'}）。")
            log.close()
            return 1
        finally:
            setup_watcher.close()
    else:
        gpu.configure(False, log, stop)
    watcher = HotkeyWatcher(stop, key).start()
    try:
        sim = start_sim(cfg, log, account, stop)
    except (KeyboardInterrupt, Stopped) as e:
        watcher.close()
        log.say(f"\n  已停止（{str(e) or 'Ctrl+C'}）。")
        log.close()
        return 1
    if sim is None:
        watcher.close()
        log.close()
        return 1
    try:
        dev = Device.open(log)
    except DeviceError as e:
        watcher.close()
        log.say(f"  × 连不上模拟器：{e}")
        if sim is not None:
            sim.close()
        log.close()
        return 1
    d = dev.describe()
    log.say(f"  已连接 {d['serial']}（{d['size'][0]}×{d['size'][1]}），截图：{d['screenshot']}，触摸：{d['touch']}")
    log.event("device", **d)
    if not dev.can_touch:
        watcher.close()
        log.say("  × MuMu 的触摸接口没连上，这一项做不了（工具只用这个接口点，不用别的办法）。")
        dev.close()
        if sim is not None:
            sim.close()
        log.close()
        return 1
    if tuple(d["size"]) != (1920, 1080):
        log.say(f"  ! 画面不是 1920×1080（现在是 {d['size'][0]}×{d['size'][1]}），识别是按 1920×1080 做的，可能认不准。")

    sim.cancel_check = stop.check
    log.say(f"  紧急停止：{'随时按 ' + key + '（在哪个窗口按都行），或' if watcher.active else ''}"
            f"{'点界面上的「停止」' if os.environ.get('LNPCR_GUI') else '在这个窗口按 Ctrl+C'}。")
    book = PageBook(paths.PROJECT_ROOT / "assets" / "pages")
    human = Human(dev, HumanParams.from_dict(cfg.get("human")), stop, idle=bool(cfg["maze"].get("idle", False)))
    runner = Runner(dev, book, human, log, stop, step_mode=False, limits=lap_limits(cfg))
    if bool(cfg.get("notify", True)):
        runner.on_ask = lambda text: NT.toast("新龙娘pcr · 等你点一下", text)
    if opts.gpu_acceleration:
        log.say(f"  OCR 后端：{ocr.backend_name()}。")
    recover_on = bool(opts.recover)
    blind = recover_on and not ocr.available()   # 读字的组件不在：看不见「密码 / 验证码 / 支付」这些字，就不许它往回走
    recovery = AFK.Recovery(runner, on=recover_on and not blind, relaunch=bool(cfg["maze"].get("relaunch", True)))
    runner.recovery = recovery
    runner.helper = dev_helper(runner, cfg, log)
    hd = cfg.get("hands") if isinstance(cfg.get("hands"), dict) else {}
    hands = None
    if bool(hd.get("on", True)):
        hands = HD.Hands(match=hd.get("match"), quiet=float(hd.get("quiet", HD.QUIET) or HD.QUIET))
        if hands.start():
            runner.hands = hands
        else:
            hands = None
    awake = bool(cfg.get("keep_awake", True)) and AFK.keep_awake(True)
    log.say("  挂机：" + ("换日、连接出错、退回标题画面时自己走回迷宫接着打（见到密码、验证码、实名、支付、充值这些字就停）" if recover_on and not blind
                         else "! 读字的组件没装好，看不出画面上写的是什么，所以遇到换日、掉线会停下" if blind
                         else "已关闭掉线后走回迷宫，仍会尝试已确认的游戏内「重试」")
            + ("；运行期间不让电脑自己睡眠（屏幕可以关）。" if awake else "。"))

    judge = None
    if sim is not None:
        cfg.setdefault("judge", {})["seconds"] = {**(cfg["judge"].get("seconds") or {}), **opts.judge_seconds()}
        cfg["judge"]["experimental_speed"] = opts.experimental_speed
        cfg["judge"]["fast_mode"] = opts.fast_mode
        level = PF.level_of(opts.perf)
        ok, note = PF.apply(sim.status.pid, level, custom=opts.custom_cpus)
        if level != PF.DEFAULT or not ok:
            log.say(f"  性能档位：{note if ok else '没设上（' + note + '），照原来的样子跑'}。")
        if ok and level not in (PF.DEFAULT, "自定义"):
            log.say(f"    这一档同样的时间里算得少：想算得和高性能下一样细，判断时间要放到约 {PF.equivalent(opts.think, level):.0f} 秒、"
                    f"首领判断时间约 {PF.equivalent(opts.boss_think, level):.0f} 秒（现在是 {opts.think} / {opts.boss_think} 秒）。"
                    "每道选择题最少要算两百来场，时间给得太短会超时一些。")
        log.event("perf", level=level, ok=ok, note=note, pid=sim.status.pid,
                  custom_cpus=opts.custom_cpus if level == "自定义" else None,
                  affinity=PF.read(sim.status.pid), judge_seconds=opts.judge_seconds(), fast_mode=opts.fast_mode)
        judge = Judge(sim, account, cfg, log)
    out, code, started = Outcome(), 0, time.time()
    judge_times: list[dict[str, Any]] = []
    faces = FaceBook(paths.PROJECT_ROOT / "data" / "learned" / "faces.json", seed=paths.PROJECT_ROOT / "data" / "faces.json")
    try:
        if judge is not None:
            judge.start()
            faces.limit(judge.units)
            log.say(f"  判断模块准备好了：账号 {len(account.units)} 个角色（{account.source}，{account.updated}），游戏资料认识 {len(judge.units)} 个角色、"
                    f"{len(judge.relics)} 件遗物，难度 {judge.difficulty}。"
                    f"头像库认识 {len(faces.known())} 个角色；读字的组件：{'可用' if ocr.available() else '没装好（名字读不了，只靠头像认）'}。")
            units = judge.units
            pages = table.build(*FLOWS)
        faces.limit(units)
        eyes = Eyes(book, faces, NameBook(units), enemies, load_buttons(paths.PROJECT_ROOT / "assets"))
        if judge is not None:
            eyes.relic_table = judge.relics
        profile = profiles.current()
        gbook = GD.GuildBook(profile.guilds)
        shared = {"event_defaults": event.load_defaults(paths.PROJECT_ROOT / "data"), "soak": soak,
                  "soak_file": profile.root / "logs" / "soak.json", "judge_times": judge_times, "enemies": enemies,
                  "check_sim": sim.check_live, "expected_borrowed": expected_borrowed(account, judge)}
        if opts.equip:
            opts = ex_exclude(opts, dev, human, log, stop)
        session = Session(runner, pages, opts, cfg, judge, eyes, gbook, recovery, shared)
        out = session.out
        log.say("")
        out = session.run()
        code = out.code
    except Stopped as e:
        out.stopped, out.ending = True, f"已停止，{out.stop_phase}"
        log.say(f"\n  已停止：{e}。{out.stop_phase}。")
        log.event("stopped", why=str(e), phase=out.stop_phase)
        if runner.awaiting_help:
            log.dump_recent("unresolved_manual_help")
    except (JudgeDown, SimNet) as e:
        out.ending, code = f"停下了：{e}", 1
        log.say(f"\n  停下了：{e}")
        log.say(f"  {out.stop_phase}。")
        log.event("halt", why=str(e))
        log.dump_recent("judge_error")
    except Halt as e:
        out.ending, code = f"停下了：{e}", 1
        log.say(f"\n  停下了：{e}")
        log.say(f"  {out.stop_phase}。")
        log.event("halt", why=str(e))
        log.dump_recent("halt")
    except KeyboardInterrupt:
        out.stopped, out.ending = True, f"已停止，{out.stop_phase}"
        log.say(f"\n  已停止（Ctrl+C）。{out.stop_phase}。")
        if runner.awaiting_help:
            log.dump_recent("unresolved_manual_help")
    except DeviceError as e:
        out.ending, code = f"设备出错：{e}", 1
        log.say(f"\n  × 设备出错：{e}")
        log.dump_recent("device_error")
    except Exception as e:  # noqa: BLE001 —— 程序自己的错：写进记录再停，别让它只在黑窗口里闪一下
        out.ending, code = f"工具自己出错了：{type(e).__name__}", 1
        log.crash(e)
        log.say(f"  {out.stop_phase}。")
    finally:
        if judge is not None:
            judge.close()
        # 性能档位跑完不改回「高」（2026-12-04 16:01 用户定）：模拟程序一直按选的这一档跑，下次开始跑时再按那时选的设
        if sim is not None:
            sim.close()
        faces.save()
        try:
            lines = summary_lines(TITLE, started, out)
            (log.root.parent / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
            if len(out.rows) > 1:
                log.say("")
                log.say("  —— 小结 ——")
                for line in lines:
                    log.say("  " + line)
        except OSError:
            pass
        if out.ending and not out.stopped and config.completion_notify(cfg):
            NT.toast(TITLE, out.ending)
        if awake:
            AFK.keep_awake(False)
        if hands is not None:
            hands.stop()
            if hands.waits:
                log.say(f"  这一次运行里你自己动手点过模拟器，工具停手让了 {len(hands.waits)} 次，一共 {sum(hands.waits):.0f} 秒。")
        if runner.hand_asks:
            log.say(f"  这一次运行里有 {len(runner.hand_asks)} 个画面认不出来、是你手动点过去的（一共等了 {sum(runner.hand_asks):.0f} 秒）。")
        if runner.press_held:
            late = [h for h in runner.press_held if h > LATE_MS]
            pin = runner.press_pinned
            log.say(f"  这一次运行点了 {len(runner.press_held)} 下，实际按住中位 {sorted(runner.press_held)[len(runner.press_held) // 2]:.0f} 毫秒、"
                    f"最长 {max(runner.press_held):.0f} 毫秒" + (f"；{len(late)} 下抬手晚了（超过 {LATE_MS:.0f} 毫秒）" if late else "，没有抬手晚的")
                    + ("；按下到抬手整段不让后台插进来" if pin == len(runner.press_held) else f"；其中 {pin} 下按下到抬手整段不让后台插进来" if pin
                       else "（这台电脑上用的是原来的点法：等待时让后台线程先走）") + "。")
            log.event("press_summary", taps=len(runner.press_held), late=len(late), longest=max(runner.press_held), pinned=pin)
        for line in judge_time_lines(judge_times):
            log.say("  " + line)
        if judge_times:
            over = [j for j in judge_times if j["seconds"] > j["limit"]]
            log.event("judge_summary", battles=len(judge_times), over=len(over), longest=max(j["seconds"] for j in judge_times))
        if recovery.log:
            log.say(f"  这一次运行里从游戏外面走回迷宫 {len(recovery.log)} 次：{'；'.join(recovery.log)}。")
        watcher.close()
        dev.close()
    log.say(f"  记录和截图在：{log.dir}")
    log.close()
    return code

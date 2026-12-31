"""图形界面的后台：在本机 127.0.0.1 上起一个带一次性口令的小网页，用 Edge / Chrome 的应用窗口打开。

- 页面是 tools/gui_page 里的三个文件（index.html、style.css、app.js），这里只管后台；
- 功能脚本作为子进程启动，它们打印的字收起来给页面看；脚本提问时页面上出回答按钮；一次只跑一项；
- 关掉窗口、或者很久收不到页面的消息，先让正在跑的功能停下再退出，不留一个看不见的进程继续点游戏；
- 「使用门票」和「接着打进行中的一局」不记上次的选择，别的选项记在 runtime/gui_prefs.json。
"""
from __future__ import annotations

import codecs
import re
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import features as FT  # noqa: E402
from gui_sim import SimKeeper, IDLE  # noqa: E402
from gui_storage import StoragePanel  # noqa: E402
from longniang_pcr.sim.server import open_local  # noqa: E402
from longniang_pcr.sim.simulator import OFF, latest_snapshot  # noqa: E402
from longniang_pcr import __version__, config, paths, profiles  # noqa: E402
from longniang_pcr.account import manual
from longniang_pcr.maze import guilds
from longniang_pcr.ui import history, runlog
from longniang_pcr.ui.console import PROGRESS_MARK  # noqa: E402
from longniang_pcr.maze.options import RunOptions, load_enemies, opening_bosses  # noqa: E402
from longniang_pcr.maze import opening, opening_account  # noqa: E402

APP_ID = "xinlongniang-pcr-beast27"
# 界面那一页的路径。Edge / Chrome 按「主机 + 路径」记应用窗口上次关掉时的大小（端口、参数不算）：龙娘pcr V1.14 用的是「/」，
# 两个共用一份记录，开过 V1.14 的大窗口以后，这边一打开先是大窗口再缩回去（2026-12-04 16:38 用户说的）。用自己的路径就各记各的
APP_PATH = "/xinlongniang-pcr-beast27/"
PAGE_DIR = TOOLS / "gui_page"
PAGE_FILES = {"/style.css": ("style.css", "text/css; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8")}
LOGO = ROOT / "assets" / "logo_256.png"
TASKBAR_ICON = ROOT / "assets" / "taskbar.ico"
QQ_GROUP = "891856490"
MAX_LINES = 6000
NOISE = ("x: ", "after convert", "product: ", "nemu_connect", "connect not same day", "connect success", "disconnect")
SILENT_S = 180.0              # 这么久收不到页面的消息，就当界面窗口没了
STOP_WAIT_S = 15.0            # 退出时让正在跑的功能自己停下，最多等这么久，再不停就强制结束
ASK_AFTER_S = 0.5             # 没换行的半行停住这么久不动 = 脚本在等回答
WINDOW_SIZE = (340, 412)      # 界面窗口的大小，一直是这么大（2026-12-04 用户定：就现在这个大小，永远不要变）。
                              # 页面不量、不改窗口；内容比窗口高时左边那一栏在窗口里上下滚。宽高按 100% 缩放算，别的缩放照比例放大
WINDOW_TITLE = "新龙娘pcr · 个人版"
WHY_MARKS = ("停下了", "已停止", "× ", "×", "！", "! ")
SCAN_KEYS = ("scan", "scan_ex5", "scan_enhancements")
RECORDED = ("maze", "opening", *SCAN_KEYS)
RECORD_TAIL = 8               # 不是黎明界迷宫的那几项：记它最后说的几行
OUTPUT_DIR = "logs/输出"       # 每一项功能在界面上打印的字，同样存一份文件（排查、对结果时看）
OUTPUT_KEEP = 30
FOLDER_PICKER = """
from pathlib import Path
import json
import sys
import tkinter as tk
from tkinter import filedialog

requested = sys.argv[1].strip().strip('"')
initial = Path(requested).expanduser() if requested else Path.home()
if initial.is_file():
    initial = initial.parent
if not initial.is_dir():
    initial = Path.home()
root = tk.Tk()
root.withdraw()
root.attributes('-topmost', True)
try:
    folder = filedialog.askdirectory(parent=root, title='选择 PCRCalculator 安装目录或 server 目录',
                                     initialdir=str(initial), mustexist=True)
    print(json.dumps(folder))
finally:
    root.destroy()
"""
FIRST_FLAG = Path("data") / "learned" / "first_run.json"     # 做过首次设置（或者点过「不用了」）记在这里；「恢复初始状态」会清掉
RESTART_WAIT_S = 5.0          # 新龙娘pcr 更新好了以后等页面来叫「重新打开」，最多等这么久


def child_python(python: str = sys.executable) -> str:
    """功能脚本用带控制台的 python.exe 来跑（不显示窗口）：界面自己是 pythonw 时，旁边那个 python.exe 才是对的。"""
    p = Path(python)
    if p.name.lower() == "pythonw.exe" and p.with_name("python.exe").exists():
        return str(p.with_name("python.exe"))
    return python


def state_dir() -> Path:
    return paths.runtime_dir()


class Job:
    def __init__(self, feature: FT.Feature, proc: subprocess.Popen, stop_file: Path, profile: profiles.Profile, out: Any = None):
        self.feature, self.proc, self.stop_file = feature, proc, stop_file
        self.profile = profile
        self.games: dict[int, dict] = {}
        self.started = time.time()
        self.stop_asked: float | None = None
        self.out = out                      # 这一项的输出另存的文件（打不开就是 None）
        self.first = 0                      # 这一项的输出从第几行开始（记运行记录时取它的最后几行）


class PendingStart:
    """已确认的任务，等待按需启动/热身；未启动子进程，不重复确认或读取后来改过的排队表。"""
    def __init__(self, feature, opts, profile, account_revision):
        self.feature, self.opts, self.profile, self.account_revision = feature, opts, profile, account_revision
        self.started = time.time()


def first_needed(root: Path) -> bool:
    """还没做过首次设置（做过、或者点过「不用了」，会在 data/learned/first_run.json 里记一笔）。"""
    try:
        return not bool(json.loads((Path(root) / FIRST_FLAG).read_text(encoding="utf-8")).get("done"))
    except Exception:  # noqa: BLE001
        return True


def update_check_on(root: Path) -> bool:
    """打开界面时要不要查新龙娘pcr 的新版本：config/settings.json 里写 "update_check": false 就不查（默认查）。"""
    if os.environ.get("LNPCR_NO_UPDATE_CHECK"):
        return False
    try:
        d = json.loads((Path(root) / "config" / "settings.json").read_text(encoding="utf-8-sig"))
        return d.get("update_check") is not False
    except Exception:  # noqa: BLE001
        return True


def update_auto_on(root: Path) -> bool:
    """查到新版本要不要自动更新（2026-12-05 用户定：自动更新，新龙娘pcr 和 PCRCalculator 都是）。
    config/settings.json 里写 "update_auto": false 就照以前那样弹窗问。"""
    try:
        d = json.loads((Path(root) / "config" / "settings.json").read_text(encoding="utf-8-sig"))
        return d.get("update_auto") is not False
    except Exception:  # noqa: BLE001
        return True


def check_new_version(root: Path, net: Any = None) -> dict[str, Any]:
    """去 GitHub 看一眼有没有比本机新的新龙娘pcr（只读版本标签；不下载、不换——换由 start_update_check 起「更新」那一项）。
    state：new = 有新版本（show = 新的，have = 现在的）；latest = 已经是最新；dev = 开发版 / 开发用的那一份，不查；failed = 没查成（没网之类，不提）。"""
    try:
        import update as UP

        cur = UP.local_version(Path(root))
        have = UP.parse_version(cur)
        if have is None or UP.is_dev_copy(Path(root)):
            return {"state": "dev", "have": cur}
        best = UP.newest(net or UP.Net(timeout=8.0), have)
    except Exception as e:  # noqa: BLE001 —— 没网、被限流、GitHub 回的东西不对：都只是「这次没查成」
        return {"state": "failed", "why": str(e)[:200]}
    if best is None:
        return {"state": "latest", "have": UP.show(cur)}
    return {"state": "new", "tag": best[1], "show": UP.show(best[1]), "have": UP.show(cur)}


def relaunch(popen: Any = subprocess.Popen, root: Path = ROOT) -> bool:
    """更新以后重新打开界面：再启动一次「新龙娘pcr.exe」（这时候磁盘上已经是新版本的代码了）。exe 不在就直接用 Python 起。"""
    exe = Path(root) / "新龙娘pcr.exe"
    cmd = [str(exe)] if exe.exists() else [sys.executable, str(Path(root) / "tools" / "gui.py")]
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        popen(cmd, cwd=str(root), close_fds=True, creationflags=flags)      # noqa: S603
        return True
    except OSError as e:
        print(f"  没能重新打开界面（{e}），请自己再双击一次「新龙娘pcr.exe」。")
        return False


def output_file(root: Path, key: str, keep: int = OUTPUT_KEEP) -> Any:
    """新开一个文件存这一项的输出（logs/输出/<时间>_<功能>.txt），只留最近 keep 个。打不开返回 None。"""
    folder = Path(root) / OUTPUT_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        old = sorted(folder.glob("*.txt"))
        for f in old[:max(0, len(old) - keep + 1)]:
            f.unlink(missing_ok=True)
        return open(folder / f"{time.strftime('%Y%m%d-%H%M%S')}_{key}.txt", "w", encoding="utf-8")
    except OSError:
        return None


class Launcher:
    """启动、盯着、停止各项功能的脚本；把它们打印的字收起来给页面看。一次只跑一项。"""

    def __init__(self, root: Path = ROOT, python: str = "", prefs_path: Path | None = None):
        self.root, self.python = Path(root), python or child_python()
        self.lock = threading.Lock()
        self.action_lock = threading.Lock()
        self.folder_picker_lock = threading.Lock()
        self.lines: list[str] = []
        self.base = 0                       # lines[0] 是第几行（旧的行会丢掉）
        self.tail = ""                      # 还没换行的那半行（脚本在提问时，问题就停在这里）
        self.tail_t = 0.0
        self.job: Job | None = None
        self.pending: PendingStart | None = None
        self._launching = False
        self.closing = False
        self.last = ""                      # 上一项是怎么结束的
        self.doing = ""                     # 最近打印的一行
        self.why = ""                       # 这一项里「停下了 / 出错」的那一行
        self.facts: dict[str, Any] = {}     # 跑到哪了（脚本用 console.progress 报上来的）
        self.prefs_path = prefs_path or (state_dir() / "gui_prefs.json")
        self._prefs_received: dict[tuple[str, str], int] = {}
        self.sim = SimKeeper(self.root, note=self.note, busy=self.running, account_path=lambda: self.profile().account)
        self.storage = StoragePanel(self.root, self.action_lock, self.sim.lock, self.storage_busy)
        self.restart = 0.0                  # 新龙娘pcr 换上了新版本的时刻（0 = 没有）：界面该重新打开了
        self.first = first_needed(self.root)  # 还没做过首次设置：界面最上面出一栏

    # ---- 输出 ----
    def _add(self, text: str) -> None:
        with self.lock:
            parts = (self.tail + text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
            tail = parts.pop()
            if tail != self.tail:
                self.tail, self.tail_t = tail, time.time()
            for line in parts:
                self._take_line(line)
            if len(self.lines) > MAX_LINES:
                cut = len(self.lines) - MAX_LINES
                del self.lines[:cut]
                self.base += cut

    def _take_line(self, line: str) -> None:
        if line.startswith(PROGRESS_MARK):           # 进度：收进小标签，不显示在输出里
            try:
                facts = json.loads(line[len(PROGRESS_MARK):])
            except ValueError:
                return
            for k, v in facts.items():
                if k == "stats_game":
                    if self.job is not None and isinstance(v, dict) and isinstance(v.get("number"), int):
                        self.job.games[v["number"]] = v
                elif v is None:
                    self.facts.pop(k, None)
                else:
                    self.facts[k] = v
            return
        if line.startswith(NOISE):                   # MuMu 的接口自己往外打的坐标换算，不是工具的话
            return
        self.lines.append(line)
        out = self.job.out if self.job is not None else None
        if out is not None:                          # 这一项的输出另存一份文件（和这一栏看到的一样）
            try:
                out.write(line + "\n")
                out.flush()
            except (OSError, ValueError):
                self.job.out = None
        t = line.strip()
        if t.startswith("[") and "]" in t[:12]:      # 行首的时间戳不算内容
            t = t.split("]", 1)[1].strip()
        if not t or t.startswith(("——", "====")):
            return
        self.doing = t
        if t.startswith(WHY_MARKS):
            self.why = t

    def note(self, text: str) -> None:
        self._add(("\n" if self.tail else "") + text + "\n")

    def _pump(self, job: Job) -> None:
        dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = job.proc.stdout.fileno()
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            self._add(dec.decode(data))
        code = job.proc.wait()
        with self.action_lock:
            for pipe in (job.proc.stdin, job.proc.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            if self.job is not job:
                return
            try:
                job.stop_file.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                mins = (time.time() - job.started) / 60
                self.last = f"「{job.feature.title}」结束了（{'正常' if code == 0 else '代码 ' + str(code)}，用时 {mins:.1f} 分钟）"
                self.note(f"—— {self.last} ——")
                if job.feature.key in RECORDED:
                    self._record(job, code, mins)
                if job.feature.key == FT.UPDATE.key and code == 0 and self.facts.get("updated"):
                    self.restart = time.time()
                if job.feature.key == FT.FIRST.key and code == 0:
                    self.set_flag("join_anim")
                self.first = first_needed(self.root)
            finally:
                with self.lock:
                    out, job.out = job.out, None
                if out is not None:
                    try:
                        out.close()
                    except OSError:
                        pass
                self.job = None
                # 进程结束说明整项排队（含续局/重开/保险）已完全结束，不在 lap_end 释放。
                if job.feature.key == FT.MAZE.key:
                    self.sim.request_idle()
                else:
                    if job.feature.key in SCAN_KEYS and code == 0:
                        self.sim.warm_async()
                    self.sim.release_borrowed_when_idle()

    def _record(self, job: Job, code: int, mins: float) -> None:
        """「统计 → 运行记录」的一条。黎明界迷宫：用它自己写的小结（logs/summary.txt）；别的：它最后说的几行。"""
        title, ended = job.feature.title, time.time()
        span = f"从 {time.strftime('%m-%d %H:%M', time.localtime(job.started))} 到 {time.strftime('%m-%d %H:%M', time.localtime(ended))}"
        text, head = "", ""
        if job.feature.key == FT.MAZE.key:
            f = job.profile.root / "logs" / "summary.txt"
            try:
                if f.stat().st_mtime >= job.started - 1:
                    text = f.read_text(encoding="utf-8").strip()
            except OSError:
                pass
            m = re.search(r"结束：(.+?)。", text)
            head = m.group(1) if m else ""
        if not text:
            with self.lock:
                said = self.lines[max(0, job.first - self.base):]
            said = [ln.strip() for ln in said if ln.strip() and not ln.strip().startswith(("——", "===="))]
            text = "\n".join([title, f"{span}，用时 {mins:.0f} 分钟。"] + ["  " + ln for ln in said[-RECORD_TAIL:]])
        if not head:
            head = self.why or ("正常结束" if code == 0 else f"出错停下了（代码 {code}）")
        record = {"key": job.feature.key, "title": title, "started": job.started, "ended": ended, "code": code,
                  "head": head.strip().rstrip("。"), "text": text}
        if job.feature.key == FT.MAZE.key:
            record["games"] = list(job.games.values())
        runlog.save_run(job.profile.root, record,
                        keep=int(config.load(job.profile)["logs"].get("keep_runs", runlog.RUNS_SHOWN) or 0))

    # ---- 启动 / 输入 / 停止 ----
    def running(self) -> bool:
        return self._launching or self.pending is not None or self.job is not None

    def storage_busy(self) -> str:
        if self.closing:
            return "界面正在关闭"
        if self.running():
            return "当前任务正在运行"
        if self.sim.job:
            return "模拟程序正在准备或处理任务"
        return ""

    def sim_blocked(self, feature: FT.Feature) -> str:
        """模拟程序还没好时不开功能：没有模拟程序、在下载、在准备、在热身——一律不开（2026-12-02 用户定）；
        模拟程序没接上（出错）时，不用模拟程序的几项（导出排查包、恢复初始状态、更新）照样能开，好排查。"""
        why = self.sim.blocked()
        if not why or feature.key in (FT.UPDATE.key, FT.OPENING.key):
            return ""
        if feature.key in SCAN_KEYS and self.sim.job == "warm":
            return ""
        if not feature.sim and self.sim.state == OFF and not self.sim.missing and not self.sim.job:
            return ""
        return why

    def start(self, key: str, opts: dict[str, Any] | None = None, profile_key: str | None = None) -> tuple[bool, str]:
        with self.action_lock:
            if self.closing:
                return False, "界面正在关闭"
            if profile_key is not None and profile_key != self.profile().key:
                return False, "账号已切换，请重新确认。"
            return self._start(key, opts)

    def _start(self, key: str, opts: dict[str, Any] | None) -> tuple[bool, str]:
        feature = FT.all_features(self.root).get(key)
        if feature is None:
            return False, "没有这一项"
        if self.running():
            current = self.job or self.pending
            return False, f"「{current.feature.title if current else '正在启动的任务'}」还在运行，先等它结束或者点停止"
        profile = self.profile()
        run_opts = None
        account_revision = None
        if key in (FT.MAZE.key, FT.OPENING.key):
            prefs = self.load_prefs(profile)
            values = dict(prefs.get("opening") or {})
            if key == FT.OPENING.key:
                values["queue"] = (prefs.get("maze") or {}).get("queue")
            else:
                values.update(prefs.get("maze") or {})
            values.update(opts or {})
            run_opts = RunOptions.from_dict(values)
            run_opts.opening_only = key == FT.OPENING.key
            if run_opts.opening_only or (run_opts.brush_before and (not run_opts.resume or run_opts.spend)):
                try:
                    opening.preflight(run_opts, load_enemies(self.root / "data"),
                                      None if run_opts.opening_only else int(config.load(profile)["maze"]["difficulty"]), require_installed=False)
                    account_revision = opening.load_login().revision
                except opening.OpeningError as exc:
                    return False, str(exc)
            self.save_prefs(run_opts, values, opening_only=run_opts.opening_only, profile=profile)
        why = self.sim_blocked(feature)
        if why:
            return False, why
        self._launching = True
        try:
            idle = self.sim.claim() if feature.sim else False
            why = self.sim_blocked(feature)
            if why:
                return False, why
            if idle:
                pending = PendingStart(feature, run_opts, profile, account_revision)
                self.pending = pending
                self.doing, self.why, self.facts, self.tail = "正在重新准备模拟程序……", "", {}, ""
                if not self.sim.start_async(check_update=False):
                    self.pending = None
                    return False, "模拟服务未开始准备，请稍后重试"
                threading.Thread(target=self._resume_pending, args=(pending,), name="gui-wait-sim", daemon=True).start()
                return True, ""
            return self._launch(feature, run_opts, profile, account_revision)
        finally:
            self._launching = False

    def _resume_pending(self, pending: PendingStart) -> None:
        while self.pending is pending:
            ready, why = self.sim.task_prepared()
            if ready or why:
                with self.action_lock:
                    if self.pending is not pending:
                        return
                    self._launching = True
                    self.pending = None
                    try:
                        if not ready:
                            self.why = self.last = why or "模拟程序未准备成功"
                            self.note("  × " + self.why)
                            self.sim.request_idle()
                            return
                        if self.profile().key != pending.profile.key:
                            self.why = self.last = "账号已切换，请重新确认任务"
                            self.note("  × " + self.why)
                            self.sim.request_idle()
                            return
                        ok, msg = self._launch(pending.feature, pending.opts, pending.profile, pending.account_revision, pending)
                        if not ok:
                            self.why = self.last = msg
                            self.note("  × " + msg)
                            self.sim.request_idle()
                    except Exception as exc:
                        self.why = self.last = f"任务启动失败：{exc}"
                        self.note("  × " + self.why)
                        if self.job is None:
                            self.sim.request_idle()
                    finally:
                        self._launching = False
                return
            self.doing = self.sim.brief()["text"]
            time.sleep(0.15)

    def _launch(self, feature, run_opts, profile, account_revision, pending=None) -> tuple[bool, str]:
        stop_file = state_dir() / f"stop_{os.getpid()}_{int(time.time() * 1000)}.flag"
        env = dict(paths.portable_env(), PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
                   LNPCR_STOP_FILE=str(stop_file), LNPCR_GUI="1",
                   LNPCR_CLAUDE_HELP="1" if self.claude_on() else "0")
        env[profiles.ENV] = profile.key
        if account_revision:
            env[opening.ACCOUNT_ENV] = account_revision
        try:
            proc = subprocess.Popen(FT.command(feature, run_opts, self.python, self.root), cwd=str(self.root), env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            return False, f"没能启动：{e}"
        self.doing, self.why, self.facts = "正在启动……", "", {}
        self.job = Job(feature, proc, stop_file, profile, output_file(profile.root, feature.key))
        if pending is not None:
            self.job.started = pending.started
        self.note(f"\n==================== {feature.title} ====================")
        with self.lock:
            self.job.first = self.base + len(self.lines)
        threading.Thread(target=self._pump, args=(self.job,), name="gui-pump", daemon=True).start()
        return True, ""

    def account_catalog(self):
        return self.sim.catalog() or latest_snapshot(self.root / "data" / "gamedata")

    def browse_sim_folder(self, initial: object) -> dict[str, Any]:
        if not isinstance(initial, str) or len(initial) > 2048 or "\0" in initial:
            return {"ok": False, "msg": "当前路径无效。"}
        if not self.folder_picker_lock.acquire(blocking=False):
            return {"ok": False, "msg": "目录选择窗口已打开。"}
        try:
            result = subprocess.run([self.python, "-c", FOLDER_PICKER, initial], capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=300, check=True,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            folder = json.loads(result.stdout)
            if not isinstance(folder, str):
                raise ValueError("目录选择返回了无效路径")
            return {"ok": True, "folder": folder}
        except subprocess.TimeoutExpired:
            return {"ok": False, "msg": "目录选择超时，请重试。"}
        except (OSError, subprocess.CalledProcessError, ValueError):
            return {"ok": False, "msg": "打不开本地目录选择窗口，可以手动填写路径。"}
        finally:
            self.folder_picker_lock.release()

    def account_editor(self) -> dict:
        try:
            with self.action_lock:
                profile = self.profile()
                return {**manual.editor_payload(profile.account, self.account_catalog()), "profile": profile.key}
        except (OSError, ValueError, TypeError, KeyError) as e:
            return {"ok": False, "msg": f"读取账号数据失败：{e}"}

    def enhancement_editor(self) -> dict:
        try:
            with self.action_lock:
                profile = self.profile()
                return {**manual.enhancement_payload(profile.account, self.account_catalog()), "profile": profile.key}
        except (OSError, ValueError, TypeError, KeyError) as e:
            return {"ok": False, "msg": f"读取账号强化失败：{e}"}

    def save_profile(self, body: dict) -> tuple[profiles.Profile | None, str]:
        """保存账号数据用的档案：用请求里带的那一个，但它必须还是当前账号。
        防止「在 A 打开编辑器 → 切到 B → 保存」把 A 的数据写进 B。"""
        cur = self.profile()
        key = body.get("profile")
        if not isinstance(key, str) or key != cur.key:
            return None, "档案缺失或账号已切换，请重新打开编辑器后再保存。"
        return cur, ""

    def save_account(self, body: dict) -> tuple[bool, str]:
        with self.action_lock:
            if self.running():
                return False, "请等正在运行的功能结束，再保存练度。"
            profile, why = self.save_profile(body)
            if profile is None:
                return False, why
            gd = self.account_catalog()
            if body.get("version") is not None and body["version"] != (gd.version if gd else ""):
                return False, "国服数据版本已切换，请重新打开角色与练度。"
            try:
                count = manual.update_from_editor(profile.account, gd,
                                                  body.get("revision"), body.get("changes"))
            except (OSError, ValueError, TypeError, KeyError) as e:
                return False, f"保存账号数据失败：{e}"
            self.sim.warm_async()
            return True, f"已保存 {count} 个自有角色。"

    def save_enhancements(self, body: dict) -> tuple[bool, str]:
        with self.action_lock:
            if self.running():
                return False, "请等正在运行的功能结束，再保存账号强化。"
            profile, why = self.save_profile(body)
            if profile is None:
                return False, why
            gd = self.account_catalog()
            if body.get("version") is not None and body["version"] != (gd.version if gd else ""):
                return False, "国服数据版本已切换，请重新打开账号强化。"
            try:
                manual.update_enhancements(profile.account, gd,
                                           body.get("revision"), body.get("changes"))
            except (OSError, ValueError, TypeError, KeyError) as e:
                return False, f"保存账号强化失败：{e}"
            self.sim.warm_async()
            return True, "已保存账号强化。"

    def send(self, text: str) -> tuple[bool, str]:
        with self.action_lock:
            job = self.job
            if job is None or job.proc.poll() is not None:
                return False, "现在没有需要回答的功能"
            self._add(text + "\n")                   # 先把回答接在问题后面，再送进去（不然脚本的回话可能先到）
            try:
                job.proc.stdin.write((text + "\n").encode("utf-8"))
                job.proc.stdin.flush()
            except (OSError, ValueError) as e:
                self.note(f"  ! 上面的回答没送进去：{e}")
                return False, f"没送进去：{e}"
            return True, ""

    def stop(self, force: bool = False) -> tuple[bool, str]:
        with self.action_lock:
            if self.pending is not None:
                self.pending = None
                self.last = "已取消等待模拟准备的任务"
                self.why = self.last
                self.note("—— 已取消等待中的任务；模拟准备将停止并释放 ——")
                self.sim.request_idle(cancel_prepare=True)
                return True, ""
            job = self.job
            if job is None:
                return False, "现在没有在运行的功能"
            if job.proc.poll() is not None:
                return False, "任务正在收尾"
            if force:
                job.proc.kill()
                self.note("—— 已强制结束。未导出的内存截图已丢失；如果刚才正在点游戏，回游戏里看一眼画面 ——")
                return True, ""
            try:
                job.stop_file.write_text("stop", encoding="utf-8")
            except OSError as e:
                return False, f"停止信号没发出去：{e}"
            job.stop_asked = time.time()
            self.note("—— 已经让它停下（会在下一个动作之前停）。几秒钟还没停的话，可以点「强制结束」 ——")
            return True, ""

    # ---- 上次选的 ----
    def profile(self, status: dict[str, Any] | None = None) -> profiles.Profile:
        return profiles.active(self.root, status)

    @staticmethod
    def _read_prefs(path: Path) -> dict[str, Any]:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def load_prefs(self, profile: profiles.Profile | None = None) -> dict[str, Any]:
        profile = self.profile() if profile is None else profile
        shared = self._read_prefs(self.prefs_path)
        if profile.key != profiles.LEGACY:
            local = self._read_prefs(profile.root / "gui_prefs.json")
            shared.update({key: local.get(key, {}) for key in ("maze", "opening")})
        return shared

    def _write_prefs(self, d: dict[str, Any], path: Path | None = None) -> bool:
        path = self.prefs_path if path is None else path
        tmp: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
                tmp = Path(stream.name)
                json.dump(d, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
            return True
        except OSError as e:
            self.note(f"  ! 上次的选择没存上：{e}")
            return False
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def save_prefs(self, opts: RunOptions, submitted: dict[str, Any], opening_only: bool = False,
                   profile: profiles.Profile | None = None) -> bool:
        profile = self.profile() if profile is None else profile
        prefs = self.load_prefs(profile)
        settings = opts.to_dict(remembered_only=True)
        if not opening_only:
            maze = dict(prefs.get("maze") or {})
            maze.update({name: value for name, value in settings.items()
                         if not name.startswith("opening_") and name in submitted})
            prefs["maze"] = maze
        saved = {name: value for name, value in (prefs.get("opening") or {}).items() if name in settings}
        saved.update({name: value for name, value in settings.items() if name.startswith("opening_") and name in submitted})
        prefs["opening"] = saved
        if profile.key == profiles.LEGACY:
            return self._write_prefs(prefs)
        return self._write_prefs({"maze": prefs.get("maze", {}), "opening": saved}, profile.root / "gui_prefs.json")

    def receive_prefs(self, body: dict[str, Any]) -> tuple[bool, str]:
        """同一页面的旧请求不能覆盖关窗时送到的新快照；写失败保持可重试。"""
        values, client, seq = body.get("opts"), body.get("client"), body.get("seq")
        if not isinstance(values, dict):
            return False, "选项格式有误。"
        key = None
        if client is not None or seq is not None:
            if not isinstance(client, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", client) or type(seq) is not int or seq < 1:
                return False, "保存序号格式有误。"
            key = client
        with self.action_lock:
            profile = self.profile()
            if body.get("profile") != profile.key:
                return False, "账号已切换，设置未保存到其他档案。"
            receipt = (profile.key, key) if key is not None else None
            if receipt is not None and seq <= self._prefs_received.get(receipt, 0):
                return True, ""
            if not self.save_prefs(RunOptions.from_dict(values), values, profile=profile):
                return False, "设置未写入，请检查程序目录是否可写后重试。"
            if receipt is not None:
                self._prefs_received.pop(receipt, None)
                self._prefs_received[receipt] = seq
                if len(self._prefs_received) > 128:
                    self._prefs_received.pop(next(iter(self._prefs_received)))
            return True, ""

    def change_opening_account(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.action_lock:
            if self.running():
                return {"ok": False, "msg": "请先结束当前任务。"}
            try:
                self.profile()
                action = body.get("action", "save")
                username = body.get("username")
                if not isinstance(username, str):
                    raise ValueError("请选择或填写 B 服账号。")
                if action == "select":
                    opening_account.select(username)
                elif action == "delete":
                    opening_account.delete(username)
                elif action == "save":
                    password = body.get("password")
                    if not isinstance(password, str):
                        raise ValueError("请输入密码。")
                    opening_account.save(username, password)
                else:
                    raise ValueError("无法识别账号操作。")
                status = opening_account.account_status()
                return {"ok": True, **status, "profile": self.profile(status).key}
            except ValueError as exc:
                return {"ok": False, "msg": str(exc)}
            except (OSError, AttributeError):
                return {"ok": False, "msg": "无法更新本机登录凭据。"}

    def skip_first(self) -> tuple[bool, str]:
        """首次设置点了「不用了」：记一笔，那一栏不再出现（以后想做：python tools/first_run.py）。"""
        try:
            f = self.root / FIRST_FLAG
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"done": True, "when": time.strftime("%Y-%m-%d %H:%M:%S"), "how": "skipped"}, ensure_ascii=False),
                         encoding="utf-8")
        except OSError as e:
            return False, f"没记上：{e}"
        self.first = False
        return True, ""

    def set_flag(self, name: str, value: bool = True) -> None:
        """记一个记号：「已经提醒过」（首次开局前的提醒），或者测试那一栏里的开关（认不出的画面问 Claude）。"""
        with self.action_lock:
            d = self._read_prefs(self.prefs_path)
            d.setdefault("flags", {})[name] = bool(value)
            self._write_prefs(d)

    def devmode(self) -> bool:
        """开发版 = 带着 tools/dev 这个文件夹。正式版不带它：「测试」「模拟和账号」两栏都没有。"""
        return (self.root / "tools" / "dev").is_dir()

    # ---- 只在开发时有：认不出的画面问 Claude ----
    def has_dev(self) -> bool:
        return (self.root / "tools" / "dev" / "claude_help.py").is_file()

    def key_path(self) -> Path:
        return state_dir() / "claude_key.txt"

    def has_key(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY")) or self.key_path().is_file()

    def save_key(self, key: str) -> tuple[bool, str]:
        """把 API 密钥存在这台电脑的数据文件夹里（不在项目文件夹里，不会跟着项目发出去）。不写进日志。"""
        key = key.strip()
        if not (20 <= len(key) <= 300) or any(c.isspace() for c in key):
            return False, "这不像一个 API 密钥"
        try:
            self.key_path().parent.mkdir(parents=True, exist_ok=True)
            self.key_path().write_text(key, encoding="utf-8")
        except OSError as e:
            return False, f"没存上：{e}"
        return True, ""

    def claude_on(self) -> bool:
        return self.has_dev() and bool((self.load_prefs().get("flags") or {}).get("claude_help", True))

    # ---- 给页面的数据 ----
    def save_diagnostic_setting(self, name: Any, value: Any) -> tuple[bool, str]:
        if name not in ("notify_end", "full_shots") or not isinstance(value, bool):
            return False, "无效的通知或截图设置。"
        with self.action_lock:
            if self.running():
                return False, "请先结束当前任务，修改设置后再开始。"
            try:
                config.save_patch({"notify_end": value} if name == "notify_end" else {"logs": {"full_shots": value}},
                                  root=self.root, strict=True)
            except (OSError, ValueError, TypeError) as exc:
                return False, f"设置未保存：{exc}"
        return True, ""

    def diagnostic_settings(self) -> dict[str, bool]:
        # 两项为程序级设置，切换账号不改变。如果旧版只设 notify，沿用它的结束通知偏好。
        cfg = config._merge(config.DEFAULTS, config._read(self.root / "config" / "settings.json"))
        return config.diagnostic_settings(cfg)

    def menu(self) -> dict[str, Any]:
        """页面要画的东西：最上面那一栏的选项和现在的值、「其他」和「测试」两栏的按钮、是不是开发版。"""
        try:
            opening_accounts = opening_account.account_status()
        except (OSError, ValueError):
            opening_accounts = {"accounts": [], "selected_account": None, "account_error": "无法读取已保存的 B 服账号。"}
        profile = self.profile(opening_accounts)
        prefs = self.load_prefs(profile)
        values = RunOptions.from_dict(prefs.get("maze")).to_dict()
        opening_settings = RunOptions.from_dict(prefs.get("opening")).to_dict()
        feats = FT.all_features(self.root)
        rows = lambda group: [{"key": f.key, "title": f.title, "desc": f.desc, "confirm": f.confirm, "sim": f.sim}      # noqa: E731
                              for f in feats.values() if f.group == group]
        return {"profile": profile.key, "diagnostics": self.diagnostic_settings(),
                "maze": {"ready": FT.MAZE.key in feats, "title": FT.MAZE.title, "desc": FT.MAZE.desc,
                         "specs": [dict(s, value=values[s["key"]]) for s in RunOptions.specs()],
                         "guilds": [guilds.SCORE] + list(guilds.NAMES)},
                "opening": {"ready": FT.OPENING.key in feats,
                            "bosses": opening_bosses(load_enemies(self.root / "data")),
                            **opening_accounts,
                            "settings": {name: value for name, value in opening_settings.items() if name.startswith("opening_")}},
                "other": rows("other"), "test": rows("test"), "flags": dict(prefs.get("flags") or {}), "sim": self.sim.info(),
                "devmode": self.devmode(), "first_run": self.first,
                "dev": {"claude": {"on": self.claude_on(), "key": self.has_key()}} if self.has_dev() else None}

    def state(self, since: int = 0) -> dict[str, Any]:
        with self.lock:
            start = max(since, self.base)
            lines = self.lines[start - self.base:]
            total, tail = self.base + len(self.lines), self.tail
        job, pending, run = self.job, self.pending, self.running()
        current = job or pending
        asking = bool(job and run and tail.strip() and time.time() - self.tail_t > ASK_AFTER_S)
        return {"lines": lines, "from": start, "next": total, "tail": tail, "running": run, "facts": dict(self.facts),
                "doing": (tail.strip() if asking else self.doing) if run else "", "asking": asking, "why": "" if run else self.why,
                "name": current.feature.title if current and run else "", "key": current.feature.key if current and run else "",
                "seconds": round(time.time() - current.started) if current and run else 0,
                "stop_asked": bool(job and run and job.stop_asked), "last": self.last, "sim": self.sim.brief(),
                "restart": bool(self.restart), "first": self.first}

    def stats(self) -> dict[str, Any]:
        """「统计」那一栏：实际通关结果和每局游戏。"""
        profile = self.profile()
        runs = runlog.run_records(profile.root)
        catalog = latest_snapshot(self.root / "data" / "gamedata")
        games = history.games_for_runs(profile.root, runs, catalog)
        return {"summary": history.actual_stats(games), "games": games, "profile": profile.key}

    def clear_stats(self, key: Any) -> tuple[bool, str]:
        with self.action_lock:
            if self.running():
                return False, "请等当前任务结束后再清除统计。"
            profile = self.profile()
            if key != profile.key:
                return False, "账号已切换，请重新确认。"
            try:
                if not profile.guilds.resolve().is_relative_to(profile.root.resolve()):
                    raise ValueError("公会成绩文件不在当前账号档案内。")
                runlog.clear_run_records(profile.root)
                profile.guilds.unlink(missing_ok=True)
            except (OSError, ValueError):
                return False, "部分统计记录无法清除。"
            return True, "已清除当前账号的统计。"


class Server:
    def __init__(self, launcher: Launcher, port: int = 0):
        self.launcher = launcher
        self.token = secrets.token_urlsafe(12)
        self.last_poll = time.time()
        self.bye = 0.0                      # 页面说「我要关了」的时刻（刷新页面也会说一声，所以还要看之后有没有再来问）
        self.quit = threading.Event()
        self.update_info: dict[str, Any] = {"state": "off"}      # 打开界面时自动查新龙娘pcr 新版本的结果（见 start_update_check）
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:      # 不往黑窗口里刷访问记录
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj: Any, code: int = 200) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

            def _ok(self) -> tuple[str, dict[str, list[str]]] | None:
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                origin = self.headers.get("Origin", "")
                if q.get("t", [""])[0] != outer.token or (origin and urllib.parse.urlsplit(origin).hostname not in ("127.0.0.1", "localhost")):
                    self._send(403, "口令不对".encode("utf-8"), "text/plain; charset=utf-8")
                    return None
                return u.path, q

            def _file(self, path: Path, ctype: str) -> None:
                try:
                    self._send(200, path.read_bytes(), ctype)
                except OSError:
                    self._send(404, b"not found", "text/plain")

            def do_GET(self) -> None:                    # noqa: N802
                got = self._ok()
                if got is None:
                    return
                path, q = got
                la = outer.launcher
                if path in ("/", APP_PATH, APP_PATH.rstrip("/")):
                    self._send(200, page_html(outer.token).encode("utf-8"), "text/html; charset=utf-8")
                elif path in PAGE_FILES:
                    self._file(PAGE_DIR / PAGE_FILES[path][0], PAGE_FILES[path][1])
                elif path == "/logo.png":
                    self._file(LOGO, "image/png")
                elif path == "/favicon.ico":
                    self._file(TASKBAR_ICON, "image/x-icon")
                elif path == "/api/menu":
                    self._json(la.menu())
                elif path == "/api/stats":
                    self._json(la.stats())
                elif path == "/api/storage":
                    self._json(la.storage.status())
                elif path == "/api/ping":
                    self._json({"ok": True, "app": APP_ID})
                elif path == "/api/sim":
                    self._json(la.sim.info())
                elif path == "/api/sim/release":
                    self._json(la.sim.release())
                elif path == "/api/account":
                    self._json(la.account_editor())
                elif path == "/api/enhancements":
                    self._json(la.enhancement_editor())
                elif path == "/api/update_info":
                    self._json(dict(outer.update_info))
                elif path == "/api/state":
                    outer.last_poll = time.time()
                    try:
                        since = int(q.get("since", ["0"])[0])
                    except ValueError:
                        since = 0
                    self._json(la.state(since))
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self) -> None:                   # noqa: N802
                got = self._ok()
                if got is None:
                    return
                path, _q = got
                try:
                    n = int(self.headers.get("Content-Length", "0") or 0)
                    limit = 262144 if path == "/api/account" else 65536
                    if not 0 <= n <= limit:
                        self._json({"ok": False, "msg": "请求过大。"}, 413)
                        return
                    body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    self._json({"ok": False, "msg": "请求格式有误。"}, 400)
                    return
                la = outer.launcher
                if path == "/api/run":
                    ok, msg = la.start(str(body.get("key", "")), body.get("opts") if isinstance(body.get("opts"), dict) else {},
                                       body.get("profile"))
                elif path == "/api/input":
                    ok, msg = la.send(str(body.get("text", ""))[:200])
                elif path == "/api/stop":
                    ok, msg = la.stop(bool(body.get("force")))
                elif path == "/api/flag":
                    la.set_flag(str(body.get("name", ""))[:40], bool(body.get("value", True)))
                    ok, msg = True, ""
                elif path == "/api/diagnostics":
                    ok, msg = la.save_diagnostic_setting(body.get("name"), body.get("value"))
                elif path == "/api/key":
                    ok, msg = la.save_key(str(body.get("key", "")))
                elif path == "/api/sim/browse":
                    self._json(la.browse_sim_folder(body.get("path", "")))
                    return
                elif path == "/api/sim/folder":
                    if not isinstance(body.get("path"), str):
                        self._json({"ok": False, "msg": "请输入本地路径。"}, 400)
                        return
                    with la.action_lock:
                        ok, msg = la.sim.use_folder(body["path"])
                elif path == "/api/account":
                    ok, msg = la.save_account(body)
                elif path == "/api/opening/account":
                    self._json(la.change_opening_account(body))
                    return
                elif path == "/api/stats/clear":
                    ok, msg = la.clear_stats(body.get("profile"))
                elif path == "/api/storage/refresh":
                    self._json(la.storage.refresh())
                    return
                elif path == "/api/storage/limit":
                    self._json(la.storage.save_limit(body.get("mib")))
                    return
                elif path == "/api/storage/clear":
                    self._json(la.storage.clear(body.get("confirm")))
                    return
                elif path == "/api/enhancements":
                    ok, msg = la.save_enhancements(body)
                elif path == "/api/sim/download":
                    with la.action_lock:
                        ok, msg = la.sim.install_latest(sync=False)
                elif path == "/api/sim/sync":
                    with la.action_lock:
                        ok, msg = la.sim.install_latest(sync=True)
                elif path == "/api/sim/upgrade-seen":
                    with la.action_lock:
                        ok, msg = la.sim.dismiss_upgrade_notice(body.get("version"), body.get("profile"))
                elif path == "/api/sim/restart":
                    with la.action_lock:
                        ok, msg = la.sim.restart()
                elif path == "/api/quit":
                    ok, msg = True, ""
                    outer.quit.set()
                elif path == "/api/restart":                 # 更新后先保存，再关后台
                    ok, msg = bool(la.restart), "" if la.restart else "没有更新过，不用重新打开"
                    if ok and isinstance(body.get("prefs"), dict):
                        ok, msg = la.receive_prefs(body["prefs"])
                    if ok:
                        outer.quit.set()
                elif path == "/api/bye":
                    ok, msg = la.receive_prefs(body["prefs"]) if isinstance(body.get("prefs"), dict) else (True, "")
                    outer.bye = time.time()
                elif path == "/api/prefs":
                    ok, msg = la.receive_prefs(body)
                elif path == "/api/first_skip":
                    ok, msg = la.skip_first()
                else:
                    self._send(404, b"not found", "text/plain")
                    return
                self._json({"ok": ok, "msg": msg})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}{APP_PATH}?t={self.token}"

    def size_now(self) -> tuple[int, int]:
        """界面窗口该多大：一直是 WINDOW_SIZE（不量、不记、不变）。"""
        return WINDOW_SIZE

    def start_update_check(self, check: Any = None, idle_every: float = 3.0) -> bool:
        """打开界面时在后台查一次新龙娘pcr 有没有新版本（不耽误界面打开）。查到新的就自动更新（2026-12-05 用户定）：
        等没有功能在运行时起「更新新龙娘pcr」，换好了界面自己重新打开；设置里 "update_auto": false 时照以前那样由页面弹窗问。
        没有新版本（或者没查成、开发用的那一份）再让 PCRCalculator 去看它有没有新版本、要不要自动同步——两样不同时换。
        设置里关了查新版本就不查（PCRCalculator 那边照样看）。返回这次查没查。"""
        sim = self.launcher.sim
        if not update_check_on(self.launcher.root):
            threading.Thread(target=sim.auto_sync, name="sim-auto-sync", daemon=True).start()
            return False
        self.update_info = {"state": "pending"}

        def work() -> None:
            try:
                info = dict((check or check_new_version)(self.launcher.root))
            except Exception as e:  # noqa: BLE001
                info = {"state": "failed", "why": str(e)[:200]}
            if info.get("state") != "new" or not update_auto_on(self.launcher.root):
                self.update_info = info
                if info.get("state") != "new":
                    sim.auto_sync()
                return
            self.update_info = dict(info, auto="waiting" if self.launcher.running() else "starting")
            self.launcher.note(f"  新龙娘pcr 有新版本 {info.get('show')}（现在是 {info.get('have')}）：自动更新，换好了界面会自己重新打开。")
            while self.launcher.running():               # 有功能在跑：等它结束再换
                if self.quit.is_set():
                    return
                time.sleep(idle_every)
            ok, msg = self.launcher.start(FT.UPDATE.key)
            if not ok:
                self.launcher.note(f"  ! 自动更新没开始：{msg}")
            self.update_info = dict(info, auto="started" if ok else "")

        threading.Thread(target=work, name="gui-update-check", daemon=True).start()
        return True

    def window_log(self, text: str) -> None:
        """界面窗口打开时被改回固定大小的话，记在 logs/窗口.log（排查「窗口大小不对」用；超过 200 KB 换一个新文件）。"""
        try:
            f = self.launcher.root / "logs" / "窗口.log"
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.exists() and f.stat().st_size > 200_000:
                f.replace(f.with_name("窗口.旧.log"))
            with open(f, "a", encoding="utf-8") as out:
                out.write(time.strftime("%H:%M:%S ") + text + "\n")
        except OSError:
            pass

    def serve(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, name="gui-http", daemon=True).start()

    def window_closed(self) -> bool:
        """界面窗口是不是真的关了：它说过要关，之后 4 秒多都没再来问过。"""
        return bool(self.bye) and time.time() - self.bye > 4.0 and self.last_poll < self.bye

    def close(self, wait: float = STOP_WAIT_S) -> None:
        """退出：正在跑的功能先让它自己停下（和点「停止」一样），等一会儿还不停才强制结束。"""
        la = self.launcher
        with la.action_lock:
            la.closing = True
        if la.running():
            la.stop()
            t0 = time.time()
            while la.running() and time.time() - t0 < wait:
                time.sleep(0.1)
            if la.running():
                la.stop(force=True)
                until = time.monotonic() + 5.0
                while la.running() and time.monotonic() < until:
                    time.sleep(0.1)
        la.sim.stop()                       # 模拟程序跟着窗口关
        self.httpd.shutdown()
        self.httpd.server_close()


def page_html(token: str) -> str:
    """填入页面参数，让浏览器在解析页头时就能加载图标。"""
    html = (PAGE_DIR / "index.html").read_text(encoding="utf-8")
    return (html.replace("__VERSION__", __version__).replace("__QQ__", QQ_GROUP)
            .replace("__WINDOW_TITLE__", WINDOW_TITLE).replace("__ICON_TOKEN__", urllib.parse.quote(token, safe="")))


# ---- 窗口 ----
def app_url(url: str) -> str:
    """工具自己打开的窗口用的地址：多带一个 app=1。页面只在这种窗口里量高度、报给后台（别的浏览器里开的同一页不动窗口）。"""
    return url + ("&" if "?" in url else "?") + "app=1"


def browser_profile() -> Path:
    """界面窗口用的那一份 Edge / Chrome 设置（单独的用户数据文件夹，和你平时用的浏览器分开）。"""
    return paths.runtime_dir() / "ui-browser"


# 界面窗口用自己那一份浏览器设置时一起带的参数：第一次用这份设置时不弹欢迎页、不问默认浏览器、不同步；
# 窗口关了浏览器跟着退出（不在后台留着）；窗口被挡住、最小化时不给页面降速（页面每半秒问一次后台，降速了后台会以为窗口没了）。
BROWSER_FLAGS = ("--no-first-run", "--no-default-browser-check", "--disable-sync", "--disable-background-mode",
                 "--disable-breakpad",
                 "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding")


def window_command(exe: Any, url: str, size: tuple[int, int] = WINDOW_SIZE) -> list[str]:
    """打开界面窗口的命令：Edge / Chrome 的应用窗口，用新龙娘pcr 自己的一份浏览器设置（单独的用户数据文件夹）。
    这样每次都是新起的一个浏览器，「窗口多大」这个参数一定管用，窗口一出来就是这个大小。
    （2026-12-04：以前用你平时的 Edge。它一直在后台开着，参数转给后台那个 Edge，它不认大小，先按默认大小 945×1012 开出来、
    再被改小，看起来闪一下。）"""
    profile = browser_profile()
    return [str(exe), f"--user-data-dir={profile}", f"--disk-cache-dir={profile / 'cache'}", *BROWSER_FLAGS,
            f"--app={app_url(url)}", f"--window-size={size[0]},{size[1]}"]


def focus_window() -> bool:
    """界面已经开着时再双击：把开着的那个窗口叫到前面（最小化了先还原），不再开第二个。找到了返回 True。只在 Windows 上做。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    api = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found: list[Any] = []

    def each(hwnd: Any, _l: Any) -> bool:
        if api.IsWindowVisible(hwnd):
            cls, name = ctypes.create_unicode_buffer(80), ctypes.create_unicode_buffer(300)
            api.GetClassNameW(hwnd, cls, 80)
            api.GetWindowTextW(hwnd, name, 300)
            if cls.value.startswith("Chrome_WidgetWin") and name.value.strip() == WINDOW_TITLE:
                found.append(hwnd)
        return True

    api.EnumWindows(proto(each), 0)
    if not found:
        return False
    if api.IsIconic(found[0]):
        api.ShowWindow(found[0], 9)
    api.SetForegroundWindow(found[0])
    return True


def open_window(url: str, size: tuple[int, int] | None = None) -> str:
    """用 Edge / Chrome 的应用窗口与程序内的浏览器资料目录。"""
    size = size or WINDOW_SIZE
    if sys.platform == "win32":
        cands = []
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                # 先用 Chrome：2026-12-10 这台机器上 Edge 158 的 msedge.dll 一起来就崩，应用窗口只剩标题栏里的网址
                cands += [Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe",
                          Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"]
        for exe in cands:
            if exe.exists():
                try:
                    subprocess.Popen(window_command(exe, url, size), env=paths.portable_env())   # noqa: S603
                    return exe.stem
                except OSError:
                    continue
    return ""


def shrink_window(size: Any, hint: str, wait: float = 10.0, settle: float = 2.5, tick: float = 0.06, say: Any = None) -> int:
    """界面窗口一出来，不是固定大小的话马上改回固定大小（Edge / Chrome 的应用窗口照上次关掉时的大小打开，启动参数管不住：
    平时关掉时就是固定大小，下次打开也就是它，这里什么都不用改；只有被人拖大拖小过、最大化过，才在一出来时改回去）。
    只在 Windows 上做；只碰标题以「新龙娘pcr」开头、或者标题就是我们这个网址的浏览器窗口。size 是随时问得到想要多大的函数。返回改了几次。"""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    api = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    load_icon = api.LoadImageW
    load_icon.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
    load_icon.restype = wintypes.HICON
    send = api.SendMessageTimeoutW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    send.restype = wintypes.LPARAM
    icons: dict[tuple[int, int], Any] = {}

    def set_icons(hwnd: Any, dpi: int) -> None:
        # ICON_SMALL / ICON_BIG 分别按照系统在该 DPI 下的尺寸加载，句柄随界面后台进程保留。
        for kind, metrics in ((0, (49, 50)), (1, (11, 12))):
            dimensions = tuple(api.GetSystemMetricsForDpi(metric, dpi) for metric in metrics)
            if dimensions not in icons:
                icons[dimensions] = load_icon(None, str(TASKBAR_ICON), 1, *dimensions, 0x0010)
            if icons[dimensions]:
                result = ctypes.c_size_t()
                send(hwnd, 0x0080, kind, icons[dimensions], 0x0002, 200, ctypes.byref(result))

    def text(fn: Any, hwnd: Any, n: int) -> str:
        buf = ctypes.create_unicode_buffer(n)
        fn(hwnd, buf, n)
        return buf.value

    def size_of(hwnd: Any) -> tuple[int, int]:
        r = wintypes.RECT()
        api.GetWindowRect(hwnd, ctypes.byref(r))
        return int(r.right - r.left), int(r.bottom - r.top)

    say = say or (lambda text: None)
    done, t0, first_seen = 0, time.time(), None
    told: set[Any] = set()
    icon_set: set[tuple[Any, int]] = set()
    while True:
        found: list[Any] = []

        def each(hwnd: Any, _l: Any) -> bool:
            # 只认界面窗口本身：标题正好是「新龙娘pcr」（页面标题），或者标题还是我们这个网址（刚打开、页面还没出来）。
            # 普通 Edge 窗口里开着这一页时标题是「新龙娘pcr - … - Microsoft Edge」，不碰；浏览器的小提示框之类（160×28 那种）也不碰。
            if api.IsWindowVisible(hwnd) and text(api.GetClassNameW, hwnd, 80).startswith("Chrome_WidgetWin"):
                name = text(api.GetWindowTextW, hwnd, 300)
                if (name.strip() == WINDOW_TITLE or (hint and hint in name and "Microsoft" not in name)) and min(size_of(hwnd)) >= 120:
                    found.append(hwnd)
            return True

        api.EnumWindows(proto(each), 0)
        settled = first_seen is not None and time.time() - first_seen >= settle
        for hwnd in found:
            dpi = api.GetDpiForWindow(hwnd) or 96
            scale = dpi / 96.0
            # 页面加载时 Chromium 可能重设窗口图标，等窗口稳定后再应用一次。
            if (hwnd, dpi) not in icon_set or settled:
                set_icons(hwnd, dpi)
                icon_set.add((hwnd, dpi))
            goal = size()
            want = (int(round(goal[0] * scale)), int(round(goal[1] * scale)))
            was = size_of(hwnd)
            if api.IsZoomed(hwnd):
                api.ShowWindow(hwnd, 9)              # 最大化的先还原
            elif abs(was[0] - want[0]) <= 2 and abs(was[1] - want[1]) <= 2:
                continue
            api.SetWindowPos(hwnd, 0, 0, 0, want[0], want[1], 0x0002 | 0x0004 | 0x0010)   # 不挪位置、不改前后、不抢焦点
            done += 1
            if hwnd not in told:                     # 每个窗口每次只记一笔（盯着的这一会儿里可能改好几次）
                told.add(hwnd)
                now = size_of(hwnd)
                say(f"窗口 {hwnd}：缩放 {scale:g}；原来 {was[0]}×{was[1]} → 改成 {now[0]}×{now[1]}（想要 {want[0]}×{want[1]}）")
        if found and first_seen is None:
            first_seen = time.time()
        if settled:
            return done
        if first_seen is None and time.time() - t0 >= wait:
            say("等了一会儿没找到界面窗口（标题不是「新龙娘pcr」开头？在普通浏览器标签页里打开的那种改不了大小）")
            return 0
        time.sleep(tick)


# ---- 只开一个：再双击一次时，把已经开着的那个界面再打开一个窗口，而不是再起一个后台（两个后台会抢着点游戏）----
def lock_path() -> Path:
    return state_dir() / "gui.json"


def running_instance(path: Path | None = None) -> str:
    """已经有一个界面后台在跑的话，返回它的地址；没有返回空串。"""
    try:
        d = json.loads((path or lock_path()).read_text(encoding="utf-8"))
        url = f"http://127.0.0.1:{int(d['port'])}/api/ping?t={urllib.parse.quote(str(d['token']))}"
        with open_local(url, timeout=1.0) as r:          # 只连本机，不走代理（代理设了又没开时，走代理连本机也会被拒绝）
            if json.loads(r.read()).get("app") == APP_ID:
                return f"http://127.0.0.1:{int(d['port'])}{APP_PATH}?t={d['token']}"
    except (OSError, ValueError, KeyError):          # 文件没有、读不了、连不上，都是「没有在跑的」
        pass
    return ""


def write_lock(srv: Server, path: Path | None = None) -> None:
    path = path or lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"port": srv.port, "token": srv.token, "pid": os.getpid()}), encoding="utf-8")
    except OSError as e:
        print(f"  ! 没能记下界面的地址（{e}）；再双击一次启动会另开一个后台。")


def clear_lock(srv: Server, path: Path | None = None) -> None:
    path = path or lock_path()
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("token") == srv.token:
            path.unlink()
    except (OSError, ValueError):
        pass


def watch(srv: Server, say: Any = print, tick: float = 1.0, silent_s: float = SILENT_S) -> str:
    """守着，直到该退出了。返回原因：quit（点了退出）/ closed（窗口关了）/ silent（很久没有页面的消息）/ interrupt。"""
    last_tick = time.time()
    try:
        while not srv.quit.wait(tick):
            now = time.time()
            if now - last_tick > 20:                 # 电脑睡了一觉刚醒：页面还没来得及问，别当成窗口没了
                srv.last_poll = now
            last_tick = now
            if srv.launcher.restart and now - srv.launcher.restart > RESTART_WAIT_S:      # 更新好了，页面一直没来叫：不等了，自己重新打开
                say("  更新好了，重新打开界面。")
                return "restart"
            if srv.window_closed():
                say("  界面窗口关了，退出。")
                return "closed"
            # 很久没有页面的消息：窗口多半是没了。有功能在跑时不因为这个掐它（窗口最小化时浏览器会放慢询问），等它跑完再退出
            if now - srv.last_poll > silent_s and not srv.launcher.running():
                say("  很久没有收到界面的消息了，退出。")
                return "silent"
    except KeyboardInterrupt:
        return "interrupt"
    return "quit"


def main() -> int:
    url = running_instance()
    if url:                                          # 已经开着：把开着的窗口叫到前面；窗口找不到（被关了、后台还没退）才再开一个
        if not focus_window():
            open_window(url)
        return 0
    srv = Server(Launcher())
    srv.serve()
    write_lock(srv)
    srv.launcher.sim.start_async()                   # 后台开模拟程序（第一次要加载数据，界面上显示「模拟正在准备」）；顺便查它有没有新版
    srv.start_update_check()                         # 后台查新龙娘pcr 有没有新版本，有就自动更新；没有再看 PCRCalculator 要不要自动同步
    dev_url = ROOT / "logs" / "gui_url.txt"          # 只在开发时：把地址写一份，方便用别的浏览器连上来测试
    if (ROOT / "tools" / "dev").is_dir():
        try:
            dev_url.parent.mkdir(parents=True, exist_ok=True)
            dev_url.write_text(srv.url, encoding="utf-8")
        except OSError:
            pass
    how = open_window(srv.url, WINDOW_SIZE)
    if not how:
        srv.close()
        clear_lock(srv)
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "打开界面需要 Microsoft Edge 或 Google Chrome。", WINDOW_TITLE, 0x10)
        return 1
    threading.Thread(target=shrink_window, args=(srv.size_now, f"127.0.0.1:{srv.port}"), kwargs={"say": srv.window_log},
                     name="gui-shrink", daemon=True).start()
    print(f"\n  图形界面已经打开（{how}）。")
    print(f"  地址：{srv.url}")
    print("  这个黑窗口是它的后台，留着别关；关掉界面窗口工具就退出了。")
    srv.last_poll = time.time()
    try:
        watch(srv)
    finally:
        srv.close()
        clear_lock(srv)
        try:
            dev_url.unlink()
        except OSError:
            pass
    if srv.launcher.restart:                         # 换上了新版本：这个（旧代码的）后台退出，重新打开一个
        relaunch()
    return 0


if __name__ == "__main__":
    sys.exit(main())

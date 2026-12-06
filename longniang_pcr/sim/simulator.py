"""模拟接入：判断模块只通过这里问 PCRCalculator。启动和关闭模拟程序、批量发请求、读结果、缓存、读游戏资料。

谁开的谁关：新龙娘pcr 的窗口一打开就在后台开模拟程序（它是「主人」，退出时关掉）；跑迷宫、扫描这些子程序看到它已经开着，
就直接接上去用（不再另开一个，也不关它）。没有窗口、从命令行直接跑的时候，子程序自己开、自己关。
开着的那一个写在运行目录的 sim_server.json 里（端口、进程号、模拟程序的身份、这次加载的数据版本）。

模拟程序没装、起不来、中途退出时不中断：状态变成「没接模拟」并写明原因，判断模块据此退回只用训练数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import paths
from longniang_pcr.account.store import Account
from longniang_pcr.sim import install
from longniang_pcr.sim import request as R
from longniang_pcr.sim.cache import ResultCache
from longniang_pcr.sim.gamedata import GameData, read_db
from longniang_pcr.sim.netwatch import QUIET_LIMIT, NetWatch
from longniang_pcr.sim.server import Server, ServerInfo, find_exe, memory_mb, open_local, port_in_use

READY = "在"
PREPARING = "模拟正在准备"
OFF = "没接模拟"
CN_VERSION = re.compile(r"^\d{12}$")              # 国服数据版本就是时间：202611302102 = 2026-11-30 21:02
DEFAULT_VERSION_DATA = {"useJP": False}           # 只改「用国服数据」这一项，别的（日服角色数据版本、取最新国服数据）用模拟程序自己的默认
MEMO_MAX = 200_000                                # 内存里记多少场结果（再多就清掉重记）
RETRY_WAITS = (3.0, 7.0, 15.0)                    # 模拟程序一时没回答（训练里每半小时左右有一次 WinError 10060）：隔这么久重发，三次都不通才算它出问题
WARM_CHUNK = 16                                   # 热身每批几场（第一次要下载资源时一批要很久，批小一点进度报得勤）
WATCHED_TIMEOUT = 6 * 3600.0                      # 热身那种「边等边看」的请求：连接本身的时限（真正决定放弃的是日志很久没动静）
WATCH_EVERY = 1.0                                 # 边等边看：每隔这么久看一眼（停止、日志、模拟程序还在不在）


@dataclass
class SimStatus:
    state: str = OFF
    reason: str = "还没启动"
    port: int = 0
    pid: int | None = None
    ready_seconds: float | None = None
    data_versions: list[str] = field(default_factory=list)
    cn_version: str = ""
    program: str = ""
    owner: bool = False                           # 是不是这个进程开的（是的话退出时要关）
    owner_pid: int = 0                            # 开它的那个进程（新龙娘pcr 的窗口或者单独跑的子程序）
    version: str = ""                             # PCRCalculator 的版本（例 2.11.1；认不出是空的）
    warm: str = ""                                # 热身过的账号数据和游戏数据（一样就不用再热身）


def cn_time_text(version: str) -> str:
    """202611302102 → 2026-11-30 21:02（右上角显示的国服数据更新时间）。"""
    v = str(version)
    return f"{v[0:4]}-{v[4:6]}-{v[6:8]} {v[8:10]}:{v[10:12]}" if CN_VERSION.match(v) else v


def default_cache_dir() -> Path:
    """模拟程序的数据缓存（它自己下载的游戏数据和资源）默认放在新龙娘pcr 自己的运行目录里，不和桌面版的混。"""
    return paths.runtime_dir() / "pcrcalc_data"


def cache_dir(cfg: dict[str, Any]) -> Path:
    configured = cfg.get("persistent_data_path")
    if configured:
        candidate = (paths.PROJECT_ROOT / configured).resolve()
        if candidate.is_relative_to(paths.PROJECT_ROOT):
            return candidate
    return default_cache_dir()


class Simulator:
    def __init__(self, cfg: dict[str, Any], log: Any = None, cache_path: Path | None = None, snapshot_dir: Path | None = None,
                 server_log: Path | None = None):
        """cache_path / snapshot_dir / server_log：结果缓存、游戏资料快照、模拟程序自己的输出放哪（自测时指到临时文件夹）。"""
        self.cfg = dict(cfg.get("sim") or {})
        self.log = log
        self._snapshot_dir = snapshot_dir or paths.PROJECT_ROOT / "data" / "gamedata"
        self._server_log = server_log
        self.status = SimStatus()
        self.server: Server | None = None
        self.cache = ResultCache(cache_path or paths.runtime_dir() / "sim_cache.sqlite")
        self.gamedata: GameData | None = None
        self._lock = threading.Lock()
        self._tl = threading.local()
        self._memo: dict[str, dict[str, Any]] = {}
        self._fp: dict[int, tuple[Account, str]] = {}
        self.sent = 0                                 # 实际发给模拟程序算了多少场（不算缓存里查到的）
        self.retried = 0                              # 一时没回答、重发以后通了的次数
        self.hits = 0                                 # 缓存里查到的场数
        self.busy_seconds = 0.0                       # 等模拟程序回答一共等了多久
        self.net: NetWatch | None = None              # 最近一次热身时模拟程序下载资源的进度
        self.warm_failed = 0                          # 最近一次热身里，资源没下下来、没打成的场数

    # ---------------------------------------------------------------- 启动和关闭
    @property
    def state_file(self) -> Path:
        return paths.runtime_dir() / "sim_server.json"

    def start(self, tick: Callable[[float], None] | None = None, attach_only: bool = False) -> bool:
        """接上已经开着的模拟程序，没有就自己开一个（attach_only=True 时不自己开）。成功返回 True；
        不成功时 status 写明原因，游戏资料退回最新的快照。
        别的进程（新龙娘pcr 的窗口）开的模拟程序还在准备：等它准备好再接上，不另开、不动它。"""
        st = self._read_state()
        if st and int(st.get("owner_pid") or 0) not in (0, os.getpid()) and _pid_alive(int(st["owner_pid"])):
            return self._wait_other(tick)
        if self._attach():
            return True
        if attach_only:
            return self._off("模拟程序没开着", load_snapshot=True)
        info = find_exe(install.server_dir({"sim": self.cfg}))
        if self.cfg.get("command"):                   # 自测用：拿一个假的模拟程序代替
            cmd = [str(x) for x in self.cfg["command"]]
            info = ServerInfo(Path(cmd[-1]).parent, Path(cmd[-1]), "command:" + " ".join(cmd), cmd)
        if info is None:
            return self._off("没找到 PCRCalculator 的模拟程序（设置里的「模拟程序在哪」）", load_snapshot=True)
        _kill_leftover(self.state_file)
        persistent = cache_dir(self.cfg)
        persistent.mkdir(parents=True, exist_ok=True)
        try:
            if self.cfg.get("server_dir") and not info.cmd:
                info = install.import_server(info)
                install.reuse_local_resources(info.folder)
            self.server = Server(info, "127.0.0.1", int(self.cfg.get("port") or 18200), self._server_log or paths.logs_dir() / "sim_server.log",
                                 version_data=self.cfg.get("version_data") or DEFAULT_VERSION_DATA, persistent_path=str(persistent))
            self.server.start()
        except OSError as e:
            return self._off(f"模拟程序启动不了：{e}", load_snapshot=True)
        version = install.version_of(info.folder)
        self.status = SimStatus(PREPARING, "第一次要加载数据", self.server.port, self.server.proc.pid, program=info.identity, owner=True,
                                owner_pid=os.getpid(), version=version)
        self._write_state()
        if not self.server.wait_ready(float(self.cfg.get("ready_timeout") or 900), tick):
            why = "中途退出了" if not self.server.alive() else "等了太久还没准备好"
            tail, reason = self.server.log_tail(5), self.server.log_reason()
            self.stop()
            return self._off(f"模拟程序{why}。" + (f"它说：{reason}\n" if reason else "") +
                             f"日志最后几行（完整的在 logs\\sim_server.log）：\n{tail}", load_snapshot=True)
        versions = self.server.data_versions()
        cn = next((v for v in versions if CN_VERSION.match(v)), "")
        self.status = SimStatus(READY, "", self.server.port, self.server.proc.pid, self.server.ready_seconds, versions, cn,
                                info.identity, owner=True, owner_pid=os.getpid(), version=version)
        self.gamedata = self._load_gamedata(cn, str(persistent))
        if self.gamedata is None:
            self.stop()
            return self._off(f"找不到模拟程序这次用的国服数据库（prod{cn}.db），也没有游戏资料快照", load_snapshot=False)
        self._write_state()
        self._say(f"模拟程序准备好了（{self.server.ready_seconds} 秒，国服数据 {cn_time_text(cn)}）")
        return True

    def _read_state(self) -> dict[str, Any] | None:
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _wait_other(self, tick: Callable[[float], None] | None) -> bool:
        """别的进程开的模拟程序：在准备就等，好了就接上；那边没开成就照它写的原因说「没接模拟」。"""
        t0 = time.time()
        limit = float(self.cfg.get("ready_timeout") or 900)
        while time.time() - t0 < limit:
            d = self._read_state() or {}
            if d.get("state") == READY:
                if self._attach():
                    return True
                return self._off("新龙娘pcr 的窗口开着的模拟程序接不上", load_snapshot=True)
            if d.get("state") != PREPARING or not _pid_alive(int(d.get("owner_pid") or 0)):
                return self._off(str(d.get("reason") or "新龙娘pcr 的窗口那边的模拟程序没开成"), load_snapshot=True)
            if tick:
                tick(time.time() - t0)
            time.sleep(0.5)
        return self._off("等新龙娘pcr 的窗口那边的模拟程序准备好，等了太久", load_snapshot=True)

    def _attach(self) -> bool:
        """运行目录里记着一个开着的模拟程序、而且它能回答：接上去用。"""
        d = self._read_state()
        if not d or d.get("state") != READY or not d.get("port"):
            return False
        probe = Server.__new__(Server)
        probe.host, probe.port = "127.0.0.1", int(d["port"])
        if not port_in_use(probe.host, probe.port) or not Server.answers(probe):
            return False
        self.server = probe
        probe.proc = None
        self.status = SimStatus(READY, "", int(d["port"]), d.get("pid"), d.get("ready_seconds"), list(d.get("data_versions") or []),
                                str(d.get("cn_version") or ""), str(d.get("program") or ""), owner=False,
                                owner_pid=int(d.get("owner_pid") or 0), version=str(d.get("version") or ""), warm=str(d.get("warm") or ""))
        persistent = str(cache_dir(self.cfg))
        self.gamedata = self._load_gamedata(self.status.cn_version, persistent)    # 快照旧了（比如没有 EX 的主属性、词条）就从数据库重读
        if self.gamedata is None:
            return False
        self._say(f"接上了已经开着的模拟程序（端口 {self.status.port}，国服数据 {cn_time_text(self.status.cn_version)}）")
        return True

    def _write_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(asdict(self.status), ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def stop(self) -> None:
        """自己开的：关掉；接上去用的：只是不再用它。"""
        owner = self.status.owner
        if self.server is not None and owner:
            self.server.stop()
            try:
                self.state_file.unlink()
            except OSError:
                pass
        self.server = None
        if self.status.state != OFF:
            self.status = SimStatus(OFF, "已关闭")

    def close(self) -> None:
        self.stop()
        self.cache.close()

    @property
    def ready(self) -> bool:
        if self.status.state != READY or self.server is None:
            return False
        return self.server.alive() if self.status.owner else True

    def memory_mb(self) -> int | None:
        return memory_mb(int(self.status.pid)) if self.ready and self.status.pid else None

    def _off(self, reason: str, load_snapshot: bool) -> bool:
        mine = self.status.owner or not self._read_state()
        self.status = SimStatus(OFF, reason, owner_pid=os.getpid())
        if mine:
            self._write_state()                       # 写下原因：接着开的子程序照这个说，不再自己乱开
        if load_snapshot:
            self.gamedata = self._latest_snapshot()
        self._say(f"没接模拟：{reason}")
        return False

    # ---------------------------------------------------------------- 游戏资料
    def snapshot_dir(self) -> Path:
        return self._snapshot_dir

    def _snapshot(self, cn: str) -> GameData | None:
        snap = self.snapshot_dir() / f"cn_{cn}.json"
        if not cn or not snap.is_file():
            return None
        try:
            return GameData.load(snap)
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _load_gamedata(self, cn: str, persistent: str) -> GameData | None:
        """优先读模拟程序这次用的国服数据库，读完存一份快照；读不到就用最新的快照。"""
        got = self._snapshot(cn)
        db = Path(persistent) / f"prod{cn}.db"
        if got is not None and ((got.ex_complete() and got.training_limits) or not (cn and db.is_file())):
            return got                                  # 旧快照里特别装备没有主属性和词条：数据库在就重读一遍
        if cn and db.is_file():
            gd = read_db(db, cn)
            gd.save(self.snapshot_dir() / f"cn_{cn}.json")
            return gd
        return self._latest_snapshot()

    def _latest_snapshot(self) -> GameData | None:
        return latest_snapshot(self.snapshot_dir())

    # ---------------------------------------------------------------- 模拟
    def data_key(self) -> str:
        return ",".join(self.status.data_versions)

    def account_fp(self, account: Account) -> str:
        """账号数据的指纹（训练数据记着它：账号变了，训练数据算过期）。"""
        return self._account_fp(account)

    def _account_fp(self, account: Account) -> str:
        """记着上一个账号对象的指纹。连那个对象一起记：只按 id() 记的话，旧对象被回收、新读进来的账号碰巧拿到同一个 id，
        就会拿到旧账号的指纹（界面每次重读 account.json 时就可能碰上）。"""
        got = self._fp.get(id(account))
        if got is not None and got[0] is account:
            return got[1]
        fp = hashlib.sha256(account.to_json().encode("utf-8")).hexdigest()[:16]
        self._fp = {id(account): (account, fp)}
        return fp

    def key(self, b: R.Battle, account: Account, hits: bool) -> str:
        """一场的缓存键：模拟程序身份 + 游戏数据版本 + 账号数据 + 这一仗。拼出来的请求只由这几样决定。"""
        text = f"{R.REQUEST_FORMAT}|{self.status.program}|{self.data_key()}|{self._account_fp(account)}|{int(hits)}|" \
               f"{b.quest}|{b.difficulty}|{sorted(b.team)}|{sorted(b.owned)}|{sorted(b.relics)}|{b.coins}|{b.seed}"
        lent = sorted(set(b.team) & set(b.borrowed))
        if lent:                                    # 上场的人里有借来的（按 NPC 版算）：和自己的那份算出来的不一样
            text += f"|lent{lent}"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def run(self, battles: list[R.Battle], account: Account, deadline: float | None = None, chunk: int = 96,
            boss_hp: bool = False, use_cache: bool = True, store: bool = True,
            watch: Callable[[float], None] | None = None) -> list[R.Outcome | None]:
        """按顺序模拟一组战斗，返回同样顺序的结果。缓存里有的不算第二遍（use_cache=False 时都重算，体检用）。
        store=False：算出来的不写进缓存（训练用：几百万场，存了也用不上，只会把缓存文件撑大）。
        deadline（time.time() 的值）：到点就不再发新的一批，没算到的位置是 None。
        boss_hp：首领战要算主敌人剩多少血（请求里多要每一下命中的记录）。
        watch：热身用。给了就不按固定时限等回答，而是每秒调用一次 watch(这一批已经等了几秒)，由它决定要不要放弃（抛异常）。"""
        if not self.ready:
            raise SimDown(self.status.reason or "模拟程序没在运行")
        gd = self.gamedata
        keys = [self.key(b, account, boss_hp) for b in battles]
        out: list[R.Outcome | None] = [None] * len(battles)
        missing = []
        for i, k in enumerate(keys):
            got = self._memo.get(k) if use_cache else None
            if got is not None:
                out[i] = R.Outcome.from_dict(got)
            else:
                missing.append(i)
        if missing and use_cache:
            found = self.cache.get_many([keys[i] for i in missing])
            for i in missing:
                if keys[i] in found:
                    self._remember(keys[i], found[keys[i]])
                    out[i] = R.Outcome.from_dict(found[keys[i]])
        todo = [i for i, o in enumerate(out) if o is None]
        self.hits += len(battles) - len(todo)
        self._tl.sent = 0                              # 这一次（这个线程）真发给模拟程序算了几场：判断模块按它量每秒算几场
        for start in range(0, len(todo), chunk):
            if deadline is not None and time.time() >= deadline:
                break
            part = todo[start:start + chunk]
            reqs = [R.build(battles[i], account, gd, hits=boss_hp) for i in part]
            t0 = time.time()
            answers = self._post(reqs, timeout=max(60.0, 3.0 * len(part)), watch=watch)
            self.busy_seconds += time.time() - t0
            self._tl.sent += len(part)
            fresh = {}
            for i, a in zip(part, answers):
                q = gd.quests[battles[i].quest]
                ids = (q.main.id, q.main.unit) if boss_hp else ()
                o = R.read(a, ids)
                out[i] = o
                if o.ok and store:
                    d = o.to_dict()
                    fresh[keys[i]] = d
                    self._remember(keys[i], d)
            if fresh:
                self.cache.put_many(fresh)
        return out

    def sent_last(self) -> int:
        """这个线程上一次 run() 真发给模拟程序算了几场（缓存里查到的不算）。"""
        return int(getattr(self._tl, "sent", 0) or 0)

    # ---------------------------------------------------------------- 热身
    def warm_key(self, account: Account) -> str:
        return f"{self.status.program}|{self.data_key()}|{self._account_fp(account)}"

    def warm_battles(self, account: Account, difficulty: int) -> list[R.Battle]:
        """热身用的战斗：账号里的角色（和黎明界能借来的角色）每五个一队打一场；这个难度会出现的每一关各打一场。
        模拟程序第一次用到一个角色、一个敌人时要读它的资源（这台电脑上第一次用还要从日服的服务器下载），
        热身一遍以后，判断模块的几秒钟时限才够用。"""
        gd = self.gamedata
        units = sorted(set(account.units) | {u for u in gd.npc if u in gd.units})
        units = [u for u in units if u in account.units or u in gd.npc]
        quests = [q.id for kind in ("normal", "extreme", "boss") for area in range(1, 6) for q in gd.quests_for(kind, area, difficulty)]
        if not units or not quests:
            return []
        teams = [tuple(units[i:i + 5]) for i in range(0, len(units), 5)]
        first = teams[0]
        out = [R.Battle(quests[-1], difficulty, t, t, (), 0, 666) for t in teams]
        out += [R.Battle(q, difficulty, first, first, (), 0, 666) for q in quests]
        return out

    def server_log(self) -> Path:
        """模拟程序自己的输出写在哪（接上别人开的那一个时，是同一个运行目录里的 logs/sim_server.log）。"""
        f = getattr(self.server, "log_file", None) if self.server is not None else None
        return Path(f) if f else (self._server_log or paths.logs_dir() / "sim_server.log")

    def warm_up(self, account: Account, difficulty: int, progress: Callable[[int, int], None] | None = None,
                stop: Callable[[], bool] | None = None) -> bool:
        """热身。已经用同样的账号数据和游戏数据热身过（这一个模拟程序）就跳过。返回 True = 热好了；中途停止返回 False。
        模拟程序退出了、连着好几个资源文件都下不成、很久没有一点动静：抛 SimDown，原因写在里面。

        第一次在这台电脑上用，资源要从日服的服务器现下，网络慢的时候一批要好几分钟（2026-12-04 的排查包：平均 2.3 秒一个文件，
        三百个角色要下一千多个）。所以不按固定时限等：只要模拟程序还在、日志还在动，就一直等，同时每秒调用一次 progress，
        下载的进度在 self.net（NetWatch：下了几个、多大、失败几次），界面和运行记录拿去报。
        下载失败、没打成的那几场，最后再打一遍（第二次一般就下下来了）；还不成的记在 self.warm_failed，不挡着开打：
        真用到那个角色时模拟程序会再下。"""
        if not self.ready:
            return False
        key = self.warm_key(account)
        st = self._read_state() or {}
        if st.get("warm") == key and int(st.get("port") or 0) == self.status.port:
            self.status.warm = key
            return True
        battles = self.warm_battles(account, difficulty)
        net = NetWatch(self.server_log())
        self.net, self.warm_failed = net, 0
        done = 0
        checked = [time.time()]

        def watch(waited: float) -> None:
            if stop is not None and stop():
                raise _Stopped()
            net.poll()
            why = net.stuck()
            if why:
                raise SimDown(why)
            if time.time() - checked[0] >= 10:          # 模拟程序还在不在：十秒看一次
                checked[0] = time.time()
                if (self.status.owner and self.server is not None and not self.server.alive()) or \
                        not port_in_use("127.0.0.1", self.status.port):
                    self.status = SimStatus(OFF, "模拟程序中途退出了")
                    raise SimDown("模拟程序中途退出了（热身的时候）")
            if net.quiet() >= QUIET_LIMIT:
                raise SimDown(f"模拟程序 {net.quiet() / 60:.0f} 分钟没有一点动静：日志没有新内容，这一批热身（{waited:.0f} 秒）也没算完")
            if progress:
                progress(done, len(battles))

        failed: list[R.Battle] = []
        try:
            for i in range(0, len(battles), WARM_CHUNK):
                if stop is not None and stop():
                    return False
                part = battles[i:i + WARM_CHUNK]
                got = self.run(part, account, use_cache=False, watch=watch)
                failed += [b for b, o in zip(part, got) if o is None or not o.ok]
                done += len(part)
                if progress:
                    progress(done, len(battles))
            if failed and net.gave_up:
                got = self.run(failed, account, use_cache=False, watch=watch)
                failed = [b for b, o in zip(failed, got) if o is None or not o.ok]
        except _Stopped:
            return False
        net.poll()
        self.warm_failed = len(failed) if net.gave_up else 0
        self.status.warm = key
        st = self._read_state() or {}
        if int(st.get("port") or 0) == self.status.port:
            st["warm"] = key
            try:
                self.state_file.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        return True

    def _remember(self, key: str, d: dict[str, Any]) -> None:
        if len(self._memo) >= MEMO_MAX:
            self._memo.clear()
        self._memo[key] = d

    def _post(self, body: list[dict[str, Any]], timeout: float,
              watch: Callable[[float], None] | None = None) -> list[dict[str, Any]]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        answers: Any = None
        err: Exception | None = None
        for i, wait in enumerate((0.0,) + RETRY_WAITS):
            if wait:                                   # 模拟程序一时没接（WinError 10060 之类）：隔一会儿再发同一批（模拟没有副作用，重发不碍事）
                if (self.status.owner and self.server is not None and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                    break                              # 程序已经不在了：不用再等，交给上面重新开
                time.sleep(wait)
            req = urllib.request.Request(f"http://127.0.0.1:{self.status.port}/simulate", data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                answers = _send(req, timeout) if watch is None else _send_watched(req, watch)
                err = None
                if i:
                    self.retried += 1
                    self._say(f"（模拟程序刚才一时没回答，隔了 {sum(RETRY_WAITS[:i]):.0f} 秒重发，通了）")
                break
            except ValueError as e:                    # 回答不是 JSON：重发也一样
                err = e
                break
            except (urllib.error.URLError, OSError) as e:
                err = e
        if err is not None:
            e = err
            if self.server is None or (self.status.owner and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                self.status = SimStatus(OFF, f"模拟程序中途退出了：{e}")
            raise SimDown(f"模拟程序没回答：{e}") from e
        if not isinstance(answers, list) or len(answers) != len(body):
            raise SimDown("模拟程序回答的条数和请求对不上")
        with self._lock:
            self.sent += len(body)
        return answers

    def _say(self, text: str) -> None:
        if self.log is not None:
            self.log.say(f"  {text}")


def _send(req: urllib.request.Request, timeout: float) -> Any:
    """发一批、等回答（连本机，不走代理）。"""
    with open_local(req, timeout=timeout) as r:
        return json.loads(r.read())


def _send_watched(req: urllib.request.Request, watch: Callable[[float], None]) -> Any:
    """发一批，边等边看：请求放在后台线程里等，这边每秒调用一次 watch(已经等了几秒)，它抛异常就不等了
    （那一批模拟程序还在算，算完的回答没人要，不碍事）。"""
    box: dict[str, Any] = {}
    done = threading.Event()

    def go() -> None:
        try:
            box["answers"] = _send(req, WATCHED_TIMEOUT)
        except BaseException as e:  # noqa: BLE001 —— 原样交给等的那一边
            box["error"] = e
        finally:
            done.set()
    threading.Thread(target=go, name="sim-post", daemon=True).start()
    t0 = time.time()
    while not done.wait(WATCH_EVERY):
        watch(time.time() - t0)
    if "error" in box:
        raise box["error"]
    return box["answers"]


class _Stopped(Exception):
    """热身时点了停止。"""


class SimDown(Exception):
    """模拟程序不能用（没启动、退出了、没回答）。"""


def latest_snapshot(folder: Path) -> GameData | None:
    for snap in sorted(folder.glob("cn_*.json"), reverse=True):
        try:
            return GameData.load(snap)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return None


def gamedata_for_tools(cfg: dict[str, Any], log: Any = None) -> GameData | None:
    """只要游戏资料、不用模拟的子程序（扫描角色）：接上开着的模拟程序；没开着就用最新的快照；
    连快照都没有（第一次用）才自己开一次模拟程序把资料读出来，读完关掉。"""
    sim = Simulator(cfg, log)
    try:
        state = sim._read_state() or {}
        if state.get("state") == READY:
            snapshot = sim._snapshot(str(state.get("cn_version") or ""))
            if snapshot is not None and snapshot.ex_complete():
                return snapshot
        if sim.start(attach_only=True):
            return sim.gamedata
        if sim.gamedata is not None:
            return sim.gamedata
        sim.start()
        return sim.gamedata
    finally:
        sim.close()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259     # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return False


def _kill_leftover(state_file: Path, windows: bool | None = None, run: Callable[..., Any] = subprocess.run) -> None:
    """上一次没关干净留下的模拟程序（只认 PCRCalculatorServer）：关掉，免得占着内存和端口。
    tasklist 的提示（比如「没有运行的任务匹配……」）是按系统语言写的：只按字节找程序名，不当文字解码
    （2026-12-03 按文字解码失败、读回来是空的，启动在这里出错，记录一直删不掉，每次打开都停在「模拟正在准备」）。
    查进程出了任何问题都只是不关它；留下的记录总是删掉。"""
    try:
        d = json.loads(state_file.read_text(encoding="utf-8"))
        pid = int(d.get("pid") or 0) if isinstance(d, dict) else 0
    except (OSError, ValueError, TypeError):
        pid = 0
    try:
        if pid > 0 and (os.name == "nt" if windows is None else windows):
            out = run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                      timeout=10, creationflags=0x08000000).stdout
            if isinstance(out, bytes) and b"PCRCalculatorServer" in out:
                run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10, creationflags=0x08000000)
    except Exception:  # noqa: BLE001 —— 关不掉旧的也照样开新的（端口被占会换一个）
        pass
    finally:
        try:
            state_file.unlink(missing_ok=True)
        except OSError:
            pass

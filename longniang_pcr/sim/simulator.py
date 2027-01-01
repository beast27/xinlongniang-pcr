"""模拟接入：判断模块只通过这里问 PCRCalculator。启动和关闭模拟程序、批量发请求、读结果、缓存、读游戏资料。

谁开的谁关：新龙娘pcr 的窗口一打开就在后台开模拟程序（它是「主人」，迷宫整项任务结束后空闲释放，退出时也关闭）；跑迷宫、扫描这些子程序看到它已经开着，
就直接接上去用（不再另开一个，也不关它）。没有窗口、从命令行直接跑的时候，子程序自己开、自己关。
开着的那一个写在运行目录的 sim_server.json 里（端口、进程号、模拟程序的身份、这次加载的数据版本）。

模拟程序没装、起不来、中途退出时不中断：状态变成「没接模拟」并写明原因，判断模块据此退回只用训练数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from longniang_pcr import paths
from longniang_pcr.account.store import Account
from longniang_pcr.sim import install, lifecycle
from longniang_pcr.sim import request as R
from longniang_pcr.sim.cache import ResultCache, generation_limit_bytes
from longniang_pcr.config import sim_cache_limit_mib
from longniang_pcr.sim.resource import ResourceLedger
from longniang_pcr.sim.gamedata import KIND_CN, MODE_CHANGE, SUMMON, GameData, read_db
from longniang_pcr.sim.netwatch import QUIET_LIMIT, NetWatch, explain_stall
from longniang_pcr.sim.server import Server, ServerInfo, find_exe, memory_mb, open_local, port_in_use, read_log

READY = "在"
PREPARING = "模拟正在准备"
OFF = "没接模拟"
DECISION_TIMEOUT = "PCRCalculator 未在本次判断时限内返回结果"
RESOURCE_WAIT = "模拟程序正在下载战斗资源"
CN_VERSION = re.compile(r"^\d{12}$")              # 国服数据版本就是时间：202611302102 = 2026-11-30 21:02
DEFAULT_VERSION_DATA = {"useJP": False}           # 只改「用国服数据」这一项，别的（日服角色数据版本、取最新国服数据）用模拟程序自己的默认
MEMO_MAX = 200_000                                # 内存里记多少场结果（再多就清掉重记）
RETRY_WAITS = (3.0, 7.0, 15.0)                    # 模拟程序一时没回答（训练里每半小时左右有一次 WinError 10060）：隔这么久重发，三次都不通才算它出问题
WARM_CHUNK = 16                                   # 热身每批几场（第一次要下载资源时一批要很久，批小一点进度报得勤）
WARM_TRIES = 3                                    # 热身里召唤、变身没看到放出来：最多试几次（每次换一关）
WARM_SEED = 666
SKILL_DONE_FRAMES = 300                           # 技能开始以后战斗又打了这么多帧（5 秒）还没记到结束：也算放出来了
STUCK_AGAIN = "这一场上次在模拟程序里卡住了（60 秒没算完），这次不再算"
STUCK_TTL = 600.0                                  # 卡住的场次只记这么久；过了允许重试（一次抖动不该拉黑一整局）
WATCHED_TIMEOUT = 6 * 3600.0                      # 热身那种「边等边看」的请求：连接本身的时限（真正决定放弃的是日志很久没动静）
WATCH_EVERY = 1.0                                 # 边等边看：每隔这么久看一眼（停止、日志、模拟程序还在不在）
# 一局里面的模拟请求（不是热身）等久了也看模拟程序自己的日志（2026-12-06 排查包 182357：它在现下热身没用到的战斗资源、连不上日服的服务器，
# 判断模块等它，工具一声不响地停在三选一上 25 分钟）
MIN_LIMIT = 60.0                                  # 一批模拟最少等这么久才算没回答（一场 3 秒，少于 20 场的批也按 60 秒）
STUCK_GRACE = 10.0                                 # 给服务端 60 秒的单场看门狗留出回报结果的时间
SLOW_SAY = 20.0                                   # 一批等了这么久还在现下资源：每隔这么久往运行记录里写一句下到哪了
DL_STALL = 180.0                                  # 现下资源从第一次没下成起，这么久一个也没下好：多半连不上，不等了
DL_MOVING = 150.0                                 # 模拟程序的日志这么久内还有下载的新消息：算它还在下，不按「没回答」的时限算


# PCRCalculator v2.11.1 SQLiteTool also wraps network failures in its
# download/unhash exception. Require a specific decoding cause, not the wrapper.
_CN_DATABASE = re.compile(r"(?:prod|国服数据库\s*(?:prod)?)(\d{12})\b", re.I)
_CN_ERROR = re.compile(r"数据库(?:下载/反哈希失败|读取失败|\s+prod\d{12}\s+下载或反哈希失败)", re.I)
_UNHASH_CAUSE = re.compile(
    r"rainbow table (?:not found|is empty)|invalid rainbow (?:table|column) mapping|"
    r"数据库反哈希事务失败|(?:failed|unable) to unhash|transition table(?:s| data) differ",
    re.I,
)


def _failed_cn(log: str) -> str:
    versions = set()
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if not _CN_ERROR.search(line) or re.search(r"optionalSchema\s*=\s*true", line, re.I):
            continue
        matches = {m.group(1) for m in _CN_DATABASE.finditer(line)}
        if len(matches) != 1:
            continue
        # .NET prints nested causes on successive " ---> ..." lines. Stop
        # before stack frames or the next independent log message.
        causes = [line]
        for following in lines[i + 1:i + 6]:
            if not following.lstrip().startswith("--->"):
                break
            causes.append(following)
        explicit = re.search(r"(?:error\s*=\s*|[:：]\s*)反哈希失败", line, re.I)
        required_schema = ("数据库读取失败" in line and any(
            re.search(r"\b(?:SqliteException|SQLite Error)\b.*\bno such (?:table|column)\b", cause, re.I)
            for cause in causes))
        if explicit or required_schema or any(_UNHASH_CAUSE.search(cause) for cause in causes):
            versions.update(matches)
    return next(iter(versions)) if len(versions) == 1 else ""


def _auto_cn(version_data: dict) -> bool:
    return (not version_data.get("useJP") and version_data.get("useLatestProd", True) is True
            and "BossVersionCN" not in version_data)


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
    verification_cache: str = ""                  # 可记录自动模式成功试算的缓存目录（主人发布，子进程核对）
    fallback_from: str = ""                       # 读不了的国服版本（为空 = 没回退）
    warm: str = ""                                # 热身过的账号数据和游戏数据（一样就不用再热身）
    instance: str = ""                            # 此次实际启动的服务标记，避免旧状态/PID复用


@dataclass(frozen=True)
class WarmCheck:
    """热身里这一场要看到放出来的技能（召唤、变身）。"""
    groups: tuple[frozenset[tuple[int, int]], ...]  # (释放者编号, 技能编号)，同一释放者的模型和敌人编号等价
    name: str                                     # 说给人听的，例「千歌（召唤）」「黄蜂女王（召唤，极难战斗 770421301）」
    unit: int = 0                                 # 玩家角色编号（敌人那一项是 0）
    npc: bool = False                             # 按借来的 NPC 版练度打的那一种
    quest: int = 0                                # 敌人那一项：哪一关


@dataclass
class WarmItem:
    """热身的一场。"""
    battle: R.Battle
    check: WarmCheck | None = None
    tries: int = 0                                # 第几次试（0 起）
    outcome: R.Outcome | None = None


@dataclass
class WarmReport:
    """一次热身里召唤、变身放没放出来，遗物那一场打成了没有。"""
    units: int = 0                                # 要放的角色（这个账号能用的、会召唤或变身的；两种练度各算一个）
    enemies: int = 0                              # 要放的敌人（关卡）
    seen: list = field(default_factory=list)
    missed: list = field(default_factory=list)    # 试了 WARM_TRIES 次都没看到放出来
    unknown: list = field(default_factory=list)   # 模拟程序没给技能记录，看不出来
    relics: int = 0                               # 带着打的有战斗技能的遗物几件（0 = 没打这一场）
    relic_ok: bool = False
    stuck: int = 0                                # 模拟程序自己放弃了几场（一场算了 60 秒还没完）
    battles: int = 0                              # 一共打了几场

    def text(self) -> str:
        """一两句话（写进运行记录、界面的日志）。"""
        parts = []
        if self.units or self.enemies:
            s = f"会召唤、会变身的角色 {self.units} 个（两种练度都会上场的各算一个）和会召唤的敌人 {self.enemies} 关"
            if not self.missed and not self.unknown:
                s += "，召唤、变身都放出来了"
            else:
                s += f"，放出来了 {len(self.seen)} 个"
                if self.missed:
                    s += f"；重试后仍有 {len(self.missed)} 项技能未覆盖（{'、'.join(self.missed)}）"
                if self.unknown:
                    s += f"；{len(self.unknown)} 项缺少技能记录（{'、'.join(self.unknown)}）"
            parts.append(s)
        if self.relics:
            parts.append(f"带 {self.relics} 件有战斗技能的遗物打的那一场{'打成了' if self.relic_ok else '没打成'}（让模拟程序读进「迷宫效果用敌人」299900）")
        if self.stuck:
            parts.append(f"有 {self.stuck} 场模拟程序卡住了、60 秒后自己放弃（不影响别的）")
        return "；".join(parts) + ("。" if parts else "")


@dataclass
class _WarmCtx:
    difficulty: int
    plan: list
    first: tuple
    strong: list                                  # 能上场的角色按练度从强到弱（会召唤、变身的角色的队友从这里挑）
    setups: list                                  # 会召唤、变身的角色依次试的关卡
    relics: tuple
    outline: str = ""                             # 一句话：热身打哪几样、各几场


def _bucket(rarity: int) -> int:
    """战斗里的样子按星级分三档（PCRCalculator 的 UnitUtility.GetSkinId：角色编号 + 10 / 30 / 60）。"""
    return 1 if rarity <= 2 else (3 if rarity <= 5 else 6)


def _own_used(account: Account, gd: GameData, u: int) -> bool:
    """这个角色上场时用自己的练度（有，而且不低于 NPC 标准）。"""
    own, npc = account.units.get(u), gd.npc.get(u)
    return own is not None and (npc is None or not R.below_npc(own, npc, gd.units.get(u)))


def _npc_too(account: Account, gd: GameData, u: int) -> bool:
    """自己的练度会上场，名单上借来的那一张（NPC 版）也会上场，而且两种星级档次不一样：战斗里的样子、★6 的 UB 都不一样，两种都要热身。"""
    npc = gd.npc.get(u)
    return npc is not None and _own_used(account, gd, u) and _bucket(account.units[u].rarity) != _bucket(npc.rarity)


def _variants(account: Account, gd: GameData, u: int) -> list[bool]:
    """这个角色上场时会用哪几种练度：False = 自己的，True = 借来的 NPC 版。"""
    if _own_used(account, gd, u):
        return [False, True] if _npc_too(account, gd, u) else [False]
    return [True] if u in gd.npc else []


def _strength(account: Account, gd: GameData, u: int) -> tuple:
    """练度强弱（挑队友用）：上场时用的那一份的星级、等级、品级、专武等级。"""
    try:
        b = R.unit_build(account, gd, u)
    except KeyError:
        return (0, 0, 0, 0, -u)
    return (b.rarity, b.level, b.rank, b.uniqueEqLv, -u)


def _hp(q: Any) -> int:
    return sum(e.hp for e in q.enemies)


def _trigger_quests(gd: GameData, difficulty: int) -> list[int]:
    """会召唤、变身的角色依次试的关：
    1. 这个难度血最厚的那一关（多半是最后一个区域的首领：打不死，只要自己的队撑得住就打满时间，UB 一定放得出来）；
    2. 第 1 区域单个敌人血最厚的那一关（敌人等级低、血厚：自己的队不容易死，也不会一下子打完）；
    3. 第 3 区域血最厚的普通战（五个敌人，中等）。"""
    mine = [q for kind in ("boss", "extreme", "normal") for a in range(1, 6) for q in gd.quests_for(kind, a, difficulty)]
    area1 = [q for q in mine if q.area == 1 and q.enemies]
    n3 = gd.quests_for("normal", 3, difficulty)
    out: list[int] = []
    for pick in (max(mine, key=lambda q: (_hp(q), q.id)) if mine else None,
                 max(area1, key=lambda q: (max(e.hp for e in q.enemies), q.id)) if area1 else None,
                 max(n3, key=lambda q: (_hp(q), q.id)) if n3 else None):
        if pick is not None and pick.id not in out:
            out.append(pick.id)
    return out


def _trigger_battle(u: int, npc: bool, quest: int, strong: list[int], difficulty: int) -> R.Battle:
    """会召唤、变身的角色 + 练度最强的四个队友（撑得久，技能放得出来）。npc：按借来的 NPC 版打。"""
    team = (u,) + tuple(x for x in strong if x != u)[:4]
    return R.Battle(quest, difficulty, team, team, (), 0, WARM_SEED, borrowed=(u,) if npc else ())


def _unit_check(gd: GameData, u: int, npc: bool) -> WarmCheck:
    summon = frozenset(s for t, s in gd.lazy.get(u, ()) if t == SUMMON)
    mode = frozenset(s for t, s in gd.lazy.get(u, ()) if t == MODE_CHANGE)
    what = "、".join(w for w, g in (("召唤", summon), ("变身", mode)) if g)
    name = gd.units[u].name if u in gd.units else str(u)
    groups = tuple(frozenset({(u, skill)}) for skill in sorted(summon | mode))
    return WarmCheck(groups, f"{name}（{what}{'，借来的 NPC 版' if npc else ''}）", unit=u, npc=npc)


def _enemy_check(gd: GameData, qid: int) -> WarmCheck | None:
    """这一关的敌人会召唤（召唤出来的在别的关卡里没直接出现过）或者会变身：要看到它放出来。"""
    lz = gd.enemy_lazy.get(qid)
    q = gd.quests.get(qid)
    if not lz or q is None:
        return None
    units = {u for u, _t, _s in lz}
    summon = frozenset(s for _u, t, s in lz if t == SUMMON)
    mode = frozenset(s for _u, t, s in lz if t == MODE_CHANGE)
    names = "、".join(sorted({e.name for e in q.enemies if e.unit in units}))
    what = "、".join(w for w, g in (("召唤", summon), ("变身", mode)) if g)
    groups = tuple(frozenset((i, skill) for i in {u} | {e.id for e in q.enemies if e.unit == u})
                   for u, skill in sorted({(u, skill) for u, _typ, skill in lz}))
    return WarmCheck(groups, f"{names}（{what}，{KIND_CN.get(q.kind, q.kind)} {qid}）", quest=qid)


def _used_skills(o: R.Outcome) -> set[tuple[int, int]]:
    """只计已结束的技能，或放出后战斗仍持续了至少 5 秒的技能。"""
    return {(u, s) for u, s, a, b in o.skills or ()
            if a >= 0 and (b >= a or o.frames - a >= SKILL_DONE_FRAMES)}


def cn_time_text(version: str) -> str:
    """202611302102 → 2026-11-30 21:02（右上角显示的国服数据更新时间）。"""
    v = str(version)
    return f"{v[0:4]}-{v[4:6]}-{v[6:8]} {v[8:10]}:{v[10:12]}" if CN_VERSION.match(v) else v


def data_key_of(versions: list[str]) -> str:
    """采用上游 V1.19 的固定顺序：日服版本从大到小在前，国服版本从大到小在后。
    日志按并行加载完成的先后记录，顺序不代表数据变化；保持旧规范键可复用。
    模拟结果、热身标记和局内判断共用此身份。"""
    vs = [str(v) for v in versions]
    jp = sorted((v for v in vs if not CN_VERSION.match(v)), key=lambda v: (len(v), v), reverse=True)
    cn = sorted((v for v in vs if CN_VERSION.match(v)), key=lambda v: (len(v), v), reverse=True)
    return ",".join(jp + cn)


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
        self._client_lease = None
        self.cache = ResultCache(cache_path or paths.runtime_dir() / "sim_cache.sqlite",
                                 generation_bytes=generation_limit_bytes(sim_cache_limit_mib(cfg)))
        self.gamedata: GameData | None = None
        self._lock = threading.Lock()
        self._reply_slot = threading.Lock()
        self._background_reply_slot = threading.Lock()
        self._dl_said = 0.0
        self.live_error: str | None = None
        self.cancel_check: Callable[[], None] | None = None
        self._tl = threading.local()
        self.resources = ResourceLedger()
        self._memo: dict[str, dict[str, Any]] = {}
        self._fp: dict[int, tuple[Account, str]] = {}
        self.sent = 0                                 # 实际发给模拟程序算了多少场（不算缓存里查到的）
        self.retried = 0                              # 一时没回答、重发以后通了的次数
        self.hits = 0                                 # 缓存里查到的场数
        self.busy_seconds = 0.0                       # 等模拟程序回答一共等了多久
        self.net: NetWatch | None = None              # 最近一次热身时模拟程序下载资源的进度
        self.warm_failed = 0                          # 最近一次热身里，资源没下下来、没打成的场数
        self.warm_report: WarmReport | None = None    # 最近一次热身：召唤、变身放出来了几个，哪些没放出来
        self._stuck_keys: dict[str, float] = {}       # 卡住过的那几场（缓存键 → 卡住的时间）：短时间内同一场不再发

    def _is_stuck(self, key: str) -> bool:
        """这场最近在模拟程序里卡住过吗（过了 STUCK_TTL 就不再算，允许重试）。"""
        at = self._stuck_keys.get(key)
        if at is None:
            return False
        if time.time() - at >= STUCK_TTL:
            self._stuck_keys.pop(key, None)
            return False
        return True

    # ---------------------------------------------------------------- 启动和关闭
    @property
    def state_file(self) -> Path:
        return paths.runtime_dir() / "sim_server.json"

    def start(self, tick: Callable[[float], None] | None = None, attach_only: bool = False) -> bool:
        """接上共享服务或启动一份。启动和自动释放互斥，连接者登记使用凭据。"""
        if self.ready:
            return True
        try:
            with lifecycle.gate(self.state_file, float(self.cfg.get("ready_timeout") or 900), tick):
                st = self._read_state() or {}
                other = int(st.get("owner_pid") or 0) not in (0, os.getpid()) and _pid_alive(int(st["owner_pid"]))
                if self._attach_locked():
                    return True
                if not other:
                    if attach_only:
                        return self._off("模拟程序没开着", load_snapshot=True, publish=False)
                    # 旧记录无法可靠确认所有权时不按 PID 猜、杀进程。
                    if lifecycle.valid_instance(st.get("instance")) and lifecycle.clients_active(self.state_file, st["instance"]):
                        return self._off("旧模拟服务仍有其它任务使用，先保留", load_snapshot=True, publish=False)
                    return self._start_owned(tick)
                if st.get("state") != PREPARING:
                    return self._off(str(st.get("reason") or "已有模拟服务接不上"), load_snapshot=True, publish=False)
            # 老版本的主人未使用门闩，若还在启动，保持原先等待而非另开。
            return self._wait_other(tick)
        except OSError as e:
            self.stop()
            return self._off(f"模拟服务启动或接入失败：{e}", load_snapshot=True, publish=False)

    def _start_owned(self, tick) -> bool:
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
        except OSError as e:
            return self._off(f"模拟程序启动不了：{e}", load_snapshot=True)
        version_data = dict(self.cfg.get("version_data") or DEFAULT_VERSION_DATA)
        self._verified_cn_record = None
        reason, failed_cn = self._launch(info, persistent, version_data, tick)
        fallback_from, pinned_cn = "", ""
        if reason and failed_cn and _auto_cn(version_data) and not info.cmd:
            pinned_cn = self._verified_cn(info.identity, persistent, failed_cn)
            if pinned_cn:
                original = reason
                self._say(f"国服数据 {cn_time_text(failed_cn)} 解析失败，仅重试一次已试算通过的 {cn_time_text(pinned_cn)}")
                pinned_data = {**version_data, "useLatestProd": False, "BossVersionCN": int(pinned_cn)}
                reason, _ = self._launch(info, persistent, pinned_data, tick)
                if reason:
                    reason = f"{original}\n旧数据重试失败：{reason}"
                else:
                    fallback_from = failed_cn
            else:
                reason += "\n没有同一模拟程序已成功试算、且仍在本机的旧国服数据，不自动切换。"
        if reason:
            return self._off(reason, load_snapshot=True)
        versions = self.server.data_versions()
        cn = next((v for v in versions if CN_VERSION.match(v)), "")
        if fallback_from and cn != pinned_cn:
            self.stop()
            return self._off("模拟程序实际加载的数据与已验证版本不一致，停止兼容重试", load_snapshot=False)
        self.status = replace(self.status, state=READY, reason="", ready_seconds=self.server.ready_seconds,
                              data_versions=versions, cn_version=cn, fallback_from=fallback_from)
        self.gamedata = self._load_gamedata(cn, str(persistent), exact=bool(fallback_from))
        if self.gamedata is not None and self.gamedata.version == cn and _auto_cn(version_data) and not fallback_from and not info.cmd:
            if CN_VERSION.fullmatch(cn) and (persistent / f"prod{cn}.db").is_file():
                resolved = str(persistent.resolve())
                self.status = replace(self.status, verification_cache=resolved)
                self._verified_cn_record = (info.identity, resolved, cn)
        if self.gamedata is None:
            self.stop()
            return self._off(f"找不到模拟程序这次用的国服数据库（prod{cn}.db），也没有游戏资料快照", load_snapshot=False)
        self._write_state()
        self._say(f"模拟程序准备好了（{self.server.ready_seconds} 秒，国服数据 {cn_time_text(cn)}）")
        return True

    def _launch(self, info: ServerInfo, persistent: Path, version_data: dict, tick) -> tuple[str, str]:
        try:
            self.server = Server(info, "127.0.0.1", int(self.cfg.get("port") or 18200),
                                 self._server_log or paths.logs_dir() / "sim_server.log",
                                 version_data=version_data, persistent_path=str(persistent))
            self.server.start()
        except OSError as e:
            self.server = None
            return f"模拟程序启动不了：{e}", ""
        self.status = SimStatus(PREPARING, "第一次要加载数据", self.server.port, self.server.proc.pid,
                                program=info.identity, owner=True, owner_pid=os.getpid(),
                                version=install.version_of(info.folder), instance=uuid4().hex)
        self._write_state()
        if self.server.wait_ready(float(self.cfg.get("ready_timeout") or 900), tick):
            return "", ""
        exited = not self.server.alive()
        why = "中途退出了" if exited else "等了太久还没准备好"
        tail, reason = self.server.log_tail(5), self.server.log_reason()
        try:
            failed = _failed_cn(read_log(self.server.log_file)) if exited else ""
        except OSError:
            failed = ""
        self.server.stop()
        self.server = None
        return (f"模拟程序{why}。"+ (f"它说：{reason}\n" if reason else "") + f"日志最后几行：\n{tail}", failed)

    @property
    def _verified_cn_file(self) -> Path:
        return self.state_file.with_name("sim_verified_cn.json")

    def _verified_cn(self, program: str, persistent: Path, failed: str) -> str:
        try:
            if not persistent.resolve().is_relative_to(paths.runtime_dir().resolve()):
                return ""
            d = json.loads(self._verified_cn_file.read_text(encoding="utf-8"))
            if not isinstance(d, dict) or d.get("engine") != program or d.get("cache") != str(persistent.resolve()):
                return ""
            cn = d.get("cn", "")
            if isinstance(cn, str) and CN_VERSION.fullmatch(cn) and cn < failed and (persistent / f"prod{cn}.db").is_file():
                return cn
        except (OSError, ValueError):
            pass
        return ""

    def _record_verified_cn(self) -> None:
        with self._lock:
            record = getattr(self, "_verified_cn_record", None)
            if record is None:
                return
            engine, cache, cn = record
            path = self._verified_cn_file
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
                    tmp = Path(f.name)
                    json.dump({"engine": engine, "cache": cache, "cn": cn}, f)
                tmp.replace(path)
                self._verified_cn_record = None
            except OSError:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass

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
                return self._off("新龙娘pcr 的窗口开着的模拟程序接不上", load_snapshot=True, publish=False)
            if d.get("state") != PREPARING or not _pid_alive(int(d.get("owner_pid") or 0)):
                return self._off(str(d.get("reason") or "新龙娘pcr 的窗口那边的模拟程序没开成"), load_snapshot=True, publish=False)
            if tick:
                tick(time.time() - t0)
            time.sleep(0.5)
        return self._off("等新龙娘pcr 的窗口那边的模拟程序准备好，等了太久", load_snapshot=True, publish=False)

    def _attach(self) -> bool:
        try:
            with lifecycle.gate(self.state_file):
                return self._attach_locked()
        except OSError:
            self.stop()
            return False

    def _attach_locked(self) -> bool:
        """运行目录里记着一个开着的模拟程序、而且它能回答：接上去用。"""
        self._verified_cn_record = None
        d = self._read_state()
        if not d or d.get("state") != READY or not d.get("port"):
            return False
        probe = Server.__new__(Server)
        probe.host, probe.port = "127.0.0.1", int(d["port"])
        if not port_in_use(probe.host, probe.port) or not Server.answers(probe):
            return False
        held = lifecycle.lease(self.state_file, d.get("instance", ""))
        self._client_lease = held
        probe.proc = None
        self.server = probe
        self.status = SimStatus(READY, "", int(d["port"]), d.get("pid"), d.get("ready_seconds"), list(d.get("data_versions") or []),
                                str(d.get("cn_version") or ""), str(d.get("program") or ""), owner=False,
                                owner_pid=int(d.get("owner_pid") or 0), version=str(d.get("version") or ""), warm=str(d.get("warm") or ""),
                                fallback_from=str(d.get("fallback_from") or ""),
                                verification_cache=str(d.get("verification_cache") or ""), instance=str(d.get("instance") or ""))
        persistent = str(cache_dir(self.cfg))
        try:
            self.gamedata = self._load_gamedata(self.status.cn_version, persistent, exact=bool(self.status.fallback_from))
        except BaseException:
            self.stop()   # 连接失败必须解除凭据
            raise
        if self.gamedata is None:
            if held is not None:
                held.close()
            self._client_lease = None
            self.server = None
            return False
        self._client_lease = held
        cn = self.status.cn_version
        if (self.status.verification_cache and self.status.program and not self.status.fallback_from
                and _auto_cn(dict(self.cfg.get("version_data") or DEFAULT_VERSION_DATA))
                and CN_VERSION.fullmatch(cn) and self.gamedata.version == cn):
            try:
                cache = Path(persistent).resolve()
                if str(cache) == self.status.verification_cache and (cache / f"prod{cn}.db").is_file():
                    self._verified_cn_record = (self.status.program, str(cache), cn)
            except OSError:
                pass
        self._say(f"接上了已经开着的模拟程序（端口 {self.status.port}，国服数据 {cn_time_text(self.status.cn_version)}）")
        return True

    def _write_state(self) -> None:
        tmp = None
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.state_file.parent, delete=False) as f:
                tmp = Path(f.name)
                json.dump(asdict(self.status), f, ensure_ascii=False)
            tmp.replace(self.state_file)
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _same_owned_state(self) -> bool:
        st, d = self.status, self._read_state() or {}
        proc = getattr(self.server, "proc", None)
        return (st.owner and st.owner_pid == os.getpid() and lifecycle.valid_instance(st.instance)
                and proc is not None and proc.pid == st.pid
                and d.get("instance") == st.instance and d.get("owner_pid") == st.owner_pid
                and d.get("pid") == st.pid and d.get("port") == st.port)

    def release_idle(self) -> tuple[bool, str]:
        """只自动关闭可证明是自己的服务；同目录任何登记的共享使用者都阻止释放。"""
        if not self.status.owner:
            return False, "共享模拟服务，不自动关闭"
        try:
            with lifecycle.gate(self.state_file):
                if not self._same_owned_state():
                    return False, "不能确认模拟实例归属，保留服务"
                if lifecycle.clients_active(self.state_file, self.status.instance):
                    return False, "其它任务仍在使用模拟服务，暂不关闭"
                self.stop()
                return True, "已释放本程序启动的模拟服务"
        except OSError as e:
            return False, f"模拟服务暂未释放：{e}"

    def stop(self) -> None:
        """自己开的：关闭自己的真实进程句柄；接入的：仅解除使用凭据。"""
        handle = getattr(self, "_client_lease", None)
        self._client_lease = None
        if handle is not None:
            handle.close()
        if self.server is not None and self.status.owner:
            # 检查记录再删除，避免把其它实例刚写下的记录删掉。实际关闭只用原 Popen。
            mine = self._same_owned_state()
            self.server.stop()
            if mine and self._same_owned_state():
                try:
                    self.state_file.unlink(missing_ok=True)
                except OSError:
                    pass
        self.server = None
        if self.status.state != OFF:
            self.status = SimStatus(OFF, "已关闭")

    def release_disk_cache(self) -> None:
        """Release only disk-cache ownership; keep live service, leases and memo."""
        self.cache.close()

    def reopen_disk_cache(self, cfg: dict[str, Any]) -> None:
        """Called by a GUI worker before warm-up, never on the UI thread."""
        path = self.cache.path
        self.release_disk_cache()
        self.cache = ResultCache(path, generation_bytes=generation_limit_bytes(sim_cache_limit_mib(cfg)))

    def close(self) -> None:
        # 正常退出也不要拔掉仍被其它本项目任务共享的服务器。
        # 未发布 READY 的进程还不能被接入，可以直接清理启动残留。
        try:
            if self.status.owner and self.ready:
                warned = False
                while True:
                    released, why = self.release_idle()
                    if released:
                        break
                    if "其它任务" not in why and "正被" not in why:
                        self._say("关闭时不能可靠释放模拟：" + why)
                        break
                    if not warned:
                        self._say("其它任务仍在使用模拟服务，等待它们结束。")
                        warned = True
                    time.sleep(.2)
            else:
                self.stop()
        finally:
            self.cache.close()

    @property
    def ready(self) -> bool:
        if self.status.state != READY or self.server is None:
            return False
        return self.server.alive() if self.status.owner else True

    def memory_mb(self) -> int | None:
        return memory_mb(int(self.status.pid)) if self.ready and self.status.pid else None

    def _off(self, reason: str, load_snapshot: bool, publish: bool = True) -> bool:
        mine = publish and (self.status.owner or not self._read_state())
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

    def _load_gamedata(self, cn: str, persistent: str, *, exact: bool = False) -> GameData | None:
        """优先读模拟程序这次用的国服数据库，读完存一份快照；读不到就用最新的快照。"""
        got = self._snapshot(cn)
        db = Path(persistent) / f"prod{cn}.db"
        if exact and got is not None and got.version != cn:
            got = None
        if got is not None and ((got.ex_complete() and got.training_limits and got.relic_scaling is not None)
                                or not (cn and db.is_file())):
            return got                                  # 旧快照里特别装备没有主属性和词条：数据库在就重读一遍
        if cn and db.is_file():
            try:
                gd = read_db(db, cn)
                gd.save(self.snapshot_dir() / f"cn_{cn}.json")
            except (OSError, ValueError, sqlite3.Error):
                if exact:
                    return None
                raise
            return gd if not exact or gd.version == cn else None
        return None if exact else self._latest_snapshot()

    def _latest_snapshot(self) -> GameData | None:
        return latest_snapshot(self.snapshot_dir())

    # ---------------------------------------------------------------- 模拟
    def data_key(self) -> str:
        return data_key_of(self.status.data_versions)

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

    def key(self, b: R.Battle, account: Account, hits: bool, skills: bool = False) -> str:
        """一场的缓存键：模拟程序身份 + 游戏数据版本 + 账号数据 + 这一仗。拼出来的请求只由这几样决定。"""
        text = f"{R.REQUEST_FORMAT}|{self.status.program}|{self.data_key()}|{self._account_fp(account)}|{int(hits)}|" \
               f"{b.quest}|{b.difficulty}|{sorted(b.team)}|{sorted(b.owned)}|{sorted(b.relics)}|{b.coins}|{b.seed}"
        lent = sorted(set(b.team) & set(b.borrowed))
        if lent:                                    # 上场的人里有借来的（按 NPC 版算）：和自己的那份算出来的不一样
            text += f"|lent{lent}"
        if skills:                                  # 要了技能记录的（热身用）：结果里多一项，和平常的分开
            text += "|skills"
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def begin_lap_resources(self):
        self.resources.begin()
        self.resources.peak(self.resources.work(), len(self._memo))

    def work_context(self, task, area, col, *, cancel=None):
        self.resources.scope(task, area, col, cancel)

    def seal_lap_resources(self):
        self.resources.seal()

    def lap_resource_summary(self):
        return self.resources.summary()

    def run(self, battles: list[R.Battle], account: Account, deadline: float | None = None, chunk: int = 96,
            boss_hp: bool = False, use_cache: bool = True, store: bool = True,
            watch: Callable[[float], None] | None = None, skills: bool = False,
            interrupt: Callable[[], bool] | None = None, reply_grace: float = 0.0) -> list[R.Outcome | None]:
        """按顺序模拟一组战斗，返回同样顺序的结果。缓存里有的不算第二遍（use_cache=False 时都重算，体检用）。
        store=False：算出来的不写进缓存（训练用：几百万场，存了也用不上，只会把缓存文件撑大）。
        deadline（time.time() 的值）：到点就不再发新的一批，没算到的位置是 None。
        boss_hp：首领战要算主敌人剩多少血（请求里多要每一下命中的记录）。
        watch：热身用。给了就不按固定时限等回答，而是每秒调用一次 watch(这一批已经等了几秒)，由它决定要不要放弃（抛异常）。
        skills：热身用。请求里多要每次放技能的记录（Outcome.skills），看召唤、变身放没放出来。
        reply_grace：普通战首队还没有有效结果时，限一次继续等当前 HTTP 回复或等前一个请求释放发送槽。"""
        batch_started = time.perf_counter()
        live_deadline = getattr(self._tl, "decision_deadline", None)
        deadline = min(v for v in (deadline, live_deadline, float("inf")) if v is not None)
        background = interrupt is not None and live_deadline is None
        if live_deadline is None or getattr(self._tl, "recovery", ""):
            reply_grace = 0.0
        if not self.ready:
            raise SimDown(self.status.reason or "模拟程序没在运行")
        if watch is None:
            self.check_live()
        gd = self.gamedata
        keys = [self.key(b, account, boss_hp, skills) for b in battles]
        out: list[R.Outcome | None] = [None] * len(battles)
        missing = []
        memory_hits = disk_hits = 0
        work = self.resources.work()
        for i, k in enumerate(keys):
            got = self._memo.get(k) if use_cache else None
            if got is not None:
                memory_hits += 1
                out[i] = R.Outcome.from_dict(got)
            else:
                missing.append(i)
        if missing and use_cache:
            found = self.cache.get_many([keys[i] for i in missing])
            for i in missing:
                if keys[i] in found:
                    disk_hits += 1
                    self._remember(keys[i], found[keys[i]])
                    out[i] = R.Outcome.from_dict(found[keys[i]])
        with self._lock:
            for i, o in enumerate(out):
                if o is None and self._is_stuck(keys[i]):
                    out[i] = R.Outcome(False, STUCK_AGAIN)
        todo = [i for i, o in enumerate(out) if o is None]
        self.hits += len(battles) - len(todo)
        self.resources.cache(work, memory_hits, disk_hits, len(battles) - len(todo) - memory_hits - disk_hits,
                             len(battles), len(self._memo))
        self._timing("cache", time.perf_counter() - batch_started, hits=len(battles) - len(todo))
        self._tl.sent = 0                              # 这一次（这个线程）真发给模拟程序算了几场：判断模块按它量每秒算几场
        for start in range(0, len(todo), chunk):
            if deadline is not None and time.time() >= deadline:
                break
            part = todo[start:start + chunk]
            with self._lock:
                retry_part = part
                part = [i for i in retry_part if not self._is_stuck(keys[i])]
                for i in retry_part:
                    if self._is_stuck(keys[i]):
                        out[i] = R.Outcome(False, STUCK_AGAIN)
            if not part:
                continue
            reqs = [R.build(battles[i], account, gd, hits=boss_hp, skills=skills) for i in part]
            t0 = time.time()
            limit = max(MIN_LIMIT, 3.0 * len(part))
            net = NetWatch(self.server_log(), clock=time.monotonic) if watch is None else None
            mine = self._slow_watch(limit, len(part), net) if net is not None else watch
            timed = deadline != float("inf") or interrupt is not None
            recovery_end = deadline + reply_grace
            if live_deadline is not None and self._tl.first_batch == 0:
                self._tl.first_batch = len(part)

            def bounded(waited: float) -> None:
                nonlocal deadline
                self.check_live()
                if self.status.owner and self.server is not None and not self.server.alive():
                    raise SimDown("模拟程序中途退出了")
                if interrupt is not None and interrupt():
                    raise _BatchAbandoned("abandoned")
                recovering = bool(reply_grace and self._tl.recovery == "waiting")
                if recovering and net is not None:
                    net.poll()
                    if net.last_download is not None or net.fail_at is not None:
                        self._tl.decision_issue = RESOURCE_WAIT
                        raise _BatchAbandoned("foreground_expired")
                if not background and (time.time() >= deadline or
                                       recovering and time.monotonic() - self._tl.recovery_at >= reply_grace):
                    if net is not None:
                        net.poll()
                    self._tl.decision_issue = (RESOURCE_WAIT if net is not None and
                                               (net.last_download is not None or net.fail_at is not None)
                                               else DECISION_TIMEOUT)
                    if reply_grace and self._tl.decision_issue == DECISION_TIMEOUT:
                        if not self.status.owner and not port_in_use("127.0.0.1", self.status.port):
                            raise SimDown("模拟程序中途退出了")
                        if not recovering:
                            self._tl.recovery = "waiting"
                            self._tl.recovery_at = time.monotonic()
                            deadline = recovery_end
                            if self.log is not None:
                                self.log.event("sim_team_recovery", phase="start", battles=len(part),
                                               waiting="reply" if waited else "slot_or_send", limit=reply_grace)
                            if time.time() < deadline:
                                return
                    raise _BatchAbandoned("foreground_expired")

            post_started = time.perf_counter()
            result = "completed"
            try:
                if timed:
                    answers = self._post(reqs, timeout=limit, watch=mine, net=net, budget_watch=bounded,
                                         background=background, deadline=None if background else recovery_end)
                else:
                    answers = self._post(reqs, timeout=limit, watch=mine, net=net)
            except _BatchAbandoned as exc:
                result = str(exc)
                break
            except (SimDown, OSError):
                result = "service_fault"
                raise
            except BaseException:
                result = "abandoned"
                raise
            finally:
                if reply_grace and self._tl.recovery == "waiting":
                    self._tl.recovery = ("received" if result == "completed" else "resource" if self.decision_issue() == RESOURCE_WAIT
                                         else "expired" if result == "foreground_expired" else result)
                    self._tl.recovery_seconds = time.monotonic() - self._tl.recovery_at
                    if result == "completed":
                        self._tl.decision_issue = ""
                self.resources.observed(work, result, len(part))
                if self.log is not None and timed:
                    self.log.event("sim_batch", background=background, outcome=result, battles=len(part),
                                   task=work[1], area=work[2], col=work[3],
                                   seconds=round(time.perf_counter() - post_started, 3),
                                   issue=self.decision_issue() if result == "foreground_expired" else "")
                self._timing("reply", time.perf_counter() - post_started)
                if net is not None:
                    net.poll()
                    self._timing("resource_download", net.download_ms / 1000, files=net.files)
            stuck = self._stuck_in_batch(net, reqs) if net is not None else set()
            self.busy_seconds += time.time() - t0
            self._tl.sent += len(part)
            fresh = {}
            verified = False
            skipped = 0
            for j, (i, a) in enumerate(zip(part, answers)):
                q = gd.quests[battles[i].quest]
                ids = (q.main.id, q.main.unit) if boss_hp else ()
                o = R.read(a, ids, skills=skills)
                if not o.ok and j in stuck:
                    with self._lock:
                        self._stuck_keys[keys[i]] = time.time()
                    o = R.Outcome(False, STUCK_AGAIN)
                    skipped += 1
                out[i] = o
                verified |= o.ok
                if o.ok and store:
                    d = o.to_dict()
                    fresh[keys[i]] = d
                    self._remember(keys[i], d)
            if verified and getattr(self, "_verified_cn_record", None) is not None:
                self._record_verified_cn()
            if fresh:
                self.cache.put_many(fresh)
                self.resources.peak(work, len(self._memo))
            if skipped:
                self._say(f"（模拟程序在约 60 秒后弃算 {skipped} 场。已核对日志中的请求，本次运行将跳过这些相同请求。）")
        return out

    def begin_decision(self, deadline: float | None) -> None:
        self._tl.decision_deadline = deadline
        self._tl.decision_issue = ""
        self._tl.first_batch = 0
        self._tl.recovery = ""
        self._tl.recovery_seconds = 0.0
        self._tl.decision_metrics = {"cache_s": 0.0, "cache_hits": 0, "reply_s": 0.0, "reply_queue_s": 0.0,
                                     "resource_download_s": 0.0, "resource_download_files": 0}

    def end_decision(self) -> dict:
        self._tl.decision_deadline = None
        return getattr(self._tl, "decision_metrics", {})

    def decision_issue(self) -> str:
        return getattr(self._tl, "decision_issue", "")

    def decision_trace(self) -> tuple[int, str, float]:
        return (getattr(self._tl, "first_batch", 0), getattr(self._tl, "recovery", ""),
                getattr(self._tl, "recovery_seconds", 0.0))

    def _timing(self, key: str, seconds: float, **counts: int) -> None:
        if getattr(self._tl, "decision_deadline", None) is None:
            return
        stats = self._tl.decision_metrics
        stats[key + "_s"] += seconds
        for name, count in counts.items():
            stats[key + "_" + name] += count

    def check_live(self) -> None:
        if self.cancel_check is not None:
            self.cancel_check()
        if self.live_error is not None:
            raise SimNet(self.live_error)

    def _slow_watch(self, limit: float, n: int, net: NetWatch) -> Callable[[float], None]:
        def watch(waited: float) -> None:
            self.check_live()
            now = time.monotonic()
            with self._lock:
                net.poll()
                loading = net.last_download is not None and now - net.last_download < DL_MOVING
                failed_for = now - net.fail_at if net.fail_at is not None else None
                why = net.stuck()
                if why:
                    self.live_error = why.replace("再点一次开始", "再点「接着打」")
                elif failed_for is not None and failed_for >= DL_STALL:
                    self.live_error = explain_stall(net.refused, net.cause or net.why, failed_for)
                say = (loading or failed_for is not None) and waited >= SLOW_SAY and now - self._dl_said >= SLOW_SAY
                if say:
                    self._dl_said = now
                    brief = net.brief()
                # 给服务端的单场 60 秒看门狗留出回报结果的时间。
                grace = STUCK_GRACE if net.stuck_battles or limit == MIN_LIMIT else 0
            self.check_live()
            if say:
                self._say(f"（等待模拟程序下载战斗资源，这一批 {n} 场已等 {waited:.0f} 秒：{brief}）")
            if waited >= limit + grace and not loading and failed_for is None:
                raise _ReplyTimeout(f"等了 {waited:.0f} 秒没回答")
        return watch

    def _stuck_in_batch(self, net: NetWatch, requests: list[dict]) -> set[int]:
        net.poll()
        return {i for i, req in enumerate(requests) if any(_matches_logged_request(req, got) for got in net.stuck_requests)}

    def sent_last(self) -> int:
        """这个线程上一次 run() 真发给模拟程序算了几场（缓存里查到的不算）。"""
        return int(getattr(self._tl, "sent", 0) or 0)

    # ---------------------------------------------------------------- 热身
    def warm_key(self, account: Account) -> str:
        return f"warm-2-d5|{self.status.program}|{self.data_key()}|{self._account_fp(account)}"

    @property
    def warm_dir(self) -> Path:
        return cache_dir(self.cfg) / ".lnpcr-warm"

    def _warm_marker(self, account: Account) -> Path:
        key = hashlib.sha256(self.warm_key(account).encode("utf-8")).hexdigest()
        return self.warm_dir / key

    def warm_ready(self, account: Account) -> bool:
        return bool(self.gamedata and self.gamedata.ex_complete() and self._warm_marker(account).is_file())

    def warm_battles(self, account: Account, difficulty: int) -> list[R.Battle]:
        """热身第一轮要打的战斗（没放出来的召唤、变身后面还会换一关再试，不在这里面）。"""
        return [it.battle for it in self.warm_plan(account, difficulty)]

    def warm_plan(self, account: Account, difficulty: int) -> list[WarmItem]:
        """热身要打的战斗，顺序就是打的顺序。目标：第一次热身做完以后，跑的时候模拟程序不用再现下任何资源，不用再开代理
        （2026-12-07 用户：「尽量让玩家在第一次热身完成之后，后续都不用挂代理运行」）。
        PCRCalculator 开打时读上场的角色和敌人；战斗打到一半才读的是召唤物和变身后的样子（技能放出来那一刻才读）。所以：
        1. 账号里的角色和黎明界能借来的角色每五个一队打一场（按上场时的练度：自己的，或者练度不够换成的 NPC 版）；
        2. 自己有、练度也够、但星级档次和 NPC 版不一样的（★6 对 NPC 的 ★3～5 之类），再按借来的 NPC 版打一场：
           战斗里的样子按星级分三档，★6 的 UB 也不一样，编队名单上「借来的」那一张用的就是 NPC 版；
        3. 难度 5 的关卡各打一场，会召唤的敌人要看到它放出召唤；
        4. 会召唤、会变身的角色各打一场（两种练度都会上场的，两种各一场），要看到召唤、变身放出来；
        5. 带着全部有战斗技能的遗物打一场：模拟程序会多加一个看不见的「迷宫效果用敌人」（模型 299900）来放遗物的技能，
           不带遗物就一直读不到它（2026-12-06 排查包 193603：代理断了以后卡在现下它的资源上）。
        召唤、变身放没放出来看模拟程序给的技能记录（请求里 CalcStats 带 16），没看到的换一关再打，最多试 WARM_TRIES 次。"""
        return self._warm_ctx(account, difficulty).plan

    def _warm_ctx(self, account: Account, difficulty: int) -> "_WarmCtx":
        gd = self.gamedata
        if difficulty != 5:
            return _WarmCtx(difficulty, [], (), [], [], (), "仅为难度 5 热身")
        units = sorted(set(account.units) | {u for u in gd.npc if u in gd.units})
        quests = [q.id for kind in ("normal", "extreme", "boss") for area in range(1, 6)
                  for q in gd.quests_for(kind, area, difficulty)]
        if not units or not quests:
            return _WarmCtx(difficulty, [], (), [], [], (), "没有能上场的角色或关卡")
        end = quests[-1]
        teams = [tuple(units[i:i + 5]) for i in range(0, len(units), 5)]
        first = teams[0]
        plan = [WarmItem(R.Battle(end, difficulty, t, t, (), 0, WARM_SEED)) for t in teams]
        alt = [u for u in units if _npc_too(account, gd, u)]
        plan += [WarmItem(R.Battle(end, difficulty, t, t, (), 0, WARM_SEED, borrowed=t))
                 for t in (tuple(alt[i:i + 5]) for i in range(0, len(alt), 5))]
        for q in quests:
            plan.append(WarmItem(R.Battle(q, difficulty, first, first, (), 0, WARM_SEED), _enemy_check(gd, q)))
        strong = sorted(units, key=lambda u: _strength(account, gd, u), reverse=True)
        setups = _trigger_quests(gd, difficulty)
        for u in sorted(gd.lazy):
            if u not in units or not setups:
                continue
            for npc in _variants(account, gd, u):
                plan.append(WarmItem(_trigger_battle(u, npc, setups[0], strong, difficulty), _unit_check(gd, u, npc)))
        relics = gd.skill_relics if gd.ex_complete() else tuple(sorted(gd.relics))
        if relics:
            plan.append(WarmItem(R.Battle(quests[0], difficulty, first, first, relics, 0, WARM_SEED)))
        trig = [it.check for it in plan if it.check is not None and it.check.unit]
        summon = {c.unit for c in trig if any(t == SUMMON for t, _s in gd.lazy.get(c.unit, ()))}
        mode = {c.unit for c in trig if any(t == MODE_CHANGE for t, _s in gd.lazy.get(c.unit, ()))}
        enemy = sum(1 for it in plan if it.check is not None and it.check.quest)
        alt_teams = (len(alt) + 4) // 5
        parts = [f"账号里的角色和能借来的角色每五个一队 {len(teams)} 场"]
        if alt_teams:
            parts.append(f"自己的和借来的 NPC 版星级不同的 {len(alt)} 个角色按 NPC 版再打 {alt_teams} 场")
        parts.append(f"难度 5 关卡 {len(quests)} 场")
        if trig:
            parts.append(f"会召唤的角色 {len(summon)} 个、会变身的 {len(mode)} 个各打到放出来（按上场的练度共 {len(trig)} 场）")
        if enemy:
            parts.append(f"会召唤的敌人 {enemy} 关要看到它放出来")
        if relics:
            parts.append(f"带 {len(relics)} 件有战斗技能的遗物打 1 场")
        return _WarmCtx(difficulty, plan, first, strong, setups, relics, "、".join(parts))

    def warm_outline(self, account: Account, difficulty: int) -> str:
        """一句话：热身打哪几样、各几场（运行记录里热身开头那一句）。"""
        return self._warm_ctx(account, difficulty).outline

    def _warm_again(self, ctx: "_WarmCtx", it: WarmItem) -> WarmItem | None:
        """没看到放出来的那一项换一种打法再试（试满 WARM_TRIES 次返回 None）。
        角色：换下一关（ctx.setups 的顺序），队友不变；敌人：第 2 次用最强的五个人（撑得久），第 3 次换一个随机种子。"""
        k = it.tries + 1
        if k >= WARM_TRIES or it.check is None:
            return None
        c, b = it.check, it.battle
        if c.unit:
            got = _trigger_battle(c.unit, c.npc, ctx.setups[k % len(ctx.setups)], ctx.strong, ctx.difficulty)
            return WarmItem(replace(got, seed=WARM_SEED + k), c, k)
        team = tuple(ctx.strong[:5]) if k == 1 else ctx.first
        return WarmItem(R.Battle(b.quest, b.difficulty, team, team, (), 0, WARM_SEED + k), c, k)

    def server_log(self) -> Path:
        """模拟程序自己的输出写在哪（接上别人开的那一个时，是同一个运行目录里的 logs/sim_server.log）。"""
        f = getattr(self.server, "log_file", None) if self.server is not None else None
        return Path(f) if f else (self._server_log or paths.logs_dir() / "sim_server.log")

    def warm_up(self, account: Account, difficulty: int, progress: Callable[[int, int], None] | None = None,
                stop: Callable[[], bool] | None = None) -> bool:
        """热身（打哪些见 warm_plan）。同版本、同一账号数据的完成标记可以跨进程复用。中途停止返回 False。
        模拟程序退出了、连着好几个资源文件都下不成、很久没有一点动静：抛 SimDown，原因写在里面。

        第一次在这台电脑上用，资源要从日服的服务器现下，网络慢的时候一批要好几分钟（2026-12-04 的排查包：平均 2.3 秒一个文件，
        三百个角色要下一千多个）。所以不按固定时限等：只要模拟程序还在、日志还在动，就一直等，同时每秒调用一次 progress(打完几场, 一共几场)，
        下载的进度在 self.net（NetWatch：下了几个、多大、失败几次），界面和运行记录拿去报。没看到放出来的召唤、变身会换一关再打，
        「一共几场」会跟着变多。下载失败、没打成的那几场，最后再打一遍（第二次一般就下下来了）；还不成的记在 self.warm_failed，
        不挡着开打：真用到那个角色时模拟程序会再下。召唤、变身放没放出来记在 self.warm_report。"""
        if not self.ready:
            return False
        if difficulty != 5:
            return True
        key = self.warm_key(account)
        self.warm_failed, self.warm_report, self.net = 0, None, None
        if self.warm_ready(account):
            self.status.warm = key
            return True
        ctx = self._warm_ctx(account, difficulty)
        net = NetWatch(self.server_log())
        report = WarmReport(units=len({(it.check.unit, it.check.npc) for it in ctx.plan if it.check and it.check.unit}),
                            enemies=len({it.check.quest for it in ctx.plan if it.check and it.check.quest}),
                            relics=len(ctx.relics))
        self.net, self.warm_failed, self.warm_report = net, 0, report
        count = {"done": 0, "total": len(ctx.plan)}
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
                progress(count["done"], count["total"])

        ran: list[WarmItem] = []
        used: dict[WarmCheck, set[tuple[int, int]]] = {}

        def covered(check: WarmCheck) -> bool:
            return all(group & used.get(check, set()) for group in check.groups)

        def go(items: list[WarmItem]) -> list[WarmItem]:
            """按 WARM_CHUNK 一批打完，结果记在每一项上；返回没打成的（资源没下下来之类）。"""
            ran.extend(items)
            bad = []
            for i in range(0, len(items), WARM_CHUNK):
                if stop is not None and stop():
                    raise _Stopped()
                part = items[i:i + WARM_CHUNK]
                for group, skills in (([it for it in part if it.check is None], False), ([it for it in part if it.check is not None], True)):
                    if not group:
                        continue
                    got = self.run([it.battle for it in group], account, use_cache=False, store=not skills, watch=watch, skills=skills)
                    for it, o in zip(group, got):
                        it.outcome = o
                        if it.check is not None and o is not None and o.ok and o.skills is not None:
                            used.setdefault(it.check, set()).update(_used_skills(o))
                        if o is None or not o.ok:
                            bad.append(it)
                count["done"] += len(part)
                if progress:
                    progress(count["done"], count["total"])
            return bad

        latest: dict[WarmCheck, WarmItem] = {it.check: it for it in ctx.plan if it.check is not None}
        try:
            failed = go(ctx.plan)
            if failed and net.gave_up:                    # 资源没下下来、没打成的：最后再打一遍（第二次一般就下下来了）
                redo = [WarmItem(it.battle, it.check, it.tries) for it in failed]
                count["total"] += len(redo)
                failed = go(redo)
                for it in redo:
                    if it.check is not None:
                        latest[it.check] = it
            for _ in range(1, WARM_TRIES):              # 没看到放出来的（或者这一场没打成、卡住了）：换一关再打
                again = [x for x in (self._warm_again(ctx, it) for c, it in latest.items() if not covered(c))
                         if x is not None]
                if not again:
                    break
                count["total"] += len(again)
                go(again)
                for it in again:
                    latest[it.check] = it
        except _Stopped:
            return False
        net.poll()
        for c, it in latest.items():
            if covered(c):
                report.seen.append(c.name)
            elif c in used or it.outcome is None or not it.outcome.ok:
                missing = sorted({skill for group in c.groups if not group & used.get(c, set()) for _, skill in group})
                report.missed.append(f"{c.name} {missing}")
            else:
                report.unknown.append(c.name)
        report.relic_ok = any(it.check is None and it.battle.relics and it.outcome is not None and it.outcome.ok for it in ran)
        report.stuck, report.battles = net.stuck_battles, count["total"]
        self.warm_failed = len(failed)
        if ctx.plan and self.gamedata.ex_complete() and not (failed and net.gave_up):
            marker = self._warm_marker(account)
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch(exist_ok=True)
                self.status.warm = key
            except OSError as exc:
                self._say(f"热身完成标记写入失败：{exc}")
        elif not self.gamedata.ex_complete():
            self._say("当前游戏资料快照缺少难度 5 热身数据，补齐国服数据库后会重新生成热身计划。")
        return True

    def _remember(self, key: str, d: dict[str, Any]) -> None:
        if len(self._memo) >= MEMO_MAX:
            self.resources.memo_clear(len(self._memo))
            self._memo.clear()
        self._memo[key] = d

    def _post(self, body: list[dict[str, Any]], timeout: float,
              watch: Callable[[float], None] | None = None, net: NetWatch | None = None,
              budget_watch: Callable[[float], None] | None = None, *, background: bool = False,
              deadline: float | None = None) -> list[dict[str, Any]]:
        work = self.resources.work()
        pending = list(range(len(body)))
        answers: list[dict[str, Any]] = [{} for _ in body]
        sent = 0
        err: Exception | None = None
        for i, wait in enumerate((0.0,) + RETRY_WAITS):
            if self.cancel_check is not None:
                self.cancel_check()
            if budget_watch is not None:
                budget_watch(0.0)
            if wait:                                   # 模拟程序一时没接（WinError 10060 之类）：隔一会儿再发同一批（模拟没有副作用，重发不碍事）
                if (self.status.owner and self.server is not None and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                    break                              # 程序已经不在了：不用再等，交给上面重新开
                if watch is None:
                    time.sleep(wait)
                else:
                    end = time.monotonic() + wait
                    while time.monotonic() < end:
                        if budget_watch is not None:
                            budget_watch(0.0)
                        watch(0.0)
                        time.sleep(min(0.05 if budget_watch is not None else WATCH_EVERY, max(0.0, end - time.monotonic())))
            data = json.dumps([body[j] for j in pending], ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(f"http://127.0.0.1:{self.status.port}/simulate", data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            try:
                sent += len(pending)
                size = len(pending)
                options = {}
                if work[0] is not None or work[4] is not None:
                    def dispatch(size=size):
                        if not self.resources.dispatch(work, size):
                            raise _BatchAbandoned("task_cancelled" if work[4] is not None and work[4].is_set() else "lap_sealed")
                    def returned(ok, size=size):
                        self.resources.returned(work, size, ok)
                    options = {"dispatch": dispatch, "returned": returned}
                if budget_watch is not None:
                    # 现场放弃等待由预算控制。后台连接得留出真实计算时间，避免活跃请求被反复重发。
                    socket_timeout = (max(1.0, deadline - time.time() + 1.0) if deadline is not None
                                      else WATCHED_TIMEOUT)
                    slot = self._background_reply_slot if background else self._reply_slot
                    got = _send_watched(req, watch or budget_watch, budget_watch=budget_watch,
                                        timeout=socket_timeout, slot=slot,
                                        queued=lambda seconds: self._timing("reply_queue", seconds), **options)
                else:
                    if watch is None:
                        if options:
                            dispatch()
                        ok = False
                        try:
                            got = _send(req, timeout)
                            ok = True
                        finally:
                            if options:
                                returned(ok)
                    else:
                        got = _send_watched(req, watch, **options)
                if not isinstance(got, list) or len(got) != len(pending):
                    raise SimDown("模拟程序回答的条数和请求对不上")
                for j, answer in zip(pending, got):
                    answers[j] = answer
                err = None
                if i:
                    self.retried += 1
                    self._say(f"（模拟程序刚才一时没回答，隔了 {sum(RETRY_WAITS[:i]):.0f} 秒重发，通了）")
                break
            except ValueError as e:                    # 回答不是 JSON：重发也一样
                err = e
                break
            except _ReplyTimeout as e:                 # 监控已确认服务长期无响应，旧的 HTTP 仍可能在处理
                raise SimDown(f"模拟程序没回答：{e}") from e
            except (urllib.error.URLError, OSError) as e:
                err = e
                if net is not None:
                    stuck = self._stuck_in_batch(net, body)
                    for j in stuck:
                        answers[j] = {"Success": False, "Message": STUCK_AGAIN}
                    pending = [j for j in pending if j not in stuck]
                    if not pending:
                        err = None
                        break
        if err is not None:
            e = err
            if (self.status.owner and self.server is not None and not self.server.alive()) or not port_in_use("127.0.0.1", self.status.port):
                self.status = SimStatus(OFF, f"模拟程序中途退出了：{e}")
                raise SimDown(self.status.reason) from e
            raise SimDown(f"模拟程序没回答：{e}") from e
        with self._lock:
            self.sent += sent
        return answers

    def _say(self, text: str) -> None:
        if self.log is not None:
            self.log.say(f"  {text}")


def _matches_logged_request(request: Any, logged: Any) -> bool:
    """服务端把默认字段也写进日志。核对请求里实际发送的全部字段。"""
    if isinstance(request, dict):
        return isinstance(logged, dict) and all(k in logged and _matches_logged_request(v, logged[k]) for k, v in request.items())
    if isinstance(request, list):
        return (isinstance(logged, list) and len(request) == len(logged)
                and all(_matches_logged_request(a, b) for a, b in zip(request, logged)))
    return request == logged


def _send(req: urllib.request.Request, timeout: float) -> Any:
    """发一批、等回答（连本机，不走代理）。"""
    with open_local(req, timeout=timeout) as r:
        return json.loads(r.read())


def _send_watched(req: urllib.request.Request, watch: Callable[[float], None], *,
                  budget_watch: Callable[[float], None] | None = None, timeout: float = WATCHED_TIMEOUT,
                  slot: Any = None, queued: Callable[[float], None] | None = None,
                  dispatch: Callable[[], None] | None = None,
                  returned: Callable[[bool], None] | None = None) -> Any:
    """发一批，边等边看：请求放在后台线程里等，这边每秒调用一次 watch(已经等了几秒)，它抛异常就不等了
    （那一批模拟程序还在算，算完的回答没人要，不碍事）。"""
    box: dict[str, Any] = {}
    done = threading.Event()

    def go() -> None:
        registered = False
        try:
            if dispatch is not None:
                dispatch()         # 在发送线程实际开始时登记；封局后尚未派发的一批被拒绝
            registered = True
            box["answers"] = _send(req, timeout)
        except BaseException as e:  # noqa: BLE001 —— 原样交给等的那一边
            box["error"] = e
        finally:
            if registered and returned is not None:
                returned("error" not in box)
            if slot is not None:
                slot.release()
            done.set()

    if slot is not None:
        queue_start = last = time.monotonic()
        try:
            while not slot.acquire(timeout=0.05):
                budget_watch(0.0)
                now = time.monotonic()
                if now - last >= WATCH_EVERY:
                    watch(now - queue_start)
                    last = now
        finally:
            if queued is not None:
                queued(time.monotonic() - queue_start)
    try:
        if budget_watch is not None:
            budget_watch(0.0)
        threading.Thread(target=go, name="sim-post", daemon=True).start()
    except BaseException:
        if slot is not None:
            slot.release()
        raise
    t0 = last = time.monotonic()
    while not done.wait(0.05 if budget_watch is not None else WATCH_EVERY):
        now = time.monotonic()
        if budget_watch is not None:
            budget_watch(now - t0)
        if now - last >= WATCH_EVERY:
            watch(now - t0)
            last = now
    if budget_watch is not None:
        budget_watch(time.monotonic() - t0)
    if "error" in box:
        raise box["error"]
    return box["answers"]


class _Stopped(Exception):
    """热身时点了停止。"""


class _BatchAbandoned(Exception):
    """现场到期或后台让路，迟到的回包留在该次请求线程。"""


class _ReplyTimeout(TimeoutError):
    """日志监控确认这一批长期没有回应。"""


class SimDown(Exception):
    """模拟程序不能用（没启动、退出了、没回答）。"""


class SimNet(SimDown):
    """战斗资源无法下载，当前迷宫任务可以续打。"""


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


def _discard_stale_state(state_file: Path) -> None:
    """没获取真实进程句柄，不能可靠确认旧 PID 归属；只清理失效记录，端口仍占用就另选端口。"""
    try:
        state_file.unlink(missing_ok=True)
    except OSError:
        pass


# 兼容既有测试/内部名称；不再根据 PID 和进程名关程序。
def _kill_leftover(state_file: Path, windows: bool | None = None, run: Callable[..., Any] = subprocess.run) -> None:
    _discard_stale_state(state_file)

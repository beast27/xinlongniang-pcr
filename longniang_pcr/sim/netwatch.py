"""热身时看着模拟程序自己的日志（logs/sim_server.log）新写出来的部分。

第一次用到一个角色、一个敌人，PCRCalculator 要从日服的服务器（prd-priconne-redive.akamaized.net）把它的战斗资源下下来，
下过的存在电脑上，以后不用再下。它在日志里自己会写这几句（这里只读、只数，不碰它的下载）：

  file a/xxx.unity3d downloaded from http://… in 1234ms, bytes=56789          下好了一个文件
  download attempt 1/3 failed for http://… after 2004ms, retrying in 500ms: HttpRequestException: …   一次没下成（它自己会再试）
  file a/xxx.unity3d download failed from http://… after 8024ms, …: System.Net.Http.HttpRequestException: …   试了三次都没成，放弃了

拿来做三件事：界面和运行记录上报「已经下了多少」；连着好几个文件都放弃了（中间一个都没下成）就停下来把原因说清楚；
日志很久一行新的都没有才算模拟程序卡住了（下载慢不算卡住）。

（2026-12-04 20:38 的排查包：那台电脑设了代理 127.0.0.1:12334，代理软件没开的那一段，每个文件都是「由于目标计算机积极拒绝，
无法连接」，热身每一场都失败；代理开了以后 15 分钟下了 405 个、137 MB，平均 2.3 秒一个。热身每批只等 96 秒，就这么断了。）
"""
from __future__ import annotations

from collections import deque
import json
import re
import time
from pathlib import Path
from typing import Any, Callable

GOT = re.compile(r"file (\S+) downloaded from \S+ in (\d+)ms, bytes=(\d+)")
GAVE_UP = re.compile(r"file (\S+) download failed from ")
TRY_FAILED = re.compile(r"download attempt \d+/\d+ failed for ")
STUCK = "battle stuck detected"
DOWNLOADING = re.compile(r"\b(?:downloading file|download (?:started|progress))\b", re.I)
ADDR = re.compile(r"\((\[[0-9A-Fa-f:]+\]|\d{1,3}(?:\.\d{1,3}){3}|localhost):(\d{1,5})\)")
URL = re.compile(r"\s*(?:for |from )?https?://\S+")
REFUSED = ("积极拒绝", "actively refused", "Connection refused", "(10061)")
LOCAL = ("127.", "localhost", "[::1]")
CANCELED = re.compile(r"cancel+ed|已取消", re.I)   # 「The operation was canceled.」= 等太久它自己取消了：真正的原因看前一次（2026-12-06 排查包 182357）
GIVE_UP_STREAK = 5             # 连着这么多个文件都放弃了、中间一个都没下成：再等也是白等
QUIET_LIMIT = 300.0            # 日志这么久一行新的都没有、这一批也没算完：算它卡住了（再大的文件也不会这么久不出声）
READ_MAX = 4_000_000           # 一次最多读这么多（日志写得再快，下一次接着读）


def _text(raw: bytes) -> str:
    """模拟程序按系统的代码页写：中文 Windows 上是 GBK，别处是 UTF-8。"""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def reason_of(line: str) -> str:
    """失败那一行里的原因：最后一个「Exception: 」后面那句，去掉网址，太长截短。"""
    i = line.rfind("Exception: ")
    t = line[i + len("Exception: "):] if i >= 0 else line
    return URL.sub("", t).strip()[:120]


def explain(refused: str, why: str, n: int) -> str:
    """连着 n 个文件都没下成：说给人听的原因和怎么办（开头一句最要紧，界面上那一行只放得下开头）。"""
    if refused.startswith(LOCAL):
        return (f"代理 {refused} 连不上，战斗资源下载不了。模拟程序从日服的服务器下资源走的是这台电脑设的代理 {refused}，"
                f"连着 {n} 个文件都被拒绝（{why}）：多半是加速器或梯子这类代理软件没开，或者开过又关了，Windows 的代理设置还留着。"
                "把代理软件打开，或者在 Windows「设置 → 网络和 Internet → 代理」里把代理关掉，再点一次开始（已经下好的不用再下）。")
    return (f"战斗资源连着 {n} 个文件下载失败（最后一次：{why or '没说原因'}）。模拟程序要从日服的服务器"
            "（prd-priconne-redive.akamaized.net）下资源，检查一下网络（需要的话开着代理），再点一次开始（已经下好的不用再下）。")


def explain_stall(refused: str, why: str, seconds: float) -> str:
    """一局里面（不是热身）模拟程序现下战斗资源，从第一次没下成起一直一个也没下好：说给人听的原因和怎么办
    （2026-12-06 排查包 182357：连日服的服务器第 1 次 42 秒没连上、第 2 次 120 秒被取消，工具一声不响地停在三选一上 25 分钟）。"""
    what = "模拟程序要现下第一次用到的战斗资源（热身时没用到的，比如战斗打到一半才召唤出来的单位）"
    again = "再点「接着打」接着这一局（已经下好的不用再下）。"
    if refused.startswith(LOCAL):
        return (f"代理 {refused} 连不上，战斗资源下载不了：{what}，走的是这台电脑设的代理 {refused}，{seconds:.0f} 秒一个也没下成"
                f"（{why}）。多半是加速器或梯子这类代理软件没开，或者开过又关了：把代理软件打开，"
                f"或者在 Windows「设置 → 网络和 Internet → 代理」里把代理关掉，{again}")
    return (f"连不上日服的服务器，战斗资源下载不了：{what}，从日服的服务器（prd-priconne-redive.akamaized.net）"
            f"{seconds:.0f} 秒一个也没下成（最近一次：{why or '没说原因'}）。检查一下网络（需要的话开着代理），{again}")


class NetWatch:
    def __init__(self, path: Path | str | None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.clock = clock
        self.pos = self._size()                   # 从现在的末尾开始读：以前写的不算这一次
        self.rest = b""                           # 还没写完的半行
        self.files = 0                            # 下好的文件
        self.download_ms = 0
        self.bytes = 0
        self.tries_failed = 0                     # 一次没下成（它会自己再试）
        self.gave_up = 0                          # 三次都没成、放弃了的文件
        self.streak = 0                           # 连着放弃了几个（中间一个都没下成）
        self.why = ""                             # 最近一次失败的原因
        self.cause = ""                           # 最近一次说得出原因的失败（「操作已取消」这种只是等太久了，不算）
        self.refused = ""                         # 最近一次「拒绝连接」的地址（例 127.0.0.1:12334）
        self.stuck_battles = 0                    # 模拟程序自己放弃了几场（一场算了 60 秒还没完）
        self.stuck_requests: deque[dict] = deque(maxlen=192)
        self.fail_at: float | None = None
        self.last_download: float | None = None
        self.last = clock()                       # 日志最近一次有新内容的时候

    def _size(self) -> int:
        try:
            return self.path.stat().st_size if self.path is not None else 0
        except OSError:
            return 0

    def poll(self) -> int:
        """读新写出来的部分，返回读到几行。文件变短了（模拟程序重启、换了一份新日志）就从头读新的。"""
        if self.path is None:
            return 0
        size = self._size()
        if size < self.pos:
            self.pos, self.rest = 0, b""
        if size == self.pos:
            return 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read(min(size - self.pos, READ_MAX))
        except OSError:
            return 0
        self.pos += len(chunk)
        if chunk:
            self.last = self.clock()
        lines = (self.rest + chunk).split(b"\n")
        self.rest = lines.pop()[-100_000:]
        for raw in lines:
            self._line(_text(raw).strip())
        return len(lines)

    def _line(self, line: str) -> None:
        if STUCK in line:
            self.stuck_battles += 1
            _, marker, payload = line.partition("request = ")
            if marker:
                try:
                    req = json.loads(payload)
                except ValueError:
                    return
                if isinstance(req, dict):
                    self.stuck_requests.append(req)
            return
        m = GOT.search(line)
        if m:
            self.files += 1
            self.download_ms += int(m.group(2))
            self.bytes += int(m.group(3))
            self.streak = 0
            self.fail_at, self.last_download = None, self.clock()
            self.why = self.cause = self.refused = ""
        elif GAVE_UP.search(line):
            self.gave_up += 1
            self.streak += 1
            self._failed(line)
        elif TRY_FAILED.search(line):
            self.tries_failed += 1
            self._failed(line)
        elif DOWNLOADING.search(line):
            self.last_download = self.clock()

    def _failed(self, line: str) -> None:
        self.last_download = self.clock()
        if self.fail_at is None:
            self.fail_at = self.last_download
        self.why = reason_of(line)
        if not CANCELED.search(self.why):
            self.cause = self.why
        m = ADDR.search(line)
        if m and any(w in line for w in REFUSED):
            self.refused = f"{m.group(1)}:{m.group(2)}"

    def stuck(self) -> str:
        """连着好几个文件都没下成：返回说给人听的原因；没事返回空串。"""
        return explain(self.refused, self.why, self.streak) if self.streak >= GIVE_UP_STREAK else ""

    def quiet(self) -> float:
        """日志多久没有新内容了（秒）。"""
        return self.clock() - self.last

    def summary(self) -> dict[str, Any]:
        return {"files": self.files, "mb": round(self.bytes / 1e6, 1), "tries_failed": self.tries_failed,
                "gave_up": self.gave_up, "why": self.why}

    def brief(self) -> str:
        """一句话：下了多少、失败了几次（没下过东西是空串）。"""
        if self.last_download is None:
            return ""
        out = f"下载战斗资源 {self.files} 个（{self.bytes / 1e6:.0f} MB）"
        if self.tries_failed:
            out += f"，失败重试 {self.tries_failed} 次"
        if self.cause or self.why:
            out += f"（当前失败原因：{self.cause or self.why}）"
        return out

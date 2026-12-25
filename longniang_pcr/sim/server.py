"""PCRCalculator 的模拟程序（server\\PCRCalculatorServer.exe）：找到、启动、等它能接请求、关掉。

新龙娘pcr 启动时在后台把它开起来，退出时关掉；它只监听本机 127.0.0.1。Windows 上把它放进一个「作业对象」，
新龙娘pcr 的进程不管怎么退出（包括被强行关掉），它都跟着关，不会留在后台占内存。
这里只管进程，不管请求内容。
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from longniang_pcr import paths

EXE_NAMES = ("PCRCalculatorServer.exe", "PCRCalculatorServer")
# 模拟程序日志里写着这次用的数据版本（日服角色、日服首领、国服）。有缓存时写「manifest version X loaded from cache」；
# 第一次启动、数据要现下时写的是「asset manager load cache failed for manifest version X」（接着下载）。两种都认。
# （2026-12-04：以前只认前一种，新电脑第一次装 PCRCalculator 读不出国服数据版本、找不到数据库，必失败，第二次才过。）
VERSION_LINE = re.compile(r"manifest version (\d+)")
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def open_local(req: urllib.request.Request | str, timeout: float):
    """连本机的模拟程序（127.0.0.1）：一律不走代理。电脑里设了代理（加速器、梯子）又没开代理软件的时候，
    走代理连本机也会被拒绝（2026-12-04 20:38 的排查包：那台电脑的代理 127.0.0.1:12334 没开，模拟程序下资源全被拒绝）。"""
    return _LOCAL.open(req, timeout=timeout)


@dataclass
class ServerInfo:
    folder: Path
    exe: Path
    identity: str                 # 模拟程序这一份的身份（文件大小和修改时间），版本一变缓存就作废
    cmd: list[str] | None = None  # 启动命令的前半截（不写 = 就是 exe 本身；自测时换成假的模拟程序）


def find_exe(folder: str | Path | None) -> ServerInfo | None:
    """接受服务端程序、server 目录、安装目录或只含一个版本的解压目录。"""
    if not folder:
        return None
    base = Path(folder).expanduser().resolve()
    if base.name.casefold() in ("pcrcalculatorserver.exe", "pcrcalculatorserver") and base.is_file():
        return ServerInfo(base.parent, base, _identity(base.parent, base))
    for d in (base, base / "server"):
        for name in EXE_NAMES:
            exe = d / name
            if exe.is_file():
                return ServerInfo(d, exe, _identity(d, exe))
    if base.is_dir():
        versions = [d / "server" for d in base.iterdir() if re.fullmatch(r"v?\d+\.\d+\.\d+", d.name, re.I)]
        found = [d / name for d in versions for name in EXE_NAMES if (d / name).is_file()]
        if len(found) == 1:
            exe = found[0]
            return ServerInfo(exe.parent, exe, _identity(exe.parent, exe))
    return None


def _identity(folder: Path, exe: Path) -> str:
    parts = []
    for f in (exe, folder / "PCRCalculatorServer.dll"):
        if f.is_file():
            st = f.stat()
            parts.append(f"{f.name}:{st.st_size}:{int(st.st_mtime)}")
    return "|".join(parts)


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def pick_port(host: str, wanted: int, tries: int = 50) -> int:
    for port in range(wanted, wanted + tries):
        if not port_in_use(host, port):
            return port
    raise OSError(f"{wanted} 起 {tries} 个端口都被占了")


class Server:
    """一个正在运行的模拟程序。log_file：它自己的输出写到哪。"""

    def __init__(self, info: ServerInfo, host: str, port: int, log_file: Path, version_data: dict | None = None,
                 persistent_path: str = ""):
        self.info, self.host, self.log_file = info, host, log_file
        self.port = pick_port(host, port)
        self.version_data, self.persistent_path = version_data, persistent_path
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self.ready_seconds: float | None = None
        self._job = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        env = paths.portable_env()
        if self.version_data:
            env["PCRCALC_VERSION_DATA"] = json.dumps(self.version_data, separators=(",", ":"))
        if self.persistent_path:
            env["PCRCALC_PERSISTENT_DATA_PATH"] = str(self.persistent_path)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        rotate_log(self.log_file)
        log = open(self.log_file, "w", encoding="utf-8", errors="replace")
        cmd = list(self.info.cmd or [str(self.info.exe)]) + ["--server", "--host", self.host, "--port", str(self.port)]
        flags = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW：后台运行，不弹黑框
        self.started_at = time.time()
        cwd = paths.runtime_dir() if self.info.cmd else self.info.folder
        self.proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                                     creationflags=flags)
        log.close()
        self._job = _bind_to_us(self.proc.pid)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def answers(self) -> bool:
        """端口连得上、空请求能正常回 []，才算能接请求。"""
        if not port_in_use(self.host, self.port):
            return False
        try:
            req = urllib.request.Request(self.url + "/simulate", data=b"[]", method="POST",
                                         headers={"Content-Type": "application/json"})
            with open_local(req, timeout=10) as r:
                return json.loads(r.read() or b"null") == []
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def wait_ready(self, timeout: float, tick: Callable[[float], None] | None = None) -> bool:
        """等到能接请求。中途退出了、或者超时了返回 False。tick(已经等了几秒) 给界面报进度。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.alive():
                return False
            if self.answers():
                self.ready_seconds = round(time.time() - self.started_at, 2)
                return True
            if tick:
                tick(time.time() - self.started_at)
            time.sleep(0.25)
        return False

    def stop(self) -> None:
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
        if self._job is not None and not self.alive():
            # 长期开着GUI并多次按需重启时，不能泄漏旧Windows Job句柄。
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle(self._job)
            self._job = None

    def log_tail(self, lines: int = 15) -> str:
        try:
            return "\n".join(read_log(self.log_file).splitlines()[-lines:])
        except OSError:
            return ""

    def log_reason(self) -> str:
        """它为什么起不来：日志里第一句「……失败」或者异常的那一行（堆栈的 at …… 不算）。没有就空。"""
        try:
            lines = read_log(self.log_file).splitlines()
        except OSError:
            return ""
        for ln in lines:
            t = ln.strip()
            if "manifest_" in t and "Could not find file" in t:      # 第一次启动没有缓存的那一句：正常的，接着就下载
                continue
            if t and not t.startswith(("at ", "---")) and ("执行失败" in t or "Unhandled exception" in t or "Exception:" in t):
                return t[:300]
        return ""

    def data_versions(self) -> list[str]:
        """日志里写着这次加载了哪几版数据（日服角色、日服首领、国服），按出现的先后；同一版写了几次只算一次。"""
        try:
            text = read_log(self.log_file)
        except OSError:
            return []
        out: list[str] = []
        for v in VERSION_LINE.findall(text):
            if v not in out:
                out.append(v)
        return out


def rotate_log(path: Path, keep: int = 3) -> None:
    """模拟程序每启动一次写一份新的日志，上几次的留着：sim_server.1.log 是上一次、.2 是上上次，一共留 keep 份。
    （2026-12-04：以前每次覆盖，第一次装失败、马上再点一次，第一次的日志就被冲掉了，查不到原因。）"""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return
        for i in range(keep - 1, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.stem}.{i - 1}{path.suffix}")
            if src.is_file():
                src.replace(path.with_name(f"{path.stem}.{i}{path.suffix}"))
    except OSError:
        pass


def read_log(path: Path) -> str:
    """模拟程序自己的输出。它按系统的代码页写：中文 Windows 上是 GBK，别处是 UTF-8。都不是就按 UTF-8 读、认不出的字换成问号。"""
    data = Path(path).read_bytes()
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- Windows：随本进程一起关

def _bind_to_us(pid: int):
    """把模拟程序放进一个作业对象，本进程退出时系统关掉句柄，模拟程序跟着结束。不是 Windows 或者没绑上返回 None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class IOC(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IOC), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000                # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        proc = k32.OpenProcess(0x0100 | 0x0001, False, pid)          # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not proc:
            k32.CloseHandle(job)
            return None
        try:
            if k32.AssignProcessToJobObject(job, proc):
                return job
            k32.CloseHandle(job)
            return None
        finally:
            k32.CloseHandle(proc)
    except (OSError, AttributeError, ValueError):
        return None


def memory_mb(pid: int) -> int | None:
    """模拟程序现在占多少内存（工作集，MB）。读不到返回 None。"""
    if os.name != "nt":
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
        except OSError:
            return None
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            pmc = PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if not k32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return None
            return int(pmc.WorkingSetSize // (1024 * 1024))
        finally:
            k32.CloseHandle(h)
    except (OSError, AttributeError, ValueError):
        return None

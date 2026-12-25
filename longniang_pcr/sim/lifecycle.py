"""同一运行目录中的模拟服务使用凭据。

主人只凭自己创建的 Popen 句柄关闭服务。其它 Simulator 在共享连接期间持有一个
实例专用的文件锁；进程正常关闭或异常退出，操作系统都会释放锁。开/接/释放共用门闩，
不按进程名、PID 或空端口猜测所有权。不逐场写盘。
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time
from uuid import uuid4


def valid_instance(value):
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def _lock(file) -> bool:
    file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _open(path: Path):
    file = path.open("a+b")
    file.seek(0, os.SEEK_END)
    if not file.tell():
        file.write(b"0")
        file.flush()
    return file


def directory(state_file: Path) -> Path:
    return state_file.parent / "sim-lifecycle"


@contextmanager
def gate(state_file: Path, timeout: float = 2.0, tick=None):
    folder = directory(state_file)
    folder.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    with _open(folder / "gate.lock") as file:
        while not _lock(file):
            if tick:
                tick(time.monotonic() - t0)
            if time.monotonic() - t0 >= timeout:
                raise TimeoutError("模拟服务正被其它任务管理")
            time.sleep(0.10)
        yield


class Lease:
    def __init__(self, folder: Path, instance: str):
        self.path = folder / (instance + "." + uuid4().hex + ".use")
        self.file = _open(self.path)
        if not _lock(self.file):
            self.close()
            raise OSError("不能登记共享模拟服务的使用凭据")

    def close(self):
        file, self.file = self.file, None
        if file is not None:
            file.close()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass  # 已解除的锁下次由主人清理。


def lease(state_file: Path, instance: str):
    """仅在持有 gate 的情况下登记。旧记录没有实例标记，不属于新自动释放协议。"""
    return Lease(directory(state_file), instance) if valid_instance(instance) else None


def clients_active(state_file: Path, instance: str) -> bool:
    """持有 gate 时检查。不能检查的凭据保守视为仍有人用。"""
    if not valid_instance(instance):
        return True
    try:
        with os.scandir(directory(state_file)) as entries:
            paths = [Path(x.path) for x in entries if x.name.startswith(instance + ".") and x.name.endswith(".use")]
        for p in paths:
            try:
                with p.open("r+b") as file:
                    if not _lock(file):
                        return True
            except FileNotFoundError:
                continue
            p.unlink(missing_ok=True)
        return False
    except OSError:
        return True

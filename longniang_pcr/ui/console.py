"""控制台小工具：中文输出、防误暂停、提问。"""
from __future__ import annotations

import faulthandler
import sys


def setup() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        faulthandler.enable()
    except Exception:
        pass
    try:
        from longniang_pcr.ops.device import win32

        win32.set_dpi_aware()
        win32.disable_quick_edit()
    except Exception:
        pass


def ask(prompt: str, default: str = "") -> str:
    try:
        s = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return default
    return s or default


def ask_stoppable(prompt: str, stop) -> str:
    """安全默认：EOF/回车不授权；等待 GUI/控制台输入时仍响应停止键。"""
    from queue import Empty, Queue
    from threading import Thread

    result: Queue[str] = Queue(maxsize=1)

    def read() -> None:
        try:
            result.put(ask(prompt))
        except (OSError, RuntimeError):
            result.put("")

    stop.check()
    Thread(target=read, name="final-ticket-input", daemon=True).start()
    while True:
        stop.check()
        try:
            value = result.get(timeout=.10)
        except Empty:
            continue
        stop.check()
        return value


def yes(prompt: str, default: bool = False) -> bool:
    s = ask(prompt + (" [Y/n] " if default else " [y/N] ")).lower()
    if not s:
        return default
    return s in ("y", "yes", "是", "好", "1")


def pause(text: str = "按回车继续……") -> None:
    """跑完以后等一下再关黑窗口。从图形界面启动的（LNPCR_GUI=1）不等：界面自己留着输出，这一项做完就结束。"""
    import os

    if os.environ.get("LNPCR_GUI") == "1":
        return
    try:
        input(text)
    except (EOFError, KeyboardInterrupt):
        pass


PROGRESS_MARK = "::进度:: "


def progress(**facts: object) -> None:
    """告诉图形界面现在跑到哪了（第几局、哪个区域、输赢几场……）：界面把这些显示成状态下面那排小标签。
    只在从界面启动时（LNPCR_GUI=1）才打印；这一行界面自己收走，不显示在输出里。值写 None = 把那个标签去掉。"""
    import json
    import os

    if os.environ.get("LNPCR_GUI") == "1":
        print(PROGRESS_MARK + json.dumps(facts, ensure_ascii=False), flush=True)

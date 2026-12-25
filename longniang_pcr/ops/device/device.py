"""设备层：对上只暴露“截图”和“按下 / 移动 / 抬起”。

实测后定的路线：MuMu 自带接口截图（约 10 毫秒）+ MuMu 自带接口触摸（坐标就是屏幕坐标，
事件格式和鼠标点击一致）；ADB 截图只作兜底。没有 MuMu 接口就不发触摸——`adb input` 那种
“按下和抬起同时完成”的点法特征太明显，宁可不点。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Protocol

import numpy as np

from longniang_pcr.ops.device import discover
from longniang_pcr.ops.device.nemu_ipc import NemuError, NemuIpc


UP_TRIES = 2                 # 抬手最多发几次（第一次没成功就补发）
CAPTURE_TIMEOUT = 5.0        # MuMu 接口截一张图最多等这么久
BACK_TO_MUMU_S = 60.0        # 截图退到 ADB 以后，隔这么久试一次 MuMu 接口，好了就换回来（ADB 截图慢）


class DeviceError(RuntimeError):
    pass


class DeviceLike(Protocol):
    size: tuple[int, int]

    def screenshot(self) -> np.ndarray: ...
    def down(self, x: int, y: int) -> None: ...
    def move(self, x: int, y: int) -> None: ...
    def up(self) -> None: ...


class _Quiet:
    """discover 里的函数需要一个“报告”对象；正式运行时不需要那么啰嗦。"""

    def __init__(self, log: Any | None = None):
        self.log = log
        self.data: dict[str, Any] = {}

    def _w(self, text: str) -> None:
        if self.log is not None:
            self.log.say(text)

    def say(self, text: str = "") -> None: self._w(text)
    def head(self, text: str) -> None: pass
    def info(self, text: str) -> None: pass
    def ok(self, text: str) -> None: pass
    def warn(self, text: str) -> None: self._w("  ! " + text)
    def bad(self, text: str) -> None: self._w("  × " + text)
    def put(self, key: str, value: Any) -> None: self.data[key] = value


class Device:
    def __init__(self, target: discover.Target, nemu: Any | None, grabber: discover.Grabber):
        self.target = target
        self.nemu = nemu
        self.grabber = grabber
        self.size: tuple[int, int] = (0, 0)
        self._pressed = False
        self._fail = 0
        self.last_down: Any = None                 # 最近一次按下，接口的返回值（0 = 成功）
        self.last_up: list[Any] = []               # 最近一次抬手，每次发送的返回值；发了两次说明第一次没成功、补发过
        self.up_failed = 0                         # 补发以后还是没成功的次数
        self.notes: list[str] = []                 # 截图方式换了这类要告诉你的事，运行器看完一眼就写进日志（drain_notes）
        self._cap_thread: threading.Thread | None = None   # 最近一次 MuMu 接口截图的线程（超时了还卡着就不再往里塞）
        self._adb_since: float | None = None       # 截图从什么时候起退到了 ADB（None = 没退）
        self._adb_tried = 0.0                      # 上次试着换回 MuMu 接口的时间

    # ---- 连接 ----
    @classmethod
    def open(cls, log: Any | None = None) -> "Device":
        rep = _Quiet(log)
        try:
            t = discover.find_target(rep)
        except discover.DiscoverError as e:
            raise DeviceError(str(e)) from e
        nemu = discover.open_nemu(t, rep)
        grab = discover.Grabber(t, nemu)
        if not grab.pick(rep):
            raise DeviceError("截不到模拟器的画面（MuMu 接口和 ADB 都试过了）。先跑一次“连接测试”看看哪里不对。")
        dev = cls(t, nemu, grab)
        img = dev.screenshot()
        dev.size = (img.shape[1], img.shape[0])
        return dev

    @property
    def can_touch(self) -> bool:
        return self.nemu is not None

    def describe(self) -> dict[str, Any]:
        return {"serial": self.target.serial, "index": self.target.index, "android": self.target.android,
                "size": list(self.size), "screenshot": self.grabber.name,
                "touch": "MuMu 接口" if self.can_touch else "无", "game": self.target.game}

    # ---- 截图 ----
    def owns_snapshot(self, img: np.ndarray) -> bool:
        """仅实际 MuMu 独立且只读的完整图；ADB、替代设备、复用缓冲和 ROI 都不承诺。"""
        fn = getattr(self.grabber, "_fn", None)
        return (self.grabber.name == "MuMu 接口" and getattr(fn, "__func__", None) is NemuIpc.capture
                and isinstance(img, np.ndarray) and img.base is None and img.flags.owndata
                and img.flags.c_contiguous and not img.flags.writeable)

    def screenshot(self) -> np.ndarray:
        """截一张图。MuMu 接口连着三次截不到（超过 5 秒没返回、截出来是空的）：当场换成 ADB 截图接着走；
        退到 ADB 以后每过一分钟试一次 MuMu 接口，好了就换回来。ADB 也截不到才抛 DeviceError（运行器还会等一会儿再试）。"""
        self._back_to_mumu()
        img, last = self._tries(3)
        if img is not None:
            return img
        if self.grabber.name == "MuMu 接口" and self._to_adb(last):
            img, again = self._tries(2)
            if img is not None:
                return img
            last = again or last
        raise DeviceError(f"截图失败：{type(last).__name__}: {last}")

    def drain_notes(self) -> list[str]:
        out, self.notes = self.notes, []
        return out

    def _tries(self, n: int) -> tuple[np.ndarray | None, Exception | None]:
        last: Exception | None = None
        for attempt in range(n):
            try:
                if self.grabber.name == "MuMu 接口":
                    img = self._timed(self.grabber.grab, CAPTURE_TIMEOUT)
                else:
                    img = self.grabber.grab()
                if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
                    # NemuIpc.capture 已做颜色转换和翻转，返回独立 BGR。
                    # 所有识图只读；绘制标注前照旧复制，不许写原图。
                    if (self.grabber.name == "MuMu 接口"
                            and getattr(getattr(self.grabber, "_fn", None), "__func__", None) is NemuIpc.capture
                            and img.base is None and img.flags.owndata and img.flags.c_contiguous):
                        img.setflags(write=False)
                    self._fail = 0
                    return img, None
                last = DeviceError("截图是空的")
            except Exception as e:  # noqa: BLE001
                last = e
            time.sleep(0.2 * (attempt + 1))
        self._fail += 1
        return None, last

    def _timed(self, fn: Any, timeout: float) -> Any:
        """同 call_with_timeout，但记着那个线程：上一次截图超时了、还卡在 MuMu 接口里，就不再往里塞。"""
        th = self._cap_thread
        if th is not None and th.is_alive():
            raise NemuError("上一次截图还卡在 MuMu 接口里没回来")
        box: dict[str, Any] = {}

        def run() -> None:
            try:
                box["value"] = fn()
            except BaseException as e:  # noqa: BLE001
                box["error"] = e

        th = threading.Thread(target=run, daemon=True, name="mumu-capture")
        self._cap_thread = th
        th.start()
        th.join(timeout)
        if th.is_alive():
            raise NemuError(f"调用超过 {timeout:.0f} 秒没有返回")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _to_adb(self, why: Exception | None) -> bool:
        """MuMu 接口截不到：换成 ADB 截图。"""
        self.grabber.nemu = None
        if not self.grabber.pick(None):
            return False
        self._adb_since = self._adb_tried = time.time()
        self.notes.append(f"MuMu 接口截图连着 3 次没成（{type(why).__name__}: {why}），换成 ADB 截图（{self.grabber.name}，慢一些）接着走；"
                          f"每过 {BACK_TO_MUMU_S:.0f} 秒试一次 MuMu 接口，好了就换回来。")
        return True

    def _back_to_mumu(self) -> None:
        """退到 ADB 以后，每过一分钟试一次 MuMu 接口，截得到就换回来。"""
        if self._adb_since is None or self.nemu is None or self.grabber.name == "MuMu 接口":
            return
        if time.time() - self._adb_tried < BACK_TO_MUMU_S:
            return
        self._adb_tried = time.time()
        try:
            img = self._timed(self.nemu.capture, CAPTURE_TIMEOUT)
        except Exception:  # noqa: BLE001
            return
        if isinstance(img, np.ndarray) and img.ndim == 3 and img.shape[0] > 100:
            self.grabber.nemu = self.nemu
            self.grabber.name, self.grabber._fn = "MuMu 接口", self.nemu.capture
            self.notes.append(f"MuMu 接口又能截图了（用 ADB 截了 {time.time() - self._adb_since:.0f} 秒），换回来。")
            self._adb_since = None

    # ---- 触摸 ----
    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        w, h = self.size
        return int(min(max(round(x), 1), w - 2)), int(min(max(round(y), 1), h - 2))

    def down(self, x: float, y: float) -> None:
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸。")
        xi, yi = self._clamp(x, y)
        self.last_down = self.nemu.touch_down(xi, yi)
        self._pressed = True

    def move(self, x: float, y: float) -> None:
        if self.nemu is None or not self._pressed:
            return
        xi, yi = self._clamp(x, y)
        self.nemu.touch_down(xi, yi)                      # 按住时再发一次 touch_down 就是移动（实测）

    def up(self) -> None:
        """抬手。接口说没成功（返回值不是 0，或者调用出错）就补发一次；每次发送的结果记在 last_up 里，运行器会写进日志。
        抬手没送进游戏时，游戏会把这一下当成长按（弹出角色详情、拖动名单）。"""
        codes: list[Any] = []
        if self.nemu is not None and self._pressed:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] == 0:
                    break
            if codes[-1] != 0:
                self.up_failed += 1
        self._pressed = False
        self.last_up = codes

    def release(self) -> list[Any]:
        """补一次抬手，不管工具这边记的是不是已经抬起来了。
        2026-12-08 排查包 132931：接口回的是抬手成功，游戏里按钮却一直按着——抬手没送进游戏。
        这时补一次：游戏里还按着就松开（等于把原来那一下点完）；没按着什么也不做。"""
        codes: list[Any] = []
        if self.nemu is not None:
            for _ in range(UP_TRIES):
                codes.append(self._send_up())
                if codes[-1] == 0:
                    break
        self._pressed = False
        return codes

    def _send_up(self) -> Any:
        try:
            return int(self.nemu.touch_up())
        except Exception as e:  # noqa: BLE001 —— 记下来由 up() 补发，不在这里中断
            return f"{type(e).__name__}: {e}"

    def press(self, x: float, y: float, ms: float, moves: list[tuple[float, float, float]], waiter: Any) -> float | None:
        """一整下点击：按下 → 按计划挪几下（moves：[(按下后第几毫秒, x, y)]）→ 按满 ms 毫秒抬手。
        按下到抬手这一段一直拿着 GIL（触摸函数用 PyDLL 绑的那一份、等待用 waiter.until），别的线程插不进来，抬手不会被拖晚。
        返回实际按住的毫秒数；这台电脑用不了这种办法（触摸接口没绑上 PyDLL、计时器用不了）返回 None，由调用方照原来的办法点。
        调用方负责：进来之前把线程切换间隔调大、先 flush（见 human.Human.tap）。"""
        if self.nemu is None:
            raise DeviceError("MuMu 触摸接口没连上，不发触摸。")
        if not getattr(self.nemu, "pinned", False) or waiter is None or not getattr(waiter, "ok", False):
            return None
        xi, yi = self._clamp(x, y)
        pts = [(float(t),) + self._clamp(mx, my) for t, mx, my in moves]
        down, up_codes = self.nemu.touch_down_pinned, []
        self._pressed = True
        t0 = time.perf_counter()
        try:
            self.last_down = down(xi, yi)
            t0 = time.perf_counter()
            for t, mx, my in pts:
                waiter.until(t0 + t / 1000.0)
                down(mx, my)                          # 按住时再发一次 touch_down 就是移动
            waiter.until(t0 + ms / 1000.0)
        finally:
            for _ in range(UP_TRIES):                 # 抬手：没成功就补发（同 up()）
                try:
                    up_codes.append(int(self.nemu.touch_up_pinned()))
                except Exception as e:  # noqa: BLE001
                    up_codes.append(f"{type(e).__name__}: {e}")
                if up_codes[-1] == 0:
                    break
            held = (time.perf_counter() - t0) * 1000.0
            if up_codes[-1] != 0:
                self.up_failed += 1
            self._pressed = False
            self.last_up = up_codes
        return held

    # ---- 游戏还在不在前台（闪退恢复用）：只问系统“现在最前面是哪个应用”、启动游戏，不碰游戏本身 ----
    def foreground(self) -> str | None:
        """现在在最前面的应用的包名（用 ADB 问安卓系统）。问不到返回 None。"""
        import re
        try:
            out = self.target.adb.shell("dumpsys activity activities | grep -E 'ResumedActivity'", 8.0)
        except Exception:  # noqa: BLE001
            return None
        m = re.search(r"\s([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/", out or "")
        return m.group(1) if m else None

    def launch_game(self, restart: bool = False) -> bool:
        """启动游戏（和在桌面上点一下图标一样）。restart = 先把它彻底关掉再开（卡死时用）。发出去了返回 True。"""
        pkg = self.target.game
        if not pkg:
            return False
        try:
            if restart:
                self.target.adb.shell(f"am force-stop {pkg}", 10.0)
                time.sleep(1.0)
            self.target.adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", 15.0)
            return True
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        try:
            self.up()
        finally:
            if self.nemu is not None:
                try:
                    self.nemu.disconnect()
                except Exception:  # noqa: BLE001
                    pass

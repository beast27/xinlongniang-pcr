"""界面后台里管模拟程序的那一块：窗口一打开就在后台把 PCRCalculator 的模拟程序开起来（第一次要加载数据），
准备好了先热身；迷宫整项任务结束后按所有权释放空闲服务，下一项再准备；窗口关掉时结束。跑迷宫、扫描这些功能的子程序直接接上这一个用（见 longniang_pcr/sim/simulator.py）。

「PCRCalculator 设置」可以填写已有安装路径，也可以从官方发布页下载安装。手动指定路径时由用户管理版本。
"""
from __future__ import annotations

import json
import re
import threading
import time
import traceback
from hashlib import sha256
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import config, paths
from longniang_pcr.account import manual
from longniang_pcr.account.store import Account
from longniang_pcr.sim import install
from longniang_pcr.sim.server import find_exe
from longniang_pcr.sim.simulator import OFF, PREPARING, READY, SimDown, Simulator, cache_dir, cn_time_text

ACCOUNT = "data/account.json"
IDLE = "已释放"


class _PrepareCancelled(Exception):
    pass


def _known_cn_version(value: Any) -> str:
    """国服版本是固定宽度的时间戳，按字符串就能比较先后。"""
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{12}", value) else ""


_READY_CN_LOG = re.compile(
    r"^\d{2}-\d{2} \d{2}:\d{2}:\d{2} 模拟程序准备好了：PCRCalculator [^，\n]+，"
    r"国服数据 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})，加载用了 [^\n]+ 秒。$", re.MULTILINE
)


class SimKeeper:
    def __init__(self, root: Path, note: Callable[[str], None] = print, busy: Callable[[], bool] = lambda: False,
                 cfg_loader: Callable[[], dict] = config.load, account_path: Callable[[], Path] | None = None):
        self.root, self._say, self.busy, self.cfg_loader = Path(root), note, busy, cfg_loader
        self.account_path = account_path or (lambda: self.root / ACCOUNT)
        self.sim: Simulator | None = None
        self.lock = threading.RLock()
        self.phase = "还没启动"                    # 给界面看的一句话
        self.state = OFF
        self.reason = ""
        self.missing = False                       # 还没有 PCRCalculator 的模拟程序（首次设置要下载）
        self.waited = 0.0
        self.warm = (0, 0)                         # 热身 已做 / 一共
        self.warm_net = ""                         # 热身时下载资源的进度（一句话，没下过东西是空串）
        self.warm_error = ""                       # 界面这边的热身没做完：为什么（做完了、或者跑迷宫那边热好了，就不提）
        self._warm_seen: tuple = ()                # 共用记录里热身好了没有：(状态文件和账号文件的修改时间, 端口) → 结果，一秒看好几次，不用每次都算
        self.job = ""                              # 正在做的事：start / warm / download / sync
        self.download = {"done": 0, "total": 0}
        self.update: dict[str, Any] = {}
        self.auto = "pending"                      # pending / on / ask / ""（没有新版或使用本地安装）
        self.last_error = ""
        self._stop_warm = threading.Event()
        self._closing = threading.Event()
        self._idle_requested = threading.Event()
        self._idle_thread = None
        self._idle_wait_reason = ""
        self._idle_status = None
        self._idle_catalog = None
        self._upgrade_file = self.root / "runtime" / "sim_upgrade_notice.json"
        try:
            saved = json.loads(self._upgrade_file.read_text(encoding="utf-8"))
            saved = saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            saved = {}
        self._upgrade_seen = _known_cn_version(saved.get("cn_version"))
        self._upgrade_from = _known_cn_version(saved.get("previous_cn"))
        dismissed = saved.get("dismissed") if self._upgrade_seen and self._upgrade_from else None
        self._upgrade_dismissed = {key for key in dismissed if isinstance(key, str)} if isinstance(dismissed, list) else set()
        self._upgrade_progress_cache = None
        if not (self._upgrade_from and self._upgrade_from < self._upgrade_seen):
            self._upgrade_from = ""

    def _save_upgrade_notice(self, version: str, previous: str, dismissed: set[str]) -> None:
        self._upgrade_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._upgrade_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"cn_version": version, "previous_cn": previous, "dismissed": sorted(dismissed)}), encoding="utf-8")
        tmp.replace(self._upgrade_file)

    def _previous_cn_from_log(self, current: str) -> str:
        """升级本功能时补认已发生的更新；只读已正常完成的启动记录，不把下载/热身当成切库。"""
        seen = set()
        for name in ("模拟安装.旧.log", "模拟安装.log"):
            try:
                log = (self.root / "logs" / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for stamp in _READY_CN_LOG.findall(log):
                seen.add(re.sub(r"[^0-9]", "", stamp))
        if any(version > current for version in seen):
            return ""  # 日志已有更高版本，不能把当前较旧的数据当成更新。
        return max((version for version in seen if version < current), default="")

    def _observe_cn_version(self, sim: Simulator) -> None:
        st, gd = sim.status, sim.gamedata
        version = _known_cn_version(st.cn_version)
        if not version or st.fallback_from or gd is None or gd.version != version:
            return
        with self.lock:
            if self._upgrade_seen and version <= self._upgrade_seen:
                return
            previous = self._upgrade_seen or self._previous_cn_from_log(version)
            try:
                self._save_upgrade_notice(version, previous, set())
            except OSError as e:
                self.log(f"  保存国服数据更新提醒失败：{e}")
            self._upgrade_seen, self._upgrade_from = version, previous
            self._upgrade_dismissed = set()
            self._upgrade_progress_cache = None
        if previous:
            self.note(f"  国服数据已更新：{cn_time_text(previous)} → {cn_time_text(version)}。请核对新角色及已开放的专一、专二；未开新专武可能导致黎明界用 NPC 练度。")

    def _upgrade_profile(self) -> tuple[Path, str]:
        path = self.account_path().resolve()
        root = self.root.resolve()
        identity = path.relative_to(root) if path.is_relative_to(root) else path
        return path, sha256(identity.as_posix().casefold().encode("utf-8")).hexdigest()[:24]

    def _upgrade_notice(self, sim: Simulator | None) -> dict[str, Any] | None:
        with self.lock:
            st = sim.status if sim is not None else self._idle_status
            if not self._upgrade_from or st is None or self.state not in (READY, IDLE):
                return None
            try:
                path, profile = self._upgrade_profile()
            except (OSError, ValueError):
                return None
            if profile in self._upgrade_dismissed:
                return None
            progress = None
            gd = sim.gamedata if sim is not None else self._idle_catalog
            if not st.fallback_from and gd is not None and st.cn_version == gd.version == self._upgrade_seen:
                try:
                    stamp = path.stat()
                    key = (path, stamp.st_mtime_ns, stamp.st_size, stamp.st_ino)
                    cached = self._upgrade_progress_cache
                    if cached is not None and cached[0] == key and cached[1] is gd:
                        progress = cached[2]
                    else:
                        progress = manual.upgrade_training_progress(Account.load(path), gd)
                        self._upgrade_progress_cache = key, gd, progress
                except (OSError, ValueError, KeyError, TypeError):
                    pass   # Missing/incomplete data must not hide the reminder.
            if progress == (0, 0, 0):
                return None
            return {"previous": self._upgrade_from, "version": self._upgrade_seen, "profile": profile,
                    "remaining": progress[0] if progress else None,
                    "unopened": progress[1] if progress else None, "unknown": progress[2] if progress else None}

    def dismiss_upgrade_notice(self, version: object, profile: object) -> tuple[bool, str]:
        with self.lock:
            notice = self._upgrade_notice(self.sim)
            if not notice or (version, profile) != (notice["version"], notice["profile"]):
                return False, "提醒或账号档案已变化，请重新查看。"
            dismissed = self._upgrade_dismissed | {notice["profile"]}
            try:
                self._save_upgrade_notice(self._upgrade_seen, self._upgrade_from, dismissed)
            except OSError as e:
                return False, f"提醒未能关闭：{e}"
            self._upgrade_dismissed = dismissed
            return True, ""

    def note(self, text: str) -> None:
        """说给界面听，同时记进 logs/模拟安装.log。"""
        self._say(text)
        self.log(text)

    def log(self, text: str) -> None:
        """模拟程序的启动、下载、取出、体检、热身，每一步和出错的原因记在 logs/模拟安装.log（排查「第一次装没成」这类问题；
        超过 300 KB 换一个新文件，旧的留一份）。只记不说的细节也走这里。"""
        try:
            f = self.root / "logs" / "模拟安装.log"
            f.parent.mkdir(parents=True, exist_ok=True)
            if f.is_file() and f.stat().st_size > 300_000:
                f.replace(f.with_name("模拟安装.旧.log"))
            with open(f, "a", encoding="utf-8") as out:
                out.write(time.strftime("%m-%d %H:%M:%S ") + str(text).strip() + "\n")
        except OSError:
            pass

    # ---------------------------------------------------------------- 启动、热身、关闭
    def claim(self) -> bool:
        """在Launcher启动任务前撤销上一项的空闲释放请求。与释放同锁。返回是否需按需启动。"""
        with self.lock:
            if not self.job:
                self._idle_requested.clear()
                self._idle_wait_reason = ""
            return self.state == IDLE

    def catalog(self):
        with self.lock:
            return self.sim.gamedata if self.sim is not None else self._idle_catalog

    def start_async(self, check_update: bool = True) -> bool:
        with self.lock:
            if self.job or self._closing.is_set():
                return False
            self._idle_requested.clear()
            self._stop_warm.clear()
            self.job = "start"
            if check_update:
                self.update = {}
                self.auto = "pending"
            threading.Thread(target=self._start, name="sim-start", daemon=True).start()
            if check_update:
                threading.Thread(target=self._check_update, name="sim-update", daemon=True).start()
            return True

    def _start(self) -> None:
        sim = None
        ok = False
        cancelled = False
        try:
            if self._closing.is_set() or self._idle_requested.is_set():
                raise _PrepareCancelled()
            cfg = self.cfg_loader()
            where = install.server_dir(cfg)
            if not where or find_exe(where) is None:
                self.missing = True
                self.state, self.phase = OFF, "没接模拟：还没有 PCRCalculator 的模拟程序"
                self.reason = f"找不到设定的 PCRCalculator：{where}" if where else "还没有 PCRCalculator 的模拟程序"
                return
            self.missing = False
            self.state, self.phase, self.reason = PREPARING, "模拟正在准备", ""
            sim = Simulator(cfg, None)
            t0 = time.time()

            def tick(w: float) -> None:
                self.waited = w
                if self._closing.is_set() or self._idle_requested.is_set():
                    raise _PrepareCancelled()
            ok = sim.start(tick=tick)
            self.waited = time.time() - t0
            with self.lock:
                self.sim = sim
                if self._closing.is_set() or self._idle_requested.is_set():
                    raise _PrepareCancelled()
            if not ok:
                self.state, self.phase, self.reason = OFF, "没接模拟", sim.status.reason
                self.note(f"  没接模拟：{sim.status.reason}")
                return
            self.state, self.phase = READY, "在"
            self._observe_cn_version(sim)
            cn = cn_time_text(sim.status.cn_version)
            if sim.status.fallback_from:
                cn += "（兼容回退）"
            elif sim.gamedata is None or sim.gamedata.version != sim.status.cn_version:
                cn += "（角色资料版本未核实）"
            self.note(f"  模拟程序准备好了：PCRCalculator {sim.status.version or '（版本认不出）'}，国服数据 {cn}，"
                      f"加载用了 {sim.status.ready_seconds} 秒。")
        except _PrepareCancelled:
            cancelled = True
            self.note("  已取消本次模拟准备。")
        except Exception as e:  # noqa: BLE001
            ok = False
            self.state, self.phase = OFF, "没接模拟"
            self.reason = self.last_error = f"模拟程序启动出错：{type(e).__name__}: {e}"
            self.note("  ! " + self.reason)
            try:
                (paths.logs_dir() / "模拟启动出错.log").write_text(time.strftime("%Y-%m-%d %H:%M:%S\n") + traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
        finally:
            # Before publishing READY/no-job, return exclusive disk ownership to
            # the next CLI child. This does not close the service or its lease.
            if sim is not None:
                sim.release_disk_cache()
            with self.lock:
                if cancelled or not ok:
                    if sim is not None:
                        if cancelled:
                            if sim.ready and sim.status.owner:
                                # READY之后其它进程可能已接入，不能借取消准备强关它。
                                self.sim = sim
                                self.state, self.phase = READY, "在"
                            else:
                                sim.close()
                                if self.sim is sim:
                                    self.sim = None
                        elif self.sim is not sim:
                            sim.close()
                    if cancelled and self.sim is None:
                        self.state, self.phase = IDLE, "已释放，下一次任务会自动准备"
                if self.job == "start":
                    self.job = ""
                if ok and not cancelled and not self._closing.is_set() and not self._idle_requested.is_set():
                    # start→warm 的切换同锁，等候的任务不会见到短暂的 READY 空档。
                    self._idle_status, self._idle_catalog = None, None
                    self.warm_async()
                    self.release_borrowed_when_idle()

    def release_borrowed_when_idle(self) -> None:
        # 借来的服务不是本窗口的常驻资产；没有任何本地工作时不能替其它主人永久占住租约。
        # 不对自己启动的服务改变原先「最后一项迷宫后释放」策略。
        with self.lock:
            if (self.sim is not None and getattr(self.sim.status, "owner", None) is False and self.sim.ready
                    and not self.job and not self.busy() and not self._closing.is_set()):
                self.request_idle()

    def request_idle(self, cancel_prepare=False) -> None:
        """整项迷宫任务结束（而非每局），或窗口空闲且借用了外部服务；新任务可撤销。"""
        with self.lock:
            self._idle_requested.set()
            if cancel_prepare:
                self._stop_warm.set()
            if self._idle_thread is None or not self._idle_thread.is_alive():
                self._idle_thread = threading.Thread(target=self._idle_loop, name="sim-idle-release", daemon=True)
                self._idle_thread.start()

    def _idle_loop(self) -> None:
        try:
            self._try_idle()
        finally:
            with self.lock:
                self._idle_thread = None
                if self._idle_requested.is_set() and not self._closing.is_set():
                    # 上一个线程退出的同时收到新释放请求，也能继续处理。
                    self.request_idle()

    def _try_idle(self) -> None:
        while not self._closing.is_set():
            with self.lock:
                if not self._idle_requested.is_set():
                    return
                if self.busy() or self.job:
                    pass  # 不能结算某一局时关闭仍被整项任务占用的服务。
                elif self.sim is None or (not self.sim.status.owner and not self.sim.ready):
                    # 没有实际外部连接的启动失败不是「已断开」，保留错误和原恢复入口。
                    self._idle_requested.clear()
                    return
                else:
                    sim = self.sim
                    st, gd = sim.status, sim.gamedata
                    try:
                        if st.owner:
                            released, why = sim.release_idle()
                        else:
                            # 外部服务仍归其主人。只解除自身连接/租约，否则CLI主人正常退出会一直等空闲GUI。
                            sim.stop()
                            released, why = True, "已解除本窗口对外部模拟服务的占用"
                    except Exception as exc:
                        released, why = False, f"模拟服务暂未释放：{exc}"
                    if released:
                        self.sim = None
                        self._idle_status, self._idle_catalog = st, gd
                        self._warm_seen = ()
                        self._idle_requested.clear()
                        self._idle_wait_reason = ""
                        self.state, self.reason = IDLE, ""
                        self.phase = ("已释放，下一次任务会自动准备" if st.owner
                                      else "已断开共享服务，下一次任务会自动接入或准备")
                        try:
                            sim.close()
                        except Exception as exc:
                            self.log(f"  本窗口已停止使用模拟服务，关闭本机缓存有误：{exc}")
                        self.note("  本项迷宫任务已结束，已释放本程序启动的 PCRCalculator；下一次开始时自动准备。"
                                  if st.owner else "  本窗口没有模拟任务，已解除外部模拟服务的使用凭据；下一次开始时自动接入或准备。")
                        return
                    self._idle_wait_reason = why
                    if "其它任务" not in why and "正被" not in why:
                        self._idle_requested.clear()
                        self.note("  " + why)
                        return
            # 共享客户可能尚在使用；按低频重试，期间新任务可以取消释放。
            if self._closing.wait(2.0):
                return

    def task_prepared(self) -> tuple[bool, str]:
        """在同一锁内判断按需准备是否结束；False/空文表示还在忙。"""
        with self.lock:
            if self.job:
                return False, ""
            if self.state == READY and self.sim is not None and self.sim.ready:
                return True, ""
            return False, self.reason or self.last_error or "模拟程序没有准备好"

    def account(self) -> Account | None:
        try:
            return Account.load(self.account_path())
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def warm_async(self) -> None:
        """有账号数据才热身（热身要用账号里的角色）。"""
        with self.lock:
            sim = self.sim
            if sim is None or not sim.ready or self.job or self._closing.is_set() or self._idle_requested.is_set():
                return
            acc = self.account()
            if acc is None or not acc.units:
                return
            self._stop_warm.clear()
            self.job = "warm"
            threading.Thread(target=self._warm, args=(sim, acc), name="sim-warm", daemon=True).start()

    def _warm(self, sim: Simulator, acc: Account) -> None:
        self.warm_error, self.warm_net = "", ""
        logged = [time.time(), 0]
        try:
            cfg = self.cfg_loader()
            sim.reopen_disk_cache(cfg)
            difficulty = int((cfg.get("maze") or {}).get("difficulty", 5) or 5)
            t0 = time.time()

            def prog(done: int, total: int) -> None:
                self.warm = (done, total)
                net = sim.net
                if net is not None and net.files:
                    self.warm_net = f"已下载资源 {net.files} 个（{net.bytes / 1e6:.0f} MB）"
                    if time.time() - logged[0] >= 60 and net.files != logged[1]:      # 模拟安装.log 里一分钟记一笔下载进度（排查用）
                        logged[:] = [time.time(), net.files]
                        self.log(f"  热身 {done}/{total} 场，{net.brief()}")
            ok = sim.warm_up(acc, difficulty, progress=prog, stop=lambda: self._stop_warm.is_set() or self._closing.is_set())
            if ok:
                got = f"，这一次下载了 {sim.net.files} 个资源文件（{sim.net.bytes / 1e6:.0f} MB）" if sim.net is not None and sim.net.files else ""
                self.note(f"  模拟程序热身好了（{time.time() - t0:.0f} 秒{got}）。")
                if sim.warm_report is not None and sim.warm_report.text():
                    self.note(f"  热身：{sim.warm_report.text()}")
                if sim.warm_failed:
                    self.note(f"  热身有 {sim.warm_failed} 场没有成功结果。{sim.net.why if sim.net else ''}")
        except SimDown as e:                       # 模拟程序退出了、资源连着下不成、很久没动静：原因写在界面「模拟」那一行
            self.warm_error = str(e)
            self.last_error = f"热身没做完：{e}"
            self.note("  ! " + self.last_error)
        except Exception as e:  # noqa: BLE001 —— 热身出错不影响别的：记一笔
            self.warm_error = f"{type(e).__name__}: {e}"
            self.last_error = f"热身出错：{type(e).__name__}: {e}"
            self.note("  ! " + self.last_error)
        finally:
            # All warm_up work has returned; release before observers can launch.
            sim.release_disk_cache()
            with self.lock:
                if self.job == "warm":
                    self.job = ""
                self.release_borrowed_when_idle()

    def stop(self) -> None:
        """关闭窗口：停止本次准备；若自有服务仍有其它登记客户，等待其完成再退出。"""
        self._closing.set()
        self._stop_warm.set()
        warned = False
        while True:
            with self.lock:
                sim = self.sim
                if self.job:
                    pass
                elif sim is None:
                    break
                elif sim.status.owner and sim.ready:
                    released, why = sim.release_idle()
                    if released:
                        self.sim = None
                        sim.close()
                        break
                    if "其它任务" in why or "正被" in why:
                        if not warned:
                            self.log("  窗口已关闭；其它任务仍在使用本模拟服务，等待它们结束。")
                            warned = True
                    else:
                        # 显式关闭窗口仍由 Windows Job 对象管理进程退出。
                        # 无法证明当前状态时，不额外猜测/主动杀进程。
                        self.log("  关闭时不能可靠释放模拟： " + why)
                        self.sim = None
                        break
                else:
                    self.sim = None
                    sim.close()  # 外部挂接只解除凭据
                    break
            time.sleep(0.20)
        self.state, self.phase = OFF, "已关闭"

    def restart(self) -> tuple[bool, str]:
        with self.lock:
            why = self.change_blocked()
            if why:
                return False, why
            self._idle_requested.clear()
            sim = self.sim
            if sim is not None:
                if sim.status.owner and sim.ready:
                    released, reason = sim.release_idle()
                    if not released:
                        return False, reason
                sim.close()
                self.sim = None
            self._closing.clear()
            self.last_error = self.warm_error = ""
            self.start_async()
        return True, ""

    # ---------------------------------------------------------------- 换文件夹、下载、同步
    def change_blocked(self) -> str:
        if self.busy():
            return "有功能在运行，请等它结束。"
        if self.job:
            return "模拟程序正在准备、下载或热身，请等它结束。"
        return ""

    def use_folder(self, folder: str) -> tuple[bool, str]:
        folder = folder.strip().strip('"')
        with self.lock:
            why = self.change_blocked()
            if why:
                return False, why
            try:
                info = find_exe(folder)
                if folder and info is None:
                    return False, "找不到 PCRCalculatorServer.exe。请填写安装目录、server 子目录或 exe 的完整路径。"
                local = install.import_server(info).folder.relative_to(paths.PROJECT_ROOT) if info else ""
                previous = (self.cfg_loader().get("sim") or {}).get("server_dir", "")
                config.save_patch({"sim": {"server_dir": str(local)}})
            except (OSError, ValueError, RuntimeError) as e:
                return False, f"保存模拟程序路径失败：{e}"
            ok, reason = self.restart()
            if not ok:
                try:
                    config.save_patch({"sim": {"server_dir": previous}})
                except OSError as exc:
                    reason += f"；原路径恢复失败：{exc}"
            return ok, reason

    def release(self) -> dict[str, Any]:
        """下载前给界面看的：最新版的版本、大小、来源、许可证（原文从 GitHub 取，取不到就只给链接）。"""
        try:
            rel = install.latest_release()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"查不到 PCRCalculator 的发布页：{e}"}
        return {"ok": True, "tag": rel.tag, "version": rel.version, "asset": rel.asset_name, "size_mb": round(rel.size / 1e6, 1),
                "url": rel.asset_url, "source": install.SOURCE_URL, "license_name": install.LICENSE_NAME,
                "license_url": install.LICENSE_URL.format(tag=rel.tag), "license": install.fetch_license(rel.tag)[:20000]}

    def install_latest(self, sync: bool = False) -> tuple[bool, str]:
        if self.busy():
            return False, "有功能在运行，先等它结束"
        with self.lock:
            if self._closing.is_set():
                return False, "界面正在关闭"
            if self.busy():
                return False, "有功能在运行，先等它结束"
            if self.job:
                return False, "模拟程序正在准备、下载或热身，请等它结束。"
            self._idle_requested.clear()
            if (self.cfg_loader().get("sim") or {}).get("server_dir"):
                return False, "正在使用指定的 PCRCalculator。要改用自动安装，请先清除本地路径。"
            self.job = "sync" if sync else "download"
        threading.Thread(target=self._install, name="sim-install", daemon=True).start()
        return True, ""

    def _install(self) -> None:
        was_idle = self.state == IDLE
        old_dir = install.server_dir(self.cfg_loader())
        try:
            if self._closing.is_set():
                return
            rel = install.latest_release()
            self.phase = f"正在下载 PCRCalculator {rel.version}"
            self.note(f"  下载 PCRCalculator {rel.version}：{rel.asset_url}（{rel.size / 1e6:.0f} MB）")
            lic = install.fetch_license(rel.tag)

            def prog(done: int, total: int) -> None:
                self.download = {"done": done, "total": total}
            folder = install.extracted(rel)
            if folder is not None:                        # 上次下好、取出来了（体检没过）：直接再体检，不再下载一遍
                self.note(f"  这一版上次已经下载、取出来了，直接用：{folder}")
            else:
                t0 = time.time()
                zp = install.download(rel, prog, stop=self._closing.is_set)
                self.log(f"  下载完了：{zp.stat().st_size / 1e6:.0f} MB，{time.time() - t0:.0f} 秒")
                self.phase = "正在取出模拟程序"
                folder = install.extract_server(zp, rel, lic)
                self.log(f"  取出来了：{folder}")
                try:
                    zp.unlink()
                except OSError:
                    pass
            if not install.has_rainbow(folder):              # 包里哪儿都没有：从官方仓库同一个版本里下这一个文件
                self.phase = "正在补上模拟程序要用的对照表"
                self.note("  " + install.ensure_rainbow(folder, rel.tag, prog) + "。")
            self.phase = "正在体检新版"
            self._stop_warm.set()
            with self.lock:
                if self._closing.is_set():
                    return
                sim = self.sim
                if sim is not None:
                    if sim.ready:
                        if sim.status.owner:
                            released, why = sim.release_idle()
                            if not released:
                                raise OSError(why)
                        else:
                            raise OSError("仍接在外部共享模拟程序，不自动换版")
                    sim.close()
                    self.sim = None
            cfg = self.cfg_loader()
            cfg["sim"] = dict(cfg.get("sim") or {}, server_dir=str(folder))
            test = Simulator(cfg, None)
            t0 = time.time()
            self.log("  新版启动（第一次要自己下载游戏数据，会久一点）……")
            def tick(_waited):
                if self._closing.is_set():
                    raise _PrepareCancelled()
            try:
                tick(0)
                if not test.start(tick=tick):
                    raise OSError(f"新版起不来：{test.status.reason}")
                if not test.status.owner:
                    raise OSError("其它任务先启动了模拟服务，不把共享服务当成本次新版体检")
                tick(0)
                self.log(f"  新版起来了：{time.time() - t0:.0f} 秒，数据版本 {'、'.join(test.status.data_versions) or '（没认出来）'}")
                result = install.health_check(test, rel.tag)
            finally:
                test.close()
            if self._closing.is_set():
                return
            if not result["ok"]:
                raise OSError(f"新版体检没通过：{result['message']}")
            install.set_current(rel.tag, folder)
            if (self.cfg_loader().get("sim") or {}).get("server_dir"):
                config.save_patch({"sim": {"server_dir": ""}})      # 以后用下载的这一份（你自己装的那一份不动）
            self.note(f"  PCRCalculator {rel.version} 装好了：{result['message']}。旧版留着：{old_dir or '（没有）'}")
            self.update = {}
        except Exception as e:  # noqa: BLE001 —— 下载、体检失败：继续用原来的
            self.last_error = f"{type(e).__name__}: {e}"
            self.note(f"  × 没装成：{self.last_error}。" + ("继续用原来那一份。" if old_dir else ""))
        finally:
            with self.lock:
                self.job = ""
                self.download = {"done": 0, "total": 0}
            if not self._closing.is_set() and (self.sim is None or not self.sim.ready):
                if was_idle:
                    # 自动同步的体检程序已关闭；没有新任务，别重新常驻热身。
                    self.state, self.phase = IDLE, "已释放，下一次任务会自动准备"
                    self.reason = ""
                else:
                    self.start_async()

    def auto_sync(self, wait: float = 90.0, idle_every: float = 5.0) -> str:
        """PCRCalculator 有新版本就自动同步（界面打开时，确定新龙娘pcr 自己不用更新以后调）。返回 on / ask / ""（没有新版）。
        先等「查新版」那一下回来；有新版、能自动换（见 auto_why）就等没有功能在跑、模拟程序不在启动当中，再走同步那一套
        （下载 → 体检 → 通过了才换过去，旧版留着）；不能自动换就留给页面弹窗问。"""
        t0 = time.time()
        while not self.update and time.time() - t0 < wait and not self._closing.is_set():
            time.sleep(0.5)
        u = self.update or {}
        if not u.get("newer") or self.missing:
            self.auto = ""
            return ""
        why = self.auto_why(u)
        if why:
            self.auto = "ask"
            self.log(f"  PCRCalculator 有新版本 {u.get('latest')}，不自动同步：{why}")
            return "ask"
        self.auto = "on"
        self.note(f"  PCRCalculator 有新版本 {u.get('latest')}（现在是 {u.get('have') or '？'}）：自动同步——下载、体检，通过了才换过去，旧版留着。")
        while self.busy() or self.job:
            if self._closing.is_set():
                return "on"
            time.sleep(idle_every)
        ok, msg = self.install_latest(sync=True)
        if not ok:
            self.note(f"  ! 自动同步没开始：{msg}")
        return "on"

    def auto_why(self, u: dict[str, Any]) -> str:
        """为什么这次不自动同步（空串 = 可以）。设置里关了自动更新；用的是你自己装的那一份；
        新版的许可证读不到、或者和装着的这一份旁边存的（你同意过的）不一样——同意许可证要你自己点。"""
        cfg = self.cfg_loader()
        if cfg.get("update_auto") is False:
            return "设置里关了自动更新（\"update_auto\": false）"
        if (cfg.get("sim") or {}).get("server_dir"):
            return "用的是你自己装的 PCRCalculator（设置里的「模拟程序在哪」）"
        rel = u.get("release") or {}
        tag = str(rel.get("tag") or "")
        here = Path(install.server_dir(cfg) or ".").parent / "LICENSE.txt"
        try:
            mine = here.read_text(encoding="utf-8")
        except OSError:
            return "装着的这一份旁边没有许可证原文，比不了新版的许可证变没变"
        theirs = install.fetch_license(tag) if tag else ""
        if not theirs:
            return "读不到新版的许可证"
        if " ".join(mine.split()) != " ".join(theirs.split()):
            return "新版的许可证和你同意过的那一份不一样，要你自己看过、点同意"
        return ""

    def _check_update(self) -> None:
        """每次打开界面都去 GitHub 查一次有没有新版（2026-12-02 用户定；以前是每天最多一次）。有新版就自动同步（见 auto_sync）。"""
        cfg = self.cfg_loader()
        configured = (cfg.get("sim") or {}).get("server_dir") or ""
        try:
            checked = {"local": True} if configured else install.check_update(cfg, force=True)
        except Exception as e:  # noqa: BLE001
            checked = {"error": str(e)}
        with self.lock:
            if configured == ((self.cfg_loader().get("sim") or {}).get("server_dir") or ""):
                self.update = checked
                if configured:
                    self.auto = ""

    # ---------------------------------------------------------------- 能不能开功能
    def blocked(self) -> str:
        """功能现在能不能开（2026-12-02 用户定：没有模拟程序时任何功能都不能用；热身的时候不能操作）。
        能开返回空串；不能开返回说给人听的原因。准备、下载、热身都算「还没好」。"""
        if self.job in ("download", "sync"):
            return "正在下载 PCRCalculator 的模拟程序，下完才能用"
        if self.missing:
            return "请先选择已有的 PCRCalculator，或下载安装。"
        if self.job == "start" or self.state == PREPARING:
            return "模拟程序正在准备，准备好、热完身才能用"
        if self.job == "warm":
            return "模拟程序正在热身，热完才能用"
        if self.state not in (READY, IDLE):
            return "模拟程序没接上，重新启动它才能用"
        return ""

    # ---------------------------------------------------------------- 给界面的
    def brief(self) -> dict[str, Any]:
        """每次刷新都带上的那几样：状态、一句话、国服数据时间。"""
        sim = self.sim
        st = sim.status if sim is not None else self._idle_status
        text = self.phase
        if self.job == "start" or self.state == PREPARING:
            text = f"模拟正在准备（{self.waited:.0f} 秒）"
        elif self.job == "warm":
            text = f"正在热身 {self.warm[0]}/{self.warm[1]} 场" + (f" · {self.warm_net}" if self.warm_net else "")
        elif self.job in ("download", "sync"):
            d = self.download
            text = self.phase + (f"（{d['done'] / 1e6:.0f}/{d['total'] / 1e6:.0f} MB）" if d["total"] else "")
        elif self.state == READY and st is not None:
            text = f"在：PCRCalculator {st.version or '？'}，" + self.warm_text(sim)
            if self._idle_requested.is_set() and self._idle_wait_reason:
                text += "（" + self._idle_wait_reason + "）"
        reason = self.reason
        if st is not None and st.fallback_from and self.state == READY:
            text += f" · 兼容模式：国服数据 {cn_time_text(st.cn_version)}"
            reason = f"国服数据 {cn_time_text(st.fallback_from)} 无法解析，改用本机已试算通过的旧数据；新角色或专武可能不可用。"
        return {"state": self.state, "text": text, "reason": reason, "upgrade_notice": self._upgrade_notice(sim), "job": self.job, "missing": self.missing, "auto": self.auto,
                "blocked": self.blocked(), "idle": self.state == IDLE, "waited": round(self.waited), "warm": list(self.warm),
                "checked": bool(self.update), "have": self.update.get("have", ""),
                "cn": cn_time_text(st.cn_version) if st is not None and st.cn_version else "",
                "newer": bool(self.update.get("newer")), "latest": self.update.get("latest", "")}

    def warm_text(self, sim: Simulator) -> str:
        """显示当前账号在便携资源目录里的热身状态。"""
        if int((self.cfg_loader().get("maze") or {}).get("difficulty", 5) or 5) != 5:
            return "仅为难度 5 热身"
        if self.shared_warm(sim):
            return "热身好了"
        if self.warm_error:
            return f"热身没做完（{self.warm_error[:60]}），点开始时会接着热"
        if not self.account_path().is_file():
            return "还没热身（先登记持有角色，再设置练度）"
        return "还没热身（点开始时会先热身）"

    def shared_warm(self, sim: Simulator) -> bool:
        """这个模拟程序是不是已经按现在的账号数据热身过（界面自己热的，或者跑迷宫的程序热的）。"""
        try:
            account_path = self.account_path()
            stamp = (sim.warm_dir.stat().st_mtime_ns if sim.warm_dir.is_dir() else 0,
                     account_path, account_path.stat().st_mtime_ns if account_path.is_file() else 0,
                     sim.status.program, sim.data_key())
        except OSError:
            return False
        if self._warm_seen and self._warm_seen[0] == stamp:
            return self._warm_seen[1]
        acc = self.account()
        ok = acc is not None and bool(acc.units) and sim.warm_ready(acc)
        if ok:
            self.warm_error = ""
        self._warm_seen = (stamp, ok)
        return ok

    def info(self) -> dict[str, Any]:
        cfg = self.cfg_loader()
        where = install.server_dir(cfg)
        sim = self.sim
        acc = self.account()
        mem = sim.memory_mb() if sim is not None else None
        return dict(self.brief(), folder=where, own=bool((cfg.get("sim") or {}).get("server_dir")),
                    version=install.version_of(where), installed=bool(install.current()), memory_mb=mem,
                    update=self.update, error=self.last_error, cache_dir=str(cache_dir(cfg.get("sim") or {})),
                    account={"units": len(acc.units), "source": acc.source, "updated": acc.updated, "alpha": len(acc.alpha_nodes)}
                    if acc is not None else None,
                    source=install.SOURCE_URL, license_name=install.LICENSE_NAME)

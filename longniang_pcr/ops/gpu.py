"""按需准备迷宫任务的便携 GPU 组件。"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import site
import subprocess
import sys
from tempfile import TemporaryDirectory

from longniang_pcr import paths
from longniang_pcr.ops.stop import StopFlag, Stopped
from longniang_pcr.ui.runlog import RunLog

DIRECTML = "onnxruntime-directml==1.24.4"
CUPY = "cupy-cuda12x[ctk]==14.2.0"
CHECK_DIRECTML = """
import sys
sys.path.insert(0, sys.argv[1])
import onnxruntime
if "DmlExecutionProvider" not in onnxruntime.get_available_providers():
    raise RuntimeError("ONNX Runtime 没有 DirectML 执行后端")
"""


def _run(args: list[str], stop: StopFlag) -> None:
    stop.check()
    with subprocess.Popen([sys.executable, *args], env=paths.portable_env(), stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            while proc.poll() is None:
                stop.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.kill()
        if proc.returncode:
            raise RuntimeError(f"组件准备程序退出（代码 {proc.returncode}），详情见上方输出")


def _install(runtime: Path, folder: str, package: str, title: str, log: RunLog, stop: StopFlag) -> Path:
    target = runtime / "gpu" / folder
    if target.is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    log.say(f"  正在下载并安装 {title}，首次启用可能需要几分钟。")
    with TemporaryDirectory(prefix="install-", dir=target.parent) as staging:
        prepared = Path(staging) / "packages"
        _run(["-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--only-binary=:all:",
              "--quiet", "--target", str(prepared), package], stop)
        try:
            prepared.rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return target


def _check_cuda_driver() -> None:
    driver = ctypes.WinDLL("nvcuda.dll")
    version, count = ctypes.c_int(), ctypes.c_int()
    if (driver.cuInit(0) or driver.cuDriverGetVersion(ctypes.byref(version)) or version.value < 12000
            or driver.cuDeviceGetCount(ctypes.byref(count)) or count.value < 1):
        raise RuntimeError("需要支持 CUDA 12 的 NVIDIA 显卡和驱动")


def _use_relative_nvrtc_paths(nvrtc) -> None:
    # CuPy 向 NVRTC 传 UTF-8 路径，Windows 上的 NVRTC 会按系统代码页解释。
    # 迷宫进程从项目目录启动，便携组件的相对路径是 ASCII。
    create_program, compile_program = nvrtc.createProgram, nvrtc.compileProgram

    def create(source, name, headers, include_names):
        return create_program(source, name if name.isascii() else os.path.basename(name), headers, include_names)

    def compile(program, options):
        adjusted = []
        for option in options:
            if option.startswith("-I") and not option.isascii():
                option = "-I" + Path(os.path.relpath(option[2:])).as_posix()
            adjusted.append(option)
        return compile_program(program, tuple(adjusted))

    nvrtc.createProgram, nvrtc.compileProgram = create, compile


def configure(enabled: bool, log: RunLog, stop: StopFlag) -> None:
    """每个迷宫子进程独立选择后端，两个 GPU 组件可分别回退。"""
    os.environ["LNPCR_OCR_BACKEND"] = "cpu"
    os.environ["LNPCR_SEARCH_BACKEND"] = "cpu"
    if not enabled:
        return
    runtime = paths.runtime_dir()
    if sys.platform != "win32" or not Path(sys.prefix).resolve().is_relative_to(runtime):
        log.say("  GPU 加速需要从 Windows 便携启动器运行。本次使用 CPU。")
        return

    try:
        directml = _install(runtime, "directml-1.24.4", DIRECTML, "DirectML OCR", log, stop)
        # 在子进程加载 DLL。装不上时，本进程仍会导入原有的 CPU 版 ONNX Runtime。
        _run(["-c", CHECK_DIRECTML, str(directml)], stop)
        sys.path.insert(0, str(directml))
        os.environ["LNPCR_OCR_BACKEND"] = "directml"
    except (OSError, RuntimeError) as exc:
        log.say(f"  OCR 使用 CPU（DirectML 准备失败：{exc}）。")

    try:
        _check_cuda_driver()
        cuda = _install(runtime, "cuda12-14.2.0", CUPY, "CUDA 编队搜索组件", log, stop)
        # 便携 Python 已经加载了 NumPy，优先使用原来的通用依赖。
        sys.path.append(str(cuda))
        # CUDA Pathfinder 在 site.getsitepackages() 中找分包的 DLL 和头文件。
        site.PREFIXES.append(str(cuda))
        os.environ["CUPY_CACHE_DIR"] = str(runtime / "cache" / "cupy")
        from longniang_pcr.judge import gp

        cupy, _ = gp._load_cuda()
        if not str(runtime).isascii():
            _use_relative_nvrtc_paths(cupy.cuda.compiler.nvrtc)
    except Stopped:
        raise
    except Exception as exc:  # CUDA 的二进制依赖也可能以自己的异常类型报告加载失败。
        log.say(f"  编队搜索使用 CPU（CUDA 准备失败：{exc}）。")
    else:
        os.environ["LNPCR_SEARCH_BACKEND"] = "cuda"
        gp.warm_cuda()
        log.say("  编队搜索：正在后台预热 CUDA，预热期间使用 CPU。")

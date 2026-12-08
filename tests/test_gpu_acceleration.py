import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.judge import gp
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops import gpu
from longniang_pcr.ops.stop import StopFlag


class GpuAccelerationTest(unittest.TestCase):
    def test_opt_in_survives_saved_preferences_and_maze_arguments(self):
        self.assertFalse(RunOptions.from_dict({}).gpu_acceleration)
        enabled = RunOptions(gpu_acceleration=True)
        self.assertEqual(RunOptions.from_dict(enabled.to_dict(remembered_only=True)), enabled)
        self.assertEqual(RunOptions.from_args(enabled.to_args()), (enabled, []))
        self.assertFalse(enabled.experimental_speed)

    def test_disabled_does_not_check_or_install_gpu_components(self):
        with patch.dict(os.environ, {"LNPCR_SEARCH_BACKEND": "cuda", "LNPCR_OCR_BACKEND": "directml"}), \
                patch.object(gpu.paths, "runtime_dir") as runtime:
            gpu.configure(False, Mock(), StopFlag())
            self.assertEqual(os.environ["LNPCR_SEARCH_BACKEND"], "cpu")
            self.assertEqual(os.environ["LNPCR_OCR_BACKEND"], "cpu")
        runtime.assert_not_called()

    def test_directml_works_without_cuda_driver(self):
        runtime = Path(gpu.sys.prefix).resolve()
        directml = runtime / "gpu" / "directml"
        log = Mock()
        with patch.dict(os.environ), patch.object(gpu.sys, "platform", "win32"), patch.object(gpu.sys, "path", []), \
                patch.object(gpu.paths, "runtime_dir", return_value=runtime), patch.object(gpu, "_run"), \
                patch.object(gpu, "_install", return_value=directml) as install, \
                patch.object(gpu, "_check_cuda_driver", side_effect=OSError("找不到 NVIDIA 驱动")):
            gpu.configure(True, log, StopFlag())
            self.assertEqual(os.environ["LNPCR_OCR_BACKEND"], "directml")
            self.assertEqual(os.environ["LNPCR_SEARCH_BACKEND"], "cpu")
        install.assert_called_once()
        self.assertIn("找不到 NVIDIA 驱动", log.say.call_args.args[0])

    def test_cuda_works_when_directml_cannot_load(self):
        runtime = Path(gpu.sys.prefix).resolve()
        directml, cuda = runtime / "gpu" / "directml", runtime / "gpu" / "cuda"
        with patch.dict(os.environ), patch.object(gpu.sys, "platform", "win32"), patch.object(gpu.sys, "path", []), \
                patch.object(gpu.site, "PREFIXES", []), \
                patch.object(gpu.paths, "runtime_dir", return_value=runtime), patch.object(gpu, "_check_cuda_driver"), \
                patch.object(gpu, "_run", side_effect=RuntimeError("DirectML DLL 错误")), \
                patch.object(gpu, "_install", side_effect=[directml, cuda]), \
                patch.object(gp, "warm_cuda") as warm, patch.object(gp, "_load_cuda", return_value=(Mock(), None)) as load:
            gpu.configure(True, Mock(), StopFlag())
            load.assert_called_once()
            warm.assert_called_once()
            self.assertEqual(gpu.sys.path, [str(cuda)])
            self.assertEqual(gpu.site.PREFIXES, [str(cuda)])
            self.assertEqual(os.environ["LNPCR_OCR_BACKEND"], "cpu")
            self.assertEqual(os.environ["LNPCR_SEARCH_BACKEND"], "cuda")

    def test_nvrtc_receives_relative_includes_and_an_ascii_source_name(self):
        nvrtc = Mock()
        create, compile = nvrtc.createProgram, nvrtc.compileProgram
        root = Path("工作区")
        headers = str(root / "runtime" / "include")
        gpu._use_relative_nvrtc_paths(nvrtc)
        nvrtc.createProgram("source", str(root / "kernel.cu"), (), ())
        create.assert_called_once_with("source", "kernel.cu", (), ())
        with patch.object(gpu.os.path, "relpath", return_value=str(Path("runtime") / "include")) as relpath:
            nvrtc.compileProgram(1, ("-std=c++17", "-I" + headers, "-Ialready-ascii"))
        relpath.assert_called_once_with(headers)
        compile.assert_called_once_with(1, ("-std=c++17", "-Iruntime/include", "-Ialready-ascii"))

    def test_install_failure_leaves_no_incomplete_package_and_success_is_reused(self):
        def install(args, _stop):
            Path(args[-2]).mkdir()

        with tempfile.TemporaryDirectory() as directory, patch.object(gpu, "_run") as run:
            runtime = Path(directory)
            args = (runtime, "test", "example==1", "组件", Mock(), StopFlag())
            run.side_effect = RuntimeError("下载失败")
            with self.assertRaisesRegex(RuntimeError, "下载失败"):
                gpu._install(*args)
            self.assertEqual(list((runtime / "gpu").iterdir()), [])
            run.side_effect = install
            self.assertEqual(gpu._install(*args), runtime / "gpu" / "test")
            self.assertTrue(gpu._install(*args).is_dir())
            self.assertEqual(run.call_count, 2)

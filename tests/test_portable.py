import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longniang_pcr import paths
from longniang_pcr.sim import install
from longniang_pcr.sim.server import find_exe


class PortablePathsTest(unittest.TestCase):
    def test_runtime_ignores_external_environment_and_moves_with_program(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "program"
            outside = root.parent / "outside"
            with patch.object(paths, "PROJECT_ROOT", root), patch.dict(
                    os.environ, LNPCR_RUNTIME=str(outside), TEMP=str(outside)):
                env = paths.portable_env()
                self.assertEqual(paths.runtime_dir(), root / "runtime")
                self.assertEqual(Path(env["TEMP"]), root / "runtime" / "tmp")
                self.assertFalse(outside.exists())

    def test_external_simulator_is_imported_without_writing_to_source(self):
        with TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            root = base / "program"
            external = base / "external" / "2.11.1" / "server"
            external.mkdir(parents=True)
            (external / "PCRCalculatorServer.exe").write_bytes(b"test")
            with patch.object(paths, "PROJECT_ROOT", root):
                imported = install.import_server(find_exe(external))
                self.assertTrue(imported.folder.is_relative_to(root / "runtime"))
                self.assertEqual(imported.exe.read_bytes(), b"test")
                self.assertEqual(list(external.iterdir()), [external / "PCRCalculatorServer.exe"])
                install.set_current("v2.11.1", imported.folder)
            moved = base / "moved"
            root.rename(moved)
            with patch.object(paths, "PROJECT_ROOT", moved):
                self.assertTrue(Path(install.current()["server_dir"]).is_relative_to(moved))

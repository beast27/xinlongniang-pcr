"""Storage inventory is read-only and excludes external/repeated files."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from longniang_pcr.storage import usage


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp) / "App"
        self.root.mkdir()

    def file(self, name, size=1, root=None):
        p = (root or self.root) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"a" * size)
        return p

    def test_categories_and_total_and_no_content_reads(self):
        files = [
            ("runtime/sim_cache.sqlite", 5, "result_cache"),
            ("runtime/sim_cache.sqlite.previous-wal", 6, "result_cache"),
            ("runtime/sim_cache.sqlite.migrating-journal", 7, "result_cache"),
            ("runtime/sim_cache.sqlite.lock", 2, "runtime_other"),
            ("runtime/another.sqlite", 8, "runtime_other"),
            ("runtime/pcrcalc_data/prod.db", 9, "pcrcalc_data"),
            ("data/gamedata/cn_snapshot.json", 10, "pcrcalc_data"),
            ("runtime/pcrcalc/version/server.exe", 11, "pcrcalc"),
            ("runtime/python/Lib/deps.pyd", 12, "python"),
            ("runtime/gpu/deps.pyd", 13, "python"),
            ("runtime/cache/uv/package.zip", 14, "runtime_cache"),
            ("runtime/opening-autopcr/resource", 15, "opening"),
            ("runtime/profiles/01234/data/account.json", 16, "profiles"),
            ("runtime/profiles/01234/logs/shot.png", 17, "logs"),
            ("logs/shot.png", 18, "logs"),
            ("data/learned/faces.json", 19, "learned"),
            ("data/account.json", 20, "learned"),
            ("data/train/v3/model.json", 21, "training"),
            ("data/faces.json", 22, "training"),
            ("longniang_pcr/program.py", 23, "program"),
            ("runtime/sim_cache.sqlite.unknown", 24, "runtime_other"),
            ("extra.txt", 25, "other"),
        ]
        expected = {}
        for name, size, key in files:
            self.file(name, size)
            expected[key] = expected.get(key, 0) + size
        self.file(".git", 88)
        # Content reads would fail: only metadata can produce the inventory.
        with patch.object(Path, "read_bytes", side_effect=AssertionError), patch.object(Path, "read_text", side_effect=AssertionError):
            result = usage(self.root)
        self.assertEqual(result["total_bytes"], sum(expected.values()))
        self.assertEqual({r["key"]: r["bytes"] for r in result["rows"]}, expected)
        self.assertFalse(result["incomplete"])
        self.assertEqual(result["skipped_git"], 1)
        self.assertEqual([r["key"] for r in result["rows"] if r["clearable"]], ["result_cache"])
        self.assertNotIn(str(self.root), repr(result))

    def test_hardlinks_not_double_counted_or_claimed_as_cache(self):
        cache = self.file("runtime/sim_cache.sqlite", 70)
        alias = self.root / "data" / "elsewhere.bin"
        alias.parent.mkdir()
        try:
            os.link(cache, alias)
        except OSError as exc:
            self.skipTest(str(exc))
        result = usage(self.root)
        rows = {r["key"]: r for r in result["rows"]}
        self.assertEqual(result["total_bytes"], 70)
        self.assertEqual(rows["result_cache"]["bytes"], 0)
        self.assertEqual(rows["other"]["bytes"], 70)

    def test_stat_metadata_for_alias_and_reparse(self):
        from types import SimpleNamespace
        import stat
        a = self.file("runtime/sim_cache.sqlite", 70)
        b = self.file("data/elsewhere.bin", 70)
        c = self.file("runtime/pcrcalc_data/not_counted.bin", 900).parent
        original = Path.lstat
        def lstat(p):
            s = original(p)
            if p not in (a, b, c):
                return s
            if p == c:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return SimpleNamespace(st_mode=s.st_mode, st_file_attributes=0, st_dev=5,
                                   st_ino=7, st_nlink=2, st_size=s.st_size)
        with patch.object(Path, "lstat", lstat):
            result = usage(self.root)
        rows = {r["key"]: r for r in result["rows"]}
        self.assertEqual(result["total_bytes"], 70)
        self.assertEqual(rows["result_cache"]["bytes"], 0)
        self.assertEqual(rows["other"]["bytes"], 70)
        self.assertEqual(result["skipped_links"], 1)
        self.assertTrue(result["incomplete"])

    def test_missing_and_unreadable(self):
        self.assertEqual(usage(self.root)["total_bytes"], 0)
        self.assertFalse(usage(self.root)["incomplete"])
        self.assertIn("python", usage(self.root)["missing"])
        self.assertTrue(usage(self.root / "missing")["incomplete"])
        self.file("logs/one.png", 22)
        original = os.scandir
        def scandir(p):
            if Path(p).name == "logs":
                raise PermissionError("isolated fixture")
            return original(p)
        with patch("longniang_pcr.storage.os.scandir", side_effect=scandir):
            result = usage(self.root)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["total_bytes"], 0)

    def test_links_outside_and_cycle(self):
        outside = Path(self.tmp) / "External"
        self.file("payload.bin", 700, outside)
        self.file("logs/inside.png", 12)
        try:
            (self.root / "link").symlink_to(outside, target_is_directory=True)
            (self.root / "cycle").symlink_to(self.root, target_is_directory=True)
            (self.root / "linked-file").symlink_to(outside / "payload.bin")
        except OSError as exc:
            self.skipTest(str(exc))
        result = usage(self.root)
        self.assertEqual(result["total_bytes"], 12)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["skipped_links"], 3)

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_windows_junction(self):
        outside = Path(self.tmp) / "External"
        self.file("outside.bin", 900, outside)
        junction = self.root / "runtime" / "pcrcalc_data"
        junction.parent.mkdir()
        cmd = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(outside)],
                             capture_output=True)
        if cmd.returncode:
            self.skipTest("junction unavailable")
        try:
            self.file("runtime/sim_cache.sqlite", 60)
            result = usage(self.root)
            self.assertEqual(result["total_bytes"], 60)
            self.assertEqual(result["skipped_links"], 1)
            self.assertTrue(result["incomplete"])
        finally:
            # Remove only the junction, not the target.
            os.rmdir(junction)

if __name__ == "__main__":
    unittest.main()

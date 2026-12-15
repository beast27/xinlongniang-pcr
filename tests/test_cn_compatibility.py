from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.sim import simulator as sim

OLD = "202611302102"
NEW = "202612111840"
FATAL = f"数据库读取失败: dataVersion=prod{NEW}; error=反哈希失败"


class StartupFallbackTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(sim.paths, "runtime_dir", return_value=self.root))
        self.enterContext(patch.object(sim, "cache_dir", return_value=self.root))
        self.enterContext(patch.object(sim.install, "version_of", return_value="fixture"))
        self.enterContext(patch.object(sim.install, "server_dir", return_value=self.root))
        self.info = sim.ServerInfo(self.root, self.root / "dummy", "engine-A")
        self.enterContext(patch.object(sim, "find_exe", return_value=self.info))
        self.enterContext(patch.object(sim, "_kill_leftover"))
        self.logic = sim.Simulator({}, cache_path=self.root / "cache.sqlite", server_log=self.root/"server.log")
        self.addCleanup(self.logic.close)
        self.logic._load_gamedata = Mock(side_effect=lambda cn, *_args, **_opts: SimpleNamespace(version=cn))
        self.logic._latest_snapshot = Mock(return_value=None)
        (self.root / f"prod{OLD}.db").touch()

    def record(self):
        self.logic._verified_cn_record = (self.info.identity, str(self.root.resolve()), OLD)
        self.logic._record_verified_cn()

    def server(self, *, ready=False, alive=False, log=FATAL, cn=OLD):
        server = Mock()
        server.port, server.proc.pid, server.ready_seconds = 54321, 3, 0.1
        server.wait_ready.return_value = ready
        server.alive.return_value = alive
        server.data_versions.return_value = [cn]
        server.log_file = self.root / f"log_{len(list(self.root.glob('log_*')))}"
        server.log_file.write_text(log, encoding="utf-8")
        server.log_tail.return_value = log
        server.log_reason.return_value = log
        return server

    def test_retry_once_and_keep_actual_data(self):
        self.record()
        with patch.object(sim, "Server", side_effect=[self.server(), self.server(ready=True)]) as ctor:
            self.assertTrue(self.logic.start())
            self.assertEqual(2, ctor.call_count)
            self.assertEqual(int(OLD), ctor.call_args.kwargs["version_data"]["BossVersionCN"])
        self.assertEqual((OLD, NEW), (self.logic.status.cn_version, self.logic.status.fallback_from))
        self.assertEqual(OLD, self.logic.gamedata.version)
        self.assertIsNone(self.logic._verified_cn_record)

    def test_ready_is_not_a_trial(self):
        with patch.object(sim, "Server", return_value=self.server(ready=True)):
            self.assertTrue(self.logic.start())
        self.assertFalse(self.logic._verified_cn_file.exists())
        self.assertEqual(OLD, self.logic._verified_cn_record[2])

    def test_no_retry_for_slow_start(self):
        self.record()
        with patch.object(sim, "Server", return_value=self.server(alive=True)) as ctor:
            self.assertFalse(self.logic.start())
        self.assertEqual(1, ctor.call_count)

    def test_no_retry_when_engine_changes(self):
        self.record()
        self.info.identity = "engine-B"
        with patch.object(sim, "Server", return_value=self.server()) as ctor:
            self.assertFalse(self.logic.start())
        self.assertEqual(1, ctor.call_count)

    def test_manual_version_is_not_overridden(self):
        self.record()
        self.logic.cfg["version_data"] = {"BossVersionCN": int(OLD), "useLatestProd": False}
        with patch.object(sim, "Server", return_value=self.server()) as ctor:
            self.assertFalse(self.logic.start())
        self.assertEqual(1, ctor.call_count)

    def test_refuse_mismatched_reported_version(self):
        self.record()
        with patch.object(sim, "Server", side_effect=[self.server(), self.server(ready=True, cn=NEW)]):
            self.assertFalse(self.logic.start())
        self.assertIn("不一致", self.logic.status.reason)

    def test_release_exception_chain_and_network_wrapper(self):
        wrapped = f"System.IO.InvalidDataException: 数据库 prod{NEW} 下载或反哈希失败，未发布到正式来源路径"
        decoded = wrapped + "\n ---> System.IO.InvalidDataException: 数据库反哈希事务失败"
        network = wrapped + "\n ---> System.Net.Http.HttpRequestException: 握手失败"
        self.assertEqual(NEW, sim._failed_cn(decoded))
        self.assertEqual("", sim._failed_cn(network))
        self.assertEqual("", sim._failed_cn(wrapped + "\n" + "Rainbow table not found"))
        read = f"System.IO.InvalidDataException: 数据库读取失败: dataVersion=prod{NEW}, table=unit_data"
        cause = " ---> Microsoft.Data.Sqlite.SqliteException: SQLite Error 1: 'no such table: unit_data'."
        self.assertEqual(NEW, sim._failed_cn(read + "\n" + cause))
        self.assertEqual("", sim._failed_cn(read + "; optionalSchema=true\n" + cause))

    def test_failed_fallback_leaves_last_good_record(self):
        self.record()
        old_record = self.logic._verified_cn_file.read_bytes()
        with patch.object(sim, "Server", side_effect=[self.server(), self.server()]) as ctor:
            self.assertFalse(self.logic.start())
        self.assertEqual(2, ctor.call_count)
        self.assertEqual(old_record, self.logic._verified_cn_file.read_bytes())

    def attach(self, **overrides):
        state = dict(state=sim.READY, port=54321, owner_pid=123, program=self.info.identity,
                     cn_version=OLD, data_versions=[OLD], verification_cache=str(self.root.resolve()))
        state.update(overrides)
        with patch.object(self.logic, "_read_state", return_value=state), patch.object(sim, "port_in_use", return_value=True), patch.object(sim.Server, "answers", return_value=True):
            self.assertTrue(self.logic._attach())

    def test_attached_client_can_record_after_trial(self):
        self.attach()
        self.assertFalse(self.logic._verified_cn_file.exists())
        self.assertEqual((self.info.identity, str(self.root.resolve()), OLD), self.logic._verified_cn_record)
        self.logic._record_verified_cn()  # invoked only after a fresh successful result
        self.assertEqual(OLD, self.logic._verified_cn(self.info.identity, self.root, NEW))

    def test_attached_client_requires_owner_eligibility_and_matching_data(self):
        for overrides in ({"verification_cache": ""}, {"verification_cache": str(self.root / "other")},
                          {"fallback_from": NEW}):
            self.attach(**overrides)
            self.assertIsNone(self.logic._verified_cn_record)
        self.logic._load_gamedata.side_effect = None
        self.logic._load_gamedata.return_value = SimpleNamespace(version=NEW)
        self.attach()
        self.assertIsNone(self.logic._verified_cn_record)

    def test_unrelated_and_optional_schema_excluded(self):
        self.assertEqual(NEW, sim._failed_cn(FATAL))
        for log in ("Rainbow table not found\nmanifest version " + NEW,
                    FATAL + "; optionalSchema=true",
                    f"dataVersion=prod{NEW} network download timeout",
                    FATAL + "\n" + FATAL.replace(NEW, OLD)):
            self.assertEqual("", sim._failed_cn(log))


if __name__ == "__main__":
    unittest.main()


import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import gui_sim
from longniang_pcr.account.store import Account, UnitBuild


OLD = "202611302102"
CURRENT = "202612111840"
NEXT = "202701111840"


class UpgradeNoticeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.account_path = self.root / "data" / "account.json"
        self.keeper = self.new_keeper()

    def new_keeper(self):
        keeper = gui_sim.SimKeeper(self.root, note=Mock(), cfg_loader=lambda: {}, account_path=lambda: self.account_path)
        keeper.warm_async = Mock()
        keeper.warm_text = Mock(return_value="热身好了")
        return keeper

    def start(self, cn, success=True, *, gd="matching", fallback_from="", engine="2.11.0"):
        sim = Mock()
        sim.start.return_value = success
        sim.status = SimpleNamespace(version=engine, cn_version=cn, fallback_from=fallback_from,
                                     ready_seconds=1, reason="failed")
        sim.gamedata = self.catalog(version=cn) if gd == "matching" else gd
        with patch.object(gui_sim.install, "server_dir", return_value=self.root), \
                patch.object(gui_sim, "find_exe", return_value=True), \
                patch.object(gui_sim, "Simulator", return_value=sim):
            self.keeper._start()
        return self.keeper.brief()["upgrade_notice"]

    def upgrade_path(self):
        return self.keeper._upgrade_profile()[1]

    def expected(self, previous, version):
        return dict(previous=previous, version=version, profile=self.upgrade_path(),
                    remaining=None, unopened=None, unknown=None)

    def test_new_cn_activates_with_same_engine_but_engine_only_does_not(self):
        self.assertIsNone(self.start(OLD))
        self.assertIsNone(self.start(OLD, engine="2.11.1"))
        self.assertIsNone(self.start(CURRENT, success=False))
        self.assertIsNone(self.start(CURRENT, gd=self.catalog(version=OLD)))
        expected = self.expected(OLD, CURRENT)
        self.assertEqual(self.start(CURRENT), expected)
        self.assertEqual(self.start(CURRENT, engine=""), expected)
        logs = (self.root / "logs" / "模拟安装.log").read_text(encoding="utf-8")
        self.assertEqual(logs.count("国服数据已更新"), 1)

    def test_dismiss_survives_restart_and_same_cn(self):
        self.start(OLD)
        self.start(CURRENT)
        self.keeper = self.new_keeper()
        self.assertIsNotNone(self.start(CURRENT))
        self.assertFalse(self.keeper.dismiss_upgrade_notice(OLD, self.upgrade_path())[0])
        self.assertTrue(self.keeper.dismiss_upgrade_notice(CURRENT, self.upgrade_path())[0])
        self.keeper = self.new_keeper()
        self.assertIsNone(self.start(CURRENT))
        self.assertIsNone(self.start(OLD))
        self.assertIsNone(self.start(CURRENT))
        self.assertEqual(self.start(NEXT), self.expected(CURRENT, NEXT))

    def test_unknown_and_fallback_are_neither_baseline_nor_update(self):
        self.assertIsNone(self.start(""))
        self.assertIsNone(self.start("custom"))
        self.assertIsNone(self.start(OLD, fallback_from=CURRENT))
        self.assertFalse(self.keeper._upgrade_file.exists())
        self.assertIsNone(self.start(CURRENT))

    def test_migration_recovers_completed_cn_update_from_successful_start_log(self):
        old_state = self.keeper._upgrade_file
        old_state.parent.mkdir()
        old_state.write_text('{"version":"2.11.1","previous":"2.11.0","dismissed":["' + self.upgrade_path() + '"]}',
                             encoding="utf-8")
        logs = self.root / "logs"
        logs.mkdir()
        (logs / "模拟安装.旧.log").write_text(
            "12-11 21:09:49 模拟程序准备好了：PCRCalculator 2.11.0，国服数据 2026-11-30 21:02，加载用了 18.88 秒。\n",
            encoding="utf-8",
        )
        (logs / "模拟安装.log").write_text(
            "12-16 04:38:18 模拟程序准备好了：PCRCalculator 2.11.0，国服数据 2026-12-11 18:40，加载用了 33.94 秒。\n"
            "12-16 05:31:57 下载了 202701111840，但启动失败。\n",
            encoding="utf-8",
        )
        self.keeper = self.new_keeper()
        self.assertEqual(self.start(CURRENT), self.expected(OLD, CURRENT))
        self.keeper = self.new_keeper()
        self.assertEqual(self.start(CURRENT), self.expected(OLD, CURRENT))

    def test_dismiss_write_failure_does_not_drop_notice(self):
        self.start(OLD)
        self.start(CURRENT)
        with patch.object(self.keeper, "_save_upgrade_notice", side_effect=OSError("disk")):
            self.assertFalse(self.keeper.dismiss_upgrade_notice(CURRENT, self.upgrade_path())[0])
        self.assertIsNotNone(self.keeper.brief()["upgrade_notice"])


    def write_builds(self, *builds):
        Account(units={b.unitId: b for b in builds}).save(self.account_path)

    def full_build(self, uid=1, *, ue1=250, ue2=5):
        return UnitBuild(uid, 300, 6, 30, [5] * 6, [300] * 4, 12, ue1, ue2)

    def catalog(self, *, peer=False, version=CURRENT):
        units = {1: SimpleNamespace(playable=True, six=True, ue1=True, ue2=True)}
        if peer:
            units[2] = SimpleNamespace(playable=True, six=True, ue1=True, ue2=True)
        return SimpleNamespace(version=version, units=units,
                               training_limits=dict(level=300, uniqueEqLv=250, uniqueEq2Lv=5),
                               unit_training={k: SimpleNamespace(rank=30, gear=(5,) * 6) for k in units})

    def test_newly_opened_ue_and_updated_saved_roster(self):
        self.start(OLD)
        gd = self.catalog(peer=True)
        self.write_builds(self.full_build(ue1=0, ue2=0))
        notice = self.start(CURRENT, gd=gd)
        self.assertEqual((notice["remaining"], notice["unopened"]), (1, 1))
        self.write_builds(self.full_build(ue2=0))
        notice = self.keeper.brief()["upgrade_notice"]
        self.assertEqual((notice["remaining"], notice["unopened"]), (1, 0))
        self.write_builds(self.full_build())
        # UID 2 exists in the catalog, not the owned roster, so it does not block.
        self.assertIsNone(self.keeper.brief()["upgrade_notice"])

    def test_level_cap_increase_stays_visible_after_editing_ue_and_adding_another_unit(self):
        self.start(OLD)
        gd = self.catalog(peer=True)
        old_level = self.full_build()
        old_level.level = 297
        self.write_builds(old_level, self.full_build(2))
        notice = self.start(CURRENT, gd=gd)
        self.assertEqual((notice["remaining"], notice["unopened"]), (1, 0))
        self.write_builds(self.full_build(), self.full_build(2))
        self.assertIsNone(self.keeper.brief()["upgrade_notice"])

    def test_unknown_or_fallback_does_not_claim_complete(self):
        self.start(OLD)
        self.write_builds(self.full_build(), self.full_build(2))
        notice = self.start(CURRENT, gd=self.catalog())
        self.assertEqual(notice["unknown"], 1)
        self.write_builds(self.full_build())
        self.assertIsNone(self.start(CURRENT, gd=self.catalog(version=OLD))["remaining"])
        self.assertIsNone(self.start(OLD, gd=self.catalog(version=OLD), fallback_from=CURRENT)["remaining"])

    def test_dismissal_only_affects_selected_profile(self):
        self.start(OLD)
        first = self.start(CURRENT)["profile"]
        original = self.account_path
        self.account_path = self.root / "runtime" / "profiles" / "other" / "account.json"
        self.assertFalse(self.keeper.dismiss_upgrade_notice(CURRENT, first)[0])
        self.assertTrue(self.keeper.dismiss_upgrade_notice(CURRENT, self.upgrade_path())[0])
        self.assertIsNone(self.start(CURRENT))
        self.account_path = original
        self.assertEqual(self.keeper.brief()["upgrade_notice"]["profile"], first)

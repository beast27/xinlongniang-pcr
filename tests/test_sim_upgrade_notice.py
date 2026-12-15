
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import gui_sim
from longniang_pcr.account.store import Account, UnitBuild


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

    def start(self, version, success=True, *, gd=None, fallback_from=''):
        sim = Mock()
        sim.start.return_value = success
        sim.status = SimpleNamespace(version=version, cn_version="202612111840", fallback_from=fallback_from,
                                     ready_seconds=1, reason="failed")
        sim.gamedata = gd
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

    def test_only_ready_higher_version_creates_notice(self):
        self.assertIsNone(self.start("2.11.0"))
        self.assertIsNone(self.start("2.11.1", success=False))
        expected = self.expected("2.11.0", "2.11.1")
        self.assertEqual(self.start("2.11.1"), expected)
        self.assertEqual(self.start("2.11.1"), expected)
        logs = (self.root / "logs" / "模拟安装.log").read_text(encoding="utf-8")
        self.assertEqual(logs.count("PCRCalculator 已更新"), 1)

    def test_dismiss_survives_restart_and_same_version(self):
        self.start("2.11.0")
        self.start("2.11.1")
        self.keeper = self.new_keeper()
        self.assertIsNotNone(self.start("2.11.1"))
        self.assertFalse(self.keeper.dismiss_upgrade_notice("2.11.0", self.upgrade_path())[0])
        self.assertTrue(self.keeper.dismiss_upgrade_notice("2.11.1", self.upgrade_path())[0])
        self.keeper = self.new_keeper()
        self.assertIsNone(self.start("2.11.1"))
        self.assertIsNone(self.start("2.11.0"))
        self.assertIsNone(self.start("2.11.1"))
        self.assertEqual(self.start("2.12.0"), self.expected("2.11.1", "2.12.0"))

    def test_unknown_is_neither_baseline_nor_update(self):
        self.assertIsNone(self.start(""))
        self.assertIsNone(self.start("custom"))
        self.assertIsNone(self.start("2.11.1"))
        self.assertIsNone(self.start("v2.11.1"))

    def test_installed_hint_when_no_baseline(self):
        self.keeper._installed_previous = "2.11.0"
        self.assertEqual(self.start("2.11.1"), self.expected("2.11.0", "2.11.1"))

    def test_dismiss_write_failure_does_not_drop_notice(self):
        self.start("2.11.0")
        self.start("2.11.1")
        with patch.object(self.keeper, "_save_upgrade_notice", side_effect=OSError("disk")):
            self.assertFalse(self.keeper.dismiss_upgrade_notice("2.11.1", self.upgrade_path())[0])
        self.assertIsNotNone(self.keeper.brief()["upgrade_notice"])


    def write_builds(self, *builds):
        Account(units={b.unitId: b for b in builds}).save(self.account_path)

    def full_build(self, uid=1, *, ue1=250, ue2=5):
        return UnitBuild(uid, 300, 6, 30, [5] * 6, [300] * 4, 12, ue1, ue2)

    def catalog(self, *, peer=False, stale=False):
        units = {1: SimpleNamespace(playable=True, six=True, ue1=True, ue2=True)}
        if peer:
            units[2] = SimpleNamespace(playable=True, six=True, ue1=True, ue2=True)
        return SimpleNamespace(version="202611302102" if stale else "202612111840", units=units,
                               training_limits=dict(level=300, uniqueEqLv=250, uniqueEq2Lv=5),
                               unit_training={k: SimpleNamespace(rank=30, gear=(5,) * 6) for k in units})

    def test_newly_opened_ue_and_updated_saved_roster(self):
        self.start("2.11.0")
        gd = self.catalog(peer=True)
        self.write_builds(self.full_build(ue1=0, ue2=0))
        notice = self.start("2.11.1", gd=gd)
        self.assertEqual((notice["remaining"], notice["unopened"]), (1, 1))
        self.write_builds(self.full_build(ue2=0))
        notice = self.keeper.brief()["upgrade_notice"]
        self.assertEqual((notice["remaining"], notice["unopened"]), (1, 0))
        self.write_builds(self.full_build())
        # UID 2 exists in the catalog, not the owned roster, so it does not block.
        self.assertIsNone(self.keeper.brief()["upgrade_notice"])

    def test_unknown_or_fallback_does_not_claim_complete(self):
        self.start("2.11.0")
        self.write_builds(self.full_build(), self.full_build(2))
        notice = self.start("2.11.1", gd=self.catalog())
        self.assertEqual(notice["unknown"], 1)
        self.write_builds(self.full_build())
        self.assertIsNone(self.start("2.11.1", gd=self.catalog(stale=True))["remaining"])
        self.assertIsNone(self.start("2.11.1", gd=self.catalog(), fallback_from="202612121840")["remaining"])

    def test_dismissal_only_affects_selected_profile(self):
        self.start("2.11.0")
        first = self.start("2.11.1")["profile"]
        original = self.account_path
        self.account_path = self.root / "runtime" / "profiles" / "other" / "account.json"
        self.assertFalse(self.keeper.dismiss_upgrade_notice("2.11.1", first)[0])
        self.assertTrue(self.keeper.dismiss_upgrade_notice("2.11.1", self.upgrade_path())[0])
        self.assertIsNone(self.start("2.11.1"))
        self.account_path = original
        self.assertEqual(self.keeper.brief()["upgrade_notice"]["profile"], first)

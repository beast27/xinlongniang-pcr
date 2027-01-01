"""Replay the two observed manifest orders without starting PCRCalculator."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.sim import gamedata as gd, request as R, simulator as S
from longniang_pcr.sim.server import Server


FIRST = ["10067700", "10067000", "202612302145"]
SECOND = ["10067000", "10067700", "202612302145"]
CANONICAL = ",".join(FIRST)


class SimCacheVersionKeyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(S.paths, "runtime_dir", return_value=self.root))
        self.enterContext(patch.object(S, "cache_dir", return_value=self.root / "resources"))
        units = {uid: UnitBuild(uid, 100, 5, 20, [0] * 6, [100] * 4)
                 for uid in (100101, 100201, 100301)}
        self.account = Account(units=units)
        self.battle = R.Battle(770110101, 5, tuple(units), tuple(units), (), 5000, 666)

    def open_sim(self, versions):
        log = self.root / "start.log"
        log.write_text("LoadAsync start\n" + "".join(
            f"manifest version {v} loaded from cache\n" for v in versions), encoding="utf8")
        server = Server.__new__(Server)
        server.log_file = log
        actual = server.data_versions()
        self.assertEqual(actual, versions)
        sim = S.Simulator({}, cache_path=self.root / "cache.sqlite", server_log=log)
        self.addCleanup(sim.close)
        sim.status = S.SimStatus(S.READY, "", port=11111, program="fixture-engine", data_versions=actual)
        sim.server = Mock(log_file=log)
        enemy = gd.Enemy(2001, "enemy", 2000, 10000)
        q = gd.Quest(self.battle.quest, "normal", 1, 111, (enemy,), 511)
        sim.gamedata = gd.GameData("fixture", quests={q.id: q})
        sim.begin_lap_resources()
        return sim

    def test_real_startup_orders_reuse_legacy_canonical_cache_and_warm_marker(self):
        first = self.open_sim(FIRST)
        # This is the exact pre-fix format, using the first real startup order.
        with patch.object(first, "data_key", return_value=",".join(FIRST)):
            legacy = first.key(self.battle, self.account, False)
            legacy_warm = first._warm_marker(self.account)
        self.assertEqual(first.data_key(), CANONICAL)
        self.assertEqual(first.key(self.battle, self.account, False), legacy)
        self.assertEqual(first._warm_marker(self.account), legacy_warm)
        expected = R.Outcome(True, result=R.RESULT_WIN, frames=600)
        first.cache.put_many({legacy: expected.to_dict()})

        # Keep a real kind of old noncanonical entry. The fix must not delete
        # or rehash old data, nor add permanent fallback queries on every miss.
        other = replace(self.battle, seed=667)
        with patch.object(first, "data_key", return_value=",".join(SECOND)):
            unordered = first.key(other, self.account, False)
        first.cache.put_many({unordered: expected.to_dict()})
        first.release_disk_cache()

        second = self.open_sim(SECOND)
        self.assertEqual(second.status.data_versions, SECOND)  # raw evidence unchanged
        self.assertEqual(second.data_key(), CANONICAL)
        self.assertEqual(second.key(self.battle, self.account, False), legacy)
        self.assertEqual(second._warm_marker(self.account), legacy_warm)
        self.assertEqual(second.cache.count(), 2)
        self.assertIn(unordered, second.cache.get_many([unordered]))
        self.assertNotEqual(second.key(other, self.account, False), unordered)
        with patch.object(second, "_post") as send:
            result = second.run([self.battle], self.account)
        send.assert_not_called()
        self.assertEqual(result[0], expected)
        self.assertEqual(second.resources.summary()["tasks"][0]["sqlite_hits"], 1)
        self.assertEqual(second.cache.count(), 2)

    def test_actual_version_changes_remain_distinct(self):
        first = self.open_sim(FIRST)
        key = first.key(self.battle, self.account, False)
        warm = first.warm_key(self.account)
        first.cache.put_many({key: R.Outcome(True, result=R.RESULT_WIN, frames=600).to_dict()})
        first.release_disk_cache()

        # The user had a previous CN snapshot, and the two JP manifests are
        # independent inputs. Neither changing a version nor dropping one may
        # reuse the old simulation record.
        for versions in (["10067700", "10067000", "202612111840"],
                         ["10067701", "10067000", "202612302145"],
                         ["10067700", "202612302145"]):
            with self.subTest(versions=versions):
                changed = self.open_sim(versions)
                try:
                    self.assertNotEqual(changed.key(self.battle, self.account, False), key)
                    self.assertNotEqual(changed.warm_key(self.account), warm)
                    with patch.object(changed, "_post", return_value=[
                            {"Success": True, "Result": 0, "BattleFrames": 900}]) as send:
                        actual = changed.run([self.battle], self.account)
                    send.assert_called_once()
                    self.assertEqual(actual[0].frames, 900)
                    self.assertEqual(changed.resources.summary()["tasks"][0]["sqlite_hits"], 0)
                finally:
                    changed.release_disk_cache()

    def test_non_version_cache_conditions_are_unchanged(self):
        sim = self.open_sim(SECOND)
        key = sim.key(self.battle, self.account, False)
        for battle in (replace(self.battle, seed=667), replace(self.battle, coins=2000),
                       replace(self.battle, borrowed=(100101,)),
                       replace(self.battle, relics=(40001,))):
            self.assertNotEqual(sim.key(battle, self.account, False), key)
        self.assertNotEqual(sim.key(self.battle, self.account, True), key)
        self.assertNotEqual(sim.key(self.battle, self.account, False, skills=True), key)
        sim.status.program = "new-engine"
        self.assertNotEqual(sim.key(self.battle, self.account, False), key)


if __name__ == "__main__":
    unittest.main()

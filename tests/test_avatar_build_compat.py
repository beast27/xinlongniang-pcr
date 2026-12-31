"""Offline compatibility regression: real newly released CN IDs and archived face data."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from longniang_pcr.account.store import Account, UnitBuild
from longniang_pcr.judge.judge import Judge
from longniang_pcr.maze.state import RunState
from longniang_pcr.ops.faces import FaceBook
from longniang_pcr.sim.gamedata import Enemy, GameData, NpcBuild, Quest
from longniang_pcr.sim.request import build, unit_build

SEED = Path(__file__).resolve().parents[1] / "data" / "faces.json"
MISORA, YUI, SHIZURU, KOKKORO = 136301, 136401, 136501, 137601

class AvatarCompatibility(unittest.TestCase):
    def test_merge_and_limit_actual_shipped_data(self):
        shipped = FaceBook(seed=SEED)
        self.assertEqual(len(shipped.known()), 355)
        self.assertTrue(all(shipped.faces[u]["icon"] for u in (MISORA, YUI, SHIZURU, KOKKORO)))
        with tempfile.TemporaryDirectory() as root:
            learned = Path(root) / "faces.json"
            book = FaceBook(learned)
            sample = shipped.faces[MISORA]["icon"][0]
            book.learn(MISORA, sample)
            book.save()
            before = learned.read_bytes()
            merged = FaceBook(learned, SEED)
            self.assertEqual(merged.faces[MISORA]["seen"][0].shape, sample.shape)
            self.assertTrue(np.allclose(merged.faces[MISORA]["seen"][0], book.faces[MISORA]["seen"][0], atol=.002))
            self.assertEqual(learned.read_bytes(), before)
            self.assertTrue(merged.faces[SHIZURU]["icon"])
            self.assertEqual(merged.identify(sample, min_gap=0.0)[0], MISORA)
            self.assertIsNone(merged.identify(sample, min_gap=1.1)[0])
            merged.limit([YUI, SHIZURU, KOKKORO])
            self.assertNotIn(MISORA, merged.known())
            self.assertIsNone(merged.identify(sample, min_gap=0.0)[0])
            self.assertIsNone(merged.best(sample)[0])  # review suggestion must not bypass hidden
            self.assertTrue(merged.conflicts(YUI, sample))
            merged.limit([MISORA, YUI, SHIZURU, KOKKORO])
            self.assertEqual(merged.identify(sample, min_gap=0.0)[0], MISORA)

    def test_recognized_without_build_kept_as_identity(self):
        # 202611302102 pattern: Misora's ID/name present, no NPC build, account doesn't own her.
        # Yui stands in for a known build. No game interaction or simulated outcomes.
        account = Account(units={})
        q = 770331601
        gd = GameData("202611302102", quests={q: Quest(q, "boss", 3, 1, (Enemy(1, "巨型魔像", 1, 120000000),))}, npc={YUI: NpcBuild(350, 5, 37, (1,1,1,1,1,1), 30, 0)})
        sim = SimpleNamespace(ready=True)
        j = Judge(sim, account, {}, Mock())
        j.gd = gd
        j.units = {MISORA:"美空（圣诞节）", YUI:"优衣（圣诞节）"}
        state = RunState(roster=[MISORA, YUI])
        with self.assertRaises(KeyError):
            unit_build(account, gd, MISORA)
        sit = j.situation(state)
        self.assertEqual(state.roster, [MISORA, YUI])
        self.assertEqual(sit.roster, (YUI,))
        self.assertEqual(set(sit.battle(1, (YUI,), 1).owned), {MISORA, YUI})
        req = build(sit.battle(q, (YUI,), 1), account, gd)
        self.assertEqual(set(req["LabyrinthOwnedUnitIds"]), {MISORA, YUI})
        self.assertEqual(len(req["PlayerList"]), 1)
        self.assertFalse(sit.fast_trusted)
        self.assertEqual(set(sit.plus_relic(11).owned), {MISORA, YUI})
        self.assertEqual(set(sit.plus_units([KOKKORO]).owned), {MISORA, YUI, KOKKORO})
        state.roster.clear()
        self.assertEqual(j.pick_unit(state, [MISORA, YUI, None]).index, 1)
        account.units[MISORA] = UnitBuild(MISORA, 350, 5, 37, [0]*6, [100]*4)
        self.assertTrue(j.can_simulate(MISORA))
        self.assertFalse(j.can_simulate(MISORA, [MISORA]))
        from longniang_pcr.judge.search import Situation
        with self.assertRaises(KeyError):
            build(Situation.of([MISORA], [], 5000, 5, [MISORA]).battle(q, (MISORA,), 1), account, gd)
        self.assertEqual(j.situation(RunState(roster=[MISORA])).roster, (MISORA,))
        gd.npc[MISORA] = gd.npc[YUI]
        self.assertTrue(j.can_simulate(MISORA, [MISORA]))
        self.assertEqual(j.situation(RunState(roster=[MISORA])).roster, (MISORA,))

if __name__ == "__main__":
    unittest.main()

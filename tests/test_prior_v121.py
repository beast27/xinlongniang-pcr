"""Published incremental training data must merge without replacing old scores or availability."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from longniang_pcr.judge.prior import Priors

class PriorV121(unittest.TestCase):
    def test_published_data_merges_with_previous_training(self):
        root = Path(__file__).resolve().parents[1]
        base = root/"data/train/v3"
        priors = Priors.load(root, SimpleNamespace(quests={}), 5)
        expected_new = {"136301","136501","137601"}
        for grade, table, count in (("低练度",priors.low,600),("满练",priors.full,1440)):
            folder=base/("单人分_"+grade)
            old=json.loads((folder/"训练数据.json").read_text(encoding="utf-8"))["targets"]
            extra=json.loads((folder/"补学.json").read_text(encoding="utf-8"))
            self.assertEqual(set(old),set(extra["targets"]))
            self.assertEqual(len(old),60)
            self.assertEqual(sum(len(t["z"]) for t in extra["targets"].values()),count)
            for q,t in old.items():
                updated=extra["targets"][q]["z"]
                self.assertTrue(expected_new <= set(updated))
                want={int(u):float(v) for u,v in {**t["z"],**updated}.items()}
                self.assertEqual(table[int(q)],want)
        # Loading the published increments must not change separate strong-team priors.
        prior=json.loads((base/"先验.json").read_text(encoding="utf-8"))
        self.assertEqual(priors.elite_z,{int(q):{int(u):float(v) for u,v in z.items()} for q,z in prior["elite"].items()})

if __name__=="__main__":
    unittest.main()

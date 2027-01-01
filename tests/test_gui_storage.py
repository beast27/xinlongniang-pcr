"""Exercise the regular Launcher + token-gated HTTP endpoints on isolated fixtures."""
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from tools import gui
import gui_storage
from longniang_pcr import paths
from longniang_pcr.sim.cache import ResultCache


class StorageGuiTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(paths, "PROJECT_ROOT", self.root))
        self.rt = self.root / "runtime"
        self.rt.mkdir()
        self.settings = self.root / "config" / "settings.json"
        self.settings.parent.mkdir()
        self.settings.write_text('{"logs":{"keep_laps":9},"extra":"keep"}', encoding="utf-8")
        self.launcher = gui.Launcher(self.root, prefs_path=self.rt / "prefs.json")
        self.srv = gui.Server(self.launcher)
        thread = threading.Thread(target=self.srv.httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.srv.httpd.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.srv.httpd.shutdown)

    def api(self, path="", body=None, *, token=None):
        url = f"http://127.0.0.1:{self.srv.port}/api/storage{path}?t={self.srv.token if token is None else token}"
        req = Request(url, data=None if body is None else json.dumps(body).encode("utf-8"),
                      method="GET" if body is None else "POST")
        with urlopen(req, timeout=3) as response:
            return json.load(response)

    def scanned(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            got = self.api()
            if not got["scanning"]:
                return got
            time.sleep(.02)
        self.fail("storage refresh did not finish")

    def test_default_persistent_shared_setting_and_validation(self):
        self.assertEqual(self.api()["limit_mib"], 2048)
        self.assertEqual(self.api()["generation_mib"], 680)
        self.assertTrue(self.api("/limit", {"mib": 1024})["ok"])
        self.assertEqual(self.api()["limit_mib"], 1024)
        clone = gui.Launcher(self.root, prefs_path=self.rt / "prefs2.json")
        self.assertEqual(clone.storage.status()["limit_mib"], 1024)
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")),
                         {"logs":{"keep_laps":9},"extra":"keep","sim_cache_limit_mib":1024})
        for bad in (True, False, None, "2048", 255, 16385, 512.5):
            self.assertFalse(self.api("/limit", {"mib": bad})["ok"], bad)
        self.assertEqual(self.api()["limit_mib"], 1024)
        with patch.object(self.launcher, "running", return_value=True):
            self.assertTrue(self.api()["busy"])
            self.assertFalse(self.api("/limit", {"mib":2048})["ok"])
        self.settings.write_text("{broken", encoding="utf-8")
        self.assertFalse(self.api("/limit", {"mib":2048})["ok"])
        self.assertEqual(self.settings.read_text(encoding="utf-8"),"{broken")

    def test_clear_requires_confirmation_and_does_not_touch_current_work(self):
        cache_path=self.rt/"sim_cache.sqlite"
        c=ResultCache(cache_path, generation_bytes=64*1024)
        self.addCleanup(c.close)
        for i in range(35):
            c.put_many({str(i):{"data":"x"*4300}})
        self.assertTrue(c.previous.exists())
        other = [self.rt/"pcrcalc_data"/"prod.db",self.root/"data"/"learned"/"faces.json",
                 self.root/"data"/"account.json",self.root/"logs"/"laps"/"x.png"]
        for f in other:
            f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(b"keep")
        for need in (None, False, "true", 1):
            self.assertFalse(self.api("/clear",{"confirm":need})["ok"])
        with self.assertRaises(HTTPError) as exc:
            self.api("/clear", {"confirm": True},token="wrong")
        self.assertEqual(exc.exception.code,403)
        with patch.object(self.launcher,"running",return_value=True):
            self.assertFalse(self.api("/clear",{"confirm":True})["ok"])
        self.assertFalse(self.api("/clear",{"confirm":True})["ok"]) # another owner, task not in Launcher
        self.assertEqual(c.get_many(["34"])["34"]["data"],"x"*4300)
        self.scanned()
        c.close()
        res=self.api("/clear",{"confirm":True})
        self.assertTrue(res["ok"],res)
        self.assertGreater(res["freed_bytes"],0)
        self.assertFalse(cache_path.exists())
        self.assertFalse(c.previous.exists())
        got=self.scanned()
        self.assertEqual(next(row["bytes"] for row in got["usage"]["rows"] if row["key"]=="result_cache"),0)
        self.assertTrue(all(f.read_bytes()==b"keep" for f in other))

    def test_refresh_is_nonblocking_coalesced_and_rescanned_after_clear(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls=[]
        def usage(_root):
            calls.append(1)
            if len(calls)==1:
                entered.set()
                if not release.wait(3):
                    raise AssertionError("scan test timed out")
            return {"rows":[],"total_bytes":len(calls),"incomplete":False}
        with patch.object(gui_storage.storage,"usage",side_effect=usage):
            self.assertIsNone(self.api()["usage"])
            self.assertEqual(calls,[])
            self.assertTrue(self.api("/refresh",{})["ok"])
            self.assertTrue(entered.wait(2))
            for _ in range(3):
                self.assertTrue(self.api()["scanning"])
                self.assertTrue(self.api("/refresh",{})["ok"])
            self.assertEqual(len(calls),1)
            self.assertTrue(self.api("/clear",{"confirm":True})["ok"])
            release.set()
            self.assertEqual(self.scanned()["usage"]["total_bytes"],2)
            self.assertEqual(len(calls),2)

    def test_scan_failure_is_visible_can_retry(self):
        self.assertIsNone(self.api()["usage_at"])
        start = datetime.now().astimezone().replace(microsecond=0)
        self.assertTrue(self.api("/refresh",{})["ok"])
        snapshot = self.scanned()
        self.assertIsInstance(snapshot["usage"],dict)
        measured = datetime.fromisoformat(snapshot["usage_at"])
        self.assertGreaterEqual(measured, start)
        self.assertLessEqual(measured, datetime.now().astimezone())
        with patch.object(gui_storage.storage,"usage",side_effect=OSError("test")):
            self.assertTrue(self.api("/refresh",{})["ok"])
            failed = self.scanned()
            self.assertTrue(failed["error"])
            self.assertEqual(failed["usage"], snapshot["usage"])
            self.assertEqual(failed["usage_at"], snapshot["usage_at"])
        with patch.object(gui_storage.storage, "usage", return_value={
            "rows": [], "total_bytes": 100, "incomplete": True
        }):
            self.assertTrue(self.api("/refresh",{})["ok"])
            partial = self.scanned()
            self.assertFalse(partial["error"])
            self.assertTrue(partial["usage"]["incomplete"])
            self.assertGreaterEqual(datetime.fromisoformat(partial["usage_at"]), measured)
        self.assertTrue(self.api("/refresh",{})["ok"])
        self.assertFalse(self.scanned()["error"])
        self.assertIsInstance(self.api()["usage"],dict)


if __name__ == "__main__":
    unittest.main()

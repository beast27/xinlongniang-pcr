"""Preference persistence through the GUI HTTP endpoints, without personal files."""
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from unittest.mock import patch

from longniang_pcr import profiles
from longniang_pcr.maze.options import RunOptions
from tools import gui


class GuiPreferenceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.prefs = self.root / "runtime" / "gui_prefs.json"
        self.active = profiles.for_key(self.root, "a" * 32)
        self.launcher = gui.Launcher(self.root, prefs_path=self.prefs)
        self.launcher.profile = lambda *_: self.active
        self.enterContext(patch.object(gui.opening_account, "account_status",
                                       return_value={"accounts": [], "selected_account": None}))
        self.server = gui.Server(self.launcher)
        thread = threading.Thread(target=self.server.httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(self.server.httpd.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.httpd.shutdown)

    def api(self, path, body=None):
        url = f"http://127.0.0.1:{self.server.port}/api/{path}?t={self.server.token}"
        req = Request(url, data=None if body is None else json.dumps(body).encode("utf-8"),
                      method="GET" if body is None else "POST")
        with urlopen(req, timeout=3) as r:
            return json.load(r)

    def snap(self, seq, **opts):
        return {"profile": self.active.key, "client": "unit-test", "seq": seq, "opts": opts}

    def test_diagnostics_are_shared_persistent_and_leave_other_settings_alone(self):
        folder = self.root / "config"
        folder.mkdir()
        file = folder / "settings.json"
        file.write_text(json.dumps({"notify": True, "logs":{"keep_laps":9}, "other":"unchanged"}), encoding="utf-8")
        self.assertEqual(self.api("menu")["diagnostics"], {"notify_end":True, "full_shots":False})
        for name,value in (("notify_end",False),("full_shots",True)):
            self.assertTrue(self.api("diagnostics", {"name":name,"value":value})["ok"])
        self.assertFalse(self.api("diagnostics", {"name":"notify","value":False})["ok"])
        self.assertFalse(self.api("diagnostics", {"name":"full_shots","value":"false"})["ok"])
        d = json.loads(file.read_text("utf-8"))
        self.assertEqual(d, {"notify":True,"notify_end":False,"logs":{"keep_laps":9,"full_shots":True},"other":"unchanged"})
        another = gui.Launcher(self.root, prefs_path=self.prefs)
        another.profile = lambda *_: profiles.for_key(self.root, "b"*32)
        self.assertEqual(another.menu()["diagnostics"], {"notify_end":False,"full_shots":True})
        with patch.object(gui.config, "save_patch", side_effect=PermissionError("test")):
            self.assertFalse(self.api("diagnostics", {"name":"full_shots","value":False})["ok"])
        with patch.object(self.launcher, "running", return_value=True):
            self.assertFalse(self.api("diagnostics", {"name":"full_shots","value":False})["ok"])
        self.assertTrue(another.menu()["diagnostics"]["full_shots"])
        file.write_text("{broken", encoding="utf-8")
        self.assertFalse(self.api("diagnostics", {"name":"full_shots","value":False})["ok"])
        self.assertEqual(file.read_text("utf-8"), "{broken")

    def test_close_flush_reopen_and_delayed_request(self):
        first = self.snap(1, think=9, settle=49000, opening_tries=9, spend=True, resume=True, opening_replace=False)
        final = self.snap(2, think=11, settle=49500, opening_tries=12, spend=True, resume=True, opening_replace=True)
        self.assertTrue(self.api("bye", {"prefs": final})["ok"])
        self.assertTrue(self.api("prefs", first)["ok"])  # 旧请求晚到，不能盖掉关窗快照
        another = gui.Launcher(self.root, prefs_path=self.prefs)
        another.profile = lambda *_: self.active
        menu = another.menu()
        opts = {field["key"]: field["value"] for field in menu["maze"]["specs"]}
        self.assertEqual((opts["think"], opts["settle"], menu["opening"]["settings"]["opening_tries"]), (11, 49500, 12))
        self.assertFalse(opts["spend"] or opts["resume"])
        self.assertTrue(menu["opening"]["settings"]["opening_replace"])
        self.assertFalse(self.prefs.exists())  # B 档案不污染通用档案

    def test_partial_save_and_other_profile(self):
        self.assertTrue(self.api("prefs", self.snap(1, settle=49500, think=11))["ok"])
        self.assertTrue(self.api("prefs", self.snap(2, opening_tries=8))["ok"])
        self.assertEqual(self.launcher.load_prefs()["maze"], {"settle": 49500, "think": 11})
        old = self.snap(3, think=40)
        self.active = profiles.for_key(self.root, "b" * 32)
        self.assertFalse(self.api("bye", {"prefs": old})["ok"])
        self.assertEqual(self.launcher.load_prefs()["maze"], {})

    def test_fast_mode_default_off_remembers_choice_per_profile(self):
        def mode(launcher):
            spec=next(v for v in launcher.menu()["maze"]["specs"] if v["key"]=="fast_mode")
            self.assertIn("分数",spec["note"])
            self.assertEqual(spec["label"], "高效模式")
            return spec["value"]
        self.assertFalse(mode(self.launcher))
        self.assertTrue(self.api("prefs",self.snap(1,fast_mode=True))["ok"])
        other=gui.Launcher(self.root,prefs_path=self.prefs);other.profile=lambda *_:self.active
        self.assertTrue(mode(other))
        self.assertIn("--fast_mode",RunOptions.from_dict(other.load_prefs()["maze"]).to_args())
        old=self.active;self.active=profiles.for_key(self.root,"b"*32)
        self.assertFalse(mode(other))
        self.active=old
        self.assertTrue(self.api("prefs",self.snap(2,fast_mode=False))["ok"])
        self.assertFalse(mode(other))

    def test_opening_replace_defaults_off_and_remembers_unchecking_per_profile(self):
        self.assertFalse(self.launcher.menu()["opening"]["settings"]["opening_replace"])
        self.assertTrue(self.api("prefs", self.snap(1, opening_replace=True))["ok"])
        old = self.active
        self.active = profiles.for_key(self.root, "b" * 32)
        self.assertFalse(self.launcher.menu()["opening"]["settings"]["opening_replace"])
        self.active = old
        self.assertTrue(self.launcher.menu()["opening"]["settings"]["opening_replace"])
        self.assertTrue(self.api("prefs", self.snap(2, opening_replace=False))["ok"])
        self.assertFalse(self.launcher.menu()["opening"]["settings"]["opening_replace"])

    def test_write_failure_does_not_erase_old_values_or_acknowledge_sequence(self):
        self.assertTrue(self.api("prefs", self.snap(1, think=10))["ok"])
        save = self.snap(2, think=12)
        with patch.object(gui.os, "replace", side_effect=PermissionError("test")):
            self.assertFalse(self.api("prefs", save)["ok"])
        self.assertEqual(self.launcher.load_prefs()["maze"], {"think": 10})
        self.assertTrue(self.api("prefs", save)["ok"])
        self.assertEqual(self.launcher.load_prefs()["maze"], {"think": 12})

    def test_program_restart_flushes_before_quit(self):
        self.launcher.restart = 1.0
        self.assertTrue(self.api("restart", {"prefs": self.snap(1, settle=49500)})["ok"])
        self.assertTrue(self.server.quit.is_set())
        self.assertEqual(self.launcher.load_prefs()["maze"]["settle"], 49500)

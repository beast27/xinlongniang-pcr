"""V1.4 review regressions, without launching a game or installing anything."""
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from longniang_pcr.maze import opening
from longniang_pcr.maze.options import RunOptions
from longniang_pcr.ops.runner import Runner, Seen
from longniang_pcr.ops.vision.pages import PageResult
from tools import gui, opening as opening_cli


class ReviewTest(unittest.TestCase):
    def test_parent_preflight_allows_worker_to_prepare_missing_dependencies(self):
        with (patch.object(opening, "opening_bosses", return_value={"opening_boss3": [], "opening_boss5": []}),
              patch.object(opening.opening_account, "credentials_path", return_value=NS(is_file=lambda: True)),
              patch.object(opening, "installed", return_value=False)):
            opening.preflight(RunOptions(), {}, require_installed=False)
            with self.assertRaises(opening.OpeningError):
                opening.preflight(RunOptions(), {})

    def test_opening_cli_runs_setup_between_static_and_runtime_checks(self):
        order = []
        watcher = Mock()
        with (patch.object(opening_cli, "HotkeyWatcher", return_value=watcher),
              patch.object(opening_cli.config, "load", return_value={}),
              patch.object(opening_cli.console, "setup"),
              patch.object(opening_cli, "load_enemies", return_value={}),
              patch.object(opening_cli.RunOptions, "from_args", return_value=(NS(queue=[("test-guild", 1)]), [])),
              patch.object(opening, "preflight", side_effect=lambda *_a, **kw: order.append(
                  "static" if kw.get("require_installed") is False else "runtime")),
              patch.object(opening_cli, "setup", side_effect=lambda: order.append("setup")),
              patch.object(opening, "run_worker", side_effect=lambda *_a: order.append("run") or True)):
            self.assertEqual(opening_cli.main([]), 0)
        self.assertEqual(order, ["static", "setup", "runtime", "run"])

    def test_editor_payload_carries_read_profile_and_save_rejects_stale_or_missing(self):
        current = NS(key="A", account="file-A")
        launcher = NS(action_lock=threading.Lock(), profile=lambda: current, account_catalog=lambda: None,
                      running=lambda: False)
        launcher.save_profile = lambda body: gui.Launcher.save_profile(launcher, body)
        with (patch.object(gui.manual, "editor_payload", return_value={"ok": True, "revision": ""}) as read,
              patch.object(gui.manual, "enhancement_payload", return_value={"ok": True, "revision": ""}) as read_ex,
              patch.object(gui.manual, "update_from_editor") as write,
              patch.object(gui.manual, "update_enhancements") as write_ex):
            form, form_ex = gui.Launcher.account_editor(launcher), gui.Launcher.enhancement_editor(launcher)
            read.assert_called_once_with("file-A", None)
            read_ex.assert_called_once_with("file-A", None)
            self.assertEqual((form["profile"], form_ex["profile"]), ("A", "A"))
            current = NS(key="B", account="file-B")
            self.assertFalse(gui.Launcher.save_account(launcher, form)[0])
            self.assertFalse(gui.Launcher.save_enhancements(launcher, form_ex)[0])
            self.assertFalse(gui.Launcher.save_account(launcher, {})[0])
            write.assert_not_called()
            write_ex.assert_not_called()

    def test_wait_leave_does_not_count_unknown_frame_as_click_confirmation(self):
        unknown = Seen(None, PageResult("unknown", "unknown", "unknown"))
        target = Seen(None, PageResult("team", "team", "page"))
        r = NS(look=Mock(side_effect=[unknown, target]), _check_limits=Mock(),
               stop=Mock(), limits=NS(poll=0.1))
        self.assertTrue(Runner.wait_leave(r, "equip"))
        self.assertEqual(r.look.call_count, 2)

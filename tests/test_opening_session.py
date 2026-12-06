from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from longniang_pcr.maze import opening_account


@unittest.skipUnless(hasattr(opening_account.C, "WinDLL"), "Windows DPAPI required")
class OpeningSessionTest(unittest.TestCase):
    token = {"uid": "1234", "access_key": "simulated-access-key"}

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(opening_account, "runtime_dir", return_value=Path(directory)))

    def test_reads_legacy_account_and_persists_its_session_with_dpapi(self):
        path = opening_account.credentials_path()
        opening_account._save(path, ["first-user", "first-password"])
        login = opening_account.load()
        self.assertEqual(login.username, "first-user")
        self.assertEqual(login.password, "first-password")
        self.assertIsNone(login.session)
        opening_account.save_session(login, self.token)
        opening_account.save("first-user", "first-password")
        self.assertEqual(opening_account.load().session, self.token)
        self.assertNotIn(b"simulated-access-key", path.read_bytes())
        self.assertNotIn(b"first-password", path.read_bytes())

    def test_switches_accounts_and_invalidates_only_the_changed_password(self):
        opening_account.save("first-user", "first-password")
        first = opening_account.load()
        opening_account.save_session(first, self.token)
        opening_account.save("second-user", "second-password")
        second = opening_account.load()
        self.assertIsNone(second.session)
        second_token = {"uid": "5678", "access_key": "second-token"}
        opening_account.save_session(second, second_token)
        opening_account.select("first-user")
        self.assertEqual(opening_account.load().session, self.token)
        self.assertEqual(opening_account.load(second.revision).session, second_token)
        opening_account.save("first-user", "new-password")
        self.assertIsNone(opening_account.load().session)
        opening_account.save_session(first, self.token)
        self.assertIsNone(opening_account.load().session)
        self.assertEqual(opening_account.load(second.revision).session, second_token)

    def test_deleted_account_stays_deleted_and_cannot_restore_an_old_session(self):
        opening_account.save("first-user", "first-password")
        old = opening_account.load()
        opening_account.save("second-user", "second-password")
        opening_account.delete("first-user")
        self.assertEqual(opening_account.account_status(), {"accounts": ["second-user"], "selected_account": "second-user"})
        opening_account.save("first-user", "first-password")
        opening_account.save_session(old, self.token)
        self.assertIsNone(opening_account.load().session)
        opening_account.delete("first-user")
        opening_account.delete("second-user")
        self.assertFalse(opening_account.credentials_path().exists())

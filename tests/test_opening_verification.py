import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from longniang_pcr.maze.opening import OpeningError
from longniang_pcr.ops.stop import StopFlag, Stopped
from tools.opening_verification import verify_in_browser


class OpeningVerificationTest(unittest.IsolatedAsyncioTestCase):
    challenge = {"gt": "site-id", "challenge": "original-challenge", "gt_user_id": "private-user-id"}

    def post(self, url, fields, origin=None):
        parts = urlsplit(url)
        request = Request(url, data=json.dumps(fields).encode(), headers={
            "Content-Type": "application/json", "Origin": origin or f"{parts.scheme}://{parts.netloc}"
        })
        with build_opener(ProxyHandler({})).open(request, timeout=2) as response:
            self.assertEqual(response.status, 204)

    async def test_receives_the_manual_result_for_the_current_challenge(self):
        def browser(url):
            with build_opener(ProxyHandler({})).open(url, timeout=2) as response:
                page = response.read().decode()
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertIn("original-challenge", page)
                self.assertNotIn("private-user-id", page)
            fields = {"challenge": "completed-challenge", "validate": "manual-result"}
            with self.assertRaises(HTTPError) as denied:
                self.post(url, fields, origin="https://example.org")
            self.assertEqual(denied.exception.code, 403)
            with self.assertRaises(HTTPError) as invalid:
                self.post(url, {"validate": "missing-challenge"})
            self.assertEqual(invalid.exception.code, 400)
            self.post(url, dict(fields, gt_user_id="untrusted-user-id"))
            return True

        with patch("tools.opening_verification.webbrowser.open", side_effect=browser), \
                patch("tools.opening_verification.console.progress") as progress:
            result = await verify_in_browser(self.challenge, StopFlag(), 3)
        self.assertEqual(result, {"challenge": "completed-challenge", "validate": "manual-result",
                                  "gt_user_id": "private-user-id"})
        self.assertTrue(progress.call_args_list[0].kwargs["verification_url"].startswith("http://127.0.0.1:"))
        progress.assert_called_with(verification_url=None)

    async def test_can_cancel_from_browser(self):
        with patch("tools.opening_verification.webbrowser.open", side_effect=lambda url: self.post(url, {"cancel": True})):
            with self.assertRaisesRegex(OpeningError, "已取消"):
                await verify_in_browser(self.challenge, StopFlag(), 3)

    async def test_can_stop_from_application(self):
        stop = StopFlag()
        with patch("tools.opening_verification.webbrowser.open", side_effect=lambda _url: stop.set("测试停止")):
            with self.assertRaises(Stopped):
                await verify_in_browser(self.challenge, stop, 3)

    async def test_times_out_and_clears_verification_link(self):
        with patch("tools.opening_verification.webbrowser.open", return_value=True), \
                patch("tools.opening_verification.console.progress") as progress:
            with self.assertRaisesRegex(OpeningError, "人工验证超时"):
                await verify_in_browser(self.challenge, StopFlag(), 0.15)
        progress.assert_called_with(verification_url=None)

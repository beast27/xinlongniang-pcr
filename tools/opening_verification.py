"""等待本人在浏览器内完成 B 服极验。"""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Full, Queue
import secrets
from threading import Thread
import webbrowser

from longniang_pcr.maze.opening import OpeningError
from longniang_pcr.ops.stop import StopFlag
from longniang_pcr.ui import console

PAGE = Path(__file__).with_name("gui_page") / "opening_verify.html"


async def verify_in_browser(challenge: dict, stop: StopFlag, wait_seconds: float) -> dict[str, str]:
    stop.check()
    fields = ("gt", "challenge", "gt_user_id")
    if not isinstance(challenge, dict) or not all(isinstance(challenge.get(key), str) and challenge[key] for key in fields):
        raise OpeningError("B 服未返回完整的人工验证信息，请重新开始刷开局。")

    path = "/verify/" + secrets.token_urlsafe(18)
    settings = json.dumps({key: challenge[key] for key in fields[:2]}).replace("<", "\\u003c")
    answer: Queue[dict[str, str] | None] = Queue(1)

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_args) -> None:
            pass

        def reply(self, code: int, body: bytes = b"") -> None:
            self.send_response(code)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path != path or self.headers.get("Host") != host:
                return self.reply(404)
            self.reply(200, page)

        def do_POST(self) -> None:
            if self.path != path or self.headers.get("Host") != host or self.headers.get("Origin") != origin:
                return self.reply(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.headers.get_content_type() != "application/json" or not 0 < size <= 4096:
                    return self.reply(400)
                data = json.loads(self.rfile.read(size))
            except (ValueError, OSError):
                return self.reply(400)
            if not isinstance(data, dict):
                return self.reply(400)
            result = None
            if data.get("cancel") is not True:
                if not all(isinstance(data.get(key), str) and 0 < len(data[key]) <= 512
                           for key in ("challenge", "validate")):
                    return self.reply(400)
                result = {"challenge": data["challenge"], "validate": data["validate"],
                          "gt_user_id": challenge["gt_user_id"]}
            try:
                self.reply(204)
            finally:
                try:
                    answer.put_nowait(result)
                except Full:
                    pass

    try:
        page = PAGE.read_text(encoding="utf-8").replace("__CAPTCHA_CONFIG__", settings).encode("utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError as exc:
        raise OpeningError("无法打开本机 B 服验证页，请重新开始刷开局。") from exc

    with server:
        host = f"127.0.0.1:{server.server_port}"
        origin = f"http://{host}"
        url = origin + path
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        thread.start()
        try:
            print("  请在浏览器完成 B 服人工验证，提交后会继续登录。", flush=True)
            console.progress(verification_url=url)
            if os.environ.get("LNPCR_GUI") != "1":
                print(f"  验证页：{url}", flush=True)
            async with asyncio.timeout(wait_seconds):
                try:
                    opened = await asyncio.to_thread(webbrowser.open, url)
                except (OSError, webbrowser.Error):
                    opened = False
                if not opened and os.environ.get("LNPCR_GUI") == "1":
                    print("  浏览器未自动打开，请点主窗口的「打开验证页」。", flush=True)
                while answer.empty():
                    stop.check()
                    await asyncio.sleep(0.1)
                stop.check()
                result = answer.get_nowait()
                if result is None:
                    raise OpeningError("已取消 B 服人工验证。")
                print("  已收到人工验证结果，正在继续登录 B 服。", flush=True)
                return result
        except TimeoutError:
            raise OpeningError("等待 B 服人工验证超时，请重新开始刷开局。") from None
        finally:
            console.progress(verification_url=None)
            server.shutdown()

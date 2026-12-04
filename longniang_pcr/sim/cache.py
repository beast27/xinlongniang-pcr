"""模拟结果的缓存：同一场战斗（请求内容一样、模拟程序和游戏数据的版本也一样）不算第二遍。

键是「请求内容 + 模拟程序身份 + 游戏数据版本」的摘要；任何一样变了，旧结果自然查不到（不用专门清）。
存在新龙娘pcr 数据文件夹的一个 SQLite 文件里，多个线程可以同时查。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


def request_key(request: dict[str, Any], program: str, data: str) -> str:
    body = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{program}\n{data}\n{body}".encode("utf-8")).hexdigest()


class ResultCache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("create table if not exists result (key text primary key, body text not null, at real not null)")
        self._db.commit()

    def get_many(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for i in range(0, len(keys), 500):
                part = keys[i:i + 500]
                q = "select key, body from result where key in (%s)" % ",".join("?" * len(part))
                for k, body in self._db.execute(q, part):
                    out[k] = json.loads(body)
        return out

    def put_many(self, items: dict[str, dict[str, Any]]) -> None:
        if not items:
            return
        now = time.time()
        with self._lock:
            self._db.executemany("insert or replace into result (key, body, at) values (?, ?, ?)",
                                 [(k, json.dumps(v, ensure_ascii=False, separators=(",", ":")), now) for k, v in items.items()])
            self._db.commit()

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("select count(*) from result").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()

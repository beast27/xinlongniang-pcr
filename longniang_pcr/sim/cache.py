"""Versioned simulation-result disk cache. Cache failures never invalidate a real result."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import threading
import time
from pathlib import Path
from typing import Any

from longniang_pcr.config import SIM_CACHE_DEFAULT_MIB, validate_sim_cache_limit_mib

# Two generations, plus room for SQLite's rollback journal. Stable size <= 1360 MiB;
# even a transaction touching a whole generation stays near/below 2 GiB.
GENERATION_BYTES = 680 * 1024 * 1024
BATCH = 256
LOG = logging.getLogger(__name__)


def generation_limit_bytes(limit_mib: int = SIM_CACHE_DEFAULT_MIB) -> int:
    limit = validate_sim_cache_limit_mib(limit_mib)
    # Allow two generations plus one full rollback journal, with extra room
    # for journal record headers. Default: (2048 - 8) / 3 = 680 MiB.
    reserve_mib = max(8, (limit + 1023) // 1024)
    return ((limit - reserve_mib) // 3) * 1024 * 1024


def request_key(request: dict[str, Any], program: str, data: str) -> str:
    body = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{program}\n{data}\n{body}".encode("utf-8")).hexdigest()


def cache_files(path: Path) -> list[Path]:
    """Only filenames owned by this cache; never enumerate or delete arbitrary siblings."""
    path = Path(path)
    return [path.with_name(path.name + generation + sidecar)
            for generation in ("", ".previous", ".migrating", ".previous.migrating")
            for sidecar in ("", "-journal", "-wal", "-shm")]


def _is_reparse(p: Path) -> bool:
    try:
        meta = p.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(meta.st_mode)
            or bool(getattr(meta, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)))


def _linked_cache_file(p: Path) -> bool:
    if _is_reparse(p):
        return True
    try:
        meta = p.lstat()
    except FileNotFoundError:
        return False
    # A hard link shares the underlying file with another path. Do not open it
    # as a mutable cache or count removing that path as freed disk space.
    return stat.S_ISREG(meta.st_mode) and meta.st_nlink > 1


def _unsafe_cache_path(path: Path) -> bool:
    """Do not follow reparse points or use shared hard-linked cache files."""
    path = Path(path).absolute()
    try:
        if path.parent.resolve() != path.parent:
            return True
        if any(_is_reparse(p) for p in (path.parent, *path.parent.parents)):
            return True
        return any(_linked_cache_file(p) for p in (*cache_files(path), path.with_name(path.name + ".lock")))
    except OSError:
        return True


def disk_usage(path: Path, *, limit_mib: int = SIM_CACHE_DEFAULT_MIB) -> dict[str, Any]:
    """Safe even during active simulations: stat known files, never open SQLite."""
    files = {}
    unsafe = _unsafe_cache_path(path)
    for p in (() if unsafe else cache_files(path)):
        try:
            if not _is_reparse(p) and p.is_file():
                files[p.name] = p.stat().st_size
        except OSError:
            pass
    return {"bytes": sum(files.values()), "generation_limit": generation_limit_bytes(limit_mib),
            "limit_mib": limit_mib, "limit_bytes": limit_mib * 1024 * 1024, "files": files,
            "ok": not unsafe, "why": "模拟缓存路径包含链接或重解析点" if unsafe else ""}


def acquire_owner(path: Path):
    """Returns a held file object, or None when another process owns the cache.
    Close only after all SQLite connections and maintenance operations finish.
    The stable lock file itself is deliberately never deleted.
    """
    path = Path(path)
    if _unsafe_cache_path(path):
        raise OSError("模拟缓存路径包含链接或重解析点")
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    f = lock_path.open("a+b")
    try:
        if not f.seek(0, os.SEEK_END):
            f.write(b"0")
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def clear_owned_cache(path: Path) -> list[Path]:
    """Explicit reset only, called while holding acquire_owner(path).
    An old version may not use our owner lock: request SQLite exclusive access
    first, and never use the reset tool's generic fallback of truncating files.
    """
    if _unsafe_cache_path(path):
        return [path]
    files = [p for p in cache_files(path) if p.is_file()]
    main = [p for p in files if not p.name.endswith(("-journal", "-wal", "-shm"))]
    for p in main:
        db = None
        try:
            db = sqlite3.connect(p.resolve().as_uri() + "?mode=rw", uri=True, timeout=.15)
            db.execute("begin exclusive")
            db.rollback()
        except sqlite3.Error as exc:
            # Corrupt cache can be discarded by explicit reset, but if locked or
            # inaccessible do not remove any generation or its transaction journal.
            if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
                return files
        finally:
            if db is not None:
                db.close()
    left = []
    # Remove sidecars only after the corresponding database was successfully removed.
    for p in main:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            left.extend(f for f in files if f == p or f.name in (p.name+"-journal", p.name+"-wal", p.name+"-shm"))
    for p in files:
        if p in main or p in left:
            continue
        try:
            p.unlink(missing_ok=True)
        except OSError:
            left.append(p)
    return left


def clear_cache(path: Path) -> dict[str, Any]:
    """Manual global disk-cache maintenance. Never bypass active ownership."""
    owner = None
    before = disk_usage(path)["bytes"]
    why = ""
    try:
        owner = acquire_owner(path)
        if owner is None:
            why = "模拟缓存正在使用，请停止正在运行的程序后重试"
        else:
            before = disk_usage(path)["bytes"]
            left = clear_owned_cache(path)
            if left:
                why = "部分缓存无法安全清理（可能仍被使用）：" + "、".join(p.name for p in left)
    except (OSError, sqlite3.Error) as exc:
        why = f"无法安全清理模拟缓存：{exc}"
    finally:
        # Measure while the owner is held so our report reflects this operation.
        after = disk_usage(path)["bytes"]
        if owner is not None:
            owner.close()
    if after and not why:
        why = "仍有模拟缓存文件存在，请稍后重试"
    return {"ok": not why, "why": why, "before_bytes": before,
            "remaining_bytes": after, "freed_bytes": max(0, before - after) if owner is not None else 0}


class ResultCache:
    def __init__(self, path: Path, *, generation_bytes: int = GENERATION_BYTES):
        self.path = Path(path)
        self.previous = self.path.with_name(self.path.name + ".previous")
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.generation_bytes = generation_bytes
        self._lock = threading.Lock()
        self._db = self._old = None
        self._owner = None
        self._warned: set[str] = set()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self._take_owner():
                self._warn("ownership", "another process owns the result cache; using live simulation")
                return
            self._compact_legacy(self.previous)
            self._compact_legacy(self.path)
            self._old = self._open_existing(self.previous)
            self._db = self._open_current()
        except (OSError, sqlite3.Error) as exc:
            self._warn("startup", exc)
            self._close_connections()
            self._release_owner()

    def _warn(self, operation, error):
        # Bound recurring diagnostic noise: the emulator's simulation can continue.
        if operation not in self._warned:
            self._warned.add(operation)
            LOG.warning("Simulation disk cache %s (%s): %s", operation, self.path.name, error)

    def _take_owner(self):
        self._owner = acquire_owner(self.path)
        return self._owner is not None

    def _release_owner(self):
        if self._owner is not None:
            # The lock file stays in place, so no contender can lock a different inode.
            self._owner.close()
            self._owner = None

    def _connect(self, path, *, readonly=False):
        if readonly:
            return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                   timeout=.15, check_same_thread=False)
        return sqlite3.connect(str(path), timeout=.15, check_same_thread=False)

    def _open_existing(self, path):
        if not path.exists():
            return None
        return self._connect(path, readonly=True)

    def _create(self, path):
        db = self._connect(path)
        try:
            db.execute("pragma journal_mode=delete")
            db.execute("create table if not exists result (key text primary key, body text not null, at real not null)")
            db.commit()
            page = db.execute("pragma page_size").fetchone()[0]
            limit = max(3, self.generation_bytes // page)
            got = db.execute(f"pragma max_page_count={limit}").fetchone()[0]
            if got > limit:
                raise sqlite3.OperationalError("cache exceeds generation limit")
            return db
        except BaseException:
            db.close()
            raise

    def _open_current(self):
        return self._create(self.path)

    @staticmethod
    def _is_full(exc):
        code = getattr(exc, "sqlite_errorcode", None)
        return code == sqlite3.SQLITE_FULL or "database or disk is full" in str(exc).lower()

    def _compact_legacy(self, path):
        """Keep a bounded portion of the latest inserts instead of discarding the old DB.
        The original stays untouched until an atomic replacement of a committed DB.
        This runs before any battle/worker has acquired the cache.
        """
        if not path.exists() or path.stat().st_size <= self.generation_bytes:
            return
        temp = path.with_name(path.name + ".migrating")
        # Only our temporary files, while owning this cache, can be removed.
        for suffix in ("", "-journal", "-wal", "-shm"):
            temp.with_name(temp.name + suffix).unlink(missing_ok=True)
        src = dst = None
        copied = 0
        try:
            # Obtain a SQLite exclusive transaction before migration, including with
            # an older (pre-owner-lock) process. If busy, startup degrades without touching it.
            src = self._connect(path)
            src.execute("pragma journal_mode=delete")
            src.execute("begin exclusive")
            dst = self._create(temp)
            rows = src.execute("select key,body,at from result order by rowid desc")
            while part := rows.fetchmany(BATCH):
                try:
                    dst.executemany("insert into result values (?,?,?)", part)
                    dst.commit()
                    copied += len(part)
                except sqlite3.Error as exc:
                    dst.rollback()
                    if not self._is_full(exc) or not copied:
                        raise
                    # Last batch didn't fit; the already committed records are valid.
                    break
            dst.close()
            dst = None
            rows.close()
            src.rollback()
            src.close()
            src = None
            os.replace(temp, path)
            LOG.info("Simulation disk cache compacted %s, retained %d entries", path.name, copied)
        finally:
            if dst is not None:
                dst.close()
            if src is not None:
                src.close()
            temp.unlink(missing_ok=True)

    def get_many(self, keys: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            # Prefer current generation; the older generation is only a fallback.
            for db in (self._db, self._old):
                if db is None:
                    continue
                missing = [k for k in keys if k not in out]
                try:
                    for i in range(0, len(missing), 500):
                        part = missing[i:i + 500]
                        q = "select key, body from result where key in (%s)" % ",".join("?" * len(part))
                        for k, body in db.execute(q, part):
                            try:
                                val = json.loads(body)
                                if isinstance(val, dict):
                                    out[k] = val
                            except (ValueError, TypeError) as exc:
                                self._warn("decode", exc)
                except sqlite3.Error as exc:
                    self._warn("read", exc)
        return out

    def _rotate(self):
        if self._owner is None:
            return False
        self._close_connections()
        try:
            # Atomic rename keeps the latest committed full generation even if the
            # process exits before creating the new DB. Never touch an open database.
            os.replace(self.path, self.previous)
            self._old = self._open_existing(self.previous)
            self._db = self._open_current()
            return True
        except (OSError, sqlite3.Error) as exc:
            self._warn("rotation", exc)
            # Recover any readable generation without new writes until next startup.
            self._close_connections()
            for p, attr in ((self.path, "_db"), (self.previous, "_old")):
                try:
                    setattr(self, attr, self._open_existing(p))
                except sqlite3.Error:
                    pass
            return False

    def put_many(self, items: dict[str, dict[str, Any]]) -> None:
        if not items:
            return
        now = time.time()
        with self._lock:
            if self._db is None:
                return
            try:
                records = [(k, json.dumps(v, ensure_ascii=False, separators=(",", ":")), now) for k, v in items.items()]
            except (ValueError, TypeError, OverflowError) as exc:
                self._warn("encode", exc)
                return
            for i in range(0, len(records), BATCH):
                part = records[i:i + BATCH]
                for attempt in range(2):
                    try:
                        self._db.executemany("insert or replace into result values (?,?,?)", part)
                        self._db.commit()
                        break
                    except sqlite3.Error as exc:
                        try:
                            self._db.rollback()
                        except sqlite3.Error as rollback_error:
                            self._warn("rollback", rollback_error)
                            return
                        # A database size cap is SQLITE_FULL; a real filesystem-full
                        # error also is. Do not rotate for low disk space.
                        if attempt == 0 and self._is_full(exc):
                            try:
                                page, count = self._db.execute("pragma page_size").fetchone()[0], self._db.execute("pragma page_count").fetchone()[0]
                                # A batch may fail while some allocated pages were rolled back.
                                # Rotate only if there is substantial committed content.
                                if (page * count >= self.generation_bytes // 2
                                    and shutil.disk_usage(self.path.parent).free > self.generation_bytes
                                    and self._rotate()):
                                    continue
                            except (sqlite3.Error, OSError):
                                pass
                        self._warn("write", exc)
                        break

    def count(self) -> int:
        with self._lock:
            n = 0
            for db in (self._db, self._old):
                if db is not None:
                    try:
                        n += int(db.execute("select count(*) from result").fetchone()[0])
                    except sqlite3.Error as exc:
                        self._warn("count", exc)
            return n

    def _close_connections(self):
        for attr in ("_db", "_old"):
            db = getattr(self, attr)
            if db is not None:
                try:
                    db.close()
                except sqlite3.Error as exc:
                    self._warn("close", exc)
                setattr(self, attr, None)

    def close(self) -> None:
        with self._lock:
            self._close_connections()
            self._release_owner()

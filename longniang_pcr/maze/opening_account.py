"""刷开局账号及会话，使用 Windows 当前用户的 DPAPI 加密。"""
from __future__ import annotations

import ctypes as C
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from longniang_pcr.paths import runtime_dir

CREDENTIAL_FILE = "opening_account.dpapi"
SessionToken = dict[str, str | int]


@dataclass(frozen=True, repr=False)
class Login:
    username: str
    password: str
    revision: str
    session: SessionToken | None


class Blob(C.Structure):
    _fields_ = [("size", C.c_uint32), ("data", C.c_void_p)]


def _dpapi(data: bytes, decrypt: bool = False) -> bytes:
    crypt32 = C.WinDLL("crypt32", use_last_error=True)
    kernel32 = C.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [C.c_void_p]
    source = C.create_string_buffer(data)
    blob, out = Blob(len(data), C.addressof(source)), Blob()
    fn = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    fn.argtypes = [C.POINTER(Blob), C.c_void_p, C.c_void_p, C.c_void_p, C.c_void_p,
                   C.c_uint32, C.POINTER(Blob)]
    if not fn(C.byref(blob), None, None, None, None, 1, C.byref(out)):
        raise C.WinError(C.get_last_error())
    try:
        return C.string_at(out.data, out.size)
    finally:
        kernel32.LocalFree(out.data)


def credentials_path() -> Path:
    return runtime_dir() / CREDENTIAL_FILE


def _save(path: Path, values: list | dict) -> None:
    encrypted = _dpapi(json.dumps(values, ensure_ascii=False).encode("utf-8"))
    stream = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(encrypted)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _locked():
    import msvcrt

    with credentials_path().with_suffix(".lock").open("a+b") as stream:
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _read() -> tuple[str | None, dict]:
    try:
        encrypted = credentials_path().read_bytes()
    except FileNotFoundError:
        return None, {}
    data = json.loads(_dpapi(encrypted, decrypt=True))
    if isinstance(data, list) and len(data) == 2 and all(isinstance(v, str) and v for v in data):
        username, password = data
        return username, {username: {"password": password, "revision": sha256(encrypted).hexdigest()}}
    if isinstance(data, dict) and isinstance(data.get("accounts"), dict):
        selected, accounts = data.get("selected"), data["accounts"]
        if isinstance(selected, str) and selected in accounts and all(
            isinstance(row, dict) and isinstance(row.get("password"), str) and row["password"]
            and isinstance(row.get("revision"), str) and row["revision"] for row in accounts.values()
        ):
            return selected, accounts
    raise ValueError("无法读取已保存的 B 服账号。")


def _write(selected: str, accounts: dict) -> None:
    _save(credentials_path(), {"selected": selected, "accounts": accounts})


def save(username: str, password: str) -> None:
    username = username.strip()
    if not username or not password or max(len(username), len(password)) > 256:
        raise ValueError("请输入账号和密码（每项最多 256 个字符）。")
    with _locked():
        selected, accounts = _read()
        row = accounts.get(username)
        if row is not None and row["password"] == password:
            if selected != username:
                _write(username, accounts)
            return
        accounts[username] = {"password": password, "revision": uuid4().hex}
        _write(username, accounts)


def account_status() -> dict:
    with _locked():
        selected, accounts = _read()
    return {"accounts": list(accounts), "selected_account": selected}


def select(username: str) -> None:
    with _locked():
        selected, accounts = _read()
        if username not in accounts:
            raise ValueError("找不到所选的 B 服账号。")
        if selected != username:
            _write(username, accounts)


def delete(username: str) -> None:
    with _locked():
        selected, accounts = _read()
        if username not in accounts:
            raise ValueError("找不到要删除的 B 服账号。")
        del accounts[username]
        if accounts:
            _write(selected if selected in accounts else next(iter(accounts)), accounts)
        else:
            credentials_path().unlink(missing_ok=True)


def load(revision: str | None = None) -> Login:
    with _locked():
        selected, accounts = _read()
    username = selected if revision is None else next((name for name, row in accounts.items()
                                                       if row["revision"] == revision), None)
    if username is None:
        raise ValueError("刷开局需要已保存的 B 服账号，请重新选择账号后开始。")
    row = accounts[username]
    cached = row.get("session")
    session = None
    if isinstance(cached, dict):
        uid, access_key = cached.get("uid"), cached.get("access_key")
        if type(uid) in (str, int) and uid and isinstance(access_key, str) and access_key:
            session = {"uid": uid, "access_key": access_key}
    return Login(username, row["password"], row["revision"], session)


def save_session(login: Login, token: SessionToken) -> None:
    with _locked():
        selected, accounts = _read()
        row = accounts.get(login.username)
        if row is not None and row["revision"] == login.revision and row.get("session") != token:
            row["session"] = token
            _write(selected, accounts)

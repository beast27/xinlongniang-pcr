"""PCRCalculator 的模拟程序：首次设置时下载、检查有没有新版、同步到新版、体检。

- 下载：从它在 GitHub 的官方发布页（cc004/PCRCalculator）下 Windows 完整包（约 142 MB），只取出里面的 server 文件夹，
  放进新龙娘pcr 自己的运行目录（runtime/pcrcalc/versions/<版本>）。下载前界面上写明来源、大小、
  它的许可证和源码地址，你同意了才下。下来的程序原样使用，不改、不重新打包。
- 检查新版：每天最多问一次 GitHub。有新版只提示，你点「同步」才下载。
- 同步：下到新文件夹，跑一遍体检，通过了才换过去；旧版留着，不通过就继续用旧版。
- 体检：一组固定的战斗请求，看接口还能不能用、返回的字段还在不在、结果和上一版比变没变（变了不算故障，说明它的算法或数据更新了）。
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from longniang_pcr import paths

REPO = "cc004/PCRCalculator"
SOURCE_URL = f"https://github.com/{REPO}"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
LICENSE_URL = SOURCE_URL + "/blob/{tag}/LICENSE"
LICENSE_RAW = f"https://raw.githubusercontent.com/{REPO}" + "/{tag}/LICENSE"
# 模拟程序第一次自己下载游戏数据库时，要用这张对照表把表名还原（「反哈希」）。它只在启动目录下的这个位置找；
# 官方 Windows 包里的 server 文件夹没带它（2026-12-04 内测包从零启动时查到：Rainbow table not found）。
RAINBOW_REL = Path("Data") / "StreamingAssets" / "Datas" / "rainbow.json"
RAINBOW_RAW = f"https://raw.githubusercontent.com/{REPO}" + "/{tag}/Assets/StreamingAssets/Datas/rainbow.json"
RAINBOW_MIN = 1 << 20          # 正常的有二十几 MB；小于这个的当成不对
LICENSE_NAME = "MZQ Noncommercial and Source-Sharing License 1.0"
ASSET = re.compile(r"win-x64\.zip$", re.I)
CHECK_EVERY = 24 * 3600
UA = {"User-Agent": "xinlongniang-pcr", "Accept": "application/vnd.github+json"}


@dataclass
class Release:
    tag: str
    asset_name: str
    asset_url: str
    size: int
    published: str = ""

    @property
    def version(self) -> str:
        return self.tag.lstrip("vV")


def home() -> Path:
    p = paths.runtime_dir() / "pcrcalc"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _read(path: Path) -> dict[str, Any]:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, d: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- 本机装了哪一份
def current() -> dict[str, Any]:
    """首次设置下载的、正在用的那一份：{"tag", "server_dir"}；没有就是空的。"""
    root = home()
    d = _read(root / "current.json")
    if not d.get("server_dir"):
        return {}
    folder = (root / d["server_dir"]).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        return {}
    return dict(d, server_dir=str(folder))


def set_current(tag: str, server_dir: Path) -> None:
    root = home()
    _write(root / "current.json", {"tag": tag, "server_dir": str(server_dir.relative_to(root)),
                                   "since": time.strftime("%Y-%m-%d %H:%M:%S")})


def server_dir(cfg: dict[str, Any]) -> str:
    """模拟程序在哪：设置里写了就用设置的（你自己装好的那一份），没写就用首次设置下载的那一份。"""
    own = str((cfg.get("sim") or {}).get("server_dir") or "")
    return str(paths.PROJECT_ROOT / own) if own else str(current().get("server_dir") or "")


def version_of(folder: str | Path | None) -> str:
    """这一份是哪个版本：首次设置下载的看记录；你自己装的从文件夹名里认（例 PCRCalculator-2.11.1-win-x64\\2.11.1\\server）。"""
    if not folder:
        return ""
    cur = current()
    if cur and Path(cur["server_dir"]) == Path(folder):
        return str(cur.get("tag", "")).lstrip("vV")
    m = re.findall(r"(\d+\.\d+\.\d+)", str(folder))
    return m[-1] if m else ""


def newer(a: str, b: str) -> bool:
    """版本 a 比 b 新吗（2.11.1 这种写法；认不出的当作不新）。"""
    def key(v: str) -> tuple[int, ...]:
        return tuple(int(x) for x in re.findall(r"\d+", v)[:4])
    try:
        return bool(a) and key(a) > key(b or "0")
    except ValueError:
        return False


# ---------------------------------------------------------------- 问 GitHub
def _get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310  只连 GitHub
        return r.read()


def latest_release(api: str = API_LATEST, timeout: float = 15.0) -> Release:
    """GitHub 上最新的正式版（不算预发布）和它的 Windows 包。"""
    d = json.loads(_get(api, timeout))
    for a in d.get("assets") or []:
        if ASSET.search(str(a.get("name", ""))):
            return Release(str(d.get("tag_name", "")), str(a["name"]), str(a["browser_download_url"]), int(a.get("size") or 0),
                           str(d.get("published_at") or ""))
    raise ValueError(f"最新版 {d.get('tag_name')} 里没有 Windows 的包")


def check_update(cfg: dict[str, Any], force: bool = False, api: str = API_LATEST) -> dict[str, Any]:
    """有没有比本机这一份新的版本。每天最多问一次（force 时不管）。返回 {have, latest, newer, release, checked, error}。"""
    have = version_of(server_dir(cfg))
    memo = _read(home() / "update_check.json")
    if not force and time.time() - float(memo.get("at", 0)) < CHECK_EVERY and memo.get("latest"):
        rel = memo.get("release")
        return {"have": have, "latest": memo["latest"], "newer": newer(memo["latest"], have), "release": rel,
                "checked": memo.get("checked", ""), "error": ""}
    try:
        rel = latest_release(api)
    except (OSError, ValueError, KeyError, urllib.error.URLError) as e:
        return {"have": have, "latest": memo.get("latest", ""), "newer": False, "release": memo.get("release"),
                "checked": memo.get("checked", ""), "error": f"没查成：{e}"}
    checked = time.strftime("%Y-%m-%d %H:%M")
    _write(home() / "update_check.json", {"at": time.time(), "latest": rel.version, "release": asdict(rel), "checked": checked})
    return {"have": have, "latest": rel.version, "newer": newer(rel.version, have), "release": asdict(rel), "checked": checked, "error": ""}


def fetch_license(tag: str, timeout: float = 15.0) -> str:
    try:
        return _get(LICENSE_RAW.format(tag=tag), timeout).decode("utf-8", "replace")
    except (OSError, urllib.error.URLError):
        return ""


# ---------------------------------------------------------------- 下载和取出
def download(rel: Release, progress: Callable[[int, int], None] | None = None, stop: Callable[[], bool] | None = None,
             timeout: float = 60.0) -> Path:
    """下载 Windows 完整包到临时文件夹。大小对不上、被叫停都算失败（抛 OSError）。"""
    dest = paths.tmp_dir() / f"pcrcalc_{rel.version}.zip"
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(rel.asset_url, headers={"User-Agent": UA["User-Agent"]})
    got = 0
    with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:    # noqa: S310
        total = int(r.headers.get("Content-Length") or rel.size or 0)
        while True:
            if stop is not None and stop():
                raise OSError("下载被叫停了")
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    if rel.size and got != rel.size:
        part.unlink(missing_ok=True)
        raise OSError(f"下载的大小不对（{got} 字节，应该是 {rel.size}）")
    part.replace(dest)
    return dest


def extract_server(zip_path: Path, rel: Release, license_text: str = "") -> Path:
    """只取出包里的 server 文件夹，放到 versions/<版本>/server。许可证原文和来源写在旁边。"""
    root = home() / "versions" / rel.version
    target = root / "server"
    (root / "来源.txt").unlink(missing_ok=True)           # 「来源.txt」最后才写：取到一半断了，下次就知道这份不完整（见 extracted）
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    n = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = Path(info.filename).parts
            if "server" not in parts or info.is_dir():
                continue
            rel_parts = parts[parts.index("server") + 1:]
            if not rel_parts or any(p in ("..", "") for p in rel_parts):
                continue
            out = target.joinpath(*rel_parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            n += 1
    if n == 0:
        raise OSError("包里没有 server 文件夹")
    note = ""
    if not has_rainbow(target):
        with zipfile.ZipFile(zip_path) as z:
            src = next((i for i in z.infolist() if not i.is_dir() and i.filename.replace("\\", "/").endswith("StreamingAssets/Datas/rainbow.json")
                        and i.file_size >= RAINBOW_MIN), None)
            if src is not None:
                out = target / RAINBOW_REL
                out.parent.mkdir(parents=True, exist_ok=True)
                with z.open(src) as f_in, open(out, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out)
                note = f"补上：{RAINBOW_REL.as_posix()}（从同一个包里的 {src.filename} 取的，模拟程序反哈希数据库要用，server 文件夹里没带）\n"
    (root / "来源.txt").write_text(f"PCRCalculator {rel.tag}\n来源：{rel.asset_url}\n源码：{SOURCE_URL}\n许可证：{LICENSE_NAME}"
                                  f"（{LICENSE_URL.format(tag=rel.tag)}）\n下载时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
                                  "新龙娘pcr 原样使用这个程序，没有改动。\n" + note, encoding="utf-8")
    if license_text:
        (root / "LICENSE.txt").write_text(license_text, encoding="utf-8")
    return target


def extracted(rel: Release) -> Path | None:
    """这一版以前已经下载、取出来过（体检没过、或者装到一半关掉了）：server 文件夹完整就直接用，不再下载一遍。
    完整 = 里面有模拟程序、旁边写了「来源.txt」（取出的最后一步才写它）。"""
    from longniang_pcr.sim.server import find_exe
    root = home() / "versions" / rel.version
    folder = root / "server"
    return folder if (root / "来源.txt").is_file() and find_exe(folder) is not None else None


def has_rainbow(server: Path) -> bool:
    """这个 server 文件夹里有没有反哈希用的对照表（模拟程序从零下载数据库时要用）。"""
    try:
        return (Path(server) / RAINBOW_REL).stat().st_size >= RAINBOW_MIN
    except OSError:
        return False


def import_server(info):
    """外部安装只作为导入来源，之后运行程序目录内的副本。"""
    from longniang_pcr.sim.server import find_exe

    if info.folder.is_relative_to(paths.PROJECT_ROOT):
        return info
    signature = sha256(f"{info.folder}|{info.identity}".encode()).hexdigest()[:16]
    version = version_of(info.folder) or "local"
    dest = home() / "imports" / version / signature / "server"
    if copied := find_exe(dest):
        return copied
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "server"
        shutil.copytree(info.folder, stage)
        reuse_local_resources(stage, info.folder)
        try:
            stage.rename(dest)
        except FileExistsError:
            if not find_exe(dest):
                raise
    copied = find_exe(dest)
    if copied is None:
        raise OSError("导入的模拟程序不完整")
    return copied


def reuse_local_resources(server: Path, source_server: Path | None = None) -> None:
    """补齐完整 Windows 发行包中只随客户端附带的初始化资源。"""
    assets = Path("StreamingAssets")
    client = (source_server or server).parent / "PCRGuildCalculator_Data" / assets
    required = ((Path("Datas/rainbow.json"), RAINBOW_MIN), (Path("AB/all_battleunit_170301.unity3d"), 1))
    for rel, min_size in required:
        source, target = client / rel, server / "Data" / assets / rel
        if target.is_file() and target.stat().st_size >= min_size:
            continue
        if not source.is_file() or source.stat().st_size < min_size:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as out:
            tmp = Path(out.name)
        try:
            shutil.copyfile(source, tmp)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def ensure_rainbow(server: Path, tag: str, progress: Callable[[int, int], None] | None = None, timeout: float = 60.0,
                   url: str = "") -> str:
    """server 文件夹里缺对照表时，从 PCRCalculator 官方仓库同一个版本（tag）里下载这一个文件放进去（只连 GitHub）。
    返回做了什么（一句话）；下不下来、内容不对抛 OSError。已经有了就什么都不做。"""
    if has_rainbow(server):
        return ""
    url = url or RAINBOW_RAW.format(tag=tag)
    out = Path(server) / RAINBOW_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    got = 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:    # noqa: S310  只连 GitHub
            total = int(r.headers.get("Content-Length") or 0)
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
        data = json.loads(part.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not data or got < RAINBOW_MIN:
            raise ValueError("内容不对")
    except (OSError, ValueError, urllib.error.URLError) as e:
        part.unlink(missing_ok=True)
        raise OSError(f"没能补上模拟程序反哈希用的对照表（{url}）：{e}") from None
    part.replace(out)
    return f"从官方仓库（{tag}）补上了模拟程序反哈希用的对照表（{got / 1e6:.0f} MB）"


# ---------------------------------------------------------------- 体检
HEALTH_QUEST = 770531601                                  # 难度 5 第五层首领「奇美拉」：这一关只有首领一个敌人
HEALTH_TEAM = (105801, 100101, 100301, 104401, 103601)    # 佩可莉姆、日和莉、怜、伊莉亚、镜华：黎明界 NPC 表里都有，都会打人
HEALTH_SKIP_ROLES = frozenset({"治疗型", "增益型"})        # 补人时不要的：只奶、只加增益的，可能一下都不打


def health_request(gd: Any) -> list[Any]:
    """体检用的固定战斗：5 个黎明界 NPC（佩可莉姆、日和莉、怜、伊莉亚、镜华）打难度 5 第五层的奇美拉（没有遗物），要每一下命中的记录。
    这一关只有首领一个敌人，打出去的每一下都落在首领身上，"打到首领的命中记录"只要模拟程序正常就一定有。
    （2026-12-04 之前是可可萝（公主）单人打厄勒克特拉夫人：她是治疗型、首领前面还有 4 个小怪，
      内测包真跑时 7 秒就被打死、一下都没打到首领，体检永远过不了，改成这样。）
    游戏资料里没有这一关：换成敌人最少的首领关。这几个人缺了：按编号补（先补 NPC 表里有的），不要治疗型、增益型。"""
    from longniang_pcr.sim.request import Battle
    if HEALTH_QUEST in gd.quests:
        quest = HEALTH_QUEST
    else:
        quest = min((q for q in gd.quests.values() if q.kind == "boss"), key=lambda q: (len(q.enemies), q.id)).id

    def usable(u: int) -> bool:
        unit = gd.units.get(u)
        return unit is not None and bool(getattr(unit, "playable", True))

    team = [u for u in HEALTH_TEAM if usable(u)]
    if len(team) < 5:
        rest = [u for u in sorted(gd.units, key=lambda u: (u not in gd.npc, u))
                if u not in team and usable(u) and not HEALTH_SKIP_ROLES & set(getattr(gd.units[u], "roles", ()) or ())]
        team += rest[:5 - len(team)]
    return [Battle(quest, 5, tuple(team), tuple(team), (), 0, 666)]


def health_key(gd: Any) -> str:
    """体检战斗本身的样子（关卡、难度、上场的人、种子）。记结果时一起记下：体检战斗换过，以前的结果就不拿来比。"""
    return "；".join(f"{b.quest}/难度{b.difficulty}/{'、'.join(str(u) for u in b.team)}/种子{b.seed}" for b in health_request(gd))


def health_account(gd: Any) -> Any:
    """体检用的练度：照黎明界的 NPC 表（这份游戏数据里一定有的练度）；NPC 表里没有这个人才用一份固定的。
    （原来一律用 300 级、30 阶的固定练度，可能超出这份数据的上限：2026-12-04 内测包第一次真跑体检没过，改成这样。）"""
    from longniang_pcr.account.store import Account, UnitBuild
    from longniang_pcr.sim.request import npc_build
    acc = Account(source="体检用的练度（黎明界 NPC 表）")
    for b in health_request(gd):
        for u in b.team:
            acc.units[u] = npc_build(gd, u) if u in gd.npc else UnitBuild(u, 200, 5, 20, [5] * 6, [200] * 4, love=8, uniqueEqLv=0)
    return acc


def signature(outcomes: list[Any]) -> list[list[int]]:
    return [[o.result, o.frames, o.damage, o.boss_left if o.boss_left is not None else -1] for o in outcomes]


def _dump_health(sim: Any, gd: Any) -> str:
    """体检没过时，把那一场的请求和模拟程序的原始回答存进 logs/模拟体检.json（排查用；导出排查包会带上 logs）。返回存在哪，没存成返回空。"""
    try:
        from longniang_pcr.sim import request as R
        b = health_request(gd)[0]
        req = R.build(b, health_account(gd), gd, hits=True)
        raw = sim._post([req], timeout=120.0)
        q = gd.quests.get(b.quest)
        main = getattr(q, "main", None)
        out = paths.logs_dir() / "模拟体检.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"quest": b.quest, "boss_ids": [getattr(main, "id", None), getattr(main, "unit", None)],
                                   "request": req, "response": raw}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return str(out)
    except Exception:  # noqa: BLE001 —— 只是排查用的，存不成不影响别的
        return ""


def health_check(sim: Any, tag: str) -> dict[str, Any]:
    """对一个已经准备好的模拟程序跑体检。返回 {ok, changed, message, signature}；结果按版本记下来，下一版拿来比。"""
    from longniang_pcr.sim.simulator import SimDown
    gd = sim.gamedata
    if gd is None:
        return {"ok": False, "changed": False, "message": "没有游戏资料，体检没法拼请求", "signature": []}
    try:
        outs = sim.run(health_request(gd), health_account(gd), boss_hp=True, use_cache=False)
    except SimDown as e:
        return {"ok": False, "changed": False, "message": f"接口不能用：{e}", "signature": []}
    bad = [o for o in outs if not o.ok]
    if bad:
        return {"ok": False, "changed": False, "message": f"模拟程序说算不了：{bad[0].message}", "signature": []}
    if any(o.frames <= 0 or o.boss_hp is None for o in outs):
        o = next(o for o in outs if o.frames <= 0 or o.boss_hp is None)
        what = "、".join(x for x, miss in (("战斗的帧数", o.frames <= 0), ("打到首领的命中记录", o.boss_hp is None)) if miss)
        where = _dump_health(sim, gd)
        return {"ok": False, "changed": False, "signature": [],
                "message": f"返回里少了要用的字段：{what}（结果 {o.result}，{o.frames} 帧，总伤害 {o.damage}）" + (f"；这一场的请求和回答存在 {where}" if where else "")}
    sig = signature(outs)
    key = health_key(gd)
    book = _read(home() / "health.json")
    if book.get("battle") != key:         # 体检战斗换过（或者是第一次）：以前记的不是这一场的结果，不拿来比
        book = {"battle": key}
    last_tag = book.get("last_tag")
    before = (book.get("results") or {}).get(last_tag) if last_tag and last_tag != tag else None
    changed = before is not None and before != sig
    book.setdefault("results", {})[tag] = sig
    book["last_tag"] = tag
    _write(home() / "health.json", book)
    msg = "体检通过" + ("：结果和上一版不一样（它的算法或数据更新了，旧的缓存不再用，训练数据要重训）" if changed
                     else "：结果和上一版一样" if before is not None else "")
    return {"ok": True, "changed": changed, "message": msg, "signature": sig}

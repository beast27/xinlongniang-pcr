"""独立刷开局与自动打图共用的账号刷图流程。"""
from __future__ import annotations

from itertools import count
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from typing import Any, Callable

from longniang_pcr import paths
from longniang_pcr.maze import opening_account
from longniang_pcr.maze.options import RunOptions, opening_bosses
from longniang_pcr.ops.stop import StopFlag
from longniang_pcr.ui import console

REVISION = "da44af773c03064f22b56c06288e9f9a93dea695"
DIFFICULTY = 5
CAPTCHA_WAIT_SECONDS = 120
ACCOUNT_ENV = "LNPCR_OPENING_ACCOUNT_ID"
MAP_ENV = "LNPCR_OPENING_MAP_FILE"
TYPES = dict(start=1, normal=2, extreme=3, mark=4, event=5, relic=6, shop=7, boss=8)
LABELS = dict(zip(TYPES.values(), ("起点", "普通", "极难", "角色", "事件", "遗物", "商店", "首领")))
FLEX = {"遗物": TYPES["relic"], "事件": TYPES["event"], "商店": TYPES["shop"]}
PERFECT = {
    1: ("start", "normal", "mark", "normal", "mark", "relic"),
    2: ("start", "mark", "normal", "relic shop", "extreme", "mark", "relic"),
    3: ("start", "normal", "relic event", "mark", "extreme", "shop", "boss"),
    4: ("start", "mark", "extreme", "event", "extreme", "normal", "mark", "shop"),
    5: ("start", "normal", "relic event", "extreme", "relic", "extreme", "shop", "boss"),
}


class OpeningError(Exception):
    pass


def load_login(revision: str | None = None) -> opening_account.Login:
    try:
        return opening_account.load(revision or os.environ.get(ACCOUNT_ENV) or None)
    except (OSError, ValueError) as exc:
        raise OpeningError("无法读取任务使用的 B 服账号，请确认已保存并选中账号后重试。") from exc


def installation() -> Path:
    return paths.runtime_dir() / "opening-autopcr"


def worker_python() -> Path:
    python = Path(sys.executable)
    return python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python


def package_dir() -> Path:
    return installation() / "packages"


def source_dir() -> Path:
    return installation() / f"autopcr-{REVISION}"


def installed() -> bool:
    return (package_dir().is_dir() and (installation() / (REVISION + ".ready")).is_file()
            and (source_dir() / "autopcr" / "core" / "pcrclient.py").is_file())


def preflight(opts: RunOptions, enemies: dict, maze_difficulty: int | None = None, *,
              require_installed: bool = True) -> None:
    if maze_difficulty is not None and maze_difficulty != DIFFICULTY:
        raise OpeningError(f"刷开局固定使用难度 {DIFFICULTY}，请核对迷宫设置中的难度。")
    choices = opening_bosses(enemies)
    for area in (3, 5):
        key = f"opening_boss{area}"
        if set(getattr(opts, key)) - set(choices[key]):
            raise OpeningError(f"区域 {area} 有无法识别的首领选项。")
    if not opening_account.credentials_path().is_file():
        raise OpeningError("刷开局需要登录。请先在「刷开局」里保存账号和密码。")
    if require_installed and not installed():
        raise OpeningError("刷开局依赖安装未完成，请查看本次准备日志。")


def find_routes(blocks: list, opts: RunOptions, targets: dict[int, set[int]],
                boss_id: Callable[[int], int | None]) -> tuple[dict[int, list], str]:
    """每层从起点沿服务器给的连线向前找，所选格必须同在一条可走通的路上。"""
    by_area = {}
    for block in blocks:
        by_area.setdefault(block.area, {})[block.block_id] = block
    routes = {}
    for area, pattern in PERFECT.items():
        nodes = by_area.get(area, {})
        if not nodes:
            raise OpeningError(f"没有收到区域 {area} 的地图，已保留当前开局。")
        last = max(block.column for block in nodes.values())
        rules = {}
        if opts.opening_perfect:
            if last != len(pattern):
                return {}, f"区域 {area} 的列数与完美开局要求不同"
            rules = {col: {TYPES[kind] for kind in allowed.split()}
                     for col, allowed in enumerate(pattern, 1)}
        elif area == 1 and opts.opening_dual:
            rules = {3: {TYPES["mark"]}, 5: {TYPES["mark"]}}
        selected = opts.opening_area2 if area == 2 else opts.opening_area35 if area in (3, 5) else "任意"
        if selected != "任意":
            rules[4 if area == 2 else 3] = {FLEX[selected]}
        if rules and max(rules) > last:
            return {}, f"区域 {area} 缺少指定的格子"
        bosses = targets.get(area, set())

        def visit(block):
            if block.column in rules and block.block_type not in rules[block.column]:
                return None
            if block.column == last:
                if area in (3, 5) and block.block_type != TYPES["boss"]:
                    return None
                if bosses:
                    unit = boss_id(block.quest_id)
                    if unit is None:
                        raise OpeningError(f"无法识别区域 {area} 的首领，已保留当前开局。")
                    if unit not in bosses:
                        return None
                return [block]
            for following in block.next_block_id_list or []:
                next_block = nodes.get(following)
                if next_block is not None and next_block.column == block.column + 1:
                    route = visit(next_block)
                    if route:
                        return [block, *route]
            return None

        for start in nodes.values():
            if start.column == 1 and start.block_type == TYPES["start"]:
                route = visit(start)
                if route:
                    routes[area] = route
                    break
        else:
            return {}, f"区域 {area} 没有符合条件的可达路线"
    return routes, ""


async def reroll(client: Any, top: Any, guild: int, opts: RunOptions, targets: dict[int, set[int]],
                 boss_id: Callable, stop: StopFlag, say: Callable, *, until_match: bool = False,
                 matched: Callable[[Any], None] | None = None) -> bool:
    stop.check()
    status = await top()
    cleared = [x.difficulty for x in status.guild_cleared_difficulty_list or [] if x.difficulty is not None]
    unlocked = max(cleared, default=0) + 1
    if DIFFICULTY > unlocked:
        raise OpeningError(f"该账号只解锁到难度 {unlocked}。")
    if status.enter_id and not opts.opening_replace:
        raise OpeningError("游戏里已有一局，已保留。可选择「接着打」，或允许放弃已有的一局后重试。")

    async def retire(enter_id):
        stop.check()
        await client.labyrinth_retire(enter_id)
        stop.check()
        if (await top()).enter_id:
            raise OpeningError("服务器仍显示有进行中的迷宫，已停止重开。")

    if status.enter_id:
        say("  正在无报酬撤退已有的一局。")
        await retire(status.enter_id)
    for attempt in count(1):
        stop.check()
        say(f"  刷开局第 {attempt} 次。" if until_match else f"  刷开局第 {attempt}/{opts.opening_tries} 次。")
        console.progress(restarts=attempt - 1)
        entered = await client.labyrinth_enter(guild, DIFFICULTY)
        stop.check()
        if not entered.enter_id or not entered.map_list:
            raise OpeningError("未收到完整开局数据，请查看游戏当前进度。")
        routes, reason = find_routes(entered.map_list, opts, targets, boss_id)
        if routes:
            if matched is not None:
                matched(entered)
            say("  已命中，服务器已保留这一局。")
            for area, route in routes.items():
                tiles = " → ".join(LABELS.get(block.block_type, "未知") for block in route[1:])
                say(f"    区域 {area}　{tiles}")
            return True
        say(f"    {reason}。")
        if not until_match and attempt >= opts.opening_tries:
            say("  达到尝试上限，最后一局已保留。")
            return False
        if until_match and attempt % opts.opening_tries == 0:
            say(f"  已尝试 {attempt} 次，继续刷取。")
        await retire(entered.enter_id)


def map_payload(entered: Any, guild: str, profile: str, revision: str) -> dict:
    blocks = [{"id": b.block_id, "area": b.area, "col": b.column, "row": b.row,
               "type": int(b.block_type), "quest": b.quest_id, "next": list(b.next_block_id_list or []),
               "changed": int(b.ChangeBlockType) if b.ChangeBlockType is not None else None,
               "visited": b.is_visited, "last": b.IsAreaLastPoint} for b in entered.map_list]
    return {"version": 1, "enter_id": entered.enter_id, "profile": profile, "revision": revision,
            "guild": guild, "difficulty": DIFFICULTY, "blocks": blocks}


def run_worker(opts: RunOptions, guild: str, stop: StopFlag, *, until_match: bool = False,
               account_revision: str | None = None, snapshot: dict | None = None) -> bool:
    """凭据由子进程从 DPAPI 读取，父进程负责取消和超时。"""
    script = paths.PROJECT_ROOT / "tools" / "opening.py"
    args = [str(worker_python()), str(script), "--worker", guild, *opts.to_args()]
    if until_match:
        args.append("--until-match")
    env = dict(paths.portable_env(), PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    stop.check()
    env[ACCOUNT_ENV] = account_revision or load_login().revision
    env.pop(MAP_ENV, None)
    with ExitStack() as stack:
        if snapshot is not None:
            folder = stack.enter_context(TemporaryDirectory(prefix="opening-map-", dir=paths.tmp_dir()))
            result_file = Path(folder) / "map.json"
            env[MAP_ENV] = str(result_file)
        proc = stack.enter_context(subprocess.Popen(args, env=env, stdin=subprocess.PIPE,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)))
        deadline = None if until_match else time.monotonic() + 180 + CAPTCHA_WAIT_SECONDS + 25 * opts.opening_tries
        try:
            while proc.poll() is None:
                if deadline is not None and time.monotonic() >= deadline:
                    raise OpeningError("刷开局连接超时，请查看游戏当前进度。")
                stop.sleep(0.15)
            stop.check()
            if proc.returncode == 0 and snapshot is not None:
                from longniang_pcr import profiles
                try:
                    data = json.loads(result_file.read_text(encoding="utf-8"))
                    if (data.get("version") == 1 and data.get("profile") == profiles.current().key
                            and data.get("revision") == env[ACCOUNT_ENV] and data.get("guild") == guild
                            and data.get("difficulty") == DIFFICULTY and data.get("enter_id")):
                        data.pop("revision")
                        snapshot.update(data)
                except (OSError, ValueError, AttributeError):
                    pass
            return proc.returncode == 0
        finally:
            if proc.poll() is None:
                proc.terminate()

"""安装独立的 AutoPCR 运行环境，或启动刷开局。"""
from __future__ import annotations

import asyncio
import logging
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr import config, paths, profiles
from longniang_pcr.maze import guilds, opening, opening_account
from longniang_pcr.maze.options import RunOptions, load_enemies
from longniang_pcr.ops.stop import HotkeyWatcher, StopFlag, Stopped
from longniang_pcr.ui import console
from tools.opening_verification import verify_in_browser

AUTOPCR_FILES = (
    "LICENSE",
    "autopcr/__init__.py",
    "autopcr/constants.py",
    "autopcr/core/__init__.py",
    "autopcr/core/apiclient.py",
    "autopcr/core/base.py",
    "autopcr/core/datamgr.py",
    "autopcr/core/misc.py",
    "autopcr/core/pcrclient.py",
    "autopcr/core/sdkclient.py",
    "autopcr/core/sessionmgr.py",
    "autopcr/db/assetmgr.py",
    "autopcr/db/constdata.py",
    "autopcr/db/database.py",
    "autopcr/db/dbmgr.py",
    "autopcr/db/methods.py",
    "autopcr/db/models.py",
    "autopcr/model/common.py",
    "autopcr/model/custom.py",
    "autopcr/model/enums.py",
    "autopcr/model/error.py",
    "autopcr/model/handlers.py",
    "autopcr/model/modelbase.py",
    "autopcr/model/models.py",
    "autopcr/model/requests.py",
    "autopcr/model/responses.py",
    "autopcr/model/sdkrequests.py",
    "autopcr/sdk/bsgamesdk.py",
    "autopcr/sdk/rsacr.py",
    "autopcr/sdk/sdkclients.py",
    "autopcr/sdk/validator.py",
    "autopcr/util/aiorequests.py",
    "autopcr/util/freqlimiter.py",
    "autopcr/util/linq.py",
    "autopcr/util/logger.py",
    "autopcr/util/pcr_data.py",
    "data/extraDrops.json",
    "data/rainbow.json",
)


def setup() -> None:
    if opening.installed():
        return
    if sys.version_info[:2] != (3, 12):
        raise opening.OpeningError("请通过「新龙娘pcr.exe」准备刷开局运行环境。")
    root = opening.installation()
    root.mkdir(parents=True, exist_ok=True)
    revision = opening.REVISION
    source = opening.source_dir()
    if not source.is_dir():
        print("  正在准备刷开局需要的登录及地图资料……", flush=True)
        with TemporaryDirectory(dir=root) as staging:
            target = Path(staging) / source.name
            base_url = f"https://raw.githubusercontent.com/cc004/autopcr/{revision}"
            for filename in AUTOPCR_FILES:
                file = target / filename
                file.parent.mkdir(parents=True, exist_ok=True)
                with urlopen(f"{base_url}/{filename}", timeout=40) as response, file.open("wb") as output:
                    shutil.copyfileobj(response, output)
            target.rename(source)
    (source / "cache" / "db").mkdir(parents=True, exist_ok=True)
    print("  正在准备刷开局的 Python 依赖……", flush=True)
    packages = opening.package_dir()
    env = paths.portable_env()
    # 只安装游戏客户端与数据库所用的包。人工验证页由本程序提供。
    subprocess.run([str(opening.worker_python()), "-m", "pip", "install", "--disable-pip-version-check",
                    "--no-cache-dir", "--upgrade", "--target", str(packages),
                    "setuptools", "msgpack~=1.0.8", "pycryptodome>=3.20,<4", "requests>=2.32,<3",
                    "pydantic>=2.11,<3", "UnityPy~=1.10.1", "SQLAlchemy>=2.0,<2.1"], check=True, env=env)
    subprocess.run([str(opening.worker_python()), "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); "
                    "from autopcr.core.pcrclient import pcrclient; from autopcr.sdk.sdkclients import bsdkclient",
                    str(packages)], cwd=source, check=True, env=env)
    (root / (revision + ".ready")).touch()
    print("  刷开局准备完成。")


def normalize_name(value: str) -> str:
    return "".join(value.replace("‧", "·").split())


async def worker(opts: RunOptions, guild_name: str, enemies: dict, stop: StopFlag, *, until_match: bool = False,
                 account_revision: str | None = None) -> bool:
    logging.disable(logging.CRITICAL)
    os.environ["AUTOPCR_SERVER_DEBUG_LOG"] = "false"
    root = opening.source_dir()
    (root / "cache" / "db").mkdir(parents=True, exist_ok=True)
    sys.path[:0] = [str(root), str(opening.package_dir())]
    from autopcr.core.apiclient import NetworkException
    from autopcr.core.pcrclient import pcrclient
    from autopcr.core.sdkclient import account, platform
    from autopcr.db.database import db
    from autopcr.model.models import LabyrinthEnterRequest, LabyrinthRetireRequest, LabyrinthTopRequest
    from autopcr.sdk.bsgamesdk import captch
    from autopcr.sdk.sdkclients import bsdkclient

    loop = asyncio.get_running_loop()
    login_timeout = asyncio.timeout(150)
    verification_left = opening.CAPTCHA_WAIT_SECONDS

    async def verify_captcha(*_args):
        nonlocal verification_left
        stop.check()
        if verification_left <= 0:
            raise opening.OpeningError("等待 B 服人工验证超时，请重新开始刷开局。")
        try:
            challenge = await captch()
        except Exception as exc:
            raise opening.OpeningError("无法取得 B 服人工验证，请检查网络后重试。") from exc
        stop.check()
        network_deadline = login_timeout.when()
        assert network_deadline is not None
        started = loop.time()
        login_timeout.reschedule(network_deadline + verification_left)
        try:
            return await verify_in_browser(challenge, stop, verification_left)
        finally:
            # 两个登录阶段共用等待额度，人工操作不占用网络请求的时间。
            elapsed = loop.time() - started
            verification_left -= elapsed
            if not login_timeout.expired():
                login_timeout.reschedule(network_deadline + elapsed)

    class OpeningClient(pcrclient):
        async def _request_internal(self, request):
            if not isinstance(request, (LabyrinthEnterRequest, LabyrinthRetireRequest, LabyrinthTopRequest)):
                return await super()._request_internal(request)
            # 在 AutoPCR 默认重试层以内处理，耗尽时改抛 OpeningError，避免再重试一轮。
            retry_limit = 3
            for retry in range(retry_limit + 1):
                stop.check()
                try:
                    return await super()._request_internal(request)
                except NetworkException as exc:
                    if retry == retry_limit:
                        raise opening.OpeningError(
                            f"刷开局请求（{request.url}）遇到网络异常，重试 {retry_limit} 次后仍失败。请检查网络环境。"
                        ) from exc

    login = opening.load_login(account_revision)
    sdk = bsdkclient(account(login.username, login.password, platform.Android), captchaVerifier=verify_captcha)
    client = OpeningClient(sdk)
    client.session.auto_relogin = False

    async def login_in_memory():
        stop.check()
        if login.session is not None:
            print("  B 服需要重新登录。", flush=True)
        uid, access_key = await sdk.login()
        client.session._sdkaccount = {"uid": uid, "access_key": access_key}

    # 沿用 AutoPCR 的游戏会话校验，避免上游把 SDK 登录令牌写成明文。
    client.session._bililogin = login_in_memory
    with TemporaryDirectory(dir=paths.tmp_dir()) as token_dir:
        client.session.cacheDir = token_dir
        print(f"  登录 B 服并读取黎明界地图。公会 {guild_name}，难度 {opening.DIFFICULTY}。", flush=True)
        if login.session is not None:
            client.session._sdkaccount = login.session
            print("  正在向 B 服确认已保存的登录状态。", flush=True)
        try:
            async with login_timeout:
                await client.login()
        except Exception as exc:
            stop.check()
            detail = exc if isinstance(exc, opening.OpeningError) else exc.__context__
            notice = (str(detail) if isinstance(detail, opening.OpeningError) else
                      "B 服登录或游戏数据加载失败。请核对账号密码及网络，或查看游戏是否正在维护。")
            raise opening.OpeningError(notice) from exc
        stop.check()
        token = client.session._sdkaccount
        if token is not None and token != login.session:
            try:
                opening_account.save_session(login, token)
            except OSError:
                print("  未能保存本次登录状态，下次刷开局可能需要重新登录。", flush=True)
        print("  B 服登录成功，继续读取黎明界地图。", flush=True)
        if not client.data.is_quest_cleared(11065001):
            raise opening.OpeningError("这个账号尚未解锁黎明界。")
        guild = next((key for key, row in db.labyrinth_enter_guild.items()
                      if guilds.canon(row.guild_name) == guild_name), None)
        if guild is None:
            raise opening.OpeningError("游戏资料中找不到所选公会。")
        targets = {}
        for area in (3, 5):
            names = {normalize_name(name): key for key, name in db.labyrinth_boss_info.get(area, {}).items()}
            for name in getattr(opts, f"opening_boss{area}"):
                row = enemies[name]
                aliases = [name, row.get("jp", ""), *row.get("alias", ())]
                ids = {names[normalize_name(alias)] for alias in aliases if normalize_name(alias) in names}
                if not ids:
                    raise opening.OpeningError(f"游戏资料中找不到区域 {area} 首领「{name}」。")
                targets.setdefault(area, set()).update(ids)

        def boss_id(quest_id):
            quest = db.labyrinth_quest_data.get(quest_id)
            wave = db.labyrinth_wave_group_data.get(quest.wave_group_id) if quest else None
            if wave is not None:
                enemies_in_wave = (db.labyrinth_enemy_parameter.get(key) for key in wave.get_enemy_ids())
                boss = max((row for row in enemies_in_wave if row), key=lambda row: row.hp, default=None)
                return boss.unit_id if boss else None
            return None

        async def top():
            return await client.request(LabyrinthTopRequest())

        def matched(entered):
            path = Path(os.environ[opening.MAP_ENV])
            try:
                data = opening.map_payload(entered, guild_name, profiles.current().key, login.revision)
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except (OSError, TypeError, ValueError, AttributeError) as exc:
                print(f"  开局地图未能交给主流程（{type(exc).__name__}），将使用屏幕地图。", flush=True)

        return await opening.reroll(client, top, guild, opts, targets, boss_id, stop, print, until_match=until_match,
                                    matched=matched if os.environ.get(opening.MAP_ENV) else None)


def main(argv: list[str]) -> int:
    console.setup()
    stop = StopFlag()
    watcher = HotkeyWatcher(stop, str(config.load().get("stop_key", "F12"))).start()
    try:
        if argv == ["--install"]:
            setup()
            return 0
        as_worker = argv[:1] == ["--worker"]
        worker_args = argv[2:] if as_worker else argv
        until_match = as_worker and "--until-match" in worker_args
        opts, rest = RunOptions.from_args([arg for arg in worker_args if arg != "--until-match"] if until_match else worker_args)
        if rest:
            raise opening.OpeningError("刷开局收到未知参数。")
        enemies = load_enemies(paths.PROJECT_ROOT / "data")
        opening.preflight(opts, enemies, require_installed=False)
        stop.check()
        setup()                    # 第一次真正用「刷开局」时才准备依赖与资料（已准备好会立即返回）
        stop.check()
        opening.preflight(opts, enemies)
        if as_worker:
            guild = guilds.canon(argv[1]) if len(argv) > 1 else None
            if guild is None:
                raise opening.OpeningError("无法识别当前任务的公会。")
            # 父任务被强制结束时，管道会关闭，已发出的请求完成后也不会继续重开。
            def watch_parent():
                os.read(sys.stdin.fileno(), 1)
                stop.set("上级任务结束")

            Thread(target=watch_parent, daemon=True).start()
            return 0 if asyncio.run(worker(opts, guild, enemies, stop, until_match=until_match,
                                           account_revision=os.environ.get(opening.ACCOUNT_ENV) or None)) else 1
        guild = opts.queue[0][0]
        if guild == guilds.SCORE:
            book = guilds.GuildBook(profiles.current().guilds)
            guild, why = book.pick_for_score()
            print(f"  {why}。")
        if opening.run_worker(opts, guild, stop):
            print("  请在游戏里重新打开黎明界，点击「出发」进入保留的一局。")
            return 0
        return 1
    except (Stopped, KeyboardInterrupt):
        print("  已停止。请在游戏里查看当前进度。")
        return 1
    except opening.OpeningError as exc:
        print(f"  × {exc}")
        return 1
    except Exception as exc:
        print(f"  × 刷开局组件出错（{type(exc).__name__}）。请查看网络或游戏里的当前进度。")
        return 1
    finally:
        watcher.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

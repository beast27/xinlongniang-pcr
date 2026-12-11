"""在可操作的地图上保存本局进度，续打时核对地图和计数。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from typing import Any

from longniang_pcr.maze import guilds
from longniang_pcr.maze.loop import Ctx
from longniang_pcr.ops.vision.tiles import COL_DX
from longniang_pcr.ui import console

MAP_COUNTERS = ("chars", "relics", "chests", "coins")


def _path(ctx: Ctx) -> Path:
    return ctx.log.dir.parent.parent / "maze_resume.json"


def discard(ctx: Ctx) -> None:
    try:
        _path(ctx).unlink(missing_ok=True)
    except OSError as error:
        ctx.log.say(f"      未能清理旧的续打记录：{error}")


def map_key(view: Any, hud: dict[str, int | None]) -> dict[str, Any]:
    anchor = min(tile.x for tile in view.reachable)
    cells = sorted({(round((tile.x - anchor) / COL_DX), tile.ly, tile.kind or tile.label or "", tile.glow)
                    for tile in view.tiles if abs(tile.x - anchor) < 3 * COL_DX})
    return {"area": view.area, "cells": [list(cell) for cell in cells],
            "counters": {key: hud.get(key) for key in MAP_COUNTERS if hud.get(key) is not None}}


def _glow(key: dict) -> set[tuple]:
    return {(column, row) for column, row, _kind, glowing in key["cells"] if glowing}


def same_map(saved: dict, current: dict) -> bool:
    if saved["area"] != current["area"] or not _glow(saved) or _glow(saved) != _glow(current):
        return False
    left, right = saved["counters"], current["counters"]
    common = left.keys() & right.keys()
    if not {"chars", "relics"} <= common or any(left[k] != right[k] for k in common):
        return False
    left_cells = {(c, r): kind for c, r, kind, _ in saved["cells"]}
    right_cells = {(c, r): kind for c, r, kind, _ in current["cells"]}
    if current["area"] == 5 and {"chars", "relics", "chests", "coins"} <= common:
        # 最终首领前的视野可能只剩相邻两格，用全部四项地图计数交叉确认。
        if left_cells == right_cells and any(right_cells.get(p) == "boss" for p in _glow(current)):
            return True
    shared = left_cells.keys() & right_cells.keys()
    known = [(left_cells[p], right_cells[p]) for p in shared if left_cells[p] and right_cells[p]]
    return len(shared) >= 4 and len(known) >= (2 if len(common) >= 3 else 4) and all(a == b for a, b in known)


def restore(ctx: Ctx, key: dict) -> None:
    s = ctx.state
    if not s.took_over or ctx.services.get("resume_checked") or not same_map(key, key):
        return
    ctx.services["resume_checked"] = True
    try:
        data = json.loads(_path(ctx).read_text(encoding="utf-8"))
        if data.get("settlement"):
            return
        saved_guild = guilds.canon(data["guild"])
        if data["version"] not in (1, 2) or not saved_guild or not same_map(data["map"], key):
            ctx.log.say("      续打记录与当前地图或计数不一致，无法接续之前的计分。")
            ctx.log.event("resume_checkpoint_mismatch", area=key["area"])
            return
        moves, area_moves = list(data["moves"]), list(data["area_moves"])
        wins, score_wins = dict(data["wins"]), dict(data["score_wins"])
        losses, bosses = int(data["losses"]), list(data["bosses"])
        history_unseen = bool(data["history_unseen"])
        col = int(data.get("col", len(area_moves)))
        ly = data.get("cur_ly")
    except FileNotFoundError:
        return
    except (OSError, TypeError, ValueError, KeyError) as error:
        ctx.log.say(f"      续打记录读不了：{error}")
        return
    s.guild = saved_guild
    s.moves, s.area_moves, s.wins, s.score_wins = moves, area_moves, wins, score_wins
    s.losses, s.bosses, s.history_unseen = losses, bosses, history_unseen
    s.col, s.cur_ly = max(0, col), ly if isinstance(ly, int) else None
    if isinstance(data.get("game_id"), str) and data["game_id"]:
        s.game_id = data["game_id"]
    if isinstance(data.get("game_at"), (int, float)):
        s.game_at = data["game_at"]
    played = data.get("played_seconds")
    if isinstance(played, (int, float)) and played >= 0:
        s.played_before = played
    if isinstance(data.get("defeated_bosses"), dict):
        s.defeated_bosses = {int(area): name for area, name in data["defeated_bosses"].items()
                             if area in ("3", "5") and isinstance(name, str)}
    ctx.log.event("resume_checkpoint", area=key["area"], moves=len(s.moves), score_wins=s.score_wins,
                  from_start=not s.history_unseen)
    ctx.log.say(f"      核对了同一局地图，已恢复 {len(s.moves)} 格和战斗计数。"
                + ("本局开头仍无记录，无法完整估分。" if s.history_unseen else "本局分数线继续生效。"))
    console.progress(guild=s.guild, wins=sum(s.wins.values()), losses=s.losses)


def save(ctx: Ctx, key: dict) -> None:
    s = ctx.state
    if s.ended or s.retreat or s.cleared or not same_map(key, key):
        return
    data = {"version": 2, "guild": s.guild, "map": key, "moves": s.moves, "area_moves": s.area_moves,
            "col": s.col, "cur_ly": s.cur_ly,
            "wins": s.wins, "score_wins": s.score_wins, "losses": s.losses, "bosses": s.bosses,
            "history_unseen": s.history_unseen, "game_id": s.game_id, "game_at": s.game_at, "defeated_bosses": s.defeated_bosses}
    if s.game_started and (not s.took_over or s.played_before is not None):
        data["played_seconds"] = (s.played_before or 0) + time.monotonic() - s.game_started
    _write(ctx, data)


def save_settlement(ctx: Ctx, *, recorded: bool = False) -> None:
    s = ctx.state
    _write(ctx, {"version": 2, "settlement": True, "recorded": recorded or s.settlement_recorded,
                 "game_id": s.game_id, "guild": s.guild, "actual_score": s.actual_score,
                 "page": s.last_page, "game_at": s.game_at,
                 "chars": s.hud.chars, "relics": s.hud.relics, "inventory": s.settlement_relics,
                 "initial_gold_chests": s.initial_gold_chests,
                 "bosses": s.defeated_bosses, "partial": s.took_over and s.played_before is None,
                 "seconds": (s.played_before or 0) + (time.monotonic() - s.game_started if s.game_started else 0)})


def _settlement(ctx: Ctx) -> dict:
    try:
        data = json.loads(_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("settlement") and isinstance(data.get("game_id"), str) else {}


def has_settlement(ctx: Ctx) -> bool:
    return bool(_settlement(ctx))


def restore_settlement(ctx: Ctx) -> None:
    s = ctx.state
    # RESULT 可以是后来打完的另一局。分数或停在 RESULT 本身都不能证明是旧局。
    # 只在直接接手已经记录的收尾页时续用其身份。
    if (not s.took_over or s.cleared or ctx.came_from
            or s.last_page not in ("dlg_chest_result", "dlg_items")):
        return
    data = _settlement(ctx)
    if not data.get("recorded") or data.get("page") != s.last_page:
        return
    s.game_id, s.guild = data["game_id"], data.get("guild", s.guild)
    if isinstance(data.get("game_at"), (int, float)):
        s.game_at = data["game_at"]
    s.settlement_recorded = bool(data.get("recorded"))
    s.actual_score = data.get("actual_score")
    s.hud.chars, s.hud.relics = data.get("chars"), data.get("relics")
    s.settlement_relics = data.get("inventory")
    count = data.get("initial_gold_chests")
    if type(count) is int and 0 <= count <= 24:
        s.initial_gold_chests = count
    s.defeated_bosses = {int(area): name for area, name in (data.get("bosses") or {}).items()}
    if not data.get("partial"):
        s.played_before = data.get("seconds")
    ctx.log.event("settlement_resume", game_id=s.game_id, recorded=s.settlement_recorded, actual=s.actual_score)
    s.cleared = True


def _write(ctx: Ctx, data: dict) -> None:
    path, tmp = _path(ctx), None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as error:
        if not ctx.services.get("resume_write_warned"):
            ctx.log.say(f"      本局续打记录保存失败：{error}")
            ctx.services["resume_write_warned"] = True
    finally:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

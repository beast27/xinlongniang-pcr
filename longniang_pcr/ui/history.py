"""统计页的单局记录，兼容旧版任务摘要和保留下来的战斗记录。"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import datetime
import json
from pathlib import Path
import re

from longniang_pcr.ui import runlog

TRIP = re.compile(r"^\s*第 (\d+) 趟 (.+?)：(.+?)；\d+ 格，赢 .+?，输 \d+ 场；"
                  r"(?:(实得|估分) ([\d,]+)(?: 分)?；)?(\d+) 分钟\s*$", re.M)
INSIDE_PAGES = {"lab_map", "dlg_depart_reward", "dlg_pick3", "dlg_join", "result", "dlg_chest_result"}


def _events(path: Path):
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        pass


def _summaries(text: str) -> dict[int, dict]:
    result = {}
    for number, guild, status, kind, score, minutes in TRIP.findall(text):
        joined_mid_game = guild == "（接手的一局）"
        result[int(number)] = {"guild": None if joined_mid_game else guild, "result": status,
                               "cleared": status == "打通了", "seconds": int(minutes) * 60,
                               "partial": joined_mid_game, "approximate_time": True,
                               "actual_score": int(score.replace(",", "")) if kind == "实得" else None}
    return result


def _boss(row: dict, area: int | None, name: str | None) -> None:
    if name and area in (3, 5):
        row.setdefault("bosses", {})[str(area)] = name


def _lap_observations(project: Path, catalog) -> list[tuple[float, int, dict]]:
    observations = []
    for folder in runlog.lap_dirs(runlog.project_laps(project)):
        if not folder.name.endswith("_maze"):
            continue
        at = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S").timestamp()
        row, number, entered = {}, None, False
        for event in _events(folder / "events.jsonl"):
            kind = event.get("kind")
            if kind == "lap":
                number = event.get("trip")
            elif kind == "see" and event.get("page") in INSIDE_PAGES:
                entered = True
            elif kind in ("hud", "final_score"):
                entered = True
                for key, field in (("chars", "characters"), ("relics", "relics")):
                    if isinstance(event.get(key), int):
                        row[field] = event[key]
            elif kind == "battle_end" and event.get("result") == "win" and event.get("battle") == "boss":
                quest = catalog.quests.get(event.get("quest")) if catalog else None
                _boss(row, event.get("area") or (quest.area if quest else None), event.get("enemy"))
            elif kind == "result_score":
                entered = True
                row.update(cleared=True, result="通关")
                if isinstance(event.get("actual"), int):
                    row["actual_score"] = event["actual"]
            elif kind == "lap_end":
                if isinstance(event.get("seconds"), (int, float)):
                    row["seconds"] = event["seconds"]
                    row["approximate_time"] = False
                if event.get("cleared"):
                    row.update(cleared=True, result="通关")
            elif kind == "game_summary":
                row.update({key: value for key, value in event.items() if key not in ("t", "kind")})
            elif kind in ("halt", "stopped", "crash"):
                row["reason"] = str(event.get("why") or event.get("error") or "运行中断")
        if entered and isinstance(number, int):
            observations.append((at, number, row))
    return observations


def _battle_log(project: Path) -> tuple[list[float], list[dict]]:
    rows = []
    for name in ("battles.1.jsonl", "battles.jsonl"):
        for row in _events(project / "logs" / name):
            if not isinstance(row.get("局"), int):
                continue
            try:
                at = datetime.fromisoformat(row["时间"]).timestamp()
            except (KeyError, TypeError, ValueError):
                continue
            rows.append((at, row))
    rows.sort(key=lambda item: item[0])
    return [at for at, _ in rows], [row for _, row in rows]


def games_for_runs(project: Path, runs: list[dict], catalog=None) -> list[dict]:
    observations = _lap_observations(project, catalog)
    battle_times, battles = _battle_log(project)
    unique: dict[str, tuple[float, int, dict]] = {}
    for run in reversed(runs):
        if run["key"] != "maze":
            continue
        started, ended = int(run["started"]), run["ended"]
        trips = {} if isinstance(run.get("games"), list) else _summaries(run["text"])
        recorded = {row["number"]: row for row in (run.get("games") or []) if isinstance(row, dict)
                    and isinstance(row.get("id"), str) and isinstance(row.get("number"), int)}
        by_trip: dict[int, list[dict]] = {}
        first_battle = {}
        lo, hi = bisect_left(battle_times, started), bisect_right(battle_times, ended)
        for at, fight in zip(battle_times[lo:hi], battles[lo:hi]):
            first_battle.setdefault(fight["局"], at)
            by_trip.setdefault(fight["局"], []).append(fight)
        for at, number, details in observations:
            if started <= at <= ended:
                row = trips.setdefault(number, {"cleared": False, "result": "中断"})
                row.update(details, at=details.get("at", at))
        for number, row in trips.items():
            if number in recorded:
                continue
            fights = by_trip.get(number, [])
            if fights:
                last = fights[-1]
                inventory = last.get("遗物")
                if last.get("加入人数") is not None:
                    row.setdefault("characters", last["加入人数"])
                if isinstance(inventory, list):
                    row.setdefault("relics", len(inventory))
                    if catalog and row["relics"] == len(inventory):
                        row["strength"] = catalog.relic_strength(inventory)
                for fight in fights:
                    if fight.get("结果") is True and fight.get("种类") == "首领战":
                        _boss(row, fight.get("层"), fight.get("敌人"))
            identity = row.get("id") or f"{run['id']}-{number}"
            row.update(id=identity, number=number)
            row["approximate_at"] = "at" not in row and number not in first_battle
            row.setdefault("at", first_battle.get(number, run["started"]))
            unique[identity] = (run["started"], number, row)
        for number, row in recorded.items():
            unique[row["id"]] = (run["started"], number, row)
    return [row for _, _, row in sorted(unique.values(), key=lambda item: item[:2], reverse=True)]


def actual_stats(games: list[dict]) -> dict:
    wins = [row for row in games if row.get("cleared")]
    scores = [row["actual_score"] for row in wins if isinstance(row.get("actual_score"), int)]
    times = [row["seconds"] for row in wins if not row.get("partial") and isinstance(row.get("seconds"), (int, float))]
    return {"cleared": len(wins), "uncleared": len(games) - len(wins), "scored": len(scores),
            "avg_score": round(sum(scores) / len(scores)) if scores else None, "best_score": max(scores, default=None),
            "avg_seconds": round(sum(times) / len(times), 1) if times else None, "timed": len(times)}

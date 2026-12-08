"""从现存单局事件和运行记录提取可核对的离线基线。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from longniang_pcr.maze import route, score, shopplan
from longniang_pcr.ops.vision.routes import EDGE_THR


def quantile(values: list[float], fraction: float) -> float | None:
    return round(statistics.quantiles(values, n=100, method="inclusive")[round(100 * fraction) - 1], 3) if len(values) > 1 else next(iter(values), None)


def run_audit(path: Path, threshold: int) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    games = data["games"]
    retreats = [g for g in games if g.get("reason") == "撤退重打"]
    qualified = [g for g in games if g["cleared"] and isinstance(g.get("actual_score"), int) and g["actual_score"] >= threshold]
    successful = [g["seconds"] for g in games if g["cleared"] and not g.get("partial") and g.get("seconds") is not None]
    wall = data["ended"] - data["started"]
    cleared = sum(g["cleared"] for g in games)
    decided = cleared + len(retreats)
    return {"games": len(games), "cleared": cleared, "low_score_retreats": len(retreats),
            "interrupted_or_other": len(games) - decided, "threshold": threshold,
            "qualified": len(qualified), "qualified_rate": len(qualified) / decided if decided else None,
            "qualified_rate_all_started": len(qualified) / len(games) if games else None,
            "run_wall_s": round(wall, 2), "qualified_per_hour": round(3600 * len(qualified) / wall, 3),
            "wall_per_qualified_s": round(wall / len(qualified), 2) if qualified else None,
            "success_median_s": statistics.median(successful) if successful else None,
            "success_p95_s": quantile(successful, .95), "successful_samples": len(successful),
            "verified_false_retreats": None,
            "trips": [{k: g.get(k) for k in ("number", "guild", "cleared", "actual_score", "seconds", "reason")} for g in games]}


def operation(row: dict) -> str | None:
    label = row.get("label", "")
    if row.get("page") != "dlg_team":
        return None
    if row["kind"] == "swipe" and label.startswith("名单"):
        return "scroll"
    if row["kind"] != "tap":
        return None
    for pre, key in (("名单页签", "attribute"), ("下场", "remove"), ("重试下场", "remove"),
                     ("上场", "add"), ("重试上场", "add"), ("队伍", "boss_tab"), ("确认", "confirm"),
                     ("战斗开始", "confirm"), ("返回队伍", "boss_tab")):
        if label.startswith(pre):
            return key
    return None


def score_audit(rows: list[dict], threshold: int) -> dict:
    hud, surveys, routes, shops = {}, {}, [], []
    wins = Counter()
    need_keys = {1: "marks1", 2: "shop2", 4: "ex4"}
    for row in rows:
        kind = row["kind"]
        if kind == "hud":
            hud = row
        elif kind == "battle_end" and row.get("result") == "win":
            wins[row.get("battle")] += 1
        elif kind == "survey_done":
            surveys[row["area"]] = row
        elif kind == "plan":
            area = row["area"]
            v = surveys.get(area)
            if not v or v["missing"] or not row.get("path"):
                continue
            m = route.AreaMap(area=area, last=v["last"], complete=True)
            m.rows = {int(c): {int(ly): k for ly, k in by_row.items()} for c, by_row in v["rows"].items()}
            for col, links in v["edges"].items():
                m.add_edges(int(col), {tuple(map(int, key.split(">"))): s for key, s in links.items()})
            opts = next((e.get("options", {}) for e in rows if e["kind"] == "lap"), {})
            enabled = opts.get(need_keys.get(area, ""))
            need = route.Need(marks=2 if area == 1 and enabled else 0, no_shop=area == 2 and bool(enabled),
                              extremes=2 if area == 4 and enabled else 0)
            base = None
            if isinstance(hud.get("chars"), int) and isinstance(hud.get("relics"), int):
                base = score.score_if_cleared(hud["chars"], hud["relics"], wins["normal"], wins["extreme"])
            if base is None:
                continue
            current = route.Route([tuple(cell) for cell in row["path"]], row["value"], kinds=row["kinds"])
            proposal = route.score_shadow(m, current.path[0][0], v["starts"], EDGE_THR, current, need,
                                          route.tile_values(None, hud.get("coins"), area), base, threshold, 5, {})
            routes.append({"area": area, "time": row["t"], "proposal": proposal,
                           "note": "已胜战斗按日志种类统计，事件战计分资格未记录"})
    final = next((row for row in reversed(rows) if row["kind"] == "final_score" and isinstance(row.get("score"), int)), None)
    survey = surveys.get(5)
    if (final is not None and survey and not survey["missing"]
            and {k for k in survey["rows"].get(str(survey["last"] - 1), {}).values() if k} == {"shop"}
            and set(survey["rows"].get(str(survey["last"]), {}).values()) == {"boss"}):
        for i, row in enumerate(rows):
            if row["kind"] != "shop_plan" or row.get("area") != 5:
                continue
            move = next((e for e in reversed(rows[:i]) if e["kind"] in ("move_committed", "move_type")), None)
            if (not move or move.get("tile") != "shop" or
                    (move["kind"] == "move_committed" and move.get("col") != survey["last"] - 1)):
                continue
            upcoming = rows[i + 1:]
            buys = [e["item"][0] for e in upcoming if e["kind"] == "shop_buy"]
            points = sum(shopplan.POINTS.get(k, 0) for k in buys)
            base = final["score"] - points
            refreshes = row["refreshes"]
            seen = next((e for e in reversed(rows[:i]) if e["kind"] == "shop" and e.get("coins") == row["coins"]), {})
            refresh = True if row["act"] == "refresh" else seen.get("refresh")
            if refresh is None and refreshes < len(shopplan.REFRESH_COSTS):
                shops.append({"time": row["t"], "current": row["act"], "proposal": None,
                              "why": "该次决策未保留刷新按钮的状态"})
                continue
            goods = shopplan.goods_of(row["rest"])
            planner = shopplan.Planner(row["coins"], row.get("factor", 1.0), trap=shopplan.is_trap(row["rest"]))
            hint = planner.target_shadow(goods, row["coins"], refreshes, bool(refresh), threshold - base, 5)
            shops.append({"time": row["t"], "base": base, "current": row["act"], "current_plan": row["plan"],
                          "refresh_known": refresh, "proposal": hint, "actual_remaining_points": points,
                          "point_delta_vs_remaining": hint["expected_points"] - points})
    return {"route": routes, "final_shop": shops}


def lap_audit(path: Path, threshold: int) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line]
    phase_s = defaultdict(float)
    counts = Counter(row["kind"] for row in rows)
    teams, survey, plan, shot = [], [], None, None
    phase = "entry"
    last = 0.0
    for row in rows:
        kind, at = row["kind"], row["t"]
        phase_s[phase] += at - last
        last = at
        if kind == "see":
            phase = row["page"]
        if kind == "team_plan":
            plan = {"start": at, "battle": row.get("battle"), "attempt": row.get("attempt"),
                    "target": row.get("teams"), "roster": row.get("roster"), "operations": [],
                    "sims": row.get("sims"), "generic": row.get("generic")}
        elif kind == "battle_start" and plan is not None:
            plan["wall_s"] = round(at - plan["start"], 3)
            teams.append(plan)
            plan = None
        elif plan is not None and (key := operation(row)):
            plan["operations"].append({"op": key, "at": at, "gesture_s": row.get("seconds", row.get("held_ms", 0) / 1000)})
        if kind == "swipe" and row.get("page") == "map":
            shot = row.get("shot")
        elif kind == "survey_drag":
            survey.append({**row, "input_shot": shot, "input_exists": bool(shot and (path.parent / "shots" / shot).is_file())})
            shot = None
        elif kind in ("survey_view", "survey_retry", "survey_failed", "survey_done"):
            survey.append(row)
    return {"lap": path.parent.name, "wall_observed_s": last, "by_last_seen_page_s": dict(phase_s), "team": teams,
            "survey": survey, "counts": dict(counts),
            "retained_options": {k: counts[k] for k in ("survey_done", "plan", "blind_pick", "choice", "shop_plan", "shop_buy", "shop_refresh")},
            "settle": [r for r in rows if r["kind"] == "settle"],
            "game_timing": [r for r in rows if r["kind"] == "game_timing"],
            "score_shadow": score_audit(rows, threshold) if threshold else {}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", type=Path)
    p.add_argument("--threshold", type=int, default=0)
    p.add_argument("--lap", type=Path, action="append", default=[])
    args = p.parse_args()
    result = {"laps": [lap_audit(p, args.threshold) for p in args.lap]}
    if args.run:
        result["run"] = run_audit(args.run, args.threshold)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

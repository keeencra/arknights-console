"""A read-only projection of the shipped level data. No profile or external lookup."""

from collections import defaultdict


def _route(row, index):
    return {
        "id": index,
        "air": row["air"],
        "count": row["count"],
        "path": row.get("path", []),
        "jumps": row.get("jumps", []),
        "waypoints": row.get("waypoints", []),
        "static": bool(row.get("static")),
        "conditions": row.get("conditions", []),
        "safe_from": row.get("safe_from", 0),
        "harmless": bool(row.get("harmless")),
    }


def describe(data):
    from core.automation import module_field_plan

    sections = defaultdict(list)
    for part in data.get("sections", ()):
        for wave in {spawn["wave"] for spawn in part["spawns"]}:
            sections[wave].append({"count": part["count"], "start": part["start"]})
    return {
        "stage": data["stage"],
        "width": data["width"],
        "height": data["height"],
        "total": data["total"],
        "analysis_only": data.get("analysis_only", ""),
        "conditional_count": sum(len(b["spawns"]) for b in data.get("branches", ())),
        **{k: data.get(k, []) for k in ("starts", "ends", "ground", "ranged")},
        "special": data.get("special"),
        "dynamic_camera": bool(data.get("dynamic_camera")),
        "field": module_field_plan.describe(data),
        "routes": [_route(r, r["id"]) for r in data["routes"]],
        "branches": [
            {
                "phase": b["phase"],
                "start": b["delay"],
                "routes": [
                    {**_route(r, i), "delay": r["delay"], "interval": r["interval"]}
                    for i, r in enumerate(b["spawns"])
                ],
            }
            for b in data.get("branches", ())
        ],
        "waves": [
            {
                "index": w["index"],
                "count": w["count"],
                "start": w["start"],
                "routes": sorted({s["route"] for s in w["spawns"]}),
                "sections": sections[w["index"]],
            }
            for w in data["waves"]
        ],
    }

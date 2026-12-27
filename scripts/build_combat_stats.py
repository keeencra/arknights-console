"""Derive operator and wave facts from a local copy of public CN game data."""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "core" / "services"


def build(folder):
    def table(key):
        return json.loads((folder / f"{key}_table.json").read_bytes())

    data = json.loads((ROOT / "module_missions.json").read_bytes())
    chars = table("character") | table("char_patch")["patchChars"]
    skills = table("skill")
    ranges = table("range")
    stages = table("stage")["stages"]
    operators = {}
    for cid in sorted(set(data["operators"]) | {"char_1001_amiya2", "char_1037_amiya3"}):
        op = chars[cid]
        phases = op["phases"]
        frames = [f["attributesKeyFrames"][0]["data"] for f in phases]
        reach = [ranges[f["rangeId"]] for f in phases]
        if not all(r["direction"] == 1 for r in reach):
            raise ValueError(f"unknown facing for {cid}")
        types = []
        for skill in op["skills"]:
            values = {level["skillType"].lower() for level in skills[skill["skillId"]]["levels"]}
            types.append(
                values.pop()
                if len(values) == 1 and values <= {"manual", "auto", "passive"}
                else "unknown"
            )
        operators[cid] = {
            "costs": [v["cost"] for v in frames],
            "blocks": [v["blockCnt"] for v in frames],
            "ranges": [[[cell["col"], -cell["row"]] for cell in r["grids"]] for r in reach],
            "skills": types,
        }
    levels = {}
    for code, node in data["prerequisite_stages"].items():
        if node["type"] != "battle":
            continue
        key = node["id"]
        path = stages[key]["levelId"].lower()
        if not re.fullmatch(r"(?:[a-z0-9_-]+/)+level_[a-z0-9_-]+", path):
            continue
        levels[code] = {"id": key, "path": path}
    return {"operators": operators, "levels": levels}


def bundled(folder, levels):
    from core.automation import module_jobs
    from core.automation.module_forecast import _BUILD, extract
    from core.automation.module_waves import reference
    from scripts.special_combat import compile_special, enemy_index

    result = {}
    enemies = None
    for code, entry in levels.items():
        file = folder / (entry["path"] + ".json")
        if not file.is_file():
            # Also support an export of just the selected levels in one folder.
            file = folder / file.name
        if not file.is_file():
            raise ValueError(f"Missing level file for {code}: {entry['path']}")
        raw = json.loads(file.read_bytes())
        try:
            result[code] = extract(raw, code, entry)
        except ValueError as exc:
            if enemies is None:
                enemies = enemy_index(folder)
            grid = raw["mapData"]
            tiles = grid["tiles"]
            terrain = [
                [(tiles[i]["tileKey"], _BUILD[tiles[i]["buildableType"]]) for i in row]
                for row in grid["map"]
            ]
            data = reference(raw, code, entry["id"], str(exc))
            result[code] = {
                "id": entry["id"],
                "terrain": module_jobs.digest(terrain),
                "analysis": compile_special(raw, data, enemies),
            }
    return result


def save(filename, data):
    (ROOT / filename).write_text(
        json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
        + "\n",
        encoding="utf8",
        newline="\n",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("excel", type=Path)
    parser.add_argument(
        "--levels", type=Path, help="Folder with level_*.json files for bundled wave analysis"
    )
    args = parser.parse_args()
    stats = build(args.excel)
    waves = bundled(args.levels, stats["levels"]) if args.levels else None
    save("combat_stats.json", stats)
    print(len(stats["operators"]), len(stats["levels"]))
    if waves is not None:
        save("combat_waves.json", waves)
        special = sum("special" in value["analysis"] for value in waves.values())
        print(f"{len(waves)} stages, {len(waves) - special} standard, {special} special")

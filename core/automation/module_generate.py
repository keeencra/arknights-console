"""Generate a conservative, owned-only Copilot plan for a simple ground lane."""

import json
import re
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.automation.copilot import _unique_keys
from core.services import module_conditions as conditions
from core.services.local_files import checked_path

_MAP_DIR = "resource/Arknights-Tile-Pos"
_STEPS = {(1, 0): "Right", (-1, 0): "Left", (0, 1): "Down", (0, -1): "Up"}
# Only ordinary static terrain. Teleports, flight lanes and special tiles need a real strategy.
_TILES = {
    "tile_start": (0, 0),
    "tile_end": (0, 0),
    "tile_floor": (0, 0),
    "tile_road": (1, 0),
    "tile_wall": (2, 1),
    "tile_forbidden": (0, None),
}


def _read(root, filename, limit):
    path = checked_path(root, f"{_MAP_DIR}/{filename}")
    if not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def _parse(data):
    result = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    if not isinstance(result, dict):
        raise TypeError
    return result


@lru_cache(maxsize=1)
def _overview(data):
    # A long prerequisite chain shares thousands of map entries. Always re-read bytes
    # for revalidation, but parse and index just once while the content stays identical.
    rows = {}
    for row in _parse(data).values():
        if isinstance(row, dict) and isinstance(stage_id := row.get("stageId"), str):
            rows[stage_id] = row if stage_id not in rows else None
    return rows


def map_document(maa_dir, stage, stage_id):
    root = Path(maa_dir)
    if not root.is_absolute() or root.is_symlink() or root.is_junction():
        raise ValueError
    filename = "overview.json"
    if not checked_path(root, f"{_MAP_DIR}/{filename}").exists():
        filename = "summary.json"
    row = _overview(_read(root, filename, 4 * 1024 * 1024)).get(stage_id)
    if not row:
        raise ValueError
    file = row["filename"]
    if (
        row["code"] != stage
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,192}\.json", file)
        or not re.fullmatch(r"[a-zA-Z0-9_/-]+", row["levelId"])
        or not file.startswith(f"{stage_id}-")
    ):
        raise ValueError
    level = _parse(_read(root, file, 1024 * 1024))
    for key in ("code", "stageId", "levelId", "width", "height"):
        if level[key] != row[key] or type(level[key]) is not type(row[key]):
            raise ValueError
    w, h = level["width"], level["height"]
    if any(type(n) is not int or not 1 <= n <= 32 for n in (w, h)):
        raise ValueError
    tiles = level["tiles"]
    if not isinstance(tiles, list) or len(tiles) != h:
        raise ValueError
    if any(not isinstance(row, list) or len(row) != w for row in tiles):
        raise ValueError
    return level


def _load(maa_dir, stage, stage_id):
    level = map_document(maa_dir, stage, stage_id)
    tiles = level["tiles"]
    grid = {}
    for y, line in enumerate(tiles):
        for x, tile in enumerate(line):
            kind = tile["tileKey"]
            build, height = _TILES[kind]
            if (
                type(tile["buildableType"]) is not int
                or tile["buildableType"] != build
                or type(tile["heightType"]) is not int
                or tile["heightType"] not in (0, 1)
                or height is not None
                and height != tile["heightType"]
                or tile["isStart"] is not (kind == "tile_start")
                or tile["isEnd"] is not (kind == "tile_end")
            ):
                raise ValueError
            grid[x, y] = kind
    return grid


def _distance(cells, start):
    distances = {start: 0}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        for dx, dy in _STEPS:
            neighbor = x + dx, y + dy
            if neighbor in cells and neighbor not in distances:
                distances[neighbor] = distances[x, y] + 1
                queue.append(neighbor)
    return distances


def _positions(grid):
    """Find a cut across all approaches near the blue box, then cover it from high ground."""
    (home,) = [p for p, kind in grid.items() if kind == "tile_end"]
    spawns = {p for p, kind in grid.items() if kind == "tile_start"}
    lane = {p for p, kind in grid.items() if kind not in ("tile_forbidden", "tile_wall")}
    distance = _distance(lane, home)
    if not spawns or not spawns.issubset(distance):
        raise ValueError

    enemy_distance = _distance(lane, min(spawns, key=lambda point: (distance[point], point)))
    # Require a genuine choke even if there are several equally short enemy routes.
    ground = []
    for (x, y), steps in sorted(distance.items(), key=lambda item: abs(item[1] - 2)):
        if steps > 3 or grid[x, y] != "tile_road":
            continue
        blocked = _distance(lane - {(x, y)}, home)
        if spawns.intersection(blocked):
            continue
        for (dx, dy), facing in _STEPS.items():
            neighbor = x + dx, y + dy
            if enemy_distance.get(neighbor) == enemy_distance[x, y] - 1:
                ground.append(((x, y), facing))
                break
    if not ground:
        raise ValueError
    (ax, ay), _ = ground[0]
    ranged = []
    for (x, y), kind in grid.items():
        if kind != "tile_wall":
            continue
        # Assume only a two-tile reach with at most one lateral offset.
        dx, dy = ax - x, ay - y
        if max(abs(dx), abs(dy)) > 2 or min(abs(dx), abs(dy)) > 1:
            continue
        if abs(dx) >= abs(dy):
            facing = "Right" if dx > 0 else "Left"
        else:
            facing = "Down" if dy > 0 else "Up"
        ranged.append((abs(dx) + abs(dy), (x, y), facing))
    return ground, [(point, facing) for _, point, facing in sorted(ranged)]


@dataclass
class _Candidate:
    unit: dict
    position: str
    role: str
    blocker: bool
    score: tuple


def _candidates(route, target, box, p, rule):
    from core.automation.module_jobs import _usable

    catalog = conditions.index()["operators"]
    candidates = {}
    for name, own in box.items():
        if name == "阿米娅" and name != target:
            continue
        info = catalog.get(own.get("id") or own.get("charId"))
        if not info:
            continue
        role, position = info["role"], info["position"]
        skills = [1]
        if name == target:
            skills = [route.skill] if route.skill else rule.get("skills") or [1]
        for skill in skills:
            unit = {"name": name, "skill": skill, "skill_usage": 1}
            if name == target and rule.get("form"):
                role = rule["profession"]
                position = "MELEE" if role == "WARRIOR" else "RANGED"
                unit["role"] = conditions.ROLES[role]
            if _usable(unit, box, target, route.skill, rule):
                break
        else:
            continue
        # Flagbearers temporarily stop blocking. Do not rely on them as the only defender.
        blocker = (
            position == "MELEE"
            and role in ("WARRIOR", "TANK", "PIONEER")
            and info.get("branch") != "bearer"
        )
        rarity = int(info["rarity"])
        score = (
            p.module_low_cost and rarity > p.module_low_rarity,
            -own["elite"],
            -own["level"],
            rarity if p.module_low_cost else -rarity,
            name,
        )
        candidates[name] = _Candidate(unit, position, role, blocker, score)
    return candidates


def _formation(stage, target, candidates, rule, ground, ranged, limit):
    if target is not None and target not in candidates:
        raise ValueError
    units, actions = [], []

    def deploy(name):
        candidate = candidates.pop(name)
        point, facing = (ground if candidate.position == "MELEE" else ranged).pop(0)
        units.append(candidate.unit)
        actions.append(
            {"type": "Deploy", "name": name, "location": list(point), "direction": facing}
        )

    def best(choices):
        return min(choices, key=lambda n: candidates[n].score)

    # Reserve the main interception tile and the target's own deployment before filling.
    if target and candidates[target].blocker:
        deploy(target)
    else:
        blocker = best(n for n, candidate in candidates.items() if candidate.blocker)
        deploy(blocker)
        if target:
            deploy(target)
            if rule.get("first"):
                actions.reverse()
    if len(units) > limit:
        raise ValueError

    # Cover the blocker with damage and healing before spending the remaining slots.
    for group in ("attack", "heal", "backup", "extra"):
        while len(units) < limit:
            pool = []
            for name, candidate in candidates.items():
                role = candidate.role
                if candidate.position == "RANGED" and ranged:
                    if (
                        group == "attack"
                        and role in ("SNIPER", "CASTER")
                        or group == "heal"
                        and role == "MEDIC"
                        or group == "extra"
                        and role in ("SNIPER", "CASTER", "SUPPORT")
                    ):
                        pool.append(name)
                elif ground and candidate.blocker and group in ("backup", "extra"):
                    pool.append(name)
            if not pool:
                break
            deploy(best(pool))
            if group != "extra":
                break
    actions.append({"type": "SkillDaemon"})
    return {"stage_name": stage, "opers": units, "actions": actions}


def generate(route, target, box, p, maa_dir, rule=None):
    """Recompute on each call. The caller controls opt-in and binds this exact plan to preview."""
    from core.automation.module_jobs import Preset, compile_job

    rule = rule or {}
    stage = route.stage
    info = conditions.index()["prerequisite_stages"].get(stage)
    if (
        not info
        or info["type"] != "battle"
        or isinstance(box, Preset)
        or route.mode == "proxy"
        or route.job_id
        or rule.get("unsupported")
        or rule.get("stage", stage) != stage
        or rule.get("stage_id", info["id"]) != info["id"]
        or rule.get("deploys", 1) > 1
    ):
        return None
    limit = min(
        p.module_prts_team, p.module_generate_team, rule.get("team", 12), rule.get("deployed", 12)
    )
    try:
        if maa_dir:
            ground, ranged = _positions(_load(maa_dir, stage, info["id"]))
        elif stage == "1-7" and info["id"] == "main_01-07":
            # Offline preview only. Positions checked against MAA's
            # resource/Arknights-Tile-Pos/main_01-07-obt-main-level_main_01-07.json.
            ground = [((2, 3), "Up"), ((1, 3), "Right")]
            ranged = [
                ((1, 2), "Right"),
                ((1, 4), "Right"),
                ((2, 1), "Down"),
                ((2, 5), "Up"),
                ((1, 1), "Down"),
                ((1, 5), "Up"),
                ((3, 1), "Down"),
                ((3, 5), "Up"),
            ]
        else:
            return None
        candidates = _candidates(route, target, box, p, rule)
        job = _formation(stage, target, candidates, rule, ground, ranged, limit)
        return compile_job(job, route, target, box, limit, maa_dir, rule)
    except (ValueError, OSError, KeyError, TypeError, IndexError, OverflowError, RuntimeError):
        return None

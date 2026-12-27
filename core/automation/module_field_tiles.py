"""Map-bound placement checks for terrain-changing devices and paired coils."""

from collections import deque
from itertools import combinations, pairwise

DIR = {"Right": (1, 0), "Down": (0, 1), "Left": (-1, 0), "Up": (0, -1)}
# The wave archive stores traversed floors but not unused non-buildable floor
# tiles. These are the tile_floor positions in the pinned, terrain-verified
# snapshot for the only three maps that have crate cards. In particular,
# (6,6) and (7,6) complete 3-7's lower detour behind the recommended crate.
_FLOOR = {
    "3-7": {
        (6, 1),
        (7, 1),
        (8, 1),
        (10, 1),
        (10, 2),
        (7, 3),
        (7, 4),
        (10, 4),
        (6, 6),
        (7, 6),
        (10, 6),
    },
    "R8-10": {(3, 1), (7, 2), (1, 3), (7, 4), (1, 5)},
    "17-8": {
        (1, 1),
        (1, 2),
        (1, 3),
        (3, 4),
        (5, 4),
        (6, 4),
        (1, 5),
        (3, 5),
        (1, 6),
        (5, 6),
        (6, 6),
    },
}


def _neighbours(pt):
    x, y = pt
    return {(x + dx, y + dy) for dx, dy in DIR.values()}


def _flood(start, tiles, blocked):
    distances = {}
    if start not in tiles or start in blocked:
        return distances
    todo = deque([(start, 0)])
    while todo:
        here, cost = todo.popleft()
        if here in distances:
            continue
        distances[here] = cost
        for neighbour in (_neighbours(here) & tiles) - blocked - distances.keys():
            todo.append((neighbour, cost + 1))
    return distances


def crate(analysis, free, moves, posts):
    """Block one interior route tile only if a viable defended detour remains.

    Only ordinary ground maps with no jumps are eligible. Restrict routing to
    known ground and traversed floor cells. Protect all starts, checkpoints
    and exits. Check coverage retained even with reviewed alternates.
    """
    if analysis["stage"] not in _FLOOR:
        return None
    paths = []
    anchors = set(map(tuple, analysis["starts"] + analysis["ends"]))
    for lane in analysis["routes"] + analysis.get("branches", []):
        if lane["air"]:
            continue
        path = list(map(tuple, lane["path"]))
        if not path or lane.get("jumps"):
            return None
        for gate in lane.get("gates", []):
            if not isinstance(gate, int) or not 0 <= gate < len(path):
                return None
            anchors.add(path[gate])
        anchors.update(map(tuple, lane.get("waypoints", ())))
        anchors.update((path[0], path[-1]))
        paths.append(path)
    covered = set()
    for move, post in zip(moves, posts, strict=True):
        if post["group"] == "heal":
            continue
        stable = set(map(tuple, post.get("coverage", [])))
        if post["group"] == "block":
            stable.add(tuple(move["location"]))
        for alt in post.get("alternatives", []):
            stable.intersection_update(map(tuple, alt["coverage"]))
        covered.update(stable)
    if not covered or not paths:
        return None
    ground = set(map(tuple, analysis["ground"])).union(*paths, _FLOOR[analysis["stage"]])
    hints = {
        tuple(pt)
        for x in analysis["special"]["tiles"]
        if x["key"] == "tile_rcm_crate"
        for pt in x["points"]
    }
    choices = []
    for cell in free - anchors:
        affected = [path for path in paths if cell in path]
        if not affected:
            continue
        gain = 0
        for path in affected:
            points = [pt for pt in path if pt in anchors]
            for a, b in pairwise(points):
                detour = _flood(a, ground, {cell}).get(b)
                if detour is None:
                    break
                gain += detour - _flood(a, ground, set())[b]
            else:
                # Even the shortest bypass of the approved defense must be
                # longer than a shortest defended path (or impossible).
                best = _flood(path[0], ground, {cell}).get(path[-1])
                if (
                    best is not None
                    and _flood(path[0], ground, {cell} | covered).get(path[-1], best + 1) > best
                ):
                    continue
            break
        else:
            choices.append((cell not in hints, -gain, -len(affected), cell))
    if choices:
        return min(choices)[-1], "None", None
    return None


def turn(analysis, ground, pressure):
    """Choose a turn before the first reserved tile on the single-launch IC-7 track."""
    if analysis["stage"] != "IC-7" or not any(
        d["id"] == "trap_080_garage"
        and not d["hidden"]
        and d["at"] == [1, 3]
        and d["direction"] == "RIGHT"
        for d in analysis["special"]["devices"]
    ):
        return None
    choices = []
    for x in range(2, analysis["width"]):
        if (x, 3) not in ground:
            break
        for name, step in (("Up", -1), ("Down", 1)):
            score = 0
            y = 3 + step
            while (x, y) in ground:
                score += pressure[x, y]
                y += step
            if score:
                choices.append((-score, x, name))
    if choices:
        _, x, name = min(choices)
        return (x, 3), name, None
    return None


def water(code, analysis, ground, high, pressure):
    """Separate connected fields. Pump only from a clean component into a dirty one."""
    rules = analysis["special"]["rules"]
    params = next(
        (
            dict(r["args"])
            for r in rules
            if r["key"] == "env_system_new"
            and dict(r["args"]).get("key") == "env_010_act31side_pollute"
        ),
        {},
    )
    if not params:
        return None
    # The env rune stores row,column from the bottom-left. HS-5 starts
    # polluted at the lower left, HS-6 upper centre and HS-8 upper left.
    try:
        coords, value = params["init_pollut_value"].split(":")
        u, v = map(int, coords.split(","))
        dirty = (v, analysis["height"] - 1 - u)
        level = int(value)
    except (KeyError, ValueError, AttributeError):
        return None
    # A walked unbuildable floor can share water too. Never include a portal,
    # hole, elevated tile or a prebuilt valve in a field component.
    field = set(map(tuple, analysis["ground"] + analysis["starts"] + analysis["ends"]))
    for route in analysis["routes"]:
        if not route["air"]:
            field.update(map(tuple, route["path"]))
    field -= set(map(tuple, analysis["special"]["reserved"] + analysis["ranged"]))
    field.update(
        tuple(pt)
        for t in analysis["special"]["tiles"]
        if t["key"] == "tile_infection"
        for pt in t["points"]
    )
    field -= {
        tuple(pt)
        for t in analysis["special"]["tiles"]
        if t["key"] in ("tile_hole", "tile_telin", "tile_telout")
        for pt in t["points"]
    }
    if dirty not in field and level:
        return None
    polluted = set(_flood(dirty, field, set())) if level else set()
    choices = []
    if code == "trap_139_dhtl":
        for pt in ground & field:
            adjacent = field & _neighbours(pt)
            if len(adjacent) < 2:
                continue
            split = len(adjacent - set(_flood(min(adjacent), field, {pt})))
            choices.append((-split, -pressure[pt], pt, "None"))
    else:
        for x, y in high:
            for direction, (dx, dy) in DIR.items():
                source = (x - dx, y - dy)
                target = (x + dx, y + dy)
                if source in field - polluted and target in polluted:
                    choices.append((-pressure[target], 0, (x, y), direction))
    if choices:
        _, _, point, direction = min(choices)
        return point, direction, None
    return None


def coils(high, pressure):
    """Each endpoint must be in range x-2 of the other. Prefer a busy lane between them."""
    choices = []
    for a, b in combinations(sorted(high), 2):
        x, y = a
        u, v = b
        dx, dy = u - x, v - y
        if max(abs(dx), abs(dy)) > 2 or abs(dx) + abs(dy) > 3:
            continue
        # Require a traversed ground cell between poles.
        weight = sum(
            n
            for (px, py), n in pressure.items()
            if 0 < (px - x) * dx + (py - y) * dy < dx * dx + dy * dy
            and ((px - x) * dy - (py - y) * dx) ** 2 <= 0.65**2 * (dx * dx + dy * dy)
        )
        if weight:
            choices.append((-weight, a, b))
    if choices:
        return min(choices)[1:]
    return None


def pillar(analysis, reserved, pressure):
    """A blast opposite two unbuildable road cells leaves no rubble or ally casualties."""
    if analysis["stage"] not in ("9-7", "9-19"):
        return None
    buildable = set(map(tuple, analysis["ground"] + analysis["ranged"]))
    avoid = reserved | set(map(tuple, analysis["starts"] + analysis["ends"]))
    avoid.update(tuple(pt) for t in analysis["special"]["tiles"] for pt in t["points"])
    choices = []
    for obj in analysis["special"]["devices"]:
        if obj["id"] != "trap_043_dupilr" or obj["hidden"]:
            continue
        x, y = obj["at"]
        for direction, (dx, dy) in DIR.items():
            origin = (x - dx, y - dy)
            fall = ((x + dx, y + dy), (x + 2 * dx, y + 2 * dy))
            if origin not in buildable - reserved or any(
                pt in avoid or pt in buildable or not pressure[pt] for pt in fall
            ):
                continue
            choices.append((-sum(pressure[pt] for pt in fall), origin, direction, (x, y), fall))
    if choices:
        return min(choices)[1:]
    return None

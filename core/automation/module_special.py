"""Turn ordinary-difficulty script data into bounded, owned-only defence plans."""

from collections import defaultdict


def _scheduled(parts, groups):
    # Count only ordinary-difficulty waves. Derive early skill gates from known
    # hostile kills; hidden variants and repeatable branches cannot delay them.
    result = []
    before = 0
    for part in parts:
        spawns = [
            s
            for s in part["spawns"]
            if (not s.get("hiddenGroup") or s["hiddenGroup"] in groups)
            and not s.get("isUnharmfulAndAlwaysCountAsKilled")
        ]
        if not spawns:
            continue
        count = sum(s["count"] for s in spawns if not s.get("not_counted"))
        result.append({**part, "before": before, "spawns": spawns, "count": count})
        before += count
    return result


def _approach(row, ends, count, first):
    if row.get("static"):
        return None
    path = row["path"]
    offset = row.get("safe_from", 0)
    if not path or type(offset) is not int or not 0 <= offset <= len(path):
        raise ValueError("特殊路线尚无完整路径或可核实的拦截段。")
    # A unit can leave the board after passing the blue box. Never plan to
    # intercept beyond that box or before a scripted route change.
    # Spawn tiles and intermediate waypoints may themselves be blue boxes
    # (R8-8). Prefer the assigned destination, ignoring a blue spawn at index 0.
    stop = next((i for i in range(len(path) - 1, 0, -1) if tuple(path[i]) in ends), None)
    if stop is None:
        return None
    if offset >= stop:
        raise ValueError("特殊路线在防守点前没有可靠的拦截段。")
    return {
        "id": row["id"],
        "air": row["air"],
        "path": path[offset : stop + 1],
        "count": count,
        "first": first,
        "waits": [[i - offset, t] for i, t in row.get("waits", ()) if offset <= i < stop],
        "jumps": [i - offset for i in row.get("jumps", ()) if offset < i <= stop],
    }


def _routes(data, waves):
    ends = set(map(tuple, data["ends"]))
    incoming = defaultdict(list)
    for wave in waves:
        for spawn in wave["spawns"]:
            if spawn.get("life_loss") != 0:
                incoming[spawn["route"]].append(spawn)
    primary = {r["id"]: r for r in data["routes"]}
    routes = []
    for rid, group in sorted(incoming.items()):
        if not 0 <= rid < 512:
            raise ValueError("主线编号越界。")
        count = sum(s["count"] for s in group)
        if lane := _approach(primary[rid], ends, count, min(s["at"] for s in group)):
            routes.append(lane)
    # A branch has an independent clock and can repeat. The minimum delay
    # informs defence priority only. Never add its spawns to guaranteed kills.
    branches = {}
    for branch in data.get("branches", ()):
        for spawn in branch["spawns"]:
            if spawn["harmless"] or spawn.get("life_loss") == 0:
                continue
            rid = spawn["id"]
            if rid != 512 + spawn["route"] or not 512 <= rid < 1024:
                raise ValueError("分支编号无效。")
            first = branch["delay"] + spawn["delay"]
            lane = _approach(spawn, ends, spawn["count"], first)
            if lane is None:
                continue
            previous = branches.get(rid)
            if previous is not None:
                if previous["path"] != lane["path"] or previous["air"] != lane["air"]:
                    raise ValueError("同一分支的防线不一致。")
                lane["count"] += previous["count"]
                lane["first"] = min(lane["first"], previous["first"])
            branches[rid] = lane
    return routes + list(branches.values()), len(branches)


def prepare(data):
    """Create a projection for this run without mutating the shipped archive."""
    rules = data["special"]
    groups = set(rules["active_groups"])
    waves = _scheduled(data["waves"], groups)
    routes, branches = _routes(data, waves)
    reserved = set(map(tuple, rules["reserved"]))
    ground = [xy for xy in data["ground"] if tuple(xy) not in reserved]
    ranged = [xy for xy in data["ranged"] if tuple(xy) not in reserved]
    cap = rules["dp_cap"]
    minimum, maximum = rules["hostile_total"], rules["normal_total"]
    if not (
        1 <= minimum <= maximum <= 999
        and 1 <= cap <= data["max_dp"]
        and 1 <= data["deploy_limit"] <= 12
        and len(routes) <= 256
        and routes
        and waves
    ):
        raise ValueError("特殊关卡的费用、敌人数或部署限制不可用。")
    summary = {
        "mechanisms": rules["tags"],
        "branches": branches,
        "reserved": len(reserved),
        "conditional": bool(data.get("branches") or minimum != maximum),
        "hud_min": minimum,
        "hud_max": maximum,
        "dp_cap": cap,
        "excluded": len(rules["excluded"]),
        "tutorial": bool(rules.get("tutorial")),
    }
    return {
        **data,
        "routes": routes,
        "branches": [],
        "waves": waves,
        "sections": _scheduled(data.get("sections", ()), groups),
        "ground": ground,
        "ranged": ranged,
        "initial_dp": min(cap, data["initial_dp"]),
    }, summary

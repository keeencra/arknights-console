"""Read CN level schedules and trace deployment-scale paths in MAA coordinates.

Times are nominal schedule offsets. Kill gates, enemy start animations and blocking
can move actual spawns. Never treat an estimated route or clock as battle evidence.
"""

import re
from collections import defaultdict, deque


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("关卡索引或数量超出范围。")
    return value


def _seconds(value, low=0, high=7200):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError("关卡时间或偏移无效。")
    return float(value)


def _items(value, limit):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError("关卡列表缺失或过长。")
    return value


def _xy(position, width, height):
    # The serialized tile matrix is top first, but native positions are bottom first.
    x = _int(position["col"], 0, width - 1)
    y = _int(position["row"], 0, height - 1)
    return x, height - 1 - y


def _terrain(raw, *, reference=False):
    data = raw["mapData"]
    grid = _items(data["map"], 32)
    height = len(grid)
    width = _int(len(grid[0]), 1, 32)
    tiles = _items(data["tiles"], 2048)
    if data.get("blockEdges") and not reference:
        raise ValueError("暂不规划有单独封锁边的地图。")
    preset = raw.get("predefines") or {}
    if not reference and (preset.get("characterInsts") or preset.get("characterCards")):
        raise ValueError("预置干员的关卡不自动生成编队。")
    reserved = {
        _xy(i["position"], width, height) for i in _items(preset.get("tokenInsts", []), 256)
    }
    if not reference:
        reserved.update(
            _xy(i, width, height) for i in _items(raw.get("tilesDisallowToLocate", []), 1024)
        )
    ground, ranged, starts, ends = [], [], [], []
    walkable, kinds = set(), {}
    for y, row in enumerate(grid):
        if len(_items(row, width)) != width:
            raise ValueError("地形行宽不一致。")
        for x, index in enumerate(row):
            tile = tiles[_int(index, 0, len(tiles) - 1)]
            key, build = tile["tileKey"], tile["buildableType"]
            if not isinstance(key, str) or not re.fullmatch(r"tile_[A-Za-z0-9_]{1,64}", key):
                raise ValueError("地块标识无效。")
            point = x, y
            kinds[point] = key
            if key in ("tile_start", "tile_flystart"):
                starts.append([x, y])
            if key == "tile_end":
                ends.append([x, y])
            if tile["passableMask"] in ("ALL", "WALK_ONLY") and key not in (
                "tile_hole",
                "tile_forbidden",
                "tile_wall",
            ):
                walkable.add(point)
            if reference or point in reserved or tile.get("playerSideMask", "ALL") != "ALL":
                continue
            if (
                key == "tile_road"
                and point in walkable
                and build == "MELEE"
                and tile["heightType"] == "LOWLAND"
            ):
                ground.append([x, y])
            elif key == "tile_wall" and build == "RANGED" and tile["heightType"] == "HIGHLAND":
                ranged.append([x, y])
    if not ends:
        raise ValueError("无法确认防守目标。")
    if reference:
        # Display the initial map only. Destruction of a roadblock or a pillar
        # can change this route and must never be treated as a deployment plan.
        for token in preset.get("tokenInsts", []):
            if token.get("inst", {}).get("characterKey") == "trap_020_roadblock" and not token.get(
                "hidden"
            ):
                walkable.discard(_xy(token["position"], width, height))
    return (
        {
            "width": width,
            "height": height,
            "ground": ground,
            "ranged": ranged,
            "starts": starts,
            "ends": ends,
        },
        walkable,
        kinds,
    )


def _group(index, before, start, spawns):
    ordered = sorted(spawns, key=lambda a: a["at"])
    return {
        "index": index,
        "before": before,
        "start": round(start, 3),
        "first": ordered[0]["at"],
        "count": sum(a["count"] for a in ordered),
        "spawns": ordered,
    }


def _timing(raw, routes, *, reference=False, events=None):
    """Rebuild wave → fragment → action offsets without counting cursor previews."""
    waves, sections = [], []
    refs = {r["id"] for r in _items(raw.get("enemyDbRefs", []), 1024)}
    total = n_actions = 0
    cursor = 0.0
    for n, wave in enumerate(_items(raw["waves"], 64), 1):
        start = cursor = cursor + _seconds(wave.get("preDelay", 0))
        before, items = total, []
        for fragment in _items(wave["fragments"], 256):
            base = finish = cursor + _seconds(fragment.get("preDelay", 0))
            current = []
            for a in _items(fragment["actions"], 512):
                n_actions += 1
                kind = a["actionType"]
                if (
                    n_actions > 2048
                    or not reference
                    and any(
                        a.get(k)
                        for k in (
                            "blockFragment",
                            "hiddenGroup",
                            "randomSpawnGroupKey",
                            "randomSpawnGroupPackKey",
                            "isUnharmfulAndAlwaysCountAsKilled",
                        )
                    )
                    or a.get("randomType", "ALWAYS") != "ALWAYS"
                    or a.get("refreshType", "ALWAYS") != "ALWAYS"
                ):
                    raise ValueError("关卡含条件出敌、随机分支或阻塞事件。")
                at = base + _seconds(a.get("preDelay", 0))
                if kind in ("STORY", "DISPLAY_ENEMY_INFO", "PREVIEW_CURSOR"):
                    if kind == "STORY" and events is not None and a.get("blockFragment"):
                        events.append(
                            {
                                "wave": n,
                                "at": round(at, 3),
                                "action": kind,
                                "key": a["key"],
                                "blocking": True,
                            }
                        )
                    finish = max(finish, at + (0.3 if kind == "PREVIEW_CURSOR" else 0))
                    continue
                if reference and kind in (
                    "ACTIVATE_PREDEFINED",
                    "TRIGGER_PREDEFINED",
                    "PLAY_OPERA",
                    "PLAY_BGM",
                ):
                    if events is not None:
                        events.append(
                            {
                                "wave": n,
                                "at": round(at, 3),
                                "action": kind,
                                "key": a["key"],
                                "count": _int(a.get("count", 1), 0, 999),
                                "interval": _seconds(a.get("interval", 0)),
                                "group": a.get("hiddenGroup") or "",
                            }
                        )
                    finish = max(finish, at)
                    continue
                if kind != "SPAWN" or a.get("managedByScheduler", True) is not True:
                    raise ValueError("关卡含未支持的调度动作。")
                route = _int(a["routeIndex"], 0, len(routes) - 1)
                count = _int(a["count"], 1, 999)
                gap = _seconds(a.get("interval", 0))
                enemy = a["key"]
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", enemy) or refs and enemy not in refs:
                    raise ValueError("敌人编号与本关资料不符。")
                finish = max(finish, at + gap * (count - 1))
                current.append(
                    {
                        "route": route,
                        "count": count,
                        "at": round(at, 3),
                        "interval": gap,
                        "enemy": enemy,
                        "section": len(sections) + 1,
                        "wave": n,
                    }
                )
                if reference:
                    for key in (
                        "hiddenGroup",
                        "isUnharmfulAndAlwaysCountAsKilled",
                        "blockFragment",
                    ):
                        if a.get(key):
                            current[-1][key] = a[key]
            if current:
                part = _group(len(sections) + 1, total, base, current)
                sections.append(part)
                items.extend(current)
                total += part["count"]
            cursor = finish
        if items:
            group = _group(n, before, start, items)
            group["max_wait"] = _seconds(wave.get("maxTimeWaitingForNextWave", -1), -1)
            waves.append(group)
        cursor += _seconds(wave.get("postDelay", 0))
        if cursor > 7200 or total > 999 or len(sections) > 256:
            raise ValueError("出敌时间或数量超出可规划范围。")
    if not total:
        raise ValueError("未识别到可核实的敌人波次。")
    return waves, sections, total


def _segment(start, end, air, walkable, blocked=()):
    """Connect adjacent authored waypoints. Air lanes use a straight line."""
    if start == end:
        return []
    if air:
        dx, dy = end[0] - start[0], end[1] - start[1]
        steps = max(abs(dx), abs(dy))
        return [
            (start[0] + round(dx * i / steps), start[1] + round(dy * i / steps))
            for i in range(1, steps + 1)
        ]
    queue = deque([start])
    prev = {start: None}
    while queue:
        x, y = queue.popleft()
        for cell in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if cell not in walkable or cell in prev or ((x, y), cell) in blocked:
                continue
            prev[cell] = (x, y)
            if cell == end:
                path = []
                while cell != start:
                    path.append(cell)
                    cell = prev[cell]
                return path[::-1]
            queue.append(cell)
    raise ValueError("地面路线的路点不连通。")


def _offset(data, bound=0.5):
    if data is not None:
        for axis in ("x", "y"):
            _seconds(data[axis], -bound, bound)


def _trace(
    route,
    rid,
    spawns,
    terrain,
    walkable,
    kinds,
    sections,
    wave_starts,
    *,
    blocked=(),
    reference=False,
):
    mode = route["motionMode"]
    if mode not in ("WALK", "FLY"):
        raise ValueError("未识别敌人移动方式。")
    air = mode == "FLY"

    def point(pos):
        xy = _xy(pos, terrain["width"], terrain["height"])
        if not air and xy not in walkable:
            raise ValueError("地面路径经过不可通行的路点。")
        return xy

    start, end = point(route["startPosition"]), point(route["endPosition"])
    # Some scripted units are explicitly routed away from the defence target.
    # Their movement can be displayed but must not create a defensive lane.
    if not reference and kinds[end] != "tile_end":
        raise ValueError("出敌路线终点与地图不符。")
    _offset(route.get("spawnRandomRange"))
    _offset(route.get("spawnOffset"), 1 if reference else 0.5)
    path, waits, gates, jumps = [start], [], [], []
    hidden = False
    first = spawns[0]
    # Absolute gates share a clock. Only waits advance this lower bound, since
    # travel time depends on the enemy and the actual battle.
    clock = first["at"]
    for c in _items(route.get("checkpoints") or [], 96):
        kind = c["type"]
        if kind == "MOVE" and not hidden:
            _offset(c.get("reachOffset"))
            path.extend(_segment(path[-1], point(c["position"]), air, walkable, blocked))
        elif kind == "DISAPPEAR" and not hidden and (reference or kinds[path[-1]] == "tile_telin"):
            hidden = True
        elif kind == "APPEAR_AT_POS" and (hidden or reference):
            pos = point(c["position"])
            if not reference and kinds[pos] != "tile_telout":
                raise ValueError("路线传送缺少出口。")
            jumps.append(len(path))
            path.append(pos)
            hidden = False
        elif kind == "WAIT_FOR_SECONDS":
            delay = _seconds(c["time"], high=9999 if reference else 7200)
            waits.append([len(path) - 1, delay])
            clock += delay
        elif kind in ("WAIT_CURRENT_FRAGMENT_TIME", "WAIT_CURRENT_WAVE_TIME", "WAIT_CURRENT_TIME"):
            seconds = _seconds(c["time"])
            anchor = {
                "WAIT_CURRENT_FRAGMENT_TIME": sections[first["section"] - 1]["start"],
                "WAIT_CURRENT_WAVE_TIME": wave_starts[first["wave"]],
                "WAIT_CURRENT_TIME": 0,
            }[kind]
            gates.append([len(path) - 1, kind, seconds])
            delay = round(max(0, seconds + anchor - clock), 3)
            waits.append([len(path) - 1, delay])
            clock += delay
        else:
            raise ValueError("路线含未识别的路点或传送机制。")
        if len(path) > 512:
            raise ValueError("路线过长。")
    if hidden:
        raise ValueError("路线传送缺少出口。")
    path.extend(_segment(path[-1], end, air, walkable, blocked))
    if len(path) > 512 or len(path) < (1 if reference else 2):
        raise ValueError("敌人路径长度异常。")
    return {
        "id": rid,
        "air": air,
        "path": [list(p) for p in path],
        "count": sum(s["count"] for s in spawns),
        "first": first["at"],
        "waits": waits,
        "gates": gates,
        "jumps": jumps,
    }


def _identity(raw, stage, stage_id):
    # CN files commonly omit levelId. The caller binds the trusted resource path
    # and independently compares the MAA map before any execution.
    if raw.get("stageId", stage_id) != stage_id or raw.get("code", stage) != stage:
        raise ValueError("关卡标识不一致。")
    if raw.get("levelId") and raw["levelId"].split("/")[-1].removeprefix("level_") != stage_id:
        raise ValueError("资源与关卡编号不一致。")


def _obstacles(raw):
    return any(
        t.get("inst", {}).get("characterKey") in ("trap_020_roadblock", "trap_043_dupilr")
        for t in (raw.get("predefines") or {}).get("tokenInsts", [])
    )


def _rules(raw):
    opts = raw["options"]
    if (
        raw.get("excludeCharIdList")
        or opts.get("isTrainingLevel")
        or opts.get("isHardTrainingLevel")
        or opts.get("isPredefinedCardsSelectable")
        or opts.get("functionDisableMask", "NONE") != "NONE"
    ):
        raise ValueError("教学、禁用干员或限制操作。")
    if raw.get("branches"):
        raise ValueError("含触发式分支或预设单位。")
    if any(
        rune.get("difficultyMask") in ("ALL", "NORMAL")
        for rune in _items(raw.get("runes") or [], 256)
    ) or raw.get("globalBuffs"):
        raise ValueError("普通难度有特殊环境、费用或能力修正。")
    if _obstacles(raw):
        raise ValueError("预设路障或可改变路线的装置。")


def _analyze(raw, stage, stage_id):
    _identity(raw, stage, stage_id)
    _rules(raw)
    opts = raw["options"]
    max_dp = _int(opts["maxCost"], 1, 999)
    initial_dp = _int(opts["initialCost"], 0, max_dp)
    deploy_limit = _int(opts["characterLimit"], 1, 12)
    rate = 1 / _seconds(opts["costIncreaseTime"], 0.01, 120)
    terrain, walkable, kinds = _terrain(raw)
    routes = _items(raw["routes"], 512)
    waves, sections, total = _timing(raw, routes)
    by_id = defaultdict(list)
    for wave in waves:
        for spawn in wave["spawns"]:
            by_id[spawn["route"]].append(spawn)
    if len(by_id) > 192 or sum(len(routes[r].get("checkpoints") or []) for r in by_id) > 2048:
        raise ValueError("路线规模超出可规划范围。")
    wave_starts = {w["index"]: w["start"] for w in waves}
    traces = [
        _trace(routes[r], r, by_id[r], terrain, walkable, kinds, sections, wave_starts)
        for r in sorted(by_id)
    ]
    return dict(
        **terrain,
        **({"max_life": _int(opts["maxLifePoint"], 1, 999)} if "maxLifePoint" in opts else {}),
        stage=stage,
        stage_id=stage_id,
        routes=traces,
        waves=waves,
        sections=sections,
        total=total,
        initial_dp=initial_dp,
        max_dp=max_dp,
        dp_rate=rate,
        deploy_limit=deploy_limit,
    )


def analyze(raw, stage, stage_id):
    """Return bounded, JSON-safe inputs for a single standard-difficulty level."""
    try:
        return _analyze(raw, stage, stage_id)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
        raise ValueError("敌人路线或波次资料不完整。") from exc


def _waypoints(route, width, height):
    """Preserve authored waypoints, never interpolate through unsupported terrain."""
    mode = route["motionMode"]
    if mode not in ("WALK", "FLY"):
        raise ValueError("分支引用了无效路线。")

    def point(pos):
        return list(_xy(pos, width, height))

    points = [point(route["startPosition"])]
    events = []
    for checkpoint in _items(route.get("checkpoints") or [], 96):
        kind = checkpoint["type"]
        if kind in ("MOVE", "APPEAR_AT_POS"):
            points.append(point(checkpoint["position"]))
            if kind == "APPEAR_AT_POS":
                events.append([len(points) - 1, kind])
        elif kind == "DISAPPEAR":
            events.append([len(points) - 1, kind])
        elif kind in (
            "WAIT_FOR_SECONDS",
            "WAIT_CURRENT_FRAGMENT_TIME",
            "WAIT_CURRENT_WAVE_TIME",
            "WAIT_CURRENT_TIME",
        ):
            # A scripted hold can use 9999 seconds as a sentinel (e.g. 14-5).
            events.append([len(points) - 1, kind, _seconds(checkpoint["time"], high=9999)])
        else:
            raise ValueError("无法识别分支路点。")
    points.append(point(route["endPosition"]))
    return {"air": mode == "FLY", "waypoints": points, "events": events}


def _conditional_grid(raw, grid, route):
    """Return the traversable state required by authored waypoints, never open walls in bulk."""
    board, walkable, kinds = grid
    width, height = board["width"], board["height"]
    terrain = raw["mapData"]
    cells = set(walkable)
    changes = {}
    for (x, y), kind in kinds.items():
        point = (x, y)
        mask = terrain["tiles"][terrain["map"][y][x]]["passableMask"]
        if mask not in ("ALL", "WALK_ONLY") or point in cells:
            continue
        if kind == "tile_hole":
            changes[point] = "需经过坑洞，通行取决于单位或场地状态"
        elif kind not in ("tile_wall", "tile_forbidden"):
            # _terrain only removes visible roadblocks from passable non-hole tiles.
            changes[point] = "需先移除路障"
    cells.update(changes)
    start = _xy(route["startPosition"], width, height)
    end = _xy(route["endPosition"], width, height)
    if kinds[start] == "tile_wall":
        # 15-11 places the first point on the high ground. Only permit departure.
        changes[start] = "高台出场后转入地面"
        cells.add(start)
    if (
        kinds[end] == "tile_empty"
        and end not in cells
        and any(abs(x - end[0]) + abs(y - end[1]) == 1 for x, y in board["ends"])
    ):
        changes[end] = "目标点外的离场位置"
        cells.add(end)
    corrected = []
    for checkpoint in route.get("checkpoints") or []:
        if checkpoint["type"] == "MOVE" and checkpoint.get("reachOffset"):
            x, y = _xy(checkpoint["position"], width, height)
            if kinds[x, y] == "tile_wall":
                # OF-1 has a marker just inside the wall at y=-0.48, reached from
                # the adjacent road. Snap only a near-edge, unambiguous marker.
                offset = checkpoint["reachOffset"]
                _offset(offset)
                candidates = [
                    (x + dx, y + dy)
                    for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0))
                    if dx * offset["x"] - dy * offset["y"] >= 0.45 and (x + dx, y + dy) in walkable
                ]
                if len(candidates) == 1:
                    px, py = candidates[0]
                    changes[px, py] = "高台边缘偏移路点按邻接道路估算"
                    checkpoint = {**checkpoint, "position": {"row": height - 1 - py, "col": px}}
        corrected.append(checkpoint)
    return {**route, "checkpoints": corrected}, cells, changes


def _reference_trace(raw, route, idx, spawns, grid, sections, starts, blocked):
    board, walkable, kinds = grid
    points = _waypoints(route, board["width"], board["height"])
    first = spawns[0]["at"]
    meta = {"id": idx, "first": first, "count": sum(s["count"] for s in spawns), **points}
    # The script uses a dummy destination even for fixed nodes. Their actual
    # footprint is the spawn tile. Preserve the original endpoints in waypoints.
    enemies = {s["enemy"] for s in spawns}
    if enemies in (
        {"enemy_10082_mpweak"},
        {"enemy_1398_dhdcr"},
        {"enemy_1398_dhdcr_b"},
    ) and all(c["type"] == "WAIT_FOR_SECONDS" for c in route.get("checkpoints") or []):
        return {
            **meta,
            "path": points["waypoints"][:1],
            "waits": [[0, event[2]] for event in points["events"]],
            "jumps": [],
            "gates": [],
            "static": True,
            "safe_from": 1,
            "conditions": ["装置触发点，不按移动敌人拦截"],
        }

    def trace(r, cells):
        return _trace(
            r, idx, spawns, board, cells, kinds, sections, starts, blocked=blocked, reference=True
        )

    changes = {}
    try:
        row = trace(route, walkable)
    except ValueError:
        try:
            adjusted, cells, changes = _conditional_grid(raw, grid, route)
            row = trace(adjusted, cells)
        except ValueError:
            # Preserve invalid data for diagnostics. The bundle builder rejects it.
            return {**meta, "path": []}
    conditions = []
    earliest = max(row["jumps"], default=0)
    if len(row["path"]) == 1:
        conditions.append("原地驻留")
        row["static"] = True
        earliest = 1
    elif row["path"][0] in board["ends"]:
        conditions.append("从防守点出发")
        earliest = max(earliest, 1)
    for index, cell in enumerate(row["path"]):
        if (note := changes.get(tuple(cell))) is not None:
            # A scripted exit through a pit or beyond a blue gate affects no
            # earlier tile. In particular, retain the approach to MN-3's gate.
            if index + 1 < len(row["path"]):
                earliest = max(earliest, index + 1)
            if note not in conditions:
                conditions.append(note)
    if row["jumps"]:
        conditions.append("脚本转场或传送")
    offset = route.get("spawnOffset")
    if offset and max(abs(offset["x"]), abs(offset["y"])) > 0.5:
        conditions.append("出生点含跨格偏移")
        row["spawn_offset"] = [offset["x"], -offset["y"]]
        earliest = max(earliest, 1)
    if conditions:
        row.update(conditions=conditions, safe_from=earliest)
    return row | points


def _branches(raw, grid, blocked, events):
    # Branch phases have their own clocks and index extraRoutes. The game can
    # trigger them zero or multiple times, so they cannot contribute to totals.
    extra = _items(raw.get("extraRoutes") or [], 512)
    branches = []
    for key, branch in (raw.get("branches") or {}).items():
        for index, phase in enumerate(_items(branch["phases"], 256), 1):
            spawns = []
            for action in _items(phase["actions"], 512):
                if action["actionType"] == "ACTIVATE_PREDEFINED":
                    events.append(
                        {
                            "trigger": key,
                            "phase": index,
                            "at": _seconds(phase.get("preDelay", 0))
                            + _seconds(action.get("preDelay", 0)),
                            "action": action["actionType"],
                            "key": action["key"],
                            "count": _int(action.get("count", 1), 0, 999),
                            "interval": _seconds(action.get("interval", 0)),
                        }
                    )
                    continue
                if action["actionType"] != "SPAWN":
                    raise ValueError("未知分支指令。")
                route = _int(action["routeIndex"], 0, len(extra) - 1)
                first = _seconds(phase.get("preDelay", 0)) + _seconds(action.get("preDelay", 0))
                count = _int(action["count"], 1, 999)
                trace = _reference_trace(
                    raw,
                    extra[route],
                    route + 512,
                    [
                        {
                            "at": first,
                            "section": 1,
                            "wave": 1,
                            "count": count,
                            "enemy": action["key"],
                        }
                    ],
                    grid,
                    [{"start": _seconds(phase.get("preDelay", 0))}],
                    {1: 0},
                    blocked,
                )
                spawns.append(
                    {
                        "enemy": action["key"],
                        "route": route,
                        "delay": _seconds(action.get("preDelay", 0)),
                        "interval": _seconds(action.get("interval", 0)),
                        "harmless": bool(action.get("isUnharmfulAndAlwaysCountAsKilled")),
                        **trace,
                    }
                )
            if spawns:
                branches.append(
                    {
                        "trigger": key,
                        "phase": index,
                        "delay": _seconds(phase.get("preDelay", 0)),
                        "spawns": spawns,
                    }
                )
    return branches


def blocked_edges(raw, terrain):
    width, height = terrain["width"], terrain["height"]
    blocked = set()
    directions = {"DOWN": (0, 1), "UP": (0, -1), "LEFT": (-1, 0), "RIGHT": (1, 0)}
    for edge in _items(raw["mapData"].get("blockEdges") or [], 4096):
        if edge["blockMask"] != "WALK_ONLY":
            raise ValueError("不支持的路径封锁类型。")
        x, y = _xy(edge["pos"], width, height)
        dx, dy = directions[edge["direction"]]
        a, b = (x, y), (x + dx, y + dy)
        blocked.update(((a, b), (b, a)))
    return blocked


def _reference_routes(raw, grid, waves, sections, blocked):
    routes = raw["routes"]
    by_id = defaultdict(list)
    for wave in waves:
        for spawn in wave["spawns"]:
            by_id[spawn["route"]].append(spawn)
    starts = {w["index"]: w["start"] for w in waves}
    for idx, spawns in sorted(by_id.items()):
        yield _reference_trace(raw, routes[idx], idx, spawns, grid, sections, starts, blocked)


def reference(raw, stage, stage_id, reason):
    """Build-time reference for scripted mechanics. Never issue placement inputs."""
    _identity(raw, stage, stage_id)
    grid = _terrain(raw, reference=True)
    width, height = grid[0]["width"], grid[0]["height"]
    routes = _items(raw["routes"], 512)
    events = []
    waves, sections, total = _timing(raw, routes, reference=True, events=events)
    blocked = blocked_edges(raw, grid[0])
    return {
        "stage": stage,
        "stage_id": stage_id,
        "analysis_only": reason,
        "width": width,
        "height": height,
        "starts": grid[0]["starts"],
        "ends": grid[0]["ends"],
        "max_life": _int(raw["options"]["maxLifePoint"], 1, 999),
        "routes": list(_reference_routes(raw, grid, waves, sections, blocked)),
        "waves": waves,
        "sections": sections,
        "total": total,
        "branches": _branches(raw, grid, blocked, events),
        "events": events,
    }

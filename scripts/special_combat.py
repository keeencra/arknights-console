"""Compile normal-mode constraints and unit overrides for scripted CN levels offline."""

import json
import re
from collections import defaultdict

from core.automation import module_waves as waves

# Ordered blackboard keys are significant: the same key may be repeated on a timer.
_RULES = {
    "cbuff_max_cost": "开局费用上限",
    "char_exclude": "干员限制",
    "cbuff_excluded": "干员限制",
    "level_hidden_group_enable": "分组出场",
    "map_tile_blackb_assign": "地块状态变化",
    "global_forbid_location": "禁用格",
    "global_enemy_taunt_level_pow": "嘲讽修正",
    "enemy_attribute_mul": "敌方属性修正",
    "env_system_new": "环境系统",
    "env_gbuff_new": "环境修正",
    "env_gbuff_new_with_verify": "条件环境修正",
}
_COMMON_TILES = {
    "tile_road",
    "tile_floor",
    "tile_forbidden",
    "tile_empty",
    "tile_wall",
    "tile_start",
    "tile_flystart",
    "tile_end",
}


def enemy_index(folder):
    path = folder / "enemydata/enemy_database.json"
    if not path.is_file():
        path = folder / path.name
    if not path.is_file():
        raise ValueError("Missing enemy_database.json for special stages")
    return {r["Key"]: r["Value"] for r in json.loads(path.read_bytes())["enemies"]}


def _args(r):
    return [
        [v["key"], v["valueStr"] if v.get("valueStr") is not None else v["value"]]
        for v in r.get("blackboard") or []
    ]


def _units(raw, data, special, enemies):
    refs = {r["id"]: r for r in raw.get("enemyDbRefs") or []}
    by_name = {}

    def apply(spawn):
        name = spawn["enemy"]
        if name not in by_name:
            ref = refs.get(name, {})
            layers = []
            if ref.get("useDb", True):
                level = ref.get("level", 0)
                rows = {row["level"]: row["enemyData"] for row in enemies.get(name, ())}
                layers.extend(rows[i] for i in sorted(rows) if i <= level)
                if level not in rows:
                    raise ValueError(f"Missing {name} level {level}")
            layers.append(ref.get("overwrittenData") or {})
            flags = {}
            for layer in layers:
                for src, dst in (
                    ("notCountInTotal", "not_counted"),
                    ("lifePointReduce", "life_loss"),
                ):
                    cell = layer.get(src) or {}
                    if cell.get("m_defined"):
                        value = cell["m_value"]
                        if dst == "life_loss":
                            waves._int(value, 0, 999)
                        elif type(value) is not bool:
                            raise ValueError("无效计数设置。")
                        flags[dst] = value
            by_name[name] = flags
        spawn.update(by_name[name])

    normal = hostile = 0
    for wave in data["waves"]:
        for spawn in wave["spawns"]:
            apply(spawn)
            if spawn.get("hiddenGroup") and spawn["hiddenGroup"] not in special["active_groups"]:
                continue
            if not spawn.get("not_counted"):
                normal += spawn["count"]
                if not spawn.get("isUnharmfulAndAlwaysCountAsKilled"):
                    hostile += spawn["count"]
    for branch in data["branches"]:
        for spawn in branch["spawns"]:
            apply(spawn)
    special.update(normal_total=normal, hostile_total=hostile)


def compile_special(raw, data, enemies):
    """Emit only bounded map inputs. Runtime planning still requires explicit permission."""
    opts = raw["options"]
    if (
        any(
            opts.get(k)
            for k in ("isTrainingLevel", "isHardTrainingLevel", "isPredefinedCardsSelectable")
        )
        or opts.get("functionDisableMask", "NONE") != "NONE"
    ):
        raise ValueError("关卡限制编队或操作。")
    width, height = data["width"], data["height"]

    def point(p):
        return waves._xy(p, width, height)

    reserved = {point(p) for p in raw.get("tilesDisallowToLocate") or []}
    excluded = set(raw.get("excludeCharIdList") or [])
    groups = set()
    tags = set()
    limit = waves._int(opts["characterLimit"], 1, 12)
    cap = max_dp = waves._int(opts["maxCost"], 1, 999)
    preset = raw.get("predefines") or {}
    if preset.get("characterCards"):
        raise ValueError("关卡指定了预设干员卡。")
    rules = []
    for rune in raw.get("runes") or []:
        if rune.get("difficultyMask") not in ("NORMAL", "ALL"):
            continue
        key = rune["key"]
        if key not in _RULES:
            raise ValueError(f"未知普通难度规则 {key}。")
        tags.add(_RULES[key])
        args = _args(rune)
        rules.append(
            {
                "key": key,
                "args": args,
                "profession": rune["professionMask"],
                "buildable": rune["buildableMask"],
            }
        )
        params = dict(args)
        if key == "cbuff_max_cost":
            bound = params["max_cost"]
            if type(bound) not in (float, int) or not 1 <= bound <= max_dp or int(bound) != bound:
                raise ValueError("特殊费用上限无效。")
            cap = min(cap, int(bound))
        elif key in ("char_exclude", "cbuff_excluded"):
            excluded.update(params["char"].split("|"))
        elif key == "level_hidden_group_enable":
            groups.add(params["key"])
        elif key == "global_forbid_location":
            for location in params["location"].split("|"):
                match = re.fullmatch(r"\((\d+),(\d+)\)", location)
                if not match:
                    raise ValueError("无效禁用格坐标。")
                reserved.add(point({"row": int(match[1]), "col": int(match[2])}))

    buffs = [{"key": b["prefabKey"], "args": _args(b)} for b in raw.get("globalBuffs") or []]
    if buffs:
        tags.add("全局效果")
    if (
        raw.get("cameraPlugin")
        or any(a["key"] == "move_camera" for a in data["events"])
        or any("camera_plugin_name" == name for r in rules for name, _ in r["args"])
    ):
        tags.add("镜头移动")
        data["dynamic_camera"] = True

    def instances(key):
        rows = []
        for item in preset.get(key) or []:
            xy = point(item["position"])
            reserved.add(xy)
            cid = item["inst"]["characterKey"]
            rows.append(
                {
                    "id": cid,
                    "at": list(xy),
                    "hidden": bool(item.get("hidden")),
                    "alias": item.get("alias") or "",
                    "direction": item.get("direction", ""),
                }
            )
        return rows

    devices, ops = instances("tokenInsts"), instances("characterInsts")
    cards = [
        {
            "id": item["inst"]["characterKey"],
            "count": item["initialCnt"],
            "hidden": bool(item.get("hidden")),
        }
        for item in preset.get("tokenCards") or []
    ]
    excluded.update(op["id"] for op in ops)
    if ops:
        tags.add("预置干员")
    if devices:
        tags.add("预置装置")
    if cards:
        tags.add("装置卡")
    if waves._obstacles(raw):
        tags.add("可变障碍")
    if raw.get("branches"):
        tags.add("条件分支")
    if data["events"]:
        tags.add("脚本事件")
    tutorial = any(e["action"] == "STORY" and e.get("blocking") for e in data["events"])
    if tutorial:
        tags.add("教学剧情等待")
    if any(r.get("static") for r in data["routes"]):
        tags.add("固定触发点")

    board = raw["mapData"]
    ground, ranged = [], []
    cells = defaultdict(list)
    for y, row in enumerate(board["map"]):
        for x, idx in enumerate(row):
            tile = board["tiles"][idx]
            key = tile["tileKey"]
            if key not in _COMMON_TILES:
                cells[key].append([x, y])
            if (x, y) in reserved or tile.get("playerSideMask", "ALL") != "ALL":
                continue
            build = tile["buildableType"]
            if build in ("MELEE", "ALL"):
                ground.append([x, y])
            if build in ("RANGED", "ALL"):
                ranged.append([x, y])
    if cells:
        tags.add("特殊地形")
    blocked = [[list(a), list(b)] for a, b in sorted(waves.blocked_edges(raw, data)) if a < b]
    if blocked:
        tags.add("封锁边")
    for wave in data["waves"]:
        for spawn in wave["spawns"]:
            if spawn.get("isUnharmfulAndAlwaysCountAsKilled"):
                tags.add("非敌对单位")
            if spawn.get("hiddenGroup"):
                tags.add("分组出场")
            if spawn.get("blockFragment"):
                tags.add("分段等待")
    traces = [*data["routes"], *(s for b in data["branches"] for s in b["spawns"])]
    if any(not row["path"] for row in traces):
        raise ValueError(f"Unresolved path in {data['stage']}")
    if any(row["path"][-1] not in data["ends"] for row in traces):
        tags.add("非防守终点")
    if any(row.get("jumps") for row in traces):
        tags.add("跨区转场")
    special = {
        "tutorial": tutorial,
        "rules": rules,
        "buffs": buffs,
        "tiles": [{"key": k, "points": v} for k, v in sorted(cells.items())],
        "blocked_edges": blocked,
        "active_groups": sorted(groups),
        "dp_cap": cap,
        "reserved": [list(p) for p in sorted(reserved)],
        "excluded": sorted(excluded),
        "devices": devices,
        "operators": ops,
        "cards": cards,
        "tags": sorted(tags),
    }
    _units(raw, data, special, enemies)
    data.update(
        ground=ground,
        ranged=ranged,
        max_dp=max_dp,
        initial_dp=waves._int(opts["initialCost"], 0, cap),
        dp_rate=1 / waves._seconds(opts["costIncreaseTime"], 0.01, 120),
        deploy_limit=waves._int(limit - len(ops), 1, 12),
        special=special,
    )
    return data

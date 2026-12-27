"""Hand-built CN-style grids. No account, MAA, or downloaded level is used here."""

import json
from copy import deepcopy

import pytest

from core.automation.module_waves import analyze, reference
from core.services import combat_stats
from scripts.build_combat_stats import bundled
from scripts.special_combat import compile_special


def pos(x, row):
    return {"col": x, "row": row}


def _route(start, end, *points, mode="WALK"):
    return {
        "motionMode": mode,
        "startPosition": start,
        "endPosition": end,
        "checkpoints": list(points),
    }


def spawn(route=0, count=2, delay=1, interval=2):
    return {
        "actionType": "SPAWN",
        "routeIndex": route,
        "key": "enemy_test",
        "count": count,
        "preDelay": delay,
        "interval": interval,
    }


def _tile(prefix, build="NONE", high=False):
    return {
        "tileKey": "tile_" + prefix,
        "buildableType": build,
        "heightType": "HIGHLAND" if high else "LOWLAND",
        "passableMask": "FLY_ONLY" if high else "ALL",
    }


def level(stage="1-7", stage_id="main_01-07"):
    return {
        "stageId": stage_id,
        "code": stage,
        "levelId": None,
        "options": {"initialCost": 10, "maxCost": 99, "costIncreaseTime": 2.0, "characterLimit": 8},
        "mapData": {
            "tiles": [
                _tile("road", "MELEE"),
                _tile("end"),
                _tile("start"),
                _tile("wall", "RANGED", True),
                _tile("flystart", high=True),
                _tile("telin"),
                _tile("telout"),
                _tile("volcano", "MELEE"),
            ],
            "map": [
                [3, 3, 3, 3, 3, 3],
                [1, 0, 0, 0, 0, 2],
                [3, 3, 3, 3, 3, 4],
                [1, 0, 0, 0, 0, 2],
                [3, 3, 3, 3, 3, 3],
            ],
        },
        "routes": [
            _route(
                pos(5, 3),
                pos(0, 3),
                {"type": "MOVE", "position": pos(2, 3)},
                {"type": "WAIT_FOR_SECONDS", "time": 3.5},
            ),
            _route(pos(5, 1), pos(0, 1), {"type": "WAIT_CURRENT_FRAGMENT_TIME", "time": 11}),
            _route(pos(5, 2), pos(0, 3), {"type": "MOVE", "position": pos(2, 2)}, mode="FLY"),
            {"motionMode": "E_NUM"},  # UI-only index. Must not be treated as a hostile path.
        ],
        "enemyDbRefs": [{"id": "enemy_test"}],
        "waves": [
            {
                "preDelay": 1,
                "postDelay": 4,
                "fragments": [
                    {"actions": [{"actionType": "STORY", "routeIndex": 3}]},
                    {
                        "preDelay": 3,
                        "actions": [spawn(), {"actionType": "PREVIEW_CURSOR", "routeIndex": 3}],
                    },
                    {"preDelay": 2, "actions": [spawn(2, 1, 2)]},
                ],
            },
            {
                "preDelay": 3,
                "fragments": [{"preDelay": 1, "actions": [spawn(1, 3, 2), spawn(0, 1, 0)]}],
            },
        ],
    }


def read(raw):
    return analyze(raw, "1-7", "main_01-07")


def test_routes_flip_only_native_positions_and_count_real_spawns():
    raw = level()
    original = deepcopy(raw)
    plan = read(raw)
    assert raw == original and json.loads(json.dumps(plan, allow_nan=False)) == plan
    assert plan["width"] == 6 and plan["height"] == 5 and plan["total"] == 7
    assert plan["initial_dp"] == 10 and plan["max_dp"] == 99 and plan["dp_rate"] == 0.5
    assert plan["deploy_limit"] == 8
    assert plan["starts"] == [[5, 1], [5, 2], [5, 3]] and plan["ends"] == [[0, 1], [0, 3]]
    top, bottom, air = plan["routes"]
    assert [r["id"] for r in plan["routes"]] == [0, 1, 2]
    assert top["path"] == [[x, 1] for x in reversed(range(6))]
    assert not top["air"] and top["waits"] == [[3, 3.5]] and top["count"] == 3
    assert bottom["path"] == [[x, 3] for x in reversed(range(6))]
    assert bottom["waits"] == [[0, 9.0]] and bottom["gates"] == [
        [0, "WAIT_CURRENT_FRAGMENT_TIME", 11.0]
    ]
    assert air["path"][0] == [5, 2] and [2, 2] in air["path"] and air["path"][-1] == [0, 1]
    assert air["air"] and air["count"] == 1
    assert len(plan["ground"]) == 8 and len(plan["ranged"]) == 17
    assert [(w["start"], w["first"], w["count"], w["before"]) for w in plan["waves"]] == [
        (1, 5, 3, 0),
        (18, 19, 4, 3),
    ]
    assert [(s["start"], s["first"], s["count"], s["before"]) for s in plan["sections"]] == [
        (4, 5, 2, 0),
        (9, 11, 1, 2),
        (19, 19, 4, 3),
    ]
    assert [s["route"] for s in plan["waves"][1]["spawns"]] == [0, 1]


def test_absolute_gates_only_wait_for_remaining_time_after_prior_waits():
    raw = level()
    # First spawn at 5s, with wave start at 1s and fragment start at 4s.
    raw["routes"][0]["checkpoints"] = [
        {"type": "WAIT_FOR_SECONDS", "time": 2.5},
        {"type": "WAIT_CURRENT_FRAGMENT_TIME", "time": 6},
        {"type": "WAIT_CURRENT_WAVE_TIME", "time": 12},
        {"type": "MOVE", "position": pos(2, 3)},
        {"type": "WAIT_FOR_SECONDS", "time": 1},
        {"type": "WAIT_CURRENT_TIME", "time": 11},
        {"type": "WAIT_CURRENT_TIME", "time": 16},
    ]
    route = read(raw)["routes"][0]
    assert route["waits"] == [[0, 2.5], [0, 2.5], [0, 3], [3, 1], [3, 0], [3, 2]]
    assert route["gates"] == [
        [0, "WAIT_CURRENT_FRAGMENT_TIME", 6],
        [0, "WAIT_CURRENT_WAVE_TIME", 12],
        [3, "WAIT_CURRENT_TIME", 11],
        [3, "WAIT_CURRENT_TIME", 16],
    ]


def test_occupied_forbidden_and_hazard_tiles_not_in_deployment_options():
    raw = level()
    raw["predefines"] = {"tokenInsts": [{"position": pos(1, 3)}]}
    raw["tilesDisallowToLocate"] = [pos(2, 0)]
    raw["mapData"]["map"][1][4] = 7
    raw["routes"][0]["startPosition"] = pos(4, 3)
    plan = read(raw)
    assert [1, 1] not in plan["ground"] and [4, 1] not in plan["ground"]
    assert [2, 4] not in plan["ranged"] and [2, 0] in plan["ranged"]
    assert plan["routes"][0]["path"][0] == [4, 1]


def test_detour_uses_walkable_tiles_and_preserves_return_via_same_tile():
    raw = level()
    raw["mapData"]["map"][1][3] = 3
    raw["mapData"]["map"][0] = [3, 3, 0, 0, 0, 3]
    raw["routes"][0]["startPosition"] = pos(1, 3)
    raw["routes"][0]["checkpoints"] = [{"type": "MOVE", "position": pos(4, 3)}]
    route = read(raw)["routes"][0]
    assert [3, 1] not in route["path"] and route["path"].count([3, 0]) == 2
    assert route["path"][0] == [1, 1] and route["path"][-1] == [0, 1]


def test_teleport_does_not_walk_through_the_gap():
    raw = level()
    raw["mapData"]["map"][1] = [1, 6, 3, 3, 5, 2]
    raw["routes"][0]["checkpoints"] = [
        {"type": "MOVE", "position": pos(4, 3)},
        {"type": "DISAPPEAR"},
        {"type": "WAIT_FOR_SECONDS", "time": 12},
        {"type": "APPEAR_AT_POS", "position": pos(1, 3)},
    ]
    route = read(raw)["routes"][0]
    assert route["jumps"] == [2] and route["path"] == [[5, 1], [4, 1], [1, 1], [0, 1]]
    raw["routes"][0]["checkpoints"].pop()
    with pytest.raises(ValueError):
        read(raw)


@pytest.mark.parametrize(
    "patch",
    [
        {"count": True},
        {"count": 0},
        {"count": 1000},
        {"routeIndex": -1},
        {"routeIndex": 3},
        {"routeIndex": False},
        {"preDelay": -1},
        {"interval": float("nan")},
        {"preDelay": float("inf")},
        {"key": "unknown"},
        {"actionType": "RANDOM_SPAWN"},
        {"hiddenGroup": "mode"},
        {"randomType": "ONE"},
        {"randomSpawnGroupKey": "random"},
        {"blockFragment": True},
        {"isUnharmfulAndAlwaysCountAsKilled": True},
        {"managedByScheduler": False},
    ],
)
def test_bad_or_ambiguous_spawn_is_not_silently_dropped(patch):
    raw = level()
    raw["waves"][0]["fragments"][1]["actions"][0].update(patch)
    with pytest.raises(ValueError):
        read(raw)


@pytest.mark.parametrize(
    "edit",
    [
        lambda raw: raw.update(stageId="main_01-08"),
        lambda raw: raw.update(code="1-8"),
        lambda raw: raw.update(levelId="obt/main/level_main_01-08"),
        lambda raw: raw.update(waves=[]),
        lambda raw: raw.update(branches={"unknown": {"phases": []}}),
        lambda raw: raw.update(predefines={"characterInsts": [{}]}),
        lambda raw: raw["options"].update(costIncreaseTime=0),
        lambda raw: raw["options"].update(characterLimit=0),
        lambda raw: raw["options"].update(initialCost=105),
        lambda raw: raw["options"].update(isTrainingLevel=True),
        lambda raw: raw["mapData"].update(blockEdges=[{}]),
        lambda raw: raw["mapData"]["map"][0].pop(),
        lambda raw: raw["mapData"]["map"][1].__setitem__(1, 3),
        lambda raw: raw["mapData"]["map"][2].__setitem__(1, -1),
        lambda raw: raw["routes"][0].update(startPosition=pos(6, 1)),
        lambda raw: raw["routes"][0].update(endPosition=pos(1, 3)),
        lambda raw: raw["routes"][0].update(motionMode="UNKNOWN"),
        lambda raw: raw["routes"][0].update(checkpoints=[{"type": "UNSUPPORTED"}]),
        lambda raw: raw["routes"][0].update(checkpoints=[{"type": "WAIT_FOR_SECONDS", "time": -1}]),
    ],
)
def test_reject_unverifiable_identity_terrain_and_motion(edit):
    raw = level()
    edit(raw)
    with pytest.raises(ValueError):
        read(raw)


def test_archive_covers_each_indexed_level_and_separates_special_rules():
    levels, records = combat_stats.levels(), combat_stats.forecasts()
    assert len(records) == len(levels) == 592
    assert records.keys() == levels.keys()
    planned = routes = waves = branches = 0
    for code, row in records.items():
        data = row["analysis"]
        assert data["stage"] == code and data["stage_id"] == row["id"] == levels[code]["id"]
        assert 0 < data["max_life"] < 1000
        assert data["waves"] and data["routes"]
        assert sum(w["count"] for w in data["waves"]) == data["total"]
        assert sum(s["count"] for s in data["sections"]) == data["total"]
        assert sum(r["count"] for r in data["routes"]) == data["total"]
        assert {s["route"] for w in data["waves"] for s in w["spawns"]} == {
            r["id"] for r in data["routes"]
        }
        routes += len(data["routes"])
        waves += len(data["waves"])
        branches += sum(len(b["spawns"]) for b in data.get("branches", []))
        for route in data["routes"]:
            points = route["path"]
            assert points and all(
                0 <= x < data["width"] and 0 <= y < data["height"] for x, y in points
            )
            assert 0 <= route.get("safe_from", 0) <= len(points)
            assert bool(route.get("static")) == (len(points) == 1)
        assert row["terrain"] and data["dp_rate"] > 0
        if data.get("analysis_only"):
            spec = data["special"]
            assert (
                spec["tags"] and 0 < spec["hostile_total"] <= spec["normal_total"] <= data["total"]
            )
            assert data["initial_dp"] <= spec["dp_cap"] <= data["max_dp"]
            assert data["deploy_limit"] > 0 and data["ground"] and data["ranged"]
            assert all(p not in spec["reserved"] for p in data["ground"] + data["ranged"])
            for branch in data["branches"]:
                for spawn in branch["spawns"]:
                    assert spawn["id"] == spawn["route"] + 512 and spawn["path"]
                    assert 0 <= spawn.get("safe_from", 0) <= len(spawn["path"])
        else:
            planned += 1
            assert "special" not in data
            assert all(r["path"] and r["path"][-1] in data["ends"] for r in data["routes"])
    assert (planned, routes, waves, branches) == (312, 14475, 652, 253)


def test_conditional_spawns_have_a_separate_clock_and_route_namespace():
    raw = level()
    raw["options"]["maxLifePoint"] = 5
    raw["extraRoutes"] = [raw["routes"][2]]
    raw["branches"] = {"conditional": {"phases": [{"preDelay": 10, "actions": [spawn(0, 5, 3)]}]}}
    with pytest.raises(ValueError):
        read(raw)
    data = reference(raw, "1-7", "main_01-07", "条件触发")
    assert data["total"] == 7 and data["max_life"] == 5
    assert not data["routes"][0]["air"]
    (branch,) = data["branches"]
    (action,) = branch["spawns"]
    assert branch["delay"] == 10 and action["delay"] == 3 and action["count"] == 5
    assert action["air"] and action["waypoints"][0] == [5, 2]
    raw["branches"]["conditional"]["phases"][0]["actions"][0]["routeIndex"] = 1
    with pytest.raises(ValueError):
        reference(raw, "1-7", "main_01-07", "条件触发")


def test_blocked_edge_preserves_waypoints_without_drawing_an_impossible_path():
    raw = level()
    raw["options"]["maxLifePoint"] = 3
    raw["mapData"]["blockEdges"] = [
        {"pos": pos(2, 3), "direction": "RIGHT", "blockMask": "WALK_ONLY"}
    ]
    with pytest.raises(ValueError):
        read(raw)
    data = reference(raw, "1-7", "main_01-07", "封锁边")
    top, bottom, air = data["routes"]
    assert not top["path"] and top["waypoints"] == [[5, 1], [2, 1], [0, 1]]
    assert bottom["path"] and air["path"]
    assert data["analysis_only"] and "deploy_limit" not in data
    with pytest.raises(ValueError, match="Unresolved path"):
        compile_special(raw, data, {})


def test_conditional_segments_static_spawns_and_moving_camera():
    def stage(code):
        return combat_stats.forecasts()[code]["analysis"]

    def route(code, rid):
        return next(row for row in stage(code)["routes"] if row["id"] == rid)

    assert route("14-19", 5)["spawn_offset"] == [-0.6, 0.2]
    assert route("14-9", 1)["static"]
    node = route("15-11", 24)
    assert node["static"] and node["path"] == [[2, 3]] and node["waypoints"][-1] == [6, 5]
    assert route("IS-8", 9)["jumps"] and len(route("IS-8", 9)["jumps"]) == 2
    assert route("MN-3", 27)["safe_from"] == 0
    assert route("R8-8", 3)["safe_from"] == 1
    assert any("路障" in x for x in route("R8-2", 1)["conditions"])
    assert any("坑洞" in x for x in route("SL-3", 0)["conditions"])
    assert route("OF-1", 1)["waypoints"] != route("OF-1", 1)["path"]
    assert [5, 1] not in route("OF-1", 1)["path"]
    assert stage("16-16")["dynamic_camera"] and stage("0-6")["special"]["tutorial"]
    assert stage("12-10")["special"]["dp_cap"] == 20
    assert [10, 5] in stage("14-12")["special"]["reserved"]
    assert [7, 5] in stage("14-12")["special"]["reserved"]


def test_enemy_overrides_rule_groups_and_real_occupancy_are_independent():
    def rune(key, name, value):
        return {
            "key": key,
            "difficultyMask": "NORMAL",
            "professionMask": 1023,
            "buildableMask": "ALL",
            "blackboard": [{"key": name, "valueStr": value}],
        }

    raw = level()
    raw["options"]["maxLifePoint"] = 3
    raw["runes"] = [
        rune("char_exclude", "char", "char_one|char_two"),
        rune("level_hidden_group_enable", "key", "normal"),
    ]
    raw["predefines"] = {
        "characterInsts": [{"inst": {"characterKey": "char_three"}, "position": pos(3, 3)}]
    }
    raw["waves"][0]["fragments"][1]["actions"][0]["hiddenGroup"] = "raid"
    raw["waves"][0]["fragments"][2]["actions"][0]["hiddenGroup"] = "normal"
    raw["waves"][1]["fragments"][0]["actions"][0]["isUnharmfulAndAlwaysCountAsKilled"] = True
    raw["enemyDbRefs"][0]["overwrittenData"] = {
        "notCountInTotal": {"m_defined": True, "m_value": False}
    }
    db = {
        "enemy_test": [
            {
                "level": 0,
                "enemyData": {
                    "notCountInTotal": {"m_defined": True, "m_value": True},
                    "lifePointReduce": {"m_defined": True, "m_value": 1},
                },
            }
        ]
    }
    data = compile_special(raw, reference(raw, "1-7", "main_01-07", "条件"), db)
    spec = data["special"]
    assert spec["normal_total"] == 5 and spec["hostile_total"] == 2
    assert data["deploy_limit"] == 7 and [3, 1] not in data["ground"]
    assert spec["excluded"] == ["char_one", "char_three", "char_two"]
    assert data["sections"][0]["spawns"][0]["life_loss"] == 1
    raw["runes"].append(rune("UNKNOWN", "key", "value"))
    with pytest.raises(ValueError, match="未知普通难度规则"):
        compile_special(raw, data, db)


def test_modifiers_apply_to_the_selected_difficulty_and_life_must_be_verified():
    raw = level()
    raw["options"]["maxLifePoint"] = 3
    raw["runes"] = [{"difficultyMask": "FOUR_STAR", "key": "cbuff_max_cost"}]
    assert read(raw)["max_life"] == 3
    for difficulty in ("ALL", "NORMAL"):
        raw["runes"][0]["difficultyMask"] = difficulty
        with pytest.raises(ValueError):
            read(raw)
    raw["runes"] = []
    raw["options"]["maxLifePoint"] = True
    with pytest.raises(ValueError):
        read(raw)


def test_archive_rebuild_refuses_missing_and_mismatched_stages(tmp_path):
    stages = {"1-7": combat_stats.levels()["1-7"]}
    with pytest.raises(ValueError, match="Missing level"):
        bundled(tmp_path, stages)
    path = tmp_path / (stages["1-7"]["path"] + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(level(stage_id="main_01-08")))
    with pytest.raises(ValueError):
        bundled(tmp_path, stages)
    path.write_text(json.dumps(level()))
    assert bundled(tmp_path, stages)["1-7"]["analysis"]["total"] == 7

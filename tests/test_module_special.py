"""No live client. Exercise script filtering and sealing of alternate deployment tiles."""

from copy import deepcopy

import pytest
import test_module_tactics as demo

from core.automation import (
    module_forecast,
    module_interception,
    module_jobs,
    module_special,
    module_tactics,
)
from core.config import DailyPolicy
from core.services.combat_stats import forecasts

POLICY = DailyPolicy(
    **(
        demo.POLICY.model_dump()
        | {
            "module_special": True,
            "module_live": True,
            "module_live_deploy": True,
            "module_tracking": True,
            "module_reposition": True,
        }
    )
)


@pytest.fixture
def box():
    return demo.box.__wrapped__()


@pytest.fixture
def script():
    grid = demo.data.__wrapped__()
    return {
        **grid,
        "ends": [[6, 1], [6, 3]],
        "analysis_only": "普通难度有特殊环境、费用或能力修正。",
        "total": 20,
        "special": {
            "excluded": [],
            "reserved": [],
            "active_groups": ["normal"],
            "dp_cap": 20,
            "tags": ["开局费用上限"],
            "hostile_total": 20,
            "normal_total": 20,
        },
    }


def _job(box, data, p=POLICY, **rule):
    return module_tactics.plan(demo.ROUTE, demo.TARGET, box, p, rule, data)


def test_special_requires_separate_grant_and_preflight(script, box):
    assert _job(box, script, demo.POLICY) is None
    record = {"id": "main_01-07", "analysis": script}
    assert not module_forecast.candidates(demo.ROUTE, demo.TARGET, box, POLICY, "", {}, record)
    assert "仅供分析" in module_forecast.describe("1-7", script)
    script["special"]["tutorial"] = True
    assert "需先完成关内教学" in module_forecast.describe("1-7", script, True)
    assert _job(box, script | {"special": {}}) is None
    assert _job(box, script | {"deploy_limit": 0}) is None
    script["special"]["dp_cap"] = 18
    assert _job(box, script) is None
    script["special"].update(dp_cap=20, excluded=["char_140_whitew"])
    assert _job(box, script) is None


def test_difficulty_conditional_script_and_harmless_spawns(script, box):
    first = script["waves"][0]["spawns"]
    for hidden in ("raid", "normal"):
        first.append({**first[0], "hiddenGroup": hidden, "count": 4})
    first.append({**first[0], "count": 5, "route": 22, "isUnharmfulAndAlwaysCountAsKilled": True})
    first.append({**first[0], "route": 23, "not_counted": True, "life_loss": 0})
    script["special"].update(hostile_total=24, normal_total=29)
    extra = {
        **script["routes"][0],
        "route": 0,
        "id": 512,
        "harmless": False,
        "count": 1,
        "delay": 4,
    }
    script["branches"] = [
        {
            "delay": 6,
            "spawns": [extra, extra, {"harmless": True}, {"harmless": False, "life_loss": 0}],
        }
    ]
    original = deepcopy(script)
    prepared, info = module_special.prepare(script)
    assert script == original
    assert info["branches"] == 1 and info["conditional"]
    assert (info["hud_min"], info["hud_max"]) == (24, 29)
    assert prepared["waves"][1]["before"] == 12
    assert prepared["routes"][-1]["id"] == 512
    assert prepared["routes"][-1]["first"] == 10
    assert prepared["routes"][-1]["count"] == 2
    _, plan = _job(box, script)
    assert plan["special"] == info | {"fire_only": 0}
    assert any(512 in post["lanes"] for post in plan["live"]["posts"])
    extra["id"] = 1
    assert _job(box, script) is None


def test_only_safe_segment_before_defence_may_be_blocked(script, box):
    script["routes"][0].update(safe_from=5)
    script["routes"][0]["path"].extend([[5, 1], [4, 1]])
    prepared, _ = module_special.prepare(script)
    assert prepared["routes"][0]["path"] == [[5, 1], [6, 1]]
    job, plan = _job(box, script, first=True)
    blocker = next(i for i, p in enumerate(plan["live"]["posts"]) if p["core"] and 1 in p["lanes"])
    assert job["actions"][blocker]["location"] == [5, 1]
    script["routes"][0]["safe_from"] = 6
    assert _job(box, script) is None


def test_use_actual_ranged_attack_for_unbuildable_lane(script, box):
    script["ground"] = [p for p in script["ground"] if p[1] == 1]
    _, plan = _job(box, script)
    assert any(
        post["core"] and post["group"] == "fire" and post["lanes"] == [2]
        for post in plan["live"]["posts"]
    )
    del box["克洛丝"]
    assert _job(box, script) is None


@pytest.mark.parametrize("radius", [1, 2, 3])
def test_shift_cells_are_legal_disjoint_and_retain_healing(script, box, radius):
    script["special"]["reserved"] = [[4, 1], [5, 3]]
    p = POLICY.model_copy(update={"module_shift_radius": radius})
    original = deepcopy(script)
    job, plan = _job(box, script, p)
    assert _job(dict(reversed(box.items())), script, p) == (job, plan)
    assert script == original
    posts = plan["live"]["posts"]
    moves = [m for m in job["actions"] if m["type"] == "Deploy"]
    used = {tuple(m["location"]) for m in moves}
    assert used.isdisjoint(map(tuple, script["special"]["reserved"]))
    team = module_tactics._team(demo.ROUTE, demo.TARGET, box, p, {}, 20)
    healers = [
        module_tactics._reach(team[m["name"]], m["location"], m["direction"])
        for m, post in zip(moves, posts, strict=True)
        if post["group"] == "heal"
    ]
    assert healers
    assert any(post["alternatives"] for post in posts)
    for move, post in zip(moves, posts, strict=True):
        if post["group"] == "heal":
            assert not post["alternatives"] and not post["coverage"]
        for alt in post["alternatives"]:
            xy = tuple(alt["location"])
            assert alt["location"] not in script["special"]["reserved"]
            assert xy not in used
            used.add(xy)
            assert set(post["lanes"]) <= set(alt["lanes"]) and alt["coverage"]
            assert 1 <= sum(abs(a - b) for a, b in zip(xy, move["location"], strict=True)) <= radius
            assert all(tuple(move["location"]) not in h or xy in h for h in healers)
    _, standby = _job(box, script, p.model_copy(update={"module_reposition": False}))
    assert all("alternatives" not in post for post in standby["live"]["posts"])


def test_forecast_binds_verified_layout_and_describes_alternate_positions(script, box, monkeypatch):
    calls = []
    level = {"verified": True}
    record = {"analysis": script, "terrain": "sealed"}
    monkeypatch.setattr(module_forecast, "verify_map", lambda *_: level)
    monkeypatch.setattr(
        module_interception,
        "bind_tracking",
        lambda live, raw, board: calls.append((live, raw, board)),
    )
    plans = module_forecast.candidates(demo.ROUTE, demo.TARGET, box, POLICY, "", {}, record)
    assert calls and len(calls) == len(plans)
    for chosen, (live, raw, board) in zip(plans, calls, strict=True):
        assert board is level and raw is script and live is chosen["plan"]["live"]
        text = module_forecast.annotation(chosen | {"deployment": chosen["plan"]["deployment"]})
        assert "开局费用上限" in text and "备选部署" in text


def test_blue_spawn_does_not_end_a_flight_before_takeoff():
    row = {"id": 7, "air": True, "path": [[0, 1], [1, 1], [2, 1], [3, 1]], "jumps": [2]}
    defense = {(0, 1), (3, 1)}
    assert module_special._approach(row, defense, 1, 3)["jumps"] == [2]
    cropped = module_special._approach({**row, "safe_from": 1}, defense, 1, 3)
    assert cropped["path"] == row["path"][1:] and cropped["jumps"] == [1]
    assert module_special._approach({**row, "static": True}, defense, 1, 3) is None


def test_all_special_profiles_generate_under_permitted_prerequisite_conditions():
    # Exercise the planner as for a normal prerequisite: owned units, no
    # mandatory target. This only verifies proposed actions, never clears a map.
    names = {
        "拉普兰德",
        "芬",
        "香草",
        "克洛丝",
        "流星",
        "能天使",
        "蛇屠箱",
        "米格鲁",
        "末药",
        "调香师",
        "玫兰莎",
        "白雪",
        "安德切尔",
    }
    box = module_jobs.roster(
        [
            {
                **demo._operator(cid),
                "elite": len(item["caps"]) - 1,
                "level": item["caps"][-1],
            }
            for cid, item in module_jobs.catalog()["operators"].items()
            if item["name"] in names
        ]
    )
    assert box.keys() == names
    policy = POLICY.model_copy(
        update={"module_allow_air": True, "module_lane_limit": 5, "module_optimize": False}
    )
    special = {
        code: record for code, record in forecasts().items() if record["analysis"].get("special")
    }
    assert len(special) == 280
    tutorials = set()
    for code, record in special.items():
        route = demo.ROUTE.model_copy(update={"stage": code, "skill": 0})
        data = record["analysis"]
        rules = data["special"]
        (candidate,) = module_forecast.candidates(route, None, box, policy, "", None, record)
        plan = candidate["plan"]
        if plan["special"]["tutorial"]:
            tutorials.add(code)
        assert plan["lanes"] <= 5 and plan["live"]["camera"] is None
        assert all(dp <= rules["dp_cap"] for _, dp, _ in plan["dp"])
        assert {box[name]["id"] for name, _, _ in plan["dp"]}.isdisjoint(rules["excluded"])
        moves = [a for a in candidate["content"]["actions"] if a["type"] == "Deploy"]
        assert 0 < len(moves) <= data["deploy_limit"]
        occupied = set(map(tuple, rules["reserved"]))
        for move, post in zip(moves, plan["live"]["posts"], strict=True):
            for option in (move, *post["alternatives"]):
                point = option["location"]
                assert tuple(point) not in occupied and (
                    point in data["ground"] or point in data["ranged"]
                )
                occupied.add(tuple(point))
        if code == "R8-8":
            assert plan["special"]["fire_only"] and plan["lanes"] == 5
            assert "依赖远程火力" in module_forecast.annotation(
                candidate | {"deployment": plan["deployment"]}
            )
    assert tutorials == {"0-6", "S2-8"}

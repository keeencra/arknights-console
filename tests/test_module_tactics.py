"""Deterministic tactics planning on synthetic, already analysed stage data."""

from copy import deepcopy

import pytest

from core.automation import module_jobs, module_tactics
from core.config import DailyPolicy, ModuleRoute

ROUTE = ModuleRoute(module="uniequip_002_whitew", mission=1, stage="1-7", mode="prts")
TARGET = "拉普兰德"
POLICY = DailyPolicy(
    module_generate=True,
    module_wave_analysis=True,
    module_complex=True,
    module_optimize=True,
    module_skill_timing="burst",
)


def _operator(cid):
    spec = module_jobs.catalog()["operators"][cid]
    return {
        "id": cid,
        "name": spec["name"],
        "level": 30,
        "elite": 1,
        "skill_level": 7,
        "skills": [0] * len(spec["mastery"]),
    }


@pytest.fixture
def box():
    return module_jobs.roster(
        [
            _operator(cid)
            for cid in (
                "char_140_whitew",
                "char_123_fang",
                "char_240_wyvern",
                "char_124_kroos",
                "char_150_snakek",
                "char_181_flower",
            )
        ]
    )


def _route(route_id, y, air=False):
    return {
        "id": route_id,
        "air": air,
        "count": 10,
        "path": [[x, y] for x in range(7)],
        "first": route_id * 10,
        "waits": [],
    }


def _section(index, before, count, routes):
    return {
        "index": index,
        "count": count * len(routes),
        "before": before,
        "spawns": [
            {"route": r, "at": index * 60, "interval": 4 if index == 1 else 0.3, "count": count}
            for r in routes
        ],
    }


@pytest.fixture
def data():
    return {
        "width": 7,
        "height": 5,
        "ground": [[x, y] for y in (1, 3) for x in range(1, 6)],
        "ranged": [[x, 2] for x in range(1, 6)],
        "routes": [_route(1, 1), _route(2, 3)],
        "waves": [_section(1, 0, 4, [1, 2]), _section(2, 8, 6, [1, 2])],
        "max_dp": 99,
        "initial_dp": 10,
        "dp_rate": 1,
        "deploy_limit": 6,
    }


def test_parallel_lanes_and_costs_are_explicit(box, data):
    original = deepcopy((box, data))
    rule = {"first": True, "stay": True, "skills": [2], "team": 5}
    job, info = module_tactics.plan(ROUTE, TARGET, box, POLICY, rule, data)
    assert original == (box, data)
    assert info["lanes"] == 2 and info["deployment"] == "balanced"
    assert job["opers"][0] == {"name": TARGET, "skill": 2, "skill_usage": 0}
    deployments = [a for a in job["actions"] if a["type"] == "Deploy"]
    assert deployments[0]["name"] == TARGET
    assert {tuple(a["location"]) for a in deployments[:2]} == {(4, 1), (4, 3)}
    assert {a["direction"] for a in deployments[:2]} == {"Left"}
    assert len({tuple(a["location"]) for a in deployments}) == len(deployments) <= 5
    cost = 0
    for action, (name, price, second) in zip(deployments, info["dp"], strict=True):
        assert action["name"] == name and price == action["costs"]
        cost += price
        assert second == max(0, cost - data["initial_dp"])
    assert module_jobs.compile_job(job, ROUTE, TARGET, box, 5, None, rule) == job
    assert module_tactics.plan(ROUTE, TARGET, dict(reversed(box.items())), POLICY, rule, data) == (
        job,
        info,
    )


def test_optimization_variants_new_actions_not_just_labels(box, data):
    plans = [module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data, variant=i) for i in range(4)]
    assert len({module_jobs.strategy(job) for job, _ in plans}) == 4
    assert [info["deployment"] for _, info in plans] == ["balanced", "defense", "rush", "balanced"]
    assert all(job["actions"][-1] == {"type": "SkillDaemon"} for job, _ in plans)
    assert all(job["stage_name"] == "1-7" and info["reason"] for job, info in plans)


@pytest.mark.parametrize("mode", ["auto", "burst", "off"])
def test_manual_skill_gates_never_force_passive_skills(mode, box, data):
    data["sections"] = data.pop("waves")
    data["waves"] = [_section(1, 0, 10, [1, 2])]
    policy = POLICY.model_copy(update={"module_skill_timing": mode})
    job, info = module_tactics.plan(ROUTE, TARGET, box, policy, {}, data)
    manual = {op["name"] for op in job["opers"] if op["name"] in ("香草", "调香师", "蛇屠箱")}
    assert manual
    assert not any(a["type"] == "Skill" for a in job["actions"])
    for unit in job["opers"]:
        assert unit["skill_usage"] == int(mode == "auto" and unit["name"] in manual)
    gates = [a for a in job["actions"] if a["type"] == "SkillUsage"]
    if mode == "burst":
        assert {a["name"] for a in gates} == manual
        assert all(a["kills"] == 6 and a["skill_usage"] == 1 for a in gates)
        assert dict(info["skills"]) == dict.fromkeys(manual, 6)
    else:
        assert not gates
        assert info["skills"] == (
            []
            if mode == "off"
            else [[op["name"], 0] for op in job["opers"] if op["name"] in manual]
        )


def test_air_requires_permission_and_real_range(box, data):
    data["routes"].append(_route(3, 0, True))
    data["waves"] = [_section(1, 0, 10, [1, 2, 3])]
    assert module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data) is None
    p = POLICY.model_copy(update={"module_allow_air": True})
    job, info = module_tactics.plan(ROUTE, TARGET, box, p, {}, data)
    assert info["lanes"] == 3
    anti = next(a for a in job["actions"] if a.get("name") == "克洛丝")
    assert anti["location"][1] == 2 and anti["direction"] == "Up"
    assert (
        module_tactics.plan(
            ROUTE, TARGET, box, p.model_copy(update={"module_lane_limit": 2}), {}, data
        )
        is None
    )
    assert module_tactics.plan(ROUTE, TARGET, box, p, {}, data | {"ranged": []}) is None
    del box["克洛丝"]
    assert module_tactics.plan(ROUTE, TARGET, box, p, {}, data) is None


def test_split_opening_prefers_affordable_blocker_except_when_target_must_go_first(box, data):
    data["initial_dp"] = 11
    job, info = module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data)
    assert info["dp"][0][1:] == [11, 0]
    assert job["actions"][1]["name"] == TARGET
    job, _ = module_tactics.plan(ROUTE, TARGET, box, POLICY, {"first": True}, data)
    assert job["actions"][0]["name"] == TARGET


@pytest.mark.parametrize(
    ("form", "profession", "position"),
    [
        ("char_1001_amiya2", "WARRIOR", "MELEE"),
        ("char_1037_amiya3", "MEDIC", "RANGED"),
    ],
)
def test_switched_amiya_cannot_borrow_caster_air_coverage(box, data, form, profession, position):
    amiya = _operator("char_002_amiya") | {"currentTmpl": "char_002_amiya", "elite": 2}
    box.update(module_jobs.roster([amiya]))
    data["routes"].append(_route(3, 0, True))
    data["waves"] = [_section(1, 0, 10, [1, 2, 3])]
    p = POLICY.model_copy(update={"module_allow_air": True})
    rule = {"form": form, "profession": profession, "switch_form": True}
    member = module_tactics._team(ROUTE, "阿米娅", box, p, rule, 99)["阿米娅"]
    assert member.position == position and member.role == profession and not member.air
    assert module_tactics.plan(ROUTE, "阿米娅", box, p, rule, data)
    del box["克洛丝"]
    assert module_tactics.plan(ROUTE, "阿米娅", box, p, rule, data) is None
    caster = {"form": "char_002_amiya", "profession": "CASTER"}
    assert module_tactics.plan(ROUTE, "阿米娅", box, p, caster, data)


def test_timed_skills_do_not_hold_up_essential_deployments(box, data):
    del box["芬"]
    for spawn in data["waves"][1]["spawns"]:
        spawn["at"] = 25
    job, info = module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data)
    assert dict(info["skills"])["香草"] == 6
    assert [a["type"] for a in job["actions"][:4]] == ["Deploy", "Deploy", "SkillUsage", "Deploy"]
    assert job["actions"][2]["name"] == "香草"
    for spawn in data["waves"][1]["spawns"]:
        spawn["at"] = 12
    job, info = module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data)
    assert dict(info["skills"])["香草"] == 0
    assert not any(a["type"] == "SkillUsage" for a in job["actions"])


def test_waiting_enemies_affect_deployment_order(box, data):
    data["routes"][0]["waits"] = [[0, 30]]
    job, _ = module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data)
    assert job["actions"][0]["location"] == [4, 3]


def test_intersections_reduce_required_defense_lines(box, data):
    data["routes"][1]["path"] = [[3, y] for y in range(5)]
    p = POLICY.model_copy(update={"module_lane_limit": 1, "module_generate_team": 1})
    job, info = module_tactics.plan(ROUTE, TARGET, box, p, {}, data)
    assert info["lanes"] == 1
    assert job["actions"][0]["location"] == [3, 1]
    assert len(job["opers"]) == 1
    assert module_tactics.plan(ROUTE, None, box, p, None, data)


@pytest.mark.parametrize(
    "limits",
    [
        {"module_lane_limit": 1},
        {"module_wave_limit": 1},
        {"module_prts_team": 1},
        {"module_generate_team": 1},
    ],
)
def test_policy_limits_are_binding(box, data, limits):
    assert (
        module_tactics.plan(ROUTE, TARGET, box, POLICY.model_copy(update=limits), {}, data) is None
    )


def test_no_plan_for_invalid_maps_unavailable_target_or_conditions(box, data):
    for rules in (
        {"deployed": 1},
        {"stage": "4-7"},
        {"deploys": 2},
        {"skills": [3]},
        {"unsupported": True},
        {"role": {"MEDIC": 2}},
    ):
        assert module_tactics.plan(ROUTE, TARGET, box, POLICY, rules, data) is None
    for patch in (
        {"max_dp": 8},
        {"dp_rate": 0},
        {"ground": []},
        {"routes": []},
        {"deploy_limit": 1},
    ):
        assert module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data | patch) is None
    for route in ({"mission": 0}, {"job_id": 123}, {"mode": "proxy"}):
        assert (
            module_tactics.plan(ROUTE.model_copy(update=route), TARGET, box, POLICY, {}, data)
            is None
        )
    assert module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data, 4) is None
    assert module_tactics.plan(ROUTE, None, module_jobs.Preset(), POLICY, {}, data) is None
    del box[TARGET]
    assert module_tactics.plan(ROUTE, TARGET, box, POLICY, {}, data) is None

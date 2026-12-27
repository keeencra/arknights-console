"""Offline PRTS formation tests with fabricated ownership, requirements and actions."""

import json
from copy import deepcopy
from itertools import permutations
from random import Random

import pytest

from core.automation import module_adapt as matcher
from core.automation import module_jobs as jobs
from core.config import DailyPolicy, ModuleRoute
from core.planners.training import catalog

TARGET = "调香师"
ROUTE = ModuleRoute(module="uniequip_002_fixt", mission=1, stage="1-7", mode="prts", skill=1)


def roster(*names):
    rows = []
    for cid, op in catalog()["operators"].items():
        if op["name"] in names:
            rows.append(
                {
                    "id": cid,
                    "name": op["name"],
                    "elite": len(op["caps"]) - 1,
                    "level": op["caps"][-1],
                    "skill_level": 7,
                    "skills": [2] * len(op["mastery"]),
                }
            )
    return jobs.roster(rows)


def job(*names):
    names = (TARGET, *names)
    return {
        "stage_name": "1-7",
        "opers": [{"name": name, "skill": 1} for name in names],
        "actions": [
            {"type": "Deploy", "name": name, "location": [i, 3], "direction": "Left"}
            for i, name in enumerate(names)
        ],
    }


def test_replace_actions_and_recheck_original_against_current_roster():
    raw = job("能天使")
    raw["opers"][1].update(
        skill=2,
        skill_usage=2,
        skill_times=3,
        requirements={"elite": 2, "level": 60, "skillLevel": 9},
    )
    raw["actions"] += [
        {"type": "技能用法", "name": "能天使", "skill_usage": 1},
        {"type": "Skill", "name": "能天使"},
        {"type": "Retreat", "name": "能天使"},
    ]
    original = deepcopy(raw)
    p = DailyPolicy(module_substitute="similar", module_low_cost=True)
    box = roster(TARGET, "克洛丝", "杰西卡", "白雪", "蓝毒")
    compiled, extra = matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    assert raw == original
    assert extra == {"support": "", "replacements": [["能天使", "杰西卡"]]}
    assert compiled["opers"][1] == {**original["opers"][1], "name": "杰西卡"}
    assert all(a["name"] == "杰西卡" for a in compiled["actions"][1:])
    preview = matcher.estimate({"opers": raw["opers"]}, ROUTE, TARGET, box, p)
    assert preview == matcher.rank(compiled, extra, p)
    box["杰西卡"]["skills"][1] = 1
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None, {"rarity": ["4"]})
    box.update(roster("能天使"))
    assert matcher.adapt(raw, ROUTE, TARGET, box, p, None)[1]["replacements"] == []


def test_prefer_original_group_and_reserve_fixed_owners():
    raw = job("狙击组", "流星")
    raw["opers"].pop(1)
    raw["groups"] = [
        {"name": "狙击组", "opers": [{"name": n, "skill": 1} for n in ("能天使", "流星", "蓝毒")]}
    ]
    box = roster(TARGET, "流星", "蓝毒", "克洛丝")
    p = DailyPolicy(module_low_cost=True, module_substitute="similar", module_support=True)
    compiled, extra = matcher.adapt(json.dumps(raw), ROUTE, TARGET, box, p, None)
    assert extra == {"support": "", "replacements": []}
    assert [a["name"] for a in compiled["actions"]] == [TARGET, "蓝毒", "流星"]
    box.pop("蓝毒")
    compiled, extra = matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    assert not extra["support"] and compiled["actions"][1]["name"] == "克洛丝"
    assert len({u["name"] for u in compiled["opers"]}) == 3


def test_manual_mapping_respects_position_and_substitution_budget():
    raw = job("能天使", "蓝毒")
    box = roster(TARGET, "白雪", "流星", "远山")
    rules = [
        {"source": "能天使", "replacement": "流星"},
        {"source": "能天使", "replacement": "白雪"},
        {"source": "蓝毒", "replacement": "流星"},
    ]
    p = DailyPolicy(module_substitute="manual", module_substitutions=rules)
    _, extra = matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    assert extra["replacements"] == [["能天使", "白雪"], ["蓝毒", "流星"]]
    p.module_substitute_limit = 1
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    p.module_substitutions[1].replacement = "远山"
    box.pop("流星")
    with pytest.raises(ValueError):
        matcher.adapt(job("能天使"), ROUTE, TARGET, box, p, None)
    with pytest.raises(ValueError):
        matcher.adapt(
            job("能天使"), ROUTE, TARGET, box, DailyPolicy(module_substitute="similar"), None
        )


def test_single_loan_is_explicit_and_does_not_add_owned_evidence():
    raw = job("能天使")
    raw["opers"][1].update(skill=3, requirements={"elite": 2})
    box = roster(TARGET)
    before = deepcopy(box)
    for p in [DailyPolicy(), DailyPolicy(module_support=True, module_support_names=["杰西卡"])]:
        with pytest.raises(ValueError):
            matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    p = DailyPolicy(module_support=True, module_support_names=["能天使"])
    compiled, extra = matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    assert extra == {"support": "能天使", "replacements": []}
    assert compiled == raw and box == before
    p.module_support_names = []
    with pytest.raises(ValueError):
        matcher.adapt(job("能天使", "蓝毒"), ROUTE, TARGET, box, p, None)
    box[TARGET]["elite"] = 1
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)


@pytest.mark.parametrize(
    "patch",
    [
        {"skill": 0},
        {"name": "未知干员"},
        {"name": "克洛丝"},
        {"requirements": {"elite": 1}},
        {"requirements": {"skill_level": 7}},
        {"requirements": {"skill_level": 8}},
        {"requirements": {"skill_mastery": 1}},
        {"requirements": {"module": 1}},
        {"requirements": {"level": 2}},
        {"requirements": {"potentiality": 2}},
        {"requirements": {"unknown": 0}},
    ],
)
def test_loan_without_verifiable_minimum_rejected(patch):
    raw = job(patch.get("name", "能天使"))
    raw["opers"][1].update(patch)
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, roster(TARGET), DailyPolicy(module_support=True), None)


def test_never_change_target_or_borrow_an_owned_undertrained_operator():
    p = DailyPolicy(module_support=True, module_substitute="similar")
    raw = job("能天使")
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, roster("白面鸮", "能天使"), p, None)
    box = roster(TARGET, "能天使", "杰西卡")
    raw["opers"][1]["requirements"] = {"elite": 2}
    box["能天使"]["elite"] = 1
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    with pytest.raises(ValueError):
        matcher.adapt(
            job("白面鸮"),
            ROUTE,
            TARGET,
            roster(TARGET),
            DailyPolicy(module_substitute="similar"),
            None,
        )
    raw = job("杰西卡")
    raw["opers"][0]["skill"] = 2
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)


def test_rank_threshold_training_and_ownership():
    p = DailyPolicy(module_low_cost=True)
    own = {"support": "", "replacements": []}
    low = job("克洛丝")
    high = job("蓝毒")
    trained = deepcopy(low)
    trained["opers"][1]["requirements"] = {"elite": 1, "level": 50}
    assert matcher.rank(low, own, p) < matcher.rank(trained, own, p) < matcher.rank(high, own, p)
    assert matcher.rank(high, own, p)[1] == 1
    p.module_low_rarity = 5
    assert matcher.rank(high, own, p)[1] == 0
    assert matcher.rank(high, own, p) < matcher.rank(
        job("流星"), {"support": "流星", "replacements": []}, p
    )
    p.module_low_cost = False
    assert matcher.rank(high, own, p) == matcher.rank(low, own, p)


def test_condition_constraints_and_untrusted_actions_still_checked():
    p = DailyPolicy(module_low_cost=True, module_substitute="similar")
    box = roster(TARGET, "杰西卡")
    raw = job("能天使")
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None, {"exclude": ["SNIPER"]})
    raw["actions"].reverse()
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None, {"first": True})
    raw["actions"].append({"type": "Skill", "name": "杰西卡"})
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)
    raw["actions"][-1] = {"type": "Click", "location": [3, 4]}
    with pytest.raises(ValueError):
        matcher.adapt(raw, ROUTE, TARGET, box, p, None)


def test_uncertain_ownership_is_not_a_gap():
    box = roster(TARGET, "杰西卡")
    unknown = {"id": "char_103_angel", "name": "能天使", "level": None}
    box = jobs.roster([*box.values(), unknown])
    assert "能天使" in box.uncertain
    p = DailyPolicy(module_support=True, module_substitute="similar")
    with pytest.raises(ValueError):
        matcher.adapt(job("能天使"), ROUTE, TARGET, box, p, None)


def test_dense_groups_preserve_deployable_target_and_bound_candidates():
    names = [spec["name"] for spec in catalog()["operators"].values() if spec["name"] != TARGET]
    box = roster(TARGET, *names[:79])
    candidates = [{"name": name, "skill": 1} for name in box]
    raw = job(*(f"组{i}" for i in range(11)))
    raw["groups"] = [{"name": u["name"], "opers": candidates} for u in raw.pop("opers")]
    p = DailyPolicy(module_low_cost=True, module_support=True, module_substitute="similar")
    compiled, extra = matcher.adapt(raw, ROUTE, TARGET, box, p, None, {"first": True})
    assert compiled["actions"][0]["name"] == TARGET
    assert len({u["name"] for u in compiled["opers"]}) == 12
    assert extra == {"support": "", "replacements": []}
    raw["groups"][0]["opers"] = candidates * 2
    with pytest.raises(ValueError, match="1000"):
        matcher.estimate(raw, ROUTE, TARGET, box, p)


def test_matching_cost_agrees_with_exhaustive_small_teams():
    rng = Random(127)
    names = ["A", "B", "C", "D", "E", None]
    for _ in range(40):
        rows = []
        for _slot in range(4):
            row = {}
            for name in names:
                if rng.randrange(3):
                    cost = (int(name != "A"), rng.randrange(2), 0, 0, rng.randrange(7), 0)
                    row[name] = (cost, name)
            rows.append(row)
        expected = []
        for team in permutations(names, len(rows)):
            if "A" not in team or any(n not in rows[i] for i, n in enumerate(team)):
                continue
            costs = [rows[i][n][0] for i, n in enumerate(team)]
            total = tuple(map(sum, zip(*costs, strict=True)))
            if total[1] <= 2:
                expected.append(total)
        result = matcher._minimum(rows, "A", 2)
        assert (result[0] if result else None) == min(expected, default=None)

"""Only bundled maps, synthetic rosters and an in-memory field plan."""

from copy import deepcopy

import pytest
import test_module_special as special
import test_module_tactics as demo

from core.automation import module_field_plan as field
from core.automation import module_jobs, module_tactics
from core.automation.module_steps import FieldOrders
from core.services.combat_stats import forecasts


def _policy(**updates):
    return special.POLICY.model_copy(
        update={
            "module_allow_air": True,
            "module_lane_limit": 5,
            "module_optimize": False,
            "module_mechanism": True,
            "module_device_card": True,
            "module_roadblock": True,
            "module_field_limit": 12,
            **updates,
        }
    )


@pytest.fixture(scope="module")
def roster():
    names = [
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
    ]
    return module_jobs.roster(
        [
            {**demo._operator(cid), "elite": len(op["caps"]) - 1, "level": op["caps"][-1]}
            for cid, op in module_jobs.catalog()["operators"].items()
            if op["name"] in names
        ]
    )


def _compile(stage, roster, policy):
    route = demo.ROUTE.model_copy(update={"stage": stage, "skill": 0})
    analysis = deepcopy(forecasts()[stage]["analysis"])
    job, info = module_tactics.plan(route, None, roster, policy, {}, analysis)
    return analysis, info, job


def _moves(job):
    return [m for m in job["actions"] if m["type"] == "Deploy"]


@pytest.mark.parametrize(
    "stage,code,price,seconds",
    [
        ("1-12", "trap_002_emp", 10, 5),
        ("3-7", "trap_005_sensor", 0, 15),
        ("CB-3", "trap_008_farm", 20, 120),
        ("MB-3", "trap_025_prison", 5, 25),
        ("NL-1", "trap_048_neonlamp", 20, 50),
        ("13-10", "trap_126_outset", 10, 40),
        ("GO-2", "trap_184_vtarsn", 25, 0),
        ("OR-1", "trap_211_cjgtow", 0, 0),
        ("15-14", "trap_227_mpweak", 10, 30),
        ("AT-1", "trap_252_pckstp", 0, 5),
    ],
)
def test_active_skills_bound_to_visible_archived_device(stage, code, price, seconds, roster):
    p = _policy(module_field_limit=1)
    analysis, info, job = _compile(stage, roster, p)
    original = deepcopy((analysis, info, job))
    (order,) = field.build(analysis, info, job, p)
    assert original == (analysis, info, job)
    info["live"]["field"] = [order]
    assert field.build(analysis, info, job, p) == [order]
    assert (order["action"], order["id"], order["costs"], order["seconds"]) == (
        "Skill",
        code,
        price,
        seconds,
    )
    assert any(
        d["at"] == order["location"] and d["id"] == code and not d["hidden"]
        for d in analysis["special"]["devices"]
    )
    assert 0 <= order["kills"] < analysis["special"]["hostile_total"]
    assert not field.build(analysis, info, job, _policy(module_mechanism=False))


@pytest.mark.parametrize(
    "stage,name,cost",
    [
        ("5-7", "干扰装置", 40),
        ("9-12", "爆破装置", 5),
        ("11-7", "阿勒黛的卫护", 3),
        ("SL-1", "水汽汽水瓶", 5),
        ("14-8", "枯朽祭坛", 5),
        ("AS-5", "结晶消除桩", 25),
        ("AS-3", "纯净结晶", 2),
    ],
)
def test_card_avoids_reserved_tiles_and_every_alternative(stage, name, cost, roster):
    p = _policy(module_reposition=stage != "14-8")
    analysis, info, job = _compile(stage, roster, p)
    rows = field.build(analysis, info, job, p)
    (row,) = [r for r in rows if r["kind"] == "card"]
    moves = _moves(job)
    posts = info["live"]["posts"]
    assert (row["action"], row["name"], row["costs"]) == ("Deploy", name, cost)
    assert row["location"] not in analysis["special"]["reserved"]
    if name == "干扰装置":
        assert row["location"] in analysis["ranged"]
    if name in ("纯净结晶", "枯朽祭坛"):
        assert row["location"] in analysis["ground"]
    if name in ("阿勒黛的卫护", "枯朽祭坛"):
        i = row["target"]
        assert not posts[i].get("alternatives")
        x, y = row["location"]
        u, v = moves[i]["location"]
        assert abs(u - x) + abs(v - y) == 1
    if name == "爆破装置":
        x, y = row["location"]
        dx, dy = field._DIR[row["direction"]]
        assert [x + dx, y + dy] not in analysis["special"]["reserved"]
    FieldOrders(
        {
            "moves": moves,
            "field": [row],
            "field_size": [analysis["width"], analysis["height"]],
            "field_limit": p.module_field_limit,
            "alternatives": [m.get("alternatives", []) for m in posts],
        }
    )
    assert not any(
        r["kind"] == "card"
        for r in field.build(analysis, info, job, _policy(module_device_card=False))
    )


@pytest.mark.parametrize("stage", ["R8-1", "R8-2", "R8-4", "R8-7", "R8-8", "R8-9", "R8-11"])
def test_attack_reach_on_primary_and_alternate_posts(stage, roster):
    p = _policy()
    analysis, info, job = _compile(stage, roster, p)
    rows = field.build(analysis, info, job, p)
    assert rows and len({tuple(r["location"]) for r in rows}) == len(rows)
    team = module_tactics._team(demo.ROUTE, None, roster, p, {}, 99)
    for row in rows:
        assert row["kind"] == "barrier" and row["id"] == "trap_020_roadblock"
        actor = row["actor"]
        move = _moves(job)[actor]
        assert move["name"] == row["name"]
        for post in (move, *info["live"]["posts"][actor]["alternatives"]):
            assert tuple(row["location"]) in module_tactics._reach(
                team[move["name"]], post["location"], post["direction"]
            )
    # No extra deploy, retreat or other raw command enters the compiled job.
    assert not any(m["type"] not in ("Deploy", "SkillUsage", "SkillDaemon") for m in job["actions"])
    assert not field.build(analysis, info, job, _policy(module_roadblock=False))
    one = _policy(module_field_limit=1)
    assert len(field.build(*_compile(stage, roster, one), one)) == 1


def test_scope_and_roadblock_off_keep_original_formation(roster):
    stage = "R8-2"
    off = _compile(stage, roster, _policy(module_roadblock=False))
    other = _policy(module_field_stages=["R8-8"])
    outside = _compile(stage, roster, other)
    assert off[2] == outside[2]
    assert not outside[1]["special"].get("barriers")
    assert not field.build(*outside, other)
    inside = _policy(module_field_stages=[stage])
    assert field.build(*_compile(stage, roster, inside), inside)


def test_unreviewed_or_hidden_and_no_reserve_are_rejected(roster):
    p = _policy()
    analysis, info, job = _compile("5-7", roster, p)
    guide = analysis["special"]
    guide["dp_cap"] = 49
    assert not field.build(analysis, info, job, p)
    guide["dp_cap"] = 50
    assert field.build(analysis, info, job, p)
    for update in (
        {"hidden": True},
        {"count": 0},
        {"id": "trap_001_crate"},
        {"id": "trap_999_unknown"},
    ):
        guide["cards"] = [{"id": "trap_006_antidr", "count": 1, "hidden": False, **update}]
        assert not field.describe(analysis)["cards"][0]["available"]
        assert not field.build(analysis, info, job, p)
    analysis, info, job = _compile("1-12", roster, p)
    for flags in (
        {"module_special": False},
        {"module_live": False},
        {"module_field_stages": ["3-7"]},
    ):
        assert not field.build(analysis, info, job, _policy(**flags))
    assert not field.build({**analysis, "dynamic_camera": True}, info, job, p)
    analysis["special"]["devices"][0]["id"] = "trap_097_hstone"
    assert not field.barriers(analysis)
    assert not field.build(analysis, info, job, p)


def _extended(**opts):
    return _policy(**({"module_field_terrain": True, "module_field_supply": True} | opts))


def _review(stage, roster, p):
    a, info, job = _compile(stage, roster, p)
    original = deepcopy((a, job))
    field.prefer_cards(a, info, job, p)
    frozen = deepcopy(info)
    rows = field.build(a, info, job, p)
    field.prefer_cards(a, info, job, p)
    assert info == frozen
    assert (a, job) == original
    assert rows == field.build(a, info, job, p)
    if rows:
        FieldOrders(
            {
                "moves": _moves(job),
                "field": rows,
                "field_size": [a["width"], a["height"]],
                "field_limit": p.module_field_limit,
                "alternatives": [m.get("alternatives", []) for m in info["live"]["posts"]],
            }
        )
    return a, info, job, rows


def test_all_reviewed_types_appear_in_a_real_local_plan(roster):
    catalog = field.catalog()
    assert [e["id"] for e in catalog] == sorted({e["id"] for e in catalog})
    assert all(len(e["kinds"]) == 1 and e["name"] for e in catalog)
    actual = set()
    cards = set()
    # Synthetic family, genuine bundled routes. No MaaCore integration.
    p = _extended()
    for stage, record in forecasts().items():
        a = record["analysis"]
        if "special" not in a:
            continue
        guide = field.describe(a)
        for kind, entries in guide.items():
            assert len(entries) == len(a["special"][kind])
            for raw, item in zip(a["special"][kind], entries, strict=True):
                assert "未核实的装置类型" not in item["reason"]
                if raw["hidden"] and item["available"]:
                    assert stage == "16-16" and raw["alias"] in (
                        "trap_270_spawnp#2",
                        "trap_270_spawnp#3",
                    )
                if item["available"] and kind == "cards":
                    cards.add(item["id"])
        if not any(row["available"] for group in guide.values() for row in group):
            continue
        _, _, _, rows = _review(stage, roster, p)
        actual.update((r["id"], r["kind"]) for r in rows)
        assert all(
            r["kills"] < max(1, a["special"]["hostile_total"])
            for r in rows
            if r["kind"] in ("card", "device")
        )
    assert len(cards) == 18
    assert actual == {(r["id"], k) for r in catalog for k in r["kinds"]}


@pytest.mark.parametrize(
    "stage,code",
    [
        ("IC-7", "trap_080_garage"),
        ("ZT-2", "trap_134_condtr"),
        ("14-18", "trap_159_lrcore"),
        ("16-3", "trap_270_spawnp"),
        ("1-5", "trap_346_msos"),
        ("TW-4", "trap_014_tower"),
        ("MN-7", "trap_015_tree"),
        ("SV-9", "trap_038_dsbell"),
        ("12-10", "trap_111_wdfarm"),
        ("SL-1", "trap_122_stmpq"),
        ("16-3", "trap_271_fowstn"),
    ],
)
def test_selective_authorization_for_manual_and_assisted_devices(stage, code, roster):
    p = _extended(module_field_ids=[code])
    a, info, job, rows = _review(stage, roster, p)
    assert rows and {r["id"] for r in rows} == {code}
    for r in rows:
        assert r["location"] in a["special"]["reserved"]
        if r["kind"] == "assist":
            move = _moves(job)[r["actor"]]
            assert r["name"] == move["name"]
            if field._ASSIST[code][0] == "cross":
                x, y = move["location"]
                u, v = r["location"]
                assert abs(x - u) + abs(y - v) == 1
        else:
            assert r["action"] == "Skill"
    assert not field.build(a, info, job, _extended(module_field_ids=["trap_006_antidr"]))
    if code == "trap_080_garage":
        assert rows[0]["costs"] == 3 and rows[0]["seconds"] == 10
        a["special"]["devices"][0]["direction"] = "LEFT"
        assert not field.build(a, info, job, p)


def test_beacon_never_replaces_a_planned_ally(roster):
    p = _extended(module_field_ids=["trap_346_msos"])
    a, i, j, rows = _review("1-12", roster, p)
    assert len(rows) == 1 and rows[0]["terrain"]
    assert not field.build(a, i, j, _policy(module_field_ids=["trap_346_msos"]))
    _moves(j)[0]["name"] = "提丰"
    assert not field.build(a, i, j, p)
    _moves(j)[0]["name"] = "芬"
    a["special"]["operators"][0]["at"] = _moves(j)[0]["location"]
    assert not field.build(a, i, j, p)


@pytest.mark.parametrize("stage", ["3-7", "R8-10", "17-8"])
def test_crate_preserves_anchors_and_a_defended_route(stage, roster):
    p = _extended(module_field_ids=["trap_001_crate"])
    a, info, j, rows = _review(stage, roster, p)
    (row,) = rows
    assert row["terrain"] and row["location"] in a["ground"]
    assert all(row["location"] not in lane["waypoints"] for lane in a["routes"])
    if stage == "3-7":
        assert row["location"] == [7, 2]
    assert not field.build(a, info, j, _policy(module_field_ids=["trap_001_crate"]))
    a["starts"] += a["ground"]
    assert not field.build(a, info, j, p)


@pytest.mark.parametrize("stage", ["9-7", "9-19"])
def test_pillar_fall_is_limited_to_empty_unbuildable_tiles(stage, roster):
    p = _extended()
    a, i, j, rows = _review(stage, roster, p)
    (row,) = [r for r in rows if r["id"] == "trap_045_dublst"]
    assert row["terrain"]
    x, y = row["location"]
    dx, dy = field._DIR[row["direction"]]
    assert [x + dx, y + dy] in a["special"]["reserved"]
    for k in (2, 3):
        assert [x + k * dx, y + k * dy] not in a["ground"] + a["ranged"] + a["special"]["reserved"]
    assert not any(r.get("terrain") for r in field.build(a, i, j, _policy()))


def test_pair_requires_two_valid_tiles_and_two_remaining_slots(roster):
    p = _extended(module_field_limit=2)
    a, i, j, rows = _review("MN-3", roster, p)
    left, right = rows
    assert right["requires_field"] == 0 and left["id"] == right["id"] == "trap_019_electric"
    assert all(r["supply"] and r["location"] in a["ranged"] for r in rows)
    for opt in ({"module_field_limit": 1}, {"module_field_supply": False}):
        assert not field.build(a, i, j, _extended(**opt))
    a["special"]["cards"][0]["hidden"] = True
    assert not field.build(a, i, j, p)


def test_reclaim_only_the_alternatives_preventing_a_card(roster):
    p = _extended()
    for stage in ("14-8", "MN-3", "HS-5"):
        a, i, j = _compile(stage, roster, p)
        original = deepcopy(i)
        field.prefer_cards(a, i, j, _extended(module_device_card=False))
        assert i == original
        field.prefer_cards(a, i, j, _extended(module_field_ids=["trap_005_sensor"]))
        assert i == original
        field.prefer_cards(a, i, j, p)
        for before, after in zip(original["live"]["posts"], i["live"]["posts"], strict=True):
            assert all(v in before["alternatives"] for v in after["alternatives"])
        assert any(r["kind"] == "card" for r in field.build(a, i, j, p))


def test_unreachable_or_enemy_only_targets_never_enter_the_catalog(roster):
    for stage in ("SV-8", "SV-EX-5"):
        a, _, _, rows = _review(stage, roster, _extended())
        assert not rows
        assert "自动维护机器" in field.describe(a)["devices"][0]["reason"]
    for stage in ("15-5", "15-8", "15-11", "15-12", "15-20"):
        a, _, _, rows = _review(stage, roster, _extended())
        assert all(
            "PRTS" in card["reason"] and not card["available"]
            for card in field.describe(a)["cards"]
        )
        assert not any(r["kind"] == "card" for r in rows)


def test_camera_pan_requires_matching_height_and_additional_grant(roster):
    p = _extended(module_camera_calibration=True, module_pan_device=True)
    a, i, j = _compile("16-16", roster, p)
    left = field.build(a, i, j, p)
    assert left and all(r["location"][0] < 12 for r in left)
    geometry = {
        "size": [30, 8],
        "camera": [-9, -7.1, -11.5],
        "side": [-9, -7.1, -11.5],
        "heights": [[0] * 30 for _ in range(8)],
    }
    i["live"]["calibration"] = geometry
    assert left == field.build(
        a, i, j, _extended(module_camera_calibration=True, module_pan_device=False)
    )
    rows = field.build(a, i, j, p)
    shifted = [r for r in rows if r.get("pan")]
    assert shifted and all(r["pan"] == 18 and r["location"][0] >= 18 for r in shifted)
    assert field.build({**a, "events": []}, i, j, p) == left
    for r in shifted:
        x, y = r["location"]
        geometry["heights"][y][x] = 1
    assert field.build(a, i, j, p) == left
    # The optional projection uses the mine itself instead of a wrong-height alias.
    geometry["heights"] = [[0] * 30 for _ in range(8)]
    geometry["heights"][3][8] = 1
    corrected = p.model_copy(update={"module_camera_height": True, "module_field_limit": 4})
    rows = field.build(a, i, j, corrected)
    assert {tuple(r["location"]) for r in rows if r.get("pan")} == {(26, 3), (22, 6)}
    assert [26, 3] not in [r["location"] for r in field.build(a, i, j, p)]

"""Synthetic local terrain only. No MAA installation, PRTS connection or device."""

import json
from pathlib import Path

import pytest

from core.automation import module_jobs as jobs
from core.automation.module_generate import generate
from core.config import DailyPolicy, ModuleRoute
from core.services import module_conditions as conditions

ROUTE = ModuleRoute(module="uniequip_002_whitew", mission=1, stage="1-7", mode="prts")
POLICY = DailyPolicy(module_generate=True, module_generate_team=2, module_low_cost=True)
TARGET = "拉普兰德"


def _tile(code):
    kind = {
        ".": "forbidden",
        "B": "end",
        "E": "start",
        "=": "road",
        "+": "wall",
        "_": "floor",
        "!": "telout",
    }[code]
    return {
        "tileKey": f"tile_{kind}",
        "isStart": code == "E",
        "isEnd": code == "B",
        "buildableType": {"=": 1, "+": 2}.get(code, 0),
        "heightType": int(code == "+"),
    }


def write_map(root, stage="1-7", rows=(".+++.", "B===E", ".+++.")):
    folder = Path(root) / "resource" / "Arknights-Tile-Pos"
    folder.mkdir(parents=True, exist_ok=True)
    stage_id = conditions.index()["prerequisite_stages"][stage]["id"]
    entry = {
        "stageId": stage_id,
        "code": stage,
        "levelId": f"test/{stage_id}",
        "height": len(rows),
        "width": len(rows[0]),
    }
    index = folder / "overview.json"
    table = json.loads(index.read_text("utf8")) if index.exists() else {}
    path = folder / f"{stage_id}-test.json"
    table[stage] = {**entry, "filename": path.name}
    index.write_text(json.dumps(table), "utf8")
    level = {**entry, "tiles": [[_tile(code) for code in row] for row in rows]}
    path.write_text(json.dumps(level), "utf8")
    return path


def _op(cid, level):
    spec = jobs.catalog()["operators"][cid]
    return {
        "id": cid,
        "name": spec["name"],
        "elite": 1,
        "level": level,
        "skills": [0] * len(spec["mastery"]),
        "skill_level": 7,
    }


@pytest.fixture
def box():
    return jobs.roster(
        [
            _op("char_140_whitew", 40),
            _op("char_123_fang", 30),
            _op("char_103_angel", 50),
            _op("char_124_kroos", 35),
        ]
    )


def test_real_selection_and_compilation_on_local_terrain(tmp_path, box):
    write_map(tmp_path)
    rule = {"skills": [2], "first": True, "stay": True}
    job = generate(ROUTE, TARGET, box, POLICY, tmp_path, rule)
    assert job["opers"] == [
        {"name": TARGET, "skill": 2, "skill_usage": 1},
        {"name": "克洛丝", "skill": 1, "skill_usage": 1},
    ]
    assert job["actions"] == [
        {"type": "Deploy", "name": TARGET, "location": [2, 1], "direction": "Right"},
        {"type": "Deploy", "name": "克洛丝", "location": [2, 0], "direction": "Down"},
        {"type": "SkillDaemon"},
    ]
    assert jobs.compile_job(job, ROUTE, TARGET, box, 2, tmp_path, rule) == job
    assert generate(ROUTE, TARGET, dict(reversed(box.items())), POLICY, tmp_path, rule) == job
    write_map(tmp_path, rows=("..E..", "..=..", ".+=+.", "..=..", "..B.."))
    rotated = generate(ROUTE, TARGET, box, POLICY, tmp_path, rule)
    assert rotated["actions"][0]["location"] == [2, 2]
    assert rotated["actions"][0]["direction"] == "Up"
    assert rotated["actions"][1]["direction"] == "Right"


def test_own_only_fallback_preferences_and_limits(box):
    first = generate(ROUTE, TARGET, box, POLICY, None)["actions"][0]
    assert first["location"] == [2, 3] and first["direction"] == "Up"
    for option in ({"module_low_cost": False}, {"module_low_rarity": 6}):
        job = generate(ROUTE, TARGET, box, POLICY.model_copy(update=option), "")
        assert job["opers"][1]["name"] == "能天使"
    for rule in ({"team": 1}, {"deployed": 1}, {"role": ["MEDIC"]}):
        assert len(generate(ROUTE, TARGET, box, POLICY, "", rule)["opers"]) == 1
    cap = POLICY.model_copy(update={"module_prts_team": 1})
    assert len(generate(ROUTE, TARGET, box, cap, None)["opers"]) == 1
    assert generate(ROUTE, "克洛丝", box, cap, None) is None
    assert generate(ROUTE, "克洛丝", {"克洛丝": box["克洛丝"]}, POLICY, None) is None
    assert generate(ROUTE, TARGET, jobs.Preset(), POLICY, None) is None
    assert generate(ROUTE, TARGET, {"芬": box["芬"]}, POLICY, None) is None


def test_prerequisite_and_ranged_target(tmp_path, box):
    route = ROUTE.model_copy(update={"stage": "4-7"})
    assert generate(route, None, box, POLICY, "") is None
    write_map(tmp_path, "4-7")
    job = generate(route, None, box, POLICY, tmp_path)
    assert job["stage_name"] == "4-7" and job["actions"][0]["name"] == "芬"
    rule = {"first": True, "exclude": ["PIONEER"], "skills": [2]}
    job = generate(route, "能天使", box, POLICY, tmp_path, rule)
    assert job["actions"][0]["name"] == "能天使"
    assert job["actions"][0]["location"] == [2, 0]
    assert job["actions"][1]["name"] == TARGET
    assert generate(route, "能天使", box, POLICY, tmp_path, {"position": ["RANGED"]}) is None
    write_map(tmp_path, "4-7", rows=("B===E",))
    assert generate(route, "能天使", box, POLICY, tmp_path) is None


def test_requested_skill_and_form(box):
    route = ROUTE.model_copy(update={"skill": 2})
    assert generate(route, TARGET, box, POLICY, None)["opers"][0]["skill"] == 2
    assert generate(route, TARGET, box, POLICY, None, {"skills": [1]}) is None
    box[TARGET]["skills"] = [0]
    assert generate(route, TARGET, box, POLICY, None) is None
    amiya = _op("char_002_amiya", 50)
    guard = {"profession": "WARRIOR", "form": "char_1001_amiya2"}
    own = jobs.roster([{**amiya, "currentTmpl": "char_002_amiya"}])
    assert generate(route, "阿米娅", own, POLICY, None, guard) is None
    job = generate(route, "阿米娅", own, POLICY, None, {**guard, "switch_form": True})
    assert job["opers"][0]["role"] == "guard" and job["actions"][0]["location"] == [2, 3]


def test_never_bypass_explicit_requests_or_mission_rules(tmp_path, box):
    for changes in ({"job_id": 8}, {"mode": "proxy"}, {"stage": "AUTO"}):
        assert generate(ROUTE.model_copy(update=changes), TARGET, box, POLICY, None) is None
    for rule in ({"deploys": 2}, {"stage": "4-7"}, {"stage_id": "other"}, {"unsupported": True}):
        assert generate(ROUTE, TARGET, box, POLICY, None, rule) is None
    table = conditions.index()["prerequisite_stages"]
    for kind in ("fixed", "tutorial", "story"):
        stage = next(k for k, info in table.items() if info["type"] == kind)
        write_map(tmp_path, stage)
        route = ROUTE.model_copy(update={"stage": stage})
        assert generate(route, None, box, POLICY, tmp_path) is None


@pytest.mark.parametrize(
    "rows",
    [
        ("B==EB",),  # multiple exits
        ("B=.=E",),  # unreachable entrance
        ("B=!=E",),  # special terrain
        ("B__E",),  # no deployable lane
        ("B==E", "===="),  # bypass around every candidate
        ("B==E", "++"),  # inconsistent dimensions
        ("B" + "=" * 31 + "E",),  # out of bounds
    ],
)
def test_unsupported_layout_does_not_use_offline_preview(tmp_path, box, rows):
    write_map(tmp_path, rows=rows)
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None


def test_normal_map_among_variants_and_index_revalidation(tmp_path, box):
    path = write_map(tmp_path)
    index = path.with_name("overview.json")
    entry = json.loads(index.read_text("utf8"))["1-7"]
    raid = {**entry, "stageId": entry["stageId"] + "#f#"}
    index.write_text(json.dumps({"raid": raid, "normal": entry}), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path)
    index.write_text(json.dumps({"raid": raid}), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    index.unlink()
    index.with_name("summary.json").write_text(json.dumps({"normal": entry}), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path)


def test_reject_corrupt_mismatched_and_escaping_maps(tmp_path, box):
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    path = write_map(tmp_path)
    index = path.with_name("overview.json")
    raw = json.loads(path.read_text("utf8"))
    for change in ({"levelId": "wrong"}, {"code": "4-7"}, {"stageId": "main_01-07#f#"}):
        path.write_text(json.dumps({**raw, **change}), "utf8")
        assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    raw["tiles"][1][2]["buildableType"] = True
    path.write_text(json.dumps(raw), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    path.write_text('{"x": 1, "x": 2}', "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    write_map(tmp_path)
    entry = json.loads(index.read_text("utf8"))["1-7"]
    index.write_text(json.dumps({"a": entry, "b": entry}), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None
    elsewhere = path.parent.parent / path.name
    elsewhere.write_bytes(path.read_bytes())
    index.write_text(json.dumps({"a": {**entry, "filename": "../" + elsewhere.name}}), "utf8")
    assert generate(ROUTE, TARGET, box, POLICY, tmp_path) is None

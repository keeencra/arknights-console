"""Fictional profiles, public map facts and strictly synthetic game transitions."""

import json
from pathlib import Path

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_material_daily as mat
import test_module_copilot as pilot
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import copilot
from core.automation import module_jobs as jobs
from core.automation import module_policy as policy
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy, ModuleRoute
from core.planners.monthly_card import game_date
from core.services import module_conditions as rules
from core.services import modules

SMART = pilot.ROUTE | {"stage": "AUTO"}
REPLACE = SMART | {"mode": "replace"}
OTHER = pilot.ROW | {
    "id": 102,
    "content": pilot.JOB | {"actions": [pilot.DEPLOY | {"direction": "Up"}]},
}
THIRD = pilot.ROW | {
    "id": 103,
    "content": pilot.JOB | {"actions": [pilot.DEPLOY | {"direction": "Right"}]},
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    d = pilot.device.__wrapped__(tmp_path, monkeypatch)
    d.rows = [pilot.ROW, pilot.ROW | {"id": 999}, OTHER, THIRD]
    return d


def setup(tmp_path, route=SMART, **options):
    return pilot.setup(
        tmp_path,
        route,
        **(
            {
                "module_mission_runs": 4,
                "module_prts_runs": 4,
                "module_switch_failure": True,
                "module_switch_stalled": True,
            }
            | options
        ),
    )


def lost(*, text="作战失败", stage="1-7", balance=35):
    frames = pilot.screens()
    return [
        *frames[:9],
        battle.frame((stage, 190, 75), text, ("返回关卡", 800, 551)),
        combat.detail(balance),
        combat.menu(),
        op.home(),
        *mod.inspect(0, "0/1"),
        op.home(),
    ]


def test_switch_only_after_confirmed_defeat(tmp_path, device):
    cfg = setup(tmp_path)
    device.frames = [*lost(), *pilot.screens()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        summary = str(plan["actions"][0]["targets"])
        assert all(s in summary for s in ("80000", "1-7", "#101", "#102", "单场 6 理智")), summary
        assert "#103" not in summary and "#999" not in summary and not device.taps
        device.rows = []
        result = mat.execute(client, plan)
        assert result["state"] == "completed", result["results"]
        assert [j["actions"][0]["direction"] for j, _ in device.started] == ["Left", "Up"]
        assert len(device.queries) == 2
        report = client.get("/api/accounts/fixture/briefing").json()
        u = report["daily"]["usage"]
        assert u["module_runs"] == u["module_prts_runs"] == 2 and u["combat"]["spent"] == 6
        assert u["module_failures"] == u["module_switches"] == 1
        newest, first = report["review"]["receipts"]
        assert first["evidence"]["failure"] == "defeat" and newest["facts"]["attempt"] == 2
        assert not rot.preview(client)["executable_actions"]


def test_early_rejection_never_starts_first_job(tmp_path, device, monkeypatch):
    cfg = setup(tmp_path)
    actual = copilot.run_copilot
    calls = []

    def reject(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise copilot.JobRejected("rejected")
        actual(*args, **kwargs)

    monkeypatch.setattr(copilot, "run_copilot", reject)
    first = lost()
    first[8] = tr.page("快捷编队", "1-7", ("开始行动", 1100, 514))
    device.frames = [*first[:9], *first[10:], *pilot.screens()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert len(device.started) == 1 and len(calls) == 2
        assert device.started[0][0]["actions"][0]["direction"] == "Up"


def test_stalled_record_replaced_after_new_plan_bound_to_same_task(tmp_path, device):
    cfg = setup(tmp_path, REPLACE)
    device.frames = [*pilot.screens("0/1"), *pilot.screens(replace=True)[1:]]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert len(device.started) == 2 and (802, 392) in device.taps
        usage = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert usage["module_switches"] == 1 and usage["combat"]["spent"] == 12
        assert not usage["module_stalled"]


@pytest.mark.parametrize(
    "issue", ["unknown", "wrong", "cost", "uid", "no_refund", "disconnect", "changed_progress"]
)
def test_uncertain_battle_never_switches(tmp_path, device, issue):
    cfg = setup(tmp_path)
    device.frames = lost()
    if issue == "unknown":
        device.frames[9] = battle.frame("作战失败")
    if issue == "wrong":
        device.frames = lost(stage="1-8")
    if issue == "cost":
        device.frames[10] = combat.detail(35, cost=7)
    if issue == "uid":
        device.frames[-1] = tr.reward.home(uid="12349999")
    if issue == "no_refund":
        device.frames = lost(balance=34)
    if issue == "disconnect":
        device.frames[9] = battle.frame("连接中断")
    if issue == "changed_progress":
        device.frames[-2] = mod.inspect()[-1]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "pending", result["results"]
        assert len(device.started) == 1 and not rot.preview(client)["executable_actions"]
        assert len(device.queries) == 2


@pytest.mark.parametrize(
    "issue", ["pin", "disabled", "no_replace", "only_one", "prts_cap", "total_cap"]
)
def test_stall_preserves_limits_and_explicit_pin(tmp_path, device, issue):
    opts = {
        "disabled": {"module_switch_stalled": False},
        "prts_cap": {"module_prts_runs": 1},
        "total_cap": {"module_mission_runs": 1},
    }.get(issue, {})
    route = SMART if issue == "no_replace" else REPLACE
    if issue == "pin":
        route = route | {"job_id": 101}
    if issue == "only_one":
        device.rows = [pilot.ROW]
    cfg = setup(tmp_path, route, **opts)
    device.frames = pilot.screens("0/1")
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert len(device.started) == 1 and not rot.preview(client)["executable_actions"]


def test_repeated_stall_is_bounded_and_persistent(tmp_path, device):
    cfg = setup(tmp_path, REPLACE)
    device.frames = [*pilot.screens("0/1"), *pilot.screens("0/1", replace=True)[1:]]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed", result["results"]
        assert len(device.started) == 2
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert len(u["module_stalled"]) == 1 and u["module_switches"] == 1
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"] and len(device.queries) == 2


def test_full_catalog_and_role_constraints():
    catalog = rules.index()
    assert catalog["missions"].keys() == modules.catalog().keys()
    for mid, entries in catalog["missions"].items():
        assert len(entries) == modules.catalog()[mid]["missions"]
        for rule in entries:
            assert rule["summary"]
            if rule.get("stage") and not rule.get("unsupported"):
                assert catalog["stages"][rule["stage"]]["id"] == rule["stage_id"]
            assert all(1 <= n <= 3 for n in rule.get("skills", []))
    assert all(0 <= entry["refund"] <= entry["cost"] for entry in catalog["stages"].values())
    assert rules.conditions(mod.MID)[0]["damage"] == 80000
    assert rules.conditions(mod.MID)[1]["stage"] == "4-7"
    assert "高能源石虫 ≥ 10" in rules.conditions(mod.MID)[1]["summary"]
    assert "灼燃爆发" in rules.conditions("uniequip_002_bobb")[0]["summary"]
    assert rules.conditions("uniequip_002_plosis")[0]["skills"] == [2]
    assert rules.conditions("uniequip_002_chen")[0]["skills"] == [2, 3]
    assert rules.conditions("uniequip_002_mgllan")[1]["team"] == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"module_stage_pool": ["1-7", "1-7"]},
        {"module_stage_pool": ["AB-1"]},
        {"module_stage_pool": ["1-7"] * 9},
        {"module_switch_failure": 1},
        {"module_switch_limit": 4},
        {"module_switch_limit": 0},
        {"module_switch_stalled": "yes"},
        {"module_stage_order": "random"},
        {"module_routes": [SMART | {"mode": "proxy", "skill": 0}]},
    ],
)
def test_config_boundaries(kwargs):
    with pytest.raises(ValidationError):
        DailyPolicy(**kwargs)


def test_fixed_map_beats_pool_and_stage_cost_filters(tmp_path, device, monkeypatch):
    route = ModuleRoute(**(SMART | {"mission": 2}))
    assert rules.maps(route, DailyPolicy(module_stage_pool=["1-7"]))[0] == ["4-7"]
    with pytest.raises(ValueError):
        rules.maps(route, DailyPolicy(sanity_cost_limit=17))
    with pytest.raises(ValueError):
        rules.maps(
            ModuleRoute(**(SMART | {"module": "uniequip_002_grani", "mission": 2})), DailyPolicy()
        )
    with pytest.raises(ValueError):
        rules.maps(
            ModuleRoute(**(SMART | {"module": "uniequip_002_plosis", "skill": 1})), DailyPolicy()
        )
    cfg = setup(tmp_path, pilot.ROUTE | {"mission": 2}, module_check_conditions=True)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"] and "4-7" in plan["actions"][0]["blocked_reason"]
        assert not device.queries and not device.taps


@pytest.mark.parametrize(
    ("order", "empty", "expected"),
    [
        ("cost", False, "1-7"),
        ("listed", False, "1-8"),
        ("listed", True, "1-7"),
        ("listed", "missing", "1-7"),
    ],
)
def test_map_selection_is_local_then_checks_job_coverage(
    tmp_path, device, monkeypatch, order, empty, expected
):
    cfg = setup(tmp_path, module_stage_pool=["1-8", "1-7"], module_stage_order=order)

    def fetch(url):
        device.queries.append(url)
        if url.endswith("/level"):
            if empty == "missing":
                return {"data": [{"cat_three": "1-7", "stage_id": "1-7"}]}
            return {"data": [{"cat_three": code, "stage_id": code} for code in ("1-7", "1-8")]}
        stage = "1-7" if "levelKeyword=1-7" in url else "1-8"
        row = pilot.ROW | {"content": pilot.JOB | {"stage_name": stage}}
        return {"data": {"data": [] if empty and stage == "1-8" else [row]}}

    monkeypatch.setattr(jobs, "_fetch", fetch)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert plan["executable_actions"] and expected in str(plan["actions"][0]["targets"])
        assert len(device.queries) == (3 if empty is True else 2) and not device.taps
        prepared = policy.prepare(cfg.accounts[0], Path(cfg.data_dir))
        assert next(iter(prepared["resolved"].values())).stage == expected


def test_compiler_enforces_deploy_skill_team_and_class_constraints(tmp_path, device):
    box = jobs.roster([op.MASTER | {"level": 60}])
    box["第二人"] = box[mod.NAME]
    route = ModuleRoute(**pilot.ROUTE)
    job = pilot.JOB | {
        "opers": [{"name": "第二人", "skill": 1}],
        "actions": [pilot.DEPLOY | {"name": "第二人"}, pilot.DEPLOY],
    }
    for rule in (
        {"skills": [1]},
        {"first": True},
        {"deploys": 2},
        {"team": 1},
        {"deployed": 1},
        {"role": {"MEDIC": 1}},
        {"position": {"RANGED": 1}},
        {"exclude": ["WARRIOR"]},
        {"rarity": {"4": 1}},
    ):
        with pytest.raises(ValueError):
            jobs.compile_job(job, route, mod.NAME, box, 12, None, rule)
    assert jobs.compile_job(
        job, route, mod.NAME, box, 12, None, {"skills": [2], "team": 2, "role": {"WARRIOR": 1}}
    )


def test_alternate_and_switch_grants_are_checked_under_claim(tmp_path, device):
    cfg = setup(tmp_path)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    state = policy.prepare(a, data, refresh=True)
    meta = next(iter(state["copilots"].values()))[0]
    backup = next(iter(state["alternatives"].values()))[0]
    job = state["jobs"][0]
    f = {
        "job": job,
        "stage": "1-7",
        "kind": "mission",
        "method": "copilot",
        "mission": 1,
        "name": mod.NAME,
        "squad": mod.NAME,
        "code": mod.CODE,
        "templates": state["digest"],
        "game_day": game_date(),
        "before": 35,
        "sanity": 6,
        "current": 0,
        "trust": 120,
        "quantity": 1,
        "cost": 0,
        "previous": "empty",
        "progress": [[0, 1], [1, 1]],
        "difficulty": "normal",
        "copilot": meta,
        "switch_on": ["failure"],
        "verify_failure": True,
    }
    title = policy.title(job, "mission", 1, "1-7")
    assert policy.check(state, a.autopilot.daily, title, f)
    ledger = Ledger(data)
    for patch in (
        {"copilot": backup},
        {"attempt": 2},
        {"sanity": 7},
        {"switch_on": ["failure", "stalled"]},
    ):
        with pytest.raises(SafetyViolationError):
            ledger.claim(a, policy.STEP, title, f | patch)


def test_edited_backup_revokes_confirmation(tmp_path, device):
    cfg = setup(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        path = next((Path(cfg.data_dir) / "state/module_jobs").glob("*.json"))
        cache = json.loads(path.read_bytes())
        next(iter(cache["backups"].values()))[0]["id"] = 9998
        path.write_text(json.dumps(cache))
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps and len(device.queries) == 2


def test_double_failure_no_retry_loop(tmp_path, device):
    cfg = setup(tmp_path)
    device.frames = [*lost(), *lost()[1:]]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "partial", result["results"]
        assert len(device.started) == 2 and not rot.preview(client)["executable_actions"]
        u = client.get("/api/accounts/fixture/briefing").json()["daily"]["usage"]
        assert u["module_switches"] == 1 and u["module_failures"] == 2 and u["module_stalled"]


@pytest.mark.parametrize("bad", ["stage", "ocr", "price"])
def test_live_veto_before_start(tmp_path, device, bad):
    cfg = setup(tmp_path)
    device.frames = pilot.screens()
    if bad == "price":
        device.frames[7] = combat.detail(35, "代理指挥未解锁", cost=8)
    else:
        detail = "3星通关主题曲4-8" if bad == "stage" else "使用1技能"
        device.frames[4].lines[7]["text"] = "任务2:" + detail + "(已完成)"
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not device.started and result["state"] != "pending", result["results"]

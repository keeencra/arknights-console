"""Inventory allocation, stale plans and paid cultivation steps on isolated fixtures."""

import json
from pathlib import Path

import pytest
import test_growth_daily as growth
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_training_daily as tr
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.automation import depot, material_policy, training_supply
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AccountConfig, AppConfig, DailyPolicy, EmulatorConfig, save_config
from core.planners.monthly_card import game_date
from core.services.overview import resolve_account_dir
from core.services.plan_data import plan_file
from server.app import create_app


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


@pytest.mark.parametrize("bad", [
    {"growth_priority": True}, {"growth_priority": 5}, {"growth_priority": 0},
    {"growth_first": "other"}, {"growth_expand": 1},
])
def test_strict_scope_fields(bad):
    with pytest.raises(ValidationError):
        DailyPolicy(material_mode="growth", **bad)


def test_save_and_reopen_growth_policy_in_local_edition(tmp_path):
    cfg = AppConfig(
        data_dir=str(tmp_path / "isolated"),
        accounts=[
            AccountConfig(id=key, name=key, maa_dir=None, emulator=EmulatorConfig(type="none"))
            for key in ("fixture", "other")
        ],
    )
    tr.export(cfg, op=growth.OPER)
    tr.save(cfg, growth.MASTERY)
    mod.save(cfg, [mod.GOAL])
    path = save_config(cfg, tmp_path / "config.json")
    with TestClient(create_app(config_path=path, release=True), base_url="http://127.0.0.1") as c:
        settings = c.get("/api/config").json()["config"]
        policy = settings["accounts"][0]["autopilot"]
        policy["enabled"] = True
        policy["daily"].update(
            material_mode="growth", growth_first="modules", growth_priority=2,
            growth_expand=True, material_craft=True, material_farm=True, craft_lmd_limit=900,
        )
        assert c.put("/api/config", json=settings).status_code == 200
    with TestClient(create_app(config_path=path, release=True), base_url="http://127.0.0.1") as c:
        saved = c.get("/api/config").json()["config"]
        assert saved["accounts"][0]["autopilot"] == policy
        assert saved["accounts"][1] == settings["accounts"][1]
        assert saved["safety"]["read_only_mode"] and not saved["safety"]["allow_spend_currency"]
        plan = c.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
        assert plan["executable_actions"] == 0 and len(plan["actions"]) == 2
        for action in plan["actions"]:
            assert "培养总预算" in action["summary"]
            assert action["materials"]["training"]["orders"][0]["kind"] == "modules"


@pytest.mark.parametrize("problem", ["stale", "incomplete", "estimate", "duplicate"])
def test_unusable_roster_or_plan_rejected(tmp_path, problem):
    cfg = growth.setup(tmp_path)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    if problem == "duplicate":
        path = data / plan_file(a, training=True)
        saved = json.loads(path.read_text("utf8"))
        saved["plan"]["targets"] *= 2
        path.write_text(json.dumps(saved), encoding="utf8")
    elif problem == "estimate":
        tr.export(cfg, op=growth.OPER | {"skills": None})
        tr.save(cfg, growth.MASTERY, approximate=True)
    else:
        tr.export(cfg, op=growth.OPER, delta=-1 if problem == "stale" else 0, done=problem != "incomplete")
    with pytest.raises(ValueError) as rejected:
        training_supply.load(a, data)
    assert not isinstance(rejected.value, training_supply.NoMaterials)


def test_spare_lower_tiers_avoid_farming_product_and_protect_direct_needs(tmp_path):
    cfg = growth.setup(tmp_path, mastery=op.MAX)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    choices = [
        {"stage": "1-8", "cost": 8, "drops": ["提纯源岩", "固源岩组"]},
        {"stage": "1-7", "cost": 6, "drops": ["源岩"]},
    ]
    # A module needs three rocks as-is. Only five of the eight are spare.
    supply["orders"][1]["materials"] = {"固源岩": 3}
    counts = {"提纯源岩": 2, "固源岩组": 3, "固源岩": 8, "研磨石": 4}
    plan = training_supply.allocate(supply, choices, counts)
    assert plan["training"]["farm_gaps"] == {} and not plan["choice"]
    assert plan["next_craft"]["name"] == "固源岩组"
    assert [j["name"] for j in plan["training"]["jobs"]] == ["固源岩组", "提纯源岩"]
    counts["固源岩"] = 7
    plan = training_supply.allocate(supply, choices, counts)
    assert not plan["choice"] and not plan["next_craft"] and "待核实" in plan["reason"]
    counts["源岩"] = 2
    plan = training_supply.allocate(supply, choices, counts)
    assert plan["training"]["farm_gaps"] == {"源岩": 1}
    assert plan["choice"]["stage"] == "1-7" and not plan["next_craft"]


def test_only_intermediate_drops_use_spare_parts_then_farm_remainder(tmp_path):
    cfg = growth.setup(tmp_path, mastery=op.MAX, module=None)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    choices = [{"stage": "1-7", "cost": 6, "drops": ["固源岩"]}]
    counts = {"提纯源岩": 2, "固源岩组": 3, "固源岩": 3, "研磨石": 4, "源岩": 3}
    report = training_supply.allocate(supply, choices, counts)
    assert report["choice"] == choices[0] and report["training"]["farm_gaps"] == {"固源岩": 1}
    counts["固源岩"] += 1
    report = training_supply.allocate(supply, choices, counts)
    assert not report["choice"] and report["next_craft"]["name"] == "固源岩"
    counts.pop("源岩")
    report = training_supply.allocate(supply, choices, counts)
    assert "待核实" in report["reason"] and not report["choice"] and not report["next_craft"]


@pytest.mark.parametrize("first,stage", [("training", "1-8"), ("modules", "1-7")])
def test_same_priority_choice_respects_preference_before_gap_size(tmp_path, first, stage):
    cfg = growth.setup(tmp_path, module=mod.GOAL, growth_first=first,
                       growth_expand=False, material_craft=False)
    a = cfg.accounts[0]
    supply = training_supply.load(a, Path(cfg.data_dir))
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    counts = {"糖聚块": 2, "RMA70-12": 2}
    if first == "training":
        counts["糖聚块"] = 3  # Only the module is short of this product.
    else:
        counts["RMA70-12"] = 0
    plan = training_supply.allocate(supply, choices, counts)
    assert plan["choice"]["stage"] == stage


def test_tiered_module_targets_and_confirmed_zero(tmp_path):
    cfg = growth.setup(tmp_path, module_max_level=2)
    tr.export(cfg, op=growth.OPER | {"modules": {}})
    mod.save(cfg, [mod.GOAL, mod.GOAL | {"priority": 3, "level": 3}], confirmed={mod.MID: 0})
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    assert supply["lmd"] == 90000
    assert [o["priority"] for o in supply["orders"] if o["kind"] == "modules"] == [1, 3]


@pytest.mark.parametrize("kind", ["training", "modules"])
def test_paid_steps_are_never_budgeted_again(tmp_path, device, kind):
    if kind == "training":
        cfg = op.setup(tmp_path, op=op.MASTER, goal=op.MAX)
        device.frames = [op.home(), *op.room()]
    else:
        cfg = mod.setup(tmp_path)
        device.frames = [op.home(), *mod.advance()]
    with live.client_for(tmp_path, cfg) as client:
        assert mat.execute(client)["results"][0]["verified_count"] == 1
    a = cfg.accounts[0]
    a.autopilot.daily.material_mode = "growth"
    a.autopilot.daily.depot_scan = True
    with pytest.raises(training_supply.NoMaterials):
        training_supply.load(a, Path(cfg.data_dir))


@pytest.mark.parametrize("kind", ["training", "modules"])
def test_claim_rechecks_both_revisions_even_when_counts_unchanged(tmp_path, kind):
    cfg = growth.setup(tmp_path, material_farm=False)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger, day = Ledger(data), game_date()
    supply = training_supply.load(a, data)
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir, supply)
    digest = depot.inputs(a, "material_craft", choices, supply)[0]
    counts = {"糖聚块": 5, "RMA70-12": 3, "糖组": 2, "异铁组": 1, "轻锰矿": 1}
    token = ledger.save_material_scan(a, day, digest, counts, choices)
    job = training_supply.allocate(supply, choices, counts)["next_craft"]
    facts = dict(job, before=50300, quantity=1, templates=digest, game_day=day, scan=token)
    if kind == "training":
        tr.save(cfg, growth.MASTERY, craft=False)
    else:
        mod.save(cfg, [growth.MODULE])
    with pytest.raises(SafetyViolationError, match="变化"):
        ledger.claim(a, "material_craft", "糖聚块", facts)
    assert not ledger.pending() and not ledger.material_scan(a)["used"]


@pytest.mark.parametrize("kind", ["training", "modules"])
def test_changed_plan_while_returning_to_warehouse_cannot_report_success(
    tmp_path, device, monkeypatch, kind,
):
    cfg = growth.setup(tmp_path, material_craft=False)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    path = data / plan_file(a, training=kind == "training")
    original = depot.Warehouse.read_counts

    def change_version(page, goals, icons):
        counts = original(page, goals, icons)
        if counts.get("糖聚块") == 6:
            saved = json.loads(path.read_text("utf8"))
            saved["version"] += 1
            path.write_text(json.dumps(saved), encoding="utf8")
        return counts

    monkeypatch.setattr(depot.Warehouse, "read_counts", change_version)
    device.frames = [tr.home(), *growth.stock(manganese=0), *mat.run(), *growth.stock(6)]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)["results"][0]
        assert result["verified_count"] == 1 and "重新演练" in result["message"]
        assert Ledger(data).material_scan(a)["used"]


@pytest.mark.parametrize("field", [
    {"skills": [0, {"mastery": 0, "specializeLevel": 1}, 0]},
    {"skillLevel": 6},
    {"equip": [{"id": mod.MID, "level": 1}]},
])
def test_conflicting_progress_aliases_block_supply(tmp_path, field):
    cfg = growth.setup(tmp_path)
    tr.export(cfg, op=growth.OPER | field)
    with pytest.raises(ValueError, match="冲突"):
        training_supply.load(cfg.accounts[0], Path(cfg.data_dir))


def test_farmable_product_cannot_take_the_only_ingredient_for_another_recipe(tmp_path):
    cfg = growth.setup(tmp_path)
    supply = training_supply.load(cfg.accounts[0], Path(cfg.data_dir))
    supply["orders"][0]["materials"] = {"糖聚块": 1}
    supply["orders"][1]["materials"] = {"酮阵列": 1}
    supply["recipes"]["酮阵列"] = training_supply.recipe("酮阵列")
    choices = [{"stage": "1-7", "cost": 6, "drops": ["糖聚块"]}]
    counts = {"糖聚块": 0, "酮阵列": 0, "糖组": 3, "异铁组": 1, "酮凝集组": 2, "轻锰矿": 1}
    report = training_supply.allocate(supply, choices, counts)
    assert report["choice"] == choices[0]
    assert report["training"]["farm_gaps"] == {"糖聚块": 1}
    assert report["next_craft"]["name"] == "酮阵列"
    counts["糖聚块"] = 1
    report = training_supply.allocate(supply, choices, counts)
    assert not report["choice"] and report["next_craft"]["name"] == "酮阵列"


@pytest.mark.parametrize("source", ["archive", "debug", "data"])
def test_inactive_account_sharing_archive_blocks_both_actions(tmp_path, device, source):
    cfg = growth.setup(tmp_path)
    a = cfg.accounts[0]
    shared = resolve_account_dir(a, Path(cfg.data_dir)) if source == "archive" else Path(a.maa_dir) / source
    other = a.model_copy(deep=True, update={
        "id": "inactive", "enabled": False, "archived": True, "maa_export_dir": str(shared),
    })
    other.autopilot.expected_uid = ""
    other.maa_dir = None
    cfg.accounts.append(other)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"] and "独立目录" in str(plan["actions"])
        reason = client.get("/api/accounts/fixture/briefing").json()["daily"]["materials"]["reason"]
        assert "独立目录" in reason and not device.taps

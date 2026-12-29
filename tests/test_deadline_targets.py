"""Soft cultivation deadlines affect estimates, the merged queue and its verified claims."""

import json
from pathlib import Path

import pytest
import test_growth_daily as budget
import test_growth_training as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import growth_training, module_policy, operator_policy, training_supply
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.planners import modules, training
from core.planners.monthly_card import game_date
from core.services import training as plans

EARLY = "2020-02-29T04:00"
LATE = "2032-02-29T04:00"


@pytest.mark.parametrize(("model", "fields"), [(training.Goal, tr.GOAL), (modules.Target, mod.GOAL)])
def test_exact_beijing_minute_and_legacy_serialization(model, fields):
    original = fields.copy()
    if model is training.Goal:
        original.update(current_skill=None, current_mastery=[None, None, None])
    legacy = json.dumps(original, separators=(",", ":"))
    assert model(**fields).model_dump_json() == legacy
    assert model(**fields, deadline=None).model_dump_json() == legacy
    assert model(**fields, deadline=EARLY).model_dump()["deadline"] == EARLY
    for invalid in ("", True, 20260101, "2026-02-29T04:00", "2026-11-1T04:00",
                    "2026-11-01 04:00", "2026-11-01T24:00", EARLY + ":00", EARLY + "+08:00", EARLY + "Z"):
        with pytest.raises(ValidationError):
            model(**fields, deadline=invalid)


def test_trial_keeps_editor_order_and_identifies_every_reordered_operator(tmp_path):
    initial = plans.report(None, tmp_path)
    first = tr.GOAL
    second = tr.GOAL | {"operator": "char_002_amiya", "level": 51, "skill": 0, "deadline": EARLY}
    edit = plans.Edit(account_id=initial["account_id"], revision=initial["revision"],
                      targets=[first, second], reserve=0, exp_reserve=0, craft=False)
    result = plans.report(None, tmp_path, edit)
    assert [g["operator"] for g in result["plan"]["targets"]] == [first["operator"], second["operator"]]
    assert [row["operator"] for row in result["rows"]] == [second["operator"], first["operator"]]
    assert "operator" not in initial["rows"][0]
    duplicate = edit.model_copy(update={"targets": [edit.targets[0], training.Goal(**first, deadline=EARLY)]})
    with pytest.raises(modules.PlanError):
        plans.report(None, tmp_path, duplicate)


def test_incremental_module_tiers_keep_prerequisites_and_their_own_deadlines(tmp_path):
    lower = mod.GOAL | {"deadline": LATE}
    upper = mod.GOAL | {"priority": 2, "level": 3, "deadline": EARLY}
    cfg = mod.setup(tmp_path, goals=[upper, lower], depot_scan=True)
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    jobs = module_policy.prepare(account, data)["jobs"]
    assert [(j["to"], j["deadline"]) for j in jobs] == [(1, LATE), (2, EARLY), (3, EARLY)]
    orders = training_supply.load(account, data)["orders"]
    assert [order["deadline"] for order in orders] == [LATE, EARLY, EARLY]
    with pytest.raises(modules.PlanError):
        mod.save(cfg, [lower, upper | {"priority": 1}])


@pytest.mark.parametrize(("first", "priority", "operator_due", "module_due", "expected"), [
    ("modules", 1, EARLY, LATE, "training"),
    ("training", 1, None, LATE, "modules"),
    ("modules", 1, EARLY, EARLY, "modules"),
    ("training", 2, EARLY, None, "modules"),
    ("training", 1, None, None, "training"),
])
def test_merged_order_matches_the_next_authorized_job(tmp_path, first, priority, operator_due, module_due, expected):
    cfg = flow.mixed(tmp_path, first=first)
    tr.save(cfg, tr.GOAL | {"elite": 2, "level": 60, "priority": priority, "deadline": operator_due})
    mod.save(cfg, [mod.GOAL | {"deadline": module_due}])
    plan = growth_training.prepare(cfg.accounts[0], Path(cfg.data_dir))
    orders = plan["supply"]["orders"]
    assert orders[0]["kind"] == expected
    assert len(orders) == len(plan["queue"]) == 2
    for order, (step, job) in zip(orders, plan["queue"], strict=True):
        assert order["kind"] == ("training" if step == growth_training.OP else "modules")
        assert order["item_costs"] == job["costs"]
        due = operator_due if step == growth_training.OP else module_due
        assert order.get("deadline") == job.get("deadline") == due
        if due is None:
            assert "deadline" not in job and "deadline" not in order


def test_earlier_module_cannot_bypass_required_operator_level(tmp_path):
    cfg = flow.mixed(tmp_path, first="modules", training_actions=["level"])
    tr.export(cfg, op=budget.OPER | {"level": 49})
    tr.save(cfg, tr.GOAL | {"elite": 2, "level": 50, "deadline": LATE})
    mod.save(cfg, [mod.GOAL | {"deadline": EARLY}])
    plan = growth_training.prepare(cfg.accounts[0], Path(cfg.data_dir))
    assert [job["kind"] for _, job in plan["queue"]] == ["level"]
    state = plan["states"][growth_training.MOD]
    assert not state["jobs"] and state["conditional"][0]["deadline"] == EARLY


def test_ledger_rejects_bypassing_an_earlier_module_with_a_valid_operator_bill(tmp_path):
    cfg = flow.mixed(tmp_path)
    mod.save(cfg, [mod.GOAL | {"deadline": EARLY}])
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    plan = growth_training.prepare(account, data)
    state = plan["states"][growth_training.OP]
    job = state["jobs"][0]
    target = operator_policy.title(job)
    facts = {
        "game_day": game_date(), "title": target, "quantity": 1, "job": job, "cost": 0,
        "paid": job["costs"], "stock": job["costs"], "templates": state["digest"],
        "growth": {"digest": plan["digest"]},
    }
    assert operator_policy.check_bill(state, target, facts)
    ledger = Ledger(data)
    with pytest.raises(SafetyViolationError, match="优先级"):
        ledger.claim(account, growth_training.OP, target, facts)
    assert not ledger.pending()


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def test_overdue_module_is_paid_first_then_operator_and_stop(tmp_path, device):
    cfg = flow.mixed(tmp_path, first="training")
    mod.save(cfg, [mod.GOAL | {"deadline": EARLY}])
    device.frames = [
        op.home(), *flow.mixed_stock(), *mod.advance(),
        *flow.mixed_stock(money=220000), *flow.skill_at_60(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps.index((1030, 612)) < device.taps.index((1000, 624))

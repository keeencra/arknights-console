"""The exported local budget uses confirmed routes, without anticipating lucky drops."""

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
import test_growth_resources as resources
import test_growth_resources_daily as daily
import test_growth_sanity as linked
import test_growth_training as growth
import test_training_daily as training
import test_workshop_budget as cases

from core.automation import training_supply
from core.planners import workshop_totals
from core.planners.training import MaterialBudget
from core.services import growth_budget, growth_staff
from core.services.overview import resolve_account_dir

FLAGS = {**cases.POLICY, "growth_chip_convert": True, "growth_book_craft": True}


def example(*costs, stock):
    orders = [resources.step(cost, i + 1) for i, cost in enumerate(costs)]
    supply = resources.supply(*orders, **FLAGS)
    supply["workshop"] = {"notes": [], "receipts": [], "restore": None}
    supply["staff"] = {"people": {"羽毛笔": cases.operator("羽毛笔", 24)}}
    ids = supply["item_ids"]
    stock = dict.fromkeys(ids.values(), 0) | stock
    view = training_supply.allocate(supply, [], {name: stock[key] for name, key in ids.items()})
    view["current_day"] = True
    budget = MaterialBudget(stock, 0, 0, True)
    targets = [{"name": order.operator, "priority": order.priority, "kind": order.kind,
                "warnings": [], **budget.allocate(order.cost)} for order in orders]
    report = {"targets": targets, "totals": budget.totals(), "workshop": view["workshop"]}
    return report, supply, view, stock, costs


def test_two_targets_share_one_chip_batch_and_retain_direct_requirements():
    args = example({"3221": 1}, {"3221": 1, "3281": 2}, stock={"3281": 5})
    report = args[0]
    workshop_totals.reconcile(*args)
    first, last = report["targets"]
    assert first["jobs"] == [{"name": "近卫芯片", "count": 2}] and not last["jobs"]
    assert first["materials"][0]["required"] == 3
    assert last["materials"][0]["available"] == 2
    row, = report["totals"]
    assert row["id"] == "3281" and row["required"] == row["training"] == 5 and row["gap"] == 0


def test_chip_groups_feed_only_the_unowned_dualchip():
    args = example({"3223": 2}, stock={"3223": 1, "3282": 3, "32001": 1})
    workshop_totals.reconcile(*args)
    target, = args[0]["targets"]
    assert target["jobs"] == [{"name": "近卫芯片组", "count": 2}, {"name": "近卫双芯片", "count": 1}]
    assert {r["id"]: r["required"] for r in args[0]["totals"]} == {"3223": 1, "3282": 3, "32001": 1}


def test_manual_chain_covers_only_the_planned_quantity():
    args = example({"3303": 2}, stock={"3301": 9})
    workshop_totals.reconcile(*args)
    target, = args[0]["targets"]
    assert target["jobs"] == [{"name": "技巧概要·卷2", "count": 3}, {"name": "技巧概要·卷3", "count": 1}]
    assert {m["id"]: m["gap"] for m in target["materials"]} == {"3301": 0, "3303": 1}


@pytest.mark.parametrize("change", ["stock", "inactive", "cost", "priority", "deadline", "count", "kind"])
def test_stale_or_unmatched_plan_preserves_original_local_estimate(change):
    report, supply, view, stock, costs = example({"3302": 2}, stock={"3301": 3})
    saved = deepcopy((report["targets"], report["totals"]))
    job, = view["workshop"]["jobs"]
    if change == "stock":
        stock["3301"] = 0
    elif change == "inactive":
        view["current_day"] = False
    elif change == "cost":
        costs[0]["3302"] += 1
    else:
        job[change] = {"priority": 2, "kind": "modules", "deadline": "2026-11-11T10:30", "count": 2}[change]
    workshop_totals.reconcile(report, supply, view, stock, costs)
    assert saved == (report["targets"], report["totals"])
    assert "保留原试算" in report["workshop"]["notes"][-1]


@pytest.mark.parametrize("low", [0, 3])
def test_real_budget_service_prints_manual_gaps_and_never_double_charges(tmp_path, monkeypatch, low):
    clock = linked.clock.__wrapped__(monkeypatch)
    cfg = daily.setup(tmp_path, op=training.OP, goal=training.GOAL, reserve=1000,
                      **(FLAGS | growth.AUTO | linked.LINK | {"growth_expand": True, "material_craft": True}))
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    actor = cases.operator("羽毛笔", 24)
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: {"people": {"羽毛笔": actor}})
    supply = training_supply.load(account, root, clock.instant)
    stock = dict.fromkeys(supply["item_ids"].values(), 0) | {"3301": low, "3302": 4, "4001": 1000, "30012": 4}
    path = resolve_account_dir(account, root) / "latest_DepotData.json"
    path.write_text(json.dumps({"done": True, "syncTime": clock.instant.isoformat(), "data": stock}))
    report = growth_budget.report(account, root, priority=4, first="training", craft=True)
    needs = Counter({r["id"]: r["required"] for r in report["totals"]})
    assert needs["3302"] == 6 - low // 3 and needs["3301"] == low
    assert needs["4001"] == 0 and report["reserve"] == 1000
    assert f"技巧概要·卷2 · 缺 {2 - low // 3}" in report["checklist"]

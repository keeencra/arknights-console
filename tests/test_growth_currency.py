"""Currency planning, quote binding and single-use receipts without device I/O."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from random import Random

import pytest
import test_growth_special as spec
import test_growth_special_daily as flow
from pydantic import ValidationError

from core.automation import depot, growth_special, material_policy, training_supply
from core.automation import growth_currency as currency
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.currency import choose
from core.planners.monthly_card import game_date

ROUTE = {"stage": "AB-4", "cost": 12, "gain": 12}
RED = {"growth_red_stages": ["AP-1", "AP-5"], "growth_red_runs": 2}
EVENT = {"growth_event_stages": [ROUTE], "growth_event_runs": 3}
QUOTE = {"balance": 70, "price": 90, "pack": 1, "stock": 0, "expiry": ""}


@pytest.mark.parametrize(
    "change",
    [
        {"growth_red_runs": 0},
        {"growth_red_runs": True},
        {"growth_event_runs": 51},
        {"growth_red_stages": []},
        {"growth_event_stages": []},
        {"growth_event_items": []},
        {"growth_red_items": []},
        {"growth_special": False},
        {"growth_resources": False},
        {"growth_red_stages": ["AP-2", "AP-2"]},
        {"growth_red_stages": ["AP-6"]},
        {"growth_red_stages": ["CE-1"]},
        {"growth_event_stages": [ROUTE, ROUTE]},
        {"sanity_cost_limit": 25},
        {"growth_event_stages": [ROUTE | {"gain": 0}]},
        {"growth_event_stages": [ROUTE | {"cost": 37}]},
        {"growth_event_stages": [ROUTE | {"cost": True}]},
        {"growth_event_stages": [ROUTE | {"extra": 1}]},
        *[
            {"growth_event_stages": [ROUTE | {"stage": s}]}
            for s in (
                "AP-1",
                "CE-2",
                "PR-A-1",
                "AB-EX-1",
                "AB-S-1",
                "1-7",
                "AB-0",
                "AB-01",
                " EX-4",
                "AB-1#",
            )
        ],
    ],
)
def test_malformed_or_orphaned_permissions(change):
    with pytest.raises(ValidationError):
        DailyPolicy(**(spec.BASE | spec.RED | spec.EVENT | RED | EVENT | change))


def test_legacy_exchange_does_not_authorize_fights():
    p = DailyPolicy(**spec.BASE, **spec.RED, **spec.EVENT)
    assert not currency.stages(p, "event") and not currency.stages(p, "red")
    assert not currency.select(p, spec.ZERO, "red", 10)
    assert not any("刷" in line for line in growth_special.targets(p, spec.ZERO))


def test_plan_is_optimal_against_exhaustive_small_routes():
    rng = Random(14041)
    for _ in range(500):
        candidates = [
            {"stage": i, "cost": rng.randint(1, 25), "gain": rng.randint(1, 39)}
            for i in range(rng.randint(1, 4))
        ]
        gap, limit, budget = rng.randint(0, 90), rng.randint(0, 4), rng.randint(0, 60)
        routes = []
        for count in range(1, limit + 1):
            for route in product(candidates, repeat=count):
                cost = sum(row["cost"] for row in route)
                gain = sum(row["gain"] for row in route)
                if cost <= budget and gap:
                    routes.append(((max(0, gap - gain), cost, count), route[0]))
        actual = choose(candidates, gap, limit, budget)
        if routes:
            best = min(score for score, _ in routes)
            assert actual in [stage for score, stage in routes if score == best]
        else:
            assert actual is None


def test_available_sanity_applies_to_entire_route_and_daily_limits_are_separate():
    p = DailyPolicy(
        **spec.BASE,
        **spec.RED,
        **spec.EVENT,
        **RED,
        growth_event_runs=2,
        growth_event_stages=[
            {"stage": s, "cost": cost, "gain": gain}
            for s, cost, gain in [("AB-1", 25, 25), ("AB-2", 10, 1), ("AB-3", 20, 20)]
        ],
        sanity_reserve=5,
    )
    assert currency.select(p, spec.ZERO, "event", 26, 25)["stage"] == "AB-3"
    assert currency.select(p, spec.ZERO, "event", 26, 40)["stage"] == "AB-1"
    used = spec.ZERO | {"event_runs": 2}
    assert currency.select(p, used, "event", 1, 100) is None
    assert currency.select(p, used, "red", 4, 15)["stage"] == "AP-1"
    assert not currency.select(p, used, "red", 4, 14)
    assert currency.select(p, used, "red", 20, 35)["stage"] == "AP-5"


def make_claim(tmp_path, *, bind=True):
    cfg = flow.setup(tmp_path, **RED, growth_red_reserve=1, sanity_reserve=10)
    a, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger, p = Ledger(data), a.autopilot.daily
    supply = training_supply.load(a, data)
    counts = {k: 100 for k in supply["names"]}
    counts.update({"近卫双芯片": 2, "近卫芯片组": 2, "芯片助剂": 0})
    choices = material_policy.catalog(p, a.maa_dir, supply)
    digest = depot.inputs(a, growth_special.STEP, choices, supply)[0]
    token = ledger.save_material_scan(a, game_date(), digest, counts, choices)
    report = training_supply.allocate(supply, choices, counts)
    job = growth_special.next_job(p, supply, report, counts, spec.ZERO)
    f = {
        "action": "farm",
        "job": job,
        "scan": token,
        "templates": digest,
        "game_day": game_date(),
        "quote": QUOTE.copy(),
        "gap": 21,
        "stage": "AP-5",
        "cost": 30,
        "before": 40,
        "quantity": 1,
        "method": "auto_deploy",
        "difficulty": "normal",
    }
    if bind:
        ledger.bind_currency_quote(a, f, f["quote"])
    return a, ledger, f


@pytest.mark.parametrize(
    "change",
    [
        {"cost": 29},
        {"before": 39},
        {"stage": "AP-1", "cost": 10},
        {"quantity": True},
        {"gap": 0},
        {"gap": 20},
        {"extra": 1},
        {"method": "auto"},
        {"difficulty": "EX"},
        {"quote": QUOTE | {"price": 89}, "gap": 20},
        {"quote": QUOTE | {"balance": 69}, "gap": 22},
        {"quote": QUOTE | {"balance": 91}, "gap": 0},
        {"quote": QUOTE | {"stock": 1}},
        {"quote": QUOTE | {"pack": 2}},
        {"quote": QUOTE | {"balance": False}},
        {"quote": None},
        {"templates": "different"},
        {"scan": "9" * 32},
        {"game_day": "2020-01-01"},
        "unbound",
        "job",
        "used",
        "no_grant",
    ],
)
def test_cannot_forge_a_farming_claim(tmp_path, change):
    a, ledger, f = make_claim(tmp_path, bind=change != "unbound")
    if change == "job":
        f["job"]["gap"] += 1
    elif change == "used":
        with pytest.raises(SafetyViolationError):
            ledger.bind_currency_quote(a, f, f["quote"])
        f["job"]["product_before"] += 1
    elif change == "no_grant":
        a.autopilot.daily.growth_red_runs = 0
    elif isinstance(change, dict):
        f.update(change)
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, growth_special.STEP, f["stage"], f)
    assert not ledger.pending() and not ledger.material_scan(a)["used"]


@pytest.mark.parametrize("outcome", ["verified", "manual_applied", "manual_not_applied"])
def test_only_one_receipt_counts_and_does_not_spend_the_minted_currency(tmp_path, outcome):
    a, ledger, f = make_claim(tmp_path)
    token = ledger.claim(a, growth_special.STEP, "AP-5", f)
    assert ledger.material_scan(a)["used"]
    e = {
        "action": "farm",
        "kind": "red",
        "name": "芯片助剂",
        "stage": "AP-5",
        "home": True,
        "stars": 3,
        "after": 10,
        "balance": 90,
        "gain": 20,
        "quote": QUOTE | {"balance": 90},
    }
    for changes in [
        {"balance": 70, "gain": 0, "quote": QUOTE},
        {"stage": "AP-1"},
        {"home": 1},
        {"gain": 21},
        {"stars": 2},
        {"after": 11},
        {"quote": e["quote"] | {"price": 91}},
    ]:
        with pytest.raises(SafetyViolationError):
            ledger.close(token, "verified", e | changes)
        assert ledger.pending()
    ledger.close(token, outcome, e if outcome == "verified" else {"checked": True})
    usage = ledger.daily_usage(a, game_date())
    applied = int(outcome != "manual_not_applied")
    assert usage["special"].get("red_runs", 0) == applied
    assert usage["combat"]["spent"] == applied * 30 and not usage["special"]["red"]
    with pytest.raises(SafetyViolationError):
        ledger.claim(a, growth_special.STEP, "AP-5", deepcopy(f))


def test_valid_event_quote_does_not_imply_time_to_farm():
    p = DailyPolicy(**spec.BASE, **spec.EVENT, **EVENT)
    job = {
        "kind": "event",
        "name": "数据增补条",
        "event": "远航活动",
        "shop": "远航商店",
        "budget": 100,
        "gap": 2,
        "reserve": 0,
        "price_limit": 10,
    }
    q = {
        "balance": 1,
        "price": 5,
        "pack": 2,
        "stock": 1,
        "expiry": (datetime.now(UTC) + timedelta(minutes=4)).isoformat(),
    }
    assert currency.valid_quote(p, job, q, spec.ZERO) and not currency.time_for_battle(q)
    assert not currency.valid_quote(p, job, q | {"pack": 3}, spec.ZERO)
    assert not currency.valid_quote(p, job, q | {"price": 11}, spec.ZERO)
    assert not currency.valid_quote(p, job, q | {"stock": 0}, spec.ZERO)
    assert not currency.valid_quote(p, job, q | {"expiry": "bad"}, spec.ZERO)
    assert not currency.valid_quote(p, job | {"budget": 4}, q, spec.ZERO | {"event": 96})

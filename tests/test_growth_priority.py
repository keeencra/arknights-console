"""Select across combat, workshop, factory, and shop from one synthetic inventory."""

import sqlite3

import pytest
import test_growth_resources as resources
import test_growth_special as spec

from core.automation import (
    daily_policy,
    growth_calendar,
    growth_priority,
    growth_special,
    material_policy,
    rotation,
    training_supply,
)
from core.automation.safety import SafetyViolationError
from core.planners.monthly_card import game_date

LINKED = {
    "growth_open_from": "2000-01-01T00:00", "growth_open_until": "2099-01-01T00:00",
    **spec.BASE, **spec.RED, **spec.EVENT, **spec.FACTORY,
    "growth_sanity": True, "sanity_clear": True,
    "growth_red_stages": ["AP-1"], "growth_red_runs": 2,
    "growth_event_stages": [{"stage": "AB-4", "cost": 12, "gain": 12}], "growth_event_runs": 2,
}
ROCK = resources.stage("1-7", "源岩")


def decide(orders, counts, **options):
    settings = LINKED | options
    policy = resources.account(**settings).autopilot.daily
    supply = resources.supply(*orders, **settings)
    report = training_supply.allocate(supply, [resources.CA, resources.PACK, ROCK], counts)
    job = growth_special.next_job(policy, supply, report, counts, spec.ZERO)
    return growth_priority.pick(report, job, policy), report, job


@pytest.mark.parametrize("first,source", [("training", "material_farm"), ("modules", "growth_special")])
@pytest.mark.parametrize("token,name", [
    ("mod_unlock_token", "模组数据块"), ("mod_update_token_1", "数据增补条"),
])
def test_same_tier_uses_family_preference_before_source(first, source, token, name):
    orders = [resources.step({"3303": 1}), resources.step({token: 2}, kind="modules")]
    choice, report, job = decide(orders, {"技巧概要·卷3": 0, name: 0}, growth_first=first)
    assert choice == source and job["name"] == name
    assert report["growth_ranks"]["special"][name] == [1, int(first != "modules")]
    assert report["growth_ranks"]["farm"] == [1, int(first != "training")]


def test_catalyst_and_factory_precede_lower_farm_then_lose_priority_once_supplied():
    orders = [
        resources.step({"3223": 1}), resources.step({"3303": 120}, 2),
        resources.step({"3223": 1}, 3),
    ]
    stock = {"近卫双芯片": 0, "近卫芯片组": 4, "芯片助剂": 0, "技巧概要·卷3": 0}
    choice, report, job = decide(orders, stock)
    assert choice == "growth_special" and job["name"] == "芯片助剂"
    assert report["growth_ranks"]["special"]["芯片助剂"] == [1, 0]
    stock["芯片助剂"] = 1
    choice, report, job = decide(orders, stock)
    assert choice == "growth_special" and job["kind"] == "factory"
    assert report["growth_ranks"]["special"]["芯片助剂"] == [3, 0]
    stock.update({"近卫双芯片": 1, "近卫芯片组": 2, "芯片助剂": 0})
    choice, report, job = decide(orders, stock)
    assert choice == "material_farm" and report["choice"] == resources.CA
    assert report["growth_ranks"]["special"]["近卫双芯片"] == [3, 0]
    stock["技巧概要·卷3"] = 120
    assert decide(orders, stock)[0] == "growth_special"
    stock["近卫双芯片"] = 2
    assert decide(orders, stock)[0] is None


def test_prepare_high_priority_chip_pack_before_low_priority_shop_item():
    orders = [resources.step({"3223": 1}), resources.step({"mod_unlock_token": 3}, 2, "modules")]
    counts = {"近卫双芯片": 0, "近卫芯片组": 1, "芯片助剂": 1, "模组数据块": 0}
    choice, report, job = decide(orders, counts)
    assert job["name"] == "模组数据块" and choice == "material_farm"
    assert report["choice"] == resources.PACK


@pytest.mark.parametrize("priority,quantity,expected", [
    (1, 3, "material_craft"), (1, 2, "material_farm"), (3, 3, "growth_special"),
])
def test_recipe_or_its_ingredient_inherits_original_priority(priority, quantity, expected):
    orders = [resources.step({"30012": 1}, priority), resources.step({"mod_unlock_token": 1}, 2, "modules")]
    counts = {"源岩": quantity, "固源岩": 0, "龙门币": 500, "模组数据块": 0}
    choice, report, _ = decide(orders, counts)
    assert choice == expected
    assert report["growth_ranks"]["craft" if quantity == 3 else "farm"] == [priority, 0]


def test_no_farming_before_ready_jobs_of_same_priority_and_family():
    orders = [resources.step({"30012": 1, "3303": 1, "3223": 1})]
    stock = {"源岩": 3, "固源岩": 0, "龙门币": 200, "技巧概要·卷3": 0,
             "近卫双芯片": 0, "近卫芯片组": 2, "芯片助剂": 1}
    assert decide(orders, stock)[0] == "material_craft"
    assert decide(orders, stock, material_craft=False)[0] == "growth_special"
    stock.update({"固源岩": 1, "近卫双芯片": 1})
    assert decide(orders, stock)[0] == "material_farm"
    assert decide(orders, stock, material_farm=False, material_craft=False)[0] is None


@pytest.mark.parametrize("reading", [None, True, -1, 0.0])
def test_invalid_stock_stops_all_sources(reading):
    orders = [resources.step({"30012": 1, "3303": 1, "3223": 1})]
    stock = {"源岩": 3, "固源岩": 0, "龙门币": 200, "技巧概要·卷3": reading,
             "近卫双芯片": 0, "近卫芯片组": 2, "芯片助剂": 1}
    choice, report, job = decide(orders, stock)
    assert choice is None and job is None and "growth_ranks" not in report
    assert "待核实" in report["reason"]


def test_old_material_mode_has_no_cross_source_priority_metadata():
    supply = resources.supply(resources.step({"3303": 1}))
    report = training_supply.allocate(supply, [resources.CA], {"技巧概要·卷3": 0})
    assert report["choice"] == resources.CA
    assert "growth_sanity" not in supply and "growth_ranks" not in report
    assert growth_priority.pick(report, None, resources.account(**LINKED).autopilot.daily) is None


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
    finally:
        connection.close()


def claim_args(db, orders, counts):
    p = resources.account(**LINKED).autopilot.daily
    supply = resources.supply(*orders, **LINKED)
    owner, day, choices = "fixture", game_date(), [resources.CA, resources.PACK, ROCK]
    token = material_policy.save_scan(db, owner, day, "digest", counts, choices)
    usage = daily_policy.usage(None, owner, day)
    return {
        "p": p, "db": db, "owner": owner, "day": day,
        "facts": {"templates": "digest", "scan": token},
        "supply": supply, "choices": choices, "usage": usage,
    }


@pytest.mark.parametrize("first", ["material_farm", "material_craft", "growth_special"])
def test_transaction_accepts_only_first_source_and_leaves_scan_for_consumer(db, first):
    costs = {"material_farm": "3303", "material_craft": "30012", "growth_special": "mod_unlock_token"}
    orders = [resources.step({key: 1}, 1 if step == first else 2) for step, key in costs.items()]
    counts = {"源岩": 3, "固源岩": 0, "龙门币": 200, "技巧概要·卷3": 0, "模组数据块": 0}
    args = claim_args(db, orders, counts)
    args["usage"]["special"]["red"] = 90
    args["facts"]["job"] = {"kind": "red", "name": "模组数据块"}
    for step in costs:
        if step == first:
            growth_priority.authorize(**args, step=step)
        else:
            with pytest.raises(SafetyViolationError):
                growth_priority.authorize(**args, step=step)
    assert not material_policy.latest(db, args["owner"])["used"]


@pytest.mark.parametrize("factory", [False, True])
def test_exhausted_first_order_cannot_be_bypassed_by_another_source_or_store(db, factory):
    orders = [resources.step({"3223": 1}), resources.step({"3303": 1}, 2),
              resources.step({"mod_update_token_1": 1}, 3, "modules")]
    counts = {"近卫双芯片": 0, "近卫芯片组": 2, "芯片助剂": int(factory),
              "技巧概要·卷3": 0, "数据增补条": 0}
    args = claim_args(db, orders, counts)
    p = args["p"]
    used = args["usage"]["special"]
    if factory:
        used["factory"] = p.growth_factory_limit
    else:
        used["red"] = p.growth_red_limit
    report = material_policy.analyze(p, args["choices"], counts, args["supply"])
    later = growth_special.next_job(p, args["supply"], report, counts, used)
    assert later["name"] == "数据增补条"
    args["facts"]["job"] = later
    for step in ("material_farm", "growth_special"):
        with pytest.raises(SafetyViolationError):
            growth_priority.authorize(**args, step=step)
    assert not material_policy.latest(db, args["owner"])["used"]


@pytest.mark.parametrize("issue", ["used", "token", "owner", "day", "digest", "catalog", "missing", "met"])
def test_transaction_requires_matching_unused_scan_and_actionable_gap(db, issue):
    counts = {} if issue == "missing" else {"技巧概要·卷3": int(issue == "met")}
    args = claim_args(db, [resources.step({"3303": 1})], counts)
    if issue == "used":
        db.execute("UPDATE material_scan SET used=1")
    elif issue == "token":
        args["facts"]["scan"] = "other"
    elif issue == "owner":
        args["owner"] = "different"
    elif issue == "day":
        args["day"] = "2000-01-01"
    elif issue == "digest":
        args["facts"]["templates"] = "other"
    elif issue == "catalog":
        args["choices"] = [resources.CA]
    with pytest.raises(SafetyViolationError):
        growth_priority.authorize(**args, step="material_farm")


def test_screen_closure_scoped_to_owner_day_and_rechecked_on_claim(db):
    args = claim_args(db, [resources.step({"3303": 1})], {"技巧概要·卷3": 0})
    growth_priority.authorize(**args, step="material_farm")
    db.execute("CREATE TABLE actions(outcome TEXT)")
    day, owner = args["day"], args["owner"]
    growth_calendar.mark_closed(db, owner, day, "CA-5")
    assert growth_calendar.closed(db, owner, day) == ("CA",)
    assert not growth_calendar.closed(db, "another", day)
    assert not growth_calendar.closed(db, owner, "2000-01-01")
    with pytest.raises(SafetyViolationError):
        growth_priority.authorize(**args, step="material_farm")
    with pytest.raises(SafetyViolationError):
        material_policy.consume(db, owner, day, args["p"], "CA-5", args["facts"] | {"cost": 20},
                                args["supply"], choices=args["choices"])
    db.execute("INSERT INTO actions VALUES('pending')")
    with pytest.raises(SafetyViolationError):
        growth_calendar.mark_closed(db, owner, day, "PR-D-1")
    assert not material_policy.latest(db, owner)["used"]


def test_red_wait_needs_this_scan_shortfall_and_still_closed_ap(db, monkeypatch):
    from datetime import datetime

    args = claim_args(db, [resources.step({"mod_unlock_token": 1}), resources.step({"3303": 1}, 2)],
                      {"模组数据块": 0, "技巧概要·卷3": 0})
    p, owner, day, supply = args["p"], args["owner"], args["day"], args["supply"]
    p.growth_open_from = p.growth_open_until = ""
    monkeypatch.setattr(rotation, "utc_now", lambda: datetime.fromisoformat("2026-11-03T13:00+08:00"))
    scan = material_policy.latest(db, owner)
    report = material_policy.analyze(p, args["choices"], scan["counts"], supply)
    job = growth_special.next_job(p, supply, report, scan["counts"], args["usage"]["special"])
    price = job["price_limit"]
    quote = {"price": price, "pack": 1, "balance": 0, "stock": 1, "expiry": ""}

    def save(proof):
        args["facts"]["scan"] = material_policy.save_scan(
            db, owner, day, "digest", scan["counts"], args["choices"], red_wait=proof,
        )

    for proof in (None, (job, quote | {"balance": price}), (job, quote | {"price": 1})):
        save(proof)
        with pytest.raises(SafetyViolationError):
            growth_priority.authorize(**args, step="material_farm")
    save((job, quote))
    growth_priority.authorize(**args, step="material_farm")
    monkeypatch.setattr(rotation, "utc_now", lambda: datetime.fromisoformat("2026-11-08T13:00+08:00"))
    with pytest.raises(SafetyViolationError):
        growth_priority.authorize(**args, step="material_farm")
    save(None)
    monkeypatch.setattr(rotation, "utc_now", lambda: datetime.fromisoformat("2026-11-03T13:00+08:00"))
    with pytest.raises(SafetyViolationError):
        growth_priority.authorize(**args, step="material_farm")

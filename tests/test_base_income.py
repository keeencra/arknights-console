"""Only synthetic Skland data, isolated field observations and a temporary journal."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from core.automation.ledger import Ledger, identity
from core.config import AccountConfig, EmulatorConfig
from core.services import base_income, riic_field, skland

NOW = datetime.fromisoformat("2026-12-28T15:00:00+08:00")
TS = int(NOW.timestamp())


@pytest.fixture
def base(monkeypatch):
    account = AccountConfig(
        id="sample",
        name="示例",
        maa_dir=None,
        server="official",
        emulator=EmulatorConfig(type="none", adb_endpoint="fixture-only"),
    )
    uid = account.autopilot.expected_uid = "123456789"

    def room(slot, **params):
        return dict(slotId=slot, level=2, chars=[], lastUpdateTime=TS - 10, **params)

    order = {
        "type": "O_GOLD",
        "instId": 78901234,
        "delivery": [{"type": "MATERIAL", "id": "3003", "count": 3}],
        "gain": {"type": "GOLD", "id": "4001", "count": 1800},
    }
    building = {
        "control": room("main"),
        "powers": [room("grid")],
        "tiredChars": [],
        "tradings": [
            room(
                "slot_11", strategy="O_GOLD", stock=[order], stockLimit=5, completeWorkTime=TS + 90
            )
        ],
        "manufactures": [
            room("slot_12", formulaId="1", weight=0, capacity=40, complete=0, remain=0),
            room(
                "slot_31",
                formulaId="2",
                weight=20,
                capacity=40,
                complete=2,
                remain=98,
                speed=1.5,
                completeWorkTime=TS + 2090,
            ),
        ],
        "labor": {"lastUpdateTime": TS - 8, "maxValue": 200, "value": 190, "remainSecs": 2401},
    }
    info = {
        "currentTs": TS,
        "status": {"uid": uid, "name": "例"},
        "building": building,
        "chars": [{"charId": "actor"}],
        "manufactureFormulaInfoMap": {
            "1": {"itemId": "3003", "weight": 2, "costPoint": 1000},
            "2": {"itemId": "2003", "weight": 10, "costPoint": 3000},
        },
    }
    record = {"uid": uid, "official": True, "channel": "官方", "name": "例", "info": info}
    link = {"automatic": False}
    links = {skland.scope(account): link}
    monkeypatch.setattr(skland, "read", lambda _: {"links": links})
    monkeypatch.setattr(skland, "time", SimpleNamespace(time=lambda: TS))
    monkeypatch.setattr(skland, "bridge", lambda *_: pytest.fail("offline only"))

    def project():
        snap = link["snapshot"] = skland.project(account, [record], 0, TS)
        return snap

    project()
    return account, building, project


def test_read_only_observation_with_exact_orders_and_sorted_station_ids(tmp_path, base):
    account, _, project = base
    snap = project()
    before = deepcopy(snap)
    result = base_income.snapshot(account, tmp_path, NOW)
    assert result["source"] == "森空岛"
    assert result["at"] == (NOW - timedelta(seconds=10)).isoformat()
    assert result["drones"] == {
        "at": (NOW - timedelta(seconds=8)).isoformat(),
        "count": 190,
        "capacity": 200,
        "remaining": 2401,
        "seconds_per_unit": 241,
        "boost_seconds": None,
    }
    record, gold, trade = result["rooms"]
    assert record["station"] == 1 and record["product"] == "中级作战记录"
    assert (record["ready"], record["queued"], record["capacity"]) == (2, 98, 4)
    assert record["efficiency"] == 50 and record["seconds_per_unit"] == 2000
    assert record["remaining"] == 100 and record["idle"] is False
    assert gold["room"] == "制造站2" and gold["idle"] is True
    assert gold["product"] == "赤金" and gold["seconds_per_unit"] is None
    assert trade["product"] == "龙门商法" and trade["ready"] == 1
    assert trade["orders"] == [{"gold": 3, "lmd": 1800}] and trade["remaining"] == 100
    assert "123456789" not in json.dumps(result, allow_nan=False)
    assert "78901234" not in json.dumps(snap)
    assert before == snap and not Ledger(tmp_path).path.exists()


def test_explicit_zero_gold_cost_keeps_the_confirmed_payment(tmp_path, base):
    account, building, project = base
    building["tradings"][0]["stock"][0]["delivery"][0]["count"] = 0
    project()
    trade = base_income.snapshot(account, tmp_path, NOW)["rooms"][-1]
    assert trade["orders"] == [{"gold": 0, "lmd": 1800}]


def test_repeated_order_or_out_of_range_timer_cannot_fund_a_plan(tmp_path, base):
    account, building, project = base
    building["tradings"][0]["stock"] *= 2
    building["tradings"][0]["completeWorkTime"] = 10**12
    building["labor"]["remainSecs"] = 10**12
    project()
    result = base_income.snapshot(account, tmp_path, NOW)
    trade = result["rooms"][-1]
    assert trade["orders"] == [] and trade["remaining"] is None
    assert result["drones"]["seconds_per_unit"] is None


@pytest.mark.parametrize(
    "error", ["wrong_item", "multiple", "missing", "empty", "currency", "boolean"]
)
def test_invalid_trade_terms_never_imply_a_price(tmp_path, base, error):
    account, building, project = base
    order = building["tradings"][0]["stock"][0]
    if error == "wrong_item":
        order["delivery"][0]["id"] = "3141"
    if error == "multiple":
        order["delivery"] *= 2
    if error == "missing":
        order["delivery"][0].pop("count")
    if error == "empty":
        order["delivery"] = []
    if error == "currency":
        order["gain"]["id"] = "4002"
    if error == "boolean":
        order["gain"]["count"] = True
    project()
    room = base_income.snapshot(account, tmp_path, NOW)["rooms"][-1]
    assert room["orders"] == [] and room["ready"] == 1


def test_other_trade_strategies_are_not_money_orders(tmp_path, base):
    account, building, project = base
    building["tradings"][0]["strategy"] = "O_DIAMOND"
    project()
    # The shared RIIC layout guard rejects a non-LMD strategy before navigation.
    assert base_income.layout(account, tmp_path) == []
    assert base_income.snapshot(account, tmp_path, NOW) == {}


def test_unknowns_and_separate_labor_clock(tmp_path, base):
    account, building, project = base
    building["labor"]["lastUpdateTime"] = TS - skland.FRESH - 1
    building["manufactures"][1].update(complete=True, speed=float("nan"))
    building["manufactures"][0].pop("remain")
    project()
    result = base_income.snapshot(account, tmp_path, NOW)
    assert result["drones"]["count"] is None
    record, gold, _ = result["rooms"]
    assert record["ready"] is record["efficiency"] is record["remaining"] is None
    assert gold["idle"] is None
    json.dumps(result, allow_nan=False)


def test_expired_observation_only_supplies_navigation_hints(tmp_path, base):
    account, building, project = base
    building["manufactures"][0]["lastUpdateTime"] = TS - 901
    project()
    assert not base_income.snapshot(account, tmp_path, NOW)
    assert base_income.layout(account, tmp_path) == [
        {"station": 1, "room": "制造站1", "product": "中级作战记录"},
        {"station": 2, "room": "制造站2", "product": "赤金"},
        {"station": 1, "room": "贸易站1", "product": "龙门商法"},
    ]


@pytest.mark.parametrize(
    "failure", ["uid", "product", "slot", "slot_alias", "cross_slot", "future"]
)
def test_failed_binding_layout_or_time_checks(tmp_path, base, failure):
    account, building, project = base
    if failure == "uid":
        account.autopilot.expected_uid = "123456780"
    else:
        if failure == "product":
            building["tradings"][0]["strategy"] = "O_DIAMOND"
        if failure == "slot":
            building["manufactures"][0]["slotId"] = "unknown"
        if failure == "slot_alias":
            building["manufactures"][0]["slotId"] = "31"
        if failure == "cross_slot":
            building["tradings"][0]["slotId"] = "31"
        if failure == "future":
            building["manufactures"][0]["lastUpdateTime"] = TS + 1
        project()
    assert not base_income.snapshot(account, tmp_path, NOW)
    if failure != "future":
        assert not base_income.layout(account, tmp_path)


def test_field_rescan_does_not_refresh_cached_counts_or_recovery(tmp_path, base):
    account, _, project = base
    snap = project()
    labels = [
        ("控制中枢", ""),
        ("贸易站1", "LMD"),
        ("制造站2", "Pure Gold"),
        ("制造站1", "Battle Record"),
        ("发电站1", ""),
    ]
    observed = [
        {
            "label": label,
            "product": product,
            "slot": room["slot"],
            "level": 2,
            "staff": [],
            "efficiency": "+31.5%",
        }
        for room, (label, product) in zip(snap["rooms"], labels, strict=True)
    ]
    observed[0]["staff"] = [{"name": "actor", "mood": 20}]
    riic_field.store(
        tmp_path,
        account,
        skland.scope(account),
        {"at": TS, "rooms": observed, "drones": [100, 200]},
    )
    result = base_income.snapshot(account, tmp_path, NOW)
    assert result["source"] == "本号基建复扫"
    assert result["rooms"][0]["efficiency"] == 31.5
    assert result["drones"]["count"] == 100 and result["drones"]["seconds_per_unit"] is None
    for room in result["rooms"]:
        assert room["ready"] is room["remaining"] is room["queued"] is None
        assert not room["orders"] and room["idle"] is None
    riic_field.store(tmp_path, account, skland.scope(account), {"changed_at": TS})
    assert not base_income.snapshot(account, tmp_path, NOW)


@pytest.mark.parametrize(
    ("step", "state"),
    [
        ("base_drone", "verified"),
        ("base_collect", "verified"),
        ("base_shift", "manual_applied"),
        ("other", "pending"),
        ("growth_special", "verified"),
    ],
)
def test_same_role_change_invalidates_stock_even_inside_transaction(tmp_path, base, step, state):
    account, _, _ = base
    ledger = Ledger(tmp_path)
    with ledger._open(write=True) as db:
        db.execute(
            "INSERT INTO actions(id, owner, step, outcome, resolved_at, facts) VALUES(?,?,?,?,?,?)",
            ("one", "other", step, state, NOW.isoformat(), '{"job":{"kind":"factory"}}'),
        )
        assert base_income.snapshot(account, tmp_path, NOW, db=db)
        db.execute("UPDATE actions SET owner=?", (identity(account),))
        assert not base_income.snapshot(account, tmp_path, NOW, db=db)
    assert not base_income.snapshot(account, tmp_path, NOW)

"""A fresh warehouse scan cannot authorize a superseded farming decision."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
import test_growth_resources as res

from core.automation import material_policy, penguin_cache, rotation
from core.automation.safety import SafetyViolationError
from core.planners.monthly_card import game_date


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        yield connection


@pytest.mark.parametrize("change", ["unchanged", "reversed", "expired"])
def test_claim_rechecks_regular_stage_ranking_without_spending_rejected_scan(db, monkeypatch, change):
    now = datetime(2026, 12, 4, 1, tzinfo=UTC)
    monkeypatch.setattr(rotation, "utc_now", lambda: now)
    day = game_date()
    opts = {"growth_penguin": True, "growth_sanity": True, "sanity_clear": True,
            "growth_expand": False, "material_craft": False}
    policy = res.account(**opts).autopilot.daily
    supply = res.supply(res.step({"30012": 1}), **opts)
    counts = dict.fromkeys(supply["names"], 0)
    stages = [{"stage_id": "main_01-07", "stage": "1-7", "cost": 6},
              {"stage_id": "main_01-08", "stage": "1-8", "cost": 8}]
    choices = [stage | {"drops": ["固源岩"]} for stage in stages]
    item = {"item_id": "30012", "name": "固源岩", "times": 1000, "start": 1556676000000, "end": None}
    rows = [stages[0] | item | {"quantity": 250}, stages[1] | item | {"quantity": 1000}]
    checked = now - timedelta(hours=24) + timedelta(seconds=1) if change == "expired" else now
    penguin_cache.save(db, checked, rows, "初次统计")
    report = material_policy.analyze(policy, choices, counts, supply, db=db)
    assert report["choice"]["stage"] == "1-8"
    token = material_policy.save_scan(db, "role", day, "digest", counts, choices)
    facts = {"scan": token, "templates": "digest", "cost": 8}

    if change == "reversed":
        rows[0]["quantity"], rows[1]["quantity"] = 1000, 250
        penguin_cache.save(db, now, rows, "同秒刷新")
    elif change == "expired":
        now += timedelta(seconds=1)

    if change == "unchanged":
        material_policy.consume(db, "role", day, policy, "1-8", facts, supply, choices=choices)
    else:
        with pytest.raises(SafetyViolationError):
            material_policy.consume(db, "role", day, policy, "1-8", facts, supply, choices=choices)
        assert not material_policy.latest(db, "role")["used"]
        material_policy.consume(db, "role", day, policy, "1-7", facts | {"cost": 6}, supply, choices=choices)
    assert material_policy.latest(db, "role")["used"]

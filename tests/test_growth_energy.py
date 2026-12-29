"""Synthetic medicine panels, explicit timestamps and a per-test ledger."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import test_medicine_screen as screens
import test_sanity_daily as combat

from core.automation import growth_energy as energy
from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.monthly_card import BEIJING_TZ, game_date

NOW = datetime(2026, 11, 7, 5, tzinfo=UTC)
OWNER = "fixture:12345678"
OTHER = "fixture:87654321"
EMPTY = {"available": None, "capacity": None, "at": None, "medicines": []}
DAY = {"gain": 60, "count": 3, "minutes_left": 2880, "valid_for": 1440}
HOUR = {"gain": 20, "count": 4, "minutes_left": 180, "valid_for": 120}
P = DailyPolicy(
    growth_sanity=True, sanity_clear=True, material_mode="growth", growth_resources=True,
    material_farm=True, expiring_medicine=True, expiry_hours=48, sanity_reserve=15,
)


@pytest.fixture
def db(tmp_path):
    with Ledger(tmp_path)._open(write=True) as connection:
        yield connection


def stamp(at):
    return at.astimezone(BEIJING_TZ).isoformat()


def receipt(db, step, facts, evidence, *, at=NOW, outcome="verified", owner=OWNER):
    db.execute("""INSERT INTO actions
        (id, owner, step, target, game_day, created_at, resolved_at, outcome, facts, evidence)
        VALUES(?,?,?,?,?,?,?,?,?,?)""", (
        uuid4().hex, owner, step, "1-7", game_date(at), at.isoformat(),
        at.isoformat() if outcome != "pending" else None, outcome, json.dumps(facts), json.dumps(evidence),
    ))


def dose(db, *, count=3, before=35, after=95, **kwargs):
    facts = {
        "method": "medicine", "before": before, "gain": 60, "capacity": 135, "stock": count,
        "quantity": 1, "minutes_left": 2880,
    }
    receipt(db, "expiring_medicine", facts, {"after": after, "quantity": 1, "closed": True}, **kwargs)


def battle(db, at=NOW):
    receipt(db, "material_farm", {"cost": 6, "before": 35, "quantity": 1}, {
        "after": 29, "quantity": 1, "stage": "1-7", "stars": 3, "difficulty": "normal",
    }, at=at)


def test_panel_uses_preview_for_selected_card_and_raw_gain_for_other_cards():
    page = screens.screen(combat.medicine(*screens.card()))
    assert energy.observe_medicines(page, 35, 135) == [DAY, HOUR]
    assert energy.observe_medicines(page, 35, 134) == []
    loose = screens.screen(screens.panel(*screens.card(expiry="剩余15分钟")))
    assert energy.observe_medicines(loose) == [HOUR | {"minutes_left": 16, "valid_for": 15}]


@pytest.mark.parametrize("frame", [
    combat.medicine("源石"), combat.medicine(quantity=2), combat.medicine(stock=0),
    combat.medicine(expiry="永久"), combat.medicine(target=136),
    combat.mark(screens.panel(*screens.card()), "UseStone", 680, 210),
    screens.panel("暂无可用理智药"), screens.panel(*screens.card(expiry="到期日不明")),
    screens.panel(*screens.card(), ("2小时", 1090, 365)),
    screens.panel(*screens.card(), ("+30", 1072, 265)),
    screens.panel(("1小时", 1080, 353), ("4", 1080, 309), ("+20", 1200, 263)),
])
def test_uncertain_or_paid_screen_has_no_projection(frame):
    assert energy.observe_medicines(screens.screen(frame), 35, 135) == []


def test_balance_before_reserve_only_regenerates_with_a_known_cap(db):
    assert energy.read(db, OWNER, NOW, P) == EMPTY
    battle(db)
    later = NOW + timedelta(hours=1)
    assert energy.read(db, OWNER, later, P) == {
        "available": 29, "capacity": None, "at": stamp(NOW), "medicines": [],
    }
    energy.save(db, OWNER, later, 133, 135)
    assert energy.read(db, OWNER, later + timedelta(seconds=359), P)["available"] == 133
    assert energy.read(db, OWNER, later + timedelta(seconds=360), P)["available"] == 134
    assert energy.read(db, OWNER, later + timedelta(hours=1), P)["available"] == 135
    energy.save(db, OWNER, later + timedelta(hours=2), 172, 135)
    assert energy.read(db, OWNER, later + timedelta(hours=3), P)["available"] == 172


def test_separate_panel_and_balance_cursors_prevent_double_spending(db):
    energy.save(db, OWNER, NOW, 35, 135, [DAY, HOUR])
    dose(db)
    first = energy.read(db, OWNER, NOW, P)
    assert first["available"] == 95 and first["capacity"] == 135
    assert [(m["gain"], m["count"]) for m in first["medicines"]] == [(20, 4), (60, 2)]
    assert energy.read(db, OWNER, NOW, P) == first
    # The next terminal read updates only the balance, even on the same timestamp.
    energy.save(db, OWNER, NOW, 35, 135)
    battle(db)
    after = energy.read(db, OWNER, NOW, P)
    assert after["available"] == 29 and after["medicines"] == first["medicines"]
    assert energy.read(db, OWNER, NOW + timedelta(minutes=6), P)["available"] == 30
    energy.save(db, OWNER, NOW, 29, 135, [DAY | {"count": 2}])
    assert energy.read(db, OWNER, NOW, P)["medicines"][0]["count"] == 2
    energy.save(db, OWNER, NOW, 29, 135, [])
    assert energy.read(db, OWNER, NOW, P)["medicines"] == []


@pytest.mark.parametrize("count", [1, 3])
def test_verified_single_bottle_receipt_can_stand_alone(db, count):
    dose(db, count=count)
    view = energy.read(db, OWNER, NOW, P)
    assert view["available"] == 95 and view["capacity"] == 135
    assert sum(m["count"] for m in view["medicines"]) == count - 1
    assert energy.read(db, OTHER, NOW, P) == EMPTY


def test_truncated_expiry_uses_separate_eligibility_and_expiry_bounds(db):
    energy.save(db, OWNER, NOW, 35, 135, [HOUR])
    short = P.model_copy(update={"expiry_hours": 2})
    medicine, = energy.read(db, OWNER, NOW, short)["medicines"]
    assert medicine == {
        "gain": 20, "count": 4, "expires": stamp(NOW + timedelta(hours=2)),
        "usable_from": stamp(NOW + timedelta(hours=1)),
    }
    fallback = short.model_copy(update={"growth_medicine_fallback": True})
    assert energy.read(db, OWNER, NOW, fallback)["medicines"][0]["usable_from"] == stamp(NOW)
    assert energy.read(db, OWNER, NOW + timedelta(hours=2), fallback)["medicines"] == []
    for update in ({"expiry_hours": 1}, {"expiring_medicine": False}, {"growth_sanity": False}):
        assert energy.read(db, OWNER, NOW, P.model_copy(update=update))["medicines"] == []


def test_pending_is_account_scoped_and_manual_application_does_not_estimate(db):
    energy.save(db, OWNER, NOW, 35, 135, [DAY])
    dose(db, owner=OTHER, outcome="pending")
    assert energy.read(db, OWNER, NOW, P)["available"] == 35
    dose(db, outcome="pending")
    assert energy.read(db, OWNER, NOW, P) == EMPTY
    energy.save(db, OWNER, NOW, 95, 135, [DAY])
    db.execute("UPDATE actions SET outcome='manual_applied' WHERE owner=?", (OWNER,))
    assert energy.read(db, OWNER, NOW, P) == EMPTY


def test_no_cross_reset_or_future_readings(db):
    before = datetime(2026, 11, 7, 19, 59, tzinfo=UTC)
    energy.save(db, OWNER, before, 35, 135, [DAY])
    assert energy.read(db, OWNER, before - timedelta(seconds=1), P) == EMPTY
    dose(db, at=before)
    reset = before + timedelta(minutes=1)
    assert energy.read(db, OWNER, reset, P) == EMPTY
    energy.save(db, OWNER, reset, 40, 135)
    assert energy.read(db, OWNER, reset, P)["medicines"] == []


def test_unrelated_purchase_is_not_a_sanity_reading_and_bad_dose_is_rejected(db):
    energy.save(db, OWNER, NOW, 35, 135, [DAY])
    receipt(db, "growth_special", {"action": "redeem", "before": 99}, {"after": 88})
    assert energy.read(db, OWNER, NOW, P)["available"] == 35
    dose(db, after=100)
    assert energy.read(db, OWNER, NOW, P) == EMPTY

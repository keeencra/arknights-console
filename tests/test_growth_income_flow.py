"""A synthetic linked trade under the real growth timer, warehouse scanner and journal."""

from datetime import timedelta
from pathlib import Path

import pytest
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_live_autopilot as live
import test_material_daily as mat
import test_training_daily as tr

from core.automation import base_policy, income_live, rotation
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.planners.daily_budget import local
from core.planners.monthly_card import game_date
from core.services import base_income

PRODUCT = "龙门商法"
ROOM = {"room": "贸易站1", "station": 1, "product": PRODUCT}
ORDER = {
    "kind": "orders",
    "station": 1,
    "product": PRODUCT,
    "quantity": 1,
    "gold": 2,
    "income": 1000,
}
BINDING = "test-bound-trade"


def stock(money, gold):
    return [
        mat.warehouse(),
        resources.tab({"近卫芯片": 4, "固源岩": 4, "装置": 3, "赤金": gold}),
        resources.tab({"龙门币": money}),
        tr.home(),
    ]


def bill(order):
    return {
        "income_job": order,
        "kind": "orders",
        "period": base_policy.period(),
        "game_day": game_date(),
        "templates": BINDING,
        "trade_checked": True,
        "money": 1_019_000,
        "gold_stock": 8,
        "gold": order["gold"],
        "income": order["income"],
    }


@pytest.fixture
def linked_room(tmp_path, monkeypatch):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    cfg = resources.setup(
        tmp_path,
        **linked.LINK,
        growth_income=True,
        base_collect=True,
        deliver_orders=True,
        growth_gold_reserve=5,
        growth_production_limit=0,
    )
    monkeypatch.setattr(income_live, "binding", lambda *_: BINDING)
    monkeypatch.setattr(base_income, "layout", lambda *_: [dict(ROOM)])
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: {})
    return cfg, device, Ledger(Path(cfg.data_dir))


def test_direct_claim_even_with_exact_room_and_balances_needs_active_job(linked_room):
    cfg, device, ledger = linked_room
    with pytest.raises(SafetyViolationError):
        ledger.claim(cfg.accounts[0], "base_collect", PRODUCT, bill(dict(ORDER)))
    assert not ledger.pending() and not device.taps


def test_running_trade_rechecks_quote_without_prepaying_the_budget(tmp_path, monkeypatch, linked_room):
    cfg, device, ledger = linked_room

    def inspect(s, station, product):
        return {
            "station": station, "product": product, "ready": 0, "queue": 0, "idle": False,
            "remaining": 900, "efficiency": 20.0, "gold": 0, "income": 0,
            "gold_stock": 8, "money": 1_019_000, "drones": 70, "capacity": 200, "boost_seconds": 150,
        }

    monkeypatch.setattr(income_live, "inspect", inspect)
    monkeypatch.setattr(income_live, "apply", lambda *_: pytest.fail("no trade price"))
    device.frames = [tr.home(), *stock(1_019_000, 8)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert local(result["growth_wait"]["next_at"]) == local(rotation.utc_now()) + timedelta(minutes=15)
        assert ledger.material_scan(cfg.accounts[0])["counts"]["龙门币"] == 1_019_000
        assert not ledger.review(cfg.accounts[0])["receipts"]


@pytest.mark.parametrize("change", ["none", "gold", "income", "full"])
def test_linked_order_rechecks_stock_and_stops_without_ce(
    tmp_path,
    monkeypatch,
    linked_room,
    change,
):
    cfg, device, ledger = linked_room
    account = cfg.accounts[0]
    checks, submissions = [], []

    def reading(done):
        return {
            "station": 1,
            "product": PRODUCT,
            "ready": 0 if done else 1,
            "queue": 0,
            "idle": False,
            "remaining": 7200 if done else 0,
            "efficiency": 20.0,
            "gold": 0 if done else 2,
            "income": 0 if done else 1000,
            "gold_stock": 6 if done else 8,
            "money": 1_020_000 if done else 1_019_000,
            "drones": 70,
            "capacity": 200,
            "boost_seconds": 150,
        }

    def inspect(s, station, product):
        assert (station, product) == (1, PRODUCT)
        checks.append((station, product))
        s.income_observed = reading(bool(s.verified_count))
        return s.income_observed

    def apply(s, job):
        assert job == ORDER and checks and not submissions
        submissions.append(dict(job))
        # Each modified bill is independently affordable and internally consistent.
        # The claim must still reject any difference from the specific approved order.
        proposed = {**job}
        if change in ("gold", "income"):
            proposed[change] += 1
        previous = s.step, s.daily_digest, s.base_period
        try:
            s.step, s.daily_digest, s.base_period = "base_collect", BINDING, base_policy.period()
            # Keep LiveSession's real ledger.claim, ledger.close and per-run counters.
            s.begin(PRODUCT, bill(proposed))
            s.verified(
                {
                    "kind": "orders",
                    "product": PRODUCT,
                    "station": 1,
                    "home": True,
                    "income": proposed["income"],
                    "gold_after": 8 - proposed["gold"],
                    "after": 1_019_000 + proposed["income"],
                }
            )
            s.income_observed = reading(True)
            return True
        finally:
            s.step, s.daily_digest, s.base_period = previous

    monkeypatch.setattr(income_live, "inspect", inspect)
    monkeypatch.setattr(income_live, "apply", apply)
    device.frames = [tr.home(), *stock(1_020_000 if change == "full" else 1_019_000, 8)]
    if change == "none":
        device.frames.extend(stock(1_020_000, 6))
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps and not checks
        result = linked.tick(client, timer)
        assert not result["pending"] and not ledger.pending(), result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert len(device.taps) == len(device.frames) - 1, result["results"]
        assert result["results"][0]["verified_count"] == int(change == "none")
        receipts = ledger.review(account)["receipts"]
        assert ledger.daily_usage(account, game_date())["combat"]["spent"] == 0
        if change in ("gold", "income"):
            assert submissions == [ORDER] and not receipts
            assert result["state"] == "not_executed", result["results"]
            return
        assert result["state"] == "completed", result["results"]
        scan = ledger.material_scan(account)
        assert scan["counts"]["龙门币"] == 1_020_000
        if change == "full":
            assert not submissions and not receipts and scan["counts"]["赤金"] == 8
        else:
            assert submissions == [ORDER] and scan["counts"]["赤金"] == 6
            (receipt,) = receipts
            assert receipt["facts"]["income_job"] == ORDER
            assert receipt["evidence"]["gold_after"] == 6 and receipt["evidence"]["income"] == 1000

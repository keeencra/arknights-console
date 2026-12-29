"""Exercise the timer, one-use scan and journal together using a synthetic drone panel."""

from datetime import timedelta
from pathlib import Path

import pytest
import test_growth_production_flow as production
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_live_autopilot as live
import test_training_daily as tr

from core.automation import base_policy, income_live
from core.automation.ledger import Ledger
from core.planners.daily_budget import local
from core.planners.monthly_card import game_date
from core.services import base_income


@pytest.mark.parametrize("changed", [False, True])
def test_linked_acceleration_revalidates_time_before_spending(tmp_path, monkeypatch, changed):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    goal = resources.LEVEL | {"deadline": (local(clock.instant) + timedelta(hours=1)).isoformat()[:16]}
    cfg = resources.setup(
        tmp_path, op=tr.OP | {"level": 69}, goal=goal, reserve=2000,
        **linked.LINK, growth_income=True, base_collect=True,
        base_drone=True, drone_product="作战记录", drone_limit=8, drone_reserve=30,
    )
    cfg.safety.allow_spend_currency = True
    account, ledger = cfg.accounts[0], Ledger(Path(cfg.data_dir))
    monkeypatch.setattr(income_live, "binding", lambda *_: "bound-record")
    monkeypatch.setattr(base_income, "layout", lambda *_: [dict(production.ROOM)])
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: {})

    def inspect(s, station, product):
        return {"product": product, "station": station, "ready": 0, "queue": 1, "idle": False,
                "remaining": 3000 if s.verified_count else 3600, "efficiency": 50, "boost_seconds": 120,
                "drones": 45 if s.verified_count else 50, "capacity": 200, "refill_off": True}

    def submit(s, job):
        assert job["quantity"] == 5 and job["kind"] == "accelerate"
        previous = s.step, s.daily_digest, s.base_period
        try:
            s.step, s.daily_digest, s.base_period = "base_drone", "bound-record", base_policy.period()
            s.begin("作战记录", {"kind": "accelerate", "period": base_policy.period(), "game_day": game_date(),
                               "templates": "bound-record", "income_job": job, "before": 50, "cost": 5,
                               "remaining": 3000 if changed else 3599, "boost_seconds": 120})
            s.verified({"confirmed": True, "home": True, "kind": "accelerate", "product": job["product"],
                        "station": 1, "cost": 5, "before": 50, "after": 45})
            return True
        finally:
            s.step, s.daily_digest, s.base_period = previous

    monkeypatch.setattr(income_live, "inspect", inspect)
    monkeypatch.setattr(income_live, "apply", submit)
    device.frames = [tr.home(), *production.stock(9)]
    if not changed:
        device.frames.extend(production.stock(9))
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert not ledger.pending()
        assert ledger.daily_usage(account, game_date())["base"]["drones"] == (0 if changed else 5), result["results"]
        if changed:
            assert result["state"] == "not_executed" and not timer.grant, result["results"]
        else:
            assert result["state"] == "completed", result["results"]
            assert local(result["growth_wait"]["next_at"]) == local(clock.instant) + timedelta(minutes=50)

"""Observed gains may change a top-up route, never its wallet or permissions."""

import pytest
import test_growth_currency as coins
import test_growth_resources as res
import test_growth_special as spec
import test_penguin_plan as plan

from core.automation import growth_currency as currency


def test_auto_event_feedback_reprices_whole_runs_and_stops_at_one_pack():
    p = res.account(**plan.CFG).autopilot.daily
    _, job, _ = plan.run([res.step({"30013": 1})], [plan.stage("1-7", 10, 固源岩组=0.25)],
                         offers={"固源岩组": plan.offer("固源岩组", price=29)})
    quote = {"price": 29, "balance": 0, "pack": 1, "stock": 3, "expiry": job["activity"]["shop_end"]}
    gap = currency.gap(job, quote)
    assert job["economy"]["alternative"] == 40
    assert currency.select(p, spec.ZERO, "event", gap, job=job, quote=quote)["stage"] == "AA-3"

    # Two AA-2 replays now cover the same pack for 24 sanity instead of 30.
    job["observed_gains"] = {"AA-2": {"gain": 15.25, "expiry": ""}}
    assert currency.select(p, spec.ZERO, "event", gap, job=job, quote=quote)["stage"] == "AA-2"
    assert job["activity"]["stages"][0]["gain"] == 12
    for usage in ({"growth_left": 1}, {"event_runs": 2}):
        assert currency.select(p, spec.ZERO | usage, "event", gap, job=job, quote=quote) is None
    assert currency.select(p, spec.ZERO, "event", gap, before=11, job=job, quote=quote) is None
    paid = quote | {"balance": 29}
    assert currency.select(p, spec.ZERO, "event", currency.gap(job, paid), job=job, quote=paid) is None


@pytest.mark.parametrize(("expiry", "expected"), [
    ("2030-04-01T04:00:00+08:00", "AB-4"),
    ("2030-04-01T04:01:00+08:00", "AB-5"),
    (None, "AB-5"),
])
def test_manual_event_feedback_requires_the_same_shop_expiry(expiry, expected):
    options = plan.CFG | spec.EVENT | {
        "growth_activity": False, "growth_event_price": 14,
        "growth_event_stages": [coins.ROUTE, {"stage": "AB-5", "cost": 15, "gain": 15}],
    }
    p = res.account(**options).autopilot.daily
    job = {"kind": "event", "event": p.growth_event_name, "shop": p.growth_shop_name, "name": "数据增补条",
           "observed_gains": {"AB-4": {"gain": 14, "expiry": "2030-04-01T04:00:00+08:00"}}}
    quote = {"expiry": expiry, "price": 14, "balance": 0, "pack": 1, "stock": 1} if expiry else None
    assert currency.select(p, spec.ZERO, "event", 14, job=job, quote=quote)["stage"] == expected


def test_red_feedback_respects_opt_in_authorized_stages_reserve_and_daily_caps():
    p = res.account(**plan.CFG, **spec.RED, **coins.RED, sanity_reserve=5).autopilot.daily
    quote = coins.QUOTE | {"balance": 79}
    job = {"kind": "red", "name": "芯片助剂", "reserve": 0, "event": "", "shop": "",
           "observed_gains": {"AP-1": {"gain": 6, "expiry": ""}, "AP-2": {"gain": 20, "expiry": ""}}}
    gap = currency.gap(job, quote)
    disabled = p.model_copy(update={"growth_penguin": False})
    assert currency.select(disabled, spec.ZERO, "red", gap, job=job, quote=quote)["stage"] == "AP-5"
    assert currency.select(p, spec.ZERO, "red", gap, job=job, quote=quote)["stage"] == "AP-1"
    assert currency.select(p, {"growth_left": 1}, "red", gap, job=job, quote=quote)["stage"] == "AP-5"
    assert currency.select(p, {"red_runs": 2}, "red", gap, job=job, quote=quote) is None
    assert currency.select(p, spec.ZERO, "red", gap, before=14, job=job, quote=quote) is None

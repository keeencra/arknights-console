"""Complete synthetic shop -> single stage -> shop -> depot -> cultivation loops."""

from pathlib import Path

import pytest
import test_growth_currency_battle as battle
import test_growth_currency_shop as quote
import test_growth_factory as factory
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_operator_daily as op
import test_rotation as rot
import test_sanity_daily as combat

from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

RED = {"growth_red_stages": ["AP-1", "AP-5"], "growth_red_runs": 3, "growth_red_reserve": 10}
EVENT = {"growth_event_stages": [{"stage": "AB-4", "cost": 12, "gain": 12}],
         "growth_event_runs": 3, "growth_event_reserve": 3}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


def red_setup(tmp_path, **changes):
    return flow.setup(tmp_path, **(RED | changes))


def red_replay(before=80, stage="AP-5", cost=30, balance=100):
    return [*battle.course("red", stage, cost, before), shop.home(),
            *quote.red_quote(amount=balance), *flow.stock()]


@pytest.mark.parametrize("mode", ["rotation", "daily", "batch"])
def test_actual_red_balance_then_make_and_promote(tmp_path, device, mode):
    cfg = red_setup(tmp_path)
    device.frames = [
        shop.home(), *flow.stock(), *quote.red_quote(amount=76),
        *red_replay(balance=96), *red_replay(50, "AP-1", 10, 100),
        *shop.red_route(before=100), *flow.stock(catalysts=1),
        *factory.route(station=2, product=2, packs=2), *flow.stock(3, 0), *flow.stock(3, None),
        *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert "AP-5" in str(plan["actions"][0]["targets"]) and not device.taps
        assert plan["actions"][0]["spends_currency"] and plan["actions"][0]["uses_resources"]
        if mode == "daily":
            run = combat.submit(client, client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"])
        elif mode == "batch":
            run = flow.batch.execute(client, flow.batch.options(client), spend=True)
        else:
            run = mat.execute(client, plan)
        assert run["state"] == "completed" and not run["pending"], run["results"]
        assert [r["verified_count"] for r in run["results"]] == [4, 1]
        assert device.taps.count((1100, 515)) == 2 and device.taps.count((920, 580)) == 1
        review = client.get("/api/accounts/fixture/briefing").json()
        usage = review["daily"]["usage"]
        assert usage["special"] == {"red_runs": 2, "factory": 1, "red": 90, "event": 0}
        assert usage["combat"]["spent"] == 40 and usage["combat"]["material_farm"] == 0
        farms = [r for r in review["review"]["receipts"] if r["facts"].get("action") == "farm"]
        assert [r["facts"]["stage"] for r in farms] == ["AP-1", "AP-5"]
        assert [r["evidence"]["gain"] for r in farms] == [4, 20]
        assert farms[0]["facts"]["job"]["name"] == "芯片助剂"
        assert farms[0]["facts"]["quote"]["balance"] == 96 and farms[0]["evidence"]["balance"] == 100
        assert not rot.preview(client)["executable_actions"]


def event_setup(tmp_path):
    cfg = flow.module_setup(tmp_path, 1)
    a = cfg.accounts[0]
    a.autopilot.daily = DailyPolicy(**(a.autopilot.daily.model_dump() | EVENT))
    return cfg


def event_stock(units=18):
    return flow.warehouse({"三水锰矿": 100, "模组数据块": 98, "数据增补条": units}, 220000)


def test_live_pack_and_reserve_then_module_upgrade(tmp_path, device):
    cfg = event_setup(tmp_path)
    device.frames = [
        shop.home(), *event_stock(), *quote.event_quote(amount=5, units=2),
        *battle.course("event", "AB-4", 12), shop.home(), *quote.event_quote(amount=15, units=2),
        *event_stock(), *shop.event_route(before=15, units=2), *event_stock(20), *event_stock(20),
        *flow.replace(mod.advance(1), {"数据增补条100/20": "数据增补条20/20", "数据增补条80": "数据增补条0"}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        run = mat.execute(client)
        assert not run["pending"] and run["state"] == "completed", run["results"]
        assert [r["verified_count"] for r in run["results"]] == [2, 1]
        assert device.taps.count((1100, 515)) == 1 and not rot.preview(client)["executable_actions"]
        report = client.get("/api/accounts/fixture/briefing").json()
        usage = report["daily"]["usage"]
        assert usage["special"] == {"red": 0, "event": 5, "event_runs": 1, "factory": 0}
        assert usage["combat"]["spent"] == 12 and usage["module_steps"] == 1
        facts = next(r["facts"] for r in report["review"]["receipts"] if r["target"] == "AB-4")
        assert facts["gap"] == 3 and facts["job"]["event"] == "远航活动"


@pytest.mark.parametrize("issue", ["no_gain", "lower", "price", "stock", "pack", "expiry"])
def test_unconfirmed_battle_leaves_claim_pending_and_never_replays(tmp_path, device, issue):
    cfg = event_setup(tmp_path)
    second = {"amount": 12, "units": 2} | {
        "no_gain": {"amount": 1}, "lower": {"amount": 0}, "price": {"price": 6},
        "stock": {"remaining": 2}, "pack": {"units": 1}, "expiry": {"end": "2099/11/30 23:59"},
    }[issue]
    device.frames = [
        shop.home(), *event_stock(), *quote.event_quote(amount=1, units=2),
        *battle.course("event", "AB-4", 12), shop.home(), *quote.event_quote(**second),
    ]
    with live.client_for(tmp_path, cfg) as client:
        run = mat.execute(client)
        assert run["pending"] and not rot.preview(client)["executable_actions"], run["results"]
        assert device.taps.count((1100, 515)) == 1 and (920, 580) not in device.taps
        ledger = Ledger(Path(cfg.data_dir))
        assert ledger.material_scan(cfg.accounts[0])["used"]
        assert not ledger.daily_usage(cfg.accounts[0], game_date())["special"].get("event_runs")


@pytest.mark.parametrize("case", [
    "enough", "no_deficit", "reserve", "daily_limit", "batch_limit", "reselect", "overshoot",
])
def test_does_not_grind_past_balance_or_limit(tmp_path, device, case):
    cfg = red_setup(tmp_path, growth_auto_train=False, operator_training=False, training_actions=[],
                    growth_red_runs=1 if case in ("reselect", "daily_limit") else 3,
                    sanity_reserve=10)
    if case == "batch_limit":
        cfg.safety.max_actions_per_run = 1
    expected, spent, made = 0, 0, 0
    device.frames = [shop.home(), *flow.stock()]
    if case == "no_deficit":
        device.frames = [shop.home(), *flow.stock(3, None)]
    elif case == "enough":
        device.frames += quote.red_quote(amount=100)
    elif case in ("reserve", "reselect"):
        sanity = 19 if case == "reserve" else 22
        device.frames += [
            *quote.red_quote(amount=79), *battle.course(sanity=sanity)[:2], combat.menu(), shop.home(),
        ]
        if case == "reselect":
            device.frames += red_replay(sanity, "AP-1", 10, 85)
            expected, spent = 1, 10
    else:
        start = 79 if case in ("batch_limit", "overshoot") else 60
        device.frames += [*quote.red_quote(amount=start), *red_replay(balance=start + 22)]
        expected, spent = 1, 30
    if case in ("enough", "overshoot"):
        made = 1
        device.frames += [
            *shop.red_route(before=100 + int(case == "overshoot")), *flow.stock(catalysts=1),
            *factory.route(station=2, product=2, packs=2), *flow.stock(3, 0),
        ]
    with live.client_for(tmp_path, cfg) as client:
        result = mat.execute(client)
        assert not result["pending"] and result["state"] == "completed", result["results"]
        assert len(device.frames) == len(device.taps) + 1
        assert device.taps.count((1100, 515)) == expected and device.taps.count((920, 580)) == made
        usage = Ledger(Path(cfg.data_dir)).daily_usage(cfg.accounts[0], game_date())
        assert usage["combat"]["spent"] == spent and usage["special"]["red"] == made * 90
        assert usage["special"].get("red_runs", 0) == expected


@pytest.mark.parametrize("field", ["pack", "sold", "price", "limit"])
def test_unbuyable_offer_never_spends_sanity(tmp_path, device, field):
    cfg = event_setup(tmp_path)
    if field == "limit":
        cfg.accounts[0].autopilot.daily.growth_event_limit = 4
    card = {"units": 2} | {"pack": {"units": 3}, "sold": {"remaining": 0},
                           "price": {"price": 11}, "limit": {}}[field]
    device.frames = [shop.home(), *event_stock(), *quote.event_quote(**card)[:2]]
    with live.client_for(tmp_path, cfg) as client:
        run = mat.execute(client)
        assert not run["pending"] and run["results"][0]["verified_count"] == 0
        assert (1100, 515) not in device.taps and (920, 580) not in device.taps
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]

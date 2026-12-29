"""Exercise linked cultivation from a synthetic public notice and scripted screens only."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_battles as screens
import test_growth_currency_battle as battle
import test_growth_currency_daily as coins
import test_growth_currency_shop as quote
import test_growth_daily as budget
import test_growth_resources_daily as resources
import test_growth_sanity as sanity
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_module_daily as mod
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from server.openings import NoticeSync


@pytest.fixture
def device(tmp_path, monkeypatch):
    return mat.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(NoticeSync, "configure", lambda self: None)
    virtual = sanity.clock.__wrapped__(monkeypatch)
    # Keep the synthetic event and its shop's displayed expiry on the same timeline.
    virtual.instant = datetime(2099, 12, 25, 5, tzinfo=UTC)
    return virtual


def notice(cfg, clock, case="active", *, offer=None):
    start = "2099-12-18T16:00:00+08:00"
    end = "2099-12-24T04:00:00+08:00" if case == "ended" else "2099-12-28T04:00:00+08:00"
    event = {
        "id": "12345", "name": "远航活动", "rerun": False, "start": start, "end": end,
        "shop_end": "2099-12-31T23:59:00+08:00", "shop": "远航商店", "currency": "远航币",
        "url": "https://ak.hypergryph.com/news/12345", "wiki": "远航活动",
        "stages": [{"stage": "AB-4", "zone": "浮港", "start": start, "end": end, "cost": 12, "gain": 12,
                    "drops": ["糖"] if case == "unrelated" else ["固源岩"]}],
        "offers": [offer or {"name": "数据增补条", "price": 5, "pack": 2, "stock": 3}],
    }
    checked = clock.instant - timedelta(hours=7) if case == "stale" else clock.instant
    Ledger(Path(cfg.data_dir)).save_activity_notice(checked, [event], "已核实")


def event_replay():
    route = battle.course("event", "AB-4", 12)
    route.insert(1, screens.frame("远航活动", ("浮港", 701, 390)))
    return [*route, shop.home()]


def module_setup(tmp_path, clock, case="active"):
    cfg = coins.event_setup(tmp_path)
    a = cfg.accounts[0]
    a.autopilot.daily = DailyPolicy(**(a.autopilot.daily.model_dump() | sanity.LINK | {
        "growth_activity": True, "material_farm": True, "growth_event_items": [],
        "growth_event_name": "", "growth_shop_name": "", "growth_event_stages": [],
        "growth_event_limit": 8, "growth_event_price": 6, "sanity_runs": 1,
    }))
    notice(cfg, clock, case)
    return cfg


def buy_then_upgrade(balance):
    return [
        *shop.event_route(before=balance, units=2), *coins.event_stock(20),
        *flow.replace(mod.advance(1), {"数据增补条100/20": "数据增补条20/20", "数据增补条80": "数据增补条0"}),
    ]


def test_discovered_stage_then_actual_balance_then_pack_then_module(tmp_path, clock, device):
    cfg = module_setup(tmp_path, clock)
    device.frames = [
        shop.home(), *coins.event_stock(), *quote.event_quote(amount=5, units=2),
        *event_replay(), *quote.event_quote(amount=15, units=2),
        *coins.event_stock(), *quote.event_quote(amount=15, units=2), *buy_then_upgrade(15),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 3
        assert device.taps.count((1100, 515)) == device.taps.count((1030, 612)) == 1
        assert len(device.taps) == len(device.frames) - 1
        ledger = Ledger(Path(cfg.data_dir))
        usage = ledger.daily_usage(cfg.accounts[0], game_date(clock.instant), clock.instant)
        assert usage["special"]["event"] == 5 and usage["special"]["event_runs"] == 1
        assert usage["combat"]["spent"] == 12 and usage["combat"]["material_farm"] == 0
        assert usage["module_steps"] == 1
        farm = next(r for r in ledger.review(cfg.accounts[0])["receipts"] if r["target"] == "AB-4")
        assert farm["facts"]["gap"] == 3 and farm["evidence"]["gain"] == 10
        job = farm["facts"]["job"]
        assert (job["event"], job["shop"], job["name"]) == ("远航活动", "远航商店", "数据增补条")


@pytest.mark.parametrize("case", ["enough", "short", "sold_out"])
def test_shop_stays_open_after_battles_end_but_never_restarts_them(tmp_path, clock, device, case):
    cfg = module_setup(tmp_path, clock, "ended")
    # The pack costs 5, with a separate reserve of 3. Even 7 cannot fund it.
    enough = case == "enough"
    device.frames = [
        shop.home(), *coins.event_stock(),
        *quote.event_quote(amount=7 if case == "short" else 8, units=2, remaining=0 if case == "sold_out" else 3),
        *(buy_then_upgrade(8) if enough else coins.event_stock()),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == (2 if enough else 0)
        assert len(device.taps) == len(device.frames) - 1 and (1100, 515) not in device.taps
        ledger = Ledger(Path(cfg.data_dir))
        usage = ledger.daily_usage(cfg.accounts[0], game_date(clock.instant), clock.instant)
        assert not usage["combat"]["spent"] and not usage["special"].get("event_runs")
        assert usage["special"]["event"] == (5 if enough else 0)
        assert usage["module_steps"] == int(enough)
        if not enough:
            assert not ledger.review(cfg.accounts[0])["receipts"]
            assert ledger.material_scan(cfg.accounts[0])["counts"]["数据增补条"] == 18


@pytest.mark.parametrize("change", [{"price": 6}, {"units": 1}, {"end": "2099/12/30 23:59"}])
def test_changed_card_blocks_before_spending_or_farming(tmp_path, clock, device, change):
    cfg = module_setup(tmp_path, clock)
    # The changed price and pack would still fit the daily policy in isolation.
    card = {"amount": 5, "units": 2} | change
    device.frames = [shop.home(), *coins.event_stock(), *quote.event_quote(**card)[:2]]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert not result["pending"] and not timer.grant and not result["growth_wait"]
        assert result["results"][0]["verified_count"] == 0 and "活动资料不符" in str(result["results"])
        assert len(device.taps) == len(device.frames) - 1
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]


def test_unverified_returns_do_not_allow_a_purchase_or_replay(tmp_path, clock, device):
    cfg = module_setup(tmp_path, clock)
    device.frames = [
        shop.home(), *coins.event_stock(), *quote.event_quote(amount=5, units=2),
        *event_replay(), *quote.event_quote(amount=5, units=2),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["pending"] and not timer.grant, result["results"]
        assert not client.post(sanity.URL).json()["plan"]["executable_actions"]
        assert device.taps.count((1100, 515)) == 1 and (920, 580) not in device.taps


@pytest.mark.parametrize("case", ["active", "ended", "unrelated", "stale"])
def test_only_discovered_relevant_open_drops_outrank_regular_stages(tmp_path, clock, device, case):
    cfg = mat.setup(
        tmp_path, **sanity.LINK, growth_activity=True, growth_resources=True, growth_special=True,
        material_mode="growth", material_goals=[], material_farm=True, material_stages=["1-7"], sanity_runs=1,
    )
    tr.export(cfg, op=resources.UNPROMOTED)
    tr.save(cfg, resources.PROMOTE, reserve=0, craft=False)
    notice(cfg, clock, case)
    active = case == "active"
    route = event_replay() if active else mat.run(80)
    stock = {"近卫芯片": 4, "固源岩": 3, "装置": 3}
    device.frames = [
        shop.home(), *flow.warehouse(stock), *route, *flow.warehouse(stock | {"固源岩": 4}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        assert len(device.taps) == len(device.frames) - 1
        ledger = Ledger(Path(cfg.data_dir))
        usage = ledger.daily_usage(cfg.accounts[0], game_date(clock.instant), clock.instant)
        assert usage["combat"]["material_farm"] == 1 and usage["combat"]["spent"] == (12 if active else 6)
        assert not usage["special"]["event"] and not usage["special"].get("event_runs")
        receipt, = ledger.review(cfg.accounts[0])["receipts"]
        assert receipt["target"] == ("AB-4" if active else "1-7")
        assert receipt["step"] == "material_farm" and receipt["outcome"] == "verified"


@pytest.mark.parametrize("funded", [True, False])
def test_t4_shop_or_regular_stage_and_stop_when_filled(tmp_path, clock, device, funded):
    cfg = budget.setup(tmp_path, module=None, **sanity.LINK, growth_activity=True, growth_resources=True,
                       growth_special=True, material_stages=["1-7"], growth_expand=False,
                       material_craft=False, growth_event_price=8, growth_event_limit=10)
    notice(cfg, clock, "ended", offer={"name": "糖聚块", "price": 5, "pack": 1, "stock": 3})
    before = {"糖聚块": 2, "RMA70-12": 3, "技巧概要·卷3": 10}
    route = shop.event_route("糖聚块", 5) if funded else [*flow.warehouse(before), *mat.run(80)]
    device.frames = [
        shop.home(), *flow.warehouse(before), *quote.event_quote(5 if funded else 4, name="糖聚块"),
        *route, *flow.warehouse(before | {"糖聚块": 3}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        receipt, = Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]
        assert receipt["target"] == ("糖聚块" if funded else "1-7")
        assert receipt["outcome"] == "verified" and len(device.taps) == len(device.frames) - 1

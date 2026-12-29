"""Synthetic screens for a single red certificate or activity token replay."""

from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_shop as shop
import test_growth_special as spec
import test_sanity_daily as combat

from core.automation import growth_currency_battle
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

TEMPLATES = {name: combat.SAMPLES[name].convert("L") for name in ("StageSanityCost", "StageResource")}
STAGES = {
    "red": {"stage": "AP-5", "cost": 30},
    "event": {"stage": "AB-4", "cost": 12, "gain": 12},
}


def course(kind="red", stage="AP-5", cost=30, sanity=80, event="远航活动"):
    """From the terminal to the home menu, excluding both UID-bound home frames."""
    entry = [combat.recent(sanity, stage)] if kind == "red" else [
        combat.terminal(sanity, f"《{event}》活动已开放"),
        battle.frame(event, (stage, 407, 320)),
    ]
    return [
        *entry,
        combat.detail(sanity, "已通关", stage=stage, cost=cost),
        *combat.course(sanity, stage, cost),
        combat.menu(),
    ]


def session(pages, **options):
    s = shop.Session([*pages, shop.home()])
    s.ledger = Mock()
    s.ledger.daily_usage.return_value = {"special": {}}
    s.step = "growth_special"
    s.daily_digest = "b" * 64
    # Explicitly keep the independent push-map policy on a different event.
    s.account.autopilot.event_name = "推图活动"
    s.account.autopilot.event_sections = {"normal": "其他活动普通区"}
    s.account.autopilot.allow_event_clear = False
    s.account.autopilot.daily = DailyPolicy(
        **spec.BASE, **spec.RED, **spec.EVENT, **options,
        growth_red_stages=["AP-5"], growth_red_runs=2,
        growth_event_stages=[STAGES["event"]], growth_event_runs=3,
    )
    return s


def submit(s, kind="red", **overrides):
    stage = STAGES[kind]
    order = shop.job() if kind == "red" else shop.job(kind, "数据增补条")
    facts = {
        "action": "farm", "job": order, "scan": "a" * 32, "templates": s.daily_digest,
        "game_day": game_date(), "stage": stage["stage"], "cost": stage["cost"],
        "method": "auto_deploy", "quantity": 1, "difficulty": "normal", "gap": order["price_limit"] + 10,
        "quote": {"balance": 0, "price": order["price_limit"], "pack": 1,
                  "stock": 0 if kind == "red" else 2,
                  "expiry": "" if kind == "red" else "2099-12-15T04:00:00+08:00"},
    } | overrides
    return growth_currency_battle.run(s, TEMPLATES, facts["stage"], facts)


@pytest.mark.parametrize("kind", ["red", "event"])
def test_one_pending_claim_only_until_shop_balance_is_verified(kind):
    stage, cost = STAGES[kind]["stage"], STAGES[kind]["cost"]
    s = session(course(kind, stage, cost), sanity_reserve=80 - cost)
    assert submit(s, kind) == {"stage": stage, "stars": 3, "after": 80 - cost}
    assert len(s.payments) == 1 and s.pending
    assert s.payments[0][0] == stage and s.payments[0][1]["before"] == 80
    assert s.taps.count((1100, 515)) == 1 and s.capture() is s.frames[-1]
    s.verified.assert_not_called()


def test_red_certificate_navigation_without_recent_stage():
    s = session([
        combat.mark(combat.terminal(80), "StageResource", 447, 621),
        battle.frame(("粉碎防御", 410, 260)),
        battle.frame(("AP-5", 410, 350)),
        combat.detail(80, cost=30, stage="AP-5"),
        *combat.course(80, "AP-5", 30),
        combat.menu(),
    ])
    assert submit(s)["after"] == 50
    assert (410, 260) in s.taps and s.pending


@pytest.mark.parametrize("sanity", [0, 29, 80])
def test_sanity_reserve_returns_to_home_before_forming_a_squad(sanity):
    s = session([*course(sanity=sanity)[:2], combat.menu()], sanity_reserve=51)
    assert submit(s) == sanity
    assert not s.payments and s.capture() is s.frames[-1] and (1150, 650) not in s.taps


@pytest.mark.parametrize("changes", [
    {"stage": "AP-4"}, {"cost": 29}, {"cost": True}, {"scan": ""},
    {"gap": 0}, {"difficulty": "challenge"}, {"quantity": 2}, {"method": "copilot"},
    {"action": "exchange"}, {"game_day": "2000-01-01"}, {"templates": "other"},
    {"job": shop.job("event", "数据增补条")}, {"job": shop.job(name="黄票")},
    {"job": shop.job("event", "数据增补条", event="其他活动"), "stage": "AB-4", "cost": 12},
    {"job": shop.job("event", "数据增补条", shop="别的商店"), "stage": "AB-4", "cost": 12},
])
def test_unapproved_or_changed_targets_never_open_terminal(changes):
    s = session([])
    with pytest.raises(ActionBlocked):
        submit(s, **changes)
    assert not s.taps


@pytest.mark.parametrize("page,index", [
    (combat.terminal(80, "推图活动"), 0),
    (battle.frame("远航活动复刻", "AB-4"), 1),
    (battle.frame("远航活动", "AB-4", "作战已结束"), 1),
    (combat.detail(80, stage="AB-4", cost=12), 2),
    (combat.detail(80, "首次掉落", "已通关", stage="AB-4", cost=12), 2),
    (combat.detail(80, "首通奖励未领取", stage="AB-4", cost=12), 2),
])
def test_wrong_activity_or_uncertain_first_clear_stops_before_claim(page, index):
    pages = course("event", "AB-4", 12)
    pages[index] = page
    s = session(pages)
    with pytest.raises(ActionBlocked):
        submit(s, "event")
    assert not s.payments and (1150, 650) not in s.taps


@pytest.mark.parametrize("page,index", [
    (combat.detail(80, "首次掉落", stage="AP-5", cost=30), 1),
    (combat.detail(80, "未开放", stage="AP-5", cost=30), 1),
    (combat.detail(80, "连续代理×2", stage="AP-5", cost=30), 1),
    (combat.detail(80, "购买理智", stage="AP-5", cost=30), 1),
    (combat.detail(80, "突袭条件", stage="AP-5", cost=30), 1),
    (combat.detail(80, stage="AP-5", cost=29), 1),
    (battle.frame("快捷编队", "开始行动"), 2),
    (battle.squad("AP-4"), 2),
    (battle.squad("AP-5", combat.ap(78)), 2),
])
def test_unsafe_proxy_or_bill_never_starts(page, index):
    pages = course()
    pages[index] = page
    s = session(pages)
    with pytest.raises(ActionBlocked):
        submit(s)
    assert not s.payments and (1100, 515) not in s.taps


def test_stop_at_locked_squad_blocks_claim():
    s = session(course())
    s.finish_requested.side_effect = [False, True]
    with pytest.raises(ActionBlocked):
        submit(s)
    assert not s.payments and (1100, 515) not in s.taps


@pytest.mark.parametrize("page,index", [
    (battle.settled("AP-4"), 3), (battle.settled("AP-5", 2), 3),
    (battle.frame("代理指挥失误"), 3),
    (combat.detail(51, stage="AP-5", cost=30), 4),
    (battle.frame("首页"), 5),
    (battle.frame("终端", "首页", "主页"), 5),
])
def test_ambiguous_result_keeps_exactly_one_open_claim(page, index):
    pages = course()
    pages[index] = page
    s = session(pages)
    with pytest.raises(ActionBlocked):
        submit(s)
    assert len(s.payments) == 1 and s.pending and s.taps.count((1100, 515)) == 1
    s.verified.assert_not_called()

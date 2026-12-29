"""Read the cost of the next authorized pack without opening the payment dialog."""

import pytest
import test_battles as battle
import test_growth_shop as shop
import test_purchases as store

from core.automation import growth_shop
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.planners.monthly_card import game_date


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    yield from shop.isolated.__wrapped__(monkeypatch)


def red_quote(name="芯片助剂", amount=0, **kwargs):
    return [
        shop._scaled(store.procurement()), shop.red_page(name, amount, **kwargs),
        shop.menu(), shop.home(),
    ]


def event_quote(amount=0, **kwargs):
    return [
        battle.frame(("远航活动", 300, 120), ("远航商店", 700, 350)),
        shop.event_page(amount=amount, **kwargs), shop.menu(), shop.home(),
    ]


def session(route):
    s = shop.Session(route)
    s.account.autopilot.daily = DailyPolicy(
        material_mode="growth", growth_resources=True, growth_special=True,
        growth_red_items=["芯片助剂", "模组数据块"], growth_red_limit=500, growth_red_reserve=10,
        growth_event_items=["数据增补条", "数据增补仪"], growth_event_name="远航活动",
        growth_shop_name="远航商店", growth_event_limit=500, growth_event_price=5, growth_event_reserve=10,
    )
    return s


@pytest.mark.parametrize("name,amount,price,stock", [("芯片助剂", 0, 90, 0), ("模组数据块", 75, 120, 2)])
def test_low_red_balance_does_not_open_a_bill(name, amount, price, stock):
    route = red_quote(name, amount, remaining=2)
    route.insert(1, shop.red_page(name, amount, selected="yellow"))
    s = session(route)
    policy = s.account.autopilot.model_dump()
    assert growth_shop.quote(s, shop.job(name=name, gap=5, budget=price)) == {
        "balance": amount, "price": price, "pack": 1, "stock": stock, "expiry": "",
    }
    assert s.home() is s.frames[-1] and len(s.taps) == 5 and (147, 400) in s.taps
    assert (500, 267) not in s.taps and not s.pending and not s.payments
    assert s.remaining == 10 and s.account.autopilot.model_dump() == policy


@pytest.mark.parametrize("pending,amount", [(False, 0), (True, 25)])
def test_quoted_event_pack_can_verify_pending_battle_after_last_action(pending, amount):
    s = session(event_quote(amount, units=3, remaining=2))
    if pending:
        s.pending, s.remaining = True, 0
        s.finish_requested.return_value = True
    order = shop.job("event", "数据增补条", gap=8)
    assert growth_shop.quote(s, order) == {
        "balance": amount, "price": 5, "pack": 3, "stock": 2, "expiry": "2099-12-31T23:59:00+08:00",
    }
    assert s.home() is s.frames[-1] and len(s.taps) == 4 and (349, 250) not in s.taps
    assert s.pending is pending and not s.payments and not s.receipts and not s.shop_cleared


@pytest.mark.parametrize("issue", [
    "stop", "disabled", "source", "item", "budget", "reserve", "price_limit", "shop", "event",
    "excluded", "independent", "red_item", "red_budget", "red_reserve", "red_price", "bad_gap",
])
def test_no_unauthorized_quote_navigation(issue):
    s = session([])
    policy = s.account.autopilot
    order = shop.job() if issue.startswith("red_") else shop.job("event", "数据增补条")
    if issue == "stop":
        s.finish_requested.return_value = True
    elif issue == "disabled":
        policy.enabled = False
    elif issue == "source":
        policy.daily.growth_special = False
    elif issue == "excluded":
        policy.activity_shop_excluded = ["数据 增补条"]
    elif issue == "independent":
        policy.allow_activity_shop, policy.activity_shop_mode = True, "custom"
    else:
        order.update({
            "item": {"name": "模组数据块"}, "budget": {"budget": 501},
            "reserve": {"reserve": 0}, "price_limit": {"price_limit": 6},
            "shop": {"shop": "远航商店分店"}, "event": {"event": "远航活动复刻"},
            "red_item": {"name": "数据增补仪"}, "red_budget": {"budget": 501},
            "red_reserve": {"reserve": 0}, "red_price": {"price_limit": 100},
            "bad_gap": {"gap": True},
        }[issue])
    with pytest.raises(ActionBlocked):
        growth_shop.quote(s, order)
    assert not s.taps and not s.payments


@pytest.mark.parametrize("issue", [
    "missing_pack", "excess", "detached", "infinite", "sold", "no_budget", "price", "wrong_currency",
    "wrong_balance", "expired", "red_budget", "red_pack", "red_sold", "red_balance", "red_wrong_price",
])
def test_never_farm_for_ambiguous_or_unavailable_pack(issue):
    if issue.startswith("red_"):
        order = shop.job()
        route = red_quote()
        if issue == "red_budget":
            order["budget"] = 89
        elif issue == "red_pack":
            route[1].lines.extend(battle.frame(("×2", 500, 320)).lines)
        else:
            old, new = {
                "red_sold": ("剩余∞", "已售罄"), "red_balance": ("采购凭证0", "0"),
                "red_wrong_price": ("采购凭证90", "采购凭证91"),
            }[issue]
            next(row for row in route[1].lines if row["text"] == old)["text"] = new
    else:
        order = shop.job("event", "数据增补条")
        route = event_quote(**{
            "missing_pack": {"units": None}, "excess": {"units": 2},
            "infinite": {"remaining": "∞"}, "sold": {"remaining": 0},
            "price": {"price": 6}, "expired": {"end": "2000/01/01 00:00"},
        }.get(issue, {}))
        if issue == "no_budget":
            order["budget"] = 4
        if issue in ("detached", "wrong_currency", "wrong_balance"):
            extra = {
                "detached": ("×2", 400, 280), "wrong_currency": ("采购凭证", 350, 345),
                "wrong_balance": ("黄票", 1000, 45),
            }[issue]
            route[1].lines.extend(battle.frame(extra).lines)
    s = session(route)
    with pytest.raises(ActionBlocked):
        growth_shop.quote(s, order)
    assert len(s.taps) == 2 and not s.payments


@pytest.mark.parametrize("issue", ["menu", "home"])
def test_battle_stays_pending_if_return_home_unclear(issue):
    route = red_quote()
    route[-2 if issue == "menu" else -1] = battle.frame("未知页面")
    s = session(route)
    s.pending = True
    with pytest.raises(ActionBlocked):
        growth_shop.quote(s, shop.job())
    assert s.pending and not s.payments and not s.receipts


@pytest.mark.parametrize("change", [
    {"before": 99}, {"price": 4}, {"units": 2}, {"remaining": 1}, {"expiry": True}, {},
])
def test_reopen_and_recheck_before_exchange(change):
    order = shop.job("event", "数据增补条", gap=2)
    route = shop.event_route(**change) if "expiry" not in change else shop.event_route()
    if "expiry" in change:
        route[1] = shop.event_page(end="2098/12/31 23:59")
    s = session([*event_quote(100), *route])
    expected = growth_shop.quote(s, order)
    facts = {"job": order, "scan": "a" * 32, "templates": "b" * 64, "game_day": game_date()}
    if change:
        with pytest.raises(ActionBlocked, match="未兑换"):
            growth_shop.redeem(s, {}, order, facts, expected=expected)
        assert not s.payments and len(s.taps) == 6
    else:
        assert growth_shop.redeem(s, {}, order, facts, expected=expected) == 95
        assert len(s.payments) == 1 and s.pending and s.home() is s.frames[-1]

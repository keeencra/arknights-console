"""Synthetic one-pack growth purchases. No device, profile or external OCR."""

from unittest.mock import Mock

import pytest
import test_battles as battle
import test_operator_daily as op
import test_purchases as store

from core.automation import growth_shop
from core.automation.session import ActionBlocked, Frame
from core.planners.monthly_card import game_date


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    deny = Mock(side_effect=AssertionError("Unexpected external device or OCR operation"))
    monkeypatch.setattr("core.automation.shop_screen.run_windows_ocr", deny)
    monkeypatch.setattr("core.automation.session.create_emulator_adapter", deny)
    monkeypatch.setattr("subprocess.Popen", deny)
    yield
    deny.assert_not_called()


def home(event="远航活动"):
    frame = op.home()
    frame.lines.extend(battle.frame(("采购中心", 850, 390), (event, 1020, 220)).lines)
    return frame


def _scaled(frame, *, modal=False):
    if modal:
        # The quantity control has a white margin around its inner reading box.
        frame.image.paste("white", (1315, 610, 1441, 683))
        frame.image.paste("black", (1370, 630, 1384, 660))
    lines = []
    for row in frame.lines:
        x = round((row["x"] + row["w"] / 2) / 1.5)
        y = round((row["y"] + row["h"] / 2) / 1.5)
        lines.append({"text": row["text"], "x": x - 30, "y": y - 9, "w": 60, "h": 18})
    return Frame(frame.image.resize((1280, 720)), lines)


def red_page(name="芯片助剂", amount=500, *, remaining=4, selected="red"):
    page = store.frame(
        ("凭证交易所", 1240, 153), ("资质凭证区", 220, 290), ("高级凭证区", 220, 445),
        ("采购凭证区", 220, 600), (f"采购凭证{amount}", 1620, 55), (name, 750, 400),
        ("剩余∞" if name == "芯片助剂" else f"剩余{remaining}", 750, 510),
        ("采购凭证90" if name == "芯片助剂" else "采购凭证120", 750, 595),
    )
    y = {"green": 290, "yellow": 445, "red": 600}[selected]
    page.image.paste("white", (170, y - 48, 337, y + 48))
    return _scaled(page)


def red_bill(name="芯片助剂", amount=500, *, remaining=4):
    cost = 90 if name == "芯片助剂" else 120
    page = store.frame(
        (name, 495, 285), (f"采购凭证{amount}", 1620, 55),
        ("购买数量", 1380, 555), ("1", 1384, 654), ("最多", 1590, 644),
        ("商品内容", 1160, 483), (f"{name}×1", 1450, 483),
        (f"售价采购凭证{cost}", 1420, 331), (f"总计支付采购凭证{cost}", 1420, 777),
        ("剩余∞" if name == "芯片助剂" else f"剩余{remaining}", 1380, 715),
        ("购买物品", 1380, 870),
    )
    return _scaled(page, modal=True)


def menu():
    return battle.frame(("首页", 250, 200), ("终端", 550, 200))


def red_route(name="芯片助剂", before=500, *, remaining=4, after=None):
    if after is None:
        after = before - (90 if name == "芯片助剂" else 120)
    return [
        _scaled(store.procurement()),
        red_page(name, before, remaining=remaining),
        red_bill(name, before, remaining=remaining),
        red_page(name, after, remaining=remaining - 1),
        menu(), home(),
    ]


def event_page(name="数据增补条", amount=100, *, price=5, remaining=3, units=1,
               shop="远航商店", end="2099/12/31 23:59"):
    title = f"{name}×{units}" if units is not None else name
    return _scaled(store.frame(
        (shop, 450, 150), ("关闭时间：" + end, 800, 185), (str(amount), 1810, 55),
        (title, 523, 375), (f"剩余{remaining}", 537, 472), (str(price), 642, 536),
    ))


def event_bill(name="数据增补条", amount=100, *, price=5, units=1):
    title = f"{name}×{units}" if units is not None else name
    return _scaled(store.event_bill(title=title, amount=amount, total=price, price=price), modal=True)


def event_route(name="数据增补条", before=100, *, price=5, remaining=3, units=1,
                event="远航活动", shop="远航商店", after=None):
    if after is None:
        after = before - price
    return [
        battle.frame((event, 300, 120), (shop, 700, 350)),
        event_page(name, before, price=price, remaining=remaining, units=units, shop=shop),
        event_bill(name, before, price=price, units=units),
        event_page(name, after, price=price, remaining=remaining - 1, units=units, shop=shop),
        menu(), home(event),
    ]


class Session(store.ShopSession):
    def __init__(self, route):
        super().__init__(
            allow_activity_shop=False, activity_shop_mode="off", activity_shop_excluded=["芯片助剂"],
            allow_cert_redeem=False,
        )
        self.frames = [home(), *route]
        self.finish_requested = Mock(return_value=False)
        self.verified = Mock(side_effect=AssertionError("The warehouse must settle this claim"))

    def capture(self):
        return self.frames[len(self.taps)]

    def home(self):
        frame = self.capture()
        if "UID:" not in frame.text:
            raise ActionBlocked("首页 UID 异常")
        return frame

    def tap(self, page, x, y, wait):
        assert self.capture() is page
        if (x, y) in ((920, 580), (847, 580)):
            assert self.pending
        self.taps.append((x, y))

    def swipe(self, page, x1, y1, x2, y2, wait):
        assert not self.pending and self.capture() is page
        self.taps.append(("swipe", x1, y1))


def job(kind="red", name="芯片助剂", **overrides):
    red = kind == "red"
    return {
        "kind": kind, "name": name, "gap": 1, "product_before": 2,
        "price_limit": (90 if name == "芯片助剂" else 120) if red else 5,
        "reserve": 10, "budget": 500,
        "event": "" if red else "远航活动", "shop": "" if red else "远航商店",
    } | overrides


def run(s, order):
    facts = {"job": order, "scan": "a" * 32, "templates": "b" * 64, "game_day": game_date()}
    return growth_shop.redeem(s, {}, order, facts)


@pytest.mark.parametrize("name,cost,remaining", [("芯片助剂", 90, 0), ("模组数据块", 120, 4)])
def test_red_selection_and_single_payment_stay_pending(name, cost, remaining):
    route = red_route(name)
    route.insert(1, red_page(name, selected="green"))
    s = Session(route)
    order = job(name=name, budget=cost, reserve=500 - cost)
    assert run(s, order) == 500 - cost
    assert (147, 400) in s.taps and (1060, 429) not in s.taps
    assert s.taps.count((920, 580)) == 1 and s.pending and len(s.payments) == 1
    target, facts = s.payments[0]
    assert target == name and facts["job"] == order and "expiry" not in facts
    assert (facts["quantity"], facts["cost"], facts["remaining"], facts["before"]) == (
        1, cost, remaining, 500,
    )
    assert s.home() is s.frames[-1]


@pytest.mark.parametrize("name", ["芯片助剂", "模组数据块", "数据增补条", "数据增补仪"])
def test_finite_event_pack_respects_gap_and_does_not_change_clear_shop_policy(name):
    route = event_route(name, units=2)
    route.insert(3, battle.frame(("获得物品", 460, 170)))
    s = Session(route)
    if name == "芯片助剂":
        # Active exclusions take precedence even when independent store clearing is off.
        with pytest.raises(ActionBlocked, match="排除名单"):
            run(s, job("event", name, gap=2))
        assert not s.taps and not s.payments
        s.account.autopilot.activity_shop_excluded = []
    policy = s.account.autopilot.model_dump()
    assert run(s, job("event", name, gap=2)) == 95
    assert s.pending and len(s.payments) == 1 and not s.shop_cleared
    assert s.account.autopilot.model_dump() == policy
    facts = s.payments[0][1]
    assert facts["quantity"] == 2 and facts["remaining"] == 3 and facts["cost"] == 5
    assert facts["expiry"] == "2099-12-31T23:59:00+08:00"
    assert (1060, 429) not in s.taps and s.taps.count((847, 580)) == 1
    assert s.home() is s.frames[-1]


@pytest.mark.parametrize("order", [
    job(gap=0), job(gap=True), job(reserve=-1), job(price_limit=89), job(budget=0),
    job("yellow"), job("green"), job(name="数据增补仪"), job("event", "龙门币"),
    job("event", "芯片助剂", event=" "), job("event", "芯片助剂", shop=""),
])
def test_invalid_or_unrelated_job_never_opens_store(order):
    s = Session([])
    with pytest.raises(ActionBlocked):
        run(s, order)
    assert not s.taps and not s.payments


@pytest.mark.parametrize("name,changes", [
    ("芯片助剂", {"budget": 89}),
    ("模组数据块", {"reserve": 381}),
    ("模组数据块", {"price_limit": 121}),
])
def test_red_budget_reserve_and_fixed_price(name, changes):
    s = Session(red_route(name))
    with pytest.raises(ActionBlocked):
        run(s, job(name=name, **changes))
    assert not s.payments and (920, 580) not in s.taps


@pytest.mark.parametrize("index,old,new", [
    (1, "采购凭证500", "500"),
    (1, "采购凭证500", "采购凭证1.2万"),
    (1, "采购凭证90", "采购凭证91"),
    (1, "剩余∞", "已售罄"),
    (2, "采购凭证500", "采购凭证499"),
    (2, "售价采购凭证90", "售价资质凭证90"),
    (2, "总计支付采购凭证90", "总计支付高级凭证90"),
    (2, "总计支付采购凭证90", "总计支付90"),
    (2, "总计支付采购凭证90", "总计支付采购凭证91"),
    (2, "芯片助剂×1", "芯片助剂×2"),
    (2, "芯片助剂", "模组数据块"),
    (2, "1", "2"),
])
def test_red_ambiguous_or_wrong_modal_never_confirms(index, old, new):
    route = red_route()
    next(line for line in route[index].lines if line["text"] == old)["text"] = new
    s = Session(route)
    with pytest.raises(ActionBlocked):
        run(s, job())
    assert not s.payments and (920, 580) not in s.taps


@pytest.mark.parametrize("remaining", [0, 5, "∞", "未知"])
def test_module_block_needs_verified_finite_stock(remaining):
    route = red_route("模组数据块")
    route[1] = red_page("模组数据块", remaining=remaining)
    s = Session(route)
    with pytest.raises(ActionBlocked):
        run(s, job(name="模组数据块"))
    assert not s.payments


@pytest.mark.parametrize("issue", [
    "wrong_event", "wrong_shop", "expired", "infinite", "empty", "duplicate",
    "over_gap", "different_pack", "missing_pack", "price", "budget", "reserve", "other_currency", "stop",
])
def test_event_refuses_unverified_or_excessive_pack(issue):
    order = job("event", "数据增补条")
    route = event_route()
    if issue == "wrong_event":
        route[0].lines[0]["text"] = "远航活动复刻"
    elif issue == "wrong_shop":
        route[1] = event_page(shop="远航商店分店")
    elif issue == "expired":
        route[1] = event_page(end="2001/06/01 00:00")
    elif issue in ("infinite", "empty"):
        route[1] = event_page(remaining="∞" if issue == "infinite" else 0)
    elif issue == "duplicate":
        route[1].lines.extend(battle.frame(("数据增补条", 600, 250)).lines)
    elif issue == "over_gap":
        route = event_route(units=2)
    elif issue == "missing_pack":
        route = event_route(units=None)
    elif issue == "different_pack":
        order["gap"] = 5
        route[2] = event_bill(units=2)
    elif issue == "other_currency":
        route[2].lines.extend(battle.frame(("采购凭证", 663, 44)).lines)
    elif issue in ("price", "budget", "reserve"):
        order.update({"price": {"price_limit": 4}, "budget": {"budget": 4},
                      "reserve": {"reserve": 96}}[issue])
    s = Session(route)
    if issue == "stop":
        s.finish_requested.side_effect = [False, True]
    with pytest.raises(ActionBlocked):
        run(s, order)
    assert not s.payments and (847, 580) not in s.taps


@pytest.mark.parametrize("issue", ["no_debit", "extra_debit", "popup", "menu", "uid", "expiry"])
def test_after_submit_problems_keep_single_pending_claim(issue):
    order = job("event", "数据增补条")
    route = event_route()
    if issue == "no_debit":
        route[3] = event_page(amount=100)
    elif issue == "extra_debit":
        route[3] = event_page(amount=90)
    elif issue == "popup":
        route[3] = battle.frame("确认购买")
    elif issue == "menu":
        route[4] = battle.frame("未知页面")
    elif issue == "uid":
        route[5] = battle.frame("未核验首页")
    else:
        route[3] = event_page(amount=95, end="2098/06/01 00:00")
    s = Session(route)
    with pytest.raises(ActionBlocked):
        run(s, order)
    assert s.pending and len(s.payments) == 1 and s.taps.count((847, 580)) == 1
    with pytest.raises(ActionBlocked):
        run(s, order)
    assert len(s.payments) == 1 and not s.receipts


def test_red_debit_verified_in_same_selected_tab():
    route = red_route()
    route[3] = red_page(amount=410, selected="yellow")
    s = Session(route)
    with pytest.raises(ActionBlocked):
        run(s, job())
    assert s.pending and len(s.payments) == 1 and s.taps.count((920, 580)) == 1

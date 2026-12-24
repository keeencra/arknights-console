"""Synthetic shop screens. No ADB, system OCR, profile files, or external commands."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from PIL import Image

from core.automation.purchases import (
    _allowed_event,
    _allowed_green,
    activity_shop_redeem,
    cert_redeem,
)
from core.automation.session import ActionBlocked, Frame
from core.automation.shop_screen import YELLOW_PACKS, Page
from core.config import AccountConfig, AutopilotAccountPolicy, EmulatorConfig, EmulatorType


@pytest.fixture(autouse=True)
def no_external_access(monkeypatch):
    deny = Mock(side_effect=AssertionError("no real device, OCR or subprocess"))
    for target in (
        "core.automation.shop_screen.run_windows_ocr",
        "core.automation.session.create_emulator_adapter",
        "subprocess.Popen",
    ):
        monkeypatch.setattr(target, deny)
    yield
    deny.assert_not_called()


def frame(*rows) -> Frame:
    return Frame(
        Image.new("RGB", (1920, 1080)),
        [{"text": name, "x": x - 45, "y": y - 13, "w": 90, "h": 26} for name, x, y in rows],
    )


def account(**options):
    values = {
        "enabled": True,
        "allow_activity_shop": True,
        "activity_shop_name": "远航商店",
        "max_event_spend": 15,
        "event_name": "远航活动",
        "allow_cert_redeem": True,
        "max_green_spend": 60,
        "green_cert_reserve": 100,
        "yellow_cert_reserve": 180,
    }
    return AccountConfig(
        id="sample",
        name="Fixture",
        emulator=EmulatorConfig(type=EmulatorType.NONE),
        autopilot=AutopilotAccountPolicy(**(values | options)),
    )


class ShopSession:
    def __init__(self, *screens, remaining=10, **options):
        self.account = account(**options)
        self.screens = iter(screens)
        self.remaining = remaining
        self.payments = []
        self.receipts = []
        self.taps = []
        self.shop_cleared = False
        self.pending = False
        self.messages = []

    def check(self):
        pass

    def log(self, message):
        self.messages.append(message)

    def home(self):
        return frame(("采购中心", 1220, 680), ("远航活动", 1500, 330))

    def capture(self):
        return next(self.screens)

    def tap(self, page, x, y, wait):
        if (x, y) in ((1380, 870), (1270, 870)):
            assert self.pending
        self.taps.append((x, y))

    def swipe(self, page, x1, y1, x2, y2, wait):
        assert not self.pending

    def begin(self, target, facts):
        assert self.remaining and not self.pending
        self.remaining -= 1
        self.pending = True
        self.payments.append((target, facts))

    def verified(self, facts):
        assert self.pending
        self.pending = False
        self.receipts.append(facts)


def landing():
    return frame(("远航活动", 560, 105), ("远航商店", 1240, 670))


def event_page(amount=100, *, end="2099/12/31 23:59", shop="远航商店", cleared=False):
    rows = (
        [("全部售罄", 840, 235)]
        if cleared
        else [("D32钢", 523, 375), ("剩余3", 537, 472), ("5", 642, 536)]
    )
    return frame((shop, 450, 150), ("关闭时间：" + end, 800, 185), (str(amount), 1810, 55), *rows)


def quantity_field(page):
    page.image.paste("white", (1320, 614, 1436, 678))
    page.image.paste("black", (1370, 630, 1384, 660))
    return page


def event_bill(*, title="D32钢", total=5, qty=1, amount=100, price=5):
    page = frame(
        (title, 450, 270),
        (str(amount), 1810, 55),
        ("售价", 1210, 294),
        (str(price), 1470, 294),
        ("购买数量", 1390, 566),
        (str(qty), 1375, 644),
        ("最多", 1590, 644),
        ("总计支付", 1270, 870),
        (str(total), 1500, 870),
    )
    return quantity_field(page)


def test_event_order_uses_only_confirmed_modal_and_balance_and_checks_completion():
    s = ShopSession(
        landing(),
        event_page(),
        event_bill(),
        event_bill(qty=3, total=15),
        frame(("获得物品", 750, 175)),
        event_page(85, cleared=True),
        remaining=1,
    )
    activity_shop_redeem(s)
    assert not s.pending and s.shop_cleared
    assert [name for name, _ in s.payments] == ["D32钢"]
    assert s.payments[0][1]["cost"] == 15
    assert s.receipts[0]["after"] == 85
    assert s.taps == [(1500, 330), (1240, 670), (523, 375), (1590, 644), (1270, 870), (960, 995)]


def test_event_budget_limits_quantity_and_does_not_imply_full_clear():
    s = ShopSession(landing(), event_page(), event_bill(), event_page(95), max_event_spend=5)
    activity_shop_redeem(s)
    assert not s.pending and not s.shop_cleared
    assert s.receipts[0]["quantity"] == 1
    assert (1590, 644) not in s.taps


def test_event_rejects_conflicting_sold_out_banner_and_stock():
    page = event_page()
    page.lines.extend(frame(("全部售罄", 840, 235)).lines)
    s = ShopSession(landing(), page)
    with pytest.raises(ActionBlocked, match="库存冲突"):
        activity_shop_redeem(s)
    assert not s.shop_cleared and not s.payments


def test_event_recognizes_authorized_offer_only_on_next_page():
    page = event_page()
    page.lines[3]["text"] = "未知商品"
    s = ShopSession(landing(), page, event_page(), event_bill(), event_page(95), max_event_spend=5)
    activity_shop_redeem(s)
    assert len(s.receipts) == 1 and s.receipts[0]["item"] == "D32钢"


@pytest.mark.parametrize(
    "bad",
    [{"title": "高级凭证"}, {"amount": 90}, {"qty": 2}, {"total": 10}, {"total": 6, "price": 6}],
)
def test_modal_mismatch_never_authorizes_payment(bad):
    s = ShopSession(landing(), event_page(), event_bill(**bad))
    with pytest.raises(ActionBlocked):
        activity_shop_redeem(s)
    assert not s.payments and (1270, 870) not in s.taps


@pytest.mark.parametrize(
    "failure",
    ["missing_debit", "other_shop", "other_expiry", "premium_confirmation", "wrong_delta"],
)
def test_unexpected_result_keeps_pending_and_never_replays(failure):
    after = {
        "missing_debit": event_page(100),
        "other_shop": event_page(95, shop="另一商店"),
        "other_expiry": event_page(95, end="2098/12/30 23:59"),
        "wrong_delta": event_page(90),
        "premium_confirmation": frame(("使用至纯源石", 900, 540)),
    }[failure]
    s = ShopSession(landing(), event_page(), event_bill(), after, max_event_spend=5)
    with pytest.raises(ActionBlocked):
        activity_shop_redeem(s)
    assert s.pending and not s.receipts and not s.shop_cleared
    assert s.taps.count((1270, 870)) == len(s.payments) == 1


def test_refuse_expired_or_unidentified_event_and_zero_budget():
    for page in (event_page(end="2001/03/01 03:59"), event_page(shop="未知商店")):
        s = ShopSession(landing(), page)
        with pytest.raises(ActionBlocked):
            activity_shop_redeem(s)
        assert not s.payments
    s = ShopSession(max_event_spend=0)
    with pytest.raises(ActionBlocked):
        activity_shop_redeem(s)
    assert not s.taps


def test_policy_never_broadens_material_whitelist_or_green_tiers():
    p = account(activity_shop_t4t5_whitelist=["D32钢"], green_cert_mode="tier1").autopilot
    assert _allowed_event(p, "D32钢", False)
    assert not _allowed_event(p, "双极纳米片", False)
    assert not _allowed_event(p, "D32钢", True)
    assert not _allowed_event(p, "D32钢礼包", False)
    assert not _allowed_event(p, "龙门币", True)
    p.activity_shop_items = ["infinite_lmd"]
    assert _allowed_event(p, "龙门币", True)
    assert not _allowed_event(p, "龙门币", False)
    assert not _allowed_event(p, "D32钢", False)
    assert _allowed_green(p, "寻访凭证", 1)
    assert not _allowed_green(p, "寻访凭证", 2)
    assert not _allowed_green(p, "十连寻访凭证", 1)


def cert_strip(page, green, yellow):
    x = 910
    for color, amount in zip(((76, 98, 12), (98, 89, 9), (39, 71, 94)), (green, yellow, 0)):
        page.image.putpixel((x - 1, 65), color)
        page.lines.append(
            {"text": str(amount), "x": x + 17, "y": 45, "w": len(str(amount)) * 21, "h": 27}
        )
        x += 136 + round(21.1 * len(str(amount)))
    return page


def cert_page(*, green=160, yellow=438, tier=1, currency="green", name="寻访凭证"):
    page = frame(
        ("凭证交易所", 1240, 153),
        ("资质凭证区", 220, 290),
        ("高级凭证区", 220, 445),
        (name, 750, 400),
    )
    y = 290 if currency == "green" else 445
    page.image.paste("white", (170, y - 48, 337, y + 48))
    for n, cy in enumerate((354, 596, 838), start=1):
        page.image.paste(
            (0, 156, 226) if n == tier else (120, 120, 120), (392, cy - 100, 455, cy + 100)
        )
    return cert_strip(page, green, yellow)


def cert_bill(*, name="寻访凭证", green=160, yellow=438, units=1, price=60, kind="green"):
    page = frame(
        (name, 495, 285),
        ("购买数量", 1380, 555),
        ("1", 1384, 654),
        ("商品内容", 1160, 483),
        (f"{name}×{units}", 1450, 483),
        ("售价", 1210, 331),
        (str(price), 1460, 331),
        ("总计支付", 1210, 777),
        (str(price), 1460, 777),
        ("购买物品", 1380, 870),
    )
    color = (154, 203, 58) if kind == "green" else (215, 197, 39)
    for y in (325, 777):
        for x in (1354, 1460):
            page.image.paste(color, (x - 14, y - 14, x + 14, y + 14))
    page.image.paste(color, (1230, 839, 1525, 903))
    return cert_strip(quantity_field(page), green, yellow)


def procurement():
    return frame(("凭证交易所", 1240, 153))


def test_green_currency_obeys_budget_and_reserve():
    s = ShopSession(procurement(), cert_page(), cert_bill(), cert_page(green=100))
    cert_redeem(s)
    assert len(s.receipts) == 1 and s.receipts[0]["after"] == 100
    assert s.payments[0][1]["currency"] == "green"


def test_green_rejects_unexpected_ticket_pack_size():
    s = ShopSession(procurement(), cert_page(), cert_bill(units=2))
    with pytest.raises(ActionBlocked, match="包内数量"):
        cert_redeem(s)
    assert not s.payments


@pytest.mark.parametrize(
    "case", ["reserve", "budget", "currency", "unverified_qty", "invisible_qty", "button"]
)
def test_green_fails_closed_before_confirm(case):
    bill = cert_bill(kind="yellow" if case == "currency" else "green")
    if case == "button":
        bill.image.paste("black", (1230, 839, 1525, 903))
    if case == "unverified_qty":
        bill.lines[2]["text"] = "2/3"
    if case == "invisible_qty":
        bill.image.paste("black", (1320, 614, 1436, 678))
    s = ShopSession(
        procurement(),
        cert_page(),
        bill,
        green_cert_reserve=101 if case == "reserve" else 100,
        max_green_spend=59 if case == "budget" else 60,
    )
    with pytest.raises(ActionBlocked):
        cert_redeem(s)
    assert not s.payments and (1380, 870) not in s.taps


def test_yellow_requires_all_five_exact_tiers_and_38_pulls():
    amount = 438
    screens = [procurement(), cert_page(currency="yellow")]
    for tier, (name, units, cost) in enumerate(YELLOW_PACKS):
        screens.append(cert_bill(name=name, yellow=amount, units=units, price=cost, kind="yellow"))
        amount -= cost
        next_name = YELLOW_PACKS[tier + 1][0] if tier < 4 else "无更多商品"
        screens.append(cert_page(currency="yellow", yellow=amount, name=next_name))
    s = ShopSession(*screens, remaining=5, yellow_cert_mode="pulls_258", green_cert_mode="off")
    cert_redeem(s)
    assert [p["cost"] for _, p in s.payments] == [10, 18, 40, 70, 120]
    assert [p["tier"] for p in s.receipts] == [1, 2, 3, 4, 5]
    assert s.receipts[-1]["after"] == 180
    assert sum(f["per_pack"] * (1 if i < 3 else 10) for i, (_, f) in enumerate(s.payments)) == 38


def test_yellow_interrupted_after_first_purchase_stops_on_duplicate_tier():
    s = ShopSession(
        procurement(),
        cert_page(currency="yellow"),
        cert_bill(kind="yellow", price=10),
        cert_page(currency="yellow", yellow=428),
        cert_bill(kind="yellow", yellow=428, price=10),
        yellow_cert_mode="pulls_258",
        remaining=5,
    )
    with pytest.raises(ActionBlocked, match="第 2 档需核实"):
        cert_redeem(s)
    assert s.taps.count((1380, 870)) == len(s.receipts) == len(s.payments) == 1


@pytest.mark.parametrize("case", ["too_few_actions", "reserve", "wrong_tier", "wrong_units"])
def test_yellow_cannot_start_partial_or_out_of_sequence_purchase(case):
    s = ShopSession(
        procurement(),
        cert_page(currency="yellow"),
        cert_bill(
            kind="yellow",
            price=18 if case == "wrong_tier" else 10,
            units=2 if case == "wrong_units" else 1,
        ),
        yellow_cert_mode="pulls_258",
        yellow_cert_reserve=181 if case == "reserve" else 180,
        remaining=4 if case == "too_few_actions" else 5,
    )
    with pytest.raises(ActionBlocked):
        cert_redeem(s)
    assert not s.payments and not s.receipts


def test_shop_ui_converts_scaled_16_by_9_labels_to_physical_pixels():
    scaled = Frame(
        Image.new("RGB", (1280, 720)), [{"text": "终端", "x": 902, "y": 135, "w": 96, "h": 30}]
    )
    page = Page(scaled)
    assert page.pixel(page.at("终端")) == (950, 150)
    scaled.image = Image.new("RGB", (1280, 800))
    with pytest.raises(ActionBlocked):
        Page(scaled)

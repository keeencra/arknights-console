"""Friend visits, free credit and exact-list credit purchases. No overflow buying."""

from __future__ import annotations

import re
from dataclasses import dataclass

from PIL import ImageChops, ImageStat

from core.automation.daily_policy import DAILY, affordable, allowed_items
from core.automation.daily_screen import POPUPS, DailyScreen, Route
from core.automation.shop_screen import require


def _destination(page: DailyScreen):
    # Match both pictures and appearance: normalized correlation alone can match
    # the same white lettering on a grey disabled button.
    page.label({"访问下位", "访问下位好友"}, page.regions["VisitNext"])
    active, box = page.match("VisitNext")
    disabled, dark = page.match("VisitNextBlack")
    grey = ImageStat.Stat(page.rgb.crop(dark)).mean
    limited = any(
        ("已达上限" in word or "已达到上限" in word or "今日参与" in word)
        for word, _, _ in page.inside((890, 40, 1280, 205))
    )
    if disabled >= 0.82 and max(grey) - min(grey) < 32:
        page.point(dark)
        return None, limited
    r, g, b = ImageStat.Stat(page.rgb.crop(box)).mean
    require(active >= 0.80 and r > g + 40 and g > b + 25, "访问下位按钮状态不明。")
    return page.point(box), limited


def _layout(page: DailyScreen):
    # Ignore button/notification animations. A stayed page is not another visit.
    return page.gray.crop((90, 140, 1040, 580)).resize((32, 16))


def _change(first, second) -> float:
    return ImageStat.Stat(ImageChops.difference(first, second)).mean[0]


def visit(route: Route) -> str:
    page = route.open("好友")
    page = route.tap(page, page.control("FriendsList"))
    if "暂无好友" in page.text:
        route.return_home(page)
        return "好友列表为空，未提交访问。"
    require("好友列表" in page.text or "好友名片" in page.text, "未核实好友列表。")
    # Multiple friends are expected. Restrict a match to one row at a time.
    point = None
    for y in range(100, 660, 60):
        score, box = page.match("StartToVisit", region=(950, y, 1220, min(y + 108, 710)))
        if score >= 0.84:
            point = page.point(box)
            break
    require(point, "未核实可访问的好友入口。")
    seen = []
    while point and route.session.remaining and route.usage["visits"] < route.policy.visit_limit:
        index = route.usage["visits"] + 1
        route.begin(DAILY[route.step], visit=index)
        page = route.tap(page, point, delay=2.6)
        _, first_limit = _destination(page)
        layout = _layout(page)
        route.session.wait(0.45)
        page = DailyScreen(route.session.capture(), route.templates)
        point, limited = _destination(page)
        current = _layout(page)
        require(
            _change(current, layout) < 9 and all(_change(current, old) >= 12 for old in seen),
            "未核实进入不同且稳定的好友基建，保留待核实记录。",
        )
        seen.append(current)
        limited |= first_limit
        route.verified(visit=index, arrived=True, limited=limited)
        if limited:
            break
    route.return_home(page, via_friends=True)
    note = "已看到今日上限提示。" if route.usage["limited"] else "未推算信用收益。"
    return f"核实访问 {route.session.verified_count} 次。{note}"


def _store(route: Route) -> DailyScreen:
    page = route.open("采购中心")
    tab = page.label({"信用交易所"}, (1000, 0, 1280, 220))
    require(any(t in page.text for t in ("家具商店", "凭证交易所")), "未核实采购中心分区。")
    return route.tap(page, tab)


def _balance(page: DailyScreen, *, dialog=False) -> int:
    if not dialog:
        page.label({"信用交易所"}, (1000, 45, 1280, 180))
        page.back()
        require(not page.popup(), "信用页存在未关闭的奖励提示。")
    words = page.inside((1130, 14, 1218, 65))
    require(
        len(words) == 1 and re.fullmatch(r"0|[1-9][0-9]{0,4}", words[0][0]),
        "信用余额缺失或不唯一。",
    )
    page.control("CreditPoint", (1070, 0, 1165, 72), 0.78)
    return int(words[0][0])


def _collect_button(page: DailyScreen):
    score, box = page.match("CollectCredit")
    r, g, b = ImageStat.Stat(page.rgb.crop(box)).mean
    if score >= 0.80 and r > g + 40 and g > b + 25:
        page.label({"收取信用"}, box)
        return page.point(box)
    require(
        not any("收取信用" in t for t, _, _ in page.inside(page.regions["CollectCredit"]))
        or (score >= 0.8 and max(r, g, b) - min(r, g, b) < 25),
        "信用收取按钮状态不明。",
    )
    return None


def _dismiss(route: Route, page: DailyScreen) -> DailyScreen:
    page.label(POPUPS, (215, 45, 1065, 525))
    return route.tap(page, page.xy(640, 665))


def collect(route: Route) -> str:
    page = _store(route)
    before = _balance(page)
    point = _collect_button(page)
    if not point:
        route.return_home(page)
        return "未看到可用的收取信用按钮，未提交。"
    route.begin(DAILY[route.step], before=before)
    page = route.tap(page, point, delay=2)
    if page.popup():
        page = _dismiss(route, page)
    after = _balance(page)
    require(after > before and not _collect_button(page), "未核实信用增加及收取按钮失效。")
    route.return_home(page)
    route.verified(before=before, after=after, cleared=True)
    return f"已收取信用 {after - before}，余额 {before} → {after}。"


@dataclass(frozen=True)
class Card:
    slot: int
    name: str
    price: int
    discount: int
    point: tuple[int, int]


def _origin(slot: int):
    return 16 + round((slot - 1) % 5 * 253.2), 148 + 254 * ((slot - 1) // 5)


def _sold(page: DailyScreen, slot: int) -> bool | None:
    """A small text fragment alone is not evidence for the full sold stripe."""
    import numpy as np

    x, y = _origin(slot)
    score, box = page.match("SoldOut", region=(x, y + 44, x + 234, y + 189))
    patch = (x, y + 75, x + 234, y + 180)
    r, g, b = np.asarray(page.rgb.crop(patch), dtype=np.int16).transpose(2, 0, 1)
    red = (r > 120) & (r > g + 65) & (b > g + 8) & (b < g + 46) & (g < 140)
    yy, xx = np.indices(red.shape)
    offset = yy + xx * 0.20
    stripe = (offset >= 61) & (offset <= 90)
    sides = [red[stripe & mask].mean() for mask in (xx < 65, xx >= 169)]
    if score < 0.8 and max(sides) < 0.35:
        return False
    if (
        score < 0.8
        or min(sides) < 0.55
        or red[stripe].mean() < 0.5
        or red[(offset < 40) | (offset > 112)].mean() > 0.08
    ):
        return None
    page.point(box)
    page.point(patch)
    return True


def _discount(page: DailyScreen, slot: int) -> int | None:
    import numpy as np

    x, y = _origin(slot)
    patch = (x + 3, y + 37, x + 62, y + 70)
    r, g, b = np.asarray(page.rgb.crop(patch), dtype=np.int16).transpose(2, 0, 1)
    green = ((g > r + 8) & (r > b + 15) & (g > 150)).mean()
    badge = page.inside((x, y + 28, x + 100, y + 83))
    page.point(patch)
    if not badge and green < 0.05:
        return 0
    if len(badge) != 1 or green < 0.55:
        return None
    match = re.fullmatch(r"[-−]([1-9][0-9]?)%", badge[0][0])
    return int(match[1]) if match else None


def _cards(page: DailyScreen, names: list[str]) -> list[Card]:
    result = []
    for slot in range(1, 11):
        x, y = _origin(slot)
        labels = page.inside((x, y - 10, x + 234, y + 28))
        if len(labels) != 1 or labels[0][0] not in names or _sold(page, slot) is not False:
            continue
        name, tx, ty = labels[0]
        discount = _discount(page, slot)
        if discount is None:
            continue
        price_box = (x, y + 174, x + 234, y + 241)
        score, icon = page.match("CreditPoint", region=price_box)
        if score < 0.78:
            continue
        prices = page.inside((icon[2] - 4, price_box[1], price_box[2], price_box[3]))
        if len(prices) != 1 or not re.fullmatch(r"[1-9][0-9]{0,3}", prices[0][0]):
            continue
        page.point(icon)
        result.append(Card(slot, name, int(prices[0][0]), discount, page.xy(tx, ty)))
    return sorted(result, key=lambda c: (names.index(c.name), c.price, c.slot))


def _bill(page: DailyScreen, card: Card, before: int):
    require(_balance(page, dialog=True) == before, "信用确认页余额变化。")
    titles = page.inside((120, 120, 655, 245))
    require(
        len(titles) == 1 and titles[0][0].strip('「」“”"') == card.name,
        "确认页商品名称与原货位不符。",
    )
    require(
        not any(word in page.text for word in ("售罄", "已售完", "源石", "购买数量", "是否花费")),
        "出现其他货币、售罄或数量提示。",
    )
    page.control("CreditPoint", (645, 450, 1010, 625), 0.78)
    due = page.single(
        (650, 450, 1060, 630), r"(?:总计支付|售价|信用)?[:×X]?([1-9][0-9]{0,3})", "信用实付价"
    )
    require(int(due[1]) == card.price, "信用确认价与卡面价不符。")
    point = page.control("BuyIt")
    x, y = (round(v / page.scale) for v in point)
    r, g, b = ImageStat.Stat(page.rgb.crop((x - 18, y - 14, x + 18, y + 14))).mean
    require(r > g + 35 and g > b + 20, "信用购买按钮未激活。")
    return point


def shop(route: Route) -> str:
    page = _store(route)
    names = allowed_items(route.policy)
    spent = 0
    while route.session.remaining:
        before = _balance(page)
        card = next(
            (
                c
                for c in _cards(page, names)
                if affordable(
                    route.policy, route.usage, c.name, c.slot, before, c.price, c.discount
                )
            ),
            None,
        )
        if not card:
            break
        modal = route.tap(page, card.point, bill=True)
        button = _bill(modal, card, before)
        facts = {
            "currency": "credit",
            "cost": card.price,
            "quantity": 1,
            "slot": card.slot,
            "before": before,
            "discount": card.discount,
        }
        route.begin(card.name, **facts)
        result = route.tap(modal, button)
        page = _dismiss(route, result)
        after = _balance(page)
        x, y = _origin(card.slot)
        labels = page.inside((x, y - 10, x + 234, y + 28))
        require(
            _sold(page, card.slot)
            and len(labels) == 1
            and labels[0][0] == card.name
            and _discount(page, card.slot) == card.discount
            and after == before - card.price,
            "原货位商品、折扣、售罄或信用扣款差额未核实。",
        )
        route.verified(**facts, item=card.name, after=after, obtained=True, sold=True)
        spent += card.price
    route.return_home(page)
    if not spent:
        return "未识别到同时满足清单、折扣、单价和保留额的商品，未购买。"
    return f"已逐笔核实 {route.session.verified_count} 件商品，合计支出 {spent} 信用。"

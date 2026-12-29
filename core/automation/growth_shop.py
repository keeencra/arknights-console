"""Read the authorized shop card, then separately validate and pay for one pack."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from core.automation import activity_cache, activity_policy, purchases
from core.automation.growth_resources import RED_PRICES
from core.automation.navigator import NAV_HOUSE_BTN
from core.automation.session import ActionBlocked, event_labels, terminal_button
from core.automation.shop_screen import SIDEBARS, Offer, Page, compact, read_bill, require
from core.planners.monthly_card import game_date

EVENT = {*RED_PRICES, "数据增补条", "数据增补仪"}
SOLD = ("售罄", "已拥有", "已兑完", "已换完", "已售完")
OTHER_CURRENCIES = ("资质凭证", "高级凭证", "绿票", "黄票", "信用交易所", "信用点", "合成玉")


class DailySpendLimit(ActionBlocked):
    """The verified pack fits a fresh daily budget, but not today's balance."""


class SoldOut(ActionBlocked):
    """An explicit sold-out label on a uniquely identified activity card."""


def _open_event(s, event, shop):
    # Match the activity itself as well as the shop. A common shop name on a
    # different activity landing page cannot identify the authorized event.
    page = Page(s.home())
    page.clear()
    labels = event_labels(event)
    entries = [r for r in page.rows if r.text in labels]
    if not entries:
        s.tap(page.frame, *terminal_button(page.frame), wait=3)
        page = Page(s.capture())
        page.clear()
        entries = [r for r in page.rows if r.text in labels]
    require(len(entries) == 1, "未能唯一定位指定活动。")
    page = purchases._tap(s, page, entries[0].point, wait=3)
    page.clear()
    if "关闭时间" not in page.text:
        require(sum(r.text in labels for r in page.rows) == 1, "活动标题不符。")
        entry = page.at(shop, optional=True) or page.at("活动商店")
        page = purchases._tap(s, page, entry, wait=3)
    return page, page.event_store(shop)


def _open_red(s):
    home = Page(s.home())
    home.clear()
    center = purchases._tap(s, home, home.at("采购中心"), wait=3)
    center.clear()
    page = purchases._tap(s, center, center.at("凭证交易所", (1080, 115, 1410, 202)))
    return purchases._select_certificate(s, page, "red")


def _balance(page, job, expiry):
    if job["kind"] == "event":
        require(page.event_store(compact(job["shop"])) == expiry, "活动店铺或关闭时间已变化。")
        require("凭证交易所" not in page.text and "凭证区" not in page.text, "活动店铺不符。")
        require(not any(
            r.y <= 106 and any(t in r.text for t in (*OTHER_CURRENCIES, "采购凭证", "红票"))
            for r in page.rows
        ), "活动商店余额区域出现其他币种。")
    else:
        require(page.selected("red"), "未选中采购凭证区。")
        for currency in ("green", "yellow"):
            if page.at(SIDEBARS[currency], (20, 220, 355, 970), optional=True):
                require(not page.selected(currency), "有多个选中的凭证分区。")
    return page.balance(job["kind"])


def _red_offer(page, row, name):
    require(re.fullmatch(name + r"(?:[xX×*]1)?", row.text), "红票商品必须是单件。")
    details = [r.text for r in page.rows if abs(r.x - row.x) < 130 and 0 < r.y - row.y < 220]
    require(not any(t in word for word in details for t in SOLD), "采购凭证商品已售罄。")
    require(not any(re.fullmatch(r"[xX×*]\d+", word) for word in details),
            "采购凭证卡面有独立件数标记，无法确认是单件商品。")
    require(not any(t in word for word in details for t in OTHER_CURRENCIES),
            "采购凭证商品卡面出现其他币种。")
    prices = [
        int(m[1]) for word in details
        if (m := re.fullmatch(r"(?:售价:?)?(?:采购凭证:?)?([1-9][0-9]{0,4})", word))
    ]
    require(prices == [RED_PRICES[name]], "采购凭证卡面价格错误或不唯一。")
    stock = [word for word in details if word.startswith("剩")]
    infinite = name == "芯片助剂"
    if infinite:
        require(not stock or len(stock) == 1 and re.fullmatch(r"剩余?[:：]?(?:∞|无限|不限)", stock[0]),
                "芯片助剂限量标记异常。")
        remaining = 0
    else:
        match = len(stock) == 1 and re.fullmatch(r"剩余?:?([1-4])", stock[0])
        require(match, "模组数据块剩余份数未知或已售罄。")
        remaining = int(match[1])
    return Offer(name, "red", 0, row.point, remaining, RED_PRICES[name], infinite)


def _find(s, page, job, expiry, balance):
    name = job["name"]
    if expiry:
        # This permission is private to this one supply job, never a clear-shop grant.
        policy = s.account.autopilot.model_copy(update={
            "activity_shop_mode": "custom",
            "activity_shop_items": [purchases._event_key(name, False)],
            "activity_shop_names": [name],
        })
    seen = set()
    for turn in range(10):
        require(_balance(page, job, expiry) == balance, "翻页时兑换余额已变化。")
        if any(k in page.text for k in ("全部售罄", "已全部兑换")):
            if "activity" in job and not s.pending and any(
                r.y < 348 and r.text in ("全部售罄", "已全部兑换") for r in page.rows
            ):
                _return_home(s, page)
                raise SoldOut("本期商店已全部售罄。")
            raise ActionBlocked("店铺已售罄。")
        area = (5, 348, 1880, 905) if expiry else (370, 200, 1890, 1000)
        cards = [r for r in page.rows if r.inside(area) and purchases._name(r) == name]
        if cards:
            require(len(cards) == 1, "同一商品出现多个卡面，无法唯一定位。")
            if not expiry:
                return page, _red_offer(page, cards[0], name)
            offers = purchases._event_offers(page, policy)
            if "activity" in job and not offers and not s.pending:
                card = cards[0]
                top = next((y for y in (348, 589, 830) if y <= card.y <= y + 61), None)
                if top and any(r.inside((card.left - 20, top + 75, card.left + 440, top + 163))
                               and r.text in (*SOLD, "剩余0", "剩余:0") for r in page.rows):
                    _return_home(s, page)
                    raise SoldOut("本期商品已售罄。")
            require(len(offers) == 1 and offers[0].name == name and offers[0].stock
                    and not offers[0].infinite, "活动商品限量、价格或剩余份数不明确。")
            return page, offers[0]
        if "已到底" in page.text or page.text in seen or turn == 9:
            break
        seen.add(page.text)
        page = purchases._advance(s, page)
    raise ActionBlocked(f"未找到可核实的{name}商品。")


def _event_pack(store, offer):
    # Never infer the package size from the price, stock count or a later bill.
    name = offer.name
    cards = [r for r in store.rows if r.point == offer.point and purchases._name(r) == name]
    require(len(cards) == 1, "活动商品卡面不唯一。")
    card = cards[0]
    label = re.fullmatch(re.escape(name) + r"[xX×*]([1-9][0-9]{0,3})", card.text.strip('“”"「」'))
    require(label, "活动商品卡面未明确标注每份件数。")
    require(not any(
        re.fullmatch(r"[xX×*]\d+", r.text)
        and card.left - 20 <= r.x <= card.left + 440 and abs(r.y - card.y) < 155
        for r in store.rows
    ), "活动卡面有独立件数标记，无法核实每份数量。")
    top = next((y for y in (348, 589, 830) if y <= card.y <= y + 61), None)
    require(top is not None, "无法核实活动商品所在行。")
    details = [r.text for r in store.rows if r.inside((card.left - 20, top, card.left + 440, top + 215))]
    require(not any(t in text for text in details for t in (*SOLD, *OTHER_CURRENCIES, "采购凭证", "红票")),
            "活动卡面出现售罄标记或其他币种。")
    return int(label[1])


def _event_bill(modal, offer, balance, pack_size):
    title = modal.region((190, 205, 949, 350)).strip('“”"「」')
    pattern = re.escape(offer.name) + r"(?:[xX×*]([1-9][0-9]{0,3}))?"
    product = re.fullmatch(pattern, title)
    require(product, "活动商品名称或包装数量异常。")
    details = modal.region((1080, 398, 1680, 520))
    units = product[1]
    if details:
        pack = re.fullmatch("商品内容:?" + pattern, details)
        require(pack and pack[1] and (not units or units == pack[1]), "活动商品内容与标题不符。")
        units = pack[1]
    require(units and int(units) == pack_size, "未能核实活动卡面与付款单的每份件数。")
    bill = read_bill(modal, replace(offer, name=title), balance)
    return replace(bill, per_pack=int(units))


def _return_home(s, page):
    # A battle or payment may be pending. Explicitly navigate from the verified
    # shop and let LiveSession check the bound UID before returning any evidence.
    point = round(1920 * NAV_HOUSE_BTN[0]), round(1080 * NAV_HOUSE_BTN[1])
    menu = purchases._tap(s, page, point)
    menu.clear()
    homes = [r for r in menu.rows if r.text in ("首页", "主页")]
    require(len(homes) == 1 and any(r.text in ("终端", "干员", "采购中心") for r in menu.rows),
            "离开商店时未核实首页导航。")
    s.tap(menu.frame, *menu.pixel(homes[0].point), wait=2)
    s.home()


def _validate_job(job):
    require(isinstance(job, dict) and all(
        isinstance(job.get(k), str) for k in ("name", "kind", "event", "shop")
    ), "商品或店铺授权信息不完整。")
    require(all(type(job.get(k)) is int and job[k] >= 0 for k in (
        "gap", "product_before", "price_limit", "reserve", "budget",
    )) and job["gap"] and job["price_limit"] and job["budget"], "补缺数量、价格或预算无效。")
    name = job["name"]
    if job["kind"] == "red":
        require(
            name in RED_PRICES and job["price_limit"] == RED_PRICES[name]
            and not job["event"] and not job["shop"],
            "红票补缺只支持固定单价的芯片助剂或模组数据块。",
        )
    else:
        permitted = activity_cache.GOODS if "activity" in job else EVENT
        require(job["kind"] == "event" and name in permitted and compact(job["event"]) and compact(job["shop"]),
                "活动补缺缺少明确的活动、店铺或商品。")


def _authorize_quote(s, job):
    policy = s.account.autopilot
    p = policy.daily
    require(policy.enabled and p.growth_special and p.growth_resources and p.material_mode == "growth",
            "本号未授权专项补缺。")
    if job["kind"] == "red":
        require(
            job["name"] in p.growth_red_items and job["reserve"] == p.growth_red_reserve
            and job["budget"] <= p.growth_red_limit,
            "采购凭证商品、保留额或额度与授权不符。",
        )
    else:
        require(
            activity_policy.matches(p, job) and job["reserve"] == p.growth_event_reserve
            and job["budget"] <= p.growth_event_limit and job["price_limit"] == p.growth_event_price
            and ("activity" not in job or activity_policy.authorized_items(policy, [job["name"]])),
            "活动、商店、商品、价格或额度与授权不符。",
        )
        try:
            policy.check_growth_shop()
        except ValueError as exc:
            raise ActionBlocked(str(exc)) from exc


def _inspect(s, job, *, allow_wait=False):
    expiry = None
    if job["kind"] == "red":
        page = _open_red(s)
    else:
        require(job["name"] not in {compact(item) for item in s.account.autopilot.activity_shop_excluded},
                "专项兑换商品在活动商店排除名单中。")
        page, expiry = _open_event(s, compact(job["event"]), compact(job["shop"]))
    balance = _balance(page, job, expiry)
    page, offer = _find(s, page, job, expiry, balance)
    require(0 < offer.unit_price <= job["price_limit"], "卡面价格超过限价或今日额度。")
    pack = _event_pack(page, offer) if expiry else 1
    require(pack <= job["gap"], "整份商品的件数超过本次缺口。")
    require(activity_policy.card(job, offer.unit_price, pack, offer.stock, expiry.isoformat() if expiry else ""),
            "游戏内价格、包装、余量或关店时间与活动资料不符。")
    if offer.unit_price > job["budget"]:
        if allow_wait and job["kind"] == "event" and not s.pending:
            p = s.account.autopilot.daily
            if p.growth_sanity and offer.unit_price <= p.growth_event_limit:
                _return_home(s, page)
                raise DailySpendLimit("今日活动币剩余额度不足一份")
        raise ActionBlocked("卡面价格超过限价或今日额度。")
    return page, offer, expiry, {
        "balance": balance, "price": offer.unit_price, "pack": pack,
        "stock": offer.stock, "expiry": expiry.isoformat() if expiry else "",
    }


def quote(s, job):
    """Read only the card and current balance, including while settling a battle."""
    _validate_job(job)
    _authorize_quote(s, job)
    require(s.pending or not s.finish_requested(), "已请求停止，不进入商店。")
    page, _, _, result = _inspect(s, job, allow_wait=True)
    _return_home(s, page)
    return result


def redeem(s, templates, job, facts, *, expected=None):
    """Submit exactly one pack. The caller must verify product stock before settlement."""
    _validate_job(job)
    require(isinstance(facts, dict) and facts.get("job") == job and not s.pending
            and s.remaining > 0 and not s.finish_requested(), "缺少本次补缺授权或已请求停止。")
    if expected is not None or "activity" in job:
        _authorize_quote(s, job)
    page, offer, expiry, current = _inspect(s, job, allow_wait=expected is None)
    require(expected is None or expected == current, "商品报价、库存、商店期限或余额变化，未兑换。")
    name, balance = job["name"], current["balance"]
    limit = min(job["price_limit"], job["budget"], balance - job["reserve"])
    require(offer.unit_price <= limit, "余额不足或会低于保底。")
    modal = purchases._tap(s, page, offer.point)
    require(not any(t in modal.text for t in (*OTHER_CURRENCIES, "确认兑换", "兑换确认", "物品已满")),
            "购买页出现未授权的币种或额外确认。")
    if expiry:
        require("采购凭证" not in modal.text, "活动商店不能使用采购凭证。")
        bill = _event_bill(modal, offer, balance, current["pack"])
    else:
        bill = read_bill(modal, offer, balance)
    require(bill.quantity == 1 and 0 < bill.per_pack <= job["gap"] and bill.total <= limit,
            "只能兑换一份，包内件数或总价超出本次缺口和额度。")
    s.check()
    require(not s.finish_requested() and game_date() == facts.get("game_day"),
            "已请求停止或游戏日变化。")
    if expiry:
        require(expiry > datetime.now(UTC) + timedelta(minutes=1), "即将关店，未付款。")
        facts["expiry"] = expiry.isoformat()
    facts.update(quantity=bill.per_pack, cost=bill.total, before=balance, remaining=offer.stock)
    s.begin(name, facts)
    after = purchases._tap(s, modal, bill.confirm, wait=3)
    after.clear()
    if any(t in after.text for t in ("获得物资", "获得物品", "获得道具", "物资获得")):
        require(not any(t in after.text for t in ("支付", "购买", "确认")), "获得物资弹窗异常。")
        after = purchases._tap(s, after, (960, 995))
    amount = _balance(after, job, expiry)
    require(amount == balance - bill.total, "实扣金额与账单不符，保留待核对记录。")
    _return_home(s, after)
    return amount

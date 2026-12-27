"""Bounded, opt-in shop actions. Only a verified balance delta settles a payment."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from core.automation import cert_policy
from core.automation.cert_policy import allowed_green as _allowed_green
from core.automation.session import ActionBlocked, LiveSession, event_labels, terminal_button
from core.automation.shop_screen import (
    SIDEBARS,
    YELLOW_PACKS,
    Label,
    Offer,
    Page,
    Point,
    compact,
    read_bill,
    require,
)
from core.config import AutopilotAccountPolicy

# The selection keys are shared with RoutinePanel and EventPanel. Never match substrings
# in a payment dialog (e.g. 糖 vs 糖组, 寻访凭证 vs 十连寻访凭证).
_EVENT = {
    "寻访凭证": "headhunt",
    "模组数据块": "module_blocks",
    "数据增补仪": "module_blocks",
    "数据增补条": "module_blocks",
    "芯片助剂": "chips_and_parts",
    "家具零件": "chips_and_parts",
    "龙门币": "lmd_exp_books",
    **dict.fromkeys(cert_policy.RECORDS | cert_policy.BOOKS, "lmd_exp_books"),
    **{name: f"t{tier}_materials" for name, tier in cert_policy.MATERIALS.items()},
}


def _event_key(name: str, infinite: bool) -> str | None:
    if infinite:
        return "infinite_lmd" if name == "龙门币" else None
    if name in _EVENT:
        return _EVENT[name]
    if re.fullmatch(r"[\u4e00-\u9fffA-Za-z·]{1,16}的信物", name):
        return "operator_tokens"
    if re.fullmatch(r"(?:活动限定)?家具[·:「“][^:]{1,24}", name) or name.endswith("家具套装"):
        return "furniture"
    return None


def _allowed_event(policy: AutopilotAccountPolicy, name: str, infinite: bool) -> bool:
    name = compact(name)
    if name in {compact(item) for item in policy.activity_shop_excluded}:
        return False
    if policy.activity_shop_names and name not in {compact(item) for item in policy.activity_shop_names}:
        return False
    key = _event_key(name, infinite)
    if not key or policy.activity_shop_mode == "off" or key not in policy.activity_shop_items:
        return False
    if key in ("t4_materials", "t5_materials") and policy.activity_shop_t4t5_whitelist:
        return name in {compact(item) for item in policy.activity_shop_t4t5_whitelist}
    return True


def _name(row: Label) -> str:
    name = re.sub(r"[xX×*][0-9]+$", "", row.text).strip('“”"「」')
    return "十连寻访凭证" if name == "批量寻访凭证" else name


def _event_offers(page: Page, policy: AutopilotAccountPolicy) -> list[Offer]:
    """Require a complete event card, with both stock and price inside its own row."""
    choices = []
    for row in page.rows:
        name = _name(row)
        if not _event_key(name, False) or not 5 <= row.left <= 1490:
            continue
        y = next((top for top in (348, 589, 830) if top <= row.y <= top + 61), None)
        if y is None:
            continue
        x = row.left
        details = [r for r in page.rows if r.inside((x - 20, y + 75, x + 440, y + 163))]
        if any(any(t in r.text for t in ("售罄", "已拥有", "已兑完", "已换完")) for r in details):
            continue
        stock = [re.fullmatch(r"剩余?:?([0-9]{1,4}|∞|无限|不限)", r.text) for r in details]
        values = [m[1] for m in stock if m]
        if len(values) != 1 or values[0] == "0":
            continue
        infinite = not values[0].isdigit()
        if not _allowed_event(policy, name, infinite):
            continue
        quantity = 0 if infinite else int(values[0])
        try:
            price = page.number((x + 60, y + 164, x + 246, y + 215))
        except ActionBlocked:
            continue
        if 0 < price <= 50000:
            choices.append(Offer(name, "event", 0, row.point, quantity, price, infinite))
    # A duplicate with the same SKU is not safely distinguishable, e.g. staggered token prices.
    singles = [
        offer
        for offer in choices
        if sum(other.name == offer.name and other.infinite == offer.infinite for other in choices)
        == 1
    ]
    return sorted(
        singles, key=lambda o: policy.activity_shop_items.index(_event_key(o.name, o.infinite))
    )


def _tap(session: LiveSession, page: Page, point: Point, wait: float = 2.0) -> Page:
    session.tap(page.frame, *page.pixel(point), wait=wait)
    return Page(session.capture())


def _advance(session: LiveSession, page: Page) -> Page:
    page.clear()
    session.swipe(page.frame, *page.pixel((1530, 665)), *page.pixel((920, 665)), wait=1.6)
    return Page(session.capture())


def _pay(
    session: LiveSession,
    page: Page,
    offer: Offer,
    *,
    balance: int,
    ceiling: int,
    reserve: int,
    validate_store: Callable[[Page], None],
    shop: str = "",
    expiry: datetime | None = None,
) -> tuple[Page, int]:
    """Prepare one transaction. Any exception after begin deliberately leaves it pending."""
    require(session.remaining > 0, "本轮操作额度不足。")
    validate_store(page)
    require(page.balance(offer.currency) == balance, "选购前余额已变化。")
    modal = _tap(session, page, offer.point)
    bill = read_bill(modal, offer, balance)
    if offer.currency == "yellow":
        expected_name, packs, cost = YELLOW_PACKS[offer.tier - 1]
        require(
            offer.name == expected_name
            and (bill.per_pack * bill.quantity, bill.total) == (packs, cost),
            f"黄票第 {offer.tier} 档件数或价格不匹配，禁止跳档或重复兑换。",
        )
    else:
        require(bill.quantity == 1, "初始购买数量并非一份。")
        # Only enlarge to an observed finite stock when the entire order fits the budget.
        if (
            bill.maximum
            and (offer.currency != "green" or session.account.autopilot.green_cert_quantity == "stock")
            and offer.stock
            and offer.stock > 1
            and offer.stock * bill.price <= min(ceiling, balance - reserve)
        ):
            modal = _tap(session, modal, bill.maximum, wait=1)
            revised = read_bill(modal, offer, balance)
            require(
                revised.quantity == offer.stock
                and revised.price == bill.price
                and revised.per_pack == bill.per_pack,
                "调整份数后单价、商品或可购份数不一致。",
            )
            bill = revised
    if (offer.currency == "green" and getattr(session, "cert_month", None)
            and (bill.total > ceiling or balance - bill.total < reserve)):
        # Never guess a back/close target. Only dismiss an identified bill with an
        # unambiguous cancel control away from the purchase button.
        cancel = modal.at("取消", optional=True)
        require(cancel and 820 <= cancel[1] <= 940 and 300 <= cancel[0] <= 1080,
                "绿票不足或触及保底，未能确认取消按钮，未付款。")
        returned = _tap(session, modal, cancel)
        validate_store(returned)
        require(returned.green_tier() == offer.tier and returned.balance("green") == balance,
                "取消后商店层级或绿票余额不符，停止兑换。")
        session.log(f"{offer.name} 超出本月绿票余量或触及保底，跳过。")
        return returned, balance
    require(bill.total <= ceiling and balance - bill.total >= reserve, "本轮预算不足或会低于保底。")
    if expiry:
        require(expiry > datetime.now(UTC) + timedelta(minutes=1), "即将关店，已取消付款。")
    expected = balance - bill.total
    session.check()
    session.begin(
        offer.name,
        {
            "currency": offer.currency,
            "cost": bill.total,
            "before": balance,
            "expected": expected,
            "title": shop or SIDEBARS[offer.currency],
            "tier": offer.tier,
            "quantity": bill.quantity,
            "unit_price": bill.price,
            "per_pack": bill.per_pack,
            "reserve": reserve,
            "expires": expiry.isoformat() if expiry else None,
        },
    )
    after = _tap(session, modal, bill.confirm, wait=3.0)
    after.clear()
    if any(t in after.text for t in ("获得物资", "获得物品", "获得道具", "物资获得")):
        require("支付" not in after.text and "购买" not in after.text, "结算弹窗不明，请核查余额。")
        after = _tap(session, after, (960, 995))
    validate_store(after)
    amount = after.balance(offer.currency)
    require(amount == expected, f"应余 {expected}，实余 {amount}。扣款待核实，不会重试。")
    session.verified(
        {
            "item": offer.name,
            "before": balance,
            "after": amount,
            "cost": bill.total,
            "quantity": bill.quantity,
            "currency": offer.currency,
            "tier": offer.tier,
        }
    )
    return after, amount


def _open_activity(session: LiveSession, event: str, shop: str) -> Page:
    start = Page(session.home())
    start.clear()
    names = event_labels(event)
    entries = [row.point for row in start.rows if row.text in names]
    if not entries:
        session.tap(start.frame, *terminal_button(start.frame), wait=3)
        start = Page(session.capture())
        start.clear()
        entries = [row.point for row in start.rows if row.text in names]
    require(len(entries) == 1, "未能唯一定位活动入口。")
    landing = _tap(session, start, entries[0], wait=3)
    landing.clear()
    if "关闭时间" in landing.text and shop in landing.text:
        return landing
    entry = landing.at(shop, optional=True)
    if not entry:
        require(event in landing.text, "未核实活动标题，不尝试其他商店。")
        entry = landing.at("活动商店")
    return _tap(session, landing, entry, wait=3)


def activity_shop_redeem(session: LiveSession) -> str:
    policy = session.account.autopilot
    require(
        policy.enabled and policy.allow_activity_shop and policy.activity_shop_mode != "off",
        "活动商店未授权。",
    )
    event = compact(policy.event_name)
    shop = compact(policy.activity_shop_name) or event
    require(
        event and policy.activity_shop_items and policy.max_event_spend > 0,
        "缺少活动名、清单或活动币额度。",
    )
    require(session.remaining > 0, "本轮操作额度不足。")
    rotation = getattr(session, "rotation_event", None)
    allowance = policy.max_event_spend
    previous = set()
    if rotation:
        usage = session.ledger.event_usage(session.account)
        allowance = min(allowance - usage["spent"], rotation["event_budget"])
        if allowance <= 0 or usage["sold_out"]:
            return "本期已售罄或今日活动币额度已用尽。"
        previous.update(usage["paid"])
    page = _open_activity(session, event, shop)
    expiry = page.event_store(shop)
    if rotation:
        require(expiry == datetime.fromisoformat(rotation["event_window"]["shop_end"]),
                "游戏内关店时间与本期轮换不符，不兑换。")

    def validate(observation: Page) -> None:
        require(observation.event_store(shop) == expiry, "活动商店或关店时间发生变化。")

    balance = page.balance("event")
    available = min(allowance, balance)
    paid: set[tuple[str, bool]] = set()
    last_page = None
    spent = 0
    turns = 0
    while turns < 10:
        validate(page)
        require(page.balance("event") == balance, "活动币余额已变化。")
        header = (0, 0, 1920, 348)
        if page.at("全部售罄", header, optional=True) or page.at(
            "已全部兑换", header, optional=True
        ):
            require(
                not any(r.y >= header[3] and re.search(r"剩余?:?[1-9]", r.text) for r in page.rows),
                "全店售罄提示与商品库存冲突。",
            )
            session.shop_cleared = True
            return f"已核实全店售罄，本轮 {len(paid)} 笔，共 {spent} 活动币。"
        if spent >= available or session.remaining <= 0:
            break
        offer = next(
            (
                item
                for item in _event_offers(page, policy)
                if (item.name, item.infinite) not in paid and item.name not in previous
                and item.unit_price <= available - spent
            ),
            None,
        )
        if offer is None:
            if page.text == last_page:
                break
            last_page = page.text
            page = _advance(session, page)
            turns += 1
            continue
        before = balance
        page, balance = _pay(
            session,
            page,
            offer,
            balance=balance,
            ceiling=available - spent,
            reserve=0,
            validate_store=validate,
            shop=shop,
            expiry=expiry,
        )
        spent += before - balance
        paid.add((offer.name, offer.infinite))
        if rotation:
            previous.add(offer.name)
        last_page = None
    return f"已核验 {len(paid)} 笔，共 {spent} 活动币。未核实全店售罄。"


def _select_certificate(session: LiveSession, page: Page, currency: str) -> Page:
    if not page.selected(currency):
        page = _tap(session, page, page.at(SIDEBARS[currency], (20, 220, 355, 970)))
    require(page.selected(currency), "未能选中指定凭证区。")
    return page


def _yellow(session: LiveSession, page: Page, reserve: int, done: int = 0) -> Page:
    packs = YELLOW_PACKS[done:]
    require(session.remaining >= len(packs), "黄票整套剩余操作额度不足。")
    page = _select_certificate(session, page, "yellow")
    balance = page.balance("yellow")
    require(balance >= sum(pack[2] for pack in packs) + reserve, "黄票不足以兑换整套并保留保底。")

    def validate(observation: Page) -> None:
        require(observation.selected("yellow"), "高级凭证区未选中。")

    for tier, (name, _, cost) in enumerate(packs, start=done + 1):
        try:
            hits = [r for r in page.rows if _name(r) == name and r.inside((370, 200, 1890, 1000))]
            require(len(hits) == 1, f"黄票第 {tier} 档商品不唯一或不可见。")
            page, balance = _pay(
                session,
                page,
                Offer(name, "yellow", tier, hits[0].point),
                balance=balance,
                ceiling=cost,
                reserve=reserve,
                validate_store=validate,
            )
        except ActionBlocked as exc:
            raise ActionBlocked(f"黄票整套未完成，第 {tier} 档需核实。{exc}") from exc
    return page


def _green_offers(page: Page, policy: AutopilotAccountPolicy, tier: int) -> list[Offer]:
    hits = [
        r
        for r in page.rows
        if r.inside((460, 194, 1890, 1015)) and _allowed_green(policy, _name(r), tier)
    ]
    offers = []
    for row in hits:
        name = _name(row)
        if sum(_name(r) == name for r in hits) != 1:
            continue
        # Bind stock only to a nearby, unambiguous card. Without it buy at most one.
        details = [r for r in page.rows if abs(r.x - row.x) < 130 and 0 < r.y - row.y < 220]
        if any(any(word in r.text for word in ("售罄", "已拥有", "已兑完")) for r in details):
            continue
        known = [re.fullmatch(r"剩余:?([0-9]{1,3})", r.text) for r in details]
        stock = [int(m[1]) for m in known if m]
        remaining = stock[0] if tier < 3 and len(stock) == 1 else None
        if remaining != 0:
            offers.append(Offer(name, "green", tier, row.point, remaining))
    return offers


def _green(session: LiveSession, page: Page, policy: AutopilotAccountPolicy, month: dict | None = None) -> int:
    page = _select_certificate(session, page, "green")
    balance = page.balance("green")
    ceiling = min(balance - policy.green_cert_reserve, month["green_left"] if month else policy.max_green_spend)
    spent = 0
    bought: set[tuple[int, str]] = {(t, name) for t, name in month["green_paid"]} if month else set()
    skipped = set()
    last_page = None
    turns = 0

    def validate(observation: Page) -> None:
        require(observation.selected("green"), "资质凭证区未选中。")

    while session.remaining > 0 and spent < ceiling and turns < 10:
        if not cert_policy.has_green(policy, bought, skipped):
            break
        tier = page.green_tier()
        if tier > cert_policy.max_tier(policy):
            break
        require(page.balance("green") == balance, "绿票余额变更。")
        offer = next(
            (item for item in _green_offers(page, policy, tier)
             if (tier, item.name) not in bought and (tier, item.name) not in skipped),
            None,
        )
        if offer:
            before = balance
            page, balance = _pay(
                session,
                page,
                offer,
                balance=balance,
                ceiling=ceiling - spent,
                reserve=policy.green_cert_reserve,
                validate_store=validate,
            )
            spent += before - balance
            (bought if before > balance else skipped).add((tier, offer.name))
            last_page = None
            continue
        next_button = page.at("进入下一层", optional=True) or page.at("进入下一阶段", optional=True)
        if (
            next_button
            and tier < 3
            and any(_allowed_green(policy, name, tier + 1) for name in (*cert_policy.GREEN, *cert_policy.MATERIALS))
        ):
            page = _tap(session, page, next_button)
            require(page.green_tier() == tier + 1, "未能核实下一层。")
        elif page.text == last_page:
            break
        else:
            last_page = page.text
            page = _advance(session, page)
        turns += 1
    return spent


def _monthly_certs(session: LiveSession, page: Page, month: dict) -> str:
    """Read the current balance on the device, never infer purchasing power from the planner."""
    p = session.account.autopilot
    require(page.selected("green") or page.selected("yellow"), "未能确认当前凭证商店。")
    reports = []
    if month["yellow_left"]:
        done = month["yellow_tiers"]
        needed = p.yellow_cert_reserve + month["yellow_left"]
        if session.remaining < len(YELLOW_PACKS) - done:
            reports.append("共享提交额度不足以完成黄票剩余档位，未开始兑换")
        elif page.balance("yellow") < needed:
            reports.append(f"保留 {p.yellow_cert_reserve} 黄票后不足整套，未购买")
        else:
            page = _yellow(session, page, p.yellow_cert_reserve, done)
            reports.append(f"本次扣减 {month['yellow_left']} 黄票，本月已核实 258 黄票换 38 抽")
    elif month["yellow_manual"]:
        reports.append("黄票含人工核实记录，本月不自动补档")
    if month["green_left"]:
        if not session.remaining:
            reports.append("本轮提交额度已用尽，未兑换绿票")
        elif page.balance("green") <= p.green_cert_reserve:
            reports.append(f"已达 {p.green_cert_reserve} 绿票保底，未购买")
        else:
            spent = _green(session, page, p, month)
            reports.append(f"本次扣减 {spent} 绿票，本月已用 {month['green_spent'] + spent}/{p.max_green_spend}")
    return "。".join(reports) + "。"


def cert_redeem(session: LiveSession) -> str:
    policy = session.account.autopilot
    green = (
        policy.green_cert_mode != "off"
        and bool(policy.green_cert_items)
        and policy.max_green_spend > 0
    )
    yellow = policy.yellow_cert_mode == "pulls_258"
    require(
        policy.enabled and policy.allow_cert_redeem and (green or yellow),
        "未授权凭证兑换或未设置额度。",
    )
    month = None
    if policy.cert_rotation:
        reviewed = session.cert_month
        require(reviewed, "缺少凭证商店月度演练。")
        month = cert_policy.scope(policy, session.ledger.cert_usage(session.account, reviewed["period"]))
        require(cert_policy.permits(reviewed, month), "凭证月度额度与演练不符。")
        if not cert_policy.actionable(month):
            return "已按本月回执排除完成的凭证兑换。"
    require(session.remaining >= (5 if yellow and not month else 1), "本轮剩余额度不足以执行凭证兑换。")
    home = Page(session.home())
    home.clear()
    store = _tap(session, home, home.at("采购中心"), wait=3)
    store.clear()
    page = _tap(session, store, store.at("凭证交易所", (1080, 115, 1410, 202)))
    if month:
        return _monthly_certs(session, page, month)
    if yellow:
        page = _yellow(session, page, policy.yellow_cert_reserve)
        session.log("黄票五档均已回读，共扣减 258 黄票，合计 38 抽。")
    spent = _green(session, page, policy) if green and session.remaining else 0
    return f"已核实本轮扣减 {258 if yellow else 0} 黄票、{spent} 绿票。"

"""Inspect one bound RIIC room and submit at most one budgeted supply operation."""

import math
import re
import time
from contextlib import contextmanager

from core.automation import base_daily, base_policy, base_special, growth_factory, income_policy
from core.automation.base_special import tap
from core.automation.growth_factory import ACTION, BODY, FULL
from core.automation.rewards import template_files
from core.automation.riic_screen import require
from core.automation.session import LiveSession
from core.planners.riic_adjust import _layout

TRADE = "龙门商法"
DELIVER = {"交付本单", "交付订单", "交付当前订单"}
RECIPES = {"选择配方", "选择生产配方", "切换配方", "更换配方"}
APPLY_RECIPE = {"确认切换", "确认切换配方", "确认更换配方", "确认恢复配方"}
FORBIDDEN = (
    "全部交付",
    "一键",
    "全部收取",
    "全部收获",
    "批量",
    "源石",
    "合成玉",
    "购买",
    "替换",
    "更换配方",
    "额外费用",
    "支付",
    "兑换",
    "充值",
    "无法",
    "不足",
    "失败",
)


def controls(folder, policy):
    paths = ["InfrastPic/Product/" + name for name in base_special.PRODUCTS.values()]
    if policy.base_drone:
        assists = [base_special.assist(policy.drone_product)]
        if policy.growth_multi:
            assists = ["DroneAssistMfg"] if policy.growth_factories else []
            if policy.growth_trades and policy.deliver_orders:
                assists.append("DroneAssistTrade")
        paths += [
            "InfrastPic/Drone/" + name
            for name in (
                *assists,
                "DroneCancel",
                "DroneConfirm",
                "DroneMax",
            )
        ]
    return template_files(folder, paths, base_special.REGIONS)


def binding(account, data):
    return base_daily.inputs(account, data, "base_collect", linked=True)[0]


class IncomeBase(base_daily.DailyBase):
    linked = True


@contextmanager
def _session(s, station, product, step):
    s.income_observed = None
    p = s.account.autopilot.daily
    key = (s.growth_binding or {}).get("income")
    require(
        p.growth_income
        and p.growth_sanity
        and p.base_collect
        and getattr(p, step)
        and key
        and not s.pending
        and s.remaining > 0
        and not s.finish_requested()
        and base_policy.integer(station, 1, 9)
        and isinstance(product, str)
        and (product in income_policy.PRODUCTS or p.growth_multi and product in income_policy.CHIPS)
        and (
            not p.growth_multi
            or station in (p.growth_trades if product == TRADE else p.growth_factories)
        ),
        "基建产出未授权、待核实或本轮已结束。",
    )
    old = s.step, s.daily_digest, s.base_period
    try:
        s.step, s.daily_digest, s.base_period = step, key, base_policy.period()
        base = IncomeBase(s)
        trade = product == TRADE
        rooms = _layout(base.snapshot)[0]["trading" if trade else "manufacture"]
        require(station <= len(rooms), "布局内没有指定生产站点。")
        slot = rooms[station - 1]["slot"]
        base.checked_level = rooms[station - 1]["level"]
        current = [r["product"] for r in base.snapshot["rooms"] if r["slot"] == slot]
        # In multi-station mode the reviewed slot is fixed but its recipe can be
        # different from the last export. _room must match the exact expected name.
        if trade or not p.growth_multi:
            require(current == ["龙门币" if trade else product], "本号布局中的配方不匹配。")
        s.home()
        base.enter()
        page = base_special.read(base)
        _stock(base, page)
        label = "贸易站" if trade else "制造站"
        labels = [t for t, _, _ in page.words if re.fullmatch(label + "[1-9]", t)]
        if labels:
            point = page.label({label + str(station)}, FULL)
        else:
            bars = base_special.stations(page, trade)
            require(len(bars) == len(rooms), "总览与本号设施数量不符。")
            point = page.point(bars[station - 1])
        page = base_special.facility(base, page, point, label)
        yield base, page
    finally:
        s.step, s.daily_digest, s.base_period = old


def _stock(base, overview, cost=0):
    before, cap = base.drones
    count, capacity = base.reader.base(overview.frame.image)
    require(
        0 <= count <= capacity == cap <= 200
        and (count == before - cost if cost else count >= before),
        "无人机容量或扣减与本次操作不符。",
    )
    base.drones = [count, cap]


def _room(page, station, product, *, multi=False):
    trade = product == TRADE
    label = "贸易站" if trade else "制造站"
    rooms = [t for t, _, _ in page.words if re.fullmatch("(?:贸易站|制造站)[1-9]", t)]
    text = "".join(t for t, _, _ in page.words if not (multi and not trade and t == "更换配方"))
    require(
        rooms == [label + str(station)]
        and "进驻总览" not in page.text
        and not page.popup()
        and not any(token in text for token in FORBIDDEN),
        "设施、编号或当前操作范围无法核实。",
    )
    page.back()
    if product in income_policy.CHIPS:
        require(
            multi
            and not any(
                page.visible(name)
                for name in base_special.PRODUCTS.values()
                if name in page.templates
            ),
            "双芯片配方与站点标识冲突。",
        )
    else:
        page.control(base_special.PRODUCTS[income_policy.category(product)])
    products = [
        t
        for t, _, _ in page.words
        if (
            t in income_policy.PRODUCTS
            or "作战记录" in t
            or "双芯片" in t
            or "商法" in t
            or "芯片" in t
            and product not in income_policy.CHIPS
        )
    ]
    require(products == [product], "当前配方或订单类型与缺口不符。")


def _rate(page):
    rates = [t for t, _, _ in page.words if "效率" in t]
    efficiency = None
    if len(rates) == 1:
        rate = re.fullmatch(
            r"(?:生产|制造|订单获取|订单|贸易)?效率(?:加成)?:?\+([0-9]{1,3}(?:\.[0-9]+)?)%",
            rates[0],
        )
        if rate:
            efficiency = float(rate[1])
    # Each drone contributes 180 seconds of base work. Round up actual seconds
    # saved so a partial final unit cannot justify an extra drone.
    boost = math.ceil(18000 / (100 + (efficiency or 0)))
    if "每架" in page.text:
        boost = int(page.single(FULL, r"每架(?:无人机)?加速:?([1-9][0-9]{0,2})秒", "单架加速")[1])
        require(boost <= 180, "单架加速时长异常。")
    return efficiency, boost


def _refill_off(page):
    values = [(t, x, y) for t, x, y in page.words if "补货" in t]
    if len(values) != 1:
        return False
    text, x, y = values[0]
    if text == "自动补货":
        values = [t for t, a, b in page.words if 0 < a - x <= 175 and abs(y - b) <= 16]
        if len(values) != 1:
            return False
        text += values[0]
    return bool(growth_factory.AUTO_OFF.fullmatch(text))


def _observe(page, base, station, product):
    multi = base.policy.growth_multi
    _room(page, station, product, multi=multi)
    efficiency, boost = _rate(page)
    remaining = growth_factory.FactoryPage.countdown(page)
    result = {
        "station": station,
        "product": product,
        "remaining": remaining,
        "drones": base.drones[0],
        "capacity": base.drones[1],
        "efficiency": efficiency,
        "boost_seconds": boost,
        "idle": False,
        "queue": 0,
        "gold": 0,
        "income": 0,
        "money": None,
        "gold_stock": None,
    }
    if multi:
        if "设施等级" in page.text:
            require(
                page.field(FULL, "设施等级", "设施等级") == base.checked_level,
                "站点等级与已核实布局不符。",
            )
        staff = [m for text, _, _ in page.words if (m := growth_factory.STAFF.fullmatch(text))]
        require(len(staff) <= 1, "进驻人数有冲突。")
        if staff:
            require(int(staff[0][1]) <= int(staff[0][2] or 3), "进驻人数超过工位容量。")
        result.update(
            factory_level=base.checked_level, staffed=int(staff[0][1]) > 0 if staff else None
        )
    if product == TRADE:
        ready = page.field(FULL, r"(?:待交付|可交付)(?:订单)?(?:数量)?", "待交付数量")
        result.update(
            ready=ready,
            money=page.field(FULL, r"(?:当前|持有|库存)?龙门币(?:余额|库存)?", "龙门币余额"),
            gold_stock=page.field(FULL, r"(?:持有赤金|赤金库存|当前赤金|库存赤金)", "赤金库存"),
        )
        if ready:
            result.update(
                gold=page.field(
                    FULL, r"(?:本单|订单)?(?:所需赤金|消耗赤金|赤金需求)", "本单赤金需求"
                ),
                income=page.field(
                    FULL, r"(?:本单|订单)?(?:获得龙门币|龙门币收益|应收龙门币)", "本单应收龙门币"
                ),
            )
            require(result["income"] > 0, "当前订单收益未核实。")
            if remaining is None:
                result["remaining"] = 0
        return result
    queue = page.field(FULL, r"(?:生产队列|当前队列|队列数量)", "生产队列")
    ready = page.field(FULL, r"(?:待收取|待领取)(?:数量)?", "待收取数量")
    states = [
        t
        for t, _, _ in page.words
        if t in (growth_factory.IDLE | growth_factory.RUNNING | growth_factory.READY)
    ]
    require(len(states) == 1, "无法唯一核实当前生产状态。")
    idle = states[0] in growth_factory.IDLE
    running = states[0] in growth_factory.RUNNING
    require(
        (idle and queue == ready == 0 and remaining is None)
        or (running and queue > 0)
        or (not idle and not running and ready > 0 and remaining is None),
        "生产队列、产出与当前状态矛盾。",
    )
    result.update(
        ready=ready, queue=queue, idle=idle, running=running, refill_off=_refill_off(page)
    )
    if not running:
        result["remaining"] = 0
    return result


def _leave(base, page, data, cost=0):
    overview = base_special.return_map(base, page)
    _stock(base, overview, cost)
    base.leave(overview.frame.image)
    base.live.home()
    base.check()
    data["drones"] = base.drones[0]


def inspect(s: LiveSession, station: int, product: str) -> dict:
    """No journal claim or stock mutation. Return only observations from the bound room."""
    with _session(s, station, product, "base_collect") as (base, page):
        observed = _observe(page, base, station, product)
        _leave(base, page, observed)
        s.income_observed = observed
        return observed


def _production(page, job, *, multi=False):
    _room(page, job["station"], job["product"], multi=multi)
    staff = page.single(FULL, growth_factory.STAFF, "生产进驻人数")
    require(
        0 < int(staff[1]) <= int(staff[2] or 3)
        and _refill_off(page)
        and not any(t in page.text for t in ("消耗", "所需材料", "费用", "未进驻", "取消", "中止"))
        and all("确认" not in t or t in growth_factory.START for t, _, _ in page.words),
        "生产人数、费用或自动补货状态无法核实。",
    )
    return page.field(BODY, r"(?:生产|制造|订单)数量", "本次生产数量")


def _adjust(base, page, job):
    """Set the exact approved amount, with a read-back after each single +/-."""
    drone = job["kind"] == "accelerate"
    region = (250, 265, 917, 414) if drone else BODY
    wanted = job["quantity"]

    def read_count(current):
        if drone:
            require(not any(t in current.text for t in FORBIDDEN), "无人机面板出现其他操作。")
            return base_special.amount(current)
        return _production(current, job, multi=base.policy.growth_multi)

    count = read_count(page)
    require(0 <= count <= (200 if drone else 99), "面板数量异常。")
    delta = 1 if count < wanted else -1
    for _ in range(abs(wanted - count)):
        require(not base.live.finish_requested(), "已请求停止，未确认生产或加速。")
        button = page.label({"+"} if delta > 0 else {"-", "−"}, region)
        page = tap(base, page, button, modal=True, wait=0.45)
        count += delta
        require(read_count(page) == count, "数量调整与计划不符，未确认。")
    return page


def _recipe_view(page, station, *, confirm=False):
    rooms = [t for t, _, _ in page.words if re.fullmatch("(?:贸易站|制造站)[1-9]", t)]
    text = "".join(t for t, _, _ in page.words if not (confirm and t in APPLY_RECIPE))
    require(
        rooms == [f"制造站{station}"]
        and not page.popup()
        and not any(
            t in text
            for t in (
                *FORBIDDEN,
                "确认",
                "立即",
                "费用",
                "消耗",
                "购买",
                "中止",
                "加速",
                "未解锁",
                "锁定",
                "不可选",
                "停止生产",
                "生产数量",
                "制造数量",
            )
        )
        and not any(t in growth_factory.START | growth_factory.COLLECT for t, _, _ in page.words),
        "配方页站号、费用或操作范围不符，未切换。",
    )
    if not confirm:
        page.label({"选择配方", "选择生产配方", "生产配方"}, (0, 0, 1280, 190))


def _recipe_change(base, page, job, observed):
    """Select a recipe only. Production and its material bill are separate grants."""
    station, previous, product = job["station"], job["previous"], job["product"]
    require(
        job["kind"] == "restore" or observed.get("staffed") is True,
        "未核实制造站有干员进驻，不切换生产配方。",
    )
    require(
        observed["idle"]
        and observed["refill_off"]
        and not observed["ready"]
        and not observed["queue"]
        and not any(t in growth_factory.COLLECT for t, _, _ in page.words),
        "制造站有订单、待收成品或未关闭自动补货，不能切换配方。",
    )
    menu = tap(base, page, page.label(RECIPES, BODY), modal=True)
    _recipe_view(menu, station)
    if not any(t == product for t, _, _ in menu.inside(BODY)):
        category = (
            {"芯片", "芯片类", "双芯片"}
            if product in growth_factory.PACKS
            else {"贵金属", "基础材料"}
            if product == "赤金"
            else {"作战记录"}
        )
        menu = tap(base, menu, menu.label(category, BODY), modal=True)
        _recipe_view(menu, station)
    bill = tap(base, menu, menu.label({product}, BODY), modal=True)
    _recipe_view(bill, station, confirm=True)
    source = bill.single(BODY, r"(?:原|当前)(?:生产)?配方:?(.+)", "原配方")
    destination = bill.single(BODY, r"(?:新|目标)(?:生产)?配方:?(.+)", "目标配方")
    require(
        source[1] == previous
        and destination[1] == product
        and _refill_off(bill)
        and [
            t
            for t, _, _ in bill.words
            if t in (growth_factory.IDLE | growth_factory.RUNNING | growth_factory.READY)
        ]
        == ["空闲"]
        and bill.field(FULL, r"(?:生产队列|当前队列|队列数量)", "生产队列") == 0
        and bill.field(FULL, r"(?:待收取|待领取)(?:数量)?", "待收取数量") == 0
        and sum(t in APPLY_RECIPE for t, _, _ in bill.words) == 1,
        "切换确认前配方、队列或自动补货状态变化，未提交。",
    )
    return (
        bill,
        bill.label(APPLY_RECIPE, ACTION),
        {
            "previous": previous,
            "idle": True,
            "queue": 0,
            "ready": 0,
            "refill_off": True,
        },
    )


def _prepare(base, page, job, observed):
    kind, qty = job["kind"], job["quantity"]
    if kind in income_policy.CHANGE:
        return _recipe_change(base, page, job, observed)
    if kind == "orders":
        require(
            observed["ready"] >= 1
            and observed["gold"] == job["gold"]
            and observed["income"] == job["income"]
            and sum(t in DELIVER for t, _, _ in page.words) == 1,
            "订单、单笔赤金需求或应收龙门币已变化，未交付。",
        )
        facts = {k: observed[k] for k in ("money", "gold_stock", "gold", "income")}
        return page, page.label(DELIVER, BODY), {**facts, "trade_checked": True}
    if kind == "harvest":
        require(
            observed["ready"] == qty
            and observed["refill_off"]
            and sum(t in growth_factory.COLLECT for t, _, _ in page.words) == 1,
            "待收取数量或自动补货状态与本次计划不符。",
        )
        details = {"ready": qty, "refill_off": True}
        if base.policy.growth_multi:
            details["queue"] = observed["queue"]
        return page, page.label(growth_factory.COLLECT, ACTION), details
    if kind == "produce":
        require(
            observed["idle"]
            and observed["refill_off"]
            and not any(t in growth_factory.COLLECT for t, _, _ in page.words),
            "制造站非空闲、尚有产物或自动补货未关闭。",
        )
        if not any(t in growth_factory.START for t, _, _ in page.words):
            page = tap(base, page, page.label({"安排生产", "生产计划"}, BODY), modal=True)
        page = _adjust(base, page, job)
        final = _observe(page, base, job["station"], job["product"])
        require(
            final["idle"] and sum(t in growth_factory.START for t, _, _ in page.words) == 1,
            "生产提交前未核实空闲站点或唯一入口。",
        )
        return page, page.label(growth_factory.START, ACTION), {"idle": True, "refill_off": True}
    started = time.monotonic()
    require(
        not observed["ready"]
        and observed["remaining"]
        and (qty - 1) * observed["boost_seconds"] < observed["remaining"],
        "未核实当前单批剩余时间或加速超过所需数量。",
    )
    button = page.control(base_special.assist(job["product"]))
    page = _adjust(base, tap(base, page, button, modal=True), job)
    facts = {
        "before": observed["drones"],
        "cost": base_special.amount(page),
        "remaining": observed["remaining"] - math.ceil(time.monotonic() - started),
        "boost_seconds": observed["boost_seconds"],
    }
    return page, base_special.drone_button(page), facts


def _receipt(base, page, job):
    page.label({"获得物资", "获得物品", "获得道具"}, (0, 0, 1280, 350))
    outputs = [
        t
        for t, _, _ in page.words
        if "芯片" in t or "作战记录" in t or "赤金" in t or re.search(r"[×X][0-9]", t)
    ]
    require(
        len(outputs) == 1
        and re.fullmatch(re.escape(job["product"]) + r"[×X]" + str(job["quantity"]), outputs[0])
        and not any(t in page.text for t in FORBIDDEN)
        and all("点击空白" in t for t, _, _ in page.inside((570, 590, 710, 670))),
        "本次收取回执与品种或数量不一致，请核实。",
    )
    return tap(base, page, page.xy(640, 630))


def apply(s: LiveSession, job: dict) -> bool:
    """Re-read before claiming. Never retry a claimed action, even on failed return home."""
    s.income_observed = None
    require(
        income_policy.valid_job(job) and income_policy.permitted(s.account.autopilot.daily, job),
        "基建产出计划无效或站点及配方未获授权。",
    )
    job = dict(job)
    kind, station, product = job["kind"], job["station"], job["product"]
    step = "base_drone" if kind == "accelerate" else "base_collect"
    target = income_policy.target(job)
    expected = job.get("previous", product)
    with _session(s, station, expected, step) as (base, page):
        observed = _observe(page, base, station, expected)
        page, button, details = _prepare(base, page, job, observed)
        facts = {
            "income_job": job,
            "kind": kind,
            "templates": s.growth_binding["income"],
            "game_day": base.day,
            "period": base.period,
            **({"multi": True} if base.policy.growth_multi else {}),
            **details,
        }
        base.check()
        require(
            base.identified
            and not s.pending
            and not s.finish_requested()
            and income_policy.allowed(base.policy, base.usage, step, target, facts),
            "超过当前班次、库存保留量或本号基建额度，未提交。",
        )
        s.begin(target, facts)
        page = tap(base, page, button, wait=3.5)
        if kind == "harvest":
            page = _receipt(base, page, job)
        after = _observe(page, base, station, product)
        _leave(base, page, after, details.get("cost", 0))
        evidence = {"kind": kind, "station": station, "product": product, "home": True}
        if kind == "accelerate":
            evidence.update(
                confirmed=True,
                before=observed["drones"],
                cost=details["cost"],
                after=after["drones"],
            )
        elif kind == "orders":
            evidence.update(
                after=after["money"],
                gold_after=after["gold_stock"],
                income=after["money"] - observed["money"],
            )
        elif kind == "harvest":
            evidence.update(received=job["quantity"], ready=after["ready"])
        elif kind in income_policy.CHANGE:
            evidence.update(previous=expected)
            evidence.update({k: after[k] for k in ("idle", "ready", "queue", "refill_off")})
        else:
            evidence.update({k: after[k] for k in ("running", "ready", "queue", "refill_off")})
        require(
            income_policy.settled(step, target, facts, evidence), "基建产出结果不符，请人工核实。"
        )
        s.verified(evidence)
        s.income_observed = after
        return True

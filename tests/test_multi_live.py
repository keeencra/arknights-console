"""Scoped synthetic RIIC maps, isolated station bills and recipe receipts."""

import pytest
import test_base_daily as daily
import test_growth_factory as chips
import test_income_live as live
import test_riic_adjust as adjust

from core.automation import base_daily, base_policy, growth_factory, income_live, income_policy
from core.automation.session import ActionBlocked
from core.config import DailyPolicy

GOLD = "赤金"
RECORD = "中级作战记录"
TRADE = "龙门商法"
MULTI = {
    **live.POLICY,
    "growth_multi": True,
    "growth_factories": [1, 2],
    "growth_trades": [1, 2],
    "growth_products": [RECORD],
}
CHIPS = {**MULTI, "growth_special": True, "growth_factory": True, "growth_station": 1}


@pytest.fixture(autouse=True)
def synthetic(monkeypatch):
    monkeypatch.setattr(income_live, "IncomeBase", lambda session: session.base)


def change(kind="switch", previous=GOLD, product=RECORD):
    return {**live.job(kind, product, 1), "previous": previous}


def room(product, *extra, **opts):
    if product in growth_factory.PACKS:
        return daily.screen(
            "制造站1",
            product,
            "空闲",
            "生产队列0",
            "待收取0",
            "进驻人数1",
            "自动补货关闭",
            *extra,
            pics={"Return": (32, 15)},
        )
    return live.factory(*extra, product=product, **opts)


def frames(previous=GOLD, product=RECORD, *, current=None, selected=None, bill=None, after=None):
    return [
        current or room(previous, ("选择配方", 1000, 555)),
        daily.screen("制造站1", "选择配方", (selected or product, 630, 365)),
        bill or confirmation(previous, product),
        after or room(product),
        daily.hub(),
    ]


def confirmation(previous=GOLD, product=RECORD, *extra, refill="关闭"):
    return daily.screen(
        "制造站1",
        "空闲",
        "生产队列0",
        "待收取0",
        "自动补货" + refill,
        "原配方:" + previous,
        "目标配方:" + product,
        ("确认切换配方", 935, 560),
        *extra,
    )


@pytest.mark.parametrize("destination", [RECORD, chips.PRODUCT])
def test_verified_change_and_restore_with_a_stale_export(destination):
    first = live.Session(*frames(product=destination), **CHIPS)
    assert income_live.apply(first, change(product=destination))
    assert first.base.usage["switch_rooms"] == [1]
    assert first.outcomes[0][1]["previous"] == GOLD
    assert first.income_observed["product"] == destination
    assert not first.base.usage["supply"] and "produced" not in first.base.usage
    # The cloud layout still says gold. The actual recipe and the prior receipt
    # are what identify the current station while the original is being restored.
    second = live.Session(*frames(destination, GOLD), **CHIPS)
    second.base.usage = first.base.usage
    assert income_live.apply(second, change("restore", destination, GOLD))
    assert second.base.usage["restore_rooms"] == [1] and second.income_observed["product"] == GOLD
    assert second.outcomes[0][1]["home"] and second.step == "growth_sanity"
    _, name, facts = first.claims[0]
    assert not base_policy.allowed(
        first.base.policy, second.base.usage, "base_collect", name, facts
    )
    assert not base_policy.settled(
        "base_collect", name, facts, {**first.outcomes[0][1], "queue": 1}
    )


@pytest.mark.parametrize(
    "bad", ["busy", "ready", "refill", "level", "manual", "locked", "cost", "quantity", "target"]
)
def test_switch_never_spends_or_replaces_an_unexpected_recipe(bad):
    initial = {
        "busy": live.factory(queue=1),
        "ready": live.factory(ready=1),
        "refill": live.factory(refill="开启"),
        "manual": live.factory(product="初级作战记录"),
        "level": live.factory("设施等级3"),
    }
    extra = {"locked": "未解锁", "cost": "消耗龙门币", "quantity": "生产数量1"}.get(bad)
    bill = confirmation(
        GOLD, "初级作战记录" if bad == "target" else RECORD, *([extra] if extra else [])
    )
    s = live.Session(*frames(current=initial.get(bad), bill=bill), **MULTI)
    with pytest.raises(ActionBlocked):
        income_live.apply(s, change())
    assert not s.pending and not s.claims and s.step == "growth_sanity"


@pytest.mark.parametrize("bad", ["station", "product", "never_enabled", "chip", "same", "quantity"])
def test_scope_before_room_access(bad):
    options = MULTI | {"growth_multi": bad != "never_enabled"}
    task = change(product=chips.PRODUCT if bad == "chip" else RECORD)
    if bad == "station":
        task["station"] = 3
    if bad == "product":
        options["growth_products"] = []
    if bad == "same":
        task["previous"] = task["product"]
    if bad == "quantity":
        task["quantity"] = 2
    s = live.Session(**options)
    with pytest.raises(ActionBlocked):
        income_live.apply(s, task)
    assert not s.claims and not s.base.enter.called


def test_post_switch_recipe_mismatch_is_pending():
    s = live.Session(*frames(after=live.factory(product=GOLD)), **MULTI)
    with pytest.raises(ActionBlocked):
        income_live.apply(s, change())
    assert s.pending and len(s.claims) == 1 and not s.outcomes and s.income_observed is None


def test_switch_requires_a_confirmed_worker_before_opening_the_recipe_menu():
    empty = room(GOLD, ("选择配方", 1000, 555))
    empty.lines[:] = [row for row in empty.lines if row["text"] != "进驻人数1"]
    s = live.Session(*frames(current=empty), **MULTI)
    with pytest.raises(ActionBlocked, match="进驻"):
        income_live.apply(s, change())
    assert not s.claims and not s.pending


def test_chip_inspection_reads_occupancy_and_room_grade():
    s = live.Session(room(chips.PRODUCT, "设施等级2"), daily.hub(), **CHIPS)
    observed = income_live.inspect(s, 1, chips.PRODUCT)
    assert observed["factory_level"] == 2 and observed["staffed"] and observed["idle"]
    assert observed["product"] == chips.PRODUCT and not s.claims


def test_independent_daily_drone_allocation_and_shift_caps():
    policy = DailyPolicy(**(MULTI | {"drone_limit": 7, "growth_products": []}))
    usage = base_policy.initial()

    def allowed(job, **values):
        step = "base_drone" if job["kind"] == "accelerate" else "base_collect"
        facts = {
            "kind": job["kind"],
            "period": usage["period"],
            "multi": True,
            "income_job": job,
            **values,
        }
        ok = base_policy.allowed(policy, usage, step, income_policy.target(job), facts)
        if ok:
            base_policy.record(usage, step, facts)
        return ok

    for pos in (1, 2):
        harvest = live.job("harvest") | {"station": pos}
        assert allowed(harvest, ready=2, refill_off=True)
        assert not allowed(harvest, ready=2, refill_off=True)
        order = live.job("orders", TRADE, 1, 2, 1000) | {"station": pos}
        quote = {"money": 0, "gold": 2, "income": 1000, "gold_stock": 8, "trade_checked": True}
        assert allowed(order, **quote)
        assert not allowed(order, **quote)
    assert usage["supply"] == ["harvest", "orders"]
    assert usage["harvest_rooms"] == usage["order_rooms"] == [1, 2]
    assert allowed(live.job("produce"), idle=True, refill_off=True)
    facts = {"remaining": 1800, "boost_seconds": 180, "before": 50}
    assert allowed(live.job("accelerate", RECORD, 4), cost=4, **facts)
    assert not allowed(live.job("accelerate", GOLD, 1), cost=1, **facts)
    assert not allowed(live.job("accelerate", TRADE, 4), cost=4, **facts)
    assert allowed(live.job("accelerate", TRADE, 3), cost=3, **facts)
    assert usage["drones"] == 7 and usage["drone_rooms"] == ["制造站1", "贸易站1"]


def test_multi_digest_keeps_station_identity_but_not_current_recipe(tmp_path, monkeypatch):
    from core.services import base_income

    monkeypatch.setattr(base_daily, "find_spec", lambda _: True)
    box, snap, _ = adjust.sample.__wrapped__()
    monkeypatch.setattr(base_daily, "local_roster", lambda *_: (snap, box))
    monkeypatch.setattr(base_income, "current_layout", lambda account, data, snapshot: snapshot)
    account = daily.config(tmp_path, **MULTI).accounts[0]
    initial = income_live.binding(account, tmp_path)
    snap["rooms"][1]["product"] = RECORD
    assert income_live.binding(account, tmp_path) == initial
    snap["rooms"][1]["level"] = 2
    assert income_live.binding(account, tmp_path) != initial


def dual_session(*, station=2, first=chips.PRODUCT, last=chips.PRODUCT):
    route = chips.route(station=station)
    for frame, product in ((route[1], first), (route[-3], last)):
        frame.lines.append({"text": product, "x": 760, "y": 242, "w": 168, "h": 22})
    s = chips.session(route)
    s.account.autopilot.daily = DailyPolicy(**CHIPS)
    s.growth_binding = {"income": "test"}
    return s


def test_single_chip_order_at_second_approved_station_keeps_the_exact_recipe():
    s = dual_session()
    chips.submit(s, station=2)
    assert s.factory_product == chips.PRODUCT
    assert len(s.claims) == 1 and s.actions.count(chips.COLLECT) == 1
    assert not s.outcomes  # The caller still must verify the warehouse.


@pytest.mark.parametrize("case", ["before", "after", "unapproved"])
def test_chip_order_rejects_manual_changes(case):
    station = 3 if case == "unapproved" else 2
    s = dual_session(
        station=station,
        first=GOLD if case == "before" else chips.PRODUCT,
        last=GOLD if case == "after" else chips.PRODUCT,
    )
    with pytest.raises(ActionBlocked):
        chips.submit(s, station=station)
    assert len(s.claims) == int(case == "after") and s.factory_product is None

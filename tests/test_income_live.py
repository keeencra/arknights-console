"""Synthetic 1080p supply rooms. Nothing contacts a device, MAA or a linked account."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_base_daily as daily
import test_battles as battle
import test_riic_adjust as adjust

from core.automation import (
    base_daily,
    base_policy,
    base_special,
    daily_policy,
    income_live,
    income_policy,
)
from core.automation.ledger import Ledger, identity
from core.automation.session import ActionBlocked
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.services.briefing import account_briefing

TRADE = "龙门商法"
RECORD = "中级作战记录"
POLICY = dict(
    growth_sanity=True,
    sanity_clear=True,
    material_mode="growth",
    growth_resources=True,
    material_farm=True,
    growth_income=True,
    base_collect=True,
    deliver_orders=True,
    growth_production_limit=5,
    growth_gold_reserve=5,
    **daily.DRONE,
)


def job(kind, product="赤金", quantity=2, gold=0, income=0):
    return {
        "kind": kind,
        "product": product,
        "station": 1,
        "quantity": quantity,
        "gold": gold,
        "income": income,
    }


def test_briefing_preserves_receipts_and_daily_totals_without_exposing_extra_fields(tmp_path):
    account = battle.Session().account
    account.autopilot.expected_uid = "12345678"
    ledger = Ledger(tmp_path)
    now = datetime(2026, 10, 17, 7, tzinfo=UTC)
    rows = [
        (job("produce", quantity=3), {"queue": 3}, "verified", now - timedelta(hours=8)),
        (job("produce", RECORD), {"queue": 2}, "verified", now),
        (job("orders", TRADE, 1, 3, 1500), {"gold_after": 7, "income": 1500}, "verified", now),
        (job("harvest", RECORD), {"received": 2}, "verified", now),
        (job("accelerate"), {"after": 78}, "verified", now),
        ({**job("produce"), "unexpected": "secret"}, {}, "pending", now),
    ]
    with ledger._open(write=True) as db:
        for index, (task, result, outcome, at) in enumerate(rows):
            kind = task["kind"]
            step = "base_drone" if kind == "accelerate" else "base_collect"
            facts = {
                "income_job": task,
                "kind": kind,
                "period": base_policy.period(at),
                "private": "secret",
            }
            if kind == "accelerate":
                facts.update(before=80, cost=2)
            db.execute(
                """INSERT INTO actions(id,account_id,owner,step,target,game_day,created_at,
                    facts,outcome,resolved_at,evidence) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    str(index),
                    account.id,
                    identity(account),
                    step,
                    income_policy.target(task),
                    game_date(at),
                    at.isoformat(),
                    json.dumps(facts),
                    outcome,
                    at.isoformat() if result else None,
                    json.dumps({"kind": kind, **result, "raw": "secret"}),
                ),
            )
    brief = account_briefing(account, tmp_path, now=now)
    usage = brief["daily"]["usage"]["base"]
    assert usage["produced"] == 5 and usage["production_rooms"] == [1] and usage["drones"] == 2
    receipts = brief["review"]["receipts"]
    assert "secret" not in str(receipts) and "income_job" not in receipts[0]["facts"]
    for receipt, (task, evidence, _, _) in zip(reversed(receipts[1:]), rows[:-1], strict=True):
        assert receipt["facts"]["income_job"] == task
        assert receipt["facts"]["kind"] == task["kind"]
        assert receipt["evidence"] == {"kind": task["kind"], **evidence}


def trade(*extra, ready=1, gold=3, stock=10, money=60, income=1500):
    fields = [f"消耗赤金{gold}", f"获得龙门币{income}", ("交付本单", 880, 510)] if ready else []
    return daily.screen(
        "贸易站1",
        TRADE,
        f"待交付订单{ready}",
        f"龙门币{money}",
        f"赤金库存{stock}",
        *fields,
        *extra,
        pics={
            "Return": (32, 15),
            base_special.PRODUCTS[TRADE]: (980, 567),
            "DroneAssistTrade": (350, 467),
        },
    )


def factory(*extra, product="赤金", ready=0, queue=0, refill="关闭", station=1):
    step = "生产中" if queue else "生产完成" if ready else "空闲"
    return daily.screen(
        f"制造站{station}",
        product,
        step,
        f"生产队列{queue}",
        f"待收取{ready}",
        "进驻人数1",
        f"自动补货{refill}",
        *extra,
        pics={
            "Return": (32, 15),
            "DroneAssistMfg": (1187, 523),
            base_special.PRODUCTS[income_policy.category(product)]: (1065, 225),
        },
    )


class Session(battle.Session):
    def __init__(self, *frames, product="赤金", **options):
        super().__init__(daily.hub(trade=product == TRADE), *frames)
        self.account.autopilot.daily = DailyPolicy(**{**POLICY, **options})
        self.step, self.daily_digest, self.base_period = "growth_sanity", "old", ""
        self.growth_binding = {"income": "digest"}
        self.finish_requested = lambda: False
        self.pending = False
        _, snap, _ = adjust.sample.__wrapped__()
        snap["rooms"] = [r for r in snap["rooms"] if r["product"] != "基础作战记录"]
        if product != TRADE:
            snap["rooms"][1]["product"] = product
        self.base = SimpleNamespace(
            live=self,
            snapshot=snap,
            policy=self.account.autopilot.daily,
            day=game_date(),
            usage=base_policy.initial(),
            period=base_policy.period(),
            reader=daily.Reader(None),
            templates={k: image.convert("L") for k, image in daily.PICS.items()},
            identified=True,
            drones=[80, 200],
            check=Mock(),
            enter=Mock(),
            leave=Mock(),
        )

    def begin(self, target, facts):
        assert self.daily_digest == facts["templates"] == "digest"
        daily_policy.authorize(
            self.base.policy,
            {"base": self.base.usage},
            game_date(),
            self.step,
            target,
            facts,
        )
        base_policy.record(self.base.usage, self.step, facts)
        super().begin(target, facts)
        self.pending = True

    def verified(self, evidence):
        assert self.pending and self.home.call_count == 2
        assert daily_policy.settled(self.step, *self.claims[0][1:], evidence)
        super().verified(evidence)
        self.pending = False


@pytest.fixture(autouse=True)
def simulated(monkeypatch):
    monkeypatch.setattr(income_live, "IncomeBase", lambda session: session.base)


def test_layout_and_templates_bound_for_both_actions(tmp_path, monkeypatch):
    monkeypatch.setattr(base_daily, "find_spec", lambda _: True)
    box, snap, _ = adjust.sample.__wrapped__()
    monkeypatch.setattr(base_daily, "local_roster", lambda *_: (snap, box))
    account = daily.config(tmp_path, **POLICY).accounts[0]
    digest = income_live.binding(account, tmp_path)
    assert digest == base_daily.inputs(account, tmp_path, "base_drone", linked=True)[0]
    snap["rooms"][1]["product"] = RECORD
    assert digest != income_live.binding(account, tmp_path)


def test_inspection_is_read_only_and_returns_actual_amount_and_rate():
    s = Session(
        factory("生产效率+50%", "剩余时间00:05:19", queue=4, ready=2),
        daily.hub(81),
        base_drone=False,
        growth_production_limit=0,
    )
    s.base.templates = {name: s.base.templates[name] for name in ("Return", base_special.PRODUCTS["赤金"])}
    obs = income_live.inspect(s, 1, "赤金")
    assert (obs["efficiency"], obs["boost_seconds"], obs["remaining"]) == (50, 120, 319)
    assert (obs["ready"], obs["queue"], obs["drones"], obs["capacity"]) == (2, 4, 81, 200)
    assert not s.claims and s.home.call_count == 2 and s.step == "growth_sanity"


def test_harvest_exact_record_only():
    s = Session(
        factory(("收取产物", 900, 535), product=RECORD, ready=2),
        daily.screen("获得物资", RECORD + "×2"),
        factory(product=RECORD),
        daily.hub(),
        product=RECORD,
    )
    assert income_live.apply(s, job("harvest", RECORD))
    assert s.outcomes[0][1]["received"] == 2 and s.income_observed["ready"] == 0
    assert s.base.usage["supply"] == ["harvest"] and s.daily_digest == "old"


@pytest.mark.parametrize("price", [0, 3])
def test_only_priced_single_order_and_both_balances(price):
    s = Session(
        trade(gold=price),
        trade(ready=0, money=1560, stock=10 - price),
        daily.hub(trade=True),
        product=TRADE,
    )
    task = job("orders", TRADE, 1, price, 1500)
    assert income_live.apply(s, task)
    assert s.claims[0][2]["income_job"] == task and s.claims[0][2]["gold"] == price
    assert s.outcomes[0][1]["income"] == 1500 and s.base.usage["supply"] == ["orders"]


@pytest.mark.parametrize("variant", ["bulk", "reserve", "price", "income", "disabled", "duplicate"])
def test_orders_reject_bulk_mismatch_and_unapproved_actions(variant):
    extra = {"bulk": ["一键交付"], "duplicate": ["消耗赤金3"]}.get(variant, [])
    s = Session(
        trade(
            *extra,
            stock=7 if variant == "reserve" else 10,
            gold=4 if variant == "price" else 3,
            income=1200 if variant == "income" else 1500,
        ),
        product=TRADE,
        deliver_orders=variant != "disabled",
    )
    with pytest.raises(ActionBlocked):
        income_live.apply(s, job("orders", TRADE, 1, 3, 1500))
    assert not s.claims and not s.income_observed and s.daily_digest == "old"


@pytest.mark.parametrize("wrong", ["gold", "income", "home"])
def test_post_commit_uncertainty_stays_pending(wrong):
    s = Session(
        trade(),
        trade(
            ready=0, stock=6 if wrong == "gold" else 7, money=1561 if wrong == "income" else 1560
        ),
        daily.hub(trade=True),
        product=TRADE,
    )
    if wrong == "home":
        s.home.side_effect = [None, ActionBlocked("UID")]
    with pytest.raises(ActionBlocked):
        income_live.apply(s, job("orders", TRADE, 1, 3, 1500))
    assert len(s.claims) == 1 and s.pending and not s.outcomes and not s.income_observed


def test_produce_adjusted_queue_and_shift_daily_limits():
    start = ("开始生产", 1050, 560)
    s = Session(
        factory("生产数量1", start, ("+", 780, 335)),
        factory("生产数量2", start),
        factory("剩余时间00:32:01", queue=2),
        daily.hub(),
    )
    assert income_live.apply(s, job("produce"))
    assert s.base.usage["produced"] == 2 and s.base.usage["production_rooms"] == [1]
    _, target, f = s.claims[0]
    assert not base_policy.allowed(s.base.policy, s.base.usage, "base_collect", target, f)
    usage = base_policy.initial()
    base_policy.record(usage, "base_collect", {**f, "period": "previous"})
    assert usage["produced"] == 2 and "production_rooms" not in usage
    assert base_policy.allowed(s.base.policy, usage, "base_collect", target, f)
    usage["produced"] = 4
    assert not base_policy.allowed(s.base.policy, usage, "base_collect", target, f)


@pytest.mark.parametrize(
    "change",
    [
        {"queue": 1},
        {"ready": 1},
        {"refill": "开启"},
        {"station": 2},
        {"product": RECORD},
    ],
)
def test_production_never_changes_recipe_or_existing_work(change):
    s = Session(factory("生产数量2", ("开始生产", 940, 568), **change))
    with pytest.raises(ActionBlocked):
        income_live.apply(s, job("produce"))
    assert not s.claims


def test_exact_drone_count_and_stock():
    s = Session(
        factory("每架无人机加速120秒", "剩余时间00:03:30", queue=2),
        daily.dialog(1, plus=True),
        daily.dialog(2),
        factory(ready=1, queue=1),
        daily.hub(78),
    )
    assert income_live.apply(s, job("accelerate"))
    assert s.base.usage["drones"] == 2 and s.income_observed["drones"] == 78
    assert s.claims[0][2]["boost_seconds"] == 120
    assert not base_policy.settled(
        "base_drone", "赤金", s.claims[0][2], {**s.outcomes[0][1], "home": False}
    )


@pytest.mark.parametrize("change", ["over", "reserve", "price", "stock", "missing"])
def test_no_blind_acceleration_or_replay(change):
    time = {"over": "剩余时间00:01:30", "missing": "未知"}.get(change, "剩余时间00:04:30")
    s = Session(
        factory(time, queue=3),
        daily.dialog(1, plus=True),
        daily.dialog(3 if change == "price" else 2),
        factory(ready=1, queue=2),
        daily.hub(77),
        drone_reserve=79 if change == "reserve" else 0,
    )
    with pytest.raises(ActionBlocked):
        income_live.apply(s, job("accelerate"))
    assert not s.outcomes and s.pending is (change == "stock")


def test_unlinked_or_finished_session_and_invalid_jobs_never_enter():
    s = Session()
    for bad in [
        job("produce", quantity=True),
        job("harvest", "作战记录"),
        job("orders", TRADE, 2, 3, 1500),
    ]:
        with pytest.raises(ActionBlocked):
            income_live.apply(s, bad)
    s.finish_requested = lambda: True
    with pytest.raises(ActionBlocked):
        income_live.apply(s, job("produce"))
    assert not s.base.enter.called and not s.claims

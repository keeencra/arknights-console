"""A public event never constitutes a grant or replaces a one-use inventory scan."""

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_growth_resources as res
import test_limited_activities as sample
from pydantic import ValidationError

from core.automation import (
    activity_cache,
    activity_policy,
    growth_calendar,
    growth_priority,
    growth_special,
    material_policy,
    rotation,
)
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date
from core.services import limited_activities

AUTO = {
    "growth_sanity": True, "sanity_clear": True, "growth_special": True, "growth_activity": True,
    "growth_event_price": 10, "growth_event_limit": 15, "growth_event_runs": 2,
    "material_craft": False, "growth_expand": False,
}
REGULAR = {"stage": "1-7", "cost": 6, "drops": ["固源岩组"]}


def event(name="固源岩组", pack=2, price=6):
    row = sample.event()
    row["stages"] = [sample.STAGE | {"drops": ["固源岩组"]}]
    row["offers"] = [{"name": name, "pack": pack, "stock": 3, "price": price}]
    return row


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()


def run(db, data, gap=3, *, now=sample.NOW, stock=None, spent=0, closed=(), **options):
    policy = AUTO | options
    p = res.account(**policy).autopilot.daily
    supply = res.supply(res.step({"30013": 3}), **policy)
    counts = dict.fromkeys(supply["names"], 0) | {"固源岩组": 3 - gap} | (stock or {})
    activity_cache.save(db, now, [data], "测试")
    report = material_policy.analyze(p, [REGULAR], counts, supply, now=now, db=db, closed=closed, spent=spent)
    job = growth_special.next_job(p, supply, report, counts, {"event": spent, "red": 0, "factory": 0})
    return report, job, growth_priority.pick(report, job, p)


def test_activity_pack_never_exceeds_need_and_real_expenditure_drops_the_offer(db):
    data = event()
    report, job, step = run(db, data)
    assert report["choice"]["activity_id"] == "0023" and job["gap"] == 3
    assert step == "growth_special" and job["activity"]["price"] == 6
    for opts in ({"gap": 1}, {"spent": 10}, {"closed": ("event:0023:固源岩组",)}, {"growth_event_price": 4}):
        report, job, step = run(db, data, **opts)
        assert job is None and step == "material_farm" and report["choice"]["stage"] == "FW-4"
    report, job, step = run(db, data, gap=0)
    assert not job and not step and not report["choice"] and not report["training"]["farm_gaps"]


def test_priority_and_missing_stock_cannot_be_overridden_by_an_event(db):
    p = res.account(**AUTO).autopilot.daily
    plan = res.supply(res.step({"30013": 3}, 2), res.step({"30023": 1}, 1), **AUTO)
    activity_cache.save(db, sample.NOW, [event()], "测试")
    static = [REGULAR, res.stage("1-8", "糖组")]
    for stock in ({"固源岩组": 0, "糖组": 0}, {"固源岩组": 0}):
        result = material_policy.analyze(p, static, stock, plan, now=sample.NOW, db=db)
        if len(stock) == 2:
            assert result["choice"]["stage"] == "1-8"
            job = growth_special.next_job(p, plan, result, stock, {"event": 0})
            assert job and growth_priority.pick(result, job, p) == material_policy.FARM
        else:
            assert not result["choice"] and not result["training"]["special"]


def test_ready_craft_and_pack_remainder(db):
    opts = {"material_craft": True, "growth_expand": True}
    result, _, step = run(db, event(), stock={"固源岩": 5, "龙门币": 10000}, **opts)
    assert result["next_craft"]["name"] == "固源岩组"
    assert result["training"]["special"][0]["gap"] == 2 and step == "material_craft"


def test_record_pack_price_and_xp_are_independent(db):
    p = res.account(**AUTO).autopilot.daily
    plan = res.supply(res.step({"exp": 3500}), **AUTO)
    activity_cache.save(db, sample.NOW, [event("中级作战记录", pack=3)], "测试")
    counts = dict.fromkeys(plan["names"], 0)
    result = material_policy.analyze(p, [], counts, plan, now=sample.NOW, db=db)
    assert result["training"]["special"][0]["gap"] == 3
    counts["高级作战记录"] = 1
    result = material_policy.analyze(p, [], counts, plan, now=sample.NOW, db=db)
    assert not result["training"]["special"]


@pytest.mark.parametrize(("minutes", "battle", "shop"), [
    (-11, True, True), (-10, False, True), (0, False, True), (7 * 24 * 60, False, False),
])
def test_battle_and_shop_deadlines_are_independent(db, minutes, battle, shop):
    data = event()
    now = datetime.fromisoformat(data["end"]) + timedelta(minutes=minutes)
    report, job, _ = run(db, data, now=now)
    assert bool(report["choice"].get("activity_id")) is battle
    assert bool(job) is shop
    if job:
        assert bool(job["activity"]["stages"]) is battle


def test_closed_zone_and_non_authorized_goods_do_not_create_a_job(db):
    data = event()
    data["stages"][0]["start"] = "2026-12-06T12:00:00+08:00"
    report, job, _ = run(db, data, growth_event_runs=0, growth_event_limit=0, growth_event_price=0)
    assert report["choice"] == REGULAR and not job
    assert report["deferred"] == [{"family": data["name"], "activity": True,
                                   "next_at": data["stages"][0]["start"]}]
    policy = res.account(**AUTO).autopilot
    policy.activity_shop_excluded = ["固源岩组"]
    policy.activity_shop_t4t5_whitelist = ["糖聚块"]
    names = ["固源岩组", "糖聚块", "异铁块", "寻访凭证", "家具零件", "龙门币"]
    assert activity_policy.authorized_items(policy, names) == ["糖聚块", "龙门币"]
    policy.activity_shop_names = ["糖聚块"]
    assert activity_policy.authorized_items(policy, names) == ["糖聚块"]


def test_new_currency_rechecks_only_own_event_and_preserves_sold_out(db):
    day = game_date()
    db.execute("CREATE TABLE actions(outcome)")
    job = {"activity": {"id": "0023"}, "name": "糖组"}
    for owner in ("a", "b"):
        growth_calendar.defer_offer(db, owner, day, job, False)
        growth_calendar.defer_offer(db, owner, day, job | {"name": "糖聚块"}, True)
    growth_calendar.recheck_balance(db, "a", day, "23")
    assert len(growth_calendar.closed(db, "a", day)) == 2
    growth_calendar.recheck_balance(db, "a", day, "0023")
    assert growth_calendar.closed(db, "a", day) == ("event:0023:糖聚块",)
    assert len(growth_calendar.closed(db, "b", day)) == 2


def test_explicit_red_purchases_are_never_reassigned_to_an_automatic_shop():
    policy = res.account(**AUTO, growth_red_items=["芯片助剂"], growth_red_limit=90).autopilot
    assert activity_policy.authorized_items(policy, ["芯片助剂", "模组数据块"]) == ["模组数据块"]


@pytest.mark.parametrize("change", [
    {"growth_activity": 1}, {"growth_sanity": False}, {"growth_special": False},
    {"growth_event_name": "其他"}, {"growth_event_items": ["模组数据块"]}, {"growth_event_limit": 0},
    {"growth_event_price": 0}, {"growth_event_runs": 1, "growth_event_price": 0, "growth_event_limit": 0},
])
def test_activity_always_requires_explicit_grants(change):
    assert not DailyPolicy().growth_activity
    with pytest.raises(ValidationError):
        res.account(**(AUTO | change))


@pytest.mark.parametrize("change", ["cid", "expired", "removed", "drop", "cost"])
def test_farm_and_medicine_revalidate_dynamic_candidates_in_transaction(db, monkeypatch, change):
    now = sample.NOW
    day = game_date()
    opts = AUTO | {"growth_event_runs": 0, "growth_event_limit": 0, "growth_event_price": 0}
    p = res.account(**opts).autopilot.daily
    plan = res.supply(res.step({"30013": 1}), **opts)
    data = event()
    monkeypatch.setattr(rotation, "utc_now", lambda: now)
    activity_cache.save(db, now, [data], "测试")
    token = material_policy.save_scan(db, "role", day, "digest", {"固源岩组": 0}, [REGULAR])
    facts = {"scan": token, "templates": "digest", "activity_id": "0023", "cost": 12}
    if change == "expired":
        now += timedelta(hours=6)
    elif change == "cid":
        facts["activity_id"] = "23"
    elif change == "removed":
        activity_cache.save(db, now, [], "已结束")
    else:
        data["stages"][0].update({"cost": 15} if change == "cost" else {"drops": ["糖组"]})
        activity_cache.save(db, now, [data], "资料变化")
    with pytest.raises(SafetyViolationError):
        material_policy.consume(db, "role", day, p, "FW-4", facts, plan, choices=[REGULAR])
    assert not material_policy.latest(db, "role")["used"]


def test_cache_rejects_invalid_sources_and_does_not_extend_on_failure(db):
    active = event()
    activity_cache.save(db, sample.NOW, [active], "测试")
    for row in (active | {"url": "https://example.org/0023"}, active | {"stages": [sample.STAGE | {"stage": "AP-5"}]},
                active | {"offers": active["offers"] * 2}):
        with pytest.raises(ValueError):
            activity_cache.save(db, sample.NOW, [row], "测试")
    activity_cache.save(db, sample.NOW + timedelta(hours=4), None, "网络失败")
    assert activity_cache.read(db, sample.NOW + timedelta(hours=6))["state"] == "stale"
    db.execute("UPDATE growth_activities SET payload=?", (json.dumps([{}]),))
    assert not activity_cache.read(db, sample.NOW)["events"]


def test_native_https_validation_keeps_limits_and_rejects_redirects(monkeypatch):
    monkeypatch.setenv("SystemRoot", str(Path.cwd()))
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    url = sample.WIKI
    body = b"abc200"

    def native(cmd, **kwargs):
        assert cmd[1] == "--disable" and "--max-filesize" in cmd and cmd[-1] == url
        assert "-k" not in cmd and "--insecure" not in cmd and "--location" not in cmd
        assert kwargs["check"] and kwargs["timeout"] <= 9
        return SimpleNamespace(stdout=body)

    monkeypatch.setattr(subprocess, "run", native)
    assert limited_activities._windows_shop(url, 10**10) == "abc"
    body = b"other302"
    with pytest.raises(ValueError):
        limited_activities._windows_shop(url, 10**10)

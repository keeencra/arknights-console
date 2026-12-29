"""Use synthetic module receipts to reserve only unfinished, matching mission runs."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_growth_sanity as linked
import test_module_daily as mod

from core.automation import depot, growth_training, module_policy, training_supply, work_history
from core.automation.ledger import Ledger, identity
from core.planners import work_budget
from core.planners.monthly_card import game_date


@pytest.fixture
def clock(monkeypatch):
    clock = linked.clock.__wrapped__(monkeypatch)
    clock.instant = datetime(2026, 11, 7, 5, tzinfo=UTC)
    return clock


def setup(tmp_path, deadline="2026-11-08T12:00"):
    cfg = mod.setup(
        tmp_path, actions=["mission", "unlock"], goals=[mod.GOAL | {"deadline": deadline}],
        module_mission_runs=2, material_mode="growth", material_farm=True,
        growth_resources=True, growth_auto_train=True, **linked.LINK,
    )
    return cfg.accounts[0], Ledger(Path(cfg.data_dir))


def replay(account, ledger, clock, before, after, seconds):
    """Use the approved 1-7 replay with the second mission already complete."""
    plan = growth_training.prepare(account, ledger.data_dir, clock.instant)
    step, job = plan["queue"][0]
    assert step == module_policy.STEP and job["module"] == mod.MID
    target = module_policy.title(job, "mission", 1, "1-7")
    seen = {"name": job["name"], "code": job["code"], "current": 0, "trust": 120}
    facts = {
        **seen, "job": job, "kind": "mission", "mission": 1, "stage": "1-7", "sanity": 6,
        "before": 35, "progress": [before, [1, 1]], "quantity": 1, "cost": 0,
        "game_day": game_date(clock.instant), "method": "auto_deploy", "difficulty": "normal",
        "squad": job["name"], "templates": plan["states"][step]["digest"],
        "growth": {"digest": plan["digest"]},
    }
    token = ledger.claim(account, step, target, facts)
    clock.instant += timedelta(seconds=seconds)
    evidence = {
        **seen, "stage": "1-7", "after": 29, "stars": 3, "difficulty": "normal",
        "home": True, "progress": [after, [1, 1]],
    }
    assert module_policy.settled(target, facts, evidence)
    ledger.close(token, "verified", evidence)
    return token, target, facts, evidence


def forecast(account, ledger, clock):
    supply = training_supply.load(account, ledger.data_dir, clock.instant)
    counts = dict.fromkeys(supply["names"], 100) | {"龙门币": 260000}
    ledger.save_material_scan(account, game_date(clock.instant), "a" * 64, counts, [])
    ledger.observe_growth_energy(account, 29, 135)
    report = depot.view(account, ledger, clock.instant, supply)
    assert not report["choice"]
    return report["schedule"]


def test_actual_gain_and_elapsed_time_respect_module_quota_across_game_days(tmp_path, clock):
    account, ledger = setup(tmp_path)
    replay(account, ledger, clock, [0, 8], [2, 8], 73)
    schedule = forecast(account, ledger, clock)
    task, = schedule["work"]["tasks"]
    assert (task["kind"], task["count"], task["seconds"]) == ("mission", 3, 219)
    assert task["status"] == "planned" and schedule["expected_sanity"] == 18
    # One run already counted today, leaving one today and two tomorrow.
    today, tomorrow = schedule["days"]
    assert [today["spent"], tomorrow["spent"]] == [6, 12]
    assert today["stages"] == [{"stage": "1-7", "cost": 6, "runs": 1}]
    assert tomorrow["stages"] == [{"stage": "1-7", "cost": 6, "runs": 2}]
    usage = ledger.daily_usage(account, game_date(clock.instant))
    assert usage["module_runs"] == 1 and usage["combat"]["material_farm"] == 0

    replay(account, ledger, clock, [2, 8], [8, 8], 94)
    finished = forecast(account, ledger, clock)
    assert finished["status"] == "ready" and finished["expected_sanity"] == 0
    assert not finished.get("work") and not any(day["runs"] for day in finished["days"])


def test_same_day_deadline_cannot_borrow_tomorrows_mission_quota(tmp_path, clock):
    account, ledger = setup(tmp_path, deadline="2026-11-07T20:00")
    replay(account, ledger, clock, [0, 3], [1, 3], 60)
    schedule = forecast(account, ledger, clock)
    task, = schedule["work"]["tasks"]
    assert task["count"] == 2 and task["seconds"] == 120
    assert schedule["status"] == "risk" and schedule["work"]["finish"] is None
    assert schedule["expected_sanity"] == 12


def test_medians_come_only_from_the_same_role_module_mission_stage_and_cost(tmp_path, clock):
    account, ledger = setup(tmp_path)
    replay(account, ledger, clock, [0, 9], [1, 9], 77)
    replay(account, ledger, clock, [1, 9], [4, 9], 100)
    policy = account.autopilot.daily
    other = account.model_copy(deep=True)
    other.autopilot.expected_uid = "87654321"
    with ledger._open() as db:
        stats = work_history.read(db, identity(account), clock.instant, policy)
        assert not work_history.read(db, identity(other), clock.instant, policy)["mission"]
    assert stats["mission"] == {(mod.MID, 1, "1-7", 6): (89, 2, 2)}
    order, = training_supply.load(account, ledger.data_dir, clock.instant)["work_items"]
    assert work_budget.mission(order, stats)["seconds"] == 3 * 89
    for i, different in enumerate(("other_module", 2, "1-8", 8)):
        key = order["mission"].copy()
        key[i] = different
        task = work_budget.mission(order | {"mission": key}, stats)
        assert task["seconds"] is None and task["status"] == "unknown"


@pytest.mark.parametrize("scenario", ["stalled", "rejected", "zero_duration", "manual"])
def test_verified_failure_stall_or_unmeasured_run_cannot_price_future_tasks(tmp_path, clock, scenario):
    account, ledger = setup(tmp_path)
    progress = 0 if scenario in {"stalled", "rejected"} else 1
    token, target, facts, evidence = replay(
        account, ledger, clock, [0, 3], [progress, 3], 0 if scenario == "zero_duration" else 45,
    )
    with ledger._open(write=True) as db:
        if scenario == "rejected":
            # Model a fully verified failed copilot attempt, with no new mission progress.
            facts.update(method="copilot", verify_failure=True, copilot={"sha256": "b" * 64})
            evidence.update(failure="rejected", recorded=False, stars=0, job_sha256="b" * 64, after=35)
            assert module_policy.settled(target, facts, evidence)
            db.execute("UPDATE actions SET facts=?, evidence=? WHERE id=?",
                       (json.dumps(facts), json.dumps(evidence), token))
        elif scenario == "manual":
            db.execute("UPDATE actions SET outcome='manual_applied' WHERE id=?", (token,))
        stats = work_history.read(db, identity(account), clock.instant, account.autopilot.daily)
    assert not stats["mission"]

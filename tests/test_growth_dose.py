"""One scheduled growth controller, generated templates and an in-memory device."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_live_autopilot as live
import test_material_daily as mat
import test_medicine_screen as screen
import test_sanity_daily as combat
import test_training_daily as tr
from pydantic import ValidationError

from core.automation import daily_policy, growth_rest, ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy
from core.planners.monthly_card import game_date

STEP = "expiring_medicine"
DOSE = linked.LINK | {STEP: True, "sanity_reserve": 10}
USE = (1091, 572)


@pytest.fixture
def device(tmp_path, monkeypatch):
    return linked.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return linked.clock.__wrapped__(monkeypatch)


def stock(n=3):
    return resources.promotion(n, 1_020_000)


def shortage(n=25):
    return [*stock(), *linked.insufficient(n)]


def terminal(before, after, page=None):
    return [combat.terminal(before), page or combat.medicine(target=after), combat.terminal(after),
            combat.menu(), tr.home()]


@pytest.mark.parametrize("bad", [
    {"growth_medicine_limit": n} for n in (0, 11, 1.0, True, "3")
] + [{"growth_medicine_fallback": 1}, {"growth_medicine_fallback": True, STEP: False}])
def test_strict_dose_permissions(bad):
    with pytest.raises(ValidationError):
        DailyPolicy(material_farm=True, material_mode="growth", growth_resources=True, **(DOSE | bad))
    assert not DailyPolicy().expiring_medicine
    assert not DailyPolicy().growth_medicine_fallback
    assert DailyPolicy().growth_medicine_limit == 1


@pytest.mark.parametrize("mode", ["daily", "cross"])
@pytest.mark.parametrize("state", ["stock", "affordable", "refilled", "dosed", "other"])
def test_only_confirm_the_current_gap_and_never_run_independent_medicine(tmp_path, device, clock, mode, state):
    cfg = resources.setup(tmp_path, **DOSE, growth_medicine_fallback=state == "other")
    device.frames = [tr.home()]
    if state == "stock":
        device.frames += stock(4)
    elif state == "affordable":
        device.frames += [*stock(), *mat.run(28, "PR-D-1", 18), *stock(4)]
    elif state == "refilled":
        device.frames += [*shortage(), combat.terminal(28), combat.menu(), tr.home(), *stock(4)]
    else:
        panel = combat.medicine(target=85, expiry="3天" if state == "other" else "1天")
        device.frames += [*shortage(), *terminal(25, 85, panel), *stock(), *mat.run(85, "PR-D-1", 18), *stock(4)]
    with live.client_for(tmp_path, cfg) as client:
        url = live.BASE + "dry-run?daily_account_id=fixture" if mode == "daily" else linked.URL
        plan = client.post(url).json()["plan"]
        assert [r["step"] for r in plan["actions"]] == ["growth_sanity"]
        assert "不碎石" in str(plan["actions"][0]["targets"]) and not device.taps
        result = combat.submit(client, plan) if mode == "daily" else linked.tick(client, linked.arm(client))
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not result["growth_wait"] and not result["rotation_timer"]["armed"]
        assert len(device.taps) == len(device.frames) - 1
        assert device.taps.count(USE) == int(state in ("dosed", "other"))
        log = ledger.Ledger(Path(cfg.data_dir))
        u = log.daily_usage(cfg.accounts[0], game_date())["combat"]
        assert u[STEP] == device.taps.count(USE) and u["restored"] == u[STEP] * 60
        assert u["spent"] == (18 if state in ("affordable", "dosed", "other") else 0)
        if u[STEP]:
            receipt = next(r for r in log.review(cfg.accounts[0])["receipts"] if r["step"] == STEP)
            assert receipt["facts"]["need"] == {
                "source": "material_farm", "stage": "PR-D-1", "reserve": 10, "cost": 18, "gap": 3,
            }


@pytest.mark.parametrize("case", ["empty", "later", "unknown", "overfill", "no_budget", "disabled"])
def test_no_eligible_dose_releases_device_for_natural_recovery(tmp_path, device, clock, case):
    cfg = resources.setup(tmp_path, **(DOSE | {STEP: case != "disabled"}))
    device.frames = [tr.home(), *shortage()]
    if case == "no_budget":
        cfg.safety.max_actions_per_run = 1
    elif case != "disabled":
        panel = {
            "empty": screen.panel("暂无可用理智药"), "later": combat.medicine(expiry="3天"),
            "unknown": combat.medicine(expiry="永久"), "overfill": combat.medicine(target=136),
        }[case]
        device.frames += terminal(25, 25, panel)
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert timer.grant and not timer.device_lock.locked()
        assert datetime.fromisoformat(timer.status()["next_slot"]) == clock.instant + timedelta(minutes=18)
        assert len(device.taps) == len(device.frames) - 1 and USE not in device.taps
        clock.instant += timedelta(minutes=18)
        device.taps.clear()
        device.frames = [tr.home(), *stock(), *mat.run(28, "PR-D-1", 18), *stock(4)]
        result = linked.tick(client, timer)
        assert not timer.grant and result["results"][0]["verified_count"] == 1
        assert USE not in device.taps


@pytest.mark.parametrize("limit", [1, 2, 5])
def test_multiple_small_bottles_recheck_each_time_and_stop_at_exact_cost(tmp_path, device, clock, limit):
    cfg = resources.setup(tmp_path, **DOSE, growth_medicine_limit=limit)
    device.frames = [tr.home(), *shortage(8), *terminal(8, 18), *shortage(18)]
    if limit > 1:
        device.frames += [*terminal(18, 28), *stock(), *mat.run(28, "PR-D-1", 18), *stock(4)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert device.taps.count(USE) == min(limit, 2) and len(device.taps) == len(device.frames) - 1
        assert bool(timer.grant) == (limit == 1)
        if limit == 1:
            assert datetime.fromisoformat(timer.status()["next_slot"]) == clock.instant + timedelta(minutes=60)
            timer.cancel()


@pytest.mark.parametrize("unsafe", ["stone", "template", "stale", "mismatch", "claim"])
def test_stone_or_conflicting_proof_never_causes_another_dose(tmp_path, device, clock, monkeypatch, unsafe):
    cfg = resources.setup(tmp_path, **DOSE, growth_medicine_limit=4)
    device.frames = [tr.home(), *shortage(), combat.terminal(25)]
    page = combat.medicine(target=85)
    if unsafe == "stone":
        page = combat.medicine("使用至纯源石")
    if unsafe == "template":
        combat.mark(page, "UseStone", 633, 185)
    device.frames.append(page)
    if unsafe == "mismatch":
        device.frames.append(combat.terminal(84))
    if unsafe == "stale":
        device.frames += [combat.terminal(85), combat.menu(), tr.home(), *shortage()]
    if unsafe == "claim":
        original = ledger.Ledger.claim

        def changed(self, account, step, target, facts):
            assert step == STEP
            facts["need"]["stage"] = "1-7"
            return original(self, account, step, target, facts)

        monkeypatch.setattr(ledger.Ledger, "claim", changed)
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert not timer.grant and not result["growth_wait"]
        assert device.taps.count(USE) == int(unsafe in ("mismatch", "stale"))
        assert bool(result["pending"]) == (unsafe == "mismatch")
        assert result["state"] != "completed"
    if unsafe == "mismatch":
        with live.client_for(tmp_path, cfg) as client:
            assert not client.post(linked.URL).json()["plan"]["executable_actions"]


def test_unavailable_proxy_does_not_spend_medicine(tmp_path, device, clock):
    cfg = resources.setup(tmp_path, **DOSE)
    device.frames = [tr.home(), *stock(), combat.recent(25, "PR-D-1"),
                     combat.detail(25, "无法代理", stage="PR-D-1", cost=18)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert not result["pending"] and not timer.grant
        assert result["results"][0]["outcome"] == "blocked"
        assert USE not in device.taps and len(device.taps) == len(device.frames) - 1


def test_already_met_and_unlinked_claims_rejected(tmp_path, device, clock):
    cfg = resources.setup(tmp_path, **DOSE)
    p = cfg.accounts[0].autopilot.daily
    u = daily_policy.usage(None, "", game_date())
    f = {"quantity": 1, "before": 28, "minutes_left": 120, "gain": 60, "stock": 1, "capacity": 135,
         "method": "medicine", "templates": "x", "game_day": game_date()}
    for extra in ({}, {"need": {"source": "material_farm", "stage": "PR-D-1", "gap": 0, "reserve": 10, "cost": 18},
                       "origin": {"scan": "a" * 32}}):
        with pytest.raises(SafetyViolationError):
            daily_policy.authorize(p, u, game_date(), STEP, "培养缺理智时用药", f | extra)


def test_reset_before_next_battle_never_opens_medicine(tmp_path, device, clock):
    cfg = resources.setup(tmp_path, **DOSE, sanity_runs=1)
    device.frames = [tr.home(), *stock(), *mat.run(30, "PR-D-1", 18), *stock()]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"]
        assert datetime.fromisoformat(timer.status()["next_slot"]) == growth_rest.next_reset(clock.instant)
        assert USE not in device.taps
        timer.cancel()

"""An unavailable profession must yield once when its prerequisite needs sanity."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_module_daily as mod
import test_module_forms as forms
import test_module_routes as routes
import test_operator_daily as op
import test_sanity_daily as combat

from core.automation.ledger import Ledger
from core.config import DailyPolicy
from core.planners.training import item_name
from core.services import module_conditions, modules


@pytest.fixture
def clock(monkeypatch):
    return linked.clock.__wrapped__(monkeypatch)


def setup(tmp_path, monkeypatch, *, restore=True, budget=4):
    device, cfg, stage = routes.promotion(tmp_path, monkeypatch, "WARRIOR")
    cfg.safety.max_actions_per_run = budget
    account = cfg.accounts[0]
    account.autopilot.daily = DailyPolicy(**(account.autopilot.daily.model_dump() | linked.LINK | {
        "growth_resources": True, "growth_auto_train": True, "material_mode": "growth",
        "material_farm": True, "expiring_medicine": True, "module_restore_form": restore,
    }))
    return device, cfg, stage


def stock():
    parts = modules.catalog()["uniequip_002_amiya2"]["costs"][0]
    return flow.warehouse({item_name(k): 100 for k in parts if k != "4001"}, 260000)


def locked_stage(stage):
    entry = flow.replace(routes.ordinary(stage, "阿米娅")[:2], {"35/135": "15/135"})
    return [*forms.locked_frames(desired="WARRIOR")[1:], *entry, combat.menu(), op.home()]


@pytest.mark.parametrize("restore,budget", [(True, 3), (False, 2)])
def test_locked_form_waits_once_when_dose_would_leave_no_room_for_battle(
    tmp_path, monkeypatch, clock, restore, budget,
):
    device, cfg, stage = setup(tmp_path, monkeypatch, restore=restore, budget=budget)
    device.frames = [op.home(), *stock(), *locked_stage(stage)]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["growth_wait"] and result["results"][0]["verified_count"] == 0
        cost = module_conditions.index()["prerequisite_stages"][stage]["cost"]
        due = clock.instant + timedelta(minutes=6 * (cost - 15))
        assert datetime.fromisoformat(timer.status()["next_slot"]) == due
        assert len(device.taps) == len(device.frames) - 1 and not device.started
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]
        timer.cancel()


def test_locked_form_takes_one_dose_then_rechecks_unlock_mission_and_restores(
    tmp_path, monkeypatch, clock,
):
    device, cfg, stage = setup(tmp_path, monkeypatch)
    # 15 + 20 covers the 21-sanity unlock and a 6-sanity mission.
    replay = flow.replace(mod.replay(name="阿米娅"), {"35/135": "14/135", "29/135": "8/135"})
    device.frames = [
        op.home(), *stock(), *locked_stage(stage),
        combat.terminal(15), combat.medicine(target=35, expiry="3小时"),
        combat.terminal(35), combat.menu(), op.home(),
        *stock(), *forms.locked_frames(desired="WARRIOR")[1:],
        *routes.ordinary(stage, "阿米娅"),
        *forms.verify_frames(desired="WARRIOR", auto=True)[1:],
        *replay, *forms.frames("WARRIOR", "CASTER")[1:], *stock(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and result["results"][0]["verified_count"] == 4
        assert device.started == [(stage, True)] and len(device.taps) == len(device.frames) - 1
        review = Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])
        doses = [r for r in review["receipts"] if r["step"] == "expiring_medicine"]
        assert len(doses) == 1 and doses[0]["evidence"]["after"] == 35
        need = doses[0]["facts"]["need"]
        assert need["source"] == "module_prerequisite" and need["stage"] == stage
        assert need["gap"] == 6 and need["cost"] == 21

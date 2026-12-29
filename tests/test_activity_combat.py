"""A direct activity drop is a single replay linked to one depot observation."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_sanity_daily as screens

from core.automation import depot, rotation
from core.automation.safety import SafetyViolationError
from core.automation.sanity_daily import Combat
from core.automation.session import ActionBlocked
from core.config import DailyPolicy

NOW = datetime(2026, 12, 18, tzinfo=UTC)
CHOICE = {
    "stage": "AB-4", "event": "远航活动", "activity_id": "0012", "cost": 12, "drops": ["固源岩"],
}
STORY = {"stage": "1-7", "cost": 6, "drops": ["固源岩"]}
SCAN = "c" * 32


def notice(zone="沿岸调查", minutes=120):
    row = {
        "stage": "AB-4", "cost": 12, "drops": ["固源岩"], "zone": zone,
        "start": (NOW - timedelta(days=1)).isoformat(),
        "end": (NOW + timedelta(minutes=minutes)).isoformat(),
    }
    return {"events": [{"id": "0012", "name": "远航活动", "battle_open": True, "stages": [row]}]}


def frames(n=80):
    return [
        screens.terminal(n, "《远航活动》活动已开放"),
        battle.frame("远航活动", ("沿岸调查", 411, 310), ("普通关卡", 651, 310)),
        battle.frame(("AB-4", 450, 310)),
        screens.detail(n, "已通关", stage="AB-4", cost=12),
        *screens.course(n, "AB-4", 12),
    ]


def prepare(monkeypatch, pages):
    s = battle.Session(*pages)
    s.step = "material_farm"
    s.account.autopilot.daily = DailyPolicy(
        material_mode="growth", growth_resources=True, growth_sanity=True, growth_special=True,
        growth_activity=True, material_farm=True, sanity_clear=True, expiring_medicine=True,
    )
    s.remaining = 2
    s.verified_count = 0
    s.ledger = Mock()
    s.ledger.daily_usage.return_value = {"combat": {"material_farm": 0}}
    s.ledger.activity_notice.return_value = notice()
    s.daily_digest = "b" * 64
    s.growth_binding = True
    s.growth_wait = s.growth_dose = None
    s.finish_requested = Mock(return_value=False)
    templates = {"StageSanityCost": screens.SAMPLES["StageSanityCost"].convert("L")}
    monkeypatch.setattr(depot, "prepare", lambda session: (templates, {}, [STORY], {}))
    monkeypatch.setattr(rotation, "utc_now", lambda: NOW)
    return Combat(s)


def run(combat, choice=CHOICE):
    return combat.farm(choice["stage"], choice=choice, token=SCAN)


def test_navigate_verified_zone_and_recheck_before_one_replay(monkeypatch):
    combat = prepare(monkeypatch, frames())
    assert "AB-4" in run(combat)
    s = combat.s
    assert ("tap", 411, 310) in s.actions and ("tap", 651, 310) not in s.actions
    assert s.ledger.activity_notice.call_count >= 2
    (_, stage, facts), = s.claims
    assert stage == "AB-4" and facts["activity_id"] == "0012" and facts["scan"] == SCAN
    assert facts["cost"] == 12 and facts["before"] == 80 and facts["quantity"] == 1
    assert s.actions.count(("tap", 1100, 515)) == 1
    assert s.outcomes[0][1] == {
        "stage": "AB-4", "stars": 3, "difficulty": "normal", "after": 68, "quantity": 1,
    }


def test_insufficient_sanity_only_links_the_verified_activity_to_recovery(monkeypatch):
    combat = prepare(monkeypatch, frames(11)[:4])
    run(combat)
    s = combat.s
    assert not s.claims and ("tap", 1150, 650) not in s.actions
    assert s.growth_dose["origin"] == {"scan": SCAN, "templates": s.daily_digest, "activity_id": "0012"}
    assert s.growth_dose["stage"] == "AB-4" and s.growth_dose["cost"] == 12
    assert s.ledger.activity_notice.call_count >= 2


@pytest.mark.parametrize("n", [11, 80])
@pytest.mark.parametrize("changed", [notice("另一分区"), notice(minutes=10), {"events": []}])
def test_changed_zone_or_closed_during_navigation_never_commits(monkeypatch, n, changed):
    combat = prepare(monkeypatch, frames(n))
    combat.s.ledger.activity_notice.side_effect = [notice(), changed]
    with pytest.raises((ActionBlocked, SafetyViolationError)):
        run(combat)
    assert not combat.s.claims and not combat.s.growth_dose
    assert ("tap", 1100, 515) not in combat.s.actions


@pytest.mark.parametrize("bad", [
    {"activity_id": "12"}, {"event": "推图活动"}, {"stage": "AB-EX-4"},
    {"cost": 11}, {"drops": []}, {"drops": ["全新装置"]},
])
def test_wrong_activity_or_drop_never_opens_the_terminal(monkeypatch, bad):
    combat = prepare(monkeypatch, [])
    with pytest.raises((ActionBlocked, SafetyViolationError)):
        run(combat, CHOICE | bad)
    assert not combat.s.actions


@pytest.mark.parametrize("index,page", [
    (0, screens.terminal(80, "推图活动")),
    (1, battle.frame("推图活动", "沿岸调查")),
    (1, battle.frame("远航活动", "普通关卡")),
    (1, battle.frame("远航活动", "沿岸调查", "沿岸调查")),
    (3, screens.detail(80, stage="AB-4", cost=12)),
    (3, screens.detail(80, "已通关", "首次掉落", stage="AB-4", cost=12)),
    (3, screens.detail(80, "已通关", "活动已结束", stage="AB-4", cost=12)),
    (3, screens.detail(11, "已通关", "无法代理", stage="AB-4", cost=12)),
    (3, screens.detail(80, "已通关", "连续代理×2", stage="AB-4", cost=12)),
    (3, screens.detail(80, "已通关", stage="AB-4", cost=13)),
    (4, battle.squad("AB-5")),
])
def test_uncertain_screen_never_starts_or_requests_a_dose(monkeypatch, index, page):
    pages = frames()
    pages[index] = page
    combat = prepare(monkeypatch, pages)
    with pytest.raises(ActionBlocked):
        run(combat)
    assert not combat.s.claims and not combat.s.growth_dose
    assert ("tap", 1100, 515) not in combat.s.actions


@pytest.mark.parametrize("n", [4, 80])
def test_static_choices_stay_independent_of_activity_navigation(monkeypatch, n):
    pages = [screens.recent(n), screens.detail(n)]
    if n >= 6:
        pages.extend(screens.course(n))
    combat = prepare(monkeypatch, pages)
    run(combat, STORY)
    s = combat.s
    facts = s.claims[0][2] if n >= 6 else s.growth_dose["origin"]
    assert facts["scan"] == SCAN and "activity_id" not in facts
    s.ledger.activity_notice.assert_not_called()

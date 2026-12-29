"""Real inventory allocation and recovery planning on synthetic multi-dorm layouts."""

from copy import deepcopy
from datetime import timedelta

import pytest
import test_growth_resources as res
import test_workshop_relay as relay
from pydantic import ValidationError

from core.automation import growth_calendar, training_supply, workshop_cycle
from core.planners import production_staff, staff_budget, workshop_dorm
from core.planners.riic_review import skills

DEER = relay.WORKER
HELPER = "杜林"
ROOM = "宿舍1"
FLAGS = relay.ACTIVE | {"growth_dorms": True}


def helper(name=HELPER, place="", mood=24):
    return {"name": name, "mood": mood, "tired": False, "room": place, "duty": "",
            "skills": skills({name: {"level": 30, "elite": 0 if name == HELPER else 2}})[name]}


def dorm(comfort=0, crew=(), level=5):
    return dict(relay.ROOM, comfort=comfort, staff=list(crew), level=level)


def forecast(progress=32, mood=4, *, beds=None, roster=(), place="", override=None, **kwargs):
    supply, counts, _ = relay.scenario(progress, mood=mood, policy=FLAGS, **kwargs)
    staff = supply["staff"]
    staff["rooms"].update(beds if beds is not None else {ROOM: dorm(5000)})
    staff["people"].update({op["name"]: op for op in roster})
    if place:
        staff["people"][DEER].update(room=place)
        staff["rooms"]["加工站"]["staff"] = []
        staff["rooms"][place]["staff"].append(DEER)
        supply["workshop_seat"] = {"name": "", "mood": None}
    supply.update(override or {})
    original = deepcopy(supply)
    report = training_supply.allocate(supply, relay.pad.STAGES, counts)
    assert original == supply
    return report["workshop"]["relay"], report, supply, counts


def test_separate_dorm_authorization():
    assert not res.account(**relay.ACTIVE).autopilot.daily.growth_dorms
    for change in ({"growth_karma_shifts": False}, {"growth_dorms": 1}):
        with pytest.raises(ValidationError):
            res.account(**(FLAGS | change))
    view, *_ = relay.decide(32, mood=4, beds={ROOM: dorm(5000)})
    assert "dorm" not in view and view["next_at"] == (relay.base.NOW + timedelta(hours=10)).isoformat()


def test_choose_faster_lower_level_bed_and_protect_the_last_bed():
    rooms = {ROOM: dorm(0), "宿舍2": dorm(4000, level=4), "宿舍3": dorm(5000, "甲乙丙丁戊")}
    view, report, *_ = forecast(beds=rooms)
    assert view["room"] == "宿舍2" and view["rate"] == 3.5 and view["dorm"]["goal"] == 8
    assert view["next_at"] == (relay.base.NOW + timedelta(minutes=69)).isoformat()
    assert not workshop_cycle.first(report)["ready"]
    busy = {ROOM: dorm(5000, "甲乙丙丁")}
    view, *_ = forecast(beds=busy, roster=[helper()])
    assert view["dorm"]["helper"] == "" and view["rate"] == 4


@pytest.mark.parametrize("change", [
    {"work_items": [{"operator": HELPER, "kind": "training", "priority": 1, "seconds": 5}]},
    {"originals": {"制造站2": {"before": [HELPER]}}},
    {"workshop": {"notes": [], "restore": {"original": HELPER, "current": DEER}}},
    {"workshop": {"notes": [], "beds": {"宿舍3": {"original": [HELPER], "current": []}}}},
])
def test_never_borrow_training_or_reserved_workers(change):
    plan, *_ = forecast(roster=[helper()], override=change)
    assert plan["dorm"]["helper"] == ""


def test_helper_only_when_faster_after_the_visit_and_preserve_occupied_rooms():
    view, *_ = forecast(roster=[helper()], beds={ROOM: dorm(0), "宿舍2": dorm(5000)},
                        override={"workshop_shifted": ["宿舍2"]})
    assert view["room"] == ROOM and view["dorm"]["helper"] == HELPER
    assert view["dorm"]["options"][0]["minutes"] == 109
    # One point at 4/h needs 15 min. A helper would save less than one visit.
    view, *_ = forecast(mood=7, roster=[helper()])
    assert view["dorm"]["helper"] == "" and view["dorm"]["options"][0]["minutes"] == 15


def test_deadline_can_make_a_rest_possible_but_never_authorizes_an_early_charge():
    for due, expected in [(74, "rest"), (73, "craft")]:
        plan, report, *_ = forecast(due=due)
        assert plan["action"] == expected and "padding" not in report["next_craft"]
        assert plan["extra"] == int(expected == "rest")


def test_helper_rechecks_room_after_release_and_refuses_an_unrelated_shift():
    view, report, supply, _ = forecast(place=ROOM, roster=[helper()],
                                        override={"workshop_shifted": [ROOM], "workshop_rests": {ROOM: [DEER]}})
    assert view["action"] == "assist" and view["dorm"]["helper"] == HELPER
    assert not workshop_cycle.first(report)["ready"]
    assert workshop_dorm.helper_allowed(supply, ROOM, HELPER)
    supply["workshop_rests"].clear()
    assert not workshop_dorm.helper_allowed(supply, ROOM, HELPER)
    supply["workshop_shifted"].clear()
    supply["staff"]["people"][HELPER]["room"] = "制造站1"
    assert not workshop_dorm.helper_allowed(supply, ROOM, HELPER)


def test_early_return_needs_verified_mood_and_rescans_the_meter():
    for mood, action in [(5, "wait"), (7, "wait"), (8, "probe")]:
        view, report, *_ = forecast(None, mood, place=ROOM, override={
            "workshop": {"notes": [], "beds": {ROOM: {"current": [DEER], "original": [], "required": 8}}}})
        assert view["action"] == action and view["required"] == 8
        assert "padding" not in report["next_craft"]
    view, report, *_ = forecast(36, 4, place=ROOM)
    assert view["action"] == "craft" and view["required"] == 4
    assert workshop_cycle.first(report)["rate"] == 100


def test_karma_needs_eight_points_and_schedules_a_check_in_the_calendar():
    view, report, supply, counts = forecast(0, 3, karma=72, stock=relay.INGREDIENTS,
                                            cost=relay.HIGH, place=ROOM)
    assert view["counter"] == "业报" and view["action"] == "wait" and view["dorm"]["goal"] == 8
    assert view["next_at"] == (relay.base.NOW + timedelta(minutes=75)).isoformat()
    assert not workshop_cycle.first(report)["ready"] and view["extra"] == 0
    p = res.account(**FLAGS).autopilot.daily
    report = growth_calendar.allocate(p, supply, relay.pad.STAGES, counts, relay.base.NOW, ())
    assert "心情达到 8 点再回岗" in str(report["schedule"]["days"])


def test_dorm_assignment_does_not_override_priority_or_completed_demand():
    for item in (relay.pad.GOAL, relay.pad.BONUS):
        view, *_ = forecast(stock={item: 1}, roster=[helper()])
        assert "dorm" not in view and view["action"] == "normal"
    view, *_ = forecast(36, 4, karma=72, stock=relay.INGREDIENTS, cost=relay.pad.COST,
                        later=[res.step({"30115": 1}, 2)], roster=[helper()])
    assert view["target"] == relay.pad.GOAL and view["action"] == "craft"


def test_no_useful_bonus_still_returns_for_real_bill_without_an_extra():
    view, report, *_ = forecast(32, 4, place=ROOM, stock={relay.pad.BONUS: 1, relay.pad.BUILT: 5})
    assert view["required"] == 4 and not view["extra"] and view["action"] == "craft"
    assert "padding" not in report["next_craft"]


def test_no_double_booking_the_only_bed_for_two_pads_before_reset():
    one, *_ = forecast(28, beds={ROOM: dorm(5000)})
    assert one["dorm"]["goal"] == one["required"] == 12
    assert one["shifts"] == 1 and one["extra"] == 2
    two, *_ = forecast(28, beds={ROOM: dorm(5000), "宿舍2": dorm(4800)})
    assert two["shifts"] == 2 and two["required"] == 8
    assert two["dorm"]["room"] == ROOM and two["extra"] == 2


def test_changed_recovery_adjusts_recheck_without_paying_or_reusing_a_helper():
    room = dorm(5000) | {"slot": "r1", "dorm_sample": {
        "slot": "r1", "team": [DEER], "before": {DEER: 1}, "after": {DEER: 4},
        "from": 1000, "at": 4600, "level": 5}}
    view, report, *_ = forecast(place=ROOM, beds={ROOM: room})
    assert view["dorm"]["measured"] == 3 and view["action"] == "wait"
    assert view["next_at"] == (relay.base.NOW + timedelta(minutes=80)).isoformat()
    assert not workshop_cycle.first(report)["ready"]


def test_other_shifts_use_the_best_remaining_bed_and_never_evict_a_resident():
    rooms = {ROOM: dorm(0), "宿舍2": dorm(5000), "宿舍3": dorm(4000, "甲乙丙丁戊")}
    _, _, supply, _ = forecast(beds=rooms)
    rota = staff_budget.Rota(res.account(**FLAGS).autopilot.daily, supply)
    assert production_staff._bed(rota, DEER, "")["room"] == "宿舍2"
    rota.changed.add("宿舍2")
    assert rota._bed(DEER, "")["room"] == ROOM
    rota.changed.add(ROOM)
    assert not rota._bed(DEER, "")
    assert rota._bed(DEER, "甲")["room"] == "宿舍3"


def test_resident_and_proposed_helpers_are_not_also_quoted_for_other_crafts():
    view, report, *_ = forecast(
        32, 4, karma=72, cost=relay.BOTH, stock=relay.INGREDIENTS | {relay.pad.BUILT: 3},
        roster=[helper("闪灵"), helper(HELPER, ROOM)], beds={ROOM: dorm(4800, [HELPER])},
        override={"drop_prices": {relay.pad.GOAL: 12, relay.pad.BONUS: 45}})
    assert view["dorm"]["helper"] == "闪灵" and HELPER in view["dorm"]["helpers"]
    assert not any(job["worker"] in (HELPER, "闪灵") for job in report["workshop"]["jobs"])
    view, report, *_ = forecast(32, 4, cost={"30024": 2, "30103": 1})
    assert view["action"] == "rest"
    assert all(job["worker"] != DEER for job in report["workshop"]["jobs"])


def test_original_dorm_has_a_recheck_target_even_with_no_remaining_bed_change():
    view, *_ = forecast(None, 6, place=ROOM, override={
        "workshop": {"notes": [], "rest": {"room": ROOM, "required": 8}}})
    assert view["action"] == "wait" and view["required"] == 8

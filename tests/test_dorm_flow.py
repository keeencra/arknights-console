"""Virtual timer, dorm picker, re-read of inventory and both sides of the roster journal."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_dorm_planning as planning
import test_dorm_seats as seats
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_mastery_timing as timing
import test_operator_daily as op
import test_training_daily as tr
import test_workshop_data as data
import test_workshop_flow as workshop
import test_workshop_padding_flow as pad
import test_workshop_shift_flow as shift
import test_workshop_staff as picker

from core.automation import staff_live, workshop_journal, workshop_staff
from core.automation.ledger import Ledger
from core.services import growth_staff

DEER, BED, HELPER = shift.ACTOR, shift.BED, seats.HELPER


def setup(tmp_path, monkeypatch, assisted):
    actor = data.person(DEER, 2) | {"room": shift.ROOM, "mood": 4, "duty": "", "tired": False}
    clock, device, cfg = shift._controller(tmp_path, monkeypatch, actor)
    cfg.accounts[0].autopilot.daily.growth_dorms = True
    cfg.safety.max_actions_per_run = 10
    other = planning.helper()
    snapshot = growth_staff.snapshot
    move = workshop_staff.apply
    place = staff_live.Targeted.apply

    def roster(*args, **kwargs):
        staff = snapshot(*args, **kwargs)
        staff["rooms"][BED]["comfort"] = 5000
        staff["rooms"]["宿舍2"] = planning.dorm(1000, level=2)
        if assisted:
            staff["people"][HELPER] = dict(other)
            if other["room"]:
                staff["rooms"][BED]["staff"].append(HELPER)
        return staff

    def update(s, supply, usage, actual, name, *args, **kwargs):
        done = move(s, supply, usage, actual, name, *args, **kwargs)
        if name == DEER and done:
            actor["room"] = shift.ROOM
        return done

    def pick(controller, requests):
        if requests[0]["name"] != HELPER:
            return place(controller, requests)
        session = controller.live
        with monkeypatch.context() as selection:
            simulated = seats.ui.__wrapped__(session, selection)
            simulated.moods[DEER] = actor["mood"]
            simulated.crew = roster()["rooms"][BED]["staff"]
            staff_live.Targeted(session).apply(requests)
            other["room"] = BED if HELPER in simulated.crew else ""

    monkeypatch.setattr(growth_staff, "snapshot", roster)
    monkeypatch.setattr(workshop_staff, "apply", update)
    monkeypatch.setattr(staff_live.Targeted, "apply", pick)
    return clock, device, cfg, actor, other


@pytest.mark.parametrize("case", ["short", "complete", "assisted", "new_stock", "new_meter"])
def test_short_rest_until_enough_then_charge_once_and_restore(tmp_path, monkeypatch, case):
    assisted = case in ("assisted", "new_stock")
    clock, device, cfg, actor, other = setup(tmp_path, monkeypatch, assisted)
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(root)
    device.frames = [
        op.home(), *pad.stock(2), *workshop.inspect(DEER, 4), *pad.target(4, 32, probe=True),
        *picker.route(DEER, "", current=4),
    ]
    if assisted:
        device.frames += [*pad.stock(2), *workshop.inspect("", None)] * 2
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        result = linked.tick(client, timer)
        assert result["growth_wait"] and not result["pending"], (result["results"], device.taps[-6:])
        assert result["results"][0]["verified_count"] == 2 + int(assisted)
        view = workshop_journal.snapshot(account, root)
        assert view["beds"][BED]["required"] == 8 and not view["receipts"]
        assert view["beds"][BED].get("helpers", []) == ([HELPER] if assisted else [])
        due = datetime.fromisoformat(timer.status()["next_slot"]).astimezone(UTC)
        assert due == clock.instant + timedelta(minutes=57 if assisted else 60)
        timing.wake_at(client, timer, device, clock, due)
        if case == "short":
            actor["mood"] = 7
            device.frames = [op.home(), *pad.stock(2), *workshop.inspect("", None)]
            waiting = linked.tick(client, timer)
            assert waiting["growth_wait"] and not waiting["pending"], waiting["results"]
            assert not waiting["results"][0]["verified_count"] and (1000, 650) not in device.taps
            retry = datetime.fromisoformat(timer.status()["next_slot"]).astimezone(UTC)
            assert retry == due + timedelta(minutes=15)
            timing.wake_at(client, timer, device, clock, retry)
        actor["mood"] = 6 if case == "new_stock" else 8
        back = picker.route("", DEER, mood=actor["mood"], status="休息中")
        if case == "new_stock":
            device.frames = [op.home(), *shift._finish(0), *workshop.inspect("", None), *back]
        else:
            ready = case == "new_meter"
            device.frames = [
                op.home(), *pad.stock(2), *workshop.inspect("", None), *back,
                *pad.stock(2), *workshop.inspect(DEER, 8), *pad.target(8, 36 if ready else 32, probe=True),
            ]
            if ready:
                device.frames += [*pad.target(8, 36), *shift._finish(0)]
            else:
                bills = flow.replace([pad.bill(32, 2, 0), pad.bill(36, 1, 1)],
                                     {"心情:24/24": "心情:8/24", "心情:20/24": "心情:4/24"})
                device.frames += [
                    tr.base(), pad.listing(), bills[0], battle.frame("加工完成", ("家具零件×24", 642, 340)),
                    bills[1], pad.listing(), tr.base(), op.home(),
                    *pad.stock(1, 1), *workshop.inspect(DEER, 4), *pad.target(4, 36, probe=True),
                    *pad.target(4, 36), *shift._finish(1),
                ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], (result["results"], device.taps[-8:])
        done = workshop_journal.snapshot(account, root)
        assert not done["restore"] and not done["beds"] and not other["room"]
        assert actor["room"] == shift.ROOM and not timer.grant and not ledger.pending()
        assert device.taps.count((1030, 612)) == 1
        expected = {"new_stock": 0, "new_meter": 1}.get(case, 2)
        assert len(done["receipts"]) == device.taps.count((1000, 650)) == expected

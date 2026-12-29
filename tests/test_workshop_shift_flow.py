"""Virtual growth timer, workshop visits and dorm transfers across independent sessions."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_daily as budget
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_growth_training as growth
import test_live_autopilot as live
import test_mastery_timing as timing
import test_module_daily as mod
import test_operator_daily as op
import test_staff_live as dorm
import test_training_daily as tr
import test_workshop_data as data
import test_workshop_flow as workshop
import test_workshop_padding_flow as pad
import test_workshop_screen as screen
import test_workshop_staff as picker

from core.automation import base_policy, staff_live, training_supply, workshop_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import growth_staff

ACTOR, ROOM, BED = pad.ACTOR, "加工站", "宿舍1"


def _bed_picker(monkeypatch, actor):
    """Use the usual shift picker and claim path with synthetic candidate cards."""
    def initialize(controller, session):
        controller.live = session

    def place(controller, requests):
        session = controller.live
        request, = requests
        assert request["kind"] == "workshop_dorm" and request["room"] == BED
        assert request["name"] == ACTOR and request["required"] == 8
        session.usage = session.ledger.daily_usage(session.account, game_date())
        base, rows, moods = dorm.shift(monkeypatch, session)
        base.field = {BED: []}
        moods[ACTOR] = actor["mood"]
        base.pool.add(ACTOR)
        base.roster[ACTOR] = []
        base.requests = {BED: request}
        base.staff_room("picker", BED, rows[BED], [], base.roster)
        assert base.matched == {BED}
        actor["room"] = BED

    monkeypatch.setattr(staff_live.Targeted, "__init__", initialize)
    monkeypatch.setattr(staff_live.Targeted, "apply", place)


def _controller(tmp_path, monkeypatch, actor):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    monkeypatch.setitem(mod.SPEC["costs"][0], "30103", 1)
    cfg = budget.setup(
        tmp_path, mastery=None, growth_resources=True, growth_auto_train=True,
        growth_workshop=True, base_shift=True, growth_karma=True, growth_karma_pad=True,
        growth_karma_shifts=True, karma_pad_reserves={pad.SOURCE: 1}, karma_pad_limit=2,
        **growth.MOD, **linked.LINK,
    )
    cfg.safety.max_actions_per_run = 6

    def staff(*args, **kwargs):
        rooms = {
            ROOM: {"staff": [ACTOR] if actor["room"] == ROOM else [], "limit": 1, "level": 3},
            BED: {"staff": [ACTOR] if actor["room"] == BED else [], "limit": 5, "level": 5},
        }
        return {"people": {ACTOR: dict(actor)}, "rooms": rooms}

    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture-shifts")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", staff)
    _bed_picker(monkeypatch, actor)
    return clock, device, cfg


def _finish(padded):
    return [*pad.stock(2 - padded, padded, finished=True), *flow.replace(mod.advance(), {
        "糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0",
        pad.BONUS + "100/1": pad.BONUS + "1/1", pad.BONUS + "99": pad.BONUS + "0",
    })]


@pytest.mark.parametrize("case", ["complete", "not_full", "already_ready", "new_stock"])
def test_rest_before_padding_then_read_again_and_reclaim_original_seat(tmp_path, monkeypatch, case):
    actor = data.person(ACTOR, 2) | {"room": ROOM, "mood": 4, "duty": "", "tired": False}
    clock, device, cfg = _controller(tmp_path, monkeypatch, actor)
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(root)
    device.frames = [
        op.home(), *pad.stock(2), *workshop.inspect(ACTOR, 4), *pad.target(4, 32, probe=True),
        *picker.route(ACTOR, "", current=4),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        result = linked.tick(client, timer)
        assert result["growth_wait"] and not result["pending"], (result["results"], device.taps[-6:])
        assert result["results"][0]["verified_count"] == 2
        view = workshop_journal.snapshot(account, root)
        assert view["restore"] == {"original": ACTOR, "current": ""}
        assert view["beds"] == {BED: {"original": [], "current": [ACTOR]}}
        assert not view["receipts"] and (1000, 650) not in device.taps
        due = datetime.fromisoformat(timer.status()["next_slot"]).astimezone(UTC)
        assert due == clock.instant + timedelta(hours=10)
        timing.wake_at(client, timer, device, clock, due)
        actor["mood"] = 23 if case == "not_full" else 24
        if case == "new_stock":
            # The deficit was filled while resting. Train first, then put the
            # original operator back, without opening even one workshop bill.
            device.frames = [
                op.home(), *_finish(0), *workshop.inspect("", None),
                *picker.route("", ACTOR, mood=24, status="休息中"),
            ]
            result = linked.tick(client, timer)
            assert result["state"] == "completed" and not result["pending"], result["results"]
            assert device.taps.count((1030, 612)) == 1 and not timer.grant
            assert len(device.taps) == len(device.frames) - 1 and (1000, 650) not in device.taps
            done = workshop_journal.snapshot(account, root)
            assert not done["restore"] and not done["beds"] and not done["receipts"]
            return
        device.frames = [op.home(), *pad.stock(2), *workshop.inspect("", None)]
        if case == "not_full":
            waiting = linked.tick(client, timer)
            assert waiting["growth_wait"] and not waiting["pending"], waiting["results"]
            assert not waiting["results"][0]["verified_count"]
            assert (980, 624) not in device.taps and (1000, 650) not in device.taps
            assert workshop_journal.snapshot(account, root)["beds"] == view["beds"]
            retry = datetime.fromisoformat(timer.status()["next_slot"]).astimezone(UTC)
            assert retry > due
            timing.wake_at(client, timer, device, clock, retry)
            actor["mood"] = 24
            device.frames = [op.home(), *pad.stock(2), *workshop.inspect("", None)]
        # A reread of 36 after the break supersedes the old 32. No extra bill
        # may use the original pre-rest figures.
        ready = case == "already_ready"
        device.frames += [
            *picker.route("", ACTOR, mood=24, status="休息中"),
            *pad.stock(2), *workshop.inspect(ACTOR, 24), *pad.target(24, 36 if ready else 32, probe=True),
        ]
        if ready:
            device.frames += [*pad.target(24, 36), *_finish(0)]
        else:
            device.frames += [
                tr.base(), pad.listing(), pad.bill(32, 2, 0),
                battle.frame("加工完成", ("家具零件×24", 642, 340)),
                pad.bill(36, 1, 1), pad.listing(), tr.base(), op.home(),
                *pad.stock(1, 1), *workshop.inspect(ACTOR, 20), *pad.target(20, 36, probe=True),
                *pad.target(20, 36), *_finish(1),
            ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], (result["results"], device.taps[-6:])
        assert not timer.grant and not ledger.pending()
        assert len(device.taps) == len(device.frames) - 1 and device.taps.count((1030, 612)) == 1
        assert device.taps.count((1000, 650)) == (1 if ready else 2)
        done = workshop_journal.snapshot(account, root)
        assert not done["restore"] and not done["beds"] and done["karma"]["因果"] == 0
        assert done["receipts"][0]["drops"] == {pad.BONUS: 1}
        usage = ledger.daily_usage(account, game_date())
        assert usage["padded"] == int(not ready) and usage["crafted"] == (1 if ready else 2)
        assert usage["combat"]["spent"] == 0
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]


def _inventory(supply, bill, finished=False):
    counts = dict.fromkeys(supply["names"], 0)
    counts.pop("龙门币")
    for key, n in bill["stock"].items():
        counts[key] = n - (bill["parts"][key] if finished else 0)
    counts.update({"糖聚块": 2 + finished, bill["name"]: 2 + finished, "模组数据块": 100})
    frames = flow.warehouse({}, 260000 if finished else 260400)
    for i, (key, count) in enumerate(counts.items()):
        frames[1].lines.extend(battle.frame((f"{key}×{count}", 117 + i % 6 * 191, 126 + i // 6 * 60)).lines)
    return frames


@pytest.mark.parametrize("pre,post", [(36, 36), (36, 0), (12, 12)])
def test_eight_mood_craft_guarantees_real_missing_item_and_preserves_causality(tmp_path, monkeypatch, pre, post):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    monkeypatch.setitem(mod.SPEC["costs"][0], "30115", 3)
    cfg = budget.setup(
        tmp_path, mastery=None, growth_resources=True, growth_auto_train=True,
        growth_workshop=True, base_shift=True, growth_karma=True, growth_karma_shifts=True,
        **growth.MOD, **linked.LINK,
    )
    cfg.safety.max_actions_per_run = 4
    actor = data.person(ACTOR, 2) | {"room": ROOM, "mood": 24, "duty": "", "tired": False}
    staff = {"people": {ACTOR: actor}, "rooms": {ROOM: {"staff": [ACTOR], "limit": 1, "level": 3}}}
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture-shifts")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: staff)
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(root)
    supply = training_supply.load(account, root, clock.instant)
    job, person = screen.batch("聚合剂", 72)

    def bill(other, *, after=False):
        page = screen.bill(job, person, 0 if after else 72, after=after)
        page.lines.extend(battle.frame((f"因果:{other}/40", 290, 393)).lines)
        return flow.replace([page], {"龙门币:900": "龙门币:260400", "龙门币:500": "龙门币:260000"})[0]

    device.frames = [
        op.home(), *_inventory(supply, job), *workshop.inspect(ACTOR, 24),
        tr.base(), screen.listing(job), bill(36), screen.listing(job), tr.base(), op.home(),
        tr.base(), screen.listing(job), bill(pre),
        battle.frame("加工完成", ("聚合剂×1", 642, 340), ("副产品:糖聚块×1", 790, 372)),
        bill(post, after=True), screen.listing(job), tr.base(), op.home(), *_inventory(supply, job, finished=True),
        *flow.replace(mod.advance(), {
            "糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0",
            "聚合剂100/3": "聚合剂3/3", "聚合剂97": "聚合剂0",
        }),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert device.taps.count((1000, 650)) == int(pre == 36), (result["results"], device.taps[-6:])
        view = workshop_journal.snapshot(account, root)
        if pre != 36 or post != 36:
            assert bool(result["pending"]) == (pre == 36) and len(ledger.pending()) == int(pre == 36)
            assert not view["receipts"] and (1030, 612) not in device.taps and not timer.grant
            assert device.taps.count((580, 300)) == 2
            return
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert len(device.taps) == len(device.frames) - 1 and device.taps.count((1030, 612)) == 1
        assert not timer.grant and not ledger.pending()
        row, = view["receipts"]
        assert row["meter"] == {"name": "业报", "limit": 80, "before": 72, "gain": 8}
        assert row["meter_after"] == 0 and row["drops"] == {"糖聚块": 1}
        assert row["name"] == "聚合剂" and "padding" not in row
        usage = ledger.daily_usage(account, game_date())
        assert (usage["crafted"], usage["padded"], usage["craft_lmd"]) == (1, 0, 400)
        assert usage["combat"]["spent"] == 0

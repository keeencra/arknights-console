"""A virtual workshop cycle with meter probes and independent inventory claims."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_daily as budget
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_growth_training as growth
import test_live_autopilot as live
import test_module_daily as mod
import test_operator_daily as op
import test_training_daily as tr
import test_workshop_data as data
import test_workshop_flow as worker
import test_workshop_staff as picker

from core.automation import base_policy, staff_live, workshop_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import growth_staff

ACTOR, ORIGINAL = "九色鹿", "年"
SOURCE, PRODUCT, BONUS = "高级加固建材", "家具零件", "RMA70-12"
PAD = {"target": "糖聚块", "reserve": {SOURCE: 1}}


def stock(remaining, completed=0, *, finished=False):
    items = {"糖聚块": 2 + int(finished), "模组数据块": 100, BONUS: int(finished)}
    left = int(not finished)
    items.update({"糖组": 2 * left, "异铁组": left, "轻锰矿": left})
    frames = flow.warehouse(items, 260000 if finished else 260300)
    frames[1].lines.extend(battle.frame(
        ("糖×0", 130, 480), ("代糖×0", 340, 480), ("异铁×0", 550, 480), ("异铁碎片×0", 760, 480),
    ).lines)
    frames[2].lines.extend(battle.frame(
        (f"{SOURCE}×{remaining}", 320, 471), (f"{PRODUCT}×{24 * completed}", 601, 471),
    ).lines)
    return frames


def target(mood, meter, *, probe=False):
    pages = flow.replace(worker.craft(), {
        "加工干员:" + worker.ACTOR: "加工干员:" + ACTOR,
        "心情:16/24": f"心情:{mood}/24", "心情:15/24": f"心情:{mood - 4}/24",
        "消耗心情:1": "消耗心情:4",
    })
    pages[2].lines.extend(battle.frame((f"因果:{meter}/40", 288, 349)).lines)
    if probe:
        return pages[:3] + pages[5:]
    pages[3].lines.extend(battle.frame((f"副产品:{BONUS}×1", 825, 370)).lines)
    pages[4].lines.extend(battle.frame(("因果:0/40", 288, 349)).lines)
    return pages


def listing():
    return tr.page("加工站", ("基建材料", 210, 200), ("家具零件×24", 580, 300), (SOURCE, 580, 350))


def bill(meter, remaining, completed):
    return tr.page(
        "加工站", ("家具零件×24", 940, 197), ("加工数量1", 954, 410),
        ("龙门币:260300", 1010, 60), ("消耗:0", 942, 554),
        (f"持有:{24 * completed}", 931, 228), (f"{SOURCE}:{remaining}/1", 445, 435),
        ("加工干员:" + ACTOR, 260, 175), (f"心情:{24 - 4 * completed}/24", 270, 230),
        ("心情消耗:4", 281, 280), (f"因果:{meter}/40", 290, 363), ("开始加工", 1000, 650),
    )


@pytest.mark.parametrize("case", ["complete", "natural", "changed_before", "inconsistent_after"])
def test_probe_pad_rescan_use_guarantee_then_unlock_and_restore(tmp_path, monkeypatch, case):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    # Add one missing item with a live alternative on virtual 1-8. Only its actual
    # appearance on the receipt and in the depot should eliminate the battle.
    monkeypatch.setitem(mod.SPEC["costs"][0], "30103", 1)
    cfg = budget.setup(
        tmp_path, mastery=None, growth_resources=True, growth_auto_train=True,
        growth_workshop=True, base_shift=True, growth_karma=True, growth_karma_pad=True,
        karma_pad_reserves={SOURCE: 1}, karma_pad_limit=2, **growth.MOD, **linked.LINK,
    )
    batches = 2 if case == "natural" else 1
    cfg.safety.max_actions_per_run = batches + 4
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(root)
    people = {
        name: data.person(name, 2) | {"room": room, "mood": mood, "duty": "", "tired": False}
        for name, room, mood in [(ORIGINAL, "加工站", 5), (ACTOR, "", 24)]
    }
    staff = {"people": people, "rooms": {"加工站": {"staff": [ORIGINAL], "limit": 1, "level": 3}}}
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture-padding")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: staff)
    device.frames = [
        op.home(), *stock(batches + 1), *worker.inspect(ORIGINAL, 5),
        *picker.route(ORIGINAL, ACTOR, current=5, mood=24),
    ]
    for i in range(batches):
        remaining, mood = batches + 1 - i, 24 - 4 * i
        # A natural bonus on the first pad keeps the meter at 32, forcing a fresh decision.
        natural = i + 1 < batches
        bonus = [("副产品:碳素组×1", 825, 370)] if natural else []
        after = 35 if case == "inconsistent_after" else (32 if natural else 36)
        device.frames += [
            *stock(remaining, i), *worker.inspect(ACTOR, mood), *target(mood, 32, probe=True),
            tr.base(), listing(), bill(33 if case == "changed_before" else 32, remaining, i),
            battle.frame("加工完成", ("家具零件×24", 642, 340), *bonus),
            bill(after, remaining - 1, i + 1), listing(), tr.base(), op.home(),
        ]
    mood = 24 - 4 * batches
    device.frames += [
        *stock(1, batches), *worker.inspect(ACTOR, mood),
        *target(mood, 36, probe=True), *target(mood, 36), *stock(1, batches, finished=True),
        *flow.replace(mod.advance(), {
            "糖聚块100/3": "糖聚块3/3", "糖聚块97": "糖聚块0",
            BONUS + "100/1": BONUS + "1/1", BONUS + "99": BONUS + "0",
        }),
        *worker.inspect(ACTOR, mood - 4), *picker.route(ACTOR, ORIGINAL, current=mood - 4, mood=5),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        result = linked.tick(client, timer)
        view = workshop_journal.snapshot(account, root)
        if case in ("changed_before", "inconsistent_after"):
            submitted = case == "inconsistent_after"
            assert device.taps.count((580, 300)) == 1, (result["results"], device.taps[-6:])
            assert device.taps.count((1000, 650)) == int(submitted), result["results"]
            assert bool(result["pending"]) == submitted and len(ledger.pending()) == int(submitted)
            assert not view["receipts"] and (1030, 612) not in device.taps and not timer.grant
            assert view["restore"] == {"original": ORIGINAL, "current": ACTOR}
            return
        assert result["state"] == "completed" and not result["pending"], (
            result["results"], device.taps[-6:]
        )
        assert not timer.grant and result["results"][0]["verified_count"] == batches + 4
        assert len(device.taps) == len(device.frames) - 1
        assert device.taps.count((1000, 650)) == batches + 1 and device.taps.count((1030, 612)) == 1
        receipts = list(reversed(ledger.review(account)["receipts"]))
        assert [row["step"] for row in receipts] == [
            "base_shift", *(["material_craft"] * (batches + 1)), "module_training", "base_shift",
        ]
        assert receipts[1]["facts"]["padding"] == PAD
        assert receipts[-1]["facts"]["plan"] == [ORIGINAL]
        assert view["restore"] is None and view["karma"]["因果"] == 0
        guaranteed, pad, *earlier = view["receipts"]
        if case == "natural":
            first, = earlier
            assert first["meter_after"] == 32 and first["drops"] == {"碳素组": 1}
        else:
            assert not earlier
        assert pad["padding"] == PAD and pad["parts"] == {SOURCE: 1} and pad["output"] == 24
        assert pad["name"] == PRODUCT and pad["cost"] == 0 and not pad["drops"]
        assert pad["meter"]["before"] == 32 and pad["meter_after"] == 36
        assert guaranteed["meter"]["before"] == 36
        assert "padding" not in guaranteed and guaranteed["name"] == "糖聚块"
        assert guaranteed["meter_after"] == 0 and guaranteed["drops"] == {BONUS: 1}
        usage = ledger.daily_usage(account, game_date())
        assert (usage["crafted"], usage["padded"], usage["craft_lmd"]) == (batches + 1, batches, 300)
        assert usage["combat"]["spent"] == 0
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]

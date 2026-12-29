"""Synthetic authorized manual synthesis, depot rescan, skill upgrade and seat return."""

from datetime import UTC
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_growth_training as growth
import test_live_autopilot as live
import test_operator_daily as op
import test_training_daily as tr
import test_workshop_data as data
import test_workshop_flow as worker
import test_workshop_staff as picker

from core.automation import base_policy, growth_rest, staff_live, workshop_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import growth_staff

LOW, MID = "技巧概要·卷1", "技巧概要·卷2"


def stock(books, low):
    return flow.warehouse({MID: books, LOW: low, "固源岩": 15, "源岩": 0})


def listing():
    return tr.page("加工站", ("技巧概要", 199, 220), (MID, 566, 410))


def bill(actor, books, low, mood, progress):
    gauge = [(f"因果:{progress}/40", 260, 340)] if progress is not None else []
    return tr.page(
        "加工站", (MID, 880, 175), ("加工数量1", 930, 388),
        ("龙门币250000", 1100, 55), ("消耗0", 940, 533),
        (f"持有{books}", 931, 244), (f"{LOW}{low}/3", 514, 186),
        ("加工干员:" + actor, 271, 174), (f"心情:{mood}/24", 268, 229),
        ("消耗心情:1", 277, 280), *gauge, ("开始加工", 1000, 650),
    )


def synthesize(actor, books, low, before, after):
    opening = [tr.base(), listing(), bill(actor, books, low, 16, before)]
    closing = [listing(), tr.base(), op.home()]
    probe = [*opening, *closing] if before is not None else []
    return [
        *probe, *opening,
        battle.frame("加工完成", (f"{MID}×{6 - books}", 642, 340)),
        bill(actor, 6, low - 3, 15, after), *closing,
    ]


@pytest.mark.parametrize("case", ["ordinary", "guarantee", "natural", "miss", "mismatch"])
def test_one_manual_batch_then_cross_day_upgrade_and_restore(tmp_path, monkeypatch, case):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    karma = case != "ordinary"
    cfg = resources.setup(
        tmp_path, op=tr.OP, goal=tr.GOAL, reserve=0, growth_expand=True,
        material_craft=True, craft_lmd_limit=0, base_shift=True,
        growth_workshop=True, growth_book_craft=True, growth_karma=karma,
        **growth.AUTO, **linked.LINK,
    )
    cfg.safety.allow_spend_currency = True
    cfg.safety.max_actions_per_run = 2
    account = cfg.accounts[0]
    root = Path(cfg.data_dir)
    ledger = Ledger(root)
    actor = "九色鹿" if karma else "羽毛笔"
    person = data.person(actor, 2) | {"room": "", "duty": "", "mood": 16, "tired": False}
    roster = {"people": {actor: person}, "rooms": {"加工站": {"staff": [], "limit": 1}}}
    monkeypatch.setattr(staff_live, "binding", lambda *_: "workshop-fixture")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: roster)

    books, low = (5, 3) if case in ("ordinary", "miss") else (4, 6)
    before = (38 if case == "miss" else 39) if karma else None
    after = {"guarantee": 0, "natural": 39, "miss": 39, "mismatch": 1}.get(case)
    device.frames = [
        op.home(), *stock(books, low), *worker.inspect("", None),
        *picker.route("", actor, mood=16), *stock(books, low), *worker.inspect(actor, 16),
        *synthesize(actor, books, low, before, after), *stock(6, low - 3),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        first = linked.tick(client, timer)
        assert device.taps.count((1000, 650)) == 1, (first["results"], device.taps[-4:])
        assert (1000, 624) not in device.taps
        view = workshop_journal.snapshot(account, root)
        assert view["restore"] == {"original": "", "current": actor}
        if case == "mismatch":
            assert first["pending"] and not timer.grant and not view["receipts"]
            assert len(ledger.pending()) == 1
            return
        assert first["growth_wait"] and not first["pending"], first["results"]
        assert first["results"][0]["verified_count"] == 2
        assert len(device.taps) == len(device.frames) - 1
        receipt, = view["receipts"]
        assert receipt["drops"] == ({MID: 1} if books == 4 else {})
        assert receipt["category"] == "book" and receipt["output"] == 1
        assert receipt["parts"] == {LOW: 3} and receipt["worker"] == actor
        if karma:
            assert receipt["meter"] == {"name": "因果", "before": before, "limit": 40, "gain": 1}
            assert receipt["meter_after"] == view["karma"]["因果"] == after
        usage = ledger.daily_usage(account, game_date())
        assert (usage["crafted"], usage["craft_lmd"], usage["combat"]["spent"]) == (1, 0, 0)

        # The next game day must use yesterday's verified product, not pay a second batch.
        clock.instant = growth_rest.next_reset(clock.instant).astimezone(UTC)
        device.taps.clear()
        skill = flow.replace(op.path(), {MID + "15/6": MID + "6/6", MID + "9": MID + "0"})
        device.frames = [
            op.home(), *stock(6, low - 3), *skill, *worker.inspect(actor, 15),
            *picker.route(actor, "", current=15),
        ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and result["results"][0]["verified_count"] == 2, result["results"]
        assert len(device.taps) == len(device.frames) - 1
        assert device.taps.count((1000, 624)) == 1 and (1000, 650) not in device.taps
        receipts = list(reversed(ledger.review(account)["receipts"]))
        assert [row["step"] for row in receipts] == [
            "base_shift", "material_craft", "operator_training", "base_shift",
        ]
        assert receipts[1]["facts"]["product_before"] == books
        assert receipts[1]["evidence"]["product_after"] == 6
        assert workshop_journal.snapshot(account, root)["restore"] is None
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]

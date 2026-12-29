"""Promote a guard on a virtual device using only three spare specialist chips."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_operator_daily as op
import test_training_daily as tr
import test_workshop_data as data
import test_workshop_flow as worker
import test_workshop_staff as picker

from core.automation import base_policy, staff_live, workshop_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import growth_staff

GUARD, SPARE = "近卫芯片", "特种芯片"
ORIGINAL, ACTOR = "年", "风笛"


def stock(chips, spare):
    return flow.warehouse({GUARD: chips, SPARE: spare, "固源岩": 4, "装置": 3, "源岩": 0, "破损装置": 0})


def listing():
    return tr.page("加工站", ("芯片", 199, 220), (GUARD, 566, 410))


def bill(chips, spare, mood):
    return tr.page(
        "加工站", (GUARD + "×2", 880, 175), ("加工数量1", 930, 388),
        ("龙门币250000", 1100, 55), ("消耗0", 940, 533),
        (f"持有{chips}", 931, 244), (f"{SPARE}{spare}/3", 514, 186),
        ("加工干员:" + ACTOR, 271, 174), (f"心情:{mood}/24", 268, 229),
        ("消耗心情:1", 277, 280), ("开始转换", 1000, 650),
    )


def promote(chips):
    return flow.replace(op.path("elite"), {
        "精英阶段1": "精英阶段0", "当前等级70": "当前等级50",
        "目标精英阶段2": "目标精英阶段1", "精英阶段2": "精英阶段1",
        "近卫双芯片15/3": f"{GUARD}{chips}/4", "近卫双芯片12": f"{GUARD}{chips - 4}",
        "改量装置15/6": "装置3/3", "改量装置9": "装置0",
        "异铁组15/10": "固源岩4/4", "异铁组5": "固源岩0",
        "龙门币250000/120000": "龙门币250000/20000", "龙门币130000": "龙门币230000",
    })


@pytest.mark.parametrize("drop", ["", GUARD, SPARE])
def test_verified_conversion_then_promote_and_restore_original_operator(tmp_path, monkeypatch, drop):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    cfg = resources.setup(
        tmp_path, reserve=0, growth_expand=True, material_craft=True, craft_lmd_limit=0,
        growth_auto_train=True, operator_training=True, training_actions=["elite"], training_lmd_limit=20000,
        base_shift=True, growth_workshop=True, growth_chip_convert=True, **linked.LINK,
    )
    cfg.safety.allow_spend_currency = True
    cfg.safety.max_actions_per_run = 4
    account, root = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(root)
    staff = {name: data.person(name, 2) | {"room": room, "mood": mood, "duty": "", "tired": False}
             for name, room, mood in [(ORIGINAL, "加工站", 12), (ACTOR, "", 16)]}
    roster = {"people": staff, "rooms": {"加工站": {"staff": [ORIGINAL], "limit": 1}}}
    monkeypatch.setattr(staff_live, "binding", lambda *_: "fixture-chip")
    monkeypatch.setattr(staff_live, "refresh", Mock())
    monkeypatch.setattr(growth_staff, "snapshot", lambda *a, **kw: roster)
    chips, spare = 4 + int(drop == GUARD), int(drop == SPARE)
    bonus = [(f"副产品:{drop}×1", 834, 340)] if drop else []
    device.frames = [
        op.home(), *stock(2, 3), *worker.inspect(ORIGINAL, 12),
        *picker.route(ORIGINAL, ACTOR, current=12, mood=16), *stock(2, 3), *worker.inspect(ACTOR, 16),
        tr.base(), listing(), bill(2, 3, 16), battle.frame("转换完成", (GUARD + "×2", 641, 340), *bonus),
        bill(chips, spare, 15), listing(), tr.base(), op.home(),
        *stock(chips, spare), *promote(chips), *worker.inspect(ACTOR, 15),
        *picker.route(ACTOR, ORIGINAL, current=15, mood=12),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], (result["results"], device.taps[-6:])
        assert result["results"][0]["verified_count"] == 4, (result["results"], device.taps[-6:])
        assert not timer.grant and len(device.taps) == len(device.frames) - 1
        assert device.taps.count((1000, 650)) == device.taps.count((1000, 624)) == 1
        receipts = list(reversed(ledger.review(account)["receipts"]))
        assert [r["step"] for r in receipts] == [
            "base_shift", "material_craft", "operator_training", "base_shift",
        ]
        assert receipts[-1]["facts"]["plan"] == [ORIGINAL]
        assert receipts[1]["evidence"]["product_after"] == chips
        with ledger._open() as db:
            evidence, = db.execute("SELECT evidence FROM actions WHERE step='material_craft'").fetchone()
            assert json.loads(evidence)["stock"] == {SPARE: spare}
        view = workshop_journal.snapshot(account, root)
        assert view["restore"] is None
        row, = view["receipts"]
        assert row["category"] == "chip" and row["parts"] == {SPARE: 3} and row["output"] == 2
        assert row["drops"] == ({drop: 1} if drop else {})
        usage = ledger.daily_usage(account, game_date())
        assert (usage["crafted"], usage["craft_lmd"], usage["combat"]["spent"]) == (1, 0, 0)
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]

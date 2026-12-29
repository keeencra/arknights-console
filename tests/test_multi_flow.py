"""Real growth timer, one-use depot scans and recipe journal over synthetic UI frames."""

from datetime import timedelta
from pathlib import Path

import pytest
import test_base_daily as daily
import test_battles as battle
import test_growth_production_flow as line
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_training as growth
import test_live_autopilot as live
import test_mastery_timing as timing
import test_operator_daily as op
import test_training_daily as tr

from core.automation import base_policy, base_special, income_live, production_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import base_income

GOLD = "赤金"
RECORD = line.PRODUCT
ROOM = "制造站1"
FLAG = base_special.PRODUCTS[GOLD]


class Map(line.SyntheticBase):
    """Leave the raw export on gold throughout. Only settled edits may update the planner."""

    def __init__(self, session):
        super().__init__(session)
        self.snapshot["rooms"][1]["product"] = GOLD
        self.templates[FLAG] = daily.PICS[FLAG].convert("L")


def idle(product):
    page = line.room("idle")
    for row in page.lines:
        if row["text"] == RECORD:
            row["text"] = product
    page.lines.extend(battle.frame(("选择配方", 1000, 460)).lines)
    if product == GOLD:
        page.image.paste(daily.PICS[FLAG], (1065, 225))
    return page


def change(previous, target):
    return [
        line.hub(),
        idle(previous),
        battle.frame(ROOM, "选择配方", (target, 680, 365)),
        battle.frame(
            ROOM,
            "空闲",
            "生产队列0",
            "待收取0",
            "自动补货关闭",
            "原配方:" + previous,
            "目标配方:" + target,
            ("确认切换配方", 935, 560),
        ),
        idle(target),
        line.hub(),
        op.home(),
    ]


def layout(account, data, db=None):
    product = production_journal.recipes(account, data, db).get(1, GOLD)
    return [{"station": 1, "product": product, "room": ROOM}]


@pytest.mark.parametrize("case", ["complete", "manual", "early", "extra"])
def test_switch_produce_wait_collect_level_restore(tmp_path, monkeypatch, case):
    manual_change = case == "manual"
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    cfg = resources.setup(
        tmp_path,
        op=tr.OP | {"level": 69},
        goal=resources.LEVEL,
        reserve=2000,
        **(
            linked.LINK
            | growth.AUTO
            | {
                "training_actions": ["level"],
                "training_lmd_limit": 12000,
                "growth_income": True,
                "base_collect": True,
                "growth_production_limit": 1,
                "growth_multi": True,
                "growth_factories": [1],
                "growth_products": [RECORD],
            }
        ),
    )
    cfg.safety.allow_spend_currency = True
    cfg.safety.max_actions_per_run = 8
    account, data = cfg.accounts[0], Path(cfg.data_dir)
    ledger = Ledger(data)
    monkeypatch.setattr(income_live, "binding", lambda *_: "test-multi")
    monkeypatch.setattr(income_live, "IncomeBase", Map)
    monkeypatch.setattr(base_income, "slots", lambda *_: {ROOM: "slot_31"})
    monkeypatch.setattr(base_income, "layout", layout)
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: {})

    device.frames = [
        op.home(),
        *line.stock(9),
        line.hub(),
        idle(GOLD),
        line.hub(),
        op.home(),
        *change(GOLD, RECORD),
        *line.stock(9),
        *line.visit("idle"),
        *line.visit("idle", "busy"),
        *line.stock(9),
        *line.visit("busy"),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        assert not device.taps and not production_journal.state(account, data)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert result["results"][0]["verified_count"] == 2 and not ledger.pending()
        saved = production_journal.state(account, data)
        assert saved[ROOM]["original"] == GOLD and saved[ROOM]["current"] == RECORD
        assert saved[ROOM]["batch"] == 1
        assert ledger.material_scan(account)["counts"][RECORD] == 9
        usage = ledger.daily_usage(account, game_date())["base"]
        assert usage["switch_rooms"] == [1] and usage["produced"] == 1
        timing.wake_at(client, timer, device, clock, clock.instant + timedelta(hours=2))

        # The only remaining work after paying for level 70 is restoration.
        device.frames = [
            op.home(),
            *line.stock(9),
            *line.visit("ready"),
            *line.visit("ready", "receipt", "idle"),
            *line.stock(10),
            *line.level(),
            line.hub(),
            idle("初级作战记录" if manual_change else RECORD),
        ]
        if not manual_change:
            device.frames.extend([line.hub(), op.home(), *change(RECORD, GOLD)])
        if case in ("early", "extra"):
            # A separate reward has already filled the gap. Pay the level first.
            finished = line.visit("ready")
            if case == "extra":
                for row in finished[1].lines:
                    if row["text"] == "待收取1":
                        row["text"] = "待收取2"
            device.frames = [op.home(), *line.stock(10), *line.level(), *finished]
            if case == "early":
                device.frames.extend([*line.visit("ready", "receipt", "idle"),
                                      *line.visit("idle"), *change(RECORD, GOLD)])
        result = linked.tick(client, timer)
        assert not ledger.pending() and not result["growth_wait"], result["results"]
        assert len(device.taps) == len(device.frames) - 1, result["results"]
        assert device.taps.count((1000, 624)) == 1
        usage = ledger.daily_usage(account, game_date())
        assert usage["training_steps"] == 1 and usage["training_lmd"] == 11027
        if case == "extra":
            assert not usage["base"].get("harvest_rooms") and (935, 560) not in device.taps
            assert production_journal.state(account, data) == saved
            return
        assert usage["combat"]["spent"] == 0 and usage["base"]["harvest_rooms"] == [1]
        receipts = list(reversed(ledger.review(account)["receipts"]))
        assert receipts[2 if case == "early" else 3]["step"] == "operator_training"
        assert [r["facts"]["income_job"]["kind"] for r in receipts[:4] if r["step"] == "base_collect"] == [
            "switch",
            "produce",
            "harvest",
        ]
        if manual_change:
            assert len(receipts) == 4 and (935, 560) not in device.taps
            saved[ROOM].pop("batch")
            assert production_journal.state(account, data) == saved
        else:
            assert result["state"] == "completed" and not timer.grant, result["results"]
            assert len(receipts) == 5 and receipts[-1]["facts"]["income_job"] == {
                "kind": "restore",
                "station": 1,
                "previous": RECORD,
                "product": GOLD,
                "quantity": 1,
                "income": 0,
                "gold": 0,
            }
            assert not production_journal.state(account, data)
            assert usage["base"]["restore_rooms"] == [1]
            assert not client.post(linked.URL).json()["plan"]["executable_actions"]

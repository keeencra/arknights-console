"""Two simulated factories, an occupied preferred room and a single approved dualchip."""

from datetime import timedelta
from pathlib import Path

import pytest
import test_base_daily as daily
import test_battles as battle
import test_growth_currency_daily as coins
import test_growth_factory as chip
import test_growth_production_flow as line
import test_growth_sanity as linked
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_multi_flow as multi
import test_operator_daily as op
import test_riic_adjust as adjust

from core.automation import base_policy, income_live, production_journal
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import base_income

ROOM = "制造站2"
PRODUCT = chip.PRODUCT


class TwoRooms(multi.Map):
    def __init__(self, session):
        super().__init__(session)
        _, self.snapshot, _ = adjust.sample.__wrapped__()
        self.snapshot["rooms"][1].update(slot="slot_31", product=line.PRODUCT)
        self.snapshot["rooms"][2].update(slot="slot_32", product=multi.GOLD)


def hub():
    page = line.hub()
    page.lines.extend(battle.frame((ROOM, 590, 320)).lines)
    return page


def second_room(product):
    page = battle.frame(
        ROOM,
        product,
        "空闲",
        "设施等级2",
        "进驻人数1",
        "自动补货关闭",
        "待收取0",
        "生产队列0",
        ("选择配方", 990, 522),
    )
    page.image.paste(daily.PICS["Return"], (32, 15))
    if product == multi.GOLD:
        page.image.paste(daily.PICS[multi.FLAG], (1065, 225))
    return page


def visit(product):
    return [hub(), second_room(product), hub(), shop.home()]


def switch(previous, product):
    menu = []
    if product == PRODUCT:
        menu.append(battle.frame(ROOM, "选择配方", ("双芯片", 410, 290)))
    menu.append(battle.frame(ROOM, "选择配方", ("医疗双芯片", 385, 340), (product, 665, 340)))
    return [
        hub(),
        second_room(previous),
        *menu,
        battle.frame(
            ROOM,
            "空闲",
            "生产队列0",
            "待收取0",
            "自动补货关闭",
            "原配方:" + previous,
            "目标配方:" + product,
            ("确认切换配方", 930, 565),
        ),
        second_room(product),
        hub(),
        shop.home(),
    ]


def route(issue):
    pages = chip.route(station=2, product=2, packs=2)
    for index in (1, -3):
        name = "医疗双芯片" if issue == "changed_after" and index == -3 else PRODUCT
        pages[index].lines.extend(battle.frame((name, 872, 241)).lines)
    if issue == "wrong_number":
        chip.replace(pages[1], ROOM, "制造站1")
        return pages[:2]
    if issue == "changed_after":
        return pages[:-2]
    return pages


@pytest.mark.parametrize("case", ["original", "switch", "wrong_number", "changed_after"])
def test_alternate_chip_station_keeps_its_number_from_selection_to_receipt(
    tmp_path,
    monkeypatch,
    case,
):
    clock = linked.clock.__wrapped__(monkeypatch)
    monkeypatch.setattr(base_policy, "datetime", clock)
    device = linked.device.__wrapped__(tmp_path, monkeypatch)
    cfg = coins.red_setup(
        tmp_path,
        **linked.LINK,
        growth_red_stages=["AP-5"],
        growth_income=True,
        growth_multi=True,
        growth_factories=[1, 2],
        growth_station=1,
        base_collect=True,
    )
    cfg.safety.max_actions_per_run = 8
    data, account = Path(cfg.data_dir), cfg.accounts[0]
    ledger = Ledger(data)
    original = multi.GOLD if case == "switch" else PRODUCT

    def layout(account, data, db=None):
        current = production_journal.recipes(account, data, db).get(2, original)
        return [dict(line.ROOM), {"station": 2, "room": ROOM, "product": current}]

    # A fresh inspection must be strictly newer than the previous change.
    apply = income_live.apply

    def submit(s, job):
        outcome = apply(s, job)
        clock.instant += timedelta(seconds=2)
        return outcome

    monkeypatch.setattr(income_live, "apply", submit)
    monkeypatch.setattr(income_live, "binding", lambda *_: "two-factories")
    monkeypatch.setattr(income_live, "IncomeBase", TwoRooms)
    monkeypatch.setattr(base_income, "layout", layout)
    monkeypatch.setattr(base_income, "slots", lambda *_: {"制造站1": "slot_31", ROOM: "slot_32"})
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: {})

    device.frames = [
        shop.home(),
        *flow.stock(catalysts=1),
        *line.visit("busy"),
        *visit(original),
    ]
    if case == "switch":
        device.frames.extend(
            [
                *switch(original, PRODUCT),
                *flow.stock(catalysts=1),
                *line.visit("busy"),
                *visit(PRODUCT),
            ]
        )
    device.frames.extend(route(case))
    if case in ("original", "switch"):
        device.frames.extend(
            [
                *flow.stock(3, 0),
                *flow.replace(
                    op.path("elite"),
                    {
                        "近卫双芯片15/3": "近卫双芯片3/3",
                        "近卫双芯片12": "近卫双芯片0",
                    },
                ),
            ]
        )
    if case == "switch":
        device.frames.extend([*visit(PRODUCT), *switch(PRODUCT, original)])

    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert len(device.taps) == len(device.frames) - 1, result["results"]
        receipts = list(reversed(ledger.review(account)["receipts"]))
        if case == "wrong_number":
            assert not receipts and not ledger.pending() and (1020, 628) not in device.taps
            return
        assert device.taps.count((1020, 628)) == 1
        assert device.taps.count((1060, 590)) == 1
        if case == "changed_after":
            (pending,) = ledger.pending()
            assert pending["facts"]["job"]["station"] == 2 and (1000, 624) not in device.taps
            assert len(receipts) == 1 and receipts[0]["outcome"] == "pending"
            return

        assert result["state"] == "completed" and not ledger.pending(), result["results"]
        assert not timer.grant and not production_journal.state(account, data)
        assert device.taps.count((1000, 624)) == 1
        usage = ledger.daily_usage(account, game_date())
        assert usage["special"]["factory"] == 1 and usage["training_steps"] == 1
        assert usage["base"]["drones"] == usage["combat"]["spent"] == 0
        if case == "switch":
            first, order, training, last = receipts
            assert first["facts"]["income_job"]["kind"] == "switch"
            assert first["facts"]["income_job"]["product"] == PRODUCT
            assert last["facts"]["income_job"]["kind"] == "restore"
            assert last["facts"]["income_job"]["product"] == original
            assert (
                first["facts"]["income_job"]["station"]
                == last["facts"]["income_job"]["station"]
                == 2
            )
            assert device.taps.count((665, 340)) == 2 and (385, 340) not in device.taps
        else:
            order, training = receipts
        assert training["step"] == "operator_training"
        assert order["step"] == "growth_special" and order["target"] == PRODUCT
        assert order["facts"]["job"]["station"] == order["evidence"]["station"] == 2
        assert order["evidence"]["product_after"] == 3

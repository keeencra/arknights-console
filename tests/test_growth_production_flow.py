"""Virtual timer and synthetic screens from a low-sanity LS attempt to a paid level."""

from datetime import timedelta
from pathlib import Path

import test_base_daily as daily
import test_battles as battle
import test_growth_resources_daily as resources
import test_growth_sanity as linked
import test_growth_training as growth
import test_live_autopilot as live
import test_mastery_timing as timing
import test_operator_daily as op
import test_riic_adjust as adjust
import test_sanity_daily as combat
import test_training_daily as tr

from core.automation import base_policy, base_special, income_live
from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date
from core.services import base_income

PRODUCT = "中级作战记录"
ROOM = {"room": "制造站1", "station": 1, "product": PRODUCT}
FLAG = base_special.PRODUCTS["作战记录"]


class SyntheticBase:
    """Only replace the full-size base map/adapter. Keep the actual inspection and submission code."""

    def __init__(self, session):
        self.live = session
        self.policy = session.account.autopilot.daily
        self.reader = daily.Reader(None)
        self.day = game_date()
        self.period = session.base_period
        self.usage = session.ledger.daily_usage(session.account, self.day)["base"]
        self.templates = {k: daily.PICS[k].convert("L") for k in ("Return", FLAG)}
        _, self.snapshot, _ = adjust.sample.__wrapped__()
        rooms = [r for r in self.snapshot["rooms"] if r["product"] != "赤金"]
        self.snapshot["rooms"] = rooms
        rooms[1]["product"] = PRODUCT
        self.check = session.check

    def enter(self):
        s = self.live
        s.tap(s.home(), 940, 500)
        self.identified = True
        self.drones = self.reader.base(s.capture().image)

    def leave(self, image):
        assert self.reader.base(image) == self.drones
        self.live.tap(self.live.capture(), 40, 30)
        self.identified = False


def hub():
    page = battle.frame(("进驻总览", 90, 120), ("制造站1", 390, 320))
    page.image.info["drones"] = 80
    return page


def room(state):
    # At first automatic refill is on. The next cycle must read the switch again.
    ready, busy = state == "ready", state == "busy"
    extra = (
        ["剩余时间02:00:00"]
        if busy
        else ([("收取产物", 980, 555)] if ready else ["生产数量1", ("开始生产", 980, 555)])
    )
    page = battle.frame(
        "制造站1",
        PRODUCT,
        "生产效率+50%",
        "进驻人数1",
        "自动补货开启" if state == "refill" else "自动补货关闭",
        "生产完成" if ready else "生产中" if busy else "空闲",
        f"待收取{int(ready)}",
        f"生产队列{int(busy)}",
        *extra,
    )
    page.image.paste(daily.PICS["Return"], (32, 15))
    page.image.paste(daily.PICS[FLAG], (1065, 225))
    return page


def visit(*states):
    screens = [
        battle.frame("获得物资", PRODUCT + "×1") if state == "receipt" else room(state)
        for state in states
    ]
    return [hub(), *screens, hub(), op.home()]


def stock(count):
    return growth.warehouse(resources.RECORDS | {PRODUCT: count, "龙门币": 250000})


def level():
    pages = op.path("level")
    for index in (2, 3):
        for line in pages[index].lines:
            for name in resources.RECORDS:
                if line["text"].startswith(name):
                    amount = 10 if name == PRODUCT else 0
                    line["text"] = name + (f"{amount}/{amount}" if index == 2 else "0")
    return pages


def test_recovery_then_produce_wait_harvest_and_pay_level_once(tmp_path, monkeypatch):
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
            }
        ),
    )
    cfg.safety.allow_spend_currency = True
    account, ledger = cfg.accounts[0], Ledger(Path(cfg.data_dir))
    monkeypatch.setattr(income_live, "binding", lambda *_: "bound-record")
    monkeypatch.setattr(income_live, "IncomeBase", SyntheticBase)
    monkeypatch.setattr(base_income, "layout", lambda *_: [dict(ROOM)])
    monkeypatch.setattr(base_income, "snapshot", lambda *args, **kwargs: {})

    # 9,000 XP is 605 short. LS-6 costs 36 sanity but the first check finds only 35.
    device.frames = [
        op.home(),
        *stock(9),
        *visit("refill"),
        combat.recent(35, "LS-6"),
        combat.detail(35, stage="LS-6", cost=36),
        combat.menu(),
        op.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert result["results"][0]["verified_count"] == 0 and not ledger.pending()
        timing.wake_at(client, timer, device, clock, clock.instant + timedelta(minutes=6))

        # A newly available station can cover the deficit. The post-submit scan is
        # still 9,000 XP and the running clock, not the receipt, determines the wake.
        device.frames = [
            op.home(),
            *stock(9),
            *visit("idle"),
            *visit("idle", "busy"),
            *stock(9),
            *visit("busy"),
        ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and result["growth_wait"], result["results"]
        assert result["results"][0]["verified_count"] == 1 and not ledger.pending()
        assert ledger.material_scan(account)["counts"][PRODUCT] == 9
        usage = ledger.daily_usage(account, game_date())
        assert usage["base"]["produced"] == 1 and not usage["training_steps"]
        timing.wake_at(client, timer, device, clock, clock.instant + timedelta(hours=2))

        # The last physical count before levelling must include the actual receipt.
        device.frames = [
            op.home(),
            *stock(9),
            *visit("ready"),
            *visit("ready", "receipt", "idle"),
            *stock(10),
            *level(),
        ]
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 2, result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert len(device.taps) == len(device.frames) - 1 and device.taps.count((1000, 624)) == 1
        usage = ledger.daily_usage(account, game_date())
        assert usage["combat"]["spent"] == 0
        assert (usage["training_steps"], usage["training_lmd"]) == (1, 11027)
        assert usage["base"]["supply"] == ["harvest"] and usage["base"]["produced"] == 1
        levelled, harvest, production = ledger.review(account)["receipts"]
        assert levelled["step"] == "operator_training"
        assert harvest["evidence"]["received"] == production["evidence"]["queue"] == 1
        assert not client.post(linked.URL).json()["plan"]["executable_actions"]

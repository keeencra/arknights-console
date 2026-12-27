"""Synthetic shop pages with a real in-process rotation, receipt journal and fake clock."""

from datetime import datetime
from pathlib import Path

import pytest
import test_live_autopilot as live
import test_purchases as shop
import test_rotation as rot
from pydantic import ValidationError

from core.automation import cert_policy, rotation
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AutopilotAccountPolicy
from core.planners import monthly_card, operations
from core.planners.monthly_card import BEIJING_TZ, game_date


@pytest.fixture
def device(tmp_path, monkeypatch):
    return rot.devices.__wrapped__(tmp_path, monkeypatch)[0]


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        at = datetime(2027, 1, 1, 3, 30, tzinfo=BEIJING_TZ)

        @classmethod
        def now(cls, tz=None):
            return cls.at.astimezone(tz)

    monkeypatch.setattr(monthly_card, "datetime", Clock)
    monkeypatch.setattr(operations, "datetime", Clock)
    monkeypatch.setattr(rotation, "utc_now", lambda: Clock.at)
    return Clock


def config(root, *, green=True, yellow=False):
    cfg = live.fixture_config(
        root,
        rotate=True,
        allow_event_clear=False,
        allow_cert_redeem=True,
        cert_rotation=True,
        max_green_spend=120,
        green_cert_mode="tier1" if green else "off",
        green_cert_reserve=100,
        green_cert_items=["tier1_headhunt"],
        yellow_cert_mode="pulls_258" if yellow else "off",
        yellow_cert_reserve=180,
    )
    cfg.safety.allow_spend_currency = True
    cfg.accounts[0].emulator.expected_resolution = (1920, 1080)
    cfg.rotation.resume_tasks = True
    return cfg


def home():
    return shop.frame(
        ("UID:" + live.UID, 160, 180),
        ("理智", 200, 270),
        ("仓库", 200, 360),
        ("任务", 200, 420),
        ("采购中心", 1220, 680),
    )


def finish():
    return [shop.frame(("首页", 500, 320), ("终端", 880, 320)), home()]


def green_pages(*, before=160, after=100):
    return [
        home(),
        shop.procurement(),
        shop.cert_page(green=before),
        shop.cert_bill(green=before),
        shop.cert_page(green=after),
        *finish(),
    ]


def yellow_pages(done=0, stop=5, initial=438):
    amount = initial - sum(c for _, _, c in cert_policy.YELLOW_PACKS[:done])
    pages = [
        home(),
        shop.procurement(),
        shop.cert_page(currency="yellow", yellow=amount, name=cert_policy.YELLOW_PACKS[done][0]),
    ]
    for idx in range(done, stop):
        name, units, price = cert_policy.YELLOW_PACKS[idx]
        pages.append(
            shop.cert_bill(kind="yellow", name=name, price=price, units=units, yellow=amount)
        )
        amount -= price
        next_name = cert_policy.YELLOW_PACKS[idx + 1][0] if idx < 4 else "已售罄"
        pages.append(shop.cert_page(currency="yellow", yellow=amount, name=next_name))
    return pages


def submit(client, plan=None):
    result = live.run(
        client, plan or rot.preview(client), confirm_rotation=True, confirm_spend=True
    )
    assert result.status_code == 202, result.text
    return live.completed(client)


def progress(client):
    return client.get("/api/operations").json()["accounts"][0]["computed"]["cert_progress"]


def test_opt_in_guard_and_separate_consent(tmp_path, device):
    cfg = config(tmp_path)
    p = cfg.accounts[0].autopilot
    assert not AutopilotAccountPolicy().cert_rotation
    with pytest.raises(ValidationError):
        AutopilotAccountPolicy(cert_rotation="yes")
    p.cert_rotation = False
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["actions"]
        assert live.preview(client)["executable_actions"] == 1
    p.cert_rotation = True
    cfg.safety.allow_spend_currency = False
    with live.client_for(tmp_path, cfg) as client:
        assert "全局" in rot.preview(client)["actions"][0]["blocked_reason"]
    cfg.safety.allow_spend_currency = True
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]
    cfg.safety.read_only_mode = False
    with live.client_for(tmp_path, cfg) as client:
        p = rot.preview(client)
        assert [r["step"] for r in p["actions"]] == ["cert_redeem"]
        assert live.run(client, p, confirm_rotation=True).status_code == 403
        assert live.run(client, p, confirm_spend=True).status_code == 403
        assert not device.taps and not device.connect_bound.called


def test_green_only_reconciles_receipt_across_runs_and_scopes(tmp_path, device):
    cfg = config(tmp_path)
    device.frames = green_pages()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1 and not result["checkpoint"]
        assert not rot.preview(client)["executable_actions"]
        assert not live.preview(client)["executable_actions"]
        assert progress(client)["green_spent"] == 60
        assert progress(client)["green_paid"] == [[1, "寻访凭证"]]
        assert len(device.taps) == 6
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.preview(client)["executable_actions"]


def test_both_currencies_verify_full_pack_then_green(tmp_path, device):
    cfg = config(tmp_path, yellow=True)
    device.frames = yellow_pages() + [
        shop.cert_page(yellow=180),
        shop.cert_bill(yellow=180),
        shop.cert_page(green=100, yellow=180),
        *finish(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 6
        assert "38 抽" in result["results"][0]["message"]
        u = progress(client)
        assert (u["yellow_tiers"], u["yellow_spent"], u["yellow_pulls"], u["green_spent"]) == (
            5,
            258,
            38,
            60,
        )
        assert not rot.preview(client)["executable_actions"]
        assert len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize("balance", [0, 257, 258, 437])
def test_insufficient_yellow_preserves_reserve_and_still_buys_green(tmp_path, device, balance):
    cfg = config(tmp_path, yellow=True)
    device.frames = [
        home(),
        shop.procurement(),
        shop.cert_page(yellow=balance),
        shop.cert_bill(yellow=balance),
        shop.cert_page(yellow=balance, green=100),
        *finish(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert "未购买" in result["results"][0]["message"]
        assert progress(client)["yellow_spent"] == 0 and progress(client)["green_spent"] == 60
        assert device.taps.count((1380, 870)) == 1


@pytest.mark.parametrize("balance", [0, 99, 100])
def test_green_at_floor_is_normal_skip(tmp_path, device, balance):
    cfg = config(tmp_path)
    device.frames = [home(), shop.procurement(), shop.cert_page(green=balance), *finish()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed" and result["results"][0]["outcome"] == "observed"
        assert "保底" in result["results"][0]["message"]
        assert progress(client)["green_spent"] == 0 and (1380, 870) not in device.taps


def test_partial_yellow_resume_uses_exact_remaining_tiers(tmp_path, device):
    cfg = config(tmp_path, green=False, yellow=True)
    cfg.safety.max_actions_per_run = 5
    device.frames = yellow_pages(stop=3) + [shop.cert_bill(kind="yellow", yellow=370, price=10)]
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "partial" and not r["pending"], r["results"]
        assert r["checkpoint"]["budget"] == 2 and progress(client)["yellow_spent"] == 68
        assert device.taps.count((1380, 870)) == 3
    device.taps.clear()
    device.frames = yellow_pages(done=3) + finish()
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "resume")
        month = plan["actions"][0]["cert_months"][0]
        assert month["yellow_tiers"] == 3 and month["yellow_left"] == 190
        result = submit(client, plan)
        assert result["state"] == "completed" and not result["checkpoint"], result["results"]
        assert device.taps.count((1380, 870)) == 2 and progress(client)["yellow_pulls"] == 38


def test_unknown_yellow_debit_holds_all_then_manual_never_replays(tmp_path, device):
    cfg = config(tmp_path, green=False, yellow=True)
    device.frames = yellow_pages(stop=1)
    device.frames[-1] = shop.cert_page(currency="yellow", yellow=430)
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "pending" and not r["checkpoint"]["available"]
        assert not rot.preview(client)["executable_actions"]
        body = {"id": r["pending"][0]["id"], "confirm": True, "applied": True}
        assert client.post(live.BASE + "resolve", json=body).status_code == 200
        assert progress(client)["yellow_manual"]
        assert not rot.preview(client)["executable_actions"]
        assert device.taps.count((1380, 870)) == 1


def test_month_end_timed_dispatch_and_fresh_stock(tmp_path, device, clock):
    cfg = config(tmp_path)
    cfg.rotation.times = ["03:40", "04:00"]
    device.frames = green_pages()
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "timed")
        months = plan["actions"][0]["cert_months"]
        assert [m["period"] for m in months] == ["2026-12", "2027-01"]
        assert months[0]["resets_at"] == "2027-01-01T04:00:00+08:00"
        assert (
            live.run(client, plan, confirm_rotation=True, confirm_spend=True).json()["state"]
            == "armed"
        )
        timer = client.app.state.rotation_timer
        g = timer.grant
        for period in ("2026-12", "2027-01"):
            device.taps.clear()
            clock.at = datetime.fromisoformat(g.slots[0])
            timer.tick(g)
            r = live.completed(client)
            assert r["state"] == "completed" and len(device.taps) == 6, r["results"]
            assert progress(client)["period"] == period and progress(client)["green_spent"] == 60
            assert not rot.preview(client)["executable_actions"]
        assert not timer.grant
        assert len(Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]) == 2


def test_stale_month_grant_and_unknown_charge_across_reset(tmp_path, device, clock):
    cfg = config(tmp_path)
    device.frames = green_pages(after=101)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        clock.at = clock.at.replace(hour=4, minute=0)
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 409
        assert not device.taps
        clock.at = clock.at.replace(hour=3, minute=59)
        assert submit(client)["state"] == "pending"
        clock.at = clock.at.replace(hour=4, minute=0)
        assert not rot.preview(client)["executable_actions"]
        assert progress(client)["green_spent"] == 0


def facts(kind="green", cost=60, before=160, tier=1, units=1):
    return {
        "currency": kind,
        "tier": tier,
        "before": before,
        "cost": cost,
        "expected": before - cost,
        "quantity": 1,
        "unit_price": cost,
        "per_pack": units,
        "cert_period": game_date()[:7],
    }


@pytest.mark.parametrize(
    "name, changes",
    [
        ("寻访凭证", {"cert_period": "1990-01"}),
        ("寻访凭证", {"before": 159, "expected": 99}),
        ("寻访凭证", {"tier": 2}),
        ("龙门币", {}),
        ("寻访凭证", {"unit_price": 1}),
        ("寻访凭证", facts("yellow", 10, 437)),
        ("寻访凭证", facts("yellow", 18, 438, 2, 2)),
        ("寻访凭证", facts("yellow", 10, 438, 1, 2)),
        ("寻访凭证", facts("yellow", 11, 438)),
    ],
)
def test_claim_transaction_refuses_invalid_bill(tmp_path, name, changes):
    cfg = config(tmp_path, yellow=True)
    db = Ledger(Path(cfg.data_dir))
    with pytest.raises(SafetyViolationError):
        db.claim(cfg.accounts[0], "cert_redeem", name, facts() | changes)
    assert not db.pending()


def test_month_cap_survives_rename_and_manual_resolution_but_not_uid_switch(tmp_path):
    cfg = config(tmp_path)
    a = cfg.accounts[0]
    p = a.autopilot
    p.green_cert_items.append("tier1_recruit")
    p.max_green_spend = 85
    db = Ledger(Path(cfg.data_dir))
    token = db.claim(a, "cert_redeem", "寻访凭证", facts())
    db.close(token, "manual_applied", {"manual": True})
    a.id = "renamed"
    with pytest.raises(SafetyViolationError):
        db.claim(a, "cert_redeem", "招聘许可", facts(cost=26))
    with pytest.raises(SafetyViolationError):
        db.claim(a, "cert_redeem", "寻访凭证", facts(cost=10))
    m = game_date()[:7]
    assert cert_policy.scope(p, db.cert_usage(a, m))["green_left"] == 25
    p.expected_uid = "76543210"
    assert db.cert_usage(a, m)["green_spent"] == 0


def test_zero_reserve_exact_258_and_next_month_fresh_set(tmp_path, device, clock):
    cfg = config(tmp_path, green=False, yellow=True)
    cfg.accounts[0].autopilot.yellow_cert_reserve = 0
    device.frames = yellow_pages(initial=258) + finish()
    with live.client_for(tmp_path, cfg) as client:
        assert submit(client)["state"] == "completed"
        assert progress(client)["yellow_pulls"] == 38
        assert not rot.preview(client)["executable_actions"]
        clock.at = clock.at.replace(hour=4, minute=0)
        month = rot.preview(client)["actions"][0]["cert_months"][0]
        assert month["yellow_tiers"] == 0 and month["yellow_left"] == 258
        assert progress(client)["yellow_spent"] == 0
        assert device.taps.count((1380, 870)) == 5


def test_reconnect_restarts_at_next_confirmed_tier(tmp_path, device):
    cfg = config(tmp_path, green=False, yellow=True)
    cfg.rotation.reconnect = True
    popup = shop.frame(("网络连接中断", 900, 440), ("重新连接", 1223, 768))
    device.frames = yellow_pages(stop=2) + [popup] + yellow_pages(done=2) + finish()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 5
        assert progress(client)["yellow_spent"] == 258
        assert device.taps.count((1380, 870)) == 5
        assert len(device.taps) == len(device.frames) - 1


def test_previous_month_slots_cannot_authorize_new_month(tmp_path, device, clock):
    cfg = config(tmp_path)
    cfg.rotation.times = ["03:45"]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "timed")
        slot = plan["rotation"]["slots"][0]
        clock.at = clock.at.replace(hour=4, minute=0)
        with pytest.raises(RuntimeError):
            rotation.check_due(plan, rot.preview(client), slot)
        assert not device.taps


def test_not_enough_actions_for_five_tiers_is_blocked_before_start(tmp_path, device):
    cfg = config(tmp_path, green=False, yellow=True)
    cfg.safety.max_actions_per_run = 4
    with live.client_for(tmp_path, cfg) as client:
        p = rot.preview(client)
        assert not p["executable_actions"] and "额度" in p["actions"][0]["blocked_reason"]
        assert not device.connect_bound.called


@pytest.mark.parametrize("cancel", [True, False])
def test_green_charge_over_floor_is_never_confirmed(tmp_path, device, cancel):
    cfg = config(tmp_path)
    bill = shop.cert_bill(green=159)
    if cancel:
        bill.lines.extend(shop.frame(("取消", 620, 870)).lines)
    device.frames = [
        home(),
        shop.procurement(),
        shop.cert_page(green=159),
        bill,
        shop.cert_page(green=159),
        *finish(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert (1380, 870) not in device.taps and not r["pending"]
        assert progress(client)["green_spent"] == 0
        if cancel:
            assert r["state"] == "completed" and (620, 870) in device.taps
        else:
            assert r["state"] == "not_executed" and len(device.taps) == 3


def test_green_second_tier_uses_remaining_budget_and_locked_tab(tmp_path, device):
    cfg = config(tmp_path)
    p = cfg.accounts[0].autopilot
    p.green_cert_mode = "tier1_tier2"
    p.green_cert_items.append("tier2_headhunt")
    first = shop.cert_page(green=160)
    first.lines.extend(shop.frame(("进入下一层", 890, 920)).lines)
    device.frames = [
        home(),
        shop.procurement(),
        shop.cert_page(green=220),
        shop.cert_bill(green=220),
        first,
        shop.cert_page(green=160, tier=2),
        shop.cert_bill(green=160),
        shop.cert_page(green=100, tier=2),
        *finish(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "completed", r["results"]
        assert progress(client)["green_paid"] == [[1, "寻访凭证"], [2, "寻访凭证"]]
        assert progress(client)["green_spent"] == 120
        assert not rot.preview(client)["executable_actions"]

"""Opt-in event routing, real ledger, synthetic OCR and adapters only."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_purchases as shop
import test_recovery as recovery
import test_rotation as rot
import test_sanity_daily as combat
from pydantic import ValidationError

from core.automation import checkpoints, rotation
from core.automation.ledger import Ledger
from core.config import EventRotationPolicy
from core.planners.monthly_card import BEIJING_TZ

WINDOW = {
    "enabled": True,
    "starts_at": "2020-01-01T16:00",
    "stages_end": "2099-12-25T04:00",
    "shop_end": "2099-12-31T23:59",
    "farm_stage": "AB-1",
    "farm_runs": 2,
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return rot.devices.__wrapped__(tmp_path, monkeypatch)[0]


def config(tmp_path, *, normal=False, store=False, battle=True, **overrides):
    cfg = combat.config(tmp_path, combat.FARM | combat.CLEAR if normal else {})
    cfg.rotation.resume_tasks = True
    a = cfg.accounts[0]
    p = a.autopilot
    p.rotate = True
    p.event_rotation = EventRotationPolicy(**(WINDOW | overrides))
    p.allow_event_clear = battle
    p.max_auto_stages_per_day = 4
    if store:
        a.emulator.expected_resolution = (1920, 1080)
        p.event_name = "远航活动"
        p.allow_activity_shop = True
        p.activity_shop_name = "远航商店"
        p.max_event_spend = 15
        cfg.safety.allow_spend_currency = True
    return cfg


def course(n, stage="AB-1"):
    return [
        live.home(),
        battle.frame("常态事务", "<测试活动>活动已开放"),
        battle.frame(stage),
        combat.detail(n, stage=stage),
        battle.squad(stage),
        battle.settled(stage),
        combat.detail(n - 6, stage=stage),
        combat.menu(),
    ]


def store_frames(close="2099/12/31 23:59"):
    start = shop.frame(
        ("UID:" + live.UID, 160, 180),
        ("理智", 200, 270),
        ("仓库", 200, 360),
        ("任务", 200, 420),
        ("采购中心", 1220, 680),
        ("《远航活动》活动已开放", 1500, 330),
    )
    return [
        start,
        shop.landing(),
        shop.event_page(end=close),
        shop.event_bill(),
        shop.event_bill(qty=3, total=15),
        shop.event_page(85, cleared=True),
        shop.frame(("首页", 600, 500), ("终端", 900, 500)),
        start,
    ]


def submit(client, plan=None):
    response = live.run(
        client, plan or rot.preview(client), confirm_rotation=True, confirm_spend=True
    )
    assert response.status_code == 202, response.text
    return live.completed(client)


def active(plan):
    return [row["step"] for row in plan["actions"] if not row.get("blocked_reason")]


@pytest.mark.parametrize(
    "patch",
    [
        {"starts_at": ""},
        {"starts_at": "2026-02-30T01:30"},
        {"shop_end": "2099-12-24T04:00"},
        {"farm_stage": "AB-EX-1"},
        {"farm_runs": 51},
        {"farm_runs": True},
        {"enabled": "false"},
        {"stages_end": "2099-12-25T04:00Z"},
    ],
)
def test_strict_calendar(patch):
    with pytest.raises(ValidationError):
        EventRotationPolicy(**(WINDOW | patch))


def test_clear_then_farm_with_shared_receipts_and_no_normal_drain(tmp_path, device):
    cfg = config(tmp_path, normal=True)
    original = cfg.accounts[0].autopilot.daily.model_dump()
    device.frames = course(44) + course(38) + course(32) + [live.home()]
    with live.client_for(tmp_path, cfg) as client:
        p = rot.preview(client)
        assert active(p) == ["event_clear", "event_farm"]
        assert p["actions"][0]["uses_resources"]
        assert [r["step"] for r in p["actions"][2:]] == ["material_farm", "sanity_clear"]
        assert live.run(client, p, confirm_rotation=True).status_code == 403 and not device.taps
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert [a["verified_count"] for a in result["results"]] == [1, 2, 0, 0]
        assert not result["checkpoint"] and not result["pending"]
        assert active(rot.preview(client)) == []
        assert cfg.accounts[0].autopilot.daily.model_dump() == original
        assert len(device.taps) == 24


@pytest.mark.parametrize("mode", ["off", "solo", "shop", "inactive"])
def test_no_scope_leakage(tmp_path, device, mode):
    cfg = config(tmp_path, normal=True, store=True, battle=mode != "shop")
    p = cfg.accounts[0].autopilot
    p.allow_cert_redeem = p.allow_sss = True
    if mode == "off":
        p.event_rotation.enabled = False
    if mode == "inactive":
        p.event_rotation.starts_at = "2099-12-20T16:00"
    with live.client_for(tmp_path, cfg) as client:
        plan = (
            client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            if mode == "solo"
            else rot.preview(client)
        )
        assert active(plan) == (
            (["activity_shop_redeem"] if mode == "shop" else []) + ["material_farm", "sanity_clear"]
        )
        assert not device.connect_bound.called


def test_deadlines_and_timed_grant_review_both_branches(tmp_path, device, monkeypatch):
    cfg = config(
        tmp_path,
        normal=True,
        store=True,
        starts_at="2026-12-26T08:00",
        stages_end="2026-12-26T10:00",
        shop_end="2026-12-26T12:00",
    )
    cfg.accounts[0].autopilot.post_shop_clear_action = "keep_farming_event"
    cfg.rotation.times = ["09:00", "11:00", "12:00"]
    at = datetime(2026, 12, 26, 7, tzinfo=BEIJING_TZ)
    monkeypatch.setattr(rotation, "utc_now", lambda: at)
    normal = ["material_farm", "sanity_clear"]
    with live.client_for(tmp_path, cfg) as client:
        assert active(rot.preview(client)) == normal
        timed = rot.preview(client, "timed")
        assert active(timed) == ["event_clear", "event_farm", "activity_shop_redeem", *normal]
        for i, expected in enumerate(
            [
                ["event_clear", "event_farm", "activity_shop_redeem"],
                ["activity_shop_redeem", *normal],
                normal,
            ]
        ):
            slot = timed["rotation"]["slots"][i]
            at = datetime.fromisoformat(slot)
            plan = rot.preview(client)
            assert active(plan) == expected
            rotation.check_due(timed, plan, slot)
            if i == 0:
                plan["actions"][0]["targets"].append("AB-7")
                with pytest.raises(RuntimeError):
                    rotation.check_due(timed, plan, slot)
        assert not device.taps


def test_shop_only_confirmation_and_verified_sellout(tmp_path, device):
    cfg = config(tmp_path, store=True, battle=False)
    device.frames = store_frames()
    with live.client_for(tmp_path, cfg) as client:
        assert active(rot.preview(client)) == ["activity_shop_redeem"]
        assert live.run(client, rot.preview(client), confirm_rotation=True).status_code == 403
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 1
        assert not active(rot.preview(client))
    a = cfg.accounts[0]
    usage = Ledger(Path(cfg.data_dir)).event_usage(a)
    assert usage == {"runs": 0, "spent": 15, "paid": ["D32钢"], "sold_out": True}
    a.autopilot.event_rotation.starts_at = "2021-01-01T16:00"
    assert not Ledger(Path(cfg.data_dir)).event_usage(a)["sold_out"]


def test_shop_wrong_expiry_blocks_before_item_tap(tmp_path, device):
    cfg = config(tmp_path, store=True, battle=False)
    device.frames = store_frames("2099/12/30 23:59")
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert "关店时间" in result["results"][0]["message"]
        assert len(device.taps) == 2 and not result["pending"]


def test_verified_sellout_early_restore_only_when_selected(tmp_path, device):
    cfg = config(tmp_path, store=True, normal=True)
    a = cfg.accounts[0]
    ledger = Ledger(Path(cfg.data_dir))
    ledger.mark_sold_out(a)
    with live.client_for(tmp_path, cfg) as client:
        assert active(rot.preview(client)) == ["material_farm", "sanity_clear"]
    a.autopilot.post_shop_clear_action = "keep_farming_event"
    with live.client_for(tmp_path, cfg) as client:
        assert active(rot.preview(client)) == ["event_clear", "event_farm"]


def test_failure_after_first_receipt_resumes_only_unfinished_battles(tmp_path, device):
    cfg = config(tmp_path)
    device.frames = course(40) + [live.home(), battle.frame("无关页面")]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "partial", result["results"]
        assert result["checkpoint"]["remaining"] == 1 and not result["pending"]
    device.frames = course(34) + course(28) + [live.home()]
    device.taps.clear()
    with live.client_for(tmp_path, cfg) as client:
        resume = rot.preview(client, "resume")
        assert active(resume) == ["event_farm"]
        result = submit(client, resume)
        assert result["state"] == "completed" and not result["checkpoint"], result["results"]
        assert result["results"][0]["verified_count"] == 2


def test_unknown_settlement_does_not_retry_or_replay(tmp_path, device):
    cfg = config(tmp_path)
    device.frames = course(40)[:5] + [battle.settled("AB-2")]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending" and len(device.taps) == 5
        assert not result["checkpoint"]["available"]
        assert not active(rot.preview(client))


def test_reserve_and_single_run_enforced(tmp_path, device):
    cfg = config(tmp_path)
    cfg.accounts[0].autopilot.daily.sanity_reserve = 15
    device.frames = course(20)[:4] + [combat.menu(), live.home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert not result["pending"] and len(device.taps) == 5
        assert "保留" in result["results"][0]["message"]
    device.taps.clear()
    device.frames = course(50)
    device.frames[3] = combat.detail(50, ("×2", 990, 589), stage="AB-1")
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "not_executed" and len(device.taps) == 3


def test_preceding_edition_is_not_authority_for_farm(tmp_path, device):
    cfg = config(tmp_path)
    a = cfg.accounts[0]
    ledger = Ledger(Path(cfg.data_dir))
    token = ledger.claim(a, "event_clear", "AB-1", {})
    ledger.close(token, "verified", {"stage": "AB-1", "stars": 3, "difficulty": "normal"})
    new_start = datetime.now(BEIJING_TZ) + timedelta(minutes=1)
    assert not ledger.farmable(a, new_start)
    assert ledger.stages(a, start=new_start) == ["AB-1"]
    assert not ledger.stages(a)
    assert ledger.farmable(a) == {"AB-1"}


def test_checkpoint_jobs_can_shrink_but_not_change():
    first = checkpoints.Item.from_row(
        {
            "account_id": "test",
            "step": "event_clear",
            "targets": ["AB-1", "AB-2"],
            "job_hashes": {"AB-1": "x", "AB-2": "y"},
        }
    )
    assert first.permits(first.model_copy(update={"stages": {"AB-2": "y"}}))
    assert not first.permits(first.model_copy(update={"stages": {"AB-2": "z"}}))
    assert not first.permits(first.model_copy(update={"stages": {"AB-3": "z"}}))


def test_timed_job_bytes_change_cancels_before_login(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, farm_runs=0)
    cfg.rotation.times = ["08:00"]
    a = cfg.accounts[0]
    a.autopilot.copilot_dir = str(tmp_path)
    (Path(a.maa_dir) / "MaaCore.dll").touch()
    job = tmp_path / "AB-1.json"
    job.write_bytes(b'{"stage_name":"AB-1","actions":[{"type":"SpeedUp"}]}')
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "timed")
        assert plan["actions"][0]["method"] == "copilot"
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 202
        timer = client.app.state.rotation_timer
        slot = datetime.fromisoformat(timer.grant.slots[0])
        job.write_bytes(job.read_bytes() + b" ")
        monkeypatch.setattr(rotation, "utc_now", lambda: slot)
        timer.tick(timer.grant)
        assert timer.grant is None and not device.connect_bound.called


def test_reconnect_between_farms_recounts_receipts(tmp_path, device):
    cfg = config(tmp_path)
    cfg.rotation.reconnect = True
    device.frames = (
        course(54) + course(48) + [live.home(), recovery.popup()] + course(42) + [live.home()]
    )
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert recovery.events(result) == ["network", "restored"]
        assert [r["verified_count"] for r in result["results"]] == [1, 2]
        assert len(device.taps) == len(device.frames) - 1


def test_timer_dispatches_only_the_original_normal_stage_after_close(tmp_path, device, monkeypatch):
    at = datetime(2029, 3, 7, 8, tzinfo=BEIJING_TZ)
    monkeypatch.setattr(rotation, "utc_now", lambda: at)
    cfg = config(tmp_path, normal=True, stages_end="2029-03-07T10:00", farm_runs=0)
    p = cfg.accounts[0].autopilot
    p.daily.sanity_clear = False
    cfg.rotation.times = ["09:00", "10:00"]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "timed")
        assert active(plan) == ["event_clear", "material_farm"]
        assert [len(row["event_slots"]) for row in plan["actions"]] == [1, 1]
        response = live.run(client, plan, confirm_spend=True, confirm_rotation=True)
        assert response.json()["state"] == "armed" and not device.taps
        timer = client.app.state.rotation_timer
        grant = timer.grant
        at = at.replace(hour=9)
        device.frames = course(46) + [live.home()]
        timer.tick(grant)
        result = live.completed(client)
        assert result["state"] == "completed" and timer.grant, result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 0]
        device.taps.clear()
        device.frames = [
            live.home(),
            combat.recent(40),
            combat.detail(40),
            *combat.course(40),
            combat.menu(),
            live.home(),
        ]
        at = at.replace(hour=10)
        timer.tick(grant)
        result = live.completed(client)
        assert result["state"] == "completed" and timer.grant is None, result["results"]
        assert [r["verified_count"] for r in result["results"]] == [0, 1]
        assert Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"][0]["target"] == "1-7"


def test_change_during_navigation_never_starts_battle(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, normal=True, stages_end="2029-03-07T10:00")
    device.frames = course(50)
    at = datetime(2029, 3, 7, 9, tzinfo=BEIJING_TZ)
    monkeypatch.setattr(
        rotation, "utc_now", lambda: at.replace(hour=10) if len(device.taps) >= 4 else at
    )
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert "活动时段已切换" in result["last_error"] and len(device.taps) == 4
        assert not result["pending"] and not result["checkpoint"]
        assert active(rot.preview(client)) == ["material_farm", "sanity_clear"]


def test_unconfirmed_sanity_charge_never_grants_farm(tmp_path, device):
    cfg = config(tmp_path)
    device.frames = course(50)
    device.frames[6] = combat.detail(50, stage="AB-1")
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending" and len(device.taps) == 6
        assert not Ledger(Path(cfg.data_dir)).farmable(cfg.accounts[0])


def test_daily_cap_is_shared_with_clear(tmp_path, device):
    cfg = config(tmp_path, farm_runs=5)
    cfg.accounts[0].autopilot.max_auto_stages_per_day = 2
    device.frames = course(42) + course(36) + [live.home()]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1]
        assert not active(rot.preview(client))


def test_manual_receipt_counts_for_shop_budget_but_cannot_unlock_farm(tmp_path, device):
    cfg = config(tmp_path, store=True)
    a = cfg.accounts[0]
    ledger = Ledger(Path(cfg.data_dir))
    token = ledger.claim(a, "event_clear", "AB-1", {})
    ledger.close(token, "manual_applied", {"manual": True})
    token = ledger.claim(a, "activity_shop_redeem", "D32钢", {"currency": "event", "cost": 12})
    ledger.close(token, "manual_applied", {"manual": True})
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert active(plan) == ["activity_shop_redeem"] and plan["actions"][-1]["event_budget"] == 3
        token = ledger.claim(a, "activity_shop_redeem", "龙门币", {"currency": "event", "cost": 3})
        ledger.close(token, "manual_applied", {"manual": True})
        assert not active(rot.preview(client))
        assert not device.taps


def test_one_device_clear_farm_shop_and_early_return(tmp_path, device):
    cfg = config(tmp_path, normal=True, store=True, farm_runs=1)
    pages = course(40) + course(34)
    for page in pages:
        page.image = page.image.resize((1920, 1080))
        for line in page.lines:
            line["text"] = line["text"].replace("测试活动", "远航活动")
            for k in ("x", "y", "w", "h"):
                line[k] = round(line[k] * 1.5)
    device.frames = pages + store_frames()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result["results"]
        assert [r["verified_count"] for r in result["results"]] == [1, 1, 1, 0, 0]
        assert len(device.taps) == len(device.frames) - 1
        assert not result["checkpoint"] and not result["pending"]
        assert active(rot.preview(client)) == ["material_farm", "sanity_clear"]


def test_early_return_requires_real_sold_out_receipt(tmp_path, device):
    cfg = config(tmp_path, normal=True, store=True)
    cfg.rotation.times = ["09:00"]
    with live.client_for(tmp_path, cfg) as client:
        p = rot.preview(client, "timed")
        slot = p["rotation"]["slots"][0]
        assert p["actions"][-1]["restore_slots"] == [slot]
        assert not p["actions"][-1]["event_slots"]
        Ledger(Path(cfg.data_dir)).mark_sold_out(cfg.accounts[0])
        restored = rot.preview(client)
        rotation.check_due(p, restored, slot)
        restored["actions"][-1]["sold_out"] = False
        with pytest.raises(RuntimeError):
            rotation.check_due(p, restored, slot)


def test_limits_are_separate_per_uid_and_rotation_is_opt_in(tmp_path, device):
    cfg = config(tmp_path, normal=True, store=True)
    first = cfg.accounts[0]
    other = first.model_copy(deep=True)
    other.id = "separate"
    other.autopilot.expected_uid = "87654321"
    other.emulator.adb_endpoint = "fixture-002"
    cfg.accounts.append(other)
    ledger = Ledger(Path(cfg.data_dir))
    ledger.mark_sold_out(first)
    with live.client_for(tmp_path, cfg) as client:
        assert active(rot.preview(client)) == [
            "material_farm",
            "sanity_clear",
            "event_clear",
            "event_farm",
            "activity_shop_redeem",
        ]
        assert not device.taps

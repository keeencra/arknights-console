"""Exercises the real HTTP controller, session, executors and journal without a device."""

import json
import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_battles as battle
import test_purchases as shop
from fastapi.testclient import TestClient
from PIL import Image

from core.automation import ledger, session
from core.automation.safety import SafetyViolationError
from core.config import (
    AccountConfig,
    AppConfig,
    AutopilotAccountPolicy,
    EmulatorConfig,
    EmulatorType,
    SafetyConfig,
    save_config,
)
from server.app import create_app

BASE = "/api/autopilot/"
UID = "12345678"


def home():
    return battle.frame("UID:" + UID, "理智", "任务", "仓库", "终端")


def pages():
    return [
        home(),
        battle.frame("常态事务", "<测试活动>活动已开放"),
        battle.frame("AB-1"),
        battle.detail(),
        battle.squad(),
        battle.settled(),
    ]


class FakeAdapter:
    adb_path = "fixture-adb"
    serial = "fixture-001"
    package = "com.hypergryph.arknights"

    def __init__(self):
        self.frames = pages()
        self.taps = []

    def bound_serial(self):
        return self.serial

    def foreground_package(self):
        return self.package

    def capture_screen(self):
        return self.frames[min(len(self.taps), len(self.frames) - 1)].image

    def ocr(self, image):
        return next(f.lines for f in self.frames if f.image is image)

    def tap_px(self, x, y):
        self.taps.append((x, y))


def fixture_config(root, **options):
    policy = {
        "enabled": True,
        "expected_uid": UID,
        "event_name": "测试活动",
        "event_stages": ["AB-1"],
        "allow_event_clear": True,
    }
    return AppConfig(
        data_dir=str(root / "data"),
        safety=SafetyConfig(read_only_mode=False),
        accounts=[
            AccountConfig(
                id="fixture",
                name="隔离测试号",
                emulator=EmulatorConfig(type=EmulatorType.GENERIC_ADB, adb_endpoint="fixture-001"),
                autopilot=AutopilotAccountPolicy(**(policy | options)),
            )
        ],
    )


@pytest.fixture
def device(tmp_path, monkeypatch):
    stub = FakeAdapter()
    monkeypatch.setattr(ledger, "tempfile", SimpleNamespace(gettempdir=lambda: str(tmp_path)))
    monkeypatch.setattr(session, "create_emulator_adapter", lambda cfg: stub)
    monkeypatch.setattr(session, "run_windows_ocr", stub.ocr)
    monkeypatch.setattr(
        session.LiveSession, "wait", lambda self, _: self.guard.emergency_stop.check()
    )
    monkeypatch.setattr(session, "_maa_is_running", lambda _: False)
    return stub


def client_for(tmp_path, cfg):
    path = save_config(cfg, tmp_path / "config.json")
    return TestClient(create_app(config_path=path))


def preview(client):
    result = client.post(BASE + "dry-run")
    result.raise_for_status()
    return result.json()["plan"]


def run(client, plan, **extra):
    return client.post(BASE + "run", json={"plan_id": plan["plan_id"], "confirm": True, **extra})


# A single run can include several rounds, each with real config reads and
# durable journal writes. This is a deadlock guard, not a per-run latency target.
def completed(client, *, timeout=20):
    thread = client.app.state.autopilot_mgr._worker
    assert thread is not None, "Expected an autopilot worker after submitting the plan"
    # Wait through finalization and device-lock release before reading status.
    thread.join(timeout=timeout)
    if thread.is_alive():
        # Status itself can block on the manager lock. Inspect only this worker.
        frame = sys._current_frames().get(thread.ident)
        stack = traceback.extract_stack(frame, limit=12) if frame else []
        location = " -> ".join(f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in stack)
        pytest.fail(f"{thread.name} still running after {timeout}s: {location or 'stack unavailable'}")
    response = client.get(BASE + "status")
    response.raise_for_status()
    return response.json()


def test_proxy_confirmation_once_and_persistent_progress(tmp_path, device):
    cfg = fixture_config(tmp_path)
    with client_for(tmp_path, cfg) as client:
        plan = preview(client)
        assert plan["executable_actions"] == 1 and plan["actions"][0]["targets"] == ["AB-1"]
        assert not device.taps
        assert run(client, plan, confirm=False).status_code == 403
        assert run(client, plan, confirm="true").status_code == 422
        assert run(client, plan, plan_id="wrong").status_code == 403
        assert run(client, plan).status_code == 202
        result = completed(client)
        assert result["state"] == "completed", result
        assert not result["pending"] and result["results"][0]["verified_count"] == 1
        assert len(device.taps) == 6 and run(client, plan).status_code == 403
        assert preview(client)["executable_actions"] == 0
    cfg.accounts[0].autopilot.event_name = "测试 活动"
    with client_for(tmp_path, cfg) as client:
        assert preview(client)["executable_actions"] == 0
    audit = [
        json.loads(line)
        for line in (tmp_path / "data/logs/audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [
        r["outcome"] for r in audit if r["action"] == "event_clear" and r["mode"] == "apply"
    ] == ["pending", "verified"]


@pytest.mark.parametrize("switched_account", [False, True])
def test_multi_stage_rechecks_home_account_and_saves_partial_progress(
    tmp_path, device, switched_account
):
    cfg = fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    second_home = home()
    if switched_account:
        second_home.lines[0]["text"] = "UID:87654321"
    device.frames.extend(
        [
            battle.frame("AB-1", "AB-2"),
            battle.frame("首页", "终端"),
            second_home,
            battle.frame("常态事务", "测试活动"),
            battle.frame("AB-2"),
            battle.detail(stage="AB-2"),
            battle.squad(),
            battle.settled(stage="AB-2"),
        ]
    )
    with client_for(tmp_path, cfg) as client:
        assert run(client, preview(client)).status_code == 202
        result = completed(client)
        assert result["state"] == ("partial" if switched_account else "completed"), result
        assert result["results"][0]["verified_count"] == (1 if switched_account else 2)
        assert len(device.taps) == (8 if switched_account else 14)
        assert preview(client)["actions"][0]["targets"] == (["AB-2"] if switched_account else [])


@pytest.mark.parametrize("ambiguous", [False, True])
def test_terminal_label_ocr_miss_requires_all_lobby_markers(tmp_path, device, ambiguous):
    labels = ["UID:" + UID, "理智", "任务", "仓库", "采购中心", "基建"]
    if ambiguous:
        labels.append("确认")
    device.frames[0] = battle.frame(*labels)
    with client_for(tmp_path, fixture_config(tmp_path)) as client:
        assert run(client, preview(client)).status_code == 202
        result = completed(client)
        if ambiguous:
            assert not device.taps and result["state"] == "not_executed"
        else:
            assert device.taps[0] == (966, 158)
            assert result["state"] == "completed"


def test_running_maa_blocks_next_tap_even_after_lobby_check(tmp_path, device, monkeypatch):
    cfg = fixture_config(tmp_path)
    cfg.accounts[0].maa_dir = str(tmp_path / "fake-maa")
    checks = iter([False, True])
    monkeypatch.setattr(session, "_maa_is_running", lambda _: next(checks))
    with client_for(tmp_path, cfg) as client:
        assert run(client, preview(client)).status_code == 202
        result = completed(client)
        assert result["state"] == "not_executed" and "MAA" in result["last_error"]
        assert not device.taps


@pytest.mark.parametrize("op", ["sss", "event_shop", "green"])
def test_extra_confirmation_and_verified_receipt(tmp_path, device, op):
    cfg = fixture_config(tmp_path, allow_event_clear=False)
    account = cfg.accounts[0]
    if op == "sss":
        account.autopilot.allow_sss = True
        account.autopilot.sss_map = "测试地图"
        device.frames = [
            home(),
            battle.frame("常态事务"),
            battle.frame("常态事务", "保全派驻"),
            battle.sss_page(),
            battle.prompt(),
            battle.sss_page(strip=20),
        ]
    else:
        account.emulator.expected_resolution = (1920, 1080)
        account.autopilot = shop.account(
            expected_uid=UID,
            allow_activity_shop=op == "event_shop",
            allow_cert_redeem=op == "green",
        ).autopilot
        start = shop.frame(
            ("UID:" + UID, 160, 180),
            ("理智", 200, 270),
            ("仓库", 200, 360),
            ("任务", 200, 420),
            ("采购中心", 1220, 680),
            ("《远航活动》活动已开放", 1500, 330),
        )
        if op == "green":
            device.frames = [
                start,
                shop.procurement(),
                shop.cert_page(),
                shop.cert_bill(),
                shop.cert_page(green=100),
            ]
        else:
            device.frames = [
                start,
                shop.landing(),
                shop.event_page(),
                shop.event_bill(),
                shop.event_bill(qty=3, total=15),
                shop.event_page(85, cleared=True),
            ]
        with client_for(tmp_path, cfg) as client:
            assert preview(client)["executable_actions"] == 0
        cfg.safety.allow_spend_currency = True
    with client_for(tmp_path, cfg) as client:
        plan = preview(client)
        assert plan["executable_actions"] == 1
        assert run(client, plan).status_code == 403 and not device.taps
        assert run(client, plan, confirm_spend=True).status_code == 202
        result = completed(client)
        assert result["state"] == "completed", result
        assert result["results"][0]["verified_count"] == 1 and not result["pending"]


@pytest.mark.parametrize(
    "problem", ["uid", "suffix", "far", "package", "serial", "resolution", "sensitive", "duplicate"]
)
def test_wrong_device_or_user_never_tapped(tmp_path, device, problem):
    if problem == "uid":
        device.frames[0].lines[0]["text"] = "UID:012345678"
    if problem == "suffix":
        device.frames[0].lines[0]["text"] = "UID:12345678ABC"
    if problem == "far":
        device.frames[0] = battle.frame("UID:", (UID, 1100, 85), "理智", "任务", "仓库", "终端")
    if problem == "package":
        device.package = "other"
    if problem == "serial":
        device.serial = "other"
    if problem == "resolution":
        device.frames[0].image = Image.new("RGB", (960, 540))
    if problem in ("sensitive", "duplicate"):
        device.frames[0].lines.extend(
            battle.frame("恢复理智" if problem == "sensitive" else "UID:" + UID).lines
        )
    with client_for(tmp_path, fixture_config(tmp_path)) as client:
        assert run(client, preview(client)).status_code == 202
        result = completed(client)
        assert result["state"] == "not_executed" and not result["pending"]
    assert not device.taps


@pytest.mark.parametrize("applied", [True, False])
def test_resolving_result_clears_stale_pending_label(tmp_path, device, applied):
    device.frames[-1] = battle.settled(stars=2)
    with client_for(tmp_path, fixture_config(tmp_path)) as client:
        assert run(client, preview(client)).status_code == 202
        result = completed(client)
        claim = result["pending"][0]
        assert (
            claim["owner"] == "official:" + UID
            and result["results"][0]["pending_id"] == claim["id"]
        )
        body = {"id": claim["id"], "confirm": True, "applied": applied}
        assert client.post(BASE + "resolve", json=body).status_code == 200
        status = client.get(BASE + "status").json()
        assert not status["pending"] and status["state"] == "idle"
        assert status["results"][0]["outcome"] == (
            "manual_applied" if applied else "manual_not_applied"
        )
        assert status["results"][0]["verified_count"] == 0


@pytest.mark.parametrize("applied", [True, False])
def test_restart_never_replays_uncertain_submission(tmp_path, device, applied):
    cfg = fixture_config(tmp_path, event_stages=["AB-1", "AB-2"], max_auto_stages_per_day=1)
    device.frames[-1] = battle.settled(stars=2)
    with client_for(tmp_path, cfg) as client:
        plan = preview(client)
        assert plan["actions"][0]["targets"] == ["AB-1"]
        assert run(client, plan).status_code == 202
        before = completed(client)
        assert before["state"] == "pending" and len(device.taps) == 5
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        status = client.get(BASE + "status").json()
        assert status["pending"] == before["pending"] and status["state"] == "pending"
        assert preview(client)["executable_actions"] == 0
        assert run(client, plan).status_code == 409
        assert client.post("/api/emulator/fixture/probe").status_code == 409
        assert client.post("/api/vision/fixture/scan-activity-shop").status_code == 409
        for changes in ({"data_dir": str(tmp_path / "new")}, {"demo_mode": True}):
            assert (
                client.put("/api/config", json=cfg.model_dump(mode="json") | changes).status_code
                == 409
            )
        body = {"id": status["pending"][0]["id"], "confirm": True, "applied": applied}
        assert client.post(BASE + "resolve", json=body | {"confirm": False}).status_code == 403
        assert client.post(BASE + "resolve", json=body | {"id": "0" * 32}).status_code == 409
        assert client.post(BASE + "resolve", json=body).status_code == 200
        assert client.post(BASE + "resolve", json=body).status_code == 409
        assert preview(client)["executable_actions"] == int(not applied)
        assert len(device.taps) == 5


def test_holds_device_until_emergency_stop_completes(tmp_path, device, monkeypatch):
    blocked = threading.Event()
    resume = threading.Event()
    tap = device.tap_px

    def pause(x, y):
        tap(x, y)
        if len(device.taps) == 5:
            blocked.set()
            assert resume.wait(5)

    monkeypatch.setattr(device, "tap_px", pause)
    cfg = fixture_config(tmp_path)
    with client_for(tmp_path, cfg) as client:
        plan = preview(client)
        assert run(client, plan).status_code == 202
        try:
            assert blocked.wait(3)
            with pytest.raises(pytest.fail.Exception, match=r"ark-console-autopilot .* in pause"):
                completed(client, timeout=0)
            assert client.get(BASE + "status").json()["state"] == "running"
            assert run(client, plan).status_code == 409
            assert client.post(BASE + "dry-run").status_code == 409
            assert client.put("/api/config", json=cfg.model_dump(mode="json")).status_code == 409
            assert client.post(BASE + "stop").status_code == 200
            assert client.post(BASE + "reset-stop").status_code == 409
        finally:
            resume.set()
        assert completed(client)["state"] == "pending" and len(device.taps) == 5
        assert client.post(BASE + "reset-stop").status_code == 200
        assert preview(client)["executable_actions"] == 0


def test_preview_expiry_and_changed_script_or_config(tmp_path, device):
    cfg = fixture_config(tmp_path, copilot_dir=str(tmp_path))
    cfg.accounts[0].maa_dir = str(tmp_path / "fake-maa")
    maa = Path(cfg.accounts[0].maa_dir)
    (maa / "resource").mkdir(parents=True)
    job = tmp_path / "AB-1.json"
    job.write_bytes(b'{"stage_name":"AB-1","actions":[{"type":"SpeedUp"}]}')
    with client_for(tmp_path, cfg) as client:
        assert preview(client)["executable_actions"] == 0
        (maa / "MaaCore.dll").touch()
        plan = preview(client)
        assert plan["executable_actions"] == 1
        client.app.state.autopilot_mgr._expires = 0
        assert run(client, plan).status_code == 409
        plan = preview(client)
        job.write_bytes(job.read_bytes() + b" ")
        assert run(client, plan).status_code == 409
        plan = preview(client)
        cfg.safety.read_only_mode = True
        save_config(cfg, tmp_path / "config.json")
        assert run(client, plan).status_code == 409 and not device.taps


def test_same_device_lock_in_another_archive_prevents_start(tmp_path, device):
    cfg = fixture_config(tmp_path)
    with (
        ledger.exclusive_run(cfg.accounts, tmp_path / "other"),
        client_for(tmp_path, cfg) as client,
    ):
        assert run(client, preview(client)).status_code == 202
        assert completed(client)["state"] == "not_executed"
    assert not device.taps


def test_payment_guard_and_stale_text_block_unchanged_button(tmp_path, device):
    cfg = fixture_config(
        tmp_path, allow_cert_redeem=True, max_green_spend=60, green_cert_reserve=100
    )
    cfg.safety.allow_spend_currency = True
    with client_for(tmp_path, cfg) as client:
        s = session.LiveSession(
            cfg.accounts[0],
            client.app.state.safety_guard,
            ledger.Ledger(Path(cfg.data_dir)),
            session.Budget(2),
            lambda _: None,
        )
        original = s.home()
        s.step = "cert_redeem"
        facts = {"currency": "green", "quantity": 1, "tier": 1, "before": 160, "cost": 60}
        for change in ({"currency": "event"}, {"before": 159}, {"cost": 61, "before": 200}):
            with pytest.raises(SafetyViolationError):
                s.begin("寻访凭证", facts | change)
        assert not s.pending
        s.begin("寻访凭证", facts)
        device.frames[0] = home()
        device.frames[0].image.paste("white", (178, 34, 189, 44))
        with pytest.raises(session.ActionBlocked, match="识别内容"):
            s.tap(original, 1125, 650)
        with pytest.raises(session.ActionBlocked, match="回读凭据"):
            s.verified(facts | {"item": "寻访凭证", "after": 99})
        assert s.pending and not device.taps

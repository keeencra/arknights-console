"""Only synthetic profiles, device doubles, fake time and the in-process test server."""

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_rewards as rewards
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.adapters.emulator import EmulatorError, GenericAdbAdapter
from core.automation import rotation, session
from core.automation.ledger import Ledger
from core.config import EmulatorType, RotationConfig, save_config
from core.planners.monthly_card import BEIJING_TZ, game_date
from server.app import create_app
from server.rotation import RotationTimer

BASE = live.BASE
START_CLOCK = RotationTimer._start
NOW = datetime(2026, 12, 27, 23, 58, tzinfo=BEIJING_TZ)


def config(tmp_path, *, login=True, two=False):
    cfg = rewards.config(tmp_path, "mail")
    cfg.rotation = RotationConfig(times=["09:00", "21:30"], retry_limit=2, retry_delay_seconds=7)
    first = cfg.accounts[0]
    first.autopilot.rotate = True
    first.autopilot.rotation_order = 20
    first.autopilot.auto_login = login
    first.autopilot.allow_event_clear = True
    if two:
        second = first.model_copy(deep=True)
        second.id = "other"
        second.name = "测试二号"
        second.autopilot.expected_uid = "87654321"
        second.autopilot.rotation_order = 10
        second.emulator.adb_endpoint = "fixture-002"
        second.maa_dir = str(tmp_path / "second")
        for f in Path(first.maa_dir).rglob("*.png"):
            dest = Path(second.maa_dir) / f.relative_to(first.maa_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f.read_bytes())
        cfg.accounts.append(second)
    return cfg


class Device(live.FakeAdapter):
    def __init__(self, serial, uid):
        super().__init__()
        self.uid = uid
        self.serial = serial
        self.frames = [rewards.home(uid=uid)]
        self.connect_bound = Mock(return_value=True)
        self.launch_instance = Mock(return_value=(True, "ok"))
        self.launch_bound_game = Mock(side_effect=self.start)
        self.on_launcher = Mock(side_effect=lambda pkg: pkg == "fake.launcher")

    def start(self, server):
        self.package = "com.hypergryph.arknights"


@pytest.fixture
def devices(tmp_path, monkeypatch):
    live.device.__wrapped__(tmp_path, monkeypatch)
    first, second = Device("fixture-001", live.UID), Device("fixture-002", "87654321")
    devices = {d.serial: d for d in [first, second]}
    monkeypatch.setattr(
        session,
        "create_emulator_adapter",
        lambda cfg: second if cfg.adb_endpoint == "127.0.0.1:59999" else devices[cfg.adb_endpoint],
    )
    monkeypatch.setattr(
        session,
        "run_windows_ocr",
        lambda im: next(f.lines for d in devices.values() for f in d.frames if im is f.image),
    )
    monkeypatch.setattr(RotationTimer, "_start", lambda self, g: None)
    return first, second


def preview(client, mode="now"):
    result = client.post(BASE + "dry-run?rotation=" + mode)
    assert result.status_code == 200, result.text
    return result.json()["plan"]


def submit(client, p=None):
    r = live.run(client, p or preview(client), confirm_rotation=True)
    assert r.status_code == 202, r.text
    return live.completed(client)


def arm(client):
    p = preview(client, "timed")
    response = live.run(client, p, confirm_rotation=True)
    assert response.status_code == 202 and response.json()["state"] == "armed", response.text
    timer = client.app.state.rotation_timer
    return timer, timer.grant, datetime.fromisoformat(p["rotation"]["slots"][0])


def test_calendar_and_settings_are_strict():
    c = RotationConfig(times=["23:58", "00:03"], days=2)
    assert [x[:16] for x in rotation.slots(c, NOW)] == [
        "2026-12-28T00:03",
        "2026-12-28T23:58",
        "2026-12-29T00:03",
        "2026-12-29T23:58",
    ]
    for kw in [
        {"times": ["8:30"]},
        {"times": ["24:00"]},
        {"times": ["01:10", "01:10"]},
        {"days": 8},
        {"retry_limit": True},
        {"retry_limit": 4},
        {"retry_delay_seconds": 0},
        {"enabled": True},
    ]:
        with pytest.raises(ValidationError):
            RotationConfig(**kw)


def test_preview_filters_scope_and_separate_consent(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client)
        assert [r["account_id"] for r in p["actions"]] == ["other", "fixture"]
        assert all(r["step"] == "claim_mail" for r in p["actions"])
        assert p["rotation"]["mode"] == "now" and not p["rotation"]["slots"]
        assert not live.preview(client)["rotation"]
        for arg in ["daily_account_id=fixture", "reward_account_id=fixture"]:
            assert client.post(BASE + "dry-run?rotation=now&" + arg).status_code == 409
        assert client.post(BASE + "dry-run?rotation=timed", json={"rounds": 3}).status_code == 409
        assert live.run(client, preview(client)).status_code == 403
        assert live.run(client, preview(client, "timed")).status_code == 403
        assert not client.app.state.rotation_timer.grant
        assert all(not d.connect_bound.called and not d.taps for d in devices)


def test_bound_emulator_launcher_cached_login_notice_and_rotation(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    first, second = devices
    e = cfg.accounts[1].emulator
    e.type = EmulatorType.MUMU12
    e.install_dir = str(tmp_path / "fake")
    e.instance_index = 3
    cfg.accounts[1].autopilot.launch_instance = True
    second.serial = e.adb_endpoint = "127.0.0.1:59999"
    second.connect_bound.side_effect = [False, True]
    second.package = "fake.launcher"
    second.frames = [
        battle.frame("明日方舟", ("开始唤醒", 642, 542)),
        battle.frame("上次登录", ("立即登录", 650, 500)),
        battle.frame("游戏公告", ("关闭公告", 1150, 86)),
        rewards.home("Mail", uid=second.uid),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(uid=second.uid),
    ]
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client)
        assert p["rotation"]["queue"][0]["instance"] == 3
        r = submit(client, p)
        assert r["state"] == "completed", r["results"]
        assert [row["account_id"] for row in r["results"]] == ["other", "fixture"]
        assert [row["verified_count"] for row in r["results"]] == [1, 0]
        second.launch_instance.assert_called_once()
        second.launch_bound_game.assert_called_once_with(cfg.accounts[1].server)
        assert second.taps[:3] == [(642, 542), (650, 500), (1150, 86)]
        assert not first.launch_bound_game.called and not first.taps


@pytest.mark.parametrize(
    "prompt",
    [
        "短信验证码",
        "输入密码",
        "用户协议",
        "切换账号",
        "网络异常重试",
        "购买",
        "实名认证",
        "登录失效",
        "确认更新",
        "是否使用",
    ],
)
def test_unknown_or_sensitive_login_never_tapped(tmp_path, devices, prompt):
    a, b = devices
    b.frames = [battle.frame(prompt, ("开始唤醒", 620, 490))]
    with live.client_for(tmp_path, config(tmp_path, two=True)) as client:
        r = submit(client)
        assert r["state"] == "not_executed", r
        assert not b.taps and not a.connect_bound.called
        assert b.connect_bound.call_count == 1


@pytest.mark.parametrize(
    "issue", ["uid", "foreign", "serial", "unknown", "multiple", "changed", "not_opted"]
)
def test_identity_and_foreground_cannot_be_bypassed(tmp_path, devices, issue):
    a, _ = devices
    cfg = config(tmp_path, login=issue != "not_opted")
    if issue == "uid":
        a.frames = [rewards.home("Mail", uid="23456789")]
    if issue in ("foreign", "not_opted"):
        a.package = "other.app" if issue == "foreign" else "fake.launcher"
    if issue == "serial":
        a.serial = "other"
    if issue == "unknown":
        a.frames = [battle.frame(("确认", 680, 510))]
    if issue == "multiple":
        a.frames = [battle.frame(("开始唤醒", 680, 510), ("开始唤醒", 622, 550))]
    if issue == "changed":
        a.frames = [battle.frame(("开始唤醒", 680, 510)), battle.frame(("开始唤醒", 675, 515))]
        a.capture_screen = Mock(side_effect=[f.image for f in a.frames])
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "not_executed", r["results"]
        assert not a.launch_bound_game.called and not a.taps


def test_transient_unavailability_is_bounded_and_next_account_runs(tmp_path, devices, monkeypatch):
    first, second = devices
    second.connect_bound.return_value = False
    waits = []
    monkeypatch.setattr(session.LiveSession, "wait", lambda self, delay: waits.append(delay))
    with live.client_for(tmp_path, config(tmp_path, two=True)) as client:
        r = submit(client)
        assert waits == [7, 14]
        assert second.connect_bound.call_count == 3
        assert first.connect_bound.call_count == 1
        assert [row["outcome"] for row in r["results"]] == ["skipped", "observed"]


def test_recover_connection_without_repeating_successful_login(tmp_path, devices):
    a, _ = devices
    a.frames = [battle.frame(("开始唤醒", 650, 535)), rewards.home()]
    read = a.capture_screen

    def temporary():
        if a.taps and a.connect_bound.call_count == 1:
            raise EmulatorError("busy")
        return read()

    a.capture_screen = temporary
    with live.client_for(tmp_path, config(tmp_path)) as client:
        assert submit(client)["state"] == "completed"
        assert a.taps == [(650, 535)] and a.connect_bound.call_count == 2


def test_no_retries_after_claim_and_no_further_accounts(tmp_path, devices, monkeypatch):
    a, b = devices
    b.frames = [rewards.home("Mail", uid=b.uid), rewards.mail()]
    read = b.capture_screen
    failures = []

    def broken():
        if len(b.taps) >= 2:
            failures.append(True)
            raise EmulatorError("disconnected")
        return read()

    b.capture_screen = broken
    with live.client_for(tmp_path, config(tmp_path, two=True)) as client:
        timer, g, at = arm(client)
        monkeypatch.setattr(rotation, "utc_now", lambda: at)
        timer.tick(g)
        r = live.completed(client)
        assert len(r["pending"]) == 1 and r["state"] == "pending"
        assert failures == [True] and not a.connect_bound.called
        assert len(b.taps) == 2 and not timer.status()["armed"]
        assert not preview(client, "timed")["executable_actions"]


def test_clock_recurs_rechecks_receipts_and_never_replays(tmp_path, devices, monkeypatch):
    a, _ = devices
    a.frames = [
        rewards.home("Mail"),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(),
    ]
    with live.client_for(tmp_path, config(tmp_path)) as client:
        timer, g, at = arm(client)
        assert timer.status()["remaining"] == 2 and not a.connect_bound.called
        current = at - timedelta(seconds=1)
        monkeypatch.setattr(rotation, "utc_now", lambda: current)
        timer.tick(g)
        assert not a.connect_bound.called
        current = at
        timer.tick(g)
        timer.tick(g)
        assert live.completed(client)["results"][0]["verified_count"] == 1
        assert timer.status()["remaining"] == 1 and len(a.taps) == 4
        current = datetime.fromisoformat(g.slots[0])
        timer.tick(g)
        assert live.completed(client)["results"][0]["outcome"] == "already_claimed"
        assert a.connect_bound.call_count == 1 and not timer.status()["armed"]
        db = Ledger(Path(g.config.data_dir))
        assert not db.claim_rotation(at.isoformat(), g.config.accounts)
        assert preview(client, "timed")["executable_actions"] == 1
        assert not preview(client)["executable_actions"]


@pytest.mark.parametrize("reason", ["cancel", "stop", "disk", "template", "pending", "policy"])
def test_revocation_before_dispatch(tmp_path, devices, monkeypatch, reason):
    cfg = config(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = arm(client)
        if reason == "cancel":
            assert client.post(BASE + "rotation/cancel").status_code == 200
        if reason == "stop":
            assert client.post(BASE + "stop").status_code == 200
            assert client.post(BASE + "reset-stop").status_code == 200
        if reason == "disk":
            cfg.rotation.days = 3
            save_config(cfg, tmp_path / "config.json")
        if reason == "template":
            file = Path(cfg.accounts[0].maa_dir) / "resource/template/Award/Mail/Mail.png"
            rewards.pattern(99, (49, 35)).save(file)
        if reason == "pending":
            Ledger(Path(cfg.data_dir)).claim(
                cfg.accounts[0], "claim_mail", "邮件附件", {"game_day": game_date()}
            )
        if reason == "policy":
            p = cfg.accounts[0].autopilot.model_dump(mode="json")
            assert (
                client.put(
                    "/api/accounts/fixture/autopilot-policy", json=p | {"auto_login": False}
                ).status_code
                == 200
            )
        monkeypatch.setattr(rotation, "utc_now", lambda: at)
        timer.tick(g)
        assert not timer.status()["armed"] and not devices[0].connect_bound.called
        assert client.app.state.autopilot_mgr._worker is None
        assert not timer.device_lock.locked()


def test_busy_grace_and_no_catchup(tmp_path, devices, monkeypatch):
    with live.client_for(tmp_path, config(tmp_path)) as client:
        timer, g, at = arm(client)
        current = at
        monkeypatch.setattr(rotation, "utc_now", lambda: current)
        with timer.device_lock:
            timer.tick(g)
            assert timer.status()["remaining"] == 2
            current += timedelta(minutes=5)
            timer.tick(g)
        assert timer.status()["remaining"] == 1 and not devices[0].connect_bound.called
        current = datetime.fromisoformat(g.slots[0]) + timedelta(seconds=60)
        timer.tick(g)
        assert live.completed(client)["state"] == "completed"
        assert not timer.status()["armed"]


def test_read_only_and_release_can_only_preview(tmp_path, devices):
    cfg = config(tmp_path)
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client, "timed")
        assert p["executable_actions"] == 0 and p["rotation"]["slots"]
        assert live.run(client, p, confirm_rotation=True).status_code == 403
        assert not client.app.state.rotation_timer.grant
    cfg.safety.read_only_mode = False
    path = save_config(cfg, tmp_path / "config.json")
    with TestClient(create_app(config_path=path, release=True)) as client:
        assert not any(r.path == BASE + "run" for r in client.app.routes)
        assert not client.app.state.rotation_timer.grant
    assert not devices[0].connect_bound.called


def test_timer_is_not_restored_and_old_callbacks_cannot_dispatch(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = arm(client)
        assert live.run(client, preview(client, "timed"), confirm_rotation=True).status_code == 409
        assert timer.grant is g
    with live.client_for(tmp_path, cfg) as client:
        assert not client.app.state.rotation_timer.status()["armed"]
        monkeypatch.setattr(rotation, "utc_now", lambda: at)
        timer.tick(g)
        assert g.stop.is_set() and not devices[0].connect_bound.called


def test_timer_requires_valid_time_and_spending_confirmation(tmp_path, devices):
    from test_sanity_daily import FARM
    from test_sanity_daily import config as farm_config

    cfg = farm_config(tmp_path, FARM)
    cfg.accounts[0].autopilot.rotate = True
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client, "timed")
        assert not p["rotation"]["slots"]
        assert live.run(client, p, confirm_rotation=True, confirm_spend=True).status_code == 409
    cfg.rotation.times = ["10:15"]
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client, "timed")
        assert live.run(client, p, confirm_rotation=True).status_code == 403
        assert not client.app.state.rotation_timer.grant and not devices[0].taps


@pytest.mark.parametrize("kind", ["instance", "uid", "endpoint", "generic", "missing"])
def test_conflicting_device_or_launch_config_blocks_whole_rotation(tmp_path, devices, kind):
    cfg = config(tmp_path, two=True)
    a, b = cfg.accounts
    if kind == "instance":
        for i, acc in enumerate(cfg.accounts):
            e = acc.emulator
            e.type = EmulatorType.LDPLAYER
            e.adb_endpoint = "127.0.0.1:" + str(60000 + i)
            e.install_dir = str(tmp_path / "fake")
            e.instance_index = 1
            acc.autopilot.launch_instance = True
    if kind == "uid":
        b.autopilot.expected_uid = a.autopilot.expected_uid
    if kind == "endpoint":
        b.emulator.adb_endpoint = a.emulator.adb_endpoint
    if kind == "generic":
        b.autopilot.launch_instance = True
    if kind == "missing":
        b.emulator.type = EmulatorType.LDPLAYER
        b.autopilot.launch_instance = True
    with live.client_for(tmp_path, cfg) as client:
        p = preview(client, "timed")
        assert p["executable_actions"] < 2
        assert live.run(client, p, confirm_rotation=True).status_code == 409
        assert not client.app.state.rotation_timer.grant
        assert all(not d.launch_instance.called and not d.connect_bound.called for d in devices)


def test_emergency_stop_during_backoff_is_terminal(tmp_path, devices, monkeypatch):
    a, b = devices
    b.connect_bound.return_value = False

    def stop(self, _):
        self.guard.emergency_stop.trigger()

    monkeypatch.setattr(session.LiveSession, "wait", stop)
    with live.client_for(tmp_path, config(tmp_path, two=True)) as client:
        r = submit(client)
        assert r["state"] == "stopped"
        assert b.connect_bound.call_count == 1 and not a.connect_bound.called


def test_unselected_accounts_and_login_flags_do_not_expand_regular_plans(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    cfg.accounts[0].autopilot.rotate = False
    with live.client_for(tmp_path, cfg) as client:
        assert [a["account_id"] for a in preview(client)["actions"]] == ["other"]
        p = client.post(BASE + "dry-run?daily_account_id=other").json()["plan"]
        assert p["rotation"] is None
        devices[1].package = "fake.launcher"
        assert live.run(client, p).status_code == 202
        assert live.completed(client)["state"] == "not_executed"
        assert not devices[1].launch_bound_game.called and not devices[1].connect_bound.called


def test_actual_timer_loop_dispatches_without_browser_requests(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    cfg.rotation.times = ["19:15"]
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = arm(client)
        monkeypatch.setattr(rotation, "utc_now", lambda: at)
        START_CLOCK(timer, g)
        assert g.stop.wait(6)
        assert live.completed(client)["state"] == "completed"
        assert devices[0].connect_bound.call_count == 1
        assert not timer.status()["armed"] and not timer.device_lock.locked()


def test_no_catchup_across_game_reset(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    cfg.rotation.times = ["03:59"]
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = arm(client)
        monkeypatch.setattr(rotation, "utc_now", lambda: at + timedelta(minutes=1))
        timer.tick(g)
        assert not timer.status()["armed"] and not devices[0].connect_bound.called
        assert client.app.state.autopilot_mgr._worker is None


def test_bad_png_is_retryable_only_as_a_read(tmp_path, devices, monkeypatch):
    a, _ = devices
    fake = Mock()
    fake._run.return_value = b"not-a-png"
    with pytest.raises(EmulatorError):
        GenericAdbAdapter.capture_screen(fake)
    read = a.capture_screen
    failed = []

    def truncated():
        if not failed and a.taps:
            failed.append(True)
            return GenericAdbAdapter.capture_screen(fake)
        return read()

    a.frames = [
        rewards.home("Mail"),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(),
    ]
    monkeypatch.setattr(a, "capture_screen", truncated)
    with live.client_for(tmp_path, config(tmp_path)) as client:
        r = submit(client)
        assert r["state"] == "completed" and r["results"][0]["verified_count"] == 1
        assert len(a.taps) == 4 and failed == [True]
        assert any("重试 1/2" in item["message"] for item in r["logs"])


def test_launch_only_resolves_launcher_and_specified_package():
    from core.config import ServerRegion

    adapter = Mock()
    adapter._run.return_value = b"fake.launcher/.Home"
    assert GenericAdbAdapter.on_launcher(adapter, "fake.launcher")
    assert not GenericAdbAdapter.on_launcher(adapter, "other")
    adapter._run.return_value = b"Error: unavailable"
    with pytest.raises(EmulatorError):
        GenericAdbAdapter.launch_bound_game(adapter, ServerRegion.BILIBILI)
    assert adapter._run.call_count == 3
    args = adapter._run.call_args.args
    assert args[:3] == ("shell", "am", "start") and args[-2:] == (
        "-p",
        "com.hypergryph.arknights.bilibili",
    )

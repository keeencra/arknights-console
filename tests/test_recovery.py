"""Recovery with artificial game frames, isolated SQLite files, and no real transports."""

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_live_autopilot as live
import test_rewards as rewards
import test_rotation as rot
import test_sanity_daily as sanity
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.adapters import emulator
from core.adapters.emulator import EmulatorError
from core.automation import checkpoints, recovery, rotation, session
from core.automation.ledger import Ledger
from core.config import RotationConfig, save_config
from core.planners.monthly_card import game_date
from server.app import create_app

BASE = live.BASE


@pytest.fixture
def devices(tmp_path, monkeypatch):
    devices = rot.devices.__wrapped__(tmp_path, monkeypatch)
    for device in devices:
        device.game_absent = Mock(return_value=True)
    return devices


def config(tmp_path, **options):
    cfg = rot.config(tmp_path, **options)
    cfg.rotation.reconnect = True
    cfg.rotation.restart_crashed = True
    cfg.rotation.resume_tasks = True
    cfg.rotation.stall_seconds = 20
    return cfg


def popup(*other):
    return battle.frame("网络连接中断", ("重新连接", 815, 512), *other)


def mail(uid=live.UID):
    return [
        rewards.home("Mail", uid),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(uid=uid),
    ]


def events(result):
    return [x["kind"] for x in result["monitor"]["notices"][0]["incidents"]]


def test_safe_defaults_and_limits():
    cfg = RotationConfig()
    assert not cfg.restart_crashed and not cfg.resume_tasks and not cfg.reconnect
    for data in (
        {"reconnect": "yes"},
        {"restart_crashed": 1},
        {"resume_tasks": 1},
        {"stall_seconds": 19},
        {"stall_seconds": 301},
        {"stall_seconds": True},
    ):
        with pytest.raises(ValidationError):
            RotationConfig(**data)


@pytest.mark.parametrize("during_login", [True, False])
def test_network_only_reverified_and_recorded(tmp_path, devices, during_login):
    d = devices[0]
    d.frames = ([] if during_login else [rewards.home("Mail")]) + [popup(), *mail()]
    with live.client_for(tmp_path, config(tmp_path)) as client:
        p = rot.preview(client)
        assert p["rotation"]["reconnect"] and not d.taps
        assert client.get(BASE + "status").json()["checkpoint"] is None
        assert live.run(client, p).status_code == 403 and not d.taps
        r = rot.submit(client, p)
        assert r["state"] == "completed", r["results"]
        assert events(r) == ["network", "restored"]
        assert d.taps.count((815, 512)) == 1 and len(d.taps) == (5 if during_login else 6)
        assert r["monitor"]["notices"][0]["verified"] == 1
        assert r["checkpoint"] is None
        row = client.get(BASE + "report").json()["runs"][0]
        assert row["incidents"] == r["monitor"]["notices"][0]["incidents"]


@pytest.mark.parametrize(
    "danger",
    [
        "验证码",
        "支付",
        "购买",
        "确认",
        "账号已在其他设备登录",
        "登录失效",
        "兑换",
        "进入作战",
        "恢复理智",
        ("重试", 720, 485),
    ],
)
def test_risky_prompt_never_reconnects(tmp_path, devices, danger):
    d = devices[0]
    d.frames = [popup(danger)]
    with live.client_for(tmp_path, config(tmp_path)) as client:
        r = rot.submit(client)
        assert r["state"] == "not_executed" and not d.taps and not d.launch_bound_game.called
        assert r["checkpoint"]["available"]


@pytest.mark.parametrize(
    "failure", ["moved", "changed", "stuck", "wrong_uid", "tap", "disabled", "zero", "stop"]
)
def test_no_unbounded_dialog_replay(tmp_path, devices, monkeypatch, failure):
    cfg = config(tmp_path)
    d = devices[0]
    d.frames = [popup()]
    if failure in ("moved", "changed"):
        d.frames.append(
            battle.frame("网络异常", ("重新连接", 700, 510))
            if failure == "moved"
            else popup("验证码")
        )
        d.capture_screen = Mock(
            side_effect=[d.frames[0].image, d.frames[0].image, d.frames[1].image]
        )
    if failure == "wrong_uid":
        d.frames.extend(mail("77777777"))
    if failure == "tap":
        d.tap_px = Mock(side_effect=EmulatorError("tap unknown"))
    if failure == "disabled":
        cfg.rotation.reconnect = False
    if failure == "zero":
        cfg.rotation.retry_limit = 0
    if failure == "stop":
        monkeypatch.setattr(
            session.LiveSession, "wait", lambda s, _: s.guard.emergency_stop.trigger()
        )
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] != "completed"
        if failure == "tap":
            d.tap_px.assert_called_once()
        assert len(d.taps) == int(failure in ("stuck", "wrong_uid"))
        assert not d.launch_bound_game.called


@pytest.mark.parametrize(
    "issue",
    [
        "ok",
        "foreign",
        "minimized",
        "unconfirmed",
        "wrong_uid",
        "not_authorised",
        "login_off",
        "twice",
        "stop",
    ],
)
def test_exit_requires_stable_launcher_and_absent_game(tmp_path, devices, monkeypatch, issue):
    cfg = config(tmp_path, login=issue != "login_off")
    d = devices[0]
    tap = d.tap_px

    def exit_game(x, y):
        tap(x, y)
        if len(d.taps) == 1 or issue == "twice" and len(d.taps) == 2:
            d.package = "other.app" if issue == "foreign" else "fake.launcher"

    d.tap_px = exit_game
    d.frames = [rewards.home("Mail"), *mail("76543210" if issue == "wrong_uid" else live.UID)]
    if issue == "not_authorised":
        cfg.rotation.restart_crashed = False
    if issue == "minimized":
        d.game_absent.return_value = False
    if issue == "unconfirmed":
        d.game_absent.side_effect = [True, False]
    if issue == "stop":
        monkeypatch.setattr(
            session.LiveSession,
            "wait",
            lambda s, t: s.guard.emergency_stop.trigger() if t == 7 else None,
        )
    with live.client_for(tmp_path, cfg) as client:
        r = rot.submit(client)
        assert (r["state"] == "completed") == (issue == "ok"), r["results"]
        if issue in ("ok", "wrong_uid", "twice"):
            assert d.game_absent.call_count == 2
            d.launch_bound_game.assert_called_once_with(cfg.accounts[0].server)
        else:
            assert not d.launch_bound_game.called
        assert len(d.taps) == (5 if issue == "ok" else 2 if issue == "twice" else 1)
        if issue == "ok":
            assert events(r) == ["crash", "restored"] and r["checkpoint"] is None
        else:
            assert r["checkpoint"]["available"]


@pytest.mark.parametrize(
    "issue", ["ok", "wrong_serial", "wrong_uid", "unavailable", "ambiguous_input"]
)
def test_reconnect_bound_transport_only_on_safe_reads(tmp_path, devices, issue):
    d = devices[0]
    d.frames = [rewards.home("Mail"), *mail("98765432" if issue == "wrong_uid" else live.UID)]
    read = d.capture_screen
    failures = []

    def disconnect():
        if d.taps and not failures:
            failures.append(True)
            raise EmulatorError("offline")
        return read()

    d.capture_screen = disconnect
    if issue == "wrong_serial":

        def new_transport():
            if failures:
                d.serial = "changed"
            return True

        d.connect_bound.side_effect = new_transport
    if issue == "unavailable":
        d.connect_bound.side_effect = [True, False, False]
    if issue == "ambiguous_input":
        d.tap_px = Mock(side_effect=EmulatorError("input outcome unknown"))
    with live.client_for(tmp_path, config(tmp_path)) as client:
        r = rot.submit(client)
        if issue == "ok":
            assert r["state"] == "completed" and events(r) == ["transport", "restored"]
            assert len(d.taps) == 5 and d.connect_bound.call_count == 2
        else:
            assert r["state"] != "completed" and len(d.taps) <= 1 and not d.launch_bound_game.called
            if issue == "ambiguous_input":
                d.tap_px.assert_called_once()
                d.connect_bound.assert_called_once()
            if issue == "unavailable":
                assert d.connect_bound.call_count == 3


@pytest.mark.parametrize("issue", ["network", "crash", "adb", "stall"])
def test_interrupt_after_claim_is_pending_across_restart(tmp_path, devices, monkeypatch, issue):
    cfg = config(tmp_path)
    d = devices[0]
    d.frames = [
        rewards.home("Mail"),
        rewards.mail(),
        popup() if issue == "network" else battle.frame("正在加载"),
    ]
    clock = [0]
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(
        session.LiveSession, "wait", lambda s, t: clock.__setitem__(0, clock[0] + t)
    )
    tap = d.tap_px

    def entered(x, y):
        tap(x, y)
        if len(d.taps) == 2:
            if issue == "crash":
                d.package = "fake.launcher"
            if issue == "adb":
                d.capture_screen = Mock(side_effect=EmulatorError("offline"))

    d.tap_px = entered
    with live.client_for(tmp_path, cfg) as client:
        r = rot.submit(client)
        assert r["state"] == "pending" and len(r["pending"]) == 1
        assert not r["checkpoint"]["available"]
        assert len(d.taps) == 2 and not d.launch_bound_game.called
        assert d.connect_bound.call_count == 1
        if issue == "stall":
            assert events(r) == ["stalled"]
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        assert client.post(BASE + "dry-run?rotation=resume").status_code == 409
        assert client.get(BASE + "status").json()["pending"]
        assert not rot.preview(client)["executable_actions"] and len(d.taps) == 2


@pytest.mark.parametrize("recover", [True, False])
def test_stalled_loading_recovers_only_after_new_uid_check(tmp_path, devices, monkeypatch, recover):
    d = devices[0]
    d.frames = [battle.frame("正在加载"), rewards.home()]
    clock = [0]
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def wait(s, t):
        clock[0] += t
        if recover and t == 7:
            d.capture_screen = Mock(return_value=d.frames[1].image)

    monkeypatch.setattr(session.LiveSession, "wait", wait)
    with live.client_for(tmp_path, config(tmp_path)) as client:
        r = rot.submit(client)
        assert clock[0] >= 20 and clock[0] < 60 and not d.taps and not d.launch_bound_game.called
        assert events(r) == (["stalled", "restored"] if recover else ["stalled"])
        assert (r["state"] == "completed") == recover


def test_stall_requires_repeated_samples_and_resets_on_progress(monkeypatch):
    clock = [0]
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    w = recovery.Watch(20)
    page = battle.frame("作战")
    w.check(page)
    clock[0] = 30
    w.check(page)
    page.image.paste("white", (0, 0, 1280, 720))
    w.check(page)
    w.check(page)
    clock[0] = 55
    page.lines[0]["text"] = "结算"
    w.check(page)
    w.check(page)
    clock[0] = 75
    with pytest.raises(session.Interruption):
        w.check(page)


def test_exit_probe_never_confuses_adb_error_with_game_exit(monkeypatch):
    execute = Mock()
    monkeypatch.setattr(emulator.subprocess, "run", execute)
    fake = Mock()
    fake._adb_cmd.return_value = [
        "simulated",
        "-s",
        "fixture",
        "shell",
        "pidof",
        "com.hypergryph.arknights",
    ]
    for code, out, err in [(0, b"42", b""), (1, b"", b"offline"), (127, b"", b""), (1, b"", b"")]:
        execute.return_value = SimpleNamespace(returncode=code, stdout=out, stderr=err)
        assert emulator.GenericAdbAdapter.game_absent(fake, emulator.ServerRegion.OFFICIAL) == (
            code == 1 and not err
        )
        fake._adb_cmd.assert_called_with("shell", "pidof", "com.hypergryph.arknights")
    execute.side_effect = OSError("unknown")
    assert not emulator.GenericAdbAdapter.game_absent(fake, emulator.ServerRegion.OFFICIAL)


def test_two_accounts_resume_only_unfinished_and_require_new_grant(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    first, second = devices
    second.frames = mail(second.uid)
    first.package = "other.app"
    with live.client_for(tmp_path, cfg) as client:
        p = rot.preview(client)
        r = rot.submit(client, p)
        assert r["state"] == "partial" and not first.taps and len(second.taps) == 4
        assert r["checkpoint"]["remaining"] == 1 and r["checkpoint"]["account_id"] == "fixture"
        assert r["checkpoint"]["budget"] == cfg.safety.max_actions_per_run - 1
    first.package = "com.hypergryph.arknights"
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        assert live.run(client, p, confirm_rotation=True).status_code == 403
        assert not client.app.state.rotation_timer.grant
        plan = rot.preview(client, "resume")
        assert [a["account_id"] for a in plan["actions"]] == ["fixture"]
        assert len(plan["rotation"]["queue"]) == 1 and not plan["rotation"]["slots"]
        assert live.run(client, plan).status_code == 403
        result = rot.submit(client, plan)
        assert result["state"] == "completed" and result["checkpoint"] is None
        assert result["monitor"]["notices"][0]["mode"] == "resume"
        assert client.post(BASE + "dry-run?rotation=resume").status_code == 409
        assert second.connect_bound.call_count == 1


def test_skipped_account_remains_but_completed_later_account_never_repeated(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    a, b = devices
    b.connect_bound.return_value = False
    with live.client_for(tmp_path, cfg) as client:
        r = rot.submit(client)
        assert r["checkpoint"]["account_id"] == "other" and r["checkpoint"]["remaining"] == 1
        p = rot.preview(client, "resume")
        assert [t["account_id"] for t in p["actions"]] == ["other"]
        b.connect_bound.return_value = True
        assert not rot.submit(client, p)["checkpoint"]
        a.connect_bound.assert_called_once()


@pytest.mark.parametrize("change", ["config", "day", "template", "corrupt", "stale", "budget"])
def test_invalidated_checkpoint_never_runs(tmp_path, devices, monkeypatch, change):
    cfg = config(tmp_path)
    d = devices[0]
    d.package = "other.app"
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["checkpoint"]["available"]
        p = rot.preview(client, "resume")
        if change == "config":
            cfg.rotation.retry_limit = 1
            save_config(cfg, tmp_path / "config.json")
        if change == "day":
            monkeypatch.setattr(checkpoints, "game_date", lambda: "1970-01-01")
        if change == "template":
            rewards.pattern(33, (49, 35)).save(
                Path(cfg.accounts[0].maa_dir) / "resource/template/Award/Mail/Mail.png"
            )
        ledger = Ledger(Path(cfg.data_dir))
        if change in ("corrupt", "stale"):
            doc, cursor, _ = ledger.rotation_checkpoint()
            new = checkpoints.Checkpoint.model_validate_json(doc)
            new.version = "a" * 32
            ledger.save_rotation_checkpoint(
                "{" if change == "corrupt" else new.model_dump_json(), cursor
            )
        if change == "budget":
            token = ledger.claim(
                cfg.accounts[0], "claim_mail", "邮件附件", {"game_day": game_date()}
            )
            ledger.close(token, "manual_not_applied", {"confirmed_by_user": True})
        d.package = "com.hypergryph.arknights"
        assert live.run(client, p, confirm_rotation=True).status_code == 409
        assert d.connect_bound.call_count == 1 and not d.taps
    if change == "config":
        with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
            assert not client.get(BASE + "status").json()["checkpoint"]["available"]


def test_timed_checkpoint_never_recreates_timer(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    devices[0].package = "other.app"
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = rot.arm(client)
        monkeypatch.setattr(rotation, "utc_now", lambda: at)
        timer.tick(g)
        r = live.completed(client)
        assert r["checkpoint"]["available"] and not timer.grant
        p = rot.preview(client, "resume")
        assert p["rotation"]["mode"] == "resume" and not p["rotation"]["slots"]
        devices[0].package = "com.hypergryph.arknights"
        assert rot.submit(client, p)["state"] == "completed" and not timer.grant


def test_no_new_authority_in_regular_or_disabled_plans(tmp_path, devices):
    cfg = config(tmp_path)
    d = devices[0]
    d.frames = [popup(), rewards.home()]
    with live.client_for(tmp_path, cfg) as client:
        p = client.post(BASE + "dry-run?reward_account_id=fixture").json()["plan"]
        assert live.run(client, p).status_code == 202
        assert live.completed(client)["state"] != "completed"
        assert not d.taps and not d.connect_bound.called
        assert client.post(BASE + "dry-run?rotation=resume").status_code == 409
    cfg.rotation = RotationConfig()
    with live.client_for(tmp_path, cfg) as client:
        assert not rot.submit(client)["checkpoint"]
        assert Ledger(Path(cfg.data_dir)).rotation_checkpoint() is None


def test_cross_shift_checkpoint_rejected(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    ledger = Ledger(Path(cfg.data_dir))
    cp = checkpoints.Checkpoint(
        config_hash=checkpoints.fingerprint(cfg),
        day=game_date(),
        shift="04:00",
        items=[checkpoints.Item(account_id="fixture", step="base_shift", digest="test")],
    )
    ledger.save_rotation_checkpoint(cp.model_dump_json())
    monkeypatch.setattr(checkpoints.base_policy, "period", lambda: "12:00")
    assert not checkpoints.status(ledger, cfg)["available"]


@pytest.mark.parametrize("applied", [True, False])
def test_review_after_restart_filters_completed_and_charges_original_budget(
    tmp_path, devices, applied
):
    d = devices[0]
    cfg = config(tmp_path)
    cfg.safety.max_actions_per_run = 3
    d.frames = [rewards.home("Mail"), rewards.mail(), popup()]
    with live.client_for(tmp_path, cfg) as client:
        pending = rot.submit(client)["pending"][0]
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        body = {"id": pending["id"], "applied": applied, "confirm": True}
        assert client.post(BASE + "resolve", json=body).status_code == 200
        cp = client.get(BASE + "status").json()["checkpoint"]
        if applied:
            assert cp is None
            assert client.post(BASE + "dry-run?rotation=resume").status_code == 409
        else:
            assert cp["available"] and cp["budget"] == 2
            assert rot.preview(client, "resume")["rotation"]["checkpoint"] == cp
        assert len(d.taps) == 2


def test_no_budget_refill_on_resume(tmp_path, devices):
    cfg = config(tmp_path, two=True)
    cfg.safety.max_actions_per_run = 1
    a, b = devices
    b.frames = mail(b.uid)
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert not result["checkpoint"]["available"] and "用尽" in result["checkpoint"]["reason"]
        assert client.post(BASE + "dry-run?rotation=resume").status_code == 409
        assert not a.connect_bound.called


def test_stop_recovery_if_disk_config_changes_during_delay(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    d = devices[0]
    d.frames = [popup(), rewards.home()]

    def change(session, seconds):
        cfg.rotation.reconnect = False
        save_config(cfg, tmp_path / "config.json")

    monkeypatch.setattr(session.LiveSession, "wait", change)
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed" and not d.taps and not d.launch_bound_game.called


def test_unidentified_account_without_login_grant_cannot_press_retry(
    tmp_path, devices, monkeypatch
):
    cfg = config(tmp_path, login=False)
    d = devices[0]
    d.frames = [popup()]
    monkeypatch.setattr(session, "run_windows_ocr", lambda im: d.frames[0].lines)
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["state"] == "not_executed"
        assert not d.taps


def test_stuck_blank_screen_mid_navigation_is_bounded(tmp_path, devices, monkeypatch):
    cfg = config(tmp_path)
    d = devices[0]
    d.frames = [rewards.home("Mail"), battle.frame()]
    clock = [0]
    monkeypatch.setattr(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(
        session.LiveSession, "wait", lambda s, t: clock.__setitem__(0, clock[0] + t)
    )
    with live.client_for(tmp_path, cfg) as client:
        r = rot.submit(client)
        assert events(r) == ["stalled"] and 20 <= clock[0] < 60
        assert len(d.taps) == 1 and not d.launch_bound_game.called


def test_farm_rebuilds_current_task_after_one_verified_stage(tmp_path, devices, monkeypatch):
    cfg = sanity.config(tmp_path, sanity.FARM | {"material_runs": 2})
    p = cfg.accounts[0].autopilot
    p.rotate = p.auto_login = True
    cfg.rotation = config(tmp_path).rotation
    d = devices[0]
    d.frames = [live.home(), sanity.recent(60), sanity.detail(60), *sanity.course(60)]
    original = session.LiveSession.verified

    def interrupted(s, evidence):
        original(s, evidence)
        if s.verified_count == 1:
            d.package = "fake.launcher"
            d.frames = d.frames[: len(d.taps)] + [
                live.home(),
                sanity.recent(54),
                sanity.detail(54),
                *sanity.course(54),
                sanity.menu(),
                live.home(),
            ]

    monkeypatch.setattr(session.LiveSession, "verified", interrupted)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 202
        result = live.completed(client)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2 and events(result) == [
            "crash",
            "restored",
        ]
        with closing(sqlite3.connect(Ledger(Path(cfg.data_dir)).path)) as db:
            assert (
                db.execute("select count(*) from actions where outcome='verified'").fetchone()[0]
                == 2
            )

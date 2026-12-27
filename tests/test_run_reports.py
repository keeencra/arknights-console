"""Synthetic runs only. No desktop toast, OS timer or live device."""

import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as rewards
import test_rotation as rot
from fastapi.testclient import TestClient
from pydantic import ValidationError

from core.automation import monitor, rotation, session
from core.automation.ledger import Ledger
from core.automation.run_reports import Archive, Run, Task
from core.config import AppConfig, NotificationConfig, save_config
from core.planners.monthly_card import BEIJING_TZ, game_date
from server.app import create_app

BASE = live.BASE
AT = datetime(2027, 1, 1, 3, 59, 59, tzinfo=BEIJING_TZ)


@pytest.fixture
def devices(tmp_path, monkeypatch):
    return rot.devices.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def toast(monkeypatch):
    delivered = threading.Event()
    sink = Mock(side_effect=lambda *_: delivered.set())
    monkeypatch.setattr(monitor, "_toast", sink)
    monkeypatch.setattr(monitor, "os", SimpleNamespace(name="nt"))
    return sink, delivered


def status(client):
    return client.get(BASE + "status").json()["monitor"]


def report(client, day=None):
    response = client.get(BASE + "report", params={"day": day} if day else {})
    assert response.status_code == 200, response.text
    return response.json()


def snapshot(**kw):
    return Run(
        started_at=AT,
        mode="daily",
        planned={"a": 1},
        tasks=[
            Task(account_id="a", step="claim_mail", outcome="verified", verified_count=1, at=AT)
        ],
        **kw,
    )


def test_read_only_no_preview_or_confirmation_counted(tmp_path, devices, toast):
    cfg = rot.config(tmp_path)
    cfg.notifications.desktop_completed = True
    cfg.notifications.desktop_alerts = True
    archive = Archive(Path(cfg.data_dir))
    with live.client_for(tmp_path, cfg) as client:
        assert not report(client)["runs"]
        plan = rot.preview(client)
        assert live.run(client, plan, confirm=False).status_code == 403
        rot.arm(client)
        assert not report(client)["runs"] and not status(client)["notices"]
        assert not archive.path.exists()
        assert not any(d.connect_bound.called for d in devices)
    toast[0].assert_not_called()


def test_read_only_release_and_forced_demo_cannot_share(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    path = save_config(cfg, tmp_path / "profile.json")
    store = Archive(Path(cfg.data_dir))
    store.save(snapshot(state="completed", finished_at=AT))
    before = store.path.read_bytes()
    app = create_app(config_path=path, release=True)
    with TestClient(app, base_url="http://127.0.0.1:19310") as client:
        assert report(client, game_date(AT))["totals"]["runs"] == 1
        assert not any(r.path == BASE + "run" for r in app.routes)
    with TestClient(create_app(config_path=path, force_demo=True)) as client:
        assert not report(client, game_date(AT))["runs"] and not status(client)["notices"]
    assert store.path.read_bytes() == before


@pytest.mark.parametrize(
    "day", ["2026-02-29", "2026-01-32", "20261220", "../", "now", "0000-00-00"]
)
def test_invalid_game_day(tmp_path, day):
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    with live.client_for(tmp_path, cfg) as client:
        assert client.get(BASE + "report", params={"day": day}).status_code == 422
    assert not Archive(Path(cfg.data_dir)).path.exists()


def test_active_retry_and_two_account_totals(tmp_path, devices, monkeypatch, toast):
    cfg = rot.config(tmp_path, two=True)
    first, second = devices
    second.connect_bound.return_value = False
    entered, resume = threading.Event(), threading.Event()

    def wait(self, delay):
        entered.set()
        assert resume.wait(4)

    monkeypatch.setattr(session.LiveSession, "wait", wait)
    with live.client_for(tmp_path, cfg) as client:
        assert live.run(client, rot.preview(client), confirm_rotation=True).status_code == 202
        try:
            assert entered.wait(3)
            info = status(client)
            p = info["progress"]
            assert p["total"] == 2 and p["processed"] == 0 and p["step_since"]
            assert p["retry_at"] and p["retries"] == 1 and not info["notices"]
            assert [a["account_id"] for a in p["accounts"]] == ["other", "fixture"]
            assert report(client)["runs"][0]["state"] == "running"
        finally:
            resume.set()
        result = live.completed(client)
        info = result["monitor"]
        assert not info["progress"] and not info["warnings"]
        note = info["notices"][0]
        assert note["id"] == p["id"] and note["account_id"] == "other"
        assert note["issue"] == "offline" and note["processed"] == 2 and note["retries"] == 2
        assert note["state"] != "completed"
        summary = report(client)
        assert summary["totals"] == {
            "runs": 1,
            "completed": 0,
            "alerts": 1,
            "processed": 2,
            "verified": 0,
            "skipped": 1,
            "pending": 0,
            "reviewed": 0,
            "retries": 2,
        }
        assert [a["retries"] for a in summary["accounts"]] == [2, 0]
        assert first.connect_bound.call_count == 1
        toast[0].assert_not_called()


def test_completion_idempotent_after_poll_and_restart(tmp_path, devices, toast):
    cfg = rot.config(tmp_path)
    cfg.notifications.desktop_completed = True
    devices[0].frames = [
        rewards.home("Mail"),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(),
    ]
    sink, event = toast
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        result = rot.submit(client, plan)
        note = result["monitor"]["notices"][0]
        assert note["state"] == "completed" and note["verified"] == 1 and event.wait(2)
        for _ in range(3):
            assert status(client)["notices"] == [note]
            assert report(client)["totals"]["completed"] == 1
        client.app.state.autopilot_mgr.monitor.finish(cfg, "failed")
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        assert status(client)["notices"] == [note] and report(client)["totals"]["verified"] == 1
        payload = json.dumps([report(client), note, sink.call_args.args], ensure_ascii=False)
        for secret in (
            live.UID,
            "fixture-001",
            cfg.accounts[0].name,
            plan["plan_id"],
            "pending_id",
            "daily_digest",
        ):
            assert secret not in payload
    sink.assert_called_once()
    assert "fixture" not in str(sink.call_args) and "完成" in sink.call_args.args[0]


@pytest.mark.parametrize("applied", [True, False])
def test_pending_never_inferred_from_notification(tmp_path, monkeypatch, toast, applied):
    device = live.device.__wrapped__(tmp_path, monkeypatch)
    device.frames[-1] = battle.settled(stars=2)
    cfg = live.fixture_config(tmp_path)
    cfg.notifications.desktop_alerts = True
    with live.client_for(tmp_path, cfg) as client:
        assert live.run(client, live.preview(client)).status_code == 202
        result = live.completed(client)
        assert result["monitor"]["notices"][0]["state"] == "pending"
        token = result["pending"][0]["id"]
        assert toast[1].wait(2) and "待核实" in toast[0].call_args.args[1]
        assert report(client)["totals"]["pending"] == 1
    with TestClient(create_app(config_path=tmp_path / "config.json")) as client:
        assert token not in json.dumps(report(client))
        assert (
            client.post(
                BASE + "resolve", json={"id": token, "applied": applied, "confirm": True}
            ).status_code
            == 200
        )
        doc = report(client)
        t = doc["runs"][0]["tasks"][0]
        assert t["outcome"] == "pending" and t["review"] == (
            "manual_applied" if applied else "manual_not_applied"
        )
        assert status(client)["notices"][0]["state"] == "reviewed"
        assert doc["totals"]["reviewed"] == 1
        assert not any(doc["totals"][k] for k in ["verified", "completed", "pending"])
        toast[0].assert_called_once()


@pytest.mark.parametrize("reason", ["missed", "cancelled"])
def test_timer_alert_without_dispatch(tmp_path, devices, monkeypatch, toast, reason):
    cfg = rot.config(tmp_path)
    cfg.notifications.desktop_alerts = True
    with live.client_for(tmp_path, cfg) as client:
        timer, g, at = rot.arm(client)
        if reason == "cancelled":
            g.valid = lambda: False
        monkeypatch.setattr(rotation, "utc_now", lambda: at + timedelta(minutes=5))
        timer.tick(g)
        timer.tick(g)
        note = status(client)["notices"][0]
        assert note["mode"] == "timer" and note["state"] == reason
        doc = report(client)
        assert doc["totals"]["runs"] == 0 and doc["totals"]["alerts"] == 1
        assert toast[1].wait(2) and not devices[0].connect_bound.called
        toast[0].assert_called_once()


def test_broken_report_cannot_change_execution_or_receipt(tmp_path, devices, monkeypatch):
    cfg = rot.config(tmp_path)

    def fail(*_):
        raise OSError("secret path")

    monkeypatch.setattr(Archive, "save", fail)
    devices[0].frames = [
        rewards.home("Mail"),
        rewards.mail(),
        rewards.reward(),
        rewards.mail(),
        rewards.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "completed" and result["monitor"]["warnings"]
        assert result["monitor"]["notices"][0]["verified"] == 1
        assert "secret path" not in json.dumps(result["monitor"])
        assert Ledger(Path(cfg.data_dir)).reward_receipts(cfg.accounts[0], game_date())
        assert not rot.preview(client)["executable_actions"]


def test_bad_database_is_visible_and_non_destructive(tmp_path):
    cfg = AppConfig(data_dir=str(tmp_path / "data"))
    path = Archive(Path(cfg.data_dir)).path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"secret")
    with live.client_for(tmp_path, cfg) as client:
        response = client.get(BASE + "report")
        assert response.status_code == 503 and "secret" not in response.text
        assert status(client)["warnings"] and path.read_bytes() == b"secret"


def test_same_second_across_reset_and_abandoned_runs(tmp_path):
    archive = Archive(tmp_path)
    end = AT + timedelta(minutes=1)
    run = snapshot(state="completed", finished_at=end)
    for r in [run, snapshot(), snapshot(state="stopped", finished_at=end)]:
        archive.save(r)
    run.state = "failed"
    archive.save(run)
    archive.save(Run(started_at=end, mode="batch", planned={"a": 3}, tasks=[]))
    old = archive.report("2026-12-31", None)
    assert {r["state"] for r in old["runs"]} == {"completed", "stopped", "unconfirmed"}
    assert len({r["id"] for r in old["runs"]}) == 3
    new = archive.report("2027-01-01", None)
    assert len(new["runs"]) == 1 and new["runs"][0]["total"] is None


@pytest.mark.parametrize(
    "corrupt", ["bad-json", "wrong-day", "wrong-id", "unknown-account", "wrong-mode"]
)
def test_corrupt_row_does_not_hide_other_runs(tmp_path, corrupt):
    archive = Archive(tmp_path)
    r = snapshot()
    archive.save(r)
    archive.save(snapshot())
    doc = r.model_dump(mode="json")
    if corrupt == "wrong-day":
        doc["started_at"] = (AT + timedelta(days=1)).isoformat()
    if corrupt == "wrong-id":
        doc["id"] = "a" * 32
    if corrupt == "unknown-account":
        doc["planned"] = {}
    if corrupt == "wrong-mode":
        doc["mode"] = "preview"
    with closing(sqlite3.connect(archive.path)) as db, db:
        db.execute(
            "UPDATE runs SET doc=? WHERE id=?",
            ("{" if corrupt == "bad-json" else json.dumps(doc), r.id),
        )
    d = archive.report(game_date(AT), None)
    assert d["warnings"] and len(d["runs"]) == 1
    assert archive.notices(None)[1] == 1


def test_desktop_failure_does_not_drop_report(tmp_path, devices, toast):
    cfg = rot.config(tmp_path)
    cfg.notifications.desktop_completed = True

    def fail(*_):
        raise OSError("unavailable")

    toast[0].side_effect = fail
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["state"] == "completed"
        for _ in range(10):
            if status(client)["warnings"]:
                break
        assert "桌面" in status(client)["warnings"][0] and report(client)["totals"]["runs"] == 1


def test_no_desktop_from_readonly_or_demo(tmp_path, toast):
    with pytest.raises(ValidationError):
        NotificationConfig(desktop_alerts="true")
    m = monitor.Monitor()
    cfg = AppConfig(data_dir=str(tmp_path), notifications=NotificationConfig(desktop_alerts=True))
    m.timer_alert(tmp_path, cfg, AT.isoformat(), "missed")
    cfg.demo_mode = True
    cfg.safety.read_only_mode = False
    m.timer_alert(tmp_path, cfg, AT.isoformat(), "missed")
    toast[0].assert_not_called()


def test_continuous_tasks_have_rounds_without_fake_denominator(tmp_path, monkeypatch):
    device = batch.device.__wrapped__(tmp_path, monkeypatch)
    cfg = live.fixture_config(tmp_path, event_stages=["AB-1", "AB-2"])
    device.frames = batch.stage("AB-1") + batch.stage("AB-2")
    with live.client_for(tmp_path, cfg) as client:
        result = batch.execute(client, batch.options(client))
        assert result["state"] == "completed"
        doc = report(client)
        row = doc["runs"][0]
        assert row["total"] is None and row["mode"] == "batch"
        assert [t["round"] for t in row["tasks"]] == [1, 2]
        assert row["verified"] == doc["totals"]["verified"] == 2


def test_no_false_alert_while_verifying_and_no_double_count(tmp_path, monkeypatch, toast):
    live.device.__wrapped__(tmp_path, monkeypatch)
    original = session.LiveSession.verified
    before, after, go, done = (threading.Event() for _ in range(4))

    def pause(s, evidence):
        before.set()
        assert go.wait(5)
        original(s, evidence)
        after.set()
        assert done.wait(5)

    monkeypatch.setattr(session.LiveSession, "verified", pause)
    cfg = live.fixture_config(tmp_path)
    cfg.notifications.desktop_alerts = True
    with live.client_for(tmp_path, cfg) as client:
        assert live.run(client, live.preview(client)).status_code == 202
        try:
            assert before.wait(3)
            info = status(client)
            assert info["progress"]["checking"] and not info["notices"]
            assert report(client)["totals"]["pending"] == 0
            go.set()
            assert after.wait(3)
            p = status(client)["progress"]
            assert p["step_verified"] == 1 and not p["checking"]
            assert not p["processed"] and not p["verified"]
        finally:
            go.set()
            done.set()
        assert live.completed(client)["monitor"]["notices"][0]["verified"] == 1
        assert report(client)["totals"]["verified"] == 1
        toast[0].assert_not_called()


def test_abnormal_startup_only_generates_one_alert(tmp_path, devices, toast):
    cfg = rot.config(tmp_path)
    cfg.notifications.desktop_alerts = True
    devices[0].frames = [battle.frame("短信验证码")]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        note = result["monitor"]["notices"][0]
        assert note["issue"] == "startup" and note["state"] == "not_executed"
        assert not devices[0].taps and toast[1].wait(2)
        assert "短信" not in json.dumps(report(client), ensure_ascii=False)
        toast[0].assert_called_once()

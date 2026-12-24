"""Exercise real-mode decisions against an in-memory Windows substitute only."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.adapters import scheduler_win as scheduler
from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType, save_config
from server import app, cli

SYNC = "/api/scheduler/sync"
CLEAR = "/api/scheduler/clear"
PAYLOAD = {"times": [{"time": "07:45"}, {"time": "07:45"}]}
PREFIX = "Fixture-"
NAME = PREFIX + "Shift-0745"


@pytest.fixture(autouse=True)
def deny_commands(monkeypatch):
    deny = Mock(side_effect=AssertionError("external process attempted"))
    monkeypatch.setattr("subprocess.Popen", deny)
    monkeypatch.setattr("subprocess.run", deny)
    yield
    deny.assert_not_called()


@pytest.fixture
def config(tmp_path: Path):
    cfg = AppConfig(
        accounts=[
            AccountConfig(
                id="fixture", name="Test", emulator=EmulatorConfig(type=EmulatorType.NONE)
            )
        ],
    )
    cfg.scheduler.enabled = True
    cfg.scheduler.sandbox_mode = False
    cfg.scheduler.windows_task_prefix = PREFIX
    cfg.safety.read_only_mode = False
    return save_config(cfg, tmp_path / "local settings" / "config.json")


@pytest.fixture
def windows(config, monkeypatch):
    fake = SimpleNamespace(rows=[], writes=[], persist=True)
    # Replace the module bindings only, never change the test runner's platform.
    platform = SimpleNamespace(platform="win32", executable="fixture.exe")
    monkeypatch.setattr(app, "sys", platform)
    monkeypatch.setattr(scheduler, "sys", platform)

    def simulate(script, payload):
        assert payload["prefix"] == PREFIX
        assert payload["exe"] == "fixture.exe"
        assert payload["cwd"] == str(app.WORK_ROOT)
        assert f'--config "{config}"' in payload["args"]
        assert f"--scheduled-prefix={PREFIX}" in payload["args"]
        assert "--collect --silent" in payload["args"]
        if script == scheduler._PS_READ:
            return json.dumps(fake.rows)
        assert script == scheduler._PS_WRITE
        fake.writes.append(payload)
        if fake.persist:
            fake.rows = [r for r in fake.rows if r["name"] not in payload["remove"]]
            fake.rows.extend(
                {"name": r["name"], "owned": True, "schedule": r["time"]} for r in payload["create"]
            )
        return ""

    monkeypatch.setattr(scheduler, "_run_ps", simulate)
    return fake


def apply(client, endpoint, payload):
    plan = client.post(endpoint, json=payload).json()
    assert plan["mode"] == "dry-run" and plan["ok"] and not plan["sandbox"]
    request = {**payload, "dry_run": False, "preview_id": plan["preview_id"]}
    result = client.post(endpoint, json=request)
    assert client.post(endpoint, json=request).status_code == 409
    return result.json()


def test_verify_sync_and_clear_preserve_foreign_tasks(config, windows):
    unrelated = {"name": PREFIX + "Shift-1610", "owned": False}
    owned = {"name": PREFIX + "Shift-2230", "schedule": "22:30", "owned": True}
    windows.rows = [unrelated, owned]
    with TestClient(app.create_app(config_path=config)) as client:
        result = apply(client, SYNC, PAYLOAD)
        assert result["mode"] == "apply" and result["verified"] and result["applied_count"] == 1
        assert result["removed"] == [owned["name"]]
        tasks = client.get("/api/overview").json()["tasks"]
        assert tasks["enabled"] and not tasks["sandbox"]
        assert [row["name"] for row in tasks["items"]] == [NAME]
        assert apply(client, SYNC, PAYLOAD)["verified"]
        assert len(windows.writes) == 1  # already present, no forced re-registration
        result = apply(client, CLEAR, {})
        assert result["removed"] == [NAME] and result["verified"]
        assert windows.rows == [unrelated]


@pytest.mark.parametrize("operation", ["sync", "clear"])
def test_exit_zero_without_verified_result_is_not_success(config, windows, operation):
    windows.persist = False
    with TestClient(app.create_app(config_path=config)) as client:
        if operation == "clear":
            windows.rows = [{"name": NAME, "owned": True, "schedule": "07:45"}]
            result = apply(client, CLEAR, {})
        else:
            result = apply(client, SYNC, PAYLOAD)
        assert not result["ok"] and not result["verified"]
        assert "回读" in result["error"]
        assert len(windows.writes) == 1
        records = (config.parent / "data/logs/audit.jsonl").read_text(encoding="utf-8")
        assert '"outcome": "unverified"' in records
        assert '"outcome": "verified"' not in records


def test_busy_or_foreign_task_cannot_be_replaced_or_removed(config, windows):
    with TestClient(app.create_app(config_path=config)) as client:
        windows.rows = [{"name": NAME, "owned": False}]
        assert client.post(SYNC, json=PAYLOAD).json()["ok"] is False
        windows.rows = [{"name": NAME, "owned": True, "state": 4, "schedule": "07:45"}]
        assert client.post(CLEAR, json={}).json()["ok"] is False
        assert client.post(CLEAR, json={"prefix": "Other-"}).status_code == 400
        assert not windows.writes


def test_unavailable_platform_is_not_success(config, monkeypatch):
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="linux"))
    with TestClient(app.create_app(config_path=config)) as client:
        body = client.post(SYNC, json=PAYLOAD).json()
        assert body["mode"] == "unsupported" and not body["ok"] and not body["verified"]


@pytest.mark.parametrize(
    "case", ["valid", "disabled", "sandbox", "read_only", "demo", "renamed", "no_accounts"]
)
def test_scheduled_worker_rechecks_saved_config_and_uses_its_data_dir(config, case, monkeypatch):
    cfg = AppConfig.model_validate_json(config.read_text(encoding="utf-8"))
    if case == "disabled":
        cfg.scheduler.enabled = False
    elif case == "sandbox":
        cfg.scheduler.sandbox_mode = True
    elif case == "read_only":
        cfg.safety.read_only_mode = True
    elif case == "demo":
        cfg.demo_mode = True
    elif case == "renamed":
        cfg.scheduler.windows_task_prefix = "NewOwner-"
    elif case == "no_accounts":
        cfg.accounts.clear()
    config.write_text(cfg.model_dump_json(), encoding="utf-8")
    collect = Mock()
    monkeypatch.setattr(cli, "run_auto_collect", collect)
    monkeypatch.setattr(
        "sys.argv",
        [
            "console",
            "--collect",
            "--config",
            str(config),
            "--scheduled-prefix",
            PREFIX,
        ],
    )
    if case == "valid":
        cli.main()
        collect.assert_called_once_with(
            cfg, config.parent / "data", trigger="scheduled_task", use_device=False
        )
    else:
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == scheduler.COLLECTION_SKIPPED
        assert "已跳过" in scheduler.RESULT_LABELS[stopped.value.code]
        collect.assert_not_called()


def test_unowned_legacy_worker_never_reads_default_config(monkeypatch):
    load = Mock(side_effect=AssertionError("unowned task must not load default config"))
    monkeypatch.setattr(cli, "load_config", load)
    monkeypatch.setattr("sys.argv", ["console", "--collect", "--silent"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == scheduler.COLLECTION_SKIPPED
    load.assert_not_called()


@pytest.mark.parametrize("bad_row", [{"name": NAME}, {"name": "Other-Shift-0745", "owned": True}])
def test_unexpected_windows_result_never_authorizes_clear(config, windows, bad_row):
    windows.rows = [bad_row]
    with TestClient(app.create_app(config_path=config)) as client:
        assert client.post(CLEAR, json={}).json()["ok"] is False
        assert not windows.writes

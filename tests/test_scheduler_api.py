"""Verify the scheduling API with temporary files and no access to Windows tasks."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType, save_config
from server.app import create_app

SYNC = "/api/scheduler/sync"
CLEAR = "/api/scheduler/clear"
PLAN = {"times": [{"time": "08:30", "purpose": "Test data collection"}]}


@pytest.fixture(autouse=True)
def no_external_processes(monkeypatch: pytest.MonkeyPatch):
    reject = Mock(side_effect=AssertionError("Scheduling API must not call external commands"))
    monkeypatch.setattr("subprocess.Popen", reject)
    monkeypatch.setattr("subprocess.run", reject)
    yield
    reject.assert_not_called()


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        demo_mode=False,
        accounts=[
            AccountConfig(id="local", name="Test", emulator=EmulatorConfig(type=EmulatorType.NONE))
        ],
    )
    cfg.scheduler.sandbox_mode = True
    cfg.scheduler.enabled = False
    cfg.scheduler.windows_task_prefix = "TestConsole-"
    cfg.scheduler.protected_prefixes = ["Reserved-"]
    return cfg


def _client(config: AppConfig) -> TestClient:
    path = save_config(config, Path(config.data_dir).parent / "config.json")
    return TestClient(create_app(config_path=path))


def _preview(client: TestClient, endpoint: str, payload: dict) -> dict:
    # Both endpoints must default to preview, especially clear.
    result = client.post(endpoint, json=payload)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["ok"] and body["sandbox"] and body["mode"] == "sandbox-dry-run"
    assert body["preview_id"]
    return body


def _confirm(payload: dict, preview: dict) -> dict:
    return {**payload, "dry_run": False, "preview_id": preview["preview_id"]}


def test_sandbox_preview_apply_overview_and_clear(config: AppConfig) -> None:
    sandbox = Path(config.data_dir) / "sandbox_windows_tasks.json"
    assert config.safety.read_only_mode and not config.scheduler.enabled
    name = "TestConsole-Shift-0830"
    with _client(config) as client:
        preview = _preview(client, SYNC, PLAN)
        assert [task["name"] for task in preview["tasks"]] == [name]
        assert preview["removed"] == []
        assert not sandbox.exists()

        confirmed = _confirm(PLAN, preview)
        applied = client.post(SYNC, json=confirmed).json()
        assert applied["ok"] and applied["verified"] and applied["applied_count"] == 1
        assert applied["mode"] == "sandbox" and applied["sandbox"]
        tasks = client.get("/api/overview").json()["tasks"]
        assert tasks["sandbox"] and [row["name"] for row in tasks["items"]] == [name]

        before = sandbox.read_bytes()
        assert client.post(SYNC, json=confirmed).status_code == 409
        clear = _preview(client, CLEAR, {})
        assert clear["removed"] == [name]
        assert sandbox.read_bytes() == before

        removed = client.post(CLEAR, json=_confirm({}, clear)).json()
        assert removed["ok"] and removed["verified"] and removed["removed_count"] == 1
        assert removed["mode"] == "sandbox" and removed["sandbox"]
        assert client.get("/api/overview").json()["tasks"]["items"] == []


@pytest.mark.parametrize("reason", ["expired", "changed_plan", "changed_config", "missing"])
def test_confirmation_requires_current_preview(config, monkeypatch, reason):
    source = Path(config.data_dir)
    if reason == "expired":
        monkeypatch.setattr("server.app.SCHEDULER_PREVIEW_TTL", -1)
    with _client(config) as client:
        request = _confirm(PLAN, _preview(client, SYNC, PLAN))
        if reason == "changed_plan":
            request["times"] = [{"time": "11:45"}]
        elif reason == "changed_config":
            config.scheduler.windows_task_prefix = "OtherConsole-"
            client.put("/api/config", json=config.model_dump(mode="json")).raise_for_status()
        elif reason == "missing":
            del request["preview_id"]
        assert client.post(SYNC, json=request).status_code == 409
        assert not (source / "sandbox_windows_tasks.json").exists()


def test_clear_rechecks_tasks_after_preview(config: AppConfig) -> None:
    sandbox = Path(config.data_dir) / "sandbox_windows_tasks.json"
    with _client(config) as client:
        request = _confirm(PLAN, _preview(client, SYNC, PLAN))
        client.post(SYNC, json=request).raise_for_status()
        clear = _preview(client, CLEAR, {})
        assert clear["removed"]
        # Simulate an independent change to the temporary store between requests.
        sandbox.write_bytes(b"[]")
        assert client.post(CLEAR, json=_confirm({}, clear)).status_code == 409
        assert sandbox.read_bytes() == b"[]"


@pytest.mark.parametrize("endpoint,payload", [(SYNC, PLAN), (CLEAR, {})])
@pytest.mark.parametrize("blocked_by", ["disabled", "read_only", "emergency_stop", "demo"])
def test_write_guard_runs_before_preview_lookup(config, endpoint, payload, blocked_by):
    if blocked_by in ("disabled", "read_only"):
        config.scheduler.sandbox_mode = False
        config.scheduler.enabled = blocked_by != "disabled"
        config.safety.read_only_mode = blocked_by == "read_only"
    config.demo_mode = blocked_by == "demo"
    with _client(config) as client:
        if blocked_by == "emergency_stop":
            client.post("/api/autopilot/stop").raise_for_status()
        request = {**payload, "dry_run": False, "preview_id": "stale"}
        assert client.post(endpoint, json=request).status_code == 403
        assert not (Path(config.data_dir) / "sandbox_windows_tasks.json").exists()


@pytest.mark.parametrize(
    "payload",
    [
        {"times": []},
        {"times": [{"time": "08:30"}, {"time": "24:01"}]},
        {**PLAN, "prefix": "bad*"},
        {**PLAN, "prefix": "OtherConsole-"},
        {**PLAN, "prefix": "Reserved-"},
        {**PLAN, "prefix": "MaaWakeup_"},
    ],
)
def test_invalid_sync_preview_is_rejected(config, payload):
    with _client(config) as client:
        assert client.post(SYNC, json=payload).status_code == 400
        assert not (Path(config.data_dir) / "sandbox_windows_tasks.json").exists()


@pytest.mark.parametrize("demo_mode", [True, False])
def test_demo_or_no_accounts_only_preview_without_inspecting_store(config, demo_mode, monkeypatch):
    config.demo_mode = demo_mode
    if not demo_mode:
        config.accounts.clear()
    inspect = Mock(side_effect=AssertionError("demo must not inspect stored tasks"))
    monkeypatch.setattr("core.adapters.scheduler_win.TaskTarget.inspect", inspect)
    with _client(config) as client:
        assert client.get("/api/overview").json()["tasks"]["items"] == []
        preview = _preview(client, SYNC, PLAN)
        assert client.post(SYNC, json=_confirm(PLAN, preview)).status_code == 403
        assert not _preview(client, CLEAR, {})["removed"]
    inspect.assert_not_called()


def test_case_change_keeps_one_sandbox_task_and_preserves_other_prefixes(config, monkeypatch):
    sandbox = Path(config.data_dir) / "sandbox_windows_tasks.json"
    sandbox.parent.mkdir()
    other = {"name": "TestConsole-Other-Shift-0830", "schedule": "08:30"}
    sandbox.write_text(json.dumps([other]), encoding="utf-8")
    collect = Mock(side_effect=AssertionError("scheduler-only saves must not collect"))
    monkeypatch.setattr("server.app.run_auto_collect", collect)
    with _client(config) as client:
        for name in ("TestConsole-", "testconsole-"):
            config.scheduler.windows_task_prefix = name
            client.put("/api/config", json=config.model_dump(mode="json")).raise_for_status()
            request = _confirm(PLAN, _preview(client, SYNC, PLAN))
            assert client.post(SYNC, json=request).json()["verified"]
        rows = client.get("/api/overview").json()["tasks"]["items"]
        assert [row["name"] for row in rows] == ["testconsole-Shift-0830"]
        request = _confirm({}, _preview(client, CLEAR, {}))
        assert client.post(CLEAR, json=request).json()["verified"]
    assert json.loads(sandbox.read_text(encoding="utf-8")) == [other]
    collect.assert_not_called()


def test_damaged_sandbox_is_preserved(config):
    sandbox = Path(config.data_dir) / "sandbox_windows_tasks.json"
    sandbox.parent.mkdir()
    sandbox.write_bytes(b"[{")
    with _client(config) as client:
        for endpoint, payload in [(SYNC, PLAN), (CLEAR, {})]:
            result = client.post(endpoint, json=payload).json()
            assert not result["ok"] and not result["verified"]
    assert sandbox.read_bytes() == b"[{"


def test_enabling_windows_and_leaving_read_only_does_not_probe_devices(config, monkeypatch):
    collect = Mock(return_value={})
    monkeypatch.setattr("server.app.run_auto_collect", collect)
    with _client(config) as client:
        config.safety.read_only_mode = False
        config.scheduler.sandbox_mode = False
        config.scheduler.enabled = True
        client.put("/api/config", json=config.model_dump(mode="json")).raise_for_status()
        client.get("/api/operations").raise_for_status()
    # Only the config change collects. Looking at the operations tab is read-only.
    assert collect.call_count == 1
    assert all(call.kwargs["use_device"] is False for call in collect.call_args_list)


def test_forced_demo_does_not_save_scheduler_over_real_settings(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_bytes(b"{}")
    monkeypatch.setattr("server.app.WORK_ROOT", tmp_path)
    with TestClient(create_app(force_demo=True)) as client:
        cfg = client.get("/api/config").json()["config"]
        cfg["scheduler"]["windows_task_prefix"] = "DemoOnly-"
        assert client.put("/api/config", json=cfg).status_code == 403
    assert path.read_bytes() == b"{}"

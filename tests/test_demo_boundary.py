"""Exercise demo/first-run boundaries with temporary profiles only."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType
from server import app as server


def sample_config(root: Path) -> AppConfig:
    return AppConfig(
        data_dir=str(root / "data"),
        accounts=[
            AccountConfig(
                id="sample", name="Sample", emulator=EmulatorConfig(type=EmulatorType.NONE)
            )
        ],
    )


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "WORK_ROOT", tmp_path)
    forbidden = Mock(side_effect=AssertionError("unexpected access from a demo"))
    for name in (
        "load_config",
        "save_config",
        "discover_local_environment",
        "run_first_sync",
        "run_auto_collect",
        "probe_account_emulator",
        "sync_all_exports",
        "create_emulator_adapter",
    ):
        monkeypatch.setattr(server, name, forbidden)
    for path in (
        "core.services.doctor._check_prts_network",
        "core.services.doctor.create_emulator_adapter",
        "core.automation.vision.create_emulator_adapter",
        "core.services.collector.BackgroundCollector.start_loop",
        "core.adapters.scheduler_win.TaskTarget.inspect",
    ):
        monkeypatch.setattr(path, forbidden)
    yield tmp_path
    forbidden.assert_not_called()


def test_demo_never_opens_or_saves_profile_even_if_payload_disables_demo(isolated, monkeypatch):
    real = isolated / "config.json"
    config = sample_config(isolated)
    original = config.model_dump_json().encode()
    real.write_bytes(original)
    monkeypatch.setenv("ARK_CONSOLE_CONFIG", str(real))
    app = server.create_app(force_demo=True, config_path=real, start_background_collector=True)
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["forced_demo"] and health["demo_mode"] and health["read_only_mode"]
        assert health["account_count"] == 0
        assert client.get("/api/config").json()["config_path"] is None
        assert client.put("/api/config", json=config.model_dump(mode="json")).status_code == 403
        assert client.get("/api/config").json()["config"]["accounts"] == []
        for endpoint in (
            "onboarding/discover",
            "onboarding/first-sync",
            "accounts/sync-exports",
            "accounts/sample/monthly-card/confirm",
            "collect/run",
            "emulator/sample/probe?auto_launch=true",
        ):
            assert client.post("/api/" + endpoint, json={}).status_code == 403
        for endpoint in ("operations/sample", "accounts/sample/autopilot-policy"):
            assert client.put("/api/" + endpoint, json={}).status_code == 403
        assert client.get("/api/doctor?check_network=true").status_code == 200
        assert client.get("/api/onboarding/diagnostic").status_code == 200
    assert real.read_bytes() == original
    assert not (isolated / "data").exists()


def test_demo_previews_are_isolated_and_discarded_on_shutdown(isolated):
    app = server.create_app(force_demo=True)
    scratch = app.state.data_dir
    assert scratch != isolated / "data"
    with TestClient(app) as client:
        account = client.get("/api/overview").json()["accounts"][0]
        assert all(account[key]["source"] == "demo" for key in ("box", "depot", "maa"))
        ops = client.get("/api/operations").json()["accounts"][0]
        assert ops["computed"]["depot"]["source"] == "demo"
        scan = client.post("/api/vision/demo-doctor/scan-activity-shop").json()
        assert scan["source"] == "demo" and not scan.get("scanned_at")
        assert client.post("/api/autopilot/dry-run").json()["ok"]
        preview = client.post("/api/scheduler/clear", json={}).json()
        assert preview["mode"] == "sandbox-dry-run"
        assert client.post("/api/autopilot/stop").json()["emergency_stop"]
        assert (scratch / "logs" / "audit.jsonl").is_file()
        assert not (isolated / "data").exists()
    assert not scratch.exists()


def test_missing_demo_never_falls_back_to_live_overview(isolated, monkeypatch):
    monkeypatch.setattr(server, "DEMO_OVERVIEW_PATH", isolated / "missing.json")
    live = Mock(side_effect=AssertionError("unexpected live overview"))
    monkeypatch.setattr(server, "build_live_overview", live)
    with TestClient(server.create_app(force_demo=True)) as client:
        assert client.get("/api/overview").status_code == 503
    live.assert_not_called()


def test_demo_proxy_cannot_operate_another_instance(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "WORK_ROOT", tmp_path)
    path = tmp_path / "profile.json"
    path.write_text(sample_config(tmp_path).model_dump_json(), encoding="utf-8")
    headers = {"X-Ark-Console-Demo-Only": "1"}
    with TestClient(server.create_app(config_path=path)) as client:
        assert client.get("/api/overview", headers=headers).status_code == 409
        assert client.post("/api/autopilot/stop", headers=headers).status_code == 409
        assert not client.get("/api/health").json()["emergency_stop"]
    with TestClient(server.create_app(force_demo=True)) as client:
        assert client.get("/api/overview", headers=headers).json()["mode"] == "demo"


@pytest.mark.parametrize("explicit", [True, False])
def test_normal_first_run_uses_requested_profile_and_can_leave_demo(
    tmp_path, monkeypatch, explicit
):
    monkeypatch.setattr(server, "WORK_ROOT", tmp_path)
    custom = tmp_path / "profile" / "new.json"
    monkeypatch.setenv("ARK_CONSOLE_CONFIG", str(tmp_path / "ignored.json" if explicit else custom))
    app = server.create_app(config_path=custom if explicit else None)
    config = sample_config(tmp_path)
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert health["demo_mode"] and not health["forced_demo"]
        result = client.put("/api/config", json=config.model_dump(mode="json"))
        assert result.status_code == 200
        assert Path(result.json()["config_path"]) == custom
        assert not client.get("/api/health").json()["demo_mode"]
        assert client.get("/api/overview").json()["mode"] == "live"
    assert AppConfig.model_validate_json(custom.read_bytes()) == config
    assert not (tmp_path / "config.json").exists()
    assert not (tmp_path / "ignored.json").exists()

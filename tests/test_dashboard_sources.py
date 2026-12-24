"""Dashboard integration with fixture accounts and no external device calls."""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType, save_config
from core.planners.operations import get_operations_overview
from core.services.accounts import read_account_snapshot
from server import app as server


@pytest.fixture
def config(tmp_path):
    return AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[
            AccountConfig(id="test", name="Test", emulator=EmulatorConfig(type=EmulatorType.NONE))
        ],
    )


def test_pull_estimates_use_full_depot_and_distinguish_missing_data(tmp_path, config):
    data = tmp_path / "data"
    acc = data / "accounts" / "test"
    acc.mkdir(parents=True)

    def computed():
        return get_operations_overview(config, data)["accounts"][0]["computed"]

    assert computed()["depot"] == {
        "present": False,
        "source": "missing",
        "updated_at": None,
        "synced_at": None,
    }
    depot = acc / "latest_DepotData.json"
    depot.write_text('{"data":{"7003":0}}', encoding="utf-8")
    assert computed()["depot"]["present"]
    assert computed()["pulls"]["tickets"] == 0

    inventory = {f"unknown_{i}": 1 for i in range(16)}
    inventory.update({"4003": 1200, "7003": 3, "7004": 2})
    depot.write_text(json.dumps({"data": inventory}), encoding="utf-8")
    snapshot, _ = read_account_snapshot("test", acc)
    assert all(item["id"].startswith("unknown_") for item in snapshot["depot"]["supplies"])
    summary = computed()
    assert summary["depot"]["updated_at"] == snapshot["depot"]["updated_at"]
    assert summary["depot"]["source"] == "maa_export"
    assert summary["pulls"]["pulls_without_op"] == 25
    depot.write_bytes(b"{")
    assert computed()["depot"]["source"] == "error"


def test_local_recognition_never_claims_a_scan_or_opens_a_device(tmp_path, config, monkeypatch):
    reject = Mock(side_effect=AssertionError("unexpected device access"))
    monkeypatch.setattr(server, "create_emulator_adapter", reject)
    monkeypatch.setattr("core.automation.vision.create_emulator_adapter", reject)
    app = server.create_app(config_path=save_config(config, tmp_path / "fixture.json"))
    with TestClient(app) as client:
        route = "/api/vision/test/"
        routine = client.post(route + "sync-routine").json()
        assert not routine["ok"] and not routine["updated_fields"]
        assert not (tmp_path / "data/state/operations.json").exists()
        layout = client.post(route + "detect-riic-layout").json()
        assert layout["source"] == "none"
        preview = client.post(route + "scan-activity-shop").json()
        assert preview["source"] == "depot_preview" and preview["scanned_at"] is None
        assert all(item["exchangeable_qty"] is None for item in preview["items"])
        assert not (tmp_path / "data/state/auto_collect.json").exists()
        client.post("/api/autopilot/stop").raise_for_status()
        for action in ("sync-routine", "detect-riic-layout", "scan-activity-shop"):
            assert client.post(route + action).status_code == 403
    reject.assert_not_called()


def test_manual_shop_observation_survives_a_dashboard_refresh(tmp_path, config, monkeypatch):
    config.safety.read_only_mode = False
    observed = "2025-04-30T08:32:51+00:00"
    scan = {
        "ok": True,
        "source": "game_ocr",
        "items": [{"id": "30135", "name": "D32钢", "exchangeable_qty": 3}],
        "scanned_at": observed,
    }
    monkeypatch.setattr(server, "scan_activity_shop", Mock(return_value=scan))
    app = server.create_app(config_path=save_config(config, tmp_path / "fixture.json"))
    with TestClient(app) as client:
        res = client.post("/api/vision/test/scan-activity-shop").json()
        assert res["scanned_at"] == observed
        for _ in range(2):
            cache = client.get("/api/operations").json()["auto_collect"]
            account = cache["accounts"]["test"]
            assert account["activity_shop_scanned_at"] == observed
            assert account["activity_shop"]["source"] == "game_ocr"
            assert account["activity_shop"]["items"][0]["exchangeable_qty"] == 3
            assert account["activity_shop_cached"]
            assert cache["last_collected_at"] != observed

"""First-sync regression tests. All external operations are fakes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.adapters.emulator import GenericAdbAdapter
from core.automation.safety import EmergencyStopSignal, SafetyViolationError
from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType, save_config
from core.services import onboarding
from server.app import create_app

SYNC = "/api/onboarding/first-sync"
PROBE = "/api/emulator/one/probe"


@pytest.fixture(autouse=True)
def no_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("subprocess.Popen", Mock(side_effect=AssertionError("unexpected process")))


def _client(tmp_path: Path, *, read_only: bool = True) -> TestClient:
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[
            AccountConfig(id="one", name="Test", emulator=EmulatorConfig(type=EmulatorType.NONE))
        ],
    )
    cfg.safety.read_only_mode = read_only
    cfg.accounts[0].emulator.adb_endpoint = "fake-one"
    cfg.accounts[0].autopilot.expected_uid = "100001"
    return TestClient(create_app(config_path=save_config(cfg, tmp_path / "config.json")))


def _outcomes(tmp_path: Path) -> list[str]:
    audit = (tmp_path / "data/logs/audit.jsonl").read_text(encoding="utf-8")
    records = (json.loads(line) for line in audit.splitlines())
    return [r["outcome"] for r in records if r["action"] == "onboarding_first_sync"]


@pytest.mark.parametrize(
    "flags",
    [
        {"launch_maa": True},
        {"launch_emulator": True},
        {"launch_maa": True, "launch_emulator": True},
    ],
)
def test_readonly_rejects_launch_before_dispatch(tmp_path, monkeypatch, flags):
    client = _client(tmp_path)
    dispatch = Mock(side_effect=AssertionError("sync should have been blocked"))
    monkeypatch.setattr("server.app.run_first_sync", dispatch)
    assert client.post(SYNC, json=flags).status_code == 403
    assert client.post(PROBE + "?auto_launch=true").status_code == 403
    dispatch.assert_not_called()
    assert _outcomes(tmp_path) == ["blocked"]


@pytest.mark.parametrize("read_only", [True, False])
def test_local_import_never_connects_to_any_device(tmp_path, monkeypatch, read_only):
    client = _client(tmp_path, read_only=read_only)
    reject = Mock(side_effect=AssertionError("local sync touched device"))
    for module in (
        "core.services.onboarding",
        "core.automation.actions",
        "core.services.collector",
        "core.automation.vision",
    ):
        monkeypatch.setattr(module + ".create_emulator_adapter", reject)
    monkeypatch.setattr(onboarding, "run_maa_wakeup_and_update", reject)
    result = client.post(SYNC, json={}).json()
    assert result["ok"] and result["auto_collect"]["trigger"] == "onboarding_first_sync"
    reject.assert_not_called()
    assert _outcomes(tmp_path) == ["ok"]


def test_emergency_blocks_new_requests_until_reset(tmp_path):
    client = _client(tmp_path, read_only=False)
    client.post("/api/autopilot/stop").raise_for_status()
    for flags in ({}, {"launch_maa": True}, {"launch_emulator": True}):
        assert client.post(SYNC, json=flags).status_code == 403
    assert client.post(PROBE).status_code == 403
    assert client.post(PROBE + "?auto_launch=true").status_code == 403
    client.post("/api/autopilot/reset-stop").raise_for_status()
    assert client.post(SYNC, json={}).json()["ok"]


def test_service_does_not_depend_on_api_for_readonly(tmp_path, monkeypatch):
    cfg = AppConfig(accounts=[AccountConfig(id="one", name="One")])
    reject = Mock(side_effect=AssertionError("must not dispatch"))
    monkeypatch.setattr(onboarding, "create_emulator_adapter", reject)
    with pytest.raises(SafetyViolationError):
        onboarding.run_first_sync(cfg, tmp_path, launch_emulator=True)
    reject.assert_not_called()


def test_stop_during_maa_keeps_signal_until_cleanup(tmp_path, monkeypatch):
    client = _client(tmp_path, read_only=False)
    monkeypatch.setattr(onboarding, "sys", SimpleNamespace(platform="win32"))

    def fake_maa(account, config, *, stop_signal, **kwargs):
        assert not stop_signal.is_triggered
        assert client.post(SYNC, json={}).status_code == 409
        assert client.post("/api/autopilot/stop").json()["emergency_stop"]
        assert stop_signal.is_triggered
        assert client.post("/api/autopilot/reset-stop").status_code == 409
        return SimpleNamespace(ok=False, stopped=True, message="stopped", restored_config=True)

    monkeypatch.setattr(onboarding, "run_maa_wakeup_and_update", fake_maa)
    reject = Mock(side_effect=AssertionError("must stop before next stage"))
    monkeypatch.setattr(onboarding, "create_emulator_adapter", reject)
    monkeypatch.setattr(onboarding, "run_auto_collect", reject)
    result = client.post(SYNC, json={"launch_maa": True, "launch_emulator": True}).json()
    assert result["stopped"] and not result["ok"]
    assert _outcomes(tmp_path)[-1] == "stopped"
    assert client.post("/api/autopilot/reset-stop").status_code == 200


def test_maa_refusal_never_falls_through_to_game_launch(tmp_path, monkeypatch):
    client = _client(tmp_path, read_only=False)
    monkeypatch.setattr(onboarding, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        onboarding,
        "run_maa_wakeup_and_update",
        Mock(
            return_value=SimpleNamespace(
                ok=False,
                stopped=False,
                message="MAA busy",
                restored_config=True,
            )
        ),
    )
    reject = Mock(side_effect=AssertionError("must not take over device"))
    monkeypatch.setattr(onboarding, "create_emulator_adapter", reject)
    result = client.post(SYNC, json={"launch_maa": True, "launch_emulator": True}).json()
    assert not result["ok"] and "MAA busy" in result["message"]
    assert _outcomes(tmp_path) == ["failed"]


def test_explicit_approval_preserves_live_sync_and_local_import(tmp_path, monkeypatch):
    client = _client(tmp_path, read_only=False)
    monkeypatch.setattr(onboarding, "sys", SimpleNamespace(platform="win32"))
    shop = {"ok": True, "source": "game_ocr_nav", "items": [{"name": "Test item"}]}
    maa = Mock(
        return_value=SimpleNamespace(
            ok=True, stopped=False, restored_config=True, message="restored"
        )
    )
    device = Mock()
    device.ensure_connected.return_value = (True, "ready")
    probe = Mock(return_value={"ready_for_autopilot": True, "message": "ready"})
    nav = Mock(
        return_value=SimpleNamespace(
            ok=True,
            stopped=False,
            steps=[],
            activity_shop=shop,
        )
    )
    monkeypatch.setattr(onboarding, "run_maa_wakeup_and_update", maa)
    monkeypatch.setattr(onboarding, "create_emulator_adapter", lambda _: device)
    monkeypatch.setattr(onboarding, "probe_account_emulator", probe)
    monkeypatch.setattr(onboarding, "run_handsfree_game_collection", nav)
    result = client.post(SYNC, json={"launch_maa": True, "launch_emulator": True}).json()
    assert result["ok"]
    assert result["auto_collect"]["accounts"]["one"]["activity_shop"] == shop
    assert Path(maa.call_args.args[1].data_dir) == tmp_path / "data"
    for call in (maa, probe, nav):
        assert call.call_args.kwargs["stop_signal"] is device.stop_signal
    device.launch_arknights.assert_not_called()

    # A later local-only refresh must not replace the real scan with sample data.
    imported = client.post(SYNC, json={}).json()
    assert imported["auto_collect"]["accounts"]["one"]["activity_shop"] == shop
    assert _outcomes(tmp_path) == ["ok", "ok"]
    maa.assert_called_once()
    nav.assert_called_once()


def test_external_lock_protects_emulator_only_sync(tmp_path, monkeypatch):
    client = _client(tmp_path, read_only=False)
    monkeypatch.setattr(onboarding, "detect_active_external_lock", lambda _: "busy")
    reject = Mock(side_effect=AssertionError("must not access a busy device"))
    monkeypatch.setattr(onboarding, "create_emulator_adapter", reject)
    result = client.post(SYNC, json={"launch_emulator": True}).json()
    assert not result["ok"]
    reject.assert_not_called()


def test_stop_during_navigation_skips_collection(tmp_path, monkeypatch):
    client = _client(tmp_path, read_only=False)
    device = Mock()
    device.ensure_connected.return_value = (True, "fake")
    device.launch_arknights.return_value = (True, "fake")
    monkeypatch.setattr(onboarding, "create_emulator_adapter", lambda _: device)
    monkeypatch.setattr(
        onboarding, "probe_account_emulator", Mock(return_value={"ready_for_autopilot": True})
    )

    def stop_navigation(account, config, *, stop_signal):
        client.post("/api/autopilot/stop").raise_for_status()
        assert stop_signal.is_triggered
        return SimpleNamespace(
            ok=False, stopped=True, message="stopped", steps=[], activity_shop={}
        )

    monkeypatch.setattr(onboarding, "run_handsfree_game_collection", stop_navigation)
    monkeypatch.setattr(onboarding, "run_auto_collect", Mock(side_effect=AssertionError("stopped")))
    result = client.post(SYNC, json={"launch_emulator": True}).json()
    assert not result["ok"] and result["stopped"]
    assert _outcomes(tmp_path) == ["stopped"]


def test_stop_between_screenshot_and_tap_prevents_input(monkeypatch):
    device = GenericAdbAdapter(EmulatorConfig())
    stop = EmergencyStopSignal()
    device.stop_signal = stop

    def capture_then_stop():
        stop.trigger()
        return SimpleNamespace(width=1280, height=720)

    monkeypatch.setattr(device, "capture_screen", capture_then_stop)
    with pytest.raises(SafetyViolationError):
        device.tap_normalized(0.5, 0.5)

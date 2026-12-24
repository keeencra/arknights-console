from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from core.config import AppConfig, save_config
from core.services import updates
from server.app import create_app


def release(tag="v0.10.0"):
    name = "arknights-console-" + tag + "-local-windows-x64.zip"
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "html_url": "https://invalid.example/",
        "assets": [
            {
                "name": n,
                "size": 123,
                "state": "uploaded",
                "browser_download_url": "https://invalid.example/",
            }
            for n in (name, name + ".sha256")
        ],
    }


def test_automatic_update_and_manual_opt_out(tmp_path, monkeypatch):
    fetch = Mock(return_value=release())
    now = 2000000000
    monkeypatch.setattr(updates, "_fetch", fetch)
    monkeypatch.setattr(updates.time, "time", lambda: now)
    monkeypatch.setattr(updates, "__version__", "0.9.9-local")
    check = updates.check_updates
    assert check(tmp_path, "status")["automatic"]
    assert not fetch.called
    result = check(tmp_path, "auto")
    assert result["available"] and result["latest"] == "0.10.0"
    assert (
        result["download"]
        == updates.RELEASES + "/download/v0.10.0/arknights-console-v0.10.0-local-windows-x64.zip"
    )
    assert result["checksum"] == result["download"] + ".sha256" and "invalid.example" not in str(
        result
    )
    assert check(tmp_path, "auto") == result and fetch.call_count == 1
    assert not check(tmp_path, "disable")["automatic"]
    now += 86401
    assert not check(tmp_path, "auto")["automatic"] and fetch.call_count == 1
    fetch.side_effect = TimeoutError()
    offline = check(tmp_path, "manual")
    assert (
        offline["failed"] and offline["checked"] == result["checked"] and not offline["automatic"]
    )
    assert check(tmp_path, "enable")["automatic"]
    assert check(tmp_path, "auto")["failed"] and fetch.call_count == 2
    now += 86401
    fetch.side_effect = None
    fetch.return_value = release("v0.9.9")
    assert not check(tmp_path, "auto")["available"]
    assert fetch.call_count == 3


@pytest.mark.parametrize(
    "change",
    [
        {"prerelease": True},
        {"draft": True},
        {"tag_name": "v1.5.0-beta"},
        {"tag_name": "v1.2.3/other"},
        {"tag_name": "v1.2"},
        {"tag_name": "v01.02.03"},
    ],
)
def test_unusable_release_metadata_does_not_offer_update(tmp_path, monkeypatch, change):
    monkeypatch.setattr(updates, "_fetch", lambda: {**release(), **change})
    result = updates.check_updates(tmp_path, "auto")
    assert result["failed"] and not result["available"] and not result["download"]


def test_incomplete_assets_or_older_release(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "__version__", "0.1.1")
    doc = release()
    doc["assets"].pop()
    monkeypatch.setattr(updates, "_fetch", lambda: doc)
    result = updates.check_updates(tmp_path, "manual")
    assert result["available"] and result["download"] is None and not result["checksum"]
    doc = release("v0.1.0")
    result = updates.check_updates(tmp_path, "manual")
    assert not result["available"] and not result["download"]


def test_release_api_without_account_and_demo_offline(tmp_path, monkeypatch):
    fetch = Mock(return_value=release())
    monkeypatch.setattr(updates, "_fetch", fetch)
    path = save_config(AppConfig(data_dir=str(tmp_path / "data")), tmp_path / "cfg.json")
    for demo in [True, False]:
        app = create_app(config_path=path, force_demo=demo, release=True)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.post("/api/updates?action=unsupported").status_code in (403, 422)
            result = client.post("/api/updates?action=auto")
            if demo:
                assert result.status_code == 403 and not fetch.called
            else:
                assert result.json()["latest"] == "0.10.0"
                assert not client.post("/api/updates?action=disable").json()["automatic"]
                assert client.post("/api/updates?action=manual").status_code == 200
                assert fetch.call_count == 2

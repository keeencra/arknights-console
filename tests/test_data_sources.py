"""Offline provenance tests using synthetic exports, temporary stores and fake frames."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from core.automation import vision
from core.config import AccountConfig, AppConfig, EmulatorConfig, EmulatorType, save_config
from core.services import collector
from core.services.accounts import read_account_snapshot
from core.services.overview import build_live_overview


@pytest.fixture
def config(tmp_path, monkeypatch):
    cfg = AppConfig(
        data_dir=str(tmp_path / "data"),
        accounts=[
            AccountConfig(id="one", name="Test", emulator=EmulatorConfig(type=EmulatorType.NONE))
        ],
    )
    save_config(cfg, tmp_path / "config.json")
    reject = Mock(side_effect=AssertionError("unexpected device access"))
    monkeypatch.setattr(collector, "create_emulator_adapter", reject)
    monkeypatch.setattr(vision, "create_emulator_adapter", reject)
    monkeypatch.setattr(vision, "run_windows_ocr", reject)
    return cfg


@pytest.fixture
def exports(config):
    folder = Path(config.data_dir) / "accounts" / "one"
    folder.mkdir(parents=True)
    return folder


def test_overview_keeps_source_times_separate_from_page_refresh(config, exports):
    box = exports / "latest_OperBoxData.json"
    depot = exports / "latest_DepotData.json"
    box.write_text('{"syncTime":"2024-01-01 12:00:00","own_opers":[]}', encoding="utf-8")
    depot.write_text('{"syncTime":"invalid","data":{"4003":1200}}', encoding="utf-8")
    os.utime(box, (1704067200, 1704067200))
    os.utime(depot, (1704153600, 1704153600))
    for year in (2025, 2026):
        now = datetime(year, 1, 1, tzinfo=UTC)
        data = build_live_overview(config, Path(config.data_dir), now=now)
        assert data["generated_at"] == now.isoformat()
        account = data["accounts"][0]
        assert account["box"]["source"] == account["depot"]["source"] == "maa_export"
        assert account["box"]["updated_at"] == "2024-01-01T00:00:00+00:00"
        assert account["box"]["synced_at"] == "2024-01-01 12:00:00"
        assert account["depot"]["updated_at"] == "2024-01-02T00:00:00+00:00"
        assert account["depot"]["synced_at"] is None
        assert account["maa"]["source"] == "missing"


@pytest.mark.parametrize("bad_data", ["[", "[]", "{}", '{"data":false,"own_opers":12}'])
def test_missing_invalid_and_summary_fallback_are_distinguishable(exports, bad_data):
    initial, _ = read_account_snapshot("one", exports)
    assert initial["box"]["source"] == initial["depot"]["source"] == "missing"
    for filename in ("latest_OperBoxData.json", "latest_DepotData.json"):
        (exports / filename).write_text(bad_data, encoding="utf-8")
    broken, _ = read_account_snapshot("one", exports)
    assert broken["box"]["source"] == broken["depot"]["source"] == "error"
    assert not broken["depot"]["present"] and broken["depot"]["updated_at"] is None
    summary = exports / "summary.md"
    summary.write_text("同步时间：2024-03-01 12:00\n干员数：3\n", encoding="utf-8")
    os.utime(summary, (1704067200, 1704067200))
    view, roster = read_account_snapshot("one", exports)
    assert not roster and view["errors"]
    assert view["box"]["source"] == "summary"
    assert view["box"]["updated_at"] == "2024-01-01T00:00:00+00:00"
    assert view["box"]["synced_at"] == "2024-03-01 12:00"


def test_demo_shop_is_self_contained(config, exports, monkeypatch):
    deny = Mock(side_effect=AssertionError("demo must not read the actual depot"))
    monkeypatch.setattr(vision, "read_account_snapshot", deny)
    result = vision.scan_activity_shop(config.accounts[0], exports, demo_mode=True)
    assert result["source"] == "demo" and result["scanned_at"] is None
    assert result["items"] and all(i["depot_qty"] is None for i in result["items"])
    deny.assert_not_called()


def test_template_shows_only_existing_inventory_and_no_fake_availability(config, exports):
    # Unknown items sort before tickets, pushing them beyond the dashboard's 14-item limit.
    inventory = {f"unknown-{i}": 1 for i in range(20)}
    inventory.update({"7003": 9, "30135": 0})
    (exports / "latest_DepotData.json").write_text(
        json.dumps({"data": inventory}), encoding="utf-8"
    )
    result = vision.scan_activity_shop(config.accounts[0], exports, use_device=False)
    rows = {item["id"]: item for item in result["items"]}
    assert result["source"] == "depot_preview" and result["scanned_at"] is None
    assert rows["7003"]["depot_qty"] == 9
    assert rows["30135"]["depot_qty"] == 0
    assert rows["30074"]["depot_qty"] is None
    assert all(i["owned"] is None and i["exchangeable_qty"] is None for i in rows.values())
    assert not collector.save_activity_shop_scan("one", result, Path(config.data_dir))


def test_new_inventory_updates_cached_comparison_without_refreshing_scan(config, exports):
    data = Path(config.data_dir)
    depot = exports / "latest_DepotData.json"
    stamp = "2024-02-01T01:23:45+00:00"
    observed = {
        "source": "game_ocr",
        "ok": True,
        "scanned_at": stamp,
        "items": [{"name": "D32钢", "depot_qty": 1, "exchangeable_qty": 7}],
    }
    assert collector.save_activity_shop_scan("one", observed, data)
    assert collector.load_collect_snapshot(data)["last_collected_at"] is None
    depot.write_text('{"data":{"30135":30}}', encoding="utf-8")
    snap = collector.run_auto_collect(config, data, use_device=False)
    current = snap["accounts"]["one"]
    assert current["activity_shop_cached"] and current["activity_shop_scanned_at"] == stamp
    row = current["activity_shop"]["items"][0]
    assert row["depot_qty"] == 30 and row["exchangeable_qty"] == 7
    assert "库存充足" in row["recommendation"]

    # The view can reconcile another new export without rewriting either timestamp or the cache.
    cache = data / "state" / "auto_collect.json"
    before = cache.read_bytes()
    depot.write_text('{"data":{"30135":0}}', encoding="utf-8")
    current = collector.load_collect_snapshot(data, config)["accounts"]["one"]
    assert current["activity_shop"]["items"][0]["depot_qty"] == 0
    assert current["activity_shop_scanned_at"] == stamp
    depot.write_text("[]", encoding="utf-8")
    view = collector.load_collect_snapshot(data, config)["accounts"]["one"]
    assert view["activity_shop"]["items"][0]["depot_qty"] is None
    assert cache.read_bytes() == before


def test_legacy_observation_has_no_invented_scan_time_after_failed_scan(config, monkeypatch):
    data = Path(config.data_dir)
    shop = {"source": "game_ocr_nav", "ok": True, "items": [{"name": "fixture"}]}
    collector._save_collect_snapshot(
        data,
        {"accounts": {"one": {"activity_shop": shop, "collected_at": "2026-02-01T00:00:00Z"}}},
    )
    failed = {"source": "error", "ok": False, "message": "fixture error", "items": []}
    monkeypatch.setattr(collector, "scan_activity_shop", Mock(return_value=failed))
    result = collector.run_auto_collect(config, data, use_device=False)["accounts"]["one"]
    assert result["activity_shop"] == shop
    assert result["activity_shop_cached"] and result["activity_shop_scanned_at"] is None
    assert result["activity_shop_error"] == "fixture error"


def test_mock_ocr_has_observation_time_without_inventing_depot_stock(config, exports, monkeypatch):
    adapter = Mock()
    adapter.is_connected.return_value = True
    monkeypatch.setattr(vision, "create_emulator_adapter", lambda _: adapter)
    monkeypatch.setattr(vision, "run_windows_ocr", lambda _: [{"text": "D32钢 剩余 2"}])
    result = vision.scan_activity_shop(config.accounts[0], exports)
    assert result["source"] == "game_ocr"
    assert datetime.fromisoformat(result["scanned_at"]).tzinfo == UTC
    assert result["items"][0]["depot_qty"] is None
    assert "库存未知" in result["items"][0]["recommendation"]
    adapter.capture_screen.assert_called_once()


def test_unreadable_limits_and_sold_out_furniture_do_not_imply_quantity_or_ownership():
    page = vision.parse_activity_shop_from_ocr(
        [{"text": "D32钢"}, {"text": "白马醇 剩余 2"}, {"text": "限定家具 已售罄"}], {}
    )
    rows = {item["id"]: item for item in vision.merge_activity_shop_pages([page])}
    assert rows["30135"]["exchangeable_qty"] is None and not rows["30135"]["selected"]
    assert rows["30074"]["exchangeable_qty"] == 2
    assert rows["event_furniture"]["exchangeable_qty"] == 0
    assert rows["event_furniture"]["owned"] is None


def test_old_template_does_not_expose_sample_stock_as_measured_inventory(config):
    data = Path(config.data_dir)
    old = {
        "ok": True,
        "source": "depot_preview",
        "items": [{"name": "fixture", "exchangeable_qty": 8, "depot_qty": 0}],
    }
    collector._save_collect_snapshot(data, {"accounts": {"one": {"activity_shop": old}}})
    result = collector.load_collect_snapshot(data, config)["accounts"]["one"]
    assert result["activity_shop_scanned_at"] is None
    assert all(item["exchangeable_qty"] is None for item in result["activity_shop"]["items"])
    assert collector.load_collect_snapshot(data)["accounts"]["one"]["activity_shop"] == old

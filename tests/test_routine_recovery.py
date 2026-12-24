"""Synthetic screens and exports only. Never start an emulator or MAA."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from core.automation.routine_screen import Screen
from core.automation.vision import parse_certs_and_weekly_from_ocr
from core.planners.operations import WeeklyTrackerState
from core.services.accounts import read_account_snapshot, save_lobby_balance
from core.services.game_progress import recognize
from core.services.periods import weekly_ratio


@pytest.mark.parametrize("cap", [1200, 1250, 1350, 1600, 1700, 1750, 1800])
def test_weekly_real_cap_including_zero(cap):
    label = f"剿灭 0 / {cap}"
    raw = [{"text": label}]
    values = parse_certs_and_weekly_from_ocr(raw)
    assert values == {"annihilation_orundum": 0, "annihilation_limit": cap}
    tracker = WeeklyTrackerState()
    tracker.observe(0, datetime.now(UTC), "OCR", cap)
    assert tracker.annihilation_limit == cap and tracker.annihilation_at
    assert recognize(raw)["annihilation"] == (0 if cap == 1800 else {"amount": 0, "limit": cap})


@pytest.mark.parametrize(
    "bad", ["1/1200 2/1200", "1201/1200", "0/1201", "21800/1800", "1/1200/1800"]
)
def test_no_partial_or_ambiguous_weekly(bad):
    assert weekly_ratio(bad) is None


def test_never_treat_store_prices_as_balance():
    assert not parse_certs_and_weekly_from_ocr(
        [{"text": "资质凭证区"}, {"text": "240"}, {"text": "高级凭证 1"}, {"text": "高级凭证 2"}]
    )


class Local:
    def __init__(self, values):
        self.values = values

    def line(self, image, rect, threshold):
        return self.values.get(tuple(v / 1.25 for v in rect), "")


def test_header_only_and_independent_disagreement():
    rows = {
        (394, 13, 447, 35): "32345",
        (393, 12, 448, 36): "32345",
        (484, 13, 527, 34): "112",
        (485, 12, 528, 35): "12",
        (645, 12, 694, 35): "0",
        (647, 14, 694, 34): "0",
        (462, 48, 546, 79): "凭证交易所",
        (577, 49, 655, 78): "家具商店",
        (686, 50, 759, 78): "信用交易所",
    }
    page = Screen(Local(rows), Image.new("RGB", (1280, 720)))
    assert not page.certs()
    rows[49, 98, 139, 133] = "资质凭证区"
    assert page.certs() == {"green_certs": 32345, "red_certs": 0}
    rows[425, 32, 507, 63] = "12345001"
    rows[426, 31, 505, 64] = "12345002"
    assert page.lmd() is None


def test_lobby_precision_is_per_export_and_account(tmp_path):
    path = tmp_path / "latest_DepotData.json"
    record = {"data": {"4001": 12345000}, "done": True, "syncTime": "2026-08-01T12:00:00+08:00"}
    raw = json.dumps(record)
    path.write_text(raw)
    started = datetime.now(UTC) - timedelta(minutes=1)
    assert not save_lobby_balance(tmp_path, "x", 12345067, started + timedelta(hours=1))
    assert not save_lobby_balance(tmp_path, "x", 12356000, started)
    assert save_lobby_balance(tmp_path, "x", 12345067, started)
    assert path.read_text() == raw
    info, _ = read_account_snapshot("x", tmp_path)
    assert info["depot_counts"]["4001"] == info["depot"]["currency"][0]["count"] == 12345067
    assert read_account_snapshot("y", tmp_path)[0]["depot_counts"]["4001"] == 12345000
    record["syncTime"] = "2026-08-02T12:00:00+08:00"
    path.write_text(json.dumps(record))
    assert read_account_snapshot("x", tmp_path)[0]["depot_counts"]["4001"] == 12345000

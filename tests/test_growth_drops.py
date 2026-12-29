"""Synthetic settlements only. No MAA installation or device is needed."""

import sys
from datetime import UTC
from unittest.mock import Mock

import pytest

from core.config import AccountConfig, EmulatorConfig
from core.services import growth_drops

ROCK = {"id": "30012", "name": "固源岩", "gap": 3}
STAMP = "2026-12-16T08:12:00+08:00"


@pytest.fixture
def account():
    return AccountConfig(id="alpha", name="示例", emulator=EmulatorConfig(type="none"))


def battle(stage, hour, drops, runs=1, sanity=6):
    return {
        "stage": stage,
        "at": f"2026-12-16T{hour:02}:00:00+08:00",
        "drops": drops,
        "runs": runs,
        "sanity": sanity,
    }


def test_only_positive_gaps_and_exact_names_count_all_stage_runs(monkeypatch, account):
    batches = [
        battle("1-7", 7, {"固源岩组": 9, "固源岩": 0, "糖": 1}),
        battle("1-7", 5, {"固源岩": 2, "糖": 3}, 2, 12),
        battle("1-7", 3, {"固源岩": 1, "龙门币": 5}),
        battle("2-1", 6, {"固源岩组": 2}),
    ]
    read = Mock(return_value={"updated_at": STAMP, "battles": batches, "unmatched": 4})
    monkeypatch.setattr(growth_drops, "field_log", read)
    totals = [
        ROCK,
        {"id": "4001", "name": "龙门币", "gap": None},
        {"id": "30013", "name": "固源岩组", "gap": 0},
        {"id": "30022", "name": "糖", "gap": 1},
    ]
    report = growth_drops.summary(account, totals)
    read.assert_called_once()
    folder, now = read.call_args.args
    assert folder == account.maa_dir and now.tzinfo is UTC
    assert report == {
        "source": "maa_log",
        "updated_at": STAMP,
        "unmatched": 4,
        "items": {
            "30012": [
                {"stage": "1-7", "count": 3, "runs": 4, "sanity": 24, "last_at": batches[1]["at"]}
            ],
            "30022": [
                {"stage": "1-7", "count": 4, "runs": 4, "sanity": 24, "last_at": batches[0]["at"]}
            ],
        },
    }


def test_recent_three_by_actual_instant_skip_broken_batches(monkeypatch, account):
    rows = [
        battle("1-7", 1, {"固源岩": 90}),
        battle("2-1", 4, {"固源岩": 1}),
        battle("3-1", 6, {"固源岩": 2}),
        {**battle("4-1", 5, {"固源岩": 1}), "at": "2026-12-15T21:00:00Z"},
        battle("1-7", 8, {"其他": 1}),
        {"stage": "3-1", "runs": 1},
        battle("3-1", 7, {"固源岩": -2}),
    ]
    read = Mock(return_value={"updated_at": STAMP, "battles": rows, "unmatched": 1})
    monkeypatch.setattr(growth_drops, "field_log", read)
    report = growth_drops.summary(account, [ROCK])
    assert report["unmatched"] == 3
    stages = report["items"]["30012"]
    assert [row["stage"] for row in stages] == ["3-1", "4-1", "2-1"]
    assert stages[0]["runs"] == 1 and stages[0]["count"] == 2


@pytest.mark.parametrize(
    "reading,source",
    [
        ({"updated_at": None, "battles": [], "unmatched": 0}, "missing"),
        ({"updated_at": STAMP, "battles": None, "unmatched": 0}, "error"),
        (OSError("private path"), "error"),
        (ValueError("private contents"), "error"),
    ],
)
def test_missing_or_broken_log_does_not_expose_details(monkeypatch, account, reading, source):
    monkeypatch.setattr(growth_drops, "field_log", Mock(side_effect=[reading]))
    assert growth_drops.summary(account, [ROCK]) == {
        "source": source, "updated_at": None, "unmatched": 0, "items": {}
    }


def test_no_log_access_for_shared_directory_or_no_known_shortage(monkeypatch, account, tmp_path):
    forbid = Mock(side_effect=AssertionError("no attributable data"))
    monkeypatch.setattr(growth_drops, "field_log", forbid)
    assert not growth_drops.summary(account, [{**ROCK, "gap": None}])["items"]
    first = account.model_copy(update={"maa_dir": str(tmp_path / "synthetic")})
    second = first.model_copy(update={"id": "beta", "archived": True})
    report = growth_drops.summary(first, [ROCK], (first, second))
    assert report["source"] == "shared" and not report["items"]
    forbid.assert_not_called()


def test_demo_uses_only_bundled_briefing(monkeypatch, tmp_path):
    read = Mock(side_effect=AssertionError("demo must never read an account log"))
    monkeypatch.setattr(growth_drops, "field_log", read)
    report = growth_drops.summary(None, [ROCK])
    assert report["source"] == "demo"
    assert report["items"]["30012"] == [
        {
            "stage": "1-7", "count": 3, "runs": 2, "sanity": 12,
            "last_at": "2026-12-16T08:10:00+08:00",
        }
    ]
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert growth_drops.summary(None, [ROCK])["source"] == "missing"
    path = tmp_path / "demo-data" / "briefing.demo.json"
    path.parent.mkdir()
    path.write_text("invalid", encoding="utf-8")
    assert growth_drops.summary(None, [ROCK])["source"] == "error"
    read.assert_not_called()

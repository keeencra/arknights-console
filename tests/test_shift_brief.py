"""Only synthetic roles and existing snapshots. Viewing the board never refreshes a device."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from test_terminal_workspaces import make_role

from core.config import AccountConfig, AppConfig
from core.planners.monthly_card import BEIJING_TZ
from core.services import overview, shift_brief, skland

NOW = datetime(2031, 1, 1, 12, 45, tzinfo=BEIJING_TZ)


def account(name="alpha", uid="12345678", server="official"):
    return AccountConfig(
        id=name, name=name, server=server, emulator={"type": "none"},
        autopilot={"expected_uid": uid},
    )


def snapshot(now=NOW, **override):
    stamp = int(now.timestamp())
    return {
        "ts": stamp, "riic_ts": stamp,
        "main_stage": "2-1",
        "rooms": [{"kind": "控制中枢", "level": 3}],
        "tired": ["A", "B"], "ap": [230, 135], "weekly": [1010, 1800],
        **override,
    }


def bind(monkeypatch, accounts):
    links = {skland.scope(a): {"snapshot": s} for a, s in accounts}
    monkeypatch.setattr(skland, "read", lambda _: {"links": links})
    monkeypatch.setattr(skland, "bridge", Mock(side_effect=AssertionError("no network")))


def test_account_scoped_overview_exposes_only_relevant_evidence(monkeypatch, tmp_path):
    one = account()
    two = account("beta", "12345678", "bilibili")
    cfg = AppConfig(accounts=[one, two], data_dir=str(tmp_path))
    bind(monkeypatch, [
        (one, snapshot(main_stage="TR-11", name="hidden role")),
        (two, snapshot(main_stage="5-1", rooms=[{"kind": "控制中枢", "level": 5}], tired=[])),
    ])
    a, b = [r["shift"] for r in overview.build_live_overview(cfg, tmp_path, now=NOW)["accounts"]]
    assert a["phase"] == "pioneer" and a["tired"] == 2 and a["ap"] == [230, 135]
    assert a["stage"] == {"episode": 2, "code": "TR-11", "battle": False}
    assert b["phase"] == "routine" and b["tired"] == 0 and b["stage"]["code"] == "5-1"
    assert b["stage"]["battle"] and b["weekly"] == [1010, 1800]
    public = json.dumps([a, b])
    for key in ("uid", "token", "hidden role", "12345678", "alpha", "beta"):
        assert key not in public
    assert shift_brief.summarize(account(uid="87654321"), tmp_path, NOW)["status"] == "unlinked"
    assert shift_brief.summarize(account("beta"), tmp_path, NOW)["status"] == "unlinked"
    assert shift_brief.summarize(account(uid=""), tmp_path, NOW)["status"] == "unbound"
    skland.bridge.assert_not_called()


@pytest.mark.parametrize("hour,day,period,next_hour", [
    (0, "2030-12-31", "20:00", 4),
    (3, "2030-12-31", "20:00", 4),
    (4, "2031-01-01", "04:00", 12),
    (11, "2031-01-01", "04:00", 12),
    (12, "2031-01-01", "12:00", 20),
    (19, "2031-01-01", "12:00", 20),
    (20, "2031-01-01", "20:00", 4),
    (23, "2031-01-01", "20:00", 4),
])
def test_period_uses_beijing_time_and_rolls_over_the_year(tmp_path, hour, day, period, next_hour):
    now = NOW.replace(hour=hour, minute=0)
    info = shift_brief.summarize(account(), tmp_path, now.astimezone(UTC))
    assert (info["game_day"], info["period"]) == (day, period)
    boundary = datetime.fromisoformat(info["next_period"])
    assert boundary.hour == next_hour and now < boundary <= now + timedelta(hours=8)


@pytest.mark.parametrize("hour,age,status,base", [
    (4, 1, "previous", "previous"),
    (12, 1, "current", "previous"),
    (20, 1, "current", "previous"),
    (21, 900, "current", "current"),
    (21, 901, "expired", "expired"),
    (21, -1, "future", "future"),
])
def test_reference_times_are_independent(hour, age, status, base):
    now = NOW.replace(hour=hour, minute=0)
    info = shift_brief._evidence(snapshot(now - timedelta(seconds=age)), now)
    assert info["status"] == status and info["base_status"] == base
    assert bool(info["stage"]) == bool(info["ap"]) == (status == "current")
    assert bool(info["control"]) == bool(info["tired"]) == (base == "current")


def test_field_scan_does_not_renew_old_ap_or_weekly_totals():
    info = shift_brief._evidence(snapshot(NOW - timedelta(hours=1), field_at=int(NOW.timestamp())), NOW)
    assert info["ap"] is None and info["weekly"] is None and info["stage"] is None
    assert info["control"] == 3 and info["base_source"] == "field" and info["tired"] == 2
    info = shift_brief._evidence(snapshot(field_invalid=True), NOW)
    assert info["base_status"] == "changed" and info["tired"] is None and info["ap"]


@pytest.mark.parametrize("value", [None, [0, 0], [True, 100], [-1, 140], [1], "bad"])
def test_unknown_balances_and_conflicting_controls_are_never_zero_filled(value):
    info = shift_brief._evidence(snapshot(
        main_stage="unreviewed", ap=value, weekly=value,
        rooms=[{"kind": "控制中枢", "level": v} for v in (3, 5)], tired=["A", "A"],
    ), NOW)
    assert info["phase"] == "unknown"
    assert all(info[k] is None for k in ("control", "tired", "weekly", "stage", "ap"))


def test_bad_snapshot_does_not_block_other_accounts(tmp_path, monkeypatch):
    a = account()
    b = account("other")
    bind(monkeypatch, [(a, "corrupt"), (b, snapshot())])
    assert shift_brief.summarize(a, tmp_path, NOW)["status"] == "error"
    assert shift_brief.summarize(b, tmp_path, NOW)["phase"] == "pioneer"


def test_cloud_stage_is_validated_and_never_inferred_from_maa_default():
    a = account()
    role = make_role(a)
    role["info"]["currentTs"] = stamp = int(NOW.timestamp())
    for raw, expected in (("tr_11", "TR-11"), ("main_02-01", "2-1"), ("act_test", None), (True, None)):
        role["info"]["status"]["mainStageProgress"] = raw
        assert skland.project(a, [role], 0, stamp)["main_stage"] == expected

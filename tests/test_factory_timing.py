"""Synthetic station observations and the linked controller's actual recheck path."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import test_growth_currency_daily as coins
import test_growth_factory as factory
import test_growth_sanity as linked
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_operator_daily as op
import test_training_daily as tr

from core.automation import growth_factory, growth_special
from core.automation.ledger import Ledger, identity
from core.automation.session import ActionBlocked


@pytest.fixture
def device(tmp_path, monkeypatch):
    return linked.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return linked.clock.__wrapped__(monkeypatch)


def busy(number, *timers, product="赤金"):
    return tr.page(
        *factory.status(number, "生产中", queued=1),
        (product, 945, 176),
        *((text, 900, 346 + index * 60) for index, text in enumerate(timers)),
    )


def bound(frames):
    s = factory.session(frames)
    s.growth_binding = {"digest": "fixture"}
    s.growth_wait = None
    s.ledger = Mock()
    return s


def room_status(ledger, account):
    with ledger._open() as db:
        (row,) = db.execute(
            "SELECT station,state,seconds FROM growth_rooms WHERE owner=? AND kind='factory'",
            (identity(account),),
        )
        return tuple(row)


def test_busy_then_fresh_inventory_idle_order_measurement_and_promotion(tmp_path, device, clock, monkeypatch):
    cfg = coins.red_setup(tmp_path, **linked.LINK, sanity_runs=1, growth_red_stages=["AP-5"])
    device.frames = [
        shop.home(), *flow.stock(catalysts=1), factory.base(2),
        busy(2, "剩余时间：01:05:08"), factory.base(2), shop.home(),
    ]
    ledger = Ledger(Path(cfg.data_dir))
    with live.client_for(tmp_path, cfg) as client:
        timer = linked.arm(client)
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert result["results"][0]["verified_count"] == 0
        assert not ledger.review(cfg.accounts[0])["receipts"]
        assert room_status(ledger, cfg.accounts[0]) == (2, "busy", 3908)
        assert len(device.taps) == len(device.frames) - 1
        assert (1020, 628) not in device.taps and (1060, 590) not in device.taps
        due = clock.instant + timedelta(hours=1, minutes=5, seconds=8)
        assert datetime.fromisoformat(timer.status()["next_slot"]) == due
        timer.tick(timer.grant)
        assert len(device.taps) == len(device.frames) - 1

        clock.instant = due
        device.taps.clear()
        device.frames = [
            shop.home(), *flow.stock(catalysts=1), *factory.route(station=2, product=2, packs=2),
            *flow.stock(3, 0),
            *flow.replace(op.path("elite"), {"近卫双芯片15/3": "近卫双芯片3/3", "近卫双芯片12": "近卫双芯片0"}),
        ]
        monotonic = Mock(side_effect=[10.0, 12.1])
        monkeypatch.setattr(growth_factory, "time", Mock(monotonic=monotonic))
        result = linked.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"] and not timer.grant, result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps.count((1020, 628)) == device.taps.count((1060, 590)) == 1
        assert room_status(ledger, cfg.accounts[0]) == (2, "idle", None)
        with ledger._open() as db:
            (row,) = db.execute(
                "SELECT facts,evidence FROM actions WHERE owner=? AND step=? AND outcome='verified'",
                (identity(cfg.accounts[0]), growth_special.STEP),
            )
        facts, evidence = map(json.loads, row)
        assert evidence["production_seconds"] == 3
        assert evidence["stock"] == {"近卫芯片组": 0, "芯片助剂": 0}
        assert evidence["station"] == 2 and evidence["product_after"] == 3
        assert growth_special.settled(factory.PRODUCT, facts, evidence)
        # Historic receipts remain valid but cannot supply timing samples.
        old = evidence.copy()
        del old["production_seconds"]
        assert growth_special.settled(factory.PRODUCT, facts, old)
        for invalid in [None, False, True, 0, 1.5, "3", 601]:
            assert not growth_special.settled(
                factory.PRODUCT, facts, old | {"production_seconds": invalid},
            )
        assert not growth_special.settled(factory.PRODUCT, facts, evidence | {"product_after": 2})


@pytest.mark.parametrize("timers", [
    (), ("01:30",), ("00:00:00",), ("01:60:03",), ("99:00:60",),
    ("进驻时间01:20:20",), ("01:00:00", "02:00:00"), ("01:00:00", "01:00:00"),
    ("01:00:00", "0O:OO:OO"),
])
def test_uncertain_previous_order_records_only_busy_and_never_touches_it(timers):
    s = bound([factory.base(1), busy(1, *timers, product=factory.PRODUCT), op.home()])
    with pytest.raises(ActionBlocked, match="原订单"):
        factory.submit(s)
    s.ledger.observe_growth_room.assert_called_once_with(s.account, "factory", 1, "busy", seconds=None)
    assert len(s.actions) == 2 and not s.claims and not s.growth_wait


def test_existing_ready_product_is_not_ours_and_cannot_be_collected():
    s = bound([factory.base(1), factory.route()[4], op.home()])
    with pytest.raises(ActionBlocked, match="原订单"):
        factory.submit(s)
    s.ledger.observe_growth_room.assert_called_once_with(s.account, "factory", 1, "busy", seconds=None)
    assert len(s.actions) == 2 and not s.claims and not s.growth_wait


def test_wrong_station_and_pending_cannot_supply_observations():
    s = bound([factory.base(1), busy(2, "01:02:03"), op.home()])
    with pytest.raises(ActionBlocked, match="编号"):
        factory.submit(s)
    s.ledger.observe_growth_room.assert_not_called()
    s = bound(factory.route())
    s.pending = True
    with pytest.raises(ActionBlocked, match="待核实"):
        factory.submit(s)
    s.ledger.observe_growth_room.assert_not_called()
    assert not s.actions


def test_contradictory_idle_screen_does_not_authorize_a_recipe():
    room = tr.page(*factory.status(1), ("选择配方", 965, 484), ("剩余时间00:05:20", 900, 346))
    s = bound([factory.base(1), room, op.home()])
    with pytest.raises(ActionBlocked, match="空闲站点"):
        factory.submit(s)
    s.ledger.observe_growth_room.assert_not_called()
    assert not s.claims and len(s.actions) == 2


def test_existing_order_wake_requires_verified_return_to_home():
    s = bound([factory.base(1), busy(1, "01:00:00"), factory.base(1), op.home()])
    s.home.side_effect = [op.home(), ActionBlocked("首页账号不符")]
    with pytest.raises(ActionBlocked, match="账号"):
        factory.submit(s)
    assert not s.claims and not s.growth_wait


def test_no_link_means_no_observation_or_automatic_recheck():
    s = factory.session([factory.base(1), busy(1, "01:02:03"), op.home()])
    s.ledger = Mock()
    with pytest.raises(ActionBlocked, match="原订单"):
        factory.submit(s)
    assert not s.claims
    s.ledger.observe_growth_room.assert_not_called()


def test_short_order_polls_same_station_and_collects_exactly_one():
    frames = factory.route()
    frames[4:4] = [busy(1, t, product=factory.PRODUCT) for t in ("00:00:13", "00:00:03")]
    s = bound(frames)
    factory.submit(s)
    assert s.wait.call_args_list == [call(10), call(3)]
    assert len(s.claims) == s.actions.count(factory.START) == s.actions.count(factory.COLLECT) == 1
    assert not s.outcomes and not s.growth_wait
    s.ledger.observe_growth_room.assert_called_once_with(s.account, "factory", 1, "idle", seconds=None)


@pytest.mark.parametrize("timers", [
    [()], [("00:01:01",)], [("00:00:05", "00:00:06")],
    [("00:00:10",), ("00:00:10",)], [("00:00:10",), ("00:00:11",)],
])
def test_ambiguous_stalled_or_long_order_preserves_claim_and_never_restarts(timers):
    frames = factory.route()
    frames[4:4] = [busy(1, *t, product=factory.PRODUCT) for t in timers]
    s = bound(frames)
    with pytest.raises(ActionBlocked, match="待核实"):
        factory.submit(s)
    assert len(s.claims) == s.actions.count(factory.START) == 1
    assert not s.outcomes and not s.growth_wait and factory.COLLECT not in s.actions
    assert s.wait.call_count == len(timers) - 1


def test_interrupted_wait_leaves_claim_open():
    frames = factory.route()
    frames.insert(4, busy(1, "00:00:08", product=factory.PRODUCT))
    s = bound(frames)
    s.wait.side_effect = ActionBlocked("已急停")
    with pytest.raises(ActionBlocked, match="急停"):
        factory.submit(s)
    assert not s.growth_wait and len(s.claims) == 1 and not s.outcomes
    assert factory.COLLECT not in s.actions


def test_short_countdown_never_substitutes_for_rechecking_station_on_collection():
    frames = factory.route()
    factory.replace(frames[4], "制造站1", "制造站2")
    frames.insert(4, busy(1, "00:00:08", product=factory.PRODUCT))
    s = bound(frames)
    with pytest.raises(ActionBlocked, match="编号"):
        factory.submit(s)
    assert len(s.claims) == 1 and not s.outcomes and factory.COLLECT not in s.actions

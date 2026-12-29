"""Link each simulated battle to its own observed inventory or currency delta."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_activity_daily as activity
import test_growth_currency_daily as coins
import test_growth_currency_shop as quotes
import test_growth_sanity as sanity
import test_growth_shop as shop
import test_growth_special_daily as flow
import test_live_autopilot as live
import test_material_daily as mat
import test_penguin_daily as penguin
import test_training_daily as tr

from core.automation.ledger import Ledger
from core.planners.monthly_card import game_date


@pytest.fixture
def device(tmp_path, monkeypatch):
    return penguin.device.__wrapped__(tmp_path, monkeypatch)


@pytest.fixture
def clock(monkeypatch):
    return penguin.clock.__wrapped__(monkeypatch)


@pytest.mark.parametrize(("rates", "second", "cost"), [
    ((200, 900), "1-8", 8),
    # 6 / .59 > 8 / .80 initially. After a miss, 8 / (20 * .80 / 21) > 6 / .59.
    ((590, 800), "1-7", 6),
])
def test_miss_then_drop_replans_from_the_next_depot_read(tmp_path, device, clock, rates, second, cost):
    now = clock.instant
    cfg, ledger = penguin.setup(tmp_path, now, "enabled")
    account, day = cfg.accounts[0], game_date(now)
    samples = ledger.penguin_notice(now, detail=True)["rows"]
    quantities = dict(zip(("1-7", "1-8"), rates, strict=True))
    assert {r["stage"] for r in samples} == quantities.keys()
    ledger.save_penguin_notice(now, [
        dict(row, quantity=quantities[row["stage"]]) for row in samples
    ], "模拟国服普通掉落")

    stock = {"近卫芯片": 4, "固源岩": 3, "装置": 3}
    ledger.save_material_scan(account, day, "a" * 64, stock | {"龙门币": 250000}, [])
    device.frames = [
        tr.home(),
        *flow.warehouse(stock), *mat.run(80, "1-8", 8),
        *flow.warehouse(stock), *mat.run(72, second, cost),
        *flow.warehouse(stock | {"固源岩": 4}),
    ]
    with live.client_for(tmp_path, cfg) as client:
        for _ in range(2):
            materials = sanity.preview(client)["actions"][0]["materials"]
            assert materials["choice"]["stage"] == "1-8"
            assert ledger.growth_feedback(account, now)["runs"] == 0
        assert not device.taps
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and not result["growth_wait"]
        assert result["results"][0]["verified_count"] == 2
        assert device.taps.count((1100, 515)) == 2
        assert len(device.taps) == len(device.frames) - 1
        final = ledger.material_scan(account)
        assert not final["used"] and final["counts"]["固源岩"] == 4
        usage = ledger.daily_usage(account, day, now)["combat"]
        assert usage["material_farm"] == 2 and usage["spent"] == 8 + cost
        feedback = ledger.growth_feedback(account, now)
        assert feedback["runs"] == feedback["matched"] == 2
        assert feedback["spent"] == usage["spent"]
        assert [(r["stage"], r["cost"], r["drops"]) for r in feedback["recent"]] == [
            (second, cost, {"固源岩": 1}), ("1-8", 8, {"固源岩": 0}),
        ]

        # Reopening the same completed plan cannot turn the final stock into another drop.
        for _ in range(2):
            assert client.post(sanity.URL).status_code == 200
            assert ledger.growth_feedback(account, now) == feedback
        assert len(device.taps) == len(device.frames) - 1
        other = account.model_copy(deep=True)
        other.autopilot.expected_uid = "87654321"
        assert ledger.growth_feedback(other, now)["runs"] == 0


def test_activity_gain_uses_verified_balance_before_the_exchange(tmp_path, clock, device):
    clock.instant = datetime(2099, 12, 25, 5, tzinfo=UTC)
    cfg = activity.module_setup(tmp_path, clock)
    account = cfg.accounts[0]
    account.autopilot.daily.growth_penguin = True
    ledger = Ledger(Path(cfg.data_dir))
    # The notice estimates 12 coins. The replay actually earns 10 and the pack then costs 5.
    device.frames = [
        shop.home(), *coins.event_stock(), *quotes.event_quote(amount=5, units=2),
        *activity.event_replay(), *quotes.event_quote(amount=15, units=2),
        *coins.event_stock(), *quotes.event_quote(amount=15, units=2), *activity.buy_then_upgrade(15),
    ]
    with live.client_for(tmp_path, cfg) as client:
        timer = sanity.arm(client)
        result = sanity.tick(client, timer)
        assert result["state"] == "completed" and not result["pending"], result["results"]
        assert not timer.grant and result["results"][0]["verified_count"] == 3
        assert device.taps.count((1100, 515)) == 1
        assert len(device.taps) == len(device.frames) - 1
        usage = ledger.daily_usage(account, game_date(clock.instant), clock.instant)
        assert usage["special"]["event"] == 5 and usage["special"]["event_runs"] == 1
        assert usage["module_steps"] == 1
        feedback = ledger.growth_feedback(account, clock.instant)
        assert feedback["runs"] == 1 and feedback["spent"] == usage["combat"]["spent"] == 12
        battle, = feedback["recent"]
        assert (battle["stage"], battle["cost"], battle["currency"], battle["gain"]) == (
            "AB-4", 12, "活动币", 10,
        )

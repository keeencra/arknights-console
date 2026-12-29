"""Verified receipt + one-use read pairing and local, bounded yield calibration."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
import test_growth_currency as coins
import test_growth_resources as resources
import test_growth_special as special
import test_penguin_plan as plan

from core.automation import growth_feedback as feedback
from core.automation import material_policy, penguin_cache, penguin_plan, rotation
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.planners.monthly_card import game_date

ROCK = {"stage": "1-7", "stage_id": "main_01-07", "cost": 6, "drops": ["固源岩"]}
BASE = {"固源岩": 3, "糖": 2}


@pytest.fixture
def db(tmp_path):
    with Ledger(tmp_path)._open(write=True) as cx:
        yield cx


def record(
    db,
    now,
    *,
    stage=ROCK,
    items=None,
    padding_only=(),
    counts=None,
    status="verified",
    owner="one",
    patch=None,
    job=None,
    gain=0,
    expiry="",
):
    """Insert synthetic receipts only, using the same metadata binding as Ledger.claim."""
    token = uuid4().hex
    day = game_date(now)
    counts = counts or BASE
    scan = material_policy.save_scan(db, owner, day, "digest", counts, [stage])
    db.execute("UPDATE material_scan SET used=1 WHERE token=?", (scan,))
    f = {
        "scan": scan,
        "templates": "digest",
        "game_day": day,
        "before": 80,
        "cost": stage["cost"],
        "quantity": 1,
        "method": "auto_deploy",
        "difficulty": "normal",
    }
    e = {
        "after": 80 - stage["cost"],
        "stage": stage["stage"],
        "stars": 3,
        "quantity": 1,
        "difficulty": "normal",
    }
    report, step = {"choice": stage}, "material_farm"
    if "activity_id" in stage:
        f["activity_id"] = stage["activity_id"]
    if job:
        step = "growth_special"
        quote = {"balance": 3, "price": 20, "stock": 5, "pack": 1, "expiry": expiry}
        f.update(job=job, stage=stage["stage"], action="farm", quote=quote)
        report["activity"] = {"events": [{"id": job.get("activity", {}).get("id"), "stages": [stage]}]}
        e = {
            "action": "farm",
            "kind": job["kind"],
            "name": job["name"],
            "stage": stage["stage"],
            "stars": 3,
            "home": True,
            "after": 80 - stage["cost"],
            "balance": 3 + gain,
            "gain": gain,
            "quote": quote | {"balance": 3 + gain},
        }
    if patch:
        e.update(patch)
    feedback.bind(
        db,
        owner,
        token,
        step,
        stage["stage"],
        f,
        {"item_ids": items or {"固源岩": "30012", "糖": "30022"}, "padding_only": padding_only},
        report,
    )
    db.execute(
        """INSERT INTO actions(id,owner,step,target,game_day,facts,outcome,resolved_at,evidence)
                VALUES(?,?,?,?,?,?,?,?,?)""",
        (token, owner, step, stage["stage"], day, json.dumps(f), status, now.isoformat(), json.dumps(e)),
    )
    return token


def sample(stage=ROCK, name="固源岩", item="30012", quantity=490):
    return {
        "stage": stage["stage"],
        "stage_id": stage["stage_id"],
        "cost": stage["cost"],
        "item_id": item,
        "name": name,
        "start": 1556676000000,
        "end": None,
        "times": 1000,
        "quantity": quantity,
    }


@pytest.mark.parametrize(
    "change",
    [
        "negative",
        "missing",
        "excess",
        "bool",
        "late",
        "replaced",
        "wrong_uid",
        "manual",
        "pending",
        "later_action",
    ],
)
def test_bad_pair_never_becomes_a_miss(db, change):
    now = rotation.utc_now()
    status = {"manual": "manual_applied", "pending": "pending"}.get(change, "verified")
    token = record(db, now, status=status)
    if change == "replaced":
        material_policy.save_scan(db, "one", game_date(now), "digest", BASE, [ROCK])
    if change == "later_action":
        db.execute(
            "INSERT INTO actions(id,owner,step,outcome) VALUES('other','one','material_craft','verified')"
        )
    counts = {
        "negative": BASE | {"糖": 1},
        "missing": {"固源岩": 4},
        "excess": BASE | {"固源岩": 14},
        "bool": BASE | {"固源岩": True},
    }.get(change, BASE)
    when = now + timedelta(minutes=6) if change == "late" else now
    assert not feedback.attach(db, "two" if change == "wrong_uid" else "one", token, counts, when)
    data = feedback.read(db, "one", now).summary()
    assert data["matched"] == 0
    assert data["spent"] == (6 if status == "verified" else 0)
    assert not feedback.read(db, "two", now).summary()["runs"]


@pytest.mark.parametrize(
    "bad",
    [
        {"after": 75},
        {"quantity": 2},
        {"stars": 2},
        {"stage": "1-8"},
        {"difficulty": "challenge"},
        {"after": False},
    ],
)
def test_inconsistent_bills_are_ignored(db, bad):
    now = rotation.utc_now()
    record(db, now, patch=bad)
    assert not feedback.read(db, "one", now).summary()["runs"]


def test_read_is_once_only_and_does_not_turn_a_byproduct_into_a_normal_drop(db):
    now = rotation.utc_now()
    token = record(db, now)
    assert feedback.attach(db, "one", token, {"固源岩": 5, "糖": 3}, now)
    assert not feedback.attach(db, "one", token, BASE, now)
    samples = feedback.read(db, "one", now)
    assert samples.summary()["recent"][0]["drops"] == {"固源岩": 2, "糖": 1}
    assert samples.material(ROCK, sample(name="糖", item="30022")) == 0.49
    assert samples.material(ROCK, sample()) == pytest.approx((20 * 0.49 + 2) / 21)
    assert samples.material(ROCK, sample(quantity=800)) == pytest.approx(18 / 21)
    (rate,) = samples.summary()["rates"]
    assert rate["spent"] == 6 and rate["quantity"] == 2 and rate["sanity_per_item"] == pytest.approx(7)
    assert feedback.read(db, "one", now + timedelta(days=1)).summary()["matched"] == 1
    for outside in (now - timedelta(seconds=1), now + timedelta(days=30)):
        assert not feedback.read(db, "one", outside).summary()["runs"]


@pytest.mark.parametrize("before,after", [(None, None), (None, 7), (4, None), (4, 6)])
def test_optional_padding_stock_never_fabricates_a_drop_or_blocks_real_samples(db, before, after):
    now = rotation.utc_now()
    stage = ROCK | {"drops": ["固源岩", "糖"]}
    token = record(db, now, stage=stage, counts={"固源岩": 3} | ({"糖": before} if before else {}),
                   padding_only=["糖"])
    assert feedback.read(db, "one", now).summary()["spent"] == 6
    assert not feedback.attach(db, "one", token, {"糖": 7}, now)
    assert feedback.attach(db, "one", token, {"固源岩": 4} | ({"糖": after} if after else {}), now)
    samples = feedback.read(db, "one", now)
    assert samples.material(stage, sample()) == pytest.approx((20 * 0.49 + 1) / 21)
    expected = (20 * 0.49 + 2) / 21 if before and after else 0.49
    assert samples.material(stage, sample(name="糖", item="30022")) == pytest.approx(expected)


def test_only_recent_50_confirmed_replays_count(db):
    now = rotation.utc_now()
    for i in range(53):
        assert feedback.attach(db, "one", record(db, now), BASE | {"固源岩": 4 if i < 3 else 3}, now)
    samples = feedback.read(db, "one", now)
    assert samples.summary()["spent"] == 300 and samples.summary()["matched"] == 50
    assert samples.material(ROCK, sample()) == pytest.approx(9.8 / 70)


@pytest.mark.parametrize("mismatch", ["cost", "stage", "id", "period", "event", "item"])
def test_no_borrowing_across_identities_or_drop_windows(db, mismatch):
    now = rotation.utc_now()
    assert feedback.attach(db, "one", record(db, now), BASE, now)
    row, stage = sample(), ROCK.copy()
    if mismatch == "cost":
        row["cost"] = 7
    elif mismatch == "stage":
        row["stage"] = "1-8"
    elif mismatch == "id":
        row["stage_id"] += "_rep"
    elif mismatch == "period":
        row["start"] = int(now.timestamp() * 1000) + 1
    elif mismatch == "event":
        stage["activity_id"] = "100"
    else:
        row["item_id"] = "30013"
    assert feedback.read(db, "one", now).material(stage, row) == 0.49


def test_actual_observation_can_switch_direct_farm_to_ingredient_route_and_reduce_shop_value(db):
    now = rotation.utc_now()
    settings = plan.CFG | {"growth_expand": True, "material_craft": True}
    p = resources.account(**settings).autopilot.daily
    supply = resources.supply(resources.step({"30013": 1}), **settings)
    product = {"stage": "2-1", "stage_id": "main_02-01", "cost": 12, "drops": ["固源岩组"]}
    stats = {"state": "ready", "rows": [sample(), sample(product, "固源岩组", "30013", 1000)]}
    stock = dict.fromkeys(supply["names"], 0) | {"固源岩": 4, "龙门币": 50000}

    def simulate(offers=None):
        return penguin_plan.plan(
            p,
            supply,
            [ROCK, product],
            stock,
            offers or {},
            0,
            stats,
            feedback=feedback.read(db, "one", now),
            now=now,
        )

    shop = {"固源岩组": plan.offer("固源岩组")}
    assert simulate()["choice"]["stage"] == "2-1"
    assert simulate(shop)["training"]["special"][0]["economy"]["alternative"] == 12
    assert feedback.attach(db, "one", record(db, now), BASE | {"固源岩": 4}, now)
    r = simulate()
    assert r["choice"]["stage"] == "1-7" and r["training"]["jobs"][0]["count"] == 1
    assert simulate(shop)["training"]["special"][0]["economy"]["alternative"] == pytest.approx(11.66667)
    assert stats["rows"][0] == sample()


def test_currency_and_material_use_the_same_replay_but_only_with_matching_identity(db):
    now = rotation.utc_now()
    src = plan.offer("固源岩组", 12)
    job = {"name": "固源岩组", "kind": "event", "gap": 1, **src}
    a = {
        "stage": "AA-2",
        "stage_id": "act10side_02",
        "cost": 12,
        "gain": 12,
        "activity_id": "100",
        "drops": ["固源岩"],
        "event": "测试",
    }
    token = record(db, now, job=job, stage=a, gain=10, expiry=job["activity"]["shop_end"])
    fresh = feedback.read(db, "one", now)
    assert fresh.summary()["matched"] == 0 and fresh.summary()["recent"][0]["gain"] == 10
    assert fresh.material(a, sample(a)) == 0.49
    assert feedback.attach(db, "one", token, BASE | {"固源岩": 4}, now)
    fresh = feedback.read(db, "one", now)
    assert fresh.material(a, sample(a)) == pytest.approx(10.8 / 21)
    assert fresh.currency(job, a, now)["gain"] == pytest.approx(250 / 21)
    assert fresh.currency(job | {"activity": job["activity"] | {"id": "0100"}}, a, now) is None
    assert fresh.currency(job | {"shop": "其他"}, a, now) is None
    assert fresh.currency(job, a | {"cost": 10}, now) is None
    report = {"training": {"special": [job]}}
    fresh.jobs(resources.account(**plan.CFG).autopilot.daily, report, now)
    assert job["observed_gains"]["AA-2"]["gain"] == pytest.approx(250 / 21)
    assert src["activity"]["stages"][0]["gain"] == 12


def test_manual_event_receipts_are_scoped_even_before_next_job_adds_shop_fields(db):
    now = rotation.utc_now()
    p = resources.account(**(plan.CFG | special.EVENT | coins.EVENT | {"growth_activity": False})).autopilot.daily
    order = {"kind": "event", "name": "数据增补条", "gap": 3}
    report = {"training": {"special": [order]}}
    job = order | {"event": p.growth_event_name, "shop": p.growth_shop_name}
    expiry = (now + timedelta(days=1)).isoformat()
    record(db, now, stage=coins.ROUTE, job=job, gain=8, expiry=expiry)
    record(db, now, stage=coins.ROUTE, job=job | {"shop": "其他商店"}, gain=40, expiry=expiry)
    fresh = feedback.read(db, "one", now)
    fresh.jobs(p, report, now)
    assert order["observed_gains"] == {"AB-4": {"gain": 248 / 21, "expiry": expiry}}
    assert fresh.currency(job, coins.ROUTE, now + timedelta(days=1)) is None


def test_real_coin_receipt_changes_the_credit_of_a_material_stage(db):
    now = rotation.utc_now()
    p = resources.account(**plan.CFG).autopilot.daily
    supply = resources.supply(resources.step({"30013": 1, "30023": 1}), **plan.CFG)
    stock = dict.fromkeys(supply["names"], 0)
    a = {"stage": "1-7", "stage_id": "main_01-07", "cost": 6, "drops": ["固源岩组"]}
    b = {"stage": "2-1", "stage_id": "main_02-01", "cost": 14, "drops": ["糖组"]}
    c = a | {"stage": "AA-2", "stage_id": "act10side_02", "cost": 12,
             "activity_id": "100", "gain": 12, "event": "测试"}
    rows = [sample(x, "固源岩组", "30013", 1000) for x in (a, c)] + [sample(b, "糖组", "30023", 1000)]
    offer = plan.offer("糖组", 12)

    def choose():
        return penguin_plan.plan(p, supply, [a, b, c], stock, {}, 0, {"state": "ready", "rows": rows},
                                 opportunities={"糖组": offer}, feedback=feedback.read(db, "one", now), now=now)

    r = choose()
    assert r["choice"]["stage"] == "AA-2" and r["efficiency"]["candidates"][0]["shop_credit"] == 14
    job = {**offer, "name": "糖组", "kind": "event", "gap": 1}
    record(db, now, stage=c, job=job, gain=10, expiry=offer["activity"]["shop_end"])
    assert choose()["choice"]["stage"] == "1-7"
    assert c["gain"] == 12


def test_transaction_rechecks_this_roles_estimate_and_rejects_an_old_route(db):
    now = rotation.utc_now()
    day = game_date(now)
    opts = plan.CFG | {"growth_activity": False, "growth_special": False,
                       "growth_event_price": 0, "growth_event_runs": 0, "growth_event_limit": 0}
    p = resources.account(**opts).autopilot.daily
    supply = resources.supply(resources.step({"30012": 1}), **opts)
    second = ROCK | {"stage": "1-8", "stage_id": "main_01-08", "cost": 8}
    choices = [ROCK, second]
    penguin_cache.save(db, now, [sample(quantity=590), sample(second, quantity=800)], "模拟")
    token = record(db, now, stage=second)
    assert feedback.attach(db, "one", token, BASE, now)
    stock = dict.fromkeys(supply["names"], 0)
    scan = material_policy.save_scan(db, "one", day, "digest", stock, choices)
    f = {"templates": "digest", "scan": scan, "cost": 8}
    before = material_policy.analyze(p, choices, stock, supply, db=db, owner="another")
    assert before["choice"]["stage"] == "1-8"
    with pytest.raises(SafetyViolationError):
        material_policy.consume(db, "one", day, p, "1-8", f, supply, choices=choices)
    assert not material_policy.latest(db, "one")["used"]
    material_policy.consume(db, "one", day, p, "1-7", f | {"cost": 6}, supply, choices=choices)
    assert material_policy.latest(db, "one")["used"]

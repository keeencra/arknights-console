"""Only generated catalogues, synthetic frames, virtual devices and per-test SQLite files."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as reward
import test_rotation as rot
import test_sanity_daily as combat
from pydantic import ValidationError

from core.automation import continuity, depot, material_policy
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy, EventRotationPolicy
from core.planners.monthly_card import game_date
from core.services.overview import resolve_account_dir

GOALS = [{"name": "固源岩", "target": 10}, {"name": "糖", "target": 5}]
DEMAND = {"material_farm": True, "material_mode": "demand", "material_runs": 4}


def stage(code, cost, *ids):
    return {
        "code": code, "apCost": cost,
        "dropInfos": [{"itemId": i, "dropType": "NORMAL_DROP"} for i in ids],
    }


STAGES = [stage("1-7", 6, "30012"), stage("1-8", 8, "30022")]


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setattr(continuity.Batch, "_wait", lambda self: self.check())
    return rot.devices.__wrapped__(tmp_path, monkeypatch)[0]


def setup(tmp_path, *, scan=False, stages=STAGES, **options):
    opts = {"depot_scan": True} if scan else DEMAND
    cfg = combat.config(tmp_path, opts | {"material_goals": GOALS} | options)
    cfg.rotation.resume_tasks = True
    cfg.rotation.times = ["11:00", "21:00"]
    # Same-day roster tests also need a slot after 21:00 and before the 04:00 reset.
    if options.get("material_mode") in ("training", "modules"):
        cfg.rotation.times.insert(0, "03:59")
    a = cfg.accounts[0]
    a.autopilot.rotate = True
    root = Path(a.maa_dir) / "resource"
    (root / "stages.json").write_text(json.dumps(stages), encoding="utf8")
    return cfg


def warehouse(*rows):
    f = battle.frame(
        ("基础物品", 870, 39), ("养成材料", 1030, 39), ("特别纪念", 1200, 39), *rows
    )
    f.image.paste(reward.IMAGES["Return"], (44, 20))
    return f


def stock(rock=10, sugar=5):
    return [
        warehouse(),
        warehouse((f"固源岩×{rock}", 412, 240), ("糖", 688, 312), (str(sugar), 688, 353), "已到底"),
        live.home(),
    ]


def run(n=35, code="1-7", cost=6):
    return [
        combat.recent(n, code), combat.detail(n, stage=code, cost=cost),
        *combat.course(n, code, cost), combat.menu(), live.home(),
    ]


def execute(client, plan=None):
    r = live.run(client, plan or rot.preview(client), confirm_rotation=True, confirm_spend=True)
    assert r.status_code == 202, r.text
    return live.completed(client)


@pytest.mark.parametrize("mode", ["daily", "now", "all", "batch", "timed"])
def test_restock_reselects_from_actual_stock_and_returns_home(tmp_path, device, monkeypatch, mode):
    cfg = setup(tmp_path)
    device.frames = [
        live.home(), *stock(8, 4), *run(), *stock(10, 4), *run(29, "1-8", 8), *stock(11, 6),
    ]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        row = plan["actions"][0]
        assert row["uses_resources"] and not row["materials"]["choice"] and not device.taps
        assert [c["stage"] for c in row["materials"]["choices"]] == ["1-7", "1-8"]
        if mode == "now":
            assert live.run(client, plan, confirm_rotation=True).status_code == 403
            result = execute(client)
        elif mode == "timed":
            plan = rot.preview(client, "timed")
            assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 202
            timer = client.app.state.rotation_timer
            now = datetime.fromisoformat(timer.grant.slots[0])
            monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
            timer.tick(timer.grant)
            result = live.completed(client)
        elif mode == "batch":
            result = batch.execute(client, batch.options(client), spend=True)
        else:
            if mode == "daily":
                plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            else:
                plan = live.preview(client)
            result = combat.submit(client, plan)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["verified_count"] == 2
        assert "达标" in result["results"][0]["message"]
        assert not result["pending"]
        assert len(device.taps) == len(device.frames) - 1
        info = client.get("/api/accounts/fixture/briefing").json()
        assert info["daily"]["usage"]["combat"]["spent"] == 14
        assert [r["target"] for r in info["review"]["receipts"]] == ["1-8", "1-7"]
        assert [r["gap"] for r in info["daily"]["materials"]["rows"]] == [0, 0]
        assert live.UID not in str(info["daily"]["materials"])


def test_scan_only_reads_multiple_pages_no_combat_or_budget(tmp_path, device):
    cfg = setup(tmp_path, scan=True)
    device.frames = [
        live.home(), warehouse(), warehouse(("固源岩×6", 440, 332)),
        warehouse(("糖×4", 260, 280)), live.home(),
    ]
    device.swipe_px = lambda *args: device.taps.append(args)
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["actions"][0]["uses_resources"]
        result = rot.submit(client, plan)
        assert result["state"] == "completed", result["results"]
        assert result["results"][0]["outcome"] == "observed"
        assert len(device.taps) == 4 and len(device.taps[2]) == 4
        info = live.preview(client)["actions"][0]["materials"]
        assert info["choice"]["stage"] == "1-7"
        assert [r["gap"] for r in info["rows"]] == [4, 1]
        assert not Ledger(Path(cfg.data_dir)).review(cfg.accounts[0])["receipts"]


def test_icon_only_with_exact_quantity(tmp_path, device):
    cfg = setup(tmp_path, scan=True)
    icon = reward.pattern(92, (96, 96))
    root = Path(cfg.accounts[0].maa_dir) / "resource/item"
    root.mkdir()
    icon.save(root / "30012.png")
    page = warehouse(("4", 548, 340), ("糖×8", 760, 537), "已到底")
    page.image.paste(icon, (480, 252))
    device.frames = [live.home(), warehouse(), page, live.home()]
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["state"] == "completed"
        info = live.preview(client)["actions"][0]["materials"]
        assert info["rows"][0]["gap"] == 6


@pytest.mark.parametrize("issue", ["missing", "decimal", "abbreviated", "duplicate", "wrong_page", "uid", "popup"])
def test_incomplete_or_unsafe_inventory_never_spends(tmp_path, device, issue):
    cfg = setup(tmp_path)
    device.frames = [live.home(), *stock(1, 2)]
    page = device.frames[2]
    if issue in ("missing", "abbreviated", "decimal"):
        page.lines[3]["text"] = {"missing": "源岩×1", "abbreviated": "固源岩×1万", "decimal": "固源岩×1.2"}[issue]
    if issue == "duplicate":
        page.lines += battle.frame(("固源岩×8", 320, 418)).lines
    if issue == "wrong_page":
        page.lines[1]["text"] = "材料加工"
    if issue == "uid":
        device.frames[-1] = reward.home(uid="98765432")
    if issue == "popup":
        page.lines += battle.frame("确认使用").lines
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client)
        assert not result["pending"] and len(device.taps) <= 3
        assert not result["results"][0]["verified_count"]
        report = live.preview(client)["actions"][0]["materials"]
        assert report["rows"][0]["stock"] is None and report["choice"] is None


@pytest.mark.parametrize("reason", ["met", "no_route", "reserve", "cost", "zero_drop", "budget"])
def test_stop_without_guessing_rewards_or_switching_to_fixed(tmp_path, device, reason):
    cfg = setup(tmp_path, material_runs=2, material_stage="1-8", material_stages=["1-7"], sanity_reserve=10)
    device.frames = [live.home()]
    if reason in ("met", "no_route"):
        device.frames += stock(10, 5 if reason == "met" else 4)
    elif reason in ("reserve", "cost"):
        device.frames += [*stock(5), combat.recent(15), combat.detail(15, cost=7 if reason == "cost" else 6)]
        if reason == "reserve":
            device.frames += [combat.menu(), live.home()]
    else:
        device.frames += [*stock(9), *run(), *stock(9)]
        if reason == "zero_drop":
            device.frames += [*run(29), *stock(10)]
        else:
            cfg.safety.max_actions_per_run = 1
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client)
        assert result["state"] == ("not_executed" if reason == "cost" else "completed"), result
        assert len(device.taps) == len(device.frames) - 1
        expected = {"zero_drop": 2, "budget": 1}.get(reason, 0)
        assert result["results"][0]["verified_count"] == expected
        if reason == "zero_drop":
            assert not live.preview(client)["executable_actions"]


def test_stock_plan_filters_and_ranks(tmp_path):
    cfg = setup(tmp_path, stages=[
        *STAGES, stage("1-6", 7, "30012", "30022"), stage("1-3", 9, "30012", "30022"),
        stage("AB-1", 1, "30012"), stage("1-9", 5, "30012"), stage("1-9", 8, "30012"),
        stage("1-1", 37, "30022"), stage("1-2", 1, "30011"),
        {"code": "1-4", "apCost": 1, "dropInfos": [{"itemId": "30012", "dropType": "SPECIAL_DROP"}]},
    ])
    a = cfg.accounts[0]
    p = a.autopilot.daily
    choices = material_policy.catalog(p, a.maa_dir)
    assert {c["stage"] for c in choices} == {"1-3", "1-6", "1-7", "1-8"}
    assert material_policy.analyze(p, choices, {"固源岩": 0, "糖": 4})["choice"]["stage"] == "1-6"
    assert material_policy.analyze(p, choices, {"固源岩": 8, "糖": 6})["choice"]["stage"] == "1-7"
    assert not material_policy.analyze(p, choices, {"固源岩": 8})["choice"]


@pytest.mark.parametrize("issue", ["stale", "future", "partial", "fresh"])
def test_export_is_preview_only_and_never_grants_action(tmp_path, device, issue):
    cfg = setup(tmp_path)
    cfg.safety.read_only_mode = True
    folder = resolve_account_dir(cfg.accounts[0], Path(cfg.data_dir))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "latest_DepotData.json"
    when = datetime.now(UTC) + timedelta(days={"stale": -1, "future": 1}.get(issue, 0))
    path.write_text(json.dumps({
        "done": issue != "partial", "syncTime": when.isoformat(), "data": {"30012": 0, "30022": 8},
    }))
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        info = plan["actions"][0]["materials"]
        assert bool(info["choice"]) == (issue == "fresh")
        assert live.run(client, plan, confirm_rotation=True, confirm_spend=True).status_code == 403
        assert not device.taps
    cfg.safety.read_only_mode = False
    device.frames = [live.home(), *stock()]
    with live.client_for(tmp_path, cfg) as client:
        assert execute(client)["results"][0]["verified_count"] == 0
        assert len(device.taps) == 3
        assert json.loads(path.read_text())["data"]["30012"] == 0


@pytest.mark.parametrize("issue", ["cost", "expired", "owner", "target", "token", "replay", "digest", "unknown"])
def test_claim_revalidates_one_use_scan_in_transaction(tmp_path, issue):
    cfg = setup(tmp_path)
    a = cfg.accounts[0]
    db = Ledger(Path(cfg.data_dir))
    choices = material_policy.catalog(a.autopilot.daily, a.maa_dir)
    digest = depot.inputs(a, "material_farm", choices)[0]
    counts = {"固源岩": 5, "糖": 4}
    if issue == "unknown":
        counts.pop("糖")
    token = db.save_material_scan(a, game_date(), digest, counts, choices)
    facts = {
        "templates": digest, "game_day": game_date(), "quantity": 1, "difficulty": "normal",
        "before": 50, "method": "auto_deploy", "cost": 6, "scan": token,
    }
    if issue == "expired":
        with db._open(write=True) as con:
            con.execute("UPDATE material_scan SET at=?", ((datetime.now(UTC) - timedelta(hours=1)).isoformat(),))
    if issue == "owner":
        a.autopilot.expected_uid = "88888888"
    if issue == "digest":
        facts["templates"] = "different"
    if issue == "cost":
        facts["cost"] = 8
    if issue == "token":
        facts["scan"] = "other"
    if issue == "replay":
        claim = db.claim(a, "material_farm", "1-7", facts)
        db.close(claim, "manual_not_applied", {"manual": True})
    with pytest.raises(SafetyViolationError):
        db.claim(a, "material_farm", "1-8" if issue == "target" else "1-7", facts)
    assert not db.pending()


@pytest.mark.parametrize("patch", [
    {"depot_scan": True}, DEMAND, {"material_goals": GOALS * 2},
    {"material_goals": [{"name": "未知物品", "target": 2}]},
    {"material_goals": [{"name": "糖", "target": True}]},
    {"material_goals": [{"name": "糖", "target": 0}]},
    {"material_stages": ["EV-1"]}, {"material_stages": ["*"]}, {"material_mode": "auto"},
])
def test_policy_validation_and_safe_defaults(patch):
    p = DailyPolicy()
    assert not p.depot_scan and not p.by_demand() and p.material_mode == "fixed"
    with pytest.raises(ValidationError):
        DailyPolicy(**patch)


def test_interruption_after_battle_requires_fresh_scan_before_resume(tmp_path, device):
    cfg = setup(tmp_path, material_runs=2)
    device.frames = [live.home(), *stock(9), *run(), battle.frame("未知画面")]
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client)
        assert result["state"] == "partial" and not result["pending"]
        assert result["checkpoint"]["remaining"] == 1
        report = live.preview(client)["actions"][0]["materials"]
        assert report["choice"] is None and "战前" in report["source"]
    device.taps.clear()
    device.frames = [live.home(), *stock(10, 4), *run(29, "1-8", 8), *stock()]
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "resume")
        assert "再刷 1 场" in str(plan["actions"][0]["targets"])
        result = execute(client, plan)
        assert result["state"] == "completed" and result["checkpoint"] is None
        assert result["results"][0]["verified_count"] == 1
        assert len(device.taps) == len(device.frames) - 1
        assert not rot.preview(client)["executable_actions"]


def test_uncertain_settlement_cannot_trigger_another_scan_or_battle(tmp_path, device):
    cfg = setup(tmp_path)
    cfg.rotation.reconnect = True
    device.frames = [live.home(), *stock(8), *run()[:3], battle.frame("网络连接中断", ("重试", 820, 560))]
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client)
        assert result["state"] == "pending" and len(device.taps) == 7
        assert result["pending"][0]["target"] == "1-7"
        assert not rot.preview(client)["executable_actions"]
        assert client.post(live.BASE + "dry-run?rotation=resume").status_code == 409
        assert len(device.taps) == 7


def test_scan_without_demand_cannot_enable_battle_or_bypass_reward_scope(tmp_path, device):
    cfg = setup(tmp_path, scan=True)
    cfg.accounts[0].autopilot.reward_claims = ["daily"]
    with live.client_for(tmp_path, cfg) as client:
        plan = client.post(live.BASE + "dry-run?reward_account_id=fixture").json()["plan"]
        assert [a["step"] for a in plan["actions"]] == ["claim_daily"]
        assert not batch.options(client, strategy="inspect")["actions"]
        assert not device.taps


def test_activity_pauses_auto_selection_then_restores_without_changing_policy(tmp_path, device, monkeypatch):
    cfg = setup(tmp_path)
    p = cfg.accounts[0].autopilot
    p.allow_event_clear = True
    p.event_rotation = EventRotationPolicy(
        enabled=True, starts_at="2026-12-01T12:00", stages_end="2026-12-28T12:00", shop_end="2027-01-01T04:00"
    )
    now = rot.NOW
    monkeypatch.setattr(rot.rotation, "utc_now", lambda: now)
    with live.client_for(tmp_path, cfg) as client:
        plans = rot.preview(client)["actions"]
        assert [row["step"] for row in plans if not row.get("blocked_reason")] == ["event_clear"]
        timed = rot.preview(client, "timed")
        assert timed["actions"][-1]["event_slots"] == timed["rotation"]["slots"][1:]
        now += timedelta(days=1)
        plans = rot.preview(client)["actions"]
        assert [row["step"] for row in plans if not row.get("blocked_reason")] == ["material_farm"]
        assert p.daily.by_demand() and not device.taps


@pytest.mark.parametrize("change", ["icon", "table", "cost", "goal"])
def test_changed_stage_resources_or_policy_revoke_preview(tmp_path, device, change):
    cfg = setup(tmp_path)
    a = cfg.accounts[0]
    root = Path(a.maa_dir) / "resource"
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        if change == "icon":
            (root / "item").mkdir()
            reward.pattern(3, (96, 96)).save(root / "item/30012.png")
        elif change == "goal":
            a.autopilot.daily.material_goals[0].target = 100
            live.save_config(cfg, tmp_path / "config.json")
        else:
            new = [*STAGES, stage("1-2", 5, "30012")] if change == "table" else [stage("1-7", 7, "30012")]
            (root / "stages.json").write_text(json.dumps(new))
        assert live.run(client, plan, confirm_spend=True, confirm_rotation=True).status_code == 409
        assert not device.taps


def test_post_battle_no_verified_quantity_never_guesses_a_drop(tmp_path, device):
    cfg = setup(tmp_path)
    device.frames = [live.home(), *stock(9), *run(), *stock("—")]
    with live.client_for(tmp_path, cfg) as client:
        result = execute(client)
        assert result["results"][0]["verified_count"] == 1
        assert "未核实" in result["results"][0]["message"]
        assert len(device.taps) == len(device.frames) - 1
        assert not live.preview(client)["actions"][0]["materials"]["choice"]


def test_explicit_allowlist_prioritizes_order_for_ties_and_cost_cap(tmp_path):
    cfg = setup(tmp_path, stages=[*STAGES, stage("1-5", 6, "30012")],
                material_stages=["1-7", "1-5", "1-8"], sanity_cost_limit=6)
    a = cfg.accounts[0]
    p = a.autopilot.daily
    choices = material_policy.catalog(p, a.maa_dir)
    assert [c["stage"] for c in choices] == ["1-7", "1-5"]
    assert material_policy.analyze(p, choices, {"固源岩": 7, "糖": 1})["choice"]["stage"] == "1-7"

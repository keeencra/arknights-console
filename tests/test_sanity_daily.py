"""Isolated daily combat flows: artificial pixels, OCR and adapter, no game or MAA."""

from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as rewards
from pydantic import ValidationError

from core.automation import ledger, sanity_policy, sanity_screen
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import DailyPolicy, ServerRegion
from core.planners.monthly_card import game_date

FARM = {"material_farm": True, "material_stage": "1-7"}
CLEAR = {"sanity_clear": True, "sanity_stage": "CE-6", "sanity_runs": 2}
PILL = {"expiring_medicine": True}
WEEK = {"annihilation": True, "annihilation_limit": 2}
ALL = WEEK | PILL | FARM | CLEAR
FILES = [
    *sanity_screen.MEDICINE,
    *sanity_screen.DELEGATE,
    "StageNavigation/Resource/StageResource",
    "StageNavigation/Episode/StageTheme",
    "StageNavigation/Episode/01@EnterEpisodeNew",
]
SAMPLES = {
    name.split("/")[-1]: rewards.pattern(100 + i, (42, 24), True) for i, name in enumerate(FILES)
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return batch.device.__wrapped__(tmp_path, monkeypatch)


def config(root, opts):
    cfg = rewards.config(root)
    cfg.accounts[0].autopilot.daily = DailyPolicy(**opts)
    for name in FILES:
        dest = Path(cfg.accounts[0].maa_dir) / "resource/template" / (name + ".png")
        dest.parent.mkdir(parents=True, exist_ok=True)
        SAMPLES[dest.stem].save(dest)
    return cfg


def mark(page, name, x, y):
    page.image.paste(SAMPLES[name], (x, y))
    return page


def ap(n):
    return (f"{n}/135", 1190, 39)


def terminal(n, *labels):
    return battle.frame("终端", "主题曲", "资源收集", ap(n), *labels)


def recent(n, stage="1-7"):
    return terminal(n, (stage, 1140, 565))


def detail(n, *extra, stage="1-7", cost=6):
    return mark(
        battle.detail(ap(n), ("-" + str(cost), 1210, 688), ("×1", 995, 602), *extra, stage=stage),
        "StageSanityCost",
        1135,
        675,
    )


def course(n, stage="1-7", cost=6):
    return [battle.squad(stage), battle.settled(stage), detail(n - cost, stage=stage, cost=cost)]


def weekly(n, weekly):
    return terminal(n, ("剿灭作战", 1070, 225), ("合成玉", 1000, 130), (weekly, 1140, 130))


def delegation(n, active=True):
    page = battle.frame(ap(n), ("-25", 1210, 688), ("开始行动", 1140, 650), "剿灭作战")
    mark(page, "StageSanityCost", 1135, 675)
    return mark(page, "UsePrts-AnnihilationSuccess" if active else "UsePrts-Annihilation", 970, 562)


def bill(label="全权委托卡×1"):
    return mark(
        battle.frame((label, 635, 316), ("确认使用", 1130, 654)), "AnnihilationConfirm", 1100, 640
    )


def result(weekly):
    return mark(battle.frame("合成玉", (weekly, 580, 480)), "EndOfActionAnnihilation", 62, 84)


def medicine(*labels, expiry="1天", target=95, quantity=1, stock=3):
    page = battle.frame(
        "恢复理智",
        (str(quantity), 845, 263),
        (str(stock), 875, 309),
        (expiry, 875, 353),
        ("135", 486, 353),
        (str(target), 400, 430),
        *labels,
    )
    mark(page, "UseMedicine", 665, 80)
    mark(page, "MedicineReduceIcon", 900, 210)
    return mark(page, "MedicineConfirm", 1070, 560)


def menu():
    return battle.frame("首页", "终端")


def submit(client, plan=None):
    response = live.run(client, plan or live.preview(client), confirm_spend=True)
    assert response.status_code == 202, response.text
    return live.completed(client)


@pytest.mark.parametrize("continuous", [False, True])
def test_all_four_in_order_and_each_submission_counted(tmp_path, device, continuous):
    cfg = config(tmp_path, ALL | {"sanity_reserve": 15})
    device.frames = [
        live.home(),
        weekly(60, "1200/1600"),
        delegation(60, False),
        delegation(60),
        bill(),
        result("1600/1600"),
        delegation(35),
        menu(),
        live.home(),
        terminal(35),
        medicine(),
        terminal(95),
        menu(),
        live.home(),
        recent(95),
        detail(95),
        *course(95),
        menu(),
        live.home(),
        recent(89, "CE-6"),
        detail(89, stage="CE-6", cost=36),
        *course(89, "CE-6", 36),
        *course(53, "CE-6", 36),
        menu(),
        live.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        if continuous:
            p = batch.options(client, rounds=6)
            r = batch.execute(client, p, spend=True)
            assert r["batch"]["remaining"] == cfg.safety.max_actions_per_run - 5, r
        else:
            p = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
            assert p["executable_actions"] == 4, p
            assert all(a["uses_resources"] and not a["spends_currency"] for a in p["actions"])
            assert live.run(client, p).status_code == 403
            assert not device.taps
            r = submit(client)
        assert r["state"] == "completed", r["results"]
        assert [v["step"] for v in r["results"]] == list(sanity_policy.COMBAT)
        assert [v["verified_count"] for v in r["results"]] == [1, 1, 1, 2]
        assert len(device.taps) == len(device.frames) - 1
        info = client.get("/api/accounts/fixture/briefing").json()
        u = info["daily"]["usage"]["combat"]
        assert u["spent"] == 103 and u["restored"] == 60 and u["annihilation"] == 1
        assert info["review"]["receipts"][-1]["evidence"]["weekly"] == 1600
        assert info["review"]["receipts"][-2]["facts"]["minutes_left"] == 2880
        assert live.UID not in str(u)
    with live.client_for(tmp_path, cfg) as client:
        p = live.preview(client)
        assert p["executable_actions"] == 1 and "再委托 1 次" in str(p["actions"][0]["targets"])
        device.taps.clear()
        device.frames = [live.home(), weekly(17, "1600/1600"), menu(), live.home()]
        r = submit(client, p)
        assert r["results"][0]["outcome"] == "observed" and len(device.taps) == 3


@pytest.mark.parametrize(
    ("opts", "path", "stage"),
    [
        (
            FARM,
            [
                mark(terminal(14), "StageTheme", 267, 630),
                mark(battle.frame("主题曲"), "01@EnterEpisodeNew", 812, 210),
                battle.frame(("前往章节", 1135, 620)),
            ],
            "1-7",
        ),
        (
            CLEAR,
            [mark(terminal(14), "StageResource", 447, 621), battle.frame(("货物运送", 480, 220))],
            "CE-6",
        ),
    ],
)
def test_navigation_and_stop_at_reserve(tmp_path, device, opts, path, stage):
    cfg = config(tmp_path, opts | {"sanity_reserve": 8, "material_runs": 6})
    device.frames = [
        live.home(),
        *path,
        battle.frame((stage, 410, 350)),
        detail(14, stage=stage),
        *course(14, stage),
        menu(),
        live.home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "completed" and r["results"][0]["verified_count"] == 1, r["results"]
        assert len(device.taps) == len(device.frames) - 1


@pytest.mark.parametrize(
    ("page", "outcome"),
    [
        (detail(5), "observed"),
        (detail(50, stage="1-8"), "blocked"),
        (detail(50, cost=37), "blocked"),
        (detail(50, "连续代理×2"), "blocked"),
        (detail(50, "恢复理智"), "blocked"),
        (detail(50, "突袭条件"), "blocked"),
        (detail(50, ap(43)), "blocked"),
        (battle.detail(stage="1-7"), "blocked"),
    ],
)
def test_no_unapproved_start(tmp_path, device, page, outcome):
    device.frames = [live.home(), recent(50), page, menu(), live.home()]
    with live.client_for(tmp_path, config(tmp_path, FARM)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == outcome, r
        assert not r["pending"] and len(device.taps) == (4 if outcome == "observed" else 2)


@pytest.mark.parametrize(
    "page",
    [
        medicine(expiry="永久"),
        medicine(expiry="2天"),
        medicine(expiry="48小时"),
        medicine(expiry="已过期"),
        medicine(quantity=2),
        medicine(target=136),
        medicine(stock=0),
    ],
)
def test_unsuitable_pill_dismissed_only(tmp_path, device, page):
    device.frames = [live.home(), terminal(35), page, terminal(35), menu(), live.home()]
    with live.client_for(tmp_path, config(tmp_path, PILL)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == "observed", r
        assert device.taps[2] == (110, 360) and live.preview(client)["executable_actions"] == 1


@pytest.mark.parametrize(
    "page",
    [
        medicine("使用至纯源石"),
        medicine("消耗源石"),
        mark(medicine(), "UseStone", 630, 185),
        mark(medicine(), "MedicineReduceIcon", 1040, 205),
        battle.frame("恢复理智", "确认"),
    ],
)
def test_untrusted_recovery_never_tapped(tmp_path, device, page):
    device.frames = [live.home(), terminal(35), page]
    with live.client_for(tmp_path, config(tmp_path, PILL)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == "blocked" and len(device.taps) == 2
        assert not r["pending"]


@pytest.mark.parametrize(
    ("opts", "pages"),
    [
        (FARM, [recent(40), detail(40), battle.squad(), battle.settled("1-7", 2)]),
        (FARM, [recent(40), detail(40), battle.squad(), battle.settled("1-7"), detail(33)]),
        (FARM, [recent(40), detail(40), battle.squad(), battle.frame("代理指挥失误")]),
        (PILL, [terminal(35), medicine(), terminal(35)]),
        (
            WEEK,
            [weekly(45, "1000/1800"), delegation(45), bill(), result("1000/1800"), delegation(20)],
        ),
        (
            WEEK,
            [weekly(45, "1000/1800"), delegation(45), bill(), result("1200/1600"), delegation(20)],
        ),
    ],
)
def test_unverified_result_survives_restart_and_blocks_replay(tmp_path, device, opts, pages):
    cfg = config(tmp_path, opts)
    device.frames = [live.home(), *pages]
    with live.client_for(tmp_path, cfg) as client:
        r = submit(client)
        assert r["state"] == "pending" and len(r["pending"]) == 1, r
    with live.client_for(tmp_path, cfg) as client:
        assert live.preview(client)["executable_actions"] == 0
        body = {"id": r["pending"][0]["id"], "confirm": True, "applied": True}
        assert client.post(live.BASE + "resolve", json=body).status_code == 200
        assert live.preview(client)["executable_actions"] == int(opts == WEEK)
        assert len(device.taps) == len(pages)


def test_week_uses_server_day_and_owner_even_after_manual_review(tmp_path, monkeypatch):
    from datetime import datetime

    a = config(tmp_path, WEEK).accounts[0]
    db = Ledger(tmp_path / "data")
    monday = "2026-12-21"
    sunday = game_date(datetime.fromisoformat("2026-12-28T03:59:59+08:00"))
    reset = game_date(datetime.fromisoformat("2026-12-28T04:00:00+08:00"))
    day = monday
    monkeypatch.setattr(ledger, "game_date", lambda: day)

    def delegate(**overrides):
        facts = {
            "game_day": day,
            "before": 97,
            "cost": 25,
            "method": "delegate",
            "cards": 1,
            "quantity": 1,
            "weekly": 1230,
            "cap": 1600,
        } | overrides
        return db.claim(a, "annihilation", "每周剿灭", facts)

    for patch in [
        {"weekly": 1600},
        {"cost": 26},
        {"before": 24},
        {"cards": 2},
        {"quantity": True},
        {"method": "auto_deploy"},
        {"cap": 1651},
    ]:
        with pytest.raises(SafetyViolationError):
            delegate(**patch)
    db.close(delegate(), "manual_not_applied", {"review": True})
    db.close(delegate(), "manual_applied", {"review": True})
    day = sunday
    a.id = "renamed"
    state = db.daily_usage(a, day)["combat"]
    assert state["annihilation"] == 1 and state["spent"] == 0 and state["week"] == monday
    db.close(delegate(), "manual_applied", {"review": True})
    with pytest.raises(SafetyViolationError):
        delegate()
    day = reset
    assert db.daily_usage(a, day)["combat"]["annihilation"] == 0
    db.close(delegate(), "manual_applied", {"review": True})
    a.server = ServerRegion.BILIBILI
    assert db.daily_usage(a, day)["combat"]["annihilation"] == 0


def test_daily_limits_enforced_at_claim_not_taken_from_preview(tmp_path):
    a = config(tmp_path, ALL | {"sanity_reserve": 30, "expiry_hours": 12}).accounts[0]
    db = Ledger(tmp_path / "data")
    day = game_date()
    common = {"game_day": day, "before": 35, "quantity": 1}
    pill = common | {
        "method": "medicine",
        "stock": 3,
        "gain": 60,
        "minutes_left": 720,
        "capacity": 135,
    }
    farm = common | {"method": "auto_deploy", "before": 36, "cost": 6, "difficulty": "normal"}
    for patch in [
        {"minutes_left": 0},
        {"minutes_left": 721},
        {"quantity": 2},
        {"stock": 0},
        {"gain": 101},
        {"method": "stone"},
        {"currency": "stone"},
        {"before": True},
    ]:
        with pytest.raises(SafetyViolationError):
            db.claim(a, "expiring_medicine", "使用临期理智药", pill | patch)
    for patch in [
        {"cost": 7},
        {"quantity": 2},
        {"method": "copilot"},
        {"difficulty": "hard"},
        {"game_day": "2000-01-01"},
        {"cost": True},
    ]:
        with pytest.raises(SafetyViolationError):
            db.claim(a, "material_farm", "1-7", farm | patch)
    with pytest.raises(SafetyViolationError):
        db.claim(a, "material_farm", "1-8", farm)
    for step, target, f in [
        ("material_farm", "1-7", farm),
        ("expiring_medicine", "使用临期理智药", pill),
    ]:
        db.close(db.claim(a, step, target, f), "manual_applied", {"user": True})
        with pytest.raises(SafetyViolationError):
            db.claim(a, step, target, f)
    a.autopilot.daily.material_stage = "1-8"
    with pytest.raises(SafetyViolationError):
        db.claim(a, "material_farm", "1-8", farm)


def test_defaults_validation_preview_scope_and_templates(tmp_path, device):
    assert not any(getattr(DailyPolicy(), k) for k in sanity_policy.COMBAT)
    assert DailyPolicy(material_stage="pr-c-1").material_stage == "PR-C-1"
    for bad in [
        {"expiry_hours": 49},
        {"sanity_cost_limit": 0},
        {"annihilation_limit": 0},
        {"sanity_stage": "1-7,1-8"},
        {"material_stage": "AB-EX-3"},
        {"sanity_reserve": -1},
        {"material_runs": True},
        {"sanity_clear": 1},
        {"use_stone": True},
    ]:
        with pytest.raises(ValidationError):
            DailyPolicy(**bad)
    cfg = config(tmp_path, ALL | {"sanity_stage": ""})
    a = cfg.accounts[0]
    a.autopilot.reward_claims = ["mail"]
    a.autopilot.allow_event_clear = True
    with live.client_for(tmp_path, cfg) as client:
        plan = client.post(live.BASE + "dry-run?daily_account_id=fixture").json()["plan"]
        assert [r["step"] for r in plan["actions"]] == [*sanity_policy.COMBAT, "claim_mail"]
        assert "指定" in plan["actions"][3]["blocked_reason"]
        reward = client.post(live.BASE + "dry-run?reward_account_id=fixture").json()["plan"]
        assert [r["step"] for r in reward["actions"]] == ["claim_mail"]
        scan = batch.options(client, strategy="inspect")
        assert not any(r["step"] in sanity_policy.COMBAT for r in scan["actions"])
        plan = live.preview(client)
        path = Path(a.maa_dir) / "resource/template/Battle/Sanity/StageSanityCost.png"
        rewards.pattern(9, (43, 25)).save(path)
        assert live.run(client, plan, confirm_spend=True).status_code == 409
        assert not device.taps


@pytest.mark.parametrize(
    "pages",
    [
        [weekly(80, "? / 1800")],
        [weekly(80, "0/1800"), delegation(80), bill("全权委托卡×2")],
        [weekly(80, "0/1800"), delegation(80), bill("确认使用")],
        [weekly(80, "0/1800"), detail(80)],
    ],
)
def test_no_delegation_without_counter_card_and_mode(tmp_path, device, pages):
    device.frames = [live.home(), *pages]
    with live.client_for(tmp_path, config(tmp_path, WEEK)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == "blocked" and not r["pending"]
        assert len(device.taps) == len(pages)


def test_shared_budget_stops_mid_farm(tmp_path, device):
    cfg = config(tmp_path, FARM | {"material_runs": 5})
    cfg.safety.max_actions_per_run = 1
    device.frames = [live.home(), recent(60), detail(60), *course(60), menu(), live.home()]
    with live.client_for(tmp_path, cfg) as client:
        r = batch.execute(client, batch.options(client), spend=True)
        assert r["state"] == "completed" and r["batch"]["remaining"] == 0
        assert "再代理 4 次" in str(live.preview(client)["actions"][0]["targets"])


def test_multiplier_must_be_visible_even_when_no_multi_run_warning(tmp_path, device):
    page = detail(50)
    page.lines = [line for line in page.lines if line["text"] != "×1"]
    device.frames = [live.home(), recent(50), page]
    with live.client_for(tmp_path, config(tmp_path, FARM)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == "blocked" and len(device.taps) == 2
        assert not r["pending"]


@pytest.mark.parametrize(
    "team",
    [
        battle.squad(ap(2)),
        mark(battle.squad(("-10", 1210, 688)), "StageSanityCost", 1135, 675),
        battle.squad("1-8"),
    ],
)
def test_mismatched_locked_formation_is_never_submitted(tmp_path, device, team):
    device.frames = [live.home(), recent(50), detail(50), team]
    with live.client_for(tmp_path, config(tmp_path, FARM)) as client:
        r = submit(client)
        assert r["results"][0]["outcome"] == "blocked" and len(device.taps) == 3
        assert not r["pending"]


def test_weekly_tile_and_two_delegations_then_stop_at_weekly_limit(tmp_path, device):
    first = mark(
        terminal(82, ("合成玉", 1000, 130), ("200/1800", 1140, 130)), "StageAnnihilation", 905, 96
    )
    device.frames = [
        live.home(),
        first,
        delegation(82),
        bill(),
        result("500/1800"),
        delegation(57),
        bill(),
        result("800/1800"),
        delegation(32),
        menu(),
        live.home(),
    ]
    with live.client_for(tmp_path, config(tmp_path, WEEK)) as client:
        r = submit(client)
        assert r["state"] == "completed" and r["results"][0]["verified_count"] == 2, r["results"]
        assert live.preview(client)["actions"][0]["blocked_code"] == "already_claimed"
        assert len(device.taps) == len(device.frames) - 1

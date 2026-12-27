"""Synthetic template pixels, OCR boxes, game navigation and durable reward receipts."""

import random
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
from PIL import Image, ImageDraw, ImageOps

from core.automation import autopilot, ledger
from core.automation.safety import SafetyViolationError
from core.config import ServerRegion
from core.planners.monthly_card import game_date

STEPS = ["claim_mail", "claim_daily", "claim_weekly"]


def pattern(seed, size, button=False):
    randomizer = random.Random(seed)
    image = Image.new("RGB", size, (8, 154, 220) if button else (228, 228, 228))
    ink = "white" if button else "black"
    draw = ImageDraw.Draw(image)
    for _ in range(80):
        x = randomizer.randrange(size[0])
        y = randomizer.randrange(size[1])
        draw.rectangle((x, y, x + 4, y + 5), fill=ink)
    return image


IMAGES = {
    "Return": pattern(1, (56, 28)),
    "Mail": pattern(2, (49, 35)),
    "MailWithoutAward": pattern(3, (49, 35)),
    "DailyTask": pattern(4, (130, 42)),
    "WeeklyTask": pattern(5, (132, 42)),
    "ReceiveAward": pattern(6, (260, 62), True),
    "ReceiveMail": pattern(7, (220, 64), True),
}


@pytest.fixture
def device(tmp_path, monkeypatch):
    return batch.device.__wrapped__(tmp_path, monkeypatch)


def config(tmp_path, *claims):
    cfg = live.fixture_config(tmp_path, allow_event_clear=False, reward_claims=list(claims))
    # No MAA installation or executable. Only generated reference patches.
    root = tmp_path / "patterns"
    cfg.accounts[0].maa_dir = str(root)
    for name, sample in IMAGES.items():
        folder = (
            "ReturnButton" if name == "Return" else ("Award/Mail" if "Mail" in name else "Award")
        )
        dest = root / "resource/template" / folder / f"{name}.png"
        dest.parent.mkdir(exist_ok=True, parents=True)
        sample.save(dest)
    return cfg


def home(envelope="MailWithoutAward", uid=live.UID):
    page = battle.frame(f"UID:{uid}", "理智", ("任务", 920, 485), "仓库", "终端")
    if envelope:
        page.image.paste(IMAGES[envelope], (170, 22))
    return page


def task(tab="daily", *, ready=True, text="收集全部"):
    page = battle.frame(("日常任务", 645, 33), ("周常任务", 815, 33), (text, 1060, 132))
    page.image.paste(IMAGES["Return"], (44, 20))
    for key, name, x in [("daily", "DailyTask", 580), ("weekly", "WeeklyTask", 750)]:
        image = IMAGES[name]
        page.image.paste(ImageOps.invert(image) if key == tab else image, (x, 12))
    button = IMAGES["ReceiveAward"]
    page.image.paste(button if ready else button.convert("L"), (1000, 100))
    return page


def mail():
    page = battle.frame("邮件夹", ("收取所有邮件", 1140, 661))
    page.image.paste(IMAGES["Return"], (44, 20))
    page.image.paste(IMAGES["ReceiveMail"], (1030, 630))
    return page


def reward():
    return battle.frame(("获得物资", 640, 140))


def submit(client):
    plan = live.preview(client)
    assert live.run(client, plan).status_code == 202, plan
    return live.completed(client)


@pytest.mark.parametrize("continuous", [False, True])
def test_entire_reward_sequence_in_single_or_continuous_run(tmp_path, device, continuous):
    cfg = config(tmp_path, "weekly", "mail", "daily")
    device.frames = [
        home("Mail"),
        mail(),
        reward(),
        mail(),
        home(),
        task(),
        reward(),
        task(ready=False),
        home(),
        task(),
        task("weekly"),
        reward(),
        task("weekly", ready=False),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        if continuous:
            plan = batch.options(client)
            assert live.run(client, plan).status_code == 403
            result = batch.execute(client, plan)
            assert [d["step"] for d in result["batch"]["decisions"]] == STEPS
            assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run - 3
        else:
            result = submit(client)
        assert result["state"] == "completed", result
        assert [r["step"] for r in result["results"]] == STEPS
        assert all(r["verified_count"] == 1 for r in result["results"])
        assert not result["pending"]
        assert len(device.taps) == 13
        assert device.taps[1] == (1140, 662) and device.taps[9] == (816, 33)
        briefing = client.get("/api/accounts/fixture/briefing").json()
        assert set(briefing["rewards"]["receipts"]) == set(STEPS)
        assert live.UID not in str(briefing["rewards"])
        assert len(briefing["review"]["receipts"]) == 3
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert not plan["executable_actions"]
        assert all(a["blocked_code"] == "already_claimed" for a in plan["actions"])
        assert live.run(client, plan).status_code == 409
        assert len(device.taps) == 13


def test_empty_reward_is_an_observation_with_no_claim_or_budget_use(tmp_path, device):
    cfg = config(tmp_path, "mail", "daily", "weekly")
    device.frames = [home(), task(ready=False), home(), task("weekly", ready=False), home()]
    with live.client_for(tmp_path, cfg) as client:
        result = batch.execute(client, batch.options(client))
        assert result["state"] == "completed", result
        assert [r["outcome"] for r in result["results"]] == ["observed"] * 3
        assert result["batch"]["remaining"] == cfg.safety.max_actions_per_run
        assert len(device.taps) == 4
        assert live.preview(client)["executable_actions"] == 3
        assert not ledger.Ledger(Path(cfg.data_dir)).path.exists()


def test_preview_scope_is_rechecked_and_never_expands_to_other_accounts_or_actions(
    tmp_path, device
):
    cfg = config(tmp_path, "daily")
    a = cfg.accounts[0]
    a.autopilot.allow_event_clear = True
    other = a.model_copy(deep=True)
    other.id = "other"
    other.maa_dir = None
    other.autopilot.expected_uid = "98765432"
    other.emulator.adb_endpoint = "fixture-002"
    cfg.accounts.insert(0, other)
    device.frames = [home(), task(), reward(), task(ready=False), home()]
    url = live.BASE + "dry-run?reward_account_id="
    with live.client_for(tmp_path, cfg) as client:
        assert client.post(url).status_code == 409
        assert client.post(url + "unknown").status_code == 409
        assert client.post(url + "fixture", json={"rounds": 3}).status_code == 409
        assert len(live.preview(client)["actions"]) == 4
        plan = client.post(url + "fixture").json()["plan"]
        assert [(a["account_id"], a["step"]) for a in plan["actions"]] == [
            ("fixture", "claim_daily")
        ]
        assert plan["reward_account_id"] == "fixture"
        assert not device.taps
        assert live.run(client, plan).status_code == 202
        assert live.completed(client)["state"] == "completed"
        assert len(device.taps) == 4


@pytest.mark.parametrize("unsafe", ["uid", "dialog", "wrong_label", "multiple", "tab", "no_return"])
def test_no_submission_on_ambiguous_or_wrong_page(tmp_path, device, unsafe):
    cfg = config(tmp_path, "daily")
    page = task(text="购买" if unsafe == "wrong_label" else "收集全部")
    if unsafe == "dialog":
        page.lines += battle.frame("确认购买").lines
    elif unsafe == "multiple":
        page.lines += battle.frame(("收集全部", 1110, 136)).lines
    elif unsafe == "tab":
        page = task("weekly")
    elif unsafe == "no_return":
        page.image.paste("black", (0, 0, 180, 80))
    device.frames = [home(uid="99999999") if unsafe == "uid" else home(), page]
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "not_executed", result
        assert not result["pending"]
        assert len(device.taps) == (0 if unsafe == "uid" else 2 if unsafe == "tab" else 1)
        assert not ledger.Ledger(Path(cfg.data_dir)).path.exists()


@pytest.mark.parametrize(
    "case", ["no_popup", "still_blue", "obscured", "wrong_tab", "switched_uid", "stop"]
)
def test_uncertain_result_blocks_following_actions_and_replay(tmp_path, device, case):
    cfg = config(tmp_path, "daily", "weekly")
    after = task("weekly" if case == "wrong_tab" else "daily", ready=case == "still_blue")
    if case == "obscured":
        after.image.paste("black", (950, 100, 1280, 200))
    device.frames = [
        home(),
        task(),
        task(ready=False) if case == "no_popup" else reward(),
        after,
        home(uid="99999999") if case == "switched_uid" else home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        if case == "stop":

            def tap(x, y):
                device.taps.append((x, y))
                if len(device.taps) == 2:
                    device.stop_signal.trigger()

            device.tap_px = tap
        result = submit(client)
        assert result["state"] == "pending", result
        assert result["pending"][0]["step"] == "claim_daily"
        assert result["results"][1]["outcome"] == "skipped"
        count = len(device.taps)
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["executable_actions"]
        body = {"id": result["pending"][0]["id"], "confirm": True, "applied": True}
        assert client.post(live.BASE + "resolve", json=body).status_code == 200
        assert live.preview(client)["executable_actions"] == 1
        assert count == len(device.taps)


def test_mail_needs_envelope_button_and_cleared_marker(tmp_path, device):
    cfg = config(tmp_path, "mail")
    with live.client_for(tmp_path, cfg) as client:
        device.frames = [home(None)]
        assert submit(client)["state"] == "not_executed" and not device.taps
        device.frames = [home("Mail"), battle.frame(("收取所有邮件", 1140, 661))]
        assert submit(client)["state"] == "not_executed" and len(device.taps) == 1
        device.taps.clear()
        device.frames = [home("Mail"), mail(), reward(), mail(), home("Mail")]
        assert submit(client)["state"] == "pending"


def test_read_only_missing_templates_or_changed_templates_block_submission(tmp_path, device):
    cfg = config(tmp_path, "mail")
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        plan = live.preview(client)
        assert plan["actions"][0]["supported"] and not plan["executable_actions"]
        assert live.run(client, plan).status_code == 403
    cfg.safety.read_only_mode = False
    with live.client_for(tmp_path, cfg) as client:
        assert batch.options(client, strategy="inspect")["actions"] == []
        plan = live.preview(client)
        image = Path(cfg.accounts[0].maa_dir) / "resource/template/Award/Mail/Mail.png"
        pattern(88, (49, 35)).save(image)
        assert live.run(client, plan).status_code == 409
        image.write_bytes(b"bad")
        assert not live.preview(client)["executable_actions"]
        assert not device.taps


def test_reward_guard_uses_game_day_server_and_uid_even_after_profile_rename(tmp_path, monkeypatch):
    cfg = config(tmp_path, "daily")
    acc = cfg.accounts[0]
    db = ledger.Ledger(Path(cfg.data_dir))
    day = game_date()
    token = db.claim(acc, "claim_daily", "日常任务", {"game_day": day})
    db.close(token, "manual_not_applied", {"confirmed_by_user": True})
    assert not db.reward_receipts(acc, day)
    token = db.claim(acc, "claim_daily", "日常任务", {"game_day": day})
    db.close(token, "manual_applied", {"confirmed_by_user": True})
    acc.id = "renamed"
    with pytest.raises(SafetyViolationError):
        db.claim(acc, "claim_daily", "日常任务", {"game_day": day})
    assert db.reward_receipts(acc, day)["claim_daily"]["outcome"] == "manual_applied"
    other = acc.model_copy(deep=True)
    other.server = ServerRegion.BILIBILI
    assert not db.reward_receipts(other, day)
    other.server = acc.server
    other.autopilot.expected_uid = "76543210"
    assert not db.reward_receipts(other, day)
    monkeypatch.setattr(ledger, "game_date", lambda: "2099-01-01")
    with pytest.raises(SafetyViolationError):
        db.claim(acc, "claim_daily", "日常任务", {"game_day": day})
    assert db.claim(acc, "claim_daily", "日常任务", {"game_day": "2099-01-01"})


def test_shared_budget_and_next_preview_skip_previously_claimed_rewards(tmp_path, device):
    cfg = config(tmp_path, "daily", "weekly")
    cfg.safety.max_actions_per_run = 1
    device.frames = [
        home(),
        task(),
        reward(),
        task(ready=False),
        home(),
        task("weekly"),
        reward(),
        task("weekly", ready=False),
        home(),
    ]
    with live.client_for(tmp_path, cfg) as client:
        first = submit(client)
        assert [r["outcome"] for r in first["results"]] == ["verified", "skipped"]
        assert len(device.taps) == 4
        second = submit(client)
        assert second["state"] == "completed"
        assert [r["outcome"] for r in second["results"]] == ["already_claimed", "verified"]
        assert len(device.taps) == 8


@pytest.mark.parametrize("change", ["day", "config", "serial", "foreground"])
def test_lost_authorization_during_navigation_prevents_claim(tmp_path, device, monkeypatch, change):
    cfg = config(tmp_path, "daily")
    device.frames = [home(), task()]

    def navigate(x, y):
        device.taps.append((x, y))
        if change == "day":
            monkeypatch.setattr(autopilot, "game_date", lambda: "2099-01-01")
        elif change == "config":
            cfg.accounts[0].autopilot.reward_claims = []
            live.save_config(cfg, tmp_path / "config.json")
        elif change == "serial":
            device.serial = "other-serial"
        else:
            device.package = "other.game"

    device.tap_px = navigate
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "not_executed", result
        assert not result["pending"] and len(device.taps) == 1


def test_changed_tab_pixels_cancel_click_even_if_button_identical(tmp_path, device):
    cfg = config(tmp_path, "daily")
    device.frames = [home(), task()]
    original = device.capture_screen
    db = ledger.Ledger(Path(cfg.data_dir))
    other = task("weekly")
    device.capture_screen = lambda: other.image if db.pending() else original()
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "pending" and len(device.taps) == 1
        assert "识别内容已变化" in result["last_error"]


def test_batch_checks_rewards_after_battle_and_inspect_excludes_every_reward(tmp_path, device):
    cfg = config(tmp_path, "daily")
    cfg.accounts[0].autopilot.allow_event_clear = True
    device.frames = [*live.pages(), home(), task(), reward(), task(ready=False), home()]
    with live.client_for(tmp_path, cfg) as client:
        inspect = batch.options(client, strategy="inspect")
        assert [r["step"] for r in inspect["actions"]] == ["event_scan"]
        result = batch.execute(client, batch.options(client))
        assert [d["step"] for d in result["batch"]["decisions"]] == ["event_clear", "claim_daily"]
        assert result["state"] == "completed", result


def test_full_hd_scales_ocr_templates_and_tap_targets_together(tmp_path, device):
    cfg = config(tmp_path, "daily")
    cfg.accounts[0].emulator.expected_resolution = (1920, 1080)
    device.frames = [home(), task(), reward(), task(ready=False), home()]
    for frame in device.frames:
        frame.image = frame.image.resize((1920, 1080))
        for row in frame.lines:
            for key in ("x", "y", "w", "h"):
                row[key] = round(row[key] * 1.5)
    with live.client_for(tmp_path, cfg) as client:
        result = submit(client)
        assert result["state"] == "completed", result
        assert device.taps[1] == (1695, 196)

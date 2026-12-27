"""Free rewards through the real planner, synthetic game frames and the local journal."""

from datetime import timedelta
from pathlib import Path

import pytest
import test_battles as battle
import test_continuity as batch
import test_live_autopilot as live
import test_rewards as rw
import test_rotation as rot
from pydantic import ValidationError

from core.automation import continuity, rotation
from core.automation.ledger import Ledger
from core.automation.safety import SafetyViolationError
from core.config import AutopilotAccountPolicy, RewardEventPolicy
from core.planners.monthly_card import game_date

EVENT = {"name": "远航活动", "starts_at": "2020-01-01T16:00", "ends_at": "2099-01-01T04:00"}


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setattr(continuity.Batch, "_wait", lambda self: self.check())
    return rot.devices.__wrapped__(tmp_path, monkeypatch)[0]


def config(tmp_path, *claims):
    cfg = rw.config(tmp_path)
    cfg.rotation.resume_tasks = True
    cfg.rotation.times = ["09:00", "21:00"]
    p = cfg.accounts[0].autopilot
    p.reward_event = RewardEventPolicy(**EVENT)
    p.reward_claims = list(claims)
    p.rotate = True
    return cfg


def home(envelope="MailWithoutAward", uid=live.UID):
    f = rw.home(envelope, uid)
    f.lines += battle.frame(("签到", 244, 255)).lines
    return f


def page(*lines):
    f = battle.frame(*lines)
    f.image.paste(rw.IMAGES["Return"], (44, 20))
    return f


def calendar(done=False):
    status = [("今日已签到", 600, 324)] if done else [("今日可签到", 600, 322), ("签到", 644, 600)]
    return page(("每日签到", 600, 42), *status)


def terminal():
    return page("常态事务", ("《远航活动》活动已开放", 780, 407))


def hub():
    return page(("远航活动", 720, 55), ("活动任务", 1000, 470))


def missions(done=False):
    row1, row2 = (472, 340) if done else (340, 472)
    return page(
        ("活动任务", 640, 44),
        *((("一键领取", 1085, 163),) if not done else ()),
        ("通关AB-1", 504, row1), ("已领取" if done else "1/1", 900, row1),
        ("累计通关活动关卡5次", 500, row2), ("已领取" if done else "5/5", 900, row2),
        ("通关AB-EX-1", 480, 600), ("0/1", 900, 600),
        ("远航活动", 250, 42),
    )


def event_frames():
    return [
        home(), terminal(), hub(), missions(), rw.reward(), missions(True), hub(), terminal(), home()
    ]


@pytest.mark.parametrize("mode", ["now", "batch", "reward", "daily", "all"])
def test_five_pages_with_shared_receipts_and_no_spending(tmp_path, device, mode):
    cfg = config(tmp_path, "weekly", "daily", "event", "signin", "mail")
    device.frames = [
        home(), calendar(), rw.reward(), calendar(True), home("Mail"),
        rw.mail(), rw.reward(), rw.mail(), home(),
        rw.task(), rw.reward(), rw.task(ready=False), home(),
        rw.task(), rw.task("weekly"), rw.reward(), rw.task("weekly", ready=False),
        *event_frames(),
    ]
    steps = ["claim_signin", *rw.STEPS, "claim_event"]
    with live.client_for(tmp_path, cfg) as client:
        if mode == "now":
            result = rot.submit(client)
        elif mode == "batch":
            result = batch.execute(client, batch.options(client, rounds=6))
        else:
            url = live.BASE + "dry-run" + (f"?{mode}_account_id=fixture" if mode != "all" else "")
            plan = client.post(url).json()["plan"]
            assert all(not a["spends_currency"] for a in plan["actions"])
            assert live.run(client, plan).status_code == 202
            result = live.completed(client)
        assert result["state"] == "completed", result["results"]
        assert [a["step"] for a in result["results"]] == steps
        assert [a["verified_count"] for a in result["results"]] == [1] * 5
        assert device.taps.count((1085, 163)) == 1
        assert device.taps.count((644, 600)) == 1
        status = client.get("/api/accounts/fixture/briefing").json()["rewards"]
        assert status["event"] == EVENT and set(status["receipts"]) == set(steps)
        assert live.UID not in str(status)
        assert not rot.preview(client)["executable_actions"]
        assert not live.preview(client)["executable_actions"]


@pytest.mark.parametrize("issue", ["price", "yesterday", "duplicate", "other", "repair", "ambiguous"])
def test_calendar_needs_unambiguous_free_today(tmp_path, device, issue):
    cfg = config(tmp_path, "signin")
    f = calendar()
    if issue == "price":
        f.lines += battle.frame("消耗10").lines
    if issue == "yesterday":
        f.lines[1]["text"] = "昨日奖励"
    if issue == "other":
        f.lines[0]["text"] = "今日配给"
    if issue == "repair":
        f.lines += battle.frame("补签").lines
    if issue == "duplicate":
        f.lines += battle.frame(("点击签到", 430, 488)).lines
    if issue == "ambiguous":
        f.lines += battle.frame("今日已签到").lines
    device.frames = [home(), f]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed" and not result["pending"]
        assert device.taps == [(244, 255)]


def test_login_dismisses_calendar_then_binds_uid_before_signing(tmp_path, device):
    cfg = config(tmp_path, "signin")
    cfg.accounts[0].autopilot.auto_login = True
    f = calendar()
    f.lines += battle.frame(("关闭", 1150, 62)).lines
    device.frames = [f, home(), f, rw.reward(), calendar(True), home()]
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["state"] == "completed"
        assert device.taps[:3] == [(1150, 62), (244, 255), (644, 600)]


def test_already_signed_and_all_tasks_collected_are_observations(tmp_path, device):
    cfg = config(tmp_path, "event", "signin")
    device.frames = [
        home(), calendar(True), home(), terminal(), hub(), missions(True), hub(), terminal(), home()
    ]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert [a["outcome"] for a in result["results"]] == ["observed"] * 2
        assert rot.preview(client)["executable_actions"] == 2
        assert not Ledger(Path(cfg.data_dir)).reward_receipts(cfg.accounts[0], game_date())


@pytest.mark.parametrize("issue", ["hub", "button", "title", "progress", "foreign", "paid", "partial", "mismatch"])
def test_no_event_claim_without_exact_route_complete_rows_and_unique_button(tmp_path, device, issue):
    cfg = config(tmp_path, "event")
    device.frames = event_frames()
    f = device.frames[3]
    if issue == "hub":
        device.frames[2].lines[0]["text"] = "另一个活动"
    if issue == "button":
        f.lines += battle.frame(("一键领取", 1024, 214)).lines
    if issue == "title":
        f.lines[0]["text"] = "每日任务"
    if issue == "mismatch":
        f.lines[-1]["text"] = "另一活动"
    if issue == "progress":
        f.lines[3]["text"] = "2/2"
    if issue == "foreign":
        f.lines[2]["text"] = "购买指定商品"
    if issue == "paid":
        f.lines += battle.frame("消耗合成玉").lines
    if issue == "partial":
        f.lines[3]["text"] = "0/1"
        f.lines[5]["text"] = "3/5"
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed" and not result["pending"]
        assert (1085, 163) not in device.taps


@pytest.mark.parametrize("issue", ["uid", "wrong_task", "not_signed", "popup", "network", "still_ready"])
def test_unproven_results_block_replay_and_resume(tmp_path, device, issue):
    signin = issue == "not_signed"
    cfg = config(tmp_path, "signin" if signin else "event")
    device.frames = [home(), calendar(), rw.reward(), calendar()] if signin else event_frames()
    if issue == "uid":
        device.frames[-1] = home(uid="99999999")
    if issue == "wrong_task":
        device.frames[5].lines[1]["text"] = "通关AB-3"
    if issue == "popup":
        device.frames[4] = battle.frame("是否领取")
    if issue == "network":
        cfg.rotation.reconnect = True
        device.frames[4] = battle.frame("网络连接中断", ("重试", 800, 552))
    if issue == "still_ready":
        device.frames[5] = missions()
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "pending", result
        assert result["pending"][0]["step"] == ("claim_signin" if signin else "claim_event")
        assert (800, 552) not in device.taps
        count = len(device.taps)
    with live.client_for(tmp_path, cfg) as client:
        assert not live.preview(client)["executable_actions"]
        assert client.post(live.BASE + "dry-run?rotation=resume").status_code == 409
        assert len(device.taps) == count


@pytest.mark.parametrize("after", [False, True])
def test_mail_counters_conflicting_with_envelope_are_never_success(tmp_path, device, after):
    cfg = config(tmp_path, "mail")
    device.frames = [home("Mail"), rw.mail(), rw.reward(), rw.mail(), home()]
    bad = device.frames[3 if after else 1]
    bad.lines[0]["text"] = "邮件夹 2/100 未读邮件1 待收取" + ("1" if after else "0")
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == ("pending" if after else "not_executed")
        assert len(device.taps) == (3 if after else 1)


@pytest.mark.parametrize("change", [
    {"name": "  "}, {"starts_at": ""}, {"ends_at": "2019-01-01T04:00"},
    {"ends_at": "2028-02-30T00:00"}, {"ends_at": "2099-01-01T04:00Z"},
])
def test_calendar_is_mandatory_only_when_enabled(change):
    assert not AutopilotAccountPolicy().reward_claims
    with pytest.raises(ValidationError):
        AutopilotAccountPolicy(reward_claims=["event"], reward_event=EVENT | change)


def test_timed_only_at_eligible_slot_and_after_recheck(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, "event", "signin")
    current = rot.NOW
    monkeypatch.setattr(rotation, "utc_now", lambda: current)
    event = cfg.accounts[0].autopilot.reward_event
    event.starts_at = "2026-12-28T09:00"
    event.ends_at = "2026-12-28T21:00"
    device.frames = [home(), calendar(), rw.reward(), calendar(True), *event_frames()]
    with live.client_for(tmp_path, cfg) as client:
        assert rot.preview(client)["executable_actions"] == 1
        timed = rot.preview(client, "timed")
        assert timed["actions"][1]["reward_slots"] == timed["rotation"]["slots"][:1]
        timer, grant, at = rot.arm(client)
        current = at
        timer.tick(grant)
        assert live.completed(client)["state"] == "completed"
        assert device.taps.count((1085, 163)) == 1
        current += timedelta(hours=12)
        later = rot.preview(client)
        assert "不在指定活动" in later["actions"][1]["blocked_reason"]
        timer.tick(grant)
        assert not timer.status()["armed"]
        assert device.taps.count((1085, 163)) == 1


def test_expiry_during_navigation_and_checkpoint_excludes_expired_event(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, "event")
    cfg.accounts[0].autopilot.reward_event.ends_at = "2026-12-28T00:00"
    device.frames = event_frames()
    monkeypatch.setattr(rotation, "utc_now", lambda: rot.NOW + timedelta(minutes=2 if len(device.taps) >= 3 else 0))
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed" and not result["pending"]
        assert len(device.taps) == 3
        assert client.post(live.BASE + "dry-run?rotation=resume").status_code == 409


def test_event_receipts_follow_role_and_event_but_not_account_alias(tmp_path, device):
    cfg = config(tmp_path, "event")
    account = cfg.accounts[0]
    device.frames = event_frames()
    with live.client_for(tmp_path, cfg) as client:
        assert rot.submit(client)["state"] == "completed"
    db = Ledger(Path(cfg.data_dir))
    account.id = "renamed"
    assert "claim_event" in db.reward_receipts(account, game_date())
    with pytest.raises(SafetyViolationError):
        db.claim(account, "claim_event", "活动任务", {"event": EVENT["name"], "game_day": game_date()})
    account.autopilot.reward_event.name = "另一活动"
    assert not db.reward_receipts(account, game_date())
    account.autopilot.reward_event.name = EVENT["name"]
    account.autopilot.expected_uid = "87654321"
    assert not db.reward_receipts(account, game_date())


def test_read_only_and_inspection_never_enter_pages(tmp_path, device):
    cfg = config(tmp_path, "event", "signin")
    cfg.safety.read_only_mode = True
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client)
        assert not plan["executable_actions"] and len(plan["actions"]) == 2
        assert live.run(client, plan, confirm_rotation=True).status_code == 403
        assert not batch.options(client, strategy="inspect")["actions"]
        assert not device.taps


def test_resume_after_verified_signin_only_reopens_interrupted_missions(tmp_path, device):
    cfg = config(tmp_path, "event", "signin")
    device.frames = [home(), calendar(), rw.reward(), calendar(True), home(), page("常态事务")]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "partial"
        assert result["checkpoint"]["remaining"] == 1
        assert result["checkpoint"]["budget"] == cfg.safety.max_actions_per_run - 1
    device.frames = device.frames[:-1] + event_frames()
    with live.client_for(tmp_path, cfg) as client:
        plan = rot.preview(client, "resume")
        assert [r["step"] for r in plan["actions"]] == ["claim_event"]
        result = rot.submit(client, plan)
        assert result["state"] == "completed" and result["checkpoint"] is None
        assert device.taps.count((644, 600)) == device.taps.count((1085, 163)) == 1


@pytest.mark.parametrize("complete", [True, False])
def test_generic_task_header_needs_matching_event_and_stage_list(tmp_path, device, complete):
    cfg = config(tmp_path, "event")
    p = cfg.accounts[0].autopilot
    p.event_name = EVENT["name"]
    if complete:
        p.event_stages.append("AB-EX-1")
    device.frames = event_frames()
    for i in (3, 5):
        device.frames[i].lines.pop()
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == ("completed" if complete else "not_executed")
        assert device.taps.count((1085, 163)) == int(complete)


def test_activity_cannot_expand_to_a_different_timed_slot(tmp_path, device, monkeypatch):
    cfg = config(tmp_path, "event")
    current = rot.NOW
    monkeypatch.setattr(rotation, "utc_now", lambda: current)
    cfg.accounts[0].autopilot.reward_event.starts_at = "2026-12-28T20:00"
    with live.client_for(tmp_path, cfg) as client:
        timed = rot.preview(client, "timed")
        slot = timed["rotation"]["slots"][0]
        assert timed["actions"][0]["reward_slots"] == timed["rotation"]["slots"][1:]
        current += timedelta(hours=21)
        with pytest.raises(RuntimeError):
            rotation.check_due(timed, rot.preview(client), slot)
        assert not device.taps


def test_recheck_daily_button_must_be_definitively_disabled(tmp_path, device):
    cfg = config(tmp_path, "daily")
    f = rw.task(ready=False)
    f.image.paste("black", (950, 100, 1280, 200))
    device.frames = [home(), f]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed" and not result["pending"]
        assert len(device.taps) == 1


@pytest.mark.parametrize("issue", ["duplicate", "payment", "wrong_uid", "no_authorization"])
def test_never_claim_or_bypass_identity_during_login(tmp_path, device, issue):
    cfg = config(tmp_path, "mail" if issue == "no_authorization" else "signin")
    cfg.accounts[0].autopilot.auto_login = True
    f = calendar()
    f.lines += battle.frame(("关闭", 1150, 62)).lines
    if issue == "duplicate":
        f.lines += battle.frame(("×", 1130, 73)).lines
    if issue == "payment":
        f.lines += battle.frame("补签").lines
    if issue == "wrong_uid":
        f.lines += battle.frame("UID:99999999").lines
    device.frames = [f]
    with live.client_for(tmp_path, cfg) as client:
        result = rot.submit(client)
        assert result["state"] == "not_executed"
        assert not device.taps and not result["pending"]

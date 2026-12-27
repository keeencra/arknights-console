"""Free reward scopes. A shop or combat calendar never grants mission claims."""

from datetime import datetime

from core.automation.ledger import REWARD_TARGETS, game_label
from core.config import AutopilotAccountPolicy, RewardEventPolicy
from core.planners.monthly_card import BEIJING_TZ


def active(event: RewardEventPolicy, at: datetime) -> bool:
    minute = at.astimezone(BEIJING_TZ).isoformat(timespec="minutes")[:16]
    return event.configured() and event.starts_at <= minute < event.ends_at


def preview(policy: AutopilotAccountPolicy, row: dict, now: datetime, slots: list[str] | None) -> str | None:
    step = row["step"]
    row["targets"] = [REWARD_TARGETS[step], "本游戏日最多提交一次"]
    if step == "claim_event":
        event = policy.reward_event
        if not event.configured():
            raise ValueError("请指定活动全名和领奖起止时间。")
        row["reward_event"] = event.model_dump()
        row["targets"] = [event.name, "仅一键领取已完成任务", "本活动每个游戏日一次"]
        if slots is not None:
            row["reward_slots"] = [s for s in slots if active(event, datetime.fromisoformat(s))]
            if not row["reward_slots"]:
                return "本次定时计划没有落在活动领奖期内的时点。"
        elif not active(event, now):
            return "不在指定活动的领奖期内，跳过。"
    elif step == "claim_signin":
        row["targets"][0] = "游戏内当日免费签到，不补签"
    elif step == "claim_mail":
        row["targets"][0] = "收取全部可领附件，不删除邮件"
    return None


def matches(review: dict, row: dict, slot: str) -> bool:
    return row["step"] != "claim_event" or (
        bool(row.get("reward_event"))
        and row["reward_event"] == review.get("reward_event")
        and slot in review.get("reward_slots", [])
    )


def authorized(policy: AutopilotAccountPolicy, step: str, facts: dict) -> bool:
    if step == "claim_signin":
        return facts.get("today") is True and facts.get("free") is True
    if step == "claim_event":
        tasks = facts.get("tasks")
        return (
            policy.reward_event.configured()
            and facts.get("event") == game_label(policy.reward_event.name)
            and facts.get("window") == policy.reward_event.model_dump()
            and isinstance(tasks, list)
            and bool(tasks)
            and all(isinstance(t, str) and t for t in tasks)
            and len(tasks) == len(set(tasks))
        )
    return True


def settled(step: str, facts: dict, evidence: dict) -> bool:
    if step == "claim_signin":
        return evidence.get("signed_today") is True
    if step == "claim_event":
        return (
            evidence.get("event") == facts["event"]
            and evidence.get("claimed_tasks") == facts["tasks"]
        )
    return True

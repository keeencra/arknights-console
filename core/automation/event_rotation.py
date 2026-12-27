"""Per-account campaign routing for daily rotations. No writes to the normal stage plan."""

from __future__ import annotations

from datetime import datetime

from core.automation import sanity_policy
from core.automation.ledger import Ledger
from core.config import AccountConfig
from core.planners.monthly_card import BEIJING_TZ

BATTLES = {"event_clear", "event_farm"}
SHOP = "activity_shop_redeem"
STEPS = BATTLES | {SHOP}
ROUTED = STEPS | sanity_policy.STAGES.keys()


def battles_enabled(p):
    return p.allow_event_clear and p.event_clear_mode != "off"


def shop_enabled(p):
    return p.allow_activity_shop and p.activity_shop_mode != "off"


def selected(p):
    return p.event_rotation.enabled and (battles_enabled(p) or shop_enabled(p))


def actions(account: AccountConfig, regular: list[dict]) -> list[dict]:
    p = account.autopilot
    events = []
    for row in regular:
        if row["step"] == "event_clear":
            row["uses_resources"] = True
            events.append(row)
            if p.event_rotation.farm_runs:
                events.append(
                    {
                        **row,
                        "step": "event_farm",
                        "summary": "活动关卡刷材料 · 单次代理，逐场核实三星",
                        "risk": "high",
                    }
                )
        elif row["step"] == SHOP:
            row["summary"] = f"活动商店兑换 · {p.event_name}"
            events.append(row)
    return events


def beijing(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BEIJING_TZ)


def window(p) -> dict:
    schedule = p.event_rotation
    return {
        "name": p.event_name,
        "start": beijing(schedule.starts_at).isoformat(),
        "end": beijing(schedule.stages_end).isoformat(),
        "shop_end": beijing(schedule.shop_end).isoformat(),
    }


def eligible(p, step: str, at: datetime, sold_out: bool) -> bool:
    schedule = p.event_rotation
    started = at >= beijing(schedule.starts_at)
    if step == SHOP:
        return shop_enabled(p) and started and at < beijing(schedule.shop_end) and not sold_out
    event = (
        battles_enabled(p)
        and started
        and at < beijing(schedule.stages_end)
        and not (sold_out and p.post_shop_clear_action == "restore_normal")
    )
    return event if step in BATTLES else not event


def route(
    account: AccountConfig, row: dict, ledger: Ledger, now: datetime, slots: list[str] | None
) -> str | None:
    """Bind each timed branch to its reviewed slots. Inactive branches need no templates."""
    p = account.autopilot
    step = row["step"]
    schedule = p.event_rotation
    usage = ledger.event_usage(account)
    sold = usage["sold_out"]
    row["event_window"] = window(p)
    row["sold_out"] = sold
    timed = slots is not None
    if timed:
        # A later confirmed sellout can move an active slot back to the original plan.
        can_restore = (
            step in sanity_policy.STAGES
            and shop_enabled(p)
            and p.post_shop_clear_action == "restore_normal"
        )
        row["event_slots"] = [
            slot for slot in slots if eligible(p, step, datetime.fromisoformat(slot), sold)
        ]
        if can_restore:
            row["restore_slots"] = [slot for slot in slots if slot not in row["event_slots"]]
        active = bool(row["event_slots"] or row.get("restore_slots"))
    else:
        active = eligible(p, step, now, sold)
    if not active:
        if step in sanity_policy.STAGES:
            return "活动作战期间暂停常规刷图，关卡关闭后自动恢复原计划。"
        if sold and (step == SHOP or p.post_shop_clear_action == "restore_normal"):
            return "本期已核实全店售罄，跳过。"
        return "不在授权的活动商店兑换期。" if step == SHOP else "不在授权的活动作战期。"
    if step in sanity_policy.STAGES:
        row["summary"] += " · 常规计划（活动作战期外或按设置提前恢复）"
        return None
    if not p.event_name.strip():
        raise ValueError("日常活动需要绑定准确的活动名称。")
    if step == SHOP:
        left = p.max_event_spend - (0 if timed else usage["spent"])
        if p.max_event_spend and left <= 0:
            return "本游戏日活动币额度已用尽。"
        row["event_budget"] = left
        return None
    if not p.event_stages or not p.event_clear_tiers:
        raise ValueError("请指定本期活动关卡清单和分区。")
    if not any(
        ("ex" if "-EX-" in stage else "s" if "-S-" in stage else "normal") in p.event_clear_tiers
        for stage in p.event_stages
    ):
        raise ValueError("活动关卡清单与允许推图的分区不符。")
    if p.event_clear_mode == "daily_cap" and p.max_auto_stages_per_day == 0:
        raise ValueError("活动作战每日上限为零，请调整或关闭推图。")
    if step == "event_clear":
        row["targets"] = ledger.stages(account, start=beijing(schedule.starts_at), future=timed)
        if not row["targets"]:
            return "本期指定关卡已推完或已到今日活动作战上限。"
    else:
        if schedule.farm_stage not in p.event_stages or "normal" not in p.event_clear_tiers:
            raise ValueError("活动刷材料仅限允许推图清单中的普通区关卡。")
        left = schedule.farm_runs - (0 if timed else usage["runs"])
        if left <= 0:
            return "今日活动刷材料已达场次上限。"
        if not timed:
            start = beijing(schedule.starts_at)
            if schedule.farm_stage not in ledger.farmable(
                account, start
            ) and schedule.farm_stage not in ledger.stages(account, start=start):
                return "暂无本期三星凭据，或今日活动作战已达上限。"
        row.update(targets=[schedule.farm_stage], farm_runs=left, method="proxy")
        row["summary"] += f" · {p.event_name} · 本游戏日最多再刷 {left} 场"
    row["summary"] += f" · 每场≤{p.daily.sanity_cost_limit} 理智，保留 {p.daily.sanity_reserve}"
    return None


def matches(review: dict, row: dict, slot: str) -> bool:
    if row.get("event_window") != review.get("event_window"):
        return False
    if row.get("event_window") and slot not in review.get("event_slots", []):
        return bool(
            row["step"] in sanity_policy.STAGES
            and row.get("sold_out")
            and slot in review.get("restore_slots", [])
        )
    if row["step"] not in STEPS:
        return True
    return bool(
        row.get("event_window")
        and row.get("method") == review.get("method")
        and row.get("farm_runs", 0) <= review.get("farm_runs", 0)
        and row.get("event_budget", 0) <= review.get("event_budget", 0)
        and set(row["targets"]).issubset(review["targets"])
        and all(
            review.get("job_hashes", {}).get(k) == v for k, v in row.get("job_hashes", {}).items()
        )
    )

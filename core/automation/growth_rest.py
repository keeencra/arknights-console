"""Describe the next inventory check. Never sleep with the device held."""

from datetime import datetime, timedelta

from core.automation import rotation
from core.planners.monthly_card import BEIJING_TZ


def next_reset(now):
    local = now.astimezone(BEIJING_TZ)
    reset = local.replace(hour=4, minute=0, second=0, microsecond=0)
    return reset if local < reset else reset + timedelta(days=1)


def _schedule(s, due, reason):
    s.growth_wait = {"next_at": due.astimezone(BEIJING_TZ).isoformat(), "reason": reason}
    return reason + "。"


def reset(s, reason, deferred=()):
    message = _schedule(s, next_reset(rotation.utc_now()), reason + "，等北京时间 04:00 重算")
    return opening(s, deferred, message)


def opening(s, rows, fallback):
    """Prefer an earlier relevant opening to an existing recovery or reset wake."""
    if not rows:
        return fallback
    due = min(datetime.fromisoformat(r["next_at"]) for r in rows)
    other = s.growth_wait and s.growth_wait["next_at"]
    message = fallback
    if not other or due < datetime.fromisoformat(other):
        names = "、".join(r["family"] for r in rows if datetime.fromisoformat(r["next_at"]) == due)
        reason = "暂未开放" if not any(r.get("activity") for r in rows) else "暂不可用"
        message = _schedule(s, due, f"{names} {reason}，等北京时间 {due:%m-%d %H:%M} 复核实际缺口")
        s.growth_wait["opening"] = True
    p = s.account.autopilot.daily
    if p.growth_auto_open and not p.growth_open_from and any(not r.get("activity") for r in rows):
        weekly = [r["stages"][0] for r in rows if not r.get("activity")]
        # Watch only verified deficits. One representative per family suffices.
        for row in rows:
            if row.get("activity") and (
                not other or datetime.fromisoformat(row["next_at"]) < datetime.fromisoformat(other)
            ):
                other = row["next_at"]
        s.growth_wait["watch"] = {"stages": weekly, "other": other}
    return message


def recovery(s, before, capacity, cost, *, source=None, stage=None, origin=None):
    p = s.account.autopilot.daily
    target = cost + p.sanity_reserve
    s.growth_dose = None
    if target > capacity:
        s.growth_wait = None
        s.growth_block = f"单场费用与保留额合计 {target}，超过自然恢复上限 {capacity}，请调整设置。"
        return
    if before < target:
        # The earliest natural wake may fund a cheaper route. A dose, however,
        # must refer to the stage whose cost was actually observed on screen.
        observed_cost = origin["cost"] if source in ("red", "event") and stage else cost
        if (source and p.growth_sanity and p.expiring_medicine and s.growth_binding
                and before < observed_cost + p.sanity_reserve <= capacity):
            s.growth_dose = {
                "source": source, "stage": stage, "cost": observed_cost, "reserve": p.sanity_reserve,
                "minimum": cost,
                "observed": before, "capacity": capacity, "origin": origin,
            }
        minutes = (target - before) * 6
        due = rotation.utc_now() + timedelta(minutes=minutes)
        # Re-reading the terminal after an empty medicine panel must not
        # postpone a shorter opening window for another missing item.
        watch = s.growth_wait and s.growth_wait.get("watch")
        if s.growth_wait and s.growth_wait.get("opening") and datetime.fromisoformat(s.growth_wait["next_at"]) <= due:
            if watch:
                watch["other"] = due.isoformat()
            return
        _schedule(s, due,
                  f"当前 {before} 理智，含保留额需 {target}，预计 {minutes} 分钟后复核")
        if watch:
            s.growth_wait["watch"] = dict(watch, other=due.isoformat())

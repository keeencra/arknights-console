"""Derive activity candidates afresh for each inventory scan and again at claim time."""

import re
from datetime import datetime, timedelta

from core.automation import activity_cache
from core.automation.safety import SafetyViolationError

MARGIN = timedelta(minutes=10)


def authorized_items(policy, names):
    """Reuse the independent shop's deny list and optional exact-name filters."""
    from core.automation import purchases

    grants = policy.model_copy(update={
        "activity_shop_mode": "custom",
        "activity_shop_items": list(set(purchases._EVENT.values())),
    })
    return sorted(name for name in names if name in activity_cache.GOODS and name not in policy.daily.growth_red_items
                  and purchases._allowed_event(grants, name, False))


def stage_id(p, stage, cid):
    return bool(p.growth_activity and isinstance(cid, str) and re.fullmatch(r"[0-9]{1,12}", cid)
                and isinstance(stage, str) and re.fullmatch(r"[A-Z][A-Z0-9]{0,7}-[1-9][0-9]{0,2}", stage)
                and stage.partition("-")[0] not in {"AP", "CE", "CA", "LS", "SK", "PR", "EX", "S", "ST", "TR"})


def _open_stages(p, event, now):
    if event["battle_open"]:
        for stage in event["stages"]:
            if (stage_id(p, stage["stage"], event["id"]) and stage["cost"] <= p.sanity_cost_limit
                    and datetime.fromisoformat(stage["start"]) <= now
                    and now + MARGIN < datetime.fromisoformat(stage["end"])):
                yield stage


def check_stage(s, choice):
    from core.automation import rotation

    now = rotation.utc_now()
    p = s.account.autopilot.daily
    if p.growth_activity:
        for event in s.ledger.activity_notice(now)["events"]:
            if event["id"] != choice["activity_id"] or event["name"] != choice["event"]:
                continue
            for row in _open_stages(p, event, now):
                if (row["stage"] == choice["stage"] and row["cost"] == choice["cost"]
                        and choice["drops"] and set(choice["drops"]) <= set(row["drops"])):
                    return row["zone"]
    raise SafetyViolationError("限时关卡已临近关闭或来源变化，请重新核对缺口。")


def candidates(p, supply, notice, now, observed, spent):
    choices, offers = [], {}
    limit = min(p.growth_event_price, p.growth_event_limit - spent)
    for event in notice["events"]:
        cid = event["id"]
        coin = []
        for row in _open_stages(p, event, now):
            drops = [n for n in row["drops"] if n in supply["item_ids"]]
            if drops:
                choices.append({"stage": row["stage"], "cost": row["cost"], "drops": drops,
                                "event": event["name"], "activity_id": cid})
                if p.growth_penguin and row.get("stage_id") and row["stage_id"].endswith("_rep") == event["rerun"]:
                    choices[-1].update(stage_id=row["stage_id"], gain=row["gain"])
            if row["gain"] and p.growth_event_runs:
                coin.append({k: row[k] for k in ("stage", "cost", "gain", "zone")})
        if not event["shop_open"] or now + timedelta(minutes=1) >= datetime.fromisoformat(event["shop_end"]):
            continue
        for offer in event["offers"]:
            name = offer["name"]
            if (name not in supply.get("activity_items", ()) or offer["price"] > limit
                    or f"event:{cid}:{name}" in observed or f"funds:{cid}:{name}" in observed):
                continue
            # Earliest closing shop first. Never combine currencies of two events.
            offers.setdefault(name, {
                "event": event["name"], "shop": event["shop"],
                "activity": dict(offer, id=cid, currency=event["currency"], shop_end=event["shop_end"],
                                 stages=coin),
            })
    return choices, offers


def next_openings(p, supply, report, now, observed, spent):
    """Wake only for a known unmet need, never for an announcement by itself."""
    from core.automation import growth_resources, growth_rest

    if "growth_ranks" not in report:
        return
    plan = report["training"]
    gaps = plan["farm_gaps"] | plan["manual_gaps"]
    next_day = growth_rest.next_reset(now)
    for event in report["activity"]["events"]:
        times = []
        for stage in event["stages"]:
            start = datetime.fromisoformat(stage["start"])
            if (now < start and start + MARGIN < datetime.fromisoformat(stage["end"])
                    and stage["cost"] <= p.sanity_cost_limit and any(gaps.get(n) for n in stage["drops"])):
                times.append(start)
        for offer in event["offers"]:
            name, price = offer["name"], offer["price"]
            gap = gaps.get(name, 0)
            if name in supply["record_xp"]:
                gap = gaps.get(growth_resources.EXP, 0) // supply["record_xp"][name]
            if (name not in supply.get("activity_items", ()) or gap < offer["pack"]
                    or price > min(p.growth_event_limit, p.growth_event_price)):
                continue
            start = datetime.fromisoformat(event["start"])
            if spent + price > p.growth_event_limit:
                start = max(start, next_day)
            if (f"funds:{event['id']}:{name}" in observed and p.growth_event_runs
                    and any(s["gain"] and s["cost"] <= p.sanity_cost_limit
                            and next_day + MARGIN < datetime.fromisoformat(s["end"]) for s in event["stages"])):
                start = max(start, next_day)
            if now < start and start + timedelta(minutes=1) < datetime.fromisoformat(event["shop_end"]):
                times.append(start)
        if times:
            yield {"family": event["name"], "activity": True, "next_at": min(times).isoformat()}


def matches(p, job):
    """Static shape guard. The ledger independently rebuilds the whole job from trusted rows."""
    if not p.growth_activity:
        return ("activity" not in job and job.get("name") in p.growth_event_items
                and job.get("event") == p.growth_event_name and job.get("shop") == p.growth_shop_name)
    a = job.get("activity")
    return bool(isinstance(a, dict) and job.get("kind") == "event" and isinstance(job.get("name"), str)
                and job["name"] in activity_cache.GOODS and job["name"] == a.get("name")
                and job["name"] not in p.growth_red_items
                and job.get("event") and job.get("shop")
                and type(a.get("price")) is int and 0 < a["price"] <= p.growth_event_price
                and type(job.get("gap")) is int and type(a.get("pack")) is int and 0 < a["pack"] <= job["gap"]
                and type(a.get("stock")) is int and 0 < a["stock"] < 10000
                and isinstance(a.get("stages"), list) and len(a["stages"]) <= 50
                and all(isinstance(r, dict) and stage_id(p, r.get("stage"), a.get("id"))
                        and type(r.get("cost")) is int and 0 < r["cost"] <= p.sanity_cost_limit
                        and type(r.get("gain")) is int and 0 < r["gain"] <= 9999 for r in a["stages"]))


def card(job, price, pack, stock, expiry):
    if "activity" not in job:
        return True
    a = job["activity"]
    try:
        # Official notices use inclusive 03:59, normalized to 04:00 exclusive.
        end = datetime.fromisoformat(a["shop_end"])
        return (price == a["price"] and pack == a["pack"] and 0 < stock <= a["stock"]
                and end - datetime.fromisoformat(expiry) in (timedelta(), timedelta(minutes=1)))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False

"""Read-only per-role shift notes. Never use stale evidence for a current decision."""

from __future__ import annotations

from datetime import datetime, timedelta

from core.planners.monthly_card import BEIJING_TZ, game_date
from core.services import module_conditions, riic_field, skland


def _pair(raw, *, reserve=False):
    if not isinstance(raw, list) or len(raw) != 2:
        return None
    number, cap = raw
    if type(number) is not int or type(cap) is not int or not 1 <= cap <= 9999:
        return None
    if not 0 <= number <= (9999 if reserve else cap):
        return None
    return [number, cap]


def _state(stamp, now, *, shift=False):
    if type(stamp) is not int or not 0 < stamp <= 253402214399:
        return "missing"
    age = int(now.timestamp()) - stamp
    if age < 0:
        return "future"
    if age > skland.FRESH:
        return "expired"
    then = datetime.fromtimestamp(stamp, BEIJING_TZ)
    if game_date(then) != game_date(now):
        return "previous"
    if shift and _slot(then) != _slot(now):
        return "previous"
    return "current"


def _slot(local):
    return ((local.hour - 4) % 24) // 8


def _control(rooms):
    levels = [
        room.get("level") for room in skland.rows(rooms)
        if room.get("kind") == "控制中枢"
    ]
    if len(levels) == 1 and type(levels[0]) is int and 1 <= levels[0] <= 5:
        return levels[0]
    return None


def _stage(code):
    if not isinstance(code, str):
        return None
    node = module_conditions.index()["prerequisite_stages"].get(code)
    if node and node.get("kind") == "main" and type(node.get("episode")) is int:
        return {"code": code, "episode": node["episode"], "battle": node["type"] == "battle"
                and not node.get("advanced")}
    return None


def _evidence(snapshot, local):
    stamp = snapshot.get("ts")
    base_stamp = snapshot.get("field_at") or snapshot.get("riic_ts")
    cloud = _state(stamp, local)
    base = _state(base_stamp, local, shift=True)
    if snapshot.get("field_invalid"):
        base = "changed"
    elif not snapshot.get("field_at") and cloud != "current":
        base = cloud
    rooms = snapshot.get("rooms") if base == "current" else None
    control = _control(rooms)
    tired = snapshot.get("tired")
    tired_count = None
    if base == "current" and isinstance(tired, list) and all(
        isinstance(t, str) and t.strip() for t in tired
    ) and len(set(tired)) == len(tired):
        tired_count = len(tired)
    progress = _stage(snapshot.get("main_stage")) if cloud == "current" else None
    early = []
    if control is not None:
        early.append(control < 5)
    if progress:
        early.append(progress["episode"] < 4)
    return {
        "status": cloud,
        "at": stamp if type(stamp) is int and 0 < stamp <= 253402214399 else None,
        "base_status": base,
        "base_at": base_stamp if type(base_stamp) is int and 0 < base_stamp <= 253402214399 else None,
        "base_source": "field" if snapshot.get("field_at") else "skland",
        "phase": "pioneer" if any(early) else "routine" if early else "unknown",
        "stage": progress,
        "control": control,
        "tired": tired_count,
        "ap": _pair(snapshot.get("ap"), reserve=True) if cloud == "current" else None,
        "weekly": _pair(snapshot.get("weekly")) if cloud == "current" else None,
    }


def summarize(account, data, now):
    """No device access or sync. A fault in one profile never hides another."""
    local = now.astimezone(BEIJING_TZ)
    slot = _slot(local)
    start = (local - timedelta(hours=4)).replace(
        hour=slot * 8, minute=0, second=0, microsecond=0,
    ) + timedelta(hours=4)
    blank = {
        "game_day": game_date(local),
        "period": start.strftime("%H:%M"),
        "next_period": (start + timedelta(hours=8)).isoformat(),
        **_evidence({}, local),
    }
    if not skland.eligible(account):
        return {**blank, "status": "unbound"}
    try:
        revision = skland.scope(account)
        link = skland.read(data)["links"].get(revision)
        if link is None:
            return {**blank, "status": "unlinked"}
        snapshot = riic_field.overlay(
            data, account, revision, link["snapshot"], int(local.timestamp()), skland.FRESH
        )
        return {**blank, **_evidence(snapshot, local)}
    except (
        OSError, ValueError, KeyError, AttributeError, TypeError,
        RecursionError, OverflowError, skland.LinkError,
    ):
        return {**blank, "status": "error"}

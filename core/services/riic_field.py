"""Read-through base observations, scoped to one device and one bound character."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from pydantic import RootModel

from core.planners.riic_adjust import _layout
from core.planners.riic_review import ROOMS
from core.services.local_files import checked_path, save_model


def location(data: Path, account, revision):
    serial = account.emulator.adb_endpoint
    if not serial or not account.autopilot.expected_uid:
        return None
    key = hashlib.sha256(
        json.dumps([revision, serial, account.emulator.instance_index]).encode()
    ).hexdigest()
    return checked_path(data, f"private/base-{key}.json")


def store(data, account, revision, observation):
    path = location(data, account, revision)
    if path is None:
        raise ValueError("请先绑定设备与本号 UID。")
    policy = getattr(account.autopilot, "daily", None)
    if (getattr(policy, "growth_dorms", False) and "at" in observation
            and "changed_at" not in observation and path.is_file() and path.stat().st_size <= 131072):
        try:
            previous = json.loads(path.read_bytes())
            if "changed_at" not in previous:
                observation = _sample_dorms(previous, observation)
        except (ValueError, AttributeError, OSError, TypeError, KeyError, RecursionError):
            pass  # An invalid older observation must never block a fresh one.
    save_model(path, RootModel[dict](observation))


def _sample_dorms(previous, observation):
    """Keep a single per-bed baseline through frequent, unchanged scans."""
    last, now = previous["at"], observation["at"]
    if type(last) is not int or type(now) is not int or not 0 <= now - last <= 8 * 3600:
        return observation
    old = {r["slot"]: r for r in previous["rooms"]}
    if len(old) != len(previous["rooms"]):
        return observation
    result = deepcopy(observation)
    for row in result["rooms"]:
        if not row["label"].startswith("宿舍"):
            continue
        before = old.get(row["slot"])
        if not before or before["label"] != row["label"] or before["level"] != row["level"]:
            continue
        prior = {op["name"]: op["mood"] for op in before["staff"]}
        current = {op["name"]: op["mood"] for op in row["staff"]}
        team = list(current)
        if (not team or team != list(prior) or len(team) != len(row["staff"])
                or len(team) != len(before["staff"])
                or any(type(prior[n]) is not int or type(current[n]) is not int
                       or not 0 <= prior[n] <= current[n] <= 24 for n in team)):
            continue
        anchor = last
        sample = before.get("dorm_sample")
        if (sample and sample["at"] == last and sample["after"] == prior
                and sample["team"] == team and sample["slot"] == row["slot"] and sample["level"] == row["level"]
                and type(sample["from"]) is int and now - 8 * 3600 <= sample["from"] <= last):
            anchor = sample["from"]
            prior = sample["before"]
        row["dorm_sample"] = {"slot": row["slot"], "level": row["level"], "team": team,
                              "from": anchor, "at": now, "before": prior, "after": current}
    return result


def merge(snapshot, observation, now, ttl):
    """Never backdate a server response or give an old inventory a new timestamp."""
    stamp = observation["at"]
    cloud = snapshot.get("riic_ts") or 0
    if type(stamp) is not int or not 0 <= now - stamp <= ttl or cloud >= stamp:
        return snapshot
    layout, _, _ = _layout(snapshot)
    expected = {}
    for kind, group in layout.items():
        for i, room in enumerate(group, 1):
            suffix = str(i) if kind in ("trading", "manufacture", "power", "dormitory") else ""
            expected[room["slot"]] = (ROOMS[kind][0] + suffix, room)
    records = observation["rooms"]
    by_slot = {r["slot"]: r for r in records}
    if len(by_slot) != len(records) or by_slot.keys() != expected.keys():
        return snapshot
    merged = deepcopy(snapshot)
    people = set()
    fatigue = set(snapshot.get("tired") or [])
    known = {c["name"] for c in snapshot["chars"]}
    for room in merged["rooms"]:
        slot = room["slot"]
        if slot not in by_slot:
            continue
        label, hint = expected[slot]
        row = by_slot[slot]
        if (
            row["label"] != label
            or row["level"] != hint["level"]
            or row["product"] != hint["product"]
            or len(row["staff"]) > hint["limit"]
        ):
            return snapshot
        for op in row["staff"]:
            name, mood = op["name"], op["mood"]
            if name in people or name not in known or type(mood) is not int or not 0 <= mood <= 24:
                return snapshot
            people.add(name)
            if mood == 0:
                fatigue.add(name)
            else:
                fatigue.discard(name)
        room.update(staff=row["staff"], stock=None, limit=None, remaining=None)
        room.pop("production", None)
    if not people:
        return snapshot
    merged.pop("labor", None)
    merged.update(field_at=stamp, drones=observation["drones"], tired=sorted(fatigue))
    _layout(merged)
    return merged


def overlay(data, account, revision, snapshot, now, ttl):
    if not snapshot:
        return snapshot
    try:
        path = location(data, account, revision)
        if path and path.is_file() and path.stat().st_size <= 131072:
            value = json.loads(path.read_bytes())
            if "changed_at" in value and value["changed_at"] >= (snapshot.get("riic_ts") or 0):
                return {**snapshot, "field_invalid": True}
            if "changed_at" in value:
                return snapshot
            return merge(snapshot, value, now, ttl)
    except (OSError, TypeError, KeyError, AttributeError, ValueError):
        pass
    return snapshot

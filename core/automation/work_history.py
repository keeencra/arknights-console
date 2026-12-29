"""Read-only time estimates from role-bound room checks and verified receipts."""

import json
from collections import defaultdict
from datetime import timedelta
from math import ceil
from statistics import median

from core.planners.daily_budget import local

MAX_TIMER = 359999
RECENT = timedelta(minutes=15)


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def observe(db, owner, now, kind, station, state, seconds=None, *, trainee=None):
    if (not owner or now.utcoffset() is None or type(station) is not int
            or not (kind == "training" and station == 0 or kind == "factory" and 1 <= station <= 9)
            or state not in ("idle", "busy") or seconds is not None and (
                state != "busy" or type(seconds) is not int or not 1 <= seconds <= MAX_TIMER)):
        raise ValueError("设施、站号或倒计时无效。")
    if db.execute("SELECT 1 FROM actions WHERE outcome='pending'").fetchone():
        return
    db.execute("""CREATE TABLE IF NOT EXISTS growth_rooms(
        owner TEXT, kind TEXT, station INTEGER, at TEXT NOT NULL, state TEXT NOT NULL, seconds INTEGER, trainee TEXT,
        PRIMARY KEY(owner,kind,station))""")
    db.execute("""INSERT INTO growth_rooms VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(owner,kind,station) DO UPDATE SET
        at=excluded.at,state=excluded.state,seconds=excluded.seconds,trainee=excluded.trainee
        WHERE excluded.at>=growth_rooms.at""",
               (owner, kind, station, local(now).isoformat(), state, seconds, json.dumps(trainee)))


def _rooms(db, owner, now, station):
    rooms = {}
    if not _table(db, "growth_rooms"):
        return rooms
    for kind, at, status, seconds, trainee in db.execute(
        """SELECT kind,at,state,seconds,trainee FROM growth_rooms WHERE owner=? AND
           ((kind='training' AND station=0) OR (kind='factory' AND station=?))""", (owner, station)
    ):
        try:
            stamp = local(at)
            if stamp > now or status not in ("idle", "busy"):
                continue
            until = None
            if status == "busy" and type(seconds) is int and 1 <= seconds <= MAX_TIMER:
                until = stamp + timedelta(seconds=seconds)
            # The end of an observed countdown never proves a free slot.
            if (until is None and now - stamp > RECENT) or (until and until <= now):
                continue
            rooms[kind] = {"at": stamp, "state": status, "free_at": until, "trainee": json.loads(trainee)}
        except (ValueError, OverflowError, TypeError):
            continue
    return rooms


def read(db, owner, now, p):
    from core.automation import growth_special, module_policy, operator_policy

    result = {"rooms": {}, "factory": {}, "mission": {}, "active": {}}
    if not owner or db is None or not _table(db, "actions"):
        return result
    if db.execute("SELECT 1 FROM actions WHERE owner=? AND outcome='pending'", (owner,)).fetchone():
        return result
    now = local(now)
    result["rooms"] = _rooms(db, owner, now, p.growth_station)
    factory, missions, crews = defaultdict(list), defaultdict(list), defaultdict(list)
    for step, target, at, end, raw, receipt in db.execute(
        """SELECT step,target,created_at,resolved_at,facts,evidence FROM actions
           WHERE owner=? AND outcome='verified' AND step IN ('growth_special','operator_training','module_training')
           ORDER BY rowid DESC LIMIT 500""", (owner,)
    ):
        try:
            at, end = local(at), local(end)
            if not now - timedelta(days=30) <= at <= end <= now:
                continue
            f, e = json.loads(raw), json.loads(receipt)
            job = f["job"]
            elapsed = ceil((end - at).total_seconds())
            if step == operator_policy.STEP and job["kind"] in ("mastery", "finish"):
                if not operator_policy.settled(target, f, e):
                    continue
                key = (job["operator"], job["slot"], job["to"])
                seconds = e.get("training_seconds")
                if job["kind"] == "finish":
                    result["active"].setdefault(key, None)
                elif type(seconds) is int and 1 <= seconds <= MAX_TIMER:
                    result["active"].setdefault(key, (at, end + timedelta(seconds=seconds)))
            elif step == growth_special.STEP and job["kind"] == "factory" and job["station"] == p.growth_station:
                if target == job["name"] and growth_special.settled(target, f, e):
                    seconds = e.get("production_seconds")
                    if type(seconds) is int and 1 <= seconds <= 600:
                        factory[target].append(seconds)
                        if team := e.get("production_team"):
                            crews[target, tuple(team)].append(seconds)
            elif (step == module_policy.STEP and f["kind"] == "mission" and not e.get("failure")
                  and 0 < elapsed <= 3600 and module_policy.settled(target, f, e)):
                i = f["mission"]
                old, total = f["progress"][i - 1]
                done, goal = e["progress"][i - 1]
                if total == goal and done > old and type(f["sanity"]) is int and 0 <= f["sanity"] <= 99:
                    key = job["module"], i, f["stage"], f["sanity"]
                    missions[key].append((elapsed, done - old))
        except (ValueError, TypeError, AttributeError, IndexError, OverflowError, KeyError):
            continue
    result["factory"] = {k: (ceil(median(v[:10])), len(v[:10])) for k, v in factory.items()}
    if crews:
        result["crew"] = {k: (ceil(median(v[:10])), len(v[:10])) for k, v in crews.items()}
    for key, values in missions.items():
        seconds, gain = zip(*values[:10], strict=True)
        result["mission"][key] = ceil(median(seconds)), median(gain), len(seconds)
    return result

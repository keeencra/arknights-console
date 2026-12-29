"""Forecast from same-day screen readings and verified receipts. Never authorize a spend."""

import json
from datetime import datetime, timedelta

from core.planners.monthly_card import BEIJING_TZ, game_date

_MAX_MINUTES = 14_400_000
_INVALID = (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError)


def observe_medicines(page, before=None, capacity=None):
    """Read the existing panel only. Pass terminal values to include a selected preview."""
    from core.automation import medicine_screen

    return medicine_screen.observe_medicines(page, before, capacity)


def _number(n, low=0, high=999):
    return type(n) is int and low <= n <= high


def _instant(raw):
    value = datetime.fromisoformat(raw)
    if value.utcoffset() is None:
        raise ValueError("理智观测缺少时区")
    return value.astimezone(BEIJING_TZ)


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _pending(db, owner):
    return db.execute("SELECT 1 FROM actions WHERE owner=? AND outcome='pending' LIMIT 1", (owner,)).fetchone()


def _batches(rows, at):
    if not isinstance(rows, list) or len(rows) > 8:
        raise ValueError("药品批次数量异常")
    result = []
    for batch in rows:
        gain, count = batch["gain"], batch["count"]
        early, late = batch["valid_for"], batch["minutes_left"]
        if (not _number(gain, 1) or not _number(count, 1, 9999)
                or not _number(early, 1, _MAX_MINUTES) or not _number(late, 2, _MAX_MINUTES)
                or late - early not in (1, 60, 1440) or late % (late - early)):
            raise ValueError("药品库存、恢复量或期限异常")
        result.append({
            "gain": gain, "count": count, "minutes_left": late,
            "expires": at + timedelta(minutes=early), "latest": at + timedelta(minutes=late),
        })
    return result


def save(db, owner, now, before, capacity, medicines=None):
    """The caller owns the transaction. A balance-only read preserves the panel's cursor."""
    if not owner or now.utcoffset() is None or not _number(before) or not _number(capacity, 1):
        raise ValueError("理智观测缺少本号、时间、余额或上限")
    at = now.astimezone(BEIJING_TZ)
    cursor = 0
    if _table(db, "actions"):
        if _pending(db, owner):
            return
        cursor = db.execute("SELECT coalesce(max(rowid),0) FROM actions WHERE owner=?", (owner,)).fetchone()[0]
    panel = None
    if medicines is not None:
        _batches(medicines, at)
        panel = json.dumps({"at": at.isoformat(), "cursor": cursor, "batches": medicines})
    db.execute("""CREATE TABLE IF NOT EXISTS growth_energy(
        owner TEXT PRIMARY KEY, game_day TEXT, at TEXT, balance INTEGER, capacity INTEGER,
        cursor INTEGER, panel TEXT)""")
    db.execute("""INSERT INTO growth_energy VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(owner) DO UPDATE SET game_day=excluded.game_day, at=excluded.at,
        balance=excluded.balance, capacity=excluded.capacity, cursor=excluded.cursor,
        panel=CASE WHEN growth_energy.game_day=excluded.game_day
                   THEN coalesce(excluded.panel,growth_energy.panel) ELSE excluded.panel END
        WHERE excluded.at >= growth_energy.at""",
               (owner, game_date(at), at.isoformat(), before, capacity, cursor, panel))


def _consume(batches, facts, submitted):
    count, gain, minutes = facts["stock"], facts["gain"], facts["minutes_left"]
    if not _number(count, 1, 9999) or not _number(minutes, 2, _MAX_MINUTES):
        return []
    for batch in batches:
        if ((batch["gain"], batch["count"], batch["minutes_left"]) == (gain, count, minutes)
                and submitted < batch["expires"]):
            batch["count"] -= 1
            return batches
    # A legacy receipt can establish its own remaining stock. A minute value
    # alone loses the display unit, so use the widest compatible rounding bin.
    if count == 1:
        return []
    unit = next(u for u in (1440, 60, 1) if minutes >= 2 * u and minutes % u == 0)
    return _batches([{
        "count": count - 1, "gain": gain, "minutes_left": minutes, "valid_for": minutes - unit,
    }], submitted)


def _receipts(db, owner, day, cursor):
    return db.execute("""SELECT rowid,step,target,outcome,created_at,resolved_at,facts,evidence
        FROM actions WHERE owner=? AND game_day=? AND rowid>? AND outcome!='manual_not_applied'
        AND step IN ('material_farm','sanity_clear','annihilation','expiring_medicine',
                     'module_training','growth_special','event_farm','event_clear') ORDER BY rowid""",
                      (owner, day, cursor))


def _verified(step, target, facts, evidence):
    from core.automation import growth_currency, sanity_policy

    if not _number(facts.get("before")) or not _number(evidence.get("after")):
        return False
    if step == "module_training":
        cost = facts["sanity"]
        spent = facts["before"] - evidence["after"]
        return (_number(cost, 0, 99) and evidence.get("stage") == facts["stage"]
                and (0 <= spent <= cost if evidence.get("failure") else spent == cost))
    if step == "growth_special":
        return _number(facts["cost"], 1, 99) and growth_currency.settled(target, facts, evidence)
    if step == "expiring_medicine":
        if (facts.get("method") != "medicine" or not _number(facts["quantity"], 1, 1)
                or not _number(facts["gain"], 1)
                or not _number(facts["capacity"], 1) or evidence["after"] > facts["capacity"]):
            return False
    elif step not in sanity_policy.COMBAT or not _number(facts.get("cost"), 1, 99):
        return False
    return sanity_policy.settled(step, target, facts, evidence)


def _read(db, owner, now, policy):
    day = game_date(now)
    energy_cursor = panel_cursor = 0
    balance = capacity = at = None
    batches = []
    if _table(db, "growth_energy"):
        row = db.execute("""SELECT at,balance,capacity,cursor,panel FROM growth_energy
                            WHERE owner=? AND game_day=?""", (owner, day)).fetchone()
        if row:
            stamp, balance, capacity, energy_cursor, raw = row
            at = _instant(stamp)
            if (at > now or game_date(at) != day or not _number(balance) or not _number(capacity, 1)
                    or not _number(energy_cursor, 0, 2**63 - 1)):
                raise ValueError
            if raw is not None:
                panel = json.loads(raw)
                panel_at, panel_cursor = _instant(panel["at"]), panel["cursor"]
                if panel_at > at or game_date(panel_at) != day or not _number(panel_cursor, 0, energy_cursor):
                    raise ValueError
                batches = _batches(panel["batches"], panel_at)
    if _table(db, "actions"):
        if _pending(db, owner):
            raise ValueError
        for row in _receipts(db, owner, day, min(energy_cursor, panel_cursor)):
            seq, step, target, outcome, created, resolved, raw, result = row
            medicine = step == "expiring_medicine"
            if seq <= energy_cursor and not medicine:
                continue
            facts = json.loads(raw)
            if (step == "growth_special" and facts.get("action") != "farm"
                    or step == "module_training" and facts.get("kind") not in ("mission", "prerequisite")):
                continue
            if outcome != "verified" or step in ("event_farm", "event_clear"):
                if seq > energy_cursor:
                    balance = capacity = at = None
                if medicine:
                    batches = []
                continue
            evidence = json.loads(result)
            submitted, settled = _instant(created), _instant(resolved)
            if (not submitted <= settled <= now or game_date(submitted) != day
                    or not _verified(step, target, facts, evidence)):
                raise ValueError
            if seq > energy_cursor:
                balance, at = evidence["after"], settled
                capacity = facts.get("capacity", capacity)
                if capacity is not None and not _number(capacity, 1):
                    raise ValueError
            if medicine and seq > panel_cursor:
                batches = _consume(batches, facts, submitted)

    if balance is not None and capacity is not None and balance < capacity:
        balance = min(capacity, balance + (now - at) // timedelta(minutes=6))
    medicines = []
    if policy.growth_sanity and policy.expiring_medicine:
        for batch in batches:
            earliest = now if policy.growth_medicine_fallback else max(
                now, batch["latest"] - timedelta(hours=policy.expiry_hours))
            if (batch["count"] and earliest < batch["expires"]
                    and capacity is not None and batch["gain"] <= capacity):
                medicines.append({
                    "gain": batch["gain"], "count": batch["count"],
                    "expires": batch["expires"].isoformat(), "usable_from": earliest.isoformat(),
                })
        medicines.sort(key=lambda b: (b["expires"], b["gain"]))
    return {"available": balance, "capacity": capacity, "at": at.isoformat() if at else None,
            "medicines": medicines}


def read(db, owner, now, policy) -> dict:
    """Estimate total sanity before reserve. Never extrapolate an unknown cap."""
    if db is not None and owner and now.utcoffset() is not None:
        try:
            return _read(db, owner, now.astimezone(BEIJING_TZ), policy)
        except _INVALID:
            pass
    return {"available": None, "capacity": None, "at": None, "medicines": []}

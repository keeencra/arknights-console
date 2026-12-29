"""Pair reversible changes with their original room in the same transaction as a claim."""

import json
from contextlib import contextmanager
from contextvars import ContextVar

from core.automation import growth_supply, rotation
from core.automation.safety import SafetyViolationError
from core.services import base_income

_restoring = ContextVar("production_restore", default=None)


def _require(ok, reason):
    if not ok:
        raise SafetyViolationError(reason)


def state(account, data, db=None, *, revision=None):
    """Replay settled edits only. Pending edits still block all submissions in the ledger."""
    from core.automation.growth_income import _scope_id
    from core.automation.ledger import Ledger, identity

    if db is None:
        ledger = Ledger(data)
        if not ledger.path.exists():
            return {}
        with ledger._open() as connection:
            return state(account, data, connection, revision=revision)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='production_edits'").fetchone():
        return {}
    rows = db.execute(
        """SELECT e.room,e.slot,e.scope,e.revision,a.facts,a.outcome FROM production_edits e
           JOIN actions a ON a.id=e.token
           WHERE a.owner=? AND a.account_id=? AND a.outcome IN ('verified','manual_applied')
           ORDER BY a.rowid""", (identity(account), account.id),
    )
    result = {}
    for room, slot, scope, stamp, raw, outcome in rows:
        facts = json.loads(raw)
        item = result.setdefault(room, {"slot": slot, "scope": scope, "revision": stamp})
        _require((slot, scope, stamp) == (item["slot"], item["scope"], item["revision"]),
                 "基建恢复记录的站点或培养计划不一致。")
        if "income_job" in facts:
            job = facts["income_job"]
            if job["kind"] in ("produce", "harvest"):
                _require(item.get("current") == job["product"], "临时生产回执与当前配方不符。")
                # A manual resolution settles the action but cannot prove how many
                # items are still on the shelf. Only a verified queue may be drained.
                left = item.pop("batch", 0)
                if outcome == "verified":
                    if job["kind"] == "produce":
                        item["batch"] = job["quantity"]
                    elif left > job["quantity"]:
                        item["batch"] = left - job["quantity"]
                continue
            item.pop("batch", None)
            before, after = job["previous"], job["product"]
            _require(item.get("current", before) == before, "配方变更记录不连续，请核实生产计划。")
            item.setdefault("original", before)
            item["current"] = after
            if after == item["original"]:
                del item["current"], item["original"]
        else:
            staff = facts["staff"]
            before, after = sorted(staff["before"]), sorted(staff["after"])
            _require(item.get("after", before) == before, "换班记录不连续，请核实生产计划。")
            item.setdefault("before", before)
            item["after"] = after
            if after == item["before"]:
                del item["before"], item["after"]
        if "current" not in item and "after" not in item:
            result.pop(room)
    if result:
        slots = base_income.slots(account, data)
        for room, item in result.items():
            _require(item["scope"] == _scope_id(account) and item["slot"] == slots.get(room),
                     "站点布局或设备绑定变化，原生产计划保留待核实。")
            _require(revision is None or item["revision"] == revision,
                     "培养目标或档案已变化，原生产计划保留待核实。")
    return result


def recipes(account, data, db=None):
    return {int(room[-1]): row["current"] for room, row in state(account, data, db).items() if "current" in row}


def public(records):
    result = []
    for room, item in records.items():
        original, current = [], []
        if "current" in item:
            original.append(item["original"])
            current.append(item["current"])
        if "before" in item:
            original.append("、".join(item["before"]))
            current.append("、".join(item["after"]))
        result.append({"room": room, "original": " · ".join(original), "current": " · ".join(current)})
    return result


def track(account, data, db, token, step, facts):
    from core.automation.growth_income import _scope_id

    job = facts.get("income_job") or {}
    staff = facts.get("staff") or {}
    batch = job.get("kind") in ("produce", "harvest")
    if step == "base_collect" and (batch or job.get("kind") in ("switch", "restore")):
        room = f"制造站{job['station']}"
        restoring = job["kind"] == "restore"
    elif step == "base_shift" and staff.get("kind") == "production":
        room, restoring = staff["room"], staff["restoring"]
    else:
        return
    _require(account.autopilot.daily.growth_multi, "多站排产未授权。")
    revision = growth_supply.revision(account, data, rotation.utc_now())
    item = state(account, data, db, revision=revision).get(room, {})
    if batch and "current" not in item:
        _require(not _restoring.get(), "原生产计划已变化，停止收取。")
        return
    slot = base_income.slots(account, data).get(room)
    _require(slot, "无法确认房间原始位置。")
    if batch:
        _require(item["current"] == job["product"], "生产或收货配方与已登记配方不符。")
        if _restoring.get():
            _require(job["kind"] == "harvest" and item.get("batch") == job["quantity"]
                     and _restoring.get()[2].get(room) == item,
                     "恢复前的待收数量与本次生产回执不符。")
    elif job:
        _require(job["previous"] == item.get("current", job["previous"]), "配方已发生其他变动。")
        if restoring:
            _require(item.get("original") == job["product"], "目标配方与原计划不一致。")
    else:
        _require(sorted(staff["before"]) == item.get("after", sorted(staff["before"])), "人员已发生其他变动。")
        if restoring:
            _require(sorted(staff["after"]) == item.get("before"), "目标名单与原班组不同。")
    if restoring:
        grant = _restoring.get()
        _require(grant and grant[0] is account and grant[1] == revision and grant[2].get(room) == item,
                 "缺少本次达标后的原计划恢复授权。")
    db.execute("""CREATE TABLE IF NOT EXISTS production_edits(
        token TEXT PRIMARY KEY, room TEXT, slot TEXT, scope TEXT, revision TEXT)""")
    db.execute("INSERT INTO production_edits VALUES(?,?,?,?,?)", (token, room, slot, _scope_id(account), revision))


@contextmanager
def restoration(account, revision, records, digest):
    marker = _restoring.set((account, revision, records, digest))
    try:
        yield
    finally:
        _restoring.reset(marker)


def authorize_restore(account, facts):
    grant = _restoring.get()
    _require(grant and grant[0] is account and facts.get("templates") == grant[3],
             "恢复配方缺少当前账号的达标核验。")


def returning_batch(account, facts):
    grant = _restoring.get()
    if not grant or facts.get("kind") != "harvest":
        return False
    authorize_restore(account, facts)
    job = facts["income_job"]
    item = grant[2].get(f"制造站{job['station']}", {})
    _require(item.get("current") == job["product"] and item.get("batch") == job["quantity"]
             and type(facts.get("queue")) is int and facts["queue"] == 0,
             "无法核对本次临时生产的完工批次，暂停恢复。")
    return True

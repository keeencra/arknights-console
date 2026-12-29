"""Persist reversible workshop shifts alongside the ordinary per-account receipts."""

import json
from contextlib import contextmanager
from contextvars import ContextVar

from core.automation import growth_supply, rotation
from core.automation.growth_income import _scope_id
from core.automation.safety import SafetyViolationError

_move = ContextVar("workshop_move", default=None)
_live = ContextVar("workshop_seat", default=None)
_meters = ContextVar("workshop_meters", default=None)
_returning = ContextVar("workshop_return", default=None)
_assisting = ContextVar("workshop_assist", default=None)


def _require(ok, message):
    if not ok:
        raise SafetyViolationError(message)


def _state(account, db, revision):
    from core.automation.ledger import identity

    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workshop_changes'").fetchone():
        return None
    active = None
    for scope, stamp, raw in db.execute(
        """SELECT w.scope,w.revision,a.facts FROM workshop_changes w JOIN actions a ON w.token=a.id
           WHERE a.owner=? AND a.account_id=? AND a.outcome IN ('verified','manual_applied')
           ORDER BY a.rowid""", (identity(account), account.id),
    ):
        staff = json.loads(raw)["staff"]
        if active is None:
            active = {"original": staff["replace"], "current": staff["replace"],
                      "scope": scope, "revision": stamp}
        _require(active["scope"] == scope and active["revision"] == stamp
                 and active["current"] == staff["replace"], "加工站排班回执不连续，请核实原排班。")
        active["current"] = staff["name"]
        if active["current"] == active["original"]:
            active = None
    if active:
        _require(active["scope"] == _scope_id(account) and (
            revision is None or active["revision"] == revision
        ), "角色、设备或培养计划已变化，加工站原排班保留待核实。")
        return {k: active[k] for k in ("original", "current")}


def _beds(account, db, revision, *, rest=None):
    from core.automation.ledger import identity
    from core.automation.workshop_staff import DEER

    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workshop_beds'").fetchone():
        return {}
    edits = {}
    for key, stamp, room, before, after, raw, index, outcome in db.execute(
        """SELECT w.scope,w.revision,w.room,w.prior,w.following,a.facts,a.rowid,a.outcome FROM workshop_beds w
           JOIN actions a ON a.id=w.token WHERE a.owner=? AND a.account_id=?
           AND a.outcome IN ('verified','manual_applied') ORDER BY a.rowid""", (identity(account), account.id),
    ):
        before, after = json.loads(before), json.loads(after)
        current = edits.setdefault(room, {"original": before, "current": before,
                                          "scope": key, "revision": stamp})
        _require(current["current"] == before and current["scope"] == key and current["revision"] == stamp,
                 "加工站临时休息记录不连续，暂停恢复。")
        current["current"] = after
        move = json.loads(raw)["staff"]
        if DEER not in after:
            current.pop("required", None)
        elif (DEER not in before and account.autopilot.daily.growth_dorms
              and move["kind"] == "workshop_dorm" and move["name"] == DEER
              and type(move.get("required")) is int and 1 <= move["required"] <= 24):
            current["required"] = move["required"]
        if move.get("helper") is True and move["kind"] == "workshop_dorm":
            current["helpers"] = [move["name"]]
        if "helpers" in current and current["helpers"][0] not in after:
            current.pop("helpers")
        if current["original"] == after:
            # Returning to one's original bed closes its reversible edit. Keep
            # only the target for the next wake, never an instruction to undo.
            if (rest is not None and revision and stamp == revision and outcome == "verified"
                    and "required" in current and "relay" in move and key == _scope_id(account)):
                rest.update(room=room, required=current["required"], index=index)
            edits.pop(room)
    for row in edits.values():
        _require(row.pop("scope") == _scope_id(account) and (
            row["revision"] == revision or revision is None
        ), "加工站借用的宿舍或培养授权变化，保留待恢复记录。")
        row.pop("revision")
    return edits


def snapshot(account, data, db=None, *, revision=None):
    from core.automation.ledger import Ledger, identity
    from core.automation.training_supply import settled

    view = {"jobs": [], "notes": [], "fees": 0, "morale": 0, "receipts": [], "restore": None, "beds": {}}
    if db is None:
        ledger = Ledger(data)
        if not ledger.path.exists():
            return view
        with ledger._open() as connection:
            return snapshot(account, data, connection, revision=revision)
    view["restore"] = _state(account, db, revision)
    rest = {}
    view["beds"] = _beds(account, db, revision, rest=rest)
    if rest and not db.execute(
        """SELECT 1 FROM actions WHERE owner=? AND account_id=? AND rowid>?
           AND (outcome='pending' OR step IN ('material_craft','operator_training','module_training')
                OR (step='base_shift' AND (target='加工站' OR
                    (target=? AND json_extract(facts,'$.staff.helper') IS NOT 1)))) LIMIT 1""",
        (identity(account), account.id, rest.pop("index"), rest["room"]),
    ).fetchone():
        view["rest"] = rest
    for room, row in view["beds"].items():
        view["notes"].append(f"{room} 待恢复 · {'、'.join(row['current']) or '空'} → "
                             f"{'、'.join(row['original']) or '空'}")
    if view["restore"]:
        view["notes"].append("培养达标后核对加工站，恢复本轮调整前的岗位。")
    # Alternating shifts can put more than ten causality rolls between two
    # karma rolls. Keep the latest verified reading for each meter separately.
    for stamp, raw, evidence in db.execute(
        """SELECT resolved_at, facts, evidence FROM actions
           WHERE owner=? AND account_id=? AND step='material_craft' AND outcome='verified'
           AND json_type(facts,'$.worker')='object' ORDER BY rowid DESC LIMIT 10""",
        (identity(account), account.id),
    ):
        facts, e = json.loads(raw), json.loads(evidence)
        if settled(facts["name"], facts, e):
            extra = {}
            if "category" in facts:
                extra.update({k: facts[k] for k in ("category", "parts", "output")})
            if "padding" in facts:
                extra.update(padding=facts["padding"], parts=facts["parts"])
            if meter := facts["worker"].get("meter"):
                extra.update(meter=meter, meter_after=e["meter_after"])
                view.setdefault("karma", {}).setdefault(meter["name"], e["meter_after"])
            view["receipts"].append({
                "at": stamp, "name": facts["name"], "worker": facts["worker"]["name"],
                "cost": facts["cost"], "use": facts["worker"]["use"], "drops": e["drops"],
                **extra,
            })
    if account.autopilot.daily.growth_karma_shifts:
        for name in ("因果", "业报"):
            if name in view.get("karma", {}):
                continue
            last = db.execute(
                """SELECT facts,evidence FROM actions WHERE owner=? AND account_id=?
                   AND step='material_craft' AND outcome='verified'
                   AND json_extract(facts,'$.worker.meter.name')=? ORDER BY rowid DESC LIMIT 1""",
                (identity(account), account.id, name),
            ).fetchone()
            if last:
                facts, e = map(json.loads, last)
                if settled(facts["name"], facts, e):
                    view.setdefault("karma", {})[name] = e["meter_after"]
    return view


@contextmanager
def moving(account, revision, actual, name, restoring, staff=None):
    token = _move.set((account, revision, actual["name"], name, restoring, staff))
    try:
        yield
    finally:
        _move.reset(token)


def _record_bed(account, db, token, revision, room, before, after):
    current = _beds(account, db, revision).get(room)
    _require(not current or current["current"] == sorted(before), "宿舍在岗人员已改变，不覆盖人工调整。")
    _require(len(set(before) ^ set(after)) == 1, "加工排班每次只能调整一个休息位。")
    db.execute("""CREATE TABLE IF NOT EXISTS workshop_beds(
        token TEXT PRIMARY KEY, scope TEXT, revision TEXT, room TEXT, prior TEXT, following TEXT)""")
    db.execute("INSERT INTO workshop_beds VALUES(?,?,?,?,?,?)",
               (token, _scope_id(account), revision, room, json.dumps(sorted(before)), json.dumps(sorted(after))))


@contextmanager
def returning(account, revision, room, before, after):
    marker = _returning.set((account, revision, room, before, after))
    try:
        yield
    finally:
        _returning.reset(marker)


@contextmanager
def assisting(account, supply):
    marker = _assisting.set((account, supply))
    try:
        yield
    finally:
        _assisting.reset(marker)


def track(account, data, db, token, facts):
    from core.automation import workshop_staff

    move = facts["staff"]
    grant = _move.get()
    revision = growth_supply.revision(account, data, rotation.utc_now())
    if "returning" in move:
        _require(grant and grant[0] is account and grant[5] and workshop_staff.dorms_enabled(account.autopilot.daily)
                 and move["returning"] == workshop_staff.dorm_source(grant[5])
                 and move["name"] == workshop_staff.DEER and workshop_staff.valid_shift(move["room"], facts),
                 "九色鹿的来源宿舍、名单或返岗心情不符。")
    if "relay" in move:
        from core.automation.workshop_staff import DEER

        relay = move["relay"]
        _require(grant and grant[0] is account and grant[1:5] == (revision, DEER, "", False)
                 and grant[5] and current(account, revision) == {"name": DEER, "mood": relay["mood"]},
                 "跨班休息缺少当次核实的九色鹿岗位或心情。")
        bed = grant[5]["rooms"].get(relay["room"], {})
        _require(bed.get("limit") == 5 and sorted(bed.get("staff", ())) == relay["crew"],
                 "跨班休息的宿舍名单不匹配。")
    if move["kind"] in ("workshop_dorm", "workshop_return"):
        room, before, after = move["room"], sorted(facts["before"]), sorted(facts["plan"])
        edit = _beds(account, db, revision).get(room)
        if move["kind"] == "workshop_return":
            expected = _returning.get()
            _require(expected and expected[0] is account and expected[1:] == (revision, room, before, after)
                     and edit and edit["current"] == before
                     and (move.get("helper") is True) == (move["name"] in edit.get("helpers", ()))
                     and (not move.get("retiring") or edit.get("required") and move["name"] == workshop_staff.DEER
                          and move["name"] not in edit["original"])
                     and (set(after) ^ set(edit["original"])) < (set(before) ^ set(edit["original"])),
                     "不是本轮登记的宿舍恢复步骤。")
        elif move.get("helper") is True:
            assisted = _assisting.get()
            _require(assisted and assisted[0] is account and assisted[1]["revision"] == revision
                     and workshop_staff.dorms_enabled(account.autopilot.daily)
                     and workshop_staff.helper_request(assisted[1], room, move["name"]) == move
                     and workshop_staff.valid_shift(room, facts)
                     and (not edit or not edit.get("helpers") and move["name"] not in edit["original"]),
                     "宿舍恢复干员、空床或本次培养计划未核实。")
        else:
            _require(grant and grant[0] is account and grant[1:3] == (revision, move["name"]),
                     "休息人选并非本次离开加工站的干员。")
        _record_bed(account, db, token, revision, room, before, after)
        return
    _require(account.autopilot.daily.growth_workshop and grant and grant[0] is account
             and grant[1:5] == (revision, move["replace"], move["name"], move["restoring"]),
             "加工站换班缺少当前培养授权。")
    active = _state(account, db, revision)
    if active:
        _require(active["current"] == move["replace"], "加工站已被调整，保留原排班。")
    if move["restoring"]:
        _require(active and active["original"] == move["name"], "加工站恢复目标与原排班不一致。")
    if grant[5] and move["name"]:
        staff = grant[5]
        source = staff["people"][move["name"]]["room"]
        if source.startswith("宿舍"):
            old = staff["rooms"][source]["staff"]
            _require(move["name"] in old, "宿舍名单与进驻来源不符。")
            _record_bed(account, db, token, revision, source, old, set(old) - {move["name"]})
    db.execute("""CREATE TABLE IF NOT EXISTS workshop_changes(
        token TEXT PRIMARY KEY, scope TEXT NOT NULL, revision TEXT NOT NULL)""")
    db.execute("INSERT INTO workshop_changes VALUES(?,?,?)", (token, _scope_id(account), revision))


@contextmanager
def observed(account, revision, seat):
    token = _live.set((account, revision, seat))
    try:
        yield
    finally:
        _live.reset(token)


def current(account, revision):
    grant = _live.get()
    if grant and grant[0] is account and grant[1] == revision:
        return grant[2]


@contextmanager
def measured(account, revision, readings):
    """One decision only. A prior receipt can never replace a live reading."""
    token = _meters.set((account, revision, dict(readings)))
    try:
        yield
    finally:
        _meters.reset(token)


def meters(account, revision):
    grant = _meters.get()
    if grant and grant[0] is account and grant[1] == revision:
        return dict(grant[2])
    return {}

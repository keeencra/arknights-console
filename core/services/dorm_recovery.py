"""Dormitory forecasts. A rate never grants a worker any spendable morale."""

from core.planners.training import catalog

# CN building_data.json, dormData.phases and buffs. Values here are hundredths
# of a morale point per hour. Resolve only verified components of conditional
# skills. Never infer a percentage from a translated skill label.
_ALL = {
    "000": 10, "999": 10,
    "010": 15, "011": 15, "012": 15, "013": 15, "014": 15, "015": 15, "017": 15,
    "023": 15, "025": 15, "028": 15, "029": 15,
    "020": 20, "021": 20, "022": 20, "024": 20, "026": 20, "027": 20, "031": 20,
}
_SINGLE = {
    "010": 55, "1010": 55, "000": 65, "001": 65, "020": 75,
    "030": 70, "031": 70, "032": 70, "033": 70,
}
_SELF = {"000": 70, "001": 70, "002": 70, "010": 85, "011": 85, "020": 100, "030": 75, "040": 55}
_DUAL = {
    "000": (20, 40), "001": (25, 50), "010": (30, 30), "011": (35, 35), "012": (35, 35),
    "020": (40, 20), "021": (50, 25), "030": (50, 25), "040": (40, 40),
}
_BOTH = {
    "000": (20, -10), "001": (25, -10), "010": (0, 55), "011": (10, -10),
    "012": (10, 55), "021": (10, 55), "022": (10, 55), "042": (10, 55),
}
_GROUP_BASE = {
    "dorm_rec_bd_n1_n2[000]": 10, "dorm_rec_all&tag[000]": 15, "dorm_rec_all&bd[000]": 20,
    "dorm_hireToRecAll[000]": 15, "dorm_hireToRecAll[001]": 10, "dorm_hireToRecAll[002]": 10,
    "dorm_hireToRecAll[021]": 10, "dorm_rec_all&tired[000]": 15, "dorm_rec_all&lv[000]": 15,
    "dorm_rec_all&unfull[000]": 15, "dorm_rec_all&unfull[001]": 20, "dorm_rec_all&unfull[100]": 10,
}
_SHARED = "dorm_rec_all&single[000]"


def _unlocked(person):
    for skill in person.get("skills", ()):
        key = skill.get("id")
        if skill.get("room") != "dormitory" or skill.get("status") != "生效" or not isinstance(key, str):
            continue
        spec = catalog()["buffs"].get(key)
        if spec and spec[1] == "dormitory" and skill.get("name", spec[0]) == spec[0]:
            yield key


def _effect(key, level, power, beds):
    kind, _, code = key[:-1].partition("[")
    group, single, own = _GROUP_BASE.get(key, 0), 0, 0
    if kind == "dorm_rec_all":
        group = _ALL.get(code, 0)
    elif kind == "dorm_rec_single":
        single = _SINGLE.get(code, 0)
    elif kind == "dorm_rec_oneself":
        own = _SELF.get(code, 0)
    elif kind == "dorm_rec_oneself2":
        own = 70 + 5 * (beds - 1)
    elif kind == "dorm_rec_single&oneself":
        single, own = _DUAL.get(code, (0, 0))
    elif kind == "dorm_rec_all&oneself":
        group, own = _BOTH.get(code, (0, 0))
    elif key == "dorm_rec_all&lv[100]":
        group = 15 + 2 * level
    elif kind == "dorm_powToRecAll":
        group = (15 if code == "010" else 10) + 5 * power
    elif kind in ("dorm_rec_single_power", "dorm_rec_single_P", "dorm_rec_single&tag"):
        single = 55
    elif key == "dorm_rec_bd_n1_n3[000]":
        single = 65
    return group, single, own


def _busy(staff):
    busy = {n for room in staff["rooms"].values() for n in room.get("staff", ())}
    for edit in staff.get("originals", {}).values():
        busy.update(edit.get("before", ()))
        busy.update(edit.get("after", ()))
    return busy


def _eligible(name, op, occupied):
    mood = op.get("mood")
    if (not name or name in occupied or op.get("name", name) != name or op.get("room")
            or op.get("tired") or op.get("duty")
            or mood is not None and (type(mood) not in (float, int) or not 1 <= mood <= 24)):
        return False
    keys = set(_unlocked(op))
    return ("dorm_exchangeAp[000]" not in keys
            and any(k == _SHARED or any(_effect(k, 1, 0, 2)[:2]) for k in keys))


def candidates(staff):
    """Idle helpers only. Unknown mood still needs verification at the picker."""
    busy = _busy(staff)
    return sorted(n for n, op in staff["people"].items() if _eligible(n, op, busy))


def _bonuses(staff, room, name, crew, helper):
    group, single, own, shared = (0, ""), (0, ""), 0, ""
    people = staff.get("people", {})
    power = min(3, sum(label.startswith("发电站") for label in staff["rooms"]))
    for actor in crew:
        op = people.get(actor, {})
        if (op.get("name", actor) != actor or op.get("duty")
                or actor not in (name, helper) and op.get("room") != room):
            continue
        if actor != name and (op.get("tired") or op.get("mood") == 0
                              or actor != helper and op.get("mood") is None):
            continue
        for key in _unlocked(op):
            if key == _SHARED:
                shared = actor
                continue
            all_bonus, one_bonus, personal = _effect(key, staff["rooms"][room]["level"], power, len(crew))
            if key == "dorm_rec_all&oneself[011]" and actor == name:
                continue  # This variant benefits only the other residents.
            if all_bonus > group[0]:
                group = all_bonus, actor
            if actor == name:
                own += personal
            elif one_bonus > single[0]:
                # A single-target bonus has no selectable recipient. Include
                # it only if nobody else could receive it, even at entry.
                excluded = {name} if key == "dorm_rec_single_P[002]" else {actor, name}
                if all(people.get(n, {}).get("mood") == 24 for n in crew if n not in excluded):
                    single = one_bonus, actor
    if shared:
        # Count an unknown helper as another possible recipient. When the
        # other residents fill up the effect changes from group to single.
        count = 1 + sum(people.get(n, {}).get("mood") != 24 for n in crew if n != name)
        if count == 1 and single[0] < 80:
            single = 80, shared
        elif count > 1 and group[0] + single[0] < 80 / count:
            group, single = (80 / count, shared), (0, "")
    helpers = sorted({group[1], single[1]} - {"", name})
    return (group[0] + single[0] + own) / 100, helpers


def _measured(staff, room, name):
    """Use whole-point deltas only with enough resolution and an uncapped endpoint."""
    row = staff["rooms"][room]
    sample = row.get("dorm_sample")
    if not isinstance(sample, dict):
        return None
    start, end = sample.get("from"), sample.get("at")
    if (type(start) is not int or type(end) is not int or not 3600 <= end - start <= 8 * 3600
            or sample.get("slot") != row.get("slot") or sample.get("level") != row["level"]
            or sample.get("team") != row["staff"]):
        return None
    before, after = sample.get("before"), sample.get("after")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    for actor in row["staff"]:
        person = staff["people"].get(actor, {})
        if (type(before.get(actor)) is not int or type(after.get(actor)) is not int
                or not 0 <= before[actor] <= after[actor] <= 24
                or person.get("room") != room or person.get("mood") != after[actor]):
            return None
    gain = after[name] - before[name]
    if after[name] >= 24 or gain < 2:
        return None
    speed = gain * 3600 / (end - start)
    # Whole-point scans can be off by less than one point over the interval.
    basic = 1.5 + row["level"] * 0.1
    error = 3600 / (end - start)
    if basic - error < speed < basic + 0.4 * row["level"] + 2.5 + error:
        return round(speed, 4)
    return None


def estimate(staff, room, name, *, helper=""):
    """Forecast the named worker in this room, optionally adding an idle helper."""
    result = {"rate": None, "base": None, "comfort": None, "bonus": 0, "helpers": [],
              "source": "待核实", "measured": None}
    row = staff.get("rooms", {}).get(room) or {}
    level, team = row.get("level"), row.get("staff")
    if (not room.startswith("宿舍") or type(level) is not int or not 1 <= level <= 5 or row.get("limit") != 5
            or not isinstance(team, list) or not all(isinstance(n, str) and n for n in team)
            or len(set(team)) != len(team) or not name
            or helper and (helper == name or not _eligible(helper, staff["people"].get(helper, {}), _busy(staff)))):
        return result
    crew = [*team]
    if name not in crew:
        crew.append(name)
    if helper:
        crew.append(helper)
    if len(crew) > 5:
        return result
    base = (15 + level) / 10
    comfort = row.get("comfort")
    comfort = min(comfort, 1000 * level) if type(comfort) is int and 0 <= comfort <= 5000 else None
    bonus, helpers = _bonuses(staff, room, name, crew, helper)
    rate = round(base + (comfort or 0) / 2500 + bonus, 4)
    source = "等级" + ("＋氛围" if comfort is not None else "") + ("＋技能" if bonus else "")
    measured = None
    if not helper and name in team:
        measured = _measured(staff, room, name)
        if measured is not None:
            rate, source = measured, "实扫心情变化"
    result.update(base=base, comfort=comfort, bonus=bonus, helpers=helpers,
                  rate=rate, source=source, measured=measured)
    return result

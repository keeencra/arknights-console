"""One reversible workshop seat, scoped separately from ordinary full-base rotations."""

import re
from contextlib import contextmanager

from core.automation import base_policy, growth_staffing, staff_live
from core.automation import operator_daily as op
from core.automation.ledger import game_label
from core.automation.riic_screen import require
from core.planners.monthly_card import game_date

ROOM = "加工站"
EMPTY = {"加工位空闲", "加工干员空闲", "未进驻加工干员"}
PICK = {"选择加工干员", "更换加工干员", "添加加工干员"}
RELEASE = {"撤下加工干员", "移除加工干员"}
REST = {"休息中", "宿舍休息中"}
FREE = {"待命", "未进驻"}
# The highest single-unit requirement is 8 base points plus 2 from a skill.
MAX_USE = 10
DEER = "九色鹿"


def enabled(p):
    return (p.growth_workshop and p.growth_sanity and p.growth_auto_train
            and p.growth_expand and p.material_craft and p.base_shift)


def dorms_enabled(p):
    return enabled(p) and p.growth_karma and p.growth_karma_shifts and p.growth_dorms


def _bed(room):
    return isinstance(room, str) and re.fullmatch("宿舍[1-9]", room) is not None


def _relay(row, name, room):
    """Bind both halves of a cross-shift rest to the same vacant bed and morale."""
    detail = row["relay"]
    return (
        name == DEER and isinstance(detail, dict) and detail.keys() == {"room", "crew", "mood"}
        and detail["room"] == room and _bed(room) and base_policy.crew(detail["crew"])
        and len(detail["crew"]) < 5 and name not in detail["crew"]
        and base_policy.integer(detail["mood"], 0, 23)
    )


def _move(row):
    if not isinstance(row, dict):
        return False
    fields = {"kind", "room", "name", "replace", "before", "after", "restoring", "min_morale"}
    release = row.get("name") == "" and row.get("restoring") is False
    if release:
        if not _bed(row.get("bed")):
            return False
        fields.add("bed")
        if "relay" in row:
            if not _relay(row, row.get("replace"), row["bed"]):
                return False
            fields.add("relay")
    if "returning" in row:
        detail = row["returning"]
        if not (row.get("name") == DEER and isinstance(detail, dict)
                and detail.keys() == {"room", "crew", "mood"} and _bed(detail["room"])
                and base_policy.crew(detail["crew"]) and DEER in detail["crew"]
                and base_policy.integer(row.get("min_morale"), 1, 24)
                and base_policy.integer(detail["mood"], row["min_morale"], 24)):
            return False
        fields.add("returning")
    if row.keys() != fields:
        return False
    name, old = row["name"], row["replace"]
    return (
        row["kind"] == "workshop" and row["room"] == ROOM and type(row["restoring"]) is bool
        and type(name) is str and type(old) is str and game_label(name) != game_label(old)
        and all(game_label(n) for n in (name, old) if n)
        and row["before"] == ([old] if old else []) and row["after"] == ([name] if name else [])
        and (base_policy.integer(row["min_morale"], 1, MAX_USE if release and "relay" not in row else 24)
             if name or release else
             row["restoring"] and base_policy.integer(row["min_morale"], 0, 0))
        and ("relay" not in row or row["relay"]["mood"] < row["min_morale"])
    )


def _rest(row):
    fields = {"kind", "room", "name", "replace", "min_morale"}
    if isinstance(row, dict) and "required" in row:
        if not base_policy.integer(row["required"], 1, 24 if "relay" in row else MAX_USE):
            return False
        fields.add("required")
        if "relay" in row:
            if (not _relay(row, row.get("name"), row.get("room"))
                    or row["relay"]["mood"] >= row["required"]):
                return False
            fields.add("relay")
    return (
        isinstance(row, dict) and row.keys() == fields
        and row["kind"] == "workshop_dorm" and _bed(row["room"]) and base_policy.crew([row["name"]])
        and row["replace"] == "" and base_policy.integer(row["min_morale"], 0, 0)
    )


def _return(row):
    fields = {"kind", "room", "name", "before", "after"}
    if isinstance(row, dict) and row.get("helper") is True:
        fields.add("helper")
    elif isinstance(row, dict) and row.get("retiring") is True:
        fields.add("retiring")
    if not (isinstance(row, dict) and row.keys() == fields
            and row["kind"] == "workshop_return" and _bed(row["room"])
            and base_policy.crew(row["before"]) and base_policy.crew(row["after"])
            and base_policy.crew([row["name"]])):
        return False
    before, after = row["before"], row["after"]
    return (before == sorted(before) and after == sorted(after)
            and ("helper" not in row or row["name"] in before and row["name"] != DEER)
            and ("retiring" not in row or row["name"] == DEER and DEER in before)
            and set(before) ^ set(after) == {row["name"]})


def _helper(row):
    fields = {"kind", "room", "name", "before", "after", "helper", "skills", "deer_mood"}
    return (
        isinstance(row, dict) and row.keys() == fields and row["kind"] == "workshop_dorm"
        and _bed(row["room"]) and row["helper"] is True and base_policy.integer(row["deer_mood"], 0, 23)
        and base_policy.crew(row["before"]) and DEER in row["before"]
        and row["before"] == sorted(row["before"]) and base_policy.crew(row["after"])
        and base_policy.crew([row["name"]]) and row["after"] == sorted([*row["before"], row["name"]])
        and base_policy.crew(row["skills"]) and bool(row["skills"])
    )


def authorized(p, requests):
    """A helper has its own single-seat grant, separate from a released worker."""
    if len(requests) == 1 and _helper(requests[0]):
        return dorms_enabled(p)
    if len(requests) == 1 and _return(requests[0]):
        return dorms_enabled(p) if {"helper", "retiring"} & requests[0].keys() else enabled(p)
    if not enabled(p) or len(requests) not in (1, 2) or not _move(requests[0]):
        return False
    move = requests[0]
    if "returning" in move and not dorms_enabled(p):
        return False
    if len(requests) == 1:
        return "bed" not in move
    rest = requests[1]
    if not _rest(rest) or rest["name"] != move["replace"]:
        return False
    if (move.get("relay") != rest.get("relay")
            or "relay" in move and not (p.growth_karma and p.growth_karma_shifts)):
        return False
    if "bed" in move:
        return rest["room"] == move["bed"] and rest.get("required") == move["min_morale"]
    return "required" not in rest


def valid_shift(target, f):
    row, team = f["staff"], f.get("before")
    incoming, plan = f.get("incoming"), f.get("plan")
    if not (base_policy.crew(team) and base_policy.crew(plan)
            and isinstance(incoming, list) and row["room"] == target):
        return False
    if _return(row) or _helper(row):
        moods = f.get("mood_before")
        if not (team == row["before"] and plan == row["after"]
                and isinstance(moods, dict) and moods.keys() == set(team)
                and all(base_policy.integer(m, 0, 24) for m in moods.values())):
            return False
        if row["name"] in team:
            return not incoming and (row.get("helper") or row.get("retiring") or moods[row["name"]] == 24)
        low, high = 0, 24
        if "helper" in row:
            if (moods[DEER] != row["deer_mood"] or len(incoming) != 1 or not isinstance(incoming[0], dict)
                    or not isinstance(incoming[0].get("skill"), str)
                    or game_label(incoming[0]["skill"]) not in {game_label(k) for k in row["skills"]}):
                return False
            low = 1
    elif _move(row):
        old = row["replace"]
        moods = f.get("mood_before")
        if not (team == row["before"] and plan == row["after"] and isinstance(moods, dict)
                and moods.keys() == set(team) and (not old or base_policy.integer(moods[old], 0, 24))):
            return False
        if not plan:
            return (not incoming and (row["restoring"] or moods[old] < row["min_morale"])
                    and ("relay" not in row or row["relay"]["mood"] == moods[old]))
        low, high = row["min_morale"], 24
        if "returning" in row:
            low = high = row["returning"]["mood"]
    elif _rest(row):
        if len(team) >= 5 or len(plan) != len(team) + 1 or set(plan) != set(team) | {row["name"]}:
            return False
        low, high = 0, row.get("required", 23) - 1
        if "relay" in row:
            if sorted(team) != row["relay"]["crew"]:
                return False
            low = high = row["relay"]["mood"]
    else:
        return False
    return (len(incoming) == 1 and isinstance(incoming[0], dict)
            and incoming[0].get("name") == row["name"] and base_policy.integer(incoming[0].get("mood"), low, high))


@contextmanager
def _visit(s):
    p = s.account.autopilot.daily
    require(enabled(p) and s.growth_binding and s.remaining and not s.pending and not s.finish_requested(),
            "加工排班未获授权、上次操作待核实或本轮已结束。")
    digest = staff_live.binding(s.account, s.ledger.data_dir)
    require(digest and digest == s.growth_binding.get("staff"), "加工站关联布局或干员档案已变化。")
    previous = s.step, s.daily_digest, s.base_period
    try:
        s.step, s.daily_digest, s.base_period = "base_shift", digest, base_policy.period()
        yield
    finally:
        s.step, s.daily_digest, s.base_period = previous


def _open(s):
    home = op.UnitPage(s.home(), {})
    home.safe()
    base = op._tap(s, home, home.label({"基建"}, op.BODY))
    base.safe()
    require(any(t in base.text for t in ("进驻总览", "控制中枢", "基建")), "未核实基建总览。")
    return op._tap(s, base, base.label({ROOM}, op.BODY))


def _mood(page):
    matches = [m for t, _, _ in page.inside(op.BODY)
               if (m := re.fullmatch(r"(?:加工)?心情:?(0|[1-9]|1[0-9]|2[0-4])/24", t))]
    require(len(matches) == 1, "加工干员心情读数不明。")
    return int(matches[0][1])


def _current(page, staff):
    page.safe()
    page.label({ROOM}, op.HEADER)
    require(not any(t in page.text for t in ("开始加工", "加工完成", "加工中", "加工数量")),
            "未能核实加工站排班页。")
    blank = [t for t, _, _ in page.inside(op.BODY) if t in EMPTY]
    names = [m[1] for t, _, _ in page.inside(op.BODY) if (m := re.fullmatch(r"加工干员:(.+)", t))]
    require(len(blank) + len(names) == 1, "当前加工位人员或空位无法唯一核实。")
    if blank:
        require(not any("/24" in t or t in RELEASE for t, _, _ in page.words), "空位与在岗信息冲突。")
        return {"name": "", "mood": None}
    name = names[0]
    if staff is not None:
        identities = [n for n in staff.get("people", {}) if game_label(n) == name]
        require(len(identities) == 1, "加工干员与已核实的本号档案不符。")
        name = identities[0]
    return {"name": name, "mood": _mood(page)}


def _leave(s, room):
    op._home(s, op._tap(s, room, room.return_point()))


def inspect(s, staff=None):
    """No claim or role change. A missing identity is not an empty seat."""
    with _visit(s):
        room = _open(s)
        current = _current(room, staff)
        _leave(s, room)
        return current


def _choose(s, room, row, person):
    name, old = row["name"], row["replace"]
    if name:
        page = op._tap(s, room, room.label(PICK, op.BODY))
        page.safe()
        page.label({"选择加工干员"}, op.HEADER)
        button = "确认进驻"
        selected = op._tap(s, page, page.label({game_label(name)}, op.BODY), bill=True)
    else:
        button = "确认撤下"
        selected = op._tap(s, room, room.label(RELEASE, op.BODY), bill=True)
    selected.safe({button})
    selected.label({"加工站进驻", "选择加工干员", "加工站撤岗"}, op.HEADER)
    previous = [t for t, _, _ in selected.inside(op.BODY) if t.startswith("原加工干员:") or t in EMPTY]
    expected = {"原加工干员:" + game_label(old)} if old else EMPTY
    require(len(previous) == 1 and previous[0] in expected, "确认前原加工位已改变。")
    require(not any(t in selected.text for t in (
        "已进驻", "工作中", "调离", "受训", "费用", "龙门币", "消耗", "开始加工", "一键", "清空",
    )),
            "加工候选在其他设施工作，或操作范围改变。")
    candidates = [t for t, _, _ in selected.inside(op.BODY) if t.startswith("加工干员:")]
    require(candidates == (["加工干员:" + game_label(name)] if name else []), "确认人员与计划不符。")
    incoming = []
    if name:
        status = [t for t, _, _ in selected.inside(op.BODY) if t in FREE | REST]
        mood = _mood(selected)
        require(len(status) == 1 and mood >= row["min_morale"], "候选未核实为待命或心情不足。")
        require((status[0] in REST) == _bed(person["room"]), "加工候选原宿舍与现场状态不符。")
        if "returning" in row:
            detail = row["returning"]
            require(status[0] in REST and person["room"] == detail["room"] and mood == detail["mood"],
                    "九色鹿的原宿舍、状态或返岗心情已变化。")
        else:
            require(status[0] not in REST or mood == 24, "加工候选未在宿舍休息至满心情。")
        incoming.append({"name": name, "mood": mood, "skill": ""})
    return selected, selected.label({button}, op.SUBMIT), incoming


def _change(s, row, actual, staff):
    room = _open(s)
    require(_current(room, staff) == actual, "原加工干员或心情已改变，不执行换班。")
    name, old = row["name"], row["replace"]
    selected, button, incoming = _choose(s, room, row, staff["people"].get(name))
    facts = {"kind": "shift", "room": ROOM, "before": row["before"], "plan": row["after"],
             "mood_before": {old: actual["mood"]} if old else {}, "incoming": incoming, "staff": row,
             "templates": s.daily_digest, "period": s.base_period, "game_day": game_date(),
             "full": s.account.autopilot.daily.full_rotation}
    require(base_policy.staff_shift(ROOM, facts) and not s.finish_requested(), "确认前加工人员或授权已变化。")
    s.begin(ROOM, facts)
    result = op._tap(s, selected, button)
    after = _current(result, staff)
    require(after == {"name": name, "mood": incoming[0]["mood"] if name else None},
            "加工站换班回读与确认页不符，请核实。")
    _leave(s, result)
    s.verified({"kind": "shift", "room": ROOM, "after": row["after"], "staff": incoming, "home": True})


def dorm_source(staff):
    person = staff.get("people", {}).get(DEER, {})
    room, mood = person.get("room"), person.get("mood")
    if not _bed(room) or person.get("duty") or not base_policy.integer(mood, 0, 24):
        return None
    rooms = staff.get("rooms", {})
    info = rooms.get(room, {})
    crew = info.get("staff")
    if (info.get("limit") != 5 or not base_policy.crew(crew) or DEER not in crew
            or any(DEER in other.get("staff", ()) for label, other in rooms.items() if label != room)):
        return None
    return {"room": room, "crew": sorted(crew), "mood": mood}


def apply(s, supply, usage, actual, name, minimum, *, bed="", restoring=False, relay=False, returning=False):
    """Recheck the exact seat, then submit a single change and optionally one vacant bed."""
    if name and not restoring and actual["name"] == name:
        return False
    old, p = actual["name"], s.account.autopilot.daily
    release = name == "" and not restoring
    row = {"kind": "workshop", "room": ROOM, "name": name, "replace": old,
           "before": [old] if old else [], "after": [name] if name else [],
           "min_morale": minimum if name or release else 0, "restoring": restoring}
    if release:
        row["bed"] = bed
    requests = [row]
    if bed:
        requests.append({"kind": "workshop_dorm", "room": bed, "name": old, "replace": "", "min_morale": 0})
        if release:
            requests[1]["required"] = minimum
    if relay:
        crew = (supply.get("staff") or {}).get("rooms", {}).get(bed, {}).get("staff")
        require(release and bed and base_policy.crew(crew), "跨班休息的原宿舍名单无法核实。")
        for request in requests:
            request["relay"] = {"room": bed, "crew": sorted(crew), "mood": actual.get("mood")}
    staff = supply.get("staff") or {}
    if returning:
        source = dorm_source(staff)
        require(name == DEER and source and dorms_enabled(p), "九色鹿返岗未核实原宿舍、心情或授权。")
        edit = supply.get("workshop", {}).get("beds", {}).get(source["room"])
        require(not edit or edit["current"] == source["crew"], "九色鹿的原宿舍名单已变化。")
        row["returning"] = source
    require(authorized(p, requests) and supply.get("revision") and len(requests) <= s.remaining,
            "加工站人员、宿舍或本轮剩余操作额度不符。")
    person = staff.get("people", {}).get(name)
    if name:
        require(person and not person.get("duty") and (returning or not person.get("tired"))
                and (person.get("room") == "" or re.fullmatch("宿舍[1-9]", person.get("room") or ""))
                and sum(game_label(n) == game_label(name) for n in staff["people"]) == 1,
                "加工候选不在本号档案中、疲劳或另有岗位。")
        if person["room"]:
            crew = staff.get("rooms", {}).get(person["room"], {}).get("staff")
            require(base_policy.crew(crew) and name in crew and (returning or person.get("mood") == 24),
                    "加工候选的原宿舍名单或满心情状态未核实。")
    if bed:
        target = staff.get("rooms", {}).get(bed)
        require(target and bed not in usage["base"]["rooms"] and target.get("limit") == 5
                and base_policy.crew(target.get("staff")) and old not in target["staff"]
                and len(set(target["staff"]) - {name}) < 5
                and base_policy.integer(actual.get("mood"), 0, minimum - 1 if release else 22),
                "原加工干员或休息位不符合换班计划。")
    with _visit(s):
        require(s.base_period == usage["base"]["period"], "基建班次已变化，请重新核实加工站。")
        before = s.verified_count
        with growth_staffing.verified_plan(s.account, requests, templates=s.daily_digest, revision=supply["revision"]):
            _change(s, row, actual, staff)
            if bed:
                require(s.verified_count == before + 1 and not s.pending and s.remaining
                        and not s.finish_requested(), "换班后暂不能安排休息。")
                staff_live.Targeted(s).apply(requests[1:])
        require(not s.pending and s.verified_count == before + len(requests), "本次加工排班未能逐项核实。")
    return True


def helper_request(supply, room, name):
    """Recompute the useful vacant-seat assignment both before selection and at claim time."""
    from core.planners import workshop_dorm
    from core.services import dorm_recovery

    staff = supply.get("staff") or {}
    source = dorm_source(staff)
    people = staff.get("people", {})
    actor = people.get(name)
    edit = supply.get("workshop", {}).get("beds", {}).get(room)
    if (not source or source["room"] != room or len(source["crew"]) >= 5 or source["mood"] == 24
            or not actor or actor.get("room") != "" or actor.get("duty") or actor.get("tired")
            or any(name in r.get("staff", ()) for r in staff["rooms"].values())
            or (edit and (edit["current"] != source["crew"] or edit.get("helpers") or name in edit["original"]))
            or sum(game_label(n) == game_label(name) for n in people) != 1
            or name not in dorm_recovery.candidates(staff)
            or not workshop_dorm.helper_allowed(supply, room, name)):
        return None
    skills = sorted({b["name"] for b in actor["skills"]
                     if b.get("room") == "dormitory" and b.get("status") == "生效" and b.get("name")})
    return {"kind": "workshop_dorm", "room": room, "name": name, "helper": True,
            "skills": skills, "deer_mood": source["mood"], "before": source["crew"],
            "after": sorted([*source["crew"], name])}


def assist(s, supply, usage, room, name):
    """Add one idle helper after the recipient's dorm roster is independently confirmed."""
    from core.automation import workshop_journal

    p = s.account.autopilot.daily
    require(dorms_enabled(p) and supply.get("revision") and _bed(room) and base_policy.crew([name]),
            "宿舍恢复干员缺少当前培养授权。")
    request = helper_request(supply, room, name)
    shift = usage["base"]
    require(request and authorized(p, [request]) and (
        room not in shift["rooms"] or shift.get("workshop_rests", {}).get(room) == request["before"]
    ), "宿舍空床、心情、恢复技能或排班计划已变化。")
    with _visit(s):
        require(s.base_period == shift["period"], "基建班次已变化，重新复核恢复安排。")
        count = s.verified_count
        with (growth_staffing.verified_plan(s.account, [request], templates=s.daily_digest,
                                            revision=supply["revision"]),
              workshop_journal.assisting(s.account, supply)):
            staff_live.Targeted(s).apply([request])
        require(not s.pending and s.verified_count == count + 1, "宿舍恢复干员回执待核实。")
    return True


def restore_bed(s, supply, usage, room, before, after):
    """Undo a single registered dorm change, without displacing any other resident."""
    require(base_policy.crew(before) and base_policy.crew(after), "宿舍恢复名单无法核实。")
    name = next(iter(set(before) ^ set(after)), "")
    row = {"kind": "workshop_return", "room": room, "name": name, "before": before, "after": after}
    edit = supply.get("workshop", {}).get("beds", {}).get(room, {})
    if name in edit.get("helpers", ()):
        row["helper"] = True
    if (name == DEER and name in before and name not in edit.get("original", ())
            and edit.get("current") == before and base_policy.integer(edit.get("required"), 1, 24)):
        row["retiring"] = True
    require(supply.get("revision") and authorized(s.account.autopilot.daily, [row]),
            "宿舍恢复未获授权，或名单变化超出一人。")
    with _visit(s):
        require(s.base_period == usage["base"]["period"], "基建班次已变化，重新复核宿舍。")
        count = s.verified_count
        with growth_staffing.verified_plan(s.account, [row], templates=s.daily_digest, revision=supply["revision"]):
            staff_live.Targeted(s).apply([row])
        require(not s.pending and s.verified_count == count + 1, "原宿舍恢复回执待核实。")
    return True

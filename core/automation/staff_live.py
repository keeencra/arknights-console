"""One reviewed cultivation shift under the caller's existing role and device lock."""

import re
import time

from core.automation import base_daily, base_policy, rotation
from core.automation import operator_daily as op
from core.automation.ledger import game_label
from core.automation.riic_screen import require
from core.planners.monthly_card import game_date
from core.planners.riic_review import ROOMS
from core.services import riic_field, skland

ROOM = "训练室"
ASSISTANT = {"选择协助干员", "添加协助干员"}


def binding(account, data):
    return base_daily.inputs(account, data, "base_shift", linked=True)[0]


class Targeted(base_daily.DailyBase):
    """Use the regular full scan and picker. Only the requested seats may change."""

    linked = True
    targeted_seat = True

    def restoring(self, label):
        row = self.requests.get(label, {})
        return row.get("kind") == "production" and row.get("restoring") is True

    def changes_for(self, label, row, staff, roster, rest):
        original = self.requests[label].get("replace")
        if original:
            require(original in self.field[label], f"{label} 待换人员已变化，暂停换班。")
            return [original], 1
        require(len(staff) < row["limit"], f"{label} 没有已核实的空位。")
        return [], 1

    def candidates(self, label, product, roster, cards, available, rest):
        request = self.requests[label]
        name = request["name"]
        if request["kind"] in ("dorm", "workshop_dorm"):
            require(name in self.pool and name in cards and name in available
                    and not any(name in people for people in self.field.values()),
                    "休息候选不在待命栏或仍在其他房间。")
        else:
            eligible = super().candidates(label, product, roster, cards, available, rest)
            require(name in eligible, "候选并非已核实的待命或满心情休息干员。")
        return [name]

    def claim(self, kind, target, facts):
        facts = {**facts, "staff": self.requests[target]}
        require(base_policy.staff_shift(target, {**facts, "full": self.full}),
                "换班人选、操作范围或心情与培养计划不符。")
        require(not self.live.finish_requested(), "已申请停止，未换班。")
        super().claim(kind, target, facts)
        prior = self.validate_commit

        def recheck(now, x, y):
            prior(now, x, y)
            if facts["staff"]["kind"] == "workshop_return" and not facts["incoming"]:
                require(not self.live.finish_requested(), "已申请停止，未撤下休息人员。")
                return
            current = self.reader.verify_choice(now, facts["staff"]["name"])
            require(current == facts["incoming"][0] and not self.live.finish_requested(),
                    "确认前进驻干员、技能或心情已变化，暂停换班。")

        self.validate_commit = recheck

    def return_bed(self, im, label, row, staff, roster):
        """Perform the one recorded bed edit, also for a fully rested recovery helper."""
        request = self.requests[label]
        before, after, name = request["before"], request["after"], request["name"]
        require(label not in self.done and self.live.remaining and label.startswith("宿舍")
                and row["limit"] == 5 and name in self.pool and name in roster
                and sorted(self.field[label]) == sorted(p["name"] for p in staff) == before,
                f"{label} 名单或床位已变化，暂停恢复。")
        moods = {p["name"]: p["mood"] for p in staff}
        self.moods.update(moods)
        remove = name in before
        if remove:
            require(request.get("helper") or request.get("retiring") or moods[name] == 24,
                    "临时休息人员心情未满，不撤岗。")
        else:
            require(not any(name in crew for crew in self.field.values()), "原宿舍人员已有其他岗位。")
            if request.get("helper"):
                from core.automation.workshop_staff import DEER

                require(name not in self.banned and moods.get(DEER) == request["deer_mood"]
                        and (label not in self.usage["rooms"]
                             or self.usage.get("workshop_rests", {}).get(label) == before),
                        "九色鹿心情、该班宿舍名单或恢复干员状态已变化。")
        y, product = self.reader.cards(im)[label]
        self.selection = product, row["limit"]

        def read(screen):
            return self.reader.room_picker(screen, label, product, roster, row["limit"])

        im = self.touch(im, 506, y + 49, 0.9, tag="选人" + label)
        _, cards, active, available = read(im)
        require(active == set(before) and name in cards and (remove or name in available),
                "恢复宿舍前人员已改变或候选未在待命栏。")
        im = self.touch(im, *cards[name], 0.5, tag="下岗选择" if remove else "上岗选择")
        button, _, active, _ = read(im)
        require(active == set(after), "宿舍恢复选中名单与原排班不符。")
        incoming = [] if remove else [self.reader.verify_choice(im, name)]
        facts = {"room": label, "before": before, "plan": after, "incoming": incoming,
                 "mood_before": moods}
        self.claim("riic_shift", label, facts)
        im = self.touch(im, button, 508, 1.5, tag="提交" + label)
        im, actual = self.room_readback(im, label, roster)
        im, actual = self.confirm_room(im, facts, actual)
        self.matched.add(label)
        return im, actual

    def staff_room(self, im, label, row, staff, roster):
        if label not in self.requests:
            return im, staff
        request = self.requests[label]
        if request["kind"] == "workshop_return" or request["kind"] == "workshop_dorm" and request.get("helper"):
            return self.return_bed(im, label, row, staff, roster)
        name, minimum = request["name"], request["min_morale"]
        require({p["name"] for p in staff} == set(self.field[label]), f"{label} 在岗名单已变化。")
        if request["kind"] == "production":
            require(set(request["before"]) == set(self.field[label]),
                    f"{label} 班组与复扫名单不一致，未改动人员。")
            for bed, rest in self.requests.items():
                if rest["kind"] == "dorm" and rest["name"] == request["replace"]:
                    require(bed not in self.usage["rooms"] and bed in self.field
                            and len(set(self.field[bed]) - {name}) < ROOMS["dormitory"][1],
                            f"{bed} 休息位已变化，保留原班组。")
        if not any(person["name"] == name for person in staff):
            require(label not in self.usage["rooms"] or self.restoring(label),
                    f"{label} 本班已提交，名单变化，暂停培养。")
            require(self.live.remaining, "本轮额度不足，暂停换班。")
            if (request["kind"] in ("factory", "production") and request.get("replace")
                    and not self.full and not self.restoring(label)):
                require(any(p["name"] == request["replace"] and p["mood"] < 5 for p in staff),
                        "人员现场心情未低于 5，不替换。")
            im, staff = super().staff_room(im, label, row, staff, roster)
        actual = [p for p in staff if p["name"] == name]
        require(len(actual) == 1 and actual[0]["mood"] >= minimum, f"{label} 候选或心情与培养计划不符。")
        self.matched.add(label)
        return im, staff

    def apply(self, requests):
        self.requests = {r["room"]: r for r in requests}
        self.matched = set()
        self.live.home()
        message = self.rotation(self.enter())
        self.live.home()
        require(self.matched == self.requests.keys(), "培养排班房间没有全部核实。")
        self.live.log(message)


def _mood(page):
    matches = [m for text, _, _ in page.inside(op.BODY)
               if (m := re.fullmatch(r"(?:协助)?心情:?(0|[1-9]|1[0-9]|2[0-4])/24", text))]
    require(len(matches) == 1, "无法唯一核实协助干员心情。")
    return int(matches[0][1])


def _occupant(room):
    names = [m[1] for text, _, _ in room.inside(op.BODY)
             if (m := re.fullmatch(r"协助干员:?(?!空闲$)(.+)", text))]
    require(len(names) <= 1, "协助位信息冲突。")
    return names[0] if names else None


def check_assistant(room, request):
    """A prior read or a planned speed bonus cannot prove the actual assisting operator."""
    name = request["name"]
    require(_occupant(room) == game_label(name)
            and not any(t in ASSISTANT or t == "协助位空闲" for t, _, _ in room.words),
            "协助干员与已核实的培养计划不符，不替换。")
    mood = _mood(room)
    require(mood >= max(1, request["min_morale"]), "协助干员心情不足。")
    return {"name": name, "mood": mood, "skill": ""}


def _idle(room):
    room.safe()
    room.label({ROOM}, op.HEADER)
    room.label(op.IDLE, op.BODY)
    require(not op._clocks(room) and not any(w in room.text for w in op.TRAINING | op.FINISHED | op.BUTTONS["finish"]),
            "训练室并非空闲，不改动协助位。")


def _pick(live, room, request):
    name = game_label(request["name"])
    page = op._tap(live, room, room.label(ASSISTANT, op.BODY))
    page.safe()
    page.label({"选择协助干员"}, op.HEADER)
    selected = op._tap(live, page, page.label({name}, op.BODY), bill=True)
    selected.safe({"确认进驻"})
    selected.label({"选择协助干员", "训练室协助"}, op.HEADER)
    require(_occupant(selected) == name, "确认页协助干员与计划不符。")
    selected.label({"待命", "未进驻", "宿舍休息中", "休息中"}, op.BODY)
    require(not any(w in selected.text for w in ("已进驻", "工作中", "调离", "受训", "正在训练")),
            "协助候选已在岗或受训，停止进驻。")
    mood = _mood(selected)
    require("休息中" not in selected.text or mood == 24, "协助候选尚未休息满心情。")
    incoming = {"name": request["name"], "mood": mood, "skill": ""}
    facts = {
        "kind": "shift", "room": ROOM, "before": [], "plan": [request["name"]], "incoming": [incoming],
        "mood_before": {}, "staff": request, "full": live.account.autopilot.daily.full_rotation,
        "period": live.base_period, "game_day": game_date(), "templates": live.daily_digest,
    }
    point = selected.label({"确认进驻"}, op.SUBMIT)
    require(base_policy.staff_shift(ROOM, facts) and not live.finish_requested(), "协助候选或心情不符，未提交。")
    live.begin(ROOM, facts)
    result = op._tap(live, selected, point)
    _idle(result)
    actual = check_assistant(result, request)
    op._home(live, result)
    live.verified({"kind": "shift", "room": ROOM, "after": [request["name"]], "staff": [actual], "home": True})


def _assistant(live, request):
    home = op.UnitPage(live.home(), {})
    home.safe()
    base = op._tap(live, home, home.label({"基建"}, op.BODY))
    base.safe()
    require(any(t in base.text for t in ("进驻总览", "控制中枢", "基建")), "未确认基建总览。")
    room = op._tap(live, base, base.label({ROOM}, op.BODY))
    room.safe()
    room.label({ROOM}, op.HEADER)
    if op._running(room):
        observed, seconds = rotation.utc_now(), op._countdown(room)
        op._home(live, room)
        op._observe_room(live, "busy", seconds, observed=observed)
        require(seconds, "训练室占用且倒计时不明，不改动协助位。")
        op._recheck(live, observed, seconds, "训练室正在使用，不改动协助位")
        return
    _idle(room)
    if _occupant(room):
        check_assistant(room, request)
        op._home(live, room)
    else:
        require("已进驻" not in room.text and "协助干员:" not in room.text, "协助位状态不明，不替换。")
        usage = live.ledger.daily_usage(live.account, game_date())["base"]
        require(ROOM not in usage["rooms"], "训练室本班已换班，协助位变化，暂停培养。")
        _pick(live, room, request)
    live.growth_assistant = request


def refresh(s):
    """Re-observe the reviewed layout without submitting any shifts or contacting the cloud."""
    p = s.account.autopilot.daily
    require((p.growth_staff or p.growth_workshop) and p.growth_sanity and p.base_shift and s.growth_binding
            and not s.pending and s.remaining and not s.finish_requested(), "当前不能复扫培养岗位。")
    previous = s.step, s.daily_digest, s.base_period
    try:
        s.step, s.daily_digest, s.base_period = "base_shift", s.growth_binding["staff"], base_policy.period()
        base = Targeted(s)
        s.home()
        image, scan = base.scan(base.enter(), base.snapshot, base.roster)
        base.leave(image)
        s.home()
        merged = riic_field.merge(base.snapshot, scan, int(time.time()), skland.FRESH)
        require(merged.get("field_at") == scan["at"], "无法将最新岗位与本号布局匹配。")
        riic_field.store(base.data, s.account, skland.scope(s.account), scan)
    finally:
        s.step, s.daily_digest, s.base_period = previous


def apply(s, assignments):
    """Return whether the caller must rebuild the material plan after a change."""
    from core.automation.production_staff import authorized

    if not assignments:
        return False
    p = s.account.autopilot.daily
    require(p.growth_staff and p.base_shift and p.growth_sanity and p.growth_auto_train and s.growth_binding
            and not s.pending and s.remaining and not s.finish_requested(), "培养排班授权或执行状态无效。")
    require(len(assignments) <= s.remaining, "本轮剩余额度不足以完成培养换班和休息安排。")
    require(len({r["room"] for r in assignments}) == len(assignments)
            and len({r["name"] for r in assignments}) == len(assignments), "培养排班房间或干员重复。")
    for row in assignments:
        kind, room = row["kind"], row["room"]
        require(base_policy.crew([row["name"]]) and base_policy.integer(row["min_morale"], 0, 24)
                and (kind == "assistant" and room == ROOM and p.operator_training and "mastery" in p.training_actions
                     and base_policy.crew([row["name"], row.get("trainee")])
                     or kind == "factory" and p.growth_factory and room == f"制造站{p.growth_station}"
                     or kind == "production" and authorized(p, row)
                     or kind == "dorm" and re.fullmatch(r"宿舍[1-9]", room)),
                "培养排班人选、房间或授权范围不符。")
    digest = binding(s.account, s.ledger.data_dir)
    require(s.growth_binding.get("staff") == digest, "本号基建布局、练度或识别资源已变化。")
    previous = s.step, s.daily_digest, s.base_period
    count = s.verified_count
    try:
        s.step, s.daily_digest, s.base_period = "base_shift", digest, base_policy.period()
        shifts = [row for row in assignments if row["kind"] != "assistant"]
        if shifts:
            Targeted(s).apply(shifts)
        for row in assignments:
            if row["kind"] == "assistant":
                _assistant(s, row)
        return not s.growth_wait and s.verified_count > count
    finally:
        s.step, s.daily_digest, s.base_period = previous

"""One verified pass through the actual work and rest rooms. No timer or device discovery."""

from __future__ import annotations

import re
import time

from core.automation.riic_live import BaseSession
from core.automation.riic_screen import require
from core.automation.session import ActionBlocked
from core.planners.riic_adjust import KINDS, _layout
from core.planners.riic_review import bonus, control_target


def kind_of(label):
    return KINDS[re.sub(r"[0-9]+$", "", label)]


def skill_score(name, roster, kind, product, counts):
    buffs = [s for s in roster[name] if s["room"] == kind and s["status"] == "生效"]
    target = {control_target(s["id"], counts) for s in buffs} - {None}
    points = sum(bonus(s, product) for s in buffs)
    useful = [
        b for b in buffs if not b["products"] or bonus(b, product) > 0 or kind != "manufacture"
    ]
    return (100 if target else 0) + points + int(bool(useful))


def assignment(label, staff, limit, roster, product, counts, full, rest_queue):
    """Bound churn to one seat per room, except for multiple tired workers."""
    kind = kind_of(label)
    if kind == "dormitory":
        if not rest_queue:
            return [], 0
        free = limit - len(staff)
        rested = [p["name"] for p in staff if p["mood"] >= 23]
        slots = min(len(rest_queue), free + len(rested))
        return rested[: max(0, slots - free)], slots
    order = sorted(
        staff,
        key=lambda p: (
            p["mood"] < (10 if full else 5),
            -p["mood"],
            -skill_score(p["name"], roster, kind, product, counts),
        ),
        reverse=True,
    )
    outgoing = [p["name"] for p in order if p["mood"] < (10 if full else 5)]
    if full and not outgoing and len(staff) == limit:
        # Rotate a control bonus into a replacement with the same target where possible.
        if kind == "control":
            order.sort(key=lambda p: -skill_score(p["name"], roster, kind, product, counts))
        outgoing = [order[0]["name"]]
    return outgoing, len(outgoing) + limit - len(staff)


def linkage(observation, roster, counts):
    rooms = observation["rooms"]
    controls = [p["name"] for r in rooms if r["label"] == "控制中枢" for p in r["staff"]]
    enabled = {
        control_target(skill["id"], counts)
        for n in controls
        for skill in roster[n]
        if skill["room"] == "control" and skill["status"] == "生效"
    } - {None}
    result = []
    for room in rooms:
        kind = kind_of(room["label"])
        if kind not in ("trading", "manufacture", "power"):
            continue
        actual = room.get("efficiency")
        ops = [p["name"] for p in room["staff"]]
        buffs = [s for n in ops for s in roster[n] if s["room"] == kind and s["status"] == "生效"]
        fixed = sum(bonus(b, room["product"]) for b in buffs)
        extra = {"trading": 7, "manufacture": 2}.get(kind, 0) if kind in enabled else 0
        percent = None
        if actual and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?%?", actual):
            if actual.endswith("%"):
                percent = int(actual[:-1]) if "." not in actual else None
            elif kind == "manufacture":
                percent = round(float(actual) * 100)
        comparable = bool(buffs) and all(b["fixed"] for b in buffs)
        result.append(
            {
                "label": room["label"],
                "operators": ops,
                "control": controls,
                "skills": [b["name"] for b in buffs],
                "fixed": fixed,
                "center": extra,
                "observed": percent,
                "matched": percent == fixed + extra if comparable and percent is not None else None,
            }
        )
    return result


class DaySession(BaseSession):
    targeted_seat = False

    def prepare(self, snapshot, baseline, box, full):
        layout, _, protected = _layout(snapshot)
        self.counts = tuple(len(layout[k]) for k in ("trading", "manufacture", "power"))
        self.set_field(baseline)
        self.moods = {p["name"]: p["mood"] for r in baseline["rooms"] for p in r["staff"]}
        # Use cloud mood only if it is recent and the same operator is still in
        # the same slot. A lower current reading always wins over stale data.
        cloud_at = snapshot.get("riic_ts") or 0
        slots = {r["slot"]: {p["name"] for p in r["staff"]} for r in baseline["rooms"]}
        self.cloud_moods = {}
        if 0 <= baseline["at"] - cloud_at <= 900 and not snapshot.get("field_invalid"):
            self.cloud_moods = {
                p["name"]: p["mood"]
                for room in snapshot["rooms"]
                for p in room["staff"]
                if p["name"] in slots.get(room["slot"], set())
                and type(p["mood"]) in (int, float)
                and 0 <= p["mood"] <= 24
            }
        known = {
            c["name"]
            for c in snapshot["chars"]
            if c["name"] in box
            and (c["id"], c["level"], c["elite"])
            == (box[c["name"]].get("char_id"), box[c["name"]]["level"], box[c["name"]]["elite"])
        }
        self.pool = known - protected
        self.banned = set(snapshot["tired"]) - self.moods.keys()
        self.full = full
        self.released = {}
        self.changes = []
        self.done = set()
        self.trading_before = []
        self.initial = baseline
        self.supplies = []

    def supply(self, im):
        for kind in ("harvest", "orders"):
            self.reader.base(im)
            try:
                self.bell(im, False)
            except ActionBlocked:
                return im
            im = self.notices(im)
            entry = self.entry(im, kind)
            self.supplies.append({"action": kind, "count": entry[1] if entry else 0})
            if entry:
                im = self.collect(im, kind)
            else:
                if kind == "harvest" and not self.entry(im, "orders"):
                    self.supplies.append({"action": "orders", "count": 0})
                    return self.close_notices(im)
                im = self.close_notices(im)
        return im

    def room_readback(self, im, label, roster):
        y, _ = self.reader.cards(im).get(label, (-999, ""))
        require(63 <= y <= 447, f"{label} 返回位置不明。")
        im = self.touch(im, 367, y + 29, 0.67, tag="核对" + label)
        try:
            actual = self.reader.detail(im, label, roster)
        except ActionBlocked:
            self.wait(0.65)
            im = self.capture("重读" + label)
            actual = self.reader.detail(im, label, roster)
        return im, actual

    def cancel_choice(self, im, label, roster):
        require(
            not self.token and self.reader.line(im, (13, 67, 153, 99)) == label,
            "当前选人页面待核对。",
        )
        im = self.touch(im, 36, 29, 0.95, tag="取消选人")
        self.reader.cards(im)
        return im

    def run_round(self, im, snapshot, roster, *, resume=False):
        require(
            not self.token and 0 <= time.time() - self.initial["at"] < 900, "本轮在岗扫描已过期。"
        )
        if not resume:
            require(not self.done, "换班未从已核实状态开始。")
        return self.scan(im, snapshot, roster, visit=self.staff_room)

    def candidates(self, label, product, roster, cards, available, rest):
        kind = kind_of(label)
        if kind == "dormitory":
            return [n for n in sorted(rest, key=rest.get) if n in cards and n in self.pool]
        dorm = {
            n
            for k, v in self.field.items()
            if k.startswith("宿舍")
            for n in v
            if self.moods[n] == 24
        }
        busy = {n for v in self.field.values() for n in v} - dorm
        valid = (
            ((available | dorm) & self.pool & cards.keys())
            - busy
            - self.banned
            - self.released.keys()
        )
        scores = {n: skill_score(n, roster, kind, product, self.counts) for n in valid}
        return sorted(valid, key=lambda n: (-scores[n], n not in dorm, n))

    def changes_for(self, label, row, staff, roster, rest):
        return assignment(label, staff, row["limit"], roster, row["product"], self.counts, self.full, rest)

    def staff_room(self, im, label, row, staff, roster):
        old = [p["name"] for p in staff]
        require(set(old) == set(self.field[label]), f"{label} 在岗已改变，停止后续调整。")
        if label in self.done:
            return im, staff
        self.moods.update({p["name"]: p["mood"] for p in staff})
        kind = kind_of(label)
        if kind == "trading":
            self.trading_before.append(
                {"label": label, "staff": old, "efficiency": self.reader.efficiency(im, label)}
            )
        rest = {
            n: v
            for n, v in self.released.items()
            if v < 22 and not any(n in r for r in self.field.values())
        }
        limit = row["limit"]
        conservative = [
            {**p, "mood": min(p["mood"], self.cloud_moods.get(p["name"], 24))} for p in staff
        ]
        outgoing, count = self.changes_for(label, row, conservative, roster, rest)
        if count == 0:
            self.done.add(label)
            return im, staff
        y, product = self.reader.cards(im)[label]
        im = self.touch(im, 506, y + 49, 0.9, tag="选人" + label)

        def read(screen):
            return self.reader.room_picker(screen, label, product, roster, limit)

        button, cards, active, available = read(im)
        require(active == set(old), f"{label} 选人页在岗与总览不一致。")
        picks = self.candidates(label, row["product"], roster, cards, available, rest)
        if not self.targeted_seat and kind != "dormitory" and outgoing and all(self.moods[n] >= 10 for n in outgoing):
            picks = [
                n for n in picks if skill_score(n, roster, kind, row["product"], self.counts) > 0
            ]
        count = min(count, len(picks))
        if not count:
            im = self.cancel_choice(im, label, roster)
            self.changes.append({"room": label, "skip": "没有可核实的合适候选"})
            self.done.add(label)
            return im, staff
        if not self.targeted_seat:
            outgoing = outgoing[: max(0, count - (limit - len(old)))]
        if limit > 1:
            for n in outgoing:
                require(n in cards and n in active, "取消选择目标不符。")
                im = self.touch(im, *cards[n], 0.45, tag="下岗选择")
                expected = active - {n}
                button, cards, active, _ = read(im)
                require(active == expected, "取消选择后名单不符。")
        checked = []
        for n in picks:
            if len(checked) == count:
                break
            require(n in cards and n not in active, "候选卡片位置变化。")
            im = self.touch(im, *cards[n], 0.5, tag="上岗选择")
            person = self.reader.verify_choice(im, n)
            expected = active | {n} if limit > 1 else {n}
            button, cards, active, _ = read(im)
            require(active == expected, "选人结果不符。")
            ok = person["mood"] < 23 if kind == "dormitory" else person["mood"] >= 10
            if ok:
                checked.append(person)
            elif limit > 1:
                im = self.touch(im, *cards[n], 0.45, tag="跳过心情不符")
                button, cards, active, _ = read(im)
                require(active == expected - {n}, "撤销候选失败。")
        if len(checked) != count:
            im = self.cancel_choice(im, label, roster)
            self.changes.append({"room": label, "skip": "可见候选心情不满足要求"})
            self.done.add(label)
            return im, staff
        expected = (set(old) - set(outgoing)) | {p["name"] for p in checked}
        require(
            active == expected and 0 < len(active) <= limit and len(active) >= len(old),
            "提交前人数或姓名不符。",
        )
        facts = {
            "room": label,
            "before": old,
            "plan": sorted(expected),
            "incoming": checked,
            "mood_before": {p["name"]: p["mood"] for p in conservative},
        }
        self.claim("riic_shift", label, facts)
        im = self.touch(im, button, 508, 1.5, tag="提交" + label)
        im, actual = self.room_readback(im, label, roster)
        return self.confirm_room(im, facts, actual)

    def confirm_room(self, im, facts, actual):
        label = facts["room"]
        expected = set(facts["plan"])
        outgoing = set(facts["before"]) - expected
        names = [p["name"] for p in actual]
        require(set(names) == expected, f"{label} 未验证新名单。")
        facts.update(after=names, staff=actual, efficiency=self.reader.efficiency(im, label))
        self.verified("riic_shift", facts)
        self.changes.append(facts)
        for n in outgoing:
            self.released[n] = self.moods[n]
        for k, team in self.field.items():
            if k.startswith("宿舍") and k != label:
                self.field[k] = [n for n in team if n not in expected]
        self.field[label] = names
        self.done.add(label)
        return im, actual

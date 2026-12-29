"""Build a role-bound shift proposal. Only verified receipts change stock or job progress."""

from math import ceil

from core.planners import staff_skills
from core.planners.daily_budget import local


def _minutes(seconds):
    hours, minutes = divmod(ceil(seconds / 60), 60)
    return " ".join(f"{n} {unit}" for n, unit in ((hours, "小时"), (minutes, "分钟")) if n)


def _assignment(kind, room, name, replace="", trainee="", minimum=0):
    return {"kind": kind, "room": room, "name": name, "replace": replace,
            "trainee": trainee, "min_morale": minimum}


class Rota:
    """One forward staffing pass in priority order, before reserving work backwards."""

    def __init__(self, p, supply, changed=()):
        self.p = p
        self.data = supply.get("staff", {})
        self.rooms = self.data.get("rooms", {})
        self.people = self.data.get("people", {})
        self.changed = set(changed)
        if p.growth_dorms:
            self.changed.update(supply.get("workshop", {}).get("beds", {}))
        self.mood = {name: op["mood"] for name, op in self.people.items()}
        self.reserved = {r["operator"] for r in supply.get("work_items", ()) if r["kind"] == "training"}
        if workshop := supply.get("workshop", {}).get("restore"):
            self.reserved.update(n for n in workshop.values() if n)
        for bed in supply.get("workshop", {}).get("beds", {}).values():
            self.reserved.update(set(bed["original"]) ^ set(bed["current"]))
        for change in self.data.get("originals", {}).values():
            self.reserved.update(change["before"])
            self.reserved.update(change["after"])
        self.notes = set()
        self.entries = []
        self.assistant = None
        self.manufacturing = None
        self.team = ()
        self.preferred = None
        self.station = f"制造站{p.growth_station}"
        if not self.data:
            self.notes.add("缺少本号新鲜的基建布局和心情，沿用未加速工时，暂不换班。")
        elif p.operator_training and "mastery" in p.training_actions:
            first = next((r for r in supply.get("work_items", ()) if r.get("seconds")), None)
            if first and first["operator"] in self.people:
                choices = [c for name, _ in self._pool()
                           if (c := self._helper(name, first["operator"], first["seconds"]))]
                if choices:
                    self.preferred = max(choices)[3]

    def _pool(self):
        for name, op in self.people.items():
            if name in self.reserved or op["tired"]:
                continue
            room = op["room"]
            if not room or (room.startswith("宿舍") and self.mood[name] == 24 and room not in self.changed):
                yield name, op

    def _record(self, task, assign, bonus, skill, detail, hours=None):
        name = assign["name"]
        before = self.mood[name]
        after = max(0, before - hours) if before is not None and hours is not None else None
        if after is not None:
            self.mood[name] = after
        self.reserved.add(name)
        self.entries.append((task, {"room": assign["room"], "role": assign["kind"], "name": name,
                                    "priority": task["priority"], "morale": before, "remaining": after,
                                    "bonus": bonus, "skill": skill, "detail": detail}))

    def _helper(self, name, trainee, seconds):
        person = self.people[name]
        speed, label = staff_skills.training(person, self.people[trainee])
        duration = ceil(seconds * 100 / (100 + speed))
        need = max(1, ceil(duration / 3600))
        mood = self.mood[name]
        if not speed or person["tired"] or need > 24 or mood is not None and mood < need:
            return None
        return (mood is not None, speed, mood or 0, name, label, duration, need)

    def train(self, task, trainee, *, onsite=False):
        """An occupied training slot or exhausted helper never causes a replacement."""
        if not self.data or trainee not in self.people:
            return []
        room = self.rooms.get("训练室")
        if not room and not onsite:
            self.notes.add("训练室在岗资料待核实，未计入协助加成。")
            return []
        # Only the live picker can independently verify an unknown seat.
        crew = room["staff"] if room else []
        if any(self.people[n]["duty"] != "协助" for n in crew) or len(crew) > 1:
            self.notes.add("保留原受训干员，核实结训后再安排协助。")
            return []
        current = self.assistant or next(iter(crew), None)
        if not current and "训练室" in self.changed:
            self.notes.add("本班训练室已换过人员，等下一班复核。")
            return []
        pool = [current] if current else [name for name, _ in self._pool() if name != trainee]
        candidates = [c for name in pool if name != trainee and (c := self._helper(name, trainee, task["seconds"]))]
        if not candidates:
            self.notes.add(f"{trainee} 暂无心情和技能均匹配的协助干员，未缩短工时。")
            return []
        known, speed, _, name, label, duration, hours = max(candidates)
        assign = _assignment("assistant", "训练室", name, trainee=trainee, minimum=hours)
        self.assistant = name
        before = task["seconds"]
        detail = ("沿用在岗协助" if current else "安排协助") + f" · {trainee} · 需心情 ≥ {hours}"
        linked = self.p.growth_staff and self.p.operator_training and "mastery" in self.p.training_actions
        if known and (linked or name in crew):
            task["seconds"] = duration
            task["source"] += f" · {name} 协助 +{speed}%，由 {_minutes(before)} 估为 {_minutes(duration)}"
        elif not known:
            detail += " · 心情待现场核实，暂不缩短工时"
        else:
            detail += " · 仅建议，未授权协助不缩短工时"
        self._record(task, assign, speed, label, detail, hours)
        return [assign]

    def _bed(self, tired, incoming):
        if self.p.growth_dorms:
            from core.planners.workshop_dorm import vacancy

            if room := vacancy(self.data, tired, incoming, self.changed):
                return _assignment("dorm", room, tired)
            self.notes.add(f"{tired} 需休息，没有可核实的空床，保留原住员。")
            return None
        for room, row in sorted(self.rooms.items()):
            if not room.startswith("宿舍") or room in self.changed:
                continue
            occupants = [n for n in row["staff"] if n != incoming]
            replace = ""
            if len(occupants) >= row["limit"]:
                replace = next((n for n in occupants if n not in self.reserved and (self.mood[n] or 0) >= 23), "")
                if not replace:
                    continue
            return _assignment("dorm", room, tired, replace)
        self.notes.add(f"{tired} 需休息，未找到可核实的空床或已休满的替补。")
        return None

    def _productivity(self, name, room):
        chip, skill = staff_skills.factory(self.people[name])
        rate, label = staff_skills.factory(self.people[name], room["product"])
        return chip, rate, skill, label

    def _production_time(self, task, history):
        match = history.get("crew", {}).get((task.get("name"), self.team))
        if match:
            seconds, n = match
            task.update(seconds=seconds * task["count"],
                        source=f"指定站同一班组、同一配方 {n} 次实测，中位耗时 {seconds} 秒/件")

    def factory(self, task, history=None):
        """One seat per period. Never price chips at the record or gold production rate."""
        row = self.rooms.get(self.station)
        if not row:
            self.notes.add(f"{self.station} 布局待核实，未安排制造换班。")
            return []
        product = {"Pure Gold": "赤金", "Battle Record": "作战记录"}.get(row["product"], "原配方")
        if (actual := row.get("efficiency")) is not None:
            self.notes.add(f"{self.station} {product}实测效率 {actual:+g}%，双芯片单独使用同配方实测耗时。")
        if self.manufacturing:
            self._production_time(task, history or {})
            return []
        crew = row["staff"]
        if any(self.mood[n] is None for n in crew):
            self.notes.add(f"{self.station} 在岗心情不全，暂不换班。")
            return []
        before = min(crew, key=lambda n: (self.mood[n] >= 5, self._productivity(n, row)[:2],
                                          self.mood[n], n), default="")
        tired = before and self.mood[before] < (10 if self.p.full_rotation else 5)
        full = len(crew) >= row["limit"]
        replace = before if tired or full else ""
        options = []
        if self.station not in self.changed and (not full or tired or self.p.full_rotation):
            for n, person in self._pool():
                mood = self.mood[n]
                if mood is not None and mood < 10:
                    continue
                chip, rate, *_ = self._productivity(n, row)
                if not tired and crew and not (chip or rate):
                    continue
                if full and not tired and (chip, rate) <= self._productivity(before, row)[:2]:
                    continue
                options.append((n != self.preferred, mood is not None, chip, rate, mood or 0, n))
        hires = []
        if options:
            name = max(options)[-1]
            assign = _assignment("factory", self.station, name, replace, minimum=10)
            hires.append(assign)
            detail = f"接替 {replace}" if replace else "补空位"
            if self.mood[name] is None:
                detail += " · 现场需心情 ≥ 10"
        else:
            name = max((n for n in crew if self.mood[n] >= 5 and not self.people[n]["tired"]),
                       key=lambda n: (self._productivity(n, row)[:2], self.mood[n], n), default="")
            if not name:
                self.notes.add(f"{self.station} 暂无可核实的生产人员，复查心情和换班额度。")
                return []
            assign = _assignment("factory", self.station, name)
            detail = "沿用在岗"
        chip, rate, skill, label = self._productivity(name, row)
        if rate:
            detail += f" · {product} +{rate}%（{label}），不计入双芯片"
        self.manufacturing = name
        self.team = tuple(sorted((set(crew) - {replace}) | {name})) if (
            hires and self.p.growth_staff and self.p.growth_factory
        ) else tuple(sorted(crew))
        self._production_time(task, history or {})
        hours = ceil(task["seconds"] / 3600) if task["seconds"] else None
        self._record(task, assign, chip, skill, detail, hours)
        if hires and tired and (bed := self._bed(replace, name)):
            hires.append(bed)
            self._record(task, bed, 0, "", "换下后休息，恢复情况等下次复扫")
        return hires

    def active(self, task, now):
        """An active countdown already includes the helper. Never accelerate it twice."""
        crew = self.rooms.get("训练室", {}).get("staff", ())
        for name in crew:
            if self.people[name]["duty"] == "协助":
                hours = None
                if task["finish"]:
                    hours = max(0, ceil((local(task["finish"]) - local(now)).total_seconds() / 3600))
                self._record(task, _assignment("assistant", "训练室", name), 0, "",
                             "已在岗，按当前训练倒计时复核，不重复加速", hours)

    def plan(self, timeline, history, now):
        for bucket in timeline:
            for task, room, _ in bucket.get("work", ()):
                if task["status"] == "active":
                    self.active(task, now)
                    continue
                if room == "training":
                    self.train(task, task["name"].split(" · ", 1)[0])
                elif room == "factory":
                    if getattr(self.p, "growth_multi", False):
                        self.notes.add("双芯片岗位由多站排产按实际空闲站和配方安排。")
                    else:
                        self.factory(task, history)

    def actions(self, task):
        for item, row in self.entries:
            if item is task:
                action = f"{row['room']} · {row['name']} · {row['detail']}"
                if row["role"] == "assistant" and row["bonus"]:
                    action += f" · {row['skill']} +{row['bonus']}%"
                yield action

    def describe(self, tasks):
        shifts = []
        wanted = {id(t) for t in tasks}
        for task, row in self.entries:
            if id(task) not in wanted:
                continue
            start = task["start"]
            finish = task["finish"] if row["role"] != "dorm" else None
            shifts.append({**row, "start": start, "finish": finish})
        if shifts:
            self.notes.add("按每小时 1 点向上预留工作心情，休息不预支恢复量，实际状态以复查为准。")
        return {"at": self.data.get("at"), "linked": self.p.growth_staff, "notes": sorted(self.notes),
                "shifts": shifts}

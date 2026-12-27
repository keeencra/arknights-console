"""Closed-loop control for one sealed, locally generated battle. No raw input commands."""

import hashlib
import json
import time

from core.automation import module_calibration, module_field_policy, module_vision
from core.automation.module_interception import Monitor
from core.automation.session import ActionBlocked, run_windows_ocr


def permissions(p):
    return {
        "deploy": p.module_live_deploy,
        "skill": p.module_live_skill,
        "rescue": p.module_live_rescue,
        "interval": p.module_live_interval,
        "stall": p.module_live_stall,
        "limit": p.module_live_limit,
        "rescues": p.module_rescue_limit,
        "tracking": p.module_tracking,
        "confirm": p.module_track_frames,
        "reposition": p.module_reposition,
        "radius": p.module_shift_radius,
        "intercept": p.module_intercept,
        "distance": p.module_intercept_distance,
        "intercept_limit": p.module_intercept_limit,
        "barless": p.module_barless,
        "motion_threshold": p.module_motion_threshold,
        "motion_actions": p.module_motion_actions,
        "moving": p.module_moving_camera,
        "calibrate": p.module_camera_calibration,
        "camera_frames": p.module_camera_frames,
        "view_options": module_calibration.options(p),
        "pan_deploy": p.module_pan_deploy,
        "pan_skill": p.module_pan_skill,
        **module_field_policy.permissions(p),
    }


def controls(p, layout, analysis, rule):
    """Bind order constraints and each position's threat windows during preview."""
    posts = []
    for post in layout.posts:
        op = post.operator
        group = "block" if op.block else "heal" if op.role == "MEDIC" else "fire"
        phases = []
        for part in analysis.get("sections") or analysis["waves"]:
            count = sum(s["count"] for s in part["spawns"] if s["route"] in post.lanes)
            if count:
                phases.append([part["before"], part["before"] + part["count"], count])
        posts.append({"group": group, "core": post.essential, "phases": phases})
        if p.module_tracking:
            posts[-1]["lanes"] = sorted(post.lanes)
    return {
        **permissions(p),
        "posts": posts,
        "dynamic_camera": bool(analysis.get("dynamic_camera")),
        "first": bool(rule.get("first")),
        "max_life": analysis.get("max_life") or 99,
        "max_dp": analysis["max_dp"],
    }


def authorized(p, meta):
    if (meta.get("plan") or {}).get("special") and not p.module_special:
        return False
    policy = (meta.get("plan") or {}).get("live")
    if not policy:
        return not (p.module_live and meta.get("complex"))
    return (
        p.module_live
        and p.module_complex
        and p.module_generate
        and meta.get("complex") is True
        and meta.get("generated") is True
        and meta.get("id") == 0
        and not meta.get("support")
        and not meta.get("preset")
        and not meta.get("replacements")
        and (
            policy.get("view_options") is None
            or module_calibration.valid_options(policy.get("view_options"))
        )
        and all(
            type(policy.get(k)) is type(v) and policy.get(k) == v for k, v in permissions(p).items()
        )
        and module_field_policy.permitted(policy, meta["route"]["stage"])
    )


def valid_report(meta, report, rejected):
    policy = (meta.get("plan") or {}).get("live")
    if not policy or rejected:
        return report is None
    tracked = policy.get("tracking") and policy.get("camera")
    fields = {"frames", "kills", "life", "deployments", "skills", "adjustments", "rescues"}
    if tracked:
        fields.update(("tracked", "warnings", "interceptions", "repositions"))
        if policy.get("barless"):
            fields.add("barless_tracks")
        if policy.get("moving") and policy.get("dynamic_camera"):
            fields.add("camera_pans")
            if policy.get("calibration"):
                fields.update(("camera_locks", "pan_deployments", "pan_skill_checks"))
    if policy.get("field"):
        fields.update(("devices", "cards", "barrier_orders", "barriers"))
        if any(a["kind"] == "assist" for a in policy["field"]):
            fields.add("assists")
    if (
        not isinstance(report, dict)
        or set(report) != fields
        or not all(type(v) is int and 0 <= v <= 2000 for v in report.values())
    ):
        return False
    if not module_field_policy.verify_report(policy, report):
        return False
    if policy.get("calibration"):
        if not tracked or not policy.get("calibrate") or "camera_locks" not in report:
            return False
        if not (
            report["camera_locks"] <= report["frames"]
            and report["pan_deployments"] <= (report["deployments"] if policy["pan_deploy"] else 0)
            and report["pan_skill_checks"]
            <= (report["frames"] if policy["pan_skill"] and report["skills"] else 0)
            and (
                report["camera_locks"]
                or not (report["deployments"] or report["skills"] or report.get("devices"))
            )
        ):
            return False
    dynamic = bool(policy["deploy"] or policy["skill"] or policy.get("field"))
    if tracked:
        intercepts, changes = report["interceptions"], report["repositions"]
        if not (
            intercepts <= report["warnings"] <= report["tracked"]
            and report.get("barless_tracks", 0) <= report["tracked"]
            and report.get("camera_pans", 0) <= report["frames"]
            and (not report["tracked"] or report["frames"] >= policy["confirm"])
            and intercepts <= (policy["intercept_limit"] if policy["intercept"] else 0)
            and changes <= (report["deployments"] if policy["reposition"] else 0)
            and changes <= sum(bool(post.get("alternatives")) for post in policy["posts"])
            and report["rescues"] + max(changes, intercepts) <= report["adjustments"]
        ):
            return False
    return (
        report["kills"] <= meta["enemy_total"]
        and report["life"] <= policy["max_life"]
        and bool(report["frames"]) == bool(report["life"])
        and (report["frames"] or not any(report.values()))
        and report["deployments"] <= len(policy["posts"])
        and report["skills"] <= len(meta["plan"]["skills"])
        and report["rescues"] <= report["adjustments"] <= policy["limit"]
        and (policy["deploy"] or policy["skill"] or not report["adjustments"])
        and report["rescues"] <= (policy["rescues"] if policy["rescue"] else 0)
        and (dynamic or not any(report[k] for k in ("deployments", "skills", "adjustments")))
        and (not report["adjustments"] or report["frames"] >= 2)
    )


class Director:
    """Plan one next step from consecutive observations, preserving mission constraints."""

    def __init__(self, stage, meta, data, p):
        if (
            not authorized(p, meta)
            or not p.module_live
            or hashlib.sha256(data).hexdigest() != meta["sha256"]
            or meta["route"]["stage"] != stage
        ):
            raise ActionBlocked("实战调整授权或演练内容已变化。")
        self.stage = stage
        self.meta = meta
        self.total = meta["enemy_total"]
        self.policy = meta["plan"]["live"]
        self.posts = self.policy["posts"]
        self.dynamic = bool(
            self.policy["deploy"] or self.policy["skill"] or self.policy.get("field")
        )
        self.interval = self.policy["interval"] / 1000
        self.job = json.loads(data)
        self.moves = [a for a in self.job["actions"] if a["type"] == "Deploy"]
        self.gates = dict(meta["plan"]["skills"])
        self.names = [m["name"] for m in self.moves]
        if (
            self.job["stage_name"] != stage
            or not 1 <= len(self.posts) == len(self.moves) <= 12
            or len(set(self.names)) != len(self.moves)
            or not self.gates.keys() <= set(self.names)
            or any(m.get("costs", 0) <= 0 for m in self.moves)
        ):
            raise ActionBlocked("作业的部署与技能条件不完整。")
        self.placed = set()
        self.opened = set()
        self.frames = self.adjustments = self.rescues = 0
        self.last = self.previous = None
        self.progress = self.last_skill = self.last_adjust = -100.0
        self.leak_until = -1.0
        self.payment = None
        self.last_log = -100.0
        special = meta["plan"].get("special") or {}
        self.alternate = special.get("hud_min") or None
        self.monitor = (
            Monitor(stage, meta, self.policy)
            if self.policy["tracking"] and self.policy.get("camera")
            else None
        )
        self.field = (
            module_field_policy.create(stage, meta, self.job, p, self.moves)
            if self.policy.get("field")
            else None
        )
        if self.policy.get("dynamic_camera") and (
            not self.monitor or self.policy["calibrate"] and not self.monitor.geometry
        ):
            # Without registration leave the submitted job untouched.
            self.dynamic = False

    def verify_view(self, maa_dir):
        """Check again after the worker loads its resources, before starting the job."""
        if (
            self.policy["calibrate"]
            and self.policy.get("dynamic_camera")
            and not self.policy.get("calibration")
        ):
            raise ActionBlocked("缺少已核对的移动镜头地图，不能启动本场作业。")
        if not (self.monitor or self.field):
            return
        from core.automation import module_forecast, module_tracking
        from core.services.combat_stats import forecasts

        record = forecasts()[self.stage]
        try:
            level = module_forecast.verify_map(self.stage, record, maa_dir)
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            raise ActionBlocked("无法复核本关地图、场地视角或格高，请重新演练。") from exc
        view = module_tracking.camera(level) if level else None
        if not view or (self.monitor and view != self.policy["camera"]):
            raise ActionBlocked("追踪视角已变化，请重新演练。")
        if (
            self.policy.get("calibration")
            and module_calibration.geometry(level) != self.policy["calibration"]
        ):
            raise ActionBlocked("部署视角或格位高度发生变化，请重新演练。")
        if self.field and (
            view != self.policy["field_camera"]
            or [level["width"], level["height"]] != self.policy["field_size"]
            or [
                level["tiles"][y][x].get("heightType", 0)
                for x, y in (r["location"] for r in self.policy["field"])
            ]
            != self.policy["field_heights"]
        ):
            raise ActionBlocked("场地视角或目标格高度已变化，请重新演练。")

    def worker_plan(self):
        # Indexes only cross the pipe. The worker independently binds them to these positions.
        return {
            "stage": self.stage,
            "moves": self.moves,
            "skills": [i for i, n in enumerate(self.names) if n in self.gates],
            "first": self.policy["first"],
            "deploy": self.policy["deploy"],
            "alternatives": [
                [
                    {"location": a["location"], "direction": a["direction"]}
                    for a in post.get("alternatives", ())
                ]
                for post in self.posts
            ]
            if self.monitor and self.policy["reposition"]
            else [],
            "radius": self.policy["radius"],
            **(
                {"view_options": self.policy["view_options"]}
                if self.policy.get("calibration") and self.policy.get("view_options")
                else {}
            ),
            **(
                {
                    key: self.policy[key]
                    for key in ("calibration", "pan_deploy", "pan_skill", "pan_device")
                }
                if self.policy.get("calibration")
                else {}
            ),
            **(
                {key: self.policy[key] for key in ("field", "field_size", "field_limit")}
                if self.field
                else {}
            ),
        }

    def opening(self):
        # Copilot owns formation and battle entry. It must finish before SingleStep starts.
        return {**self.job, "actions": [{"type": "Output"}]}

    def summary(self):
        return {
            "frames": self.frames,
            "kills": self.last.kills if self.last else 0,
            "life": self.last.life if self.last else 0,
            "deployments": len(self.placed),
            "skills": len(self.opened),
            "adjustments": self.adjustments,
            "rescues": self.rescues,
            **(self.monitor.summary() if self.monitor else {}),
            **(self.field.summary() if self.field else {}),
        }

    def _invalidate(self):
        self.previous = None
        if self.monitor:
            self.monitor.reset()
        if self.field:
            self.field.reset()

    def sample(self, session, frame, now, ocr=run_windows_ocr):
        hud = module_vision.read(
            frame, self.stage, self.total, ocr=ocr, alternate_total=self.alternate
        )
        if hud is None or hud.life > self.policy["max_life"] or hud.dp > self.policy["max_dp"]:
            self._invalidate()
            return None
        if self.last and (
            hud.kills < self.last.kills
            or hud.life > self.last.life
            or hud.actual_total != self.last.actual_total
        ):
            self._invalidate()
            return None
        previous, self.previous = self.previous, hud
        if (
            not previous
            or hud.kills < previous.kills
            or previous.life != hud.life
            or hud.actual_total != previous.actual_total
        ):
            if self.monitor:
                self.monitor.reset()
            if self.field:
                self.field.reset()
            return None
        if self.last is None or self.last.kills != hud.kills:
            self.progress = now
        if self.last is not None and hud.life < self.last.life:
            session.log(f"{self.stage} 已连续核实生命从 {self.last.life} 降至 {hud.life}。")
            if self.policy["rescue"] and self.rescues < self.policy["rescues"]:
                self.leak_until = now + 10
        self.frames += 1
        self.last = hud
        total = hud.actual_total or self.total
        if self.monitor:
            self.monitor.observe(frame.image, now, session)
        if now - self.last_log >= 10:
            extra = ""
            if self.monitor:
                tracks = self.monitor.tracks
                extra = f" · 跟踪 {len(tracks)} 条轨迹"
                if self.policy["barless"]:
                    extra += f"（无血条 {sum(t.barless for t in tracks)}）"
            session.log(
                f"{self.stage} 实战 · 歼敌 {hud.kills}/{total} · 费用 {hud.dp} · 生命 {hud.life}{extra}"
            )
            self.last_log = now
        if not self.dynamic:
            return None
        # MAA completing an action does not prove the deployment landed. Require
        # a corresponding drop in DP before asking for any subsequent input.
        if self.payment:
            old, price, sent = self.payment
            if now - sent > 10:
                raise ActionBlocked("未能核实部署后的费用下降，保留本场待核实记录。")
            if max(previous.dp, hud.dp) > old - max(1, price // 2):
                return None
            self.payment = None
        dp = min(hud.dp, previous.dp)
        if self.monitor and not self.monitor.ready():
            return None
        shift = self.monitor.shift if self.monitor and self.monitor.geometry else 0
        if self.field and self.field.pending is not None:
            self.field.sample(frame, hud, dp, now, session, enabled=False, offset=shift)
            return None
        if hud.kills >= total:
            return None
        command = self._next(hud.kills, dp, now)
        if command and command[0] == "skill" and self.monitor and self.monitor.geometry:
            # A skill check can take several frames. Recheck the camera between owners.
            owner = min(command[1], key=lambda i: self.monitor.checked.get(i, -1))
            command = ("skill", [owner], command[2])
        if self.field and (shift in (0, module_calibration.ORIGIN) or self.policy["pan_device"]):
            # Never delay an affordable deployment or a time-critical rescue.
            enabled = (not self.policy["first"] or bool(self.placed)) and (
                command is None or command[0] == "skill" and command[2] == "plan"
            )
            field = self.field.sample(
                frame, hud, dp, now, session, enabled=enabled, ocr=ocr, offset=shift
            )
            if field:
                return field
        return command

    def _pressure(self, i, kills):
        return max(
            (count for start, end, count in self.posts[i]["phases"] if start <= kills < end),
            default=0,
        )

    def _next(self, kills, dp, now):
        pending = [i for i in range(len(self.moves)) if i not in self.placed]
        first = pending[0] if pending else None
        fixed = self.policy["first"] and not self.placed
        can = self.adjustments < self.policy["limit"] and not fixed
        leak = can and now <= self.leak_until
        stalled = now - max(self.progress, self.last_adjust) >= self.policy["stall"]
        affordable = [i for i in pending if self.moves[i]["costs"] <= dp]
        skillable = sorted(i for i in self.placed if self.names[i] in self.gates)
        candidates = affordable
        if self.monitor and self.monitor.geometry:

            def visible(i):
                return self.monitor.visible(self.moves[i]["location"], deploy=True)

            affordable = [i for i in candidates if visible(i)]
            skillable = [
                i
                for i in skillable
                if self.monitor.visible(
                    self.monitor.shifted.get(i, self.moves[i])["location"], deploy=False
                )
            ]
        ready = first in affordable
        normal = [i for i in skillable if kills >= self.gates[self.names[i]] or i in self.opened]
        advanced = [i for i in skillable if i not in normal and self._pressure(i, kills)]
        if can and self.monitor and not leak:
            command = self.monitor.choose(self, now, candidates, skillable, first)
            if command:
                return command
        if can and self.policy["deploy"] and affordable:
            if not leak and not stalled:
                # Await expensive essential positions before optional reinforcements.
                affordable = [
                    i for i in affordable if self.posts[i]["core"] == self.posts[first]["core"]
                ]
            if affordable:

                def rank(i):
                    post = self.posts[i]
                    preferred = "block" if leak else "fire"
                    return (
                        not post["core"] and not leak,
                        post["group"] != preferred if leak or stalled else False,
                        -self._pressure(i, kills),
                        self.moves[i]["costs"],
                        i,
                    )

                best = min(affordable, key=rank)
                if leak or stalled and best != first or not ready:
                    return ("deploy", [best], "rescue" if leak else "stall" if stalled else "dp")
        if can and self.policy["skill"] and skillable:
            if leak:
                return ("skill", skillable, "rescue")
            if stalled and (advanced or now - self.last_skill >= 1.5):
                return ("skill", sorted(set(normal + advanced)) or skillable, "stall")
            # The next high-pressure segment may already be on screen. Bring a
            # gated skill forward a little only for the lanes it can reach.
            early = [i for i in advanced if 0 < self.gates[self.names[i]] - kills <= 2]
            if early:
                return ("skill", normal + early, "pressure")
        if ready:
            return ("deploy", [first], "plan")
        if normal and now - self.last_skill >= 2:
            return ("skill", normal, "plan")
        return None

    def accepted(self, session, command, now):
        kind, indices, reason = command
        if kind == "field":
            self.field.accepted(session, command, now)
            self._invalidate()
            return
        if self.monitor:
            self.monitor.accepted(session, self, command, now)
        if kind in ("deploy", "position"):
            i = indices[0]
            self.placed.add(i)
            if self.field:
                self.field.deployed(i, now)
            self._invalidate()
            self.payment = (self.last.dp, self.moves[i]["costs"], now)
            indices = [i]
        else:
            self.opened.update(indices)
            self.last_skill = now
        if reason != "plan":
            self.adjustments += 1
            self.last_adjust = now
            if reason == "rescue":
                self.leak_until = -1.0
                self.rescues += 1
            why = {
                "rescue": "生命下降补救",
                "stall": "歼敌停滞",
                "dp": "调整费用顺序",
                "pressure": "高压段提前",
                "intercept": "漏怪提前拦截",
                "shift": "根据轨迹调整位置",
            }[reason]
            action = "检查就绪技能" if kind == "skill" else "部署"
            session.log(
                f"{self.stage} {why} · 已下达{action} · "
                + "、".join(self.names[i] for i in indices)
            )

    def follow(self, pipe, session, expect):
        """One owner at a time. Observation alone leaves the original Copilot job intact."""
        from core.automation.module_reader import battle_reader

        with battle_reader() as reader:
            self._loop(pipe, session, expect, reader)

    def _loop(self, pipe, session, expect, reader):
        deadline = time.monotonic() + 900
        next_read = 0
        if self.dynamic:
            expect(pipe, b"battle", session, 180)
        seen = time.monotonic()
        while time.monotonic() < deadline:
            session.check()
            if not session.pending or not authorized(session.account.autopilot.daily, self.meta):
                raise ActionBlocked("本场作战授权已变化。")
            if pipe.poll(0):
                expect(pipe, b"finished", session, 2)
                if self.dynamic:
                    raise ActionBlocked("实战进程提前退出。")
                return
            now = time.monotonic()
            if now < next_read:
                session.wait(min(0.25, next_read - now))
                continue
            frame = session.capture(battle_reader=reader)
            confirming = self.field and self.field.pending is not None
            next_read = now + (min(0.3, self.interval) if confirming else self.interval)
            if module_vision.end(frame, self.stage):
                if self.field:
                    self.field.finish()
                if self.dynamic:
                    pipe.send_bytes(b"done")
                expect(pipe, b"finished", session, 30)
                return
            before = self.frames
            command = self.sample(session, frame, time.monotonic(), reader)
            if self.frames > before:
                seen = time.monotonic()
            if not self.dynamic:
                continue
            if time.monotonic() - seen > 20:
                raise ActionBlocked("无法持续核实实战画面，暂停本场操作并保留待核实记录。")
            if command:
                session.check()
                fresh = session.adapter.capture_screen()
                if (
                    not module_vision.unchanged(frame, fresh)
                    or self.monitor
                    and not self.monitor.fresh(fresh)
                    or command[0] == "field"
                    and not self.field.fresh(fresh)
                ):
                    self._invalidate()
                    continue
                session.check()
                if time.monotonic() - now > 4:
                    raise ActionBlocked("战斗画面识别耗时过长，停止下达指令。")
                kind, indices, _ = command
                packet = {"deploy": b"D", "position": b"P", "skill": b"S", "field": b"F"}[
                    kind
                ] + bytes(indices)
                pipe.send_bytes(self.monitor.packet(packet) if self.monitor else packet)
                expect(pipe, b"step", session, 15)
                self.accepted(session, command, time.monotonic())
                if kind == "field":
                    # Recheck the debit promptly even with a slow normal sampling interval.
                    next_read = min(next_read, time.monotonic() + 0.3)
        raise ActionBlocked("战斗画面监控超时，请核实本场结果。")

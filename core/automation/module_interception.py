"""Select only reviewed moves in response to consecutive, projected enemy observations."""

from core.automation import module_calibration as cal
from core.automation.session import ActionBlocked


def _vision_options(policy):
    return {
        "barless": policy.get("barless", False),
        "moving": bool(policy.get("moving") and policy.get("dynamic_camera")),
    }


def bind_tracking(policy, analysis, level):
    from core.automation import module_calibration, module_tracking

    camera = module_tracking.camera(level) if level else None
    policy["dynamic_camera"] = bool(analysis.get("dynamic_camera"))
    if camera and module_tracking.supported(analysis, camera=camera, **_vision_options(policy)):
        policy["camera"] = camera
    else:
        policy["camera"] = None
    if policy.get("calibrate") and policy["dynamic_camera"] and policy["camera"]:
        policy["calibration"] = module_calibration.geometry(level)


def _tracker(stage, meta, policy):
    from core.automation import module_jobs, module_tracking
    from core.services.combat_stats import forecasts

    record = forecasts().get(stage)
    camera = policy["camera"]
    if (
        not record
        or module_jobs.digest(record) != meta.get("forecast")
        or bool(record["analysis"].get("dynamic_camera")) != policy.get("dynamic_camera", False)
        or not module_tracking.supported(
            record["analysis"], camera=camera, **_vision_options(policy)
        )
    ):
        raise ActionBlocked("无法核对追踪所需的路线和地图视角。")
    return module_tracking.Tracker(
        record["analysis"],
        camera=camera,
        confirm=policy["confirm"],
        distance=policy["distance"],
        motion_threshold=policy["motion_threshold"],
        extended=bool(policy.get("calibration") and policy.get("view_options")),
        **_vision_options(policy),
    )


def _reachable(track, post, location, area):
    """The enemy must pass the tile or the operator's firing arc before reaching the goal."""
    if post["group"] == "heal" or track.air and not post["air"]:
        return None
    if not track.air and post["group"] == "block" and tuple(location) in track.ahead:
        return (0, track.ahead.index(tuple(location)))
    cells = {tuple(c) for c in area}
    for distance, point in enumerate(track.ahead):
        if point in cells:
            return (1, distance)
    return None


class Monitor:
    def __init__(self, stage, meta, policy):
        self.policy = policy
        self.tracker = _tracker(stage, meta, policy)
        self.tracks = []
        self.seen = set()
        self.barless = set()
        self.moving = _vision_options(policy)["moving"]
        self.geometry = policy.get("calibration") if self.moving else None
        self.options = policy.get("view_options") if self.geometry else None
        self.shift = None
        self.locks = self.pan_deployments = self.pan_skill_checks = 0
        self.checked = {}
        self.camera_state = None
        self.warned = set()
        self.intercepted = set()
        self.shifted = {}
        self.trigger = None
        self.cooldown = -1.0

    def summary(self):
        return {
            "tracked": len(self.seen),
            "warnings": len(self.warned),
            "interceptions": len(self.intercepted),
            "repositions": len(self.shifted),
            **({"barless_tracks": len(self.barless)} if self.policy["barless"] else {}),
            **({"camera_pans": self.tracker.pan_count} if self.moving else {}),
            **(
                {
                    "camera_locks": self.locks,
                    "pan_deployments": self.pan_deployments,
                    "pan_skill_checks": self.pan_skill_checks,
                }
                if self.geometry
                else {}
            ),
        }

    def reset(self):
        self.tracker.reset()
        self.shift = None
        self.tracks = []
        self.trigger = None

    def observe(self, image, now, session):
        self.trigger = None
        self.tracks = sorted(self.tracker.observe(image, now), key=lambda t: (t.remaining, t.id))
        if self.moving:
            if self.geometry:
                frames = self.policy["camera_frames"]
                if self.options:
                    measured = self.tracker.calibrated_pose(frames)
                    shift = measured if cal.allowed_pose(self.options, measured) else None
                else:
                    shift = self.tracker.calibrated_shift(frames)
                if shift is not None and shift != self.shift:
                    self.locks += 1
                self.shift = shift
                state = (
                    "校准中，暂停下令"
                    if shift is None
                    else "已校准 · "
                    + self._description()
                    + (
                        " · 仅预警"
                        if not self.at_origin()
                        and not (
                            self.policy["pan_skill"]
                            or self.policy["pan_deploy"]
                            or self.policy["pan_device"]
                        )
                        else ""
                    )
                )
            else:
                state = (
                    "基准视角"
                    if self.at_origin()
                    else (
                        "镜头已移动，仅跟踪与预警"
                        if self.tracker.camera_valid
                        else "镜头位置待确认，暂停下令"
                    )
                )
            if self.camera_state != state:
                self.camera_state = state
                session.log("战场视角 · " + state)
        for track in self.tracks:
            self.seen.add(track.id)
            if track.barless:
                self.barless.add(track.id)
            if track.warning and track.id not in self.warned:
                self.warned.add(track.id)
                label = "无血条移动轨迹" if track.barless else "敌人轨迹"
                session.log(
                    f"{label} {track.id} 正接近防守点，沿路线还剩约 {track.remaining:.1f} 格。"
                )

    def _description(self):
        if self.options:
            dx, dy, z = self.shift
            return f"横移 {dx:+.2f} 格 · 纵移 {dy:+.2f} 格 · 缩放 {z:.1%}"
        return f"横移 {self.shift:+d} 格"

    def at_origin(self):
        if self.geometry:
            return self.shift in (0, cal.ORIGIN)
        return not self.moving or self.tracker.camera_valid and not self.tracker.camera_shifted

    def ready(self):
        return self.shift is not None if self.geometry else self.at_origin()

    def visible(self, location, *, deploy):
        if not self.geometry:
            return self.at_origin()
        if (
            self.shift is None
            or not self.at_origin()
            and not self.policy["pan_deploy" if deploy else "pan_skill"]
        ):
            return False
        if self.options:
            return cal.approved(self.geometry, self.options, location, self.shift, deploy=deploy)
        return cal.equivalent(self.geometry, location, self.shift, deploy=deploy) is not None

    def packet(self, packet):
        if not self.geometry:
            return packet
        from core.automation.module_steps import calibrated_packet, view_packet

        return (
            view_packet(packet, self.shift)
            if self.options
            else calibrated_packet(packet, self.shift)
        )

    def fresh(self, image):
        if self.geometry:
            check = self.tracker.pose_fresh if self.options else self.tracker.calibrated_fresh
            if self.shift is None or not check(image, self.shift, self.policy["camera_frames"]):
                return False
        elif self.moving and not self.tracker.camera_fresh(image):
            return False
        return self.trigger is None or not self.tracker.stale(image, self.trigger)

    def choose(self, director, now, affordable, skillable, first):
        p = self.policy
        if now < self.cooldown or not self.ready():
            return None
        for t in self.tracks:
            if t.barless and not p["motion_actions"]:
                continue
            if not t.incoming or not t.ahead or not t.routes or t.id in self.intercepted:
                continue
            urgent = t.warning and p["intercept"] and len(self.intercepted) < p["intercept_limit"]
            if not urgent and not p["reposition"]:
                continue
            options = []
            if p["deploy"]:
                for i in affordable:
                    post = director.posts[i]
                    if not urgent and i != first:
                        continue
                    move = director.moves[i]
                    base = None
                    if set(t.routes).intersection(post["lanes"]) and self.visible(
                        move["location"], deploy=True
                    ):
                        base = _reachable(t, post, move["location"], post["coverage"])
                        if base and urgent:
                            options.append((base, 0, i, -1))
                    if not p["reposition"]:
                        continue
                    for j, alt in enumerate(post.get("alternatives", ())):
                        if not self.visible(alt["location"], deploy=True):
                            continue
                        if not set(t.routes).intersection(alt["lanes"]):
                            continue
                        if any(alt["location"] == m["location"] for m in director.moves):
                            continue
                        if any(alt["location"] == m["location"] for m in self.shifted.values()):
                            continue
                        rank = _reachable(t, post, alt["location"], alt["coverage"])
                        if rank and (not base or rank < base):
                            options.append((rank, 1, i, j))
            if options:
                _, _, i, j = min(options)
                # Never spend an intervention to displace an equally good
                # blocker who is next in the reviewed order.
                if i == first and j == -1:
                    return "deploy", [i], "plan"
                self.trigger = t.id
                reason = "intercept" if urgent else "shift"
                if j >= 0:
                    return "position", [i, j], reason
                return "deploy", [i], reason
            if urgent and p["skill"] and now - director.last_skill >= 1.5:
                for i in skillable:
                    post = director.posts[i]
                    tile = self.shifted.get(i, post)
                    if not set(t.routes).intersection(tile["lanes"]):
                        continue
                    point = tile.get("location", director.moves[i]["location"])
                    if _reachable(t, post, point, tile["coverage"]):
                        self.trigger = t.id
                        return "skill", [i], "intercept"
        return None

    def accepted(self, session, director, command, now):
        kind, ids, reason = command
        if self.geometry:
            if kind == "skill":
                self.checked[ids[0]] = now
                if not self.at_origin():
                    self.pan_skill_checks += 1
            elif not self.at_origin() and kind in ("deploy", "position"):
                self.pan_deployments += 1
            if not self.at_origin():
                action = "技能就绪检查" if kind == "skill" else "部署"
                session.log(
                    f"镜头{self._description()} · {director.names[ids[0]]} · 已下达{action}"
                )
        if reason not in ("intercept", "shift"):
            return
        if reason == "intercept":
            self.intercepted.add(self.trigger)
        detail = ""
        if kind == "position":
            i, j = ids
            tile = director.posts[i]["alternatives"][j]
            self.shifted[i] = tile
            detail = f" · {director.names[i]} 改用 {tile['location']} 朝 {tile['direction']}"
        session.log(f"本次指令针对轨迹 {self.trigger}{detail}")
        self.cooldown = now + 2
        self.trigger = None

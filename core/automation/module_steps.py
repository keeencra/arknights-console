"""Native worker side of a live battle. Accept only indexes into one frozen formation."""

import ctypes
import json
import queue
import re
import struct
import time

from core.automation import module_calibration as cal

# Both formats carry a measured view and a reviewed action index, never a click point.
_SHIFT_ZERO = 32
_SHIFT_TIMEOUT = 3.0
_POSE = struct.Struct(">hhH")  # signed hundredths of a tile and unsigned thousandths of scale
_INDIRECT = ("assist", "barrier")
_COIL = "trap_019_electric"
_MINE = "trap_270_spawnp"


def _check_calibrated_step(packet, shift):
    if (
        type(shift) is not int
        or not -_SHIFT_ZERO < shift < _SHIFT_ZERO
        or not isinstance(packet, bytes)
        or packet[:1] not in (b"D", b"P", b"S", b"F")
        or len(packet) != (3 if packet[:1] == b"P" else 2)
    ):
        raise RuntimeError("校准指令缺少位移或单个有效的目标。")


def calibrated_packet(packet: bytes, shift: int) -> bytes:
    """Attach the current horizontal offset to a single approved step."""
    _check_calibrated_step(packet, shift)
    return b"C" + bytes([shift + _SHIFT_ZERO]) + packet


def view_packet(packet: bytes, pose: tuple) -> bytes:
    """Encode a single step without silently rounding an unverified measurement."""
    _check_calibrated_step(packet, 0)
    if (
        not isinstance(pose, tuple)
        or len(pose) != 3
        or any(type(v) not in (int, float) for v in pose)
        or not (-31 <= pose[0] <= 31 and -4 <= pose[1] <= 4 and 0.7 <= pose[2] <= 1.3)
    ):
        raise RuntimeError("移动镜头测量值超出范围。")
    units = (100, 100, 1000)
    values = [round(v * n) for v, n in zip(pose, units, strict=True)]
    if any(v / n != p for v, n, p in zip(values, units, pose, strict=True)):
        raise RuntimeError("移动镜头测量值精度不符。")
    return b"V" + _POSE.pack(*values) + packet


def _view_step(packet, options):
    if not isinstance(packet, bytes) or not packet.startswith(b"V") or len(packet) not in (9, 10):
        raise RuntimeError("本场作战必须使用完整的镜头测量指令。")
    dx, dy, zoom = _POSE.unpack_from(packet, 1)
    pose = (dx / 100, dy / 100, zoom / 1000)
    step = packet[1 + _POSE.size :]
    _check_calibrated_step(step, 0)
    if not cal.allowed_pose(options, pose):
        raise RuntimeError("镜头测量值超出本场授权。")
    return step, pose


class FieldOrders:
    """Independently bind each short field packet to one reviewed target, once."""

    def __init__(self, plan):
        self.rows = plan.get("field", [])
        self.used = set()
        self.aliases = {}
        if not self.rows:
            return
        from core.automation import module_field_plan

        moves = plan["moves"]
        size = plan.get("field_size")
        limit = plan.get("field_limit")
        if (
            type(limit) is not int
            or not isinstance(self.rows, list)
            or not 1 <= len(self.rows) <= limit <= 12
            or any(not isinstance(row, dict) for row in self.rows)
            or not isinstance(size, list)
            or len(size) != 2
            or any(type(n) is not int or not 1 <= n <= 32 for n in size)
        ):
            raise RuntimeError("场地操作数量或地图尺寸无效。")
        occupied = {tuple(m["location"]) for m in moves}
        for group in plan.get("alternatives") or ():
            occupied.update(tuple(m["location"]) for m in group)
        catalog = {item["id"]: item for item in module_field_plan.catalog()}
        for i, row in enumerate(self.rows):
            xy, name = row.get("location"), row.get("name")
            costs, kills = row.get("costs"), row.get("kills")
            seconds, target = row.get("seconds", 0), row.get("target")
            kind, code = row.get("kind"), row.get("id")
            if (
                not isinstance(xy, list)
                or len(xy) != 2
                or any(type(n) is not int or not 0 <= n < s for n, s in zip(xy, size, strict=True))
                or tuple(xy) in occupied
                or not isinstance(code, str)
                or not re.fullmatch(r"trap_\d{3}_[A-Za-z0-9_]+", code)
                or not isinstance(name, str)
                or not 1 <= len(name) <= 64
                or not name.isprintable()
                or type(costs) is not int
                or not 0 <= costs <= 99
                or type(kills) is not int
                or not 0 <= kills <= 999
                or type(seconds) is not int
                or not 0 <= seconds <= 900
                or target is not None
                and (type(target) is not int or not 0 <= target < len(moves))
            ):
                raise RuntimeError("场地目标超出地图、格位冲突或条件无效。")
            occupied.add(tuple(xy))
            if code not in catalog or kind not in catalog[code]["kinds"]:
                raise RuntimeError("场地目标与已核准的操作类型不符。")
            pan = row.get("pan", 0)
            if (
                type(pan) is not int
                or pan
                and (
                    pan != 18
                    or kind != "device"
                    or code != _MINE
                    or tuple(xy) not in ((22, 6), (26, 3))
                )
            ):
                raise RuntimeError("场地目标未匹配已核准的矿道视角。")
            if "requires_field" in row:
                previous = row["requires_field"]
                if (
                    code != _COIL
                    or kind != "card"
                    or type(previous) is not int
                    or not 0 <= previous < i
                    or self.rows[previous]["kind"] != "card"
                    or self.rows[previous]["id"] != code
                    or self.rows[previous]["name"] != name
                    or "requires_field" in self.rows[previous]
                    or any(r.get("requires_field") == previous for r in self.rows[:i])
                ):
                    raise RuntimeError("装置卡配对关系与演练不符。")
            if kind in _INDIRECT:
                actor = row.get("actor")
                if (
                    row.get("action") != "Deploy"
                    or target is not None
                    or type(actor) is not int
                    or not 0 <= actor < len(moves)
                    or name != moves[actor]["name"]
                ):
                    raise RuntimeError("拆障与机关协作只能由演练指定的干员负责。")
            elif name != catalog[code]["name"] or any(m["name"] == name for m in moves):
                raise RuntimeError("手动机关或装置卡名称与名录不符或与干员冲突。")
            elif (
                kind == "device"
                and row.get("action") == "Skill"
                or (
                    kind == "card"
                    and row.get("action") == "Deploy"
                    and row.get("direction") in ("None", "Left", "Right", "Up", "Down")
                )
            ):
                continue
            else:
                raise RuntimeError("无效的场地操作。")

    def actions(self, indices, placed, *, shift=0):
        if len(indices) != 1 or indices[0] >= len(self.rows) or indices[0] in self.used:
            raise RuntimeError("场地指令重复或不在预审列表。")
        i = indices[0]
        row = self.rows[i]
        if type(shift) is not int or shift != row.get("pan", 0) or shift and i not in self.aliases:
            raise RuntimeError("场地指令与当前校准视角不符。")
        if "requires_field" in row and row["requires_field"] not in self.used:
            raise RuntimeError("成对装置的前一张卡尚未部署。")
        if row.get("target") is not None and row["target"] not in placed:
            raise RuntimeError("装置的目标干员还未部署。")
        if row["kind"] in _INDIRECT:
            raise RuntimeError("拆障与机关协作目标不可直接点按或撤退。")
        self.used.add(i)
        # SingleStep ignores do_action's return value. A chain receipt only
        # acknowledges dispatch; Field independently checks the game screen.
        if row["kind"] == "device":
            tile = self.aliases[i] if shift else row["location"]
            return [{"type": "Skill", "location": tile, "timeout": 1000}]
        return [
            {
                "type": "Deploy",
                "role": "Drone",
                "name": row["name"],
                "location": row["location"],
                "direction": row["direction"],
                "costs": row["costs"],
            }
        ]


class Orders:
    def __init__(self, plan):
        self.moves = plan["moves"]
        self.skills = set(plan["skills"])
        self.fixed = plan["first"]
        self.reorder = plan["deploy"]
        self.alternatives = plan.get("alternatives") or []
        self.radius = plan.get("radius", 0)
        self.locations = [move["location"] for move in self.moves]
        self.placed = set()
        self.field = FieldOrders(plan)
        self.calibration = plan.get("calibration")
        self.options = plan.get("view_options")
        self.pose = None
        self.pan_device = plan.get("pan_device", False)
        if (
            type(self.pan_device) is not bool
            or self.pan_device
            and (plan.get("stage") != "16-16" or self.calibration is None)
        ):
            raise RuntimeError("移动视角机关未授权或关卡不符。")
        if not self.pan_device and any(row.get("pan", 0) for row in self.field.rows):
            raise RuntimeError("未授权镜头移动后的矿道操作。")
        if any(key in plan for key in ("calibration", "pan_deploy", "pan_skill", "view_options")):
            if (
                not cal.valid(self.calibration)
                or (self.field.rows and plan["field_size"] != self.calibration["size"])
                or type(plan.get("pan_deploy")) is not bool
                or type(plan.get("pan_skill")) is not bool
                or "view_options" in plan
                and (
                    plan.get("stage") != "16-16"
                    or self.calibration["size"] != [30, 8]
                    or not cal.valid_options(self.options)
                )
            ):
                raise RuntimeError("移动镜头缺少有效的地图、视角或独立授权。")
            self.pan_deploy = plan["pan_deploy"]
            self.pan_skill = plan["pan_skill"]
            self._check_devices()

    def _check_devices(self):
        for i, row in enumerate(self.field.rows):
            if row["kind"] in _INDIRECT:
                continue
            if row["kind"] != "device":
                raise RuntimeError("移动镜头下只允许操作已核准的机关。")
            shift = row.get("pan", 0)
            nominal = (shift, 0, 1) if self.options else shift
            tile = self._location(row["location"], nominal, deploy=False)
            if shift:
                self.field.aliases[i] = tile

    def _location(self, world, shift, *, deploy):
        if self.calibration is None:
            return world
        if self.options:
            if not cal.approved(self.calibration, self.options, world, shift, deploy=deploy):
                raise RuntimeError("当前视角的目标格不可见或校正未获授权。")
            return world

        # SingleStep starts every chain on the original view. Validate the
        # projected tile for the current action, not the old deployment view.
        tile = cal.equivalent(self.calibration, world, shift, deploy=deploy)
        if tile is None:
            raise RuntimeError("校准后的目标格不可见或与地图高度不符。")
        return tile

    def actions(self, packet):
        shift = 0
        if self.options:
            packet, self.pose = _view_step(packet, self.options)
            shift = self.pose
        elif self.calibration is not None:
            if len(packet) < 2 or packet[:1] != b"C":
                raise RuntimeError("本场作战必须使用已校准的指令。")
            shift = packet[1] - _SHIFT_ZERO
            packet = packet[2:]
            _check_calibrated_step(packet, shift)
        if self.calibration is not None:
            grant = {b"S": self.pan_skill, b"F": self.pan_device}.get(packet[:1], self.pan_deploy)
            if shift not in (0, cal.ORIGIN) and not grant:
                raise RuntimeError("未授权在镜头偏移后执行该指令。")
        kind, indices = packet[:1], list(packet[1:])
        if kind == b"F":
            if self.fixed and not self.placed:
                raise RuntimeError("指定首发前不允许操作场地。")
            if self.options:
                if indices[0] >= len(self.field.rows):
                    raise RuntimeError("场地指令不在预审列表。")
                row = self.field.rows[indices[0]]
                shift = row.get("pan", 0)
                if (shift and abs(self.pose[0] - shift) > 1) or (
                    not shift and self.pose != cal.ORIGIN
                ):
                    raise RuntimeError("场地目标与实测镜头区域不符。")
                self._location(row["location"], self.pose, deploy=False)
            return self.field.actions(indices, self.placed, shift=shift)
        if not indices or indices[0] >= len(self.moves):
            raise RuntimeError("单步指令不在演练编队内。")
        if (kind == b"D" and len(indices) == 1) or (kind == b"P" and len(indices) == 2):
            i = indices[0]
            if (
                i in self.placed
                or self.fixed
                and not self.placed
                and i != 0
                or not self.reorder
                and i != len(self.placed)
            ):
                raise RuntimeError("部署重复或不符合顺序约束。")
            move = self.moves[i]
            if kind == b"P":
                j = indices[1]
                if (
                    not self.reorder
                    or len(self.alternatives) != len(self.moves)
                    or j >= len(self.alternatives[i])
                ):
                    raise RuntimeError("未授权或超出候选格范围。")
                candidate = self.alternatives[i][j]
                xy = candidate["location"]
                if (
                    len(xy) != 2
                    or any(type(n) is not int or not 0 <= n < 32 for n in xy)
                    or xy in self.locations
                    or any(m["location"] == xy for m in self.moves)
                    or not 1
                    <= sum(abs(a - b) for a, b in zip(xy, move["location"], strict=True))
                    <= self.radius
                    <= 3
                    or candidate["direction"] not in ("Up", "Down", "Left", "Right")
                ):
                    raise RuntimeError("候选格无效、已占用或超出选位半径。")
                move = {**move, "location": xy, "direction": candidate["direction"]}
            tile = self._location(move["location"], shift, deploy=True)
            self.placed.add(i)
            # Keep all occupancy and subsequent skill checks in world coordinates.
            self.locations[i] = move["location"]
            return [
                {
                    "type": "Deploy",
                    "name": move["name"],
                    "location": tile,
                    "direction": move["direction"],
                    "costs": move["costs"],
                }
            ]
        if (
            kind == b"S"
            and len(set(indices)) == len(indices)
            and set(indices) <= self.skills & self.placed
        ):
            # One SingleStep task has its own battlefield state. Register the approved
            # tiles and let MaaCore's readiness detector run in the final post-delay.
            actions = [
                {
                    "type": "SkillUsage",
                    "location": self._location(self.locations[i], shift, deploy=False),
                    "skill_usage": 1,
                }
                for i in indices
            ]
            actions[-1]["post_delay"] = 500
            return actions
        raise RuntimeError("拒绝未经演练的实战指令。")


class NativeSteps:
    """Keep the callback and the map in the short-lived, isolated MaaCore instance."""

    def __init__(self, core, plan, *, root=None, work=None):
        self.core = core
        self.stage = plan["stage"]
        self.orders = Orders(plan)
        self.view = None
        if self.orders.options:
            from core.automation.module_view_resource import ViewResource

            self.view = ViewResource(core, self.stage, self.orders.calibration, root, work)
            self.stage = self.view.alias
        self.replies = queue.Queue()
        self.pending = set()

    def create(self):
        callback = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
            None, ctypes.c_int32, ctypes.c_char_p, ctypes.c_void_p
        )
        self.callback = callback(self._event)
        factory = self.core.AsstCreateEx
        factory.argtypes = [callback, ctypes.c_void_p]
        factory.restype = ctypes.c_void_p
        return factory(self.callback, None)

    def _event(self, code, payload, _):
        # Ignore generic completion messages. Only the specific chain can acknowledge a step.
        if code in (10000, 10002, 10004):
            try:
                task = json.loads(payload)["taskid"]
            except (KeyError, TypeError, ValueError):
                task = None
            self.replies.put((code, task))
        elif code in (0, 1):
            self.replies.put((code, None))

    def append(self, handle, subtype, details):
        args = {"type": "copilot", "subtype": subtype, "details": details}
        key = self.core.AsstAppendTask(handle, b"SingleStep", json.dumps(args).encode())
        if key <= 0:
            return False
        self.pending.add(key)
        return True

    def prepare(self, handle, opening_id):
        # Preflight both parsers before allowing formation, start or any expenditure.
        self.pending.add(opening_id)
        return self.append(handle, "stage", {"stage_name": self.stage}) and self.append(
            handle, "action", {"actions": [{"type": "Output"}]}
        )

    def confirm(self, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + 3
        while self.pending:
            try:
                code, key = self.replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise RuntimeError("未收到本场 MAA 指令回执。") from exc
            if code != 10002 or type(key) is not int or key not in self.pending:
                raise RuntimeError("MAA 单步作战回执与当前任务不符。")
            self.pending.remove(key)

    def serve(self, pipe, handle):
        self.confirm()
        pipe.send_bytes(b"battle")
        # The parent can observe a long quiet wave without issuing commands.
        # Closing the pipe still interrupts poll immediately on cancellation.
        while pipe.poll(900):
            packet = pipe.recv_bytes(16)
            if packet == b"done":
                return
            # Do not let MaaCore's internal cost / operator wait outlive the
            # calibration. Raising here causes the owner to stop this handle.
            deadline = (
                time.monotonic() + _SHIFT_TIMEOUT if self.orders.calibration is not None else None
            )
            actions = self.orders.actions(packet)
            if self.view:
                (action,) = actions
                self.view.select(action, self.orders.pose)
                self._check_camera_deadline(deadline)
            if not self.append(handle, "action", {"actions": actions}):
                raise RuntimeError("MAA 未接受本次单步作战。")
            self._check_camera_deadline(deadline)
            if not self.core.AsstStart(handle):
                raise RuntimeError("MAA 单步作战未启动。")
            while self.core.AsstRunning(handle):
                self._check_camera_deadline(deadline)
                if pipe.poll(0.1):
                    raise RuntimeError("单步作战期间收到意外指令。")
            self.confirm(deadline)
            self._check_camera_deadline(deadline)
            pipe.send_bytes(b"step")
        raise RuntimeError("实战识别已停止，请检查战斗画面。")

    @staticmethod
    def _check_camera_deadline(deadline):
        if deadline is not None and time.monotonic() >= deadline:
            raise RuntimeError("镜头校准指令超时，暂停并保留本场待核实记录。")

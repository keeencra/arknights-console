"""Track visible HP bars and optional moving silhouettes in verified battle frames.

This observer has no device access. The caller verifies the running HUD, battle
identity and local map before sampling, then rechecks the HUD before acting.
"""

import math
import re
from dataclasses import dataclass
from importlib.util import find_spec
from itertools import pairwise

from PIL import Image, ImageChops

Point = tuple[float, float]
Tile = tuple[int, int]
# Normal 16:9 camera from MAA's Arknights-Tile-Pos/TileCalc2.hpp. Solve a ray
# against the walkable plane, never use the tilted deployment-preview camera.
_FOCAL = 360 / math.tan(math.radians(20))
_COS = math.cos(math.radians(30))
_SIN = math.sin(math.radians(30))
_STRIP = re.compile(b"\xff{8,}")
_MAX_BARS = 48


@dataclass(frozen=True, slots=True)
class Track:
    id: int
    routes: tuple[int, ...]
    point: Point
    remaining: float
    incoming: bool
    warning: bool
    air: bool
    ahead: tuple[Tile, ...]
    barless: bool = False


def _camera(xyz):
    if not isinstance(xyz, (list, tuple)) or len(xyz) != 3:
        return None
    if any(type(v) not in (float, int) or not -64 <= v <= 64 for v in xyz):
        return None
    return list(xyz) if xyz[2] < -1 else None


def camera(level):
    """The location must come from the same map document used for validation."""
    views = level.get("view") if isinstance(level, dict) else None
    return _camera(views[0]) if isinstance(views, list) and views else None


def _ray(screen, camera, width, height):
    x, y = screen
    u, v = (x - 640) / _FOCAL, (360 - y) / _FOCAL
    cx, cy, cz = camera
    depth = -cz / (_COS - _SIN * v)
    return (
        (width - 1) / 2 + cx + u * depth,
        (height - 1) / 2 - cy - (_SIN + _COS * v) * depth,
    )


def _stripes(mask):
    # The orange depleted-HP strip shrinks from the right. Cluster the left
    # edges, excluding broad solid areas, thin route indicators and UI text.
    pending = {}
    pixels = mask.tobytes()
    for y in range(mask.height):
        row = pixels[y * mask.width : (y + 1) * mask.width]
        runs = {}
        for match in _STRIP.finditer(row):
            x, end = match.span()
            if not 12 <= x < end <= 1268 or end - x > 80:
                continue
            old = next((k for k in (x, x - 1, x + 1) if k in pending), None)
            top, right = pending.pop(old, (y, end))
            runs[x] = top, max(end, right)
        for x, (top, end) in pending.items():
            yield x, end, top, y
        pending = runs
        if len(runs) > 100:
            return


def _bars(image):
    """Use shape and dark edges on both sides, not red pixels in isolation."""
    if not isinstance(image, Image.Image):
        return []
    w, h = image.size
    if w < 960 or h < 540 or abs(9 * w - 16 * h) > 16:
        return []
    # Keep out the top counters, pause button, DP control and deployment deck.
    area = image.resize((1280, 720), Image.Resampling.BILINEAR).crop((0, 78, 1280, 595))
    red, green, blue = area.convert("RGB").split()
    mask = ImageChops.darker(
        red.point(lambda v: 255 if v >= 162 else 0),
        ImageChops.subtract(red, green).point(lambda v: 255 if v >= 42 else 0),
    )
    mask = ImageChops.darker(
        mask, ImageChops.subtract(red, blue).point(lambda v: 255 if v >= 90 else 0)
    )
    gray = area.convert("L")
    luminance = gray.load()
    bars = []
    for x, end, top, bottom in _stripes(mask):
        length, size = end - x, bottom - top
        if not 2 <= size <= 7 or length < 3 * size or top < 2 or bottom >= area.height - 2:
            continue
        if bottom > 410 and x > 1170:
            continue
        sample = range(x + 1, end - 1, 2)
        if any(
            sum(min(luminance[i, j], luminance[i, k]) <= 92 for i in sample) < 0.72 * len(sample)
            for j, k in ((top - 1, top - 2), (bottom, bottom + 1))
        ):
            continue
        # Use a fixed offset from the plate's left edge. A boss taking a hit
        # can lose tens of pixels of filled width without actually moving.
        bars.append((x + 22, (top + bottom) / 2 + 78 - 10))
        if len(bars) > _MAX_BARS:
            return []
    return bars


@dataclass(frozen=True, slots=True)
class _Lane:
    routes: tuple[int, ...]
    path: tuple[Tile, ...]
    air: bool
    terminal: bool


def _routes(data):
    if data.get("special"):
        # Share the planner's difficulty/group, damage, scripted tile and
        # branch filters. The original branch data must not be reinserted.
        from core.automation.module_special import prepare

        plan, _ = prepare(data)
        return {r["id"]: r for r in plan["routes"]}
    routes = {r["id"]: r for r in data["routes"]}
    for branch in data.get("branches", ()):
        for spawn in branch["spawns"]:
            if not spawn.get("harmless") and spawn.get("life_loss") != 0 and spawn.get("path"):
                routes.setdefault(512 + spawn["route"], spawn)
    return routes


def _lanes(data, moving=False):
    """Group identical paths. Never draw a line through a teleport or script."""
    if data.get("dynamic_camera") and not moving:
        return []
    w, h = data["width"], data["height"]
    if any(type(v) is not int or not 1 <= v <= 32 for v in (w, h)):
        return []
    grouped = {}
    ends = set(map(tuple, data["ends"]))
    for rid, r in _routes(data).items():
        if type(rid) is not int or not 0 <= rid < 1024 or type(r["air"]) is not bool:
            return []
        if not r.get("path") or r.get("static") or r.get("harmless") or r.get("life_loss") == 0:
            continue
        path = tuple(tuple(p) for p in r["path"])
        if len(path) > 512 or not all(
            type(x) is type(y) is int and 0 <= x < w and 0 <= y < h for x, y in path
        ):
            return []
        # Some enemies depart from a defence tile or pass through another
        # goal. Honour the authored (or planner-trimmed) endpoint first.
        goal = (
            len(path) - 1
            if path[-1] in ends
            else next((i for i in reversed(range(1, len(path))) if path[i] in ends), None)
        )
        safe = r.get("safe_from", 0)
        if goal is None or type(safe) is not int or not 0 <= safe < goal:
            continue
        start = 0
        for stop in [*r.get("jumps", []), len(path)]:
            if not start < stop <= len(path):
                return []
            leg = path[max(safe, start) : min(stop, goal + 1)]
            if len(leg) >= 2 and all(0 < math.dist(a, b) <= 1.42 for a, b in pairwise(leg)):
                grouped.setdefault((leg, r["air"], stop > goal), []).append(rid)
            start = stop
    return [_Lane(tuple(ids), *key) for key, ids in grouped.items()]


def supported(analysis, *, camera, moving=False, barless=False):
    try:
        if type(moving) is not bool or type(barless) is not bool:
            return False
        if (barless or moving and analysis.get("dynamic_camera")) and find_spec("numpy") is None:
            return False
        return _camera(camera) is not None and bool(_lanes(analysis, moving))
    except (AttributeError, TypeError, KeyError, ValueError):
        return False


def _project(point, a, b):
    """Continuous path index, or no match outside this segment's corridor."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    x, y = point[0] - a[0], point[1] - a[1]
    t = (x * dx + y * dy) / (dx * dx + dy * dy)
    if not -0.02 <= t <= 1.02:
        return None
    t = max(0, min(1, t))
    if math.hypot(x - t * dx, y - t * dy) > 0.42:
        return None
    return t


def _match(lane, points):
    """Fit a whole recent trajectory to the same contiguous, directed leg."""
    path = lane.path
    for index, (a, b) in enumerate(pairwise(path)):
        t = _project(points[-1], a, b)
        if t is None:
            continue
        last = previous = index + t
        advance = []
        for point in reversed(points[:-1]):
            # Allow corners, but not backwards motion, jumps or a change of lane.
            candidates = []
            for i in range(max(0, int(previous) - 3), min(len(path) - 1, int(previous) + 1)):
                f = _project(point, path[i], path[i + 1])
                if f is not None and -0.05 <= previous - (i + f) <= 2.1:
                    candidates.append(i + f)
            if not candidates:
                break
            before = max(candidates)
            advance.append(previous - before)
            previous = before
        else:
            incoming = advance[0] >= 0.04 and last - previous >= 0.16
            # Only offer tiles clearly ahead, leaving the goal out of placements.
            ahead = path[math.ceil(last + 0.32) : -1]
            yield len(path) - 1 - last, incoming, ahead


def _nearest(points, other):
    # Mutual, unambiguous nearest neighbours. With crossed or stacked bars,
    # dropping a track is preferable to stitching together two enemies.
    for p in points:
        distances = sorted((math.dist(p, q), i) for i, q in enumerate(other))
        if not distances or len(distances) > 1 and distances[1][0] - distances[0][0] < 0.22:
            yield None
        else:
            yield distances[0][1]


@dataclass(slots=True)
class _History:
    id: int
    points: list[Point]
    moving: bool = False
    appearance: tuple | None = None


def _compatible(previous, current, *, recheck=False):
    if previous is None or current is None:
        return previous is current
    w, h, *color = previous
    x, y, *fresh = current
    return (
        max(w, x) <= 2 * min(w, x)
        and max(h, y) <= 1.5 * min(h, y)
        and math.dist(color, fresh) < (36 if recheck else 55)
    )


class Tracker:
    """One observer per battle. No image data is written to disk."""

    def __init__(
        self,
        analysis,
        *,
        camera,
        confirm=3,
        distance=3,
        moving=False,
        barless=False,
        motion_threshold=32,
        extended=False,
    ):
        if not supported(analysis, camera=camera, moving=moving, barless=barless):
            raise ValueError("缺少可核验的地图视角、路线或追踪组件。")
        if type(motion_threshold) is not int or not 16 <= motion_threshold <= 64:
            raise ValueError("运动识别阈值超出范围。")
        if type(confirm) is not int or not 2 <= confirm <= 5:
            raise ValueError("连续确认帧数超出范围。")
        if type(distance) is not int or not 1 <= distance <= 5:
            raise ValueError("预警格数超出范围。")
        if type(extended) is not bool or extended and not moving:
            raise ValueError("扩展镜头校准需要移动镜头追踪。")
        self._camera = tuple(camera)
        self._width, self._height = analysis["width"], analysis["height"]
        self._lanes = _lanes(analysis, moving)
        self._confirm, self._distance = confirm, distance
        self._serial = 0
        self._field = None
        if barless or moving and analysis.get("dynamic_camera"):
            if extended and analysis.get("dynamic_camera"):
                from core.automation.module_pose import PoseField as Field
            else:
                from core.automation.module_motion import Field

            self._field = Field(
                analysis,
                self._project,
                bool(analysis.get("dynamic_camera")),
                barless,
                motion_threshold,
            )
        self.reset()

    @property
    def camera_valid(self):
        return self._field is None or self._field.valid

    @property
    def camera_shifted(self):
        return bool(self._field and self._field.shifted)

    @property
    def pan_count(self):
        return self._field.pan_count if self._field else 0

    def camera_fresh(self, image):
        return self._field is None or self._field.fresh(image)

    def calibrated_shift(self, frames=3):
        """A stable whole-column pan, including zero. None never authorizes input."""
        return self._field.calibrated_shift(frames) if self._field else None

    def calibrated_fresh(self, image, shift, frames=3):
        return bool(self._field and self._field.calibrated_fresh(image, shift, frames))

    def calibrated_pose(self, frames=3):
        """Stable (right, down, zoom) in world tiles and relative magnification."""
        if hasattr(self._field, "calibrated_pose"):
            return self._field.calibrated_pose(frames)
        return None

    def pose_fresh(self, image, pose, frames=3):
        return bool(
            hasattr(self._field, "pose_fresh") and self._field.pose_fresh(image, pose, frames)
        )

    def reset(self):
        if self._field:
            self._field.reset()
        self._previous = None
        self._histories = []
        self._confirmed = {}

    def _project(self, point):
        return _ray(point, self._camera, self._width, self._height)

    def _detections(self, image, fresh=False):
        bars = _bars(image)
        if self._field:
            if fresh:
                return self._field.recheck(image, bars)
            items, cut = self._field.observe(image, bars)
            if cut:
                self._histories = []
            return items
        return [(self._project(p), None) for p in bars]

    def _track(self, history):
        barless = history.appearance is not None
        if len(history.points) < (max(self._confirm, 3) if barless else self._confirm):
            return None
        if not history.moving and math.dist(history.points[0], history.points[-1]) < 0.16:
            return None
        matches = [
            (lane, remaining, incoming, ahead)
            for lane in self._lanes
            for remaining, incoming, ahead in _match(lane, history.points)
        ]
        if not matches or len({m[0].air for m in matches}) != 1:
            return None
        history.moving = True
        routes = tuple(sorted({r for lane, *_ in matches for r in lane.routes}))
        remaining = max(m[1] for m in matches)
        incoming = all(m[2] for m in matches)
        # Ambiguous or stationary foreground motion may be an operator,
        # projectile or terrain effect. Do not use it for interception.
        if barless and (not incoming or len({(m[0], m[3]) for m in matches}) > 1):
            return None
        common = set(matches[0][3])
        for _, _, _, cells in matches[1:]:
            common.intersection_update(cells)
        ahead = tuple(c for c in matches[0][3] if c in common)
        warning = incoming and remaining <= self._distance and all(m[0].terminal for m in matches)
        return Track(
            history.id,
            routes,
            history.points[-1],
            remaining,
            incoming,
            warning,
            matches[0][0].air,
            ahead,
            barless,
        )

    def observe(self, image, now):
        if not math.isfinite(now):
            self.reset()
            return []
        if self._previous is not None and not 0 < now - self._previous <= 4.0:
            self.reset()
        dt = now - self._previous if self._previous is not None else 0
        self._previous = now
        detections = self._detections(image)
        current = [p for p, _ in detections]
        old = [h.points[-1] for h in self._histories]
        forward = list(_nearest(old, current))
        histories = []
        for i, j in enumerate(_nearest(current, old)):
            p = current[i]
            appearance = detections[i][1]
            if (
                j is not None
                and forward[j] == i
                and math.dist(p, old[j]) <= min(2, 2.8 * dt + 0.1)
                and _compatible(self._histories[j].appearance, appearance)
            ):
                h = self._histories[j]
                count = max(3, self._confirm) if appearance is not None else self._confirm
                h.points = [*h.points[1 - count :], p]
                h.appearance = appearance
            else:
                self._serial += 1
                h = _History(self._serial, [p], appearance=appearance)
            histories.append(h)
        self._histories = histories
        self._confirmed = {
            t.id: t for h in histories if self.camera_valid and (t := self._track(h))
        }
        return list(self._confirmed.values())

    def stale(self, image, track_id):
        """Do not mutate the sample count while rechecking a decision."""
        track = self._confirmed.get(track_id)
        if track is None:
            return True
        detections = self._detections(image, fresh=True)
        current = [p for p, _ in detections]
        old = [h.points[-1] for h in self._histories]
        i = next(i for i, h in enumerate(self._histories) if h.id == track_id)
        j = list(_nearest(old, current))[i]
        if j is None or list(_nearest(current, old))[j] != i:
            return True
        if math.dist(track.point, current[j]) > 0.28 or not _compatible(
            self._histories[i].appearance, detections[j][1], recheck=True
        ):
            return True
        # A recheck may be the identical image. Replace, do not advance,
        # the most recent point for a silhouette's direction test.
        points = self._histories[i].points
        check = self._track(
            _History(
                track_id,
                [*(points[:-1] if track.barless else points), current[j]],
                True,
                detections[j][1],
            )
        )
        return (
            check is None
            or check.routes != track.routes
            or check.air != track.air
            or check.ahead != track.ahead
        )

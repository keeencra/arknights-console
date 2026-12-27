"""Resolve a reviewed world tile in a calibrated SingleStep view.

The worker receives a plan index plus a bounded camera transform. It must
resolve the tile itself. No screen coordinates or new logical targets travel
over the command channel.
"""

import math

_FOCAL = 360 / math.tan(math.radians(20))
_COS = math.cos(math.radians(30))
_COS_SIDE = math.cos(math.radians(10))
_SIN_SIDE = math.sin(math.radians(10))


def _view(view):
    return (
        isinstance(view, list)
        and len(view) == 3
        and all(type(v) in (float, int) and -64 <= v <= 64 for v in view)
        and view[2] < -1
    )


def valid(calibration):
    """Validate in both processes, independently of the preview source."""
    if not isinstance(calibration, dict) or set(calibration) != {
        "size",
        "camera",
        "side",
        "heights",
    }:
        return False
    size = calibration["size"]
    if (
        not isinstance(size, list)
        or len(size) != 2
        or any(type(v) is not int or not 1 <= v <= 32 for v in size)
        or not _view(calibration["camera"])
        or not _view(calibration["side"])
    ):
        return False
    w, h = size
    rows = calibration["heights"]
    return (
        isinstance(rows, list)
        and len(rows) == h
        and all(
            isinstance(row, list)
            and len(row) == w
            and all(type(n) is int and n in (0, 1) for n in row)
            for row in rows
        )
    )


def geometry(level):
    """Freeze both camera poses and every tile height of the verified local map."""
    if not isinstance(level, dict):
        return None
    views, tiles = level.get("view"), level.get("tiles")
    size = [level.get("width"), level.get("height")]
    if (
        any(type(v) is not int or not 1 <= v <= 32 for v in size)
        or not isinstance(views, list)
        or len(views) < 2
        or not all(_view(v) for v in views[:2])
        or not isinstance(tiles, list)
        or len(tiles) != size[1]
        or any(not isinstance(row, list) or len(row) != size[0] for row in tiles)
        or any(not isinstance(t, dict) for row in tiles for t in row)
    ):
        return None
    value = {
        "size": size,
        "camera": views[0].copy(),
        "side": views[1].copy(),
        "heights": [[t.get("heightType") for t in row] for row in tiles],
    }
    return value if valid(value) else None


ORIGIN = (0, 0, 1)
_FLAGS = ("fractional", "vertical", "zoom", "height")


def options(p):
    flags = {key: getattr(p, "module_camera_" + key) for key in _FLAGS}
    if not any(flags.values()):
        return None
    return {**flags, "max_y": p.module_camera_max_y, "zoom_pct": p.module_camera_zoom_pct}


def valid_options(opts):
    return (
        isinstance(opts, dict)
        and set(opts) == {*_FLAGS, "max_y", "zoom_pct"}
        and all(type(opts[k]) is bool for k in _FLAGS)
        and any(opts[k] for k in _FLAGS)
        and type(opts["max_y"]) is int
        and 1 <= opts["max_y"] <= 4
        and type(opts["zoom_pct"]) is int
        and 5 <= opts["zoom_pct"] <= 30
    )


def allowed_pose(opts, pose):
    if not (
        valid_options(opts)
        and isinstance(pose, tuple)
        and len(pose) == 3
        and all(type(n) in (int, float) and -32 < n < 32 for n in pose)
    ):
        return False
    dx, dy, zoom = pose
    return (
        abs(dx) <= 31
        and abs(dy) <= (opts["max_y"] if opts["vertical"] else 0)
        and round(dx, 2) == dx
        and round(dy, 2) == dy
        and (opts["fractional"] or dx == round(dx) and dy == round(dy))
        and round(zoom, 3) == zoom
        and abs(round(zoom * 1000) - 1000) <= (10 * opts["zoom_pct"] if opts["zoom"] else 0)
    )


def describe(opts):
    if not opts:
        return "仅水平整格、同高"
    parts = ["非整格" if opts["fractional"] else "整格"]
    if opts["vertical"]:
        parts.append(f"纵向 ±{opts['max_y']} 格")
    if opts["zoom"]:
        parts.append(f"缩放 ±{opts['zoom_pct']}%")
    if opts["height"]:
        parts.append("按目标格高度校正")
    return "、".join(parts)


def _coords(calibration, col, row, dx, dy, side):
    """MAA TileCalc2.hpp in the normalized 1280x720 view, including the 10° drag yaw."""
    w, h = calibration["size"]
    cx, cy, cz = calibration["side" if side else "camera"]
    x = col - (w - 1) / 2 - cx - dx
    y = (h - 1) / 2 - row - cy + dy
    z = -0.4 * calibration["heights"][row][col] - cz
    if side:
        x, z = _COS_SIDE * x + _SIN_SIDE * z, _COS_SIDE * z - _SIN_SIDE * x
    return x, _COS * y - 0.5 * z, 0.5 * y + _COS * z


def _pixel(calibration, col, row, dx, side, dy=0, zoom=1):
    x, y, depth = _coords(calibration, col, row, dx, dy, side)
    if depth <= 0.3:
        return None
    scale = _FOCAL * zoom / depth
    x, y = 640 + scale * x, 360 - scale * y
    # Avoid the HUD, deck, edge controls and targets that are too small.
    if scale < 30 or not (48 <= x <= 1190 and 96 <= y <= 552):
        return None
    return round(x), round(y)


def equivalent(calibration, location, dx, *, deploy):
    """Translate a reviewed logical target, never round a fractional pan to a tile."""
    if (
        not valid(calibration)
        or not isinstance(location, list)
        or len(location) != 2
        or any(type(n) is not int for n in location)
        or type(dx) is not int
        or type(deploy) is not bool
    ):
        return None
    w, h = calibration["size"]
    col, row = location
    alias = col - dx
    if not (0 <= col < w and 0 <= alias < w and 0 <= row < h):
        return None
    heights = calibration["heights"][row]
    if heights[col] != heights[alias]:
        return None
    # Skills select their owner in normal view. Dragging an operator uses
    # the second camera. Require normal visibility for the deployment too.
    for side in (False, True) if deploy else (False,):
        logical = _pixel(calibration, col, row, dx, side)
        if logical is None or logical != _pixel(calibration, alias, row, 0, side):
            return None
    return [alias, row]


def _inside(geometry, location):
    return (
        valid(geometry)
        and isinstance(location, list)
        and len(location) == 2
        and all(
            type(n) is int and 0 <= n < bound
            for n, bound in zip(location, geometry["size"], strict=True)
        )
    )


def approved(geometry, opts, location, pose, *, deploy):
    if not (allowed_pose(opts, pose) and _inside(geometry, location) and type(deploy) is bool):
        return False
    x, y = location
    dx, dy, z = pose
    if not opts["height"]:
        # A nearest cell is used only to check the height grant. It is
        # never substituted for the true world location sent to the worker.
        u, v = math.floor(x - dx + 0.5), math.floor(y - dy + 0.5)
        w, h = geometry["size"]
        grid = geometry["heights"]
        if not (0 <= u < w and 0 <= v < h and grid[v][u] == grid[y][x]):
            return False
    return all(
        _pixel(geometry, x, y, dx, side, dy, z) is not None
        for side in ((False, True) if deploy else (False,))
    )


def visible_at(geometry, opts, location, shift, *, deploy):
    if opts is None:
        return equivalent(geometry, location, shift, deploy=deploy) is not None
    return approved(geometry, opts, location, (shift, 0, 1), deploy=deploy)


def target_pixel(geometry, opts, location, pose):
    if not approved(geometry, opts, location, pose, deploy=False):
        return None
    dx, dy, z = pose
    return _pixel(geometry, *location, dx, False, dy, z)


def projected_views(geometry, location, pose, *, deploy):
    """Produce two views for ONE already approved world location.

    TileCalc2 has a fixed focal length. Moving the camera along its optical
    axis so the target depth becomes depth/zoom gives the exact same screen
    position at that target. Recompute for every step and every drag view.
    """
    if (
        not _inside(geometry, location)
        or type(deploy) is not bool
        or not (
            isinstance(pose, tuple)
            and len(pose) == 3
            and all(type(v) in (float, int) and -32 < v < 32 for v in pose)
            and abs(pose[1]) <= 4
            and 0.70 <= pose[2] <= 1.30
        )
    ):
        raise ValueError("无法投影未核准的目标或镜头。")
    dx, dy, zoom = pose
    result = []
    for side, key in enumerate(("camera", "side")):
        cx, cy, cz = geometry[key]
        if side and not deploy:
            # The selected-unit panel is fixed. For multi-phase maps MAA
            # adds the normal camera X to its skill button and top-view ROI.
            result.append([cx + dx, cy, cz])
            continue
        if _pixel(geometry, *location, dx, side, dy, zoom) is None:
            raise ValueError("目标超出当前视角。")
        depth = _coords(geometry, *location, dx, dy, side)[2]
        delta = depth * (1 - 1 / zoom)
        view = [
            cx + dx - (_SIN_SIDE * _COS * delta if side else 0),
            cy - dy + 0.5 * delta,
            cz + _COS * (_COS_SIDE if side else 1) * delta,
        ]
        if not _view(view):
            raise ValueError("视角参数超出范围。")
        result.append(view)
    return result

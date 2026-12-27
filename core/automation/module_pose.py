"""Optional absolute camera fit for two-axis movement and uniform zoom.

Only accounts explicitly opting into the wider pose model use this observer.
Every candidate comes from a coloured start/goal pair, then must explain all
visible landmarks and a stationary, textured background before it can be used.
"""

from dataclasses import dataclass
from itertools import product

import numpy as np
from PIL import Image

from core.automation.module_motion import (
    _PROBES,
    _TOP,
    Field,
    _aligned,
    _markers,
    _registration,
    _sample,
)

_CENTRE = np.array((640, 360))
_ZOOMS = np.linspace(0.69, 1.31, 63)
_Pose = tuple[float, float, float]


def _centres(frame, sample):
    """Refine the small detection boxes at full resolution before fitting scale."""
    image = frame.resize((1280, 720), Image.Resampling.BILINEAR).convert("RGB")
    colours, pixels = [], []
    for goal, box in _markers(np.asarray(sample, dtype=np.int16), boxes=True):
        if len(pixels) >= 12:
            return None
        r, g, b = np.moveaxis(np.asarray(image.crop(box), dtype=np.int16), 2, 0)
        mask = (
            (b > 161) & (b - r > 68) & (b - g > 12)
            if goal
            else (r > 165) & (r - g > 58) & (r - b > 45)
        )
        x, y = [np.flatnonzero(mask.sum(axis=dim) >= 3) for dim in (0, 1)]
        if len(x) < 24 or len(y) < 20:
            return None
        # Neighbouring spawn tiles can be joined vertically by the quarter-scale
        # close operation. Their combined centre is not a map landmark.
        if (x[-1] - x[0]) < 0.75 * (y[-1] - y[0]):
            continue
        colours.append(goal)
        pixels.append((box[0] + (x[0] + x[-1]) / 2, box[1] + (y[0] + y[-1]) / 2))
    if len(set(colours)) != 2:
        return None
    return np.array(colours), np.array(pixels) - _CENTRE


def _floor(project, pixels, zoom):
    """Undo centre zoom before intersecting each ray with the low ground."""
    return np.stack(project(np.moveaxis(pixels / zoom + _CENTRE, -1, 0)), axis=-1)


def _fit(project, pixels, targets, zoom):
    # A translation shifts every ray by the same number of world tiles. Remove
    # it, solve for the remaining one scale parameter, then recover both axes.
    for _ in range(3):
        points = _floor(project, pixels, zoom)
        delta = targets - points
        slope = (_floor(project, pixels, zoom + 0.0001) - points) * 10000
        slope -= slope.mean(axis=0)
        norm = np.sum(slope * slope)
        if norm < 2:
            return None
        zoom += float(np.sum(slope * delta) / norm)
        if not 0.69 <= zoom <= 1.31:
            return None
    delta = targets - _floor(project, pixels, zoom)
    shift = delta.mean(axis=0)
    if np.max(abs(delta - shift)) > 0.065:
        return None

    def snap(value):
        return float(round(value) if abs(value - round(value)) <= 0.025 else round(value, 2))

    zoom = 1.0 if abs(zoom - 1) <= 0.003 else round(zoom, 3)
    if not 0.70 <= zoom <= 1.30:
        return None
    x, y = map(snap, shift)
    if np.max(abs(targets - _floor(project, pixels, zoom) - (x, y))) > 0.065:
        return None
    return x, y, zoom


def _solve(frame, sample, marks, project):
    detected = _centres(frame, sample)
    if detected is None or not all(0 < len(group) <= 32 for group in marks):
        return None
    colours, pixels = detected
    # The widest opposite-colour pair provides the best-conditioned scale.
    distances = np.linalg.norm(pixels[:, None] - pixels, axis=-1)
    distances[colours[:, None] | ~colours] = 0
    i, j = np.unravel_index(distances.argmax(), distances.shape)
    if distances[i, j] < 185:
        return None
    rays = _floor(project, pixels[:, None], _ZOOMS[:, None])
    differences = rays[j] - rays[i]
    candidates = []
    for red, blue in product(*marks):
        gap = np.max(abs(differences - np.subtract(blue, red)), axis=1)
        index = gap.argmin()
        if gap[index] <= 0.15:
            candidates.append((red, blue, index))
            if len(candidates) > 16:
                return None
    solutions = set()
    for red, blue, index in candidates:
        observed = rays[:, index]
        projected = observed + (red - observed[i] + blue - observed[j]) * 0.5
        targets = []
        for goal, point in zip(colours, projected, strict=True):
            cells = np.asarray(marks[int(goal)])
            nearest = np.max(abs(cells - point), axis=1)
            if nearest.min() > 0.21:
                break
            targets.append(tuple(cells[nearest.argmin()]))
        if len(set(targets)) != len(observed):
            continue
        pose = _fit(project, pixels, np.asarray(targets), float(_ZOOMS[index]))
        if pose is not None:
            solutions.add(pose)
    return solutions.pop() if len(solutions) == 1 else None


@dataclass
class _View:
    sample: Image.Image
    fix: _Pose
    older: Image.Image | None = None


class PoseField(Field):
    """Extended registration, with no fallback to a rounded horizontal shift."""

    def reset(self):
        super().reset()
        self._state = self._anchor = None

    def _world(self, fix, pixels):
        return _floor(self.project, pixels - _CENTRE, fix[2]) + fix[:2]

    def _point(self, state, pixel):
        return tuple(map(float, self._world(state.fix, np.asarray(pixel))))

    def _consistent_view(self, old, new, warp):
        # Compare the two independent estimates at nine points across the view.
        to_pixels = np.array((0, _TOP))
        previous = self._world(old.fix, (_PROBES @ warp.T)[:, :2] * 4 + to_pixels)
        current = self._world(new.fix, _PROBES[:, :2] * 4 + to_pixels)
        # Relative motion fitting is less precise during a slide. At rest,
        # marker motion independent of the floor must invalidate the lock.
        return np.max(abs(previous - current)) <= (0.05 if self._stationary(warp) else 0.12)

    def _read(self, frame):
        sample = _sample(frame)
        if sample is None:
            return None
        pose = _solve(frame, sample, self.marks, self.project)
        return _View(sample, pose) if pose is not None else None

    def _same(self, old, view):
        warp = _registration(old.sample, view.sample)
        return self._stationary(warp) and self._consistent_view(old, view, warp)

    def observe(self, frame, bars):
        view = self._read(frame)
        if view is None:
            self.reset()
            return [], True
        old = self._state
        warp = _registration(old.sample, view.sample) if old else None
        if warp is not None and not self._consistent_view(old, view, warp):
            # Markers jumping on a stationary background cannot start a new lock.
            self._stable = 0
            self.valid = False
            self.shifted = True
            return [], True
        stationary = self._stationary(warp)
        if stationary and self._stable and (old is self._anchor or self._same(self._anchor, view)):
            self._stable = min(5, self._stable + 1)
        else:
            if old and (warp is not None or view.fix != old.fix):
                self.pan_count += 1
            self._anchor = view
            self._stable = 1
        self._last = old if warp is not None else None
        self._state = view
        self.valid = warp is not None
        self.shifted = not self.valid or view.fix != (0, 0, 1)
        if self.barless and self._last:
            view.older = Image.fromarray(_aligned(old.sample, warp).astype(np.uint8))
        return self._detect(view, self._last, warp, bars), self._last is None

    def calibrated_pose(self, frames):
        if self.valid and type(frames) is int and 2 <= frames <= self._stable:
            return self._state.fix
        return None

    def pose_fresh(self, image, pose, frames):
        if (
            not isinstance(pose, tuple)
            or len(pose) != 3
            or any(type(v) not in (int, float) for v in pose)
            or self.calibrated_pose(frames) != pose
        ):
            return False
        view = self._read(image)
        return bool(
            view
            and view.fix == pose
            and self._same(self._state, view)
            and self._same(self._anchor, view)
        )

    def recheck(self, frame, bars):
        if not self.valid or not self._last:
            return []
        view = self._read(frame)
        if not view or not self._same(self._state, view):
            return []
        warp = _registration(self._last.sample, view.sample)
        if warp is None:
            return []
        return self._detect(view, self._last, warp, bars)

    def fresh(self, frame):
        return self.pose_fresh(frame, (0, 0, 1), 2)

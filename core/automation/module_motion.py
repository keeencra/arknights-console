"""Short-lived battlefield registration and foreground detection, without device access.

Keep a short sequence of quarter-resolution battlefield crops in memory. No persistent
frames, templates, model files or timers are needed. Only explicitly enabled
tracking uses NumPy.
"""

import re
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

_TOP = 80
_BOTTOM = 592
_SIZE = (320, 128)
_RUN = re.compile(b"\\xff+")
_EYE = np.eye(3)
_PROBES = np.array([(x, y, 1) for y in (14, 64, 114) for x in (25, 160, 295)])
_TOLERANCE = 0.12  # tile units, independently per axis


def _sample(image):
    if not isinstance(image, Image.Image):
        return None
    w, h = image.size
    if w < 960 or h < 540 or abs(w * 9 - h * 16) > 16:
        return None
    area = (0, h * _TOP / 720, w, h * _BOTTOM / 720)
    return image.resize(_SIZE, Image.Resampling.BILINEAR, box=area).convert("RGB")


def _phase(a, b):
    """Displacement of the best correlated scene detail, used only to seed the search."""
    window = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1])).astype(np.float32)
    fa, fb = [np.fft.rfft2((m - m.mean()) * window) for m in (a, b)]
    # On a repeated floor pattern a whole-tile camera move can look like
    # a stationary board. Reject references with a competing spatial period.
    periodic = np.fft.irfft2(fa * fa.conj())
    peak = float(periodic[0, 0])
    neighbours = np.arange(-7, 8)
    periodic[np.ix_(neighbours, neighbours)] = 0
    if peak <= 0 or periodic.max() > 0.86 * peak:
        return None
    power = fa * fb.conj()
    response = np.fft.irfft2(power / np.maximum(abs(power), 1e-5))
    iy, ix = np.unravel_index(np.argmax(response), response.shape)
    if response[iy, ix] < 0.065:
        return None
    h, w = response.shape
    return (ix if ix < w // 2 else ix - w, iy if iy < h // 2 else iy - h)


def _registration(previous, current):
    """Find a current-to-previous affine warp using independent board patches."""
    old, new = [np.asarray(im.convert("L"), dtype=np.float32) for im in (previous, current)]
    # Static scenes are common. Validate against a distributed textured grid
    # even if the FFT peak is the origin. One moving target is not an anchor.
    seed = _phase(old, new)
    if seed is None or abs(seed[0]) > 105 or abs(seed[1]) > 35:
        return None
    x, y = np.meshgrid(np.arange(20, 305, 20), np.arange(14, 117, 16))
    dx, dy = seed
    keep = (x + dx >= 10) & (x + dx < 310) & (y + dy >= 10) & (y + dy < 118)
    x, y = x[keep], y[keep]
    if len(x) < 18:
        return None
    sx, sy = np.meshgrid(np.arange(-6, 7, 2), np.arange(-6, 7, 2))
    px = x[:, None] + sx.ravel()
    py = y[:, None] + sy.ravel()
    target = new[py, px]
    texture = target.std(axis=1)
    # A single patch is vulnerable to particles, unit motion and repetitive
    # tiles. Reject ambiguous patches, then require agreement across the field.
    shifts = np.array([(i, j) for i in range(-3, 4) for j in range(-3, 4)])
    # A horizontal pan moves the foreground faster than the distant edge.
    # Add a second set of patch hypotheses following the 30-degree pitch.
    extras = np.rint((y - 64) * dx * 0.00236).astype(int)
    offsets = np.broadcast_to(shifts, (len(x), len(shifts), 2))
    if np.max(abs(extras)) >= 2:
        extra = offsets.copy()
        extra[:, :, 0] += extras[:, None]
        offsets = np.concatenate([offsets, extra], axis=1)
    left = px[:, None, :] + dx + offsets[:, :, 0, None]
    source = old[py[:, None, :] + dy + offsets[:, :, 1, None], left.clip(0, 319)]
    sad = np.abs(source - target[:, None, :]).mean(axis=-1)
    sad[(left[:, :, 0] < 0) | (left[:, :, -1] >= 320)] = np.inf
    best = sad.argmin(axis=1)
    per = np.arange(len(x))
    err = sad[per, best]
    alternate = sad.copy()
    candidates = offsets[per, best]
    alternate[np.linalg.norm(offsets - candidates[:, None, :], axis=-1) < 1.6] = np.inf
    good = (
        (texture > 6)
        & (err < np.minimum(20, texture * 0.65 + 2))
        & (alternate.min(axis=1) > err * 1.18 + 0.7)
    )
    coords = np.column_stack([x, y, np.ones(len(x))])[good]
    # Subpixel minima prevent slow camera drift from accumulating a whole
    # tile over a sequence of near-identical frames.
    deltas = (candidates + seed).astype(float)
    for axis, stride in enumerate((7, 1)):
        within = (best // stride) % 7
        middle = (within > 0) & (within < 6)
        lo = sad[per, (best - stride).clip(min=0)]
        hi = sad[per, (best + stride).clip(max=sad.shape[1] - 1)]
        middle &= np.isfinite(lo + hi) & (err > 0.1)
        d = (lo + hi - 2 * err)[middle]
        deltas[middle, axis] += (lo - hi)[middle] / np.maximum(2 * d, 1)
    deltas = deltas[good]
    inliers = np.ones(len(coords), dtype=bool)
    for radius in (1.5, 0.95):
        active = coords[inliers]
        if len(active) < 14 or np.ptp(active[:, 0]) < 120 or np.ptp(active[:, 1]) < 48:
            return None
        matrix = np.linalg.lstsq(active, deltas[inliers], rcond=None)[0]
        # Do not fit arbitrary rotation, deployment tilts, perspective changes
        # or strong zoom to an ordinary translational camera move.
        if (
            np.abs(matrix[[0, 0, 1], [0, 1, 1]]).max() > 0.08
            or abs(matrix[1, 0]) > 0.08
            and abs(matrix[1, 0] - matrix[2, 0] * 0.0028) > 0.035
        ):
            return None
        inliers = np.linalg.norm(coords @ matrix - deltas, axis=-1) < radius
    if inliers.sum() < 14 or inliers.mean() < 0.72:
        return None
    warp = _EYE.copy()
    warp[:2] += matrix.T
    if np.max(abs(_PROBES @ (warp - _EYE).T)) < 0.08:
        return _EYE
    return warp


def _components(mask):
    """Bounded scan-line components of the closed motion mask."""
    active = []
    for y in range(mask.height + 1):
        line = mask.crop((0, y, mask.width, y + 1)).tobytes() if y < mask.height else b""
        runs = [m.span() for m in _RUN.finditer(line)]
        if len(runs) > 85:
            return
        current = []
        for x, stop in runs:
            box = [x, y, stop, y + 1]
            for prior in active[:]:
                if x <= prior[2] and prior[0] <= stop:
                    box = [
                        min(box[0], prior[0]),
                        min(box[1], prior[1]),
                        max(box[2], prior[2]),
                        y + 1,
                    ]
                    active.remove(prior)
            current.append(box)
        yield from active
        active = current


def _mask(binary):
    return (
        Image.fromarray(binary.astype(np.uint8) * 255)
        .filter(ImageFilter.MaxFilter(3))
        .filter(ImageFilter.MinFilter(3))
    )


def _markers(rgb, *, boxes=False):
    # A map cut may leave no overlap at all. Coloured squares on known spawn
    # and goal tiles can provide an independent location fix for that view.
    r, g, b = np.moveaxis(rgb, 2, 0)
    for goal, pixels in (
        (False, (r > 165) & (r - g > 58) & (r - b > 45)),
        (True, (b > 161) & (b - r > 68) & (b - g > 12)),
    ):
        for x, y, u, v in _components(_mask(pixels)):
            w, h = u - x, v - y
            if not (
                9 <= w <= 36
                and 8 <= h <= 35
                and 0.65 <= w / h <= 1.8
                and 2 < x < u < 318
                and 2 < y < v < 126
            ):
                continue
            box = pixels[y:v, x:u]
            if not 0.12 < box.mean() < 0.8:
                continue
            if min(box.any(axis=0).mean(), box.any(axis=1).mean()) < 0.72:
                continue
            if boxes:
                yield goal, (x * 4 - 3, y * 4 + _TOP - 3, u * 4 + 3, v * 4 + _TOP + 3)
            else:
                yield goal, ((x + u) * 2, (y + v) * 2 + _TOP)


def _landmarks(image, marks, project, *, strict=False):
    """Uniquely match both map-marker colours on a horizontal camera path."""
    rgb = np.asarray(image, dtype=np.int16)
    matches = []
    for goal, xy in _markers(rgb):
        if len(matches) > 96:
            return None
        x, y = project(xy)
        for col, row in marks[goal]:
            if abs(y - row) <= (_TOLERANCE if strict else 0.41):
                matches.append((goal, col, row, col - x))
    fixes = []
    for *_, shift in matches:
        same = [m for m in matches if abs(m[-1] - shift) < 0.27]
        distinct = {m[:3] for m in same}
        if (
            len(distinct) < 2
            or len({m[0] for m in distinct}) < 2
            or np.ptp([p[1] for p in distinct]) < 2
        ):
            continue
        fixes.append((len(distinct), float(np.median([m[-1] for m in same]))))
    if not fixes:
        return None
    score, max_shift = max(fixes)
    if any(n == score and abs(s - max_shift) > 0.35 for n, s in fixes):
        return None
    if strict:
        # A median can look correct even if the two colours disagree. Require
        # every marker in the winning group to agree with one integer shift.
        dx = round(max_shift)
        if any(abs(m[-1] - dx) > _TOLERANCE for m in matches if abs(m[-1] - max_shift) < 0.27):
            return None
        return dx
    return max_shift


def _aligned(im, warp):
    if np.array_equal(warp, _EYE):
        return np.asarray(im, dtype=np.int16)
    return np.asarray(
        im.transform(
            _SIZE, Image.Transform.AFFINE, tuple(warp[:2].ravel()), Image.Resampling.BILINEAR
        ),
        dtype=np.int16,
    )


def _bodies(image, reference, older, warp, threshold, bars):
    """Keep newly occupied pixels, dropping a moving target's trailing ghost."""
    rgb = np.asarray(image, dtype=np.int16)
    old = _aligned(reference, warp)
    prior = _aligned(older, warp)
    motion = (abs(rgb - old).max(axis=2) >= threshold) & (abs(rgb - prior).max(axis=2) >= threshold)
    motion &= abs(prior - old).max(axis=2) < threshold
    # Do not use black padding introduced by the registration warp.
    valid = Image.new("L", _SIZE, 255).transform(
        _SIZE, Image.Transform.AFFINE, tuple(warp[:2].ravel())
    )
    motion &= np.asarray(valid) > 0
    if motion.mean() > 0.12:
        return []
    found = []
    for x, y, u, v in _components(_mask(motion)):
        w, h = u - x, v - y
        if not (3 <= w <= 26 and 6 <= h <= 33 and 0.22 <= w / h <= 1.55):
            continue
        if x < 4 or y < 3 or u >= 316 or v >= 126 or (v > 95 and x > 281):
            continue
        footprint = motion[y:v, x:u]
        if footprint.sum() < 25 or footprint.mean() < 0.25:
            continue
        pos = ((x + u) * 2, v * 4 + _TOP)
        if any(abs(a - pos[0]) < 60 and abs(b - pos[1]) < 92 for a, b in bars):
            continue
        # Visible friendly blue/green gauges, ranged effects, and glowing
        # projectiles must not manufacture a second, barless enemy.
        patch = rgb[max(0, y - 4) : v + 5, max(0, x - 4) : u + 4]
        r, g, b = np.moveaxis(patch, 2, 0)
        ally = ((g - r > 39) & (g - b > 15) & (g > 117)) | ((b - r > 61) & (b > 151) & (g > 92))
        if np.any(ally.sum(axis=1) >= max(5, w // 2)):
            continue
        body = rgb[y:v, x:u][footprint]
        if np.mean(body.max(axis=1) < 154) < 0.12 or np.mean(body.mean(axis=1) > 216) > 0.55:
            continue
        # Retain a coarse signature, never use frame motion alone to
        # associate observations of two different silhouettes.
        signature = (w, h, *body.mean(axis=0).tolist())
        found.append((pos, signature))
        if len(found) > 32:
            return []
    return found


@dataclass
class _State:
    sample: Image.Image
    pose: np.ndarray
    offset: float
    older: Image.Image | None


class Field:
    """Map the current field back to its verified opening projection."""

    def __init__(self, analysis, project, moving, barless, threshold):
        self.project = project
        self.moving = moving
        self.barless = barless
        self.threshold = threshold
        self.marks = (analysis.get("starts", ()), analysis.get("ends", ()))
        self._state = None
        self._last = None
        self._gap = True
        self._candidate = None
        self._anchored = False
        self._shift = None
        self._stable = 0
        self.pan_count = 0
        self.valid = not moving
        self.shifted = moving

    def reset(self):
        # Retain the last camera reference, but never use pre-gap pixels
        # to confirm a moving silhouette after an interruption.
        self._gap = True
        self._last = None
        self._shift = None
        self._stable = 0
        if self.moving:
            self.valid = False
            self.shifted = True
        if self._state:
            self._state.older = None

    @staticmethod
    def _moved(pose, offset):
        return abs(offset) > 0.09 or np.max(abs(_PROBES @ (pose - _EYE).T)) > 1.5

    def _locate(self, image, reference):
        if not self.moving:
            return _EYE, 0.0, _EYE
        if reference is None:
            shift = _landmarks(image, self.marks, self.project)
            return _EYE, shift or 0.0, None
        warp = _registration(reference.sample, image)
        if warp is not None:
            pose = reference.pose @ warp
            if (
                abs(pose[0, 1]) < 1
                and abs(pose[0, 0] - 1) < 0.08
                and abs(pose[1, 1] - 1) < 0.08
                and abs(pose[1, 0]) < 0.08
            ):
                return pose, reference.offset, warp
        return None

    def _point(self, state, pixel):
        x, y, _ = state.pose @ np.array((pixel[0] / 4, (pixel[1] - _TOP) / 4, 1))
        col, row = self.project((x * 4, y * 4 + _TOP))
        return float(col + state.offset), float(row)

    @staticmethod
    def _stationary(warp):
        # Half a quarter-scale pixel is two pixels in the 1280x720 viewport.
        return warp is not None and np.max(abs(_PROBES @ (warp - _EYE).T)) <= 0.5

    def _consistent(self, state, dx):
        """Check the world-space projection independently of the colour markers."""
        for x, y, _ in _PROBES:
            pixel = x * 4, y * 4 + _TOP
            col, row = self.project(pixel)
            a, b = self._point(state, pixel)
            if max(abs(a - col - dx), abs(b - row)) > _TOLERANCE:
                return False
        return True

    def _stabilize(self, warp):
        image = self._state.sample
        dx = _landmarks(image, self.marks, self.project, strict=True)
        if dx is not None and not self._consistent(self._state, dx):
            # The first view might have opened in mid-pan, with an obscured
            # origin. Discard that provisional pose when the first absolute
            # fix arrives. Never overwrite an established lock this way.
            if not self._anchored and self._stationary(warp):
                self.reset()
                self._candidate = self._shift = dx
                self._stable = 1
                self._state = _State(image, _EYE, dx, None)
                return True
            dx = None
        if dx is None:
            self._stable = 0
        elif self._shift == dx and self._stationary(warp):
            self._stable = min(self._stable + 1, 5)
            self._anchored = True
        else:
            self._stable = 1
        self._shift = dx
        return False

    def calibrated_shift(self, frames):
        if self.moving and self.valid and type(frames) is int and 2 <= frames <= self._stable:
            return self._shift
        return None

    def calibrated_fresh(self, frame, shift, frames):
        if type(shift) is not int or self.calibrated_shift(frames) != shift:
            return False
        image = _sample(frame)
        located = self._locate(image, self._state) if image is not None else None
        if located is None or not self._stationary(located[2]):
            return False
        return _landmarks(
            image, self.marks, self.project, strict=True
        ) == shift and self._consistent(_State(image, located[0], located[1], None), shift)

    def _detect(self, state, previous, warp, bars):
        items = [(self._point(state, p), None) for p in bars]
        if (
            self.barless
            and previous is not None
            and previous.older is not None
            and warp is not None
        ):
            candidates = _bodies(
                state.sample, previous.sample, previous.older, warp, self.threshold, bars
            )
            items.extend((self._point(state, p), sig) for p, sig in candidates)
        return items

    def observe(self, frame, bars):
        image = _sample(frame)
        if image is None:
            self.reset()
            return [], True
        if not self.moving and self._state is not None:
            # Fixed camera. Never follow motion through scene cuts or large
            # unrequested shifts affecting the whole field.
            old = np.asarray(self._state.sample.convert("L"), dtype=np.int16)
            new = np.asarray(image.convert("L"), dtype=np.int16)
            if (abs(old - new) > self.threshold).mean() > 0.18:
                self._state = None
        located = self._locate(image, self._state)
        if self._candidate is not None:
            confirmed = _landmarks(image, self.marks, self.project)
            if confirmed is None or abs(confirmed - self._candidate) > 0.18:
                self.reset()
                if confirmed is not None:
                    self._candidate = confirmed
                    self._state = _State(image, _EYE, confirmed, None)
                    self._stabilize(None)
                self.valid = False
                self.shifted = True
                return [], True
            if located is not None:
                self.pan_count += 1
                self._candidate = None
        if located is None:
            self.reset()
            offset = _landmarks(image, self.marks, self.project)
            if offset is None:
                return [], True
            # Never infer continuity through a scene cut. Two independently
            # matching marker observations are necessary for a fresh anchor.
            self._candidate = offset
            self._state = _State(image, _EYE, offset, None)
            self._stabilize(None)
            return [], True
        pose, offset, warp = located
        self._last = None if self._gap else self._state
        self._gap = False
        if (
            self.moving
            and self._last is not None
            and warp is not None
            and (self._moved(warp, 0) or not self.shifted and self._moved(pose, offset))
        ):
            self.pan_count += 1
        self.valid = not self.moving or warp is not None
        self.shifted = not self.valid or self._moved(pose, offset)
        older = None
        if self._last is not None and warp is not None and self.barless:
            older = Image.fromarray(_aligned(self._last.sample, warp).astype(np.uint8))
        self._state = _State(image, pose, offset, older)
        if self.moving and self._stabilize(warp):
            return [], True
        return self._detect(self._state, self._last, warp, bars), False

    def recheck(self, frame, bars):
        if not self.valid or self._state is None or self._last is None:
            return []
        image = _sample(frame)
        if image is None:
            return []
        located = self._locate(image, self._last)
        if located is None:
            return []
        pose, offset, warp = located
        return self._detect(_State(image, pose, offset, None), self._last, warp, bars)

    def fresh(self, frame):
        if not self.moving:
            return True
        if not self.valid or self.shifted or self._state is None:
            return False
        sample = _sample(frame)
        located = self._locate(sample, self._state) if sample is not None else None
        return located is not None and not self._moved(located[0], located[1])

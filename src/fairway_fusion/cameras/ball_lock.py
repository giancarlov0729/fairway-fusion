"""Confirm a stationary ball in two views before allowing a bench capture."""

from dataclasses import dataclass
from itertools import combinations, product
import json
import math

import cv2
import numpy as np

from fairway_fusion.calibration.stereo_calibration import CameraCalibration, triangulate_pair
from fairway_fusion.detection.ball_detector import detect_ball_candidates


SCAN_SAMPLES = 7
ARM_SAMPLES = 5
BALL_DIAMETER_M = .04267
MAX_FLIGHT_INTERVAL_S = .075
_ANGLES = np.linspace(0, 2 * np.pi, 48, endpoint=False)
_RIM = np.stack((np.cos(_ANGLES), np.sin(_ANGLES)))
_DX, _DY = np.meshgrid(np.arange(-.7, .71, .175), np.arange(-.7, .71, .175))
_INSIDE = _DX**2 + _DY**2 <= .7**2
_CORE = np.stack((_DX[_INSIDE], _DY[_INSIDE]))


class LockError(ValueError):
    """A failed check with an actionable message for the operator."""


class BallValidationError(LockError):
    """The cameras are usable, but the scene has yet to show one stable ball."""


def crop(image, box):
    x, y, width, height = box
    return image[y:y + height, x:x + width]


def _camera_label(index):
    return "Camera A" if index == 0 else "Camera B"


def _check_frames(pairs, cameras, minimum):
    if len(pairs) < minimum:
        raise LockError("Too few camera frames. Check both feeds and try again.")
    if any(tuple(frame.camera for frame in pair) != cameras for pair in pairs):
        raise LockError("Both camera views are required. Check camera connections.")
    for index in range(2):
        timestamps = [pair[index].metadata.get("SensorTimestamp") for pair in pairs]
        if all(isinstance(value, int) for value in timestamps) and any(
                right <= left for left, right in zip(timestamps, timestamps[1:])):
            raise LockError(f"{_camera_label(index)} frames stalled. Restart the camera preview.")
    for left, right in pairs:
        a, b = (frame.metadata.get("SensorTimestamp") for frame in (left, right))
        if isinstance(a, int) and isinstance(b, int) and abs(a - b) > 50_000_000:
            raise LockError("Camera views are too far apart in time. Check capture cadence and retry.")


def scan_empty_area(pairs, cameras, regions):
    """Build per-camera median references from an operator-confirmed empty mat."""
    _check_frames(pairs, cameras, SCAN_SAMPLES)
    references = {}
    for index, number in enumerate(cameras):
        zone = [_zone(pair[index].image, regions[number]) for pair in pairs]
        stack = np.stack(zone)
        median = np.median(stack, axis=0).astype(np.uint8)
        if np.mean(median <= 16) > .85 or np.mean(median >= 245) > .85:
            raise LockError(f"{_camera_label(index)} hitting area is too dark or overexposed. Adjust lighting and rescan.")
        change = np.abs(stack.astype(np.int16) - median)
        if np.max(np.mean(change > 15, axis=(1, 2))) > .035:
            raise LockError(f"{_camera_label(index)} saw movement or flicker. Clear the area, steady the unit and rescan.")
        references[number] = median
    return references


def _zone(image, box):
    x, y, width, height = box
    if (image.ndim != 2 or image.dtype != np.uint8 or x < 0 or y < 0
            or min(width, height) <= 0 or y + height > image.shape[0] or x + width > image.shape[1]):
        raise LockError("The hitting zone is outside the camera view. Check the camera profile.")
    return crop(image, box)


def _disk(image, center, radius):
    """Sample the inside of the silhouette, away from the changing background."""
    return _sample_pixels(image, center, radius, _CORE)


def _sample_pixels(image, center, radius, offsets):
    xx, yy = np.rint(np.asarray(center)[:, None] + radius * offsets).astype(int)
    return image[np.clip(yy, 0, image.shape[0] - 1),
                 np.clip(xx, 0, image.shape[1] - 1)].astype(np.int16)


def _rim_contrast(image, center, radius):
    inside = _sample_pixels(image, center, .86 * radius, _RIM)
    outside = _sample_pixels(image, center, 1.12 * radius, _RIM)
    return inside - outside


def _foreground(image, empty, box, label):
    zone = _zone(image, box)
    if zone.shape != empty.shape:
        raise LockError(f"{label} layout changed. Recalibrate the empty hitting area.")
    delta = zone.astype(np.int16) - empty
    shift = int(np.rint(np.median(delta)))
    delta -= shift
    if abs(shift) > 24 or np.mean(np.abs(delta) > 24) > .38:
        raise LockError(f"{label} scene or lighting changed. Clear the mat and recalibrate.")
    return zone, delta


def _stationary_match(zone, delta, texture, ball, hint):
    center, radius = ball["center"], ball["radius"]
    if hint is not None and math.dist(hint, center) > .5 * radius:
        return False
    rim = _rim_contrast(zone, center, radius)
    # A clean ball has a mostly smooth interior even when one side is shaded.
    # Shoe seams and laces can form plausible circular edges, but create many
    # small intensity changes inside. Allow a printed logo or a few marks.
    smooth_core = np.mean(_disk(texture, center, radius) <= 4)
    # A shaded ball can also darken the empty reference (bright floor behind the mat).
    # Require a changed interior and a mostly brighter, visible rim.
    visible_rim = np.abs(rim) >= 12
    covered_sectors = sum(sector.mean() >= .33 for sector in np.roll(visible_rim, 3).reshape(8, 6))
    return ((delta is None or np.mean(np.abs(_disk(delta, center, radius)) >= 15) >= .52)
            and visible_rim.mean() >= .65 and np.mean(rim >= 10) >= .50
            and covered_sectors >= 7 and smooth_core >= .80)


def _same_ball(first, second):
    radius = first["radius"]
    return (math.dist(first["center"], second["center"]) <= max(3, .25 * radius)
            and abs(radius - second["radius"]) <= max(3, .20 * radius))


def _changed_ball_outlines(zone, delta, min_radius, max_radius):
    """Fit the newly occupied patch even when the ball blends into the floor."""
    mask = (np.abs(cv2.GaussianBlur(delta, (5, 5), 0)) >= 12).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        (cx, cy), radius = cv2.minEnclosingCircle(contour)
        if not min_radius <= radius <= 1.25 * max_radius or cv2.contourArea(contour) < .48 * math.pi * radius**2:
            continue
        # A cast shadow can extend the changed patch a few pixels below the
        # actual rim. Rank nearby outlines by contrast along the image edge.
        best = None
        for dx in (-2, 0, 2):
            for dy in (-4, -2, 0, 2):
                center = (round(cx) + dx, round(cy) + dy)
                for r in range(max(min_radius, round(.77 * radius)), min(max_radius, round(radius)) + 1):
                    if min(center[0], center[1], zone.shape[1]-1-center[0], zone.shape[0]-1-center[1]) < r:
                        continue
                    rim = _rim_contrast(zone, center, r)
                    score = np.mean(np.clip(np.abs(rim), 0, 45)) + .3 * np.mean(np.clip(rim, 0, 45))
                    score -= .15 * (abs(dx) + abs(dy) + abs(r - radius))
                    if best is None or score > best[0]:
                        best = score, {"center": center, "radius": r, "circularity": float(np.mean(rim >= 10))}
        if best:
            yield best[1]


def _stationary_observations(frames, empty, box, min_radius, max_radius, hint, label):
    x, y, _, _ = box
    local_hint = None if hint is None else (hint[0] - x, hint[1] - y)
    patches = [_foreground(frame.image, empty, box, label) for frame in frames]
    textures = [cv2.absdiff(zone, cv2.GaussianBlur(zone, (7, 7), 0)) for zone, _ in patches]
    median = np.median([zone for zone, _ in patches], axis=0).astype(np.uint8)
    baseline_delta = median.astype(np.int16) - empty
    fixed = list(_changed_ball_outlines(median, baseline_delta, min_radius, max_radius))
    for ball in detect_ball_candidates(median, min_radius, max_radius, prefer_roundness=False):
        if not any(_same_ball(seed, ball) for seed in fixed):
            fixed.append(ball)
    observations = []
    for (zone, delta), texture in zip(patches, textures):
        balls = [seed for seed in fixed if _stationary_match(zone, delta, texture, seed, local_hint)]
        if not balls:
            # A moving or intermittently obscured ball needs an independent fit.
            balls = [ball for ball in detect_ball_candidates(zone, min_radius, max_radius, prefer_roundness=False)
                     if _stationary_match(zone, delta, texture, ball, local_hint)]
        observations.append(balls)
    seeds = [balls[0] for balls in observations if len(balls) == 1]
    if len(seeds) >= 2 and all(_same_ball(seeds[0], ball) for ball in seeds[1:]):
        # A club or a shoe can interrupt a clean circle fit. Check the same
        # position directly only when two independent fits agree on it.
        seed = {**seeds[0], "center": tuple(int(v) for v in np.rint(
                    np.median([ball["center"] for ball in seeds], axis=0))),
                "radius": round(float(np.median([ball["radius"] for ball in seeds])))}
        for index, ((zone, delta), texture, balls) in enumerate(zip(patches, textures, observations)):
            if not balls and _stationary_match(zone, delta, texture, seed, local_hint):
                observations[index] = [seed]
    return [[{**ball, "center": (ball["center"][0] + x, ball["center"][1] + y)} for ball in balls]
            for balls in observations]


def _appearance_observations(frames, box, min_radius, max_radius):
    """Check a candidate across live frames without an empty-mat reference."""
    x, y, _, _ = box
    zones = [_zone(frame.image, box) for frame in frames]
    median = np.median(zones, axis=0).astype(np.uint8)
    proposals = detect_ball_candidates(median, min_radius, max_radius, prefer_roundness=False)
    observations = []
    for zone in zones:
        texture = cv2.absdiff(zone, cv2.GaussianBlur(zone, (7, 7), 0))
        observations.append([
            {**ball, "center": (ball["center"][0] + x, ball["center"][1] + y)}
            for ball in proposals if _stationary_match(zone, None, texture, ball, None)
        ])
    return observations


@dataclass(frozen=True)
class StereoZone:
    cameras: dict
    lower_m: np.ndarray
    upper_m: np.ndarray
    diameter_m: float
    profile_name: str | None = None

    @classmethod
    def load(cls, path, cameras):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            lower, upper = (np.asarray(data[key], dtype=float) for key in ("center_min_m", "center_max_m"))
            diameter = float(data.get("ball_diameter_m", BALL_DIAMETER_M))
            if (lower.shape != (3,) or upper.shape != (3,) or not np.all(np.isfinite([lower, upper]))
                    or np.any(lower >= upper) or not .02 <= diameter <= .08):
                raise ValueError("invalid hitting bounds or ball diameter")
            profiles = {}
            for number in cameras:
                item = data["cameras"][str(number)]
                matrix, distortion, rotation, translation = (np.asarray(item[key], dtype=float)
                                                               for key in ("K", "distortion", "R", "t"))
                if (item["image_size"] != [640, 480] or matrix.shape != (3, 3) or rotation.shape != (3, 3)
                        or translation.size != 3 or distortion.size not in {4, 5, 8, 12, 14}
                        or not all(np.isfinite(value).all() for value in (matrix, distortion, rotation, translation))
                        or matrix[0, 0] <= 0 or matrix[1, 1] <= 0 or not np.allclose(matrix[2], [0, 0, 1])
                        or not np.allclose(rotation @ rotation.T, np.eye(3), atol=1e-5)
                        or not np.isclose(np.linalg.det(rotation), 1)):
                    raise ValueError(f"invalid calibration for camera {number}; expected 640x480")
                profiles[number] = CameraCalibration(matrix, distortion.reshape(-1), rotation,
                                                     translation.reshape(3), (640, 480))
            origins = [-(cam.R.T @ cam.t) for cam in profiles.values()]
            if np.linalg.norm(origins[0] - origins[1]) < .001:
                raise ValueError("camera centers have no usable separation")
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as error:
            raise LockError(f"Stereo profile could not be loaded: {error}") from error
        return cls(profiles, lower, upper, diameter, path.stem)

    def image_region(self, number):
        """Project the permitted ball volume, with room for the detector's rim checks."""
        camera = self.cameras[number]
        padding = .65 * self.diameter_m
        vertices = np.array(list(product(*zip(self.lower_m - padding, self.upper_m + padding))))
        if np.any(vertices @ camera.R[2] + camera.t[2] <= 0):
            raise LockError(f"Hitting volume is behind camera {number}. Check the stereo profile.")
        pixels = camera.project(vertices)
        if not np.all(np.isfinite(pixels)):
            raise LockError(f"Hitting volume cannot be projected in camera {number}. Check the stereo profile.")
        left, top = np.maximum(np.floor(pixels.min(axis=0)) - 5, 0).astype(int)
        right, bottom = np.minimum(np.ceil(pixels.max(axis=0)) + 6, camera.image_size).astype(int)
        if right <= left or bottom <= top:
            raise LockError(f"Hitting volume is not visible in camera {number}. Check the stereo profile.")
        return int(left), int(top), int(right - left), int(bottom - top)

    def matches(self, cameras, a, b):
        first, second = (self.cameras[number] for number in cameras)
        solution = triangulate_pair(a["center"], b["center"], first, second)
        if solution is None:
            return None
        point, error = solution
        if error > 2.5 or np.any(point < self.lower_m) or np.any(point > self.upper_m):
            return None
        for camera, ball in ((first, a), (second, b)):
            # Project a ball diameter along both image axes at the candidate's depth.
            axes = camera.R[:2] * (.5 * self.diameter_m)
            pixels = camera.project(np.concatenate((point + axes, point - axes)))
            expected = np.mean(np.linalg.norm(pixels[:2] - pixels[2:], axis=1)) / 2
            if not np.isfinite(expected) or not .72 * expected <= ball["radius"] <= 1.28 * expected:
                return None
        return point


@dataclass
class ConfirmedBall:
    balls: dict
    signatures: dict
    empty_signatures: dict
    position_m: list | None

    def evidence(self):
        return {"verification": "stereo" if self.position_m is not None else "two_view_appearance",
                "position_m": self.position_m, "camera_candidates": self.balls}

    def present(self, frame):
        """Check the original location only. Never acquire a replacement while armed."""
        ball = self.balls[frame.camera]
        current = _disk(frame.image, ball["center"], ball["radius"])
        locked, empty = self.signatures[frame.camera], self.empty_signatures.get(frame.camera)
        if (np.mean(np.abs(current - locked) <= 28) < .70
                or (empty is not None and np.mean(np.abs(current - empty) >= 12) < .50)):
            return False
        # A bright region filling this patch is insufficient. Look for a rim
        # at the original radius; absolute contrast allows for bright backgrounds.
        contrast = _rim_contrast(frame.image, ball["center"], ball["radius"])
        return bool(np.mean(np.abs(contrast) >= 12) >= .40)


def confirm_ball(pairs, cameras, regions, references, min_radius, max_radius, hints, stereo=None,
                 *, stereo_required=True):
    _check_frames(pairs, cameras, ARM_SAMPLES)
    observations = []
    accepted_frames = []
    missing = None
    views = [(_appearance_observations(frames, regions[number], min_radius, max_radius)
              if references is None else _stationary_observations(
                  frames, references[number], regions[number], min_radius, max_radius,
                  hints.get(number), _camera_label(i)))
             for i, (frames, number) in enumerate(zip(zip(*pairs), cameras))]
    for frames, candidates in zip(pairs, zip(*views)):
        if not all(candidates):
            if any(len(view) > 1 for view in candidates):
                raise BallValidationError("Multiple possible balls. Leave one ball visible in both boxes.")
            missing = "both cameras" if not any(candidates) else _camera_label(0 if not candidates[0] else 1)
            continue
        matches = []
        if stereo:
            for a in candidates[0]:
                for b in candidates[1]:
                    point = stereo.matches(cameras, a, b)
                    if point is not None:
                        matches.append((a, b, point))
            if not matches and stereo_required:
                raise BallValidationError("Views disagree or the ball is outside the physical hitting zone. Reposition the ball.")
        if not matches:
            matches = [(a, b, None) for a in candidates[0] for b in candidates[1]]
        if len(matches) != 1:
            raise BallValidationError("Multiple possible balls. Leave one ball visible in both boxes.")
        observations.append(matches[0])
        accepted_frames.append(frames)

    if len(observations) < len(pairs) - (references is not None):
        raise BallValidationError(f"No new ball confirmed in {missing}. Place one visible ball in the zone.")

    first = observations[0]
    for match in observations[1:]:
        if any(not _same_ball(a, b) for a, b in zip(first[:2], match[:2])):
            raise BallValidationError("Ball position or size was unstable. Let the ball settle.")

    position = None
    points = [obs[2] for obs in observations]
    if stereo and all(point is not None for point in points):
        if all(np.linalg.norm(point - points[0]) <= stereo.diameter_m * .35 for point in points[1:]):
            position = np.median(points, axis=0).tolist()
        elif stereo_required:
            raise BallValidationError("Ball position or size was unstable. Let the ball settle.")

    balls = dict(zip(cameras, observations[-1][:2]))
    signatures, empty_signatures = {}, {}
    for index, (number, ball) in enumerate(balls.items()):
        x, y, _, _ = regions[number]
        center, radius = ball["center"], ball["radius"]
        signatures[number] = np.median([_disk(pair[index].image, center, radius) for pair in accepted_frames], axis=0)
        if references is not None:
            empty_signatures[number] = _disk(references[number], (center[0] - x, center[1] - y), radius)
    return ConfirmedBall(balls, signatures, empty_signatures, position)


def confirm_next_ball(pairs, cameras, regions, references, min_radius, max_radius, hints, stereo, previous,
                      *, stereo_required=True):
    """Search the previous tee area first, using the original empty scan throughout."""
    if references is not None and previous and not hints:
        local_regions, local_references = {}, {}
        for camera in cameras:
            x, y, w, h = regions[camera]
            cx, cy = previous[camera]["center"]
            reach = 5 * previous[camera]["radius"]
            left, top = max(x, cx - reach), max(y, cy - reach)
            right, bottom = min(x + w, cx + reach + 1), min(y + h, cy + reach + 1)
            local_regions[camera] = (left, top, right - left, bottom - top)
            local_references[camera] = references[camera][top-y:bottom-y, left-x:right-x]
        try:
            return confirm_ball(pairs, cameras, local_regions, local_references, min_radius, max_radius, hints,
                                stereo, stereo_required=stereo_required)
        except LockError:
            # A player can tee up somewhere else within the original setup.
            pass
    return confirm_ball(pairs, cameras, regions, references, min_radius, max_radius, hints, stereo,
                        stereo_required=stereo_required)


def track_locked_flight(frames, lock, event_ns, min_radius, max_radius, *, strict=False):
    """Follow the confirmed tee identity on saved frames, with no global fallback."""
    summaries = {}
    for number, tee in lock.balls.items():
        previous = None
        last_seen_on_tee = None
        flight = []
        gap = 0
        status = "no_departure_confirmed"
        for frame in frames:
            elapsed = frame.host_ns - event_ns
            if frame.camera != number or elapsed < -850_000_000:
                continue
            if not flight and elapsed > 350_000_000:
                break
            if not flight and lock.present(frame):
                frame.ball = tee
                last_seen_on_tee = frame
            elif (elapsed >= -220_000_000 and previous is not None
                  and (flight or (last_seen_on_tee is not None
                                  and frame.host_ns - last_seen_on_tee.host_ns <= (
                                      50_000_000 if strict else 95_000_000)))):
                if flight and _frame_interval(frame, previous) > MAX_FLIGHT_INTERVAL_S:
                    status = "sampling_gap"
                    break
                candidate = _flight_candidate(frame, previous, flight, tee, last_seen_on_tee,
                                              min_radius, max_radius, lock.signatures[number] if strict else None)
                if candidate is None:
                    gap += 1
                    if flight and (strict or gap > 2):
                        status = "track_ended"
                        break
                else:
                    gap = 0
                    flight.append((frame, candidate))
                    status = "tracked"
            previous = frame
        if len(flight) >= 2:
            for frame, candidate in flight:
                frame.ball = candidate
        elif status != "sampling_gap":
            status = "no_departure_confirmed"
        summaries[number] = {
            "status": status,
            "flight_observations": len(flight) if len(flight) >= 2 else 0,
            "flight_sensor_timestamps_ns": [
                frame.metadata.get("SensorTimestamp") for frame, _ in flight
            ] if len(flight) >= 2 else [],
            "flight_centers_px": [
                list(candidate["center"]) for _, candidate in flight
            ] if len(flight) >= 2 else [],
            "flight_radii_px": [
                candidate["radius"] for _, candidate in flight
            ] if len(flight) >= 2 else [],
        }
    return summaries


def _frame_interval(frame, earlier):
    """Use the same camera's sensor clock for motion, independent of delivery jitter."""
    now = frame.metadata.get("SensorTimestamp")
    before = earlier.metadata.get("SensorTimestamp")
    if type(now) is int and type(before) is int and min(now, before) > 0:
        return (now - before) / 1e9
    return (frame.host_ns - earlier.host_ns) / 1e9


def _departure_candidates(frame, previous, background, tee, signature, reach, min_radius, max_radius,
                          prediction=None):
    """Propose outlines in the area the locked ball could have reached."""
    radius = tee["radius"]
    x, y = tee["center"] if prediction is None else map(int, np.rint(prediction))
    pad = math.ceil(reach + 1.6 * radius) if prediction is None else math.ceil(2.8 * radius)
    left, top = max(0, x - pad), max(0, y - pad)
    right, bottom = min(frame.image.shape[1], x + pad + 1), min(frame.image.shape[0], y + pad + 1)
    if left >= right or top >= bottom:
        return []
    zone = frame.image[top:bottom, left:right]
    blurred = cv2.GaussianBlur(zone, (5, 5), 0)
    change = cv2.absdiff(zone, background[top:bottom, left:right])
    texture = cv2.absdiff(zone, cv2.GaussianBlur(zone, (7, 7), 0))
    lo, hi = max(min_radius, round(.62 * radius)), min(max_radius, round(1.52 * radius))
    if hi <= lo:
        return []
    candidates = []
    for source in (blurred, cv2.GaussianBlur(change, (5, 5), 0)):
        circles = cv2.HoughCircles(source, cv2.HOUGH_GRADIENT, 1, max(8, lo),
                                   param1=60 if prediction is None else 55,
                                   param2=13 if prediction is None else 11, minRadius=lo, maxRadius=hi)
        if circles is None:
            continue
        for cx, cy, r in np.rint(circles[0]).astype(int).tolist():
            local = (cx, cy)
            center = (cx + left, cy + top)
            if (min(cx, cy, zone.shape[1] - 1 - cx, zone.shape[0] - 1 - cy) < r
                    or not max(4, .25 * radius) <= math.dist(center, tee["center"]) <= reach):
                continue
            if prediction is not None and math.dist(center, prediction) > max(9, .8 * radius):
                continue
            core = _disk(zone, local, r)
            delta = core - signature
            shift = np.median(delta)
            pattern_error = np.mean(np.abs(delta - shift))
            rim = np.abs(_rim_contrast(zone, local, r)) >= 10
            sectors = np.count_nonzero(np.roll(rim, 3).reshape(8, 6).mean(axis=1) >= .33)
            foreground = np.mean(_disk(change, local, r) >= 12)
            motion = np.mean(np.abs(core - _disk(previous.image, center, r)) >= 10)
            if foreground < .40:
                foreground = .75 * np.mean(_sample_pixels(change, local, r, _RIM) >= 12)
            if motion < .13:
                current_rim = _sample_pixels(zone, local, r, _RIM)
                previous_rim = _sample_pixels(previous.image, center, r, _RIM)
                motion = .65 * np.mean(np.abs(current_rim - previous_rim) >= 10)
            smooth = np.mean(_disk(texture, local, r) <= 4)
            if (abs(shift) > 58 or pattern_error > (26 if prediction is None else 29)
                    or rim.mean() < .52 or sectors < 6
                    or foreground < .40 or motion < .13 or smooth < .80):
                continue
            score = .35 * rim.mean() + .35 * smooth + .20 * foreground + .10 * motion - .005 * pattern_error
            candidates.append((float(score), {"center": center, "radius": r}))
    distinct = []
    separation = (.5 if prediction is None else .18) * radius
    for score, candidate in sorted(candidates, key=lambda pair: -pair[0]):
        if not any(math.dist(candidate["center"], other["center"]) <= separation for _, other in distinct):
            distinct.append((score, candidate))
    return distinct[:6]


def _check_missing_outline(early, choices, last_on_tee, tee, check):
    """Search a second time only where two observed outlines predict a ball."""
    observed = tuple(tuple(matches) for matches in choices)
    for missing, available in enumerate(choices):
        if available:
            continue
        neighbors = [i for i, matches in enumerate(observed) if matches and abs(i - missing) <= 2]
        predictions = []
        for a, b in combinations(neighbors, 2):
            dt = _frame_interval(early[b], early[a])
            if not .008 <= dt <= .042:
                continue
            for (_, first), (_, second) in product(observed[a][:3], observed[b][:3]):
                origin = np.asarray(tee["center"])
                point = np.asarray(first["center"])
                velocity = (np.asarray(second["center"]) - point) / dt
                speed = np.linalg.norm(velocity)
                if speed < 70 or velocity[1] >= 0:
                    continue
                lateral = np.array([-velocity[1], velocity[0]]) / speed
                advance = (point - origin) @ velocity / speed
                age = _frame_interval(early[a], last_on_tee)
                if abs((point - origin) @ lateral) > .8 * tee["radius"] or not 0 < advance <= speed * (age + .017):
                    continue
                center = point + velocity * _frame_interval(early[missing], early[a])
                if not any(math.dist(center, prior) < .6 * tee["radius"] for prior in predictions):
                    predictions.append(center)
        matches = [match for center in predictions[:4] for match in check(missing, center)]
        for score, ball in sorted(matches, key=lambda pair: -pair[0]):
            if not any(math.dist(ball["center"], other["center"]) < .5 * tee["radius"] for _, other in available):
                available.append((score, {**ball, "guided_search": True}))
            if len(available) == 6:
                break


def _departure_path(frames, choices, last_on_tee, tee):
    """Require three consistent observations with a trajectory back to the tee."""
    origin, radius = np.asarray(tee["center"]), tee["radius"]
    paths = []
    for indexes in combinations(range(len(frames)), 3):
        a, b, c = indexes
        if a > 1 or c - a > 3:
            continue
        dt = np.array([_frame_interval(frames[b], frames[a]), _frame_interval(frames[c], frames[b])])
        elapsed = _frame_interval(frames[a], last_on_tee)
        if np.any(dt < .008) or np.any(dt > .042) or dt.sum() < .025 or not 0 < elapsed <= .052:
            continue
        for candidates in product(*(choices[i] for i in indexes)):
            quality, balls = zip(*candidates)
            if sum(ball.get("guided_search", False) for ball in balls) > 1:
                continue
            centers = np.asarray([ball["center"] for ball in balls])
            radii = np.asarray([ball["radius"] for ball in balls])
            steps = np.diff(centers, axis=0)
            velocities = steps / dt[:, None]
            speeds = np.linalg.norm(velocities, axis=1)
            chord = centers[-1] - centers[0]
            length = np.linalg.norm(chord)
            if (min(speeds) < 70 or length < max(6, .45 * radius) or -chord[1] < max(3, .15 * radius)
                    or not .53 <= speeds[1] / speeds[0] <= 1.45
                    or velocities[0] @ velocities[1] < .94 * speeds[0] * speeds[1]
                    or not np.all((.62 <= radii[1:] / radii[:-1]) & (radii[1:] / radii[:-1] <= 1.42))):
                continue
            direction = chord / length
            from_tee = centers[0] - origin
            advance = from_tee @ direction
            perpendicular = np.array([-direction[1], direction[0]])
            error = abs(from_tee @ perpendicular)
            tee_overlap = .65 * radius if speeds[0] * .017 < .6 * radius else 0
            if error > max(5, .65 * radius) or not 0 < advance <= speeds[0] * (elapsed + .014) + tee_overlap:
                continue
            score = sum(quality) / 3 - .14 * error / radius - .04 * a - .015 * (c - a - 2)
            paths.append((score, tuple((frames[i], ball) for i, ball in zip(indexes, balls))))
    if not paths:
        return ()
    paths.sort(key=lambda item: -item[0])
    score, best = paths[0]
    by_time = {frame.host_ns: ball["center"] for frame, ball in best}
    for alternative_score, other in paths[1:]:
        if score - alternative_score > .045:
            break
        if any(frame.host_ns in by_time and math.dist(ball["center"], by_time[frame.host_ns]) > .65 * radius
               for frame, ball in other):
            return ()
    return best


def recover_locked_departure(frames, lock, event_ns, min_radius, max_radius):
    """Find a short, continuous flight when the first moving frames were ambiguous."""
    tracks = {}
    for camera, tee in lock.balls.items():
        stream = [frame for frame in frames if frame.camera == camera]
        before = [frame.image for frame in stream if -.45 <= (frame.host_ns - event_ns) / 1e9 <= -.16
                  and lock.present(frame)]
        if len(before) < 3:
            continue
        presence = [lock.present(frame) for frame in stream]
        start = next((i for i in range(1, len(stream) - 2)
                      if -.18 <= (stream[i].host_ns - event_ns) / 1e9 <= .22
                      and presence[i - 1] and not any(presence[i:i + 3])), None)
        if start is None:
            continue
        last_on_tee = stream[start - 1]
        background = np.median(before[::2], axis=0).astype(np.uint8)
        early = stream[start:start + 5]
        def check(index, prediction=None):
            frame = early[index]
            elapsed = _frame_interval(frame, last_on_tee)
            reach = tee["radius"] * min(24, max(6, 610 * elapsed))
            return _departure_candidates(frame, stream[start + index - 1], background, tee,
                                         lock.signatures[camera], reach, min_radius, max_radius, prediction)

        choices = [check(index) for index in range(len(early))]
        sequence = _departure_path(early, choices, last_on_tee, tee)
        if not sequence:
            _check_missing_outline(early, choices, last_on_tee, tee, check)
            sequence = _departure_path(early, choices, last_on_tee, tee)
        if sequence:
            tracks[camera] = sequence
    return tracks


def _flight_candidate(frame, previous, flight, tee, last_seen_on_tee, min_radius, max_radius, tee_signature=None):
    last_frame, last = flight[-1] if flight else (previous, tee)
    dt = _frame_interval(frame, last_frame)
    if not 0 < dt <= MAX_FLIGHT_INTERVAL_S:
        return None
    center = np.array(last["center"], dtype=float)
    radius = last["radius"]
    # At 60 fps a ball can travel several apparent radii per frame. Base
    # acquisition reach on the time since its last confirmed tee observation.
    heading = None
    if not flight:
        since_tee = _frame_interval(frame, last_seen_on_tee)
        reach = radius * min(16, max(6, 400 * since_tee))
    elif len(flight) == 1:
        rate = 520 if tee_signature is not None else 400
        reach = radius * min(12, max(2.8, rate * dt))
        heading = center - tee["center"]
    else:
        reach = 2.8 * radius
        older_frame, older = flight[-2]
        interval = _frame_interval(last_frame, older_frame)
        if interval > 0:
            center += (center - older["center"]) * (dt / interval)
    height, width = frame.image.shape
    pad = reach + 1.4 * radius
    x, y = max(0, math.floor(center[0] - pad)), max(0, math.floor(center[1] - pad))
    right, bottom = min(width, math.ceil(center[0] + pad)), min(height, math.ceil(center[1] + pad))
    lo, hi = max(min_radius, round(.65 * radius)), min(max_radius, round(1.40 * radius))
    if lo >= hi or min(right - x, bottom - y) <= 2 * lo:
        return None
    zone = frame.image[y:bottom, x:right]
    previous_zone = previous.image[y:bottom, x:right]
    difference = cv2.absdiff(zone, previous_zone)
    if tee_signature is not None:
        texture = cv2.absdiff(zone, cv2.GaussianBlur(zone, (7, 7), 0))
        last_signature = _disk(last_frame.image, last["center"], radius) if flight else tee_signature
    proposals = detect_ball_candidates(zone, lo, hi, prefer_roundness=False)
    # Against a shoe, pants leg, or bright wall the ball can be darker than
    # part of its backdrop. Motion supplies additional circle proposals.
    for motion in detect_ball_candidates(difference, lo, hi, prefer_roundness=False):
        if not any(math.dist(motion["center"], proposal["center"]) <= .65 * motion["radius"]
                   for proposal in proposals):
            proposals.append(motion)
    def validated(proposals):
        matches = []
        for proposal in proposals:
            point = (proposal["center"][0] + x, proposal["center"][1] + y)
            r = proposal["radius"]
            if math.dist(point, center) > reach or math.dist(point, tee["center"]) < .5 * tee["radius"]:
                continue
            if heading is not None:
                step = point - center
                alignment = .86 if tee_signature is not None else .5
                if np.dot(step, heading) <= alignment * np.linalg.norm(step) * np.linalg.norm(heading):
                    continue
            # A stationary reflection cannot win on shape alone.
            core = _disk(frame.image, point, r)
            changed = core - _disk(previous.image, point, r)
            rim = _rim_contrast(frame.image, point, r)
            if tee_signature is not None:
                delta = core - last_signature
                shift = np.median(delta)
                sectors = np.roll(np.abs(rim) >= 10, 3).reshape(8, 6)
                if (abs(shift) > (30 if flight else 38)
                        or abs(np.median(core - tee_signature)) > 56
                        or np.mean(np.abs(delta - shift)) > 24
                        or np.mean(_disk(texture, proposal["center"], r) <= 4) < .78
                        or np.count_nonzero(sectors.mean(axis=1) >= .33) < (6 if flight else 7)):
                    continue
            if (np.mean(np.abs(changed) > 12) >= .35 and np.mean(np.abs(rim) >= 10) >= .48
                    and np.std(core) <= 35):
                matches.append({**proposal, "center": point})
        return matches

    candidates = validated(proposals)
    if tee_signature is not None and not candidates:
        # An airborne ball can darken against a bright background. Look for
        # edges of either polarity only inside the ball's predicted search area.
        circles = cv2.HoughCircles(cv2.GaussianBlur(zone, (5, 5), 0), cv2.HOUGH_GRADIENT,
                                   1, max(12, lo), param1=60, param2=13, minRadius=lo, maxRadius=hi)
        if circles is not None:
            outlines = [{"center": (round(cx), round(cy)), "radius": round(r)} for cx, cy, r in circles[0]
                        if r <= cx < zone.shape[1] - r and r <= cy < zone.shape[0] - r]
            candidates = validated(outlines)
    return candidates[0] if len(candidates) == 1 else None

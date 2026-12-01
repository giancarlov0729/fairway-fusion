"""Estimate early ball flight from a side view and sensor timestamps."""

from collections import deque
from itertools import product
import math

import cv2
import numpy as np

from fairway_fusion.analysis.launch_angle import launch_metrics
from fairway_fusion.analysis.velocity import estimate_velocity
from fairway_fusion.cameras.ball_lock import BALL_DIAMETER_M, recover_locked_departure


def calibrate_plane(corners, width_m, height_m):
    """Map top-left, top-right, bottom-right, bottom-left pixels to X/Z meters."""
    corners = np.asarray(corners, dtype=np.float32)
    if (corners.shape != (4, 2) or not np.isfinite(corners).all()
            or not cv2.isContourConvex(corners) or cv2.contourArea(corners) < 2500):
        raise ValueError("Select four distinct corners of a large, visible rectangle in order")
    if not all(np.isfinite(value) and value > 0 for value in (width_m, height_m)):
        raise ValueError("Calibration dimensions must be positive meters")
    plane = np.float32([[0, height_m], [width_m, height_m], [width_m, 0], [0, 0]])
    return cv2.getPerspectiveTransform(corners, plane)


class TeeDeparture:
    """One-shot trigger on a rising, downrange departure from a stable tee position."""

    def __init__(self, corners, width_m, height_m):
        self.contour = np.asarray(corners, dtype=np.float32)
        self.transform = calibrate_plane(corners, width_m, height_m)
        self.rest = deque(maxlen=20)
        self.origin = None
        self.last_rest_ns = 0
        self.first_departure = None

    @property
    def ready(self):
        return self.origin is not None

    def observe(self, timestamp_ns, ball):
        if self.ready and timestamp_ns - self.last_rest_ns > 180_000_000:
            self.origin = self.first_departure = None
            self.rest.clear()
        if ball is None:
            if not self.ready:
                self.rest.clear()
            return None
        pixel = tuple(map(float, ball["center"]))
        if cv2.pointPolygonTest(self.contour, pixel, False) < 0:
            if not self.ready:
                self.rest.clear()
            return None
        position = cv2.perspectiveTransform(np.array([[pixel]]), self.transform)[0, 0]
        if not self.ready:
            if position[1] > .075:
                self.rest.clear()
                return None
            if self.rest:
                start_ns, start = self.rest[0]
                if (np.linalg.norm(position - start) > .012
                        or timestamp_ns - self.rest[-1][0] > 90_000_000):
                    self.rest.clear()
                elif len(self.rest) >= 4 and timestamp_ns - start_ns >= 250_000_000:
                    self.origin = np.median([p for _, p in self.rest], axis=0)
                    self.last_rest_ns = timestamp_ns
            self.rest.append((timestamp_ns, position))
            return None

        forward, rise = position - self.origin
        if np.linalg.norm(position - self.origin) <= .012:
            self.last_rest_ns = timestamp_ns
            self.first_departure = None
        elif forward >= .014 and rise >= .010:
            if self.first_departure is not None:
                first_ns, first_position = self.first_departure
                dx, dz = position - first_position
                if 0 < timestamp_ns - first_ns <= 100_000_000 and dx >= .004 and dz >= -.004:
                    return first_ns
                if timestamp_ns - first_ns <= 100_000_000:
                    return None
            if forward >= .3 * (timestamp_ns - self.last_rest_ns) / 1e9:
                self.first_departure = (timestamp_ns, position)
        else:
            self.first_departure = None
        return None


def measure_chip(frames, camera, event_ns, corners, width_m, height_m):
    """Fit the first rising segment, using sensor timestamps from one camera."""
    transform = calibrate_plane(corners, width_m, height_m)
    contour = np.asarray(corners, dtype=np.float32)
    result = dict(method="side_view_planar_early_flight", camera=camera,
                  corners_px=corners, width_m=width_m, height_m=height_m,
                  status="rejected", metrics=None)
    samples = []
    centers_by_sensor_time = {}
    for frame in frames:
        if frame.camera != camera or frame.ball is None:
            continue
        t = frame.metadata.get("SensorTimestamp")
        elapsed = (frame.host_ns - event_ns) / 1e9
        pixel = tuple(map(float, frame.ball["center"]))
        if (not isinstance(t, int) or t <= 0 or not -.8 <= elapsed <= .3
                or cv2.pointPolygonTest(contour, pixel, False) < 0):
            continue
        position = cv2.perspectiveTransform(np.array([[pixel]]), transform)[0, 0]
        centers_by_sensor_time[t] = list(frame.ball["center"])
        samples.append((t, elapsed, position, frame.ball["radius"]))

    baseline = [position for _, elapsed, position, _ in samples if -.8 <= elapsed <= -.22]
    if len(baseline) < 3:
        return {**result, "reason": "Stationary ball missing before impact in the calibrated view"}
    origin = np.median(baseline, axis=0)
    if np.median(np.linalg.norm(baseline - origin, axis=1)) > .012:
        return {**result, "reason": "Ball must stay still before the chip"}

    flight = []
    for t, elapsed, position, radius in samples:
        if elapsed < -.22:
            continue
        x, z = position - origin
        if x < .008 or z < .008:
            if flight:
                break
            continue
        if flight:
            previous_ns, previous, previous_radius = flight[-1]
            dt = (t - previous_ns) / 1e9
            dx, dz = position - previous
            if (not 0 < dt <= .055 or t - flight[0][0] > 120_000_000
                    or dx < -.004 or dz < -.006
                    or not .65 <= radius / previous_radius <= 1.5):
                break
        flight.append((t, position, radius))

    if len(flight) < 3 or flight[-1][0] - flight[0][0] < 25_000_000:
        return {**result, "reason": "Need three rising ball detections inside the calibration area"}
    return _fit_flight(flight, {**result,
                                "flight_sensor_timestamps_ns": [point[0] for point in flight],
                                "flight_centers_px": [centers_by_sensor_time[point[0]] for point in flight]})


def _fit_flight(flight, result):
    times = np.array([(t - flight[0][0]) / 1e9 for t, _, _ in flight])
    positions = np.array([[x, 0, z] for _, (x, z), _ in flight])
    velocity = estimate_velocity(positions, times)
    fitted = positions.mean(axis=0) + (times[:, None] - times.mean()) * velocity
    residual = float(np.max(np.linalg.norm(positions - fitted, axis=1)))
    if velocity[0] <= 0 or velocity[2] <= 0 or residual > .02:
        return {**result, "reason": "Early-flight detections do not fit a rising chip"}
    metrics = launch_metrics(velocity)
    del metrics["launch_direction_deg"]
    return {**result, "status": "estimated", "metrics": metrics,
            "sample_count": len(flight), "positions_m": positions[:, [0, 2]].tolist(),
            "sensor_elapsed_s": times.tolist(), "fit_max_error_m": residual}


def measure_image_motion(camera, sensor_timestamps_ns, centers_px):
    """Estimate image motion from accepted tracking points on one camera clock."""
    samples = [(timestamp, center) for timestamp, center in zip(sensor_timestamps_ns, centers_px)
               if type(timestamp) is int and timestamp > 0]
    if len(samples) < 2:
        return None
    start_ns = samples[0][0]
    early = [(timestamp, center) for timestamp, center in samples if timestamp - start_ns <= 120_000_000]
    if len(early) < 2:
        return None
    stamps, centers = zip(*early)
    times = np.asarray([(t - start_ns) / 1e9 for t in stamps])
    gaps = np.diff(times)
    min_span, max_gap = (.008, .055) if len(early) == 2 else (.025, .075)
    if times[-1] < min_span or np.any(gaps <= 0) or np.any(gaps > max_gap):
        return None
    positions = np.asarray(centers, dtype=float)
    centered_times = times - times.mean()
    centered_positions = positions - positions.mean(axis=0)
    vx, vy = velocity = centered_times @ centered_positions / (centered_times @ centered_times)
    residual = float(np.linalg.norm(centered_positions - centered_times[:, None] * velocity, axis=1).max())
    speed = math.hypot(vx, vy)
    span = speed * times[-1]
    # A long traversal still needs tight agreement in pixels. In a lab clip
    # the old tracker jumped from the ball to the club shaft and followed it
    # downrange, giving a large travel span with a visibly wrong angle.
    if span < 5 or residual > max(3, min(8, span * .08)):
        return None
    return {"camera": camera, "speed_px_s": speed, "angle_deg": math.degrees(math.atan2(-vy, abs(vx))),
            "horizontal": "right" if vx > 0 else "left" if vx < 0 else None,
            "sample_count": len(stamps), "fit_max_error_px": residual if len(stamps) > 2 else None,
            "flight_sensor_timestamps_ns": list(stamps)}


def _initial_projected_motion(stamps, centers, tee_radius, *, recovered=False):
    """Use the first segment when a third tracked point supports its direction."""
    intervals = np.diff(stamps) / 1e9
    if np.any(intervals < .008) or np.any(intervals > .055) or intervals.sum() < .025:
        return None
    steps = np.diff(centers, axis=0)
    velocities = steps / intervals[:, None]
    speeds = np.linalg.norm(velocities, axis=1)
    if speeds[0] == 0 or not (.58 if recovered else .65) <= speeds[1] / speeds[0] <= 1.25:
        return None
    if velocities[0] @ velocities[1] < .96 * speeds[0] * speeds[1]:
        return None
    direction = centers[-1] - centers[0]
    distance = np.linalg.norm(direction)
    if distance == 0:
        return None
    perpendicular = np.array([-direction[1], direction[0]]) / distance
    residual = abs(steps[0] @ perpendicular)
    if residual > (.50 if recovered else .35) * tee_radius:
        return None
    vx, vy = velocities[0]
    return {"speed_px_s": float(speeds[0]), "angle_deg": math.degrees(math.atan2(-vy, abs(vx))),
            "fit_max_error_px": float(residual), "fit_model": "initial_segment"}


def measure_ball_scaled_flight(camera, track, tee, *, allow_initial_segment=False, recovered=False,
                               diameter_m=BALL_DIAMETER_M):
    """Estimate projected flight with meters per pixel at the stationary ball."""
    result = {"method": "ball_diameter_side_view", "camera": camera,
              "status": "rejected", "metrics": None}
    if not tee:
        return {**result, "reason": "The stationary ball was not measured in this view."}
    stamps = track.get("flight_sensor_timestamps_ns", ())
    centers = track.get("flight_centers_px", ())
    radii = track.get("flight_radii_px", ())
    if len(stamps) != len(centers) or len(stamps) != len(radii) or len(stamps) < 3:
        return {**result, "reason": "Need at least three early airborne detections with a measured ball outline."}

    tee_center = np.asarray(tee["center"], dtype=float)
    tee_radius = float(tee["radius"])
    if (not np.isfinite(tee_radius) or tee_radius <= 0 or tee_center.shape != (2,)
            or not np.isfinite(tee_center).all()):
        return {**result, "reason": "The stationary ball outline could not provide a scale."}
    meters_per_pixel = diameter_m / (2 * tee_radius)
    min_scale, max_scale = (.62, 1.52) if recovered else (.73, 1.33)
    # Use only the start of the flight. Later points can be obscured by the
    # enclosure, or seen at a substantially different depth and image scale.
    for count in range(min(4, len(stamps)), 2, -1):
        selected_stamps = stamps[:count]
        selected_centers = np.asarray(centers[:count], dtype=float)
        selected_radii = np.asarray(radii[:count], dtype=float)
        if (not all(type(t) is int and t > 0 for t in selected_stamps)
                or selected_stamps[-1] - selected_stamps[0] > 85_000_000
                or any(not 0 < after - before <= 55_000_000 for before, after in zip(selected_stamps, selected_stamps[1:]))
                or selected_centers.shape != (count, 2) or not np.isfinite(selected_centers).all()
                or not np.all((min_scale * tee_radius <= selected_radii) & (selected_radii <= max_scale * tee_radius))):
            continue
        motion = measure_image_motion(camera, selected_stamps, selected_centers)
        if motion is None and allow_initial_segment and count == 3:
            motion = _initial_projected_motion(selected_stamps, selected_centers, tee_radius, recovered=recovered)
        if motion is None:
            continue
        path = selected_centers[-1] - selected_centers[0]
        speed = motion["speed_px_s"]
        length = np.linalg.norm(path)
        if length < (max(6, .45 * tee_radius) if recovered else 2 * tee_radius):
            continue
        direction = path / length
        from_tee = selected_centers[0] - tee_center
        advance = float(from_tee @ direction)
        cross_track_error = np.linalg.norm(from_tee - advance * direction)
        if not (0 < advance <= .095 * speed and cross_track_error <= 1.4 * tee_radius):
            continue
        positions = (selected_centers - tee_center) * [meters_per_pixel, -meters_per_pixel]
        return {**result, "status": "estimated",
                "metrics": {"speed_m_s": speed * meters_per_pixel,
                            "launch_angle_deg": motion["angle_deg"]},
                "sample_count": count, "flight_sensor_timestamps_ns": list(selected_stamps),
                "flight_centers_px": selected_centers.tolist(), "positions_m": positions.tolist(),
                "sensor_elapsed_s": [(t - selected_stamps[0]) / 1e9 for t in selected_stamps],
                "fit_max_error_m": motion["fit_max_error_px"] * meters_per_pixel,
                "fit_model": motion.get("fit_model", "constant_velocity"),
                "scale_ball_diameter_m": diameter_m, "scale_ball_diameter_px": 2 * tee_radius}
    return {**result, "reason": "Early detections did not trace a consistent path from the stationary ball at that scale."}


def measure_recovered_departure(frames, lock, event_ns, min_radius, max_radius, *, tracking,
                                 diameter_m=BALL_DIAMETER_M):
    """Measure and mark only a recovered sequence that also passes the launch fit."""
    for camera, sequence in recover_locked_departure(frames, lock, event_ns, min_radius, max_radius).items():
        track = {"status": "tracked", "flight_observations": len(sequence),
                 "flight_sensor_timestamps_ns": [frame.metadata.get("SensorTimestamp") for frame, _ in sequence],
                 "flight_centers_px": [list(ball["center"]) for _, ball in sequence],
                 "flight_radii_px": [ball["radius"] for _, ball in sequence]}
        tee = lock.balls[camera]
        result = measure_ball_scaled_flight(camera, track, tee, allow_initial_segment=True, recovered=True,
                                            diameter_m=diameter_m)
        if result["metrics"]:
            for frame, ball in sequence:
                frame.ball = ball
            tracking[camera] = track
            return {**result, "tracking": "tee_anchored_recovery", "flight_radii_px": track["flight_radii_px"],
                    "capture_region_px": capture_region(sequence[0][0].image.shape, tee)}
    return None


_RIM_ANGLES = np.linspace(0, 2 * np.pi, 48, endpoint=False)
_RIM_OFFSETS = np.stack((np.cos(_RIM_ANGLES), np.sin(_RIM_ANGLES)), axis=1)


def _circles(image, minimum, maximum, *, threshold=16):
    circles = cv2.HoughCircles(image, cv2.HOUGH_GRADIENT, 1, 13, param1=65, param2=threshold,
                              minRadius=minimum, maxRadius=maximum)
    return circles[0] if circles is not None else ()


def _ring(image, center, radius, scale):
    xx, yy = np.rint(center + radius * scale * _RIM_OFFSETS).astype(int).T
    return image[np.clip(yy, 0, image.shape[0] - 1), np.clip(xx, 0, image.shape[1] - 1)].astype(np.int16)


def recover_short_chip(frames, event_ns, result, tee_region, max_radius):
    """Recover an early flight from round objects that change between saved frames."""
    if not tee_region or result.get("metrics"):
        return result
    x, y, width, height = tee_region
    tee_click = np.array([x + width / 2, y + height / 2])
    reference = [f.image for f in frames if -.28 <= (f.host_ns - event_ns) / 1e9 <= -.095]
    if len(reference) < 3:
        return result
    median = cv2.GaussianBlur(np.median(reference, axis=0).astype(np.uint8), (5, 5), 0)
    tee_choices = []
    for cx, cy, radius in _circles(median, 12, min(max_radius, 42)):
        center = np.array([cx, cy])
        distance = np.linalg.norm(center - tee_click)
        if distance > 38:
            continue
        rim = _ring(median, center, radius, .87) - _ring(median, center, radius, 1.12)
        support = np.mean(rim > 10)
        if support >= .48:
            tee_choices.append((distance - 12 * support - .15 * (cy - tee_click[1]), center, radius))
    if not tee_choices:
        return result
    _, tee_center, tee_radius = min(tee_choices, key=lambda candidate: candidate[0])
    corners = result["corners_px"]
    contour = np.asarray(corners, dtype=np.float32)
    if cv2.pointPolygonTest(contour, tuple(map(float, tee_center)), False) < 0:
        return result
    transform = calibrate_plane(corners, result["width_m"], result["height_m"])

    def project(pixel):
        return cv2.perspectiveTransform(np.array([[pixel]], dtype=float), transform)[0, 0]

    origin = project(tee_center)
    candidates = []
    previous = None
    for frame in frames:
        elapsed = (frame.host_ns - event_ns) / 1e9
        if not -.09 <= elapsed <= .16:
            continue
        blurred = cv2.GaussianBlur(frame.image, (5, 5), 0)
        change = cv2.absdiff(blurred, previous) if previous is not None else None
        previous = blurred
        sensor_ns = frame.metadata.get("SensorTimestamp")
        if change is None or not isinstance(sensor_ns, int) or sensor_ns <= 0:
            continue
        height, width = frame.image.shape
        proposals = []
        for cx, cy, radius in _circles(blurred, max(6, int(.53 * tee_radius)),
                                       min(max_radius, round(1.45 * tee_radius)), threshold=14):
            if not 1.1 * radius <= cx < width - 1.1 * radius or not 1.1 * radius <= cy < height - 1.1 * radius:
                continue
            if cv2.pointPolygonTest(contour, (float(cx), float(cy)), False) < 0:
                continue
            position = project((cx, cy))
            if np.any(position - origin < .008):
                continue

            center = np.array([cx, cy])
            motion = np.mean(_ring(change, center, radius, .65) > 11)
            edge = np.mean(abs(_ring(blurred, center, radius, .89) - _ring(blurred, center, radius, 1.08)) > 10)
            if motion >= .45 and edge >= .39:
                ball = {"center": (round(float(cx)), round(float(cy))),
                        "radius": round(float(radius)), "circularity": float(edge)}
                proposals.append((frame, sensor_ns, position, ball, motion * edge))
        candidates.append(sorted(proposals, key=lambda p: -p[4])[:4])

    best = None
    for a, b, c in zip(candidates, candidates[1:], candidates[2:]):
        for first, middle, last in product(a, b, c):
            points = (first, middle, last)
            t0, t1, t2 = (p[1] for p in points)
            if not (0 < t1 - t0 <= 55_000_000 and 0 < t2 - t1 <= 55_000_000 and t2 - t0 >= 25_000_000):
                continue
            p0, p1, p2 = (p[2] for p in points)
            if np.any(np.diff([p0, p1, p2], axis=0) < [.008, -.003]):
                continue
            span = p2 - p0
            if span[0] < .035 or span[1] < .010:
                continue
            if any(not .65 <= after[3]["radius"] / before[3]["radius"] <= 1.5
                   for before, after in zip(points, points[1:])):
                continue
            error = np.linalg.norm(p1 - (p0 + span * (t1 - t0) / (t2 - t0)))
            start_ratio = (p0[0] - origin[0]) / span[0]
            if error > .014 or abs(p0[1] - start_ratio * span[1] - origin[1]) > .045:
                continue
            first_elapsed = (first[0].host_ns - event_ns) / 1e9
            score = sum(p[4] for p in points) / 3 - 12 * error - 8 * max(0, first_elapsed)
            if best is None or score > best[0]:
                best = score, points
    if best is None:
        return result
    points = best[1]
    fit = _fit_flight([(p[1], p[2], p[3]["radius"]) for p in points],
                      {key: value for key, value in result.items() if key != "reason"})
    if fit.get("metrics"):
        for frame, _, _, ball, _ in points:
            frame.ball = ball
        fit.update(tracking="motion_confirmed_short_flight", tee_center_px=tee_center.tolist(),
                   flight_centers_px=[p[3]["center"] for p in points])
    return fit


def capture_region(shape, tee):
    """Bound early flight in either direction using the apparent ball size."""
    h, w = shape[:2]
    x, y = tee["center"]
    r = tee["radius"]
    left, top = max(0, int(x - 32 * r)), max(0, int(y - 24 * r))
    right, bottom = min(w, math.ceil(x + 32 * r + 1)), min(h, math.ceil(y + 8 * r + 1))
    return left, top, right - left, bottom - top


def _moving_outlines(previous, image, region, radius):
    """Rank changed, rim-supported circles in the current image."""
    x, y, w, h = region
    zone = image[y:y + h, x:x + w]
    change = cv2.absdiff(zone, previous[y:y + h, x:x + w])
    points = []
    for cx, cy, r in _circles(zone, max(5, int(.73 * radius)), math.ceil(1.33 * radius), threshold=16):
        p = np.array([cx, cy])
        if min(cx, cy, w - 1 - cx, h - 1 - cy) < r:
            continue
        motion = np.mean(_ring(change, p, r, .65) > 12)
        edge = np.mean(abs(_ring(zone, p, r, .86) - _ring(zone, p, r, 1.12)) > 12)
        if motion >= .50 and edge >= .50:
            points.append((motion * edge, [float(cx + x), float(cy + y)], float(r)))
    return sorted(points, reverse=True)[:5]


def recover_ball_scaled_flight(frames, camera, event_ns, tee=None):
    """Follow moving outlines from a stationary ball in the buffered side view."""
    stream = sorted((f for f in frames if f.camera == camera), key=lambda f: f.host_ns)
    before = [f.image for f in stream if -.35 <= (f.host_ns - event_ns) / 1e9 <= -.10]
    flight = [f for f in stream if -.09 <= (f.host_ns - event_ns) / 1e9 <= .16]
    if len(before) < 3 or len(flight) < 4:
        return None
    reference = cv2.GaussianBlur(np.median(before, axis=0).astype(np.uint8), (5, 5), 0)
    images = [cv2.GaussianBlur(f.image, (5, 5), 0) for f in flight]
    after = np.median(images[-3:], axis=0).astype(np.uint8)
    tees = [tee] if tee else []
    if tee is None:
        for x, y, r in _circles(reference, 10, 40, threshold=16):
            center = np.array([x, y])
            rim = _ring(reference, center, r, .86) - _ring(reference, center, r, 1.12)
            if np.mean(rim > 10) >= .50:
                tees.append({"center": [float(x), float(y)], "radius": float(r)})
    estimates = []
    for origin in tees:
        center = np.asarray(origin["center"])
        radius = origin["radius"]
        departure = _ring(reference, center, radius, .65) - _ring(after, center, radius, .65)
        if np.mean(abs(departure) > 15) < .65:
            continue
        region = capture_region(reference.shape, origin)
        candidates = [_moving_outlines(previous, image, region, radius)
                      for previous, image in zip(images, images[1:])]
        for i, triples in enumerate(zip(candidates, candidates[1:], candidates[2:])):
            stamps = [f.metadata.get("SensorTimestamp") for f in flight[i + 1:i + 4]]
            for points in product(*triples):
                centers = [p[1] for p in points]
                radii = [p[2] for p in points]
                result = measure_ball_scaled_flight(camera, dict(flight_sensor_timestamps_ns=stamps,
                    flight_centers_px=centers, flight_radii_px=radii), origin)
                if result["metrics"]:
                    score = sum(p[0] for p in points) / 3 - result["fit_max_error_m"] / BALL_DIAMETER_M
                    estimates.append((score, {**result, "flight_radii_px": radii,
                        "tee_center_px": center.tolist(), "capture_region_px": region}))
    return max(estimates, key=lambda item: item[0])[1] if estimates else None

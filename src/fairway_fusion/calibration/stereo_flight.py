"""Fit calibrated rays at their individual sensor exposure timestamps."""

from itertools import product

import numpy as np

from fairway_fusion.analysis.carry import G
from fairway_fusion.analysis.launch_angle import launch_metrics
from fairway_fusion.calibration.stereo_calibration import triangulate_pair
from fairway_fusion.cameras.ball_lock import _departure_candidates


def measure_stereo_launch(cameras, tracks, resting_m):
    """Estimate a 3D launch without treating free-running frames as simultaneous."""
    if resting_m is None or len(cameras) != 2:
        return None
    streams = {}
    for number in cameras:
        track = tracks[number]
        stamps = track["flight_sensor_timestamps_ns"]
        pixels = track["flight_centers_px"]
        if len(stamps) != len(pixels) or len(stamps) < 2 or any(type(t) is not int or t <= 0 for t in stamps):
            return None
        if any(not 0 < b - a <= 42_000_000 for a, b in zip(stamps, stamps[1:])):
            return None
        streams[number] = list(zip(stamps[:4], pixels[:4]))

    for limit in (4, 3):
        selected = {n: stream[:limit] for n, stream in streams.items()}
        first = min(stream[0][0] for stream in selected.values())
        overlap_start = max(stream[0][0] for stream in selected.values())
        overlap_end = min(stream[-1][0] for stream in selected.values())
        if overlap_end - overlap_start < 14_000_000:
            continue
        samples = [(n, stamp, np.asarray(pixel), (stamp - first) / 1e9)
                   for n, stream in selected.items() for stamp, pixel in stream]
        if len(samples) < 5 or max(s[3] for s in samples) > .10:
            continue
        result = _fit_rays(cameras, samples, np.asarray(resting_m, dtype=float))
        if result:
            return result
    return None


def _fit_rays(cameras, samples, resting):
    gravity = np.array([0, 0, -G])
    equations, rhs = [], []
    for number, _, pixels, elapsed in samples:
        camera = cameras[number]
        ray = camera.undistort(pixels)
        constraint = camera.R[:2] - ray[:, None] * camera.R[2]
        equations.extend(np.column_stack((constraint, constraint * elapsed / .04)))
        rhs.extend(ray * camera.t[2] - camera.t[:2] - constraint @ (.5 * gravity * elapsed**2))
    fit, _, rank, singular = np.linalg.lstsq(equations, rhs, rcond=None)
    if rank < 6 or singular[-1] < .005 * singular[0]:
        return None
    initial, velocity = fit[:3], fit[3:] / .04
    speed2 = velocity @ velocity
    if speed2 <= .01:
        return None
    launch_t = float((resting - initial) @ velocity / speed2)
    origin = initial + velocity * launch_t + .5 * gravity * launch_t**2
    launch_velocity = velocity + gravity * launch_t
    if (not -.075 <= launch_t <= .012 or np.linalg.norm(origin - resting) > .035
            or launch_velocity[2] <= .05 or np.linalg.norm(launch_velocity) > 100):
        return None
    errors = []
    for number, _, pixels, elapsed in samples:
        camera = cameras[number]
        point = initial + velocity * elapsed + .5 * gravity * elapsed**2
        if camera.R[2] @ point + camera.t[2] <= 0:
            return None
        errors.append(float(np.linalg.norm(camera.project(point)[0] - pixels)))
    if max(errors) > 3.5:
        return None
    return {"method": "calibrated_stereo", "metrics": launch_metrics(launch_velocity), "status": "estimated",
            "sample_count": len(samples), "max_reprojection_error_px": max(errors),
            "launch_position_m": resting.tolist(),
            "stereo_samples": [{"camera": n, "sensor_timestamp_ns": stamp, "center_px": pixel.tolist()}
                               for n, stamp, pixel, _ in samples]}


def recover_stereo_view(frames, event_ns, cameras, tracks, lock, min_radius, max_radius):
    """Use a verified view to locate actual outlines in the other view."""
    if lock.position_m is None:
        return None
    for weak, strong in (tuple(cameras), tuple(reversed(cameras))):
        track = tracks[strong]
        stamps = track["flight_sensor_timestamps_ns"][:4]
        pixels = track["flight_centers_px"][:4]
        if (len(stamps) < 3 or tracks[weak]["flight_observations"] >= 3
                or any(type(t) is not int or t <= 0 for t in stamps)
                or any(not 0 < b - a <= 42_000_000 for a, b in zip(stamps, stamps[1:]))):
            continue
        source, target = cameras[strong], cameras[weak]
        directions = np.array([source.undistort(pixel) for pixel in pixels])
        origin = -source.R.T @ source.t
        stream = [frame for frame in frames if frame.camera == weak]
        before = [frame.image for frame in stream if -.4 <= (frame.host_ns - event_ns) / 1e9 <= -.16
                  and lock.present(frame)]
        if len(before) < 3:
            continue
        reference = np.median(before[::2], axis=0).astype(np.uint8)
        tee = lock.balls[weak]
        observations = []
        for index, frame in enumerate(stream[1:], 1):
            stamp = frame.metadata.get("SensorTimestamp")
            if type(stamp) is not int or not stamps[0] - 9_000_000 <= stamp <= stamps[-1] + 9_000_000:
                continue
            i = max(0, min(len(stamps) - 2, np.searchsorted(stamps, stamp) - 1))
            blend = (stamp - stamps[i]) / (stamps[i + 1] - stamps[i])
            xy = directions[i] + blend * (directions[i + 1] - directions[i])
            ray = source.R.T @ np.append(xy, 1)
            if abs(ray[1]) < .08:
                continue
            depth = (lock.position_m[1] - origin[1]) / ray[1]
            if depth <= 0:
                continue
            point = origin + depth * ray
            prediction = target.project(point)[0]
            if not np.isfinite(prediction).all() or np.linalg.norm(prediction - tee["center"]) < .40 * tee["radius"]:
                continue
            peer = source.project(point)[0]
            reach = np.linalg.norm(prediction - tee["center"]) + tee["radius"]
            candidates = _departure_candidates(frame, stream[index - 1], reference, tee,
                                                lock.signatures[weak], reach, min_radius, max_radius, prediction)
            verified = []
            for score, ball in candidates:
                match = triangulate_pair(peer, ball["center"], source, target)
                if match is not None and match[1] <= 4.0 and np.linalg.norm(match[0] - point) <= .13:
                    verified.append((score - .025 * match[1], ball))
            verified.sort(key=lambda item: -item[0])
            if verified:
                observations.append((frame, verified[:3]))
        if not 2 <= len(observations) <= 5:
            continue
        fits = []
        for candidates in product(*(choices for _, choices in observations)):
            sequence = [(frame, ball) for (frame, _), (_, ball) in zip(observations, candidates)]
            blended = dict(tracks)
            blended[weak] = {"status": "tracked", "flight_observations": len(sequence),
                             "flight_sensor_timestamps_ns": [frame.metadata["SensorTimestamp"] for frame, _ in sequence],
                             "flight_centers_px": [list(ball["center"]) for _, ball in sequence],
                             "flight_radii_px": [ball["radius"] for _, ball in sequence]}
            result = measure_stereo_launch(cameras, blended, lock.position_m)
            if result:
                quality = sum(score for score, _ in candidates) / len(candidates) - .08 * result["max_reprojection_error_px"]
                fits.append((quality, result, blended, sequence))
        if fits:
            fits.sort(key=lambda item: -item[0])
            score, result, blended, sequence = fits[0]
            if any(other[0] >= score - .035 and _different_launch(result, other[1]) for other in fits[1:]):
                continue
            chosen = {(sample["camera"], sample["sensor_timestamp_ns"]) for sample in result["stereo_samples"]}
            for frame, ball in sequence:
                if (weak, frame.metadata["SensorTimestamp"]) in chosen:
                    frame.ball = ball
            return result, blended
    return None


def _different_launch(a, b):
    first, second = a["metrics"], b["metrics"]
    return (abs(first["speed_m_s"] - second["speed_m_s"]) > .12 * first["speed_m_s"]
            or abs(first["launch_angle_deg"] - second["launch_angle_deg"]) > 4)

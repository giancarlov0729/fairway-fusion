"""Interactive empty-area setup and ball-verified microphone arming."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import time

import cv2
import numpy as np

from fairway_fusion.cameras.ball_lock import (
    ARM_SAMPLES, SCAN_SAMPLES, BallValidationError, LockError, confirm_next_ball, recover_locked_departure, scan_empty_area,
    track_locked_flight,
)
from fairway_fusion.cameras.chip import (
    calibrate_plane, capture_region, measure_ball_scaled_flight, measure_chip, measure_image_motion,
    measure_recovered_departure, recover_ball_scaled_flight,
)
from fairway_fusion.cameras.impact import ImpactRecorder, PICO_ARM_WINDOW_S
from fairway_fusion.calibration.stereo_flight import measure_stereo_launch, recover_stereo_view
from fairway_fusion.analysis.carry import ball_flight_assumptions
from fairway_fusion.storage import SessionStateError


WINDOW = "Fairway Fusion ball lock"
BUTTONS = {"scan": (12, 190), "arm": (204, 320), "cancel": (334, 450)}
FOOTER_Y = 480
SAMPLE_INTERVAL_NS = 66_000_000
VALIDATION_TIMEOUT_NS = 4_000_000_000
LOSS_GRACE_NS = 350_000_000


def preview_image(frames, regions, *, balls, hints, show_ball_scale=False):
    panels = []
    for label, frame in zip(("A", "B"), frames):
        image = cv2.cvtColor(frame.image, cv2.COLOR_GRAY2BGR)
        x, y, w, h = regions[frame.camera]
        cv2.rectangle(image, (x, y), (x + w - 1, y + h - 1), (255, 200, 0), 1)
        cv2.putText(image, f"Camera {label}", (12, 26), cv2.FONT_HERSHEY_SIMPLEX, .65, (255, 255, 255), 2)
        if frame.camera in hints:
            cv2.drawMarker(image, hints[frame.camera], (255, 200, 0), markerSize=12)
        if frame.camera in balls:
            ball = balls[frame.camera]
            cv2.circle(image, ball["center"], ball["radius"], (0, 255, 0), 2)
            if show_ball_scale:
                cx, cy = ball["center"]
                radius = ball["radius"]
                color = (135, 255, 145)
                cv2.rectangle(image, (cx - radius, cy - radius), (cx + radius, cy + radius), color, 1)
                cv2.putText(image, "Ball scale", (max(0, cx - radius), max(14, cy - radius - 6)),
                            cv2.FONT_HERSHEY_SIMPLEX, .45, color, 1, cv2.LINE_AA)
        panels.append(image)
    return np.hstack(panels)


def _show(frames, regions, images_status, message, scanned_before, *, balls, hints):
    footer = np.full((105, 1280, 3), 28, dtype=np.uint8)
    for (left, right), title in zip(BUTTONS.values(), ("Recalibrate" if scanned_before else "Calibrated", "Arm", "Cancel")):
        cv2.rectangle(footer, (left, 7), (right, 36), (65, 65, 65), -1)
        cv2.putText(footer, title, (left + 10, 28), cv2.FONT_HERSHEY_SIMPLEX, .60, (255, 255, 255), 1)
    cv2.putText(footer, images_status, (475, 28), cv2.FONT_HERSHEY_SIMPLEX, .65, (155, 255, 215), 2)
    line, y = "", 62
    for word in message.split():
        candidate = f"{line} {word}".lstrip()
        if line and cv2.getTextSize(candidate, cv2.FONT_HERSHEY_SIMPLEX, .59, 1)[0][0] > 1248:
            cv2.putText(footer, line, (12, y), cv2.FONT_HERSHEY_SIMPLEX, .59, (235, 235, 235), 1)
            y += 23
            line = word
        else:
            line = candidate
    cv2.putText(footer, line, (12, y), cv2.FONT_HERSHEY_SIMPLEX, .59, (235, 235, 235), 1)
    cv2.imshow(WINDOW, np.vstack((preview_image(frames, regions, balls=balls, hints=hints), footer)))


def run_locked_bench(args, settings, regions, stereo, buffer, read_pair, select_plane, report, *,
                     recording_store=None, operator=None, client_factory=None, references=None, save_reference=None,
                     automatic=False, ball_type="golf"):
    """Run the same capture workflow for desktop preview and the web operator."""
    numbers = tuple(args.cameras)
    dimensions = args.chip_plane_m
    diameter_m = ball_flight_assumptions(ball_type).ball_diameter
    side = args.cameras[0] if args.chip_camera is None else args.chip_camera
    locked, corners, previous_tee = None, None, None
    scanned_before = references is not None
    hints, commands = {}, []
    scan_label = "Calibrate" if operator is not None else "Calibrated"
    mode, message = "SETUP", f"Align the unit, clear the hitting area, then click {scan_label}."
    if references is not None:
        mode, message = "READY", "Setup calibration loaded. Place one ball and press Arm."
    if automatic:
        mode, message = "PLACE BALL", "Set one ball inside both camera views."
    actions = {ord("e"): "scan", ord("a"): "arm", ord("d"): "cancel", ord("c"): "plane", ord("t"): "test"}
    work, job, samples = None, None, []
    next_sample = next_preview = started_ns = 0
    validation_hint = None
    missing_since = None
    lock_lost = False
    clicked_ball = None
    arm_session_id = None
    last_capture = None
    next_search = 0
    if operator is None:
        print("Ball-lock bench: E scan empty area / A arm / D cancel / Q quit. C sets optional shot scale.")
        if stereo is None:
            print("Two-view test mode uses appearance only. It does not validate physical position.")

    def on_click(event, x, y, *_):
        nonlocal clicked_ball
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if FOOTER_Y + 7 <= y <= FOOTER_Y + 36:
            commands.extend(name for name, (left, right) in BUTTONS.items() if left <= x <= right)
        elif 0 <= x < 1280 and 0 <= y < FOOTER_Y:
            clicked_ball = numbers[x // 640], (x % 640, y)

    def measure(frames, event_ns):
        tracking = track_locked_flight(frames, locked, event_ns, args.min_radius, args.max_radius, strict=automatic)
        flight_seen = any(track["flight_observations"] for track in tracking.values())
        departed = False
        recovery = None
        if automatic:
            # A fast shot can leave both views between frames. Allow that clip
            # when the tee was occupied just before the sound and stays clear after it.
            before = {n: [] for n in numbers}
            after = {n: [] for n in numbers}
            for frame in frames:
                elapsed = frame.host_ns - event_ns
                if -240_000_000 <= elapsed <= -35_000_000:
                    before[frame.camera].append(locked.present(frame))
                elif 150_000_000 <= elapsed <= 420_000_000:
                    after[frame.camera].append(locked.present(frame))
            departed = all(any(before[n]) and len(after[n]) >= 3 and not any(after[n]) for n in numbers)
            if not flight_seen:
                recovery = measure_recovered_departure(frames, locked, event_ns, args.min_radius,
                                                       args.max_radius, tracking=tracking, diameter_m=diameter_m)
                if not departed and not recovery:
                    return {"departure_confirmed": False, "metrics": None}
        image_motion = []
        for number, track in tracking.items():
            motion = measure_image_motion(number, track["flight_sensor_timestamps_ns"], track["flight_centers_px"])
            if motion is not None:
                image_motion.append(motion)
        if recovery:
            result = recovery
        elif not flight_seen:
            reason = ("Ball departure confirmed. Too few usable flight frames to estimate launch."
                      if automatic else
                      "No ball departure confirmed near the microphone event. Check the view and microphone, then re-arm.")
            result = {"metrics": None, "reason": reason}
        elif corners is None:
            result = measure_ball_scaled_flight(side, tracking[side], locked.balls[side],
                                               allow_initial_segment=automatic, diameter_m=diameter_m)
            if not result.get("metrics"):
                for number in numbers:
                    if number == side:
                        continue
                    alternate = measure_ball_scaled_flight(number, tracking[number], locked.balls[number],
                                                           allow_initial_segment=automatic, diameter_m=diameter_m)
                    if alternate.get("metrics"):
                        result = alternate
                        break
        elif not tracking[side]["flight_observations"]:
            result = {"metrics": None, "reason": "The ball moved in the other view. Keep the early flight visible in the calibrated camera and try again."}
        else:
            result = measure_chip(frames, side, event_ns, corners, *dimensions)
        if automatic and flight_seen and not result.get("metrics"):
            recovery = measure_recovered_departure(frames, locked, event_ns, args.min_radius,
                                                   args.max_radius, tracking=tracking, diameter_m=diameter_m)
            if recovery:
                result = recovery
        if not automatic and corners is None and not result.get("metrics"):
            for number in dict.fromkeys((side, *numbers)):
                recovered = recover_ball_scaled_flight(frames, number, event_ns, locked.balls[number])
                if recovered:
                    result = recovered
                    break
        if automatic and stereo and locked.position_m is not None and (flight_seen or recovery):
            calibrated = measure_stereo_launch(stereo.cameras, tracking, locked.position_m)
            if calibrated is None and any(track["flight_observations"] < 3 for track in tracking.values()):
                candidate_tracks = dict(tracking)
                sequences = recover_locked_departure(frames, locked, event_ns, args.min_radius, args.max_radius)
                for camera, sequence in sequences.items():
                    if candidate_tracks[camera]["flight_observations"] < 3:
                        candidate_tracks[camera] = {
                            "status": "tracked", "flight_observations": len(sequence),
                            "flight_sensor_timestamps_ns": [f.metadata.get("SensorTimestamp") for f, _ in sequence],
                            "flight_centers_px": [list(b["center"]) for _, b in sequence],
                            "flight_radii_px": [b["radius"] for _, b in sequence],
                        }
                calibrated = measure_stereo_launch(stereo.cameras, candidate_tracks, locked.position_m)
                if calibrated:
                    accepted = {(s["camera"], s["sensor_timestamp_ns"]) for s in calibrated["stereo_samples"]}
                    for camera, sequence in sequences.items():
                        if candidate_tracks[camera] is not tracking[camera]:
                            for frame, ball in sequence:
                                if (camera, frame.metadata.get("SensorTimestamp")) in accepted:
                                    frame.ball = ball
                    tracking = candidate_tracks
            if calibrated is None:
                paired = recover_stereo_view(frames, event_ns, stereo.cameras, tracking, locked,
                                            args.min_radius, args.max_radius)
                if paired:
                    calibrated, tracking = paired
            if calibrated:
                result = {**calibrated, "calibration_profile": stereo.profile_name}
        if result.get("metrics") and result["method"] == "ball_diameter_side_view":
            camera = result["camera"]
            source = next(frame for frame in frames if frame.camera == camera)
            result["capture_region_px"] = capture_region(source.image.shape, locked.balls[camera])
        if not result.get("metrics") and any(track["status"] == "sampling_gap" for track in tracking.values()):
            result["reason"] = ("A camera dropped frames during the ball's departure. "
                                "Keep the ball in view and try another shot.")
        return {**result, "locked_flight_tracks": tracking, "image_motion": image_motion,
                **({"departure_confirmed": True, "ball_type": ball_type} if automatic else {})}

    with ExitStack() as stack:
        if operator is None:
            cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
            cv2.setMouseCallback(WINDOW, on_click)
            stack.callback(cv2.destroyAllWindows)
        executor = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        client_options = {"client_factory": client_factory} if client_factory is not None else {}
        recorder = ImpactRecorder(buffer, args.output, settings, args.pico_port, measure=measure,
                                  recording_store=recording_store, automatic=automatic, **client_options)
        stack.callback(recorder.close)

        def arm(result):
            session_id = operator.practice_session() if automatic else arm_session_id
            session = {"session_id": session_id} if session_id is not None else {}
            recorder.arm(ball_lock=result.evidence(), **session)

        while operator is None or not operator.stopped:
            try:
                frames = read_pair()
            except (TimeoutError, RuntimeError, OSError) as error:
                if recorder.active:
                    recorder.cancel()
                message = f"Camera feed unavailable: {error}. Check both connections and restart."
                if operator is not None:
                    raise RuntimeError(message) from error
                print(message, flush=True)
                return
            now = time.monotonic_ns()
            for frame in frames:
                buffer.append(frame)

            if automatic and not work and not recorder.active and now >= next_search:
                work, samples, started_ns, next_sample = "arm", [], now, now

            if clicked_ball is not None:
                number, point = clicked_ball
                clicked_ball = None
                if not work and not recorder.active:
                    # Clicking only constrains Arm. It cannot override the empty scan or stereo checks.
                    x, y, w, h = regions[number]
                    if x <= point[0] < x + w and y <= point[1] < y + h:
                        hints[number] = point
                        message = "Test click set. Press Arm to validate, or R to clear test clicks."

            # The deadline bounds sampling and retries. A submitted image check
            # must finish before its result can be accepted or another can start.
            if work and job is None and now - started_ns >= VALIDATION_TIMEOUT_NS:
                mode, message = "NOT READY", (
                    f"{validation_hint} Press Arm to try again." if work == "arm" and validation_hint else
                    "Validation timed out. Check both camera feeds and try again."
                )
                work, job = None, None
            if work and job is None and now >= next_sample:
                samples.append(frames)
                next_sample = now + SAMPLE_INTERVAL_NS
                if work == "scan" and len(samples) == SCAN_SAMPLES:
                    job = executor.submit(scan_empty_area, tuple(samples), numbers, regions)
                elif work == "arm" and len(samples) == ARM_SAMPLES:
                    job = executor.submit(confirm_next_ball, tuple(samples), numbers, regions, references,
                                          args.acquire_min_radius or args.min_radius, args.max_radius,
                                          hints.copy(), stereo, previous_tee, stereo_required=not automatic)
            if job is not None and job.done():
                retry = False
                try:
                    result = job.result()
                    if work == "scan":
                        if save_reference is not None:
                            save_reference(result)
                        references = result
                        previous_tee = None
                        mode, message = "READY", "Empty area saved. Place one ball inside the boxes, then press Arm."
                    elif all(result.present(frame) for frame in frames):
                        arm(result)
                        locked, missing_since, lock_lost = result, None, False
                        previous_tee = result.balls
                        mode, message = "ARMING PICO", "Hold the ball still while the microphone arms."
                    else:
                        raise BallValidationError("Ball moved or disappeared during validation. Let it settle in view.")
                except BallValidationError as error:
                    validation_hint = str(error)
                    if automatic:
                        mode, message = "PLACE BALL", validation_hint.replace("No new ball", "No ball")
                        next_search = now + 250_000_000
                    else:
                        mode, message = "VALIDATING BALL", f"{validation_hint} Checking again."
                        samples, next_sample = [], now
                        retry = True
                except (LockError, cv2.error) as error:
                    mode = "SCAN FAILED" if work == "scan" else "NOT READY"
                    message = str(error) if isinstance(error, LockError) else "Image check failed. Check the cameras and retry."
                    print(message, flush=True)
                except OSError as error:
                    mode, message = "NOT READY", "Could not write the capture record. Check the recording folder and re-arm."
                    print(f"{message} {error}", flush=True)
                except SessionStateError:
                    mode, message = "NOT READY", "The practice session ended. Start a session and arm again."
                job = None
                if not retry:
                    work = None

            visible = {}
            if recorder.active:
                try:
                    saved = recorder.tick(now)
                except (OSError, cv2.error) as error:
                    saved = None
                    if recorder.active:
                        recorder.cancel()
                    else:
                        locked = None
                    mode, message = "SAVE FAILED", "Check storage and permissions, then re-arm."
                    print(f"{message} {error}", flush=True)
                if saved:
                    outcome = saved[1]["status"]
                    last_capture = saved[1].get("capture_id") or last_capture
                    mode = outcome.upper().replace("_", " ")
                    reason = saved[1].get("failure_reason")
                    renew = (automatic and outcome in {"timed_out", "ignored"} and locked is not None
                             and not lock_lost and all(locked.present(frame) for frame in frames))
                    if renew:
                        arm(locked)
                        missing_since = None
                        visible = locked.balls
                        mode, message = "ARMING PICO", "Ball locked. Checking the impact sensor."
                    elif automatic:
                        mode, message = "PLACE BALL", "Set the next ball inside both camera views."
                        if outcome == "failed":
                            mode, message = "SENSOR UNAVAILABLE", reason or "Retrying the impact sensor."
                            next_search = now + 2_000_000_000
                    else:
                        result = report(*saved)
                        message = f"{reason or result}. Place ball and re-arm."
                        if outcome == "timed_out":
                            message = "Shot window expired. Check the ball and press Arm again."
                        if outcome == "cancelled" and lock_lost:
                            mode = "LOCK LOST"
                            message = "The verified ball disappeared before a shot. Reposition it and re-arm."
                    if not renew:
                        locked = None
                        buffer.frames.clear()
                elif recorder.state == "RECORDING":
                    mode, message = "RECORDING", "Saving footage from both cameras and following the confirmed ball."
                elif lock_lost:
                    mode, message = "LOCK LOST", "Ball no longer confirmed. Reposition it in both views."
                elif locked is not None:
                    visible = {frame.camera: locked.balls[frame.camera] for frame in frames if locked.present(frame)}
                    missing_since = (missing_since if missing_since is not None else now) if len(visible) != 2 else None
                    if missing_since is not None and now - missing_since >= LOSS_GRACE_NS:
                        recorder.cancel()
                        lock_lost = True
                        mode, message = "LOCK LOST", "Ball no longer confirmed. Reposition it in both views."
                    elif recorder.state == "PICO ARMED":
                        remaining = max(0, PICO_ARM_WINDOW_S - max(0, now - recorder.armed_at_ns) / 1e9)
                        mode = ("READY" if missing_since is None else "BALL OBSCURED") if automatic else (
                            f"ARM SUCCESSFUL  |  {remaining:.1f} s")
                        message = ("Hit now. Microphone is listening." if missing_since is None else
                                   "Ball temporarily hidden. Holding the original lock.")
                    else:
                        mode = recorder.state
                        if mode == "WAITING FOR QUIET MICROPHONE":
                            message = "Keep the hitting area quiet while the microphone settles."

            preview_regions = ({f.camera: capture_region(f.image.shape, locked.balls[f.camera])
                                for f in frames} if locked and corners is None else regions)
            if operator is not None:
                operator.publish(mode=mode, message=message, calibrated=locked is not None if automatic else references is not None,
                                 busy=bool(work or recorder.active), measuring=corners is not None,
                                 capture_id=recorder.capture_id if recorder.active and not automatic else None,
                                 last_capture=last_capture, stereo=stereo is not None)
                if now >= next_preview and recorder.state != "RECORDING":
                    operator.save_preview(preview_image(frames, preview_regions, balls=visible, hints=hints,
                                                        show_ball_scale=corners is None))
                    next_preview = now + 500_000_000
                submitted = operator.take_commands()
            else:
                if now >= next_preview:
                    verification = "STEREO" if stereo else "2D TEST MODE"
                    _show(frames, preview_regions, f"{mode}  |  {verification}", message, scanned_before,
                          balls=visible, hints=hints)
                    next_preview = now + 33_333_333
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    return
                if key in actions:
                    commands.append(actions[key])
                if key == ord("r") and not work and not recorder.active:
                    hints.clear()
                    message = "Test clicks cleared."
                submitted = [(command, None) for command in commands]
                commands.clear()
            for command, payload in submitted:
                if command == "cancel":
                    recorder.cancel()
                    if job is not None:
                        job.cancel()
                    work, job = None, None
                    mode = "CANCELLING" if recorder.active else "CANCELLED"
                    message = "Press Arm again when the ball is in position."
                elif command == "test" and recorder.active:
                    recorder.test_trigger()
                elif work or recorder.active:
                    continue
                elif command == "scan":
                    scanned_before = True
                    hints.clear()
                    work, samples, started_ns, next_sample = "scan", [], now, now
                    mode, message = "SCANNING", "Keep the mat empty and the unit still."
                elif command == "arm" and references is not None:
                    arm_session_id = payload
                    validation_hint = None
                    work, samples, started_ns, next_sample = "arm", [], now, now
                    mode, message = "VALIDATING BALL", "Hold the ball still while both views are checked."
                elif command == "arm":
                    mode, message = "NOT READY", f"Clear the hitting area and click {scan_label} before arming."
                elif command == "plane":
                    if operator is None:
                        corners = select_plane(next(frame for frame in frames if frame.camera == side), *dimensions)
                    else:
                        corners, dimensions = payload
                    message = "Side plane saved. Press Arm when the ball is in position." if corners else "Side plane setup cancelled."
                    buffer.frames.clear()

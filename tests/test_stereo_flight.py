import numpy as np
import pytest
import cv2

from fairway_fusion.analysis.carry import G, ball_flight_assumptions, estimate_carry, recording_carry
from fairway_fusion.calibration.stereo_calibration import CameraCalibration
from fairway_fusion.calibration.stereo_flight import measure_stereo_launch
from fairway_fusion.calibration.paper_stereo import LETTER_HEIGHT_M, LETTER_WIDTH_M, fit_letter_profile


def test_stereo_launch_fits_each_exposure_time_and_rejects_a_switched_track():
    rotation = np.array([[1., 0, 0], [0, 0, -1], [0, 1, 0]])
    intrinsics = np.array([[480., 0, 320], [0, 480, 240], [0, 0, 1]])
    cameras = {n: CameraCalibration(intrinsics, np.zeros(5), rotation,
                                    -rotation @ [position, -.85, .16], (640, 480))
               for n, position in enumerate((-.08, .07))}
    resting = np.array([-.1, 0, .04])
    velocity = np.array([5.7, .45, 4.15])
    gravity = np.array([0, 0, -G])
    tracks = {}
    for n, camera in cameras.items():
        elapsed = np.array([.010, .026, .042, .058]) + n * .006
        points = resting + elapsed[:, None] * velocity + .5 * elapsed[:, None]**2 * gravity
        tracks[n] = {"flight_sensor_timestamps_ns": (elapsed * 1e9 + 25e9).astype(int).tolist(),
                     "flight_centers_px": camera.project(points).tolist()}

    result = measure_stereo_launch(cameras, tracks, resting)
    assert result["metrics"]["speed_m_s"] == pytest.approx(np.linalg.norm(velocity), abs=.001)
    assert result["metrics"]["launch_angle_deg"] == pytest.approx(36, abs=.15)
    assert len(result["stereo_samples"]) == 8
    carry = recording_carry(result)["carry"]
    assert carry["carry_model"] == "drag"
    assert carry["carry_assumptions"]["backspin_rpm"] == 0

    for center in tracks[1]["flight_centers_px"]:
        center[1] += 26
    assert measure_stereo_launch(cameras, tracks, resting) is None


@pytest.mark.parametrize("saved_carry", [None, {"estimated_carry_yd": 13.6379}])
def test_hands_free_side_view_estimates_carry_from_saved_launch(saved_carry):
    old = {"departure_confirmed": True, "method": "ball_diameter_side_view",
           "ball_type": "table_tennis", "carry_unavailable": "Carry needs a verified 3D launch from both cameras.",
           "metrics": {"speed_m_s": 11.5816, "launch_angle_deg": 33.5866},
           "carry": saved_carry, "measured_carry": {"ft": 17, "yd": 17 / 3}}
    result = recording_carry(old)
    expected = estimate_carry(11.5816, 33.5866, ball_flight_assumptions("table_tennis"))
    assert result["carry"]["estimated_carry_yd"] == pytest.approx(expected.carry_yd)
    assert result["carry"]["carry_assumptions"]["ball_mass"] == .0027
    assert "carry_unavailable" not in result
    assert result["measured_carry"]["ft"] == 17
    assert old["carry"] == saved_carry


def test_table_tennis_carry_uses_ball_mass_instead_of_golf_assumptions():
    launch = {"method": "calibrated_stereo", "metrics": {"speed_m_s": 9.191, "launch_angle_deg": 36.519}}
    table_tennis = recording_carry({**launch, "ball_type": "table_tennis"})["carry"]
    assert table_tennis["carry_assumptions"]["ball_diameter"] == .040
    assert table_tennis["carry_assumptions"]["ball_mass"] == .0027
    assert table_tennis["estimated_carry_m"] / .3048 == pytest.approx(15.76, abs=.02)
    assert recording_carry(launch)["carry"]["estimated_carry_m"] > table_tennis["estimated_carry_m"]


def test_letter_poses_recover_a_metric_baseline_and_reject_center_only_samples():
    paper = np.array([[0., 0, 0], [LETTER_WIDTH_M, 0, 0], [LETTER_WIDTH_M, LETTER_HEIGHT_M, 0],
                      [0, LETTER_HEIGHT_M, 0]])
    intrinsic = np.array([[420., 0, 319.5], [0, 420, 239.5], [0, 0, 1.]])
    distortion = np.array([-.25, .055, 0, 0, 0])
    baseline = np.array([.125, -.003, .007])
    relative_r = cv2.Rodrigues(np.array([.02, -.03, .01]))[0]
    poses = [
        ([.06, -.03, 0], [-.16, -.11, .62]), ([.27, .21, .07], [-.26, -.15, .43]),
        ([-.27, -.26, -.12], [-.14, -.10, .45]), ([.33, -.24, .15], [-.19, -.18, .58]),
        ([-.32, .25, -.05], [-.18, .005, .55]), ([.09, .31, -.15], [.0, -.11, .60]),
        ([-.21, -.35, .05], [-.26, .015, .57]), ([.23, .25, -.22], [-.07, -.17, .46]),
    ]
    pairs = []
    for rotation, translation in poses:
        rvec, tvec = np.array(rotation), np.array(translation)
        second_r = cv2.Rodrigues(relative_r @ cv2.Rodrigues(rvec)[0])[0]
        pair = [cv2.projectPoints(paper, r, t, intrinsic, distortion)[0].reshape(-1, 2)
                for r, t in ((rvec, tvec), (second_r, relative_r @ tvec + baseline))]
        pairs.append(pair)

    bounds = ([-.4, -.25, -.1], [.4, .1, .15])
    profile = fit_letter_profile(pairs, 0, bounds=bounds)
    assert profile["reference"]["baseline_m"] == pytest.approx(np.linalg.norm(baseline), abs=.001)
    assert profile["reference"]["rms_px"] < .01
    with pytest.raises(ValueError, match="across more of both images"):
        fit_letter_profile([pairs[0]] * 8, 0, bounds=bounds)

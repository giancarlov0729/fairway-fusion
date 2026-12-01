"""Calibrate a fixed stereo rig from paired US Letter corner observations."""

from pathlib import Path

import cv2
import numpy as np


LETTER_WIDTH_M, LETTER_HEIGHT_M = .2794, .2159
SIZE = (640, 480)


def fit_letter_profile(pairs, reference_index, *, bounds):
    """Each pair uses the same physical corners in both views, long edge first."""
    pairs = np.asarray(pairs, dtype=np.float32)
    if pairs.ndim != 4 or pairs.shape[1:] != (2, 4, 2) or len(pairs) < 6:
        raise ValueError("Supply at least six paired poses with four corners in each view.")
    if not np.isfinite(pairs).all() or np.any(pairs < 0) or np.any(pairs >= SIZE):
        raise ValueError("Paper corners must lie within both 640 × 480 camera images.")
    paper = np.array([[0, 0, 0], [LETTER_WIDTH_M, 0, 0], [LETTER_WIDTH_M, LETTER_HEIGHT_M, 0],
                      [0, LETTER_HEIGHT_M, 0]], dtype=np.float32)
    views = [np.ascontiguousarray(pairs[:, n]) for n in range(2)]
    coverage = [np.ptp(view.reshape(-1, 2), axis=0) / SIZE for view in views]
    if any(np.any(span < [.50, .43]) for span in coverage):
        raise ValueError("Move the paper across more of both images, including close poses near the edges.")
    objects = [paper] * len(pairs)
    seed = np.array([[350., 0, 319.5], [0, 350., 239.5], [0, 0, 1.]])
    flags = (cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_ASPECT_RATIO | cv2.CALIB_FIX_PRINCIPAL_POINT
             | cv2.CALIB_ZERO_TANGENT_DIST | cv2.CALIB_FIX_K3)
    fits = [cv2.calibrateCamera(objects, list(view), SIZE, seed.copy(), np.zeros(5), flags=flags)
            for view in views]
    (_, ka, da, _, _), (_, kb, db, _, _) = fits
    rms, ka, da, kb, db, relative_r, relative_t, _, _ = cv2.stereoCalibrate(
        objects, list(views[0]), list(views[1]), ka, da, kb, db, SIZE, flags=cv2.CALIB_FIX_INTRINSIC)
    normals = np.stack([cv2.Rodrigues(r)[0][:, 2] for r in fits[0][3]])
    tilt_span = np.degrees(np.arccos(np.clip(np.min(normals @ normals.T), -1, 1)))
    if (not np.isfinite(rms) or rms > 2.5 or tilt_span < 18
            or any(not 150 < k[0, 0] < 900 for k in (ka, kb))
            or any(abs(d.ravel()[1]) > .85 for d in (da, db))
            or not .025 < np.linalg.norm(relative_t) < .65):
        raise ValueError(f"Paper poses could not establish reliable stereo geometry (RMS {rms:.2f}px, tilt span {tilt_span:.0f}°).")
    ok, paper_rvec, paper_t = cv2.solvePnP(paper, views[0][reference_index], ka, da)
    if not ok:
        raise ValueError("The upright reference paper pose could not be solved.")
    paper_r = cv2.Rodrigues(paper_rvec)[0]
    # World origin is the paper's lower left. +X is right, +Y normal to the
    # sheet away from the cameras, +Z up. The upright sheet sets gravity's axis.
    axes = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]])
    ra = paper_r @ axes
    ta = paper_t.reshape(3) + paper_r @ np.array([0, LETTER_HEIGHT_M, 0])
    rb, tb = relative_r @ ra, relative_r @ ta + relative_t.reshape(3)
    cameras = {}
    for n, (k, d, r, t) in enumerate(((ka, da, ra, ta), (kb, db, rb, tb))):
        cameras[str(n)] = {"K": k.tolist(), "distortion": d.ravel().tolist(), "R": r.tolist(),
                           "t": t.tolist(), "image_size": list(SIZE)}
    return {"cameras": cameras, "center_min_m": list(bounds[0]), "center_max_m": list(bounds[1]),
            "reference": {"target": "US Letter", "width_m": LETTER_WIDTH_M, "height_m": LETTER_HEIGHT_M,
                          "pair_count": len(pairs), "rms_px": float(rms), "tilt_span_deg": float(tilt_span),
                          "image_coverage": [span.tolist() for span in coverage],
                          "baseline_m": float(np.linalg.norm(relative_t))}}


def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path, help="JSON object with pairs, upright_index, and bounds in meters")
    parser.add_argument("profile", type=Path, help="Output stereo profile JSON")
    args = parser.parse_args()
    data = json.loads(args.observations.read_text(encoding="utf-8"))
    profile = fit_letter_profile(data["pairs"], data["upright_index"], bounds=data["bounds"])
    args.profile.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(profile["reference"], indent=2))


if __name__ == "__main__":
    main()

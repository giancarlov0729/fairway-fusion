# Camera Calibration

## Purpose

Camera calibration establishes the relationship between image coordinates and physical space.

Accurate calibration is required for stereo reconstruction and launch measurements.

## Intrinsic Calibration

Each camera will be calibrated to estimate:

- Focal lengths
- Principal point
- Lens distortion coefficients

OpenCV calibration tools will be used with a known calibration target.

## Stereo Calibration

Stereo calibration determines the relative position and orientation of the cameras.

Required outputs include:

- Rotation matrix
- Translation vector
- Stereo projection matrices

## 3D Reconstruction

Corresponding observations from the two cameras will be used to triangulate the golf ball's position.

The reconstructed trajectory will be expressed in a consistent physical coordinate system.

## Coordinate System

The golf coordinate frame uses meters. +X points downrange, +Y left, and +Z up.

## Validation

Calibration quality will be evaluated using reprojection error and reconstruction of objects at known positions.

Calibration parameters must be updated whenever camera positions, lenses, focus, or other relevant optical settings change.

### Letter-paper stereo profile

Record at least six paired views of an 8.5 × 11 inch sheet against a rigid
backing. Include close views near the edges of both images, and tilt the sheet
in different directions. Use the upright view to establish the vertical axis.
Record the same four physical corners in each 640 × 480 image, starting with
either end of a long edge and following the corners in order. Use the same
corner order for both cameras in each pose.

Save the observations as JSON with `pairs`, `upright_index`, and `bounds`.
`pairs` contains one `[camera_a_corners, camera_b_corners]` entry per pose.
`bounds` contains the lower and upper hitting-zone corners in meters, using
the lower-left corner of the upright paper as the origin. Generate a profile
with `python -m fairway_fusion.calibration.paper_stereo observations.json profile.json`.
Check the candidate profile against independent points near the tee and early
flight path before selecting it with `FAIRWAY_STEREO_PROFILE`.

## Status

The vision pipeline accepts an OpenCV pinhole model for each camera.
Supply its intrinsic matrix, distortion coefficients, world-to-camera
rotation and translation, and calibrated image size. The pipeline undistorts
detected centers and triangulates the matched observations.

The laptop fixture supplies synthetic calibration. Once the physical cameras
are mounted and focused, use paired target images to fit the lens and stereo
parameters, align them to the golf coordinate frame, and verify independent
distances and heights. Fitting parameters from target images is a follow-up.

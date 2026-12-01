# November 30 demo evidence

## PowerPoint video excerpts

These H.264 MP4s replay saved camera frame pairs side by side at a slowed presentation rate. The labels inside the camera views come from the original frame review. The full November 30 recordings remain on the Pi.

- [Table tennis carry check, `568def47`](568def47-frame-replay.mp4) shows the shot remeasured at 16.5 ft to first landing.
- [Follow-up shot, `b3180336`](b3180336-frame-replay.mp4) shows a saved shot with insufficient verified flight frames for an automatic estimate.
- [Hands-free chip, `67a50f29`](67a50f29-frame-replay.mp4) shows the ball departing the locked position and moving away from the club.
- [November 19 video archive](../2026-11-19/) also contains three earlier MP4 capture exports.

## PowerPoint stills

- [Letter-paper calibration reference](letter-paper-reference.jpg) shows the 8.5 × 11 inch target in both IMX296 views.
- [Carry test still](carry-test-two-camera-still.png) shows recording `568def47` in both views shortly after impact.
- [Hands-free Ready screen](hands-free-ready.png) shows the earlier ball-lock verification with both camera overlays. The results panel predates the updated carry model.
- [Verified chip frames](verified-chip-frames.jpg) shows three checked airborne ball positions per row from four recovered recordings.

## Calibration and carry comparison

- [Stereo profile](letter-stereo-profile.json) and [paper corner observations](letter-paper-observations.json) preserve the calibration fitted from 17 paired paper poses. The profile applies to this physical camera mount and 640 × 480 capture mode.
- Recording `568def47` used a standard table tennis ball. The calibrated stereo replay estimated **15.4 ft** of carry. The final tape remeasurement to first landing was **16.5 ft**, so the estimate fell **1.1 ft short (6.7%)**. The older **13.6 yd** result used a one-camera scale and golf-ball flight assumptions.
- The monitor uses separate exposure timestamps for its two free-running cameras. It reports modeled carry only when it can verify a stereo launch fit.

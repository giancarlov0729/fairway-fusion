# November 30 demo evidence

## PowerPoint stills

- [Letter-paper calibration reference](letter-paper-reference.jpg) shows the 8.5 × 11 inch target in both IMX296 views.
- [Hands-free Ready screen](hands-free-ready.png) shows the earlier ball-lock verification with both camera overlays. The results panel predates the updated carry model.
- [Verified chip frames](verified-chip-frames.jpg) shows three checked airborne ball positions per row from four recovered recordings.

## Calibration and carry comparison

- [Stereo profile](letter-stereo-profile.json) and [paper corner observations](letter-paper-observations.json) preserve the calibration fitted from 17 paired paper poses. The profile applies to this physical camera mount and 640 × 480 capture mode.
- Recording `568def47` used a standard table tennis ball. The calibrated stereo replay estimated **15.4 ft** of carry. Tape measurement to first landing was **17.0 ft**. The older **13.6 yd** result used a one-camera scale and golf-ball flight assumptions.
- The monitor uses separate exposure timestamps for its two free-running cameras. It reports modeled carry only when it can verify a stereo launch fit.

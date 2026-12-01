# Web UI

Flask/Jinja renders HTML on the server. The browser uses links, forms, CSS, and native
`details` elements. The standalone Live Capture page uses a small script to update
its status and camera preview while a shot is pending. The original visual design
was adapted from Steffano's UI.

## Run

From the repository root on Windows:

```powershell
.\.venv\Scripts\python.exe -m flask --app fairway_fusion.web.app:create_app run --host 127.0.0.1 --port 5000 --no-reload
```

On the Pi, activate `.venv` and substitute `python`. Open http://127.0.0.1:5000
locally or through the existing SSH tunnel. Python dependencies are in requirements.txt.

## Routes and behavior

- GET /: active session, start/end forms, scenario selection and simulated shot form.
- GET /results: latest shot in the active session, or latest overall without one.
- GET /results/<id>: persistent saved result, provenance and expandable input samples.
- GET /history: latest 50 shots; optional session_id filter and latest 50 sessions.
- POST /actions/start, /actions/end, /actions/simulate: HTML form actions.

The simulator and saved shot history remain available alongside Live Capture.

## Recovery and concurrency

Post/Redirect/Get prevents refresh from repeating a successful save. A bounded set of
single-use form tokens prevents double submission of the same displayed form. Tokens
are process-local: run one process and refresh forms after a restart. Other browsers'
changes become visible on navigation or refresh. Live Capture refreshes its HTML
every two seconds during calibration, arming, and recording. If the browser reports a
connection error, open Results or History to check whether the action completed.

Saved data resides in SQLite (default src/instance/fairway.db, overridable with
FAIRWAY_DB). Timestamps display UTC explicitly. Laptop and Pi databases are separate.
The response policy permits the local status script on the standalone Live Capture page.

## Live capture on the Pi

Use the Pi camera environment from [camera bring-up](camera_first_demo.md).
Close the desktop camera bench and leave Pico outputs GP2, GP3, and GP4
disconnected from the cameras and IR board. This workflow records free-running
camera footage. The Pico's timing outputs still run during the attempt.

```bash
sh start-live.sh
```

The launcher uses `.venv-bench` and finds one Pico by its USB serial path. Set
`FAIRWAY_PICO_PORT` explicitly if you need to select a port. Use
`FAIRWAY_BENCH_PYTHON` to select a different Python environment. Install Flask
in that environment if it is missing. Open **Live Capture** at `/live` on the
Pi or through the SSH tunnel. Set `FAIRWAY_DB` to share a specific database
with the desktop bench. Set `FAIRWAY_STEREO_PROFILE` to a
measured 640×480 hitting-zone profile to enable physical position verification.
The default checks ball appearance in both views.

1. Start a session and open the camera preview. Keep the cameras level and aim
   them across the ball's path.
2. Click **Calibrate** with the hitting area empty. Place one ball inside the
   outlined areas and click **Arm**. The preview marks the confirmed ball used
   to set the scale.
3. Wait for **Arm successful**. Hit during the Pico's countdown or use
   **Cancel / disarm**. Use **Refresh status** to check progress on demand.
4. The latest attempt appears below the controls with a playable preview when
   supported. When the flight fit passes, the known ball diameter and recorded
   frame times give an approximate side-view speed and angle. Accuracy depends
   on camera alignment and how much the ball's distance from the camera changes.
   **Recordings** lists saved attempts by session. Its frame browser can show all
   images, ball detections, or only the flight frames used for the calculation.
   The overlay is rendered separately so the original PNG stays available.

Flask operates the cameras and Pico through one capture worker in this mode.
The separate USB controls are unavailable while this mode is enabled. The
saved previews use native browser video and the frame browser works independently
of WebM encoder availability.

### Standalone startup

On Raspberry Pi OS Desktop, connect a display directly to the Pi and enable
**Desktop Autologin** for the account that will operate Fairway Fusion. The Pi
needs Chromium, `curl`, the camera environment above, and a user with access to
both cameras and the Pico serial port. Keep the checkout at a permanent path.
From the Pi desktop account, close any manually started bench or live server,
then run this once from the project root:

```bash
sudo sh scripts/install-pi-kiosk.sh
```

Systemd starts the local server at boot, and Chromium opens Live Capture in
full screen after desktop login. The server retries when either camera or the
Pico is unavailable. Place one ball in the outlined area in both cameras. The
monitor verifies the stationary ball across several frames, computes its image
scale, opens or resumes a practice session, and arms the Pico. **Ready** means
the ball is locked and the microphone is listening. After a shot, place the
next ball to repeat the sequence. Idle arm windows renew automatically and do
not create recordings. A sound without camera evidence that the ball moved is
ignored. If departure is verified but the monitor loses the ball in flight,
it keeps the recording and displays speed and angle only when enough verified
ball frames support the estimate. For short chips, it can recover a missed
outline within the first few frames when a consistent trajectory leads back to
the locked ball. The frame browser marks the images used for that estimate.

Hands-free mode measures ball scale from the current placement. It skips saved
empty-mat references, so moving the enclosure or remounting the cameras does
not require a new empty scan. Keep the hitting surface in the lower half of both
views when using the default camera regions. After changing the camera spacing
or angles, update any explicitly configured stereo profile using new calibration
images before using it again. With no stereo profile, speed and angle are
reported as side-view estimates when the early flight is measurable.

Hands-free carry is estimated from launch speed and angle using the selected
ball’s still-air drag model. A verified stereo launch uses both cameras’
individual exposure timestamps. When only a side-view launch estimate is
available, the recording labels the distance as side-view carry. A tape-measured
distance to first landing appears separately when available.

Set `FAIRWAY_BALL_TYPE=table_tennis` when installing the Pi service for a 40 mm,
2.7 g table tennis ball. The default `golf` uses regulation golf-ball dimensions.
Select the ball physically used before testing distance. The table tennis
model uses the ITTF equipment specification and an assumed smooth-sphere drag
coefficient of 0.47. The same profile sets the ball diameter for scale checks.

The boot database and recordings default to `~/.local/share/fairway-fusion/`.
To reuse existing recordings in place, pass the absolute database
path when installing. The installer accepts `FAIRWAY_BENCH_PYTHON`,
`FAIRWAY_PICO_PORT`, `FAIRWAY_STEREO_PROFILE`, and `FAIRWAY_BALL_TYPE` in the same way:

```bash
sudo FAIRWAY_DB=/absolute/path/to/fairway.db sh scripts/install-pi-kiosk.sh
```

Use `journalctl -u "fairway-fusion@$USER.service" -b` to inspect startup.
To disable startup, run `sudo systemctl disable --now "fairway-fusion@$USER.service"`
and remove `~/.config/autostart/fairway-fusion-kiosk.desktop`.

## Implementation

- web/page_routes.py: rendering, form processing, single-use tokens and script policy.
- web/templates/index.html: complete server-rendered screens and forms.
- web/static/styles.css: shared responsive styling.
- tests/test_ui.py: forms, persistence, error handling and absence of script assets.

## Manual acceptance

Disable JavaScript in the browser. Start a session, select each scenario, save a shot,
expand input samples, refresh the result, filter history and open an older shot. End
the session and restart Flask; saved results should remain. Repeat a submitted form:
it must not create another shot. Unavailable server recovery uses browser navigation.

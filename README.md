# Fairway Fusion

Fairway Fusion is a dual-camera computer vision golf launch monitor developed as a Computer Engineering capstone project at the University of Florida.

The system aims to measure golf ball launch characteristics using high-speed imaging and computer vision techniques.

## Current status

The prototype captures short chip shots with two IMX296 global-shutter cameras on a
Raspberry Pi 5, triggered by a Pico 2 W. It locks onto the ball, captures hands-free,
estimates speed and launch angle, and estimates carry when a stereo launch fit can be
verified. Every attempt is stored in SQLite and can be reviewed frame by frame.

Full swings, spin measurement and synchronized IR flash capture are planned for the
second phase, once the IR LED driver board is assembled.

## Known bugs and limitations

| Item | Type | Details |
| --- | --- | --- |
| Ball lock occasionally picks up a background object | Bug | Clear round or bright objects from the hitting zone and use a plain, matte background. Manual mode uses an empty-mat reference. Hands-free mode verifies the stationary ball across both camera views. |
| Chip shots only | Limitation | The bench cameras free-run at a requested 60 FPS with a 1 ms exposure under steady light. Usable flight frames depend on speed, field of view, blur and shot timing. Full swings need synchronized IR capture and separate validation. |
| USB touchscreen input | Limitation | The 5-inch HDMI display is set up. USB touch still needs verification. |

Within this scope the system works as designed. Spin is not measured yet; carry
estimates state the assumptions they use.

## Camera-first hardware bring-up

With the IMX296 cameras, Pi 5 and Pico 2 W available, start with the
[assembly and TA demo guide](docs/camera_first_demo.md). It includes live dual-camera
preview, ball candidates, manual before/after clips and separate Pico logic arming
checks while the LCD and IR driver PCB are pending. Run `python scripts/camera_bench.py`
on the Pi after the guide's setup. These free-running clips do not establish synchronized
capture, launch or spin accuracy and are separate from the synthetic web demo.

## Live Capture on the Pi

Live Capture runs the cameras and Pico from the browser. With the camera environment
from the guide above set up, start it on the Pi with:

```bash
sh start-live.sh
```

Then open http://127.0.0.1:5000/live. To have the Pi open Live Capture in full screen
at boot and capture hands-free, follow the
[standalone startup setup](docs/ui.md#standalone-startup). In hands-free mode, place
one ball in both camera views and hit when the page shows **Ready**. **Recordings**
lists every attempt with a frame-by-frame player. Set `FAIRWAY_BALL_TYPE=table_tennis`
when testing with a table tennis ball. See [the UI guide](docs/ui.md#live-capture-on-the-pi)
for all options.

## Synthetic web demo

This demo runs without cameras. It includes a server-rendered Flask interface, simulated shots, a saved-image
synthetic vision demo, capture records, carry estimates, and persistent SQLite history.
Cameras are not required for these demonstrations.

Flow: browser → Flask API → simulated timestamped X/Y/Z positions → velocity and
launch calculations → SQLite → results and history in the browser.

Vision flow: generated Camera A/B PNGs + synthetic calibration + recorded flash
interval → stereo vision → launch and estimated carry → SQLite → Shot Analysis.
Open **Vision demo**, start a practice session, generate images, then process them.
Clean, leftward, blurred and uneven-light fixtures should be accepted; shallow and
clutter fixtures should be rejected with a reason. Images and overlays are synthetic
evidence, not proof of real-camera accuracy. See [vision integration](docs/vision_integration.md).

### Run on Windows (PowerShell)

From the repository root, first-time setup:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install -e .
```

Each time you want to run the demo:

```powershell
.\.venv\Scripts\python.exe -m flask --app fairway_fusion.web.app:create_app run --host 127.0.0.1 --port 5000 --no-reload
```

Open http://localhost:5000. Keep the terminal open; Ctrl+C stops the server.
No reinstall is needed on subsequent runs. If port 5000 is occupied by another
server or SSH tunnel, use `--port 5001` and open http://localhost:5001.

### Run on the Raspberry Pi

For the Pi to open Live Capture directly on its own display at boot, follow
the [standalone startup setup](docs/ui.md#standalone-startup).

From the repository folder, first-time setup for the synthetic web demo:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install -e .
```

For subsequent runs:

```bash
source .venv/bin/activate
python -m flask --app fairway_fusion.web.app:create_app run --host 127.0.0.1 --port 5000 --no-reload
```

To open the Pi's running Live Capture server from a laptop, run
`ssh -L 5002:127.0.0.1:5000 fairway@fairway-fusion.local` on the laptop and open
http://127.0.0.1:5002/live. Use the Pi's current IP address if its hostname does
not resolve. If the standalone service is running, use it as the server.

### Presentation walkthrough

1. Start a session and choose Straight, High launch, or Right launch.
2. Press Simulate shot. The server calculates and saves the result.
3. Expand View input samples to show the timestamps and positions used.
4. Repeat with another scenario, then end the session.
5. Open History and click a shot to retrieve its saved result and inputs.
6. Refresh or restart Flask: saved history persists. Results restores the newest
   shot in the active session, or the newest saved shot overall if no session is active.

| Scenario | Speed (m/s) | Launch angle | Direction |
| --- | --- | --- | --- |
| Straight | 50 | 15° | 0° |
| High launch | 35 | 35° | 0° |
| Right launch | 60 | 12° | 4° right |

These repeatable scenarios generate positions that are processed by the calculation
code; they do not establish real-world camera accuracy. Positive direction is left;
negative direction is right. Input tables use seconds and meters.

### Storage, recovery, and limits

- Default database: `src/instance/fairway.db` in an editable install. `FAIRWAY_DB`
  overrides it. Laptop and Pi have separate databases unless deliberately copied.
- Requests time out after 10 seconds. Reconnect restores server state; saves are
  never automatically retried. A timed-out action may still have completed, so
  check History before repeating it.
- History displays the latest 50 sessions and up to 50 shots per session.
- This simulated demo does not use the cameras; Live Capture does. Spin, total
  distance and shot scoring are not implemented, and carry is always labelled as an
  estimate.
- All UI assets are local; no internet is needed after installing dependencies.

### Tests and main files

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

On the Pi, use `python -m pytest -q` with the virtual environment activated.

- `src/fairway_fusion/web/`: Flask routes, server-rendered Jinja HTML templates, CSS,
  and one small script that refreshes Live Capture status.
- `src/fairway_fusion/cameras/`: camera bench, ball lock, impact and chip recording.
- `src/fairway_fusion/services/`: shot, live capture and recording review services.
- `src/fairway_fusion/services/shot_service.py`: coordinates simulation, analysis, and saving.
- `src/fairway_fusion/simulation.py`: simulated position samples.
- `src/fairway_fusion/analysis/`: velocity and launch metrics.
- `src/fairway_fusion/storage/`: SQLite sessions, shots, captures, calibrations and recordings.
- `firmware/`: Pico capture controller.
- `tests/`: automated checks.

See [UI setup](docs/ui.md), [API contract](docs/server_api.md), and
[storage documentation](docs/storage.md). The objectives below describe the
larger project, including future hardware work.

## Stereo vision prototype

From the repository root, activate the existing virtual environment.
If you need one, create it with `python -m venv .venv` first.

```bash
python -m pip install -r requirements.txt
python -m pip install -e .
python scripts/analyze_shot.py
python scripts/analyze_shot.py --missing-frame
python -m pytest -q tests/test_vision_pipeline.py
```

The first demo prints a launch result from two synthetic monochrome images.
The second demonstrates a rejected capture. Both run without cameras or Flask.

Save annotated camera views and example payloads for integration:

```bash
python scripts/analyze_shot.py --overlay accepted.png > accepted.json
python scripts/analyze_shot.py --case shallow --overlay rejected.png > rejected.json
```

The numbered circles show the accepted flash matches across both cameras.
Crosses mark detected centers. Rejected captures show the reason and any
available detections. The synthetic cases establish this baseline:

| Case | Expected result |
| --- | --- |
| `clean` | Accepted, with rightward direction |
| `leftward` | Accepted, with leftward direction |
| `blur` | Accepted with mild simulated blur |
| `uneven-light` | Accepted with a dimmer second flash |
| `shallow` | Rejected when both stereo pairings fit |
| `clutter` | Rejected when a third round object is detected |
| `--missing-frame` | Rejected when camera B is missing |

`analyze_stereo_shot` in `pipeline.py` takes two 8-bit monochrome images,
their camera calibrations, and the optical flash interval in seconds. It
returns positions in meters, relative timestamps, launch metrics, and
reprojection errors on success, or a reason on rejection. The detector
expects two isolated bright ball silhouettes per view. Flash ordering
assumes forward motion. See [calibration](docs/calibration.md) for the camera model.

## Project Objectives

The primary measurements are:

- Ball speed (mph)
- Launch angle (degrees)
- Launch direction (degrees)
- Spin rate (RPM)
- Spin axis (degrees)

The system uses two cameras to observe a golf ball immediately after impact. High-contrast markers placed on the ball will assist in estimating its rotation.

## System Architecture

1. The microphone provides a GPIO impact signal to the Pico 2 W. The Pi 5 arms the Pico and receives timing reports over USB serial.
2. Two IMX296 cameras send free-running frames to the Pi 5 over CSI-2. The Pi buffers both streams and preserves each camera's exposure timestamps.
3. The Pi verifies the stationary ball and tracks early flight. A calibrated stereo fit provides launch metrics and estimated carry when enough verified frames are available.
4. SQLite links sessions, shots and capture metadata to frames on disk. The local Flask interface shows results and replays over HTTP.

See the [hardware wiring and bring-up guide](docs/camera_first_demo.md) and
the [IR driver and emitter circuit review](docs/lab-evidence/2026-11-10/v3-driver-and-irled2-circuit.md).

## Technology Stack

- Python 3.10+
- OpenCV
- NumPy
- SciPy
- Matplotlib
- PyYAML
- pytest

## Installation

Clone the repository:

    git clone https://github.com/giancarlov0729/fairway-fusion.git
    cd fairway-fusion

Create a virtual environment:

    python3 -m venv .venv
    source .venv/bin/activate

Install dependencies:

    python -m pip install -r requirements.txt
    python -m pip install -e .

## Repository Structure

- config/ - Camera and processing configuration
- src/fairway_fusion/cameras/ - Camera capture and synchronization
- src/fairway_fusion/calibration/ - Camera calibration
- src/fairway_fusion/detection/ - Ball and marker detection
- src/fairway_fusion/tracking/ - Ball and marker tracking
- src/fairway_fusion/analysis/ - Launch and spin calculations
- scripts/ - Development and execution scripts
- tests/ - Automated tests
- data/ - Calibration data and recordings
- docs/ - Technical documentation

## Development Status

Current phase: design prototype (M2), scoped to chip shots.

Working now:

- Live dual-camera capture on the Pi, with hands-free ball lock and microphone trigger
- Physical stereo calibration of the camera pair from a letter-paper target
- Speed, launch angle and estimated carry for chip shots, plus synthetic stereo vision
- One table tennis carry check of 15.4 ft estimated and 16.5 ft tape-measured to first landing, a 1.1 ft underestimate (6.7%). See the [recording and calibration evidence](docs/lab-evidence/2026-11-30/README.md).
- Pico capture control over USB serial, with timeout and reboot recovery
- SQLite storage of sessions, shots, captures, calibrations and recordings

Planned for the second phase:

- IR LED driver board assembly and flash timing checks on an oscilloscope
- Synchronized IR flash capture for full swings
- Spin rate and spin axis from marked balls

Automated tests run without cameras:

    python -m pytest

See [launch-angle setup, assumptions, and known limitations](docs/launch_angle.md),
[carry model](docs/carry.md) and the [November 30 lab evidence](docs/lab-evidence/2026-11-30/README.md).

## Team

Ethan Hatcher, Evan Weinblatt, Giancarlo Vidal, Harshil Rathod, Steffano Cornejo

University of Florida
Computer Engineering Senior Design

## License

To be determined.


### Browser interface

The browser uses HTML links and POST forms. Flask renders Live Capture, Recordings,
Session, Results, and History. No JavaScript framework, CDN, or npm build is required.
The only script is a small local file that refreshes Live Capture status in hands-free
mode. A Content Security Policy blocks all scripts on every other page.
Run the server with `--no-reload` when the Pico is connected.

Form submissions redirect to GET pages, so refreshing a result does not save another
shot. Single-use form tokens reject repeated submissions. Tokens live in one server
process; use a single process. After a restart or expired form, refresh Session before
submitting again. Results and history are restored from SQLite. During a connection
failure, revisit Results or Recordings before retrying a write. Live Capture
refreshes its HTML while an attempt is in progress. See
[the UI guide](docs/ui.md#live-capture-on-the-pi) for Pi setup and testing.

### Repeatable vision verification

From the repository root, with dependencies installed:

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe scripts/verify_vision_workflow.py
```

The verification script runs all six fixtures, checks results and retries, copies an
isolated database with its image folder, and processes a copied unprocessed pair.
It prints a JSON report and leaves artifacts in a new temporary directory. It never
uses the Pico, opens a listening server, or changes your normal demo database.
Optionally use `--output-dir .\instance\vision-check-001` with a new folder name.
Generated runtime captures are ignored by Git; keep the database and its `captures`
folder together when copying a demo.

# GateCam for RotorHazard: Development Alpha

> **Alpha: development testing only.** Automatic lap corrections can be wrong. Real flight accuracy and physical timer integration remain unverified.

## Credit and project scope

The camera capture, high-speed lookback, tracking, and original GateCam interface come from [SlapRF](https://github.com/kaack/SlapRF) and its contributors. This integration builds on their work. Please visit [slaprf.app](https://slaprf.app/) for the original project.

This is an independent RotorHazard integration experiment, not an official SlapRF release or an alternative timing platform. RotorHazard remains the race timer. SlapRF deserves credit for the camera foundation.

The companion app is maintained in a [SlapRF fork](https://github.com/wxyzsupermod/SlapRF/tree/gatecam-alpha), preserving upstream history and licenses. The working checkout came through [LouisHitchcock/SlapRF](https://github.com/LouisHitchcock/SlapRF). Please report integration issues in this repository.

## Downloads

- [Plugin alpha release](https://github.com/wxyzsupermod/rh-gatecam/releases/tag/v0.1.4-alpha.1)
- [Companion Android development APK and source](https://github.com/wxyzsupermod/SlapRF/releases/tag/gatecam-v0.1.6-alpha.1)

## Behavior

This plugin polls the GateCam phone app for forward crossings through the gate opening.
It matches camera crossings to radio laps with a 300 ms tolerance and a two-second processing delay.

- A matching camera crossing confirms the radio lap.
- Complete camera coverage without a crossing causes the plugin to delete the radio lap and announce **No**.
- A camera crossing without a lap causes the plugin to inspect each active pilot's RSSI trace.
  If exactly one pilot has a clear peak and all active pilots have complete readings, the plugin adds a lap at that peak's timestamp.
- Missing footage, a slow phone connection, or ambiguous pilot signals leave laps for review.

Deleted laps remain in RotorHazard's lap records with the deleted flag. The plugin logs each correction and sends a UI notification.
Enable voice announcements on the RotorHazard race page to hear **No**.

## Install

1. Download and install `slaprf-gatecam.apk` from the companion Android release linked above.
   Build instructions and full source are in the companion fork.
2. Download `rh_gatecam.zip` from this repository's alpha release and upload it through RotorHazard's plugin installer.
   For manual installation, copy `custom_plugins/rh_gatecam` into your RotorHazard data directory's `plugins` folder, usually `~/rh-data/plugins`.
3. Use RotorHazard with RHAPI 1.13 or later. Restart RotorHazard after copying the plugin.
4. Mount the phone beside the gate so the image shows approach, crossing, and departure.
5. Align the gate line with the opening, select the forward direction, and lock the line.
6. In GateCam Settings, select **Enable phone access over Wi-Fi**. Keep the camera app open. The Wi-Fi access setting is retained after restarting the app.
7. Connect the phone and RotorHazard to the same trusted local network.
8. In RotorHazard Settings, enter the phone URL under **GateCam verification**. Example: `http://192.168.1.50:18095`.
   Enter the phone's address, not the RotorHazard server's address. Neither address is hardcoded.
9. Set the minimum RSSI peak, RSSI separation, and minimum lap spacing for your track.
10. Enable camera verification and lap correction before starting a test race.

The app does not need a connection to a SlapRF timing server. The existing SlapRF connection indicator can remain offline.
The plugin starts camera scans by polling the phone. The phone's Live view also polls while the gate line is armed.
Tap **Arm** after aligning the line. The **Camera crossings** panel shows detection status and crossings from the last 30 seconds.
This panel works without a radio timer. The separate radio-confirmed pass list requires timing events.
Scanning stops five seconds after both the plugin and Live view stop polling.
The standalone phone endpoint uses the existing GateCam LAN access controls; do not expose it to the public internet.

## Calibration and limits

At initial setup, the app waits 5 seconds for the phone to settle, then learns the background for 30 seconds.
Keep the opening empty and run the gate LEDs during learning. Leave the app running to retain this background between heats.
RotorHazard requests a short refresh when a heat is staged. **Pre-heat background refresh** defaults to 2 seconds;
set 0 to disable it or choose up to 30 seconds. This extends the existing learned background instead of repeating initial setup.
The refresh does not delay RotorHazard's countdown. If a race starts before it finishes, early laps remain for review.
Use **Recalibrate background (30 s)** after moving the camera or changing the scene.
Restarting the app or changing camera/gate settings also requires initial learning.

Live scanning rejects gyroscope movement and broadly distributed scene changes. It suppresses pixels that changed repeatedly during learning.
Gate lighting that was not observed during calibration can still trigger detections. A drone overlapping a learned light pattern can be missed.
The Motion Threshold control adjusts the required brightness difference; higher values produce fewer detections.
Calibration and movement intervals supply no usable absence evidence for deleting a lap.
RotorHazard shows one notice when calibration starts and one when scanning resumes; the live countdown stays on the phone.

This is an experimental motion tracker, not a trained tiny-whoop classifier. It cannot reliably distinguish hands, people, or debris from drones.
Use a fixed mount, a clear background, and sufficient lighting. Test at the expected speed and distance before using automatic corrections.
Small or blurred drones, occlusion, and poor contrast can produce missed optical crossings and therefore incorrect lap deletions.
An absence of detected motion is not proof that no drone passed.

The detector requires at least four tracked observations and a forward crossing inside the gate-line endpoints.
Repeated optical detections within 150 ms are merged. Closely spaced drones may require manual review.
The camera does not identify pilots. The plugin compares RSSI peaks only from active, assigned seats.
RSSI values must be calibrated across receivers. The default minimum peak is 60; the default required peak rise and pilot margin is 8.
Each recovered peak must rise and fall, with readings covering 600 ms before and after the crossing.
Every assigned pilot needs complete readings, with no sample gap over 100 ms. Missing readings block recovery.
Two plausible peaks require review, even when one is much stronger. A strong competing flat signal also blocks recovery.
A nearby lap from any pilot reserves the crossing. The plugin checks again before insertion and never falls back to another pilot.
RotorHazard identifies each pilot by the assigned video channel. The uncertain step is matching that channel's signal peak to the camera crossing.
The default minimum recovered lap spacing is two seconds, including deleted and manually added laps.

The plugin measures phone clock offset with HTTP round trips. Requests over 150 ms cause corrections to pause.
It uses only analyzed camera coverage for deletions and shrinks coverage by the measured clock uncertainty.
Phone restarts, camera setting changes, and race resets discard pending evidence.
Corrections run during the race and for five seconds after race stop, using only crossings before the stop.
Wait five seconds before saving the race. Saving or clearing the race discards pending corrections.
The independent scanner shares the camera decoder with the existing lookback viewer. Decoder delays can leave coverage gaps.

## Phone API

`GET /v1/gatecam/crossings` returns:

- `streamId`: changes on process restart or camera/gate configuration changes.
- `sensorNowUs`: phone sensor clock in microseconds, sampled while creating the response.
- `ready`, `reason`: current analysis health.
- `crossings`: objects with `id` and `sensorUs`. IDs are unique within a stream.
- `coverage`: analyzed intervals with `startUs` and `endUs`, in the same sensor clock.

The feed retains 30 seconds of evidence, with at most 256 crossings.
Clients must deduplicate by `(streamId, id)` and must not interpret unavailable coverage as a negative crossing.
Simulation is excluded from this feed. The browser-only WASM demo does not supply real camera evidence.

## Verification

Run `python -m unittest discover -s custom_plugins/rh_gatecam/tests -v` from the repository root.
Run `go test ./internal/gatecam` in the companion fork for optical tracking and camera API tests.

Before race use, compare recorded footage with plugin decisions for forward flights, reverse flights, gate misses, close pilots, camera disconnects, and race restarts.
Unit tests use synthetic observations and mocked RotorHazard APIs. Local integration tests also exercised the real server with synthetic inputs. Neither establishes real flight accuracy.

### Build verification, 2026-12-29

- Android arm64 APK built successfully; Android signature verification passed.
- All 25 Python reconciliation and RotorHazard adapter tests passed.
- Go camera, API, tracker, storage, and specification package checks passed.
- The standalone GateCam web bundle compiled and its crossing endpoint returned the expected unavailable response for a simulated camera.
- The broader web suite passed 213 of 214 tests. An unchanged RotorHazard debug-view test expected a transparent background but received `none`.
- API compatibility was checked against RotorHazard `v4.6.0-beta.1`, which supplies RHAPI 1.13.
- Installed and launched APK 0.1.5 on Galaxy S26 Ultra using wireless debugging.
- Actual RotorHazard staging requested a two-second phone background refresh, retained the learned session, and resumed scanning over direct Wi-Fi.
- A local RotorHazard v4.6.0-beta.1 server passed end-to-end checks with simulated camera evidence and radio readings: rejection plus No announcement, matched lap retention, missed-lap recovery at RSSI peak, and calibration outage retention.
- Pure Java image tests cover initial learning, flashing lights, compact objects, distributed shake, gyroscope movement, short refresh, and retention between heats.
- These checks do not establish real tiny-whoop detection accuracy. Physical timer integration and real flight accuracy remain unverified.

API references: [RotorHazard RHAPI](https://github.com/RotorHazard/RotorHazard/blob/v4.6.0-beta.1/doc/RHAPI.md),
[plugin installation](https://github.com/RotorHazard/RotorHazard/blob/main/doc/Plugins.md).

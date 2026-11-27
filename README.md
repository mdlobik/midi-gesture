# HandFX: hand-tracking MIDI effects controller

Take your picking hand off the strings, hold it open above the guitar for a moment, then move it to shape reverb and delay. Drop it back to the strings and the settings stay where you left them.

* Real hand tracking (MediaPipe Hand Landmarker) on the built-in webcam. Every frame is processed on the Mac, and no video is uploaded or saved.
* A real CoreMIDI virtual device called **HandFX** that Ableton Live and Gig Performer see like a hardware controller.
* Optional MC8 Pro input (or any MIDI input) for arm/disarm and mode changes. Every binding is learned, so none of your existing mappings are assumed.

## Quick start (MacBook Air M4)

```bash
cd midi-gesture
./run.command          # or double-click run.command in Finder
```

The first run creates `.venv` from the hash-pinned `requirements.txt` and downloads the hand model (7.8 MB, SHA-256 verified). After that the app starts straight away.

* You need **Python 3.12**. If [uv](https://docs.astral.sh/uv/) is installed, the launcher uses it and fetches Python itself. Otherwise install it with `brew install python@3.12`.
* On first launch, macOS asks for **camera** access for the app that started HandFX (Terminal, iTerm, or Finder→Terminal). If you said no, go to System Settings → Privacy & Security → Camera.
* `./test.command` runs the automated tests.

Then connect it to your host as described in **[docs/HOST_SETUP.md](docs/HOST_SETUP.md)**. That guide also covers range limits, feedback and the MC8.

## Phone camera (Android)

Your Samsung can be the camera instead of the MacBook's webcam. The phone runs hand tracking on its own GPU and shows the full HUD. It sends only hand landmarks, never video, to HandFX on the Mac over local Wi-Fi. The Mac then applies the same gesture rules and sends the MIDI.

No laptop handy? The same app runs **standalone** from GitHub Pages: gestures, HUD and zone drawing, but no MIDI. See the top of docs/PHONE.md.

Setup takes a minute from the Mac's **Phone** tab, which shows two QR codes. Steps and stage tips are in **[docs/PHONE.md](docs/PHONE.md)**.

## Using it

| Do this | Result |
|---|---|
| Press **A** (or Arm, or an MC8 switch) | **ARMED**: gestures may now engage. The app always starts **DISARMED**. |
| Hold your right hand **open and still** inside the zone for about 0.35 s | A ring fills, then **LIVE** (red banner). The spot where you engaged becomes the neutral point. |
| Move right / left | Mix up / down |
| Move up / down | Reverb decay and delay feedback up / down |
| Lower your hand back to the strings | Released. Values hold. |
| Make a fist while live (clutch) | Released in place. Values hold. Useful for repositioning when you run out of room. |
| **1 / 2 / 3** or **M** | Space / Reverb / Delay mode, or next mode |
| **R** | Reset to baseline. This is the only action that makes values jump on purpose. |
| **Esc** | Disarm |
| **E** | Draw the activation zone on the preview with the mouse |

The keys only work while the HandFX window has focus. During a show, use MC8 bindings instead.

**Modes.** In **Space** (the default), X drives reverb mix and delay mix together, and Y drives reverb decay and delay feedback together. **Reverb** maps X to mix and Y to decay. **Delay** maps X to mix and Y to feedback. Each parameter has its own CC range (Lo/Hi), curve and baseline in the **Parameters** tab. In Space mode, those per-parameter ranges and curves are what make one gesture move four parameters musically. For example, by default delay mix stops at CC 115 and feedback at CC 105.

**The screen.** A dark neon HUD. The banner shows the state, and its colours are kept separate from the pink accent so LIVE can never be mistaken: dusty mauve DISARMED, mint ARMED, amber ENGAGING, solid red ● LIVE. The mirrored preview shows the zone as corner brackets, the release band and line, your tracked hand as a glowing skeleton (ignored hands faint), a gold line from the neutral point to your palm, and X/Y slider bars along the frame edges for the current mode. Four ring gauges show the outgoing CC values; the ones the current mode moves carry an X or Y tag and turn red while LIVE.

### Calibration, rehearsal check and controller status

* **Calibrate** (button next to Draw zone, also on the phone):
  1. Play normally for 8 seconds.
  2. Raise your picking hand open above the guitar and hold it still.

  HandFX then suggests a setup and shows it as a dashed gold zone, with the reasons. Nothing changes until you press **Apply**.
  * The zone, placed so its release line sits just above the highest point your picking hand reaches while playing, and clear of your fretting hand.
  * Whether the camera labels your hands the wrong way round.
  * Whether "open" should require all 5 digits.
  * A minimum hand size, and a stillness limit that matches how steady your raised hand is.
* **Rehearsal recorder** (Rehearsal tab): record a run-through as hand positions only (no video, about 1 MB per minute), then replay it with the current settings. The timeline and report show:
  * every engagement
  * near misses, where the dwell got past half
  * suspicious engagements: short and motionless, or happening while you were just playing

  Record yourself simply *playing* a song with HandFX disarmed. Replayed as "armed the whole time", a good setup shows zero engagements. Change a setting and replay again in seconds. Command line: `python -m handfx.rehearsal replay <file>`.
* **Status to your controller** (MIDI tab): HandFX can send a message of your choice when it becomes Armed, Disarmed, LIVE or Released, or changes mode. Use it to light MC8 switch LEDs or change its page, so you know you're LIVE without looking at a screen.
  * Every message starts disabled and is fully configurable, with a **Test** button for each.
  * The current state is re-sent whenever the controller is plugged in.

### How the interaction is made reliable

* **Engaging takes intent.** The hand must be the selected hand (left or right), at least a minimum size (so audience hands are ignored), have at least 4 of 5 digits extended, be inside the zone, and be *still* for the whole dwell time. A pick grip, a strum, or an open hand sweeping through the zone does not engage.
* **Values never jump.** All control is incremental: values only change by how far your hand has moved since the last frame. So engaging, re-engaging somewhere else, switching modes mid-gesture or reacquiring the hand cannot cause a jump. Every change also goes through a rate limit (4 full ranges per second). A randomized test checks this over 25 noisy sessions that include dropouts, mislabeled hands and teleports.
* **Exit versus downward adjustment.**
  * Moving down *inside* the zone adjusts.
  * The strip just below the zone is a **release band**. Values freeze there, and moving back up continues without a jump.
  * You are only released once your hand passes the **release line** below that band (hysteresis).
  * A *fast* downward stroke is held back for up to 0.25 s. If it ends in a release, it is thrown away, so dropping your hand to the strings never pulls decay or feedback down on the way.
  * A slow or deliberate downward move, or one that stops inside the zone, is applied.
* **Tracking loss.** Dropouts shorter than 0.25 s are bridged and values hold. Motion that happened while the hand was unseen is never applied. A longer loss releases control, keeps the values, and needs a new dwell to re-engage.
* **Only your picking hand.** The app follows one tracked hand and never jumps to another one, such as your fretting hand. A briefly mislabeled detection at the same spot is accepted. Two hands are detected so the fretting hand cannot "use up" the only detection slot.
* **Latch.** After arming, releasing or a clutch, your hand has to leave the zone or close once before a new dwell can start. Arming while your hand happens to be open in the zone therefore does nothing.
* **Jitter.** A One Euro filter smooths the position. A *backlash* dead zone then ignores small movements everywhere, not only at the start. Lag on fast moves stays low.

Everything above can be tuned in the **Tracking** and **Response** tabs. Settings save automatically, including the last values and mode:
`~/Library/Application Support/HandFX/settings.json`

## Stack choice

The app is written in **Python 3.12** and uses:

* MediaPipe 1.2.3 (Tasks API) for hand tracking
* OpenCV to capture frames through AVFoundation
* PySide6 (Qt 6) for the UI
* mido and python-rtmidi to create a CoreMIDI virtual port
* aiohttp, cryptography and qrcode for the phone link (local HTTPS + secure WebSocket, its own certificate authority, pairing QR codes), with the phone side in plain JavaScript using MediaPipe's web runtime

MediaPipe has native Apple Silicon wheels and is the most reliable off-the-shelf hand tracker. It runs comfortably at camera frame rate on an M-series CPU. A browser version could not create a real CoreMIDI virtual port, so you would need extra IAC routing. A native Swift app (Vision framework) would be more work for a prototype and harder to iterate on.

The gesture logic (`handfx/controller.py`) has no dependencies, so it is unit-tested without a camera.

```
handfx/
  controller.py  gesture state machine (pure, fully tested)
  handshape.py   open-hand / digit features from landmarks
  tracker.py     MediaPipe wrapper        camera.py   OpenCV capture
  engine.py      camera → tracker → controller → MIDI loop (worker thread)
  midi_out.py    de-duplicated, rate-limited CC sender
  midi_in.py     MC8 bindings, MIDI-learn, host feedback
  midi_io.py     CoreMIDI virtual ports + hardware input hot-plug
  mapping.py     range/curve mapping       config.py  settings
  ui.py          Qt window                 macos.py   App Nap opt-out
```

## Assumptions

* You play right-handed, so the picking hand is the **Right** hand. You can switch this. The webcam faces you, as on a laptop or stand. The default zone is the upper right of the mirrored preview. Redraw it with **E** after you set up the camera.
* macOS 15 or later. The pinned OpenCV wheel requires 15, and Qt requires 14. The M4 Air ships with 15.
* HandFX sends nothing at startup, when it is armed, or when it engages. MIDI only goes out when your hand moves a value, you press Reset, or you press a Learn button. "Send all values when arming" is available as an option.
* CC values are 7-bit (0–127). That gives 128 steps over each parameter's Lo–Hi range.

## What has and hasn't been verified

**Automated, run in a Linux container (130 tests, `./test.command`; the phone-link tests are listed in [docs/PHONE.md](docs/PHONE.md)):**

* **State machine (55 tests):**
  * accidental activation (sweeps, strumming, wrong hand, tiny hands, arming with an open hand)
  * dwell and glitch tolerance
  * directions in all three modes
  * mode change mid-gesture
  * dead zone, clamping and immediate reversal
  * release band hysteresis and freeze
  * quick-drop exit leaving values unchanged
  * slow and fast downward adjustment staying engaged
  * re-entry, clutch and disarm
  * short and long tracking loss
  * fretting-hand takeover attempts
  * a mislabeled detection at the tracked hand's position
  * baseline reset and host feedback
  * the randomized no-jump property over 25 seeds
* **MIDI logic:**
  * de-duplication, per-CC rate limit and trailing send
  * Learn solo
  * MC8 learn and binding (press counts, release ignored)
  * host feedback without echo
  * nothing sent at startup or on config changes
  * port-error reporting
  * own-port filtering and MC8 hot-plug, against a fake mido
* **Real MediaPipe on real photos:** five public MediaPipe sample images. Two open hands classify as open. Thumbs-up/down, victory and pointing classify as not open.
* **Real Qt window:** built off-screen and driven through arm → dwell → LIVE → MIDI → keyboard mode change → settings saved.
* **Launcher:** run from a clean copy. It installed every pinned dependency with hash checking and downloaded the verified model.

**Needs your Mac, webcam and host. Nothing here could be run in the container:**

1. The CoreMIDI virtual device **HandFX** appears in Ableton and Gig Performer, and CCs arrive. Check with `./run.command --list-midi`.
2. AVFoundation camera capture, the permission prompt, and camera index selection. Camera names come from `system_profiler` and their order may differ from the indices, so check the preview.
3. Frame rate and latency on the M4.
4. Whether MediaPipe labels your hands correctly under stage lighting. If they come out reversed, tick "Swap Left/Right labels".
5. Tuning the zone, dwell, release band and sensitivity to your posture and guitar.
6. MC8 Pro input and learned bindings.
7. Host feedback (Ableton "Remote" output / Gig Performer widget sync). See the sync section in HOST_SETUP.
8. The App Nap opt-out (`macos.py`, via the Objective-C runtime). It is written defensively and only logs if it fails.

### First check on the Mac (about 10 minutes)

1. Run `./run.command`. Confirm the preview shows you mirrored and the fps reads about 30.
2. Raise both hands. The labels should match your real hands. If they don't, tick Swap.
3. Press **E** and draw the zone above where your picking hand sits.
4. In Ableton, open the MIDI preferences and set Remote to On for the **HandFX** input. Press **A**, hold your hand open, and watch the Live track for CC activity.
5. Play normally for a minute while armed. The banner must stay green ARMED and never go red.

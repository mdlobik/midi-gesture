# Phone camera (Android)

> **No laptop with you?** Open the standalone app at
> **https://mdlobik.github.io/midi-gesture/** (after GitHub Pages is switched on, see below).
> It runs the same gesture logic on the phone, so you can try the gestures and set up the zone.
> It sends **no MIDI**; that needs HandFX on your Mac.
>
> Switch on GitHub Pages once: repo **Settings → Pages → Build and deployment → Deploy from a branch**,
> choose branch `claude/webcam-hand-tracking-midi-oadg5s` and folder **/docs**, then **Save**. It goes live in about a minute.
> `python tools/build_pages.py` regenerates `docs/phone/` from `handfx/web/`, and a test fails if they drift apart.

Your Samsung can be HandFX's camera. The phone runs the hand tracking itself and shows the full HUD. It sends only **hand landmarks** (21 points per hand, about 30 times a second) to HandFX on your Mac over local Wi-Fi. HandFX applies the same tested gesture rules and sends the MIDI to Ableton or Gig Performer.

**Video never leaves the phone.**

```
 phone (Chrome)                          Mac (HandFX)
 camera → MediaPipe (GPU) → landmarks ──wss──▶ gesture state machine → CoreMIDI → Ableton / GP
        HUD, gauges, arm/mode  ◀────── status (state, values, zone)
```

Why it's split this way:

* Phone browsers can't create MIDI ports on the Mac. The Mac side already does that, and it's tested.
* MC8 bindings, host feedback, ranges and settings all stay in one place, on the Mac.
* If Wi-Fi drops or the phone locks, the Mac sees tracking loss: values hold, control releases, and you must re-engage deliberately. Nothing can jump.

## Setup (once)

1. **Start HandFX on the Mac** (`./run.command`) and open the **Phone** tab.
2. **Put the phone and the Mac on the same network.**
   * On stage, the most reliable option is the phone's own **mobile hotspot** with the Mac joined to it. That avoids venue Wi-Fi and its client isolation.
   * Home Wi-Fi is fine for practice.
3. **Trust the Mac (one time).** Chrome only allows the camera on HTTPS pages. HandFX makes its own small certificate authority for your Mac.
   1. Scan the **left QR code** (Setup).
   2. Tap **Download certificate**.
   3. Go to Settings → Security and privacy → More security settings → Install from device storage → **CA certificate** → Install anyway → choose `handfx-ca.crt`.

   The certificate only lets your phone trust HandFX on your own Mac. Remove it any time under "User certificates".
4. **Open the app.**
   1. Scan the **right QR code** (Phone app). It carries the pairing code.
   2. Tap **Start camera** and allow camera access.
   3. In Chrome's menu, choose **Add to home screen**. From then on it opens full screen like an app.
5. On the Mac, set **Tracking → Camera source → Phone over Wi-Fi**.

**If you'd rather skip the certificate:** open the app link and choose Advanced → Proceed. The camera should still work, but Chrome warns every time, the app won't install to the home screen, and it won't cache offline.

## On stage

* **Mounting the phone:** put it on a mic-stand or music-stand clamp, facing you, roughly where a laptop webcam would be.
  * Use the **front camera** if you want to see the HUD on the phone.
  * Use the **rear camera** (Flip cam) for better tracking when the Mac's screen is your display.
* **Redrawing the zone:** tap **Draw zone** on the phone and drag a box over the area above your guitar. It saves on the Mac.
* **Keeping the screen on:** the app asks Chrome to keep the screen awake while it's running. If you switch apps or lock the phone, tracking stops and the Mac holds your values.
* **Feedback without looking:** the phone vibrates briefly when you go LIVE, and twice when control releases.
* **Pairing:** **New pairing code** on the Mac disconnects every paired phone. Rescan the app QR code afterwards.
* **Network changes:** when you switch networks, HandFX re-issues its server certificate for the new address automatically. The phone keeps trusting it, but the app's address changes, so rescan the QR code or bookmark both addresses.

## What's verified

**Automated in this repository:**

* **Wire format:** validation and the handling of malformed messages.
* **Wi-Fi jitter:** the phone-to-Mac clock mapping removes delivery jitter. 0–120 ms of random delay doesn't break the dwell stillness check.
* **Certificates:** the chain verifies, the IP addresses are correct, and the server certificate is re-issued on a network change.
* **Real HTTPS/WSS server**, with the certificate chain verified rather than ignored:
  * the pairing code is enforced
  * frames, commands, ping and status flow both ways
  * the newest phone takes over on reconnect
  * a new pairing code disconnects old phones
  * path traversal is blocked
  * correct content types are served
* **Engine:** phone frames engage control and send MIDI. A disconnect holds values. A zone drawn on the phone is saved on the Mac.
* **End to end:** the real phone app runs in headless Chromium with a fake camera showing a real photo, using real MediaPipe JS and the real server and engine. The Mac receives both hands with correct Left/Right labels, and Arm tapped on the phone arms the Mac.

**Needs your phone:**

* that Chrome trusts the installed HandFX CA
* GPU tracking frame rate on your Samsung (expect 25–30 fps)
* round-trip latency on your network
* "Add to home screen" and the screen staying on
* front vs rear camera tracking quality under stage light

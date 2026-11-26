# Host setup: Ableton Live 12, Gig Performer 5, MC8 Pro

HandFX creates one virtual MIDI device named **HandFX**:

| Port as your host sees it | Purpose |
|---|---|
| **HandFX** *input* (a CoreMIDI source) | The CCs HandFX sends. You must enable this one. |
| **HandFX** *output* (a CoreMIDI destination) | Optional. The host's value feedback, plus any commands. |

Default CCs, all on channel 1. Each one can be changed in the Parameters tab.

| CC | Parameter |
|---|---|
| 20 | Reverb mix |
| 21 | Reverb decay |
| 22 | Delay mix |
| 23 | Delay feedback |

## A CC value is not a percentage

HandFX sends a number from 0 to 127. The host turns that into the plugin's *normalized* 0–1 parameter, and the plugin decides what that means:

* **ValhallaDelay feedback:** normalized 0.5 is not "50 % feedback" on every model. Near the top of the range the delay can self-oscillate.
* **Valhalla reverbs:** decay is usually mapped non-linearly to seconds. CC 64 is not half the maximum decay.
* **Mix:** with CC control, mix values above roughly 50–70 % quickly turn into "all wet".

So limit the range **in two places**:

1. **In the host (the hard safety limit).** Set the mapping's min and max to the real plugin values you consider safe. For example, feedback 0–70 % or decay 0.8–6 s. Then even CC 127 cannot run away.
2. **In HandFX (the feel).** Lo/Hi decide which part of 0–127 your hand covers. Curve spreads the resolution: a value above 1 gives finer control at the low end, which suits decay and feedback.

Use the host limits for safety and HandFX Lo/Hi/curve for how it feels to play.

## Ableton Live 12

1. **Settings → Link, Tempo & MIDI → MIDI Ports:**
   * **Input: HandFX** → turn **Remote** on. You don't need Track.
   * Optional feedback: **Output: HandFX** → turn **Remote** on.
   * **Takeover Mode:** set it to **None**. The Sync section below explains why.
2. **Make the plugin parameters mappable.** On each plugin device, click the *Configure* (wrench) button, then touch the knob in the plugin window. The parameter then appears on the device and in MIDI Map mode.
3. **Map each one:**
   1. Press **⌘M** (MIDI Map mode).
   2. Click the parameter, for example the reverb's Mix.
   3. In HandFX, press **Learn** next to *Reverb mix*. HandFX sends only that CC and keeps the other three silent for 2 s.
   4. Repeat for the other three, then press **⌘M** again to leave Map mode.
4. **Set the range.** While still in MIDI Map mode, the Mapping Browser lists each mapping with **Min** and **Max**. Set them, for example Delay Feedback Max = 70 %.

**Alternative: an Audio Effect Rack.** Group the reverb and delay in a rack, map the plugin parameters to Macros (each macro mapping has its own Min/Max), and map the HandFX CCs to the Macros. This works well if you want several plugin parameters per CC.

## Gig Performer 5

1. **Options → MIDI Ports:** make sure **HandFX** is enabled as an input. To use feedback, enable it as an output too.
2. In the rackspace, add a widget (a knob is fine) for each parameter.
3. **Widget properties → Mapping:** pick the plugin block and the parameter. Set **Min/Max** for the parameter range, and a **Taper/curve** if you want one. This is the hard safety limit.
4. **Widget properties → MIDI:** press **Learn**, then press HandFX's **Learn** button for that parameter.
5. **Optional feedback:** enable the widget's **Sync** option, if your GP version offers it for MIDI-assigned widgets. GP then sends the widget's value back to the device. Because HandFX's input and output share one name, the value comes back to HandFX. Rackspace or variation changes then update HandFX's values. Please check this on your setup: the name of this option has changed between GP versions.

## MC8 Pro (optional)

You don't need to change anything about how the MC8 already talks to Ableton or GP. HandFX only *listens*.

1. Program spare switches to send messages you don't use elsewhere. A separate MIDI channel avoids collisions. Examples:
   * CC 102 value 127 on channel 16 → toggle arm
   * PC 0, 1, 2 on channel 16 → modes
   * Choose whichever messages you like.
2. In HandFX, open the **MIDI tab** and set *Controller input* to the MC8's USB port. If the MC8 is connected over 5-pin DIN, choose your MIDI interface. **Refresh** rescans the ports. If the MC8 is unplugged and plugged back in, HandFX reconnects automatically within about 2 s.
3. Press **Learn** next to an action, then press the switch.
   * **CC bindings** only match the **exact value** you learned. A switch that sends 127 on press and 0 on release therefore toggles once, not twice. Repeats within 150 ms are ignored.
   * **Note bindings** only trigger on note-on with velocity above 0.
   * **PC bindings** trigger on the program number.

Available actions:

* Arm
* Disarm
* Toggle arm
* Mode Space, Mode Reverb, Mode Delay
* Next mode
* Reset to baseline

**Seeing HandFX's state on the MC8 (optional).** In the HandFX **MIDI tab → Status to controller**, choose the MC8's USB port as *Controller output*. Then enable the events you want and give each one a message:

| Event | Sent when |
|---|---|
| Armed | HandFX is armed |
| Disarmed | HandFX is disarmed |
| LIVE | your hand takes control |
| Released | your hand lets go |
| Mode Space / Reverb / Delay | the mode changes |

Ways to use it:

* Light a switch's LED while LIVE: program that MC8 preset so the incoming LIVE and Released messages toggle its state.
* Jump the MC8 to a page per mode.

The exact messages the MC8 Pro accepts for toggling preset states, changing banks or pages, and showing messages are listed in Morningstar's MIDI implementation documentation for your firmware. HandFX lets you send any CC, note or program change on any channel, so match those. Use **Test** to check each one, and avoid messages that the MC8 also forwards to your host.

A message that matches a binding is used *only* as a command. It is never treated as feedback.

If the same MC8 message is also mapped in your host, both will react. Use messages that are unique to HandFX.

## Sync between HandFX and the host: what it does and its limits

HandFX controls *relatively*: your hand moves values up or down from where HandFX believes they are. It still has to send *absolute* CC values, because that is how MIDI mapping works. So everything depends on whether HandFX's idea of "current" matches the host.

**With feedback enabled** (the host sends mapped values back to the HandFX output, and *Accept host feedback* is ticked, which is the default):

* When automation, a preset or rackspace change, the mouse, or another controller changes a parameter, the host sends the new CC to HandFX. HandFX adopts it and does not echo it back. Your next gesture then continues from the host's real value.
* **Feedback is ignored while you are LIVE.** Your hand owns the value then, and the host echoing HandFX's own messages must not fight it. If something else changes the parameter *during* a gesture, your next movement overwrites it.
* **Feedback is 7-bit and is clamped to Lo/Hi.**
  * Values inside the range round-trip exactly; this is tested.
  * A host value outside Lo–Hi is clamped to the nearest end. The first gesture after that brings the host back inside the range, which is a small jump.
  * If the host and HandFX use different min/max scaling (for example host Max = 70 % with HandFX Hi = 127), feedback still works. The CC number is the shared language between them.
* **The host decides when it sends feedback.**
  * Ableton only sends it for parameters MIDI-mapped to HandFX with Remote enabled on the output. It may not send current values when a Set first loads.
  * Gig Performer only sends it for widgets with sync enabled.

**Without feedback**, HandFX only knows what it sent last. After the host value changes some other way, your first gesture sets the parameter to HandFX's remembered value plus your movement. That is a jump. Ways to manage it:

* **Reset to baseline** (R, the button, or the MC8). Deliberately puts both sides at known values. A good habit at the start of a song.
* **Send all four values when arming** (MIDI tab). Arming then syncs the host to HandFX.
* **Ableton Takeover Mode "Pickup".** Ableton ignores HandFX until the incoming CC crosses the current value. This avoids jumps, but the gesture feels dead until it catches up, so it is not recommended with feedback.

**Other notes:**

* HandFX never sends anything at startup, when it is armed, or when it engages.
* Changing a CC assignment, range or curve does not send anything until you next move the hand.
* The last values are saved, so after a restart HandFX assumes the host is still where you left it. If the host's set or presets changed in the meantime, use Reset or feedback to resync.

# 16Nøni – tape multitrack recorder

A 16-track recorder that behaves like a tape machine: destructive recording (punch in
over the tape), a wind/rewind transport, tape character (saturation, wow, flutter, hiss,
age, damage), varispeed, four insert slots per track and on the master, and a 16-channel mixer.

## Download (Windows 10/11, 64-bit)
Get the latest version from the [Releases page](https://github.com/arrandom/16Noni/releases):
- **`16Noni-<version>-setup.exe`**: the installer. It installs for your user only (no
  administrator rights needed; it can also install for all users), adds 16Nøni to the
  Start menu and can be removed from *Settings → Apps*.
- **`16Noni-<version>-portable.zip`**: no installation; unzip it anywhere and run `16Noni.exe`.

The installer is not signed with a paid certificate, so Windows SmartScreen may say
*"Windows protected your PC"*: click **More info → Run anyway**. Your settings are kept in
`%USERPROFILE%\.16noni.json`; uninstalling leaves them (and your sessions) where they are.

Sessions and presets from other people are safe to open: plug-ins outside the VST3 folders load only after you agree, and audio is read only from the session's own folder. See [SECURITY.md](SECURITY.md); each release lists the checksums of its files in `SHA256SUMS.txt`.

## Running from source
- **From source:** double-click `scripts\avvia.bat` (needs Python 3.10+), or run `python noni\main.py`.
- **Build the app:** `scripts\crea_exe.bat` (makes `dist\16Noni\16Noni.exe`).
- **Build the installer:** `scripts\crea_installer.bat` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)).
- **Run the tests:** `scripts\run_tests.bat` (or `python -m unittest discover -s tests -t .`).

On first launch open **Audio → Audio settings** and pick **ASIO** with your interface
for both input and output. Leave the buffer on *Auto* and set it in the driver's own
control panel. Playback uses the interface's outputs 1–2.

## Recording
1. Pick the channel's input (every track starts on `In 1`): `In 1`, `In 2`… or a pair such as
   `In 1+2` (both inputs summed onto one track).
2. Press the channel's **● REC** to arm it.
3. Press **●** in the transport (or `R`): the tape rolls and records on the armed tracks.
   While playing, `R` punches in and out. Recording replaces what was on the tape;
   **UNDO TAKE** (next to the tape character knobs) undoes only the last take.

**Pre-roll** (next to TAP: Off, 1 bar, 2 bars at the session tempo): pressing **●** while
stopped starts the tape that much earlier, so you hear what comes before, and recording
starts exactly where the playhead was. From the very start of the tape the pre-roll runs
in silence before it. During the pre-roll the click counts you in, even with CLICK off
(Options → *Click during the pre-roll* turns that off).

**Auto punch** (**PUNCH A–B**, key `P`): with A before B, **●** records only from A to B, to
the sample and with the latency taken into account; the tape starts the pre-roll before A
and keeps playing after B. Pressed while playing before A, it punches in when the tape gets
there. With **LOOP A–B** on as well, the tape goes back to the pre-roll after each pass and
records again: keep playing the part until it is right, then stop; *Undo* takes back only
the last pass. Pressing **●** again during a take (or its pre-roll) ends it.

Monitor **Auto**: you hear the input while stopped or recording, and the tape while playing.

**Pre-record inserts** (Options → Pre-record inserts): two `PRE` slots under each track's input.
They sit between the input and the tape, so their sound is recorded with the take — for
example an amp simulator to record a DI electric guitar already amplified. You hear them
while monitoring; the regular inserts below stay as mix effects on playback. Their latency
is compensated in the recording position.

**ECO** (next to the transport): for the lowest latency while recording.
- During recording the whole tape simulation is off (saturation, wow, flutter, hiss, age,
  damage); it comes back as soon as recording stops. The state display shows `● ECO`.
- As soon as a track is armed, the plug-ins on armed tracks and on the master switch to their
  low-latency settings when they have them (low/zero-latency or live mode, look-ahead off,
  oversampling off, minimum phase…). Plug-ins that still add delay are bypassed while armed.
  Everything goes back as it was when you disarm or turn ECO off.
- The plug-ins of muted tracks don't run (handy when you record on a muted track and listen
  through your interface's direct monitoring). Pre-record inserts are never bypassed on armed
  tracks.
- Pre-record inserts only run on armed tracks (with or without ECO): on the other tracks they
  sleep and use no CPU (their slots show `◦`).

## Desktop audio
Set a track's input to **Desktop** to record what Windows is playing (a browser, a player,
another program) in stereo. Arm and record as usual: no audio interface input is needed.
The track becomes a stereo track: its PAN works as a balance, and it is saved and exported as
a stereo WAV. (Stereo WAVs imported on a track are kept stereo too.)
- The source is the Windows default output; another playback device can be picked in
  Audio → Audio settings → *Desktop audio from*.
- A desktop track is never monitored (you already hear the desktop), and while it records its
  old tape stays quiet.
- If 16Nøni plays through the same device you capture, its own sound (tape and click) ends
  up in the recording as well: play 16Nøni through another device or through ASIO, or keep
  the other tracks muted while you record the desktop.
- Capture runs only while a desktop track is armed.

## Metronome
**CLICK** (or `C`) turns it on. Next to it: the sound (Beep, Click, Woodblock, Cowbell, Hi-hat,
Rimshot — choosing one plays it once), its volume knob, the tempo and **TAP**: tap it (or `T`)
in time; from the fourth tap the tempo, a whole number of BPM, follows your last taps. The first beat of each bar is
accented. The click goes straight to the output: it doesn't pass through the master (no
inserts, fader or MONO) and doesn't show on the master meters. Sound and volume are kept with
the session and remembered for new sessions.

## MIDI (instruments printed to tape)
1. Set the track's input to **MIDI**: a **♪** slot appears under it. Click it to load a VST3
   instrument (right-click: edit, bypass, replace, remove).
2. Arm the track and record: you play the instrument from your MIDI keyboard and its sound is
   recorded on the track as audio, like a synth recorded on a real tape machine.
   No audio input is needed. The recording is placed by the output latency only (the
   keyboard has no input latency).
3. MIDI inputs: all of them by default; pick one in Audio → Audio settings.

## Inserts (plug-ins)
Each track and the master have four insert slots, processed top to bottom (on tracks they
sit before the fader).
- Click an empty slot to add a **built-in effect** (EQ, Compressor, Limiter, Noise Gate,
  Reverb, Delay, Chorus, Phaser, Distortion, Bitcrush, High-pass, Low-pass, Gain) or a
  **VST3 plug-in** from the plug-in browser (*Browse…* for plug-ins outside the standard folders).
- **Plug-in browser:** search, and *Sort by* Flat (one list), Vendor, Category, Folder (where
  it's installed) or User (your own folders), as expandable folders. Vendor and category are
  read from each plug-in automatically (in the background the first time, about 20 s, then
  cached; Audio → Rescan picks up new ones). Right-click a plug-in to add it to ★ Favorites,
  change its category, vendor or type (effect/instrument), move it to one of your folders or
  hide it; in User view you can also drag plug-ins onto folders. Effects and instruments are
  listed separately.
- **Bypass plug-ins with no audio** (Options, on by default): a chain that gets no audio goes to
  sleep once its tail has died away (its slots show `◦`), and wakes up as soon as audio arrives.
- Click a full slot to open its editor; right-click for bypass, replace and remove.
- **Drag and drop:** drag an effect to another slot of the same chain to move it there (if that
  slot is full, the two swap places). Drop it on an empty slot of another track (or the master)
  to put a copy there; on a full slot of another track, the two swap.
- **Copy and paste:** right-click an effect → *Copy*, then right-click any other slot → *Paste*
  (a new copy with the same settings; instruments paste only into ♪ slots). To copy a whole
  chain, right-click a slot or the track number → *Copy inserts of Track N*, then *Paste inserts*
  on another track (or on the MASTER label): it replaces that track's inserts. Pre-record inserts
  have their own *Copy / Paste pre-record inserts*, so the two chains never mix.
- Plug-ins and their settings are saved with the session.
- VST3 windows open centred over 16Nøni and float above it while 16Nøni is the active app.
  One at a time: opening another plug-in closes the previous window.

## Latency
- **Freeze** (right-click a track number → *Freeze*): to free the CPU a track's plug-ins
  use, their sound is printed onto the same track, offline, effect tails included, and they
  are switched off. The pan is printed too and goes to the centre; the fader and the tape
  character still apply on playback. A frozen track shows ❄ on its number and its inserts.
  While frozen its inserts are locked and it cannot record, so freezing is never a way to
  get more than four effects on a track — or more than 16 tracks. *Unfreeze* (same menu)
  brings back the original audio, pan and inserts at any time: the original is kept, also
  in the saved session (`NN Name - original.wav`). Loading a preset unfreezes every track,
  since it replaces the inserts.
  A notice explains all this before freezing; tick *Don't show this again* to skip it
  (*Options → Explain freezing before freezing a track* brings it back).
- **Plug-in delay compensation:** plug-ins that report latency (linear-phase EQs, look-ahead
  limiters…) are compensated automatically: the tape is read ahead by that amount, so every
  track stays aligned. Master insert latency is added to the recording offset.
- **Measure latency (Audio menu):** connect output 1 to an input with a cable and press Start.
  16Nøni measures the real round trip to the sample and uses it for every overdub
  (saved per device setup). Without it, the figure reported by the driver is used.
- **Lowest latency:** ASIO with the smallest buffer that doesn't crackle (64–128); otherwise
  WASAPI exclusive mode. Monitor **Direct** lets you listen through your interface's direct
  monitoring (zero latency) while 16Nøni keeps the armed track quiet during recording.
- 16Nøni opts out of Windows power throttling and uses 1 ms timers, so it keeps full speed
  when another window is in front.

## Master
The **MONO** button sums the master to mono, to check how the mix holds up on one speaker.
It also applies to the mixdown export while it is on, and is saved with the session.

## Look
A flat dark interface: buttons light up softly under the mouse, faders and knobs turn to the
accent colour while you use them, and the title bar and menus are dark too.
View → Accent colour changes the accent (amber by default) everywhere, with presets or any
custom colour.

**Interface size** (View → Interface size): 90% to 175% of the normal size, for text and
controls alike (on top of Windows' own display scaling). It takes a restart: 16Nøni offers
to restart at once and reopens the open session (asking to save it first if needed).

**Help → Controls and shortcuts:** the shortcuts (your own, if you changed them) and a short
guide to recording, inserts and freezing, the tape character, monitoring and files.

**View menu:** the three panels (reels, transport, tape character) sit above the mixer, or
in a column on the left or the right of it; the faders always fill the mixer's height. In
both layouts, drag a panel by an empty spot to move it before or after the others.
*Tape animation* hides the reels, which saves the CPU spent drawing them; the other panels
take the room. The performance meter and the accent colour are here too. All of this is
remembered from one session to the next.

**Icon:** the logo is in `assets\logo.svg` (rendered to `assets\logo.png`). To use another one, run
`python scripts\make_icon.py path\to\logo.png` (needs Pillow) and rebuild with `scripts\crea_exe.bat`.
The channel strips and the master (as wide as a track) share the window's width (faders and
meters get a little thicker as they widen), up to a maximum: on very large screens the mixer
stays centred instead of stretching.

**Performance meter** (View → Performance meter, on by default): the CPU bar at the right of
the status line shows how much of each audio buffer's time is spent computing it (green, then
yellow above 60%, red above 85%), with a short peak mark. Close to 100% means dropouts.

## Tape character
- **BYPASS** (top right of the panel, or after *Applied on* when the panel is narrow) turns the whole tape character off: saturation, wow, flutter,
  hiss, age and damage. The knobs keep their values for when you turn it back on, and
  varispeed still works. It is saved with the session and also applies to the mixdown
  export. A key can be set for it in Keyboard shortcuts.
- **Applied on:** *Mix* runs 16Nøni's tape model once on the whole mix. *Every track* runs it
  on each track, like a real multitrack (a bit more CPU).
- **Per track:** the knobs control all the tracks, but each track has its own hidden values
  that are slightly different (saturation, bias, age, damage, hiss, each 2–10% up or down), and its own
  wow and flutter with different speeds and curves, as no two channels of a machine are
  aligned alike. A knob at 0 stays at 0 on every track.
- **Saturation** drives the tape harder (input gain into the tape, level kept steady at
  –18 dBFS; louder parts compress and distort more, like real tape).
- **Wow / Flutter** move the tape (with *Mix*, all tracks together): slow drifting wow and
  capstan flutter (9/18/27 Hz). Around 15% is subtle, 50% is clearly seasick.
- **Hiss** is calibrated in dB: 2% ≈ –89 dBFS, 10% ≈ –77, 25% ≈ –64, 50% ≈ –50, 100% ≈ –29 dBFS
  (per track: each track with audio adds its own hiss, about +3 dB in total with 16 tracks).
- **Age** is tape and head wear: treble loss from gap/spacing, head bump, slower tape.
- **Damage** is worn oxide: level wander and soft dropouts that lose treble first.
- Winding (← / →) speeds up gradually and settles at 20x; Stop brakes smoothly.

## Dropouts
If the audio buffer runs out (a crackle or a gap), a note appears for a few seconds in the
grey status line at the bottom, with the count since the audio started. If it happens often,
pick a larger buffer in Audio → Audio settings or use ECO while recording.

## Shortcuts
| Key | Action |
|---|---|
| Space | Play / stop |
| R / Num * | Record / punch |
| ← / → | Rewind / fast forward |
| 0 / Num 0 | Return to zero |
| L / C | Loop A–B / click |
| P | Auto punch A–B |
| T | Tap tempo |
| Ctrl+N / Ctrl+O / Ctrl+S / Ctrl+E | New / open / save / export mixdown |

Options → Keyboard shortcuts changes them (two keys per action, with Ctrl, Alt or Shift if
you like; locators, ECO, MONO and Undo last take can get one too). Your choices are remembered, like the
accent colour; *Reset to defaults* brings these back.

Knobs: drag up/down (Shift = fine), mouse wheel, double-click = default.
Right-click a channel number to import a WAV, export the track or erase it.

## Files
- Session: saving "Song" creates a folder `Song` with `Song.16n` in it and
  a `Tracks` subfolder holding one 32-bit float WAV per recorded track (mono, or stereo for
  stereo tracks), named after the track
  (`01 Guitar.wav`…). Saving again updates those files; renamed or erased tracks' old files
  are removed. Sessions saved by older versions open as before and move to this layout the
  next time they are saved.
- Autosave: while a session has unsaved changes, a copy is kept in `%USERPROFILE%\.16noni_recovery`
  (a few seconds after each take, undo or import, and every minute for other changes; only
  the tracks that changed are written again, in the background). Saving, starting or opening
  another session, or quitting normally removes it. If 16Nøni closes without that (a crash,
  a power cut), the next start offers to recover the session: recovered, it is marked as
  unsaved and *Save* writes it where it was. Declining keeps the copy aside in
  `.16noni_recovery_declined` until the next time.
- Session presets (File → Session presets): *Save current settings as preset* stores track
  names, inputs, faders, pans, mute/solo, inserts (with their settings), pre-record inserts,
  instruments, master, tape character and metronome, without any audio, in
  `Documents\16Noni Presets` (`.16np`). Picking a preset applies it to the open session; the
  recorded audio and the locators stay. *Load settings from a file* also takes the settings
  of any `.16n` session. Your own preferences (accent colour, audio device, shortcuts…) are
  not part of presets: they are kept per user anyway.
- Export mixdown: stereo, with tape character and inserts (whole tape or A–B only), as
  **WAV 24-bit**, **FLAC 24-bit** (lossless, about half the size) or **MP3 320 kbps** (to send
  a demo). Pick the type in the save dialog; the last one used comes first next time. MP3
  only exists up to 48 kHz: a session at 88.2/96 kHz is resampled for it.
- Export a single track (right-click its number): the same three formats.
- Export stems (File → Export all tracks): one file per recorded track (raw audio, no
  inserts), WAV or FLAC 24-bit. Not MP3: its encoder adds a little silence at the start,
  and stems must stay aligned.

## Code
| Folder | What is in it |
|---|---|
| `noni` | The app's code (below) |
| `tests` | Unit tests (Python's own `unittest`, nothing to install) |
| `scripts` | Run from source, build the exe and the installer, run the tests, make the icon |
| `assets` | Logo and icons |
| `installer` | Inno Setup script for the Windows installer |
| `.github` | Automatic test, build and release on GitHub |

| File in `noni` | What it does |
|---|---|
| `main.py` | The main window: transport, channel strips, menus |
| `dialogs.py`, `plugin_browser.py` | Dialog windows (shortcuts, audio, latency, effect knobs, export) and the plug-in browser |
| `layout.py` | Where the panels sit around the mixer (classic or column) and moving them |
| `widgets.py`, `theme.py` | Flat widgets (button, knob, meter, fader, reels), colours and fonts |
| `shortcuts.py` | Keyboard shortcuts and the user's key map |
| `labels.py` | Times, levels and input names as shown on screen |
| `mainthread.py` | Runs plug-in and audio-device work on the process main thread |
| `engine.py` | Audio engine: transport, recording, mixer, inserts, mixdown |
| `tapestore.py` | The tape: each track's audio, stored in chunks only where recorded |
| `tape.py` | Tape character: wow and flutter, saturation, hiss, age, damage |
| `session.py` | Session files (`.16n`) and presets (`.16np`) |
| `autosave.py` | Recovery copy of unsaved sessions, offered back after a crash |
| `plugintrust.py` | Which plug-in files a session may load without asking |
| `latency.py` | Round-trip measurement through a loopback cable |
| `fx.py`, `plugindb.py`, `vst3info.py` | Built-in effects, VST3 loading and the plug-in list |
| `wavio.py`, `audioexport.py` | WAV files; exports as WAV, FLAC or MP3 |
| `metronome.py`, `desktop.py`, `midi.py` | Click sounds, desktop audio, MIDI input |

## Contributing
Bug reports and ideas are welcome in [Issues](https://github.com/arrandom/16Noni/issues);
code through pull requests. Every pull request runs the tests and builds the installer on
GitHub (Actions → Build): the result can be downloaded from the run to try it.
To publish a version: set `VERSION` in `noni/labels.py`, merge, then push a tag with the same
number (`git tag v0.1.0` and `git push origin v0.1.0`): GitHub builds the installer and
the portable zip and publishes them as a release.

## License
16Nøni is free software: you can redistribute it and/or modify it under the terms of the
[GNU General Public License v3.0](LICENSE) (or, at your option, any later version).
It comes with no warranty. The app bundles other open-source components, listed with their
licenses in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

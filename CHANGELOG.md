# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.7.0] - 2027-01-01

### Added
- **Now Playing on the TV.** When you cast to a device with a screen without sharing yours, it shows the cover, title,
  artist and position of what's playing, on a flowing background in the cover's colours, with visuals that move with
  the music. Choose from three looks on the Screen tab, also while casting: *Poster*, *Flow* and *Pulse*. It works with
  any player that shows up in Windows' own media controls; other sound gets a picture of the app's own. A
  picture needs a delay of at least 0.3 s: turn off *Show what's playing* on the Screen tab for the shortest delay, or
  to keep titles off the TV.
- **The original covers.** Browsers pass on only tiny covers, which look blurred on a TV. The TV shows the small one at
  once, and a moment later it clears up into the original: the title and artist are looked up at YouTube Music and, if
  needed, at YouTube and Apple, and a cover is used only if it is the same picture. Originals are kept on your PC, so a
  song you play again has its cover right away; those you no longer play are deleted, and they never take more than
  100 MB. Turn off *Find the original cover online* on the Screen tab if you don't want titles to be looked up.

## [1.6.4] - 2027-01-01

### Fixed
- Pressing *Cancel* right after *Start casting* no longer shows an error, and a speaker that can't be reached is
  reported as such.

## [1.6.3] - 2027-01-01

### Fixed
- Headphones or speakers unplugged while *Mute this PC while casting* had them muted stayed silent, and another
  device was unmuted instead. They are now unmuted as soon as they are back.
- When the speaker drops off the network for a while, the app no longer shows another speaker's name.
- Quality, delay and *Play from* are remembered when you change them while casting, not only when casting starts.
- *Search again* in the tray menu no longer replaces the status while casting.
- A damaged settings file or a wrong PC clock can't break the start or the update checks.
- On the command line, a cast that fails ends with an error code, and impossible values are refused.
- Installing from source with `pip install .` gives a complete app.

## [1.6.2] - 2027-01-01

### Fixed
- **Changing the screen settings while casting no longer breaks the sound.** After a change, or any reconnect, the
  sound and the picture were started on different clocks, so the TV held the sound back ("The sound got stuck") and
  kept reconnecting. Both now start together, every time.
- After a change the screen was captured the slow way until the app was restarted. It stays on the graphics card now.
- Changing the resolution or the main display in Windows while casting is picked up within a second or so,
  and the picture size follows if the change lasts.

### Changed
- Frame rate, video bitrate, fit, edge margin and *Adapt to my network* change while the stream runs, without the
  pause of a new one. Only another picture size, codec or delay still needs that.
- A resolution taller than your PC's screen is no longer sent enlarged, which only cost time and bandwidth; the
  setting says so. *Ignore the device's limits* sends what you choose, unless the TV turns out not to keep up.
- With the screen shown, the delay can now go down to 0.3 s instead of 0.4 s. If that breaks down, the app goes back
  to 0.4 s by itself.
- A device that accepts H.264 but doesn't play it gets VP8 after a few seconds, instead of endless reconnecting.
- If this PC can't encode the chosen frame rate in time, it sends fewer pictures instead of falling behind.
- If the TV can't keep up, the app switches to a lower frame rate or a smaller picture instead of retrying the same.

## [1.6.1] - 2026-12-31

### Fixed
- A new version shows up when you open the app. It used to look only every 6 hours, even if you reopened it.

## [1.6.0] - 2026-12-31

### Added
- **Theme setting.** Settings › General has *Theme*: System (follows Windows), Light or Dark. It switches at once,
  and System now follows Windows while the app is running, not only when it starts.

### Changed
- **Screen mirroring is much steadier.**
  - The screen is captured on the graphics card where possible, which takes far less of the processor, and frames
    are sent at an even pace: "30 fps" used to come out at about 20.
  - Sound and picture go out through one paced sender, sound first, instead of in bursts that overflowed Wi-Fi
    routers. Lost packets are re-sent once, not several times over.
  - The first picture is about a quarter of the size, so mirroring starts faster and with fewer losses.
  - *Adapt to my network* reacts to packets queuing up as well as to losses, and waits longer each time a step
    back up fails, instead of swinging between qualities.
  - *Auto* resolution now matches your PC's screen (up to 1080p) and no longer enlarges a smaller one.
- The PC stays awake while casting, and its display stays on while your screen is shown.
- Changing the sound quality while casting no longer interrupts the stream.
- Screen options can be changed as soon as *Show my screen* is turned on during a cast.

### Fixed
- **Showing one window never turns into showing your whole screen.** If the window is closed or hides in the tray,
  the TV shows black until you pick something else or the window is back, and the app tells you. Before, it switched
  to the main display, also when you changed a setting while the window was minimised.
- **Reconnecting.** After a Wi-Fi drop, sleep or a speaker restart, the app waits for the connection to come back
  (up to 10 minutes) instead of using up its retries within seconds. It no longer mistakes a network loss for
  someone stopping the cast, or two losses in a row for another device taking over.
- **Cast when the app opens** waits up to 10 minutes for the speaker and tries again if a start fails; it gave up
  after 15 seconds, often before Wi-Fi was ready. It stops trying as soon as you do something yourself.
- Starting again right after stopping no longer fails on some TVs.
- With *Show my screen* on, casting to a speaker without a screen now sends the sound instead of failing.
- If the sound gets stuck while the picture carries on, the stream is restarted.
- Unplugging or switching audio devices no longer ends the cast if the new device takes a moment.
- Speakers are found again after Wi-Fi comes up late or the PC wakes from sleep.
- *Stop* works immediately while still connecting.
- A second copy run with its own settings folder no longer takes over the installed app's *Open when Windows starts*.
- The PC's sound is restored if Windows shuts down or you sign out while casting with the PC muted.

## [1.5.0] - 2026-12-15

### Added
- **The app updates itself.** It checks GitHub for a new version shortly after it starts and every few
  hours, downloads the right file for your PC (x64 or ARM64, installer or portable), and only uses it if it
  matches the release's SHA-256 checksum. It then installs without asking when the app is hidden in the
  tray and not casting, or as you close it, and opens again where it was. A banner shows the progress and
  offers *Restart to update* if you'd rather not wait. Settings › General has *Keep up to date* (on by
  default) and *Check now*; the tray menu has *Check for updates*. MSI and from-source copies are told
  about the new version and open the download page instead.

## [1.4.1] - 2026-12-15

### Fixed
- **The "Show my screen" switch looked off while it was on.** Switches now slide when you click them, not
  only when the app sets them, so every switch in the window shows its real state.
- In a narrow window the volume slider was squeezed to a sliver beside the Start button. Below about 470 px
  the volume now sits under a full-width button.

## [1.4.0] - 2026-12-15

### Changed
- **New look, built from the Knowns UI kit.** Switches, buttons, the delay selector, the volume slider,
  status badges, alerts and the speaker picker now match the kit's components, in its neutral dark and
  light themes. The speaker picker shows each speaker with a cover; the top of the window is a live
  activity bar with the time cast; a spinner shows while speakers are being found.
- **A hero panel and live charts.** The speaker, status, time cast, a live waveform, Start/Stop and the
  volume share one capsule that glows in the speaker's colours while it casts. While casting, three charts show
  the speaker's latency, the audio level and how steady the link is (hover a chart to read a value).
- Settings are one tabbed panel (Audio, Screen, General) with new controls instead of drop-downs: a quality
  slider with a stop for every bitrate, cards for the delay and for how the picture fits the TV, and chips for
  resolution, edge margin, frame rate and codec.
- Controls move with the kit's spring animations (switch, selector, accordion, menus). Nothing animates
  if Windows' "Show animations" is turned off.

## [1.3.0] - 2026-12-15

### Added
- **Show my screen** on a TV or set-top box (Chromecast with Google TV, Jio set-top boxes, Cast-enabled TVs),
  with the sound, picture and audio kept in sync. The new Screen card lets you choose:
  - **What to show:** mirror your main screen, or just one window, chosen from a picker with pictures of
    each (like Alt+Tab).
  - **Resolution:** Auto (matches the device's display, up to 1080p), 480p, 720p, 1080p, 1440p or 4K.
  - **Fit:** Fit (whole screen, black bars if the shapes differ), Fill (crop to fill the TV) or Stretch.
  - **Edge margin:** a black border for devices that zoom in and cut off the picture's edges.
  - **Advanced:** frame rate (15 to 60), video bitrate (2 to 60 Mbit/s), codec (VP8 or H.264) and an
    override for the device's own limits, so 1440p and 4K can be sent to devices that show them. Capture and
    encoding run in parallel; how high you can go depends on your PC.
  - **Adapt to my network:** lowers the picture quality automatically when Wi-Fi struggles and restores it when
    it is steady.
  All of these can be changed while casting; settings that need a new stream restart it briefly.
  On the command line: `--screen [auto|480|720|1080|1440|2160]`, `--screen-source`, `--screen-fit`,
  `--screen-margin`, `--screen-fps`, `--screen-bitrate`, `--screen-codec`, `--ignore-device-limits`,
  `--no-adapt` and `--list-screens`. VP8 is used by default (H.264 if the device refuses it).

### Fixed
- "Couldn't start: The speaker didn't start its audio-mirroring receiver" on TVs and set-top boxes. Devices
  that have no audio-only receiver now use Google's *Chrome Mirroring* receiver instead.

## [1.2.1] - 2026-12-07

### Fixed
- A reconnect attempt that failed was never retried, leaving the app showing "casting" with no sound.
- If the speaker stays unreachable for 30 seconds, this PC's sound is restored (and muted again when the speaker
  is back), instead of staying muted until you press Stop.
- Running a command-line command while the window was casting no longer unmutes the PC.

## [1.2.0] - 2026-12-05

### Changed
- Complete redesign. The app is rebuilt in Qt (PySide6) with its own visual identity: graphite neutrals, a
  signal-mint accent and the Geist typeface, with dark and light themes that follow Windows.
- Modern components and motion: a sliding segmented control, animated switches and buttons, a live
  audio-level indicator, a breathing status pill and a window fade-in.
- Phosphor icons throughout, in the app, the tray menu and the website.
- Release downloads now have stable names (for example `ChromecastAudio-x64-setup.exe`), so links to the
  latest release never go stale.
- New responsive product website with scroll animations, dark and light themes, and automatic
  recommendation of the right download for your PC.

### Added
- The tray icon is shown on the taskbar on first run instead of being hidden in the overflow menu
  (if you hide it again in Windows Settings, that choice is kept).
- Accessible names for every control, for screen readers and UI automation.

### Removed
- tkinter, sv-ttk and pystray dependencies.

## [1.1.0] - 2026-12-05

### Added
- System tray icon with start/stop, speaker picker, speaker volume, PC mute and startup options.
- **Open when Windows starts** option (starts hidden in the tray).
- Native **Windows on ARM (ARM64)** builds alongside x64.
- Installer (`setup.exe`), MSI package and portable exe for each architecture.
- Single-instance behaviour: launching the app again brings back the running window.
- Notifications when casting stops, fails or another device takes over the speaker.

### Changed
- Audio capture now uses WASAPI loopback directly via COM (no PortAudio), with exact capture timestamps.
- Every stream starts a fresh receiver session and is sent from a fixed local port, so reconnects and app restarts are accepted immediately.
- Closing the window keeps the app running in the tray. Use **Quit** in the tray menu to exit.

### Fixed
- Two senders fighting over one speaker: the app now steps back when another device starts casting.
- Stale receiver feedback no longer hides a stalled stream; health is based on acknowledged audio.

## [1.0.0] - 2026-12-04

### Added
- First release: casts all Windows audio to Google Cast speakers using native Cast audio mirroring
  (Opus over encrypted RTP), with about 0.2 s of delay.
- Speaker discovery, quality and delay settings, speaker volume, mute-PC-while-casting, auto-reconnect.

[Unreleased]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/compare/v1.7.0...HEAD
[1.7.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.7.0
[1.6.4]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.6.4
[1.6.3]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.6.3
[1.6.2]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.6.2
[1.6.1]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.6.1
[1.6.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.6.0
[1.5.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.5.0
[1.4.1]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.4.1
[1.4.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.4.0
[1.3.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.3.0
[1.2.1]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.2.1
[1.2.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.2.0
[1.1.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.1.0
[1.0.0]: https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/tag/v1.0.0

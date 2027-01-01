<div align="center">

<img src="assets/icon.png" width="96" alt="Chromecast Audio for Windows icon">

# Chromecast Audio for Windows

**Cast all of your Windows PC's audio, from any app, to Chromecast, Google Home, Nest and other Google Cast speakers, with about 0.2 seconds of delay.**

[![Latest release](https://img.shields.io/github/v/release/saivaibhavv/Chrome-Cast-For-Windows?label=download&color=1a73e8)](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/saivaibhavv/Chrome-Cast-For-Windows/total?color=34c759)](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases)
[![CI](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/actions/workflows/ci.yml/badge.svg)](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/actions/workflows/ci.yml)
[![Windows 10 | 11 · x64 | ARM64](https://img.shields.io/badge/Windows%2010%20%7C%2011-x64%20%7C%20ARM64-0078d4?logo=windows)](#download)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/app-light.png">
  <img src="docs/assets/app-dark.png" width="420" alt="Chromecast Audio for Windows: casting live to a Google Cast speaker, with output level meter, volume, quality and delay settings">
</picture>

</div>

Chrome's **Cast tab** only sends the sound of one browser tab. **Chromecast Audio for Windows** sends
*everything you hear on your PC* to your Google Cast speaker: the Spotify, Apple Music, VLC and YouTube
Music desktop apps, games, Discord, video players, system sounds and every browser. It uses the same
native **Google Cast audio mirroring** protocol as Chrome, so the sound arrives about **0.2 s** behind
your PC instead of the 5–10 s typical of "stream to Chromecast" tools.

## Download

| Your PC | Installer (recommended) | MSI (IT / Intune / GPO) | Portable (no install) |
|---|---|---|---|
| **Windows x64** (Intel / AMD) | [Installer](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-x64-setup.exe) | [MSI](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-x64.msi) | [Portable](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-x64-portable.exe) |
| **Windows on ARM** (Snapdragon / Copilot+ PCs) | [Installer](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-arm64-setup.exe) | [MSI](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-arm64.msi) | [Portable](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/releases/latest/download/ChromecastAudio-arm64-portable.exe) |

Not sure which one you need? Open **Settings → System → About** and look at *System type*.
All builds install per user, so no administrator rights are needed. Checksums are in `SHA256SUMS.txt` on each release.

> **"Windows protected your PC"?** The app isn't code-signed yet, so SmartScreen may warn about a
> new download. Click **More info → Run anyway**. Every release is built from this source code by
> [GitHub Actions](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/actions/workflows/release.yml).

## Features

- **Show your screen on a TV or set-top box**, with sound and in sync. Mirror your main screen or just one window (pick it from a picture grid, like Alt+Tab; if that window closes, the TV goes black instead of showing the rest of your screen), choose the resolution (Auto matches your PC's screen; up to 4K), how it fits the TV (fit, fill or stretch) and an edge margin for devices that cut off the edges. *Adapt to my network* lowers the quality by itself when Wi-Fi struggles. Advanced settings cover frame rate up to 60, bitrate up to 60 Mbit/s and VP8 or H.264. Everything can be changed while casting. Speakers just get the sound.
- **Now Playing on the TV.** If you don't share your screen, a TV shows the cover, title and artist of what's playing on a flowing background in the cover's colours, with visuals that move with the music. Choose from three looks: *Poster*, *Flow* and *Pulse*. Browsers pass on only tiny covers, so the app finds the original online within a few seconds (you can turn that off). It works with any player that appears in Windows' media controls (Spotify, YouTube Music in a browser, and so on), and you can turn it off.
- **All system audio.** Captures your PC's output mix (WASAPI loopback), so every app and game is included.
- **Low latency, about 0.1–0.4 s.** Native Cast Streaming (RTP + Opus), the same method Chrome's *Cast tab* uses. No HTTP buffering.
- **Real output-level meter**, speaker volume, and an option to **mute the PC while casting** so you don't hear an echo.
- **System tray controls.** Start/stop, switch speaker, change volume and toggle options without opening the window. The icon is shown on the taskbar on first run.
- **Start with Windows.** Opens quietly in the tray at sign-in and can start casting to your speaker automatically.
- **Finds speakers automatically:** Google Nest / Home speakers, Chromecast, Cast-enabled TVs and soundbars, and speaker groups.
- **Recovers by itself.** Reconnects after Wi-Fi drops, sleep and speaker restarts (it keeps trying for 10 minutes), follows you when you switch audio devices, and steps aside when another device starts casting.
- **Modern, resizable window** in light or dark, or following Windows, with a two-column layout when wide.
- **Adjustable** Opus quality (64–256 kbps) and playout delay (0.1 / 0.2 / 0.4 s).
- **Updates itself.** The installed and portable apps look for new versions on GitHub, download the right file for your PC, check it against the release's SHA-256 and install it quietly: when the app sits in the tray and isn't casting, or when you close it. A banner offers *Restart to update* if you'd rather do it now. Turn it off under Settings › General › *Keep up to date*.
- **Native x64 and ARM64 builds**, as an installer, an MSI or a portable exe.
- **Private.** No account, no cloud and no telemetry. The app goes online for two things only, and you can turn off both: GitHub's latest-release page, to find updates, and the original cover of the song shown on a TV, for which its title and artist are sent to YouTube and, if needed, Apple. Audio goes straight from your PC to your speaker over your local network, encrypted with AES-128.

## How to use

1. Install and open **Chromecast Audio**. Your PC and speaker must be on the same network.
2. Pick your speaker and click **Start casting**.
3. Play anything on your PC. It now comes out of the speaker.

Closing the window keeps the app in the **system tray**; right-click the tray icon for controls, or **Quit** to exit.
The first time it runs, Windows Firewall may ask for permission. Click **Allow**.

| Setting | What it does |
|---|---|
| **Play from** | Which Windows output to capture. *Windows default* follows your default device, even if you switch it while casting. |
| **Quality** | Opus bitrate. 192 kbps is transparent for music; use 64 kbps on weak Wi-Fi. |
| **Delay** | How much audio the speaker buffers. 0.2 s suits most networks; use 0.4 s if you hear dropouts, or 0.1 s on strong Wi-Fi. With a picture on the TV (your screen, or what's playing) it is at least 0.3 s. |
| **Show what's playing** | On the Screen tab. While your screen isn't shown, a TV shows the cover and title, and moves with the music. Turn it off for the shortest delay, or to keep titles off the TV. |
| **Look on the TV** | How that picture looks: *Poster* (large cover), *Flow* (glowing lines) or *Pulse* (round cover with rays). You can switch while casting. |
| **Find the original cover online** | On by default. Browsers give other apps only a tiny cover (120 pixels at YouTube Music). The title and artist of the song are looked up at YouTube Music and, if needed, at YouTube and Apple, and the large cover is used only if it is the same picture. Nothing is looked up unless a TV is showing *Now Playing* and the player's cover is small. |
| **Mute this PC while casting** | Silences the PC's own speakers. The speaker still gets full-volume audio. |
| **Theme** | System (follows Windows), Light or Dark. Switches straight away. |
| **Cast when the app opens** | Reconnects to your last speaker automatically, waiting up to 10 minutes for it to appear. |
| **Open when Windows starts** | Starts minimized to the tray when you sign in. |

## Why not just use Chrome's "Cast tab" or "Cast desktop"?

| | Chrome *Cast tab* | Chrome *Cast desktop* | **Chromecast Audio for Windows** |
|---|---|---|---|
| Sound from desktop apps (Spotify, games, players…) | No | Yes | Yes |
| Works with audio-only speakers (Nest Mini, Nest Audio, Chromecast Audio) | Yes | No *(needs a screen)* | Yes |
| Needs a Chrome window open | Yes | Yes | No |
| Runs in the tray and starts with Windows | No | No | Yes |
| Mute the PC while casting, quality and delay settings | No | No | Yes |

## FAQ

<details><summary><b>How do I cast my whole PC's sound to a Google Home or Nest speaker?</b></summary>

Install Chromecast Audio for Windows, choose the speaker and click **Start casting**. Everything your PC plays then comes out of the speaker.
</details>

<details><summary><b>Can I play the Spotify desktop app (or Apple Music, VLC, games) on a Chromecast from Windows?</b></summary>

Yes. The app casts the output of Windows itself, so any app that makes sound works without casting support of its own.
</details>

<details><summary><b>How much delay is there? Can I watch videos?</b></summary>

The speaker plays 0.1–0.4 s behind the PC, depending on the **Delay** setting. That's unnoticeable for music. For video, choose 0.1 s; a small offset may remain.
</details>

<details><summary><b>Which devices are supported?</b></summary>

Google Cast devices that can receive Chrome tab casting: Google Home / Nest speakers and displays, Chromecast, Chromecast Audio, Chromecast with Google TV, and TVs, soundbars and speakers with Chromecast built-in. Speaker groups are listed too.
</details>

<details><summary><b>Does it work on Windows on ARM (Snapdragon X / Copilot+ PCs)?</b></summary>

Yes. There are native ARM64 builds, so it doesn't run under emulation.
</details>

<details><summary><b>Do I need Google Chrome or a Google account?</b></summary>

No. The app talks to the speaker directly over your local network.
</details>

<details><summary><b>Nothing plays / "the speaker isn't answering"</b></summary>

- Make sure the PC and the speaker are on the same network (guest Wi-Fi networks usually block devices from talking to each other).
- Allow the app in Windows Firewall: the app offers an **Allow in firewall** button when it detects this problem.
- If another phone or PC just cast to the speaker, wait a few seconds. The app keeps retrying for ~30 s.
</details>

<details><summary><b>Is it free? Is it safe?</b></summary>

It's free and open source under the MIT license. There's no telemetry. Audio never leaves your local network and is encrypted between PC and speaker.
</details>

## How it works

```
WASAPI loopback ─► Opus (10 ms frames) ─► AES-128-CTR ─► Cast RTP over UDP ─► speaker
  (what you hear)                                        ◄── RTCP ACK / NACK / reports
```

1. **Capture**: WASAPI loopback (via COM, no native dependencies) records the chosen output device's mix. A silent keep-alive render stream keeps packets flowing through silence.
2. **Session**: on the Cast control channel (TLS, port 8009) the app launches Google's *Chrome Audio Mirroring* receiver (`85CDB22F`) and sends an `OFFER` on `urn:x-cast:com.google.cast.webrtc` for one Opus stream (SSRC, AES key and IV mask, target delay). The speaker `ANSWER`s with a UDP port.
3. **Streaming**: each 10 ms Opus frame is encrypted and sent as Cast RTP. RTCP sender reports keep the clocks in sync, NACKed packets are re-sent, and frames that would arrive too late are dropped.
4. **Screen** (optional): Windows' desktop duplication captures the display on the GPU, and it is encoded to VP8 or H.264 at a steady rate. Audio and video share one paced sender, sound first, so a big picture can't flood the Wi-Fi. The bitrate drops when packets get lost and climbs back when the link is steady. Without screen sharing, a TV gets a 720p *Now Playing* picture the same way, drawn from what Windows' media controls report and the sound being sent.
5. **Recovery**: if the speaker stops acknowledging audio, the app starts a fresh receiver session; if the control connection is down, it waits for that first. Streams always come from the same local UDP port, because the receiver stays bound to the last sender's address for ~15 s.

The wire formats follow Google's open-source reference implementation, [Open Screen](https://chromium.googlesource.com/openscreen/+/refs/heads/main/cast/streaming/).

| Module | Purpose |
|---|---|
| [`streaming.py`](chromecast_audio/streaming.py) | Cast Streaming: OFFER/ANSWER, Opus, AES-CTR, paced RTP sender, RTCP |
| [`capture.py`](chromecast_audio/capture.py) | WASAPI loopback capture through COM |
| [`caster.py`](chromecast_audio/caster.py) | Speaker discovery (mDNS) and the mirroring session |
| [`screen.py`](chromecast_audio/screen.py), [`dxgi.py`](chromecast_audio/dxgi.py) | Screen capture, video encoding, quality that adapts to the network |
| [`covers.py`](chromecast_audio/covers.py) | Finds the original of the tiny covers that browsers pass on, checks that it is the same picture, and keeps it for a while |
| [`now_playing.py`](chromecast_audio/now_playing.py), [`ui/now_playing_card.py`](chromecast_audio/ui/now_playing_card.py) | What's playing (from Windows' media controls) and the picture of it for the TV |
| [`engine.py`](chromecast_audio/engine.py) | Start/stop, reconnects, device changes, PC mute |
| [`power.py`](chromecast_audio/power.py) | Keeps the PC awake and on time while casting |
| [`gui.py`](chromecast_audio/gui.py) | Window and system tray (Qt / PySide6) |
| [`ui/theme.py`](chromecast_audio/ui/theme.py), [`ui/widgets.py`](chromecast_audio/ui/widgets.py) | Design tokens and custom animated controls |

### Command line

```powershell
"Chromecast Audio.exe" --list                    # speakers on the network
"Chromecast Audio.exe" --list-sources            # Windows output devices
"Chromecast Audio.exe" --speaker "Living Room" [--bitrate 192] [--delay 200] [--silence-pc] [--volume 40] [--screen [auto|720|1080]] [--screen-source display:primary] [--screen-fit fit] [--screen-margin 5] [--screen-fps 60] [--screen-bitrate 25] [--screen-codec vp8] [--no-adapt]
"Chromecast Audio.exe" --tray                    # start hidden in the tray
```

Settings and a log (`app.log`) live in `%APPDATA%\ChromecastAudio`. Original covers are kept there too, in `covers`: only the pictures, no titles, at most 100 MB, and those you no longer play are deleted.

## Design

The app and its website share one design system: graphite neutrals with a single *signal-mint* accent,
the [Geist](https://vercel.com/font) typeface (SIL OFL) and [Phosphor](https://phosphoricons.com) icons (MIT),
in dark and light themes. Tokens live in [`chromecast_audio/ui/theme.py`](chromecast_audio/ui/theme.py) and
[`docs/assets/site.css`](docs/assets/site.css).

## Build from source

Requires Python 3.10+ on Windows 10/11 (x64 or ARM64).

```powershell
git clone https://github.com/saivaibhavv/Chrome-Cast-For-Windows.git
cd Chrome-Cast-For-Windows
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements-dev.txt
python app.py                 # run
python -m pytest              # test
.\build.ps1 -Venv .venv       # build setup.exe, .msi and portable .exe for this PC's architecture
```

Installers need [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`.exe`) and the
[WiX Toolset v5](https://wixtoolset.org) (`dotnet tool install --global wix --version 5.0.2`, for the `.msi`).
Releases are built for both architectures by [`.github/workflows/release.yml`](.github/workflows/release.yml) when a `v*` tag is pushed.

## More from PiCode Development

Chromecast Audio is one of a growing set of free, privacy-respecting apps by PiCode Development.
See them all at **[saivaibhavv.github.io/picode-apps](https://saivaibhavv.github.io/picode-apps/)**. That includes
[UtiloKit](https://utilokit.com): 200+ free online tools that run entirely in your browser.

## Contributing

Bug reports, device test results and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).
Please report security issues privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 **PiCode Development** · created by **Vaibhav Dewangan**.

*Chromecast, Google Cast, Google Home and Google Nest are trademarks of Google LLC. This is an
independent open-source project, not affiliated with or endorsed by Google.*

<sub>Keywords: cast PC audio to Chromecast · stream Windows system audio to Google Home · Nest speaker as PC speaker · Chromecast audio from Windows 11 · send desktop sound to Google Cast · Spotify desktop to Chromecast · low latency Chromecast audio streaming · Windows on ARM Chromecast</sub>

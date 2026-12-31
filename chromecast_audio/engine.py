"""Ties capture -> Opus -> Cast Streaming -> speaker together.

All state changes happen on one control thread, fed by a queue, so the GUI,
pychromecast callbacks and the audio threads never race each other.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace

import numpy as np

from . import APP_NAME, pc_volume
from .capture import LoopbackCapture
from .caster import Discovery, MirrorSession
from .power import CastingPower
from .screen import (
    CODEC_PREFERENCE,
    SCREEN_FPS,
    SCREEN_MIN_DELAY_MS,
    ScreenMirror,
    ScreenOptions,
    auto_height,
    bitrate_for,
    canvas_size,
    fit_to_display,
    limit_bitrate,
)
from .settings import Settings
from .streaming import (
    PACE_HEADROOM,
    SAMPLE_RATE,
    Cancelled,
    CastStreamingSender,
    CastTransport,
    FrameClock,
    NoScreenError,
    OpusEncoder,
    StreamConfig,
    VideoConfig,
)

log = logging.getLogger(__name__)

BITRATES = {
    320000: "Opus 320 kbps - extreme",
    256000: "Opus 256 kbps - best",
    192000: "Opus 192 kbps - high",
    128000: "Opus 128 kbps - standard",
    64000: "Opus 64 kbps - weak Wi-Fi",
    32000: "Opus 32 kbps - very weak Wi-Fi",
}
DELAYS = {
    100: "0.1 s - lowest (good Wi-Fi)",
    200: "0.2 s - low",
    400: "0.4 s - most stable",
}

MAX_RETRIES = 8                 # ~30 s: another sender's claim on the speaker lasts ~15 s
NO_FEEDBACK_AFTER = 5.0         # seconds without any ACKed audio after (re)starting a stream
FEEDBACK_LOST_AFTER = 3.0       # seconds without ACKed audio once it was flowing
SOUND_STALLED_AFTER = 4.0       # seconds without ACKed audio while the picture still gets through
OFFLINE_GIVE_UP = 600.0         # keep trying to reach a speaker that dropped off the network for this long
RECONNECT_EVERY = 12.0          # ...with a fresh connection this often
SLEEP_GAP = 5.0                 # the control loop standing still for this long means the PC was asleep
CODEC_CRASH_WINDOW = 15.0       # a receiver closing this soon after an H.264 stream starts can't play it
CAPTURE_GIVE_UP = 20.0          # seconds without any usable audio device before giving up
APPLY_SETTLE = 0.4              # changes made this close together share one new stream
HEALTH_LOG_EVERY = 15.0
SEARCH_AGAIN_AFTER = (10.0, 20.0, 40.0, 60.0)   # no speaker found: look again on new sockets, less and less often
STABLE_AFTER = 30.0             # seconds of healthy streaming that reset the retry counter
DEVICE_CHECK_EVERY = 3.0
RESTORE_PC_SOUND_AFTER = 30.0   # no audio reaching the speaker for this long: unmute the PC


def allow_through_firewall() -> bool:
    """Ask Windows (UAC prompt) to allow this program through the firewall."""
    buf = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))  # real process image
    params = (f'advfirewall firewall add rule name="{APP_NAME}" dir=in action=allow '
              f'program="{buf.value}" enable=yes profile=any')
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "netsh", params, None, 0)
    return rc > 32


class Engine:
    def __init__(self, settings: Settings, on_update: Callable[..., None], remember: bool = True):
        self.settings = settings
        self.remember = remember       # save choices (the window does; one-off CLI runs don't)
        self.on_update = on_update
        self.state = "idle"            # idle | starting | casting
        self.speaker_name = ""

        self.discovery = Discovery(on_change=lambda: self._emit("speakers"),
                                   known_hosts=[settings["speaker_host"]])

        self._q: queue.Queue = queue.Queue()
        self._stop_requested = threading.Event()
        self._session: MirrorSession | None = None
        self._sender: CastStreamingSender | None = None
        self._video_sender: CastStreamingSender | None = None
        self._transport: CastTransport | None = None
        self._screen: ScreenMirror | None = None
        self._encoder: OpusEncoder | None = None
        self._clock: FrameClock | None = None
        self._capture: LoopbackCapture | None = None
        self._pcm: queue.Queue = queue.Queue(maxsize=500)
        # Recent output levels (one RMS value per ~10 ms chunk), read by the UI's level meter.
        self.levels: deque[float] = deque(maxlen=64)
        self._pump_thread: threading.Thread | None = None
        self._pump_stop = threading.Event()
        self._opts: dict = {}
        self._muted_device: str | None = None
        self._mute_claim = pc_volume.MuteClaim(settings.path)
        self._pending_volume: float | None = None
        self._power = CastingPower()
        self._searching = False          # discovery has been started
        self._searches = 0
        self._next_search = 0.0
        self._reset_session_vars()

        self._restore_pc_mute_after_crash()
        self._thread = threading.Thread(target=self._control_loop, name="engine", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ API
    def start_discovery(self) -> None:
        self.discovery.start()
        self._next_search = time.monotonic() + SEARCH_AGAIN_AFTER[0]
        self._searching = True

    def refresh_speakers(self) -> None:
        self._q.put(("refresh",))

    def speakers(self):
        return self.discovery.speakers()

    def start(self, speaker_uuid: str, source: str, bitrate: int, delay_ms: int, silence_pc: bool,
              screen: ScreenOptions | None = None) -> None:
        """``screen``: also show (part of) the display; None = sound only."""
        self._stop_requested.clear()
        self._q.put(("start", dict(uuid=speaker_uuid, source=source, bitrate=bitrate,
                                   delay_ms=delay_ms, silence_pc=silence_pc, screen=screen)))

    def stop(self) -> None:
        self._abandon_connecting()
        self._q.put(("stop",))

    def set_volume(self, level: float) -> None:
        self._pending_volume = level
        self._q.put(("volume",))

    def update(self, **changes) -> None:
        """Change settings while casting: ``source`` (audio device), ``bitrate``, ``delay_ms`` and
        ``screen`` (ScreenOptions or None). What can switch on the fly does; the rest takes a quick
        new stream. Before casting starts there is nothing to change (start() takes the values)."""
        self._q.put(("update", changes))

    def set_silence_pc(self, enabled: bool) -> None:
        self._q.put(("silence_pc", enabled))

    def stats(self) -> dict:
        s = self._sender
        if s is None:
            return {}
        stats = {"frames": s.frames_sent, "dropped": s.frames_dropped, "retransmits": s.retransmits,
                 "rtt_ms": s.rtt * 1000, "delay_ms": s.playout_delay_ms,
                 "feedback_age": s.seconds_since_feedback()}
        v = self._video_sender
        if v is not None:
            stats.update(video_frames=v.frames_sent, video_dropped=v.frames_dropped,
                         video_retransmits=v.retransmits, video_delay_ms=v.playout_delay_ms,
                         video_held=self._screen.frames_held if self._screen else 0,
                         backlog_ms=s.backlog() * 1000, video_backlog_ms=v.backlog() * 1000,
                         pace_mbit=v.transport.pace_bps / 1e6,
                         encode_ms=self._screen.encode_ms if self._screen else 0.0,
                         quality_level=self._screen.level if self._screen else 0)
        return stats

    def shutdown(self, timeout: float = 8.0) -> None:
        self._abandon_connecting()
        self._q.put(("quit",))
        self._thread.join(timeout)
        self.discovery.close()

    def restore_pc_sound(self) -> None:
        """Unmute this PC right now, from any thread: Windows is shutting down and won't wait for a clean stop."""
        self._unmute_pc()

    # ------------------------------------------------------------ helpers
    def _abandon_connecting(self) -> None:
        self._stop_requested.set()
        session = self._session
        if session is not None:
            session.cancel()

    def _emit(self, kind: str, **data) -> None:
        try:
            self.on_update(kind, **data)
        except Exception:
            log.exception("on_update failed")

    def _set_state(self, state: str, message: str) -> None:
        self.state = state
        log.info("[%s] %s", state, message)
        self._emit("state", state=state, message=message)

    def _status(self, message: str) -> None:
        log.info("status: %s", message)
        self._emit("status", message=message)

    def _reset_session_vars(self) -> None:
        self._stream_started = 0.0
        self._healthy_since = 0.0
        self._retries = 0
        self._retry_at = 0.0
        self._connection_lost = False
        self._offline_since = 0.0
        self._next_reconnect = 0.0
        self._capture_lost_at = 0.0
        self._last_device_check = 0.0
        self._hint_shown = False
        self._no_screen = False          # the device can't show a screen: only the sound is sent
        self._codec = ""                 # video codec in use
        self._our_app: str | None = None # receiver app session we started, kept across reconnects
        self._next_health_log = 0.0
        self._health = (0, 0, 0)
        self._last_audio_ok = 0.0
        self._shown = (0, False)         # picture quality level, and nothing to show, as last reported
        self._applying_from: dict | None = None   # the settings before a change that needs a new stream

    def _restore_pc_mute_after_crash(self) -> None:
        dev = self.settings["pc_muted_device"]
        # A copy that is still running (the window, while casting) keeps its mute.
        if dev is not None and not self._mute_claim.held():
            log.info("Restoring PC mute left over from last run: %r", dev)
            pc_volume.unmute(dev)
            self.settings.update(pc_muted_device=None)

    def _casting_message(self) -> str:
        if self._screen is not None:
            if self._screen.nothing_to_show:
                return (f"Casting sound to {self.speaker_name} · the window you chose is closed or hidden, "
                        "so the picture is black")
            lowered = " · quality lowered to stay smooth" if self._screen.level else ""
            return (f"Showing your screen and sound on {self.speaker_name} · "
                    f"{self._screen.width}×{self._screen.height}{lowered}")
        if self._no_screen:
            return f"Casting sound to {self.speaker_name} · it has no screen to show yours on"
        return (f"Casting to {self.speaker_name} · {self._opts['bitrate'] // 1000} kbps Opus · "
                f"{self._opts['delay_ms']} ms delay")

    # -------------------------------------------------------- control loop
    def _control_loop(self) -> None:
        last_tick = 0.0
        while True:
            waiting_since = time.monotonic()
            try:
                item = self._q.get(timeout=0.25)
            except queue.Empty:
                item = None
            try:
                if time.monotonic() - waiting_since > SLEEP_GAP:
                    self._after_sleep()
                if item is not None:
                    kind = item[0]
                    if kind == "quit":
                        if self.state != "idle":
                            self._teardown("Stopped")
                        return
                    if kind == "start":
                        self._do_start(item[1])
                    elif kind == "stop":
                        if self.state != "idle":
                            self._teardown("Stopped")
                    elif kind == "volume":
                        self._do_volume()
                    elif kind == "silence_pc":
                        self._do_silence_pc(item[1])
                    elif kind == "update":
                        self._do_update(item[1])
                    elif kind == "refresh":
                        self._search_again()
                    elif kind == "session":
                        self._on_session_event(item[1], item[2], item[3])
                now = time.monotonic()
                if now - last_tick >= 0.25:
                    last_tick = now
                    self._tick(now)
                    self._tick_search(now)
            except Exception:
                log.exception("Engine error")
                if self.state != "idle":
                    self._teardown("Stopped because of an unexpected error (see log)", error=True)

    def _search_again(self) -> None:
        self.discovery.refresh(new_sockets=self.state == "idle")
        self._next_search = time.monotonic() + SEARCH_AGAIN_AFTER[min(self._searches, len(SEARCH_AGAIN_AFTER) - 1)]

    def _tick_search(self, now: float) -> None:
        """At sign-in the app is often up before Wi-Fi is, and would listen on the wrong network for ever."""
        if not self._searching or self.state != "idle" or now < self._next_search:
            return
        if self.speakers():
            self._searches = 0
            self._next_search = now + SEARCH_AGAIN_AFTER[0]
            return
        self._searches += 1
        self._search_again()

    def _after_sleep(self) -> None:
        log.info("The PC was asleep")
        if self.state == "idle":
            if self._searching:
                self._search_again()
        elif self.state == "casting":
            # The connection is dead even if Windows hasn't noticed: start over, with a full set of tries.
            self._retries = 0
            self._retry_at = 0.0
            self._offline_since = 0.0
            self._last_audio_ok = time.monotonic()
            self._drop_session()
            self._go_offline()

    def _do_start(self, opts: dict) -> None:
        if self.state != "idle":
            return
        self._opts = opts
        self._reset_session_vars()
        speaker = self.discovery.find(uuid=opts["uuid"])
        if speaker is None:
            self._emit("error", message="That speaker isn't on the network right now. Try refresh.")
            return
        self.speaker_name = speaker.name
        self._set_state("starting", f"Connecting to {speaker.name}…")
        wanted_screen = opts.get("screen")
        try:
            if wanted_screen and not speaker.has_screen:
                self._send_sound_only()
            self._power.hold(screen=bool(self._opts.get("screen")))
            self._start_capture()
            self._open_session(speaker.uuid)
            self._negotiate()
            if self._stop_requested.is_set():
                return self._teardown("Stopped")

            if self.remember:
                self.settings.update(speaker_uuid=speaker.uuid, speaker_name=speaker.name,
                                     speaker_host=speaker.host, source=opts["source"],
                                     bitrate=opts["bitrate"], delay_ms=opts["delay_ms"],
                                     silence_pc=opts["silence_pc"], mirror_screen=bool(wanted_screen))
                screen = wanted_screen
                if screen:
                    self.settings.update(
                        screen_height=screen.height, screen_fit=screen.fit, screen_margin=screen.margin,
                        screen_adapt=screen.adapt, screen_fps=screen.fps, screen_bitrate=screen.bitrate,
                        screen_codec=screen.codec, screen_ignore_limits=screen.ignore_limits,
                        # a window is gone next time: only displays are remembered
                        **({} if screen.source.startswith("window:") else {"screen_source": screen.source}))
            self.discovery.add_known_host(speaker.host)
            if self._session.volume is not None:
                self._emit("volume", level=self._session.volume)
            self._set_state("casting", f"Starting stream on {speaker.name}…")
        except Cancelled:
            self._teardown("Stopped")
        except Exception as e:
            log.exception("Start failed")
            self._teardown(f"Couldn't start: {e}", error=True)

    def _send_sound_only(self) -> None:
        log.info("%s can't show a screen: casting the sound only", self.speaker_name)
        self._no_screen = True
        self._opts = {**self._opts, "screen": None}

    def _drop_session(self) -> None:
        old, self._session = self._session, None
        if old is not None:
            self._our_app = old.session_id or self._our_app
            threading.Thread(target=old.stop, kwargs={"quit_app": False}, daemon=True).start()

    def _open_session(self, uuid: str, timeout: float = 15) -> None:
        """Connect to the speaker, replacing the session we had (if any)."""
        self._drop_session()
        cast = self.discovery.connect(uuid, timeout, self._stop_requested.is_set)
        sess = MirrorSession(cast, on_event=lambda *a, **k: None)
        sess.on_event = lambda kind, **data: self._q.put(("session", sess, kind, data))
        self._session = sess
        if self._stop_requested.is_set():
            raise Cancelled

    def _negotiate(self) -> None:
        """Start a new stream; a device that turns out to have no screen gets the sound alone."""
        try:
            self._negotiate_stream()
        except NoScreenError:
            self._send_sound_only()
            self._negotiate_stream()

    def _negotiate_stream(self) -> None:
        """(Re)launch the receiver app, send an OFFER and start a new RTP stream."""
        sess = self._session
        cfg = StreamConfig(bitrate=self._opts["bitrate"], target_delay_ms=self._opts["delay_ms"])
        screen: ScreenOptions | None = self._opts.get("screen")
        if screen:
            width, height = canvas_size(screen.height or auto_height())
            fps = screen.fps or SCREEN_FPS
            cfg.video = VideoConfig(width, height, fps=fps,
                                    bitrate=screen.bitrate * 1_000_000 or bitrate_for(width, height, fps),
                                    codecs=CODEC_PREFERENCE.get(screen.codec, CODEC_PREFERENCE["auto"]))
            cfg.target_delay_ms = max(cfg.target_delay_ms, SCREEN_MIN_DELAY_MS)
        self._close_streams()      # frees our fixed local port for the new stream
        self._power.hold(screen=bool(screen))
        got = sess.start_stream(cfg)
        self._codec = got.video_codec or ""
        self._transport = CastTransport()
        self._sender = CastStreamingSender(sess.host, got.port, cfg, got.audio_ssrc, transport=self._transport)
        if cfg.video and got.video_codec:
            self._video_sender = CastStreamingSender(sess.host, got.port, cfg, got.video_ssrc,
                                                     transport=self._transport, video=cfg.video)
            # Adapt to the device: never send more than it says it shows or accepts (unless told to).
            width, height, fps = cfg.video.width, cfg.video.height, cfg.video.fps
            bitrate = screen.bitrate * 1_000_000
            if not screen.ignore_limits:
                width, height, fps = fit_to_display(width, height, fps, got.answer)
            if not bitrate:
                bitrate = bitrate_for(width, height, fps)
            if not screen.ignore_limits:
                bitrate = limit_bitrate(bitrate, got.answer)
            self._transport.allow_bitrate(bitrate * PACE_HEADROOM)
            self._screen = ScreenMirror(self._video_sender, got.video_codec, width, height, fps, bitrate,
                                        screen, audio=self._sender)
            self._screen.start()
            log.info("Showing the screen as %s %dx%d at %d fps (%s)", got.video_codec, width, height, fps,
                     screen.source)
        log.info("Negotiated stream %s:%d -> %s:%d (receiver ssrc %d)", "0.0.0.0",
                 self._sender.sock.getsockname()[1], sess.host, got.port, got.audio_ssrc)
        self._encoder = OpusEncoder(cfg.bitrate, self._capture.rate if self._capture else SAMPLE_RATE)
        self._stream_started = time.monotonic()
        self._healthy_since = 0.0
        self._next_health_log = self._stream_started + HEALTH_LOG_EVERY
        self._health = (0, 0, 0)

    def _close_streams(self) -> None:
        screen, self._screen = self._screen, None
        if screen is not None:
            screen.stop()
        for sender in (self._video_sender, self._sender):
            if sender is not None:
                sender.close()
        self._video_sender = self._sender = None
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()

    def _start_capture(self) -> None:
        capture = LoopbackCapture(self._on_pcm, self._opts.get("source", ""))
        capture.start()
        self._capture = capture
        if self._clock is None:
            self._clock = FrameClock()
        if self._pump_thread is None:
            self._pump_stop.clear()
            self._pump_thread = threading.Thread(target=self._pump, name="pump", daemon=True)
            self._pump_thread.start()

    def _on_pcm(self, pcm: bytes, captured_at: float) -> None:  # capture thread
        try:
            self._pcm.put_nowait((pcm, captured_at))
        except queue.Full:
            pass

    def _measure_level(self, pcm: bytes) -> None:
        """RMS level (0..1, linear) of one captured chunk: what the speaker is actually playing."""
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size:
            rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32)))) / 32768.0
            self.levels.append(rms)

    def _pump(self) -> None:
        while not self._pump_stop.is_set():
            try:
                pcm, captured_at = self._pcm.get(timeout=0.5)
            except queue.Empty:
                continue
            sender, encoder, clock, capture = self._sender, self._encoder, self._clock, self._capture
            if sender is None or encoder is None or clock is None or capture is None:
                continue
            self._measure_level(pcm)
            try:
                clock.on_capture(len(pcm) / 4 / capture.rate, captured_at)
                for packet in encoder.encode(pcm):
                    rtp_ts, ref_time = clock.next_frame()
                    sender.send_frame(packet, rtp_ts, ref_time)
            except Exception:
                log.exception("Encoding/sending failed")

    def _schedule_retry(self, why: str) -> None:
        if self._retry_at or self._connection_lost:
            return
        self._retries += 1
        if self._retries > MAX_RETRIES:
            self._teardown(f"Lost the connection to {self.speaker_name} ({why}).", error=True)
            return
        delay = min(1.0 * self._retries, 5.0)
        log.info("Reconnect %d in %.0fs (%s)", self._retries, delay, why)
        self._status(f"{why} - reconnecting…")
        self._retry_at = time.monotonic() + delay

    def _go_offline(self) -> None:
        """The control connection is down: nothing can be negotiated until it is back, so wait for that
        rather than use up the retries."""
        now = time.monotonic()
        if not self._connection_lost:
            self._connection_lost = True
            self._status(f"Lost connection to {self.speaker_name} - reconnecting…")
        if not self._offline_since:
            self._offline_since = now
            self._next_reconnect = now + (0.0 if self._session is None else 2.0)
        self._retry_at = 0.0
        self._healthy_since = 0.0

    def _back_online(self) -> None:
        if not self._connection_lost:
            return
        log.info("Connection restored")
        other = self._session.in_use_by_other(self._session.session_id or self._our_app)
        if other:                        # started while we were away (e.g. the PC was asleep): leave it alone
            self._teardown(f"{other} is now using {self.speaker_name}.", quit_app=False)
            return
        self._connection_lost = False
        self._offline_since = 0.0
        self._retries = 0
        if self._sender is None or self._sender.seconds_since_progress() > 1.0:
            self._retry_at = time.monotonic()           # the stream died with the connection

    def _tick_offline(self, now: float) -> None:
        if now - self._offline_since > OFFLINE_GIVE_UP:
            self._teardown(f"Lost the connection to {self.speaker_name}.", error=True)
        elif self._session is not None and self._session.connected and not self._session.connection_ended \
                and now >= self._next_reconnect:
            self._back_online()
        elif now >= self._next_reconnect:
            # pychromecast retries by itself, but waits longer each time (up to 5 minutes) and can
            # hold on to an address the speaker no longer has.
            try:
                self._open_session(self._opts["uuid"], timeout=6)
            except Cancelled:
                self._teardown("Stopped")
                return
            except Exception as e:
                log.info("%s is still unreachable: %s", self.speaker_name, e)
                self._next_reconnect = time.monotonic() + RECONNECT_EVERY
            else:
                self._back_online()

    def _renegotiate(self) -> None:
        try:
            self._negotiate()
            self._applying_from = None
        except Cancelled:
            self._teardown("Stopped")
        except Exception as e:
            log.warning("Renegotiation failed: %s", e)
            if self._session is None or not self._session.connected:
                self._go_offline()
            elif self._applying_from is not None:
                # The device refused the new settings: say so and go back to the old ones.
                self._opts, self._applying_from = self._applying_from, None
                self._status(f"Couldn't apply the new settings: {e}")
                self._retry_at = time.monotonic()
            else:
                self._schedule_retry("Speaker didn't respond")

    def _tick(self, now: float) -> None:
        if self.state != "casting":
            return
        if self._screen is not None:
            shown = (self._screen.level, self._screen.nothing_to_show)
            if shown != self._shown:
                self._shown = shown
                self._status(self._casting_message())
        if self._muted_device is not None and now - self._last_audio_ok > RESTORE_PC_SOUND_AFTER:
            # Don't leave the PC silent while the speaker is gone; muted again once it is back.
            log.info("No audio reaching %s: restoring PC sound", self.speaker_name)
            self._healthy_since = 0.0
            self._unmute_pc()
        if self._connection_lost:
            self._tick_offline(now)
            return
        if self._session is None:
            return
        if self._retry_at:
            if now >= self._retry_at:
                self._retry_at = 0.0
                self._renegotiate()
            return
        # Checked after the retry: a failed renegotiation leaves no sender until the next one.
        if self._sender is None:
            return
        self._check_stream(now)
        if self.state == "casting" and now - self._last_device_check >= DEVICE_CHECK_EVERY:
            self._last_device_check = now
            self._check_capture_device()

    def _check_stream(self, now: float) -> None:
        sound = self._sender.seconds_since_progress()
        age = sound
        if self._video_sender is not None:
            age = min(age, self._video_sender.seconds_since_progress())   # picture alone keeps it alive
        if age == float("inf"):
            if now - self._stream_started > NO_FEEDBACK_AFTER:
                if self._sender.seconds_since_feedback() == float("inf") and not self._hint_shown:
                    # Not a single RTCP packet came back: most likely blocked by a firewall.
                    self._hint_shown = True
                    self._emit("firewall", show=True)
                self._schedule_retry(f"Waiting for {self.speaker_name} to accept the stream")
        elif age > FEEDBACK_LOST_AFTER:
            # The speaker stopped acknowledging our audio. If our receiver app is no longer the one
            # running, another sender (another PC, or Chrome) took over: step back instead of fighting
            # over the speaker. If it is, the network failed us, however often that happens.
            self._healthy_since = 0.0
            if self._session.connected and not self._session.still_ours and self._session.app_running:
                self._teardown(f"Another device started casting to {self.speaker_name}.", quit_app=False)
                return
            self._schedule_retry(f"{self.speaker_name} stopped responding")
        elif (self._video_sender is not None and now - self._stream_started > NO_FEEDBACK_AFTER
              and sound > SOUND_STALLED_AFTER and self._capture is not None):
            self._healthy_since = 0.0
            self._schedule_retry("The sound got stuck")
        elif age < 1.0:
            self._last_audio_ok = now
            if not self._healthy_since:
                self._healthy_since = now
                if self._hint_shown:
                    self._hint_shown = False
                    self._emit("firewall", show=False)
                if self._opts.get("silence_pc"):
                    self._mute_pc()
                self._status(self._casting_message())
            elif now - self._healthy_since > STABLE_AFTER:
                self._retries = 0
        if now >= self._next_health_log:
            self._next_health_log = now + HEALTH_LOG_EVERY
            self._log_health()

    def _log_health(self) -> None:
        """One line in the log whenever the last few seconds were not perfect."""
        st = self.stats()
        lost = st.get("dropped", 0) + st.get("video_dropped", 0) + st.get("video_held", 0)
        resent = st.get("retransmits", 0) + st.get("video_retransmits", 0)
        last_lost, last_resent, _ = self._health
        self._health = (lost, resent, 0)
        if lost - last_lost < 3 and resent - last_resent < 50:
            return
        log.info("Stream health: %s", " ".join(f"{k}={v:.1f}" if isinstance(v, float) else f"{k}={v}"
                                               for k, v in st.items()))

    def _check_capture_device(self) -> None:
        cap = self._capture
        if cap is None:
            self._restart_capture("trying the audio device again")
            return
        reason = None
        if not cap.is_alive():
            reason = "audio device stopped"
        elif not self._opts.get("source"):
            current = pc_volume.default_output_name()
            if current and current != cap.device_name:
                reason = f"default output changed to {current}"
        if reason:
            self._restart_capture(reason)

    # Settings that need a new stream (a new OFFER); everything else about the screen switches live.
    _STREAM_SCREEN_FIELDS = ("height", "fps", "bitrate", "codec", "ignore_limits")

    def _do_update(self, changes: dict) -> None:
        if self.state != "casting" or self._session is None:
            return
        if self._no_screen:
            changes = {**changes, "screen": None}
        old = dict(self._opts)
        new = {**old, **changes}
        old_screen, new_screen = old.get("screen"), new.get("screen")
        new_stream = (new["delay_ms"] != old["delay_ms"]
                      or (old_screen is None) != (new_screen is None)
                      or (new_screen is not None and old_screen is not None and any(
                          getattr(new_screen, f) != getattr(old_screen, f) for f in self._STREAM_SCREEN_FIELDS)))
        if new == old:
            return
        self._opts = new
        if new["source"] != old["source"]:
            self._restart_capture("audio device changed")
        if new["bitrate"] != old["bitrate"] and self._encoder is not None:
            log.info("Audio bitrate now %d", new["bitrate"])        # Opus carries it: no new stream needed
            self._encoder = OpusEncoder(new["bitrate"], self._encoder.input_rate)
            if not new_stream:
                self._status(self._casting_message())
        if self.state != "casting":
            return
        if new_stream:
            log.info("Applying new settings with a new stream")
            self._status("Applying the new settings…")
            if self._applying_from is None:             # several changes in a row: go back to what worked
                self._applying_from = old
            self._retry_at = time.monotonic() + APPLY_SETTLE
        elif self._screen is not None and new_screen is not None and new_screen != old_screen:
            log.info("Switching the screen on the fly: %s", new_screen)
            self._screen.apply(new_screen)
            self._status(self._casting_message())

    def _restart_capture(self, reason: str) -> None:
        log.info("Restarting capture: %s", reason)
        self._unmute_pc()
        cap, self._capture = self._capture, None
        if cap is not None:
            cap.stop()
        try:
            self._start_capture()
        except Exception as e:
            # Unplugging or switching devices leaves a moment without one: try again shortly.
            now = time.monotonic()
            self._capture_lost_at = self._capture_lost_at or now
            if now - self._capture_lost_at > CAPTURE_GIVE_UP:
                self._teardown(f"Lost the audio device: {e}", error=True)
            else:
                log.info("No audio device yet: %s", e)
            return
        self._capture_lost_at = 0.0
        if self._encoder is None or self._capture.rate != self._encoder.input_rate:
            self._encoder = OpusEncoder(self._opts["bitrate"], self._capture.rate)
        if self._healthy_since and self._opts.get("silence_pc"):
            self._mute_pc()

    def _on_session_event(self, sess: MirrorSession, kind: str, data: dict) -> None:
        if sess is not self._session or self.state == "idle":
            return
        if kind == "volume":
            if data.get("level") is not None:
                self._emit("volume", level=data["level"])
        elif kind == "app_closed":
            app = data.get("app")
            if app and app.lower() != "backdrop":
                self._teardown(f"{app} took over {self.speaker_name}.", quit_app=False)
            elif self._receiver_failed():
                self._schedule_retry(f"{self.speaker_name} closed the stream")
            else:
                self._teardown(f"Casting was stopped on {self.speaker_name}.", quit_app=False)
        elif kind == "taken_over":
            self._teardown(f"Another device started casting to {self.speaker_name}.", quit_app=False)
        elif kind == "connection":
            status = data.get("status")
            log.info("Speaker connection: %s", status)
            if status in ("LOST", "DISCONNECTED", "FAILED"):
                self._go_offline()
            elif status == "CONNECTED":
                self._back_online()

    def _receiver_failed(self) -> bool:
        """The receiver app closed. Because it lost us (it gives up on a silent sender), or because
        someone pressed stop on the device? If the stream was running fine, it was a person."""
        if self._connection_lost or self._retry_at or self._sender is None:
            return True
        if self._codec == "h264" and time.monotonic() - self._stream_started < CODEC_CRASH_WINDOW:
            log.info("The receiver closed right after an H.264 stream started: using VP8")
            self._opts = {**self._opts, "screen": replace(self._opts["screen"], codec="vp8")}
            return True
        ages = [s.seconds_since_progress() for s in (self._sender, self._video_sender) if s is not None]
        return min(ages) > 1.5

    def _do_volume(self) -> None:
        level, self._pending_volume = self._pending_volume, None
        if level is None or self._session is None:
            return
        try:
            self._session.set_volume(level)
        except Exception as e:
            log.warning("set_volume failed: %s", e)

    def _do_silence_pc(self, enabled: bool) -> None:
        self._opts["silence_pc"] = enabled
        if self.remember:
            self.settings.update(silence_pc=enabled)
        if self.state != "casting":
            return
        if enabled and self._healthy_since:
            self._mute_pc()
        elif not enabled:
            self._unmute_pc()

    def _mute_pc(self) -> None:
        if self._muted_device is not None or self._capture is None:
            return
        name = self._capture.device_name
        if pc_volume.mute(name):
            self._muted_device = name
            self._mute_claim.hold()
            self.settings.update(pc_muted_device=name)

    def _unmute_pc(self) -> None:
        if self._muted_device is None:
            return
        pc_volume.unmute(self._muted_device)
        self._muted_device = None
        self.settings.update(pc_muted_device=None)
        self._mute_claim.release()

    def _teardown(self, message: str, error: bool = False, quit_app: bool = True) -> None:
        self._unmute_pc()
        if self._capture is not None:
            self._capture.stop()
            self._capture = None
        if self._pump_thread is not None:
            self._pump_stop.set()
            self._pump_thread.join(2)
            self._pump_thread = None
        sender = self._sender
        if sender is not None:
            log.info("Stream stats: sent=%d dropped=%d retransmits=%d rtt=%.1fms",
                     sender.frames_sent, sender.frames_dropped, sender.retransmits, sender.rtt * 1000)
        video = self._video_sender
        if video is not None:
            log.info("Video stats: sent=%d dropped=%d retransmits=%d",
                     video.frames_sent, video.frames_dropped, video.retransmits)
        self._close_streams()
        sess, self._session = self._session, None
        if sess is not None:
            sess.stop(quit_app=quit_app)
        self._encoder = None
        self._clock = None
        self._power.release()
        self.levels.clear()
        while not self._pcm.empty():
            try:
                self._pcm.get_nowait()
            except queue.Empty:
                break
        self._reset_session_vars()
        self._emit("firewall", show=False)
        if error:
            self._emit("error", message=message)
        self._set_state("idle", message)

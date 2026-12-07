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

import numpy as np

from . import APP_NAME, pc_volume
from .capture import LoopbackCapture
from .caster import Discovery, MirrorSession
from .settings import Settings
from .streaming import CastStreamingSender, FrameClock, OpusEncoder, StreamConfig

log = logging.getLogger(__name__)

BITRATES = {
    256000: "Opus 256 kbps - best",
    192000: "Opus 192 kbps - high",
    128000: "Opus 128 kbps - standard",
    64000: "Opus 64 kbps - weak Wi-Fi",
}
DELAYS = {
    100: "0.1 s - lowest (good Wi-Fi)",
    200: "0.2 s - low",
    400: "0.4 s - most stable",
}

MAX_RETRIES = 8                 # ~30 s: another sender's claim on the speaker lasts ~15 s
NO_FEEDBACK_AFTER = 5.0         # seconds without any ACKed audio after (re)starting a stream
FEEDBACK_LOST_AFTER = 3.0       # seconds without ACKed audio once it was flowing
TAKEOVER_WINDOW = 20.0          # a second silent spell this soon after reconnecting = someone else took over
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
        self._reset_session_vars()

        self._restore_pc_mute_after_crash()
        self._thread = threading.Thread(target=self._control_loop, name="engine", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ API
    def start_discovery(self) -> None:
        self.discovery.start()

    def refresh_speakers(self) -> None:
        threading.Thread(target=self.discovery.refresh, daemon=True).start()

    def speakers(self):
        return self.discovery.speakers()

    def start(self, speaker_uuid: str, source: str, bitrate: int, delay_ms: int, silence_pc: bool) -> None:
        self._stop_requested.clear()
        self._q.put(("start", dict(uuid=speaker_uuid, source=source, bitrate=bitrate,
                                   delay_ms=delay_ms, silence_pc=silence_pc)))

    def stop(self) -> None:
        self._stop_requested.set()
        self._q.put(("stop",))

    def set_volume(self, level: float) -> None:
        self._pending_volume = level
        self._q.put(("volume",))

    def set_silence_pc(self, enabled: bool) -> None:
        self._q.put(("silence_pc", enabled))

    def stats(self) -> dict:
        s = self._sender
        if s is None:
            return {}
        return {"frames": s.frames_sent, "dropped": s.frames_dropped, "retransmits": s.retransmits,
                "rtt_ms": s.rtt * 1000, "delay_ms": s.playout_delay_ms,
                "feedback_age": s.seconds_since_feedback()}

    def shutdown(self, timeout: float = 8.0) -> None:
        self._stop_requested.set()
        self._q.put(("quit",))
        self._thread.join(timeout)
        self.discovery.close()

    # ------------------------------------------------------------ helpers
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
        self._last_device_check = 0.0
        self._hint_shown = False
        self._last_feedback_loss = 0.0
        self._last_audio_ok = 0.0

    def _restore_pc_mute_after_crash(self) -> None:
        dev = self.settings["pc_muted_device"]
        # A copy that is still running (the window, while casting) keeps its mute.
        if dev is not None and not self._mute_claim.held():
            log.info("Restoring PC mute left over from last run: %r", dev)
            pc_volume.unmute(dev)
            self.settings.update(pc_muted_device=None)

    def _casting_message(self) -> str:
        return (f"Casting to {self.speaker_name} · {self._opts['bitrate'] // 1000} kbps Opus · "
                f"{self._opts['delay_ms']} ms delay")

    # -------------------------------------------------------- control loop
    def _control_loop(self) -> None:
        last_tick = 0.0
        while True:
            try:
                item = self._q.get(timeout=0.25)
            except queue.Empty:
                item = None
            try:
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
                    elif kind == "session":
                        self._on_session_event(item[1], item[2], item[3])
                now = time.monotonic()
                if now - last_tick >= 0.25:
                    last_tick = now
                    self._tick(now)
            except Exception:
                log.exception("Engine error")
                if self.state != "idle":
                    self._teardown("Stopped because of an unexpected error (see log)", error=True)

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
        try:
            self._start_capture()
            cast = self.discovery.connect(speaker.uuid)
            if self._stop_requested.is_set():
                cast.disconnect(timeout=2)
                return self._teardown("Stopped")
            sess = MirrorSession(cast, on_event=None)
            sess.on_event = lambda kind, **data: self._q.put(("session", sess, kind, data))
            self._session = sess
            self._negotiate()
            if self._stop_requested.is_set():
                return self._teardown("Stopped")

            if self.remember:
                self.settings.update(speaker_uuid=speaker.uuid, speaker_name=speaker.name,
                                     speaker_host=speaker.host, source=opts["source"],
                                     bitrate=opts["bitrate"], delay_ms=opts["delay_ms"],
                                     silence_pc=opts["silence_pc"])
            self.discovery.add_known_host(speaker.host)
            if sess.volume is not None:
                self._emit("volume", level=sess.volume)
            self._set_state("casting", f"Starting stream on {speaker.name}…")
        except Exception as e:
            log.exception("Start failed")
            self._teardown(f"Couldn't start: {e}", error=True)

    def _negotiate(self) -> None:
        """(Re)launch the receiver app, send an OFFER and start a new RTP stream."""
        sess = self._session
        cfg = StreamConfig(bitrate=self._opts["bitrate"], target_delay_ms=self._opts["delay_ms"])
        old, self._sender = self._sender, None
        if old is not None:
            old.close()      # frees our fixed local port for the new stream
        port, receiver_ssrc = sess.start_stream(cfg)
        self._sender = CastStreamingSender(sess.host, port, cfg, receiver_ssrc)
        log.info("Negotiated stream %s:%d -> %s:%d (receiver ssrc %d)", "0.0.0.0",
                 self._sender.sock.getsockname()[1], sess.host, port, receiver_ssrc)
        self._encoder = OpusEncoder(cfg.bitrate, self._capture.rate)
        self._stream_started = time.monotonic()
        self._healthy_since = 0.0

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
        if self._retry_at:
            return
        self._retries += 1
        if self._retries > MAX_RETRIES:
            self._teardown(f"Lost the connection to {self.speaker_name} ({why}).", error=True)
            return
        delay = min(1.0 * self._retries, 5.0)
        log.info("Reconnect %d in %.0fs (%s)", self._retries, delay, why)
        self._status(f"{why} - reconnecting…")
        self._retry_at = time.monotonic() + delay

    def _tick(self, now: float) -> None:
        if self.state != "casting" or self._session is None:
            return
        if self._muted_device is not None and now - self._last_audio_ok > RESTORE_PC_SOUND_AFTER:
            # Don't leave the PC silent while the speaker is gone; muted again once it is back.
            log.info("No audio reaching %s: restoring PC sound", self.speaker_name)
            self._healthy_since = 0.0
            self._unmute_pc()
        if self._retry_at:
            if now >= self._retry_at:
                self._retry_at = 0.0
                try:
                    self._negotiate()
                except Exception as e:
                    log.warning("Renegotiation failed: %s", e)
                    self._schedule_retry("Speaker didn't respond")
            return
        # Checked after the retry: a failed renegotiation leaves no sender until the next one.
        if self._sender is None:
            return

        age = self._sender.seconds_since_progress()
        if age == float("inf"):
            if now - self._stream_started > NO_FEEDBACK_AFTER:
                if self._sender.seconds_since_feedback() == float("inf") and not self._hint_shown:
                    # Not a single RTCP packet came back: most likely blocked by a firewall.
                    self._hint_shown = True
                    self._emit("firewall", show=True)
                self._schedule_retry(f"Waiting for {self.speaker_name} to accept the stream")
        elif age > FEEDBACK_LOST_AFTER and not self._connection_lost:
            # The speaker stopped acknowledging our audio while its control channel is
            # fine: a network blip, or another sender (another PC, or Chrome) sent it a
            # new stream. If it happens again right after we reconnected, step back
            # instead of fighting over the speaker.
            self._healthy_since = 0.0
            if self._last_feedback_loss and now - self._last_feedback_loss < TAKEOVER_WINDOW:
                self._teardown(f"Another device started casting to {self.speaker_name}.", quit_app=False)
                return
            self._last_feedback_loss = now
            self._schedule_retry(f"{self.speaker_name} stopped responding")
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

        if now - self._last_device_check >= DEVICE_CHECK_EVERY:
            self._last_device_check = now
            self._check_capture_device()

    def _check_capture_device(self) -> None:
        cap = self._capture
        if cap is None:
            return
        reason = None
        if not cap.is_alive():
            reason = "audio device stopped"
        elif not self._opts.get("source"):
            current = pc_volume.default_output_name()
            if current and current != cap.device_name:
                reason = f"default output changed to {current}"
        if not reason:
            return
        log.info("Restarting capture: %s", reason)
        old_rate = cap.rate
        self._unmute_pc()
        cap.stop()
        self._capture = None
        try:
            self._start_capture()
        except Exception as e:
            self._teardown(f"Lost the audio device: {e}", error=True)
            return
        if self._capture.rate != old_rate:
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
            msg = (f"{app} took over {self.speaker_name}."
                   if app and app.lower() not in ("backdrop", "") else
                   f"Casting was stopped on {self.speaker_name}.")
            self._teardown(msg, quit_app=False)
        elif kind == "taken_over":
            self._teardown(f"Another device started casting to {self.speaker_name}.", quit_app=False)
        elif kind == "connection":
            status = data.get("status")
            log.info("Speaker connection: %s", status)
            if status in ("LOST", "DISCONNECTED", "FAILED"):
                self._connection_lost = True
                self._status(f"Lost connection to {self.speaker_name} - reconnecting…")
            elif status == "CONNECTED" and self._connection_lost:
                self._connection_lost = False
                self._schedule_retry("Connection restored")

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
        sender, self._sender = self._sender, None
        if sender is not None:
            log.info("Stream stats: sent=%d dropped=%d retransmits=%d rtt=%.1fms",
                     sender.frames_sent, sender.frames_dropped, sender.retransmits, sender.rtt * 1000)
            sender.close()
        sess, self._session = self._session, None
        if sess is not None:
            sess.stop(quit_app=quit_app)
        self._encoder = None
        self._clock = None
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

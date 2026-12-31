"""Find Google Cast speakers and run a mirroring session on one."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pychromecast
import zeroconf
from pychromecast.controllers.receiver import CastStatusListener
from pychromecast.discovery import CastBrowser, SimpleCastListener
from pychromecast.socket_client import ConnectionStatusListener

from .streaming import MIRRORING_APP_IDS, Cancelled, MirroringController, Negotiated, NoScreenError, StreamConfig

log = logging.getLogger(__name__)

SETTLE_AFTER_QUIT = 0.5          # TVs answer SYSTEM_ERROR to a launch that comes right after a quit


@dataclass(frozen=True)
class Speaker:
    uuid: str
    name: str
    model: str
    host: str
    port: int
    is_group: bool
    has_screen: bool = True      # False: a speaker (or a group), so only the sound can be sent

    @property
    def label(self) -> str:
        return f"{self.name}  (speaker group)" if self.is_group else self.name


class Discovery:
    """Keeps a live list of Cast devices on the network (mDNS + remembered IPs)."""

    def __init__(self, on_change: Callable[[], None] | None = None, known_hosts: list[str] | None = None):
        self.on_change = on_change
        self.known_hosts = [h for h in (known_hosts or []) if h]
        self.zc: zeroconf.Zeroconf | None = None
        self._browser: CastBrowser | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.zc is None:
                self.zc = zeroconf.Zeroconf()
            self._start_browser()

    def _start_browser(self) -> None:
        def changed(*_args):
            if self.on_change:
                try:
                    self.on_change()
                except Exception:
                    log.exception("on_change failed")

        listener = SimpleCastListener(add_callback=changed, remove_callback=changed, update_callback=changed)
        self._browser = CastBrowser(listener, self.zc, self.known_hosts)
        self._browser.start_discovery()

    def refresh(self, new_sockets: bool = False) -> None:
        """Restart discovery. ``new_sockets`` also starts listening on network connections that came up
        since (Wi-Fi after sign-in or sleep); not while casting, the connection to the speaker uses them."""
        with self._lock:
            if self._browser:
                try:
                    self._browser.stop_discovery()
                except Exception:
                    pass
                self._browser = None
            if new_sockets and self.zc is not None:
                try:
                    self.zc.close()
                except Exception:
                    pass
                self.zc = None
            if self.zc is None:
                self.zc = zeroconf.Zeroconf()
            self._start_browser()
        if self.on_change:
            self.on_change()

    def add_known_host(self, host: str) -> None:
        if host and host not in self.known_hosts:
            self.known_hosts.append(host)
            if self._browser:
                self._browser.host_browser.add_hosts([host])

    def _cast_infos(self) -> dict:
        browser = self._browser
        if not browser:
            return {}
        for _ in range(3):
            try:
                return dict(browser.devices)
            except RuntimeError:  # dict changed size during copy
                continue
        return {}

    def speakers(self) -> list[Speaker]:
        result = []
        for uuid, ci in self._cast_infos().items():
            is_group = ci.cast_type == "group" or (ci.model_name or "") == "Google Cast Group"
            result.append(Speaker(str(uuid), ci.friendly_name or ci.host, ci.model_name or "",
                                  ci.host, ci.port, is_group, ci.cast_type not in ("audio", "group")))
        result.sort(key=lambda s: (s.is_group, s.name.lower()))
        return result

    def find(self, uuid: str | None = None, name: str | None = None) -> Speaker | None:
        speakers = self.speakers()
        for s in speakers:
            if uuid and s.uuid == uuid:
                return s
        if name:
            lowered = name.lower()
            for s in speakers:
                if s.name.lower() == lowered:
                    return s
            for s in speakers:
                if lowered in s.name.lower():
                    return s
        return None

    def connect(self, uuid: str, timeout: float = 15,
                cancelled: Callable[[], bool] = lambda: False) -> pychromecast.Chromecast:
        cast_info = self._cast_infos().get(UUID(uuid))
        if cast_info is None:
            raise LookupError("Speaker is no longer on the network")
        cast = pychromecast.get_chromecast_from_cast_info(cast_info, self.zc, retry_wait=3)
        deadline = time.monotonic() + timeout
        while cast.status is None and time.monotonic() < deadline and not cancelled():
            try:
                cast.wait(timeout=0.2)
            except pychromecast.error.RequestTimeout:
                pass                                 # not yet: check whether we are still wanted
        # Not cast.disconnect(): it also waits for the connection's thread, which raises an error of its own if that
        # is still busy, or was never started.
        if cancelled():
            cast.socket_client.disconnect()
            raise Cancelled
        if cast.status is None or not cast.socket_client.is_connected:
            cast.socket_client.disconnect()
            raise TimeoutError(f"Could not connect to {cast_info.friendly_name}")
        return cast

    def close(self) -> None:
        with self._lock:
            if self._browser:
                try:
                    self._browser.stop_discovery()
                except Exception:
                    pass
                self._browser = None
            if self.zc:
                try:
                    self.zc.close()
                except Exception:
                    pass
                self.zc = None


class MirrorSession(CastStatusListener, ConnectionStatusListener):
    """Control connection to a speaker running Chrome's audio-mirroring receiver.

    Callbacks arrive on pychromecast's socket thread; ``on_event`` must not
    block or call back into pychromecast synchronously.
    """

    def __init__(self, cast: pychromecast.Chromecast, on_event: Callable[..., None]):
        self.cast = cast
        self.on_event = on_event
        self.active = False
        self.session_id: str | None = None   # receiver app session we launched
        self._relaunching = False
        self._cancelled = threading.Event()
        self.controller = MirroringController()
        self.controller.cancelled = self._cancelled.is_set
        cast.register_handler(self.controller)
        cast.register_status_listener(self)
        cast.register_connection_listener(self)

    @property
    def name(self) -> str:
        return self.cast.cast_info.friendly_name or "speaker"

    @property
    def host(self) -> str:
        # The live connection knows best: the address may have changed since the device was found.
        host = getattr(self.cast.socket_client, "host", None)
        return host if host and host != "unknown" else self.cast.cast_info.host

    @property
    def connected(self) -> bool:
        """Whether the control connection is up (pychromecast restores a lost one by itself)."""
        return self.cast.socket_client.is_connected

    @property
    def connection_ended(self) -> bool:
        """The control connection is gone for good: only a new session can bring it back."""
        return not self.cast.socket_client.is_alive()

    @property
    def still_ours(self) -> bool:
        """Whether the receiver app we started is still the one running."""
        status = self.cast.status
        return bool(self.session_id and status and status.session_id == self.session_id)

    def in_use_by_other(self, our_session_id: str | None) -> str | None:
        """Name of the app someone else is running on the device, or None if it is free (or ours)."""
        status = self.cast.status
        if status is None or self.cast.is_idle or status.session_id == our_session_id:
            return None
        return status.display_name or "Another app"

    def cancel(self) -> None:
        """Abandon a start_stream() running on another thread."""
        self._cancelled.set()

    @property
    def volume(self) -> float | None:
        status = self.cast.status
        return status.volume_level if status else None

    @property
    def app_running(self) -> bool:
        return self.cast.app_id in MIRRORING_APP_IDS

    def start_stream(self, config: StreamConfig) -> Negotiated:
        """Start a fresh receiver app session and negotiate a stream (audio, and the
        screen if ``config.video`` is set). Returns the receiver's UDP port, SSRCs and
        the video codec it chose.

        The mirroring receiver serves one stream per app session: an OFFER sent
        into a session someone else (or an earlier stream of ours) started is
        answered but not played. So, like Chrome, we always launch a new one.
        """
        self.active = True
        if config.video is None:
            return self._launch_and_negotiate(config)
        # A receiver offered several codecs takes its own favourite, and some boxes can't play
        # theirs: offer one at a time, in our order of preference, each in a fresh app session.
        codecs, error = config.video.codecs, None
        try:
            for codec in codecs:
                config.video.codecs = (codec,)
                try:
                    return self._launch_and_negotiate(config)
                except NoScreenError as e:
                    error = e
                    if self.cast.cast_info.cast_type == "audio":
                        break                      # a speaker: another codec won't help
                except (RuntimeError, TimeoutError) as e:
                    log.info("Receiver did not take %s: %s", codec, e)
                    error = e
            raise error
        finally:
            config.video.codecs = codecs

    def _launch_and_negotiate(self, config: StreamConfig) -> Negotiated:
        self._relaunching = True
        try:
            if self.app_running:
                try:
                    self.cast.quit_app(timeout=5)
                except Exception as e:             # no answer: launching replaces the old app anyway
                    log.info("Closing the old receiver session failed: %s", e)
                self._wait_until(lambda: not self.app_running, 5)
                self._cancelled.wait(SETTLE_AFTER_QUIT)
            self.controller.launch_app(video=config.video is not None)
            self._wait_until(lambda: self.app_running and self.cast.status.session_id, 5)
            self.session_id = self.cast.status.session_id if self.cast.status else None
            return self.controller.negotiate(config)
        finally:
            self._relaunching = False

    def _wait_until(self, condition: Callable[[], object], timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            if self._cancelled.wait(0.05):
                raise Cancelled

    def set_volume(self, level: float) -> None:
        self.cast.set_volume(max(0.0, min(1.0, level)))

    def stop(self, quit_app: bool = True) -> None:
        """Disconnect; close the receiver app only if it is still our session."""
        self.active = False
        try:
            status = self.cast.status
            if quit_app and self.app_running and status and status.session_id == self.session_id:
                self.cast.quit_app(timeout=5)
        except Exception as e:
            log.debug("quit_app failed: %s", e)
        try:
            self.cast.disconnect(timeout=3)
        except Exception:
            pass

    # --- pychromecast listeners -------------------------------------------
    def new_cast_status(self, status) -> None:
        if status is None:
            return
        self.on_event("volume", level=status.volume_level, muted=status.volume_muted)
        if not self.active or self._relaunching or not self.session_id:
            return
        if status.app_id in MIRRORING_APP_IDS:
            if status.session_id and status.session_id != self.session_id:
                # Another sender (another PC, or Chrome) started its own session.
                self.session_id = None
                self.on_event("taken_over")
        else:
            # Our receiver app closed: stopped from Google Home, or another app took over.
            self.session_id = None
            self.on_event("app_closed", app=status.display_name or "")

    def new_connection_status(self, status) -> None:
        self.on_event("connection", status=status.status)

"""The app window (tkinter + Windows 11 style theme)."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import time
import tkinter as tk
import webbrowser
import zlib
from tkinter import ttk

from . import APP_NAME, COMPANY, MORE_APPS_URL, REPO_URL, __version__, autostart, resource_path
from .capture import list_output_devices
from .engine import BITRATES, DELAYS, Engine, allow_through_firewall
from .settings import Settings
from .tray import Tray

log = logging.getLogger(__name__)

PAD = 16


def _windows_uses_light_theme() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except OSError:
        return True


class App:
    def __init__(self, root: tk.Tk, start_hidden: bool = False):
        self.root = root
        self.settings = Settings()
        self.events: queue.Queue = queue.Queue()
        self.engine = Engine(self.settings, lambda kind, **data: self.events.put((kind, data)))

        self.speakers: list = []
        self.sources: list[str] = [""]
        self.state = "idle"
        self.autostart_done = False
        self.volume_touched = 0.0
        self.volume_job = None
        self.closing = False
        self.pending_switch: str | None = None
        self.hidden_hint_shown = False

        # Plain mirrors of the window state, read by the tray thread.
        self.speaker_name = self.settings["speaker_name"] or ""
        self.selected_uuid = self.settings["speaker_uuid"]
        self.silence_on = bool(self.settings["silence_pc"])
        self.autostart_on = bool(self.settings["autostart"])
        self.volume = 50.0
        autostart.repair()
        self.start_with_windows = autostart.is_enabled()

        self._build()
        self._load_sources()
        self.tray = Tray(self, lambda action, arg=None: self.events.put(("tray", {"action": action, "arg": arg})))
        self.tray.start()
        self._refresh_tray()
        self.engine.start_discovery()
        self.root.after(100, self._poll)
        self.root.after(15000, self._autostart_timeout)
        self.root.protocol("WM_DELETE_WINDOW", self._hide_to_tray)
        if start_hidden:
            self.root.withdraw()

    # ------------------------------------------------------------- layout
    def _build(self) -> None:
        r = self.root
        r.title(APP_NAME)
        r.resizable(False, False)
        style = ttk.Style()
        light = _windows_uses_light_theme()
        try:
            import sv_ttk

            sv_ttk.set_theme("light" if light else "dark")
        except Exception:
            pass
        muted_fg = "#6b6b6b" if light else "#a0a0a0"
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 16))
        style.configure("Sub.TLabel", font=("Segoe UI", 9), foreground=muted_fg)
        style.configure("Field.TLabel", font=("Segoe UI", 10))
        style.configure("Status.TLabel", font=("Segoe UI", 10))
        style.configure("Error.TLabel", font=("Segoe UI", 10), foreground="#d13438" if light else "#ff99a4")
        style.configure("Big.Accent.TButton", font=("Segoe UI Semibold", 11))

        outer = ttk.Frame(r, padding=(PAD + 4, PAD, PAD + 4, PAD))
        outer.grid(sticky="nsew")
        outer.columnconfigure(1, weight=1)

        ttk.Label(outer, text=APP_NAME, style="Title.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(outer, text="Play everything on this PC through your Google Cast speaker",
                  style="Sub.TLabel").grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, PAD))

        def field(row, text):
            ttk.Label(outer, text=text, style="Field.TLabel").grid(row=row, column=0, sticky="w",
                                                                  padx=(0, 12), pady=6)

        field(2, "Speaker")
        self.speaker_var = tk.StringVar(value="Looking for speakers…")
        self.speaker_box = ttk.Combobox(outer, textvariable=self.speaker_var, state="readonly", width=38)
        self.speaker_box.grid(row=2, column=1, sticky="ew", pady=6)
        self.speaker_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_selected())
        self.refresh_btn = ttk.Button(outer, text="⟳", width=3, command=self._refresh)
        self.refresh_btn.grid(row=2, column=2, padx=(8, 0), pady=6)

        field(3, "Play from")
        self.source_var = tk.StringVar()
        self.source_box = ttk.Combobox(outer, textvariable=self.source_var, state="readonly", width=38)
        self.source_box.grid(row=3, column=1, columnspan=2, sticky="ew", pady=6)

        field(4, "Quality")
        self.bitrate_keys = list(BITRATES)
        self.quality_box = ttk.Combobox(outer, state="readonly", values=list(BITRATES.values()), width=38)
        self.quality_box.grid(row=4, column=1, columnspan=2, sticky="ew", pady=6)
        b = self.settings["bitrate"]
        self.quality_box.current(self.bitrate_keys.index(b) if b in self.bitrate_keys else 1)

        field(5, "Delay")
        self.delay_keys = list(DELAYS)
        self.delay_box = ttk.Combobox(outer, state="readonly", values=list(DELAYS.values()), width=38)
        self.delay_box.grid(row=5, column=1, columnspan=2, sticky="ew", pady=6)
        dl = self.settings["delay_ms"]
        self.delay_box.current(self.delay_keys.index(dl) if dl in self.delay_keys else 1)

        self.silence_var = tk.BooleanVar(value=bool(self.settings["silence_pc"]))
        ttk.Checkbutton(outer, text="Mute this PC while casting (no echo)", variable=self.silence_var,
                        command=self._on_silence_toggle).grid(row=6, column=0, columnspan=3, sticky="w",
                                                              pady=(10, 2))
        self.autostart_var = tk.BooleanVar(value=bool(self.settings["autostart"]))
        ttk.Checkbutton(outer, text="Start casting to this speaker when the app opens",
                        variable=self.autostart_var, command=self._on_autostart_toggle
                        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=2)
        self.startup_var = tk.BooleanVar(value=self.start_with_windows)
        ttk.Checkbutton(outer, text="Open when Windows starts (in the system tray)",
                        variable=self.startup_var, command=self._on_startup_toggle
                        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=2)

        field(9, "Volume")
        vol_row = ttk.Frame(outer)
        vol_row.grid(row=9, column=1, columnspan=2, sticky="ew", pady=(10, 6))
        vol_row.columnconfigure(0, weight=1)
        self.volume_var = tk.DoubleVar(value=50)
        self.volume_scale = ttk.Scale(vol_row, from_=0, to=100, variable=self.volume_var,
                                      command=self._on_volume_drag)
        self.volume_scale.grid(row=0, column=0, sticky="ew")
        self.volume_label = ttk.Label(vol_row, text="—", width=5, anchor="e")
        self.volume_label.grid(row=0, column=1, padx=(8, 0))

        self.cast_btn = ttk.Button(outer, text="Start casting", style="Big.Accent.TButton",
                                   command=self._toggle)
        self.cast_btn.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(PAD, 10), ipady=6)

        self.status_var = tk.StringVar(value="Looking for speakers on your network…")
        self.status_label = ttk.Label(outer, textvariable=self.status_var, style="Status.TLabel",
                                      wraplength=420, justify="left")
        self.status_label.grid(row=11, column=0, columnspan=3, sticky="w")

        self.fw_frame = ttk.Frame(outer)
        self.fw_frame.grid(row=12, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Label(self.fw_frame, text="The speaker isn't answering this PC. Allow the app through "
                                      "Windows Firewall, then start again.",
                  style="Sub.TLabel", wraplength=300, justify="left").grid(row=0, column=0, sticky="w")
        ttk.Button(self.fw_frame, text="Allow in firewall", command=self._fix_firewall).grid(
            row=0, column=1, padx=(10, 0))
        self.fw_frame.grid_remove()

        ttk.Label(outer, text=f"v{__version__} · {COMPANY} · Uses Google Cast audio mirroring, like Chrome's "
                       "Cast tab. Closing the window keeps it in the tray.",
                  style="Sub.TLabel", wraplength=440, justify="left"
                  ).grid(row=13, column=0, columnspan=3, sticky="w", pady=(PAD, 0))

        self._apply_state()

    # ------------------------------------------------------------ helpers
    def _load_sources(self) -> None:
        try:
            default, names = list_output_devices()
        except Exception as e:
            log.warning("Listing output devices failed: %s", e)
            default, names = "", []
        self.sources = [""] + names
        labels = [f"Windows default ({default})" if default else "Windows default"] + names
        self.source_box.configure(values=labels)
        saved = self.settings["source"] or ""
        idx = self.sources.index(saved) if saved in self.sources else 0
        self.source_box.current(idx)

    def _selected_source(self) -> str:
        i = self.source_box.current()
        return self.sources[i] if 0 <= i < len(self.sources) else ""

    def _selected_bitrate(self) -> int:
        i = self.quality_box.current()
        return self.bitrate_keys[i] if 0 <= i < len(self.bitrate_keys) else 192000

    def _selected_delay(self) -> int:
        i = self.delay_box.current()
        return self.delay_keys[i] if 0 <= i < len(self.delay_keys) else 200

    def _selected_speaker(self):
        i = self.speaker_box.current()
        return self.speakers[i] if 0 <= i < len(self.speakers) else None

    def _update_speakers(self) -> None:
        current = self._selected_speaker()
        keep_uuid = current.uuid if current else self.settings["speaker_uuid"]
        self.speakers = self.engine.speakers()
        labels = [s.label for s in self.speakers]
        self.speaker_box.configure(values=labels)
        if not self.speakers:
            self.speaker_var.set("No speakers found yet…")
            if self.state == "idle":
                self.status_var.set("Looking for speakers… Make sure the speaker and this PC are on "
                                    "the same Wi-Fi network.")
            self._apply_state()
            return
        idx = next((i for i, s in enumerate(self.speakers) if s.uuid == keep_uuid), None)
        if idx is None:
            name = self.settings["speaker_name"]
            idx = next((i for i, s in enumerate(self.speakers) if s.name == name), 0)
        self.speaker_box.current(idx)
        self._sync_selected()
        if self.state == "idle" and self.status_label.cget("style") != "Error.TLabel":
            n = len(self.speakers)
            self.status_var.set(f"Found {n} speaker{'s' if n != 1 else ''}. Ready to cast.")
        self._apply_state()
        if (self.autostart_var.get() and not self.autostart_done and self.state == "idle"
                and self.speakers[idx].uuid == self.settings["speaker_uuid"]):
            self.autostart_done = True
            self._start()

    def _sync_selected(self) -> None:
        sp = self._selected_speaker()
        if sp is not None and self.state == "idle":
            self.selected_uuid, self.speaker_name = sp.uuid, sp.name
        self._refresh_tray()

    def _refresh_tray(self) -> None:
        if not hasattr(self, "tray"):
            return
        if self.state == "casting":
            tip = f"{APP_NAME}: casting to {self.speaker_name}"
        elif self.state == "starting":
            tip = f"{APP_NAME}: connecting to {self.speaker_name}"
        else:
            tip = f"{APP_NAME}: not casting"
        self.tray.refresh(tip)

    def _autostart_timeout(self) -> None:
        self.autostart_done = True

    def _apply_state(self) -> None:
        busy = self.state != "idle"
        combo_state = "disabled" if busy else "readonly"
        for box in (self.speaker_box, self.source_box, self.quality_box, self.delay_box):
            box.configure(state=combo_state)
        self.refresh_btn.configure(state="disabled" if busy else "normal")
        if self.state == "idle":
            self.cast_btn.configure(text="Start casting",
                                    state="normal" if self.speakers else "disabled")
        elif self.state == "starting":
            self.cast_btn.configure(text="Cancel", state="normal")
        else:
            self.cast_btn.configure(text="Stop casting", state="normal")
        self.volume_scale.configure(state="normal" if self.state == "casting" else "disabled")
        if self.state != "casting":
            self.volume_label.configure(text="—")
        self._refresh_tray()

    # ------------------------------------------------------------ actions
    def _toggle(self) -> None:
        if self.state == "idle":
            self._start()
        else:
            self.engine.stop()
            self.status_var.set("Stopping…")

    def _start(self) -> None:
        speaker = self._selected_speaker()
        if speaker is None:
            return
        self.status_label.configure(style="Status.TLabel")
        self.fw_frame.grid_remove()
        self.selected_uuid, self.speaker_name = speaker.uuid, speaker.name
        self.engine.start(speaker.uuid, self._selected_source(), self._selected_bitrate(),
                          self._selected_delay(), self.silence_var.get())

    def _refresh(self) -> None:
        self.status_label.configure(style="Status.TLabel")
        self.status_var.set("Searching for speakers…")
        self._load_sources()
        self.engine.refresh_speakers()

    def _on_silence_toggle(self) -> None:
        self.silence_on = self.silence_var.get()
        self.settings.update(silence_pc=self.silence_on)
        self.engine.set_silence_pc(self.silence_on)
        self._refresh_tray()

    def _on_autostart_toggle(self) -> None:
        self.autostart_on = self.autostart_var.get()
        self.settings.update(autostart=self.autostart_on)
        self._refresh_tray()

    def _on_startup_toggle(self) -> None:
        try:
            autostart.set_enabled(self.startup_var.get())
        except OSError as e:
            self.status_label.configure(style="Error.TLabel")
            self.status_var.set(f"Couldn't change the Windows startup setting: {e}")
        self.start_with_windows = autostart.is_enabled()
        self.startup_var.set(self.start_with_windows)
        self._refresh_tray()

    def _on_volume_drag(self, _value) -> None:
        self.volume_touched = time.monotonic()
        level = self.volume_var.get()
        self.volume = level
        self.volume_label.configure(text=f"{level:.0f}%")
        if self.volume_job:
            self.root.after_cancel(self.volume_job)
        self.volume_job = self.root.after(120, lambda: self.engine.set_volume(self.volume_var.get() / 100))

    def _fix_firewall(self) -> None:
        if allow_through_firewall():
            self.status_label.configure(style="Status.TLabel")
            self.status_var.set("Firewall rule added (if you approved the prompt). Start casting again.")
            self.fw_frame.grid_remove()
        else:
            self.status_var.set("The firewall change was cancelled.")

    def _show(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def _hide_to_tray(self) -> None:
        self.root.withdraw()
        if not self.hidden_hint_shown:
            self.hidden_hint_shown = True
            self.tray.notify("Still running in the system tray. Right-click the icon for controls, "
                             "or choose Quit there to exit.")

    def _on_tray(self, action: str, arg) -> None:
        if action == "show":
            self._show()
        elif action == "toggle":
            self._toggle()
        elif action == "select_speaker":
            idx = next((i for i, s in enumerate(self.speakers) if s.uuid == arg), None)
            if idx is None:
                return
            if self.state == "idle":
                self.speaker_box.current(idx)
                self._sync_selected()
            elif arg != self.selected_uuid:
                self.pending_switch = arg       # stop, then start on the new speaker
                self.engine.stop()
        elif action == "refresh":
            if self.state == "idle":
                self._refresh()
        elif action == "volume":
            self.volume_touched = time.monotonic()
            self.volume = float(arg)
            self.volume_var.set(arg)
            self.volume_label.configure(text=f"{arg}%")
            self.engine.set_volume(arg / 100)
            self._refresh_tray()
        elif action == "silence_pc":
            self.silence_var.set(not self.silence_var.get())
            self._on_silence_toggle()
        elif action == "start_with_windows":
            self.startup_var.set(not self.startup_var.get())
            self._on_startup_toggle()
        elif action == "autostart_cast":
            self.autostart_var.set(not self.autostart_var.get())
            self._on_autostart_toggle()
        elif action == "help":
            webbrowser.open(REPO_URL)
        elif action == "more_apps":
            webbrowser.open(MORE_APPS_URL)
        elif action == "quit":
            self._quit()

    def _quit(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.status_var.set("Closing…")
        self.cast_btn.configure(state="disabled")
        done = threading.Event()

        def shutdown():
            try:
                self.engine.shutdown()
            finally:
                done.set()

        threading.Thread(target=shutdown, daemon=True).start()

        def wait():
            if done.is_set():
                self.tray.stop()
                self.root.destroy()
            else:
                self.root.after(100, wait)

        wait()

    # -------------------------------------------------------- engine events
    def _poll(self) -> None:
        try:
            while True:
                kind, data = self.events.get_nowait()
                self._handle(kind, data)
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(100, self._poll)

    def _handle(self, kind: str, data: dict) -> None:
        if self.closing:
            return
        if kind == "tray":
            self._on_tray(data["action"], data["arg"])
        elif kind == "show":
            self._show()
        elif kind == "speakers":
            self._update_speakers()
        elif kind == "state":
            previous, self.state = self.state, data["state"]
            hidden = self.root.state() == "withdrawn"
            if self.state == "idle" and self.pending_switch:
                uuid, self.pending_switch = self.pending_switch, None
                idx = next((i for i, s in enumerate(self.speakers) if s.uuid == uuid), None)
                if idx is not None:
                    self.speaker_box.current(idx)
                    self._sync_selected()
                    self.root.after(300, self._start)
            elif self.state == "idle" and previous == "casting" and data["message"] != "Stopped":
                self.tray.notify(data["message"])
            elif self.state == "casting" and previous == "starting" and hidden:
                self.tray.notify(f"Casting to {self.speaker_name}")
            if self.status_label.cget("style") != "Error.TLabel" or self.state != "idle":
                self.status_label.configure(style="Status.TLabel")
                self.status_var.set(data["message"])
            self._apply_state()
        elif kind == "status":
            self.status_label.configure(style="Status.TLabel")
            self.status_var.set(data["message"])
        elif kind == "error":
            self.status_label.configure(style="Error.TLabel")
            self.status_var.set(data["message"])
            if self.root.state() == "withdrawn":
                self.tray.notify(data["message"])
        elif kind == "volume":
            if time.monotonic() - self.volume_touched > 1.5 and data.get("level") is not None:
                pct = round(data["level"] * 100)
                self.volume = pct
                self.volume_var.set(pct)
                if self.state == "casting":
                    self.volume_label.configure(text=f"{pct}%")
        elif kind == "firewall":
            if data.get("show"):
                self.fw_frame.grid()
            else:
                self.fw_frame.grid_remove()


# A copy using its own settings folder (CHROMECAST_AUDIO_HOME) is a separate instance.
_SUFFIX = ("-" + format(zlib.crc32(os.environ["CHROMECAST_AUDIO_HOME"].lower().encode()), "x")
           if os.environ.get("CHROMECAST_AUDIO_HOME") else "")
SHOW_EVENT = "Local\\ChromecastAudio.Show" + _SUFFIX
INSTANCE_MUTEX = "Local\\ChromecastAudio.Instance" + _SUFFIX


def _single_instance(start_hidden: bool):
    """Returns a show-event handle if we are the first instance, else None
    (after asking the running instance to show its window)."""
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateEventW.restype = ctypes.c_void_p
    k32.OpenEventW.restype = ctypes.c_void_p
    mutex = k32.CreateMutexW(None, False, INSTANCE_MUTEX)
    if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        if not start_hidden:
            ev = k32.OpenEventW(0x0002, False, SHOW_EVENT)  # EVENT_MODIFY_STATE
            if ev:
                k32.SetEvent(ctypes.c_void_p(ev))
        return None
    _single_instance.mutex = mutex  # keep the handle alive for the process lifetime
    return k32.CreateEventW(None, False, False, SHOW_EVENT)


def _watch_show_requests(event_handle, app: App) -> None:
    k32 = ctypes.windll.kernel32

    def loop():
        while True:
            if k32.WaitForSingleObject(ctypes.c_void_p(event_handle), 0xFFFFFFFF) == 0:
                app.events.put(("show", {}))

    threading.Thread(target=loop, name="show-requests", daemon=True).start()


def run_gui(start_hidden: bool = False) -> int:
    show_event = _single_instance(start_hidden)
    if show_event is None:
        return 0
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ChromecastAudio.App")
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.iconbitmap(default=resource_path("assets/icon.ico"))
    except tk.TclError:
        pass
    app = App(root, start_hidden=start_hidden)
    _watch_show_requests(show_event, app)
    if not _windows_uses_light_theme():
        try:  # dark title bar to match the dark theme
            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            value = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
        except Exception:
            pass
    root.mainloop()
    return 0

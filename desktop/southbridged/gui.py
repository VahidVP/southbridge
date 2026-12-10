from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from typing import Any

# Obsidian Silicon shared palette
BG_ROOT = "#0B0E14"
BG_SURFACE = "#121722"
BG_ELEVATED = "#18202E"
BG_INPUT = "#0D121B"
BORDER = "#232E42"
TEXT_PRIMARY = "#F1F5F9"
TEXT_MUTED = "#94A3B8"
TEXT_DIM = "#64748B"
ACCENT_CYAN = "#38BDF8"
ACCENT_CYAN_DARK = "#0284C7"
ACCENT_EMERALD = "#34D399"
ACCENT_EMERALD_DARK = "#059669"
ACCENT_AMBER = "#F59E0B"
ACCENT_ROSE = "#F43F5E"

FONT_UI = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_MONO = ("Consolas", 10)
FONT_MONO_SMALL = ("Consolas", 9)


def get_local_ipv4_list() -> list[dict[str, Any]]:
    """Return usable local LAN IPv4 addresses with adapter names (VPNs/tunnels excluded)."""
    from .discovery.mdns import get_local_adapters

    return [
        {"name": adapter["name"], "ip": adapter["ip"], "score": adapter["score"]}
        for adapter in get_local_adapters()
    ]


def _startup_shortcut() -> Path | None:
    """Path of the Startup-folder shortcut the autostart toggle maintains."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    startup = Path(appdata) / "Microsoft/Windows/Start Menu/Programs/Startup"
    return startup / "Southbridge Daemon.lnk"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _create_shortcut_com(
    lnk: Path,
    target: str,
    arguments: str,
    workdir: str,
    description: str,
) -> bool:
    """Create a Windows .lnk shortcut in-process via IShellLinkW (~40ms, no PowerShell)."""
    from ctypes import wintypes

    import comtypes

    class _IShellLinkW(comtypes.IUnknown):
        _iid_ = comtypes.GUID("{000214F9-0000-0000-C000-000000000046}")
        _methods_ = [
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetPath"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetIDList"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "SetIDList"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetDescription"),
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "SetDescription", (["in"], wintypes.LPCWSTR, "pszName")
            ),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetWorkingDirectory"),
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "SetWorkingDirectory", (["in"], wintypes.LPCWSTR, "pszDir")
            ),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetArguments"),
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "SetArguments", (["in"], wintypes.LPCWSTR, "pszArgs")
            ),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetHotkey"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "SetHotkey"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetShowCmd"),
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "SetShowCmd", (["in"], ctypes.c_int, "iShowCmd")
            ),
            comtypes.COMMETHOD([], comtypes.HRESULT, "GetIconLocation"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "SetIconLocation"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "SetRelativePath"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "Resolve"),
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "SetPath", (["in"], wintypes.LPCWSTR, "pszFile")
            ),
        ]

    class _IPersist(comtypes.IUnknown):
        _iid_ = comtypes.GUID("{0000010C-0000-0000-C000-000000000046}")
        _methods_ = [
            comtypes.COMMETHOD(
                [], comtypes.HRESULT, "GetClassID", (["out"], ctypes.POINTER(comtypes.GUID), "pClassID")
            ),
        ]

    class _IPersistFile(_IPersist):
        _iid_ = comtypes.GUID("{0000010B-0000-0000-C000-000000000046}")
        _methods_ = [
            comtypes.COMMETHOD([], comtypes.HRESULT, "IsDirty"),
            comtypes.COMMETHOD([], comtypes.HRESULT, "Load"),
            comtypes.COMMETHOD(
                [],
                comtypes.HRESULT,
                "Save",
                (["in"], wintypes.LPCWSTR, "pszFileName"),
                (["in"], wintypes.BOOL, "fRemember"),
            ),
        ]

    comtypes.CoInitialize()
    try:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        sl = comtypes.CoCreateInstance(
            comtypes.GUID("{00021401-0000-0000-C000-000000000046}"),
            interface=_IShellLinkW,
        )
        sl.SetPath(target)
        sl.SetArguments(arguments)
        sl.SetWorkingDirectory(workdir)
        sl.SetDescription(description)
        sl.SetShowCmd(7)  # SW_SHOWMINNOACTIVE
        pf = sl.QueryInterface(_IPersistFile)
        pf.Save(str(lnk), True)
        return lnk.exists()
    finally:
        comtypes.CoUninitialize()


def _set_startup(enabled: bool) -> str:
    """Create or remove the Windows sign-in shortcut; return a status line."""
    lnk = _startup_shortcut()
    if lnk is None:
        return "Startup is only supported on Windows."
    if not enabled:
        try:
            lnk.unlink(missing_ok=True)
        except OSError as exc:
            return f"error: {exc}"
        return "Southbridge will not start when you sign in."
    if getattr(sys, "frozen", False):
        target = sys.executable
        arguments = "--tray-only"
        workdir = str(Path(sys.executable).parent)
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        target = str(pythonw) if pythonw.exists() else sys.executable
        arguments = "-m southbridged run --tray-only"
        workdir = str(Path(__file__).resolve().parents[1])
    description = "Southbridge virtual motherboard daemon"
    try:
        if _create_shortcut_com(lnk, target, arguments, workdir, description):
            return "Starts quietly in the system tray when you sign in to Windows."
    except Exception:
        pass
    command = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
        + _ps_quote(str(lnk))
        + ");$s.TargetPath="
        + _ps_quote(target)
        + ";$s.Arguments="
        + _ps_quote(arguments)
        + ";$s.WorkingDirectory="
        + _ps_quote(workdir)
        + ";$s.WindowStyle=7;$s.Description='Southbridge virtual motherboard daemon';$s.Save()"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"error: {exc}"
    if proc.returncode != 0 or not lnk.exists():
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return f"error: {detail[-1] if detail else 'shortcut not created'}"
    return "Starts quietly in the system tray when you sign in to Windows."


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    with contextlib.suppress(Exception):
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    with contextlib.suppress(Exception):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)


def _apply_dark_titlebar(root: tk.Tk) -> None:
    if os.name != "nt":
        return
    with contextlib.suppress(Exception):
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        val = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1903+)
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )
            if res == 0:
                break


def _draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    r: float,
    **kwargs,
) -> int:
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, splinesteps=12, **kwargs)


class PillSwitch(tk.Canvas):
    """Vector capsule toggle switch updated in-place without widget recreation."""

    def __init__(
        self,
        master: tk.Widget,
        checked: bool = False,
        enabled: bool = True,
        on_toggle=None,
        bg_parent: str = BG_SURFACE,
    ) -> None:
        super().__init__(
            master,
            width=46,
            height=24,
            bg=bg_parent,
            highlightthickness=0,
            bd=0,
            cursor="hand2" if enabled else "arrow",
        )
        self._checked = checked
        self._enabled = enabled
        self._on_toggle = on_toggle
        self._track = _draw_rounded_rect(self, 2, 2, 44, 22, 10, fill=BORDER, outline="")
        self._thumb = self.create_oval(5, 5, 19, 19, fill=TEXT_PRIMARY, outline="")
        self.bind("<Button-1>", self._handle_click)
        self._paint()

    def _handle_click(self, _event=None) -> None:
        if not self._enabled:
            return
        self._checked = not self._checked
        self._paint()
        if self._on_toggle:
            self._on_toggle(self._checked)

    def set_state(self, checked: bool, enabled: bool) -> None:
        if self._checked == checked and self._enabled == enabled:
            return
        self._checked = checked
        self._enabled = enabled
        self.config(cursor="hand2" if enabled else "arrow")
        self._paint()

    def _paint(self) -> None:
        if not self._enabled:
            track_fill = "#1B2230"
            thumb_fill = TEXT_DIM
        elif self._checked:
            track_fill = ACCENT_CYAN_DARK
            thumb_fill = "#F8FAFC"
        else:
            track_fill = "#263248"
            thumb_fill = TEXT_MUTED
        self.itemconfig(self._track, fill=track_fill)
        self.itemconfig(self._thumb, fill=thumb_fill)
        if self._checked:
            self.coords(self._thumb, 26, 5, 40, 19)
        else:
            self.coords(self._thumb, 5, 5, 19, 19)


class MetricBar(tk.Frame):
    """Telemetry card with tabular readout and an in-place Canvas utilization bar."""

    def __init__(self, master: tk.Widget, title: str, accent: str = ACCENT_CYAN) -> None:
        super().__init__(
            master,
            bg=BG_ELEVATED,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        self._accent = accent
        top = tk.Frame(self, bg=BG_ELEVATED)
        top.pack(fill="x")
        tk.Label(
            top,
            text=title,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_MUTED,
            bg=BG_ELEVATED,
        ).pack(side="left")
        self._badge = tk.Label(
            top,
            text="N/A",
            font=FONT_MONO_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            padx=6,
            pady=1,
        )
        self._badge.pack(side="right")

        self._value_lbl = tk.Label(
            self,
            text="0%",
            font=("Consolas", 18, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_ELEVATED,
        )
        self._value_lbl.pack(anchor="w", pady=(4, 6))

        self._bar = tk.Canvas(
            self,
            height=6,
            bg=BG_ELEVATED,
            highlightthickness=0,
            bd=0,
        )
        self._bar.pack(fill="x")
        self._bar_width = 160
        self._bg_rect = _draw_rounded_rect(self._bar, 0, 0, 160, 6, 3, fill="#1E293B", outline="")
        self._fill_rect = _draw_rounded_rect(self._bar, 0, 0, 4, 6, 3, fill=accent, outline="")
        self._bar.bind("<Configure>", self._on_resize)
        self._pct = 0.0

    def _on_resize(self, event) -> None:
        w = max(40, int(event.width))
        if w == self._bar_width:
            return
        self._bar_width = w
        self._bar.coords(self._bg_rect, *self._rect_pts(0, 0, w, 6, 3))
        self._update_fill()

    @staticmethod
    def _rect_pts(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
        return [
            x1 + r, y1,
            x2 - r, y1,
            x2, y1,
            x2, y1 + r,
            x2, y2 - r,
            x2, y2,
            x2 - r, y2,
            x1 + r, y2,
            x1, y2,
            x1, y2 - r,
            x1, y1 + r,
            x1, y1,
        ]

    def _update_fill(self) -> None:
        frac = max(0.0, min(1.0, self._pct / 100.0))
        fill_w = max(4.0, self._bar_width * frac)
        color = self._accent
        if self._pct >= 85.0:
            color = ACCENT_ROSE
        elif self._pct >= 65.0:
            color = ACCENT_AMBER
        self._bar.coords(self._fill_rect, *self._rect_pts(0, 0, fill_w, 6, 3))
        self._bar.itemconfig(self._fill_rect, fill=color)

    def update_metric(self, percent: float, badge_text: str | None = None) -> None:
        self._pct = max(0.0, min(100.0, float(percent)))
        self._value_lbl.config(text=f"{self._pct:.0f}%")
        if badge_text is not None:
            self._badge.config(text=badge_text)
        self._update_fill()


class RoundedCard(tk.Frame):
    """Consistent bordered Obsidian Silicon card container."""

    def __init__(
        self,
        master: tk.Widget,
        title: str = "",
        subtitle: str = "",
        accent_top: str | None = None,
    ) -> None:
        super().__init__(
            master,
            bg=BG_SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        if accent_top:
            self.accent_bar = tk.Frame(self, bg=accent_top, height=2)
            self.accent_bar.pack(fill="x", side="top")
        else:
            self.accent_bar = None
        self.body = tk.Frame(self, bg=BG_SURFACE, padx=14, pady=12)
        self.body.pack(fill="both", expand=True)
        if title:
            hdr = tk.Frame(self.body, bg=BG_SURFACE)
            hdr.pack(fill="x", pady=(0, 8))
            tk.Label(
                hdr,
                text=title,
                font=("Segoe UI", 11, "bold"),
                fg=TEXT_PRIMARY,
                bg=BG_SURFACE,
            ).pack(side="left")
            if subtitle:
                tk.Label(
                    hdr,
                    text=subtitle,
                    font=FONT_SMALL,
                    fg=TEXT_DIM,
                    bg=BG_SURFACE,
                ).pack(side="right")


def _format_link_metrics(stats: dict | None, connected: bool, is_usb_link: bool) -> tuple[str, str]:
    """Return `(badge_text, fg_color)` for the Hero Link Bar Ping & Packet Loss pill."""
    if not connected:
        return "PING --  ·  LOSS --", TEXT_MUTED
    if not stats:
        if is_usb_link:
            return "PING <1ms · LOSS 0%", ACCENT_EMERALD
        return "PROBING LINK...", TEXT_MUTED
    rtt = stats.get("rtt_ms")
    peak = stats.get("peak_ms")
    loss = stats.get("loss_pct")
    proto = str(stats.get("proto") or "")
    if proto == "udp_blocked":
        text = f"TCP {int(rtt)}ms · UDP BLOCKED" if rtt is not None else "UDP BLOCKED"
        return text, ACCENT_AMBER
    if rtt is not None:
        rtt_val = int(rtt)
        peak_val = int(peak) if peak is not None else rtt_val
        loss_val = int(loss) if loss is not None else 0
        peak_part = f" (PK {peak_val}ms)" if peak_val > rtt_val + 25 else ""
        proto_part = " [TCP]" if proto == "tcp" else ""
        text = f"PING {rtt_val}ms{peak_part} · LOSS {loss_val}%{proto_part}"
        if loss_val >= 5 or rtt_val > 100:
            return text, ACCENT_ROSE
        if loss_val > 0 or rtt_val > 30 or peak_val > 80:
            return text, ACCENT_AMBER
        return text, ACCENT_EMERALD
    if loss is not None:
        return f"PING -- · LOSS {int(loss)}%", ACCENT_ROSE
    return "PROBING LINK...", TEXT_MUTED


class SouthbridgeGUI:
    """Obsidian Silicon desktop dashboard mirroring the Android companion."""

    def __init__(self, daemon: Any = None, admin_fn=None) -> None:
        self.daemon = daemon
        self.admin_fn = admin_fn
        self.root: tk.Tk | None = None
        self._is_visible = False
        self._after_id = None
        self._commands: queue.SimpleQueue[str] = queue.SimpleQueue()

        self.connection_mode = "wifi"
        self._active_tab = "overview"
        self._nav_buttons: dict[str, tuple[tk.Frame, tk.Frame, tk.Label]] = {}
        self._tab_frames: dict[str, tk.Frame] = {}

        self._hero_card: RoundedCard | None = None
        self.lbl_hero_dot: tk.Label | None = None
        self.lbl_link: tk.Label | None = None
        self.lbl_pair: tk.Label | None = None
        self.lbl_net_metrics: tk.Label | None = None
        self.lbl_this_pc: tk.Label | None = None
        self.btn_mode_wifi: tk.Button | None = None
        self.btn_mode_usb: tk.Button | None = None

        self.wifi_container: tk.Frame | None = None
        self.usb_container: tk.Frame | None = None
        self.entry_ip: tk.Entry | None = None
        self.entry_port: tk.Entry | None = None
        self.btn_apply: tk.Button | None = None
        self.btn_choose_ip: tk.Button | None = None
        self.lbl_apply: tk.Label | None = None
        self.lbl_usb_device: tk.Label | None = None
        self.lbl_usb_status: tk.Label | None = None

        self.cpu_bar: MetricBar | None = None
        self.gpu_bar: MetricBar | None = None
        self.mem_bar: MetricBar | None = None
        self.lbl_overview_link: tk.Label | None = None
        self.lbl_overview_devices: tk.Label | None = None
        self.lbl_device_status: tk.Label | None = None
        self.lbl_sys_info: tk.Label | None = None

        # Keep module toggle state per key across both Overview quick strip and Modules tab
        self.module_switches: dict[str, list[PillSwitch]] = {}
        self.module_vars: dict[str, tk.BooleanVar] = {}
        self.var_startup: tk.BooleanVar | None = None
        self.startup_switches: list[PillSwitch] = []
        self.startup_labels: list[tk.Label] = []
        self._startup_seq = 0
        self._startup_busy = False
        self._startup_results: queue.SimpleQueue[tuple[int, bool, str]] = queue.SimpleQueue()
        self._apply_results: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._bg_wake = threading.Event()
        self._bg_stop = threading.Event()
        self._bg_snapshot: dict[str, Any] = {
            "adapters": [],
            "link_ip": "",
            "tether": None,
            "adb_devs": [],
            "cpu": {"cpu_u": 0.0, "cpu_t": None, "mem_u": 0.0},
            "gpu": {"gpu_u": 0.0, "gpu_t": None},
            "mic_driver": {"backend": "none", "render_device": "", "capture_device": ""},
            "unitra": {},
        }
        self._bg_thread: threading.Thread | None = None

    def start(self) -> None:
        if self.root is not None:
            self.show()
            return

        _enable_dpi_awareness()
        root = tk.Tk()
        self.root = root
        root.title("Southbridge")
        root.configure(bg=BG_ROOT)
        self._apply_window_icon(root)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        win_w = min(900, max(780, sw - 80))
        win_h = min(610, max(520, sh - 90))
        pos_x = max(0, (sw - win_w) // 2)
        pos_y = max(0, (sh - win_h - 30) // 2)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.minsize(780, 520)
        _apply_dark_titlebar(root)

        root.protocol("WM_DELETE_WINDOW", self._hide_on_tk_thread)

        shell = tk.Frame(root, bg=BG_ROOT, padx=14, pady=12)
        shell.pack(fill="both", expand=True)

        # 1. Top Hero Link Bar
        self._build_hero_bar(shell)

        # 2. 2-Pane Body (Left Rail + Content Stack)
        body = tk.Frame(shell, bg=BG_ROOT)
        body.pack(fill="both", expand=True, pady=(10, 0))

        self._build_nav_rail(body)

        content_host = tk.Frame(body, bg=BG_ROOT)
        content_host.pack(side="left", fill="both", expand=True, padx=(10, 0))

        self._tab_frames["overview"] = self._build_overview_tab(content_host)
        self._tab_frames["connection"] = self._build_connection_tab(content_host)
        self._tab_frames["modules"] = self._build_modules_tab(content_host)
        self._tab_frames["files"] = self._build_files_tab(content_host)
        self._tab_frames["system"] = self._build_system_tab(content_host)
        self._select_tab("overview")

        self._is_visible = True
        self._start_bg_poller()
        self._update_data()
        self._poll_loop()
        root.mainloop()

    def _build_hero_bar(self, parent: tk.Widget) -> None:
        hero = RoundedCard(parent, accent_top=ACCENT_AMBER)
        hero.pack(fill="x")
        self._hero_card = hero

        top_row = tk.Frame(hero.body, bg=BG_SURFACE)
        top_row.pack(fill="x")

        left = tk.Frame(top_row, bg=BG_SURFACE)
        left.pack(side="left", fill="x", expand=True)

        title_row = tk.Frame(left, bg=BG_SURFACE)
        title_row.pack(anchor="w")
        self.lbl_hero_dot = tk.Label(
            title_row,
            text="●",
            font=("Segoe UI", 11, "bold"),
            fg=ACCENT_AMBER,
            bg=BG_SURFACE,
        )
        self.lbl_hero_dot.pack(side="left", padx=(0, 6))
        tk.Label(
            title_row,
            text="Southbridge",
            font=("Segoe UI", 15, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
        ).pack(side="left")
        self.lbl_pair = tk.Label(
            title_row,
            text="CHECKING",
            font=("Consolas", 8, "bold"),
            fg=ACCENT_CYAN,
            bg=BG_ELEVATED,
            padx=8,
            pady=2,
        )
        self.lbl_pair.pack(side="left", padx=(10, 0))
        self.lbl_net_metrics = tk.Label(
            title_row,
            text="PING --  ·  LOSS --",
            font=("Consolas", 8, "bold"),
            fg=TEXT_MUTED,
            bg=BG_ELEVATED,
            padx=8,
            pady=2,
        )
        self.lbl_net_metrics.pack(side="left", padx=(8, 0))

        self.lbl_link = tk.Label(
            left,
            text="Link: Initializing...",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
        )
        self.lbl_link.pack(anchor="w", pady=(3, 0))

        right = tk.Frame(top_row, bg=BG_SURFACE)
        right.pack(side="right", anchor="e")

        mode_pill = tk.Frame(
            right,
            bg=BG_INPUT,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        mode_pill.pack(anchor="e")
        self.btn_mode_wifi = tk.Button(
            mode_pill,
            text="Wi-Fi LAN",
            font=("Segoe UI", 9, "bold"),
            bg=ACCENT_CYAN_DARK,
            fg="#FFFFFF",
            activebackground=ACCENT_CYAN,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            cursor="hand2",
            command=lambda: self._set_mode("wifi"),
        )
        self.btn_mode_wifi.pack(side="left")
        self.btn_mode_usb = tk.Button(
            mode_pill,
            text="USB 0ms",
            font=("Segoe UI", 9, "bold"),
            bg=BG_INPUT,
            fg=TEXT_MUTED,
            activebackground=BG_ELEVATED,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            cursor="hand2",
            command=lambda: self._set_mode("usb"),
        )
        self.btn_mode_usb.pack(side="left", padx=(3, 0))

        self.lbl_this_pc = tk.Label(
            right,
            text="This PC: … ▾",
            font=FONT_MONO_SMALL,
            fg=ACCENT_CYAN,
            bg=BG_SURFACE,
            cursor="hand2",
        )
        self.lbl_this_pc.pack(anchor="e", pady=(5, 0))
        self.lbl_this_pc.bind("<Button-1>", lambda _e: self._show_ip_menu(self.lbl_this_pc))

    def _build_nav_rail(self, parent: tk.Widget) -> None:
        rail = tk.Frame(
            parent,
            width=182,
            bg=BG_SURFACE,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)

        tk.Label(
            rail,
            text="CONTROL DECK",
            font=("Segoe UI", 8, "bold"),
            fg=TEXT_DIM,
            bg=BG_SURFACE,
        ).pack(anchor="w", padx=14, pady=(12, 6))

        items = [
            ("overview", "Overview"),
            ("connection", "Connection"),
            ("modules", "Modules"),
            ("files", "Files & Startup"),
            ("system", "System"),
        ]
        for key, label in items:
            row = tk.Frame(rail, bg=BG_SURFACE, cursor="hand2")
            row.pack(fill="x", padx=8, pady=2)
            indicator = tk.Frame(row, width=3, bg=BG_SURFACE)
            indicator.pack(side="left", fill="y")
            lbl = tk.Label(
                row,
                text=label,
                font=("Segoe UI", 10),
                fg=TEXT_MUTED,
                bg=BG_SURFACE,
                anchor="w",
                padx=10,
                pady=8,
                cursor="hand2",
            )
            lbl.pack(side="left", fill="x", expand=True)
            for w in (row, indicator, lbl):
                w.bind("<Button-1>", lambda _e, k=key: self._select_tab(k))
            self._nav_buttons[key] = (row, indicator, lbl)

        spacer = tk.Frame(rail, bg=BG_SURFACE)
        spacer.pack(fill="both", expand=True)

        bottom = tk.Frame(rail, bg=BG_SURFACE, padx=10, pady=10)
        bottom.pack(fill="x", side="bottom")
        tk.Button(
            bottom,
            text="Hide to Tray",
            font=FONT_SMALL,
            bg=BG_ELEVATED,
            fg=TEXT_MUTED,
            activebackground=BORDER,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            pady=6,
            cursor="hand2",
            command=self._hide_on_tk_thread,
        ).pack(fill="x")

    def _select_tab(self, key: str) -> None:
        self._active_tab = key
        for name, frame in self._tab_frames.items():
            if name == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for name, (row, indicator, lbl) in self._nav_buttons.items():
            active = name == key
            bg = BG_ELEVATED if active else BG_SURFACE
            row.config(bg=bg)
            indicator.config(bg=ACCENT_CYAN if active else BG_SURFACE)
            lbl.config(
                bg=bg,
                fg=TEXT_PRIMARY if active else TEXT_MUTED,
                font=("Segoe UI", 10, "bold") if active else ("Segoe UI", 10),
            )

    def _build_overview_tab(self, parent: tk.Widget) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG_ROOT)

        # Telemetry Trio
        telem_card = RoundedCard(frame, title="Live PC Telemetry", subtitle="1s refresh")
        telem_card.pack(fill="x")
        row = tk.Frame(telem_card.body, bg=BG_SURFACE)
        row.pack(fill="x")
        self.cpu_bar = MetricBar(row, "CPU LOAD", ACCENT_CYAN)
        self.cpu_bar.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.gpu_bar = MetricBar(row, "GPU LOAD", ACCENT_EMERALD)
        self.gpu_bar.pack(side="left", fill="x", expand=True, padx=3)
        self.mem_bar = MetricBar(row, "MEMORY", "#A78BFA")
        self.mem_bar.pack(side="left", fill="x", expand=True, padx=(6, 0))

        # Quick Modules Card
        quick_mods = RoundedCard(frame, title="Peripherals", subtitle="Syncs when connected")
        quick_mods.pack(fill="x", pady=(10, 0))
        self._populate_module_grid(quick_mods.body, columns=2)
        self.lbl_overview_devices = tk.Label(
            quick_mods.body,
            text="Windows drivers · Camera: off · Mic: checking…",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
        )
        self.lbl_overview_devices.pack(anchor="w", pady=(8, 0))

        # Quick Session Summary Card
        sess_card = RoundedCard(frame, title="Quick Actions", subtitle="Local bridge")
        sess_card.pack(fill="both", expand=True, pady=(10, 0))
        self.lbl_overview_link = tk.Label(
            sess_card.body,
            text="Waiting for your phone to connect over LAN or USB.",
            font=FONT_UI,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            justify="left",
            wraplength=580,
        )
        self.lbl_overview_link.pack(anchor="w")

        btn_row = tk.Frame(sess_card.body, bg=BG_SURFACE)
        btn_row.pack(fill="x", pady=(10, 0))
        self._action_btn(
            btn_row,
            "Choose PC Adapter ▾",
            lambda: self._show_ip_menu(None),
            BG_ELEVATED,
            TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 8))
        self._action_btn(
            btn_row,
            "Connection Settings →",
            lambda: self._select_tab("connection"),
            ACCENT_CYAN_DARK,
            "#FFFFFF",
        ).pack(side="left", padx=(0, 8))
        self._action_btn(
            btn_row,
            "Open Files →",
            lambda: self._select_tab("files"),
            BG_ELEVATED,
            TEXT_PRIMARY,
        ).pack(side="left")

        tk.Frame(sess_card.body, bg=BORDER, height=1).pack(fill="x", pady=(10, 8))

        st_row = tk.Frame(sess_card.body, bg=BG_SURFACE)
        st_row.pack(fill="x")
        st_left = tk.Frame(st_row, bg=BG_SURFACE)
        st_left.pack(side="left", fill="x", expand=True)
        tk.Label(
            st_left,
            text="Start on Windows startup",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
        ).pack(anchor="w")
        shortcut_exists = bool(_startup_shortcut() and _startup_shortcut().exists())
        if self.var_startup is None:
            self.var_startup = tk.BooleanVar(value=shortcut_exists)
        lbl_ov_st = tk.Label(
            st_left,
            text="",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
        )
        lbl_ov_st.pack(anchor="w")
        self.startup_labels.append(lbl_ov_st)
        sw_ov_st = PillSwitch(
            st_row,
            checked=shortcut_exists,
            enabled=True,
            on_toggle=lambda state: self._on_toggle_startup(state),
            bg_parent=BG_SURFACE,
        )
        sw_ov_st.pack(side="right")
        self.startup_switches.append(sw_ov_st)
        self._refresh_startup_label()

        return frame

    def _build_connection_tab(self, parent: tk.Widget) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG_ROOT)
        card = RoundedCard(frame, title="Connection & Link", subtitle="LAN Wi-Fi or USB 0ms")
        card.pack(fill="both", expand=True)

        # Wi-Fi Container
        self.wifi_container = tk.Frame(card.body, bg=BG_SURFACE)
        self.wifi_container.pack(fill="x")

        tk.Label(
            self.wifi_container,
            text="Enter a PC adapter IP to advertise, or enter your phone's IP to dial it directly.",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
        ).pack(anchor="w", pady=(0, 10))

        addr_row = tk.Frame(self.wifi_container, bg=BG_SURFACE)
        addr_row.pack(fill="x")

        tk.Label(addr_row, text="Address", font=FONT_SMALL, fg=TEXT_MUTED, bg=BG_SURFACE).pack(side="left")
        self.entry_ip = tk.Entry(
            addr_row,
            width=18,
            font=FONT_MONO,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.entry_ip.pack(side="left", padx=(8, 6), ipady=5)

        self.btn_choose_ip = self._action_btn(
            addr_row,
            "Choose Adapter ▾",
            lambda: self._show_ip_menu(self.btn_choose_ip),
            BG_ELEVATED,
            ACCENT_CYAN,
        )
        self.btn_choose_ip.pack(side="left", padx=(0, 10))

        tk.Label(addr_row, text="Port", font=FONT_SMALL, fg=TEXT_MUTED, bg=BG_SURFACE).pack(side="left")
        self.entry_port = tk.Entry(
            addr_row,
            width=7,
            font=FONT_MONO,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.entry_port.pack(side="left", padx=(8, 0), ipady=5)

        self.btn_apply = self._action_btn(
            self.wifi_container,
            "Apply Link Address / Dial Phone",
            self._on_apply_click,
            ACCENT_CYAN_DARK,
            "#FFFFFF",
        )
        self.btn_apply.pack(fill="x", pady=(12, 4))

        self.lbl_apply = tk.Label(
            self.wifi_container,
            text="",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            wraplength=580,
            justify="left",
        )
        self.lbl_apply.pack(anchor="w", pady=(4, 0))

        # USB Container
        self.usb_container = tk.Frame(card.body, bg=BG_SURFACE)
        tk.Label(
            self.usb_container,
            text="USB Mode (0ms Latency · RNDIS Tethering or ADB Reverse)",
            font=("Segoe UI", 10, "bold"),
            fg=ACCENT_EMERALD,
            bg=BG_SURFACE,
        ).pack(anchor="w", pady=(0, 6))

        self.lbl_usb_device = tk.Label(
            self.usb_container,
            text="Connected device: Checking USB...",
            font=FONT_UI,
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
        )
        self.lbl_usb_device.pack(anchor="w", pady=2)

        tk.Label(
            self.usb_container,
            text="Tunnel: Phone :8715 ⇄ PC :8710 (or automatic USB RNDIS detection)",
            font=FONT_MONO_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
        ).pack(anchor="w", pady=2)

        self._action_btn(
            self.usb_container,
            "Refresh USB Connection (ADB Reverse)",
            self._on_usb_mode_click,
            ACCENT_EMERALD_DARK,
            "#FFFFFF",
        ).pack(fill="x", pady=(10, 6))

        self.lbl_usb_status = tk.Label(
            self.usb_container,
            text="Plug phone via USB and tap 'USB (0ms)' on your phone, or turn on USB Tethering.",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            wraplength=580,
            justify="left",
        )
        self.lbl_usb_status.pack(anchor="w")

        if self.daemon:
            self.entry_ip.insert(0, self.daemon.link_ip())
            self.entry_port.insert(0, str(self.daemon.config.tcp_port))
        else:
            self.entry_ip.insert(0, "192.168.100.21")
            self.entry_port.insert(0, "8710")

        return frame

    def _build_modules_tab(self, parent: tk.Widget) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG_ROOT)
        card = RoundedCard(frame, title="Peripheral Modules", subtitle="Toggle when phone is connected")
        card.pack(fill="both", expand=True)
        self._populate_module_grid(card.body, columns=1)
        self.lbl_device_status = tk.Label(
            card.body,
            text="Built-in drivers: Southbridge Camera (video) and Unitra Virtual Audio Cable (mic).",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            wraplength=580,
            justify="left",
        )
        self.lbl_device_status.pack(anchor="w", pady=(12, 0))
        return frame

    def _populate_module_grid(self, parent: tk.Widget, columns: int) -> None:
        valid_modules = [
            ("imu", "Air Mouse / Touchpad", "air_mouse"),
            ("camera", "Virtual Camera", "virtual_cam"),
            ("mic", "Studio Microphone", "studio_mic"),
            ("monitor", "Second Monitor", "monitor_stream"),
            ("clipboard", "Shared Clipboard", "clipboard_sync"),
        ]
        grid = tk.Frame(parent, bg=BG_SURFACE)
        grid.pack(fill="x")
        if columns == 2:
            grid.columnconfigure(0, weight=1, uniform="col")
            grid.columnconfigure(1, weight=1, uniform="col")

        for idx, (mod_key, mod_label, plugin_name) in enumerate(valid_modules):
            plugin = self.daemon.registry.plugins.get(plugin_name) if self.daemon else None
            initial = bool(plugin.enabled) if plugin else False
            if mod_key not in self.module_vars:
                self.module_vars[mod_key] = tk.BooleanVar(value=initial)
            cell = tk.Frame(
                grid,
                bg=BG_ELEVATED,
                highlightbackground=BORDER,
                highlightthickness=1,
                padx=12,
                pady=8,
            )
            if columns == 2:
                r, c = divmod(idx, 2)
                cell.grid(row=r, column=c, sticky="ew", padx=(0 if c == 0 else 4, 4 if c == 0 else 0), pady=3)
            else:
                cell.pack(fill="x", pady=4)

            tk.Label(
                cell,
                text=mod_label,
                font=("Segoe UI", 10),
                fg=TEXT_PRIMARY,
                bg=BG_ELEVATED,
            ).pack(side="left")

            sw = PillSwitch(
                cell,
                checked=initial,
                enabled=False,
                on_toggle=lambda state, k=mod_key: self._on_toggle_switch(k, state),
                bg_parent=BG_ELEVATED,
            )
            sw.pack(side="right")
            self.module_switches.setdefault(mod_key, []).append(sw)

    def _build_files_tab(self, parent: tk.Widget) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG_ROOT)

        files_card = RoundedCard(frame, title="File Transfer", subtitle="Bidirectional LAN sync")
        files_card.pack(fill="x")

        received_dir = Path.home() / "Downloads" / "Southbridge" / "received"
        outbox_dir = Path.home() / "Downloads" / "Southbridge" / "outbox"

        tk.Label(
            files_card.body,
            text=f"Phone → PC saved folder:\n{received_dir}",
            font=FONT_MONO_SMALL,
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
            justify="left",
        ).pack(anchor="w", pady=(0, 8))
        tk.Label(
            files_card.body,
            text=f"PC → Phone outbox folder (auto-pushed):\n{outbox_dir}",
            font=FONT_MONO_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            justify="left",
        ).pack(anchor="w", pady=(0, 10))

        btn_row = tk.Frame(files_card.body, bg=BG_SURFACE)
        btn_row.pack(fill="x")
        self._action_btn(
            btn_row,
            "Open Received Folder",
            lambda: self._open_folder(received_dir),
            BG_ELEVATED,
            TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 8))
        self._action_btn(
            btn_row,
            "Open Outbox Folder",
            lambda: self._open_folder(outbox_dir),
            ACCENT_CYAN_DARK,
            "#FFFFFF",
        ).pack(side="left")

        startup_card = RoundedCard(frame, title="Windows Startup", subtitle="Tray background host")
        startup_card.pack(fill="x", pady=(10, 0))
        shortcut_exists = bool(_startup_shortcut() and _startup_shortcut().exists())
        if self.var_startup is None:
            self.var_startup = tk.BooleanVar(value=shortcut_exists)

        st_row = tk.Frame(startup_card.body, bg=BG_SURFACE)
        st_row.pack(fill="x")
        tk.Label(
            st_row,
            text="Start Southbridge quietly in tray when signing in to Windows",
            font=FONT_UI,
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
        ).pack(side="left")
        sw_files_st = PillSwitch(
            st_row,
            checked=shortcut_exists,
            enabled=True,
            on_toggle=lambda state: self._on_toggle_startup(state),
            bg_parent=BG_SURFACE,
        )
        sw_files_st.pack(side="right")
        self.startup_switches.append(sw_files_st)

        lbl_files_st = tk.Label(
            startup_card.body,
            text="",
            font=FONT_SMALL,
            fg=TEXT_MUTED,
            bg=BG_SURFACE,
            justify="left",
        )
        lbl_files_st.pack(anchor="w", pady=(8, 0))
        self.startup_labels.append(lbl_files_st)
        self._refresh_startup_label()
        return frame

    def _build_system_tab(self, parent: tk.Widget) -> tk.Frame:
        frame = tk.Frame(parent, bg=BG_ROOT)
        card = RoundedCard(frame, title="System & Diagnostics", subtitle="Runtime & logs")
        card.pack(fill="both", expand=True)

        self.lbl_sys_info = tk.Label(
            card.body,
            text="Loading daemon diagnostics...",
            font=FONT_MONO_SMALL,
            fg=TEXT_PRIMARY,
            bg=BG_SURFACE,
            justify="left",
        )
        self.lbl_sys_info.pack(anchor="w", pady=(0, 12))

        from .config import config_dir

        log_dir = config_dir() / "logs"
        btn_row = tk.Frame(card.body, bg=BG_SURFACE)
        btn_row.pack(fill="x")
        self._action_btn(
            btn_row,
            "Open Logs Folder",
            lambda: self._open_folder(log_dir),
            BG_ELEVATED,
            TEXT_PRIMARY,
        ).pack(side="left", padx=(0, 8))
        self._action_btn(
            btn_row,
            "Open Config Folder",
            lambda: self._open_folder(config_dir()),
            BG_ELEVATED,
            TEXT_PRIMARY,
        ).pack(side="left")
        return frame

    @staticmethod
    def _action_btn(parent: tk.Widget, text: str, cmd, bg: str, fg: str) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            font=("Segoe UI", 9, "bold"),
            bg=bg,
            fg=fg,
            activebackground=BORDER if bg == BG_ELEVATED else bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=12,
            pady=6,
            cursor="hand2",
            command=cmd,
        )

    @staticmethod
    def _open_folder(path: Path) -> None:
        with contextlib.suppress(OSError):
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(path))

    def show(self) -> None:
        self._commands.put("show")

    def hide(self) -> None:
        self._commands.put("hide")

    def _hide_on_tk_thread(self) -> None:
        if self.root:
            self.root.withdraw()
            self._is_visible = False

    def _start_bg_poller(self) -> None:
        if self._bg_thread is not None and self._bg_thread.is_alive():
            return
        self._bg_stop.clear()
        self._bg_wake.set()
        self._bg_thread = threading.Thread(
            target=self._bg_poll_worker,
            daemon=True,
            name="southbridge-gui-poller",
        )
        self._bg_thread.start()

    def _bg_poll_worker(self) -> None:
        from .platform_io.audio_sink import probe_windows_mic_backend
        from .platform_io.camera_sink import is_southbridge_camera_registered
        from .platform_io.unitra_mic import inspect_unitra_status
        from .plugins.telemetry_hud import _cpu_stats, _gpu_stats
        from .usb_tunnel import find_usb_tether_info, list_adb_devices

        last_net_probe = 0.0
        cached_adapters: list[dict[str, str]] = []
        cached_link_ip = ""
        cached_tether = None
        cached_adb: list[str] = []
        cached_mic_driver: dict[str, str] = {"backend": "none", "render_device": "", "capture_device": ""}
        cached_unitra: dict[str, Any] = {}
        cached_cam_reg = False
        force_net_probe = True
        while not self._bg_stop.is_set():
            if not self._is_visible:
                self._bg_wake.wait(timeout=2.0)
                self._bg_wake.clear()
                force_net_probe = True
                continue
            now = time.monotonic()
            if force_net_probe or now - last_net_probe >= 5.0:
                force_net_probe = False
                last_net_probe = now
                with contextlib.suppress(Exception):
                    cached_adapters = get_local_ipv4_list()
                if self.daemon is not None:
                    with contextlib.suppress(Exception):
                        cached_link_ip = self.daemon.link_ip()
                with contextlib.suppress(Exception):
                    cached_tether = find_usb_tether_info()
                if self.connection_mode == "usb" and cached_tether is None:
                    with contextlib.suppress(Exception):
                        cached_adb = list_adb_devices()
                else:
                    cached_adb = []
                with contextlib.suppress(Exception):
                    cached_mic_driver = probe_windows_mic_backend()
                if os.name == "nt":
                    with contextlib.suppress(Exception):
                        cached_unitra = inspect_unitra_status()
                    with contextlib.suppress(Exception):
                        cached_cam_reg = is_southbridge_camera_registered()

            cpu = None
            gpu = None
            if self.daemon is not None:
                telemetry = self.daemon.registry.plugins.get("telemetry_hud")
                latest = getattr(telemetry, "last_payload", None) or {}
                ts_ms = latest.get("ts")
                if isinstance(ts_ms, (int, float)) and time.time() * 1000.0 - ts_ms < 3000.0:
                    cpu = {
                        "cpu_u": float(latest.get("cpu_u", 0.0)),
                        "cpu_t": latest.get("cpu_t"),
                        "mem_u": float(latest.get("mem_u", 0.0)),
                    }
                    gpu = {
                        "gpu_u": float(latest.get("gpu_u", 0.0)),
                        "gpu_t": latest.get("gpu_t"),
                    }
            if cpu is None:
                with contextlib.suppress(Exception):
                    cpu = _cpu_stats()
            if gpu is None:
                with contextlib.suppress(Exception):
                    gpu = _gpu_stats()

            self._bg_snapshot = {
                "adapters": cached_adapters,
                "link_ip": cached_link_ip,
                "tether": cached_tether,
                "adb_devs": cached_adb,
                "cpu": cpu or {"cpu_u": 0.0, "cpu_t": None, "mem_u": 0.0},
                "gpu": gpu or {"gpu_u": 0.0, "gpu_t": None},
                "mic_driver": cached_mic_driver,
                "unitra": cached_unitra,
                "cam_registered": cached_cam_reg,
            }
            if self._bg_wake.wait(timeout=1.5):
                force_net_probe = True
            self._bg_wake.clear()

    def _wake_on_tk_thread(self) -> None:
        if not self.root:
            return
        self.root.deiconify()
        self.root.lift()
        with contextlib.suppress(tk.TclError):
            self.root.attributes("-topmost", True)
            self.root.after(120, lambda: self.root and self.root.attributes("-topmost", False))
        self.root.focus_force()
        self._is_visible = True
        self._bg_wake.set()
        with contextlib.suppress(Exception):
            self._update_data()

    def _poll_loop(self) -> None:
        if self.root is None:
            return
        while not self._commands.empty():
            command = self._commands.get()
            if command == "show":
                self._wake_on_tk_thread()
            elif command == "hide":
                self._hide_on_tk_thread()
        self._drain_startup_results(schedule_next=False)
        while not self._apply_results.empty():
            with contextlib.suppress(Exception):
                self._apply_done(self._apply_results.get())
        if self._is_visible and self.root.state() != "withdrawn":
            with contextlib.suppress(Exception):
                self._update_data()
            interval = 1000
        else:
            interval = 400
        self._after_id = self.root.after(interval, self._poll_loop)

    def _update_data(self) -> None:
        if not self.daemon:
            return

        snap = self._bg_snapshot
        sess = self.daemon.control.primary()
        connected = sess is not None
        adapters = snap.get("adapters") or []
        link_ip = snap.get("link_ip") or (self.daemon.config.link_ip or "127.0.0.1")
        adapter_name = next((a["name"] for a in adapters if a["ip"] == link_ip), "LAN")
        if self.lbl_this_pc:
            port = self.daemon.config.tcp_port
            self.lbl_this_pc.config(text=f"This PC: {adapter_name} · {link_ip}:{port} ▾")

        tether_info = snap.get("tether")
        tether_phone_ip = tether_info["phone_ip"] if tether_info else ""
        is_usb_link = connected and (
            sess.host in ("127.0.0.1", "localhost")
            or (tether_phone_ip and sess.host == tether_phone_ip)
        )

        if self.connection_mode == "usb" and self.lbl_usb_device:
            if is_usb_link:
                self.lbl_usb_device.config(
                    text=f"USB Connected: {sess.host}:{sess.port} · 0ms Latency Active",
                    fg=ACCENT_EMERALD,
                )
            elif connected:
                self.lbl_usb_device.config(
                    text=f"Connected via Wi-Fi ({sess.host}). Tap 'USB (0ms)' on phone to switch.",
                    fg=ACCENT_AMBER,
                )
            elif tether_info:
                self.lbl_usb_device.config(
                    text=f"USB Tether '{tether_info['interface']}' ({tether_info['local_ip']}) ready",
                    fg=ACCENT_CYAN,
                )
            else:
                devs = snap.get("adb_devs") or []
                if devs:
                    self.lbl_usb_device.config(
                        text=f"ADB Device Detected ({devs[0]}) · Port 8710 ⇄ 8715",
                        fg=ACCENT_CYAN,
                    )
                else:
                    self.lbl_usb_device.config(
                        text="No USB cable connection detected. Plug USB or enable USB Tethering.",
                        fg=ACCENT_ROSE,
                    )

        accent = ACCENT_EMERALD if is_usb_link else (ACCENT_CYAN if connected else ACCENT_AMBER)
        if self._hero_card and self._hero_card.accent_bar:
            self._hero_card.accent_bar.config(bg=accent)
        if self.lbl_hero_dot:
            self.lbl_hero_dot.config(fg=accent)

        if self.lbl_net_metrics:
            stats = (
                getattr(sess, "link_stats", None) if sess is not None else snap.get("link_stats")
            )
            badge_text, badge_color = _format_link_metrics(stats, connected, is_usb_link)
            self.lbl_net_metrics.config(text=badge_text, fg=badge_color)

        if connected:
            link_type = "USB 0ms" if is_usb_link else "Wi-Fi LAN"
            if self.lbl_link:
                self.lbl_link.config(
                    text=f"Connected ({link_type}) · {sess.name} at {sess.host}:{sess.port}",
                    fg=TEXT_PRIMARY,
                )
            if self.lbl_pair:
                self.lbl_pair.config(
                    text="ENCRYPTED ✓" if sess.session_key else "UNENCRYPTED",
                    fg=ACCENT_EMERALD if sess.session_key else ACCENT_AMBER,
                )
            if self.lbl_overview_link:
                self.lbl_overview_link.config(
                    text=(
                        f"Active session with {sess.name} ({sess.host}) over {link_type}. "
                        "All enabled modules are live."
                    ),
                    fg=TEXT_PRIMARY,
                )
        else:
            cfg = self.daemon.config
            if self.lbl_link:
                self.lbl_link.config(
                    text=f"Listening · {adapter_name} ({link_ip}:{cfg.tcp_port})",
                    fg=TEXT_MUTED,
                )
            if self.lbl_pair:
                self.lbl_pair.config(
                    text=f"{len(cfg.peers)} PAIRED",
                    fg=TEXT_MUTED,
                )
            if self.lbl_overview_link:
                self.lbl_overview_link.config(
                    text=(
                        f"Listening on {adapter_name} ({link_ip}:{cfg.tcp_port}). "
                        "Open Southbridge on your phone to auto-connect."
                    ),
                    fg=TEXT_MUTED,
                )

        module_plugins = {
            "imu": "air_mouse",
            "camera": "virtual_cam",
            "mic": "studio_mic",
            "monitor": "monitor_stream",
            "clipboard": "clipboard_sync",
        }
        for mod_key, switches in self.module_switches.items():
            plugin_name = module_plugins.get(mod_key, mod_key)
            plugin = self.daemon.registry.plugins.get(plugin_name)
            val = bool(plugin.enabled) if plugin else False
            if mod_key in self.module_vars:
                self.module_vars[mod_key].set(val)
            for sw in switches:
                sw.set_state(checked=val, enabled=connected)

        if os.name == "nt":
            camera = self.daemon.registry.plugins.get("virtual_cam")
            mic = self.daemon.registry.plugins.get("studio_mic")
            camera_ready = getattr(getattr(camera, "_sink", None), "kind", "none")
            mic_ready = getattr(getattr(mic, "_sink", None), "kind", "none")
            mic_driver = snap.get("mic_driver") or {}
            unitra = snap.get("unitra") or {}
            backend = mic_driver.get("backend", "none")
            capture_name = mic_driver.get("capture_device", "")
            camera_text = (
                "Southbridge Camera streaming"
                if camera_ready != "none"
                else (
                    "Southbridge Camera ready"
                    if snap.get("cam_registered")
                    else "setup required"
                )
            )
            unitra_ready = (
                mic_ready == "unitra-virtual-mic"
                or backend == "unitra"
                or bool(unitra.get("devnode_healthy"))
            )
            if unitra_ready:
                cap = capture_name or "Microphone Array (Unitra Virtual Audio Cable)"
                mic_text = f"Unitra ready ('{cap}')"
            else:
                mic_text = "driver missing (re-run Southbridge Setup)"
            drv = f"Windows drivers · Camera: {camera_text} · Mic: {mic_text}"
            if self.lbl_device_status:
                self.lbl_device_status.config(text=drv)
            if self.lbl_overview_devices:
                self.lbl_overview_devices.config(text=drv)

        cpu = snap.get("cpu") or {"cpu_u": 0.0, "cpu_t": None, "mem_u": 0.0}
        gpu = snap.get("gpu") or {"gpu_u": 0.0, "gpu_t": None}
        cpu_temp = cpu.get("cpu_t")
        gpu_temp = gpu.get("gpu_t")
        if self.cpu_bar:
            self.cpu_bar.update_metric(
                cpu.get("cpu_u", 0.0),
                f"{cpu_temp:.0f}°C" if cpu_temp is not None else "N/A",
            )
        if self.gpu_bar:
            self.gpu_bar.update_metric(
                gpu.get("gpu_u", 0.0),
                f"{gpu_temp:.0f}°C" if gpu_temp is not None else "N/A",
            )
        if self.mem_bar:
            self.mem_bar.update_metric(cpu.get("mem_u", 0.0), "RAM")

        if self.lbl_sys_info and self._active_tab == "system":
            cfg = self.daemon.config
            nic_lines = ", ".join(f"{a['name']}={a['ip']}" for a in adapters) or "none"
            self.lbl_sys_info.config(
                text=(
                    f"TCP Control : 0.0.0.0:{cfg.tcp_port}\n"
                    f"UDP Stream  : 0.0.0.0:{cfg.udp_port} "
                    f"(rx={self.daemon.udp.rx_frames if self.daemon.udp else 0})\n"
                    f"Admin Port  : 127.0.0.1:{cfg.admin_port}\n"
                    f"LAN NICs    : {nic_lines}\n"
                    f"Paired IDs  : {len(cfg.peers)}"
                )
            )

    def _on_apply_click(self) -> None:
        if not self.daemon or not self.entry_ip or not self.entry_port:
            return
        loop = getattr(self.daemon, "loop", None)
        if not loop or not loop.is_running():
            if self.lbl_apply:
                self.lbl_apply.config(text="error: daemon event loop is unavailable.", fg=ACCENT_ROSE)
            return
        ip = self.entry_ip.get().strip()
        port = self.entry_port.get().strip()
        if self.btn_apply:
            self.btn_apply.config(state=tk.DISABLED)
        if self.lbl_apply:
            self.lbl_apply.config(text="Applying link address...", fg=ACCENT_AMBER)

        def _run() -> None:
            try:
                fut = asyncio.run_coroutine_threadsafe(self.daemon.apply_link(ip, port), loop)
                message = fut.result(timeout=20)
            except Exception as exc:
                message = f"error: {exc}"
            self._apply_results.put(message)
            self._bg_wake.set()

        threading.Thread(target=_run, daemon=True, name="southbridge-apply-link").start()

    def _apply_done(self, message: str) -> None:
        if self.btn_apply:
            self.btn_apply.config(state=tk.NORMAL)
        failed = message.startswith("error:")
        if self.lbl_apply:
            self.lbl_apply.config(text=message, fg=ACCENT_ROSE if failed else ACCENT_EMERALD)
        if not failed and self.daemon and self.entry_ip and self.entry_port:
            self.entry_ip.delete(0, tk.END)
            self.entry_ip.insert(0, self.daemon.link_ip())
            self.entry_port.delete(0, tk.END)
            self.entry_port.insert(0, str(self.daemon.config.tcp_port))

    def _set_mode(self, mode: str) -> None:
        self.connection_mode = mode
        if mode == "wifi":
            if self.btn_mode_wifi:
                self.btn_mode_wifi.config(bg=ACCENT_CYAN_DARK, fg="#FFFFFF")
            if self.btn_mode_usb:
                self.btn_mode_usb.config(bg=BG_INPUT, fg=TEXT_MUTED)
            if self.usb_container:
                self.usb_container.pack_forget()
            if self.wifi_container:
                self.wifi_container.pack(fill="x")
        else:
            if self.btn_mode_usb:
                self.btn_mode_usb.config(bg=ACCENT_EMERALD_DARK, fg="#FFFFFF")
            if self.btn_mode_wifi:
                self.btn_mode_wifi.config(bg=BG_INPUT, fg=TEXT_MUTED)
            if self.wifi_container:
                self.wifi_container.pack_forget()
            if self.usb_container:
                self.usb_container.pack(fill="x")
            self._on_usb_mode_click()

    def _show_ip_menu(self, anchor_widget: Any = None) -> None:
        if self.root is None:
            return
        adapters = get_local_ipv4_list()
        if not adapters:
            return
        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_SURFACE,
            fg=TEXT_PRIMARY,
            activebackground=ACCENT_CYAN_DARK,
            activeforeground="#FFFFFF",
            font=FONT_SMALL,
        )
        menu.add_command(label="Select Local PC Adapter:", state="disabled")
        menu.add_separator()
        for item in adapters:
            label = f"{item['name']}: {item['ip']}"
            ip_val = item["ip"]
            menu.add_command(
                label=f"  {label}  ",
                command=lambda val=ip_val: self._select_local_ip(val),
            )

        if anchor_widget and hasattr(anchor_widget, "winfo_rootx"):
            x = anchor_widget.winfo_rootx()
            y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height()
        else:
            x = self.root.winfo_pointerx()
            y = self.root.winfo_pointery()
        menu.post(x, y)

    def _select_local_ip(self, ip: str) -> None:
        if self.entry_ip:
            self.entry_ip.delete(0, tk.END)
            self.entry_ip.insert(0, ip)
        self._on_apply_click()

    def _on_usb_mode_click(self) -> None:
        from .usb_tunnel import list_adb_devices, reverse_ports

        devices = list_adb_devices()
        port_str = self.entry_port.get().strip() if self.entry_port else "8710"
        port = int(port_str or "8710")
        ok, msg = reverse_ports(port)
        if ok:
            dev_str = f" ({devices[0]})" if devices else ""
            msg_text = f"USB Mode ready{dev_str}! Tap 'USB (0ms)' on your phone."
            if self.lbl_usb_status:
                self.lbl_usb_status.config(text=msg_text, fg=ACCENT_EMERALD)
            if self.lbl_usb_device:
                self.lbl_usb_device.config(
                    text=f"ADB device: {devices[0] if devices else 'Android'} · Port {port} ⇄ 8715",
                    fg=ACCENT_CYAN,
                )
            if self.lbl_apply:
                self.lbl_apply.config(text=msg_text, fg=ACCENT_EMERALD)
        else:
            msg_text = f"USB Mode: {msg}. Ensure phone USB debugging or USB Tethering is active."
            if self.lbl_usb_status:
                self.lbl_usb_status.config(text=msg_text, fg=ACCENT_ROSE)
            if self.lbl_apply:
                self.lbl_apply.config(text=msg_text, fg=ACCENT_ROSE)

    def _on_toggle_switch(self, name: str, enabled: bool) -> None:
        if not self.daemon:
            return
        try:
            loop = getattr(self.daemon, "loop", None)
            if not loop or not loop.is_running() or self.daemon.control.primary() is None:
                raise RuntimeError("connect the phone before changing module settings")
            asyncio.run_coroutine_threadsafe(self.daemon.set_module(name, enabled), loop).result(timeout=5)
        except Exception as exc:
            for sw in self.module_switches.get(name, []):
                sw.set_state(checked=not enabled, enabled=bool(self.daemon.control.primary()))
            if self.lbl_link:
                self.lbl_link.config(text=f"Module change failed: {exc}", fg=ACCENT_ROSE)

    @staticmethod
    def _apply_window_icon(root: tk.Tk) -> None:
        base = (
            Path(getattr(sys, "_MEIPASS", "")) / "southbridged" / "assets"
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent / "assets"
        )
        ico = base / "southbridge.ico"
        png = base / "southbridge_tray.png"
        if ico.is_file():
            with contextlib.suppress(Exception):
                root.iconbitmap(default=str(ico))
        if png.is_file():
            with contextlib.suppress(Exception):
                photo = tk.PhotoImage(file=str(png))
                root.iconphoto(True, photo)
                root._sb_icon_ref = photo  # keep PhotoImage alive

    def _refresh_startup_label(self) -> None:
        if not self.var_startup:
            return
        if self.var_startup.get():
            text = "Starts quietly in the system tray when you sign in."
            color = TEXT_MUTED
        else:
            text = "Off — start Southbridge manually when needed."
            color = TEXT_DIM
        for lbl in self.startup_labels:
            lbl.config(text=text, fg=color)

    def _on_toggle_startup(self, enabled: bool) -> None:
        self._startup_seq += 1
        seq = self._startup_seq
        self._startup_busy = True
        if self.var_startup:
            self.var_startup.set(enabled)
        for sw in self.startup_switches:
            sw.set_state(checked=enabled, enabled=False)
        for lbl in self.startup_labels:
            lbl.config(
                text="Updating Windows startup..." if enabled else "Removing startup shortcut...",
                fg=ACCENT_AMBER,
            )

        def _worker() -> None:
            message = _set_startup(enabled)
            # Only enqueue from worker thread; calling root.after() off the Tk thread
            # invokes Tcl createcommand on the wrong thread.
            self._startup_results.put((seq, enabled, message))

        threading.Thread(target=_worker, daemon=True, name="southbridge-startup").start()
        if self.root is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after(25, lambda: self._drain_startup_results(schedule_next=True))

    def _drain_startup_results(self, *, schedule_next: bool = False) -> None:
        while not self._startup_results.empty():
            seq, enabled, message = self._startup_results.get()
            if seq != self._startup_seq:
                continue
            self._startup_busy = False
            self._finish_toggle_startup(enabled, message)
        if schedule_next and self._startup_busy and self.root is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after(25, lambda: self._drain_startup_results(schedule_next=True))

    def _finish_toggle_startup(self, enabled: bool, message: str) -> None:
        failed = message.startswith("error:")
        effective = not enabled if failed else enabled
        if self.var_startup:
            self.var_startup.set(effective)
        for sw in self.startup_switches:
            sw.set_state(checked=effective, enabled=True)
        for lbl in self.startup_labels:
            lbl.config(
                text=message,
                fg=ACCENT_ROSE if failed else (TEXT_MUTED if enabled else TEXT_DIM),
            )


_gui_instance: SouthbridgeGUI | None = None
_gui_thread: threading.Thread | None = None


def open_gui(daemon: Any = None) -> SouthbridgeGUI:
    global _gui_instance, _gui_thread
    if _gui_instance is None or _gui_thread is None or not _gui_thread.is_alive():
        _gui_instance = SouthbridgeGUI(daemon=daemon)
        _gui_thread = threading.Thread(target=_gui_instance.start, daemon=True, name="southbridge-gui")
        _gui_thread.start()
    else:
        _gui_instance.show()
    return _gui_instance

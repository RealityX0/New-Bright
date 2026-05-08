#!/usr/bin/env python3
"""
New Bright — Monitor Brightness Controller
==========================================
X11 + Wayland
Version 3.3.0

Features
--------
• Up to 6 monitors with brightness sliders in a panel-anchored popup
• Two hotkey modes (switchable from the menu):
    Listener      — hold combo for smooth 2% repeating steps (hold-repeat)
    GlobalHotKeys — single fire combo at 4% per press
      Combos are fully configurable — any modifier keys or none
      (note: GlobalHotKeys may not capture keys from fullscreen / video)
• Configurable shortcut keys via menu dialog
• Autostart toggle in tray menu
• Appears in the Dash as an installed application
• Brightness persisted across reboots
• X11    : xrandr software gamma
• Wayland: ddcutil (DDC/CI) or /sys/class/backlight

Patches applied
---------------
  #3  Lock file in /tmp/$USER/    (not world-writable /tmp root)
  #6  ddcutil async busy guard    (skip if previous command still running)
  #7  Slider 30 ms debounce       (coalesces rapid drag events)
"""

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")

try:
    gi.require_version("AppIndicator3", "0.1")
    from gi.repository import AppIndicator3
    HAS_APPINDICATOR = True
except (ValueError, ImportError):
    try:
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3 as AppIndicator3
        HAS_APPINDICATOR = True
    except (ValueError, ImportError):
        HAS_APPINDICATOR = False

from gi.repository import Gtk, Gdk, GLib

import fcntl
import os
import re
import sys
import json
import threading
import subprocess
from pathlib import Path
from typing import Optional

# ── pynput: try the app's private venv first, then fall back to system ─────────
_THIS_DIR = Path(__file__).parent.resolve()
_VENV_SITE = _THIS_DIR / "venv" / "lib"
if _VENV_SITE.exists():
    import glob as _glob
    for _sp in sorted(_glob.glob(str(_VENV_SITE / "python3*" / "site-packages"))):
        if _sp not in sys.path:
            sys.path.insert(0, _sp)

try:
    from pynput import keyboard as pynput_keyboard
    HAS_PYNPUT = True
except ImportError:
    HAS_PYNPUT = False


# ─── Constants ────────────────────────────────────────────────────────────────

VERSION        = "3.3.0"
APP_ID         = "new-bright"
DISPLAY_SERVER = "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"

# Step sizes are stored in config (integers, 1-25 %) and read at runtime.
# These are only used as absolute fallbacks before config is loaded.
_DEFAULT_STEP_LISTENER = 2   # %
_DEFAULT_STEP_HOTKEYS  = 4   # %
MIN_BR        = 0.10
MAX_BR        = 1.00

CONFIG_DIR  = Path.home() / ".config" / APP_ID
CONFIG_FILE = CONFIG_DIR / "settings.json"

# AppIndicator3 in Unity renders SVGs as template images (recolours all opaque
# pixels to the panel foreground colour), stripping any fill colour.
# Fix: generate a PNG from the SVG using cairo/rsvg at startup — PNG pixels
# are blitted as-is and preserve the amber colour.
#
# new_with_path requires a freedesktop icon-theme tree:
#   ICON_THEME_DIR/
#     hicolor/
#       scalable/apps/new-bright.svg   (popup / status icon)
#       22x22/apps/new-bright.png      (panel indicator — true colour)
#       48x48/apps/new-bright.png      (dash)

def _find_source_svg() -> Optional[Path]:
    """Locate new-bright.svg regardless of where the script is run from."""
    candidates = [
        _THIS_DIR / "new-bright.svg",
        _THIS_DIR / "icons" / "hicolor" / "scalable" / "apps" / "new-bright.svg",
        Path.home() / ".local" / "share" / "new-bright" / "icons" /
            "hicolor" / "scalable" / "apps" / "new-bright.svg",
    ]
    return next((p for p in candidates if p.exists()), None)

ICON_THEME_DIR = Path.home() / ".local" / "share" / "new-bright" / "icons"
ICON_NAME      = "new-bright"

AUTOSTART_FILE = Path.home() / ".config" / "autostart" / "new-bright.desktop"

# Patch #3 — lock in per-user /tmp subdir
_LOCK_DIR = Path(f"/tmp/{os.environ.get('USER', 'newbright')}")
LOCK_FILE = _LOCK_DIR / "new-bright.lock"

# Repeat tuning (Listener mode)
REPEAT_DELAY_MS    = 400
REPEAT_INTERVAL_MS = 80

# Patch #7 — slider debounce
SLIDER_DEBOUNCE_MS = 30

# Unity panel height in pixels (popup is positioned just below it)
PANEL_HEIGHT = 28


# ─── Config ───────────────────────────────────────────────────────────────────

DEFAULT_CONFIG: dict = {
    "monitors":      {},
    "hotkey_mode":   "listener",
    "key_decrease":  "<ctrl>+,",
    "key_increase":  "<ctrl>+.",
    "step_listener": 2,   # % per step in hold-to-repeat mode  (1–25)
    "step_hotkeys":  4,   # % per step in fire-once mode        (1–25)
}


def load_config() -> dict:
    try:
        data = json.loads(CONFIG_FILE.read_text())
        cfg  = {**DEFAULT_CONFIG, **data}
        # Migrate bare key values from installs before v3.3.0.
        # Old format stored just "," or "." — upgrade to full combo strings.
        for key in ("key_decrease", "key_increase"):
            val = cfg[key]
            if val and not any(val.startswith(m) for m in
                               ("<ctrl>", "<shift>", "<alt>", "<super>",
                                "f1","f2","f3","f4","f5","f6","f7","f8",
                                "f9","f10","f11","f12","<")):
                cfg[key] = f"<ctrl>+{val}"
        return cfg
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(monitors: list, cfg: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        out = dict(cfg)
        out["monitors"] = {m.name: round(m.brightness, 4) for m in monitors}
        CONFIG_FILE.write_text(json.dumps(out, indent=2))
    except Exception as exc:
        print(f"[config] save failed: {exc}", file=sys.stderr)


# ─── Autostart helpers ────────────────────────────────────────────────────────

def autostart_enabled() -> bool:
    """Return True if the autostart .desktop file exists and is enabled."""
    if not AUTOSTART_FILE.exists():
        return False
    for line in AUTOSTART_FILE.read_text().splitlines():
        if line.strip().startswith("X-GNOME-Autostart-enabled"):
            return "true" in line.lower()
    return True   # key absent → enabled by default


def set_autostart(enabled: bool) -> None:
    """Toggle X-GNOME-Autostart-enabled in the autostart .desktop file."""
    if not AUTOSTART_FILE.exists():
        return
    lines = AUTOSTART_FILE.read_text().splitlines()
    new_lines = []
    found = False
    for line in lines:
        if line.strip().startswith("X-GNOME-Autostart-enabled"):
            new_lines.append(f"X-GNOME-Autostart-enabled={'true' if enabled else 'false'}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        new_lines.append(f"X-GNOME-Autostart-enabled={'true' if enabled else 'false'}")
    AUTOSTART_FILE.write_text("\n".join(new_lines) + "\n")


# ─── Monitor ──────────────────────────────────────────────────────────────────

class Monitor:
    def __init__(
        self,
        name: str,
        label: str = "",
        x: int = 0, y: int = 0,
        w: int = 0, h: int = 0,
        brightness: float = 1.0,
        ddcutil_id: Optional[int] = None,
        backlight_dir: Optional[Path] = None,
    ):
        self.name          = name
        self.label         = label or name
        self.x = x;  self.y = y
        self.w = w;  self.h = h
        self.brightness    = float(brightness)
        self.ddcutil_id    = ddcutil_id
        self.backlight_dir = backlight_dir

        # Popup UI handles
        self.slider: Optional[Gtk.Scale]    = None
        self._slider_hid: Optional[int]     = None
        self.pct_label: Optional[Gtk.Label] = None

        # Patch #6 — ddcutil guard
        self._ddcutil_busy = False
        # Patch #7 — debounce
        self._slider_timer: Optional[int]   = None

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def set_brightness(self, value: float) -> None:
        self.brightness = max(MIN_BR, min(MAX_BR, float(value)))
        _apply_brightness(self)

    def pct(self) -> int:
        return round(self.brightness * 100)

    def __repr__(self) -> str:
        return f"Monitor({self.name!r}, {self.pct()}%)"


# ─── Brightness backend ───────────────────────────────────────────────────────

def _apply_brightness(m: Monitor) -> None:
    val = m.brightness

    if DISPLAY_SERVER == "x11":
        subprocess.Popen(
            ["xrandr", "--output", m.name, "--brightness", f"{val:.4f}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return

    # Wayland — DDC/CI (Patch #6: skip if previous still running)
    if m.ddcutil_id is not None:
        if m._ddcutil_busy:
            return
        m._ddcutil_busy = True
        pct = int(val * 100)
        def _run(mon=m, p=pct):
            try:
                subprocess.run(
                    ["ddcutil", "--display", str(mon.ddcutil_id),
                     "setvcp", "10", str(p)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=3,
                )
            except Exception as exc:
                print(f"[ddcutil] {mon.name}: {exc}", file=sys.stderr)
            finally:
                mon._ddcutil_busy = False
        threading.Thread(target=_run, daemon=True).start()
        return

    # Wayland — /sys/class/backlight
    if m.backlight_dir and m.backlight_dir.exists():
        try:
            max_val = int((m.backlight_dir / "max_brightness").read_text().strip())
            (m.backlight_dir / "brightness").write_text(str(max(1, int(val * max_val))))
        except Exception as exc:
            print(f"[backlight] {m.name}: {exc}", file=sys.stderr)
        return

    print(f"[warning] no brightness method for {m.name!r}", file=sys.stderr)


# ─── Monitor detection ────────────────────────────────────────────────────────

def detect_monitors() -> list:
    return (_detect_xrandr() if DISPLAY_SERVER == "x11" else _detect_wayland())[:6]


def _detect_xrandr() -> list:
    try:
        raw = subprocess.check_output(
            ["xrandr", "--query"], text=True,
            stderr=subprocess.DEVNULL, timeout=5,
        )
    except Exception as exc:
        print(f"[xrandr] {exc}", file=sys.stderr)
        return []
    monitors = []
    for line in raw.splitlines():
        m = re.match(
            r"^(\S+)\s+connected\s+(?:primary\s+)?(\d+)x(\d+)\+(\d+)\+(\d+)", line
        )
        if m:
            monitors.append(Monitor(
                name=m.group(1),
                w=int(m.group(2)), h=int(m.group(3)),
                x=int(m.group(4)), y=int(m.group(5)),
            ))
        elif re.match(r"^\S+\s+connected\s*$", line):
            monitors.append(Monitor(name=line.split()[0]))
    return monitors


def _detect_wayland() -> list:
    monitors = []
    try:
        raw = subprocess.check_output(
            ["wlr-randr"], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        for line in raw.splitlines():
            if line and not line[0].isspace():
                name = line.split()[0]
                if name:
                    monitors.append(Monitor(name=name))
        if monitors:
            return monitors
    except Exception:
        pass
    try:
        raw = subprocess.check_output(
            ["ddcutil", "detect", "--brief"],
            text=True, stderr=subprocess.DEVNULL, timeout=10,
        )
        for line in raw.splitlines():
            m = re.match(r"^Display\s+(\d+)", line)
            if m:
                did = int(m.group(1))
                monitors.append(Monitor(
                    name=f"Display-{did}", label=f"Display {did}", ddcutil_id=did
                ))
        if monitors:
            return monitors
    except Exception:
        pass
    bl_root = Path("/sys/class/backlight")
    if bl_root.exists():
        for entry in sorted(bl_root.iterdir()):
            monitors.append(Monitor(name=entry.name, backlight_dir=entry))
    return monitors


# ─── Mouse / geometry ─────────────────────────────────────────────────────────

def mouse_position() -> tuple:
    if DISPLAY_SERVER == "x11":
        try:
            raw = subprocess.check_output(
                ["xdotool", "getmouselocation"],
                text=True, stderr=subprocess.DEVNULL, timeout=2,
            )
            return (
                int(re.search(r"x:(\d+)", raw).group(1)),
                int(re.search(r"y:(\d+)", raw).group(1)),
            )
        except Exception:
            pass
    display = Gdk.Display.get_default()
    if display:
        _, x, y = display.get_default_seat().get_pointer().get_position()
        return x, y
    return 0, 0


def monitor_under_cursor(monitors: list) -> Optional[Monitor]:
    if not monitors:
        return None
    px, py = mouse_position()
    for m in monitors:
        if m.contains(px, py):
            return m
    return monitors[0]


# ─── CSS ──────────────────────────────────────────────────────────────────────

_CSS_LOADED = False

def _load_css() -> None:
    global _CSS_LOADED
    if _CSS_LOADED:
        return
    _CSS_LOADED = True
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        #nb-popup {
            background-color: #1e1e1e;
            border: 1px solid #484848;
            border-radius: 8px;
        }
        #nb-popup label {
            color: #e8e8e8;
        }
        #nb-popup .nb-title {
            font-weight: bold;
            font-size: 13px;
            color: #F5A623;
        }
        #nb-popup .nb-mon-name {
            font-size: 14px;
            font-weight: bold;
            color: #e8e8e8;
        }
        #nb-popup .nb-pct {
            font-size: 13px;
            color: #aaaaaa;
            min-width: 40px;
        }
        #nb-popup .nb-close {
            background: transparent;
            border: none;
            color: #888888;
            font-size: 16px;
            font-weight: bold;
            padding: 0 2px;
            min-width: 26px;
            min-height: 26px;
            border-radius: 13px;
        }
        #nb-popup .nb-close:hover {
            background-color: #444444;
            color: #ffffff;
        }
        #nb-popup scale trough {
            background-color: #3a3a3a;
            min-height: 5px;
            border-radius: 3px;
        }
        #nb-popup scale highlight {
            background-color: #F5A623;
            border-radius: 3px;
        }
        #nb-popup scale slider {
            background-color: #ffffff;
            min-width: 14px;
            min-height: 14px;
            border-radius: 50%;
            border: 1px solid #aaaaaa;
        }
        #nb-popup separator {
            background-color: #383838;
            min-height: 1px;
        }
    """)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )


# ─── Application ─────────────────────────────────────────────────────────────

class NewBright:

    def __init__(self):
        _load_css()
        self.cfg      = load_config()
        self.monitors: list = []
        self._popup: Optional[Gtk.Window] = None
        self._hotkey_listener = None
        self._refresh_monitors()
        self._ensure_icon()
        self._build_indicator()
        self._start_hotkeys()

    # ── Icon ──────────────────────────────────────────────────────────────────

    def _ensure_icon(self) -> None:
        """
        Build the freedesktop icon-theme tree that AppIndicator3 expects:

          ICON_THEME_DIR/
            hicolor/
              scalable/apps/new-bright.svg   ← source; also used by the popup
              22x22/apps/new-bright.png       ← panel indicator (true colour)
              48x48/apps/new-bright.png       ← dash

        AppIndicator3/Unity recolours SVGs to the panel foreground colour
        (white on dark, black on light) — i.e. a monochrome mask.
        PNGs are blitted pixel-exact, preserving the amber fill.
        """
        svg_dest = ICON_THEME_DIR / "hicolor" / "scalable" / "apps" / "new-bright.svg"
        png22    = ICON_THEME_DIR / "hicolor" / "22x22"    / "apps" / "new-bright.png"
        png48    = ICON_THEME_DIR / "hicolor" / "48x48"    / "apps" / "new-bright.png"

        src_svg = _find_source_svg()
        if src_svg is None:
            print("[icon] new-bright.svg not found in any search path", file=sys.stderr)
            return

        # (Re)install SVG so updates propagate on reinstall
        try:
            svg_dest.parent.mkdir(parents=True, exist_ok=True)
            svg_dest.write_bytes(src_svg.read_bytes())
        except Exception as exc:
            print(f"[icon] SVG copy failed: {exc}", file=sys.stderr)

        # Only regenerate PNGs when the SVG is newer than existing PNGs
        if (png22.exists() and png48.exists() and
                png22.stat().st_mtime >= src_svg.stat().st_mtime):
            return

        self._render_pngs(src_svg, png22, png48)

    def _render_pngs(self, src_svg: Path, png22: Path, png48: Path) -> None:
        """Render SVG → PNG at 22 px and 48 px, amber colour preserved."""
        # Method 1: cairo + librsvg Python bindings (no extra shell tools needed)
        try:
            gi.require_version("Rsvg", "2.0")
            from gi.repository import Rsvg
            import cairo as _cairo

            handle = Rsvg.Handle.new_from_file(str(src_svg))
            try:
                _, src_w, src_h = handle.get_intrinsic_size_in_pixels()
                src_w = src_w or 24.0
                src_h = src_h or 24.0
            except AttributeError:
                dim = handle.get_dimensions()
                src_w, src_h = float(dim.width or 24), float(dim.height or 24)

            for size, dest in ((22, png22), (48, png48)):
                dest.parent.mkdir(parents=True, exist_ok=True)
                surface = _cairo.ImageSurface(_cairo.FORMAT_ARGB32, size, size)
                ctx = _cairo.Context(surface)
                ctx.scale(size / src_w, size / src_h)
                try:
                    vp = Rsvg.Rectangle()
                    vp.x, vp.y, vp.width, vp.height = 0.0, 0.0, src_w, src_h
                    handle.render_document(ctx, vp)
                except AttributeError:
                    handle.render_cairo(ctx)   # older librsvg
                surface.write_to_png(str(dest))
                print(f"[icon] rendered {size}px PNG → {dest}")
            return
        except Exception as exc:
            print(f"[icon] cairo/rsvg render failed: {exc}", file=sys.stderr)

        # Method 2: rsvg-convert shell fallback
        for size, dest in ((22, png22), (48, png48)):
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ["rsvg-convert", "-w", str(size), "-h", str(size),
                     "-o", str(dest), str(src_svg)],
                    check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                print(f"[icon] rsvg-convert {size}px → {dest}")
            except FileNotFoundError:
                print("[icon] rsvg-convert not found; install: sudo apt install librsvg2-bin",
                      file=sys.stderr)
                break
            except Exception as exc2:
                print(f"[icon] rsvg-convert {size}px failed: {exc2}", file=sys.stderr)

    # ── Indicator ─────────────────────────────────────────────────────────────

    def _build_indicator(self) -> None:
        if not HAS_APPINDICATOR:
            self._build_status_icon_fallback()
            return
        # Pass ICON_THEME_DIR (parent of hicolor/) as the theme path.
        # AppIndicator3 will find the 22x22 PNG under hicolor/22x22/apps/ and
        # render it pixel-exact — preserving the amber colour — instead of
        # recolouring the SVG template to the panel foreground colour.
        png22 = ICON_THEME_DIR / "hicolor" / "22x22" / "apps" / "new-bright.png"
        icon_name = "new-bright"
        self.indicator = AppIndicator3.Indicator.new_with_path(
            APP_ID,
            icon_name,
            AppIndicator3.IndicatorCategory.HARDWARE,
            str(ICON_THEME_DIR),
        )
        self.indicator.set_status(AppIndicator3.IndicatorStatus.ACTIVE)
        self.indicator.set_title("New Bright")
        self.indicator.set_menu(self._build_menu())

    def _build_status_icon_fallback(self) -> None:
        self._status_icon = Gtk.StatusIcon()
        # Prefer PNG (true colour), then SVG, then system fallback
        icon_candidates = [
            ICON_THEME_DIR / "hicolor" / "48x48" / "apps" / "new-bright.png",
            ICON_THEME_DIR / "hicolor" / "scalable" / "apps" / "new-bright.svg",
        ]
        icon_path = next((p for p in icon_candidates if p.exists()), None)
        if icon_path:
            self._status_icon.set_from_file(str(icon_path))
        else:
            self._status_icon.set_from_icon_name("display-brightness-symbolic")
        self._status_icon.set_tooltip_text("New Bright")
        self._status_icon.connect("activate",   lambda _: self._toggle_popup())
        self._status_icon.connect("popup-menu", self._on_status_icon_popup)

    def _on_status_icon_popup(self, icon, button, time) -> None:
        self._build_menu().popup(
            None, None, Gtk.StatusIcon.position_menu, icon, button, time
        )

    # ── Tray menu ─────────────────────────────────────────────────────────────

    def _build_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()
        mode  = self.cfg.get("hotkey_mode", "listener")
        sl    = self.cfg.get("step_listener", _DEFAULT_STEP_LISTENER)
        sh    = self.cfg.get("step_hotkeys",  _DEFAULT_STEP_HOTKEYS)
        dec   = self.cfg.get("key_decrease", "<ctrl>+,")
        inc   = self.cfg.get("key_increase", "<ctrl>+.")

        # Open brightness popup
        open_item = Gtk.MenuItem(label="☀  Adjust Brightness…")
        open_item.connect("activate", lambda _: self._toggle_popup())
        menu.append(open_item)

        menu.append(Gtk.SeparatorMenuItem())

        # ── Hotkey mode ───────────────────────────────────────────────────────
        if mode == "listener":
            mode_cur = f"⌨  Mode: Hold-repeat  ({sl}%)  ✓"
            mode_alt = f"Switch to: Fire-once  ({sh}%)"
        else:
            mode_cur = f"⌨  Mode: Fire-once  ({sh}%)  ✓"
            mode_alt = f"Switch to: Hold-repeat  ({sl}%)"

        mode_info = Gtk.MenuItem(label=mode_cur)
        mode_info.set_sensitive(False)
        menu.append(mode_info)

        # Warning directly under Fire-once label (either current or switch target)
        if mode == "globalhotkeys":
            fs_warn = Gtk.MenuItem(label="⚠  May miss keys in fullscreen")
            fs_warn.set_sensitive(False)
            menu.append(fs_warn)

        switch_item = Gtk.MenuItem(label=mode_alt)
        switch_item.connect("activate", self._toggle_hotkey_mode)
        menu.append(switch_item)

        # Warning under the switch target when listener is current mode
        if mode == "listener":
            fs_warn2 = Gtk.MenuItem(label="⚠  Fire-once may miss keys in fullscreen")
            fs_warn2.set_sensitive(False)
            menu.append(fs_warn2)

        menu.append(Gtk.SeparatorMenuItem())

        # ── Shortcut keys ─────────────────────────────────────────────────────
        keys_item = Gtk.MenuItem(label="⚙  Change Shortcut Keys")
        keys_item.connect("activate", lambda _: self._open_key_dialog())
        menu.append(keys_item)

        keys_info = Gtk.MenuItem(
            label=f"{dec}  ↓   {inc}  ↑"
        )
        keys_info.set_sensitive(False)
        menu.append(keys_info)

        # ── Step percentages ──────────────────────────────────────────────────
        steps_item = Gtk.MenuItem(label="⚙  Change Step Percentages")
        steps_item.connect("activate", lambda _: self._open_step_dialog())
        menu.append(steps_item)

        steps_info = Gtk.MenuItem(
            label=f"Hold-repeat: {sl}%  ·  Fire-once: {sh}%"
        )
        steps_info.set_sensitive(False)
        menu.append(steps_info)

        menu.append(Gtk.SeparatorMenuItem())

        # ── Autostart ─────────────────────────────────────────────────────────
        autostart_on = autostart_enabled()
        autostart_item = Gtk.MenuItem(
            label=("✓  Start automatically at login"
                   if autostart_on
                   else "Start automatically at login  (disabled)")
        )
        autostart_item.connect("activate", self._toggle_autostart)
        menu.append(autostart_item)

        menu.append(Gtk.SeparatorMenuItem())

        # ── Utilities ─────────────────────────────────────────────────────────
        refresh_item = Gtk.MenuItem(label="⟳  Refresh Monitors")
        refresh_item.connect("activate", self._on_refresh)
        menu.append(refresh_item)

        ver_item = Gtk.MenuItem(
            label=f"v{VERSION}  ·  {DISPLAY_SERVER.upper()}"
            + ("  ·  hotkeys active" if HAS_PYNPUT else "  ·  install pynput")
        )
        ver_item.set_sensitive(False)
        menu.append(ver_item)

        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", lambda _: self._quit())
        menu.append(quit_item)

        menu.show_all()
        return menu

    def _rebuild_menu(self) -> None:
        if HAS_APPINDICATOR:
            self.indicator.set_menu(self._build_menu())

    # ── Brightness popup ──────────────────────────────────────────────────────

    def _toggle_popup(self) -> None:
        if self._popup and self._popup.get_visible():
            self._popup.hide()
        else:
            if self._popup is None:
                self._popup = self._build_popup()
            self._popup.show_all()
            self._position_popup()
            self._popup.present()

    def _build_popup(self) -> Gtk.Window:
        win = Gtk.Window(type=Gtk.WindowType.POPUP)
        win.set_name("nb-popup")
        win.set_decorated(False)
        win.set_resizable(False)
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_margin_top(12); outer.set_margin_bottom(12)
        outer.set_margin_start(14); outer.set_margin_end(14)

        # Title row — label left, close button right
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        title = Gtk.Label(label="☀  New Bright")
        title.set_xalign(0)
        title.set_hexpand(True)
        title.get_style_context().add_class("nb-title")
        title_row.pack_start(title, True, True, 0)

        close_btn = Gtk.Button(label="✕")
        close_btn.get_style_context().add_class("nb-close")
        close_btn.set_tooltip_text("Close")
        close_btn.connect("clicked", lambda _: win.hide())
        title_row.pack_end(close_btn, False, False, 0)
        outer.pack_start(title_row, False, False, 0)

        outer.pack_start(Gtk.Separator(), False, False, 2)

        if not self.monitors:
            lbl = Gtk.Label(label="No monitors detected")
            lbl.set_xalign(0)
            outer.pack_start(lbl, False, False, 0)
        else:
            for i, m in enumerate(self.monitors):
                if i > 0:
                    sep = Gtk.Separator()
                    outer.pack_start(sep, False, False, 2)
                outer.pack_start(self._build_slider_row(m), False, False, 0)

        outer.pack_start(Gtk.Separator(), False, False, 2)

        win.add(outer)

        # Close on focus loss or Escape
        win.connect("focus-out-event", lambda w, _e: w.hide() or False)
        win.connect("key-press-event", lambda w, e: (
            w.hide() or False) if e.keyval == Gdk.KEY_Escape else False
        )
        return win

    def _build_slider_row(self, m: Monitor) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        # Label + percentage
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        name_lbl = Gtk.Label(label=f"🖥  {m.label}")
        name_lbl.set_xalign(0)
        name_lbl.set_hexpand(True)
        name_lbl.get_style_context().add_class("nb-mon-name")
        top.pack_start(name_lbl, True, True, 0)

        pct_lbl = Gtk.Label(label=f"{m.pct()}%")
        pct_lbl.set_xalign(1)
        pct_lbl.get_style_context().add_class("nb-pct")
        top.pack_end(pct_lbl, False, False, 0)
        row.pack_start(top, False, False, 0)
        m.pct_label = pct_lbl

        # Slider
        scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, MIN_BR, MAX_BR, 0.01
        )
        scale.set_value(m.brightness)
        scale.set_draw_value(False)
        scale.set_hexpand(True)
        scale.set_size_request(260, -1)

        def on_change(s, monitor=m, plbl=pct_lbl):
            v = max(MIN_BR, min(MAX_BR, s.get_value()))
            monitor.brightness = v
            plbl.set_text(f"{monitor.pct()}%")
            # Patch #7: debounce hardware call
            if monitor._slider_timer is not None:
                GLib.source_remove(monitor._slider_timer)
            def _commit(mon=monitor):
                _apply_brightness(mon)
                save_config(self.monitors, self.cfg)
                mon._slider_timer = None
                return False
            monitor._slider_timer = GLib.timeout_add(SLIDER_DEBOUNCE_MS, _commit)

        hid = scale.connect("value-changed", on_change)
        m.slider    = scale
        m._slider_hid = hid
        row.pack_start(scale, False, False, 0)
        return row

    def _position_popup(self) -> None:
        """Place popup in top-right corner of whichever monitor the cursor is on,
        just below that monitor's panel (Unity panel sits at the top of each
        monitor that has one)."""
        self._popup.realize()
        req = self._popup.get_preferred_size()[1]
        pw = req.width  if req.width  > 0 else 300
        ph = req.height if req.height > 0 else 200

        # Find which monitor the mouse is currently on
        mx, my = mouse_position()
        display = Gdk.Display.get_default()
        try:
            # GTK 3.22+
            mon = display.get_monitor_at_point(mx, my)
            geo = mon.get_geometry()
        except AttributeError:
            # Older GTK fallback
            screen = Gdk.Screen.get_default()
            idx = screen.get_monitor_at_point(mx, my)
            geo = screen.get_monitor_geometry(idx)

        # Anchor to top-right of that monitor, below the panel
        x = geo.x + geo.width - pw - 6
        y = geo.y + PANEL_HEIGHT + 2

        # Ensure popup doesn't go off the bottom of the screen
        if y + ph > geo.y + geo.height:
            y = geo.y + geo.height - ph - 4

        self._popup.move(x, y)

    # ── Autostart toggle ──────────────────────────────────────────────────────

    def _toggle_autostart(self, *_) -> None:
        set_autostart(not autostart_enabled())
        self._rebuild_menu()

    # ── Hotkey mode toggle ────────────────────────────────────────────────────

    def _toggle_hotkey_mode(self, *_) -> None:
        cur = self.cfg.get("hotkey_mode", "listener")
        self.cfg["hotkey_mode"] = "globalhotkeys" if cur == "listener" else "listener"
        save_config(self.monitors, self.cfg)
        self._stop_hotkeys()
        self._start_hotkeys()
        # Rebuild popup so hint text updates
        self._popup = None
        self._rebuild_menu()

    # ── Shortcut key dialog ───────────────────────────────────────────────────

    def _open_key_dialog(self) -> None:
        """
        Fully free shortcut key assignment — no forced modifier.

        The user can assign any combo: bare key (F5), single modifier+key
        (Alt+B), multi-modifier (Ctrl+Shift+F9), or even a bare modifier
        key pair (Shift+Alt).  The full combo is stored as a pynput-format
        string, e.g. "<ctrl>+,", "<shift>+<alt>+s", "f5".

        Conflict detection checks the full stored combo against known
        Ubuntu / Unity / GNOME system shortcuts.
        """

        SYSTEM_SHORTCUTS = {
            "<ctrl>+a": "Select all", "<ctrl>+c": "Copy",
            "<ctrl>+v": "Paste",      "<ctrl>+x": "Cut",
            "<ctrl>+z": "Undo",       "<ctrl>+w": "Close tab/window",
            "<ctrl>+q": "Quit",       "<ctrl>+s": "Save",
            "<ctrl>+f": "Find",       "<ctrl>+t": "New tab",
            "<ctrl>+n": "New window",
            "<ctrl>+<alt>+t": "Terminal",
            "<ctrl>+<alt>+l": "Lock screen",
            "<ctrl>+<alt>+d": "Show desktop",
            "<ctrl>+<alt>+<delete>": "System dialog",
            "<ctrl>+<alt>+<left>":  "Workspace left",
            "<ctrl>+<alt>+<right>": "Workspace right",
            "<ctrl>+<alt>+<up>":    "Workspace up",
            "<ctrl>+<alt>+<down>":  "Workspace down",
            "<super>+a": "Dash apps",   "<super>+s": "Spread workspaces",
            "<super>+w": "Spread windows", "<super>+d": "Show desktop",
            "<super>+l": "Lock screen",
            "<alt>+f2":  "Run dialog",  "<alt>+f4": "Close window",
            "<alt>+<tab>": "Switch windows",
            "f1": "Help", "print": "Screenshot",
        }

        # Gdk keyval → pynput string for special / modifier keys
        KEYVAL_TO_PY = {
            Gdk.KEY_Control_L: "<ctrl>",  Gdk.KEY_Control_R: "<ctrl>",
            Gdk.KEY_Shift_L:   "<shift>", Gdk.KEY_Shift_R:   "<shift>",
            Gdk.KEY_Alt_L:     "<alt>",   Gdk.KEY_Alt_R:     "<alt>",
            Gdk.KEY_Super_L:   "<super>", Gdk.KEY_Super_R:   "<super>",
            Gdk.KEY_F1:  "f1",  Gdk.KEY_F2:  "f2",  Gdk.KEY_F3:  "f3",
            Gdk.KEY_F4:  "f4",  Gdk.KEY_F5:  "f5",  Gdk.KEY_F6:  "f6",
            Gdk.KEY_F7:  "f7",  Gdk.KEY_F8:  "f8",  Gdk.KEY_F9:  "f9",
            Gdk.KEY_F10: "f10", Gdk.KEY_F11: "f11", Gdk.KEY_F12: "f12",
            Gdk.KEY_Left:  "<left>",  Gdk.KEY_Right: "<right>",
            Gdk.KEY_Up:    "<up>",    Gdk.KEY_Down:  "<down>",
            Gdk.KEY_Tab:   "<tab>",   Gdk.KEY_Return: "<enter>",
            Gdk.KEY_Escape: "<esc>",  Gdk.KEY_Delete: "<delete>",
            Gdk.KEY_BackSpace: "<backspace>", Gdk.KEY_Insert: "<insert>",
            Gdk.KEY_Home: "<home>",   Gdk.KEY_End: "<end>",
            Gdk.KEY_Page_Up: "<page_up>", Gdk.KEY_Page_Down: "<page_down>",
            Gdk.KEY_Print: "print",
        }

        # Modifier keyvals (tracked separately — don't end capture)
        MOD_KEYVALS = {
            Gdk.KEY_Control_L, Gdk.KEY_Control_R,
            Gdk.KEY_Shift_L,   Gdk.KEY_Shift_R,
            Gdk.KEY_Alt_L,     Gdk.KEY_Alt_R,
            Gdk.KEY_Super_L,   Gdk.KEY_Super_R,
        }

        def event_to_combo(event):
            """Return (display_str, pynput_str) for a key event."""
            state = event.state
            mods_py  = []
            mods_dis = []
            if state & Gdk.ModifierType.CONTROL_MASK:
                mods_py.append("<ctrl>");   mods_dis.append("Ctrl")
            if state & Gdk.ModifierType.SHIFT_MASK:
                mods_py.append("<shift>");  mods_dis.append("Shift")
            if state & Gdk.ModifierType.MOD1_MASK:
                mods_py.append("<alt>");    mods_dis.append("Alt")
            if state & Gdk.ModifierType.SUPER_MASK:
                mods_py.append("<super>");  mods_dis.append("Super")

            kv = event.keyval
            if kv in KEYVAL_TO_PY:
                key_py  = KEYVAL_TO_PY[kv]
                key_dis = key_py.strip("<>").upper() if key_py.startswith("<") else key_py.upper()
            elif 32 <= kv <= 126:
                key_py  = chr(kv)
                key_dis = chr(kv)
            else:
                return None, None

            # If the "trigger" key is a bare modifier, use modifier-only combo
            if key_py in ("<ctrl>", "<shift>", "<alt>", "<super>"):
                # Only valid if at least one other modifier is in the combo
                all_mods_py  = [m for m in mods_py if m != key_py] + [key_py]
                all_mods_dis = [m for m in mods_dis if m.lower() != key_dis.lower()] + [key_dis]
                if len(all_mods_py) < 2:
                    return None, None   # bare single modifier — useless
                # For modifier-only combos the last one is the "trigger"
                return "+".join(all_mods_dis), "+".join(all_mods_py)

            combo_py  = "+".join(mods_py  + [key_py])
            combo_dis = "+".join(mods_dis + [key_dis])
            return combo_dis, combo_py

        def check_conflict(combo_py: str) -> str:
            return SYSTEM_SHORTCUTS.get(combo_py, "")

        def combo_to_display(combo_py: str) -> str:
            """Convert stored pynput string to human-readable."""
            return combo_py.replace("<ctrl>",  "Ctrl")                            .replace("<shift>", "Shift")                            .replace("<alt>",   "Alt")                            .replace("<super>", "Super")                            .replace("+", "+")

        # ── Dialog UI ──────────────────────────────────────────────────────
        dlg = Gtk.Dialog(title="Change Shortcut Keys", flags=0)
        dlg.set_default_size(420, 240)
        dlg.set_resizable(False)
        dlg.set_keep_above(True)

        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(14); box.set_margin_bottom(10)
        box.set_margin_start(16); box.set_margin_end(16)

        box.pack_start(
            Gtk.Label(label="Click a button then press any key or combo.\n"
                            "Any modifiers (Ctrl, Shift, Alt, Super) are captured freely."),
            False, False, 0,
        )

        grid = Gtk.Grid(column_spacing=12, row_spacing=8)

        dec_cur = self.cfg.get("key_decrease", "<ctrl>+,")
        inc_cur = self.cfg.get("key_increase", "<ctrl>+.")

        grid.attach(Gtk.Label(label="Decrease:"), 0, 0, 1, 1)
        dec_btn = Gtk.Button(label=f"  {combo_to_display(dec_cur)}  ")
        dec_btn.set_size_request(120, -1)
        grid.attach(dec_btn, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Increase:"), 0, 1, 1, 1)
        inc_btn = Gtk.Button(label=f"  {combo_to_display(inc_cur)}  ")
        inc_btn.set_size_request(120, -1)
        grid.attach(inc_btn, 1, 1, 1, 1)

        box.pack_start(grid, False, False, 0)

        note = Gtk.Label(label="")
        note.set_xalign(0)
        note.set_line_wrap(True)
        box.pack_start(note, False, False, 0)

        _pending = {"dec": dec_cur, "inc": inc_cur, "conflict": False}
        _capture = {"field": None}

        def _refresh_note():
            d, i = _pending["dec"], _pending["inc"]
            if d == i:
                note.set_markup('<span foreground="red">⚠  Both combos are identical.</span>')
                _pending["conflict"] = True
                return
            warns = []
            cd = check_conflict(d)
            ci = check_conflict(i)
            if cd: warns.append(f"{combo_to_display(d)}: {cd}")
            if ci: warns.append(f"{combo_to_display(i)}: {ci}")
            if warns:
                msg = "⚠  Conflicts: " + "  |  ".join(warns) + "\n(Apply to override)"
                note.set_markup(f'<span foreground="orange">{GLib.markup_escape_text(msg)}</span>')
                _pending["conflict"] = False
            else:
                note.set_markup("✓  Looks good. Click Apply to save.")
                _pending["conflict"] = False

        def start_capture(btn, field):
            _capture["field"] = field
            btn.set_label("  … press key …  ")

        dec_btn.connect("clicked", start_capture, "dec")
        inc_btn.connect("clicked", start_capture, "inc")

        def on_key(widget, event):
            field = _capture["field"]
            if not field:
                return False
            if event.keyval in MOD_KEYVALS:
                return True   # wait for non-modifier trigger

            dis, py = event_to_combo(event)
            if dis is None:
                return True

            _pending[field] = py
            _capture["field"] = None
            if field == "dec":
                dec_btn.set_label(f"  {dis}  ")
            else:
                inc_btn.set_label(f"  {dis}  ")
            _refresh_note()
            return True

        dlg.connect("key-press-event", on_key)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL,
                        "Apply",  Gtk.ResponseType.OK)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            if not _pending["conflict"] and _pending["dec"] != _pending["inc"]:
                self.cfg["key_decrease"] = _pending["dec"]
                self.cfg["key_increase"] = _pending["inc"]
                save_config(self.monitors, self.cfg)
                self._stop_hotkeys()
                self._start_hotkeys()
                self._popup = None
                self._rebuild_menu()

        dlg.destroy()

        # ── Step percentage dialog ────────────────────────────────────────────────

    def _open_step_dialog(self) -> None:
        dlg = Gtk.Dialog(title="Change Step Percentages", flags=0)
        dlg.set_default_size(340, 180)
        dlg.set_resizable(False)
        dlg.set_keep_above(True)

        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_margin_top(14); box.set_margin_bottom(10)
        box.set_margin_start(16); box.set_margin_end(16)

        box.pack_start(
            Gtk.Label(label="Set the brightness change per keypress (1–25 %)."),
            False, False, 0,
        )

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)

        grid.attach(Gtk.Label(label="Hold-repeat step (%)"), 0, 0, 1, 1)
        sl_spin = Gtk.SpinButton.new_with_range(1, 25, 1)
        sl_spin.set_value(self.cfg.get("step_listener", _DEFAULT_STEP_LISTENER))
        sl_spin.set_size_request(80, -1)
        grid.attach(sl_spin, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Fire-once step (%)"), 0, 1, 1, 1)
        sh_spin = Gtk.SpinButton.new_with_range(1, 25, 1)
        sh_spin.set_value(self.cfg.get("step_hotkeys", _DEFAULT_STEP_HOTKEYS))
        sh_spin.set_size_request(80, -1)
        grid.attach(sh_spin, 1, 1, 1, 1)

        box.pack_start(grid, False, False, 0)
        dlg.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Apply", Gtk.ResponseType.OK)
        dlg.show_all()

        if dlg.run() == Gtk.ResponseType.OK:
            self.cfg["step_listener"] = int(sl_spin.get_value())
            self.cfg["step_hotkeys"]  = int(sh_spin.get_value())
            save_config(self.monitors, self.cfg)
            # Restart hotkeys so new step takes effect immediately
            self._stop_hotkeys()
            self._start_hotkeys()
            self._popup = None   # rebuild popup (hint text refresh)
            self._rebuild_menu()

        dlg.destroy()

    # ── Hotkeys ───────────────────────────────────────────────────────────────

    def _stop_hotkeys(self) -> None:
        if self._hotkey_listener is not None:
            try:
                self._hotkey_listener.stop()
            except Exception:
                pass
            self._hotkey_listener = None

    def _start_hotkeys(self) -> None:
        if not HAS_PYNPUT:
            print("[hotkeys] pynput not found — fix: reinstall via install.sh",
                  file=sys.stderr)
            return
        if self.cfg.get("hotkey_mode") == "globalhotkeys":
            self._start_globalhotkeys()
        else:
            self._start_listener()

    def _start_globalhotkeys(self) -> None:
        dec  = self.cfg.get("key_decrease", "<ctrl>+,")
        inc  = self.cfg.get("key_increase", "<ctrl>+.")
        step = self.cfg.get("step_hotkeys", _DEFAULT_STEP_HOTKEYS) / 100.0
        # Combos are full pynput strings — no Ctrl prepended
        try:
            self._hotkey_listener = pynput_keyboard.GlobalHotKeys({
                dec: lambda: GLib.idle_add(self._adjust_monitor, -step),
                inc: lambda: GLib.idle_add(self._adjust_monitor, +step),
            })
            self._hotkey_listener.daemon = True
            self._hotkey_listener.start()
            print(f"[hotkeys] GlobalHotKeys  {dec} / {inc}  ({self.cfg.get('step_hotkeys', _DEFAULT_STEP_HOTKEYS)}%, fire-once)")
        except Exception as exc:
            print(f"[hotkeys] GlobalHotKeys failed: {exc}", file=sys.stderr)

    def _start_listener(self) -> None:
        dec = self.cfg.get("key_decrease", "<ctrl>+,")
        inc = self.cfg.get("key_increase", "<ctrl>+.")

        _held = {"timer": None, "delta": 0.0}

        def _cancel():
            if _held["timer"] is not None:
                GLib.source_remove(_held["timer"])
                _held["timer"] = None

        def _repeat_step() -> bool:
            if _held["delta"] != 0.0:
                self._adjust_monitor(_held["delta"])
                return True
            return False

        def _start(delta: float):
            _cancel()
            _held["delta"] = delta
            self._adjust_monitor(delta)
            def _begin() -> bool:
                _held["timer"] = GLib.timeout_add(REPEAT_INTERVAL_MS, _repeat_step)
                return False
            GLib.timeout_add(REPEAT_DELAY_MS, _begin)

        def _stop():
            _cancel()
            _held["delta"] = 0.0

        # Parse full combo strings (e.g. "<ctrl>+<shift>+s" or "f5")
        # into (required_mods: frozenset[pynput.Key], trigger_name: str)
        MOD_NAME_TO_KEYS = {
            "<ctrl>":  {pynput_keyboard.Key.ctrl,  pynput_keyboard.Key.ctrl_l,
                        pynput_keyboard.Key.ctrl_r},
            "<shift>": {pynput_keyboard.Key.shift, pynput_keyboard.Key.shift_l,
                        pynput_keyboard.Key.shift_r},
            "<alt>":   {pynput_keyboard.Key.alt,   pynput_keyboard.Key.alt_l,
                        pynput_keyboard.Key.alt_r},
            "<super>": {pynput_keyboard.Key.cmd,   pynput_keyboard.Key.cmd_l,
                        pynput_keyboard.Key.cmd_r},
        }
        ALL_MOD_KEYS = {k for ks in MOD_NAME_TO_KEYS.values() for k in ks}

        def _parse(combo: str):
            # Store group name strings, not individual key objects,
            # so _mods_held can check one-of-group (any Ctrl key counts).
            parts     = combo.split("+")
            mod_parts = frozenset(p for p in parts if p in MOD_NAME_TO_KEYS)
            trig      = parts[-1]
            return mod_parts, trig

        def _key_name(key) -> str:
            if hasattr(key, "char") and key.char:
                return key.char
            nm = getattr(key, "name", None)
            if nm:
                return f"<{nm}>"
            return ""

        def _mods_held(required_groups: frozenset) -> bool:
            # Pass if at least one physical key from each required group is held.
            # Fixes bug where issubset demanded ALL three ctrl variants at once.
            for group in required_groups:
                if not (_held_keys & MOD_NAME_TO_KEYS[group]):
                    return False
            return True

        dec_req, dec_trig = _parse(dec)
        inc_req, inc_trig = _parse(inc)
        _held_keys: set = set()

        def on_press(key):
            _held_keys.add(key)
            if key in ALL_MOD_KEYS:
                return   # wait for trigger key

            kn   = _key_name(key)
            step = self.cfg.get("step_listener", _DEFAULT_STEP_LISTENER) / 100.0
            if kn == dec_trig and _mods_held(dec_req):
                GLib.idle_add(_start, -step)
            elif kn == inc_trig and _mods_held(inc_req):
                GLib.idle_add(_start, +step)

        def on_release(key):
            _held_keys.discard(key)
            kn = _key_name(key)
            if kn in (dec_trig, inc_trig):
                GLib.idle_add(_stop)

        try:
            self._hotkey_listener = pynput_keyboard.Listener(
                on_press=on_press, on_release=on_release
            )
            self._hotkey_listener.daemon = True
            self._hotkey_listener.start()
            print(f"[hotkeys] Listener  {dec} / {inc}  ({self.cfg.get('step_listener', _DEFAULT_STEP_LISTENER)}%, hold-repeat)")
        except Exception as exc:
            print(f"[hotkeys] Listener failed: {exc}", file=sys.stderr)
            print(
                "          Wayland: sudo usermod -aG input $USER  then re-login",
                file=sys.stderr,
            )

    # ── Brightness adjustment ─────────────────────────────────────────────────

    def _adjust_monitor(self, delta: float) -> bool:
        m = monitor_under_cursor(self.monitors)
        if m is None:
            return False
        new_val = max(MIN_BR, min(MAX_BR, m.brightness + delta))
        m.set_brightness(new_val)
        if m.slider and m._slider_hid is not None:
            m.slider.handler_block(m._slider_hid)
            m.slider.set_value(new_val)
            m.slider.handler_unblock(m._slider_hid)
        if m.pct_label:
            GLib.idle_add(m.pct_label.set_text, f"{m.pct()}%")
        save_config(self.monitors, self.cfg)
        return False

    # ── Refresh / lifecycle ───────────────────────────────────────────────────

    def _refresh_monitors(self, *_) -> None:
        saved = self.cfg.get("monitors", {})
        self.monitors = detect_monitors()
        for m in self.monitors:
            if m.name in saved:
                m.set_brightness(saved[m.name])
        print(f"[monitors] {self.monitors}")

    def _on_refresh(self, *_) -> None:
        self._refresh_monitors()
        self._popup = None   # force rebuild so new monitor list appears
        self._rebuild_menu()

    def _quit(self) -> None:
        save_config(self.monitors, self.cfg)
        self._stop_hotkeys()
        Gtk.main_quit()

    def run(self) -> None:
        Gtk.main()


# ─── Entry point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Patch #3 — lock in per-user /tmp subdir
    try:
        _LOCK_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        _lock_fh = open(LOCK_FILE, "w")
        fcntl.flock(_lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("New Bright is already running.", file=sys.stderr)
        sys.exit(1)

    NewBright().run()

# ☀ New Bright — Monitor Brightness Controller

A light system tray Brightness Controller using mouse focus and keyboard shortcuts with 6 monitor support for Ubuntu / Unity / Mint and more...

Version 3.3.0 · X11 + Wayland

<img width="290" height="365" alt="NewBrightMenu" src="https://github.com/user-attachments/assets/69a9da33-fe6f-4231-9e7f-1f125d1c7722" />

</br>

<b>Adjust Brightness... Pop-up</b> (Optional)

<img width="290" height="221" alt="NewBrightSliders" src="https://github.com/user-attachments/assets/b94caff8-ea52-44d2-a364-25776329f321" />

---

## Features

| Feature | Detail |
|---|---|
| **Multi-monitor** | Up to 6 detected displays, each with its own slider |
| **System tray** | Amber sun icon in the top panel; click to reveal sliders |
| **Keyboard shortcuts** | `Ctrl+,` decrease · `Ctrl+.` increase (on monitor under cursor) |
| **Two hotkey modes** | Hold-to-repeat (2% steps) or Fire-once (4% steps) — switchable from menu |
| **Configurable keys** | Change shortcut keys from the tray menu |
| **Configurable steps** | Change step percentages (1–25%) for each mode from the tray menu |
| **Autostart toggle** | Enable/disable start at login from the tray menu |
| **Dash entry** | Appears in the Dash as an installed application |
| **Persistent** | Remembers brightness and all settings across reboots |
| **Display server** | X11 (full) · Wayland (ddcutil / backlight) |

---

## Files

Place all four files in the same folder before running the installer:

| File | Purpose |
|---|---|
| `new_bright.py` | Application |
| `new-bright.svg` | Source icon (amber sun) |
| `install.sh` | Installer |
| `README.md` | This file |

---

## Quick Install

```bash
chmod +x install.sh
./install.sh
```

Then start immediately:
```bash
new-bright
# or search "New Bright" in your app menu
```

The app starts automatically on every subsequent login. Toggle from the tray menu.

---

## Supported Distros

| Distro | Package Manager | Notes |
|---|---|---|
| Ubuntu 22.04 / 24.04 | apt | Full support |
| Ubuntu Unity 24.04 | apt | Full support |
| Linux Mint 21 / 22 | apt | Full support |
| Fedora 39 / 40 | dnf | Enable AppIndicator GNOME extension |
| Arch / Manjaro | pacman | KDE needs snixembed (AUR) |
| openSUSE Leap / Tumbleweed | zypper | Full support |

**Desktop-specific tray notes:**
- **GNOME** — install and enable `gnome-shell-extension-appindicator`
- **KDE Plasma** — install `snixembed` for tray icon bridging
- **Xfce** — enable the Indicator Plugin in panel settings
- **Cinnamon / MATE / Unity / Budgie** — AppIndicator works natively

The install script auto-detects your distro and package manager.

---

## Usage

### Tray Icon
Click the ☀ amber sun in the top panel to open the brightness slider popup.
Each detected monitor has its own labeled slider with a live percentage readout.
Click the **✕** button in the popup's top-right corner, or press **Escape**, to close it.

### Keyboard Shortcuts
| Shortcut | Action |
|---|---|
| `Ctrl + ,` | Decrease brightness on the monitor your cursor is on |
| `Ctrl + .` | Increase brightness on the monitor your cursor is on |

The popup appears anchored to the monitor your cursor is on.

### Tray Menu (right-click the ☀ icon)
| Item | Action |
|---|---|
| ☀ Adjust Brightness… | Open the slider popup |
| ⌨ Mode: Hold-to-repeat ✓ | Current mode — shows active step % |
| Switch to: Fire-once | Toggle hotkey mode |
| ⚠ Fire-once may miss keys in fullscreen | Informational warning |
| ⚙ Change Shortcut Keys… | Reassign the decrease/increase keys |
| ⚙ Change Step Percentages… | Set step size per mode (1–25%) |
| ✓ Start automatically at login | Toggle autostart |
| ⟳ Refresh Monitors | Re-detect connected displays |
| Quit | Exit New Bright |

---

## Hotkey Modes

### Hold-to-repeat (Listener) — default
- Uses a raw keyboard listener (pynput `Listener`)
- **Tap**: one step immediately
- **Hold**: fires after 400 ms delay, then repeats every 80 ms
- Works in fullscreen apps and video players
- Step size: configurable, default **2%**

### Fire-once (GlobalHotKeys)
- Uses pynput `GlobalHotKeys`
- Each keypress fires exactly one step — no repeat
- Step size: configurable, default **4%**
- ⚠ May not capture keys when a fullscreen window holds exclusive keyboard focus (e.g. games, some video players)

Switch between modes any time from the tray menu. The setting is saved.

---

## Display Server Details

### X11 (fully supported)

| Feature | Method |
|---|---|
| Brightness | `xrandr --output <name> --brightness <value>` |
| Monitor detection | `xrandr --query` |
| Mouse position | `xdotool getmouselocation` |
| Global hotkeys | pynput (works out of the box) |

### Wayland (partial support)

| Feature | Method |
|---|---|
| Brightness (external) | `ddcutil setvcp 10 <percent>` via DDC/CI |
| Brightness (laptop panel) | `/sys/class/backlight/<name>/brightness` |
| Monitor detection | `wlr-randr` → `ddcutil detect` → backlight |
| Mouse position | GDK pointer query |
| Global hotkeys | pynput evdev (needs `input` group) |

**Extra Wayland steps:**
```bash
# Hardware brightness on external monitors
sudo apt install ddcutil
echo 'KERNEL=="i2c-[0-9]*", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/60-ddcutil-i2c.rules
sudo udevadm control --reload-rules && sudo udevadm trigger

# Global keyboard shortcuts
sudo usermod -aG input $USER
# then log out and back in
```

---

## Installed File Locations

| Path | Purpose |
|---|---|
| `~/.local/share/new-bright/new_bright.py` | Application script |
| `~/.local/share/new-bright/venv/` | Private Python venv (pynput) |
| `~/.local/share/new-bright/icons/hicolor/scalable/apps/new-bright.svg` | Source icon |
| `~/.local/share/new-bright/icons/hicolor/22x22/apps/new-bright.png` | Panel icon (amber PNG) |
| `~/.local/share/new-bright/icons/hicolor/48x48/apps/new-bright.png` | Dash icon |
| `~/.local/bin/new-bright` | Launcher script |
| `~/.local/share/applications/new-bright.desktop` | Dash / app menu entry |
| `~/.config/autostart/new-bright.desktop` | Autostart entry |
| `~/.config/new-bright/settings.json` | Saved settings and brightness values |

---

## Uninstall

```bash
rm -rf ~/.local/share/new-bright
rm -f  ~/.local/bin/new-bright
rm -f  ~/.local/share/applications/new-bright.desktop
rm -f  ~/.config/autostart/new-bright.desktop
rm -rf ~/.config/new-bright
```

---

## Troubleshooting

**Panel icon is black/monochrome**
The installer pre-renders the SVG to a PNG using `rsvg-convert`. If that step was skipped, run `sudo apt install librsvg2-bin` then reinstall.

**No tray icon appears**
Ensure `libayatana-appindicator3-1` is installed and Unity is running.

**Keyboard shortcuts don't work (X11)**
Check `pipx install pynput` or reinstall via `install.sh`.

**Keyboard shortcuts don't work (Wayland)**
Run `sudo usermod -aG input $USER`, log out, log back in.

**Dash icon doesn't appear**
Run `update-desktop-database ~/.local/share/applications` then log out and in.

**No monitors detected**
Click "⟳ Refresh Monitors" in the tray menu, or check `xrandr --query`.

**Wayland external monitor not working**
Install ddcutil: `sudo apt install ddcutil` then `ddcutil detect` to verify.

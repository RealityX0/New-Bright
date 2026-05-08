#!/usr/bin/env bash
# =============================================================================
# New Bright — Universal Installer
# =============================================================================
# Supports:
#   Debian / Ubuntu / Linux Mint         (apt)
#   Fedora / RHEL / AlmaLinux / Rocky    (dnf)
#   Arch Linux / Manjaro / EndeavourOS   (pacman)
#   openSUSE Leap / Tumbleweed           (zypper)
#
# Usage:
#   chmod +x install.sh && ./install.sh
# =============================================================================

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${GREEN}[✓]${NC} $*"; }
warn()    { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✗]${NC} $*"; exit 1; }
section() { echo -e "\n${YELLOW}── $* ──${NC}"; }
note()    { echo -e "${CYAN}[i]${NC} $*"; }

echo ""
echo "  ☀  New Bright — Universal Installer"
echo ""

# ═════════════════════════════════════════════════════════════════════════════
# Distro + package manager detection
# ═════════════════════════════════════════════════════════════════════════════
detect_distro() {
    [ -f /etc/os-release ] || error "Cannot detect distro — /etc/os-release missing."
    . /etc/os-release
    DISTRO_ID="${ID,,}"

    if   command -v apt-get &>/dev/null; then PKG_MANAGER="apt"
    elif command -v dnf     &>/dev/null; then PKG_MANAGER="dnf"
    elif command -v pacman  &>/dev/null; then PKG_MANAGER="pacman"
    elif command -v zypper  &>/dev/null; then PKG_MANAGER="zypper"
    else error "No supported package manager found (apt/dnf/pacman/zypper)."; fi

    note "Distro : ${PRETTY_NAME:-$DISTRO_ID}"
    note "Manager: $PKG_MANAGER"
}

pkg_install() {
    case "$PKG_MANAGER" in
        apt)    sudo apt-get install -y "$@" ;;
        dnf)    sudo dnf install -y "$@" ;;
        pacman) sudo pacman -S --needed --noconfirm "$@" ;;
        zypper) sudo zypper install -y "$@" ;;
    esac
}

# ── Display server ────────────────────────────────────────────────────────────
if [ -n "${WAYLAND_DISPLAY:-}" ]; then
    DS="wayland"
    warn "Wayland — DDC brightness + input group needed for hotkeys."
else
    DS="x11"
    info "X11 — full feature support."
fi

DE="${XDG_CURRENT_DESKTOP:-unknown}"
note "Desktop: $DE"

# ═════════════════════════════════════════════════════════════════════════════
# Paths (must match constants in new_bright.py)
# ═════════════════════════════════════════════════════════════════════════════
INSTALL_DIR="$HOME/.local/share/new-bright"
ICON_INSTALL_DIR="$INSTALL_DIR/icons"
VENV_DIR="$INSTALL_DIR/venv"
BIN_DIR="$HOME/.local/bin"
BIN="$BIN_DIR/new-bright"
AUTOSTART_DIR="$HOME/.config/autostart"
APPS_DIR="$HOME/.local/share/applications"

SVG_SRC="$SCRIPT_DIR/new-bright.svg"
SVG_DEST="$ICON_INSTALL_DIR/hicolor/scalable/apps/new-bright.svg"
PNG22="$ICON_INSTALL_DIR/hicolor/22x22/apps/new-bright.png"
PNG48="$ICON_INSTALL_DIR/hicolor/48x48/apps/new-bright.png"

# ═════════════════════════════════════════════════════════════════════════════
# Step 1 — System packages
# ═════════════════════════════════════════════════════════════════════════════
section "Step 1/8: System packages"

detect_distro

case "$PKG_MANAGER" in
  apt)
    PKGS=(
        python3 python3-venv python3-gi python3-gi-cairo
        gir1.2-gtk-3.0 gir1.2-rsvg-2.0 librsvg2-bin
        x11-xserver-utils xdotool
    )
    # AppIndicator — prefer Ayatana (Ubuntu 22.04+), fall back to legacy
    if apt-cache show gir1.2-ayatanaappindicator3-0.1 &>/dev/null 2>&1; then
        PKGS+=(gir1.2-ayatanaappindicator3-0.1 libayatana-appindicator3-1)
    else
        PKGS+=(gir1.2-appindicator3-0.1 libappindicator3-1)
    fi
    pkg_install "${PKGS[@]}"
    ;;

  dnf)
    pkg_install \
        python3 python3-gobject python3-cairo \
        gtk3 librsvg2 librsvg2-tools \
        xrandr xdotool \
        libappindicator-gtk3
    note "On GNOME (Fedora default) also enable the AppIndicator extension:"
    note "  sudo dnf install gnome-shell-extension-appindicator"
    note "  then enable via GNOME Extensions app."
    ;;

  pacman)
    pkg_install \
        python python-gobject python-cairo \
        gtk3 librsvg \
        xorg-xrandr xdotool \
        libappindicator-gtk3
    note "KDE: install snixembed (AUR) for tray icon support."
    note "GNOME: install gnome-shell-extension-appindicator (AUR)."
    ;;

  zypper)
    pkg_install \
        python3 python3-gobject python3-cairo \
        gtk3 librsvg-2 rsvg-convert \
        xrandr xdotool \
        typelib-1_0-AppIndicator3-0_1
    ;;
esac

info "System packages installed."

# ═════════════════════════════════════════════════════════════════════════════
# Step 2 — Python venv + pynput
# ═════════════════════════════════════════════════════════════════════════════
section "Step 2/8: Python venv + pynput"

mkdir -p "$INSTALL_DIR"
# --system-site-packages: venv inherits system gi/GTK, pynput stays isolated
python3 -m venv --system-site-packages "$VENV_DIR"
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet pynput
info "pynput installed into venv at $VENV_DIR"

# ═════════════════════════════════════════════════════════════════════════════
# Step 3 — App files + icon
# ═════════════════════════════════════════════════════════════════════════════
section "Step 3/8: App files + icon"

mkdir -p "$INSTALL_DIR" "$ICON_INSTALL_DIR" "$BIN_DIR"

cp "$SCRIPT_DIR/new_bright.py" "$INSTALL_DIR/new_bright.py"
chmod 644 "$INSTALL_DIR/new_bright.py"
info "App script installed."

# Freedesktop hicolor icon tree — PNG preserves amber colour (SVGs get recoloured)
if [ -f "$SVG_SRC" ]; then
    mkdir -p "$(dirname "$SVG_DEST")" "$(dirname "$PNG22")" "$(dirname "$PNG48")"
    cp "$SVG_SRC" "$SVG_DEST"
    if command -v rsvg-convert &>/dev/null; then
        rsvg-convert -w 22 -h 22 -o "$PNG22" "$SVG_SRC" && info "22px panel PNG generated." || warn "22px PNG failed."
        rsvg-convert -w 48 -h 48 -o "$PNG48" "$SVG_SRC" && info "48px dash PNG generated."  || warn "48px PNG failed."
    else
        warn "rsvg-convert missing — PNG generated on first launch."
    fi
else
    warn "new-bright.svg not found in $SCRIPT_DIR — panel icon will be missing."
fi

# ═════════════════════════════════════════════════════════════════════════════
# Step 4 — Launcher
# ═════════════════════════════════════════════════════════════════════════════
section "Step 4/8: Launcher"

cat > "$BIN" <<LAUNCHER
#!/usr/bin/env bash
exec "${VENV_DIR}/bin/python3" "${INSTALL_DIR}/new_bright.py" "\$@"
LAUNCHER
chmod +x "$BIN"
info "Launcher: $BIN"

if ! echo "$PATH" | grep -q "$HOME/.local/bin"; then
    warn '~/.local/bin not in PATH — add to ~/.bashrc: export PATH="$HOME/.local/bin:$PATH"'
fi

# ═════════════════════════════════════════════════════════════════════════════
# Step 5 — App menu entry
# ═════════════════════════════════════════════════════════════════════════════
section "Step 5/8: App menu entry"

mkdir -p "$APPS_DIR"
cat > "$APPS_DIR/new-bright.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=New Bright
GenericName=Brightness Controller
Comment=Control brightness for up to 6 monitors independently
Exec=$BIN
Icon=$PNG48
Categories=Settings;HardwareSettings;
Keywords=brightness;monitor;display;screen;
StartupNotify=false
Terminal=false
NoDisplay=false
EOF

command -v update-desktop-database &>/dev/null && \
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
info "App menu entry written."

# ── Desktop-specific tray notes ───────────────────────────────────────────────
case "${DE,,}" in
    *gnome*)
        warn "GNOME: tray icon needs AppIndicator extension — install and enable it."
        ;;
    *kde*|*plasma*)
        warn "KDE: install snixembed for tray support."
        ;;
    *xfce*)
        warn "Xfce: enable the Indicator Plugin in your panel settings."
        ;;
    *cinnamon*|*mate*|*unity*|*budgie*)
        info "AppIndicator supported natively on $DE."
        ;;
esac

# ═════════════════════════════════════════════════════════════════════════════
# Step 6 — Autostart
# ═════════════════════════════════════════════════════════════════════════════
section "Step 6/8: Autostart"

mkdir -p "$AUTOSTART_DIR"
cat > "$AUTOSTART_DIR/new-bright.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=New Bright
Comment=Control brightness for up to 6 monitors independently
Exec=$BIN
Icon=$PNG48
StartupNotify=false
Terminal=false
X-GNOME-Autostart-enabled=true
X-Unity-Autostart-Phase=Application
NoDisplay=true
EOF
info "Autostart entry written. Toggle from tray menu anytime."

# ═════════════════════════════════════════════════════════════════════════════
# Step 7 — ddcutil (optional)
# ═════════════════════════════════════════════════════════════════════════════
section "Step 7/8: ddcutil (hardware DDC/CI brightness)"

echo ""
read -rp "  Install ddcutil for hardware brightness (external monitors)? [Y/n] " RESP
RESP="${RESP:-Y}"

if [[ "$RESP" =~ ^[Yy]$ ]]; then
    pkg_install ddcutil
    RULE_FILE="/etc/udev/rules.d/60-ddcutil-i2c.rules"
    if [ ! -f "$RULE_FILE" ]; then
        echo 'KERNEL=="i2c-[0-9]*", TAG+="uaccess"' | sudo tee "$RULE_FILE" > /dev/null
        sudo udevadm control --reload-rules && sudo udevadm trigger
        info "udev rule created — ddcutil works without root."
    else
        info "udev rule already exists."
    fi
    info "ddcutil installed. Test: ddcutil detect"
else
    warn "Skipped. Install later: sudo $PKG_MANAGER install ddcutil"
fi

# ═════════════════════════════════════════════════════════════════════════════
# Step 8 — Wayland input group
# ═════════════════════════════════════════════════════════════════════════════
section "Step 8/8: Wayland hotkey permissions"

if [ "$DS" = "wayland" ]; then
    if ! groups "$USER" | grep -qw input; then
        warn "pynput needs /dev/input/* access on Wayland."
        read -rp "  Add to 'input' group now? [Y/n] " RESP2
        RESP2="${RESP2:-Y}"
        if [[ "$RESP2" =~ ^[Yy]$ ]]; then
            sudo usermod -aG input "$USER"
            warn "Log out and back in for the change to take effect."
        fi
    else
        info "Already in 'input' group — hotkeys will work."
    fi
else
    info "X11 — no extra permissions needed."
fi

# ═════════════════════════════════════════════════════════════════════════════
# Done
# ═════════════════════════════════════════════════════════════════════════════
echo ""
echo -e "${GREEN}══════════════════════════════════════${NC}"
echo -e "${GREEN}  Installation complete!  ☀${NC}"
echo -e "${GREEN}══════════════════════════════════════${NC}"
echo ""
echo "  Start now:   $BIN"
echo "  Or search:   'New Bright' in your app menu"
echo "  Auto-starts: on next login (toggle in tray menu)"
echo ""
echo "  Tray icon:   click → open brightness sliders"
echo ""
if [ "$DS" = "wayland" ]; then
    echo -e "  ${YELLOW}Wayland notes:${NC}"
    echo "  • External monitors: ddcutil (DDC/CI)"
    echo "  • Laptop panel: /sys/class/backlight"
    echo "  • Hotkeys: re-login after joining 'input' group"
    echo ""
fi

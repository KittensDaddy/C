#!/usr/bin/env bash
#
# install.sh — one-shot setup for wifi-box v2 on a fresh Pi OS Bookworm/Trixie Lite.
#
#   sudo bash install.sh
#
# Idempotent: safe to re-run.
#
set -euo pipefail

# ---- config ---------------------------------------------------------------
PROJECT_DIR="/home/sun/C"
USER="${SUDO_USER:-sun}"
[ "$USER" = "root" ] && USER="sun"
LOG="/tmp/wifibox-install.log"
TOTAL_STEPS=10

say()  { echo -e "\e[1;34m[wifibox]\e[0m $*"; }
ok()   { echo -e "\e[1;32m     ✓\e[0m $*"; }
warn() { echo -e "\e[1;33m     !\e[0m $*"; }
fail() { echo -e "\e[1;31m     ✗\e[0m $*"; }
info() { echo -e "       $*"; }
step() {
    local n="$1"; shift
    echo
    echo -e "\e[1;34m──── [$n/$TOTAL_STEPS]\e[0m \e[1;37m$*\e[0m"
    echo
}

log()  { echo "$@" >> "$LOG"; }

export DEBIAN_FRONTEND=noninteractive

need_root() {
    if [[ $EUID -ne 0 ]]; then
        echo "Please run as root: sudo bash install.sh"
        exit 1
    fi
}

# ---- spinner (background) -------------------------------------------------
_spin_pid=""
_start_spin() {
    local chars='⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
    ( while true; do
        for ((i=0; i<${#chars}; i++)); do
            printf "\r       %s %s" "${chars:$i:1}" "$1"
            sleep 0.1
        done
      done
    ) &
    _spin_pid=$!
}
_end_spin() {
    if [[ -n "${_spin_pid:-}" ]] && kill -0 "$_spin_pid" 2>/dev/null; then
        kill "$_spin_pid" 2>/dev/null || true
        wait "$_spin_pid" 2>/dev/null || true
        printf "\r       %s %s\n" "✔" "$1"
    fi
    _spin_pid=""
}

# ---- [1] platform checks --------------------------------------------------
check_platform() {
    step 1 "Checking platform..."
    if [[ -f /proc/device-tree/model ]] && grep -qi raspberry /proc/device-tree/model; then
        ok "Raspberry Pi: $(tr -d '\0' < /proc/device-tree/model)"
    else
        warn "Not detected as a Raspberry Pi — continuing anyway."
    fi
    if ! command -v apt-get >/dev/null; then
        fail "apt-get not found."
        exit 1
    fi
    if grep -qiE "(bookworm|trixie)" /etc/os-release 2>/dev/null; then
        ok "OS: supported (Bookworm/Trixie)"
    else
        warn "Unsupported OS. Bookworm or Trixie recommended."
    fi
    local kern
    kern=$(uname -r 2>/dev/null)
    info "Kernel: ${kern:-unknown}"
    info "Arch:   $(uname -m)"
}

# ---- [2] user account -------------------------------------------------------
# Passwords are NOT set here on purpose — nothing sensitive belongs in a
# script that's checked into git. Set them yourself after install:
#   sudo passwd sun
#   sudo passwd root
setup_user() {
    step 2 "Ensuring 'sun' user exists..."
    if ! id -u sun >/dev/null 2>&1; then
        useradd -m -s /bin/bash -G sudo sun
        info "created user sun"
    else
        usermod -aG sudo sun 2>/dev/null || true
        info "user sun already exists"
    fi
    ok "user sun ready — set its password with: sudo passwd sun"
}

# ---- [3] hardware ---------------------------------------------------------
enable_hardware() {
    step 3 "Enabling I2C (optional battery sensor only; no LCD HAT)..."
    local conf=""
    for c in /boot/firmware/config.txt /boot/config.txt; do
        [[ -f "$c" ]] && conf="$c" && break
    done
    local added=0
    if [[ -n "$conf" ]] && ! grep -q "^dtparam=i2c_arm=on" "$conf"; then
        echo "dtparam=i2c_arm=on" >> "$conf"
        info "added dtparam=i2c_arm=on"
        added=1
    fi
    # The INA219 battery sensor needs /dev/i2c-1, which only appears when the
    # i2c-dev module is loaded. No SPI/GPIO setup is needed without the HAT.
    if ! grep -q "^i2c-dev" /etc/modules 2>/dev/null; then
        echo "i2c-dev" >> /etc/modules
        info "added i2c-dev to /etc/modules"
        added=1
    fi
    modprobe i2c-dev >> "$LOG" 2>&1 || true
    if [[ $added -eq 1 ]]; then
        ok "I2C config updated"
    else
        ok "I2C config already up-to-date"
    fi
}

# ---- [4] packages ---------------------------------------------------------
_pkg_installed() {
    dpkg -s "$1" >/dev/null 2>&1
}

install_packages() {
    step 4 "Installing missing system packages..."

    local pkgs=(
        python3
        python3-smbus2 i2c-tools
        hostapd dnsmasq
        aircrack-ng reaver bully pixiewps hcxtools hcxdumptool
        wireless-tools iw iproute2
        network-manager wpasupplicant curl git avahi-daemon
        build-essential
        tailscale
    )

    # Only install what's missing (safe, fast re-run).
    local missing=()
    for pkg in "${pkgs[@]}"; do
        if _pkg_installed "$pkg"; then
            info "already installed: $pkg"
        else
            missing+=("$pkg")
        fi
    done

    if [[ ${#missing[@]} -eq 0 ]]; then
        ok "All ${#pkgs[@]} packages already installed — skipping apt."
    else
        info "apt update..."
        apt-get update -y >> "$LOG" 2>&1 || warn "apt update had warnings"

        # Add Tailscale repo (Bookworm has it, but ensure latest) — only when
        # tailscale is actually missing.
        if ! _pkg_installed tailscale; then
            # Use the running release's codename (bookworm/trixie/...) not a hardcode.
            local codename="bookworm"
            [[ -r /etc/os-release ]] && codename=$(. /etc/os-release && \
                echo "${VERSION_CODENAME:-bookworm}")
            info "adding Tailscale repo (raspbian/$codename)..."
            curl -fsSL "https://pkgs.tailscale.com/stable/raspbian/${codename}.noarmor.gpg" \
                | tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null 2>>"$LOG" || true
            curl -fsSL "https://pkgs.tailscale.com/stable/raspbian/${codename}.tailscale-keyring.list" \
                | tee /etc/apt/sources.list.d/tailscale.list >/dev/null 2>>"$LOG" || true
            apt-get update -y >> "$LOG" 2>&1 || true
        fi

        info "apt upgrade..."
        apt-get upgrade -y >> "$LOG" 2>&1 || warn "apt upgrade had warnings"

        local total=${#missing[@]}
        local i=0
        # install in small batches so progress is visible
        local batch=()
        for pkg in "${missing[@]}"; do
            batch+=("$pkg")
            i=$((i + 1))
            if [[ ${#batch[@]} -ge 4 ]] || [[ $i -eq $total ]]; then
                printf "\r       [%2d/%2d] installing: %-40s" "$i" "$total" "${batch[*]}"
                apt-get install -y --no-install-recommends "${batch[@]}" >> "$LOG" 2>&1 || warn "some packages may have failed"
                batch=()
            fi
        done
        echo
        ok "Installed $total missing package(s) (see $LOG for details)"
    fi

    # rockyou for on-box cracking. Pi OS has no `wordlists` package (that's Kali),
    # so fetch the plaintext copy directly. Optional — server-crack works without it.
    if [[ ! -f /usr/share/wordlists/rockyou.txt ]]; then
        info "downloading rockyou wordlist (~133MB)..."
        mkdir -p /usr/share/wordlists
        curl -fsSL -o /usr/share/wordlists/rockyou.txt \
            https://github.com/brannondorsey/naive-hashcat/releases/download/data/rockyou.txt \
            >> "$LOG" 2>&1 || true
    fi
    [[ -f /usr/share/wordlists/rockyou.txt ]] && ok "rockyou wordlist ready" \
        || warn "rockyou download failed (on-box crack unavailable; server-crack still works)"
}

# ---- [5] internal wifi naming ---------------------------------------------
name_internal_wifi() {
    step 5 "Naming internal WiFi -> wl0..."
    local f="/etc/systemd/network/10-wlan_internal.link"
    cat > "$f" <<'EOF'
[Match]
Driver=brcmfmac

[Link]
Name=wl0
EOF
    info "wrote $f (applies after reboot)"
    # DietPi masks 80-net-setup-link.rules, so .link files alone do not rename
    # the Broadcom device. Apply the same driver match explicitly as well.
    cat > /etc/udev/rules.d/70-wifibox-internal.rules <<'EOF'
SUBSYSTEM=="net", ACTION=="add", DRIVERS=="brcmfmac", NAME="wl0"
EOF
    # DietPi's ifupdown pins its standalone supplicant/DHCP to an interface.
    # Keep that management stanza on the onboard radio after USB enumeration
    # changes; NetworkManager installations without this stanza are untouched.
    python3 - <<'PY'
from pathlib import Path
import re
path = Path('/etc/network/interfaces')
if path.exists():
    text = path.read_text()
    if re.search(r'^iface wlan0 inet dhcp\s*$', text, re.M) and 'wpa-conf /etc/wpa_supplicant/wpa_supplicant.conf' in text:
        backup = path.with_name('interfaces.pre-wifibox-phone')
        if not backup.exists():
            backup.write_text(text)
        text = re.sub(r'^(allow-hotplug|auto) wlan0\s*$', r'\1 wl0', text, flags=re.M)
        text = re.sub(r'^iface wlan0 inet dhcp\s*$', 'iface wl0 inet dhcp', text, flags=re.M)
        path.write_text(text)
PY
    ok "Internal wifi -> wl0"
}


# ---- [6] sudoers ----------------------------------------------------------
setup_sudoers() {
    step 6 "Configuring passwordless sudo..."
    local f="/etc/sudoers.d/wifibox"
    cat > "$f" <<EOF
$USER ALL=(ALL) NOPASSWD: /usr/sbin/airmon-ng, /usr/sbin/airodump-ng, /usr/sbin/aireplay-ng, /usr/bin/aircrack-ng, /usr/bin/reaver, /usr/bin/bully, /usr/bin/hcxdumptool, /usr/sbin/iw, /usr/sbin/iwconfig, /usr/bin/nmcli, /usr/sbin/ip, /usr/bin/tailscale
EOF
    chmod 440 "$f"
    ok "sudoers: $f"
}

# ---- [7] systemd service --------------------------------------------------
setup_service() {
    step 7 "Installing auto-start service..."
    local f="/etc/systemd/system/wifibox.service"
    cat > "$f" <<EOF
[Unit]
Description=wifi-box v2 phone controller
# The controller is headless and independent of the phone/browser. It starts
# early; the access point units bring up wl0 and wifibox.local.
After=basic.target

[Service]
Type=simple
User=root
WorkingDirectory=$PROJECT_DIR
ExecStart=/usr/bin/python3 $PROJECT_DIR/main.py
Restart=on-failure
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable wifibox.service >> "$LOG" 2>&1 || true
    ok "wifibox.service enabled (auto-start on boot)"
}

# Local discovery and a per-install login secret. Hotspot passwords are entered
# separately with: sudo python3 -m controller.private --hotspot
setup_phone_controller() {
    install -d -m 700 /etc/wifibox
    (cd "$PROJECT_DIR" && python3 -m controller.private) >> "$LOG" 2>&1
    # Write hostapd/dnsmasq/static-IP config and enable the AP units. Use
    # --no-start so SSH over the current home Wi-Fi survives until reboot;
    # `sudo python3 -m network.access_point --apply` switches immediately.
    (cd "$PROJECT_DIR" && python3 -m network.access_point --no-start) >> "$LOG" 2>&1 \
        || warn "Access point configuration failed (see $LOG)"
    install -d /etc/avahi/services
    cat > /etc/avahi/services/wifibox.service <<'EOF'
<?xml version="1.0" standalone="no"?>
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name>WiFi Box Controller</name>
  <service><type>_http._tcp</type><port>8080</port></service>
</service-group>
EOF
    # Avahi's advertised hostname can differ from the Pi's SSH hostname.
    python3 - <<'PY'
from pathlib import Path
import re
path = Path('/etc/avahi/avahi-daemon.conf')
text = path.read_text()
if re.search(r'^\s*host-name=', text, re.M):
    text = re.sub(r'^\s*host-name=.*$', 'host-name=wifibox', text, flags=re.M)
else:
    text = text.replace('[server]', '[server]\nhost-name=wifibox', 1)
path.write_text(text)
PY
    systemctl enable --now avahi-daemon >> "$LOG" 2>&1
    systemctl restart avahi-daemon >> "$LOG" 2>&1
    ok 'Phone controller ready: blank AP SSID, AP password in /etc/wifibox/controller.json; login password 246824'
}

# ---- [7b] usb wedge watchdog ------------------------------------------------
# The RTL8822BU external adapter's in-kernel driver (rtw88_8822bu) can wedge
# its USB firmware under sustained monitor-mode/reaver traffic — the chip
# stops answering register writes and eventually drops off the bus entirely.
# This watches the kernel log for that failure signature and resets the
# adapter's USB port at the first sign of it, before it goes fully dead.
setup_usb_watchdog() {
    # rtw88 USB firmware hardening — prevents the adapter from wedging its USB
    # firmware under sustained monitor/reaver traffic (the "leave idle/ips
    # failed" -> error -71 -> device drops off the bus problem). On the Pi Zero 2 W
    # VBUS is hardwired and dwc_otg can't hot-reset, so a hard wedge needs a
    # reboot — these options stop it from happening in the first place.
    cat > /etc/modprobe.d/rtw88.conf <<'EOF'
options rtw88_core disable_lps_deep=Y
options rtw88_usb switch_usb_mode=N
EOF
    info "wrote /etc/modprobe.d/rtw88.conf (disable_lps_deep, switch_usb_mode=N)"

    # Keep USB runtime autosuspend off for the RTL8822BU; autosuspend during
    # monitor/attack traffic is another firmware-wedge trigger.
    cat > /etc/udev/rules.d/99-wifibox-rtl8822bu.rules <<'EOF'
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="0bda", ATTR{idProduct}=="b812", ATTR{power/control}="on", ATTR{power/autosuspend_delay_ms}="-1000"
EOF
    udevadm control --reload-rules >> "$LOG" 2>&1 || true
    udevadm trigger --subsystem-match=usb >> "$LOG" 2>&1 || true

    # Disable NetworkManager Wi-Fi power save too (rtw88 USB firmware can wedge
    # waking from PS). conf.d is read alphabetically, so zz- wins over defaults.
    cat > /etc/NetworkManager/conf.d/zz-wifibox-wifi-powersave-off.conf <<'EOF'
[connection]
wifi.powersave = 2
EOF
    systemctl reload NetworkManager >> "$LOG" 2>&1 || true

    chmod +x "$PROJECT_DIR/attack/usb_watchdog.sh"
    # The old watchdog hammered unbind/modprobe/buspower every 8s after the
    # adapter dropped off the bus. Keep the safe script for manual use, but
    # do not enable the service; recovery is handled by attack/interface.py.
    systemctl disable --now wifi-usb-watchdog.service >> "$LOG" 2>&1 || true
    rm -f /etc/systemd/system/wifi-usb-watchdog.service
    systemctl daemon-reload >> "$LOG" 2>&1 || true
    ok "USB autosuspend disabled for RTL8822BU; unsafe wedge watchdog disabled"
}

# ---- [8] tailscale ----------------------------------------------------------
setup_tailscale() {
    step 8 "Tailscale setup..."
    if ! command -v tailscale >/dev/null; then
        warn "tailscale not installed."
        return
    fi
    if tailscale status >/dev/null 2>&1; then
        local ip
        ip=$(tailscale ip -4 2>/dev/null || echo "?")
        ok "tailscale up — IP: $ip"
    else
        warn "Run 'sudo tailscale up' to authenticate."
        warn "  Server: 100.124.251.39"
    fi
    # On-demand: don't start tailscaled at boot (~1.7s faster). The app starts it
    # when Upload/Connect need it (network/tailscale.py _start_daemon).
    systemctl disable tailscaled.service >/dev/null 2>&1 && ok "tailscaled on-demand" || true
}

# ---- [9] project files ----------------------------------------------------
setup_project() {
    step 9 "Setting up project files..."
    mkdir -p "$PROJECT_DIR"
    if [[ -f "$PROJECT_DIR/main.py" ]]; then
        chown -R "$USER":"$USER" "$PROJECT_DIR" 2>/dev/null || true
        [[ -f "$PROJECT_DIR/cracked.json" ]] || echo '[]' > "$PROJECT_DIR/cracked.json"
        chown "$USER":"$USER" "$PROJECT_DIR/cracked.json" 2>/dev/null || true
        ok "Files at $PROJECT_DIR"
        local count
        count=$(find "$PROJECT_DIR" -name '*.py' | wc -l)
        info "$count Python files, $(du -sh "$PROJECT_DIR" 2>/dev/null | cut -f1) total"
    else
        warn "No main.py found at $PROJECT_DIR — did you clone the repo?"
    fi

    # Build the OneShot-C binary (architecture-specific, so compile on-device).
    if [[ -f "$PROJECT_DIR/tools/oneshot/oneshot.c" ]]; then
        info "building OneShot-C (tools/oneshot/oneshot)..."
        if make -C "$PROJECT_DIR/tools/oneshot" >> "$LOG" 2>&1; then
            ok "OneShot-C built"
        else
            warn "OneShot-C build failed (oneshot pixie step will be skipped)"
        fi
    fi
}

# ---- [10] verification ------------------------------------------------------
verify() {
    step 10 "Verifying installation..."
    local pass=0 failc=0
    local check
    declare -A checks=(
        ["airodump-ng"]="command -v airodump-ng"
        ["aireplay-ng"]="command -v aireplay-ng"
        ["aircrack-ng"]="command -v aircrack-ng"
        ["reaver"]="command -v reaver"
        ["bully"]="command -v bully"
        ["hcxdumptool"]="command -v hcxdumptool"
        ["oneshot"]="test -x $PROJECT_DIR/tools/oneshot/oneshot"
        ["hostapd"]="command -v hostapd"
        ["dnsmasq"]="command -v dnsmasq"
        ["smbus2"]="python3 -c 'import smbus2'"
        ["tailscale"]="command -v tailscale"
    )
    # project import
    if python3 -c "import sys; sys.path.insert(0,'$PROJECT_DIR'); import main" 2>/dev/null; then
        ok "project imports OK"
        pass=$((pass+1))
    else
        fail "project import failed (see journal)"
        failc=$((failc+1))
    fi

    for label in airodump-ng aireplay-ng aircrack-ng reaver bully hcxdumptool oneshot hostapd dnsmasq smbus2 tailscale; do
        if eval "${checks[$label]}" 2>/dev/null; then
            ok "$label"
            pass=$((pass+1))
        else
            warn "$label"
        fi
    done

    echo
    info "---"
    info "Passed: $pass  |  Warnings: $failc"
    info "Full log: $LOG"
}

# ---- main -----------------------------------------------------------------
main() {
    need_root
    : > "$LOG"

    echo
    echo -e "\e[1;36m  ╔══════════════════════════════════╗\e[0m"
    echo -e "\e[1;36m  ║      wifi-box v2  installer      ║\e[0m"
    echo -e "\e[1;36m  ╚══════════════════════════════════╝\e[0m"
    echo

    check_platform
    setup_user
    enable_hardware
    install_packages
    name_internal_wifi
    setup_sudoers
    setup_service
    setup_usb_watchdog
    setup_tailscale
    setup_project
    setup_phone_controller
    verify

    echo
    echo -e "\e[1;32m  ╔══════════════════════════════════╗\e[0m"
    echo -e "\e[1;32m  ║      Install complete!           ║\e[0m"
    echo -e "\e[1;32m  ╚══════════════════════════════════╝\e[0m"
    echo
    if [[ -t 0 ]]; then
        read -r -p "  Reboot now to apply SPI/I2C + wl0? [Y/n] " resp
        case "$resp" in
            n|N|no) say "Reboot later: sudo reboot" ;;
            *) reboot ;;
        esac
    else
        # No TTY on stdin (e.g. run over `ssh host sudo bash install.sh`) — an
        # unattended reboot here would drop the SSH session with no warning.
        say "No TTY detected — skipping auto-reboot."
        say "Run 'sudo reboot' manually to apply SPI/I2C + wl0."
    fi
}

main "$@"

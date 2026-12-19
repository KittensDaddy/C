#!/usr/bin/env bash
# wifit3-style handoff for the RTL8822BU USB adapter.
#
# Wifit3 drives the RTL8822BU from userland (its rtl8822bu_dkms PyUSB driver),
# so it needs two things on Linux:
#   1. a udev rule granting the invoking user/group raw USB access;
#   2. a modprobe blacklist for the kernel driver bound to the card, so the
#      kernel does not upload firmware before wifit3 claims the cold device.
#
# This script prepares/applies/removes exactly those files without installing
# wifit3 itself. Applying hands the card to userland: the kernel wlan0 netdev
# disappears, so wifibox/reaver/airodump cannot use it while the rules are
# active. Removing the rules + replugging restores the kernel driver.
#
# Usage (apply/remove need root; run via sudo so the udev rule gets the right
# group/user):
#   ./tools/wifit3_handoff.sh check       # inspect card, modules and planned files
#   ./tools/wifit3_handoff.sh dry-run     # print the exact files, change nothing
#   sudo ./tools/wifit3_handoff.sh apply  # install rules, unload module; then replug
#   sudo ./tools/wifit3_handoff.sh remove # delete rules; replug restores kernel driver
#
# Keep the card plugged in when running apply: wifit3's module discovery reads
# the plugged device's sysfs driver/modalias. Apply, then unplug and replug.

set -u

RULE_DIR="${RULE_DIR:-/etc/udev/rules.d}"
MODPROBE_DIR="${MODPROBE_DIR:-/etc/modprobe.d}"
SYSFS_USB="${SYSFS_USB:-/sys/bus/usb/devices}"
KEY="rtl8822bu"
RULE_FILE="$RULE_DIR/60-wifit3-$KEY.rules"
BLACKLIST_FILE="$MODPROBE_DIR/wifit3-$KEY.conf"
FALLBACK_MODULE="rtw88_8822bu"

# Every RTL8822BU VID:PID claimed by wifit3's chips/rtl8822bu_dkms package.
RTL8822BU_IDS=(
  2357:0138 2357:012d 2357:0115 2357:012e 2357:0116 2357:0117
  0bda:b812 0bda:b82c 0bda:b81a
  0b05:1841 0b05:184c 0b05:19aa
  2001:331e 2001:331c 13b1:0043 13b1:0045 0846:9055
  7392:b822 7392:c822 7392:d822 7392:e822 7392:f822
  2c4e:0107 2c4e:010a 0411:03d1 0411:03d0 04ca:8602 056e:4011
  0b05:1870 0b05:1874 0bda:2102 0e66:0025
  2001:331f 2001:3322 20f4:805a 20f4:808a
)

# wifit3 setup/linux.py _NEVER_BLACKLIST: shared stack / Bluetooth must never
# be blacklisted (modprobe blacklist is module-global).
NEVER_BLACKLIST=" usbcore usbfs usbhid rfkill mac80211 cfg80211 ath ath9k_common ath9k_hw btusb bluetooth btrtl btintel btbcm btmtk "

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

need_root() {
  [ "$(id -u)" -eq 0 ] || die "run with sudo (needs to write $RULE_DIR and $MODPROBE_DIR)"
}

invoker_user() {
  local u="${SUDO_USER:-$(id -nu)}"
  if [ "$u" = root ] && id sun >/dev/null 2>&1; then u=sun; fi
  printf '%s' "$u"
}

# wifit3 emits GROUP="sudo"/"wheel" when the user is in one, otherwise OWNER=<user>.
access_clause() {
  local u="${1:-$(invoker_user)}" g
  for g in sudo wheel; do
    if id -nG "$u" 2>/dev/null | tr ' ' '\n' | grep -qx "$g"; then
      printf 'GROUP="%s", MODE="0660"' "$g"
      return
    fi
  done
  printf 'OWNER="%s", MODE="0600"' "$u"
}

matching_dirs() {
  local d v p id
  for d in "$SYSFS_USB"/*; do
    [ -f "$d/idVendor" ] && [ -f "$d/idProduct" ] || continue
    v=$(tr '[:upper:]' '[:lower:]' < "$d/idVendor")
    p=$(tr '[:upper:]' '[:lower:]' < "$d/idProduct")
    id="$v:$p"
    for want in "${RTL8822BU_IDS[@]}"; do
      if [ "$id" = "$want" ]; then printf '%s\n' "$d"; break; fi
    done
  done
}

# Discover leaf kernel modules the same way wifit3 does:
# bound driver(s) from sysfs + modprobe -R on device/interface modaliases,
# minus shared stack. Fall back to rtw88_8822bu when nothing is found.
discover_modules() {
  local mods="" d intf link name mod alias out
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    for intf in "$d"/*:*; do
      [ -d "$intf" ] || continue
      link="$intf/driver"
      if [ -L "$link" ]; then
        name=$(basename "$(readlink "$link")")
        mods="$mods $name"
        if [ -L "$link/module" ]; then
          mod=$(basename "$(readlink "$link/module")")
          mods="$mods $mod"
        fi
      fi
    done
    alias=""
    [ -f "$d/modalias" ] && alias=$(cat "$d/modalias" 2>/dev/null)
    for a in $alias $(cat "$d"/*/modalias 2>/dev/null); do
      [ -n "$a" ] || continue
      if command -v modprobe >/dev/null 2>&1; then
        out=$(modprobe -R "$a" 2>/dev/null || true)
        for name in $out; do mods="$mods $name"; done
      fi
    done
  done < <(matching_dirs)

  local filtered=""
  for name in $mods; do
    case "$NEVER_BLACKLIST" in
      *" $name "*) continue ;;
    esac
    case " $filtered " in
      *" $name "*) ;;
      *) filtered="$filtered $name" ;;
    esac
  done
  filtered=$(printf '%s\n' $filtered | sort -u | tr '\n' ' ' | sed 's/[[:space:]]*$//')
  if [ -z "$filtered" ]; then
    filtered="$FALLBACK_MODULE"
  fi
  printf '%s' "$filtered"
}

udev_text() {
  local u clause
  u=$(invoker_user)
  clause=$(access_clause "$u")
  printf '# wifit3 device-access rule: RTL8822BU (rtl8822bu)\n\n'
  local id vid pid
  for id in "${RTL8822BU_IDS[@]}"; do
    vid=${id%:*}; pid=${id#*:}
    printf 'SUBSYSTEM=="usb", ATTR{idVendor}=="%s", ATTR{idProduct}=="%s", %s\n' "$vid" "$pid" "$clause"
  done
}

blacklist_text() {
  local modules="$1" m
  cat <<EOF
# wifit3 hands RTL8822BU (rtl8822bu) to userland.
# Stops the kernel driver binding + uploading firmware (which taints the cold-boot state
# the wifit3 port replays). Delete this file (uninstall) to return the card to normal.

EOF
  for m in $modules; do
    printf 'blacklist %s\n' "$m"
    printf 'install %s /bin/true\n' "$m"
  done
}

usb_node() {
  local d bus dev
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    bus=$(cat "$d/busnum" 2>/dev/null); dev=$(cat "$d/devnum" 2>/dev/null)
    [ -n "$bus" ] && [ -n "$dev" ] || continue
    printf '/dev/bus/usb/%03d/%03d\n' "$bus" "$dev"
  done < <(matching_dirs)
}

show_check() {
  local d mods
  say "Target: RTL8822BU (wifit3 setup key: $KEY)"
  say "udev rule:  $RULE_FILE"
  say "blacklist:  $BLACKLIST_FILE"
  say "access:     $(access_clause "$(invoker_user)")"
  say ""
  say "Matching USB devices:"
  local found=0
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    found=1
    say "  $d ($(cat "$d/idVendor"):$(cat "$d/idProduct"))"
    for intf in "$d"/*:*; do
      [ -d "$intf" ] || continue
      say "    $(basename "$intf") driver=$(basename "$(readlink "$intf/driver" 2>/dev/null)" 2>/dev/null || echo none)"
    done
    say "    node=$(usb_node | head -n1)"
  done < <(matching_dirs)
  [ "$found" -eq 1 ] || say "  (none plugged in; apply would use fallback module $FALLBACK_MODULE)"
  mods=$(discover_modules)
  say ""
  say "Kernel module(s) to blacklist: ${mods:-none}"
  say "States: rule=$([ -e "$RULE_FILE" ] && echo present || echo absent) blacklist=$([ -e "$BLACKLIST_FILE" ] && echo present || echo absent)"
  say ""
  say "Order: apply while card is plugged -> unplug and replug -> run wifit3."
  say "Removing rules + replug returns the card to the kernel driver."
}

do_dry_run() {
  local mods
  mods=$(discover_modules)
  say "=== $RULE_FILE ==="
  udev_text
  say ""
  say "=== $BLACKLIST_FILE ==="
  blacklist_text "$mods"
}

do_apply() {
  local mods u node
  need_root
  mods=$(discover_modules)
  u=$(invoker_user)
  say "This hands RTL8822BU to userland (wifit3)."
  say "It will write:"
  say "  $RULE_FILE"
  say "  $BLACKLIST_FILE"
  say "Blacklisted module(s): $mods"
  say "The kernel wlan0 netdev will disappear after modprobe -r/replug;"
  say "wifibox/reaver/airodump cannot use the card until you run remove + replug."
  if [ "${1:-}" != "--yes" ]; then
    printf 'Type YES to continue: '
    read -r answer
    [ "$answer" = YES ] || die "cancelled"
  fi
  mkdir -p "$RULE_DIR" "$MODPROBE_DIR"
  udev_text > "$RULE_FILE.tmp" && chmod 0644 "$RULE_FILE.tmp" && mv "$RULE_FILE.tmp" "$RULE_FILE"
  blacklist_text "$mods" > "$BLACKLIST_FILE.tmp" && chmod 0644 "$BLACKLIST_FILE.tmp" && mv "$BLACKLIST_FILE.tmp" "$BLACKLIST_FILE"
  if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
  fi
  if [ -n "$mods" ]; then
    # Best-effort, same as wifit3: frees the warm card now. Fails harmlessly if
    # another card holds the module.
    modprobe -r $mods 2>/dev/null || true
  fi
  node=$(usb_node | head -n1)
  if [ -n "$node" ] && [ -e "$node" ]; then
    if id -nG "$u" 2>/dev/null | tr ' ' '\n' | grep -qx sudo; then
      chgrp sudo "$node" 2>/dev/null || true
      chmod 0660 "$node" 2>/dev/null || true
    else
      chown "$u" "$node" 2>/dev/null || true
      chmod 0600 "$node" 2>/dev/null || true
    fi
  fi
  say ""
  say "Installed. UNPLUG and REPLUG the RTL8822BU now (required: the kernel warmed the chip)."
  say "After replug, no wlan0 will appear in the kernel; run wifit3 so it opens the raw USB device."
}

do_remove() {
  need_root
  rm -f "$RULE_FILE" "$BLACKLIST_FILE"
  if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
  fi
  say "Removed $RULE_FILE and $BLACKLIST_FILE."
  say "Unplug and replug the RTL8822BU to restore the normal kernel Wi-Fi driver."
}

cmd="${1:-check}"
case "$cmd" in
  check) show_check ;;
  dry-run|dryrun) do_dry_run ;;
  apply) shift || true; do_apply "${1:-}" ;;
  remove) do_remove ;;
  -h|--help|help) sed -n '1,30p' "$0" ;;
  *) die "unknown command '$cmd' (use check, dry-run, apply, remove)" ;;
esac

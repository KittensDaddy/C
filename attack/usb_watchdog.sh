#!/bin/bash
# wifi-usb-watchdog: watches the kernel log for the rtw88_8822bu USB wedge
# signature. Only attempts a reset while the device is still enumerated; once
# it has dropped off the bus it stops (repeated modprobe/unbind/buspower loops
# made things worse and left the port off). Off-bus recovery is handled once
# by attack/interface.py recover_external_usb (writes 1 to buspower).
LOG=/var/log/wifi-usb-watchdog.log
LAST_RESET=0
COOLDOWN=30
BUSPOWER=/sys/devices/platform/soc/3f980000.usb/buspower

log() {
    echo "$(date '+%F %T') $*" >> "$LOG" 2>/dev/null || true
}

usb_dev_present() {
    local d vid
    for d in /sys/bus/usb/devices/*; do
        [ -e "$d/idVendor" ] || continue
        vid=$(cat "$d/idVendor" 2>/dev/null)
        [ "$vid" = "0bda" ] && return 0
    done
    return 1
}

wireless_usb_present() {
    local net devpath
    for net in /sys/class/net/*; do
        [ -e "$net/wireless" ] || continue
        devpath=$(readlink -f "$net/device" 2>/dev/null)
        case "$devpath" in
            */usb*) return 0 ;;
        esac
    done
    return 1
}

reset_early_wedge() {
    local d bus num
    d=$(resolve_usbdev)
    log "early wedge — reset USB $d"
    if [ -e "/sys/bus/usb/devices/$d/authorized" ]; then
        echo 0 > "/sys/bus/usb/devices/$d/authorized" 2>/dev/null
        sleep 1
        echo 1 > "/sys/bus/usb/devices/$d/authorized" 2>/dev/null
        sleep 1
    fi
    bus=$(cat "/sys/bus/usb/devices/$d/busnum" 2>/dev/null)
    num=$(cat "/sys/bus/usb/devices/$d/devnum" 2>/dev/null)
    if [ -n "$bus" ] && [ -n "$num" ] && [ -x /usr/bin/usbreset ]; then
        /usr/bin/usbreset "$bus/$num" 2>/dev/null || true
        sleep 1
    fi
}

resolve_usbdev() {
    local net devpath
    for net in /sys/class/net/*; do
        [ -e "$net/wireless" ] || continue
        devpath=$(readlink -f "$net/device" 2>/dev/null)
        case "$devpath" in
            */usb*) basename "$(dirname "$devpath")"; return ;;
        esac
    done
    for d in /sys/bus/usb/devices/*; do
        [ -e "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor" 2>/dev/null)" = "0bda" ] && basename "$d" && return
    done
    echo "1-1"
}

journalctl -kf -o cat 2>/dev/null | while read -r line; do
    case "$line" in
        *rtw_usb_reg_sec*|*"failed to download firmware"*|*"idle state failed"*|*"ips state"*|*"device descriptor read"*"error -71"*|*"device not accepting address"*|*"USB disconnect"*|*"error -110"*|*"error -19"*)
            now=$(date +%s)
            if [ $((now - LAST_RESET)) -lt $COOLDOWN ]; then
                continue
            fi
            LAST_RESET=$now
            if wireless_usb_present; then
                reset_early_wedge
            elif usb_dev_present; then
                log "wedge with USB device on bus but no netdev — reload rtw88"
                modprobe -r rtw88_8822bu rtw88_usb rtw88_8822b rtw88_core 2>/dev/null || true
                sleep 1
                modprobe rtw88_8822bu 2>/dev/null || true
            else
                log "adapter off USB bus — skipping reset loop (replug or buspower re-enable)"
            fi
            ;;
    esac
done

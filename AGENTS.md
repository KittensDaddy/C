# wifi-box v2 — Agent Context

Pi: `sun@cybercat` / `sun@192.168.1.83` (DietPi/Bookworm), **no LCD HAT**
(removed), external USB WiFi (**RTL8822BU** / `rtw88_8822bu`).
Internal `wl0` now runs the Pi-hosted access point (`192.168.50.1`, blank
NBSP SSID, AP password `11200011`); controller login password `246824` with
username left blank. Once the AP is applied, SSH only works after joining the
Pi's blank Wi-Fi SSID (unless Ethernet). SSH password often `1120`.
Keep **main** and **ipcam** in sync when pushing.

## Current state

Native attack engine (no wifite2): `airodump-ng`/`aireplay-ng` (WPA handshake) and
`reaver`/`bully` + **OneShot** (WPS pixie) driven directly — structured logs, no
stdout scraping of a wrapper. Headless controller: `main.py` → `controller.service`,
web app at `http://wifibox.local:8080` / `192.168.50.1:8080`.
**Push → Pi `git pull` / reset → `sudo systemctl restart wifibox`.**

## Workflow — test on the Pi BEFORE commit/push

SSH key auth works (`sun@192.168.1.83`, no password). For any code fix/update:

1. Edit locally, then copy changed files straight to the Pi and test there:
   ```bash
   scp attack/orchestrator.py sun@192.168.1.83:~/C/attack/
   ssh sun@192.168.1.83 'sudo systemctl restart wifibox; systemctl is-active wifibox; tail -n 20 ~/C/wifibox.log'
   ```
2. Only after it works on the Pi: `git commit` + `git push`, then sync both
   branches (`main` + `ipcam`).

Pi git pulls corrupt easily (empty `.git/objects` files — see Known issues):
`git pull` fails silently with `error: object file ... is empty` / `fatal: bad
object HEAD` and the working tree stays on old code. Recovery:
```bash
ssh sun@192.168.1.83 'cd ~/C && find .git/objects -type f -empty -delete && git fetch origin && git reset --hard origin/main'
```

### PIXIE Rush (bake-off) — latest WPS path

Per AP (pixie-dust only; **no online PIN grind**, **no vendor-PIN probes**):

1. **reaver `-K`** (monitor) — soft-bail no beacon (~15s) / no assoc (~35s) /
   no M3 after M1 (~18s); ~12s in-session hold after PIN for PSK before kill
2. **OneShot-C `-K`** (managed on **external** iface only, ≤25s) — runs after any
   reaver fail except "no assoc" (monitor `no beacon` ≠ managed-mode WPS fail)
3. **GETPSK** (`reaver -p`) — 8s cool + 45s first try; pin-without-psk queued for
   **post-list retry** (45s cool, signal-sorted, 120s)
4. Abort GETPSK early on repeated deauth

Preset: `band=Both`, `min_signal=Off`, `ignore_cracked=True`, `scan=15`, `wps_time=60`.
Target order: **2.4 GHz first**, then known-WPS, then signal.

### Experiment logs (tune from these)

```bash
grep -aE 'wps-method|wps-ap|wps-metric|run-metric|targets:|run-start' ~/C/wifibox.log
```

- `wps-method` — each attempt (`reaver_pixie` / `oneshot_pixie` / `getpsk` / `getpsk_retry`)
- `wps-ap` — per-AP winner / pin_from / psk_from
- `run-metric` — session totals (`win_reaver`, `win_oneshot`, `psk_retry`, …)
- `targets: scan=N after_filter=M` — empty list diagnosis

### What works (verified on dev machine)
- All modules compile + import; full app runs headless without GPIO/LCD
- WPA handshake capture (airodump pcap + aircrack handshake check), optional PMKID
- WPS pixie + OneShot fallback; PIN vs PSK; Cracked detail → Recover PSK
- Post-Rush GETPSK retry for pin-without-psk
- Multi-BSSID include/exclude, band + signal filters, presets
- cracked_store: corrupt-tolerant JSON + upload state + MAC merge + `update_cracked()`
- Connect: wpa_supplicant primary; restore home Wi‑Fi on failure
- USB: `ensure_external(recover=False)` by default (fast sysfs); recover only when
  card is actually gone (cooldown, short stepwise revive)
- CommandPreview shows **before** any USB recover
- Scan: iw capped → iwlist → nmcli; if fresh scan empty, reuse `last_scan`
- IP-camera module (web "Cams" tab): stdlib only; Xiongmai-heavy Shopee cams;
  unauth → vuln probes → brand default creds

### To test after pull on Pi
```bash
cd ~/C && git fetch origin && git reset --hard origin/main   # prefer reset if pull corrupts
sudo systemctl restart wifibox
systemctl status wifibox wifibox-ap wifibox-dnsmasq wifibox-ap-ip
iwconfig                          # wl0 = AP (Master/Managed AP), external USB (wlan1)
tail -f ~/C/wifibox.log
```
Controller: join blank NBSP SSID (password `11200011`), open
`http://wifibox.local:8080` or `http://192.168.50.1:8080`, username blank,
password `246824`. Apply AP live with `sudo python3 -m network.access_point --apply`
(will drop home Wi-Fi SSH); installer uses `--no-start` and waits for reboot.

### Dependency notes
- **Attack tools:** aircrack-ng, aireplay-ng, airodump-ng, reaver, bully, hcxdumptool
  (+ hcxpcapngtool), **pixiewps**, **wpasupplicant** (OneShot)
- **Vendored:** `tools/oneshot/` = OneShot-C (`nikita-yfh/OneShot-C`) — compiled
  binary `oneshot` (needs `build-essential`; built by `install.sh`). No pip.
- **Tool versions (current via apt):** reaver 1.6.6 (t6x fork), pixiewps 1.4.2,
  bully 1.4 — no from-source builds needed.
- **UI/HW:** python3, hostapd, dnsmasq, smbus2 (INA219, optional), avahi-daemon. No LCD/GPIO/PIL/spidev/lgpio.
- Not installed on purpose: wifite2, hashcat, macchanger, dnsutils, pip/setuptools,
  DKMS RTL8192EU (in-tree `rtl8xxxu` / rtw88 handles monitor on 6.x).

### File map
```
main.py              headless entry → controller.service
controller/          web server, jobs (scan/auto/preview/run/cameras/crack), private creds, static app
network/access_point hostapd + dnsmasq + static IP AP setup (blank SSID, 192.168.50.1)
network/ssid.py      decode iw/supplicant SSID escapes
attack/              native engine, scanner, WPS, WPA, PMKID, modprobe/watchdog, cameras, crack
config.py            paths, presets, exclusions, INA219 constants
cracked_store.py     cracked.json + upload_state + merge_by_bssid
camera_store.py      cameras.json
hardware/battery.py  INA219 battery (optional)
install.sh           fresh-Pi setup (hostapd/dnsmasq, headless service, OneShot build)
docs/phone-controller.md  phone/AP/login/features guide
tests/test_phone_controller.py  offline controller/AP/job/http regressions
tools/oneshot/       vendored OneShot-C (source + Makefile + vulnwsc.txt)
```
### LCD HAT (removed)
`ui/`, `hardware/display.py`, `buttons.py`, `gpio.py`, `LCD_1in44.py` and the
old `network/controller_link.py` were removed. Do not reintroduce LCD/GPIO
imports into the startup path.

### External USB (RTL8822BU) — why it "dies"
Sustained monitor/reaver wedges firmware; dmesg often shows `leave idle/ips failed`,
`failed to download firmware`, USB **error -71**, then device gone from bus.

**On the Pi Zero 2 W a hard wedge (device dropped off the bus, `error -71`)
can NOT be recovered in software — only a reboot works.** Verified empirically:
VBUS is hardwired (no software power cut), `usbreset` can't reset the root hub,
and unbind/rebind of the built-in `dwc_otg` platform driver OOPSes/hangs. A
reboot works because it resets the whole SoC + USB PHY.

So the real fix is **prevention** (already written by `install.sh`):
`/etc/modprobe.d/rtw88.conf` → `options rtw88_core disable_lps_deep=Y` +
`options rtw88_usb switch_usb_mode=N`. Recovery (`attack/interface.py`
`recover_external_usb`, watchdog `attack/usb_watchdog.sh`) now tries, in order:
full rtw88 stack reload → `authorized` toggle + `usbreset` (early wedge, device
still enumerable) → usb unbind/rebind → bus power. Only the early wedge is
recoverable; hard death still needs reboot.

### Known issues / ops lessons
- Pixie PIN without PSK is not connectable — use Cracked → Recover PSK (or wait
  for post-list GETPSK retry).
- Main loop blocks during attacks; KEY1/KEY3 stop via monitor thread.
- **Never** auto-run full USB recover before CommandPreview / every menu —
  it made the UI feel hung (~10–20s).
- OneShot must use **external** managed iface (not `wlan0`); matching
  `startswith("wlan")` previously stole the internal radio.
- Vendor PIN grind removed — it stuck Rush on AP #1 for minutes.
- “no targets” is usually **scan empty** (`iw` timeout on wedged USB), not
  filters — check `targets: scan=0` in log; Scan & Attack first fills last_scan.
- **Pi git corruption:** failed pull can zero `.py` files → crash loop, blank
  menu. Fix: `git fetch && git reset --hard origin/main` or reclone; preserve
  `cracked.json`. Do not leave empty objects in `.git/objects`.
- Branches `main` and `ipcam` should stay fast-forward synced after pushes.

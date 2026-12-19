# wifi-box v2

Portable WiFi security testing box for Raspberry Pi, controlled from your phone
over the Pi's own Wi-Fi access point (no LCD HAT needed). A native attack engine drives `airodump-ng`/`aireplay-ng` (WPA
handshake capture) and `reaver`/`bully` (WPS pixie-dust) directly — no wifite2,
no terminal-output scraping. Captures handshakes, cracks PSKs on demand (on-box
or on your server), and uploads results over Tailscale.

Built for **Raspberry Pi OS Bookworm Lite (64-bit)**.

## Features

- Headless Pi-hosted WPA2 access point + mobile web controller (4 tabs + Cams/System)
- Guest login form: username must be blank, static controller password
- Native WPA handshake capture + WPS pixie-dust (optional PMKID), 2.4 & 5 GHz
- Simple wifite-style "Scan & attack all eligible" plus hand-picked targets
- Multi-BSSID include/exclude filters, max targets, timing settings
- Structured live attack progress, activity console, Stop, persistent jobs
- Manual cracking only — on-box (`aircrack-ng`, rockyou) or offload to the server
- Camera discovery/probing, System diagnostics, capture downloads
- Uses external USB WiFi for attacks; internal card (wl0) runs the AP
- Auto-start via systemd; phone disconnects do not stop jobs

## Quick install (fresh Pi)

```bash
cd ~/C && sudo bash install.sh
```

The script (shows progress + spinners):
1. Checks platform (Pi model, OS version)
2. Enables I2C only (optional battery sensor; no LCD/SPI/GPIO)
3. Installs system packages (attack tools, `hostapd`, `dnsmasq`, rockyou)
4. Names internal WiFi `wl0` via systemd/udev
5. Grants passwordless sudo for attack tools
6. Creates the headless `wifibox.service`
7. Configures the Pi access point (blank SSID, AP password `11200011`) + Avahi
8. Sets up project directory + cracked.json
9. Verifies all tools and modules

### After install

```bash
# Authenticate Tailscale (do once)
sudo tailscale up

# Restart to apply I2C/wl0 naming and the access point
sudo reboot
```

## Usage

### Connect from your phone

1. Join the Pi's access point. The SSID looks blank (it is a non-breaking space);
   pick the empty network name. AP password: `11200011`.
2. Open `http://wifibox.local:8080` or `http://192.168.50.1:8080`.
3. Leave **Username blank**, enter controller password `246824`, and sign in.
   Any non-empty username is rejected.

The AP has no internet uplink; keep mobile data enabled for internet and choose
to stay connected to the Pi's Wi-Fi. Closing the browser or locking the phone
does not stop the Pi, the AP, or a running job. Reconnect and reopen the page
to see the same job state.

### Controller tabs

- **Networks** — scan with the external USB adapter, filter by band/signal, and
  select target networks for review.
- **Run** — choose a mode (Pixie, OneShot, WPS Pixie + OneShot, PMKID, or WPA
  Handshake). **Scan & attack all eligible** scans and attacks automatically
  using current settings; **Review selected networks** runs only hand-picked
  targets after a command preview. Shows phase, target, countdown, counters,
  Stop, and an activity console.
- **Results** — recovered passwords, WPS PIN-only entries, capture downloads,
  and manual **Crack on-box** or **Upload to server** actions.
- **Cams** — scan the local subnet, probe discovered cameras, and view saved
  camera credentials/streams.
- **System** — adapter/interfaces, tool availability, battery, Tailscale, and
  AP/login configuration summary.
- **Settings** — timing, maximum targets per auto attack, excluded names/BSSIDs,
  band/signal filters, skip-cracked, and device status. Settings persist in
  `cracked.json` and cannot change while a job runs.

### Attack modes and presets

| Mode | Use case |
|------|----------|
| **Pixie** | reaver pixie-dust |
| **OneShot** | OneShot managed-mode pixie-dust |
| **WPS Pixie + OneShot** | reaver pixie-dust with OneShot fallback |
| **PMKID** | Clientless PMKID capture |
| **WPA Handshake** | Handshake capture with deauth bursts |

Capture never auto-cracks; cracking and server upload are separate manual
actions on the Results tab.

### Credentials and AP setup on the Pi

Private credentials live in `/etc/wifibox/controller.json` (`0600`, root-owned):

```bash
cd ~/C
sudo python3 -m controller.private --show          # login/AP reminder over SSH
sudo python3 -m controller.private --ap-ssid 'name' # change AP name
sudo python3 -m controller.private --ap-password    # hidden prompt
sudo python3 -m controller.private --login-code     # hidden prompt
```

Access point setup (`wl0`, hostapd, dnsmasq, static `192.168.50.1/24`):

```bash
sudo python3 -m network.access_point --apply     # apply live (drops wl0 client link)
sudo python3 -m network.access_point --no-start  # configure + enable for next boot
sudo python3 -m network.access_point --stop
```

The installer uses `--no-start`; reboot to enter AP mode. **Connect to a cracked
network** is intentionally not part of the AP-mode web UI because switching
`wl0` to a client network would cut the controller link.

### Auto-start

The box boots straight into the headless controller (systemd `wifibox` service).
To stop or disable:

```bash
sudo systemctl stop wifibox
sudo systemctl disable wifibox
```

### Logs

```bash
tail -f ~/C/wifibox.log        # application log (structured, no credentials)
journalctl -u wifibox -f       # systemd log
```

### Creating an SD card image

Once everything works, run `sudo bash finalize.sh` to clean up, then clone the SD
card on another machine:

```bash
sudo dd if=/dev/sdX of=wifibox.img bs=4M status=progress
sudo pishrink.sh -z wifibox.img    #  → wifibox.img.gz
```

Burn to new SDs with `dd`.

## Project layout

```
main.py            headless entry point -> controller.service
config.py          paths, presets, exclusions, INA219 constants
cracked_store.py   read/write with corruption recovery, migration, settings
hardware/battery.py INA219 battery sensor (optional)
controller/        HTTP server, jobs, private credentials, static web app
attack/            interface, scanner, model, wpa, wps, pmkid, orchestrator, crack, tools
network/           access_point (hostapd/dnsmasq), ssid, connect, tailscale, upload
install.sh         fresh-Pi setup (step counter + spinner)
finalize.sh        clean up before SD card imaging
INA219.py          INA219 I2C battery sensor driver (kept)
AGENTS.md          dev context for future agents
docs/phone-controller.md  phone/AP/login/features guide
tests/             offline regression tests
```

## Upload target

- Server: `100.124.251.39` (Tailscale)
- User: `sun`
- SCP path: `/home/sun/handshake/`

Adjust in `config.py` (`UPLOAD_SERVER`, `UPLOAD_USER`, `HANDSHAKE_REMOTE_DIR`).

## Notes

- Attack commands use `sudo` (passwordless, configured by install.sh).
- WiFi scan tries `iw` → `iwlist` → `nmcli` fallbacks.
- No LCD/GPIO runtime; the controller is a headless web service on port 8080.
- Monitor mode: `airmon-ng` with fallback to `iw dev ... set type monitor`.
- USB adapters use in-tree `rtl8xxxu` driver (no DKMS needed on 6.x kernels).
- Runtime data in `~/.local/share/wifi-box/` (migrated from project root on first run).
- Settings (theme, exclusions) persist across reboots via `settings.json`.
- Corrupted `cracked.json` self-heals by backing up and resetting.

## Phone controller

Join the Pi's blank-named Wi-Fi access point (AP password `11200011`), open
`http://wifibox.local:8080` (or `http://192.168.50.1:8080`), leave Username
blank, and sign in with password `246824`. Full setup, cellular-data notes,
credential changes and verification are in
[the phone controller guide](docs/phone-controller.md).

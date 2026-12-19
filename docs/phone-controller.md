# Phone controller (LCD HAT removed)

WiFi Box is now headless. The Pi's internal radio (`wl0`) runs its own WPA2
access point, the controller starts on boot as a systemd service, and the phone
is the only UI. The external USB adapter stays free for scans and attacks.

## Connect from the phone

1. Join the Pi's access point. Its SSID is a blank-looking name (a non-breaking
   space, `\u00a0`) — pick the empty row in the phone's Wi-Fi list.
2. Enter the AP password: `11200011`.
3. Open `http://wifibox.local:8080` (or `http://192.168.50.1:8080`).
4. On the login page leave **Username blank**, enter **Password `246824`**,
   and sign in. Any non-empty username is rejected, even with the right password.

The AP has no internet uplink. Phones keep using cellular data for internet
while associated (iPhone may show a "no internet" warning; choose to stay
connected; Android: enable "Stay connected" / "Switch to mobile data"). Local
access to `wifibox.local` / `192.168.50.1` continues to work.

Closing Safari, locking the phone, or losing the Wi-Fi link does **not** stop the
Pi, the access point, or an active job. Reconnect to the blank SSID and reopen
the page; the job snapshot is still there. Only a Pi reboot or a service restart
ends a job.

## Configuration on the Pi

Credentials live in `/etc/wifibox/controller.json` (`0600`, root-owned, outside
the checkout). Defaults are provisioned by the installer: blank AP SSID,
AP password `11200011`, login password `246824`.

```sh
cd /home/sun/C
sudo python3 -m controller.private --ap-ssid 'ｗｉｆｉｂｏｘ'   # optional custom SSID
sudo python3 -m controller.private --ap-password               # hidden prompt
sudo python3 -m controller.private --login-code                # hidden prompt
sudo python3 -m controller.private --show                      # login reminder over SSH
```

Access point setup (hostapd + dnsmasq + static IP `192.168.50.1/24` on `wl0`):

```sh
sudo python3 -m network.access_point --apply     # write config and start now
sudo python3 -m network.access_point --no-start  # write + enable for next boot
sudo python3 -m network.access_point --stop
```

`--apply` disconnects `wl0` from any home Wi-Fi and switches it to the AP
immediately; SSH over home Wi-Fi will drop. After that, join the blank Pi SSID
to reach the controller (or keep Ethernet if available). The installer uses
`--no-start` so it can finish before reboot. It comments out the old `wl0`
client stanza in `/etc/network/interfaces` (backup `.pre-wifibox-ap`) and marks
`wl0` unmanaged in NetworkManager so the AP is not fought over.

## Phone controls

- **Networks:** scan on the external adapter, filter by band/signal, select
  targets, review selected networks.
- **Run:** pick a mode — Pixie (reaver), OneShot, WPS Pixie + OneShot, PMKID,
  or WPA Handshake. **Scan & attack all eligible** is the simple wifite-style
  command: it scans, filters out exclusions/home/controller AP, and attacks up
  to the configured maximum. **Review selected networks** runs only the
  handpicked BSSIDs. Live phase, target, signal, client count, countdown,
  progress bar and timestamped activity console are shown. Stop cancels the job.
- **Results:** recovered passwords, PIN-only entries, capture downloads, and
  manual **Crack on-box** / **Upload to server** actions for captures. PIN-only
  means a WPS PIN without the PSK; use Crack or a WPS run to recover the PSK.
- **Cams:** discover cameras on the local subnet, probe a camera for
  unauthenticated/default-credential/vulnerability access, and view saved
  camera credentials/streams.
- **System:** adapter/interfaces, tool availability, battery, Tailscale status,
  AP address/SSID summary.
- **Settings:** timing, max targets, exclusions, band/signal filters,
  skip-cracked, adapter/battery status. Settings persist separately from the
  removed LCD settings and cannot change while a job runs.

Only one scan or run owns the external radio. Phone jobs carry their own target
rows and never fall back to scanning other networks. Runs preserve the internal
AP, skip global NetworkManager restarts, and do not reboot on USB failure.
**Connect to a cracked network** is not exposed in AP mode: switching `wl0` to a
client network would drop the controller link; use SSH/CLI if you need that.

## Security model

Standard-library Python server with bundled static assets (no build step).
Login is rate limited (5 failures/minute), sessions use HttpOnly/SameSite=Strict
cookies, mutations require a session token and same-origin structured JSON.
Capture downloads reject traversal, symlinks and non-regular files. No command
endpoint is exposed. Secrets are never written to logs, URLs or Gitignored
runtime files.

## Verification

Offline regressions mock all Wi-Fi/attack operations:

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
node --check controller/static/app.js
bash -n install.sh
```

On the Pi after copying:
1. Confirm `hostapd`, `wifibox-ap-ip`, `wifibox-dnsmasq` and `wifibox` are
   active after reboot; join the blank SSID with `11200011`.
2. Test login: blank username + `246824` succeeds; any username fails; check
   lockout after 5 bad attempts, logout and session expiry.
3. Check `wifibox.local:8080` and `192.168.50.1:8080` both work.
4. Scan external adapter, run automatic and selected attacks, Stop, verify
   results/crack/upload/camera/system tabs.
5. Lock the phone / disconnect Wi-Fi during a run, reconnect and confirm the
   same job ID is still running. Confirm the internal radio stays in AP mode.

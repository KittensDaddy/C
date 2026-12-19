"""Pi-hosted Wi-Fi access point for the headless phone controller.

The internal Broadcom radio (wl0) becomes an isolated WPA2 access point at
192.168.50.1/24. The external USB adapter is never touched here; it remains
available for scans and attacks.

Run on the Pi:
    sudo python3 -m network.access_point --apply
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

import config
from controller import private as private_mod

AP_INTERFACE = config.INTERNAL_NAME
AP_ADDRESS = '192.168.50.1'
AP_PREFIX = 24
DHCP_START = '192.168.50.10'
DHCP_END = '192.168.50.100'
LOCAL_HOSTNAME = 'wifibox.local'


def hostapd_config(values):
    ssid = values.get('ap_ssid', private_mod.DEFAULT_AP_SSID)
    password = values.get('ap_password', private_mod.DEFAULT_AP_PASSWORD)
    private_mod.validate_ap_ssid(ssid)
    private_mod.validate_ap_password(password)
    return (
        '# Managed by wifibox (network/access_point.py)\n'
        'interface=%s\n'
        'driver=nl80211\n'
        'ssid=%s\n'
        'utf8_ssid=1\n'
        'hw_mode=g\n'
        'channel=6\n'
        'ieee80211n=1\n'
        'wmm_enabled=1\n'
        'auth_algs=1\n'
        'ignore_broadcast_ssid=0\n'
        'max_num_sta=8\n'
        'wpa=2\n'
        'wpa_key_mgmt=WPA-PSK\n'
        'wpa_pairwise=CCMP\n'
        'rsn_pairwise=CCMP\n'
        'wpa_passphrase=%s\n'
        % (AP_INTERFACE, ssid, password)
    )


def dnsmasq_config():
    return (
        '# Managed by wifibox (network/access_point.py)\n'
        'interface=%s\n'
        'bind-dynamic\n'
        'dhcp-range=%s,%s,255.255.255.0,12h\n'
        'dhcp-option=option:router,%s\n'
        'dhcp-option=option:dns-server,%s\n'
        'address=/%s/%s\n'
        'domain-needed\n'
        'bogus-priv\n'
        'dhcp-leasefile=/run/wifibox-dnsmasq.leases\n'
        % (AP_INTERFACE, DHCP_START, DHCP_END, AP_ADDRESS, AP_ADDRESS,
           LOCAL_HOSTNAME, AP_ADDRESS)
    )


def ip_unit():
    return (
        '[Unit]\n'
        'Description=wifi-box access point address\n'
        'After=local-fs.target sys-subsystem-net-devices-%s.device\n'
        'Wants=sys-subsystem-net-devices-%s.device\n'
        'Before=wifibox-ap.service wifibox-dnsmasq.service wifibox.service\n'
        '\n'
        '[Service]\n'
        'Type=oneshot\n'
        'RemainAfterExit=yes\n'
        'ExecStartPre=/bin/sh -c \'i=0; while [ $i -lt 50 ]; do '
        '[ -e /sys/class/net/%s ] && exit 0; i=$((i+1)); sleep 0.2; done; '
        'exit 1\'\n'
        'ExecStart=/sbin/ip link set %s up\n'
        'ExecStart=-/sbin/ip addr flush dev %s scope global\n'
        'ExecStart=/sbin/ip addr replace %s/%s dev %s\n'
        'ExecStop=-/sbin/ip addr del %s/%s dev %s\n'
        '\n'
        '[Install]\n'
        'WantedBy=multi-user.target\n'
        % (AP_INTERFACE, AP_INTERFACE, AP_INTERFACE, AP_INTERFACE,
           AP_INTERFACE, AP_ADDRESS, AP_PREFIX, AP_INTERFACE,
           AP_ADDRESS, AP_PREFIX, AP_INTERFACE)
    )


def hostapd_unit():
    return (
        '[Unit]\n'
        'Description=wifi-box access point (hostapd)\n'
        'Wants=wifibox-ap-ip.service\n'
        'After=wifibox-ap-ip.service\n'
        'Before=wifibox.service\n'
        '\n'
        '[Service]\n'
        'Type=simple\n'
        'ExecStart=/usr/sbin/hostapd /etc/hostapd/wifibox.conf\n'
        'Restart=always\n'
        'RestartSec=2\n'
        '\n'
        '[Install]\n'
        'WantedBy=multi-user.target\n'
    )


def dnsmasq_unit():
    return (
        '[Unit]\n'
        'Description=wifi-box access point DHCP/DNS (dnsmasq)\n'
        'Wants=wifibox-ap-ip.service\n'
        'After=wifibox-ap-ip.service wifibox-ap.service\n'
        'Before=wifibox.service\n'
        '\n'
        '[Service]\n'
        'Type=simple\n'
        'ExecStart=/usr/sbin/dnsmasq --keep-in-foreground --conf-file=/etc/dnsmasq.d/wifibox.conf\n'
        'Restart=always\n'
        'RestartSec=2\n'
        '\n'
        '[Install]\n'
        'WantedBy=multi-user.target\n'
    )


def nm_unmanaged_config():
    # Keep both radios away from NetworkManager: wl0 is the AP owned by
    # hostapd, and wlan0 is the external attack radio owned by the controller.
    # Putting both in one stanza avoids another conf.d file overriding the
    # unmanaged-devices list (which let NM grab wl0 and killed the AP).
    return (
        '# Managed by wifibox (network/access_point.py)\n'
        '[keyfile]\n'
        'unmanaged-devices=interface-name:%s;interface-name:wlan0\n'
        % AP_INTERFACE
    )


def _write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.wifibox-tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w') as stream:
        stream.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def write_configs(values, root=Path('/')):
    root = Path(root)
    _write(root / 'etc/hostapd/wifibox.conf', hostapd_config(values), 0o600)
    _write(root / 'etc/dnsmasq.d/wifibox.conf', dnsmasq_config(), 0o644)
    _write(root / 'etc/systemd/system/wifibox-ap-ip.service', ip_unit(), 0o644)
    _write(root / 'etc/systemd/system/wifibox-ap.service', hostapd_unit(), 0o644)
    _write(root / 'etc/systemd/system/wifibox-dnsmasq.service', dnsmasq_unit(), 0o644)
    _write(root / 'etc/NetworkManager/conf.d/wifibox-ap.conf', nm_unmanaged_config(), 0o644)


def _comment_interface_stanza(path):
    """Stop ifupdown/DietPi from running a client supplicant/DHCP on wl0."""
    if not path.exists():
        return
    lines = path.read_text().splitlines(keepends=True)
    changed = False
    out = []
    in_block = False
    for line in lines:
        stripped = line.strip()
        if line.startswith('# [wifibox-ap] '):
            out.append(line)
            continue
        if stripped.startswith('iface '):
            parts = stripped.split()
            in_block = len(parts) > 1 and parts[1] == AP_INTERFACE
        elif stripped.startswith(('auto ', 'allow-hotplug ')):
            in_block = AP_INTERFACE in stripped.split()[1:]
            if in_block:
                out.append('# [wifibox-ap] ' + line)
                changed = True
                continue
        elif not line[:1].isspace() and stripped:
            in_block = False
        if in_block and not stripped.startswith('#'):
            out.append('# [wifibox-ap] ' + line)
            changed = True
        else:
            out.append(line)
    if changed:
        backup = path.with_name(path.name + '.pre-wifibox-ap')
        if not backup.exists():
            backup.write_text(''.join(lines))
        path.write_text(''.join(out))


def _run(runner, args, timeout=20):
    try:
        return runner(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def apply(values=None, root=Path('/'), runner=subprocess.run, start=True):
    """Write AP configuration and (when root is /) apply it live.

    Tests pass a temporary `root` and a fake `runner`, so nothing on the host
    is touched.
    """
    root = Path(root)
    if values is None:
        values = private_mod.read_private()
        if not values:
            values = private_mod.provision()
    write_configs(values, root)
    if root != Path('/'):
        return {'ok': True, 'root': str(root)}

    # Keep NetworkManager and ifupdown from fighting hostapd over wl0.
    _comment_interface_stanza(root / 'etc/network/interfaces')
    if start:
        for pattern in ('wpa_supplicant.*%s' % AP_INTERFACE,
                        'dhclient.*%s' % AP_INTERFACE):
            _run(runner, ['pkill', '-f', pattern])
        if Path('/run/NetworkManager').exists():
            _run(runner, ['nmcli', 'device', 'disconnect', AP_INTERFACE], timeout=8)
            _run(runner, ['systemctl', 'reload', 'NetworkManager'])
        # The distro dnsmasq would bind port 53 globally; use our own unit.
        _run(runner, ['systemctl', 'disable', '--now', 'dnsmasq'])
        _run(runner, ['systemctl', 'daemon-reload'])
        for unit in ('wifibox-ap-ip.service', 'wifibox-ap.service',
                     'wifibox-dnsmasq.service'):
            _run(runner, ['systemctl', 'enable', '--now', unit])
        if Path('/etc/systemd/system/wifibox.service').exists():
            _run(runner, ['systemctl', 'restart', 'wifibox.service'])
    else:
        if Path('/run/NetworkManager').exists():
            _run(runner, ['systemctl', 'reload', 'NetworkManager'])
        _run(runner, ['systemctl', 'daemon-reload'])
        for unit in ('wifibox-ap-ip.service', 'wifibox-ap.service',
                     'wifibox-dnsmasq.service'):
            _run(runner, ['systemctl', 'enable', unit])
    return {'ok': True, 'address': AP_ADDRESS, 'hostname': LOCAL_HOSTNAME}


def stop(runner=subprocess.run):
    for unit in ('wifibox-dnsmasq.service', 'wifibox-ap.service',
                 'wifibox-ap-ip.service'):
        _run(runner, ['systemctl', 'disable', '--now', unit])
    _run(runner, ['systemctl', 'daemon-reload'])
    return {'ok': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Manage the wifibox access point')
    parser.add_argument('--apply', action='store_true', help='Write config and start the AP')
    parser.add_argument('--no-start', action='store_true', help='Write and enable without starting')
    parser.add_argument('--stop', action='store_true', help='Stop and disable the AP')
    parser.add_argument('--show', action='store_true', help='Print the rendered hostapd config')
    args = parser.parse_args()
    if args.show:
        sys.stdout.write(hostapd_config(private_mod.read_private() or private_mod.provision()))
    elif args.stop:
        stop()
        print('Access point stopped.')
    elif args.apply or args.no_start:
        result = apply(start=not args.no_start)
        print('Access point configured at %s (%s)' % (result['address'], result['hostname']))
    else:
        parser.print_help()

"""Root-owned controller secrets, deliberately outside the checkout."""
import json
import os
import secrets
import stat
from pathlib import Path

PRIVATE_FILE = Path('/etc/wifibox/controller.json')

# Requested defaults. The AP SSID is a non-breaking space: it looks blank in
# the phone's Wi-Fi list and is not stripped by hostapd's config parser.
DEFAULT_AP_SSID = '\u00a0'
DEFAULT_AP_PASSWORD = '11200011'
DEFAULT_LOGIN_CODE = '246824'


def read_private(path=PRIVATE_FILE):
    try:
        info = path.stat()
        if stat.S_IMODE(info.st_mode) & 0o077:
            return {}
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def validate_login_code(code):
    if not isinstance(code, str) or not 4 <= len(code) <= 64 or any(
            not 33 <= ord(char) <= 126 for char in code):
        raise ValueError('Login password must contain 4–64 non-space ASCII characters')
    return code


def validate_ap_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 63 or any(
            not 33 <= ord(char) <= 126 for char in password):
        raise ValueError('AP password must contain 8–63 non-space ASCII characters')
    return password


def validate_ap_ssid(ssid):
    if not isinstance(ssid, str) or not ssid:
        raise ValueError('Invalid access point name')
    try:
        raw = ssid.encode('utf-8')
    except UnicodeEncodeError:
        raise ValueError('Invalid access point name')
    if not 1 <= len(raw) <= 32 or any(ord(char) < 32 or ord(char) == 127 for char in ssid):
        raise ValueError('Access point name must be 1–32 bytes without control characters')
    return ssid


def provision(path=PRIVATE_FILE, ap_password=None, ap_ssid=None, login_code=None):
    if login_code is not None:
        validate_login_code(login_code)
    if ap_password is not None:
        validate_ap_password(ap_password)
    if ap_ssid is not None:
        validate_ap_ssid(ap_ssid)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = read_private(path)
    # Migrate the old iPhone-hotspot schema (and its old login code) to the
    # headless AP defaults rather than silently keeping the previous secret.
    if 'hotspot_ssid' in data or 'home_ssid' in data:
        data = {}
    data = {key: data[key] for key in ('ap_ssid', 'ap_password', 'login_code') if key in data}
    data.setdefault('ap_ssid', DEFAULT_AP_SSID)
    data.setdefault('ap_password', DEFAULT_AP_PASSWORD)
    data.setdefault('login_code', DEFAULT_LOGIN_CODE)
    if login_code is not None:
        data['login_code'] = login_code
    if ap_ssid is not None:
        data['ap_ssid'] = ap_ssid
    if ap_password is not None:
        data['ap_password'] = ap_password
    # Exclusive creation prevents following a pre-existing temporary symlink.
    tmp = path.with_name(path.name + '.' + secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return data


if __name__ == '__main__':
    import argparse
    import getpass
    parser = argparse.ArgumentParser(description='Configure private phone controller credentials')
    parser.add_argument('--ap-ssid', help='Access point name (1–32 UTF-8 bytes)')
    parser.add_argument('--ap-password', action='store_true', help='Prompt privately for the AP password')
    parser.add_argument('--login-code', action='store_true', help='Prompt privately for a new login password')
    parser.add_argument('--show', action='store_true', help='Show the configured login password over SSH')
    args = parser.parse_args()
    if args.show:
        data = read_private()
        if not data.get('login_code'):
            print('No controller credentials configured.')
        else:
            print('Login password: %s' % data['login_code'])
            print('Username: leave blank')
            print('Access point name: %r' % data.get('ap_ssid', ''))
    else:
        provision(ap_password=getpass.getpass('AP password: ') if args.ap_password else None,
                  ap_ssid=args.ap_ssid,
                  login_code=getpass.getpass('New login password: ') if args.login_code else None)
        print('Controller credentials saved privately in %s.' % PRIVATE_FILE)

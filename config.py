# -*- coding: utf-8 -*-
"""Central configuration: pins, paths, presets, defaults.

This module has NO imports from the rest of the project, so any module can
import it without circular-dependency risk.
"""
import re

# ---------------------------------------------------------------------------
# Hardware / display constants
# ---------------------------------------------------------------------------
# INA219 battery sensor addresses to probe in order (bus 1)
INA219_BUS     = 1
INA219_ADDRS   = (0x43, 0x40, 0x41, 0x44, 0x45)

# Legacy display geometry kept for camera snapshot helpers; the LCD/buttons
# are no longer part of the runtime path.
WIDTH  = 128
HEIGHT = 128
OPTIONS_PER_PAGE = 10
MAX_CHARS_PER_LINE = WIDTH // 6
INTERACTIVE_SCAN_SECONDS = 8

# ---------------------------------------------------------------------------
# Files & paths — runtime data lives in ~/.local/share/wifi-box/
# (migrated from PROJECT_DIR on first run if old files exist)
# ---------------------------------------------------------------------------
PROJECT_DIR = "/home/sun/C"
DATA_DIR      = "/home/sun/.local/share/wifi-box"
CRACKED_FILE   = DATA_DIR + "/cracked.json"
SETTINGS_FILE  = DATA_DIR + "/settings.json"
LEGACY_CRACKED = PROJECT_DIR + "/cracked.json"       # migrate → DATA_DIR
LEGACY_UPLOAD   = PROJECT_DIR + "/upload_state.json"  # migrate → DATA_DIR
HANDSHAKE_REMOTE_DIR = "/home/sun/handshake"
UPLOAD_STATE_FILE = DATA_DIR + "/upload_state.json"
LOG_FILE = PROJECT_DIR + "/wifibox.log"

# Native engine: where captured handshakes / PMKID hashes are written, and the
# wordlist used for on-box cracking (manual only — never auto-run).
CAPTURE_DIR   = DATA_DIR + "/captures"
WORDLIST_PATH = "/usr/share/wordlists/rockyou.txt"

# ---------------------------------------------------------------------------
# IP camera module — discovery + credential/unauth/vuln probing (read-only).
# ---------------------------------------------------------------------------
CAMERAS_FILE      = DATA_DIR + "/cameras.json"
CAMERA_CREDS_FILE = DATA_DIR + "/camera_creds.txt"   # optional user drop-in list
CAMERA_SAVE_DIR   = DATA_DIR + "/cameras"            # snapshots + config dumps

# TCP connect timeout (s) for the port scan; HTTP/RTSP probe timeout (s).
CAMERA_SCAN_TIMEOUT = 0.6
CAMERA_HTTP_TIMEOUT = 5
CAMERA_MAX_THREADS  = 64

# Ports to probe per host: HTTP(S) web, RTSP, ONVIF/ISAPI + common brand ports.
CAMERA_PORTS = [80, 443, 554, 8000, 8080, 8899, 37777, 34567, 9527, 5000,
                9000, 10554, 34599, 37778, 10080, 1024]

# Server for uploads (reached over tailscale)
UPLOAD_SERVER = "100.124.251.39"
UPLOAD_USER   = "sun"
# scp/rsync SSH options for non-interactive operation
UPLOAD_SCP_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]

# ---------------------------------------------------------------------------
# Interface handling
# ---------------------------------------------------------------------------
# Internal wifi driver to leave alone (attacks use external USB card)
INTERNAL_DRIVER = "brcmfmac"
INTERNAL_NAME   = "wl0"

# ---------------------------------------------------------------------------
# Color themes: name -> (background, text, highlight, shadow, accent)
# accent is used for progress/check glyphs.
# ---------------------------------------------------------------------------
COLOR_THEMES = [
    {"name": "Default",    "background": (30, 30, 30),  "text": (255, 255, 255), "highlight": (255, 255, 0), "shadow": (50, 50, 50),  "accent": (0, 255, 0)},
    {"name": "Cool Blue",  "background": (30, 40, 55),  "text": (173, 216, 230), "highlight": (0, 255, 255), "shadow": (20, 30, 40),  "accent": (0, 255, 0)},
    {"name": "Warm Red",   "background": (50, 30, 30),  "text": (255, 182, 193), "highlight": (255, 69, 0),  "shadow": (30, 15, 15),  "accent": (0, 255, 0)},
    {"name": "Green",      "background": (25, 40, 25),  "text": (144, 238, 144), "highlight": (255, 255, 0), "shadow": (12, 20, 12),  "accent": (0, 255, 0)},
    {"name": "Cyberpunk",  "background": (20, 20, 40),  "text": (0, 255, 0),     "highlight": (255, 0, 255), "shadow": (8, 8, 20),   "accent": (0, 255, 0)},
    {"name": "Mono",       "background": (10, 10, 10),  "text": (200, 200, 200), "highlight": (255, 255, 255), "shadow": (5, 5, 5),  "accent": (255, 255, 255)},
]

# Battery color thresholds (percent)
BATTERY_HIGH = 50   # >=  -> white
BATTERY_MID  = 30   # >=  -> orange, else red

# ---------------------------------------------------------------------------
# Attack mode defaults. state is the live value; values is a cycle list for
# picker options; circle flags whether the option renders as an ON/OFF dot.
# kind: "bool" | "cycle"
# ---------------------------------------------------------------------------
DEFAULT_ATTACK_MODES = [
    {"name": "WPA",         "kind": "bool",  "state": True},   # capture handshake
    {"name": "WPS Pixie",   "kind": "bool",  "state": True},   # reaver -K pixie-dust
    {"name": "WPS Tool",    "kind": "cycle", "state": "reaver", "values": ["reaver", "bully"]},
    {"name": "Deauth",      "kind": "bool",  "state": True},   # deauth clients during WPA capture
    {"name": "Ignore Locks","kind": "bool",  "state": False},  # keep going when the AP WPS-locks
    {"name": "PMKID",       "kind": "bool",  "state": False},  # optional hcxdumptool PMKID
    # 0 = unlimited. Cap the post-list OneShot batch for adapters that hard-wedge
    # under sustained managed mode (the old RTL8822BU died after ~3).
    {"name": "OneShot Max", "kind": "cycle", "state": "0", "values": ["0", "1", "2", "3", "5", "10"]},
]

# Timing options — fed straight to the engine (seconds). "Off" disables where noted.
DEFAULT_TIMING = [
    {"name": "Scan Time",   "kind": "cycle", "state": "30",  "values": [str(i) for i in range(10, 101, 10)]},
    {"name": "WPS Timeout", "kind": "cycle", "state": "180", "values": [str(i) for i in range(30, 361, 30)]},
    {"name": "WPA Timeout", "kind": "cycle", "state": "300", "values": [str(i) for i in range(60, 901, 60)]},
    {"name": "Deauth Sec",  "kind": "cycle", "state": "10",  "values": ["Off"] + [str(i) for i in range(2, 31, 2)]},
    {"name": "Num Deauths", "kind": "cycle", "state": "5",   "values": [str(i) for i in range(1, 21)]},
]

# Target filters
DEFAULT_FILTERS = [
    {"name": "Band",          "kind": "cycle", "state": "Both", "values": ["Both", "2.4", "5"]},
    {"name": "Min Signal",    "kind": "cycle", "state": "Off",  "values": ["Off"] + [str(i) for i in range(-30, -91, -10)]},
    {"name": "Max Targets",   "kind": "cycle", "state": "All",  "values": ["All", "1", "2", "3", "5", "10"]},
    {"name": "Ignore Cracked","kind": "bool",  "state": False},
]

# ---------------------------------------------------------------------------
# Hardcoded NEVER-attack APs — skipped by BSSID (primary) and ESSID (fallback).
# Sources: /home/sun/root/handshakes potfile + pcaps, wifi/hs Tofu cap 2026-02.
# ---------------------------------------------------------------------------
EXCLUDED_TARGETS = [
    {"bssid": "64:20:E0:2E:43:93", "essid": "LDGARMENT_2.4G"},
    {"bssid": "64:20:E0:2E:43:97", "essid": "LDGARMENT_5G"},
    {"bssid": "C0:25:2F:F0:F4:BE", "essid": "BABYGIRL"},
    {"bssid": "66:20:E1:1D:A7:5E", "essid": "Tofu_2.4G"},   # newer (2026-02)
    {"bssid": "7A:53:0D:1B:7E:39", "essid": "Tofu_2.4G"},   # older potfile
]

# Exact ESSID excludes (any case).
EXCLUDED_ESSIDS = {
    "LDGARMENT_2.4G", "LDGARMENT_5G", "LDGARMENT24G", "LDGARMENT5G",
    "LDGARMENT_24G", "LDGARMENT_2.4", "LDGARMENT_5",
    "BABYGIRL",
    "Tofu_2.4G", "Tofu_5G", "Tofu24G", "Tofu5G",
    "TOFU_2.4G", "TOFU_5G", "TOFU24G", "TOFU5G",
}

# Prefix match — catches renames like LDGARMENT24GHz / Tofu_5GHz.
EXCLUDED_ESSID_PREFIXES = (
    "LDGARMENT",
    "BABYGIRL",
    "TOFU",
)


def _norm_bssid(bssid):
    """Normalize to AA:BB:CC:DD:EE:FF (upper). Accepts -, :, or bare hex."""
    if not bssid:
        return ""
    raw = re.sub(r"[^0-9A-Fa-f]", "", str(bssid))
    if len(raw) != 12:
        return str(bssid).replace("-", ":").upper()
    parts = [raw[i:i + 2] for i in range(0, 12, 2)]
    return ":".join(parts).upper()


def excluded_bssids():
    return {_norm_bssid(t["bssid"]) for t in EXCLUDED_TARGETS}


def _essid_excluded(essid):
    if not essid:
        return False
    name = essid.strip()
    upper = name.upper()
    if upper in {e.upper() for e in EXCLUDED_ESSIDS}:
        return True
    # Strip separators so LDGARMENT_2.4G / LDGARMENT24G both match prefix.
    compact = re.sub(r"[^A-Z0-9]", "", upper)
    for prefix in EXCLUDED_ESSID_PREFIXES:
        p = prefix.upper()
        if upper.startswith(p) or compact.startswith(p):
            return True
    return False


def is_excluded_net(net):
    """True if this AP must never be attacked (by MAC or ESSID)."""
    if _norm_bssid(net.get("bssid")) in excluded_bssids():
        return True
    return _essid_excluded(net.get("essid"))


def apply_hardcoded_excludes():
    """Merge hardcoded BSSIDs into Runtime so every path (UI + engine) skips them."""
    have = {_norm_bssid(b) for b in Runtime.excluded_bssids}
    for b in excluded_bssids():
        if b and b not in have:
            Runtime.excluded_bssids.append(b)
            have.add(b)
    have_e = {e.upper() for e in Runtime.excluded_essids}
    for e in EXCLUDED_ESSIDS:
        if e.upper() not in have_e:
            Runtime.excluded_essids.append(e)
            have_e.add(e.upper())


# ---------------------------------------------------------------------------
# Quick-run presets — self-contained attack recipes.
# ---------------------------------------------------------------------------
# A preset overrides config for that run only (see orchestrator._PRESET_MAP).
# Optional keys:
#   attacks      list subset of {"wps","wpa","pmkid"} (run in that order per target)
#   scan         seconds to discover targets before attacking (Quick Attack)
#   wps_time     WPS pixie timeout (s)        wpa_time  WPA/PMKID listen window (s)
#   deauth       True/False                   num_deauths / deauth_sec  deauth rounds
#   tool         "reaver" | "bully"           ignore_locks  True/False
#   band         "Both" | "2.4" | "5"         max_targets   int | "All"
#   oneshot      True/False — run the post-list OneShot pass (default True)
#   oneshot_only True — skip reaver pixie, only the managed-mode OneShot pass
#   oneshot_max  int — max OneShot spawns per run; also config "OneShot Max"
#                      (0 = unlimited). Some adapters hard-wedge under managed
#                      mode (the old RTL8822BU died after ~3).
PRESETS = [
    {"name": "Pixie",            "desc": "reaver pixie only",
     "attacks": ["wps"], "pixie": True, "oneshot": False,
     "wps_time": 60, "scan": 15, "tool": "reaver", "ignore_locks": True,
     "band": "Both", "min_signal": "Off", "ignore_cracked": True,
     "max_targets": "All"},
    {"name": "OneShot",          "desc": "OneShot pixie only",
     "attacks": ["wps"], "pixie": True, "oneshot_only": True,
     "oneshot_max": 0,
     "wps_time": 60, "scan": 15, "tool": "reaver",
     "band": "Both", "min_signal": "Off", "ignore_cracked": True,
     "max_targets": "All"},
    {"name": "PMKID",            "desc": "Clientless PMKID, no deauth",
     "attacks": ["pmkid"], "deauth": False, "wpa_time": 60, "scan": 15},
    {"name": "WPA Handshake",    "desc": "WPA handshake capture",
     "attacks": ["wpa"], "deauth": True, "num_deauths": 10, "deauth_sec": 3,
     "wpa_time": 60, "scan": 12, "band": "Both", "min_signal": "Off",
     "max_targets": "10", "ignore_cracked": True},
]


# ---------------------------------------------------------------------------
# Option accessors — read a value out of a config snapshot (list of dicts) by
# option name. Pure functions so the engine can read a frozen AttackRequest.
# ---------------------------------------------------------------------------
def opt_state(container, name, default=None):
    for o in container:
        if o.get("name") == name:
            return o.get("state", default)
    return default


def opt_bool(container, name, default=False):
    return bool(opt_state(container, name, default))


def opt_int(container, name, default):
    val = opt_state(container, name, None)
    # Deauth Sec "Off" must disable interval deauth (not fall back to default).
    if val == "Off" and name == "Deauth Sec":
        return 0
    if val in (None, "Off", "All"):
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default

# ---------------------------------------------------------------------------
# Runtime state (mutable singletons)
# ---------------------------------------------------------------------------
class Runtime:
    """Live state shared across modules. Initialized in main.py."""
    selected_interface = None      # external attack interface tuple (name, driver)
    internal_interface = None      # internal wifi name (wl0)
    all_interfaces = []            # list of (name, driver)
    monitor_iface = None           # interface currently in monitor mode
    current_essid = None
    current_bssid = None
    excluded_essids = []
    excluded_bssids = []           # BSSID-level exclusions (native multi-exclude)
    target_essid = None
    target_bssid = None
    target_channel = None          # channel of the picked target (speeds -c lock)
    target_bssids = []             # multi-select include list (Scan & Attack)
    last_scan = []                 # most recent scan result (list of net dicts)
    stealth_active = False


# Safety cap (seconds) for confirming a single picked target is on air before
# attacking it (bounds the pre-attack airodump lock if the target isn't seen).
TARGETED_SCAN_CAP = 30


# Runtime option containers (mutable lists of dicts)
attack_modes   = [dict(x) for x in DEFAULT_ATTACK_MODES]
timing         = [dict(x) for x in DEFAULT_TIMING]
filters        = [dict(x) for x in DEFAULT_FILTERS]
presets        = list(PRESETS)

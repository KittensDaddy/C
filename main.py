# -*- coding: utf-8 -*-
"""wifi-box v2 headless entry point.

Starts the authenticated phone controller directly. The Pi's internal radio is
the access point; the external USB adapter is used for scans and attacks.
"""
import os
import sys
import time
import traceback

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import config  # noqa: E402
from cracked_store import load_settings  # noqa: E402


def _restore_settings():
    """Restore persistent exclusions used by the attack engine."""
    s = load_settings()
    if not s:
        return
    if "exclusions" in s and isinstance(s["exclusions"], list):
        config.Runtime.excluded_essids = s["exclusions"]
    if "exclusions_bssid" in s and isinstance(s["exclusions_bssid"], list):
        config.Runtime.excluded_bssids = s["exclusions_bssid"]


def main():
    from controller.service import serve
    _restore_settings()
    config.apply_hardcoded_excludes()
    serve()


def _log(msg):
    try:
        with open(config.LOG_FILE, "a") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        tb = traceback.format_exc()
        _log("FATAL: %s\n%s" % (e, tb))
        print(tb, file=sys.stderr)
        sys.exit(1)

"""Userspace wifit3 engine bridge for RTL8822BU on the WiFi Box controller.

When tools/wifit3_handoff.sh has been applied and the card replugged, the
kernel rtw88 driver/blacklist leaves no wlan0 netdev. The vendor's own
userspace PyUSB mini-driver (vendored wifit3 rtl8822bu_dkms) owns the card
instead. This module invokes tools/wifit3_bridge.py as a child process and
translates its JSON-line events into the controller's normal scan/AttackEvent
shape. Only WPS Pixie + PIN verification is supported here (no PIN grind).
"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import time

import config
from attack import interface as iface_mod
from attack.model import AttackEvent, AttackResult, EventType

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'tools' / 'wifit3_bridge.py'
RULE_FILE = Path('/etc/udev/rules.d/60-wifit3-rtl8822bu.rules')
BLACKLIST_FILE = Path('/etc/modprobe.d/wifit3-rtl8822bu.conf')
SYSFS_USB = Path('/sys/bus/usb/devices')
ENGINE_IFACE = 'wifit3'
RTL8822BU_IDS = frozenset({
    '2357:0138', '2357:012d', '2357:0115', '2357:012e', '2357:0116', '2357:0117',
    '0bda:b812', '0bda:b82c', '0bda:b81a',
    '0b05:1841', '0b05:184c', '0b05:19aa', '2001:331e', '2001:331c',
    '13b1:0043', '13b1:0045', '0846:9055', '7392:b822', '7392:c822',
    '7392:d822', '7392:e822', '7392:f822', '2c4e:0107', '2c4e:010a',
    '0411:03d1', '0411:03d0', '04ca:8602', '056e:4011', '0b05:1870',
    '0b05:1874', '0bda:2102', '0e66:0025', '2001:331f', '2001:3322',
    '20f4:805a', '20f4:808a',
})


def _log(msg):
    try:
        with open(config.LOG_FILE, 'a') as f:
            f.write('[userspace] %s\n' % msg)
    except Exception:  # noqa: BLE001
        pass


def usb_present():
    try:
        for d in SYSFS_USB.iterdir():
            try:
                vid = (d / 'idVendor').read_text().strip().lower()
                pid = (d / 'idProduct').read_text().strip().lower()
            except OSError:
                continue
            if f'{vid}:{pid}' in RTL8822BU_IDS:
                return True
    except OSError:
        pass
    return False


def handoff_installed():
    try:
        return BLACKLIST_FILE.exists() or RULE_FILE.exists()
    except OSError:
        return False


def available():
    """True when the RTL8822BU is handed to wifit3 userspace (no kernel netdev)."""
    if not usb_present() or not handoff_installed():
        return False
    return iface_mod.pick_external(iface_mod._ls_interfaces()) is None


def adapter():
    from attack import interface
    if available():
        return (ENGINE_IFACE, 'rtl8822bu')
    return None


def device_adapter():
    """Adapter value for the background device poller (kernel or userspace)."""
    try:
        ker = iface_mod.pick_external(iface_mod._ls_interfaces())
    except Exception:  # noqa: BLE001
        ker = None
    return ker or adapter()


def check_device_handoff():
    """Return (device_path, driver_module_names) for RTL8822BU diagnostics."""
    mods = set()
    for d in SYSFS_USB.glob('*'):
        try:
            vid = (d / 'idVendor').read_text().strip().lower()
            pid = (d / 'idProduct').read_text().strip().lower()
        except OSError:
            continue
        if f'{vid}:{pid}' not in RTL8822BU_IDS:
            continue
        for intf in d.glob(f'{d.name}:*'):
            link = intf / 'driver'
            if link.is_symlink():
                mods.add(os.path.basename(os.readlink(link)))
            modlink = link / 'module'
            if modlink.is_symlink():
                mods.add(os.path.basename(os.readlink(modlink)))
    return mods


def _run_bridge(args, stop_flag=None, skip_flag=None, on_event=None,
                log_label='bridge'):
    """Run the userspace bridge, stream JSON events, honor stop/skip."""
    cmd = [sys.executable, str(BRIDGE)] + [str(a) for a in args]
    events = []
    sent = None
    log_path = Path(config.LOG_FILE)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_stream = open(log_path, 'a')
    except OSError:
        stderr_stream = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=stderr_stream, text=True, bufsize=1,
                                cwd=str(ROOT))
    except Exception as exc:  # noqa: BLE001
        try:
            if stderr_stream is not subprocess.DEVNULL:
                stderr_stream.close()
        except Exception:
            pass
        raise RuntimeError('%s failed to start: %s' % (log_label, exc)) from exc

    def handle(line):
        line = (line or '').strip()
        if not line or not line.startswith('{'):
            return
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        events.append(ev)
        if on_event is not None:
            try:
                on_event(ev)
            except Exception:
                pass

    try:
        while True:
            if sent is None and stop_flag is not None and stop_flag.is_set():
                sent = 'stop'
                try:
                    proc.stdin.write('stop\n'); proc.stdin.flush()
                except Exception:
                    pass
            elif sent is None and skip_flag is not None and skip_flag.is_set():
                sent = 'skip'
                try:
                    proc.stdin.write('skip\n'); proc.stdin.flush()
                except Exception:
                    pass
            ready, _, _ = select.select([proc.stdout], [], [], 0.2)
            if ready:
                line = proc.stdout.readline()
                if line:
                    handle(line)
                    continue
                if proc.poll() is not None:
                    break
            if proc.poll() is not None:
                for line in proc.stdout:
                    handle(line)
                break
            if sent is not None:
                # A cooperative stop should exit promptly; bound it so a wedged
                # USB read cannot hold the controller worker forever.
                try:
                    proc.wait(timeout=0.01)
                except subprocess.TimeoutExpired:
                    pass
    finally:
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill(); proc.wait(timeout=2)
                except Exception:
                    pass
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            if stderr_stream is not subprocess.DEVNULL:
                stderr_stream.close()
        except Exception:
            pass
    return events, proc.returncode


def scan(duration=15, band='Both', stop_flag=None, progress_cb=None):
    b = str(band or 'Both').strip().lower()
    if b in ('2.4', '2.4ghz'):
        bridge_band = '2.4'
    elif b in ('5', '5ghz'):
        bridge_band = '5'
    else:
        bridge_band = 'both'
    nets = []

    def on_event(ev):
        kind = ev.get('event')
        if kind == 'scan':
            if progress_cb:
                progress_cb([None] * int(ev.get('targets') or 0))
        elif kind == 'networks':
            rows = ev.get('networks')
            if isinstance(rows, list):
                nets[:] = [r for r in rows if isinstance(r, dict) and r.get('bssid')]

    events, rc = _run_bridge(['scan', '--duration', max(1.0, float(duration)),
                              '--band', bridge_band],
                             stop_flag=stop_flag, on_event=on_event,
                             log_label='wifit3 scan')
    if not nets and not (stop_flag and stop_flag.is_set()):
        errs = [e for e in events if e.get('event') == 'result' and not e.get('ok')]
        detail = (errs[-1].get('reason') or errs[-1].get('error')) if errs else None
        if detail:
            raise RuntimeError('wifit3 scan failed: %s' % detail)
        if rc not in (0, None):
            raise RuntimeError('wifit3 scan failed (exit %s)' % rc)
    return nets


def _phase_detail(phase):
    return phase or 'WORK'


def attack_pixie(target, req, emit, stop_flag=None, skip_flag=None, run_id=None):
    """Run one WPS Pixie target through the userspace bridge."""
    bssid = target.get('bssid') or ''
    essid = target.get('essid') or bssid
    channel = target.get('channel')
    if not channel:
        emit(AttackEvent(EventType.FAILED, essid=essid, bssid=bssid,
                         detail='no channel'))
        return {'ok': False, 'essid': essid, 'bssid': bssid,
                'reason': 'no channel', 'mon': ENGINE_IFACE}
    timeout = config.opt_int(req.timing, 'WPS Timeout', 60) if req else 60
    timeout = max(10, int(timeout or 60))
    t0 = time.time()
    result = None
    last_phase = None

    def on_event(ev):
        nonlocal result, last_phase
        kind = ev.get('event')
        if kind == 'phase':
            phase = ev.get('phase') or 'PIXIE'
            last_phase = phase
            emit(AttackEvent(
                EventType.PHASE, essid=essid, bssid=bssid,
                phase=phase,
                countdown=ev.get('countdown'),
                cd_max=ev.get('cd_max'),
                signal=target.get('signal'),
                detail=(ev.get('detail') or '')[:160]))
        elif kind == 'result':
            result = ev

    try:
        events, rc = _run_bridge(
            ['wps-pixie', '--bssid', bssid, '--essid', essid or '',
             '--channel', str(channel), '--timeout', str(timeout)],
            stop_flag=stop_flag, skip_flag=skip_flag,
            on_event=on_event, log_label='wifit3 wps')
    except Exception as exc:  # noqa: BLE001
        emit(AttackEvent(EventType.FAILED, essid=essid, bssid=bssid,
                         detail=str(exc)[:24]))
        return {'ok': False, 'essid': essid, 'bssid': bssid,
                'reason': str(exc)[:80], 'mon': ENGINE_IFACE}
    if result is None:
        tail = [e for e in events if isinstance(e, dict)]
        if stop_flag and stop_flag.is_set():
            return {'ok': False, 'essid': essid, 'bssid': bssid,
                    'reason': 'cancelled', 'cancelled': True, 'mon': ENGINE_IFACE}
        if skip_flag and skip_flag.is_set():
            return {'ok': False, 'essid': essid, 'bssid': bssid,
                    'reason': 'skipped', 'skipped': True, 'mon': ENGINE_IFACE}
        err = (tail[-1].get('error') if tail else None) or ('bridge exit %s' % rc)
        emit(AttackEvent(EventType.FAILED, essid=essid, bssid=bssid,
                         detail=str(err)[:24]))
        return {'ok': False, 'essid': essid, 'bssid': bssid,
                'reason': str(err)[:80], 'mon': ENGINE_IFACE}
    if result.get('cancelled'):
        return {'ok': False, 'essid': essid, 'bssid': bssid,
                'reason': 'cancelled', 'cancelled': True, 'mon': ENGINE_IFACE}
    if result.get('skipped'):
        return {'ok': False, 'essid': essid, 'bssid': bssid,
                'reason': 'skipped', 'skipped': True, 'mon': ENGINE_IFACE}
    elapsed = time.time() - t0
    if result.get('ok'):
        pin = result.get('pin')
        psk = result.get('psk')
        ssid = result.get('essid') or essid
        emit(AttackEvent(EventType.CRACKED, essid=ssid, bssid=bssid,
                         credential=psk, pin=pin))
        _log('wps-method bssid=%s method=wifit3_pixie result=%s pin=%s t=%.2f'
             % (bssid, 'psk' if psk else ('pin' if pin else 'fail'),
                bool(pin), elapsed))
        return {'ok': True, 'essid': ssid, 'bssid': bssid, 'pin': pin,
                'psk': psk, 'winner': 'wifit3_pixie',
                'pin_from': 'wifit3_pixie' if pin else None,
                'psk_from': 'wifit3_pixie' if psk else None,
                'reason': result.get('reason') or 'ok',
                'mon': ENGINE_IFACE}
    reason = result.get('reason') or 'failed'
    emit(AttackEvent(EventType.FAILED, essid=essid, bssid=bssid,
                     detail=str(reason)[:24]))
    _log('wps-method bssid=%s method=wifit3_pixie result=fail reason=%s t=%.2f'
         % (bssid, str(reason)[:60], elapsed))
    return {'ok': False, 'essid': essid, 'bssid': bssid,
            'reason': str(reason)[:80], 'mon': ENGINE_IFACE}


def run(req, targets, status_cb=None, stop_flag=None, skip_flag=None):
    """Controller-compatible userspace run for WPS/Pixie targets."""
    from attack import orchestrator
    from attack import tools, wps_log

    start = time.time()

    def emit(ev):
        if not status_cb:
            return
        if ev.type == EventType.TARGET:
            status_cb({'type': 'attack', 'essid': ev.essid, 'bssid': ev.bssid,
                       'current': ev.current, 'total': ev.total})
        else:
            status_cb(ev.as_dict())

    run_id = wps_log.new_run_id()
    results = {'cracked': [], 'handshakes': [], 'failed': [], 'cancelled': False,
               'run_id': run_id, 'skipped': 0}
    tools.log('run-start run_id=%s preset=%s engine=wifit3'
              % (run_id, (req.preset or {}).get('name') if req.preset else 'config'))
    total = len(targets)
    for i, t in enumerate(targets, 1):
        if stop_flag and stop_flag.is_set():
            results['cancelled'] = True
            break
        emit(AttackEvent(EventType.TARGET, essid=t.get('essid'),
                         bssid=t.get('bssid'), current=i, total=total))
        if 'wps' not in (req.attacks or ()):
            emit(AttackEvent(EventType.FAILED, essid=t.get('essid'),
                             bssid=t.get('bssid'),
                             detail='userspace engine: WPS only'))
            results['failed'].append(t.get('essid') or '?')
            continue
        r = attack_pixie(t, req, emit, stop_flag, skip_flag, run_id=run_id)
        if r.get('cancelled'):
            results['cancelled'] = True
            break
        if r.get('skipped'):
            if skip_flag:
                skip_flag.clear()
            results['skipped'] += 1
            emit(AttackEvent(EventType.SKIPPED, essid=t.get('essid'),
                             bssid=t.get('bssid'), detail='skipped'))
            continue
        if r.get('ok'):
            results['cracked'].append({'essid': r['essid'], 'psk': r.get('psk'),
                                       'bssid': r.get('bssid'),
                                       'pin': r.get('pin')})
            orchestrator._record_capture(
                r['essid'], r['bssid'], psk=r.get('psk'), pin=r.get('pin'),
                typ='WPS', channel=t.get('channel'))
        else:
            results['failed'].append(t.get('essid') or '?')

    tools.log('run-metric run_id=%s cracked=%d pin_only=%d hs=%d failed=%d '
              'cancelled=%s elapsed=%.1f preset=%s engine=wifit3'
              % (run_id, len(results['cracked']),
                 sum(1 for c in results['cracked'] if c.get('pin') and not c.get('psk')),
                 len(results['handshakes']), len(results['failed']),
                 results['cancelled'], time.time() - start,
                 (req.preset or {}).get('name') if req.preset else 'config'))
    return AttackResult(
        ok=not results['cancelled'],
        cancelled=results['cancelled'],
        cracked=results['cracked'],
        handshakes=results['handshakes'],
        failed=results['failed'],
        command=' · '.join(orchestrator.plan_lines(req, len(targets))),
        monitor_iface=ENGINE_IFACE,
        elapsed=time.time() - start,
    )

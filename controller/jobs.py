"""Browser-independent jobs, validated settings and immutable run previews."""
from copy import deepcopy
from dataclasses import asdict
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import threading
import time
import traceback
from types import MappingProxyType

import config
from attack import camera as camera_mod
from attack import crack as crack_mod
from attack import interface, orchestrator, scanner, userspace
from attack.model import AttackRequest
from cracked_store import load_cracked, load_settings, save_settings

DEFAULTS = dict(scan_seconds=15, wps_seconds=60, wpa_seconds=300,
                deauth_seconds=10, deauth_count=5, band='Both', min_signal='Off',
                ignore_cracked=True, max_targets=0,
                excluded_essids=[], excluded_bssids=[])
LIMITS = dict(scan_seconds=(3, 100), wps_seconds=(10, 360),
              wpa_seconds=(10, 900), deauth_seconds=(0, 30), deauth_count=(0, 20),
              max_targets=(0, 100))
MODES = {'pixie': frozenset({'wps'}), 'wps': frozenset({'wps'}),
         'pmkid': frozenset({'pmkid'}), 'wpa': frozenset({'wpa'})}
MODE_LABELS = {'pixie': 'Pixie', 'wps': 'WPS Pixie (reaver + bully)',
               'pmkid': 'PMKID', 'wpa': 'WPA Handshake'}
MAC = re.compile(r'^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$')
IPV4 = re.compile(r'^(?:\d{1,3}\.){3}\d{1,3}$')
CAPTURE_SUFFIXES = ('.cap', '.pcap', '.pcapng', '.22000', '.hccapx')


class Busy(ValueError):
    pass


def validate_settings(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('Unknown settings')
    out = deepcopy(DEFAULTS)
    out.update(value)
    for key, (low, high) in LIMITS.items():
        if type(out[key]) is not int or not low <= out[key] <= high:
            raise ValueError('%s must be between %s and %s' % (key, low, high))
    if out['band'] not in ('Both', '2.4', '5'):
        raise ValueError('Invalid band')
    if out['min_signal'] not in ('Off', '-30', '-40', '-50', '-60', '-70', '-80', '-90'):
        raise ValueError('Invalid signal filter')
    if type(out['ignore_cracked']) is not bool:
        raise ValueError('Invalid ignore-cracked setting')
    for key in ('excluded_essids', 'excluded_bssids'):
        items = out[key]
        if not isinstance(items, list) or len(items) > 256:
            raise ValueError('Too many exclusions')
        if any(not isinstance(item, str) or not 1 <= len(item) <= 64 for item in items):
            raise ValueError('Invalid exclusion')
    if any(not MAC.fullmatch(item) for item in out['excluded_bssids']):
        raise ValueError('Invalid excluded BSSID')
    out['excluded_bssids'] = [item.upper() for item in out['excluded_bssids']]
    return out


def freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item) for item in value)
    return value


class JobController:
    def __init__(self, management_ssid=''):
        self.lock = threading.RLock()
        self.stop_flag = threading.Event()
        self.skip_flag = threading.Event()
        self.management_ssid = management_ssid or ''
        self.networks = []
        self.cameras = []
        self.previews = {}
        self.worker = None
        self.job = dict(id=None, kind=None, status='idle', progress={}, counters={}, activity=[], elapsed=0)
        self._job_clock = time.monotonic()
        self._activity_sequence = 0
        self._activity_key = None
        try:
            self.settings = validate_settings(load_settings().get('phone', {}))
        except ValueError:
            self.settings = deepcopy(DEFAULTS)
        self.device = dict(adapter=None, battery=None)

    def busy(self):
        return self.job['status'] in ('running', 'stopping')

    def _busy_message(self):
        job = self.job
        return "Job '%s' is still running (%s) — wait or press Stop" % (
            job.get('kind') or 'scan', job.get('status') or 'running')

    def snapshot(self):
        with self.lock:
            job = deepcopy(self.job)
            if self.busy():
                job['elapsed'] = max(0, int(time.monotonic() - self._job_clock))
            progress = job.get('progress', {})
            if 'countdown' in progress and job.get('phase_until'):
                progress['countdown'] = max(0, int(job['phase_until'] - time.monotonic() + 0.99))
            job.pop('phase_until', None)
            return dict(job=job, networks=deepcopy(self.networks),
                        cameras=deepcopy(self.cameras),
                        device=deepcopy(self.device))

    def refresh_device(self):
        # Called by a dedicated poller, never from HTTP request/SSE threads.
        try:
            from hardware.battery import battery
            percent, voltage = battery.read()
            battery_info = dict(available=battery.available, percent=percent,
                                voltage=voltage, charging=battery.charging)
        except Exception:
            battery_info = dict(available=False, percent=None)
        adapter = interface.pick_external(interface._ls_interfaces())
        if adapter is None:
            try:
                adapter = userspace.adapter()
            except Exception:
                adapter = None
        with self.lock:
            previous = self.device.get('adapter')
            self.device = dict(adapter=adapter, battery=battery_info)
            if previous != adapter:
                try:
                    from attack.tools import log
                    log('device adapter: %s' % (
                        ' / '.join(adapter) if adapter else 'unavailable'))
                except Exception:
                    pass
        return adapter

    def refresh_adapter(self):
        """Re-detect the external USB Wi-Fi adapter immediately for the UI."""
        self.refresh_device()
        with self.lock:
            device = deepcopy(self.device)
        return dict(ok=bool(device.get('adapter')), device=device)

    def request_reboot(self, delay=1.5):
        """Schedule a Pi reboot after the HTTP response has been flushed."""
        from attack.tools import log
        self.stop_flag.set()

        def run_reboot():
            try:
                log('reboot requested from controller')
                subprocess.Popen(['systemctl', 'reboot'],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            except Exception as exc:
                log('reboot failed: %s' % type(exc).__name__)

        timer = threading.Timer(delay, run_reboot)
        timer.daemon = True
        timer.start()
        return dict(ok=True, scheduled=True, delay=delay)

    def get_settings(self):
        with self.lock:
            return deepcopy(self.settings)

    def update_settings(self, value):
        settings = validate_settings(value)
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            saved = load_settings()
            saved['phone'] = settings
            if not save_settings(saved):
                raise ValueError('Could not save settings')
            self.settings = settings
            return deepcopy(settings)

    def _external(self):
        # Never use the internal radio as a fallback and never auto-recover USB.
        adapter = interface.pick_external(interface._ls_interfaces())
        if adapter:
            return adapter
        try:
            adapter = userspace.adapter()
        except Exception:
            adapter = None
        if adapter:
            return adapter
        raise ValueError('External USB Wi-Fi adapter missing; replug it or reboot the box')

    def _submit(self, kind, operation):
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            self.stop_flag = threading.Event()
            self.skip_flag = threading.Event()
            self.job = dict(id=secrets.token_hex(8), kind=kind, status='running',
                            started=time.time(), progress={}, counters={}, activity=[], elapsed=0)
            self._job_clock = time.monotonic()
            self._activity_sequence = 0
            self._activity_key = None
            self._record_activity(dict(type='job', text='Job started'))
            job_id = self.job['id']
            stop = self.stop_flag

            def worker():
                result = None
                error = None
                try:
                    result = operation(stop)
                except Exception as exc:
                    # Do not leak credentials, paths or tool output in HTTP errors.
                    error = 'Job failed; check the device log'
                    from attack.tools import log
                    log('phone job failed id=%s kind=%s error=%s\n%s' % (
                        job_id, kind, type(exc).__name__, traceback.format_exc()))
                finally:
                    with self.lock:
                        self.job['result'] = result
                        self.job['status'] = ('cancelled' if stop.is_set() else
                            'failed' if error or (result or {}).get('ok') is False else 'done')
                        if error or (result or {}).get('error'):
                            self.job['error'] = error or result['error']
                        self.job['finished'] = time.time()
                        self.job['elapsed'] = max(0, int(time.monotonic() - self._job_clock))
                        self.job.pop('phase_until', None)
                        self._record_activity(dict(type='job', text='Job ' + self.job['status']))

            self.worker = threading.Thread(target=worker, name='phone-job', daemon=True)
            self.worker.start()
            return job_id

    def _record_activity(self, event):
        # Keep structured status only, never raw tool stdout or credentials.
        entry = {}
        for key in ('type', 'phase', 'detail', 'text', 'essid', 'bssid'):
            value = event.get(key)
            if isinstance(value, str):
                entry[key] = value[:256]
        for key in ('current', 'total', 'targets', 'clients', 'signal'):
            value = event.get(key)
            if type(value) is int:
                entry[key] = value
        if event.get('type') == 'cracked':
            entry['detail'] = ('Password recovered' if event.get('psk') else
                               'PIN only' if event.get('pin') else 'Result saved')
        # Signal/countdown refreshes update the snapshot, not the history.
        identity = {key: value for key, value in entry.items() if key != 'signal'}
        if identity == self._activity_key:
            return
        self._activity_key = identity
        self._activity_sequence += 1
        entry.update(id=self._activity_sequence,
                     elapsed=max(0, int(time.monotonic() - self._job_clock)))
        self.job['activity'].append(entry)
        del self.job['activity'][:-100]

    def event(self, event):
        with self.lock:
            progress = self.job['progress']
            kind = event.get('type')
            if kind == 'attack':
                progress.clear()
                self.job.pop('phase_until', None)
            elif kind == 'phase' and event.get('phase') != progress.get('phase'):
                progress.pop('detail', None)
                progress.pop('text', None)
            # A deauth event's current is a packet count, not the target index.
            safe = {k: v for k, v in event.items()
                    if k not in ('psk', 'pin', 'credential', 'found') and
                    not (kind == 'deauth' and k == 'current')}
            progress.update(safe)
            if kind == 'deauth':
                progress['deauth_packets'] = event.get('current')
            if event.get('countdown') is not None:
                self.job['phase_until'] = time.monotonic() + event['countdown']
            if kind in ('cracked', 'handshake', 'pmkid', 'failed', 'skipped'):
                counters = self.job['counters']
                counters[kind] = counters.get(kind, 0) + 1
            self._record_activity(event)

    def _filter_rows(self, nets, settings):
        return [dict(row, excluded=(config.is_excluded_net(row) or
            (self.management_ssid and row.get('essid') == self.management_ssid) or
            row.get('essid') in settings['excluded_essids'] or
            config._norm_bssid(row.get('bssid')) in settings['excluded_bssids']))
            for row in scanner.sort_wps_first(nets)]

    def _build_request(self, mode, adapter, settings, rows, max_targets='All'):
        modes = deepcopy(config.attack_modes)
        timing = deepcopy(config.timing)
        filters = deepcopy(config.filters)
        for name, value in (('WPS Tool', 'reaver'), ('Deauth', settings['deauth_count'] > 0)):
            orchestrator._set_opt(modes, name, value)
        for name, key in (('Scan Time', 'scan_seconds'), ('WPS Timeout', 'wps_seconds'),
                          ('WPA Timeout', 'wpa_seconds'), ('Deauth Sec', 'deauth_seconds'),
                          ('Num Deauths', 'deauth_count')):
            orchestrator._set_opt(timing, name, str(settings[key]))
        for name, key in (('Band', 'band'), ('Min Signal', 'min_signal'), ('Ignore Cracked', 'ignore_cracked')):
            orchestrator._set_opt(filters, name, settings[key])
        orchestrator._set_opt(filters, 'Max Targets', max_targets)
        wanted = sorted({config._norm_bssid(n['bssid']) for n in rows})
        exclusions = [e for e in (self.management_ssid, 'LDGARMENT_2.4G') if e]
        preset = dict(name=mode, attacks=tuple(MODES[mode]),
                      oneshot=False, oneshot_only=False)
        req = AttackRequest(interface=adapter[0], preset=freeze(preset),
            attacks=MODES[mode], target_bssids=tuple(wanted),
            exclude_bssids=tuple(settings['excluded_bssids']) + tuple(config.Runtime.excluded_bssids),
            exclude_essids=tuple(settings['excluded_essids']) + tuple(config.Runtime.excluded_essids) +
                tuple(exclusions),
            bands={'2.4': '2', '5': '5'}.get(settings['band'], 'both'),
            attack_modes=freeze(modes), timing=freeze(timing), filters=freeze(filters),
            target_snapshot=freeze(rows), preserve_management=True)
        targets = orchestrator._resolve_targets(adapter[0], req, req.preset, None, None)
        return req, targets

    def scan(self):
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            adapter = self._external()
            settings = deepcopy(self.settings)

            def operation(stop):
                progress = lambda rows: self.event(dict(type='scan', targets=len(rows)))
                if adapter[0] == userspace.ENGINE_IFACE:
                    nets = userspace.scan(duration=settings['scan_seconds'],
                                          band=settings['band'], stop_flag=stop,
                                          progress_cb=progress)
                else:
                    nets = scanner.scan(adapter, duration=settings['scan_seconds'], stop_flag=stop,
                                        progress_cb=progress)
                with self.lock:
                    self.networks = self._filter_rows(nets, settings)
                return dict(ok=True, count=len(nets))
            return self._submit('scan', operation)

    def preview(self, mode, bssids):
        if mode not in MODES:
            raise ValueError('Choose Pixie, WPS, PMKID or WPA Handshake')
        if not isinstance(bssids, list) or not 1 <= len(bssids) <= 256 or any(
                not isinstance(b, str) or not MAC.fullmatch(b) for b in bssids):
            raise ValueError('Select at least one scanned BSSID')
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            adapter = self._external()
            if adapter[0] == userspace.ENGINE_IFACE and mode not in ('pixie', 'wps'):
                raise ValueError('The RTL8822BU userspace engine supports WPS Pixie only; remove handoff rules and replug for kernel modes')
            settings = deepcopy(self.settings)
            wanted = set(b.upper() for b in bssids)
            rows = [deepcopy(n) for n in self.networks if config._norm_bssid(n['bssid']) in wanted]
            if len(rows) != len(wanted):
                raise ValueError('Selection is stale; scan and select targets again')
            if mode in ('pixie', 'wps'):
                rows = [r for r in rows if r.get('wps')]
                if not rows:
                    raise ValueError('Selected networks do not advertise WPS')
            req, targets = self._build_request(mode, adapter, settings, rows)
            if not targets:
                raise ValueError('No selected targets remain after filters and exclusions')
            now = time.monotonic()
            self.previews = {k: v for k, v in self.previews.items() if v[0] > now}
            if len(self.previews) >= 16:
                self.previews.pop(next(iter(self.previews)))
            token = secrets.token_hex(16)
            self.previews[token] = (now + 300, req)
            return dict(preview_id=token, mode=mode, targets=targets, settings=settings,
                        lines=orchestrator.plan_lines(req, len(targets)))

    def auto(self, mode):
        """Simple wifite-style command: scan, then attack every eligible AP."""
        if mode not in MODES:
            raise ValueError('Choose Pixie, WPS, PMKID or WPA Handshake')
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            adapter = self._external()
            if adapter[0] == userspace.ENGINE_IFACE and mode not in ('pixie', 'wps'):
                raise ValueError('The RTL8822BU userspace engine supports WPS Pixie only; remove handoff rules and replug for kernel modes')
            settings = deepcopy(self.settings)

            def operation(stop):
                self.event(dict(type='phase', phase='SCAN', detail='Scanning for targets'))
                progress = lambda rows: self.event(dict(type='scan', targets=len(rows)))
                if adapter[0] == userspace.ENGINE_IFACE:
                    nets = userspace.scan(duration=settings['scan_seconds'],
                                          band=settings['band'], stop_flag=stop,
                                          progress_cb=progress)
                else:
                    nets = scanner.scan(adapter, duration=settings['scan_seconds'], stop_flag=stop,
                                        progress_cb=progress)
                rows = self._filter_rows(nets, settings)
                with self.lock:
                    self.networks = rows
                eligible = [deepcopy(row) for row in rows if not row.get('excluded')]
                if stop.is_set():
                    return dict(ok=False, cancelled=True, error=None)
                if mode in ('pixie', 'wps'):
                    eligible = [r for r in eligible if r.get('wps')]
                    if not eligible:
                        return dict(ok=False, error='No eligible WPS targets found')
                if not eligible:
                    return dict(ok=False, error='No eligible targets found')
                max_targets = str(settings['max_targets']) if settings['max_targets'] else 'All'
                try:
                    req, targets = self._build_request(mode, adapter, settings, eligible,
                                                       max_targets=max_targets)
                except ValueError as error:
                    return dict(ok=False, error=str(error))
                if not targets:
                    return dict(ok=False, error='No eligible targets remain after filters and exclusions')
                self.event(dict(type='message', text='Attacking %d target(s)' % len(targets)))
                skip = self.skip_flag
                if adapter[0] == userspace.ENGINE_IFACE:
                    result = userspace.run(req, targets, status_cb=self.event,
                                           stop_flag=stop, skip_flag=skip)
                else:
                    result = orchestrator.run(adapter[0], request=req,
                                               status_cb=self.event, stop_flag=stop,
                                               skip_flag=skip)
                return asdict(result)
            return self._submit(mode, operation)

    def run(self, preview_id):
        if not isinstance(preview_id, str):
            raise ValueError('Review the run before starting')
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            preview = self.previews.get(preview_id)
            if not preview or preview[0] < time.monotonic():
                raise ValueError('Review expired; review the run again')
            req = preview[1]
            if self._external()[0] != req.interface:
                raise ValueError('Adapter changed; review the run again')
            self.previews.pop(preview_id)
            def operation(stop):
                skip = self.skip_flag
                if req.interface == userspace.ENGINE_IFACE:
                    try:
                        targets = orchestrator._resolve_targets(
                            req.interface, req, req.preset, None, None)
                    except ValueError:
                        targets = []
                    if not targets:
                        return asdict(AttackResult(
                            ok=False, error='No selected targets remain after filters and exclusions',
                            monitor_iface=userspace.ENGINE_IFACE))
                    result = userspace.run(req, targets, status_cb=self.event,
                                           stop_flag=stop, skip_flag=skip)
                else:
                    result = orchestrator.run(req.interface, request=req,
                                               status_cb=self.event, stop_flag=stop,
                                               skip_flag=skip)
                return asdict(result)
            return self._submit(req.preset['name'], operation)

    def stop(self, job_id):
        with self.lock:
            if job_id != self.job['id']:
                raise ValueError('Job changed; refresh its state before stopping')
            if self.busy() and self.job['status'] != 'stopping':
                self._record_activity(dict(type='job', text='Stop requested; cleaning up'))
                self.job['status'] = 'stopping'
                self.stop_flag.set()
            return self.snapshot()

    def skip(self, job_id):
        with self.lock:
            if job_id != self.job['id']:
                raise ValueError('Job changed; refresh its state before skipping')
            if self.busy() and not self.skip_flag.is_set():
                self._record_activity(dict(type='message', text='Skip requested; moving to next target'))
                self.skip_flag.set()
            return self.snapshot()

    def cameras_state(self):
        from camera_store import load_cameras
        with self.lock:
            scanned = deepcopy(self.cameras)
        return dict(scanned=scanned, saved=load_cameras())

    def cameras_scan(self):
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())

            def operation(stop):
                def progress(done, total, found):
                    self.event(dict(type='message', text='Camera scan %d/%d · %d found' %
                                                     (done, total, found)))
                result = camera_mod.discover(None, stop_flag=stop, progress_cb=progress)
                if not result.get('ok'):
                    return dict(ok=False, error=result.get('error') or 'Camera scan failed')
                cameras = result.get('cameras') or []
                with self.lock:
                    self.cameras = deepcopy(cameras)
                self.event(dict(type='message', text='Found %d camera(s)' % len(cameras)))
                return dict(ok=True, count=len(cameras))
            return self._submit('cameras', operation)

    def cameras_attack(self, ip):
        if not isinstance(ip, str) or not IPV4.fullmatch(ip):
            raise ValueError('Invalid camera address')
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            fp = next((deepcopy(c) for c in self.cameras if c.get('ip') == ip), None)
            if not fp:
                raise ValueError('Scan for cameras first')

            def operation(stop):
                def progress(i, total, cred):
                    self.event(dict(type='message', text='Camera credential try %d/%d' % (i, total)))
                result = camera_mod.attack_one(ip, fp, stop_flag=stop, progress_cb=progress)
                creds = result.get('creds') or {}
                access = result.get('access') or {}
                user, pw = creds.get('user'), creds.get('pass')
                snap = camera_mod.fetch_snapshot(ip, fp, creds=(user, pw) if creds else None)
                from camera_store import upsert_camera
                upsert_camera(ip, brand=fp.get('brand'), model=fp.get('model'),
                              user=user, pw=pw,
                              stream_uri=result.get('stream_uri'),
                              access_kind=access.get('kind'),
                              snapshot_url=(snap or {}).get('url'))
                found = bool(creds or access)
                if found:
                    self.event(dict(type='message',
                        text='Camera access found (%s)' % (user or access.get('kind') or 'available')))
                return dict(ok=found, ip=ip, brand=fp.get('brand'), model=fp.get('model'),
                            user=user, access_kind=access.get('kind'),
                            error=None if found else 'No camera access found')
            return self._submit('camera', operation)

    @staticmethod
    def _capture_path(name):
        if (not isinstance(name, str) or not name or '/' in name or '\\' in name or
                '\0' in name or name in ('.', '..') or
                Path(name).suffix not in CAPTURE_SUFFIXES):
            raise ValueError('Capture not found')
        path = Path(config.CAPTURE_DIR) / name
        try:
            info = os.lstat(path)
        except OSError:
            raise ValueError('Capture not found')
        if not stat.S_ISREG(info.st_mode) or path.is_symlink():
            raise ValueError('Capture not found')
        return path

    def crack(self, name, method):
        if method not in ('onbox', 'server'):
            raise ValueError('Choose on-box or server cracking')
        path = self._capture_path(name)
        with self.lock:
            if self.busy():
                raise Busy(self._busy_message())
            entry = next((deepcopy(e) for e in load_cracked()
                          if e.get('cap') and Path(e['cap']).name == name), None)
            if entry is None:
                entry = {'essid': name, 'bssid': None, 'cap': str(path)}
            else:
                entry['cap'] = str(path)

            def operation(stop):
                progress = lambda msg: self.event(dict(type='message', text=str(msg)[:200]))
                if method == 'onbox':
                    result = crack_mod.crack_onbox(entry, progress_cb=progress)
                else:
                    result = crack_mod.crack_server(entry, progress_cb=progress)
                if result.get('ok'):
                    if result.get('psk'):
                        self.event(dict(type='cracked', psk='*'))
                    return dict(ok=True)
                return dict(ok=False, error=result.get('error') or 'Crack failed')
            return self._submit('crack' if method == 'onbox' else 'upload', operation)

    @staticmethod
    def results():
        rows = []
        for entry in load_cracked():
            row = {key: entry.get(key) for key in ('essid', 'bssid', 'psk', 'pin', 'type', 'date', 'cap')}
            row['status'] = 'password recovered' if row['psk'] else 'PIN only' if row['pin'] else 'capture'
            rows.append(row)
        captures = []
        root = Path(config.CAPTURE_DIR)
        if root.exists():
            for path in sorted(root.iterdir()):
                if path.is_file() and not path.is_symlink() and path.suffix in CAPTURE_SUFFIXES:
                    captures.append(dict(name=path.name, size=path.stat().st_size))
        return dict(credentials=rows, captures=captures)


def syscheck(device=None):
    """Read-only diagnostics for the web System tab."""
    from attack import tools as atk_tools
    from controller.private import read_private
    from network import tailscale
    tools = {}
    try:
        for name, path in atk_tools.REQUIRED_TOOLS.items():
            tools[name] = bool(atk_tools.tool_ok(path))
    except Exception:
        tools = {}
    try:
        pairs = interface.get_interfaces()
        interfaces = [dict(name=n, driver=d) for n, d in pairs]
        adapter = interface.pick_external(pairs)
        adapter = list(adapter) if adapter else None
    except Exception:
        interfaces = []
        adapter = None
    try:
        ts = tailscale.status()
    except Exception:
        ts = 'unknown'
    private = read_private()
    return dict(
        hostname=socket.gethostname(),
        ap_address='192.168.50.1',
        ap_ssid=repr(private.get('ap_ssid', '')),
        login_configured=bool(private.get('login_code')),
        interfaces=interfaces,
        tools=tools,
        tailscale=ts,
        battery=(device or {}).get('battery'),
        adapter=adapter,
    )

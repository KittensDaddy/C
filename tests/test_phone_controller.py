"""Offline controller regressions. No real radio operations or attack tools."""
from copy import deepcopy
from dataclasses import replace
import http.client
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import config
from attack import orchestrator, wps
from attack.model import AttackResult
from controller.jobs import Busy, DEFAULTS, JobController, validate_settings
from controller.private import (
    DEFAULT_AP_PASSWORD, DEFAULT_AP_SSID, DEFAULT_LOGIN_CODE,
    provision, read_private, validate_ap_password, validate_ap_ssid,
)
from controller.server import Server
from network import access_point as ap

TARGET = dict(essid='Controller fixture', bssid='02:00:00:00:00:01',
              channel='6', signal=-45, enc='WPA', wps=True)
PRIVATE = dict(ap_ssid=DEFAULT_AP_SSID, ap_password=DEFAULT_AP_PASSWORD,
               login_code=DEFAULT_LOGIN_CODE)


class PrivateTests(unittest.TestCase):
    def test_defaults_and_private_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'secrets/controller.json'
            first = provision(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(first['ap_ssid'], '\u00a0')
            self.assertEqual(first['ap_password'], '11200011')
            self.assertEqual(first['login_code'], '246824')
            self.assertEqual(provision(path)['login_code'], first['login_code'])
            updated = provision(path, ap_ssid='ｗｉｆｉｂｏｘ', login_code='2468')
            self.assertEqual(updated['ap_ssid'], 'ｗｉｆｉｂｏｘ')
            self.assertEqual(updated['login_code'], '2468')
            self.assertEqual(updated['ap_password'], '11200011')
            self.assertEqual(read_private(path)['login_code'], '2468')
            path.chmod(0o644)
            self.assertEqual(read_private(path), {})

    def test_legacy_hotspot_file_migrates_to_new_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'controller.json'
            path.write_text(json.dumps(dict(home_ssid='Home', hotspot_ssid='Phone',
                                            login_code='1120', hotspot_password='old')))
            path.chmod(0o600)
            data = provision(path)
            self.assertEqual(data['login_code'], '246824')
            self.assertEqual(data['ap_ssid'], '\u00a0')
            self.assertEqual(data['ap_password'], '11200011')
            self.assertNotIn('hotspot_ssid', data)

    def test_invalid_credentials_rejected(self):
        for code in ('', '123', 'a' * 65, 'four words', 'bad\ncode', '\u2603abcd'):
            with self.assertRaises(ValueError):
                provision(Path('/nonexistent/controller.json'), login_code=code)
        for password in ('', 'short', 'a' * 64, 'has space', 'bad\npassword'):
            with self.assertRaises(ValueError):
                validate_ap_password(password)
        for ssid in ('', 'a' * 33, 'bad\nname', 'bad\x00name'):
            with self.assertRaises(ValueError):
                validate_ap_ssid(ssid)
        self.assertEqual(validate_ap_ssid('\u00a0'), '\u00a0')


class AccessPointTests(unittest.TestCase):
    def test_configs_use_blank_ssid_and_requested_password(self):
        hostapd = ap.hostapd_config(PRIVATE)
        self.assertIn('ssid=\u00a0\n', hostapd)
        self.assertIn('wpa_passphrase=11200011\n', hostapd)
        self.assertIn('interface=wl0\n', hostapd)
        self.assertIn('ignore_broadcast_ssid=0', hostapd)
        self.assertIn('interface-name:wl0;interface-name:wlan0',
                      ap.nm_unmanaged_config())
        dns = ap.dnsmasq_config()
        self.assertIn('interface=wl0', dns)
        self.assertIn('dhcp-range=192.168.50.10,192.168.50.100', dns)
        self.assertIn('address=/wifibox.local/192.168.50.1', dns)
        self.assertIn('192.168.50.1/24', ap.ip_unit())
        self.assertIn('/etc/hostapd/wifibox.conf', ap.hostapd_unit())
        self.assertIn('--conf-file=/etc/dnsmasq.d/wifibox.conf', ap.dnsmasq_unit())

    def test_write_configs_uses_private_mode_and_temp_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ap.write_configs(PRIVATE, root)
            hostapd = root / 'etc/hostapd/wifibox.conf'
            self.assertEqual(stat.S_IMODE(hostapd.stat().st_mode), 0o600)
            self.assertIn('ssid=\u00a0', hostapd.read_text())
            self.assertTrue((root / 'etc/systemd/system/wifibox-ap.service').exists())

    def test_interfaces_stanza_is_commented_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'interfaces'
            path.write_text('auto lo\niface lo inet loopback\n\n'
                            'auto wl0\niface wl0 inet dhcp\n    wpa-conf /etc/wpa_supplicant/wpa_supplicant.conf\n')
            ap._comment_interface_stanza(path)
            text = path.read_text()
            self.assertIn('# [wifibox-ap] auto wl0', text)
            self.assertIn('# [wifibox-ap] iface wl0 inet dhcp', text)
            self.assertIn('auto lo', text)
            self.assertNotIn('# [wifibox-ap] auto lo', text)
            ap._comment_interface_stanza(path)
            self.assertEqual(text, path.read_text())
            self.assertTrue((Path(tmp) / 'interfaces.pre-wifibox-ap').exists())

    def test_apply_temp_root_does_not_run_host_commands(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            result = ap.apply(PRIVATE, root=Path(tmp), runner=lambda *a, **k: calls.append(a))
            self.assertTrue(result['ok'])
            self.assertEqual(calls, [])
            self.assertTrue((Path(tmp) / 'etc/hostapd/wifibox.conf').exists())


class StartupServiceTests(unittest.TestCase):
    def test_main_starts_headless_controller_without_lcd_imports(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, '-c',
            "import main,sys; assert not any(x in sys.modules for x in "
            "('hardware.display','hardware.buttons','hardware.gpio','ui','spidev','lgpio'))"],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_main_calls_serve_without_connection_action(self):
        import main
        with patch('controller.service.serve') as serve:
            main.main()
        serve.assert_called_once_with()

    def test_service_stops_cleanly_and_rejects_missing_credentials(self):
        from controller import service
        jobs = Mock()
        jobs.stop_flag = threading.Event()
        jobs.worker = None
        server = Mock()
        server.server_address = ('0.0.0.0', 8080)
        server.auth_lock = threading.Lock()
        server.sessions = {'x': {}}
        stop = threading.Event()
        def run_http(**kwargs):
            stop.wait(2)
        server.serve_forever.side_effect = run_http
        server.shutdown.side_effect = stop.set
        with patch.object(service, 'JobController', return_value=jobs), \
             patch.object(service, 'Server', return_value=server) as server_cls, \
             patch.object(service, 'local_hosts', return_value=('wifibox.local',)):
            service.serve(('127.0.0.1', 0), private=PRIVATE, stop_event=stop)
        self.assertTrue(jobs.stop_flag.is_set())
        self.assertEqual(server.sessions, {})
        server.server_close.assert_called_once()
        self.assertIn('wifibox.local', server_cls.call_args.kwargs['hosts'])
        with self.assertRaises(RuntimeError):
            service.serve(('127.0.0.1', 0), private={})


class JobTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('controller.jobs.load_settings', return_value={}))
        self.enterContext(patch('controller.jobs.save_settings', return_value=True))
        self.enterContext(patch('controller.jobs.interface._ls_interfaces', return_value=[('wlan1', 'rtw88_8822bu')]))
        self.enterContext(patch('attack.orchestrator.load_cracked', return_value=[]))
        self.jobs = JobController(management_ssid='\u00a0')
        self.jobs.networks = [deepcopy(TARGET)]

    def preview(self, mode='pixie', bssid=TARGET['bssid']):
        return self.jobs.preview(mode, [bssid])

    def test_all_modes_dispatch_with_frozen_requests(self):
        configs = [('pixie', {'wps'}, False, False),
                   ('wps', {'wps'}, False, False), ('pmkid', {'pmkid'}, False, False),
                   ('wpa', {'wpa'}, False, False)]
        for mode, attacks, oneshot, oneshot_only in configs:
            preview = self.preview(mode)
            with patch.object(orchestrator, 'run', return_value=AttackResult(ok=True)) as run:
                self.jobs.run(preview['preview_id'])
                self.jobs.worker.join(2)
                request = run.call_args.kwargs['request']
                self.assertEqual(request.attacks, attacks)
                self.assertTrue(request.preserve_management)
                self.assertEqual(request.preset['oneshot_only'], oneshot_only)
                self.assertEqual(request.preset['oneshot'], oneshot)
                with self.assertRaises(TypeError):
                    request.target_snapshot[0]['bssid'] = 'changed'
        with self.assertRaises(ValueError):
            self.preview('oneshot')

    def test_band_24_filter_keeps_2ghz_targets(self):
        req = orchestrator.build_request('wlan1', {
            'name': 'pixie', 'attacks': ('wps',), 'band': '2.4',
            'ignore_cracked': False})
        self.assertEqual(req.bands, '2')
        self.assertEqual(len(orchestrator._filtered([dict(TARGET)], req, req.preset)), 1)
        req5 = orchestrator.build_request('wlan1', {
            'name': 'pixie', 'attacks': ('wps',), 'band': '5',
            'ignore_cracked': False})
        self.assertEqual(len(orchestrator._filtered([dict(TARGET)], req5, req5.preset)), 0)

    def test_wps_modes_skip_non_wps_targets(self):
        self.jobs.networks = [dict(TARGET, wps=None)]
        with self.assertRaises(ValueError):
            self.preview('pixie')
        self.jobs.networks = [TARGET, dict(TARGET, bssid='02:00:00:00:00:02', wps=None)]
        preview = self.jobs.preview('wps', [TARGET['bssid'], '02:00:00:00:00:02'])
        self.assertEqual([t['bssid'] for t in preview['targets']], [TARGET['bssid']])

    def test_refresh_adapter_updates_device_immediately(self):
        self.jobs.refresh_adapter()
        self.assertEqual(self.jobs.device['adapter'], ('wlan1', 'rtw88_8822bu'))
        with patch('controller.jobs.interface._ls_interfaces', return_value=[('wl0', 'brcmfmac')]):
            result = self.jobs.refresh_adapter()
        self.assertFalse(result['ok'])
        self.assertIsNone(result['device']['adapter'])
        self.assertIsNone(self.jobs.snapshot()['device']['adapter'])

    def test_request_reboot_schedules_systemctl(self):
        timers = []
        class FakeTimer:
            def __init__(self, delay, callback):
                self.delay = delay
                self.callback = callback
                self.daemon = False
                timers.append(self)
            def start(self):
                self.callback()
        with patch('controller.jobs.threading.Timer', FakeTimer), \
             patch('controller.jobs.subprocess.Popen') as popen:
            result = self.jobs.request_reboot()
        self.assertTrue(result['ok'])
        self.assertTrue(self.jobs.stop_flag.is_set())
        self.assertEqual(len(timers), 1)
        self.assertEqual(timers[0].delay, 1.5)
        self.assertTrue(timers[0].daemon)
        self.assertEqual(popen.call_args.args[0], ['systemctl', 'reboot'])

    def test_preview_retains_settings_and_targets(self):
        preview = self.preview()
        self.jobs.update_settings(dict(DEFAULTS, wps_seconds=120))
        self.jobs.networks[0]['essid'] = 'Changed'
        request = self.jobs.previews[preview['preview_id']][1]
        self.assertEqual(config.opt_int(request.timing, 'WPS Timeout', 0), 60)
        self.assertEqual(request.target_snapshot[0]['essid'], TARGET['essid'])

    def test_selection_never_expands_to_other_networks(self):
        with self.assertRaises(ValueError):
            self.preview('pixie', '02:00:00:00:00:02')
        preview_id = self.preview()['preview_id']
        request = self.jobs.previews[preview_id][1]
        with patch.object(orchestrator.sc, 'scan') as scan:
            self.assertEqual(orchestrator._resolve_targets('wlan1', replace(request, target_snapshot=()), None, None, None), [])
            scan.assert_not_called()

    def test_management_and_home_networks_cannot_be_run(self):
        for ssid in ('\u00a0', 'LDGARMENT_2.4G'):
            self.jobs.networks = [dict(TARGET, essid=ssid)]
            with self.assertRaises(ValueError):
                self.preview()

    def test_auto_scans_then_attacks_all_eligible(self):
        scanned = [dict(TARGET), dict(TARGET, essid='Second', bssid='02:00:00:00:00:02'),
                   dict(TARGET, essid='\u00a0', bssid='02:00:00:00:00:03')]
        with patch('controller.jobs.scanner.scan', return_value=scanned) as scan, \
             patch.object(orchestrator, 'run', return_value=AttackResult(ok=True)) as run:
            self.jobs.auto('wps')
            self.jobs.worker.join(2)
            scan.assert_called_once()
            request = run.call_args.kwargs['request']
            self.assertIs(run.call_args.kwargs['skip_flag'], self.jobs.skip_flag)
            self.assertEqual(set(request.target_bssids),
                             {TARGET['bssid'], '02:00:00:00:00:02'})
            self.assertEqual(self.jobs.snapshot()['job']['status'], 'done')

    def test_auto_max_targets_and_no_eligible(self):
        scanned = [dict(TARGET, bssid='02:00:00:00:00:0%d' % i) for i in range(1, 4)]
        self.jobs.update_settings(dict(DEFAULTS, max_targets=2))
        with patch('controller.jobs.scanner.scan', return_value=scanned), \
             patch.object(orchestrator, 'run', return_value=AttackResult(ok=True)) as run:
            self.jobs.auto('wpa')
            self.jobs.worker.join(2)
            request = run.call_args.kwargs['request']
            self.assertEqual(len(request.target_snapshot), 3)
            self.assertEqual(len(orchestrator._resolve_targets('wlan1', request, None, None, None)), 2)
        self.jobs.stop_flag = threading.Event()
        with patch('controller.jobs.scanner.scan', return_value=[]):
            self.jobs.auto('pixie')
            self.jobs.worker.join(2)
            job = self.jobs.snapshot()['job']
            self.assertEqual(job['status'], 'failed')
            self.assertIn('No eligible', job['error'])

    def test_busy_stop_and_reconnect_snapshot(self):
        started = threading.Event()
        def engine(*args, **kwargs):
            kwargs['status_cb'](dict(type='phase', phase='Fixture', countdown=10))
            started.set()
            kwargs['stop_flag'].wait(3)
            return AttackResult(ok=False, cancelled=True)
        with patch.object(orchestrator, 'run', side_effect=engine):
            job_id = self.jobs.run(self.preview()['preview_id'])
            self.assertTrue(started.wait(1))
            with self.assertRaises(Busy):
                self.jobs.scan()
            with self.assertRaises(Busy):
                self.jobs.update_settings(DEFAULTS)
            with self.assertRaises(ValueError):
                self.jobs.stop('stale-id')
            with self.assertRaises(ValueError):
                self.jobs.skip('stale-id')
            snapshot = self.jobs.snapshot()
            self.assertEqual(snapshot['job']['id'], job_id)
            self.assertFalse(self.jobs.stop_flag.is_set())
            self.assertFalse(self.jobs.skip_flag.is_set())
            self.jobs.skip(job_id)
            self.assertTrue(self.jobs.skip_flag.is_set())
            self.assertEqual(self.jobs.snapshot()['job']['status'], 'running')
            self.jobs.stop(job_id)
            self.jobs.worker.join(2)
            self.assertEqual(self.jobs.snapshot()['job']['status'], 'cancelled')

    def test_activity_keeps_significant_changes_and_hides_credentials(self):
        self.jobs._job_clock = 100
        with patch('controller.jobs.time.monotonic', return_value=103.4):
            self.jobs.event(dict(type='phase', phase='PIXIE', bssid=TARGET['bssid'],
                                 countdown=60, signal=-40, clients=1))
            self.jobs.event(dict(type='phase', phase='PIXIE', bssid=TARGET['bssid'],
                                 countdown=59, signal=-41, clients=1))
            self.jobs.event(dict(type='cracked', essid=TARGET['essid'],
                                 psk='private-fixture-password', pin='private-fixture-pin',
                                 credential='private-fixture-secret', command='private-fixture-command'))
        activity = self.jobs.snapshot()['job']['activity']
        self.assertEqual(len(activity), 2)
        self.assertEqual(activity[0]['elapsed'], 3)
        self.assertEqual(activity[-1]['detail'], 'Password recovered')
        self.assertNotIn('private-fixture', json.dumps(activity))
        self.assertEqual(self.jobs.snapshot()['job']['activity'], activity)

    def test_activity_is_bounded_and_snapshots_are_independent(self):
        for count in range(120):
            self.jobs.event(dict(type='scan', targets=count))
        snapshot = self.jobs.snapshot()
        history = snapshot['job']['activity']
        self.assertEqual(len(history), 100)
        self.assertEqual(history[0]['targets'], 20)
        self.assertEqual(history[-1]['id'], 120)
        history.clear()
        self.assertEqual(len(self.jobs.snapshot()['job']['activity']), 100)

    def test_deauth_packet_count_preserves_target_position(self):
        self.jobs.event(dict(type='attack', essid=TARGET['essid'], current=2, total=3))
        self.jobs.event(dict(type='deauth', current=5))
        progress = self.jobs.snapshot()['job']['progress']
        self.assertEqual(progress['current'], 2)
        self.assertEqual(progress['deauth_packets'], 5)

    def test_new_job_replaces_history_and_records_completion(self):
        self.jobs.event(dict(type='message', text='Previous job'))
        self.jobs._submit('fixture', lambda stop: dict(ok=True))
        self.jobs.worker.join(2)
        job = self.jobs.snapshot()['job']
        self.assertEqual(job['status'], 'done')
        self.assertEqual([e['text'] for e in job['activity']], ['Job started', 'Job done'])
        self.assertGreaterEqual(job['elapsed'], 0)

    def test_filters_and_input_validation(self):
        for value in (dict(DEFAULTS, scan_seconds=True), dict(DEFAULTS, band='6'),
                      dict(DEFAULTS, excluded_bssids=['bad']), dict(DEFAULTS, max_targets=200),
                      dict(command='id')):
            with self.assertRaises(ValueError):
                validate_settings(value)
        self.jobs.settings['min_signal'] = '-30'
        with self.assertRaises(ValueError):
            self.preview()

    def test_external_missing_never_uses_internal(self):
        with patch('controller.jobs.interface._ls_interfaces', return_value=[('wl0', config.INTERNAL_DRIVER)]):
            with self.assertRaises(ValueError):
                self.jobs.scan()

    def test_cameras_and_crack_jobs(self):
        fp = dict(ip='192.168.50.20', brand='xiongmai', model=None, http_ports=[80])
        with patch.object(controller_camera(), 'discover', return_value={'ok': True, 'cameras': [fp]}):
            self.jobs.cameras_scan()
            self.jobs.worker.join(2)
            self.assertEqual(len(self.jobs.cameras_state()['scanned']), 1)
        with patch.object(controller_camera(), 'attack_one',
                          return_value={'access': None, 'creds': {'user': 'admin', 'pass': 'pw'}}), \
             patch.object(controller_camera(), 'fetch_snapshot', return_value={'ok': False}), \
             patch('camera_store.upsert_camera') as upsert:
            self.jobs.cameras_attack('192.168.50.20')
            self.jobs.worker.join(2)
            upsert.assert_called_once()
            self.assertEqual(self.jobs.snapshot()['job']['status'], 'done')
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'cap.cap').write_bytes(b'x')
            self.enterContext(patch.object(config, 'CAPTURE_DIR', tmp))
            with patch.object(controller_crack(), 'crack_onbox', return_value={'ok': True, 'psk': 'secret'}) as crack:
                self.jobs.crack('cap.cap', 'onbox')
                self.jobs.worker.join(2)
                crack.assert_called_once()
                self.assertEqual(self.jobs.snapshot()['job']['status'], 'done')
            for name in ('../x.cap', 'missing.cap', 'cap.txt'):
                with self.assertRaises(ValueError):
                    self.jobs.crack(name, 'onbox')

    def test_phone_engine_cleanup_preserves_internal_network(self):
        preview_id = self.preview()['preview_id']
        request = self.jobs.previews[preview_id][1]
        stop = threading.Event()
        stop.set()
        with patch.object(orchestrator.iface_mod, 'enable_monitor', return_value='wlan1'), \
             patch.object(orchestrator.iface_mod, 'disable_monitor') as disable, \
             patch.object(orchestrator, '_nm_set_managed') as managed, \
             patch.object(orchestrator.iface_mod, 'pick_external') as external, \
             patch('network.connect.restore_network') as restore, \
             patch.object(orchestrator.tools, 'log'):
            result = orchestrator.run('wlan1', request=request, stop_flag=stop)
            self.assertTrue(result.cancelled)
            restore.assert_called_once_with(preserve_management=True)
            external.assert_not_called()
            managed.assert_called_once_with('wlan1', False)
            disable.assert_called_once_with('wlan1')

    def test_wps_reaver_matches_wifite_flags(self):
        target = dict(bssid='02:00:00:00:00:01', channel='6')
        cmd = wps._build_cmd('reaver', 'wlan1', target, ignore_locks=False)
        self.assertIn('--interface', cmd)
        self.assertIn('wlan1', cmd)
        self.assertIn('--bssid', cmd)
        self.assertIn('--channel', cmd)
        self.assertIn('-K', cmd)
        self.assertIn('-N', cmd)
        self.assertIn('-vv', cmd)
        self.assertNotIn('-S', cmd)
        self.assertNotIn('--5ghz', cmd)
        cmd5 = wps._build_cmd('reaver', 'wlan1',
                              dict(bssid='02:00:00:00:00:01', channel='40'),
                              ignore_locks=False)
        self.assertIn('--5ghz', cmd5)
        bully = wps._build_cmd('bully', 'wlan1',
                               dict(bssid='02:00:00:00:00:01', channel='40'),
                               ignore_locks=False)
        self.assertIn('--pixiewps', bully)
        self.assertIn('--nofcs', bully)
        self.assertIn('--5ghz', bully)

    def test_disable_monitor_noop_when_already_managed(self):
        from attack import interface
        with patch.object(interface.os.path, 'exists', return_value=True), \
             patch.object(interface, 'is_in_monitor', return_value=False), \
             patch.object(interface, 'run') as run:
            self.assertTrue(interface.disable_monitor('wlan1'))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][:2], ['ip', 'link'])

    def test_reaver_pixie_parses_pin_without_crashing(self):
        class FakeStdout:
            def __init__(self, lines):
                self.lines = list(lines)
            def fileno(self):
                return 1
            def readline(self):
                return self.lines.pop(0) if self.lines else ''
        class FakeProc:
            def __init__(self, lines):
                self.stdout = FakeStdout(lines)
                self.stdin = None
            def poll(self):
                return 0
        lines = [
            '[+] Received beacon from 16:11:5D:97:6F:09\n',
            '[+] Received M1 message\n',
            '[+] Sending M2 message\n',
            '[+] WPS pin:  85711488\n',
        ]
        req = orchestrator.build_request('wlan1', {
            'name': 'pixie', 'attacks': ('wps',), 'wps_time': 60,
            'ignore_cracked': False})
        target = dict(essid='True WiFi_NOI', bssid='16:11:5D:97:6F:09',
                      channel='3', signal=-60)
        with patch.object(wps, '_spawn', return_value=FakeProc(lines)), \
             patch.object(wps.iface_mod, 'lock_channel', return_value=True), \
             patch.object(wps, '_stop_proc'), \
             patch.object(wps.select, 'select', side_effect=lambda r, w, x, t: (r, [], [])), \
             patch.object(wps.tools, 'log'):
            result = wps._reaver_pixie('wlan1', target, req, lambda ev: None,
                                       threading.Event())
        self.assertTrue(result['ok'])
        self.assertEqual(result['pin'], '85711488')

    def test_wps_stop_proc_interrupts_before_terminate(self):
        class FakeProc:
            def __init__(self):
                self.stdin = None
                self.calls = []
                self.wait_times = 0

            def poll(self):
                return None

            def send_signal(self, sig):
                self.calls.append(('signal', sig))

            def wait(self, timeout=None):
                self.wait_times += 1
                if self.wait_times == 1:
                    raise subprocess.TimeoutExpired('reaver', timeout)
                return 0

            def terminate(self):
                self.calls.append(('terminate', None))

            def kill(self):
                self.calls.append(('kill', None))

        proc = FakeProc()
        with patch.object(wps.time, 'sleep'):
            wps._stop_proc(proc)
        self.assertEqual(proc.calls[0], ('signal', signal.SIGINT))
        self.assertEqual(proc.calls[1], ('terminate', None))
        self.assertNotIn(('kill', None), proc.calls)


def controller_camera():
    from controller import jobs
    return jobs.camera_mod


def controller_crack():
    from controller import jobs
    return jobs.crack_mod


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('controller.jobs.load_settings', return_value={}))
        self.jobs = JobController(management_ssid='\u00a0')
        self.server = Server(('127.0.0.1', 0), PRIVATE['login_code'], self.jobs)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = ''
        self.csrf = ''
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(config, 'CAPTURE_DIR', self.tmp))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        request_headers = {'Cookie': self.cookie, 'Content-Type': 'application/json',
                           'X-Wifibox-Request': '1', 'X-CSRF-Token': self.csrf}
        request_headers.update(headers or {})
        connection.request('POST' if body is not None else 'GET', path,
                           json.dumps(body) if body is not None else None, request_headers)
        response = connection.getresponse()
        raw = response.read()
        info = dict(response.getheaders())
        connection.close()
        return response.status, raw, info

    def login(self):
        status, raw, headers = self.request('/api/login',
            {'username': '', 'password': PRIVATE['login_code']})
        self.assertEqual(status, 200)
        self.cookie = headers['Set-Cookie'].split(';')[0]
        self.csrf = json.loads(raw)['csrf']
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('SameSite=Strict', headers['Set-Cookie'])

    def test_login_requires_blank_username_and_correct_password(self):
        for body in ({'username': 'admin', 'password': '246824'},
                     {'username': ' ', 'password': '246824'},
                     {'username': '', 'password': 'wrong'},
                     {'code': '246824'}):
            self.assertEqual(self.request('/api/login', body)[0], 401)
        # Failed attempts hit the rate limit (5 per minute).
        self.assertEqual(self.request('/api/login', {'username': '', 'password': 'x'})[0], 401)
        self.assertEqual(self.request('/api/login', {'username': '', 'password': '246824'})[0], 429)

    def test_all_private_endpoints_require_authentication(self):
        for path in ('state', 'settings', 'results', 'events', 'download/capture.cap',
                     'cameras', 'syscheck'):
            self.assertEqual(self.request('/api/' + path)[0], 401)
        for path in ('scan', 'auto', 'run', 'stop', 'skip', 'settings', 'crack',
                     'cameras/scan', 'cameras/attack', 'adapter/refresh', 'reboot'):
            self.assertEqual(self.request('/api/' + path, {})[0], 401)

    def test_csrf_origin_and_rebinding_are_rejected(self):
        self.login()
        self.assertEqual(self.request('/api/scan', {}, {'X-CSRF-Token': 'bad'})[0], 403)
        self.assertEqual(self.request('/api/scan', {}, {'Origin': 'http://evil.invalid'})[0], 403)
        self.assertEqual(self.request('/api/state', headers={'Host': 'evil.invalid'})[0], 403)
        self.assertEqual(self.request('/api/state', headers={'Host': '192.168.50.1'})[0], 200)
        self.assertEqual(self.request('/api/scan', {}, {'Content-Type': 'text/plain'})[0], 403)

    def test_auto_and_feature_endpoints(self):
        self.login()
        with patch.object(self.jobs, 'auto', return_value='job1') as auto:
            self.assertEqual(self.request('/api/auto', {'mode': 'wps'})[0], 202)
            auto.assert_called_once_with('wps')
        with patch.object(self.jobs, 'skip', return_value={'job': {'status': 'running'}}) as skip:
            self.assertEqual(self.request('/api/skip', {'job_id': 'job1'})[0], 200)
            skip.assert_called_once_with('job1')
        with patch.object(self.jobs, 'cameras_scan', return_value='job2'):
            self.assertEqual(self.request('/api/cameras/scan', {})[0], 202)
        with patch.object(self.jobs, 'refresh_adapter',
                          return_value={'ok': True, 'device': {'adapter': ['wlan0', 'mt76x2u']}}):
            self.assertEqual(self.request('/api/adapter/refresh', {})[0], 200)
        with patch.object(self.jobs, 'request_reboot',
                          return_value={'ok': True, 'scheduled': True}) as reboot:
            self.assertEqual(self.request('/api/reboot', {'confirm': True})[0], 202)
            reboot.assert_called_once_with()
            self.assertEqual(self.request('/api/reboot', {})[0], 404)
        self.assertEqual(self.request('/api/syscheck')[0], 200)

    def test_userspace_adapter_detection_and_scan_dispatch(self):
        from attack import userspace
        with patch.object(userspace, 'usb_present', return_value=True), \
             patch.object(userspace, 'handoff_installed', return_value=True), \
             patch('controller.jobs.interface._ls_interfaces', return_value=[('wl0', 'brcmfmac')]), \
             patch.object(userspace, 'scan', return_value=[dict(TARGET)]) as uscan, \
             patch.object(userspace, 'adapter', return_value=('wifit3', 'rtl8822bu')), \
             patch('controller.jobs.scanner.scan') as kscan:
            self.assertEqual(userspace.adapter(), ('wifit3', 'rtl8822bu'))
            self.jobs.scan()
            self.jobs.worker.join(2)
            self.assertTrue(uscan.called)
            self.assertFalse(kscan.called)
        snap = self.jobs.snapshot()
        self.assertEqual(snap['job']['status'], 'done')
        self.assertEqual(len(snap['networks']), 1)

    def test_userspace_wps_preview_and_run_dispatch(self):
        from attack import userspace
        self.jobs.networks = [deepcopy(TARGET)]
        with patch.object(userspace, 'adapter', return_value=('wifit3', 'rtl8822bu')), \
             patch.object(self.jobs, '_external', return_value=('wifit3', 'rtl8822bu')):
            self.jobs.settings = dict(DEFAULTS)
            pv = self.jobs.preview('pixie', [TARGET['bssid']])
            self.assertEqual(pv['targets'][0]['bssid'], TARGET['bssid'])
            with self.assertRaises(ValueError):
                self.jobs.preview('wpa', [TARGET['bssid']])
            fake_result = AttackResult(ok=True, cracked=[{
                'essid': TARGET['essid'], 'bssid': TARGET['bssid'],
                'pin': '12345670', 'psk': 'psk-fixture'}], monitor_iface='wifit3')
            with patch('controller.jobs.orchestrator._resolve_targets',
                       return_value=[dict(essid=TARGET['essid'], bssid=TARGET['bssid'],
                                          channel='6', signal=-45, wps=True)]), \
                 patch.object(userspace, 'run', return_value=fake_result) as urun:
                self.jobs.run(pv['preview_id'])
                self.jobs.worker.join(2)
                self.assertTrue(urun.called)
        snap = self.jobs.snapshot()
        self.assertEqual(snap['job']['status'], 'done')
        self.assertEqual(snap['job']['result']['cracked'][0]['psk'], 'psk-fixture')

    def test_downloads_reject_traversal_symlinks_and_nonfiles(self):
        self.login()
        (Path(self.tmp) / 'capture.cap').write_bytes(b'capture-fixture')
        (Path(self.tmp) / 'link.cap').symlink_to('/etc/passwd')
        os.mkfifo(Path(self.tmp) / 'pipe.cap')
        self.assertEqual(self.request('/api/download/capture.cap')[:2], (200, b'capture-fixture'))
        for name in ('..%2Fprivate.cap', 'link.cap', 'pipe.cap', '..', '%2Fetc%2Fpasswd', 'capture.py'):
            self.assertEqual(self.request('/api/download/' + name)[0], 404)

    def test_results_distinguish_pin_from_password(self):
        self.login()
        with patch('controller.jobs.load_cracked', return_value=[dict(TARGET, pin='12345670'), dict(TARGET, psk='fixture-psk')]):
            rows = json.loads(self.request('/api/results')[1])['credentials']
            self.assertEqual([r['status'] for r in rows], ['PIN only', 'password recovered'])

    def test_sse_disconnect_and_new_session_do_not_cancel_job(self):
        self.login()
        def fixture(stop):
            stop.wait(3)
            return {'ok': True}
        self.jobs._submit('fixture', fixture)
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        connection.request('GET', '/api/events', headers={'Cookie': self.cookie})
        response = connection.getresponse()
        self.assertEqual(response.readline(), b'event: state\n')
        response.close()
        connection.close()
        self.assertFalse(self.jobs.stop_flag.is_set())
        self.assertEqual(json.loads(self.request('/api/state')[1])['job']['status'], 'running')
        self.login()
        self.assertEqual(json.loads(self.request('/api/state')[1])['job']['status'], 'running')
        self.jobs.stop(self.jobs.job['id'])
        self.jobs.worker.join(2)

    def test_session_expires_and_logout_revokes(self):
        self.login()
        self.assertEqual(self.request('/api/logout', {})[0], 200)
        self.assertEqual(self.request('/api/state')[0], 401)
        self.login()
        for record in self.server.sessions.values():
            record['expires'] = 0
        self.assertEqual(self.request('/api/state')[0], 401)


class BatteryTests(unittest.TestCase):
    def test_waveshare_ina219_register_decoding(self):
        from hardware import battery as battery_mod
        class FakeBus:
            def __init__(self, values):
                self.values = values
            def read_word_data(self, address, register):
                self.assert_addr = address
                # smbus2 returns little-endian bytes from big-endian register.
                value = self.values[register]
                return ((value & 0xff) << 8) | ((value >> 8) & 0xff)
        # 0x201a raw (after byteswap) => (0x201a >> 3) * 4 mV = 4.108 V
        # 0xfffd raw (after byteswap) => -3 * 0.1 mA = -0.3 mA (discharging)
        sensor = battery_mod.SMBusINA219(FakeBus({0x01: 0xfffd, 0x02: 0x201a}), 0x43)
        self.assertAlmostEqual(sensor.getBusVoltage_V(), 4.108, places=3)
        self.assertAlmostEqual(sensor.getCurrent_mA(), -0.3, places=3)
        self.assertIn('battery', battery_mod.__dict__)


if __name__ == '__main__':
    unittest.main()

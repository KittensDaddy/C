"""Offline regressions: all subprocesses, signals and WiFi calls are mocked."""
import signal
import unittest
from unittest.mock import Mock, call, patch

import config
from attack import oneshot_wps, wps


TARGET = {"bssid": "02:00:00:00:00:01", "essid": "offline-fixture"}
IFACES = [("wlan0", config.INTERNAL_DRIVER), ("wlan1", "rtw88_8812au")]


class OneShotRegressions(unittest.TestCase):
    def setUp(self):
        # Signal mocks MUST precede any mocked process handles. No real
        # processes may be spawned or signalled by these tests.
        self.signals = self.enterContext(patch.object(oneshot_wps.os, "killpg"))
        self.group_lookup = self.enterContext(
            patch.object(oneshot_wps.os, "getpgid", return_value=424242))
        self.spawn = self.enterContext(patch.object(oneshot_wps.subprocess, "Popen"))
        self.read = self.enterContext(patch.object(oneshot_wps.os, "read"))
        self.enterContext(patch.object(oneshot_wps.subprocess, "run"))
        self.enterContext(patch.object(oneshot_wps, "available", return_value=True))
        self.enterContext(patch.object(oneshot_wps.tools, "log"))
        self.enterContext(patch.object(wps.iface_mod, "get_interfaces", return_value=IFACES))
        self.enterContext(patch.object(wps.iface_mod, "is_in_monitor", return_value=False))
        self.mode_change = self.enterContext(
            patch.object(wps.iface_mod, "disable_monitor", return_value=True))
        self.enterContext(patch.object(oneshot_wps.select, "select",
                                     return_value=([123], [], [])))

    def replay(self, lines, chunks=None, exit_code=0):
        proc = Mock(pid=424242)
        proc.stdout.fileno.return_value = 123
        self.read.side_effect = (chunks if chunks is not None else
                                 [(line + "\n").encode() for line in lines]) + [b""]
        # Output that the child would produce AFTER a premature kill is lost.
        proc.stdout.read.return_value = b""
        proc.poll.return_value = exit_code
        proc.wait.return_value = 0
        self.spawn.return_value = proc
        return oneshot_wps.run_pixie("wlan1", TARGET, lambda event: None,
                                     None, timeout=3)

    def test_nack_then_offline_calculation_and_credentials(self):
        result = self.replay([
            "[*] Received WSC NACK", "[*] Running Pixiewps...",
            "[+] WPS PIN: 12345670", "[+] WPA PSK: fixture-password"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["psk"], "fixture-password")

    def test_wps_fail_then_offline_calculation_and_credentials(self):
        result = self.replay([
            "wlan1: WPS-FAIL", "[*] Running Pixiewps...",
            "[+] WPS PIN: 12345670", "[+] WPA PSK: fixture-password"])
        self.assertEqual(result.get("psk"), "fixture-password", result)

    def test_offline_failure_still_fails(self):
        result = self.replay([
            "[*] Received WSC NACK", "[*] Running Pixiewps...",
            "[-] WPS pin not found!"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "pixie fail")

    def test_partial_lines_and_batched_output_preserve_credentials(self):
        result = self.replay([], chunks=[
            b"[*] Received WSC NA", b"CK\n[*] Running Pixiewps...\n[+] WPS P",
            b"IN: 12345670\n[+] WPA PSK: fixture-password\n"])
        self.assertEqual(result.get("pin"), "12345670", result)
        self.assertEqual(result.get("psk"), "fixture-password", result)

    def test_final_line_without_newline_is_read(self):
        result = self.replay([], chunks=[b"[+] WPA PSK: fixture-password"])
        self.assertEqual(result.get("psk"), "fixture-password", result)

    def test_normal_exit_without_credentials_is_not_timeout(self):
        result = self.replay(["[*] No credential result"], exit_code=0)
        self.assertEqual(result["reason"], "no result")

    def test_binary_crash_is_not_timeout(self):
        result = self.replay(["[*] Started"], exit_code=-11)
        self.assertEqual(result["reason"], "exit -11")

    def test_insufficient_data_is_reported(self):
        result = self.replay(["[!] Not enough data to run Pixie Dust attack"])
        self.assertEqual(result["reason"], "insufficient data")

    def test_internal_interface_never_spawns_oneshot(self):
        result = oneshot_wps.run_pixie("wlan0", TARGET, lambda event: None,
                                       None, timeout=0)
        self.spawn.assert_not_called()
        self.signals.assert_not_called()
        self.assertFalse(result["ok"])

    def test_missing_external_does_not_select_internal(self):
        with patch.object(wps.iface_mod, "get_interfaces", return_value=IFACES[:1]):
            self.assertIsNone(wps._managed_name("wlan1mon", "wlan1"))

    def test_explicit_internal_is_rejected(self):
        self.assertIsNone(wps._managed_name("wlan0", "wlan0"))
        self.assertIsNone(wps.to_managed("wlan0", "wlan0"))
        self.mode_change.assert_not_called()

    def test_external_rename_is_resolved(self):
        self.assertEqual(wps._managed_name("wlan1mon", "wlan1mon"), "wlan1")

    def test_dead_parent_still_uses_its_dedicated_group(self):
        self.group_lookup.side_effect = ProcessLookupError
        oneshot_wps._kill_group(Mock(pid=424242))
        self.signals.assert_has_calls([
            call(424242, signal.SIGTERM), call(424242, signal.SIGKILL)])
        self.group_lookup.assert_not_called()

    def test_parent_exit_does_not_skip_child_cleanup(self):
        proc = Mock(pid=424242)
        proc.wait.return_value = 0
        oneshot_wps._kill_group(proc)
        self.assertEqual(self.signals.call_args_list, [
            call(424242, signal.SIGTERM), call(424242, signal.SIGKILL)])

    def test_invalid_process_ids_never_send_signals(self):
        for pid in (Mock(), 0, 1, -1, None):
            oneshot_wps._kill_group(Mock(pid=pid))
        self.signals.assert_not_called()

    def test_unknown_driver_never_spawns_oneshot(self):
        with patch.object(wps.iface_mod, "get_interfaces", return_value=[("wlan1", "unknown")]):
            result = oneshot_wps.run_pixie("wlan1", TARGET, lambda event: None,
                                           None, timeout=0)
        self.spawn.assert_not_called()
        self.assertFalse(result["ok"])

    def test_monitor_interface_never_spawns_oneshot(self):
        with patch.object(wps.iface_mod, "is_in_monitor", return_value=True):
            result = oneshot_wps.run_pixie("wlan1", TARGET, lambda event: None,
                                           None, timeout=0)
        self.spawn.assert_not_called()
        self.assertEqual(result["reason"], "not managed")


if __name__ == "__main__":
    unittest.main()

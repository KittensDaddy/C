"""Headless phone-controller service lifecycle.

The service is intentionally independent of the browser/phone: disconnecting
the phone, locking it, or closing Safari leaves the server and any active job
running. Only SIGTERM/SIGINT (or a service restart) stops the controller.
"""
import ipaddress
import json
import signal
import socket
import subprocess
import sys
import threading
import time

import config
from controller.jobs import JobController
from controller.private import read_private
from controller.server import Server
from network.access_point import AP_ADDRESS, LOCAL_HOSTNAME


def local_hosts():
    """Hostnames/IPs the controller may legitimately be reached on."""
    hosts = {LOCAL_HOSTNAME, AP_ADDRESS, '127.0.0.1', 'localhost'}
    try:
        result = subprocess.run(['ip', '-j', '-4', 'addr', 'show'],
                                capture_output=True, text=True, timeout=3)
        if result.returncode == 0:
            for item in json.loads(result.stdout):
                for addr in item.get('addr_info', []):
                    value = ipaddress.ip_address(addr['local'])
                    if not value.is_loopback:
                        hosts.add(str(value))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        pass
    try:
        hosts.add(socket.gethostname())
    except OSError:
        pass
    return tuple(sorted(hosts))


def _log(message):
    try:
        with open(config.LOG_FILE, 'a') as stream:
            stream.write('[%s] %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), message))
    except OSError:
        pass


def serve(address=('0.0.0.0', 8080), private=None, stop_event=None,
          hosts=None):
    """Run the controller until stopped. Blocking; used by main.py and tests."""
    private = read_private() if private is None else private
    code = private.get('login_code')
    if not code:
        raise RuntimeError('Controller credentials missing; run: sudo python3 -m controller.private')

    jobs = JobController()
    server = Server(address, code, jobs,
                    hosts=hosts if hosts is not None else local_hosts())
    done = threading.Event()
    external_stop = stop_event or threading.Event()

    def poll_device():
        while not done.is_set():
            jobs.refresh_device()
            done.wait(5)

    threading.Thread(target=poll_device, name='phone-device', daemon=True).start()
    http_thread = threading.Thread(target=server.serve_forever,
                                   kwargs={'poll_interval': 0.2}, daemon=True)
    http_thread.start()
    _log('phone controller listening on %s:%s' % server.server_address)

    def request_stop(signum=None, frame=None):
        external_stop.set()

    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[sig] = signal.signal(sig, request_stop)
    try:
        while http_thread.is_alive() and not external_stop.is_set():
            external_stop.wait(0.2)
    finally:
        done.set()
        jobs.stop_flag.set()
        server.shutdown()
        with server.auth_lock:
            server.sessions.clear()
        if jobs.worker and jobs.worker.is_alive():
            jobs.worker.join(timeout=15)
        server.server_close()
        http_thread.join(timeout=2)
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
        _log('phone controller stopped')
    return jobs


def main():
    try:
        serve()
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        raise

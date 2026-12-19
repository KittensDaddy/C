"""Authenticated, same-origin, standard-library HTTP API and SSE server."""
from collections import deque
import hmac
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import unquote, urlsplit

import config
from controller.jobs import Busy, JobController, syscheck
from controller.private import validate_login_code

STATIC = Path(__file__).parent / 'static'


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, code, jobs=None, hosts=()):
        validate_login_code(code)
        self.code = code
        self.jobs = jobs or JobController()
        self.sessions = {}
        self.attempts = deque(maxlen=16)
        self.auth_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(24)
        self.hosts = {'wifibox.local', '192.168.50.1', '127.0.0.1', 'localhost', *hosts}
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def session(self, token):
        with self.auth_lock:
            record = self.sessions.get(token)
            if record and record['expires'] > time.monotonic():
                return record
            self.sessions.pop(token, None)
        return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args):
        # Avoid writing login bodies, session tokens and credential URLs to logs.
        pass

    def headers_for(self, status, content_type, length=None, extra=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if length is not None:
            self.send_header('Content-Length', str(length))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()

    def reply(self, status, payload, extra=()):
        data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()
        self.headers_for(status, 'application/json', len(data), extra)
        self.wfile.write(data)

    def valid_host(self):
        try:
            host = urlsplit('http://' + self.headers.get('Host', '')).hostname
            return host in self.server.hosts
        except ValueError:
            return False

    def authenticated(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            token = cookie['wifibox_session'].value
        except (KeyError, ValueError, CookieError):
            return None, None
        return token, self.server.session(token)

    def do_GET(self):
        try:
            self.get()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass

    def get(self):
        if not self.valid_host():
            return self.reply(403, {'error': 'Invalid host'})
        path = urlsplit(self.path).path
        assets = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}
        if path in assets:
            asset = STATIC / assets[path]
            data = asset.read_bytes()
            content_type = mimetypes.guess_type(asset.name)[0] or 'application/octet-stream'
            self.headers_for(200, content_type + '; charset=utf-8', len(data))
            return self.wfile.write(data)
        token, session = self.authenticated()
        if not session:
            return self.reply(401, {'error': 'Sign in with the controller password'})
        if path == '/api/session':
            return self.reply(200, {'csrf': session['csrf']})
        if path == '/api/state':
            return self.reply(200, self.server.jobs.snapshot())
        if path == '/api/settings':
            return self.reply(200, self.server.jobs.get_settings())
        if path == '/api/results':
            return self.reply(200, self.server.jobs.results())
        if path == '/api/cameras':
            return self.reply(200, self.server.jobs.cameras_state())
        if path == '/api/syscheck':
            with self.server.jobs.lock:
                device = dict(self.server.jobs.device)
            return self.reply(200, syscheck(device))
        if path == '/api/events':
            return self.events(token)
        if path.startswith('/api/download/'):
            return self.download(unquote(path[len('/api/download/'):]))
        self.reply(404, {'error': 'Not found'})

    def events(self, token):
        # Each reconnect gets a full snapshot. Jobs have no dependency on this
        # stream's lifetime. Bounded streams also recheck authentication often.
        self.headers_for(200, 'text/event-stream', extra=(('Connection', 'close'),))
        self.close_connection = True
        end = time.monotonic() + 45
        while time.monotonic() < end and self.server.session(token):
            data = json.dumps(self.server.jobs.snapshot(), ensure_ascii=True)
            self.wfile.write(('event: state\ndata: ' + data + '\n\n').encode())
            self.wfile.flush()
            time.sleep(1)

    def download(self, name):
        if not name or '/' in name or '\\' in name or '\0' in name or name in ('.', '..'):
            return self.reply(404, {'error': 'Capture not found'})
        if Path(name).suffix not in ('.cap', '.pcap', '.pcapng', '.22000', '.hccapx'):
            return self.reply(404, {'error': 'Capture not found'})
        try:
            fd = os.open(Path(config.CAPTURE_DIR) / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            import stat
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return self.reply(404, {'error': 'Capture not found'})
                from urllib.parse import quote
                self.headers_for(200, 'application/octet-stream', info.st_size,
                    (('Content-Disposition', "attachment; filename*=UTF-8''" + quote(name, safe='')),))
                remaining = info.st_size
                while remaining:
                    block = stream.read(min(65536, remaining))
                    if not block:
                        self.close_connection = True
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
        except OSError:
            self.reply(404, {'error': 'Capture not found'})

    def do_POST(self):
        try:
            self.post()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            pass
        except (ValueError, TypeError):
            self.close_connection = True
            self.reply(400, {'error': 'Invalid JSON request'})

    def post(self):
        self.close_connection = True
        if not self.valid_host():
            return self.reply(403, {'error': 'Invalid host'})
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + self.headers.get('Host', ''):
            return self.reply(403, {'error': 'Same-origin requests only'})
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json' or self.headers.get('X-Wifibox-Request') != '1':
            return self.reply(403, {'error': 'Structured controller requests only'})
        length = int(self.headers.get('Content-Length', '0'))
        if not 1 <= length <= 32768 or self.headers.get('Transfer-Encoding'):
            return self.reply(413, {'error': 'Invalid request size'})
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            return self.reply(400, {'error': 'Expected a JSON object'})
        path = urlsplit(self.path).path
        if path == '/api/login':
            return self.login(body)
        token, session = self.authenticated()
        if not session:
            return self.reply(401, {'error': 'Sign in again'})
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), session['csrf']):
            return self.reply(403, {'error': 'Invalid session token'})
        jobs = self.server.jobs
        try:
            if path == '/api/logout':
                with self.server.auth_lock:
                    self.server.sessions.pop(token, None)
                return self.reply(200, {'ok': True}, (('Set-Cookie', 'wifibox_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict'),))
            if path == '/api/scan' and not body:
                return self.reply(202, {'job_id': jobs.scan()})
            if path == '/api/auto' and set(body) == {'mode'}:
                return self.reply(202, {'job_id': jobs.auto(body['mode'])})
            if path == '/api/preview' and set(body) == {'mode', 'bssids'}:
                return self.reply(200, jobs.preview(body['mode'], body['bssids']))
            if path == '/api/run' and set(body) == {'preview_id'}:
                return self.reply(202, {'job_id': jobs.run(body['preview_id'])})
            if path == '/api/stop' and set(body) == {'job_id'}:
                return self.reply(200, jobs.stop(body['job_id']))
            if path == '/api/skip' and set(body) == {'job_id'}:
                return self.reply(200, jobs.skip(body['job_id']))
            if path == '/api/adapter/refresh' and not body:
                return self.reply(200, jobs.refresh_adapter())
            if path == '/api/reboot' and body == {'confirm': True}:
                return self.reply(202, jobs.request_reboot())
            if path == '/api/settings':
                return self.reply(200, jobs.update_settings(body))
            if path == '/api/cameras/scan' and not body:
                return self.reply(202, {'job_id': jobs.cameras_scan()})
            if path == '/api/cameras/attack' and set(body) == {'ip'}:
                return self.reply(202, {'job_id': jobs.cameras_attack(body['ip'])})
            if path == '/api/crack' and set(body) == {'name', 'method'}:
                return self.reply(202, {'job_id': jobs.crack(body['name'], body['method'])})
        except Busy as error:
            return self.reply(409, {'error': str(error)})
        except ValueError as error:
            return self.reply(400, {'error': str(error)})
        self.reply(404, {'error': 'Unknown action or fields'})

    def login(self, body):
        now = time.monotonic()
        with self.server.auth_lock:
            attempts = self.server.attempts
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 5:
                return self.reply(429, {'error': 'Wait a minute before trying again'})
            username = body.get('username', '')
            password = body.get('password')
            # Username must be left blank. A filled username never logs in,
            # even when the password is correct. Both fields use one generic
            # error and both failures count against the rate limit.
            valid = (isinstance(username, str) and username == '' and
                     isinstance(password, str) and
                     hmac.compare_digest(password.encode(), self.server.code.encode()))
            if not valid:
                attempts.append(now)
                return self.reply(401, {'error': 'Incorrect username or password'})
            self.server.sessions = {k: v for k, v in self.server.sessions.items() if v['expires'] > now}
            if len(self.server.sessions) >= 16:
                self.server.sessions.pop(next(iter(self.server.sessions)))
            token = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(24)
            self.server.sessions[token] = dict(csrf=csrf, expires=now + 86400)
        self.reply(200, {'csrf': csrf}, (('Set-Cookie', 'wifibox_session=%s; Path=/; Max-Age=86400; HttpOnly; SameSite=Strict' % token),))

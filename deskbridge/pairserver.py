"""The pairing endpoint: `GET /pair/<token>` serves the one-time script, `POST /pair/<token>` takes
the PC's report. Used by the TLS bridge (same port as the tunnel) and, in Tailscale mode, by a
short-lived HTTP server that `pair new` starts on the server's Tailscale address."""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import pair
from .util import Fail

MAX_BODY = 64 * 1024


def handle(method, path, body):
    """Returns (status, content_type, bytes)."""
    parts = path.split('?')[0].strip('/').split('/')
    if len(parts) != 2 or parts[0] != 'pair':
        return 404, 'text/plain', b'not found\n'
    token = parts[1]
    pending = pair.read_pending(token)
    if not pending or pending['expires'] < time.time():
        return 404, 'text/plain', "Write-Host '[deskbridge] 配对命令无效或已过期，请在服务器上重新运行 deskbridge pair new' -ForegroundColor Red\n".encode()
    if method == 'GET':
        if pending['status'] != 'waiting':
            return 410, 'text/plain', "Write-Host '[deskbridge] 这条配对命令已经用过了' -ForegroundColor Red\n".encode()
        return 200, 'text/plain; charset=utf-8', pair.render_script(token, pending).encode('utf-8')
    if method == 'POST':
        try:
            report = json.loads(body.decode('utf-8-sig'))
            result = pair.finalize(token, report)
        except Fail as e:
            return 400, 'application/json', json.dumps({'ok': False, 'error': e.msg}, ensure_ascii=False).encode()
        except (ValueError, KeyError, TypeError) as e:
            return 400, 'application/json', json.dumps({'ok': False, 'error': f'bad report: {e}'}).encode()
        return 200, 'application/json', json.dumps(result).encode()
    return 405, 'text/plain', b'method not allowed\n'


def serve_tailscale(token):
    """Foreground server for one pairing; exits once paired or expired."""
    pending = pair.read_pending(token)
    if not pending:
        return
    host, port = pending['bind']

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status, ctype, data):
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._reply(*handle('GET', self.path, b''))

        def do_POST(self):
            n = min(int(self.headers.get('Content-Length') or 0), MAX_BODY)
            self._reply(*handle('POST', self.path, self.rfile.read(n)))

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.timeout = 2
    while True:
        server.handle_request()
        p = pair.read_pending(token)
        if not p or p['status'] != 'waiting' or p['expires'] < time.time():
            time.sleep(1)
            break
    server.server_close()

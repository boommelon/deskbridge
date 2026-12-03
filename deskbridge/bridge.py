"""The TLS bridge (`deskbridge bridge`, run by the deskbridge-bridge systemd service).

PCs on networks that stall outbound SSH (some mobile carriers do) still pass TLS, so the PC wraps
its reverse SSH connection in TLS to this port (assets/forwarder.cs). The certificate is self-signed and the PC pins its
SHA-256, so no domain or CA is needed. After the handshake the first line decides what it is:
  DESKBRIDGE1 <secret>\\n   -> raw pipe to this server's sshd (the PC's reverse tunnel)
  GET|POST /pair/<token>     -> the pairing endpoint
Anything else is dropped, so the port reveals nothing without the secret."""
import asyncio
import hmac
import os
import ssl
import sys
import time

from . import pairserver, util

HELLO = b'DESKBRIDGE1 '


def log(msg):
    print(time.strftime('%H:%M:%S ') + msg, flush=True)


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def serve_http(first, reader, writer):
    method, path = (first.decode('latin-1').split() + ['', ''])[:2]
    length = 0
    while True:
        line = await asyncio.wait_for(reader.readline(), 15)
        if line in (b'\r\n', b'\n', b''):
            break
        name, _, value = line.decode('latin-1').partition(':')
        if name.strip().lower() == 'content-length':
            length = min(int(value.strip() or 0), pairserver.MAX_BODY)
    body = await asyncio.wait_for(reader.readexactly(length), 15) if length else b''
    status, ctype, data = pairserver.handle(method, path, body)
    head = (f'HTTP/1.1 {status} X\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n'
            'Connection: close\r\n\r\n').encode()
    writer.write(head + data)
    await writer.drain()
    log(f'pair {method} {status}')


def make_handler(secret, sshd_port):
    async def handle(reader, writer):
        peer = (writer.get_extra_info('peername') or ('?',))[0]
        try:
            first = await asyncio.wait_for(reader.readline(), 15)
            if first.startswith(HELLO):
                if not hmac.compare_digest(first[len(HELLO):].strip(), secret):
                    log(f'bad secret from {peer}')
                    return
                up_r, up_w = await asyncio.open_connection('127.0.0.1', sshd_port)
                log(f'tunnel open from {peer}')
                start = time.time()
                await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
                log(f'tunnel close from {peer} after {round((time.time() - start) / 60, 1)} min')
                return
            if first[:4] in (b'GET ', b'POST'):
                await serve_http(first, reader, writer)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
            pass
        except Exception as e:  # never let one bad request go unlogged
            log(f'error from {peer}: {e!r}')
        finally:
            try:
                writer.close()
            except Exception:
                pass
    return handle


async def main(port=None):
    s = util.load_state()
    t = s.get('tls')
    if not t:
        sys.exit('deskbridge: TLS 未配置，先运行 deskbridge setup --link tls')
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(os.path.join(util.TLS_DIR, 'cert.pem'), os.path.join(util.TLS_DIR, 'key.pem'))
    port = port or t['port']
    server = await asyncio.start_server(make_handler(t['secret'].encode(), s.get('sshd_port', 22)),
                                        '0.0.0.0', port, ssl=ctx, ssl_handshake_timeout=15)
    log(f'deskbridge bridge listening on :{port}')
    async with server:
        await server.serve_forever()


def run(port=None):
    try:
        asyncio.run(main(port))
    except KeyboardInterrupt:
        pass

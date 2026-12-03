"""Offline tests: run with `python3 -m unittest discover tests` from the repo root."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

TMP = tempfile.mkdtemp(prefix='deskbridge-test-')
os.environ['DESKBRIDGE_HOME'] = TMP
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from deskbridge import pair, pairserver, util  # noqa: E402


class Blocks(unittest.TestCase):
    def test_block_add_replace_remove(self):
        text = util.set_block('# mine\n', '<!-- b -->', '<!-- e -->', 'one')
        self.assertEqual(text, '# mine\n\n<!-- b -->\none\n<!-- e -->\n')
        text = util.set_block(text, '<!-- b -->', '<!-- e -->', 'two')
        self.assertIn('two', text)
        self.assertNotIn('one', text)
        self.assertEqual(util.set_block(text, '<!-- b -->', '<!-- e -->', None), '# mine\n')

    def test_set_line(self):
        text = util.set_line('a\nkey old\n', 'key', 'key new')
        self.assertEqual(text, 'a\nkey new\n')
        self.assertEqual(util.set_line(text, 'key', None), 'a\n')


class SshConfig(unittest.TestCase):
    def test_tls_entry(self):
        conf = pair.ssh_entry('my-pc', {'link': 'tls', 'user': 'me', 'remote_port': 2223})
        self.assertIn('Match host my-pc !exec', conf)
        self.assertIn('Port 2223', conf)
        self.assertIn('StrictHostKeyChecking yes', conf)
        # The file is Included at the top of ~/.ssh/config: it must hand back an all-hosts context.
        self.assertTrue(conf.rstrip().endswith('Host *'))

    def test_tunnel_key_is_restricted(self):
        line = pair.tunnel_key_line({'server_id': 'srv'}, 'my-pc', 'ssh-ed25519 AAAA', 2223)
        for part in ('restrict', 'permitlisten="127.0.0.1:2223"', 'command="/bin/false"', 'permitopen="127.0.0.1:9"'):
            self.assertIn(part, line)


class PairEndpoint(unittest.TestCase):
    def setUp(self):
        os.makedirs(util.PENDING_DIR, exist_ok=True)
        self.token = 'T' * 24
        pair.write_pending(self.token, {'alias': 'pc', 'link': 'tailscale', 'status': 'waiting',
                                        'expires': int(time.time()) + 60, 'base': 'http://x'})

    def test_unknown_token_and_path(self):
        self.assertEqual(pairserver.handle('GET', '/pair/' + 'A' * 24, b'')[0], 404)
        self.assertEqual(pairserver.handle('GET', '/etc/passwd', b'')[0], 404)
        self.assertEqual(pairserver.handle('GET', '/pair/../../x', b'')[0], 404)

    def test_bad_report_rejected(self):
        status, _, body = pairserver.handle('POST', '/pair/' + self.token,
                                            json.dumps({'user': 'me', 'hostkey': 'not a key'}).encode())
        self.assertEqual(status, 400)
        self.assertFalse(json.loads(body)['ok'])
        self.assertEqual(pair.read_pending(self.token)['status'], 'waiting')

    def test_expired(self):
        p = pair.read_pending(self.token)
        p['expires'] = 1
        pair.write_pending(self.token, p)
        self.assertEqual(pairserver.handle('GET', '/pair/' + self.token, b'')[0], 404)


class Cli(unittest.TestCase):
    def test_help_and_json_error(self):
        env = {**os.environ, 'PYTHONPATH': ROOT}
        r = subprocess.run([sys.executable, '-m', 'deskbridge', '--help'], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0)
        self.assertIn('setup', r.stdout)
        r = subprocess.run([sys.executable, '-m', 'deskbridge', 'unpair', 'nope', '--json'],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertFalse(json.loads(r.stdout)['ok'])


if __name__ == '__main__':
    unittest.main()

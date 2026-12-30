"""Boundary checks for worker directories, codex hooks, and credential isolation."""
import json
import os
import pathlib
import secrets
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'app'))
import codex_transport as t
import codex_turn_note as note
import workers as w

FAKE_PLAN = dict(provider_id='bigmodel-api', model='GLM-5.4', base_url='https://open.bigmodel.cn/api/anthropic', api_key='sk-test-fake-key-123456')


class Boundaries(unittest.TestCase):
    def setUp(self):
        w.WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
        w.RUNS.mkdir(mode=0o700, parents=True, exist_ok=True)

    def test_no_cwd_escape(self):
        for p in (w.HOME, w.WORK.parent, w.HOME / '.ssh', w.ROOT / 'data', w.Path('/')):
            with self.assertRaises(ValueError):
                w._target('codex', '', p, 'job')
        with self.assertRaises(ValueError):
            w._folder('../bad')

    def test_active_duplicate(self):
        root = t.ROOT
        with tempfile.TemporaryDirectory(dir=w.ROOT / 'tests') as d:
            t.ROOT = note.ROOT = pathlib.Path(d)
            try:
                sid, turn = str(uuid.uuid4()), str(uuid.uuid4())
                n = secrets.token_hex(12)
                path = t.ROOT / ('pending-' + note.key(sid, turn) + '.json')
                note.save(path, dict(nonce=n))
                self.assertFalse(t.withdraw(sid, turn, secrets.token_hex(12)))
                self.assertTrue(path.exists())
                note.save(t.ROOT / ('noted-' + n + '.json'), dict(key=note.key(sid, turn), state='emitted'))
                self.assertTrue(t.delivery(sid, turn, n, time.time() + 10)['ok'])
                self.assertFalse(t.delivery(sid, turn, secrets.token_hex(12), time.time() + 10)['ok'])
                self.assertTrue(t.withdraw(sid, turn, n))
            finally:
                t.ROOT = note.ROOT = root

    def test_any_argv_without_provider_key(self):
        with tempfile.TemporaryDirectory(dir=w.ROOT / 'tests') as d, patch.object(w.cli, 'get_plan', return_value=FAKE_PLAN):
            for kind in ('codex', 'claude'):
                a, e, _, fds = w.cli.command(kind, '', w.WORK, '本机验收', 'bigmodel-api', d)
                try:
                    if os.name == 'nt' and kind == 'claude':
                        self.assertNotIn(FAKE_PLAN['api_key'], str(a))
                    else:
                        self.assertNotIn(FAKE_PLAN['api_key'], str(a) + str(e))
                    if kind == 'codex':
                        self.assertNotIn('--model', a)
                        self.assertNotIn('--ignore-user-config', a)
                finally:
                    for fd in fds:
                        os.close(fd)


if __name__ == '__main__':
    unittest.main()

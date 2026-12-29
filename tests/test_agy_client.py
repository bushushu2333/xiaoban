"""Offline unit tests for Antigravity sidecar bridge (optional live checks skipped if not installed)."""
import asyncio
import contextlib
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'app'))
import agy_client as agy
from antigravity_read import _visible


class AgY(unittest.TestCase):
    def test_01_cli(self):
        if not agy.AGENT.is_file():
            self.skipTest('Antigravity agentapi CLI not installed on this host')
        for name, flag in [('new-conversation', '--model'), ('send-message', '--as-user')]:
            s = subprocess.run([str(agy.AGENT), name, '--help'], capture_output=True, text=True, timeout=5)
            self.assertIn(flag, s.stdout + s.stderr)

    def test_02_live_transcript(self):
        if not agy.BRAIN.is_dir():
            self.skipTest('Antigravity brain directory not present on this host')
        for p in sorted(agy.BRAIN.glob('*/.system_generated/logs/transcript_full.jsonl'), key=lambda x: x.stat().st_mtime, reverse=True):
            visible = list(_visible(p))
            if len(visible) < 2 or visible[-2][0] != 'user' or visible[-1][0] != 'assistant':
                continue
            marker = visible[-2][1]
            if not marker or sum(marker in text for role, text in visible if role == 'user') != 1:
                continue
            sid = p.parents[2].name
            q = dict(requested=sid, created=p.stat().st_mtime, marker=marker)
            self.assertEqual(agy._response(q), (sid, visible[-1][1]))
            self.assertEqual(agy._response(dict(q, marker=uuid.uuid4().hex)), ('', ''))
            return
        self.skipTest('No readable transcript pair present')

    @contextlib.contextmanager
    def private(self):
        original = agy.DATA, agy.RUNS, agy.WORK, agy.BEAT
        with tempfile.TemporaryDirectory(dir=agy.ROOT / 'tests') as path:
            try:
                agy.DATA = pathlib.Path(path)
                agy.RUNS = agy.DATA / 'runs'
                agy.WORK = agy.DATA / 'work'
                agy.BEAT = agy.DATA / 'beat'
                yield
            finally:
                agy.DATA, agy.RUNS, agy.WORK, agy.BEAT = original

    def test_03_unavailable(self):
        with self.private():
            self.assertFalse(agy.ready())

            async def never(sid):
                raise AssertionError

            status = asyncio.run(agy.run('isolated', 'antigravity', '', '', '仅校验派单入口', never))
            self.assertEqual(status['status'], 'blocked')
            self.assertFalse(agy.RUNS.exists())
            with self.assertRaises(ValueError):
                agy._base('../x')

    def test_04_expired_mutated_and_cancelled(self):
        with self.private(), contextlib.closing(sqlite3.connect(agy.DATA / 'pa.db', isolation_level=None)) as con:
            con.executescript(
                """CREATE TABLE messages(id,role,platform,status,mid);
            CREATE TABLE jobs(id,body,version,created,ref,kind,state,platform);
            INSERT INTO messages VALUES ('in','user','weixin','processed','mid');"""
            )
            for stage in ('expired', 'cancelled', 'mutated', 'already_claimed', 'paused'):
                job = stage
                b = dict(provider='antigravity', instruction='隔离校验', title='校验')
                con.execute(
                    "INSERT INTO jobs VALUES(?,?,1,?,'in','harness',?,'weixin')",
                    (job, json.dumps(b), time.time() - (300 if stage == 'expired' else 0), 'paused' if stage == 'paused' else 'active'),
                )
                folder = agy._base(job)
                folder.mkdir(mode=0o700, parents=True)
                r = dict(requested='', session_id='', version=1, identity=agy._identity(b), status='running', created=time.time())
                agy._write(folder / 'antigravity.json', r)
                if stage == 'cancelled':
                    self.assertTrue(agy.cancel(job)['stopped'])
                    self.assertEqual(agy.recover(job)['status'], 'blocked')
                if stage == 'mutated':
                    con.execute('UPDATE jobs SET body=? WHERE id=?', (json.dumps(dict(b, title='已改')), job))
                if stage == 'already_claimed':
                    (folder / 'claimed').touch(mode=0o600)
                agy._consume(folder)
                if stage == 'already_claimed':
                    self.assertFalse((folder / 'receipt.json').exists())
                else:
                    self.assertEqual(agy.recover(job)['status'], 'blocked')
                    self.assertFalse((folder / 'claimed').exists())


if __name__ == '__main__':
    unittest.main()

"""Offline routing and transcript regression tests using only isolated local files."""
import asyncio
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import harness
import harness_router as router
import maus_client
import workers


class PortableRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for module, key, value in (
            (router, 'HOME', self.root),
            (router, 'ROOT', self.root),
            (router, '_PLAN', {}),
            (router, '_COOL', {}),
            (router, '_EXPIRY', 0.0),
            (router, '_STATE', {}),
            (workers, 'RUNS', self.root / 'runs'),
            (maus_client, 'CLI', self.root / 'no-cli.js'),
            (maus_client, 'ROOT', self.root),
        ):
            self.addCleanup(setattr, module, key, getattr(module, key))
            setattr(module, key, value)

    def test_config_order_and_subscriptions(self):
        order = list(reversed(router.DEFAULT))
        settings = self.root / 'settings.json'
        settings.write_text(json.dumps({'harness_order': order, 'plans': ['kimi', 'bigmodel-api-3']}))
        self.assertEqual(router.order(router.settings()), tuple(order))
        self.assertEqual(router.plans('claude'), ('kimi', 'bigmodel-api-3'))
        router.limit('kimi')
        self.assertEqual(router.plans('zcode'), ('bigmodel-api-3',))
        self.assertEqual(router.plans('opencode'), ('bigmodel-api-3',))
        self.assertEqual(router.plans('codex'), ('native',))
        settings.write_text(json.dumps({'harness_order': ['codex'] * len(order)}))
        self.assertEqual(router.order(router.settings()), router.DEFAULT)

    def test_harness_health_and_auto_routing(self):
        rows = workers.harness_health(refresh=True)
        self.assertEqual(tuple(rows), router.DEFAULT)
        for row in rows.values():
            self.assertIn(row['status'], ('online', 'offline'))
            self.assertEqual(set(row), {'status', 'reason', 'desktop_visible', 'cooldown_until'})
        self.assertEqual(workers.harness_health(), rows)
        for plan in workers.cli.PLANS:
            router.limit(plan)
        for name in ('zcode', 'opencode', 'claude'):
            if rows[name]['status'] == 'online':
                self.assertEqual(workers.harness_health()[name]['status'], 'cooldown')

    def test_no_duplicate_recovery_and_all_offline(self):
        async def never(*args):
            raise AssertionError('must never dispatch')
        for name in router.DEFAULT:
            router.cool(name, '暂不可用')
        row = asyncio.run(workers.run('isolated', 'auto', '', '', '隔离检查', never, on_switch=never))
        self.assertEqual(row['status'], 'blocked')
        for name in router.DEFAULT:
            self.assertIn(name, row['text'])
        self.assertEqual(workers.recover('isolated'), row)
        self.assertEqual(asyncio.run(workers.run('isolated', 'auto', '', '', '重复调用', never)), row)
        for until, _ in router._COOL.values():
            self.assertTrue(295 < until - time.time() <= 300)

    def test_cross_harness_failover_before_side_effects(self):
        for result in (dict(status='offline'), dict(status='failed', error='429 rate limit'),
                       dict(status='failed', error='operation not permitted'), dict(status='failed', launch_timeout=True)):
            self.assertTrue(workers._retryable(result))
            for key in ('used', 'bad_stream', 'steer'):
                self.assertFalse(workers._retryable(dict(result, **{key: True})))
        for provider, event in [
            ('zcode', dict(type='tool.updated')),
            ('codex', dict(type='item.started', item={'type': 'file_change'})),
            ('opencode', dict(type='tool_use')),
            ('claude', dict(type='assistant', message={'content': [{'type': 'tool_use'}]})),
        ]:
            result = dict(provider=provider, status='failed', error='429')
            workers._consume(io.BytesIO(json.dumps(event).encode()+b'\n'), result)
            self.assertTrue(result.get('used'))
            self.assertFalse(workers._retryable(result))

    def test_visible_workspace(self):
        first = router.workspace('one', '../运营:月报*?')
        second = router.workspace('two', '../运营:月报*?')
        self.assertEqual(first.parent, self.root/'Documents'/'XiaoBan-Work')
        self.assertTrue(first.parent.is_dir())
        self.assertNotEqual(first, second)
        self.assertNotRegex(first.name, r'[<>:"/\\|?*]')

    def test_only_clear_pre_action_failures_can_retry(self):
        rate = {'status': 'failed', 'error': '429'}
        self.assertTrue(workers._retryable(rate))
        for event in (dict(rate, used=True), dict(rate, steer='pending'),
                      dict(rate, status='unknown'), dict(rate, status='partial')):
            self.assertFalse(workers._retryable(event))
        self.assertEqual(workers._outcome('done', '已有正文\nZZ_STATUS=partial'), ('partial', '已有正文'))

    @unittest.skipUnless(os.name == 'nt', 'Windows read-only process timestamps')
    def test_windows_pidstamp(self):
        stamp = workers._pidstamp(os.getpid())
        self.assertTrue(stamp)
        self.assertEqual(stamp, harness._win_pidstamp(os.getpid()))

    def test_bad_stream_never_retries(self):
        receipt = {'provider': 'opencode', 'status': 'failed', 'error': '429'}
        workers._consume(io.BytesIO(b'non-event\n'), receipt)
        self.assertFalse(workers._retryable(receipt))

    def test_opencode_events(self):
        sid = 'ses_' + 'b' * 31
        records = [
            dict(type='step_start', sessionID=sid, part=dict(messageID='m')),
            dict(type='tool_use', part=dict(tool='edit')),
            dict(type='text', part=dict(text='列表已更新\nZZ_STATUS=done')),
            dict(type='step_finish', part=dict(reason='stop')),
        ]
        stream = io.BytesIO(b''.join(json.dumps(row).encode() + b'\n' for row in records))
        receipt = {'provider': 'opencode', 'requested': sid}
        workers._consume(stream, receipt)
        self.assertEqual(receipt['session_id'], sid)
        self.assertTrue(receipt['finished'] and receipt['used'])
        self.assertEqual(workers._outcome('done', receipt['text']), ('done', '列表已更新'))

    def test_opencode_history_read_only(self):
        db = self.root/'opencode.db'
        sid = 'ses_' + 'a' * 31
        now = int(time.time() * 1000)
        with contextlib.closing(sqlite3.connect(db)) as con, con:
            con.executescript('''
                CREATE TABLE session(id,directory,title,time_updated,time_archived,parent_id);
                CREATE TABLE message(id,session_id,data,time_updated,time_created);
                CREATE TABLE part(message_id,session_id,data,time_created,time_updated);
            ''')
            con.execute('INSERT INTO session VALUES (?,?,?,?,null,null)', (sid, str(self.root), '报表', now))
            con.execute('INSERT INTO message VALUES (?,?,?,?,?)',
                        ('m', sid, json.dumps(dict(role='assistant', finish='stop')), now, now))
            con.execute('INSERT INTO part VALUES (?,?,?,?,?)',
                        ('m', sid, json.dumps(dict(type='text', text='报表已生成')), now, now))
            state = dict(status='completed', input={'description': '读取本地表格', 'command': 'not for display'})
            con.execute('INSERT INTO part VALUES (?,?,?,?,?)',
                        ('m', sid, json.dumps(dict(type='tool', tool='read', state=state)), now, now))
        key = 'XIAOBAN_OPENCODE_DB'
        if key in os.environ:
            self.addCleanup(os.environ.__setitem__, key, os.environ[key])
        else:
            self.addCleanup(os.environ.pop, key)
        os.environ[key] = str(db)
        before = db.read_bytes()
        result = harness.read(provider='opencode', session_id=sid)
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['sessions'][0]['latest_output'], '报表已生成')
        self.assertEqual(result['sessions'][0]['recent_tools'][0]['description'], '读取本地表格')
        self.assertNotIn('not for display', str(result))
        with harness._source('opencode') as connection, self.assertRaises(sqlite3.OperationalError):
            connection.execute('DELETE FROM session')
        self.assertEqual(db.read_bytes(), before)

    def test_only_owned_bot_receipts(self):
        (self.root/'data').mkdir()
        with contextlib.closing(sqlite3.connect(self.root/'data'/'pa.db')) as con, con:
            con.execute('CREATE TABLE jobs(id,kind,sid,title,updated,state,body,result)')
            for provider in ('openmausbot', 'other'):
                con.execute("INSERT INTO jobs VALUES (?,'harness',?,'周报',?,'done',?,?)",
                            (provider, provider, time.time(), json.dumps({'provider': provider}), '整理完毕'))
        spool = self.root/'data'/'runs'/'openmausbot'
        spool.mkdir(parents=True)
        receipt = dict(session_id='openmausbot', provider='openmausbot', cwd=str(self.root), status='partial')
        (spool/'receipt.json').write_text(json.dumps(receipt))
        records = harness.read(provider='openmausbot', session_id='openmausbot')
        self.assertEqual(records['sessions'][0]['status'], 'partial')
        self.assertEqual(records['sessions'][0]['cwd'], str(self.root))
        self.assertEqual(records['errors'], [])
        self.assertEqual(records['sessions'][0]['latest_output'], '整理完毕')
        self.assertFalse(harness.read(provider='openmausbot', session_id='other')['sessions'])


if __name__ == '__main__':
    unittest.main()

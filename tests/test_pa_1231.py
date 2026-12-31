"""End-to-end local PA state transitions, isolated DB, loopback-only Feishu inputs.

No production outbox, owner account, harness, model, or approval is used.
"""
import asyncio
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import agenda
import channels
import coordination
import intake
import kit
import ledger
from assistant import PA
from ledger import Ledger, ident


class PARegression(unittest.IsolatedAsyncioTestCase):
    def bind(self, module, key, value):
        self.addCleanup(setattr, module, key, getattr(module, key))
        setattr(module, key, value)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / 'work'
        self.work.mkdir()
        self.bind(agenda, 'DB', self.root / 'test.db')
        self.bind(intake, 'ROOT', self.root)
        self.bind(ledger, 'ROOT', self.root)
        self.bind(kit, 'WORK', self.work)
        self.bind(channels, 'WORK', self.work)
        self.d = Ledger(agenda.DB)
        self.addCleanup(self.d.db.close)
        self.d.set('weixin', 'ready')
        self.pa = PA(self.d)
        self.assertFalse(self.pa.is_live)
        # A regression must fail locally, never turn a test file into a live
        # model request. None of these paths are supposed to need a model.
        async def unexpected_model(*args, **kwargs):
            self.fail('unexpected model request')
        self.pa.respond = unexpected_model

    def tearDown(self):
        self.assertIsNone(self.d.row("select 1 from audit where kind='failure'"))

    def incoming(self, text, platform='feishu'):
        mid = ident()
        self.assertTrue(self.d.ingest(platform, mid, text, time.time(), live=True))
        return self.d.row('select * from messages where mid=?', mid)

    def outbox(self):
        return self.d.rows("select * from messages where role='assistant' order by rowid")

    async def complete_file(self, name, data, platform):
        d = self.d
        source = self.incoming('帮我整理项目进展', platform)
        job = d.create('harness', platform, source['id'], '项目周报',
                       dict(provider='codex', files=[name]), state='running')
        row = d.job(job)
        (self.work / name).write_bytes(data)
        await self.pa.complete(row, dict(provider='codex', status='done', session_id=ident(),
                                        cwd=str(self.work), created=row['created'],
                                        text='已核对两个项目，本周发布了新版本。'))
        self.assertEqual(d.job(job)['state'], 'delivering')
        return job

    async def test_artifact_error_keeps_summary(self):
        job = await self.complete_file('周报.xlsx', b'invalid zip', 'feishu')
        summary, alert = self.outbox()
        self.assertEqual((summary['platform'], alert['platform']), ('feishu', 'weixin'))
        self.assertIn('本周发布了新版本', summary['text'])
        self.assertIn('周报.xlsx', summary['text'])
        self.assertIn('未附带', summary['text'])
        self.assertTrue(all(not m['file'] for m in (summary, alert)))
        self.assertTrue(json.loads(self.d.job(job)['body'])['attachment_errors'])
        self.assertIsNone(self.d.ready(alert['id']))
        self.d.receipt(self.d.ready(summary['id']), ident())
        self.assertEqual(self.d.job(job)['state'], 'partial')
        self.assertIsNotNone(self.d.ready(alert['id']))

    async def test_weixin_routes_md_to_feishu_with_short_alert(self):
        data = '# 汇总\n\n本月交付成果。'.encode()
        job = await self.complete_file('周报.md', data, 'weixin')
        summary, attachment, alert = self.outbox()
        self.assertEqual([m['platform'] for m in (summary, attachment, alert)],
                         ['feishu', 'feishu', 'weixin'])
        self.assertEqual(Path(attachment['file']).read_bytes(), data)
        self.assertEqual(attachment['sha'], hashlib.sha256(data).hexdigest())
        self.assertFalse(alert['file'])
        self.assertIn('本周发布了新版本', alert['text'])
        self.assertIn('飞书', alert['text'])
        self.assertLessEqual(len(alert['text']), 380)
        self.assertNotIn(str(self.work), alert['text'])
        self.assertIsNone(self.d.ready(attachment['id']))
        for msg in (summary, attachment):
            self.assertIsNone(self.d.ready(alert['id']))
            self.d.receipt(self.d.ready(msg['id']), ident())
        self.assertEqual(self.d.job(job)['state'], 'delivered')
        self.assertIsNotNone(self.d.ready(alert['id']))

    async def test_feishu_merge_forward_and_debounce_batching(self):
        # Serve a nested event locally. Downloading against the *inner* message
        # would fail here exactly as on Feishu. Unrelated items must stay out.
        pin = dict(user='test_user', dm='test_dm')
        mid = 'om_' + ident()
        child = 'om_' + ident()
        other = 'om_' + ident()
        items = [
            dict(message_id=mid, chat_id=pin['dm'], msg_type='merge_forward',
                 sender=dict(sender_type='user', id=pin['user'])),
            dict(message_id=child, upper_message_id=mid, msg_type='merge_forward'),
            dict(message_id='om_' + ident(), upper_message_id=child, msg_type='text',
                 body=dict(content=json.dumps(dict(text='只是一段引用')))),
            dict(message_id='om_' + ident(), upper_message_id=child, msg_type='file',
                 body=dict(content=json.dumps(dict(file_name='样例.csv', file_key='file_1')))),
            dict(message_id='om_' + ident(), upper_message_id=other, msg_type='text',
                 body=dict(content=json.dumps(dict(text='无关内容')))),
        ]
        base = '/im/v1/messages/'
        paths = {
            base + mid: json.dumps(dict(code=0, data=dict(items=items))).encode(),
            base + mid + '/resources/file_1': b'key,value\na,1\n',
            base + other + '/resources/file_2': b'key,value\nb,2\n',
        }
        reads = []

        class Source(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                route = urlsplit(self.path).path
                reads.append(route)
                if route not in paths:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header('Content-Length', str(len(paths[route])))
                self.end_headers()
                self.wfile.write(paths[route])

        server = ThreadingHTTPServer(('127.0.0.1', 0), Source)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.bind(channels, 'FS', 'http://127.0.0.1:' + str(server.server_port))
        self.bind(channels, 'DM', pin['dm'])
        self.bind(channels, '_pin', lambda: (pin, None))
        self.bind(channels, '_token', (time.monotonic() + 60, (pin, None), {}))
        stamp = int(time.time())
        receive = channels._receive_fs
        forward = (self.pa.receive, mid, 'merge_forward', '{}', stamp)
        file = (self.pa.receive, other, 'file', json.dumps(dict(file_name='补充.csv', file_key='file_2')), stamp)
        await asyncio.gather(receive(*forward), receive(*forward), receive(*file))
        self.assertCountEqual(reads, paths.keys())
        async with asyncio.timeout(8):
            while self.pa.live:
                await asyncio.gather(*tuple(self.pa.live))
        rows = self.d.rows("select * from messages where role='user' order by rowid")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(m['status']=='processed' for m in rows))
        self.assertEqual(self.d.row('select count(distinct leader) n from batches')['n'], 1)
        self.assertEqual(self.d.row("select count(*) n from audit where kind='turn'")['n'], 1)
        self.assertEqual(len(self.outbox()), 1)
        self.assertFalse(self.d.row('select 1 from jobs'))
        merged = next(m['text'] for m in rows if m['mid'] == mid)
        self.assertTrue(merged.startswith('[合并转发记录]'))
        self.assertIn('只是一段引用', merged)
        self.assertNotIn('无关内容', merged)
        parts = [m['text'] for m in rows]
        row = dict(text='\n'.join(parts), _parts=parts)
        self.assertIsNone(coordination.handoff(row))
        sources = coordination.doc_paths(row)
        self.assertCountEqual([Path(p).name for p in sources], ['样例.csv', '补充.csv'])
        parts.append('把这两张表合并成一份')
        plan = coordination.handoff(row, sources)
        self.assertIn(parts[-1], plan['instruction'])
        self.assertNotIn('只是一段引用', plan['instruction'])
        self.assertTrue(all(p in plan['instruction'] for p in sources))

    async def test_same_output_different_wording_not_redispatched(self):
        source = self.incoming('另存一个汇总文件')
        job=dict(provider='auto',title='处理文件',instruction='新建汇总',files=['汇总.xlsx'])
        self.d.create('harness','feishu',source['id'],job['title'],job,state='running')
        action=dict(job,instruction='制作汇总')
        await self.pa.effect('harness_new_task',action,source)
        self.assertEqual(self.d.row("select count(*) n from jobs")['n'],1)
        self.assertFalse(self.pa.live)

    async def test_unconfigured_weixin_is_not_an_outage(self):
        self.d.set('weixin','未配置')
        self.d.set('disconnect/weixin',time.time()-600)
        self.d.set('error/channel/weixin',dict(error='旧断连'))
        await self.pa.health('weixin','未配置')
        await self.pa.watchdog()
        self.assertFalse(self.d.get('disconnect/weixin'))
        self.assertFalse(self.d.get('error/channel/weixin'))
        self.d.report('missing-wx','待确认',urgent=True)
        self.assertEqual([row['platform'] for row in self.outbox()],['feishu'])

    async def test_approval_ttl_expiry(self):
        # Exercise the real file risk check with an expendable file in temp.
        target = self.work / '初稿.md'
        target.write_text('初稿', encoding='utf-8')
        await self.pa.effect('local_file', dict(action='replace', path=str(target), content='新版'),
                             self.incoming('替换草稿'))
        job, = self.pa.pending()
        card, notice = self.outbox()
        self.assertEqual([card['platform'],notice['platform']],['feishu','weixin'])
        self.assertIn('批准 ',card['text'])
        self.assertNotIn('批准 ',notice['text'])
        self.assertIn(job['id'],notice['text'])
        self.assertEqual(job['state'], 'waiting_approval')
        hours = max(1, float(coordination.config().get('approval_hours', 6)))
        self.d.sql('update jobs set created=created-? where id=?', hours * 3600 - 60, job['id'])
        coordination.expire(self.d)
        self.assertEqual(self.d.job(job['id'])['state'], 'waiting_approval')
        self.d.sql('update jobs set created=created-120 where id=?', job['id'])
        for reply in ('批准', '批准 ' + job['id']):
            await self.pa.answer(self.incoming(reply, 'weixin')['id'])
            self.assertEqual(self.d.job(job['id'])['state'], 'expired')
            self.assertEqual(target.read_text(encoding='utf-8'), '初稿')
            self.assertFalse(self.pa.pending())
        self.assertEqual(self.d.row('select status from messages where id=?', card['id'])['status'], 'cancelled')
        self.assertEqual(self.d.row('select status from messages where id=?', notice['id'])['status'], 'cancelled')
        self.assertIn('失效', self.outbox()[-1]['text'])

    async def test_vote_cannot_cross_topic_or_channel_without_id(self):
        target = self.work / '版本.md'
        target.write_text('初稿',encoding='utf-8')
        await self.pa.effect('local_file',dict(action='delete',path=str(target)),self.incoming('删除本地草稿'))
        card, notice = self.outbox()
        for r in (card,notice):
            self.d.receipt(r,ident())
        self.assertFalse(self.pa.direct_vote(dict(id=ident(),platform='weixin')))
        self.assertTrue(self.pa.direct_vote(dict(id=ident(),platform='feishu')))
        self.incoming('下周的安排呢','weixin')
        await self.pa.answer(self.incoming('批准')['id'])
        self.assertTrue(target.exists())
        self.assertEqual(len(self.pa.pending()),1)
        self.assertIn('编号',self.outbox()[-1]['text'])



if __name__ == '__main__':
    unittest.main()

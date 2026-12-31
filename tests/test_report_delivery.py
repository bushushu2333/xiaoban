"""Private temporary outboxes only. No transport or outgoing delivery."""
import asyncio,sys,tempfile,time,unittest,types,hashlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import agenda,brief,channels,routines
from ledger import Ledger,now,ident

class Reports(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.previous=agenda.DB
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name).resolve()/'test.db'
        self.d=Ledger(self.path)
        self.d.set('weixin','ready')
        self.pa=types.SimpleNamespace(d=self.d,pending=lambda:[])
    def tearDown(self):
        self.d.db.close()
        self.tmp.cleanup()
        agenda.DB=self.previous
    def file(self):
        p=self.path.parent/'说明.md'
        p.write_text('# 工作说明\n\n正文',encoding='utf-8')
        return (str(p),hashlib.sha256(p.read_bytes()).hexdigest(),'ok')
    def test_weixin_routes_md_to_feishu_with_short_alert(self):
        d=self.d
        j=d.create('harness','weixin','ref','测试',{'outcome':'partial'},state='delivering')
        key=d.report('test','主人，测试 · 阶段结论\n**主结果** 已核实。\n| A | B |\n|---|---|\n| 1 | 2 |',origin='weixin',
                     title='测试',files=[self.file()],ticket=j,ver=1)
        summary,file,mirror=d.rows('select * from messages order by rowid')
        self.assertEqual((summary['platform'],file['platform'],mirror['platform']),('feishu','feishu','weixin'))
        self.assertEqual(summary['id'],key)
        self.assertIsNone(d.ready(file['id']))
        self.assertIsNone(d.ready(mirror['id']))
        d.receipt(summary,ident())
        self.assertIsNone(d.ready(mirror['id']))
        self.assertTrue(d.ready(file['id']))
        d.db.close();self.d=d=Ledger(self.path)
        d.receipt(file,ident())
        self.assertEqual(d.job(j)['state'],'partial')
        self.assertTrue(d.ready(mirror['id']))
        self.assertGreaterEqual(len(mirror['text'].splitlines()),3)
        self.assertLessEqual(len(mirror['text']),380)
        self.assertNotRegex(mirror['text'],r'[*#|]')
        d.failure(mirror,True)
        self.assertEqual(d.job(j)['state'],'partial')
        self.assertEqual(d.row("select count(*) n from messages where file is not null")['n'],1)
        self.assertEqual(d.row("select count(*) n from messages where text like '%完整内容已发飞书%' and platform='feishu'")['n'],0)
    def test_no_false_success_on_cancel(self):
        d=self.d
        i=d.create('harness','weixin','r','资料',{},state='delivering')
        d.report('cancel','一份文件',origin='weixin',files=[self.file()],ticket=i,ver=1)
        d.supersede(i)
        self.assertEqual(d.row("select count(*) n from messages where status!='cancelled'")['n'],0)
    def test_channel_fallback(self):
        d=self.d
        d.set('weixin',channels.REFRESH)
        d.report('stale','重要截止',urgent=True)
        d.report('stale','重要截止',urgent=True)
        rows=d.rows('select * from messages')
        self.assertEqual(len(rows),1)
        self.assertTrue(rows[0]['text'].endswith(brief.REFRESH_NOTE))
        self.assertEqual(rows[0]['platform'],'feishu')
    def test_latest_per_session(self):
        t=time.time()
        for i,(sid,done) in enumerate([('a',0),('b',0),('a',0),('b',1),('c',0)]):
            self.d.sql("insert into events values(?,?,?,?,?,?)",str(i),t+i,'done',sid,'版本'+str(i),done)
        self.assertEqual([row['detail'] for row in routines.latest_events(self.d,t)],['版本4','版本2'])
    async def test_short_and_long(self):
        d=self.d
        d.report('quick','## 一句话 **完成**',origin='weixin')
        self.assertEqual(d.row('select text from messages')['text'],'一句话 完成')
        body='第1次。'*2300
        d.report('long',body,origin='weixin',title='摘要')
        files=d.rows("select * from messages where platform='feishu' order by rowid")
        self.assertEqual(''.join(r['text'] for r in files),body)
        wx=d.row("select * from messages where status='waiting'")
        for msg in files:
            self.assertIsNone(d.ready(wx['id']))
            self.assertIsNotNone(d.ready(msg['id']))
            d.receipt(msg,ident())
        self.assertIsNotNone(d.ready(wx['id']))
    async def test_morning_once_no_late_backfill(self):
        d=self.d
        stamp=now().replace(hour=9,minute=0)
        agenda.edit(dict(action='add',task='编写入门说明'))
        await routines.morning(self.pa,at=stamp.replace(hour=13))
        self.assertIsNone(d.row('select 1 from messages'))
        for _ in range(2):await routines.morning(self.pa,at=stamp)
        msgs=d.rows('select * from messages order by rowid')
        self.assertEqual(msgs[0]['platform'],'feishu')
        self.assertIn('编写入门说明',msgs[0]['text'])
        if len(msgs)==2:
            self.assertEqual((msgs[1]['platform'],msgs[1]['status']),('weixin','waiting'))
            self.assertLessEqual(len(msgs[1]['text']),200)
        self.assertLessEqual(len(msgs),2)
    def test_quiet_outage(self):
        timer=channels._Outage()
        self.assertFalse(timer.report('离线测试'))
        timer.since-=130
        self.assertFalse(timer.report('离线测试'))
        timer.since-=180
        with self.assertLogs(level='WARNING') as logs:
            self.assertTrue(timer.report('离线测试'))
            self.assertTrue(timer.report('离线测试'))
        self.assertEqual(len(logs.output),1)
        timer.reset()
        self.assertFalse(timer.report('离线测试'))

if __name__=='__main__':unittest.main()

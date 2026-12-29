import sys, unittest, time, tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import agenda,kit
from assistant import PA
from ledger import Ledger,ident,digest

class Inbox(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
    self.temp=tempfile.TemporaryDirectory()
    self.old=agenda.DB
    self.d=Ledger(Path(self.temp.name)/'test.db')
    self.pa=PA(self.d)
    mid=ident();t=time.time()
    self.assertTrue(self.d.ingest('feishu',mid,'记录项目甲和乙',t))
    self.assertTrue(self.d.ingest('feishu',mid,'记录项目甲和乙',t,live=True))
    self.assertFalse(self.d.ingest('feishu',mid,'记录项目甲和乙',t,live=True))
    self.r=self.d.row('select * from messages where mid=?',mid)
 def tearDown(self):
    self.d.db.close()
    self.temp.cleanup()
    agenda.DB=self.old
 async def test_multiwrite(self):
    for i in range(10):
        a=dict(action='add',task='项目'+str(i))
        for _ in range(2):await self.pa.mutate('reminders',dict(a),self.r,digest(a['task']))
    self.assertEqual(len(agenda.listing()),10)
    self.assertEqual(self.d.row('select count(*) n from actions')['n'],10)
    self.assertFalse(self.d.row("select 1 from jobs where kind='approval'"))
 async def test_batch_and_rollback(self):
    with self.assertRaises(ValueError):
        await self.pa.mutate('reminders',dict(action='add',tasks=['项目甲',' ']),self.r,'invalid')
    self.assertFalse(agenda.listing())
    self.assertFalse(self.d.row('select 1 from actions'))
    v=await self.pa.mutate('reminders',dict(action='add',tasks=['项目甲','项目乙']),self.r,'batch')
    self.assertTrue(all(x in v for x in ['项目甲','项目乙']))
    self.assertEqual(len(agenda.listing()),2)
    self.d.sql("update messages set status='processing'")
    await self.pa.boot()
    self.assertEqual(len(agenda.listing()),2)
    self.assertEqual(self.d.row("select text from messages where status='pending'")['text'],v)
 async def test_distinct_project_names(self):
    for t in ('修改 ABCD 论文','推进 BCD 论文','完成ABCD论文','完成ABCD论文答辩'):
        agenda.edit(dict(action='add',task=t))
    self.assertEqual(len(agenda.listing()),3)
    self.assertEqual(agenda.preserve_codes('完成 ABCD 论文','这个 BCD 论文很急'),'完成 BCD 论文')
 async def test_final_receipt(self):
    import datetime
    first=(datetime.date.today()+datetime.timedelta(days=2)).isoformat()+' 10:00'
    second=(datetime.date.today()+datetime.timedelta(days=3)).isoformat()+' 15:00'
    saved=agenda.edit(dict(action='add',task='取件',at=first))
    updated=agenda.edit(dict(action='reschedule',id=saved['id'],at=second))
    receipt=agenda.receipt([('add',saved),('reschedule',updated)])
    self.assertEqual(receipt,'已记下 · 取件 · '+second)
 async def test_two_approvals(self):
    from unittest.mock import patch
    fake_owner = dict(appId='cli_demoapp123456', openId='ou_owner000000000001')
    fake_pin = (dict(app='cli_demoapp123456', dm='oc_dm000000000001', user='ou_owner000000000001', bot='ou_bot00000000000001', name='小伴'), 'secret')
    targets = [
        dict(recipient='oc_group00000000001', name='示例群一', kind='chat'),
        dict(recipient='oc_group00000000002', name='示例群二', kind='chat'),
    ]
    with (
        patch('feishu_directory.identity', return_value=fake_owner),
        patch('feishu_directory.lookup', side_effect=lambda t, **kw: next(x for x in targets if x['recipient'] == t)),
        patch('external_delivery._pin', return_value=fake_pin),
        patch('external_delivery.self_chat_id', return_value='oc_self00000000001'),
    ):
        for item in targets:
            target=item['recipient']
            a=dict(recipient=target,text='只预览，不执行')
            await self.pa.mutate('external_send',a,self.r,digest(target))
    self.assertEqual(len(self.pa.pending()),2)
    self.assertEqual(self.d.row("select count(*) n from messages where status='pending'")['n'],2)
 async def test_http_script_guard(self):
    with self.assertRaises(ValueError):
        kit.call('local_read',dict(code='import requests;requests.post("https://example.com")'))
if __name__=='__main__':unittest.main()

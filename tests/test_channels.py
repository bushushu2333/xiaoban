"""No login, long-poll, sends or real inbox writes. --live reads private endpoints, prints counts only."""
import asyncio, json, os, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import channels as c


class Channels(unittest.TestCase):
    def test_scope(self):
        owner={'user':'owner','app':'cli_demoapp123456','dm':'oc_dm000000000001'}
        event=SimpleNamespace(message=SimpleNamespace(chat_type='p2p',chat_id=owner['dm'],message_id='m1',
                             message_type='text',content='{}',create_time=2000),
                             sender=SimpleNamespace(sender_id=SimpleNamespace(open_id='owner'),sender_type='user'))
        data=SimpleNamespace(header=SimpleNamespace(app_id=owner['app']),event=event)
        self.assertEqual(c._event(data,owner,1),('m1','text','{}',2.0))
        self.assertIsNone(c._event(data,owner,3))
        for obj, attr, other in ((event.message,'chat_type','group'),(event.message,'chat_id','other'),
                                 (event.sender.sender_id,'open_id','other'),(event.sender,'sender_type','bot'),
                                 (data.header,'app_id','other')):
            original=getattr(obj,attr)
            setattr(obj,attr,other)
            self.assertIsNone(c._event(data,owner,1))
            setattr(obj,attr,original)

    def test_weixin_owner(self):
        m={'from_user_id':'owner','to_user_id':'bot','message_type':1}
        self.assertTrue(c._wx_owner(m,'bot','owner'))
        for k,v in [('room_id','group'),('chat_room_id','group'),('from_user_id','other'),
                    ('to_user_id','other'),('message_type',2)]:
            self.assertFalse(c._wx_owner({**m,k:v},'bot','owner'))
        self.assertTrue(c._stale({'ret':-2,'errmsg':'prepare failed'}))
        self.assertFalse(c._stale({'ret':-2,'errmsg':'rate limited'}))

    def test_stale_to_ready(self):
        with tempfile.TemporaryDirectory() as d:
            stale,c.STALE=c.STALE,Path(d)/'stale'
            try:
                token=Path(d)/'peer'
                c._atomic(token,b'{"user":"a"}')
                c._atomic(c.STALE,str(time.time()+1).encode())
                self.assertIsNone(c._peer(token,'user'))
                c._atomic(token,b'{"user":"b"}')
                c.STALE.unlink()
                self.assertEqual(c._peer(token,'user'),'b')
                if os.name!='nt':
                    self.assertEqual(token.stat().st_mode&0o777,0o600)
            finally:
                c.STALE=stale

    def test_inbox_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            work,c.WORK=c.WORK,Path(d).resolve()
            try:
                c._save('../other','../../.env',b'test')
                path=next(p for p in c.WORK.rglob('*') if p.is_file())
                self.assertTrue(path.is_relative_to(c.WORK/'inbox'))
                self.assertNotIn('..',path.parts)
                self.assertFalse(path.name.startswith('.'))
                if os.name!='nt':
                    self.assertEqual(path.stat().st_mode&0o777,0o600)
            finally:
                c.WORK=work

    def test_text(self):
        value='示例项目名'
        self.assertEqual(c._feishu_text('a','text',json.dumps({'text':value})),value)
        self.assertEqual(c._wx_text('x',[{'type':1,'text_item':{'text':value}}]),value)
        self.assertNotIn('abcde',c._feishu_text('a','text',json.dumps({'text':'api_key=abcde'})))


async def live():
    from urllib.parse import urlsplit,parse_qs
    import lark_oapi as lark
    from lark_oapi.ws import client as ws
    assert ws.loop is asyncio.get_running_loop()
    pin,secret=c._pin()
    info=c._endpoint(pin['app'],secret)
    assert all(k in parse_qs(urlsplit(info['URL']).query) for k in ('device_id','service_id'))
    owner=[]
    def handler(data):
        m=c._event(data,pin,0)
        if m:owner.append(m[0])
    d=lark.EventDispatcherHandler.builder('','').register_p2_im_message_receive_v1(handler).build()
    rows=list(c._rows(50))
    for m,role,ts in rows:
        if role!='user' or m.get('deleted'):continue
        # Replay actual owner DM metadata through the SDK parser without emitting content.
        ev=dict(schema='2.0',header=dict(app_id=pin['app'],event_type='im.message.receive_v1'),
                event=dict(message=dict(chat_type='p2p',chat_id=m['chat_id'],message_id=m['message_id'],
                      message_type=m['msg_type'],content=m['body']['content'],create_time=m['create_time']),
                      sender=dict(sender_type=m['sender']['sender_type'],sender_id=dict(open_id=m['sender']['id']))))
        d._do_without_validation(json.dumps(ev).encode())
    assert owner and len(owner)==sum(role=='user' and not m.get('deleted') for m,role,_ in rows)
    print('Feishu WS endpoint verified, no subscription. DM read',len(rows),'owner messages SDK replay',len(owner))
    _,uid,token,_,_=c._wx()
    cfg=c._http('POST',c.WX+'/ilink/bot/getconfig',**c._wx_request(token,{'ilink_user_id':uid}))
    print('Weixin iLink read-only authentication',cfg.get('ret')==0 and bool(cfg.get('typing_ticket')))
    print(c.probe())


if __name__=='__main__':
    if '--live' in sys.argv:
        asyncio.run(live())
    else:
        unittest.main()

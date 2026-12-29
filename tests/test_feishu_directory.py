"""Unit invariants plus --live read-only verification. Never call the message sender."""
from pathlib import Path
import sys,time,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import feishu_directory as f


class Directory(unittest.TestCase):
    def test_input(self):
        for param in ('', '   ','a'*51,'x\n--dry-run',None):
            with self.assertRaises(ValueError):
                f.search(param)
        for args in (('产品部','user',True),('产品部','chat',0),('产品部','user',100),('产品部','bot',2)):
            with self.assertRaises(ValueError):
                f.search(*args)
        for param in (None,'oc_','../','om_'+'a'*32):
            with self.assertRaises(ValueError):
                f.lookup(param)

    def test_privacy(self):
        hit=dict(name='活动讨论',chat_mode='DEFAULT',chat_status='normal',chat_id='oc_'+'1'*32,
                 description='ignored',tenant_key='ignored',owner_id='ignored')
        self.assertEqual(set(f._item('chat',hit)),{'recipient','name','kind'})
        self.assertIsNone(f._item('chat',dict(hit,chat_status='dissolved')))
        self.assertIsNone(f._item('chat',dict(hit,chat_mode='p2p')))
        user=dict(open_id='ou_'+'1'*32,localized_name='姓名',email='ignored',signature='ignored',
                  mobile='ignored',department='团队',is_cross_tenant=True)
        self.assertEqual(set(f._item('user',user)),{'recipient','name','kind','department','external'})
        self.assertIsNone(f._item('user',dict(user,open_id=hit['chat_id'])))


def live():
    owner=f.identity()
    assert owner['openId'].startswith('ou_')
    chat_id=f.self_chat_id()
    assert f.lookup(chat_id,expected_identity=owner)['recipient']==chat_id
    try:
        f.lookup(chat_id,expected_identity=dict(owner,appId='mismatch'))
    except PermissionError:
        pass
    else:
        raise AssertionError('Unexpected identity accepted')
    print('Read-only recipient checks passed.')


if __name__=='__main__':
    if sys.argv[1:]==['--live']:live()
    else:unittest.main()

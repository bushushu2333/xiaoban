"""--live reads the pinned private IM history into a disposable DB. No bot replies or reactions."""
import asyncio, os, sys, tempfile, time, unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import channels as c
from ledger import Ledger
import agenda


class Backfill(unittest.IsolatedAsyncioTestCase):
    async def test_reject_unverified_reactions(self):
        for invalid in ('', 'other', 'om_abcd/../../reactions', None):
            self.assertIsNone(await c.typing(invalid))
        self.assertFalse(await c.untype('om_unknown','unknown-reaction'))
        self.assertFalse(await c.untype('om_unknown',None))

    async def test_empty_range(self):
        before = agenda.DB
        try:
            with tempfile.TemporaryDirectory() as folder:
                d=Ledger(Path(folder)/'trial.db')
                d.set(c._FS_CURSOR,1000)
                self.assertEqual(await c._catch_up(None,1200,d,through=1200),0)
                self.assertEqual(d.get(c._FS_CURSOR),1000)
                d.db.close()
        finally:
            agenda.DB=before


async def live():
    # Exercise pagination in a real inbox and wait for the real handler's DB receipt.
    start=float((c.D/'active-since').read_text())
    upper=int(time.time())
    all_rows=await asyncio.to_thread(lambda:list(c._rows(None,start,until=upper)))
    expected=[(m['message_id'],ts) for m,r,ts in all_rows if r=='user' and not m.get('deleted')]
    assert expected and expected==sorted(expected,key=lambda x:x[1])
    scopes=c._fs('GET','/application/v6/scopes',headers=c.feishu_headers())['data']['scopes']
    names={x['scope_name'] for x in scopes if x.get('scope_type')=='tenant' and x.get('grant_status')==1}
    assert {'im:message.reactions:write_only','im:message.reactions:read'}<=names
    mid=expected[-1][0]
    assert c._owner_message(mid)
    assert not c._owner_message(next(m['message_id'] for m,r,_ in all_rows if r=='assistant'))
    print('Pin, sender and reaction permissions checked via GET only',flush=True)
    original,work=agenda.DB,c.WORK
    try:
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder).resolve()
            c.WORK=folder
            path=folder/'trial.db'
            db=Ledger(path)
            handled=[]
            async def receive(platform,mid,text,ts):
                assert platform=='feishu'
                if db.ingest(platform,mid,text,ts,live=True):
                    handled.append((mid,ts))

            async def interrupt(*a):
                raise InterruptedError('deliberately interrupt isolated DB delivery')

            try:
                await c._catch_up(interrupt,start,db,through=upper)
            except InterruptedError:
                pass
            else:
                raise AssertionError('expected callback interruption')
            assert (db.get(c._FS_CURSOR) or start)<=expected[0][1]
            # Replay an actual outage, using the original production activation floor.
            begin=datetime(2026,12,29,11,22,tzinfo=ZoneInfo('Asia/Shanghai'))
            finish=int((begin+timedelta(minutes=42)).timestamp())
            before=int(begin.timestamp())
            assert start<before<finish<=upper
            db.db.close()
            db=Ledger(path)
            await c._catch_up(receive,start,db,through=before,page_size=5)
            assert handled==[(m,t) for m,t in expected if t<before]
            assert db.get(c._FS_CURSOR)==before
            db.db.close()
            db=Ledger(path)
            assert db.get(c._FS_CURSOR)==before
            missing=[(m,t) for m,t in expected if before<=t<finish]
            assert missing
            n=await c._catch_up(receive,start,db,through=finish)
            assert n==len(missing) and handled[-n:]==missing
            assert db.get(c._FS_CURSOR)==finish
            assert await c._catch_up(receive,start,db,through=finish)==0
            await c._catch_up(receive,start,db,through=upper)
            assert handled==expected
            print('Missing owner messages recovered',n,'at',
                  [datetime.fromtimestamp(t,begin.tzinfo).strftime('%H:%M:%S') for _,t in missing])
            print('Full history rows',len(all_rows),'owner messages',len(expected),
                  'DB verified, restart recovered, duplicate deliveries',len(handled)-len(set(handled)))
            db.db.close()
    finally:
        c.WORK=work
        agenda.DB=original


if __name__=='__main__':
    if sys.argv[1:]==['--live']:
        os.umask(0o077)
        asyncio.run(live())
    else:
        unittest.main()

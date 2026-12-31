"""Offline safety invariant checks for Ailebot XiaoBan (approvals, supersede, dedupe, reminders, reconcile)."""
import asyncio
import pathlib
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'app'))
from ledger import *
from assistant import PA
import agenda
import kit
import routines


async def test():
    (ROOT / 'work').mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as folder, tempfile.TemporaryDirectory(dir=ROOT / 'work') as work:
        db = Path(folder) / 'db'
        d = Ledger(db)
        p = PA(d)
        path = Path(work) / '草稿.md'
        path.write_text('第一版', encoding='utf-8')
        ssh_cfg = Path(folder) / 'ssh_config'
        ssh_cfg.write_text('Host demo-prod\n  HostName 198.51.100.10\n', encoding='utf-8')

        def turn(text, plat='feishu'):
            mid = ident()
            d.ingest(plat, mid, text, time.time(), live=True)
            return d.row('select * from messages where mid=?', mid)

        fake_owner = dict(appId='cli_demoapp123456', openId='ou_owner000000000001')
        fake_pin = (dict(app='cli_demoapp123456', dm='oc_dm000000000001', user='ou_owner000000000001', bot='ou_bot00000000000001', name='小伴'), 'secret')
        fake_target = dict(recipient='ou_colleague000001', name='测试同事', kind='user', department='研发', external=False)

        with (
            patch('feishu_directory.identity', return_value=fake_owner),
            patch('feishu_directory.lookup', return_value=fake_target),
            patch('external_delivery._pin', return_value=fake_pin),
            patch('external_delivery.self_chat_id', return_value='oc_self00000000001'),
            patch('ssh_read.hosts', return_value=['demo-prod']),
            patch('pathlib.Path.read_bytes', side_effect=lambda self=None: ssh_cfg.read_bytes() if str(self).endswith('.ssh/config') else Path.read_bytes(self)),
        ):
            # Test local_file delete approval + reject + external_send approval + reject
            for name, args in [
                ('external_send', dict(recipient=fake_target['recipient'], text='测试，不应发送', path=str(path))),
                ('local_file', dict(action='delete', path=str(path))),
            ]:
                r = turn('测试')
                await p.effect(name, args, r)
                pending = p.pending()
                assert len(pending) == 1 and pending[0]['state'] == 'waiting_approval'
                j = pending[0]['id']
                assert d.row('select count(*) n from messages where text like ?', '%批准 ' + j + '%')['n'] == 1
                assert path.read_text(encoding='utf-8') == '第一版'
                await p.answer(turn('拒绝 ' + j, 'weixin')['id'])
                assert d.job(j)['state'] == 'rejected' and path.exists()

        r = turn('换成第二版')
        await p.effect('local_file', dict(action='replace', path=str(path), content='第二版'), r)
        i = p.pending()[0]['id']
        d.sql('update jobs set created=created-7200 where id=?', i)
        d.db.close()
        d = Ledger(db)
        p = PA(d)
        await p.answer(turn('批准 ' + i, 'weixin')['id'])
        assert path.read_text(encoding='utf-8') == '第二版'
        assert d.job(i)['state'] == 'done'
        print('审批阻断、重启及跨端延时批准验证通过')

        i = d.create('harness', 'feishu', r['id'], '隔离任务', {'provider': 'codex'}, state='running')
        j = d.job(i)
        d.supersede(i)
        await p.complete(j, dict(status='done', text='已完成'))
        assert not d.row('select 1 from messages where ticket=?', i)
        print('版本切换拦截旧交付验证通过')

        d.set('weixin', 'ready')
        for k in range(3):
            routines.register(
                p,
                dict(
                    id=str(k),
                    ts=time.time(),
                    provider='codex',
                    session_id='abc',
                    kind='approval',
                    title='示例任务',
                    text='等待转换授权',
                    urgent=True,
                ),
            )
        alerts = d.rows("select platform,count(*) n from messages where role='assistant' and text like '%等待转换授权%' group by platform")
        assert {r['platform']: r['n'] for r in alerts} == {'feishu': 1, 'weixin': 1}
        print('同一授权三条合一验证通过')

        a = agenda.edit(dict(action='add', task='示例待办事项', delay_minutes=1))
        d.sql('update tasks set due=? where id=?', int(time.time()) - 5, a['id'])
        await routines.reminders(p)
        assert d.row("select 1 from messages where text like '%示例待办事项%'")
        print('提醒准时入队验证通过')

        q = d.queue('check', '一次记录')
        assert d.queue('check', '重复') == q
        d.ready(q)
        d.sql("update messages set status='sending',last_try=? where id=?", time.time(), q)
        await d.reconcile()
        assert d.row('select status from messages where id=?', q)['status'] == 'pending'
        print('中断恢复本地状态和幂等号不变验证通过')
        d.db.close()


if __name__ == '__main__':
    asyncio.run(test())

"""Offline checks for kit safety, file boundaries, shell sandbox, and local Markdown board."""
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import kit
import readonly
import ssh_read
import task_board

MINIMAL_BUILD_PY = """import json, pathlib, re
root = pathlib.Path('.')
rows = []
for p in sorted((root / 'tasks-data').glob('*.md')):
    head = p.read_text(encoding='utf-8').split('\\n---\\n', 1)[0]
    fm = {k: v.strip().strip('\"\\'') for k, v in re.findall(r'^([a-z_]+):[ \\t]*(.*)$', head, re.M)}
    if fm.get('status') != 'done':
        rows.append({'id': fm['id'], 'brief': fm.get('brief', ''), 'subtasks': []})
tpl = (root / 'template.html').read_text(encoding='utf-8')
html = tpl.replace('__DATA__', json.dumps(rows, ensure_ascii=False))
tmp = root / 'index.html.tmp'
tmp.write_text(html, encoding='utf-8')
tmp.replace(root / 'index.html')
"""


class Tools(unittest.TestCase):
    def setUp(self):
        readonly.WORK.mkdir(mode=0o700, parents=True, exist_ok=True)

    def test_approval(self):
        fake_owner = dict(appId='cli_demoapp123456', openId='ou_owner000000000001')
        fake_pin = (
            dict(app='cli_demoapp123456', dm='oc_dm000000000001', user='ou_owner000000000001', bot='ou_bot00000000000001', name='小伴'),
            'secret',
        )
        fake_target = dict(recipient='ou_colleague000001', name='测试同事', kind='user', department='研发', external=False)
        with (
            patch('feishu_directory.identity', return_value=fake_owner),
            patch('feishu_directory.lookup', return_value=fake_target),
            patch('external_delivery._pin', return_value=fake_pin),
            patch('external_delivery.self_chat_id', return_value='oc_self00000000001'),
        ):
            a = dict(recipient=fake_target['recipient'], text='预览')
            self.assertTrue(kit.risk('external_send', a))
            self.assertIn('_version', a)
            with self.assertRaises(PermissionError):
                kit.call('external_send', a)
        for cmd in [
            'systemctl restart nginx',
            'cat /etc/shadow',
            'rm -rf /',
            'tail /var/log/a.log > /tmp/foo',
            'ls / && hostname && chmod 644 /dev/null',
            'docker logs foo | curl abc',
            'ls /etc | python3',
            'df -h && cat /proc/self/environ',
            'du -sh /tmp; echo xx',
            'echo hello',
            'df -h $(whoami)',
        ]:
            with self.assertRaises(ValueError):
                ssh_read.compile_command(cmd)

    def test_files(self):
        with tempfile.TemporaryDirectory(dir=readonly.WORK) as d:
            p = Path(d) / 'test.md'

            def edit(action, **kw):
                return dict(path=str(p), action=action, **kw)

            for a in (edit('create', content='示例文档\n行一\n行二\n'), edit('patch', old='行一', content='第一行')):
                self.assertFalse(kit.risk('local_file', a))
                self.assertGreater(kit.call('local_file', a)['written'], 0)
            actual = kit.call('local_read', dict(path=str(p)))
            self.assertIn('示例文档', actual['text'])
            self.assertIn('第一行', actual['text'])
            for action in ('delete', 'replace', 'patch'):
                a = edit(action, content='新文', old=p.read_text())
                self.assertTrue(kit.risk('local_file', a))
                with self.assertRaises(PermissionError):
                    kit.call('local_file', a)
            a = edit('delete')
            self.assertTrue(kit.risk('local_file', a))
            p.write_text('已变更')
            with self.assertRaises(ValueError):
                kit.call('local_file', a, approved=True)
            a = edit('delete')
            self.assertTrue(kit.risk('local_file', a))
            kit.call('local_file', a, approved=True)
            self.assertFalse(p.exists())
            p.symlink_to(kit.WORK.parent / 'data' / 'pa.db')
            with self.assertRaises(ValueError):
                kit.call('local_file', edit('create', content='x'))

    def test_network_guards(self):
        for url in (
            'http://example.com',
            'https://localhost',
            'https://127.0.0.1',
            'https://example.com/webhook/x',
            'https://example.com/trigger',
            'https://abc@google.com',
        ):
            with self.assertRaises(ValueError):
                kit.call('web_read', dict(url=url), owner_text=url)
        for s in [
            'curl -d payload https://example.com',
            'curl -X POST https://example.com',
            'gh api /repos/a/b -X POST',
            'gh auth token',
            'gh pr merge 1',
        ]:
            with self.assertRaises(ValueError):
                kit.call('local_read', dict(command=s))

    def test_shell(self):
        with tempfile.TemporaryDirectory(dir=readonly.WORK) as directory:
            p = Path(directory) / 'repo'
            p.mkdir()
            git_bin = shutil.which('git') or '/usr/bin/git'
            subprocess.check_call([git_bin, 'init', '-q', str(p)])
            (p / 'new.md').write_text('hi')
            r = kit.call('local_read', dict(command='git status --short', cwd=str(p)))
            self.assertEqual(r['exit_code'], 0)
            self.assertIn('new.md', r['output'])
            r = kit.call('local_read', dict(code="import pathlib;print(pathlib.Path('new.md').read_text())", cwd=str(p)))
            self.assertEqual(r['output'].strip(), 'hi')
            if sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists():
                for cmd in (
                    'echo 1 > output',
                    'cat ~/.ssh/config >/dev/null',
                    'python3 -c "import socket; socket.create_connection((\'127.0.0.1\',9))"',
                    'echo test >> ../output',
                ):
                    r = kit.call('local_read', dict(command=cmd, cwd=str(p)))
                    self.assertNotEqual(r['exit_code'], 0)
                self.assertFalse((p / 'output').exists())

    def test_board(self):
        with tempfile.TemporaryDirectory(dir=readonly.WORK) as directory:
            root = Path(directory).resolve()
            (root / 'tasks-data').mkdir()
            (root / 'template.html').write_text('<script id="task-data" type="application/json">__DATA__</script>', encoding='utf-8')
            (root / 'index.html').write_text('<script id="task-data" type="application/json">[]</script>', encoding='utf-8')
            builder = root / 'build.py'
            builder.write_text(MINIMAL_BUILD_PY, encoding='utf-8')
            source = builder.read_bytes()
            key = 'local-' + secrets.token_hex(5)
            a = dict(
                action='create',
                id=key,
                task='隔离构建自检',
                status='progress',
                priority=1,
                brief='开始检查',
                blocker='（无硬卡点）',
                next='检查输出',
                event='在隔离目录创建',
            )
            today = kit.datetime.now(kit.SH).date().isoformat()
            res = task_board.write(a, today, root)
            self.assertEqual(res['active_roots'], 1)
            self.assertTrue(Path(res['index']).is_file())
            with self.assertRaises(ValueError):
                task_board.write(a, today, root)
            a.update(action='update', status='waiting-user', brief='等待确认', blocker='【等拍板】是否确认？', event='核验日志追加')
            original = Path(res['source']).read_bytes()
            if sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists():
                builder.write_bytes(b"open('outside.txt','w').write('should be denied')\n" + source)
                with self.assertRaisesRegex(ValueError, '已撤回'):
                    task_board.write(a, today, root)
                self.assertFalse((root / 'outside.txt').exists())
                self.assertEqual(Path(res['source']).read_bytes(), original)
            builder.write_bytes(source)
            task_board.write(a, today, root)
            (item,) = task_board.records(root)
            self.assertEqual(item['status'], a['status'])


if __name__ == '__main__':
    unittest.main(verbosity=2)

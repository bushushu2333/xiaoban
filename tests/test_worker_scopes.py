"""Regression checks for worker profiles, sandboxing, and response handling without model calls."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import workers as w

FAKE_PLAN = dict(provider_id='bigmodel-api', model='GLM-5.4', base_url='https://open.bigmodel.cn/api/anthropic', api_key='sk-test-fake-key-123456')


class WorkerScopes(unittest.TestCase):
    def setUp(self):
        w.WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
        w.RUNS.mkdir(mode=0o700, parents=True, exist_ok=True)

    def test_project_targets(self):
        for wd in (w.ROOT / 'app', w.ROOT / 'tests'):
            self.assertEqual(w._target('codex', '', wd, 'probe')[0], wd)
        for wd in (w.ROOT, w.ROOT / 'data', w.HOME / '.zcode/v2'):
            with self.assertRaises(ValueError):
                w._target('codex', '', wd, 'probe')

    def test_native_codex_scoped_mcp(self):
        with tempfile.TemporaryDirectory(dir=w.ROOT / 'tests') as wd:
            project = Path(wd)
            sub = project / '.codex'
            sub.mkdir()
            (sub / 'config.toml').write_text('[mcp_servers.untrusted]\ncommand = "unused"\n', encoding='utf-8')
            a, _, _, _ = w.cli.command('codex', '', project, '本地检查', 'native', wd)
            for arg in ('--no-subagents', '--disable', '--web-search', '--ignore-user-config', '--model'):
                self.assertNotIn(arg, a)
            self.assertIn('mcp_servers.untrusted.enabled=false', a)
            self.assertIn('apps._default.default_tools_approval_mode="writes"', a)
            self.assertIn('permissions.xiaoban=', w.cli._permissions())

    def test_claude_workspace(self):
        with patch.object(w.cli, 'get_plan', return_value=FAKE_PLAN):
            a, _, _, fds = w.cli.command('claude', '', w.WORK, '检查', 'bigmodel-api', None)
        try:
            denied = json.loads(a[a.index('--settings') + 1])['sandbox']['filesystem']['denyRead']
            self.assertNotIn('~/.zcode', denied)
            self.assertIn('~/.zcode/v2', denied)
            self.assertNotIn('--dangerously-skip-permissions', a)
        finally:
            for fd in fds:
                os.close(fd)

    def test_zcode_shell(self):
        from ssh_read import compile_command

        with self.assertRaises(ValueError):
            compile_command('systemctl restart nginx')
        if os.name == 'nt':
            self.skipTest('POSIX xb-bash wrapper is not used on Windows')
        if not w.cli.CONFIG.is_file():
            self.skipTest('ZCode provider_config.json not present on this host')
        with tempfile.TemporaryDirectory(dir=w.RUNS) as temp, tempfile.TemporaryDirectory(dir=w.WORK) as project:
            wd = Path(project)
            with patch.object(w.cli, 'get_plan', return_value=FAKE_PLAN):
                a, env, _, _ = w.cli.command('zcode', '', wd, '测试', 'bigmodel-api', temp)
            self.assertNotIn('Bash', a[a.index('--disallowed-tools') + 1].split(','))
            self.assertIn('guarded', a)

            def run(body):
                return subprocess.run([env['SHELL'], '-c', '-l', body], env=env, cwd=wd, capture_output=True, text=True, timeout=10)

            result = run(f'{sys.executable} -I -B -c "print(43*67)" > result.txt')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((wd / 'result.txt').read_text().strip(), '2881')
            if sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists():
                (wd / '.env.demo').write_text('isolated')
                self.assertNotEqual(run('cat .env.demo').returncode, 0)
                self.assertNotEqual(run('echo failed > "$TMPDIR/../sibling"').returncode, 0)
                self.assertFalse((Path(temp) / 'sibling').exists())
            self.assertEqual(run('ssh demo-host "invalid-diagnostic-test-command"').returncode, 126)

    def test_completed_turn_is_not_success(self):
        for tag in ('done', 'blocked', 'failed'):
            result = w._outcome('done', '核验结果\nZZ_STATUS=' + tag)
            self.assertEqual(result, (tag, '核验结果'))
        self.assertEqual(w._outcome('done', '没有收到产物。')[0], 'response')
        self.assertEqual(w._outcome('done', 'ZZ_STATUS=done')[0], 'response')
        self.assertEqual(w._outcome('failed', '已中断\nZZ_STATUS=done')[0], 'failed')
        r = dict(text='', requested='')
        content = '较长输出' * 2500 + '\nZZ_STATUS=blocked'
        w._consume(io.BytesIO((json.dumps(dict(type='result', result=content)) + '\n').encode()), r)
        self.assertEqual(w._outcome('done', r['text'])[0], 'blocked')


if __name__ == '__main__':
    unittest.main()

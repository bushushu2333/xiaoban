"""Interpreter selection for scheduled Windows tasks and real child reads."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import coordination
import kit
import platform_compat as compat
import task_board
import worker_cli


class ChildRuntime(unittest.TestCase):
    def test_windows_pythonw_prefers_the_installed_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / '中文 目录'
            pyw = root / 'base/pythonw.exe'
            pyw.parent.mkdir(parents=True)
            pyw.touch()
            self.assertEqual(compat._windows_python(root, str(pyw)), str(pyw))
            py = pyw.with_name('python.exe')
            py.touch()
            self.assertEqual(compat._windows_python(root, str(pyw)), str(py))
            venv = root / 'venv/Scripts/python.exe'
            venv.parent.mkdir(parents=True)
            venv.touch()
            self.assertEqual(compat._windows_python(root, str(pyw)), str(venv))

    def test_worker_and_owner_use_the_same_interpreter(self):
        instructions = coordination.order(dict(title='新表', instruction='另存', send_files=True), dict(text='新表'))
        self.assertIn(compat.python_bin(), instructions['instruction'])
        self.assertIn(compat.python_bin(), worker_cli.GUARD)
        with tempfile.TemporaryDirectory() as tmp:
            r = kit.call('local_read', dict(cwd=tmp,code='import xlrd,openpyxl,pypdf;print("ok")'))
            self.assertEqual(r['exit_code'], 0)
            self.assertEqual(r['output'].strip(), 'ok')

    def test_biff2_via_office_subprocess(self):
        def record(tag, data):
            return struct.pack('<HH', tag, len(data)) + data
        label = b'Child interpreter'
        data = (record(9, struct.pack('<HH', 2, 16))
                + record(4, struct.pack('<HHBBBB', 0, 0, 0, 0, 0, len(label)) + label)
                + record(10, b''))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / '样例 数据.xls'
            source.write_bytes(data)
            result = kit.call('local_read', dict(path=str(source), cwd=tmp))
            self.assertIn(label.decode(), result['text'])
            self.assertEqual(source.read_bytes(), data)

    def test_board_worker_reads_utf8_without_mutating(self):
        previous = os.environ.get('XIAOBAN_TASK_BOARD_PATH')
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve() / '临时 看板'
                (root / 'tasks-data').mkdir(parents=True)
                for file in ('build.py', 'template.html', 'index.html'):
                    (root / file).touch()
                doc = '---\nid: trial\ntitle: 临时工作\npriority: 0\nstatus: progress\n---\n## 当前卡点\n- 无\n## 下一步\n- 检查\n'
                source = root / 'tasks-data/trial.md'
                source.write_text(doc,encoding='utf-8')
                os.environ['XIAOBAN_TASK_BOARD_PATH'] = str(root)
                result = task_board.read()
                self.assertEqual(result['items'][0]['title'], '临时工作')
                self.assertEqual(source.read_text(encoding='utf-8'), doc)
        finally:
            if previous is None:
                os.environ.pop('XIAOBAN_TASK_BOARD_PATH', None)
            else:
                os.environ['XIAOBAN_TASK_BOARD_PATH'] = previous


if __name__ == '__main__':
    unittest.main()

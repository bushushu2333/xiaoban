"""Task names from PA-created workspaces are searchable even with generic CLI headings."""
import sys,unittest,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import harness

class Progress(unittest.TestCase):
    def test_cli_title_from_visible_directory(self):
        now=int(time.time()*1000)
        def view(folder):
            info=('sid',str(folder),'输入文件路径',now,'running','',0,0,None,'tool',False)
            return harness._row('zcode',info)['title']
        folder=harness.HOME/'Documents/XiaoBan-Work/20261231-资料核对-123456789a'
        self.assertEqual(view(folder),'资料核对')
        self.assertEqual(view(harness.HOME/'Documents'/folder.name),'输入文件路径')
        self.assertEqual(view(folder.parent/'未指定项目'),'输入文件路径')

    def test_cached_sum_must_agree_with_rows(self):
        import io,zipfile,artifacts
        from openpyxl import Workbook
        src=io.BytesIO();book=Workbook()
        for n in [3,5,'=SUM($A$1:$A$2)']:book.active.append([n])
        book.save(src)
        def with_total(number):
            dst=io.BytesIO()
            with zipfile.ZipFile(src) as old,zipfile.ZipFile(dst,'w') as output:
                for name in old.namelist():
                    data=old.read(name)
                    if name.endswith('/sheet1.xml'):
                        data=data.replace(b'</f><v></v>',f'</f><v>{number}</v>'.encode())
                    output.writestr(name,data)
            return dst.getvalue()
        self.assertIn('1 处合计',artifacts.check(with_total(8),'xlsx',verify_totals=True))
        with self.assertRaisesRegex(ValueError,'A3 的合计与明细不符'):
            artifacts.check(with_total(12),'xlsx',verify_totals=True)
        # Owner-supplied originals can still be read and sent for diagnosis.
        artifacts.check(with_total(12),'xlsx')
        artifacts.check(src.getvalue(),'xlsx',verify_totals=True)

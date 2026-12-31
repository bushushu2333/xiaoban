"""Portable document, credential, query and read-only command regressions."""
import io
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import artifacts, net_read, office_read, readonly, ssh_read, web_read
from privacy import scrub


class ReadTools(unittest.TestCase):
    def test_quoted_document_handoff(self):
        import json
        for text in ('password: "https://docs.example.org"', '密码："Abc123!@#"',
                     'api_key="uYtzabcdefgh"', '{"token":"uYtzabcdefgh"}'):
            encoded = json.dumps({'text': text}, ensure_ascii=False)
            decoded = json.loads(scrub(encoded))
            self.assertEqual(decoded['text'], scrub(text))
            self.assertEqual(scrub(scrub(encoded)), scrub(encoded))

    def test_privacy_url_after_password_label(self):
        for value in ('重置登录密码：https://docs.example.org/reset',
                      'password: https://example.com', 'token: 详见文档',
                      'password: "https://example.org/x"', 'password: [说明](https://example.org)',
                      '密码：docs.example.org', 'Token Store', 'token: example', '验证码：请查看手机'):
            self.assertEqual(scrub(value), value)
            artifacts.check(value.encode(), 'md')
        for sensitive in ('密码：Abc123!@#', 'token=abcdef123', 'Bearer abcdefgh', 'sk-'+'a'*20,
                          'ghp_'+'a'*20, 'api_key="uYtzabcdefgh"', '-----BEGIN PRIVATE KEY-----\na\n-----END PRIVATE KEY-----',
                          'password: https://example.org/?token=abcdefgh'):
            self.assertNotEqual(scrub(sensitive), sensitive)
            with self.assertRaisesRegex(ValueError, '第 2 行'):
                artifacts.check(('标题\n'+sensitive).encode(), 'md')
        self.assertNotIn('abcdefgh', scrub('password: https://example.org/?token=abcdefgh'))

    def test_artifact_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            f=root/'draft.xlsx'
            with self.assertRaisesRegex(ValueError, '未找到'):
                artifacts.inspect(root, f.name, 0)
            f.write_bytes(b'damaged')
            with self.assertRaisesRegex(ValueError, '损坏'):
                artifacts.inspect(root, f.name, 0)
            with self.assertRaisesRegex(ValueError, '未在本轮更新'):
                artifacts.inspect(root, f.name, time.time()+10)

    def test_xls_office_read(self):
        # Minimal BIFF2 worksheet: BOF + LABEL A1 + EOF. No Excel installation needed.
        def record(tag, data):
            return struct.pack('<HH', tag, len(data))+data
        label=b'Example row'
        data=(record(9,struct.pack('<HH',2,16))+
              record(4,struct.pack('<HHBBBB',0,0,0,0,0,len(label))+label)+record(10,b''))
        result=office_read._extract(data,'xls','',0)
        self.assertIn(label.decode(),result['text'])

    def test_pdf_fallback(self):
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        out=io.BytesIO()
        writer=PdfWriter()
        page=writer.add_blank_page(width=250,height=150)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),
                               NameObject('/BaseFont'):NameObject('/Helvetica')})
        stream=DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 60 Td (PDF example) Tj ET')
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
        page[NameObject('/Contents')]=writer._add_object(stream)
        writer.write(out)
        self.assertIn('PDF example',office_read._pdf(out.getvalue(),'missing-pdftotext-test'))
        self.assertIn('PDF example',office_read._extract(out.getvalue(),'pdf','',0)['text'])

    def test_domain_boundaries(self):
        for host in ('docs.github.com','open.feishu.cn','arxiv.org','foo.github.io','pypi.org'):
            self.assertTrue(web_read.public_domain(host,''))
        self.assertTrue(web_read.public_domain('demo.org','打开 https://demo.org/docs'))
        for supplied in ('https://demo.org.other.org/', 'https://other.org/?foo=https://demo.org', 'https://demo.org@other.org/'):
            self.assertFalse(web_read.public_domain('demo.org',supplied))

    def test_safe_paths(self):
        for endpoint in ('contents/.env','contents/auth.json','contents/../bad','actions/artifacts'):
            with self.assertRaises(ValueError):
                readonly.github(repo='example/project',endpoint=endpoint)
        self.assertEqual(ssh_read.invocation(['-v','test','uptime']),('test','uptime',True))
        with self.assertRaises(ValueError):ssh_read.invocation(['-v','-i','not-allowed'])
        with self.assertRaises(ValueError):ssh_read.compile_command('touch newfile')

    @unittest.skipUnless(sys.platform=='darwin','macOS diagnostic arguments')
    def test_diagnostics(self):
        for cmd in ('nc -vz localhost 1-1024','nc -l localhost 80','dig -f /etc/passwd',
                    'traceroute -g example.org example.com','ping -f localhost','dig example.com ; echo unsafe'):
            with self.assertRaises(ValueError):
                net_read.diagnostic_argv(cmd)


if __name__=='__main__':
    unittest.main()

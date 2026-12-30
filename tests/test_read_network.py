"""Local loopback service and optional host proxy checks."""
import http.server, os, shutil, tempfile, threading, unittest, sys, secrets
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import readonly,kit,net_read

class ReadNetwork(unittest.TestCase):
    def setUp(self):
        readonly.WORK.mkdir(mode=0o700, parents=True, exist_ok=True)

    def test_http_loopback(self):
        nonce=secrets.token_hex(10).encode()
        calls=[]
        class Probe(http.server.BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                calls.append((self.command,self.path))
                self.send_response(200)
                self.send_header('Content-Length',str(len(nonce)))
                self.end_headers()
                self.wfile.write(nonce)
        with http.server.ThreadingHTTPServer(('127.0.0.1',0),Probe) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            port=server.server_port
            url=f'http://127.0.0.1:{port}/check'
            try:
                r=kit.call('local_read',dict(command=f'curl -fsS -m 8 {url}'))
                self.assertEqual((r['status'],r['output'].encode()),(200,nonce))
                if os.name!='nt' or shutil.which('head'):
                    r=kit.call('local_read',dict(command=f'curl -q -sSf {url} | head -c 20'))
                    self.assertEqual(r['output'].encode(),nonce)
                    expected_calls=3
                else:
                    expected_calls=2
                code=f'import urllib.request as u\nport={port}\nprint(u.urlopen(f"http://127.0.0.1:{{port}}/check",timeout=8).read().decode())'
                r=kit.call('local_read',dict(code=code))
                self.assertEqual(r['output'].strip().encode(),nonce)
                for a in (dict(command=f'curl -X POST {url}'),dict(code=f'import requests; requests.post("{url}")')):
                    with self.assertRaises(ValueError):kit.call('local_read',a)
                self.assertEqual(calls,[('GET','/check')]*expected_calls)
            finally:
                server.shutdown(); t.join()
    def test_mac_proxy(self):
        p=net_read.proxy_env()
        if 'https_proxy' not in p:self.skipTest('no local HTTPS proxy enabled on this host')
        self.assertNotEqual(p['no_proxy'],'*')
        if os.name=='nt':
            r=kit.call('local_read',dict(command='curl -q -sSf -m 12 -I https://example.com'))
            self.assertEqual(r.get('status'),200)
        else:
            r=readonly.run(dict(command='curl -q -sSf -m 12 -o /dev/null -w "%{remote_port} %{http_code}" https://example.com'))
            self.assertEqual(r['output'].strip(),str(urlsplit(p['https_proxy']).port)+' 200')
    def test_process_scope(self):
        if not (sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists()):
            self.skipTest('macOS sandbox-exec not present')
        with tempfile.TemporaryDirectory(dir=readonly.WORK) as root:
            p=Path(root)
            (p/'.env.test').write_text('test')
            for command in ('cat .env.test', 'echo unsafe > output'):
                self.assertNotEqual(kit.call('local_read',dict(command=command,cwd=root))['exit_code'],0)
            self.assertFalse((p/'output').exists())

if __name__=='__main__':unittest.main()

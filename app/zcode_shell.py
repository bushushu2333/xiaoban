"""ZCode's Bash runner: project writes and a dedicated, parsed read-only SSH path."""
from pathlib import Path
import os, shlex, sys

POLICY=r'''(version 1)
(deny default)
(allow process-fork process-exec sysctl-read file-read*)
(allow file-write* (literal "/dev/null") (subpath (param "SCRATCH")) (subpath (param "PROJECT")))
(deny file-write* (subpath (param "GIT")) (subpath (param "CODEX")) (subpath (param "CLAUDE")))
(deny file-read-data file-write* (regex #"(^|/)([.]env([.][^/]+)?|auth[.]json|credentials[.]json|[^/]+[.](key|pem|p12|pfx|kdbx))(/|$)"))
(deny file-read-data (regex #"(^|/)([.]ssh|[.]gnupg|[.]aws|[.]config|[.]docker|[.]kube|[.]lark-cli|[.]feishu-cli|[.]zcode/(v2/[^/]*config[^/]*[.]json|backup|cli/config[.]json)|[.]xiaoban/(rollback|data/(runs|weixin|[.]env|feishu[.]pin))|[.]codex/(auth[.]json|config[.]toml)|[.]claude([.]json|/(settings.*[.]json|[.]credentials[.]json))|Library/Keychains|[.](zshrc|zshenv|zprofile|bashrc|bash_profile|profile|netrc|npmrc|pypirc|git-credentials))(/|$)"))
(allow file-read-data (subpath (param "SCRATCH")) (literal "/private/etc/ssl/cert.pem") (literal (param "CA")))
'''

def diagnostic(args):
    """Recognize a single SSH request. Never pass any fragment to a local shell."""
    if '-c' not in args or not args:return
    # The CLI prepends its search helpers and appends a cwd probe. We discard
    # the whole script for an SSH invocation, including helpers and cwd writes.
    lines=args[-1].splitlines()
    while lines and (not lines[0].strip() or lines[0].startswith(". '")):lines.pop(0)
    if not lines:return
    cmd=lines[0].strip()
    if len(lines)>1 and lines[1]!='__zcode_status=$?':return
    from readonly import ssh_health,network_check
    if cmd.startswith(('ssh ','/usr/bin/ssh ')):
        r=ssh_health(shlex.split(cmd)[1:])
        if r.get('diagnostics'):print(' → '.join(r['diagnostics']))
    else:
        r=network_check(cmd)
        if r is None:return
    print(r.get('output') or r.get('error') or '')
    raise SystemExit(r.get('exit_code',1))

def main():
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import shutil, ssl
    try:
        import certifi
        ca_file=Path(certifi.where()).resolve()
    except ImportError:
        ca_file=Path(ssl.get_default_verify_paths().cafile or '/etc/ssl/cert.pem').resolve()
    from net_read import proxy_env,sandbox_network
    root=Path(os.environ['ZZ_WORKSPACE']).resolve(strict=True)
    scratch=Path(os.environ['TMPDIR']).resolve(strict=True)
    runs_dir=(Path(__file__).resolve().parents[1]/'data/runs').resolve()
    if not scratch.is_relative_to(runs_dir) or scratch.name!='scratch':raise SystemExit(126)
    args=sys.argv[1:]
    if not args:raise SystemExit(126)
    try:diagnostic(args)
    except (ValueError,PermissionError) as error:
        print(str(error),file=sys.stderr)
        raise SystemExit(126)
    text=' '.join(args)
    proxies=proxy_env(text)
    bash_bin=shutil.which('bash') or '/bin/bash'
    env=dict(**proxies,SSL_CERT_FILE=str(ca_file),HOME=str(Path.home()),
             PATH=str(Path(sys.executable).parent)+os.pathsep+'/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',LANG='en_US.UTF-8',
             TMPDIR=str(scratch),SHELL=bash_bin,PYTHONDONTWRITEBYTECODE='1',PAGER='cat')
    if sys.platform=='darwin' and Path('/usr/bin/sandbox-exec').exists():
        params={'CA':ca_file,'SCRATCH':scratch,'PROJECT':root,'GIT':root/'.git','CODEX':root/'.codex','CLAUDE':root/'.claude'}
        argv=['/usr/bin/sandbox-exec']
        for k,v in params.items():argv+=['-D',f'{k}={v}']
        os.execve(argv[0],argv+['-p',POLICY+sandbox_network(text,proxies),bash_bin,'--noprofile','--norc',*args],env)
    os.execve(bash_bin,[bash_bin,'--noprofile','--norc',*args],env)

if __name__=='__main__':main()

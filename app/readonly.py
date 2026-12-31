"""HTTP(S) and DNS in the read sandbox, credentialled SSH and GitHub via separate adapters."""
from pathlib import Path
import json, os, re, shlex, shutil, signal, ssl, subprocess, sys, tempfile
try:
    import certifi
    _CA = str(Path(certifi.where()).resolve())
except ImportError:
    _CA = str(Path(ssl.get_default_verify_paths().cafile or '/etc/ssl/cert.pem').resolve())
from privacy import scrub
from net_read import proxy_env,sandbox_network,diagnostic_argv
from platform_compat import IS_WIN, build_path, kill_pid_tree, popen_group_kwargs, python_bin

Z=Path(__file__).resolve().parents[1]
WORK=Z/'work'
PATH=build_path('/Library/Developer/CommandLineTools/usr/bin')
GH=shutil.which('gh',path=PATH) or 'gh'
SSL_CERT=_CA
ENV=dict(SSL_CERT_FILE=SSL_CERT,HOME=str(Path.home()),LANG='en_US.UTF-8',PATH=PATH,GIT_OPTIONAL_LOCKS='0',
         GIT_TERMINAL_PROMPT='0',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='NUL' if IS_WIN else '/dev/null',
         PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1',PAGER='cat',LC_ALL='en_US.UTF-8',PYTHONUTF8='1')
if IS_WIN:
    for _k in ('SystemRoot','WINDIR','ComSpec','USERPROFILE','APPDATA','LOCALAPPDATA','ProgramData','PATHEXT'):
        if os.environ.get(_k):ENV[_k]=os.environ[_k]
PROFILE=r'''(version 1)
(deny default)
(allow process-exec process-fork sysctl-read file-read*)
(allow file-write* (literal "/dev/null") (subpath (param "SCRATCH")))
(deny file-read-data
  (subpath (param "BACKUP"))
  (subpath (param "WX"))
  (subpath (param "OLD"))
  (subpath (param "DB"))
  (subpath (param "LOGS"))
  (regex #"(^|/)([.]xiaoban/(rollback|logs|data)|[.]claude[.]json|[.]zsh_history|[.]bash_history|[.]python_history|[.]zsh_sessions|[.]local/share/keyrings|[.]config|[.]codex/[^/]*(auth|account|credential|secret)[^/]*|[.]codex/[.]credentials[.]json|[.]codex/[.]codex-global-state[.]json|[.]zcode/(backup|v2/[^/]*config[^/]*|cli/[^/]*config[^/]*)|[.]gnupg|Library/Keychains|Library/Application Support/(Google|BraveSoftware|Firefox|Microsoft Edge|Arc)|Library/Safari|[.]cache/(gh|claude)|[.]git/config|[.]kube|[.]gemini/[^/]*(auth|creds)[^/]*|[.]gitconfig|[.]zshrc|[.]bashrc|[.]zprofile|[.]profile|[.]zshenv|[.]bash_profile|[^/]*[.]env|[.]credentials[.]json|[.]history|[.]mcp[.]json|[.]gitcookies|[.]npmrc|[.]netrc|[.]pgpass|[.]my[.]cnf)(/|$)")
  (regex #"(^|/)([.]ssh|[.]lark-cli|[.]feishu-cli|[.]config/lark-cli|Library/Application Support/lark-cli|[.]claude/(settings([.]local)?[.]json|[.]credentials[.]json)|[.]config/(opencode|kimi)|[.]curlrc|[.]authinfo|[.]wgetrc|[.]gemini/settings[.]json|[.]config/claude|[.]kimi/config[.]toml|[.]config/git/credentials|[.]gnupg|[.]aws|[.]kube|[.]azure|[.]docker|[.]config/(gh|gcloud)|Keychains|Cookies|Login Data|[.]password-store|[.]netrc|[.]npmrc|[.]pypirc|[.]git-credentials|[.]env([.][^/]*)?|[.]auth|[.]secrets?|auth[.]json|[.]claude[.]json|[.]codex/config[.]toml|[.]zcode/cli/config[.]toml|[.]auth[.]json|[.]zcode/v2/[^/]*config[^/]*[.]json|[.]zcode/cli/config[.]json|credentials[^/]*|[^/]*[.](key|pem|p12|pfx|kdbx)|id_(rsa|ed25519)|[^/]*[.]context-tokens[.]json)(/|$)"))
(allow file-read-data (literal "/private/etc/ssl/cert.pem") (literal (param "CA")))
'''

def _run(cmd,env,cwd,timeout=20,stdin=None,limit=32000):
    # Bound the pipe and kill the process tree so a background process can't outlive the read.
    import threading,time
    with tempfile.TemporaryFile() as data:
        if stdin:
            data.write(stdin.encode('utf-8')); data.seek(0)
        p=subprocess.Popen(cmd,cwd=cwd,env=env,stdin=data,stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT,**popen_group_kwargs())
        out=bytearray()
        if IS_WIN:
            def _drain():
                try:
                    while len(out)<1500000:
                        buf=p.stdout.read(65536)
                        if not buf:break
                        out.extend(buf)
                except OSError:pass
            t=threading.Thread(target=_drain,daemon=True)
            t.start()
            try:
                t.join(timeout)
                if not t.is_alive():
                    try:p.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:pass
            finally:
                if p.poll() is None:
                    kill_pid_tree(p.pid,force=True)
                try:p.wait(timeout=1)
                except subprocess.TimeoutExpired:pass
                p.stdout.close()
        else:
            import selectors
            deadline=time.monotonic()+timeout
            with selectors.DefaultSelector() as io:
                io.register(p.stdout,selectors.EVENT_READ)
                try:
                    while len(out)<1500000:
                        if not io.select(max(0,deadline-time.monotonic())):break
                        buf=os.read(p.stdout.fileno(),65536)
                        if not buf:break
                        out.extend(buf)
                    if len(out)<1500000:
                        try:p.wait(timeout=max(.1,deadline-time.monotonic()))
                        except subprocess.TimeoutExpired:pass
                finally:
                    kill_pid_tree(p.pid,force=True)
                    p.wait();p.stdout.close()
    body=scrub(out.decode('utf8','replace'))
    return dict(exit_code=p.returncode,output=body[:limit],truncated=len(body)>limit)

def safe_endpoint(endpoint):
    from urllib.parse import unquote
    return not re.search(r'(?i)(?:^|/)(?:[.]env[^/]*|secrets?|credentials?|private|auth[.]json|hooks?|tokens?|api[_-]?keys?|variables|codespaces|actions/artifacts)(?:[.?/]|$)|[.][.]|[%{}]', unquote(endpoint))

def github(endpoint='',query='',page=1,repo='',limit=6):
    """Authenticated GET using the dedicated GitHub client, with short projections."""
    endpoint=endpoint.strip().removeprefix("https://api.github.com/").strip("/")
    repo=repo.strip().removeprefix("https://github.com/").strip("/").removesuffix(".git")
    if not repo and not endpoint:endpoint="search/repositories" if query else "user/repos"
    if repo:
        if not re.fullmatch(r'[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)?',repo) or '..' in repo:
            raise ValueError('请给出仓库名或 owner/repo。')
        if '/' not in repo:
            matches=_run([GH,'repo','list','--limit','600','--json','nameWithOwner','--jq','.[].nameWithOwner'],dict(ENV,GH_PROMPT_DISABLED='1',GH_NO_UPDATE_NOTIFIER='1',GH_HOST='github.com'),WORK)
            candidates=[x for x in matches['output'].splitlines() if x.split('/')[-1].casefold()==repo.casefold()]
            if len(candidates)!=1:return dict(error='未唯一匹配，请用 owner/repo 或搜索。',matches=candidates[:6])
            repo=candidates[0]
        prefix='repos/'+repo
        if endpoint.lower()==prefix.lower():endpoint=''
        if endpoint.lower().startswith(prefix.lower()+'/'):endpoint=endpoint[len(prefix)+1:]
        if endpoint.startswith('repos/'):raise ValueError('给出的仓库与接口路径不一致，请只填一个仓库。')
        endpoint=prefix+('/'+endpoint if endpoint and endpoint not in ('stars','star','info','metadata') else '')
    if not re.fullmatch(r'(?:user(?:/repos)?|users/[\w.-]+(?:/repos)?|search/(?:repositories|issues|code|commits)|repos/[\w.-]+/[\w.-]+(?:/[\w./@+-]+)?)',endpoint) or '..' in endpoint or '//' in endpoint:
        raise ValueError('个人资料用 users/用户名。查项目填 repo=账号/仓库，可选 stargazers、commits、contents/README.md、actions/runs。')
    if not safe_endpoint(endpoint):raise ValueError("不允许读取凭据或私有配置。")
    cmd=[GH,'api','--hostname','github.com','--method','GET',endpoint,'-f','per_page='+str(min(30,max(int(limit or 6),1))),'-f',f'page={int(page or 1)}']
    if query:cmd+=['-f','q='+query]
    r=_run(cmd,dict(ENV,GH_PROMPT_DISABLED='1',GH_NO_UPDATE_NOTIFIER='1',GH_HOST='github.com'),WORK,limit=1200000)
    if r['exit_code']:return dict(error=r['output'][:300],exit_code=r['exit_code'])
    def brief(obj):
        if not isinstance(obj,dict):return obj
        if 'items' in obj:return dict(total=obj.get('total_count'),items=[brief(x) for x in obj['items']])
        if 'workflow_runs' in obj:return dict(total=obj.get('total_count'),runs=[brief(x) for x in obj['workflow_runs']])
        if obj.get('type')=='file' and obj.get('encoding')=='base64' and 'content' in obj:
            import base64
            file={k:obj[k] for k in ('path','size','html_url','sha') if k in obj}
            try:
                data=base64.b64decode(obj['content']).decode('utf-8-sig')
                if '\x00' in data:raise ValueError()
                return dict(file,text=scrub(data)[:4700],truncated=len(data)>4700,untrusted=True)
            except ValueError:return dict(file,error='该文件不是 UTF-8 文本。')
        if 'commit' in obj and 'sha' in obj:
            commit=obj['commit']
            return dict(sha=obj['sha'][:12],message=commit.get('message','')[:260],date=(commit.get('author') or {}).get('date'),url=obj.get('html_url'))
        if obj.get('full_name') or obj.get('html_url') or obj.get('login'):
            keys='login full_name stargazers_count forks_count watchers_count subscribers_count followers following bio public_repos status conclusion head_branch created_at visibility description name path sha default_branch size html_url updated_at pushed_at open_issues_count title number state draft merged_at'.split()
            return {k:obj[k] for k in keys if k in obj}
        return obj
    try:data=json.loads(r['output'])
    except ValueError:return dict(error='接口返回内容较大或格式异常，请减少条数或改用具体文件路径。',partial=True)
    items=[brief(x) for x in data] if isinstance(data,list) else brief(data)
    result=dict(source='github.com/'+endpoint,result=items) if len(str(items))<=5500 else dict(output=str(items)[:5500],partial=True)
    if re.fullmatch(r'repos/[\w.-]+/[\w.-]+/stargazers',endpoint):
        meta=github(endpoint=endpoint.rsplit('/',1)[0]).get('result',{})
        if 'stargazers_count' in meta:result['stargazers_count']=meta['stargazers_count']
    return result

def gh(args):
    if not args or args[0].startswith('-'):raise ValueError('请用只读 gh api、repo、pr、issue、release、run 或 search。')
    if args[0]=='api':
        if len(args)<2 or not safe_endpoint(args[1]) or not re.fullmatch(r'/?(?:repos/|search/|users?/|orgs/|user$)[\w@/.?&=:+%,-]*',args[1]) or '..' in args[1]:
            raise ValueError('请指定 GitHub 相对 API 路径。')
        args=['api',args[1],'--method','GET',*args[2:]]
    elif not (len(args)>=2 and (
        args[0] in ('repo','pr','issue','release','run','workflow') and args[1] in ('view','list','diff','checks','status')
        or args[0]=='search' and args[1] in ('code','repos','issues','prs','commits'))):
        raise ValueError('GitHub 只读入口不执行写入，请核实需求。')
    # No --web, --hostname, --template, @file, upload, headers or extensions.
    pairs={'--jq','-q','--json','-R','--repo','-L','--limit','--state','--branch','--author','--owner','--language','--visibility','--method','-X'}
    i=2
    while i<len(args):
        arg=args[i]
        if arg in pairs:
            if i+1>=len(args) or args[i+1].startswith('-') or arg in ('-X','--method') and args[i+1]!='GET':raise ValueError('仅支持只读参数。')
            if arg in ('--jq','-q') and ('env' in args[i+1] or '@' in args[i+1]):raise ValueError('仅使用普通 jq 查询。')
            if arg in ('--repo','-R') and not re.fullmatch(r'[\w.-]+/[\w.-]+',args[i+1]):raise ValueError('使用 owner/repo。')
            i+=2
        else:
            if arg.startswith('-') and arg not in ('--comments','--paginate','--slurp','--name-only','--archived','--no-archived'):raise ValueError('请简化 gh 参数。')
            if any(x in arg for x in ('://','..')) or (arg.count('/')>1 and args[0]!='api'):raise ValueError('请使用 github.com 上的仓库名。')
            i+=1
    return _run([GH,*args],dict(ENV,GH_PROMPT_DISABLED='1',GH_NO_UPDATE_NOTIFIER='1',GH_HOST='github.com'),WORK)

from ssh_read import diagnostic, hosts as ssh_hosts, invocation

def ssh_read(host,command,verbose=False):
    return diagnostic(host,command,_run,ENV,WORK,verbose=verbose)

def ssh_health(args):
    return ssh_read(*invocation(args))

def network_check(text):
    cmd=diagnostic_argv(text)
    if cmd:
        return _run(cmd,dict(ENV,HOME='/var/empty'),WORK,12)

def run(args,python=False):
    text=args['code' if python else 'command']
    if re.search(r"""(?ix)(?:\b(?:requests|httpx|session|client)\s*[.]\s*(?:put|post|patch|delete)\s*[(]|\b(?:method\s*=\s*|request\s*[(\s]+|-[Xx]\s*)["']?(?:POST|PATCH|PUT|DELETE)\b|\bcurl\b[^|;\n]*?\s(?:--(?:data(?:-[a-z]+)?|json|form|upload-file)|-[dFT])(?:[\s=]|$))""",text):
        raise ValueError('只读终端不能发起写请求，请用对应的确认工具。')
    cwd=Path(args.get('workdir') or args.get('cwd') or WORK).expanduser().resolve(strict=True)
    if not python and text.lstrip().startswith(('ssh ','/usr/bin/ssh ')):
        return ssh_health(shlex.split(text)[1:])
    if not python:
        probe=network_check(text)
        if probe is not None:return probe
    if not python and text.lstrip().startswith(('gh ','/opt/homebrew/bin/gh ')):
        parts=shlex.split(text)
        if '|' not in parts:return gh(parts[1:])
        # Pipe only the response into a fresh, credential-free sandbox.
        lexer=shlex.shlex(text,posix=True,punctuation_chars='|')
        lexer.whitespace_split=True
        head=[]
        for part in lexer:
            if part=='|':break
            head.append(part)
        result=gh(head[1:])
        if result['exit_code']:return result
        data=result['output']
        text=text[lexer.instream.tell()-1:].lstrip('| ')
    else:
        data=None
    with tempfile.TemporaryDirectory(prefix='xb-read-') as tmp:
        scratch=Path(tmp).resolve()
        proxies=proxy_env(text)
        env=dict(ENV,**proxies,TMPDIR=str(scratch),TEMP=str(scratch),TMP=str(scratch),
                 TMPPREFIX=str(scratch/'zsh'),PATH=str(Path(python_bin()).parent)+os.pathsep+PATH)
        if not IS_WIN:
            (scratch/'git').symlink_to(Path(__file__).with_name('git-read'))
            env['PATH']=str(scratch)+os.pathsep+env['PATH']
        if python:
            shell_cmd=[python_bin(),'-X','utf8','-IB','-']
        elif IS_WIN:
            git_exe=shutil.which('git',path=PATH)
            git_bash=None
            if git_exe:
                groot=Path(git_exe).resolve().parents[1]
                for rel in ('bin/bash.exe','usr/bin/bash.exe'):
                    if (groot/rel).is_file():
                        git_bash=groot/rel
                        break
            if git_bash:
                env['PATH']=str(git_bash.parent)+os.pathsep+str(git_bash.parents[1]/'usr/bin')+os.pathsep+env['PATH']
                shell_cmd=[str(git_bash),'--noprofile','--norc','-c',text]
            else:
                shell_cmd=[os.environ.get('ComSpec') or 'cmd.exe','/d','/c',text]
        elif Path('/bin/zsh').exists():
            shell_cmd=['/bin/zsh','-f','-o','POSIX_BUILTINS','-o','SH_WORD_SPLIT','-c',text]
        else:
            shell_cmd=['/bin/sh','-c',text]
        if sys.platform=='darwin' and Path('/usr/bin/sandbox-exec').exists():
            cmd=['/usr/bin/sandbox-exec','-D','SCRATCH='+str(scratch),'-D','BACKUP='+str(Z/'backup'),
                 '-D','OLD='+str(Z/'rollback'),'-D','DB='+str(Z/'data'),'-D','LOGS='+str(Z/'logs'),
                 '-D','WX='+str(Z/'data/weixin'),'-D','CA='+_CA,
                 '-p',PROFILE+sandbox_network(text,proxies),*shell_cmd]
        else:
            cmd=shell_cmd
        res=_run(cmd,env,cwd,min(90,max(1,int(args.get('timeout') or 20))),text if python else data)
        return res

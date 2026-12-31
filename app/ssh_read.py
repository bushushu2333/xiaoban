"""Compile read-only diagnostics. No unparsed shell text or private config reaches a model."""
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from privacy import scrub
from platform_compat import is_owned_by_me, is_private_mode

ALIAS=re.compile(r'[^\W_][\w.-]{0,99}')
SERVICE=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_@.-]{0,100}')
PRIVATE=re.compile(r'(?i)(?:^|/)(?:\.[^/]+|shadow|passwd|gshadow|private|auth|secure|secrets?|credentials?|id_[^/]+|[^/]*\.(?:key|crt|pem|env|p12|pfx|jks|kdbx|htpasswd))(?:\.|/|$)')
READ_ERROR='只读 SSH 拒绝写入、重定向或未验证的参数。仅在主人确实要求变更时改走 server_change，说明目标和影响，等主人确认。'
OPTIONS=('BatchMode=yes','ConnectTimeout=7','ConnectionAttempts=1','StrictHostKeyChecking=yes',
 'UpdateHostKeys=no','ForwardAgent=no','ForwardX11=no','PermitLocalCommand=no','ProxyCommand=none',
 'RemoteCommand=none','ControlMaster=no','ControlPath=none','ClearAllForwardings=yes','RequestTTY=no')

def hosts(config=None):
    p=Path(config or Path.home()/'.ssh/config')
    st=p.lstat()
    if p.is_symlink() or not p.is_file() or not is_owned_by_me(st) or not is_private_mode(st, 0o022):
        raise PermissionError('SSH 配置权限异常。')
    names=[]
    for line in p.read_text(encoding='utf-8').splitlines():
        if not re.match(r'(?i)^\s*Host[=\s]',line):continue
        for name in shlex.split(re.sub(r'(?i)^\s*Host\s*=?\s*','',line),comments=True):
            if ALIAS.fullmatch(name) and not re.fullmatch(r'[.0-9]+',name):
                names.append(name)
    return list(dict.fromkeys(names))


def require(test):
    if not test:raise ValueError(READ_ERROR)


def check_path(path,content):
    require(re.fullmatch(r'/[\w./+-]*',path) and '//' not in path and not PRIVATE.search(path))
    require(path not in ('/root','/proc','/dev','/sys','/run') and not path.startswith(('/dev/','/sys/','/run/','/root/')))
    if path.startswith('/proc/'):
        require(path in ('/proc/loadavg','/proc/meminfo','/proc/uptime','/proc/version','/proc/cpuinfo'))
    elif content:
        log=path.startswith(('/var/log/','/srv/','/opt/','/www/wwwlogs/','/var/www/','/data/','/home/'))
        conf=path.startswith(('/etc/nginx/','/usr/local/nginx/conf/','/www/server/nginx/conf/','/www/server/panel/vhost/nginx/','/etc/systemd/system/','/etc/apache2/'))
        require((log and re.search(r'\.(?:log|out)(?:\.\d+)?$',path)) or (conf and
                (path.endswith(('.conf','.service','.cfg')) or '/sites-' in path))
                or path in ('/var/log/syslog','/var/log/messages','/etc/os-release','/etc/hostname','/etc/hosts'))
    return path


def _stage(args,piped):
    require(args)
    cmd,*a=args
    paths=[]
    def path(x,content=True):
        paths.append(check_path(x,content))
        return x
    def count():
        if a and a[0]=='-n':
            a.pop(0)
            require(a and a[0].isdigit() and 0<int(a[0])<=500)
            return ['-n',a.pop(0)]
        if a and re.fullmatch(r'-[1-9]\d{0,2}',a[0]):
            require(int(a[0][1:])<=500)
            return ['-n',a.pop(0)[1:]]
        return ['-n','30']
    if cmd in ('head','tail'):
        n=count()
        require(not a if piped else len(a)==1)
        args=[cmd,*n,'--',*[path(f) for f in a]]
    elif cmd in ('grep','rg'):
        opts=[]
        while a and re.fullmatch(r'-[iFnEvcwxh]+',a[0]):
            opts.append(a.pop(0))
        require(len(a)==(1 if piped else 2) and 0<len(a[0])<=180)
        args=[cmd,*(['--no-config'] if cmd=='rg' else []),*opts,'--',a[0],*[path(x) for x in a[1:]]]
    elif piped:
        require(args in (['wc','-l'],['wc','-c'],['uniq','-c']))
    elif cmd in ('du','ls','stat','df','cat'):
        flags=[]
        allowed={'du':r'-[shxcmk]+|--max-depth=[0-3]|-d[0-3]','ls':r'-[lahtrSdF1n]+','df':r'-[hiTPk]+','stat':'','cat':''}
        while a and a[0].startswith('-'):
            require(re.fullmatch(allowed[cmd],a[0]))
            flags.append(a.pop(0))
        require(len(a)<=6 and (a or cmd=='df'))
        args=[cmd,*flags,'--',*[path(x,cmd=='cat') for x in a]]
    elif cmd=='systemctl':
        a=[x for x in a if x!='--no-pager']
        require(a==['--failed'] or len(a)==2 and a[0] in ('status','is-active','is-enabled') and SERVICE.fullmatch(a[1]))
        args=[cmd,'--no-pager',*a]
    elif cmd=='journalctl':
        a=[x for x in a if x!='--no-pager']
        require(len(a)>=2 and a.pop(0)=='-u' and SERVICE.fullmatch(a[0]))
        unit=a.pop(0)
        args=[cmd,'--no-pager','-u',unit,*count()]
        if a:
            require(len(a)==2 and a[0]=='--since' and re.fullmatch(r'today|yesterday|\d+ (minutes?|hours?) ago|[0-9: -]+',a[1]))
            args+=a
    elif cmd=='docker' and a[:1]==['logs']:
        a.pop(0)
        if a[:1]==['--tail']:a[0]='-n'
        n=count()
        if a[:1]==['--since']:
            require(len(a)>2 and re.fullmatch(r'\d+[smhd]',a[1]))
            n+=a[:2];a=a[2:]
        require(len(a)==1 and SERVICE.fullmatch(a[0]))
        return shlex.join(['docker','logs',*n,a[0]])+' 2>&1'
    elif args==['nginx','-T']:
        # nginx -T may open log files for writing, so use a read-only projection.
        return NGINX_CONFIG
    else:
        require(' '.join(args) in ('uptime','hostname','date','who','uname -a','free','free -h','free -m',
                'vm_stat','docker ps','docker ps -a','ss -lnt','ss -lntp','ps aux','ps -ef','nginx -v','nvidia-smi',
                'docker system df') and all(re.fullmatch(r'[\w.-]+',x) for x in args))
        if cmd=='docker' and a[0]=='ps':
            args=[*args,'--format','table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}']
        if cmd=='ps':args=['ps','-eo','pid,user,comm,pcpu,pmem']
    guard=''.join(f'[ "$(readlink -f -- {shlex.quote(f)})" = {shlex.quote(f.rstrip("/") or "/")} ] && ' for f in paths)
    return guard+shlex.join(args)


NGINX_CONFIG="""printf '%s\\n' '[只读配置摘录，未执行 nginx 语法测试]'; for d in /etc/nginx /usr/local/nginx/conf /www/server/nginx/conf /www/server/panel/vhost/nginx; do if [ -d "$d" ]; then find -P "$d" -maxdepth 3 -type f -name '*.conf' -exec grep -HE '^[[:space:]]*(listen|server_name|location|proxy_pass|root|access_log|error_log|include|return|upstream|try_files)[[:space:]]' {} +; fi; done"""


def compile_command(command):
    require(isinstance(command,str) and 0<len(command)<=1600 and not any(x in command for x in ('\n','\r','\x00',chr(96),'$','>','<','\\','||','#')))
    lex=shlex.shlex(command.strip().removesuffix(';'),posix=True,punctuation_chars=';&|')
    lex.whitespace_split=True
    group=[];stages=[];args=[];op=''
    for word in [*lex,';']:
        if word not in (';','&&','|'):
            require(word!='&')
            args.append(word);continue
        stages.append(_stage(args,bool(stages)));args=[]
        require(len(stages)<=5)
        if word=='|':continue
        group.append(op+'( '+' | '.join('( '+x+' )' for x in stages)+' )')
        stages=[];op=' '+word+' '
    require(0<len(group)<=8)
    return 'export LC_ALL=C SYSTEMD_PAGER=cat PAGER=cat; '+''.join(group)


def redact(text):
    text=re.sub(r'(?i)(?:^|[\s"\x27])(?:Authorization|Cookie|Set-Cookie|Proxy-Authorization|X-Api-Key)["\x27]?(?:\s*[:=]|\s+)[^\r\n]*',' [凭据已隐藏]',text)
    text=re.sub(r'(?i)(\b(?:password|key|secret|auth|session|signature|token|ticket|access_key|api_key)\b\s*[=:]\s*)[^\s;&]+',r'\1[已隐藏]',text)
    text=re.sub(r'(?i)([a-z]+://)[^/\s]+@',r'\1[已隐藏]@',text)
    text=re.sub(r'(?i)(\b(?:GET|POST|HEAD|OPTIONS|PUT|PATCH|DELETE) [^?\s]+)\?[^\s]+',r'\1?[已隐藏]',text)
    return scrub(text)


def invocation(args):
    args=list(args)
    verbose=bool(args and args[0]=='-v')
    if verbose:args.pop(0)
    require(args and not args[0].startswith('-'))
    host=args.pop(0)
    return host,' '.join(args) or 'uptime',verbose

def diagnostic(host,command,run,env,work,config=None,verbose=False):

    config=Path(config or Path.home()/'.ssh/config')
    known=hosts(config)
    if host not in known:raise ValueError('请改用 ssh_hosts 返回的已配置别名。')
    query=compile_command(command)
    ssh_bin=shutil.which('ssh') or '/usr/bin/ssh'
    base_cmd=[ssh_bin,'-nT','-F',str(config),*(['-v'] if verbose else []),*['-o'+o for o in OPTIONS],'--',host,query]
    if sys.platform=='darwin' and Path('/usr/bin/sandbox-exec').exists():
        policy='(version 1)(allow default)(deny file-write*)(allow file-write* (literal "/dev/null"))'
        cmd=['/usr/bin/sandbox-exec','-p',policy,*base_cmd]
    else:
        cmd=base_cmd
    result=run(cmd,env,work,20)
    if verbose:
        # Do not expose raw diagnostics, which include keys, accounts, config paths and IPs.
        raw=result['output']
        stages=[]
        for needle,label in (('Connecting to ','开始连接'),('Connection established','TCP 已连通'),
                      ('Remote protocol version','协议握手完成'),('is known and matches','主机密钥匹配'),
                      ('Authenticated to ','认证通过'),('Sending command:','已请求只读命令')):
            if needle in raw:stages.append(label)
        result['diagnostics']=stages
        # Only surface remote stdout after the authenticated command starts.
        output=raw.split('debug1: Sending command:',1)
        body=output[1].splitlines()[1:] if len(output)==2 else []
        result['output']='\n'.join(line for line in body if not re.match(
            r'^(?:debug[0-9]:|Authenticated to |Transferred:|Bytes per second:|OpenSSH_|Connection to |Warning:|Load key )',line))
        if result['exit_code']==255:
            return dict(host=host,exit_code=255,diagnostics=stages,error='SSH 未连通，已停止重试。')
    if result['exit_code']==255:
        return dict(host=host,exit_code=255,error='SSH 连接或认证失败，请核对已配置别名及主机密钥。不要猜测地址或连续重试。')
    if NGINX_CONFIG in query:
        result['notice']='仅查可读的 Nginx 配置指令，未执行可能打开写入文件的语法测试。'
    return dict(result,host=host,output=redact(result['output'])[:8500],truncated=result['truncated'] or len(result['output'])>8500)

"""Credential-free egress settings for PA child processes. Never inherit shell secrets."""
import ipaddress
import re
from urllib.parse import urlsplit
from urllib.request import getproxies


def targets(text):
    for match in re.finditer(r'(?i)\bhttps?://(?:\[[0-9a-f:]+\]|[a-z0-9_.-]+)(?::[0-9]{1,5})?', text):
        try:
            parsed = urlsplit(match.group())
            if parsed.hostname:
                yield parsed.hostname, parsed.port
        except ValueError:
            continue


def proxy_env(text=''):
    # Only reuse a credential-free local loopback proxy from host settings.
    env = {}
    try:
        settings = getproxies()
    except OSError:
        settings = {}
    for scheme, value in settings.items():
        if scheme not in ('http', 'https'):
            continue
        try:
            p = urlsplit(value)
            if not (
                p.scheme in ('http', 'https')
                and p.hostname in ('127.0.0.1', 'localhost', '::1')
                and p.username is None
                and p.port
                and not p.query
                and not p.fragment
                and p.path in ('', '/')
            ):
                continue
        except ValueError:
            continue
        env[scheme + '_proxy'] = env[scheme.upper() + '_PROXY'] = value
    bypass = {'127.0.0.1', '::1', 'localhost', '.local', '10.0.0.0/8', '192.168.0.0/16', '172.16.0.0/12'}
    for host, _ in targets(text):
        try:
            if ipaddress.ip_address(host).is_private:
                bypass.add(host)
        except ValueError:
            if '.' not in host:
                bypass.add(host)
    env['NO_PROXY'] = env['no_proxy'] = ','.join(sorted(bypass))
    return env


def sandbox_network(text, env):
    # Only add HTTP service ports needed by this command. Permit a computed
    # port for common development servers and numeric port assignments.
    ports = {53, 80, 443, 3000, 8000, 8080}
    ports.update(port for _, port in targets(text) if port)
    for value in re.findall(r'(?i)\b(?:port|[a-z_]\w*_port)\s*=\s*[\x27"]?(\d{1,5})\b', text):
        if 0 < int(value) <= 65535:
            ports.add(int(value))
    # A literal socket.create_connection((host, port), ...) probes a single service.
    import ast
    try:tree=ast.parse(text)
    except (SyntaxError,ValueError,RecursionError):tree=None
    if tree:
        for node in ast.walk(tree):
            if (isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
                    and node.func.attr=='create_connection' and node.args and isinstance(node.args[0],ast.Tuple)
                    and len(node.args[0].elts)==2):
                value=node.args[0].elts[1]
                if isinstance(value,ast.Constant) and type(value.value)==int and 1<=value.value<=65535:
                    ports.add(value.value)
    rules = {f'"*:{port}"' for port in ports}
    for scheme in ('http_proxy', 'https_proxy'):
        if scheme in env:
            rules.add(f'"localhost:{urlsplit(env[scheme]).port}"')
    return '(allow network-outbound (remote tcp ' + ' '.join(sorted(rules)) + ') (remote udp "*:53"))\n' + DNS


DNS = r'''(allow system-socket (socket-domain AF_SYSTEM))
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo")
                  (global-name "com.apple.networkd")
                  (global-name "com.apple.trustd")
                  (global-name "com.apple.trustd.agent")
                  (global-name "com.apple.SystemConfiguration.configd")
                  (global-name "com.apple.SystemConfiguration.DNSConfiguration")
                  (global-name "com.apple.SystemConfiguration.NetworkInformation"))
(allow network-outbound (literal "/private/var/run/mDNSResponder"))
'''


def diagnostic_argv(text):
    """Bounded stock macOS probes. No shell invocation, file arguments or remote commands."""
    import shlex,sys
    if sys.platform!="darwin":return None
    if not re.match(r'^\s*(?:/(?:usr/)?s?bin/)?(?:ping|dig|traceroute|nc)\s',text):return
    parts=shlex.split(text)
    cmd=parts.pop(0).split('/')[-1]
    def validate(ok):
        if not ok:raise ValueError('请单独查询一个主机。可用 ping -c 2 主机、dig +short 域名、nc -vz 主机 端口。')
    def target(name):
        try:
            ip=ipaddress.ip_address(name)
        except ValueError:
            validate(len(name)<=253 and re.fullmatch(r'(?i)[a-z0-9][a-z0-9.-]*',name) and '..' not in name and not re.fullmatch(r'[0-9.]+',name))
            return name
        validate(not (ip.is_multicast or ip.is_unspecified or str(ip)=='255.255.255.255'))
        return str(ip)
    validate(parts)
    if cmd=='dig':
        kind='A';host=''
        for item in parts:
            if item in ('+short','+noall','+answer') or re.fullmatch(r'\+(?:time|tries)=\d+',item):continue
            if item.upper() in ('A','AAAA','MX','TXT','NS','CNAME','SOA','CAA','PTR'):
                kind=item.upper()
            else:
                validate(not host)
                host=target(item)
        validate(host)
        return ['/usr/bin/dig','+short','+time=3','+tries=1',host,kind]
    options={'ping':{'-c':(1,5),'-W':(100,2500),'-t':(1,8)},'traceroute':{'-q':(1,2),'-w':(1,2),'-m':(1,12)},'nc':{'-G':(1,6),'-w':(1,6)}}
    selected={};modes=''
    while parts and parts[0].startswith('-'):
        opt=parts.pop(0)
        if re.fullmatch('-[zvn]+' if cmd=='nc' else '-n',opt):
            modes+=opt[1:];continue
        validate(opt in options[cmd] and parts)
        lo,hi=options[cmd][opt]
        val=parts.pop(0)
        validate(re.fullmatch('[0-9]{1,5}',val))
        selected[opt]=str(max(lo,min(int(val),hi)))
    validate(len(parts)==(2 if cmd=='nc' else 1))
    host=target(parts[0])
    if cmd=='ping':
        return ['/sbin/ping','-n','-c',selected.get('-c','2'),'-W',selected.get('-W','1200'),'-t',selected.get('-t','7'),host]
    if cmd=='traceroute':
        return ['/usr/sbin/traceroute','-n','-q','1','-w','1','-m',selected.get('-m','8'),host]
    validate('z' in modes and re.fullmatch(r'[1-9][0-9]{0,4}',parts[1]) and int(parts[1])<=65535)
    return ['/usr/bin/nc','-vz','-G',selected.get('-G',selected.get('-w','4')),host,parts[1]]

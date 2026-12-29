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

"""GET/HEAD only. A fresh, credential-free TLS connection to a pinned public IP per request."""
from __future__ import annotations

import base64
from ipaddress import ip_address
import re
import socket
import time
from urllib.parse import quote, urljoin, urlsplit, parse_qs, unquote
import certifi
import urllib3
from bs4 import BeautifulSoup
from privacy import scrub

# Do not let model-generated URLs, redirects or page instructions turn a read into a webhook.
_seen = {}
_UNSAFE = re.compile(r'(?i)(?:^|[/_.?=&-])(webhooks?|hooks?|oauth|logout|login|reset|unsubscribe|revoke|send|delete|remove|update|publish|trigger|execute|deploy|shutdown|restart|admin|post|push|callback|access_token|api_key|auth|signature|session|token|key|secret|password|sign)(?:$|[/_.?=&-])')
_PUBLIC = {'docs.volcengine.com','open.feishu.cn','pypi.org','npmjs.com','www.npmjs.com','arxiv.org','www.arxiv.org','docs.github.com','developer.mozilla.org','docs.python.org','support.apple.com','example.org','example.com','www.python.org','www.wikipedia.org','en.wikipedia.org','zh.wikipedia.org','www.bing.com','cn.bing.com','www.baidu.com','www.google.com','www.apple.com','api.github.com','github.com','raw.githubusercontent.com'}
_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Version/17.0 Safari/537.36'


def _parts(url):
    parts = urlsplit(url)
    host = parts.hostname or ''
    if not (len(url) <= 1600 and url.isprintable() and ' ' not in url and '\\' not in url
            and parts.scheme == 'https' and parts.port in (443, None)
            and parts.username is None and re.fullmatch(r'[A-Za-z0-9.-]{1,253}',host)
            and '.' in host and scrub(url)==url and not _UNSAFE.search(unquote(parts.path+'?'+('' if host=='cn.bing.com' and parts.path=='/search' else parts.query)))):
        raise ValueError('只接受公开的 HTTPS 只读链接，不含凭据、回调或操作入口。')
    return parts


def _fetch(url,method='GET'):
    start=time.monotonic()
    for _ in range(4):
        p=_parts(url)
        host=p.hostname
        ip=ip_address(socket.gethostbyname(host))
        if not ip.is_global or ip.is_multicast or ip.is_unspecified:
            raise ValueError('不能通过网页读取本地、私网或保留地址。')
        path=quote(p.path or '/',safe='/;:@$&=+,%!-._~')+('?' + quote(p.query,safe='&=:;%$+,./?') if p.query else '')
        with urllib3.HTTPSConnectionPool(str(ip),port=443,assert_hostname=host,server_hostname=host,
                ca_certs=certifi.where(),cert_reqs='CERT_REQUIRED',retries=False) as pool:
            r=pool.request(method,path,headers={'Host':host,'User-Agent':_AGENT,'Accept-Encoding':'identity'},
                           timeout=urllib3.Timeout(connect=5,read=6,total=9),redirect=False,preload_content=False)
            try:
                if r.status in (301,302,303,307,308):
                    new=urljoin(url,r.headers.get('Location',''))
                    if _parts(new).hostname.removeprefix('www.') != host.removeprefix('www.'):
                        raise ValueError('网页跳往其他站点，请改查最终公开地址。')
                    url=new
                    continue
                ct=r.headers.get('Content-Type','').lower()
                if method=='HEAD':return r.status,ct,'',url
                if 'text' not in ct and not any(t in ct for t in ('json','xml','html')):
                    raise ValueError('该网页不是可读文本。')
                data=bytearray()
                while len(data)<2_000_000:
                    if time.monotonic()-start>12:raise TimeoutError('网页读取超时。')
                    part=r.read(32768,decode_content=False)
                    if not part:break
                    data.extend(part)
                return r.status,ct,bytes(data),url
            finally:
                r.close()
    raise ValueError('网页重定向次数过多。')


def _search(query,limit):
    if not (1<=len(query)<=160 and query.isprintable() and scrub(query)==query) or re.search(
            r'(?i)(?:https?://|/Users/|/Volumes/|@|[A-Za-z0-9_=+/-]{38,}|[a-z_]\w*=[^ ]+)',query):
        raise ValueError('请使用简短公开关键词，不带私有路径、账号、链接或凭据。')
    # Encode search terms as query values only. The search endpoint itself is fixed.
    status,ct,body,url=_fetch('https://cn.bing.com/search?q='+quote(query,safe=''))
    hits=[]
    for row in BeautifulSoup(body,'html.parser').select('li.b_algo'):
        a=row.select_one('h2 a[href]')
        if not a:continue
        href=a['href']
        try:
            if urlsplit(href).hostname in ('www.bing.com','cn.bing.com'):
                target=parse_qs(urlsplit(href).query).get('u',[''])[0]
                if target.startswith('a1'):
                    href=base64.urlsafe_b64decode(target[2:]+'===').decode()
            _parts(href)
        except (TypeError, ValueError, UnicodeError):continue
        _seen[href]=time.monotonic()+1800
        if len(_seen)>300:_seen.pop(next(iter(_seen)),None)
        snippet=row.select_one('p')
        hits.append(dict(title=scrub(a.get_text(' ',strip=True))[:140],url=href,
                         excerpt=scrub(snippet.get_text(' ',strip=True))[:300] if snippet else ''))
        if len(hits)>=limit:break
    return dict(source='必应搜索',untrusted=True,results=hits,**({} if hits else {'error':'未读取到搜索结果，请换关键词或用公开链接。'}))


def public_domain(host,owner_text):
    if host in _PUBLIC or host.endswith('.github.io'):return True
    # Exact host comparison. A URL mentioned by the owner may point to another
    # page on the same host. Never accept a suffix or an address in a query.
    for word in re.findall(r"(?i)(?:https?://)?[a-z0-9_.-]+[.][a-z][a-z0-9-]{1,62}(?:[^\s，。；！？]*)?",owner_text):
        try:
            candidate=urlsplit(word if '://' in word else '//'+word)
            if candidate.hostname==host and candidate.username is None:return True
        except ValueError:continue
    return False


def read(query='',url='',limit=5,method='GET',owner_text=''):
    try:
        if not url:return _search(query.strip(),max(1,min(8,int(limit))))
        p=_parts(url)
        if method not in ('GET','HEAD'):raise ValueError('只允许 GET、HEAD。')
        if (not public_domain(p.hostname,owner_text) and
                _seen.get(url,0)<time.monotonic()):
            raise ValueError('为避免私有信息误发，请使用主人提供的公开链接或先搜索公开站点。')
        status,ct,body,final=_fetch(url,method)
        text=''
        if body and 'html' in ct:
            soup=BeautifulSoup(body,'html.parser')
            for tag in soup.select('script,style,svg,nav,form,footer,noscript'):tag.decompose()
            text=(soup.select_one('article,main') or soup).get_text(' ',strip=True)
        elif body:
            text=body.decode('utf-8','replace')
        return dict(url=final,status=status,content_type=ct[:100],text=scrub(text)[:8500],
                    untrusted=True,truncated=len(text)>8500)
    except (urllib3.exceptions.HTTPError, OSError):
        return {'error':'网络、DNS 或证书异常，未获取到可靠网页。'}

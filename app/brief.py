"""Plain Weixin summaries and conservative splitting for owner messages."""
import re
from privacy import scrub

REFRESH_NOTE='微信通道待刷新，顺手在微信发我任意一个字即可恢复微信强提醒。'

def plain(text):
    # Keep human labels and links without moving file content or Markdown tables into Weixin.
    lines=[]
    for line in scrub(text).splitlines():
        s=line.strip()
        if not s or s.startswith('```') or re.fullmatch(r'\|?[\s:|-]+\|?',s):continue
        s=re.sub(r'^(?:#{1,6}\s+|>\s*|[-*+]\s+)','',s)
        s=re.sub(r'!?\[([^\]\n]*)\]\((https?://[^\s)]+)\)',r'\1 \2',s)
        s=re.sub(r'!?\[([^\]\n]*)\]\([^)\n]+\)',r'\1',s)
        s=s.replace('**','').replace('`','')
        if s.startswith('|') or s.endswith('|'):
            s=' · '.join(t.strip() for t in s.strip('|').split('|') if t.strip())
        if s:lines.append(s)
    return '\n'.join(lines)

def clip(text,limit):
    if len(text)<=limit:return text
    cut=text[:limit-1]
    for sep in ('。！？!?\n','，、；,; '):
        pos=max(cut.rfind(c) for c in sep)
        if pos>=max(1,limit//4):return cut[:pos+1].rstrip()
    return cut.rstrip()+'…'

def preview(title,text,limit=380,with_files=False):
    limit=min(380,max(64,limit))
    title=clip(' '.join(plain(title).split()),min(56,limit//3))
    lines=plain(text).splitlines()
    head='【'+title+'】' if title else '给你整理好了 ✨'
    if lines and title and (title in lines[0] or '早安' in lines[0]) and len(lines)>1:
        head=clip(lines.pop(0),max(16,min(62,limit//3)))
    lines=[s for s in lines if s not in ('今天有时间的事项','待推进','等你拍板') and not re.search(r'(?:(?<![a-zA-Z])[a-zA-Z]:[\\/]|/Users/|/home/|~/Documents/|/Volumes/|^跟踪单|^会话 [a-z0-9-]{12,})',s)]
    tail='正文和附件已发飞书，打开就能看。' if with_files else '完整内容已发飞书。'
    body=clip('\n'.join(lines[:2]),limit-len(head)-len(tail)-2)
    return '\n'.join(s for s in (head,body,tail) if s)

def chunks(text,limit=3700):
    while len(text)>limit:
        cut=max(text.rfind(c,0,limit) for c in ('\n','。','！','？',' '))
        end=cut+1 if cut>=limit//2 else limit
        if text[:end].strip():yield text[:end].strip()
        text=text[end:].lstrip()
    if text:yield text

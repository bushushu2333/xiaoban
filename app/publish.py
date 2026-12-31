"""One reviewed fast-forward of existing commits to the owner's origin. No staging or force."""
import os,re,subprocess,shutil
from pathlib import Path
from privacy import scrub

def _run(root,argv):
    env={k:v for k,v in os.environ.items() if k in ('PATH','HOME','USER','LANG','SystemRoot','APPDATA','LOCALAPPDATA','USERPROFILE','SSH_AUTH_SOCK')}
    env.update(GIT_TERMINAL_PROMPT='0',GIT_OPTIONAL_LOCKS='0',GIT_NO_REPLACE_OBJECTS='1',GH_HOST='github.com',GH_PROMPT_DISABLED='1')
    if 'ls-remote' in argv or 'push' in argv or 'api' in argv:
        from net_read import proxy_env
        env.update(proxy_env('https://github.com'))
    try:
        out=subprocess.run(argv,cwd=root,env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=35)
        if out.returncode:raise ValueError('GitHub 身份、分支或远端状态未通过核对，未自动重试。')
        return out.stdout.decode('utf8','replace').strip()
    except (OSError,subprocess.TimeoutExpired) as exc:
        raise ValueError('未取得 GitHub 回执，请查远端分支，不要重复推送。') from exc

def git(root,*args):
    binary=shutil.which('git')
    if not binary:raise ValueError('未找到 git。')
    return _run(root,[binary,'-c','core.hooksPath='+os.devnull,'-c','core.fsmonitor=false',
                      '-c','push.followTags=false','-c','push.recurseSubmodules=no',
                      '-c','protocol.allow=never','-c','protocol.https.allow=always','-c','protocol.ssh.allow=always',
                      '-c','core.sshCommand=ssh -oBatchMode=yes -oStrictHostKeyChecking=yes',*args])

def remote_head(root,url,ref):
    line=git(root,'ls-remote','--exit-code','--refs',url,ref)
    if not re.fullmatch(r'[a-f0-9]{40,64}\s+'+re.escape(ref),line):raise ValueError('未找到唯一的远端分支。')
    return line.split()[0]

def review(a):
    root=Path(a['cwd']).expanduser()
    if not root.is_absolute() or not root.is_dir() or root.resolve()!=root or not (root/'.git').is_dir() or (root/'.git').is_symlink():
        raise ValueError('请指定本地仓库的真实根目录。')
    if Path(git(root,'rev-parse','--show-toplevel')).resolve()!=root:raise ValueError('仓库目录不匹配。')
    branch=git(root,'symbolic-ref','--short','HEAD')
    if not re.fullmatch(r'[A-Za-z0-9_][\w./-]{0,180}',branch) or a['branch']!=branch:
        raise ValueError('请在要推送的本地分支上核对分支名。')
    if git(root,'status','--porcelain','-uno'):
        raise ValueError('有尚未提交的跟踪文件改动。先整理本地提交，再申请推送。')
    url=git(root,'remote','get-url','--push','--all','origin')
    m=re.fullmatch(r'(?:https://github[.]com/|git@github[.]com:)([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:[.]git)?',url)
    if not m or a['repo'].casefold()!=m[1].casefold():
        raise ValueError('单一 origin 与指定的 GitHub 仓库不符。')
    gh=shutil.which('gh')
    if not gh or _run(root,[gh,'api','user','--jq','.login']).casefold()!=m[1].split('/')[0].casefold():
        raise ValueError('只能申请推送当前 GitHub 本人名下仓库。')
    ref='refs/heads/'+branch
    base=remote_head(root,url,ref)
    head=git(root,'rev-parse','--verify','HEAD^{commit}')
    if head==base:raise ValueError('远端已是相同提交，无需推送。')
    git(root,'merge-base','--is-ancestor',base,head)
    stat=git(root,'-c','core.quotePath=false','diff','--no-ext-diff','--no-textconv','--stat',base,head,'--')
    if not stat or len(stat)>2400 or scrub(stat)!=stat:raise ValueError('变更摘要过长、为空或包含敏感信息。请分批核对。')
    state=dict(cwd=str(root),url=url,repo=m[1],ref=ref,base=base,head=head,stat=stat)
    if a.setdefault('_version',state)!=state:raise ValueError('本地提交、分支或远端发生变化，原确认失效。')
    return f"公开推送到 GitHub {m[1]} · {branch}（仅已提交内容，可能触发 CI）\n{base[:10]} → {head[:10]}\n{stat}"

def send(a):
    # kit.call rechecks the frozen approval before reaching this function.
    v=a['_version'];root=Path(v['cwd'])
    git(root,'push','--porcelain','--no-follow-tags','--recurse-submodules=no',v['url'],v['head']+':'+v['ref'])
    if remote_head(root,v['url'],v['ref'])!=v['head']:raise ValueError('远端最新提交不符，需人工核查。')
    return dict(detail=v['repo']+' · '+a['branch']+' · '+v['head'][:12])

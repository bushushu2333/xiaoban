"""Local readiness hints. A launcher is not proof of a successful model request."""
import json,os,re,threading,time
from pathlib import Path
from platform_compat import IS_WIN,is_owned_by_me
import agy_client
import worker_cli as cli

ROOT=Path(__file__).resolve().parents[1]
HOME=Path.home()
DEFAULT=('zcode','codex','antigravity','openmausbot','claude','opencode')
_LOCK=threading.Lock()
_EXPIRY=0.
_STATE={}
_COOL={}
_PLAN={}
COOLDOWN=300

def settings():
    try:
        d=json.loads((ROOT/'settings.json').read_bytes())
        return d if isinstance(d,dict) else {}
    except (OSError,ValueError):return {}

def order(cfg):
    routes=cfg.get('harness_order')
    if isinstance(routes,list) and len(routes)==len(DEFAULT) and all(k in routes for k in DEFAULT):
        return tuple(routes)
    return DEFAULT

def _file(path):
    try:
        p=Path(path)
        return p.is_file() and p.stat().st_size>0 and is_owned_by_me(p.stat()) and os.access(p,os.R_OK)
    except OSError:return False

def _exe(path):
    return Path(path).is_file() and os.access(path,os.X_OK)

def _probe(cfg):
    plans=_file(cli.CONFIG)
    node=_exe(cli.NODE)
    codex=_exe(cli.CODEX) and _file(HOME/'.codex/auth.json')
    zcode=node and Path(cli.ZCODE).is_file() and (IS_WIN or _exe(ROOT/'app/xb-bash')) and plans
    agy=agy_client.ready()
    roots=[Path(os.environ.get('XDG_CONFIG_HOME') or HOME/'.config')]
    if IS_WIN and os.environ.get('APPDATA'):roots.append(Path(os.environ['APPDATA']))
    oc=_exe(cli.OPENCODE) and plans and any(_file(root/'opencode'/name)
        for root in roots for name in ('opencode.json','opencode.jsonc'))
    import maus_client
    maus,reason=maus_client.ready(cfg)
    return {
        'codex':(codex,'本机命令和登录文件就绪' if codex else '请检查 Codex 安装并重新登录',False),
        'zcode':(zcode,'本机 CLI 与套餐配置可用，侧栏不显示后台任务' if zcode else '请检查 ZCode、Node 和套餐配置',False),
        'antigravity':(agy,'已收到派单心跳' if agy else '请在 Automations 启用小伴派单并运行一次',agy),
        'openmausbot':(maus,reason,maus),
        'claude':(_exe(cli.CLAUDE) and plans,'本机命令与套餐配置可用' if _exe(cli.CLAUDE) and plans else '请检查 Claude Code 安装和套餐配置',False),
        'opencode':(oc,
                    'CLI 与独立套餐可用' if oc else '请检查 OpenCode 安装、本机配置与套餐',False)
    }

def cool(name,reason):
    _COOL[name]=(time.time()+COOLDOWN,reason)

def _plans():
    cfg=settings()
    requested=cfg.get('harness_plans') or cfg.get('plans')
    if not isinstance(requested,list):return cli.PLANS
    return tuple(dict.fromkeys(x for x in requested if isinstance(x,str) and (
        x in cli.PLANS or x.startswith('bigmodel-api-')))) or cli.PLANS

def limit(plan):
    if plan in _plans():_PLAN[plan]=time.time()+COOLDOWN

def plans(name):
    if name not in ('claude','zcode','opencode'):return ('native',)
    return tuple(p for p in _plans() if _PLAN.get(p,0)<=time.time())

def harness_health(*,refresh=False):
    global _STATE,_EXPIRY
    cfg=settings()
    with _LOCK:
        if refresh or time.monotonic()>=_EXPIRY:
            _STATE=_probe(cfg)
            _EXPIRY=time.monotonic()+30
        snapshot=dict(_STATE)
    out={}
    for k in order(cfg):
        ok,reason,visible=snapshot[k]
        until,why=_COOL.get(k,(0,''))
        if ok and not plans(k):
            pending=min(_PLAN.get(p,0) for p in _plans())
            if pending>until:until,why=pending,'套餐均在冷却'
        state='online' if ok else 'offline'
        if ok and until>time.time():
            state='cooldown';reason=why+'，约 '+str(max(1,int(until-time.time())))+' 秒后重试'
        out[k]=dict(status=state,reason=reason,desktop_visible=visible,cooldown_until=int(until) if state=='cooldown' else 0)
    return out

def workspace(job,title):
    base=HOME/'Documents/XiaoBan-Work'
    if base.resolve()!=base:raise ValueError('默认工作目录指向别处，未派单。')
    base.mkdir(mode=0o700,parents=True,exist_ok=True)
    name=re.sub(r'[^\w\u4e00-\u9fff-]+','-',str(title)).strip('-')[:32] or '新任务'
    return base/(time.strftime('%Y%m%d')+'-'+name+'-'+job[:10])

def explain(rows):
    return '没有可安全接单的执行器，未重复派单。\n'+'\n'.join(k+' · '+r['reason'] for k,r in rows.items())

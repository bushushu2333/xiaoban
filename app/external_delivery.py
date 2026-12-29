"""A single consent covers exactly one Feishu message, bound to a verified account and file."""
from pathlib import Path
import hashlib,json,re,subprocess,uuid
import artifacts,feishu_directory as directory
from zz_self_chat import _CLI,_ENV,self_chat_id
from channels import WORK,_pin

def _file(path):
    if not path:return None,None
    p=WORK/Path(path).expanduser()
    if not p.is_file() or p.resolve()!=p:
        raise ValueError('没有找到可直接读取的原文件，请核对路径。')
    try:blob,_=artifacts.inspect(p.parent,p.name,0)
    except Exception as exc:
        raise ValueError('附件未通过检查，请核实类型、归属、内容和大小（不超过 30 MB）。') from exc
    return dict(path=str(p),size=len(blob),sha=hashlib.sha256(blob).hexdigest()),blob

def _binding(a):
    v=a.get('_version')
    if not isinstance(v,dict) or not all(k in v for k in ('owner','target','file','text','uuid')):
        raise ValueError('旧版外发申请没有绑定本人账号，请重新发起。')
    if a['recipient']!=v['target']['recipient'] or a.get('text','')!=v['text']:
        raise ValueError('收件人或正文已变化，原确认失效。')
    return v

def prepare(a):
    if '_version' in a:
        return preview(_binding(a))
    text=a.get('text','')
    if not (text.strip() or a.get('path')) or len(text)>3500:
        raise ValueError('请提供正文或一份附件，正文最多 3500 字。')
    if text and not text.strip():raise ValueError('不能发送空白正文。')
    who=directory.identity()
    target=a['recipient'].strip()
    if not target.startswith(('ou_','oc_')):
        found=directory.search(target,a.get('kind','all'))
        if not found['items']:raise ValueError('没查到该联系人或群聊，请核对名字。')
        if found['ambiguous']:
            raise ValueError('请主人先选一个收件人，尚未外发。'+ '、'.join(x['name'] for x in found['items']))
        target=found['items'][0]['recipient']
    pin,_=_pin()
    if target in (pin['dm'],self_chat_id(),who['openId'],pin['user'],pin['bot']):
        raise ValueError('给主人请用 owner_file 或 owner_message，不能经第三方通道。')
    item=directory.lookup(target,expected_identity=who)
    if a.get('kind','all') not in ('all',item['kind']):raise ValueError('联系人与群聊类型不符。')
    f,_=_file(a.get('path'))
    a['recipient']=target
    a['_version']=dict(owner=who,target=item,file=f,text=text,uuid=str(uuid.uuid4()))
    return preview(a['_version'])

def label(item):
    kind='群聊' if item['kind']=='chat' else '联系人'
    extra=' · '+item['department'] if item.get('department') else ''
    return kind+'「'+item['name']+'」'+extra+(' · 外部' if item.get('external') else '')+'（尾号 '+item['recipient'][-6:]+'）'

def preview(v):
    lines=['用你的飞书本人账号发送给'+label(v['target'])]
    if f:=v['file']:
        lines.append('附件　'+Path(f['path']).name+' · '+str(f['size'])+' 字节')
        lines.append('位置　'+str(Path(f['path']).parent))
    if v['text']:lines+=['正文如下',v['text']]
    return '\n'.join(lines)

def _cli(args,blob=None,*,dry=False):
    try:
        p=subprocess.run([_CLI,'im',*args,'--as','user','--format','json',*(['--dry-run'] if dry else [])],
                         input=blob if blob is not None else b'',capture_output=True,env=_ENV,cwd=Path.home(),timeout=55)
        if p.returncode:
            raise ValueError('飞书未确认请求，请核对登录、权限和目标会话。')
        doc=json.loads(p.stdout)
        if doc.get('identity')!='user' or doc.get('ok') is not True or bool(doc.get('dry_run'))!=dry:
            raise ValueError('飞书未返回预期的本人操作回执。')
        return doc['data']
    except (OSError,KeyError,subprocess.TimeoutExpired,json.JSONDecodeError) as exc:
        raise ValueError('飞书未返回完整回执。') from exc

def _upload(f,blob,*,dry=False):
    payload=json.dumps(dict(file_type='stream',file_name=Path(f['path']).name),ensure_ascii=False)
    return _cli(['files','create','--data',payload,'--file','-'],blob,dry=dry)

def _message(v,key=None,*,dry=False):
    target=v['target']
    args=['+messages-send','--chat-id' if target['kind']=='chat' else '--user-id',target['recipient'],
          '--idempotency-key',v['uuid']]
    text=v['text']
    if key and text:
        # Exact text runs avoid Markdown URL expansion. Attach as a single post, never two sends.
        content={'zh_cn':{'content':[[dict(tag='text',text=text)]]}}
        args+=['--msg-type','post','--content',json.dumps(content,ensure_ascii=False),'--attachment',key]
    elif key:args+=['--file',key]
    else:args+=['--msg-type','text','--content',json.dumps(dict(text=text),ensure_ascii=False)]
    return _cli(args,dry=dry)

def checked(a):
    v=_binding(a)
    f,blob=_file(a.get('path'))
    if f!=v['file']:raise ValueError('附件内容或路径已变化，原确认失效，未上传。')
    actual=directory.lookup(a['recipient'],expected_identity=v['owner'])
    if actual!=v['target']:raise ValueError('飞书收件人信息已变化，原确认失效。')
    return v,blob

def send(a):
    v,blob=checked(a)
    key=None
    if blob:
        key=_upload(v['file'],blob).get('file_key','')
        if not re.fullmatch(r'file_[a-zA-Z0-9_-]+',key):raise ValueError('未取得附件上传凭据，未发消息。')
        if directory.identity()!=v['owner']:raise ValueError('上传后飞书账号发生变化，已停止发送。')
    out=_message(v,key)
    mid=out.get('message_id')
    if not mid or not mid.startswith('om_') or (v['target']['kind']=='chat' and out.get('chat_id')!=a['recipient']):
        raise RuntimeError('飞书发送回执待核实。')
    detail=label(v['target'])+(' · '+Path(v['file']['path']).name if blob else '')
    return dict(recipient=a['recipient'],message_id=mid,detail=detail,identity='user')

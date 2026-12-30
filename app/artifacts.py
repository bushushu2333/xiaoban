"""Verify new artifacts in the contracted workspace before private delivery."""
from pathlib import Path
from io import BytesIO
import os,re,stat,zipfile
from xml.etree import ElementTree
from privacy import scrub
from platform_compat import is_owned_by_me, open_nofollow_ro

TYPES={'pptx','docx','xlsx','pdf','csv','md','txt','png','jpg','jpeg','webp','html','json','svg'}
MAX=30*1024*1024

def relative(root,name):
    if not isinstance(name,str) or not name.strip() or scrub(name)!=name:raise ValueError('交付文件名无效。')
    base=Path(root)
    work_dir=(Path(__file__).resolve().parents[1]/'work').resolve()
    if any(x.startswith('.') for x in base.parts) and not base.is_relative_to(work_dir) and not base.is_relative_to(Path.home()/'.zcode/workspace'):
        raise ValueError('附件不接受隐藏配置目录。')
    p=Path(name).expanduser()
    if not p.is_absolute():p=base/p
    if not p.is_relative_to(base) or any(x.startswith('.') for x in p.relative_to(base).parts):
        raise ValueError('交付附件必须在约定工作目录内。')
    if p.suffix.lower().lstrip('.') not in TYPES or not p.name.isprintable() or re.search('(?i)credential|password|secret|auth[.]json|cookie|session[.]json|id_rsa',p.name):
        raise ValueError('附件类型或名称不安全。')
    return str(p.relative_to(base))

def check(blob,ext):
    if not blob or len(blob)>MAX:raise ValueError('附件为空或超过 30 MB')
    if ext in ('docx','pptx','xlsx'):
        part={'docx':'word/document.xml','pptx':'ppt/presentation.xml','xlsx':'xl/workbook.xml'}[ext]
        with zipfile.ZipFile(BytesIO(blob)) as f:
            if len(f.filelist)>5000 or sum(z.file_size for z in f.filelist)>200*1024**2 or f.testzip():
                raise ValueError('Office 压缩包异常')
            ElementTree.fromstring(f.read(part))
            if ext=='pptx':
                pages=[x for x in f.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',x)]
                if not pages:raise ValueError('幻灯片为空')
                for page in pages:ElementTree.fromstring(f.read(page))
                return f'{len(pages)} 页，幻灯片结构校验通过'
        return 'Office 文件结构校验通过'
    if ext=='pdf' and (not blob.startswith(b'%PDF-') or b'%%EOF' not in blob[-2048:]):raise ValueError('PDF 不完整')
    if ext in ('txt','csv','md','json','html','svg'):
        text=blob.decode('utf-8-sig')
        if not text.strip() or scrub(text)!=text:raise ValueError('正文为空或含凭据')
        return '已读正文 '+scrub(' '.join(text.split()))[:360]
    if ext in ('png','jpg','jpeg','webp'):
        from PIL import Image
        with Image.open(BytesIO(blob)) as im:im.verify()
    return '文件已读取'

def inspect(root,name,after):
    root=Path(root)
    p=root/relative(root,name)
    if p.resolve(strict=True)!=p or p.is_symlink():raise ValueError('无法核对真实产物路径')
    with open_nofollow_ro(p) as f:
        st=os.fstat(f.fileno())
        if (not stat.S_ISREG(st.st_mode) or not is_owned_by_me(st) or st.st_nlink!=1
            or st.st_mtime<after or st.st_size>MAX):raise ValueError('没有找到本轮可验证产物')
        blob=f.read(MAX+1)
        if st.st_mtime_ns!=os.fstat(f.fileno()).st_mtime_ns:raise ValueError('产物仍在变化')
    return blob,check(blob,p.suffix.lower()[1:])

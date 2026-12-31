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

def _totals(book):
    """Check straightforward SUMs with cached numbers. Never run embedded code or external links."""
    import math,bisect
    checked=0
    for fname in book.namelist():
        if not re.fullmatch(r'xl/worksheets/[^/]+[.]xml',fname):continue
        cols={};budget=750000
        with book.open(fname) as sheet:
            for _,cell in ElementTree.iterparse(sheet):
                tag=cell.tag.rsplit('}',1)[-1]
                if tag=='row':cell.clear()
                if tag!='c':continue
                budget-=1
                if budget<0:break
                address=cell.get('r','')
                pos=re.fullmatch(r'([A-Z]{1,3})([0-9]+)',address)
                if not pos:continue
                col,no=pos[1],int(pos[2])
                indices,values=cols.setdefault(col,([],[]))
                if indices and no<=indices[-1]:break
                value=cell.findtext('{*}v')
                formula=cell.findtext('{*}f')
                if cell.get('t')=='e' and formula:raise ValueError(f'表格 {address} 的公式返回错误，请重新核对')
                if cell.get('t','n')!='n':num=0.
                elif not value:num=None if formula or cell.find('{*}f') is not None else 0.
                else:
                    try:num=float(value)
                    except ValueError:num=None
                if formula and num is not None:
                    m=re.fullmatch(r'SUM\(\$?([A-Z]{1,3})\$?([0-9]+):\$?\1\$?([0-9]+)\)',formula.strip(),re.I)
                    if m and m[1].upper()==col and int(m[2])<=int(m[3])<no:
                        start=bisect.bisect_left(indices,int(m[2]))
                        stop=bisect.bisect_right(indices,int(m[3]))
                        budget-=stop-start
                        if budget<0:break
                        part=values[start:stop]
                        if None not in part:
                            if not math.isclose(math.fsum(part),num,rel_tol=1e-9,abs_tol=1e-6):
                                raise ValueError(f'表格 {address} 的合计与明细不符，请重新计算并核对末行')
                            checked+=1
                indices.append(no);values.append(num)
                cell.clear()
    return checked

def check(blob,ext,*,verify_totals=False):
    if not blob or len(blob)>MAX:raise ValueError('附件为空或超过 30 MB')
    if ext in ('docx','pptx','xlsx'):
        part={'docx':'word/document.xml','pptx':'ppt/presentation.xml','xlsx':'xl/workbook.xml'}[ext]
        with zipfile.ZipFile(BytesIO(blob)) as f:
            if len(f.filelist)>5000 or sum(z.file_size for z in f.filelist)>200*1024**2 or f.testzip():
                raise ValueError('Office 压缩包异常')
            ElementTree.fromstring(f.read(part))
            if ext=='xlsx' and verify_totals:
                count=_totals(f)
                if count:return f'文件结构与 {count} 处合计核对通过'
            if ext=='pptx':
                pages=[x for x in f.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml',x)]
                if not pages:raise ValueError('幻灯片为空')
                for page in pages:ElementTree.fromstring(f.read(page))
                return f'{len(pages)} 页，幻灯片结构校验通过'
        return 'Office 文件结构校验通过'
    if ext=='pdf' and (not blob.startswith(b'%PDF-') or b'%%EOF' not in blob[-2048:]):raise ValueError('PDF 不完整')
    if ext in ('txt','csv','md','json','html','svg'):
        try:text=blob.decode('utf-8-sig')
        except UnicodeDecodeError:raise ValueError('正文不是可读的 UTF-8 文本') from None
        if not text.strip():raise ValueError('正文为空')
        filtered=scrub(text)
        if filtered!=text:
            first=next((i for i,(a,b) in enumerate(zip(text,filtered)) if a!=b),min(len(text),len(filtered)))
            line=text.count('\n',0,first)+1
            raise ValueError(f'正文第 {line} 行疑似含凭据')
        return '已读正文 '+scrub(' '.join(text.split()))[:360]
    if ext in ('png','jpg','jpeg','webp'):
        from PIL import Image
        with Image.open(BytesIO(blob)) as im:im.verify()
    return '文件已读取'

def inspect(root,name,after):
    root=Path(root)
    p=root/relative(root,name)
    if not p.exists():raise ValueError('未找到约定的附件')
    if p.resolve(strict=True)!=p or p.is_symlink():raise ValueError('无法核对真实产物路径')
    with open_nofollow_ro(p) as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or not is_owned_by_me(st) or st.st_nlink!=1:
            raise ValueError('文件归属、类型或链接不符合交付要求')
        if st.st_mtime<after:raise ValueError('文件未在本轮更新')
        if st.st_size>MAX:raise ValueError('文件超过 30 MB')
        blob=f.read(MAX+1)
        if st.st_mtime_ns!=os.fstat(f.fileno()).st_mtime_ns:raise ValueError('产物仍在变化')
    try:return blob,check(blob,p.suffix.lower()[1:],verify_totals=after>0)
    except (zipfile.BadZipFile,KeyError,ElementTree.ParseError,RuntimeError):
        raise ValueError('Office 文档损坏、加密或结构不完整') from None
    except OSError:
        raise ValueError('文件内容损坏或格式无法读取') from None

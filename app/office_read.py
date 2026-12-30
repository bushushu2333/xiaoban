"""Document text extraction runs only in the offline read sandbox."""
import io, json, sys, subprocess, zipfile, unicodedata, xml.etree.ElementTree as ET
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from privacy import scrub
N=4200
def _norm(s):return unicodedata.normalize("NFKC",s).casefold()
def _err(code):return {"error":code}
def _office(b, ext):
    chunks = []
    left = 16 * 1024 * 1024
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        def xml(name):
            nonlocal left
            info = z.getinfo(name)
            if info.file_size > left:
                raise ValueError()
            left -= info.file_size
            raw = z.read(info)
            if b"\x00" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise ValueError()
            return ET.fromstring(raw)
        def contents(el):
            return "".join(t.text or "" for t in el.findall(".//{*}t"))
        if len(z.filelist) > 4000:
            raise ValueError()
        if ext == "docx":
            return "\n".join(contents(p) for p in xml("word/document.xml").findall(".//{*}p"))
        if ext == "pptx":
            for i in range(1, 81):
                path = f"ppt/slides/slide{i}.xml"
                if path in z.namelist():
                    chunks.extend(contents(p) for p in xml(path).findall(".//{*}p"))
            return "\n".join(chunks)
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = [contents(si)[:2000] for si in xml("xl/sharedStrings.xml").findall("{*}si")]
        remaining = 400000
        for i in range(1, 21):
            path = f"xl/worksheets/sheet{i}.xml"
            if path not in z.namelist():
                continue
            chunks.append(f"表 {i}")
            for row in xml(path).findall(".//{*}row"):
                values = []
                for c in row.findall("{*}c"):
                    t = c.get("t")
                    v = contents(c) if t == "inlineStr" else c.findtext("{*}v", "")
                    if t == "s":
                        v = shared[int(v)] if v.isdigit() and int(v) < len(shared) else ""
                    values.append(v[:2000])
                    remaining -= len(values[-1]) + 1
                    if remaining <= 0:
                        break
                chunks.append(" | ".join(values))
                if remaining <= 0:
                    return "\n".join(chunks)
    return "\n".join(chunks)


def _extract(b, ext, query, offset):
    if ext in {"docx", "xlsx", "pptx"}:
        raw = _office(b, ext)
    elif ext == "pdf":
        import shutil
        pdftotext = shutil.which("pdftotext") or "/opt/homebrew/bin/pdftotext"
        if Path(pdftotext).is_file():
            raw = subprocess.run([pdftotext, "-q", "-l", "60", "-", "-"],
                                 input=b, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=2.2, check=True).stdout.decode("utf8", "replace")
        else:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(b))
            raw = "\n".join((page.extract_text() or "") for page in reader.pages[:60])
    else:
        if len(b) > 4*1024*1024 or b"\x00" in b:
            return _err("unsupported_text")
        try:
            raw = b.decode("utf-8-sig")
        except UnicodeError:
            raw = b.decode("gb18030")
    if not raw.strip():
        return _err("no_text")
    lines = [" ".join(s.split()) for s in scrub(raw[:400000]).splitlines() if s.strip()]
    text = "\n".join(lines)
    if query:
        term = _norm(query)
        matches = []
        for num, line in enumerate(lines, 1):
            pos = _norm(line).find(term)
            if pos >= 0:
                matches.append(f"{num} · " + line[max(0,pos-100):pos+len(term)+160])
        text = "\n".join(matches)
    nxt = offset + N if len(text) > offset + N else None
    return dict(ok=True, text=text[offset:offset+N], offset=offset, next_offset=nxt,
                truncated=bool(nxt or len(raw)>400000), untrusted=True,
                scope={"pdf":"前60页文本层","xlsx":"前20张表","pptx":"前80页"}.get(ext,"正文") + "，最多40万字")



if __name__=="__main__":
    path = Path(sys.argv[1])
    with path.open('rb') as f:
        b=f.read(24*1024*1024+1)
    if len(b)>24*1024*1024:raise ValueError("文档超过 24MB")
    print(json.dumps(_extract(b,path.suffix[1:].lower(),sys.argv[2],int(sys.argv[3])),ensure_ascii=False))

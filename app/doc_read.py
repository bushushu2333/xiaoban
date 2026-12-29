"""Read-only tenant-scoped document excerpts."""
from privacy import scrub
import json
import re

_API = "https://open.feishu.cn/open-apis"
_TOKEN = re.compile(r"[A-Za-z0-9]{12,64}")
_URL = re.compile(
    r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.feishu\.cn/"
    r"(docx|wiki)/([A-Za-z0-9]{12,64})/?(?:[?#][^\s]+)?"
)

_LIMIT = 2 * 1024 * 1024


def _fetch(client, headers, path, params=None):
    with client.get(_API+path, headers=headers, params=params, timeout=(5, 10),
                    allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError()
        body = bytearray()
        for chunk in response.iter_content(chunk_size=16384):
            if len(body)+len(chunk) > _LIMIT:
                raise ValueError()
            body.extend(chunk)
        obj = json.loads(body)
        if obj.get("code") != 0:
            raise ValueError()
        return obj["data"]



def _extract(text,query):
    lines=scrub(text).splitlines()
    match=[x for x in lines if query.casefold() in x.casefold()]
    body="\n".join(match)
    return dict(ok=True, excerpt=body[:9000], truncated=len(body)>9000, untrusted=True)

def read(url, query=""):
    m = _URL.fullmatch(url) if isinstance(url, str) and len(url) <= 320 else None
    if not m or not isinstance(query, str) or len(query) > 80 or (query and not query.isprintable()):
        return {"ok": False, "error": "仅支持直接提供的飞书 docx 或 wiki 文档链接及短关键词。"}
    kind, token = m.groups()
    try:
        import requests
        from channels import feishu_headers
        with requests.Session() as client:
            client.trust_env = False
            headers = feishu_headers()
            if kind == "wiki":
                node = _fetch(client, headers, "/wiki/v2/spaces/get_node",
                              {"token": token, "obj_type": "wiki"})["node"]
                if node["obj_type"] != "docx" or not _TOKEN.fullmatch(node["obj_token"]):
                    return {"ok": False, "error": "该知识库节点不是可读取的新版文档。"}
                token = node["obj_token"]
            content = _fetch(client, headers, "/docx/v1/documents/"+token+"/raw_content")["content"]
        return _extract(content, query)
    except Exception:
        return {"ok": False, "error": "未能读取文档，请核对机器人的访问权限、文档大小和网络。"}

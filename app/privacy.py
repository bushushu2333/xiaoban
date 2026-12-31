"""Only replace credentials, never names, URLs, or the rest of the line."""
import re
_PEM = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----.*?(?:-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\Z)", re.S)
# A second scrub may see JSON-escaped quotes. Preserve both delimiters so JSON stays valid.
_KEY = re.compile(r"""(?ix)
    (?<![a-z0-9_-])(?:sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9_]{12,}|github_pat_[a-z0-9_]{12,}|xox[baprs]-[a-z0-9-]{12,}|AKIA[A-Z0-9]{16})
    |(?<![a-z0-9_-])Bearer\s+[a-z0-9._~+/=-]{4,}
    |\beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}\.[a-z0-9_-]+
    |(?P<field>(?<![a-z0-9])(?:[a-z0-9_]+_)?(?:[a-z][a-z0-9_]*_key|api[_-]?key|app[_-]?secret|secret[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|token|client_secret|private_key|(?:密码|验证码|密钥)(?=[ \t]*[=:：][ \t]*(?:\\?["'\x60])?[a-z0-9._~+/=-]{4,}))(?:\\?["'])?[ \t]*[=:：]
        (?![ \t]*(?:\\?["'\x60])?(?:(?:https?|ftp|file)://|mailto:|docs\.|example(?:$|[\s."'，。])|\[[^\]\n]+\]\(|[\u3400-\u9fff]+(?:$|[\s"'，。；、])))
        [ \t]*(?:\\?["'\x60])?)(?:(?!\\["'])[^\s"'&<>，。;,}])+
    |(?P<url>https?://[^/\s:@]+:)[^@\s/]+(?=@)
""")
_INLINE=re.compile(r'(?i)(`)(?=[^`\n]{8,128}`)(?=[^`\n]*[a-z])(?=[^`\n]*[0-9])(?=[^`\n]*[!@#$%^&*])[^\s`/]+`(?=[^\n]{0,65}(?:密码|口令|password|passphrase))')
def scrub(text):
    text=_INLINE.sub('〔凭据已隐藏〕',str(text))
    return _KEY.sub(lambda m: (m['field'] or m['url'] or '')+'〔凭据已隐藏〕', _PEM.sub('〔私钥已隐藏〕',str(text)))

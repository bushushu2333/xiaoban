"""Load subscription credentials from the owner's ZCode config without copying them to disk."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_config import private_read

CONFIG = Path.home() / '.zcode/v2/provider_config.json'
BIG = 'https://open.bigmodel.cn/api/anthropic'
CODING = 'https://open.bigmodel.cn/api/coding/paas/v4'
KIMI = 'https://api.kimi.com/coding'
KIMI_OPENAI = 'https://api.kimi.com/coding/v1'
PLANS = {'bigmodel-api': 'ZZ_BIGMODEL_PRIMARY', 'bigmodel-api-2': 'ZZ_BIGMODEL_SECOND', 'kimi': 'ZZ_KIMI_CODING'}


def get_plan(name):
    is_bigmodel = name == 'bigmodel-api' or str(name).startswith('bigmodel-api-')
    if name != 'kimi' and not is_bigmodel:
        raise ValueError('未知套餐')
    rules = json.loads(private_read(CONFIG).decode('utf-8'))['config']['providerConfigRules']['providerRules']
    if name == 'kimi':
        matches = [
            r
            for r in rules
            if r['config'].get('api', {}).get('baseUrl', '').rstrip('/') == KIMI
            and 'k3' in r['config'].get('modelOrder', [])
        ]
        url, openai_url, model = KIMI, KIMI_OPENAI, 'k3'
    else:
        matches = [
            r
            for r in rules
            if r.get('providerId') == name
            and r.get('templateId') == 'bigmodel-api'
            and r['config'].get('access', {}).get('type') == 'zhipu-coding-plan-api-key'
        ]
        url, openai_url = BIG, CODING
        model = 'GLM-5.4'
    if len(matches) != 1:
        raise ValueError('没有唯一匹配的 ZCode 套餐')
    entry = matches[0]
    if is_bigmodel:
        order = entry['config'].get('modelOrder') or []
        if order and 'GLM-5.4' not in order:
            model = order[0]
    key = entry['config']['access']['apiKey']
    if not key or not isinstance(key, str) or not key.isascii() or not key.isprintable() or ' ' in key:
        raise ValueError('套餐凭据不可用')
    return dict(provider_id=entry['providerId'], model=model, base_url=url, openai_url=openai_url, api_key=key)

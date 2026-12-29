"""Load subscription credentials from the owner's ZCode config without copying them to disk."""
import json, os, sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from private_config import private_read

CONFIG=Path.home()/'.zcode/v2/provider_config.json'
BIG='https://open.bigmodel.cn/api/anthropic'
CODING='https://open.bigmodel.cn/api/coding/paas/v4'
KIMI='https://api.kimi.com/coding'
PLANS={'bigmodel-api':'ZZ_BIGMODEL_PRIMARY','bigmodel-api-2':'ZZ_BIGMODEL_SECOND','kimi':'ZZ_KIMI_CODING'}


def get_plan(name):
    if name not in PLANS:raise ValueError('未知套餐')
    rules=json.loads(private_read(CONFIG))['config']['providerConfigRules']['providerRules']
    if name=='kimi':
        matches=[r for r in rules if r['config'].get('api',{}).get('baseUrl','').rstrip('/')==KIMI
                 and 'k3' in r['config'].get('modelOrder',[])]
        url,model=KIMI,'k3'
    else:
        matches=[r for r in rules if r['providerId']==name and r.get('templateId')=='bigmodel-api'
                 and r['config']['access']['type']=='zhipu-coding-plan-api-key']
        url,model=BIG,'GLM-5.4'
    if len(matches)!=1:raise ValueError('没有唯一匹配的 ZCode 套餐')
    entry=matches[0]
    key=entry['config']['access']['apiKey']
    if not key or not isinstance(key,str) or not key.isascii() or not key.isprintable() or ' ' in key:
        raise ValueError('套餐凭据不可用')
    return dict(provider_id=entry['providerId'],model=model,base_url=url,api_key=key)

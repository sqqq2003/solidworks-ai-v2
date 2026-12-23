"""Read Magpie loopback settings; credentials remain in memory only."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tomllib
import urllib.request
import urllib.error
from .client import AIConfig, AssistantError, NoRedirect


_SELECTION_NOTES={}

def selection_note(config):
    return _SELECTION_NOTES.get((config.normalized_base(),config.model),'')

def read_magpie_config(path=None, *, model=None):
    path=Path(path) if path else Path.home()/'.codex/config.toml'
    try:
        data=tomllib.loads(path.read_text(encoding='utf-8-sig'))
        provider=data['model_providers']['magpie']
        if not isinstance(provider,dict):raise ValueError()
        protocol=provider.get('wire_api','responses')
        base_url=provider['base_url']
        if not isinstance(protocol,str) or not isinstance(base_url,str):raise ValueError()
        key=provider.get('experimental_bearer_token',provider.get('api_key',''))
        if not isinstance(key,str):raise ValueError()
        if not key and provider.get('env_key'):
            if not isinstance(provider['env_key'],str):raise ValueError()
            key=os.environ.get(provider['env_key'],'')
        config=AIConfig(model=model or data.get('model',''),api_key=key,
                        base_url=base_url,protocol=protocol,timeout_seconds=45,
                        max_output_tokens=1024,enable_tools=True)
        config.validate()
        if not config.is_local():raise AssistantError('Magpie 自动接入只接受本机回环服务。')
        return config
    except (OSError,ValueError,TypeError,KeyError):
        raise AssistantError('未找到有效的本机 Magpie 配置，请先在 Magpie 中开启本地服务。') from None


def model_catalog(config, *, opener=None):
    if not config.is_local():raise AssistantError('Magpie 模型发现只接受本机回环服务。')
    headers={}
    if config.api_key:headers['Authorization']='Bearer '+config.api_key
    request=urllib.request.Request(config.normalized_base()+'/models',headers=headers)
    try:
        client=opener or urllib.request.build_opener(NoRedirect())
        with client.open(request,timeout=5) as response:
            raw=response.read(1048577)
            if len(raw)>1048576:raise ValueError()
            data=json.loads(raw.decode('utf-8'))
        rows=data['data']
        if not isinstance(rows,list):raise ValueError()
        valid_rows=tuple(r for r in rows if isinstance(r,dict) and isinstance(r.get('id'),str)
                         and 0<len(r['id'])<=200 and r['id'].strip()
                         and not any(ord(c)<32 or ord(c)==127 for c in r['id']))
        if not valid_rows:raise ValueError()
        return valid_rows
    except urllib.error.HTTPError as exc:
        messages={401:'Magpie 认证失败，请检查本机服务令牌。',
                  403:'Magpie 拒绝访问，请检查模型列表访问权限。',
                  429:'Magpie 模型列表请求被限流，请稍后重试。'}
        message=messages.get(exc.code,'Magpie 模型列表服务暂不可用，请检查代理路由后重试。')
        exc.close()
        raise AssistantError(message) from None
    except (OSError,ValueError,TypeError,KeyError,urllib.error.URLError):
        raise AssistantError('无法读取 Magpie 模型列表，请检查本机服务、认证和代理路由。') from None


def available_models(config, *, opener=None):
    return tuple(dict.fromkeys(row['id'] for row in model_catalog(config,opener=opener)))

_NON_TEXT_TYPES={'image','audio','music','video','embedding','rerank','tts','stt'}

def text_chat_model(row):
    kind=row.get('type')
    if isinstance(kind,str) and kind.strip().lower() in _NON_TEXT_TYPES:return False
    if 'modalities' not in row:return True
    modalities=row.get('modalities')
    outputs=modalities.get('output') if isinstance(modalities,dict) else modalities
    if outputs is None:return True
    return isinstance(outputs,list) and bool(outputs) and all(output=='text' for output in outputs)


def free_text_model(row):
    # Only explicit zero input/output pricing, never infer free from names.
    from decimal import Decimal,InvalidOperation
    if not text_chat_model(row):return False
    pricing=row.get('pricing');modalities=row.get('modalities',{})
    outputs=modalities.get('output',[]) if isinstance(modalities,dict) else modalities
    if not isinstance(outputs,list) or not outputs or any(output!='text' for output in outputs):return False
    if not isinstance(pricing,dict):return False
    try:return all(Decimal(str(pricing[k])).is_finite() and Decimal(str(pricing[k]))==0 for k in ('prompt','completion'))
    except (KeyError,InvalidOperation,TypeError,ValueError):return False


def load_magpie_config(path=None, *, model=None, opener=None):
    config=read_magpie_config(path,model=model)
    rows=model_catalog(config,opener=opener);models=tuple(dict.fromkeys(row['id'] for row in rows))
    free=tuple(dict.fromkeys(row['id'] for row in rows if free_text_model(row)))
    text_models=tuple(dict.fromkeys(row['id'] for row in rows if text_chat_model(row)))
    if model and model not in models:raise AssistantError('指定模型不在 Magpie 当前可用列表中。')
    if model and model not in text_models:raise AssistantError('指定模型不支持当前文字对话，请选择文字输出模型。')
    if not model and not free and not text_models:raise AssistantError('Magpie 当前没有可用于文字对话的模型。')
    selected=(model if model else (free[0] if free else (config.model if config.model in text_models else next((m for m in ('auto/glm-5.3-flash','auto/glm-5.2') if m in text_models),text_models[0]))))
    _SELECTION_NOTES[(config.normalized_base(),selected)]=('当前模型由 Magpie 标价为零，实际额度以渠道为准。' if selected in free else '当前模型未确认免费，费用与额度请在 Magpie 核对。')
    return replace(config,model=selected)

"""Read Magpie loopback settings; credentials remain in memory only."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tomllib
import urllib.request
import urllib.error
from .client import AIConfig, AssistantError, NoRedirect


def read_magpie_config(path=None, *, model=None):
    path=Path(path) if path else Path.home()/'.codex/config.toml'
    try:
        data=tomllib.loads(path.read_text(encoding='utf-8-sig'))
        provider=data['model_providers']['magpie']
        if not isinstance(provider,dict):raise ValueError()
        protocol=provider.get('wire_api','responses')
        key=provider.get('experimental_bearer_token',provider.get('api_key',''))
        if not key and provider.get('env_key'):key=os.environ.get(provider['env_key'],'')
        config=AIConfig(model=model or data.get('model',''),api_key=key,
                        base_url=provider['base_url'],protocol=protocol,timeout_seconds=45,
                        max_output_tokens=1024,enable_tools=True)
        config.validate()
        if not config.is_local():raise AssistantError('Magpie 自动接入只接受本机回环服务。')
        return config
    except (OSError,ValueError,TypeError,KeyError):
        raise AssistantError('未找到有效的本机 Magpie 配置，请先在 Magpie 中开启本地服务。') from None


def available_models(config, *, opener=None):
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
        models=[r['id'] for r in rows if isinstance(r,dict) and isinstance(r.get('id'),str) and 0<len(r['id'])<=200]
        if not models:raise ValueError()
        return tuple(dict.fromkeys(models))
    except (OSError,ValueError,TypeError,KeyError,urllib.error.URLError):
        raise AssistantError('无法读取 Magpie 模型列表，请检查本机服务、认证和代理路由。') from None


def load_magpie_config(path=None, *, model=None, opener=None):
    config=read_magpie_config(path,model=model)
    models=available_models(config,opener=opener)
    if model and model not in models:raise AssistantError('指定模型不在 Magpie 当前可用列表中。')
    selected=config.model if config.model in models else next((m for m in ('auto/glm-5.3-flash','auto/glm-5.2') if m in models),models[0])
    return replace(config,model=selected)

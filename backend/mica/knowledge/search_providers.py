"""公开检索提供方边界；配置、凭据与结果统一，Tavily 资源池保持独立。"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit

import httpx

from .budgets import DAILY_DEFAULTS, validate_limit
from .workspace import WorkspaceError, _id, _json, _now

OPTIONS = [
    {"id": "tavily", "label": "Tavily", "endpoint_editable": True},
    {"id": "brave", "label": "Brave Search", "endpoint_editable": False},
    {"id": "searxng", "label": "SearXNG", "endpoint_editable": True},
]
DEFAULTS = {
    "tavily": {"endpoint": "https://api.tavily.com/search", "api_key_env": ""},
    "brave": {"endpoint": "https://api.search.brave.com/res/v1/web/search", "api_key_env": "BRAVE_SEARCH_API_KEY"},
    "searxng": {"endpoint": "", "api_key_env": ""},
}
SEARCH_PARAMETERS = {
    "default_results": (5, 1, 10, "普通搜索每次结果数"),  # 召回与噪声的权衡
    "http_timeout_seconds": (20, 1, 120, "单次搜索请求超时（秒）"),  # 取决于用户网络与自建 SearXNG 速度
}
# 内部常量：由用途决定，用户无需判断
INTERNAL_PARAMETERS = {
    "source_results": 8, "deep_results": 6,  # 知识源搜索与专题深挖的结果数
    "tavily_days": 7, "deep_tavily_days": 30,  # 常规取新、深挖取广的时间窗
    "read_timeout_seconds": 25,  # Brave / SearXNG 响应读取时限
}
_RESULT_PARAMETERS = {"source": "source_results", "deep": "deep_results"}


def _parameter_patch(value):
    if not isinstance(value, dict) or value.keys() - SEARCH_PARAMETERS.keys() - INTERNAL_PARAMETERS.keys():
        raise WorkspaceError("搜索运行参数格式无效", 422)
    value = {name: number for name, number in value.items() if name in SEARCH_PARAMETERS}
    for name, number in value.items():
        _, minimum, maximum, label = SEARCH_PARAMETERS[name]
        if type(number) is not int or not minimum <= number <= maximum:
            raise WorkspaceError(f"{label}须为 {minimum} 至 {maximum} 的整数", 422)
    return value


def normalize(raw):
    if not isinstance(raw, dict) or type(raw.get('version', 1)) is not int or raw.get('version', 1) not in (1, 2):
        raise WorkspaceError('搜索配置版本不受当前程序支持', 409)
    providers = {name: {**default, **((raw.get("providers") or {}).get(name) or {})} for name, default in DEFAULTS.items()}
    # v1 只有一个 endpoint，确定属于当时选中的服务，不覆盖其他提供方。
    old_provider = raw.get("provider", "tavily")
    if old_provider == 'disabled':
        raw = {**raw, 'provider': 'tavily', 'enabled': False, 'version': 2}
    elif old_provider == 'custom_https':
        raw = {**raw, 'provider': 'tavily', 'legacy_provider': old_provider,
               'legacy_endpoint': raw.get('endpoint', '')}
    elif old_provider not in DEFAULTS:
        raw = {**raw, 'legacy_provider': old_provider, 'legacy_endpoint': raw.get('endpoint', '')}
    if not raw.get("providers") and old_provider in ("tavily", "disabled", "custom_https"):
        providers["tavily"]["endpoint"] = raw.get("endpoint") or DEFAULTS["tavily"]["endpoint"]
        providers["tavily"]["api_key_env"] = raw.get("api_key_env") or ""
    parameters = {name: field[0] for name, field in SEARCH_PARAMETERS.items()}
    parameters.update(_parameter_patch(raw.get("parameters", {})))
    parameters.update(INTERNAL_PARAMETERS)
    return {**raw, "providers": providers, "parameters": parameters}


def source_search_enabled(raw):
    """旧来源沿用v1隐式启用；明确disabled或v2停止开关必须生效。"""
    return raw.get('provider') != 'disabled' and (bool(raw.get('enabled')) or raw.get('version', 1) < 2)


def endpoint_for(provider, value):
    if not isinstance(value, str):
        raise WorkspaceError("搜索地址应为文本", 422)
    endpoint = value.strip()
    if not endpoint:
        if provider == "searxng":
            return ""
        raise WorkspaceError("请填写搜索接口地址", 422)
    try:
        parts = urlsplit(endpoint)
        _ = parts.port
    except ValueError as exc:
        raise WorkspaceError("搜索接口地址或端口无效", 422) from exc
    if any(character.isspace() for character in endpoint):
        raise WorkspaceError("搜索接口地址不能包含空白字符", 422)
    loopback = parts.hostname == "localhost"
    try:
        loopback = loopback or ipaddress.ip_address(parts.hostname or "").is_loopback
    except ValueError:
        pass
    if (not parts.hostname or parts.username or parts.password or parts.query or parts.fragment
            or (parts.scheme != "https" and not (provider == "searxng" and parts.scheme == "http" and loopback))):
        raise WorkspaceError("搜索接口须为无凭据/查询参数的 HTTPS 地址；SearXNG 可显式使用本机环回 HTTP", 422)
    if provider == "brave":
        official = urlsplit(DEFAULTS["brave"]["endpoint"])
        if (parts.scheme != official.scheme or parts.hostname != official.hostname
                or parts.port not in (None, 443) or parts.path != official.path):
            raise WorkspaceError("Brave Search 使用固定官方接口，禁止向其他地址发送订阅令牌", 422)
        endpoint = DEFAULTS["brave"]["endpoint"]
    if provider == "searxng":
        path = parts.path.rstrip('/')
        if not path.endswith('/search'):
            path += '/search'
        endpoint = urlunsplit((parts.scheme, parts.netloc, path, '', ''))
    return endpoint


class SearchProviders:
    def __init__(self, settings):
        self.settings = settings

    def raw(self):
        with self.settings.workspace.connection() as db:
            row = db.execute("SELECT value,revision_id,updated_at FROM workspace_settings WHERE key='search'").fetchone()
        return normalize(json.loads(row['value'])), row

    def key(self, provider, config):
        self.settings._load_env_file()
        env = config.get('api_key_env') or ''
        return os.environ.get(env, '').strip() if env else self.settings._read_secrets().get(f'search_{provider}_api_key', '').strip()

    def view(self):
        config, row = self.raw()
        pool = self.settings.get_tavily_pool_status()
        providers = {}
        for name, value in config['providers'].items():
            providers[name] = {'endpoint': value['endpoint'], 'api_key_env': value.get('api_key_env') or '',
                               'api_key_configured': pool['total_keys'] > 0 if name == 'tavily' else bool(self.key(name, value))}
        selected = config.get('provider', 'tavily')
        projection = providers.get(selected, {'endpoint': config.get('endpoint', ''), 'api_key_env': '', 'api_key_configured': False})
        value = {'version': config.get('version', 1), 'enabled': bool(config.get('enabled')),
                 'provider': selected, **projection, 'public_terms_only': True,
                 'daily_search_cap': config.get('daily_search_cap', DAILY_DEFAULTS['search']), 'providers': providers,
                 'options': OPTIONS, 'tavily_pool': pool, 'parameters': config['parameters'],
                 'parameter_fields': [
                     {'key': key, 'min': low, 'max': high, 'label': label}
                     for key, (_, low, high, label) in SEARCH_PARAMETERS.items()
                 ],
                 'legacy_provider': config.get('legacy_provider'),
                 'legacy_source_compatibility': config.get('version', 1) < 2 and not config.get('enabled', False)}
        return {'key': 'search', 'value': value, 'revision_id': row['revision_id'], 'updated_at': row['updated_at']}

    def update(self, body):
        config, _ = self.raw()
        provider = body.get('provider', config.get('provider', 'tavily'))
        if provider == 'disabled':
            provider = config.get('provider', 'tavily')
            body = {key: value for key, value in body.items() if key in ('revision_id', 'daily_search_cap', 'parameters')}
            body['enabled'] = False
        if provider == 'custom_https':
            provider = 'tavily'
        if not isinstance(provider, str) or provider not in DEFAULTS:
            raise WorkspaceError('请选择 Tavily、Brave Search 或 SearXNG', 422)
        enabled = body.get('enabled', config.get('enabled', False))
        if type(enabled) is not bool:
            raise WorkspaceError('搜索开关须为布尔值', 422)
        if 'daily_search_cap' in body:
            validate_limit('search', body['daily_search_cap'])
        parameter_patch = _parameter_patch(body.get('parameters', {}))
        selected = dict(config['providers'][provider])
        selected['endpoint'] = endpoint_for(provider, body.get('endpoint', selected['endpoint']))
        if enabled and not selected['endpoint']:
            raise WorkspaceError('启用搜索前请填写 SearXNG 实例地址', 422)
        env = body.get('api_key_env', selected.get('api_key_env', ''))
        if not isinstance(env, str) or (env and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', env)):
            raise WorkspaceError('搜索密钥环境变量名称无效', 422)
        selected['api_key_env'] = env
        if selected['endpoint'] and any(name != provider and value.get('endpoint') == selected['endpoint'] for name, value in config['providers'].items()):
            raise WorkspaceError('当前地址属于另一搜索提供方，请确认选中的提供方与接口地址', 422)
        for field in ('api_key', 'api_keys_text'):
            if field in body and not isinstance(body[field], str):
                raise WorkspaceError('搜索密钥须为文本', 422)
        writes = []
        if provider == 'tavily':
            if body.get('api_keys_text', '').strip():
                from .settings import _split_key_list
                writes.append(('search_api_keys', ','.join(_split_key_list(body['api_keys_text']))))
            elif body.get('api_key', '').strip():
                writes.append(('search_api_key', body['api_key'].strip()))
            elif body.get('clear_api_keys') is True or body.get('clear_api_key') is True:
                writes.extend((('search_api_keys', ''), ('search_api_key', '')))
        elif body.get('api_key', '').strip():
            writes.append((f'search_{provider}_api_key', body['api_key'].strip()))
            selected['api_key_env'] = ''
        elif body.get('clear_api_key') is True:
            writes.append((f'search_{provider}_api_key', ''))
            selected['api_key_env'] = ''
        with self.settings.workspace.connection(write=True) as db:
            current = db.execute("SELECT value,revision_id FROM workspace_settings WHERE key='search'").fetchone()
            if body.get('revision_id') is not None and current['revision_id'] != body['revision_id']:
                raise WorkspaceError('搜索设置已变化，请刷新后保存', 409)
            latest = normalize(json.loads(current['value']))
            # 无 revision 的旧客户端仍可保存，但不能覆盖其他提供方的新配置。
            latest['providers'][provider] = selected
            payload = {**latest, 'version': 2, 'provider': provider,
                       'enabled': body.get('enabled', latest.get('enabled', False)),
                       'endpoint': selected['endpoint'], 'public_terms_only': True,
                       'parameters': {**latest['parameters'], **parameter_patch},
                       'daily_search_cap': body.get('daily_search_cap', latest.get('daily_search_cap', DAILY_DEFAULTS['search']))}
            db.execute("UPDATE workspace_settings SET value=?,revision_id=?,updated_at=? WHERE key='search'", (_json(payload), _id(), _now()))
            self.settings._write_secrets(dict(writes))
        return self.view()

    def query(self, query, *, max_results=None, topic='general', search_depth='basic', days=None,
              legacy_source=False, diagnostic=False, purpose='default'):
        config, _ = self.raw()
        if not diagnostic and not (source_search_enabled(config) if legacy_source else config.get('enabled')):
            raise WorkspaceError('公开搜索已关闭，请在搜索设置中启用', 409)
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise WorkspaceError('请提供不超过1000字符的公开检索词，不要发送本地私有约束', 422)
        query = query.strip()
        provider = config.get('provider', 'tavily')
        if provider not in DEFAULTS:
            raise WorkspaceError('旧搜索配置没有明确结果协议，请选择搜索提供方后保存', 409)
        parameters = config['parameters']
        default_results = parameters[_RESULT_PARAMETERS.get(purpose, 'default_results')]
        limit = min(max(max_results if type(max_results) is int else default_results, 1), 10)
        if provider == 'tavily':
            default_days = parameters['deep_tavily_days' if purpose == 'deep' else 'tavily_days']
            result = self.settings.tavily_search(
                query, max_results=limit, topic=topic, search_depth=search_depth,
                days=days if type(days) is int else default_days,
            )
            return {**result, 'provider': provider}
        endpoint = endpoint_for(provider, config['providers'][provider]['endpoint'])
        if not endpoint:
            raise WorkspaceError('请先配置 SearXNG 的搜索地址，并启用 JSON 格式', 409)
        key = self.key(provider, config['providers'][provider])
        if provider == 'brave' and not key:
            raise WorkspaceError('Brave Search 尚未配置可用 API Key', 409)
        headers = {'Accept': 'application/json'}
        params = {'q': query}
        if provider == 'brave':
            headers['X-Subscription-Token'] = key
            params['count'] = limit
        else:
            params['format'] = 'json'
            if key:
                headers['Authorization'] = 'Bearer ' + key
        from .settings import _build_http_client
        self.settings.consume_budget('search', 1)
        try:
            with _build_http_client(parameters['http_timeout_seconds'], target_url=endpoint) as client:
                with client.stream('GET', endpoint, headers=headers, params=params) as response:
                    if response.status_code != 200:
                        raise WorkspaceError(f'{provider} 搜索返回 HTTP {response.status_code}；未跟随跳转或绕过访问限制', 502)
                    deadline = time.monotonic() + parameters['read_timeout_seconds']
                    body = bytearray()
                    for chunk in response.iter_bytes(65536):
                        if time.monotonic() >= deadline:
                            raise WorkspaceError('搜索响应超过总读取时间上限', 502)
                        body.extend(chunk)
                        if len(body) > 2 * 1024 * 1024:
                            raise WorkspaceError('搜索响应超过2 MiB上限', 502)
            data = json.loads(body)
        except httpx.HTTPError as exc:
            raise WorkspaceError(f'{provider} 公开搜索连接失败 ({type(exc).__name__})', 502) from exc
        except (ValueError, UnicodeError) as exc:
            raise WorkspaceError(f'{provider} 未返回有效JSON；SearXNG实例须启用JSON格式', 502) from exc
        if not isinstance(data, dict):
            raise WorkspaceError(f'{provider} 搜索JSON根节点不是对象', 502)
        web = data.get('web') or {}
        raw = web.get('results') if provider == 'brave' and isinstance(web, dict) else data.get('results') if provider == 'searxng' else None
        if not isinstance(raw, list):
            raise WorkspaceError(f'{provider} 返回结构中缺少搜索结果列表', 502)
        results = []
        for item in raw[:limit]:
            if not isinstance(item, dict):
                continue
            try:
                score = float(item.get('score', 0))
                score = score if math.isfinite(score) else 0
            except (TypeError, ValueError, OverflowError):
                score = 0
            results.append({'title': str(item.get('title') or '')[:500], 'url': str(item.get('url') or ''),
                'content': str(item.get('description' if provider == 'brave' else 'content') or '')[:1200],
                'score': score, 'published_date': str(item.get('published_date') or item.get('publishedDate') or '')[:40]})
        return {'ok': True, 'provider': provider, 'query': query, 'answer': '', 'results': results}

"""模型、搜索、二元自治模式与自动处理日志接口。"""

import asyncio
import platform
import sys

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica import __version__
from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge import worker_settings
from mica.knowledge.domain_policy import domain_key, domain_override, policy_for
from mica.knowledge.notebooklm_cli import (
    NOTEBOOKLM_REQUIREMENT,
    browser_install_python,
    can_auto_install,
    can_launch_login,
    find_system_browser,
    install_notebooklm,
    launch_notebooklm_login,
    require_notebooklm_version,
    run_notebooklm,
    subprocess_text_kwargs,
    utf8_env,
)
from mica.knowledge.settings import DEFAULT_DOMAIN_PROMPTS
from mica.knowledge.wechat_mp import WeChatMPClient
from mica.knowledge.workspace import WorkspaceError

ABOUT_META = {
    "app": "mica",
    "tagline": "你的个人智库",
    "author": "何志川",
    "wechat": "KeyholeView",
    "project_url": "https://github.com/SourceAstra/mica",
    "gitee_url": "https://gitee.com/chris_huo/mica",
    "license": "MIT",
}

# 关于页「更新说明」：与 CHANGELOG.md 的当期小节保持一致（发新版本时同步改这两处）。
RELEASE_NOTES = {
    "version": "0.1.3",
    "date": "2026-12-07",
    "sections": [
        {
            "title": "亮点",
            "items": [
                "排序进入「可归因、可验证」阶段：方向级排序权重 + 正负证据分离 + 全链路可注入时钟",
                "模型调度全面策略化：每个应用可选「主备 / 模型池」两种调度，睡梦复盘升格为独立应用池并具备完整故障切换",
                "模型接入零配置：思考档位按厂商自动翻译，Coding 订阅身份全自动识别与兜底",
                "隐私边界全面交互化：全局「绝对禁止外发」开关 + 拦截时「仅本次放行」确认，本地资料全端徽章标识",
                "NotebookLM 演讲 PPT 全链路打磨：一键安装与登录向导、成品复用与更新提醒、Windows 中文环境兼容",
                "公众号推送可靠性重做：指纹幂等杜绝重复草稿，插图自动转传微信图床，弹窗内测试连通",
            ],
        },
        {
            "title": "新增",
            "items": [
                "方向级排序权重（领域×方向作用域）：概念证据按方向结算，正向取前三均值防堆词，负向独立累加不被正向热词冲抵，权重夹取 ±0.65",
                "使用事件携带方向证据：引用/采纳回写 direction_id，排序变化可归因到具体方向",
                "默认值升级迁移 v3：按版本分步幂等迁移预算/调度默认值，用户自定义项不动",
                "L1 匹配回归门禁入库：15 条单点断言 + 六批冻结公开样本聚合门禁（对口放行 ≥20/24、误入 ≤2/24），`./run.sh` 一键回归",
                "14 天用户仿真评测脚本（scripts/sim_taste_sleep_14d.py）：验证「持续反馈+睡梦巩固」的越用越好用闭环",
                "每应用调度策略：**主备**（默认，按池内顺序请求，主模型失败才切备用）与**模型池**（轮询起点递进 + 按在途请求数均衡）两种语义，「选择模型」页按应用切换",
                "睡梦复盘独立应用池：「配置应用」新增睡梦复盘；候选按池顺序自动故障切换——模型无 Key、当日预算耗尽、远端 403/409/429 一律切下一候选，全部失败才降级，不再被单模型配额打死",
                "睡梦池独立数值配置：每日预算 / 输入输出上限 / 超时 / 每晚调用数按睡梦单独设置，输入默认上限升到 16000 Token",
                "模型思考控制翻译层：三档思考档位按厂商自动翻译成各家参数（OpenAI o 系列、Claude、GLM、Gemini、DeepSeek、Kimi 等），强制思考模型自动识别；思考能力不满足当前设置的模型在候选阶段即被过滤并给出原因",
                "按模型覆盖思考设置：应用内可对单个模型自定义思考档位与预算（其余跟随应用默认）",
                "全局隐私开关与单次放行：设置页新增「绝对禁止外发 local_only 私有资料」，开启后非私有边界模型与 NotebookLM 一律拦截；未开启时，撰稿 / 审计 / 工坊追问 / PPT 遇隐私拦截可「仅本次允许外发」确认后自动重试；「仅本地 · 不外发」徽章统一标识含本地资料的页面与产出",
                "NotebookLM 连接向导一键化：检测到缺失时在步骤内直接「一键安装 CLI / 一键安装浏览器 / 打开浏览器登录」，版本不符明确提示；PPT 渠道支持自定义 CLI 路径，保存后即时回报检测错误与 LibreOffice 缺失提示",
                "PPT 生成幂等复用与过期提示：相同正文与配置直接复用成品；内容 / 配置更新后页签高亮「重新生成」并修复旧缓存展示；生成失败自动清理云端笔记本",
                "公众号推送可靠性：推送指纹 + 预留 / 回执 + 「已核对草稿箱无此稿，重试」杜绝重复草稿；正文插图自动转传微信图床（失败降级占位并明示数量）、无封面自动取首图；推送弹窗显示绑定 AppID、可测试连通、凭证折叠编辑",
                "正评 / 收录即时入选精选信号：点「高价值 / 有用」、L3 验证或收入智库的候选立刻写入当日信号簇，不再等夜间睡梦复盘",
                "全屏阅读 / 写作：知识页阅读、专栏阅读器、伴读面板与创作台一键全屏（Esc 退出，弹窗打开时不抢占）",
                "专栏资料列表树形化：类型图标 + 评级圆点紧凑单行，操作收进 ⋮ 菜单，分组头吸顶；笔记支持重命名与删除",
                "发现页流水线折叠化：默认单行层级条，顶栏「采集 / 萃取」计数一键展开收起；AI 萃取运行中显示四阶段流水指示与双色进度条",
                "Markdown 支持 Mermaid 图表：代码块渲染为跟随明暗主题的矢量图，失败自动修正重试、最终回退源码",
                "同源文章跨入口共享伴读结果：同一篇候选 / 智库资料 / 知识页复用已保存的伴读报告，避免重复付费",
            ],
        },
        {
            "title": "修复",
            "items": [
                "L1 前置降噪误杀方向论文：受控同义词、缩写语境佐证与词形归一，交换技术类论文不再被提前丢弃（聚合门禁：对口放行 ≥20/24、误入 ≤2/24）",
                "品味重算与投影迁移的语义断言剥离时间戳噪音（updated_at 不再参与权重契约比较）",
                "仿真评测沙盒自动继承线上密钥环境：`--real-llm` 不再因环境变量引用型 API Key 报「缺少可用 Key」",
                "点过赞 / 收录 / 引用 / 推送过的文章不再被口味复筛与标题去重误杀；并修复保护候选计算引发筛选任务崩溃的回归（`canonical_article_key` 改 keyword-only 后 discovery 调用点未同步，附回归测试）",
            ],
        },
        {
            "title": "调整",
            "items": [
                "全 knowledge 层时间统一走 utc_now() 注入（collection_bounds 支持 now 参数），排序/睡梦/简报的时间行为可回归测试",
                "全部 AI 调用收口应用池路由：精读伴读、工坊、简报、深挖、信源推荐不再绕过池直连默认模型；精读模型选择新增「跟随精读路由」",
                "Coding 订阅身份全自动：智谱 GLM (Anthropic)、火山方舟 Coding 预设内置 claude-cli 兼容身份；删除模型卡、接入表单、引导页三处手动 User-Agent 配置；留空遇 403 自动轮换兼容身份，模型「测试」成功后自动固化生效身份",
                "睡梦回执链路加固：发送前授权复验（反馈被撤销或开关关闭即中止本次复盘）、模型回执结构校验，无效回执不计入睡梦结果",
                "睡梦巩固默认开启自动检索（auto_search=True）",
                "睡梦输入预算按中英混排保守估算 Token，中文正文不再被 ASCII 转义字节虚增误杀；实际请求预算按所选模型输入上限与上下文窗口夹取",
                "品味打点与信源层级解析收拢单点（prepare_taste_lookup / score_cluster_with_taste / parse_source_tier），简报与筛选共用同一套查表",
                "弱命中与字面命中分级：confirmed_direction_id 区分语义别名候选，不冒充强匹配",
                "新增 `./run.sh` 测试入口（全量 / l1 快跑 / pytest 参数透传）",
            ],
        },
    ],
}

RELEASES_API = "https://api.github.com/repos/SourceAstra/mica/releases/latest"
RELEASES_PAGE = "https://github.com/SourceAstra/mica/releases/latest"
GITEE_RELEASES_PAGE = "https://gitee.com/chris_huo/mica/releases"
GITEE_LATEST_JSON = "https://gitee.com/chris_huo/mica/raw/master/latest.json"
_UPDATE_CACHE: dict[str, object] = {"at": 0.0, "payload": None}
_UPDATE_TTL_SECONDS = 3600.0


def _version_tuple(text: str) -> tuple[int, ...]:
    cleaned = text.strip().lstrip("vV")
    parts: list[int] = []
    for chunk in cleaned.split(".")[:4]:
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def _check_github_release() -> dict[str, object]:
    """检查更新：优先 Gitee 版本清单（国内直连快），不可达再降级 GitHub API。"""
    import httpx

    err_gitee = ""
    try:
        # Gitee 是国内站：必须禁用环境代理直连——trust_env=True 会吃终端里的
        # HTTP(S)_PROXY，请求绕道代理后拿到的非 JSON 会被误报成网络故障。
        with httpx.Client(timeout=5.0, follow_redirects=True, trust_env=False) as client:
            resp = client.get(GITEE_LATEST_JSON, headers={"User-Agent": "mica-updates"})
        if resp.status_code == 200:
            data = resp.json()
            tag = str(data.get("version") or "").strip()
            if tag:
                latest = tag.lstrip("vV")
                return {
                    "state": "ok",
                    "latest": latest,
                    "has_update": _version_tuple(latest) > _version_tuple(__version__),
                    "release_url": str(data.get("download_url") or GITEE_RELEASES_PAGE),
                    "source": "gitee",
                }
        err_gitee = f"HTTP {resp.status_code}"
    except Exception as exc:
        err_gitee = f"{type(exc).__name__}: {exc}"

    try:
        with httpx.Client(timeout=6.0, follow_redirects=True) as client:
            resp = client.get(RELEASES_API, headers={"Accept": "application/vnd.github+json", "User-Agent": "mica-updates"})
        if resp.status_code != 200:
            return {
                "state": "unavailable",
                "reason": f"GitHub 返回 {resp.status_code}（仓库未公开或网络不可达）",
            }
        tag = str(resp.json().get("tag_name") or "").strip()
        if not tag:
            return {"state": "unavailable", "reason": "GitHub 响应缺少 tag_name"}
    except Exception as exc:  # 网络超时/代理失败：如实报告两条链路的失败原因
        return {
            "state": "unavailable",
            "reason": f"网络不可达：{type(exc).__name__}（Gitee 直连失败：{err_gitee or '未到达'}）",
        }

    latest = tag.lstrip("vV")
    has_update = _version_tuple(latest) > _version_tuple(__version__)
    return {
        "state": "ok",
        "latest": latest,
        "has_update": has_update,
        "release_url": RELEASES_PAGE,
        "source": "github",
    }


async def updates_check(request: Request) -> JSONResponse:
    import time

    force = request.query_params.get("force") == "1"
    now = time.time()
    cached = _UPDATE_CACHE.get("payload")
    if not force and isinstance(cached, dict) and now - float(_UPDATE_CACHE.get("at") or 0.0) < _UPDATE_TTL_SECONDS:
        return JSONResponse({**cached, "current": __version__, "cached": True})

    result = await run_in_threadpool(_check_github_release)
    payload = {**result, "current": __version__, "checked_at": now, "cached": False}
    if result.get("state") == "ok":
        _UPDATE_CACHE["at"] = now
        _UPDATE_CACHE["payload"] = result
    return JSONResponse(payload)


async def about(request: Request) -> JSONResponse:
    def _load() -> dict[str, object]:
        return {
            **ABOUT_META,
            "version": __version__,
            "release_notes": RELEASE_NOTES,
            "runtime": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "data_dir": str(request.app.state.workspace.root),
            },
        }

    return JSONResponse(await run_in_threadpool(_load))


async def model_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "model"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_model, body))


async def output_language_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_output_language))
    return JSONResponse(await run_in_threadpool(store.update_output_language, await _object_body(request)))


async def search_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "search"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_search, body))


async def budgets_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_budgets))
    return JSONResponse(await run_in_threadpool(store.update_budgets, await _object_body(request)))


async def model_usage(request: Request) -> JSONResponse:
    days = request.query_params.get("days", "1")
    if days not in ("1", "7", "30"):
        raise WorkspaceError("请选择今天、近 7 天或近 30 天", 422)
    return JSONResponse(await run_in_threadpool(request.app.state.settings.model_usage_summary, int(days)))


async def workers_setting(request: Request) -> JSONResponse:
    state = request.app.state
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(worker_settings.get_settings, state.workspace))
    result = await run_in_threadpool(worker_settings.update_settings, state.workspace, await _object_body(request))
    waiting = state.worker_schedule_changed
    state.worker_schedule_changed = asyncio.Event()
    waiting.set()
    return JSONResponse(result)


async def discovery_setting(request: Request) -> JSONResponse:
    discovery = request.app.state.discovery
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(discovery.overview))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(discovery.configure, body))


async def test_connection(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_connection, _field(body, "kind")
    )
    return JSONResponse(res)


async def autonomy_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_autonomy))
    body = await _object_body(request)
    res = await run_in_threadpool(
        store.set_autonomy,
        mode=_field(body, "mode"),
        forbid_local_external=body.get("forbid_local_external") if isinstance(body.get("forbid_local_external"), bool) else None,
        revision_id=body.get("revision_id") if isinstance(body.get("revision_id"), str) else None,
    )
    return JSONResponse(res)


async def autonomy_logs(request: Request) -> JSONResponse:
    logs = await run_in_threadpool(request.app.state.settings.list_autonomy_logs)
    return JSONResponse({"logs": logs})


async def undo_autonomy_log(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.settings.undo_autonomy_log, request.path_params["log_id"]
    )
    return JSONResponse(res)


async def model_pool(request: Request) -> JSONResponse:
    """读取或保存多模型池及激活模型配置。"""
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_model_pool))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.save_model_pool, body))


async def discover_models_endpoint(request: Request) -> JSONResponse:
    """读取模型目录，并按发现范围和关键词筛选。"""
    body = await _object_body(request)
    model_filter = _field(body, "model_filter").lower() or "free"
    if model_filter not in ("free", "all"):
        raise WorkspaceError("模型发现范围须为 free 或 all", 422)
    res = await run_in_threadpool(
        request.app.state.settings.discover_models,
        base_url=_field(body, "base_url"),
        protocol=_field(body, "protocol"),
        api_key=_field(body, "api_key"),
        api_key_env=_field(body, "api_key_env"),
        existing_uid=_field(body, "existing_uid"),
        user_agent=_field(body, "user_agent"),
        model_filter=model_filter,
        keyword=_field(body, "keyword"),
    )
    return JSONResponse(res)


async def test_model_endpoint(request: Request) -> JSONResponse:
    """对模型池中的模型配置执行最小对话探活。"""
    body = await _object_body(request)
    res = await run_in_threadpool(request.app.state.settings.test_model_entry, body)
    return JSONResponse(res)


async def tavily_pool_status(request: Request) -> JSONResponse:
    """查看 Tavily 多 Key 资源池与本月小黑屋状态。"""
    res = await run_in_threadpool(request.app.state.settings.get_tavily_pool_status)
    return JSONResponse(res)


async def test_tavily_pool_endpoint(request: Request) -> JSONResponse:
    """探测 Tavily 资源池可用性（支持单槽位或全池自动切换探测）。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_tavily_pool,
        fingerprint=_field(body, "fingerprint"),
        query=_field(body, "query") or "open source knowledge base",
    )
    return JSONResponse(res)


async def jail_tavily_key_endpoint(request: Request) -> JSONResponse:
    """手动将指定 Tavily Key 关入本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.jail_tavily_key,
        _field(body, "fingerprint"),
        reason=_field(body, "reason") or "手动移入本月小黑屋",
    )
    return JSONResponse(res)


async def release_tavily_keys_endpoint(request: Request) -> JSONResponse:
    """将指定或全部 Tavily Key 移出本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.release_tavily_keys,
        fingerprint=_field(body, "fingerprint"),
        release_all=body.get("all") is True,
    )
    return JSONResponse(res)


async def query_search_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(request.app.state.settings.search_query,
        _field(body, "query"), max_results=body.get("max_results"),
        days=body.get("days"),
        topic=_field(body, "topic") or "general", search_depth=_field(body, "search_depth") or "basic")
    return JSONResponse(result)


async def query_tavily_endpoint(request: Request) -> JSONResponse:
    """执行公开关键词检索（支持自动切换顺延并将耗尽 Key 关入本月小黑屋）。"""
    body = await _object_body(request)
    raw_max, days = body.get("max_results"), body.get("days")
    res = await run_in_threadpool(
        request.app.state.settings.tavily_search,
        _field(body, "query"),
        max_results=raw_max if type(raw_max) is int else None,
        days=days if type(days) is int else None,
        topic=_field(body, "topic") or "general",
        search_depth=_field(body, "search_depth") or "basic",
    )
    return JSONResponse(res)


def _policy_domain(request: Request) -> str:
    domain = request.query_params.get("domain", "").strip()
    if len(domain) > 500:
        raise WorkspaceError("领域名称过长", 422)
    return domain


def _confirmed_domain(domain: str, profile: dict) -> str:
    key = domain_key(domain)
    for value in profile.get("domains") or []:
        if isinstance(value, str) and domain_key(value) == key:
            return value
    raise WorkspaceError("请从已确认的人物画像领域中选择", 422)


def _policy_response(record: dict, domain: str) -> dict:
    return {
        "key": record["key"],
        "revision_id": record["revision_id"],
        "updated_at": record["updated_at"],
        "value": policy_for(record, domain),
        "fallback": record["value"] if domain else DEFAULT_DOMAIN_PROMPTS,
        "has_overrides": bool(domain_override(record, domain)),
    }


async def domain_prompts_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    domain = _policy_domain(request)
    if request.method == "GET":
        return JSONResponse(_policy_response(await run_in_threadpool(store.get_domain_prompts), domain))
    body = await _object_body(request)

    def _save() -> dict:
        active = request.app.state.profiles.current() if domain else None
        selected = _confirmed_domain(domain, (active or {}).get("profile") or {}) if domain else ""
        return _policy_response(store.update_domain_prompts(body, selected), selected)

    return JSONResponse(await run_in_threadpool(_save))


async def generate_domain_prompts_endpoint(request: Request) -> JSONResponse:
    """根据人物画像（P01 剥离私有约束）自动生成跨领域提示词与关键词策略。"""
    body = await _object_body(request)
    domain = _policy_domain(request)

    def _run() -> dict:
        if domain:
            active = request.app.state.profiles.current() or {}
            profile = active.get("profile") or {}
            selected = _confirmed_domain(domain, profile)
            return request.app.state.settings.generate_domain_prompts({**profile, "domains": [selected]})
        prof = body.get("profile")
        if not isinstance(prof, dict) or not prof.get("domains"):
            snap = request.app.state.profiles.snapshot()
            active_or_draft = snap.get("draft") or snap.get("active")
            prof = (active_or_draft or {}).get("profile") or {}
        return request.app.state.settings.generate_domain_prompts(prof)

    return JSONResponse(await run_in_threadpool(_run))


async def wechat_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_wechat_mp))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_wechat_mp, body))


async def test_wechat_setting(request: Request) -> JSONResponse:
    await _object_body(request)

    def _run() -> dict:
        app_id, app_secret, _cfg = request.app.state.settings.resolve_wechat_credentials()
        token = WeChatMPClient.get_access_token(app_id, app_secret)
        return {
            "ok": True,
            "message": f"微信公众号凭证校验成功（access_token 已获取，前缀 {token[:6]}...）",
        }

    return JSONResponse(await run_in_threadpool(_run))


async def studio_channels_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_studio_channels))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_studio_channels, body))


async def notebooklm_connection(request: Request) -> JSONResponse:
    """检测 NotebookLM CLI 的安装、浏览器与 Google 登录状态（跨平台适配 Win32/Linux）。"""
    import json as _json
    import subprocess

    PROBE_BROWSER_DEPS = (
        "import playwright.sync_api; "
        "from playwright.sync_api import sync_playwright; "
        "p = sync_playwright().start(); "
        "b = p.chromium.launch(headless=True); b.close(); p.stop()"
    )

    def _run() -> dict:
        cfg = request.app.state.settings.get_studio_channels()
        cli = cfg.get("ppt_cli_path") or ""
        sys_browser = find_system_browser()
        out: dict = {
            "cli_found": bool(cli),
            "cli_path": cli,
            "cli_version": "",
            "browser_ready": False,
            "browser_hint": "",
            "system_browser": sys_browser,
            "can_install_browser": False,
            "can_launch_login": can_launch_login(),
            "logged_in": False,
            "account": "",
            "cookie_expires_at": "",
            "auth_source": "",
            "profile": "",
            "status": "cli_missing",
            "hint": "",
            "steps": [],
            "next_step": "",
        }

        def _steps() -> None:
            cli_ready = bool(out["cli_version"])
            out["can_auto_install"] = not cli_ready and can_auto_install(str(cfg["ppt"].get("cli_path") or ""))
            login_cmd = f"notebooklm login --browser {sys_browser}" if (sys_browser and not out["browser_ready"]) else "notebooklm login"
            out["steps"] = [
                {
                    "id": "install_cli",
                    "title": "安装 NotebookLM CLI",
                    "cmd": f'pip install -U "{NOTEBOOKLM_REQUIREMENT}"',
                    "done": cli_ready,
                    "note": "需要 Python 3.10+；若下方支持可点「一键安装」自动配置独立工具环境，或手工填写已有 CLI 路径。",
                },
                {
                    "id": "install_browser",
                    "title": "浏览器登录环境",
                    "cmd": "playwright install chromium",
                    "done": bool(cli_ready and (out["browser_ready"] or out["logged_in"] or sys_browser)),
                    "note": f"已检测到本机 {sys_browser}，可直接用于登录。" if sys_browser else "首次登录需 Chromium 内核（约 150 MB），或安装 Chrome/Edge 后跳过。",
                },
                {
                    "id": "login",
                    "title": "登录 Google 账号",
                    "cmd": login_cmd,
                    "done": bool(out["logged_in"]),
                    "note": "会弹出浏览器窗口完成登录；之后凭据保存在 ~/.notebooklm/ 并自动刷新。",
                },
            ]
            out["next_step"] = next((x["id"] for x in out["steps"] if not x["done"]), "")

        if cfg.get("ppt_cli_error"):
            out["hint"] = cfg["ppt_cli_error"]
            _steps()
            return out
        if not cli:
            out["hint"] = "未检测到 notebooklm 命令，请按第 ① 步安装，或在下方填写已有 CLI 路径。"
            _steps()
            return out
        try:
            out["cli_version"] = require_notebooklm_version(cli)
        except WorkspaceError as exc:
            if exc.code == "notebooklm_cli_version":
                out["status"] = "cli_incompatible"
            else:
                out["status"] = "timeout" if exc.status == 504 else "error"
            out["can_launch_login"] = False
            out["hint"] = str(exc)
            _steps()
            return out
        cli_py = browser_install_python(cli)
        out["can_install_browser"] = bool(cli_py)
        try:
            proc = run_notebooklm(cli, ["auth", "check", "--test", "--passive", "--json"], timeout=35)
        except subprocess.TimeoutExpired:
            out["status"] = "timeout"
            out["hint"] = "检测超时，请稍后重试"
            _steps()
            return out
        except (OSError, subprocess.SubprocessError) as exc:
            out["status"] = "error"
            out["hint"] = f"CLI 执行失败：{str(exc)[:160]}"
            _steps()
            return out

        try:
            data = _json.loads(proc.stdout or "{}")
        except ValueError:
            data = {}
        checks = data.get("checks") if isinstance(data, dict) else None
        if not isinstance(checks, dict):
            out["status"] = "error"
            out["hint"] = (proc.stderr or "NotebookLM CLI 未返回认证检查结果").strip()[:180]
            _steps()
            return out
        details = data.get("details") or {}
        psidts = details.get("psidts") or data.get("psidts") or {}
        local_ok = bool(checks.get("storage_exists") and checks.get("cookies_present"))
        token_ok = checks.get("token_fetch")
        logged_in = proc.returncode == 0 and local_ok and token_ok is True
        if logged_in:
            out["browser_ready"] = True
        else:
            if cli_py:
                try:
                    probe = subprocess.run(
                        [cli_py, "-c", PROBE_BROWSER_DEPS],
                        capture_output=True, text=True, timeout=40, env=utf8_env(), **subprocess_text_kwargs(),
                    )
                    out["browser_ready"] = probe.returncode == 0
                    if probe.returncode != 0:
                        err = (probe.stderr or probe.stdout or "").strip()
                        out["browser_hint"] = (
                            "Chromium 内核未安装：可点击「一键安装」或使用系统 Chrome/Edge 登录"
                            if ("Executable doesn't exist" in err or "playwright" in err.lower())
                            else (err[-200:] or "浏览器依赖未就绪")
                        )
                except (OSError, subprocess.SubprocessError):
                    out["browser_ready"] = False
            elif sys_browser:
                out["browser_hint"] = f"将使用本机 {sys_browser} 登录"
        acct_obj = data.get("account") or details.get("account") or {}
        out.update(
            {
                "logged_in": logged_in,
                "account": str((acct_obj if isinstance(acct_obj, dict) else {}).get("email") or ""),
                "cookie_expires_at": str(psidts.get("expires_at") or ""),
                "auth_source": str(details.get("auth_source") or ""),
                "profile": str(details.get("profile") or data.get("profile") or "default"),
                "status": "ok" if logged_in else "not_logged_in",
            }
        )
        if not logged_in:
            if local_ok and token_ok is False:
                detail_err = str(details.get("error") or "").strip()[:160]
                out["hint"] = f"本地 Cookie 存在，但 Google 会话联网验证失败：{detail_err or '请检查网络或重新登录'}"
            else:
                out["hint"] = "尚未登录：请点第 ③ 步「打开浏览器登录」或在本机终端执行登录命令。"
        _steps()
        return out

    return JSONResponse(await run_in_threadpool(_run))


async def install_notebooklm_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    step = _field(body, "step").strip() or "all"
    if step not in ("cli", "browser", "all"):
        raise WorkspaceError("不支持的安装步骤", 422)

    def _run() -> dict:
        custom = str(request.app.state.settings.get_studio_channels()["ppt"].get("cli_path") or "")
        return install_notebooklm(step=step, custom_path=custom)

    return JSONResponse(await run_in_threadpool(_run))


async def login_notebooklm_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    browser_ready = bool(body.get("browser_ready", False))

    def _run() -> dict:
        cfg = request.app.state.settings.get_studio_channels()
        if cfg.get("ppt_cli_error"):
            raise WorkspaceError(cfg["ppt_cli_error"], 422)
        return launch_notebooklm_login(cfg.get("ppt_cli_path") or "", browser_ready=browser_ready)

    return JSONResponse(await run_in_threadpool(_run))


def settings_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/settings/output-language", output_language_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/model", model_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/search", search_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/budgets", budgets_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/model-usage", model_usage, methods=["GET"]),
        Route(f"{WORKSPACE_API}/settings/workers", workers_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/discovery", discovery_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/prompts", domain_prompts_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat", wechat_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat/test", test_wechat_setting, methods=["POST"]),
        Route(f"{WORKSPACE_API}/settings/studio-channels", studio_channels_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/connection", notebooklm_connection, methods=["GET"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/install", install_notebooklm_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/login", login_notebooklm_endpoint, methods=["POST"]),
        Route(
            f"{WORKSPACE_API}/settings/prompts/generate",
            generate_domain_prompts_endpoint,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/settings/test-connection", test_connection, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/pool", tavily_pool_status, methods=["GET"]),
        Route(f"{WORKSPACE_API}/search/tavily/test", test_tavily_pool_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/jail", jail_tavily_key_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/release", release_tavily_keys_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/query", query_search_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/query", query_tavily_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/pool", model_pool, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/models/discover", discover_models_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/test", test_model_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/about", about, methods=["GET"]),
        Route(f"{WORKSPACE_API}/updates/check", updates_check, methods=["GET"]),
        Route(f"{WORKSPACE_API}/autonomy", autonomy_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/autonomy/logs", autonomy_logs, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/autonomy/logs/{{log_id}}/undo",
            undo_autonomy_log,
            methods=["POST"],
        ),
    ]

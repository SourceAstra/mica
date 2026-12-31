"""公开来源授权、多协议采集、领域分支接口。"""
from functools import partial
from sqlite3 import Connection

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from mica.api import Route
from mica.api.reading_reports import _sse_stream, attach_card_claims
from pathlib import Path

from mica.packs.catalog import list_catalog_domains, list_catalog_roles, match_workspace_catalog
from mica.knowledge.deep_intel import branch_base_terms
from mica.knowledge.sources import normalize_keywords
from mica.knowledge.discovery_papers import DiscoveryPapers, paper_state
from mica.knowledge.licensed_sources import Credentials, checked_credentials, provider_for, research_topic, topic_presets
from mica.knowledge.source_probe import probe_candidates_batch, sniff_and_probe_url
from mica.knowledge.workspace import WorkspaceError
from .workspace import _field, _object_body, _offset, _optional_topics, _source_document


async def catalog_domains(request: Request) -> JSONResponse:
    """列出系统内置跨学科领域及默认关键词概要（零 Token 成本）。"""
    user_dir = Path(request.app.state.workspace.root) / "catalog.d"
    return JSONResponse({"domains": list_catalog_domains(user_dir), "roles": list_catalog_roles(user_dir)})


async def catalog_match(request: Request) -> JSONResponse:
    """根据所选领域零成本匹配内置权威知识源与预设关键词。"""
    body = await _object_body(request)

    def _run() -> dict:
        domains = body.get("domains")
        if not isinstance(domains, list) or not domains:
            snap = request.app.state.profiles.snapshot()
            prof = (snap.get("draft") or snap.get("active") or {}).get("profile") or {}
            domains = prof.get("domains") or []
        with request.app.state.sources.workspace.connection() as db:
            return match_workspace_catalog(db, [d for d in domains if isinstance(d, str) and d.strip()],
                                           settings=request.app.state.settings)

    return JSONResponse(await run_in_threadpool(_run))


async def recommend_sources(request: Request) -> JSONResponse:
    """根据已启用的人物画像推荐待确认的主动发现知识源（不直接写入 feed_sources）。"""
    return JSONResponse(await run_in_threadpool(
        request.app.state.discovery.recommend, request.state.active_profile["profile"]
    ))


async def dismiss_source_recommendations(request: Request) -> JSONResponse:
    body = await _object_body(request)
    keep_urls = body.get("keep_urls", [])
    if not isinstance(keep_urls, list) or any(not isinstance(url, str) for url in keep_urls):
        raise WorkspaceError("保留来源列表无效", 422)
    dismiss_urls = body.get("dismiss_urls")
    if dismiss_urls is not None and (not isinstance(dismiss_urls, list) or len(dismiss_urls) > 100
                                    or any(not isinstance(url, str) for url in dismiss_urls)):
        raise WorkspaceError("放弃来源列表无效", 422)
    result = await run_in_threadpool(request.app.state.discovery.dismiss_recommendations, keep_urls,
                                     dismiss_urls=dismiss_urls, restore_url=_field(body, "restore_url"))
    return JSONResponse(result)


async def discovery_candidates(request: Request) -> JSONResponse:
    filters = request.query_params
    try:
        offset = int(filters.get("offset", "0"))
    except ValueError as exc:
        raise WorkspaceError("分页位置无效", 400) from exc
    data = await run_in_threadpool(
        request.app.state.discovery.candidates,
        status=filters.get("status", "current"),
        domain=filters.get("domain", ""),
        source_id=filters.get("source_id", ""),
        day=filters.get("day", ""),
        date_range=filters.get("range", ""),
        query=filters.get("q", ""),
        offset=_offset(offset),
        unrated_only=filters.get("unrated_only") == "1",
    )
    await run_in_threadpool(attach_card_claims, request.app.state, data["candidates"])
    return JSONResponse(data)


async def discovery_paper_pdf(request: Request) -> Response:
    papers = DiscoveryPapers(request.app.state.workspace)
    candidate_id = request.path_params["candidate_id"]
    if request.method == "POST":
        await _object_body(request)
        async with request.app.state.upload_slot:
            return JSONResponse(await run_in_threadpool(papers.download, candidate_id))
    paper = await run_in_threadpool(papers.read_download, candidate_id)
    disposition = "inline" if request.query_params.get("inline") == "1" else "attachment"
    return Response(
        paper.data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{paper.filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


async def keep_discovery_paper(request: Request) -> JSONResponse:
    body = await _object_body(request)
    topics = _optional_topics(body)
    domain_hint = str(body.get("domain") or "")
    papers = DiscoveryPapers(request.app.state.workspace)
    async with request.app.state.upload_slot:
        paper = await run_in_threadpool(papers.read_download, request.path_params["candidate_id"])
        if paper.item_id:
            if topics is not None:
                await run_in_threadpool(papers.workspace.update_item_topics, paper.item_id, topics=topics, domain=domain_hint)
            return JSONResponse(paper_state(paper.candidate_id, paper.source_hash, paper.item_id))
        sources = request.app.state.reading_sources
        candidate = await run_in_threadpool(sources.candidate, paper.candidate_id)
        source = await run_in_threadpool(sources.candidate_pdf_source, paper.candidate_id, paper.source_hash)
        if source and source.coverage == "full_text" and source.extraction:
            extraction = source.extraction
            content = await run_in_threadpool(sources.workspace.read_object, source.text_hash)
            text = content.decode("utf-8")
        else:
            text, extraction = await _source_document(paper.data, ".pdf")

        def link_reading(db, item):
            if source:
                sources.link_item(db, item, source)

        result = await run_in_threadpool(papers.keep, paper, text, topics=topics, extraction=extraction, on_imported=link_reading, domain_hint=domain_hint)
        await run_in_threadpool(request.app.state.usage.record_candidate_kept, paper.candidate_id,
                                material_revision=candidate.material_revision)
        promoted_cluster_id = await run_in_threadpool(
            request.app.state.briefing.promote_candidate_to_signal, paper.candidate_id,
            kept_item_id=(result.get("item") or {}).get("id") or result.get("item_id"),
        )
        if promoted_cluster_id and not result.get("cluster_id"):
            result["cluster_id"] = promoted_cluster_id
        return JSONResponse(result)


async def discovery_funnel(request: Request) -> JSONResponse:
    filters = request.query_params
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.discovery.funnel,
            date_range=filters.get("range", ""),
            day=filters.get("day", ""),
            domain=filters.get("domain", ""),
            source_id=filters.get("source_id", ""),
        )
    )


async def process_discovery(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.discovery.process_now,
        request_model=body.get("use_model") is True,
        background=body.get("wait") is not True,
    )
    status_code = 202 if res.get("started") and res.get("running") else 200
    return JSONResponse(res, status_code=status_code)


async def discovery_processing_status(request: Request) -> JSONResponse:
    return JSONResponse(await run_in_threadpool(request.app.state.discovery.screening_status))


async def stop_discovery(request: Request) -> JSONResponse:
    """用户主动停止正在进行的 AI 萃取；当前没有任务在跑时原样返回状态。"""
    await _object_body(request)
    return JSONResponse(await run_in_threadpool(request.app.state.discovery.stop_screening))


async def collect_discovery_now(request: Request) -> JSONResponse:
    """对全部启用信源立即各采集一轮（默认后台异步并发执行，避免超时）。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.discovery.collect_now,
        background=body.get("wait") is not True,
        screen=body.get("screen") is True,
    )
    status_code = 202 if res.get("started") and res.get("running") else 200
    return JSONResponse(res, status_code=status_code)


async def rescreen_discovery(request: Request) -> JSONResponse:
    body = await _object_body(request)
    days = body.get("days", 14)
    if type(days) is not int or not 1 <= days <= 60:
        days = 14
    include_unscored = body.get("include_unscored", True) is not False
    res = await run_in_threadpool(
        request.app.state.discovery.rescreen_recent,
        days=days,
        include_unscored=include_unscored,
        background=body.get("wait") is not True,
        include_filtered=body.get("include_filtered") is True,
        domain=_field(body, "domain"),
    )
    status_code = 202 if res.get("started") and res.get("running") else 200
    return JSONResponse(res, status_code=status_code)


async def list_deep_intel(request: Request) -> JSONResponse:
    params = request.query_params
    items = await run_in_threadpool(
        request.app.state.deep_intel.list_findings,
        target_type=params.get("target_type", ""),
        target_id=params.get("target_id", ""),
        status=params.get("status", ""),
    )
    return JSONResponse({"findings": items})


def _deep_intel_params(body: dict) -> tuple[str, str, str, str, str]:
    target_type = _field(body, "target_type") or "branch"
    target_id = _field(body, "target_id")
    if target_type not in ("branch", "output", "question") or not target_id:
        raise WorkspaceError("请提供有效的深挖目标类型与编号", 422)
    return (
        target_type,
        target_id,
        _field(body, "model_uid"),
        _field(body, "extra_gaps"),
        _field(body, "intent") or "auto",
    )


def _invalidate_topic_cache(request: Request, *, topic_key: str = "", domain: str = "") -> None:
    tr = getattr(request.app.state, "topic_research", None)
    if tr is not None and (topic_key or domain):
        tr.invalidate_cache(topic_key=topic_key, domain=domain)


async def run_deep_intel(request: Request) -> JSONResponse:
    body = await _object_body(request)
    target_type, target_id, model_uid, extra_gaps, intent = _deep_intel_params(body)
    res = await run_in_threadpool(
        request.app.state.deep_intel.hunt,
        target_type=target_type,
        target_id=target_id,
        model_uid=model_uid,
        extra_gaps=extra_gaps,
        intent=intent,
    )
    if target_type == "branch" and (res.get("found") or 0) > 0:
        await run_in_threadpool(_invalidate_topic_cache, request, topic_key=target_id)
    return JSONResponse(res)


async def stream_deep_intel(request: Request) -> StreamingResponse:
    body = await _object_body(request)
    target_type, target_id, model_uid, extra_gaps, intent = _deep_intel_params(body)
    focus = {}
    if target_type == "output" and (aid := _field(body, "audit_id")):
        focus = await run_in_threadpool(request.app.state.studio.hunt_focus, target_id, aid, body.get("gap_index"))

    def _events():
        for ev in request.app.state.deep_intel.hunt_stream(
            target_type=target_type,
            target_id=target_id,
            model_uid=model_uid,
            extra_gaps=extra_gaps,
            intent=intent,
            **focus,
        ):
            if ev.get("type") == "done" and target_type == "branch" and (ev.get("found") or 0) > 0:
                _invalidate_topic_cache(request, topic_key=target_id)
            yield ev

    return _sse_stream(_events, task="DEEP_INTEL", error_label="定向深挖")


def _record_deep_intel_usage(request: Request, action: str, db: Connection, finding: dict) -> None:
    finding_id = finding["id"]
    request.app.state.usage.record_event(
        target_type="deep_intel",
        target_id=finding_id,
        release_id=finding_id,
        action=action,
        visibility="public_source",
        meta={
            "domain": finding["domain"],
            "title": finding["title"],
            "summary": (finding["summary"] or "")[:160],
        },
        on_learning_event=request.app.state.taste.apply_usage_event,
        connection=db,
    )


async def keep_deep_intel(request: Request) -> JSONResponse:
    body = await _object_body(request)
    topics = _optional_topics(body)
    finding_id = request.path_params["finding_id"]
    res = await run_in_threadpool(
        request.app.state.deep_intel.keep_finding,
        finding_id,
        topics=topics,
        domain_hint=str(body.get("domain") or ""),
        require_original=body.get("require_original") is True,
        on_action=partial(_record_deep_intel_usage, request, "deep_intel_keep"),
    )
    output_id = str(body.get("output_id") or "").strip()
    if output_id and res.get("kept_item_id"):
        def _bind() -> dict:
            ws = request.app.state.workspace
            doc = ws.get_output(output_id)
            next_refs = [*(doc.get("bound_references") or []), {"type": "item", "id": res["kept_item_id"]}]
            return ws.update_output_references(output_id, next_refs)
        try:
            bound_doc = await run_in_threadpool(_bind)
            res.update(output=bound_doc["output"], bound_references=bound_doc["bound_references"])
        except Exception as exc:
            res["bind_warning"] = str(exc)
    tk = str(res.get("target_id") or "") if res.get("target_type") == "branch" else ""
    await run_in_threadpool(_invalidate_topic_cache, request, topic_key=tk, domain="" if tk else str(body.get("domain") or res.get("domain") or ""))
    return JSONResponse(res)


async def dismiss_deep_intel(request: Request) -> JSONResponse:
    await _object_body(request)
    finding_id = request.path_params["finding_id"]
    res = await run_in_threadpool(
        request.app.state.deep_intel.dismiss_finding,
        finding_id,
        on_action=partial(_record_deep_intel_usage, request, "deep_intel_dismiss"),
    )
    tk = str(res.get("target_id") or "") if res.get("target_type") == "branch" else ""
    await run_in_threadpool(_invalidate_topic_cache, request, topic_key=tk, domain="" if tk else str(res.get("domain") or ""))
    return JSONResponse(res)


async def sources_health(request: Request) -> JSONResponse:
    health = await run_in_threadpool(request.app.state.usage.source_health)
    return JSONResponse({"sources": health})


async def sources(request: Request) -> JSONResponse:
    store = request.app.state.sources
    if request.method == "GET":
        items = await run_in_threadpool(store.list)
        contribs = {
            c["source_id"]: c
            for c in await run_in_threadpool(
                request.app.state.usage.source_contributions
            )
        }
        for s in items:
            s["usage"] = contribs.get(s["id"])
        return JSONResponse({"sources": items})
    body = await _object_body(request)
    source = await run_in_threadpool(
        store.add,
        title=_field(body, "title"),
        domain=_field(body, "domain"),
        url=_field(body, "url"),
        interval_hours=body.get("interval_hours", 24),
        adapter=_field(body, "adapter") or "rss",
        locked=body.get("locked") is True,
        keywords=body.get("keywords"),
        profile_query=body.get("profile_query") is True,
        tier=_field(body, "tier"),
        source_kind=_field(body, "source_kind"),
        origin=_field(body, "origin"),
        web_list=body.get("web_list"),
        max_age_days=body["max_age_days"] if "max_age_days" in body else 90,
    )
    if body.get("auto_start") is not False:
        active = getattr(request.state, "active_profile", None) or {}
        await run_in_threadpool(
            store.enqueue_startup,
            source["id"],
            profile_revision=str(active.get("revision_id") or "manual"),
        )
    return JSONResponse({"source": source})


async def professional_sources(request: Request) -> JSONResponse:
    store = request.app.state.sources
    if request.method == "GET":
        def _view() -> dict:
            directory = Path(request.app.state.workspace.root) / "catalog.d"
            return {
                "providers": store.licensed_provider_status(),
                "presets": topic_presets(list_catalog_domains(directory)),
            }

        return JSONResponse(await run_in_threadpool(_view))

    body = await _object_body(request)
    adapter = _field(body, "adapter")
    provider = provider_for(adapter)
    topic = research_topic(_field(body, "topic"))
    source = await run_in_threadpool(
        store.add,
        title=_field(body, "title") or f"{provider.title} · {topic[:150]}",
        domain=_field(body, "domain"),
        url=provider.url(topic),
        adapter=adapter,
        interval_hours=body.get("interval_hours", 24),
        tier="primary",
        source_kind="topic",
        origin="professional_database",
    )
    return JSONResponse({"source": source})


async def professional_credentials(request: Request) -> JSONResponse:
    adapter = request.path_params["adapter"]
    body = await _object_body(request)
    credentials = Credentials() if body.get("clear") is True else checked_credentials(
        adapter, body.get("api_key"), body.get("institution_token", ""),
    )
    result = await run_in_threadpool(request.app.state.sources.set_licensed_credentials, adapter, credentials)
    return JSONResponse({"provider": result})


async def probe_sources(request: Request) -> JSONResponse:
    """实时探测单条 URL（含自动 RSS 嗅探与样本抽取）或批量体检候选源。"""
    body = await _object_body(request)
    store = request.app.state.sources
    adapters = store.get_adapters() if hasattr(store, "get_adapters") else None
    snap = await run_in_threadpool(request.app.state.profiles.snapshot)
    prof = (snap.get("draft") or snap.get("active") or {}).get("profile")

    raw_sources = body.get("sources")
    if isinstance(raw_sources, list):
        items = [s for s in raw_sources if isinstance(s, dict)][:20]
        if not items:
            raise WorkspaceError("请提供至少一个待探测的候选来源", 422)
        results = await run_in_threadpool(
            lambda: probe_candidates_batch(items, adapters=adapters, profile=prof)
        )
        return JSONResponse({"results": results})

    raw_url = _field(body, "url")
    if not raw_url:
        raise WorkspaceError("请提供需要嗅探验证的公开 URL", 422)
    adapter = _field(body, "adapter") or "auto"
    domain = _field(body, "domain")
    title = _field(body, "title")
    web_list = body.get("web_list")
    probe = await run_in_threadpool(
        lambda: sniff_and_probe_url(
            raw_url, adapter=adapter, adapters=adapters, profile=prof, domain=domain, web_list=web_list,
        )
    )
    candidate = {
        "title": title or str(probe.get("suggested_title") or raw_url),
        "url": str(probe.get("resolved_url") or raw_url),
        "adapter": str(probe.get("resolved_adapter") or (adapter if adapter != "auto" else "rss")),
        "domain": domain or ((prof or {}).get("domains") or ["未分类"])[0],
        "probe": probe,
    }
    if web_list is not None and probe.get("ok"):
        candidate["web_list"] = web_list
    return JSONResponse({"candidate": candidate, "probe": probe})


async def source_item(request: Request) -> JSONResponse:
    source_id = request.path_params["source_id"]
    store = request.app.state.sources
    if request.method == "PATCH":
        body = await _object_body(request)
        source = await run_in_threadpool(
            store.update_source,
            source_id,
            revision_id=_field(body, "revision_id"),
            title=_field(body, "title"),
            domain=_field(body, "domain"),
            interval_hours=body.get("interval_hours", 24),
            keywords=body.get("keywords") if "keywords" in body else None,
            **({"web_list": body["web_list"]} if "web_list" in body else {}),
            **({"max_age_days": body["max_age_days"]} if "max_age_days" in body else {}),
        )
        return JSONResponse({"source": source})
    rev = request.query_params.get("revision_id")
    if not rev:
        body = await _object_body(request)
        rev = _field(body, "revision_id")
    return JSONResponse(
        await run_in_threadpool(store.delete_source, source_id, revision_id=rev)
    )


async def source_action(request: Request) -> JSONResponse:
    body = await _object_body(request)
    action = request.path_params["action"]
    store = request.app.state.sources
    source_id = request.path_params["source_id"]
    revision = _field(body, "revision_id")
    if action in ("enable", "pause"):
        result = {
            "source": await run_in_threadpool(
                store.set_status, source_id, revision_id=revision, active=action == "enable"
            )
        }
        await run_in_threadpool(
            request.app.state.usage.record_event,
            target_type="source",
            target_id=source_id,
            release_id=revision or source_id,
            action="saved",
            actor="user",
            visibility="public_source",
            meta={"source_action": action},
        )
    elif action == "lock":
        result = {
            "source": await run_in_threadpool(
                store.set_lock, source_id, revision_id=revision, locked=body.get("locked") is True
            )
        }
        await run_in_threadpool(
            request.app.state.usage.record_event,
            target_type="source",
            target_id=source_id,
            release_id=revision or source_id,
            action="saved",
            actor="user",
            visibility="public_source",
            meta={"source_action": action},
        )
    else:
        result = await run_in_threadpool(
            store.collect, source_id, revision_id=revision, sample=action == "sample",
            **({"confirm_licensed_sample": True} if body.get("confirm_licensed_sample") is True else {}),
        )
    return JSONResponse(result)


async def candidates(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        request.app.state.sources.candidates, request.path_params["source_id"]
    )
    return JSONResponse({"candidates": result})


async def keep_candidate(request: Request) -> JSONResponse:
    body = await _object_body(request)
    topics = _optional_topics(body)
    source_id = request.path_params["source_id"]
    candidate_id = request.path_params["candidate_id"]
    candidate = await run_in_threadpool(request.app.state.reading_sources.candidate, candidate_id)
    if body.get("mode") == "anchored":
        result = await run_in_threadpool(
            request.app.state.briefing.keep_candidate_l2,
            source_id,
            candidate_id,
            request_id=_field(body, "request_id"),
            topics=topics,
            article_only=_field(body, "scope") == "article",
            domain_hint=str(body.get("domain") or ""),
        )
    else:
        result = await run_in_threadpool(
            request.app.state.sources.keep,
            source_id,
            candidate_id,
            topics=topics,
            include_reading_binding=True,
        )
    binding_id = result.pop("reading_candidate_id", None)
    binding_revision = result.pop("reading_material_revision", None)
    link_type = "signal_cluster" if result.get("cluster_id") else "candidate"
    if result.get("item"):
        await run_in_threadpool(request.app.state.reading_sources.link_kept_item, link_type,
                                result.get("cluster_id") or candidate_id, result["item"],
                                reading_candidate_id=binding_id, material_revision=binding_revision)
    reading_id = binding_id or candidate_id
    reading_revision = binding_revision if binding_revision is not None else candidate.material_revision
    if not result.get("already_kept") and reading_id:
        await run_in_threadpool(request.app.state.usage.record_candidate_kept, reading_id,
                                material_revision=reading_revision)
    if reading_id and result.get("item"):
        promoted_cluster_id = await run_in_threadpool(
            request.app.state.briefing.promote_candidate_to_signal, reading_id, kept_item_id=result["item"]["id"],
        )
        if promoted_cluster_id and not result.get("cluster_id"):
            result["cluster_id"] = promoted_cluster_id
    return JSONResponse(result)


def _branch_view(b: dict) -> dict:
    return b | {"base_terms": branch_base_terms(b["name"], b["domain"])}


async def branches(request: Request) -> JSONResponse:
    store = request.app.state.branches
    if request.method == "GET":
        domain = request.query_params.get("domain", "")
        include_archived = request.query_params.get("include_archived") in ("1", "true", "yes")
        def _load():
            stats = request.app.state.deep_intel.finding_stats("branch")
            tr = getattr(request.app.state, "topic_research", None)
            synth = tr.synthesized_map() if tr else {}
            return [
                {
                    **_branch_view(b),
                    **stats.get(b["id"], {"finding_count": 0, "unkept_count": 0, "latest_finding_at": ""}),
                    "has_synthesis": b["id"] in synth,
                    "synthesized_at": synth.get(b["id"], ""),
                }
                for b in store.list(domain, include_archived=include_archived)
            ]
        return JSONResponse({"branches": await run_in_threadpool(_load)})
    body = await _object_body(request)
    raw_kws = body.get("keywords")
    keywords = normalize_keywords(raw_kws) if ("keywords" in body and raw_kws is not None) else None
    branch = await run_in_threadpool(
        store.create,
        domain=_field(body, "domain"),
        name=_field(body, "name"),
        locked=body.get("locked") is True,
        keywords=keywords,
        column_name=_field(body, "column_name"),
        subtopic_title=_field(body, "subtopic_title"),
        reject_existing=body.get("reject_existing") is True,
    )
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_lock(request: Request) -> JSONResponse:
    body = await _object_body(request)
    branch = await run_in_threadpool(
        request.app.state.branches.set_lock,
        request.path_params["branch_id"],
        locked=body.get("locked") is True,
    )
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_keywords(request: Request) -> JSONResponse:
    """保存专题的补充深挖关键字：原样各成一条检索，排在该专题基线检索之后。"""
    body = await _object_body(request)
    branch = await run_in_threadpool(
        request.app.state.branches.set_keywords,
        request.path_params["branch_id"],
        normalize_keywords(body.get("keywords")),
    )
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_bind_column(request: Request) -> JSONResponse:
    branch_id = request.path_params["branch_id"]
    body = await _object_body(request)
    branch = await run_in_threadpool(
        request.app.state.branches.bind_column,
        branch_id,
        column_name=_field(body, "column_name"),
        subtopic_title=_field(body, "subtopic_title"),
    )
    await run_in_threadpool(_invalidate_topic_cache, request, topic_key=branch_id)
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_archive(request: Request) -> JSONResponse:
    branch = await run_in_threadpool(request.app.state.branches.archive, request.path_params["branch_id"])
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_restore(request: Request) -> JSONResponse:
    branch = await run_in_threadpool(request.app.state.branches.restore, request.path_params["branch_id"])
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"branch": _branch_view(branch)})


async def branch_delete(request: Request) -> JSONResponse:
    branch_id = request.path_params["branch_id"]
    res = await run_in_threadpool(request.app.state.branches.delete, branch_id)
    await run_in_threadpool(_invalidate_topic_cache, request, topic_key=branch_id)
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse(res)


async def discovery_cover(request: Request) -> Response:
    """只读返回发现页信号封面图：校验 64 位 hex、feed_candidates 归属与图片魔数，带长期不可变缓存头。"""
    from mica.knowledge.cover_extract import detect_cover_mime, is_valid_cover_hash

    cover_hash = str(request.path_params.get("cover_hash") or "").strip().lower()
    if not is_valid_cover_hash(cover_hash):
        return JSONResponse({"error": "invalid cover hash"}, status_code=400)

    def _load() -> tuple[bytes, str] | None:
        ws = request.app.state.workspace
        with ws.connection() as db:
            hit = db.execute("SELECT 1 FROM feed_candidates WHERE cover_hash=? LIMIT 1", (cover_hash,)).fetchone()
        if hit is None:
            return None
        try:
            data = ws.read_object(cover_hash)
        except WorkspaceError:
            return None
        mime = detect_cover_mime(data)
        return (data, mime) if mime else None

    loaded = await run_in_threadpool(_load)
    if loaded is None:
        return JSONResponse({"error": "cover not found"}, status_code=404)
    data, mime = loaded
    return Response(
        data,
        media_type=mime,
        headers={
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


def source_routes() -> list[Route]:
    prefix = "/api/v1/sources"
    routes = [
        Route("/api/v1/catalog/domains", catalog_domains, methods=["GET"]),
        Route("/api/v1/catalog/match", catalog_match, methods=["POST"]),
        Route("/api/v1/discovery/candidates", discovery_candidates, methods=["GET"]),
        Route("/api/v1/discovery/papers/{candidate_id}/pdf", discovery_paper_pdf, methods=["GET", "POST"]),
        Route("/api/v1/discovery/papers/{candidate_id}/keep", keep_discovery_paper, methods=["POST"]),
        Route("/api/v1/discovery/funnel", discovery_funnel, methods=["GET"]),
        Route("/api/v1/discovery/collect", collect_discovery_now, methods=["POST"]),
        Route("/api/v1/discovery/process", discovery_processing_status, methods=["GET"]),
        Route("/api/v1/discovery/process", process_discovery, methods=["POST"]),
        Route("/api/v1/discovery/stop", stop_discovery, methods=["POST"]),
        Route("/api/v1/discovery/rescreen", rescreen_discovery, methods=["POST"]),
        Route("/api/v1/deep-intel", list_deep_intel, methods=["GET"]),
        Route("/api/v1/deep-intel/run", run_deep_intel, methods=["POST"]),
        Route("/api/v1/deep-intel/stream", stream_deep_intel, methods=["POST"]),
        Route("/api/v1/deep-intel/{finding_id}/keep", keep_deep_intel, methods=["POST"]),
        Route("/api/v1/deep-intel/{finding_id}/dismiss", dismiss_deep_intel, methods=["POST"]),
        Route(f"{prefix}/health", sources_health, methods=["GET"]),
        Route(f"{prefix}/professional", professional_sources, methods=["GET", "POST"]),
        Route(f"{prefix}/professional/{{adapter}}/credentials", professional_credentials, methods=["PUT"]),
        Route(prefix, sources, methods=["GET", "POST"]),
        Route(f"{prefix}/probe", probe_sources, methods=["POST"]),
        Route(f"{prefix}/recommend", recommend_sources, methods=["POST"]),
        Route(f"{prefix}/recommend/dismiss", dismiss_source_recommendations, methods=["POST"]),
        Route(f"{prefix}/{{source_id}}", source_item, methods=["PATCH", "DELETE"]),
    ]
    for action in ("sample", "enable", "pause", "collect", "lock"):

        async def endpoint(request, selected=action):
            request.path_params["action"] = selected
            return await source_action(request)

        routes.append(Route(f"{prefix}/{{source_id}}/{action}", endpoint, methods=["POST"]))
    routes.extend(
        (
            Route(f"{prefix}/{{source_id}}/candidates", candidates, methods=["GET"]),
            Route(
                f"{prefix}/{{source_id}}/candidates/{{candidate_id}}/keep",
                keep_candidate,
                methods=["POST"],
            ),
            Route("/api/v1/domains/branches", branches, methods=["GET", "POST"]),
            Route(
                "/api/v1/domains/branches/{branch_id}/lock",
                branch_lock,
                methods=["POST"],
            ),
            Route("/api/v1/domains/branches/{branch_id}/keywords", branch_keywords, methods=["POST"]),
            Route("/api/v1/domains/branches/{branch_id}/bind-column", branch_bind_column, methods=["POST"]),
            Route("/api/v1/domains/branches/{branch_id}/archive", branch_archive, methods=["POST"]),
            Route("/api/v1/domains/branches/{branch_id}/restore", branch_restore, methods=["POST"]),
            Route(
                "/api/v1/domains/branches/{branch_id}",
                branch_delete,
                methods=["DELETE"],
            ),
            Route("/api/v1/discovery/covers/{cover_hash}", discovery_cover, methods=["GET"]),
        )
    )
    return routes

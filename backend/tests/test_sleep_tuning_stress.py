"""睡梦调优压力测试、延迟基准测试、双预算分批打包与并发安全测试。"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from mica.knowledge.sleep_tuning import _estimate_tokens
from mica.main import create_app


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()


def _seed_large_dataset(ws: Any) -> tuple[list[str], list[str]]:
    domains = [
        "AI Systems",
        "Distributed Storage",
        "Biomedical ML",
        "Robotics Control",
        "Security Engineering",
        "Compiler Design",
    ]
    now = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('stress-prof-1', ?, ?)",
            (now, json.dumps({"profile": {"domains": domains, "discovery_directions": []}}, ensure_ascii=False)),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'stress-prof-1')")

        source_ids: list[str] = []
        adapters = [
            ("tavily_search", "https://api.tavily.com/search?q=systems+topic+{i}&topic=news"),
            ("academic_arxiv", "https://export.arxiv.org/api/query?search_query=ti:systems+AND+abs:bench+{i}&max_results=20"),
            ("openalex", "https://api.openalex.org/works?search=distributed+ml+{i}&filter=is_paratext:false"),
            ("pubmed_eutils", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=genomics+{i}&retmax=20"),
            ("rss", "https://feed-{i}.example.com/rss.xml"),
        ]
        for i in range(50):
            sid = f"src-{i:03d}"
            source_ids.append(sid)
            dom = domains[i % len(domains)]
            adapter, url_tpl = adapters[i % len(adapters)]
            db.execute(
                """INSERT INTO feed_sources
                   (id, revision_id, title, url, domain, status, interval_hours, adapter, locked, config_json, failures)
                   VALUES (?, ?, ?, ?, ?, 'active', 24, ?, ?, '{}', 0)""",
                (sid, f"rev-{sid}", f"Source {i}", url_tpl.format(i=i), dom, adapter, 1 if i % 10 == 0 else 0),
            )

        cand_rows = []
        scr_rows = []
        fb_rows = []
        for i in range(5000):
            cid = f"cand-{i:05d}"
            sid = source_ids[i % 50]
            dom = domains[(i % 50) % len(domains)]
            ts = _iso_days_ago(i % 6)
            is_pos = (i % 10 == 0)
            title = (
                f"{dom} High-Value Architecture Benchmark Paper #{i}"
                if is_pos
                else f"{dom} 融资推广招聘宣讲会周报 #{i}"
            )
            cand_rows.append((cid, sid, title, f"https://example.com/{cid}", ts, ts, "summary text", "feed", 1))
            if i < 2000:
                decision = "selected" if is_pos else "filtered"
                reason = "高深度实测" if is_pos else ("命中排除词：广告推广" if i % 3 == 0 else "营销推广噪声")
                scr_rows.append((cid, decision, reason, "test-model", ts, 1))
            if i < 500:
                verdict = "high_value" if is_pos else ("irrelevant" if i % 2 == 0 else "too_shallow")
                fb_rows.append((f"fb-{i:05d}", "candidate", cid, verdict, "stress test", "user", None, ts, "{}", ts, None, cid, "public_source"))

        db.executemany(
            """INSERT INTO feed_candidates
               (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            cand_rows,
        )
        db.executemany(
            """INSERT INTO discovery_screenings
               (candidate_id, decision, reason, model_uid, screened_at, material_revision)
               VALUES (?, ?, ?, ?, ?, ?)""",
            scr_rows,
        )
        db.executemany(
            """INSERT INTO feedback_records
               (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            fb_rows,
        )
    return domains, source_ids


def test_stress_5000_candidates_latency_and_dual_budget_packing(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        _seed_large_dataset(ws)

        observed_calls: list[dict[str, int]] = []

        def strict_budget_llm(*, system: str, messages: list[dict[str, str]], max_input_tokens: int = 0, max_output_tokens: int = 0, **kwargs: Any) -> dict[str, Any]:
            in_toks = _estimate_tokens(system) + _estimate_tokens(messages[0]["content"])
            observed_calls.append({"in": in_toks, "max_in": max_input_tokens, "max_out": max_output_tokens})
            assert in_toks <= max_input_tokens, f"输入 Token 超预算: {in_toks} > {max_input_tokens}"
            if "add_exclude" in system or "排除词" in system:
                return {"reply": json.dumps({"domains": []})}
            return {"reply": json.dumps({"rewrites": []})}

        settings.invoke_bounded_review = strict_budget_llm  # type: ignore[method-assign]
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"use_model": True, "tuning_enabled": True}}),),
            )
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('app_configs', ?, 'rev-appcfg', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"max_input_tokens": 1200, "max_output_tokens": 600}}),),
            )

        t0 = time.perf_counter()
        res = tuning.refresh(use_model=True, force=True)
        refresh_ms = (time.perf_counter() - t0) * 1000
        assert res["status"] == "refreshed"
        assert len(observed_calls) >= 2
        assert refresh_ms < 5000, f"5000 候选压测 refresh 过慢: {refresh_ms:.1f}ms"

        latencies_ms: list[float] = []
        for _ in range(15):
            s0 = time.perf_counter()
            plan = tuning.get_plan()
            latencies_ms.append((time.perf_counter() - s0) * 1000)
            assert plan["window_days"] == 7
            assert len(plan["screening"]["domains"]) == 6
        latencies_ms.sort()
        p50 = latencies_ms[len(latencies_ms) // 2]
        p95 = latencies_ms[int(len(latencies_ms) * 0.95)]
        print(f"[STRESS] 5000 candidates GET get_plan(): p50={p50:.2f}ms p95={p95:.2f}ms calls={len(observed_calls)} refresh={refresh_ms:.1f}ms")
        assert p50 < 150.0 and p95 < 400.0, f"GET get_plan() 延迟超限: p50={p50:.2f}ms p95={p95:.2f}ms"  # 15 采样 p95=max，负载抖动归 p50 管口径


def test_stress_concurrent_reads_previews_and_competing_applies(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    app = create_app()
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        _seed_large_dataset(ws)
        tuning.refresh(use_model=False, force=True)
        base_plan = tuning.get_plan()
        rev_id = base_plan["policy_revision_id"]

        def run_read(_idx: int) -> str:
            p = tuning.get_plan()
            assert len(p["screening"]["domains"]) == 6
            pv = tuning.preview({"exclude_checks": [{"domain": "AI Systems", "term": "Benchmark"}]})
            assert len(pv["exclude_warnings"]) == 1
            return "read_ok"

        def run_apply(idx: int) -> str:
            res = tuning.apply({
                "policy_revision_id": rev_id,
                "screening_updates": [{"domain": "AI Systems", "add_exclude": [f"并发噪声词{idx}"]}],
            })
            if res["applied"]:
                return "applied"
            if any(r["status"] == "conflict" for r in res["results"]):
                return "conflict"
            return "other"

        with ThreadPoolExecutor(max_workers=16) as pool:
            futs = [pool.submit(run_read, i) for i in range(8)] + [pool.submit(run_apply, i) for i in range(8)]
            outcomes = [f.result() for f in futs]

        assert outcomes.count("read_ok") == 8
        assert outcomes.count("applied") == 1
        assert outcomes.count("conflict") == 7

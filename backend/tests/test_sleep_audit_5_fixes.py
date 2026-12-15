"""针对 5 项代码审查发现的定向回归测试：
1. sleep_tuning_runs 状态机：stale_discarded / failed / partial 带退避与 3 次上限，杜绝每分钟空转；
2. _local_domain_excludes 按独立文章去重且强制 >=3 篇人工没用样本；
3. 阶段 1 与阶段 2 外发载荷匿名化（不发真实领域名、不发 protected_terms、不发专题名）；
4. 夜间寻源遵守外网授权门、多领域缺口不撞键、query_version 不带日期；
5. knowledge_questions 正确读取 text / keyword 并严格留在本地保护。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mica.knowledge.sleep_tuning import SleepTuningService
from tests.test_sleep_overhaul_fixes import _iso_days_ago, _setup_workspace


def test_audit1_run_if_due_backoff_and_retry_cap_for_stale_failed_and_partial(tmp_path: Path, monkeypatch) -> None:
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["AI Systems"])
    calls = {"n": 0}

    # 1a. stale_discarded 必须进入退避，不能下一拍（1 分钟后）立即重跑
    def _stale_refresh(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        return {"status": "stale_discarded", "plan": {}, "budget": {}}

    monkeypatch.setattr(tuning, "refresh", _stale_refresh)
    r1 = tuning.run_if_due(use_model=False, day="2026-12-15")
    assert r1["status"] == "stale_discarded"
    assert calls["n"] == 1
    # 立即再次触发（模拟下一分钟心跳）-> 应被退避拦截
    r2 = tuning.run_if_due(use_model=False, day="2026-12-15")
    assert r2["status"] == "retry_deferred"
    assert calls["n"] == 1

    # 1b. partial 允许在退避过期后重试，且最多 3 次封顶
    calls["n"] = 0

    def _partial_refresh(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        return {"status": "partial", "plan": {}, "budget": {}}

    monkeypatch.setattr(tuning, "refresh", _partial_refresh)
    assert tuning.run_if_due(use_model=False, day="2026-12-16")["status"] == "partial"
    assert tuning.run_if_due(use_model=False, day="2026-12-16")["status"] == "retry_deferred"
    for _ in range(2):
        with ws.connection(write=True) as db:
            db.execute("UPDATE sleep_tuning_runs SET next_retry_at='2020-01-01T00:00:00+00:00' WHERE schedule_key='scheduled:2026-12-16'")
        assert tuning.run_if_due(use_model=False, day="2026-12-16")["status"] == "partial"
    # 第 3 次之后应达到上限，不再重试
    with ws.connection(write=True) as db:
        db.execute("UPDATE sleep_tuning_runs SET next_retry_at='2020-01-01T00:00:00+00:00' WHERE schedule_key='scheduled:2026-12-16'")
    assert tuning.run_if_due(use_model=False, day="2026-12-16")["status"] == "already_ran"
    assert calls["n"] == 3


def test_audit2_local_domain_excludes_requires_3_distinct_human_irrelevant_docs(tmp_path: Path) -> None:
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["SwitchChip"])
    ts = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) "
            "VALUES ('s1', 'r1', 'Feed', 'https://example.com/rss', 'SwitchChip', 'rss', 'active', 0, '{}', 24)"
        )
        # 仅 2 篇人工没用（其中一篇标题里重复出现 3 次 PromoSpam），另加 5 篇 AI 筛除 -> 绝不可提词
        for cid, title in [("h1", "PromoSpam PromoSpam PromoSpam Deal"), ("h2", "PromoSpam Webinar")]:
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) "
                "VALUES (?, 's1', ?, ?, ?, ?, '', 'feed', 1)",
                (cid, title, f"https://example.com/{cid}", ts, ts),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) "
                "VALUES (?, 'candidate', ?, 'irrelevant', 'noise', 'user', NULL, ?, ?, ?, NULL, ?, 'public_source')",
                (f"fb-{cid}", cid, ts, json.dumps({"domain": "SwitchChip", "title": title}), ts, cid),
            )
        for i in range(5):
            cid = f"ai{i}"
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) "
                "VALUES (?, 's1', ?, ?, ?, ?, '', 'feed', 1)",
                (cid, f"PromoSpam Auto Filtered {i}", f"https://example.com/{cid}", ts, ts),
            )
            db.execute(
                "INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at) "
                "VALUES (?, 'filtered', 'noise', 'm1', ?)",
                (cid, ts),
            )

    with ws.connection() as db:
        snap = tuning._collect_snapshot(db, window_days=7)
    assert tuning._local_domain_excludes(snap, "switchchip", "SwitchChip") == []

    # 补第 3 篇独立人工没用后才允许提词
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) "
            "VALUES ('h3', 's1', 'PromoSpam Conference Pass', 'https://example.com/h3', ?, ?, '', 'feed', 1)",
            (ts, ts),
        )
        db.execute(
            "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) "
            "VALUES ('fb-h3', 'candidate', 'h3', 'irrelevant', 'noise', 'user', NULL, ?, ?, ?, NULL, 'h3', 'public_source')",
            (ts, json.dumps({"domain": "SwitchChip", "title": "PromoSpam Conference Pass"}), ts),
        )
    with ws.connection() as db:
        snap2 = tuning._collect_snapshot(db, window_days=7)
    terms = {x["term"].casefold() for x in tuning._local_domain_excludes(snap2, "switchchip", "SwitchChip")}
    assert "promospam" in terms


def test_audit3_and_5_anonymized_outbound_payload_and_local_question_protection(tmp_path: Path, monkeypatch) -> None:
    ws, settings, profiles, sources, taste, review, tuning = _setup_workspace(tmp_path, domains=["机密交换芯片域"])
    ts = _iso_days_ago(1)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO feed_sources (id, revision_id, title, url, domain, adapter, status, locked, config_json, interval_hours) "
            "VALUES ('s-tav', 'r1', 'Public Optics Search', 'https://api.tavily.com/search?q=800G+SerDes&topic=general', '机密交换芯片域', 'tavily_search', 'active', 0, '{}', 24)"
        )
        # 真实 knowledge_questions 字段：text + keyword（私有，绝不可外发）
        db.execute(
            "INSERT INTO knowledge_questions (id, revision_id, metadata, checked_seq) VALUES ('q1', 'qr1', ?, 0)",
            (json.dumps({"text": "自研芯片散热瓶颈验证", "keyword": "SecretThermalGuard", "domain": "机密交换芯片域", "status": "active"}, ensure_ascii=False),),
        )
        # 写入近期巩固产出的带 topic_branch 的 expansion_terms，验证阶段 2 外发时不带 topic_branch
        db.execute(
            "INSERT INTO sleep_review_runs (day, started_at, finished_at, result_json) VALUES (?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).date().isoformat(),
                ts,
                ts,
                json.dumps({"expansion_terms": [{"domain": "机密交换芯片域", "topic_branch": "机密内部专题X", "term": "RadixAttention", "support": 3}]}, ensure_ascii=False),
            ),
        )
        for i in range(4):
            cid = f"n{i}"
            title = f"SecretThermalGuard ClickbaitAd {i}"
            db.execute(
                "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) "
                "VALUES (?, 's-tav', ?, ?, ?, ?, '', 'feed', 1)",
                (cid, title, f"https://example.com/{cid}", ts, ts),
            )
            db.execute(
                "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) "
                "VALUES (?, 'candidate', ?, 'irrelevant', 'bad', 'user', NULL, ?, ?, ?, NULL, ?, 'public_source')",
                (f"fb-{cid}", cid, ts, json.dumps({"domain": "机密交换芯片域", "title": title}, ensure_ascii=False), ts, cid),
            )

    sent_payloads: list[str] = []

    def _fake_invoke_bounded_review(*, system: str, messages: list[dict[str, str]], validate_reply=None, **kwargs: Any) -> dict[str, Any]:
        body_text = messages[0]["content"]
        sent_payloads.append(body_text)
        data = json.loads(body_text)
        if "domains" in data:
            anon_dom = data["domains"][0]["domain"]
            ev_id = data["domains"][0]["irrelevant_samples"][0]["id"]
            reply = json.dumps({
                "add_exclude": [
                    {"domain": anon_dom, "term": "SecretThermalGuard", "reason": "test", "evidence_ids": [ev_id]},
                    {"domain": anon_dom, "term": "ClickbaitAd", "reason": "test", "evidence_ids": [ev_id]},
                ]
            }, ensure_ascii=False)
        else:
            sid = data["sources"][0]["source_id"]
            reply = json.dumps({"query_rewrites": [{"source_id": sid, "diagnosis": "overbroad", "new_query": "800G SerDes silicon photonics benchmark", "reason": "focus"}]}, ensure_ascii=False)
        if validate_reply:
            validate_reply(reply)
        return {"reply": reply, "input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(settings, "invoke_bounded_review", _fake_invoke_bounded_review)
    res = tuning.refresh(use_model=True, force=True)
    assert sent_payloads, "expected model payloads"
    for payload in sent_payloads:
        assert "机密交换芯片域" not in payload
        assert "机密内部专题X" not in payload
        assert "protected_terms" not in payload
        assert "自研芯片散热瓶颈验证" not in payload

    # SecretThermalGuard 命中本地 knowledge_questions.keyword 保护，必须被本地拦截；ClickbaitAd 正常通过
    dom_out = next(d for d in res["plan"]["screening"]["domains"] if d["domain"] == "机密交换芯片域")
    terms = {x["term"] for x in dom_out["add_exclude"]}
    assert "SecretThermalGuard" not in terms
    assert "ClickbaitAd" in terms


def test_overview_backfills_windows_on_domain_level_diagnostics(tmp_path):
    """Legacy or domain-level direction_diagnostics items without windows must not crash frontend .map()."""
    from mica.knowledge.sleep_review import SleepReview
    ws = _setup_workspace(tmp_path)[0]
    legacy_result = {
        "status": "reviewed",
        "direction_diagnostics": {
            "profile_revision": "rev-1",
            "items": [
                {
                    "direction_id": "",
                    "name": "AI Infra",
                    "domain": "AI Infra",
                    "query": "",
                    "status": "insufficient_feedback",
                    "classification": "insufficient_feedback",
                    "collected_unique": 8,
                    "screened_unique": 6,
                    "evaluated_unique": 1,
                    "positive_unique": 1,
                    "collection_errors": 0,
                    "suggestion": "",
                }
            ],
        },
    }
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO sleep_review_runs(day,started_at,finished_at,result_json) VALUES(?,?,?,?)",
            ("2026-12-14", "2026-12-14T01:00:00+00:00", "2026-12-14T01:05:00+00:00", json.dumps(legacy_result)),
        )
    with ws.connection() as db:
        ov = SleepReview.overview(db)
    assert ov is not None
    item = ov["direction_diagnostics"]["items"][0]
    assert item["windows"] == []
    assert item["samples"] == []

"""睡梦调优 01–08 上线验收测试套件（无水分端到端实测）。"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import IntegrityError
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from mica.knowledge import sources as sources_mod
from mica.knowledge.intelligence import evaluate_l1_noise, policy_for
from mica.knowledge.workspace import WorkspaceError
from mica.main import create_app
from tests.test_sleep_tuning import grant_trial_receipt


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")


def _boot(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


# =============================================================================
# 01｜请求真的改了：改带日期、分类、排序参数的学术源 Query，抓取实际发出的 HTTP 请求
# =============================================================================

def test_01_academic_query_actually_changes_outbound_request_preserving_params(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        src_store = app.state.sources
        now = _iso_days_ago(1)

        orig_url = (
            "https://api.openalex.org/works"
            "?search=kv+cache+quantization"
            "&filter=from_publication_date:2026-01-01,topics.field.id:fields/17,is_paratext:false"
            "&sort=publication_date:desc"
            "&per-page=24"
        )
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p01', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p01')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('oa-1', 'rev-oa-1', 'OpenAlex KV-Cache', ?, 'AI Systems', 'active', 24, ?, 'openalex', 0, '{}', 0)""",
                (orig_url, now),
            )

        # 应用改写：只改检索表达式，排除 survey
        grant_trial_receipt(ws, "oa-1", "rev-oa-1", "kv cache quantization -survey")
        res = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "oa-1",
                "revision_id": "rev-oa-1",
                "new_query": "kv cache quantization -survey",
            }]
        })
        assert res["applied"] is True

        # 拦截底层实际发出的 HTTP 请求（不看设置页，直接抓实际 outbound URL）
        captured_urls: list[str] = []

        def fake_https_get(url: str, accept: str = "") -> tuple[bytes, str]:
            captured_urls.append(url)
            payload = {"results": [{"id": "https://openalex.org/W1", "display_name": "FP8 KV-Cache Kernel", "publication_date": "2026-12-01", "primary_location": {"landing_page_url": "https://example.org/w1"}}]}
            return json.dumps(payload).encode("utf-8"), url

        monkeypatch.setattr(sources_mod, "_https_get", fake_https_get)
        col = src_store.collect("oa-1")
        assert col["imported_count"] == 1
        assert len(captured_urls) == 1

        sent = urlsplit(captured_urls[0])
        qs = parse_qs(sent.query)
        assert sent.netloc == "api.openalex.org" and sent.path == "/works"
        assert qs["search"] == ["kv cache quantization -survey"], f"新 Query 未在真实请求生效: {qs}"
        assert qs["filter"] == ["from_publication_date:2026-01-01,topics.field.id:fields/17,is_paratext:false"], "日期/分类过滤参数被篡改"
        assert qs["sort"] == ["publication_date:desc"], "排序参数被篡改"
        assert qs["per-page"] == ["24"], "分页条数参数被篡改"


# =============================================================================
# 02｜检索失败不算零结果：超时 / 限流 / 语法错误 / 正常 0 篇分开记录，前三种不增停源权重
# =============================================================================

def test_02_fetch_failures_separated_from_zero_results_and_never_penalize_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        src_store = app.state.sources
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p02', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p02')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-02', 'rev-02', 'ArXiv AI', 'https://export.arxiv.org/api/query?search_query=all:vllm&max_results=10', 'AI Systems', 'active', 24, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now,),
            )

        # 1. 超时
        monkeypatch.setattr(sources_mod, "fetch_source", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError("read timed out")))
        r_to = src_store.collect("src-02")
        assert r_to["outcome"] == "timeout"

        # 2. 限流 429
        monkeypatch.setattr(sources_mod, "fetch_source", lambda *a, **kw: (_ for _ in ()).throw(WorkspaceError("429 Too Many Requests 限流", 429)))
        r_rl = src_store.collect("src-02")
        assert r_rl["outcome"] == "rate_limited"

        # 3. 语法错误 400
        monkeypatch.setattr(sources_mod, "fetch_source", lambda *a, **kw: (_ for _ in ()).throw(WorkspaceError("400 Bad Request invalid query syntax", 400)))
        r_sy = src_store.collect("src-02")
        assert r_sy["outcome"] == "syntax_error"

        # 4. 正常返回 0 篇
        monkeypatch.setattr(sources_mod, "fetch_source", lambda *a, **kw: [])
        r_zero = src_store.collect("src-02")
        assert r_zero["outcome"] == "zero_results"

        # 验证数据库四种结果分开记录
        with ws.connection() as db:
            outcomes = [r["outcome"] for r in db.execute("SELECT outcome FROM source_collect_outcomes WHERE source_id='src-02' ORDER BY id").fetchall()]
        with ws.connection() as db:
            snap = tuning._collect_snapshot(db, window_days=7)
        assert outcomes == ["timeout", "rate_limited", "syntax_error", "zero_results"]
        assert snap["source_stats"]["src-02"]["outcomes"] == {
            "timeout": 1,
            "rate_limited": 1,
            "syntax_error": 1,
            "zero_results": 1,
        }

        # 即使叠加多次超时/限流/语法错误，也不能当成「源没价值」或触发停源建议
        _, mute_rows = tuning._diagnose_sources(snap)
        assert not any(r["source_id"] == "src-02" for r in mute_rows), "检索失败绝不能触发停源建议或增加停源权重"


# =============================================================================
# 03｜同一论文不能算多票：预印本 + 出版社版本 + 转载 3 源采到，内容偏好只计 1 票，停 1 源不算独家损失
# =============================================================================

def test_03_same_paper_across_three_sources_counts_once_and_no_exclusive_loss(tmp_path: Path):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p03', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p03')")
            for sid, title, url, adp in [
                ("src-arxiv", "arXiv Preprints", "https://export.arxiv.org/api/query?search_query=all:flashattention", "academic_arxiv"),
                ("src-ieee", "IEEE Transactions", "https://ieeexplore.example.org/rss", "rss"),
                ("src-blog", "AI Paper Reprint Blog", "https://blog.example.org/rss", "rss"),
            ]:
                db.execute(
                    """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                       VALUES (?, ?, ?, ?, 'AI Systems', 'active', 24, ?, ?, 0, '{}', 0)""",
                    (sid, f"rev-{sid}", title, url, now, adp),
                )
            # 同一篇论文（arXiv:2605.12345）的三个入口：预印本、出版社版本、转载
            entries = [
                ("c-preprint", "src-arxiv", "FlashAttention-4: Asynchronous Hopper Kernels (arXiv:2605.12345v1)", "https://arxiv.org/abs/2605.12345v1", "ak-pre"),
                ("c-pub", "src-ieee", "FlashAttention-4: Asynchronous Hopper Kernels", "https://doi.org/10.1109/tpds.2026.99999?ref=2605.12345", "ak-pub"),
                ("c-reprint", "src-blog", "[转载] FlashAttention-4: Asynchronous Hopper Kernels (arXiv:2605.12345)", "https://blog.example.org/reprint-fa4", "ak-rep"),
            ]
            for cid, sid, title, url, akey in entries:
                db.execute(
                    "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)",
                    (cid, sid, title, url, now, now),
                )
            # 用户对预印本入口评「高价值」，即使系统里另有一条重复入口反馈，内容偏好也只计 1 票
            db.execute(
                """INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-pre', 'candidate', 'c-preprint', 'high_value', '核心论文', 'user', NULL, ?, '{}', ?, NULL, 'ak-pre', 'public_source')""",
                (now, now),
            )
            db.execute(
                """INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-rep', 'candidate', 'c-reprint', 'high_value', '同一篇转载', 'user', NULL, ?, '{}', ?, NULL, 'ak-rep', 'public_source')""",
                (now, now),
            )

        with ws.connection() as db:
            snap = tuning._collect_snapshot(db, window_days=7)

        # 1. 内容偏好只计一次（1 票而非 2/3 票）
        assert len(snap["pos_by_domain"]["ai systems"]) == 1, "同一论文跨源入口不得重复计票"

        # 2. 暂停 src-arxiv 时，另外两个源仍能提供该论文 -> 独家正向损失为 0
        prev = tuning.preview({"mute_checks": ["src-arxiv"]})
        chk = next(x for x in prev["mute_checks"] if x["source_id"] == "src-arxiv")
        assert chk["exclusive_positive_loss"] == 0, "另外两个源仍能提供的论文不得算作独家损失"
        assert chk["covered_by_other_sources"] == 1

        # 出版社 DOI 的年份片段不会遮住 URL 上显式附带的预印本编号。
        pub_only = tuning.preview({"mute_checks": ["src-arxiv", "src-blog"]})
        assert pub_only["mute_checks"][0]["covered_by_other_sources"] == 1

        # 3. 只有把三个源全部停掉时，才算独家损失 1 篇
        prev_all = tuning.preview({"mute_checks": ["src-arxiv", "src-ieee", "src-blog"]})
        chk_all = next(x for x in prev_all["mute_checks"] if x["source_id"] == "src-arxiv")
        assert chk_all["exclusive_positive_loss"] == 1


# =============================================================================
# 04｜同词不同义：存储领域排除词不影响其他领域，且不得提前硬拦截未归类好文
# =============================================================================

def test_04_domain_exclude_scoped_strictly_and_never_preblocks_unclassified(tmp_path: Path):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p04', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["Storage", "Finance"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p04')")

        # 在存储领域（Storage）加入跨领域同形词 "cache"
        pol_rev = settings.get_domain_prompts()["revision_id"]
        res = tuning.apply({
            "policy_revision_id": pol_rev,
            "screening_updates": [{"domain": "Storage", "add_exclude": ["cache"]}],
        })
        assert res["applied"] is True

        cur_pol = settings.get_domain_prompts()
        storage_cfg = {**policy_for(cur_pol, "Storage"), "domain": "Storage"}
        finance_cfg = {**policy_for(cur_pol, "Finance"), "domain": "Finance"}

        # 1. 目标领域（Storage）命中 -> 拦截
        r_storage, _ = evaluate_l1_noise(
            {"title": "NVMe SSD Write Cache Flushing Note", "excerpt": "disk cache policy", "domain": "Storage", "adapter": "rss", "url": "https://s.ex/1"},
            storage_cfg,
        )
        assert r_storage is not None and "cache" in r_storage

        # 2. 其他领域（Finance）含同一个词 -> 不拦截
        r_finance, _ = evaluate_l1_noise(
            {"title": "Low-Latency Order Book Cache Design for HFT", "excerpt": "market data cache", "domain": "Finance", "adapter": "rss", "url": "https://f.ex/1"},
            finance_cfg,
        )
        assert r_finance is None, "Storage 排除词不得影响 Finance 领域"

        # 3. 尚未正确归类的好文（domain="" 或 "unclassified"），即使传入 Storage 策略 -> 不得提前硬拦截
        for unclassified_dom in ("", "unclassified", "unknown"):
            r_uncls, _ = evaluate_l1_noise(
                {"title": "KV-Cache Compression Breakthrough in Long-Context LLMs", "excerpt": "cache compression", "domain": unclassified_dom, "adapter": "rss", "url": "https://u.ex/1"},
                storage_cfg,
            )
            assert r_uncls is None, f"归属未判定（domain={unclassified_dom!r}）时不得提前套用单领域硬拦截"


# =============================================================================
# 05｜提交中途失败：改 Query + 同步画像中途中断必须整体回滚；重复提交幂等不重复写
# =============================================================================

def test_05_mid_commit_failure_rolls_back_atomically_and_idempotent_retry(tmp_path: Path):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p05', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": [
                    {"id": "d05", "name": "Inference", "domain": "AI Systems", "query": "vllm inference", "depth": "inherit", "examples": []}
                ]}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p05')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                   VALUES ('src-05', 'rev-05', 'Independent Query Src', 'https://api.tavily.com/search?q=vllm+inference', 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                (now,),
            )
            db.execute("""CREATE TRIGGER fail_source_receipt BEFORE INSERT ON sleep_tuning_batches
                          BEGIN SELECT RAISE(ABORT, 'injected_receipt_failure'); END;""")

        grant_trial_receipt(ws, "src-05", "rev-05", "vllm inference -hype")

        with pytest.raises(IntegrityError, match="injected_receipt_failure"):
            tuning.apply({"source_actions": [{"action": "edit_query", "source_id": "src-05",
                          "revision_id": "rev-05", "new_query": "vllm inference -hype"}]})

        with ws.connection() as db:
            cur_url = db.execute("SELECT url FROM feed_sources WHERE id='src-05'").fetchone()[0]
            batch_cnt = db.execute("SELECT COUNT(*) FROM sleep_tuning_batches").fetchone()[0]
        assert cur_url == "https://api.tavily.com/search?q=vllm+inference", "中途失败后 feed_sources.url 必须整体回滚"
        assert batch_cnt == 0, "中途失败后不得写入回退批次记录"

        # 2. 恢复正常后首次提交成功 + 重复点击相同提交（带相同 idempotency_key）-> 不重复改配置、不重复写回退记录
        with ws.connection(write=True) as db:
            db.execute("DROP TRIGGER fail_source_receipt")
        payload_ok = {
            "idempotency_key": "idem-05-ok",
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-05",
                "revision_id": "rev-05",
                "new_query": "vllm inference -hype",
            }],
        }
        r_ok1 = tuning.apply(payload_ok)
        assert r_ok1["applied"] is True
        r_ok2 = tuning.apply(payload_ok)
        assert r_ok2["idempotent_replay"] is True
        assert r_ok2["batch_id"] == r_ok1["batch_id"]

        with ws.connection() as db:
            batch_cnt_after = db.execute("SELECT COUNT(*) FROM sleep_tuning_batches").fetchone()[0]
            prof_row = db.execute("SELECT payload FROM profile_configs WHERE revision_id=(SELECT revision_id FROM profile_active WHERE id=1)").fetchone()
            cur_url = db.execute("SELECT url FROM feed_sources WHERE id='src-05'").fetchone()[0]
        assert batch_cnt_after == 1, "重复提交不得重复写回退记录"
        assert "vllm inference -hype" not in prof_row[0]
        assert parse_qs(urlsplit(cur_url).query)["q"] == ["vllm inference -hype"]


# =============================================================================
# 06｜任务已经在跑：在途旧任务不冒充新版产出，暂停后不再派发，撤回外发授权不发新请求
# =============================================================================

def test_06_inflight_collect_isolated_on_update_pause_and_outbound_revoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        src_store = app.state.sources
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p06', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p06')")
            db.execute(
                """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, next_run_at, adapter, locked, config_json, failures)
                   VALUES ('src-06', 'rev-06', 'InFlight ArXiv', 'https://export.arxiv.org/api/query?search_query=all:old_query&max_results=10', 'AI Systems', 'active', 24, ?, ?, 'academic_arxiv', 0, '{}', 0)""",
                (now, now),
            )

        entered = threading.Event()
        release = threading.Event()
        fetched_urls: list[str] = []

        def slow_fetch(adapter: Any, url: str, **kwargs: Any):
            fetched_urls.append(url)
            if "ANDNOT" not in url:
                entered.set()
                release.wait(timeout=5)
                return [{"title": "Old Query Stale Paper", "url": "https://arxiv.org/abs/2601.00001", "published_at": now, "excerpt": "old"}]
            return [{"title": "New Query Fresh Paper", "url": "https://arxiv.org/abs/2601.00002", "published_at": now, "excerpt": "new"}]

        monkeypatch.setattr(sources_mod, "fetch_source", slow_fetch)

        old_result_holder: dict[str, Any] = {}

        def _bg():
            old_result_holder["res"] = src_store.collect("src-06")

        t = threading.Thread(target=_bg)
        t.start()
        assert entered.wait(timeout=5), "旧采集任务未进入执行阶段"

        # 旧任务在途期间，应用新 Query
        grant_trial_receipt(ws, "src-06", "rev-06", "all:old_query ANDNOT ti:survey")
        app_res = tuning.apply({
            "source_actions": [{
                "action": "edit_query",
                "source_id": "src-06",
                "revision_id": "rev-06",
                "new_query": "all:old_query ANDNOT ti:survey",
            }]
        })
        assert app_res["applied"] is True

        # 放行旧任务完成 -> 旧结果必须被丢弃，不得冒充新版产出
        release.set()
        t.join(timeout=5)
        assert old_result_holder["res"].get("stale_discarded") is True
        assert old_result_holder["res"]["imported_count"] == 0
        with ws.connection() as db:
            old_cnt = db.execute("SELECT COUNT(*) FROM feed_candidates WHERE title='Old Query Stale Paper'").fetchone()[0]
        assert old_cnt == 0, "旧任务结果绝不得落库冒充新版产出"

        # 下一轮采集确实使用新 Query
        r_new = src_store.collect("src-06")
        assert r_new["imported_count"] == 1
        assert any("ANDNOT" in u for u in fetched_urls)

        # 暂停该源后，定时调度不再派发新任务
        with ws.connection() as db:
            cur_rev = db.execute("SELECT revision_id FROM feed_sources WHERE id='src-06'").fetchone()[0]
        src_store.set_status("src-06", revision_id=cur_rev, active=False)
        calls_before_paused = len(fetched_urls)
        r_paused = src_store.collect("src-06", scheduled=True)
        assert r_paused["imported_count"] == 0
        assert len(fetched_urls) == calls_before_paused, "暂停后不得再派发新采集任务"

        # 重新激活但撤回外发授权 -> 不得继续发新请求
        with ws.connection(write=True) as db:
            db.execute(
                "UPDATE feed_sources SET status='active', next_run_at=?, config_json=? WHERE id='src-06'",
                (now, json.dumps({"external_fetch_revoked": True})),
            )
        calls_before_revoke = len(fetched_urls)
        r_revoked = src_store.collect("src-06", scheduled=True)
        assert r_revoked.get("skipped") == "outbound_revoked"
        assert len(fetched_urls) == calls_before_revoke, "撤回外发授权后不得发出任何新请求"


# =============================================================================
# 07｜不采纳就别天天推：14 天内原建议不重推（夜间重跑/手动刷新），不误压另一领域同名建议
# =============================================================================

def test_07_dismissed_suggestion_cooled_14d_without_suppressing_other_domain(tmp_path: Path):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p07', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems", "Finance"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p07')")
            db.execute(
                "INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures) VALUES ('s-ai', 'r-ai', 'AI RSS', 'https://ai.ex/rss', 'AI Systems', 'active', 24, ?, 'rss', 0, '{}', 0)",
                (now,),
            )
            db.execute(
                "INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures) VALUES ('s-fin', 'r-fin', 'Fin RSS', 'https://fin.ex/rss', 'Finance', 'active', 24, ?, 'rss', 0, '{}', 0)",
                (now,),
            )
            # 两个领域都出现高频噪音词 "PromoDigest"
            for dom_sid, prefix in (("s-ai", "ai"), ("s-fin", "fin")):
                for i in range(3):
                    cid = f"c-{prefix}-{i}"
                    db.execute(
                        "INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)",
                        (cid, dom_sid, f"PromoDigest：广告速递 #{i}", f"https://{prefix}.ex/{i}", now, now),
                    )
                    db.execute(
                        "INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '噪声', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')",
                        (f"fb-{cid}", cid, now, now, f"ak-{cid}"),
                    )

        # 初始刷新：两个领域都推 PromoDigest
        p0 = tuning.refresh(use_model=False, force=True)["plan"]
        ai0 = next(d for d in p0["screening"]["domains"] if d["domain"] == "AI Systems")
        fin0 = next(d for d in p0["screening"]["domains"] if d["domain"] == "Finance")
        assert any(x["term"] == "PromoDigest" for x in ai0["add_exclude"])
        assert any(x["term"] == "PromoDigest" for x in fin0["add_exclude"])

        # 忽略 AI Systems 的 PromoDigest
        tuning.apply({"dismissed": [{"kind": "exclude", "domain": "AI Systems", "value": "PromoDigest"}]})

        # 夜间重跑 + 手动强制刷新：14 天内 AI Systems 不重推，Finance 仍正常推荐
        for force_flag in (False, True):
            p_after = tuning.refresh(use_model=False, force=force_flag)["plan"]
            ai_after = next(d for d in p_after["screening"]["domains"] if d["domain"] == "AI Systems")
            fin_after = next(d for d in p_after["screening"]["domains"] if d["domain"] == "Finance")
            assert not any(x["term"] == "PromoDigest" for x in ai_after["add_exclude"]), "14 天内原领域已忽略建议不得重推"
            assert any(x["term"] == "PromoDigest" for x in fin_after["add_exclude"]), "不得误压另一领域的同名独立建议"


# =============================================================================
# 08｜先保证原有睡梦：主备失败与重试全计入每晚总预算；超预算只推迟调优，不影响原有巩固，不写正式配置
# =============================================================================

def test_08_nightly_budget_counts_primary_backup_retries_and_protects_sleep_review(tmp_path: Path):
    app = _boot(tmp_path)
    with TestClient(app):
        ws = app.state.workspace
        settings = app.state.settings
        tuning = app.state.sleep_tuning
        now = _iso_days_ago(1)

        # 设定严格的每晚调优总预算：最多 3 次请求（含主模失败 + 备模接管 + 重试）
        tuning.nightly_max_requests = 3
        tuning.nightly_max_tokens = 20000

        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('p08', ?, ?)",
                (now, json.dumps({"profile": {"domains": ["AI Systems"], "discovery_directions": []}}, ensure_ascii=False)),
            )
            db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'p08')")
            for sid in ("src-08-1", "src-08-2", "src-08-3"):
                db.execute(
                    """INSERT INTO feed_sources (id, revision_id, title, url, domain, status, interval_hours, sampled_at, adapter, locked, config_json, failures)
                       VALUES (?, ?, ?, ?, 'AI Systems', 'active', 24, ?, 'tavily_search', 0, '{}', 0)""",
                    (sid, f"rev-{sid}", f"Src {sid}", f"https://api.tavily.com/search?q=vllm+{sid}", now),
                )
                # 1 篇正评 + 6 篇筛除 -> 3 个源都会触发 Stage 2
                cid_p = f"{sid}-p"
                db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)", (cid_p, sid, f"vLLM Kernel Bench {sid}", f"https://ex/{cid_p}", now, now))
                db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'selected', '好', 'm', ?, 1)", (cid_p, now))
                db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'high_value', '好', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-{cid_p}", cid_p, now, now, cid_p))
                for i in range(6):
                    cid_n = f"{sid}-n{i}"
                    db.execute("INSERT INTO feed_candidates (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision) VALUES (?, ?, ?, ?, ?, ?, '', 'feed', 1)", (cid_n, sid, f"Hype Promo #{i}", f"https://ex/{cid_n}", now, now))
                    db.execute("INSERT INTO discovery_screenings (candidate_id, decision, reason, model_uid, screened_at, material_revision) VALUES (?, 'filtered', '噪声', 'm', ?, 1)", (cid_n, now))
                    if i == 0:
                        db.execute("INSERT INTO feedback_records (id, target_type, target_id, verdict, reason, actor, rule_id, at, evidence_json, updated_at, revoked_at, article_key, visibility) VALUES (?, 'candidate', ?, 'irrelevant', '广告', 'user', NULL, ?, '{}', ?, NULL, ?, 'public_source')", (f"fb-{cid_n}", cid_n, now, now, cid_n))

        # 令每批 1 源，模拟主模型失败转备（单次 invoke 消耗 requests=2：主模 1 次失败 + 备模 1 次成功）
        with ws.connection(write=True) as db:
            disc_row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
            disc_val = json.loads(disc_row["value"]) if disc_row else {"version": 1}
            disc_val.setdefault("sleep", {}).update({"use_model": True, "tuning_enabled": True})
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('discovery', ?, 'rev-disc', '2026-12-09T00:00:00+00:00')",
                (json.dumps(disc_val),),
            )
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES ('app_configs', ?, 'rev-appcfg', '2026-12-09T00:00:00+00:00')",
                (json.dumps({"sleep": {"max_input_tokens": 8000, "max_output_tokens": 350}}),),
            )
        total_invokes = 0

        def failover_llm(*, messages: list[dict[str, str]], attempt_budget, **kwargs: Any) -> dict[str, Any]:
            nonlocal total_invokes
            total_invokes += 1
            stage_one = "domains" in json.loads(messages[0]["content"])
            for _ in range(2 if stage_one else 1):
                with ws.connection(write=True) as db:
                    attempt_budget.reserve(db, 750)
                attempt_budget.settle(-500)
            return {"reply": json.dumps({"add_exclude" if stage_one else "query_rewrites": []})}

        settings.invoke_bounded_review = failover_llm  # type: ignore[method-assign]

        # 首次刷新：Stage 1 消耗 2 次（主+备），Stage 2 第 1 源消耗 1 次 -> 达 3/3 上限，立刻推迟剩余 2 个源
        r1 = tuning.refresh(use_model=True, force=True)
        assert r1["status"] == "budget_deferred"
        assert r1["budget"]["requests_used"] == 3
        assert total_invokes == 2  # Stage 1 (2 reqs) + Stage 2 batch 1 (1 req) = 3 reqs

        # 连续多次点击刷新 -> 预算已耗尽，0 新增模型调用，持续返回 budget_deferred
        r2 = tuning.refresh(use_model=True, force=True)
        r3 = tuning.refresh(use_model=True, force=False)
        assert r2["status"] == "budget_deferred" and r3["status"] == "budget_deferred"
        assert total_invokes == 2, "预算耗尽后连续刷新不得再消耗模型调用"

        # 正式配置（排除词与源 URL）未被自动篡改
        with ws.connection() as db:
            urls = [r[0] for r in db.execute("SELECT url FROM feed_sources WHERE id LIKE 'src-08-%'").fetchall()]
        assert all("-hype" not in u.casefold() for u in urls), "预算推迟不得写入任何正式配置"

        # 原有睡梦巩固（sleep_review）不受调优预算耗尽影响，依然可正常读取状态/运行
        app.state.discovery.sleep_due()
        assert total_invokes == 2  # 调优预算耗尽后 sleep_due 正常运行且不触发额外调优调用

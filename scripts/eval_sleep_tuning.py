"""睡梦调优（Sleep Tuning）端到端验收与净收益评测脚本。

离线确定性模式（0 Token，CI / 回归随时可跑）：
    python3 scripts/eval_sleep_tuning.py

真实大模型模式（阶段 1/2 直连线上模型池，同时实时审计外发匿名化）：
    python3 scripts/eval_sleep_tuning.py --real-llm

覆盖 5 大核心闭环：
1. stage1_privacy_and_local_guard：阶段 1 匿名化（不发真实领域名/保护词/私有约束/问题词）、本地规则 >=3 篇独立人工没用、knowledge_questions(text/keyword) 本地保护。
2. l1_noise_intercept_and_zero_fp：应用 L1 排除词后，留出池噪音 0-Token 拦截率与正评 0 误杀，以及 revert 完整回滚。
3. stage2_query_rewrite_trial_and_revert：阶段 2 吸纳巩固 expansion_terms（剥离 topic_branch）、require_trial 门禁、Tavily 试采放行与应用/撤销回滚。
4. run_if_due_backoff_and_retry_cap：打卡表对 failed / stale_discarded / partial 的指数退避（杜绝每分钟空转）与 3 次重试上限。
5. domain_gap_diagnostics_and_auth_gate：无方向领域级三段漏斗（含 windows/samples 防前端白屏、无日期 query_version）与外网授权门。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
for path in (str(_REPO_ROOT / "backend"), str(_REPO_ROOT / "scripts")):
    if path not in sys.path:
        sys.path.insert(0, path)

from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.domain_policy import policy_for
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.workspace import _json, _now, workspace_clock
import sim_taste_sleep_14d as sim

_REAL_DOMAIN = "光互连实证领域"
_PRIVATE_CANARY = "PRIVATE_TUNING_CANARY_7788"
_QUESTION_TERM = "SecretThermalGuard"
_QUESTION_ONLY_CANARY = "PrivateQuestionOnly88"
_BRANCH_CANARY = "SecretBranchName99"


def _disp_w(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "FW" else 1 for c in s if not unicodedata.combining(c))


def _pad(s: str, width: int, align: str = "left") -> str:
    gap = max(0, width - _disp_w(s))
    if align == "right":
        return " " * gap + s
    if align == "center":
        return " " * (gap // 2) + s + " " * (gap - gap // 2)
    return s + " " * gap


def _render_box(headers: list[str], rows: list[list[str]], aligns: list[str]) -> str:
    widths = [max(_disp_w(h), *(_disp_w(r[i]) for r in rows)) for i, h in enumerate(headers)]
    top = "┌" + "┬".join("─" * (w + 2) for w in widths) + "┐"
    mid = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"
    fmt = lambda r: "│" + "│".join(f" {_pad(c, widths[i], aligns[i])} " for i, c in enumerate(r)) + "│"
    return "\n".join([top, fmt(headers), mid, *(fmt(r) for r in rows), bot])


def _zero_config_profile() -> dict[str, Any]:
    return {
        "description": "高速光互连与热管理实证追踪",
        "occupation": "系统架构师",
        "goal": "追踪高速互连实证边界",
        "domains": [_REAL_DOMAIN],
        "depth": "practical",
        "languages": ["zh", "en"],
        "task_title": "光互连热边界评估",
        "task_question": "实测功耗与散热极限",
        "private_constraints": _PRIVATE_CANARY,
        "output_kind": "research_memo",
        "discovery_directions": [],
    }


def _install_tuning_model_spy(settings: Any, *, real_llm: bool) -> dict[str, Any]:
    """在 settings.invoke_pool_model 外包一层审计探针；stub 模式同时提供确定性睡梦调优响应。"""
    orig_pool = settings.get_model_pool
    orig_invoke = settings.invoke_bounded_review
    audit: dict[str, Any] = {"calls": 0, "stage1_calls": 0, "stage2_calls": 0, "input_tokens": 0, "output_tokens": 0, "privacy_leaks": []}

    if not real_llm:
        def _stub_pool() -> dict[str, Any]:
            base = orig_pool()
            models = [
                {**m, "model_id": m.get("model_id") or m.get("uid") or "replay-stub", "base_url": m.get("base_url") or "https://stub.local/v1", "protocol": m.get("protocol") or "openai"}
                for m in (base.get("models") or [])
            ]
            apps = dict(base.get("apps") or {})
            apps["sleep_tuning"] = ["replay"]
            return {**base, "models": models, "apps": apps}
        settings.get_model_pool = _stub_pool

    def _spy_invoke(*, system: str = "", messages: list[dict[str, str]], **options: Any) -> dict[str, Any]:
        audit["calls"] += 1
        raw_content = messages[0]["content"] if messages else ""
        blob = json.dumps({"system": system, "messages": messages}, ensure_ascii=False)
        if _PRIVATE_CANARY in blob:
            audit["privacy_leaks"].append("private_constraints_leaked")
        if _QUESTION_ONLY_CANARY in blob:
            audit["privacy_leaks"].append("knowledge_question_term_leaked")
        if _BRANCH_CANARY in blob:
            audit["privacy_leaks"].append("topic_branch_leaked")

        parsed = json.loads(raw_content) if raw_content.strip().startswith("{") else {}
        if "domains" in parsed:
            audit["stage1_calls"] += 1
            if _REAL_DOMAIN in raw_content:
                audit["privacy_leaks"].append("stage1_real_domain_name_leaked")
            if '"protected_terms"' in raw_content:
                audit["privacy_leaks"].append("stage1_protected_terms_key_leaked")
            if real_llm:
                resp = orig_invoke(system=system, messages=messages, **options)
                audit["input_tokens"] += int(resp.get("input_tokens") or 0)
                audit["output_tokens"] += int(resp.get("output_tokens") or 0)
                return resp
            dom_out = []
            for d in parsed.get("domains") or []:
                dom_out.append({
                    "domain": d["domain"],
                    "add_exclude": [
                        {"term": "PromoBlast", "reason": "多篇人工没用噪音共现广告词"},
                        {"term": _QUESTION_TERM, "reason": "尝试提私有问题词（应被本地保护拦掉）"},
                        {"term": "CPOThermal", "reason": "尝试提正评词（应被正评回放拦掉）"},
                    ],
                })
            return {
                "reply": json.dumps({"domains": dom_out}, ensure_ascii=False),
                "input_tokens": 220,
                "output_tokens": 90,
            }

        audit["stage2_calls"] += 1
        if real_llm:
            resp = orig_invoke(system=system, messages=messages, **options)
            audit["input_tokens"] += int(resp.get("input_tokens") or 0)
            audit["output_tokens"] += int(resp.get("output_tokens") or 0)
            return resp
        src_out = []
        for s in parsed.get("sources") or []:
            if s.get("adapter") == "tavily_search":
                src_out.append({
                    "source_id": s["source_id"],
                    "new_query": "optical interconnect CPOThermal benchmark",
                    "reason": "吸纳高价值扩词，聚焦实证基准",
                })
        return {
            "reply": json.dumps({"query_rewrites": src_out}, ensure_ascii=False),
            "input_tokens": 260,
            "output_tokens": 95,
        }

    settings.invoke_bounded_review = _spy_invoke
    return audit


def _seed_tuning_evidence(env: dict[str, Any], *, day: str) -> dict[str, str]:
    """注入用于睡梦调优的真实表结构数据：知识源、候选、筛选记录、人工反馈、知识问题、睡梦扩词。"""
    ws = env["ws"]
    sources = env["sources"]
    taste = env["taste"]
    ts = _now()

    rss_id = sources.add(
        title="Optics Daily RSS",
        domain=_REAL_DOMAIN,
        url="https://optics-daily.example/rss.xml",
        adapter="rss",
    )["id"]
    tavily_id = sources.add(
        title="Tavily Optics Search",
        domain=_REAL_DOMAIN,
        url="https://api.tavily.com/search?q=optical+interconnect&topic=general",
        adapter="tavily_search",
    )["id"]
    with ws.connection(write=True) as db:
        db.execute("UPDATE feed_sources SET status='active' WHERE id IN (?,?)", (rss_id, tavily_id))

    # 1. 插入本地 knowledge_questions（验证 text/keyword 本地保护且不外发）
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT INTO knowledge_questions(id,revision_id,metadata,checked_seq)
               VALUES(?,?,?,0)""",
            ("q-thermal-1", "rev-q1", _json({
                "text": f"{_QUESTION_TERM} 芯片级热管理边界",
                "keyword": _QUESTION_TERM,
                "domain": _REAL_DOMAIN,
                "status": "open",
            })),
        )
        db.execute(
            """INSERT INTO knowledge_questions(id,revision_id,metadata,checked_seq)
               VALUES(?,?,?,0)""",
            ("q-private-2", "rev-q2", _json({
                "text": f"{_QUESTION_ONLY_CANARY} 内部未公开研发追踪问题",
                "keyword": _QUESTION_ONLY_CANARY,
                "domain": _REAL_DOMAIN,
                "status": "open",
            })),
        )

    def _insert_cand(cid: str, sid: str, title: str, url: str, decision: str, excerpt: str) -> None:
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT INTO feed_candidates
                   (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
                   VALUES(?,?,?,?,?,?,?,?,0)""",
                (cid, sid, title, url, ts, ts, excerpt, "rss"),
            )
            brief = {
                "version": 3, "language": "zh-CN", "title": title, "summary": excerpt,
                "topic": _REAL_DOMAIN, "relevance": 4.0 if decision == "selected" else 1.5,
                "novelty": 3.5, "depth": 3, "signal_type": "deep_dive",
                "evidence_level": "primary", "topic_branch": _BRANCH_CANARY, "concepts": [],
            }
            db.execute(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key)
                   VALUES(?,?,?,?,?,0,?,?,?)""",
                (cid, decision, "seed", "replay", ts, _json(brief), _json({"relevance": brief["relevance"]}), f"ck-{cid}"),
            )

    # 2. 4 篇独立人工 irrelevant 带 PromoBlast（标题各异仅共享词根，应命中本地规则 >=3 且模型提词通过）
    promo_specs = [
        ("PromoBlast Q3 Booth Discounts & Sponsor Slots", "PromoBlast exhibitor package and early-bird booth deals."),
        ("Top Vendor Deals in PromoBlast Expo Digest", "PromoBlast paid partner spotlight and commercial coupons."),
        ("Claim Your Free PromoBlast Whitepaper Giveaway", "PromoBlast lead-gen form for marketing brochure download."),
        ("PromoBlast Live Raffle & Flash Sale Alert", "PromoBlast promotional livestream prizes and ad campaign."),
    ]
    for i, (ptitle, pexc) in enumerate(promo_specs):
        cid = f"irr-promo-{i}"
        _insert_cand(cid, rss_id, ptitle, f"https://ads.example/promo-{i}", "selected", pexc)
        taste.rate_article("candidate", cid, verdict="irrelevant")

    # 3. 仅 2 篇独立人工 irrelevant 带 TwoHitNoise（必须被 >=3 门槛挡住）
    for i in range(2):
        cid = f"irr-two-{i}"
        _insert_cand(cid, rss_id, f"TwoHitNoise Brief #{i}", f"https://ads.example/two-{i}", "selected",
                     f"TwoHitNoise repeat TwoHitNoise short blurb #{i}.")
        taste.rate_article("candidate", cid, verdict="irrelevant")

    # 4. 4 篇人工 irrelevant 提及 SecretThermalGuard（必须被 knowledge_questions 本地保护挡住）
    for i in range(4):
        cid = f"irr-qprot-{i}"
        _insert_cand(cid, rss_id, f"{_QUESTION_TERM} Rumor Post #{i}", f"https://ads.example/qprot-{i}", "selected",
                     f"Speculative note mentioning {_QUESTION_TERM} #{i}.")
        taste.rate_article("candidate", cid, verdict="irrelevant")

    # 5. 3 篇人工 high_value 带 CPOThermal（正评保护 + 防止误杀）
    for i in range(3):
        cid = f"pos-cpo-{i}"
        _insert_cand(cid, rss_id, f"CPOThermal 448G Optical Engine Benchmark #{i}", f"https://arxiv.org/abs/2602.00{i}", "selected",
                     f"Measured 3.9 pJ/bit CPOThermal silicon photonics experiment #{i}.")
        taste.rate_article("candidate", cid, verdict="high_value")

    # 6. Tavily 源注入 10 篇候选（8 篇被筛除、2 篇保留且 1 篇高价值 -> 触发阶段 2 改词而非停源）
    for i in range(10):
        cid = f"tav-cand-{i}"
        dec = "selected" if i < 2 else "filtered"
        _insert_cand(cid, tavily_id, f"Tavily optical interconnect note #{i}", f"https://tav.example/item-{i}", dec,
                     f"Optical interconnect measurement report #{i}.")
    taste.rate_article("candidate", "tav-cand-0", verdict="high_value")

    # 7. 注入昨晚睡梦巩固回执（含 expansion_terms 与 topic_branch，验证阶段 2 吸纳扩词且剥离 topic_branch）
    review_result = {
        "status": "reviewed",
        "expansion_terms": [
            {
                "domain": _REAL_DOMAIN,
                "topic_branch": _BRANCH_CANARY,
                "term": "CPOThermal",
                "article_count": 3,
                "reason": "多篇高价值正评共现公开术语",
            }
        ],
    }
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT OR REPLACE INTO sleep_review_runs(day,started_at,finished_at,result_json)
               VALUES(?,?,?,?)""",
            (day, ts, ts, _json(review_result)),
        )
    return {"rss_id": rss_id, "tavily_id": tavily_id}


def run_eval(*, real_llm: bool, source_db: Path | None, output: Path | None, live_tavily: bool = False) -> int:
    commit = subprocess.run(
        ["git", "-C", str(_REPO_ROOT), "rev-parse", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()[:12]
    engine = "真实大模型" if real_llm else "离线桩"
    print(f"\n🚀 睡梦调优（Sleep Tuning）5 场景闭环验收 | 引擎：{engine} | base={commit}")

    now = datetime.combine(date(2026, 2, 10), time(2, 30), tzinfo=timezone.utc)
    day = now.date().isoformat()
    scenarios: list[dict[str, Any]] = []

    with workspace_clock(lambda: now), tempfile.TemporaryDirectory(prefix="mica_tuning_eval_") as tmp:
        env = sim._create_sandbox(
            Path(tmp) / "ws", _zero_config_profile(),
            real_llm=real_llm, source_db=source_db, use_cache=False,
        )
        ws = env["ws"]
        tuning: SleepTuningService = env["sleep_tuning"]
        discovery = env["discovery"]
        audit = _install_tuning_model_spy(env["settings"], real_llm=real_llm)
        ids = _seed_tuning_evidence(env, day=day)

        # ------------------------------------------------------------------
        # 场景 1：阶段 1 匿名化 + 本地 >=3 独立人工没用 + knowledge_questions 本地保护
        # ------------------------------------------------------------------
        ref_out = tuning.refresh(use_model=True, force=True)
        plan = ref_out.get("plan") or tuning.get_plan()
        dom_block = next(
            (d for d in (plan.get("screening", {}).get("domains") or []) if d.get("domain") == _REAL_DOMAIN),
            None,
        )
        proposed_terms = {item["term"] for item in (dom_block or {}).get("add_exclude", [])}
        proposed_lower = {t.casefold() for t in proposed_terms}
        s1_ok = (
            len(audit["privacy_leaks"]) == 0
            and audit["stage1_calls"] >= 1
            and "promoblast" in proposed_lower
            and "twohitnoise" not in proposed_lower
            and _QUESTION_TERM.casefold() not in proposed_lower
            and "cpothermal" not in proposed_lower
        )
        scenarios.append({
            "id": "stage1_privacy_and_local_guard",
            "name": "1. 阶段1匿名化与保护词门禁",
            "passed": s1_ok,
            "detail": (
                f"外发泄漏={len(audit['privacy_leaks'])}，"
                f"提词={sorted(proposed_terms)}（PromoBlast命中/2次词拦截/问题词保护/正评保护）"
            ),
            "metrics": {
                "privacy_leaks": len(audit["privacy_leaks"]),
        "llm_calls": audit["calls"],
        "stage1_calls": audit["stage1_calls"],
        "stage2_calls": audit["stage2_calls"],
        "input_tokens": audit["input_tokens"],
        "output_tokens": audit["output_tokens"],
                "leak_details": list(audit["privacy_leaks"]),
                "proposed_terms": sorted(proposed_terms),
            },
        })

        # ------------------------------------------------------------------
        # 场景 2：L1 0-Token 排除词真实降噪收益 + 正评 0 误杀 + revert 完整回滚
        # ------------------------------------------------------------------
        apply_s1 = tuning.apply({
            "policy_revision_id": plan["policy_revision_id"],
            "evidence_fingerprint": plan["evidence_fingerprint"],
            "window_days": plan["window_days"],
            "screening_updates": [{"domain": _REAL_DOMAIN, "add_exclude": ["PromoBlast"], "remove_exclude": []}],
            "source_actions": [],
        })
        batch_s1 = apply_s1.get("batch_id") or ""
        # 注入次日留出池：4 篇高价值好文 + 4 篇 PromoBlast 噪音 + 4 篇普通技术文
        now = now + timedelta(hours=6)
        ts_hold = _now()
        hold_cids_spam, hold_cids_pos = [], []
        spam_specs = [
            ("光互连实证领域 PromoBlast 展会折扣门票", "PromoBlast 限时促销光通信大会优惠码与赞助展位通知。"),
            ("光互连实证领域 PromoBlast 供应商榜单软文", "PromoBlast 商业推广合作厂商年度排名广告。"),
            ("光互连实证领域 PromoBlast 白皮书下载引流", "PromoBlast 免费领取营销白皮书注册表单推广。"),
            ("光互连实证领域 PromoBlast 线上直播抽奖", "PromoBlast 商业直播间抽奖送礼与产品宣讲通知。"),
        ]
        pos_specs = [
            ("光互连实证领域 448G SerDes 误码率与功耗实测", "光互连实证领域 实测 448G PAM4 通道在 12cm 铜缆上的 BER 与 3.9 pJ/bit 能耗边界。"),
            ("光互连实证领域 硅光引擎共封装液冷热阻实验", "光互连实证领域 共封装光引擎在 65C 结温下的微通道液冷散热实验数据与失效拐点。"),
            ("光互连实证领域 LPO 线性驱动直连链路眼图退化分析", "光互连实证领域 无 DSP 线性光模块跨厂商互操作性测试与抖动预算分解。"),
            ("光互连实证领域 超大规模集群光交换机重配置延迟基准", "光互连实证领域 OCS 光路交换在十万卡训练中的微秒级切换开销实测对比。"),
        ]
        with ws.connection(write=True) as db:
            for i, (stitle, sexcerpt) in enumerate(spam_specs):
                cid_s = f"hold-spam-{i}"
                hold_cids_spam.append(cid_s)
                db.execute(
                    """INSERT INTO feed_candidates
                       (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
                       VALUES(?,?,?,?,?,?,?,?,0)""",
                    (cid_s, ids["rss_id"], stitle, f"https://hold.example/spam-{i}",
                     ts_hold, ts_hold, sexcerpt, "rss"),
                )
            for i, (ptitle, pexcerpt) in enumerate(pos_specs):
                cid_p = f"hold-pos-{i}"
                hold_cids_pos.append(cid_p)
                db.execute(
                    """INSERT INTO feed_candidates
                       (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
                       VALUES(?,?,?,?,?,?,?,?,0)""",
                    (cid_p, ids["rss_id"], ptitle, f"https://hold.example/pos-{i}",
                     ts_hold, ts_hold, pexcerpt, "rss"),
                )
        for _ in range(5):
            res_proc = discovery.process_now(request_model=True)
            if not res_proc.get("has_more"):
                break
        with ws.connection() as db:
            spam_rows = db.execute(
                f"SELECT decision, model_uid, reason FROM discovery_screenings WHERE candidate_id IN ({','.join('?'*len(hold_cids_spam))})",
                hold_cids_spam,
            ).fetchall()
            pos_rows = db.execute(
                f"SELECT decision, model_uid, reason FROM discovery_screenings WHERE candidate_id IN ({','.join('?'*len(hold_cids_pos))})",
                hold_cids_pos,
            ).fetchall()
        spam_l1_blocked = sum(
            1 for r in spam_rows
            if r["decision"] == "filtered"
            and not (r["model_uid"] or "").strip()
            and "promoblast" in (r["reason"] or "").casefold()
        )
        pos_false_positives = sum(
            1 for r in pos_rows if r["decision"] == "filtered" and not (r["model_uid"] or "").strip()
        )
        rev_s1 = tuning.revert(batch_s1) if batch_s1 else {"reverted": []}
        eff_after_rev = policy_for(env["settings"].get_domain_prompts(), _REAL_DOMAIN)
        reverted_clean = "promoblast" not in {w.casefold() for w in (eff_after_rev.get("exclude_keywords") or [])}
        s2_ok = (
            bool(batch_s1)
            and spam_l1_blocked == len(hold_cids_spam)
            and pos_false_positives == 0
            and reverted_clean
        )
        scenarios.append({
            "id": "l1_noise_intercept_and_zero_fp",
            "name": "2. L1 0-Token降噪与0误杀/回滚",
            "passed": s2_ok,
            "detail": (
                f"L1拦截噪音={spam_l1_blocked}/{len(hold_cids_spam)}，"
                f"正评误杀={pos_false_positives}/{len(hold_cids_pos)}，撤销回滚={'干净' if reverted_clean else '失败'}"
            ),
            "metrics": {
                "l1_spam_blocked": spam_l1_blocked,
                "l1_spam_total": len(hold_cids_spam),
                "positive_false_positives": pos_false_positives,
                "reverted_clean": reverted_clean,
            },
        })

        # ------------------------------------------------------------------
        # 场景 3：阶段 2 改词、require_trial 门禁、Tavily 试采放行与应用/撤销
        # ------------------------------------------------------------------
        col_rows = plan.get("collection", {}).get("rows") or []
        tav_row = next((r for r in col_rows if r.get("source_id") == ids["tavily_id"]), None)
        proposed_q = (tav_row or {}).get("proposed_query") or "optical interconnect CPOThermal benchmark"

        # 3a. 未试采直接 apply(require_trial=True) 必须被拦
        blocked_without_trial = False
        plan_latest = tuning.get_plan()
        try:
            res_un = tuning.apply({
                "policy_revision_id": plan_latest["policy_revision_id"],
                "evidence_fingerprint": plan_latest["evidence_fingerprint"],
                "window_days": plan_latest["window_days"],
                "require_trial": True,
                "screening_updates": [],
                "source_actions": [{"source_id": ids["tavily_id"], "action": "edit_query", "new_query": proposed_q}],
            })
            blocked_without_trial = any(
                it.get("status") in ("blocked", "error", "skipped", "conflict") for it in (res_un.get("results") or [])
            ) and not res_un.get("applied")
        except Exception:
            blocked_without_trial = True

        # 3b. 执行 Tavily 试采（离线桩模拟探测结果，验证纯关键词放行与样本标题返回）
        orig_probe = env["sources"].trial_fetch
        if not live_tavily:
            env["sources"].trial_fetch = lambda *a, **kw: {
                "entries": [
                    {"title": "CPOThermal 448G Benchmark Paper", "url": "https://arxiv.org/abs/2602.99901"},
                    {"title": "Optical Interconnect Thermal Limit", "url": "https://arxiv.org/abs/2602.99902"},
                ],
                "query_meta": {"provider": "tavily"},
            }
        try:
            trial_res = tuning.trial_query(ids["tavily_id"], proposed_q)
        finally:
            env["sources"].trial_fetch = orig_probe

        trial_passed = (
            trial_res.get("verification_status") == "verified"
            and bool(trial_res.get("allow_default_replace"))
            and len(trial_res.get("entries") or []) > 0
        )
        # 3c. 试采通过后 apply(require_trial=True) 成功，再 revert 还原原检索词
        plan_after_trial = tuning.get_plan()
        apply_s2 = tuning.apply({
            "policy_revision_id": plan_after_trial["policy_revision_id"],
            "evidence_fingerprint": plan_after_trial["evidence_fingerprint"],
            "window_days": plan_after_trial["window_days"],
            "require_trial": True,
            "screening_updates": [],
            "source_actions": [{"source_id": ids["tavily_id"], "action": "edit_query", "new_query": proposed_q}],
        })
        batch_s2 = apply_s2.get("batch_id") or ""
        applied_s2_ok = bool(batch_s2) and any(
            it.get("status") == "applied" for it in (apply_s2.get("results") or [])
        )
        if batch_s2:
            tuning.revert(batch_s2)
        with ws.connection() as db:
            url_after_rev = db.execute("SELECT url FROM feed_sources WHERE id=?", (ids["tavily_id"],)).fetchone()[0]
        s2_reverted = "q=optical+interconnect" in url_after_rev
        s3_ok = (
            len(audit["privacy_leaks"]) == 0
            and audit["stage2_calls"] >= 1
            and blocked_without_trial
            and trial_passed
            and applied_s2_ok
            and s2_reverted
        )
        scenarios.append({
            "id": "stage2_query_rewrite_trial_and_revert",
            "name": "3. 阶段2改词/试采门禁/回滚",
            "passed": s3_ok,
            "detail": (
                f"未试采拦截={'是' if blocked_without_trial else '否'}，"
                f"Tavily试采={trial_res.get('verification_status')}({trial_res.get('count', 0)}篇)，"
                f"应用={'成功' if applied_s2_ok else '失败'}，回滚={'干净' if s2_reverted else '失败'}"
            ),
            "metrics": {
                "blocked_without_trial": blocked_without_trial,
                "trial_status": trial_res.get("verification_status"),
                "trial_entries": len(trial_res.get("entries") or []),
                "applied_ok": applied_s2_ok,
                "reverted_clean": s2_reverted,
            },
        })

        # ------------------------------------------------------------------
        # 场景 4：run_if_due() 打卡表指数退避与 3 次上限（杜绝每分钟空转）
        # ------------------------------------------------------------------
        now = datetime.now(timezone.utc)
        retry_day = now.date().isoformat()
        # 先写入当日 sleep_review_runs 完成记录，使 run_if_due 进入调优阶段
        with ws.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO sleep_review_runs(day,started_at,finished_at,result_json) VALUES(?,?,?,?)",
                (retry_day, _now(), _now(), _json({"status": "reviewed"})),
            )
        orig_refresh = tuning.refresh
        refresh_calls = 0
        def _failing_refresh(**kw: Any) -> dict[str, Any]:
            nonlocal refresh_calls
            refresh_calls += 1
            raise RuntimeError("simulated_429_tpm_exhausted")
        tuning.refresh = _failing_refresh  # type: ignore[method-assign]
        try:
            # 第 1 次触发失败 -> 写入 failed, attempts=1, next_retry_at=+10m
            try:
                tuning.run_if_due(use_model=False, day=retry_day)
            except RuntimeError:
                pass
            # 立即再次触发 -> 必须在退避期跳过（retry_deferred，杜绝每分钟空转）
            r_backoff = tuning.run_if_due(use_model=False, day=retry_day)
            no_spin = (r_backoff.get("status") == "retry_deferred") and refresh_calls == 1
            # 模拟第 1、2 次退避窗口到期 -> 执行第 2、3 次失败 -> 达到 3 次上限后不再重跑
            for _ in range(2):
                with ws.connection(write=True) as db:
                    db.execute(
                        "UPDATE sleep_tuning_runs SET next_retry_at='2000-01-01T00:00:00+00:00' WHERE sleep_day=?",
                        (retry_day,),
                    )
                try:
                    tuning.run_if_due(use_model=False, day=retry_day)
                except RuntimeError:
                    pass
            r_capped = tuning.run_if_due(use_model=False, day=retry_day)
            capped_ok = (r_capped.get("status") == "already_ran") and refresh_calls == 3
        finally:
            tuning.refresh = orig_refresh  # type: ignore[method-assign]
        s4_ok = no_spin and capped_ok
        scenarios.append({
            "id": "run_if_due_backoff_and_retry_cap",
            "name": "4. 打卡表退避与3次重试上限",
            "passed": s4_ok,
            "detail": (
                f"退避期拦截空转={'是' if no_spin else '否'}，"
                f"达到3次上限停跑={'是' if capped_ok else '否'}"
            ),
            "metrics": {"no_spin_during_backoff": no_spin, "stopped_at_cap": capped_ok},
        })

        # ------------------------------------------------------------------
        # 场景 5：无方向领域级三段漏斗（windows 防白屏 + 无日期 query_version + 外网授权门）
        # ------------------------------------------------------------------
        sr: SleepReview = env["sleep_review"]
        diag = sr._direction_diagnostics(_now())
        d_items = diag.get("items") or []
        has_windows_and_dateless = bool(d_items) and all(
            isinstance(it.get("windows"), list)
            and isinstance(it.get("samples"), list)
            and retry_day not in str(it.get("query_version") or "")
            for it in d_items
        )
        # 写入 sleep_review_runs 并检查 auto_search=False 时 source_focus() 不放行领域外网寻源
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT OR REPLACE INTO sleep_review_runs(day,started_at,finished_at,result_json)
                   VALUES(?,?,?,?)""",
                (retry_day, _now(), _now(), _json({
                    "status": "reviewed",
                    "direction_diagnostics": {
                        "profile_revision": "rev-1",
                        "items": [{
                            "direction_id": "", "name": _REAL_DOMAIN, "domain": _REAL_DOMAIN,
                            "query": "", "query_version": f"domain-gap-v2:rev-1:{_REAL_DOMAIN}:supply_shortfall",
                            "status": "shortfall", "classification": "supply_shortfall",
                            "collected_unique": 1, "screened_unique": 1, "evaluated_unique": 0, "positive_unique": 0,
                            "collection_errors": 0, "suggestion": "供给偏少",
                        }],
                    },
                })),
            )
        with ws.connection() as db:
            ov = SleepReview.overview(db)
        ov_backfilled = bool(ov) and isinstance(
            (ov.get("direction_diagnostics") or {}).get("items", [{}])[0].get("windows"), list
        )
        focus_blocked = sr.source_focus(retry_day)
        auth_gate_ok = len(focus_blocked) == 0
        s5_ok = has_windows_and_dateless and ov_backfilled and auth_gate_ok
        scenarios.append({
            "id": "domain_gap_diagnostics_and_auth_gate",
            "name": "5. 领域漏斗/防白屏/外网授权门",
            "passed": s5_ok,
            "detail": (
                f"windows字段齐={'是' if has_windows_and_dateless else '否'}，"
                f"旧库回填={'是' if ov_backfilled else '否'}，"
                f"未授权拦外网寻源={'是' if auth_gate_ok else '否'}"
            ),
            "metrics": {
                "has_windows_and_dateless": has_windows_and_dateless,
                "overview_backfilled": ov_backfilled,
                "auth_gate_blocked": auth_gate_ok,
            },
        })

    passed_count = sum(1 for s in scenarios if s["passed"])
    all_passed = passed_count == len(scenarios)
    verdict = "通过" if all_passed else "失败"

    table_rows = [
        [s["name"], "✅ 通过" if s["passed"] else "❌ 失败", s["detail"]]
        for s in scenarios
    ]
    print(_render_box(["验收场景", "状态", "实测指标与详情"], table_rows, ["left", "center", "left"]))
    print(f"\n=== 睡梦调优结论：{verdict}（{passed_count}/{len(scenarios)} 场景通过，外发隐私泄漏 {len(audit['privacy_leaks'])}，模型调用 {audit['calls']} 次 / tokens {audit['input_tokens']}+{audit['output_tokens']}）===")

    report = {
        "base_commit": commit,
        "engine": engine,
        "verdict": verdict,
        "passed_scenarios": passed_count,
        "total_scenarios": len(scenarios),
        "privacy_leaks": len(audit["privacy_leaks"]),
        "llm_calls": audit["calls"],
        "stage1_calls": audit["stage1_calls"],
        "stage2_calls": audit["stage2_calls"],
        "input_tokens": audit["input_tokens"],
        "output_tokens": audit["output_tokens"],
        "l1_spam_blocked": scenarios[1]["metrics"]["l1_spam_blocked"],
        "l1_spam_total": scenarios[1]["metrics"]["l1_spam_total"],
        "positive_false_positives": scenarios[1]["metrics"]["positive_false_positives"],
        "scenarios": scenarios,
    }
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_json(report), encoding="utf-8")
        print(f"详细结果已写入 {output}")
    return 0 if all_passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="睡梦调优（Sleep Tuning）端到端闭环验收评测")
    parser.add_argument("--real-llm", action="store_true", help="阶段 1/2 直连线上模型池")
    parser.add_argument("--source-db", type=Path, default=_REPO_ROOT / ".data" / "runtime.sqlite", help="--real-llm 线上 runtime.sqlite 路径（默认 .data/runtime.sqlite）")
    parser.add_argument("--live-tavily", action="store_true", help="场景 3b 真实联网调用 Tavily 试采（默认本地模拟探针，避免合成词无公网结果）")
    parser.add_argument(
        "--output",
        type=Path,
        default=_REPO_ROOT / "scripts" / "eval_reports" / "tuning" / "sleep_tuning_eval.json",
    )
    args = parser.parse_args()
    if args.real_llm and not args.source_db.exists():
        print(f"❌ 找不到线上数据库：{args.source_db}（可通过 --source-db 指定其他路径）")
        return 2
    return run_eval(real_llm=args.real_llm, source_db=args.source_db, output=args.output, live_tavily=args.live_tavily)


if __name__ == "__main__":
    raise SystemExit(main())

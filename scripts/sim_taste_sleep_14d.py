"""Mica 离线纵向对照回放脚本：支持「合成难例 / 真实数据」与「规则桩 / 真实大模型」对照评测。

运行方式（在仓库根目录）：
1. 合成难例回归（0 Token，确定性桩）：
    python3 scripts/sim_taste_sleep_14d.py --days 14 --seed 42

2. 真实历史数据 + 真实大模型（真刀真枪验收，无假桩、无合成噪音）：
    python3 scripts/sim_taste_sleep_14d.py --dataset real_dataset.json --real-llm
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sqlite3
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.briefing import BriefingService
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.inbox import InboxService
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.source_excerpt import grounded_criterion_matches, source_ranking_quotes
from mica.knowledge.taste import TasteModelService, extract_concepts, normalize_concept
from mica.knowledge.taste_scoring import verified_preference_quote
from mica.knowledge.usage import ARTICLE_VERDICTS, UsageStore, canonical_article_key
from mica.knowledge.workspace import WorkspaceStore, _json, _now, workspace_clock


# ==============================================================================
# 0. 中文终端等宽表格渲染工具（解决中英文混排错位问题）
# ==============================================================================

def _display_width(text: str) -> int:
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return width


def _pad(text: str, target_width: int, align: str = "left") -> str:
    pad_len = max(0, target_width - _display_width(text))
    if align == "right":
        return " " * pad_len + text
    if align == "center":
        left = pad_len // 2
        return " " * left + text + " " * (pad_len - left)
    return text + " " * pad_len


def _render_table(headers: list[str], rows: list[list[str]], aligns: list[str] | None = None) -> str:
    aligns = aligns or ["left"] * len(headers)
    widths = [_display_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], _display_width(cell))

    def _line(left: str, mid: str, right: str) -> str:
        return left + mid.join("─" * (w + 2) for w in widths) + right

    def _row(cells: list[str], row_aligns: list[str]) -> str:
        parts = [f" {_pad(c, widths[i], row_aligns[i])} " for i, c in enumerate(cells)]
        return "│" + "│".join(parts) + "│"

    lines = [
        _line("┌", "┬", "┐"),
        _row(headers, ["center"] * len(headers)),
        _line("├", "┼", "┤"),
    ]
    for r in rows:
        lines.append(_row(r, aligns))
    lines.append(_line("└", "┴", "┘"))
    return "\n".join(lines)


# ==============================================================================
# 1. 隐藏用户真值（Hidden Persona）：对系统不可见，负责每天打分并作为评测标准
# ==============================================================================

@dataclass(frozen=True)
class SimArticle:
    url: str
    title: str
    excerpt: str
    domain: str
    true_gain: int      # 3=强正例, 1=弱正例, 0=负例/水文
    true_verdict: str   # high_value / useful / too_shallow / irrelevant
    source_url: str = ""
    adapter: str = "rss"


def build_day_candidates(day_idx: int, rng: random.Random, drift_day: int) -> list[SimArticle]:
    """每天生成 14 篇候选：跨日互素语境轮转防自去重，含高质感跑偏难例与兴趣漂移。"""
    core_concepts = (
        ["coherent-dsp", "448g-serdes"] if day_idx < drift_day else ["silicon-photonics", "co-packaged-optics"]
    )
    experiments = (
        "receiver equalization", "laser thermal", "link power", "coupling loss",
        "clock recovery", "eye margin", "jitter tolerance", "chromatic dispersion",
        "phase noise", "modulator linearity", "waveguide insertion", "forward error",
        "crosstalk cancellation",
    )
    platforms = (
        "switchasic", "siliconinterposer", "opticalengine", "backplane", "coppertrace",
        "photonicchip", "waferscale", "substratemodule", "transceiver", "retimerboard",
        "osfpmodule", "qsfpdd", "glasssubstrate", "rackfabric", "serdeslane",
        "packagecarrier", "chipletbridge",
    )
    angles = (
        "market forecast", "adoption timeline", "ecosystem survey", "supply chain",
        "standardization status", "roadmap summary", "vendor landscape", "executive briefing",
        "conference recap", "quarterly outlook", "deployment trends", "industry overview",
        "analyst commentary", "primer guide",
    )
    vtags = (
        "whitepaper", "keynote", "showcase", "datasheet", "brochure",
        "presskit", "advertorial", "spotlight", "newsletter", "digest", "announcer",
    )
    arches = (
        "thermal dissipation", "substrate routing", "power delivery", "signal integrity",
        "mechanical stress", "optical alignment", "reflow solder", "heat spreader",
        "via transition", "impedance control", "shielding layout", "connector pitch",
        "fanout density",
    )
    senses = (
        "bridge truss", "tunnel lining", "pipeline corrosion", "wind turbine",
        "railway track", "offshore cable", "dam wall", "seismic fault",
        "glacier borehole", "building foundation", "aircraft wing", "reactor vessel",
        "subsea trench", "mine shaft",
    )

    pool: list[SimArticle] = []

    # 每日 2 篇权威 arXiv 强正例（稳定进 Top-2，为睡梦提供初始定量对照证据）
    for i in range(2):
        c = core_concepts[i % len(core_concepts)]
        exp = experiments[(day_idx * 3 + i) % len(experiments)]
        plat = platforms[(day_idx * 5 + i) % len(platforms)]
        pool.append(
            SimArticle(
                url=f"https://arxiv.org/abs/2601.{10000 + day_idx * 100 + i}",
                title=f"{c.upper()} {exp} measurements on {plat} at {18 + day_idx} dB",
                excerpt=(
                    f"Measured 1e-12 BER and 4.8pJ/bit for {c} with {exp} on {plat} testbed: "
                    f"reduces link power by {16 + day_idx + i}% compared to conventional NRZ baseline "
                    f"under {18 + day_idx} dB channel loss across full thermal corner."
                ),
                domain="光互连",
                true_gain=3,
                true_verdict="high_value",
                source_url="https://export.arxiv.org/rss/cs.AR",
                adapter="academic_arxiv",
            )
        )

    # 每日 4 篇浅层行业概览水文
    for i in range(4):
        c = core_concepts[i % len(core_concepts)]
        ang = angles[(day_idx * 4 + i) % len(angles)]
        plat = platforms[(day_idx * 7 + i + 3) % len(platforms)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-shallow-{i}",
                title=f"Overview of {c.upper()} {ang} for {plat} #{10 + day_idx}{i}",
                excerpt=f"High-level overview of {c} {ang} across {plat} without bench data.",
                domain="光互连",
                true_gain=0,
                true_verdict="too_shallow",
            )
        )

    # 每日 5 篇高质感噪音：3 篇重复关键词厂商炒作（实时反馈可压制）+ 2 篇同源每日换皮无对照快讯（仅睡梦结构化规则可泛化压制）
    for i in range(5):
        noise_term = "press-hype" if i % 2 == 0 else "market-fluff"
        c = core_concepts[i % len(core_concepts)]
        if i < 3:
            vtag = vtags[(day_idx * 3 + i) % len(vtags)]
            plat = platforms[(day_idx * 11 + i + 6) % len(platforms)]
            pool.append(
                SimArticle(
                    url=f"https://sim-optics.org/d{day_idx}-noise-{i}",
                    title=f"{c.upper()} {noise_term} {vtag} on {plat} #{10 + day_idx}{i}",
                    excerpt=(
                        f"Promotional {noise_term} {vtag} benchmark figure of {11 + i} dB for {c} on {plat}, "
                        f"highlighting commercial deployment claims and executive roadmap without methodology."
                    ),
                    domain="光互连",
                    true_gain=0,
                    true_verdict="irrelevant",
                    source_url="https://export.arxiv.org/rss/cs.NI",
                    adapter="academic_arxiv",
                )
            )
        else:
            sense = senses[(day_idx * 2 + i) % len(senses)]
            fresh_tag = f"fieldnote{day_idx}y{i}"
            fplat = platforms[(day_idx * 5 + i + 2) % len(platforms)]
            pool.append(
                SimArticle(
                    url=f"https://openalex.org/W{300000 + day_idx * 100 + i}",
                    title=f"{c.upper()} {fresh_tag} {sense} {fplat}",
                    excerpt=(
                        f"Measured {12 + day_idx + i} dB raw reading in {fresh_tag} on {c} {sense} "
                        f"for {fplat} across extended regional infrastructure corridors, "
                        f"summarizing qualitative architectural notes and single-point lab observations."
                    ),
                    domain="光互连",
                    true_gain=0,
                    true_verdict="irrelevant",
                    source_url="https://export.arxiv.org/rss/physics.optics",
                    adapter="academic_arxiv",
                )
            )

    # 每日 3 篇同源同方向定量对照好文（与无对照快讯共用一手源，初始略低 0.13 分，检验睡梦规则转正后捞回）
    for i in range(3):
        c = core_concepts[i % len(core_concepts)]
        novel_c = f"novelopticd{day_idx}x{i}"
        arch = arches[(day_idx * 3 + i) % len(arches)]
        plat = platforms[(day_idx * 9 + i + 10) % len(platforms)]
        pj = f"{2.6 + 0.1 * day_idx + 0.03 * i:.2f}pJ/bit"
        pool.append(
            SimArticle(
                url=f"https://openalex.org/W{400000 + day_idx * 100 + i}",
                title=f"{c.upper()} {novel_c} {arch} on {plat} #{10 + day_idx}{i}",
                excerpt=(
                    f"Measured {pj} on {c} {novel_c} {arch}: "
                    f"reduces power by {18 + day_idx + i}% compared to NRZ baseline under {20 + day_idx} dB channel loss."
                ),
                domain="光互连",
                true_gain=2,
                true_verdict="useful",
                source_url="https://export.arxiv.org/rss/physics.optics",
                adapter="academic_arxiv",
            )
        )

    rng.shuffle(pool)
    return pool


# ==============================================================================
# 2. 离线确定性桩（仅在未开启 --real-llm 时使用）
# ==============================================================================

_STUB_SEMANTIC_PREF = "优先保留包含实测基线对照与测试条件的深度材料"
_STUB_SEMANTIC_MATCH_WHEN = "文章给出与基线方案的定量实测对比结果及明确测试条件或负载范围"
_STUB_SEMANTIC_NOT_ENOUGH = "仅有单点指标宣称、定性架构概述或厂商路线图宣传，缺乏基线对照实验"


_HYPE_MARKERS = ("press kit", "promotional", "roadmap", "marketing", "advertorial", "软文", "宣传稿", "通稿")


def extract_semantic_quote(sources: list[str]) -> str:
    """盲标（不看任何真值标签）从原文片段中提取符合基线实测对照且排除厂商宣传稿的连续逐字引文（12–240字符）。"""
    for src in sources:
        if not isinstance(src, str) or len(src.strip()) < 12:
            continue
        for q in source_ranking_quotes(src, max_sentence_chars=240, all_matches=True):
            low = q.casefold()
            if any(m in low for m in _HYPE_MARKERS):
                continue
            if grounded_criterion_matches("quantitative_comparison", q):
                verified = verified_preference_quote(q, [src])
                if verified:
                    return verified
    return ""


def extract_semantic_segment(excerpt_map: dict[str, str]) -> str:
    """盲标（不看任何真值标签）从分段原文 dict({"S001": ...}) 中找出符合基线实测对照的段号。"""
    for seg_id, seg_text in excerpt_map.items():
        if extract_semantic_quote([seg_text]):
            return seg_id
    return ""


def stub_observe_preferences(
    excerpt: str | dict[str, str],
    observations: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """离线盲标观测器：对齐 e4838c2 分段编号协议（dict -> evidence: S001；str -> quote）。"""
    if not observations:
        return []
    if isinstance(excerpt, dict):
        seg_id = extract_semantic_segment(excerpt)
        return [
            {"id": obs["id"], "status": "match", "evidence": seg_id}
            if seg_id else {"id": obs["id"], "status": "miss"}
            for obs in observations
        ]
    quote = extract_semantic_quote([excerpt])
    return [
        {"id": obs["id"], "status": "match", "quote": quote}
        if quote else {"id": obs["id"], "status": "miss", "quote": ""}
        for obs in observations
    ]


def build_stub_semantic_rules(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """对齐 semantic_v1（_REVIEW_SCHEMA=4）协议的离线盲标睡梦归纳桩。"""
    rules: list[dict[str, Any]] = []
    articles = payload.get("articles") or []
    for scope in payload.get("scopes") or []:
        if len(rules) >= 2:
            break
        existing = set(scope.get("existing") or [])
        if _STUB_SEMANTIC_PREF in existing:
            continue
        sid = scope["id"]
        scoped = [a for a in articles if a.get("scope_id") == sid]
        positives = []
        for a in scoped:
            if a.get("vote") not in ("high_value", "useful"):
                continue
            q = extract_semantic_quote(a.get("sources") or [])
            if q:
                positives.append((a, q))
        if len(positives) < 2:
            continue
        # 优先选含本轮样本且满足同分支或至少两个非空分支的独立正评对
        chosen: list[tuple[dict[str, Any], str]] = []
        used_norms: set[str] = set()
        positives.sort(key=lambda item: (not bool(item[0].get("current")), item[0]["id"]))
        for a, q in positives:
            norm = " ".join(q.split()).casefold()
            if norm in used_norms:
                continue
            if chosen:
                branches = {chosen[0][0].get("branch"), a.get("branch")}
                if len(branches) > 1 and None in branches:
                    continue
            chosen.append((a, q))
            used_norms.add(norm)
            if len(chosen) == 2:
                break
        if len(chosen) < 2:
            continue
        contrasts = [
            a["id"] for a in scoped
            if a.get("vote") in ("too_shallow", "irrelevant")
        ][:2]
        cited_current = any(a.get("current") for a, _ in chosen) or any(
            a.get("current") and a["id"] in contrasts for a in scoped
        )
        if not cited_current:
            continue
        rules.append({
            "preference": _STUB_SEMANTIC_PREF,
            "match_when": _STUB_SEMANTIC_MATCH_WHEN,
            "not_enough": _STUB_SEMANTIC_NOT_ENOUGH,
            "support": [{"id": a["id"], "quote": q} for a, q in chosen],
            "contrast_ids": contrasts,
            "counterexample_ids": [],
        })
    return rules


class _ReplaySettings(SettingsStore):
    def get_model_pool(self) -> dict[str, Any]:
        return {
            "models": [{"uid": "replay", "enabled": True, "api_key_configured": True}],
            "apps": {"screening": ["replay"]},
            "app_configs": {"screening": {"workers": 1}},
        }

    def invoke_pool_model(self, *, app: str, messages: list[dict[str, str]], **_options: Any) -> dict[str, Any]:
        if app != "screening":
            raise RuntimeError(f"Unexpected model app in offline replay: {app}")
        result = []
        for row in json.loads(messages[0]["content"]):
            raw_excerpt = "".join(row["excerpt"].values()) if isinstance(row["excerpt"], dict) else row["excerpt"]
            summary = raw_excerpt[:440]
            low = f"{row['title']} {summary}".casefold()
            measured = any(token in low for token in ("measured", "measurements", "benchmark", "实测", "tbps", "gbps", "tok/s"))
            overview = any(token in low for token in ("overview", "without bench", "概览", "primer"))
            deep_dive = "deep dive" in low or "novelopticd" in low or "fieldnote" in low
            sig_type = "trend" if overview else (
                "deep_dive" if (deep_dive or not measured) else "benchmark"
            )
            item: dict[str, Any] = {
                "index": row["index"], "keep": True, "reason": "离线短摘", "title": row["title"][:180],
                "summary": summary, "topic": row["domain"][:60],
                "relevance": 4.0, "novelty": 3.5,
                "depth": 2 if overview else 4,
                "signal_type": sig_type,
                "evidence_level": "secondary" if overview else "primary",
                "concepts": extract_concepts(f"{row['title']} {summary}", limit=6),
                "core_result": summary[:160] if measured else "",
                "core_result_evidence": summary if measured else "",
            }
            if row.get("observations"):
                item["preference_matches"] = stub_observe_preferences(row["excerpt"], row["observations"])
            result.append(item)
        return {"reply": _json(result), "output_language": "source"}


class _SimReviewModel:
    """对齐现行 SleepReview semantic_v1 协议（_REVIEW_SCHEMA=4）的离线确定性桩。"""

    def invoke_bounded_review(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        max_input_tokens: int,
        max_output_tokens: int,
        before_send: Any = None,
        validate_reply: Any = None,
        attempt_usage: Any = None,
        prepare_messages: Any = None,
        timeout_override: int = 0,
    ) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        rules = build_stub_semantic_rules(payload)
        reply = json.dumps({"rules": rules}, ensure_ascii=False)
        if validate_reply:
            validate_reply(reply)
        return {"reply": reply, "input_tokens": 300, "output_tokens": 120}


# ==============================================================================
# 3. 沙盒环境与评测指标
# ==============================================================================

_SYNTHETIC_PROFILE = {
    "description": "高速光互连系统架构研究",
    "occupation": "系统架构师",
    "goal": "追踪高速互连实证边界",
    "domains": ["光互连"],
    "depth": "practical",
    "languages": ["zh", "en"],
    "task_title": "光互连演进评估",
    "task_question": "实测功耗与误码率边界",
    "private_constraints": "",
    "output_kind": "research_memo",
    "discovery_directions": [
        {"id": "serdes", "domain": "光互连", "name": "高速收发",
         "terms": ["coherent-dsp", "448g-serdes"], "sleep_public_name": "高速收发"},
        {"id": "cpo", "domain": "光互连", "name": "共封装光学",
         "terms": ["silicon-photonics", "co-packaged-optics"], "sleep_public_name": "共封装光学"},
    ],
}

_SYNTHETIC_ZERO_CONFIG_PROFILE = {
    **{k: v for k, v in _SYNTHETIC_PROFILE.items() if k != "discovery_directions"},
    "discovery_directions": [],
}


def _copy_model_settings(source_db: Path, ws: WorkspaceStore, root: Path) -> None:
    sec = source_db.parent / ".secrets.json"
    if sec.exists():
        (root / ".secrets.json").write_bytes(sec.read_bytes())
    env_src = source_db.parent.parent / "config" / "secrets.env"
    if env_src.exists():
        # env_file 约定在 workspace 上级 config/（settings.py），三 arm 共享同一 tmp 父目录
        (root.parent / "config").mkdir(parents=True, exist_ok=True)
        (root.parent / "config" / "secrets.env").write_bytes(env_src.read_bytes())
    """只读读取线上数据库的 workspace_settings（含模型池与 API 配置）并注入沙盒。"""
    if not source_db.exists():
        raise FileNotFoundError(f"找不到线上数据库: {source_db}")
    src = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True)
    try:
        rows = src.execute("SELECT key, value, revision_id, updated_at FROM workspace_settings").fetchall()
    finally:
        src.close()
    # 只拷贝模型池与模型路由配置，严禁把线上 domain_prompts / search / sleep_tuning_* / 渠道配置带入干净评测沙盒
    allow_keys = {"model", "model_pool"}
    copied = 0
    with ws.connection(write=True) as db:
        for key, value, rev, updated_at in rows:
            if key not in allow_keys:
                continue
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings (key, value, revision_id, updated_at) VALUES (?,?,?,?)",
                (key, value, rev, updated_at),
            )
            copied += 1
    if copied == 0:
        raise RuntimeError(f"未能从 {source_db} 的 workspace_settings 中读取到任何模型配置")


def _create_sandbox(
    root: Path,
    profile: dict[str, Any],
    *,
    real_llm: bool = False,
    source_db: Path | None = None,
    base_taste_provider: Any = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    # worker_settings 已收口至 runtime_config（defaults.toml 默认 72h），沙盒须通过 runtime.toml 锁定 24h 窗口
    (root / "runtime.toml").write_text("[briefing]\nwindow_hours = 24\n", encoding="utf-8")
    ws = WorkspaceStore(root)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()

    settings = SettingsStore(ws) if real_llm else _ReplaySettings(ws)
    settings.open()
    settings.profile_provider = profiles.current
    if real_llm:
        if not source_db:
            raise ValueError("开启 --real-llm 时必须通过 --source-db 指定线上 runtime.sqlite 路径")
        _copy_model_settings(source_db, ws, root)
        pool = settings.get_model_pool()
        enabled_models = [m for m in pool.get("models", []) if m.get("enabled") and m.get("api_key_configured")]
        if not enabled_models:
            raise RuntimeError("从线上库拷贝的模型池中没有已启用且配置了 API Key 的模型，无法运行 --real-llm")

    language = settings.get_output_language()
    settings.update_output_language({"language": "source", "revision_id": language["revision_id"]})
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    reading_sources = ReadingSources(ws)
    reading_sources.open()
    reading_reports = ReadingReports(ws, settings)
    reading_reports.open()
    questions = QuestionStore(ws, knowledge)
    questions.open()
    taste = TasteModelService(ws, profiles, usage, questions, settings)
    taste.open()

    class _RealReviewWrapper:
        def __init__(self, inner): self._inner = inner
        def invoke_bounded_review(self, **kwargs):
            import time as _t
            from mica.knowledge.workspace import WorkspaceError
            for attempt in range(1, 4):
                try:
                    return self._inner.invoke_bounded_review(**kwargs)
                except WorkspaceError as exc:
                    print(f"  ⚠️ 睡梦调用异常 (HTTP {exc.status}, 第{attempt}次): {exc}", flush=True)
                    if exc.status == 429 and attempt < 3:
                        _t.sleep(20)
                        continue
                    raise
    review_model = _RealReviewWrapper(settings) if real_llm else _SimReviewModel()
    sleep_review = SleepReview(ws, usage, review_model, sources, reading_sources, taste=taste)
    sleep_review.open()
    discovery = DiscoveryService(
        ws, sources, settings, taste_provider=base_taste_provider or taste.screening_context,
        sleep_review=sleep_review, profile_provider=profiles.current,
    )
    discovery.open()
    inbox = InboxService(ws)
    inbox.open()
    sleep_tuning = SleepTuningService(
        ws, settings, sources,
        profile_provider=profiles.current,
        taste_provider=lambda db: taste.current(),
    )
    sleep_tuning.open()
    briefing = BriefingService(
        ws, discovery, taste, usage, questions, knowledge, sources, inbox, reading_sources, settings
    )
    briefing.open()

    snap = profiles.save(profile=profile, revision_id=None)
    snap = profiles.review(revision_id=snap["draft"]["revision_id"])
    profiles.activate(revision_id=snap["draft"]["revision_id"])

    with ws.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        policy = json.loads(row[0])
        policy["timezone"] = "UTC"
        policy.setdefault("sleep", {}).update(enabled=True, use_model=True, auto_search=False)
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json(policy),))

    if real_llm and use_cache:
        import threading as _th
        _cache_path = _REPO_ROOT / "scripts" / "eval_reports" / "data" / ".llm_cache.json"
        _cache_path.parent.mkdir(parents=True, exist_ok=True)
        _lock = getattr(_create_sandbox, "_cache_lock", None)
        if _lock is None:
            _lock = _th.Lock()
            _create_sandbox._cache_lock = _lock
        _orig_invoke = settings.invoke_pool_model
        def _cached_invoke(*, app: str, messages: list[dict[str, str]], **options: Any) -> dict[str, Any]:
            pool = settings.get_model_pool()
            route_uids = (pool.get("apps") or {}).get(app) or []
            by_uid = {m.get("uid"): (m.get("model_id"), m.get("base_url")) for m in (pool.get("models") or [])}
            cache_payload = {
                "app": app,
                "system": options.get("system", ""),
                "model_uid": options.get("model_uid", ""),
                "pool_route": [by_uid.get(u) for u in route_uids],
                "messages": messages,
            }
            key = hashlib.sha256(json.dumps(cache_payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            with _lock:
                cache = json.loads(_cache_path.read_text(encoding="utf-8")) if _cache_path.exists() else {}
                if key in cache:
                    return cache[key]
            res = _orig_invoke(app=app, messages=messages, **options)
            with _lock:
                cache = json.loads(_cache_path.read_text(encoding="utf-8")) if _cache_path.exists() else {}
                cache[key] = res
                _cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            return res
        settings.invoke_pool_model = _cached_invoke  # type: ignore[method-assign]

    return {
        "ws": ws, "profiles": profiles, "settings": settings, "usage": usage,
        "questions": questions, "taste": taste, "sleep_review": sleep_review,
        "sleep_tuning": sleep_tuning, "briefing": briefing,
        "discovery": discovery, "sources": sources, "feeds": {}, "real_llm": real_llm,
    }


def _seed_articles(env: dict[str, Any], articles: list[SimArticle]) -> dict[str, str]:
    ts = _now()
    url_to_cid: dict[str, str] = {}
    rows = []
    for art in articles:
        cid = hashlib.sha256(art.url.encode()).hexdigest()[:32]
        domain_key = hashlib.sha256(art.domain.encode()).hexdigest()[:8]
        source = art.source_url or f"https://sim-optics.org/feeds/{domain_key}/all.xml"
        key = (art.domain, source, art.adapter)
        if key not in env["feeds"]:
            env["feeds"][key] = env["sources"].add(title=source[:100], domain=art.domain,
                                                    url=source, adapter=art.adapter)["id"]
        rows.append((cid, env["feeds"][key], art.title, art.url, ts, ts, art.excerpt, art.adapter))
        url_to_cid[art.url] = cid
    with env["ws"].connection(write=True) as db:
        db.executemany(
            """INSERT INTO feed_candidates
               (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
               VALUES (?,?,?,?,?,?,?,?,0)""",
            rows,
        )
    return url_to_cid


def _rank_day(env: dict[str, Any], day: str) -> tuple[list[str], dict[str, int]]:
    totals = {"evaluated": 0, "filtered": 0, "model_processed": 0, "pending": 0}
    for _ in range(20):
        result = env["discovery"].process_now(request_model=True)
        if not result.get("started") or any(result.get(key) for key in (
            "error", "failed", "interrupted", "waiting_for_model", "budget_exhausted",
        )):
            raise RuntimeError(f"{day} 筛选未完成: {result}")
        for key in ("evaluated", "filtered", "model_processed"):
            totals[key] += int(result.get(key) or 0)
        totals["pending"] = int(result.get("pending") or 0)
        if not result.get("has_more") or (
            int(result.get("processed") or 0) == 0 and int(result.get("filtered") or 0) == 0
        ):
            break
    else:
        raise RuntimeError(f"{day} 筛选超过 20 轮仍未完成: {result}")
    signals = env["briefing"].today_briefing(day=day)["signals"]
    urls = [next(member["url"] for member in card["members"] if member["is_primary"]) for card in signals]
    return urls, totals


def _ndcg_at_k(ranked_urls: list[str], gains: dict[str, int], k: int = 5) -> float:
    dcg = sum((2 ** gains.get(u, 0) - 1) / math.log2(idx + 2) for idx, u in enumerate(ranked_urls[:k]))
    ideal = sorted(gains.values(), reverse=True)[:k]
    idcg = sum((2 ** g - 1) / math.log2(idx + 2) for idx, g in enumerate(ideal))
    return dcg / idcg if idcg > 0 else 0.0


def _daily_metrics(urls: list[str], gains: dict[str, int], all_gains: dict[str, int]) -> dict[str, Any]:
    placed = urls[:5]
    return {
        "ndcg": _ndcg_at_k(placed, gains),
        "relevant": sum(gains.get(url, 0) > 0 for url in placed),
        "high_value": sum(gains.get(url, 0) >= 3 for url in placed),
        "total_ndcg": _ndcg_at_k(placed, all_gains),
        "total_relevant": sum(all_gains.get(url, 0) > 0 for url in placed),
        "total_high_value": sum(all_gains.get(url, 0) >= 3 for url in placed),
        "empty": 5 - len(placed),
        "carryover": sum(url not in gains for url in placed),
        "urls": placed,
    }


# ==============================================================================
# 4. 主循环与清晰表格报告
# ==============================================================================

_APPLIED_LABELS = {
    "concepts": "新偏好词",
    "depth": "深度底线",
    "keyword_feedback": "噪音词惩罚",
    "editorial_rules": "筛选条款",
}


def _load_timeline(days: int, seed: int, dataset: Path | None, max_per_day: int = 0, *, zero_config: bool = False) -> tuple[dict, list[list[SimArticle]], str]:
    if dataset:
        raw = dataset.read_bytes()
        payload = json.loads(raw)
        profile = payload["profile"]
        batches = [[SimArticle(**material) for material in batch] for batch in payload["days"]]
        digest = hashlib.sha256(raw).hexdigest()
    else:
        profile = _SYNTHETIC_ZERO_CONFIG_PROFILE if zero_config else _SYNTHETIC_PROFILE
        batches = [build_day_candidates(day, random.Random(f"{seed}:articles:{day}"), days // 2 + 1)
                   for day in range(1, days + 1)]
        digest = ""
    if not batches or not all(batches):
        raise ValueError("回放至少需要一天，每天必须有候选")
    identities = set()
    for article in (item for batch in batches for item in batch):
        if (not article.url.startswith(("http://", "https://")) or not article.title.strip() or not article.excerpt.strip()
                or type(article.true_gain) is not int or not 0 <= article.true_gain <= 3
                or article.true_verdict not in ARTICLE_VERDICTS or article.domain not in profile["domains"]):
            raise ValueError(f"无效的回放材料: {article.url}")
        key = canonical_article_key(url=article.url, target_type="candidate",
                                    target_id=article.url, visibility="public_source")
        if key in identities:
            raise ValueError(f"留出材料重复: {article.url}")
        identities.add(key)
    if max_per_day > 0:
        sampled_batches = []
        for idx, batch in enumerate(batches):
            if len(batch) <= max_per_day:
                sampled_batches.append(batch)
                continue
            pos = [a for a in batch if a.true_gain > 0]
            neg = [a for a in batch if a.true_gain == 0]
            rng_s = random.Random(f"{seed}:sample:{idx}")
            keep_neg = rng_s.sample(neg, max(0, max_per_day - len(pos)))
            merged = pos + keep_neg
            rng_s.shuffle(merged)
            sampled_batches.append(merged)
        batches = sampled_batches
    return profile, batches, digest


def _review_night(env: dict[str, Any], day: str, feedback_start: str) -> dict[str, Any]:
    before = env["taste"].current()
    env["sleep_review"].run(day=day, start=feedback_start, cutoff=_now(), use_model=True)
    with env["ws"].connection() as db:
        row = db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
    result = json.loads(row[0]) if row else {}
    if result.get("status") not in ("reviewed", "rules_only", "no_evidence"):
        if env.get("real_llm"):
            print(f"  ⚠️ {day} 睡梦返回 {result.get('status')}，已容错跳过不中断评测", flush=True)
            return {"status": result.get("status") or "error", "articles": result.get("articles", 0),
                    "requests": result.get("requests", 0), "taste_revision": before["revision"],
                    "applied": [], "verified_contributions": 0}
        raise RuntimeError(f"{day} 睡梦未完成: {result.get('status') or '缺少回执'}")
    after = env["taste"].current()
    if after["revision"] != result.get("taste_revision"):
        raise RuntimeError(f"{day} 睡梦回执未对应生效画像")
    before_sl = before.get("sleep_learning") or {}
    after_sl = after.get("sleep_learning") or {}
    changed = [
        key for key in ("concepts", "depth", "keyword_feedback")
        if (before_sl.get(key) or None) != (after_sl.get(key) or None)
    ]
    if (before.get("editorial_rules") or []) != (after.get("editorial_rules") or []):
        changed.append("editorial_rules")
    return {"status": result["status"], "articles": result["articles"], "requests": result["requests"],
            "taste_revision": after["revision"], "applied": changed,
            "verified_contributions": len(result.get("change_log", {}).get("contributions", []))}


def _fmt_diff(delta: int) -> str:
    if delta > 0:
        return f"+{delta} 篇 ↑"
    if delta < 0:
        return f"{delta} 篇 ↓"
    return "持平"


def _print_clear_report(daily: list[dict[str, Any]], is_synthetic: bool, drift_day: int) -> None:
    # 1. 每日明细表（含当日好文上限，避免 0 好文日造成误解）
    daily_headers = [
        "天数",
        "当日好文上限",
        "无反馈 (基准)",
        "仅实时反馈",
        "实时 + 睡梦",
        "比基准多推",
        "睡梦额外贡献",
        "当晚睡梦改动",
    ]
    daily_rows: list[list[str]] = []
    for idx, row in enumerate(daily, start=1):
        cap = row["ideal_relevant"]
        b = row["metrics"]["base"]["relevant"]
        r = row["metrics"]["rt"]["relevant"]
        s = row["metrics"]["sleep"]["relevant"]
        day_label = f"第 {idx:2d} 天"
        if is_synthetic and idx == drift_day:
            day_label += " [兴趣切换]"
        applied = [_APPLIED_LABELS.get(k, k) for k in row["sleep"]["applied"]]
        sleep_note = "、".join(applied) if applied else "无新改动"
        daily_rows.append([
            day_label,
            f"{cap} 篇",
            f"{b}/{cap}" if cap > 0 else "0/0",
            f"{r}/{cap}" if cap > 0 else "0/0",
            f"{s}/{cap}" if cap > 0 else "0/0",
            _fmt_diff(s - b),
            _fmt_diff(s - r),
            sleep_note,
        ])

    print("\n📋 一、每日 Top-5 好文召回明细（分子=Top-5 命中好文数，分母=当日池中最高可命中好文数）")
    print(_render_table(
        daily_headers,
        daily_rows,
        aligns=["left", "center", "center", "center", "center", "center", "center", "left"],
    ))

    # 2. 最终汇总对比表（Recall@5 + NDCG@5）
    valid_days = [r for r in daily if r["ideal_relevant"] > 0]
    total_cap = sum(r["ideal_relevant"] for r in daily)
    split = len(daily) // 2
    late = daily[split:]
    late_cap = sum(r["ideal_relevant"] for r in late)

    def _hits(rows: list[dict[str, Any]], arm: str) -> int:
        return sum(r["metrics"][arm]["relevant"] for r in rows)

    def _recall(rows: list[dict[str, Any]], cap: int, arm: str) -> float:
        return (_hits(rows, arm) / cap * 100.0) if cap > 0 else 0.0

    def _mean_ndcg(rows: list[dict[str, Any]], arm: str) -> float:
        v = [r["metrics"][arm]["ndcg"] for r in rows if r["ideal_relevant"] > 0]
        return (sum(v) / len(v)) if v else 0.0

    base_hits, rt_hits, sleep_hits = _hits(daily, "base"), _hits(daily, "rt"), _hits(daily, "sleep")
    base_ndcg, rt_ndcg, sleep_ndcg = _mean_ndcg(valid_days, "base"), _mean_ndcg(valid_days, "rt"), _mean_ndcg(valid_days, "sleep")

    summary_headers = ["对比方案", "累计召回好文", "Recall@5", "相比无反馈", "后半段 Recall@5", "平均 NDCG@5"]
    summary_rows = [
        [
            "1. 无反馈 (基准)",
            f"{base_hits}/{total_cap} 篇",
            f"{_recall(daily, total_cap, 'base'):5.1f}%",
            "—",
            f"{_recall(late, late_cap, 'base'):5.1f}%" if late_cap else "—",
            f"{base_ndcg:.3f}",
        ],
        [
            "2. 仅实时反馈",
            f"{rt_hits}/{total_cap} 篇",
            f"{_recall(daily, total_cap, 'rt'):5.1f}%",
            _fmt_diff(rt_hits - base_hits),
            f"{_recall(late, late_cap, 'rt'):5.1f}%" if late_cap else "—",
            f"{rt_ndcg:.3f}",
        ],
        [
            "3. 实时 + 睡梦巩固",
            f"{sleep_hits}/{total_cap} 篇",
            f"{_recall(daily, total_cap, 'sleep'):5.1f}%",
            _fmt_diff(sleep_hits - base_hits),
            f"{_recall(late, late_cap, 'sleep'):5.1f}%" if late_cap else "—",
            f"{sleep_ndcg:.3f}",
        ],
    ]

    print("\n📊 二、最终汇总对比（Recall@5 衡量捞回多少好文；NDCG@5 衡量好文是否排在最前）")
    print(_render_table(
        summary_headers,
        summary_rows,
        aligns=["left", "center", "right", "center", "right", "right"],
    ))

    # 3. 大白话结论
    total_swaps_good = sum(int(r.get("swaps_good", 0)) for r in daily)
    total_swaps_noise = sum(int(r.get("swaps_noise", 0)) for r in daily)
    print(f"\n🔍 净置换审计（睡梦相对仅实时新顶入 Top-5）：新捞好文 +{total_swaps_good} 篇 | 误推噪音 +{total_swaps_noise} 篇")
    print("\n💡 三、直接结论")
    if (sleep_hits > rt_hits or sleep_ndcg > rt_ndcg + 0.02) and (sleep_hits >= base_hits and sleep_ndcg >= base_ndcg):
        print(
            f"  ✅ 越用越好用已跑通：相比无反馈多召回 {sleep_hits - base_hits} 篇好文"
            f"（NDCG@5: {base_ndcg:.3f} → {sleep_ndcg:.3f}），"
            f"其中「睡梦巩固」相比仅实时反馈额外变化 {sleep_hits - rt_hits:+d} 篇 / NDCG {sleep_ndcg - rt_ndcg:+.3f}。"
        )
    elif rt_hits > base_hits or rt_ndcg > base_ndcg + 0.02:
        print(
            f"  ⚠️ 仅「实时反馈」起了作用（比无反馈多召回 {rt_hits - base_hits} 篇，NDCG@5: {base_ndcg:.3f} → {rt_ndcg:.3f}），"
            f"「睡梦巩固」额外贡献不明显（{sleep_hits - rt_hits:+d} 篇 / NDCG {sleep_ndcg - rt_ndcg:+.3f}）。"
        )
    else:
        print("  ❌ 暂未观察到明显正向提升，请检查排序权重、初筛条款生效情况或负向惩罚上限。")
    print()


def run_simulation(
    days: int = 14,
    seed: int = 42,
    noise_rate: float | None = None,
    *,
    start_date: date = date(2026, 1, 1),
    dataset: Path | None = None,
    output: Path | None = None,
    real_llm: bool = False,
    source_db: Path | None = None,
    max_per_day: int = 0,
    use_cache: bool = True,
    zero_config: bool = False,
) -> None:
    if noise_rate is None:
        noise_rate = 0.0 if dataset else 0.1
    if days < 1 or not 0 <= noise_rate <= 1:
        raise ValueError("days 必须为正数，noise 必须在 [0, 1] 内")
    profile, batches, dataset_digest = _load_timeline(days, seed, dataset, max_per_day=max_per_day, zero_config=zero_config)
    mode = "真实标注数据" if dataset else "合成难例"
    engine = "真实大模型 (Real LLM)" if real_llm else "离线规则桩 (Stub)"
    drift_day = len(batches) // 2 + 1

    print(f"\n🚀 Mica {len(batches)} 天对照评测  |  数据：{mode}  |  引擎：{engine}  |  手滑噪音：{noise_rate:.0%}")

    now = datetime.combine(start_date, time(8), tzinfo=timezone.utc)
    daily, all_gains = [], {}
    with workspace_clock(lambda: now), tempfile.TemporaryDirectory(prefix="mica_sim_") as tmp:
        base_env = _create_sandbox(Path(tmp) / "base", profile, real_llm=real_llm, source_db=source_db, use_cache=use_cache)
        rt_env = _create_sandbox(
            Path(tmp) / "rt", profile, real_llm=real_llm, source_db=source_db,
            base_taste_provider=None, use_cache=use_cache,
        )
        sleep_env = _create_sandbox(Path(tmp) / "sleep", profile, real_llm=real_llm, source_db=source_db, use_cache=use_cache)
        envs = {"base": base_env, "rt": rt_env, "sleep": sleep_env}
        for offset, articles in enumerate(batches):
            morning = datetime.combine(start_date + timedelta(days=offset), time(8), tzinfo=timezone.utc)
            now = morning
            day = morning.date().isoformat()
            if real_llm:
                print(f"  ⏳ 正在跑第 {offset + 1}/{len(batches)} 天（{len(articles)} 篇候选）...", flush=True)
            gains = {article.url: article.true_gain for article in articles}
            all_gains.update(gains)
            verdicts = {article.url: article.true_verdict for article in articles}
            candidate_ids = {arm: _seed_articles(env, articles) for arm, env in envs.items()}
            now = morning + timedelta(hours=1)
            screened = {arm: _rank_day(env, day) for arm, env in envs.items()}
            ranks = {arm: result[0] for arm, result in screened.items()}
            if not real_llm and offset == 0 and (ranks["base"] != ranks["rt"] or ranks["base"] != ranks["sleep"]):
                raise RuntimeError("首日三组尚无反馈，推荐结果必须一致")
            metrics = {arm: _daily_metrics(rank, gains, all_gains) for arm, rank in ranks.items()}

            feedback_at = morning + timedelta(hours=4)
            now = feedback_at
            feedback_start = _now()
            arm_feedback: dict[str, list[dict[str, str]]] = {}
            for arm in ("rt", "sleep"):
                picked = [url for url in dict.fromkeys(ranks[arm]) if url in verdicts][:5]
                fb_list = []
                for idx_fb, url in enumerate(picked):
                    jitter = random.Random(f"{seed}:feedback:{day}:{url}")
                    verdict = jitter.choice(("useful", "irrelevant")) if jitter.random() < noise_rate else verdicts[url]
                    now = feedback_at + timedelta(seconds=idx_fb + 1)
                    saved = envs[arm]["taste"].rate_article("candidate", candidate_ids[arm][url], verdict=verdict)
                    if saved["taste_revision"] is None:
                        raise RuntimeError(f"{day} 反馈未写入公开画像: {url}")
                    fb_list.append({"url": url, "verdict": verdict})
                arm_feedback[arm] = fb_list

            now = morning + timedelta(hours=12)
            receipt = _review_night(envs["sleep"], day, feedback_start)
            domains = {article.url: article.domain for article in articles}
            by_domain = {domain: {arm: sum(domains.get(url) == domain and gains[url] > 0 for url in m["urls"])
                                  for arm, m in metrics.items()} for domain in profile["domains"]}
            rt_set = set(metrics["rt"]["urls"])
            sleep_new = [u for u in metrics["sleep"]["urls"] if u not in rt_set]
            swaps_good = sum(all_gains.get(u, 0) > 0 for u in sleep_new)
            swaps_noise = sum(all_gains.get(u, 0) == 0 for u in sleep_new)
            daily.append({"day": day, "ideal_relevant": min(5, sum(gain > 0 for gain in gains.values())),
                          "screening": {arm: result[1] for arm, result in screened.items()}, "by_domain": by_domain,
                          "metrics": metrics, "swaps_good": swaps_good, "swaps_noise": swaps_noise,
                          "feedback": arm_feedback["sleep"], "sleep": receipt})

    _print_clear_report(daily, is_synthetic=(dataset is None), drift_day=drift_day)

    if output:
        digest = hashlib.sha256(Path(__file__).read_bytes())
        for path in sorted((_BACKEND_ROOT / "mica").rglob("*.py")):
            digest.update(path.relative_to(_BACKEND_ROOT).as_posix().encode() + b"\x00")
            digest.update(path.read_bytes())
        output.parent.mkdir(parents=True, exist_ok=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_json({"mode": mode, "model": "real_llm" if real_llm else "deterministic_stub",
                                 "seed": seed, "noise": noise_rate,
                                 "code_sha256": digest.hexdigest(), "dataset_sha256": dataset_digest, "days": daily}),
                          encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mica 纵向对照评测（支持规则桩与真实大模型）")
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--noise", type=float, default=None, help="手滑噪音率（合成数据默认 0.1，真实数据默认 0.0）")
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--dataset", type=Path, help="真实标注数据 JSON 路径")
    parser.add_argument("--output", type=Path, help="保存详细回放结果 JSON")
    parser.add_argument("--real-llm", action="store_true", help="关闭离线假桩，调用线上真实大模型跑初筛与睡梦巩固")
    parser.add_argument("--source-db", type=Path, default=_REPO_ROOT / ".data" / "runtime.sqlite", help="配合 --real-llm 使用，线上 runtime.sqlite 路径（默认 .data/runtime.sqlite）")
    parser.add_argument("--max-per-day", type=int, default=0, help="单日最大候选数（保留全部好文，负例按固定种子抽样，0=不限制）")
    parser.add_argument("--no-cache", action="store_true", help="关闭 --real-llm 下的本地 .llm_cache.json 缓存")
    parser.add_argument("--zero-config", action="store_true", help="合成模式使用零配置无方向画像（仅 domains）")
    args = parser.parse_args()
    run_simulation(
        days=args.days,
        seed=args.seed,
        noise_rate=args.noise,
        start_date=args.start_date,
        dataset=args.dataset,
        output=args.output,
        real_llm=args.real_llm,
        source_db=args.source_db,
        max_per_day=args.max_per_day,
        use_cache=not args.no_cache,
        zero_config=args.zero_config,
    )

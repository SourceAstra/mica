"""Mica 离线纵向对照回放脚本：用清晰易懂的表格验证「持续反馈 + 睡梦巩固」是否越用越好用。

默认使用合成材料（含高质感跑偏难例与第 8 天兴趣漂移）。
也支持通过 --dataset 传入真实标注数据：{"profile": {...}, "days": [[material, ...], ...]}

运行方式（在仓库根目录）：
    python scripts/sim_taste_sleep_14d.py --days 14 --seed 42
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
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
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.taste import TasteModelService, extract_concepts, normalize_concept
from mica.knowledge.usage import ARTICLE_VERDICTS, UsageStore, canonical_article_key
from mica.knowledge.worker_settings import DEFAULT as DEFAULT_WORKER_SETTINGS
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
    old_concepts = ["coherent-dsp", "448g-serdes"]
    # 互素长度语境表，保证跨日同类文章标题 Jaccard < 0.55，不被 Stage-1 0.78 去重误杀。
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

    # 1) 3 篇真正的高价值实证深文
    for i in range(3):
        c = core_concepts[i % len(core_concepts)]
        exp = experiments[(day_idx * 3 + i) % len(experiments)]
        plat = platforms[(day_idx * 5 + i) % len(platforms)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-good-{i}",
                title=f"{c.upper()} {exp} measurements on {plat} at {18 + day_idx} dB",
                excerpt=f"Measured 1e-12 BER and 4.8pJ/bit for {c} with {exp} on {plat} under {18 + day_idx} dB loss.",
                domain="光互连",
                true_gain=3,
                true_verdict="high_value",
            )
        )

    # 2) 4 篇同关键词但太浅的综述（考验 too_shallow 抬高深度底线）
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

    # 3) 5 篇负例：前 3 篇为高质感跑偏文（与好文同级客观质量，初筛分不清，必须靠反馈+睡梦压下去）
    for i in range(5):
        noise_term = "press-hype" if i % 2 == 0 else "market-fluff"
        c = old_concepts[i % len(old_concepts)]
        if i < 3:
            vtag = vtags[(day_idx * 3 + i) % len(vtags)]
            plat = platforms[(day_idx * 11 + i + 6) % len(platforms)]
            pool.append(
                SimArticle(
                    url=f"https://sim-optics.org/d{day_idx}-noise-{i}",
                    title=f"{c.upper()} {noise_term} vendor claim {vtag} on {plat} #{10 + day_idx}{i}",
                    excerpt=f"Measured {11 + i} dB headline figure in {noise_term} vendor claim {vtag} for {c} on {plat} without methodology.",
                    domain="光互连",
                    true_gain=0,
                    true_verdict="irrelevant",
                )
            )
        else:
            sense = senses[day_idx % len(senses)]
            pool.append(
                SimArticle(
                    url=f"https://sim-optics.org/d{day_idx}-noise-{i}",
                    title=(f"Optical fiber sensing in {sense} monitoring #{10 + day_idx}" if i == 3 else
                           f"Weekly {noise_term} Optics Webinar #{10 + day_idx}"),
                    excerpt=(f"Measured 14 dB optical strain sensitivity for fiber sensing in {sense} monitoring."
                             if i == 3 else f"Vendor {noise_term} webinar registration for an industry roundup."),
                    domain="光互连",
                    true_gain=0,
                    true_verdict="irrelevant",
                )
            )

    # 4) 2 篇一般有用工程文（跟随当前关注点）
    for i in range(2):
        c = core_concepts[i % len(core_concepts)]
        arch = arches[(day_idx * 2 + i) % len(arches)]
        plat = platforms[(day_idx * 9 + i + 10) % len(platforms)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-useful-{i}",
                title=f"{c.upper()} packaging tradeoff in {arch} for {plat} #{10 + day_idx}{i}",
                excerpt=f"Engineering packaging tradeoff analysis for {c} {arch} thermal design on {plat}.",
                domain="光互连",
                true_gain=1,
                true_verdict="useful",
            )
        )

    rng.shuffle(pool)
    return pool


# ==============================================================================
# 2. 可控筛选与睡梦模型桩（0 Token，严格遵守生产协议）
# ==============================================================================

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
            summary = row["excerpt"][:440]
            low = f"{row['title']} {summary}".casefold()
            measured = any(token in low for token in ("measured", "measurements", "实测"))
            overview = any(token in low for token in ("overview", "without bench", "概览"))
            guidance = " ".join(row.get("direction_guidance") or [])
            has_suppress_rule = ("降噪" in guidance) and ("without methodology" in low)
            # 模拟真实难例：无睡梦条款时初筛分不清高质感跑偏文，生效降噪条款后可按方法学缺失降档
            result.append({
                "index": row["index"], "keep": True, "reason": "离线短摘", "title": row["title"][:180],
                "summary": summary, "topic": row["domain"][:60],
                "relevance": 3.4 if has_suppress_rule else 4.0, "novelty": 3.5,
                "depth": 4 if measured else 2 if overview else 3,
                "signal_type": "trend" if overview else "benchmark" if measured else "deep_dive",
                "evidence_level": "secondary" if has_suppress_rule else ("primary" if measured else "secondary"),
                "concepts": extract_concepts(f"{row['title']} {summary}", limit=6),
                "core_result": summary[:160] if measured else "",
                "core_result_evidence": summary if measured else "",
            })
        return {"reply": _json(result), "output_language": "source"}


class _SimReviewModel:
    def invoke_bounded_review(
        self,
        *,
        system: str,
        messages: list[dict[str, str]],
        max_input_tokens: int,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        reviews = []
        prefer_concepts = []
        suppress_concepts = []
        depth_adjustments = []
        editorial_rules = []
        all_pos_vocab = {
            normalize_concept(t)
            for row in payload.get("rows", [])
            if row[2] in ("high_value", "useful")
            for t in extract_concepts(f"{row[4]} {row[6]}", limit=10)
        } - {""}
        by_sec: dict[Any, list[Any]] = {}
        for row in payload.get("rows", []):
            by_sec.setdefault(row[1], []).append(row)

        for sec_rows in by_sec.values():
            high_keys, shallow_keys, neg_keys = [], [], []
            neg_mentions: dict[str, list[int]] = {}
            sec_neg_vocab: set[str] = set()
            for row in sec_rows:
                key, _sec, vote, _eng, title, _claim, excerpt = row
                terms = [t for raw in extract_concepts(f"{title} {excerpt}", limit=8) if (t := normalize_concept(raw))]
                if vote in ("no_value", "irrelevant"):
                    reviews.append([key, "no_value", False])
                    neg_keys.append(key)
                    sec_neg_vocab.update(terms)
                    for t in set(terms):
                        neg_mentions.setdefault(t, []).append(key)
                elif vote == "high_value":
                    reviews.append([key, "high_value", True])
                    high_keys.append(key)
                    clean = next((t for t in terms if t not in sec_neg_vocab), terms[0] if terms else "")
                    if clean:
                        prefer_concepts.append({"term": clean, "refs": [key]})
                elif vote in ("too_shallow", "insufficient"):
                    reviews.append([key, "medium_value", True])
                    shallow_keys.append(key)
                else:
                    reviews.append([key, "medium_value", False])

            for term, refs in sorted(neg_mentions.items(), key=lambda kv: (-len(kv[1]), kv[0])):
                if len(refs) >= 2 and term not in all_pos_vocab:
                    suppress_concepts.append({"term": term, "refs": refs[:4]})
            if shallow_keys:
                depth_adjustments.append(
                    {"refs": shallow_keys[:2], "delta": 0.3, "reason": "多篇浅层综述，抬高实证深度底线"}
                )
            if len(high_keys) >= 2:
                editorial_rules.append(
                    {"refs": high_keys[:2], "polarity": "prefer", "text": "优先保留含实测眼图与功耗边界的报告"}
                )
            if len(neg_keys) >= 2:
                editorial_rules.append(
                    {"refs": neg_keys[:2], "polarity": "suppress", "text": "剔除无测试方法学的厂商公关宣称"}
                )

        return {
            "reply": json.dumps(
                {
                    "reviews": reviews,
                    "searches": [],
                    "taste_updates": {
                        "prefer_concepts": prefer_concepts[:4],
                        "suppress_concepts": suppress_concepts[:4],
                        "depth_adjustments": depth_adjustments,
                        "editorial_rules": editorial_rules[:4],
                    },
                },
                ensure_ascii=False,
            ),
            "input_tokens": 300,
            "output_tokens": 120,
        }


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
         "terms": ["coherent-dsp", "448g-serdes"]},
    ],
}


def _create_sandbox(root: Path, profile: dict[str, Any]) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    ws = WorkspaceStore(root)
    ws.open()
    profiles = ProfileStore(ws.connection)
    profiles.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = _ReplaySettings(ws)
    settings.open()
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
    sleep_review = SleepReview(ws, usage, _SimReviewModel(), sources, reading_sources, taste=taste)
    sleep_review.open()
    discovery = DiscoveryService(
        ws, sources, settings, taste_provider=taste.screening_context,
        sleep_review=sleep_review, profile_provider=profiles.current,
    )
    discovery.open()
    inbox = InboxService(ws)
    inbox.open()
    briefing = BriefingService(
        ws, discovery, taste, usage, questions, knowledge, sources, inbox, settings
    )
    briefing.open()

    snap = profiles.save(profile=profile, revision_id=None)
    snap = profiles.review(revision_id=snap["draft"]["revision_id"])
    profiles.activate(revision_id=snap["draft"]["revision_id"])

    with ws.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        policy = json.loads(row[0])
        policy["timezone"] = "UTC"
        policy["screening"]["excerpt_limit"] = 0
        policy.setdefault("sleep", {}).update(enabled=True, use_model=True, auto_search=False)
        db.execute("UPDATE workspace_settings SET value=? WHERE key='discovery'", (_json(policy),))
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('worker_settings',?,?,?)",
            (_json({**DEFAULT_WORKER_SETTINGS, "briefing_window_hours": 24}), "sim-ws", _now()),
        )

    return {
        "ws": ws, "taste": taste, "sleep_review": sleep_review, "briefing": briefing,
        "discovery": discovery, "sources": sources, "feeds": {},
    }


def _seed_articles(env: dict[str, Any], articles: list[SimArticle]) -> dict[str, str]:
    ts = _now()
    url_to_cid: dict[str, str] = {}
    rows = []
    for art in articles:
        cid = hashlib.sha256(art.url.encode()).hexdigest()[:32]
        domain_key = hashlib.sha256(art.domain.encode()).hexdigest()[:8]
        source = art.source_url or f"https://sim-optics.org/feeds/{domain_key}/{int(cid[:2], 16) % 3}.xml"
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
    result = env["discovery"].process_now(request_model=True)
    if not result.get("started") or any(result.get(key) for key in (
        "error", "failed", "has_more", "interrupted", "waiting_for_model", "budget_exhausted",
    )):
        raise RuntimeError(f"{day} 筛选未完成: {result}")
    signals = env["briefing"].today_briefing(day=day)["signals"]
    urls = [next(member["url"] for member in card["members"] if member["is_primary"]) for card in signals]
    return urls, {key: result[key] for key in ("evaluated", "filtered", "model_processed", "pending")
                  if key in result}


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


def _load_timeline(days: int, seed: int, dataset: Path | None) -> tuple[dict, list[list[SimArticle]], str]:
    if dataset:
        raw = dataset.read_bytes()
        payload = json.loads(raw)
        profile = payload["profile"]
        batches = [[SimArticle(**material) for material in batch] for batch in payload["days"]]
        digest = hashlib.sha256(raw).hexdigest()
    else:
        profile = _SYNTHETIC_PROFILE
        batches = [build_day_candidates(day, random.Random(f"{seed}:articles:{day}"), days // 2 + 1)
                   for day in range(1, days + 1)]
        digest = ""
    if not batches or not all(batches):
        raise ValueError("回放至少需要一天，每天必须有候选")
    identities = set()
    for article in (item for batch in batches for item in batch):
        if (not article.url.startswith("https://") or not article.title.strip() or not article.excerpt.strip()
                or type(article.true_gain) is not int or not 0 <= article.true_gain <= 3
                or article.true_verdict not in ARTICLE_VERDICTS or article.domain not in profile["domains"]):
            raise ValueError(f"无效的回放材料: {article.url}")
        key = canonical_article_key(url=article.url, target_type="candidate",
                                    target_id=article.url, visibility="public_source")
        if key in identities:
            raise ValueError(f"留出材料重复: {article.url}")
        identities.add(key)
    return profile, batches, digest


def _review_night(env: dict[str, Any], day: str, feedback_start: str) -> dict[str, Any]:
    before = env["taste"].current()
    env["sleep_review"].run(day=day, start=feedback_start, cutoff=_now(), use_model=True)
    with env["ws"].connection() as db:
        row = db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
    result = json.loads(row[0]) if row else {}
    if result.get("status") not in ("reviewed", "no_evidence"):
        raise RuntimeError(f"{day} 睡梦未完成: {result.get('status') or '缺少回执'}")
    after = env["taste"].current()
    if after["revision"] != result.get("taste_revision"):
        raise RuntimeError(f"{day} 睡梦回执未对应生效画像")
    changed = [
        key for key in ("concepts", "depth", "keyword_feedback")
        if before.get("sleep_learning", {}).get(key) != after.get("sleep_learning", {}).get(key)
    ]
    if before.get("editorial_rules") != after.get("editorial_rules"):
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
    # 1. 每日明细表
    daily_headers = [
        "天数",
        "无反馈 (基准)",
        "仅实时反馈",
        "实时 + 睡梦",
        "比基准多推",
        "睡梦额外贡献",
        "当晚睡梦改动",
    ]
    daily_rows: list[list[str]] = []
    for idx, row in enumerate(daily, start=1):
        b = row["metrics"]["base"]["total_relevant"]
        r = row["metrics"]["rt"]["total_relevant"]
        s = row["metrics"]["sleep"]["total_relevant"]
        day_label = f"第 {idx:2d} 天"
        if is_synthetic and idx == drift_day:
            day_label += " [兴趣切换]"
        applied = [_APPLIED_LABELS.get(k, k) for k in row["sleep"]["applied"]]
        sleep_note = "、".join(applied) if applied else "无新改动"
        daily_rows.append([
            day_label,
            f"{b}/5 ({b*20:3d}%)",
            f"{r}/5 ({r*20:3d}%)",
            f"{s}/5 ({s*20:3d}%)",
            _fmt_diff(s - b),
            _fmt_diff(s - r),
            sleep_note,
        ])

    print("\n📋 一、每日 Top-5 推荐命中明细（每天看前 5 篇里推对了几篇真正有价值的文章）")
    print(_render_table(
        daily_headers,
        daily_rows,
        aligns=["left", "center", "center", "center", "center", "center", "left"],
    ))

    # 2. 最终汇总对比表
    def _hits(rows: list[dict[str, Any]], arm: str) -> int:
        return sum(r["metrics"][arm]["total_relevant"] for r in rows)

    def _rate(rows: list[dict[str, Any]], arm: str) -> float:
        return _hits(rows, arm) / (5.0 * len(rows)) * 100.0

    total_slots = 5 * len(daily)
    split = len(daily) // 2
    early, late = daily[:split], daily[split:]

    base_hits, rt_hits, sleep_hits = _hits(daily, "base"), _hits(daily, "rt"), _hits(daily, "sleep")

    summary_headers = ["对比方案", "累计推对好文", "整体准确率", "相比无反馈", "前半段准确率", "后半段准确率"]
    summary_rows = [
        [
            "1. 无反馈 (基准)",
            f"{base_hits}/{total_slots} 篇",
            f"{_rate(daily, 'base'):5.1f}%",
            "—",
            f"{_rate(early, 'base'):5.1f}%" if early else "—",
            f"{_rate(late, 'base'):5.1f}%" if late else "—",
        ],
        [
            "2. 仅实时反馈",
            f"{rt_hits}/{total_slots} 篇",
            f"{_rate(daily, 'rt'):5.1f}%",
            _fmt_diff(rt_hits - base_hits),
            f"{_rate(early, 'rt'):5.1f}%" if early else "—",
            f"{_rate(late, 'rt'):5.1f}%" if late else "—",
        ],
        [
            "3. 实时 + 睡梦巩固",
            f"{sleep_hits}/{total_slots} 篇",
            f"{_rate(daily, 'sleep'):5.1f}%",
            _fmt_diff(sleep_hits - base_hits),
            f"{_rate(early, 'sleep'):5.1f}%" if early else "—",
            f"{_rate(late, 'sleep'):5.1f}%" if late else "—",
        ],
    ]

    print("\n📊 二、最终汇总对比")
    print(_render_table(
        summary_headers,
        summary_rows,
        aligns=["left", "center", "right", "center", "right", "right"],
    ))

    # 3. 大白话结论
    print("\n💡 三、直接结论")
    if sleep_hits > rt_hits and sleep_hits > base_hits:
        print(f"  ✅ 越用越好用已跑通：累计比无反馈多推 {sleep_hits - base_hits} 篇好文，其中「睡梦巩固」额外多贡献了 {sleep_hits - rt_hits} 篇。")
    elif rt_hits > base_hits and sleep_hits == rt_hits:
        print(f"  ⚠️ 仅「实时反馈」起了作用（比无反馈多推 {rt_hits - base_hits} 篇好文），「睡梦巩固」目前额外贡献为 0。")
        print("     原因提示：睡梦权重与实时反馈重叠，或睡梦产出的筛选条款尚未接入初筛/排序。")
    elif sleep_hits == base_hits and _rate(daily, "base") >= 95.0:
        print("  ℹ️ 无反馈基准本身已接近 100%，当前测试题太简单，看不出优化空间。")
    else:
        print("  ❌ 暂未观察到明显正向提升，请检查排序权重或负向惩罚上限。")
    print()


def run_simulation(
    days: int = 14, seed: int = 42, noise_rate: float = 0.1, *,
    start_date: date = date(2026, 1, 1), dataset: Path | None = None, output: Path | None = None,
) -> None:
    if days < 1 or not 0 <= noise_rate <= 1:
        raise ValueError("days 必须为正数，noise 必须在 [0, 1] 内")
    profile, batches, dataset_digest = _load_timeline(days, seed, dataset)
    mode = "真实标注数据" if dataset else "合成难例"
    drift_day = len(batches) // 2 + 1

    print(f"\n🚀 Mica {len(batches)} 天「越用越好用」对照评测  |  模式：{mode}  |  种子：{seed}  |  手滑噪音：{noise_rate:.0%}")

    now = datetime.combine(start_date, time(8), tzinfo=timezone.utc)
    daily, all_gains = [], {}
    with workspace_clock(lambda: now), tempfile.TemporaryDirectory(prefix="mica_sim_") as tmp:
        envs = {arm: _create_sandbox(Path(tmp) / arm, profile) for arm in ("base", "rt", "sleep")}
        for offset, articles in enumerate(batches):
            morning = datetime.combine(start_date + timedelta(days=offset), time(8), tzinfo=timezone.utc)
            now = morning
            day = morning.date().isoformat()
            gains = {article.url: article.true_gain for article in articles}
            all_gains.update(gains)
            verdicts = {article.url: article.true_verdict for article in articles}
            candidate_ids = {arm: _seed_articles(env, articles) for arm, env in envs.items()}
            now = morning + timedelta(hours=1)
            screened = {arm: _rank_day(env, day) for arm, env in envs.items()}
            ranks = {arm: result[0] for arm, result in screened.items()}
            if offset == 0 and (ranks["base"] != ranks["rt"] or ranks["base"] != ranks["sleep"]):
                raise RuntimeError("首日三组尚无反馈，推荐结果必须一致")
            metrics = {arm: _daily_metrics(rank, gains, all_gains) for arm, rank in ranks.items()}

            # 各臂基于当日真实推荐 Top-5（未评价新文）采集反馈，共享按 URL 决定的噪音随机数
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
            daily.append({"day": day, "ideal_relevant": min(5, sum(gain > 0 for gain in gains.values())),
                          "screening": {arm: result[1] for arm, result in screened.items()}, "by_domain": by_domain,
                          "metrics": metrics, "feedback": arm_feedback["sleep"], "sleep": receipt})

    _print_clear_report(daily, is_synthetic=(dataset is None), drift_day=drift_day)

    if output:
        digest = hashlib.sha256(Path(__file__).read_bytes())
        for path in sorted((_BACKEND_ROOT / "mica").rglob("*.py")):
            digest.update(path.relative_to(_BACKEND_ROOT).as_posix().encode() + b"\x00")
            digest.update(path.read_bytes())
        output.write_text(_json({"mode": mode, "model": "deterministic_stub", "seed": seed, "noise": noise_rate,
                                 "code_sha256": digest.hexdigest(), "dataset_sha256": dataset_digest, "days": daily}),
                          encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--noise", type=float, default=0.1)
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(2026, 1, 1))
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    run_simulation(days=args.days, seed=args.seed, noise_rate=args.noise, start_date=args.start_date,
                   dataset=args.dataset, output=args.output)

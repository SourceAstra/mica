"""Mica 离线纵向对照评测脚本（严谨版）：
用于客观验证「持续反馈 + 睡梦巩固」是否真正做到越用越好用。

特点：
1. 全链路调用真实生产代码（DiscoveryService / BriefingService / TasteModelService / SleepReview）。
2. 消除 MMR 模板作弊，构造真实难例与第 8 天真·兴趣漂移（旧方向收益归零）。
3. 用「Top-5 质量分（0–100分，按排位加权）」+「推对好文数」双重衡量，自带实验可信度体检。
4. 支持 --dataset 传入真实标注数据：{"profile": {...}, "days": [[material, ...], ...]}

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
from mica.knowledge.taste import TasteModelService, extract_concepts
from mica.knowledge.usage import ARTICLE_VERDICTS, UsageStore, canonical_article_key
from mica.knowledge.workspace import WorkspaceStore, _json, _now, workspace_clock


# ==============================================================================
# 0. 中文终端等宽表格渲染工具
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
# 1. 隐藏用户真值（Hidden Persona）：消除模板作弊 + 真·兴趣漂移
# ==============================================================================

@dataclass(frozen=True)
class SimArticle:
    url: str
    title: str
    excerpt: str
    domain: str
    true_gain: int      # 3=极高价值, 1=一般有用, 0=噪音/跑偏/太浅
    true_verdict: str   # high_value / useful / too_shallow / irrelevant
    source_url: str = ""
    adapter: str = "rss"
    phase: str = "all"  # "early" | "late" | "all"，用于真·兴趣漂移后将旧方向收益归零


_GOOD_ANGLES = (
    "receiver equalization", "laser thermal drift", "link power budget",
    "fiber coupling loss", "eye margin stress", "clock recovery jitter",
)
_NOISE_ANGLES = (
    "roadmap press-hype", "ecosystem market-fluff", "executive press-hype",
    "summit market-fluff", "partner press-hype", "forecast market-fluff",
)


def build_day_candidates(day_idx: int, rng: random.Random, drift_day: int) -> list[SimArticle]:
    """每天生成 14 篇候选：好文稀缺（2篇高价值+1篇有用），跑偏难例标题同样多样化。"""
    is_late = day_idx >= drift_day
    core_concepts = ["silicon-photonics", "co-packaged-optics"] if is_late else ["coherent-dsp", "448g-serdes"]
    old_concepts = ["coherent-dsp", "448g-serdes"]
    phase = "late" if is_late else "early"

    pool: list[SimArticle] = []

    # 1) 2 篇真正的高价值实证深文（稀缺好文，防止 72h 窗口攒满躺赢）
    for i in range(2):
        c = core_concepts[i % len(core_concepts)]
        angle = _GOOD_ANGLES[(day_idx * 2 + i) % len(_GOOD_ANGLES)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-good-{i}",
                title=f"{c.upper()} {angle} measurements at {18 + day_idx} dB",
                excerpt=f"Measured 1e-12 BER and 4.8pJ/bit for {c} with {angle} under {18 + day_idx} dB loss.",
                domain="光互连",
                true_gain=3,
                true_verdict="high_value",
                phase=phase,
            )
        )

    # 2) 1 篇一般有用文
    c_u = core_concepts[day_idx % len(core_concepts)]
    pool.append(
        SimArticle(
            url=f"https://sim-optics.org/d{day_idx}-useful-0",
            title=f"{c_u.upper()} substrate thermal design notes day {day_idx}",
            excerpt=f"Engineering tradeoff discussion for {c_u} thermal and packaging layout.",
            domain="光互连",
            true_gain=1,
            true_verdict="useful",
            phase=phase,
        )
    )

    # 3) 4 篇同关键词但太浅的综述（考验 too_shallow 深度底线）
    for i in range(4):
        c = core_concepts[i % len(core_concepts)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-shallow-{i}",
                title=f"Quick Intro to {c.upper()} Trends Part {day_idx}-{i}",
                excerpt=f"High-level overview of {c} industry adoption without bench data.",
                domain="光互连",
                true_gain=0,
                true_verdict="too_shallow",
                phase="all",
            )
        )

    # 4) 5 篇高质感跑偏难例（标题同样多样化，且带 serdes 关键词与实测数字，初筛无法区分）
    for i in range(5):
        c = old_concepts[i % len(old_concepts)]
        angle = _NOISE_ANGLES[(day_idx * 3 + i) % len(_NOISE_ANGLES)]
        pool.append(
            SimArticle(
                url=f"https://sim-optics.org/d{day_idx}-noise-{i}",
                title=f"{c.upper()} {angle} benchmark deck {day_idx}-{i}",
                excerpt=f"Measured {10 + i} dB headline figure in {angle} release for {c} without methodology.",
                domain="光互连",
                true_gain=0,
                true_verdict="irrelevant",
                phase="all",
            )
        )

    # 5) 2 篇跨界/明确噪音（检验 L1 过滤与无关降权）
    pool.append(
        SimArticle(
            url=f"https://sim-optics.org/d{day_idx}-off-0",
            title=f"Optical fiber sensing in bridge structures #{day_idx}",
            excerpt="Measured 14 dB optical strain sensitivity at different temperatures in bridge monitoring.",
            domain="光互连",
            true_gain=0,
            true_verdict="irrelevant",
            phase="all",
        )
    )
    pool.append(
        SimArticle(
            url=f"https://sim-optics.org/d{day_idx}-off-1",
            title=f"Weekly press-hype Optics Webinar #{day_idx}",
            excerpt="Vendor press-hype webinar registration for an industry roundup.",
            domain="光互连",
            true_gain=0,
            true_verdict="irrelevant",
            phase="all",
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
            result.append({
                "index": row["index"], "keep": True, "reason": "离线短摘", "title": row["title"][:180],
                "summary": summary, "topic": row["domain"][:60], "relevance": 4.0, "novelty": 3.5,
                "depth": 4 if measured else 2 if overview else 3,
                "signal_type": "trend" if overview else "benchmark" if measured else "deep_dive",
                "evidence_level": "primary" if measured else "secondary",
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
        depth_adjustments = []
        high_keys = []
        shallow_keys = []

        for row in payload.get("rows", []):
            key, _sec, vote, _eng, title, _claim, excerpt = row
            if vote in ("no_value", "irrelevant"):
                reviews.append([key, "no_value", False])
            elif vote == "high_value":
                reviews.append([key, "high_value", True])
                high_keys.append(key)
                terms = extract_concepts(f"{title} {excerpt}", limit=3)
                if terms:
                    prefer_concepts.append({"term": terms[0], "refs": [key]})
            elif vote in ("too_shallow", "insufficient"):
                reviews.append([key, "medium_value", True])
                shallow_keys.append(key)
            else:
                reviews.append([key, "medium_value", False])

        if shallow_keys:
            depth_adjustments.append(
                {"refs": shallow_keys[:2], "delta": 0.3, "reason": "多篇浅层综述，抬高实证深度底线"}
            )

        editorial_rules = []
        if len(high_keys) >= 2:
            editorial_rules.append(
                {
                    "refs": high_keys[:2],
                    "polarity": "prefer",
                    "text": "优先保留含实测眼图与功耗边界的报告",
                }
            )

        return {
            "reply": json.dumps(
                {
                    "reviews": reviews,
                    "searches": [],
                    "taste_updates": {
                        "prefer_concepts": prefer_concepts[:4],
                        "depth_adjustments": depth_adjustments,
                        "editorial_rules": editorial_rules,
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


def _daily_metrics(urls: list[str], active_gains: dict[str, int], today_gains: dict[str, int]) -> dict[str, Any]:
    placed = urls[:5]
    return {
        "quality_score": round(_ndcg_at_k(placed, active_gains, 5) * 100.0, 1),
        "relevant": sum(active_gains.get(url, 0) > 0 for url in placed),
        "high_value": sum(active_gains.get(url, 0) >= 3 for url in placed),
        "today_relevant": sum(today_gains.get(url, 0) > 0 for url in placed),
        "empty": 5 - len(placed),
        "urls": placed,
    }


# ==============================================================================
# 4. 主循环与清晰表格 + 实验体检报告
# ==============================================================================

_APPLIED_LABELS = {
    "concepts": "新偏好词",
    "depth": "深度底线",
    "keyword_feedback": "噪音词惩罚",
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
    return {"status": result["status"], "articles": result["articles"], "requests": result["requests"],
            "taste_revision": after["revision"], "applied": changed,
            "verified_contributions": len(result.get("change_log", {}).get("contributions", []))}


def _fmt_score_diff(delta: float) -> str:
    if delta >= 0.5:
        return f"+{delta:.1f} ↑"
    if delta <= -0.5:
        return f"{delta:.1f} ↓"
    return "持平"


def _fmt_cnt_diff(delta: int) -> str:
    if delta > 0:
        return f"+{delta} 篇 ↑"
    if delta < 0:
        return f"{delta} 篇 ↓"
    return "持平"


def _print_clear_report(daily: list[dict[str, Any]], is_synthetic: bool, drift_day: int) -> None:
    # 1. 每日明细表（同时看 0–100 质量分 与 命中篇数）
    daily_headers = [
        "天数",
        "无反馈 (基准)",
        "仅实时反馈",
        "实时 + 睡梦",
        "总提升(分)",
        "睡梦额外贡献",
        "当晚睡梦改动",
    ]
    daily_rows: list[list[str]] = []
    for idx, row in enumerate(daily, start=1):
        mb, mr, ms = row["metrics"]["base"], row["metrics"]["rt"], row["metrics"]["sleep"]
        day_label = f"第 {idx:2d} 天"
        if is_synthetic and idx == drift_day:
            day_label += " [兴趣切换]"
        applied = [_APPLIED_LABELS.get(k, k) for k in row["sleep"]["applied"]]
        sleep_note = "、".join(applied) if applied else "无新改动"
        daily_rows.append([
            day_label,
            f"{mb['quality_score']:5.1f}分 ({mb['relevant']}/5)",
            f"{mr['quality_score']:5.1f}分 ({mr['relevant']}/5)",
            f"{ms['quality_score']:5.1f}分 ({ms['relevant']}/5)",
            _fmt_score_diff(ms["quality_score"] - mb["quality_score"]),
            _fmt_score_diff(ms["quality_score"] - mr["quality_score"]),
            sleep_note,
        ])

    print("\n📋 一、每日 Top-5 推荐质量明细（满分 100 分，按排位加权；括号内为推对的好文篇数）")
    print(_render_table(
        daily_headers,
        daily_rows,
        aligns=["left", "center", "center", "center", "center", "center", "left"],
    ))

    # 2. 最终汇总对比表
    def _avg_score(rows: list[dict[str, Any]], arm: str) -> float:
        return sum(r["metrics"][arm]["quality_score"] for r in rows) / max(1, len(rows))

    def _hits(rows: list[dict[str, Any]], arm: str) -> int:
        return sum(r["metrics"][arm]["relevant"] for r in rows)

    total_slots = 5 * len(daily)
    split = len(daily) // 2
    early, late = daily[:split], daily[split:]

    b_score, r_score, s_score = _avg_score(daily, "base"), _avg_score(daily, "rt"), _avg_score(daily, "sleep")
    b_hits, r_hits, s_hits = _hits(daily, "base"), _hits(daily, "rt"), _hits(daily, "sleep")

    summary_headers = ["对比方案", "平均质量分", "累计推对好文", "相比无反馈", "前半段均分", "后半段均分"]
    summary_rows = [
        [
            "1. 无反馈 (基准)",
            f"{b_score:5.1f} 分",
            f"{b_hits}/{total_slots} 篇",
            "—",
            f"{_avg_score(early, 'base'):5.1f} 分" if early else "—",
            f"{_avg_score(late, 'base'):5.1f} 分" if late else "—",
        ],
        [
            "2. 仅实时反馈",
            f"{r_score:5.1f} 分",
            f"{r_hits}/{total_slots} 篇",
            f"{_fmt_score_diff(r_score - b_score)} / {_fmt_cnt_diff(r_hits - b_hits)}",
            f"{_avg_score(early, 'rt'):5.1f} 分" if early else "—",
            f"{_avg_score(late, 'rt'):5.1f} 分" if late else "—",
        ],
        [
            "3. 实时 + 睡梦巩固",
            f"{s_score:5.1f} 分",
            f"{s_hits}/{total_slots} 篇",
            f"{_fmt_score_diff(s_score - b_score)} / {_fmt_cnt_diff(s_hits - b_hits)}",
            f"{_avg_score(early, 'sleep'):5.1f} 分" if early else "—",
            f"{_avg_score(late, 'sleep'):5.1f} 分" if late else "—",
        ],
    ]

    print("\n📊 二、最终汇总对比")
    print(_render_table(
        summary_headers,
        summary_rows,
        aligns=["left", "right", "center", "center", "right", "right"],
    ))

    # 3. 实验可信度体检
    fb_days = sum(len(r["feedback"]) > 0 for r in daily[:-1])
    neg_fb_total = sum(sum(1 for f in r["feedback"] if f["verdict"] in ("irrelevant", "too_shallow")) for r in daily[:-1])
    sleep_active_days = sum(len(r["sleep"]["applied"]) > 0 for r in daily[:-1])
    base_saturated_days = sum(r["metrics"]["base"]["quality_score"] >= 99.0 for r in daily)

    print("\n🩺 三、本次实验可信度体检")
    print(f"  · 提升空间检查 : 基准组平均 {b_score:.1f} 分（满分天数 {base_saturated_days}/{len(daily)} 天）"
          + (" ✅ 有充足优化空间" if b_score < 85.0 else " ⚠️ 基准分偏高，区分度有限"))
    print(f"  · 反馈覆盖检查 : {fb_days}/{max(1, len(daily)-1)} 天有有效反馈，其中负向/太浅纠偏 {neg_fb_total} 条"
          + (" ✅ 纠偏样本充足" if neg_fb_total >= 5 else " ⚠️ 负向纠偏样本偏少"))
    print(f"  · 睡梦运行检查 : {sleep_active_days}/{max(1, len(daily)-1)} 天产生了有效睡梦画像更新"
          + (" ✅ 睡梦未空转" if sleep_active_days > 0 else " ❌ 睡梦空转"))

    # 4. 大白话结论
    print("\n💡 四、直接结论")
    if s_score > r_score + 0.5 and s_score > b_score + 0.5:
        print(f"  ✅ 越用越好用已跑通：相比无反馈提升 {s_score - b_score:+.1f} 分（多推 {s_hits - b_hits:+d} 篇好文），其中「睡梦巩固」额外贡献 {s_score - r_score:+.1f} 分。")
    elif r_score > b_score + 0.5 and abs(s_score - r_score) <= 0.5:
        print(f"  ⚠️ 仅「实时反馈」起了作用（比无反馈提升 {r_score - b_score:+.1f} 分），「睡梦巩固」目前额外贡献接近 0。")
        print("     原因提示：睡梦概念权重与实时反馈重叠，且睡梦归纳的筛选条款尚未接入初筛/排序。")
    else:
        print("  ❌ 暂未观察到明显正向提升，建议检查 briefing.py 排序权重与 taste.py 反馈衰减/惩罚上限。")
    print()


def run_simulation(
    days: int = 14, seed: int = 42, noise_rate: float = 0.1, *,
    start_date: date = date(2026, 1, 1), dataset: Path | None = None, output: Path | None = None,
) -> None:
    if days < 1 or not 0 <= noise_rate <= 1:
        raise ValueError("days 必须为正数，noise 必须在 [0, 1] 内")
    profile, batches, dataset_digest = _load_timeline(days, seed, dataset)
    mode = "真实标注数据" if dataset else "合成难例(防躺赢版)"
    drift_day = len(batches) // 2 + 1

    print(f"\n🚀 Mica {len(batches)} 天「越用越好用」对照评测  |  模式：{mode}  |  种子：{seed}  |  手滑噪音：{noise_rate:.0%}")

    now = datetime.combine(start_date, time(8), tzinfo=timezone.utc)
    daily: list[dict[str, Any]] = []
    # 记录历史文章的 (phase, gain)，用于第 8 天真·兴趣漂移时把旧方向收益归零
    article_meta: dict[str, tuple[str, int]] = {}

    with workspace_clock(lambda: now), tempfile.TemporaryDirectory(prefix="mica_sim_") as tmp:
        envs = {arm: _create_sandbox(Path(tmp) / arm, profile) for arm in ("base", "rt", "sleep")}
        for offset, articles in enumerate(batches):
            day_num = offset + 1
            morning = datetime.combine(start_date + timedelta(days=offset), time(8), tzinfo=timezone.utc)
            now = morning
            day = morning.date().isoformat()
            today_gains = {article.url: article.true_gain for article in articles}
            for art in articles:
                article_meta[art.url] = (art.phase, art.true_gain)

            # 计算当前时刻的有效收益表：若为合成模式且已进入漂移后期，前期旧方向文章收益归零
            if not dataset and day_num >= drift_day:
                active_gains = {u: (0 if ph == "early" else g) for u, (ph, g) in article_meta.items()}
            else:
                active_gains = {u: g for u, (_ph, g) in article_meta.items()}

            verdicts = {article.url: article.true_verdict for article in articles}
            candidate_ids = {arm: _seed_articles(env, articles) for arm, env in envs.items()}
            now = morning + timedelta(hours=1)
            screened = {arm: _rank_day(env, day) for arm, env in envs.items()}
            ranks = {arm: result[0] for arm, result in screened.items()}
            if offset == 0 and (ranks["base"] != ranks["rt"] or ranks["base"] != ranks["sleep"]):
                raise RuntimeError("首日三组尚无反馈，推荐结果必须一致")
            metrics = {arm: _daily_metrics(rank, active_gains, today_gains) for arm, rank in ranks.items()}

            feedback_at = morning + timedelta(hours=4)
            now = feedback_at
            feedback_start = _now()
            shared_feedback = []
            today_base = [url for url in dict.fromkeys(ranks["base"]) if url in verdicts][:5]
            for url in today_base:
                jitter = random.Random(f"{seed}:feedback:{day}:{url}")
                verdict = jitter.choice(("useful", "irrelevant")) if jitter.random() < noise_rate else verdicts[url]
                now = feedback_at + timedelta(seconds=len(shared_feedback) + 1)
                for arm in ("rt", "sleep"):
                    saved = envs[arm]["taste"].rate_article("candidate", candidate_ids[arm][url], verdict=verdict)
                    if saved["taste_revision"] is None:
                        raise RuntimeError(f"{day} 反馈未写入公开画像: {url}")
                shared_feedback.append({"url": url, "verdict": verdict})

            now = morning + timedelta(hours=12)
            receipt = _review_night(envs["sleep"], day, feedback_start)
            daily.append({
                "day": day,
                "screening": {arm: result[1] for arm, result in screened.items()},
                "metrics": metrics,
                "feedback": shared_feedback,
                "sleep": receipt,
            })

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

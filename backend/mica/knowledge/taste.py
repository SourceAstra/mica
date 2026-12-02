"""个人动态认知画像（Living Taste Model）：白盒可编辑偏好、深度底线演化与行为回响。"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.discovery_preferences import is_confirmed_domain, learning_topic
from mica.knowledge.source_recommendations import parse_json_block
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

HALF_LIFE_DAYS = 30.0
DECAY_LAMBDA = math.log(2.0) / HALF_LIFE_DAYS

DEPTH_LABELS = {
    1: "L1 概览与新闻",
    2: "L2 工程实践与特性",
    3: "L3 架构权衡与复盘",
    4: "L4 源码/论文实证与边界",
}

_EN_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "using", "based", "paper",
    "model", "models", "results", "show", "shows", "study", "analysis", "via", "into",
    "over", "more", "than", "also", "such", "between", "under", "method", "methods",
    "approach", "framework", "system", "systems", "performance", "data", "task", "tasks",
    "new", "high", "low", "large", "small", "first", "two", "three", "one", "time",
    "cost", "rate", "mean", "test", "tests", "code", "edit", "edits", "extra", "best",
    "can", "are", "was", "were", "been", "have", "has", "not", "its", "our", "their",
    "which", "where", "when", "while", "what", "both", "each", "some", "many", "most",
    "very", "only", "well", "even", "still", "after", "before", "about", "other",
    "these", "those", "onto", "upon", "within", "without", "across", "through", "propose",
    "proposed", "evaluate", "evaluated", "evaluation", "improve", "improved", "improves",
    "present", "achieve", "achieves", "existing", "recent", "work", "use", "used",
    "of", "to", "in", "on", "at", "by", "as", "is", "it", "be", "or", "an",
    "we", "us", "no", "so", "up", "do", "if", "my", "he", "vs", "et", "al",
    "http", "https", "www", "com", "org", "net", "edu", "io", "gov", "pdf",
    "html", "htm", "php", "asp", "arxiv", "abs", "cs", "ni", "cl", "lg", "cv",
    "se", "dc", "ar", "github", "gitlab", "medium", "zhihu", "weixin", "qq",
    "mp", "blog", "news", "post", "docs", "doc", "url", "link", "ref", "src",
    "general", "evidence", "source", "level", "confidence", "score", "tier",
    "id", "key", "tag", "tags", "title", "summary", "note", "notes", "file",
    "md", "txt", "json", "png", "jpg", "svg", "api", "v1", "v2", "v3", "v4",
    "v5", "release", "releases", "trunk", "main", "master", "issue", "issues",
    "pull", "pr", "mica", "awiki", "topic", "topics", "chatgpt", "deep",
    "update", "updates", "diverse", "alternative", "brief", "report", "reports",
    "overview", "survey", "review", "benchmark", "benchmarks", "towards", "toward",
})

_ZH_STOPWORDS = frozenset({
    "研究", "方法", "模型", "系统", "框架", "实验", "结果", "性能", "提升", "降低",
    "通过", "基于", "提出", "针对", "表明", "显示", "进行", "实现", "以及", "可以",
    "相比", "平均", "问题", "论文", "文章", "动态", "技术", "方案", "能力", "效果",
    "支持", "同时", "其中", "包括", "关于", "目前", "显著", "主要", "利用", "不同",
})

_CONCEPT_SYNONYMS: dict[str, str] = {
    "llms": "llm",
    "large-language-model": "llm",
    "large-language-models": "llm",
    "gpus": "gpu",
    "cpus": "cpu",
    "rags": "rag",
    "agents": "agent",
    "transformers": "transformer",
    "benchmarks": "benchmark",
    "kv_cache": "kv-cache",
    "co-packaged-optics": "cpo",
    "copackaged-optics": "cpo",
    "serdes-448g": "448g-serdes",
}

_SHALLOW_REASON_RE = re.compile(r"浅|已知|太浅|科普|入门|shallow|known|basic|intro", re.I)

# 单一权威权重真源（规格书 §2.2）：供实时回响、对称撤销、30 天账本重算共享
_VERDICT_WEIGHTS: dict[str, dict[str, Any]] = {
    "high_value": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "verify_l3": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "deep_intel_keep": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "wechat_pushed": {
        "c_pos": 1.5, "c_neg": 0.0, "t_pos": 1.0, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "mcp_fetched": {
        "c_pos": 1.2, "c_neg": 0.0, "t_pos": 0.8, "t_neg": 0.0,
        "aff": 0.04, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "cited_in_output": {
        "c_pos": 2.0, "c_neg": 0.0, "t_pos": 1.2, "t_neg": 0.0,
        "aff": 0.06, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "medium_value": {
        "c_pos": 0.15, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.0, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "kept_to_vault": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "useful": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "cited_in_answer": {
        "c_pos": 0.6, "c_neg": 0.0, "t_pos": 0.4, "t_neg": 0.0,
        "aff": 0.02, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "opened_original": {
        "c_pos": 0.3, "c_neg": 0.0, "t_pos": 0.2, "t_neg": 0.0,
        "aff": 0.01, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "idea_adopted": {
        "c_pos": 0.8, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.03, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "no_value": {
        "c_pos": 0.0, "c_neg": 1.2, "t_pos": 0.0, "t_neg": 0.8,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "irrelevant": {
        "c_pos": 0.0, "c_neg": 1.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "retract": {
        "c_pos": 0.0, "c_neg": 1.2, "t_pos": 0.0, "t_neg": 0.8,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "archive_cleanup": {
        "c_pos": 0.0, "c_neg": 1.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "deep_intel_dismiss": {
        "c_pos": 0.0, "c_neg": 1.0, "t_pos": 0.0, "t_neg": 0.6,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "question_dismiss": {
        "c_pos": 0.0, "c_neg": 0.8, "t_pos": 0.0, "t_neg": 0.0,
        "aff": -0.03, "depth": 0.0, "known_inc": 0, "streak_aff": True,
    },
    "idea_dismissed": {
        "c_pos": 0.0, "c_neg": 0.4, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.0, "depth": 0.0, "known_inc": 0, "streak_aff": False,
    },
    "known": {
        "c_pos": 0.3, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.0,
        "aff": 0.0, "depth": 0.4, "known_inc": 1, "streak_aff": False,
    },
    "too_shallow": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.4,
        "aff": 0.0, "depth": 0.5, "known_inc": 0, "streak_aff": False,
    },
    "insufficient": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.4,
        "aff": 0.0, "depth": 0.3, "known_inc": 0, "streak_aff": False,
    },
    "question_insufficient": {
        "c_pos": 0.0, "c_neg": 0.0, "t_pos": 0.0, "t_neg": 0.4,
        "aff": 0.0, "depth": 0.3, "known_inc": 0, "streak_aff": False,
    },
}

_VALUE_EVENT_TO_VERDICT: dict[str, str] = {
    "cited_in_output": "cited_in_output",
    "kept_to_vault": "kept_to_vault",
    "cited_in_answer": "cited_in_answer",
    "opened_original": "opened_original",
    "mcp_fetched": "mcp_fetched",
    "verify_l3": "verify_l3",
    "retract": "retract",
    "archive_cleanup": "archive_cleanup",
    "deep_intel_keep": "deep_intel_keep",
    "deep_intel_dismiss": "deep_intel_dismiss",
    "question_insufficient": "question_insufficient",
    "question_dismiss": "question_dismiss",
    "idea_adopted": "idea_adopted",
    "idea_dismissed": "idea_dismissed",
    "wechat_pushed": "wechat_pushed",
}


def normalize_concept(term: str) -> str:
    """标准化概念词：小写、空白/下划线转连字符、去首尾标点、同义词归一，长度 2–40。"""
    if not isinstance(term, str):
        return ""
    cleaned = term.strip().strip(".,;:!?'\"`()[]{}、。，；：！？【】（）“”‘’-_/+*#@")
    if not cleaned:
        return ""
    cleaned = re.sub(r"[\s_]+", "-", cleaned.lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    cleaned = _CONCEPT_SYNONYMS.get(cleaned, cleaned)
    if len(cleaned) > 40:
        cleaned = cleaned[:40].rstrip("-")
    if len(cleaned) < 2 or cleaned.isdigit():
        return ""
    return cleaned


def extract_concepts(text: str, *, limit: int = 8) -> list[str]:
    """从标题与摘要中提取去停用词后的高区分度英文/中文技术概念，保留出现顺序。"""
    if not text:
        return []
    cleaned = re.sub(r"https?://\S+", " ", text)
    cleaned = re.sub(r"\]\([^)]+\)", " ", cleaned)
    cleaned = re.sub(r"\b\d{4}\.\d{4,6}(?:v\d+)?\b", " ", cleaned)
    seen: set[str] = set()
    out: list[str] = []
    # 数字开头的技术规格/速率/频段词（如 448G、224G、1.6T、102.4T、90GHz、5G、3D）
    for raw in re.findall(
        r"(?<![a-zA-Z0-9.])\d+(?:\.\d+)?(?:gbps|tbps|mbps|ghz|mhz|khz|gb|tb|mb|gt|nm|kw|mw|mv|ms|us|ns|g|t|w|v|d|k)(?![a-zA-Z0-9])",
        cleaned,
        flags=re.IGNORECASE,
    ):
        token = raw.lower()
        if token not in seen:
            seen.add(token)
            out.append(token)
            if len(out) >= limit:
                return out
    # 英文技术词/缩写与带连字符术语
    for raw in re.findall(r"[a-zA-Z][a-zA-Z0-9_+-]{1,24}", cleaned):
        token = raw.strip("+-_").lower()
        if len(token) < 2 or token.isdigit() or token in _EN_STOPWORDS:
            continue
        if token not in seen:
            seen.add(token)
            out.append(token)
            if len(out) >= limit:
                return out
    # 中文技术片段：仅在连续汉字中提取有区分度的实词，先去掉首尾单字连接虚词而不是把常用动词/介词一刀切
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,12}", cleaned)
    for chunk in zh_chunks:
        parts = re.split(r"[的了与和及把从向为中上下等或并而其于且]+", chunk)
        for p in parts:
            term = re.sub(r"^(?:基于|针对|通过|使用|利用|采用|从|对|将|在|用|让|使|较)+", "", p.strip())
            term = re.sub(r"(?:进行|实现|得到|取得|带来|多|少|高|低|快|慢)+$", "", term)
            if len(term) < 2 or term in _ZH_STOPWORDS:
                continue
            if len(term) > 6:
                term = term[:6]
            if term not in seen:
                seen.add(term)
                out.append(term)
                if len(out) >= limit:
                    return out
    return out


def _bayesian_score(pos: float, neg: float) -> float:
    return round((pos - neg) / (pos + neg + 2.0), 3)


def _normalize_terms(raw_terms: list[str] | None, *, fallback_text: str = "", limit: int = 6) -> list[str]:
    source = list(raw_terms) if raw_terms else extract_concepts(fallback_text, limit=limit)
    seen: set[str] = set()
    out: list[str] = []
    for raw in source:
        norm = normalize_concept(str(raw))
        if not norm:
            low = str(raw).strip().lower()
            norm = low if 2 <= len(low) <= 40 and not low.isdigit() else ""
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
        if len(out) >= limit:
            break
    return out


def _json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


class TasteModelService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        profiles: ProfileStore,
        usage: UsageStore,
        questions: QuestionStore,
        models: Any,
    ):
        self.workspace = workspace
        self.profiles = profiles
        self.usage = usage
        self.questions = questions
        self.models = models

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS taste_models (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    payload_json TEXT NOT NULL,
                    signal_count_30d INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'realtime_feedback',
                    change_log_json TEXT NOT NULL DEFAULT '{}',
                    acknowledged_at TEXT
                )"""
            )
            cols = {r[1] for r in db.execute("PRAGMA table_info(taste_models)")}
            for name, decl in (
                ("source", "TEXT NOT NULL DEFAULT 'realtime_feedback'"),
                ("change_log_json", "TEXT NOT NULL DEFAULT '{}'"),
                ("acknowledged_at", "TEXT"),
            ):
                if name not in cols:
                    db.execute(f"ALTER TABLE taste_models ADD COLUMN {name} {decl}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS taste_models_active ON taste_models(is_active, revision DESC)"
            )

    @staticmethod
    def _depth_floor_from_profile(depth: str) -> float:
        return {"overview": 1.0, "practical": 2.5, "expert": 3.5}.get(depth, 2.5)

    @staticmethod
    def depth_label(floor: float) -> str:
        level = max(1, min(4, int(round(float(floor)))))
        return DEPTH_LABELS[level]

    def _protected_concepts(self) -> set[str]:
        """汇集不可被负反馈误杀的核心保护词（high_keywords、锁定专题、画像核心领域）。"""
        protected: set[str] = set()

        def _add(raw: str) -> None:
            text = (raw or "").strip()
            if not text:
                return
            protected.add(text.lower())
            norm = normalize_concept(text)
            if norm:
                protected.add(norm)
            for tok in extract_concepts(text, limit=8):
                protected.add(tok.lower())
                ntok = normalize_concept(tok)
                if ntok:
                    protected.add(ntok)

        prompts = self.models.get_domain_prompts().get("value") or {}
        for kw in prompts.get("high_keywords") or []:
            _add(str(kw))
        prof = (self.profiles.current() or {}).get("profile") or {}
        for dom in prof.get("domains") or []:
            _add(str(dom))
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "domain_branches" in tables:
                for row in db.execute("SELECT domain, name FROM domain_branches WHERE locked=1").fetchall():
                    _add(str(row["domain"]))
                    _add(str(row["name"]))
        return protected

    def _is_protected(self, term: str, protected: set[str]) -> bool:
        low = (term or "").strip().lower()
        norm = normalize_concept(term)
        return bool((low and low in protected) or (norm and norm in protected))

    def _collect_active_anchors(self, prof: dict[str, Any]) -> list[str]:
        anchors: list[str] = []
        seen: set[str] = set()

        def _push(label: str) -> None:
            clean = " ".join(label.split())[:120]
            if clean and clean.casefold() not in seen:
                seen.add(clean.casefold())
                anchors.append(clean)

        task_title = str(prof.get("task_title") or "").strip()
        if task_title:
            _push(f"课题：{task_title[:110]}")
        for q in self.questions.list_questions(refresh=False).get("questions", []):
            if q.get("demand_state") in ("active", "open") and q.get("public_query_confirmed") and q.get("public_query"):
                _push(f"探针：{q['public_query'][:80]}")
            if len(anchors) >= 6:
                break

        # 聚合近 7 天公开伴读追问与知识缺口高频词（脱敏，严禁读取 local_only）
        since_7d = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "usage_events" in tables:
                rows = db.execute(
                    """SELECT context_ref, meta_json FROM usage_events
                       WHERE action='reader_followup' AND visibility='public_source' AND at>=?
                       ORDER BY at DESC LIMIT 20""",
                    (since_7d,),
                ).fetchall()
                for r in rows:
                    meta = _json_obj(r["meta_json"])
                    terms = meta.get("concepts") or extract_concepts(str(meta.get("query") or r["context_ref"] or ""), limit=3)
                    for t in terms:
                        norm = normalize_concept(str(t))
                        if norm:
                            _push(f"追问：{norm}")
                        if len(anchors) >= 8:
                            return anchors[:8]
        for miss in self.usage.top_misses(days=7, limit=5, public_only=True):
            terms = extract_concepts(str(miss.get("query") or ""), limit=2)
            for t in terms:
                norm = normalize_concept(t)
                if norm:
                    _push(f"缺口：{norm}")
                if len(anchors) >= 8:
                    return anchors[:8]
        return anchors[:8]

    def _bootstrap_payload(self) -> dict[str, Any]:
        active = self.profiles.current() or {}
        prof = active.get("profile") or {}
        domains = list(prof.get("domains") or [])
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
        prompts = self.models.get_domain_prompts().get("value") or {}
        high_kws = list(prompts.get("high_keywords") or [])[:6]
        exclude_kws = list(prompts.get("exclude_keywords") or [])[:6]

        topics = [
            {
                "name": dom,
                "parent_domain": dom,
                "affinity": 0.72,
                "depth_floor": base_floor,
                "depth_label": self.depth_label(base_floor),
                "trend": "flat",
                "known_count": 0,
                "neg_streak": 0,
            }
            for dom in domains[:12]
        ]
        seen_names = {t["name"].casefold() for t in topics}
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "domain_branches" in tables:
                for row in db.execute("SELECT domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC").fetchall():
                    bname = str(row["name"] or "").strip()
                    if bname and bname.casefold() not in seen_names:
                        seen_names.add(bname.casefold())
                        topics.append(
                            {
                                "name": bname,
                                "parent_domain": str(row["domain"] or ""),
                                "affinity": 0.72 if row["locked"] else 0.65,
                                "depth_floor": base_floor,
                                "depth_label": self.depth_label(base_floor),
                                "trend": "flat",
                                "known_count": 0,
                                "neg_streak": 0,
                                "locked": bool(row["locked"]),
                            }
                        )
        rules: list[dict[str, Any]] = []
        if high_kws:
            rules.append(
                {
                    "id": _id(),
                    "polarity": "prefer",
                    "text": f"优先保留涉及 {'、'.join(high_kws)} 且包含实测数据、边界条件或变更细节的一手技术资料",
                    "evidence": "由初始画像与关注词自动建立",
                    "locked": False,
                }
            )
        if exclude_kws:
            rules.append(
                {
                    "id": _id(),
                    "polarity": "suppress",
                    "text": f"自动降噪纯概念科普或命中排除词（{'、'.join(exclude_kws)}）的低增量内容",
                    "evidence": "由初始排除词策略建立",
                    "locked": False,
                }
            )
        return {
            "computed_at": _now(),
            "signal_count_30d": 0,
            "exploration_quota": 0.1,
            "topics": topics[:20],
            "concept_weights": {},
            "signal_type_weights": {},
            "editorial_rules": rules,
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": [],
            "source_signals": {"proven_hosts": [], "noisy_hosts": []},
            "manual_overrides": {
                "topics": {},
                "concepts": {},
                "forgotten_concepts": {},
                "forgotten_signal_types": {},
            },
        }

    def unseen_sleep_update(self) -> dict[str, Any] | None:
        """若存在尚未被用户确认的睡梦巩固版本（且未被回滚覆盖），返回变更摘要。"""
        with self.workspace.connection() as db:
            row = db.execute(
                """SELECT revision, change_log_json, created_at
                   FROM taste_models
                   WHERE source='sleep_consolidation' AND acknowledged_at IS NULL
                   ORDER BY revision DESC LIMIT 1"""
            ).fetchone()
            if row is None:
                return None
            newer_rollback = db.execute(
                "SELECT 1 FROM taste_models WHERE source='rollback' AND revision>? LIMIT 1",
                (row["revision"],),
            ).fetchone()
            if newer_rollback is not None:
                return None
        log = _json_obj(row["change_log_json"])
        return {
            "revision": row["revision"],
            "created_at": row["created_at"],
            "sleep_day": log.get("sleep_day") or str(row["created_at"])[:10],
            **log,
        }

    def acknowledge_sleep_update(self) -> dict[str, Any]:
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "UPDATE taste_models SET acknowledged_at=? WHERE source='sleep_consolidation' AND acknowledged_at IS NULL",
                (ts,),
            )
        return self.current()

    def sleep_logs(self, limit: int = 7) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT revision, signal_count_30d, source, change_log_json, acknowledged_at, created_at
                   FROM taste_models WHERE source='sleep_consolidation'
                   ORDER BY revision DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {
                "revision": r["revision"],
                "signal_count_30d": r["signal_count_30d"],
                "source": r["source"],
                "change_log": _json_obj(r["change_log_json"]),
                "acknowledged_at": r["acknowledged_at"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    sleep_log = sleep_logs

    def current(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM taste_models WHERE is_active=1 ORDER BY revision DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            payload = json.loads(row["payload_json"])
            payload.setdefault("concept_weights", {})
            payload.setdefault("signal_type_weights", {})
            payload.setdefault("source_signals", {"proven_hosts": [], "noisy_hosts": []})
            payload.setdefault("manual_overrides", {"topics": {}, "concepts": {}, "forgotten_concepts": {}, "forgotten_signal_types": {}})
            keys = set(row.keys())
            return {
                "revision": row["revision"],
                "signal_count_30d": row["signal_count_30d"],
                "created_at": row["created_at"],
                "source": row["source"] if "source" in keys else "realtime_feedback",
                "change_log": _json_obj(row["change_log_json"]) if "change_log_json" in keys else {},
                "acknowledged_at": row["acknowledged_at"] if "acknowledged_at" in keys else None,
                "unseen_sleep_update": self.unseen_sleep_update(),
                **payload,
            }
        payload = self._bootstrap_payload()
        return self._commit_new_revision(payload, signal_count_30d=0, source="bootstrap")

    def _commit_new_revision(
        self,
        payload: dict[str, Any],
        *,
        signal_count_30d: int,
        source: str = "realtime_feedback",
        change_log: dict[str, Any] | None = None,
        acknowledged_at: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        ts = _now()
        payload = {**payload, "computed_at": ts, "signal_count_30d": signal_count_30d}
        log_dict = dict(change_log) if change_log is not None else {}
        with self.workspace.connection(write=True) as db:
            if expected_revision is not None and db.execute(
                "SELECT 1 FROM taste_models WHERE is_active=1 AND revision=?", (expected_revision,),
            ).fetchone() is None:
                raise WorkspaceError("认知画像在睡梦巩固期间已更新", 409)
            db.execute("UPDATE taste_models SET is_active=0 WHERE is_active=1")
            cur = db.execute(
                """INSERT INTO taste_models
                   (payload_json, signal_count_30d, is_active, created_at, source, change_log_json, acknowledged_at)
                   VALUES (?,?,1,?,?,?,?)""",
                (_json(payload), signal_count_30d, ts, source, _json(log_dict), acknowledged_at),
            )
            rev = cur.lastrowid
            if source == "sleep_consolidation":
                log_dict["to_revision"] = rev
                db.execute(
                    "UPDATE taste_models SET change_log_json=? WHERE revision=?",
                    (_json(log_dict), rev),
                )
        return {
            "revision": rev,
            "created_at": ts,
            "source": source,
            "change_log": log_dict,
            "acknowledged_at": acknowledged_at,
            "unseen_sleep_update": self.unseen_sleep_update(),
            **payload,
        }

    def _base_payload_from_state(self, state: dict[str, Any]) -> dict[str, Any]:
        return {
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": [dict(t) for t in state.get("topics") or []],
            "concept_weights": {k: dict(v) for k, v in (state.get("concept_weights") or {}).items()},
            "signal_type_weights": {k: dict(v) for k, v in (state.get("signal_type_weights") or {}).items()},
            "editorial_rules": [dict(r) for r in (state.get("editorial_rules") or [])],
            "active_anchors": list(state.get("active_anchors") or []),
            "recent_deltas": list(state.get("recent_deltas") or []),
            "source_signals": dict(state.get("source_signals") or {"proven_hosts": [], "noisy_hosts": []}),
            "sleep_learning": dict(state.get("sleep_learning") or {}),
            "manual_overrides": {
                "topics": dict((state.get("manual_overrides") or {}).get("topics") or {}),
                "concepts": dict((state.get("manual_overrides") or {}).get("concepts") or {}),
                "forgotten_concepts": dict((state.get("manual_overrides") or {}).get("forgotten_concepts") or {}),
                "forgotten_signal_types": dict((state.get("manual_overrides") or {}).get("forgotten_signal_types") or {}),
            },
        }

    def _match_or_create_topic(
        self,
        topics: list[dict[str, Any]],
        *,
        domain: str,
        topic: str,
        topic_branch: str,
        base_floor: float,
        local_topic: str = "",
    ) -> dict[str, Any]:
        branch_clean = (local_topic or topic_branch or "").strip()[:80]
        topic_clean = (topic or "").strip()[:80]
        domain_clean = (domain or "").strip()[:80]
        if branch_clean:
            matched = next((t for t in topics if t["name"].casefold() == branch_clean.casefold()), None)
            if matched is None:
                matched = {
                    "name": branch_clean,
                    "parent_domain": domain_clean,
                    "affinity": 0.65,
                    "depth_floor": base_floor,
                    "depth_label": self.depth_label(base_floor),
                    "trend": "flat",
                    "known_count": 0,
                    "neg_streak": 0,
                }
                topics.append(matched)
            if local_topic:
                matched["local_only"] = True
            return matched

        target_name = topic_clean or domain_clean or "未分类"
        matched = next((t for t in topics if t["name"].casefold() == target_name.casefold()), None)
        if matched is None and domain_clean:
            matched = next((t for t in topics if t["name"].casefold() == domain_clean.casefold()), None)
        if matched is None:
            matched = {
                "name": target_name,
                "parent_domain": domain_clean or target_name,
                "affinity": 0.65,
                "depth_floor": base_floor,
                "depth_label": self.depth_label(base_floor),
                "trend": "flat",
                "known_count": 0,
                "neg_streak": 0,
            }
            topics.append(matched)
        return matched

    def _apply_verdict_delta(
        self,
        *,
        matched: dict[str, Any],
        concept_weights: dict[str, dict[str, Any]],
        type_weights: dict[str, dict[str, Any]],
        terms: list[str],
        signal_type: str,
        verdict: str,
        reason: str = "",
        weight: float = 0.0,
        protected: set[str],
        direction: int = 1,
        decay: float = 1.0,
        ts_now: str = "",
        forgotten_concepts: dict[str, str] | None = None,
        forgotten_types: dict[str, str] | None = None,
        protect_affinity: bool = False,
    ) -> None:
        """单一真源对称权重步进原语（direction=+1 施加，direction=-1 对称撤销）。"""
        spec = _VERDICT_WEIGHTS.get(verdict)
        if spec is None:
            step_c = 0.7 if weight else 0.5
            spec = {
                "c_pos": step_c, "c_neg": 0.0, "t_pos": 0.5, "t_neg": 0.0,
                "aff": 0.03 * max(float(weight or 0.5), 0.4),
                "depth": 0.0, "known_inc": 0, "streak_aff": False,
            }

        c_pos = float(spec["c_pos"]) * decay
        c_neg = float(spec["c_neg"]) * decay
        t_pos = float(spec["t_pos"]) * decay
        t_neg = float(spec["t_neg"]) * decay
        depth_delta = float(spec["depth"])
        if verdict == "medium_value" and _SHALLOW_REASON_RE.search(reason or ""):
            depth_delta += 0.2

        ts_stamp = ts_now or _now()

        for term in terms:
            if forgotten_concepts and ts_stamp <= forgotten_concepts.get(term, ""):
                continue
            neg_effective = 0.0 if (c_neg > 0 and self._is_protected(term, protected)) else c_neg
            if c_pos == 0.0 and neg_effective == 0.0:
                continue
            entry = dict(concept_weights.get(term) or {"pos": 0.0, "neg": 0.0, "score": 0.0})
            entry["pos"] = max(0.0, round(float(entry.get("pos", 0.0)) + direction * c_pos, 3))
            entry["neg"] = max(0.0, round(float(entry.get("neg", 0.0)) + direction * neg_effective, 3))
            if direction < 0 and not entry.get("manual") and (entry["pos"] + entry["neg"]) < 0.05:
                concept_weights.pop(term, None)
            else:
                entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
                entry["updated_at"] = ts_stamp
                concept_weights[term] = entry

        if signal_type and (t_pos > 0 or t_neg > 0):
            if not (forgotten_types and ts_stamp <= forgotten_types.get(signal_type, "")):
                t_entry = dict(type_weights.get(signal_type) or {"pos": 0.0, "neg": 0.0, "score": 0.0})
                t_entry["pos"] = max(0.0, round(float(t_entry.get("pos", 0.0)) + direction * t_pos, 3))
                t_entry["neg"] = max(0.0, round(float(t_entry.get("neg", 0.0)) + direction * t_neg, 3))
                if direction < 0 and (t_entry["pos"] + t_entry["neg"]) < 0.05:
                    type_weights.pop(signal_type, None)
                else:
                    t_entry["score"] = _bayesian_score(t_entry["pos"], t_entry["neg"])
                    type_weights[signal_type] = t_entry

        old_floor = float(matched.get("depth_floor", 2.5))
        old_aff = float(matched.get("affinity", 0.65))
        new_floor = max(1.0, min(4.0, round(old_floor + direction * depth_delta, 1)))
        matched["depth_floor"] = new_floor
        matched["depth_label"] = self.depth_label(new_floor)
        if spec["known_inc"]:
            matched["known_count"] = max(0, int(matched.get("known_count", 0)) + direction * int(spec["known_inc"]))

        if direction > 0:
            if spec["streak_aff"]:
                matched["neg_streak"] = int(matched.get("neg_streak", 0)) + 1
                if matched["neg_streak"] >= 2 and not protect_affinity:
                    matched["affinity"] = max(0.1, round(old_aff + float(spec["aff"]) * decay, 2))
                    matched["trend"] = "down"
            elif spec["aff"] > 0:
                matched["neg_streak"] = 0
                matched["affinity"] = min(1.0, round(old_aff + float(spec["aff"]) * decay, 2))
                matched["trend"] = "up"
        else:
            if spec["streak_aff"]:
                old_streak = int(matched.get("neg_streak", 0))
                matched["neg_streak"] = max(0, old_streak - 1)
                if old_streak >= 2 and not protect_affinity:
                    matched["affinity"] = min(1.0, round(old_aff - float(spec["aff"]) * decay, 2))
            elif spec["aff"] > 0:
                matched["affinity"] = max(0.1, round(old_aff - float(spec["aff"]) * decay, 2))

    @staticmethod
    def _format_effect(verdict: str, terms_preview: str, matched: dict[str, Any], depth_label: str) -> str:
        if verdict in ("high_value", "verify_l3", "deep_intel_keep", "wechat_pushed"):
            return f"已按高价值强化「{terms_preview}」（后续优先追踪同类深度证据）"
        if verdict == "cited_in_output":
            return f"已强力记录引用概念「{terms_preview}」（后续优先追踪同类高价值证据）"
        if verdict == "medium_value":
            return f"已按一般价值校准「{terms_preview}」（深度底线为 {depth_label}）"
        if verdict in ("kept_to_vault", "useful"):
            return f"已沉淀智库并轻度强化「{terms_preview}」（待精读评价确认）"
        if verdict in ("no_value", "irrelevant", "retract", "archive_cleanup", "deep_intel_dismiss", "question_dismiss"):
            return f"已记录负向纠偏并下调非保护概念「{terms_preview}」"
        if verdict == "known":
            return f"未降热度，已强化「{terms_preview}」兴趣并将深度底线抬至 {depth_label}"
        if verdict in ("too_shallow", "insufficient", "question_insufficient"):
            return f"已记录「{matched['name']}」需要更深实证（未扣概念分），深度底线为 {depth_label}"
        return f"已更新「{terms_preview}」偏好权重"

    def apply_signal_feedback(
        self,
        *,
        domain: str,
        topic: str = "",
        topic_branch: str = "",
        title: str = "",
        verdict: str,
        weight: float = 0.0,
        summary: str = "",
        signal_type: str = "",
        concepts: list[str] | None = None,
        reason: str = "",
        visibility: str = "public_source",
        replace_verdict: str | None = None,
        replace_reason: str = "",
    ) -> dict[str, Any]:
        """根据轻反馈、伴读评价或采纳动作立即更新细粒度概念、信息形态、深度底线与专题热度。"""
        if visibility != "public_source":
            state = self.current()
            return {
                **state,
                "last_effect": "私有资料评价仅用于本机智库分级，不外发概念",
                "taste_skipped": True,
            }

        state = self.current()
        base = self._base_payload_from_state(state)
        topics = base["topics"]
        concept_weights = base["concept_weights"]
        type_weights = base["signal_type_weights"]
        prof = (self.profiles.current() or {}).get("profile") or {}
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
        matched = self._match_or_create_topic(
            topics, domain=domain, topic=topic,
            topic_branch=topic_branch, base_floor=base_floor, local_topic=learning_topic(prof, domain, title, summary),
        )
        protect_affinity = matched["name"] == domain and is_confirmed_domain(prof, domain)
        terms = _normalize_terms(concepts, fallback_text=f"{title} {summary[:160]}", limit=6)
        protected = self._protected_concepts()
        ts_now = _now()

        if replace_verdict:
            self._apply_verdict_delta(
                matched=matched,
                concept_weights=concept_weights,
                type_weights=type_weights,
                terms=terms,
                signal_type=signal_type,
                verdict=replace_verdict,
                reason=replace_reason,
                weight=weight,
                protected=protected,
                direction=-1,
                ts_now=ts_now,
                protect_affinity=protect_affinity,
            )

        self._apply_verdict_delta(
            matched=matched,
            concept_weights=concept_weights,
            type_weights=type_weights,
            terms=terms,
            signal_type=signal_type,
            verdict=verdict,
            reason=reason,
            weight=weight,
            protected=protected,
            direction=1,
            ts_now=ts_now,
            protect_affinity=protect_affinity,
        )

        if len(concept_weights) > 80:
            trimmed = sorted(
                concept_weights.items(),
                key=lambda kv: (bool(kv[1].get("manual")), abs(float(kv[1].get("score", 0.0))), str(kv[1].get("updated_at", ""))),
                reverse=True,
            )[:80]
            concept_weights = dict(trimmed)

        topics.sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)
        if matched["name"] in base["manual_overrides"]["topics"] and "depth_floor" in base["manual_overrides"]["topics"][matched["name"]]:
            base["manual_overrides"]["topics"][matched["name"]]["depth_floor"] = matched["depth_floor"]
        terms_preview = "、".join(t for t in terms[:3] if not (verdict in ("no_value", "irrelevant") and self._is_protected(t, protected))) or matched["name"]
        effect = self._format_effect(verdict, terms_preview, matched, matched["depth_label"])
        deltas = [
            {"action": verdict, "target": (title or matched["name"])[:80], "effect": effect, "at": ts_now},
            *base["recent_deltas"],
        ][:10]
        payload = {
            **base,
            "topics": topics[:20],
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": deltas,
        }
        updated = self._commit_new_revision(
            payload,
            signal_count_30d=int(state.get("signal_count_30d", 0)) + (0 if replace_verdict else 1),
            source="realtime_feedback",
        )
        return {**updated, "last_effect": effect}

    def apply_usage_event(self, event: dict[str, Any]) -> None:
        """对成功写入的新公开事件应用与夜间回放相同的权重。"""
        if event["deduplicated"] or event["visibility"] != "public_source":
            return
        verdict = _VALUE_EVENT_TO_VERDICT.get(event["action"])
        meta = _json_obj(event["meta_json"])
        if not verdict or not (meta.get("domain") or meta.get("topic_branch")):
            return
        self.apply_signal_feedback(
            domain=meta.get("domain") or "",
            topic_branch=meta.get("topic_branch") or "",
            title=meta.get("title") or "",
            summary=meta.get("summary") or "",
            signal_type=meta.get("signal_type") or "",
            concepts=meta.get("concepts") or [],
            verdict=verdict,
        )

    def reverse_feedback(
        self,
        *,
        domain: str,
        topic: str = "",
        topic_branch: str = "",
        title: str = "",
        summary: str = "",
        signal_type: str = "",
        verdict: str,
        reason: str = "",
        concepts: list[str] | None = None,
        visibility: str = "public_source",
    ) -> dict[str, Any]:
        """严格对称撤销指定反馈对认知画像的贡献（供误剔除恢复或覆盖前抵消）。"""
        if visibility != "public_source":
            state = self.current()
            return {
                **state,
                "last_effect": "私有资料操作不改动公开认知画像",
                "taste_skipped": True,
            }

        state = self.current()
        base = self._base_payload_from_state(state)
        topics = base["topics"]
        concept_weights = base["concept_weights"]
        type_weights = base["signal_type_weights"]
        prof = (self.profiles.current() or {}).get("profile") or {}
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
        matched = self._match_or_create_topic(
            topics, domain=domain, topic=topic,
            topic_branch=topic_branch, base_floor=base_floor, local_topic=learning_topic(prof, domain, title, summary),
        )
        terms = _normalize_terms(concepts, fallback_text=f"{title} {summary[:160]}", limit=6)
        protected = self._protected_concepts()
        ts_now = _now()

        self._apply_verdict_delta(
            matched=matched,
            concept_weights=concept_weights,
            type_weights=type_weights,
            terms=terms,
            signal_type=signal_type,
            verdict=verdict,
            reason=reason,
            protected=protected,
            direction=-1,
            ts_now=ts_now,
            protect_affinity=matched["name"] == domain and is_confirmed_domain(prof, domain),
        )

        effect = f"已对称回滚「{verdict}」对「{matched['name']}」及概念的权重影响"
        deltas = [
            {"action": f"reverse:{verdict}", "target": (title or matched["name"])[:80], "effect": effect, "at": ts_now},
            *base["recent_deltas"],
        ][:10]
        payload = {
            **base,
            "topics": topics[:20],
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": deltas,
        }
        updated = self._commit_new_revision(
            payload,
            signal_count_30d=max(0, int(state.get("signal_count_30d", 0)) - 1),
            source="realtime_feedback",
        )
        return {**updated, "last_effect": effect}

    def forget_concept(self, *, revision: int, concept: str) -> dict[str, Any]:
        """白盒移除/遗忘已学到的细粒度概念权重，防止误学锁定。"""
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再操作", 409)
        base = self._base_payload_from_state(state)
        raw_low = concept.strip().lower()
        norm_key = normalize_concept(concept) or raw_low
        base["concept_weights"] = {
            k: v
            for k, v in base["concept_weights"].items()
            if k.lower() != raw_low and normalize_concept(k) != norm_key
        }
        base["manual_overrides"]["concepts"].pop(norm_key, None)
        base["manual_overrides"]["concepts"].pop(raw_low, None)
        ts_now = _now()
        base["manual_overrides"]["forgotten_concepts"][norm_key] = ts_now
        base["recent_deltas"] = [
            {
                "action": "forget_concept",
                "target": concept[:80],
                "effect": f"已移除概念权重「{concept}」",
                "at": ts_now,
            },
            *base["recent_deltas"],
        ][:10]
        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit",
        )

    def update_rules(self, *, revision: int, rules: list[dict[str, Any]]) -> dict[str, Any]:
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再保存", 409)
        if not isinstance(rules, list) or len(rules) > 25:
            raise WorkspaceError("筛选条款数量不能超过 25 条", 422)
        normalized: list[dict[str, Any]] = []
        for item in rules:
            if not isinstance(item, dict):
                raise WorkspaceError("条款格式无效", 422)
            polarity = str(item.get("polarity") or "prefer")
            text = str(item.get("text") or "").strip()
            if polarity not in ("prefer", "suppress") or not text or len(text) > 240:
                raise WorkspaceError("条款内容须为 1–240 字符且极性有效", 422)
            normalized.append(
                {
                    "id": str(item.get("id") or _id()),
                    "polarity": polarity,
                    "text": text,
                    "evidence": str(item.get("evidence") or "用户显式维护").strip()[:120],
                    "locked": bool(item.get("locked", True)),
                }
            )
        base = self._base_payload_from_state(state)
        base["editorial_rules"] = normalized
        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit",
        )

    def _recompute_from_ledger(
        self,
        state: dict[str, Any],
        *,
        sleep_updates: dict[str, Any] | None = None,
        source_signals: dict[str, list[str]] | None = None,
        use_model: bool = False,
    ) -> tuple[dict[str, Any], int]:
        """基于 30 天公开账本按小时量化衰减幂等重算，彻底消除原地累乘衰减。"""
        base = self._base_payload_from_state(state)
        prev_topics = {t["name"].casefold(): t for t in (state.get("topics") or [])}
        prof = (self.profiles.current() or {}).get("profile") or {}
        domains = list(prof.get("domains") or [])
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))
        manual_overrides = base["manual_overrides"]
        manual_topics = manual_overrides.get("topics") or {}
        manual_concepts = manual_overrides.get("concepts") or {}
        forgotten_concepts = manual_overrides.get("forgotten_concepts") or {}
        forgotten_types = manual_overrides.get("forgotten_signal_types") or {}

        # 1. 重建静态主题基线（profile.domains + domain_branches）
        topics: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for dom in domains[:12]:
            dname = str(dom).strip()
            if not dname or dname.casefold() in seen_names:
                continue
            seen_names.add(dname.casefold())
            topics.append(
                {
                    "name": dname,
                    "parent_domain": dname,
                    "affinity": 0.72,
                    "depth_floor": base_floor,
                    "depth_label": self.depth_label(base_floor),
                    "trend": "flat",
                    "known_count": 0,
                    "neg_streak": 0,
                }
            )
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "domain_branches" in tables:
                for row in db.execute("SELECT domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC").fetchall():
                    bname = str(row["name"] or "").strip()
                    if not bname or bname.casefold() in seen_names:
                        continue
                    seen_names.add(bname.casefold())
                    topics.append(
                        {
                            "name": bname,
                            "parent_domain": str(row["domain"] or ""),
                            "affinity": 0.72 if row["locked"] else 0.65,
                            "depth_floor": base_floor,
                            "depth_label": self.depth_label(base_floor),
                            "trend": "flat",
                            "known_count": 0,
                            "neg_streak": 0,
                            "locked": bool(row["locked"]),
                        }
                    )

        # 2. 读取 30 天严格公开账本并按显式优先规则去重
        behavior = self.usage.recent_behavior_summary(days=30, public_only=True)
        evaluations = behavior.get("evaluations") or []
        feedbacks = behavior.get("feedbacks") or []
        events = behavior.get("events") or []

        eval_by_key = {e["article_key"]: e for e in evaluations if e.get("article_key")}
        eval_targets: set[str] = {e["target_id"] for e in evaluations if e.get("target_id")}
        current_votes: dict[str, str] = {}
        depth_keys: set[str] = set()
        for fb in feedbacks:
            if fb.get("article_key") in eval_by_key:
                if fb.get("actor") == "user":
                    if fb["verdict"] in ("high_value", "medium_value", "no_value", "useful", "irrelevant"):
                        current_votes.setdefault(fb["article_key"], fb["verdict"])
                    elif fb["verdict"] in ("known", "too_shallow"):
                        depth_keys.add(fb["article_key"])
                ev = fb.get("evidence") or {}
                for tid in (fb.get("target_id"), ev.get("candidate_id"), ev.get("item_id")):
                    if tid:
                        eval_targets.add(str(tid))

        ledger_items: list[dict[str, Any]] = []
        for ev in evaluations:
            vote = current_votes.get(ev["article_key"])
            # 旧版为「已知／太浅」附写的一般价值行仅作深度反馈回放。
            if vote is None and ev["rating"] == "medium_value" and ev["article_key"] in depth_keys:
                continue
            ledger_items.append(
                {
                    "at": ev.get("updated_at") or ev.get("created_at") or _now(),
                    "verdict": vote if vote in ("useful", "irrelevant") else ev["rating"],
                    "reason": ev.get("reason") or "",
                    "domain": ev.get("domain") or "",
                    "topic": ev.get("topic_branch") or ev.get("domain") or "",
                    "topic_branch": ev.get("topic_branch") or "",
                    "title": "",
                    "summary": "",
                    "signal_type": "",
                    "concepts": ev.get("concepts") or [],
                }
            )
            # 若评价表未携带 title/signal_type，尝试从关联的 feedback_records 补齐
            for fb in feedbacks:
                if fb.get("article_key") == ev.get("article_key") and fb.get("evidence"):
                    evd = fb["evidence"]
                    ledger_items[-1]["title"] = str(evd.get("title") or "")
                    ledger_items[-1]["summary"] = str((evd.get("screening") or {}).get("summary") or evd.get("excerpt") or "")[:160]
                    ledger_items[-1]["signal_type"] = str(evd.get("signal_type") or (evd.get("screening") or {}).get("signal_type") or "")
                    if not ledger_items[-1]["concepts"]:
                        ledger_items[-1]["concepts"] = list(evd.get("concepts") or [])
                    break

        seen_fb_keys: set[tuple[str, str]] = set()
        for fb in feedbacks:
            ak = str(fb.get("article_key") or f"{fb['target_type']}:{fb['target_id']}")
            verdict = fb["verdict"]
            # 显式阅读评价覆盖同文章旧的价值反馈，但不覆盖正交深度反馈
            if ak in eval_by_key and verdict in ("high_value", "medium_value", "no_value", "useful", "irrelevant"):
                continue
            dedup_key = (ak, verdict)
            if dedup_key in seen_fb_keys:
                continue
            seen_fb_keys.add(dedup_key)
            evd = fb.get("evidence") or {}
            if fb["target_type"] == "question" and not evd.get("domain"):
                continue
            ledger_items.append(
                {
                    "at": fb.get("at") or _now(),
                    "verdict": verdict,
                    "reason": fb.get("reason") or "",
                    "domain": str(evd.get("domain") or ""),
                    "topic": str(evd.get("topic_branch") or evd.get("topic") or evd.get("domain") or ""),
                    "topic_branch": str(evd.get("topic_branch") or ""),
                    "title": str(evd.get("title") or ""),
                    "summary": str((evd.get("screening") or {}).get("summary") or evd.get("excerpt") or "")[:160],
                    "signal_type": str(evd.get("signal_type") or (evd.get("screening") or {}).get("signal_type") or ""),
                    "concepts": list(evd.get("concepts") or []),
                }
            )

        feedback_ids = {str(fb.get("id") or "") for fb in feedbacks if fb.get("id")}
        for evt in events:
            if evt.get("context_ref") and str(evt["context_ref"]) in feedback_ids:
                continue
            action = evt.get("action") or ""
            verdict = _VALUE_EVENT_TO_VERDICT.get(action)
            if not verdict:
                continue
            meta = evt.get("meta") or {}
            if not meta.get("domain") and not meta.get("topic_branch"):
                continue
            ak = str(meta.get("article_key") or "")
            if action == "kept_to_vault" and ((ak and ak in eval_by_key) or evt.get("target_id") in eval_targets):
                continue
            ledger_items.append(
                {
                    "at": evt.get("at") or _now(),
                    "verdict": verdict,
                    "reason": str(meta.get("reason") or ""),
                    "domain": str(meta.get("domain") or ""),
                    "topic": str(meta.get("topic_branch") or meta.get("domain") or ""),
                    "topic_branch": str(meta.get("topic_branch") or ""),
                    "title": str(meta.get("title") or ""),
                    "summary": str(meta.get("summary") or ""),
                    "signal_type": str(meta.get("signal_type") or ""),
                    "concepts": list(meta.get("concepts") or []),
                }
            )

        ledger_items.sort(key=lambda it: str(it.get("at") or ""))
        now_utc = datetime.now(timezone.utc)
        today_str = now_utc.date().isoformat()
        protected = self._protected_concepts()
        concept_weights: dict[str, dict[str, Any]] = {}
        type_weights: dict[str, dict[str, Any]] = {}
        touched_topics: set[str] = set()

        for item in ledger_items:
            ts_str = str(item["at"])
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age_hours = max(0, int((now_utc - dt).total_seconds() // 3600))
            except Exception:
                age_hours = 0
            decay = math.exp(-DECAY_LAMBDA * (age_hours / 24.0))
            matched = self._match_or_create_topic(
                topics,
                domain=item["domain"],
                topic=item["topic"],
                topic_branch=item["topic_branch"],
                base_floor=base_floor,
                local_topic=learning_topic(prof, item["domain"], item["title"], item["summary"]),
            )
            touched_topics.add(matched["name"].casefold())
            terms = _normalize_terms(
                item["concepts"],
                fallback_text=f"{item['title']} {item['summary']}",
                limit=6,
            )
            self._apply_verdict_delta(
                matched=matched,
                concept_weights=concept_weights,
                type_weights=type_weights,
                terms=terms,
                signal_type=item["signal_type"],
                verdict=item["verdict"],
                reason=item["reason"],
                protected=protected,
                direction=1,
                decay=decay,
                ts_now=ts_str,
                forgotten_concepts=forgotten_concepts,
                forgotten_types=forgotten_types,
                protect_affinity=matched["name"] == item["domain"] and is_confirmed_domain(prof, item["domain"]),
            )

        # 3. 睡梦深度校准与 LLM 提纯概念增量
        depth_reasons: dict[str, str] = {}
        learned = base["sleep_learning"]
        min_day = (now_utc - timedelta(days=30)).date().isoformat()
        concepts_by_term = {
            term: item for term, item in (learned.get("concepts") or {}).items()
            if item["day"] >= min_day and item["day"] > forgotten_concepts.get(term, "")[:10]
        }
        depth_by_topic = {
            key: item for key, item in (learned.get("depth") or {}).items() if item["day"] >= min_day
        }
        if sleep_updates:
            day = sleep_updates["day"]
            for polarity, key in (("prefer", "prefer_concepts"), ("suppress", "suppress_concepts")):
                for term in sleep_updates[key][:10]:
                    concepts_by_term[term] = {"polarity": polarity, "day": day}
            for adjustment in sleep_updates["depth_adjustments"][:8]:
                if isinstance(adjustment, dict) and (topic := str(adjustment.get("topic") or "").strip()):
                    depth_by_topic[topic.casefold()] = {**adjustment, "day": day}
        base["sleep_learning"] = {"concepts": concepts_by_term, "depth": depth_by_topic}

        sleep_concepts: dict[str, dict[str, Any]] = {}
        for norm, learning in concepts_by_term.items():
            if learning["day"] >= min_day and learning["day"] > forgotten_concepts.get(norm, "")[:10]:
                sleep_concepts[norm] = learning
            if learning["polarity"] == "prefer":
                self._apply_verdict_delta(
                    matched=self._match_or_create_topic(topics, domain="", topic="", topic_branch="", base_floor=base_floor),
                    concept_weights=concept_weights, type_weights=type_weights, terms=[norm],
                    signal_type="", verdict="high_value", reason="", protected=protected,
                    decay=math.exp(-DECAY_LAMBDA * max(0, (now_utc.date() - datetime.fromisoformat(learning["day"]).date()).days)),
                    ts_now=learning["day"],
                )
            else:
                if self._is_protected(norm, protected):
                    continue
                if norm in manual_concepts and (manual_concepts[norm].get("polarity") == "prefer"):
                    continue
                self._apply_verdict_delta(
                    matched=self._match_or_create_topic(topics, domain="", topic="", topic_branch="", base_floor=base_floor),
                    concept_weights=concept_weights, type_weights=type_weights, terms=[norm],
                    signal_type="", verdict="no_value", reason="", protected=protected,
                    decay=math.exp(-DECAY_LAMBDA * max(0, (now_utc.date() - datetime.fromisoformat(learning["day"]).date()).days)),
                    ts_now=learning["day"],
                )
        base["sleep_learning"]["concepts"] = sleep_concepts

        for adj in depth_by_topic.values():
            tname = str(adj.get("topic") or "").strip()
            if not tname or (manual_topics.get(tname) or {}).get("depth_floor") is not None:
                continue
            try:
                delta = max(-0.5, min(0.5, float(adj.get("delta") or 0.0)))
            except (TypeError, ValueError):
                continue
            if abs(delta) < 0.05:
                continue
            matched = self._match_or_create_topic(
                topics, domain=tname, topic=tname, topic_branch="", base_floor=base_floor,
            )
            if matched.get("manual_depth"):
                continue
            new_floor = max(1.0, min(4.0, round(float(matched["depth_floor"]) + delta, 1)))
            matched["depth_floor"] = new_floor
            matched["depth_label"] = self.depth_label(new_floor)
            depth_reasons[matched["name"].casefold()] = str(adj.get("reason") or "睡梦深度校准")[:120]

        # 4. 30 天无交互主题向默认水位回调 0.2（按日幂等），及沉默疲劳主题温和降温
        fatigued_topics = {
            str(f.get("name") or "").casefold()
            for f in (behavior.get("silent_fatigue") or [])
            if f.get("kind") == "topic" and f.get("name")
        }
        fatigued_domains = {
            str(f.get("domain") or "").casefold()
            for f in (behavior.get("silent_fatigue") or [])
            if f.get("kind") == "topic" and f.get("domain")
        }
        for t in topics:
            tkey = t["name"].casefold()
            ov = manual_topics.get(t["name"]) or next(
                (v for k, v in manual_topics.items() if k.casefold() == tkey), {}
            )
            prev_t = prev_topics.get(tkey)
            if ov.get("depth_floor") is None and tkey not in touched_topics and prev_t is not None:
                prev_floor = float(prev_t.get("depth_floor", base_floor))
                if abs(prev_floor - base_floor) >= 0.05 and not depth_reasons.get(tkey):
                    if prev_t.get("idle_decay_day") == today_str:
                        t["depth_floor"] = prev_floor
                        t["idle_decay_day"] = today_str
                    else:
                        step = -0.2 if prev_floor > base_floor else 0.2
                        if abs(prev_floor - base_floor) <= 0.2:
                            pulled = base_floor
                        else:
                            pulled = round(prev_floor + step, 1)
                        t["depth_floor"] = max(1.0, min(4.0, pulled))
                        t["idle_decay_day"] = today_str
                    t["depth_label"] = self.depth_label(t["depth_floor"])
            if tkey in fatigued_topics or (not t.get("parent_domain") and tkey in fatigued_domains):
                t["affinity"] = max(0.15, round(float(t["affinity"]) * 0.92, 2))
                if t.get("trend") == "flat":
                    t["trend"] = "down"

        # 5. 回放用户白盒手动覆盖（永不被重算抹除）
        for mname, mov in manual_topics.items():
            matched = next((t for t in topics if t["name"].casefold() == mname.casefold()), None)
            if matched is None:
                matched = self._match_or_create_topic(
                    topics, domain=mname, topic=mname, topic_branch="", base_floor=base_floor,
                )
            if mov.get("depth_floor") is not None:
                matched["depth_floor"] = max(1.0, min(4.0, round(float(mov["depth_floor"]), 1)))
                matched["depth_label"] = self.depth_label(matched["depth_floor"])
                matched["manual_depth"] = True
            if "hidden" in mov:
                matched["hidden"] = bool(mov["hidden"])
            if "pinned" in mov:
                matched["pinned"] = bool(mov["pinned"])

        for mterm, mval in manual_concepts.items():
            norm = normalize_concept(mterm) or mterm.lower()
            entry = dict(concept_weights.get(norm) or {"pos": 0.0, "neg": 0.0})
            if mval.get("polarity") == "suppress":
                entry["pos"] = float(mval.get("pos", 0.0))
                entry["neg"] = max(float(entry.get("neg", 0.0)), float(mval.get("neg", 1.5)))
            else:
                entry["pos"] = max(float(entry.get("pos", 0.0)), float(mval.get("pos", 1.5)))
                entry["neg"] = float(mval.get("neg", 0.0))
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            entry["manual"] = True
            entry["updated_at"] = mval.get("updated_at") or _now()
            concept_weights[norm] = entry

        # 过滤微小噪声词并保留前 80 个
        concept_weights = {
            k: v
            for k, v in concept_weights.items()
            if v.get("manual") or (float(v.get("pos", 0.0)) + float(v.get("neg", 0.0)) >= 0.12)
        }
        if len(concept_weights) > 80:
            concept_weights = dict(
                sorted(
                    concept_weights.items(),
                    key=lambda kv: (bool(kv[1].get("manual")), abs(float(kv[1].get("score", 0.0))), str(kv[1].get("updated_at", ""))),
                    reverse=True,
                )[:80]
            )

        type_weights = {
            k: v
            for k, v in type_weights.items()
            if (float(v.get("pos", 0.0)) + float(v.get("neg", 0.0)) >= 0.12)
        }

        topics.sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)

        # 6. 锁定条款 100% 保留，仅更新未锁定条款（上限 4 条）
        locked_rules = [dict(r) for r in (state.get("editorial_rules") or []) if r.get("locked")]
        unlocked_rules = [dict(r) for r in (state.get("editorial_rules") or []) if not r.get("locked")][:4]
        locked_texts = {(r.get("polarity"), r.get("text")) for r in locked_rules}

        if isinstance(sleep_updates, dict) and isinstance(sleep_updates.get("editorial_rules"), list):
            fresh: list[dict[str, Any]] = []
            for row in sleep_updates["editorial_rules"]:
                if not isinstance(row, dict):
                    continue
                pol = str(row.get("polarity") or "")
                txt = str(row.get("text") or "").strip()[:240]
                if pol in ("prefer", "suppress") and txt and (pol, txt) not in locked_texts:
                    fresh.append(
                        {
                            "id": _id(),
                            "polarity": pol,
                            "text": txt,
                            "evidence": str(row.get("evidence") or "睡梦巩固自动归纳")[:120],
                            "locked": False,
                        }
                    )
            if fresh:
                unlocked_rules = fresh[:4]
        elif use_model:
            pool = self.models.get_model_pool()
            enabled = {m["uid"]: m for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")}
            model_uid = pool.get("active_model_uid") if pool.get("active_model_uid") in enabled else next(iter(enabled), "")
            if model_uid and (feedbacks or evaluations or behavior["misses"]):
                try:
                    digest_input = {
                        "topics": [{"name": t["name"], "affinity": t["affinity"], "depth": t["depth_label"]}
                                   for t in topics if not t.get("local_only")][:10],
                        "feedback_verdicts": [
                            {"verdict": f["verdict"], "reason": f["reason"][:120]}
                            for f in feedbacks[:20]
                        ],
                        "evaluation_verdicts": [
                            {"rating": e["rating"], "reason": e["reason"][:120]}
                            for e in evaluations[:15]
                        ],
                        "top_misses": [m["query"][:100] for m in behavior["misses"][:5]],
                        "locked_rules": [r["text"] for r in locked_rules],
                    }
                    reply = self.models.invoke_pool_model(
                        app="screening",
                        usage_app="sleep",
                        model_uid=model_uid,
                        strict_model=False,
                        system=(
                            "你是个人智库偏好提炼器。依据用户的公开主题热度、反馈分布与提问缺口，"
                            "归纳至多 4 条简洁客观的信息筛选条款，不重复 locked_rules。"
                            "严禁臆测未提供信息。输出 JSON 数组，每项含 polarity('prefer'|'suppress')、text(<=120字)、evidence(<=60字)。"
                        ),
                        messages=[{"role": "user", "content": _json(digest_input)}],
                    )
                    parsed = parse_json_block(reply["reply"])
                    if isinstance(parsed, list):
                        fresh = []
                        for row in parsed:
                            if not isinstance(row, dict):
                                continue
                            pol = row.get("polarity")
                            txt = str(row.get("text") or "").strip()[:240]
                            if pol in ("prefer", "suppress") and txt and (pol, txt) not in locked_texts:
                                fresh.append(
                                    {
                                        "id": _id(),
                                        "polarity": pol,
                                        "text": txt,
                                        "evidence": str(row.get("evidence") or "近 30 日行为自动归纳")[:120],
                                        "locked": False,
                                    }
                                )
                        if fresh:
                            unlocked_rules = fresh[:4]
                except Exception:
                    pass

        clean_signals = base["source_signals"]
        if isinstance(source_signals, dict):
            clean_signals = {
                "proven_hosts": [str(h).strip().lower() for h in (source_signals.get("proven_hosts") or []) if str(h).strip()][:12],
                "noisy_hosts": [str(h).strip().lower() for h in (source_signals.get("noisy_hosts") or []) if str(h).strip()][:12],
            }

        signal_count = len(evaluations) + len(feedbacks) + len(events)
        payload = {
            **base,
            "topics": topics[:20],
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "editorial_rules": [*locked_rules, *unlocked_rules][:20],
            "active_anchors": self._collect_active_anchors(prof),
            "source_signals": clean_signals,
            "_depth_reasons": depth_reasons,
        }
        return payload, signal_count

    def evolve_if_due(self, *, force: bool = False, use_model: bool = True) -> dict[str, Any]:
        """基于近 30 天时间衰减公开账本幂等重算权重，并（可选）调用模型归纳未锁定条款。"""
        state = self.current()
        last_at = datetime.fromisoformat(state["created_at"])
        if last_at.tzinfo is None:
            last_at = last_at.replace(tzinfo=timezone.utc)
        hours_elapsed = (datetime.now(timezone.utc) - last_at).total_seconds() / 3600.0
        behavior = self.usage.recent_behavior_summary(days=30, public_only=True)
        signal_count = (
            len(behavior.get("evaluations") or [])
            + len(behavior["feedbacks"])
            + len(behavior["events"])
        )
        if not force and hours_elapsed < 24 and abs(signal_count - int(state.get("signal_count_30d", 0))) < 5:
            return state

        payload, computed_count = self._recompute_from_ledger(state, use_model=use_model)
        payload.pop("_depth_reasons", None)
        return self._commit_new_revision(
            payload,
            signal_count_30d=computed_count,
            source="manual_edit" if force else "sleep_consolidation",
        )

    def consolidate_from_sleep(
        self,
        *,
        sleep_day: str,
        reviewed_articles: list[dict[str, Any]],
        taste_updates: dict[str, Any] | None,
        searches_spawned: list[dict[str, Any]],
        source_signals: dict[str, list[str]],
    ) -> dict[str, Any]:
        """每日睡梦巩固引擎：校验防抖、融合 30 天公开账本、记录确定性 Diff 并生成未读更新。"""
        prev = self.current()
        protected = self._protected_concepts()
        sanitized_updates: dict[str, Any] | None = None
        if isinstance(taste_updates, dict):
            sanitized_updates = {
                "day": sleep_day,
                "prefer_concepts": [
                    norm
                    for raw in (taste_updates.get("prefer_concepts") or [])
                    if (norm := normalize_concept(str(raw)))
                ],
                "suppress_concepts": [
                    norm
                    for raw in (taste_updates.get("suppress_concepts") or [])
                    if (norm := normalize_concept(str(raw))) and not self._is_protected(norm, protected)
                ],
                "depth_adjustments": list(taste_updates.get("depth_adjustments") or []),
                "editorial_rules": list(taste_updates.get("editorial_rules") or []),
            }

        new_payload, signal_count = self._recompute_from_ledger(
            prev,
            sleep_updates=sanitized_updates,
            source_signals=source_signals,
            use_model=False,
        )
        depth_reasons = new_payload.pop("_depth_reasons", {})

        prev_cw = prev.get("concept_weights") or {}
        new_cw = new_payload.get("concept_weights") or {}
        concepts_added_prefer = [
            k
            for k, v in new_cw.items()
            if float(v.get("score", 0.0)) >= 0.18
            and float((prev_cw.get(k) or {}).get("score", 0.0)) < 0.18
        ]
        concepts_added_suppress = [
            k
            for k, v in new_cw.items()
            if float(v.get("score", 0.0)) <= -0.18
            and float((prev_cw.get(k) or {}).get("score", 0.0)) > -0.18
            and not self._is_protected(k, protected)
        ]

        old_topics_map = {t["name"].casefold(): t for t in (prev.get("topics") or [])}
        depth_changes: list[dict[str, Any]] = []
        for t in new_payload.get("topics") or []:
            old_t = old_topics_map.get(t["name"].casefold())
            if old_t is None:
                continue
            before = float(old_t.get("depth_floor", 2.5))
            after = float(t.get("depth_floor", 2.5))
            if abs(after - before) >= 0.05:
                depth_changes.append(
                    {
                        "topic": t["name"],
                        "before": before,
                        "after": after,
                        "reason": depth_reasons.get(t["name"].casefold()) or "近 30 日阅读深度与反馈校准",
                    }
                )

        old_rules = prev.get("editorial_rules") or []
        new_rules = new_payload.get("editorial_rules") or []
        old_rule_sigs = {(r.get("polarity"), r.get("text")) for r in old_rules}
        new_rule_sigs = {(r.get("polarity"), r.get("text")) for r in new_rules}
        rules_added = [
            {
                "id": r["id"],
                "polarity": r["polarity"],
                "text": r["text"],
                "evidence": r.get("evidence", ""),
            }
            for r in new_rules
            if (r.get("polarity"), r.get("text")) not in old_rule_sigs
        ]
        rules_removed = [
            {"id": r["id"], "text": r["text"]}
            for r in old_rules
            if (r.get("polarity"), r.get("text")) not in new_rule_sigs
        ]

        old_sig = prev.get("source_signals") or {}
        new_sig = new_payload.get("source_signals") or {}
        old_proven = set(old_sig.get("proven_hosts") or [])
        old_noisy = set(old_sig.get("noisy_hosts") or [])
        hosts_promoted = [h for h in (new_sig.get("proven_hosts") or []) if h not in old_proven]
        hosts_demoted = [h for h in (new_sig.get("noisy_hosts") or []) if h not in old_noisy]

        change_log = {
            "sleep_day": sleep_day,
            "from_revision": prev["revision"],
            "to_revision": None,
            "reviewed_articles": reviewed_articles,
            "concepts_added_prefer": concepts_added_prefer,
            "concepts_added_suppress": concepts_added_suppress,
            "depth_changes": depth_changes,
            "rules_added": rules_added,
            "rules_removed": rules_removed,
            "searches_spawned": [
                {"query": s["query"], "reason": s.get("reason", "")}
                for s in (searches_spawned or [])
            ],
            "hosts_promoted": hosts_promoted,
            "hosts_demoted": hosts_demoted,
        }
        new_payload["recent_deltas"] = [
            {
                "action": "sleep_consolidation",
                "target": sleep_day,
                "effect": f"睡梦巩固：复盘 {len(reviewed_articles)} 篇，+{len(concepts_added_prefer)} 偏好 / +{len(concepts_added_suppress)} 降噪",
                "at": _now(),
            },
            *new_payload.get("recent_deltas", []),
        ][:10]
        return self._commit_new_revision(
            new_payload,
            signal_count_30d=signal_count,
            source="sleep_consolidation",
            change_log=change_log,
            acknowledged_at=None,
            expected_revision=prev["revision"],
        )

    def sync_static_profile(self) -> dict[str, Any]:
        """当人物画像领域或 domain_branches 增删时，增量同步静态主题与追踪锚点（不覆盖已有权重）。"""
        state = self.current()
        base = self._base_payload_from_state(state)
        prof = (self.profiles.current() or {}).get("profile") or {}
        domains = [str(d).strip() for d in (prof.get("domains") or []) if str(d).strip()]
        base_floor = self._depth_floor_from_profile(str(prof.get("depth") or "practical"))

        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            branches = (
                [dict(r) for r in db.execute("SELECT domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC").fetchall()]
                if "domain_branches" in tables
                else []
            )

        domain_set = {d.casefold() for d in domains}
        branch_map = {str(b["name"]).strip().casefold(): b for b in branches if str(b["name"]).strip()}

        topics: list[dict[str, Any]] = []
        seen: set[str] = set()
        for t in base["topics"]:
            key = t["name"].casefold()
            if key in branch_map:
                t["locked"] = bool(branch_map[key]["locked"])
                t["parent_domain"] = branch_map[key]["domain"]
            elif t.get("locked") and key not in domain_set and key not in branch_map:
                t["locked"] = False
            # 移除已删除的空分支占位（仅当无历史交互、无手动锁定且不在当前静态列表中时）
            if (
                key not in domain_set
                and key not in branch_map
                and not t.get("pinned")
                and not t.get("manual_depth")
                and int(t.get("known_count", 0)) == 0
                and abs(float(t.get("affinity", 0.65)) - 0.65) < 0.01
            ):
                continue
            topics.append(t)
            seen.add(key)

        for dom in domains[:12]:
            if dom.casefold() not in seen:
                seen.add(dom.casefold())
                topics.append(
                    {
                        "name": dom,
                        "parent_domain": dom,
                        "affinity": 0.72,
                        "depth_floor": base_floor,
                        "depth_label": self.depth_label(base_floor),
                        "trend": "flat",
                        "known_count": 0,
                        "neg_streak": 0,
                    }
                )
        for b in branches:
            bname = str(b["name"] or "").strip()
            if bname and bname.casefold() not in seen:
                seen.add(bname.casefold())
                topics.append(
                    {
                        "name": bname,
                        "parent_domain": str(b["domain"] or ""),
                        "affinity": 0.72 if b["locked"] else 0.65,
                        "depth_floor": base_floor,
                        "depth_label": self.depth_label(base_floor),
                        "trend": "flat",
                        "known_count": 0,
                        "neg_streak": 0,
                        "locked": bool(b["locked"]),
                    }
                )

        topics.sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)
        base["topics"] = topics[:20]
        base["active_anchors"] = self._collect_active_anchors(prof)
        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit",
        )

    sync_profile_and_branches = sync_static_profile

    def update_preferences(
        self,
        *,
        revision: int,
        topic_updates: list[dict[str, Any]] | None = None,
        exploration_quota: float | None = None,
        add_concepts: list[dict[str, Any]] | None = None,
        flip_concept: str | None = None,
        forget_signal_type: str | None = None,
        undo_sleep_item: dict[str, Any] | None = None,
        patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """白盒偏好控制：深度底线、置顶/隐藏主题、探索槽配额、手动增翻概念、遗忘形态与撤销睡梦条款。"""
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再操作", 409)
        if patch:
            if exploration_quota is None and "exploration_quota" in patch:
                exploration_quota = patch["exploration_quota"]
            if topic_updates is None and "topic_updates" in patch:
                topic_updates = patch["topic_updates"]
            if add_concepts is None:
                if isinstance(patch.get("add_concepts"), list):
                    add_concepts = patch["add_concepts"]
                elif isinstance(patch.get("add_concept"), dict):
                    add_concepts = [patch["add_concept"]]
            if flip_concept is None and "flip_concept" in patch:
                flip_concept = patch["flip_concept"]
            if forget_signal_type is None and "forget_signal_type" in patch:
                forget_signal_type = patch["forget_signal_type"]
            if undo_sleep_item is None and "undo_sleep_item" in patch:
                undo_sleep_item = patch["undo_sleep_item"]

        base = self._base_payload_from_state(state)
        ts_now = _now()
        effects: list[str] = []

        if exploration_quota is not None:
            try:
                q_val = round(float(exploration_quota), 2)
            except (TypeError, ValueError) as exc:
                raise WorkspaceError("探索槽配额无效", 422) from exc
            if q_val not in (0.0, 0.1, 0.2, 0.3):
                raise WorkspaceError("探索槽配额须为 0.0 / 0.1 / 0.2 / 0.3", 422)
            base["exploration_quota"] = q_val
            effects.append(f"探索槽配额调为 {int(round(q_val * 100))}%")

        if topic_updates is not None:
            if not isinstance(topic_updates, list):
                raise WorkspaceError("topic_updates 须为列表", 422)
            for tu in topic_updates:
                if not isinstance(tu, dict) or not str(tu.get("name") or "").strip():
                    raise WorkspaceError("主题更新项缺少有效 name", 422)
                tname = str(tu["name"]).strip()[:80]
                matched = next((t for t in base["topics"] if t["name"].casefold() == tname.casefold()), None)
                if matched is None:
                    matched = {
                        "name": tname,
                        "parent_domain": tname,
                        "affinity": 0.65,
                        "depth_floor": 2.5,
                        "depth_label": self.depth_label(2.5),
                        "trend": "flat",
                        "known_count": 0,
                        "neg_streak": 0,
                    }
                    base["topics"].append(matched)
                ov = dict(base["manual_overrides"]["topics"].get(matched["name"]) or {})
                if "depth_floor" in tu and tu["depth_floor"] is not None:
                    try:
                        df = round(float(tu["depth_floor"]), 1)
                    except (TypeError, ValueError) as exc:
                        raise WorkspaceError("深度底线须为 1–4 数值", 422) from exc
                    if not 1.0 <= df <= 4.0:
                        raise WorkspaceError("深度底线须在 1.0 至 4.0 之间", 422)
                    matched["depth_floor"] = df
                    matched["depth_label"] = self.depth_label(df)
                    matched["manual_depth"] = True
                    ov["depth_floor"] = df
                if "hidden" in tu:
                    matched["hidden"] = bool(tu["hidden"])
                    ov["hidden"] = bool(tu["hidden"])
                if "pinned" in tu:
                    matched["pinned"] = bool(tu["pinned"])
                    ov["pinned"] = bool(tu["pinned"])
                base["manual_overrides"]["topics"][matched["name"]] = ov
            base["topics"].sort(key=lambda item: (bool(item.get("pinned")), float(item.get("affinity", 0))), reverse=True)
            effects.append("已更新主题偏好设置")

        if add_concepts is not None:
            items = add_concepts if isinstance(add_concepts, list) else [add_concepts]
            for item in items:
                if not isinstance(item, dict):
                    raise WorkspaceError("概念配置项无效", 422)
                raw_term = str(item.get("term") or "").strip()
                polarity = str(item.get("polarity") or "prefer")
                if polarity not in ("prefer", "suppress"):
                    raise WorkspaceError("概念极性须为 prefer 或 suppress", 422)
                norm = normalize_concept(raw_term) or (raw_term.lower() if 2 <= len(raw_term) <= 40 else "")
                if not norm:
                    raise WorkspaceError("概念词长度须为 2–40 字符", 422)
                entry = dict(base["concept_weights"].get(norm) or {"pos": 0.0, "neg": 0.0})
                if polarity == "prefer":
                    entry["pos"] = max(float(entry.get("pos", 0.0)), 1.5)
                    entry["neg"] = 0.0
                else:
                    entry["pos"] = 0.0
                    entry["neg"] = max(float(entry.get("neg", 0.0)), 1.5)
                entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
                entry["manual"] = True
                entry["updated_at"] = ts_now
                base["concept_weights"][norm] = entry
                base["manual_overrides"]["concepts"][norm] = {
                    "polarity": polarity,
                    "pos": entry["pos"],
                    "neg": entry["neg"],
                    "updated_at": ts_now,
                }
                base["manual_overrides"]["forgotten_concepts"].pop(norm, None)
                effects.append(f"手动标记{'偏好' if polarity == 'prefer' else '降噪'}概念「{norm}」")

        if flip_concept:
            raw_key = flip_concept.strip().lower()
            norm_key = normalize_concept(flip_concept) or raw_key
            target_key = next(
                (k for k in base["concept_weights"] if k.lower() == raw_key or normalize_concept(k) == norm_key),
                None,
            )
            if target_key is None:
                raise WorkspaceError("待翻转极性的概念不存在", 404)
            entry = dict(base["concept_weights"][target_key])
            old_score = float(entry.get("score", 0.0))
            if old_score >= 0:
                entry["neg"] = max(float(entry.get("pos", 0.0)), 1.5)
                entry["pos"] = 0.0
                new_pol = "suppress"
            else:
                entry["pos"] = max(float(entry.get("neg", 0.0)), 1.5)
                entry["neg"] = 0.0
                new_pol = "prefer"
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            entry["manual"] = True
            entry["updated_at"] = ts_now
            base["concept_weights"][target_key] = entry
            base["manual_overrides"]["concepts"][target_key] = {
                "polarity": new_pol,
                "pos": entry["pos"],
                "neg": entry["neg"],
                "updated_at": ts_now,
            }
            effects.append(f"翻转概念「{target_key}」为{'偏好' if new_pol == 'prefer' else '降噪'}")

        if forget_signal_type:
            st = forget_signal_type.strip()
            base["signal_type_weights"].pop(st, None)
            base["manual_overrides"]["forgotten_signal_types"][st] = ts_now
            effects.append(f"已遗忘信息形态「{st}」权重")

        if undo_sleep_item:
            kind = str(undo_sleep_item.get("kind") or "")
            val = str(undo_sleep_item.get("value") or "").strip()
            if kind not in ("concept", "rule", "depth") or not val:
                raise WorkspaceError("撤销项格式无效", 422)
            if kind == "concept":
                norm = normalize_concept(val) or val.lower()
                base["sleep_learning"]["concepts"] = {
                    term: entry for term, entry in (base["sleep_learning"].get("concepts") or {}).items()
                    if term != norm
                }
                base["concept_weights"] = {
                    k: v
                    for k, v in base["concept_weights"].items()
                    if k.lower() != val.lower() and normalize_concept(k) != norm
                }
                base["manual_overrides"]["concepts"].pop(norm, None)
                base["manual_overrides"]["forgotten_concepts"][norm] = ts_now
                effects.append(f"已撤销睡梦概念「{val}」")
            elif kind == "rule":
                base["editorial_rules"] = [
                    r for r in base["editorial_rules"] if r.get("id") != val and r.get("text") != val
                ]
                effects.append("已撤销睡梦筛选条款")
            else:  # depth
                base["sleep_learning"]["depth"] = {
                    key: entry for key, entry in (base["sleep_learning"].get("depth") or {}).items()
                    if key != val.casefold()
                }
                matched = next((t for t in base["topics"] if t["name"].casefold() == val.casefold()), None)
                if matched is not None:
                    prev_floor = None
                    logs = self.sleep_logs(limit=1)
                    if logs:
                        for dc in logs[0].get("change_log", {}).get("depth_changes") or []:
                            if str(dc.get("topic") or "").casefold() == val.casefold():
                                prev_floor = float(dc.get("before"))
                                break
                    if prev_floor is not None:
                        matched["depth_floor"] = prev_floor
                        matched["depth_label"] = self.depth_label(prev_floor)
                        ov = dict(base["manual_overrides"]["topics"].get(matched["name"]) or {})
                        ov["depth_floor"] = prev_floor
                        base["manual_overrides"]["topics"][matched["name"]] = ov
                    effects.append(f"已恢复主题「{matched['name']}」深度底线")

        if effects:
            base["recent_deltas"] = [
                {"action": "manual_edit", "target": "白盒调节", "effect": "；".join(effects)[:120], "at": ts_now},
                *base["recent_deltas"],
            ][:10]

        return self._commit_new_revision(
            base,
            signal_count_30d=int(state.get("signal_count_30d", 0)),
            source="manual_edit",
        )

    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 50))
        with self.workspace.connection() as db:
            rows = db.execute(
                """SELECT revision, payload_json, signal_count_30d, is_active, source, change_log_json, acknowledged_at, created_at
                   FROM taste_models ORDER BY revision DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            payload = _json_obj(r["payload_json"])
            log = _json_obj(r["change_log_json"])
            deltas = payload.get("recent_deltas") or []
            summary = ""
            if r["source"] == "sleep_consolidation":
                summary = f"睡梦巩固（{log.get('sleep_day', '')}）"
            elif r["source"] == "rollback":
                summary = f"回滚至 v{log.get('rolled_back_to', '?')}"
            elif r["source"] == "bootstrap":
                summary = "初始画像建立"
            elif deltas:
                summary = str(deltas[0].get("effect") or deltas[0].get("action") or "")[:120]
            out.append(
                {
                    "revision": r["revision"],
                    "source": r["source"],
                    "is_active": bool(r["is_active"]),
                    "signal_count_30d": r["signal_count_30d"],
                    "created_at": r["created_at"],
                    "acknowledged_at": r["acknowledged_at"],
                    "change_log": log,
                    "summary": summary,
                }
            )
        return out

    def rollback(self, *, target_revision: int, revision: int | None = None) -> dict[str, Any]:
        """基于目标历史版本生成新 revision（保留完整审计轨迹不删历史行）。"""
        state = self.current()
        if revision is not None and revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再回滚", 409)
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM taste_models WHERE revision=?",
                (target_revision,),
            ).fetchone()
            if row is None:
                raise WorkspaceError("目标历史版本不存在", 404)
            target_payload = json.loads(row["payload_json"])
            db.execute(
                "UPDATE taste_models SET acknowledged_at=? WHERE source='sleep_consolidation' AND acknowledged_at IS NULL AND revision>?",
                (_now(), target_revision),
            )
        target_payload.setdefault("concept_weights", {})
        target_payload.setdefault("signal_type_weights", {})
        target_payload.setdefault("source_signals", {"proven_hosts": [], "noisy_hosts": []})
        target_payload.setdefault("manual_overrides", {"topics": {}, "concepts": {}, "forgotten_concepts": {}, "forgotten_signal_types": {}})
        ts_now = _now()
        target_payload["recent_deltas"] = [
            {
                "action": "rollback",
                "target": f"rev.{target_revision}",
                "effect": f"已回滚至版本 v{target_revision}",
                "at": ts_now,
            },
            *(target_payload.get("recent_deltas") or []),
        ][:10]
        change_log = {
            "rolled_back_to": target_revision,
            "from_revision": state["revision"],
        }
        return self._commit_new_revision(
            target_payload,
            signal_count_30d=int(row["signal_count_30d"]),
            source="rollback",
            change_log=change_log,
        )

    def public_prompt_context(self) -> dict[str, Any]:
        """返回严格脱敏的公开上下文（不含 private_constraints 与 local_only）。"""
        state = self.current()
        concepts = list((state.get("concept_weights") or {}).items())
        preferred_concepts = [
            k
            for k, v in sorted(concepts, key=lambda kv: float(kv[1].get("score", 0.0)), reverse=True)
            if float(v.get("score", 0.0)) >= 0.18
        ][:12]
        suppressed_concepts = [
            k
            for k, v in sorted(concepts, key=lambda kv: float(kv[1].get("score", 0.0)))
            if float(v.get("score", 0.0)) <= -0.18
        ][:10]
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            branch_rows = (
                db.execute(
                    "SELECT id, domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC LIMIT 15"
                ).fetchall()
                if "domain_branches" in tables
                else []
            )
        branches = [
            {
                "id": r["id"],
                "domain": r["domain"],
                "name": r["name"],
                "locked": bool(r["locked"]),
            }
            for r in branch_rows
        ]
        visible_topics = [t for t in (state.get("topics") or []) if not t.get("hidden") and not t.get("local_only")]
        return {
            "revision": state["revision"],
            "topics": [
                {"name": t["name"], "affinity": t["affinity"], "depth_floor": t["depth_floor"]}
                for t in visible_topics[:10]
            ],
            "branches": branches,
            "preferred_concepts": preferred_concepts,
            "suppressed_concepts": suppressed_concepts,
            "prefer_rules": [
                r["text"] for r in (state.get("editorial_rules") or []) if r.get("polarity") == "prefer"
            ][:6],
            "suppress_rules": [
                r["text"] for r in (state.get("editorial_rules") or []) if r.get("polarity") == "suppress"
            ][:6],
            "active_anchors": self._collect_active_anchors((self.profiles.current() or {}).get("profile") or {}),
            "source_signals": state.get("source_signals") or {"proven_hosts": [], "noisy_hosts": []},
        }

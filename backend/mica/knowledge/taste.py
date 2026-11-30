"""个人动态认知画像（Living Taste Model）：白盒可编辑偏好、深度底线演化与行为回响。"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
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
                    created_at TEXT NOT NULL
                )"""
            )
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
                "affinity": 0.72,
                "depth_floor": base_floor,
                "depth_label": self.depth_label(base_floor),
                "trend": "flat",
                "known_count": 0,
            }
            for dom in domains[:12]
        ]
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
            "topics": topics,
            "concept_weights": {},
            "signal_type_weights": {},
            "editorial_rules": rules,
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": [],
        }

    def _collect_active_anchors(self, prof: dict[str, Any]) -> list[str]:
        anchors: list[str] = []
        task_title = str(prof.get("task_title") or "").strip()
        if task_title:
            anchors.append(f"课题：{task_title[:120]}")
        for q in self.questions.list_questions().get("questions", []):
            if q.get("demand_state") in ("active", "open"):
                anchors.append(f"探针：{q.get('public_query') or q.get('keyword') or q.get('text')[:80]}")
            if len(anchors) >= 6:
                break
        return anchors

    def current(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM taste_models WHERE is_active=1 ORDER BY revision DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            payload = json.loads(row["payload_json"])
            payload.setdefault("concept_weights", {})
            payload.setdefault("signal_type_weights", {})
            return {
                "revision": row["revision"],
                "signal_count_30d": row["signal_count_30d"],
                "created_at": row["created_at"],
                **payload,
            }
        payload = self._bootstrap_payload()
        return self._commit_new_revision(payload, signal_count_30d=0)

    def _commit_new_revision(self, payload: dict[str, Any], *, signal_count_30d: int) -> dict[str, Any]:
        ts = _now()
        payload = {**payload, "computed_at": ts, "signal_count_30d": signal_count_30d}
        with self.workspace.connection(write=True) as db:
            db.execute("UPDATE taste_models SET is_active=0 WHERE is_active=1")
            cur = db.execute(
                "INSERT INTO taste_models(payload_json, signal_count_30d, is_active, created_at) VALUES (?,?,1,?)",
                (_json(payload), signal_count_30d, ts),
            )
            rev = cur.lastrowid
        return {"revision": rev, "created_at": ts, **payload}

    def apply_signal_feedback(
        self,
        *,
        domain: str,
        topic: str,
        title: str,
        verdict: str,
        weight: float = 0.0,
        summary: str = "",
        signal_type: str = "",
        concepts: list[str] | None = None,
    ) -> dict[str, Any]:
        """根据轻反馈或采纳动作立即更新细粒度概念偏好、信息形态偏好、深度底线与主题热度。"""
        state = self.current()
        topics: list[dict[str, Any]] = [dict(t) for t in state.get("topics") or []]
        target_name = (topic or domain or "未分类").strip()[:80]
        matched = next(
            (t for t in topics if t["name"].casefold() == target_name.casefold()),
            None,
        )
        if matched is None and domain:
            matched = next(
                (t for t in topics if t["name"].casefold() == domain.strip().casefold()),
                None,
            )
        if matched is None:
            prof = (self.profiles.current() or {}).get("profile") or {}
            matched = {
                "name": target_name,
                "affinity": 0.65,
                "depth_floor": self._depth_floor_from_profile(str(prof.get("depth") or "practical")),
                "depth_label": "",
                "trend": "flat",
                "known_count": 0,
            }
            topics.append(matched)

        # 提取细粒度技术概念（标题优先，辅以摘要）
        terms = list(concepts) if concepts else extract_concepts(f"{title} {summary[:160]}", limit=6)
        concept_weights: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in (state.get("concept_weights") or {}).items()
        }
        type_weights: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in (state.get("signal_type_weights") or {}).items()
        }
        ts_now = _now()

        def _bump_concept(term: str, pos_delta: float, neg_delta: float) -> None:
            entry = dict(concept_weights.get(term) or {"pos": 0.0, "neg": 0.0, "score": 0.0})
            entry["pos"] = round(float(entry.get("pos", 0.0)) + pos_delta, 3)
            entry["neg"] = round(float(entry.get("neg", 0.0)) + neg_delta, 3)
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            entry["updated_at"] = ts_now
            concept_weights[term] = entry

        def _bump_type(st: str, pos_delta: float, neg_delta: float) -> None:
            if not st:
                return
            entry = dict(type_weights.get(st) or {"pos": 0.0, "neg": 0.0, "score": 0.0})
            entry["pos"] = round(float(entry.get("pos", 0.0)) + pos_delta, 3)
            entry["neg"] = round(float(entry.get("neg", 0.0)) + neg_delta, 3)
            entry["score"] = _bayesian_score(entry["pos"], entry["neg"])
            type_weights[st] = entry

        old_floor = float(matched.get("depth_floor", 2.5))
        old_aff = float(matched.get("affinity", 0.65))
        terms_preview = "、".join(terms[:3]) or matched["name"]

        if verdict == "known":
            # 点「已知」：该概念依然是你关注核心(+0.3)，只提高该领域深度门槛，绝不降热度
            new_aff = old_aff
            new_floor = min(4.0, round(old_floor + 0.4, 1))
            matched["known_count"] = int(matched.get("known_count", 0)) + 1
            matched["trend"] = "flat"
            for term in terms:
                _bump_concept(term, 0.3, 0.0)
            effect = f"未降热度，已强化「{terms_preview}」兴趣并将深度底线抬至 {self.depth_label(new_floor)}"
        elif verdict == "too_shallow":
            new_aff = max(0.2, round(old_aff - 0.02, 2))
            new_floor = min(4.0, round(old_floor + 0.5, 1))
            matched["trend"] = "flat"
            _bump_type(signal_type, 0.0, 0.6)
            effect = f"已拉高「{matched['name']}」深度底线至 {self.depth_label(new_floor)} 并抑制浅层摘要"
        elif verdict == "irrelevant":
            # 降噪精确锚定到具体概念与形态，避免单篇误杀整个大领域
            new_aff = max(0.15, round(old_aff - 0.06, 2))
            new_floor = old_floor
            matched["trend"] = "down"
            for term in terms:
                _bump_concept(term, 0.0, 1.3)
            _bump_type(signal_type, 0.0, 0.8)
            effect = f"已对「{terms_preview}」降噪，未误伤「{matched['name']}」其他方向"
        elif verdict == "cited_in_output":
            new_aff = min(1.0, round(old_aff + 0.06, 2))
            new_floor = old_floor
            matched["trend"] = "up"
            for term in terms:
                _bump_concept(term, 2.0, 0.0)
            _bump_type(signal_type, 1.2, 0.0)
            effect = f"已强力记录引用概念「{terms_preview}」（后续优先追踪同类高价值证据）"
        elif verdict == "kept_to_vault":
            new_aff = min(1.0, round(old_aff + 0.04, 2))
            new_floor = old_floor
            matched["trend"] = "up"
            for term in terms:
                _bump_concept(term, 1.2, 0.0)
            _bump_type(signal_type, 0.8, 0.0)
            effect = f"已沉淀智库并强化概念「{terms_preview}」"
        else:
            step = 0.03 * max(float(weight or 0.5), 0.4)
            new_aff = min(1.0, round(old_aff + step, 2))
            new_floor = old_floor
            matched["trend"] = "up"
            for term in terms:
                _bump_concept(term, 0.7, 0.0)
            _bump_type(signal_type, 0.5, 0.0)
            effect = f"已提升概念「{terms_preview}」权重"

        # 保留前 80 个最具区分度的概念权重
        if len(concept_weights) > 80:
            trimmed = sorted(
                concept_weights.items(),
                key=lambda kv: (abs(float(kv[1].get("score", 0.0))), str(kv[1].get("updated_at", ""))),
                reverse=True,
            )[:80]
            concept_weights = dict(trimmed)

        matched["affinity"] = new_aff
        matched["depth_floor"] = new_floor
        matched["depth_label"] = self.depth_label(new_floor)
        topics.sort(key=lambda item: float(item.get("affinity", 0)), reverse=True)

        deltas = [
            {
                "action": verdict,
                "target": title[:80],
                "effect": effect,
                "at": ts_now,
            },
            *(state.get("recent_deltas") or []),
        ][:10]
        prof = (self.profiles.current() or {}).get("profile") or {}
        payload = {
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": topics[:20],
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "editorial_rules": state.get("editorial_rules") or [],
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": deltas,
        }
        updated = self._commit_new_revision(
            payload,
            signal_count_30d=int(state.get("signal_count_30d", 0)) + 1,
        )
        return {**updated, "last_effect": effect}

    def forget_concept(self, *, revision: int, concept: str) -> dict[str, Any]:
        """白盒移除/遗忘已学到的细粒度概念权重，防止误学锁定。"""
        state = self.current()
        if revision != state["revision"]:
            raise WorkspaceError("认知画像已更新，请刷新后再操作", 409)
        key = concept.strip().lower()
        concept_weights = {
            k: v for k, v in (state.get("concept_weights") or {}).items()
            if k.lower() != key
        }
        payload = {
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": state.get("topics") or [],
            "concept_weights": concept_weights,
            "signal_type_weights": state.get("signal_type_weights") or {},
            "editorial_rules": state.get("editorial_rules") or [],
            "active_anchors": state.get("active_anchors") or [],
            "recent_deltas": [
                {
                    "action": "forget_concept",
                    "target": concept[:80],
                    "effect": f"已移除概念权重「{concept}」",
                    "at": _now(),
                },
                *(state.get("recent_deltas") or []),
            ][:10],
        }
        return self._commit_new_revision(
            payload, signal_count_30d=int(state.get("signal_count_30d", 0))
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
        payload = {
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": state.get("topics") or [],
            "concept_weights": state.get("concept_weights") or {},
            "signal_type_weights": state.get("signal_type_weights") or {},
            "editorial_rules": normalized,
            "active_anchors": state.get("active_anchors") or [],
            "recent_deltas": state.get("recent_deltas") or [],
        }
        return self._commit_new_revision(payload, signal_count_30d=int(state.get("signal_count_30d", 0)))

    def evolve_if_due(self, *, force: bool = False) -> dict[str, Any]:
        """基于近 30 天时间衰减行为账本重算主题热度，并（可选）调用模型归纳未锁定条款。"""
        state = self.current()
        last_at = datetime.fromisoformat(state["created_at"])
        hours_elapsed = (datetime.now(timezone.utc) - last_at).total_seconds() / 3600.0
        behavior = self.usage.recent_behavior_summary(days=30)
        signal_count = len(behavior["events"]) + len(behavior["feedbacks"])
        if not force and hours_elapsed < 24 and abs(signal_count - int(state.get("signal_count_30d", 0))) < 5:
            return state

        days_old = max(0.0, hours_elapsed / 24.0)
        decay_factor = math.exp(-DECAY_LAMBDA * days_old)
        topics = [dict(t) for t in state.get("topics") or []]
        for t in topics:
            decayed = float(t.get("affinity", 0.65)) * decay_factor
            t["affinity"] = max(0.1, min(1.0, round(decayed, 2)))
            t["depth_label"] = self.depth_label(float(t.get("depth_floor", 2.5)))

        concept_weights: dict[str, dict[str, Any]] = {}
        for term, item in (state.get("concept_weights") or {}).items():
            pos = round(float(item.get("pos", 0.0)) * decay_factor, 3)
            neg = round(float(item.get("neg", 0.0)) * decay_factor, 3)
            if pos + neg < 0.15:
                continue
            concept_weights[term] = {
                "pos": pos,
                "neg": neg,
                "score": _bayesian_score(pos, neg),
                "updated_at": item.get("updated_at") or _now(),
            }

        type_weights: dict[str, dict[str, Any]] = {}
        for st, item in (state.get("signal_type_weights") or {}).items():
            pos = round(float(item.get("pos", 0.0)) * decay_factor, 3)
            neg = round(float(item.get("neg", 0.0)) * decay_factor, 3)
            if pos + neg < 0.15:
                continue
            type_weights[st] = {
                "pos": pos,
                "neg": neg,
                "score": _bayesian_score(pos, neg),
            }

        locked_rules = [r for r in state.get("editorial_rules") or [] if r.get("locked")]
        unlocked_rules = [r for r in state.get("editorial_rules") or [] if not r.get("locked")]

        # 仅向模型发送脱敏的公开主题权重与反馈 verdict 计数（P01 守恒）
        pool = self.models.get_model_pool()
        enabled = {m["uid"]: m for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")}
        model_uid = pool.get("active_model_uid") if pool.get("active_model_uid") in enabled else next(iter(enabled), "")
        if model_uid and (behavior["feedbacks"] or behavior["misses"]):
            try:
                digest_input = {
                    "topics": [{"name": t["name"], "affinity": t["affinity"], "depth": t["depth_label"]} for t in topics[:10]],
                    "feedback_verdicts": [
                        {"verdict": f["verdict"], "reason": f["reason"][:120]}
                        for f in behavior["feedbacks"][:20]
                    ],
                    "top_misses": [m["query"][:100] for m in behavior["misses"][:5]],
                    "locked_rules": [r["text"] for r in locked_rules],
                }
                reply = self.models.invoke_pool_model(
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
                    fresh: list[dict[str, Any]] = []
                    for row in parsed:
                        if not isinstance(row, dict):
                            continue
                        pol = row.get("polarity")
                        txt = str(row.get("text") or "").strip()[:240]
                        if pol in ("prefer", "suppress") and txt:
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

        prof = (self.profiles.current() or {}).get("profile") or {}
        payload = {
            "exploration_quota": state.get("exploration_quota", 0.1),
            "topics": topics,
            "concept_weights": concept_weights,
            "signal_type_weights": type_weights,
            "editorial_rules": [*locked_rules, *unlocked_rules][:20],
            "active_anchors": self._collect_active_anchors(prof),
            "recent_deltas": state.get("recent_deltas") or [],
        }
        return self._commit_new_revision(payload, signal_count_30d=signal_count)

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
            branch_rows = db.execute(
                "SELECT id, domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC LIMIT 15"
            ).fetchall()
        branches = [
            {
                "id": r["id"],
                "domain": r["domain"],
                "name": r["name"],
                "locked": bool(r["locked"]),
            }
            for r in branch_rows
        ]
        return {
            "revision": state["revision"],
            "topics": [
                {"name": t["name"], "affinity": t["affinity"], "depth_floor": t["depth_floor"]}
                for t in (state.get("topics") or [])[:10]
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
            "active_anchors": (state.get("active_anchors") or [])[:6],
        }

"""六批固定公开样本的离线 L1 回放。"""
import json
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mica.knowledge.domain_policy import policy_for
from mica.knowledge.intelligence import evaluate_l1_noise
from tests.test_v5_1_taste_sleep_loop import _make_env, _make_test_client, _seed_candidate

DOMAINS = ["网络与互连", "AI 工程学"]
TERMS = [
    ["data center networks", "datacenter network", "congestion control", "RDMA", "programmable switches",
     "switch pipeline", "switch buffer", "packet scheduling", "fabric", "lossless ethernet", "Scale-Up", "数据中心交换"],
    ["software engineering agents", "software engineering", "coding agents", "agent harness", "SWE-bench",
     "repository-level", "test generation", "agent evaluation", "代码智能体"],
]
L1_POLICY = {
    "exclude_keywords": ["游戏显卡", "娱乐八卦", "股价涨跌", "促销活动"],
    "high_keywords": ["SerDes", "224G", "448G", "CPO", "LPO", "Tomahawk", "UALink", "UEC", "RoCE", "NVLink"],
    "policy": {"positive_gate_mode": "broad_sources", "broad_source_patterns": []},
}
DATA = json.loads((Path(__file__).parent / "fixtures" / "l1_fixed_panel.json").read_text(encoding="utf-8"))
_SOURCE_LOC = {
    "USENIX NSDI 24": "https://www.usenix.org/conference/nsdi24/technical-sessions",
    "USENIX NSDI 25": "https://www.usenix.org/conference/nsdi25/technical-sessions",
    "USENIX NSDI 26": "https://www.usenix.org/conference/nsdi26/technical-sessions",
    "arXiv": "https://arxiv.org/rss/cs.SE",
}


def _setup_profile(env) -> None:
    directions = [
        {"id": ident, "name": name, "domain": domain, "terms": terms, "avoid_terms": [],
         "depth": "inherit", "evidence": "any", "examples": []}
        for ident, name, domain, terms in zip(("dc-switch", "harness"), ("数据中心交换实现", "AI 研发智能体评测"), DOMAINS, TERMS)
    ]
    version = env.profiles.save(profile=dict(
        description="公开论文固定样本验证", occupation="研发工程师",
        task_title="数据中心交换与软件工程智能体技术跟踪", goal="可复核的交换技术实现和 AI 研发实践",
        task_question="哪些新材料有可复核的机制和实证？", domains=DOMAINS, languages=["zh", "en"],
        depth="expert", discovery_directions=directions), revision_id=None)
    version = env.profiles.review(revision_id=version["draft"]["revision_id"])
    env.profiles.activate(revision_id=version["draft"]["revision_id"])


def _seed(env, sources: dict, axis: int, row: dict, *, prior: bool, now: datetime) -> str:
    key = (axis, row["source"])
    if key not in sources:
        sources[key] = env.sources.add(
            title=row["source"], domain=DOMAINS[axis], url=_SOURCE_LOC[row["source"]], adapter="rss")["id"]
    # 卡片字段全部由固定规则生成，不来自任何模型或相关性标签
    words = row["title"] + " " + row["excerpt"]
    concepts = [k for k in TERMS[axis] if k.casefold() in words.casefold()][:5]
    has_eval = bool(re.search(r"benchmark|evaluat|experiment|deploy", row["excerpt"], re.I))
    metrics = re.findall(r"\b\d+(?:\.\d+)?(?:%|×|x| Gbps| Tbps| tasks| repositories)(?![A-Za-z])", row["excerpt"], re.I)
    seen_at = (now - timedelta(days=35)).isoformat() if prior else now.isoformat()
    return _seed_candidate(env, source_id=sources[key], title=row["title"], url=row["url"],
                           excerpt=row["excerpt"][:1500], domain=DOMAINS[axis], concepts=concepts,
                           depth=3, signal_type="benchmark" if has_eval else "deep_dive",
                           novelty=3.5, relevance=4.0, metrics=metrics[:3], evidence_level="primary",
                           seen_at=seen_at)


def l1_feedback_results(panel: int) -> tuple[set[str], int, int]:
    """返回反馈臂的对口放行 URL、误入数和留出对口总数。"""
    with tempfile.TemporaryDirectory(prefix="mica-l1-panel-") as tmp:
        env = _make_env(Path(tmp))
        _setup_profile(env)
        now = datetime.now(timezone.utc)
        sources: dict = {}
        with _make_test_client(env) as client:
            for axis, rows in enumerate(row[: panel * 2] for row in DATA["train"]):
                for train_row in rows:
                    cid = _seed(env, sources, axis, train_row, prior=True, now=now)
                    client.post(f"/api/v1/reader/candidate/{cid}/evaluate",
                                json={"verdict": train_row["vote"], "reason": "Assigned QA feedback for one fixed persona"}
                                ).raise_for_status()
        retained: set[str] = set()
        false_pos = total = 0
        for row in DATA["batches"][0][panel - 1]:
            adapter = "academic_arxiv" if row["source"] == "arXiv" else "web"
            why, _fit = evaluate_l1_noise({**row, "domain": DOMAINS[0], "adapter": adapter},
                                          policy_for({"value": L1_POLICY}, DOMAINS[0]),
                                          discovery_profile=env.profiles.current()["profile"],
                                          taste_context=env.taste.screening_context())
            total += bool(row["relevant"])
            if row["relevant"] and not why:
                retained.add(row["url"])
            if not row["relevant"] and not why:
                false_pos += 1
        return retained, false_pos, total

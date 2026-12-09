"""红蓝对抗守卫（scripts/mica_redblue_regression_suite.py 独有断言平移）：
同形异义词睡梦门拦截、跨领域弱匹配正例、双批固定面板方向门、洗牌批次不变性、生产零硬编码审计。
计时类压测（ReDoS/500 篇吞吐）不进门禁：阈值随机器负载飘。"""
from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from mica.knowledge.discovery_preferences import assess_candidate, sleep_evidence_admission
from mica.knowledge.source_excerpt import source_ranking_quotes
from tests._l1_fixed_panel import DATA, DOMAINS, TERMS

_BACKEND = Path(__file__).resolve().parents[1]


def _prof(domain: str, terms: list[str]) -> dict:
    return {"discovery_directions": [{
        "id": "d1", "domain": domain, "name": domain, "terms": terms,
        "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
    }]}


_SW = _prof("网络与互连", ["data center networks", "programmable switches", "switch pipeline",
                           "switch buffer", "packet scheduling", "fabric", "congestion control"])

# 词面命中交换方向，但睡梦证据门必须拦下的同形异义词（pytest 此前无覆盖）
_HOMONYMS = [
    ("Nintendo Switch 游戏机", "Nintendo Switch 2 Frame Rate Analysis",
     "We benchmark Nintendo Switch GPU performance and memory buffer usage, achieving 2x higher FPS than Switch 1."),
    ("基因表达开关", "A Bistable Genetic Switch Controlling Cell Fate",
     "We design a synthetic genetic switch in E. coli that reduces expression noise by 40% compared to natural promoters."),
    ("石油管道", "Corrosion Monitoring in Offshore Oil Pipelines",
     "Acoustic sensors detect pipeline wall thinning with 95% accuracy compared to ultrasonic baselines."),
    ("纺织面料", "Moisture-Wicking Woven Fabric for Athletic Wear",
     "New polyester fabric reduces drying time by 35% compared to cotton textiles."),
    ("化学缓冲液", "Phosphate Buffer Stability in Enzyme Assays",
     "We measure pH buffer capacity across temperature ranges, reducing drift by 60% compared to Tris."),
    ("电力电子 MOSFET", "GaN Power Switch Loss Modeling for EV Inverters",
     "Our GaN power switch cuts switching loss by 28% compared to SiC MOSFETs."),
]


@pytest.mark.parametrize("label,title,excerpt", _HOMONYMS)
def test_homonym_never_enters_sleep_gate(label: str, title: str, excerpt: str) -> None:
    fit = assess_candidate({"id": "h", "material_revision": 1, "url": "u", "domain": "网络与互连",
                            "title": title, "excerpt": excerpt}, _SW)
    ok, why, _ = sleep_evidence_admission(fit, title=title, excerpt=excerpt, quotes=(excerpt,))
    assert not ok, f"{label} 穿透睡梦门 ({why})"


# 跨领域组合弱匹配正例：零行业词表下泛化（量子纠错/安全密码学为套件独有）
_CROSS = [
    ("量子纠错弱匹配", "量子计算",
     ["quantum error correction", "surface code", "logical qubit", "fault-tolerant decoding", "syndrome extraction"],
     "Fast Decoding of Surface Codes with Neural Syndrome Estimators",
     "We accelerate fault-tolerant quantum decoding for logical qubits with low error overhead."),
    ("安全密码学弱匹配", "安全与密码学",
     ["side-channel attack", "constant-time execution", "formal verification", "post-quantum cryptography",
      "lattice-based signature"],
     "Verifying Constant-Time Lattice Signatures Against Side-Channel Leaks",
     "We formally verify cryptographic implementations to block timing attacks."),
]


@pytest.mark.parametrize("label,domain,terms,title,excerpt", _CROSS)
def test_cross_domain_weak_match_admits_without_wordlists(label: str, domain: str, terms: list[str],
                                                          title: str, excerpt: str) -> None:
    fit = assess_candidate({"id": "c", "material_revision": 1, "url": "u", "domain": domain,
                            "title": title, "excerpt": excerpt}, _prof(domain, terms))
    assert bool(fit.direction_id) or fit.weak_match, f"{label} 未放行: {fit.status}({fit.reason})"


def test_fixed_panel_direction_gate_dual_batch() -> None:
    """双批冻结面板按纯方向匹配回放：交换 放行≥21/误放≤1，SWE 放行≥23/误放≤0（Batch 1 门禁 pytest 此前无覆盖）。"""
    for idx, (min_rel, max_fp) in enumerate([(21, 1), (23, 0)]):
        prof = _prof(DOMAINS[idx], TERMS[idx])
        prof["discovery_directions"][0]["id"] = f"d{idx}"
        rel_ok = rel_tot = irr_fp = 0
        for sub in DATA["batches"][idx]:
            for row in sub:
                fit = assess_candidate({**row, "id": "x", "material_revision": 1, "domain": DOMAINS[idx]}, prof)
                admitted = bool(fit.direction_id) or fit.weak_match
                rel_tot += int(bool(row["relevant"]))
                if row["relevant"]:
                    rel_ok += int(admitted)
                else:
                    irr_fp += int(admitted)
        assert rel_ok >= min_rel and irr_fp <= max_fp, (
            f"{DOMAINS[idx]}: 对口放行 {rel_ok}/{rel_tot} (门槛≥{min_rel}), 误放 {irr_fp} (门槛≤{max_fp})")


def test_ranking_inputs_are_shuffle_invariant() -> None:
    """同批样本任意顺序进入逐篇判定不变（固定 10 种洗牌种子；计时类压测不进门禁）。"""
    rows = [r for sub in DATA["batches"][0] for r in sub][:20]

    def verdict(row: dict) -> tuple:
        fit = assess_candidate({**row, "id": row["url"], "material_revision": 1, "domain": "网络与互连"}, _SW)
        quotes = source_ranking_quotes(row["excerpt"])
        return (fit.status, fit.weak_match,
                sleep_evidence_admission(fit, title=row["title"], excerpt=row["excerpt"], quotes=quotes))

    base = {r["url"]: verdict(r) for r in rows}
    for seed in range(10):
        shuffled = list(rows)
        random.Random(seed).shuffle(shuffled)
        for row in shuffled:
            assert verdict(row) == base[row["url"]], f"seed={seed} {row['url']} 判定随顺序漂移"


def test_core_screening_files_have_no_industry_wordlists() -> None:
    pattern = re.compile(
        r"tofino|pensando|bluefield|smartnic|dataplane|data_plane|co-packaged-optics|serdes-448g|"
        r"_TERM_EQUIVALENTS|_RELATED_EVIDENCE|_AMBIGUOUS_TERMS|_DATA_PLANE_FOCUS|_CONCEPT_SYNONYMS",
        re.IGNORECASE,
    )
    for name in ("discovery_preferences.py", "taste.py", "briefing.py", "source_excerpt.py", "sleep_review.py"):
        src = (_BACKEND / "mica" / "knowledge" / name).read_text(encoding="utf-8")
        assert not pattern.search(src), f"{name} 疑似行业/硬件词表硬编码残留"

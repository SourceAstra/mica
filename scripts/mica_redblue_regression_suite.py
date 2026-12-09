#!/usr/bin/env python3
"""Mica 睡梦机制 + L1 零硬编码全量回归与红蓝对抗压力测试脚本。

用法：
    python3 mica_redblue_regression_suite.py --repo /path/to/mica
    # 或直接在仓库根目录执行（默认自动探测当前目录或 ./backend）：
    python3 mica_redblue_regression_suite.py
"""

from __future__ import annotations

import argparse
import inspect
import json
import random
import re
import sys
import tempfile
import time
import traceback
import types
from contextlib import contextmanager
from pathlib import Path


def _install_shims_if_needed() -> None:
    """在未安装 pytest / python-multipart 的精简环境中自动注入轻量兼容层。"""
    try:
        import pytest  # noqa: F401
    except ImportError:
        pm = types.ModuleType("pytest")

        def _param(argnames, argvalues):
            def deco(fn):
                fn._param = (argnames, argvalues)
                return fn

            return deco

        pm.mark = types.SimpleNamespace(parametrize=_param)

        class _Approx:
            def __init__(self, expected, rel=1e-6, abs=1e-12):
                self.expected, self.rel, self.abs = expected, rel, abs

            def __eq__(self, other):
                return abs(other - self.expected) <= max(self.rel * abs(self.expected), self.abs)

        pm.approx = _Approx

        @contextmanager
        def _raises(exc, match=None):
            try:
                yield
            except exc as e:
                if match and not re.search(match, str(e)):
                    raise AssertionError(f"Match {match!r} failed on {str(e)!r}")
                return
            raise AssertionError(f"Expected {exc} not raised")

        pm.raises = _raises
        sys.modules["pytest"] = pm

    try:
        import python_multipart  # noqa: F401
    except ImportError:
        mp = types.ModuleType("python_multipart")
        mpe = types.ModuleType("python_multipart.exceptions")
        mpe.MultipartParseError = type("MultipartParseError", (Exception,), {})
        mpe.FormParserError = type("FormParserError", (Exception,), {})
        mp.exceptions = mpe
        sys.modules["python_multipart"] = mp
        sys.modules["python_multipart.exceptions"] = mpe


def _resolve_backend(repo_arg: str | None) -> Path:
    base = Path(repo_arg).resolve() if repo_arg else Path.cwd().resolve()
    if (base / "mica" / "knowledge").is_dir():
        return base
    if (base / "backend" / "mica" / "knowledge").is_dir():
        return base / "backend"
    raise SystemExit(f"未找到 Mica backend 目录：{base}（请通过 --repo 指定仓库根目录或 backend 目录）")


def _run_test_module(mod_name: str) -> tuple[int, int]:
    mod = __import__(mod_name, fromlist=["*"])
    passed = failed = 0
    for name, fn in inspect.getmembers(mod, inspect.isfunction):
        if not name.startswith("test_"):
            continue
        sig = inspect.signature(fn)
        needs_tmp = "tmp_path" in sig.parameters
        param = getattr(fn, "_param", None)
        if param is None:  # 真 pytest 在场时 _param 不存在，从原生 parametrize 标记还原
            marks = [m for m in getattr(fn, "pytestmark", []) if getattr(m, "name", "") == "parametrize"]
            if len(marks) == 1:
                param = (marks[0].args[0], [
                    tuple(v.values) if hasattr(v, "values") else v for v in marks[0].args[1]
                ])
        if param is not None:
            _, argvalues = param
            for vals in argvalues:
                if not isinstance(vals, tuple):
                    vals = (vals,)
                try:
                    if needs_tmp:
                        with tempfile.TemporaryDirectory() as td:
                            fn(*vals, tmp_path=Path(td))
                    else:
                        fn(*vals)
                    passed += 1
                except Exception as exc:
                    failed += 1
                    print(f"  [FAIL] {mod_name}.{name}{vals}: {exc}")
        else:
            try:
                if needs_tmp:
                    with tempfile.TemporaryDirectory() as td:
                        fn(Path(td))
                else:
                    fn()
                passed += 1
            except Exception as exc:
                failed += 1
                print(f"  [FAIL] {mod_name}.{name}: {exc}")
                traceback.print_exc(limit=2)
    print(f"  -> {mod_name}: {passed} passed, {failed} failed")
    return passed, failed


def run_repo_unit_tests() -> int:
    print("\n[1/6] 仓库官方回归测试")
    total_fail = 0
    for mod in (
        "tests.test_l1_fixed_panel",
        "tests.test_l1_direction_matching",
        "tests.test_taste_sleep_acceptance",
        "tests.test_sleep_prompt_contract",
    ):
        _, f = _run_test_module(mod)
        total_fail += f
    return total_fail


def run_fixed_panel_dual_batch(backend: Path) -> int:
    print("\n[2/6] 固定面板双批 L1 评测（Batch 0 交换 48 篇 + Batch 1 SWE 智能体 48 篇）")
    from mica.knowledge.discovery_preferences import assess_candidate

    panel_path = backend / "tests" / "fixtures" / "l1_fixed_panel.json"
    if not panel_path.exists():
        print("  [SKIP] 未找到 tests/fixtures/l1_fixed_panel.json")
        return 0
    panel = json.loads(panel_path.read_text(encoding="utf-8"))
    configs = [
        ("Batch 0 (USENIX NSDI 交换)", "网络与互连",
         ["data center networks", "datacenter network", "congestion control", "RDMA", "programmable switches",
          "switch pipeline", "switch buffer", "packet scheduling", "fabric", "lossless ethernet", "Scale-Up", "数据中心交换"],
         21, 1),
        ("Batch 1 (SWE-Agent 跨领域)", "AI 工程学",
         ["software engineering agents", "software engineering", "coding agents", "agent harness", "SWE-bench",
          "repository-level", "test generation", "agent evaluation", "代码智能体"],
         23, 0),
    ]
    fails = 0
    for idx, (label, domain, terms, min_rel, max_fp) in enumerate(configs):
        prof = {"discovery_directions": [{
            "id": f"d{idx}", "domain": domain, "name": label,
            "terms": terms, "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
        }]}
        rel_ok = rel_tot = irr_fp = irr_tot = 0
        for sub in panel["batches"][idx]:
            for row in sub:
                fit = assess_candidate({**row, "id": "x", "material_revision": 1, "domain": domain}, prof)
                admitted = bool(fit.direction_id) or fit.weak_match
                if row["relevant"]:
                    rel_tot += 1
                    rel_ok += int(admitted)
                else:
                    irr_tot += 1
                    irr_fp += int(admitted)
        ok = (rel_ok >= min_rel) and (irr_fp <= max_fp)
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {label}: 对口放行 {rel_ok}/{rel_tot} (门槛 >= {min_rel}), 误放 {irr_fp}/{irr_tot} (门槛 <= {max_fp})")
        if not ok:
            fails += 1
    return fails


def run_multidomain_homonym_redblue() -> int:
    print("\n[3/6] 10 领域同形异义词与跨领域红蓝对抗")
    from mica.knowledge.discovery_preferences import assess_candidate, normalize_directions, sleep_evidence_admission

    def _prof(domain, terms, aliases=(), avoid=()):
        dirs = normalize_directions([{
            "id": "d1", "domain": domain, "name": domain,
            "terms": list(terms), "aliases": list(aliases), "avoid_terms": list(avoid),
            "depth": "inherit", "evidence": "any", "examples": [],
        }], [domain], "")
        return {"discovery_directions": dirs}

    fails = 0

    def _assert(name: str, cond: bool, detail: str = "") -> None:
        nonlocal fails
        if cond:
            print(f"  [PASS] {name}")
        else:
            fails += 1
            print(f"  [FAIL] {name}: {detail}")

    # 同形异义词防穿透（睡梦门必须拦截）
    sw_prof = _prof("网络与互连", ["data center networks", "programmable switches", "switch pipeline",
                                "switch buffer", "packet scheduling", "fabric", "congestion control"])
    for label, title, excerpt in [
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
    ]:
        row = {"id": "h", "material_revision": 1, "url": "u", "domain": "网络与互连", "title": title, "excerpt": excerpt}
        fit = assess_candidate(row, sw_prof)
        ok_sleep, why, _ = sleep_evidence_admission(fit, title=title, excerpt=excerpt, quotes=(excerpt,))
        _assert(f"同形异义词拦截: {label}", not ok_sleep, f"sleep=True ({why})")

    # 跨领域放行与拦截（数据库、生物、芯片EDA、量子、安全、中文具身智能、V8/L2 短代号、双语 aliases）
    cross_cases = [
        ("数据库组合弱匹配", _prof("数据库与存储", ["LSM-tree", "compaction overhead", "write amplification", "NVMe SSD", "key-value store"]),
         "数据库与存储", "Reducing Write Overhead via Learned Compaction in Storage",
         "We lower amplification across NVMe key-value storage engines.", True),
        ("土壤压实负例", _prof("数据库与存储", ["LSM-tree", "compaction overhead", "write amplification", "NVMe SSD", "key-value store"]),
         "数据库与存储", "Soil Compaction and Water Retention in Agricultural Fields",
         "Heavy machinery increases topsoil compaction and reduces crop yield.", False),
        ("中文具身智能弱匹配", _prof("具身智能", ["具身智能", "机械臂抓取", "视觉语言动作", "端到端控制", "灵巧手操作"]),
         "具身智能", "基于视觉语言模型的灵巧手多指抓取策略",
         "本文提出一种面向复杂物体的机械臂端到端抓取与操作方法。", True),
        ("中文客服大模型负例", _prof("具身智能", ["具身智能", "机械臂抓取", "视觉语言动作", "端到端控制", "灵巧手操作"]),
         "具身智能", "大语言模型在智能客服中的多轮对话评估",
         "对比多个通用语言模型在客服问答场景的准确率。", False),
        ("V8 肌肉车短代号负例", _prof("编译器与运行时", ["V8", "JavaScript engine", "JIT compiler", "garbage collection", "bytecode interpreter"]),
         "编译器与运行时", "2026 Ford Mustang V8 Engine Exhaust Review",
         "The naturally aspirated V8 delivers 500 horsepower on the track.", False),
        ("L2 二语习得短代号负例", _prof("区块链扩容", ["L2", "zero-knowledge rollup", "validity proof", "sequencer", "state transition"]),
         "区块链扩容", "L2 Language Acquisition in Bilingual Children",
         "Second-language (L2) vocabulary growth in early childhood education.", False),
        ("量子纠错弱匹配", _prof("量子计算", ["quantum error correction", "surface code", "logical qubit", "fault-tolerant decoding", "syndrome extraction"]),
         "量子计算", "Fast Decoding of Surface Codes with Neural Syndrome Estimators",
         "We accelerate fault-tolerant quantum decoding for logical qubits with low error overhead.", True),
        ("安全密码学弱匹配", _prof("安全与密码学", ["side-channel attack", "constant-time execution", "formal verification", "post-quantum cryptography", "lattice-based signature"]),
         "安全与密码学", "Verifying Constant-Time Lattice Signatures Against Side-Channel Leaks",
         "We formally verify cryptographic implementations to block timing attacks.", True),
        ("双语 aliases 命中英文存储论文", _prof("存储系统", ["键值存储", "混合存储引擎"], aliases=["KV store", "LSM-tree"]),
         "存储系统", "SpanDB: A Fast, Cost-Effective LSM-tree Based KV Store on Hybrid Storage",
         "We design SpanDB, a high-speed LSM-tree KV store reducing tail latency by 45% compared to RocksDB.", True),
        ("双语 aliases 跨领域隔离语音论文", _prof("存储系统", ["键值存储", "混合存储引擎"], aliases=["KV store", "LSM-tree"]),
         "存储系统", "Robust Multilingual Speech Recognition at Scale",
         "We train a multilingual ASR model reducing word error rate by 18% compared to Whisper.", False),
    ]
    for label, prof, domain, title, excerpt, expect in cross_cases:
        fit = assess_candidate({"id": "c", "material_revision": 1, "url": "u", "domain": domain, "title": title, "excerpt": excerpt}, prof)
        admitted = bool(fit.direction_id) or fit.weak_match
        _assert(label, admitted == expect, f"expect={expect} got={fit.status}({fit.reason})")
    return fails


def run_excerpt_and_concept_redblue() -> int:
    print("\n[4/6] 引文断句、残句拦截、中英等义对照与概念词形红蓝对抗")
    from mica.knowledge.source_excerpt import evidence_conditions, grounded_criterion_matches, is_complete_quote, split_sentences
    from mica.knowledge.taste import normalize_concept

    fails = 0

    def _assert(name: str, cond: bool, detail: str = "") -> None:
        nonlocal fails
        if cond:
            print(f"  [PASS] {name}")
        else:
            fails += 1
            print(f"  [FAIL] {name}: {detail}")

    # 缩写与版本号不断句
    s1 = "Our method achieves 82% accuracy w.r.t. baseline (vs. 65% in Fig. 3 and Tab. 2, resp.). Next sentence."
    p1 = split_sentences(s1)
    _assert("缩写不断句 (w.r.t./vs./Fig./Tab./resp.)", len(p1) == 2 and "82%" in p1[0] and "65%" in p1[0], str(p1))

    # 残句拦截
    for label, bad in [
        ("vs. 结尾", "CoverUp achieves 80% coverage vs."),
        ("省略号 ...", "CoverUp achieves 80% coverage compared to CodaMosa..."),
        ("中文省略号 …", "CoverUp achieves 80% coverage compared to CodaMosa…"),
        ("未闭合括号", "Our system reduces p99 latency by 40% (vs. 12% in"),
        ("未闭合双引号", 'The paper states "we reduce latency by 40% compared to baseline'),
        ("残尾连词/介词", "Our method improves F1 by 12% compared to BERT using"),
    ]:
        _assert(f"残句拦截: {label}", not is_complete_quote(bad), bad)

    # 中英等义对照（含未见过动词“翻了”与临床试验）
    for q in [
        "CoverUp achieves a per-module median line+branch coverage of 80% (vs. 47%).",
        "Silk achieves 3.2x lower p99 latency than RocksDB.",
        "Our model outperforms BERT by 12.4% on F1.",
        "Our kernel delivers 2.4x speedup over PyTorch.",
        "相比 RocksDB，SpanDB 将尾延迟降低 45%。",
        "与 RocksDB 相比，SpanDB 将尾延迟降低 45%。",
        "和 RocksDB 相比，SpanDB 将尾延迟降低 45%。",
        "较 RocksDB，SpanDB 将尾延迟降低 45%。",
        "SpanDB 比 RocksDB 的尾延迟降低 45%。",
        "与 RocksDB 相比，吞吐翻了 2.3 倍。",
        "与 Whisper 相比，本模型词错误率下降 18%。",
        "相较于 vLLM，本系统吞吐提升 1.8 倍。",
        "本系统比 vLLM 提速 2.1 倍。",
        "在临床试验中，相比对照组，副作用发生率下降 32%。",
    ]:
        _assert(f"等义对照命中: {q[:28]}", grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",)),
                f"conds={evidence_conditions(q)}")

    # 展望句与非对照“比如/比例”拦截
    for label, bad_q in [
        ("promises to", "Our approach promises to reduce latency by 50% compared to existing systems."),
        ("might outperform", "Our model might outperform GPT-4 by 10% on this benchmark."),
        ("中文计划将", "计划将延迟降低 40%，与 RocksDB 相比具有潜力。"),
        ("中文比如/比例", "本文比如采用 50% 的样本比例进行分析。"),
    ]:
        _assert(f"非实证/非对照拦截: {label}", not grounded_criterion_matches("quantitative_comparison", bad_q), bad_q)

    # 概念词形归一
    for raw, expect in [
        ("switches", "switch"), ("queries", "query"), ("caches", "cache"),
        ("series", "series"), ("species", "species"), ("lens", "lens"),
        ("news", "news"), ("optics", "optics"), ("lossless", "lossless"),
        ("kv_cache", "kv-cache"),
    ]:
        got = normalize_concept(raw)
        _assert(f"概念归一: {raw} -> {expect}", got == expect, f"got={got!r}")
    return fails


def run_perf_and_invariance_fuzz(backend: Path) -> int:
    print("\n[5/6] ReDoS 病理串、500 篇吞吐压测与 10 轮随机洗牌批次不变性 Fuzz")
    from mica.knowledge.discovery_preferences import assess_candidate, sleep_evidence_admission
    from mica.knowledge.source_excerpt import source_ranking_quotes, split_sentences

    sw_prof = {"discovery_directions": [{
        "id": "d1", "domain": "网络与互连", "name": "交换",
        "terms": ["data center networks", "programmable switches", "switch pipeline", "switch buffer", "packet scheduling", "congestion control"],
        "avoid_terms": [], "depth": "inherit", "evidence": "any", "examples": [],
    }]}
    fails = 0

    evil = ("a " * 1000) + ("(" * 200) + ("vs. " * 200) + ("compared to " * 200) + ("1.5x " * 200)
    t0 = time.perf_counter()
    split_sentences(evil)
    source_ranking_quotes(evil)
    assess_candidate({"id": "e", "material_revision": 1, "url": "u", "domain": "网络与互连", "title": evil[:300], "excerpt": evil}, sw_prof)
    dt = time.perf_counter() - t0
    ok_redos = dt < 0.2
    print(f"  [{'PASS' if ok_redos else 'FAIL'}] ReDoS 5KB 病理串耗时: {dt * 1000:.1f}ms (门槛 < 200ms)")
    if not ok_redos:
        fails += 1

    panel_path = backend / "tests" / "fixtures" / "l1_fixed_panel.json"
    if panel_path.exists():
        panel = json.loads(panel_path.read_text(encoding="utf-8"))
        rows = [r for b in panel["batches"] for sub in b for r in sub]
        t1 = time.perf_counter()
        for i in range(500):
            r = rows[i % len(rows)]
            fit = assess_candidate({**r, "id": f"p{i}", "material_revision": 1, "domain": "网络与互连"}, sw_prof)
            quotes = source_ranking_quotes(r["excerpt"])
            sleep_evidence_admission(fit, title=r["title"], excerpt=r["excerpt"], quotes=quotes)
        dt500 = time.perf_counter() - t1
        ok_scale = dt500 < 3.0
        print(f"  [{'PASS' if ok_scale else 'FAIL'}] 500 篇端到端筛选+方向门耗时: {dt500:.3f}s (门槛 < 3.0s)")
        if not ok_scale:
            fails += 1

        subset = rows[:20]
        base = {}
        for r in subset:
            fit = assess_candidate({**r, "id": r["url"], "material_revision": 1, "domain": "网络与互连"}, sw_prof)
            q = source_ranking_quotes(r["excerpt"])
            base[r["url"]] = (fit.status, fit.weak_match, sleep_evidence_admission(fit, title=r["title"], excerpt=r["excerpt"], quotes=q))
        inv = True
        for seed in range(10):
            shuffled = list(subset)
            random.Random(seed).shuffle(shuffled)
            for r in shuffled:
                fit = assess_candidate({**r, "id": r["url"], "material_revision": 1, "domain": "网络与互连"}, sw_prof)
                q = source_ranking_quotes(r["excerpt"])
                cur = (fit.status, fit.weak_match, sleep_evidence_admission(fit, title=r["title"], excerpt=r["excerpt"], quotes=q))
                if cur != base[r["url"]]:
                    inv = False
        print(f"  [{'PASS' if inv else 'FAIL'}] 10 轮随机洗牌批次不变性 Fuzz")
        if not inv:
            fails += 1
    return fails


def run_hardcoding_audit(backend: Path) -> int:
    print("\n[6/6] 生产代码零行业/硬件词表硬编码审计")
    pattern = re.compile(
        r"tofino|pensando|bluefield|smartnic|dataplane|data_plane|co-packaged-optics|serdes-448g|"
        r"_TERM_EQUIVALENTS|_RELATED_EVIDENCE|_AMBIGUOUS_TERMS|_DATA_PLANE_FOCUS|_CONCEPT_SYNONYMS",
        re.IGNORECASE,
    )
    targets = [
        backend / "mica" / "knowledge" / name
        for name in ("discovery_preferences.py", "taste.py", "briefing.py", "source_excerpt.py", "sleep_review.py")
    ]
    hits = []
    for fp in targets:
        if not fp.exists():
            continue
        for lineno, line in enumerate(fp.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{fp.name}:{lineno}: {line.strip()}")
    if hits:
        print("  [FAIL] 发现疑似硬编码残留：")
        for h in hits:
            print("   ", h)
        return 1
    print("  [PASS] 全部 5 个核心生产文件零硬编码词表残留")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Mica 全量回归与红蓝对抗压力测试脚本")
    parser.add_argument("--repo", default=None, help="Mica 仓库根目录或 backend 目录路径")
    args = parser.parse_args()

    backend = _resolve_backend(args.repo)
    sys.path.insert(0, str(backend))
    _install_shims_if_needed()

    print(f"Target backend: {backend}")
    total_failures = 0
    total_failures += run_repo_unit_tests()
    total_failures += run_fixed_panel_dual_batch(backend)
    total_failures += run_multidomain_homonym_redblue()
    total_failures += run_excerpt_and_concept_redblue()
    total_failures += run_perf_and_invariance_fuzz(backend)
    total_failures += run_hardcoding_audit(backend)

    print("\n" + "=" * 60)
    if total_failures == 0:
        print("ALL CHECKS PASSED (0 failures)")
        return 0
    print(f"FINISHED WITH {total_failures} FAILURE(S)")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
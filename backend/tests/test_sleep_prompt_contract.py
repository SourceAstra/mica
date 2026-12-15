import json
import pytest

from mica.knowledge.sleep_review import SleepReview, _review_groups, _review_proof, _review_receipt


def _row(n, *, vote="useful", reason_code=None, direction_id="public-direction", excerpt=None):
    source = excerpt if excerpt is not None else (
        f"The prototype measured {20 + n}% lower tail latency than the baseline at equal throughput."
    )
    return dict(article_key=f"article-{n}", id=f"vote-{n}", material_revision=3, actor="user",
                domain="private-domain", direction_id=direction_id, topic_branch="", vote=vote,
                reason="private-reason", reason_code=reason_code, engagement=2, title=f"private-title-{n}",
                proof=_review_proof(source), evidences=[source])


def _semantic_rule(support: list[tuple[str, str]], *, contrast: list[str] | None = None, **overrides) -> dict:
    rule = {"preference": "优先收录给出定量对照的可核验结果", "match_when": "新材料逐字原文给出与明确基线的对照数字",
            "not_enough": "仅复述数字而无对照对象或评估边界",
            "support": [{"id": aid, "quote": quote} for aid, quote in support],
            "contrast_ids": list(contrast or []), "counterexample_ids": []}
    return {**rule, **overrides}


def _pack(rows, *, anchors=None):
    dirs = {"public-direction": {"domain": "private-domain", "sleep_public_name": "数据中心交换实现",
                                 "sleep_public_goal": "可核验的时延对照"}}
    return SleepReview._pack_batch(_review_groups(rows, anchors or {}, dirs, []), input_budget=8192)


def test_prompt_keeps_public_evidence_and_drops_freeform_context():
    source = "The prototype measured 23.2% lower tail latency than the baseline at equal throughput."
    rows = [_row(1, excerpt=source, reason_code="primary_evidence"), _row(2),
            {**_row(3, vote="too_shallow", reason_code="missing_metrics",
                    excerpt="Shallow overview mentions the prototype without measured results."),
             "summary": "Describes a prototype without measured results."},
            _row(4, direction_id="unapproved")]
    body = _pack(rows)["content"]
    p = json.loads(body)
    assert [(s["name"], s["goal"]) for s in p["scopes"]] == [("数据中心交换实现", "可核验的时延对照")]
    assert "private-" not in body and "article-" not in body
    assert len(p["articles"]) == 3
    assert [a["vote"] for a in p["articles"]] == ["useful", "useful", "too_shallow"]
    assert "reason_code" not in body and "primary_evidence" not in body and "missing_metrics" not in body
    first, _, shallow = p["articles"]
    assert first["sources"] == [source]
    assert shallow["sources"] == ["Shallow overview mentions the prototype without measured results."]
    assert shallow["summary"] == "Describes a prototype without measured results."  # 背景字段只供理解
    assert not _pack([_row(4, direction_id="unapproved"), _row(5, direction_id="unapproved")])["content"]


def test_reading_background_fields_only_when_absent_from_sources():
    proof = "The test compared the prototype against the baseline and found 24% lower tail latency."
    claim = "The prototype lowers tail latency."
    result = "The result applies under a mixed transactional workload."
    first = {**_row(1, excerpt=proof), "core_claim": claim, "core_result": result, "evidences": [proof, result]}
    second = {**_row(2), "core_claim": claim, "core_result": result}
    articles = json.loads(_pack([first, second])["content"])["articles"]
    assert [a["core_claim"] for a in articles] == [claim, claim]  # 背景字段不与 sources 重复时外发
    assert "core_result" not in articles[0]  # 已含在 sources 中，不再重复
    assert articles[1]["core_result"] == result


def test_model_cannot_regrade_retire_rules_or_request_searches():
    rows = [_row(1, vote="high_value"), _row(2, vote="useful"),
            _row(3, vote="too_shallow"), _row(4, vote="irrelevant")]
    assert [(r["value"], r["deeper"]) for r in map(_review_receipt, rows)] == [
        ("high_value", False), ("medium_value", False), ("medium_value", True), ("no_value", False),
    ]
    batch = _pack(rows)
    assert SleepReview._decode('{"rules":[]}', batch) == []
    for field in ("reviews", "reviewed_ids", "searches", "taste_updates", "retire_rules"):
        with pytest.raises(ValueError, match="invalid sleep rules"):
            SleepReview._decode(json.dumps({"rules": [], field: []}), batch)
    with pytest.raises(ValueError, match="invalid sleep rules"):
        SleepReview._decode('{"rules":[{},{},{}]}', batch)


def test_only_shared_grounded_semantic_rule_can_enter_same_confirmed_direction():
    a, b = _row(1, vote="high_value"), _row(2, vote="useful")
    batch = _pack([a, b, _row(3, vote="too_shallow", reason_code="missing_metrics")])
    quote_a, quote_b = a["evidences"][0], b["evidences"][0]

    def decode(rule, packed=batch):
        return SleepReview._decode(json.dumps({"rules": [rule]}), packed)

    applied, = decode(_semantic_rule([("E1", quote_a), ("E2", quote_b)], contrast=["E3"]))
    assert (applied["polarity"], applied["direction_id"]) == ("prefer", "public-direction")
    assert applied["feedback_ids"] == ["vote-1", "vote-2", "vote-3"]
    refs = applied["evidence_refs"]
    assert [r["excerpt"] for r in refs if r["role"] == "support"] == [quote_a, quote_b]
    assert [r["material_revision"] for r in refs if r["role"] == "support"] == [3, 3]
    # 引文不是逐字原文 / 同篇凑两条 / 未知 id / 对照引到正评 / 字段违规 → 整条拒
    for changed in (_semantic_rule([("E1", quote_a), ("E2", "95% lower latency (not in article)")]),
                    _semantic_rule([("E1", quote_a), ("E1", quote_a)]),
                    _semantic_rule([("E1", quote_a), ("E9", quote_b)]),
                    _semantic_rule([("E1", quote_a), ("E2", quote_b)], contrast=["E2"]),
                    _semantic_rule([("E1", quote_a), ("E2", quote_b)], preference="x" * 121)):
        assert not decode(changed)
    assert not decode(_semantic_rule([("E1", quote_a), ("E2", quote_b)]), {**batch, "samples": {}})
    assert not _pack([a, {**b, "direction_id": "neighbor"}])["content"]
    assert not _pack([a, {**b, "article_key": a["article_key"]}])["content"]  # 同篇判重后凑不满两条


def test_native_screening_guidance_reaches_only_the_confirmed_direction():
    from mica.knowledge.intelligence import preprocess_batch
    from tests._l1_fixed_panel import DATA, DOMAINS

    selected = [
        (0, "MTP:", "in-network computing", "packet"),
        (0, "Efficient Direct-Connect", "direct-connect topologies", "topology"),
        (1, "Training Software Engineering Agents and Verifiers", "swe-gym", "ai"),
    ]
    rows, directions = [], []
    for axis, prefix, term, direction in selected:
        row = next(r for r in DATA["batches"][axis][1] if r["title"].startswith(prefix))
        rows.append({**row, "domain": DOMAINS[axis], "adapter": "web", "id": direction, "material_revision": 0})
        directions.append({"id": direction, "name": direction, "domain": DOMAINS[axis], "terms": [term],
                           "avoid_terms": [], "examples": [], "depth": "inherit", "evidence": "any"})
    observed = {}

    class Capture:
        def get_model_pool(self):
            return {"apps": {"screening": ["fixture"]}}

        def invoke_pool_model(self, *, messages, **_):
            material = json.loads(messages[0]["content"])
            observed.update((r["title"], r["direction_guidance"]) for r in material)
            return {"reply": json.dumps([{"index": r["index"], "keep": False, "reason": "capture only"} for r in material])}

    preprocess_batch(Capture(), rows, {}, "fixture", "source",
        taste_context={"scoped_rules": [{"domain": DOMAINS[0], "direction_id": "packet", "polarity": "prefer",
                                        "text": "优先可核验测试，不限于原方法"}]},
        discovery_profile={"discovery_directions": directions})
    assert observed[rows[0]["title"]] == ["优先：优先可核验测试，不限于原方法"]
    assert observed[rows[1]["title"]] == observed[rows[2]["title"]] == []


def test_typed_sleep_rule_changes_near_tie_only_for_verified_evidence_in_scope():
    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste

    rule = dict(id="r1", origin="sleep", polarity="prefer", criterion="quantitative_comparison",
                domain="网络与互连", direction_id="packet", feedback_ids=["a", "b"],
                replay={"status": "improved"})
    shadow_rule = {**rule, "replay": {"status": "pending"}}
    item = dict(domain="网络与互连", confirmed_direction_id="packet", evidence_level="primary",
                grounded_quotes=["Prototype delivered 12% lower delay than the baseline."],
                depth=3, title="New unrelated implementation", summary="Measured comparison")
    on = prepare_taste_lookup({"editorial_rules": [rule, rule]})
    shadow = prepare_taste_lookup({"editorial_rules": [shadow_rule]})
    off = prepare_taste_lookup({})
    old, new, sh = score_cluster_with_taste(item, off), score_cluster_with_taste(item, on), score_cluster_with_taste(item, shadow)
    assert sh["sleep_evidence"] == 0.0 and sh["score"] == old["score"] and sh["shadow_sleep_rule_ids"] == ["r1"]
    assert new["sleep_evidence"] == 0.35 and new["score"] > old["score"]
    for bad in (dict(confirmed_direction_id="topology"), dict(confirmed_direction_id="", direction_id="packet"),
                dict(grounded_quotes=[], metrics=["99% lower delay"]), dict(grounded_quotes=["Uses a 25 Gbps link"]),
                dict(evidence_level="secondary"), dict(known_penalty=.65), dict(excl_hits=["ignored"])):
        row = {**item, **bad}
        assert score_cluster_with_taste(row, on) == score_cluster_with_taste(row, off)
    for changed in (dict(criterion=None), dict(origin="manual"), dict(feedback_ids=["only-one"])):
        assert score_cluster_with_taste(item, prepare_taste_lookup({"editorial_rules":[{**rule, **changed}]})) == old


def test_comparison_phrasing_accepts_explicit_baseline_not_bare_numbers():
    from mica.knowledge.taste import _grounded_criterion_matches
    assert _grounded_criterion_matches("quantitative_comparison", "12.5% and 87.7%, far exceeding the previous state-of-the-art")
    assert _grounded_criterion_matches("quantitative_comparison", "32.00%, 96 correct fixes, compared with prior open-source software agents")
    assert not _grounded_criterion_matches("quantitative_comparison", "configured 20 Gbps switches in the testbed")


def test_source_evidence_survives_an_empty_model_quote_without_inventing_a_claim():
    from dataclasses import asdict
    from mica.knowledge.intelligence import _editorial_brief

    sentence = "Evaluation against the baseline showed 12% lower tail latency for this prototype."
    text = "This study examines scheduling with a new method. " + sentence
    r = dict(title="Scheduling on a cloud testbed", summary="This work compares a new scheduler with the incumbent.",
             evidence_level="primary", core_result="Claimed 99% lower delay", core_result_evidence=sentence)
    m = dict(title=r["title"], excerpt=text, domain="网络与互连")
    b = asdict(_editorial_brief(r, m, "source"))
    assert b["core_result"] == b["core_result_evidence"] == ""
    assert b["ranking_evidence_quotes"] == (sentence,)


@pytest.mark.parametrize("domain,wanted_1,wanted_2,new_title,negative_title", [
    ("数据库", "Snapshot isolation under sustained write bursts", "Snapshot isolation in replicated engines",
     "Snapshot isolation at higher transaction loads", "Storage compression for cold archives"),
    ("天文学", "Transit timing variation in compact systems", "Transit timing methods across red stars",
     "Transit timing with a different space telescope", "Galaxy brightness after a merger"),
    ("教育", "Spaced retrieval practice in classrooms", "Spaced retrieval after formative quizzes",
     "Spaced retrieval with accessibility support", "Student transport cost across districts"),
    ("水务", "漏损检测系统在旧管网的适用性", "漏损检测系统在压力波动下的表现",
     "漏损检测系统的维护成本与误报", "水源涵养工程的植被恢复"),
])
def test_soft_ranking_uses_the_same_code_for_distinct_customer_profiles(domain,wanted_1,wanted_2,new_title,negative_title):
    from mica.knowledge.discovery_preferences import DirectionFit, evidence_ranking_direction, prepare_ranking_scopes
    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste

    examples = [{"candidate_id":"one","title":wanted_1,"vote":"wanted"},
                {"candidate_id":"two","title":wanted_2,"vote":"wanted"}]
    direction = dict(id="own",domain=domain,terms=["customer topic"],avoid_terms=[],examples=examples)
    def prep(*ds):
        return prepare_ranking_scopes({"discovery_directions":list(ds)})
    proof = "A published evaluation reported 12% lower error than the baseline."
    r = dict(title=new_title,excerpt=proof,domain=domain)
    fit = DirectionFit()
    assert evidence_ranking_direction(r,prep(direction),fit,(proof,)) == "own"
    assert evidence_ranking_direction({**r,"title":negative_title},prep(direction),fit,(proof,)) == ""
    assert evidence_ranking_direction(r,prep(direction),fit,()) == ""
    assert evidence_ranking_direction(r,prep(direction),DirectionFit("excluded"),(proof,)) == ""
    assert evidence_ranking_direction(r,prep(direction,{**direction,"id":"ambiguous"}),fit,(proof,)) == ""
    assert evidence_ranking_direction({**r,"domain":"different"},prep(direction),fit,(proof,)) == ""
    assert not prep({**direction,"examples":[examples[0],{**examples[1],"candidate_id":"one"}]})
    assert evidence_ranking_direction(r,prep({**direction,"examples":[*examples,{"candidate_id":"n","title":new_title,"vote":"irrelevant"}]}),fit,(proof,)) == ""
    rule = {"id":"r-own","origin":"sleep","polarity":"prefer","criterion":"quantitative_comparison",
            "domain":domain,"direction_id":"own","feedback_ids":["1","2"],"replay":{"status":"improved"}}
    rank_item = dict(domain=domain,evidence_direction_id="own",grounded_quotes=(proof,),evidence_level="primary")
    assert score_cluster_with_taste(rank_item,prepare_taste_lookup({"editorial_rules":[rule]}))["sleep_evidence"] == 0.35
    assert score_cluster_with_taste({**rank_item,"evidence_preference_blocked":True},
                                   prepare_taste_lookup({"editorial_rules":[rule]}))["sleep_evidence"] == 0

def test_only_official_arxiv_feed_and_article_allow_primary_ranking_evidence():
    from mica.knowledge.briefing import _official_arxiv_rss

    rss = "https://rss.arxiv.org/rss/cs.SE"
    article = "https://arxiv.org/abs/2612.06881v1"
    assert _official_arxiv_rss(rss, article)
    assert _official_arxiv_rss("https://arxiv.org/rss/cs.SE", article)
    assert not _official_arxiv_rss("https://aggregator.example/rss/cs.SE", article)
    assert not _official_arxiv_rss(rss, "https://arxiv.org.attacker.example/abs/2612.06881")




def test_existing_customer_calibration_ui_samples_resolve_only_at_saved_revision(tmp_path):
    from mica.knowledge.briefing import _resolve_ranking_examples
    from mica.knowledge.discovery_preferences import DirectionFit, evidence_ranking_direction, prepare_ranking_scopes
    from tests.test_v5_1_taste_sleep_loop import _make_env, _seed_candidate

    env = _make_env(tmp_path)
    domain = "企业资料"
    src = env.sources.add(title="Public industry documents", domain=domain, url="https://example.org/feed", adapter="rss")
    titles = ["Snapshot isolation during peak demand", "Snapshot isolation in replicated systems"]
    ids = [_seed_candidate(env, source_id=src["id"], title=title, url=f"https://example.org/paper/{i}",
                           excerpt="A public measurement and evidence summary.", domain=domain) for i,title in enumerate(titles)]
    d = dict(id="own",name="业务方向",domain=domain,terms=[],avoid_terms=[],examples=[
        dict(candidate_id=key,material_revision=0,vote="wanted") for key in ids])
    p = {"discovery_directions":[d]}
    quote = "The evaluation reported 9% fewer retries after a controlled test."
    candidate = dict(title="Snapshot isolation for intermittent workloads",domain=domain,excerpt=quote)
    with env.workspace.connection() as db:
        scopes = prepare_ranking_scopes(_resolve_ranking_examples(db,p))
    assert evidence_ranking_direction(candidate,scopes,DirectionFit(),(quote,)) == "own"
    with env.workspace.connection(write=True) as db:
        db.execute("update feed_candidates set material_revision=1 where id=?", (ids[1],))
        assert prepare_ranking_scopes(_resolve_ranking_examples(db,p)) == []


def test_reading_feedback_can_supply_scope_cues_without_per_customer_tuning():
    from mica.knowledge.discovery_preferences import DirectionFit, evidence_ranking_direction, prepare_ranking_scopes

    d = dict(id="risk",name="企业经营",domain="保险研究",terms=["claims"],avoid_terms=[],examples=[])
    p = {"discovery_directions":[d]}
    quote = "Our evaluation showed 10% lower reporting delay than the prior baseline."
    row = dict(title="Reserve uncertainty in new claims portfolios",domain=d["domain"],excerpt=quote)
    feedback = [
        dict(url="https://example.org/a",title="Reserve uncertainty under inflation",domain=d["domain"],direction_id=d["id"],verdict="high_value"),
        dict(url="https://example.org/b",title="Reassessing reserve uncertainty",domain=d["domain"],direction_id=d["id"],verdict="useful"),
    ]
    def route(rows):
        return evidence_ranking_direction(row,prepare_ranking_scopes(p,rows),DirectionFit(),(quote,))
    assert route(feedback) == "risk"
    assert route([feedback[0],{**feedback[1],"direction_id":""}]) == ""
    assert route([feedback[0],{**feedback[1],"domain":"other"}]) == ""
    assert route([feedback[0],{**feedback[1],"verdict":"known"}]) == ""
    assert route([feedback[0],{**feedback[1],"verdict":"irrelevant"}]) == ""



def test_latex_and_fullwidth_metric_extraction_preserves_verbatim_quote():
    from mica.knowledge.source_excerpt import grounded_criterion_matches, source_ranking_quotes

    paged = (
        "We propose PagedAttention, an attention algorithm inspired by virtual memory in operating systems. "
        r"Our evaluations show that vLLM improves the throughput of popular LLMs by 2--4$\times$ "
        "with the same level of latency compared to the state-of-the-art systems, such as FasterTransformer and Orca."
    )
    quotes = source_ranking_quotes(paged)
    assert quotes and r"2--4$\times$" in quotes[0]
    assert grounded_criterion_matches("quantitative_comparison", quotes[0], ("comparison_target",))

    speech_latex = r"Our accented ASR model reduces word error rate by 18.5\% compared to Whisper baseline."
    assert grounded_criterion_matches("quantitative_comparison", speech_latex, ("comparison_target",))
    assert r"18.5\%" in source_ranking_quotes(speech_latex)[0]

    speech_fw = "与 Whisper 相比，本模型在口音语音测试集上词错误率下降 18.5％。"
    assert grounded_criterion_matches("quantitative_comparison", speech_fw, ("comparison_target",))
    assert "18.5％" in source_ranking_quotes(speech_fw)[0]

    for bare in (
        "We evaluate on 448 multiple-choice questions across three scientific domains.",
        "The cluster uses 20 Gbps switches and $128$ worker nodes.",
    ):
        assert not grounded_criterion_matches("quantitative_comparison", bare)


def test_numeric_threshold_is_not_comparison_target_and_novelsm_extracts_real_targets():
    from mica.knowledge.source_excerpt import evidence_conditions, grounded_criterion_matches
    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste

    # 无对照对象的数字倍率、拼写数量、程度副词、空泛比较与否定基线句必须全部拒绝
    for no_target in (
        "Our system achieves more than 5x higher write throughput.",
        "The prototype delivers greater than 30% lower tail latency.",
        "It completes requests in less than 2ms under heavy load.",
        "Our system achieves more than twice the throughput with 1.8ms p99 latency.",
        "Our method uses less than half the memory with 20% energy savings.",
        "Latency drops by more than one third to 12ms.",
        "It achieves more than threefold speedup at 8ms.",
        "Our engine achieves 2x higher throughput than before.",
        "It delivers 30% lower latency than previously.",
        "We evaluate 95% accuracy with no baseline comparison.",
        "Throughput reaches 120k ops/s without a baseline.",
        "本系统将写入吞吐提高超过 5 倍。",
        "本系统尾延迟低于 2ms，准确率高于 95%。",
        "在较高负载下，本系统尾延迟保持在 1.8ms，吞吐达到 50 万 QPS。",
        "在较低温度环境中，传感器误差降至 0.3%。",
        "针对较长上下文序列，模型吞吐提升 2.4 倍。",
        "相比之下，本方案吞吐提升 35%。",
        "相比以往，系统延迟降低了 40%。",
    ):
        assert "comparison_target" not in evidence_conditions(no_target), no_target
        assert not grounded_criterion_matches("quantitative_comparison", no_target, ("comparison_target",)), no_target

    # 即使规则已放权 improved，无对照对象的新文章也绝不能拿睡梦证据加分
    improved_rule = {
        "id": "r-imp", "origin": "sleep", "polarity": "prefer", "criterion": "quantitative_comparison",
        "conditions": ["comparison_target"], "domain": "存储", "direction_id": "lsm",
        "feedback_ids": ["f1", "f2"], "replay": {"status": "improved"},
    }
    lookup = prepare_taste_lookup({"editorial_rules": [improved_rule]})
    for bad_q in (
        "Our system achieves more than twice the throughput with 1.8ms p99 latency.",
        "在较高负载下，本系统尾延迟保持在 1.8ms，吞吐达到 50 万 QPS。",
    ):
        res = score_cluster_with_taste(
            {"domain": "存储", "confirmed_direction_id": "lsm", "evidence_level": "primary", "grounded_quotes": (bad_q,)},
            lookup,
        )
        assert res["sleep_evidence"] == 0.0 and not res["sleep_rule_ids"], (bad_q, res)

    # 中文合法介词「较+配置/系统」仍需正常通过
    for zh_ok in ("较 RocksDB，SpanDB 将尾延迟降低 45%。", "较默认配置，本方案吞吐提升 2.1 倍。"):
        assert grounded_criterion_matches("quantitative_comparison", zh_ok, ("comparison_target",)), zh_ok

    # NoveLSM 论文原句（higher write throughput over LevelDB and RocksDB）及 compared to 变体：必须抽到 LevelDB 和 RocksDB
    for novelsm in (
        "Our evaluation of NoveLSM shows more than 5x and 1.8x higher write throughput over LevelDB and RocksDB respectively.",
        "Our evaluation of NoveLSM shows more than 5x and 1.8x higher write throughput compared to LevelDB and RocksDB respectively.",
    ):
        conds = evidence_conditions(novelsm)
        assert grounded_criterion_matches("quantitative_comparison", novelsm, ("comparison_target",)), novelsm
        target = conds.get("comparison_target", "")
        assert "LevelDB" in target and "RocksDB" in target and not target.startswith("than 5x"), (novelsm, target)


def test_english_times_intervening_range_and_dotted_target_lists():
    from mica.knowledge.source_excerpt import evidence_conditions, grounded_criterion_matches

    # 1. 英文 times 倍数（含并列倍率与小数倍率）必须被识别为量化指标，且无对照对象时仍拒绝
    for ok_times in (
        "FlacIO reduces cold-start latency by 23 and 4.6 times compared to Faasm and Firecracker.",
        "HiP4-UPF achieves 1.9 times higher throughput than the baseline UPF.",
    ):
        assert grounded_criterion_matches("quantitative_comparison", ok_times, ("comparison_target",)), ok_times
    for bad_times in (
        "Our system reduces cold-start latency by 23 and 4.6 times.",
        "We run each benchmark 3 times on a 16-node cluster.",
    ):
        assert not grounded_criterion_matches("quantitative_comparison", bad_times, ("comparison_target",)), bad_times

    # 2. 数值区间插在比较动词与 over 对照对象之间，必须同时抽到数值与对照对象
    starburst = "Starburst lowers cloud costs by 54%–91% over existing cluster managers."
    assert grounded_criterion_matches("quantitative_comparison", starburst, ("comparison_target",))
    assert "existing cluster managers" in evidence_conditions(starburst).get("comparison_target", "")

    # 3. 含小数/版本号的对照对象（如 Tiering-0.8）与逗号并列列表不被点号截断，且不越界吞入主句
    for flexmem in (
        "FlexMem outperforms Tiering-0.8, TPP, and MEMTIS by up to 2.1x.",
        "FlexMem outperforms Tiering-0.8, TPP and MEMTIS by up to 2.1x.",
    ):
        assert grounded_criterion_matches("quantitative_comparison", flexmem, ("comparison_target",)), flexmem
        target = evidence_conditions(flexmem).get("comparison_target", "")
        assert "Tiering-0.8" in target and "TPP" in target and "MEMTIS" in target, (flexmem, target)

    comma_clause = "Compared to RocksDB, SpanDB reduces tail latency by 45%."
    assert grounded_criterion_matches("quantitative_comparison", comma_clause, ("comparison_target",))
    assert evidence_conditions(comma_clause).get("comparison_target") == "Compared to RocksDB"


def test_clause_bound_over_and_evidence_preserving_1200_excerpt():
    from mica.knowledge.source_excerpt import (
        MAX_EXCERPT_CHARS,
        clip_excerpt,
        evidence_conditions,
        grounded_criterion_matches,
        select_evidence_preserving_excerpt,
        source_ranking_quotes,
    )
    from mica.knowledge.sources import _academic_excerpt

    # 1. 长距离与多分句定量对照（如 HiP4-UPF 9-619% 跨多词/多分句 over，MedFS 过去式/被动式 improved ... over）
    for ok_sent, expected_sub in (
        (
            "HiP4-UPF improves throughput by 9–619% across 64-byte to 1500-byte packets with thousands of concurrent 5G user sessions on 100GbE NICs over existing software UPFs.",
            "existing software UPFs",
        ),
        (
            "HiP4-UPF improves throughput by 9–619%, lowers tail latency by 1.9 times, and reduces CPU overhead over existing software UPFs.",
            "existing software UPFs",
        ),
        (
            "MedFS improved I/O performance by up to 37.3% under multi-tenant clinical workloads over CephFS.",
            "CephFS",
        ),
        (
            "With MedFS, I/O performance is improved by up to 37.3% over standard distributed file systems.",
            "standard distributed file systems",
        ),
    ):
        assert grounded_criterion_matches("quantitative_comparison", ok_sent, ("comparison_target",)), ok_sent
        assert expected_sub in evidence_conditions(ok_sent).get("comparison_target", ""), ok_sent

    # 2. 非对照语义的 over（时间、数量、评估范围、传输/运行环境）必须全部拒绝
    for bad_over in (
        "MedFS improved I/O performance by up to 37.3% under multi-tenant clinical workloads.",
        "Our system achieves 2x higher throughput over time.",
        "Throughput increased by 30% over the past decade.",
        "Latency drops by 20% over 100 iterations.",
        "Accuracy improves by 5% over various datasets.",
        "Throughput improves by 25% over a wide range of batch sizes.",
        "Running over Linux, our system achieves 5x speedup.",
        "Evaluated over 5 benchmarks, our system achieves 30% speedup.",
        "Our system transmits 20 Gbps packets over Ethernet.",
    ):
        assert not grounded_criterion_matches("quantitative_comparison", bad_over, ("comparison_target",)), bad_over

    # 3. 超过 1200 字符的长摘要（前段充斥 however/overhead/latency/cost 背景句，末句为定量对照）
    # 走 _academic_excerpt 与 clip_excerpt 后都必须完整保留定量对照句且不超过 1200 字符
    long_abstract = (
        "Modern datacenter applications demand massive memory capacity, yet DRAM scaling faces severe cost and power overhead limitations. "
        "However, existing tiered memory systems struggle with high page migration latency and unpredictable performance degradation under bursty workloads. "
        "Prior approaches rely on static heuristics that incur excessive scanning overhead and suboptimal placement accuracy across heterogeneous memory pools. "
        "Moreover, these designs suffer from significant trade-offs between tracking overhead and migration latency when memory access patterns shift rapidly. "
        "However, reducing migration cost without sacrificing application throughput remains an open challenge in production cloud servers. "
        "Additional background studies show that static placement policies amplify tail latency overhead across multi-tenant memory pools. "
        "To address these limitations, we propose FlexMem, an adaptive memory tiering framework that dynamically tracks hotness with lightweight hardware sampling. "
        "FlexMem introduces a feedback-driven migration controller that balances bandwidth utilization and latency across CXL and local DRAM tiers. "
        "We implement a Linux kernel prototype and evaluate FlexMem across diverse memory-intensive cloud and graph analytics workloads. "
        "Our evaluation shows that FlexMem outperforms Tiering-0.8, TPP, and MEMTIS by up to 2.1x while reducing tail latency by 34%."
    )
    assert len(long_abstract) > MAX_EXCERPT_CHARS
    for fn in (
        lambda t: _academic_excerpt(t),
        lambda t: select_evidence_preserving_excerpt(t, MAX_EXCERPT_CHARS),
        lambda t: clip_excerpt(t, title="FlexMem", limit=MAX_EXCERPT_CHARS),
    ):
        short = fn(long_abstract)
        assert len(short) <= MAX_EXCERPT_CHARS
        quotes = source_ranking_quotes(short, all_matches=True)
        assert any(grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",)) for q in quotes), short
        assert "Tiering-0.8, TPP, and MEMTIS" in short


def test_structured_claims_grounding_gate_and_multi_group_comparison_pairs():
    from dataclasses import asdict
    from mica.knowledge.intelligence import _editorial_brief
    from mica.knowledge.source_excerpt import comparison_pairs, evidence_conditions, verify_structured_claims
    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste

    # 1. 纯代码降级兜底：同句多组对照（HiP4-UPF）保留全部基线并按分句逐组绑定，不串号
    hip4 = (
        "Using self-built UPF devices as the baseline, HiP4-UPF improves throughput by 9–619%, "
        "and achieves 1.9 times higher throughput than SD-Fabric."
    )
    conds = evidence_conditions(hip4)
    assert "devices as the baseline" in conds.get("comparison_target", "") and "SD-Fabric" in conds.get("comparison_target", "")
    pairs = comparison_pairs(hip4)
    assert len(pairs) == 2
    assert "9-619%" in pairs[0]["metric"] and "devices as the baseline" in pairs[0]["target"]
    assert "1.9 times" in pairs[1]["metric"] and "SD-Fabric" in pairs[1]["target"]

    # 2. 治本通道：跨句指代（前句给基线、后句给数字）通过 L1 结构化三元组 + 确定性原文接地核验生效
    cross_sent = "We evaluate MedFS against CephFS and Lustre on clinical imaging workloads. MedFS improves I/O performance by up to 37.3%."
    raw_claims = [
        {"metric": "I/O performance", "value": "37.3%", "baseline": "CephFS and Lustre",
         "verbatim_quote": "MedFS improves I/O performance by up to 37.3%."},
    ]
    brief = asdict(_editorial_brief(
        dict(title="MedFS", summary="MedFS clinical storage evaluation.", evidence_level="primary",
             quantitative_claims=raw_claims),
        dict(title="MedFS", excerpt=cross_sent, domain="存储"),
        "source",
    ))
    assert len(brief["verified_claims"]) == 1
    assert brief["verified_claims"][0]["baseline"] == "CephFS and Lustre"

    rule = {
        "id": "r-medfs", "origin": "sleep", "polarity": "prefer", "criterion": "quantitative_comparison",
        "conditions": ["comparison_target"], "domain": "存储", "direction_id": "fs",
        "feedback_ids": ["f1", "f2"], "replay": {"status": "improved"},
    }
    lookup = prepare_taste_lookup({"editorial_rules": [rule]})
    scored = score_cluster_with_taste(
        {"domain": "存储", "confirmed_direction_id": "fs", "evidence_level": "primary",
         "grounded_quotes": brief["ranking_evidence_quotes"], "verified_claims": brief["verified_claims"]},
        lookup,
    )
    assert scored["sleep_evidence"] == 0.35 and scored["sleep_rule_ids"] == ["r-medfs"]

    # 3. 接地核验器必须拦截幻觉基线、伪基线、否定基线、展望句与改写引文
    hype_src = (
        "Our system achieves more than twice the throughput with 1.8ms latency. "
        "We evaluate 95% accuracy with no baseline comparison. "
        "在较高负载下尾延迟保持 1.8ms，吞吐提升 2.5 倍。 "
        "Our prototype will improve throughput by 3x compared to RocksDB."
    )
    bad_claims = [
        {"metric": "throughput", "value": "1.8ms", "baseline": "LevelDB",
         "verbatim_quote": "Our system achieves more than twice the throughput with 1.8ms latency."},
        {"metric": "throughput", "value": "1.8ms", "baseline": "twice",
         "verbatim_quote": "Our system achieves more than twice the throughput with 1.8ms latency."},
        {"metric": "accuracy", "value": "95%", "baseline": "baseline",
         "verbatim_quote": "We evaluate 95% accuracy with no baseline comparison."},
        {"metric": "吞吐", "value": "2.5 倍", "baseline": "较高负载",
         "verbatim_quote": "在较高负载下尾延迟保持 1.8ms，吞吐提升 2.5 倍。"},
        {"metric": "throughput", "value": "3x", "baseline": "RocksDB",
         "verbatim_quote": "Our prototype will improve throughput by 3x compared to RocksDB."},
    ]
    assert verify_structured_claims(bad_claims, hype_src) == ()


def test_unified_relational_verifier_blocks_swapped_baselines_and_cross_wiring():
    from mica.knowledge.source_excerpt import comparison_pairs, verify_structured_claims

    # 1. HiP4-UPF（逗号与无逗号两种写法）：twice 与 1.9 times 分别绑定各自基线，交换基线必须 0 放行
    for hip4_sent in (
        "HiP4-UPF supports twice as many mobile devices as the self-built UPF baseline, and 1.9 times as many as SD-Fabric.",
        "HiP4-UPF supports twice as many mobile devices as the self-built UPF baseline and 1.9 times as many as SD-Fabric.",
    ):
        pairs = comparison_pairs(hip4_sent)
        assert len(pairs) == 2, (hip4_sent, pairs)
        assert pairs[0]["metric"] == "twice" and "self-built UPF" in pairs[0]["target"]
        assert pairs[1]["metric"] == "1.9 times" and "SD-Fabric" in pairs[1]["target"]
        good = verify_structured_claims([
            {"metric": "mobile devices", "value": "twice", "baseline": "self-built UPF", "verbatim_quote": hip4_sent},
            {"metric": "mobile devices", "value": "1.9 times", "baseline": "SD-Fabric", "verbatim_quote": hip4_sent},
        ], hip4_sent)
        bad = verify_structured_claims([
            {"metric": "mobile devices", "value": "1.9 times", "baseline": "self-built UPF", "verbatim_quote": hip4_sent},
            {"metric": "mobile devices", "value": "twice", "baseline": "SD-Fabric", "verbatim_quote": hip4_sent},
        ], hip4_sent)
        assert len(good) == 2 and len(bad) == 0, (hip4_sent, good, bad)

    # 2. FlacIO（respectively 按序 1 对 1 配对）：23 times ↔ full container images，4.6 times ↔ Firecracker
    flacio = "FlacIO reduces cold-start latency by 23 and 4.6 times compared to full container images and Firecracker, respectively."
    flacio_pairs = comparison_pairs(flacio)
    assert [(p["metric"], p["target"]) for p in flacio_pairs] == [
        ("23 times", "full container images"),
        ("4.6 times", "Firecracker"),
    ]
    assert len(verify_structured_claims([
        {"metric": "cold-start latency", "value": "23 times", "baseline": "full container images", "verbatim_quote": flacio},
        {"metric": "cold-start latency", "value": "4.6 times", "baseline": "Firecracker", "verbatim_quote": flacio},
    ], flacio)) == 2
    assert verify_structured_claims([
        {"metric": "cold-start latency", "value": "4.6 times", "baseline": "full container images", "verbatim_quote": flacio},
        {"metric": "cold-start latency", "value": "23 times", "baseline": "Firecracker", "verbatim_quote": flacio},
        {"metric": "cold-start latency", "value": "23%", "baseline": "full container images", "verbatim_quote": flacio},
    ], flacio) == ()

    # 3. FlexMem（分句与 respectively 两种形态）：27% ↔ MEMTIS 放行，交换给 TPP 必须拦截
    for flexmem in (
        "FlexMem improves performance by up to 35% over Tiering-0.8, 12% over TPP, and 27% over MEMTIS.",
        "FlexMem outperforms Tiering-0.8, TPP, and MEMTIS by up to 35%, 12%, and 27%, respectively.",
        "FlexMem outperforms TPP and MEMTIS by 12% and 27%, respectively.",
    ):
        assert len(verify_structured_claims([
            {"metric": "performance", "value": "27%", "baseline": "MEMTIS", "verbatim_quote": flexmem},
        ], flexmem)) == 1, flexmem
        assert verify_structured_claims([
            {"metric": "performance", "value": "27%", "baseline": "TPP", "verbatim_quote": flexmem},
        ], flexmem) == (), flexmem

    # 4. 跨句指代：紧邻前句唯一可追溯才放行，多目标歧义或非紧邻句一律拦截
    ambig_src = "We evaluate against Kubernetes and Nomad in cluster A, and compared to Mesos in cluster B. Our prototype reduces scheduling tail latency by 42%."
    distant_src = "We compare against Kubernetes. The system is written in Rust. Our prototype reduces scheduling tail latency by 42%."
    for bad_src in (ambig_src, distant_src):
        assert verify_structured_claims([
            {"metric": "tail latency", "value": "42%", "baseline": "Kubernetes", "verbatim_quote": "Our prototype reduces scheduling tail latency by 42%."},
        ], bad_src) == (), bad_src


def test_grounded_core_and_sleep_scoring_block_swapped_baselines_and_cloudscape_share():
    from mica.knowledge.intelligence import _grounded_core
    from mica.knowledge.source_excerpt import grounded_criterion_matches, verify_structured_claims
    from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste

    # 1. _grounded_core 走同一关系门禁：FlacIO / HiP4-UPF / FlexMem 正确配对放行，交换基线一律清空
    flacio_q = "FlacIO reduces cold-start latency by 23 and 4.6 times compared to full image loading and lazy loading, respectively."
    hip4_q = "HiP4-UPF supports twice as many mobile devices as the self-built UPF baseline and 1.9 times as many as SD-Fabric."
    flex_q = "FlexMem outperforms Tiering-0.8, TPP, and MEMTIS by up to 35%, 12%, and 27%, respectively."
    for q, ok_core, bad_core in (
        (flacio_q, "FlacIO reduces cold-start latency by 23 times compared to full image loading.",
                   "FlacIO reduces cold-start latency by 4.6 times compared to full image loading."),
        (hip4_q, "HiP4-UPF supports 1.9 times as many mobile devices as SD-Fabric.",
                 "HiP4-UPF supports 1.9 times as many mobile devices as the self-built UPF baseline."),
        (flex_q, "FlexMem outperforms MEMTIS by 27%.",
                 "FlexMem outperforms TPP by 27%."),
    ):
        assert _grounded_core({"core_result": ok_core, "core_result_evidence": q}, "core_result", q, 280)[0] == ok_core
        assert _grounded_core({"core_result": bad_core, "core_result_evidence": q}, "core_result", q, 280) == ("", "")

    # 2. 指标张冠李戴拦截（FlacIO 延迟数值挂给 memory usage）
    assert verify_structured_claims([
        {"metric": "memory usage", "value": "23 times", "baseline": "full image", "verbatim_quote": flacio_q},
    ], flacio_q) == ()

    # 3. Cloudscape S3 占比即使同句提到 EC2：不标已验证、原文路径不通过、睡梦加分为 0
    rule = {
        "id": "r-cloud", "origin": "sleep", "polarity": "prefer", "criterion": "quantitative_comparison",
        "conditions": ["comparison_target"], "domain": "云原生", "direction_id": "cloud",
        "feedback_ids": ["f1", "f2"], "replay": {"status": "improved"},
    }
    lookup = prepare_taste_lookup({"editorial_rules": [rule]})
    for cs_q in (
        "In Cloudscape, S3 accounts for 65% of cloud storage traffic, while EC2 accounts for 25%.",
        "In Cloudscape, S3 accounts for 65% of storage requests compared to EC2.",
        "In Cloudscape, S3 constitutes 65% of storage usage, higher than EC2.",
    ):
        vc = verify_structured_claims([{"metric": "S3 share", "value": "65%", "baseline": "EC2", "verbatim_quote": cs_q}], cs_q)
        assert vc == ()
        assert not grounded_criterion_matches("quantitative_comparison", cs_q, ("comparison_target",))
        res = score_cluster_with_taste(
            {"domain": "云原生", "confirmed_direction_id": "cloud", "evidence_level": "primary",
             "grounded_quotes": (cs_q,), "verified_claims": vc},
            lookup,
        )
        assert res["sleep_evidence"] == 0.0 and not res["sleep_rule_ids"]

    # 4. 消费端 taste.py 直接拦截被篡改/交换基线的 verified_claims，绝不白拿 +0.35
    tampered = [{"metric": "cold-start latency", "value": "4.6 times", "baseline": "full image", "verbatim_quote": flacio_q}]
    res_tampered = score_cluster_with_taste(
        {"domain": "云原生", "confirmed_direction_id": "cloud", "evidence_level": "primary",
         "grounded_quotes": (), "verified_claims": tampered},
        lookup,
    )
    assert res_tampered["sleep_evidence"] == 0.0 and not res_tampered["sleep_rule_ids"]


def test_metric_binding_blocks_wrong_metric_and_preserves_zeronic_shared_baseline():
    from mica.knowledge.intelligence import _grounded_core
    from mica.knowledge.source_excerpt import (
        comparison_pairs,
        grounded_criterion_matches,
        verify_structured_claims,
    )

    # 1. MedFS 错指标阻断：写流量 55.1% vs I/O 性能 37.3%，把 37.3% 写给写流量必须全部拦截
    medfs_en = "MedFS reduces write traffic by 55.1% and improves I/O performance by up to 37.3% over CephFS."
    medfs_zh = "相比 CephFS，MedFS 将写流量减少 55.1%，I/O 性能提升最高 37.3%。"
    medfs_same_dir = "MedFS reduces write traffic by 55.1% and reduces tail latency by 37.3% over CephFS."
    assert _grounded_core({"core_result": "MedFS reduces write traffic by 55.1%.", "core_result_evidence": medfs_en}, "core_result", medfs_en, 280)[0] != ""
    assert _grounded_core({"core_result": "MedFS improves I/O performance by up to 37.3% over CephFS.", "core_result_evidence": medfs_en}, "core_result", medfs_en, 280)[0] != ""
    for q, bad_core in (
        (medfs_en, "MedFS reduces write traffic by 37.3%."),
        (medfs_en, "MedFS reduces write traffic by 37.3% over CephFS."),
        (medfs_en, "写流量减少 37.3%"),
        (medfs_zh, "写流量减少 37.3%"),
        (medfs_same_dir, "MedFS reduces write traffic by 37.3%."),
    ):
        assert _grounded_core({"core_result": bad_core, "core_result_evidence": q}, "core_result", q, 280) == ("", ""), bad_core
    assert verify_structured_claims([
        {"metric": "write traffic", "value": "37.3%", "baseline": "CephFS", "verbatim_quote": medfs_en},
    ], medfs_en) == ()

    # 2. FlacIO 全词指标校验：冷启动延迟换成冷启动能耗，verified_claims 和 core_result 均拦截
    flacio_en = "FlacIO reduces cold-start latency by 23 and 4.6 times compared to full image loading and lazy loading, respectively."
    flacio_zh = "FlacIO 相对全量镜像将冷启动延迟降低 23 倍，相对懒加载降低 4.6 倍。"
    for bad_m in ("cold-start energy", "startup energy", "冷启动能耗"):
        assert verify_structured_claims([
            {"metric": bad_m, "value": "23 times", "baseline": "full image", "verbatim_quote": flacio_en},
        ], flacio_en) == (), bad_m
    assert verify_structured_claims([
        {"metric": "冷启动能耗", "value": "23 倍", "baseline": "全量镜像", "verbatim_quote": flacio_zh},
    ], flacio_zh) == ()
    assert _grounded_core(
        {"core_result": "FlacIO reduces cold-start energy by 23 times compared to full image loading.", "core_result_evidence": flacio_en},
        "core_result", flacio_en, 280,
    ) == ("", "")
    assert _grounded_core(
        {"core_result": "FlacIO 相对全量镜像将冷启动能耗降低 23 倍。", "core_result_evidence": flacio_zh},
        "core_result", flacio_zh, 280,
    ) == ("", "")

    # 3. ZeroNIC：两个倍率分别对应两个应用指标、共享同一个 Linux TCP 基线，不丢召回且防指标互换
    for zq, m1, v1, m2, v2 in (
        ("ZeroNIC outperforms Linux TCP by 2.5x and 1.8x in throughput and latency, respectively.", "throughput", "2.5x", "latency", "1.8x"),
        ("ZeroNIC improves throughput and reduces latency by 2.5x and 1.8x, respectively, compared to Linux TCP.", "throughput", "2.5x", "latency", "1.8x"),
        ("Compared to Linux TCP, ZeroNIC improves Redis and Memcached throughput by 2.5x and 1.8x, respectively.", "Redis", "2.5x", "Memcached", "1.8x"),
        ("ZeroNIC achieves 2.5x and 1.8x higher throughput on Redis and Memcached, respectively, over Linux TCP.", "Redis", "2.5x", "Memcached", "1.8x"),
    ):
        assert grounded_criterion_matches("quantitative_comparison", zq, ("comparison_target",)), zq
        pairs = comparison_pairs(zq)
        assert len(pairs) == 2 and all("Linux TCP" in p["target"] for p in pairs), (zq, pairs)
        assert len(verify_structured_claims([
            {"metric": m1, "value": v1, "baseline": "Linux TCP", "verbatim_quote": zq},
            {"metric": m2, "value": v2, "baseline": "Linux TCP", "verbatim_quote": zq},
        ], zq)) == 2, zq
        assert verify_structured_claims([
            {"metric": m1, "value": v2, "baseline": "Linux TCP", "verbatim_quote": zq},
            {"metric": m2, "value": v1, "baseline": "Linux TCP", "verbatim_quote": zq},
        ], zq) == (), zq

    # 4. 前分句占比 + 后分句真实对照不得误杀
    mixed = "While metadata accounts for 20% of requests, our system achieves 3x higher throughput than RocksDB."
    assert grounded_criterion_matches("quantitative_comparison", mixed, ("comparison_target",))


def test_qualifier_integrity_and_cross_lang_verbatim_fallback():
    from mica.knowledge.intelligence import _grounded_core
    from mica.knowledge.source_excerpt import check_text_relations_against_quote, verify_structured_claims

    # 1. 量词保真：最高/up to 绝不能被改写成平均/中位数/至少
    medfs_q = "MedFS reduces write traffic by 55.1% and improves I/O performance by up to 37.3% over CephFS."
    assert _grounded_core({"core_result": "MedFS 相对 CephFS 将 I/O 性能最高提升 37.3%。", "core_result_evidence": medfs_q}, "core_result", medfs_q, 280)[0] != ""
    for bad_q in (
        "MedFS improves I/O performance by 37.3% on average over CephFS.",
        "MedFS 相对 CephFS 将 I/O 性能平均提升 37.3%。",
        "平均提升 37.3%",
        "中位数提升 37.3%",
        "至少提升 37.3%",
    ):
        assert _grounded_core({"core_result": bad_q, "core_result_evidence": medfs_q}, "core_result", medfs_q, 280) == ("", ""), bad_q
    assert verify_structured_claims([
        {"metric": "average I/O performance", "value": "37.3%", "baseline": "CephFS", "verbatim_quote": medfs_q},
    ], medfs_q) == ()

    flacio_q = "FlacIO reduces cold-start latency by up to 23 and 4.6 times compared to full container images and Firecracker, respectively."
    for bad_f in (
        "FlacIO reduces cold-start latency by 4.6 times on average compared to Firecracker.",
        "FlacIO 相对 Firecracker 将冷启动延迟平均降低 4.6 倍。",
        "FlacIO 相对全量镜像将冷启动延迟平均降低 23 倍。",
    ):
        assert _grounded_core({"core_result": bad_f, "core_result_evidence": flacio_q}, "core_result", flacio_q, 280) == ("", ""), bad_f

    # 2. 中文交付：英文原名基线保留时直通中文；纯中文译名基线无法可靠核验时回退带出处原句，不清空也不放水
    zh_translated = "FlacIO 相对全量镜像将冷启动延迟降低 23 倍，相对懒加载降低 4.6 倍。"
    assert check_text_relations_against_quote(zh_translated, flacio_q) == "unverifiable_cross_lang"
    assert _grounded_core({"core_result": zh_translated, "core_result_evidence": flacio_q}, "core_result", flacio_q, 280) == (flacio_q, flacio_q)

    hip4_q = "HiP4-UPF supports twice as many mobile devices as the self-built UPF baseline, and 1.9 times as many as SD-Fabric."
    zh_en_base = "HiP4-UPF 相对 SD-Fabric 支持 1.9 倍移动设备。"
    assert _grounded_core({"core_result": zh_en_base, "core_result_evidence": hip4_q}, "core_result", hip4_q, 280) == (zh_en_base, hip4_q)

    # 3. 中文译句里交换英文基线仍属明确矛盾，必须清空而非回退原句
    zh_swapped = "FlacIO 相对 Firecracker 将冷启动延迟降低 23 倍。"
    assert _grounded_core({"core_result": zh_swapped, "core_result_evidence": flacio_q}, "core_result", flacio_q, 280) == ("", "")

    # 4. 同句混合口径（写流量平均下降 55.1% + I/O 性能最高提升 37.3%）：禁止跨分句借口径
    medfs_mixed = "MedFS reduces write traffic by 55.1% on average and improves I/O performance by up to 37.3% over CephFS."
    medfs_mixed_zh = "相比 CephFS，MedFS 将写流量平均下降 55.1%，I/O 性能最高提升 37.3%。"
    assert _grounded_core({"core_result": "MedFS reduces write traffic by 55.1% on average.", "core_result_evidence": medfs_mixed}, "core_result", medfs_mixed, 280)[0] != ""
    assert _grounded_core({"core_result": "MedFS 相对 CephFS 将 I/O 性能最高提升 37.3%。", "core_result_evidence": medfs_mixed}, "core_result", medfs_mixed, 280)[0] != ""
    assert _grounded_core({"core_result": "MedFS 将写流量平均下降 55.1%，I/O 性能最高提升 37.3%。", "core_result_evidence": medfs_mixed_zh}, "core_result", medfs_mixed_zh, 280)[0] != ""
    for q, bad in (
        (medfs_mixed, "MedFS improves I/O performance by 37.3% on average over CephFS."),
        (medfs_mixed, "MedFS 相对 CephFS 将 I/O 性能平均提升 37.3%。"),
        (medfs_mixed, "MedFS reduces write traffic by up to 55.1%."),
        (medfs_mixed_zh, "相比 CephFS，MedFS 将 I/O 性能平均提升 37.3%。"),
    ):
        assert _grounded_core({"core_result": bad, "core_result_evidence": q}, "core_result", q, 280) == ("", ""), bad

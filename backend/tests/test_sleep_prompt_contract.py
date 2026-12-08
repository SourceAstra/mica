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
                proof=_review_proof(source))


def _pack(rows, *, anchors=None):
    dirs = {"public-direction": {"domain": "private-domain", "sleep_public_name": "数据中心交换实现",
                                 "sleep_public_goal": "可核验的时延对照"}}
    return SleepReview._pack_batch(_review_groups(rows, anchors or {}, dirs, []), input_budget=8192)


def test_prompt_keeps_public_evidence_and_drops_freeform_context():
    source = "Background context. " * 26 + "The prototype measured 23.2% lower tail latency than the baseline at equal throughput."
    rows = [_row(1, excerpt=source, reason_code="primary_evidence"), _row(2),
            {**_row(3, vote="too_shallow", reason_code="missing_metrics", excerpt=""), "summary": "Describes a prototype without measured results."},
            _row(4, direction_id="unapproved")]
    body = _pack(rows)["content"]
    p = json.loads(body)
    assert [(s["name"], s["goal"]) for s in p["scopes"]] == [("数据中心交换实现", "可核验的时延对照")]
    assert "private-" not in body and "Background context" not in body and "article-" not in body
    assert len(p["articles"]) == 3
    assert [a["vote"] for a in p["articles"]] == ["useful", "useful", "too_shallow"]
    assert "reason_code" not in body and "primary_evidence" not in body and "missing_metrics" not in body
    first, _, shallow = p["articles"]
    assert first["conclusion"] == source.rsplit(". ", 1)[1]
    assert set(first["conditions"]) == {"comparison_target", "evaluation_scope"}
    assert shallow["conclusion"] is shallow["conditions"] is None
    assert not _pack([_row(4, direction_id="unapproved"), _row(5, direction_id="unapproved")])["content"]


def test_reading_result_only_adds_grounded_conditions_missing_from_the_claim_and_proof():
    proof = "The test compared the prototype against the baseline and found 24% lower tail latency."
    scope_quote = "The experiment measured the same system under a mixed transactional workload."
    claim = "The prototype lowers tail latency. " * 40
    result = "The result applies under a mixed transactional workload."
    first = {**_row(1, excerpt=proof), "core_claim": claim, "core_result": result, "review_quotes": [scope_quote]}
    second = {**_row(2), "core_claim": claim, "core_result": result, "review_quotes": [scope_quote]}
    articles = json.loads(_pack([first, second])["content"])["articles"]
    assert [a["core_claim"] for a in articles] == [claim, claim]
    assert articles[0]["core_result"] == result
    assert "core_result" not in articles[1]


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


def test_only_shared_grounded_soft_rule_can_enter_same_confirmed_direction():
    a, b = _row(1, vote="high_value"), _row(2, vote="useful")
    batch = _pack([a, b, _row(3, vote="too_shallow", reason_code="missing_metrics", excerpt="")])
    valid = {"scope_id": 1, "evidence_ids": ["E1", "E2"], "criterion": "quantitative_comparison",
             "conditions": ["comparison_target", "evaluation_scope"]}

    def decode(rule, packed=batch):
        return SleepReview._decode(json.dumps({"rules": [rule]}), packed)

    applied, = decode(valid)
    assert (applied["polarity"], applied["direction_id"]) == ("prefer", "public-direction")
    assert "21%" not in applied["text"] and "22%" not in applied["text"]
    assert applied["feedback_ids"] == ["vote-1", "vote-2"]
    assert [ref["excerpt"] for ref in applied["evidence_refs"]] == [a["proof"], b["proof"]]
    assert [ref["material_revision"] for ref in applied["evidence_refs"]] == [3, 3]
    for changed in ({"scope_id": 2}, {"conditions": ["nonexistent"]}, {"evidence_ids": ["E1", "E1"]},
                    {"evidence_ids": ["E1", "E3"]}, {"evidence_ids": ["E1", "E9"]},
                    {"quotes": [a["proof"], "95% lower latency (not in article)"]}):
        assert not decode({**valid, **changed})
    assert not decode(valid, {**batch, "samples": {}})
    assert not _pack([a, {**b, "direction_id": "neighbor"}])["content"]
    assert not _pack([a, {**b, "proof": a["proof"]}])["content"]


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

    rule = dict(origin="sleep", polarity="prefer", criterion="quantitative_comparison",
                domain="网络与互连", direction_id="packet", feedback_ids=["a", "b"])
    item = dict(domain="网络与互连", confirmed_direction_id="packet", evidence_level="primary",
                grounded_quotes=["Prototype delivered 12% lower delay than the baseline."],
                depth=3, title="New unrelated implementation", summary="Measured comparison")
    on = prepare_taste_lookup({"editorial_rules": [rule, rule]})
    off = prepare_taste_lookup({})
    old, new = score_cluster_with_taste(item, off), score_cluster_with_taste(item, on)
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
    rule = {"origin":"sleep","polarity":"prefer","criterion":"quantitative_comparison",
            "domain":domain,"direction_id":"own","feedback_ids":["1","2"]}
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

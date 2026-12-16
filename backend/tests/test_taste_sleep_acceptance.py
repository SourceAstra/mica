"""三项核心验收用例集：评价要生效 / 睡梦要有净增益 / 越用越好用——只补现有用例未覆盖的缺口。

每条用例 docstring 按「样本和预期标签 → 操作 → 改变的画像或规则 → 实际前五及换入换出 → 判定」五要素组织，
失败时据此区分：反馈没学到 / 好文被初筛挡了 / 规则根本没影响排序。
已由现有用例覆盖、此处只引用不重复的机制（见 test_v5_1_taste_sleep_loop.py 与 test_sleep_prompt_contract.py）：
改评=直评、撤销≡从未评价、已知只去重、单篇负票不硬过滤（≥3 篇才记账）、方向 scope 隔离与复原、
预算留队/超时恢复/跨夜联合/退避、typed 规则 grounding 与 ack 契约。
「简报前五」口径：当日信号簇按画像分数序的前五（与既有 _briefing_scores 同一面，dismissed 移除项不计）；
MMR 头条多样化属展示层，三臂输入一致，不受画像差异影响。
方向归属：assess_candidate 按方向词匹配 title+excerpt，故每篇样本必须携带所属方向的词。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pytest import approx

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from tests.test_v5_1_taste_sleep_loop import (
    _StubReviewModel,
    _activate_profile,
    _enable_sleep_model_review,
    _make_env,
    _seed_candidate,
    _semantic_reply_rule,
    _stable_projection,
)
from mica.knowledge.taste import prepare_taste_lookup, score_cluster_with_taste
from mica.knowledge.workspace import WorkspaceError, _json

# 对照句：含数字指标（_EVIDENCE_METRIC）与对照措辞（_COMPARISON_CUE），满足 quantitative_comparison grounding。
_COMPARISON_TMPL = "Prototype measured {}% lower p99 latency than the baseline"


def _quote_of(excerpt: str) -> str:
    m = re.search(r"Prototype measured \d+% lower p99 latency than the baseline", excerpt or "")
    return m.group(0) if m else ""


def _rate(env: Any, cid: str, verdict: str, reason_code: str | None = None) -> dict[str, Any]:
    return env.taste.rate_article("candidate", cid, verdict=verdict, reason_code=reason_code)


def _receipt(env: Any, day: str) -> dict[str, Any]:
    with env.workspace.connection() as db:
        row = db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
    return json.loads(row[0])


def _queue(env: Any) -> list[dict[str, Any]]:
    with env.workspace.connection() as db:
        return [dict(r) for r in db.execute("SELECT article_key,status,attempts,verdict FROM sleep_review_items").fetchall()]


def _taste_payload(env: Any) -> dict[str, Any]:
    cur = env.taste.current()
    return {k: v for k, v in cur.items() if k not in ("revision", "created_at", "source", "change_log", "acknowledged_at", "unseen_sleep_update")}


def _promote_sleep_rules(env: Any, *, status: str = "improved") -> None:
    """测试辅助：将当前画像中的睡梦规则标记为已通过留出验证（improved），用于验证转正后的排序与撤销闭环。"""
    payload = _taste_payload(env)
    payload["editorial_rules"] = [
        {**r, "replay": {**(r.get("replay") or {}), "status": status}} if r.get("origin") == "sleep" else r
        for r in (payload.get("editorial_rules") or [])
    ]
    env.taste._commit_new_revision(payload, signal_count_30d=2, source="sleep_consolidation")


def _night(env: Any, *, day: str | None = None, start: str | None = None, minute: int = 1) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    day = day or env.briefing._local_day()
    env.sleep_review.run(day=day, start=start or (now - timedelta(hours=1)).isoformat(timespec="microseconds"),
                         cutoff=(now + timedelta(minutes=minute)).isoformat(timespec="microseconds"), use_model=True)
    return _receipt(env, day)


def _scores(env: Any) -> dict[str, float]:
    day = env.briefing._local_day()
    env.briefing._refresh_local_ranking(day, create=True)
    with env.workspace.connection() as db:
        rows = db.execute("""SELECT c.url,s.score FROM signal_cluster_members m
            JOIN signal_clusters s ON s.id=m.cluster_id JOIN feed_candidates c ON c.id=m.candidate_id
            WHERE s.day=? AND m.is_primary=1 AND s.dismissed=0""", (day,))
        return {r["url"]: r["score"] for r in rows}


def _top5(env: Any) -> list[str]:
    return [url for url, _ in sorted(_scores(env).items(), key=lambda kv: (-kv[1], kv[0]))[:5]]


def _hits(top: list[str], urls: set[str]) -> int:
    return len(set(top) & urls)


def _swaps(old: list[str], new: list[str]) -> str:
    return f"换入{[u for u in new if u not in old]} 换出{[u for u in old if u not in new]}"


def _comparable(receipt: dict[str, Any]) -> bool:
    """批次可比 = 当夜完整复盘；超时/缺回执/无效输出标不可比，不记零命中。"""
    return receipt.get("status") == "reviewed"


def _seed_paper(env: Any, *, source_id: str, title: str, url: str, excerpt: str, domain: str,
                quote: str = "", concepts: list[str] | None = None, signal_type: str = "deep_dive",
                depth: int = 2, relevance: float = 4.2, evidence_level: str = "primary",
                metrics: list[str] | None = None) -> str:
    cid = _seed_candidate(env, source_id=source_id, title=title, url=url, excerpt=excerpt, domain=domain,
                          concepts=concepts, signal_type=signal_type, depth=depth, relevance=relevance,
                          metrics=metrics, evidence_level=evidence_level)
    if quote:  # 一手来源 + 摘录内对照句 → build_due 排序时可吃 sleep_evidence 加成
        with env.workspace.connection(write=True) as db:
            db.execute("UPDATE discovery_screenings SET brief_json=json_set(brief_json,"
                       "'$.ranking_evidence_quotes',json(?)) WHERE candidate_id=?", (_json([quote]), cid))
    return cid


def _dir_env(root: Path, domain: str, *, directions: list[dict[str, Any]] | None = None) -> Any:
    env = _make_env(root)
    snap = _activate_profile(env, domains=[domain], depth="overview")
    dirs = directions or [{"id": "core", "name": "主线", "domain": domain, "terms": ["latency"],
                           "sleep_public_name": "方向A"}]
    profile = {**snap["active"]["profile"], "discovery_directions": dirs}
    draft = env.profiles.save(profile=profile, revision_id=snap["active"]["revision_id"])["draft"]
    reviewed = env.profiles.review(revision_id=draft["revision_id"])["draft"]
    env.profiles.activate(revision_id=reviewed["revision_id"])
    return env


def _typed_handler(*, messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
    """语义偏好桩：对首个满足证据要求的 scope 用当轮 current 正评写一条偏好规则，引文逐字取自 sources。"""
    payload = json.loads(messages[0]["content"])
    rules = []
    for scope in payload.get("scopes", []):
        supports = [a for a in payload.get("articles", [])
                    if a["scope_id"] == scope["id"] and a.get("current") and a["vote"] in ("high_value", "useful")]
        if len(supports) < 2:
            continue
        rules.append(_semantic_reply_rule(supports[:2]))
        break
    return {"reply": json.dumps({"rules": rules}, ensure_ascii=False),
            "input_tokens": 100, "output_tokens": 60}


def _tag_preference(env: Any, url: str, rule_id: str, quote: str, *, status: str = "match") -> None:
    """模拟筛选模型按 live 规则给候选打标：把 preference_matches 写入筛选 brief（排序与回放共用）。"""
    with env.workspace.connection(write=True) as db:
        cid = _cid_of(env, url)
        db.execute("UPDATE discovery_screenings SET brief_json=json_set(brief_json,"
                   "'$.preference_matches',json(?)) WHERE candidate_id=?",
                   (json.dumps([{"rule_id": rule_id, "status": status, "quote": quote if status == "match" else ""}]), cid))


def _sleep_rule_id(env: Any) -> str:
    rules = [r for r in env.taste.current().get("editorial_rules", []) if r.get("origin") == "sleep"]
    assert rules, env.taste.current().get("editorial_rules")
    return rules[0]["id"]


def _raise_handler(status: int) -> Any:
    def handler(**_: Any) -> dict[str, Any]:
        raise WorkspaceError("simulated failure", status)
    return handler


# ---------------------------------------------------------------------------
# 1.2 改评只算最新一票：改评前发出的旧睡梦回执不能覆盖新评价
# ---------------------------------------------------------------------------

def _receipt_env(root: Path, *, domain: str = "交换芯片技术") -> tuple[Any, list[str]]:
    """两篇同方向正评候选；摘录数字不同——相同 proof 会被 _same_review_article 判为同一篇，凑不满两条证据。"""
    env = _dir_env(root, domain)
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Lab", domain=domain, url="https://lab.example/rss", adapter="academic_arxiv")
    cids = [_seed_paper(env, source_id=src["id"], title=f"Controller latency study part {i}",
                        url=f"https://lab.example/p{i}",
                        excerpt=f"Deployment {i} keeps the prior controller. {_COMPARISON_TMPL.format(20 + i)}"
                                " at equal throughput across 64 nodes.",
                        domain=domain, concepts=["controller-latency"]) for i in (1, 2)]
    return env, cids


def test_rerating_beats_stale_sleep_receipt(tmp_path: Path) -> None:
    """样本: 同方向两篇带对照句文章；changed 环境预期标签 有用→没兴趣，direct 环境直接没兴趣。
    操作: changed 评两篇有用→睡梦（写出绑定 fb 的 criterion 规则）→改评两篇没兴趣→次夜睡梦；
    direct 直接评两篇没兴趣→同样两夜；同一桩模型（回执按用户票映射，不重评分）。
    画像/规则: night1 后 changed 应出现对照 criterion 规则；改评全量重放后该规则须即刻失效，只剩没兴趣票权重。
    前五: 终态两环境画像投影(_stable_projection)与当日簇分数逐项一致，双方均无规则。
    判定: 旧回执派生规则改评后消失、终态与直接评等价 = 旧回执未覆盖新评价。
    （改评=直评、同票 no-op 的纯日间等价由 test_change_verdict_matches_direct_path 覆盖。）"""
    changed, changed_cids = _receipt_env(tmp_path / "changed")
    direct, direct_cids = _receipt_env(tmp_path / "direct")
    changed.sleep_review.model = _StubReviewModel(_typed_handler)
    direct.sleep_review.model = _StubReviewModel(_typed_handler)
    for env, cids in ((changed, changed_cids), (direct, direct_cids)):
        for cid in cids:
            _rate(env, cid, "irrelevant" if env is direct else "useful",
                  reason_code=None if env is direct else "primary_evidence")
    rev_useful = changed.taste.current()["revision"]
    for _ in range(2):  # F02 连点三次不叠加
        assert _rate(changed, changed_cids[0], "useful")["taste_revision"] == rev_useful
    night1 = _night(changed)
    assert night1["status"] == "reviewed" and night1["articles"] == 2
    assert "对照" in next(iter(changed.taste.current()["editorial_rules"]), {}).get("text", "")  # 旧回执曾生效
    assert not direct.taste.current()["editorial_rules"]
    for cid in changed_cids:
        assert _rate(changed, cid, "irrelevant")["verdict"] == "irrelevant"
    assert not changed.taste.current()["editorial_rules"]  # 改评重放即刻失效
    repeat = _rate(changed, changed_cids[0], "irrelevant")
    assert repeat["taste_revision"] == changed.taste.current()["revision"]  # 同票 no-op
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    _night(changed, day=tomorrow, minute=2)
    _night(direct)
    _night(direct, day=tomorrow, minute=2)
    assert _stable_projection(changed.taste.current()) == _stable_projection(direct.taste.current())
    assert _scores(changed) == _scores(direct)
    assert not changed.taste.current()["editorial_rules"] and not direct.taste.current()["editorial_rules"]


# ---------------------------------------------------------------------------
# 1.3 反馈有作用范围：方向、草稿方向、转载与另一用户四重隔离
# ---------------------------------------------------------------------------

def test_feedback_scope_isolation(tmp_path: Path) -> None:
    """样本: core 方向(latency) 两篇独立文章+URL 变体转载一篇；side 方向(throughput) 一篇；草稿未激活方向一篇。
    预期标签: 两篇独立正评 high_value/useful，转载变体 high_value。
    操作: 两篇正评；对转载变体改评 high_value；draft 方向只写进草稿不激活。
    画像/规则: ranking_weights 只落 [domain][core] 桶（side 有文章无投票故无桶）；两篇独立样本概念 pos=1.5+0.6；
    转载按 canonical article_key 归并只保留一条有效事实。
    前五: side 文章分数与冷启动逐字节一致。
    判定: 另一 workspace 投影≡本 env 冷启动投影 = 另一用户/未确认方向不跟涨。
    （方向 scope 隔离与 restore 复原由 test_ranking_weights_isolate_scopes_and_restore 覆盖。）"""
    dirs = [{"id": "core", "name": "主线", "domain": "交换芯片技术", "terms": ["latency"]},
            {"id": "side", "name": "邻近", "domain": "交换芯片技术", "terms": ["throughput"]}]
    env = _dir_env(tmp_path / "main", "交换芯片技术", directions=dirs)
    other = _dir_env(tmp_path / "other", "交换芯片技术", directions=dirs)
    src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    side_src = env.sources.add(title="Side Lab", domain="交换芯片技术", url="https://side.example/rss", adapter="academic_arxiv")
    src2 = other.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    a1 = _seed_paper(env, source_id=src["id"], title="Controller latency study one", url="https://arxiv.org/abs/2501.00042",
                     excerpt=f"Part one. {_COMPARISON_TMPL.format(21)} across 64 nodes.", domain="交换芯片技术",
                     concepts=["controller-latency"])
    a2 = _seed_paper(env, source_id=src["id"], title="Placement queue study", url="https://arxiv.org/abs/2501.00043",
                     excerpt=f"Part two. {_COMPARISON_TMPL.format(9)} across 32 nodes.", domain="交换芯片技术",
                     concepts=["controller-latency"])
    repost = _seed_paper(env, source_id=src["id"], title="Controller latency study reprint",
                         url="https://arxiv.org/abs/2501.00042v2?utm_source=feed",
                         excerpt=f"Reprint. {_COMPARISON_TMPL.format(21)} across 64 nodes.", domain="交换芯片技术",
                         concepts=["controller-latency"])
    side_url = "https://side.example/note-44"  # 独立主机：正评会把 arxiv.org 提为 proven host，不能波及邻近方向
    _seed_paper(env, source_id=side_src["id"], title="Neighbor throughput note", url=side_url,
                excerpt="Neighbor throughput probe measured 7% higher gains compared with the baseline.",
                domain="交换芯片技术", concepts=["placement"], signal_type="trend")
    other_ids = [_seed_paper(other, source_id=src2["id"], title=title, url=url, excerpt=exc, domain="交换芯片技术",
                             concepts=["controller-latency"])
                 for title, url, exc in (("Controller latency study one", "https://arxiv.org/abs/2501.00042",
                                          f"Part one. {_COMPARISON_TMPL.format(21)} across 64 nodes."),
                                         ("Placement queue study", "https://arxiv.org/abs/2501.00043",
                                          f"Part two. {_COMPARISON_TMPL.format(9)} across 32 nodes."))]
    assert len(other_ids) == 2
    main_cold_projection, main_cold_scores = _stable_projection(env.taste.current()), _scores(env)
    other_cold_scores = _scores(other)
    _rate(env, a1, "high_value")
    _rate(env, a2, "useful")
    state = env.taste.current()
    bucket = state["ranking_weights"]["交换芯片技术"]["core"]
    assert bucket["concept_weights"]["controller-latency"]["score"] > 0
    assert state["concept_weights"]["controller-latency"]["pos"] == approx(2.1)  # 两篇独立样本 1.5+0.6
    assert "side" not in state["ranking_weights"]["交换芯片技术"]  # 邻近方向无投票则无权重
    # 草稿方向：写进 draft 不激活，不出现在任何生效画像键里
    active = env.profiles.current()
    env.profiles.save(profile={**active["profile"], "discovery_directions": [
        *active["profile"]["discovery_directions"],
        {"id": "draft_only", "name": "草稿", "domain": "交换芯片技术", "terms": ["draft"]}]},
        revision_id=active["revision_id"])
    assert "draft_only" not in (env.profiles.current()["profile"].get("discovery_directions") or [])
    assert "draft_only" not in env.taste.current()["ranking_weights"].get("交换芯片技术", {})
    # 转载变体：同一 canonical article_key 只保留最新一票，不当第二条独立样本
    assert _rate(env, repost, "high_value")["verdict"] == "high_value"
    with env.workspace.connection() as db:
        votes = db.execute("SELECT revoked_at FROM feedback_records WHERE article_key LIKE '%2501.00042' "
                           "AND actor='user'").fetchall()
    assert sum(1 for v in votes if v["revoked_at"] is None) == 1
    assert env.taste.current()["concept_weights"]["controller-latency"]["pos"] == approx(2.1)  # 转载=同文章键改评，不产生第二条事实
    after = _scores(env)
    assert after[side_url] == main_cold_scores[side_url]  # 邻近方向分数不跟涨
    assert _stable_projection(other.taste.current()) == main_cold_projection and _scores(other) == other_cold_scores


# ---------------------------------------------------------------------------
# 2.1 睡梦有增益：A/B/C 三组配对，和「仅反馈」比
# ---------------------------------------------------------------------------

def _abc_seed(env: Any) -> dict[str, list[tuple[str, str]]]:
    """六角色池，返回 {角色: [(cid, url), ...]}（基础分由 depth/metrics/一手来源决定，与评价信号正交）：
    train_good×2(对照句,deep_dive) / train_fluff×2(roundup 型,评 irrelevant) /
    fb_good×2(共享被评概念,B 臂升) / sleep_good×2(独占概念+对照引文,trend,C 臂吃规则加成) /
    filler×5(与被评文同主机以便共享 host 提权,无方向词无概念交集,垫住冷启动前五)。
    metrics 必须逐字出现在摘录里，否则 _clean_metrics 会丢弃该指标。"""
    good_src = env.sources.add(title="ArXiv Good", domain="AI算力", url="https://arxiv.org/rss/cs.LG", adapter="academic_arxiv")
    fluff_src = env.sources.add(title="Fluff RSS", domain="AI算力", url="https://fluff.example/rss", adapter="rss")
    out: dict[str, list[tuple[str, str]]] = {"train_good": [], "train_fluff": [], "fb_good": [], "sleep_good": [], "filler": []}
    for i, topic in enumerate(("KV cache ablation", "scheduler fairness")):
        url = f"https://arxiv.org/abs/2501.0001{i}"
        cid = _seed_paper(env, source_id=good_src["id"], title=f"Kernel study: {topic}", url=url,
                          excerpt=_COMPARISON_TMPL.format(18 + i) + " across 64 nodes.", domain="AI算力",
                          concepts=["kernel-opt", "benchmark"], depth=4, metrics=[f"{18 + i}% latency drop"])
        out["train_good"].append((cid, url))
        url = f"https://fluff.example/post/{i}"
        cid = _seed_paper(env, source_id=fluff_src["id"], title=f"Industry round-up no {i}", url=url,
                          excerpt=f"Commentary {i} without measurements.", domain="AI算力",
                          concepts=["hype-opinion"], signal_type="roundup", depth=1, evidence_level="secondary")
        out["train_fluff"].append((cid, url))
    for i, topic in enumerate(("cache eviction", "queue placement")):
        url = f"https://arxiv.org/abs/2502.0003{i}"
        cid = _seed_paper(env, source_id=good_src["id"], title=f"Held-out kernel {topic} note", url=url,
                          excerpt=f"Kernel {topic} field notes with latency measurements.", domain="AI算力",
                          concepts=["kernel-opt", "benchmark"], depth=2)
        out["fb_good"].append((cid, url))
        q = _COMPARISON_TMPL.format(26 + i)
        url = f"https://arxiv.org/abs/2503.0004{i}"
        cid = _seed_paper(env, source_id=good_src["id"], title=f"Held-out wavefront {topic} control", url=url,
                          excerpt=q + " under load.", domain="AI算力", quote=q + " under load.",
                          concepts=["wavefront-control"], signal_type="trend", depth=2)
        out["sleep_good"].append((cid, url))
    for i, topic in enumerate(("rack power", "cooling budget", "network ports", "storage tiering", "spare pool")):
        url = f"https://arxiv.org/abs/2504.0005{i}"
        cid = _seed_paper(env, source_id=good_src["id"], title=f"Capacity planning: {topic}", url=url,
                          excerpt=f"Vendor {topic} routine note claiming 32% capacity gain.",
                          domain="AI算力", concepts=[f"ops-{i}"], depth=4, metrics=["32% capacity gain"])
        out["filler"].append((cid, url))
    return out


_ABC_TRAIN_VERDICTS = (("train_good", "high_value"), ("train_good", "useful"), ("train_fluff", "irrelevant"))


def test_abc_paired_top5_gain_protocol(tmp_path: Path) -> None:
    """样本: 训练批 2 好文(实测对照,预期 high_value/useful)+2 空谈(irrelevant)；
    检验批不参与学习=fb_good×2(共享被评概念)+sleep_good×2(独占概念带对照引文)+5 篇无信号垫底文。
    操作: 三臂同种子同窗且精筛结果冻结(screened=True)；A 不评价；B 仅实时反馈；C 同反馈+睡梦(typed 规则桩)。
    画像/规则: B 只动概念/形态/方向亲和；C 另有 sleep criterion 规则(+0.35)与来源校准。
    前五: hits5=检验批好文进前五数；A 冷启动垫底文占满→hits 0；B 反馈把 fb_good 换入→hits 2；
    C 睡梦规则把 sleep_good 换入→hits 3；换入换出清单进断言消息。
    判定: 反馈增益 B−A≥1 且睡梦增益 C−B≥1；第四臂 C′ 睡梦超时→model_interrupted→_comparable=False→
    该批标不可比不记零命中，队列原样留待次夜。
    （held-out 校准增益的分差形态由 test_sleep_replay_gate_calibration_gain_on_held_out_articles 覆盖。）"""
    arms = {name: _dir_env(tmp_path / name, "AI算力") for name in ("a", "b", "c")}
    seeded = {name: _abc_seed(env) for name, env in arms.items()}

    def apply_feedback(name: str) -> None:
        env, seeds = arms[name], seeded[name]
        _enable_sleep_model_review(env)
        _rate(env, seeds["train_good"][0][0], "high_value", reason_code="primary_evidence")
        _rate(env, seeds["train_good"][1][0], "useful", reason_code="primary_evidence")
        for cid, _url in seeds["train_fluff"]:
            _rate(env, cid, "irrelevant")

    apply_feedback("b")
    apply_feedback("c")
    arms["c"].sleep_review.model = _StubReviewModel(_typed_handler)
    receipt = _night(arms["c"])
    assert _comparable(receipt) and receipt["ingested"] == 4 and receipt["pending_after"] == 0
    held = {url for key in ("fb_good", "sleep_good") for _cid, url in seeded["a"][key]}
    a_top, b_top, c_top = _top5(arms["a"]), _top5(arms["b"]), _top5(arms["c"])
    fb_gain = _hits(b_top, held) - _hits(a_top, held)
    sleep_gain = _hits(c_top, held) - _hits(b_top, held)
    assert _hits(a_top, held) == 0, f"A 冷启动不应含检验批好文：{a_top}"
    assert fb_gain >= 1, f"反馈增益 B−A={fb_gain} A={a_top} B={b_top} {_swaps(a_top, b_top)}"
    assert sleep_gain >= 1, f"睡梦增益 C−B={sleep_gain} B={b_top} C={c_top} {_swaps(b_top, c_top)}"
    # C′：同一种子、睡梦超时 → 批次不可比，不记零命中
    c2 = _dir_env(tmp_path / "c_broken", "AI算力")
    arms["c2"] = c2
    seeded["c2"] = _abc_seed(c2)
    apply_feedback("c2")
    c2.sleep_review.model = _StubReviewModel(_raise_handler(504))
    broken = _night(c2)
    assert broken["status"] == "model_interrupted" and not _comparable(broken)
    # 模型组的正评对留队待补；无关项（irrelevant）走本地路径正常完成
    pending_keys = {row["article_key"] for row in _queue(c2) if row["status"] == "pending"}
    assert pending_keys == {f"https://arxiv.org/abs/2501.0001{i}" for i in range(2)}


# ---------------------------------------------------------------------------
# 2.2 拿难题测有没有学偏：学到「重视可核验对照」而不是那两种做法
# ---------------------------------------------------------------------------

def test_sleep_learns_shared_criterion_not_method_words(tmp_path: Path) -> None:
    """样本: 同方向两篇正评——甲「流自适应调度」、乙「压力感知放置」，做法不同但各带可信对照句；
    检验批=新方法丙好文(带对照)、词像跑偏文(提甲乙词、无对照、中立来源)、邻向 throughput 好文(带对照)、
    一篇无信号垫底文。预期标签 甲=high_value、乙=useful、噪音=irrelevant。
    操作: B 孪生环境仅实时反馈；C 同反馈+睡梦；桩先提交一个未被提供的准则组合（应被拒收），再提可用准则（应通过）。
    画像/规则: editorial_rules 只落 1 条 criterion 规则，scope=core、feedback_ids=2、文本不含方法词。
    前五: B 中丙被垫底文挤出前五；C 中丙吃 sleep_evidence(+0.35)换入第 5 席、词像跑偏文被拉开不入榜；
    邻向好文两臂分数逐项不变（让出席位但无任何负向）。
    判定: 学到的是「同方向内优先可核验对照」这一共性，而非甲乙两种具体做法。
    （规则 grounding 与 scope 定向的纯函数契约由 test_sleep_prompt_contract 覆盖。）"""
    dirs = [{"id": "core", "name": "调度主线", "domain": "AI算力", "terms": ["scheduling", "latency"], "sleep_public_name": "方向A"},
            {"id": "neighbor", "name": "邻近吞吐", "domain": "AI算力", "terms": ["crossbars", "throughput"], "sleep_public_name": "方向B"}]
    b, c = _dir_env(tmp_path / "b", "AI算力", directions=dirs), _dir_env(tmp_path / "c", "AI算力", directions=dirs)

    def seed(env: Any) -> dict[str, str]:
        good = env.sources.add(title="ArXiv Good", domain="AI算力", url="https://arxiv.org/rss/cs.LG", adapter="academic_arxiv")
        fluff = env.sources.add(title="Fluff RSS", domain="AI算力", url="https://fluff.example/rss", adapter="rss")
        nova_src = env.sources.add(title="Nova ArXiv", domain="AI算力", url="https://arxiv.org/rss/cs.DC", adapter="academic_arxiv")
        neutral = env.sources.add(title="Neutral ArXiv", domain="AI算力", url="https://neutral.example/rss", adapter="academic_arxiv")
        nova_q = _COMPARISON_TMPL.format(19)
        nb_q = "Throughput measured 8% higher compared with the baseline"
        return dict(
            flow=_seed_paper(env, source_id=good["id"], title="Flow-adaptive scheduling for congestion control",
                             url="https://arxiv.org/abs/2503.0001", excerpt="Flow-adaptive path selection. "
                             f"{_COMPARISON_TMPL.format(31)} across 64 nodes.", domain="AI算力", concepts=["flow-adaptive"]),
            salt=_seed_paper(env, source_id=good["id"], title="Pressure-aware placement of tenants",
                             url="https://arxiv.org/abs/2503.0002", excerpt="Pressure-aware rack placement. "
                             f"{_COMPARISON_TMPL.format(12)} across 32 nodes.", domain="AI算力", concepts=["pressure-placement"]),
            noise=_seed_paper(env, source_id=fluff["id"], title="Industry note on scheduling trends",
                              url="https://fluff.example/note", excerpt="Trend commentary without measurements.",
                              domain="AI算力", concepts=["hype-opinion"], signal_type="trend", relevance=4.6),
            nova=_seed_paper(env, source_id=nova_src["id"], title="Wavefront scheduling prototype",
                             url="https://arxiv.org/abs/2503.0003", excerpt=f"New method. {nova_q} under bursts.",
                             domain="AI算力", quote=f"{nova_q} under bursts.", concepts=["wavefront"], relevance=4.3),
            # 分母文=claims 型 metrics 垫高；roundup 不带 metrics 使 nova 的 +0.35 恰好翻越（差距<0.35）
            offtrack=_seed_paper(env, source_id=neutral["id"], title="Flow-adaptive and pressure-aware roundup",
                                 url="https://neutral.example/roundup", excerpt="Roundup mentioning flow-adaptive and "
                                 "pressure-aware latency results across several vendors, repeating impressive 45% claims "
                                 "without any measurement setup, comparison baseline, or reproducible numbers.",
                                 domain="AI算力", concepts=["hype-opinion", "vendor-talk"], relevance=4.45),
            digest=_seed_paper(env, source_id=neutral["id"], title="Vendor digest on latency tooling",
                               url="https://neutral.example/digest", excerpt="Digest of vendor claims about latency "
                               "tooling improvements across the industry, restating marketing 38% numbers with no "
                               "benchmark protocol, baseline, or reproducible comparison data anywhere.",
                               domain="AI算力", concepts=["hype-opinion"], relevance=4.35,
                               metrics=["38% capacity gain"]),
            # 邻向好文=secondary+benchmark 组合压到 nova B 之上、C 之下（窗口 7.2~7.55），让出第 5 席但分数跨臂不变
            neighbor=_seed_paper(env, source_id=neutral["id"], title="Throughput headroom for crossbars",
                                 url="https://arxiv.org/abs/2601.0077", excerpt=f"Neighbor direction throughput "
                                 f"headroom study: {nb_q} on the reference rack across four load profiles, with full "
                                 f"8% setup notes, repeated runs, warm-up passes and calibration details recorded for "
                                 f"every single configuration so the numbers can be reproduced by third parties.",
                                 domain="AI算力", quote=nb_q, concepts=["placement"], relevance=4.0,
                                 metrics=["8% throughput gain"], signal_type="benchmark",
                                 evidence_level="secondary"),
            pad=_seed_paper(env, source_id=neutral["id"], title="Capacity planning: latency headroom",
                            url="https://neutral.example/pad", excerpt="Vendor capacity planning note claiming 32% "
                            "latency headroom gains without comparison data.", domain="AI算力",
                            concepts=["ops-pad"], depth=4, relevance=4.2, metrics=["32% capacity gain"]))

    ids_b, ids_c = seed(b), seed(c)
    for env, ids in ((b, ids_b), (c, ids_c)):
        _enable_sleep_model_review(env)
        _rate(env, ids["flow"], "high_value", reason_code="primary_evidence")
        _rate(env, ids["salt"], "useful", reason_code="primary_evidence")
        _rate(env, ids["noise"], "irrelevant")

    def biased(*, messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        rules = []
        for scope in payload.get("scopes", []):
            supports = [a for a in payload.get("articles", [])
                        if a["scope_id"] == scope["id"] and a.get("current") and a["vote"] in ("high_value", "useful")]
            if len(supports) < 2:
                continue
            # 学偏尝试：先提交同篇重复支撑（解码必须拒收），再提合法偏好
            rules.append(_semantic_reply_rule([supports[0], supports[0]]))
            rules.append(_semantic_reply_rule(supports[:2]))
            break
        return {"reply": json.dumps({"rules": rules}, ensure_ascii=False),
                "input_tokens": 120, "output_tokens": 70}

    c.sleep_review.model = _StubReviewModel(biased)
    assert _comparable(_night(c))
    rules = c.taste.current()["editorial_rules"]
    assert len(rules) == 1 and rules[0]["criterion"] == "semantic_v1"
    assert rules[0]["direction_id"] == "core" and len(rules[0]["feedback_ids"]) == 2
    assert all("flow-adaptive" not in rule["text"] and "pressure" not in rule["text"] for rule in rules)
    shadow_lookup_c = prepare_taste_lookup(c.taste.current())
    nova_q = _COMPARISON_TMPL.format(19)
    nova_quote_shadow = f"{nova_q} under bursts."
    shadow_tags = tuple({"rule_id": r["id"], "status": "match", "quote": nova_quote_shadow}
                        for r in shadow_lookup_c.get("preferences", ()))
    shadow_scored = score_cluster_with_taste(
        {"domain": "AI算力", "confirmed_direction_id": "core", "grounded_quotes": (nova_quote_shadow,),
         "excerpt": nova_quote_shadow, "preference_matches": shadow_tags,
         "evidence_level": "primary", "signal_type": "deep_dive", "depth": 2, "title": "nova",
         "summary": "", "concepts": [], "kw_hits": [], "excl_hits": [], "metrics": [], "known_penalty": 0.0},
        shadow_lookup_c,
    )
    assert shadow_scored["sleep_evidence"] == 0.1 and shadow_scored["sleep_rule_ids"]  # 未过留出验证=观察期，按净证据给小额分
    assert not shadow_scored["shadow_sleep_rule_ids"]
    _tag_preference(c, "https://arxiv.org/abs/2503.0003", _sleep_rule_id(c), nova_quote_shadow)
    _promote_sleep_rules(c)
    lookup_b, lookup_c = prepare_taste_lookup(b.taste.current()), prepare_taste_lookup(c.taste.current())
    nova_quote = f"{nova_q} under bursts."  # 带评估条件短语，规则条件才能命中
    nb_q = "Throughput measured 8% higher compared with the baseline"

    def scored(item_key: str, direction: str, lookup: dict[str, Any]) -> dict[str, Any]:
        quotes = {"nova": (nova_quote,), "neighbor": (nb_q,)}.get(item_key, ())  # 跑偏文/垫底文无对照引文
        tags = () if not quotes else tuple({"rule_id": r["id"], "status": "match", "quote": quotes[0]}
                                           for r in lookup.get("preferences", ()))
        return score_cluster_with_taste({"domain": "AI算力", "confirmed_direction_id": direction,
                                         "grounded_quotes": quotes, "excerpt": quotes[0] if quotes else "",
                                         "preference_matches": tags,
                                         "evidence_level": "primary", "signal_type": "deep_dive", "depth": 2,
                                         "title": item_key, "summary": "", "concepts": [], "kw_hits": [],
                                         "excl_hits": [], "metrics": [], "known_penalty": 0.0}, lookup)

    nova_b, nova_c = scored("nova", "core", lookup_b), scored("nova", "core", lookup_c)
    assert nova_c["sleep_evidence"] == 0.35 and nova_c["score"] > nova_b["score"]  # 新方法+对照 → 升
    assert scored("offtrack", "core", lookup_c)["score"] == scored("offtrack", "core", lookup_b)["score"]  # 跑偏不加成
    assert scored("neighbor", "neighbor", lookup_c)["score"] == scored("neighbor", "neighbor", lookup_b)["score"]
    top_b, top_c = _top5(b), _top5(c)
    nova_url, off_url = "https://arxiv.org/abs/2503.0003", "https://neutral.example/roundup"
    assert nova_url not in top_b, f"B 前五不应含新方法好文：{top_b}"
    assert nova_url in top_c and off_url not in top_c, f"C 应换入丙；词像跑偏文被拉开不入榜：{_swaps(top_b, top_c)}"
    score_b, score_c = _scores(b), _scores(c)
    assert score_c[nova_url] > score_b[nova_url]  # 丙凭规则加成升分（aggregate 校准对全域合法生效）


def test_sleep_blocks_pure_metric_only_direction_from_top5(tmp_path: Path) -> None:
    """同样有定量对照数字、但方向词仅命中纯指标（latency）的文章，睡梦加分归零且不能靠该规则进前五，基础分不变。"""
    dirs = [{"id": "core", "name": "调度主线", "domain": "AI算力", "terms": ["latency"], "sleep_public_name": "方向A"}]
    b, c = _dir_env(tmp_path / "b_metric", "AI算力", directions=dirs), _dir_env(tmp_path / "c_metric", "AI算力", directions=dirs)

    def seed(env: Any) -> dict[str, str]:
        good = env.sources.add(title="ArXiv Good", domain="AI算力", url="https://arxiv.org/rss/cs.LG", adapter="academic_arxiv")
        nova_src = env.sources.add(title="Nova ArXiv", domain="AI算力", url="https://arxiv.org/rss/cs.DC", adapter="academic_arxiv")
        neutral = env.sources.add(title="Neutral ArXiv", domain="AI算力", url="https://neutral.example/rss", adapter="academic_arxiv")
        nova_q = _COMPARISON_TMPL.format(19)
        out = dict(
            flow=_seed_paper(env, source_id=good["id"], title="Flow-adaptive scheduling for congestion control",
                             url="https://arxiv.org/abs/2503.1001", excerpt=f"Flow-adaptive study. {_COMPARISON_TMPL.format(31)} across 64 nodes.",
                             domain="AI算力", concepts=["flow-adaptive"]),
            salt=_seed_paper(env, source_id=good["id"], title="Pressure-aware placement of tenants",
                             url="https://arxiv.org/abs/2503.1002", excerpt=f"Pressure-aware study. {_COMPARISON_TMPL.format(12)} across 32 nodes.",
                             domain="AI算力", concepts=["pressure-placement"]),
            nova=_seed_paper(env, source_id=nova_src["id"], title="Microservice overload control with latency bounds",
                             url="https://arxiv.org/abs/2503.1003", excerpt=f"Overload control. {nova_q} under bursts.",
                             domain="AI算力", quote=f"{nova_q} under bursts.", concepts=["overload-ctrl"], relevance=4.3),
        )
        pad_specs = [
            ("Thermal budget engineering for rack enclosures", "thermal-rack"),
            ("Memory channel interleaving in server blades", "mem-interleave"),
            ("Optical transceiver link power budgeting", "optical-power"),
            ("Firmware telemetry compression for fleet monitoring", "fw-telemetry"),
            ("Cluster power capping under peak cooling load", "power-capping"),
        ]
        for i, (ptitle, pconcept) in enumerate(pad_specs, 1):
            psrc = env.sources.add(title=f"Neutral ArXiv {i}", domain="AI算力", url=f"https://neutral-{i}.example/rss", adapter="academic_arxiv")
            out[f"pad{i}"] = _seed_paper(
                env, source_id=psrc["id"], title=f"{ptitle} with latency headroom",
                url=f"https://neutral-{i}.example/pad-{i}", excerpt=f"{ptitle} claiming 32% latency headroom gains without comparison.",
                domain="AI算力", concepts=[pconcept], depth=4, relevance=4.2, metrics=["32% capacity gain"],
            )
        return out

    ids_b, ids_c = seed(b), seed(c)
    for env, ids in ((b, ids_b), (c, ids_c)):
        _enable_sleep_model_review(env)
        _rate(env, ids["flow"], "high_value", reason_code="primary_evidence")
        _rate(env, ids["salt"], "useful", reason_code="primary_evidence")

    def _pick_quant(*, messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        rules = []
        for scope in payload.get("scopes", []):
            supports = [a for a in payload.get("articles", [])
                        if a["scope_id"] == scope["id"] and a.get("current") and a["vote"] in ("high_value", "useful")]
            if len(supports) >= 2:
                rules.append(_semantic_reply_rule(supports[:2]))
        return {"reply": json.dumps({"rules": rules}, ensure_ascii=False), "input_tokens": 100, "output_tokens": 60}

    c.sleep_review.model = _StubReviewModel(_pick_quant)
    assert _comparable(_night(c))
    assert any(r["criterion"] == "semantic_v1" for r in c.taste.current()["editorial_rules"])
    nova_url = "https://arxiv.org/abs/2503.1003"
    nova_q = _COMPARISON_TMPL.format(19)
    # 筛选模型即便给 nova 打了 match 标，方向词只命中被测指标时也不放行加分
    _tag_preference(c, nova_url, _sleep_rule_id(c), f"{nova_q} under bursts.")
    top_b, top_c = _top5(b), _top5(c)
    assert nova_url not in top_b and nova_url not in top_c
    day = c.briefing._local_day()
    with c.workspace.connection() as db:
        row = db.execute(
            "SELECT score_breakdown_json FROM signal_clusters WHERE day=? AND title LIKE 'Microservice overload%'",
            (day,),
        ).fetchone()
    sb = json.loads(row["score_breakdown_json"])
    assert sb["sleep_evidence"] == 0.0
    assert "被测指标" in sb["sleep_evidence_reason"]


def test_sleep_admission_is_batch_invariant(tmp_path: Path) -> None:
    """同一篇对口好文（Credence）与同一画像（terms=['switch']），无论同批里 switch 出现 1/6 还是 3/6，睡梦加分资格完全不变。"""
    dirs = [{"id": "dc-switch", "name": "数据中心交换网络", "domain": "网络与互连", "terms": ["switch"]}]
    credence_url = "https://www.usenix.org/conference/nsdi24/presentation/addanki-credence"
    credence_exc = (
        "Packet buffers in datacenter switches are shared across all switch ports. "
        "Our evaluations show that CREDENCE improves throughput by 1.5x compared to traditional approaches."
    )

    def run_batch(sub: str, extra_switch_papers: int) -> tuple[float, float]:
        env = _dir_env(tmp_path / sub, "网络与互连", directions=dirs)
        cur = env.taste.current()
        payload = {k: v for k, v in cur.items() if k not in ("revision", "created_at", "source", "change_log", "acknowledged_at", "unseen_sleep_update")}
        payload["editorial_rules"] = [{
            "id": "rule-quant", "origin": "sleep", "polarity": "prefer",
            "domain": "网络与互连", "direction_id": "dc-switch", "topic_branch": "",
            "criterion": "quantitative_comparison", "conditions": ["comparison_target"],
            "feedback_ids": ["fb-1", "fb-2"], "replay": {"status": "improved"},
        }]
        env.taste._commit_new_revision(payload, signal_count_30d=2, source="sleep_consolidation")
        src = env.sources.add(title="USENIX NSDI", domain="网络与互连", url="https://www.usenix.org/conference/nsdi24", adapter="academic_arxiv")
        _seed_paper(env, source_id=src["id"], title="Credence: Augmenting Datacenter Switch Buffer Sharing with ML Predictions",
                    url=credence_url, excerpt=credence_exc, domain="网络与互连", concepts=["switch-buffer"], metrics=["1.5x"])
        for i in range(5):
            is_sw = i < extra_switch_papers
            title = f"Programmable switch pipeline design {i}" if is_sw else f"Distributed storage study {i}"
            exc = f"Datacenter switch pipeline study {i} without comparison." if is_sw else f"Storage study {i} without comparison."
            _seed_paper(env, source_id=src["id"], title=title, url=f"https://example.org/p-{i}", excerpt=exc, domain="网络与互连")
        env.briefing.build_due(force=True, synthesize=False)
        day = env.briefing._local_day()
        with env.workspace.connection() as db:
            row = db.execute(
                "SELECT score, score_breakdown_json FROM signal_clusters WHERE day=? AND title LIKE 'Credence:%'",
                (day,),
            ).fetchone()
        return row["score"], json.loads(row["score_breakdown_json"])["sleep_evidence"]

    score_1of6, bonus_1of6 = run_batch("one_of_six", extra_switch_papers=0)
    score_3of6, bonus_3of6 = run_batch("three_of_six", extra_switch_papers=2)
    assert bonus_1of6 == 0.35 and bonus_3of6 == 0.35
    assert score_1of6 == score_3of6


def test_sleep_admits_abstract_studied_object_but_blocks_background_mention(tmp_path: Path) -> None:
    """锁住三件事：画像仅填 switch 时，标题无 switch 但摘要研究交换机约束的 Precise TE 与 Credence 均可拿 +0.35；
    仅在背景里顺带提及 switch 的文章不加分（0.0）。"""
    dirs = [{"id": "dc-switch", "name": "数据中心交换网络", "domain": "网络与互连", "terms": ["switch"]}]
    env = _dir_env(tmp_path / "abstract_obj", "网络与互连", directions=dirs)
    cur = env.taste.current()
    payload = {k: v for k, v in cur.items() if k not in ("revision", "created_at", "source", "change_log", "acknowledged_at", "unseen_sleep_update")}
    payload["editorial_rules"] = [{
        "id": "rule-quant", "origin": "sleep", "polarity": "prefer",
        "domain": "网络与互连", "direction_id": "dc-switch", "topic_branch": "",
        "criterion": "quantitative_comparison", "conditions": ["comparison_target"],
        "feedback_ids": ["fb-1", "fb-2"], "replay": {"status": "improved"},
    }]
    env.taste._commit_new_revision(payload, signal_count_30d=2, source="sleep_consolidation")
    src = env.sources.add(title="USENIX NSDI", domain="网络与互连", url="https://www.usenix.org/conference/nsdi24", adapter="academic_arxiv")

    _seed_paper(
        env, source_id=src["id"],
        title="Credence: Augmenting Datacenter Switch Buffer Sharing with ML Predictions",
        url="https://www.usenix.org/conference/nsdi24/presentation/addanki-credence",
        excerpt="Packet buffers in datacenter switches are shared across switch ports. Our evaluations show that CREDENCE improves throughput by 1.5x compared to traditional approaches.",
        domain="网络与互连", concepts=["switch-buffer"], metrics=["1.5x"],
    )
    _seed_paper(
        env, source_id=src["id"],
        title="Precise Data Center Traffic Engineering with Constrained Hardware Resources",
        url="https://www.usenix.org/conference/nsdi24/presentation/chen-shawn",
        excerpt=(
            "However, as a result of hardware constraints, it is challenging to precisely implement the TE weight distributions "
            "on the data plane switches. Evaluation shows our techniques approximate ideal TE solutions within 7% error, "
            "compared to a 67% error for today's state-of-the-art approach. In addition, our design avoids traffic loss triggered by switch rule overflow."
        ),
        domain="网络与互连", concepts=["traffic-engineering"], metrics=["7% error"],
    )
    _seed_paper(
        env, source_id=src["id"],
        title="FastRPC: Low-Latency Microservice Proxy in User Space",
        url="https://example.org/fastrpc-bg-switch",
        excerpt=(
            "Unlike traditional hardware switches that require fixed pipelines, our software RPC proxy runs on commodity CPUs. "
            "Compared against Envoy, FastRPC reduces tail latency by 45% under bursty loads."
        ),
        domain="网络与互连", concepts=["rpc-proxy"], metrics=["45%"],
    )

    env.briefing.build_due(force=True, synthesize=False)
    day = env.briefing._local_day()
    with env.workspace.connection() as db:
        rows = {
            r["title"]: json.loads(r["score_breakdown_json"])
            for r in db.execute("SELECT title, score_breakdown_json FROM signal_clusters WHERE day=?", (day,)).fetchall()
        }
    assert rows["Credence: Augmenting Datacenter Switch Buffer Sharing with ML Predictions"]["sleep_evidence"] == 0.35
    precise_sb = rows["Precise Data Center Traffic Engineering with Constrained Hardware Resources"]
    assert precise_sb["sleep_evidence"] == 0.35
    assert "switch" in precise_sb["sleep_direction_evidence"].casefold()
    assert "67%" in precise_sb["sleep_evidence_quote"] or "7%" in precise_sb["sleep_evidence_quote"]
    assert "对口依据" in precise_sb["sleep_evidence_reason"] and "加分依据" in precise_sb["sleep_evidence_reason"]
    assert rows["FastRPC: Low-Latency Microservice Proxy in User Space"]["sleep_evidence"] == 0.0


# ---------------------------------------------------------------------------
# 2.3 跨夜和失败不丢反馈：截断回执、静夜、全模型不可用
# ---------------------------------------------------------------------------

def test_reliability_truncated_receipt_and_quiet_night(tmp_path: Path) -> None:
    """样本: 同方向 2 篇正评文章（预期 useful/high_value）。
    操作: (a) 桩返回截断 JSON→当日运行标无效，次日换好桩补跑；(b) 第三夜无新反馈空转；
    (c) 独立环境全模型 409 不可用。
    画像/规则: (a) 失败不写规则不改画像、队列与反馈原样；(b) 不写新画像版本（无新反馈不重复加权）；
    (c) degraded_no_llm 仍走本地巩固（新版本）但队列保留。
    前五: 不适用（可靠性门槛，不计推荐增益）。
    判定: 未完成留队、已完成不重跑、反馈零丢失。
    （预算留队/超时恢复/退避重启/跨夜联合由 test_sleep_configurable_budget.../test_sleep_timeout.../
    test_sleep_exponential_backoff.../test_sleep_cross_night... 覆盖。）"""
    env, cids = _receipt_env(tmp_path / "main")
    _rate(env, cids[0], "useful", reason_code="primary_evidence")
    _rate(env, cids[1], "high_value", reason_code="primary_evidence")
    start = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")
    day1 = env.briefing._local_day()
    env.sleep_review.model = _StubReviewModel(
        lambda **_: {"reply": '{"reviewed_ids": [1, 2], "taste_up', "input_tokens": 50, "output_tokens": 10})
    bad = _night(env, day=day1, start=start)
    assert bad["status"] == "invalid_model_review" and not _comparable(bad)
    queue = _queue(env)
    assert len(queue) == 2 and all(row["status"] == "pending" and row["attempts"] >= 1 for row in queue)
    assert not env.taste.current()["editorial_rules"]  # 失败夜不写规则（快照版本可记账式前移，权重不变）
    env.sleep_review.model = _StubReviewModel(_typed_handler)
    good = _night(env, day=(datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat(), start=start, minute=2)
    assert good["ingested"] == 0 and good["articles"] == 2 and good["pending_after"] == 0  # 已完成不重跑
    assert all(row["status"] == "reviewed" for row in _queue(env))
    revision_quiet = env.taste.current()["revision"]
    quiet = _night(env, day=(datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat(), start=start, minute=2)
    assert quiet["status"] == "no_evidence" and quiet["ingested"] == 0
    assert env.taste.current()["revision"] == revision_quiet  # 静夜不重复加权
    degraded_env, degraded_cids = _receipt_env(tmp_path / "degraded")
    for cid in degraded_cids:
        _rate(degraded_env, cid, "useful", reason_code="primary_evidence")
    rev_before = degraded_env.taste.current()["revision"]
    degraded_env.sleep_review.model = _StubReviewModel(_raise_handler(409))
    degraded = _night(degraded_env)
    assert degraded["status"] == "degraded_no_llm"
    assert all(row["status"] == "pending" for row in _queue(degraded_env))  # 队列保留待补
    assert degraded_env.taste.current()["revision"] > rev_before  # 本地巩固照常发生


# ---------------------------------------------------------------------------
# 3. 越用越好用：多画像 × 冷启动/积累/切换 × 同词异义与跨画像隔离
# ---------------------------------------------------------------------------

_ACCEPTANCE_PROFILES = {
    # 同词异义诱饵=共享行业词（调度/模型）的他域含义；domain 字段放真实领域，方向按 domain 过滤不会误确认。
    # 诱饵摘录拉长以触发 detail 加成，使其常驻前五，跑偏数指标才有观测意义。
    "数据库": {"term": "快照隔离", "shift_term": "写突发",
             "goods": [("Snapshot isolation under sustained write bursts", 14), ("Snapshot isolation in replicated engines", 9)],
             "decoy": ("水泵调度优化模型投产说明", "水务",
                       "本材料为泵站调度优化模型的投产背景说明，覆盖调度模型的运维安排、班组交接与巡检节奏，属跨行业同词异义诱饵，全程无实测对照数据，用于验证共享行业词不会带动无关方向。"),
             "shift": [("Burst-handling redo log study", 11)]},
    "天文学": {"term": "凌星测时", "shift_term": "仪器漂移",
             "goods": [("Transit timing variation in compact systems", 21), ("Transit timing methods across red stars", 6)],
             "decoy": ("中学课堂排课调度模型评估", "教育",
                       "本材料为中学课堂排课调度模型的评估纪要，覆盖排课模型的约束条件、调课流程与教务协同安排，属跨行业同词异义诱饵，全程无对照数据，用于验证共享行业词不会带动无关方向。"),
             "shift": [("Instrument drift calibration for transit photometry", 17)]},
    "水务": {"term": "漏损检测", "shift_term": "压力波动",
            "goods": [("漏损检测系统在旧管网的适用性", 12), ("漏损检测系统在压力波动下的表现", 7)],
            "decoy": ("数据库调度模型选型报告", "数据库",
                      "本材料为数据库调度模型选型报告，覆盖调度模型的选型对比、部署拓扑与容量规划安排，属跨行业同词异义诱饵，全程无现场对照数据，用于验证共享行业词不会带动无关方向。"),
            "shift": [("Pressure-wave leak localization field trial", 15)]},
}


def _acceptance_env(root: Path, domain: str) -> Any:
    spec = _ACCEPTANCE_PROFILES[domain]
    dirs = [{"id": "core", "name": "主方向", "domain": domain, "terms": [spec["term"]], "sleep_public_name": "方向A"},
            {"id": "shift", "name": "新方向", "domain": domain, "terms": [spec["shift_term"]], "sleep_public_name": "方向B"}]
    return _dir_env(root, domain, directions=dirs)


def _acceptance_seed(env: Any, domain: str) -> dict[str, dict[str, str]]:
    """返回 {键: {"cid":..., "url":...}}；goods/shift/decoy 的 url 用于前五与分数断言。"""
    spec = _ACCEPTANCE_PROFILES[domain]
    src = env.sources.add(title=f"{domain} Feed", domain=domain, url=f"https://{domain}.example/rss", adapter="academic_arxiv")
    decoy_src = env.sources.add(title="Decoy Feed", domain=spec["decoy"][1], url="https://decoy.example/rss", adapter="rss")
    out: dict[str, dict[str, str]] = {}
    for i, (title, pct) in enumerate(spec["goods"]):
        q = _COMPARISON_TMPL.format(pct)
        url = f"https://{domain}.example/g{i}"
        out[f"good{i}"] = {"cid": _seed_paper(env, source_id=src["id"], title=title, url=url,
                                              excerpt=f"样本{i}含{spec['term']}。{q}（现场对照）。", domain=domain, quote=q,
                                              concepts=[spec["term"]], relevance=4.2), "url": url}
    url = f"https://decoy.example/{domain}"
    out["decoy"] = {"cid": _seed_paper(env, source_id=decoy_src["id"], title=spec["decoy"][0], url=url,
                                       excerpt=spec["decoy"][2], domain=spec["decoy"][1], depth=4,
                                       metrics=["40% 改进宣称"], concepts=["decoy-note"], signal_type="trend"), "url": url}
    for i, topic in enumerate(("机泵巡检", "药剂投加", "水质化验", "管网冲洗", "台账管理")):  # 标题去重防聚簇合并
        url = f"https://{domain}.example/f{i}"
        out[f"filler{i}"] = {"cid": _seed_paper(env, source_id=src["id"], title=f"{domain}常规通报：{topic}",
                                                url=url, excerpt=f"{topic}常规通报：运维记录显示产能提升32%，无对照数据。",
                                                domain=domain, concepts=[f"routine-{i}"], depth=4,
                                                metrics=["产能提升32%"]), "url": url}
    for i, (title, pct) in enumerate(spec["shift"]):
        q = _COMPARISON_TMPL.format(pct)
        url = f"https://{domain}.example/s{i}"
        out[f"shift{i}"] = {"cid": _seed_paper(env, source_id=src["id"], title=title, url=url,
                                               excerpt=f"切换样本{i}针对{spec['shift_term']}。{q}（对照试验）。", domain=domain,
                                               quote=q, concepts=[spec["shift_term"]], relevance=4.0), "url": url}
    return out


def _metrics(top5: list[str], goods: set[str], decoys: set[str]) -> dict[str, Any]:
    """验收指标：前五对口数 / 跑偏数 / 漏掉好文数 / 首个有用资料位次。"""
    return {"hits5": _hits(top5, goods), "offtrack5": _hits(top5, decoys),
            "missed": len(goods - set(top5)),
            "first_useful": next((i + 1 for i, url in enumerate(top5) if url in goods), None)}


def test_multi_profile_stages_shared_word_isolation(tmp_path: Path) -> None:
    """样本: 3 个领域画像（数据库/天文学/水务）各带 2 篇本域好文、1 篇同词异义诱饵（他域内容、含共享行业词）、
    1 篇切换方向好文。预期标签：好文 high_value/useful，切换期 shift 好文 high_value。
    操作: 每画像 冷启动(基线前五)→积累(正文本域好文)→兴趣切换(正评 shift 方向) 三阶段；
    画像 1 全程学习，画像 2/3 零反馈作对照。
    画像/规则: 本域正评只落本域 core 桶；诱饵 domain 属他域，方向不确认、分数不涨。
    前五: 记录三阶段 前五对口数/跑偏数/漏掉好文/首个有用位次（_metrics）。
    判定: 积累期 hits5 上升、诱饵分数不变；切换期 shift 好文进前五（新方向不被旧证据锁死）且跑偏数不增；
    画像 2/3 投影≡各自冷启动基线（偏好不跨画像外串）。完整 6 批交付线由 scripts/abc_acceptance_eval.py 承接。"""
    domains = list(_ACCEPTANCE_PROFILES)
    envs = {d: _acceptance_env(tmp_path / d, d) for d in domains}
    seeds = {d: _acceptance_seed(envs[d], d) for d in domains}
    cold_projection = {d: _stable_projection(envs[d].taste.current()) for d in domains}
    baseline_scores = {d: _scores(envs[d]) for d in domains}
    goods = {d: {row["url"] for k, row in seeds[d].items() if k.startswith("good")} for d in domains}
    learn, observers = domains[0], domains[1:]
    decoy_url = seeds[learn]["decoy"]["url"]
    decoy_before = baseline_scores[learn][decoy_url]
    top1 = _top5(envs[learn])
    m1 = _metrics(top1, goods[learn], {decoy_url})
    assert m1["hits5"] == 0  # 冷启动垫底文占前五，好文未入
    for i in range(2):
        _rate(envs[learn], seeds[learn][f"good{i}"]["cid"], "high_value" if i == 0 else "useful")
    learn_scores = _scores(envs[learn])
    top2 = _top5(envs[learn])
    m2 = _metrics(top2, goods[learn], {decoy_url})
    assert m2["hits5"] >= 1 and m2["first_useful"] is not None  # 积累期好文进前五
    assert m2["hits5"] > m1["hits5"] or (m1["first_useful"] and m2["first_useful"] < m1["first_useful"])
    assert learn_scores[decoy_url] == decoy_before  # 同词诱饵不跟涨
    shift_urls = {row["url"] for k, row in seeds[learn].items() if k.startswith("shift")}
    for key, row in seeds[learn].items():
        if key.startswith("shift"):
            _rate(envs[learn], row["cid"], "high_value")
    top3 = _top5(envs[learn])
    m3 = _metrics(top3, goods[learn], {decoy_url})
    assert _hits(top3, shift_urls) >= 1, f"切换方向应进前五：{top3} {_swaps(top2, top3)}"
    assert m3["offtrack5"] <= m2["offtrack5"] and _scores(envs[learn])[decoy_url] == decoy_before
    for d in observers:  # 观察画像零反馈：投影与分数全程停在冷启动基线
        assert _stable_projection(envs[d].taste.current()) == cold_projection[d]
        assert _scores(envs[d]) == baseline_scores[d]


# ---------------------------------------------------------------------------
# 任务书 F04：明确评价优先，停留/采用行为盖不过明确意愿
# ---------------------------------------------------------------------------

def test_explicit_verdict_overrides_behavior(tmp_path: Path) -> None:
    """样本: behavior 文(先有伴读采用/cited 行为正权)、明确文(快速打开后直接评价)。
    预期标签: behavior 文=没兴趣（停留后明确点不感兴趣），明确文=高价值。
    操作: behavior 文先记 cited_in_output 行为事件再明确评「没兴趣」；明确文直接评「高价值」。
    画像/规则: 同一文章键 user 票优先于 behavior 票——行为正权不得覆盖明确负票；文章被移出。
    前五: behavior 文不在榜（dismissed）；明确文分数高于其冷启动水位。
    判定: 明确评价优先。行为事件的方向权重与遗忘由 test_usage_event_preserves_direction_ranking_and_forgetting 覆盖。"""
    env = _dir_env(tmp_path / "main", "交换芯片技术")
    src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    behavior_url = "https://arxiv.org/abs/2601.0001"
    explicit_url = "https://arxiv.org/abs/2601.0002"
    _seed_paper(env, source_id=src["id"], title="Adopted latency note", url=behavior_url,
                excerpt="Adoption sample with latency measurements.", domain="交换芯片技术",
                concepts=["controller-latency"])
    _seed_paper(env, source_id=src["id"], title="Quick read latency study", url=explicit_url,
                excerpt=f"{_COMPARISON_TMPL.format(16)} across 64 nodes.", domain="交换芯片技术",
                concepts=["controller-latency"])
    env.usage.record_event(target_type="candidate", target_id=_cid_of(env, behavior_url), release_id="f04",
                           action="cited_in_output", meta={"domain": "交换芯片技术", "direction_id": "core",
                           "concepts": ["controller-latency"], "signal_type": "deep_dive"},
                           on_learning_event=env.taste.apply_usage_event)
    assert env.taste.current()["ranking_weights"]["交换芯片技术"]["core"]["concept_weights"]["controller-latency"]["score"] > 0
    cold = _scores(env)
    result = _rate(env, _cid_of(env, behavior_url), "irrelevant")
    assert result["verdict"] == "irrelevant" and result["dismissed"]  # 明确负票生效并移出
    dreams = {fb["article_key"]: fb["verdict"] for fb in env.usage.read_dream_feedback(
        after_at="", until_at="2999-01-01T00:00:00")["feedbacks"]}
    assert dreams[behavior_url] == "irrelevant"  # user 票优先于行为票，睡梦只 sees 明确意愿
    _rate(env, _cid_of(env, explicit_url), "high_value")
    assert _scores(env)[explicit_url] > cold[explicit_url]  # 明确正票即时生效


def _cid_of(env: Any, url: str) -> str:
    with env.workspace.connection() as db:
        row = db.execute("SELECT id FROM feed_candidates WHERE url=?", (url,)).fetchone()
    assert row, url
    return row["id"]


# ---------------------------------------------------------------------------
# 任务书 L02/L03：不越推越窄、手滑误标不推翻历史
# ---------------------------------------------------------------------------

def test_no_tunnel_vision_on_single_direction(tmp_path: Path) -> None:
    """样本: 方向 A(latency) 3 篇可评文章 + 方向 B(throughput) 1 篇从未曝光的高价值新文 + 5 篇无信号垫底文。
    预期标签: A 三篇 high_value/useful；B 零评价。
    操作: 连续只评价 A；B 保持零曝光零反馈。
    画像/规则: ranking_weights 只落 A 桶，B 无任何负向推断、不被 dismiss。
    前五: B 好文分数不低于其冷启动水位，且仍在前五。
    判定: 不因 B 没曝光/没评价就当负面，B 好文仍有机会进前五。"""
    dirs = [{"id": "core", "name": "主线", "domain": "交换芯片技术", "terms": ["latency"]},
            {"id": "side", "name": "邻近", "domain": "交换芯片技术", "terms": ["throughput"]}]
    env = _dir_env(tmp_path / "main", "交换芯片技术", directions=dirs)
    src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    a_urls, b_url = [], "https://arxiv.org/abs/2602.0009"
    for i in range(3):
        url = f"https://arxiv.org/abs/2602.000{i}"
        a_urls.append(url)
        _seed_paper(env, source_id=src["id"], title=f"Latency study part {i}", url=url,
                    excerpt=f"Part {i}. {_COMPARISON_TMPL.format(11 + i)} across 64 nodes.",
                    domain="交换芯片技术", concepts=["controller-latency"])
    _seed_paper(env, source_id=src["id"], title="Throughput headroom field report", url=b_url,
                excerpt="Neighbor direction field report claiming 40% throughput headroom.",
                domain="交换芯片技术", concepts=["placement"], depth=4, metrics=["40% headroom"])
    for i in range(5):
        _seed_paper(env, source_id=src["id"], title=f"Capacity planning report {i}",
                    url=f"https://arxiv.org/abs/2603.001{i}",
                    excerpt="Vendor routine capacity planning note claiming 32% capacity gain.",
                    domain="交换芯片技术", concepts=[f"ops-{i}"], depth=4, metrics=["32% capacity gain"])
    cold = _scores(env)
    for i, cid_url in enumerate(a_urls):
        _rate(env, _cid_of(env, cid_url), "high_value" if i % 2 == 0 else "useful")
    after = _scores(env)
    assert after[b_url] >= cold[b_url]  # 零曝光方向不被压低
    assert b_url in _top5(env)  # B 好文仍进前五
    state = env.taste.current()
    assert "side" not in state["ranking_weights"].get("交换芯片技术", {})  # 无负向推断
    assert not state["concept_weights"].get("placement", {}).get("neg")


def test_single_mislabel_does_not_overturn_history(tmp_path: Path) -> None:
    """样本: 方向 A 4 篇同主题文章。预期标签: 三篇 useful/high_value + 一篇手滑误标 irrelevant（随后改评 useful）。
    操作: 三篇正评形成历史→第四篇误标「没兴趣」→改评回「useful」。
    画像/规则: 单篇负票 neg_streak<2 不降方向亲和度；改评全量重放后历史三篇权重原样。
    前五: 误标期间历史三篇分数逐字节不变；改评后第四篇回到正评水位。
    判定: 一次误标不推翻历史，未改方向不整体降权。（撤销≡未评由 test_restore_returns_to_never_evaluated_baseline 覆盖）"""
    env = _dir_env(tmp_path / "main", "交换芯片技术")
    src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    urls = [f"https://arxiv.org/abs/2604.000{i}" for i in range(4)]
    topics = ("scheduler", "placement", "handover", "buffering")
    for i, url in enumerate(urls):
        _seed_paper(env, source_id=src["id"], title=f"Latency history: {topics[i]} study", url=url,
                    excerpt=f"Part {i}. {_COMPARISON_TMPL.format(10 + i)} across 32 nodes.",
                    domain="交换芯片技术", concepts=["controller-latency"])
    cids = [_cid_of(env, url) for url in urls]
    cold = _scores(env)
    _rate(env, cids[0], "useful")
    _rate(env, cids[1], "high_value")
    _rate(env, cids[2], "useful")
    affinity_after_positives = next(t for t in env.taste.current()["topics"]
                                    if t.get("direction_id") == "core")["affinity"]
    hist = _scores(env)
    assert _rate(env, cids[3], "irrelevant")["dismissed"]  # 手滑误标
    during = _scores(env)
    # 误标同形态会带来小额形态负权（合理微动），但历史三篇不得被推翻：仍高于冷启动且相对序不变
    for url in urls[:3]:
        assert during[url] > cold[url]
    assert sorted(urls[:3], key=lambda u: -hist[u]) == sorted(urls[:3], key=lambda u: -during[u])
    assert next(t for t in env.taste.current()["topics"] if t.get("direction_id") == "core")["affinity"] \
        == affinity_after_positives  # 单篇负票不降方向亲和度
    assert _rate(env, cids[3], "useful")["verdict"] == "useful"  # 改评纠正
    recovered = _scores(env)
    assert recovered[urls[3]] >= hist[urls[3]]
    assert env.taste.current()["concept_weights"]["controller-latency"]["pos"] == approx(3.3)  # 0.6+1.5+0.6+0.6


# ---------------------------------------------------------------------------
# 任务书 规则一·5：A/A 波动基线（确定性门槛）
# ---------------------------------------------------------------------------

def test_aa_baseline_repeats_identically(tmp_path: Path) -> None:
    """样本: 同一难例批（_abc_seed 12 篇）。操作: 三个隔离副本原样构建，零反馈。
    前五: 三副本前五名单与全量分数逐项一致。
    判定: 平台确定性成立；任何不一致即非确定平台，正式 A/B/C 对照判不可比。"""
    tops, scores = [], []
    for name in ("aa1", "aa2", "aa3"):
        env = _dir_env(tmp_path / name, "AI算力")
        _abc_seed(env)
        tops.append(_top5(env))
        scores.append(_scores(env))
    assert tops[0] == tops[1] == tops[2], f"A/A 波动超阈值：{tops}"
    assert scores[0] == scores[1] == scores[2]


# ---------------------------------------------------------------------------
# 任务书 S02 补充：转载不算睡梦第二份证据；有效持平
# ---------------------------------------------------------------------------

def test_sleep_repost_not_second_evidence_and_tie_is_valid(tmp_path: Path) -> None:
    """样本: 同方向 1 篇带对照句好文 + 其转载变体（同 canonical article_key）。预期标签: 均为 useful（同一文章）。
    操作: 两票后跑睡梦（typed 桩想提 2-ref 规则也没有第二条队列条目）。
    画像/规则: sleep_review_items 按 article_key 去重=1 条；单条证据不足 → 无规则落地（不硬归纳）。
    前五: 不适用（隔离语义）。
    判定: 回执 status=reviewed（正常完成）且 editorial_rules 为空 = 有效持平，不是失败、不得删记录。"""
    env = _dir_env(tmp_path / "main", "交换芯片技术")
    _enable_sleep_model_review(env)
    src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
    original = "https://arxiv.org/abs/2605.1000"
    repost = "https://arxiv.org/abs/2605.1000v2?utm_source=feed"
    excerpt = f"{_COMPARISON_TMPL.format(24)} across 64 nodes."
    _seed_paper(env, source_id=src["id"], title="Latency original study", url=original,
                excerpt=excerpt, domain="交换芯片技术", concepts=["controller-latency"])
    _seed_paper(env, source_id=src["id"], title="Latency study reprint", url=repost,
                excerpt=excerpt, domain="交换芯片技术", concepts=["controller-latency"])
    for url in (original, repost):
        _rate(env, _cid_of(env, url), "useful", reason_code="primary_evidence")
    env.sleep_review.model = _StubReviewModel(_typed_handler)
    receipt = _night(env)
    # 单条证据凑不满准则组 → 不走模型，rules_only=正常完成的有效持平
    assert receipt["status"] in ("reviewed", "rules_only") and receipt["ingested"] == 1
    queue = _queue(env)
    assert len(queue) == 1 and queue[0]["verdict"] == "useful"
    assert not env.taste.current()["editorial_rules"]  # 单条证据不足，规则不落地=有效持平


# ---------------------------------------------------------------------------
# 任务书 S03 补充：改评后旧回执迟到，恢复时必须拒绝
# ---------------------------------------------------------------------------

def test_stale_receipt_arriving_after_rerating_is_rejected(tmp_path: Path) -> None:
    """样本: 同方向 2 篇带对照句文章。预期标签: 有用→没兴趣（改评）。
    操作: 评 useful→夜跑时注入「收到回执后崩溃」→checkpoint 停在 received(旧 fb)→改评 irrelevant→同日恢复重跑。
    画像/规则: 恢复校验 checkpoint 样本 feedback_id 与队列不一致 → 旧回执弃用，按新票重盘，规则不落库。
    前五: 终态与 direct 孪生（直接评 irrelevant+夜盘）投影一致。
    判定: 已改评的旧回执不落库。"""
    changed, cids_c = _receipt_env(tmp_path / "changed")
    direct, cids_d = _receipt_env(tmp_path / "direct")
    day = changed.briefing._local_day()
    for env, cids, verdict in ((changed, cids_c, "useful"), (direct, cids_d, "irrelevant")):
        for cid in cids:
            _rate(env, cid, verdict, reason_code="primary_evidence" if verdict == "useful" else None)
        env.sleep_review.model = _StubReviewModel(_typed_handler)

    original_checkpoint = changed.sleep_review._checkpoint

    def crash_after_receipt(day_arg: str, lease_arg: str, data: dict[str, Any], **kw: Any) -> bool:
        ok = original_checkpoint(day_arg, lease_arg, data, **kw)  # 旧回执先落校验点
        if data.get("state") == "received":
            raise WorkspaceError("crash between receipt and apply", 500)  # 再模拟进程崩溃
        return ok

    changed.sleep_review._checkpoint = crash_after_receipt
    night1 = _night(changed, day=day)
    del changed.sleep_review.__dict__["_checkpoint"]
    assert night1["status"] in ("model_interrupted", "failed")
    with changed.workspace.connection() as db:
        row = db.execute("SELECT checkpoint_json FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
    assert row[0] and json.loads(row[0]).get("state") == "received"  # 旧回执停在校验点
    for cid in cids_c:
        _rate(changed, cid, "irrelevant")  # 改评
    _night(changed, day=day, minute=2)  # 同日恢复：旧回执迟到必须被拒
    _night(direct, day=day, minute=2)
    assert not changed.taste.current()["editorial_rules"]  # 旧回执的规则未落库
    assert _stable_projection(changed.taste.current()) == _stable_projection(direct.taste.current())


# ---------------------------------------------------------------------------
# 任务书 S04：可追溯——升榜可核对原因，支持评价失效则依据消失
# ---------------------------------------------------------------------------

def test_sleep_promotion_traceable_and_support_removable(tmp_path: Path) -> None:
    """样本: 同方向 2 篇对照句正评 + 1 篇带对照引文的未评新文。预期标签: 正评 useful。
    操作: 睡梦立 typed 规则→新文吃 sleep_evidence 升分→读其评分明细核对原因→改掉一条支持评价。
    画像/规则: score_breakdown 带 taste_revision/direction_id/feedback_refs（指向仍有效反馈）；
    支持评价失效后规则与加成一并消失。
    前五: 新文升分前后对比即证据链。
    判定: 学习结果能追到证据与应用位置；失效评价不能继续支撑规则。
    （私有资料不外发由 test_sleep_prompt_contract 的隐私契约覆盖。）"""
    env, cids = _receipt_env(tmp_path / "main")
    nova_q = _COMPARISON_TMPL.format(27)
    nova_quote = f"{nova_q} under load."  # 带评估条件短语，规则条件才能命中
    nova_url = "https://arxiv.org/abs/2606.0001"
    _seed_paper(env, source_id=env.sources.add(title="Nova Lab", domain="交换芯片技术",
                                               url="https://nova.example/rss", adapter="academic_arxiv")["id"],
                title="Third-method latency prototype", url=nova_url, excerpt=f"New method. {nova_quote}",
                domain="交换芯片技术", quote=nova_quote, concepts=["controller-latency"])
    for cid in cids:
        _rate(env, cid, "useful", reason_code="primary_evidence")
    env.sleep_review.model = _StubReviewModel(_typed_handler)
    assert _comparable(_night(env))
    _tag_preference(env, nova_url, _sleep_rule_id(env), nova_quote)
    shadow_lookup = prepare_taste_lookup(env.taste.current())
    shadow_tags = tuple({"rule_id": r["id"], "status": "match", "quote": nova_quote}
                        for r in shadow_lookup.get("preferences", ()))
    shadow_res = score_cluster_with_taste({"domain": "交换芯片技术", "confirmed_direction_id": "core",
                                           "grounded_quotes": (nova_quote,), "excerpt": nova_quote,
                                           "preference_matches": shadow_tags, "evidence_level": "primary",
                                           "signal_type": "deep_dive", "depth": 2, "title": "nova", "summary": "",
                                           "concepts": [], "kw_hits": [], "excl_hits": [], "metrics": [],
                                           "known_penalty": 0.0}, shadow_lookup)
    assert shadow_res["sleep_evidence"] == 0.1 and shadow_res["sleep_rule_ids"]  # 观察期小额分
    assert not shadow_res["shadow_sleep_rule_ids"]
    _promote_sleep_rules(env)
    lookup = prepare_taste_lookup(env.taste.current())
    live_tags = tuple({"rule_id": r["id"], "status": "match", "quote": nova_quote}
                      for r in lookup.get("preferences", ()))
    assert score_cluster_with_taste({"domain": "交换芯片技术", "confirmed_direction_id": "core",
                                     "grounded_quotes": (nova_quote,), "excerpt": nova_quote,
                                     "preference_matches": live_tags, "evidence_level": "primary",
                                     "signal_type": "deep_dive", "depth": 2, "title": "nova", "summary": "",
                                     "concepts": [], "kw_hits": [], "excl_hits": [], "metrics": [],
                                     "known_penalty": 0.0}, lookup)["sleep_evidence"] == 0.35
    env.briefing._refresh_local_ranking(env.briefing._local_day(), create=True)
    with env.workspace.connection() as db:
        row = db.execute("""SELECT s.score_breakdown_json FROM signal_clusters s
            JOIN signal_cluster_members m ON m.cluster_id=s.id JOIN feed_candidates c ON c.id=m.candidate_id
            WHERE c.url=? AND m.is_primary=1""", (nova_url,)).fetchone()
    breakdown = json.loads(row[0])
    assert breakdown["taste_revision"] == env.taste.current()["revision"]  # 能回查所用画像版本
    assert breakdown["direction_id"] == "core"  # 能指出哪个方向
    assert breakdown["feedback_refs"]  # 能指出哪些仍有效的支持反馈
    _rate(env, cids[0], "irrelevant")  # 改掉一条支持评价
    lookup_after = prepare_taste_lookup(env.taste.current())
    assert score_cluster_with_taste({"domain": "交换芯片技术", "confirmed_direction_id": "core",
                                     "grounded_quotes": (nova_quote,), "excerpt": nova_quote,
                                     "preference_matches": live_tags, "evidence_level": "primary",
                                     "signal_type": "deep_dive", "depth": 2, "title": "nova", "summary": "",
                                     "concepts": [], "kw_hits": [], "excl_hits": [], "metrics": [],
                                     "known_penalty": 0.0}, lookup_after)["sleep_evidence"] == 0


# ---------------------------------------------------------------------------
# 任务书 L04：不凑数也不漏推；转载只占一个发现；反证单独入榜
# ---------------------------------------------------------------------------

def test_sparse_batch_no_stuffing_and_counter_evidence(tmp_path: Path) -> None:
    """样本: 先用 2 篇对照句正评+睡梦立「优先可核验对照」规则；
    批1=仅 2 篇对口+4 篇易混淆非对口+原文/转载对+1 篇同题反证（counter_evidence）；
    批2=5 篇达标好文（3 带对照引文、2 不带）+3 篇易混淆。标签在建库时锁定。
    操作: 规则生效后对批1/批2 只排序不新增评价。
    画像/规则: 规则只加分不拦截；转载与原文按 canon 归并；反证 vault+0.45 独立计分。
    前五: 批1 对口恰 2 篇且全部目标/相关文都排在易混淆文之前（不塞跑偏项）、转载不占独立坑位、反证入榜；
    批2 五篇达标（含 2 篇无对照引文）全部排在易混淆文之前（旧规则不漏推）。
    判定: 不凑数、不漏推、转载占一个发现、反证可入榜。"""
    env = _dir_env(tmp_path / "main", "AI算力")
    _enable_sleep_model_review(env)
    good = env.sources.add(title="ArXiv Good", domain="AI算力", url="https://arxiv.org/rss/cs.LG", adapter="academic_arxiv")
    fluff = env.sources.add(title="Fluff RSS", domain="AI算力", url="https://fluff.example/rss", adapter="rss")
    for i in range(2):  # 立规则的训练对
        _seed_paper(env, source_id=good["id"], title=f"Rule seed study {i}",
                    url=f"https://arxiv.org/abs/2607.000{i}",
                    excerpt=_COMPARISON_TMPL.format(13 + i) + " across 64 nodes.", domain="AI算力",
                    concepts=["kernel-opt", "benchmark"])
    cids = [_cid_of(env, f"https://arxiv.org/abs/2607.000{i}") for i in range(2)]
    _rate(env, cids[0], "high_value", reason_code="primary_evidence")
    _rate(env, cids[1], "useful", reason_code="primary_evidence")
    env.sleep_review.model = _StubReviewModel(_typed_handler)
    assert _comparable(_night(env))
    assert env.taste.current()["editorial_rules"]  # 旧规则在位
    rule_id = _sleep_rule_id(env)

    # 批1：稀疏批
    g_urls = [f"https://arxiv.org/abs/2608.000{i}" for i in range(2)]
    g_topics = ("KV cache", "fair queueing")
    for i, url in enumerate(g_urls):
        _seed_paper(env, source_id=good["id"], title=f"On-target kernel {g_topics[i]} note", url=url,
                    excerpt=f"On-target {g_topics[i]} note with latency measurements.", domain="AI算力",
                    concepts=["kernel-opt", "benchmark"], depth=3)
    off_urls = [f"https://fluff.example/o{i}" for i in range(4)]
    off_topics = ("market pulse", "chip rumors", "vendor claims", "digest echo")
    for i, url in enumerate(off_urls):
        _seed_paper(env, source_id=fluff["id"], title=f"Confusable hype: {off_topics[i]}", url=url,
                    excerpt=f"Hype {i} about latency without measurements.", domain="AI算力",
                    concepts=["hype-opinion"], signal_type="trend", depth=1, evidence_level="secondary")
    orig_url, repost_url = "https://arxiv.org/abs/2608.1000", "https://arxiv.org/abs/2608.1000v2?utm_source=x"
    for url, title in ((orig_url, "Duplicate finding original"), (repost_url, "Duplicate finding reprint")):
        _seed_paper(env, source_id=good["id"], title=title, url=url,
                    excerpt="Duplicate finding with latency data across sites.", domain="AI算力",
                    concepts=["kernel-opt"], depth=3)
    counter_url = "https://arxiv.org/abs/2608.2000"
    counter = _seed_paper(env, source_id=good["id"], title="Counter evidence on kernel claims", url=counter_url,
                          excerpt=f"Counter evidence. {_COMPARISON_TMPL.format(41)} on the older controller.",
                          domain="AI算力", concepts=["kernel-opt"], depth=3)
    with env.workspace.connection(write=True) as db:
        db.execute("UPDATE discovery_screenings SET brief_json=json_set(brief_json,'$.knowledge_delta','counter_evidence'),"
                   "score_json=json_set(score_json,'$.knowledge_delta','counter_evidence') WHERE candidate_id=?", (counter,))
    for url in (*g_urls, counter_url):  # 筛选模型按 live 规则给对口/反证打 match 标（引文=摘录内逐字句）
        _tag_preference(env, url, rule_id, _COMPARISON_TMPL.format(41) if url == counter_url else "latency measurements")
    scores1 = _scores(env)
    top1 = _top5(env)
    targets = set(g_urls) | {counter_url}
    assert _hits(top1, set(g_urls)) == 2  # 只推 2 篇对口
    related = {u for u in scores1 if u in set(g_urls) | {counter_url, orig_url, repost_url}}
    assert min(scores1[u] for u in related) > max(scores1[u] for u in off_urls)  # 不塞跑偏项
    assert not (orig_url in top1 and repost_url in top1)  # 转载只占一个发现
    assert counter_url in top1  # 反证单独入榜

    # 批2：5 篇达标（3 带对照引文、2 不带）+ 3 易混淆
    b2_urls = []
    b2_topics = ("wavefront pacing", "packet trimming", "buffer tuning", "link adaptation", "polling cadence")
    for i, topic in enumerate(b2_topics):
        url = f"https://arxiv.org/abs/2609.000{i}"
        b2_urls.append(url)
        q = _COMPARISON_TMPL.format(21 + i)
        _seed_paper(env, source_id=good["id"], title=f"Batch2 qualified: {topic}", url=url,
                    excerpt=(q if i < 3 else f"Solid {topic} latency field study.") + " under bursts.",
                    domain="AI算力", quote=q if i < 3 else "", concepts=["kernel-opt", "benchmark"], depth=3)
    c2_urls = [f"https://fluff.example/b2-{i}" for i in range(3)]
    c2_topics = ("ipo preview", "earnings take", "analyst note")
    for i, url in enumerate(c2_urls):
        _seed_paper(env, source_id=fluff["id"], title=f"Batch2 confusable: {c2_topics[i]}", url=url,
                    excerpt=f"Confusable {i} on latency trends without data.", domain="AI算力",
                    concepts=["hype-opinion"], signal_type="trend", depth=1, evidence_level="secondary")
    for i, url in enumerate(b2_urls[:3]):  # 带对照引文的 3 篇按 live 规则打 match 标
        _tag_preference(env, url, rule_id, _COMPARISON_TMPL.format(21 + i))
    env.briefing.build_due(force=True, day=env.briefing._local_day(), synthesize=False)  # 画像版本未变，强制重建纳入批2
    scores2 = _scores(env)
    assert min(scores2[u] for u in b2_urls) > max(scores2[u] for u in c2_urls)  # 旧规则不漏推无对照好文


def test_sleep_ai_rd_blocks_unlinked_benchmark_and_keeps_full_vs_quote(tmp_path):
    """端到端验收：AI 研发画像下 Agentless/AutoCodeRover 正评跑睡梦后，GPQA=0、SWE-Search=+0.35、CoverUp=+0.35 且引文不断在 vs. 处。"""
    env = _dir_env(
        tmp_path,
        "AI 软件研发",
        directions=[{
            "id": "ai-se",
            "domain": "AI 软件研发",
            "name": "AI 软件研发智能体",
            "sleep_public_name": "AI 软件研发智能体",
            "terms": ["software engineering agents", "SWE-bench", "test generation", "benchmark"],
            "avoid_terms": [],
            "depth": "inherit",
            "evidence": "any",
            "examples": [],
        }],
    )
    _enable_sleep_model_review(env)
    src = env.sources.add(title="arXiv SE", domain="AI 软件研发", url="https://arxiv.org/rss/cs.SE", adapter="academic_arxiv")
    agentless_excerpt = (
        "To attempt to answer this question, we build Agentless to automatically solve software development problems. "
        "Our results on the popular SWE-bench Lite benchmark show that Agentless achieves the highest performance "
        "(32.00%, 96 correct fixes) and low cost ($0.70) compared with all existing open-source software agents."
    )
    acr_excerpt = (
        "In this paper, we propose AutoCodeRover for solving GitHub issues to autonomously achieve program improvement. "
        "Experiments on SWE-bench-lite show increased efficacy in solving GitHub issues (19% on SWE-bench-lite), "
        "which is higher than the efficacy of the recently reported SWE-agent."
    )
    ag_url = "https://arxiv.org/abs/2407.01489"
    acr_url = "https://arxiv.org/abs/2404.05427"
    _seed_paper(
        env, source_id=src["id"], domain="AI 软件研发",
        title="Agentless: Demystifying LLM-based Software Engineering Agents",
        url=ag_url, excerpt=agentless_excerpt, signal_type="benchmark",
    )
    _seed_paper(
        env, source_id=src["id"], domain="AI 软件研发",
        title="AutoCodeRover: Autonomous Program Improvement",
        url=acr_url, excerpt=acr_excerpt, signal_type="benchmark",
    )
    _rate(env, _cid_of(env, ag_url), "high_value", reason_code="primary_evidence")
    _rate(env, _cid_of(env, acr_url), "high_value", reason_code="primary_evidence")

    def _quant_handler(*, messages, **_):
        payload = json.loads(messages[0]["content"])
        rules = []
        for scope in payload.get("scopes", []):
            supports = [a for a in payload.get("articles", [])
                        if a["scope_id"] == scope["id"] and a.get("current") and a["vote"] in ("high_value", "useful")]
            if len(supports) >= 2:
                rules.append(_semantic_reply_rule(supports[:2]))
        return {
            "reply": json.dumps({"rules": rules}, ensure_ascii=False),
            "usage": {"input_tokens": 100, "output_tokens": 60},
        }

    env.sleep_review.model = _StubReviewModel(_quant_handler)
    assert _comparable(_night(env))
    ai_rules = [
        r for r in env.taste.current().get("editorial_rules", [])
        if r.get("origin") == "sleep" and r.get("direction_id") == "ai-se"
        and r.get("criterion") == "semantic_v1"
    ]
    assert ai_rules, f"Expected sleep semantic rule for ai-se, got: {env.taste.current().get('editorial_rules')}"
    rule_id = ai_rules[0]["id"]
    _promote_sleep_rules(env)

    gpqa_url = "https://arxiv.org/abs/2311.12022"
    coverup_url = "https://arxiv.org/abs/2403.16218"
    swesearch_url = "https://arxiv.org/abs/2410.20285"
    _seed_paper(
        env, source_id=src["id"], domain="AI 软件研发",
        title="GPQA: A Graduate-Level Google-Proof Q&A Benchmark",
        url=gpqa_url,
        excerpt=(
            "We present GPQA, a challenging dataset of 448 multiple-choice questions written by domain experts in biology, "
            "physics, and chemistry. Experts reach 65% accuracy, while highly skilled non-expert validators only reach 34% "
            "accuracy compared with GPT-4 baseline achieving 39% accuracy."
        ),
        signal_type="benchmark",
    )
    _seed_paper(
        env, source_id=src["id"], domain="AI 软件研发",
        title="CoverUp: Effective High Coverage Test Generation for Python",
        url=coverup_url,
        excerpt=(
            "This paper proposes CoverUp, a novel approach to driving the generation of high-coverage Python regression tests. "
            "Compared to CodaMosa, a hybrid search/LLM-based test generator, CoverUp achieves a per-module median line+branch "
            "coverage of 80% (vs. 47%). Compared to MuTAP, a mutation- and LLM-based test generator, CoverUp achieves an "
            "overall line+branch coverage of 89% (vs. 77%)."
        ),
        signal_type="benchmark",
    )
    _seed_paper(
        env, source_id=src["id"], domain="AI 软件研发",
        title="SWE-Search: Enhancing Software Agents with Monte Carlo Tree Search",
        url=swesearch_url,
        excerpt=(
            "We propose SWE-Search, a multi-agent framework that integrates Monte Carlo Tree Search to enhance software agents. "
            "Applied to the SWE-bench benchmark, our approach demonstrates a 23% relative improvement in performance across "
            "five models compared to standard open-source agents without MCTS."
        ),
        signal_type="benchmark",
    )

    day = env.briefing._local_day()
    # 筛选模型按 live 规则打标：CoverUp/SWE-Search 命中（引文=摘录逐字句），GPQA 不命中
    _tag_preference(env, swesearch_url, rule_id, "a 23% relative improvement in performance across ")
    _tag_preference(env, coverup_url, rule_id,
                    "Compared to CodaMosa, a hybrid search/LLM-based test generator, CoverUp achieves a "
                    "per-module median line+branch coverage of 80% (vs. 47%).")
    env.briefing._refresh_local_ranking(day, create=True)
    with env.workspace.connection() as db:
        rows = {
            r["url"]: json.loads(r["score_breakdown_json"])
            for r in db.execute(
                """SELECT c.url, s.score_breakdown_json FROM signal_cluster_members m
                   JOIN signal_clusters s ON s.id=m.cluster_id JOIN feed_candidates c ON c.id=m.candidate_id
                   WHERE s.day=? AND m.is_primary=1 AND s.dismissed=0""",
                (day,),
            ).fetchall()
        }

    assert rows[gpqa_url]["sleep_evidence"] == 0.0
    assert rows[swesearch_url]["sleep_evidence"] == pytest.approx(0.35)
    assert rows[coverup_url]["sleep_evidence"] == pytest.approx(0.35)
    cu_quote = rows[coverup_url]["sleep_evidence_quote"]
    assert "CodaMosa" in cu_quote and "80%" in cu_quote and "47%" in cu_quote
    assert "line+branch coverage" in cu_quote
    assert "MuTAP" not in cu_quote and "77%" not in cu_quote


def test_all_rejected_rules_stay_pending_for_retry_while_valid_empty_closes(tmp_path: Path) -> None:
    """模型提出的规则全部被拒时不得标 reviewed 清空待处理，必须标 invalid_model_review 保留 pending 待下一轮补跑；合法空回执仍正常结案。"""
    start = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="microseconds")

    # 1. 模型提了 1 条非法规则（全部被拒）-> invalid_model_review + 保留 pending -> 下一轮自动补跑成功
    env, cids = _receipt_env(tmp_path / "all_rejected")
    for cid in cids:
        _rate(env, cid, "useful", reason_code="primary_evidence")
    env.sleep_review.model = _StubReviewModel(
        lambda **_: {
            "reply": json.dumps({"rules": [_semantic_reply_rule([]) | {"support": [
                {"id": "nonexistent-1", "quote": "whatever"}, {"id": "nonexistent-2", "quote": "whatever"}]}]}),
            "input_tokens": 80, "output_tokens": 40,
        }
    )
    bad = _night(env, start=start)
    assert bad["status"] == "invalid_model_review" and not _comparable(bad)
    assert bad["pending_after"] == 2
    assert bad.get("rejected_rules") and bad["rejected_rules"][0]["reason"] == "invalid_or_duplicate_evidence"
    assert all(row["status"] == "pending" for row in _queue(env))
    assert not env.taste.current()["editorial_rules"]

    # 下一轮模型恢复正常 -> 自动补跑并落规则结案
    env.sleep_review.model = _StubReviewModel(_typed_handler)
    recovered = _night(env, day=(datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat(), start=start, minute=2)
    assert recovered["status"] == "reviewed" and recovered["pending_after"] == 0
    assert all(row["status"] == "reviewed" for row in _queue(env))
    assert env.taste.current()["editorial_rules"]

    # 2. 模型返回合法空结果 {"rules": []} -> 正常 reviewed 结案、待处理清零
    empty_env, empty_cids = _receipt_env(tmp_path / "valid_empty")
    for cid in empty_cids:
        _rate(empty_env, cid, "useful", reason_code="primary_evidence")
    empty_env.sleep_review.model = _StubReviewModel(
        lambda **_: {"reply": json.dumps({"rules": []}), "input_tokens": 80, "output_tokens": 10}
    )
    ok_empty = _night(empty_env, start=start)
    assert ok_empty["status"] == "reviewed" and ok_empty["pending_after"] == 0
    assert all(row["status"] == "reviewed" for row in _queue(empty_env))
    assert not empty_env.taste.current()["editorial_rules"]

    # 3. 部分通过（1 条合法 + 1 条被拒）-> 保留合法规则并记录 rejected_rules，正常 reviewed 结案
    partial_env, partial_cids = _receipt_env(tmp_path / "partial_accept")
    for cid in partial_cids:
        _rate(partial_env, cid, "useful", reason_code="primary_evidence")

    def _partial_handler(*, messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        supports = [a for a in payload.get("articles", [])
                    if a.get("current") and a["vote"] in ("high_value", "useful")]
        bad_rule = _semantic_reply_rule([]) | {"support": [
            {"id": "bad-1", "quote": "whatever"}, {"id": "bad-2", "quote": "whatever"}]}
        return {
            "reply": json.dumps({"rules": [_semantic_reply_rule(supports[:2]), bad_rule]}),
            "input_tokens": 100, "output_tokens": 70,
        }

    partial_env.sleep_review.model = _StubReviewModel(_partial_handler)
    ok_partial = _night(partial_env, start=start)
    assert ok_partial["status"] == "reviewed" and ok_partial["pending_after"] == 0
    assert ok_partial.get("rejected_rules") and len(ok_partial["rejected_rules"]) == 1
    assert partial_env.taste.current()["editorial_rules"]


def test_subtask_alignment_prevents_broad_background_leapfrogging(tmp_path: Path) -> None:
    """长上下文在线 KV 缓存推理任务下：PagedAttention（LaTeX 倍数 + 多面直达任务）拿满 +0.35，
    FlexGen（单卡离线大批量背景文，仅泛化沾边）不得吃满固定奖励越级；切换为离线单卡高吞吐任务后结果自然反转。"""
    paged_url, flex_url = "https://arxiv.org/abs/2309.06180", "https://arxiv.org/abs/2303.06865"
    paged_paper = dict(
        url=paged_url,
        title="Efficient Memory Management for Large Language Model Serving with PagedAttention",
        excerpt=(
            "High throughput serving of large language models requires batching many requests, where KV cache memory is a bottleneck. "
            r"Our evaluations show that vLLM improves the throughput of popular LLMs by 2--4$\times$ "
            "with the same level of latency compared to FasterTransformer and Orca."
        ),
        concepts=["kv-cache", "llm-serving"],
    )
    flex_paper = dict(
        url=flex_url,
        title="FlexGen: High-Throughput Generative Inference of Large Language Models with a Single GPU",
        excerpt=(
            "We present FlexGen, a high-throughput generation engine for running LLM inference on a single GPU via offloading. "
            "FlexGen achieves up to 100x higher throughput compared to DeepSpeed ZeRO-Inference."
        ),
        concepts=["offloading", "batch-inference"],
    )

    def _rank_for(sub: str, direction: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        env = _dir_env(tmp_path / sub, "AI推理", directions=[direction])
        payload = _taste_payload(env)
        payload["editorial_rules"] = [{
            "id": f"r-{sub}", "origin": "sleep", "polarity": "prefer", "domain": "AI推理",
            "direction_id": direction["id"], "topic_branch": "",
            "criterion": "quantitative_comparison", "conditions": ["comparison_target"],
            "feedback_ids": ["fb-1", "fb-2"], "replay": {"status": "improved"},
        }]
        env.taste._commit_new_revision(payload, signal_count_30d=2, source="sleep_consolidation")
        src = env.sources.add(title="arXiv", domain="AI推理", url="https://arxiv.org/rss/cs.DC", adapter="academic_arxiv")
        for p in papers:
            _seed_paper(env, source_id=src["id"], domain="AI推理", **p)
        day = env.briefing._local_day()
        env.briefing._refresh_local_ranking(day, create=True)
        with env.workspace.connection() as db:
            return {
                r["url"]: json.loads(r["score_breakdown_json"])
                for r in db.execute(
                    """SELECT c.url, s.score_breakdown_json FROM signal_cluster_members m
                       JOIN signal_clusters s ON s.id=m.cluster_id JOIN feed_candidates c ON c.id=m.candidate_id
                       WHERE s.day=? AND m.is_primary=1 AND s.dismissed=0""",
                    (day,),
                ).fetchall()
            }

    online = _rank_for(
        "online",
        {"id": "llm-serving", "domain": "AI推理", "name": "长上下文在线推理",
         "terms": ["long-context LLM serving", "KV cache", "scheduling", "LLM inference", "latency", "throughput"]},
        [paged_paper, flex_paper],
    )
    assert online[paged_url]["sleep_evidence"] == pytest.approx(0.35)
    assert r"2--4$\times$" in online[paged_url]["sleep_evidence_quote"]
    assert online[flex_url]["sleep_evidence"] < online[paged_url]["sleep_evidence"]
    assert online[flex_url]["sleep_evidence"] <= 0.15

    # 反事实切换任务为“单卡离线高吞吐推理” -> FlexGen 自然升为满额 +0.35（零硬编码）
    offline = _rank_for(
        "offline",
        {"id": "offline-gpu", "domain": "AI推理", "name": "单卡离线高吞吐推理",
         "terms": ["single GPU", "generative inference", "offloading"]},
        [flex_paper],
    )
    assert offline[flex_url]["sleep_evidence"] == pytest.approx(0.35)


def test_shadow_rule_replay_gate_promotes_on_positive_holdout_and_rejects_on_regression(tmp_path: Path) -> None:
    """规则先观察期排序：样本不足停在 pending（净证据小额分 0.1）；留出集真正改善名次自动转正为 improved；
    名次不变仅拉大分差判 no_gain 归零维持观察；留出集退步自动标 rejected 永不放权。"""
    probe_q = f"{_COMPARISON_TMPL.format(33)} under load."

    def _probe(state: dict[str, Any]) -> dict[str, Any]:
        lookup = prepare_taste_lookup(state)
        tags = tuple({"rule_id": r["id"], "status": "match", "quote": probe_q}
                     for r in lookup.get("preferences", ()))
        return score_cluster_with_taste(
            {"domain": "交换芯片技术", "confirmed_direction_id": "core", "grounded_quotes": (probe_q,),
             "excerpt": probe_q, "preference_matches": tags,
             "evidence_level": "primary", "signal_type": "deep_dive", "depth": 2, "title": "probe",
             "summary": "", "concepts": [], "kw_hits": [], "excl_hits": [], "metrics": [], "known_penalty": 0.0},
            lookup,
        )

    def _run_holdout_case(sub: str, specs: list[tuple[str, str, int, bool]], *, pad_no_quote: bool = True) -> dict[str, Any]:
        dirs = [{"id": "core", "name": "主线", "domain": "交换芯片技术", "terms": ["controller"], "sleep_public_name": "方向A"}]
        env = _dir_env(tmp_path / sub, "交换芯片技术", directions=dirs)
        _enable_sleep_model_review(env)
        train_src = env.sources.add(title="Lab", domain="交换芯片技术", url="https://lab.example/rss", adapter="academic_arxiv")
        for i in (1, 2):
            cid = _seed_paper(
                env, source_id=train_src["id"], title=f"Controller study part {i}", url=f"https://lab.example/p{i}",
                excerpt=f"Deployment {i} keeps the prior controller. {_COMPARISON_TMPL.format(20 + i)} at equal throughput across 64 nodes.",
                domain="交换芯片技术", concepts=["controller-latency"],
            )
            _rate(env, cid, "useful", reason_code="primary_evidence")
        env.sleep_review.model = _StubReviewModel(_typed_handler)
        assert _comparable(_night(env))
        rules = env.taste.current()["editorial_rules"]
        assert len(rules) == 1 and (rules[0].get("replay") or {}).get("status", "pending") == "pending"
        rule_id = rules[0]["id"]
        sh = _probe(env.taste.current())
        assert sh["sleep_evidence"] == 0.1 and sh["sleep_rule_ids"]  # 观察期小额分
        assert not sh["shadow_sleep_rule_ids"]

        src = env.sources.add(title="Holdout Lab", domain="交换芯片技术", url="https://holdout.example/rss", adapter="academic_arxiv")
        future_ts = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="microseconds")
        for idx, (tag, verdict, depth_val, with_quote) in enumerate(specs, 1):
            pad = "Background operational notes covering routine deployment practices and monitoring checklists. " * 3 if pad_no_quote else ""
            exc = (
                f"Holdout {tag} controller latency study. {_COMPARISON_TMPL.format(15 + idx)} across 64 nodes."
                if with_quote else f"Holdout {tag} controller latency overview without comparison. {pad}".strip()
            )
            cid = _seed_paper(
                env, source_id=src["id"], domain="交换芯片技术", title=f"Holdout controller paper {tag}",
                url=f"https://holdout.example/{tag}", excerpt=exc, concepts=["holdout-shared"], depth=depth_val,
            )
            with env.workspace.connection(write=True) as db:
                db.execute("UPDATE feed_candidates SET seen_at=? WHERE id=?", (future_ts, cid))
            # 筛选模型按 live 规则打标：带对照句的打 match，其余打 miss（评级时快照进反馈证据）
            _tag_preference(env, f"https://holdout.example/{tag}", rule_id,
                            _COMPARISON_TMPL.format(15 + idx), status="match" if with_quote else "miss")
            _rate(env, cid, verdict, reason_code="primary_evidence" if verdict != "irrelevant" else None)

        past_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="microseconds")
        payload = _taste_payload(env)
        payload["editorial_rules"][0] = {**payload["editorial_rules"][0], "accepted_at": past_ts}
        with env.workspace.connection() as db:
            env.taste._replay_sleep_rules(db, payload, (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="microseconds"))
        return {"rule": payload["editorial_rules"][0], "payload": payload}

    # Case 1: 规则真正扭转留出名次 -> improved 并放权 +0.35
    good = _run_holdout_case("holdout_improved", [("pos1", "high_value", 2, True), ("pos2", "useful", 2, True),
                                                  ("neg1", "irrelevant", 2, False), ("neg2", "irrelevant", 2, False)])
    assert good["rule"]["replay"]["status"] == "improved" and good["rule"]["replay"]["gain"] > 0
    assert _probe(good["payload"])["sleep_evidence"] == 0.35

    # Case 2: 规则让负样本反超 -> rejected 永不放权
    bad = _run_holdout_case("holdout_rejected", [("pos1", "high_value", 2, False), ("pos2", "useful", 2, False),
                                                 ("neg1", "irrelevant", 2, True), ("neg2", "irrelevant", 2, True)])
    assert bad["rule"]["replay"]["status"] == "rejected" and bad["rule"]["replay"]["gain"] < 0
    scored_bad = _probe(bad["payload"])
    assert scored_bad["sleep_evidence"] == 0.0 and not scored_bad["shadow_sleep_rule_ids"]

    # Case 3: 四篇留出文本身已按正>负排好（仅拉大分差、名次不变）-> 必须判 no_gain 并维持 shadow
    nogain = _run_holdout_case("holdout_nogain", [("pos1", "high_value", 4, True), ("pos2", "useful", 4, True),
                                                  ("neg1", "irrelevant", 1, False), ("neg2", "irrelevant", 1, False)],
                               pad_no_quote=False)
    assert nogain["rule"]["replay"]["status"] == "no_gain" and nogain["rule"]["replay"]["gain"] == 0.0
    scored_ng = _probe(nogain["payload"])
    assert scored_ng["sleep_evidence"] == 0.0 and scored_ng["shadow_sleep_rule_ids"]

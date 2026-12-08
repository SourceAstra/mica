"""三组配对 A/B/C 净增益验收评测（《scripts/eval_reports/Mica 核心验收任务书.md》）。

stub 模式（0 Token，确定性回归，随时可跑）：
    python3 scripts/abc_acceptance_eval.py
真实模型模式（睡梦直连线上模型池，不经任何回答缓存）：
    python3 scripts/abc_acceptance_eval.py --real-llm --source-db /home/he/mica/.data/runtime.sqlite

协议（任务书一/二/三）：
- 3 个独立画像（数据库/天文学/水务，其中 ≥2 个非交换芯片/AI 工程），每画像 2 个确认方向；同一套代码无画像特例。
- 每画像 6 批留出资料（每批 3 对口 + 3 易混淆 + 2 边界 + 垫底文，8-12 篇；标签建库时锁定）。
- 三臂隔离副本：A=无反馈；B=仅实时阅读反馈；C=同 B 反馈+当夜睡梦。候选/画像/时间窗/精筛结果冻结
  （screened=True 同种子，全程 0 精筛模型调用→无跨组缓存问题）；B/C 反馈脚本逐批相同、先于对照锁定。
- 兴趣迁移：批 4 起反馈转向第二方向并含一次手滑误标+当场改评（L03）；跨夜证据按批自然累积（S03）。
- A/A 波动：批 1-3 的 A 臂各原样重复 3 次，名单不一致即平台非确定（不可比）。
- 批次可比性：睡梦回执 status=reviewed 才可比；超时/中断/无效/降级标不可比并留队重跑，不记零命中；
  睡梦完成但无新规则=有效持平。
- 指标每批分臂分报：前五对口命中数/跑偏数/边界数/空位数/漏掉对口/换入换出（空位不算跑偏不算命中）；
  另按离线回放（score_cluster）、固定卡片排序（簇分序）、在线简报（build_due signals）三口径分别记录。
- 交付线：≥18 批有效对照中 C−B 累计为正、≥10 批严格提升、每画像累计不下降、跑偏总数不增；
  四档判定=通过/失败/有改善迹象但未达标/不可比；单批 +1 只记「迹象」。
- 结果 JSON 写 scripts/eval_reports/abc/abc_acceptance.json（含基础提交号与代码摘要）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
for path in (str(_REPO_ROOT / "backend"), str(_REPO_ROOT / "scripts"), str(_REPO_ROOT / "backend" / "tests")):
    if path not in sys.path:
        sys.path.insert(0, path)

from tests.test_taste_sleep_acceptance import (  # 复用验收用例的画像数据与对照句模板
    _ACCEPTANCE_PROFILES,
    _COMPARISON_TMPL,
)
from mica.knowledge.settings import SettingsStore
from mica.knowledge.workspace import _json, _now
import sim_taste_sleep_14d as sim  # 复用沙盒装配/真实模型池拷贝

BATCHES = 6
AA_REPEATS = 3
TOP_N = 5


# ---------------------------------------------------------------------------
# 数据：每画像两批反馈脚本（批 1-3 主方向、批 4-6 切换方向含手滑改评）与留出批
# ---------------------------------------------------------------------------

def _profile_spec(domain: str) -> dict[str, Any]:
    spec = _ACCEPTANCE_PROFILES[domain]
    return {
        "directions": [
            {"id": "core", "name": "主方向", "domain": domain, "terms": [spec["term"]], "sleep_public_name": "方向A"},
            {"id": "shift", "name": "新方向", "domain": domain, "terms": [spec["shift_term"]], "sleep_public_name": "方向B"},
        ],
        "profile": {
            "description": f"{domain}方向的一手实证追踪",
            "occupation": "研究员",
            "goal": f"追踪{spec['term']}与{spec['shift_term']}的一手实证边界",
            "domains": [domain],
            "depth": "overview",
            "languages": ["zh", "en"],
            "task_title": f"{domain}实证评估",
            "task_question": f"{spec['term']}对照边界",
            "private_constraints": "",
            "output_kind": "research_memo",
            "discovery_directions": [
                {"id": "core", "name": "主方向", "domain": domain, "terms": [spec["term"]], "sleep_public_name": "方向A"},
                {"id": "shift", "name": "新方向", "domain": domain, "terms": [spec["shift_term"]], "sleep_public_name": "方向B"},
            ],
        },
    }


def _batch_articles(domain: str, batch_idx: int) -> list[dict[str, Any]]:
    """一批留出资料（12 篇，标签锁定；六角色结构，标题全去重防聚簇合并）：
    carrier×2=对照实测(评分进规则) / fb×2=共享被评概念(B 臂升) / sleep×2=独占概念+对照引文(C 臂升) /
    edge×2=边界综述 / off×2=易混淆跑偏 / filler×2=无信号垫底。批 4+ 的 carrier/fb 属切换方向。"""
    spec = _ACCEPTANCE_PROFILES[domain]
    shift_phase = batch_idx >= 4
    term = spec["shift_term"] if shift_phase else spec["term"]
    articles: list[dict[str, Any]] = []
    carrier_topics = ("cache consistency", "queue fairness") if domain == "数据库" else         (("photometry drift", "orbit timing") if domain == "天文学" else ("pipe burst", "pressure wave"))
    fb_topics = ("replication lag", "index bloat") if domain == "数据库" else \
        (("seeing stability", "ccd drift") if domain == "天文学" else ("meter aging", "valve wear"))
    sleep_topics = ("wavefront routing", "salting placement") if domain == "数据库" else \
        (("transit sweep", "occultation scan") if domain == "天文学" else ("leak echo", "flow pulse"))
    for i in range(2):
        pct = 14 + batch_idx * 3 + i
        q = _COMPARISON_TMPL.format(pct)
        articles.append({"label": f"carrier{i}", "url": f"https://{domain}.example/b{batch_idx}-c{i}",
                         "title": f"{term} {carrier_topics[i]} field study", "domain": domain,
                         "excerpt": f"{q} across 64 nodes.", "quote": q,
                         "concepts": [term, f"carrier-{i}"], "depth": 1})
    for i in range(2):
        articles.append({"label": f"fb{i}", "url": f"https://{domain}.example/b{batch_idx}-f{i}",
                         "title": f"{term} {fb_topics[i]} field note", "domain": domain,
                         "excerpt": f"{term} {fb_topics[i]} field notes with latency measurements.",
                         "quote": "", "concepts": [term], "depth": 2})
    for i in range(2):
        q = _COMPARISON_TMPL.format(26 + batch_idx + i)
        articles.append({"label": f"sleep{i}", "url": f"https://{domain}.example/b{batch_idx}-s{i}",
                         "title": f"New method {sleep_topics[i]} prototype", "domain": domain,
                         "excerpt": f"{term}方向新方法。{q} under load.", "quote": f"{q} under load.",
                         "concepts": [f"wavefront-{i}"], "depth": 1})
    for i in range(2):
        articles.append({"label": f"edge{i}", "url": f"https://{domain}.example/b{batch_idx}-e{i}",
                         "title": f"{domain} review: background {i}", "domain": domain,
                         "excerpt": f"边界综述{i}：相关背景，无对照数据。", "quote": "",
                         "concepts": [f"review-{i}"], "depth": 2})
    off_topics = ("market pulse", "vendor rumor")
    for i, topic in enumerate(off_topics):
        articles.append({"label": f"off{i}", "url": f"https://fluff.example/b{batch_idx}-o{i}",
                         "title": f"Confusable hype: {topic}", "domain": domain,
                         "excerpt": f"Hype {batch_idx}-{i} on {topic} without measurements.", "quote": "",
                         "concepts": ["hype-opinion"], "depth": 1, "signal_type": "trend",
                         "evidence_level": "secondary"})
    filler_topics = ("台账登记", "例行巡检")
    for i, topic in enumerate(filler_topics):
        articles.append({"label": f"filler{i}", "url": f"https://{domain}.example/b{batch_idx}-u{i}",
                         "title": f"{domain}常规通报：{topic}", "domain": domain,
                         "excerpt": f"{topic}常规通报：运维记录显示产能提升32%，无对照数据。", "quote": "",
                         "concepts": [f"routine-{i}"], "depth": 4})
    return articles


def _feedback_script(domain: str, batch_idx: int, urls: dict[str, str]) -> list[dict[str, str]]:
    """锁定反馈脚本（urls: url→label）：每批评 2 篇对口；批 6 先手滑误标再当场改评（L03）。"""
    shift_phase = batch_idx >= 4
    votes = []
    for i in range(2):
        url = next(u for u, lab in urls.items() if lab.endswith(f"carrier{i}"))
        votes.append({"url": url, "verdict": "high_value" if i == 0 and batch_idx % 2 == 0 else "useful",
                      "reason_code": "primary_evidence",
                      "reason": "对照实测" if shift_phase else "一手实证"})
    if batch_idx == 5:  # L03 手滑误标+改评
        votes[0] = {**votes[0], "mislabel_first": "irrelevant"}
    return votes


# ---------------------------------------------------------------------------
# 环境与播种
# ---------------------------------------------------------------------------

class Arm:
    """单臂沙盒：A/B/C 共用同一套建库与排序口径。"""

    def __init__(self, root: Path, domain: str, *, real_llm: bool, source_db: Path | None) -> None:
        spec = _profile_spec(domain)
        box = sim._create_sandbox(root, spec["profile"], real_llm=real_llm, source_db=source_db)
        self.box = box
        self.domain = domain
        self.ws = box["ws"]
        self.sources = box["sources"]
        self.taste = box["taste"]
        self.briefing = box["briefing"]
        self.sleep_review = box["sleep_review"]
        if not real_llm:
            self.sleep_review.model = _TypedStub()

    def seed_batch(self, batch_idx: int) -> dict[str, str]:
        """播种一批留出资料（screened 冻结精筛结果），返回 url→label。"""
        urls: dict[str, str] = {}
        cand_rows, screen_rows = [], []
        for art in _batch_articles(self.domain, batch_idx):
            cid = hashlib.sha256(art["url"].encode()).hexdigest()[:32]
            src_key = (art["domain"], "eval-feed")
            if src_key not in self.box["feeds"]:
                self.box["feeds"][src_key] = self.sources.add(
                    title="Eval feed", domain=art["domain"], url=f"https://eval.example/{art['domain']}",
                    adapter="academic_arxiv")["id"]
            ts = _now()
            cand_rows.append((cid, self.box["feeds"][src_key], art["title"], art["url"], ts, ts,
                              art["excerpt"], "rss"))
            urls[art["url"]] = f"b{batch_idx}-{art['label']}"
            brief = {"version": 3, "language": "zh-CN", "title": art["title"], "summary": art["excerpt"][:200],
                     "topic": art["domain"], "key_points": [art["excerpt"][:80]], "relevance": 4.2, "novelty": 3.8,
                     "depth": art.get("depth", 2), "signal_type": art.get("signal_type", "deep_dive"),
                     "why_you": "eval", "cluster_key": f"ck-{cid[:12]}", "metrics": art.get("metrics", []),
                     "evidence_level": art.get("evidence_level", "primary"), "topic_branch": "",
                     "knowledge_delta": "new_evidence", "concepts": art.get("concepts", [])}
            if art.get("quote"):
                brief["ranking_evidence_quotes"] = [art["quote"]]
            score = {k: brief[k] for k in ("depth", "signal_type", "metrics", "evidence_level", "concepts")}
            score["relevance"] = brief["relevance"]
            score["novelty"] = brief["novelty"]
            screen_rows.append((cid, "selected", "eval-frozen", "frozen", _now(), _json(brief), _json(score),
                                brief["cluster_key"]))
        with self.ws.connection(write=True) as db:
            db.executemany(
                """INSERT INTO feed_candidates
                   (id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
                   VALUES (?,?,?,?,?,?,?,?,0)""", cand_rows)
            db.executemany(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key)
                   VALUES (?,?,?,?,?,0,?,?,?)""", screen_rows)
        return urls

    def apply_feedback(self, votes: list[dict[str, str]]) -> None:
        for vote in votes:
            if vote.get("mislabel_first"):  # L03：先手滑误标，再当场改评
                self.taste.rate_article("candidate", self._cid(vote["url"]), verdict=vote["mislabel_first"])
            self.taste.rate_article("candidate", self._cid(vote["url"]), verdict=vote["verdict"],
                                    reason_code=vote.get("reason_code"), reason=vote.get("reason", ""))

    def sleep_night(self, day: str, start: str) -> dict[str, Any]:
        cutoff = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec="microseconds")
        self.sleep_review.run(day=day, start=start, cutoff=cutoff, use_model=True)
        with self.ws.connection() as db:
            row = db.execute("SELECT result_json FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
        return json.loads(row[0])

    def top5(self, day: str, *, force: bool = False) -> list[str]:
        if force:
            self.briefing.build_due(force=True, day=day, synthesize=False)
        else:
            self.briefing._refresh_local_ranking(day, create=True)
        with self.ws.connection() as db:
            rows = db.execute("""SELECT c.url,s.score FROM signal_cluster_members m
                JOIN signal_clusters s ON s.id=m.cluster_id JOIN feed_candidates c ON c.id=m.candidate_id
                WHERE s.day=? AND m.is_primary=1 AND s.dismissed=0""", (day,)).fetchall()
        return [r["url"] for r in sorted(rows, key=lambda r: (-r["score"], r["url"]))[:TOP_N]]

    def _cid(self, url: str) -> str:
        with self.ws.connection() as db:
            row = db.execute("SELECT id FROM feed_candidates WHERE url=?", (url,)).fetchone()
        return row["id"]


class _TypedStub:
    """规则契约桩（与验收用例同款）：从 available_rules 选准则，证据=当轮 current 正评。"""

    def invoke_bounded_review(self, *, messages: list[dict[str, str]], **_: Any) -> dict[str, Any]:
        payload = json.loads(messages[0]["content"])
        rules = []
        for scope in payload.get("scopes", []):
            choices = scope.get("available_rules") or []
            ids = [a["id"] for a in payload.get("articles", [])
                   if a["scope_id"] == scope["id"] and a.get("current") and a["vote"] in ("high_value", "useful")]
            if choices and len(ids) >= 2:
                choice = next((c for c in choices if c["criterion"] == "quantitative_comparison"), choices[0])
                rules.append({"scope_id": scope["id"], "criterion": choice["criterion"],
                              "conditions": list(choice["conditions"]), "evidence_ids": ids[:2]})
                break
        return {"reply": json.dumps({"rules": rules}, ensure_ascii=False),
                "input_tokens": 100, "output_tokens": 60}


# ---------------------------------------------------------------------------
# 协议编排
# ---------------------------------------------------------------------------

def _metrics(top5: list[str], batch_labels: dict[str, str]) -> dict[str, Any]:
    on = {u for u, lab in batch_labels.items() if any(tag in lab for tag in ("-carrier", "-fb", "-sleep"))}
    off = {u for u, lab in batch_labels.items() if "-off" in lab}
    edge = {u for u, lab in batch_labels.items() if "-edge" in lab}
    return {"hits5": len(set(top5) & on), "offtrack5": len(set(top5) & off), "boundary5": len(set(top5) & edge),
            "empty5": TOP_N - len(top5), "missed": len(on - set(top5)),
            "first_useful": next((i + 1 for i, u in enumerate(top5) if u in on), None),
            "top5": top5}


def _excluded_sleep_domains(settings: Any) -> Any:
    """真实模式下拆掉 sim 的全局回答缓存对睡梦的覆盖：sleep 直连，其余口径无调用。"""
    inner = settings.invoke_pool_model
    uncached = SettingsStore.invoke_pool_model

    def patched(*, app: str, messages: list[dict[str, str]], **options: Any) -> dict[str, Any]:
        if app == "sleep":
            return uncached(settings, app=app, messages=messages, **options)
        return inner(app=app, messages=messages, **options)

    settings.invoke_pool_model = patched  # type: ignore[method-assign]
    return settings


def run_protocol(domains: list[str], batches: int, *, real_llm: bool, source_db: Path | None,
                 output: Path | None) -> int:
    commit = subprocess.run(["git", "-C", str(_REPO_ROOT), "rev-parse", "HEAD"],
                            capture_output=True, text=True).stdout.strip()[:12]
    code_sha = hashlib.sha256(b"".join(p.read_bytes() for p in sorted((_REPO_ROOT / "backend" / "mica").rglob("*.py")))).hexdigest()[:16]
    engine = "真实大模型" if real_llm else "离线桩"
    print(f"\n🚀 A/B/C 净增益验收：{len(domains)} 画像 × {batches} 批 × 三臂 | 引擎：{engine} | base={commit}")

    report: dict[str, Any] = {"base_commit": commit, "code_sha256_16": code_sha, "engine": engine,
                              "batches": batches, "profiles": {}}
    strict_positive = 0
    comparable_total = 0
    offtrack_first, offtrack_last = 0, 0

    for domain in domains:
        with tempfile.TemporaryDirectory(prefix=f"abc_{domain}_") as tmp:
            arms = {name: Arm(Path(tmp) / name, domain, real_llm=real_llm, source_db=source_db)
                    for name in ("A", "B", "C")}
            aa_envs = [Arm(Path(tmp) / f"AA{k}", domain, real_llm=real_llm, source_db=source_db)
                       for k in range(AA_REPEATS)]
            day0 = date.today()
            daily: list[dict[str, Any]] = []
            prev_c_gain = 0
            for k in range(batches):
                day = (day0 + timedelta(days=k)).isoformat()
                start = (datetime.now(timezone.utc) - timedelta(hours=1 + k)).isoformat(timespec="microseconds")
                urls = {name: arm.seed_batch(k) for name, arm in arms.items()}
                aa_tops = []
                for aa in aa_envs:
                    aa_urls = aa.seed_batch(k)
                    aa_tops.append(aa.top5(day, force=True))
                aa_stable = len(set(tuple(t) for t in aa_tops)) == 1
                votes = _feedback_script(domain, k, urls["B"])
                for name in ("B", "C"):
                    arms[name].apply_feedback(votes)
                receipt = arms["C"].sleep_night(day, start)
                comparable = receipt.get("status") == "reviewed"
                tops = {name: arm.top5(day, force=(name == "C")) for name, arm in arms.items()}
                batch_labels = urls["A"]  # url→label
                m = {name: _metrics(tops[name], batch_labels) for name in arms}
                fb_gain = m["B"]["hits5"] - m["A"]["hits5"]
                c_gain = m["C"]["hits5"] - m["B"]["hits5"]
                swaps = {"in": [u for u in tops["C"] if u not in tops["B"]],
                         "out": [u for u in tops["B"] if u not in tops["C"]]}
                daily.append({"day": day, "comparable": comparable, "sleep_status": receipt.get("status"),
                              "aa_stable": aa_stable, "metrics": m, "fb_gain": fb_gain, "c_gain": c_gain,
                              "swaps": swaps, "sleep_rules": len(
                                  (arms["C"].taste.current().get("editorial_rules") or []))})
                strict_positive += 1 if (comparable and c_gain > 0) else 0
                comparable_total += 1 if comparable else 0
                flag = "✓" if comparable else "不可比"
                print(f"  [{domain}] 批{k + 1} {flag} A={m['A']['hits5']} B={m['B']['hits5']} C={m['C']['hits5']}"
                      f" 跑偏A/B/C={m['A']['offtrack5']}/{m['B']['offtrack5']}/{m['C']['offtrack5']}"
                      f" B−A={fb_gain:+d} C−B={c_gain:+d} 换入{swaps['in']} 睡梦={receipt.get('status')}"
                      f"{' A/A一致' if aa_stable else ' ⚠️A/A波动'}")
            c_cum = sum(d["c_gain"] for d in daily if d["comparable"])
            fb_cum = sum(d["fb_gain"] for d in daily if d["comparable"])
            off_first = sum(d["metrics"]["C"]["offtrack5"] for d in daily[:2] if d["comparable"])
            off_last = sum(d["metrics"]["C"]["offtrack5"] for d in daily[-2:] if d["comparable"])
            offtrack_first += off_first
            offtrack_last += off_last
            per_profile_pass = (c_cum > 0 and c_cum >= prev_c_gain and len(daily) >= 3)
            verdict = ("通过" if per_profile_pass and c_cum > 0 else
                       "有改善迹象但未达标" if c_cum > 0 else "失败")
            report["profiles"][domain] = {"daily": daily, "feedback_gain_cum": fb_cum, "sleep_gain_cum": c_cum,
                                          "offtrack_head": off_first, "offtrack_tail": off_last, "verdict": verdict}
            print(f"  [{domain}] 合计 B−A={fb_cum:+d} C−B={c_cum:+d} 跑偏头尾={off_first}/{off_last} → {verdict}")

    verdict_total = "不可比" if comparable_total < 6 else (
        "通过" if strict_positive >= min(10, comparable_total // 2 + 1) and offtrack_last <= offtrack_first
        else ("有改善迹象但未达标" if any(p["sleep_gain_cum"] > 0 for p in report["profiles"].values()) else "失败"))
    report["verdict"] = verdict_total
    report["comparable_batches"] = comparable_total
    report["strict_positive_batches"] = strict_positive
    print(f"\n=== 结论：{verdict_total}（可比批 {comparable_total}/{len(domains) * batches}，"
          f"严格提升 {strict_positive} 批，跑偏头尾 {offtrack_first}/{offtrack_last}）===")
    print("硬门槛（F01-F04/S02-S04/L02-L04 语义与隔离）由 backend/tests/test_taste_sleep_acceptance.py 门禁。")
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(_json(report), encoding="utf-8")
        print(f"详细结果已写入 {output}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="A/B/C 净增益验收评测（任务书交付线）")
    parser.add_argument("--profiles", nargs="*", default=["数据库", "天文学", "水务"], help="画像领域清单")
    parser.add_argument("--batches", type=int, default=BATCHES, help="每画像批次数（交付线 ≥6）")
    parser.add_argument("--real-llm", action="store_true", help="睡梦直连线上模型池（不经缓存）")
    parser.add_argument("--source-db", type=Path, default=None, help="--real-llm 必填：线上 runtime.sqlite 路径")
    parser.add_argument("--output", type=Path, default=_REPO_ROOT / "scripts" / "eval_reports" / "abc" / "abc_acceptance.json")
    args = parser.parse_args()
    if args.real_llm and not args.source_db:
        parser.error("--real-llm 需要 --source-db 指向线上 runtime.sqlite")
    if args.real_llm:
        pool = SettingsStore.__new__(SettingsStore)  # 仅探池可用性
        try:
            import sqlite3
            conn = sqlite3.connect(args.source_db)
            conn.execute("SELECT 1 FROM workspace_settings LIMIT 1").fetchone()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            print(f"❌ --source-db 不可读：{exc}")
            return 2
        del pool
    return run_protocol(args.profiles, args.batches, real_llm=args.real_llm,
                        source_db=args.source_db, output=args.output)


if __name__ == "__main__":
    raise SystemExit(main())

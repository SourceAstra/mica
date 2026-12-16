"""从本地 .data/runtime.sqlite 只读导出真实历史标注时间线，供 sim_taste_sleep_14d.py --dataset --real-llm 做真实回放。

原则（零造假）：
- 只读查询，绝不修改线上库；
- 只导出用户亲自打过公开评价（high_value / useful / too_shallow / irrelevant）且有完整标题/摘要/URL 的真实文章；
- 绝不为未评价文章编造真值标签，绝不合成填充数据；样本不足时如实汇报并退出。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.usage import canonical_article_key, canonical_verdict  # noqa: E402

_GAIN_MAP = {
    "high_value": 3,
    "useful": 2,
    "too_shallow": 0,
    "irrelevant": 0,
}


def export_dataset(
    source_db: Path,
    output: Path,
    *,
    max_days: int = 14,
    min_per_day: int = 2,
) -> dict[str, Any]:
    if not source_db.exists():
        raise FileNotFoundError(f"找不到线上数据库：{source_db}")

    conn = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        active = conn.execute(
            """SELECT c.payload FROM profile_active a
               JOIN profile_configs c ON c.revision_id = a.revision_id
               LIMIT 1"""
        ).fetchone()
        if not active or not active["payload"]:
            raise RuntimeError("线上库未找到已激活的用户画像（profile_active）")
        raw_payload = json.loads(active["payload"])
        profile = dict(raw_payload.get("profile") or raw_payload)
        # 剥离私有约束，仅保留公开画像结构用于回放
        profile["private_constraints"] = ""
        domains = set(profile.get("domains") or [])

        rows = conn.execute(
            """SELECT f.id, f.target_type, f.target_id, f.verdict, f.reason,
                      f.at, f.updated_at, f.evidence_json, f.article_key,
                      c.title AS c_title, c.url AS c_url, c.excerpt AS c_excerpt,
                      c.excerpt_kind AS c_adapter,
                      s.domain AS s_domain, s.adapter AS s_adapter
               FROM feedback_records f
               LEFT JOIN feed_candidates c
                 ON c.id = COALESCE(json_extract(f.evidence_json, '$.candidate_id'),
                                    CASE WHEN f.target_type='candidate' THEN f.target_id ELSE NULL END)
               LEFT JOIN feed_sources s ON s.id = c.source_id
               WHERE f.actor = 'user'
                 AND f.revoked_at IS NULL
                 AND f.visibility = 'public_source'
               ORDER BY COALESCE(f.updated_at, f.at) ASC, f.id ASC"""
        ).fetchall()
    finally:
        conn.close()

    # 按 canonical_article_key 去重（保留最新一次真实裁决）
    by_key: dict[str, dict[str, Any]] = {}
    for row in rows:
        verdict = canonical_verdict(row["verdict"], row["reason"])
        if verdict not in _GAIN_MAP:
            continue
        ev = json.loads(row["evidence_json"] or "{}") if row["evidence_json"] else {}
        url = str(ev.get("url") or row["c_url"] or "").strip()
        title = str(ev.get("title") or row["c_title"] or "").strip()
        excerpt = str(ev.get("excerpt") or row["c_excerpt"] or "").strip()
        domain = str(ev.get("domain") or row["s_domain"] or "").strip()
        adapter = str(ev.get("adapter") or row["s_adapter"] or row["c_adapter"] or "rss").strip() or "rss"
        day = str(row["at"] or row["updated_at"] or "")[:10]
        if not url.startswith(("http://", "https://")) or not title or len(excerpt) < 20 or not day:
            continue
        if domains and domain not in domains:
            continue
        if not domain:
            continue
        akey = canonical_article_key(url=url, target_type="candidate", target_id=url, visibility="public_source")
        by_key[akey] = {
            "day": day,
            "url": url,
            "title": title[:300],
            "excerpt": excerpt[:2000],
            "domain": domain,
            "true_gain": _GAIN_MAP[verdict],
            "true_verdict": verdict,
            "source_url": "",
            "adapter": adapter,
        }

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in by_key.values():
        grouped[item["day"]].append({k: v for k, v in item.items() if k != "day"})

    qualified_days = [
        (day, items)
        for day, items in sorted(grouped.items())
        if len(items) >= min_per_day
    ]
    if max_days > 0 and len(qualified_days) > max_days:
        qualified_days = qualified_days[-max_days:]

    total_articles = sum(len(items) for _, items in qualified_days)
    total_pos = sum(1 for _, items in qualified_days for x in items if x["true_gain"] > 0)
    total_neg = total_articles - total_pos

    summary = {
        "source_db": str(source_db),
        "days_exported": len(qualified_days),
        "total_articles": total_articles,
        "positive_articles": total_pos,
        "negative_articles": total_neg,
        "day_range": [qualified_days[0][0], qualified_days[-1][0]] if qualified_days else [],
    }
    if len(qualified_days) < 2 or total_pos < 2 or total_neg < 2:
        summary["ready"] = False
        return summary

    output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": summary,
        "profile": profile,
        "days": [items for _, items in qualified_days],
    }
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["ready"] = True
    summary["output"] = str(output)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="从 runtime.sqlite 只读导出真实历史标注集")
    parser.add_argument("--source-db", type=Path, default=_REPO_ROOT / ".data" / "runtime.sqlite")
    parser.add_argument("--output", type=Path, default=_REPO_ROOT / "scripts" / "eval_reports" / "data" / "real_dataset.json")
    parser.add_argument("--days", type=int, default=14, help="最多导出最近 N 个有效评价日（默认 14）")
    parser.add_argument("--min-per-day", type=int, default=2, help="单日最少已评文章数（默认 2）")
    args = parser.parse_args()

    res = export_dataset(args.source_db, args.output, max_days=args.days, min_per_day=args.min_per_day)
    if not res.get("ready"):
        print(
            f"⚠️ 真实历史样本不足，未导出回放集：有效天数={res['days_exported']}，"
            f"文章={res['total_articles']}（正评 {res['positive_articles']} / 负评 {res['negative_articles']}）。"
            "需要至少 2 天、且正负评各 ≥2 篇真实公开评价。"
        )
        return 3
    print(
        f"✅ 已导出真实历史标注集：{res['output']} "
        f"（{res['days_exported']} 天 / {res['total_articles']} 篇，"
        f"正评 {res['positive_articles']} / 负评 {res['negative_articles']}，"
        f"日期 {res['day_range'][0]} ~ {res['day_range'][1]}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

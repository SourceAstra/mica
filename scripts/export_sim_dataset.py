"""从本地 Mica 工作区数据库导出真实历史数据，生成 sim_taste_sleep_14d.py 可直接回放的 --dataset JSON。

运行方式（在仓库根目录）：
    python scripts/export_sim_dataset.py --db .data/runtime.sqlite --days 30 --out scripts/eval_reports/real_dataset.json
    python scripts/sim_taste_sleep_14d.py --dataset scripts/eval_reports/real_dataset.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.usage import ARTICLE_VERDICTS, UsageStore, canonical_article_key

_VERDICT_TO_GAIN: dict[str, int] = {
    "high_value": 3,
    "useful": 1,
    "too_shallow": 0,
    "irrelevant": 0,
    "known": 0,
}


def _find_db_path(workspace: Path | None, db_path: Path | None) -> Path:
    if db_path:
        if not db_path.exists():
            raise FileNotFoundError(f"找不到数据库文件: {db_path}")
        return db_path
    root = (workspace or Path.home() / ".mica").expanduser()
    for name in ("runtime.sqlite", "mica.db", "workspace.db", "knowledge.db"):
        cand = root / name
        if cand.exists():
            return cand
    found = sorted(root.glob("*.db"))
    if found:
        return found[0]
    raise FileNotFoundError(f"在 {root} 下未找到 SQLite 数据库文件，请用 --db 直接指定 .db 路径")


def _load_active_profile(db: sqlite3.Connection) -> dict[str, Any]:
    row = db.execute(
        """SELECT c.payload FROM profile_active a
           JOIN profile_configs c USING(revision_id) WHERE a.id=1"""
    ).fetchone()
    if not row:
        raise RuntimeError("数据库中未找到已激活的人物画像（profile_active）")
    payload = json.loads(row[0])
    profile = payload.get("profile") if isinstance(payload, dict) else None
    if not isinstance(profile, dict) or not profile.get("domains"):
        raise RuntimeError("已激活画像缺少有效的 domains 字段")
    return profile


def _normalize_https_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url if url.startswith("https://") else ""


def export_dataset(
    db_path: Path,
    out_path: Path,
    *,
    days: int = 30,
    include_unrated: bool = False,
    max_unrated_per_day: int = 6,
    include_known: bool = False,
) -> None:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        profile = _load_active_profile(conn)
        valid_domains = set(profile.get("domains") or [])

        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")
        rows = conn.execute(
            """SELECT c.id, c.title, c.url, c.excerpt, c.seen_at, c.material_revision,
                      s.domain, s.url AS source_url, s.adapter,
                      f.brief_json
               FROM feed_candidates c
               JOIN feed_sources s ON s.id = c.source_id
               LEFT JOIN discovery_screenings f
                 ON f.candidate_id = c.id AND f.material_revision = c.material_revision
               WHERE c.seen_at >= ?
               ORDER BY c.seen_at ASC, c.id ASC""",
            (since,),
        ).fetchall()

        if not rows:
            raise RuntimeError(f"近 {days} 天内未找到任何候选文章（feed_candidates）")

        article_keys = [
            canonical_article_key(url=r["url"] or "", target_type="candidate", target_id=r["id"])
            for r in rows
        ]
        eval_map = UsageStore.fetch_evaluation_map(conn, article_keys, include_known=include_known)

        by_day_rated: dict[str, list[dict[str, Any]]] = defaultdict(list)
        by_day_unrated: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen_keys: set[str] = set()

        for row, akey in zip(rows, article_keys):
            domain = (row["domain"] or "").strip()
            if domain not in valid_domains:
                continue
            url = _normalize_https_url(row["url"] or "")
            if not url:
                continue
            dedup_key = canonical_article_key(url=url, target_type="candidate", target_id=url, visibility="public_source")
            if dedup_key in seen_keys:
                continue

            title = (row["title"] or "").strip()
            excerpt = (row["excerpt"] or "").strip()
            if not excerpt and row["brief_json"]:
                try:
                    brief = json.loads(row["brief_json"])
                    excerpt = str(brief.get("summary") or "").strip()
                except ValueError:
                    pass
            if not excerpt:
                excerpt = title
            if not title or not excerpt:
                continue

            day_str = str(row["seen_at"] or "")[:10]
            if len(day_str) != 10:
                continue

            ev = eval_map.get(akey)
            if ev and ev.get("verdict") in ARTICLE_VERDICTS:
                verdict = ev["verdict"]
                if verdict == "known" and not include_known:
                    continue
                seen_keys.add(dedup_key)
                adapter = (row["adapter"] or "rss").strip()
                source_url = _normalize_https_url(row["source_url"] or "")
                by_day_rated[day_str].append({
                    "url": url,
                    "title": title,
                    "excerpt": excerpt,
                    "domain": domain,
                    "true_gain": _VERDICT_TO_GAIN[verdict],
                    "true_verdict": verdict,
                    "source_url": source_url,
                    "adapter": adapter,
                })
            elif include_unrated:
                seen_keys.add(dedup_key)
                adapter = (row["adapter"] or "rss").strip()
                source_url = _normalize_https_url(row["source_url"] or "")
                by_day_unrated[day_str].append({
                    "url": url,
                    "title": title,
                    "excerpt": excerpt,
                    "domain": domain,
                    "true_gain": 0,
                    "true_verdict": "irrelevant",
                    "source_url": source_url,
                    "adapter": adapter,
                })

        all_days = sorted(by_day_rated.keys())
        batches: list[list[dict[str, Any]]] = []
        total_rated = 0
        total_unrated = 0
        for d in all_days:
            rated = by_day_rated[d]
            unrated = by_day_unrated.get(d, [])[:max_unrated_per_day] if include_unrated else []
            batch = [*rated, *unrated]
            if batch:
                batches.append(batch)
                total_rated += len(rated)
                total_unrated += len(unrated)

        if not batches:
            raise RuntimeError(
                f"近 {days} 天内未找到任何带有效用户评价的公开候选文章。"
                "请增大 --days 参数，或先在 Mica 中积累几天真实反馈。"
            )

        out_payload = {"profile": profile, "days": batches}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        print(f"✅ 导出成功: {out_path}")
        print(f"   · 来源数据库 : {db_path}")
        print(f"   · 覆盖天数   : {len(batches)} 天（{all_days[0]} ~ {all_days[-1]}）")
        print(f"   · 导出文章   : 共 {total_rated + total_unrated} 篇（已评价 {total_rated} 篇，未评价补充 {total_unrated} 篇）")
        if len(batches) < 5 or total_rated < 15:
            print("   ⚠️ 提示：当前有效评价天数或条数偏少，回放结果可能波动较大，建议积累满 7 天后再做最终评估。")
        print(f"\n下一步直接运行回放：")
        print(f"   python scripts/sim_taste_sleep_14d.py --dataset {out_path}")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="导出 Mica 本地真实历史数据供离线回放评测")
    parser.add_argument("--workspace", type=Path, default=None, help="Mica 工作区目录（默认 ~/.mica）")
    parser.add_argument("--db", type=Path, default=None, help="直接指定 SQLite .db 文件路径")
    parser.add_argument("--days", type=int, default=30, help="导出最近多少天的数据（默认 30）")
    parser.add_argument("--out", type=Path, default=Path("real_dataset.json"), help="输出 JSON 路径")
    parser.add_argument("--include-unrated", action="store_true", help="是否混入同日未评价文章作为背景池（默认仅导出已评价文章）")
    parser.add_argument("--max-unrated-per-day", type=int, default=6, help="开启 --include-unrated 时每天最多混入的未评价篇数")
    parser.add_argument("--include-known", action="store_true", help="是否包含标记为「已知」的文章（默认跳过）")
    args = parser.parse_args()

    db_file = _find_db_path(args.workspace, args.db)
    export_dataset(
        db_file,
        args.out,
        days=args.days,
        include_unrated=args.include_unrated,
        max_unrated_per_day=args.max_unrated_per_day,
        include_known=args.include_known,
    )

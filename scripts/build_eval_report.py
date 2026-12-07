"""将 eval_reports/ 下的多组评测 JSON 整合为一份中文 Markdown 最终报告。"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

APPLIED_LABELS = {
    "concepts": "新偏好词",
    "depth": "深度底线",
    "keyword_feedback": "噪音词惩罚",
    "editorial_rules": "筛选条款",
}

CASES = [
    ("1. 合成难例 (规则桩)", "01_sim_stub.json"),
    ("2. 真实数据 (规则桩)", "02_real_stub.json"),
    ("3. 真实数据 (真 LLM)", "03_real_llm.json"),
]


def _calc_stats(days: list[dict[str, Any]]) -> dict[str, Any]:
    cap = sum(d["ideal_relevant"] for d in days)
    valid = [d for d in days if d["ideal_relevant"] > 0]
    late = days[len(days) // 2 :]
    late_cap = sum(d["ideal_relevant"] for d in late)

    def _arm(arm: str) -> dict[str, float | int]:
        hits = sum(d["metrics"][arm]["relevant"] for d in days)
        late_hits = sum(d["metrics"][arm]["relevant"] for d in late)
        rec = (hits / cap * 100.0) if cap else 0.0
        late_rec = (late_hits / late_cap * 100.0) if late_cap else 0.0
        ndcg = (sum(d["metrics"][arm]["ndcg"] for d in valid) / len(valid)) if valid else 0.0
        return {"hits": hits, "rec": rec, "late_rec": late_rec, "ndcg": ndcg}

    b, r, s = _arm("base"), _arm("rt"), _arm("sleep")
    if (s["hits"] > r["hits"] or s["ndcg"] > r["ndcg"] + 0.02) and (s["hits"] >= b["hits"] and s["ndcg"] >= b["ndcg"]):
        judge = "✅ 实时+睡梦均有效"
    elif r["hits"] > b["hits"] or r["ndcg"] > b["ndcg"] + 0.02:
        judge = "⚠️ 仅实时反馈有效"
    else:
        judge = "❌ 暂无明显提升"

    return {"days": len(days), "cap": cap, "base": b, "rt": r, "sleep": s, "judge": judge}


def _daily_table(days: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| 天数 | 当日好文上限 | 无反馈 (基准) | 仅实时反馈 | 实时 + 睡梦 | 比基准多推 | 睡梦额外贡献 | 当晚睡梦改动 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for idx, row in enumerate(days, start=1):
        cap = row["ideal_relevant"]
        b = row["metrics"]["base"]["relevant"]
        r = row["metrics"]["rt"]["relevant"]
        s = row["metrics"]["sleep"]["relevant"]
        applied = [APPLIED_LABELS.get(k, k) for k in row["sleep"].get("applied", [])]
        note = "、".join(applied) if applied else "无新改动"
        fmt_pair = lambda v: f"{v}/{cap}" if cap > 0 else "0/0"
        fmt_diff = lambda d: f"+{d} 篇 ↑" if d > 0 else (f"{d} 篇 ↓" if d < 0 else "持平")
        lines.append(
            f"| 第 {idx:2d} 天 | {cap} 篇 | {fmt_pair(b)} | {fmt_pair(r)} | {fmt_pair(s)} "
            f"| {fmt_diff(s - b)} | {fmt_diff(s - r)} | {note} |"
        )
    return lines


def build_report(out_dir: Path) -> Path:
    loaded: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for label, filename in CASES:
        path = out_dir / filename
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            loaded.append((label, data, _calc_stats(data["days"])))

    if not loaded:
        raise FileNotFoundError(f"{out_dir} 下未找到任何评测 JSON 文件")

    md: list[str] = [
        "# Mica 推荐与睡梦巩固评测总报告",
        "",
        f"- **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **报告目录**：`{out_dir}`",
        "",
        "## 一、核心结论",
        "",
    ]

    real_llm = next((item for item in loaded if "真 LLM" in item[0]), None)
    if real_llm:
        _, _, st = real_llm
        b, r, s, cap = st["base"], st["rt"], st["sleep"], st["cap"]
        md.extend([
            f"- **最终判定（真实数据 + 真实大模型）**：**{st['judge']}**",
            f"- **整体提升**：好文召回从 `{b['hits']}/{cap}` 篇（Recall@5 `{b['rec']:.1f}%`）提升至 `{s['hits']}/{cap}` 篇（Recall@5 `{s['rec']:.1f}%`），平均 NDCG@5 从 `{b['ndcg']:.3f}` 变为 `{s['ndcg']:.3f}`。",
            f"- **睡梦独立贡献（对比仅实时反馈）**：召回变化 `{s['hits'] - r['hits']:+d}` 篇，NDCG@5 变化 `{s['ndcg'] - r['ndcg']:+.3f}`。",
            "",
        ])
    else:
        md.append("- 尚未检测到 `03_real_llm.json`，以下为已完成的离线评测汇总。\n")

    md.extend([
        "## 二、三场景横向总览",
        "",
        "| 评测场景 | 周期/好文上限 | 无反馈 Recall@5 (NDCG) | 仅实时 Recall@5 (NDCG) | 实时+睡梦 Recall@5 (NDCG) | 后半段 Recall@5 (基准→睡梦) | 总提升 (篇/NDCG) | 结论 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ])
    for label, _, st in loaded:
        b, r, s = st["base"], st["rt"], st["sleep"]
        md.append(
            f"| {label} | {st['days']}天 / {st['cap']}篇 "
            f"| {b['rec']:.1f}% ({b['ndcg']:.3f}) "
            f"| {r['rec']:.1f}% ({r['ndcg']:.3f}) "
            f"| {s['rec']:.1f}% ({s['ndcg']:.3f}) "
            f"| {b['late_rec']:.1f}% → {s['late_rec']:.1f}% "
            f"| {s['hits'] - b['hits']:+d}篇 / {s['ndcg'] - b['ndcg']:+.3f} "
            f"| {st['judge']} |"
        )
    md.append("")

    for label, data, _ in loaded:
        md.extend([
            f"## 逐日明细：{label}",
            "",
            *_daily_table(data["days"]),
            "",
        ])

    md.extend(["## 溯源与复现信息", ""])
    for label, data, _ in loaded:
        md.append(
            f"- **{label}**：`model={data.get('model')}`，`noise={data.get('noise')}`，"
            f"`code_sha256={str(data.get('code_sha256', ''))[:12]}`，"
            f"`dataset_sha256={str(data.get('dataset_sha256', ''))[:12] or 'synthetic'}`"
        )
    md.append("")

    report_path = out_dir / "FINAL_EVAL_REPORT.md"
    report_path.write_text("\n".join(md), encoding="utf-8")
    return report_path


if __name__ == "__main__":
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("eval_reports")
    out = build_report(target_dir)
    print(f"✅ 最终汇总报告已生成：{out}")

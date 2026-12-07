#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${1:-/home/he/mica/.data/runtime.sqlite}"
OUT_DIR="eval_reports"
mkdir -p "$OUT_DIR"

echo "============================================================"
echo "🚀 Mica 一键全量评测启动"
echo "   数据库: $DB_PATH"
echo "   输出目录: $OUT_DIR/"
echo "============================================================"

echo -e "\n[1/4] 导出最新真实历史数据..."
python3 scripts/export_sim_dataset.py \
  --db "$DB_PATH" \
  --days 30 \
  --out "$OUT_DIR/real_dataset.json"

echo -e "\n[2/4] 跑「合成难例 + 规则桩」（0 Token，验架构与防漂移基线）..."
python3 scripts/sim_taste_sleep_14d.py \
  --days 14 --seed 42 \
  --output "$OUT_DIR/01_sim_stub.json"

echo -e "\n[3/4] 跑「真实数据 + 规则桩」（0 Token，验实时反馈基础召回）..."
python3 scripts/sim_taste_sleep_14d.py \
  --dataset "$OUT_DIR/real_dataset.json" \
  --output "$OUT_DIR/02_real_stub.json"

echo -e "\n[4/4] 跑「真实数据 + 真实大模型」（真刀真枪终极验收，耗时约几分钟）..."
python3 scripts/sim_taste_sleep_14d.py \
  --dataset "$OUT_DIR/real_dataset.json" \
  --real-llm \
  --source-db "$DB_PATH" \
  --output "$OUT_DIR/03_real_llm.json"

echo -e "\n============================================================"
echo "📊 最终汇总报告（一眼看懂版）"
echo "============================================================"

python3 - "$OUT_DIR" << 'PYEOF'
import json
import sys
import unicodedata
from pathlib import Path

out_dir = Path(sys.argv[1])
cases = [
    ("1. 合成难例 (规则桩)", out_dir / "01_sim_stub.json"),
    ("2. 真实数据 (规则桩)", out_dir / "02_real_stub.json"),
    ("3. 真实数据 (真 LLM)", out_dir / "03_real_llm.json"),
]

def w(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in ("F", "W") else 1 for c in s if not unicodedata.combining(c))

def pad(s: str, width: int, align: str = "left") -> str:
    n = max(0, width - w(s))
    if align == "right": return " " * n + s
    if align == "center": return " " * (n // 2) + s + " " * (n - n // 2)
    return s + " " * n

def render(headers, rows, aligns):
    widths = [max(w(h), *(w(r[i]) for r in rows)) for i, h in enumerate(headers)]
    top = "┌" + "┬".join("─" * (x + 2) for x in widths) + "┐"
    mid = "├" + "┼".join("─" * (x + 2) for x in widths) + "┤"
    bot = "└" + "┴".join("─" * (x + 2) for x in widths) + "┘"
    fmt = lambda r, al: "│" + "│".join(f" {pad(c, widths[i], al[i])} " for i, c in enumerate(r)) + "│"
    return "\n".join([top, fmt(headers, ["center"]*len(headers)), mid, *(fmt(r, aligns) for r in rows), bot])

rows = []
verdicts = {}

for label, path in cases:
    if not path.exists():
        continue
    data = json.loads(path.read_text(encoding="utf-8"))
    days = data["days"]
    cap = sum(d["ideal_relevant"] for d in days)
    valid = [d for d in days if d["ideal_relevant"] > 0]

    def stat(arm):
        hits = sum(d["metrics"][arm]["relevant"] for d in days)
        rec = (hits / cap * 100.0) if cap else 0.0
        ndcg = (sum(d["metrics"][arm]["ndcg"] for d in valid) / len(valid)) if valid else 0.0
        return hits, rec, ndcg

    bh, br, bn = stat("base")
    rh, rr, rn = stat("rt")
    sh, sr, sn = stat("sleep")

    if (sh > rh or sn > rn + 0.02) and (sh >= bh and sn >= bn):
        judge = "✅ 实时+睡梦均有效"
    elif rh > bh or rn > bn + 0.02:
        judge = "⚠️ 仅实时反馈有效"
    else:
        judge = "❌ 暂无明显提升"

    verdicts[label] = (bh, rh, sh, bn, rn, sn, cap, judge)
    rows.append([
        label,
        f"{len(days)}天/{cap}篇",
        f"{br:5.1f}% ({bn:.3f})",
        f"{rr:5.1f}% ({rn:.3f})",
        f"{sr:5.1f}% ({sn:.3f})",
        f"{sh - bh:+d}篇 / {sn - bn:+.3f}",
        judge,
    ])

headers = ["评测场景", "周期/上限", "无反馈 Recall(NDCG)", "仅实时 Recall(NDCG)", "实时+睡梦 Recall(NDCG)", "总提升(篇/NDCG)", "结论"]
print(render(headers, rows, ["left", "center", "center", "center", "center", "center", "left"]))

print("\n💡 一句话总结：")
real_llm = verdicts.get("3. 真实数据 (真 LLM)")
if real_llm:
    bh, rh, sh, bn, rn, sn, cap, judge = real_llm
    print(f"  · 最终看第 3 行【真实数据 + 真 LLM】：{judge}")
    print(f"  · 好文召回从 {bh}/{cap} 篇 → {sh}/{cap} 篇（NDCG@5: {bn:.3f} → {sn:.3f}）；")
    print(f"  · 其中「睡梦巩固」相比「仅实时反馈」的独立贡献为：{sh - rh:+d} 篇，NDCG {sn - rn:+.3f}。")
print(f"\n📁 完整明细已归档至 {out_dir}/ 目录。")
PYEOF
python3 scripts/build_eval_report.py "$OUT_DIR"

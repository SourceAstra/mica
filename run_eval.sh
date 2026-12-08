#!/usr/bin/env bash
# 一键全量评测：./run_eval.sh [full|stub] [DB路径]
#   full(默认)=含真模型终审，烧 Token；stub=0 Token 快回归（步骤 1-4 + 汇总）
# 产物分层：data/ 数据集与缓存 · sim/ 纵向回放 · abc/ 净增益验收 · 汇总=FINAL_EVAL_REPORT.md
set -euo pipefail

MODE="${1:-full}"
DB_PATH="${2:-/home/he/mica/.data/runtime.sqlite}"
R="scripts/eval_reports"
mkdir -p "$R/sim" "$R/abc" "$R/data"

echo "============================================================"
echo "🚀 Mica 评测产线 [$MODE]"
echo "   数据库: $DB_PATH"
echo "   产物:   $R/"
echo "============================================================"

echo -e "\n[1/5] 导出最新真实历史数据..."
python3 scripts/export_sim_dataset.py --db "$DB_PATH" --days 30 --out "$R/data/real_dataset.json"

echo -e "\n[2/5] 「合成难例+规则桩」（0 Token，验架构与防漂移基线）..."
python3 scripts/sim_taste_sleep_14d.py --days 14 --seed 42 --output "$R/sim/01_sim_stub.json"

echo -e "\n[3/5] 「真实数据+规则桩」（0 Token，验实时反馈基础召回）..."
python3 scripts/sim_taste_sleep_14d.py --dataset "$R/data/real_dataset.json" --output "$R/sim/02_real_stub.json"

echo -e "\n[4/5] 「ABC 净增益验收·桩」（0 Token，对照任务书交付线）..."
python3 scripts/abc_acceptance_eval.py --output "$R/abc/abc_acceptance.json"

if [ "$MODE" = "stub" ]; then
    python3 scripts/build_eval_report.py "$R" --table
    exit 0
fi

echo -e "\n[5/5] 「真模型终审」（烧 Token，约数分钟）：sim 03 + ABC 真模型..."
python3 scripts/sim_taste_sleep_14d.py --dataset "$R/data/real_dataset.json" --real-llm --source-db "$DB_PATH" --output "$R/sim/03_real_llm.json"
python3 scripts/abc_acceptance_eval.py --real-llm --source-db "$DB_PATH" --output "$R/abc/abc_real.json"

python3 scripts/build_eval_report.py "$R" --table

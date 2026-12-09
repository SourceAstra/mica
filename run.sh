#!/usr/bin/env bash
# 测试与评测统一入口：
#   ./run.sh                      全量 pytest 回归（junit 留档 scripts/eval_reports/unit/）
#   ./run.sh l1                   L1 门禁快跑
#   ./run.sh eval [stub|full] [DB路径]
#                                 评测产线（沿袭原 run_eval.sh，默认 full=真模型终审烧 Token；
#                                 stub=0 Token 快回归，末尾结构金线不达标退出 1）
#   ./run.sh <pytest 参数原样透传>
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
R="$ROOT/scripts/eval_reports"
mkdir -p "$R/sim" "$R/abc" "$R/data" "$R/unit"

case "${1:-all}" in
    all) cd "$ROOT/backend" && exec python3 -m pytest tests/ -q --junitxml="$R/unit/pytest_last.xml" ;;
    l1) cd "$ROOT/backend" && exec python3 -m pytest tests/test_l1_direction_matching.py tests/test_l1_fixed_panel.py -q ;;
    eval)
        shift
        MODE="${1:-full}"
        [[ "$MODE" == "stub" || "$MODE" == "full" ]] || { echo "用法: ./run.sh eval [stub|full] [DB路径]" >&2; exit 2; }
        DB_PATH="${2:-$ROOT/.data/runtime.sqlite}"
        echo "============================================================"
        echo "🚀 Mica 评测产线 [$MODE]"
        echo "   数据库: $DB_PATH"
        echo "   产物:   $R/"
        echo "============================================================"
        echo -e "\n[1/5] 导出最新真实历史数据..."
        python3 "$ROOT/scripts/export_sim_dataset.py" --db "$DB_PATH" --days 30 --out "$R/data/real_dataset.json"
        echo -e "\n[2/5] 「合成难例+规则桩」（0 Token，验架构与防漂移基线）..."
        python3 "$ROOT/scripts/sim_taste_sleep_14d.py" --days 14 --seed 42 --output "$R/sim/01_sim_stub.json"
        echo -e "\n[3/5] 「真实数据+规则桩」（0 Token，验实时反馈基础召回）..."
        python3 "$ROOT/scripts/sim_taste_sleep_14d.py" --dataset "$R/data/real_dataset.json" --output "$R/sim/02_real_stub.json"
        echo -e "\n[4/5] 「ABC 净增益验收·桩」（0 Token，对照任务书交付线）..."
        python3 "$ROOT/scripts/abc_acceptance_eval.py" --output "$R/abc/abc_acceptance.json"
        if [ "$MODE" = "stub" ]; then
            python3 "$ROOT/scripts/build_eval_report.py" "$R" --table --gate
            exit 0
        fi
        echo -e "\n[5/5] 「真模型终审」（烧 Token，约数分钟）：sim 03 + ABC 真模型..."
        python3 "$ROOT/scripts/sim_taste_sleep_14d.py" --dataset "$R/data/real_dataset.json" --real-llm --source-db "$DB_PATH" --output "$R/sim/03_real_llm.json"
        python3 "$ROOT/scripts/abc_acceptance_eval.py" --real-llm --source-db "$DB_PATH" --output "$R/abc/abc_real.json"
        python3 "$ROOT/scripts/build_eval_report.py" "$R" --table
        ;;
    *) cd "$ROOT/backend" && exec python3 -m pytest "$@" ;;
esac

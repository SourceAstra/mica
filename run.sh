#!/usr/bin/env bash
# 测试与评测统一入口，./run.sh help 查看全部功能分组。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
R="$ROOT/scripts/eval_reports"
mkdir -p "$R/sim" "$R/abc" "$R/data" "$R/unit"

# 统一 pytest 入口：$1 起为 pytest 参数
PY() { cd "$ROOT/backend" && exec python3 -m pytest "$@"; }

case "${1:-all}" in
    help|-h|--help)
        cat <<'EOF'
用法: ./run.sh [命令] [pytest 参数]

  （无参数/all）             全量 pytest 回归（junit 留档 scripts/eval_reports/unit/）
  help                       本帮助
  l1                         筛选 L1 门禁快跑（方向匹配+固定面板）
  tuning                     睡梦调优全套（单测/验收 8·9-16·17-23/A-C/发布门禁/评审修复/对抗/压测/真数据）
  sleep                      睡梦巩固与品味闭环（睡梦提示词契约/品味验收/v5.1 闭环/v6/L1 红蓝守卫）
  reading                    伴读（取文/笔记回链/提示词契约/网页原件抓取）
  im                         IM 通道与 AI 停止（飞书引擎/AI 操作可停止）
  sources                    信源与目录（时间窗/目录加载/默认升级）
  studio                     工坊与智库（审计定稿/专题重命名/研究课题）
  model                      模型池（应用池策略/模型探针）
  release                    发布前验收缺口套件（81 项跨端到端回归，离线约 6 秒）
  tsc                        前端 TypeScript 类型检查（tsc --noEmit）
  eval [stub|full] [DB路径]  评测产线（默认 full=真模型终审烧 Token；stub=0 Token 快回归，
                             末尾结构金线不达标退出 1）
  其他                       pytest 参数原样透传，如 ./run.sh tests/test_ai_stop.py -k stop

功能组可追加 pytest 参数，如 ./run.sh tuning -k exclude
EOF
        ;;
    all) PY tests/ -q --junitxml="$R/unit/pytest_last.xml" ;;
    tuning)
        shift; PY tests/test_sleep_tuning.py tests/test_sleep_tuning_acceptance_8.py \
            tests/test_sleep_tuning_acceptance_9_16.py tests/test_sleep_tuning_acceptance_17_23.py \
            tests/test_sleep_tuning_release_acceptance_A_C.py tests/test_sleep_tuning_release_gates.py \
            tests/test_sleep_tuning_review_fixes.py tests/test_sleep_tuning_adversarial.py \
            tests/test_sleep_tuning_stress.py tests/test_sleep_tuning_real_data.py "$@" ;;
    sleep)
        shift; PY tests/test_sleep_prompt_contract.py tests/test_taste_sleep_acceptance.py \
            tests/test_v5_1_taste_sleep_loop.py tests/test_reading_to_sleep_v6.py \
            tests/test_l1_guards.py "$@" ;;
    l1)
        shift; PY tests/test_l1_direction_matching.py tests/test_l1_fixed_panel.py "$@" ;;
    reading)
        shift; PY tests/test_reading_prepare.py tests/test_reading_note_backlink.py \
            tests/test_reader_prompts.py tests/test_web_capture.py "$@" ;;
    im)
        shift; PY tests/test_channels_engine.py tests/test_ai_stop.py "$@" ;;
    sources)
        shift; PY tests/test_sources_time_window.py tests/test_catalog_loader.py \
            tests/test_defaults_upgrade.py "$@" ;;
    studio)
        shift; PY tests/test_studio_audit.py tests/test_library_topic_rename.py \
            tests/test_research_topics.py "$@" ;;
    model)
        shift; PY tests/test_app_pool_strategy.py tests/test_model_probe.py "$@" ;;
    release)
        shift; PY tests/test_release_acceptance_gaps.py "$@" ;;
    tsc)
        cd "$ROOT/frontend" && exec npx tsc --noEmit ;;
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
    *) PY "$@" ;;
esac

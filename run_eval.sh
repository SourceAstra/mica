#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

REPORT_DIR="${MICA_EVAL_REPORT_DIR:-scripts/eval_reports}"
SOURCE_DB="${MICA_SOURCE_DB:-.data/runtime.sqlite}"
DAYS=7
SIM_SEED=42
LIVE_TAVILY=0

if [[ -n "${PYTHON_BIN:-}" ]]; then
  PY="$PYTHON_BIN"
elif [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PY="$ROOT_DIR/.venv/bin/python"
elif [[ -x "$ROOT_DIR/backend/.venv/bin/python" ]]; then
  PY="$ROOT_DIR/backend/.venv/bin/python"
else
  PY="python3"
fi

usage() {
  cat <<'EOF'
Mica 睡梦巩固 & 睡梦调优 统一评测入口

用法：
  ./run_eval.sh <子命令> [选项]

离线模拟子命令（不调真实大模型，0 Token，快速回归）：
  mock            一键纯模拟数据全套评估（sim + sleep + tuning + report --gate，默认 7 天）
  all             一键离线全量验收（api + mock）
  sim             多日推荐仿真（有方向 + 零配置双场景，支持 --days 7/14）
  sleep           睡梦巩固 ABC 净增益验收（4画像含零配置 + 影子转正 + 0泄漏，支持 --days 7/14）
  tuning          睡梦调优 5 场景闭环验收（匿名化/L1降噪/试采门禁/退避/防白屏）
  api             打包启动与核心 HTTP 接口健康检查
  unit            后端睡梦巩固/睡梦调优核心单元测试（结果留档至报告目录）
  report          汇总 Markdown 报告并打印终端框线总表（加 --gate 执统一金线）

真实大模型子命令（直连线上模型池，真正检验睡梦是否变聪明）：
  sleep-real      睡梦巩固 ABC 真模型验收（含高仿伪实证对抗，支持 --days N）
  tuning-real     睡梦调优 5 场景真模型验收（默认本地试采探针，加 --live-tavily 实测公网 Tavily）
  real-replay     从本地 runtime.sqlite 导出真实历史评阅并跑真 LLM 逐日回放（样本不足绝不补齐造假）
  real            一键真模型全套验收（sleep-real + tuning-real + real-replay + report）

维护子命令：
  clean           清理 scripts/eval_reports/ 评测产物
  help            显示本帮助

通用选项：
  --days N           配置睡梦巩固/仿真天数（默认：7，常用 7 或 14，同时作用于 sim / sleep / sleep-real）
  --seed N           指定 sim 随机种子（默认：42）
  --source-db PATH   指定线上 runtime.sqlite 路径（默认：.data/runtime.sqlite，亦可用 MICA_SOURCE_DB）
  --live-tavily      仅用于 tuning-real：场景 3b 真实联网调用 Tavily 试采
  --gate             仅用于 report：额外执行统一验收金线（不通过返回非 0）

常用示例：
  ./run_eval.sh mock --days 7                           # 7 天纯模拟全套评估（不调真实模型）
  ./run_eval.sh mock --days 14                          # 14 天纯模拟全套评估（不调真实模型）
  ./run_eval.sh sleep --days 14                         # 仅跑 14 天睡梦巩固 ABC（不调真实模型）
  ./run_eval.sh tuning                                  # 仅跑睡梦调优 5 场景（不调真实模型）
  ./run_eval.sh real --days 7                           # 可选：真模型验收（默认读 .data/runtime.sqlite）
EOF
}

require_source_db() {
  if [[ ! -f "$SOURCE_DB" ]]; then
    echo "❌ 找不到线上数据库：$SOURCE_DB" >&2
    echo "   请通过 --source-db <路径> 或环境变量 MICA_SOURCE_DB 指定你的 runtime.sqlite" >&2
    exit 1
  fi
}

cmd_api() {
  echo "▶ [api] 检查打包启动与核心 HTTP 接口..."
  PYTHONPATH=backend "$PY" scripts/verify-packaged-api.py
}

cmd_unit() {
  echo "▶ [unit] 运行睡梦巩固 / 睡梦调优核心单元测试..."
  mkdir -p "$REPORT_DIR/unit"
  PYTHONPATH=backend "$PY" -m pytest \
    backend/tests/test_v5_1_taste_sleep_loop.py \
    backend/tests/test_sleep_tuning.py \
    --junitxml="$REPORT_DIR/unit/pytest_last.xml"
}

cmd_sim() {
  echo "▶ [sim] 运行多日模拟仿真（有方向 + 零配置，days=${DAYS}, seed=${SIM_SEED}，0 Token）..."
  "$PY" scripts/sim_taste_sleep_14d.py \
    --days "$DAYS" --seed "$SIM_SEED" \
    --output "$REPORT_DIR/sim/01_sim_stub.json"
  "$PY" scripts/sim_taste_sleep_14d.py \
    --days "$DAYS" --seed "$SIM_SEED" --zero-config \
    --output "$REPORT_DIR/sim/02_real_stub.json"
}

cmd_sleep() {
  echo "▶ [sleep] 运行睡梦巩固 ABC 净增益验收（离线模拟，days=${DAYS}，0 Token）..."
  "$PY" scripts/abc_acceptance_eval.py \
    --days "$DAYS" \
    --output "$REPORT_DIR/abc/abc_acceptance.json"
}

cmd_sleep_real() {
  require_source_db
  echo "▶ [sleep-real] 运行睡梦巩固 ABC 净增益验收（真实大模型，days=${DAYS}，db=${SOURCE_DB}）..."
  "$PY" scripts/abc_acceptance_eval.py \
    --days "$DAYS" --real-llm --source-db "$SOURCE_DB" \
    --output "$REPORT_DIR/abc/abc_real.json"
}

cmd_tuning() {
  echo "▶ [tuning] 运行睡梦调优 5 场景闭环验收（离线模拟，0 Token）..."
  "$PY" scripts/eval_sleep_tuning.py \
    --output "$REPORT_DIR/tuning/sleep_tuning_eval.json"
}

cmd_tuning_real() {
  require_source_db
  echo "▶ [tuning-real] 运行睡梦调优 5 场景闭环验收（真实大模型，db=${SOURCE_DB}）..."
  local extra=()
  if [[ "$LIVE_TAVILY" -eq 1 ]]; then
    extra+=(--live-tavily)
  fi
  "$PY" scripts/eval_sleep_tuning.py \
    --real-llm --source-db "$SOURCE_DB" \
    --output "$REPORT_DIR/tuning/sleep_tuning_real.json" \
    "${extra[@]}"
}

cmd_real_replay() {
  local allow_insufficient="${1:-0}"
  require_source_db
  local dataset_path="$REPORT_DIR/data/real_dataset.json"
  echo "▶ [real-replay] 从本地数据库导出真实历史评阅样本（db=${SOURCE_DB}, days=${DAYS}）..."
  set +e
  "$PY" scripts/export_real_eval_dataset.py \
    --source-db "$SOURCE_DB" --days "$DAYS" --output "$dataset_path"
  local rc=$?
  set -e
  if [[ "$rc" -eq 3 ]]; then
    echo "ℹ️  真实历史评阅样本尚不足以构成对照回放，按实事求是原则跳过（不补齐不造假）。"
    if [[ "$allow_insufficient" -eq 1 ]]; then
      return 0
    fi
    return 3
  elif [[ "$rc" -ne 0 ]]; then
    return "$rc"
  fi
  echo "▶ [real-replay] 使用真实历史数据 + 真实大模型运行逐日回放..."
  "$PY" scripts/sim_taste_sleep_14d.py \
    --dataset "$dataset_path" --real-llm --no-cache --source-db "$SOURCE_DB" \
    --output "$REPORT_DIR/sim/03_real_llm.json"
}

cmd_report() {
  local run_gate="${1:-0}"
  echo "▶ [report] 生成汇总报告与终端总表..."
  if [[ "$run_gate" -eq 1 ]]; then
    "$PY" scripts/build_eval_report.py "$REPORT_DIR" --table --gate
  else
    "$PY" scripts/build_eval_report.py "$REPORT_DIR" --table
  fi
}

cmd_clean() {
  rm -rf "$REPORT_DIR"
  echo "✅ 已清理评测产物目录：$REPORT_DIR"
}

CMD="${1:-help}"
if [[ $# -gt 0 ]]; then
  shift
fi

DO_GATE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source-db)
      SOURCE_DB="${2:?--source-db 需要指定路径}"
      shift 2
      ;;
    --days)
      DAYS="${2:?--days 需要指定天数（如 7 或 14）}"
      shift 2
      ;;
    --seed)
      SIM_SEED="${2:?--seed 需要指定种子}"
      shift 2
      ;;
    --live-tavily)
      LIVE_TAVILY=1
      shift
      ;;
    --gate)
      DO_GATE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "❌ 未知参数：$1" >&2
      echo "   运行 ./run_eval.sh help 查看用法" >&2
      exit 2
      ;;
  esac
done

case "$CMD" in
  api)         cmd_api ;;
  unit)        cmd_unit ;;
  sim)         cmd_sim ;;
  sleep)       cmd_sleep ;;
  sleep-real)  cmd_sleep_real ;;
  tuning)      cmd_tuning ;;
  tuning-real) cmd_tuning_real ;;
  real-replay) cmd_real_replay 0 ;;
  report)      cmd_report "$DO_GATE" ;;
  mock)
    cmd_sim
    cmd_sleep
    cmd_tuning
    cmd_report 1
    ;;
  all)
    cmd_api
    cmd_sim
    cmd_sleep
    cmd_tuning
    cmd_report 1
    ;;
  real)
    rc=0
    cmd_sleep_real || rc=$?
    cmd_tuning_real || rc=$?
    cmd_real_replay 1 || rc=$?
    cmd_report 0 || rc=$?
    exit "$rc"
    ;;
  clean)       cmd_clean ;;
  help|-h|--help) usage ;;
  *)
    echo "❌ 未知子命令：$CMD" >&2
    usage >&2
    exit 2
    ;;
esac

#!/usr/bin/env bash
# 测试入口：./run.sh 全量回归 | ./run.sh l1 L1 门禁快跑 | ./run.sh <pytest 参数原样透传>
set -e
cd "$(dirname "$0")/backend"
case "${1:-all}" in
    all) python3 -m pytest tests/ -q --junitxml=../scripts/eval_reports/unit/pytest_last.xml ;;
    l1) python3 -m pytest tests/test_l1_direction_matching.py tests/test_l1_fixed_panel.py -q ;;
    *) python3 -m pytest "$@" ;;
esac

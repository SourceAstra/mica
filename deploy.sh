#!/bin/bash
set -euo pipefail

# 用法 ./deploy.sh [deploy|status|stop] [PORT] [--skip-build]；前端源码未变时自动跳过构建
MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PORT=8961
ACTION=deploy
SKIP_BUILD=false
for arg in "$@"; do
    case "$arg" in
        deploy|status|stop) ACTION="$arg" ;;
        --skip-build) SKIP_BUILD=true ;;
        *) PORT="$arg" ;;
    esac
done

FRONTEND_DIR="$MICA_ROOT/frontend"
FRONTEND_DIST="$FRONTEND_DIR/build"
LOG_DIR="$MICA_ROOT/logs"
MICA_LOG="$LOG_DIR/mica.log"
URL="http://127.0.0.1:${PORT}"

# 只认本工作区的 uvicorn：cwd 校验防误杀 deb 实例（8970）与其他项目
workspace_pids() {
    local pid
    for pid in $(pgrep -f "^python3 -m uvicorn mica\.[[:alnum:]_]+:app --host 127\.0\.0\.1 --port ${PORT}( |$)" || true); do
        if [[ "$(readlink "/proc/${pid}/cwd" 2>/dev/null)" == "$MICA_ROOT/backend" ]]; then
            printf '%s\n' "$pid"
        fi
    done
}

stop_workspace() {
    local pid
    for pid in $(workspace_pids); do
        kill "$pid" 2>/dev/null || true
    done
    for _ in {1..15}; do
        if [[ -z "$(workspace_pids)" ]]; then
            return 0
        fi
        sleep 1
    done
    printf '%s\n' '工作区尚未停止，请检查服务日志。' >&2
    return 1
}

health() {
    curl --noproxy '*' --max-time 2 -fsS "$URL/api/v1/health"
}

if [[ "$ACTION" == status ]]; then
    health && printf '\n'
    exit $?
fi

mkdir -p "$LOG_DIR"
exec 8>"$LOG_DIR/deploy.lock"
if ! flock -n 8; then
    printf '%s\n' '已有部署或停止操作正在执行。' >&2
    exit 1
fi

if [[ "$ACTION" == stop ]]; then
    stop_workspace
    exit 0
fi

frontend_hash() {
    (cd "$FRONTEND_DIR" && find src index.html logo public package.json package-lock.json vite.config.ts tsconfig.json -type f 2>/dev/null \
        | LC_ALL=C sort | xargs -r sha256sum | sha256sum | cut -d' ' -f1)
}

BUILD_STAGE=""
if [[ "$SKIP_BUILD" == false ]]; then
    HASH=$(frontend_hash)
    if [[ "$(cat "$FRONTEND_DIST/.build-stamp" 2>/dev/null)" == "$HASH" ]]; then
        printf '%s\n' '前端源码未变，跳过构建。'
    else
        BUILD_STAGE=$(mktemp -d "$FRONTEND_DIR/.deploy-build.XXXXXX")
        (
            cd "$FRONTEND_DIR"
            if [[ ! -d node_modules ]]; then
                npm ci
            fi
            npm run build -- --outDir "$BUILD_STAGE/output"
        )
        if [[ ! -s "$BUILD_STAGE/output/index.html" ]]; then
            printf '前端构建未产出 index.html，新产物保留在 %s\n' "$BUILD_STAGE" >&2
            exit 1
        fi
        printf '%s\n' "$HASH" > "$BUILD_STAGE/output/.build-stamp"
    fi
fi

stop_workspace
if [[ -n "$BUILD_STAGE" ]]; then
    rm -rf -- "$FRONTEND_DIST"
    mv -T -- "$BUILD_STAGE/output" "$FRONTEND_DIST"
    rm -rf -- "$BUILD_STAGE"
fi

(
    cd "$MICA_ROOT/backend"
    exec 8>&-
    exec nohup python3 -m uvicorn mica.main:app --host 127.0.0.1 --port "$PORT" --no-proxy-headers --no-access-log
) >>"$MICA_LOG" 2>&1 &
mica_pid=$!

for (( attempt=0; attempt<15; attempt++ )); do
    if ! kill -0 "$mica_pid" 2>/dev/null; then
        break
    fi
    if result=$(health 2>/dev/null) && [[ "$result" == *'"app":"mica"'* ]] && kill -0 "$mica_pid" 2>/dev/null; then
        printf 'Mica %s/\n日志 %s\n' "$URL" "$MICA_LOG"
        exit 0
    fi
    sleep 1
done
printf 'Mica 未就绪，日志 %s\n' "$MICA_LOG" >&2
tail -n 20 "$MICA_LOG" >&2
exit 1

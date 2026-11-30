#!/bin/bash
set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PORT=8961
ACTION=deploy
SKIP_BUILD=false

for arg in "$@"; do
    case "$arg" in
        deploy|status|stop) ACTION="$arg" ;;
        --skip-build) SKIP_BUILD=true ;;
        -h|--help)
            printf '%s\n' '用法 ./deploy.sh [deploy|status|stop] [PORT] [--skip-build]'
            exit 0
            ;;
        *)
            if [[ "$arg" =~ ^[1-9][0-9]{0,4}$ ]] && (( arg <= 65535 )); then
                PORT="$arg"
            else
                printf '未知参数 %s\n' "$arg" >&2
                exit 1
            fi
            ;;
    esac
done

FRONTEND_DIR="$MICA_ROOT/frontend"
FRONTEND_DIST="$FRONTEND_DIR/build"
LOG_DIR="$MICA_ROOT/logs"
MICA_LOG="$LOG_DIR/mica-${PORT}.log"
URL="http://127.0.0.1:${PORT}"

find_workspace_pids() {
    local pid
    for pid in $(pgrep -f "^python3 -m uvicorn mica\.[[:alnum:]_]+:app --host 127\.0\.0\.1 --port ${PORT}( |$)" || true); do
        if [[ "$(readlink "/proc/${pid}/cwd" 2>/dev/null)" == "$MICA_ROOT/backend" ]]; then
            printf '%s\n' "$pid"
        fi
    done
}

stop_workspace() {
    local pid attempt
    local -a pids=()
    mapfile -t pids < <(find_workspace_pids)
    if (( ${#pids[@]} == 0 )); then
        return
    fi
    for pid in "${pids[@]}"; do
        kill "$pid" 2>/dev/null || true
    done
    for (( attempt=0; attempt<15; attempt++ )); do
        if [[ -z "$(find_workspace_pids)" ]]; then
            return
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

BUILD_STAGE=""
cleanup_frontend_build() {
    if [[ -z "$BUILD_STAGE" ]]; then
        return
    fi
    if [[ -e "$BUILD_STAGE/previous" && ! -e "$FRONTEND_DIST" ]]; then
        if ! mv -T -- "$BUILD_STAGE/previous" "$FRONTEND_DIST"; then
            printf '上一份前端产物位于 %s/previous\n' "$BUILD_STAGE" >&2
            return
        fi
    fi
    rm -rf -- "$BUILD_STAGE"
}
trap cleanup_frontend_build EXIT

if [[ "$SKIP_BUILD" == false ]]; then
    BUILD_STAGE=$(mktemp -d "$FRONTEND_DIR/.deploy-build.XXXXXX")
    (
        cd "$FRONTEND_DIR"
        if [[ ! -d node_modules ]]; then
            npm ci
        fi
        npm run build -- --outDir "$BUILD_STAGE/output"
    )
    BUILT_INDEX="$BUILD_STAGE/output/index.html"
else
    BUILT_INDEX="$FRONTEND_DIST/index.html"
fi
if [[ ! -s "$BUILT_INDEX" ]]; then
    printf '找不到前端产物 %s\n' "$BUILT_INDEX" >&2
    exit 1
fi

stop_workspace
if [[ -n "$BUILD_STAGE" ]]; then
    if [[ -e "$FRONTEND_DIST" ]]; then
        mv -T -- "$FRONTEND_DIST" "$BUILD_STAGE/previous"
    fi
    mv -T -- "$BUILD_STAGE/output" "$FRONTEND_DIST"
fi

(
    cd "$MICA_ROOT/backend"
    exec 8>&-
    exec nohup python3 -m uvicorn mica.main:app --host 127.0.0.1 --port "$PORT" --no-proxy-headers --no-access-log
) >"$MICA_LOG" 2>&1 &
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

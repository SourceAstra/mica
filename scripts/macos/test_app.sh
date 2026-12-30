#!/bin/bash
# Mica macOS 启动器的验收测试。
#
# 用法:
#   test_app.sh <Mica 可执行文件> <Mica.app>                      测试打包后的应用（含访达方式启动、自检）
#   test_app.sh "<python> <macos_app.py>" "" <frontend/build>     测试源码模式（启动器本身）
#
# 覆盖：启动与正常退出、页面与接口、数据落点、重复启动、同端口已有实例、端口被占用；
# 打包后的应用另测：依赖自检、应用包未被写入、经 LaunchServices 启动（等同访达双击）。
# 例：scripts/macos/test_app.sh dist/macos/dist/Mica.app/Contents/MacOS/Mica dist/macos/dist/Mica.app
set -uo pipefail

RUNNER="${1:?用法见文件头}"
BUNDLE="${2:-}"
FRONTEND="${3:-}"
T="$(mktemp -d /tmp/mica-app-test.XXXXXX)"
PASS=0
FAIL=0

ok() { PASS=$((PASS + 1)); printf '  PASS  %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  FAIL  %s\n' "$1"; }
health() { curl --noproxy '*' --max-time 2 -fsS "http://127.0.0.1:$1/api/v1/health" 2>/dev/null; }
wait_health() {
    local i
    for i in $(seq 1 "${2:-40}"); do
        health "$1" >/dev/null 2>&1 && return 0
        kill -0 "$3" 2>/dev/null || return 1
        sleep 1
    done
    return 1
}
wait_gone() {
    local i
    for i in $(seq 1 "${2:-25}"); do
        kill -0 "$1" 2>/dev/null || return 0
        sleep 1
    done
    return 1
}
start() {  # start <端口> <数据目录> <日志> [额外参数...] → 设置 PID
    local port="$1" data="$2" log="$3"
    shift 3
    MICA_MACOS_STATE_DIR="$T/state" MICA_FRONTEND_DIR="$FRONTEND" $RUNNER \
        --port "$port" --data-dir "$data" "$@" >"$log" 2>&1 &
    PID=$!
}
check() {  # check <描述> <条件表达式...>
    local what="$1"
    shift
    if eval "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi
}
expect_status() {  # expect_status <URL> <期望状态码> <描述>
    local code
    code="$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' "$1")"
    if [ "$code" = "$2" ]; then ok "$3"; else bad "$3（实际 HTTP ${code}）"; fi
}
expected_browser() {  # 本机装了哪个就该发现哪个：Chrome → Edge → Chromium（与启动器的探测顺序一致）
    local name
    for name in "Google Chrome" "Microsoft Edge" "Chromium"; do
        if [ -f "/Applications/$name.app/Contents/MacOS/$name" ]; then
            printf '/Applications/%s.app/Contents/MacOS/%s' "$name" "$name"
            return
        fi
    done
}

touch "$T/marker"
echo "== 1. 启动、页面与接口、正常退出 =="
start 8962 "$T/data-a" "$T/a.log"
if wait_health 8962 40 "$PID"; then ok "服务就绪"; else bad "服务就绪（日志见 $T/a.log）"; fi
check "健康检查返回 mica" "health 8962 | grep -q '\"app\":\"mica\"'"
expect_status "http://127.0.0.1:8962/" 200 "首页可访问"
ASSET="$(curl --noproxy '*' -s http://127.0.0.1:8962/ | grep -o '/assets/[^"]*' | head -1)"
if [ -n "$ASSET" ]; then
    expect_status "http://127.0.0.1:8962$ASSET" 200 "前端资源可访问"
else
    bad "首页里找不到前端资源引用"
fi
check "初始化接口可用" "curl --noproxy '*' -s http://127.0.0.1:8962/api/v1/onboarding | grep -q '\"active\"'"
if [ -n "$BUNDLE" ]; then
    check "应用包内没有被写入任何文件" "[ -z \"\$(find \"$BUNDLE\" -newer \"$T/marker\" -type f 2>/dev/null | head -1)\" ]"
    check "应用包内没有生成 .data 目录" "[ ! -e \"$BUNDLE/Contents/MacOS/.data\" ]"
fi
check "数据落在指定的数据目录" "[ -f \"$T/data-a/runtime.sqlite\" ]"
check "锁文件落在状态目录" "[ -n \"\$(ls \"$T/state/locks\" 2>/dev/null)\" ]"
kill -TERM "$PID"
if wait_gone "$PID"; then ok "收到退出信号后自行结束"; else bad "收到退出信号后自行结束"; kill -9 "$PID" 2>/dev/null; fi
wait "$PID" 2>/dev/null; CODE=$?
check "退出码为 0（${CODE}）" "[ "$CODE" = 0 ]"
check "服务按正常流程收尾" "grep -q 'Application shutdown complete' \"$T/a.log\""
check "端口已释放" "! health 8962"

echo "== 2. 重复启动 =="
start 8962 "$T/data-a" "$T/b.log"
wait_health 8962 40 "$PID" && ok "首个实例就绪" || bad "首个实例就绪"
FIRST="$PID"
start 8962 "$T/data-a" "$T/c.log"
SECOND="$PID"
if wait_gone "$SECOND" 10; then ok "第二个实例立即退出"; else bad "第二个实例没有退出"; kill -9 "$SECOND" 2>/dev/null; fi
wait "$SECOND" 2>/dev/null; CODE=$?
check "第二个实例退出码为 0（${CODE}）" "[ "$CODE" = 0 ]"
check "首个实例仍在服务" "health 8962"
kill -TERM "$FIRST"; wait_gone "$FIRST" || kill -9 "$FIRST" 2>/dev/null; wait "$FIRST" 2>/dev/null

echo "== 3. 端口占用 =="
if health 8961 2>/dev/null | grep -q '"app":"mica"'; then
    start 8961 "$T/data-c" "$T/d.log"
    if wait_gone "$PID" 10; then ok "同端口已有 Mica 时立即退出"; else bad "同端口已有 Mica 时没有退出"; kill -9 "$PID" 2>/dev/null; fi
    wait "$PID" 2>/dev/null; CODE=$?
    check "退出码为 0（${CODE}）" "[ "$CODE" = 0 ]"
    check "日志说明已有实例在运行" "grep -q '已有 Mica 在运行' \"$T/d.log\""
else
    echo "  SKIP  8961 上没有 Mica 实例，跳过「同端口已有实例」"
fi
python3 -m http.server 8964 --bind 127.0.0.1 >/dev/null 2>&1 &
DUMMY=$!
sleep 1
start 8964 "$T/data-d" "$T/e.log"
if wait_gone "$PID" 20; then ok "端口被其它程序占用时自行退出"; else bad "端口被其它程序占用时没有退出"; kill -9 "$PID" 2>/dev/null; fi
wait "$PID" 2>/dev/null; CODE=$?
check "退出码非 0（${CODE}）" "[ "$CODE" != 0 ]"
check "日志说明端口被占用" "grep -q '已被其它程序占用' \"$T/e.log\""
kill "$DUMMY" 2>/dev/null; wait "$DUMMY" 2>/dev/null

if [ -n "$BUNDLE" ]; then
    echo "== 4. 依赖自检 =="
    if "$BUNDLE/Contents/MacOS/Mica" --self-check --report "$T/self-check.txt" 2>/dev/null; then
        ok "$(head -1 "$T/self-check.txt")"
    else
        bad "自检失败"; sed 's/^/        /' "$T/self-check.txt"
    fi

    echo "== 5. 经 LaunchServices 以精简环境启动（等同访达双击） =="
    # 从终端直接 open 会让应用继承终端的环境变量，测不出访达启动的真实情况；这里清空环境再启动。
    rm -rf "$T/state"
    env -i HOME="$HOME" USER="$USER" PATH=/usr/bin:/bin:/usr/sbin:/sbin TMPDIR="${TMPDIR:-/tmp}" \
        open -n -W --env "MICA_MACOS_STATE_DIR=$T/state" "$BUNDLE" --args --port 8963 --data-dir "$T/data-gui" &
    OPENER=$!
    GUI_PID=""
    for i in $(seq 1 40); do
        GUI_PID="$(pgrep -f "$BUNDLE/Contents/MacOS/Mica --port 8963" | head -1)"
        [ -n "$GUI_PID" ] && health 8963 >/dev/null 2>&1 && break
        sleep 1
    done
    if [ -n "$GUI_PID" ] && health 8963 >/dev/null 2>&1; then ok "服务就绪"; else bad "服务就绪"; fi
    check "无控制台时日志落到了状态目录" "grep -q '\\[mica-macos\\] 启动' \"$T/state/logs/mica.log\""
    expect_status "http://127.0.0.1:8963/" 200 "界面可访问"
    check "数据落在 Application Support 约定的位置下" "[ -f \"$T/data-gui/runtime.sqlite\" ]"
    if [ -d /opt/homebrew/bin ]; then
        check "精简环境下补全了 PATH" "grep -q 'PATH 补全：.*opt/homebrew/bin' \"$T/state/logs/mica.log\""
    else
        echo "  SKIP  未安装 Homebrew，跳过「补全 PATH」"
    fi
    BROWSER="$(expected_browser)"
    if [ -n "$BROWSER" ]; then
        check "精简环境下找到了已安装的浏览器内核" "grep -qF \"浏览器内核：$BROWSER\" \"$T/state/logs/mica.log\""
    else
        echo "  SKIP  未安装 Chrome / Edge / Chromium，跳过「浏览器内核」"
    fi
    if [ -n "$GUI_PID" ]; then
        kill -TERM "$GUI_PID"
        if wait_gone "$GUI_PID"; then ok "退出信号被菜单栏事件循环处理"; else bad "退出信号没有生效"; kill -9 "$GUI_PID" 2>/dev/null; fi
    fi
    wait "$OPENER" 2>/dev/null
    check "日志记录了完整退出流程" "grep -q '收到信号' \"$T/state/logs/mica.log\" && grep -q '已退出' \"$T/state/logs/mica.log\""
    check "应用包内没有被写入任何文件" "[ -z \"\$(find \"$BUNDLE\" -newer \"$T/marker\" -type f 2>/dev/null | head -1)\" ]"
fi

echo
printf '结果: %d 项通过, %d 项失败（测试目录 %s）\n' "$PASS" "$FAIL" "$T"
[ "$FAIL" = 0 ]

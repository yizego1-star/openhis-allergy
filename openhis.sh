#!/bin/zsh

set -u

SCRIPT_DIR="${0:A:h}"
REPO_DIR="$SCRIPT_DIR/openhis-itai-pro"
BACKEND_DIR="$REPO_DIR/openhis-health-opensource"
FRONTEND_DIR="$REPO_DIR/openhis-pro-ui"
REVIEW_DIR="$SCRIPT_DIR/allergy-case-workspace"
RUNTIME_DIR="$SCRIPT_DIR/.openhis-runtime"
LOCAL_ENV="$SCRIPT_DIR/.env.local"
BACKEND_JAR="$BACKEND_DIR/whale-health/health-app/target/health-app-2.0.8.jar"
JAVA_BIN="/opt/homebrew/opt/openjdk@17/bin/java"
POSTGRES_CONTAINER="openhis-postgres"
BACKEND_LABEL="local.openhis.backend"
FRONTEND_LABEL="local.openhis.frontend"
REVIEW_LABEL="local.openhis.allergy-review"
BACKEND_PLIST="$RUNTIME_DIR/$BACKEND_LABEL.plist"
FRONTEND_PLIST="$RUNTIME_DIR/$FRONTEND_LABEL.plist"
REVIEW_PLIST="$RUNTIME_DIR/$REVIEW_LABEL.plist"

mkdir -p "$RUNTIME_DIR"

write_launch_agents() {
  cat >"$BACKEND_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$BACKEND_LABEL</string>
  <key>ProgramArguments</key><array>
  <string>/bin/zsh</string><string>-c</string>
  <string>set -a; source "\$1" || exit; set +a; exec "\$2" -jar "\$3"</string>
  <string>openhis-backend</string><string>$LOCAL_ENV</string><string>$JAVA_BIN</string><string>$BACKEND_JAR</string>
</array>
  <key>WorkingDirectory</key><string>$BACKEND_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$RUNTIME_DIR/backend.log</string>
  <key>StandardErrorPath</key><string>$RUNTIME_DIR/backend.log</string>
</dict></plist>
EOF

  cat >"$FRONTEND_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$FRONTEND_LABEL</string>
  <key>ProgramArguments</key><array><string>/opt/homebrew/bin/pnpm</string><string>dev:ele</string></array>
  <key>WorkingDirectory</key><string>$FRONTEND_DIR</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>JAVA_HOME</key><string>/opt/homebrew/opt/openjdk@17</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$RUNTIME_DIR/frontend.log</string>
  <key>StandardErrorPath</key><string>$RUNTIME_DIR/frontend.log</string>
</dict></plist>
EOF

  cat >"$REVIEW_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$REVIEW_LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>$REVIEW_DIR/review_app/server.py</string><string>--port</string><string>8765</string></array>
  <key>WorkingDirectory</key><string>$REVIEW_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$RUNTIME_DIR/allergy-review.log</string>
  <key>StandardErrorPath</key><string>$RUNTIME_DIR/allergy-review.log</string>
</dict></plist>
EOF
}

launch_agent() {
  local label="$1"
  local plist="$2"
  launchctl bootout "gui/$UID/$label" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$UID" "$plist"
}

port_pid() {
  lsof -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -1
}

wait_for_url() {
  local url="$1"
  local name="$2"
  local attempts=60
  local i=1
  while (( i <= attempts )); do
    if curl -fsS "$url" >/dev/null 2>&1; then
      echo "✓ $name 已就绪"
      return 0
    fi
    sleep 1
    (( i++ ))
  done
  echo "✗ $name 未在 60 秒内就绪，请查看日志"
  return 1
}

start_docker() {
  if ! docker info >/dev/null 2>&1; then
    echo "正在启动 Docker Desktop..."
    open -a Docker
    local i=1
    while (( i <= 60 )); do
      docker info >/dev/null 2>&1 && break
      sleep 1
      (( i++ ))
    done
  fi

  if ! docker info >/dev/null 2>&1; then
    echo "Docker 未启动，请先手动打开 Docker Desktop。"
    return 1
  fi

  if docker container inspect "$POSTGRES_CONTAINER" >/dev/null 2>&1; then
    docker start "$POSTGRES_CONTAINER" >/dev/null
  else
    echo "首次创建 PostgreSQL 16 容器..."
    docker run -d --name "$POSTGRES_CONTAINER" --restart unless-stopped \
      -e POSTGRES_DB=whale \
      -e POSTGRES_USER=postgres \
      -e POSTGRES_PASSWORD \
      -p 127.0.0.1:5432:5432 \
      -v openhis-postgres-data:/var/lib/postgresql/data \
      --health-cmd='pg_isready -U postgres -d whale' \
      --health-interval=5s --health-timeout=3s --health-retries=20 \
      postgres:16 >/dev/null
  fi
  echo "✓ PostgreSQL 已启动"
}

start_backend() {
  local existing_pid
  existing_pid="$(port_pid 8081)"
  if [[ -n "$existing_pid" ]]; then
    echo "✓ 后端已在运行（PID $existing_pid）"
    return 0
  fi
  if [[ ! -f "$BACKEND_JAR" ]]; then
    echo "缺少后端构建产物：$BACKEND_JAR"
    echo "请先在 $BACKEND_DIR 执行 Maven 构建。"
    return 1
  fi
  if [[ ! -x "$JAVA_BIN" ]]; then
    echo "未找到 JDK 17：$JAVA_BIN"
    return 1
  fi
  write_launch_agents
  : >"$RUNTIME_DIR/backend.log"
  launch_agent "$BACKEND_LABEL" "$BACKEND_PLIST" || return 1
  echo "后端启动中（日志：$RUNTIME_DIR/backend.log）"
  wait_for_url "http://localhost:8081/actuator/health" "后端"
}

start_frontend() {
  local existing_pid
  existing_pid="$(port_pid 5778)"
  if [[ -n "$existing_pid" ]]; then
    echo "✓ 前端已在运行（PID $existing_pid）"
    return 0
  fi
  write_launch_agents
  : >"$RUNTIME_DIR/frontend.log"
  launch_agent "$FRONTEND_LABEL" "$FRONTEND_PLIST" || return 1
  echo "前端启动中（日志：$RUNTIME_DIR/frontend.log）"
  wait_for_url "http://localhost:5778/" "前端"
}

start_review() {
  local existing_pid
  existing_pid="$(port_pid 8765)"
  if [[ -n "$existing_pid" ]]; then
    echo "✓ 过敏专科与病例审核服务已在运行（PID $existing_pid）"
    return 0
  fi
  write_launch_agents
  : >"$RUNTIME_DIR/allergy-review.log"
  launch_agent "$REVIEW_LABEL" "$REVIEW_PLIST" || return 1
  echo "过敏专科与病例审核服务启动中（日志：$RUNTIME_DIR/allergy-review.log）"
  wait_for_url "http://127.0.0.1:8765/api/health" "过敏专科与病例审核服务"
}

stop_agent() {
  local label="$1"
  local name="$2"
  if launchctl print "gui/$UID/$label" >/dev/null 2>&1; then
    launchctl bootout "gui/$UID/$label" >/dev/null 2>&1
    echo "✓ $name 已停止"
  fi
}

show_status() {
  local db_status backend_pid frontend_pid review_pid
  db_status="$(docker inspect -f '{{.State.Status}}' "$POSTGRES_CONTAINER" 2>/dev/null || echo absent)"
  backend_pid="$(port_pid 8081)"
  frontend_pid="$(port_pid 5778)"
  review_pid="$(port_pid 8765)"
  echo "PostgreSQL: $db_status"
  if [[ -n "$backend_pid" ]]; then echo "后端 8081: 运行中，PID $backend_pid"; else echo "后端 8081: 未运行"; fi
  if [[ -n "$frontend_pid" ]]; then echo "前端 5778: 运行中，PID $frontend_pid"; else echo "前端 5778: 未运行"; fi
  if [[ -n "$review_pid" ]]; then echo "审核服务 8765: 运行中，PID $review_pid"; else echo "审核服务 8765: 未运行"; fi
  echo "访问地址: http://localhost:5778"
  echo "过敏反应科: http://localhost:5778/allergy/department"
  echo "病例审核: http://localhost:5778/allergy/case-review"
}

case "${1:-start}" in
  start)
    if [[ ! -r "$LOCAL_ENV" ]]; then
      echo "请先创建本地配置 $LOCAL_ENV"
      exit 1
    fi
    source "$LOCAL_ENV" || exit 1
    : "${DB_PASSWORD:?请在 .env.local 设置 DB_PASSWORD}"
    : "${JWT_SECRET:?请在 .env.local 设置 JWT_SECRET}"
    export POSTGRES_PASSWORD="$DB_PASSWORD"
    start_docker && start_backend && start_review && start_frontend
    echo
    show_status
    ;;
  stop)
    stop_agent "$FRONTEND_LABEL" "前端"
    stop_agent "$REVIEW_LABEL" "过敏病例审核服务"
    stop_agent "$BACKEND_LABEL" "后端"
    docker stop "$POSTGRES_CONTAINER" >/dev/null 2>&1 && echo "✓ PostgreSQL 已停止" || true
    ;;
  restart)
    "$0" stop
    "$0" start
    ;;
  status)
    show_status
    ;;
  logs)
    echo "后端日志: $RUNTIME_DIR/backend.log"
    echo "前端日志: $RUNTIME_DIR/frontend.log"
    echo "病例审核日志: $RUNTIME_DIR/allergy-review.log"
    echo "使用示例: tail -f $RUNTIME_DIR/backend.log"
    ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs}"
    exit 1
    ;;
esac

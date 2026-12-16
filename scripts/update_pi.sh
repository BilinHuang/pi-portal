#!/usr/bin/env bash
# 树莓派生产环境彻底更新与重启脚本 (One-Click Update & Hard Restart)
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="pi-dashboard"

cd "$PROJECT_DIR"
stage="拉取代码"
started=$SECONDS
notify_update() {
  local rc=$? result=failure revision python_bin=python3
  trap - EXIT
  set +e
  if [ "$rc" -eq 0 ]; then result=success; fi
  revision=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
  if [ -x .venv/bin/python ]; then python_bin=.venv/bin/python; fi
  "$python_bin" scripts/pipeline_notify.py deploy "$result" "$revision" \
    "$stage · $((SECONDS - started))s" || echo "⚠️ Bark 推送未确认" >&2
  exit "$rc"
}
trap notify_update EXIT
echo "=========================================="
echo "🔄 正在更新并彻底重启 Pi 生产服务..."
echo "=========================================="

echo "1. 拉取 GitHub 最新代码..."
git pull

stage="安装依赖"
echo "2. 激活虚拟环境并安装最新依赖..."
if [ -d ".venv" ]; then
  source .venv/bin/activate
  python3 -m pip install -q -r backend/requirements.txt
else
  python3 -m venv .venv
  source .venv/bin/activate
  python3 -m pip install -q -r backend/requirements.txt
fi

stage="同步数据库"
echo "3. 同步数据库迁移、生产服务注册与历史演示凭据清理..."
python3 backend/seed_data.py --revoke-demo-codes

stage="重启服务"
echo "4. 重启 systemd 后台常驻服务 (${SERVICE_NAME})..."
sudo systemctl daemon-reload
sudo systemctl restart "${SERVICE_NAME}"

echo "=========================================="
echo "✅ 重启完成！正在检查运行状态:"
echo "=========================================="
sudo systemctl status "${SERVICE_NAME}" --no-pager

stage="本机 HTTP 健康检查"
python3 - <<'PYTHON'
import json
import os
import time
import urllib.request

url = "http://127.0.0.1:" + os.getenv("PORT", "8000") + "/api/v1/notify/health"
for attempt in range(15):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            if response.geturl() == url and isinstance(json.load(response).get("channels"), list):
                break
    except (OSError, ValueError, AttributeError):
        pass
    time.sleep(1)
else:
    raise SystemExit("Portal HTTP health check failed")
PYTHON
stage="本机 HTTP 健康检查通过"
echo "$stage"

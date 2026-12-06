#!/usr/bin/env bash
# 树莓派 5 生产环境部署与 Systemd 服务安装脚本
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="pi-dashboard"
USER_NAME="$(whoami)"
PORT="${PORT:-8000}"
COOKIE_SECURE="${PORTAL_COOKIE_SECURE:-1}"

cd "$PROJECT_DIR"

echo "1. 创建虚拟环境并安装依赖..."
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt

echo "2. 初始化生产 SQLite WAL 数据库与服务注册（停用历史演示激活码并轮换默认密码）..."
python backend/seed_data.py --revoke-demo-codes

echo "3. 持久化签名密钥（已存在则复用，避免重跑脚本导致登录态失效）..."
mkdir -p "${PROJECT_DIR}/data"
SECRET_FILE="${PROJECT_DIR}/data/.secret_key"
if [ ! -s "$SECRET_FILE" ]; then
  umask 077
  python3 -c 'import secrets; print(secrets.token_hex(32))' > "$SECRET_FILE"
  chmod 600 "$SECRET_FILE"
fi
SECRET_KEY_VAL="$(tr -d '[:space:]' < "$SECRET_FILE")"

SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

echo "4. 生成 systemd 守护进程配置: ${SERVICE_FILE}"
sudo tee "$SERVICE_FILE" > /dev/null <<EOF
[Unit]
Description=Pi 5 Stealth Dashboard Service
After=network.target

[Service]
Type=simple
User=${USER_NAME}
WorkingDirectory=${PROJECT_DIR}
Environment="DASHBOARD_SECRET_KEY=${SECRET_KEY_VAL}"
Environment="PORTAL_COOKIE_SECURE=${COOKIE_SECURE}"
ExecStart=${PROJECT_DIR}/.venv/bin/uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --no-access-log
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo "5. 启动并设置开机自启..."
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}"

echo "✅ 部署完成！服务运行在端口 ${PORT}（PORTAL_COOKIE_SECURE=${COOKIE_SECURE}；后续更新请使用 scripts/update_pi.sh）。"
echo "查看状态: sudo systemctl status ${SERVICE_NAME}"

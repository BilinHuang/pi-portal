#!/usr/bin/env bash
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

if [ ! -d ".venv" ]; then
  echo "📦 正在创建 Python 虚拟环境 (.venv)..."
  python3 -m venv .venv
fi

# 激活虚拟环境
source .venv/bin/activate

echo "📥 正在检查并安装依赖..."
# 使用 python3 -m pip 避免 macOS / Homebrew 环境下裸 pip 命令找不到的问题
python3 -m pip install -q -r backend/requirements.txt

echo "🌱 正在初始化数据库与测试数据..."
python3 backend/seed_data.py

DEV_HOST="${PORTAL_DEV_HOST:-127.0.0.1}"
echo "🚀 启动 Pi Stealth Portal (开发模式): http://${DEV_HOST}:8000"
exec python3 -m uvicorn backend.app.main:app --reload --host "$DEV_HOST" --port 8000

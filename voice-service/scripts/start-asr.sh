#!/usr/bin/env bash
# 随应AI SavaWork 语音识别服务启动脚本
# 用法：./scripts/start-asr.sh [监听地址] [端口]
# 监听地址默认 127.0.0.1 只听本机；GPU 机正式部署传 WireGuard 内网地址，
# 例如 ./scripts/start-asr.sh 10.66.0.2 8330，只绑内网不对外开放。
# 绝不传 0.0.0.0：语音服务只供主服务内网转发调用。
set -euo pipefail

# 监听地址：第一个参数，缺省只听本机
ASR_BIND_HOST="${1:-127.0.0.1}"
# 监听端口：第二个参数，缺省 8330
ASR_BIND_PORT="${2:-8330}"

# 切到服务根目录，保证 .env 与 app 包路径正确
cd "$(dirname "$0")/.."

# 启动 uvicorn：地址与端口由参数控制，单进程单模型省显存
exec uv run uvicorn app.main:app --host "${ASR_BIND_HOST}" --port "${ASR_BIND_PORT}"

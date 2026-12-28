#!/usr/bin/env bash
# 随应AI GPU 机 systemd 守护安装脚本。
#
# 作用：把三模型（LLM 8300、Embedding 8310、Reranker 8320）与
# MinerU 本体（8100）、适配层（8200）从 SSH 终端前台进程改为
# systemd 守护：开机自启、崩溃自动拉起、SSH 断开不再被杀、
# 日志进 journald。语音 savawork-asr 已有独立单元，不在本脚本范围。
#
# 用法（GPU 机 root 执行，代码先 git pull 到 /data/savawork）：
#   bash /data/savawork/deploy/gpu-systemd/install.sh
# 首次运行若 /etc/savawork/models.env 不存在，脚本生成模板后退出，
# 填好 VLLM_API_KEY（与桌面端登记的三模型同串）再重跑。
#
# 前提：旧的前台进程必须先停（各窗口 Ctrl+C），否则端口被占、
# systemd 单元起不来；脚本会检测端口占用并拒绝继续，不擅自杀进程。
set -euo pipefail

# 脚本所在目录：单元文件与脚本同目录，拷贝源从这里取。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 模型 Key 配置文件：只放 GPU 机本地，权限 600，不进 Git。
MODELS_ENV="/etc/savawork/models.env"
# 全部单元名：五服务加一个服务组 target。
UNITS=(savawork-llm.service savawork-embedding.service savawork-reranker.service savawork-mineru.service savawork-mineru-adapter.service savawork-gpu.target)
# 五服务端口：安装前检测是否被旧前台进程占用。
PORTS=(8300 8310 8320 8100 8200)

# 必须 root 执行：写 /etc/systemd/system 与 systemctl 都需要。
if [[ "${EUID}" -ne 0 ]]; then
  echo "请用 root 执行本脚本。" >&2
  exit 1
fi

# 前置文件检查：vLLM、MinerU 本体与适配层 venv 不在就先按部署文档装好，
# 不要让 systemd 单元对着不存在的命令反复重启。
for required in /data/vllm/.venv/bin/vllm /data/savawork/mineru-service/.venv/bin/uvicorn /data/savawork/mineru-service/scripts/start-mineru.sh; do
  if [[ ! -e "${required}" ]]; then
    echo "缺少 ${required}，请先按 docs/serve/run-model-deploy.md 与 run-parse-gpu-remote.md 装好再跑本脚本。" >&2
    exit 1
  fi
done

# 模型 Key 配置：不存在则生成模板并退出，等人工填好再重跑。
# 注释独立成行：systemd EnvironmentFile 不支持行尾注释，行尾注释会污染值。
if [[ ! -f "${MODELS_ENV}" ]]; then
  mkdir -p /etc/savawork
  cat > "${MODELS_ENV}" <<'EOF'
# 三模型共用 API Key：与桌面端登记的千问LLM/千问向量/重排序同串。
# 只放本机，不进 Git、不贴聊天；轮换时改这里并重启三模型单元。
VLLM_API_KEY=
EOF
  chmod 600 "${MODELS_ENV}"
  echo "已生成 ${MODELS_ENV} 模板，请填 VLLM_API_KEY 后重跑本脚本。" >&2
  exit 1
fi
chmod 600 "${MODELS_ENV}"
# Key 为空直接拒绝：空 Key 启动会鉴权全失败，桌面端连不上。
if ! grep -q '^VLLM_API_KEY=..*' "${MODELS_ENV}"; then
  echo "${MODELS_ENV} 的 VLLM_API_KEY 为空，请填好后重跑。" >&2
  exit 1
fi

# 端口占用检测：已被 systemd 本组单元占用属正常（重跑脚本），
# 被其他进程占用说明旧前台窗口还没停，拒绝继续并提示先停。
for port in "${PORTS[@]}"; do
  if ss -ltn "sport = :${port}" | grep -q LISTEN; then
    if systemctl is-active --quiet savawork-gpu.target; then
      echo "端口 ${port} 已由 systemd 守护占用，重跑将重启单元。"
    else
      echo "端口 ${port} 被占用：请先到旧终端 Ctrl+C 停掉前台进程，再重跑本脚本。" >&2
      exit 1
    fi
  fi
done

# WireGuard 开机自启：一并打开，重启后内网先恢复，模型才绑得上 10.66.0.2。
# wg0 未配置时只提示不报错，单元 After 依赖会等它。
if [[ -f /etc/wireguard/wg0.conf ]]; then
  systemctl enable wg-quick@wg0
else
  echo "警告：未找到 /etc/wireguard/wg0.conf，模型绑 10.66.0.2 会失败，请先按 run-parse-gpu-remote.md 配 WireGuard。" >&2
fi

# 拷贝单元并重载：单元文件以仓库为准，改参数回 Mac 改再同步，不在服务器手改。
for unit in "${UNITS[@]}"; do
  install -m 644 "${SCRIPT_DIR}/${unit}" "/etc/systemd/system/${unit}"
done
systemctl daemon-reload

# 设开机自启并立即启动整组：enable 保证重启自起，restart 保证重跑脚本也生效。
systemctl enable savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter savawork-gpu.target
systemctl restart savawork-gpu.target

# 状态汇总：模型加载需数十秒到几分钟，这里只看单元是否在拉起，
# 健康检查按 docs/serve/run-gpu-systemd.md 第四节逐项 curl。
systemctl --no-pager --full status savawork-llm savawork-embedding savawork-reranker savawork-mineru savawork-mineru-adapter || true
echo "安装完成。日志：journalctl -u savawork-llm -f（其余单元同理换名）。"

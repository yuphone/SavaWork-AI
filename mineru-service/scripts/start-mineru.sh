#!/usr/bin/env bash
# 随应AI MinerU 本体兼容启动脚本。
#
# 作用：启动前自动检测本机硬件，有 GPU 用 GPU、没有 GPU 降级 CPU，
# 不把启动命令写死在某一种机器上：
#   - 有 NVIDIA GPU 且 libvulkan.so.1 存在 → GPU 模式（MinerU 本体经
#     Vulkan/ONNX 自动选 GPU，脚本只负责判定与提示）；
#   - 有 GPU 但缺 libvulkan.so.1 → 明确提示安装命令，降级 CPU 继续启动
#     （不擅自 sudo 安装，避免在生产机上偷偷改系统）；
#   - 无 GPU → 直接 CPU 降级模式。
# 同时按可用内存给出护栏建议：内存不足时大文件解析会在表格等阶段
# 被系统 Killed（OOM），脚本提前把页数护栏下调并醒目提示。
#
# 用法：
#   scripts/start-mineru.sh            检测后启动本体（127.0.0.1:8100）
#   scripts/start-mineru.sh --check    只检测打印判定，不启动（便于测试）
#
# 可覆盖环境变量（不设则按检测结果自动取）：
#   SAVA_MINERU_HOST          本体监听地址，默认 127.0.0.1（不开公网）
#   SAVA_MINERU_PORT          本体监听端口，默认 8100
#   SAVA_MINERU_TIER          本体档位 flash/basic/standard，默认按内存判定
#   SAVA_MINERU_MAX_MODEL_PAGES 建议页数护栏（提示适配层同步设置），
#                             默认按内存判定；脚本只打印建议值，
#                             适配层仍以其 SAVA_MINERU_MAX_MODEL_PAGES 为准
#   MINERU_MODEL_SOURCE       模型来源，默认 modelscope
#   MINERU_TELEMETRY_DISABLED 遥测开关，默认 1（关闭）
set -euo pipefail

# 脚本所在目录的上一级即 mineru-service 根目录，本体可执行文件在其 .venv。
# 入参：无。出参：SCRIPT_DIR、SERVICE_ROOT 两个全局变量。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# 是否只检测不启动：--check 时为 1，其余为 0。
CHECK_ONLY=0
if [[ "${1:-}" == "--check" ]]; then
  CHECK_ONLY=1
elif [[ $# -gt 0 ]]; then
  echo "未知参数：$1（只支持 --check）" >&2
  exit 2
fi

# ---------- 硬件检测 ----------
# 是否检测到 NVIDIA GPU：1 有、0 无。nvidia-smi 存在且能列出显卡才算有，
# 只有命令没有驱动/显卡时 nvidia-smi 会报错，按无 GPU 处理。
HAS_GPU=0
GPU_NAME=""
if command -v nvidia-smi >/dev/null 2>&1; then
  if GPU_NAME="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n 1)" && [[ -n "${GPU_NAME}" ]]; then
    HAS_GPU=1
  fi
fi

# libvulkan.so.1 是否存在：1 有、0 无。MinerU 基础包经 Vulkan 用 GPU，
# 缺这个库时本体日志报 ONNX device selection failed 并自动降级 CPU。
HAS_VULKAN=0
if ldconfig -p 2>/dev/null | grep -q 'libvulkan\.so\.1'; then
  HAS_VULKAN=1
elif [[ -e /usr/lib/x86_64-linux-gnu/libvulkan.so.1 || -e /usr/lib64/libvulkan.so.1 || -e /usr/lib/libvulkan.so.1 ]]; then
  HAS_VULKAN=1
fi

# 可用内存（MiB）：优先读 /proc/meminfo 的 MemAvailable，
# 读不到时退回 MemTotal，再读不到按 0（未知）处理。
MEM_AVAILABLE_MIB=0
if [[ -r /proc/meminfo ]]; then
  MEM_AVAILABLE_MIB="$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo)"
  if [[ -z "${MEM_AVAILABLE_MIB}" || "${MEM_AVAILABLE_MIB}" == "0" ]]; then
    MEM_AVAILABLE_MIB="$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)"
  fi
fi
MEM_AVAILABLE_MIB="${MEM_AVAILABLE_MIB:-0}"

# ---------- 模式判定 ----------
# 运行模式：gpu 用 GPU、cpu 降级 CPU；判定原因一并打印，方便排障。
RUNTIME_MODE="cpu"
MODE_REASON=""
if [[ "${HAS_GPU}" == "1" && "${HAS_VULKAN}" == "1" ]]; then
  RUNTIME_MODE="gpu"
  MODE_REASON="检测到 GPU（${GPU_NAME}）且 libvulkan.so.1 存在，本体将经 Vulkan 使用 GPU"
elif [[ "${HAS_GPU}" == "1" ]]; then
  RUNTIME_MODE="cpu"
  MODE_REASON="检测到 GPU（${GPU_NAME}）但缺 libvulkan.so.1，本体只能降级 CPU；装好后重启本脚本即自动用 GPU：sudo apt-get install -y libvulkan1"
else
  RUNTIME_MODE="cpu"
  MODE_REASON="未检测到 NVIDIA GPU，降级 CPU 运行（小文件联调可以，大文件慢且易内存不足）"
fi

# ---------- 内存护栏建议 ----------
# 档位与页数护栏默认值：内存 <4Gi 时 basic + 60 页，避免 82 页级文件
# 在表格阶段 OOM 被 Killed；GPU 或内存充足时 basic/standard + 120 页，
# GPU 大机器可经环境变量放宽到 standard + 1000 页。
DEFAULT_TIER="basic"
DEFAULT_MAX_PAGES=120
MEMORY_WARNING=""
if [[ "${MEM_AVAILABLE_MIB}" -gt 0 && "${MEM_AVAILABLE_MIB}" -lt 4096 ]]; then
  DEFAULT_TIER="basic"
  DEFAULT_MAX_PAGES=60
  MEMORY_WARNING="可用内存约 ${MEM_AVAILABLE_MIB}MiB（<4Gi）：大文件解析可能在表格等阶段内存不足被系统 Killed（OOM）。页数护栏建议下调到 60 页，超过的文件请拆分，或换 GPU/大内存机器再解析。"
elif [[ "${RUNTIME_MODE}" == "gpu" ]]; then
  DEFAULT_TIER="standard"
  DEFAULT_MAX_PAGES=1000
fi

# 最终档位与护栏：环境变量优先，未设用上面判定值。
TIER="${SAVA_MINERU_TIER:-${DEFAULT_TIER}}"
MAX_PAGES="${SAVA_MINERU_MAX_MODEL_PAGES:-${DEFAULT_MAX_PAGES}}"
HOST="${SAVA_MINERU_HOST:-127.0.0.1}"
PORT="${SAVA_MINERU_PORT:-8100}"

# ---------- 打印判定结果 ----------
echo "== MinerU 本体启动判定 =="
echo "运行模式：${RUNTIME_MODE}（${MODE_REASON}）"
echo "可用内存：${MEM_AVAILABLE_MIB}MiB"
echo "本体档位：${TIER}；建议页数护栏：${MAX_PAGES} 页（适配层请同步 SAVA_MINERU_MAX_MODEL_PAGES=${MAX_PAGES}、SAVA_MINERU_TIER_CEILING=${TIER}）"
if [[ -n "${MEMORY_WARNING}" ]]; then
  echo "警告：${MEMORY_WARNING}" >&2
fi

# 只检测模式到此结束，不启动本体。
if [[ "${CHECK_ONLY}" == "1" ]]; then
  echo "（--check 只检测，未启动本体）"
  exit 0
fi

# ---------- 启动本体 ----------
# 本体可执行文件：优先 .venv 里的 mineru-kit，找不到时明确报错，
# 提示先按部署文档 uv sync，不要静默失败。
MINERU_KIT="${SERVICE_ROOT}/.venv/bin/mineru-kit"
if [[ ! -x "${MINERU_KIT}" ]]; then
  echo "找不到 ${MINERU_KIT}，请先在 ${SERVICE_ROOT} 执行 uv sync 安装依赖。" >&2
  exit 1
fi

# 模型来源与遥测：沿用部署文档口径，环境变量可覆盖。
export MINERU_MODEL_SOURCE="${MINERU_MODEL_SOURCE:-modelscope}"
export MINERU_TELEMETRY_DISABLED="${MINERU_TELEMETRY_DISABLED:-1}"
# 把判定模式透传给适配层健康检查（同机启动适配层时继承同一环境即可）。
export SAVA_MINERU_RUNTIME_MODE="${RUNTIME_MODE}"

echo "启动 MinerU 本体：${HOST}:${PORT}，档位 ${TIER}（终端不要关，Ctrl+C 停止）"
cd "${SERVICE_ROOT}"
exec "${MINERU_KIT}" api-server --host "${HOST}" --port "${PORT}" --tier "${TIER}"

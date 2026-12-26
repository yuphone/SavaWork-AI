# MinerU 本体运行模式判定：gpu 用 GPU、cpu 降级 CPU、unknown 未知。
#
# 背景：本体有 GPU 时经 Vulkan 用 GPU、无 GPU 自动降级 CPU，
# 但健康检查此前看不出当前是哪种模式，排障只能翻本体日志。
# 本模块给适配层健康检查透出 mineruMode：
#   1. 环境变量 SAVA_MINERU_RUNTIME_MODE 显式指定时以它为准
#      （start-mineru.sh 启动本体时会导出判定结果）；
#   2. 未指定时按本机检测：nvidia-smi 有显卡且 libvulkan.so.1
#      存在判 gpu，否则 cpu（与启动脚本同一口径）；
#   3. 检测过程异常判 unknown，不让健康检查因此失败。
# 注意：适配层与本体不在同一台机器时本机检测不代表本体，
# 此时应显式设置环境变量，或不设置让它显示本机口径并知悉此限。

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# libvulkan.so.1 常见安装位置，任一存在即视为 Vulkan 可用。
_VULKAN_PATHS = (
    "/usr/lib/x86_64-linux-gnu/libvulkan.so.1",
    "/usr/lib64/libvulkan.so.1",
    "/usr/lib/libvulkan.so.1",
)


def _has_gpu() -> bool:
    """检测本机是否有可用 NVIDIA GPU。

    入参：无。
    出参：nvidia-smi 存在且能列出至少一张显卡返回 True，否则 False。
    """
    # 没有 nvidia-smi 命令直接判无 GPU，不抛异常
    if shutil.which("nvidia-smi") is None:
        return False
    try:
        # 只查显卡名，短超时避免健康检查被驱动卡住
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        # 命令执行失败按无 GPU 处理，健康检查不因此报错
        return False
    # 输出非空才算真有显卡；只有命令没驱动时输出为空或报错
    return result.returncode == 0 and bool(result.stdout.strip())


def _has_vulkan() -> bool:
    """检测 libvulkan.so.1 是否存在。

    入参：无。
    出参：常见路径任一存在返回 True，否则 False。
    """
    return any(Path(path).exists() for path in _VULKAN_PATHS)


def detect_runtime_mode() -> str:
    """判定 MinerU 本体运行模式，供健康检查透出。

    入参：无（读环境变量 SAVA_MINERU_RUNTIME_MODE）。
    出参："gpu" 用 GPU、"cpu" 降级 CPU、"unknown" 检测异常未知。
    """
    # 显式配置优先：启动脚本判定后导出，或独立 GPU 机部署时人工指定
    configured = os.environ.get("SAVA_MINERU_RUNTIME_MODE", "").strip().lower()
    if configured in ("gpu", "cpu"):
        return configured
    try:
        # 与 start-mineru.sh 同口径：有 GPU 且有 Vulkan 才算 gpu
        if _has_gpu() and _has_vulkan():
            return "gpu"
        return "cpu"
    except Exception:
        # 检测异常不拖垮健康检查，诚实报 unknown
        return "unknown"

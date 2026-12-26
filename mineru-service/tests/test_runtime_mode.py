# MinerU 本体运行模式判定测试。
#
# 覆盖：环境变量显式指定优先、有 GPU 有 Vulkan 判 gpu、
# 有 GPU 缺 Vulkan 判 cpu、无 GPU 判 cpu、检测异常判 unknown。
# 全部用 mock，不依赖真实硬件，CI 与开发机都能跑。

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import runtime_mode


class DetectRuntimeModeTest(unittest.TestCase):
    """detect_runtime_mode 判定口径测试。"""

    def test_env_override_wins(self) -> None:
        """环境变量显式指定 gpu/cpu 时以它为准，不走本机检测。"""
        with mock.patch.dict(os.environ, {"SAVA_MINERU_RUNTIME_MODE": "gpu"}):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "gpu")
        with mock.patch.dict(os.environ, {"SAVA_MINERU_RUNTIME_MODE": "CPU"}):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "cpu")

    def test_gpu_with_vulkan_is_gpu(self) -> None:
        """有 GPU 且 libvulkan 存在判 gpu。"""
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            runtime_mode, "_has_gpu", return_value=True
        ), mock.patch.object(runtime_mode, "_has_vulkan", return_value=True):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "gpu")

    def test_gpu_without_vulkan_degrades_cpu(self) -> None:
        """有 GPU 但缺 libvulkan 降级 cpu（与启动脚本同一口径）。"""
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            runtime_mode, "_has_gpu", return_value=True
        ), mock.patch.object(runtime_mode, "_has_vulkan", return_value=False):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "cpu")

    def test_no_gpu_is_cpu(self) -> None:
        """无 GPU 直接 cpu。"""
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            runtime_mode, "_has_gpu", return_value=False
        ):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "cpu")

    def test_detection_error_is_unknown(self) -> None:
        """检测抛异常判 unknown，不让健康检查失败。"""
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            runtime_mode, "_has_gpu", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(runtime_mode.detect_runtime_mode(), "unknown")


if __name__ == "__main__":
    unittest.main()

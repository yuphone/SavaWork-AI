"""语音服务纯逻辑测试（格式判定与配置默认口径）。

不加载真实模型：格式判定走魔数，配置默认值对拍板口径；
真实转写靠部署后真实录音验收，不拿静音冒充通过。
"""

# unittest：标准库测试框架
import unittest

# 待测：配置默认口径
from app.config import Settings
# 待测：录音格式魔数判定与模型加载状态
from app.engine import detect_audio_format, model_loaded


class AudioFormatTest(unittest.TestCase):
    """录音格式魔数判定，与主服务同口径。"""

    def test_detect_formats(self) -> None:
        """各容器文件头判定正确。"""
        # WebM（浏览器 MediaRecorder 常见）
        self.assertEqual(
            detect_audio_format(b"\x1a\x45\xdf\xa3" + b"\x00" * 12),
            "webm",
        )
        # WAV
        self.assertEqual(
            detect_audio_format(b"RIFF\x24\x00\x00\x00WAVEfmt "), "wav"
        )
        # MP4/M4A
        self.assertEqual(
            detect_audio_format(b"\x00\x00\x00\x18ftypM4A "), "mp4"
        )
        # 未知内容拒绝
        self.assertIsNone(detect_audio_format(b"not audio at all"))
        self.assertIsNone(detect_audio_format(b""))


class ConfigDefaultTest(unittest.TestCase):
    """配置默认值对七项拍板口径。"""

    def test_defaults(self) -> None:
        """模型名、量化、时长、并发、语言默认正确。"""
        # 无环境变量干扰时构造默认配置（测试环境不设 ASR_*）
        settings = Settings()
        # 对外模型名与三模型同形态
        self.assertEqual(settings.asr_model_name, "savawork-asr")
        # 量化默认 int8_float16，显存充分可改 float16
        self.assertEqual(settings.asr_compute_type, "int8_float16")
        # 单次上限 120 秒
        self.assertEqual(settings.asr_max_seconds, 120.0)
        # 转写并发默认 2
        self.assertEqual(settings.asr_max_concurrency, 2)
        # 语言留空自动检测
        self.assertEqual(settings.asr_language, "")
        # 端口 8330
        self.assertEqual(settings.asr_port, 8330)
        # VAD 默认开启
        self.assertTrue(settings.asr_vad_filter)

    def test_model_not_loaded_initially(self) -> None:
        """模型懒加载：未转写前健康检查如实未加载。"""
        # 纯逻辑测试不触发加载
        self.assertFalse(model_loaded())


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

"""语音服务纯逻辑测试（格式判定与配置默认口径）。

不加载真实模型：格式判定走魔数，配置默认值对拍板口径；
真实转写靠部署后真实录音验收，不拿静音冒充通过。
"""

# sys：注入假 faster_whisper 模块，不加载真实权重
import sys
# types：构造假模块对象
import types
# unittest：标准库测试框架
import unittest
# unittest.mock：替换配置与模型单例状态
from unittest import mock

# 待测：配置默认口径
from app.config import Settings
# 待测：引擎模块（模型懒加载回归）
from app import engine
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

    def test_load_model_uses_cache_dir_field(self) -> None:
        """懒加载读配置字段名正确，不抛 AttributeError 转 503。

        回归 2026-12-28 真机：engine 曾引用不存在的
        asr_model_dir_cache_dir（配置字段为 asr_model_cache_dir），
        健康检查与模型列表正常、首次转写加载必失败 503。
        """
        # 捕获 WhisperModel 构造参数的假模型类
        captured: dict = {}

        class FakeWhisperModel:
            """假模型：只记录构造参数，不加载权重。"""

            def __init__(self, model_dir, **kwargs) -> None:
                # 记录模型目录与全部关键字参数供断言
                captured["model_dir"] = model_dir
                captured.update(kwargs)

        # 假 faster_whisper 模块注入 sys.modules
        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel  # type: ignore[attr-defined]
        # 默认配置：缓存目录为空字符串，应传 None 用默认缓存
        settings = Settings()
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_module}), mock.patch.object(
            engine, "get_settings", return_value=settings
        ), mock.patch.object(engine, "_model", None):
            # 触发懒加载（假模型，不占显存）
            loaded = engine._load_model()
        # 构造成功且参数与配置逐项一致
        self.assertIsInstance(loaded, FakeWhisperModel)
        self.assertEqual(captured["model_dir"], settings.asr_model_dir)
        self.assertEqual(captured["device"], settings.asr_device)
        self.assertEqual(captured["compute_type"], settings.asr_compute_type)
        self.assertIsNone(captured["download_root"])
        self.assertEqual(
            captured["local_files_only"], settings.asr_local_files_only
        )


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

"""语音转写纯逻辑测试（asr 类型隔离、地址拼接、格式判定）。

不依赖数据库与真实语音服务：模型类型与地址拼接走纯逻辑，
录音格式判定走魔数；真实转写靠部署后真实录音验收。
"""

# unittest：标准库测试框架
import unittest
# types.SimpleNamespace：造带 params 的假模型行
from types import SimpleNamespace

# 待测：录音格式魔数判定
from app.modules.chat.voice import detect_audio_format
# 待测：模型类型、默认隔离、转写地址与连通测试形态纯逻辑
from app.modules.models.model_capabilities import (
    audio_transcriptions_url,
    model_test_request,
    model_test_response_ok,
    model_type_from_params,
    models_list_url,
    same_type_models,
)


class AsrModelTypeTest(unittest.TestCase):
    """asr 类型识别与默认按类型隔离。"""

    def test_asr_type_from_params(self) -> None:
        """显式 asr 认语音，历史缺省与非法值仍 chat。"""
        # 显式语音类型
        self.assertEqual(
            model_type_from_params({"modelType": "asr"}), "asr"
        )
        # 历史模型无类型缺省 chat，不误判语音
        self.assertEqual(model_type_from_params({}), "chat")
        self.assertEqual(model_type_from_params(None), "chat")
        # 非法类型值回落 chat
        self.assertEqual(
            model_type_from_params({"modelType": "voice"}), "chat"
        )

    def test_same_type_isolation(self) -> None:
        """默认隔离：asr 只筛 asr，chat 默认不被语音顶替。"""
        # 假模型行：chat、asr、embedding 各一
        rows = [
            SimpleNamespace(params={"modelType": "chat"}),
            SimpleNamespace(params={"modelType": "asr"}),
            SimpleNamespace(params={"modelType": "embedding"}),
        ]
        # asr 筛选只剩语音行
        self.assertEqual(len(same_type_models(rows, "asr")), 1)
        # chat 筛选不含语音行
        chat_rows = same_type_models(rows, "chat")
        self.assertEqual(len(chat_rows), 1)
        self.assertIs(chat_rows[0], rows[0])


class AsrUrlTest(unittest.TestCase):
    """转写与模型列表地址拼接，登记形态与粘错尾段都对。"""

    def test_transcriptions_url(self) -> None:
        """登记地址 /v1 拼转写尾段，完整地址不重复拼。"""
        # 标准登记形态
        self.assertEqual(
            audio_transcriptions_url("http://10.66.0.2:8330/v1"),
            "http://10.66.0.2:8330/v1/audio/transcriptions",
        )
        # 已完整不重复拼
        self.assertEqual(
            audio_transcriptions_url(
                "http://10.66.0.2:8330/v1/audio/transcriptions"
            ),
            "http://10.66.0.2:8330/v1/audio/transcriptions",
        )
        # 粘错对话尾段自动换转写尾段
        self.assertEqual(
            audio_transcriptions_url(
                "http://10.66.0.2:8330/v1/chat/completions"
            ),
            "http://10.66.0.2:8330/v1/audio/transcriptions",
        )

    def test_models_list_url(self) -> None:
        """连通测试模型列表地址拼接。"""
        # 标准登记形态
        self.assertEqual(
            models_list_url("http://10.66.0.2:8330/v1"),
            "http://10.66.0.2:8330/v1/models",
        )
        # 带转写尾段先剥再拼
        self.assertEqual(
            models_list_url(
                "http://10.66.0.2:8330/v1/audio/transcriptions"
            ),
            "http://10.66.0.2:8330/v1/models",
        )

    def test_model_test_request_asr(self) -> None:
        """asr 连通测试请求指向转写地址并带模型名标记。"""
        # 组装 asr 测试请求
        url, payload = model_test_request(
            "asr", "savawork-asr", "http://10.66.0.2:8330/v1", None
        )
        # 地址与模型名正确
        self.assertTrue(url.endswith("/audio/transcriptions"))
        self.assertEqual(payload, {"model": "savawork-asr"})

    def test_model_test_response_asr(self) -> None:
        """asr 响应 text 字符串算通，空文本也算链路通。"""
        # 有文本
        self.assertTrue(
            model_test_response_ok({"text": "你好"}, "asr")
        )
        # 静音空文本
        self.assertTrue(model_test_response_ok({"text": ""}, "asr"))
        # 带 error 或无 text 不算通
        self.assertFalse(
            model_test_response_ok({"error": "x", "text": "你好"}, "asr")
        )
        self.assertFalse(model_test_response_ok({}, "asr"))


class AudioFormatTest(unittest.TestCase):
    """录音格式魔数判定，不信任后缀。"""

    def test_detect_formats(self) -> None:
        """各容器文件头判定正确。"""
        # WebM EBML 头
        self.assertEqual(
            detect_audio_format(b"\x1a\x45\xdf\xa3" + b"\x00" * 12),
            "webm",
        )
        # OGG
        self.assertEqual(
            detect_audio_format(b"OggS" + b"\x00" * 12), "ogg"
        )
        # WAV
        self.assertEqual(
            detect_audio_format(b"RIFF\x24\x00\x00\x00WAVEfmt "), "wav"
        )
        # MP4/M4A ftyp
        self.assertEqual(
            detect_audio_format(b"\x00\x00\x00\x18ftypM4A "), "mp4"
        )
        # MP3 ID3
        self.assertEqual(
            detect_audio_format(b"ID3\x03\x00" + b"\x00" * 10), "mp3"
        )
        # FLAC
        self.assertEqual(
            detect_audio_format(b"fLaC" + b"\x00" * 12), "flac"
        )

    def test_detect_unknown(self) -> None:
        """文本与空文件无法识别，明确拒绝不硬解。"""
        # 纯文本改后缀冒充录音
        self.assertIsNone(detect_audio_format(b"hello world, not audio"))
        # 空文件
        self.assertIsNone(detect_audio_format(b""))


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

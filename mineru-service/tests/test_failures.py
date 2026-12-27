# 失败归类测试：十项代码 retryable 口径与 MinerU 错误归类
import unittest

from app.failures import (
    ALL_FAILURE_CODES,
    NON_RETRYABLE_CODES,
    RETRYABLE_CODES,
    ParseFailure,
    classify_mineru_error,
    is_retryable,
)


class FailuresTest(unittest.TestCase):
    """契约十项失败代码口径测试。"""

    def test_ten_codes_split_five_five(self) -> None:
        """十项代码恰好五项可重试、五项不可重试，retryable 口径一致。"""
        self.assertEqual(len(ALL_FAILURE_CODES), 10)
        self.assertEqual(len(RETRYABLE_CODES), 5)
        self.assertEqual(len(NON_RETRYABLE_CODES), 5)
        for code in RETRYABLE_CODES:
            self.assertTrue(is_retryable(code), code)
            self.assertTrue(ParseFailure(code, "原因").retryable, code)
        for code in NON_RETRYABLE_CODES:
            self.assertFalse(is_retryable(code), code)
            self.assertFalse(ParseFailure(code, "原因").retryable, code)

    def test_unknown_code_rejected(self) -> None:
        """十项之外的代码构造 ParseFailure 直接报错，防口径漂移。"""
        with self.assertRaises(ValueError):
            ParseFailure("SOMETHING_ELSE", "原因")

    def test_classify_mineru_errors(self) -> None:
        """MinerU 错误码与说明归类到契约代码。"""
        cases = [
            ("parse_timeout", "解析超时", "PARSE_TIMEOUT"),
            ("mineru_unreachable", "连不上 MinerU 本体", "PARSE_SERVICE_UNAVAILABLE"),
            ("mineru_unreachable", "Connection reset by peer", "RESOURCE_EXHAUSTED"),
            ("http_503", "服务不可用", "PARSE_SERVICE_UNAVAILABLE"),
            ("unsupported_file_type", "Unsupported file type", "FORMAT_UNSUPPORTED"),
            ("encrypted", "文件已加密需要密码", "FILE_ENCRYPTED"),
            ("oom", "CUDA out of memory", "RESOURCE_EXHAUSTED"),
            ("invalid_pdf", "invalid pdf structure", "FILE_CORRUPTED"),
            ("weird", "说不清的错误", "UNKNOWN_INTERNAL"),
        ]
        for error_code, message, expected in cases:
            self.assertEqual(classify_mineru_error(error_code, message), expected, error_code)


if __name__ == "__main__":
    unittest.main()

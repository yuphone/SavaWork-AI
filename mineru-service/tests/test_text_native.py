# 纯文本原生解析测试：UTF-8、GBK 编码与结果 ZIP
import io
import unittest
import zipfile

from app.text_native import decode_text, parse_plain_text


class TextNativeTest(unittest.TestCase):
    """TXT 与 Markdown 原生解析测试。"""

    def test_utf8_txt(self) -> None:
        """UTF-8 员工手册应原样转 Markdown 并生成结果 ZIP。"""
        outcome = parse_plain_text("员工手册.txt", "第一章 总则\n\n正文内容".encode("utf-8"))
        self.assertIn("第一章 总则", outcome.markdown)
        self.assertEqual(outcome.encoding, "utf-8-sig")
        names = zipfile.ZipFile(io.BytesIO(outcome.result_zip)).namelist()
        self.assertEqual(names, ["markdown.md", "structured_content.json"])

    def test_gbk_txt(self) -> None:
        """GBK 编码文本应兜底解码不乱码。"""
        text, encoding = decode_text("报销流程".encode("gbk"))
        self.assertEqual(text, "报销流程")
        self.assertEqual(encoding, "gb18030")


if __name__ == "__main__":
    unittest.main()

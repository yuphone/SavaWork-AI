# 预检模块测试：文字版、扫描件、原生文档与档位封顶
import io
import unittest
import zipfile
import zlib

from app.preflight import cap_tier, preflight


def make_text_pdf() -> bytes:
    """造一份带文字层信号的最小 PDF 字节。

    入参：无。
    出参: PDF 字节，含页、字体与文字绘制操作。
    """
    # 内容流：多次 Tj 文字绘制
    content = b"BT /F1 12 Tf " + b"(hello) Tj " * 20 + b"ET"
    # 压缩内容流，模拟真实 PDF
    compressed = zlib.compress(content)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Page >> endobj\n"
        b"2 0 obj << /Type /Font /Subtype /Type1 >> endobj\n"
        b"3 0 obj << /Length " + str(len(compressed)).encode() + b" /Filter /FlateDecode >>\nstream\n"
        + compressed + b"\nendstream endobj\n%%EOF"
    )


def make_scanned_pdf() -> bytes:
    """造一份扫描件信号的最小 PDF 字节。

    入参：无。
    出参: PDF 字节，含页与图片、无文字绘制。
    """
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Page >> endobj\n"
        b"2 0 obj << /Subtype /Image /Width 100 /Height 100 >> endobj\n%%EOF"
    )


def make_docx() -> bytes:
    """造一份最小 docx 压缩包字节。

    入参：无。
    出参: docx 字节，含 document 部件与一张图片。
    """
    # 内存压缩包
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
        archive.writestr("word/media/image1.png", b"fake-png")
    return buffer.getvalue()


class PreflightTest(unittest.TestCase):
    """预检定性与选档测试。"""

    def test_text_pdf_suggests_flash(self) -> None:
        """文字版 PDF 应定性文字版并建议 flash。"""
        result = preflight("制度.pdf", make_text_pdf())
        self.assertEqual(result.document_kind, "文字版 PDF")
        self.assertEqual(result.suggested_tier, "flash")

    def test_scanned_pdf_suggests_standard(self) -> None:
        """扫描件 PDF 应定性扫描件并建议 standard。"""
        result = preflight("扫描件.pdf", make_scanned_pdf())
        self.assertEqual(result.document_kind, "扫描件 PDF")
        self.assertEqual(result.suggested_tier, "standard")

    def test_docx_is_native_flash(self) -> None:
        """docx 应定性原生文档并建议 flash，信号含图片数。"""
        result = preflight("报告.docx", make_docx())
        self.assertEqual(result.document_kind, "原生文档")
        self.assertEqual(result.suggested_tier, "flash")
        self.assertEqual(result.signals["image_part_count"], 1)

    def test_cap_tier(self) -> None:
        """档位封顶：standard 封到 basic，flash 不受影响。"""
        self.assertEqual(cap_tier("standard", "basic"), "basic")
        self.assertEqual(cap_tier("flash", "basic"), "flash")

    def test_unsupported_extension(self) -> None:
        """不支持的扩展名应抛 ValueError。"""
        with self.assertRaises(ValueError):
            preflight("程序.exe", b"MZ")


if __name__ == "__main__":
    unittest.main()

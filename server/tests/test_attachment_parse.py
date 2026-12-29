"""聊天附件完善纯逻辑测试：视觉分类、MinerU 待解析、
表格结构化与会话内临时检索。不依赖数据库与外部服务。
"""

# unittest：标准库测试框架
import unittest

# 附件完善解析纯函数
from app.modules.chat.attachment_parse import (
    chunk_attachment_text,
    select_relevant_chunks,
    structure_table_text,
)
# 附件分类
from app.modules.chat.attachments import analyze_attachment
# 上下文组装多模态
from app.modules.chat.context import build_model_messages


class AttachmentEnhancementTest(unittest.TestCase):
    """附件完善分类与组装测试。"""

    def test_image_vision_office_pdf_pending(self) -> None:
        """图片 ready+vision，Office/PDF pending+mineru。"""
        image = analyze_attachment("a.png", None, b"\x89PNG", 500000, False)
        self.assertEqual(image.parse_status, "ready")
        self.assertEqual(image.analysis_mode, "vision")
        for name in ("a.docx", "a.xlsx", "a.pdf"):
            result = analyze_attachment(name, None, b"data", 500000, False)
            self.assertEqual(result.parse_status, "pending_parse")
            self.assertEqual(result.analysis_mode, "mineru")
        # bmp 不支持视觉，明确提示转格式
        bmp = analyze_attachment("a.bmp", None, b"BM", 500000, False)
        self.assertEqual(bmp.parse_status, "not_parsed")

    def test_csv_structured_table(self) -> None:
        """CSV 转 Markdown 表格并带行列规模。"""
        structured = structure_table_text(
            "sales.csv", "型号,工作存储器\n1211C,25KB\n1214C,50KB\n"
        )
        self.assertIn("2 行数据、2 列", structured)
        self.assertIn("| 型号 | 工作存储器 |", structured)
        self.assertIn("| 1214C | 50KB |", structured)

    def test_temp_retrieval_selects_relevant(self) -> None:
        """长附件按问题选相关块，不只截头部。"""
        # 无关段落填充头部，相关段落在尾部
        filler = "\n\n".join(f"无关内容第{i}段，讲天气与风景。" for i in range(40))
        text = filler + "\n\n报销流程：出差回来五天内提交发票审批。"
        selected, partial = select_relevant_chunks(
            "报销流程怎么走", text, budget_chars=600
        )
        self.assertTrue(partial)
        self.assertIn("报销流程", selected)
        self.assertLess(len(selected), len(text))

    def test_table_chunk_keeps_header(self) -> None:
        """超长表格切块每块保留表头，数值不丢列名。"""
        rows = "\n".join(f"| 型号{i} | {i}KB |" for i in range(60))
        table = "| 型号 | 工作存储器 |\n| --- | --- |\n" + rows
        chunks = chunk_attachment_text(table, max_chars=400)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertIn("| 型号 | 工作存储器 |", chunk)

    def test_multimodal_message(self) -> None:
        """有图片时当前消息为 text+image_url 分段。"""
        messages = build_model_messages(
            personal_memory="", summary_text="", recent_rounds=[],
            current_content="图里是什么", attachment_text="",
            route_notice="", general_disclaimer=False,
            attachment_images=["data:image/png;base64,AAAA"],
        )
        content = messages[-1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[1]["type"], "image_url")
        # 无图片保持纯文本
        plain = build_model_messages(
            personal_memory="", summary_text="", recent_rounds=[],
            current_content="你好", attachment_text="",
            route_notice="", general_disclaimer=False,
        )
        self.assertIsInstance(plain[-1]["content"], str)


if __name__ == "__main__":
    unittest.main()

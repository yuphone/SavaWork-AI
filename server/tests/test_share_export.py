"""分享导出纯逻辑单元测试（chat.share_export）。

只测不依赖数据库与应用包的纯函数：令牌哈希、过期与状态
判定、链接拼装、文件名清洗、Markdown/PDF/DOCX 渲染魔数
与关键内容。业务判权与审计走页面联调验证，不在此测。
运行方式（任选其一）：
  在暂存目录：python3 -m unittest test_share_export -v
  同步到服务端后：把本文件放 server/tests/，在 server/ 下
  uv run python -m unittest tests.test_share_export -v
本文件按候选路径加载 share_export.py，不依赖包结构，
暂存目录与服务端目录两种落点都能跑。
"""

# hashlib：核对令牌哈希期望值
import hashlib
# importlib.util：按文件路径加载 share_export 模块
import importlib.util
# io：把 DOCX 字节当 zip 包打开核对
import io
# unittest：标准库测试框架
import unittest
# zipfile：核对 DOCX 包内部件
import zipfile
# datetime/timedelta：构造过期判定时间
from datetime import datetime, timedelta
# pathlib.Path：定位 share_export.py 候选路径
from pathlib import Path


def _load_share_export():
    """按候选路径加载 share_export 模块。

    返回值：share_export 模块对象。
    候选顺序：本文件同目录（暂存）、服务端
    app/modules/chat/share_export.py（tests/ 落点）。
    异常：都找不到抛 FileNotFoundError 明示查过哪些路径。
    """
    # 本文件所在目录
    here = Path(__file__).resolve().parent
    # 候选路径列表
    candidates = [
        here / "share_export.py",
        here.parent / "app" / "modules" / "chat" / "share_export.py",
        here / "app" / "modules" / "chat" / "share_export.py",
    ]
    # 逐个候选查找
    for candidate in candidates:
        if candidate.is_file():
            # 按路径构造模块规格并加载
            spec = importlib.util.spec_from_file_location(
                "share_export", candidate
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    # 全部落空明确报错
    raise FileNotFoundError(
        "找不到 share_export.py，查过：" + "、".join(str(c) for c in candidates)
    )


# 被测模块
share_export = _load_share_export()

# 测试用快照消息：含中文、联网出处与企业资料出处
MESSAGES = [
    {
        "role": "user",
        "content": "员工出差回来怎么报销？",
        "createdAt": "2026-12-28T03:00:00.000Z",
        "sources": [],
    },
    {
        "role": "assistant",
        "content": "按报销制度提交单据，**三天内**完成。\n第二行说明。",
        "createdAt": "2026-12-28T03:00:05.000Z",
        "sources": [
            {
                "kind": "document",
                "title": "差旅报销制度",
                "documentId": "doc_1",
                "page": 3,
                "url": None,
                "snippet": "出差归来三日内提交报销单",
            },
            {
                "kind": "web",
                "title": "示例网页",
                "documentId": None,
                "page": None,
                "url": "https://example.com/policy",
                "snippet": None,
            },
        ],
    },
]


class TokenAndStatusTest(unittest.TestCase):
    """令牌哈希、链接拼装与状态判定测试。"""

    def test_hash_matches_sha256(self):
        """令牌哈希等于标准 sha256 十六进制且长 64。"""
        # 期望哈希用标准库独立计算对照
        expected = hashlib.sha256("test-token".encode("utf-8")).hexdigest()
        self.assertEqual(share_export.hash_share_token("test-token"), expected)
        self.assertEqual(len(expected), 64)

    def test_generated_tokens_unique_and_urlsafe(self):
        """两次生成令牌不重复且可直接进 URL 路径。"""
        # 生成两枚令牌
        first = share_export.generate_share_token()
        second = share_export.generate_share_token()
        self.assertNotEqual(first, second)
        # URL 安全字符集内、无需转义
        self.assertRegex(first, r"^[A-Za-z0-9_-]+$")

    def test_build_share_url(self):
        """基址带尾斜杠不拼双斜杠，空基址返回相对路径。"""
        self.assertEqual(
            share_export.build_share_url("https://chat.example.com/", "abc"),
            "https://chat.example.com/shares/view/abc",
        )
        self.assertEqual(
            share_export.build_share_url("", "abc"), "/shares/view/abc"
        )

    def test_share_status(self):
        """有效、过期（含到期时刻）、撤销优先三种状态。"""
        # 基准当前时间
        now = datetime(2026, 12, 28, 12, 0, 0)
        # 长期有效且未撤销为 active
        self.assertEqual(share_export.share_status(None, None, now), "active")
        # 未到期为 active
        self.assertEqual(
            share_export.share_status(None, now + timedelta(days=1), now),
            "active",
        )
        # 已过过期时间为 expired
        self.assertEqual(
            share_export.share_status(None, now - timedelta(seconds=1), now),
            "expired",
        )
        # 到期时刻本身即 expired
        self.assertEqual(share_export.share_status(None, now, now), "expired")
        # 已撤销优先于未过期
        self.assertEqual(
            share_export.share_status(now, now + timedelta(days=7), now),
            "revoked",
        )

    def test_is_share_expired(self):
        """长期有效永不过期，到期时刻算过期。"""
        now = datetime(2026, 12, 28, 12, 0, 0)
        self.assertFalse(share_export.is_share_expired(None, now))
        self.assertFalse(
            share_export.is_share_expired(now + timedelta(days=30), now)
        )
        self.assertTrue(share_export.is_share_expired(now, now))

    def test_safe_export_filename(self):
        """非法字符清洗、空标题回落、扩展名拼接。"""
        self.assertEqual(
            share_export.safe_export_filename("报销/流程:说明", "md"),
            "报销流程说明.md",
        )
        self.assertEqual(
            share_export.safe_export_filename("", "pdf"), "对话导出.pdf"
        )
        self.assertEqual(
            share_export.safe_export_filename(None, "docx"), "对话导出.docx"
        )


class RenderTest(unittest.TestCase):
    """Markdown、PDF、DOCX 三种格式渲染测试。"""

    def test_render_markdown(self):
        """Markdown 含标题、角色、出处标题链接与片段。"""
        text = share_export.render_markdown(
            "报销咨询", MESSAGES, "导出时间：2026-12-28（UTC）"
        )
        # 一级标题与角色二级标题
        self.assertIn("# 报销咨询", text)
        self.assertIn("## 用户", text)
        self.assertIn("## 助手", text)
        # 正文原样保留
        self.assertIn("员工出差回来怎么报销？", text)
        # 企业资料出处标题加页码、片段引用块
        self.assertIn("差旅报销制度（第 3 页）", text)
        self.assertIn("出差归来三日内提交报销单", text)
        # 联网出处用 Markdown 链接语法
        self.assertIn("[示例网页](https://example.com/policy)", text)
        # 文件以换行结尾
        self.assertTrue(text.endswith("\n"))

    def test_render_pdf_magic_and_font(self):
        """PDF 魔数、EOF、STSong-Light 引用与中文编码齐全。"""
        content = share_export.render_pdf("报销咨询", MESSAGES)
        # PDF 文件头魔数
        self.assertTrue(content.startswith(b"%PDF-"))
        # 文件尾标记
        self.assertIn(b"%%EOF", content)
        # 中文 CID 字体引用与编码声明
        self.assertIn(b"STSong-Light", content)
        self.assertIn(b"UniGB-UCS2-H", content)
        # 正文中文以 UTF-16BE 十六进制出现在内容流压缩前不可见，
        # 故只核对交叉引用表存在，中文显示走页面联调目测
        self.assertIn(b"xref", content)
        self.assertIn(b"/Type /Catalog", content)

    def test_render_pdf_long_text_paginates(self):
        """长对话自动分页，页数大于一且文件仍合法。"""
        # 构造 200 条长消息撑出多页
        many = [
            {
                "role": "assistant",
                "content": "这是第%d条较长的中文回答内容，用于撑满页面。" % i,
                "createdAt": "",
                "sources": [],
            }
            for i in range(200)
        ]
        content = share_export.render_pdf("长对话", many)
        # 页对象出现多次说明已分页
        self.assertGreater(content.count(b"/Type /Page "), 1)
        self.assertTrue(content.startswith(b"%PDF-"))

    def test_render_docx_magic_and_parts(self):
        """DOCX 是 zip 包且含主文档、样式与中文正文。"""
        content = share_export.render_docx("报销咨询", MESSAGES)
        # zip 魔数 PK
        self.assertTrue(content.startswith(b"PK"))
        # 打开包核对部件齐全
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            self.assertIn("[Content_Types].xml", names)
            self.assertIn("word/document.xml", names)
            self.assertIn("word/styles.xml", names)
            # 主文档含标题与正文中文
            document = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("报销咨询", document)
        self.assertIn("员工出差回来怎么报销？", document)
        self.assertIn("差旅报销制度", document)

    def test_render_export_dispatch_and_bad_format(self):
        """格式分发三档可用，未知格式抛 ValueError。"""
        self.assertTrue(
            share_export.render_export("markdown", "标题", MESSAGES)
            .decode("utf-8")
            .startswith("# 标题")
        )
        self.assertTrue(
            share_export.render_export("pdf", "标题", MESSAGES)
            .startswith(b"%PDF-")
        )
        self.assertTrue(
            share_export.render_export("docx", "标题", MESSAGES)
            .startswith(b"PK")
        )
        with self.assertRaises(ValueError):
            share_export.render_export("txt", "标题", MESSAGES)

    def test_content_disposition_chinese_filename(self):
        """中文文件名响应头带 RFC 5987 编码名。"""
        header = share_export.content_disposition("报销咨询.md")
        self.assertIn("attachment;", header)
        self.assertIn("filename*=UTF-8''", header)


if __name__ == "__main__":
    # 直接运行本文件执行全部测试
    unittest.main()

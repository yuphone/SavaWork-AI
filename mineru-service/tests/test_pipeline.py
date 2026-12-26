# 任务流水线测试：mock 主服务与 MinerU 本体，跑通领任务到回推全流程与失败归类
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

import httpx
from pypdf import PdfWriter

from app.config import Settings
from app.main_client import MainServiceClient
from app.mineru_client import MineruError, ParseOutcome
from app.failures import ParseFailure
from app.pipeline import ParsePipeline, check_file_integrity
from app.task_store import TaskStore


def make_text_pdf() -> bytes:
    """造一份带文字层信号的最小 PDF 字节。

    入参：无。
    出参: PDF 字节，1 页、带字体与文字绘制。
    """
    content = b"BT /F1 12 Tf " + b"(hello) Tj " * 20 + b"ET"
    compressed = zlib.compress(content)
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Page >> endobj\n"
        b"2 0 obj << /Type /Font /Subtype /Type1 >> endobj\n"
        b"3 0 obj << /Length " + str(len(compressed)).encode() + b" /Filter /FlateDecode >>\nstream\n"
        + compressed + b"\nendstream endobj\n%%EOF"
    )


def make_encrypted_pdf(user_password: str, owner_password: str) -> bytes:
    """造一份真加密的 PDF 字节。

    入参 user_password: 打开密码（用户密码），空串模拟厂商手册所有者密码加密；
    owner_password: 所有者密码，限制复制/打印。
    出参: PDF 字节，1 页空白页、带 /Encrypt 加密字典。
    """
    # 写一份一页空白 PDF 再加密，算法用 pypdf 默认（RC4-128）
    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    writer.encrypt(user_password=user_password, owner_password=owner_password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_result_zip(markdown: str) -> bytes:
    """造一份 MinerU 结果 ZIP。

    入参 markdown: Markdown 全文。
    出参: ZIP 字节，含 markdown.md、structured_content.json 与一张图片。
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("markdown.md", markdown)
        archive.writestr(
            "structured_content.json",
            json.dumps([{"type": "text", "text": markdown, "page_idx": 0}], ensure_ascii=False),
        )
        archive.writestr("images/img_001.png", b"fake-png-bytes")
    return buffer.getvalue()


class FakeMineruClient:
    """MinerU 本体假客户端，按预置结果或异常应答。"""

    def __init__(self, outcomes: list[object]) -> None:
        """初始化。

        入参 outcomes: 每次 parse_file 依次返回的 ParseOutcome 或抛出的 MineruError。
        出参：无。
        """
        # 预置应答队列
        self.outcomes = outcomes
        # 实际被请求的档位记录
        self.requested_tiers: list[str] = []

    def parse_file(self, file_name: str, data: bytes, tier: str, on_stage=None) -> ParseOutcome:
        """模拟解析。

        入参 file_name: 文件名；data: 文件字节；tier: 请求档位；on_stage: 进度回调。
        出参: 预置 ParseOutcome；预置为异常时抛出。
        """
        self.requested_tiers.append(tier)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]


def completed_outcome(markdown: str, tier: str = "flash") -> ParseOutcome:
    """造一份解析成功结果。

    入参 markdown: Markdown 全文；tier: 实际档位。
    出参: ParseOutcome。
    """
    return ParseOutcome(
        task_id="job1", file_id="file1", status="completed", actual_tier=tier,
        duration_ms=100, parser_version="4.5.4", markdown=markdown,
        result_zip=make_result_zip(markdown),
    )


class PipelineTest(unittest.TestCase):
    """流水线全流程与失败归类测试。"""

    def run_pipeline(
        self,
        file_name: str,
        file_bytes: bytes,
        mineru_outcomes: list[object] | None = None,
        settings_overrides: dict[str, object] | None = None,
        detail_status: int = 200,
        result_status: int = 200,
    ) -> tuple[str, dict[str, object], TaskStore, FakeMineruClient]:
        """跑一次流水线并收集回调。

        入参 file_name: 原文件名；file_bytes: 原文件字节；
        mineru_outcomes: MinerU 预置应答；settings_overrides: 配置覆盖；
        detail_status: 详情接口状态码；result_status: 回调接口状态码。
        出参: 四元组（结局、回调请求体、任务存储、假 MinerU 客户端）。
        """
        # 回调请求体收集
        callback_body: dict[str, object] = {}
        # 临时工作目录，测试结束不清理以便断言结果包（系统临时目录自动回收）
        tmp_dir = Path(tempfile.mkdtemp())
        settings_kwargs: dict[str, object] = {
            "parse_service_key": "test-key",
            "tier_ceiling": "standard",
            "work_dir": tmp_dir / "work",
            "result_dir": tmp_dir / "results",
            "callback_max_attempts": 1,
            "public_base_url": "http://adapter.test:8200",
        }
        if settings_overrides:
            settings_kwargs.update(settings_overrides)
        settings = Settings(**settings_kwargs)  # type: ignore[arg-type]
        store = TaskStore(settings.work_dir)
        fake_mineru = FakeMineruClient(list(mineru_outcomes or []))

        def handler(request: httpx.Request) -> httpx.Response:
            """模拟主服务内部接口与签名下载。"""
            path = request.url.path
            if path == "/internal/parse-tasks/ing_test1" and request.method == "GET":
                if detail_status != 200:
                    return httpx.Response(detail_status, json={"code": "TASK_NOT_FOUND", "message": "任务不存在"})
                return httpx.Response(200, json={
                    "protocolVersion": 1, "taskId": "ing_test1", "documentId": "doc_test1",
                    "documentVersion": 1,
                    "contentHash": hashlib.sha256(file_bytes).hexdigest(),
                    "fileName": file_name, "fileType": Path(file_name).suffix.lstrip("."),
                    "fileSize": len(file_bytes), "tierCeiling": "standard",
                    "downloadUrl": "http://main.test/files/original",
                    "downloadExpiresAt": "2026-12-26T21:00:00+08:00",
                    "callbackUrl": "http://main.test/internal/parse-tasks/ing_test1/result",
                })
            if path == "/files/original":
                return httpx.Response(200, content=file_bytes)
            if path.endswith("/started"):
                return httpx.Response(200, json={"taskId": "ing_test1", "accepted": True})
            if path.endswith("/result"):
                callback_body.update(json.loads(request.content))
                if result_status != 200:
                    return httpx.Response(result_status, json={"code": "INTERNAL", "message": "主服务忙"})
                return httpx.Response(200, json={"taskId": "ing_test1", "accepted": True})
            return httpx.Response(404, json={"code": "NOT_FOUND", "message": path})

        pipeline = ParsePipeline(
            settings=settings,
            store=store,
            main_client=MainServiceClient(
                "http://main.test", "test-key", transport=httpx.MockTransport(handler)
            ),
            mineru_client_factory=lambda timeout: fake_mineru,  # type: ignore[arg-type,return-value]
        )
        outcome = pipeline.process_task("ing_test1")
        return outcome, callback_body, store, fake_mineru

    def test_txt_native_success_callback(self) -> None:
        """TXT 原生解析成功，回调带结果包地址、清单与元素数。"""
        outcome, body, store, _ = self.run_pipeline(
            "员工手册.txt", "第一章 总则\n\n正文内容足够长，员工手册解析结果。".encode("utf-8")
        )
        self.assertEqual(outcome, "succeeded")
        self.assertEqual(body["status"], "succeeded")
        self.assertEqual(body["tier"], "flash")
        self.assertEqual(body["mineruVersion"], "savawork-text-native")
        self.assertEqual(body["protocolVersion"], 1)
        self.assertIn("/tasks/ing_test1/result-package", str(body["resultPackageUrl"]))
        manifest_names = [item["fileName"] for item in body["resultManifest"]]  # type: ignore[union-attr]
        self.assertIn("markdown.md", manifest_names)
        self.assertIn("structured_content.json", manifest_names)
        record = store.get("ing_test1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "succeeded")  # type: ignore[union-attr]
        self.assertTrue(Path(record.result_package_path).is_file())  # type: ignore[union-attr]

    def test_pdf_mineru_success(self) -> None:
        """PDF 经 MinerU 解析成功，页数与元素数回推正确。"""
        markdown = "# 报销制度\n\n" + "员工出差报销流程说明，发票与审批要求。" * 5
        outcome, body, _, fake = self.run_pipeline(
            "报销制度.pdf", make_text_pdf(), [completed_outcome(markdown)]
        )
        self.assertEqual(outcome, "succeeded")
        self.assertEqual(body["pageCount"], 1)
        self.assertEqual(body["elementCount"], 1)
        self.assertEqual(body["mineruVersion"], "4.5.4")
        self.assertEqual(fake.requested_tiers, ["flash"])

    def test_encrypted_pdf_non_retryable(self) -> None:
        """真设打开密码的 PDF 归 FILE_ENCRYPTED 且不可重试，不调 MinerU。"""
        encrypted = make_encrypted_pdf(user_password="secret", owner_password="owner123")
        outcome, body, _, fake = self.run_pipeline("机密.pdf", encrypted)
        self.assertEqual(outcome, "failed")
        self.assertEqual(body["failureCode"], "FILE_ENCRYPTED")
        self.assertFalse(body["retryable"])
        self.assertEqual(fake.requested_tiers, [])

    def test_owner_password_empty_user_password_parses(self) -> None:
        """所有者密码加密但打开密码为空（厂商手册常见）应放行送 MinerU 解析成功。"""
        encrypted = make_encrypted_pdf(user_password="", owner_password="owner123")
        markdown = "# MELSEC 手册\n\n" + "模块规格与接线说明。".ljust(60, "。")
        outcome, body, _, fake = self.run_pipeline(
            "MELSEC手册.pdf", encrypted, [completed_outcome(markdown)]
        )
        self.assertEqual(outcome, "succeeded")
        self.assertEqual(body["status"], "succeeded")
        self.assertEqual(len(fake.requested_tiers), 1)

    def test_check_file_integrity_encryption_variants(self) -> None:
        """完整性检查：空打开密码通过、真打开密码抛 FILE_ENCRYPTED、未加密通过。"""
        # 所有者密码加密、打开密码为空：不抛异常
        check_file_integrity(".pdf", make_encrypted_pdf("", "owner123"))
        # 未加密普通 PDF：不抛异常
        check_file_integrity(".pdf", make_text_pdf())
        # 真打开密码：抛 FILE_ENCRYPTED
        with self.assertRaises(ParseFailure) as ctx:
            check_file_integrity(".pdf", make_encrypted_pdf("secret", "owner123"))
        self.assertEqual(ctx.exception.code, "FILE_ENCRYPTED")

    def test_unsupported_format_non_retryable(self) -> None:
        """白名单外格式归 FORMAT_UNSUPPORTED 不可重试。"""
        outcome, body, _, _ = self.run_pipeline("程序.exe", b"MZfake")
        self.assertEqual(outcome, "failed")
        self.assertEqual(body["failureCode"], "FORMAT_UNSUPPORTED")
        self.assertFalse(body["retryable"])

    def test_file_too_large_non_retryable(self) -> None:
        """超大小归 FILE_TOO_LARGE 不可重试，下载前拦截。"""
        outcome, body, _, _ = self.run_pipeline(
            "大文件.pdf", make_text_pdf(), settings_overrides={"max_file_bytes": 10}
        )
        self.assertEqual(body["failureCode"], "FILE_TOO_LARGE")
        self.assertFalse(body["retryable"])

    def test_page_limit_non_retryable(self) -> None:
        """扫描件模型档超页数护栏归 PAGE_LIMIT_EXCEEDED 不可重试。"""
        scanned = (
            b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n"
            b"2 0 obj << /Subtype /Image /Width 100 /Height 100 >> endobj\n%%EOF"
        )
        outcome, body, _, _ = self.run_pipeline(
            "扫描件.pdf", scanned, settings_overrides={"max_model_pages": 0}
        )
        self.assertEqual(body["failureCode"], "PAGE_LIMIT_EXCEEDED")
        self.assertFalse(body["retryable"])

    def test_mineru_timeout_retryable(self) -> None:
        """MinerU 超时归 PARSE_TIMEOUT 可重试。"""
        outcome, body, _, _ = self.run_pipeline(
            "制度.pdf", make_text_pdf(), [MineruError("parse_timeout", "解析超时")]
        )
        self.assertEqual(body["failureCode"], "PARSE_TIMEOUT")
        self.assertTrue(body["retryable"])

    def test_detail_404_discarded(self) -> None:
        """任务详情 404 直接丢弃，不回调、不留记录。"""
        outcome, body, store, _ = self.run_pipeline("制度.pdf", make_text_pdf(), detail_status=404)
        self.assertEqual(outcome, "discarded")
        self.assertEqual(body, {})
        self.assertIsNone(store.get("ing_test1"))

    def test_quality_upgrade_reparses_once(self) -> None:
        """质检不过升一档重解析，实际档位记升档后档位。"""
        poor = completed_outcome("短")
        good_markdown = "# 制度\n\n" + "升档后解析出的完整正文内容，足够长通过质检。" * 3
        good = completed_outcome(good_markdown, tier="basic")
        outcome, body, _, fake = self.run_pipeline("制度.pdf", make_text_pdf(), [poor, good])
        self.assertEqual(outcome, "succeeded")
        self.assertEqual(fake.requested_tiers, ["flash", "basic"])
        self.assertEqual(body["tier"], "basic")

    def test_callback_failure_keeps_record_for_patrol(self) -> None:
        """回调送达失败时本地记录保留 succeeded，巡检可查。"""
        outcome, body, store, _ = self.run_pipeline(
            "手册.txt", "正文内容足够长的员工手册文本。".encode("utf-8"), result_status=500
        )
        self.assertEqual(outcome, "callback_failed")
        record = store.get("ing_test1")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, "succeeded")  # type: ignore[union-attr]
        self.assertTrue(record.result_manifest)  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()

# 主服务客户端测试：换详情、下载断点续传、签名过期换新、哈希校验、回调重试
# 全部用 httpx MockTransport 模拟主服务，不连真实服务
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app.failures import ParseFailure
from app.main_client import MainServiceClient, ParseTaskDetail

# 测试原文件内容
FILE_BYTES = b"hello savawork parse download resume test bytes"


def make_detail(download_url: str = "http://main.test/files/a.txt") -> ParseTaskDetail:
    """造一份任务详情。

    入参 download_url: 签名下载地址。
    出参: ParseTaskDetail，大小与哈希与 FILE_BYTES 对应。
    """
    return ParseTaskDetail(
        protocol_version=1,
        task_id="ing_test1",
        document_id="doc_test1",
        document_version=1,
        content_hash=hashlib.sha256(FILE_BYTES).hexdigest(),
        file_name="说明.txt",
        file_type="txt",
        file_size=len(FILE_BYTES),
        tier_ceiling="standard",
        download_url=download_url,
        download_expires_at="2026-12-26T21:00:00+08:00",
        callback_url="http://main.test/internal/parse-tasks/ing_test1/result",
    )


class MainClientTest(unittest.TestCase):
    """主服务内部接口客户端测试。"""

    def test_get_task_detail(self) -> None:
        """换详情应带共享密钥头并解析全部字段，相对地址补成绝对。"""

        def handler(request: httpx.Request) -> httpx.Response:
            """模拟主服务详情接口。"""
            assert request.headers["X-Parse-Service-Key"] == "test-key"
            return httpx.Response(200, json={
                "protocolVersion": 1, "taskId": "ing_test1", "documentId": "doc_test1",
                "documentVersion": 2, "contentHash": "abc", "fileName": "制度.pdf",
                "fileType": "pdf", "fileSize": 123, "tierCeiling": "basic",
                "downloadUrl": "/internal/files/abc", "downloadExpiresAt": "2026-12-26T21:00:00+08:00",
                "callbackUrl": "/internal/parse-tasks/ing_test1/result",
            })

        client = MainServiceClient("http://main.test", "test-key", transport=httpx.MockTransport(handler))
        detail = client.get_task_detail("ing_test1")
        self.assertEqual(detail.document_version, 2)
        self.assertEqual(detail.download_url, "http://main.test/internal/files/abc")
        self.assertEqual(detail.callback_url, "http://main.test/internal/parse-tasks/ing_test1/result")

    def test_download_resume_with_range(self) -> None:
        """已有部分文件时应带 Range 头续传，拼完整并通过哈希校验。"""
        seen_range: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """模拟支持 Range 的签名下载地址。"""
            seen_range.append(request.headers.get("Range", ""))
            return httpx.Response(206, content=FILE_BYTES[10:])

        client = MainServiceClient("http://main.test", "k", transport=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "original.txt"
            destination.write_bytes(FILE_BYTES[:10])
            result = client.download_original(make_detail(), destination)
            self.assertEqual(result.read_bytes(), FILE_BYTES)
        self.assertEqual(seen_range, ["bytes=10-"])

    def test_download_expired_url_refresh(self) -> None:
        """签名地址 403 过期后应换新详情地址重试成功。"""
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """旧地址 403、新地址给文件。"""
            calls.append(request.url.path)
            if request.url.path == "/files/old.txt":
                return httpx.Response(403, json={"code": "EXPIRED", "message": "地址过期"})
            return httpx.Response(200, content=FILE_BYTES)

        client = MainServiceClient("http://main.test", "k", transport=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "original.txt"
            result = client.download_original(
                make_detail("http://main.test/files/old.txt"),
                destination,
                refresh_detail=lambda: make_detail("http://main.test/files/new.txt"),
            )
            self.assertEqual(result.read_bytes(), FILE_BYTES)
        self.assertEqual(calls, ["/files/old.txt", "/files/new.txt"])

    def test_download_hash_mismatch_fails(self) -> None:
        """下载内容哈希对不上应归 DOWNLOAD_FAILED 可重试。"""

        def handler(request: httpx.Request) -> httpx.Response:
            """返回被篡改的内容。"""
            return httpx.Response(200, content=b"X" * len(FILE_BYTES))

        client = MainServiceClient("http://main.test", "k", transport=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ParseFailure) as caught:
                client.download_original(make_detail(), Path(tmp) / "original.txt", max_attempts=2)
        self.assertEqual(caught.exception.code, "DOWNLOAD_FAILED")
        self.assertTrue(caught.exception.retryable)

    def test_callback_retries_on_5xx(self) -> None:
        """回调遇 5xx 应退避重试，成功后返回回执。"""
        attempts: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            """前两次 500、第三次成功。"""
            attempts.append(1)
            if len(attempts) < 3:
                return httpx.Response(500, json={"code": "INTERNAL", "message": "主服务忙"})
            return httpx.Response(200, json={"taskId": "ing_test1", "accepted": True})

        client = MainServiceClient("http://main.test", "k", transport=httpx.MockTransport(handler))
        with mock.patch("app.main_client.time.sleep", return_value=None):
            ack = client.report_result("http://main.test/result", {"status": "succeeded"}, max_attempts=3)
        self.assertTrue(ack["accepted"])
        self.assertEqual(len(attempts), 3)


if __name__ == "__main__":
    unittest.main()

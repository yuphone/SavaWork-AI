# MinerU 客户端测试：用 MockTransport 模拟 V1 Tasks 全流程，不连真实服务
import io
import json
import unittest
import zipfile

import httpx

from app.mineru_client import MineruClient, extract_markdown


def make_result_zip() -> bytes:
    """造一份 MinerU 结果 ZIP 字节。

    入参：无。
    出参: ZIP 字节，含 markdown.md 与 structured_content.json。
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("markdown.md", "# 标题\n\n正文内容")
        archive.writestr("structured_content.json", "{}")
    return buffer.getvalue()


class MineruClientTest(unittest.TestCase):
    """V1 Tasks 创建、上传、轮询、下载全流程测试。"""

    def test_parse_file_full_flow(self) -> None:
        """全流程应返回 completed、实际档位与 Markdown。"""
        # 结果 ZIP 字节，下载接口返回它
        result_zip = make_result_zip()

        def handler(request: httpx.Request) -> httpx.Response:
            """模拟 MinerU 本体各接口。

            入参 request: 客户端请求。
            出参: 按路径返回的模拟响应。
            """
            # 请求路径
            path = request.url.path
            if path == "/v1/tasks" and request.method == "POST":
                # 校验创建请求带档位与文件清单
                payload = json.loads(request.content)
                assert payload["tier"] == "basic"
                assert payload["files"][0]["file_name"] == "制度.pdf"
                return httpx.Response(
                    202,
                    json={
                        "task_id": "job_test",
                        "status": "waiting-file",
                        "files": [
                            {
                                "file_id": "file_test",
                                "file_name": "制度.pdf",
                                "status": "waiting-file",
                                "upload": {
                                    "url": "http://mineru.test/v1/tasks/job_test/uploads/file_test",
                                    "headers": {"Content-Type": "application/octet-stream"},
                                    "expires_at": 1792731600,
                                },
                            }
                        ],
                    },
                )
            if path == "/v1/tasks/job_test/uploads/file_test" and request.method == "PUT":
                return httpx.Response(200, json={"task_id": "job_test", "file_id": "file_test", "status": "pending"})
            if path == "/v1/tasks/job_test" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "task_id": "job_test",
                        "status": "completed",
                        "files": [
                            {
                                "file_id": "file_test",
                                "file_name": "制度.pdf",
                                "status": "completed",
                                "parse": {"tier": "basic", "duration_ms": 1234, "parser_version": "4.5.4"},
                                "result_url": "http://mineru.test/results/file_test.zip",
                            }
                        ],
                    },
                )
            if path == "/results/file_test.zip":
                return httpx.Response(200, content=result_zip)
            return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})

        client = MineruClient(
            api_url="http://mineru.test",
            poll_interval_seconds=0.01,
            transport=httpx.MockTransport(handler),
        )
        outcome = client.parse_file("制度.pdf", b"%PDF-fake", "basic")
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(outcome.actual_tier, "basic")
        self.assertEqual(outcome.duration_ms, 1234)
        self.assertIn("正文内容", outcome.markdown)
        self.assertEqual(len(outcome.zip_entries), 2)

    def test_extract_markdown_prefers_markdown_md(self) -> None:
        """提取 Markdown 应优先 markdown.md。"""
        markdown, entries = extract_markdown(make_result_zip())
        self.assertIn("# 标题", markdown)
        self.assertEqual(entries[0]["name"], "markdown.md")


if __name__ == "__main__":
    unittest.main()

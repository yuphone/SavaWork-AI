# 巡检与健康接口测试：契约 /health、/tasks/{taskId}、结果包 Range 下载、demo 保留
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.task_store import TaskRecord, TaskStore, result_package_url

# 测试共享密钥
TEST_KEY = "test-secret-key"
# 结果包内容，长度足够测 Range
PACKAGE_BYTES = b"PK-fake-result-package-" + b"x" * 200


class PatrolApiTest(unittest.TestCase):
    """正式对接接口与 demo 保留测试。"""

    def setUp(self) -> None:
        """造应用与一条已成功任务记录。

        入参：无。
        出参：无，client 与 store 挂到实例上。
        """
        tmp_dir = Path(tempfile.mkdtemp())
        self.settings = Settings(
            parse_service_key=TEST_KEY,
            tier_ceiling="basic",
            work_dir=tmp_dir / "work",
            result_dir=tmp_dir / "results",
            worker_enabled=False,
            public_base_url="http://adapter.test:8200",
            # MinerU 本体指向无人监听端口，健康检查应报 mineruOk 为 false
            mineru_api_url="http://127.0.0.1:9",
        )
        self.store = TaskStore(self.settings.work_dir)
        package_path = self.store.results_dir / "ing_done" / "result.zip"
        package_path.parent.mkdir(parents=True, exist_ok=True)
        package_path.write_bytes(PACKAGE_BYTES)
        self.store.save(TaskRecord(
            task_id="ing_done", status="succeeded", tier="basic", duration_ms=1234,
            result_package_path=str(package_path),
            result_manifest=[{"fileName": "markdown.md", "size": 10, "sha256": "abc"}],
        ))
        app = create_app(self.settings, store=self.store, start_worker=False)
        self.client = TestClient(app)

    def test_health_requires_key_and_reports_fields(self) -> None:
        """健康检查无密钥 401，带密钥返回契约字段，本体不可用时 ok 为 false。"""
        self.assertEqual(self.client.get("/health").status_code, 401)
        response = self.client.get("/health", headers={"X-Parse-Service-Key": TEST_KEY})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["mineruOk"])
        self.assertEqual(payload["adapterVersion"], "1.0.0")
        self.assertEqual(payload["mineruVersion"], "4.5.4")
        self.assertEqual(payload["tierCeiling"], "basic")
        self.assertEqual(payload["queueDepth"], 0)
        self.assertIn("reason", payload)

    def test_patrol_succeeded_issues_fresh_url(self) -> None:
        """巡检成功任务返回状态与新签发结果包地址及清单。"""
        response = self.client.get(
            "/tasks/ing_done", headers={"X-Parse-Service-Key": TEST_KEY}
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["tier"], "basic")
        self.assertIn("/tasks/ing_done/result-package?expires=", payload["resultPackageUrl"])
        self.assertEqual(payload["resultManifest"][0]["fileName"], "markdown.md")
        self.assertIn("resultPackageExpiresAt", payload)

    def test_patrol_unknown_task_404(self) -> None:
        """巡检无此任务返回 404 统一 Error 结构。"""
        response = self.client.get(
            "/tasks/ing_missing", headers={"X-Parse-Service-Key": TEST_KEY}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "TASK_NOT_FOUND")
        self.assertIn("requestId", response.json())

    def test_result_package_range_download(self) -> None:
        """结果包签名地址可下载且支持 Range 断点续传。"""
        url, _ = result_package_url("http://adapter.test:8200", TEST_KEY, "ing_done", 1800)
        path = url.split("http://adapter.test:8200", 1)[1]
        full = self.client.get(path)
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.content, PACKAGE_BYTES)
        partial = self.client.get(path, headers={"Range": "bytes=10-19"})
        self.assertEqual(partial.status_code, 206)
        self.assertEqual(partial.content, PACKAGE_BYTES[10:20])

    def test_result_package_expired_token_rejected(self) -> None:
        """过期签名地址拒绝下载，提示经巡检换新。"""
        url, _ = result_package_url("http://adapter.test:8200", TEST_KEY, "ing_done", -10)
        path = url.split("http://adapter.test:8200", 1)[1]
        self.assertEqual(self.client.get(path).status_code, 401)
        # 带共享密钥头仍可下载（巡检后直取）
        ok = self.client.get(
            "/tasks/ing_done/result-package", headers={"X-Parse-Service-Key": TEST_KEY}
        )
        self.assertEqual(ok.status_code, 200)

    def test_demo_page_still_available(self) -> None:
        """demo 页面保留可用，正式接口不影响 demo。"""
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("MinerU", response.text)


if __name__ == "__main__":
    unittest.main()

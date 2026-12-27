"""MinerU 解析对接测试，SQLite 临时库加假 Redis 与假结果包。

依赖 FastAPI、SQLAlchemy、aiosqlite 等服务端依赖；本地未装
依赖时自动跳过，服务器 uv 环境可直接运行：
python -m unittest discover -s tests -v
覆盖派单复用、任务详情与签名下载 Range、报开始幂等、回推
入库与重复回推、迟到旧版本与已删除丢弃、失败十项归类与
自动重试退避、元素整批换版哈希复用摘要、摘要计数与无公司
指定模型保持 pending、parse-status 判权、reprocess 三档
scope、清单哈希校验与路径穿越拒绝、巡检超时找回。
不连真实 Redis、MinerU 与模型：队列、结果包下载、摘要生成
与巡检查询均用内存替身。
"""

# asyncio：异步业务函数驱动
import asyncio
# hashlib：种子文件与清单哈希
import hashlib
# io：内存 zip 结果包构造
import io
# json：结构化结果构造
import json
# tempfile：临时存储目录与 SQLite 文件
import tempfile
# unittest：标准库测试框架
import unittest
# uuid：种子标识唯一后缀
import uuid
# zipfile：结果包归档构造
import zipfile
# datetime：种子时间与超时构造
from datetime import datetime, timedelta

try:
    # FastAPI 测试应用
    from fastapi import FastAPI
    # JSON 响应，统一错误替身
    from fastapi.responses import JSONResponse
    # FastAPI 测试客户端
    from fastapi.testclient import TestClient
    # SQLAlchemy 异步引擎与会话工厂
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
except ImportError:
    # 依赖未装时整文件跳过
    FastAPI = None


class _FakeRedis:
    """内存 Redis 替身：派发标记与队列列表。"""

    def __init__(self) -> None:
        """初始化标记集合与队列字典。入参无，出参无。"""
        # 已占位标记键集合
        self.markers: set[str] = set()
        # 队列键到任务标识列表
        self.queues: dict[str, list[str]] = {}

    async def set(self, key, value, ex=None, nx=False):
        """模拟 SET NX：入参键值与选项，返回值是否占位成功。"""
        # NX 且已存在则失败
        if nx and key in self.markers:
            return None
        # 占位成功
        self.markers.add(key)
        return True

    async def rpush(self, key, value):
        """模拟 RPUSH：入参队列键与任务标识，返回值队列长度。"""
        # 追加到队列
        self.queues.setdefault(key, []).append(value)
        return len(self.queues[key])

    async def lrange(self, key, start, stop):
        """模拟 LRANGE：入参队列键与范围，返回值任务标识列表。"""
        return list(self.queues.get(key, []))

    async def delete(self, key):
        """模拟 DEL：入参键，返回值删除数。"""
        # 清标记
        self.markers.discard(key)
        return 1


@unittest.skipIf(FastAPI is None, "服务端依赖未安装，跳过解析对接测试")
class ParseServiceTest(unittest.TestCase):
    """MinerU 主服务对接集成测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """建临时库、种子用户并挂知识库与内部路由。

        入参：无。返回值：无。外部依赖全部内存替身。
        """
        # 延迟导入，依赖缺失时不触发
        from app.core import storage as storage_module
        from app.core.database import Base, get_db_session
        from app.core.errors import ApiError, build_error_body
        from app.modules.auth.models import AuditLog, FileRecord, User
        from app.modules.knowledge import parse_service
        from app.modules.knowledge import service as knowledge_service
        from app.modules.knowledge.models import (
            Document, DocumentCategory, DocumentElement, DocumentVersion,
            DocumentVisibilityRole, DocumentVisibilityUser, IngestionTask,
        )
        from app.modules.knowledge.parse_router import router as parse_router
        from app.modules.knowledge.router import router as knowledge_router
        from app.modules.models.models import ModelConfig

        # 保存模块与模型引用供用例使用
        cls.parse_service = parse_service
        cls.knowledge_service = knowledge_service
        cls.storage = storage_module
        cls.User = User
        cls.FileRecord = FileRecord
        cls.Document = Document
        cls.DocumentVersion = DocumentVersion
        cls.DocumentElement = DocumentElement
        cls.IngestionTask = IngestionTask
        cls.ModelConfig = ModelConfig
        # 临时目录：文件存储与 SQLite
        cls.temp_dir = tempfile.TemporaryDirectory()
        storage_module.settings.file_storage_local_dir = cls.temp_dir.name
        # 解析配置：共享密钥与基址
        parse_service.settings.parse_service_key = "test-parse-key"
        parse_service.settings.parse_public_base_url = "http://127.0.0.1:8000"
        parse_service.settings.parse_service_url = "http://127.0.0.1:8200"
        # 假 Redis 替换队列客户端
        cls.fake_redis = _FakeRedis()
        parse_service.redis_client = cls.fake_redis
        # 结果包字节，逐用例设置后假下载写入
        cls.package_bytes = b""

        async def fake_download(url, dest):
            """假结果包下载：入参地址与落盘路径，写预置 zip 字节。"""
            dest.write_bytes(cls.package_bytes)

        # 替换结果包下载为内存替身
        parse_service._download_package = fake_download

        async def fake_summary(model, element, image_bytes, image_mime):
            """假摘要生成：入参模型与元素，返回值固定摘要。"""
            return f"{element.element_type}摘要"

        # 替换摘要模型调用为内存替身
        parse_service.generate_element_summary = fake_summary
        # SQLite 临时引擎
        cls.engine = create_async_engine(
            f"sqlite+aiosqlite:///{cls.temp_dir.name}/parse-test.db"
        )
        # 会话工厂
        cls.factory = async_sessionmaker(cls.engine, expire_on_commit=False)
        # 建表清单：本测试涉及的表
        tables = [
            User.__table__, FileRecord.__table__, AuditLog.__table__,
            Document.__table__, DocumentCategory.__table__,
            DocumentVersion.__table__, DocumentVisibilityRole.__table__,
            DocumentVisibilityUser.__table__, IngestionTask.__table__,
            DocumentElement.__table__, ModelConfig.__table__,
        ]

        async def init_db():
            """建表并种子管理员、员工与公司指定模型。"""
            async with cls.engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, tables=tables
                    )
                )
            # 种子时间
            now = datetime(2026, 12, 26, 12, 0, 0)
            async with cls.factory() as session:
                session.add_all([
                    User(
                        id="usr_admin", email="admin@test.local",
                        password_hash="x", display_name="管理员",
                        role="admin", status="active",
                        created_at=now, updated_at=now,
                    ),
                    User(
                        id="usr_emp", email="emp@test.local",
                        password_hash="x", display_name="员工",
                        role="employee", status="active",
                        created_at=now, updated_at=now,
                    ),
                    ModelConfig(
                        id="mdl_designated", name="公司指定模型",
                        provider="openai", model_name="vision-model",
                        base_url="http://127.0.0.1:9000/v1", scope="company",
                        is_default=1, enabled=1, company_designated=1,
                        created_at=now, updated_at=now,
                    ),
                ])
                await session.commit()

        # 执行建库种子
        asyncio.run(init_db())
        # 测试应用：知识库对外路由加内部路由
        app = FastAPI()

        @app.exception_handler(ApiError)
        async def api_error_handler(request, exc):
            """统一错误替身：入参请求与异常，返回值 Error JSON。"""
            return JSONResponse(
                status_code=exc.status_code,
                content=build_error_body(exc.code, exc.message),
            )

        async def override_session():
            """会话依赖替身：产出测试库会话。"""
            async with cls.factory() as session:
                yield session

        # 覆盖数据库会话依赖
        app.dependency_overrides[get_db_session] = override_session
        app.include_router(knowledge_router, prefix="/api/v1")
        app.include_router(parse_router, prefix="/internal")
        # 测试客户端
        cls.client = TestClient(app)
        # 内部接口共享密钥头
        cls.key_headers = {"X-Parse-Service-Key": "test-parse-key"}

    @classmethod
    def tearDownClass(cls) -> None:
        """清理临时目录。入参无，返回值无。"""
        cls.temp_dir.cleanup()

    def _seed(self, visibility="company", status="pending_parse"):
        """种子一份资料、版本、原文件与排队解析任务。

        入参：visibility 可见范围、status 资料状态。
        返回值：(document_id, version_id, task_id, content_hash)。
        """
        # 唯一后缀防用例间串数据
        suffix = uuid.uuid4().hex[:12]
        # 标识组
        document_id = f"doc_{suffix}"
        version_id = f"ver_{suffix}"
        file_id = f"fil_{suffix}"
        task_id = f"ing_{suffix}"
        # 原文件内容与哈希
        content = b"%PDF-fake-content-" + suffix.encode()
        content_hash = hashlib.sha256(content).hexdigest()
        # 原文件落存储
        self.storage.save_bytes(f"documents/{file_id}.pdf", content)
        # 种子时间
        now = datetime(2026, 12, 26, 12, 0, 0)

        async def seed():
            """写种子行并提交。"""
            async with self.factory() as session:
                session.add_all([
                    self.FileRecord(
                        id=file_id, storage_type="local",
                        storage_key=f"documents/{file_id}.pdf",
                        original_name="制度.pdf",
                        mime_type="application/pdf",
                        size_bytes=len(content), sha256=content_hash,
                        category="document", owner_user_id="usr_admin",
                        quarantined=0, created_at=now, updated_at=now,
                    ),
                    self.Document(
                        id=document_id, title="制度.pdf",
                        visibility=visibility, status=status,
                        uploader_user_id="usr_admin",
                        current_version_id=version_id,
                        content_hash=content_hash,
                        summary_status="pending",
                        created_at=now, updated_at=now,
                    ),
                    self.DocumentVersion(
                        id=version_id, document_id=document_id,
                        file_id=file_id, version_no=1, status=status,
                        content_hash=content_hash,
                        summary_status="pending",
                        created_at=now, updated_at=now,
                    ),
                    self.IngestionTask(
                        id=task_id, document_id=document_id,
                        document_version_id=version_id, task_type="parse",
                        status="queued", protocol_version=1,
                        created_at=now, updated_at=now,
                    ),
                ])
                await session.commit()

        # 执行种子
        asyncio.run(seed())
        return document_id, version_id, task_id, content_hash

    def _make_package(self, elements, extra_files=None):
        """构造结果包 zip 与清单并预置假下载字节。

        入参：elements 结构化元素列表、extra_files 附加文件字典。
        返回值：清单条目列表。
        """
        # 包内文件：结构化 JSON、Markdown 与附加图片
        files = {
            "structured_content.json": json.dumps(
                elements, ensure_ascii=False
            ).encode(),
            "markdown.md": "# 制度\n正文".encode(),
        }
        files.update(extra_files or {})
        # 清单逐项大小与哈希
        manifest = [
            {
                "fileName": name, "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for name, data in files.items()
        ]
        # 打 zip 包
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as bundle:
            for name, data in files.items():
                bundle.writestr(name, data)
        # 预置假下载字节
        type(self).package_bytes = buffer.getvalue()
        return manifest

    def _result_payload(self, document_id, content_hash, manifest, **over):
        """构造成功回推入参字典，over 覆盖字段。"""
        # 基础成功回推
        payload = {
            "protocolVersion": 1, "documentId": document_id,
            "documentVersion": 1, "contentHash": content_hash,
            "status": "succeeded", "tier": "basic",
            "mineruVersion": "4.5.4", "pageCount": 3,
            "elementCount": 4, "durationMs": 1200,
            "resultPackageUrl": "http://127.0.0.1:8200/pkg.zip",
            "resultManifest": manifest,
        }
        payload.update(over)
        return payload

    def _sample_elements(self):
        """样本元素：标题、正文、图片、表格各一。"""
        return [
            {"type": "text", "text": "第一章 总则", "text_level": 1,
             "page_idx": 0},
            {"type": "text", "text": "报销需提交发票。", "page_idx": 0},
            {"type": "image", "img_path": "images/img_001.png",
             "image_caption": ["整机示意"], "page_idx": 1},
            {"type": "table",
             "table_body": "<table><tr><td>项目</td><td>标准</td></tr>"
                           "<tr><td>住宿</td><td>300</td></tr></table>",
             "table_caption": ["报销标准表"], "page_idx": 2},
        ]

    def test_dispatch_reuse_and_detail_started_download(self):
        """派单复用、详情、报开始幂等与签名下载 Range。"""
        document_id, _ver, task_id, content_hash = self._seed()
        # 同一任务派发两次只入队一次
        asyncio.run(self.parse_service.dispatch_task(task_id))
        asyncio.run(self.parse_service.dispatch_task(task_id))
        queue = self.fake_redis.queues.get("savawork:parse:queue", [])
        self.assertEqual(queue.count(task_id), 1)
        # 无密钥内部接口 401
        resp = self.client.get(f"/internal/parse-tasks/{task_id}")
        self.assertEqual(resp.status_code, 401)
        # 换任务详情
        resp = self.client.get(
            f"/internal/parse-tasks/{task_id}", headers=self.key_headers
        )
        self.assertEqual(resp.status_code, 200)
        detail = resp.json()
        self.assertEqual(detail["protocolVersion"], 1)
        self.assertEqual(detail["documentId"], document_id)
        self.assertEqual(detail["contentHash"], content_hash)
        self.assertEqual(detail["tierCeiling"], "standard")
        # 签名下载 Range 只取前 4 字节
        download_path = detail["downloadUrl"].split("8000", 1)[1]
        resp = self.client.get(
            download_path, headers={"Range": "bytes=0-3"}
        )
        self.assertEqual(resp.status_code, 206)
        self.assertEqual(resp.content, b"%PDF")
        # 报开始两次，尝试次数只加一
        for _ in range(2):
            resp = self.client.post(
                f"/internal/parse-tasks/{task_id}/started",
                headers=self.key_headers,
                json={"protocolVersion": 1, "tier": "basic",
                      "tierReason": "图片占比高", "mineruVersion": "4.5.4"},
            )
            self.assertEqual(resp.status_code, 200)
        # 查任务与资料状态
        async def check():
            async with self.factory() as session:
                task = await session.get(self.IngestionTask, task_id)
                doc = await session.get(self.Document, document_id)
                return task.attempt_count, task.status, doc.status
        self.assertEqual(asyncio.run(check()), (1, "running", "processing"))

    def test_result_success_summary_and_duplicate(self):
        """回推入库 ready、摘要计数、重复回推幂等、摘要补齐。"""
        document_id, version_id, task_id, content_hash = self._seed()
        manifest = self._make_package(
            self._sample_elements(),
            {"images/img_001.png": b"\x89PNG-fake"},
        )
        payload = self._result_payload(document_id, content_hash, manifest)
        # 回推成功
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["accepted"])
        # 重复回推只认第一次
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        self.assertTrue(resp.json()["alreadyProcessed"])
        # 资料 ready、摘要 pending 0/2、元素四条
        async def check_doc():
            async with self.factory() as session:
                doc = await session.get(self.Document, document_id)
                from sqlalchemy import func, select
                count = (await session.execute(
                    select(func.count()).select_from(self.DocumentElement)
                    .where(
                        self.DocumentElement.document_version_id == version_id,
                        self.DocumentElement.deleted_at.is_(None),
                    )
                )).scalar()
                return (
                    doc.status, doc.summary_status,
                    doc.summary_done_count, doc.summary_total_count,
                    doc.element_count, count, doc.parse_tier,
                )
        self.assertEqual(
            asyncio.run(check_doc()),
            ("ready", "pending", 0, 2, 4, 4, "basic"),
        )
        # 摘要 worker 补齐后 done 2/2
        async def run_summary():
            async with self.factory() as session:
                return await self.parse_service.process_summary_batch(session)
        stats = asyncio.run(run_summary())
        self.assertGreaterEqual(stats["done"], 2)
        self.assertEqual(
            asyncio.run(check_doc())[:4], ("ready", "done", 2, 2)
        )

    def test_discarded_late_and_deleted_and_mismatch(self):
        """迟到旧版本与已删除丢弃、串包 409。"""
        document_id, version_id, task_id, content_hash = self._seed()
        manifest = self._make_package(self._sample_elements())
        payload = self._result_payload(document_id, content_hash, manifest)
        # 串包哈希对不上 409
        bad = dict(payload, contentHash="0" * 64)
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=bad,
        )
        self.assertEqual(resp.status_code, 409)
        # 模拟更新版本：当前版本指向新版本，旧任务迟到丢弃
        async def supersede():
            async with self.factory() as session:
                doc = await session.get(self.Document, document_id)
                doc.current_version_id = "ver_newer"
                await session.commit()
        asyncio.run(supersede())
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["discarded"])
        # 已删除资料回推丢弃
        doc2, _v2, task2, hash2 = self._seed()
        async def delete_doc():
            async with self.factory() as session:
                doc = await session.get(self.Document, doc2)
                doc.deleted_at = datetime(2026, 12, 26, 13, 0, 0)
                await session.commit()
        asyncio.run(delete_doc())
        payload2 = self._result_payload(doc2, hash2, manifest)
        resp = self.client.post(
            f"/internal/parse-tasks/{task2}/result",
            headers=self.key_headers, json=payload2,
        )
        self.assertTrue(resp.json()["discarded"])
        # 已删除任务详情 404
        resp = self.client.get(
            f"/internal/parse-tasks/{task2}", headers=self.key_headers
        )
        self.assertEqual(resp.status_code, 404)

    def test_failure_retry_and_classification(self):
        """失败十项归类、可重试退避与耗尽、不可重试直达 failed。"""
        # 十项映射口径
        mapping = self.parse_service.FAILURE_RETRYABLE
        self.assertEqual(len(mapping), 10)
        self.assertFalse(mapping["FILE_ENCRYPTED"])
        self.assertTrue(mapping["RESOURCE_EXHAUSTED"])
        # 可重试失败：退避排队，资料回待解析
        document_id, _ver, task_id, content_hash = self._seed()
        fail = {
            "protocolVersion": 1, "documentId": document_id,
            "documentVersion": 1, "contentHash": content_hash,
            "status": "failed", "tier": "basic", "durationMs": 500,
            "failureCode": "PARSE_TIMEOUT", "failureReason": "解析超时",
            "retryable": True,
        }
        # 先报开始计一次尝试
        self.client.post(
            f"/internal/parse-tasks/{task_id}/started",
            headers=self.key_headers,
            json={"protocolVersion": 1, "tier": "basic"},
        )
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=fail,
        )
        self.assertEqual(resp.status_code, 200)
        async def check_task():
            async with self.factory() as session:
                task = await session.get(self.IngestionTask, task_id)
                doc = await session.get(self.Document, document_id)
                return (
                    task.status, task.retry_count, task.next_retry_at,
                    doc.status,
                )
        status, retry_count, next_retry, doc_status = asyncio.run(check_task())
        self.assertEqual((status, retry_count, doc_status),
                         ("queued", 1, "pending_parse"))
        self.assertIsNotNone(next_retry)
        # 不可重试失败直达 failed 并写代码
        doc2, _v2, task2, hash2 = self._seed()
        fail2 = dict(
            fail, documentId=doc2, contentHash=hash2,
            failureCode="FILE_ENCRYPTED", failureReason="文件已加密",
            retryable=False,
        )
        self.client.post(
            f"/internal/parse-tasks/{task2}/result",
            headers=self.key_headers, json=fail2,
        )
        async def check_doc2():
            async with self.factory() as session:
                doc = await session.get(self.Document, doc2)
                return doc.status, doc.failure_code
        self.assertEqual(
            asyncio.run(check_doc2()), ("failed", "FILE_ENCRYPTED")
        )
        # 未知失败代码 400
        doc3, _v3, task3, hash3 = self._seed()
        fail3 = dict(fail, documentId=doc3, contentHash=hash3,
                     failureCode="NOPE", failureReason="x")
        resp = self.client.post(
            f"/internal/parse-tasks/{task3}/result",
            headers=self.key_headers, json=fail3,
        )
        self.assertEqual(resp.status_code, 400)

    def test_element_replace_hash_reuse(self):
        """整批换版未改元素哈希复用摘要，改动元素重新待生成。"""
        document_id, version_id, task_id, content_hash = self._seed()
        manifest = self._make_package(
            self._sample_elements(), {"images/img_001.png": b"\x89PNG-fake"}
        )
        payload = self._result_payload(document_id, content_hash, manifest)
        self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        # 摘要补齐
        async def run_summary():
            async with self.factory() as session:
                await self.parse_service.process_summary_batch(session)
        asyncio.run(run_summary())
        # 同版本重新解析新任务，元素未改摘要直接复用 done
        async def new_task():
            async with self.factory() as session:
                doc = await session.get(self.Document, document_id)
                ver = await session.get(self.DocumentVersion, version_id)
                doc.status = "pending_parse"
                ver.status = "pending_parse"
                task, _created = (
                    await self.parse_service.ensure_parse_task_async(
                        session, doc, ver, "desktop",
                        datetime(2026, 12, 26, 14, 0, 0),
                    )
                )
                await session.commit()
                return task.id
        task2 = asyncio.run(new_task())
        resp = self.client.post(
            f"/internal/parse-tasks/{task2}/result",
            headers=self.key_headers, json=payload,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        async def check_doc():
            async with self.factory() as session:
                doc = await session.get(self.Document, document_id)
                return doc.summary_status, doc.summary_done_count
        self.assertEqual(asyncio.run(check_doc()), ("done", 2))

    def test_parse_status_permission_and_reprocess_scope(self):
        """parse-status 判权与 reprocess summary/parse 冲突口径。"""
        # admin_only 资料员工无权 404、管理员可见
        document_id, _ver, task_id, content_hash = self._seed(
            visibility="admin_only"
        )
        async def status_as(user_id):
            async with self.factory() as session:
                user = await session.get(self.User, user_id)
                return await self.knowledge_service.get_document_parse_status(
                    session, user, document_id
                )
        from app.core.errors import ApiError
        with self.assertRaises(ApiError) as ctx:
            asyncio.run(status_as("usr_emp"))
        self.assertEqual(ctx.exception.status_code, 404)
        status = asyncio.run(status_as("usr_admin"))
        self.assertEqual(status.status, "pending_parse")
        # 已排队时 reprocess parse 冲突 409
        async def reprocess(scope):
            async with self.factory() as session:
                admin = await session.get(self.User, "usr_admin")
                return await self.knowledge_service.reprocess_document(
                    session, admin, document_id, "desktop", None, scope
                )
        with self.assertRaises(ApiError) as ctx:
            asyncio.run(reprocess("parse"))
        self.assertEqual(ctx.exception.status_code, 409)
        # 未 ready 时只补摘要冲突
        with self.assertRaises(ApiError):
            asyncio.run(reprocess("summary"))

    def test_manifest_validation_and_traversal(self):
        """清单哈希不一致转可重试失败、路径穿越拒绝。"""
        document_id, _ver, task_id, content_hash = self._seed()
        manifest = self._make_package(self._sample_elements())
        # 篡改清单哈希
        manifest[0]["sha256"] = "f" * 64
        payload = self._result_payload(document_id, content_hash, manifest)
        resp = self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        self.assertEqual(resp.status_code, 200)
        async def check_task():
            async with self.factory() as session:
                task = await session.get(self.IngestionTask, task_id)
                return task.status, task.failure_code
        # 校验不过按未知内部错误排重试
        self.assertEqual(
            asyncio.run(check_task()), ("queued", "UNKNOWN_INTERNAL")
        )
        # 路径穿越清单直接拒绝
        from app.core.errors import ApiError
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            archive = pathlib.Path(tmp) / "pkg.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../evil.txt", b"x")
            bad_manifest = [{
                "fileName": "../evil.txt", "size": 1,
                "sha256": hashlib.sha256(b"x").hexdigest(),
            }]
            with self.assertRaises(ApiError):
                self.parse_service._extract_package(
                    archive, bad_manifest, pathlib.Path(tmp) / "out"
                )

    def test_patrol_timeout_recovery(self):
        """巡检超时先查解析服务，查到成功按回推路径找回。"""
        document_id, _ver, task_id, content_hash = self._seed()
        manifest = self._make_package(
            self._sample_elements(), {"images/img_001.png": b"\x89PNG-fake"}
        )
        # 任务置 running 且开始时间远超超时
        async def make_running():
            async with self.factory() as session:
                task = await session.get(self.IngestionTask, task_id)
                doc = await session.get(self.Document, document_id)
                task.status = "running"
                task.attempt_count = 1
                task.started_at = datetime(2026, 12, 26, 8, 0, 0)
                doc.status = "processing"
                await session.commit()
        asyncio.run(make_running())
        # 巡检查询替身返回成功结果
        async def fake_remote(tid):
            """巡检查询替身：入参任务标识，返回值成功状态字典。"""
            return {
                "taskId": tid, "status": "succeeded", "tier": "basic",
                "durationMs": 900,
                "resultPackageUrl": "http://127.0.0.1:8200/pkg.zip",
                "resultManifest": manifest,
            }
        original = self.parse_service.fetch_parse_service_task
        self.parse_service.fetch_parse_service_task = fake_remote
        try:
            async def patrol():
                async with self.factory() as session:
                    return await self.parse_service.patrol_once(session)
            stats = asyncio.run(patrol())
        finally:
            self.parse_service.fetch_parse_service_task = original
        self.assertEqual(stats["recovered"], 1)
        async def check_doc():
            async with self.factory() as session:
                doc = await session.get(self.Document, document_id)
                return doc.status
        self.assertEqual(asyncio.run(check_doc()), "ready")

    def test_no_designated_model_keeps_pending(self):
        """无公司指定模型摘要保持 pending 不冒充。"""
        document_id, _ver, task_id, content_hash = self._seed()
        manifest = self._make_package(
            self._sample_elements(), {"images/img_001.png": b"\x89PNG-fake"}
        )
        payload = self._result_payload(document_id, content_hash, manifest)
        self.client.post(
            f"/internal/parse-tasks/{task_id}/result",
            headers=self.key_headers, json=payload,
        )
        # 临时取消公司指定标记
        async def toggle(designated):
            async with self.factory() as session:
                model = await session.get(self.ModelConfig, "mdl_designated")
                model.company_designated = designated
                await session.commit()
        asyncio.run(toggle(0))
        try:
            async def run_summary():
                async with self.factory() as session:
                    return await self.parse_service.process_summary_batch(
                        session
                    )
            stats = asyncio.run(run_summary())
            self.assertGreaterEqual(stats["skippedNoModel"], 1)
            async def check_doc():
                async with self.factory() as session:
                    doc = await session.get(self.Document, document_id)
                    return doc.summary_status
            self.assertEqual(asyncio.run(check_doc()), "pending")
        finally:
            asyncio.run(toggle(1))

    def test_summary_pick_excludes_embedding_model(self):
        """摘要选模型排除向量模型，即使其为默认且公司指定。"""
        # 种子时间，向量模型创建时间更早排在前面
        now = datetime(2026, 12, 26, 11, 0, 0)

        async def seed_and_pick():
            """插入向量模型后选摘要模型，返回值模型标识。"""
            async with self.factory() as session:
                session.add(self.ModelConfig(
                    id="mdl_embedding", name="向量模型",
                    provider="openai", model_name="embed-model",
                    base_url="http://127.0.0.1:8310/v1", scope="company",
                    is_default=1, enabled=1, company_designated=1,
                    params={"modelType": "embedding"},
                    created_at=now, updated_at=now,
                ))
                await session.commit()
            async with self.factory() as session:
                picked = await (
                    self.parse_service.pick_company_designated_model(session)
                )
                return picked.id if picked else None

        async def cleanup():
            """删除向量模型种子，不影响其他用例。"""
            async with self.factory() as session:
                row = await session.get(self.ModelConfig, "mdl_embedding")
                if row is not None:
                    await session.delete(row)
                    await session.commit()

        try:
            # 应跳过向量模型选对话模型
            self.assertEqual(asyncio.run(seed_and_pick()), "mdl_designated")
        finally:
            asyncio.run(cleanup())


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

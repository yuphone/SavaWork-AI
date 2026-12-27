"""企业资料库回收站测试，SQLite 临时库加临时文件存储目录。

依赖 FastAPI、SQLAlchemy、aiosqlite 等服务端依赖；本地未装
依赖时自动跳过，服务器 uv 环境可直接运行：
python -m unittest tests.test_recycle_bin -v
覆盖回收站列表字段与剩余天数、恢复（可见名单一并恢复、
删除前已移出名单不复活、任务不复活）、手动物理删除释放
磁盘文件并删净各表行、未删除资料物理删除 409、不存在
404、到期自动清理与未过期不删。口径见
docs/serve/recycle-bin-plan.md。
不连真实 Redis、MinerU 与模型：直接调知识库业务层函数，
文件落临时存储目录。
"""

# asyncio：异步业务函数驱动
import asyncio
# hashlib：种子文件哈希
import hashlib
# tempfile：临时存储目录与 SQLite 文件
import tempfile
# unittest：标准库测试框架
import unittest
# uuid：种子标识唯一后缀
import uuid
# datetime：种子删除时间与到期构造，UTC 口径与业务层一致
from datetime import datetime, timedelta, timezone
# pathlib.Path：断言磁盘文件存在与否
from pathlib import Path

try:
    # SQLAlchemy 异步引擎与会话工厂
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    # SQLAlchemy 查询构造，断言查库用
    from sqlalchemy import func, select
except ImportError:
    # 依赖未装时整文件跳过
    create_async_engine = None


@unittest.skipIf(
    create_async_engine is None, "服务端依赖未安装，跳过回收站测试"
)
class RecycleBinTest(unittest.TestCase):
    """企业资料库回收站集成测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """建临时库、种子用户并指向临时文件存储。

        入参：无。返回值：无。
        """
        # 延迟导入，依赖缺失时不触发
        from app.core import storage as storage_module
        from app.core.database import Base
        from app.core.errors import ApiError
        from app.modules.auth.models import AuditLog, FileRecord, User
        from app.modules.knowledge import service as knowledge_service
        from app.modules.knowledge.models import (
            Document, DocumentCategory, DocumentElement, DocumentVersion,
            DocumentVisibilityRole, DocumentVisibilityUser, IngestionTask,
        )

        # 保存模块与模型引用供用例使用
        cls.knowledge_service = knowledge_service
        cls.storage = storage_module
        cls.ApiError = ApiError
        cls.User = User
        cls.FileRecord = FileRecord
        cls.AuditLog = AuditLog
        cls.Document = Document
        cls.DocumentCategory = DocumentCategory
        cls.DocumentVersion = DocumentVersion
        cls.DocumentElement = DocumentElement
        cls.DocumentVisibilityRole = DocumentVisibilityRole
        cls.DocumentVisibilityUser = DocumentVisibilityUser
        cls.IngestionTask = IngestionTask
        # 临时目录：文件存储与 SQLite
        cls.temp_dir = tempfile.TemporaryDirectory()
        storage_module.settings.file_storage_local_dir = cls.temp_dir.name
        # 回收站保留天数固定 30，断言到期与剩余天数口径稳定
        knowledge_service.settings.document_recycle_retention_days = 30
        # SQLite 临时引擎
        cls.engine = create_async_engine(
            f"sqlite+aiosqlite:///{cls.temp_dir.name}/recycle-test.db"
        )
        # 会话工厂
        cls.factory = async_sessionmaker(cls.engine, expire_on_commit=False)
        # 建表清单：本测试涉及的表
        tables = [
            User.__table__, FileRecord.__table__, AuditLog.__table__,
            Document.__table__, DocumentCategory.__table__,
            DocumentVersion.__table__, DocumentVisibilityRole.__table__,
            DocumentVisibilityUser.__table__, IngestionTask.__table__,
            DocumentElement.__table__,
        ]

        async def init_db():
            """建表并种子管理员与员工。"""
            async with cls.engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, tables=tables
                    )
                )
            # 种子时间
            now = datetime(2026, 12, 27, 12, 0, 0)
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
                ])
                await session.commit()

        # 执行建库种子
        asyncio.run(init_db())

    @classmethod
    def tearDownClass(cls) -> None:
        """清理临时目录。入参无，返回值无。"""
        cls.temp_dir.cleanup()

    def _seed(self, deleted_days_ago=None, status="ready"):
        """种子一份资料：两版原文件、元素原件、解析产物与名单。

        入参：deleted_days_ago 删除距今天数，None 表示未删除；
        status 资料处理状态。
        返回值：字典，含 document_id、storage_keys（全部磁盘
        文件存储键）、size（当前版本字节）、total_size（全部
        文件字节合计）。
        说明：可见人员名单两行，员工行随删除一并逻辑删除、
        管理员行删除前 10 天已移出，恢复断言两者区别；
        入库任务为删除时取消状态，恢复断言不复活。
        """
        # 唯一后缀防用例间串数据
        suffix = uuid.uuid4().hex[:12]
        # 标识组
        document_id = f"doc_{suffix}"
        category_id = f"cat_{suffix}"
        version1_id = f"ver_{suffix}1"
        version2_id = f"ver_{suffix}2"
        # 当前时间，naive UTC 与业务层一致
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # 删除时间，未删除为 None
        deleted_at = (
            now - timedelta(days=deleted_days_ago)
            if deleted_days_ago is not None
            else None
        )
        # 文件内容组：第一版、第二版（当前）、图片原件、解析产物
        contents = {
            f"documents/fil_{suffix}1.pdf": b"version-one-" + suffix.encode(),
            f"documents/fil_{suffix}2.pdf": b"version-two-current-" + suffix.encode(),
            f"documents/{document_id}/2/parse/images/img_001.png": (
                b"\x89PNG-fake-" + suffix.encode()
            ),
            # 解析产物 markdown 不被元素引用，物理删靠存储键前缀收集
            f"documents/{document_id}/2/parse/markdown.md": (
                "# 制度\n正文".encode() + suffix.encode()
            ),
        }
        # 文件逐个落临时存储
        for storage_key, content in contents.items():
            self.storage.save_bytes(storage_key, content)
        # 存储键列表，顺序与文件记录组装对应
        keys = list(contents)
        # 文件记录 ID 组
        file_ids = [f"fil_{suffix}{index}" for index in range(1, 5)]

        async def seed():
            """写种子行并提交。"""
            async with self.factory() as session:
                # 文件记录：前两版原文件 category=document，
                # 图片原件与解析产物 category=element
                for index, (storage_key, content) in enumerate(
                    contents.items()
                ):
                    session.add(FileRecordRow(
                        self, file_ids[index], storage_key, content,
                        "document" if index < 2 else "element", now,
                    ))
                session.add_all([
                    self.DocumentCategory(
                        id=category_id, name=f"制度{suffix}",
                        created_at=now, updated_at=now,
                    ),
                    self.Document(
                        id=document_id, title="报销制度.pdf",
                        category_id=category_id,
                        visibility="users", status=status,
                        uploader_user_id="usr_admin",
                        current_version_id=version2_id,
                        summary_status="done",
                        summary_done_count=1, summary_total_count=1,
                        created_at=now, updated_at=now,
                        deleted_at=deleted_at,
                    ),
                    self.DocumentVersion(
                        id=version1_id, document_id=document_id,
                        file_id=file_ids[0], version_no=1, status="ready",
                        summary_status="done",
                        created_at=now, updated_at=now,
                    ),
                    self.DocumentVersion(
                        id=version2_id, document_id=document_id,
                        file_id=file_ids[1], version_no=2, status=status,
                        summary_status="done",
                        created_at=now, updated_at=now,
                    ),
                    # 图片元素引用原件文件
                    self.DocumentElement(
                        id=f"elm_{suffix}1", document_id=document_id,
                        document_version_id=version2_id,
                        element_type="image", page_no=1, sort_order=0,
                        summary="整机示意摘要", summary_status="done",
                        file_id=file_ids[2],
                        file_ref="images/img_001.png",
                        created_at=now, updated_at=now,
                    ),
                    # 正文元素无原件
                    self.DocumentElement(
                        id=f"elm_{suffix}2", document_id=document_id,
                        document_version_id=version2_id,
                        element_type="text", page_no=1, sort_order=1,
                        content="报销需提交发票。",
                        summary_status="done",
                        created_at=now, updated_at=now,
                    ),
                    # 员工可见名单：删除时一并逻辑删除，恢复应复活
                    self.DocumentVisibilityUser(
                        id=f"dvu_{suffix}1", document_id=document_id,
                        user_id="usr_emp",
                        created_at=now, updated_at=now,
                        deleted_at=deleted_at,
                    ),
                    # 管理员可见名单：删除前 10 天已移出，恢复不复活；
                    # 未删除种子时同样是历史移出行
                    self.DocumentVisibilityUser(
                        id=f"dvu_{suffix}2", document_id=document_id,
                        user_id="usr_admin",
                        created_at=now, updated_at=now,
                        deleted_at=(
                            (deleted_at or now) - timedelta(days=10)
                        ),
                    ),
                    # 入库任务：删除时取消并逻辑删除，恢复不复活
                    self.IngestionTask(
                        id=f"ing_{suffix}", document_id=document_id,
                        document_version_id=version2_id,
                        task_type="parse",
                        status="cancelled" if deleted_at else "succeeded",
                        protocol_version=1,
                        created_at=now, updated_at=now,
                        deleted_at=deleted_at,
                    ),
                ])
                await session.commit()

        # 执行种子
        asyncio.run(seed())
        # 返回断言所需信息
        return {
            "document_id": document_id,
            "storage_keys": keys,
            "size": len(contents[keys[1]]),
            "total_size": sum(len(c) for c in contents.values()),
        }

    async def _admin(self, session):
        """取种子管理员对象。入参会话，返回值 User。"""
        return await session.get(self.User, "usr_admin")

    def test_list_and_restore(self):
        """回收站列表字段、恢复名单与任务不复活、重复恢复 409。"""
        # 种子删除于 1 天前的资料
        seeded = self._seed(deleted_days_ago=1)
        document_id = seeded["document_id"]

        async def run():
            """查列表、恢复并查库断言。"""
            async with self.factory() as session:
                # 回收站列表应含本资料
                page = await self.knowledge_service.list_recycle_bin(
                    session, 1, 100
                )
                # 本资料条目
                item = next(
                    i for i in page.items if i.id == document_id
                )
                # 字段口径：当前版大小、全部合计、版本、剩余天数
                self.assertEqual(item.name, "报销制度.pdf")
                self.assertEqual(item.size, seeded["size"])
                self.assertEqual(item.totalSize, seeded["total_size"])
                self.assertEqual(item.status, "ready")
                self.assertEqual(item.version, 2)
                self.assertEqual(item.uploadedBy.name, "管理员")
                self.assertTrue(item.category)
                self.assertEqual(item.remainingDays, 29)
                self.assertTrue(item.deletedAt)
                self.assertTrue(item.expiresAt)
                # 恢复资料
                admin = await self._admin(session)
                restored = await self.knowledge_service.restore_document(
                    session, admin, document_id, "desktop", "127.0.0.1"
                )
                # 恢复出参可见名单含员工、不含删除前移出的管理员行
                self.assertEqual(restored.id, document_id)
                self.assertEqual(
                    restored.visibility.userIds, ["usr_emp"]
                )
                # 查库：资料未删除、任务仍取消未复活、审计已写
                doc = await session.get(self.Document, document_id)
                self.assertIsNone(doc.deleted_at)
                task_result = await session.execute(
                    select(self.IngestionTask).where(
                        self.IngestionTask.document_id == document_id
                    )
                )
                task = task_result.scalars().first()
                self.assertEqual(task.status, "cancelled")
                self.assertIsNotNone(task.deleted_at)
                audit_result = await session.execute(
                    select(func.count()).select_from(self.AuditLog).where(
                        self.AuditLog.action
                        == "knowledge.document_restore",
                        self.AuditLog.target_id == document_id,
                    )
                )
                self.assertEqual(audit_result.scalar(), 1)
                # 重复恢复未删除资料 409
                with self.assertRaises(self.ApiError) as caught:
                    await self.knowledge_service.restore_document(
                        session, admin, document_id, "desktop", None
                    )
                self.assertEqual(caught.exception.status_code, 409)

        asyncio.run(run())

    def test_manual_purge_releases_files_and_rows(self):
        """手动物理删：磁盘文件释放、各表行删净、审计保留。"""
        # 种子删除于 2 天前的资料
        seeded = self._seed(deleted_days_ago=2)
        document_id = seeded["document_id"]
        # 物理删前磁盘文件都在
        for storage_key in seeded["storage_keys"]:
            self.assertTrue(
                (Path(self.temp_dir.name) / storage_key).exists()
            )

        async def run():
            """手动物理删并查库断言。"""
            async with self.factory() as session:
                admin = await self._admin(session)
                await self.knowledge_service.purge_document(
                    session, admin, document_id, "desktop", "127.0.0.1"
                )
                # 各表对应行删净
                for model, column in [
                    (self.Document, self.Document.id),
                    (self.DocumentVersion,
                     self.DocumentVersion.document_id),
                    (self.DocumentElement,
                     self.DocumentElement.document_id),
                    (self.DocumentVisibilityUser,
                     self.DocumentVisibilityUser.document_id),
                    (self.IngestionTask,
                     self.IngestionTask.document_id),
                ]:
                    count_result = await session.execute(
                        select(func.count()).select_from(model).where(
                            column == document_id
                        )
                    )
                    self.assertEqual(count_result.scalar(), 0, model)
                # 文件记录删净：按存储键查无
                file_result = await session.execute(
                    select(func.count()).select_from(
                        self.FileRecord
                    ).where(
                        self.FileRecord.storage_key.in_(
                            seeded["storage_keys"]
                        )
                    )
                )
                self.assertEqual(file_result.scalar(), 0)
                # 审计保留且 mode=manual、释放字节等于 totalSize
                audit_result = await session.execute(
                    select(self.AuditLog).where(
                        self.AuditLog.action == "knowledge.document_purge",
                        self.AuditLog.target_id == document_id,
                    )
                )
                audit = audit_result.scalars().first()
                self.assertIsNotNone(audit)
                self.assertEqual(audit.detail["mode"], "manual")
                self.assertEqual(
                    audit.detail["releasedBytes"], seeded["total_size"]
                )

        asyncio.run(run())
        # 物理删后磁盘文件全部释放，含不被元素引用的解析产物
        for storage_key in seeded["storage_keys"]:
            self.assertFalse(
                (Path(self.temp_dir.name) / storage_key).exists(),
                storage_key,
            )

    def test_purge_not_deleted_conflict_and_missing_404(self):
        """未删除资料 purge 409 且文件完好，不存在 404。"""
        # 种子未删除资料
        seeded = self._seed(deleted_days_ago=None)
        document_id = seeded["document_id"]

        async def run():
            """未删除 purge 与不存在 purge 断言。"""
            async with self.factory() as session:
                admin = await self._admin(session)
                # 未删除资料不能直接物理删
                with self.assertRaises(self.ApiError) as caught:
                    await self.knowledge_service.purge_document(
                        session, admin, document_id, "desktop", None
                    )
                self.assertEqual(caught.exception.status_code, 409)
                # 资料行仍在
                doc = await session.get(self.Document, document_id)
                self.assertIsNotNone(doc)
                self.assertIsNone(doc.deleted_at)
                # 不存在资料 404
                with self.assertRaises(self.ApiError) as caught:
                    await self.knowledge_service.purge_document(
                        session, admin, "doc_not_exist", "desktop", None
                    )
                self.assertEqual(caught.exception.status_code, 404)

        asyncio.run(run())
        # 409 后磁盘文件完好，未被误删
        for storage_key in seeded["storage_keys"]:
            self.assertTrue(
                (Path(self.temp_dir.name) / storage_key).exists()
            )

    def test_cleanup_expired_only(self):
        """到期自动删、未过期不删，统计与审计 mode=auto。"""
        # 种子过期资料（删除 31 天前）与未过期资料（29 天前）
        expired = self._seed(deleted_days_ago=31)
        fresh = self._seed(deleted_days_ago=29)

        async def run():
            """跑一轮自动清理并查库断言。"""
            async with self.factory() as session:
                stats = await (
                    self.knowledge_service.cleanup_expired_recycle_bin(
                        session
                    )
                )
                # 本轮至少清掉过期份，未过期份不在清理范围
                self.assertGreaterEqual(stats["purged"], 1)
                self.assertEqual(stats["failed"], 0)
                # 过期资料行已物理删除
                gone = await session.get(
                    self.Document, expired["document_id"]
                )
                self.assertIsNone(gone)
                # 未过期资料仍在回收站
                kept = await session.get(
                    self.Document, fresh["document_id"]
                )
                self.assertIsNotNone(kept)
                self.assertIsNotNone(kept.deleted_at)
                # 自动清理审计 mode=auto、无操作人
                audit_result = await session.execute(
                    select(self.AuditLog).where(
                        self.AuditLog.action == "knowledge.document_purge",
                        self.AuditLog.target_id
                        == expired["document_id"],
                    )
                )
                audit = audit_result.scalars().first()
                self.assertIsNotNone(audit)
                self.assertEqual(audit.detail["mode"], "auto")
                self.assertIsNone(audit.actor_user_id)

        asyncio.run(run())
        # 过期资料磁盘文件释放，未过期资料文件完好
        for storage_key in expired["storage_keys"]:
            self.assertFalse(
                (Path(self.temp_dir.name) / storage_key).exists()
            )
        for storage_key in fresh["storage_keys"]:
            self.assertTrue(
                (Path(self.temp_dir.name) / storage_key).exists()
            )


def FileRecordRow(test_case, file_id, storage_key, content, category, now):
    """组装种子文件记录行。

    入参：test_case 测试实例（取 FileRecord 模型）、file_id
    文件标识、storage_key 存储键、content 内容字节、
    category 类别、now 种子时间。
    返回值：FileRecord 对象，未加入会话。
    """
    # 文件记录字段与上传/解析落库口径一致
    return test_case.FileRecord(
        id=file_id, storage_type="local", storage_key=storage_key,
        original_name=storage_key.rsplit("/", 1)[-1],
        mime_type="application/octet-stream",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        category=category, owner_user_id="usr_admin",
        quarantined=0, created_at=now, updated_at=now,
    )


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

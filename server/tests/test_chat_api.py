"""聊天域接口测试，SQLite 内存库加假模型流。

依赖 FastAPI、SQLAlchemy、aiosqlite 等服务端依赖；本地未装
依赖时自动跳过，服务器 uv 环境可直接运行：
python -m unittest discover -s tests -v
覆盖会话隔离、发送幂等、未开通路线不调用模型、附件上传绑定、
评分低分复盘、上下文摘要状态与 SSE 终态补发。
"""

# asyncio：建表与种子数据
import asyncio
# tempfile：附件本地存储临时目录
import tempfile
# unittest：标准库测试框架
import unittest
# datetime：种子时间
from datetime import datetime

try:
    # FastAPI 测试应用与请求对象
    from fastapi import FastAPI, Request
    # FastAPI JSON 响应，统一错误测试替身
    from fastapi.responses import JSONResponse
    # FastAPI 测试客户端
    from fastapi.testclient import TestClient
    # SQLAlchemy 异步引擎与会话工厂
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    # SQLAlchemy 连接池，内存库单连接共享
    from sqlalchemy.pool import StaticPool
except ImportError:
    # 依赖未装时整文件跳过
    FastAPI = None


@unittest.skipIf(FastAPI is None, "服务端依赖未安装，跳过接口测试")
class ChatApiTest(unittest.TestCase):
    """聊天第一版接口集成测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        """建内存库、种子用户模型并挂聊天路由。

        入参：无。返回值：无。假模型流与内存事件替代外部服务，
        不连服务器、不调用真实模型、不写真实 Redis。
        """
        # 延迟导入，依赖缺失时不触发
        from app.core.database import Base, get_db_session
        from app.core.errors import ApiError
        from app.modules.auth.models import (
            AuditLog, EnterpriseSettings, FileRecord, User,
        )
        from app.modules.auth.router import get_current_user
        from app.modules.chat import service as chat_service
        from app.modules.chat.generation import StreamChunk
        from app.modules.chat.models import (
            ChatAttachment, Conversation, ConversationContextSummary,
            LowScoreReview, Message, MessageSource, UsageRecord,
        )
        from app.modules.chat.router import router as chat_router
        from app.modules.models.models import (
            ModelConfig, PersonalMemory, UserSettings,
        )
        # 保存模块引用供用例使用
        cls.chat_service = chat_service
        # 内存事件表：消息标识到事件列表
        cls.events: dict[str, list[dict]] = {}
        # 假模型调用计数
        cls.model_calls = 0

        async def fake_publish(message_id, event):
            """内存保存事件，入参消息标识与事件，出参无。"""
            cls.events.setdefault(message_id, []).append(event)

        async def fake_read(message_id, after_event_id):
            """内存读取事件，入参消息标识与序号，出参事件列表。"""
            return [
                item for item in cls.events.get(message_id, [])
                if item["eventId"] > after_event_id
            ]

        async def fake_noop(*_args, **_kwargs):
            """停止信号替身，入参任意，出参无。"""
            return None

        async def fake_not_stopped(_message_id):
            """停止检查替身，入参消息标识，出参 False。"""
            return False

        async def fake_validate_url(model):
            """地址复检替身，入参模型行，出参原地址。"""
            return model.base_url

        async def fake_stream(*_args, **_kwargs):
            """假模型流，产出两段正文与用量。"""
            cls.model_calls += 1
            yield StreamChunk(text="你好，")
            yield StreamChunk(
                text="这是回答。",
                usage={"prompt_tokens": 10, "completion_tokens": 5},
            )
            yield StreamChunk(done=True)

        # 替换外部依赖为内存替身
        chat_service.publish_event = fake_publish
        chat_service.read_events = fake_read
        chat_service.request_stop = fake_noop
        chat_service.clear_stop = fake_noop
        chat_service.is_stop_requested = fake_not_stopped
        chat_service.validate_saved_model_base_url = fake_validate_url
        chat_service.stream_model = fake_stream
        # 附件存储指向临时目录
        cls.temp_dir = tempfile.TemporaryDirectory()
        from app.core import storage as storage_module
        storage_module.settings.file_storage_local_dir = cls.temp_dir.name

        # SQLite 内存引擎
        cls.engine = create_async_engine(
            f"sqlite+aiosqlite:///{cls.temp_dir.name}/chat-test.db",
            connect_args={"check_same_thread": False},
        )
        cls.session_factory = async_sessionmaker(
            bind=cls.engine, expire_on_commit=False
        )
        # 生成任务独立会话指向同一内存库
        chat_service.async_session_factory = cls.session_factory
        # 待建表模型清单
        tables = [
            User.__table__, EnterpriseSettings.__table__,
            FileRecord.__table__, AuditLog.__table__,
            ModelConfig.__table__, PersonalMemory.__table__,
            UserSettings.__table__, Conversation.__table__,
            Message.__table__, MessageSource.__table__,
            ChatAttachment.__table__,
            ConversationContextSummary.__table__,
            UsageRecord.__table__, LowScoreReview.__table__,
        ]

        async def setup_database():
            """建表并写种子用户与企业模型，出参无。"""
            async with cls.engine.begin() as connection:
                await connection.run_sync(
                    lambda sync_connection: Base.metadata.create_all(
                        sync_connection, tables=tables
                    )
                )
            # 种子时间
            now = datetime(2026, 12, 26, 3, 0, 0)
            async with cls.session_factory() as session:
                # 本人用户
                session.add(User(
                    id="usr_owner", email="owner@example.com",
                    password_hash="x", display_name="本人",
                    role="employee", status="active",
                    must_change_password=0, created_at=now, updated_at=now,
                    created_platform="desktop", updated_platform="desktop",
                ))
                # 他人用户
                session.add(User(
                    id="usr_other", email="other@example.com",
                    password_hash="x", display_name="他人",
                    role="employee", status="active",
                    must_change_password=0, created_at=now, updated_at=now,
                    created_platform="desktop", updated_platform="desktop",
                ))
                # 企业模型，公司指定由企业自主标记
                session.add(ModelConfig(
                    id="mdl_test", name="测试模型", provider="openai",
                    model_name="test-model",
                    base_url="https://example.com/v1",
                    api_key_encrypted=None, scope="company",
                    owner_user_id=None, is_default=1, enabled=1,
                    company_designated=1,
                    params={"supportsDeepThinking": False,
                            "contextWindowTokens": 64000},
                    created_at=now, updated_at=now,
                    created_platform="desktop", updated_platform="desktop",
                ))
                await session.commit()

        # 执行建库种子
        asyncio.run(setup_database())

        # 测试应用只挂聊天路由
        app = FastAPI()

        @app.exception_handler(ApiError)
        async def api_error_handler(_request, error):
            """统一错误替身，入参请求与异常，出参 JSON。"""
            return JSONResponse(
                status_code=error.status_code,
                content={
                    "code": error.code, "message": error.message,
                    "requestId": "test", "details": error.details,
                },
            )

        async def override_session():
            """数据库会话替身，产出内存库会话。"""
            async with cls.session_factory() as session:
                yield session

        async def override_user(request: Request):
            """当前用户替身，按测试头切换本人与他人。"""
            # 测试用户标识头
            user_id = request.headers.get("X-Test-User", "usr_owner")
            async with cls.session_factory() as session:
                user = await session.get(User, user_id)
                return user, None

        # 依赖覆盖与路由挂载
        app.dependency_overrides[get_db_session] = override_session
        app.dependency_overrides[get_current_user] = override_user
        app.include_router(chat_router, prefix="/api/v1")
        # 测试客户端与默认头
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.headers = {"X-Client-Platform": "desktop"}

    @classmethod
    def tearDownClass(cls) -> None:
        """清理临时目录，入参无，出参无。"""
        cls.client.__exit__(None, None, None)
        cls.temp_dir.cleanup()

    def _create_conversation(self) -> str:
        """新建会话并返回标识，出参会话 ID。"""
        response = self.client.post(
            "/api/v1/conversations",
            json={"kind": "chat"}, headers=self.headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        # 会话 ID 必须适配 MySQL varchar(36)，conv 前缀不能拼满 32 位随机串
        self.assertLessEqual(len(response.json()["id"]), 36)
        return response.json()["id"]

    def _wait_completed(self, conversation_id: str) -> list[dict]:
        """轮询消息直至回答终态，出参消息列表。"""
        # 最多轮询 50 次
        for _ in range(50):
            response = self.client.get(
                f"/api/v1/conversations/{conversation_id}/messages",
                headers=self.headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
            items = response.json()["items"]
            # 回答终态返回
            if items and items[-1].get("status") in (
                "completed", "stopped", "failed"
            ):
                return items
        self.fail("回答未进入终态")

    def test_conversation_isolation_and_summary_none(self) -> None:
        """会话本人隔离，他人详情与摘要统一 404。"""
        conversation_id = self._create_conversation()
        # 本人摘要状态 none
        summary = self.client.get(
            f"/api/v1/conversations/{conversation_id}/context-summary",
            headers=self.headers,
        )
        self.assertEqual(summary.status_code, 200, summary.text)
        self.assertEqual(summary.json()["status"], "none")
        # 他人访问统一 404
        other_headers = {**self.headers, "X-Test-User": "usr_other"}
        denied = self.client.get(
            f"/api/v1/conversations/{conversation_id}",
            headers=other_headers,
        )
        self.assertEqual(denied.status_code, 404)

    def test_send_idempotent_stream_and_rating(self) -> None:
        """发送流式完成、幂等不重复调用、0 分低分复盘。"""
        conversation_id = self._create_conversation()
        # 发送前模型调用计数
        calls_before = type(self).model_calls
        payload = {
            "content": "帮我润色这段话", "modelId": "mdl_test",
            "clientRequestId": "req-send-0001",
        }
        sent = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json=payload, headers=self.headers,
        )
        self.assertEqual(sent.status_code, 202, sent.text)
        assistant_id = sent.json()["assistantMessageId"]
        # 等待终态并核对正文
        items = self._wait_completed(conversation_id)
        self.assertEqual(items[-1]["content"], "你好，这是回答。")
        # SSE 终态补发
        stream = self.client.get(
            f"/api/v1/messages/{assistant_id}/stream",
            headers=self.headers,
        )
        self.assertEqual(stream.status_code, 200, stream.text)
        self.assertIn("completed", stream.text)
        # 幂等重发返回同一回答且不重复调用模型
        again = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json=payload, headers=self.headers,
        )
        self.assertEqual(again.json()["assistantMessageId"], assistant_id)
        self.assertEqual(type(self).model_calls, calls_before + 1)
        # 真实 0 分可评并返回 0
        rated = self.client.put(
            f"/api/v1/messages/{assistant_id}/rating",
            json={"score": 0, "feedback": "不对"},
            headers=self.headers,
        )
        self.assertEqual(rated.status_code, 200, rated.text)
        self.assertEqual(rated.json()["rating"], 0)

    def test_ambiguous_enterprise_no_model_call(self) -> None:
        """模糊企业问题等待确认且不调用模型。"""
        conversation_id = self._create_conversation()
        calls_before = type(self).model_calls
        sent = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={
                "content": "报销流程是什么", "modelId": "mdl_test",
                "clientRequestId": "req-amb-00001",
            },
            headers=self.headers,
        )
        self.assertEqual(sent.status_code, 202, sent.text)
        assistant = sent.json()["assistantMessage"]
        self.assertEqual(assistant["route"]["primary"], "knowledge")
        self.assertIn("confirmation", assistant)
        self.assertNotIn("modelId", assistant)
        self.assertEqual(type(self).model_calls, calls_before)

    def test_attachment_upload_and_send(self) -> None:
        """附件先上传后绑定，文本可分析。"""
        uploaded = self.client.post(
            "/api/v1/chat/attachments",
            files={"file": ("note.md", "# 标题\n内容".encode(), "text/markdown")},
            headers=self.headers,
        )
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        attachment = uploaded.json()
        self.assertEqual(attachment["category"], "text")
        self.assertTrue(attachment["extractedTextAvailable"])
        conversation_id = self._create_conversation()
        sent = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={
                "content": "分析这份文件", "modelId": "mdl_test",
                "clientRequestId": "req-att-00001",
                "attachmentIds": [attachment["id"]],
            },
            headers=self.headers,
        )
        self.assertEqual(sent.status_code, 202, sent.text)
        items = self._wait_completed(conversation_id)
        self.assertEqual(items[0]["attachments"][0]["id"], attachment["id"])

    def test_regenerate_edit_and_delete(self) -> None:
        """重新生成与修改问题只显示新分支，删除后不可见。"""
        conversation_id = self._create_conversation()
        sent = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={
                "content": "帮我写提纲", "modelId": "mdl_test",
                "clientRequestId": "req-branch-001",
            },
            headers=self.headers,
        )
        self.assertEqual(sent.status_code, 202, sent.text)
        items = self._wait_completed(conversation_id)
        user_id = items[0]["id"]
        assistant_id = items[1]["id"]
        regenerated = self.client.post(
            f"/api/v1/messages/{assistant_id}/regenerate",
            json={"clientRequestId": "req-regen-001"},
            headers=self.headers,
        )
        self.assertEqual(regenerated.status_code, 202, regenerated.text)
        items = self._wait_completed(conversation_id)
        self.assertEqual(len(items), 2)
        self.assertNotEqual(items[1]["id"], assistant_id)
        edited = self.client.post(
            f"/api/v1/messages/{user_id}/edit",
            json={
                "content": "帮我写新提纲", "modelId": "mdl_test",
                "clientRequestId": "req-edit-0001",
            },
            headers=self.headers,
        )
        self.assertEqual(edited.status_code, 202, edited.text)
        items = self._wait_completed(conversation_id)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["content"], "帮我写新提纲")
        deleted = self.client.delete(
            f"/api/v1/conversations/{conversation_id}",
            headers=self.headers,
        )
        self.assertEqual(deleted.status_code, 204, deleted.text)
        gone = self.client.get(
            f"/api/v1/conversations/{conversation_id}",
            headers=self.headers,
        )
        self.assertEqual(gone.status_code, 404)


if __name__ == "__main__":
    # 直接运行全部测试
    unittest.main()

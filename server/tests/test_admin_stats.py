"""管理统计域接口测试，SQLite 内存库加种子数据。

覆盖用量总览口径（上海自然日、当前分支、全部调用类型
token、低分阈值）、按员工统计排序分页、CSV 与 XLSX
导出及导出审计、低分待复盘与已复盘列表、标记处理、
审计筛选与详情脱敏、员工 403、日期范围校验。
依赖 FastAPI、SQLAlchemy、aiosqlite 等服务端依赖；
本地未装依赖时自动跳过，服务器 uv 环境可直接运行：
python -m unittest tests.test_admin_stats -v
"""

# asyncio：建表与种子数据
import asyncio
# io：解析导出文件字节
import io
# tempfile：内存库文件临时目录
import tempfile
# unittest：标准库测试框架
import unittest
# zipfile：校验 XLSX 压缩包部件
import zipfile
# date/datetime：种子时间与日期范围纯逻辑测试
from datetime import date, datetime

try:
    # FastAPI 测试应用、依赖与请求对象
    from fastapi import Depends, FastAPI, Request
    # FastAPI JSON 响应，统一错误处理替身
    from fastapi.responses import JSONResponse
    # FastAPI 测试客户端
    from fastapi.testclient import TestClient
    # SQLAlchemy 异步引擎与会话工厂
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
except ImportError:
    # 依赖未装时整文件跳过
    FastAPI = None


@unittest.skipIf(FastAPI is None, "服务端依赖未安装，跳过接口测试")
class AdminStatsApiTest(unittest.TestCase):
    """管理统计六接口集成测试，种子数据固定日期可复现。"""

    # 统计范围查询串，上海自然日 12 月 1 日到 2 日
    RANGE = "from=2026-12-01&to=2026-12-02"

    @classmethod
    def setUpClass(cls) -> None:
        """建内存库、种子数据并挂管理统计路由。

        入参：无。返回值：无。当前用户用可变持有者切换
        管理员与员工，验证 CurrentAdmin 真实判权 403。
        """
        # 延迟导入，依赖缺失时不触发
        from app.core.database import Base, get_db_session
        from app.core.errors import ApiError, build_error_body
        from app.modules.admin.router import router as admin_router
        from app.modules.auth.models import (
            AuditLog,
            EnterpriseSettings,
            User,
        )
        from app.modules.auth.router import get_current_user
        from app.modules.chat.models import (
            Conversation,
            LowScoreReview,
            Message,
            UsageRecord,
        )
        from app.modules.models.models import ModelConfig
        from sqlalchemy import select

        # 临时目录放 SQLite 文件库
        cls.temp_dir = tempfile.TemporaryDirectory()
        # SQLite 异步引擎
        cls.engine = create_async_engine(
            f"sqlite+aiosqlite:///{cls.temp_dir.name}/admin-test.db",
            connect_args={"check_same_thread": False},
        )
        # 会话工厂，种子与接口共用
        cls.session_factory = async_sessionmaker(
            bind=cls.engine, expire_on_commit=False
        )
        # 当前用户持有者，默认管理员，用例可切换员工
        cls.current_user_id = {"id": "usr_admin"}

        async def seed() -> None:
            """建表并写入种子数据，出参无。"""
            # 只建本域用到的表
            tables = [
                User.__table__,
                EnterpriseSettings.__table__,
                AuditLog.__table__,
                Conversation.__table__,
                Message.__table__,
                UsageRecord.__table__,
                LowScoreReview.__table__,
                ModelConfig.__table__,
            ]
            async with cls.engine.begin() as connection:
                await connection.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, tables=tables
                    )
                )
            # 种子时间均为 UTC naive，上海时间加 8 小时
            async with cls.session_factory() as session:
                # 用户：管理员、公式名员工、无显示名员工、零活动员工
                session.add_all(
                    [
                        User(
                            id="usr_admin",
                            email="admin@example.com",
                            password_hash="x",
                            display_name="管理员",
                            role="admin",
                            status="active",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="desktop",
                        ),
                        User(
                            id="usr_alice",
                            email="alice@example.com",
                            password_hash="x",
                            display_name="=2+5",
                            role="employee",
                            status="active",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="desktop",
                        ),
                        User(
                            id="usr_bob",
                            email="bob@example.com",
                            password_hash="x",
                            display_name=None,
                            role="employee",
                            status="active",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="mobile",
                        ),
                        User(
                            id="usr_carol",
                            email="carol@example.com",
                            password_hash="x",
                            display_name="卡罗",
                            role="employee",
                            status="active",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="web",
                        ),
                        # 企业设置：低分阈值 6，严格低于算低分
                        EnterpriseSettings(
                            id="est_1",
                            low_score_threshold=6,
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="desktop",
                        ),
                        # 模型：一个在用、一个已删除名称仍留存
                        ModelConfig(
                            id="mdl_1",
                            name="企业模型",
                            model_name="qwen-test",
                            scope="company",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="desktop",
                        ),
                        ModelConfig(
                            id="mdl_deleted",
                            name="已删模型",
                            model_name="old-test",
                            scope="company",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            deleted_at=datetime(2026, 11, 20),
                            created_platform="desktop",
                        ),
                    ]
                )
                # 会话：范围内两个、范围外一个、已删除一个
                session.add_all(
                    [
                        Conversation(
                            id="conv_1",
                            owner_user_id="usr_alice",
                            kind="chat",
                            title="报销问题",
                            created_at=datetime(2026, 11, 30, 17, 0),
                            updated_at=datetime(2026, 11, 30, 17, 0),
                            created_platform="desktop",
                        ),
                        Conversation(
                            id="conv_2",
                            owner_user_id="usr_bob",
                            kind="chat",
                            title="设备问题",
                            created_at=datetime(2026, 12, 1, 20, 0),
                            updated_at=datetime(2026, 12, 1, 20, 0),
                            created_platform="mobile",
                        ),
                        Conversation(
                            id="conv_old",
                            owner_user_id="usr_alice",
                            kind="chat",
                            title="旧会话",
                            created_at=datetime(2026, 11, 1),
                            updated_at=datetime(2026, 11, 1),
                            created_platform="desktop",
                        ),
                        Conversation(
                            id="conv_deleted",
                            owner_user_id="usr_alice",
                            kind="chat",
                            title="已删会话",
                            created_at=datetime(2026, 12, 1, 1, 0),
                            updated_at=datetime(2026, 12, 1, 1, 0),
                            deleted_at=datetime(2026, 12, 1, 2, 0),
                            created_platform="desktop",
                        ),
                    ]
                )
                # 消息：上海 12 月 1 日四条、2 日三条，另有旧分支与范围外
                session.add_all(
                    [
                        Message(
                            id="msg_q1",
                            conversation_id="conv_1",
                            role="user",
                            content="问题一",
                            status="completed",
                            created_at=datetime(2026, 11, 30, 17, 1),
                            updated_at=datetime(2026, 11, 30, 17, 1),
                            created_platform="desktop",
                        ),
                        Message(
                            id="msg_a1",
                            conversation_id="conv_1",
                            role="assistant",
                            content="回答一",
                            status="completed",
                            parent_message_id="msg_q1",
                            score=3,
                            feedback="答错了",
                            model_id="mdl_1",
                            created_at=datetime(2026, 11, 30, 17, 2),
                            updated_at=datetime(2026, 11, 30, 17, 2),
                            created_platform="desktop",
                        ),
                        Message(
                            id="msg_q2",
                            conversation_id="conv_1",
                            role="user",
                            content="问题二",
                            status="completed",
                            created_at=datetime(2026, 12, 1, 10, 0),
                            updated_at=datetime(2026, 12, 1, 10, 0),
                            created_platform="web",
                        ),
                        Message(
                            id="msg_a2",
                            conversation_id="conv_1",
                            role="assistant",
                            content="回答二",
                            status="completed",
                            parent_message_id="msg_q2",
                            score=9,
                            model_id="mdl_1",
                            created_at=datetime(2026, 12, 1, 10, 1),
                            updated_at=datetime(2026, 12, 1, 10, 1),
                            created_platform="web",
                        ),
                        Message(
                            id="msg_a_old",
                            conversation_id="conv_1",
                            role="assistant",
                            content="旧分支回答",
                            status="completed",
                            parent_message_id="msg_q1",
                            score=1,
                            superseded_at=datetime(2026, 12, 1, 11, 0),
                            created_at=datetime(2026, 12, 1, 9, 0),
                            updated_at=datetime(2026, 12, 1, 9, 0),
                            created_platform="desktop",
                        ),
                        Message(
                            id="msg_q3",
                            conversation_id="conv_2",
                            role="user",
                            content="问题三",
                            status="completed",
                            created_at=datetime(2026, 12, 1, 20, 1),
                            updated_at=datetime(2026, 12, 1, 20, 1),
                            created_platform="mobile",
                        ),
                        Message(
                            id="msg_a3",
                            conversation_id="conv_2",
                            role="assistant",
                            content="回答三",
                            status="completed",
                            parent_message_id="msg_q3",
                            score=5,
                            model_id="mdl_deleted",
                            created_at=datetime(2026, 12, 1, 20, 2),
                            updated_at=datetime(2026, 12, 1, 20, 2),
                            created_platform="mobile",
                        ),
                        Message(
                            id="msg_a4",
                            conversation_id="conv_2",
                            role="assistant",
                            content="回答四",
                            status="completed",
                            parent_message_id="msg_q3",
                            score=2,
                            feedback="没说清",
                            created_at=datetime(2026, 12, 1, 20, 3),
                            updated_at=datetime(2026, 12, 1, 20, 3),
                            created_platform="mobile",
                        ),
                        Message(
                            id="msg_out",
                            conversation_id="conv_old",
                            role="assistant",
                            content="范围外回答",
                            status="completed",
                            score=0,
                            created_at=datetime(2026, 11, 2),
                            updated_at=datetime(2026, 11, 2),
                            created_platform="desktop",
                        ),
                    ]
                )
                # 用量：聊天三条、向量化一条无模型、范围外一条
                session.add_all(
                    [
                        UsageRecord(
                            id="use_1",
                            user_id="usr_alice",
                            model_id="mdl_1",
                            conversation_id="conv_1",
                            message_id="msg_a1",
                            platform="desktop",
                            input_tokens=100,
                            output_tokens=50,
                            call_type="chat",
                            created_at=datetime(2026, 11, 30, 17, 2),
                            updated_at=datetime(2026, 11, 30, 17, 2),
                            created_platform="desktop",
                        ),
                        UsageRecord(
                            id="use_2",
                            user_id="usr_alice",
                            model_id="mdl_1",
                            conversation_id="conv_1",
                            message_id="msg_a2",
                            platform="web",
                            input_tokens=10,
                            output_tokens=5,
                            call_type="chat",
                            created_at=datetime(2026, 12, 1, 10, 1),
                            updated_at=datetime(2026, 12, 1, 10, 1),
                            created_platform="web",
                        ),
                        UsageRecord(
                            id="use_3",
                            user_id="usr_bob",
                            model_id="mdl_deleted",
                            conversation_id="conv_2",
                            message_id="msg_a3",
                            platform="mobile",
                            input_tokens=20,
                            output_tokens=20,
                            call_type="chat",
                            created_at=datetime(2026, 12, 1, 20, 2),
                            updated_at=datetime(2026, 12, 1, 20, 2),
                            created_platform="mobile",
                        ),
                        UsageRecord(
                            id="use_4",
                            user_id="usr_bob",
                            model_id=None,
                            platform="mobile",
                            input_tokens=7,
                            output_tokens=0,
                            call_type="embed",
                            created_at=datetime(2026, 12, 1, 20, 4),
                            updated_at=datetime(2026, 12, 1, 20, 4),
                            created_platform="mobile",
                        ),
                        UsageRecord(
                            id="use_out",
                            user_id="usr_alice",
                            model_id="mdl_1",
                            input_tokens=999,
                            output_tokens=999,
                            call_type="chat",
                            created_at=datetime(2026, 11, 2),
                            updated_at=datetime(2026, 11, 2),
                            created_platform="desktop",
                        ),
                    ]
                )
                # 复盘：a1 待复盘、a4 已处理，a3 无复盘行也应待复盘
                session.add_all(
                    [
                        LowScoreReview(
                            id="lsr_1",
                            message_id="msg_a1",
                            status="pending",
                            score_snapshot=3,
                            feedback_snapshot="答错了",
                            created_at=datetime(2026, 11, 30, 17, 3),
                            updated_at=datetime(2026, 11, 30, 17, 3),
                            created_platform="desktop",
                        ),
                        LowScoreReview(
                            id="lsr_4",
                            message_id="msg_a4",
                            status="resolved",
                            score_snapshot=2,
                            feedback_snapshot="没说清",
                            resolved_at=datetime(2026, 12, 2, 1, 0),
                            reviewer_user_id="usr_admin",
                            review_note="已补充资料",
                            reviewed_at=datetime(2026, 12, 2, 1, 0),
                            created_at=datetime(2026, 12, 1, 20, 4),
                            updated_at=datetime(2026, 12, 2, 1, 0),
                            created_platform="mobile",
                            updated_platform="desktop",
                        ),
                    ]
                )
                # 审计：员工删资料带敏感键、系统动作、员工登录
                session.add_all(
                    [
                        AuditLog(
                            id="aud_1",
                            actor_user_id="usr_alice",
                            action="document.delete",
                            target_type="document",
                            target_id="doc_1",
                            platform="desktop",
                            detail={
                                "name": "资料A",
                                "count": 2,
                                "password": "should-not-leak",
                            },
                            created_at=datetime(2026, 12, 1, 3, 0),
                            updated_at=datetime(2026, 12, 1, 3, 0),
                            created_platform="desktop",
                        ),
                        AuditLog(
                            id="aud_2",
                            actor_user_id=None,
                            action="system.cleanup",
                            target_type="system",
                            platform=None,
                            detail={},
                            created_at=datetime(2026, 12, 1, 4, 0),
                            updated_at=datetime(2026, 12, 1, 4, 0),
                            created_platform="web",
                        ),
                        AuditLog(
                            id="aud_3",
                            actor_user_id="usr_bob",
                            action="auth.login",
                            target_type="user",
                            target_id="usr_bob",
                            platform="mobile",
                            detail={"method": "password-login"},
                            created_at=datetime(2026, 12, 1, 5, 0),
                            updated_at=datetime(2026, 12, 1, 5, 0),
                            created_platform="mobile",
                        ),
                    ]
                )
                await session.commit()

        # 执行种子
        asyncio.run(seed())

        async def override_db_session():
            """接口会话依赖替身，产出测试库会话。"""
            async with cls.session_factory() as session:
                yield session

        async def override_current_user(
            # 与请求共用同一会话，管理员判权 refresh 才有效
            session=Depends(get_db_session),
        ):
            """当前用户依赖替身，按持有者标识查用户行。

            入参：session 请求会话，与 get_current_admin
            共用同一实例。出参：(用户行, 设备标识 None)。
            """
            user = (
                await session.execute(
                    select(User).where(
                        User.id == cls.current_user_id["id"]
                    )
                )
            ).scalar_one()
            return user, None

        # 测试应用只挂管理统计路由，错误处理与 main 同口径
        app = FastAPI()

        @app.exception_handler(ApiError)
        async def api_error_handler(
            # 当前请求
            request: Request,
            # 业务异常
            exc: ApiError,
        ) -> JSONResponse:
            """业务异常转统一 Error，入参请求与异常，出参响应。"""
            return JSONResponse(
                status_code=exc.status_code,
                content=build_error_body(exc.code, exc.message),
            )

        app.include_router(admin_router, prefix="/api/v1")
        app.dependency_overrides[get_db_session] = override_db_session
        app.dependency_overrides[get_current_user] = override_current_user
        # 测试客户端
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        """释放引擎与临时目录，出参无。"""
        asyncio.run(cls.engine.dispose())
        cls.temp_dir.cleanup()

    def setUp(self) -> None:
        """每用例默认管理员身份，出参无。"""
        self.current_user_id["id"] = "usr_admin"

    def test_overview(self) -> None:
        """总览口径：上海日、旧分支排除、token 全类型、低分。"""
        response = self.client.get(
            f"/api/v1/admin/stats/overview?{self.RANGE}"
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["activeUsers"], 2)
        self.assertEqual(data["conversationCount"], 2)
        self.assertEqual(data["messageCount"], 7)
        self.assertEqual(data["totalTokens"], 212)
        self.assertEqual(data["averageRating"], 4.75)
        self.assertEqual(data["lowScoreCount"], 3)
        self.assertEqual(
            data["byPlatform"],
            [
                {"platform": "desktop", "messageCount": 2},
                {"platform": "web", "messageCount": 2},
                {"platform": "mobile", "messageCount": 3},
            ],
        )
        self.assertEqual(
            data["byModel"],
            [
                {
                    "modelId": "mdl_1",
                    "modelName": "企业模型",
                    "messageCount": 2,
                    "tokens": 165,
                },
                {
                    "modelId": "mdl_deleted",
                    "modelName": "已删模型",
                    "messageCount": 1,
                    "tokens": 40,
                },
                {
                    "modelId": "unknown",
                    "modelName": "未知模型",
                    "messageCount": 0,
                    "tokens": 7,
                },
            ],
        )
        self.assertEqual(
            data["daily"],
            [
                {
                    "date": "2026-12-01",
                    "messageCount": 4,
                    "activeUsers": 1,
                },
                {
                    "date": "2026-12-02",
                    "messageCount": 3,
                    "activeUsers": 1,
                },
            ],
        )

    def test_user_stats_sort_and_page(self) -> None:
        """按员工统计含零活动，tokens 与 rating 排序正确。"""
        response = self.client.get(
            f"/api/v1/admin/stats/users?{self.RANGE}&sort=tokens"
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["total"], 4)
        self.assertEqual(data["items"][0]["user"]["id"], "usr_alice")
        self.assertEqual(data["items"][0]["tokens"], 165)
        self.assertEqual(data["items"][0]["averageRating"], 6.0)
        self.assertEqual(data["items"][1]["user"]["id"], "usr_bob")
        self.assertEqual(data["items"][1]["user"]["name"], "bob@example.com")
        self.assertEqual(data["items"][1]["tokens"], 47)
        # 零活动员工无评分字段省略
        zero_items = [
            item for item in data["items"] if item["messageCount"] == 0
        ]
        self.assertEqual(len(zero_items), 2)
        self.assertNotIn("averageRating", zero_items[0])
        # rating 排序高分在前无评分沉底
        rating = self.client.get(
            f"/api/v1/admin/stats/users?{self.RANGE}&sort=rating"
        ).json()
        self.assertEqual(rating["items"][0]["user"]["id"], "usr_alice")
        self.assertEqual(rating["items"][1]["user"]["id"], "usr_bob")

    def test_export_csv_and_audit(self) -> None:
        """CSV 带 BOM、防公式注入，导出后审计可查。"""
        response = self.client.get(
            f"/api/v1/admin/stats/export?{self.RANGE}&format=csv",
            headers={"X-Client-Platform": "web"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/csv", response.headers["content-type"])
        self.assertIn(
            "savawork-usage-20261201-20261202.csv",
            response.headers["content-disposition"],
        )
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        text = response.content.decode("utf-8-sig")
        self.assertIn("员工ID,姓名,邮箱", text)
        # 公式名员工被单引号转文本，不会被 Excel 执行
        self.assertIn("'=2+5", text)
        self.assertIn("alice@example.com", text)
        # 导出审计已落库且可按动作筛选，审计时间是真实今天，
        # 不传日期缺省最近 30 天正好覆盖
        audit = self.client.get(
            "/api/v1/admin/audit-logs?action=admin.stats_export"
        )
        self.assertEqual(audit.status_code, 200, audit.text)
        self.assertGreaterEqual(audit.json()["total"], 1)
        self.assertEqual(
            audit.json()["items"][0]["actor"]["name"], "管理员"
        )

    def test_export_xlsx(self) -> None:
        """XLSX 是合法 OOXML 包，工作表含表头与员工行。"""
        response = self.client.get(
            f"/api/v1/admin/stats/export?{self.RANGE}&format=xlsx"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("spreadsheetml.sheet", response.headers["content-type"])
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            self.assertIn("xl/worksheets/sheet1.xml", names)
            sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
        self.assertIn("员工ID", sheet)
        self.assertIn("alice@example.com", sheet)

    def test_low_score_list_and_handle(self) -> None:
        """待复盘含无复盘行低分，处理后转已复盘，404 口径。"""
        pending = self.client.get(
            f"/api/v1/admin/low-score-messages?{self.RANGE}"
        )
        self.assertEqual(pending.status_code, 200, pending.text)
        items = pending.json()["items"]
        # 最低分优先，a4 已处理不在待复盘
        self.assertEqual(
            [item["messageId"] for item in items], ["msg_a1", "msg_a3"]
        )
        self.assertEqual(items[0]["question"], "问题一")
        self.assertEqual(items[0]["feedback"], "答错了")
        self.assertEqual(items[0]["status"], "pending")
        self.assertNotIn("handledBy", items[0])
        # 已复盘列表含处理人与说明
        handled = self.client.get(
            f"/api/v1/admin/low-score-messages?{self.RANGE}&status=handled"
        ).json()
        self.assertEqual(handled["total"], 1)
        self.assertEqual(handled["items"][0]["handledBy"], "管理员")
        self.assertEqual(handled["items"][0]["handleNote"], "已补充资料")
        # 处理无复盘行的 a3，新建复盘行并记审计
        result = self.client.post(
            "/api/v1/admin/low-score-messages/msg_a3/handle",
            json={"note": "已修正知识库"},
            headers={"X-Client-Platform": "desktop"},
        )
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "handled")
        self.assertEqual(result.json()["handleNote"], "已修正知识库")
        self.assertEqual(result.json()["question"], "问题三")
        # 处理后待复盘只剩 a1
        pending_after = self.client.get(
            f"/api/v1/admin/low-score-messages?{self.RANGE}"
        ).json()
        self.assertEqual(pending_after["total"], 1)
        # 不存在与非低分统一 404
        missing = self.client.post(
            "/api/v1/admin/low-score-messages/msg_nope/handle", json={}
        )
        self.assertEqual(missing.status_code, 404)
        not_low = self.client.post(
            "/api/v1/admin/low-score-messages/msg_a2/handle", json={}
        )
        self.assertEqual(not_low.status_code, 404)

    def test_audit_logs_filter_and_redaction(self) -> None:
        """审计筛选、系统操作人、详情脱敏与对象名称。"""
        response = self.client.get(
            f"/api/v1/admin/audit-logs?{self.RANGE}"
        )
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        # 时间倒序，种子三条都在范围内
        self.assertEqual(
            [item["id"] for item in items], ["aud_3", "aud_2", "aud_1"]
        )
        # 系统动作操作人姓名为系统，平台取创建来源端
        self.assertEqual(items[1]["actor"], {"id": "system", "name": "系统"})
        self.assertEqual(items[1]["platform"], "web")
        # 删资料详情：对象名称取出，敏感值不泄露
        self.assertEqual(items[2]["targetName"], "资料A")
        self.assertIn("count=2", items[2]["detail"])
        self.assertNotIn("should-not-leak", str(items[2]))
        # 按动作与来源端筛选
        by_action = self.client.get(
            f"/api/v1/admin/audit-logs?{self.RANGE}&action=auth.login"
        ).json()
        self.assertEqual(by_action["total"], 1)
        by_platform = self.client.get(
            f"/api/v1/admin/audit-logs?{self.RANGE}&platform=mobile"
        ).json()
        self.assertEqual(by_platform["total"], 1)
        by_user = self.client.get(
            f"/api/v1/admin/audit-logs?{self.RANGE}&userId=usr_alice"
        ).json()
        self.assertEqual(by_user["total"], 1)

    def test_employee_forbidden(self) -> None:
        """员工调用管理统计接口 403。"""
        self.current_user_id["id"] = "usr_alice"
        response = self.client.get("/api/v1/admin/stats/overview")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "forbidden")

    def test_date_range_validation(self) -> None:
        """起始日晚于结束日与超 366 天都 400。"""
        reversed_range = self.client.get(
            "/api/v1/admin/stats/overview?from=2026-12-02&to=2026-12-01"
        )
        self.assertEqual(reversed_range.status_code, 400)
        too_long = self.client.get(
            "/api/v1/admin/stats/overview?from=2025-01-01&to=2026-12-31"
        )
        self.assertEqual(too_long.status_code, 400)


class AdminStatsPureTest(unittest.TestCase):
    """管理统计纯逻辑：日期换算、CSV 防注入、详情脱敏。"""

    def test_resolve_date_range_defaults(self) -> None:
        """缺省最近 30 天，上海自然日换算 UTC 区间。"""
        from app.modules.admin.service import resolve_date_range

        start_day, end_day, start_utc, end_utc = resolve_date_range(
            None, None, today=date(2026, 12, 28)
        )
        self.assertEqual(start_day, date(2026, 11, 29))
        self.assertEqual(end_day, date(2026, 12, 28))
        self.assertEqual(start_utc, datetime(2026, 11, 28, 16, 0))
        self.assertEqual(end_utc, datetime(2026, 12, 28, 16, 0))

    def test_audit_detail_redaction(self) -> None:
        """敏感键不拼说明，对象名称优先键取出。"""
        from app.modules.admin.service import _audit_detail_text

        name, detail = _audit_detail_text(
            {"title": "周报", "score": 3, "apiKey": "leak", "ok": True}
        )
        self.assertEqual(name, "周报")
        self.assertIn("score=3", detail)
        self.assertIn("ok=true", detail)
        self.assertNotIn("leak", detail)


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

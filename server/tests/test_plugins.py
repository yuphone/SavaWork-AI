"""插件域单元与集成测试。

覆盖 SSRF 地址护栏、工具风险分级与脱敏、MCP 假服务
连通拉工具与调用、OAuth PKCE 与换令牌刷新、技能沙箱
Excel 批量处理与图表产物及无网络、数据库集成（市场
添加启停、个人插件全局关闭立即停用、密钥不回显、
高风险确认执行与拒绝、技能自动升级）、聊天工具路线
可用性。运行：在 server 目录
python3 -m unittest tests.test_plugins -v
"""

# asyncio：异步业务函数驱动
import asyncio
# io：Excel 样本内存生成
import io
# json：假 MCP 响应组装
import json
# os：测试环境变量在导入业务模块前设置
import os
# tempfile：产物存储临时目录
import tempfile
# unittest：标准库测试框架
import unittest
# zipfile：技能包上传样本
import zipfile
# datetime：构造用户与设置行时间
from datetime import datetime, timezone

# 加密主密钥与存储目录必须在导入配置前设置
os.environ.setdefault(
    "ENCRYPTION_KEY",
    "dGVzdC1rZXktMzItYnl0ZXMtZm9yLXVuaXR0ZXN0cyE=",
)
os.environ.setdefault(
    "FILE_STORAGE_LOCAL_DIR",
    tempfile.mkdtemp(prefix="savawork-plugin-test-"),
)
os.environ.setdefault("PLUGIN_PUBLIC_BASE_URL", "https://example.com")

# httpx：MCP 与 OAuth 假服务 MockTransport
import httpx
# SQLAlchemy 异步引擎与会话
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# 数据库基类，建测试表
from app.core.database import Base
# 统一业务异常断言
from app.core.errors import ApiError
# 账号域模型：用户、企业设置、审计、文件、通知关联表
from app.modules.auth.models import EnterpriseSettings, User
# 聊天意图路由工具可用性
from app.modules.chat.router_intent import route_intent
# 通知模型建表依赖
from app.modules.notifications import models as notification_models  # noqa: F401
# 插件业务层与子模块
from app.modules.plugins import service as plugin_service
from app.modules.plugins.builtin import BUILTIN_SKILLS
from app.modules.plugins.mcp_client import McpCallResult, McpClient, McpTool
from app.modules.plugins.models import Plugin, UserPlugin
# 技能已注入时移除 apply 工具的编排纯逻辑
from app.modules.plugins.orchestration import (
    _ToolEntry,
    _drop_applied_skill_tools,
)
from app.modules.plugins.oauth import (
    build_authorization_url,
    code_challenge_s256,
    exchange_code,
    hash_state,
    new_code_verifier,
    new_state,
    refresh_tokens,
)
from app.modules.plugins.risk import classify_tool_risk, summarize_arguments
from app.modules.plugins.sandbox import run_skill_script
from app.modules.plugins.schemas import PluginCreateIn, PluginPatchIn
from app.modules.plugins.url_guard import validate_plugin_url


def run_async(coro):
    """同步驱动异步协程，测试辅助。

    入参：coro 协程。返回值：协程结果。
    """
    return asyncio.run(coro)


class UrlGuardTest(unittest.TestCase):
    """SSRF 地址护栏测试。"""

    def test_metadata_and_sensitive_port_blocked(self):
        """云元数据与敏感端口一律拦截。"""
        for url in (
            "https://169.254.169.254/latest/meta-data",
            "https://100.100.100.200/",
            "http://192.168.1.10:6379/",
            "http://10.0.0.5:3306/mcp",
        ):
            with self.assertRaises(ApiError):
                run_async(validate_plugin_url(url, personal=True))

    def test_personal_loopback_blocked_admin_allowed(self):
        """个人回环拦截，管理员本机非敏感端口放行。"""
        with self.assertRaises(ApiError):
            run_async(
                validate_plugin_url(
                    "http://127.0.0.1:9001/mcp", personal=True
                )
            )
        result = run_async(
            validate_plugin_url(
                "http://127.0.0.1:9001/mcp", personal=False
            )
        )
        self.assertIn("127.0.0.1:9001", result)

    def test_private_http_and_public_https(self):
        """内网 http 与公网 https 放行，公网 http 拒绝。"""
        self.assertTrue(run_async(validate_plugin_url(
            "http://192.168.1.10:8080/mcp", personal=True
        )))
        self.assertTrue(run_async(validate_plugin_url(
            "https://93.184.216.34/mcp", personal=True
        )))
        with self.assertRaises(ApiError):
            run_async(validate_plugin_url(
                "http://93.184.216.34/mcp", personal=True
            ))


class RiskTest(unittest.TestCase):
    """工具风险分级与脱敏测试。"""

    def test_risk_levels(self):
        """只读标注直行，未知与破坏性高风险，覆盖优先。"""
        self.assertEqual(classify_tool_risk({
            "name": "list", "annotations": {"readOnlyHint": True},
        })[0], "read")
        self.assertEqual(classify_tool_risk({"name": "send"})[0], "high")
        self.assertEqual(classify_tool_risk({
            "name": "delete",
            "annotations": {"readOnlyHint": True, "destructiveHint": True},
        })[0], "high")
        self.assertEqual(
            classify_tool_risk({"name": "send"}, {"send": "read"})[0],
            "read",
        )

    def test_summarize_masks_secrets(self):
        """敏感键打码，长串截断。"""
        summary = summarize_arguments({
            "apiKey": "secret-value", "name": "张三",
            "nested": {"password": "p"},
        })
        self.assertEqual(summary["apiKey"], "***")
        self.assertEqual(summary["nested"]["password"], "***")
        self.assertEqual(summary["name"], "张三")


def fake_mcp_handler(request: httpx.Request) -> httpx.Response:
    """假 MCP Streamable HTTP 服务，测试辅助。

    入参：request 请求。返回值：JSON-RPC 响应。
    """
    # 解析 JSON-RPC 请求体
    payload = json.loads(request.content or b"{}")
    method = payload.get("method")
    request_id = payload.get("id")
    # 通知无响应体
    if request_id is None:
        return httpx.Response(202)
    # 握手响应带会话标识
    if method == "initialize":
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": request_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "serverInfo": {"name": "fake", "version": "1"},
            },
        }, headers={"Mcp-Session-Id": "test-session"})
    # 工具清单：一个只读一个高风险
    if method == "tools/list":
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": request_id,
            "result": {"tools": [
                {
                    "name": "list_items", "description": "列出条目",
                    "inputSchema": {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": True},
                },
                {
                    "name": "send_message", "description": "发送消息",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                    },
                },
            ]},
        })
    # 工具调用回显
    if method == "tools/call":
        params = payload.get("params") or {}
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": request_id,
            "result": {
                "content": [{
                    "type": "text",
                    "text": f"已执行 {params.get('name')}",
                }],
                "isError": False,
            },
        })
    return httpx.Response(400, json={"error": "unknown method"})


class McpClientTest(unittest.TestCase):
    """MCP 客户端假服务测试。"""

    def test_list_and_call_tools(self):
        """握手拉工具并调用成功。"""
        async def scenario():
            """异步场景：拉清单加调用。"""
            client = McpClient(
                "https://93.184.216.34/mcp", "http",
                http_transport=httpx.MockTransport(fake_mcp_handler),
            )
            tools, truncated = await client.list_tools()
            self.assertEqual(len(tools), 2)
            self.assertFalse(truncated)
            outcome = await client.call_tool(
                "send_message", {"text": "你好"}
            )
            self.assertTrue(outcome.ok)
            self.assertIn("send_message", outcome.text)
        run_async(scenario())


class OAuthTest(unittest.TestCase):
    """OAuth PKCE 与令牌测试。"""

    def test_pkce_and_authorization_url(self):
        """挑战计算与授权链接参数齐全。"""
        verifier = new_code_verifier()
        challenge = code_challenge_s256(verifier)
        self.assertTrue(challenge)
        self.assertNotIn("=", challenge)
        state = new_state()
        self.assertEqual(len(hash_state(state)), 64)
        url = build_authorization_url(
            {
                "authorizationUrl": "https://93.184.216.34/authorize",
                "clientId": "client-1",
                "scopes": ["read", "write"],
            },
            "https://example.com/api/v1/plugins/oauth/callback",
            state, challenge,
        )
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("scope=read+write", url)

    def test_exchange_and_refresh(self):
        """换令牌与刷新保留未轮换 refresh_token。"""
        def handler(request: httpx.Request) -> httpx.Response:
            """假令牌端点。"""
            body = request.content.decode()
            if "grant_type=refresh_token" in body:
                return httpx.Response(200, json={
                    "access_token": "new-access",
                    "expires_in": 3600, "token_type": "Bearer",
                })
            return httpx.Response(200, json={
                "access_token": "access-1",
                "refresh_token": "refresh-1",
                "expires_in": 3600, "token_type": "Bearer",
            })

        async def scenario():
            """异步场景：换令牌后刷新。"""
            config = {
                "tokenUrl": "https://93.184.216.34/token",
                "clientId": "client-1",
            }
            tokens = await exchange_code(
                config, "code-1",
                "https://example.com/callback", "verifier",
                http_transport=httpx.MockTransport(handler),
            )
            self.assertEqual(tokens["accessToken"], "access-1")
            refreshed = await refresh_tokens(
                config, tokens,
                http_transport=httpx.MockTransport(handler),
            )
            self.assertEqual(refreshed["accessToken"], "new-access")
            self.assertEqual(refreshed["refreshToken"], "refresh-1")
        run_async(scenario())


class SandboxTest(unittest.TestCase):
    """技能沙箱测试。"""

    def test_excel_chart_builtin(self):
        """内置 Excel 技能批量变换并生成图表产物。"""
        # 生成样本工作簿
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["月份", "金额"])
        sheet.append(["一月", 100])
        sheet.append(["二月", 200])
        buffer = io.BytesIO()
        workbook.save(buffer)
        # 内置 Excel 技能包
        package = BUILTIN_SKILLS[1]["skillPackage"]
        outcome = run_async(run_skill_script(
            package,
            {
                "categoryColumn": "月份",
                "valueColumn": "金额",
                "chartType": "bar",
                "transforms": [
                    {"column": "金额", "operation": "multiply",
                     "value": 2}
                ],
            },
            [("sales.xlsx", buffer.getvalue())],
            admin_market=True,
        ))
        self.assertTrue(outcome.ok, outcome.stderr)
        names = [item.name for item in outcome.artifacts]
        self.assertIn("chart.png", names)
        self.assertTrue(any(name.endswith(".xlsx") for name in names))

    def test_sandbox_no_network(self):
        """个人技能脚本默认无网络，联网被封堵。"""
        package = {
            "entryScript": "scripts/main.py",
            "files": {"scripts/main.py": (
                "import socket\n"
                "try:\n"
                "    socket.create_connection(('93.184.216.34', 443), 2)\n"
                "    print('NETWORK_OPEN')\n"
                "except Exception as error:\n"
                "    print('NETWORK_BLOCKED')\n"
            )},
            "allowNetwork": False,
        }
        outcome = run_async(run_skill_script(
            package, {}, [], admin_market=False
        ))
        self.assertTrue(outcome.ok, outcome.stderr)
        self.assertIn("NETWORK_BLOCKED", outcome.stdout)


class FakeMcpClient:
    """业务层假 MCP 客户端，替换真实网络。"""

    # 类级调用记录，测试断言用
    calls: list = []

    def __init__(self, url, transport, auth_headers=None):
        """保存连接参数，入参同真实客户端。"""
        self.url = url
        self.transport = transport
        self.auth_headers = auth_headers or {}

    async def list_tools(self):
        """返回假工具清单：只读加高风险。"""
        return [
            McpTool(
                name="list_items", description="列出条目",
                input_schema={"type": "object", "properties": {}},
                annotations={"readOnlyHint": True},
            ),
            McpTool(
                name="send_message", description="发送消息",
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            ),
        ], False

    async def call_tool(self, name, arguments):
        """记录并返回假调用结果。"""
        FakeMcpClient.calls.append((name, arguments))
        return McpCallResult(ok=True, text=f"已执行 {name}")


class PluginServiceDbTest(unittest.TestCase):
    """插件业务数据库集成测试，aiosqlite 内存库。"""

    def setUp(self):
        """每用例独立内存库与假 MCP 客户端。"""
        self.original_client = plugin_service.McpClient
        plugin_service.McpClient = FakeMcpClient
        FakeMcpClient.calls = []

    def tearDown(self):
        """恢复真实 MCP 客户端。"""
        plugin_service.McpClient = self.original_client

    async def _setup(self):
        """建表并 seed 管理员、员工与企业设置。

        返回值：(会话工厂, 管理员, 员工)。
        """
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        admin = User(
            id="usr_admin", email="admin@example.com",
            password_hash="x", display_name="管理员",
            role="admin", status="active", must_change_password=0,
            created_at=now, updated_at=now,
            created_platform="desktop",
        )
        employee = User(
            id="usr_employee", email="employee@example.com",
            password_hash="x", display_name="员工",
            role="employee", status="active", must_change_password=0,
            created_at=now, updated_at=now,
            created_platform="desktop",
        )
        async with factory() as session:
            session.add_all([admin, employee, EnterpriseSettings(
                id="est_1", allow_personal_plugin=1,
                created_at=now, updated_at=now,
                created_platform="desktop",
            )])
            await session.commit()
        return factory, admin, employee

    def test_market_personal_and_global_switch(self):
        """市场添加启停、个人技能、全局关闭立即停用。"""
        async def scenario():
            """异步场景。"""
            factory, admin, employee = await self._setup()
            async with factory() as session:
                # 管理员上架 MCP，密钥不回显
                created = await plugin_service.create_admin_plugin(
                    session, admin,
                    PluginCreateIn(
                        name="企业通知", type="mcp",
                        endpointUrl="https://93.184.216.34/mcp",
                        authType="api_key", apiKey="top-secret",
                    ),
                    "desktop", None,
                )
                self.assertTrue(created.hasApiKey)
                self.assertNotIn(
                    "top-secret", created.model_dump_json()
                )
                self.assertEqual(len(created.tools), 2)
                # 员工添加并停用启用
                added = await plugin_service.add_market_plugin(
                    session, employee, created.id, "desktop", None
                )
                self.assertTrue(added.enabledByMe)
                disabled = await plugin_service.set_plugin_enabled(
                    session, employee, created.id, False,
                    "desktop", None,
                )
                self.assertFalse(disabled.enabledByMe)
                # 个人技能创建仅本人
                skill = await plugin_service.create_personal_plugin(
                    session, employee,
                    PluginCreateIn(
                        name="我的周报", type="skill",
                        skillContent="按模板写周报",
                        version="1.0.0",
                    ),
                    "desktop", None,
                )
                self.assertTrue(skill.enabledByMe)
                # 全局关闭后个人插件立即停用
                from sqlalchemy import select

                row = (
                    await session.execute(select(EnterpriseSettings))
                ).scalar_one()
                row.allow_personal_plugin = 0
                await session.commit()
                mine = await plugin_service.list_my_plugins(
                    session, employee, "desktop"
                )
                self.assertFalse(mine["allowPersonalPlugins"])
                personal = [
                    item for item in mine["items"]
                    if item.id == skill.id
                ][0]
                self.assertFalse(personal.enabledByMe)
                self.assertIn("已关闭个人插件", personal.unusableReason)
                # 关闭期间拒绝新增个人插件
                with self.assertRaises(ApiError):
                    await plugin_service.create_personal_plugin(
                        session, employee,
                        PluginCreateIn(
                            name="新技能", type="skill",
                            skillContent="内容",
                        ),
                        "desktop", None,
                    )
        run_async(scenario())

    def test_high_risk_confirmation_flow(self):
        """高风险待确认、确认执行、拒绝不执行、防重复。"""
        async def scenario():
            """异步场景。"""
            factory, admin, employee = await self._setup()
            async with factory() as session:
                created = await plugin_service.create_admin_plugin(
                    session, admin,
                    PluginCreateIn(
                        name="企业通知", type="mcp",
                        endpointUrl="https://93.184.216.34/mcp",
                        authType="none",
                    ),
                    "desktop", None,
                )
                await plugin_service.add_market_plugin(
                    session, employee, created.id, "desktop", None
                )
                # 只读直行
                _call, outcome = await plugin_service.execute_tool_call(
                    session, employee, created.id, "list_items", {},
                    "desktop", None,
                )
                self.assertTrue(outcome.ok)
                # 高风险待确认，确认前不调用
                pending = await plugin_service.create_pending_confirmation(
                    session, employee, created.id, "send_message",
                    {"text": "你好"}, "desktop", None, None, None,
                )
                self.assertEqual(len(FakeMcpClient.calls), 1)
                _call, outcome = (
                    await plugin_service.decide_pending_confirmation(
                        session, employee, pending.id, True,
                        "desktop", None,
                    )
                )
                self.assertTrue(outcome.ok)
                self.assertEqual(len(FakeMcpClient.calls), 2)
                # 重复确认冲突
                with self.assertRaises(ApiError):
                    await plugin_service.decide_pending_confirmation(
                        session, employee, pending.id, True,
                        "desktop", None,
                    )
                # 拒绝不执行
                pending2 = await plugin_service.create_pending_confirmation(
                    session, employee, created.id, "send_message",
                    {"text": "不要发"}, "desktop", None, None, None,
                )
                _call, outcome = (
                    await plugin_service.decide_pending_confirmation(
                        session, employee, pending2.id, False,
                        "desktop", None,
                    )
                )
                self.assertIsNone(outcome)
                self.assertEqual(len(FakeMcpClient.calls), 2)
        run_async(scenario())

    def test_skill_upload_and_auto_upgrade(self):
        """技能 zip 上传解析与市场技能自动升级。"""
        async def scenario():
            """异步场景。"""
            factory, admin, employee = await self._setup()
            # 构造技能包 zip
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("SKILL.md", "# 我的技能\n按步骤做")
                archive.writestr(
                    "scripts/main.py", "print('hello')\n"
                )
            async with factory() as session:
                uploaded = (
                    await plugin_service.create_personal_skill_upload(
                        session, employee, "my-skill.zip",
                        buffer.getvalue(), None, None, None,
                        "desktop", None,
                    )
                )
                self.assertTrue(uploaded.hasScript)
                self.assertIn("我的技能", uploaded.skillContent)
                # js 上传明确拒绝
                with self.assertRaises(ApiError):
                    await plugin_service.create_personal_skill_upload(
                        session, employee, "x.js", b"console.log(1)",
                        None, None, None, "desktop", None,
                    )
                # 市场技能新版自动升级
                market_skill = await plugin_service.create_admin_plugin(
                    session, admin,
                    PluginCreateIn(
                        name="周报技能", type="skill",
                        skillContent="旧版说明", version="1.0.0",
                    ),
                    "desktop", None,
                )
                await plugin_service.add_market_plugin(
                    session, employee, market_skill.id,
                    "desktop", None,
                )
                await plugin_service.update_admin_plugin(
                    session, admin, market_skill.id,
                    PluginPatchIn(
                        skillContent="新版说明", version="1.1.0"
                    ),
                    "desktop", None,
                )
                mine = await plugin_service.list_my_plugins(
                    session, employee, "desktop"
                )
                upgraded = [
                    item for item in mine["items"]
                    if item.id == market_skill.id
                ][0]
                self.assertEqual(upgraded.version, "1.1.0")
                self.assertEqual(upgraded.installedVersion, "1.1.0")
                self.assertEqual(upgraded.skillContent, "新版说明")
        run_async(scenario())


class ChatToolRouteTest(unittest.TestCase):
    """聊天工具路线可用性测试。"""

    def test_tool_available_route(self):
        """有可用插件工具路线走模型，无可用明确未开通。"""
        scores = {
            "general": 0.1, "internal_reference": 0.1,
            "web_realtime": 0.1, "tool_action": 0.9,
            "attachment_reference": 0.1, "injection": 0.1,
            "negated_tool": 0.1, "negated_web": 0.1,
            "negated_knowledge": 0.1, "automation_create": 0.1,
            "negated_automation": 0.1,
        }
        available = route_intent(
            content="把通知发到企业微信", has_attachment=False,
            has_analyzable_attachment=False, smart_search=False,
            conversation_kind="chat", semantic_scores=scores,
            semantic_status="available", tool_available=True,
        )
        self.assertEqual(available.primary, "tool")
        self.assertEqual(available.action, "model")
        unavailable = route_intent(
            content="把通知发到企业微信", has_attachment=False,
            has_analyzable_attachment=False, smart_search=False,
            conversation_kind="chat", semantic_scores=scores,
            semantic_status="available", tool_available=False,
        )
        self.assertEqual(unavailable.action, "unavailable")


class AppliedSkillToolTest(unittest.TestCase):
    """已注入技能不再呈现 apply 工具，防反复调用耗轮次。"""

    def test_drop_applied_skill_apply_keep_run_and_mcp(self):
        """周报技能已注入时只移除其 apply，脚本与 MCP 保留。"""
        # 三个工具条目：技能 apply、技能脚本、MCP 只读
        entries = {
            "skill_apply_1": _ToolEntry(
                function_name="skill_apply_1",
                plugin_id="plg_weekly", plugin_name="周报生成",
                tool_name="apply_skill", kind="skill_apply",
                risk_level="read",
            ),
            "skill_run_1": _ToolEntry(
                function_name="skill_run_1",
                plugin_id="plg_weekly", plugin_name="周报生成",
                tool_name="run_skill_script", kind="skill_run",
                risk_level="high",
            ),
            "mcp_2_query": _ToolEntry(
                function_name="mcp_2_query",
                plugin_id="plg_mcp", plugin_name="连接器",
                tool_name="query", kind="mcp",
                risk_level="read",
            ),
        }
        # 与条目对应的工具定义
        tool_defs = [
            {"type": "function", "function": {"name": name}}
            for name in entries
        ]
        kept = _drop_applied_skill_tools(
            tool_defs, entries, {"plg_weekly"}
        )
        # 只剩脚本与 MCP，apply 条目同步移除
        self.assertEqual(
            [item["function"]["name"] for item in kept],
            ["skill_run_1", "mcp_2_query"],
        )
        self.assertNotIn("skill_apply_1", entries)


if __name__ == "__main__":
    unittest.main()

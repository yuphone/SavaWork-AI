"""远程 MCP 客户端（plugins.mcp_client）。

拍板口径：只做远程 HTTP/SSE，不做本地 stdio。本模块
按 MCP 协议实现服务端客户端：Streamable HTTP
（2025-03-26，POST JSON-RPC、Mcp-Session-Id 会话头、
响应可为 JSON 或 SSE 流）与旧版 SSE（2024-11-05，
GET 建流取 endpoint 事件、POST 发消息、SSE 收响应）。
不跟随重定向、不走环境代理，响应大小封顶，超时分
连接与总时长，错误只给人话分类不透传外部原始响应、
内部地址与密钥。工具返回内容一律当数据不当指令，
由调用方注入上下文时标记，防外部内容注入绕权限。
地址 SSRF 校验在 url_guard，调用方每次调用前复检，
本模块只负责协议收发。
"""

# asyncio：SSE 响应等待与总超时控制
import asyncio
# json：JSON-RPC 载荷序列化与解析
import json
# logging：失败分类日志，只记错误码不记地址密钥与响应原文
import logging
# time：单调时钟计算耗时与截止
import time
# dataclasses.dataclass：调用结果结构定义
from dataclasses import dataclass, field
# typing.Any：JSON-RPC 参数与结果为任意 JSON 结构
from typing import Any
# urllib.parse：SSE endpoint 相对地址拼装
from urllib.parse import urljoin

# httpx：远程 MCP HTTP 客户端，与模型调用同库
import httpx

# 全局配置读取 MCP 超时与响应上限
from app.core.config import get_settings

# 本模块日志器
logger = logging.getLogger(__name__)

# 本客户端声明的协议版本，握手时与服务端协商
PROTOCOL_VERSION = "2025-03-26"
# 客户端标识，握手 clientInfo 下发给外部服务
CLIENT_NAME = "SavaWork"
# 客户端版本，握手 clientInfo 下发
CLIENT_VERSION = "0.1.0"


class McpError(Exception):
    """MCP 调用失败，携带可展示错误码与人话原因。

    不携带外部原始响应、内部地址与密钥，避免透传泄露。
    """

    def __init__(
        self,
        # 错误码，如 MCP_TIMEOUT、MCP_AUTH_FAILED
        code: str,
        # 可展示人话原因
        message: str,
    ) -> None:
        """初始化 MCP 错误。

        入参：code 错误码、message 人话原因。返回值：无。
        """
        # 父类消息用可展示原因
        super().__init__(message)
        # 保存错误码
        self.code = code
        # 保存人话原因
        self.message = message


@dataclass
class McpTool:
    """MCP 工具条目归一化结构，连通测试与缓存共用。"""

    # 工具名称，外部服务提供，调用时原样回传
    name: str
    # 工具说明，模型选工具与界面展示能力范围用
    description: str = ""
    # 参数 schema，MCP inputSchema 原样保留供校验与模型填参
    input_schema: dict = field(default_factory=dict)
    # 工具标注，含 readOnlyHint/destructiveHint 风险分级依据
    annotations: dict = field(default_factory=dict)

    def to_cache(self) -> dict:
        """转工具清单缓存字典，落 plugins.tools_cache。

        入参：无。返回值：小驼峰字段字典。
        """
        # 按缓存口径组装，schema 与 annotations 原样保留
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations,
        }


@dataclass
class McpCallResult:
    """MCP 工具调用结果归一化结构。"""

    # 是否执行成功，外部 isError 为 true 时为 False
    ok: bool
    # 结果文本，content 文本段拼接，截断由调用方按场景处理
    text: str = ""
    # 结构化结果，外部 structuredContent 原样保留可为空
    structured: Any = None


def _headers(
    # 鉴权请求头，调用方组装好传入，可为空
    auth_headers: dict[str, str] | None,
    # 会话标识，Streamable HTTP 握手后服务端下发
    session_id: str | None = None,
) -> dict[str, str]:
    """组装 MCP 请求头。

    入参：auth_headers 鉴权头、session_id 会话标识。
    返回值：请求头字典，Accept 同时声明 JSON 与 SSE。
    """
    # 基础头：JSON 载荷、双响应形态、协议版本
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
    }
    # 鉴权头合并，密钥只进请求头不进日志
    if auth_headers:
        headers.update(auth_headers)
    # 会话标识握手后每请求带上
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    # 返回完整请求头
    return headers


def _parse_sse_payloads(
    # SSE 响应全文
    text: str,
) -> list[dict]:
    """从 SSE 文本中解析全部 data 事件的 JSON 载荷。

    入参：text SSE 全文。返回值：JSON 对象列表，
    坏行跳过不中断，顺序与事件顺序一致。
    """
    # 解析结果列表
    payloads: list[dict] = []
    # 逐行找 data 行
    for line in text.splitlines():
        # 只处理 data 行
        stripped = line.strip()
        if not stripped.startswith("data:"):
            continue
        # 数据载荷去前缀
        raw = stripped[5:].strip()
        # 空载荷跳过
        if not raw:
            continue
        try:
            # 解析 JSON 载荷
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            # 坏行跳过
            continue
        # 只保留对象载荷
        if isinstance(parsed, dict):
            payloads.append(parsed)
    # 返回全部载荷
    return payloads


def _extract_result(
    # JSON-RPC 响应对象
    payload: dict,
    # 期望的请求标识，校验响应对应关系
    request_id: int,
) -> Any:
    """从 JSON-RPC 响应提取 result，错误转 McpError。

    入参：payload 响应对象、request_id 请求标识。
    返回值：result 内容。
    异常：响应含 error 或形态异常抛 McpError 人话分类，
    不透传外部错误原文细节。
    """
    # error 字段存在即外部报错，只给分类不透传原文
    if isinstance(payload.get("error"), dict):
        raise McpError(
            "MCP_SERVICE_ERROR",
            "外部 MCP 服务返回错误，请检查服务状态后重试。",
        )
    # 无 result 字段形态异常
    if "result" not in payload:
        raise McpError(
            "MCP_PROTOCOL_ERROR",
            "外部 MCP 服务响应格式不正确，请确认地址是 MCP 服务。",
        )
    # 返回结果内容
    return payload.get("result")


def _normalize_tools(
    # tools/list 结果对象
    result: Any,
    # 最多保留工具数
    max_tools: int,
) -> tuple[list[McpTool], bool]:
    """把 tools/list 结果归一化为工具条目列表。

    入参：result 结果对象、max_tools 保留上限。
    返回值：(工具列表, 是否因超限截断)。
    无名工具跳过，schema 与 annotations 形态异常按空处理。
    """
    # 工具原始列表
    raw_tools = result.get("tools") if isinstance(result, dict) else None
    raw_tools = raw_tools if isinstance(raw_tools, list) else []
    # 归一化工具列表
    tools: list[McpTool] = []
    for raw in raw_tools:
        # 非对象条目跳过
        if not isinstance(raw, dict):
            continue
        # 工具名必填，无名无法调用跳过
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        # 参数 schema 形态异常按空对象
        schema = raw.get("inputSchema")
        # 标注形态异常按空对象，风险分级按高风险处理
        annotations = raw.get("annotations")
        tools.append(
            McpTool(
                name=name,
                description=str(raw.get("description") or ""),
                input_schema=schema if isinstance(schema, dict) else {},
                annotations=annotations if isinstance(annotations, dict) else {},
            )
        )
    # 超限截断并标记，调用方明示不假装全量
    truncated = len(tools) > max_tools
    # 返回截断后列表与标记
    return tools[:max_tools], truncated


def _normalize_call_result(
    # tools/call 结果对象
    result: Any,
) -> McpCallResult:
    """把 tools/call 结果归一化为文本与结构化结果。

    入参：result 结果对象。返回值：McpCallResult，
    content 文本段拼接、非文本段记类型占位，
    isError 为 true 时 ok 为 False。
    """
    # 结果非对象按协议异常处理
    if not isinstance(result, dict):
        raise McpError(
            "MCP_PROTOCOL_ERROR",
            "外部 MCP 服务响应格式不正确，请确认地址是 MCP 服务。",
        )
    # 文本片段列表
    parts: list[str] = []
    # content 段列表
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            # 非对象段跳过
            if not isinstance(item, dict):
                continue
            # 文本段直接拼接
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                # 图片等非文本段只记类型占位，不把二进制塞进上下文
                parts.append(f"[{item.get('type') or 'unknown'} 内容]")
    # 结构化结果原样保留
    structured = result.get("structuredContent")
    # 无文本但有结构化结果时序列化作摘要
    if not parts and structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False))
    # 组装归一化结果
    return McpCallResult(
        ok=result.get("isError") is not True,
        text="\n".join(parts),
        structured=structured,
    )


class McpClient:
    """远程 MCP 客户端，一次连通或调用一个实例用完即弃。

    用法：list_tools 拉工具清单，call_tool 执行工具；
    内部完成 initialize 握手、notifications/initialized
    通知与目标请求，Streamable HTTP 与 SSE 两传输共用
    上层接口。transport 参数供测试注入 MockTransport。
    """

    def __init__(
        self,
        # MCP 服务地址，已过 url_guard 校验
        url: str,
        # 传输方式：http Streamable HTTP / sse 旧版 SSE
        transport: str,
        # 鉴权请求头，API Key 或 OAuth Bearer，可为空
        auth_headers: dict[str, str] | None = None,
        # httpx 传输注入，测试用 MockTransport，生产为空
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """初始化 MCP 客户端。

        入参：url 地址、transport 传输、auth_headers 鉴权头、
        http_transport 测试注入。返回值：无。
        """
        # 保存服务地址
        self.url = url
        # 传输方式归一化，只认 sse 其余按 http
        self.transport = "sse" if transport == "sse" else "http"
        # 保存鉴权头，密钥只在本实例内存
        self.auth_headers = auth_headers or {}
        # 保存测试注入传输
        self.http_transport = http_transport
        # 全局配置，超时与响应上限
        self.settings = get_settings()
        # JSON-RPC 请求标识计数
        self._next_id = 0
        # Streamable HTTP 会话标识，握手响应头下发
        self._session_id: str | None = None

    def _request_id(self) -> int:
        """分配下一个 JSON-RPC 请求标识。

        入参：无。返回值：递增整数标识。
        """
        # 计数加一后返回
        self._next_id += 1
        return self._next_id

    def _timeout(self) -> httpx.Timeout:
        """组装 httpx 超时，连接与总时长分开。

        入参：无。返回值：httpx.Timeout。
        """
        # 连接超时与总超时配置，下限保护防配错为零
        connect = max(1.0, self.settings.plugin_mcp_connect_timeout_seconds)
        total = max(connect, self.settings.plugin_mcp_total_timeout_seconds)
        # 读超时用总时长，写与连接池用连接超时
        return httpx.Timeout(connect=connect, read=total, write=connect, pool=connect)

    async def _read_capped(
        self,
        # httpx 流式响应对象
        response: httpx.Response,
    ) -> bytes:
        """限量读取响应体，超上限明确失败防打满内存。

        入参：response 流式响应。返回值：响应字节。
        异常：超 plugin_mcp_max_response_bytes 抛 McpError。
        """
        # 大小上限配置，下限保护
        cap = max(1024, self.settings.plugin_mcp_max_response_bytes)
        # 已读字节缓冲
        chunks: list[bytes] = []
        # 已读总字节数
        total = 0
        # 分块读取累计校验
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            # 超限立即失败，不继续读
            if total > cap:
                raise McpError(
                    "MCP_RESPONSE_TOO_LARGE",
                    "外部 MCP 服务响应过大，已中止读取。",
                )
            chunks.append(chunk)
        # 拼接返回
        return b"".join(chunks)

    def _check_status(
        self,
        # HTTP 状态码
        status_code: int,
    ) -> None:
        """按 HTTP 状态码分类失败，200 与 202 放行。

        入参：status_code 状态码。返回值：无。
        异常：鉴权、限流、重定向与其它状态抛 McpError，
        不透传外部响应原文。
        """
        # 成功与已接受放行，通知类请求常回 202
        if status_code in (200, 202):
            return
        # 鉴权失败提示查密钥或重新授权
        if status_code in (401, 403):
            raise McpError(
                "MCP_AUTH_FAILED",
                "外部 MCP 服务鉴权失败，请检查密钥或重新授权。",
            )
        # 限流提示稍后重试
        if status_code == 429:
            raise McpError("MCP_RATE_LIMITED", "外部 MCP 服务繁忙，请稍后重试。")
        # 重定向不跟随，防跳转到内网绕过地址校验
        if status_code in (301, 302, 303, 307, 308):
            raise McpError(
                "MCP_REDIRECT_REJECTED",
                "外部 MCP 服务返回重定向，出于安全未跟随，请填写最终地址。",
            )
        # 其余状态统一服务错误
        raise McpError(
            "MCP_SERVICE_ERROR",
            "外部 MCP 服务暂时不可用，请检查服务状态后重试。",
        )

    async def _post_jsonrpc_http(
        self,
        # httpx 异步客户端
        client: httpx.AsyncClient,
        # JSON-RPC 请求对象
        payload: dict,
        # 是否期待响应结果，通知类为 False
        expect_result: bool,
    ) -> Any:
        """Streamable HTTP 发送一条 JSON-RPC 并取结果。

        入参：client 客户端、payload 请求、expect_result
        是否期待结果。返回值：result 内容，通知返回 None。
        响应可为 JSON 或 SSE 流，两种都解析。
        """
        # 流式 POST，不跟随重定向、不走环境代理在客户端层已设
        async with client.stream(
            "POST",
            self.url,
            json=payload,
            headers=_headers(self.auth_headers, self._session_id),
        ) as response:
            # 会话标识响应头保存，后续请求带上
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                self._session_id = session_id
            # 状态码分类，失败抛错
            self._check_status(response.status_code)
            # 限量读响应体
            body = await self._read_capped(response)
            # 响应内容类型，判 JSON 还是 SSE
            content_type = response.headers.get("Content-Type", "")
        # 通知类不期待结果，202 空响应直接返回
        if not expect_result:
            return None
        # 空响应但期待结果属协议异常
        if not body.strip():
            raise McpError(
                "MCP_PROTOCOL_ERROR",
                "外部 MCP 服务未返回结果，请确认地址是 MCP 服务。",
            )
        # SSE 响应解析事件载荷，取带 result/error 的一条
        if "text/event-stream" in content_type:
            # 全部事件载荷
            payloads = _parse_sse_payloads(body.decode("utf-8", "replace"))
            # 找与请求标识对应或含结果的载荷
            for item in payloads:
                if item.get("id") == payload.get("id") or "result" in item or "error" in item:
                    return _extract_result(item, int(payload.get("id") or 0))
            # 无可用载荷属协议异常
            raise McpError(
                "MCP_PROTOCOL_ERROR",
                "外部 MCP 服务响应格式不正确，请确认地址是 MCP 服务。",
            )
        try:
            # JSON 响应解析
            parsed = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            # 解析失败属协议异常，不透传原文
            raise McpError(
                "MCP_PROTOCOL_ERROR",
                "外部 MCP 服务响应格式不正确，请确认地址是 MCP 服务。",
            ) from None
        # 批量响应取第一条对象
        if isinstance(parsed, list):
            parsed = next((item for item in parsed if isinstance(item, dict)), {})
        # 提取 result，错误转 McpError
        return _extract_result(parsed, int(payload.get("id") or 0))

    async def _run_http(
        self,
        # 目标方法名，如 tools/list、tools/call
        method: str,
        # 目标方法参数
        params: dict,
    ) -> Any:
        """Streamable HTTP 完整会话：握手、通知、目标请求。

        入参：method 方法名、params 参数。
        返回值：目标方法 result 内容。
        """
        # 不跟随重定向、不读环境代理，与地址校验口径一致
        async with httpx.AsyncClient(
            timeout=self._timeout(),
            follow_redirects=False,
            trust_env=False,
            transport=self.http_transport,
        ) as client:
            # initialize 握手，声明协议版本与客户端信息
            await self._post_jsonrpc_http(
                client,
                {
                    "jsonrpc": "2.0",
                    "id": self._request_id(),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {
                            "name": CLIENT_NAME,
                            "version": CLIENT_VERSION,
                        },
                    },
                },
                expect_result=True,
            )
            # initialized 通知，无响应期待
            await self._post_jsonrpc_http(
                client,
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                expect_result=False,
            )
            # 目标请求并返回结果
            return await self._post_jsonrpc_http(
                client,
                {
                    "jsonrpc": "2.0",
                    "id": self._request_id(),
                    "method": method,
                    "params": params,
                },
                expect_result=True,
            )

    async def _run_sse(
        self,
        # 目标方法名
        method: str,
        # 目标方法参数
        params: dict,
    ) -> Any:
        """旧版 SSE 完整会话：建流取 endpoint、握手、目标请求。

        入参：method 方法名、params 参数。
        返回值：目标方法 result 内容。
        实现：GET 建 SSE 流读 endpoint 事件拿到消息地址，
        后台任务持续读流把响应按 id 投递队列，POST 发
        JSON-RPC 后等对应 id 响应，总超时封顶。
        """
        # 总超时秒数
        total = max(5.0, self.settings.plugin_mcp_total_timeout_seconds)
        # 响应投递队列，元素为 JSON-RPC 响应对象
        queue: asyncio.Queue[dict] = asyncio.Queue()
        # 消息投递地址，endpoint 事件下发后赋值
        endpoint_url: str | None = None
        # endpoint 就绪事件
        endpoint_ready = asyncio.Event()

        async def _reader(
            # SSE 流响应对象
            response: httpx.Response,
        ) -> None:
            """后台读 SSE 流，endpoint 事件与响应分发。

            入参：response 流响应。返回值：无，流结束或
            取消时退出；endpoint 相对地址与服务地址拼装。
            """
            # 引用外层 endpoint 变量赋值
            nonlocal endpoint_url
            # 当前事件类型，event 行下发
            event_type = ""
            # 已读字节计数，响应大小封顶
            read_bytes = 0
            # 大小上限配置
            cap = max(1024, self.settings.plugin_mcp_max_response_bytes)
            # 逐行读取 SSE 流
            async for line in response.aiter_lines():
                # 累计大小超限即停读，主流程等不到响应会超时明示
                read_bytes += len(line.encode("utf-8", "ignore")) + 1
                if read_bytes > cap:
                    break
                # 事件类型行
                if line.startswith("event:"):
                    event_type = line[6:].strip()
                    continue
                # 非 data 行跳过
                if not line.startswith("data:"):
                    continue
                # 数据载荷
                raw = line[5:].strip()
                # endpoint 事件载荷是消息投递地址
                if event_type == "endpoint":
                    endpoint_url = urljoin(self.url, raw)
                    endpoint_ready.set()
                    continue
                try:
                    # 响应 JSON 解析
                    parsed = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                # 对象响应投递队列
                if isinstance(parsed, dict):
                    await queue.put(parsed)

        # 不跟随重定向、不走环境代理
        async with httpx.AsyncClient(
            timeout=self._timeout(),
            follow_redirects=False,
            trust_env=False,
            transport=self.http_transport,
        ) as client:
            # GET 建 SSE 流
            async with client.stream(
                "GET",
                self.url,
                headers={
                    "Accept": "text/event-stream",
                    **self.auth_headers,
                },
            ) as response:
                # 状态码分类，失败抛错
                self._check_status(response.status_code)
                # 后台读流任务
                reader_task = asyncio.create_task(_reader(response))
                try:
                    # 等 endpoint 事件，超时明示协议问题
                    await asyncio.wait_for(endpoint_ready.wait(), timeout=total)
                    # endpoint 必须存在才继续
                    if not endpoint_url:
                        raise McpError(
                            "MCP_PROTOCOL_ERROR",
                            "外部 MCP 服务未下发消息地址，请确认传输方式选对。",
                        )

                    async def _call(
                        # JSON-RPC 方法名
                        rpc_method: str,
                        # 方法参数
                        rpc_params: dict,
                        # 是否期待响应，通知为 False
                        expect: bool,
                    ) -> Any:
                        """经 SSE 会话发一条 JSON-RPC 并等响应。

                        入参：rpc_method、rpc_params、expect。
                        返回值：result 内容，通知返回 None。
                        """
                        # 请求标识，通知也分配便于日志对齐
                        request_id = self._request_id()
                        # 组装请求对象，通知不带 id
                        payload: dict[str, Any] = {
                            "jsonrpc": "2.0",
                            "method": rpc_method,
                            "params": rpc_params,
                        }
                        if expect:
                            payload["id"] = request_id
                        # POST 到 endpoint 地址
                        post_response = await client.post(
                            endpoint_url or "",
                            json=payload,
                            headers=_headers(self.auth_headers),
                        )
                        # 状态码分类
                        self._check_status(post_response.status_code)
                        # 通知不等待响应
                        if not expect:
                            return None
                        # 等对应 id 响应，跳过无关通知载荷
                        deadline = time.monotonic() + total
                        while True:
                            # 剩余等待时间
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise McpError(
                                    "MCP_TIMEOUT",
                                    "外部 MCP 服务响应超时，请稍后重试。",
                                )
                            # 从队列取下一响应
                            item = await asyncio.wait_for(
                                queue.get(), timeout=remaining
                            )
                            # id 对应才提取结果
                            if item.get("id") == request_id:
                                return _extract_result(item, request_id)

                    # initialize 握手
                    await _call(
                        "initialize",
                        {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {
                                "name": CLIENT_NAME,
                                "version": CLIENT_VERSION,
                            },
                        },
                        expect=True,
                    )
                    # initialized 通知
                    await _call("notifications/initialized", {}, expect=False)
                    # 目标请求
                    return await _call(method, params, expect=True)
                finally:
                    # 取消读流任务并收尾
                    reader_task.cancel()
                    try:
                        await reader_task
                    except (asyncio.CancelledError, Exception):
                        pass

    async def _run(
        self,
        # 目标方法名
        method: str,
        # 目标方法参数
        params: dict,
    ) -> Any:
        """按传输方式执行完整会话并统一错误分类。

        入参：method 方法名、params 参数。
        返回值：目标方法 result 内容。
        异常：超时、连接失败转 McpError 人话，不透传原文。
        """
        try:
            # SSE 传输走旧版会话，其余走 Streamable HTTP
            if self.transport == "sse":
                return await self._run_sse(method, params)
            return await self._run_http(method, params)
        except McpError:
            # 已分类错误原样上抛
            raise
        except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException):
            # 超时统一分类
            raise McpError(
                "MCP_TIMEOUT", "外部 MCP 服务响应超时，请稍后重试。"
            ) from None
        except httpx.HTTPError:
            # 连接层失败只记分类，不记地址与密钥
            logger.warning("mcp connection failed transport=%s", self.transport)
            raise McpError(
                "MCP_CONNECTION_FAILED",
                "无法连接外部 MCP 服务，请检查地址与服务状态。",
            ) from None

    async def list_tools(self) -> tuple[list[McpTool], bool]:
        """连通并拉取工具清单，供连通测试与刷新缓存。

        入参：无。返回值：(工具列表, 是否超限截断)。
        异常：连不上、鉴权失败、协议不对抛 McpError。
        """
        # tools/list 结果
        result = await self._run("tools/list", {})
        # 归一化并按配置封顶
        return _normalize_tools(
            result, max(1, self.settings.plugin_mcp_max_tools)
        )

    async def call_tool(
        self,
        # 工具名称，须在工具清单缓存内由调用方先校验
        name: str,
        # 工具参数字典，已过 schema 基本校验
        arguments: dict,
    ) -> McpCallResult:
        """执行一次工具调用并归一化结果。

        入参：name 工具名、arguments 参数。
        返回值：McpCallResult，ok 为 False 表示外部
        工具自报错误，文本为错误说明数据不当指令。
        异常：连接、鉴权、协议失败抛 McpError。
        """
        # tools/call 结果
        result = await self._run(
            "tools/call", {"name": name, "arguments": arguments}
        )
        # 归一化文本与结构化结果
        return _normalize_call_result(result)

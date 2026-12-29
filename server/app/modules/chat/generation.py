"""聊天模型流式调用适配层（chat.generation）。

只负责 OpenAI 兼容协议的流式请求、增量解析、超时与错误
归类，不查库、不落事件。地址与 Key 由业务层经模型域内部
接口取得并复检，Key 只进请求头，不进日志、审计与出参。
深度思考按供应商官方参数显式开启或关闭：已知混合思考模型
由 thinking 模块适配字段，params 预留 reasoningModelName
与 providerParams 供切换模型名或覆盖供应商参数，内部推理
增量不作正文。
"""

# asyncio：首字与总时长超时控制
import asyncio
# json：解析供应商 SSE 数据行
import json
# logging：失败日志只记错误码不记 Key 与原始响应
import logging
# time：单调时钟计算截止时间
import time
# dataclasses.dataclass：流式增量结构
from dataclasses import dataclass
# typing.AsyncIterator：流式增量异步迭代类型
from typing import AsyncIterator

# httpx：OpenAI 兼容 HTTP 客户端，与模型连通测试一致
import httpx

# 全局配置读取模型调用超时
from app.core.config import get_settings
# 模型域内部接口：地址拼接
from app.modules.models.service import model_chat_completions_url
# 深度思考供应商参数适配
from app.modules.chat.thinking import thinking_params

# 本模块日志器
logger = logging.getLogger(__name__)

# 企业资料证据段结构标记：context.build_model_messages
# 注入证据时固定以此句开头。生成层只认这一结构标记判
# 断本次调用是否带企业证据，从而收紧单次时限与输出
# 上限；不按问题词面做语义判断，换任何资料领域标记
# 不变。标记文案变更时须同步此处与回归测试
KNOWLEDGE_EVIDENCE_MARKER = "以下为企业资料检索证据"


class ModelCallError(Exception):
    """模型调用失败，携带可展示错误码与人话原因。

    不携带供应商原始响应、内部地址与 Key，避免透传泄露。
    """

    def __init__(
        self,
        # 错误码，如 MODEL_TIMEOUT
        code: str,
        # 可展示人话原因
        message: str,
        # 是否可重新生成或切换模型重试
        retryable: bool = True,
    ) -> None:
        """初始化模型调用错误。

        入参：code 错误码、message 人话原因、retryable 可重试。
        返回值：无。
        """
        # 父类消息用可展示原因
        super().__init__(message)
        # 错误码
        self.code = code
        # 可展示原因
        self.message = message
        # 是否可重试
        self.retryable = retryable


@dataclass
class StreamChunk:
    """供应商流式增量归一化结果。"""

    # 正文增量，推理增量时为空
    text: str = ""
    # 是否内部推理增量，只显示状态不保存正文
    reasoning: bool = False
    # 推理增量原文，仅深度思考时由服务层下发展示，不落库
    reasoning_text: str = ""
    # 供应商用量字典，未返回时为 None
    usage: dict | None = None
    # 是否流结束标记
    done: bool = False


def parse_openai_sse_line(
    # 供应商 SSE 单行文本
    line: str,
) -> StreamChunk | None:
    """解析一行 OpenAI 兼容 SSE 数据。

    入参：line 单行文本。返回值：StreamChunk；空行、注释行
    与无法解析行返回 None；[DONE] 返回 done 增量。
    正文取 choices[0].delta.content，推理取 reasoning_content
    只标记状态不作正文，用量取顶层 usage。
    """
    # 去首尾空格
    stripped = (line or "").strip()
    # 空行与注释行忽略
    if not stripped or stripped.startswith(":"):
        return None
    # 只处理 data 行
    if not stripped.startswith("data:"):
        return None
    # 数据载荷去前缀
    payload = stripped[5:].strip()
    # 流结束标记
    if payload == "[DONE]":
        return StreamChunk(done=True)
    try:
        # 解析 JSON 载荷
        data = json.loads(payload)
    except (ValueError, TypeError):
        # 坏行跳过不中断整流
        return None
    # 非对象载荷忽略
    if not isinstance(data, dict):
        return None
    # 供应商用量，可能只在末帧出现
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
    # choices 列表
    choices = data.get("choices")
    # 无 choices 时只带用量
    if not isinstance(choices, list) or not choices:
        return StreamChunk(usage=usage) if usage else None
    # 第一条 choice
    first = choices[0] if isinstance(choices[0], dict) else {}
    # delta 增量对象，非流式形态回落 message
    delta = first.get("delta")
    if not isinstance(delta, dict):
        delta = first.get("message") if isinstance(first.get("message"), dict) else {}
    # 正文增量，只认字符串
    content = delta.get("content")
    text = content if isinstance(content, str) else ""
    # 推理增量单独保存，不混入正文
    reasoning_content = delta.get("reasoning_content")
    reasoning_text = reasoning_content if isinstance(reasoning_content, str) else ""
    reasoning = bool(reasoning_text)
    # 组装归一化增量
    return StreamChunk(
        text=text, reasoning=reasoning, reasoning_text=reasoning_text, usage=usage
    )


def is_knowledge_evidence_prompt(
    # OpenAI 兼容消息列表，content 可为文本或多模态段列表
    messages: list[dict],
) -> bool:
    """判断消息是否带企业资料证据段。

    入参：messages 消息列表。返回值：任一消息文本含证据
    段结构标记时 True。只查结构标记不判问题语义：证据
    是否相关由检索层分数裁决，本函数只决定生成预算口
    径。历史轮次里用户粘贴的同名文字也会命中，代价只
    是该次调用预算收紧，不改变回答路线与内容口径。
    """
    # 逐条消息查文本段，形态异常按无标记处理不抛错
    for item in messages or []:
        # 消息内容：字符串或多模态段列表
        content = item.get("content") if isinstance(item, dict) else None
        # 纯文本内容直接查标记
        if isinstance(content, str):
            if KNOWLEDGE_EVIDENCE_MARKER in content:
                return True
        # 多模态段列表逐段查文本段，图片段跳过
        elif isinstance(content, list):
            for part in content:
                # 段文本：只认 dict 段的 text 字符串字段
                text = part.get("text") if isinstance(part, dict) else None
                if isinstance(text, str) and \
                        KNOWLEDGE_EVIDENCE_MARKER in text:
                    return True
    # 无任一消息带标记：普通聊天、附件或联网口径
    return False


def effective_total_timeout(
    # 全局配置，读单次上限与知识问答上限
    settings: object,
    # 调用方传入的整条生成剩余预算秒数，None 表示未传
    timeout_seconds: float | None,
    # 本次是否带企业资料证据段
    knowledge_prompt: bool,
) -> float:
    """计算本次模型调用实际可用秒数。

    入参：settings 配置、timeout_seconds 整条生成剩余预
    算或 None、knowledge_prompt 是否证据问答。返回值：
    可用秒数，下限 0.1 秒防零超时硬发。口径：单次调用
    上限与剩余预算取小；证据问答再与知识问答上限取
    小，沾边证据的应拒答问题不耗满整条总预算，提前落
    终态并给可选重生成留预算。配置缺字段时按不收紧处
    理，兼容旧配置对象。
    """
    # 单次调用上限：配置缺失或非法时退回 300 秒
    total_timeout = max(
        0.1,
        float(getattr(settings, "chat_model_total_timeout_seconds", 300.0) or 300.0),
    )
    # 整条生成剩余预算：传入时取小，多次调用不突破总限
    if timeout_seconds is not None:
        total_timeout = min(total_timeout, max(0.1, timeout_seconds))
    # 证据问答收紧：配置为正数才生效，0 或负数表示关闭
    if knowledge_prompt:
        # 知识问答单次上限秒数，旧配置无此字段为 0 不收紧
        knowledge_cap = float(
            getattr(
                settings,
                "chat_knowledge_generation_timeout_seconds",
                0.0,
            ) or 0.0
        )
        if knowledge_cap > 0:
            total_timeout = min(total_timeout, max(0.1, knowledge_cap))
    # 返回实际可用秒数
    return total_timeout


def _payload(
    # 模型配置行，含 model_name 与 params
    model: object,
    # OpenAI 兼容消息列表
    messages: list[dict],
    # 是否真实启用深度思考
    deep_thinking: bool,
    # 全局配置，证据问答输出上限与重复惩罚来源；None 时
    # 只组装基础请求体（连通测试等不收紧场景）
    settings: object | None = None,
) -> dict:
    """组装模型请求体。

    入参：model 模型行、messages 消息、deep_thinking 深度思考、
    settings 配置或 None。返回值：请求体字典。深度思考时优先
    params.reasoningModelName 切换推理模型名；已知混合思考模型
    显式传开启或关闭参数，params.providerParams 可覆盖供应商
    参数，但不得覆盖 model、messages、stream。带企业证据段且
    配置给出正数时加 max_tokens 输出上限与 frequency_penalty
    重复惩罚，防小模型复读证据原文耗满总时限；普通聊天不加，
    长文写作不受影响。
    """
    # 模型参数 JSON，形态异常按空处理
    params = getattr(model, "params", None)
    params = params if isinstance(params, dict) else {}
    # 实际调用模型名，默认配置模型名
    model_name = str(getattr(model, "model_name", "") or "")
    # 深度思考预留推理模型名
    if deep_thinking:
        # 推理模型名只认非空字符串
        reasoning_name = params.get("reasoningModelName")
        if isinstance(reasoning_name, str) and reasoning_name.strip():
            model_name = reasoning_name.strip()
    # 基础请求体，流式并请求末帧用量
    payload: dict = {
        "model": model_name,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    # 深度思考供应商参数合并，开启与关闭都显式传已知字段，
    # 避免模型默认开启思考时界面关闭却仍在深度思考
    for key, value in thinking_params(model_name, params, deep_thinking).items():
        if key not in ("model", "messages", "stream", "api_key"):
            payload[str(key)] = value
    # 证据问答输出收紧：只对带证据段的调用加输出上限与
    # 重复惩罚。模型 params 已显式给出同名字段时尊重模
    # 型级配置，不覆盖管理员为该模型定的口径
    if settings is not None and is_knowledge_evidence_prompt(messages):
        # 输出 token 上限：配置为正整数才传，0 表示关闭
        max_output_tokens = int(
            getattr(settings, "chat_knowledge_max_output_tokens", 0) or 0
        )
        if max_output_tokens > 0 and "max_tokens" not in payload:
            payload["max_tokens"] = max_output_tokens
        # 重复惩罚：钳制到 OpenAI 兼容取值范围，0 不传
        frequency_penalty = float(
            getattr(settings, "chat_knowledge_frequency_penalty", 0.0) or 0.0
        )
        frequency_penalty = max(-2.0, min(2.0, frequency_penalty))
        if frequency_penalty != 0.0 and \
                "frequency_penalty" not in payload:
            payload["frequency_penalty"] = frequency_penalty
    # 返回请求体
    return payload


async def stream_model(
    # 模型配置行，含 base_url、model_name、params
    model: object,
    # 复检后的归一化服务地址
    validated_base_url: str,
    # 解密后的 Key 明文，无 Key 模型为 None，只进请求头
    api_key: str | None,
    # OpenAI 兼容消息列表
    messages: list[dict],
    # 是否真实启用深度思考
    deep_thinking: bool,
    # 本次调用可用秒数（单条消息总预算剩余），None 时
    # 只受配置单次总时长约束；传入时取两者较小值
    timeout_seconds: float | None = None,
) -> AsyncIterator[StreamChunk]:
    """流式调用 OpenAI 兼容模型并逐增量产出。

    入参：model 模型行、validated_base_url 复检地址、
    api_key Key 明文或 None、messages 消息、deep_thinking
    深度思考、timeout_seconds 本次调用可用秒数或 None。
    产出：StreamChunk 增量序列。
    异常：超时、连接失败与供应商错误抛 ModelCallError，
    只给错误码与人话，不透传原始响应。停止由调用方取消
    本异步生成器实现，httpx 连接随取消关闭。
    """
    # 全局配置
    settings = get_settings()
    # 连接超时秒数
    connect_timeout = max(1, settings.chat_model_connect_timeout_seconds)
    # 首字超时秒数
    first_token_timeout = max(1, settings.chat_model_first_token_timeout_seconds)
    # 本次是否带企业证据段：决定时限与输出收紧口径
    knowledge_prompt = is_knowledge_evidence_prompt(messages)
    # 总时长上限秒数：单次上限、整条生成剩余预算与证
    # 据问答上限取最小值，多次调用叠加不突破总预算，
    # 沾边证据的应拒答问题不耗满整条预算才落终态
    total_timeout = effective_total_timeout(
        settings, timeout_seconds, knowledge_prompt
    )
    # 首字超时不得超过本次总时长，避免预算已收紧时首
    # 字等待仍按旧上限拖长整条链路
    first_token_timeout = min(first_token_timeout, total_timeout)
    # 完整对话接口地址，与连通测试同一拼接规则
    url = model_chat_completions_url(validated_base_url)
    # 请求头：JSON 固定，有 Key 才带 Bearer
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 请求体：传配置供证据问答加输出上限与重复惩罚
    payload = _payload(model, messages, deep_thinking, settings)
    # httpx 超时：连接、读、写、连接池分开设置
    timeout = httpx.Timeout(
        connect=connect_timeout,
        read=total_timeout,
        write=connect_timeout,
        pool=connect_timeout,
    )
    # 开始单调时间
    started_at = time.monotonic()
    # 是否已收到首个增量
    received_first = False
    try:
        # 不跟随重定向、不读环境代理，与连通测试一致防 SSRF 绕过
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            # 流式 POST，响应体逐行读取
            async with client.stream(
                "POST", url, json=payload, headers=headers
            ) as response:
                # 非 200 按状态码归类，不透传原始响应
                if response.status_code != 200:
                    # 读取并丢弃响应体释放连接，不记录内容
                    await response.aread()
                    # 鉴权失败单独提示查 Key
                    if response.status_code in (401, 403):
                        raise ModelCallError(
                            "MODEL_AUTH_FAILED",
                            "模型鉴权失败，请管理员检查模型 Key 配置。",
                            retryable=False,
                        )
                    # 限流提示稍后重试
                    if response.status_code == 429:
                        raise ModelCallError(
                            "MODEL_RATE_LIMITED",
                            "模型服务繁忙，请稍后重新生成。",
                            retryable=True,
                        )
                    # 其余状态统一模型服务错误
                    raise ModelCallError(
                        "MODEL_SERVICE_ERROR",
                        "模型服务暂时不可用，请稍后重新生成或切换模型。",
                        retryable=True,
                    )
                # 逐行迭代器
                line_iterator = response.aiter_lines().__aiter__()
                # 逐行读取直至结束
                while True:
                    # 已用时长
                    elapsed = time.monotonic() - started_at
                    # 总时长超限明确失败
                    if elapsed > total_timeout:
                        raise ModelCallError(
                            "MODEL_TIMEOUT",
                            "模型生成超时，请重新生成或切换模型。",
                            retryable=True,
                        )
                    # 本行等待上限：首字前用首字剩余（空行与
                    # 心跳行不重置首字计时，防供应商持续发空
                    # 行把首字等待无限续期），之后用总时长剩余
                    wait_seconds = (
                        min(
                            first_token_timeout - elapsed,
                            total_timeout - elapsed,
                        )
                        if not received_first
                        else total_timeout - elapsed
                    )
                    try:
                        # 等待下一行，超时抛 TimeoutError
                        line = await asyncio.wait_for(
                            line_iterator.__anext__(),
                            timeout=max(0.1, wait_seconds),
                        )
                    except StopAsyncIteration:
                        # 供应商正常结束流
                        break
                    except (TimeoutError, asyncio.TimeoutError):
                        # 首字或总时长超时统一归类
                        raise ModelCallError(
                            "MODEL_TIMEOUT",
                            "模型响应超时，请重新生成或切换模型。",
                            retryable=True,
                        )
                    # 解析本行增量
                    chunk = parse_openai_sse_line(line)
                    # 空行与坏行跳过
                    if chunk is None:
                        continue
                    # 收到有效增量标记首字到达
                    received_first = True
                    # 产出增量给业务层落库与转发
                    yield chunk
                    # 结束标记后停止读取
                    if chunk.done:
                        break
    except ModelCallError:
        # 已归类错误原样上抛
        raise
    except asyncio.CancelledError:
        # 停止生成取消原样上抛，由业务层落 stopped 终态
        raise
    except httpx.TimeoutException:
        # httpx 层超时归类
        raise ModelCallError(
            "MODEL_TIMEOUT", "模型响应超时，请重新生成或切换模型。", True
        )
    except httpx.HTTPError:
        # 连接层失败只记错误码，不记地址与 Key
        logger.warning("chat model connection failed")
        raise ModelCallError(
            "MODEL_CONNECTION_FAILED",
            "无法连接模型服务，请稍后重新生成或切换模型。",
            True,
        )


async def collect_model_text(
    # 模型配置行
    model: object,
    # 复检后的归一化服务地址
    validated_base_url: str,
    # 解密后的 Key 明文或 None
    api_key: str | None,
    # OpenAI 兼容消息列表
    messages: list[dict],
    # 本次调用可用秒数（单条消息总预算剩余），None 时
    # 只受配置单次总时长约束
    timeout_seconds: float | None = None,
) -> tuple[str, dict | None]:
    """非流式收集模型完整文本，供上下文摘要生成。

    入参：model 模型行、validated_base_url 地址、api_key
    Key、messages 消息、timeout_seconds 本次可用秒数或
    None。返回值：(完整文本, 供应商用量或 None)。
    异常：同 stream_model 抛 ModelCallError。
    """
    # 文本片段列表
    parts: list[str] = []
    # 供应商用量
    usage: dict | None = None
    # 复用流式调用收集，避免第二套协议解析
    async for chunk in stream_model(
        model, validated_base_url, api_key, messages,
        deep_thinking=False, timeout_seconds=timeout_seconds,
    ):
        # 正文片段收集
        if chunk.text:
            parts.append(chunk.text)
        # 用量末帧覆盖
        if chunk.usage:
            usage = chunk.usage
    # 返回完整文本与用量
    return "".join(parts), usage


@dataclass
class ToolCallRequest:
    """模型选出的单次工具调用请求归一化结构。"""

    # 模型侧调用标识，回填 tool 消息时对应
    call_id: str
    # 工具函数名，编排层映射回插件工具或技能
    name: str
    # 调用参数字典，已 JSON 解析
    arguments: dict


@dataclass
class ToolCallTurn:
    """模型一轮工具选择结果：正文或工具调用二选一。"""

    # 模型正文，无工具调用时为最终回答
    text: str = ""
    # 工具调用列表，非空表示需执行后回填再问模型
    tool_calls: list[ToolCallRequest] = None  # type: ignore[assignment]
    # 供应商用量，未返回时为 None
    usage: dict | None = None

    def __post_init__(self) -> None:
        """初始化后归一化工具调用列表默认值。

        入参：无。返回值：无。
        """
        # None 归一化为空列表，调用方无需判空
        if self.tool_calls is None:
            self.tool_calls = []


async def collect_tool_calls(
    # 模型配置行
    model: object,
    # 复检后的归一化服务地址
    validated_base_url: str,
    # 解密后的 Key 明文或 None，只进请求头
    api_key: str | None,
    # OpenAI 兼容消息列表，含历史 tool 回填
    messages: list[dict],
    # OpenAI tools 定义列表
    tools: list[dict],
    # 工具选择策略：auto 自选，required 必须调用
    tool_choice: str = "auto",
    # 本次调用可用秒数（单条消息总预算剩余），None 时
    # 只受配置单次总时长约束
    timeout_seconds: float | None = None,
) -> ToolCallTurn:
    """非流式调用模型做工具选择，原生 tool calling。

    入参：model、validated_base_url、api_key、messages、
    tools。返回值：ToolCallTurn，正文或工具调用。
    异常：模型不支持 tools 参数时抛
    TOOL_CALLING_UNSUPPORTED 供编排层回落结构化 JSON
    选工具；其余失败同 stream_model 分类。
    """
    # 全局配置与超时
    settings = get_settings()
    connect_timeout = max(1, settings.chat_model_connect_timeout_seconds)
    # 总时长取单次上限、整条生成剩余预算与证据问答上
    # 限最小值，与流式调用同口径，组合路线不绕过收紧
    total_timeout = effective_total_timeout(
        settings, timeout_seconds,
        is_knowledge_evidence_prompt(messages),
    )
    # 对话接口地址
    url = model_chat_completions_url(validated_base_url)
    # 请求头
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 请求体：非流式带 tools，深度思考关闭保选择稳定；
    # 传配置供证据问答加输出上限与重复惩罚
    payload = _payload(model, messages, deep_thinking=False, settings=settings)
    payload["stream"] = False
    payload.pop("stream_options", None)
    payload["tools"] = tools
    payload["tool_choice"] = tool_choice
    # 超时设置
    timeout = httpx.Timeout(
        connect=connect_timeout, read=total_timeout,
        write=connect_timeout, pool=connect_timeout,
    )
    try:
        # 不跟随重定向、不读环境代理
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise ModelCallError(
            "MODEL_TIMEOUT", "模型响应超时，请重新生成或切换模型。", True
        ) from None
    except httpx.HTTPError:
        logger.warning("chat model tool call connection failed")
        raise ModelCallError(
            "MODEL_CONNECTION_FAILED",
            "无法连接模型服务，请稍后重新生成或切换模型。", True,
        ) from None
    # 非 200 分类，400 多为不支持 tools 参数
    if response.status_code != 200:
        if response.status_code == 400:
            raise ModelCallError(
                "TOOL_CALLING_UNSUPPORTED",
                "当前模型不支持原生工具调用。", retryable=False,
            )
        if response.status_code in (401, 403):
            raise ModelCallError(
                "MODEL_AUTH_FAILED",
                "模型鉴权失败，请管理员检查模型 Key 配置。",
                retryable=False,
            )
        if response.status_code == 429:
            raise ModelCallError(
                "MODEL_RATE_LIMITED", "模型服务繁忙，请稍后重新生成。", True
            )
        raise ModelCallError(
            "MODEL_SERVICE_ERROR",
            "模型服务暂时不可用，请稍后重新生成或切换模型。", True,
        )
    # 解析响应 JSON
    try:
        data = response.json()
    except ValueError:
        raise ModelCallError(
            "MODEL_SERVICE_ERROR", "模型响应无法解析，请重新生成。", True
        ) from None
    # 取首个 choice 消息
    choices = data.get("choices") if isinstance(data, dict) else None
    message = {}
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict) and isinstance(first.get("message"), dict):
            message = first["message"]
    # 工具调用归一化
    tool_calls: list[ToolCallRequest] = []
    raw_calls = message.get("tool_calls")
    if isinstance(raw_calls, list):
        for index, raw in enumerate(raw_calls):
            if not isinstance(raw, dict):
                continue
            function = raw.get("function")
            if not isinstance(function, dict) or not function.get("name"):
                continue
            # 参数 JSON 字符串解析，失败按空对象交校验层报错
            arguments: dict = {}
            raw_arguments = function.get("arguments")
            if isinstance(raw_arguments, dict):
                arguments = raw_arguments
            elif isinstance(raw_arguments, str) and raw_arguments.strip():
                try:
                    parsed = json.loads(raw_arguments)
                    arguments = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    arguments = {}
            tool_calls.append(
                ToolCallRequest(
                    call_id=str(raw.get("id") or f"call_{index}"),
                    name=str(function["name"]),
                    arguments=arguments,
                )
            )
    # 返回一轮结果
    return ToolCallTurn(
        text=str(message.get("content") or ""),
        tool_calls=tool_calls,
        usage=data.get("usage") if isinstance(data, dict) else None,
    )


def parse_json_tool_selection(
    # 模型结构化 JSON 回落输出文本
    text: str,
) -> ToolCallTurn:
    """解析结构化 JSON 选工具回落输出。

    入参：text 模型文本，期望 {"tool": 名称或 null,
    "arguments": {...}, "answer": 正文}。
    返回值：ToolCallTurn。解析失败按纯正文处理，
    不冒充已选工具。内部接口：编排层回落路径调用。
    """
    # 提取首个 JSON 对象片段，容忍代码围栏
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return ToolCallTurn(text=text or "")
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except ValueError:
        # 模型 JSON 常因 answer 内未转义引号/换行不合法，
        # 原样返回会把 {"tool": null...} 泄漏给用户；
        # 提取 answer 字段后正文，剥掉 JSON 外壳
        marker = cleaned.find('"answer"')
        if marker >= 0:
            colon = cleaned.find(":", marker)
            quote = cleaned.find('"', colon + 1) if colon >= 0 else -1
            if quote >= 0:
                body = cleaned[quote + 1:].rstrip()
                if body.endswith("}"):
                    body = body[:-1].rstrip()
                if body.endswith('"'):
                    body = body[:-1]
                return ToolCallTurn(text=body.replace("\\n", "\n"))
        return ToolCallTurn(text=text or "")
    if not isinstance(parsed, dict):
        return ToolCallTurn(text=text or "")
    # 工具名为空表示直接回答
    tool_name = parsed.get("tool")
    if not tool_name or not isinstance(tool_name, str):
        return ToolCallTurn(text=str(parsed.get("answer") or text or ""))
    # 参数字典归一化
    arguments = parsed.get("arguments")
    return ToolCallTurn(
        text=str(parsed.get("answer") or ""),
        tool_calls=[
            ToolCallRequest(
                call_id="call_json_0",
                name=tool_name,
                arguments=arguments if isinstance(arguments, dict) else {},
            )
        ],
    )

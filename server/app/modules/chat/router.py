"""聊天任务域接口层（chat）。

对应契约 docs/api/paths/chat.yaml 第一版 14 接口加语音转写：
会话列表、新建、详情、重命名、删除、本人只读上下文摘要、
消息游标历史、发送、SSE 流、停止、重新生成、修改问题、
评分、附件上传、语音转写（点击录音追加回填）、
分享创建/列表/撤销/查看、对话导出（Markdown/PDF/DOCX）。
动态推荐后续实现，本层不挂对应路由。
分享查看是本域唯一可匿名接口：public 无需登录，internal
在业务层经可选 Authorization 头复用账号域校验判权。
接口层只做参数与响应转换，业务在 service；成功直接返回数据，
出错抛 ApiError 走统一 Error；本人隔离，非本人统一 404。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、文件、请求头、查询参数、请求与响应
from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
)
# FastAPI 流式响应，SSE 使用
from fastapi.responses import StreamingResponse
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 账号域用户模型，当前用户类型
from app.modules.auth.models import User
# 账号域当前用户依赖，校验 access 令牌与账号状态
from app.modules.auth.router import get_current_user
# 本域业务层
from app.modules.chat import service
# 语音转写业务层：内存转发公司指定 asr 模型，录音不落盘
from app.modules.chat import voice
# 分享导出业务层：快照、令牌哈希、判权、审计与三格式渲染
from app.modules.chat import share_export
# 本域出入参模型
from app.modules.chat.schemas import (
    ChatAttachmentOut,
    ContextSummaryDetailOut,
    ConversationListOut,
    ConversationOut,
    CreateConversationIn,
    CreateShareIn,
    MessageListOut,
    MessageOut,
    RatingIn,
    RegenerateMessageIn,
    RegenerateMessageOut,
    RenameConversationIn,
    SendMessageIn,
    SendMessageOut,
    ToolConfirmationDecisionIn,
    ShareListOut,
    ShareOut,
    ShareViewOut,
    VoiceTranscriptionOut,
)

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()


def _client_ip(
    # 当前 HTTP 请求对象
    request: Request,
) -> str | None:
    """取请求来源 IP，供审计记录。

    入参：request 请求对象。返回值：客户端 IP 或 None。
    """
    # 反向代理场景优先取 X-Forwarded-For 首段
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    # 直连场景取连接对端地址
    return request.client.host if request.client else None


# 当前登录用户依赖别名
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]


@router.get(
    "/conversations",
    response_model=ConversationListOut,
    response_model_exclude_none=True,
)
async def list_conversations(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 会话类型筛选 chat/task
    kind: str | None = Query(default=None),
    # 标题关键词
    keyword: str | None = Query(default=None, max_length=100),
    # 页码，从 1 开始
    page: int = Query(default=1, ge=1),
    # 每页条数，五档之一
    pageSize: int = Query(default=10),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ConversationListOut:
    """本人会话列表，页码分页按最近消息倒序。

    入参：session 会话、current 当前用户、request 请求、
    kind 类型、keyword 关键词、page 页码、pageSize 每页条数、
    platform 来源端。返回值：ConversationListOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询
    return await service.list_conversations(
        session, user, kind, keyword, page, pageSize,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/conversations",
    response_model=ConversationOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def create_conversation(
    # 请求体：类型与可选标题
    body: CreateConversationIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ConversationOut:
    """新建聊天或任务会话，返回 201。

    入参：body 入参、session 会话、current 当前用户、
    request 请求、platform 来源端。返回值：ConversationOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层新建
    return await service.create_conversation(
        session, user, body, platform or "desktop", _client_ip(request)
    )


@router.get(
    "/conversations/{conversationId}",
    response_model=ConversationOut,
    response_model_exclude_none=True,
)
async def get_conversation(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ConversationOut:
    """本人会话详情，非本人统一 404。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：ConversationOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询
    return await service.get_conversation(
        session, user, conversationId,
        platform or "desktop", _client_ip(request),
    )


@router.patch(
    "/conversations/{conversationId}",
    response_model=ConversationOut,
    response_model_exclude_none=True,
)
async def rename_conversation(
    # 会话标识路径参数
    conversationId: str,
    # 请求体：新标题
    body: RenameConversationIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ConversationOut:
    """重命名本人会话。

    入参：conversationId 会话标识、body 新标题、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：ConversationOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层重命名
    return await service.rename_conversation(
        session, user, conversationId, body,
        platform or "desktop", _client_ip(request),
    )


@router.delete("/conversations/{conversationId}", status_code=204)
async def delete_conversation(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """逻辑删除本人会话，返回 204 无响应体。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：204 Response。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层删除
    await service.delete_conversation(
        session, user, conversationId,
        platform or "desktop", _client_ip(request),
    )
    # 204 无响应体
    return Response(status_code=204)


@router.get(
    "/conversations/{conversationId}/context-summary",
    response_model=ContextSummaryDetailOut,
    response_model_exclude_none=True,
)
async def get_context_summary(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ContextSummaryDetailOut:
    """本人只读查看上下文摘要正文，他人统一 404。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：ContextSummaryDetailOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询
    return await service.get_context_summary(
        session, user, conversationId,
        platform or "desktop", _client_ip(request),
    )


@router.get(
    "/conversations/{conversationId}/messages",
    response_model=MessageListOut,
    response_model_exclude_none=True,
)
async def list_messages(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 游标，首次不传取最新一页
    cursor: str | None = Query(default=None),
    # 每页条数，1 到 200 默认 50
    limit: int = Query(default=50, ge=1, le=200),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> MessageListOut:
    """本人会话消息游标历史，页内正序只含当前分支。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、cursor 游标、
    limit 条数、platform 来源端。返回值：MessageListOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询
    return await service.list_messages(
        session, user, conversationId, cursor, limit,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/conversations/{conversationId}/messages",
    response_model=SendMessageOut,
    response_model_exclude_none=True,
    status_code=202,
)
async def send_message(
    # 会话标识路径参数
    conversationId: str,
    # 请求体：问题、模型、幂等键与发送选项
    body: SendMessageIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> SendMessageOut:
    """发送消息，返回 202 与已落库问答。

    入参：conversationId 会话标识、body 发送入参、
    session 会话、current 当前用户、request 请求、
    platform 来源端。返回值：SendMessageOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层发送
    return await service.send_message(
        session, user, conversationId, body,
        platform or "desktop", _client_ip(request),
    )


@router.get("/messages/{messageId}/stream")
async def stream_message(
    # 回答消息标识路径参数
    messageId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
    # 断点续推事件序号请求头
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """订阅回答 SSE 流，Last-Event-ID 断点续推。

    入参：messageId 回答标识、session 会话、current 当前用户、
    request 请求、platform 来源端、last_event_id 已收到序号。
    返回值：text/event-stream 流式响应；非本人响应头前 404。
    """
    # 解包当前用户
    user, _device_id = current
    # 来源 IP
    ip = _client_ip(request)
    # 响应头前先判权，404 走统一 Error
    await service.validate_stream_access(
        session, user, messageId, platform or "desktop", ip
    )
    # 解析已收到序号，非法按 0 从头补发
    try:
        parsed_last_event_id = max(0, int(last_event_id or 0))
    except ValueError:
        parsed_last_event_id = 0
    # 事件流生成器
    event_stream = service.stream_message_events(
        session, user, messageId, parsed_last_event_id,
        platform or "desktop", ip,
    )
    # SSE 响应，禁缓存与代理缓冲
    return StreamingResponse(
        event_stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post(
    "/messages/{messageId}/stop",
    response_model=MessageOut,
    response_model_exclude_none=True,
)
async def stop_message(
    # 回答消息标识路径参数
    messageId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> MessageOut:
    """停止生成，幂等返回当前消息。

    入参：messageId 回答标识、session 会话、current 当前用户、
    request 请求、platform 来源端。返回值：MessageOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层停止
    return await service.stop_message(
        session, user, messageId, platform or "desktop", _client_ip(request)
    )


@router.post(
    "/messages/{messageId}/regenerate",
    response_model=RegenerateMessageOut,
    response_model_exclude_none=True,
    status_code=202,
)
async def regenerate_message(
    # 原回答消息标识路径参数
    messageId: str,
    # 请求体：幂等键与可选覆盖选项
    body: RegenerateMessageIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> RegenerateMessageOut:
    """重新生成终态回答，返回 202 与新回答。

    入参：messageId 原回答标识、body 入参、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：RegenerateMessageOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层重新生成
    return await service.regenerate_message(
        session, user, messageId, body,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/messages/{messageId}/edit",
    response_model=SendMessageOut,
    response_model_exclude_none=True,
    status_code=202,
)
async def edit_message(
    # 原用户消息标识路径参数
    messageId: str,
    # 请求体：修改后问题与发送选项
    body: SendMessageIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> SendMessageOut:
    """修改用户问题再发，返回 202 与新问答。

    入参：messageId 原提问标识、body 入参、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：SendMessageOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层修改
    return await service.edit_message(
        session, user, messageId, body,
        platform or "desktop", _client_ip(request),
    )


@router.put(
    "/messages/{messageId}/rating",
    response_model=MessageOut,
    response_model_exclude_none=True,
)
async def rate_message(
    # 回答消息标识路径参数
    messageId: str,
    # 请求体：0 到 10 分与可选反馈
    body: RatingIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> MessageOut:
    """给回答评分，低分进复盘。

    入参：messageId 回答标识、body 评分入参、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：更新后 MessageOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层评分
    return await service.rate_message(
        session, user, messageId, body,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/chat/attachments",
    response_model=ChatAttachmentOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def upload_attachment(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 上传文件，multipart 字段名 file
    file: UploadFile = File(...),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ChatAttachmentOut:
    """上传单个聊天附件，先上传后绑定返回 201。

    入参：session 会话、current 当前用户、request 请求、
    file 上传文件、platform 来源端。
    返回值：ChatAttachmentOut，未绑定 24 小时过期。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层上传
    return await service.upload_attachment(
        session, user, file, file.filename, file.content_type,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/voice/transcriptions",
    response_model=VoiceTranscriptionOut,
    response_model_exclude_none=True,
)
async def transcribe_voice(
    # 数据库会话，取 asr 模型登记
    session: DbSession,
    # 当前登录用户，未登录 401
    current: CurrentUser,
    # 上传录音文件，multipart 字段名 file
    file: UploadFile = File(...),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> VoiceTranscriptionOut:
    """语音转写：点击录音后上传，文本追加回填输入框。

    入参：session 会话、current 当前用户、file 录音、
    platform 来源端。返回值：VoiceTranscriptionOut。
    说明：单次上限 120 秒、语言自动识别；录音内存转发
    公司指定 asr 模型不落盘；未开通、超时、不可用均明示，
    不自动改走在线模型。platform 本接口只记来源不落库。
    """
    # 解包当前用户，登录鉴权已由依赖完成
    user, _device_id = current
    # 来源端参数保留与全域接口一致，本接口不落库不用
    _ = platform
    # 业务层校验格式大小并内存转发转写
    return await voice.transcribe_voice(session, user, file)


@router.post(
    "/conversations/{conversationId}/shares",
    response_model=ShareOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def create_share(
    # 会话标识路径参数
    conversationId: str,
    # 请求体：可见范围与可选有效期天数
    body: CreateShareIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ShareOut:
    """创建分享链接，冻结创建时刻快照返回 201 与完整链接。

    入参：conversationId 会话标识、body 可见范围与有效期、
    session 会话、current 当前用户、request 请求、
    platform 来源端。返回值：ShareOut，url 仅本次出现。
    说明：internal 打开须登录、public 无需登录；管理员
    关闭公开分享时创建 public 返回 403。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层创建并记审计
    return await share_export.create_share(
        session, user, conversationId, body,
        platform or "desktop", _client_ip(request),
    )


@router.get(
    "/conversations/{conversationId}/shares",
    response_model=ShareListOut,
    response_model_exclude_none=True,
)
async def list_shares(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ShareListOut:
    """本会话分享列表，含已过期与已撤销状态。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：ShareListOut；条目不含 url，库里只有令牌哈希。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询
    return await share_export.list_shares(
        session, user, conversationId,
        platform or "desktop", _client_ip(request),
    )


@router.delete("/shares/{shareId}", status_code=204)
async def revoke_share(
    # 分享标识路径参数
    shareId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """撤销分享链接，立即失效返回 204，重复撤销幂等。

    入参：shareId 分享标识、session 会话、current 当前用户、
    request 请求、platform 来源端。返回值：204 Response。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层撤销并记审计
    await share_export.revoke_share(
        session, user, shareId, platform or "desktop", _client_ip(request)
    )
    # 204 无响应体
    return Response(status_code=204)


@router.get(
    "/shares/view/{shareToken}",
    response_model=ShareViewOut,
    response_model_exclude_none=True,
)
async def view_share(
    # 分享链接令牌路径参数
    shareToken: str,
    # 数据库会话
    session: DbSession,
    # 当前请求，鉴权适配与取 IP 用
    request: Request,
    # 来源端请求头，分享页默认网页端
    platform: ClientPlatform = None,
    # 可选登录授权头：public 可不带，internal 必须带
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> ShareViewOut:
    """打开分享链接查看对话快照，本域唯一可匿名接口。

    入参：shareToken 链接令牌、session 会话、request 请求、
    platform 来源端、authorization 可选授权头。
    返回值：ShareViewOut 创建时刻快照。
    说明：不挂强制登录依赖，业务层先按令牌哈希定位分享，
    internal 再经授权头复用账号域 get_current_user 校验，
    未登录或登录无效返回 401；过期、撤销、不存在统一 404。
    """
    # 业务层判权、计数与审计
    return await share_export.view_share(
        session, shareToken, authorization, request,
        platform, _client_ip(request),
    )


@router.get("/conversations/{conversationId}/export")
async def export_conversation(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求
    request: Request,
    # 导出格式查询参数，缺省 markdown
    format: str = Query(default="markdown"),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """导出本人对话文件，Markdown、PDF、DOCX 三种格式。

    入参：conversationId 会话标识、session 会话、
    current 当前用户、request 请求、format 导出格式、
    platform 来源端。返回值：附件下载 Response，
    文件名取会话标题清洗后拼扩展名，中文名走 RFC 5987。
    说明：导出前重新判权本人会话，导出动作记审计。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层判权、渲染并记审计
    content, media_type, filename = await share_export.export_conversation(
        session, user, conversationId, format,
        platform or "desktop", _client_ip(request),
    )
    # 附件下载响应，中文文件名编码进响应头
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": share_export.content_disposition(filename),
        },
    )


@router.post(
    "/messages/{message_id}/tool-confirmations/{confirmation_id}",
    response_model=MessageOut,
    response_model_exclude_none=True,
)
async def decide_tool_confirmation(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 待确认回答消息标识
    message_id: str,
    # 待确认调用标识
    confirmation_id: str,
    # 确认决定入参
    body: ToolConfirmationDecisionIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> MessageOut:
    """高风险工具逐次确认，确认后执行并返回更新回答。

    入参：session、current、message_id、confirmation_id、
    body、request、platform。返回值：MessageOut。
    与 confirmationOptionId 回落二选一防重复执行。
    """
    user, _device_id = current
    return await service.decide_tool_confirmation(
        session, user, message_id, confirmation_id, body.approved,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/messages/{message_id}/local-confirmation",
    response_model=MessageOut,
    response_model_exclude_none=True,
)
async def decide_local_confirmation(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 待确认回答消息标识
    message_id: str,
    # 确认决定入参，approved 表示本地已执行
    body: ToolConfirmationDecisionIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> MessageOut:
    """本地工具桌面端执行后回写终态。

    入参：session、current、message_id、body、request、platform。
    返回值：MessageOut。清确认并把任务状态置 completed。
    """
    user, _device_id = current
    return await service.decide_local_confirmation(
        session, user, message_id, body.approved,
        platform or "desktop", _client_ip(request),
    )

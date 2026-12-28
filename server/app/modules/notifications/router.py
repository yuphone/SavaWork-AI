"""通知域接口层（notifications）。

对应契约 docs/api/paths/notifications.yaml 通知接口 6 个，
路径挂在 /api/v1 下：我的通知列表、未读数、标记单条已读、
全部已读、删除通知、订阅通知流（SSE）。语音转文字
（/voice/transcribe）同在该契约文件，接口实现在聊天域
router，本域不重复挂载。接口层只做参数与响应转换，
业务规则在 service，成功直接返回数据，出错抛 ApiError
走统一 Error；全部接口需登录，本人隔离非本人统一 404，
每请求来源端读 X-Client-Platform 头传入业务层记录。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求头、查询参数与响应类型
from fastapi import APIRouter, Depends, Header, Query, Response
# FastAPI 流式响应，SSE 通知流使用
from fastapi.responses import StreamingResponse
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 分页响应模型
from app.core.pagination import PageResult
# 账号域当前用户依赖，校验 access 令牌与账号状态
from app.modules.auth.router import get_current_user
# 账号域数据层用户模型，当前用户类型
from app.modules.auth.models import User
# 本域业务层
from app.modules.notifications import service
# 本域出入参模型
from app.modules.notifications.schemas import NotificationOut, UnreadCountOut

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()

# 当前登录用户依赖别名，通知接口全部需登录复用
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]


@router.get(
    "/notifications",
    response_model=PageResult[NotificationOut],
    response_model_exclude_none=True,
)
async def list_notifications(
    # 数据库会话
    session: DbSession,
    # 当前登录用户，只看本人通知
    current: CurrentUser,
    # 只看未读查询参数，缺省 false 看全部
    unreadOnly: bool = Query(default=False),
    # 页码查询参数，从 1 开始
    page: int = Query(default=1, ge=1),
    # 每页条数查询参数，五档之一业务层归一化
    pageSize: int = Query(default=10),
) -> PageResult[NotificationOut]:
    """我的通知列表，按时间倒序页码分页，可只看未读。

    入参：session 会话、current 当前用户、unreadOnly 只看未读、
    page 页码、pageSize 每页条数。
    返回值：分页通知列表，items 为 Notification。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查询本人通知
    return await service.list_notifications(
        session, user.id, unreadOnly, page, pageSize
    )


@router.get(
    "/notifications/unread-count",
    response_model=UnreadCountOut,
)
async def get_unread_count(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
) -> UnreadCountOut:
    """未读通知数，界面角标数字，断线重连后以此校正。

    入参：session 会话、current 当前用户。
    返回值：UnreadCountOut，count 为本人未读条数。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层计数
    return await service.unread_count(session, user.id)


@router.post("/notifications/read-all", status_code=204)
async def mark_all_notifications_read(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """全部标为已读，本人未读通知一条更新全部已读。

    入参：session 会话、current 当前用户、platform 来源端。
    返回值：204 无内容，无未读时同样成功幂等。
    说明：本路由须注册在 /notifications/{notificationId}/read
    之前，避免 read-all 被当作通知 ID 匹配。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层批量标已读
    await service.mark_all_notifications_read(session, user.id, platform)
    # 204 无响应体
    return Response(status_code=204)


@router.get("/notifications/stream")
async def stream_notifications(
    # 当前登录用户，鉴权在响应头前完成，未登录走统一 401
    current: CurrentUser,
    # 断线重连最后收到的通知 ID 请求头，可为空
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """订阅通知流（SSE），新通知实时推送加心跳保活。

    入参：current 当前用户、last_event_id 最后收到的通知 ID。
    返回值：text/event-stream 流式响应，notification 事件
    data 为 Notification JSON，另有 heartbeat 心跳事件；
    断线重连带 Last-Event-ID 补推错过通知，多端各一条
    连接各自收到，已读状态全端同步。
    """
    # 解包当前用户，推送只推本人通知
    user, _device_id = current
    # 事件流生成器，业务层数据库轮询补推
    event_stream = service.stream_notifications(user.id, last_event_id)
    # SSE 响应，禁缓存与代理缓冲保证实时到达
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
    "/notifications/{notificationId}/read",
    response_model=NotificationOut,
    response_model_exclude_none=True,
)
async def mark_notification_read(
    # 通知标识路径参数
    notificationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> NotificationOut:
    """标记单条通知已读，重复标记幂等。

    入参：notificationId 通知标识、session 会话、current 当前用户、
    platform 来源端。
    返回值：标记后的 Notification，read 为 True；
    通知不存在或他人通知 404。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层标记已读
    return await service.mark_notification_read(
        session, user.id, notificationId, platform
    )


@router.delete("/notifications/{notificationId}", status_code=204)
async def delete_notification(
    # 通知标识路径参数
    notificationId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """删除通知，逻辑删除只打标记列表不再出现。

    入参：notificationId 通知标识、session 会话、current 当前用户、
    platform 来源端。
    返回值：204 无内容；通知不存在或他人通知 404。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层逻辑删除
    await service.delete_notification(
        session, user.id, notificationId, platform
    )
    # 204 无响应体
    return Response(status_code=204)

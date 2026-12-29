"""管理统计域接口层（admin）。

对应契约 docs/api/paths/admin.yaml，本批实现六个接口，
路径挂在 /api/v1 下：用量总览、按员工统计、用量导出
（CSV 与 XLSX）、低分回答列表、标记低分已复盘、操作
审计日志、应答审计员工对话列表与详情。
接口层只做参数与响应转换，业务规则在 service，成功
直接返回数据，出错抛 ApiError 走统一 Error；全部接口
仅管理员，复用权限域 CurrentAdmin 以数据库当前 role
判权（员工 403、未登录 401 口径与全站一致）。
每请求来源端读 X-Client-Platform 头传入业务层记审计。
日期参数 from/to 是 Asia/Shanghai 自然日含首尾，
缺省最近 30 天，口径详见 service 模块头。
"""

# datetime.date：日期查询参数类型，非法日期走参数校验错误
from datetime import date
# typing.Annotated 与 Literal：依赖注入与枚举参数标注
from typing import Annotated, Literal
# urllib.parse.quote：下载文件名响应头编码
from urllib.parse import quote

# FastAPI 路由、依赖、请求头、查询参数、请求与响应类型
from fastapi import APIRouter, Depends, Header, Query, Request, Response
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 分页响应模型
from app.core.pagination import PageResult
# 本域业务层
from app.modules.admin import service
# 本域出入参模型
from app.modules.admin.schemas import (
    AuditLogOut,
    HandleLowScoreIn,
    LowScoreMessageOut,
    StatsOverviewOut,
    UserStatsOut,
    AdminConversationDetailOut,
    AdminConversationOut,
)
# 权限域管理员校验依赖别名，复用同一 403 口径
from app.modules.permissions.router import CurrentAdmin

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()

# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]
# 起始日期查询参数别名，参数名 from 是保留字用别名映射
FromDate = Annotated[date | None, Query(alias="from")]
# 结束日期查询参数别名
ToDate = Annotated[date | None, Query(alias="to")]
# 页码查询参数别名，从 1 开始
PageQuery = Annotated[int, Query(ge=1)]
# 每页条数查询参数别名，五档之一业务层归一化
PageSizeQuery = Annotated[int, Query()]


def _client_ip(
    # 当前 HTTP 请求对象
    request: Request,
) -> str | None:
    """取请求来源 IP，供审计记录。

    入参：request 请求对象。
    返回值：客户端 IP 字符串，无则 None。
    """
    # 反向代理场景优先取 X-Forwarded-For 首段
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    # 直连场景取连接对端地址
    return request.client.host if request.client else None


@router.get(
    "/admin/stats/overview",
    response_model=StatsOverviewOut,
    response_model_exclude_none=True,
)
async def get_stats_overview(
    # 数据库会话
    session: DbSession,
    # 当前管理员，仅判权
    admin: CurrentAdmin,
    # 起始日期，上海自然日含当天，缺省最近 30 天起
    from_date: FromDate = None,
    # 结束日期，上海自然日含当天，缺省今天
    to_date: ToDate = None,
) -> StatsOverviewOut:
    """用量总览（管理员）：总量加按端、按模型、按天拆分。

    入参：session 会话、admin 管理员、from_date 起始日、
    to_date 结束日。返回值：StatsOverviewOut，
    无评分时省略 averageRating。
    """
    # 管理员对象仅作判权，总览不落款
    _ = admin
    # 业务层聚合总览
    return await service.stats_overview(session, from_date, to_date)


@router.get(
    "/admin/stats/users",
    response_model=PageResult[UserStatsOut],
    response_model_exclude_none=True,
)
async def get_stats_by_user(
    # 数据库会话
    session: DbSession,
    # 当前管理员，仅判权
    admin: CurrentAdmin,
    # 起始日期，上海自然日含当天，缺省最近 30 天起
    from_date: FromDate = None,
    # 结束日期，上海自然日含当天，缺省今天
    to_date: ToDate = None,
    # 排序方式，缺省按消息数倒序
    sort: Literal["messages", "tokens", "rating"] = Query(
        default="messages"
    ),
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，五档之一
    pageSize: PageSizeQuery = 10,
) -> PageResult[UserStatsOut]:
    """按员工统计（管理员）：会话、消息、用量、平均评分。

    入参：session 会话、admin 管理员、from_date 起始日、
    to_date 结束日、sort 排序、page 页码、pageSize 每页
    条数。返回值：分页员工统计，含零活动员工。
    """
    # 管理员对象仅作判权
    _ = admin
    # 业务层查询按员工统计
    return await service.list_user_stats(
        session, from_date, to_date, sort, page, pageSize
    )


@router.get("/admin/stats/export")
async def export_stats(
    # 数据库会话
    session: DbSession,
    # 当前管理员，导出审计落款
    admin: CurrentAdmin,
    # 当前请求，取来源 IP 记审计
    request: Request,
    # 起始日期，上海自然日含当天，缺省最近 30 天起
    from_date: FromDate = None,
    # 结束日期，上海自然日含当天，缺省今天
    to_date: ToDate = None,
    # 导出格式，缺省 xlsx，csv 为 UTF-8 带 BOM
    export_format: Literal["xlsx", "csv"] = Query(
        default="xlsx", alias="format"
    ),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """导出用量统计（管理员）：按员工全量明细文件。

    入参：session 会话、admin 管理员、request 请求、
    from_date 起始日、to_date 结束日、export_format 格式、
    platform 来源端。返回值：文件响应，文件名带日期范围，
    导出动作记审计 admin.stats_export。
    """
    # 业务层生成文件并记审计
    content, filename, media_type = await service.export_user_stats(
        session,
        admin,
        from_date,
        to_date,
        export_format,
        platform,
        _client_ip(request),
    )
    # 文件下载响应，文件名 ASCII 加 UTF-8 编码双写兼容浏览器
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{filename}"; '
                f"filename*=UTF-8''{quote(filename)}"
            )
        },
    )


@router.get(
    "/admin/low-score-messages",
    response_model=PageResult[LowScoreMessageOut],
    response_model_exclude_none=True,
)
async def list_low_score_messages(
    # 数据库会话
    session: DbSession,
    # 当前管理员，仅判权
    admin: CurrentAdmin,
    # 处理状态筛选，缺省 pending 待复盘
    status: Literal["pending", "handled"] = Query(default="pending"),
    # 起始日期，上海自然日按回答时间，缺省最近 30 天起
    from_date: FromDate = None,
    # 结束日期，上海自然日按回答时间，缺省今天
    to_date: ToDate = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，五档之一
    pageSize: PageSizeQuery = 10,
) -> PageResult[LowScoreMessageOut]:
    """低分回答列表（管理员）：问答、反馈与处理状态。

    入参：session 会话、admin 管理员、status 状态、
    from_date 起始日、to_date 结束日、page 页码、
    pageSize 每页条数。返回值：分页低分条目，
    待复盘最低分最久优先。
    """
    # 管理员对象仅作判权
    _ = admin
    # 业务层查询低分列表
    return await service.list_low_score_messages(
        session, status, from_date, to_date, page, pageSize
    )


@router.post(
    "/admin/low-score-messages/{messageId}/handle",
    response_model=LowScoreMessageOut,
    response_model_exclude_none=True,
)
async def handle_low_score_message(
    # 低分回答消息标识路径参数
    messageId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员，处理人与审计落款
    admin: CurrentAdmin,
    # 当前请求，取来源 IP 记审计
    request: Request,
    # 处理说明请求体，可整体省略
    body: HandleLowScoreIn | None = None,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> LowScoreMessageOut:
    """标记低分已复盘（管理员），可记处理说明。

    入参：messageId 回答标识、session 会话、admin 管理员、
    request 请求、body 处理说明、platform 来源端。
    返回值：处理后的条目 status 为 handled；
    回答不存在或已不在低分范围 404。
    """
    # 业务层标记处理并记审计
    return await service.handle_low_score_message(
        session,
        admin,
        messageId,
        body.note if body is not None else None,
        platform,
        _client_ip(request),
    )


@router.get(
    "/admin/audit-logs",
    response_model=PageResult[AuditLogOut],
    response_model_exclude_none=True,
)
async def list_audit_logs(
    # 数据库会话
    session: DbSession,
    # 当前管理员，仅判权
    admin: CurrentAdmin,
    # 按操作人筛选
    userId: str | None = Query(default=None),
    # 按动作精确筛选，如 document.delete
    action: str | None = Query(default=None),
    # 按来源端筛选
    platform: Literal["desktop", "web", "mobile"] | None = Query(
        default=None
    ),
    # 起始日期，上海自然日按操作时间，缺省最近 30 天起
    from_date: FromDate = None,
    # 结束日期，上海自然日按操作时间，缺省今天
    to_date: ToDate = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，五档之一
    pageSize: PageSizeQuery = 10,
) -> PageResult[AuditLogOut]:
    """操作审计日志（管理员），支持操作人动作来源端时间筛选。

    入参：session 会话、admin 管理员、userId 操作人、
    action 动作、platform 来源端、from_date 起始日、
    to_date 结束日、page 页码、pageSize 每页条数。
    返回值：分页审计条目，时间倒序，详情已脱敏。
    """
    # 管理员对象仅作判权
    _ = admin
    # 业务层查询审计日志
    return await service.list_audit_logs(
        session,
        userId,
        action,
        platform,
        from_date,
        to_date,
        page,
        pageSize,
    )


@router.get(
    "/admin/conversations",
    response_model=PageResult[AdminConversationOut],
    response_model_exclude_none=True,
)
async def list_admin_conversations(
    # 数据库会话
    session: DbSession,
    # 当前管理员，仅判权
    admin: CurrentAdmin,
    # 按员工标识筛选
    userId: str | None = Query(default=None),
    # 关键词：标题、员工姓名或邮箱
    keyword: str | None = Query(default=None),
    # 按类型筛选
    kind: Literal["chat", "task"] | None = Query(default=None),
    # 起始日期，上海自然日，与结束日都空时不限
    from_date: FromDate = None,
    # 结束日期，上海自然日
    to_date: ToDate = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，五档之一
    pageSize: PageSizeQuery = 10,
) -> PageResult[AdminConversationOut]:
    """应答审计对话列表（管理员）：含已删除会话。

    入参：session 会话、admin 管理员、userId 员工、
    keyword 关键词、kind 类型、from_date/to_date 日期、
    page 页码、pageSize 每页条数。返回值：分页会话。
    """
    # 管理员对象仅作判权
    _ = admin
    # 业务层查询会话列表
    return await service.list_admin_conversations(
        session, userId, keyword, kind, from_date, to_date, page, pageSize
    )


@router.get(
    "/admin/conversations/{conversationId}",
    response_model=AdminConversationDetailOut,
    response_model_exclude_none=True,
)
async def get_admin_conversation(
    # 会话标识路径参数
    conversationId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员，查看审计落款
    admin: CurrentAdmin,
    # 当前请求，取来源 IP 记审计
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AdminConversationDetailOut:
    """应答审计对话详情（管理员）：查看记审计。

    入参：conversationId 会话标识、session 会话、
    admin 管理员、request 请求、platform 来源端。
    返回值：会话加消息列表；不存在 404。
    """
    # 业务层查详情并记审计
    return await service.get_admin_conversation_detail(
        session, admin, conversationId, platform, _client_ip(request)
    )

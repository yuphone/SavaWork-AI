"""自动化域接口层（automation）。

对应契约 docs/api/paths/automation.yaml 5 路径 7 接口，
路径挂 /api/v1：我的定时任务列表、新建、修改、逻辑
删除、启用暂停、立即执行、执行记录。接口层只做参数与
响应转换，业务规则在 service；成功直接返回数据，出错
抛 ApiError 走统一 Error；登录复用账号域 get_current_user
（401），本人隔离非本人 404；每请求来源端读
X-Client-Platform 头传入业务层记录。出参 exclude_none
省略暂停的下次时间等空字段。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求头、请求与响应类型
from fastapi import APIRouter, Depends, Header, Query, Request, Response
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 页码分页响应模型
from app.core.pagination import PageResult
# 账号域当前用户依赖，校验 access 令牌与账号状态
from app.modules.auth.router import get_current_user
# 账号域数据层用户模型，当前用户类型
from app.modules.auth.models import User
# 本域业务层
from app.modules.automation import service
# 本域出入参模型
from app.modules.automation.schemas import (
    AutomationCreateIn,
    AutomationEnabledIn,
    AutomationListOut,
    AutomationOut,
    AutomationRunOut,
    AutomationUpdateIn,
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
    "/automations",
    response_model=AutomationListOut,
    response_model_exclude_none=True,
)
async def list_automations(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 按启用状态筛选，可不传看全部
    enabled: bool | None = Query(default=None),
    # 页码从 1 开始
    page: int = Query(default=1, ge=1),
    # 每页条数，契约五档业务层归一化
    pageSize: int = Query(default=10),
) -> AutomationListOut:
    """我的定时任务列表，含启用状态与下次执行时间。

    入参：session、current、enabled 筛选、page、pageSize。
    返回值：AutomationListOut 页码分页加每人上限
    automationLimitPerUser。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.list_automations(
        session, user, enabled, page, pageSize
    )


@router.post(
    "/automations",
    response_model=AutomationOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def create_automation(
    # 请求体：名称指令排期模型联网开关
    body: AutomationCreateIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AutomationOut:
    """新建定时任务，默认启用，超每人上限 400 明示。

    入参：body、session、current、request、platform。
    返回值：201 AutomationOut，含下次执行时间。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.create_automation(
        session, user, body, platform, _client_ip(request)
    )


@router.patch(
    "/automations/{automation_id}",
    response_model=AutomationOut,
    response_model_exclude_none=True,
)
async def update_automation(
    # 定时任务标识路径参数
    automation_id: str,
    # 请求体：只传要改字段，含 smartSearch 联网开关
    body: AutomationUpdateIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AutomationOut:
    """修改定时任务名称指令排期模型或联网开关。

    入参：automation_id、body、session、current、request、platform。
    返回值：修改后 AutomationOut，非本人 404。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.update_automation(
        session, user, automation_id, body, platform, _client_ip(request)
    )


@router.delete("/automations/{automation_id}", status_code=204)
async def delete_automation(
    # 定时任务标识路径参数
    automation_id: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """逻辑删除定时任务，历史执行记录保留可查。

    入参：automation_id、session、current、request、platform。
    返回值：204 无正文，非本人 404。
    """
    # 解包当前用户
    user, _device_id = current
    await service.delete_automation(
        session, user, automation_id, platform, _client_ip(request)
    )
    # 204 无响应体
    return Response(status_code=204)


@router.put(
    "/automations/{automation_id}/enabled",
    response_model=AutomationOut,
    response_model_exclude_none=True,
)
async def set_automation_enabled(
    # 定时任务标识路径参数
    automation_id: str,
    # 请求体：enabled true 启用 false 暂停
    body: AutomationEnabledIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AutomationOut:
    """启用或暂停定时任务，恢复重算下次执行。

    入参：automation_id、body、session、current、request、platform。
    返回值：更新后 AutomationOut，非本人 404。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.set_automation_enabled(
        session, user, automation_id, body.enabled,
        platform, _client_ip(request),
    )


@router.post(
    "/automations/{automation_id}/run",
    response_model=AutomationRunOut,
    response_model_exclude_none=True,
    status_code=202,
)
async def run_automation_now(
    # 定时任务标识路径参数
    automation_id: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AutomationRunOut:
    """立即执行一次，不影响原排期，结果照常通知。

    入参：automation_id、session、current、request、platform。
    返回值：202 AutomationRunOut 执行中；已有执行中 409。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.run_automation_now(
        session, user, automation_id, platform, _client_ip(request)
    )


@router.get(
    "/automations/{automation_id}/runs",
    response_model=PageResult[AutomationRunOut],
    response_model_exclude_none=True,
)
async def list_automation_runs(
    # 定时任务标识路径参数
    automation_id: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 页码从 1 开始
    page: int = Query(default=1, ge=1),
    # 每页条数，契约五档业务层归一化
    pageSize: int = Query(default=10),
) -> PageResult[AutomationRunOut]:
    """执行记录列表，状态与结果摘要时间倒序。

    入参：automation_id、session、current、page、pageSize。
    返回值：PageResult，非本人 404。
    """
    # 解包当前用户
    user, _device_id = current
    return await service.list_automation_runs(
        session, user, automation_id, page, pageSize
    )

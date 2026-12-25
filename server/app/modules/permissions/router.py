"""权限申请审批域接口层（permissions）。

对应契约 docs/api/paths/permissions.yaml 全部 17 个接口，路径挂在
/api/v1 下：角色列表/新建/修改/删除/成员整体替换，员工列表/建号/
修改/停用/恢复，提交申请/我的申请/管理员申请列表/批准/驳回，
授权列表/撤销。接口层只做参数与响应转换，业务规则在 service，
成功直接返回数据，出错抛 ApiError 走统一 Error。
管理员接口复用账号域 get_current_user 再加管理员校验（403），
每请求来源端读 X-Client-Platform 头传入业务层记录。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求与响应类型
from fastapi import APIRouter, Depends, Header, Query, Request, Response
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 统一业务异常，管理员校验失败抛 403
from app.core.errors import ApiError
# 分页响应模型
from app.core.pagination import PageResult
# 账号域当前用户依赖，校验 access 令牌与账号状态
from app.modules.auth.router import get_current_user
# 账号域数据层用户模型，当前用户类型
from app.modules.auth.models import User
# 本域业务层
from app.modules.permissions import service
# 本域出入参模型
from app.modules.permissions.schemas import (
    AccessRequestOut,
    AdminUserOut,
    ApproveAccessRequestIn,
    CreateAccessRequestIn,
    CreateAdminUserIn,
    CreateRoleIn,
    GrantOut,
    RejectAccessRequestIn,
    RoleListOut,
    RoleOut,
    SetRoleMembersIn,
    UpdateAdminUserIn,
    UpdateRoleIn,
)

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()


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


async def get_current_admin(
    # 数据库会话，与鉴权共用同一请求会话
    session: Annotated[AsyncSession, Depends(get_db_session)],
    # 当前登录用户与设备，复用账号域鉴权（401 口径一致）
    current: Annotated[tuple[User, str | None], Depends(get_current_user)],
) -> User:
    """管理员接口依赖：已登录且系统身份为管理员。

    入参：session 会话、current 当前用户与设备。
    返回值：管理员 User 对象。
    异常：已登录但不是管理员抛 403 统一 Error。
    身份以数据库当前 role 为准：令牌里签发时的旧 role 只作声明不作判权，
    降级/停用后旧令牌下一次请求即按新身份拒绝。
    """
    # 解包当前用户
    user, _device_id = current
    # 刷新数据库行，拿到当前 role/status，不信令牌旧值与会话缓存
    await session.refresh(user)
    # 已停用或已注销按未登录处理，与账号域鉴权口径一致
    if user.status != "active" or user.deleted_at is not None:
        raise ApiError(401, "unauthorized", "未登录或登录已过期")
    # 非管理员拒绝，部门角色不决定管理权限
    if user.role != "admin":
        raise ApiError(403, "forbidden", "需要管理员权限")
    # 返回管理员用户
    return user


# 管理员依赖别名，管理员接口复用
CurrentAdmin = Annotated[User, Depends(get_current_admin)]
# 当前登录用户依赖别名，员工接口复用
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]
# 页码查询参数别名，从 1 开始
PageQuery = Annotated[int, Query(ge=1)]
# 每页条数查询参数别名，五档之一业务层归一化
PageSizeQuery = Annotated[int, Query()]


@router.get("/roles", response_model=RoleListOut)
async def list_roles(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
) -> RoleListOut:
    """角色列表（管理员），含成员人数。

    入参：session 会话、admin 当前管理员。
    返回值：RoleListOut 角色列表。
    """
    # 业务层查角色列表
    items = await service.list_roles(session)
    # 组装列表出参
    return RoleListOut(items=items)


@router.post("/roles", response_model=RoleOut, status_code=201)
async def create_role(
    # 请求体：角色名称与说明
    body: CreateRoleIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> RoleOut:
    """新建角色（管理员），名称企业内唯一。

    入参：body 角色信息、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：201 RoleOut，重名 409。
    """
    # 业务层新建角色
    return await service.create_role(
        session, admin, body.name, body.description, platform, _client_ip(request)
    )


@router.patch("/roles/{roleId}", response_model=RoleOut)
async def update_role(
    # 路径参数：角色标识
    roleId: str,
    # 请求体：新名称与说明，未传不改
    body: UpdateRoleIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> RoleOut:
    """修改角色（管理员），改名或说明。

    入参：roleId 角色 ID、body 修改内容、session 会话、
    admin 当前管理员、request 请求、platform 来源端。
    返回值：修改后的 RoleOut，不存在 404。
    """
    # 业务层修改角色，已传字段集合区分未传与传空
    return await service.update_role(
        session, admin, roleId, body.name, body.description,
        body.model_fields_set, platform, _client_ip(request),
    )


@router.delete("/roles/{roleId}", status_code=204)
async def delete_role(
    # 路径参数：角色标识
    roleId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """删除角色（管理员），逻辑删除只打标记，有成员也允许删。

    入参：roleId 角色 ID、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：204 无内容，不存在 404。
    """
    # 业务层逻辑删除角色与成员关系
    await service.delete_role(session, admin, roleId, platform, _client_ip(request))
    # 返回 204
    return Response(status_code=204)


@router.put("/roles/{roleId}/members", response_model=RoleOut)
async def set_role_members(
    # 路径参数：角色标识
    roleId: str,
    # 请求体：成员员工标识列表，整体替换可为空数组
    body: SetRoleMembersIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> RoleOut:
    """设置角色成员（管理员），以提交列表为准整体替换。

    入参：roleId 角色 ID、body 成员列表、session 会话、
    admin 当前管理员、request 请求、platform 来源端。
    返回值：更新后的 RoleOut，无效员工整单 400。
    """
    # 业务层整体替换成员
    return await service.set_role_members(
        session, admin, roleId, body.userIds, platform, _client_ip(request)
    )


@router.get("/admin/users", response_model=PageResult[AdminUserOut])
async def list_admin_users(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 状态筛选：active/disabled
    status: str | None = None,
    # 部门角色筛选 ID
    roleId: str | None = None,
    # 姓名或邮箱搜索关键词
    keyword: str | None = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，默认 10
    pageSize: PageSizeQuery = 10,
) -> PageResult[AdminUserOut]:
    """员工列表（管理员），状态角色筛选与姓名邮箱搜索，页码分页。

    入参：session 会话、admin 当前管理员、status/roleId/keyword 筛选、
    page/pageSize 分页。
    返回值：分页 AdminUserOut，不含已注销账号。
    """
    # 业务层查员工列表
    return await service.list_admin_users(
        session, status, roleId, keyword, page, pageSize
    )


@router.post("/admin/users", response_model=AdminUserOut, status_code=201)
async def create_admin_user(
    # 请求体：邮箱、姓名、初始密码、系统身份、部门角色
    body: CreateAdminUserIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头，记入注册来源
    platform: ClientPlatform = None,
) -> AdminUserOut:
    """管理员创建员工账号，初始密码首次登录强制改密。

    入参：body 账号信息、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：201 AdminUserOut，邮箱已注册 409。
    """
    # 业务层建号
    return await service.create_admin_user(
        session, admin, body.email, body.name, body.password,
        body.role, body.roleIds, platform, _client_ip(request),
    )


@router.patch("/admin/users/{userId}", response_model=AdminUserOut)
async def update_admin_user(
    # 路径参数：员工标识
    userId: str,
    # 请求体：姓名、系统身份、部门角色，未传不改
    body: UpdateAdminUserIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AdminUserOut:
    """修改员工（管理员），把别人设为管理员在此传 role=admin。

    入参：userId 员工 ID、body 修改内容、session 会话、
    admin 当前管理员、request 请求、platform 来源端。
    返回值：修改后的 AdminUserOut，降级唯一管理员 409。
    """
    # 业务层修改员工，已传字段集合区分未传与传空
    return await service.update_admin_user(
        session, admin, userId, body.name, body.role, body.roleIds,
        body.model_fields_set, platform, _client_ip(request),
    )


@router.post("/admin/users/{userId}/disable", response_model=AdminUserOut)
async def disable_admin_user(
    # 路径参数：员工标识
    userId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AdminUserOut:
    """停用员工账号（管理员），立即不能登录全部令牌失效。

    入参：userId 员工 ID、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：停用后的 AdminUserOut，停用唯一管理员 409。
    """
    # 业务层停用员工
    return await service.disable_admin_user(
        session, admin, userId, platform, _client_ip(request)
    )


@router.post("/admin/users/{userId}/enable", response_model=AdminUserOut)
async def enable_admin_user(
    # 路径参数：员工标识
    userId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AdminUserOut:
    """恢复员工账号（管理员），角色与授权原样保留。

    入参：userId 员工 ID、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：恢复后的 AdminUserOut。
    """
    # 业务层恢复员工
    return await service.enable_admin_user(
        session, admin, userId, platform, _client_ip(request)
    )


@router.post("/access-requests", response_model=AccessRequestOut, status_code=201)
async def create_access_request(
    # 请求体：对象类型、资料 ID、对象名称、申请理由
    body: CreateAccessRequestIn,
    # 数据库会话
    session: DbSession,
    # 当前登录员工，管理员也可提交
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头，记入申请 platform
    platform: ClientPlatform = None,
) -> AccessRequestOut:
    """提交权限申请，员工问到无权内容时一键申请。

    入参：body 申请信息、session 会话、current 当前员工、
    request 请求、platform 来源端。
    返回值：201 AccessRequestOut，同对象待审批重复提交 409。
    """
    # 解包当前员工
    user, _device_id = current
    # 业务层提交申请并通知管理员
    return await service.create_access_request(
        session, user, body.targetType, body.documentId,
        body.targetName, body.reason, platform, _client_ip(request),
    )


@router.get("/access-requests/mine", response_model=PageResult[AccessRequestOut])
async def list_my_access_requests(
    # 数据库会话
    session: DbSession,
    # 当前登录员工，只看自己的申请
    current: CurrentUser,
    # 状态筛选：pending/approved/rejected
    status: str | None = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，默认 10
    pageSize: PageSizeQuery = 10,
) -> PageResult[AccessRequestOut]:
    """我的申请，当前员工提交的申请及审批结果，页码分页。

    入参：session 会话、current 当前员工、status 状态筛选、
    page/pageSize 分页。
    返回值：分页 AccessRequestOut。
    """
    # 解包当前员工
    user, _device_id = current
    # 业务层查我的申请
    return await service.list_my_access_requests(
        session, user, status, page, pageSize
    )


@router.get("/admin/access-requests", response_model=PageResult[AccessRequestOut])
async def list_admin_access_requests(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 状态筛选，缺省 pending 待审批
    status: str = "pending",
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，默认 10
    pageSize: PageSizeQuery = 10,
) -> PageResult[AccessRequestOut]:
    """待审批申请列表（管理员），status 缺省 pending，页码分页。

    入参：session 会话、admin 当前管理员、status 状态筛选、
    page/pageSize 分页。
    返回值：分页 AccessRequestOut。
    """
    # 业务层查申请列表
    return await service.list_admin_access_requests(session, status, page, pageSize)


@router.post(
    "/admin/access-requests/{requestId}/approve", response_model=AccessRequestOut
)
async def approve_access_request(
    # 路径参数：申请标识
    requestId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 请求体：授权有效天数，可不传为长期
    body: ApproveAccessRequestIn | None = None,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AccessRequestOut:
    """批准申请（管理员），选授权有效期到期自动失效并通知申请人。

    入参：requestId 申请 ID、session 会话、admin 当前管理员、
    request 请求、body 有效天数、platform 来源端。
    返回值：批准后的 AccessRequestOut，已处理 409。
    """
    # 请求体可为空，长期有效
    valid_days = body.validDays if body else None
    # 业务层批准并生成个人授权
    return await service.approve_access_request(
        session, admin, requestId, valid_days, platform, _client_ip(request)
    )


@router.post(
    "/admin/access-requests/{requestId}/reject", response_model=AccessRequestOut
)
async def reject_access_request(
    # 路径参数：申请标识
    requestId: str,
    # 请求体：驳回理由，必填
    body: RejectAccessRequestIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AccessRequestOut:
    """驳回申请（管理员），须填理由通知申请人时一并展示。

    入参：requestId 申请 ID、body 驳回理由、session 会话、
    admin 当前管理员、request 请求、platform 来源端。
    返回值：驳回后的 AccessRequestOut，已处理 409。
    """
    # 业务层驳回申请
    return await service.reject_access_request(
        session, admin, requestId, body.reason, platform, _client_ip(request)
    )


@router.get("/admin/grants", response_model=PageResult[GrantOut])
async def list_grants(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 状态筛选：active/expired/revoked
    status: str | None = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，默认 10
    pageSize: PageSizeQuery = 10,
) -> PageResult[GrantOut]:
    """个人授权列表（管理员），含有效期与状态，页码分页。

    入参：session 会话、admin 当前管理员、status 状态筛选、
    page/pageSize 分页。
    返回值：分页 GrantOut。
    """
    # 业务层查授权列表
    return await service.list_grants(session, status, page, pageSize)


@router.delete("/admin/grants/{grantId}", status_code=204)
async def revoke_grant(
    # 路径参数：授权标识
    grantId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """撤销个人授权（管理员），立即生效记录逻辑删除保留审计。

    入参：grantId 授权 ID、session 会话、admin 当前管理员、
    request 请求、platform 来源端。
    返回值：204 无内容，不存在 404，已撤销或已过期 409。
    """
    # 业务层撤销授权并通知被授权人
    await service.revoke_grant(session, admin, grantId, platform, _client_ip(request))
    # 返回 204
    return Response(status_code=204)

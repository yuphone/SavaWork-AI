"""账号域接口层（auth）。

对应契约 docs/api/paths/auth.yaml 全部接口，路径挂在 /api/v1 下：
初始化状态与首个管理员、验证码、注册、登录、刷新、退出、重置密码、
个人信息、改密码、头像、设备、注销。接口层只做参数与响应转换，
业务规则在 service，成功直接返回数据，出错抛 ApiError 走统一 Error。
每请求来源端读 X-Client-Platform 头传入业务层记录。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求、文件上传与响应类型
from fastapi import APIRouter, Depends, File, Header, Request, Response, UploadFile
# 文件响应类型，头像图片直接返回文件内容
from fastapi.responses import FileResponse
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 本域业务层
from app.modules.auth import service
# 本域数据层用户模型，当前用户依赖返回类型
from app.modules.auth.models import User
# 本域出入参模型
from app.modules.auth.schemas import (
    AuthSessionOut,
    ChangePasswordIn,
    DeleteMeIn,
    DeviceListOut,
    LoginIn,
    LogoutIn,
    RefreshIn,
    RegisterIn,
    ResetPasswordIn,
    SendCodeIn,
    SendCodeOut,
    SetupAdminIn,
    SetupStatusOut,
    UpdateMeIn,
    UserOut,
)

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()


def _client_ip(
    # 当前 HTTP 请求对象
    request: Request,
) -> str | None:
    """取请求来源 IP，供设备记录与审计。

    入参：request 请求对象。
    返回值：客户端 IP 字符串，无则 None。
    """
    # 反向代理场景优先取 X-Forwarded-For 首段
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    # 直连场景取连接对端地址
    return request.client.host if request.client else None


async def get_current_user(
    # 数据库会话依赖
    session: Annotated[AsyncSession, Depends(get_db_session)],
    # Authorization 请求头，Bearer access 令牌
    authorization: Annotated[str | None, Header()] = None,
) -> tuple[User, str | None]:
    """需登录接口的当前用户依赖。

    入参：session 会话、authorization 请求头。
    返回值：(当前用户, 当前设备 ID)，校验失败抛 401 统一 Error。
    """
    # 业务层校验令牌并取用户
    return await service.authenticate(session, authorization)


# 当前用户依赖别名，各需登录接口复用
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]


@router.get("/setup/status", response_model=SetupStatusOut)
async def get_setup_status(
    # 数据库会话
    session: DbSession,
) -> SetupStatusOut:
    """查询系统是否已初始化，不需要登录。

    入参：session 会话。
    返回值：SetupStatusOut，initialized 表示是否已建首个管理员。
    """
    # 业务层查初始化状态
    initialized = await service.get_setup_status(session)
    # 组装出参
    return SetupStatusOut(initialized=initialized)


@router.post("/setup/admin", response_model=AuthSessionOut, status_code=201)
async def setup_admin(
    # 请求体：初始化令牌、邮箱、密码、姓名、设备名
    body: SetupAdminIn,
    # 数据库会话
    session: DbSession,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AuthSessionOut:
    """初始化创建第一个管理员，仅未初始化时可用。

    入参：body 初始化信息、session 会话、request 请求、platform 来源端。
    返回值：201 登录会话，可直接进入主界面。
    """
    # 业务层校验令牌并创建管理员
    return await service.setup_admin(
        session, body.setupToken, body.email, body.password, body.name,
        body.deviceName, platform, _client_ip(request),
    )


@router.post("/auth/verification-codes", response_model=SendCodeOut)
async def send_verification_code(
    # 请求体：邮箱与用途
    body: SendCodeIn,
    # 数据库会话
    session: DbSession,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> SendCodeOut:
    """发送邮箱验证码，注册与忘记密码共用。

    入参：body 邮箱与用途、session 会话、platform 来源端。
    返回值：expiresIn 有效秒数与 resendAfter 重发间隔。
    """
    # 业务层发码，返回有效期与重发间隔
    expires_in, resend_after = await service.send_verification_code(
        session, body.email, body.purpose, platform
    )
    # 组装出参
    return SendCodeOut(expiresIn=expires_in, resendAfter=resend_after)


@router.post("/auth/register", response_model=AuthSessionOut, status_code=201)
async def register(
    # 请求体：邮箱、验证码、密码、姓名、设备名
    body: RegisterIn,
    # 数据库会话
    session: DbSession,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头，记入注册来源
    platform: ClientPlatform = None,
) -> AuthSessionOut:
    """员工自注册，成功返回登录会话。

    入参：body 注册信息、session 会话、request 请求、platform 来源端。
    返回值：201 登录会话。
    """
    # 业务层注册并签发会话
    return await service.register(
        session, body.email, body.code, body.password, body.name,
        body.deviceName, platform, _client_ip(request),
    )


@router.post("/auth/login", response_model=AuthSessionOut)
async def login(
    # 请求体：邮箱、密码、设备名
    body: LoginIn,
    # 数据库会话
    session: DbSession,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头，记入登录设备
    platform: ClientPlatform = None,
) -> AuthSessionOut:
    """邮箱密码登录，成功返回双令牌会话。

    入参：body 登录信息、session 会话、request 请求、platform 来源端。
    返回值：AuthSessionOut。
    """
    # 业务层校验凭据并签发会话
    return await service.login(
        session, body.email, body.password, body.deviceName,
        platform, _client_ip(request),
    )


@router.post("/auth/refresh", response_model=AuthSessionOut)
async def refresh(
    # 请求体：当前 refresh token
    body: RefreshIn,
    # 数据库会话
    session: DbSession,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AuthSessionOut:
    """刷新令牌，旧令牌作废轮换新双令牌。

    入参：body 刷新令牌、session 会话、request 请求、platform 来源端。
    返回值：AuthSessionOut 新会话。
    """
    # 业务层轮换令牌
    return await service.refresh(
        session, body.refreshToken, platform, _client_ip(request)
    )


@router.post("/auth/logout", status_code=204)
async def logout(
    # 请求体：当前设备 refresh token
    body: LogoutIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """退出登录，吊销当前设备 refresh token。

    入参：body 刷新令牌、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 解包当前用户，设备 ID 本接口不需
    user, _device_id = current
    # 业务层吊销令牌与设备
    await service.logout(session, user, body.refreshToken, platform, _client_ip(request))
    # 返回 204
    return Response(status_code=204)


@router.post("/auth/reset-password", status_code=204)
async def reset_password(
    # 请求体：邮箱、验证码、新密码
    body: ResetPasswordIn,
    # 数据库会话
    session: DbSession,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """忘记密码重置，成功后全部设备令牌失效须重新登录。

    入参：body 重置信息、session 会话、request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 业务层校验验证码并重置
    await service.reset_password(
        session, body.email, body.code, body.newPassword, platform, _client_ip(request)
    )
    # 返回 204
    return Response(status_code=204)


@router.get("/me", response_model=UserOut)
async def get_me(
    # 数据库会话，查头像地址
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
) -> UserOut:
    """获取个人信息。

    入参：session 会话、current 当前用户。
    返回值：UserOut 当前登录用户。
    """
    # 解包当前用户
    user, _device_id = current
    # 映射为契约出参
    return await service.to_user_out(session, user)


@router.patch("/me", response_model=UserOut)
async def update_me(
    # 请求体：新显示姓名
    body: UpdateMeIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> UserOut:
    """修改个人信息，目前可改显示姓名。

    入参：body 修改内容、session 会话、current 当前用户、platform 来源端。
    返回值：修改后的 UserOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层更新并返回
    return await service.update_me(session, user, body.name, platform)


@router.delete("/me", status_code=204)
async def delete_me(
    # 请求体：当前密码确认
    body: DeleteMeIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """注销账号，逻辑删除停用保留对话与审计。

    入参：body 当前密码、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层注销
    await service.delete_me(session, user, body.password, platform, _client_ip(request))
    # 返回 204
    return Response(status_code=204)


@router.put("/me/password", status_code=204)
async def change_password(
    # 请求体：当前密码与新密码
    body: ChangePasswordIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备，当前设备保持登录
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """修改密码，其他设备令牌失效当前设备保持登录。

    入参：body 密码信息、session 会话、current 当前用户与设备、
    request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 解包当前用户与当前设备
    user, device_id = current
    # 业务层改密码
    await service.change_password(
        session, user, body.currentPassword, body.newPassword,
        device_id, platform, _client_ip(request),
    )
    # 返回 204
    return Response(status_code=204)


@router.put("/me/avatar", response_model=UserOut)
async def update_avatar(
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 头像图片文件，multipart 上传字段 file
    file: UploadFile = File(...),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> UserOut:
    """更换头像，仅图片格式大小上限 5MB。

    入参：session 会话、current 当前用户、request 请求、
    file 头像文件、platform 来源端。
    返回值：更换后的 UserOut，含新头像地址。
    """
    # 解包当前用户
    user, _device_id = current
    # 读取上传内容字节
    content = await file.read()
    # 业务层校验保存并更新头像
    return await service.update_avatar(
        session, user, file.filename, file.content_type, content,
        platform, _client_ip(request),
    )


@router.get("/avatars/{filename}")
async def get_avatar(
    # 路径参数：头像文件名，来自 avatarUrl 末段
    filename: str,
    # 数据库会话
    session: DbSession,
) -> FileResponse:
    """头像图片访问，公开可读供 img 标签直接加载。

    入参：filename 头像文件名、session 会话。
    返回值：图片文件响应；不存在或已删除返回 404 统一 Error。
    说明：只放行头像类别文件，文件名不可猜测，防路径穿越在业务层。
    """
    # 业务层校验并取本地路径与 MIME
    path, media_type = await service.get_avatar_file(session, filename)
    # 返回图片文件，缓存一天减少重复拉取（换头像文件名会变，不怕旧缓存）
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/me/devices", response_model=DeviceListOut)
async def list_my_devices(
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备，当前设备标注 current
    current: CurrentUser,
) -> DeviceListOut:
    """常用设备列表，按最近活跃倒序。

    入参：session 会话、current 当前用户与设备。
    返回值：DeviceListOut 设备列表。
    """
    # 解包当前用户与当前设备
    user, device_id = current
    # 业务层查设备列表
    items = await service.list_devices(session, user, device_id)
    # 组装列表出参
    return DeviceListOut(items=items)


@router.delete("/me/devices/{deviceId}", status_code=204)
async def remove_my_device(
    # 路径参数：设备标识，来自常用设备列表
    deviceId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """移除设备远程下线，吊销该设备令牌记录逻辑删除保留。

    入参：deviceId 设备 ID、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 解包当前用户
    user, _current_device_id = current
    # 业务层移除设备
    await service.remove_device(
        session, user, deviceId, platform, _client_ip(request)
    )
    # 返回 204
    return Response(status_code=204)

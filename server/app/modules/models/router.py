"""模型设置域接口层（models）。

对应契约 docs/api/paths/models.yaml 全部 18 个接口，路径挂在
/api/v1 下：我可用的模型、企业模型全量/添加/测试/修改/删除/
设默认、个人模型添加/测试/修改/删除、个人记忆文本框、个人
设置、企业设置、公开企业设置。接口层只做参数与响应转换，业务规则在 service，
成功直接返回数据，出错抛 ApiError 走统一 Error。管理员接口
复用权限域 CurrentAdmin（以数据库当前 role 判权 403），员工
接口复用账号域 get_current_user（401），个人数据非本人 404；
公开企业设置不挂登录依赖，只暴露企业名称与自注册开关。
每请求来源端读 X-Client-Platform 头传入业务层记录。
模型出参 exclude_none：员工看企业模型时 baseUrl 字段省略
不下发，连通测试失败时 latencyMs 省略。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求头、请求与响应类型
from fastapi import APIRouter, Depends, Header, Request, Response
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 账号域当前用户依赖，校验 access 令牌与账号状态
from app.modules.auth.router import get_current_user
# 账号域数据层用户模型，当前用户类型
from app.modules.auth.models import User
# 本域业务层
from app.modules.models import service
# 本域出入参模型
from app.modules.models.schemas import (
    AdminSettingsIn,
    AdminSettingsOut,
    MemoryTextIn,
    MemoryTextOut,
    ModelListOut,
    ModelOut,
    ModelRequestIn,
    ModelTestResultOut,
    MySettingsIn,
    MySettingsOut,
    PublicSettingsOut,
    UpdateAdminModelIn,
    UpdatePersonalModelIn,
)
# 权限域管理员校验依赖别名，复用同一 403 口径
from app.modules.permissions.router import CurrentAdmin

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


# 当前登录用户依赖别名，员工接口复用
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]


@router.get("/models", response_model=ModelListOut, response_model_exclude_none=True)
async def list_models(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
) -> ModelListOut:
    """我可用的模型列表：启用企业模型加我的个人模型，默认排第一。

    入参：session 会话、current 当前用户与设备。
    返回值：ModelListOut，企业模型不带 baseUrl，个人模型带本人
    baseUrl，企业开关关闭时不下发个人模型。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层查可用模型
    items = await service.list_models(session, user)
    # 组装列表出参
    return ModelListOut(items=items)


@router.get(
    "/admin/models", response_model=ModelListOut, response_model_exclude_none=True
)
async def list_admin_models(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
) -> ModelListOut:
    """企业模型全量列表（管理员），含停用项带 baseUrl，Key 不回显。

    入参：session 会话、admin 当前管理员。
    返回值：ModelListOut，默认排第一。
    """
    # 业务层查企业模型全量，admin 仅作判权不下传
    _ = admin
    items = await service.list_admin_models(session)
    # 组装列表出参
    return ModelListOut(items=items)


@router.post(
    "/admin/models",
    response_model=ModelOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def create_admin_model(
    # 请求体：名称、模型名、地址、Key、深度思考
    body: ModelRequestIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ModelOut:
    """添加企业模型（管理员），第一个自动默认，同名 409。

    入参：body 模型配置、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：201 ModelOut，带 baseUrl 不带 Key。
    """
    # 业务层添加企业模型
    return await service.create_company_model(
        session, admin, body, platform, _client_ip(request)
    )


@router.post(
    "/admin/models/test",
    response_model=ModelTestResultOut,
    response_model_exclude_none=True,
)
async def test_admin_model(
    # 请求体：待测试的名称、模型名、地址、Key
    body: ModelRequestIn,
    # 当前管理员
    admin: CurrentAdmin,
) -> ModelTestResultOut:
    """测试企业模型连通性（管理员），最小对话请求不落库，可测内网。

    入参：body 待测配置、admin 当前管理员。
    返回值：ModelTestResultOut，ok、耗时或归类失败原因。
    """
    # 业务层发最小对话请求验证，管理员口径可内网
    return await service.test_model_connection(admin, body, personal=False)


@router.patch(
    "/admin/models/{modelId}",
    response_model=ModelOut,
    response_model_exclude_none=True,
)
async def update_admin_model(
    # 路径参数：模型标识
    modelId: str,
    # 请求体：要改的字段，Key 不传不改空串清除
    body: UpdateAdminModelIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ModelOut:
    """修改企业模型（管理员），停用默认自动顺延新默认。

    入参：modelId 模型标识、body 修改字段、session 会话、
    admin 管理员、request 请求、platform 来源端。
    返回值：修改后的 ModelOut，不存在 404、重名 409。
    """
    # 业务层修改企业模型
    return await service.update_company_model(
        session, admin, modelId, body, platform, _client_ip(request)
    )


@router.delete("/admin/models/{modelId}", status_code=204)
async def delete_admin_model(
    # 路径参数：模型标识
    modelId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """删除企业模型（管理员），逻辑删除 Key 作废，删默认 409。

    入参：modelId 模型标识、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：204 无内容。
    """
    # 业务层逻辑删除企业模型
    await service.delete_company_model(
        session, admin, modelId, platform, _client_ip(request)
    )
    # 204 无响应体
    return Response(status_code=204)


@router.put(
    "/admin/models/{modelId}/default",
    response_model=ModelOut,
    response_model_exclude_none=True,
)
async def set_default_model(
    # 路径参数：模型标识
    modelId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ModelOut:
    """设为企业默认模型（管理员），只许启用模型，停用设默认 409。

    入参：modelId 模型标识、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：设置后的 ModelOut。
    """
    # 业务层设默认，同一事务清旧设新
    return await service.set_default_company_model(
        session, admin, modelId, platform, _client_ip(request)
    )


@router.post(
    "/me/models",
    response_model=ModelOut,
    response_model_exclude_none=True,
    status_code=201,
)
async def create_personal_model(
    # 请求体：名称、模型名、地址、Key、深度思考
    body: ModelRequestIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ModelOut:
    """添加个人模型，仅本人可用只许公网 https，企业开关关 403。

    入参：body 模型配置、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：201 ModelOut，带本人 baseUrl 不带 Key。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层添加个人模型
    return await service.create_personal_model(
        session, user, body, platform, _client_ip(request)
    )


@router.post(
    "/me/models/test",
    response_model=ModelTestResultOut,
    response_model_exclude_none=True,
)
async def test_personal_model(
    # 请求体：待测试的名称、模型名、地址、Key
    body: ModelRequestIn,
    # 当前登录用户
    current: CurrentUser,
) -> ModelTestResultOut:
    """测试个人模型连通性，最小对话请求不落库，只许公网 https。

    入参：body 待测配置、current 当前用户。
    返回值：ModelTestResultOut，ok、耗时或归类失败原因。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层发最小对话请求验证，个人口径只公网 https
    return await service.test_model_connection(user, body, personal=True)


@router.patch(
    "/me/models/{modelId}",
    response_model=ModelOut,
    response_model_exclude_none=True,
)
async def update_personal_model(
    # 路径参数：模型标识
    modelId: str,
    # 请求体：要改的字段，Key 不传不改空串清除
    body: UpdatePersonalModelIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> ModelOut:
    """修改个人模型，地址只许公网 https，非本人或不存在 404。

    入参：modelId 模型标识、body 修改字段、session 会话、
    current 当前用户、request 请求、platform 来源端。
    返回值：修改后的 ModelOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层修改个人模型
    return await service.update_personal_model(
        session, user, modelId, body, platform, _client_ip(request)
    )


@router.delete("/me/models/{modelId}", status_code=204)
async def delete_personal_model(
    # 路径参数：模型标识
    modelId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """删除个人模型，逻辑删除 Key 作废，非本人或不存在 404。

    入参：modelId 模型标识、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：204 无内容；企业开关关闭不影响删除。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层逻辑删除个人模型
    await service.delete_personal_model(
        session, user, modelId, platform, _client_ip(request)
    )
    # 204 无响应体
    return Response(status_code=204)


@router.get("/me/memory", response_model=MemoryTextOut)
async def get_my_memory(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
) -> MemoryTextOut:
    """我的个人记忆文本框整段内容，无记录返回空字符串。

    入参：session 会话、current 当前用户。
    返回值：MemoryTextOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层读记忆文本框
    return await service.get_my_memory(session, user)


@router.put("/me/memory", response_model=MemoryTextOut)
async def update_my_memory(
    # 请求体：记忆整段文本，空字符串清空
    body: MemoryTextIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> MemoryTextOut:
    """保存个人记忆文本框整段内容，开关关时保存非空 409 清空允许。

    入参：body 记忆文本、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：保存后的 MemoryTextOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层整段保存记忆
    return await service.update_my_memory(
        session, user, body.content, platform, _client_ip(request)
    )


@router.get("/me/settings", response_model=MySettingsOut)
async def get_my_settings(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
) -> MySettingsOut:
    """我的个人设置，无记录返回契约默认值。

    入参：session 会话、current 当前用户。
    返回值：MySettingsOut。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层读个人设置
    return await service.get_my_settings(session, user)


@router.put("/me/settings", response_model=MySettingsOut)
async def update_my_settings(
    # 请求体：要改的设置字段，未传保持不变
    body: MySettingsIn,
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> MySettingsOut:
    """修改个人设置，只传要改的字段，defaultModelId 空串清除。

    入参：body 设置字段、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：修改后的 MySettingsOut，默认模型不可用 400。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层修改个人设置
    return await service.update_my_settings(
        session, user, body, platform, _client_ip(request)
    )


@router.get("/admin/settings", response_model=AdminSettingsOut)
async def get_admin_settings(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
) -> AdminSettingsOut:
    """企业设置（管理员），无记录返回契约默认值。

    入参：session 会话、admin 当前管理员。
    返回值：AdminSettingsOut。
    """
    # 业务层读企业设置，admin 仅作判权不下传
    _ = admin
    return await service.get_admin_settings(session)


@router.put("/admin/settings", response_model=AdminSettingsOut)
async def update_admin_settings(
    # 请求体：要改的企业设置字段，未传保持不变
    body: AdminSettingsIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> AdminSettingsOut:
    """修改企业设置（管理员），只传要改的字段，变更记审计立即生效。

    入参：body 设置字段、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：修改后的 AdminSettingsOut。
    """
    # 业务层修改企业设置
    return await service.update_admin_settings(
        session, admin, body, platform, _client_ip(request)
    )


@router.get("/public/settings", response_model=PublicSettingsOut)
async def get_public_settings(
    # 数据库会话
    session: DbSession,
) -> PublicSettingsOut:
    """公开企业设置（未登录可读），只暴露企业名称与自注册开关。

    入参：session 会话；不挂登录依赖，登录页未登录即可调用。
    返回值：PublicSettingsOut，仅 companyName 与 allowSelfRegister
    两字段，其余企业设置不公开；无记录返回契约默认值。
    """
    # 业务层只取两公开字段组装出参
    return await service.get_public_settings(session)

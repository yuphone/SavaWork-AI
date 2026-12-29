"""插件域接口层（plugins）。

对应契约 docs/api/paths/plugins.yaml：市场列表、我的
插件、添加移除启停、个人 MCP 与 Skills 添加编辑删除、
连通测试、OAuth 发起状态回调断开、管理员上架下架删除
与个人插件管控、工具清单刷新、工具调用记录、技能
沙箱运行与产物下载。成功直接返回数据，出错抛
ApiError 走统一 Error；本人隔离，非本人统一 404；
OAuth 回调是本域唯一匿名接口，靠 state 哈希绑定用户
与插件判权。接口层只做参数与响应转换，业务在 service。
"""

# json：技能运行 multipart 入参解析
import json
# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、表单、文件、请求头、查询与请求
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    UploadFile,
)
# 文件响应，产物下载使用
from fastapi.responses import FileResponse
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 统一业务异常
from app.core.errors import ApiError
# 账号域用户模型
from app.modules.auth.models import User
# 账号域当前用户依赖
from app.modules.auth.router import get_current_user
# 本域业务层
from app.modules.plugins import service
# 本域出入参模型
from app.modules.plugins.schemas import (
    ArtifactOut,
    OAuthStartOut,
    OAuthStatusOut,
    PluginCreateIn,
    PluginEnabledIn,
    PluginOut,
    PluginPatchIn,
    PluginTestOut,
    SkillRunOut,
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
    # 反向代理优先取 X-Forwarded-For 首段
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    # 直连取对端地址
    return request.client.host if request.client else None


# 当前登录用户依赖别名
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]


@router.get("/plugins")
async def list_market_plugins(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 类型筛选 mcp/skill
    type: str | None = Query(default=None),
    # 名称关键词
    keyword: str | None = Query(default=None, max_length=100),
    # 页码
    page: int = Query(default=1, ge=1),
    # 每页条数
    pageSize: int = Query(default=10),
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """插件市场列表，推荐在前，带个人插件全局开关。

    入参：session、current、type、keyword、page、
    pageSize、platform。返回值：分页字典。
    """
    # 解包用户并查询
    user, _device_id = current
    return await service.list_market_plugins(
        session, user, type, keyword, page, pageSize,
        platform or "desktop",
    )


@router.get("/plugins/mine")
async def list_my_plugins(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """我的插件：已添加市场插件加本人个人插件。

    入参：session、current、platform。
    返回值：含 items 与 allowPersonalPlugins。
    """
    user, _device_id = current
    return await service.list_my_plugins(
        session, user, platform or "desktop"
    )


@router.post("/plugins/personal/test", response_model=PluginTestOut)
async def test_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户，管理员上架连通复用本接口
    current: CurrentUser,
    # 待测试 MCP 配置
    body: PluginCreateIn,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginTestOut:
    """MCP 连通测试并列工具，不落库。

    入参：session、current、body、platform。
    返回值：PluginTestOut。管理员走管理员地址口径，
    员工受个人插件全局开关管控。
    """
    user, _device_id = current
    return await service.test_mcp_connection(
        session, user, body, platform or "desktop"
    )


@router.post("/plugins/personal/oauth/start", response_model=OAuthStartOut)
async def start_personal_oauth(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人 MCP 配置，OAuth 鉴权
    body: PluginCreateIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> OAuthStartOut:
    """新建个人 MCP 并发起 OAuth 授权。

    入参：session、current、body、request、platform。
    返回值：OAuthStartOut，先建待授权记录。
    """
    user, _device_id = current
    return await service.start_personal_oauth(
        session, user, body, platform or "desktop", _client_ip(request)
    )


@router.post("/plugins/personal/skills/upload", response_model=PluginOut)
async def upload_personal_skill(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 当前请求取 IP
    request: Request,
    # 上传文件，md/txt/py/zip/tar.gz
    file: UploadFile = File(...),
    # 表单名称，可选
    name: str | None = Form(default=None),
    # 表单说明，可选
    description: str | None = Form(default=None),
    # 表单版本，可选
    version: str | None = Form(default=None),
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """上传文件创建个人技能。

    入参：session、current、request、file、name、
    description、version、platform。
    返回值：已添加 PluginOut。js 明确拒绝只支持 Python。
    """
    user, _device_id = current
    # 读文件字节，大小封顶在业务层
    data = await file.read()
    return await service.create_personal_skill_upload(
        session, user, file.filename or "", data,
        name, description, version,
        platform or "desktop", _client_ip(request),
    )


@router.post("/plugins/personal/skills", response_model=PluginOut)
async def create_personal_skill(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 技能创建入参
    body: PluginCreateIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """创建个人技能，仅本人可用。

    入参：session、current、body、request、platform。
    返回值：已添加 PluginOut。类型强制 skill。
    """
    user, _device_id = current
    # 强制技能类型，防误传 mcp
    body.type = "skill"
    return await service.create_personal_plugin(
        session, user, body, platform or "desktop", _client_ip(request)
    )


@router.post("/plugins/personal", response_model=PluginOut)
async def create_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人插件创建入参
    body: PluginCreateIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """添加个人 MCP 或技能，仅本人可用。

    入参：session、current、body、request、platform。
    返回值：已添加并启用 PluginOut。
    """
    user, _device_id = current
    return await service.create_personal_plugin(
        session, user, body, platform or "desktop", _client_ip(request)
    )


@router.post(
    "/plugins/personal/{plugin_id}/oauth/start",
    response_model=OAuthStartOut,
)
async def restart_personal_oauth(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> OAuthStartOut:
    """已有个人插件重新发起 OAuth 授权。

    入参：session、current、plugin_id、request、platform。
    返回值：OAuthStartOut。
    """
    user, _device_id = current
    return await service.restart_oauth(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )


@router.get(
    "/plugins/personal/{plugin_id}/oauth/status",
    response_model=OAuthStatusOut,
)
async def get_personal_oauth_status(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 来源端
    platform: ClientPlatform = None,
) -> OAuthStatusOut:
    """查询本人 OAuth 授权状态，前端轮询用。

    入参：session、current、plugin_id、platform。
    返回值：OAuthStatusOut。
    """
    user, _device_id = current
    return await service.get_oauth_status(
        session, user, plugin_id, platform or "desktop"
    )


@router.patch("/plugins/personal/{plugin_id}", response_model=PluginOut)
async def update_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 修改入参
    body: PluginPatchIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """编辑本人个人插件。

    入参：session、current、plugin_id、body、request、
    platform。返回值：修改后 PluginOut。
    """
    user, _device_id = current
    return await service.update_personal_plugin(
        session, user, plugin_id, body,
        platform or "desktop", _client_ip(request),
    )


@router.delete("/plugins/personal/{plugin_id}")
async def delete_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """删除本人个人插件，逻辑删除。

    入参：session、current、plugin_id、request、platform。
    返回值：{ok: true}。
    """
    user, _device_id = current
    await service.delete_personal_plugin(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )
    return {"ok": True}


@router.get("/plugins/oauth/callback")
async def oauth_callback(
    # 数据库会话
    session: DbSession,
    # 当前请求取 IP
    request: Request,
    # 授权码
    code: str = Query(default=""),
    # 授权 state
    state: str = Query(default=""),
    # 来源端，浏览器跳转
    platform: ClientPlatform = None,
) -> dict:
    """OAuth 授权回调，匿名接口靠 state 绑定判权。

    入参：session、request、code、state、platform。
    返回值：{ok, pluginId, message}。
    """
    return await service.handle_oauth_callback(
        session, code, state, platform or "web", _client_ip(request)
    )


@router.get("/plugins/tool-calls")
async def list_tool_calls(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 页码
    page: int = Query(default=1, ge=1),
    # 每页条数
    pageSize: int = Query(default=10),
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """工具调用记录，本人或管理员全企业。

    入参：session、current、page、pageSize、platform。
    返回值：分页字典，参数只下发脱敏摘要。
    """
    user, _device_id = current
    return await service.list_tool_calls(
        session, user, page, pageSize, platform or "desktop"
    )


@router.get("/plugins/artifacts/{artifact_id}/download")
async def download_artifact(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 产物 ID
    artifact_id: str,
) -> FileResponse:
    """下载技能沙箱产物，本人或管理员判权。

    入参：session、current、artifact_id。
    返回值：文件响应。无权统一 404。
    """
    user, _device_id = current
    # 判权取路径
    artifact, path = await service.get_artifact_for_download(
        session, user, artifact_id
    )
    return FileResponse(
        path, filename=artifact.name,
        media_type=artifact.mime_type or "application/octet-stream",
    )


@router.post("/plugins/{plugin_id}/add", response_model=PluginOut)
async def add_market_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 市场插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """添加市场插件，添加后默认启用。

    入参：session、current、plugin_id、request、platform。
    返回值：PluginOut。
    """
    user, _device_id = current
    return await service.add_market_plugin(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )


@router.put("/plugins/{plugin_id}/enabled", response_model=PluginOut)
async def set_plugin_enabled(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 插件 ID
    plugin_id: str,
    # 启停入参
    body: PluginEnabledIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """启用或停用本人已添加插件。

    入参：session、current、plugin_id、body、request、
    platform。返回值：PluginOut。
    """
    user, _device_id = current
    return await service.set_plugin_enabled(
        session, user, plugin_id, body.enabled,
        platform or "desktop", _client_ip(request),
    )


@router.post("/plugins/{plugin_id}/refresh-tools", response_model=PluginOut)
async def refresh_plugin_tools(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """刷新 MCP 工具清单缓存。

    入参：session、current、plugin_id、request、platform。
    返回值：PluginOut。
    """
    user, _device_id = current
    return await service.refresh_plugin_tools(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )


@router.post("/plugins/{plugin_id}/oauth/start", response_model=OAuthStartOut)
async def start_market_oauth(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 市场插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> OAuthStartOut:
    """已添加市场插件发起本人 OAuth 授权。

    入参：session、current、plugin_id、request、platform。
    返回值：OAuthStartOut，令牌按人保存。
    """
    user, _device_id = current
    return await service.restart_oauth(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )


@router.post("/plugins/{plugin_id}/oauth/disconnect", response_model=PluginOut)
async def disconnect_oauth(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """断开本人 OAuth 授权，令牌作废。

    入参：session、current、plugin_id、request、platform。
    返回值：PluginOut。
    """
    user, _device_id = current
    return await service.disconnect_oauth(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )


@router.post("/plugins/{plugin_id}/run", response_model=SkillRunOut)
async def run_skill(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 技能插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 脚本入参 JSON 字符串
    input: str = Form(default="{}"),
    # 输入文件列表，可多文件
    files: list[UploadFile] = File(default=[]),
    # 来源端
    platform: ClientPlatform = None,
) -> SkillRunOut:
    """沙箱运行技能脚本，产物可下载。

    入参：session、current、plugin_id、request、input、
    files、platform。返回值：SkillRunOut。
    """
    user, _device_id = current
    # 入参 JSON 解析
    try:
        input_data = json.loads(input or "{}")
    except ValueError:
        raise ApiError(
            400, "invalid_argument", "脚本入参不是合法 JSON。",
            [{"field": "input", "message": "不是合法 JSON"}],
        ) from None
    if not isinstance(input_data, dict):
        raise ApiError(
            400, "invalid_argument", "脚本入参必须是 JSON 对象。",
            [{"field": "input", "message": "必须是对象"}],
        )
    # 输入文件读字节
    input_files = [
        (item.filename or "", await item.read()) for item in files
    ]
    # 沙箱运行
    run, artifacts, outcome = await service.run_skill(
        session, user, plugin_id, input_data, input_files,
        platform or "desktop", _client_ip(request),
    )
    # 组装出参
    return SkillRunOut(
        id=run.id,
        pluginId=run.plugin_id,
        skillVersion=run.skill_version,
        status=run.status,
        outputSummary=run.output_summary,
        errorMessage=run.error_message,
        networkIsolated=bool(run.network_isolated),
        durationMs=run.duration_ms,
        artifacts=[
            ArtifactOut(
                id=item.id, name=item.name,
                mimeType=item.mime_type, sizeBytes=item.size_bytes,
            )
            for item in artifacts
        ],
        artifactNotice=outcome.artifact_notice or None,
        createdAt=service._iso_utc(run.created_at),
    )


@router.get("/plugins/{plugin_id}", response_model=PluginOut)
async def get_plugin_detail(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """插件详情，可见性判定后下发。

    入参：session、current、plugin_id、platform。
    返回值：PluginOut。
    """
    user, _device_id = current
    return await service.get_plugin_detail(
        session, user, plugin_id, platform or "desktop"
    )


@router.delete("/plugins/{plugin_id}")
async def remove_my_plugin(
    # 数据库会话
    session: DbSession,
    # 当前登录用户
    current: CurrentUser,
    # 市场插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """移除已添加市场插件，逻辑删除。

    入参：session、current、plugin_id、request、platform。
    返回值：{ok: true}。
    """
    user, _device_id = current
    await service.remove_my_plugin(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )
    return {"ok": True}


@router.get("/admin/plugins")
async def list_admin_plugins(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 类型筛选
    type: str | None = Query(default=None),
    # 名称关键词
    keyword: str | None = Query(default=None, max_length=100),
    # 页码
    page: int = Query(default=1, ge=1),
    # 每页条数
    pageSize: int = Query(default=10),
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """管理员插件全量列表，含已下架项。

    入参：session、current、type、keyword、page、
    pageSize、platform。返回值：分页字典。
    """
    user, _device_id = current
    return await service.list_admin_plugins(
        session, user, type, keyword, page, pageSize,
        platform or "desktop",
    )


@router.post("/admin/plugins", response_model=PluginOut)
async def create_admin_plugin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 上架入参
    body: PluginCreateIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """管理员上架 MCP 或 Skill 到市场。

    入参：session、current、body、request、platform。
    返回值：已上架 PluginOut。
    """
    user, _device_id = current
    return await service.create_admin_plugin(
        session, user, body, platform or "desktop", _client_ip(request)
    )


@router.get("/admin/plugins/personal")
async def list_admin_personal_plugins(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 类型筛选
    type: str | None = Query(default=None),
    # 名称关键词
    keyword: str | None = Query(default=None, max_length=100),
    # 页码
    page: int = Query(default=1, ge=1),
    # 每页条数
    pageSize: int = Query(default=10),
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """全企业个人插件清单，含添加人。

    入参：session、current、type、keyword、page、
    pageSize、platform。返回值：分页字典，不含密钥。
    """
    user, _device_id = current
    return await service.list_admin_personal_plugins(
        session, user, type, keyword, page, pageSize,
        platform or "desktop",
    )


@router.post(
    "/admin/plugins/personal/{plugin_id}/disable",
    response_model=PluginOut,
)
async def disable_admin_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """管理员单独停用某个人插件并通知添加人。

    入参：session、current、plugin_id、request、platform。
    返回值：PluginOut，停用立即生效。
    """
    user, _device_id = current
    return await service.set_admin_personal_disabled(
        session, user, plugin_id, True,
        platform or "desktop", _client_ip(request),
    )


@router.post(
    "/admin/plugins/personal/{plugin_id}/enable",
    response_model=PluginOut,
)
async def enable_admin_personal_plugin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 个人插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """管理员恢复某个人插件并通知添加人。

    入参：session、current、plugin_id、request、platform。
    返回值：PluginOut。
    """
    user, _device_id = current
    return await service.set_admin_personal_disabled(
        session, user, plugin_id, False,
        platform or "desktop", _client_ip(request),
    )


@router.patch("/admin/plugins/{plugin_id}", response_model=PluginOut)
async def update_admin_plugin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 上架插件 ID
    plugin_id: str,
    # 修改入参
    body: PluginPatchIn,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> PluginOut:
    """管理员修改上架插件，含上下架与技能新版。

    入参：session、current、plugin_id、body、request、
    platform。返回值：PluginOut。
    """
    user, _device_id = current
    return await service.update_admin_plugin(
        session, user, plugin_id, body,
        platform or "desktop", _client_ip(request),
    )


@router.delete("/admin/plugins/{plugin_id}")
async def delete_admin_plugin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    current: CurrentUser,
    # 上架插件 ID
    plugin_id: str,
    # 当前请求取 IP
    request: Request,
    # 来源端
    platform: ClientPlatform = None,
) -> dict:
    """管理员删除上架插件，逻辑删除并通知员工。

    入参：session、current、plugin_id、request、platform。
    返回值：{ok: true}。
    """
    user, _device_id = current
    await service.delete_admin_plugin(
        session, user, plugin_id, platform or "desktop",
        _client_ip(request),
    )
    return {"ok": True}

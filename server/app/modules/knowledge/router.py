"""知识库资料域接口层（knowledge）。

对应契约 docs/api/paths/knowledge.yaml 全部接口，路径挂在
/api/v1 下：资料列表、上传、分类列表、回收站列表、详情、
修改、删除进回收站、恢复、手动物理删除、更新版本、
重新处理、解析进度、下载。接口层只做参数与响应转换，
业务规则在 service，成功直接返回数据，出错抛 ApiError
走统一 Error。管理员接口复用权限域管理员校验依赖（403，
以数据库当前 role 判权），详情与下载登录后走判权无权 404，
每请求来源端读 X-Client-Platform 头传入业务层记录。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、表单文件、查询参数与响应类型
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
)
# 文件流响应，下载原文件用
from fastapi.responses import FileResponse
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
from app.modules.knowledge import service
# 本域出入参模型
from app.modules.knowledge.schemas import (
    CategoryListOut,
    DocumentOut,
    DocumentParseStatusOut,
    RecycleBinDocumentOut,
    ReprocessIn,
    UpdateDocumentIn,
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


# 当前登录用户依赖别名，详情与下载判权接口复用
CurrentUser = Annotated[tuple[User, str | None], Depends(get_current_user)]
# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 来源端请求头别名，契约每请求必带，缺失时业务层回落默认端
ClientPlatform = Annotated[str | None, Header(alias="X-Client-Platform")]
# 页码查询参数别名，从 1 开始
PageQuery = Annotated[int, Query(ge=1)]
# 每页条数查询参数别名，五档之一业务层归一化
PageSizeQuery = Annotated[int, Query()]


@router.get("/documents", response_model=PageResult[DocumentOut])
async def list_documents(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 状态筛选：pending_parse/processing/ready/failed
    status: str | None = None,
    # 分类筛选：分类名称
    category: str | None = None,
    # 可见范围筛选：company/roles/users/admin_only
    visibilityType: str | None = None,
    # 名称搜索关键词
    keyword: str | None = None,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，10/20/30/50/100
    pageSize: PageSizeQuery = 10,
) -> PageResult[DocumentOut]:
    """资料列表（管理员），筛选组合与页码分页。

    入参：session 会话、admin 管理员、status/category/
    visibilityType/keyword 筛选、page/pageSize 分页。
    返回值：分页 Document 列表，已删除不出现。
    """
    # 业务层查列表
    return await service.list_documents(
        session, status, category, visibilityType, keyword, page, pageSize
    )


@router.post("/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 资料文件，multipart 字段 file，格式不限单文件上限 200MB
    file: UploadFile = File(...),
    # 可见范围 JSON 字符串，multipart 字段 visibility，必填业务层校验
    visibility: str | None = Form(None),
    # 分类，multipart 字段 category，可选
    category: str | None = Form(None),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> DocumentOut:
    """上传资料（管理员），必须选择可见范围，上传后待解析。

    入参：session 会话、admin 管理员、request 请求、file 文件、
    visibility 可见范围 JSON 字符串、category 分类、platform 来源端。
    返回值：201 Document，未选范围或超大小 400。
    """
    # 业务层上传落库
    return await service.create_document(
        session, admin, file, visibility, category,
        platform, _client_ip(request),
    )


@router.get("/documents/categories", response_model=CategoryListOut)
async def list_document_categories(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
) -> CategoryListOut:
    """资料分类列表（管理员），已有分类去重供选择。

    入参：session 会话、admin 管理员。
    返回值：分类名称列表。
    说明：本路由须在 /documents/{documentId} 之前声明，
    否则 categories 会被当作资料 ID 匹配。
    """
    # 业务层查分类列表
    return await service.list_categories(session)


@router.get(
    "/documents/recycle-bin", response_model=PageResult[RecycleBinDocumentOut]
)
async def list_recycle_bin(
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 页码，从 1 开始
    page: PageQuery = 1,
    # 每页条数，10/20/30/50/100
    pageSize: PageSizeQuery = 10,
) -> PageResult[RecycleBinDocumentOut]:
    """回收站列表（管理员），删除保留 30 天期满自动物理删除。

    入参：session 会话、admin 管理员、page/pageSize 分页。
    返回值：分页 RecycleBinDocument 列表，按删除时间倒序，
    带到期时间与剩余天数。
    说明：本路由须在 /documents/{documentId} 之前声明，
    否则 recycle-bin 会被当作资料 ID 匹配。
    """
    # 业务层查回收站列表
    return await service.list_recycle_bin(session, page, pageSize)


@router.get("/documents/{documentId}", response_model=DocumentOut)
async def get_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
) -> DocumentOut:
    """资料详情，管理员或有可见权限的员工可看，无权 404。

    入参：documentId 资料标识、session 会话、current 当前用户。
    返回值：Document 详情。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层判权取详情
    return await service.get_document(session, user, documentId)


@router.patch("/documents/{documentId}", response_model=DocumentOut)
async def update_document(
    # 路径参数：资料标识
    documentId: str,
    # 请求体：名称、分类、可见范围，未传不改
    body: UpdateDocumentIn,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> DocumentOut:
    """修改资料信息（管理员），改范围立即生效。

    入参：documentId 资料标识、body 修改内容、session 会话、
    admin 管理员、request 请求、platform 来源端。
    返回值：修改后的 Document，不存在 404。
    """
    # 业务层修改资料
    return await service.update_document(
        session, admin, documentId, body, platform, _client_ip(request)
    )


@router.delete("/documents/{documentId}", status_code=204)
async def delete_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """删除资料（管理员），逻辑删除进回收站保留 30 天。

    入参：documentId 资料标识、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：204 无内容，不存在 404。保留期内可恢复或手动
    物理删除，期满自动物理删除。
    """
    # 业务层逻辑删除
    await service.delete_document(
        session, admin, documentId, platform, _client_ip(request)
    )
    # 返回 204
    return Response(status_code=204)


@router.post(
    "/documents/{documentId}/restore", response_model=DocumentOut
)
async def restore_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> DocumentOut:
    """恢复回收站资料（管理员），可见名单一并恢复、任务不复活。

    入参：documentId 资料标识、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：恢复后的 Document；不存在 404，未删除（不在
    回收站）409。
    """
    # 业务层恢复资料
    return await service.restore_document(
        session, admin, documentId, platform, _client_ip(request)
    )


@router.delete("/documents/{documentId}/purge", status_code=204)
async def purge_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> Response:
    """手动立即物理删除回收站资料（管理员），不可恢复。

    入参：documentId 资料标识、session 会话、admin 管理员、
    request 请求、platform 来源端。
    返回值：204 无内容；不存在 404，未删除资料 409（须先
    删除进回收站）；磁盘文件删失败 500 且资料仍在回收站
    可重试。
    """
    # 业务层物理删除
    await service.purge_document(
        session, admin, documentId, platform, _client_ip(request)
    )
    # 返回 204
    return Response(status_code=204)


@router.put("/documents/{documentId}/content", response_model=DocumentOut)
async def update_document_content(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 新版本文件，multipart 字段 file
    file: UploadFile = File(...),
    # 来源端请求头
    platform: ClientPlatform = None,
) -> DocumentOut:
    """更新资料版本（管理员），版本号加一名称随新文件。

    入参：documentId 资料标识、session 会话、admin 管理员、
    request 请求、file 新文件、platform 来源端。
    返回值：更新后的 Document，状态回待解析。
    """
    # 业务层更新版本
    return await service.update_document_content(
        session, admin, documentId, file, platform, _client_ip(request)
    )


@router.post("/documents/{documentId}/reprocess", response_model=DocumentOut)
async def reprocess_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前管理员
    admin: CurrentAdmin,
    # 当前请求，取来源 IP
    request: Request,
    # 请求体：重新处理范围，缺省 parse，可不传
    body: ReprocessIn | None = None,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> DocumentOut:
    """重新处理资料（管理员），按 scope 重新解析或只补摘要。

    入参：documentId 资料标识、session 会话、admin 管理员、
    request 请求、body 范围（parse/summary/both，缺省 parse）、
    platform 来源端。
    返回值：重新处理后的 Document，已在队列重复触发 409。
    """
    # 业务层按范围重新处理
    return await service.reprocess_document(
        session, admin, documentId, platform, _client_ip(request),
        body.scope if body else "parse",
    )


@router.get(
    "/documents/{documentId}/parse-status",
    response_model=DocumentParseStatusOut,
)
async def get_document_parse_status(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
) -> DocumentParseStatusOut:
    """查询资料解析与摘要进度，可见权限放行、无权 404。

    入参：documentId 资料标识、session 会话、current 当前用户。
    返回值：解析与摘要进度，供列表徽标与详情轮询。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层判权取进度
    return await service.get_document_parse_status(session, user, documentId)


@router.get("/documents/{documentId}/download")
async def download_document(
    # 路径参数：资料标识
    documentId: str,
    # 数据库会话
    session: DbSession,
    # 当前登录用户与设备
    current: CurrentUser,
    # 当前请求，取来源 IP
    request: Request,
    # 来源端请求头
    platform: ClientPlatform = None,
) -> FileResponse:
    """下载资料原文件，判权后出当前版本文件流并记审计。

    入参：documentId 资料标识、session 会话、current 当前用户、
    request 请求、platform 来源端。
    返回值：原文件附件响应，中文文件名按 RFC 5987 编码；
    无权或不存在 404。
    """
    # 解包当前用户
    user, _device_id = current
    # 业务层判权并取文件路径、下载名与 MIME
    path, filename, media_type = await service.download_document(
        session, user, documentId, platform, _client_ip(request)
    )
    # 返回附件文件流
    return FileResponse(path, media_type=media_type, filename=filename)

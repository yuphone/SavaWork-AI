"""知识库资料域业务层（knowledge）。

承载契约 docs/api/paths/knowledge.yaml 全部接口的业务规则，
依据 docs/serve/knowledge-plan.md 第三节 23 条与第十节八条拍板，
及 docs/serve/recycle-bin-plan.md 回收站口径：
上传必选可见范围四档、格式不限单文件 200MB、可执行文件隔离存放
不执行不解析、上传后待解析 pending_parse 并排 parse 任务、
个人授权叠加判权含 admin_only、重复内容允许各自独立、
更新版本名称类型都可换名称随新文件、分类空字符串清空、
多文件由前端逐个调用本单文件接口、删资料申请授权保留批准 409、
删除进回收站保留 30 天可恢复、手动或到期自动物理删除。
解析由 MinerU 独立服务对接（parse_service）：上传更新重新处理后
派 Redis 队列，元素整批换版落库、图片表格摘要后台异步补；
向量化与检索属后续批次。
默认逻辑删除（回收站物理删除为例外）、来源端标记、审计与业务
同一事务，出错抛 ApiError
走统一 Error。接口层只做参数与响应转换，跨域判权经权限域
业务层对外函数，不直查权限域表。
"""

# asyncio：回收站自动清理后台 worker 循环
import asyncio
# json：上传 multipart 里 visibility JSON 字符串解析
import json
# logging：下载文件丢失等内部异常记录
import logging
# math：回收站剩余天数向上取整
import math
# mimetypes：按扩展名兜底推断 MIME 类型
import mimetypes
# re：文件名扩展名清洗
import re
# uuid：不透明字符串 ID 生成
import uuid
# datetime：UTC 时间计算，库表存 naive UTC
from datetime import datetime, timedelta, timezone
# pathlib.Path：文件名取末段与扩展名
from pathlib import Path

# pydantic 校验异常：visibility 结构校验失败转 details
from pydantic import ValidationError
# SQLAlchemy 查询构造、聚合与条件更新
from sqlalchemy import delete, func, or_, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置：单文件大小上限与可执行扩展名清单
from app.core.config import get_settings
# 统一业务异常
from app.core.errors import ApiError
# 分页工具：响应模型、每页条数归一化、偏移量
from app.core.pagination import PageResult, normalize_page_size, page_offset
# 文件存储共享层：流式保存、下载路径、回滚删除
from app.core import storage
# 账号域数据层模型：用户、文件记录、审计复用，不重复映射
from app.modules.auth.models import AuditLog, FileRecord, User
# 本域数据层模型
from app.modules.knowledge.models import (
    Document,
    DocumentCategory,
    DocumentElement,
    DocumentVersion,
    DocumentVisibilityRole,
    DocumentVisibilityUser,
    IngestionTask,
)
# 本域出入参模型
from app.modules.knowledge.schemas import (
    CategoryListOut,
    DocumentOut,
    DocumentParseStatusOut,
    RecycleBinDocumentOut,
    UpdateDocumentIn,
    UploadedByOut,
    VisibilityScope,
)
# 解析对接业务层：派单、摘要任务与状态流转，上传更新重新处理后调用
from app.modules.knowledge import parse_service
# 权限域业务层对外判权函数：员工角色、名单校验、个人授权有效性
from app.modules.permissions import service as permissions_service

# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()

# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# 处理状态可选值，列表筛选校验用
ALLOWED_STATUSES = {"pending_parse", "processing", "ready", "failed"}
# 可见范围类型可选值，列表筛选校验用
ALLOWED_VISIBILITY_TYPES = {"company", "roles", "users", "admin_only"}
# 分类名称长度上限，与库表 varchar(100) 一致
CATEGORY_MAX_LENGTH = 100
# 资料名称长度上限，与库表 title varchar(500) 一致
NAME_MAX_LENGTH = 500


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 doc、fil、ver、cat、dvr、dvu、ing
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀，三字母加下划线加 32 位十六进制总长 36，
    不超各表 varchar(36)。
    返回值：前缀加下划线加 32 位十六进制。
    """
    # uuid4 十六进制拼前缀
    return f"{prefix}_{uuid.uuid4().hex}"


def _normalize_platform(
    # 请求头 X-Client-Platform 的原始值，可为空
    platform: str | None,
) -> str:
    """归一化来源端标记。

    入参：platform 原始来源端。
    返回值：desktop/web/mobile 之一，缺失或非法回落 desktop 保证落库非空。
    """
    # 统一小写去空格后校验
    value = (platform or "").strip().lower()
    # 合法原样返回，非法回落默认端
    return value if value in ALLOWED_PLATFORMS else "desktop"


def _iso_utc(
    # 库表 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库表 UTC 时间转 ISO 8601 带时区字符串。

    入参：value naive UTC 时间。
    返回值：带 +00:00 的 ISO 字符串，空值返回 None 供出参省略。
    """
    # 空值返回 None
    if value is None:
        return None
    # 补 UTC 时区标记后输出 ISO 格式
    return value.replace(tzinfo=timezone.utc).isoformat()


async def _audit(
    # 数据库会话
    session: AsyncSession,
    # 操作人用户 ID，系统自动操作（如回收站到期清理）为 None
    actor_user_id: str | None,
    # 操作类型，如 knowledge.document_upload
    action: str,
    # 来源端标记，系统自动操作为 None
    platform: str | None,
    # 目标类型，本域恒为 document，拒绝上传无资料时也记 document
    target_type: str,
    # 目标 ID，拒绝上传尚无资料时为空字符串
    target_id: str,
    # 操作 IP，可为空
    ip_address: str | None,
    # 操作详情字典，记文件名大小范围版本号，不记文件内容，可为空
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方与业务变更同一事务提交。

    入参：session 会话、actor_user_id 操作人、action 操作类型、
    platform 来源端、target_type/target_id 目标、ip_address 操作 IP、
    detail 关键变更详情。
    出参：无。
    """
    # 当前时间，审计各时间字段共用
    now = _now()
    # 组装审计记录并加入会话
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            # 无目标时存空，审计表 target_id 可空
            target_id=target_id or None,
            platform=platform,
            ip_address=ip_address,
            detail=detail,
            created_at=now,
            updated_at=now,
            # created_platform 非空列，系统自动操作回落 desktop 占位，
            # 与真人操作的区分看 actor 与 detail，不靠此字段
            created_platform=platform or "desktop",
        )
    )


async def _audit_rejected_upload(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 来源端标记
    platform: str,
    # 操作 IP，可为空
    ip_address: str | None,
    # 拒绝原因人话说明
    reason: str,
    # 上传文件名，可为空
    filename: str | None,
) -> None:
    """记录被拒绝的上传并单独提交审计，随后由调用方抛错。

    入参：session 会话、admin 操作人、platform 来源端、
    ip_address 操作 IP、reason 拒绝原因、filename 文件名。
    出参：无。先回滚未提交的业务变更，只提交审计一条，
    保证超大小/范围校验拒绝可追溯且不带入半成品数据。
    """
    # 回滚前先取操作人 ID：回滚会使会话对象过期，
    # 之后再读 admin.id 会触发同步懒加载在异步会话里报错
    admin_id = admin.id
    # 回滚本次请求未提交的业务变更
    await session.rollback()
    # 写拒绝审计，动作名与实现说明一致
    await _audit(
        session, admin_id, "knowledge.document_upload_rejected", platform,
        "document", "", ip_address,
        {"reason": reason, "filename": filename},
    )
    # 单独提交审计
    await session.commit()


def _clean_filename(
    # 上传原始文件名，可为空
    original_name: str | None,
) -> str:
    """清洗上传文件名作为资料名称。

    入参：original_name 原始文件名。
    返回值：去路径段与首尾空格后的名称，超长截到 500 字。
    异常：清洗后为空抛 400。
    """
    # 统一路径分隔符后取末段，防客户端带路径
    name = (original_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    # 无文件名拒绝，资料必须有名称展示与下载
    if not name:
        raise ApiError(
            400, "invalid_argument", "文件名为空，不能上传",
            [{"field": "file", "message": "文件名为空"}],
        )
    # 超库表长度截断，保留可展示名称
    return name[:NAME_MAX_LENGTH]


def _file_extension(
    # 清洗后的资料名称
    filename: str,
) -> str:
    """取文件扩展名用于存储键与隔离判定。

    入参：filename 资料名称。
    返回值：小写扩展名含点如 .docx，无扩展名或含非法字符返回空串。
    说明：只保留字母数字，原始文件名不进存储路径防穿越与重名。
    """
    # 取最后一个点后的后缀
    suffix = Path(filename).suffix.lower()
    # 后缀只认字母数字且长度合理，其余不用
    if suffix and re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        return suffix
    # 无合法扩展名
    return ""


def _is_quarantined(
    # 清洗后的资料名称，取扩展名判定
    filename: str,
    # 文件头采样字节，魔数判定
    head: bytes,
) -> bool:
    """判断文件是否可执行需隔离存放。

    入参：filename 资料名称、head 文件头采样。
    返回值：True 隔离（files.quarantined=1、不排解析、不执行），
    False 正常。格式不限不拒绝上传，本判断只决定隔离；
    扩展名清单走配置，魔数防改后缀冒充文档。
    """
    # 配置清单解析：逗号分隔、去点小写，配置为空回落内置常用清单
    configured = {
        item.strip().lower().lstrip(".")
        for item in (settings.executable_extensions or "").split(",")
        if item.strip()
    }
    # 配置被清空时用内置清单兜底，隔离口径不因配置误删失效
    extensions = configured or {
        "exe", "dll", "com", "scr", "msi", "bat", "cmd", "sh", "jar",
    }
    # 扩展名命中清单即隔离
    if _file_extension(filename).lstrip(".") in extensions:
        return True
    # PE 可执行文件头 MZ，改后缀也识别
    if head.startswith(b"MZ"):
        return True
    # ELF 可执行文件头
    if head.startswith(b"\x7fELF"):
        return True
    # Mach-O 与 Java class 文件头（含胖二进制）
    if head[:4] in (
        b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
        b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    ):
        return True
    # 脚本头 shebang，去掉 UTF-8 BOM 后判断
    if head.lstrip(b"\xef\xbb\xbf").startswith(b"#!"):
        return True
    # 其余格式正常入库待解析
    return False


def is_executable_file(
    # 清洗后的文件名，取扩展名判定
    filename: str,
    # 文件头采样字节，魔数判定
    head: bytes,
) -> bool:
    """内部接口：判断文件是否可执行需隔离，供聊天附件复用。

    入参：filename 文件名、head 文件头采样。
    返回值：True 隔离且绝不执行；聊天附件只作静态文本解读，
    知识库资料不解析不进上下文，两域共用同一判定口径。
    """
    # 复用本域隔离判定，不复制第二份清单与魔数
    return _is_quarantined(filename, head)


def _max_upload_bytes() -> int:
    """取单文件上传大小上限字节数。

    返回值：配置 MB 数换算字节，配置非法时按契约 200MB 兜底。
    """
    # 配置 MB 数，下限保护防配成 0 导致全拒
    megabytes = settings.document_max_upload_mb or 200
    # 换算字节
    return max(1, megabytes) * 1024 * 1024


async def _validate_visibility(
    # 数据库会话
    session: AsyncSession,
    # 可见范围结构
    scope: VisibilityScope,
) -> VisibilityScope:
    """校验可见范围名单并归一化。

    入参：session 会话、scope 可见范围。
    返回值：归一化后的范围：roles 只带去重 roleIds、users 只带
    去重 userIds、company/admin_only 不带名单。
    异常：roles/users 名单为空抛 400；名单含不存在或已删除角色、
    不存在或已注销员工整单 400 并在 details 指出问题 ID。
    """
    # 指定角色档：名单必填非空
    if scope.type == "roles":
        # 去空去重保序
        role_ids = list(dict.fromkeys(
            item.strip() for item in (scope.roleIds or []) if item and item.strip()
        ))
        # 空名单拒绝，不选范围不入库
        if not role_ids:
            raise ApiError(
                400, "invalid_argument", "可见范围为指定角色时必须选择角色",
                [{"field": "visibility.roleIds", "message": "必须选择至少一个角色"}],
            )
        # 经权限域校验角色存在且未删除
        await permissions_service.validate_role_ids(session, role_ids)
        # 返回只带角色名单的范围
        return VisibilityScope(type="roles", roleIds=role_ids)
    # 指定人档：名单必填非空
    if scope.type == "users":
        # 去空去重保序
        user_ids = list(dict.fromkeys(
            item.strip() for item in (scope.userIds or []) if item and item.strip()
        ))
        # 空名单拒绝
        if not user_ids:
            raise ApiError(
                400, "invalid_argument", "可见范围为指定人时必须选择员工",
                [{"field": "visibility.userIds", "message": "必须选择至少一名员工"}],
            )
        # 经权限域校验员工存在且未注销，停用允许
        await permissions_service.validate_user_ids(session, user_ids)
        # 返回只带人员名单的范围
        return VisibilityScope(type="users", userIds=user_ids)
    # 全公司/仅管理员不带名单，带了也忽略
    return VisibilityScope(type=scope.type)


def _parse_visibility_raw(
    # multipart 里的 visibility JSON 字符串，可为空
    raw: str | None,
) -> VisibilityScope:
    """解析上传的可见范围 JSON 字符串。

    入参：raw JSON 字符串，如 {"type":"roles","roleIds":["rol_..."]}。
    返回值：VisibilityScope 结构，名单有效性另行校验。
    异常：缺失、非 JSON、结构不合契约抛 400 并在 details 指出问题。
    """
    # 未选可见范围不予入库，上传必选
    if not raw or not raw.strip():
        raise ApiError(
            400, "invalid_argument", "上传必须选择可见范围",
            [{"field": "visibility", "message": "可见范围必填"}],
        )
    try:
        # 解析 JSON 字符串
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        # 非 JSON 直接拒绝
        raise ApiError(
            400, "invalid_argument", "可见范围格式不正确，应为 JSON 字符串",
            [{"field": "visibility", "message": "可见范围应为 JSON 字符串"}],
        ) from None
    try:
        # 按契约结构校验，type 枚举与名单类型在此拦
        return VisibilityScope.model_validate(parsed)
    except ValidationError as exc:
        # 校验明细逐字段转 details
        details = [
            {
                "field": "visibility." + ".".join(str(part) for part in error["loc"]),
                "message": error["msg"],
            }
            for error in exc.errors()
        ]
        # 结构不合契约拒绝
        raise ApiError(400, "invalid_argument", "可见范围不正确", details) from None


def _clean_category_name(
    # 分类原始文本，可为空
    category: str | None,
) -> str | None:
    """清洗分类名称。

    入参：category 分类文本。
    返回值：去首尾空格后的分类名，空返回 None 表示未分类。
    异常：超 100 字抛 400。
    """
    # 去首尾空格，空按未分类
    name = (category or "").strip()
    # 空分类返回 None
    if not name:
        return None
    # 超库表长度拒绝
    if len(name) > CATEGORY_MAX_LENGTH:
        raise ApiError(
            400, "invalid_argument", "分类名称不能超过 100 字",
            [{"field": "category", "message": "分类名称不能超过 100 字"}],
        )
    # 返回清洗后分类名
    return name


async def _resolve_category(
    # 数据库会话
    session: AsyncSession,
    # 清洗后的分类名，可为空
    category_name: str | None,
    # 来源端标记，新建或复活分类时记录
    platform: str,
) -> str | None:
    """按名称找分类，没有就新建，返回分类 ID。

    入参：session 会话、category_name 分类名、platform 来源端。
    返回值：分类 ID，未分类返回 None。只 add 不提交，
    与资料变更同一事务；曾逻辑删除的同名分类复活复用。
    """
    # 未分类不建行
    if not category_name:
        return None
    # 按名称查分类，含已删除以便复活
    result = await session.execute(
        select(DocumentCategory)
        .where(DocumentCategory.name == category_name)
        .order_by(DocumentCategory.created_at.asc())
    )
    # 取最早一条同名分类
    category = result.scalars().first()
    # 当前时间
    now = _now()
    # 已有分类：已删除则复活，返回其 ID
    if category is not None:
        if category.deleted_at is not None:
            category.deleted_at = None
            category.updated_at = now
            category.updated_platform = platform
        return category.id
    # 新建分类行
    category = DocumentCategory(
        id=_new_id("cat"),
        name=category_name,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话待同一事务提交
    session.add(category)
    # 返回新分类 ID
    return category.id


async def _visibility_rows(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID 列表
    document_ids: list[str],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """批量查资料可见名单。

    入参：session 会话、document_ids 资料 ID 列表。
    返回值：(资料 ID 到角色 ID 列表, 资料 ID 到人员 ID 列表)，
    只算未删除名单行；角色已删时名单行仍在，出参照常带 ID
    供前端标注已删除角色，判权时角色集合不含已删角色自然不匹配。
    """
    # 空列表直接返回空字典
    if not document_ids:
        return {}, {}
    # 查可见角色名单
    role_result = await session.execute(
        select(DocumentVisibilityRole.document_id, DocumentVisibilityRole.role_id)
        .where(
            DocumentVisibilityRole.document_id.in_(document_ids),
            DocumentVisibilityRole.deleted_at.is_(None),
        )
        .order_by(DocumentVisibilityRole.created_at.asc())
    )
    # 按资料归组角色 ID
    role_map: dict[str, list[str]] = {}
    for document_id, role_id in role_result.all():
        role_map.setdefault(document_id, []).append(role_id)
    # 查可见人员名单
    user_result = await session.execute(
        select(DocumentVisibilityUser.document_id, DocumentVisibilityUser.user_id)
        .where(
            DocumentVisibilityUser.document_id.in_(document_ids),
            DocumentVisibilityUser.deleted_at.is_(None),
        )
        .order_by(DocumentVisibilityUser.created_at.asc())
    )
    # 按资料归组人员 ID
    user_map: dict[str, list[str]] = {}
    for document_id, user_id in user_result.all():
        user_map.setdefault(document_id, []).append(user_id)
    # 返回两份名单映射
    return role_map, user_map


async def _documents_out(
    # 数据库会话
    session: AsyncSession,
    # 资料数据层对象列表
    documents: list[Document],
) -> list[DocumentOut]:
    """批量把资料对象映射为契约 Document 出参。

    入参：session 会话、documents 资料列表。
    返回值：DocumentOut 列表，顺序与入参一致。size/version 取
    当前版本文件，category 查分类名，uploadedBy 取上传人当前姓名，
    quarantined 取当前版本文件隔离标记，chunkCount 本期恒为 0
    （解析切片后期统计）。
    """
    # 空列表直接返回
    if not documents:
        return []
    # 资料 ID 列表，名单批量查用
    document_ids = [doc.id for doc in documents]
    # 可见名单映射
    role_map, user_map = await _visibility_rows(session, document_ids)
    # 分类 ID 集合
    category_ids = {doc.category_id for doc in documents if doc.category_id}
    # 分类 ID 到名称映射
    category_names: dict[str, str] = {}
    if category_ids:
        # 批量查未删除分类名
        result = await session.execute(
            select(DocumentCategory.id, DocumentCategory.name).where(
                DocumentCategory.id.in_(category_ids),
                DocumentCategory.deleted_at.is_(None),
            )
        )
        # 组装映射
        category_names = {row[0]: row[1] for row in result.all()}
    # 当前版本 ID 集合
    version_ids = {doc.current_version_id for doc in documents if doc.current_version_id}
    # 版本 ID 到版本对象映射
    versions: dict[str, DocumentVersion] = {}
    if version_ids:
        # 批量查当前版本
        result = await session.execute(
            select(DocumentVersion).where(DocumentVersion.id.in_(version_ids))
        )
        # 组装映射
        versions = {version.id: version for version in result.scalars().all()}
    # 当前版本文件 ID 集合
    file_ids = {version.file_id for version in versions.values()}
    # 文件 ID 到大小映射
    file_sizes: dict[str, int] = {}
    # 文件 ID 到隔离标记映射，当前版本文件决定资料是否隔离
    file_quarantined: dict[str, bool] = {}
    if file_ids:
        # 批量查文件大小与隔离标记
        result = await session.execute(
            select(
                FileRecord.id, FileRecord.size_bytes, FileRecord.quarantined
            ).where(FileRecord.id.in_(file_ids))
        )
        # 组装映射
        for row in result.all():
            file_sizes[row[0]] = row[1]
            file_quarantined[row[0]] = bool(row[2])
    # 上传人 ID 集合
    uploader_ids = {doc.uploader_user_id for doc in documents}
    # 上传人 ID 到当前姓名映射，含已注销上传人保展示
    uploader_names: dict[str, str] = {}
    if uploader_ids:
        # 批量查上传人姓名
        result = await session.execute(
            select(User.id, User.display_name).where(User.id.in_(uploader_ids))
        )
        # 组装映射，姓名为空给空字符串
        uploader_names = {row[0]: row[1] or "" for row in result.all()}
    # 逐份组装出参
    items: list[DocumentOut] = []
    for doc in documents:
        # 当前版本对象，正常数据必有，缺失时版本号与大小兜底
        version = versions.get(doc.current_version_id or "")
        # 可见范围结构，按档带名单
        scope = VisibilityScope(
            type=doc.visibility,  # type: ignore[arg-type]
            roleIds=role_map.get(doc.id, []) if doc.visibility == "roles" else None,
            userIds=user_map.get(doc.id, []) if doc.visibility == "users" else None,
        )
        # 组装单份出参
        items.append(
            DocumentOut(
                id=doc.id,
                name=doc.title,
                size=file_sizes.get(version.file_id, 0) if version else 0,
                category=category_names.get(doc.category_id or ""),
                status=doc.status,
                failureReason=doc.process_error,
                failureCode=doc.failure_code,
                parseTier=doc.parse_tier,
                pageCount=doc.page_count,
                elementCount=doc.element_count,
                summaryStatus=doc.summary_status or "pending",
                summaryDoneCount=doc.summary_done_count or 0,
                summaryTotalCount=doc.summary_total_count or 0,
                indexStatus=getattr(doc, 'index_status', None) or 'pending',
                indexDoneCount=getattr(doc, 'index_done_count', 0) or 0,
                indexTotalCount=getattr(doc, 'index_total_count', 0) or 0,
                parsedAt=_iso_utc(doc.parsed_at),
                quarantined=(
                    file_quarantined.get(version.file_id, False)
                    if version
                    else False
                ),
                chunkCount=0,
                version=version.version_no if version else 1,
                visibility=scope,
                uploadedBy=UploadedByOut(
                    id=doc.uploader_user_id,
                    name=uploader_names.get(doc.uploader_user_id, ""),
                ),
                uploadedAt=_iso_utc(doc.created_at) or "",
                updatedAt=_iso_utc(doc.updated_at) or "",
                platform=doc.created_platform or "desktop",
            )
        )
    # 返回出参列表
    return items


async def _get_document(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID
    document_id: str,
) -> Document:
    """按 ID 查未删除资料，不存在抛 404。

    入参：session 会话、document_id 资料 ID。
    返回值：Document 对象。
    异常：不存在或已逻辑删除抛 404，管理员接口用。
    """
    # 按主键且未逻辑删除查询
    result = await session.execute(
        select(Document).where(
            Document.id == document_id, Document.deleted_at.is_(None)
        )
    )
    # 取资料对象
    document = result.scalars().first()
    # 不存在统一 404
    if document is None:
        raise ApiError(404, "not_found", "资料不存在")
    # 返回资料
    return document


async def _touch_document(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str,
) -> datetime:
    """以未删除为条件刷新资料更新时间，兼作并发守卫。

    入参：session 会话、document_id 资料 ID、platform 来源端。
    返回值：本次更新时间，调用方各时间字段共用。
    异常：资料不存在或已被并发删除影响行数为 0，抛 404，
    调用方回滚并清理已落文件，不出现删了又被改活。
    说明：条件更新先行拿到行锁，后续同事务改名单版本与之串行。
    """
    # 当前时间
    now = _now()
    # 条件更新：只动未删除资料
    result = await session.execute(
        update(Document)
        .where(Document.id == document_id, Document.deleted_at.is_(None))
        .values(updated_at=now, updated_platform=platform)
    )
    # 影响行数为 0 说明不存在或已被删
    if result.rowcount == 0:
        raise ApiError(404, "not_found", "资料不存在")
    # 返回更新时间
    return now


def _queue_parse_task(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID
    document_id: str,
    # 资料版本 ID，任务针对的版本
    version_id: str,
    # 来源端标记
    platform: str,
    # 排队时间
    now: datetime,
) -> str:
    """写一条 parse 排队任务，只 add 不提交。

    入参：session 会话、document_id 资料 ID、version_id 版本 ID、
    platform 来源端、now 排队时间。
    返回值：新任务标识，调用方提交后派发 Redis 队列；
    派发失败任务留 queued 由巡检补派，不重复建任务。
    """
    # 新任务标识
    task_id = _new_id("ing")
    # 组装排队任务并加入会话
    session.add(
        IngestionTask(
            id=task_id,
            document_id=document_id,
            document_version_id=version_id,
            task_type="parse",
            status="queued",
            protocol_version=parse_service.PROTOCOL_VERSION,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )
    # 返回任务标识供提交后派发
    return task_id


async def list_documents(
    # 数据库会话
    session: AsyncSession,
    # 状态筛选：pending_parse/processing/ready/failed，可为空
    status: str | None,
    # 分类筛选：分类名称，可为空
    category: str | None,
    # 可见范围筛选：company/roles/users/admin_only，可为空
    visibility_type: str | None,
    # 名称搜索关键词，可为空
    keyword: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[DocumentOut]:
    """资料列表（管理员），筛选组合与页码分页。

    入参：session 会话、status/category/visibility_type/keyword 筛选、
    page 页码、page_size 每页条数。
    返回值：PageResult，items 为 DocumentOut，按更新时间倒序。
    异常：status 或 visibilityType 非法抛 400；分类不存在返回空页。
    已逻辑删除资料不出现。
    """
    # 状态筛选只认契约四档
    if status is not None and status not in ALLOWED_STATUSES:
        raise ApiError(
            400, "invalid_argument",
            "status 只可选 pending_parse、processing、ready、failed",
            [{"field": "status", "message": "status 取值不正确"}],
        )
    # 可见范围筛选只认四档
    if visibility_type is not None and visibility_type not in ALLOWED_VISIBILITY_TYPES:
        raise ApiError(
            400, "invalid_argument",
            "visibilityType 只可选 company、roles、users、admin_only",
            [{"field": "visibilityType", "message": "visibilityType 取值不正确"}],
        )
    # 每页条数归一化，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 基础条件：未删除
    conditions = [Document.deleted_at.is_(None)]
    # 状态筛选
    if status:
        conditions.append(Document.status == status)
    # 可见范围筛选
    if visibility_type:
        conditions.append(Document.visibility == visibility_type)
    # 分类筛选：按名称找分类，不存在直接空页不报错
    category_name = (category or "").strip()
    if category_name:
        # 查未删除同名分类
        result = await session.execute(
            select(DocumentCategory.id).where(
                DocumentCategory.name == category_name,
                DocumentCategory.deleted_at.is_(None),
            )
        )
        # 同名分类 ID 列表
        category_ids = [row[0] for row in result.all()]
        # 分类不存在返回空分页
        if not category_ids:
            return PageResult(items=[], total=0, page=page, pageSize=page_size)
        # 按分类 ID 筛选
        conditions.append(Document.category_id.in_(category_ids))
    # 名称关键词模糊匹配，转义通配符防关键词当模式用
    keyword_text = (keyword or "").strip()
    if keyword_text:
        # 转义反斜杠与 LIKE 通配符
        escaped = (
            keyword_text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        # 名称包含关键词
        conditions.append(Document.title.like(f"%{escaped}%", escape="\\"))
    # 查总数
    total_result = await session.execute(
        select(func.count()).select_from(Document).where(*conditions)
    )
    # 总条数
    total = total_result.scalar() or 0
    # 查本页，更新时间倒序、创建时间倒序兜底排序稳定
    result = await session.execute(
        select(Document)
        .where(*conditions)
        .order_by(Document.updated_at.desc(), Document.created_at.desc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 本页资料对象
    documents = list(result.scalars().all())
    # 批量映射出参
    items = await _documents_out(session, documents)
    # 组装分页出参
    return PageResult(items=items, total=total, page=page, pageSize=page_size)


async def list_categories(
    # 数据库会话
    session: AsyncSession,
) -> CategoryListOut:
    """资料分类列表（管理员）：未删除资料实际用到的分类去重排序。

    入参：session 会话。
    返回值：CategoryListOut，items 为分类名称列表。
    说明：没人用的空分类不展示，供上传与筛选选择。
    """
    # 分类连接未删除资料，只取实际用到的
    result = await session.execute(
        select(DocumentCategory.name)
        .join(Document, Document.category_id == DocumentCategory.id)
        .where(
            DocumentCategory.deleted_at.is_(None),
            Document.deleted_at.is_(None),
        )
        .distinct()
        .order_by(DocumentCategory.name.asc())
    )
    # 分类名称列表
    items = [row[0] for row in result.all()]
    # 组装出参
    return CategoryListOut(items=items)


async def create_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 上传文件对象，含 filename/content_type 与异步 read
    upload,
    # 可见范围 JSON 字符串，必填
    visibility_raw: str | None,
    # 分类文本，可为空
    category: str | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> DocumentOut:
    """上传资料（管理员）：必选可见范围，格式不限，待解析排队。

    入参：session 会话、admin 管理员、upload 上传文件、
    visibility_raw 可见范围 JSON 字符串、category 分类、
    platform 来源端、ip_address 操作 IP。
    返回值：201 DocumentOut，status 为 pending_parse、version 为 1。
    异常：未选范围/名单无效/分类超长/空文件/超大小上限抛 400，
    并记 document_upload_rejected 审计；可执行文件不拒绝，
    隔离存放 quarantined=1 且不排解析任务。
    说明：重复内容允许重复上传各自独立；文件先落存储再写库，
    写库失败删掉刚落的文件不留孤儿。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 原始文件名，审计与名称清洗用
    original_name = getattr(upload, "filename", None)
    try:
        # 解析并校验可见范围，名单有效性经权限域校验
        scope = await _validate_visibility(
            session, _parse_visibility_raw(visibility_raw)
        )
        # 清洗分类名称，只校验不建行，避免拒绝审计提交时带入空分类
        category_name = _clean_category_name(category)
        # 清洗资料名称
        filename = _clean_filename(original_name)
    except ApiError as exc:
        # 范围/分类/文件名校验拒绝记审计后原样抛出
        await _audit_rejected_upload(
            session, admin, platform, ip_address, exc.message, original_name
        )
        raise
    # 生成文件记录 ID 与存储键，文件名用编号防冲突穿越
    file_id = _new_id("fil")
    storage_key = f"documents/{file_id}{_file_extension(filename)}"
    try:
        # 流式落存储：边写边算哈希，超上限中断删临时文件
        saved = await storage.save_upload(upload, storage_key, _max_upload_bytes())
    except ApiError as exc:
        # 空文件/超大小拒绝记审计；存储未接入等 500 不记拒绝审计
        if exc.status_code == 400:
            await _audit_rejected_upload(
                session, admin, platform, ip_address, exc.message, filename
            )
        raise
    # 可执行判定：扩展名加魔数，只决定隔离不拒绝
    quarantined = _is_quarantined(filename, saved.head)
    # 当前时间，各行共用
    now = _now()
    # 资料与版本 ID
    document_id = _new_id("doc")
    version_id = _new_id("ver")
    try:
        # 分类填写即建，与资料同一事务
        category_id = await _resolve_category(session, category_name, platform)
        # 文件记录：类别 document，隔离标记按判定
        session.add(
            FileRecord(
                id=file_id,
                storage_type=saved.storage_type,
                storage_key=saved.storage_key,
                original_name=filename,
                mime_type=(
                    getattr(upload, "content_type", None)
                    or mimetypes.guess_type(filename)[0]
                    or "application/octet-stream"
                )[:200],
                size_bytes=saved.size_bytes,
                sha256=saved.sha256,
                category="document",
                owner_user_id=admin.id,
                quarantined=1 if quarantined else 0,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
        # 资料主记录：状态待解析，当前版本指向第一版
        document = Document(
            id=document_id,
            title=filename,
            category_id=category_id,
            visibility=scope.type,
            status="pending_parse",
            uploader_user_id=admin.id,
            current_version_id=version_id,
            content_hash=saved.sha256,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
        # 加入会话
        session.add(document)
        # 第一版版本行
        session.add(
            DocumentVersion(
                id=version_id,
                document_id=document_id,
                file_id=file_id,
                version_no=1,
                status="pending_parse",
                content_hash=saved.sha256,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
        # 可见角色名单行
        for role_id in scope.roleIds or []:
            session.add(
                DocumentVisibilityRole(
                    id=_new_id("dvr"),
                    document_id=document_id,
                    role_id=role_id,
                    created_at=now,
                    updated_at=now,
                    created_platform=platform,
                )
            )
        # 可见人员名单行
        for user_id in scope.userIds or []:
            session.add(
                DocumentVisibilityUser(
                    id=_new_id("dvu"),
                    document_id=document_id,
                    user_id=user_id,
                    created_at=now,
                    updated_at=now,
                    created_platform=platform,
                )
            )
        # 非隔离文件排 parse 任务，隔离文件不进解析
        parse_task_id = None
        if not quarantined:
            parse_task_id = _queue_parse_task(
                session, document_id, version_id, platform, now
            )
        # 记上传审计，隔离文件标注 quarantined
        await _audit(
            session, admin.id, "knowledge.document_upload", platform,
            "document", document_id, ip_address,
            {
                "name": filename,
                "size": saved.size_bytes,
                "visibility": scope.model_dump(exclude_none=True),
                "category": category_name,
                "version": 1,
                "quarantined": quarantined,
            },
        )
        # 提交事务：文件记录、资料、版本、名单、任务、审计一起落库
        await session.commit()
    except BaseException:
        # 写库失败回滚并删掉刚落的文件，不留孤儿文件
        await session.rollback()
        storage.delete_file(storage_key)
        raise
    # 提交后派发 Redis 队列，失败留巡检补派不影响上传结果
    if parse_task_id:
        await parse_service.dispatch_task(parse_task_id)
    # 组装出参
    items = await _documents_out(session, [document])
    # 返回新建资料
    return items[0]


async def _get_visible_document(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 资料 ID
    document_id: str,
) -> Document:
    """按判权口径取资料，详情与下载共用，后期检索过滤同口径。

    入参：session 会话、user 当前用户、document_id 资料 ID。
    返回值：可见的 Document 对象。
    异常：不存在、已删除或无权一律 404 同响应，不暴露资料存在。
    判权顺序：管理员全可见；隔离资料非管理员一律不可见（不解析、
    不进 AI 上下文、仅管理员下载查看，个人授权也不放行）；
    有效个人授权叠加可见含 admin_only；company 全体在职员工；
    roles 任一所属未删除角色在名单内；users 本人在名单内；
    admin_only 员工不可见。
    """
    # 查未删除资料
    result = await session.execute(
        select(Document).where(
            Document.id == document_id, Document.deleted_at.is_(None)
        )
    )
    # 取资料对象
    document = result.scalars().first()
    # 不存在或已删 404
    if document is None:
        raise ApiError(404, "not_found", "资料不存在")
    # 管理员全可见
    if user.role == "admin":
        return document
    # 隔离资料仅管理员可见：查当前版本文件隔离标记，非管理员按不存在 404，
    # 个人授权与可见范围都不放行，详情与下载共用此口径
    if document.current_version_id:
        # 查当前版本文件隔离标记
        result = await session.execute(
            select(FileRecord.quarantined)
            .join(
                DocumentVersion,
                DocumentVersion.file_id == FileRecord.id,
            )
            .where(DocumentVersion.id == document.current_version_id)
        )
        # 隔离标记，版本或文件缺失时按未隔离走后续判权
        quarantined = result.scalars().first()
        if quarantined:
            raise ApiError(404, "not_found", "资料不存在")
    # 个人授权叠加：批准了就能看，含仅管理员资料
    if await permissions_service.has_active_document_grant(
        session, user.id, document.id
    ):
        return document
    # 全公司档在职员工可见（停用账号鉴权层已拦）
    if document.visibility == "company":
        return document
    # 指定角色档：所属未删除角色与名单有交集可见
    if document.visibility == "roles":
        # 名单角色 ID
        role_map, _user_map = await _visibility_rows(session, [document.id])
        # 员工所属角色 ID，经权限域取
        my_role_ids = await permissions_service.user_role_ids(session, user.id)
        # 有交集放行
        if my_role_ids.intersection(role_map.get(document.id, [])):
            return document
    # 指定人档：本人在名单内可见
    if document.visibility == "users":
        # 名单人员 ID
        _role_map, user_map = await _visibility_rows(session, [document.id])
        # 本人在名单内放行
        if user.id in user_map.get(document.id, []):
            return document
    # admin_only 或以上都不满足，无权与不存在同为 404
    raise ApiError(404, "not_found", "资料不存在")


async def get_document(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 资料 ID
    document_id: str,
) -> DocumentOut:
    """资料详情：管理员或有可见权限的员工可看，无权 404。

    入参：session 会话、user 当前用户、document_id 资料 ID。
    返回值：DocumentOut。
    异常：不存在或无权抛 404。
    """
    # 判权取资料
    document = await _get_visible_document(session, user, document_id)
    # 组装出参
    items = await _documents_out(session, [document])
    # 返回详情
    return items[0]


async def _replace_visibility_rows(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID
    document_id: str,
    # 新可见范围，已校验归一化
    scope: VisibilityScope,
    # 来源端标记
    platform: str,
    # 本次更新时间
    now: datetime,
) -> None:
    """整体替换可见名单：旧行逻辑删除、新行插入、加回复活旧行。

    入参：session 会话、document_id 资料 ID、scope 新范围、
    platform 来源端、now 更新时间。
    出参：无，只改会话不提交，与资料变更同一事务。
    说明：唯一键不含 deleted_at，复活旧行避免撞键；
    company/admin_only 清空两份名单。
    """
    # 新角色名单集合
    new_role_ids = set(scope.roleIds or [])
    # 查全部角色名单行，含已删除以便复活
    result = await session.execute(
        select(DocumentVisibilityRole).where(
            DocumentVisibilityRole.document_id == document_id
        )
    )
    # 已有角色行按角色 ID 索引
    existing_roles = {row.role_id: row for row in result.scalars().all()}
    # 旧行处理：在新名单内复活保留，不在则逻辑删除
    for role_id, row in existing_roles.items():
        if role_id in new_role_ids:
            row.deleted_at = None
            row.updated_at = now
            row.updated_platform = platform
        elif row.deleted_at is None:
            row.deleted_at = now
            row.updated_at = now
            row.updated_platform = platform
    # 新名单里没有旧行的插入新行
    for role_id in new_role_ids - set(existing_roles):
        session.add(
            DocumentVisibilityRole(
                id=_new_id("dvr"),
                document_id=document_id,
                role_id=role_id,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
    # 新人员名单集合
    new_user_ids = set(scope.userIds or [])
    # 查全部人员名单行，含已删除以便复活
    result = await session.execute(
        select(DocumentVisibilityUser).where(
            DocumentVisibilityUser.document_id == document_id
        )
    )
    # 已有人员行按用户 ID 索引
    existing_users = {row.user_id: row for row in result.scalars().all()}
    # 旧行处理：在新名单内复活保留，不在则逻辑删除
    for user_id, row in existing_users.items():
        if user_id in new_user_ids:
            row.deleted_at = None
            row.updated_at = now
            row.updated_platform = platform
        elif row.deleted_at is None:
            row.deleted_at = now
            row.updated_at = now
            row.updated_platform = platform
    # 新名单里没有旧行的插入新行
    for user_id in new_user_ids - set(existing_users):
        session.add(
            DocumentVisibilityUser(
                id=_new_id("dvu"),
                document_id=document_id,
                user_id=user_id,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )


async def update_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 修改入参：名称/分类/可见范围，未传不改
    body: UpdateDocumentIn,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> DocumentOut:
    """修改资料信息（管理员）：改名称、分类、可见范围，改范围立即生效。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    body 修改入参、platform 来源端、ip_address 操作 IP。
    返回值：修改后的 DocumentOut。
    异常：资料不存在 404；名称全空格、分类超长、范围名单无效 400。
    说明：category 传空字符串清空、不传不动；改范围单独记
    document_visibility_update 审计含新旧范围，改名改分类记
    document_update；并发删除后到者 404。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查资料，不存在 404
    document = await _get_document(session, document_id)
    # 实际传了的字段集合，区分 category 不传与传空清空
    fields_set = body.model_fields_set
    # 新名称：传了才清洗校验
    new_name: str | None = None
    if "name" in fields_set and body.name is not None:
        # 去首尾空格
        new_name = body.name.strip()
        # 全空格名称拒绝
        if not new_name:
            raise ApiError(
                400, "invalid_argument", "资料名称不能为空",
                [{"field": "name", "message": "资料名称不能为空"}],
            )
    # 新分类名：传了才处理，空字符串清空
    category_touched = "category" in fields_set
    new_category_name = _clean_category_name(body.category) if category_touched else None
    # 新可见范围：传了先校验名单有效性
    new_scope: VisibilityScope | None = None
    if body.visibility is not None:
        new_scope = await _validate_visibility(session, body.visibility)
    # 旧范围快照，审计新旧对比用
    old_role_map, old_user_map = await _visibility_rows(session, [document.id])
    old_scope = VisibilityScope(
        type=document.visibility,  # type: ignore[arg-type]
        roleIds=old_role_map.get(document.id, []) if document.visibility == "roles" else None,
        userIds=old_user_map.get(document.id, []) if document.visibility == "users" else None,
    )
    # 条件更新守卫兼刷新更新时间，并发已删则 404
    now = await _touch_document(session, document.id, platform)
    # 同步内存对象更新时间
    document.updated_at = now
    document.updated_platform = platform
    # 信息变更详情，审计用
    info_detail: dict = {}
    # 改名称
    if new_name is not None and new_name != document.title:
        info_detail["name"] = {"old": document.title, "new": new_name}
        document.title = new_name
    # 改分类：传空清空，传名填写即建
    if category_touched:
        # 解析新分类 ID，空名清空为 None
        new_category_id = await _resolve_category(session, new_category_name, platform)
        # 有变化才记详情
        if new_category_id != document.category_id:
            info_detail["category"] = new_category_name
            document.category_id = new_category_id
    # 改可见范围：整体替换名单，立即按新范围判权
    visibility_changed = False
    if new_scope is not None:
        # 与旧范围对比，类型或名单不同才算变更
        visibility_changed = (
            new_scope.type != old_scope.type
            or set(new_scope.roleIds or []) != set(old_scope.roleIds or [])
            or set(new_scope.userIds or []) != set(old_scope.userIds or [])
        )
        # 替换名单行并更新范围类型
        await _replace_visibility_rows(session, document.id, new_scope, platform, now)
        document.visibility = new_scope.type
    # 改名改分类审计
    if info_detail:
        await _audit(
            session, admin.id, "knowledge.document_update", platform,
            "document", document.id, ip_address, info_detail,
        )
    # 改范围单独审计，记新旧范围
    if visibility_changed and new_scope is not None:
        await _audit(
            session, admin.id, "knowledge.document_visibility_update", platform,
            "document", document.id, ip_address,
            {
                "old": old_scope.model_dump(exclude_none=True),
                "new": new_scope.model_dump(exclude_none=True),
            },
        )
    # 提交事务
    await session.commit()
    # 组装出参
    items = await _documents_out(session, [document])
    # 返回修改后资料
    return items[0]


async def delete_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """删除资料（管理员）：逻辑删除进回收站，保留 30 天。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    platform 来源端、ip_address 操作 IP。
    出参：无，接口返回 204。
    异常：不存在或重复删除抛 404。
    说明：可见名单与未完成入库任务一并逻辑删除；版本行与原文件
    保留，保留期内可恢复或手动物理删除，期满自动物理删除
    （口径见 docs/serve/recycle-bin-plan.md）；关联申请授权
    保留，批准时校验 409、已有授权因资料已删自然失效。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查资料取名称供审计，不存在 404
    document = await _get_document(session, document_id)
    # 资料名称快照
    title = document.title
    # 当前时间
    now = _now()
    # 条件更新打删除标记，重复删除影响行数为 0 返回 404
    result = await session.execute(
        update(Document)
        .where(Document.id == document_id, Document.deleted_at.is_(None))
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    # 已被并发删除
    if result.rowcount == 0:
        await session.rollback()
        raise ApiError(404, "not_found", "资料不存在")
    # 可见角色名单一并逻辑删除
    await session.execute(
        update(DocumentVisibilityRole)
        .where(
            DocumentVisibilityRole.document_id == document_id,
            DocumentVisibilityRole.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    # 可见人员名单一并逻辑删除
    await session.execute(
        update(DocumentVisibilityUser)
        .where(
            DocumentVisibilityUser.document_id == document_id,
            DocumentVisibilityUser.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    # 未完成入库任务取消并逻辑删除，迟到回推按丢弃处理不复活
    await session.execute(
        update(IngestionTask)
        .where(
            IngestionTask.document_id == document_id,
            IngestionTask.status.in_(("queued", "running")),
            IngestionTask.deleted_at.is_(None),
        )
        .values(
            status="cancelled", deleted_at=now,
            updated_at=now, updated_platform=platform,
        )
    )
    # 记删除审计
    await _audit(
        session, admin.id, "knowledge.document_delete", platform,
        "document", document_id, ip_address, {"name": title},
    )
    # 提交事务
    await session.commit()
    # 同步下线检索索引，失败靠权限复核兜底不复活
    from app.modules.knowledge.retrieval import delete_document_index
    await delete_document_index(document_id)


async def update_document_content(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 新版本上传文件对象
    upload,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> DocumentOut:
    """更新资料版本（管理员）：上传新文件，版本号加一，状态回待解析。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    upload 新文件、platform 来源端、ip_address 操作 IP。
    返回值：更新后的 DocumentOut，名称随新文件变。
    异常：资料不存在 404；空文件/超大小上限 400 并记拒绝审计。
    说明：名称与文件类型都可换；旧版本行与旧文件保留追溯，
    下载下当前新版；可执行文件隔离不排解析任务；
    写库失败删掉刚落的新文件。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 先查资料存在，不存在不收文件
    document = await _get_document(session, document_id)
    # 原始文件名
    original_name = getattr(upload, "filename", None)
    try:
        # 清洗新资料名称，随新文件变
        filename = _clean_filename(original_name)
    except ApiError as exc:
        # 文件名拒绝记审计后抛出
        await _audit_rejected_upload(
            session, admin, platform, ip_address, exc.message, original_name
        )
        raise
    # 生成新文件记录 ID 与存储键
    file_id = _new_id("fil")
    storage_key = f"documents/{file_id}{_file_extension(filename)}"
    try:
        # 流式落存储，超上限中断
        saved = await storage.save_upload(upload, storage_key, _max_upload_bytes())
    except ApiError as exc:
        # 空文件/超大小拒绝记审计
        if exc.status_code == 400:
            await _audit_rejected_upload(
                session, admin, platform, ip_address, exc.message, filename
            )
        raise
    # 可执行判定，只决定隔离
    quarantined = _is_quarantined(filename, saved.head)
    try:
        # 条件更新守卫：上传期间资料被删则 404 并清新文件
        now = await _touch_document(session, document.id, platform)
        # 现有最大版本号，含旧版本行
        result = await session.execute(
            select(func.max(DocumentVersion.version_no)).where(
                DocumentVersion.document_id == document.id
            )
        )
        # 新版本号加一
        version_no = (result.scalar() or 0) + 1
        # 新版本 ID
        version_id = _new_id("ver")
        # 新文件记录
        session.add(
            FileRecord(
                id=file_id,
                storage_type=saved.storage_type,
                storage_key=saved.storage_key,
                original_name=filename,
                mime_type=(
                    getattr(upload, "content_type", None)
                    or mimetypes.guess_type(filename)[0]
                    or "application/octet-stream"
                )[:200],
                size_bytes=saved.size_bytes,
                sha256=saved.sha256,
                category="document",
                owner_user_id=admin.id,
                quarantined=1 if quarantined else 0,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
        # 新版本行，状态待解析
        session.add(
            DocumentVersion(
                id=version_id,
                document_id=document.id,
                file_id=file_id,
                version_no=version_no,
                status="pending_parse",
                content_hash=saved.sha256,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
        # 旧版本未完成任务取消，迟到回推丢弃不覆盖新版
        await session.execute(
            update(IngestionTask)
            .where(
                IngestionTask.document_id == document.id,
                IngestionTask.status.in_(("queued", "running")),
                IngestionTask.deleted_at.is_(None),
            )
            .values(status="cancelled", updated_at=now)
        )
        # 资料指向新版：名称随新文件、状态回待解析、清失败与摘要汇总
        document.title = filename
        document.status = "pending_parse"
        document.process_error = None
        document.failure_code = None
        document.parse_tier = None
        document.page_count = None
        document.element_count = None
        document.summary_status = "pending"
        document.summary_done_count = 0
        document.summary_total_count = 0
        document.parsed_at = None
        document.current_version_id = version_id
        document.content_hash = saved.sha256
        document.updated_at = now
        document.updated_platform = platform
        # 非隔离文件排 parse 任务
        parse_task_id = None
        if not quarantined:
            parse_task_id = _queue_parse_task(
                session, document.id, version_id, platform, now
            )
        # 记更新版本审计，隔离标注
        await _audit(
            session, admin.id, "knowledge.document_version_update", platform,
            "document", document.id, ip_address,
            {
                "name": filename,
                "size": saved.size_bytes,
                "version": version_no,
                "quarantined": quarantined,
            },
        )
        # 提交事务
        await session.commit()
    except BaseException:
        # 失败回滚并删刚落的新文件，旧版本不受影响
        await session.rollback()
        storage.delete_file(storage_key)
        raise
    # 提交后派发 Redis，失败留巡检补派
    if parse_task_id:
        await parse_service.dispatch_task(parse_task_id)
    # 组装出参
    items = await _documents_out(session, [document])
    # 返回更新后资料
    return items[0]


async def reprocess_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
    # 重新处理范围：parse 重新解析、summary 只补摘要、both 两者都做
    scope: str = "parse",
) -> DocumentOut:
    """重新处理资料（管理员），按 scope 分三档。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    platform 来源端、ip_address 操作 IP、scope 范围。
    返回值：重新处理后的 DocumentOut。
    异常：资料不存在 404；已在待解析队列、处理中、摘要生成中
    （scope=summary 时）或隔离文件重复触发 409。
    说明：parse/both 状态回 pending_parse 产生新解析任务并派发，
    摘要随解析完成自动补（both 与 parse 差别只在审计口径，
    元素整批换版后未改摘要哈希复用）；summary 不重解析，
    资料保持 ready、图片表格摘要重置待生成由 worker 补，
    无公司指定模型时保持 pending 不冒充 generating。
    手动次数不限，自动重试不占手动次数。
    """
    # 归一化来源端与范围
    platform = _normalize_platform(platform)
    if scope not in ("parse", "summary", "both"):
        raise ApiError(400, "invalid_argument", "重新处理范围不合法")
    # 查资料，不存在 404
    document = await _get_document(session, document_id)
    # 当前版本与文件，隔离与排队判断用
    version = None
    file_record = None
    if document.current_version_id:
        result = await session.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == document.current_version_id
            )
        )
        version = result.scalars().first()
    if version is not None:
        result = await session.execute(
            select(FileRecord).where(FileRecord.id == version.file_id)
        )
        file_record = result.scalars().first()
    # 隔离文件不进解析队列，重新处理无意义
    if file_record is not None and file_record.quarantined:
        raise ApiError(
            409, "document_quarantined", "隔离文件不进入解析队列，不能重新处理"
        )
    # 当前版本缺失属数据异常
    if version is None:
        raise ApiError(409, "document_no_version", "资料当前版本缺失")
    # 条件更新守卫兼刷新更新时间
    now = await _touch_document(session, document.id, platform)
    if scope == "summary":
        # 只补摘要：解析未完成或摘要生成中重复触发冲突
        if document.status != "ready":
            raise ApiError(
                409, "document_not_ready", "资料尚未解析完成，不能只补摘要"
            )
        if document.summary_status == "generating":
            raise ApiError(
                409, "summary_generating", "摘要正在生成中，不能重复触发"
            )
        # 图片表格元素摘要重置待生成，旧摘要清空不冒充新结果
        await session.execute(
            update(DocumentElement)
            .where(
                DocumentElement.document_version_id == version.id,
                DocumentElement.element_type.in_(
                    ("image", "table")
                ),
                DocumentElement.deleted_at.is_(None),
            )
            .values(
                summary=None, summary_status="pending",
                summary_model=None, summary_error=None,
                summarized_at=None, updated_at=now,
            )
        )
        # 排摘要任务并刷新计数，状态 pending 等 worker 生成
        await parse_service.ensure_summary_task_async(
            session, document, version, now
        )
        await parse_service.refresh_summary_counts(session, document, version)
        document.updated_at = now
        document.updated_platform = platform
        # 记重新处理审计，带范围
        await _audit(
            session, admin.id, "knowledge.document_reprocess", platform,
            "document", document.id, ip_address,
            {"name": document.title, "scope": scope},
        )
        await session.commit()
        items = await _documents_out(session, [document])
        return items[0]
    # parse/both：处理中重复触发冲突
    if document.status == "processing":
        raise ApiError(409, "document_processing", "资料正在处理中，不能重复触发")
    # 已有排队或执行中的 parse 任务则重复触发冲突，不重复派
    result = await session.execute(
        select(func.count())
        .select_from(IngestionTask)
        .where(
            IngestionTask.document_id == document.id,
            IngestionTask.task_type == "parse",
            IngestionTask.status.in_(("queued", "running")),
            IngestionTask.deleted_at.is_(None),
        )
    )
    if (result.scalar() or 0) > 0:
        raise ApiError(409, "document_queued", "资料已在待解析队列，不能重复触发")
    # 状态回待解析并清失败与摘要汇总，旧元素保留到新结果整批换版
    document.status = "pending_parse"
    document.process_error = None
    document.failure_code = None
    document.summary_status = "pending"
    document.summary_done_count = 0
    document.summary_total_count = 0
    document.updated_at = now
    document.updated_platform = platform
    version.status = "pending_parse"
    version.process_error = None
    version.failure_code = None
    version.summary_status = "pending"
    version.summary_done_count = 0
    version.summary_total_count = 0
    version.updated_at = now
    version.updated_platform = platform
    # 新排 parse 任务，旧任务保留追溯
    parse_task_id = _queue_parse_task(
        session, document.id, version.id, platform, now
    )
    # 记重新处理审计，带范围
    await _audit(
        session, admin.id, "knowledge.document_reprocess", platform,
        "document", document.id, ip_address,
        {"name": document.title, "scope": scope},
    )
    # 提交事务
    await session.commit()
    # 提交后派发 Redis，失败留巡检补派
    await parse_service.dispatch_task(parse_task_id)
    # 组装出参
    items = await _documents_out(session, [document])
    # 返回重新排队后资料
    return items[0]


async def get_document_parse_status(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 资料 ID
    document_id: str,
) -> DocumentParseStatusOut:
    """查询资料解析与摘要进度，可见权限放行、无权 404。

    入参：session 会话、user 当前用户、document_id 资料 ID。
    返回值：DocumentParseStatusOut，含档位、页数、元素数、
    尝试次数、失败信息与摘要进度。
    异常：不存在、已删除或无权一律 404 不暴露资料存在。
    """
    # 判权取资料，与详情下载同口径
    document = await _get_visible_document(session, user, document_id)
    # 当前版本
    version = None
    if document.current_version_id:
        result = await session.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == document.current_version_id
            )
        )
        version = result.scalars().first()
    # 当前版本最近一条 parse 任务，尝试次数与起止时间取它；
    # 只查出参需要的三列并 LIMIT 1，绝不带 result_manifest 大 JSON
    # 与 error_message 大文本进排序，避免 MySQL Out of sort memory
    task = None
    if version is not None:
        result = await session.execute(
            select(
                # 尝试次数
                IngestionTask.attempt_count,
                # 开始执行时间
                IngestionTask.started_at,
                # 执行完成时间
                IngestionTask.finished_at,
            )
            .where(
                IngestionTask.document_version_id == version.id,
                IngestionTask.task_type == "parse",
                IngestionTask.deleted_at.is_(None),
            )
            .order_by(IngestionTask.created_at.desc())
            .limit(1)
        )
        task = result.first()
    # 组装进度出参
    return DocumentParseStatusOut(
        documentId=document.id,
        version=version.version_no if version else 1,
        status=document.status,
        parseTier=document.parse_tier,
        pageCount=document.page_count,
        elementCount=document.element_count,
        attemptCount=task.attempt_count if task else 0,
        failureCode=document.failure_code,
        failureReason=document.process_error,
        summaryStatus=document.summary_status or "pending",
        summaryDoneCount=document.summary_done_count or 0,
        summaryTotalCount=document.summary_total_count or 0,
        startedAt=_iso_utc(task.started_at) if task else None,
        finishedAt=_iso_utc(task.finished_at) if task else None,
        updatedAt=_iso_utc(document.updated_at),
    )


async def download_document(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
):
    """下载资料原文件：判权后出当前版本文件，下载记审计。

    入参：session 会话、user 当前用户、document_id 资料 ID、
    platform 来源端、ip_address 操作 IP。
    返回值：(本地文件路径, 下载文件名, MIME 类型)，
    接口层以附件形式返回，中文文件名由框架按 RFC 5987 编码。
    异常：不存在或无权 404；存储文件丢失 500 并记日志，
    不返回空文件。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 判权取资料，无权与不存在同为 404
    document = await _get_visible_document(session, user, document_id)
    # 当前版本，下载永远下当前版本
    version = None
    if document.current_version_id:
        # 查当前版本
        result = await session.execute(
            select(DocumentVersion).where(
                DocumentVersion.id == document.current_version_id
            )
        )
        # 当前版本对象
        version = result.scalars().first()
    # 当前版本文件记录
    file_record = None
    if version is not None:
        # 查文件记录
        result = await session.execute(
            select(FileRecord).where(FileRecord.id == version.file_id)
        )
        # 文件记录对象
        file_record = result.scalars().first()
    # 版本或文件记录缺失属数据异常，500 不返回空文件
    if version is None or file_record is None:
        logger.error("资料当前版本文件记录缺失 documentId=%s", document.id)
        raise ApiError(500, "storage_error", "文件存储不可用，请联系管理员")
    # 本地路径含穿越校验，s3 未接入在此明确报错
    path = storage.local_path(file_record.storage_key)
    # 存储文件丢失或不可读 500 并记日志
    if not path.is_file():
        logger.error(
            "资料存储文件丢失 documentId=%s storageKey=%s",
            document.id, file_record.storage_key,
        )
        raise ApiError(500, "storage_error", "文件存储不可用，请联系管理员")
    # 记下载审计，含来源端、版本号与隔离标注
    await _audit(
        session, user.id, "knowledge.document_download", platform,
        "document", document.id, ip_address,
        {
            "name": document.title,
            "version": version.version_no,
            "size": file_record.size_bytes,
            "quarantined": bool(file_record.quarantined),
        },
    )
    # 提交审计
    await session.commit()
    # 返回路径、下载文件名与 MIME
    return path, document.title, file_record.mime_type or "application/octet-stream"


# ---------------------------------------------------------------------------
# 企业资料库回收站：删除保留 30 天、恢复、手动/到期自动物理删除。
# 口径见 docs/serve/recycle-bin-plan.md：回收站状态即 documents.deleted_at
# 非空，不加表不加字段；物理删除是全局逻辑删除规则的唯一例外，只发生在
# 回收站资料的手动立即删与保留期满自动删两个出口。
# ---------------------------------------------------------------------------

# 回收站自动清理单轮最多处理份数，积压下一轮继续，防一轮占满 worker
RECYCLE_CLEANUP_BATCH_SIZE = 100
# 恢复可见名单的删除时间容差秒数：删除时名单与资料打同一 deleted_at，
# 容差吸收库表毫秒截断；删除前更早移出的名单不复活（近似口径见文档）
RECYCLE_VISIBILITY_RESTORE_TOLERANCE_SECONDS = 1


def _recycle_retention_days() -> int:
    """取回收站保留天数配置。

    返回值：保留天数，默认 30；配置小于 1 时按 1 天兜底，
    防误配 0 或负数导致删除即物理删、失去恢复机会。
    """
    # 配置保留天数，空值按默认 30
    days = settings.document_recycle_retention_days or 30
    # 下限 1 天兜底
    return max(1, days)


def _recycle_expires_at(
    # 删除（进回收站）时间，naive UTC
    deleted_at: datetime,
) -> datetime:
    """算回收站资料到期自动物理删除时间。

    入参：deleted_at 删除时间。
    返回值：删除时间加保留天数，naive UTC。
    """
    # 到期时间等于删除时间加保留天数
    return deleted_at + timedelta(days=_recycle_retention_days())


def _recycle_remaining_days(
    # 到期时间，naive UTC
    expires_at: datetime,
    # 当前时间，naive UTC，调用方传入保证同一批列表口径一致
    now: datetime,
) -> int:
    """算剩余保留天数，向上取整且不小于 0。

    入参：expires_at 到期时间、now 当前时间。
    返回值：剩余天数；已到期未及巡检时为 0。
    """
    # 剩余秒数，可为负
    remaining_seconds = (expires_at - now).total_seconds()
    # 已到期剩余 0 天
    if remaining_seconds <= 0:
        return 0
    # 向上取整到天，不足一天按一天展示
    return math.ceil(remaining_seconds / 86400)


async def _document_file_records(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID 列表
    document_ids: list[str],
) -> dict[str, dict[str, FileRecord]]:
    """批量收集资料的全部文件记录：各版本原文件加解析产物。

    入参：session 会话、document_ids 资料 ID 列表。
    返回值：资料 ID 到（文件 ID 到 FileRecord）的映射，同一
    文件记录只出现一次。收集口径：document_versions.file_id
    全部版本原文件、document_elements.file_id 元素原件，
    以及存储键前缀 documents/<document_id>/ 的解析产物文件
    （结果包每个文件都落 files 表，markdown.md 等不被元素
    引用的也要算进总大小并在物理删除时删净）。
    """
    # 结果映射，逐份初始化空字典
    records: dict[str, dict[str, FileRecord]] = {
        document_id: {} for document_id in document_ids
    }
    # 空列表直接返回
    if not document_ids:
        return records
    # 文件 ID 到所属资料 ID 集合：一份文件可被多份资料引用时
    # （元素原件哈希复用）每份资料都记，物理删时逐份收集
    owners: dict[str, set[str]] = {}
    # 查全部版本原文件 ID，含已逻辑删除版本行
    version_result = await session.execute(
        select(DocumentVersion.document_id, DocumentVersion.file_id).where(
            DocumentVersion.document_id.in_(document_ids)
        )
    )
    for document_id, file_id in version_result.all():
        # 记录原文件归属
        owners.setdefault(file_id, set()).add(document_id)
    # 查全部元素原件文件 ID，含已逻辑删除的旧批元素
    element_result = await session.execute(
        select(DocumentElement.document_id, DocumentElement.file_id).where(
            DocumentElement.document_id.in_(document_ids),
            DocumentElement.file_id.is_not(None),
        )
    )
    for document_id, file_id in element_result.all():
        # 记录元素原件归属
        owners.setdefault(file_id, set()).add(document_id)
    # 解析产物存储键前缀条件：documents/<document_id>/ 开头，
    # autoescape 转义资料 ID 里的下划线，防 LIKE 通配误匹配
    prefix_conditions = [
        FileRecord.storage_key.startswith(
            f"documents/{document_id}/", autoescape=True
        )
        for document_id in document_ids
    ]
    # 查询条件：引用收集的文件 ID 或解析产物前缀命中
    conditions = list(prefix_conditions)
    if owners:
        # 引用收集的文件 ID 一并查
        conditions.append(FileRecord.id.in_(list(owners)))
    # 批量查文件记录
    file_result = await session.execute(
        select(FileRecord).where(or_(*conditions))
    )
    for record in file_result.scalars().all():
        # 按引用归属登记
        for document_id in owners.get(record.id, set()):
            records[document_id][record.id] = record
        # 按存储键前缀登记解析产物：第二段即资料 ID
        parts = record.storage_key.split("/", 2)
        if len(parts) == 3 and parts[0] == "documents":
            # 前缀命中的资料 ID 在本次列表内才登记
            if parts[1] in records:
                records[parts[1]][record.id] = record
    # 返回收集结果
    return records


async def list_recycle_bin(
    # 数据库会话
    session: AsyncSession,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
) -> PageResult[RecycleBinDocumentOut]:
    """回收站列表（管理员）：已删除资料分页，按删除时间倒序。

    入参：session 会话、page 页码、page_size 每页条数。
    返回值：PageResult，items 为 RecycleBinDocumentOut，带
    当前版本大小、全部文件合计大小、到期时间与剩余天数。
    """
    # 每页条数归一化，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 当前时间，本页剩余天数共用同一口径
    now = _now()
    # 查回收站总数：deleted_at 非空即在回收站
    total_result = await session.execute(
        select(func.count())
        .select_from(Document)
        .where(Document.deleted_at.is_not(None))
    )
    # 总条数
    total = total_result.scalar() or 0
    # 查本页，删除时间倒序、创建时间倒序兜底排序稳定
    result = await session.execute(
        select(Document)
        .where(Document.deleted_at.is_not(None))
        .order_by(Document.deleted_at.desc(), Document.created_at.desc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 本页资料对象
    documents = list(result.scalars().all())
    # 空页直接返回
    if not documents:
        return PageResult(items=[], total=total, page=page, pageSize=page_size)
    # 本页资料 ID 列表
    document_ids = [doc.id for doc in documents]
    # 全部文件记录映射，算 totalSize 用
    file_records = await _document_file_records(session, document_ids)
    # 当前版本 ID 集合
    version_ids = {
        doc.current_version_id for doc in documents if doc.current_version_id
    }
    # 版本 ID 到版本对象映射
    versions: dict[str, DocumentVersion] = {}
    if version_ids:
        # 批量查当前版本
        version_result = await session.execute(
            select(DocumentVersion).where(
                DocumentVersion.id.in_(version_ids)
            )
        )
        # 组装映射
        versions = {
            version.id: version
            for version in version_result.scalars().all()
        }
    # 分类 ID 集合
    category_ids = {doc.category_id for doc in documents if doc.category_id}
    # 分类 ID 到名称映射，只认未删除分类，与资料列表同口径
    category_names: dict[str, str] = {}
    if category_ids:
        # 批量查分类名
        category_result = await session.execute(
            select(DocumentCategory.id, DocumentCategory.name).where(
                DocumentCategory.id.in_(category_ids),
                DocumentCategory.deleted_at.is_(None),
            )
        )
        # 组装映射
        category_names = {row[0]: row[1] for row in category_result.all()}
    # 上传人 ID 集合
    uploader_ids = {doc.uploader_user_id for doc in documents}
    # 上传人 ID 到当前姓名映射，含已注销上传人保展示
    uploader_names: dict[str, str] = {}
    if uploader_ids:
        # 批量查上传人姓名
        uploader_result = await session.execute(
            select(User.id, User.display_name).where(
                User.id.in_(uploader_ids)
            )
        )
        # 组装映射，姓名为空给空字符串
        uploader_names = {
            row[0]: row[1] or "" for row in uploader_result.all()
        }
    # 逐份组装出参
    items: list[RecycleBinDocumentOut] = []
    for doc in documents:
        # 当前版本对象，缺失时版本号与大小兜底
        version = versions.get(doc.current_version_id or "")
        # 当前版本原文件记录，size 取它的字节数
        current_file = (
            file_records[doc.id].get(version.file_id) if version else None
        )
        # 到期时间，deleted_at 在回收站必非空
        expires_at = _recycle_expires_at(doc.deleted_at)  # type: ignore[arg-type]
        # 组装单份出参
        items.append(
            RecycleBinDocumentOut(
                id=doc.id,
                name=doc.title,
                size=current_file.size_bytes if current_file else 0,
                totalSize=sum(
                    record.size_bytes
                    for record in file_records[doc.id].values()
                ),
                category=category_names.get(doc.category_id or ""),
                status=doc.status,
                version=version.version_no if version else 1,
                uploadedBy=UploadedByOut(
                    id=doc.uploader_user_id,
                    name=uploader_names.get(doc.uploader_user_id, ""),
                ),
                deletedAt=_iso_utc(doc.deleted_at) or "",
                expiresAt=_iso_utc(expires_at) or "",
                remainingDays=_recycle_remaining_days(expires_at, now),
            )
        )
    # 组装分页出参
    return PageResult(items=items, total=total, page=page, pageSize=page_size)


async def restore_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> DocumentOut:
    """恢复回收站资料（管理员）：清删除标记，名单一并恢复。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    platform 来源端、ip_address 操作 IP。
    返回值：恢复后的 DocumentOut。
    异常：资料不存在 404；未删除（不在回收站）409。
    说明：可见名单只复活删除时一并逻辑删除的行（deleted_at
    与资料相同或相差不超过 1 秒），删除前已移出的不复活；
    入库任务不复活，删除时 processing 的状态回 pending_parse
    供管理员手动重新处理；申请与授权记录全程未动，恢复后
    待审批申请可批准、有效授权重新生效。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 按主键查资料含已删除，区分不存在与未删除
    result = await session.execute(
        select(Document).where(Document.id == document_id)
    )
    # 资料对象
    document = result.scalars().first()
    # 不存在 404
    if document is None:
        raise ApiError(404, "not_found", "资料不存在")
    # 未删除不在回收站，不能恢复
    if document.deleted_at is None:
        raise ApiError(
            409, "document_not_in_recycle_bin", "资料未删除，不在回收站"
        )
    # 资料名称与删除时间快照，审计与名单复活判定用
    title = document.title
    deleted_at = document.deleted_at
    # 删除时处理状态，processing 恢复后回待解析
    status_at_delete = document.status
    # 当前时间
    now = _now()
    # 条件更新清删除标记：仍在回收站才恢复，与物理删除互斥，
    # 并发恢复后到者影响行数为 0 返回 409
    update_result = await session.execute(
        update(Document)
        .where(
            Document.id == document_id,
            Document.deleted_at.is_not(None),
        )
        .values(
            deleted_at=None,
            updated_at=now,
            updated_platform=platform,
            # 处理中任务已被删除动作取消，状态回待解析，
            # 否则卡在 processing 且重新处理被 409 拦住
            status=(
                "pending_parse"
                if status_at_delete == "processing"
                else status_at_delete
            ),
            # 摘要生成中同理回待生成，worker 按 pending 补
            summary_status=(
                "pending"
                if document.summary_status == "generating"
                else document.summary_status
            ),
            # 删除时向量已下线，恢复后索引回待重建
            index_status="pending",
            index_done_count=0,
            # 删除时图谱已下线，恢复后回待重抽
            graph_status="pending",
            graph_done_count=0,
        )
    )
    # 已被并发恢复或物理删除
    if update_result.rowcount == 0:
        await session.rollback()
        raise ApiError(
            409, "document_not_in_recycle_bin", "资料不在回收站"
        )
    # 元素索引回待重建，向量化 worker 自动补
    await session.execute(
        update(DocumentElement)
        .where(DocumentElement.document_id == document_id, DocumentElement.deleted_at.is_(None))
        .values(index_status="pending", graph_status="pending", updated_at=now)
    )
    # 名单复活时间窗口：与资料删除时间相同或相差不超过容差
    window_start = deleted_at - timedelta(
        seconds=RECYCLE_VISIBILITY_RESTORE_TOLERANCE_SECONDS
    )
    window_end = deleted_at + timedelta(
        seconds=RECYCLE_VISIBILITY_RESTORE_TOLERANCE_SECONDS
    )
    # 复活删除时一并逻辑删除的可见角色名单，删除前移出的不复活
    await session.execute(
        update(DocumentVisibilityRole)
        .where(
            DocumentVisibilityRole.document_id == document_id,
            DocumentVisibilityRole.deleted_at.is_not(None),
            DocumentVisibilityRole.deleted_at >= window_start,
            DocumentVisibilityRole.deleted_at <= window_end,
        )
        .values(
            deleted_at=None, updated_at=now, updated_platform=platform
        )
    )
    # 复活删除时一并逻辑删除的可见人员名单
    await session.execute(
        update(DocumentVisibilityUser)
        .where(
            DocumentVisibilityUser.document_id == document_id,
            DocumentVisibilityUser.deleted_at.is_not(None),
            DocumentVisibilityUser.deleted_at >= window_start,
            DocumentVisibilityUser.deleted_at <= window_end,
        )
        .values(
            deleted_at=None, updated_at=now, updated_platform=platform
        )
    )
    # 当前版本状态与资料同步回待解析，口径同资料行
    if status_at_delete == "processing" and document.current_version_id:
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == document.current_version_id)
            .values(
                status="pending_parse",
                updated_at=now,
                updated_platform=platform,
            )
        )
    # 记恢复审计
    await _audit(
        session, admin.id, "knowledge.document_restore", platform,
        "document", document_id, ip_address,
        {"name": title, "deletedAt": _iso_utc(deleted_at)},
    )
    # 提交事务
    await session.commit()
    # 条件更新绕过 ORM 对象，过期后重查拿恢复后资料
    session.expire_all()
    # 重查资料组装出参
    restored = await _get_document(session, document_id)
    items = await _documents_out(session, [restored])
    # 返回恢复后资料
    return items[0]


async def _purge_document(
    # 数据库会话
    session: AsyncSession,
    # 资料 ID
    document_id: str,
    # 操作人用户 ID，自动清理为 None
    actor_user_id: str | None,
    # 来源端标记，自动清理为 None
    platform: str | None,
    # 请求 IP，自动清理为 None
    ip_address: str | None,
    # 物理删除方式：manual 手动立即删 / auto 到期自动删
    mode: str,
) -> int:
    """物理删除一份回收站资料，手动与自动清理共用。

    入参：session 会话、document_id 资料 ID、actor_user_id
    操作人（自动清理为空）、platform 来源端、ip_address
    操作 IP、mode 方式 manual/auto。
    返回值：释放字节数，全部文件记录 size_bytes 合计。
    异常：资料不存在 404；未删除（不在回收站）409；磁盘
    文件删失败抛 500 且不删任何库记录，资料仍在回收站
    可重试。先删全部磁盘文件、全部成功后才在一个事务里
    物理删元素、版本、可见名单、入库任务、文件记录与
    资料本行并写审计；申请与授权记录保留，审计保留。
    """
    # 查资料含已删除，MySQL 下行锁防与恢复并发：
    # 锁住资料行期间恢复的条件更新等锁，不出现恢复了又被删
    statement = select(Document).where(Document.id == document_id)
    # 会话绑定方言名，SQLite 测试库不支持 FOR UPDATE 跳过
    dialect_name = (
        session.bind.dialect.name if session.bind is not None else ""
    )
    if dialect_name == "mysql":
        # 锁定资料行直到本事务提交或回滚
        statement = statement.with_for_update()
    # 执行查询
    result = await session.execute(statement)
    # 资料对象
    document = result.scalars().first()
    # 不存在 404
    if document is None:
        raise ApiError(404, "not_found", "资料不存在")
    # 未删除资料不能直接物理删，须先删除进回收站留恢复窗口
    if document.deleted_at is None:
        raise ApiError(
            409,
            "document_not_in_recycle_bin",
            "资料未删除，不能物理删除，请先删除进回收站",
        )
    # 资料名称与删除时间快照，审计用（删行后对象不可再读）
    title = document.title
    deleted_at = document.deleted_at
    # 收集全部文件记录：各版本原文件加解析产物
    file_records = (
        await _document_file_records(session, [document_id])
    )[document_id]
    # 预计释放字节，同一文件记录只计一次
    released_bytes = sum(
        record.size_bytes for record in file_records.values()
    )
    # 存储键去重：多条记录同键时只删一次磁盘文件
    storage_keys = sorted(
        {record.storage_key for record in file_records.values()}
    )
    # 逐个严格删磁盘文件：任一失败抛错中止，不删库记录，
    # 已删掉的文件重试时按不存在视为已删，保证可重试推进
    try:
        for storage_key in storage_keys:
            # 严格删除，失败抛 ApiError 500
            storage.delete_file_strict(storage_key)
    except Exception:
        # 回滚未提交事务释放行锁，资料完整留在回收站
        await session.rollback()
        # 记日志供排查磁盘问题，不记文件内容
        logger.exception(
            "回收站物理删除删文件失败 documentId=%s mode=%s",
            document_id, mode,
        )
        # 原样抛出，手动接口转 500、自动清理下一轮重试
        raise
    # 文件记录 ID 列表，删 files 行用
    file_ids = list(file_records)
    try:
        # 物理删全部解析元素行，含已逻辑删除的旧批
        await session.execute(
            delete(DocumentElement).where(
                DocumentElement.document_id == document_id
            )
        )
        # 物理删可见角色名单全部行，含历史移出行
        await session.execute(
            delete(DocumentVisibilityRole).where(
                DocumentVisibilityRole.document_id == document_id
            )
        )
        # 物理删可见人员名单全部行
        await session.execute(
            delete(DocumentVisibilityUser).where(
                DocumentVisibilityUser.document_id == document_id
            )
        )
        # 物理删入库任务全部行，含已完成已取消
        await session.execute(
            delete(IngestionTask).where(
                IngestionTask.document_id == document_id
            )
        )
        # 物理删全部版本行
        await session.execute(
            delete(DocumentVersion).where(
                DocumentVersion.document_id == document_id
            )
        )
        # 物理删原文件与解析产物文件记录行
        if file_ids:
            await session.execute(
                delete(FileRecord).where(FileRecord.id.in_(file_ids))
            )
        # 物理删资料本行，仍以在回收站为条件防并发恢复后误删：
        # 行锁下正常必中，影响行数为 0 说明状态已变，回滚报错
        delete_result = await session.execute(
            delete(Document).where(
                Document.id == document_id,
                Document.deleted_at.is_not(None),
            )
        )
        if delete_result.rowcount == 0:
            # 状态已变（如已被恢复），回滚全部删行
            await session.rollback()
            raise ApiError(
                409, "document_not_in_recycle_bin", "资料不在回收站"
            )
        # 写物理删除审计，审计行保留不随资料删；
        # 申请与个人授权记录保留，批准时仍按资料已删 409
        await _audit(
            session, actor_user_id, "knowledge.document_purge",
            platform, "document", document_id, ip_address,
            {
                "name": title,
                "releasedBytes": released_bytes,
                "fileCount": len(storage_keys),
                "mode": mode,
                "deletedAt": _iso_utc(deleted_at),
            },
        )
        # 提交事务，删行与审计同一事务
        await session.commit()
    except Exception:
        # 删库失败回滚，记录仍在回收站；磁盘文件已删净，
        # 重试时缺失文件视为已删，删库可继续完成
        await session.rollback()
        raise
    # 同步删派生向量索引，物理删不留残留
    from app.modules.knowledge.retrieval import delete_document_index
    await delete_document_index(document_id)
    # 返回释放字节
    return released_bytes


async def purge_document(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 资料 ID
    document_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """手动立即物理删除回收站资料（管理员），不可恢复。

    入参：session 会话、admin 管理员、document_id 资料 ID、
    platform 来源端、ip_address 操作 IP。
    出参：无，接口返回 204。
    异常：不存在 404；未删除资料 409；磁盘文件删失败 500
    且资料仍在回收站可重试。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 共用物理删除实现，方式记 manual
    await _purge_document(
        session, document_id, admin.id, platform, ip_address, "manual"
    )


async def cleanup_expired_recycle_bin(
    # 数据库会话
    session: AsyncSession,
    # 当前时间，naive UTC；为空取真实当前时间，测试可注入
    now: datetime | None = None,
) -> dict[str, int]:
    """自动清理一轮到期回收站资料，逐份物理删除。

    入参：session 会话、now 当前时间（测试注入用）。
    返回值：统计字典 scanned 本轮扫到份数、purged 已物理
    删除份数、failed 失败份数、releasedBytes 释放字节。
    说明：到期口径 deleted_at 早于当前时间减保留天数；
    单轮最多处理 RECYCLE_CLEANUP_BATCH_SIZE 份，单份失败
    记日志不影响其他份，失败份下一轮巡检重试。
    """
    # 当前时间，注入优先
    current = now or _now()
    # 到期界限：删除时间早于此即保留期满
    deadline = current - timedelta(days=_recycle_retention_days())
    # 扫到期资料 ID，删除时间旧的先清，单轮限量
    result = await session.execute(
        select(Document.id)
        .where(
            Document.deleted_at.is_not(None),
            Document.deleted_at < deadline,
        )
        .order_by(Document.deleted_at.asc())
        .limit(RECYCLE_CLEANUP_BATCH_SIZE)
    )
    # 到期资料 ID 列表
    document_ids = list(result.scalars().all())
    # 本轮统计
    stats = {
        "scanned": len(document_ids),
        "purged": 0,
        "failed": 0,
        "releasedBytes": 0,
    }
    # 逐份独立物理删除，单份失败不影响其他份
    for document_id in document_ids:
        try:
            # 自动物理删除，方式记 auto、无操作人
            released = await _purge_document(
                session, document_id, None, None, None, "auto"
            )
            # 累计成功份数与释放字节
            stats["purged"] += 1
            stats["releasedBytes"] += released
        except Exception:
            # 回滚本份未提交事务，下一份继续、失败份下轮重试
            await session.rollback()
            # 累计失败份数并记日志
            stats["failed"] += 1
            logger.exception(
                "回收站到期自动物理删除失败 documentId=%s", document_id
            )
    # 返回本轮统计
    return stats


async def run_recycle_cleanup_loop() -> None:
    """回收站自动清理后台循环：启动先跑一轮，之后按间隔巡检。

    入参：无。出参：无，进程存活期间常驻；单轮异常记日志
    不退出循环。间隔取 DOCUMENT_RECYCLE_CLEANUP_INTERVAL_
    SECONDS，默认每小时；多实例只在一台开启 worker。
    """
    # 会话工厂延迟导入，避免模块加载期循环依赖
    from app.core.database import async_session_factory

    # 周期清理
    while True:
        try:
            async with async_session_factory() as session:
                # 执行一轮到期清理
                stats = await cleanup_expired_recycle_bin(session)
                # 有到期资料才记日志，无事不刷屏
                if stats["scanned"]:
                    logger.info("回收站自动清理完成：%s", stats)
        except asyncio.CancelledError:
            # 进程关闭时退出循环
            raise
        except Exception:
            # 单轮异常记日志，下一轮继续
            logger.exception("回收站自动清理轮次失败")
        # 睡一个巡检间隔，下限 60 秒防误配高频扫库
        await asyncio.sleep(
            max(
                60,
                settings.document_recycle_cleanup_interval_seconds
                or 3600,
            )
        )

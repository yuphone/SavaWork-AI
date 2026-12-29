"""MinerU 解析对接业务层（主服务侧）。

依据 docs/serve/mineru-integration-plan.md 与内部契约
docs/api/internal/parse-service.yaml（协议版本 1）：
主服务把 taskId 推入 Redis 队列 savawork:parse:queue，解析服务
适配层领任务后换任务详情与原文件短期签名下载地址（默认 30 分钟、
Range 断点续传），解析完回推结果包短期下载地址，主服务自取、
校验清单大小与哈希、防路径穿越解包、元素整批换版落
document_elements、图片存 files 表（category=element），资料先
ready、图片表格摘要后台异步补（公司指定模型，无则保持 pending
不冒充）。失败十项分可重试与不可重试，自动重试 2 次共 3 次、
退避 1/5 分钟、超时动态封顶 2 小时，全部可配置；巡检回收超时
任务并先向解析服务查询结果。幂等：重复回推只认第一次成功结果，
迟到旧版本与已逻辑删除资料的回推直接丢弃。
同机与独立 GPU 机只改配置（PARSE_SERVICE_URL、
PARSE_PUBLIC_BASE_URL、PARSE_SERVICE_KEY），不改代码。
"""

# asyncio：后台巡检与摘要 worker 循环
import asyncio
# base64：图片摘要多模态消息的 data URI 编码
import base64
# hashlib：元素内容哈希与签名下载 HMAC
import hashlib
# hmac：签名下载令牌生成与常数时间校验
import hmac
# json：结构化结果 JSON 解析与清单落库
import json
# logging：派单、巡检、摘要等后台异常记录
import logging
# mimetypes：图片原件 MIME 推断
import mimetypes
# re：Markdown 兜底拆元素与表格行列计数
import re
# tarfile：结果包 tar 格式安全解包
import tarfile
# tempfile：结果包下载与解包临时目录
import tempfile
# uuid：不透明字符串 ID 生成
import uuid
# zipfile：结果包 zip 格式安全解包
import zipfile
# datetime：UTC 时间与退避、过期计算
from datetime import datetime, timedelta, timezone
# pathlib.Path：临时文件与结果包内路径处理
from pathlib import Path, PurePosixPath
# typing.Any：结构化 JSON 任意结构
from typing import Any
# urllib.parse：结果包地址主机校验防 SSRF
from urllib.parse import urlparse

# httpx：结果包自取下载、解析服务巡检查询、摘要模型调用
import httpx
# SQLAlchemy 查询构造与条件更新
from sqlalchemy import func, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession
# SQLAlchemy 列延迟加载：排序查询不带大字段进排序内存
from sqlalchemy.orm import defer

# 全局配置：解析服务地址、共享密钥、重试与超时参数
from app.core.config import get_settings
# 统一业务异常
from app.core.errors import ApiError
# Redis 客户端：解析任务队列派发
from app.core.redis_client import redis_client
# 模型 Key 解密：摘要调用公司指定模型时服务端内部使用
from app.core.security import decrypt_secret
# 文件存储共享层：结果文件落存储与图片原件读取
from app.core import storage
# 账号域数据层模型：审计与文件记录复用
from app.modules.auth.models import AuditLog, FileRecord
# 本域数据层模型
from app.modules.knowledge.models import (
    Document,
    DocumentElement,
    DocumentVersion,
    IngestionTask,
)
# 内部接口出入参模型
from app.modules.knowledge.parse_schemas import ParseTaskResultIn
# 模型域数据层：公司指定模型查询
from app.modules.models.models import ModelConfig
# 模型类型判定：摘要只用对话模型，排除向量模型
from app.modules.models.model_capabilities import model_type_from_params
# 模型域地址拼接与复检，与聊天生成共用同一口径
from app.modules.models.service import (
    model_chat_completions_url,
    validate_saved_model_base_url,
)

# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()

# 任务协议版本，契约固定为 1
PROTOCOL_VERSION = 1
# Redis 解析任务队列键，契约固定，适配层从此领任务
PARSE_QUEUE_KEY = "savawork:parse:queue"
# 已派发标记键前缀：防巡检与启动恢复重复推送同一任务进队列
QUEUED_MARKER_PREFIX = "savawork:parse:queued:"
# 已派发标记有效秒数：任务在队列排队期间不重复派，超长排队后允许重派
QUEUED_MARKER_TTL_SECONDS = 24 * 3600
# 失败代码十项到可重试与否的映射，契约口径为唯一准绳：
# 不可重试五项直接 failed，可重试五项自动重试
FAILURE_RETRYABLE: dict[str, bool] = {
    "FILE_CORRUPTED": False,
    "FILE_ENCRYPTED": False,
    "FORMAT_UNSUPPORTED": False,
    "FILE_TOO_LARGE": False,
    "PAGE_LIMIT_EXCEEDED": False,
    "PARSE_TIMEOUT": True,
    "PARSE_SERVICE_UNAVAILABLE": True,
    "DOWNLOAD_FAILED": True,
    "RESOURCE_EXHAUSTED": True,
    "UNKNOWN_INTERNAL": True,
}
# 未知内部错误兜底只自动重试一次（总尝试 2 次），其余可重试项共 3 次
UNKNOWN_INTERNAL_MAX_ATTEMPTS = 2
# 档位可选值
ALLOWED_TIERS = {"flash", "basic", "standard"}
# 需生成摘要的元素类型：图片与表格
SUMMARY_ELEMENT_TYPES = {"image", "table"}
# 结果包内文件个数上限，防异常包耗尽资源
RESULT_MAX_FILES = 20000


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 ing、elm、fil、aud
    prefix: str,
) -> str:
    """生成不透明字符串 ID，总长不超 varchar(36)。

    入参：prefix 前缀。返回值：前缀加下划线加 32 位十六进制。
    """
    # uuid4 十六进制拼前缀
    return f"{prefix}_{uuid.uuid4().hex}"


def _iso_utc(
    # 库表 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库表 UTC 时间转 ISO 8601 带时区字符串。

    入参：value naive UTC 时间。返回值：带 +00:00 的 ISO 字符串。
    """
    # 空值返回 None 供出参省略
    if value is None:
        return None
    # 补 UTC 时区标记后输出
    return value.replace(tzinfo=timezone.utc).isoformat()


def retry_backoff_seconds() -> list[int]:
    """解析自动重试退避秒数配置。

    返回值：退避秒数列表，依次用于第 1、2 次重试；
    配置非法时回落契约默认 60、300 秒。
    """
    # 逐段解析逗号分隔配置，只保留正整数
    values: list[int] = []
    for part in (settings.parse_retry_backoff_seconds or "").split(","):
        # 去空格后尝试转整数
        part = part.strip()
        if part.isdigit() and int(part) > 0:
            values.append(int(part))
    # 配置为空或非法回落默认退避 1 分钟、5 分钟
    return values or [60, 300]


def compute_timeout_seconds(
    # 已知页数，上次尝试回推过时有，未知传 None
    page_count: int | None,
    # 原文件大小字节，页数未知时按大小估算
    file_size: int,
) -> int:
    """动态计算单任务解析超时秒数，封顶可配置（默认 2 小时）。

    入参：page_count 已知页数、file_size 原文件大小。
    返回值：基础秒数加页数或大小追加，封顶后秒数。
    """
    # 基础秒数起算
    timeout = settings.parse_timeout_base_seconds
    if page_count:
        # 页数已知按每页秒数追加
        timeout += page_count * settings.parse_timeout_per_page_seconds
    else:
        # 页数未知按原文件每 MB 秒数追加
        timeout += int(file_size / (1024 * 1024)) * (
            settings.parse_timeout_per_mb_seconds
        )
    # 封顶兜底，不让单任务无限挂起
    return min(timeout, settings.parse_timeout_cap_seconds)


def tier_ceiling() -> str:
    """取管理员全公司档位封顶配置。

    返回值：flash/basic/standard 之一，配置非法回落 standard。
    """
    # 归一化配置值后校验
    value = (settings.parse_tier_ceiling or "standard").strip().lower()
    # 合法原样返回，非法回落最高档不误伤解析质量
    return value if value in ALLOWED_TIERS else "standard"


def public_base_url() -> str:
    """取主服务对解析服务可达的基址。

    返回值：去掉尾斜杠的基址；未配置时按监听地址拼装，
    同机跑法即 http://127.0.0.1:8000。
    """
    # 配置基址优先，独立 GPU 机改内网地址即切换
    base = (settings.parse_public_base_url or "").strip().rstrip("/")
    if base:
        return base
    # 未配置按监听地址拼装兜底
    return f"http://{settings.app_host}:{settings.app_port}"


def verify_service_key(
    # 请求头 X-Parse-Service-Key 原始值，可为空
    provided: str | None,
) -> None:
    """校验内部共享密钥，内部接口共用。

    入参：provided 请求头密钥。
    出参：无，校验通过静默返回。
    异常：服务端未配置密钥或密钥不匹配抛 401，
    不区分两种情形、不泄露配置状态。
    """
    # 服务端密钥未配置时一律拒绝，不带病开放内部接口
    expected = settings.parse_service_key or ""
    if not expected or not provided:
        raise ApiError(401, "unauthorized", "内部共享密钥缺失或错误")
    # 常数时间比较防时序猜测
    if not hmac.compare_digest(provided, expected):
        raise ApiError(401, "unauthorized", "内部共享密钥缺失或错误")


def _sign_download(
    # 解析任务标识
    task_id: str,
    # 过期时间戳，Unix 秒
    expires_at: int,
) -> str:
    """生成原文件签名下载令牌。

    入参：task_id 任务标识、expires_at 过期时间戳。
    返回值：HMAC-SHA256 十六进制令牌，密钥用共享密钥。
    """
    # 令牌绑定任务与过期时间，改任一即失效
    message = f"{task_id}.{expires_at}".encode("utf-8")
    # 以共享密钥为 HMAC 键
    key = (settings.parse_service_key or "").encode("utf-8")
    # 返回十六进制签名
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def build_download_url(
    # 解析任务标识
    task_id: str,
) -> tuple[str, datetime]:
    """拼原文件短期签名下载地址。

    入参：task_id 任务标识。
    返回值：(下载地址, 过期时间 naive UTC)，默认 30 分钟有效。
    """
    # 过期时间按配置分钟数计算
    expires = _now() + timedelta(
        minutes=max(1, settings.parse_download_expire_minutes)
    )
    # 过期时间戳进签名
    expires_ts = int(expires.replace(tzinfo=timezone.utc).timestamp())
    # 签名令牌
    token = _sign_download(task_id, expires_ts)
    # 拼完整地址，基址决定同机或独立 GPU 机可达性
    url = (
        f"{public_base_url()}/internal/parse-tasks/{task_id}/download"
        f"?expires={expires_ts}&token={token}"
    )
    # 返回地址与过期时间
    return url, expires


async def _audit(
    # 数据库会话
    session: AsyncSession,
    # 操作类型，如 knowledge.parse_result
    action: str,
    # 资料 ID，目标定位
    document_id: str,
    # 操作详情字典，不记密钥与文件内容
    detail: dict,
) -> None:
    """写一条解析审计，只 add 不提交，与业务变更同一事务。

    入参：session 会话、action 操作类型、document_id 资料 ID、
    detail 关键详情（任务、版本、档位、耗时、失败原因）。
    出参：无。操作人为空（解析服务非员工账号）。
    """
    # 当前时间
    now = _now()
    # 组装审计记录，来源端无员工端概念记 desktop 占位口径
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=None,
            action=action,
            target_type="document",
            target_id=document_id or None,
            platform=None,
            ip_address=None,
            detail=detail,
            created_at=now,
            updated_at=now,
            created_platform="desktop",
        )
    )


async def enqueue_task_id(
    # 解析任务标识
    task_id: str,
    # 是否强制推送：巡检确认任务不在队列时用，默认靠标记防重复
    force: bool = False,
) -> bool:
    """把任务标识推入 Redis 解析队列。

    入参：task_id 任务标识、force 是否强制推送。
    返回值：True 已推送，False 已有派发标记未重复推送。
    异常：Redis 不可用时抛错，调用方决定降级（任务留 DB 巡检补派）。
    """
    # 派发标记键
    marker = f"{QUEUED_MARKER_PREFIX}{task_id}"
    if force:
        # 强制推送先刷新标记再入队
        await redis_client.set(marker, "1", ex=QUEUED_MARKER_TTL_SECONDS)
    else:
        # 标记不存在才占位，防启动恢复与巡检重复推送
        claimed = await redis_client.set(
            marker, "1", ex=QUEUED_MARKER_TTL_SECONDS, nx=True
        )
        if not claimed:
            # 已派发过且未开始，不重复入队
            return False
    # 任务标识入队，适配层领任务后换详情
    await redis_client.rpush(PARSE_QUEUE_KEY, task_id)
    # 已推送
    return True


async def dispatch_task(
    # 解析任务标识
    task_id: str,
) -> bool:
    """尽力派发解析任务到 Redis，失败只记日志不抛错。

    入参：task_id 任务标识。
    返回值：True 已推送或已派发，False Redis 不可用待巡检补派。
    说明：上传等主流程不因 Redis 抖动失败，任务已落库，
    巡检与启动恢复会补派 queued 任务。
    """
    try:
        # 推送队列，标记防重复
        await enqueue_task_id(task_id)
        return True
    except Exception:
        # Redis 不可用记日志，任务留 queued 等巡检补派
        logger.exception("解析任务派发失败待巡检补派 taskId=%s", task_id)
        return False


async def _queued_task_ids() -> set[str] | None:
    """读 Redis 解析队列现有任务标识集合。

    返回值：队列内任务标识集合；Redis 不可用返回 None。
    说明：巡检与启动恢复据此判断任务是否真的还在队列，
    标记残留但队列已空时强制补派，不让任务卡死 queued。
    """
    try:
        # 读队列前一万条，足够覆盖中小企业积压
        items = await redis_client.lrange(PARSE_QUEUE_KEY, 0, 9999)
        return set(items or [])
    except Exception:
        # Redis 不可用返回 None，调用方按标记口径派发
        logger.warning("读取解析队列失败")
        return None


async def _clear_queued_marker(
    # 解析任务标识
    task_id: str,
) -> None:
    """清除派发标记，任务开始、结束或待重试时调用。

    入参：task_id 任务标识。出参：无，Redis 异常静默忽略。
    """
    try:
        # 删除标记，后续重试或补派可重新入队
        await redis_client.delete(f"{QUEUED_MARKER_PREFIX}{task_id}")
    except Exception:
        # 清标记失败不影响主流程，标记有过期时间兜底
        logger.warning("清除解析派发标记失败 taskId=%s", task_id)



async def ensure_parse_task_async(
    # 数据库会话
    session: AsyncSession,
    # 资料对象
    document: Document,
    # 资料版本对象，任务针对的版本
    version: DocumentVersion,
    # 来源端标记
    platform: str,
    # 排队时间
    now: datetime,
) -> tuple[IngestionTask, bool]:
    """确保当前版本有一条 parse 排队任务，已有则复用不重复派。

    入参：session 会话、document 资料、version 版本、
    platform 来源端、now 排队时间。
    返回值：(任务对象, 是否新建)。只 add 不提交，调用方提交后
    再 dispatch_task 派发 Redis。
    """
    # 查同资料同版本未结束的 parse 任务
    result = await session.execute(
        select(IngestionTask)
        .where(
            IngestionTask.document_id == document.id,
            IngestionTask.document_version_id == version.id,
            IngestionTask.task_type == "parse",
            IngestionTask.status.in_(("queued", "running")),
            IngestionTask.deleted_at.is_(None),
        )
        .order_by(IngestionTask.created_at.desc())
        # 只取最新一条，大字段延迟加载不进排序内存防 sort memory 溢出
        .limit(1)
        .options(
            defer(IngestionTask.result_manifest),
            defer(IngestionTask.error_message),
        )
    )
    # 已有任务复用，不重复建不重复派
    existing = result.scalars().first()
    if existing is not None:
        return existing, False
    # 新建排队任务，协议版本 1
    task = IngestionTask(
        id=_new_id("ing"),
        document_id=document.id,
        document_version_id=version.id,
        task_type="parse",
        status="queued",
        protocol_version=PROTOCOL_VERSION,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 加入会话待调用方提交
    session.add(task)
    # 返回新任务
    return task, True


async def ensure_summary_task_async(
    # 数据库会话
    session: AsyncSession,
    # 资料对象
    document: Document,
    # 资料版本对象
    version: DocumentVersion,
    # 排队时间
    now: datetime,
) -> tuple[IngestionTask, bool]:
    """确保当前版本有一条 summarize 排队任务，已有则复用。

    入参：session 会话、document 资料、version 版本、now 时间。
    返回值：(任务对象, 是否新建)。摘要由主服务 worker 消费，
    任务行只作进度追溯，不进 Redis 解析队列。
    """
    # 查同版本未结束的摘要任务
    result = await session.execute(
        select(IngestionTask)
        .where(
            IngestionTask.document_id == document.id,
            IngestionTask.document_version_id == version.id,
            IngestionTask.task_type == "summarize",
            IngestionTask.status.in_(("queued", "running")),
            IngestionTask.deleted_at.is_(None),
        )
        .order_by(IngestionTask.created_at.desc())
        # 只取最新一条，大字段延迟加载不进排序内存防 sort memory 溢出
        .limit(1)
        .options(
            defer(IngestionTask.result_manifest),
            defer(IngestionTask.error_message),
        )
    )
    # 已有复用
    existing = result.scalars().first()
    if existing is not None:
        return existing, False
    # 新建摘要排队任务
    task = IngestionTask(
        id=_new_id("ing"),
        document_id=document.id,
        document_version_id=version.id,
        task_type="summarize",
        status="queued",
        protocol_version=PROTOCOL_VERSION,
        created_at=now,
        updated_at=now,
        created_platform="desktop",
    )
    # 加入会话待调用方提交
    session.add(task)
    # 返回新任务
    return task, True


async def _load_task_context(
    # 数据库会话
    session: AsyncSession,
    # 解析任务标识
    task_id: str,
) -> tuple[IngestionTask, Document, DocumentVersion, FileRecord] | None:
    """按任务标识加载任务、资料、版本与原文件记录。

    入参：session 会话、task_id 任务标识。
    返回值：四元组；任务不存在或关联行缺失返回 None。
    说明：含已逻辑删除行，丢弃与 404 口径由调用方按状态决定。
    """
    # 查任务行，含已删除供回推丢弃判断
    result = await session.execute(
        select(IngestionTask).where(IngestionTask.id == task_id)
    )
    # 任务对象
    task = result.scalars().first()
    if task is None or not task.document_version_id:
        return None
    # 查资料行，含已删除
    result = await session.execute(
        select(Document).where(Document.id == task.document_id)
    )
    # 资料对象
    document = result.scalars().first()
    # 查版本行
    result = await session.execute(
        select(DocumentVersion).where(
            DocumentVersion.id == task.document_version_id
        )
    )
    # 版本对象
    version = result.scalars().first()
    if document is None or version is None:
        return None
    # 查原文件记录
    result = await session.execute(
        select(FileRecord).where(FileRecord.id == version.file_id)
    )
    # 文件记录对象
    file_record = result.scalars().first()
    if file_record is None:
        return None
    # 返回完整上下文
    return task, document, version, file_record


def _is_discarded(
    # 解析任务对象
    task: IngestionTask,
    # 资料对象
    document: Document,
) -> str | None:
    """判断任务结果是否应丢弃。

    入参：task 任务、document 资料。
    返回值：丢弃原因，None 表示正常处理。资料已逻辑删除、
    任务已取消或已被新版本替代时丢弃，不复活不覆盖。
    """
    # 资料已删丢弃
    if document.deleted_at is not None:
        return "资料已逻辑删除，结果丢弃"
    # 任务已取消或已逻辑删除丢弃
    if task.status == "cancelled" or task.deleted_at is not None:
        return "任务已取消，结果丢弃"
    # 任务版本不是当前版本，迟到旧版本丢弃
    if document.current_version_id != task.document_version_id:
        return "已被新版本替代，迟到结果丢弃"
    # 正常处理
    return None


async def get_task_detail(
    # 数据库会话
    session: AsyncSession,
    # 解析任务标识
    task_id: str,
) -> dict:
    """换解析任务详情与原文件短期签名下载地址。

    入参：session 会话、task_id 任务标识。
    返回值：契约 ParseTaskDetail 字典。
    异常：任务不存在、已取消、资料已删或隔离文件抛 404，
    适配层丢弃该任务不解析。
    """
    # 加载任务上下文
    context = await _load_task_context(session, task_id)
    if context is None:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 解包上下文
    task, document, version, file_record = context
    # 已结束、已丢弃或隔离文件不给详情
    if (
        _is_discarded(task, document) is not None
        or task.status in ("succeeded", "failed")
        or file_record.quarantined
    ):
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 签名下载地址与过期时间，过期重新调用本接口换新
    download_url, expires = build_download_url(task.id)
    # 文件类型标识取扩展名小写
    file_name = file_record.original_name or document.title
    # 扩展名去点
    file_type = Path(file_name).suffix.lstrip(".").lower() or None
    # 组装契约出参，内容哈希以版本行优先、文件记录兜底
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "taskId": task.id,
        "documentId": document.id,
        "documentVersion": version.version_no,
        "contentHash": version.content_hash or file_record.sha256 or "",
        "fileName": file_name,
        "fileType": file_type,
        "fileSize": file_record.size_bytes,
        "tierCeiling": tier_ceiling(),
        "downloadUrl": download_url,
        "downloadExpiresAt": _iso_utc(expires),
        "callbackUrl": (
            f"{public_base_url()}/internal/parse-tasks/{task.id}/result"
        ),
    }


async def get_download_target(
    # 数据库会话
    session: AsyncSession,
    # 解析任务标识
    task_id: str,
    # 签名过期时间戳查询参数
    expires: int,
    # 签名令牌查询参数
    token: str,
) -> tuple[Path, str, str]:
    """校验签名并取原文件下载目标，Range 由文件响应层处理。

    入参：session 会话、task_id 任务标识、expires 过期时间戳、
    token 签名令牌。
    返回值：(本地路径, 下载文件名, MIME 类型)。
    异常：签名不对或已过期抛 401；任务已丢弃或文件丢失抛 404/500。
    """
    # 过期先判，过期重新换任务详情取新地址
    now_ts = int(datetime.now(timezone.utc).timestamp())
    if expires < now_ts:
        raise ApiError(401, "unauthorized", "下载地址已过期，请重新换取")
    # 常数时间校验签名，绑定任务与过期时间
    if not hmac.compare_digest(token or "", _sign_download(task_id, expires)):
        raise ApiError(401, "unauthorized", "下载地址签名不正确")
    # 加载任务上下文
    context = await _load_task_context(session, task_id)
    if context is None:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 解包上下文
    task, document, _version, file_record = context
    # 已删除、已取消、旧版本或隔离文件不给下载
    if _is_discarded(task, document) is not None or file_record.quarantined:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 本地路径含穿越校验，s3 未接入明确报错
    path = storage.local_path(file_record.storage_key)
    # 存储文件丢失 500 并记日志，不返回空文件
    if not path.is_file():
        logger.error(
            "解析原文件丢失 taskId=%s storageKey=%s",
            task_id, file_record.storage_key,
        )
        raise ApiError(500, "storage_error", "文件存储不可用")
    # 返回路径、文件名与 MIME
    return (
        path,
        file_record.original_name or document.title,
        file_record.mime_type or "application/octet-stream",
    )


async def report_started(
    # 数据库会话
    session: AsyncSession,
    # 解析任务标识
    task_id: str,
    # 报开始入参对象，含协议版本与实际档位
    payload: Any,
) -> dict:
    """记录解析开始：状态转 processing，记档位与开始时间。

    入参：session 会话、task_id 任务标识、payload 报开始入参。
    返回值：契约 ParseTaskAck 字典；重复报开始幂等不重复计数。
    异常：协议版本不对 400；任务不存在或资料已删 404；
    任务已结束或已被新版本替代 409，适配层应停止。
    """
    # 协议版本核对，不认识的版本拒绝不猜
    if payload.protocolVersion != PROTOCOL_VERSION:
        raise ApiError(400, "invalid_argument", "任务协议版本不支持")
    # 加载任务上下文
    context = await _load_task_context(session, task_id)
    if context is None:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 解包上下文
    task, document, version, _file_record = context
    # 资料已删按不存在处理
    if document.deleted_at is not None:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 已结束或已被替代返回 409，适配层停止本次解析
    if _is_discarded(task, document) is not None or task.status in (
        "succeeded", "failed",
    ):
        raise ApiError(
            409, "TASK_SUPERSEDED", "任务已结束或已被新版本替代"
        )
    # 当前时间
    now = _now()
    if task.status == "queued":
        # 首次开始：任务转 running、尝试次数加一、记档位与版本
        task.status = "running"
        task.attempt_count = (task.attempt_count or 0) + 1
        task.started_at = now
        task.finished_at = None
        task.next_retry_at = None
        task.tier = payload.tier
        task.tier_reason = payload.tierReason
        task.mineru_version = payload.mineruVersion
        task.updated_at = now
        # 资料与版本状态转 processing，档位同步
        document.status = "processing"
        document.parse_tier = payload.tier
        document.updated_at = now
        version.status = "processing"
        version.parse_tier = payload.tier
        version.updated_at = now
        # 记开始审计
        await _audit(
            session, "knowledge.parse_started", document.id,
            {
                "taskId": task.id, "version": version.version_no,
                "tier": payload.tier, "tierReason": payload.tierReason,
                "attemptCount": task.attempt_count,
            },
        )
        # 提交状态流转
        await session.commit()
    # 重复报开始幂等：已 running 直接回执不重复计数
    # 清派发标记，后续重试可重新入队
    await _clear_queued_marker(task_id)
    # 返回回执
    return {"taskId": task_id, "accepted": True}


async def _apply_failure(
    # 数据库会话
    session: AsyncSession,
    # 解析任务对象
    task: IngestionTask,
    # 资料对象
    document: Document,
    # 资料版本对象
    version: DocumentVersion,
    # 失败代码十项之一
    failure_code: str,
    # 失败原因，给管理员看
    failure_reason: str,
    # 本次耗时毫秒，可为空（巡检超时无回推耗时）
    duration_ms: int | None,
    # 实际档位，可为空
    tier: str | None,
    # MinerU 版本，可为空
    mineru_version: str | None,
) -> dict:
    """应用解析失败：可重试排退避重试，不可重试或耗尽标 failed。

    入参：session 会话、task/document/version 上下文、
    failure_code/failure_reason 失败信息、duration_ms 耗时、
    tier/mineru_version 实际档位与版本。
    返回值：契约 ParseTaskAck 字典。本函数提交事务，
    待重试任务由巡检到退避时间后派发，不立即入队。
    """
    # 当前时间
    now = _now()
    # 未报开始就失败（如下载失败）也算一次尝试
    if not task.attempt_count:
        task.attempt_count = 1
    # 可重试口径以失败代码映射为准，不盲信回推 retryable 字段
    retryable = FAILURE_RETRYABLE.get(failure_code, True)
    # 总尝试上限：未知内部错误只重试一次，其余按配置共 3 次
    max_attempts = (
        min(settings.parse_max_attempts, UNKNOWN_INTERNAL_MAX_ATTEMPTS)
        if failure_code == "UNKNOWN_INTERNAL"
        else settings.parse_max_attempts
    )
    # 任务明细落库
    task.failure_code = failure_code
    task.error_message = failure_reason
    task.duration_ms = duration_ms
    if tier:
        task.tier = tier
    if mineru_version:
        task.mineru_version = mineru_version
    task.updated_at = now
    if retryable and task.attempt_count < max_attempts:
        # 自动重试：退避取第 retry_count 段，超出列表用最后一段
        backoffs = retry_backoff_seconds()
        # 本次退避秒数
        backoff = backoffs[min(task.retry_count or 0, len(backoffs) - 1)]
        # 任务回 queued 等巡检到点派发，自动重试次数加一
        task.status = "queued"
        task.retry_count = (task.retry_count or 0) + 1
        task.next_retry_at = now + timedelta(seconds=backoff)
        task.finished_at = None
        # 资料与版本回待解析，失败信息只记任务不冒充最终失败
        document.status = "pending_parse"
        document.updated_at = now
        version.status = "pending_parse"
        version.updated_at = now
        # 记重试审计，资源不足提示降并发或换大机器
        await _audit(
            session, "knowledge.parse_retry_scheduled", document.id,
            {
                "taskId": task.id, "version": version.version_no,
                "failureCode": failure_code, "failureReason": failure_reason,
                "attemptCount": task.attempt_count,
                "nextRetryAt": _iso_utc(task.next_retry_at),
            },
        )
        # 提交重试安排
        await session.commit()
        # 清派发标记，巡检到点可重新入队
        await _clear_queued_marker(task.id)
        # 回执说明已安排重试
        return {
            "taskId": task.id, "accepted": True,
            "reason": f"可重试失败，已安排自动重试（退避 {backoff} 秒）",
        }
    # 不可重试或重试耗尽：任务与资料标 failed 并写明代码与原因
    task.status = "failed"
    task.finished_at = now
    task.next_retry_at = None
    document.status = "failed"
    document.failure_code = failure_code
    document.process_error = failure_reason
    document.updated_at = now
    version.status = "failed"
    version.failure_code = failure_code
    version.process_error = failure_reason
    version.updated_at = now
    # 记最终失败审计
    await _audit(
        session, "knowledge.parse_failed", document.id,
        {
            "taskId": task.id, "version": version.version_no,
            "failureCode": failure_code, "failureReason": failure_reason,
            "attemptCount": task.attempt_count, "durationMs": duration_ms,
        },
    )
    # 提交失败状态
    await session.commit()
    # 清派发标记
    await _clear_queued_marker(task.id)
    # 返回回执
    return {"taskId": task.id, "accepted": True}


def _safe_rel_path(
    # 结果包内相对路径原始值
    raw: str,
) -> str | None:
    """校验并归一化结果包内相对路径，防路径穿越。

    入参：raw 包内路径。返回值：归一化相对路径，
    绝对路径、含 .. 段或为空返回 None 表示拒绝。
    """
    # 统一斜杠并去首尾空格
    value = (raw or "").strip().replace("\\", "/")
    if not value or value.startswith("/"):
        return None
    # 逐段校验，拒绝 .. 与空段穿越写法
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    # 拼归一化相对路径
    return "/".join(parts)


async def _download_package(
    # 结果包短期下载地址
    url: str,
    # 落盘目标路径
    dest: Path,
) -> None:
    """自取下载结果包，支持 Range 断点续传重试。

    入参：url 下载地址、dest 落盘路径。
    出参：无。异常：多次尝试仍失败抛 ApiError 503，
    适配层可重试回推或巡检重新换地址，不把下载失败误标解析失败。
    """
    # 大小上限字节，防异常大包打满磁盘
    max_bytes = max(1, settings.parse_result_max_mb) * 1024 * 1024
    # 最多尝试 3 次，断点续传接着已下载部分
    last_error: Exception | None = None
    for _attempt in range(3):
        # 已下载字节数，续传偏移
        offset = dest.stat().st_size if dest.exists() else 0
        # 请求头：有已下载部分带 Range
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        # 共享密钥随请求带上，适配层可校验来源
        if settings.parse_service_key:
            headers["X-Parse-Service-Key"] = settings.parse_service_key
        try:
            # 流式下载，大包不全量进内存
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, read=300.0),
                follow_redirects=True,
            ) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    # 服务端不支持 Range 返回 200 时从头重下
                    if offset and resp.status_code == 200:
                        offset = 0
                    # 非 200/206 视为下载失败
                    if resp.status_code not in (200, 206):
                        raise ApiError(
                            503, "result_package_unavailable",
                            f"结果包下载失败（HTTP {resp.status_code}）",
                        )
                    # 追加或覆写落盘
                    mode = "ab" if offset else "wb"
                    with dest.open(mode) as sink:
                        async for chunk in resp.aiter_bytes(1024 * 1024):
                            # 累计大小超上限立即拒绝
                            offset += len(chunk)
                            if offset > max_bytes:
                                raise ApiError(
                                    400, "invalid_argument",
                                    "结果包超过大小上限，拒绝入库",
                                )
                            # 写入一块
                            sink.write(chunk)
            # 下载完成
            return
        except ApiError:
            # 明确业务错误不重试续传
            raise
        except Exception as exc:  # noqa: BLE001 网络异常统一续传重试
            # 记录后下一轮带 Range 续传
            last_error = exc
            logger.warning("结果包下载中断准备续传：%s", exc)
    # 三次仍失败返回 503，任务保持 running 等回推重试或巡检
    raise ApiError(
        503, "result_package_unavailable",
        f"结果包下载失败，请重试回推：{last_error}",
    )


def _extract_package(
    # 结果包归档文件路径，zip 或 tar 系列
    archive: Path,
    # 清单条目列表，每项含 fileName/size/sha256
    manifest: list[dict],
    # 解包目标目录
    dest_dir: Path,
) -> dict[str, Path]:
    """校验清单并安全解包结果包。

    入参：archive 归档路径、manifest 清单、dest_dir 目标目录。
    返回值：归一化相对路径到解包文件路径的映射。
    异常：清单路径穿越、文件缺失、大小或哈希对不上抛 400；
    归档内穿越条目与链接条目一律拒绝，不写目标目录外。
    """
    # 清单先逐项校验路径与重复
    expected: dict[str, dict] = {}
    for item in manifest:
        # 归一化清单路径
        rel = _safe_rel_path(str(item.get("fileName") or ""))
        if rel is None or rel in expected:
            raise ApiError(400, "invalid_argument", "结果包清单路径不合法")
        # 记录期望大小与哈希
        expected[rel] = item
    # 清单为空或过多拒绝
    if not expected or len(expected) > RESULT_MAX_FILES:
        raise ApiError(400, "invalid_argument", "结果包清单为空或文件过多")
    # 解包目录建好
    dest_dir.mkdir(parents=True, exist_ok=True)
    # 已解出文件映射
    extracted: dict[str, Path] = {}
    # 按魔数识别归档格式：zip 头 PK，其余按 tar 尝试
    head = archive.read_bytes()[:4]
    if head[:2] == b"PK":
        # zip 解包：逐条校验路径，只解清单内文件
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                # 目录条目跳过
                if info.is_dir():
                    continue
                # 归一化条目路径，穿越条目拒绝整包
                rel = _safe_rel_path(info.filename)
                if rel is None:
                    raise ApiError(
                        400, "invalid_argument", "结果包内含不安全路径"
                    )
                # 清单外文件忽略不落盘
                if rel not in expected:
                    continue
                # 目标路径并确保在解包目录内
                target = (dest_dir / rel).resolve()
                if dest_dir.resolve() not in target.parents:
                    raise ApiError(
                        400, "invalid_argument", "结果包内含不安全路径"
                    )
                # 建父目录并流式写出
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as source, target.open("wb") as sink:
                    # 分块拷贝防大文件进内存
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        sink.write(chunk)
                # 记录解出文件
                extracted[rel] = target
    else:
        # tar 系列解包：拒绝链接与穿越条目，只解清单内普通文件
        with tarfile.open(archive) as bundle:
            for member in bundle.getmembers():
                # 非普通文件（链接、设备等）一律拒绝
                if not member.isfile():
                    if member.isdir():
                        continue
                    raise ApiError(
                        400, "invalid_argument", "结果包内含不安全条目"
                    )
                # 归一化条目路径
                rel = _safe_rel_path(member.name)
                if rel is None:
                    raise ApiError(
                        400, "invalid_argument", "结果包内含不安全路径"
                    )
                # 清单外文件忽略
                if rel not in expected:
                    continue
                # 目标路径穿越校验
                target = (dest_dir / rel).resolve()
                if dest_dir.resolve() not in target.parents:
                    raise ApiError(
                        400, "invalid_argument", "结果包内含不安全路径"
                    )
                # 取文件流，取不到拒绝
                source = bundle.extractfile(member)
                if source is None:
                    raise ApiError(400, "invalid_argument", "结果包文件不可读")
                # 建父目录并写出
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read())
                # 记录解出文件
                extracted[rel] = target
    # 逐项校验清单文件齐全、大小与哈希一致
    for rel, item in expected.items():
        # 解出路径
        path = extracted.get(rel)
        if path is None:
            raise ApiError(
                400, "invalid_argument", f"结果包缺失清单文件：{rel}"
            )
        # 实际大小核对
        if path.stat().st_size != int(item.get("size") or 0):
            raise ApiError(
                400, "invalid_argument", f"结果包文件大小不一致：{rel}"
            )
        # 实际哈希核对，流式计算
        hasher = hashlib.sha256()
        with path.open("rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
        if hasher.hexdigest() != str(item.get("sha256") or "").lower():
            raise ApiError(
                400, "invalid_argument", f"结果包文件哈希不一致：{rel}"
            )
    # 返回解出文件映射
    return extracted


# 结构化元素类型别名到本域元素类型的映射，兼容 MinerU content_list 口径
_ELEMENT_TYPE_ALIASES = {
    "text": "text", "paragraph": "text", "para": "text",
    "title": "heading", "heading": "heading",
    "image": "image", "picture": "image", "figure": "image",
    "table": "table",
    "equation": "formula", "formula": "formula",
    "list": "list",
}
# 页眉页脚页码等版面噪声类型，落库时跳过不进检索
_ELEMENT_SKIP_TYPES = {"header", "footer", "page_number", "discarded"}


def _caption_text(
    # 图注原始值，可能是字符串或字符串列表
    value: Any,
) -> str | None:
    """把图注表题归一化为文本。

    入参：value 字符串、列表或空。返回值：拼接文本，空返回 None。
    """
    # 列表逐项转文本拼接
    if isinstance(value, list):
        text = " ".join(str(item).strip() for item in value if str(item).strip())
        return text or None
    # 字符串去空格
    if isinstance(value, str) and value.strip():
        return value.strip()
    # 其他形态无图注
    return None


def _table_shape(
    # 表格原文，HTML 或 Markdown
    content: str,
) -> tuple[int | None, int | None]:
    """估算表格行列数。

    入参：content 表格原文。返回值：(行数, 列数)，估不出为 None。
    """
    # HTML 表格按 tr 与首行 td/th 计数
    rows = len(re.findall(r"<tr\b", content, flags=re.I))
    if rows:
        # 首行单元格数作列数
        first_row = re.search(r"<tr\b.*?</tr>", content, flags=re.I | re.S)
        cols = (
            len(re.findall(r"<t[dh]\b", first_row.group(0), flags=re.I))
            if first_row else None
        )
        return rows, cols or None
    # Markdown 表格按竖线行计数，分隔行不算数据行
    lines = [line for line in content.splitlines() if line.strip().startswith("|")]
    if lines:
        # 数据行去掉分隔行
        data = [line for line in lines if not re.fullmatch(r"[|\s:\-]+", line)]
        # 首行竖线段数作列数
        cols = max(1, lines[0].count("|") - 1)
        return len(data) or None, cols
    # 估不出
    return None, None


def _normalize_elements(
    # 结构化 JSON 解析出的原始元素列表
    raw_items: list[Any],
) -> list[dict]:
    """把结构化原始元素归一化为落库元素字典列表。

    入参：raw_items 原始元素列表，兼容 MinerU content_list 与
    适配层 structured_content 两种字段口径。
    返回值：元素字典列表，含类型、页码、章节、原文、图注、
    文件引用、标题层级、表格行列与版面坐标；版面噪声跳过。
    """
    # 归一化结果
    elements: list[dict] = []
    # 标题栈：层级到标题文本，拼章节路径
    heading_stack: dict[int, str] = {}
    for raw in raw_items:
        # 非字典条目跳过
        if not isinstance(raw, dict):
            continue
        # 原始类型归一化
        raw_type = str(
            raw.get("type") or raw.get("element_type")
            or raw.get("elementType") or "text"
        ).strip().lower()
        # 版面噪声跳过
        if raw_type in _ELEMENT_SKIP_TYPES:
            continue
        # 映射到本域类型，未知类型按正文保内容不丢
        element_type = _ELEMENT_TYPE_ALIASES.get(raw_type, "text")
        # 原文多字段兜底，表格优先 HTML 原表
        content = (
            raw.get("table_body") or raw.get("table_html")
            or raw.get("text") or raw.get("content")
            or raw.get("markdown") or raw.get("html") or ""
        )
        # 原文统一转文本
        content = str(content).strip()
        # 图注表题多字段兜底
        caption = _caption_text(
            raw.get("caption") or raw.get("image_caption")
            or raw.get("table_caption")
        )
        # 图片或表格原件相对路径
        file_ref_raw = (
            raw.get("img_path") or raw.get("image_path")
            or raw.get("file_ref") or raw.get("fileRef")
            or raw.get("path") or raw.get("src")
        )
        # 文件引用归一化，穿越路径丢弃引用保元素
        file_ref = _safe_rel_path(str(file_ref_raw)) if file_ref_raw else None
        # 页码：page_no/page 从 1 起，page_idx/pageIndex 从 0 起
        page_no = raw.get("page_no") or raw.get("page")
        if page_no is None:
            idx = raw.get("page_idx")
            if idx is None:
                idx = raw.get("pageIndex")
            page_no = int(idx) + 1 if isinstance(idx, int) else 0
        # 标题层级
        level = raw.get("text_level") or raw.get("heading_level") or raw.get("level")
        heading_level = int(level) if isinstance(level, int) and level > 0 else None
        # 标题元素更新章节栈
        if element_type == "heading" and content:
            # 层级缺省按一级
            heading_level = heading_level or 1
            # 清掉同级及更深旧标题后压栈
            for key in [k for k in heading_stack if k >= heading_level]:
                del heading_stack[key]
            heading_stack[heading_level] = content
        # 章节路径：原始字段优先，否则标题栈拼接
        section_path = raw.get("section_path") or raw.get("sectionPath")
        if not section_path and heading_stack:
            section_path = "/".join(
                heading_stack[key] for key in sorted(heading_stack)
            )
        # 空正文空图注空引用的元素跳过，图片表格除外保原件
        if not content and not caption and not file_ref:
            continue
        # 表格行列估算
        row_count, column_count = (
            _table_shape(content) if element_type == "table" else (None, None)
        )
        # 版面坐标原样保留
        bbox = raw.get("bbox") or raw.get("box")
        # 组装归一化元素
        elements.append({
            "element_type": element_type,
            "page_no": int(page_no) if isinstance(page_no, int) else 0,
            "section_path": str(section_path)[:1000] if section_path else None,
            "content": content or caption or "",
            "caption": caption,
            "file_ref": file_ref,
            "heading_level": heading_level if element_type == "heading" else None,
            "row_count": row_count,
            "column_count": column_count,
            "bbox": bbox if isinstance(bbox, (dict, list)) else None,
        })
    # 返回归一化元素
    return elements


def _elements_from_markdown(
    # Markdown 全文
    markdown: str,
) -> list[dict]:
    """从 Markdown 兜底拆元素，无结构化 JSON 时使用。

    入参：markdown 全文。返回值：归一化元素字典列表，
    标题、段落、图片、表格、列表、公式逐块拆分。
    """
    # 原始元素列表，复用归一化口径
    raw_items: list[dict] = []
    # 当前段落缓冲行
    buffer: list[str] = []

    def flush() -> None:
        """把段落缓冲拼成一个正文元素，闭包使用 buffer。"""
        # 缓冲非空才成元素
        text = "\n".join(buffer).strip()
        if text:
            raw_items.append({"type": "text", "text": text})
        # 清空缓冲
        buffer.clear()

    # 逐行扫描
    lines = markdown.splitlines()
    # 行下标，表格整块消费时跳行
    index = 0
    while index < len(lines):
        # 当前行
        line = lines[index]
        # 标题行
        heading = re.match(r"^(#{1,6})\s+(.*)$", line.strip())
        # 图片行
        image = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", line.strip())
        if heading:
            # 先落段落再记标题
            flush()
            raw_items.append({
                "type": "heading", "text": heading.group(2).strip(),
                "heading_level": len(heading.group(1)),
            })
        elif image:
            # 图片元素，图注取 alt 文本
            flush()
            raw_items.append({
                "type": "image", "img_path": image.group(2).strip(),
                "caption": image.group(1).strip() or None,
            })
        elif line.strip().startswith("|"):
            # 表格整块消费连续竖线行
            flush()
            table_lines: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                table_lines.append(lines[index])
                index += 1
            raw_items.append({
                "type": "table", "text": "\n".join(table_lines),
            })
            # 表格块已消费，跳过行尾自增
            continue
        elif not line.strip():
            # 空行断段
            flush()
        else:
            # 普通行进段落缓冲
            buffer.append(line)
        # 下一行
        index += 1
    # 收尾段落
    flush()
    # 归一化后返回
    return _normalize_elements(raw_items)


def parse_result_elements(
    # 解包文件映射：相对路径到本地路径
    files: dict[str, Path],
) -> list[dict]:
    """从结果包文件拆解析元素，结构化 JSON 优先、Markdown 兜底。

    入参：files 解包文件映射。
    返回值：归一化元素字典列表。
    异常：既无结构化 JSON 也无 Markdown 抛 400 拒绝入库。
    """
    # 结构化 JSON 候选文件名，按优先级
    candidates = [
        "structured_content.json", "content_list.json",
        "structured.json", "elements.json",
    ]
    for name in candidates:
        # 候选文件路径，包内可能带目录前缀按文件名匹配
        path = files.get(name) or next(
            (p for rel, p in files.items() if PurePosixPath(rel).name == name),
            None,
        )
        if path is None:
            continue
        # 解析 JSON，坏 JSON 拒绝入库不猜
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ApiError(
                400, "invalid_argument", f"结构化结果 JSON 不可解析：{name}"
            ) from exc
        # 原始元素列表多形态兜底
        raw_items: Any = data
        if isinstance(data, dict):
            raw_items = (
                data.get("elements") or data.get("content_list")
                or data.get("content") or data.get("items")
                or data.get("blocks") or []
            )
        # 列表形态才归一化
        if isinstance(raw_items, list) and raw_items:
            return _normalize_elements(raw_items)
    # Markdown 兜底
    md_path = files.get("markdown.md") or next(
        (p for rel, p in files.items() if rel.lower().endswith(".md")), None
    )
    if md_path is not None:
        # 读 Markdown 全文拆元素
        return _elements_from_markdown(
            md_path.read_text(encoding="utf-8", errors="replace")
        )
    # 无可用结果内容拒绝入库
    raise ApiError(
        400, "invalid_argument", "结果包缺 structured_content.json 与 markdown.md"
    )


def _element_content_hash(
    # 归一化元素字典
    element: dict,
    # 原件文件字节哈希，图片等有原件时传
    file_sha256: str | None,
) -> str:
    """计算元素内容哈希，未改元素复用旧摘要的键。

    入参：element 元素字典、file_sha256 原件哈希。
    返回值：SHA-256 十六进制。图片以原件哈希加图注为准，
    表格以原表加表题为准，其余以原文为准。
    """
    # 哈希材料按类型拼装，含类型防跨类型误复用
    material = "\x00".join([
        element["element_type"],
        file_sha256 or "",
        element.get("content") or "",
        element.get("caption") or "",
    ])
    # 返回哈希
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


async def _store_success_result(
    # 数据库会话
    session: AsyncSession,
    # 解析任务对象
    task: IngestionTask,
    # 资料对象
    document: Document,
    # 资料版本对象
    version: DocumentVersion,
    # 回推入参对象
    payload: ParseTaskResultIn,
    # 解包文件映射：相对路径到本地路径
    files: dict[str, Path],
) -> None:
    """落库成功解析结果：元素整批换版、原件存 files、状态 ready。

    入参：session 会话、task/document/version 上下文、
    payload 回推入参、files 解包文件映射。
    出参：无，本函数提交事务。未改图片表格按内容哈希复用旧
    摘要；摘要未齐时资料先 ready 并排 summarize 任务后台补。
    """
    # 当前时间
    now = _now()
    # 拆归一化元素
    elements = parse_result_elements(files)
    # 旧摘要复用映射：内容哈希到 (摘要, 模型, 完成时间, 原件文件 ID)
    reuse: dict[str, tuple[str, str | None, datetime | None, str | None]] = {}
    result = await session.execute(
        select(DocumentElement).where(
            DocumentElement.document_id == document.id,
            DocumentElement.summary_status == "done",
            DocumentElement.summary.is_not(None),
            DocumentElement.content_hash.is_not(None),
            DocumentElement.deleted_at.is_(None),
        )
    )
    for old in result.scalars().all():
        # 同哈希保留先到的一份
        reuse.setdefault(
            old.content_hash or "",
            (old.summary or "", old.summary_model, old.summarized_at, old.file_id),
        )
    # 结果文件逐个落存储并建 files 记录，路径到文件 ID 映射
    file_id_by_ref: dict[str, str] = {}
    # 文件哈希映射，元素哈希与复用判断用
    sha_by_ref: dict[str, str] = {}
    for rel, path in files.items():
        # 存储键按资料与版本分目录，防不同版本互相覆盖
        storage_key = (
            f"documents/{document.id}/{version.version_no}/parse/{rel}"
        )
        # 流式落存储并算哈希，大图片不全量进内存
        saved = storage.save_local_file(storage_key, path)
        # 文件哈希供元素哈希与复用判断
        sha = saved.sha256
        sha_by_ref[rel] = sha
        # 文件记录 ID
        file_id = _new_id("fil")
        session.add(
            FileRecord(
                id=file_id,
                storage_type=saved.storage_type,
                storage_key=saved.storage_key,
                original_name=PurePosixPath(rel).name,
                mime_type=(
                    mimetypes.guess_type(rel)[0] or "application/octet-stream"
                )[:200],
                size_bytes=saved.size_bytes,
                sha256=sha,
                category="element",
                owner_user_id=document.uploader_user_id,
                quarantined=0,
                created_at=now,
                updated_at=now,
                created_platform="desktop",
            )
        )
        # 记录引用映射
        file_id_by_ref[rel] = file_id
    # 同版本旧元素整批逻辑删除，新批整体替换不混排
    await session.execute(
        update(DocumentElement)
        .where(
            DocumentElement.document_version_id == version.id,
            DocumentElement.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now)
    )
    # 摘要计数：总数为图片加表格，已完成含哈希复用
    summary_total = 0
    summary_done = 0
    # 逐元素落库
    for index, element in enumerate(elements):
        # 原件引用归一化后匹配解包文件，兼容只带文件名的引用
        file_ref = element.get("file_ref")
        matched_ref = None
        if file_ref:
            if file_ref in file_id_by_ref:
                matched_ref = file_ref
            else:
                # 按文件名兜底匹配包内路径
                matched_ref = next(
                    (
                        rel for rel in file_id_by_ref
                        if PurePosixPath(rel).name
                        == PurePosixPath(file_ref).name
                    ),
                    None,
                )
        # 元素内容哈希
        content_hash = _element_content_hash(
            element, sha_by_ref.get(matched_ref or "")
        )
        # 是否需摘要
        needs_summary = element["element_type"] in SUMMARY_ELEMENT_TYPES
        # 复用旧摘要，未改元素不重复花模型费用
        reused = reuse.get(content_hash) if needs_summary else None
        if needs_summary:
            summary_total += 1
            if reused:
                summary_done += 1
        # 组装元素行
        session.add(
            DocumentElement(
                id=_new_id("elm"),
                document_id=document.id,
                document_version_id=version.id,
                element_type=element["element_type"],
                page_no=element["page_no"],
                sort_order=index,
                element_key=f"e{index + 1:06d}",
                heading_level=element.get("heading_level"),
                section_path=element.get("section_path"),
                content=element.get("content") or None,
                caption=element.get("caption"),
                summary=reused[0] if reused else None,
                summary_status=(
                    "done" if (not needs_summary or reused) else "pending"
                ),
                summary_model=reused[1] if reused else None,
                summarized_at=reused[2] if reused else None,
                file_id=file_id_by_ref.get(matched_ref or ""),
                file_ref=matched_ref or file_ref,
                row_count=element.get("row_count"),
                column_count=element.get("column_count"),
                content_hash=content_hash,
                bbox=element.get("bbox"),
                created_at=now,
                updated_at=now,
                created_platform="desktop",
            )
        )
    # 摘要状态：无图片表格或已全复用直接 done，否则 pending 后台补
    summary_status = "done" if summary_done >= summary_total else "pending"
    # 未报开始直接回推也算一次尝试
    if not task.attempt_count:
        task.attempt_count = 1
    # 任务成功落库，清单存档供校验审计
    task.status = "succeeded"
    task.tier = payload.tier
    task.mineru_version = payload.mineruVersion
    task.page_count = payload.pageCount
    task.element_count = len(elements)
    task.duration_ms = payload.durationMs
    task.failure_code = None
    task.error_message = None
    task.next_retry_at = None
    task.finished_at = now
    task.result_manifest = [
        item.model_dump() for item in (payload.resultManifest or [])
    ]
    task.updated_at = now
    # 资料与版本转 ready，解析与摘要汇总同步
    for record in (document, version):
        record.status = "ready"
        record.process_error = None
        record.failure_code = None
        record.parse_tier = payload.tier
        record.page_count = payload.pageCount
        record.element_count = len(elements)
        record.summary_status = summary_status
        record.summary_done_count = summary_done
        record.summary_total_count = summary_total
        record.updated_at = now
    # 解析完成时间：资料 parsed_at 与版本 processed_at
    document.parsed_at = now
    version.processed_at = now
    # 摘要未齐排 summarize 任务，worker 后台异步补不阻塞 ready
    if summary_status == "pending":
        await ensure_summary_task_async(session, document, version, now)
    # 记成功审计
    await _audit(
        session, "knowledge.parse_succeeded", document.id,
        {
            "taskId": task.id, "version": version.version_no,
            "tier": payload.tier, "mineruVersion": payload.mineruVersion,
            "pageCount": payload.pageCount, "elementCount": len(elements),
            "durationMs": payload.durationMs,
            "summaryDoneCount": summary_done,
            "summaryTotalCount": summary_total,
        },
    )
    # 提交整批换版与状态流转
    await session.commit()
    # 清派发标记
    await _clear_queued_marker(task.id)


async def report_result(
    # 数据库会话
    session: AsyncSession,
    # 解析任务标识
    task_id: str,
    # 回推入参对象
    payload: ParseTaskResultIn,
) -> dict:
    """接收解析结果回推，成功自取结果包入库、失败按规则重试。

    入参：session 会话、task_id 任务标识、payload 回推入参。
    返回值：契约 ParseTaskAck 字典，重复回推 alreadyProcessed、
    迟到或已删除 discarded。
    异常：协议版本不对或入参不全 400；任务不存在 404；
    资料标识、版本或哈希对不上 409 并记审计；结果包下载
    暂时失败 503 供适配层重试回推。
    """
    # 协议版本核对
    if payload.protocolVersion != PROTOCOL_VERSION:
        raise ApiError(400, "invalid_argument", "任务协议版本不支持")
    # 加载任务上下文
    context = await _load_task_context(session, task_id)
    if context is None:
        raise ApiError(404, "TASK_NOT_FOUND", "解析任务不存在")
    # 解包上下文
    task, document, version, file_record = context
    # 重复回推幂等：第一次成功已入库，后续直接回执不重复处理
    if task.status == "succeeded":
        return {
            "taskId": task_id, "accepted": True,
            "alreadyProcessed": True, "reason": "第一次结果已入库",
        }
    # 迟到旧版本、已删除、已取消直接丢弃回执
    discarded_reason = _is_discarded(task, document)
    if discarded_reason is not None:
        # 记丢弃审计
        await _audit(
            session, "knowledge.parse_discarded", document.id,
            {"taskId": task.id, "reason": discarded_reason},
        )
        await session.commit()
        return {
            "taskId": task_id, "accepted": True,
            "discarded": True, "reason": discarded_reason,
        }
    # 防串包逐项核对：资料、版本、内容哈希
    expected_hash = version.content_hash or file_record.sha256 or ""
    if (
        payload.documentId != document.id
        or payload.documentVersion != version.version_no
        or payload.contentHash.lower() != expected_hash.lower()
    ):
        # 对不上记审计后拒绝入库
        await _audit(
            session, "knowledge.parse_mismatch", document.id,
            {
                "taskId": task.id,
                "payloadDocumentId": payload.documentId,
                "payloadVersion": payload.documentVersion,
            },
        )
        await session.commit()
        raise ApiError(
            409, "TASK_MISMATCH", "回推资料、版本或内容哈希与任务不一致"
        )
    # 失败回推：校验失败代码十项后按重试规则处理
    if payload.status == "failed":
        if payload.failureCode not in FAILURE_RETRYABLE:
            raise ApiError(400, "invalid_argument", "失败代码不合法")
        if not (payload.failureReason or "").strip():
            raise ApiError(400, "invalid_argument", "失败原因必填")
        # 应用失败流转
        return await _apply_failure(
            session, task, document, version,
            payload.failureCode, payload.failureReason.strip(),
            payload.durationMs, payload.tier, payload.mineruVersion,
        )
    # 成功回推必须带结果包地址与清单
    if not payload.resultPackageUrl or not payload.resultManifest:
        raise ApiError(
            400, "invalid_argument", "成功回推必须带结果包地址与清单"
        )
    # 结果包地址校验：只许 http/https 且主机与解析服务配置一致，
    # 防回推地址被换成内网其他服务（SSRF）
    package_url = urlparse(payload.resultPackageUrl)
    service_host = urlparse(settings.parse_service_url or "").hostname
    if package_url.scheme not in ("http", "https") or (
        service_host and package_url.hostname != service_host
    ):
        raise ApiError(400, "invalid_argument", "结果包地址不合法")
    # 临时目录下载并解包，处理完自动清理
    with tempfile.TemporaryDirectory(prefix="savawork-parse-") as tmp:
        # 临时目录路径
        tmp_dir = Path(tmp)
        # 结果包落盘路径
        archive = tmp_dir / "result-package.bin"
        # 自取下载，Range 断点续传；暂时失败抛 503
        await _download_package(payload.resultPackageUrl, archive)
        try:
            # 校验清单大小哈希并安全解包
            files = _extract_package(
                archive,
                [item.model_dump() for item in payload.resultManifest],
                tmp_dir / "extracted",
            )
            # 元素整批换版落库并转 ready
            await _store_success_result(
                session, task, document, version, payload, files
            )
        except ApiError as exc:
            # 清单或内容校验不过属结果不可用，按未知内部错误重试
            if exc.status_code == 400:
                # 回滚未提交的半成品落库
                await session.rollback()
                # 重新加载上下文后应用失败流转
                context = await _load_task_context(session, task_id)
                if context is None:
                    raise
                task, document, version, _fr = context
                return await _apply_failure(
                    session, task, document, version,
                    "UNKNOWN_INTERNAL",
                    f"结果包校验未通过：{exc.message}",
                    payload.durationMs, payload.tier, payload.mineruVersion,
                )
            raise
    # 成功回执
    return {"taskId": task_id, "accepted": True}


async def pick_company_designated_model(
    # 数据库会话
    session: AsyncSession,
) -> ModelConfig | None:
    """取公司指定模型，摘要生成专用。

    入参：session 会话。
    返回值：启用的企业对话模型中被标记可处理公司内部资料的
    一个，默认模型优先、其余按创建时间最早；无则 None，
    摘要保持 pending 不冒充、不拿普通模型凑数。
    说明：向量模型即使标记公司指定也绝不选，摘要走
    chat/completions，向量服务无此接口会 404。
    """
    # 查启用且未删除的公司指定企业模型（类型在 params 里，
    # 查回后按对话类型过滤）
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.company_designated == 1,
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(ModelConfig.is_default.desc(), ModelConfig.created_at.asc())
    )
    # 只留对话模型：排除向量模型，历史缺省类型按 chat
    for candidate in result.scalars().all():
        # 候选模型类型，params.modelType 判定
        if model_type_from_params(candidate.params) == "chat":
            return candidate
    # 无公司指定对话模型，摘要保持 pending
    return None


async def generate_element_summary(
    # 公司指定模型行
    model: ModelConfig,
    # 待摘要元素对象
    element: DocumentElement,
    # 图片原件字节，表格元素传 None
    image_bytes: bytes | None,
    # 图片 MIME 类型，表格传 None
    image_mime: str | None,
) -> str:
    """调用公司指定模型生成单个图片或表格元素摘要。

    入参：model 模型行、element 元素、image_bytes/image_mime
    图片原件（表格为空）。
    返回值：摘要文本。异常：模型调用失败或返回为空抛
    RuntimeError，调用方标元素摘要 failed 并记原因。
    说明：图片走多模态消息（画的是什么、图上文字、引脚线与
    箭头指向、圆圈序号与正文对应），表格走文本摘要
    （表名、行列规模、关键字段）；不编造原文没有的信息。
    """
    # 地址复检与对话地址拼接，与聊天生成共用口径
    base_url = await validate_saved_model_base_url(model)
    # 对话接口完整地址
    url = model_chat_completions_url(base_url)
    # 请求头，Key 解密后仅服务端内部使用不落日志
    headers = {"Content-Type": "application/json"}
    if model.api_key_encrypted:
        headers["Authorization"] = (
            f"Bearer {decrypt_secret(model.api_key_encrypted)}"
        )
    # 章节与图注上下文，帮模型对齐正文解释
    context_text = (
        f"所属章节：{element.section_path or '无'}\n"
        f"页码：{element.page_no or '无'}\n"
        f"图注/表题：{element.caption or '无'}"
    )
    if element.element_type == "image":
        # 图片提示词：内容、图上文字、指向关系、序号对应
        prompt = (
            "请为企业资料中的这张图片写检索摘要，只写图上能确认的"
            "信息，不要编造。包含：画的是什么、图上全部关键文字、"
            "引脚线/箭头/标注线指向什么、圆圈序号分别对应什么部件"
            "（结合图注与章节判断，对应不上就写序号与相邻文字）。"
            f"\n{context_text}"
        )
        # 多模态消息内容：文本加图片 data URI
        content: Any = [{"type": "text", "text": prompt}]
        if image_bytes:
            # 图片 base64 编码进 data URI
            encoded = base64.b64encode(image_bytes).decode("ascii")
            content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:{image_mime or 'image/png'};base64,{encoded}"
                },
            })
    else:
        # 表格提示词：表名、规模、关键字段与关键数值
        prompt = (
            "请为企业资料中的这张表格写一句话到三句话的检索摘要，"
            "包含表名或主题、行列规模、关键字段与关键数值范围，"
            "只写表内能确认的信息，不要编造。\n"
            f"{context_text}\n"
            f"行数：{element.row_count or '未知'}，"
            f"列数：{element.column_count or '未知'}\n"
            f"表格原文：\n{(element.content or '')[:12000]}"
        )
        # 纯文本消息内容
        content = prompt
    # 请求体：模型名、单条用户消息、摘要长度上限
    body = {
        "model": model.model_name,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 800,
        "temperature": 0.2,
    }
    # 调用模型，超时按配置
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(settings.parse_summary_model_timeout_seconds)
    ) as client:
        response = await client.post(url, headers=headers, json=body)
    # 非 200 视为生成失败，不透传供应商原始响应细节
    if response.status_code != 200:
        raise RuntimeError(f"摘要模型调用失败（HTTP {response.status_code}）")
    # 解析 OpenAI 兼容响应
    data = response.json()
    # 取首个候选消息文本，兼容字符串与分段两种形态
    message = (data.get("choices") or [{}])[0].get("message") or {}
    # 消息内容原始值
    raw_content = message.get("content")
    if isinstance(raw_content, list):
        # 分段形态拼文本段
        text = "".join(
            str(part.get("text") or "")
            for part in raw_content if isinstance(part, dict)
        )
    else:
        text = str(raw_content or "")
    # 空摘要视为失败，不写空摘要冒充完成
    if not text.strip():
        raise RuntimeError("摘要模型返回为空")
    # 返回去空格摘要
    return text.strip()


async def refresh_summary_counts(
    # 数据库会话
    session: AsyncSession,
    # 资料对象
    document: Document,
    # 资料版本对象
    version: DocumentVersion,
) -> None:
    """按当前版本元素重算摘要计数与状态，同步资料与版本。

    入参：session 会话、document 资料、version 版本。
    出参：无，只改对象待调用方提交。口径：总数为图片加表格，
    已完成为摘要 done 数；全 done 为 done，有失败且无待生成
    为 failed，生成中为 generating，其余 pending。
    """
    # 统计当前版本图片表格元素各状态数
    result = await session.execute(
        select(DocumentElement.summary_status, func.count())
        .where(
            DocumentElement.document_version_id == version.id,
            DocumentElement.element_type.in_(tuple(SUMMARY_ELEMENT_TYPES)),
            DocumentElement.deleted_at.is_(None),
        )
        .group_by(DocumentElement.summary_status)
    )
    # 状态到计数映射
    counts = {row[0]: row[1] for row in result.all()}
    # 总数与已完成数
    total = sum(counts.values())
    done = counts.get("done", 0)
    # 状态判定
    if total == 0 or done >= total:
        status = "done"
    elif counts.get("generating"):
        status = "generating"
    elif counts.get("failed") and not counts.get("pending"):
        status = "failed"
    else:
        status = "pending"
    # 同步资料与版本汇总字段
    for record in (document, version):
        record.summary_status = status
        record.summary_done_count = done
        record.summary_total_count = total
        record.updated_at = _now()
    # 摘要收尾时关闭未结束的 summarize 任务
    if status in ("done", "failed"):
        await session.execute(
            update(IngestionTask)
            .where(
                IngestionTask.document_version_id == version.id,
                IngestionTask.task_type == "summarize",
                IngestionTask.status.in_(("queued", "running")),
                IngestionTask.deleted_at.is_(None),
            )
            .values(
                status="succeeded" if status == "done" else "failed",
                finished_at=_now(), updated_at=_now(),
            )
        )


async def process_summary_batch(
    # 数据库会话
    session: AsyncSession,
) -> dict:
    """处理一批待生成图片表格摘要，摘要 worker 每轮调用。

    入参：session 会话。
    返回值：本轮统计字典（done/failed/skippedNoModel）。
    说明：无公司指定模型时保持 pending 不冒充；元素先标
    generating 占位防多 worker 重复生成，逐个生成逐个落库，
    资料徽标进度实时推进。
    """
    # 待生成元素数，无则直接返回
    result = await session.execute(
        select(func.count()).select_from(DocumentElement).where(
            DocumentElement.summary_status == "pending",
            DocumentElement.element_type.in_(tuple(SUMMARY_ELEMENT_TYPES)),
            DocumentElement.deleted_at.is_(None),
        )
    )
    # 待生成总数
    pending_total = result.scalar() or 0
    if pending_total == 0:
        return {"done": 0, "failed": 0, "skippedNoModel": 0}
    # 取公司指定模型，无则保持 pending 等管理员标记
    model = await pick_company_designated_model(session)
    if model is None:
        logger.info(
            "无公司指定模型，%s 个元素摘要保持 pending", pending_total
        )
        return {"done": 0, "failed": 0, "skippedNoModel": pending_total}
    # 摘要模型标识，记元素 summary_model 供换模型重跑定位
    summary_model_label = f"{model.id}:{model.model_name}"[:200]
    # 本轮待处理元素，只取当前版本且资料 ready 的
    result = await session.execute(
        select(DocumentElement)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            DocumentElement.summary_status == "pending",
            DocumentElement.element_type.in_(tuple(SUMMARY_ELEMENT_TYPES)),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id
            == DocumentElement.document_version_id,
            Document.status == "ready",
            Document.deleted_at.is_(None),
        )
        .order_by(
            DocumentElement.document_id, DocumentElement.sort_order
        )
        .limit(max(1, settings.parse_summary_batch_size))
    )
    # 元素列表
    elements = list(result.scalars().all())
    # 本轮统计
    done_count = 0
    failed_count = 0
    # 逐元素生成
    for element in elements:
        # 加载资料与版本，刷新计数用
        context_doc = await session.get(Document, element.document_id)
        context_ver = await session.get(
            DocumentVersion, element.document_version_id
        )
        if context_doc is None or context_ver is None:
            continue
        # 批次内复查删除状态：资料已删跳过，不继续烧 GPU
        if context_doc.deleted_at is not None or element.deleted_at is not None:
            continue
        # 占位 generating 并提交，防重复生成
        element.summary_status = "generating"
        element.updated_at = _now()
        await refresh_summary_counts(session, context_doc, context_ver)
        await session.commit()
        # 图片原件字节与 MIME，表格为空
        image_bytes: bytes | None = None
        image_mime: str | None = None
        try:
            if element.element_type == "image" and element.file_id:
                # 查原件文件记录并读字节
                file_record = await session.get(FileRecord, element.file_id)
                if file_record is not None:
                    # 本地路径读原件
                    path = storage.local_path(file_record.storage_key)
                    if path.is_file():
                        image_bytes = path.read_bytes()
                        image_mime = file_record.mime_type
            # 调用公司指定模型生成摘要
            summary = await generate_element_summary(
                model, element, image_bytes, image_mime
            )
            # 生成后复查删除：已删迟到结果丢弃不回写
            await session.refresh(context_doc)
            if context_doc.deleted_at is not None:
                element.summary_status = "pending"
                await session.commit()
                continue
            # 成功落库：摘要、模型、完成时间
            element.summary = summary
            element.summary_status = "done"
            element.summary_model = summary_model_label
            element.summary_error = None
            element.summarized_at = _now()
            element.updated_at = _now()
            done_count += 1
        except Exception as exc:  # noqa: BLE001 单元素失败不拖垮整批
            # 失败落库记原因，不存供应商原始响应
            element.summary_status = "failed"
            element.summary_error = str(exc)[:500]
            element.updated_at = _now()
            failed_count += 1
            logger.warning(
                "元素摘要生成失败 elementId=%s：%s", element.id, exc
            )
        # 刷新资料摘要计数与状态后提交
        await refresh_summary_counts(session, context_doc, context_ver)
        await session.commit()
    # 返回本轮统计
    return {"done": done_count, "failed": failed_count, "skippedNoModel": 0}


async def fetch_parse_service_health() -> dict:
    """向解析服务查健康状态，主服务健康检查与排查用。

    入参：无。返回值：契约 ParseServiceHealth 字典；
    未配置地址或连不上时 ok 为 False 并写明原因，不抛错，
    主服务聊天与资料管理不受影响。
    """
    # 解析服务基址
    base = (settings.parse_service_url or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "reason": "未配置 PARSE_SERVICE_URL"}
    try:
        # 带共享密钥短超时查询
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0)) as client:
            response = await client.get(
                f"{base}/health",
                headers={"X-Parse-Service-Key": settings.parse_service_key},
            )
        # 非 200 视为不健康
        if response.status_code != 200:
            return {
                "ok": False,
                "reason": f"解析服务健康检查 HTTP {response.status_code}",
            }
        # 返回适配层健康字典
        data = response.json()
        return data if isinstance(data, dict) else {"ok": False}
    except Exception as exc:  # noqa: BLE001 健康检查不抛错
        # 连不上如实报告
        return {"ok": False, "reason": f"解析服务不可达：{exc}"}


async def fetch_parse_service_task(
    # 解析任务标识
    task_id: str,
) -> dict | None:
    """巡检向解析服务查询任务状态与结果。

    入参：task_id 任务标识。
    返回值：契约 ParseServiceTask 字典；查不到（404）或
    连不上返回 None，巡检按重试规则处理。
    """
    # 解析服务基址
    base = (settings.parse_service_url or "").strip().rstrip("/")
    if not base:
        return None
    try:
        # 带共享密钥查询，地址过期时适配层返回新结果包地址
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            response = await client.get(
                f"{base}/tasks/{task_id}",
                headers={"X-Parse-Service-Key": settings.parse_service_key},
            )
        # 查不到或异常返回 None
        if response.status_code != 200:
            return None
        # 返回任务状态字典
        data = response.json()
        return data if isinstance(data, dict) else None
    except Exception:
        # 连不上按查不到处理，巡检走超时重试
        logger.warning("巡检查询解析服务失败 taskId=%s", task_id)
        return None


async def patrol_once(
    # 数据库会话
    session: AsyncSession,
) -> dict:
    """执行一轮巡检：补派排队、到点重试、回收超时任务。

    入参：session 会话。
    返回值：本轮统计字典（dispatched/retried/timedOut/recovered）。
    说明：超时任务先向解析服务查询结果，查到成功按回推同一
    路径入库、查到失败按失败流转、查不到或仍解析按超时
    可重试失败处理，不让资料卡死在解析中。
    """
    # 当前时间
    now = _now()
    # 本轮统计
    stats = {"dispatched": 0, "retried": 0, "timedOut": 0, "recovered": 0}
    # 摘要生成中元素超时回收：进程崩溃留下的 generating 回 pending
    stale_before = now - timedelta(
        seconds=max(300, int(settings.parse_summary_model_timeout_seconds) * 3)
    )
    await session.execute(
        update(DocumentElement)
        .where(
            DocumentElement.summary_status == "generating",
            DocumentElement.updated_at < stale_before,
            DocumentElement.deleted_at.is_(None),
        )
        .values(summary_status="pending", updated_at=now)
    )
    await session.commit()
    # 排队任务补派：未到重试时间的跳过，其余靠派发标记防重复
    result = await session.execute(
        select(IngestionTask)
        .where(
            IngestionTask.task_type == "parse",
            IngestionTask.status == "queued",
            IngestionTask.deleted_at.is_(None),
            (
                IngestionTask.next_retry_at.is_(None)
                | (IngestionTask.next_retry_at <= now)
            ),
        )
        .order_by(IngestionTask.created_at.asc())
        .limit(200)
        # 大字段延迟加载，巡检只用标识与重试时间，不带清单进排序
        .options(
            defer(IngestionTask.result_manifest),
            defer(IngestionTask.error_message),
        )
    )
    # 队列现有成员，标记残留但不在队列的任务强制补派防卡死
    queued_ids = await _queued_task_ids()
    # 逐个补派
    for task in result.scalars().all():
        try:
            # 不在队列强制推送，在队列或读不到队列靠标记防重复
            pushed = await enqueue_task_id(
                task.id,
                force=queued_ids is not None and task.id not in queued_ids,
            )
        except Exception:
            # Redis 不可用本轮放弃，下轮再试
            logger.exception("巡检补派失败 taskId=%s", task.id)
            break
        if pushed:
            stats["dispatched"] += 1
            # 到点重试派发后清重试时间
            if task.next_retry_at is not None:
                task.next_retry_at = None
                task.updated_at = now
                stats["retried"] += 1
    # 提交重试时间清理
    await session.commit()
    # 执行中任务超时回收
    result = await session.execute(
        select(IngestionTask)
        .where(
            IngestionTask.task_type == "parse",
            IngestionTask.status == "running",
            IngestionTask.deleted_at.is_(None),
        )
        .order_by(IngestionTask.started_at.asc())
        .limit(100)
        # 大字段延迟加载，巡检只用状态时间，不带清单进排序
        .options(
            defer(IngestionTask.result_manifest),
            defer(IngestionTask.error_message),
        )
    )
    # 逐个判超时
    for task in result.scalars().all():
        # 加载上下文取文件大小算动态超时
        context = await _load_task_context(session, task.id)
        if context is None:
            continue
        _task, document, version, file_record = context
        # 开始时间缺失按更新时间兜底
        started = task.started_at or task.updated_at
        # 动态超时秒数
        timeout = compute_timeout_seconds(
            task.page_count, file_record.size_bytes
        )
        # 未超时跳过
        if started + timedelta(seconds=timeout) > now:
            continue
        stats["timedOut"] += 1
        # 先向解析服务查询结果，回调丢失时靠巡检找回
        remote = await fetch_parse_service_task(task.id)
        if remote and remote.get("status") == "succeeded" and (
            remote.get("resultPackageUrl")
        ):
            # 查到成功结果，按回推同一路径下载入库
            payload = ParseTaskResultIn(
                protocolVersion=PROTOCOL_VERSION,
                documentId=document.id,
                documentVersion=version.version_no,
                contentHash=version.content_hash or file_record.sha256 or "",
                status="succeeded",
                tier=remote.get("tier") or task.tier or "basic",
                mineruVersion=remote.get("mineruVersion"),
                pageCount=remote.get("pageCount"),
                elementCount=remote.get("elementCount"),
                durationMs=int(remote.get("durationMs") or 0),
                resultPackageUrl=remote.get("resultPackageUrl"),
                resultPackageExpiresAt=remote.get("resultPackageExpiresAt"),
                resultManifest=remote.get("resultManifest"),
            )
            try:
                # 同回推路径入库，幂等口径一致
                await report_result(session, task.id, payload)
                stats["recovered"] += 1
                continue
            except ApiError:
                # 结果包暂时取不到，下轮巡检再查，不误标失败
                logger.warning("巡检找回结果入库失败待下轮 taskId=%s", task.id)
                continue
        if remote and remote.get("status") == "failed":
            # 查到失败按失败代码流转
            code = remote.get("failureCode")
            await _apply_failure(
                session, task, document, version,
                code if code in FAILURE_RETRYABLE else "UNKNOWN_INTERNAL",
                str(remote.get("failureReason") or "解析失败"),
                remote.get("durationMs"), remote.get("tier"), None,
            )
            continue
        # 查不到或仍在解析且已超时，按超时可重试失败处理
        await _apply_failure(
            session, task, document, version,
            "PARSE_TIMEOUT",
            f"解析超时（超过 {timeout} 秒未回推），已按规则重试",
            None, task.tier, task.mineru_version,
        )
    # 返回本轮统计
    return stats


async def startup_recovery(
    # 数据库会话
    session: AsyncSession,
) -> dict:
    """启动恢复：存量排队派发、待解析补任务、ready 摘要补齐排队。

    入参：session 会话。
    返回值：统计字典。口径：已有 queued 任务复用派发不重复建；
    pending_parse 无任务的补建；ready 摘要 pending 的有元素
    补摘要、无元素先重解析再补；generating 残留回 pending。
    """
    # 当前时间
    now = _now()
    # 统计
    stats = {"dispatched": 0, "created": 0, "summaryQueued": 0, "reparse": 0}
    # 摘要生成中残留回待生成，进程重启不卡死
    await session.execute(
        update(DocumentElement)
        .where(
            DocumentElement.summary_status == "generating",
            DocumentElement.deleted_at.is_(None),
        )
        .values(summary_status="pending", updated_at=now)
    )
    # 待解析资料逐份确保有排队任务
    result = await session.execute(
        select(Document).where(
            Document.status == "pending_parse",
            Document.deleted_at.is_(None),
        )
    )
    for document in result.scalars().all():
        # 当前版本
        version = (
            await session.get(DocumentVersion, document.current_version_id)
            if document.current_version_id else None
        )
        if version is None:
            continue
        # 隔离文件不进解析队列
        file_record = await session.get(FileRecord, version.file_id)
        if file_record is not None and file_record.quarantined:
            continue
        # 已有任务复用、无则补建
        _task, created = await ensure_parse_task_async(
            session, document, version, "desktop", now
        )
        if created:
            stats["created"] += 1
    # ready 且摘要未完成资料补齐排队
    result = await session.execute(
        select(Document).where(
            Document.status == "ready",
            Document.summary_status.in_(("pending", "generating")),
            Document.deleted_at.is_(None),
        )
    )
    for document in result.scalars().all():
        # 当前版本
        version = (
            await session.get(DocumentVersion, document.current_version_id)
            if document.current_version_id else None
        )
        if version is None:
            continue
        # 当前版本元素数
        count_result = await session.execute(
            select(func.count()).select_from(DocumentElement).where(
                DocumentElement.document_version_id == version.id,
                DocumentElement.deleted_at.is_(None),
            )
        )
        # 元素总数
        element_total = count_result.scalar() or 0
        if element_total == 0:
            # 无元素先重解析，状态回待解析并排任务
            document.status = "pending_parse"
            document.summary_status = "pending"
            document.summary_done_count = 0
            document.summary_total_count = 0
            document.updated_at = now
            version.status = "pending_parse"
            version.summary_status = "pending"
            version.updated_at = now
            await ensure_parse_task_async(
                session, document, version, "desktop", now
            )
            stats["reparse"] += 1
        else:
            # 有元素只补摘要：失败元素回待生成后排摘要任务
            await session.execute(
                update(DocumentElement)
                .where(
                    DocumentElement.document_version_id == version.id,
                    DocumentElement.summary_status == "failed",
                    DocumentElement.deleted_at.is_(None),
                )
                .values(summary_status="pending", updated_at=now)
            )
            await ensure_summary_task_async(session, document, version, now)
            # 刷新计数与状态
            await refresh_summary_counts(session, document, version)
            stats["summaryQueued"] += 1
    # 提交补建与状态修正
    await session.commit()
    # 存量 queued 任务派发 Redis，已有标记不重复推
    result = await session.execute(
        select(IngestionTask.id).where(
            IngestionTask.task_type == "parse",
            IngestionTask.status == "queued",
            IngestionTask.deleted_at.is_(None),
            (
                IngestionTask.next_retry_at.is_(None)
                | (IngestionTask.next_retry_at <= now)
            ),
        )
    )
    # 队列现有成员，不在队列的存量任务强制派发
    queued_ids = await _queued_task_ids()
    for task_id in result.scalars().all():
        try:
            # 不在队列强制推送，已在队列不重复派
            pushed = await enqueue_task_id(
                task_id,
                force=queued_ids is not None and task_id not in queued_ids,
            )
        except Exception:
            # Redis 不可用留巡检补派
            logger.exception("启动派发失败 taskId=%s", task_id)
            pushed = False
        if pushed:
            stats["dispatched"] += 1
    # 返回统计
    return stats


async def run_patrol_loop() -> None:
    """巡检后台循环：启动恢复后按配置间隔周期巡检。

    入参：无。出参：无，进程存活期间常驻；单轮异常记日志
    不退出循环。间隔取 PARSE_PATROL_INTERVAL_SECONDS。
    """
    # 会话工厂延迟导入，避免模块加载期循环依赖
    from app.core.database import async_session_factory

    # 启动先做存量恢复派发
    try:
        async with async_session_factory() as session:
            # 存量 queued 派发与 ready 摘要补齐
            stats = await startup_recovery(session)
            logger.info("解析启动恢复完成：%s", stats)
    except Exception:
        # 恢复失败不阻断主服务，巡检轮次继续补
        logger.exception("解析启动恢复失败，巡检将继续补派")
    # 周期巡检
    while True:
        # 先睡一个间隔再巡检，启动恢复刚跑过
        await asyncio.sleep(max(5, settings.parse_patrol_interval_seconds))
        try:
            async with async_session_factory() as session:
                # 执行一轮巡检
                await patrol_once(session)
        except asyncio.CancelledError:
            # 进程关闭时退出循环
            raise
        except Exception:
            # 单轮异常记日志，下一轮继续
            logger.exception("解析巡检轮次失败")


async def run_summary_loop() -> None:
    """摘要后台循环：按配置间隔处理待生成图片表格摘要。

    入参：无。出参：无，进程存活期间常驻；无公司指定模型时
    元素保持 pending，管理员标记后自动开始补。
    """
    # 会话工厂延迟导入
    from app.core.database import async_session_factory

    # 周期处理摘要批次
    while True:
        try:
            async with async_session_factory() as session:
                # 处理一批摘要
                await process_summary_batch(session)
        except asyncio.CancelledError:
            # 进程关闭时退出
            raise
        except Exception:
            # 单轮异常记日志
            logger.exception("摘要 worker 轮次失败")
        # 睡一个轮询间隔
        await asyncio.sleep(max(1, settings.parse_summary_interval_seconds))

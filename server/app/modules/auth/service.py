"""账号域业务层（auth）。

承载契约 docs/api/paths/auth.yaml 全部业务规则：初始化管理员、验证码、
自注册、登录、刷新轮换、退出、重置密码、个人信息、改密码、头像、
设备、注销停用。权限校验落点在本层，接口层只做参数与响应转换。
规则要点：access 30 分钟、refresh 30 天轮换顺延且落库校验，
退出/改密码/停用立即失效；自注册默认开放管理员可关闭；
验证码 6 位/10 分钟/60 秒重发；来源端记入注册来源与登录设备；
全部逻辑删除；出错抛 ApiError 走统一 Error。
"""

# asyncio：邮件发送丢线程池，不阻塞接口
import asyncio
# hashlib：验证码与刷新令牌的哈希存储
import hashlib
# smtplib：标准库 SMTP 发送验证码邮件
import smtplib
# email.message：构造中文邮件
from email.message import EmailMessage
# formatdate/make_msgid：邮件 Date 与 Message-ID 头，缺失会被判垃圾邮件
from email.utils import formatdate, make_msgid
# logging：业务日志，验证码发送占位与初始化令牌打印走日志
import logging
# re：头像文件名格式校验，防路径穿越
import re
# secrets：安全随机数，验证码与初始化令牌生成
import secrets
# uuid：不透明字符串 ID 生成
import uuid
# datetime：UTC 时间计算，库表存 naive UTC
from datetime import datetime, timedelta, timezone
# pathlib：头像本地文件落盘路径
from pathlib import Path

# jwt 异常类型：令牌过期与无效区分
import jwt
# SQLAlchemy 查询构造与聚合
from sqlalchemy import func, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置：令牌时长、文件存储、初始化令牌
from app.core.config import get_settings
# 统一业务异常
from app.core.errors import ApiError
# Redis 客户端：登录失败锁定计数
from app.core.redis_client import redis_client
# 密码哈希与双令牌签发校验
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
# 本域数据层模型
from app.modules.auth.models import (
    AuditLog,
    EnterpriseSettings,
    FileRecord,
    RefreshToken,
    User,
    UserDevice,
    VerificationCode,
)
# 本域出入参模型
from app.modules.auth.schemas import AuthSessionOut, DeviceOut, UserOut

# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()

# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# 验证码有效期秒数，契约 10 分钟
CODE_EXPIRES_SECONDS = 600
# 验证码重发间隔秒数，契约 60 秒
CODE_RESEND_SECONDS = 60
# 验证码最大校验尝试次数，超限作废防爆破
CODE_MAX_ATTEMPTS = 5
# 登录连续失败锁定阈值，达到后暂时锁定
LOGIN_MAX_FAILURES = 5
# 登录锁定秒数
LOGIN_LOCK_SECONDS = 900
# 头像大小上限字节，契约 5MB
AVATAR_MAX_BYTES = 5 * 1024 * 1024
# 头像允许的图片 MIME 类型集合
AVATAR_ALLOWED_MIME = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}
# 进程内生成的初始化令牌缓存，未配置 SETUP_TOKEN 时首次需要时生成并打印日志
_generated_setup_token: str = ""


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 usr、dev、tok，区分实体类型便于排查
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀。
    返回值：前缀加下划线加 32 位十六进制，总长不超过库表 varchar(36)。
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


def _hash_token(
    # 令牌或验证码原文
    raw: str,
) -> str:
    """计算令牌/验证码的存储哈希。

    入参：raw 原文。
    返回值：SHA-256 十六进制哈希，库里只存哈希不存原文。
    """
    # 以签名密钥作盐混合后哈希，防彩虹表反推短验证码
    return hashlib.sha256(f"{settings.jwt_secret_key}:{raw}".encode()).hexdigest()


def _iso_utc(
    # 库表 naive UTC 时间，可为空
    value: datetime | None,
) -> str:
    """把库表 UTC 时间转 ISO 8601 带时区字符串。

    入参：value naive UTC 时间。
    返回值：带 +00:00 的 ISO 字符串，空值返回当前时间字符串兜底。
    """
    # 空值兜底当前时间，避免出参缺字段
    moment = value or _now()
    # 补 UTC 时区标记后输出 ISO 格式
    return moment.replace(tzinfo=timezone.utc).isoformat()


async def _audit(
    # 数据库会话
    session: AsyncSession,
    # 操作人用户 ID，未登录操作为空
    actor_user_id: str | None,
    # 操作类型，如 auth.login
    action: str,
    # 来源端标记
    platform: str,
    # 目标类型，如 user/device，可为空
    target_type: str | None = None,
    # 目标 ID，可为空
    target_id: str | None = None,
    # 操作 IP，可为空
    ip_address: str | None = None,
    # 操作详情字典，不记密钥明文，可为空
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方事务统一提交。

    入参：session 会话、actor_user_id 操作人、action 操作类型、platform 来源端，
    以及可选 target_type/target_id/ip_address/detail。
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
            target_id=target_id,
            platform=platform,
            ip_address=ip_address,
            detail=detail,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )


async def _get_user_by_email(
    # 数据库会话
    session: AsyncSession,
    # 归一化后的邮箱
    email: str,
    # 是否包含已逻辑删除用户，注册查重需要包含
    include_deleted: bool = False,
) -> User | None:
    """按邮箱查用户。

    入参：session 会话、email 邮箱、include_deleted 是否含已删除。
    返回值：User 对象或 None。
    """
    # 按邮箱构造查询
    stmt = select(User).where(User.email == email)
    # 默认排除逻辑删除，注销后不可见
    if not include_deleted:
        stmt = stmt.where(User.deleted_at.is_(None))
    # 执行查询取首条
    result = await session.execute(stmt)
    # 返回用户或 None
    return result.scalars().first()


async def _get_user_by_id(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
) -> User | None:
    """按 ID 查未删除用户。

    入参：session 会话、user_id 用户 ID。
    返回值：User 对象或 None。
    """
    # 按主键且未逻辑删除查询
    result = await session.execute(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )
    # 返回用户或 None
    return result.scalars().first()


async def _avatar_url(
    # 数据库会话
    session: AsyncSession,
    # 用户对象，读其 avatar_file_id
    user: User,
) -> str | None:
    """取用户头像地址。

    入参：session 会话、user 用户。
    返回值：头像访问路径字符串，未设置或文件已删除返回 None。
    说明：返回 /api/v1/avatars/<文件名>，前端拼服务端根地址后
    img 标签直接加载；存储键 avatars/<文件名> 不直接暴露为 URL。
    """
    # 未设置头像直接返回空
    if not user.avatar_file_id:
        return None
    # 查头像文件记录，未逻辑删除才有效
    result = await session.execute(
        select(FileRecord).where(
            FileRecord.id == user.avatar_file_id, FileRecord.deleted_at.is_(None)
        )
    )
    # 取文件记录
    record = result.scalars().first()
    # 文件不存在返回空，存在返回头像访问路径（只取文件名段）
    return f"/api/v1/avatars/{Path(record.storage_key).name}" if record else None


async def to_user_out(
    # 数据库会话，查头像地址用
    session: AsyncSession,
    # 用户数据层对象
    user: User,
) -> UserOut:
    """把用户数据层对象映射为契约 User 出参（蛇形转小驼峰）。

    入参：session 会话、user 用户对象。
    返回值：UserOut，含 id/email/name/role/registeredPlatform/avatarUrl/
    mustChangePassword（管理员建号首次登录为 true，改密后清标记）。
    """
    # 组装出参，display_name 映射 name，头像单独查地址
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.display_name or "",
        role=user.role,
        registeredPlatform=user.registered_platform,
        avatarUrl=await _avatar_url(session, user),
        # 库表标记 1 转 true，客户端据此弹强制改密页
        mustChangePassword=bool(user.must_change_password),
    )


async def _create_session(
    # 数据库会话
    session: AsyncSession,
    # 登录用户
    user: User,
    # 来源端标记，记入登录设备
    platform: str,
    # 设备名称，客户端上报可为空
    device_name: str | None,
    # 登录 IP，可为空
    ip_address: str | None,
    # 已有设备 ID，刷新轮换时复用同一设备；为空表示新登录建设备
    device_id: str | None = None,
) -> AuthSessionOut:
    """签发双令牌并落库，组装登录会话出参，只 add 不提交。

    入参：session 会话、user 用户、platform 来源端、device_name 设备名、
    ip_address 登录 IP、device_id 已有设备 ID（刷新时传）。
    返回值：AuthSessionOut，access 30 分钟、refresh 30 天。
    """
    # 当前时间，设备与令牌时间字段共用
    now = _now()
    # 刷新场景复用已有设备，登录场景新建设备记录
    if device_id:
        # 查已有设备更新活跃时间
        result = await session.execute(
            select(UserDevice).where(UserDevice.id == device_id)
        )
        # 取设备对象
        device = result.scalars().first()
        # 设备存在则刷新活跃与 IP
        if device is not None:
            device.last_active_at = now
            device.updated_at = now
            device.updated_platform = platform
            if ip_address:
                device.ip_address = ip_address
        # 设备记录丢失时按新设备处理，保证令牌有归属
        else:
            device_id = None
    # 新登录或设备丢失时新建设备记录
    if not device_id:
        # 生成设备 ID
        device_id = _new_id("dev")
        # 新建设备：来源端按请求头记录
        session.add(
            UserDevice(
                id=device_id,
                user_id=user.id,
                device_name=device_name,
                platform=platform,
                ip_address=ip_address,
                last_active_at=now,
                created_at=now,
                updated_at=now,
                created_platform=platform,
            )
        )
    # 生成刷新令牌记录 ID，写入令牌 jti 便于落库校验定位
    token_id = _new_id("tok")
    # 签发 refresh 令牌，附带设备与令牌编号声明
    refresh_token = create_refresh_token(
        user.id, {"deviceId": device_id, "jti": token_id, "platform": platform}
    )
    # 刷新令牌落库只存哈希，过期 30 天
    session.add(
        RefreshToken(
            id=token_id,
            user_id=user.id,
            token_hash=_hash_token(refresh_token),
            device_id=device_id,
            expires_at=now + timedelta(days=settings.refresh_token_expire_days),
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )
    # 签发 access 令牌，附带设备与来源端声明供当前设备判定
    access_token = create_access_token(
        user.id, {"deviceId": device_id, "platform": platform, "role": user.role}
    )
    # 更新用户最近登录时间
    user.last_login_at = now
    user.updated_at = now
    user.updated_platform = platform
    # 组装会话出参，expiresIn 为 access 有效秒数
    return AuthSessionOut(
        accessToken=access_token,
        refreshToken=refresh_token,
        expiresIn=settings.access_token_expire_minutes * 60,
        user=await to_user_out(session, user),
    )


async def _revoke_refresh_tokens(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
    # 保留不撤销的设备 ID，改密码时保留当前设备；为空表示全部撤销
    keep_device_id: str | None = None,
) -> None:
    """撤销用户刷新令牌，只更新不提交。

    入参：session 会话、user_id 用户、keep_device_id 保留设备。
    出参：无。退出、改密码、重置、停用、注销共用，保证立即失效。
    """
    # 构造撤销更新：未撤销的令牌打撤销时间
    stmt = (
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.deleted_at.is_(None),
        )
        .values(revoked_at=_now(), updated_at=_now())
    )
    # 指定保留设备时排除该设备令牌
    if keep_device_id:
        stmt = stmt.where(RefreshToken.device_id != keep_device_id)
    # 执行批量撤销
    await session.execute(stmt)


async def revoke_user_sessions(
    # 数据库会话
    session: AsyncSession,
    # 被停用用户 ID
    user_id: str,
    # 操作来源端，记入设备更新标记
    platform: str,
) -> None:
    """吊销用户全部会话供跨域调用，只更新不提交，由调用方事务统一提交。

    入参：session 会话、user_id 用户、platform 来源端。
    出参：无。权限域停用员工时调用：全部 refresh 令牌撤销、全部设备
    下线逻辑删除，正在用的 access 令牌下一次请求因 status 校验即 401。
    """
    # 当前时间，令牌与设备失效标记共用
    now = _now()
    # 全部刷新令牌立即失效
    await _revoke_refresh_tokens(session, user_id)
    # 全部设备下线逻辑删除，保留记录供审计
    await session.execute(
        update(UserDevice)
        .where(UserDevice.user_id == user_id, UserDevice.deleted_at.is_(None))
        .values(revoked_at=now, deleted_at=now, updated_at=now, updated_platform=platform)
    )


def _setup_token() -> str:
    """取一次性初始化令牌。

    返回值：配置 SETUP_TOKEN 优先；未配置时进程内生成一次并打印日志，
    部署者在服务端日志里读取，创建首个管理员后接口关闭令牌随之失效。
    """
    # 声明使用模块级缓存变量
    global _generated_setup_token
    # 已配置直接用配置值
    if settings.setup_token:
        return settings.setup_token
    # 未配置且未生成时生成随机令牌并打印日志供部署者读取
    if not _generated_setup_token:
        _generated_setup_token = f"setup_{secrets.token_hex(16)}"
        logger.warning("系统未初始化，一次性初始化令牌：%s", _generated_setup_token)
    # 返回进程内令牌
    return _generated_setup_token


async def get_setup_status(
    # 数据库会话
    session: AsyncSession,
) -> bool:
    """查询系统是否已初始化。

    入参：session 会话。
    返回值：已有任意未删除用户返回 True，否则 False 并打印初始化令牌日志。
    """
    # 统计未删除用户数，有用户即已初始化
    result = await session.execute(
        select(func.count()).select_from(User).where(User.deleted_at.is_(None))
    )
    # 取计数值
    count = result.scalar() or 0
    # 未初始化时确保令牌已生成并出现在日志
    if count == 0:
        _setup_token()
    # 返回初始化状态
    return count > 0


async def setup_admin(
    # 数据库会话
    session: AsyncSession,
    # 一次性初始化令牌
    setup_token: str,
    # 管理员邮箱
    email: str,
    # 管理员明文密码
    password: str,
    # 管理员显示姓名
    name: str,
    # 设备名称，用于常用设备列表展示，未上报可为空，与登录一致
    device_name: str | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AuthSessionOut:
    """初始化创建第一个管理员，创建成功后接口永久关闭。

    入参：session 会话、setup_token 令牌、email/password/name 管理员信息、
    device_name 设备名、platform 来源端、ip_address 请求 IP。
    返回值：AuthSessionOut 登录会话。
    异常：已初始化 409、令牌不正确 403。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 已初始化直接冲突，接口关闭
    if await get_setup_status(session):
        raise ApiError(409, "already_initialized", "系统已初始化，不能重复创建第一个管理员")
    # 令牌比对用恒定时间比较防时序攻击
    if not secrets.compare_digest(setup_token, _setup_token()):
        raise ApiError(403, "invalid_setup_token", "初始化令牌不正确")
    # 当前时间
    now = _now()
    # 创建管理员用户，注册来源端按请求头记录
    user = User(
        id=_new_id("usr"),
        email=email,
        password_hash=hash_password(password),
        display_name=name,
        role="admin",
        status="active",
        registered_platform=platform,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 管理员入库
    session.add(user)
    # 签发登录会话，建设备与刷新令牌，设备名记入设备记录
    session_out = await _create_session(session, user, platform, device_name, ip_address)
    # 记审计
    await _audit(session, user.id, "auth.setup_admin", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()
    # 返回登录会话
    return session_out


async def _send_code_email(
    # 接收邮箱
    email: str,
    # 验证码用途 register/reset_password
    purpose: str,
    # 验证码明文，仅发送环节使用不落库不回响应；已注册提示场景为空
    code: str | None,
) -> None:
    """发送验证码邮件。

    入参：email 邮箱、purpose 用途、code 验证码明文或 None。
    出参：无。SMTP 已配置则真发，发送在线程池执行不阻塞接口；
    未配置保持占位日志并提醒；发送失败只记日志不抛给用户，
    防邮箱枚举（无论成败接口返回一致）。日志不记验证码明文。
    code 为空是已注册邮箱注册场景，发提示邮件不带验证码。
    """
    # 全局配置：SMTP 服务器、账号、发件人
    settings = get_settings()
    # 未配置 SMTP：占位行为，日志提醒去填 .env
    if not settings.smtp_host or not settings.smtp_username:
        logger.warning(
            "SMTP 未配置，验证码邮件未发送 email=%s purpose=%s hasCode=%s，请在 .env 填 SMTP_HOST/SMTP_USERNAME/SMTP_PASSWORD",
            email, purpose, bool(code),
        )
        return
    # 用途中文名：注册与重置密码文案区分
    purpose_text = "注册账号" if purpose == "register" else "重置密码"
    # 邮件主题
    subject = "随应AI验证码" if code else "随应AI账号提示"
    # 邮件正文：含验证码、有效期与非本人操作提示；code 为空时提示已注册
    body = (
        f"您好，\n\n您正在{purpose_text}，验证码为：{code}\n"
        "验证码 10 分钟内有效，请勿转发他人。\n"
        "如非本人操作，请忽略本邮件。\n\n随应AI SavaWork"
        if code
        else "您好，\n\n该邮箱已注册随应AI账号，可直接登录；如忘记密码，请使用找回密码。\n"
        "如非本人操作，请忽略本邮件。\n\n随应AI SavaWork"
    )
    # 发件人：配置优先，为空用登录账号
    sender = settings.smtp_from or settings.smtp_username
    # 构造邮件：主题、正文、发件人与收件人，中文自动编码
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = email
    # 日期头：缺失会被判垃圾邮件
    message["Date"] = formatdate(localtime=True)
    # 邮件编号头：缺失同样加垃圾分，域名取发件人域名
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
    message.set_content(body)

    def _send_sync() -> None:
        """同步发送邮件，在线程池执行。

        无入参（闭包读配置与邮件对象），无出参；失败抛异常由外层捕获记日志。
        465 端口或配置开 SSL 时走 SMTP_SSL，其余走普通 SMTP。
        """
        # 是否 SSL：配置开启或端口 465 自动 SSL
        use_ssl = settings.smtp_use_ssl or settings.smtp_port == 465
        # 连接类：SSL 与普通二选一，超时 15 秒防挂死
        smtp_cls = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        with smtp_cls(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            # 登录 SMTP 账号
            smtp.login(settings.smtp_username, settings.smtp_password)
            # 发送邮件
            smtp.send_message(message)

    try:
        # 丢线程池发送，不阻塞事件循环与接口响应
        await asyncio.to_thread(_send_sync)
        # 成功日志：只记邮箱与用途，不记验证码明文
        logger.info("验证码邮件已发送 email=%s purpose=%s", email, purpose)
    except Exception:
        # 失败只记日志不抛给用户，防邮箱枚举；不记验证码明文
        logger.exception("验证码邮件发送失败 email=%s purpose=%s", email, purpose)


async def send_verification_code(
    # 数据库会话
    session: AsyncSession,
    # 接收邮箱
    email: str,
    # 用途 register/reset_password
    purpose: str,
    # 来源端标记
    platform: str | None,
) -> tuple[int, int]:
    """发送邮箱验证码：6 位、10 分钟有效、60 秒内只能发一次。

    入参：session 会话、email 邮箱、purpose 用途、platform 来源端。
    返回值：(expiresIn 有效秒数, resendAfter 重发间隔秒数)。
    异常：60 秒内重复发送 429。
    说明：无论邮箱是否已注册都返回成功，避免泄露账号是否存在；
    注册场景已注册邮箱不发验证码只发提示，重置场景未注册邮箱不发。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 当前时间
    now = _now()
    # 查该邮箱该用途最近一条验证码，判断重发间隔
    result = await session.execute(
        select(VerificationCode)
        .where(
            VerificationCode.email == email,
            VerificationCode.purpose == purpose,
            VerificationCode.deleted_at.is_(None),
        )
        .order_by(VerificationCode.created_at.desc())
        .limit(1)
    )
    # 取最近一条
    latest = result.scalars().first()
    # 60 秒内已发过则限流
    if latest is not None and (now - latest.created_at).total_seconds() < CODE_RESEND_SECONDS:
        raise ApiError(429, "rate_limited", "验证码发送太频繁，请稍后再试")
    # 查邮箱是否已注册，决定是否真发验证码
    existing = await _get_user_by_email(session, email)
    # 注册已注册或重置未注册时不生成验证码，只走提示占位且照常返回成功
    if (purpose == "register" and existing is not None) or (
        purpose == "reset_password" and existing is None
    ):
        await _send_code_email(email, purpose, None)
        return CODE_EXPIRES_SECONDS, CODE_RESEND_SECONDS
    # 生成 6 位数字验证码，安全随机
    code = f"{secrets.randbelow(1000000):06d}"
    # 验证码落库只存哈希，10 分钟过期
    session.add(
        VerificationCode(
            id=_new_id("vc"),
            email=email,
            code_hash=_hash_token(f"{email}:{purpose}:{code}"),
            purpose=purpose,
            expires_at=now + timedelta(seconds=CODE_EXPIRES_SECONDS),
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )
    # 提交后发送，避免发送成功但落库失败
    await session.commit()
    # 发送邮件占位
    await _send_code_email(email, purpose, code)
    # 返回有效期与重发间隔
    return CODE_EXPIRES_SECONDS, CODE_RESEND_SECONDS


async def _consume_code(
    # 数据库会话
    session: AsyncSession,
    # 邮箱
    email: str,
    # 用途 register/reset_password
    purpose: str,
    # 用户输入的 6 位验证码
    code: str,
) -> None:
    """校验并消费验证码，只更新不提交，由调用方事务统一提交。

    入参：session 会话、email 邮箱、purpose 用途、code 输入验证码。
    出参：无，校验通过标记已用。
    异常：无有效验证码、过期、尝试超限、验证码错误均抛 400。
    """
    # 当前时间
    now = _now()
    # 查最近一条未用未删除验证码
    result = await session.execute(
        select(VerificationCode)
        .where(
            VerificationCode.email == email,
            VerificationCode.purpose == purpose,
            VerificationCode.used_at.is_(None),
            VerificationCode.deleted_at.is_(None),
        )
        .order_by(VerificationCode.created_at.desc())
        .limit(1)
    )
    # 取验证码记录
    record = result.scalars().first()
    # 无记录或已过期统一报错，不区分细节
    if record is None or (record.expires_at is not None and record.expires_at < now):
        raise ApiError(400, "invalid_code", "验证码错误或已过期")
    # 尝试次数超限作废
    if record.attempt_count >= CODE_MAX_ATTEMPTS:
        raise ApiError(400, "invalid_code", "验证码错误或已过期")
    # 比对哈希，恒定时间比较
    if not secrets.compare_digest(record.code_hash, _hash_token(f"{email}:{purpose}:{code}")):
        # 错误尝试计数加一并提交计数，防爆破
        record.attempt_count += 1
        record.updated_at = now
        await session.commit()
        raise ApiError(400, "invalid_code", "验证码错误或已过期")
    # 校验通过标记已用，一次性消费
    record.used_at = now
    record.updated_at = now


async def _self_register_allowed(
    # 数据库会话
    session: AsyncSession,
) -> bool:
    """读企业设置判断自注册是否开放。

    入参：session 会话。
    返回值：无设置记录默认开放 True，有记录按 allow_self_register。
    """
    # 查企业设置首行，未删除
    result = await session.execute(
        select(EnterpriseSettings)
        .where(EnterpriseSettings.deleted_at.is_(None))
        .limit(1)
    )
    # 取设置记录
    record = result.scalars().first()
    # 无记录默认开放，有记录按开关
    return True if record is None else bool(record.allow_self_register)


async def register(
    # 数据库会话
    session: AsyncSession,
    # 注册邮箱
    email: str,
    # 邮箱验证码
    code: str,
    # 明文密码
    password: str,
    # 显示姓名
    name: str,
    # 设备名称，用于常用设备列表展示，未上报可为空，与登录一致
    device_name: str | None,
    # 来源端标记，记入注册来源
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AuthSessionOut:
    """员工自注册，成功返回登录会话，只有普通员工角色。

    入参：session 会话、email/code/password/name 注册信息、device_name 设备名、
    platform 来源端、ip_address 请求 IP。
    返回值：AuthSessionOut。
    异常：自注册关闭 403、邮箱已注册 409、验证码错误 400。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 管理员关闭自注册时拒绝
    if not await _self_register_allowed(session):
        raise ApiError(403, "self_register_disabled", "管理员已关闭自注册，请联系管理员创建账号")
    # 邮箱已注册冲突，含已注销账号避免邮箱复用混淆审计
    if await _get_user_by_email(session, email, include_deleted=True) is not None:
        raise ApiError(409, "email_registered", "该邮箱已注册")
    # 校验并消费注册验证码
    await _consume_code(session, email, "register", code)
    # 当前时间
    now = _now()
    # 创建员工用户，注册来源端按请求头记录
    user = User(
        id=_new_id("usr"),
        email=email,
        password_hash=hash_password(password),
        display_name=name,
        role="employee",
        status="active",
        registered_platform=platform,
        created_at=now,
        updated_at=now,
        created_platform=platform,
    )
    # 用户入库
    session.add(user)
    # 签发登录会话，设备名记入设备记录
    session_out = await _create_session(session, user, platform, device_name, ip_address)
    # 记审计
    await _audit(session, user.id, "auth.register", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()
    # 返回登录会话
    return session_out


async def _login_lock_key(
    # 登录邮箱
    email: str,
) -> str:
    """拼登录失败计数 Redis 键。

    入参：email 邮箱。
    返回值：Redis 键字符串。
    """
    # 按邮箱计数，键名带域前缀防冲突
    return f"auth:login_fail:{email}"


async def login(
    # 数据库会话
    session: AsyncSession,
    # 登录邮箱
    email: str,
    # 明文密码
    password: str,
    # 设备名称，可为空
    device_name: str | None,
    # 来源端标记，记入登录设备
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AuthSessionOut:
    """邮箱密码登录，成功返回双令牌会话。

    入参：session 会话、email/password 凭据、device_name 设备名、
    platform 来源端、ip_address 请求 IP。
    返回值：AuthSessionOut。
    异常：邮箱或密码不正确 401（不区分）、账号停用 403、失败过多锁定 429。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 登录失败计数键
    lock_key = await _login_lock_key(email)
    try:
        # 读失败次数，达到阈值锁定
        failures = int(await redis_client.get(lock_key) or 0)
    except Exception:
        # Redis 不可用时不阻断登录，降级无锁定
        failures = 0
    # 已锁定直接拒绝
    if failures >= LOGIN_MAX_FAILURES:
        raise ApiError(429, "login_locked", "登录失败次数过多，请稍后再试")
    # 按邮箱查用户
    user = await _get_user_by_email(session, email)
    # 用户不存在或密码不对统一 401，避免泄露账号是否存在
    if user is None or not verify_password(password, user.password_hash):
        try:
            # 失败计数加一并设锁定窗口过期
            await redis_client.incr(lock_key)
            await redis_client.expire(lock_key, LOGIN_LOCK_SECONDS)
        except Exception:
            # Redis 不可用忽略计数
            pass
        raise ApiError(401, "invalid_credentials", "邮箱或密码不正确")
    # 账号停用拒绝登录
    if user.status != "active":
        raise ApiError(403, "account_disabled", "账号已停用，请联系管理员")
    try:
        # 登录成功清失败计数
        await redis_client.delete(lock_key)
    except Exception:
        # Redis 不可用忽略
        pass
    # 签发会话，设备来源端按请求头记录
    session_out = await _create_session(session, user, platform, device_name, ip_address)
    # 记审计
    await _audit(session, user.id, "auth.login", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()
    # 返回登录会话
    return session_out


async def refresh(
    # 数据库会话
    session: AsyncSession,
    # 当前持有的 refresh token 原文
    refresh_token: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> AuthSessionOut:
    """刷新令牌：旧令牌作废轮换新双令牌，30 天顺延。

    入参：session 会话、refresh_token 原文、platform 来源端、ip_address 请求 IP。
    返回值：AuthSessionOut 新会话。
    异常：令牌无效/过期/已撤销 401；已轮换旧令牌再用判定泄露，
    吊销该账号全部设备令牌后 401。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    try:
        # 验签并校验过期，类型必须是 refresh
        payload = decode_token(refresh_token)
    except jwt.PyJWTError:
        # 签名不对或已过期统一 401
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录") from None
    # 类型不对拒绝，access 不能当 refresh 用
    if payload.get("type") != "refresh":
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录")
    # 按哈希查落库令牌记录，落库校验保证撤销立即失效
    result = await session.execute(
        select(RefreshToken).where(
            RefreshToken.token_hash == _hash_token(refresh_token),
            RefreshToken.deleted_at.is_(None),
        )
    )
    # 取令牌记录
    record = result.scalars().first()
    # 无记录拒绝
    if record is None:
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录")
    # 当前时间
    now = _now()
    # 已撤销令牌再用：有后继者说明轮换后旧令牌被重放，判定泄露全吊销
    if record.revoked_at is not None:
        if record.replaced_by_id:
            # 吊销该账号全部设备令牌并记审计
            await _revoke_refresh_tokens(session, record.user_id)
            await _audit(
                session, record.user_id, "auth.refresh_reuse_detected", platform,
                "user", record.user_id, ip_address,
            )
            await session.commit()
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录")
    # 落库过期时间已过拒绝
    if record.expires_at is not None and record.expires_at < now:
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录")
    # 查用户，停用或已注销拒绝刷新
    user = await _get_user_by_id(session, record.user_id)
    if user is None or user.status != "active":
        raise ApiError(401, "invalid_refresh_token", "登录已过期，请重新登录")
    # 先撤销旧令牌，轮换后回填后继者 ID
    record.revoked_at = now
    record.updated_at = now
    # 签发新会话，复用同一设备
    session_out = await _create_session(
        session, user, platform, None, ip_address, device_id=record.device_id
    )
    # 新令牌记录已 add，flush 后按哈希取其 ID 回填旧令牌后继者
    await session.flush()
    result = await session.execute(
        select(RefreshToken).where(
            RefreshToken.token_hash == _hash_token(session_out.refreshToken)
        )
    )
    # 取新令牌记录
    new_record = result.scalars().first()
    # 回填轮换关系，供重放检测
    if new_record is not None:
        record.replaced_by_id = new_record.id
    # 提交事务
    await session.commit()
    # 返回新会话
    return session_out


async def logout(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 当前设备 refresh token 原文
    refresh_token: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """退出登录：吊销当前设备 refresh token 并标记设备下线。

    入参：session 会话、user 当前用户、refresh_token 原文、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 按哈希查令牌记录
    result = await session.execute(
        select(RefreshToken).where(
            RefreshToken.token_hash == _hash_token(refresh_token),
            RefreshToken.user_id == user.id,
            RefreshToken.deleted_at.is_(None),
        )
    )
    # 取令牌记录，找不到也视为已退出不报错
    record = result.scalars().first()
    # 当前时间
    now = _now()
    # 令牌存在则撤销并标记所属设备下线逻辑删除
    if record is not None:
        record.revoked_at = now
        record.updated_at = now
        # 同步设备下线标记
        if record.device_id:
            await session.execute(
                update(UserDevice)
                .where(UserDevice.id == record.device_id)
                .values(revoked_at=now, deleted_at=now, updated_at=now)
            )
    # 记审计
    await _audit(session, user.id, "auth.logout", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()


async def reset_password(
    # 数据库会话
    session: AsyncSession,
    # 账号邮箱
    email: str,
    # 邮箱验证码
    code: str,
    # 新明文密码
    new_password: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """忘记密码重置：验证码通过后设新密码，全部设备令牌失效。

    入参：session 会话、email/code/new_password 重置信息、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。
    异常：验证码错误 400；邮箱不存在同样按验证码错误处理不泄露。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查用户，不存在也走验证码校验失败路径避免泄露
    user = await _get_user_by_email(session, email)
    # 校验并消费重置验证码
    await _consume_code(session, email, "reset_password", code)
    # 验证码通过但用户不存在属异常数据，按验证码错误处理
    if user is None:
        raise ApiError(400, "invalid_code", "验证码错误或已过期")
    # 更新密码哈希并清首次改密标记
    user.password_hash = hash_password(new_password)
    user.must_change_password = 0
    user.updated_at = _now()
    user.updated_platform = platform
    # 全部设备令牌失效，须重新登录
    await _revoke_refresh_tokens(session, user.id)
    # 记审计
    await _audit(session, user.id, "auth.reset_password", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()


async def update_me(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 新显示姓名，未传为空表示不改
    name: str | None,
    # 来源端标记
    platform: str | None,
) -> UserOut:
    """修改个人信息，目前可改显示姓名，邮箱不可改。

    入参：session 会话、user 当前用户、name 新姓名、platform 来源端。
    返回值：修改后的 UserOut。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 传了姓名才更新
    if name is not None:
        user.display_name = name
        user.updated_at = _now()
        user.updated_platform = platform
        # 提交修改
        await session.commit()
    # 返回最新个人信息
    return await to_user_out(session, user)


async def change_password(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 当前明文密码
    current_password: str,
    # 新明文密码
    new_password: str,
    # 当前设备 ID，保留其登录；为空表示无法判定当前设备
    current_device_id: str | None,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """修改密码：校验当前密码后设新密码，其他设备令牌失效当前设备保持。

    入参：session 会话、user 当前用户、current_password/new_password 密码、
    current_device_id 当前设备、platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。
    异常：当前密码不正确 401。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 当前密码不对拒绝
    if not verify_password(current_password, user.password_hash):
        raise ApiError(401, "invalid_password", "当前密码不正确")
    # 更新密码哈希并清首次改密标记
    user.password_hash = hash_password(new_password)
    user.must_change_password = 0
    user.updated_at = _now()
    user.updated_platform = platform
    # 其他设备令牌失效，当前设备保留
    await _revoke_refresh_tokens(session, user.id, keep_device_id=current_device_id)
    # 记审计
    await _audit(session, user.id, "auth.change_password", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()


async def update_avatar(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 上传文件原始文件名，可为空
    original_name: str | None,
    # 上传文件 MIME 类型，可为空
    content_type: str | None,
    # 上传文件内容字节
    content: bytes,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> UserOut:
    """更换头像：校验图片与大小后落文件存储并更新用户头像。

    入参：session 会话、user 当前用户、original_name 原文件名、
    content_type MIME、content 文件字节、platform 来源端、ip_address 请求 IP。
    返回值：更换后的 UserOut，含新头像地址。
    异常：非图片或超过 5MB 抛 400。
    说明：契约要求服务端裁剪压缩，图片处理库未引入前先原图保存，
    后续接入 Pillow 时在此补裁剪，接口与出参不变；
    对象存储未接入前统一落本地目录并记 storage_type。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # MIME 不在图片白名单拒绝
    if (content_type or "").lower() not in AVATAR_ALLOWED_MIME:
        raise ApiError(400, "invalid_avatar", "头像仅支持图片格式")
    # 空文件或超过 5MB 拒绝
    if not content or len(content) > AVATAR_MAX_BYTES:
        raise ApiError(400, "invalid_avatar", "头像大小上限 5MB")
    # 按 MIME 定扩展名，文件名用编号防冲突
    extension = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
    }[(content_type or "").lower()]
    # 生成文件记录 ID 与存储相对路径
    file_id = _new_id("fil")
    storage_key = f"avatars/{file_id}{extension}"
    # 本地存储根目录拼头像子目录
    target = Path(settings.file_storage_local_dir) / storage_key
    # 确保目录存在
    target.parent.mkdir(parents=True, exist_ok=True)
    # 写文件内容到本地存储
    target.write_bytes(content)
    # 当前时间
    now = _now()
    # 旧头像文件逻辑删除，保留记录供审计
    if user.avatar_file_id:
        await session.execute(
            update(FileRecord)
            .where(FileRecord.id == user.avatar_file_id)
            .values(deleted_at=now, updated_at=now)
        )
    # 新头像文件记录入库
    session.add(
        FileRecord(
            id=file_id,
            storage_type=settings.file_storage_type,
            storage_key=storage_key,
            original_name=original_name,
            mime_type=content_type,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            category="avatar",
            owner_user_id=user.id,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )
    # 用户头像指向新文件
    user.avatar_file_id = file_id
    user.updated_at = now
    user.updated_platform = platform
    # 记审计
    await _audit(session, user.id, "auth.update_avatar", platform, "file", file_id, ip_address)
    # 提交事务
    await session.commit()
    # 返回含新头像的个人信息
    return await to_user_out(session, user)


# 头像文件名合法格式：fil_ 加 32 位十六进制加图片扩展名，与上传生成规则一致
AVATAR_FILENAME_RE = re.compile(r"^fil_[0-9a-f]{32}\.(png|jpg|gif|webp|bmp)$")


async def get_avatar_file(
    # 数据库会话
    session: AsyncSession,
    # 头像文件名，来自访问路径末段
    filename: str,
) -> tuple[Path, str]:
    """取头像文件本地路径与 MIME，供接口层返回文件响应。

    入参：session 会话、filename 头像文件名。
    返回值：(本地文件路径, MIME 类型)。
    异常：文件名格式非法、记录不存在/已逻辑删除、非头像类别、
    非本地存储或文件缺失均抛 404，不泄露存储结构。
    说明：头像公开可读（img 标签无法带 Authorization 头），
    靠文件名不可猜测、只放行头像类别且已删除旧头像即失效收敛风险；
    其他类别文件绝不经此接口暴露。
    """
    # 文件名格式先校验，挡住 ../ 等路径穿越写法
    if not AVATAR_FILENAME_RE.match(filename):
        raise ApiError(404, "not_found", "头像不存在")
    # 按存储键查未删除的头像类别文件记录
    result = await session.execute(
        select(FileRecord).where(
            FileRecord.storage_key == f"avatars/{filename}",
            FileRecord.category == "avatar",
            FileRecord.deleted_at.is_(None),
        )
    )
    # 取文件记录
    record = result.scalars().first()
    # 无记录或非本地存储（对象存储后续走签名地址）一律 404
    if record is None or record.storage_type != "local":
        raise ApiError(404, "not_found", "头像不存在")
    # 存储根目录绝对路径，作为穿越校验基准
    root = Path(settings.file_storage_local_dir).resolve()
    # 头像文件绝对路径
    target = (root / record.storage_key).resolve()
    # 解析后必须仍在存储根目录内且文件存在，否则 404
    if root not in target.parents or not target.is_file():
        raise ApiError(404, "not_found", "头像不存在")
    # 返回路径与记录中的 MIME（缺失时按二进制兜底）
    return target, record.mime_type or "application/octet-stream"


async def list_devices(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 当前请求设备 ID，标注 current
    current_device_id: str | None,
) -> list[DeviceOut]:
    """常用设备列表，按最近活跃倒序。

    入参：session 会话、user 当前用户、current_device_id 当前设备。
    返回值：DeviceOut 列表，已移除逻辑删除设备不展示。
    """
    # 查该用户未删除设备，按最近活跃倒序
    result = await session.execute(
        select(UserDevice)
        .where(UserDevice.user_id == user.id, UserDevice.deleted_at.is_(None))
        .order_by(UserDevice.last_active_at.desc())
    )
    # 取全部设备
    devices = result.scalars().all()
    # 映射出参，platform 缺失回落 desktop，current 按当前设备判定
    return [
        DeviceOut(
            id=device.id,
            name=device.device_name,
            platform=device.platform or "desktop",
            lastActiveAt=_iso_utc(device.last_active_at),
            current=device.id == current_device_id,
        )
        for device in devices
    ]


async def remove_device(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 待移除设备 ID
    device_id: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """移除设备远程下线：吊销其令牌，记录逻辑删除保留。

    入参：session 会话、user 当前用户、device_id 设备 ID、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。
    异常：设备不存在或不属于本人 404，不泄露他人设备存在性。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 查本人未删除设备
    result = await session.execute(
        select(UserDevice).where(
            UserDevice.id == device_id,
            UserDevice.user_id == user.id,
            UserDevice.deleted_at.is_(None),
        )
    )
    # 取设备
    device = result.scalars().first()
    # 不存在或非本人统一 404
    if device is None:
        raise ApiError(404, "not_found", "设备不存在")
    # 当前时间
    now = _now()
    # 设备标记下线并逻辑删除
    device.revoked_at = now
    device.deleted_at = now
    device.updated_at = now
    device.updated_platform = platform
    # 吊销该设备全部刷新令牌，下次请求即要求重新登录
    await session.execute(
        update(RefreshToken)
        .where(
            RefreshToken.device_id == device_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now, updated_at=now)
    )
    # 记审计
    await _audit(session, user.id, "auth.remove_device", platform, "device", device_id, ip_address)
    # 提交事务
    await session.commit()


async def delete_me(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 当前明文密码确认
    password: str,
    # 来源端标记
    platform: str | None,
    # 请求 IP，可为空
    ip_address: str | None,
) -> None:
    """注销账号：逻辑删除停用、全部令牌失效，对话与审计保留。

    入参：session 会话、user 当前用户、password 当前密码、
    platform 来源端、ip_address 请求 IP。
    出参：无，接口返回 204。
    异常：密码不正确 401；唯一管理员注销自己 409。
    """
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 密码不对拒绝
    if not verify_password(password, user.password_hash):
        raise ApiError(401, "invalid_password", "密码不正确")
    # 管理员注销前检查是否唯一管理员
    if user.role == "admin":
        # 统计其他未删除正常管理员数
        result = await session.execute(
            select(func.count())
            .select_from(User)
            .where(
                User.role == "admin",
                User.status == "active",
                User.deleted_at.is_(None),
                User.id != user.id,
            )
        )
        # 无其他管理员则不可注销，须先交接
        if (result.scalar() or 0) == 0:
            raise ApiError(409, "sole_admin", "唯一管理员不可注销自己，请先把管理员交给他人")
    # 当前时间
    now = _now()
    # 账号停用并逻辑删除，数据保留供管理员追溯
    user.status = "disabled"
    user.disabled_at = now
    user.deleted_at = now
    user.updated_at = now
    user.updated_platform = platform
    # 全部令牌立即失效
    await _revoke_refresh_tokens(session, user.id)
    # 全部设备下线逻辑删除
    await session.execute(
        update(UserDevice)
        .where(UserDevice.user_id == user.id, UserDevice.deleted_at.is_(None))
        .values(revoked_at=now, deleted_at=now, updated_at=now)
    )
    # 记审计，注销后仍可追溯
    await _audit(session, user.id, "auth.delete_me", platform, "user", user.id, ip_address)
    # 提交事务
    await session.commit()


async def authenticate(
    # 数据库会话
    session: AsyncSession,
    # Authorization 请求头原始值，可为空
    authorization: str | None,
) -> tuple[User, str | None]:
    """校验 access 令牌并取当前用户，供需登录接口依赖使用。

    入参：session 会话、authorization 请求头。
    返回值：(当前用户, 当前设备 ID)。
    异常：未带令牌、令牌无效过期、类型不对、用户停用或已注销均 401。
    """
    # 未带 Bearer 令牌拒绝
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError(401, "unauthorized", "未登录或登录已过期")
    # 取令牌原文
    token = authorization[7:].strip()
    try:
        # 验签并校验过期
        payload = decode_token(token)
    except jwt.PyJWTError:
        # 无效或过期统一 401，前端尝试刷新
        raise ApiError(401, "unauthorized", "未登录或登录已过期") from None
    # 类型必须是 access，refresh 不能直接调业务接口
    if payload.get("type") != "access":
        raise ApiError(401, "unauthorized", "未登录或登录已过期")
    # 按主体查用户：身份以数据库当前 role/status 为准，
    # 令牌里的 role 是签发时声明，降级后不作判权依据
    user = await _get_user_by_id(session, str(payload.get("sub") or ""))
    # 用户不存在、已注销或停用拒绝，停用立即失效
    if user is None or user.status != "active":
        raise ApiError(401, "unauthorized", "未登录或登录已过期")
    # 返回用户与令牌声明里的当前设备 ID
    return user, payload.get("deviceId")

"""安全模块：双令牌、密码哈希、密钥加密。

契约：access 令牌 30 分钟，refresh 令牌 30 天轮换顺延，
退出、改密码、停用立即失效（失效名单放 Redis，账号域实现时接入）。
密码加盐哈希存储；模型 Key 与插件密钥服务端加密、不回显。
"""

# datetime：令牌过期时间计算，统一 UTC
from datetime import datetime, timedelta, timezone
# typing.Any：令牌载荷字典类型
from typing import Any

# PyJWT：令牌签发与校验
import jwt
# passlib 密码上下文：bcrypt 加盐哈希
from passlib.context import CryptContext

# 全局配置单例读取
from app.core.config import get_settings

# 读取配置，取签名密钥与过期时长
settings = get_settings()

# 密码哈希上下文，算法 bcrypt，老哈希自动识别
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# 令牌签名算法，HMAC-SHA256
JWT_ALGORITHM = "HS256"


def hash_password(
    # 明文密码，只在注册与改密码时传入
    plain_password: str,
) -> str:
    """对明文密码做加盐哈希。

    入参：plain_password 明文密码。
    返回值：哈希字符串，存数据库，绝不存明文。
    """
    # passlib 自动生成盐并哈希
    return pwd_context.hash(plain_password)


def verify_password(
    # 用户登录时输入的明文密码
    plain_password: str,
    # 数据库里存的密码哈希
    hashed_password: str,
) -> bool:
    """校验明文密码与哈希是否匹配。

    入参：plain_password 明文、hashed_password 哈希。
    返回值：匹配 True，不匹配 False。
    """
    # passlib 内部按哈希里的盐重新计算比对
    return pwd_context.verify(plain_password, hashed_password)


def _create_token(
    # 令牌主体，一般为用户 ID 字符串
    subject: str,
    # 令牌类型：access 访问令牌 / refresh 刷新令牌
    token_type: str,
    # 有效期时长
    expires_delta: timedelta,
    # 附加声明，如来源端、设备编号；可为空
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """签发一枚 JWT 令牌，access 与 refresh 共用。

    入参：subject 主体、token_type 类型、expires_delta 有效期、extra_claims 附加声明。
    返回值：签名字符串。
    """
    # 当前 UTC 时间，签发与过期都以 UTC 计
    now = datetime.now(timezone.utc)
    # 令牌载荷：主体、类型、签发时间、过期时间，再合并附加声明
    payload: dict[str, Any] = {
        "sub": subject,
        "type": token_type,
        "iat": now,
        "exp": now + expires_delta,
    }
    # 有附加声明时并入载荷
    if extra_claims:
        payload.update(extra_claims)
    # 用配置密钥签名后返回
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=JWT_ALGORITHM)


def create_access_token(
    # 用户 ID 字符串
    subject: str,
    # 附加声明，如来源端
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """签发 access 访问令牌，有效期按配置（契约 30 分钟）。

    入参：subject 用户 ID、extra_claims 附加声明。
    返回值：access 令牌字符串，放请求头 Authorization: Bearer。
    """
    # 有效期取配置分钟数
    return _create_token(
        subject, "access", timedelta(minutes=settings.access_token_expire_minutes), extra_claims
    )


def create_refresh_token(
    # 用户 ID 字符串
    subject: str,
    # 附加声明，如设备编号
    extra_claims: dict[str, Any] | None = None,
) -> str:
    """签发 refresh 刷新令牌，有效期按配置（契约 30 天轮换）。

    入参：subject 用户 ID、extra_claims 附加声明。
    返回值：refresh 令牌字符串，只存客户端安全区。
    """
    # 有效期取配置天数
    return _create_token(
        subject, "refresh", timedelta(days=settings.refresh_token_expire_days), extra_claims
    )


def decode_token(
    # 待校验的令牌字符串
    token: str,
) -> dict[str, Any]:
    """校验并解码令牌。

    入参：token 令牌字符串。
    返回值：载荷字典，含 sub、type、iat、exp 等字段。
    异常：签名不对或已过期时 PyJWT 抛异常，由调用方转 401。
    """
    # 验签并校验过期时间，算法固定 HS256 防混淆攻击
    return jwt.decode(token, settings.jwt_secret_key, algorithms=[JWT_ALGORITHM])


def encrypt_secret(
    # 待加密的明文密钥，如模型 Key、插件密钥
    plain_secret: str,
) -> str:
    """加密存储用密钥，占位实现，模型设置域实现时接入 Fernet。

    入参：plain_secret 明文密钥。
    返回值：密文字符串。当前骨架阶段直接抛错，防止误存明文。
    """
    # 骨架阶段未接入加密算法，明确报错而不是悄悄存明文
    raise NotImplementedError("密钥加密待模型设置域实现时接入 cryptography Fernet")


def decrypt_secret(
    # 数据库里存的密文
    cipher_text: str,
) -> str:
    """解密存储用密钥，占位实现，与 encrypt_secret 成对。

    入参：cipher_text 密文。
    返回值：明文密钥，仅服务端内部调用，绝不回显给客户端。
    """
    # 骨架阶段未接入解密算法，明确报错
    raise NotImplementedError("密钥解密待模型设置域实现时接入 cryptography Fernet")

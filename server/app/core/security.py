"""安全模块：双令牌、密码哈希、密钥加密。

契约：access 令牌 30 分钟，refresh 令牌 30 天轮换顺延，
退出、改密码、停用立即失效（失效名单放 Redis，账号域实现时接入）。
密码加盐哈希存储；模型 Key 与插件密钥用 Fernet 服务端加密存储、
接口永不回显。加密主密钥经环境变量 ENCRYPTION_KEY 注入，
未配置或格式非法时服务端启动即失败（main 入口校验），
不静默存明文、不生成临时密钥凑合——临时密钥重启即变，
已存 Key 全部解不开，比报错更糟。
"""

# functools.lru_cache：Fernet 实例按主密钥缓存，避免每次加解密重建
from functools import lru_cache
# logging：解密失败等安全事件记录，绝不记密钥明文与密文
import logging
# datetime：令牌过期时间计算，统一 UTC
from datetime import datetime, timedelta, timezone
# typing.Any：令牌载荷字典类型
from typing import Any

# PyJWT：令牌签发与校验
import jwt
# cryptography Fernet：AES-128-CBC 加 HMAC-SHA256 对称加密，
# 带时间戳与完整性校验；InvalidToken 为密文损坏或主密钥不符异常
from cryptography.fernet import Fernet, InvalidToken
# passlib 密码上下文：bcrypt 加盐哈希
from passlib.context import CryptContext

# 全局配置单例读取
from app.core.config import get_settings

# 读取配置，取签名密钥与过期时长
settings = get_settings()
# 本模块日志器，解密失败等安全事件只记原因不记密钥内容
logger = logging.getLogger(__name__)

# 密码哈希上下文，算法 bcrypt，老哈希自动识别
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# 令牌签名算法，HMAC-SHA256
JWT_ALGORITHM = "HS256"
# 密文版本前缀：当前主密钥版本 v1，解密按前缀选密钥，
# 轮换时新密文换新前缀、旧前缀仍可解密，本期只预留口径
CIPHER_VERSION_PREFIX = "v1:"
# 主密钥缺失或非法时的统一报错说明，启动日志与异常共用，
# 写清生成方法，部署时当场能照着修；不含任何真实密钥值
ENCRYPTION_KEY_ERROR = (
    "ENCRYPTION_KEY 未配置或格式非法，服务端拒绝启动："
    "请生成 32 字节 urlsafe base64 主密钥填入服务器 .env 的 ENCRYPTION_KEY，"
    "生成命令：python3 -c \"from cryptography.fernet import Fernet; "
    "print(Fernet.generate_key().decode())\"；"
    "主密钥须与数据库备份分开保管，丢失后已存模型 Key 全部不可恢复、只能逐个重填"
)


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


@lru_cache(maxsize=1)
def _fernet_for_key(
    # 主密钥原文，32 字节 urlsafe base64，仅作缓存键与构造入参
    encryption_key: str,
) -> Fernet:
    """按主密钥构造并缓存 Fernet 实例。

    入参：encryption_key 配置里的主密钥原文。
    返回值：Fernet 实例，全进程复用。
    异常：主密钥为空或格式非法抛 RuntimeError，说明见
    ENCRYPTION_KEY_ERROR；绝不退回明文或临时密钥。
    """
    # 去首尾空格，.env 手填时常见尾随空格不该导致启动失败
    key = encryption_key.strip()
    # 未配置直接报错，启动校验与加解密共用同一口径
    if not key:
        raise RuntimeError(ENCRYPTION_KEY_ERROR)
    try:
        # Fernet 构造时校验 base64 形态与 32 字节长度
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        # 格式非法统一转明确报错，不把主密钥原文带进异常与日志
        raise RuntimeError(ENCRYPTION_KEY_ERROR) from None


def validate_encryption_key() -> None:
    """启动时校验加密主密钥已配置且格式合法。

    入参：无，读全局配置 encryption_key。
    出参：无，校验通过静默返回。
    异常：未配置或格式非法抛 RuntimeError，main 入口记日志后
    让进程启动失败，部署时当场发现，不带病运行。
    """
    # 构造一次 Fernet 即完成格式与长度校验，结果进缓存供加解密复用
    _fernet_for_key(settings.encryption_key)


def encrypt_secret(
    # 待加密的明文密钥，如模型 Key、插件密钥
    plain_secret: str,
) -> str:
    """加密存储用密钥，Fernet 加密后加版本前缀入库。

    入参：plain_secret 明文密钥，须非空；无 Key 场景由调用方
    存空值，不加密空字符串。
    返回值：带 v1: 前缀的密文字符串，存 api_key_encrypted 等列。
    异常：明文为空抛 ValueError；主密钥未配置或非法抛 RuntimeError。
    """
    # 空明文不加密，防止把「无 Key」误存成一段可解密的空密文
    if not plain_secret:
        raise ValueError("明文密钥为空，不能加密；无 Key 时应存空值")
    # Fernet 加密：密文自带版本、时间戳与完整性校验
    token = _fernet_for_key(settings.encryption_key).encrypt(
        plain_secret.encode("utf-8")
    )
    # 加版本前缀后存文本列，为将来主密钥轮换预留选钥口径
    return CIPHER_VERSION_PREFIX + token.decode("ascii")


def decrypt_secret(
    # 数据库里存的密文，带 v1: 前缀；无前缀按原始 Fernet token 兼容
    cipher_text: str,
) -> str:
    """解密存储用密钥，与 encrypt_secret 成对。

    入参：cipher_text 密文。
    返回值：明文密钥，仅服务端内部调用（连通测试已保存模型、
    后期聊天调用），绝不回显给客户端。
    异常：密文损坏或主密钥已更换抛 ValueError 并记日志，
    不静默当无 Key；主密钥未配置或非法抛 RuntimeError。
    """
    # 按版本前缀剥掉前缀取 Fernet token 本体；
    # 无前缀的存量密文直接按 token 处理，轮换期兼容
    token_text = cipher_text
    if token_text.startswith(CIPHER_VERSION_PREFIX):
        token_text = token_text[len(CIPHER_VERSION_PREFIX):]
    try:
        # Fernet 解密并校验完整性，篡改或错钥在此失败
        plain = _fernet_for_key(settings.encryption_key).decrypt(
            token_text.encode("ascii")
        )
    except (InvalidToken, UnicodeEncodeError, ValueError):
        # 只记失败事实不记密文内容，调用方转明确错误提示重填 Key
        logger.error("密钥解密失败：密文损坏或主密钥已更换，请重新填写该 Key")
        raise ValueError("密钥解密失败，主密钥可能已更换，请重新填写该 Key") from None
    # 明文按 UTF-8 还原
    return plain.decode("utf-8")

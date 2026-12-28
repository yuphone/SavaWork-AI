"""模型设置域业务层（models）。

承载契约 docs/api/paths/models.yaml 全部 18 个接口的业务规则，
依据 docs/serve/models-plan.md 第三节与第十节八条拍板：
只支持 OpenAI 兼容协议；企业模型管理员维护、首个自动默认、
停用默认顺延最早启用、删默认与停用设默认 409、同范围重名 409；
个人模型仅本人可用、只许公网 https、企业开关关后新增 403 且
已有个人模型不再下发；Key Fernet 加密存 v1: 前缀密文、出参
永不带明文密文掩码、无 Key 允许存空、修改不传不改空串清除；
连通测试 httpx 最小对话 max_tokens=1 不落库、超时连接 5 秒
总 15 秒、失败归类人话不透传原始响应、限流防探活刷接口；
SSRF 护栏管理员可内网但拦云元数据等危险目标、个人模型不分
管理员员工只公网 https（名字层拦 localhost、内网后缀、单
标签与非标准 IP 写法，IP 层显式分类不只靠 is_global），
保存与测试同校验且含 DNS 解析后 IP 检查防域名绕过；
个人记忆单文本框上限 10000 字、开关关时保存非空 409 清空允许；
个人设置三开关存 preferences JSON、defaultModelId 校验本人
可用模型；企业设置无行建行默认值、变更记审计，公开接口
只暴露企业名称与自注册开关供登录页未登录读取。
全部逻辑删除、来源端标记、审计与业务同一事务，出错抛 ApiError
走统一 Error。接口层只做参数与响应转换；EnterpriseSettings、
User、AuditLog 复用账号域模型不重复映射。聊天域后期经本层
get_usable_model 与 decrypt_model_key 取可用模型与解密 Key，
不直查本域表、不自行解密。companyDesignated 为企业自主设置，
管理员可标记在线或私有化企业模型，个人模型恒 false；
contextWindowTokens 存 params JSON 供聊天压缩预算收紧。
modelType 与 embeddingDimensions 存 params JSON，默认模型按
chat/embedding/reranker/asr 分开隔离，员工列表只下发 chat，
语义路由只取默认启用的企业 embedding，语音输入只取默认启用
且公司指定的企业 asr；管理员配置并设为默认即表示企业选用该服务，开发期可用在线模型、正式期可换私有部署。
"""

# asyncio：DNS 解析放线程池执行，不阻塞事件循环
import asyncio
# ipaddress：IP 字面量解析与公网/内网/元数据地址分类
import ipaddress
# logging：连通测试失败分类等内部记录，绝不记 Key 与完整地址凭据
import logging
# socket：域名解析取全部 A/AAAA 记录做 SSRF 检查
import socket
# time：连通测试耗时与限流窗口的单调时钟
import time
# uuid：不透明字符串 ID 生成
import uuid
# collections.deque：限流滑动窗口时间戳队列
from collections import deque
# datetime：UTC 时间计算，库表存 naive UTC
from datetime import datetime, timezone
# urllib.parse：模型服务地址解析与校验
from urllib.parse import urlparse

# httpx：连通测试向模型服务发最小对话请求
import httpx
# SQLAlchemy 查询构造与条件更新
from sqlalchemy import select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 统一业务异常
from app.core.errors import ApiError
# Fernet 加密与解密：模型 Key 入库加密、内部调用解密
from app.core.security import decrypt_secret, encrypt_secret
# 账号域数据层模型：用户、企业设置、审计复用，不重复映射
from app.modules.auth.models import AuditLog, EnterpriseSettings, User
# 本域数据层模型
from app.modules.models.models import ModelConfig, PersonalMemory, UserSettings
# 模型类型、默认隔离与连通测试纯逻辑
from app.modules.models.model_capabilities import (
    audio_transcriptions_url as _audio_transcriptions_url_pure,
    chat_completions_url as _chat_completions_url_pure,
    embedding_dimensions_from_params,
    embeddings_url as _embeddings_url_pure,
    model_test_request as _model_test_request_pure,
    model_test_response_ok as _model_test_response_ok_pure,
    model_type_from_params,
    models_list_url as _models_list_url_pure,
    same_type_models as _same_type_models_pure,
)
# 本域出入参模型
from app.modules.models.schemas import (
    AdminSettingsIn,
    AdminSettingsOut,
    ModelOut,
    ModelRequestIn,
    ModelTestResultOut,
    MemoryTextOut,
    MySettingsIn,
    MySettingsOut,
    PublicSettingsOut,
    UpdateAdminModelIn,
    UpdatePersonalModelIn,
)

# 本模块日志器
logger = logging.getLogger(__name__)

# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# 连通测试连接超时秒数，写死服务端不让请求无限挂
TEST_CONNECT_TIMEOUT_SECONDS = 5.0
# 连通测试总超时秒数，含连接、发送与读取响应
TEST_TOTAL_TIMEOUT_SECONDS = 15.0
# 连通测试限流：同一用户每分钟最多次数，防被当探活工具刷；
# 进程内滑动窗口实现，单进程部署口径，多进程部署时迁 Redis
TEST_RATE_LIMIT_PER_MINUTE = 10
# 连通测试限流窗口秒数
TEST_RATE_WINDOW_SECONDS = 60.0
# 个人记忆文本框字数上限，与契约 content maxLength 一致
MEMORY_MAX_LENGTH = 10000
# 云元数据等危险目标 IP：管理员可填内网也一律拦截，
# 防借服务端读云厂商实例元数据（含临时凭据）
BLOCKED_METADATA_IPS = {
    # AWS/GCP/Azure/腾讯云等通用实例元数据地址
    "169.254.169.254",
    # AWS ECS 任务元数据地址
    "169.254.170.2",
    # 阿里云实例元数据地址
    "100.100.100.200",
    # AWS IPv6 实例元数据地址
    "fd00:ec2::254",
}
# 云元数据危险主机名：解析结果再查一遍 IP，这里先按名字拦
BLOCKED_METADATA_HOSTNAMES = {"metadata.google.internal", "metadata.goog"}
# 个人模型禁用的内网域名后缀：这些后缀只在内网或 mDNS 里解析，
# 公网模型服务不会用；不依赖 DNS 解析结果先按名字拦，防解析
# 环境差异（搜索域、mDNS、尾随点变体）让内网名蒙混过关。
# 个人口径不分管理员与员工：管理员添加个人模型同样只许公网
# https，内网地址只许走企业模型（管理员维护）
BLOCKED_PERSONAL_HOST_SUFFIXES = (
    # 本机名后缀，如 foo.localhost 指向本机
    ".localhost",
    # mDNS 局域网名，如 nas.local
    ".local",
    # 常见内网搜索域后缀
    ".localdomain",
    # 常见内网后缀，含云厂商内网服务名
    ".internal",
    # 常见局域网后缀
    ".lan",
    # 常见家庭与局域网后缀
    ".home",
    # 家庭网络专用后缀
    ".home.arpa",
    # 常见企业内网后缀
    ".corp",
    # 企业内网后缀
    ".intranet",
)
# 个人模型显式拦截的非公网 IPv4 网段：IP 分类不只靠 is_global，
# 各 Python 版本特殊网段口径有差异（如共享地址段 is_private
# 为假），逐段写死兜底，任一命中即拒绝
BLOCKED_PERSONAL_IPV4_NETWORKS = (
    # 本网段：未指定与软件范围地址
    ipaddress.ip_network("0.0.0.0/8"),
    # 运营商级 NAT 共享地址段，不算公网
    ipaddress.ip_network("100.64.0.0/10"),
    # IETF 特殊用途网段
    ipaddress.ip_network("192.0.0.0/24"),
    # TEST-NET-1 文档示例网段
    ipaddress.ip_network("192.0.2.0/24"),
    # 基准测试网段
    ipaddress.ip_network("198.18.0.0/15"),
    # TEST-NET-2 文档示例网段
    ipaddress.ip_network("198.51.100.0/24"),
    # TEST-NET-3 文档示例网段
    ipaddress.ip_network("203.0.113.0/24"),
    # 保留网段，含广播地址
    ipaddress.ip_network("240.0.0.0/4"),
)
# 连通测试限流状态：用户 ID 到窗口内请求时间戳队列
_test_request_times: dict[str, deque[float]] = {}


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 mdl、mem、ust、est、aud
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
    返回值：带 +00:00 的 ISO 字符串，空值返回 None。
    """
    # 空值返回 None，供出参 updatedAt 等可空字段
    if value is None:
        return None
    # 补 UTC 时区标记后输出 ISO 格式
    return value.replace(tzinfo=timezone.utc).isoformat()


async def _audit(
    # 数据库会话
    session: AsyncSession,
    # 操作人用户 ID
    actor_user_id: str,
    # 操作类型，models. 前缀，如 models.company_create
    action: str,
    # 来源端标记
    platform: str,
    # 目标类型：model / memory / user_settings / enterprise_settings
    target_type: str,
    # 目标 ID
    target_id: str,
    # 操作 IP，可为空
    ip_address: str | None,
    # 操作详情字典，只记模型 id/名称、变更字段等，绝不记 Key
    # 明文密文与完整 baseUrl，可为空
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方与业务变更同一事务提交。

    入参：session 会话、actor_user_id 操作人、action 操作类型、
    platform 来源端、target_type/target_id 目标、ip_address 操作 IP、
    detail 关键变更详情（无 Key）。
    出参：无。
    """
    # 当前时间，审计各时间字段共用
    now = _now()
    # 组装审计记录并加入会话，来源端与 IP 一并落审计
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id or None,
            platform=platform,
            ip_address=ip_address,
            detail=detail,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )


def _supports_deep_thinking(
    # 模型配置行，params JSON 里存深度思考标记
    model: ModelConfig,
) -> bool:
    """读模型是否支持深度思考。

    入参：model 模型配置行。
    返回值：params.supportsDeepThinking 为真时 True，缺省 False。
    """
    # params 可能为空或历史数据形态不一，统一兜底为字典
    params = model.params if isinstance(model.params, dict) else {}
    # 只认布尔真值，缺键按契约默认不支持
    return params.get("supportsDeepThinking") is True


def model_type(
    # 模型配置行，params JSON 里存 modelType
    model: ModelConfig,
) -> str:
    """读模型类型，历史模型缺省 chat。

    入参：model 模型配置行。返回值：chat/embedding/reranker/asr。
    """
    # 复用纯逻辑统一口径
    return model_type_from_params(model.params)


def embedding_dimensions(
    # 模型配置行，params JSON 里存 embeddingDimensions
    model: ModelConfig,
) -> int | None:
    """读向量维度，未配置返回 None。

    入参：model 模型配置行。返回值：正整数维度或 None。
    """
    # 复用纯逻辑统一口径
    return embedding_dimensions_from_params(model.params)


def _same_type_models(
    # 企业模型行列表
    models: list[ModelConfig],
    # 目标类型 chat/embedding/reranker/asr
    target_type: str,
) -> list[ModelConfig]:
    """从模型列表筛同类型，默认隔离统一口径。

    入参：models 模型行、target_type 目标类型。
    返回值：同类型模型行，顺序保持查询顺序。
    """
    # 复用纯逻辑，MySQL/SQLite 行为一致
    return _same_type_models_pure(models, target_type)


def _context_window_tokens(
    # 模型配置行，params JSON 里存上下文窗口
    model: ModelConfig,
) -> int | None:
    """读模型可用上下文窗口 token 数。

    入参：model 模型配置行。
    返回值：params.contextWindowTokens 为不小于 1024 的整数时
    返回该值，未配置或形态不一返回 None，聊天按默认预算处理。
    """
    # params 可能为空或历史数据形态不一，统一兜底为字典
    params = model.params if isinstance(model.params, dict) else {}
    # 取原始窗口值
    value = params.get("contextWindowTokens")
    # 只认合法整数，布尔是 int 子类须排除
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1024:
        return value
    # 未配置或不合法按未填处理
    return None


def model_supports_deep_thinking(
    # 模型配置行
    model: ModelConfig,
) -> bool:
    """内部接口：读模型是否支持深度思考，供聊天域校验。

    入参：model 模型配置行。返回值：支持为 True，否则 False。
    """
    # 复用本域 params 读取口径
    return _supports_deep_thinking(model)


def model_context_window_tokens(
    # 模型配置行
    model: ModelConfig,
) -> int | None:
    """内部接口：读模型上下文窗口，供聊天域计算压缩预算。

    入参：model 模型配置行。返回值：窗口 token 数或 None。
    """
    # 复用本域 params 读取口径
    return _context_window_tokens(model)


def model_company_designated(
    # 模型配置行
    model: ModelConfig,
) -> bool:
    """内部接口：读公司指定标记，供聊天域判断数据边界。

    入参：model 模型配置行。
    返回值：企业模型且管理员已标记时 True；个人模型恒 False。
    说明：在线或私有化均由企业自主决定，本函数不按地址推断。
    """
    # 个人模型即使历史数据异常也不算公司指定
    return model.scope == "company" and bool(model.company_designated)


def model_chat_completions_url(
    # 已保存的模型服务地址
    base_url: str,
) -> str:
    """内部接口：拼 OpenAI 兼容对话地址，供聊天域生成调用。

    入参：base_url 模型服务地址。返回值：完整对话接口地址。
    """
    # 与连通测试共用同一拼接规则，避免测试通而生成拼错
    return _chat_completions_url(base_url)


async def validate_saved_model_base_url(
    # 已保存模型行，含 scope 与 base_url
    model: ModelConfig,
) -> str:
    """内部接口：生成调用前复检已保存模型地址，供聊天域使用。

    入参：model 已保存模型行。
    返回值：归一化服务地址。异常：地址不合规抛统一 Error，
    个人模型按公网 https 口径、企业模型按管理员口径复检，
    防保存后 DNS 指向变化绕过 SSRF 护栏。
    """
    # 个人模型严格口径，企业模型管理员口径
    return await _validate_base_url(
        model.base_url, personal=model.scope == "personal"
    )


def _to_model_out(
    # 模型配置行
    model: ModelConfig,
    # 是否下发 baseUrl：管理员看企业模型、本人看个人模型时 True，
    # 员工看企业模型时 False（字段省略不下发）
    include_base_url: bool,
) -> ModelOut:
    """把模型配置行转契约 Model 出参，永不带 Key 任何形态。

    入参：model 模型行、include_base_url 是否下发服务地址。
    返回值：ModelOut，platform 取创建来源端。
    """
    # 按契约字段组装，api_key_encrypted 不进出参
    return ModelOut(
        id=model.id,
        name=model.name,
        modelName=model.model_name,
        baseUrl=model.base_url if include_base_url else None,
        source=model.scope,
        isDefault=bool(model.is_default),
        enabled=bool(model.enabled),
        modelType=model_type(model),
        embeddingDimensions=embedding_dimensions(model),
        supportsDeepThinking=_supports_deep_thinking(model),
        companyDesignated=model_company_designated(model),
        contextWindowTokens=_context_window_tokens(model),
        platform=model.created_platform,
    )


def _bad_base_url(
    # 给用户看的人话说明
    message: str,
) -> ApiError:
    """构造 baseUrl 校验失败的 400 异常，details 指出字段。

    入参：message 人话说明。
    返回值：ApiError，调用方 raise。
    """
    # 统一 invalid_argument 错误码与 baseUrl 字段明细
    return ApiError(
        400, "invalid_argument", message,
        [{"field": "baseUrl", "message": message}],
    )


def _unwrap_ip(
    # 待分类的 IP 地址对象
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """剥掉 IPv6 封装形态，拿到真实目标 IPv4 再分类。

    入参：ip 解析出的 IP 对象。
    返回值：IPv4 映射/6to4/Teredo 封装时返回内层 IPv4，
    否则原样返回；防 ::ffff:127.0.0.1 这类写法绕过内网检查。
    """
    # 普通 IPv4 无封装，直接返回
    if isinstance(ip, ipaddress.IPv4Address):
        return ip
    # IPv4 映射地址 ::ffff:a.b.c.d 取内层 IPv4
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    # 6to4 地址 2002::/16 取内层 IPv4
    if ip.sixtofour is not None:
        return ip.sixtofour
    # Teredo 地址 2001::/32 取服务器 IPv4
    if ip.teredo is not None:
        return ip.teredo[0]
    # 普通 IPv6 原样返回
    return ip


def _normalize_hostname(
    # urlparse 解析出的主机名，可带大小写、尾随点、IPv6 作用域
    hostname: str,
) -> str:
    """归一化主机名供名字层校验，防写法变体绕过拦截。

    入参：hostname 原始主机名。
    返回值：小写、剥掉 IPv6 作用域后缀与全部尾随点的主机名；
    localhost. 与 localhost 归一为同一名字同等拦截。
    """
    # 统一小写去空格，urlparse 已小写这里再兜底一次
    value = hostname.strip().lower()
    # IPv6 作用域后缀 %eth0（URL 里写作 %25eth0）不参与分类，先剥掉
    value = value.split("%")[0]
    # 尾随点是同一主机的合法写法，剥掉后按同一名字校验
    return value.rstrip(".")


def _parse_ip_literal(
    # 待判断的主机名，可带尾随点或 IPv6 作用域
    hostname: str,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """判断主机名是否为标准 IP 字面量。

    入参：hostname 主机名。
    返回值：标准 IPv4/IPv6 字面量（含尾随点写法）返回 IP 对象，
    域名与非标准 IP 写法返回 None 交名字层与 DNS 层处理。
    """
    try:
        # 归一化后按标准 IP 解析，192.168.1.1. 与 192.168.1.1 同判
        return ipaddress.ip_address(_normalize_hostname(hostname))
    except ValueError:
        # 不是标准 IP 字面量
        return None


def _is_numeric_label(
    # 主机名按点拆出的一段标签
    label: str,
) -> bool:
    """判断域名标签是否为纯数字或十六进制写法。

    入参：label 单段标签。
    返回值：十进制数字或 0x 开头十六进制返回 True。
    说明：全标签皆数字的主机名是非标准 IP 写法（整数、八进制、
    少段等），ipaddress 不认但系统解析可能认，须单独拦截。
    """
    # 十进制数字标签，如 192、0300、3232235777
    if label.isdigit():
        return True
    # 十六进制标签，如 0xc0；至少一位十六进制数字才算
    if label.startswith("0x") and len(label) > 2:
        return all(char in "0123456789abcdef" for char in label[2:])
    # 普通域名标签
    return False


def _check_personal_hostname(
    # urlparse 解析出的主机名
    hostname: str,
) -> None:
    """个人模型主机名名字层校验，DNS 解析之前先拦内网名。

    入参：hostname 主机名。
    出参：无，放行时静默返回；IP 字面量不在此拦，交 IP 分类。
    异常：本机名、内网后缀、单标签主机名、非标准 IP 写法抛 400。
    说明：不分管理员与员工，个人模型一律只许公网 https；
    名字层与解析后 IP 层双拦，不依赖部署环境 DNS 是否解析内网名。
    """
    # 归一化后校验，大小写与尾随点变体同等拦截
    normalized = _normalize_hostname(hostname)
    # 标准 IP 字面量交 IP 分类逐项判断，名字层不拦
    if _parse_ip_literal(normalized) is not None:
        return
    # 个人口径统一拒绝提示，不透传拦截细节
    message = "个人模型只许填写公网 https 地址，本机与内网地址不能使用"
    # localhost 本机名一律拒绝，含尾随点变体（归一化后同名）
    if normalized == "localhost":
        raise _bad_base_url(message)
    # 内网域名后缀拒绝，如 foo.local、db.internal、nas.lan
    if normalized.endswith(BLOCKED_PERSONAL_HOST_SUFFIXES):
        raise _bad_base_url(message)
    # 按点拆标签，查单标签与空标签
    labels = normalized.split(".")
    # 单标签主机名（无点）只可能靠内网搜索域或 mDNS 解析，
    # 公网域名必带点，一律拒绝，如 intranet、ollama
    if len(labels) == 1:
        raise _bad_base_url(message)
    # 空标签（前导点、连续点）不是合法公网域名，拒绝
    if any(not label for label in labels):
        raise _bad_base_url(message)
    # 全标签皆数字或十六进制是非标准 IP 写法（整数、八进制、
    # 少段、十六进制），系统解析可能还原成内网 IP，一律拒绝
    if all(_is_numeric_label(label) for label in labels):
        raise _bad_base_url(message)


def _in_blocked_personal_networks(
    # 已剥封装形态的真实目标 IP
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """判断 IPv4 是否落在显式拦截的非公网网段内。

    入参：ip 目标 IP。
    返回值：命中共享地址、文档示例等写死网段返回 True；
    IPv6 不查本表，靠分类属性与 is_global 兜底。
    """
    # 显式网段表只含 IPv4，IPv6 直接放行本项
    if not isinstance(ip, ipaddress.IPv4Address):
        return False
    # 任一网段命中即非公网
    return any(ip in network for network in BLOCKED_PERSONAL_IPV4_NETWORKS)


def _ip_block_message(
    # 解析出的目标 IP 对象
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    # 是否个人模型校验：True 只许公网，False 管理员口径可内网
    personal: bool,
) -> str | None:
    """判断目标 IP 是否被 SSRF 护栏拦截。

    入参：ip 目标 IP、personal 是否个人模型口径。
    返回值：拦截时返回人话原因，允许时返回 None。
    规则：云元数据地址两类模型都拦；个人模型只许公网 IP；
    管理员可内网与回环（私有化本地模型需要），但链路本地、
    组播、未指定、保留地址仍拦。
    """
    # 先剥封装形态再分类，防映射写法绕过
    real_ip = _unwrap_ip(ip)
    # 云元数据地址一律拦截，含临时凭据风险
    if str(real_ip) in BLOCKED_METADATA_IPS:
        return "该地址是云服务器元数据地址，出于安全不能使用"
    # 个人模型只许公网：显式分类逐项拦，不只靠 is_global
    # （共享地址段等特殊网段各版本口径不一，写死网段表兜底）
    if personal:
        if (
            # 私有网段，如 10/8、172.16/12、192.168/16、fc00::/7
            real_ip.is_private
            # 回环地址，如 127.0.0.0/8、::1
            or real_ip.is_loopback
            # 链路本地，如 169.254/16、fe80::/10
            or real_ip.is_link_local
            # 组播地址
            or real_ip.is_multicast
            # 保留地址
            or real_ip.is_reserved
            # 未指定地址 0.0.0.0、::
            or real_ip.is_unspecified
            # 共享地址 100.64/10 等显式写死的非公网网段
            or _in_blocked_personal_networks(real_ip)
            # 其余非全局可达地址兜底
            or not real_ip.is_global
        ):
            return "个人模型只许填写公网 https 地址，内网与本机地址不能使用"
        # 公网地址放行
        return None
    # 管理员口径：链路本地（含元数据网段）拦截
    if real_ip.is_link_local:
        return "该地址是链路本地地址，出于安全不能使用"
    # 组播、未指定（0.0.0.0/::）、保留地址不是模型服务，拦截
    if real_ip.is_multicast or real_ip.is_unspecified or real_ip.is_reserved:
        return "该地址不是可用的模型服务地址"
    # 内网、回环、公网地址管理员均可填（私有化部署需要）
    return None


async def _resolve_host_ips(
    # 待解析主机名或 IP 字面量
    hostname: str,
    # 目标端口，解析时带上取对应记录
    port: int,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """解析主机名拿到全部目标 IP，供 SSRF 检查。

    入参：hostname 主机名、port 端口。
    返回值：去重后的 IP 对象列表，含 A 与 AAAA 全部记录，
    任一记录落入拦截范围即整体拒绝，防域名多记录绕过。
    异常：解析失败或无记录抛 400，保存与测试同口径。
    """
    # 标准 IP 字面量直接分类，不走 DNS；尾随点写法同判，
    # 防 192.168.1.1. 这类变体绕过字面量检查
    literal_ip = _parse_ip_literal(hostname)
    if literal_ip is not None:
        return [literal_ip]
    try:
        # getaddrinfo 是阻塞调用，放线程池不堵事件循环
        infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, port, 0, socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError):
        # 解析不了的地址保存了也调不通，明确拒绝并提示检查
        raise _bad_base_url("模型服务地址无法解析，请检查地址是否正确") from None
    # 收集全部记录的 IP 并去重，IPv6 作用域后缀 %eth0 先剥掉
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[str] = set()
    for info in infos:
        # sockaddr 首元素即 IP 文本
        ip_text = str(info[4][0]).split("%")[0]
        # 去重后转 IP 对象，解析不出的记录跳过不误杀
        if ip_text in seen:
            continue
        seen.add(ip_text)
        try:
            ips.append(ipaddress.ip_address(ip_text))
        except ValueError:
            continue
    # 一条可用记录都没有视为地址不正确
    if not ips:
        raise _bad_base_url("模型服务地址无法解析，请检查地址是否正确")
    # 返回全部目标 IP 供逐个分类
    return ips


async def _validate_base_url(
    # 客户端提交的模型服务地址
    base_url: str,
    # 是否个人模型口径：True 只许公网 https，False 管理员可内网
    personal: bool,
) -> str:
    """校验模型服务地址并返回归一化地址，保存与测试共用同一口径。

    入参：base_url 原始地址、personal 是否个人模型。
    返回值：去尾斜杠的归一化地址。
    异常：协议、形态或 SSRF 校验不通过抛 400，details 指 baseUrl。
    说明：域名先解析再逐个 IP 分类，防域名指向内网绕过；
    解析与实际连接之间仍有 DNS 重绑定时间窗，连接时不跟随
    跳转、不走环境代理，进一步收窄绕过面。
    """
    # 解析地址各段
    parsed = urlparse(base_url.strip())
    # 只允许 http/https，file、gopher 等协议一律拒绝
    if parsed.scheme not in ("http", "https"):
        raise _bad_base_url("模型服务地址只支持 http 或 https 开头")
    # 个人模型只许 https，防 Key 明文传输与探内网
    if personal and parsed.scheme != "https":
        raise _bad_base_url("个人模型只许填写公网 https 地址")
    # 必须有主机名
    hostname = parsed.hostname
    if not hostname:
        raise _bad_base_url("模型服务地址缺少主机名，请检查地址是否正确")
    # 地址里不许带账号密码，防凭据进库进日志与混淆真实主机
    if parsed.username or parsed.password:
        raise _bad_base_url("模型服务地址不能包含账号密码")
    # 不许带查询串与片段，OpenAI 兼容地址不需要，防参数注入
    if parsed.query or parsed.fragment:
        raise _bad_base_url("模型服务地址不能包含查询参数")
    try:
        # 端口越界或非数字时 urlparse 在此抛错
        port = parsed.port
    except ValueError:
        raise _bad_base_url("模型服务地址端口不正确") from None
    # 云元数据主机名按名字先拦，不等解析；归一化后比对，
    # 尾随点变体 metadata.google.internal. 同等拦截
    if _normalize_hostname(hostname) in BLOCKED_METADATA_HOSTNAMES:
        raise _bad_base_url("该地址是云服务器元数据地址，出于安全不能使用")
    # 个人模型名字层先拦本机名、内网后缀、单标签与非标准 IP
    # 写法，不分管理员员工；企业口径不变，管理员可填内网
    if personal:
        _check_personal_hostname(hostname)
    # 解析全部目标 IP 逐个分类，任一被拦整体拒绝
    effective_port = port or (443 if parsed.scheme == "https" else 80)
    for ip in await _resolve_host_ips(hostname, effective_port):
        # 取该 IP 的拦截原因
        block_message = _ip_block_message(ip, personal)
        # 有拦截原因即拒绝，说明不透传解析细节
        if block_message:
            raise _bad_base_url(block_message)
    # 归一化：去尾斜杠，路径保持用户填写的 /v1 等前缀
    return base_url.strip().rstrip("/")


def _chat_completions_url(
    # 已校验归一化的模型服务地址
    base_url: str,
) -> str:
    """拼 OpenAI 兼容对话接口地址。

    入参：base_url 归一化服务地址。返回值：完整对话地址。
    """
    # 复用纯逻辑拼接规则
    return _chat_completions_url_pure(base_url)


def _embeddings_url(
    # 已校验归一化的模型服务地址
    base_url: str,
) -> str:
    """拼 OpenAI 兼容向量接口地址。

    入参：base_url 归一化服务地址。返回值：完整 embeddings 地址。
    """
    # 复用纯逻辑拼接规则
    return _embeddings_url_pure(base_url)


def model_embeddings_url(
    # 已保存的模型服务地址
    base_url: str,
) -> str:
    """内部接口：拼向量地址，供语义路由与知识检索调用。

    入参：base_url 模型服务地址。返回值：完整 embeddings 地址。
    """
    # 与连通测试共用拼接规则
    return _embeddings_url(base_url)


def model_audio_transcriptions_url(
    # 已保存的模型服务地址
    base_url: str,
) -> str:
    """内部接口：拼语音转写地址，供聊天域语音转发调用。

    入参：base_url 模型服务地址，如 http://10.66.0.2:8330/v1。
    返回值：完整转写接口地址。
    """
    # 与连通测试共用拼接规则
    return _audio_transcriptions_url_pure(base_url)


def _model_test_request(
    # 连通测试入参，含 modelType 与 embeddingDimensions
    body: ModelRequestIn,
    # 已校验归一化服务地址
    base_url: str,
) -> tuple[str, dict]:
    """组装按模型类型区分的连通测试请求。

    入参：body 模型配置、base_url 服务地址。
    返回值：(完整接口地址, 请求体)。
    """
    # 复用纯逻辑请求形态
    return _model_test_request_pure(
        body.modelType, body.modelName, base_url, body.embeddingDimensions
    )


def _model_test_response_ok(
    # 供应商 JSON 响应，形态未知
    data: object,
    # 模型类型 chat/embedding
    target_type: str,
    # 配置向量维度，未配置为 None，只本地校验返回长度
    dimensions: int | None = None,
) -> bool:
    """判断连通测试响应是否符合 OpenAI 兼容形态。

    入参：data 响应、target_type 类型、dimensions 配置维度。
    返回值：形态正确且维度一致为 True。
    """
    # 复用纯逻辑响应校验，维度只本地校验不传供应商
    return _model_test_response_ok_pure(data, target_type, dimensions)


def _check_test_rate_limit(
    # 发起连通测试的用户 ID
    user_id: str,
) -> None:
    """连通测试限流：同一用户每分钟次数上限，防探活刷接口。

    入参：user_id 用户 ID。
    出参：无，未超限时记一次并返回。
    异常：超限抛 429 统一 Error。
    """
    # 当前单调时钟，窗口滑动按它算
    now = time.monotonic()
    # 取该用户窗口队列，无则新建
    queue = _test_request_times.setdefault(user_id, deque())
    # 滑出窗口的旧时间戳逐个弹出
    while queue and now - queue[0] >= TEST_RATE_WINDOW_SECONDS:
        queue.popleft()
    # 窗口内已达上限拒绝，本次不计入
    if len(queue) >= TEST_RATE_LIMIT_PER_MINUTE:
        raise ApiError(429, "rate_limited", "连通测试太频繁，请稍后再试")
    # 记入本次请求时间
    queue.append(now)


async def test_model_connection(
    # 发起测试的用户，管理员或员工本人
    user: User,
    # 提交的模型配置：名称、模型名、地址、Key、深度思考
    body: ModelRequestIn,
    # 是否个人模型口径：True 只许公网 https，False 管理员可内网
    personal: bool,
) -> ModelTestResultOut:
    """测试模型连通性：最小对话请求验证地址、Key、模型名，不落库。

    入参：user 发起人、body 提交的配置、personal 是否个人口径。
    返回值：ModelTestResultOut，ok 与耗时或归类后的人话失败原因；
    服务商原始响应不透传，可能含敏感信息。
    异常：地址校验不通过 400，测试太频繁 429。
    """
    # 个人模型只许 chat，embedding/reranker/asr 只能由管理员配置企业模型
    if personal and body.modelType != "chat":
        raise ApiError(
            400, "invalid_argument", "个人模型只支持对话模型",
            [{"field": "modelType", "message": "个人模型只支持 chat"}],
        )
    # 先限流再校验地址，防借校验结果当探活预言机刷接口
    _check_test_rate_limit(user.id)
    # 地址校验与保存同口径，含 DNS 解析后 IP 检查
    base_url = await _validate_base_url(body.baseUrl, personal)
    # 按模型类型组装最小测试请求与接口地址
    test_url, payload = _model_test_request(body, base_url)
    # 请求头：JSON 固定；有 Key 带 Bearer 鉴权，无 Key 不带
    headers = {"Content-Type": "application/json"}
    api_key = (body.apiKey or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 超时写死：连接 5 秒、总 15 秒，不让请求无限挂
    timeout = httpx.Timeout(
        TEST_TOTAL_TIMEOUT_SECONDS, connect=TEST_CONNECT_TIMEOUT_SECONDS
    )
    # 计时起点，成功时报往返耗时
    started = time.monotonic()
    try:
        # 不跟随跳转防跳内网，不读环境代理防绕过 SSRF 检查
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            if body.modelType == "asr":
                # 语音模型连通测试查模型列表核对模型名：不触发权重
                # 懒加载（首次转写加载可能超测试超时），真实转写
                # 质量靠部署后真实录音验收，不拿静音冒充识别通过
                response = await client.get(
                    _models_list_url_pure(base_url), headers=headers
                )
            else:
                # 发最小请求，响应体只在本函数内分类不外传
                response = await client.post(
                    test_url, json=payload, headers=headers
                )
    except httpx.TimeoutException:
        # 连接或读取超时，归类提示查地址与网络
        return ModelTestResultOut(
            ok=False, message="连接超时，请检查模型服务地址与网络"
        )
    except httpx.ConnectError:
        # 连不上：地址错、端口未开、TLS 失败等统一归类
        return ModelTestResultOut(
            ok=False, message="地址不可达，请检查模型服务地址与端口"
        )
    except httpx.HTTPError:
        # 其余传输层错误统一归类，不透传原始异常细节
        return ModelTestResultOut(ok=False, message="连接失败，请检查模型服务地址")
    # 往返耗时毫秒，成功时下发
    latency_ms = int((time.monotonic() - started) * 1000)
    # 状态码归类人话，原始响应体一律不透传
    status = response.status_code
    if status == 200:
        # 200 还要看是不是 OpenAI 兼容形态：有 choices 才算真通，
        # 个别服务 200 带 error 字段同样算失败
        try:
            data = response.json()
        except ValueError:
            data = None
        # 语音模型：模型列表里须有登记的模型名才算真通
        if body.modelType == "asr":
            # 列表条目 id 集合，形态不对按空集合处理
            items = data.get("data") if isinstance(data, dict) else None
            model_ids = {
                item.get("id") for item in items
                if isinstance(item, dict)
            } if isinstance(items, list) else set()
            if body.modelName in model_ids:
                return ModelTestResultOut(
                    ok=True, latencyMs=latency_ms, message="连接成功"
                )
            return ModelTestResultOut(
                ok=False,
                message="服务可达但模型名不在模型列表中，请检查模型名",
            )
        # 按模型类型校验 OpenAI 兼容响应形态
        if _model_test_response_ok(
            data, body.modelType, body.embeddingDimensions
        ):
            return ModelTestResultOut(
                ok=True, latencyMs=latency_ms, message="连接成功"
            )
        # 200 但形态不对，多半地址填错或不是 OpenAI 兼容接口
        return ModelTestResultOut(
            ok=False, message="服务返回内容异常，可能不是 OpenAI 兼容接口"
        )
    if status in (401, 403):
        # 鉴权失败：Key 无效、过期或无该模型权限
        return ModelTestResultOut(ok=False, message="Key 无效或没有使用该模型的权限")
    if status == 404:
        # 路径或模型名不存在
        return ModelTestResultOut(
            ok=False, message="地址或模型名不存在，请检查服务地址与模型名"
        )
    if status in (400, 422):
        # 请求被拒：模型名不对或参数不兼容，不透传服务商细节
        return ModelTestResultOut(
            ok=False, message="请求被服务拒绝，请检查模型名是否正确"
        )
    if status == 429:
        # 服务商限流或额度不足
        return ModelTestResultOut(
            ok=False, message="模型服务限流或额度不足，请稍后再试"
        )
    if 300 <= status < 400:
        # 不跟随跳转，提示填最终地址，防跳转绕过地址校验
        return ModelTestResultOut(
            ok=False, message="模型服务地址发生跳转，请填写最终地址"
        )
    # 其余状态码（含 5xx）统一归类，只带状态码不带响应体
    logger.info("模型连通测试失败 status=%s personal=%s", status, personal)
    return ModelTestResultOut(
        ok=False, message=f"模型服务返回异常（HTTP {status}）"
    )


async def _get_enterprise_settings_row(
    # 数据库会话
    session: AsyncSession,
) -> EnterpriseSettings | None:
    """查企业设置行，单企业一行，无记录返回 None。

    入参：session 会话。
    返回值：最早创建的未删除企业设置行，或 None；
    无唯一键靠业务层保证只建一行，账号域读自注册开关同口径。
    """
    # 按创建时间取首行，与账号域现有读法一致
    result = await session.execute(
        select(EnterpriseSettings)
        .where(EnterpriseSettings.deleted_at.is_(None))
        .order_by(EnterpriseSettings.created_at.asc(), EnterpriseSettings.id.asc())
        .limit(1)
    )
    # 首行或 None
    return result.scalar_one_or_none()


async def _allow_personal_models(
    # 数据库会话
    session: AsyncSession,
) -> bool:
    """读企业个人模型开关，无设置记录默认开。

    入参：session 会话。
    返回值：True 允许个人模型，False 已关闭。
    """
    # 查企业设置行
    row = await _get_enterprise_settings_row(session)
    # 无记录按契约默认开，有记录按 allow_personal_model 列
    return True if row is None else bool(row.allow_personal_model)


async def _ensure_name_available(
    # 数据库会话
    session: AsyncSession,
    # 范围：company 企业模型之间 / personal 同一员工个人模型之间
    scope: str,
    # 个人模型所有者 ID，企业模型传 None
    owner_user_id: str | None,
    # 待用展示名称，已去空格
    name: str,
    # 修改时排除自身模型 ID，新建传 None
    exclude_model_id: str | None,
) -> None:
    """校验模型名称同范围内不重名，聊天下拉靠名称展示须可区分。

    入参：session 会话、scope 范围、owner_user_id 所有者、
    name 名称、exclude_model_id 排除自身。
    出参：无，可用时静默返回。
    异常：同范围已有未删除同名模型抛 409。
    """
    # 同范围未删除模型里查同名
    stmt = select(ModelConfig.id).where(
        ModelConfig.scope == scope,
        ModelConfig.deleted_at.is_(None),
        ModelConfig.name == name,
    )
    # 个人模型只在本人范围内判重名
    if scope == "personal":
        stmt = stmt.where(ModelConfig.owner_user_id == owner_user_id)
    # 修改时排除自身，改回原名不算重名
    if exclude_model_id:
        stmt = stmt.where(ModelConfig.id != exclude_model_id)
    # 查到任一同名即冲突
    existing = (await session.execute(stmt.limit(1))).scalar_one_or_none()
    if existing is not None:
        # 企业与个人提示语区分范围
        scope_text = "企业模型" if scope == "company" else "个人模型"
        raise ApiError(409, "conflict", f"{scope_text}名称已存在，请换一个名称")


async def _get_company_model(
    # 数据库会话
    session: AsyncSession,
    # 模型标识
    model_id: str,
) -> ModelConfig:
    """按 ID 取未删除企业模型，不存在抛 404。

    入参：session 会话、model_id 模型标识。
    返回值：企业模型配置行。
    异常：不存在、已删除或是个人模型均 404，不暴露个人模型存在。
    """
    # 只查企业范围未删除行
    result = await session.execute(
        select(ModelConfig).where(
            ModelConfig.id == model_id,
            ModelConfig.scope == "company",
            ModelConfig.deleted_at.is_(None),
        )
    )
    # 取行判空
    model = result.scalar_one_or_none()
    if model is None:
        raise ApiError(404, "not_found", "模型不存在")
    # 返回企业模型行
    return model


async def _get_personal_model(
    # 数据库会话
    session: AsyncSession,
    # 本人用户 ID
    user_id: str,
    # 模型标识
    model_id: str,
) -> ModelConfig:
    """按 ID 取本人未删除个人模型，非本人或不存在一律 404。

    入参：session 会话、user_id 本人 ID、model_id 模型标识。
    返回值：个人模型配置行。
    异常：不存在、已删除、是企业模型或是他人的均 404 同响应。
    """
    # 只查本人个人范围未删除行
    result = await session.execute(
        select(ModelConfig).where(
            ModelConfig.id == model_id,
            ModelConfig.scope == "personal",
            ModelConfig.owner_user_id == user_id,
            ModelConfig.deleted_at.is_(None),
        )
    )
    # 取行判空，非本人与不存在同响应不暴露他人数据
    model = result.scalar_one_or_none()
    if model is None:
        raise ApiError(404, "not_found", "模型不存在")
    # 返回个人模型行
    return model


def _encrypt_api_key(
    # 客户端提交的 Key，可为空表示无 Key
    api_key: str | None,
) -> str | None:
    """把提交的 Key 转入库形态：有 Key 加密，无 Key 存空。

    入参：api_key 原始 Key，可为 None 或空字符串。
    返回值：v1: 前缀 Fernet 密文，或 None 表示无 Key 本地模型。
    """
    # 去首尾空格后判空，空字符串等同无 Key
    plain = (api_key or "").strip()
    # 无 Key 存空不加密空值，有 Key Fernet 加密
    return encrypt_secret(plain) if plain else None


async def list_models(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
) -> list[ModelOut]:
    """我可用的模型列表：启用企业模型加我的个人模型，默认排第一。

    入参：session 会话、user 当前用户。
    返回值：ModelOut 列表；企业模型不下发 baseUrl，个人模型带
    本人 baseUrl；企业个人模型开关关闭时不下发个人模型。
    """
    # 启用企业模型：默认第一，其余按创建时间
    company_result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(
            ModelConfig.is_default.desc(),
            ModelConfig.created_at.asc(),
            ModelConfig.id.asc(),
        )
    )
    # 企业模型出参不带 baseUrl，管理员调本接口同口径
    # 员工模型选择器只下发 chat，embedding 是系统能力不供员工选
    items = [
        _to_model_out(model, include_base_url=False)
        for model in _same_type_models(list(company_result.scalars().all()), "chat")
    ]
    # 个人模型开关开时才下发本人个人模型，关后已有个人模型停用下发
    if await _allow_personal_models(session):
        personal_result = await session.execute(
            select(ModelConfig)
            .where(
                ModelConfig.scope == "personal",
                ModelConfig.owner_user_id == user.id,
                ModelConfig.deleted_at.is_(None),
            )
            .order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
        )
        # 个人模型带本人 baseUrl 供编辑回填，Key 永不下发
        items.extend(
            _to_model_out(model, include_base_url=True)
            for model in _same_type_models(
                list(personal_result.scalars().all()), "chat"
            )
        )
    # 企业默认已在最前，个人模型接在其后
    return items


async def list_admin_models(
    # 数据库会话
    session: AsyncSession,
) -> list[ModelOut]:
    """企业模型全量列表（管理员），含停用项带 baseUrl，默认排第一。

    入参：session 会话。
    返回值：ModelOut 列表，供管理页编辑与重新启用，Key 不回显。
    """
    # 企业模型全量未删除行，默认第一其余按创建时间
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(
            ModelConfig.is_default.desc(),
            ModelConfig.created_at.asc(),
            ModelConfig.id.asc(),
        )
    )
    # 管理员列表带 baseUrl
    return [
        _to_model_out(model, include_base_url=True)
        for model in result.scalars().all()
    ]


async def create_company_model(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 添加模型入参
    body: ModelRequestIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> ModelOut:
    """添加企业模型（管理员），第一个企业模型自动设为默认。

    入参：session 会话、admin 管理员、body 模型配置、
    platform 来源端、ip_address 操作 IP。
    返回值：201 语义的 ModelOut，带 baseUrl 不带 Key。
    异常：地址校验不通过 400，同名 409。
    """
    # 归一化来源端落库与审计
    platform_value = _normalize_platform(platform)
    # 地址校验管理员口径：可内网，云元数据等危险目标仍拦截
    base_url = await _validate_base_url(body.baseUrl, personal=False)
    # 企业模型之间不许重名
    await _ensure_name_available(session, "company", None, body.name, None)
    # 是否同类型第一个企业模型：chat 与 embedding 默认互不影响
    existing_result = await session.execute(
        select(ModelConfig).where(
            ModelConfig.scope == "company",
            ModelConfig.deleted_at.is_(None),
        )
    )
    # 首个同类型自动默认，后续添加不抢默认由管理员手动设
    is_first = not _same_type_models(
        list(existing_result.scalars().all()), body.modelType
    )
    # 当前时间，各时间字段共用
    now = _now()
    # 组装企业模型行：协议恒 openai，深度思考存 params JSON
    model = ModelConfig(
        id=_new_id("mdl"),
        name=body.name,
        provider="openai",
        model_name=body.modelName,
        base_url=base_url,
        api_key_encrypted=_encrypt_api_key(body.apiKey),
        scope="company",
        owner_user_id=None,
        is_default=1 if is_first else 0,
        enabled=1,
        # 企业自主设置：管理员可标记在线或私有化模型，默认未指定
        company_designated=1 if body.companyDesignated else 0,
        params={
            "modelType": body.modelType,
            **(
                {"embeddingDimensions": body.embeddingDimensions}
                if body.embeddingDimensions is not None
                else {}
            ),
            "supportsDeepThinking": body.supportsDeepThinking,
            # 未填窗口时不写键，出参省略、聊天用默认预算
            **(
                {"contextWindowTokens": body.contextWindowTokens}
                if body.contextWindowTokens is not None
                else {}
            ),
        },
        created_at=now,
        updated_at=now,
        created_platform=platform_value,
        updated_platform=platform_value,
    )
    # 加入会话待提交
    session.add(model)
    # 审计只记模型名称、是否自动默认与公司指定标记，不记 Key 与完整地址
    await _audit(
        session, admin.id, "models.company_create", platform_value,
        "model", model.id, ip_address,
        {
            "name": model.name,
            "isDefault": bool(model.is_default),
            "modelType": body.modelType,
            "companyDesignated": bool(model.company_designated),
        },
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回带 baseUrl 的出参
    return _to_model_out(model, include_base_url=True)


async def _apply_model_patch(
    # 数据库会话，重名与地址校验要用
    session: AsyncSession,
    # 待修改模型行
    model: ModelConfig,
    # 修改入参，企业与个人结构同名字段
    body: UpdateAdminModelIn | UpdatePersonalModelIn,
    # 是否个人模型口径，决定地址校验规则
    personal: bool,
) -> list[str]:
    """把修改入参应用到模型行，只改传了的字段。

    入参：session 会话、model 模型行、body 修改入参、
    personal 是否个人口径。
    返回值：本次传了的字段名列表，供审计 changedFields，
    只记字段名不记 Key 与地址值。
    异常：重名 409，地址校验不通过 400。
    规则：apiKey 没传不改、传空字符串或 null 清除、传非空整体更换；
    其余字段传 null 按没传处理。
    """
    # 本次实际传了的字段集合，区分没传与传空字符串
    fields = body.model_fields_set
    # 审计用变更字段名列表
    changed: list[str] = []
    # 改名称：先判同范围重名（排除自身）再赋值
    if "name" in fields and body.name is not None:
        await _ensure_name_available(
            session, model.scope, model.owner_user_id, body.name, model.id
        )
        model.name = body.name
        changed.append("name")
    # 改服务商真实模型名
    if "modelName" in fields and body.modelName is not None:
        model.model_name = body.modelName
        changed.append("modelName")
    # 改服务地址：与保存同口径校验后存归一化地址
    if "baseUrl" in fields and body.baseUrl is not None:
        model.base_url = await _validate_base_url(body.baseUrl, personal)
        changed.append("baseUrl")
    # 改 Key：传了才动，空串清除为无 Key，非空加密整体更换
    if "apiKey" in fields:
        model.api_key_encrypted = _encrypt_api_key(body.apiKey)
        changed.append("apiKey")
    # 改模型类型与向量维度：只有企业模型入参有此字段，个人恒 chat
    if not personal and "modelType" in fields and getattr(body, "modelType", None):
        params = dict(model.params) if isinstance(model.params, dict) else {}
        params["modelType"] = body.modelType
        model.params = params
        changed.append("modelType")
    if (
        not personal
        and "embeddingDimensions" in fields
        and getattr(body, "embeddingDimensions", None) is not None
    ):
        params = dict(model.params) if isinstance(model.params, dict) else {}
        params["embeddingDimensions"] = body.embeddingDimensions
        model.params = params
        changed.append("embeddingDimensions")
    # 改深度思考：合并进 params JSON，不动其余键
    if "supportsDeepThinking" in fields and body.supportsDeepThinking is not None:
        params = dict(model.params) if isinstance(model.params, dict) else {}
        params["supportsDeepThinking"] = body.supportsDeepThinking
        model.params = params
        changed.append("supportsDeepThinking")
    # 改上下文窗口：合并进 params JSON，未传保持不变
    if (
        "contextWindowTokens" in fields
        and body.contextWindowTokens is not None
    ):
        params = dict(model.params) if isinstance(model.params, dict) else {}
        params["contextWindowTokens"] = body.contextWindowTokens
        model.params = params
        changed.append("contextWindowTokens")
    # 改公司指定标记：只有企业模型修改入参有此字段，个人入参无此字段
    if (
        not personal
        and "companyDesignated" in fields
        and getattr(body, "companyDesignated", None) is not None
    ):
        # 企业自主设置，在线或私有化均由管理员决定
        model.company_designated = 1 if body.companyDesignated else 0
        changed.append("companyDesignated")
    # 返回变更字段名供审计
    return changed


async def update_company_model(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 模型标识
    model_id: str,
    # 修改入参，未传字段不改
    body: UpdateAdminModelIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> ModelOut:
    """修改企业模型（管理员），停用默认时自动顺延新默认。

    入参：session 会话、admin 管理员、model_id 模型标识、
    body 修改入参、platform 来源端、ip_address 操作 IP。
    返回值：修改后的 ModelOut，带 baseUrl 不带 Key。
    异常：不存在 404，重名 409，地址校验不通过 400。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 取企业模型，不存在 404
    model = await _get_company_model(session, model_id)
    # 修改前类型与默认标记，改类型时维护两类默认隔离
    old_model_type = model_type(model)
    was_default = bool(model.is_default)
    # 应用通用字段修改并收集变更字段名
    changed = await _apply_model_patch(session, model, body, personal=False)
    # 改类型后：旧类型默认顺延，新类型无默认且本模型启用时自动默认
    if "modelType" in changed and model_type(model) != old_model_type:
        # 查全部企业模型供同类型默认判定
        all_result = await session.execute(
            select(ModelConfig).where(
                ModelConfig.scope == "company",
                ModelConfig.deleted_at.is_(None),
            ).order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
        )
        all_models = list(all_result.scalars().all())
        # 本模型先摘默认，避免两类同时占默认
        model.is_default = 0
        # 旧类型原默认被移走时顺延最早启用旧类型模型
        if was_default:
            old_successor = next(
                (
                    item for item in _same_type_models(all_models, old_model_type)
                    if item.id != model.id and item.enabled
                ),
                None,
            )
            if old_successor is not None:
                old_successor.is_default = 1
                old_successor.updated_at = _now()
                old_successor.updated_platform = platform_value
        # 新类型尚无默认且本模型启用时，本模型成为新类型默认
        new_has_default = any(
            item.is_default
            for item in _same_type_models(all_models, model_type(model))
            if item.id != model.id
        )
        if model.enabled and not new_has_default:
            model.is_default = 1
    # 当前时间，顺延默认与本行更新共用
    now = _now()
    # 启用状态单独处理：停用默认模型要顺延
    if "enabled" in body.model_fields_set and body.enabled is not None:
        # 新启用状态落列
        model.enabled = 1 if body.enabled else 0
        changed.append("enabled")
        # 重新启用且同类型无默认时自动成为该类型默认
        if body.enabled and not model.is_default:
            defaults_result = await session.execute(
                select(ModelConfig).where(
                    ModelConfig.scope == "company",
                    ModelConfig.is_default == 1,
                    ModelConfig.deleted_at.is_(None),
                    ModelConfig.id != model.id,
                )
            )
            if not _same_type_models(
                list(defaults_result.scalars().all()), model_type(model)
            ):
                model.is_default = 1
        # 停用的是当前默认：先摘默认，再顺延最早启用的其他企业模型
        if not body.enabled and model.is_default:
            model.is_default = 0
            successor_result = await session.execute(
                select(ModelConfig)
                .where(
                    ModelConfig.scope == "company",
                    ModelConfig.enabled == 1,
                    ModelConfig.deleted_at.is_(None),
                    ModelConfig.id != model.id,
                )
                .order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
            )
            # 只顺延同类型模型，chat 停用不能把 embedding 顶成聊天默认
            successor = next(
                iter(
                    _same_type_models(
                        list(successor_result.scalars().all()), model_type(model)
                    )
                ),
                None,
            )
            if successor is not None:
                successor.is_default = 1
                successor.updated_at = now
                successor.updated_platform = platform_value
    # 刷新更新时间与来源端
    model.updated_at = now
    model.updated_platform = platform_value
    # 审计只记名称与变更字段名，不记 Key 与地址值
    await _audit(
        session, admin.id, "models.company_update", platform_value,
        "model", model.id, ip_address,
        {"name": model.name, "changedFields": changed},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回带 baseUrl 的出参
    return _to_model_out(model, include_base_url=True)


async def delete_company_model(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 模型标识
    model_id: str,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> None:
    """删除企业模型（管理员），逻辑删除且 Key 作废，删默认 409。

    入参：session 会话、admin 管理员、model_id 模型标识、
    platform 来源端、ip_address 操作 IP。
    出参：无，接口层返回 204。
    异常：不存在 404；当前默认模型 409，须先指定新默认。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 取企业模型，不存在 404
    model = await _get_company_model(session, model_id)
    # 默认模型不许直接删，先指定新默认避免员工无默认可用
    if model.is_default:
        raise ApiError(
            409, "conflict", "该模型是当前默认模型，请先指定新默认再删除"
        )
    # 当前时间，删除标记与更新时间共用
    now = _now()
    # 逻辑删除：打 deleted_at，Key 密文一并清空作废
    model.deleted_at = now
    model.api_key_encrypted = None
    model.updated_at = now
    model.updated_platform = platform_value
    # 审计只记模型名称
    await _audit(
        session, admin.id, "models.company_delete", platform_value,
        "model", model.id, ip_address, {"name": model.name},
    )
    # 业务与审计同一事务提交
    await session.commit()


async def set_default_company_model(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 模型标识
    model_id: str,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> ModelOut:
    """设为企业默认模型（管理员），同一事务清旧默认设新默认。

    入参：session 会话、admin 管理员、model_id 模型标识、
    platform 来源端、ip_address 操作 IP。
    返回值：设置后的 ModelOut，带 baseUrl。
    异常：不存在 404；停用模型设默认 409，须先启用。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 取企业模型，不存在 404
    model = await _get_company_model(session, model_id)
    # 停用模型不能设默认，员工选不到默认会无所适从
    if not model.enabled:
        raise ApiError(409, "conflict", "停用模型不能设为默认，请先启用")
    # 当前时间
    now = _now()
    # 同一事务只清同类型旧默认，另一类型默认保持不变
    defaults_result = await session.execute(
        select(ModelConfig).where(
            ModelConfig.scope == "company",
            ModelConfig.is_default == 1,
            ModelConfig.deleted_at.is_(None),
            ModelConfig.id != model.id,
        )
    )
    for old_default in _same_type_models(
        list(defaults_result.scalars().all()), model_type(model)
    ):
        old_default.is_default = 0
        old_default.updated_at = now
        old_default.updated_platform = platform_value
    # 设本模型为默认并刷新更新标记
    model.is_default = 1
    model.updated_at = now
    model.updated_platform = platform_value
    # 审计只记模型名称
    await _audit(
        session, admin.id, "models.company_set_default", platform_value,
        "model", model.id, ip_address, {"name": model.name},
    )
    # 清旧设新与审计同一事务提交
    await session.commit()
    # 返回带 baseUrl 的出参
    return _to_model_out(model, include_base_url=True)


async def create_personal_model(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户，个人模型所有者
    user: User,
    # 添加模型入参
    body: ModelRequestIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> ModelOut:
    """添加个人模型，仅本人可用，只许公网 https 地址。

    入参：session 会话、user 本人、body 模型配置、
    platform 来源端、ip_address 操作 IP。
    返回值：201 语义的 ModelOut，带本人 baseUrl 不带 Key。
    异常：企业开关关闭 403，地址校验不通过 400，本人同名 409。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 个人模型只许 chat，embedding/reranker/asr 由管理员统一配置
    if body.modelType != "chat":
        raise ApiError(
            400, "invalid_argument", "个人模型只支持对话模型",
            [{"field": "modelType", "message": "个人模型只支持 chat"}],
        )
    # 个人模型不得标记公司指定，传 true 按契约返回 400
    if body.companyDesignated:
        raise ApiError(
            400, "invalid_argument", "个人模型不能标记为公司指定模型",
            [{"field": "companyDesignated",
              "message": "个人模型不能标记为公司指定模型"}],
        )
    # 企业开关关闭时不能新增，已有个人模型也不再下发
    if not await _allow_personal_models(session):
        raise ApiError(403, "forbidden", "企业已关闭个人模型，不能添加")
    # 地址校验个人口径：只许公网 https，含 DNS 解析后 IP 检查
    base_url = await _validate_base_url(body.baseUrl, personal=True)
    # 本人个人模型之间不许重名
    await _ensure_name_available(session, "personal", user.id, body.name, None)
    # 当前时间
    now = _now()
    # 组装个人模型行：is_default 恒 0、enabled 恒 1，偏好走个人设置
    model = ModelConfig(
        id=_new_id("mdl"),
        name=body.name,
        provider="openai",
        model_name=body.modelName,
        base_url=base_url,
        api_key_encrypted=_encrypt_api_key(body.apiKey),
        scope="personal",
        owner_user_id=user.id,
        is_default=0,
        enabled=1,
        # 个人模型恒非公司指定
        company_designated=0,
        params={
            "modelType": "chat",
            "supportsDeepThinking": body.supportsDeepThinking,
            **(
                {"contextWindowTokens": body.contextWindowTokens}
                if body.contextWindowTokens is not None
                else {}
            ),
        },
        created_at=now,
        updated_at=now,
        created_platform=platform_value,
        updated_platform=platform_value,
    )
    # 加入会话待提交
    session.add(model)
    # 审计只记模型名称，不记 Key 与完整地址
    await _audit(
        session, user.id, "models.personal_create", platform_value,
        "model", model.id, ip_address, {"name": model.name},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回带本人 baseUrl 的出参
    return _to_model_out(model, include_base_url=True)


async def update_personal_model(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 模型标识
    model_id: str,
    # 修改入参，未传字段不改
    body: UpdatePersonalModelIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> ModelOut:
    """修改个人模型，地址只许公网 https，非本人或不存在 404。

    入参：session 会话、user 本人、model_id 模型标识、
    body 修改入参、platform 来源端、ip_address 操作 IP。
    返回值：修改后的 ModelOut，带本人 baseUrl 不带 Key。
    异常：非本人或不存在 404，本人同名 409，地址校验不通过 400。
    说明：企业开关关闭只拦新增与下发，修改已有个人模型不受影响。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 取本人个人模型，非本人与不存在同为 404
    model = await _get_personal_model(session, user.id, model_id)
    # 应用字段修改，地址按个人口径校验
    changed = await _apply_model_patch(session, model, body, personal=True)
    # 刷新更新时间与来源端
    model.updated_at = _now()
    model.updated_platform = platform_value
    # 审计只记名称与变更字段名
    await _audit(
        session, user.id, "models.personal_update", platform_value,
        "model", model.id, ip_address,
        {"name": model.name, "changedFields": changed},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回带本人 baseUrl 的出参
    return _to_model_out(model, include_base_url=True)


async def delete_personal_model(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 模型标识
    model_id: str,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> None:
    """删除个人模型，逻辑删除 Key 作废，非本人或不存在 404。

    入参：session 会话、user 本人、model_id 模型标识、
    platform 来源端、ip_address 操作 IP。
    出参：无，接口层返回 204。
    异常：非本人或不存在 404；企业开关关闭不影响删除。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 取本人个人模型，非本人与不存在同为 404
    model = await _get_personal_model(session, user.id, model_id)
    # 当前时间
    now = _now()
    # 逻辑删除并清空 Key 密文作废
    model.deleted_at = now
    model.api_key_encrypted = None
    model.updated_at = now
    model.updated_platform = platform_value
    # 审计只记模型名称
    await _audit(
        session, user.id, "models.personal_delete", platform_value,
        "model", model.id, ip_address, {"name": model.name},
    )
    # 业务与审计同一事务提交
    await session.commit()


async def _get_user_settings_row(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
) -> UserSettings | None:
    """查个人设置行，一人一行，无记录返回 None。

    入参：session 会话、user_id 用户 ID。
    返回值：未删除个人设置行或 None，唯一键 uk_us_user 保证至多一行。
    """
    # 按用户查未删除行
    result = await session.execute(
        select(UserSettings).where(
            UserSettings.user_id == user_id,
            UserSettings.deleted_at.is_(None),
        )
    )
    # 行或 None
    return result.scalar_one_or_none()


def _preference_bool(
    # preferences JSON 字典，可为空
    preferences: dict | None,
    # 开关键名：memoryEnabled / notifyTaskDone / notifyApproval
    key: str,
) -> bool:
    """读个人设置开关，缺键或形态不一按契约默认 true。

    入参：preferences 偏好字典、key 开关键名。
    返回值：开关布尔值。
    """
    # 非字典按空偏好处理
    prefs = preferences if isinstance(preferences, dict) else {}
    # 取原始值
    value = prefs.get(key)
    # 布尔原样返回
    if isinstance(value, bool):
        return value
    # 历史数据存 0/1 时按真假读
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    # 缺键或形态不认识按契约默认开
    return True


async def _memory_enabled(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
) -> bool:
    """读本人记忆开关，无设置记录默认开。

    入参：session 会话、user_id 用户 ID。
    返回值：True 启用个人记忆，False 已关闭。
    """
    # 查个人设置行
    row = await _get_user_settings_row(session, user_id)
    # 无行默认开，有行读 preferences.memoryEnabled
    if row is None:
        return True
    return _preference_bool(row.preferences, "memoryEnabled")


async def get_my_memory(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
) -> MemoryTextOut:
    """我的个人记忆文本框整段内容，无记录返回空字符串。

    入参：session 会话、user 本人。
    返回值：MemoryTextOut，content 整段文本、updatedAt 更新时间，
    无记录时 content 为空字符串、updatedAt 为空。
    """
    # 查本人记忆行，一人一行取最早创建
    result = await session.execute(
        select(PersonalMemory)
        .where(
            PersonalMemory.user_id == user.id,
            PersonalMemory.deleted_at.is_(None),
        )
        .order_by(PersonalMemory.created_at.asc(), PersonalMemory.id.asc())
        .limit(1)
    )
    # 取行判空
    row = result.scalar_one_or_none()
    # 无记录返回空文本，不建行
    if row is None:
        return MemoryTextOut(content="", updatedAt=None)
    # 有记录返回整段内容与更新时间，内容为空按空字符串
    return MemoryTextOut(
        content=row.content or "", updatedAt=_iso_utc(row.updated_at)
    )


async def update_my_memory(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 整段记忆文本，空字符串清空，上限 10000 字由入参校验
    content: str,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> MemoryTextOut:
    """保存个人记忆文本框整段内容，空字符串清空不删行。

    入参：session 会话、user 本人、content 整段文本、
    platform 来源端、ip_address 操作 IP。
    返回值：保存后的 MemoryTextOut。
    异常：记忆开关关闭时保存非空内容 409，清空仍允许；
    超 10000 字由入参校验 400。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 开关关闭拦非空保存：关闭不删已有内容，清空放行
    if content.strip() and not await _memory_enabled(session, user.id):
        raise ApiError(
            409, "conflict", "个人记忆已关闭，请先开启再保存"
        )
    # 查本人记忆行，无则建行
    result = await session.execute(
        select(PersonalMemory)
        .where(
            PersonalMemory.user_id == user.id,
            PersonalMemory.deleted_at.is_(None),
        )
        .order_by(PersonalMemory.created_at.asc(), PersonalMemory.id.asc())
        .limit(1)
    )
    # 取行判空
    row = result.scalar_one_or_none()
    # 当前时间
    now = _now()
    # 无记录先建行，source 本期恒 manual
    if row is None:
        row = PersonalMemory(
            id=_new_id("mem"),
            user_id=user.id,
            content=content,
            source="manual",
            created_at=now,
            updated_at=now,
            created_platform=platform_value,
            updated_platform=platform_value,
        )
        session.add(row)
    else:
        # 有记录整段覆盖，清空即内容置空不删行
        row.content = content
        row.source = "manual"
        row.updated_at = now
        row.updated_platform = platform_value
    # 审计只记字数不记记忆内容，记忆属个人隐私
    await _audit(
        session, user.id, "models.memory_update", platform_value,
        "memory", row.id, ip_address, {"contentLength": len(content)},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回保存后的整段文本与更新时间
    return MemoryTextOut(content=content, updatedAt=_iso_utc(row.updated_at))


def _to_my_settings_out(
    # 个人设置行，可为空表示无记录用契约默认值
    row: UserSettings | None,
) -> MySettingsOut:
    """把个人设置行转契约 MySettings 出参，无行返回默认值。

    入参：row 个人设置行或 None。
    返回值：MySettingsOut，defaultModelId 未设为空字符串，
    三开关缺省 true。
    """
    # 无记录返回契约默认值，不建行
    if row is None:
        return MySettingsOut(
            defaultModelId="",
            memoryEnabled=True,
            notifyTaskDone=True,
            notifyApproval=True,
        )
    # 有记录：默认模型取专列，三开关读 preferences JSON
    return MySettingsOut(
        defaultModelId=row.default_model_id or "",
        memoryEnabled=_preference_bool(row.preferences, "memoryEnabled"),
        notifyTaskDone=_preference_bool(row.preferences, "notifyTaskDone"),
        notifyApproval=_preference_bool(row.preferences, "notifyApproval"),
    )


async def get_my_settings(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
) -> MySettingsOut:
    """我的个人设置，无记录返回契约默认值。

    入参：session 会话、user 本人。
    返回值：MySettingsOut；已设偏好模型后来停用或删除时原样
    返回该 id，聊天域选模型时回落企业默认，不在此自动改写。
    """
    # 查行转出参，无行默认值
    return _to_my_settings_out(await _get_user_settings_row(session, user.id))


async def update_my_settings(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user: User,
    # 修改入参，只传要改的字段
    body: MySettingsIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> MySettingsOut:
    """修改个人设置，只传要改的字段，未传保持不变，无行先建行。

    入参：session 会话、user 本人、body 修改入参、
    platform 来源端、ip_address 操作 IP。
    返回值：修改后的 MySettingsOut。
    异常：defaultModelId 不是本人可用模型（不存在、已删、停用、
    他人个人模型或个人模型开关已关）抛 400 并在 details 指出；
    传空字符串清除偏好回落企业默认。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 本次传了的字段集合
    fields = body.model_fields_set
    # 先校验 defaultModelId 再建行，校验不过不留空行
    new_default_model_id: str | None = None
    default_model_provided = (
        "defaultModelId" in fields and body.defaultModelId is not None
    )
    if default_model_provided:
        # 去空格后空字符串表示清除偏好
        candidate = (body.defaultModelId or "").strip()
        if candidate:
            # 必须是本人可用模型：企业启用或本人个人（开关开时）
            model_result = await session.execute(
                select(ModelConfig).where(
                    ModelConfig.id == candidate,
                    ModelConfig.deleted_at.is_(None),
                )
            )
            # 取候选模型行
            candidate_model = model_result.scalar_one_or_none()
            # 判定可用：企业启用，或本人个人且企业开关开
            usable = False
            if candidate_model is not None:
                if candidate_model.scope == "company":
                    usable = bool(candidate_model.enabled)
                elif (
                    candidate_model.scope == "personal"
                    and candidate_model.owner_user_id == user.id
                ):
                    usable = await _allow_personal_models(session)
            # 不可用统一 400 并指出字段，不区分不存在与他人
            if not usable:
                raise ApiError(
                    400, "invalid_argument", "默认模型不存在或当前不可用",
                    [{"field": "defaultModelId",
                      "message": "默认模型不存在或当前不可用"}],
                )
            # 校验通过记待写入值
            new_default_model_id = candidate
    # 查个人设置行，无则建行
    row = await _get_user_settings_row(session, user.id)
    # 当前时间
    now = _now()
    # 无记录先建行再改
    if row is None:
        row = UserSettings(
            id=_new_id("ust"),
            user_id=user.id,
            default_model_id=None,
            preferences={},
            created_at=now,
            updated_at=now,
            created_platform=platform_value,
            updated_platform=platform_value,
        )
        session.add(row)
    # 审计用变更字段名列表
    changed: list[str] = []
    # 应用默认模型偏好：传了才动，空字符串已归一为清除
    if default_model_provided:
        row.default_model_id = new_default_model_id
        changed.append("defaultModelId")
    # 三开关合并进 preferences JSON，未传的键保持不变
    preferences = dict(row.preferences) if isinstance(row.preferences, dict) else {}
    for key in ("memoryEnabled", "notifyTaskDone", "notifyApproval"):
        # 传了且非空才改该开关
        value = getattr(body, key)
        if key in fields and value is not None:
            preferences[key] = value
            changed.append(key)
    # 写回合并后的偏好字典
    row.preferences = preferences
    # 刷新更新时间与来源端
    row.updated_at = now
    row.updated_platform = platform_value
    # 审计只记变更字段名
    await _audit(
        session, user.id, "models.personal_settings_update", platform_value,
        "user_settings", row.id, ip_address, {"changedFields": changed},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回修改后的个人设置
    return _to_my_settings_out(row)


def _to_admin_settings_out(
    # 企业设置行，可为空表示无记录用契约默认值
    row: EnterpriseSettings | None,
) -> AdminSettingsOut:
    """把企业设置行转契约 AdminSettings 出参，无行返回默认值。

    入参：row 企业设置行或 None。
    返回值：AdminSettingsOut，企业名称未设为空字符串，
    四开关默认 true、低分阈值默认 6。
    """
    # 无记录返回契约默认值，不建行；自注册默认开放与账号域一致
    if row is None:
        return AdminSettingsOut(
            companyName="",
            allowSelfRegister=True,
            allowPublicShare=True,
            allowPersonalPlugins=True,
            allowPersonalModels=True,
            lowScoreThreshold=6,
            automationLimitPerUser=20,
        )
    # 有记录按列值转布尔与整数
    return AdminSettingsOut(
        companyName=row.company_name or "",
        allowSelfRegister=bool(row.allow_self_register),
        allowPublicShare=bool(row.allow_public_share),
        allowPersonalPlugins=bool(row.allow_personal_plugin),
        allowPersonalModels=bool(row.allow_personal_model),
        lowScoreThreshold=row.low_score_threshold,
        # 上限脏数据回落默认 20，与自动化域同一口径
        automationLimitPerUser=(
            row.automation_limit_per_user
            if isinstance(row.automation_limit_per_user, int)
            and 1 <= row.automation_limit_per_user <= 1000
            else 20
        ),
    )


async def get_admin_settings(
    # 数据库会话
    session: AsyncSession,
) -> AdminSettingsOut:
    """企业设置（管理员），无记录返回契约默认值。

    入参：session 会话。
    返回值：AdminSettingsOut。
    """
    # 查行转出参，无行默认值
    return _to_admin_settings_out(await _get_enterprise_settings_row(session))


async def get_public_settings(
    # 数据库会话
    session: AsyncSession,
) -> PublicSettingsOut:
    """公开企业设置（未登录可读），只暴露企业名称与自注册开关。

    入参：session 会话。
    返回值：PublicSettingsOut，仅 companyName 与 allowSelfRegister
    两字段，供登录页展示企业名、决定是否显示注册入口；其余
    企业设置（公开分享、个人插件、个人模型、低分阈值）不公开。
    无记录返回默认值：企业名空字符串、自注册开放，与账号域
    注册校验和管理员企业设置默认值同口径；注册接口拒绝口径
    不变，本接口只供前端决定入口显隐，不代替服务端校验。
    """
    # 查企业设置行，单企业一行
    row = await _get_enterprise_settings_row(session)
    # 无记录返回契约默认值，不建行
    if row is None:
        return PublicSettingsOut(companyName="", allowSelfRegister=True)
    # 只取两公开字段，其余列不进出参
    return PublicSettingsOut(
        companyName=row.company_name or "",
        allowSelfRegister=bool(row.allow_self_register),
    )


async def update_admin_settings(
    # 数据库会话
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 修改入参，只传要改的字段
    body: AdminSettingsIn,
    # 来源端请求头原始值
    platform: str | None,
    # 操作 IP，可为空
    ip_address: str | None,
) -> AdminSettingsOut:
    """修改企业设置（管理员），只传要改的字段，无行先建行，记审计。

    入参：session 会话、admin 管理员、body 修改入参、
    platform 来源端、ip_address 操作 IP。
    返回值：修改后的 AdminSettingsOut，立即生效：自注册开关
    账号域下一次注册即按新值、个人模型开关立即拦新增与下发。
    审计 detail 记变更字段新旧值，开关与阈值非敏感可记全。
    """
    # 归一化来源端
    platform_value = _normalize_platform(platform)
    # 本次传了的字段集合
    fields = body.model_fields_set
    # 查企业设置行
    row = await _get_enterprise_settings_row(session)
    # 修改前出参快照，审计新旧值与无行默认值都按它算
    before = _to_admin_settings_out(row)
    # 当前时间
    now = _now()
    # 无记录先建行，列默认值与契约一致
    if row is None:
        row = EnterpriseSettings(
            id=_new_id("est"),
            company_name=None,
            allow_self_register=1,
            allow_public_share=1,
            allow_personal_plugin=1,
            allow_personal_model=1,
            low_score_threshold=6,
            automation_limit_per_user=20,
            extra=None,
            created_at=now,
            updated_at=now,
            created_platform=platform_value,
            updated_platform=platform_value,
        )
        session.add(row)
    # 逐字段应用：传了且非空才改，传 null 按没传处理
    if "companyName" in fields and body.companyName is not None:
        # 企业名称去空格，空字符串存空表示未设置
        row.company_name = body.companyName.strip() or None
    if "allowSelfRegister" in fields and body.allowSelfRegister is not None:
        row.allow_self_register = 1 if body.allowSelfRegister else 0
    if "allowPublicShare" in fields and body.allowPublicShare is not None:
        row.allow_public_share = 1 if body.allowPublicShare else 0
    if "allowPersonalPlugins" in fields and body.allowPersonalPlugins is not None:
        row.allow_personal_plugin = 1 if body.allowPersonalPlugins else 0
    if "allowPersonalModels" in fields and body.allowPersonalModels is not None:
        row.allow_personal_model = 1 if body.allowPersonalModels else 0
    if "lowScoreThreshold" in fields and body.lowScoreThreshold is not None:
        row.low_score_threshold = body.lowScoreThreshold
    if "automationLimitPerUser" in fields and body.automationLimitPerUser is not None:
        # 每人定时任务上限立即生效：调低存量保留只拦新建
        row.automation_limit_per_user = body.automationLimitPerUser
    # 修改后出参，与修改前逐字段比对出真实变更
    after = _to_admin_settings_out(row)
    # 变更明细：字段名到新旧值，开关阈值企业名称均非敏感
    changes: dict[str, dict] = {}
    for field_name in (
        "companyName", "allowSelfRegister", "allowPublicShare",
        "allowPersonalPlugins", "allowPersonalModels", "lowScoreThreshold",
        "automationLimitPerUser",
    ):
        # 旧值与新值
        old_value = getattr(before, field_name)
        new_value = getattr(after, field_name)
        # 有变化才记入审计明细
        if old_value != new_value:
            changes[field_name] = {"old": old_value, "new": new_value}
    # 个人插件由开变关：已有个人插件立即停用由插件域
    # 可用性判定生效，此处同事务通知全部所有者
    if before.allowPersonalPlugins and not after.allowPersonalPlugins:
        from app.modules.plugins.service import (
            on_personal_plugins_disabled,
        )

        notified = await on_personal_plugins_disabled(
            session, admin, platform_value
        )
        changes.setdefault("allowPersonalPlugins", {})[
            "notifiedOwners"
        ] = notified
    # 有真实变更才刷新更新标记并记审计，无变化不刷审计噪音
    if changes:
        row.updated_at = now
        row.updated_platform = platform_value
        await _audit(
            session, admin.id, "models.settings_update", platform_value,
            "enterprise_settings", row.id, ip_address, {"changes": changes},
        )
    # 业务与审计同一事务提交（无行建行也一并落库）
    await session.commit()
    # 返回修改后的企业设置
    return after


async def get_personal_memory_for_chat(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，记忆只归本人
    user: User,
) -> str:
    """内部接口：只读取本人个人记忆供聊天上下文组装。

    入参：session 会话、user 当前用户。
    返回值：记忆开关开启时的整段文本；关闭、无记录或为空时
    返回空字符串。聊天域不得借此自动写入或改写个人记忆。
    """
    # 开关关闭立即不注入，即使库里仍有旧内容
    if not await _memory_enabled(session, user.id):
        return ""
    # 复用记忆读取口径，只取 content
    memory = await get_my_memory(session, user)
    # 返回整段文本，空记录为空字符串
    return memory.content


async def get_low_score_threshold(
    # 数据库会话
    session: AsyncSession,
) -> int:
    """内部接口：取企业低分阈值供聊天评分复盘判定。

    入参：session 会话。返回值：阈值 1 到 10，无设置行默认 6。
    """
    # 复用企业设置出参默认值口径
    settings_out = await get_admin_settings(session)
    # 返回低分阈值
    return settings_out.lowScoreThreshold


async def get_usable_model(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，判个人模型归属
    user: User,
    # 模型标识
    model_id: str,
) -> ModelConfig | None:
    """内部接口：取本人当前可用模型行，供聊天域后期调用。

    入参：session 会话、user 当前用户、model_id 模型标识。
    返回值：可用模型行；不存在、已删、企业模型停用、他人个人
    模型或个人模型开关已关时返回 None，由调用方回落企业默认。
    说明：只在业务层内部用，返回行含 Key 密文，绝不直接出参。
    """
    # 按 ID 查未删除模型行
    result = await session.execute(
        select(ModelConfig).where(
            ModelConfig.id == model_id,
            ModelConfig.deleted_at.is_(None),
        )
    )
    # 取行判空
    model = result.scalar_one_or_none()
    # 不存在、已删或非对话模型不可用于聊天发送
    if model is None or model_type(model) != "chat":
        return None
    # 企业模型须启用中
    if model.scope == "company":
        return model if model.enabled else None
    # 个人模型须本人且企业开关开
    if model.owner_user_id != user.id:
        return None
    if not await _allow_personal_models(session):
        return None
    # 本人个人模型可用
    return model


async def get_company_default_model(
    # 数据库会话
    session: AsyncSession,
) -> ModelConfig | None:
    """内部接口：取当前企业默认模型行，供聊天域后期回落选用。

    入参：session 会话。
    返回值：启用中的企业默认模型行，无默认时 None。
    说明：只在业务层内部用，返回行含 Key 密文，绝不直接出参。
    """
    # 查企业默认且启用未删除行，再按类型过滤历史 JSON
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.is_default == 1,
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
    )
    # 只返回 chat 默认，embedding 默认不能冒充聊天默认
    return next(
        iter(_same_type_models(list(result.scalars().all()), "chat")), None
    )


async def get_default_embedding_model(
    # 数据库会话
    session: AsyncSession,
) -> ModelConfig | None:
    """内部接口：取语义路由可用的默认企业 embedding 模型。

    入参：session 会话。返回值：默认、启用、未删除且标记
    公司指定的 embedding 行；未配置或未标记返回 None。
    语义路由要把用户问题原文发给该模型，问题可能涉及内部
    资料，所以与检索共用同一口径：只用企业明确授权可处理
    内部资料的模型，在线或私有化由企业自主决定，系统不按
    厂商或地址写死。说明：返回行含 Key 密文，只供业务层
    内部调用，绝不直接出参。
    """
    # 查默认启用且公司指定企业模型，类型在业务层统一判定
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.company_designated == 1,
            ModelConfig.is_default == 1,
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
    )
    # 只认默认且公司指定 embedding，未标记视为未配置
    return next(
        iter(_same_type_models(list(result.scalars().all()), "embedding")),
        None,
    )


async def get_default_asr_model(
    # 数据库会话
    session: AsyncSession,
) -> ModelConfig | None:
    """内部接口：取语音输入可用的默认企业 asr 模型。

    入参：session 会话。返回值：默认、启用、未删除且标记
    公司指定的 asr 行；未配置或未标记返回 None。
    语音内容属企业数据，只走企业明确授权可处理内部资料的
    模型，在线或私有化由企业自主决定，系统不按厂商或地址
    写死；未登记时聊天域明示语音未开通，不假装识别。
    说明：返回行含 Key 密文，只供业务层内部调用，绝不直接出参。
    """
    # 查默认启用且公司指定企业模型，类型在业务层统一判定
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.company_designated == 1,
            ModelConfig.is_default == 1,
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(ModelConfig.created_at.asc(), ModelConfig.id.asc())
    )
    # 只认默认且公司指定 asr，未标记视为未配置
    return next(
        iter(_same_type_models(list(result.scalars().all()), "asr")),
        None,
    )


def decrypt_model_key(
    # 模型配置行，api_key_encrypted 为 v1: 前缀密文或空
    model: ModelConfig,
) -> str | None:
    """内部接口：解密模型 Key 供服务端调用模型服务。

    入参：model 模型配置行。
    返回值：Key 明文；无 Key 本地模型返回 None，调用时不带鉴权头。
    异常：解密失败（主密钥换过、密文损坏）抛 500 统一 Error 并
    已记日志，不静默当无 Key；明文绝不回显客户端、不进日志审计。
    """
    # 无 Key 直接返回空
    if not model.api_key_encrypted:
        return None
    try:
        # Fernet 解密，版本前缀在 security 层处理
        return decrypt_secret(model.api_key_encrypted)
    except ValueError:
        # 解密失败明确报错提示重填，不把密文带进错误信息
        raise ApiError(
            500, "model_key_decrypt_failed",
            "模型 Key 解密失败，请重新填写该模型的 Key",
        ) from None

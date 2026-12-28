"""插件 OAuth 授权码加 PKCE 工具（plugins.oauth）。

拍板口径：API Key 与 OAuth 都要。OAuth 走授权码加
PKCE（S256）：服务端生成 state 与 code_verifier，
用户在外部服务授权后回调带 code 与 state，服务端
校验 state 后以 code 加 code_verifier 换令牌，令牌
加密存本人 user_plugins 行，过期自动用 refresh_token
刷新。授权与令牌地址同样过 url_guard SSRF 校验，
换令牌不跟随重定向、不走环境代理，错误只给人话
分类不透传外部响应与密钥。本模块只做协议工具，
状态落库与权限判定在业务层 service。
"""

# base64：PKCE challenge 的 urlsafe base64 编码
import base64
# hashlib：state 哈希与 PKCE S256 摘要
import hashlib
# secrets：state 与 code_verifier 密码学随机生成
import secrets
# datetime/timedelta/timezone：令牌过期时间计算
from datetime import datetime, timedelta, timezone
# typing.Any：令牌响应为任意 JSON 结构
from typing import Any
# urllib.parse：授权链接参数拼装
from urllib.parse import urlencode

# httpx：令牌端点 HTTP 客户端
import httpx

# 全局配置读取 MCP 超时，令牌请求同口径
from app.core.config import get_settings
# MCP 错误分类复用，OAuth 失败同走人话口径
from app.modules.plugins.mcp_client import McpError


def new_state() -> str:
    """生成 OAuth state 随机串，回调校验防 CSRF。

    入参：无。返回值：43 字符左右 urlsafe 随机串，
    原文只出现在授权链接，库里只存哈希。
    """
    # 32 字节随机数 urlsafe 编码
    return secrets.token_urlsafe(32)


def hash_state(
    # state 原文
    state: str,
) -> str:
    """计算 state 的 sha256 哈希供落库比对。

    入参：state 原文。返回值：64 位十六进制哈希。
    """
    # sha256 摘要十六进制
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def new_code_verifier() -> str:
    """生成 PKCE code_verifier 随机串。

    入参：无。返回值：64 字符左右 urlsafe 随机串，
    加密存 plugin_oauth_states，换令牌时解密使用。
    """
    # 48 字节随机数 urlsafe 编码，长度在 RFC 7636 范围内
    return secrets.token_urlsafe(48)


def code_challenge_s256(
    # PKCE code_verifier 原文
    verifier: str,
) -> str:
    """计算 PKCE S256 code_challenge。

    入参：verifier 原文。
    返回值：sha256 后 urlsafe base64 去填充的 challenge。
    """
    # sha256 摘要字节
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    # urlsafe base64 编码并去掉等号填充
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def build_authorization_url(
    # OAuth 配置字典，含 authorizationUrl、clientId、scopes
    config: dict,
    # 回调地址，与换令牌时一致
    redirect_uri: str,
    # state 原文
    state: str,
    # PKCE code_challenge
    challenge: str,
) -> str:
    """拼 OAuth 授权链接，用户跳转外部服务授权。

    入参：config 配置、redirect_uri 回调、state、
    challenge。返回值：完整授权链接，含 response_type
    code、PKCE S256 与 scopes。
    """
    # 授权参数组装，scopes 空格分隔
    params = {
        "response_type": "code",
        "client_id": str(config.get("clientId") or ""),
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    # scopes 非空才带，避免空参数被外部服务拒绝
    scopes = config.get("scopes")
    if isinstance(scopes, list) and scopes:
        params["scope"] = " ".join(str(item) for item in scopes)
    # 授权地址加查询串
    return f"{config.get('authorizationUrl')}?{urlencode(params)}"


def _token_expiry(
    # 令牌响应字典
    payload: dict,
) -> str | None:
    """从令牌响应计算过期时间 ISO 字符串。

    入参：payload 令牌响应。返回值：UTC ISO 字符串，
    无 expires_in 时返回 None 表示未知过期，调用时
    以外部 401 触发刷新兜底。
    """
    # expires_in 秒数，形态异常按未知处理
    expires_in = payload.get("expires_in")
    if not isinstance(expires_in, (int, float)) or expires_in <= 0:
        return None
    # 当前 UTC 加有效秒数
    expiry = datetime.now(timezone.utc) + timedelta(seconds=float(expires_in))
    # ISO 带时区字符串落令牌 JSON
    return expiry.isoformat()


def normalize_token_payload(
    # 令牌端点响应字典
    payload: Any,
    # 旧令牌字典，刷新时保留未返回的新 refresh_token
    previous: dict | None = None,
) -> dict:
    """归一化令牌响应为落库结构。

    入参：payload 响应、previous 旧令牌。
    返回值：含 accessToken、refreshToken、expiresAt、
    tokenType、scope 的字典，加密后落库不出参。
    异常：无 access_token 抛 McpError 人话分类。
    """
    # 响应必须是对象且带 access_token
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise McpError(
            "OAUTH_TOKEN_FAILED",
            "外部服务未返回可用令牌，请重新授权。",
        )
    # refresh_token 未返回时保留旧值，部分服务刷新不轮换
    refresh_token = payload.get("refresh_token") or (
        (previous or {}).get("refreshToken")
    )
    # 组装落库结构，字段小驼峰与内部 JSON 口径一致
    return {
        "accessToken": str(payload["access_token"]),
        "refreshToken": str(refresh_token) if refresh_token else None,
        "expiresAt": _token_expiry(payload),
        "tokenType": str(payload.get("token_type") or "Bearer"),
        "scope": payload.get("scope"),
    }


async def _post_token(
    # OAuth 配置字典，含 tokenUrl、clientId、clientSecret
    config: dict,
    # 令牌请求表单参数
    form: dict[str, str],
    # httpx 传输注入，测试用 MockTransport，生产为空
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """向令牌端点发表单请求并归一化响应。

    入参：config 配置、form 表单、http_transport 测试注入。
    返回值：令牌响应字典。
    异常：鉴权、网络、协议失败抛 McpError 人话分类，
    不透传外部响应原文与客户端密钥。
    说明：client_secret 有值时以 HTTP Basic 方式随
    请求头发送（RFC 6749 推荐），无密钥为公开客户端
    只靠 PKCE 校验。
    """
    # 全局配置，超时与 MCP 同口径
    settings = get_settings()
    # 连接与总超时下限保护
    connect = max(1.0, settings.plugin_mcp_connect_timeout_seconds)
    total = max(connect, settings.plugin_mcp_total_timeout_seconds)
    # 请求头：表单类型固定
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    # 客户端密钥以 Basic 鉴权发送，不进表单不进日志
    client_secret = config.get("clientSecret")
    auth = None
    if client_secret:
        auth = httpx.BasicAuth(
            str(config.get("clientId") or ""), str(client_secret)
        )
    try:
        # 不跟随重定向、不走环境代理
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=connect, read=total, write=connect, pool=connect
            ),
            follow_redirects=False,
            trust_env=False,
            transport=http_transport,
        ) as client:
            # 表单 POST 令牌端点
            response = await client.post(
                str(config.get("tokenUrl") or ""),
                data=form,
                headers=headers,
                auth=auth,
            )
    except httpx.TimeoutException:
        # 超时人话分类
        raise McpError(
            "OAUTH_TIMEOUT", "外部服务授权响应超时，请重新授权。"
        ) from None
    except httpx.HTTPError:
        # 连接失败人话分类，不记地址与密钥
        raise McpError(
            "OAUTH_CONNECTION_FAILED",
            "无法连接外部服务授权端点，请检查配置后重试。",
        ) from None
    # 非 200 按鉴权或服务错误分类，不透传原文
    if response.status_code != 200:
        raise McpError(
            "OAUTH_TOKEN_FAILED",
            "外部服务拒绝了令牌请求，请检查 OAuth 配置后重新授权。",
        )
    try:
        # 解析 JSON 响应
        payload = response.json()
    except ValueError:
        # 非 JSON 响应属配置或协议问题
        raise McpError(
            "OAUTH_TOKEN_FAILED",
            "外部服务令牌响应格式不正确，请检查 OAuth 配置。",
        ) from None
    # 返回响应字典，形态校验在 normalize 层
    return payload if isinstance(payload, dict) else {}


async def exchange_code(
    # OAuth 配置字典
    config: dict,
    # 回调带回的授权码
    code: str,
    # 授权时使用的回调地址
    redirect_uri: str,
    # PKCE code_verifier 原文
    verifier: str,
    # httpx 传输注入，测试用
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """以授权码加 PKCE 换令牌，归一化后返回落库结构。

    入参：config、code、redirect_uri、verifier、
    http_transport。返回值：normalize_token_payload 结构。
    """
    # 授权码换令牌表单，公开客户端也带 client_id
    payload = await _post_token(
        config,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": str(config.get("clientId") or ""),
            "code_verifier": verifier,
        },
        http_transport=http_transport,
    )
    # 归一化落库结构
    return normalize_token_payload(payload)


async def refresh_tokens(
    # OAuth 配置字典
    config: dict,
    # 旧令牌字典，含 refreshToken
    previous: dict,
    # httpx 传输注入，测试用
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """以 refresh_token 刷新令牌，归一化后返回落库结构。

    入参：config、previous 旧令牌、http_transport。
    返回值：新令牌结构，未轮换 refresh_token 时保留旧值。
    异常：无 refresh_token 或刷新被拒抛 McpError，
    调用方标记 expired 引导重新授权。
    """
    # 无刷新令牌直接明示须重新授权
    refresh_token = previous.get("refreshToken")
    if not refresh_token:
        raise McpError(
            "OAUTH_EXPIRED", "外部服务授权已过期，请重新授权。"
        )
    # 刷新表单
    payload = await _post_token(
        config,
        {
            "grant_type": "refresh_token",
            "refresh_token": str(refresh_token),
            "client_id": str(config.get("clientId") or ""),
        },
        http_transport=http_transport,
    )
    # 归一化并保留未轮换的 refresh_token
    return normalize_token_payload(payload, previous=previous)


def token_expired(
    # 令牌字典，含 expiresAt ISO 字符串
    tokens: dict,
    # 提前刷新秒数，临近过期即视为过期防调用中途失效
    skew_seconds: int = 60,
) -> bool:
    """判断令牌是否已过期或临近过期。

    入参：tokens 令牌、skew_seconds 提前量。
    返回值：过期或临近返回 True；无过期时间返回 False，
    以外部 401 触发刷新兜底。
    """
    # 过期时间原文
    expires_at = tokens.get("expiresAt")
    # 无过期时间不预判
    if not expires_at:
        return False
    try:
        # 解析 ISO 时间，naive 按 UTC 处理
        parsed = datetime.fromisoformat(str(expires_at))
    except ValueError:
        # 解析不出按已过期处理，触发刷新或重授权
        return True
    # 补 UTC 时区标记统一比较
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    # 当前 UTC 加提前量后比较
    return datetime.now(timezone.utc) + timedelta(
        seconds=skew_seconds
    ) >= parsed

"""插件域业务层（plugins）。

承载契约 docs/api/paths/plugins.yaml 全部接口业务规则，
依据 docs/serve/plugins-plan.md 九项拍板：MCP 只做远程
HTTP/SSE 不做 stdio；个人 MCP 可公网 https 也可企业
内网，仍防 SSRF 到云元数据与本机敏感端口，管理员
全局开关与单独停用管控；高风险工具逐次确认、只读
直行；关 allow_personal_plugin 已有个人插件立即停用、
重开恢复；个人 Skills 开放仅本人；API Key 与 OAuth
（授权码加 PKCE、回调、令牌加密刷新）都要；Skills
脚本沙箱执行支持批量 Excel 与图表；技能自动升级；
首批内置周报与 Excel 技能验证，真实 MCP 由管理员
按企业环境上架连通，不冒充已连外部服务。
市场/我的/个人/管理员管控、密钥 Fernet 加密不回显、
MCP 连通拉工具、工具调用与高风险确认、技能沙箱
运行与产物、调用审计均在本层收口；聊天编排在
orchestration，跨域只走 auth、notifications 模型与
core 存储接口。全部逻辑删除、来源端标记、审计与
业务同一事务，出错抛 ApiError 走统一 Error。
"""

# asyncio：连通测试耗时与并发保护
import asyncio
# io：技能包 zip/tar 上传内存解包
import io
# json：配置、令牌与参数 JSON 序列化
import json
# logging：连通与调用失败分类日志，不记密钥与完整参数
import logging
# mimetypes：产物 MIME 类型推断
import mimetypes
# re：版本号格式校验，确定性格式护栏
import re
# tarfile：技能包 tar.gz 上传解包
import tarfile
# time：连通测试耗时单调时钟
import time
# uuid：不透明字符串 ID 生成
import uuid
# zipfile：技能包 zip 上传解包
import zipfile
# datetime/timedelta/timezone：UTC 时间与过期计算
from datetime import datetime, timedelta, timezone
# pathlib.Path：上传文件名与扩展名处理
from pathlib import Path
# typing.Any：配置与参数为任意 JSON 结构
from typing import Any

# SQLAlchemy 查询、计数与条件组合
from sqlalchemy import func, or_, select
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置读取插件限制
from app.core.config import get_settings
# 统一业务异常
from app.core.errors import ApiError
# 页码分页归一化工具
from app.core.pagination import PageResult, normalize_page_size, page_offset
# Fernet 加密与解密：密钥、OAuth 配置与令牌入库加密
from app.core.security import decrypt_secret, encrypt_secret
# 文件存储保存产物与定位下载
from app.core.storage import local_path, save_bytes
# 账号域模型：用户、企业设置、审计、文件元数据复用
from app.modules.auth.models import (
    AuditLog,
    EnterpriseSettings,
    FileRecord,
    User,
)
# 通知域业务层：停用、下架与全局关闭通知添加人
from app.modules.notifications.service import create_notification
# MCP 远程客户端与错误分类
from app.modules.plugins.mcp_client import McpCallResult, McpClient, McpError
# 本域数据层模型
from app.modules.plugins.models import (
    Plugin,
    PluginArtifact,
    PluginOAuthState,
    PluginSkillRun,
    PluginToolCall,
    UserPlugin,
)
# OAuth 授权码加 PKCE 工具：state、挑战、换令牌与刷新
from app.modules.plugins.oauth import (
    build_authorization_url,
    code_challenge_s256,
    exchange_code,
    hash_state,
    new_code_verifier,
    new_state,
    refresh_tokens,
    token_expired,
)
# 风险分级、参数校验与脱敏摘要纯逻辑
from app.modules.plugins.risk import (
    classify_tool_risk,
    summarize_arguments,
    truncate_text,
    validate_tool_arguments,
)
# 沙箱执行与技能包校验
from app.modules.plugins.sandbox import (
    run_skill_script,
    validate_package_path,
    validate_skill_package,
)
# 本域出入参模型
from app.modules.plugins.schemas import (
    ArtifactOut,
    OAuthStartOut,
    OAuthStatusOut,
    OwnerOut,
    PluginCreateIn,
    PluginOut,
    PluginPatchIn,
    PluginTestOut,
    SkillRunOut,
    ToolCallOut,
    ToolOut,
)
# 外部地址 SSRF 护栏
from app.modules.plugins.url_guard import url_host_label, validate_plugin_url

# 本模块日志器，只记标识与错误码不记密钥参数
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()
# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# 版本号格式：点分数字可带后缀，与前端校验同口径
_VERSION_PATTERN = re.compile(r"^\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$")
# 技能上传文件大小上限字节，技能包文本口径封顶
SKILL_UPLOAD_MAX_BYTES = 5 * 1024 * 1024


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 口径一致。

    入参：无。返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 plg、upl、ptc、psr、par、pos、aud、fil
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀，三字母加下划线加 32 位十六进制
    总长 36，不超各表 varchar(36)。返回值：ID 字符串。
    """
    # uuid4 十六进制拼前缀
    return f"{prefix}_{uuid.uuid4().hex}"


def _normalize_platform(
    # 请求头 X-Client-Platform 原始值，可为空
    platform: str | None,
) -> str:
    """归一化来源端标记。

    入参：platform 原始来源端。
    返回值：desktop/web/mobile 之一，缺失或非法回落 desktop。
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
    # 空值返回 None，供可空时间字段
    if value is None:
        return None
    # 补 UTC 时区标记后输出
    return value.replace(tzinfo=timezone.utc).isoformat()


def _ensure_can_use(
    # 当前登录用户
    user: User,
) -> None:
    """校验用户可使用插件业务接口。

    入参：user 当前用户。返回值：无。
    异常：首次强制改密未完成抛 403，与聊天域同口径。
    """
    # 首次改密标记未清时拒绝插件业务
    if getattr(user, "must_change_password", 0):
        raise ApiError(403, "forbidden", "请先修改初始密码后再使用插件。")


def _ensure_admin(
    # 当前登录用户
    user: User,
) -> None:
    """校验管理员权限，管理员接口统一门禁。

    入参：user 当前用户。返回值：无。
    异常：非管理员抛 403。
    """
    # 角色非 admin 一律拒绝
    if user.role != "admin":
        raise ApiError(403, "forbidden", "只有管理员可以执行此操作。")


def _not_found(
    # 资源人话名称，如插件
    resource: str = "插件",
) -> ApiError:
    """构造统一 404，不泄露他人资源存在性。

    入参：resource 资源名称。返回值：ApiError 404。
    """
    # 统一 not_found 错误码
    return ApiError(404, "not_found", f"{resource}不存在。")


def _bad(
    # 人话说明
    message: str,
    # 出错字段名，可为空
    field: str | None = None,
) -> ApiError:
    """构造参数校验失败 400 异常。

    入参：message 说明、field 字段名。
    返回值：ApiError，details 指出字段。
    """
    # 有字段名时带 details 明细
    details = [{"field": field, "message": message}] if field else []
    return ApiError(400, "invalid_argument", message, details)


def _audit(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 操作人用户 ID
    actor_user_id: str,
    # 操作类型，plugins. 前缀
    action: str,
    # 来源端标记
    platform: str,
    # 目标插件 ID
    target_id: str,
    # 操作 IP，可为空
    ip_address: str | None,
    # 操作详情，只记名称类型等，绝不记密钥与完整参数
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，与业务同一事务。

    入参：session、actor、action、platform、target_id、
    ip、detail。返回值：无。
    """
    # 当前时间共用
    now = _now()
    # 组装审计记录加入会话
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type="plugin",
            target_id=target_id or None,
            platform=platform,
            ip_address=ip_address,
            detail=detail,
            created_at=now,
            updated_at=now,
            created_platform=platform,
        )
    )


async def _enterprise_settings(
    # 数据库会话
    session: AsyncSession,
) -> EnterpriseSettings | None:
    """取企业设置行，单企业一行，无行返回 None。

    入参：session 会话。返回值：设置行或 None。
    """
    # 查未删除设置行，取最早一行与模型域同口径
    result = await session.execute(
        select(EnterpriseSettings)
        .where(EnterpriseSettings.deleted_at.is_(None))
        .order_by(EnterpriseSettings.created_at.asc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def allow_personal_plugins(
    # 数据库会话
    session: AsyncSession,
) -> bool:
    """读个人插件全局开关，无设置行默认开。

    入参：session 会话。返回值：是否允许个人插件。
    内部接口：列表响应下发与可用性判定共用。
    """
    # 查企业设置行
    row = await _enterprise_settings(session)
    # 无行默认开，有行按列值
    return True if row is None else bool(row.allow_personal_plugin)


def _encrypt_json(
    # 待加密字典，如密钥配置、OAuth 配置、令牌
    value: dict,
) -> str:
    """JSON 序列化后 Fernet 加密入库。

    入参：value 字典。返回值：v1: 前缀密文。
    """
    # JSON 文本加密，明文不落库不进日志
    return encrypt_secret(json.dumps(value, ensure_ascii=False))


def _decrypt_json(
    # 库里密文，可为空
    encrypted: str | None,
) -> dict:
    """解密 JSON 密文，失败明确报错不静默当空。

    入参：encrypted 密文。返回值：字典，空密文返回空字典。
    异常：解密失败抛 500 提示重新填写配置。
    """
    # 空密文返回空字典
    if not encrypted:
        return {}
    try:
        # Fernet 解密后 JSON 解析
        parsed = json.loads(decrypt_secret(encrypted))
    except (ValueError, TypeError):
        # 解密或解析失败明确报错，不带密文细节
        raise ApiError(
            500, "plugin_config_decrypt_failed",
            "插件配置解密失败，请重新填写该插件的密钥或授权配置。",
        ) from None
    # 非对象按空字典处理
    return parsed if isinstance(parsed, dict) else {}


def _oauth_config_in(
    # 创建或修改入参，含 oauth/oauthConfig 两字段
    body: PluginCreateIn | PluginPatchIn,
) -> Any:
    """取入参 OAuth 配置，前端字段 oauth 优先于别名。

    入参：body 入参。返回值：OAuthConfigIn 或 None。
    """
    # oauth 优先，未传回落 oauthConfig
    return getattr(body, "oauth", None) or getattr(body, "oauthConfig", None)


def _normalize_scopes(
    # scopes 原始值，字符串或列表
    scopes: Any,
) -> list[str]:
    """归一化 OAuth scopes 为列表。

    入参：scopes 字符串（空格或逗号分隔）或列表。
    返回值：去重保序的 scope 列表。
    """
    # 字符串按空格与逗号拆分
    if isinstance(scopes, str):
        parts = re.split(r"[\s,]+", scopes.strip())
    elif isinstance(scopes, list):
        parts = [str(item) for item in scopes]
    else:
        parts = []
    # 去空去重保序
    result: list[str] = []
    for part in parts:
        cleaned = part.strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _skill_package_dict(
    # 创建或修改入参
    body: PluginCreateIn | PluginPatchIn,
    # 是否管理员市场技能，网络申请判定用
    admin_market: bool,
) -> dict | None:
    """组装技能包字典，兼容 skillPackage 与扁平脚本字段。

    入参：body 入参、admin_market 是否管理员技能。
    返回值：技能包字典或 None（纯说明技能）。
    异常：脚本语言非 python、包结构不合法抛 400 明示，
    不假装支持未实现的脚本语言。
    """
    # 结构化技能包优先
    package_in = getattr(body, "skillPackage", None)
    if package_in is not None:
        # 转字典并去掉空值字段
        package = package_in.model_dump(exclude_none=True)
    else:
        package = {}
    # 扁平脚本字段组装入口脚本，scriptContent 空串表示去掉脚本
    script_content = getattr(body, "scriptContent", None)
    script_language = (getattr(body, "scriptLanguage", None) or "").strip()
    if script_content is not None:
        if script_content.strip():
            # 当前沙箱只支持 python，其余语言明确拒绝
            if script_language and script_language.lower() not in (
                "python", "python3", "py",
            ):
                raise _bad(
                    "当前技能沙箱只支持 Python 脚本，"
                    f"{script_language} 脚本暂不能执行。",
                    "scriptLanguage",
                )
            # 组装入口脚本文件
            package["entryScript"] = "scripts/main.py"
            files = dict(package.get("files") or {})
            files["scripts/main.py"] = script_content
            package["files"] = files
        else:
            # 空串去掉脚本，保留触发例句等其余包内容
            package.pop("entryScript", None)
            files = dict(package.get("files") or {})
            files.pop("scripts/main.py", None)
            if files:
                package["files"] = files
            else:
                package.pop("files", None)
    # 无包内容返回 None
    if not package:
        return None
    # 技能包结构与大小校验
    error = validate_skill_package(
        package,
        admin_market=admin_market,
        max_bytes=max(1, settings.plugin_skill_max_package_kb) * 1024,
    )
    if error:
        raise _bad(error, "skillPackage")
    # 返回组装好的技能包
    return package


def _tools_out(
    # 插件行，工具清单缓存与风险覆盖在行上
    plugin: Plugin,
) -> list[ToolOut]:
    """把工具清单缓存转出参条目并标注风险等级。

    入参：plugin 插件行。返回值：ToolOut 列表。
    """
    # 缓存形态异常按空清单
    cache = plugin.tools_cache if isinstance(plugin.tools_cache, list) else []
    # 逐条组装并分级
    result: list[ToolOut] = []
    for item in cache:
        # 非对象条目跳过
        if not isinstance(item, dict) or not item.get("name"):
            continue
        # 风险分级，管理员覆盖优先
        risk, reason = classify_tool_risk(item, plugin.tool_risk_overrides)
        result.append(
            ToolOut(
                name=str(item["name"]),
                description=str(item.get("description") or ""),
                inputSchema=(
                    item.get("inputSchema")
                    if isinstance(item.get("inputSchema"), dict) else {}
                ),
                riskLevel=risk,  # type: ignore[arg-type]
                riskReason=reason,
            )
        )
    return result


def _script_content_of(
    # 技能包字典，可为空
    package: dict | None,
) -> tuple[str | None, str | None]:
    """从技能包取入口脚本语言与正文，供编辑回填下发。

    入参：package 技能包。返回值：(语言, 正文)，
    无脚本返回 (None, None)。
    """
    # 无包或无入口无脚本
    if not package or not package.get("entryScript"):
        return None, None
    # 入口文件内容
    files = package.get("files") or {}
    content = files.get(str(package["entryScript"]))
    # 内容非文本按无脚本
    if not isinstance(content, str):
        return None, None
    # 当前沙箱脚本恒 python
    return "python", content


def unusable_reason(
    # 插件行
    plugin: Plugin,
    # 本人添加关系，可为空表示未添加
    user_plugin: UserPlugin | None,
    # 当前用户 ID
    user_id: str,
    # 个人插件全局开关
    allow_personal: bool,
) -> str | None:
    """判定插件对本人当前不可用原因，可用返回 None。

    入参：plugin、user_plugin、user_id、allow_personal。
    返回值：人话原因或 None。判定顺序即管控优先级：
    删除、管理员停用、全局停用、下架、个人全局关闭、
    非本人个人、未添加、本人停用、OAuth 未授权。
    内部接口：出参、聊天编排与调用前复检共用同一口径。
    """
    # 已删除不可用
    if plugin.deleted_at is not None:
        return "该插件已被删除"
    # 管理员单独停用立即生效
    if plugin.disabled_by_user_id:
        return "该插件已被管理员停用"
    # 全局停用
    if not plugin.enabled:
        return "该插件已被停用"
    # 市场插件下架后已添加立即不可调用
    if plugin.kind == "market" and not plugin.listed:
        return "该插件已下架"
    # 个人插件全局关闭已有立即停用，重开恢复
    if plugin.kind == "personal" and not allow_personal:
        return "管理员已关闭个人插件，该插件已停用"
    # 个人插件仅本人可用
    if plugin.kind == "personal" and plugin.owner_user_id != user_id:
        return "该插件是他人个人插件，仅本人可用"
    # 未添加市场插件不可调用
    if user_plugin is None or user_plugin.deleted_at is not None:
        return "尚未添加该插件"
    # 本人停用
    if not user_plugin.enabled:
        return "你已停用该插件"
    # OAuth 未授权或过期不可调用，引导重新授权
    if plugin.auth_type == "oauth" and user_plugin.oauth_status != "authorized":
        if user_plugin.oauth_status == "pending":
            return "OAuth 授权尚未完成，请完成授权后使用"
        return "OAuth 授权已失效，请重新授权后使用"
    # 全部通过可用
    return None


def _to_out(
    # 插件行
    plugin: Plugin,
    # 本人添加关系，可为空
    user_plugin: UserPlugin | None,
    # 当前用户
    user: User,
    # 个人插件全局开关
    allow_personal: bool,
    # 添加人姓名，管理员清单下发
    owner_name: str | None = None,
    # 是否管理员视角，下发完整地址与技能正文
    admin_view: bool = False,
    # 是否详情下发技能正文与脚本，列表省略
    detail: bool = False,
) -> PluginOut:
    """把插件行转契约出参，密钥与令牌永不出参。

    入参：plugin、user_plugin、user、allow_personal、
    owner_name、admin_view、detail。返回值：PluginOut。
    地址口径：本人个人插件与管理员视角下发完整地址，
    市场卡片只下发域名标签；技能正文与脚本仅本人
    个人技能、管理员视角或详情下发。
    """
    # 是否本人个人插件
    own_personal = (
        plugin.kind == "personal" and plugin.owner_user_id == user.id
    )
    # 工具条目与名称列表
    tools = _tools_out(plugin)
    # 脚本语言与正文
    script_language, script_content = _script_content_of(plugin.skill_package)
    # 不可用原因，有效可用性据此判定
    reason = unusable_reason(plugin, user_plugin, user.id, allow_personal)
    # 本人启停原值
    enabled_by_user = bool(
        user_plugin and user_plugin.deleted_at is None and user_plugin.enabled
    )
    # OAuth 配置 scopes 只下发范围不下发密钥
    oauth_scopes: list[str] = []
    if plugin.oauth_config_encrypted:
        try:
            # 解密只取 scopes，失败按空处理不阻断列表
            oauth_scopes = _normalize_scopes(
                _decrypt_json(plugin.oauth_config_encrypted).get("scopes")
            )
        except ApiError:
            oauth_scopes = []
    # 是否已配置 API Key，只下发布尔
    has_api_key = False
    if plugin.config_encrypted:
        try:
            has_api_key = bool(
                _decrypt_json(plugin.config_encrypted).get("apiKey")
            )
        except ApiError:
            has_api_key = False
    # 技能正文下发口径
    show_skill_content = detail or own_personal or admin_view
    # 组装出参
    return PluginOut(
        id=plugin.id,
        name=plugin.name,
        description=plugin.description,
        type=plugin.plugin_type,  # type: ignore[arg-type]
        source="admin" if plugin.kind == "market" else "personal",
        recommended=bool(plugin.recommended),
        listed=bool(plugin.listed) if plugin.kind == "market" else False,
        endpointUrl=(
            plugin.mcp_url if (own_personal or admin_view) else None
        ),
        endpointHost=url_host_label(plugin.mcp_url) or None,
        transport=plugin.transport,
        authType=plugin.auth_type,
        hasApiKey=has_api_key,
        oauthScopes=oauth_scopes,
        oauthStatus=(
            user_plugin.oauth_status
            if user_plugin and user_plugin.deleted_at is None
            else "none"
        ),
        toolNames=[tool.name for tool in tools],
        tools=tools,
        skillContent=plugin.skill_content if show_skill_content else None,
        skillVersion=plugin.skill_version,
        version=plugin.skill_version,
        installedVersion=(
            user_plugin.installed_version
            if user_plugin and user_plugin.deleted_at is None
            else None
        ),
        hasScript=script_content is not None,
        scriptLanguage=script_language,
        scriptContent=script_content if show_skill_content else None,
        addedByMe=bool(user_plugin and user_plugin.deleted_at is None),
        # 有效启用口径与前端状态归类一致
        enabledByMe=reason is None,
        enabledByUser=enabled_by_user,
        usableByMe=reason is None,
        unusableReason=reason,
        owner=(
            OwnerOut(id=plugin.owner_user_id, name=owner_name or "")
            if plugin.owner_user_id and owner_name is not None
            else None
        ),
        disabledByAdmin=bool(plugin.disabled_by_user_id),
        lastTestStatus=plugin.last_test_status,
        lastTestMessage=plugin.last_test_message,
        createdAt=_iso_utc(plugin.created_at),
        updatedAt=_iso_utc(plugin.updated_at),
        platform=plugin.created_platform,
    )


async def _validate_mcp_config(
    # 创建或测试入参
    body: PluginCreateIn,
    # 是否个人口径地址校验
    personal: bool,
) -> tuple[str, dict, dict | None]:
    """校验 MCP 配置并组装加密前配置字典。

    入参：body 入参、personal 是否个人口径。
    返回值：(归一化地址, 密钥配置字典, OAuth 配置字典或 None)。
    异常：地址、鉴权配置不合法抛 400 人话。
    """
    # MCP 地址必填
    if not (body.endpointUrl or "").strip():
        raise _bad("MCP 服务地址不能为空", "endpointUrl")
    # 地址 SSRF 校验，个人可内网、管理员可本机非敏感端口
    endpoint = await validate_plugin_url(
        body.endpointUrl or "", personal=personal, field="endpointUrl"
    )
    # 密钥配置字典，api_key 方式存 Key 与请求头口径
    config: dict[str, Any] = {}
    # OAuth 配置字典，oauth 方式组装
    oauth_config: dict | None = None
    if body.authType == "api_key":
        # 选 API Key 鉴权必须填 Key
        if not (body.apiKey or "").strip():
            raise _bad("选择 API Key 鉴权时请填写密钥", "apiKey")
        config = {
            "apiKey": (body.apiKey or "").strip(),
            "headerName": (body.apiKeyHeader or "Authorization").strip()
            or "Authorization",
            # scheme 未传默认 Bearer，传空串表示原样发送
            "scheme": "Bearer" if body.apiKeyScheme is None else body.apiKeyScheme,
        }
    elif body.authType == "oauth":
        # OAuth 配置必填授权、令牌地址与 client_id
        oauth_in = _oauth_config_in(body)
        if oauth_in is None:
            raise _bad("选择 OAuth 鉴权时请填写 OAuth 配置", "oauth")
        # 逐项必填校验，前端可不填的口径在此明确提示补齐
        if not (oauth_in.authorizationUrl or "").strip():
            raise _bad("请填写 OAuth 授权地址", "oauth.authorizationUrl")
        if not (oauth_in.tokenUrl or "").strip():
            raise _bad("请填写 OAuth 令牌地址", "oauth.tokenUrl")
        if not (oauth_in.clientId or "").strip():
            raise _bad("请填写 OAuth client_id", "oauth.clientId")
        # 授权与令牌地址同口径 SSRF 校验
        authorization_url = await validate_plugin_url(
            oauth_in.authorizationUrl or "",
            personal=personal,
            field="oauth.authorizationUrl",
        )
        token_url = await validate_plugin_url(
            oauth_in.tokenUrl or "", personal=personal, field="oauth.tokenUrl"
        )
        oauth_config = {
            "authorizationUrl": authorization_url,
            "tokenUrl": token_url,
            "clientId": (oauth_in.clientId or "").strip(),
            "clientSecret": (oauth_in.clientSecret or "").strip() or None,
            "scopes": _normalize_scopes(oauth_in.scopes),
        }
    # 返回地址与配置
    return endpoint, config, oauth_config


def _validate_skill_config(
    # 创建入参
    body: PluginCreateIn,
    # 是否管理员市场技能
    admin_market: bool,
) -> tuple[str, str, dict | None]:
    """校验技能配置并组装技能包。

    入参：body 入参、admin_market 是否管理员技能。
    返回值：(技能正文, 版本号, 技能包或 None)。
    异常：正文为空、版本格式不对、包不合法抛 400。
    """
    # 技能正文必填
    content = (body.skillContent or "").strip()
    if not content:
        raise _bad("技能说明正文不能为空", "skillContent")
    # 版本号前端 version 优先，缺省 1.0.0
    version = (body.version or body.skillVersion or "1.0.0").strip()
    if not _VERSION_PATTERN.match(version):
        raise _bad("技能版本号格式不正确，如 1.0.0", "version")
    # 技能包组装与校验
    package = _skill_package_dict(body, admin_market=admin_market)
    # 返回正文、版本与包
    return content, version, package


def _auth_headers_from_config(
    # 密钥配置字典，含 apiKey/headerName/scheme
    config: dict,
) -> dict[str, str]:
    """由密钥配置组装 MCP 鉴权请求头。

    入参：config 配置。返回值：请求头字典，无 Key 返回空。
    """
    # 无 Key 无鉴权头
    api_key = config.get("apiKey")
    if not api_key:
        return {}
    # 请求头名与方案口径
    header_name = str(config.get("headerName") or "Authorization")
    scheme = config.get("scheme")
    # scheme 为空原样发送，非空拼方案前缀
    value = f"{scheme} {api_key}" if scheme else str(api_key)
    return {header_name: value}


async def test_mcp_connection(
    # 数据库会话，判个人开关与管理员口径
    session: AsyncSession,
    # 当前用户，管理员测试走管理员地址口径
    user: User,
    # 待测试 MCP 配置入参
    body: PluginCreateIn,
    # 来源端
    platform: str,
) -> PluginTestOut:
    """测试 MCP 连通性并列出工具，不落库。

    入参：session、user、body、platform。
    返回值：PluginTestOut，失败 ok=false 加人话原因，
    不假装成功。管理员上架连通复用本接口：管理员走
    管理员地址口径且不受个人开关限制；员工测试受
    个人开关管控，关闭时 403。OAuth 鉴权未授权前
    只能验地址与握手，工具清单可能为空并明示。
    """
    # 首次改密门禁
    _ensure_can_use(user)
    # 管理员口径判定
    is_admin = user.role == "admin"
    # 员工测试受个人插件全局开关管控
    if not is_admin and not await allow_personal_plugins(session):
        raise ApiError(
            403, "forbidden", "管理员已关闭个人插件，不能添加或测试个人插件。"
        )
    # 技能类型不走连通测试
    if body.type != "mcp":
        raise _bad("只有 MCP 连接器需要连通测试", "type")
    # 配置校验，管理员口径 personal=False
    endpoint, config, _oauth_config = await _validate_mcp_config(
        body, personal=not is_admin
    )
    # 开始计时
    started_at = time.monotonic()
    # MCP 客户端，OAuth 未授权时无令牌头
    client = McpClient(
        endpoint,
        body.transport,
        auth_headers=_auth_headers_from_config(config),
    )
    try:
        # 握手并拉工具清单
        tools, truncated = await client.list_tools()
    except McpError as error:
        # 失败如实返回人话原因，OAuth 未授权单独说明
        message = error.message
        if body.authType == "oauth" and error.code == "MCP_AUTH_FAILED":
            message = (
                "服务地址可达但需要 OAuth 授权，完成授权后才能"
                "拉取工具清单。"
            )
        return PluginTestOut(
            ok=False,
            message=message,
            latencyMs=int((time.monotonic() - started_at) * 1000),
        )
    # 工具条目出参，风险分级按 annotations 口径
    tool_outs = [
        ToolOut(
            name=tool.name,
            description=tool.description,
            inputSchema=tool.input_schema,
            riskLevel=classify_tool_risk(tool.to_cache())[0],  # type: ignore[arg-type]
            riskReason=classify_tool_risk(tool.to_cache())[1],
        )
        for tool in tools
    ]
    # 成功说明，截断明示
    message = f"连通成功，共 {len(tools)} 个工具。"
    if truncated:
        message += "工具数量超过上限，只展示前一部分。"
    if body.authType == "oauth":
        message += "OAuth 授权完成后将以你的授权身份调用。"
    # 返回测试结果
    return PluginTestOut(
        ok=True,
        toolNames=[tool.name for tool in tools],
        tools=tool_outs,
        message=message,
        latencyMs=int((time.monotonic() - started_at) * 1000),
    )


async def _fetch_tools_cache(
    # MCP 地址，已校验
    endpoint: str,
    # 传输方式 http/sse
    transport: str,
    # 鉴权请求头
    auth_headers: dict[str, str],
) -> tuple[list[dict], str]:
    """连通拉工具清单缓存，添加与上架前校验用。

    入参：endpoint、transport、auth_headers。
    返回值：(工具缓存列表, 结果说明)。
    异常：连不上抛 400 人话，不落库假装成功；
    OAuth 未授权时返回空清单加说明，授权后刷新。
    """
    # MCP 客户端拉工具
    client = McpClient(endpoint, transport, auth_headers=auth_headers)
    try:
        tools, truncated = await client.list_tools()
    except McpError as error:
        # 鉴权失败且无鉴权头时多为 OAuth 待授权，空清单放行添加
        if error.code == "MCP_AUTH_FAILED" and not auth_headers:
            return [], "等待 OAuth 授权后拉取工具清单"
        # 其余失败明确拒绝添加
        raise _bad(f"MCP 连通失败：{error.message}", "endpointUrl") from None
    # 缓存字典列表
    cache = [tool.to_cache() for tool in tools]
    # 结果说明
    message = f"连通成功，共 {len(tools)} 个工具"
    if truncated:
        message += "（超过上限已截断）"
    # 返回缓存与说明
    return cache, message


async def _create_plugin_row(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，个人插件所有者或上架管理员
    user: User,
    # 创建入参
    body: PluginCreateIn,
    # 来源：market 管理员上架 / personal 个人添加
    kind: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # OAuth 待授权创建时跳过工具拉取失败拦截
    oauth_pending: bool = False,
) -> Plugin:
    """创建插件行并建本人添加关系，个人与上架共用。

    入参：session、user、body、kind、platform、ip、
    oauth_pending。返回值：已提交的 Plugin 行。
    MCP 添加前连通拉工具，不通不落库；技能校验正文
    与包。审计与业务同一事务。
    """
    # 是否管理员市场插件
    admin_market = kind == "market"
    # 当前时间
    now = _now()
    # 插件行基础字段
    plugin = Plugin(
        id=_new_id("plg"),
        name=body.name.strip(),
        description=(body.description or "").strip() or None,
        kind=kind,
        plugin_type=body.type,
        owner_user_id=None if admin_market else user.id,
        mcp_url=None,
        transport=None,
        auth_type="none",
        config_encrypted=None,
        oauth_config_encrypted=None,
        tools_cache=None,
        tools_cached_at=None,
        tool_risk_overrides=(
            body.toolRiskOverrides if admin_market else None
        ),
        skill_content=None,
        skill_version=None,
        skill_package=None,
        builtin_key=None,
        listed=1 if admin_market and body.listed else 0,
        recommended=1 if admin_market and body.recommended else 0,
        enabled=1,
        disabled_by_user_id=None,
        disabled_at=None,
        last_test_status="untested",
        last_test_at=None,
        last_test_message=None,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    if body.type == "mcp":
        # MCP 配置校验，个人口径按 kind 判定
        endpoint, config, oauth_config = await _validate_mcp_config(
            body, personal=not admin_market
        )
        plugin.mcp_url = endpoint
        plugin.transport = body.transport
        plugin.auth_type = body.authType
        # 密钥配置加密入库，无 Key 存空
        plugin.config_encrypted = _encrypt_json(config) if config else None
        plugin.oauth_config_encrypted = (
            _encrypt_json(oauth_config) if oauth_config else None
        )
        # 连通拉工具，OAuth 待授权时空清单放行
        cache, message = await _fetch_tools_cache(
            endpoint,
            body.transport,
            _auth_headers_from_config(config),
        )
        plugin.tools_cache = cache
        plugin.tools_cached_at = now if cache else None
        plugin.last_test_status = "ok" if cache else "untested"
        plugin.last_test_at = now
        plugin.last_test_message = message
    else:
        # 技能配置校验
        content, version, package = _validate_skill_config(
            body, admin_market=admin_market
        )
        plugin.skill_content = content
        plugin.skill_version = version
        plugin.skill_package = package
    # 落库插件行
    session.add(plugin)
    # 个人插件自动建所有者添加关系，市场插件添加时另建；
    # OAuth 待授权个人插件同样建关系承载令牌与状态
    if not admin_market:
        session.add(
            UserPlugin(
                id=_new_id("upl"),
                user_id=user.id,
                plugin_id=plugin.id,
                enabled=1,
                oauth_tokens_encrypted=None,
                oauth_status="pending" if oauth_pending else "none",
                installed_version=plugin.skill_version,
                created_at=now,
                updated_at=now,
                deleted_at=None,
                created_platform=platform,
                updated_platform=platform,
            )
        )
    # 审计：个人添加或管理员上架，不记密钥
    _audit(
        session, user.id,
        "plugins.admin_create" if admin_market else "plugins.personal_create",
        platform, plugin.id, ip,
        {"name": plugin.name, "type": plugin.plugin_type, "kind": kind},
    )
    # 业务与审计同一事务提交
    await session.commit()
    # 返回插件行
    return plugin


async def _user_plugin_map(
    # 数据库会话
    session: AsyncSession,
    # 当前用户 ID
    user_id: str,
    # 插件 ID 列表
    plugin_ids: list[str],
) -> dict[str, UserPlugin]:
    """批量取本人添加关系，列表组装避免逐条查询。

    入参：session、user_id、plugin_ids。
    返回值：插件 ID 到添加关系映射，含已移除行供判定。
    """
    # 空列表直接返回
    if not plugin_ids:
        return {}
    # 批量查询本人关系
    result = await session.execute(
        select(UserPlugin).where(
            UserPlugin.user_id == user_id,
            UserPlugin.plugin_id.in_(plugin_ids),
        )
    )
    # 组装映射
    return {row.plugin_id: row for row in result.scalars().all()}


async def list_market_plugins(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 类型筛选 mcp/skill，可为空
    plugin_type: str | None,
    # 名称搜索关键词，可为空
    keyword: str | None,
    # 页码
    page: int,
    # 每页条数
    page_size: int,
    # 来源端
    platform: str,
) -> dict:
    """插件市场列表，推荐在前，带本人添加状态与全局开关。

    入参：session、user、plugin_type、keyword、page、
    page_size、platform。返回值：分页字典含 items、
    total、page、pageSize、allowPersonalPlugins。
    只下发上架中市场插件，下架项员工市场不可见。
    """
    # 首次改密门禁
    _ensure_can_use(user)
    # 查询条件：市场、上架、未删除、全局启用
    conditions = [
        Plugin.kind == "market",
        Plugin.listed == 1,
        Plugin.deleted_at.is_(None),
    ]
    # 类型筛选
    if plugin_type in ("mcp", "skill"):
        conditions.append(Plugin.plugin_type == plugin_type)
    # 名称关键词搜索
    if keyword and keyword.strip():
        conditions.append(Plugin.name.like(f"%{keyword.strip()}%"))
    # 总数查询
    total = (
        await session.execute(
            select(func.count(Plugin.id)).where(*conditions)
        )
    ).scalar_one()
    # 归一化分页
    size = normalize_page_size(page_size)
    current_page = max(1, page)
    # 本页查询，推荐在前、创建时间正序
    result = await session.execute(
        select(Plugin)
        .where(*conditions)
        .order_by(Plugin.recommended.desc(), Plugin.created_at.asc())
        .offset(page_offset(current_page, size))
        .limit(size)
    )
    # 本页插件行
    plugins = list(result.scalars().all())
    # 本人添加关系映射
    relations = await _user_plugin_map(
        session, user.id, [item.id for item in plugins]
    )
    # 个人插件全局开关下发
    allow_personal = await allow_personal_plugins(session)
    # 组装分页响应
    return {
        "items": [
            _to_out(item, relations.get(item.id), user, allow_personal)
            for item in plugins
        ],
        "total": int(total),
        "page": current_page,
        "pageSize": size,
        "allowPersonalPlugins": allow_personal,
    }


async def list_my_plugins(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 来源端
    platform: str,
) -> dict:
    """我的插件：已添加市场插件加本人个人插件。

    入参：session、user、platform。
    返回值：含 items 与 allowPersonalPlugins 的字典。
    技能自动升级：已装版本落后当前版本时同步为新版。
    """
    # 首次改密门禁
    _ensure_can_use(user)
    # 本人未移除添加关系
    result = await session.execute(
        select(UserPlugin, Plugin)
        .join(Plugin, Plugin.id == UserPlugin.plugin_id)
        .where(
            UserPlugin.user_id == user.id,
            UserPlugin.deleted_at.is_(None),
            Plugin.deleted_at.is_(None),
        )
        .order_by(Plugin.plugin_type.asc(), UserPlugin.created_at.asc())
    )
    # 关系与插件行对
    pairs = list(result.all())
    # 技能自动升级同步已装版本
    changed = False
    for relation, plugin in pairs:
        if (
            plugin.plugin_type == "skill"
            and plugin.skill_version
            and relation.installed_version != plugin.skill_version
        ):
            relation.installed_version = plugin.skill_version
            relation.updated_at = _now()
            changed = True
    # 有升级同步才提交
    if changed:
        await session.commit()
    # 个人开关
    allow_personal = await allow_personal_plugins(session)
    # 组装响应，个人插件详情口径下发正文与地址
    return {
        "items": [
            _to_out(plugin, relation, user, allow_personal, detail=True)
            for relation, plugin in pairs
        ],
        "allowPersonalPlugins": allow_personal,
    }


async def _get_plugin(
    # 数据库会话
    session: AsyncSession,
    # 插件 ID
    plugin_id: str,
) -> Plugin:
    """取未删除插件行，不存在抛 404。

    入参：session、plugin_id。返回值：Plugin 行。
    """
    # 按 ID 查未删除行
    result = await session.execute(
        select(Plugin).where(
            Plugin.id == plugin_id, Plugin.deleted_at.is_(None)
        )
    )
    # 取行判空
    plugin = result.scalar_one_or_none()
    if plugin is None:
        raise _not_found()
    return plugin


async def _get_relation(
    # 数据库会话
    session: AsyncSession,
    # 用户 ID
    user_id: str,
    # 插件 ID
    plugin_id: str,
) -> UserPlugin | None:
    """取本人添加关系，含已移除行，无关系返回 None。

    入参：session、user_id、plugin_id。返回值：关系或 None。
    """
    # 按用户与插件查关系
    result = await session.execute(
        select(UserPlugin).where(
            UserPlugin.user_id == user_id,
            UserPlugin.plugin_id == plugin_id,
        )
    )
    return result.scalar_one_or_none()


async def add_market_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 市场插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """添加市场插件，添加后默认启用。

    入参：session、user、plugin_id、platform、ip。
    返回值：添加后的 PluginOut。
    异常：下架或不存在 404，已添加 409。
    """
    # 门禁与来源端归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件行
    plugin = await _get_plugin(session, plugin_id)
    # 只许添加上架中市场插件
    if plugin.kind != "market" or not plugin.listed:
        raise _not_found()
    # 已有关系判定
    relation = await _get_relation(session, user.id, plugin_id)
    # 已添加未移除冲突
    if relation is not None and relation.deleted_at is None:
        raise ApiError(409, "conflict", "已添加过该插件。")
    # 当前时间
    now = _now()
    if relation is None:
        # 新建添加关系，默认启用，技能记当前版本
        relation = UserPlugin(
            id=_new_id("upl"),
            user_id=user.id,
            plugin_id=plugin_id,
            enabled=1,
            oauth_tokens_encrypted=None,
            oauth_status="none",
            installed_version=plugin.skill_version,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        session.add(relation)
    else:
        # 移除后再添加复活同一行，保留 OAuth 令牌
        relation.deleted_at = None
        relation.enabled = 1
        relation.installed_version = plugin.skill_version
        relation.updated_at = now
        relation.updated_platform = platform
    # 审计添加动作
    _audit(
        session, user.id, "plugins.add", platform, plugin_id, ip,
        {"name": plugin.name},
    )
    # 提交
    await session.commit()
    # 返回添加后条目
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        detail=True,
    )


async def remove_my_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """移除已添加市场插件，逻辑删除保留记录。

    入参：session、user、plugin_id、platform、ip。
    返回值：无。个人插件删除走 delete_personal_plugin。
    异常：未添加或个人插件走错接口抛 404。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    # 个人插件不走移除接口，未添加同样 404
    if (
        plugin.kind != "market"
        or relation is None
        or relation.deleted_at is not None
    ):
        raise _not_found()
    # 逻辑删除关系，OAuth 令牌保留供再添加复用
    relation.deleted_at = _now()
    relation.updated_at = _now()
    relation.updated_platform = platform
    # 审计移除
    _audit(session, user.id, "plugins.remove", platform, plugin_id, ip,
           {"name": plugin.name})
    # 提交
    await session.commit()


async def set_plugin_enabled(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # true 启用 false 停用
    enabled: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """启用或停用本人已添加插件。

    入参：session、user、plugin_id、enabled、platform、ip。
    返回值：更新后的 PluginOut。被管理员停用、下架或
    全局关闭期间本人开关可改但有效可用性仍为停用，
    出参 enabledByMe 与 unusableReason 如实下发。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    # 未添加不可启停，他人个人插件同样 404
    if relation is None or relation.deleted_at is not None:
        raise _not_found()
    if plugin.kind == "personal" and plugin.owner_user_id != user.id:
        raise _not_found()
    # 更新本人开关
    relation.enabled = 1 if enabled else 0
    relation.updated_at = _now()
    relation.updated_platform = platform
    # 审计启停
    _audit(
        session, user.id,
        "plugins.enable" if enabled else "plugins.disable",
        platform, plugin_id, ip, {"name": plugin.name},
    )
    # 提交并返回
    await session.commit()
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        detail=True,
    )


async def create_personal_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 创建入参，MCP 或技能
    body: PluginCreateIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """添加个人插件，MCP 与 Skills 仅本人可用。

    入参：session、user、body、platform、ip。
    返回值：已添加并启用的 PluginOut。
    异常：全局开关关闭 403，配置不合法或 MCP 不通 400。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 全局开关关闭拒绝新增
    if not await allow_personal_plugins(session):
        raise ApiError(
            403, "forbidden", "管理员已关闭个人插件，不能添加个人插件。"
        )
    # 创建插件行与所有者关系
    plugin = await _create_plugin_row(
        session, user, body, kind="personal", platform=platform, ip=ip
    )
    # 取所有者关系组装出参
    relation = await _get_relation(session, user.id, plugin.id)
    return _to_out(plugin, relation, user, True, detail=True)


async def _patch_plugin_row(
    # 数据库会话
    session: AsyncSession,
    # 操作用户，个人所有者或管理员
    user: User,
    # 插件行
    plugin: Plugin,
    # 修改入参
    body: PluginPatchIn,
    # 是否管理员市场插件
    admin_market: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> Plugin:
    """修改插件行，个人编辑与管理员修改共用。

    入参：session、user、plugin、body、admin_market、
    platform、ip。返回值：已提交插件行。
    地址或鉴权变更后重新连通拉工具，不通不落库；
    技能版本正文变更后员工自动升级；下架通知已添加员工。
    """
    # 传了的字段集合，区分不传与传空串清除
    fields = body.model_fields_set
    # 当前时间
    now = _now()
    # 是否需要重新连通拉工具
    need_refetch = False
    # 名称修改
    if "name" in fields and body.name is not None:
        if not body.name.strip():
            raise _bad("插件名称不能为空", "name")
        plugin.name = body.name.strip()
    # 说明修改，空串清除
    if "description" in fields and body.description is not None:
        plugin.description = body.description.strip() or None
    if plugin.plugin_type == "mcp":
        # 地址、传输、鉴权变更判定
        if "endpointUrl" in fields and body.endpointUrl is not None:
            plugin.mcp_url = body.endpointUrl.strip()
            need_refetch = True
        if "transport" in fields and body.transport is not None:
            plugin.transport = body.transport
            need_refetch = True
        if "authType" in fields and body.authType is not None:
            plugin.auth_type = body.authType
            need_refetch = True
        # 密钥修改：不传不改、空串清除、非空更换
        if "apiKey" in fields and body.apiKey is not None:
            config = _decrypt_json(plugin.config_encrypted)
            if body.apiKey.strip():
                config["apiKey"] = body.apiKey.strip()
                config.setdefault("headerName", "Authorization")
                config.setdefault("scheme", "Bearer")
            else:
                config.pop("apiKey", None)
            plugin.config_encrypted = _encrypt_json(config) if config else None
            need_refetch = True
        # 请求头口径修改
        if "apiKeyHeader" in fields and body.apiKeyHeader is not None:
            config = _decrypt_json(plugin.config_encrypted)
            config["headerName"] = body.apiKeyHeader.strip() or "Authorization"
            plugin.config_encrypted = _encrypt_json(config)
            need_refetch = True
        if "apiKeyScheme" in fields and body.apiKeyScheme is not None:
            config = _decrypt_json(plugin.config_encrypted)
            config["scheme"] = body.apiKeyScheme
            plugin.config_encrypted = _encrypt_json(config)
            need_refetch = True
        # OAuth 配置整体替换，密钥不传保留旧值
        oauth_in = _oauth_config_in(body)
        if oauth_in is not None:
            # 旧配置取密钥兜底
            old_oauth = _decrypt_json(plugin.oauth_config_encrypted)
            # 组装新配置并校验地址
            merged = PluginCreateIn(
                name=plugin.name,
                type="mcp",
                endpointUrl=plugin.mcp_url,
                transport=plugin.transport or "http",  # type: ignore[arg-type]
                authType="oauth",
                oauth={
                    "authorizationUrl": oauth_in.authorizationUrl
                    or old_oauth.get("authorizationUrl"),
                    "tokenUrl": oauth_in.tokenUrl or old_oauth.get("tokenUrl"),
                    "clientId": oauth_in.clientId or old_oauth.get("clientId"),
                    "clientSecret": oauth_in.clientSecret
                    or old_oauth.get("clientSecret"),
                    "scopes": oauth_in.scopes
                    if oauth_in.scopes is not None
                    else old_oauth.get("scopes"),
                },
            )
            _endpoint, _config, oauth_config = await _validate_mcp_config(
                merged, personal=not admin_market
            )
            plugin.oauth_config_encrypted = (
                _encrypt_json(oauth_config) if oauth_config else None
            )
            need_refetch = True
        # 地址与鉴权最终校验加重新连通
        if need_refetch:
            # 组装校验入参，密钥从已存配置取
            stored_config = _decrypt_json(plugin.config_encrypted)
            check_body = PluginCreateIn(
                name=plugin.name,
                type="mcp",
                endpointUrl=plugin.mcp_url,
                transport=plugin.transport or "http",  # type: ignore[arg-type]
                authType=plugin.auth_type,  # type: ignore[arg-type]
                apiKey=stored_config.get("apiKey"),
                apiKeyHeader=stored_config.get("headerName"),
                apiKeyScheme=stored_config.get("scheme"),
                oauth=_decrypt_json(plugin.oauth_config_encrypted) or None,
            )
            endpoint, _config, _oauth = await _validate_mcp_config(
                check_body, personal=not admin_market
            )
            plugin.mcp_url = endpoint
            # 重新拉工具清单，OAuth 已授权令牌在调用层刷新，
            # 这里无令牌时空清单不覆盖旧缓存
            cache, message = await _fetch_tools_cache(
                endpoint,
                plugin.transport or "http",
                _auth_headers_from_config(stored_config),
            )
            if cache or plugin.auth_type != "oauth":
                plugin.tools_cache = cache
                plugin.tools_cached_at = now if cache else None
            plugin.last_test_status = "ok" if cache else plugin.last_test_status
            plugin.last_test_at = now
            plugin.last_test_message = message
    else:
        # 技能正文修改
        if "skillContent" in fields and body.skillContent is not None:
            if not body.skillContent.strip():
                raise _bad("技能说明正文不能为空", "skillContent")
            plugin.skill_content = body.skillContent.strip()
        # 技能版本修改
        version = body.version or body.skillVersion
        if version is not None:
            if not _VERSION_PATTERN.match(version.strip()):
                raise _bad("技能版本号格式不正确，如 1.0.0", "version")
            plugin.skill_version = version.strip()
        # 技能包或扁平脚本修改
        if (
            "skillPackage" in fields
            or "scriptContent" in fields
            or "scriptLanguage" in fields
        ):
            # 以现有包为底组装，扁平脚本覆盖入口
            patch_body = PluginCreateIn(
                name=plugin.name,
                type="skill",
                skillContent=plugin.skill_content,
                skillPackage=body.skillPackage,
                scriptLanguage=body.scriptLanguage,
                scriptContent=body.scriptContent,
            )
            # 未传结构化包时保留现有包内容作底
            if body.skillPackage is None and plugin.skill_package:
                from app.modules.plugins.schemas import SkillPackageIn

                patch_body.skillPackage = SkillPackageIn(
                    **{
                        key: value
                        for key, value in plugin.skill_package.items()
                        if key in SkillPackageIn.model_fields
                    }
                )
            plugin.skill_package = _skill_package_dict(
                patch_body, admin_market=admin_market
            )
    # 管理员专属字段
    was_listed = bool(plugin.listed)
    if admin_market:
        if "recommended" in fields and body.recommended is not None:
            plugin.recommended = 1 if body.recommended else 0
        if "listed" in fields and body.listed is not None:
            plugin.listed = 1 if body.listed else 0
        if "toolRiskOverrides" in fields:
            plugin.tool_risk_overrides = body.toolRiskOverrides
    # 更新标记
    plugin.updated_at = now
    plugin.updated_platform = platform
    # 下架通知已添加员工，立即停用明示
    if admin_market and was_listed and not plugin.listed:
        await _notify_plugin_users(
            session, plugin, platform,
            title=f"插件「{plugin.name}」已下架",
            body="该插件已下架，你已添加的该插件已自动停用。",
        )
    # 审计修改，不记密钥
    _audit(
        session, user.id,
        "plugins.admin_update" if admin_market else "plugins.personal_update",
        platform, plugin.id, ip,
        {"name": plugin.name, "fields": sorted(fields)},
    )
    # 提交并返回
    await session.commit()
    return plugin


async def _notify_plugin_users(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 插件行
    plugin: Plugin,
    # 来源端
    platform: str,
    # 通知标题
    title: str,
    # 通知正文
    body: str,
) -> int:
    """通知全部已添加该插件的用户，只 add 不提交。

    入参：session、plugin、platform、title、body。
    返回值：通知条数。
    """
    # 查未移除添加关系用户
    result = await session.execute(
        select(UserPlugin.user_id).where(
            UserPlugin.plugin_id == plugin.id,
            UserPlugin.deleted_at.is_(None),
        )
    )
    # 逐个写通知
    count = 0
    for (user_id,) in result.all():
        create_notification(
            session, user_id, "plugin_disabled", title, body,
            "plugin", plugin.id, platform,
        )
        count += 1
    return count


async def update_personal_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 个人插件 ID
    plugin_id: str,
    # 修改入参
    body: PluginPatchIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """编辑本人个人插件，MCP 与技能共用。

    入参：session、user、plugin_id、body、platform、ip。
    返回值：修改后的 PluginOut。非本人或市场插件 404。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件并判本人个人
    plugin = await _get_plugin(session, plugin_id)
    if plugin.kind != "personal" or plugin.owner_user_id != user.id:
        raise _not_found()
    # 修改行
    plugin = await _patch_plugin_row(
        session, user, plugin, body,
        admin_market=False, platform=platform, ip=ip,
    )
    # 返回条目
    relation = await _get_relation(session, user.id, plugin_id)
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        detail=True,
    )


async def delete_personal_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 个人插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """删除本人个人插件，逻辑删除且密钥令牌作废。

    入参：session、user、plugin_id、platform、ip。
    返回值：无。非本人或市场插件 404。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件判本人个人
    plugin = await _get_plugin(session, plugin_id)
    if plugin.kind != "personal" or plugin.owner_user_id != user.id:
        raise _not_found()
    # 当前时间
    now = _now()
    # 逻辑删除并清空密钥与 OAuth 配置
    plugin.deleted_at = now
    plugin.config_encrypted = None
    plugin.oauth_config_encrypted = None
    plugin.updated_at = now
    plugin.updated_platform = platform
    # 所有者关系同步移除并清空令牌
    relation = await _get_relation(session, user.id, plugin_id)
    if relation is not None:
        relation.deleted_at = now
        relation.oauth_tokens_encrypted = None
        relation.oauth_status = "none"
        relation.updated_at = now
    # 审计删除
    _audit(session, user.id, "plugins.personal_delete", platform,
           plugin_id, ip, {"name": plugin.name})
    # 提交
    await session.commit()


async def list_admin_plugins(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 类型筛选
    plugin_type: str | None,
    # 名称关键词
    keyword: str | None,
    # 页码
    page: int,
    # 每页条数
    page_size: int,
    # 来源端
    platform: str,
) -> dict:
    """管理员插件全量列表，含已下架项。

    入参：session、user、plugin_type、keyword、page、
    page_size、platform。返回值：分页字典含
    allowPersonalPlugins。非管理员 403。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    # 条件：市场插件未删除，含下架
    conditions = [Plugin.kind == "market", Plugin.deleted_at.is_(None)]
    if plugin_type in ("mcp", "skill"):
        conditions.append(Plugin.plugin_type == plugin_type)
    if keyword and keyword.strip():
        conditions.append(Plugin.name.like(f"%{keyword.strip()}%"))
    # 总数
    total = (
        await session.execute(
            select(func.count(Plugin.id)).where(*conditions)
        )
    ).scalar_one()
    # 分页查询，上架在前、推荐在前
    size = normalize_page_size(page_size)
    current_page = max(1, page)
    result = await session.execute(
        select(Plugin)
        .where(*conditions)
        .order_by(
            Plugin.listed.desc(),
            Plugin.recommended.desc(),
            Plugin.created_at.asc(),
        )
        .offset(page_offset(current_page, size))
        .limit(size)
    )
    plugins = list(result.scalars().all())
    relations = await _user_plugin_map(
        session, user.id, [item.id for item in plugins]
    )
    allow_personal = await allow_personal_plugins(session)
    # 管理员视角下发完整地址与技能正文供编辑
    return {
        "items": [
            _to_out(
                item, relations.get(item.id), user, allow_personal,
                admin_view=True, detail=True,
            )
            for item in plugins
        ],
        "total": int(total),
        "page": current_page,
        "pageSize": size,
        "allowPersonalPlugins": allow_personal,
    }


async def create_admin_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 上架入参
    body: PluginCreateIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """管理员上架 MCP 或 Skill 到市场。

    入参：session、user、body、platform、ip。
    返回值：已上架 PluginOut。非管理员 403，
    同名市场插件冲突 409，MCP 不通不落库。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    platform = _normalize_platform(platform)
    # 市场同名同类型冲突校验
    existing = (
        await session.execute(
            select(Plugin.id).where(
                Plugin.kind == "market",
                Plugin.plugin_type == body.type,
                Plugin.name == body.name.strip(),
                Plugin.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(409, "conflict", "市场已有同名同类型插件。")
    # 创建上架行
    plugin = await _create_plugin_row(
        session, user, body, kind="market", platform=platform, ip=ip
    )
    # 管理员视角返回
    return _to_out(
        plugin, None, user, await allow_personal_plugins(session),
        admin_view=True, detail=True,
    )


async def update_admin_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 上架插件 ID
    plugin_id: str,
    # 修改入参
    body: PluginPatchIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """管理员修改上架插件，含上下架与技能新版发布。

    入参：session、user、plugin_id、body、platform、ip。
    返回值：修改后的 PluginOut。下架后已添加立即
    不可调用并通知员工，技能新版员工自动升级。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    platform = _normalize_platform(platform)
    # 取市场插件行
    plugin = await _get_plugin(session, plugin_id)
    if plugin.kind != "market":
        raise _not_found()
    # 修改行
    plugin = await _patch_plugin_row(
        session, user, plugin, body,
        admin_market=True, platform=platform, ip=ip,
    )
    # 管理员视角返回，带本人添加关系
    relation = await _get_relation(session, user.id, plugin_id)
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        admin_view=True, detail=True,
    )


async def delete_admin_plugin(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 上架插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """管理员删除上架插件，逻辑删除并下架通知员工。

    入参：session、user、plugin_id、platform、ip。
    返回值：无。已添加立即不可调用，记录保留审计。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    platform = _normalize_platform(platform)
    # 取市场插件
    plugin = await _get_plugin(session, plugin_id)
    if plugin.kind != "market":
        raise _not_found()
    # 通知已添加员工
    await _notify_plugin_users(
        session, plugin, platform,
        title=f"插件「{plugin.name}」已删除",
        body="该插件已被管理员删除，你已添加的该插件已自动停用。",
    )
    # 逻辑删除下架并清空密钥
    now = _now()
    plugin.deleted_at = now
    plugin.listed = 0
    plugin.config_encrypted = None
    plugin.oauth_config_encrypted = None
    plugin.updated_at = now
    plugin.updated_platform = platform
    # 审计删除
    _audit(session, user.id, "plugins.admin_delete", platform,
           plugin_id, ip, {"name": plugin.name})
    # 提交
    await session.commit()


async def list_admin_personal_plugins(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 类型筛选
    plugin_type: str | None,
    # 名称关键词
    keyword: str | None,
    # 页码
    page: int,
    # 每页条数
    page_size: int,
    # 来源端
    platform: str,
) -> dict:
    """全企业个人插件清单，含添加人，不含密钥。

    入参：session、user、plugin_type、keyword、page、
    page_size、platform。返回值：分页字典。
    只下发域名标签，不下发完整内网路径与技能正文。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    # 条件：个人插件未删除
    conditions = [Plugin.kind == "personal", Plugin.deleted_at.is_(None)]
    if plugin_type in ("mcp", "skill"):
        conditions.append(Plugin.plugin_type == plugin_type)
    if keyword and keyword.strip():
        conditions.append(Plugin.name.like(f"%{keyword.strip()}%"))
    # 总数
    total = (
        await session.execute(
            select(func.count(Plugin.id)).where(*conditions)
        )
    ).scalar_one()
    # 分页查询，最新添加在前
    size = normalize_page_size(page_size)
    current_page = max(1, page)
    result = await session.execute(
        select(Plugin)
        .where(*conditions)
        .order_by(Plugin.created_at.desc())
        .offset(page_offset(current_page, size))
        .limit(size)
    )
    plugins = list(result.scalars().all())
    # 添加人姓名批量查询
    owner_ids = [item.owner_user_id for item in plugins if item.owner_user_id]
    owner_names: dict[str, str] = {}
    if owner_ids:
        owner_result = await session.execute(
            select(User.id, User.display_name, User.email).where(
                User.id.in_(owner_ids)
            )
        )
        for owner_id, display_name, email in owner_result.all():
            owner_names[owner_id] = display_name or email or ""
    # 所有者关系映射，启停与 OAuth 状态以所有者为准
    relations: dict[str, UserPlugin] = {}
    if plugins:
        relation_result = await session.execute(
            select(UserPlugin).where(
                UserPlugin.plugin_id.in_([item.id for item in plugins]),
                UserPlugin.deleted_at.is_(None),
            )
        )
        for relation in relation_result.scalars().all():
            # 只取所有者关系
            plugin_row = next(
                item for item in plugins if item.id == relation.plugin_id
            )
            if relation.user_id == plugin_row.owner_user_id:
                relations[relation.plugin_id] = relation
    allow_personal = await allow_personal_plugins(session)
    # 组装清单，管理员清单不下发完整地址与正文
    items = []
    for item in plugins:
        # 以所有者视角判定可用性，出参 owner 带添加人
        owner_user = User(
            id=item.owner_user_id or "",
            email="",
            password_hash="",
            role="employee",
            status="active",
        )
        out = _to_out(
            item, relations.get(item.id), owner_user, allow_personal,
            owner_name=owner_names.get(item.owner_user_id or "", ""),
            admin_view=False, detail=False,
        )
        # 清单只留域名标签，完整地址与正文不下发
        out.endpointUrl = None
        out.skillContent = None
        out.scriptContent = None
        items.append(out)
    return {
        "items": items,
        "total": int(total),
        "page": current_page,
        "pageSize": size,
        "allowPersonalPlugins": allow_personal,
    }


async def set_admin_personal_disabled(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员
    user: User,
    # 个人插件 ID
    plugin_id: str,
    # true 停用 false 恢复
    disabled: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """管理员单独停用或恢复某个人插件并通知添加人。

    入参：session、user、plugin_id、disabled、platform、ip。
    返回值：停用或恢复后的 PluginOut。
    停用立即生效；恢复后按添加人原启停与全局开关判定。
    """
    # 门禁与管理员校验
    _ensure_can_use(user)
    _ensure_admin(user)
    platform = _normalize_platform(platform)
    # 取个人插件
    plugin = await _get_plugin(session, plugin_id)
    if plugin.kind != "personal":
        raise _not_found()
    # 当前时间
    now = _now()
    if disabled:
        plugin.disabled_by_user_id = user.id
        plugin.disabled_at = now
    else:
        plugin.disabled_by_user_id = None
        plugin.disabled_at = None
    plugin.updated_at = now
    plugin.updated_platform = platform
    # 通知添加人
    if plugin.owner_user_id:
        create_notification(
            session, plugin.owner_user_id, "plugin_disabled",
            f"个人插件「{plugin.name}」已被管理员{'停用' if disabled else '恢复'}",
            (
                "该个人插件已立即停用，AI 不再调用。"
                if disabled
                else "该个人插件已恢复，可按你原启停状态使用。"
            ),
            "plugin", plugin.id, platform,
        )
    # 审计停用或恢复
    _audit(
        session, user.id,
        "plugins.admin_disable_personal" if disabled
        else "plugins.admin_enable_personal",
        platform, plugin_id, ip, {"name": plugin.name},
    )
    # 提交
    await session.commit()
    # 以所有者关系组装返回
    relation = None
    if plugin.owner_user_id:
        relation = await _get_relation(session, plugin.owner_user_id, plugin_id)
    owner_user = User(
        id=plugin.owner_user_id or "", email="", password_hash="",
        role="employee", status="active",
    )
    return _to_out(
        plugin, relation, owner_user,
        await allow_personal_plugins(session),
    )


async def on_personal_plugins_disabled(
    # 数据库会话，与企业设置修改同一事务
    session: AsyncSession,
    # 操作管理员
    admin: User,
    # 来源端
    platform: str,
) -> int:
    """全局关闭个人插件时通知全部个人插件所有者。

    入参：session、admin、platform。返回值：通知人数。
    停用本身由可用性判定即时生效不改各行开关，
    重开后自动恢复；本函数只发通知，调用方同一事务提交。
    内部接口：模型域企业设置修改时延迟调用。
    """
    # 查全部个人插件所有者去重
    result = await session.execute(
        select(Plugin.owner_user_id)
        .where(
            Plugin.kind == "personal",
            Plugin.deleted_at.is_(None),
            Plugin.owner_user_id.is_not(None),
        )
        .distinct()
    )
    # 逐个通知
    count = 0
    for (owner_id,) in result.all():
        create_notification(
            session, owner_id, "plugin_disabled",
            "个人插件已被管理员全局关闭",
            "你的个人插件已立即停用，AI 不再调用；管理员重新开启后自动恢复。",
            "plugin", None, platform,
        )
        count += 1
    return count


def _oauth_redirect_uri() -> str:
    """OAuth 回调地址，由公开基址拼固定路径。

    入参：无。返回值：完整回调地址。
    异常：未配置公开基址抛 400 人话，提示管理员配置
    PLUGIN_PUBLIC_BASE_URL 或 SHARE_BASE_URL。
    """
    # 公开基址优先插件专用，其次分享基址
    base = (get_settings().plugin_public_base_url or get_settings().share_base_url)
    base = (base or "").strip().rstrip("/")
    if not base:
        raise _bad(
            "服务端未配置公开访问地址，OAuth 回调无法生成，"
            "请联系管理员配置。",
            "oauth",
        )
    return f"{base}/api/v1/plugins/oauth/callback"


async def _start_oauth_for(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件行
    plugin: Plugin,
    # 本人添加关系
    relation: UserPlugin,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> OAuthStartOut:
    """发起 OAuth 授权，生成 state 与 PKCE 挑战。

    入参：session、user、plugin、relation、platform、ip。
    返回值：OAuthStartOut，含授权链接与插件条目。
    state 原值只经链接下发，库里存哈希；校验器加密入库。
    """
    # 必须 OAuth 鉴权且配置齐全
    if plugin.auth_type != "oauth":
        raise _bad("该插件不是 OAuth 鉴权", "authType")
    # 解密 OAuth 配置
    oauth_config = _decrypt_json(plugin.oauth_config_encrypted)
    if not oauth_config.get("authorizationUrl") or not oauth_config.get("clientId"):
        raise _bad("OAuth 配置不完整，请补齐授权地址与 client_id", "oauth")
    # 生成 state 与 PKCE 校验器
    state = new_state()
    verifier = new_code_verifier()
    # 回调地址
    redirect_uri = _oauth_redirect_uri()
    # 当前时间与过期时间
    now = _now()
    expires_at = now + timedelta(
        minutes=get_settings().plugin_oauth_state_expire_minutes
    )
    # 落授权状态行，哈希存 state
    session.add(
        PluginOAuthState(
            id=_new_id("pos"),
            user_id=user.id,
            plugin_id=plugin.id,
            state_hash=hash_state(state),
            code_verifier_encrypted=encrypt_secret(verifier),
            redirect_uri=redirect_uri,
            expires_at=expires_at,
            used_at=None,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
    )
    # 本人关系标记待授权
    relation.oauth_status = "pending"
    relation.updated_at = now
    relation.updated_platform = platform
    # 审计发起授权，不记 state
    _audit(session, user.id, "plugins.oauth_start", platform,
           plugin.id, ip, {"name": plugin.name})
    # 提交
    await session.commit()
    # 组装授权链接
    authorization_url = build_authorization_url(
        oauth_config,
        redirect_uri,
        state,
        code_challenge_s256(verifier),
    )
    # 返回授权信息与插件条目
    return OAuthStartOut(
        pluginId=plugin.id,
        authorizationUrl=authorization_url,
        state=state,
        expiresAt=_iso_utc(expires_at),
        plugin=_to_out(
            plugin, relation, user, await allow_personal_plugins(session),
            detail=True,
        ),
    )


async def start_personal_oauth(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 个人 MCP 创建入参，OAuth 鉴权
    body: PluginCreateIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> OAuthStartOut:
    """新建个人 MCP 并发起 OAuth 授权。

    入参：session、user、body、platform、ip。
    返回值：OAuthStartOut，先建待授权记录再发授权链接，
    前端轮询状态接口确认授权完成。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 全局开关关闭拒绝
    if not await allow_personal_plugins(session):
        raise ApiError(
            403, "forbidden", "管理员已关闭个人插件，不能添加个人插件。"
        )
    # 必须 OAuth 鉴权 MCP
    if body.type != "mcp" or body.authType != "oauth":
        raise _bad("该接口只用于 OAuth 鉴权的个人 MCP", "authType")
    # 先建待授权个人插件记录，连通失败不落库
    plugin = await _create_plugin_row(
        session, user, body, kind="personal",
        platform=platform, ip=ip, oauth_pending=True,
    )
    # 取所有者关系发起授权
    relation = await _get_relation(session, user.id, plugin.id)
    if relation is None:
        raise ApiError(500, "internal_error", "个人插件创建失败，请重试。")
    return await _start_oauth_for(session, user, plugin, relation, platform, ip)


async def restart_oauth(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID，个人本人或已添加市场插件
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> OAuthStartOut:
    """已有插件重新发起 OAuth 授权。

    入参：session、user、plugin_id、platform、ip。
    返回值：OAuthStartOut。个人插件限本人，
    市场插件须已添加；未添加市场插件提示先添加。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    # 个人插件限本人
    if plugin.kind == "personal" and plugin.owner_user_id != user.id:
        raise _not_found()
    # 须有未移除添加关系
    if relation is None or relation.deleted_at is not None:
        raise _bad("请先添加该插件，再进行 OAuth 授权", "pluginId")
    # 发起授权
    return await _start_oauth_for(session, user, plugin, relation, platform, ip)


async def get_oauth_status(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
) -> OAuthStatusOut:
    """查询本人 OAuth 授权状态，前端轮询用。

    入参：session、user、plugin_id、platform。
    返回值：OAuthStatusOut，状态与人话说明及插件条目。
    """
    # 门禁
    _ensure_can_use(user)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    if plugin.kind == "personal" and plugin.owner_user_id != user.id:
        raise _not_found()
    # 无关系按未授权
    status = relation.oauth_status if relation is not None else "none"
    # 状态人话说明
    messages = {
        "none": "尚未进行 OAuth 授权。",
        "pending": "等待在授权页面完成授权。",
        "authorized": "已授权，可正常调用。",
        "expired": "授权已过期，请重新授权。",
        "failed": "授权失败，请重新授权。",
    }
    # 返回状态与插件条目
    return OAuthStatusOut(
        status=status,  # type: ignore[arg-type]
        message=messages.get(status, ""),
        plugin=(
            _to_out(
                plugin, relation, user,
                await allow_personal_plugins(session), detail=True,
            )
            if relation is not None
            else None
        ),
    )


async def handle_oauth_callback(
    # 数据库会话
    session: AsyncSession,
    # 授权码
    code: str,
    # 授权 state 原值
    state: str,
    # 来源端，浏览器跳转记 web
    platform: str,
    # 操作 IP
    ip: str | None,
) -> dict:
    """处理 OAuth 回调，换令牌加密入库。

    入参：session、code、state、platform、ip。
    返回值：{ok, pluginId, message}。
    无登录态，靠 state 哈希绑定用户与插件；
    state 过期、已用或不匹配明确失败不落令牌。
    """
    # 参数必填
    if not code or not state:
        raise _bad("授权回调参数不完整", "state")
    platform = _normalize_platform(platform)
    # 按 state 哈希查授权状态行
    result = await session.execute(
        select(PluginOAuthState).where(
            PluginOAuthState.state_hash == hash_state(state)
        )
    )
    state_row = result.scalar_one_or_none()
    # 不存在或已用防重放
    if state_row is None or state_row.used_at is not None:
        raise ApiError(400, "oauth_state_invalid", "授权链接已失效，请重新发起授权。")
    # 过期判定
    if state_row.expires_at < _now():
        raise ApiError(400, "oauth_state_expired", "授权链接已过期，请重新发起授权。")
    # 取插件与关系
    plugin = await _get_plugin(session, state_row.plugin_id)
    relation = await _get_relation(session, state_row.user_id, plugin.id)
    if relation is None:
        raise ApiError(400, "oauth_state_invalid", "授权记录已失效，请重新发起授权。")
    # 解密 OAuth 配置与 PKCE 校验器
    oauth_config = _decrypt_json(plugin.oauth_config_encrypted)
    try:
        verifier = decrypt_secret(state_row.code_verifier_encrypted)
    except Exception:
        raise ApiError(500, "internal_error", "授权校验失败，请重新发起授权。") from None
    # 令牌地址调用前复检 SSRF，个人口径从严
    token_url = await validate_plugin_url(
        oauth_config.get("tokenUrl") or "",
        personal=plugin.kind == "personal",
        field="oauth.tokenUrl",
    )
    # 授权码换令牌
    try:
        # 令牌地址复检结果写回配置，防配置被改绕过
        oauth_config["tokenUrl"] = token_url
        tokens = await exchange_code(
            oauth_config,
            code,
            state_row.redirect_uri,
            verifier,
        )
    except McpError as error:
        # 换令牌失败标记关系失败并审计
        relation.oauth_status = "failed"
        relation.updated_at = _now()
        _audit(session, state_row.user_id, "plugins.oauth_failed",
               platform, plugin.id, ip, {"reason": error.code})
        await session.commit()
        raise ApiError(400, error.code.lower(), error.message) from None
    # 令牌加密入库，状态已授权，state 标记已用
    now = _now()
    relation.oauth_tokens_encrypted = _encrypt_json(tokens)
    relation.oauth_status = "authorized"
    relation.updated_at = now
    state_row.used_at = now
    # 审计授权成功，不记令牌
    _audit(session, state_row.user_id, "plugins.oauth_authorized",
           platform, plugin.id, ip, {"name": plugin.name})
    # 提交后尝试刷新工具清单，失败不回滚授权
    await session.commit()
    try:
        await _refresh_tools_with_relation(session, plugin, relation)
    except Exception:
        # 工具刷新失败保留授权，调用时再刷新或提示
        pass
    # 返回成功
    return {
        "ok": True,
        "pluginId": plugin.id,
        "message": "授权成功，可返回随应AI继续使用。",
    }


async def disconnect_oauth(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """断开本人 OAuth 授权，令牌作废。

    入参：session、user、plugin_id、platform、ip。
    返回值：断开后的 PluginOut。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    if plugin.kind == "personal" and plugin.owner_user_id != user.id:
        raise _not_found()
    if relation is None or relation.deleted_at is not None:
        raise _not_found()
    # 清空令牌状态回未授权
    relation.oauth_tokens_encrypted = None
    relation.oauth_status = "none"
    relation.updated_at = _now()
    relation.updated_platform = platform
    # 审计断开
    _audit(session, user.id, "plugins.oauth_disconnect", platform,
           plugin_id, ip, {"name": plugin.name})
    # 提交并返回
    await session.commit()
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        detail=True,
    )


async def _oauth_access_token(
    # 数据库会话，刷新后回写
    session: AsyncSession,
    # 插件行
    plugin: Plugin,
    # 本人添加关系
    relation: UserPlugin,
) -> str:
    """取可用 OAuth 访问令牌，过期自动刷新。

    入参：session、plugin、relation。返回值：访问令牌。
    异常：未授权、刷新失败抛 400 人话并标记状态。
    内部接口：工具执行与刷新清单时调用。
    """
    # 未授权直接提示
    tokens = _decrypt_json(relation.oauth_tokens_encrypted)
    if not tokens.get("accessToken"):
        raise _bad(
            f"插件「{plugin.name}」尚未完成 OAuth 授权，请先授权。",
            "oauth",
        )
    # 未过期直接用
    if not token_expired(tokens):
        return str(tokens["accessToken"])
    # 无刷新令牌标记过期
    if not tokens.get("refreshToken"):
        relation.oauth_status = "expired"
        relation.updated_at = _now()
        await session.commit()
        raise _bad(
            f"插件「{plugin.name}」授权已过期，请重新授权。", "oauth"
        )
    # 刷新令牌，地址复检
    oauth_config = _decrypt_json(plugin.oauth_config_encrypted)
    token_url = await validate_plugin_url(
        oauth_config.get("tokenUrl") or "",
        personal=plugin.kind == "personal",
        field="oauth.tokenUrl",
    )
    try:
        oauth_config["tokenUrl"] = token_url
        refreshed = await refresh_tokens(oauth_config, tokens)
    except McpError as error:
        # 刷新失败标记过期并提示重新授权
        relation.oauth_status = "expired"
        relation.updated_at = _now()
        await session.commit()
        raise _bad(
            f"插件「{plugin.name}」授权刷新失败，请重新授权。", "oauth"
        ) from None
    # 新令牌加密回写
    relation.oauth_tokens_encrypted = _encrypt_json(refreshed)
    relation.oauth_status = "authorized"
    relation.updated_at = _now()
    await session.commit()
    return str(refreshed["accessToken"])


async def _auth_headers_for_call(
    # 数据库会话
    session: AsyncSession,
    # 插件行
    plugin: Plugin,
    # 本人添加关系
    relation: UserPlugin,
) -> dict[str, str]:
    """组装调用鉴权头，API Key 或 OAuth 令牌二选一。

    入参：session、plugin、relation。返回值：请求头字典。
    """
    if plugin.auth_type == "api_key":
        return _auth_headers_from_config(
            _decrypt_json(plugin.config_encrypted)
        )
    if plugin.auth_type == "oauth":
        # OAuth 令牌走 Bearer
        access_token = await _oauth_access_token(session, plugin, relation)
        return {"Authorization": f"Bearer {access_token}"}
    return {}


async def _refresh_tools_with_relation(
    # 数据库会话
    session: AsyncSession,
    # 插件行
    plugin: Plugin,
    # 本人添加关系
    relation: UserPlugin,
) -> tuple[list[dict], str]:
    """用本人鉴权刷新工具清单缓存并提交。

    入参：session、plugin、relation。
    返回值：(工具缓存, 说明)。异常：连通失败抛 400。
    """
    # 地址调用前复检，防 DNS 变化指向敏感地址
    endpoint = await validate_plugin_url(
        plugin.mcp_url or "",
        personal=plugin.kind == "personal",
        field="endpointUrl",
    )
    # 鉴权头组装
    headers = await _auth_headers_for_call(session, plugin, relation)
    # 拉工具清单
    cache, message = await _fetch_tools_cache(
        endpoint, plugin.transport or "http", headers
    )
    # 更新缓存与连通状态
    now = _now()
    plugin.tools_cache = cache
    plugin.tools_cached_at = now if cache else plugin.tools_cached_at
    plugin.last_test_status = "ok" if cache else plugin.last_test_status
    plugin.last_test_at = now
    plugin.last_test_message = message
    plugin.updated_at = now
    await session.commit()
    return cache, message


async def refresh_plugin_tools(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """刷新工具清单，本人已添加或管理员可操作。

    入参：session、user、plugin_id、platform、ip。
    返回值：刷新后的 PluginOut。OAuth 以本人令牌拉取。
    """
    # 门禁与归一化
    _ensure_can_use(user)
    platform = _normalize_platform(platform)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    if plugin.plugin_type != "mcp":
        raise _bad("只有 MCP 连接器有工具清单", "type")
    relation = await _get_relation(session, user.id, plugin_id)
    # 权限：管理员、个人所有者、已添加员工
    is_owner = plugin.kind == "personal" and plugin.owner_user_id == user.id
    is_added = relation is not None and relation.deleted_at is None
    if user.role != "admin" and not is_owner and not is_added:
        raise _not_found()
    # 管理员刷新市场插件无本人关系时建临时关系口径：
    # API Key 直接用配置，OAuth 须本人授权故要求已添加
    if relation is None:
        if plugin.auth_type == "oauth":
            raise _bad("OAuth 插件请先添加并授权，再刷新工具清单", "oauth")
        relation = UserPlugin(
            id=_new_id("upl"), user_id=user.id, plugin_id=plugin_id,
            enabled=1, oauth_status="none",
            created_at=_now(), updated_at=_now(),
        )
        # 临时关系不落库，仅供鉴权组装
    # 刷新清单
    await _refresh_tools_with_relation(session, plugin, relation)
    # 审计刷新
    _audit(session, user.id, "plugins.refresh_tools", platform,
           plugin_id, ip, {"name": plugin.name})
    await session.commit()
    # 返回条目
    stored_relation = await _get_relation(session, user.id, plugin_id)
    return _to_out(
        plugin, stored_relation, user,
        await allow_personal_plugins(session),
        admin_view=user.role == "admin" and plugin.kind == "market",
        detail=True,
    )


async def get_plugin_detail(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 来源端
    platform: str,
) -> PluginOut:
    """插件详情，可见性判定后下发。

    入参：session、user、plugin_id、platform。
    返回值：PluginOut。市场下架项员工不可见 404，
    管理员可见；他人个人插件 404。
    """
    # 门禁
    _ensure_can_use(user)
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    # 可见性判定
    if plugin.kind == "personal":
        if plugin.owner_user_id != user.id and user.role != "admin":
            raise _not_found()
    else:
        # 市场下架员工未添加不可见，已添加可看停用状态
        added = relation is not None and relation.deleted_at is None
        if not plugin.listed and not added and user.role != "admin":
            raise _not_found()
    # 管理员看市场详情带完整配置口径，个人详情限本人正文
    return _to_out(
        plugin, relation, user, await allow_personal_plugins(session),
        admin_view=user.role == "admin" and plugin.kind == "market",
        detail=True,
    )


def _parse_skill_upload(
    # 上传文件名
    filename: str,
    # 文件字节
    data: bytes,
    # 表单名称，可为空
    name: str | None,
    # 表单说明，可为空
    description: str | None,
    # 表单版本，可为空
    version: str | None,
) -> PluginCreateIn:
    """解析技能上传文件为创建入参。

    入参：filename、data、name、description、version。
    返回值：PluginCreateIn。
    支持 md/txt 说明、py 脚本、zip/tar.gz 安全解包；
    js 明确拒绝，沙箱只支持 Python。压缩包防路径穿越、
    防解压炸弹，找 SKILL.md/README/首个 md 作正文、
    scripts 下 py 或包内 py 作脚本。
    """
    # 文件名小写判扩展名
    lower = (filename or "").lower()
    # JavaScript 明确拒绝
    if lower.endswith(".js"):
        raise _bad(
            "当前技能脚本只支持 Python，JavaScript 脚本暂不支持。",
            "file",
        )
    # 压缩包解析
    if lower.endswith((".zip", ".tgz", ".tar.gz")):
        return _parse_skill_archive(filename, data, name, description, version)
    # 文本解码，UTF-8 优先 GB18030 兜底
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError:
            raise _bad("文件不是可读文本，请检查编码", "file") from None
    # 默认名称取文件名去扩展名
    default_name = re.sub(r"\.[^.]+$", "", filename or "我的技能") or "我的技能"
    if lower.endswith((".md", ".markdown", ".txt")):
        # 说明文件作技能正文
        return PluginCreateIn(
            name=(name or default_name).strip(),
            description=description,
            type="skill",
            version=version,
            skillContent=text,
        )
    if lower.endswith(".py"):
        # Python 文件作脚本，正文用说明或默认说明
        return PluginCreateIn(
            name=(name or default_name).strip(),
            description=description,
            type="skill",
            version=version,
            skillContent=(description or f"执行上传的 Python 脚本 {filename}。"),
            scriptLanguage="python",
            scriptContent=text,
        )
    # 其余扩展名拒绝
    raise _bad(
        "只支持上传 .md/.txt 技能说明、.py 脚本或 .zip/.tar.gz 技能包。",
        "file",
    )


def _parse_skill_archive(
    # 上传文件名
    filename: str,
    # 文件字节
    data: bytes,
    # 表单名称
    name: str | None,
    # 表单说明
    description: str | None,
    # 表单版本
    version: str | None,
) -> PluginCreateIn:
    """解析 zip/tar.gz 技能包，安全解包找正文与脚本。

    入参：filename、data、name、description、version。
    返回值：PluginCreateIn。异常：包结构不合法 400。
    """
    # 包内文本文件映射：相对路径到文本
    texts: dict[str, str] = {}
    # 解压总大小封顶，防解压炸弹
    max_total = get_settings().plugin_skill_max_package_kb * 1024 * 4
    # 累计解压字节
    total_bytes = 0
    try:
        if filename.lower().endswith(".zip"):
            # zip 解包
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                for info in archive.infolist():
                    # 跳目录与隐藏文件
                    if info.is_dir() or "__MACOSX" in info.filename:
                        continue
                    total_bytes += info.file_size
                    if total_bytes > max_total:
                        raise _bad("技能包解压后过大", "file")
                    # 只读文本类文件
                    if not info.filename.lower().endswith(
                        (".md", ".markdown", ".txt", ".py", ".json",
                         ".csv", ".yaml", ".yml")
                    ):
                        continue
                    texts[info.filename] = archive.read(info).decode(
                        "utf-8", errors="replace"
                    )
        else:
            # tar.gz 解包
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                for member in archive.getmembers():
                    if not member.isfile():
                        continue
                    total_bytes += member.size
                    if total_bytes > max_total:
                        raise _bad("技能包解压后过大", "file")
                    if not member.name.lower().endswith(
                        (".md", ".markdown", ".txt", ".py", ".json",
                         ".csv", ".yaml", ".yml")
                    ):
                        continue
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        continue
                    texts[member.name] = extracted.read().decode(
                        "utf-8", errors="replace"
                    )
    except ApiError:
        raise
    except Exception:
        raise _bad("技能包无法解开，请检查压缩格式", "file") from None
    # 路径归一化并防穿越，校验每个相对路径
    normalized: dict[str, str] = {}
    for path, text in texts.items():
        # 去掉顶层同名目录前缀后校验
        clean = path.replace("\\", "/").lstrip("/")
        parts = [part for part in clean.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise _bad("技能包内路径不合法", "file")
        normalized["/".join(parts)] = text
    if not normalized:
        raise _bad("技能包内没有可读的技能说明或脚本", "file")
    # 找正文：SKILL.md 优先，其次 README，再首个 md/txt
    content_path = None
    for candidate in ("SKILL.md", "skill.md", "README.md", "readme.md"):
        for path in normalized:
            if path == candidate or path.endswith(f"/{candidate}"):
                content_path = path
                break
        if content_path:
            break
    if content_path is None:
        for path in sorted(normalized):
            if path.lower().endswith((".md", ".markdown", ".txt")):
                content_path = path
                break
    # 正文缺失时用说明或默认文案，纯脚本包也可上传
    content = (
        normalized.pop(content_path)
        if content_path
        else (description or "执行技能包内脚本。")
    )
    # 组装技能包文件，脚本入口取首个 py
    files = {}
    entry = None
    for path, text in normalized.items():
        # 去掉共同顶层目录使 scripts 路径稳定
        files[path] = text
        if entry is None and path.lower().endswith(".py"):
            entry = path
    # 默认名称取包文件名
    default_name = re.sub(
        r"\.(zip|tgz|tar\.gz)$", "", filename, flags=re.IGNORECASE
    ) or "我的技能"
    # 返回创建入参
    return PluginCreateIn(
        name=(name or default_name).strip(),
        description=description,
        type="skill",
        version=version,
        skillContent=content,
        skillPackage={
            "files": files,
            "entryScript": entry,
            "allowNetwork": False,
        } if files else None,
    )


async def create_personal_skill_upload(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 上传文件名
    filename: str,
    # 文件字节
    data: bytes,
    # 表单名称
    name: str | None,
    # 表单说明
    description: str | None,
    # 表单版本
    version: str | None,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> PluginOut:
    """上传文件创建个人技能。

    入参：session、user、filename、data、name、
    description、version、platform、ip。
    返回值：已添加 PluginOut。包大小封顶，
    解析后走与表单创建同一校验落库口径。
    """
    # 文件大小封顶
    max_bytes = get_settings().plugin_skill_max_package_kb * 1024
    if len(data) > max_bytes:
        raise _bad(
            f"技能文件超过上限 {get_settings().plugin_skill_max_package_kb}KB",
            "file",
        )
    # 解析为创建入参
    body = _parse_skill_upload(filename, data, name, description, version)
    # 走个人创建统一口径
    return await create_personal_plugin(session, user, body, platform, ip)


async def _usable_plugin_or_raise(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
) -> tuple[Plugin, UserPlugin]:
    """取可调用插件与关系，不可用抛人话原因。

    入参：session、user、plugin_id。
    返回值：(Plugin, UserPlugin)。
    内部接口：工具执行、技能运行、确认执行前复检。
    """
    # 取插件与关系
    plugin = await _get_plugin(session, plugin_id)
    relation = await _get_relation(session, user.id, plugin_id)
    # 可用性判定
    reason = unusable_reason(
        plugin, relation, user.id, await allow_personal_plugins(session)
    )
    if reason is not None or relation is None:
        raise ApiError(
            403, "plugin_unusable",
            reason or "该插件当前不可用。",
        )
    return plugin, relation


def _find_tool(
    # 插件行
    plugin: Plugin,
    # 工具名
    tool_name: str,
) -> dict:
    """在工具缓存里找工具，未找到抛 400。

    入参：plugin、tool_name。返回值：工具缓存字典。
    """
    # 遍历缓存匹配
    for tool in plugin.tools_cache or []:
        if tool.get("name") == tool_name:
            return tool
    raise _bad(
        f"插件「{plugin.name}」没有工具 {tool_name}，请刷新工具清单。",
        "toolName",
    )


async def execute_tool_call(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 工具名
    tool_name: str,
    # 调用参数
    arguments: dict[str, Any],
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 会话 ID，聊天编排传入
    conversation_id: str | None = None,
    # 回答消息 ID，聊天编排传入
    message_id: str | None = None,
    # 已确认的待确认记录 ID，确认执行时传入复用行
    pending_call_id: str | None = None,
) -> tuple[PluginToolCall, McpCallResult]:
    """执行 MCP 工具调用并落审计。

    入参：session、user、plugin_id、tool_name、
    arguments、platform、ip、conversation_id、
    message_id、pending_call_id。
    返回值：(调用记录, 调用结果)。
    执行前复检可用性、地址与参数；结果截断存摘要，
    完整敏感参数不进审计。调用失败抛人话并落失败记录。
    内部接口：聊天编排与确认执行共用。
    """
    # 可用性复检
    plugin, relation = await _usable_plugin_or_raise(session, user, plugin_id)
    # 找工具并校验参数
    tool = _find_tool(plugin, tool_name)
    # 参数基本校验，错误人话拦截不调用外部服务
    argument_error = validate_tool_arguments(
        tool.get("inputSchema"), arguments
    )
    if argument_error:
        raise _bad(argument_error, "arguments")
    # 风险分级
    risk_level, _reason = classify_tool_risk(
        tool, plugin.tool_risk_overrides
    )
    # 地址调用前复检
    endpoint = await validate_plugin_url(
        plugin.mcp_url or "",
        personal=plugin.kind == "personal",
        field="endpointUrl",
    )
    # 鉴权头
    headers = await _auth_headers_for_call(session, plugin, relation)
    # 调用记录，确认执行复用待确认行
    now = _now()
    if pending_call_id:
        # 取待确认行更新为执行中
        result = await session.execute(
            select(PluginToolCall).where(PluginToolCall.id == pending_call_id)
        )
        call = result.scalar_one_or_none()
        if call is None:
            raise _not_found("待确认的工具调用")
        call.status = "running"
        call.message_id = message_id or call.message_id
        call.conversation_id = conversation_id or call.conversation_id
    else:
        # 新建调用记录
        call = PluginToolCall(
            id=_new_id("ptc"),
            user_id=user.id,
            plugin_id=plugin_id,
            tool_name=tool_name,
            risk_level=risk_level,
            args_summary=summarize_arguments(arguments),
            args_encrypted=None,
            confirmation_status=(
                "approved" if risk_level == "high" else "not_required"
            ),
            status="running",
            result_summary=None,
            error_message=None,
            conversation_id=conversation_id,
            message_id=message_id,
            duration_ms=None,
            confirmed_at=now if risk_level == "high" else None,
            executed_at=None,
            expires_at=None,
            platform=platform,
            ip_address=ip,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        session.add(call)
    # 先落运行中记录，失败也有审计
    await session.commit()
    # 开始计时并调用
    started_at = time.monotonic()
    client = McpClient(endpoint, plugin.transport or "http", headers)
    try:
        # 真实调用外部 MCP
        outcome = await client.call_tool(tool_name, arguments)
    except McpError as error:
        # 失败落记录并抛人话
        call.status = "failed"
        call.error_message = error.message
        call.duration_ms = int((time.monotonic() - started_at) * 1000)
        call.executed_at = _now()
        call.updated_at = _now()
        call.args_encrypted = None
        await session.commit()
        raise ApiError(502, error.code.lower(), error.message) from None
    # 成功或工具报错都落结果摘要截断
    call.status = "succeeded" if outcome.ok else "failed"
    call.result_summary = truncate_text(outcome.text, 4000)
    call.error_message = None if outcome.ok else truncate_text(outcome.text, 1000)
    call.duration_ms = int((time.monotonic() - started_at) * 1000)
    call.executed_at = _now()
    call.updated_at = _now()
    # 完整参数密文执行后清空
    call.args_encrypted = None
    await session.commit()
    # 返回记录与结果
    return call, outcome


async def create_pending_confirmation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 插件 ID
    plugin_id: str,
    # 工具名
    tool_name: str,
    # 调用参数，完整参数加密保存待确认
    arguments: dict[str, Any],
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 会话 ID
    conversation_id: str | None,
    # 回答消息 ID
    message_id: str | None,
) -> PluginToolCall:
    """创建高风险工具待确认记录。

    入参：session、user、plugin_id、tool_name、
    arguments、platform、ip、conversation_id、message_id。
    返回值：待确认 PluginToolCall。
    完整参数加密、脱敏摘要展示、限时过期；
    确认前不调用外部服务。内部接口：聊天编排调用。
    """
    # 可用性与工具校验
    plugin, _relation = await _usable_plugin_or_raise(session, user, plugin_id)
    tool = _find_tool(plugin, tool_name)
    # 参数基本校验，错误人话拦截不调用外部服务
    argument_error = validate_tool_arguments(
        tool.get("inputSchema"), arguments
    )
    if argument_error:
        raise _bad(argument_error, "arguments")
    # 风险分级
    risk_level, _reason = classify_tool_risk(tool, plugin.tool_risk_overrides)
    # 当前时间与过期时间
    now = _now()
    expires_at = now + timedelta(
        minutes=get_settings().plugin_confirmation_expire_minutes
    )
    # 待确认记录
    call = PluginToolCall(
        id=_new_id("ptc"),
        user_id=user.id,
        plugin_id=plugin_id,
        tool_name=tool_name,
        risk_level=risk_level,
        args_summary=summarize_arguments(arguments),
        args_encrypted=encrypt_secret(
            json.dumps(arguments, ensure_ascii=False)
        ),
        confirmation_status="pending",
        status="pending_confirmation",
        result_summary=None,
        error_message=None,
        conversation_id=conversation_id,
        message_id=message_id,
        duration_ms=None,
        confirmed_at=None,
        executed_at=None,
        expires_at=expires_at,
        platform=platform,
        ip_address=ip,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    session.add(call)
    # 审计待确认创建，不记完整参数
    _audit(session, user.id, "plugins.tool_confirmation_created",
           platform, plugin_id, ip,
           {"toolName": tool_name, "callId": call.id})
    await session.commit()
    return call


async def decide_pending_confirmation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 待确认调用 ID
    call_id: str,
    # true 确认执行 false 拒绝
    approved: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 附件文件，技能脚本确认执行时聊天层传入
    attachment_files: list[tuple[str, bytes]] | None = None,
) -> tuple[PluginToolCall, McpCallResult | None]:
    """确认或拒绝高风险工具调用。

    入参：session、user、call_id、approved、platform、ip。
    返回值：(调用记录, 执行结果或 None)。
    限本人、限待确认状态、限过期前；确认后复检
    可用性再执行，拒绝与过期清空参数密文不调用。
    内部接口：聊天确认接口与回落选项共用，防重复执行。
    """
    # 取待确认记录
    result = await session.execute(
        select(PluginToolCall).where(PluginToolCall.id == call_id)
    )
    call = result.scalar_one_or_none()
    # 限本人待确认
    if (
        call is None
        or call.user_id != user.id
        or call.confirmation_status != "pending"
    ):
        raise ApiError(409, "confirmation_not_pending", "该工具调用已处理或不存在。")
    # 过期作废
    if call.expires_at is not None and call.expires_at < _now():
        call.confirmation_status = "expired"
        call.status = "expired"
        call.args_encrypted = None
        call.updated_at = _now()
        await session.commit()
        raise ApiError(410, "confirmation_expired", "确认已过期，请重新发起。")
    # 拒绝直接作废不调用
    if not approved:
        call.confirmation_status = "rejected"
        call.status = "rejected"
        call.args_encrypted = None
        call.confirmed_at = _now()
        call.updated_at = _now()
        _audit(session, user.id, "plugins.tool_confirmation_rejected",
               platform, call.plugin_id, ip,
               {"toolName": call.tool_name, "callId": call.id})
        await session.commit()
        return call, None
    # 确认：解密完整参数
    try:
        arguments = json.loads(decrypt_secret(call.args_encrypted or ""))
    except Exception:
        raise ApiError(500, "internal_error", "待确认参数已失效，请重新发起。") from None
    # 标记已确认防重复提交
    call.confirmation_status = "approved"
    call.confirmed_at = _now()
    call.updated_at = _now()
    _audit(session, user.id, "plugins.tool_confirmation_approved",
           platform, call.plugin_id, ip,
           {"toolName": call.tool_name, "callId": call.id})
    await session.commit()
    # 技能脚本确认执行：沙箱运行，产物链接回填结果
    if call.tool_name == "run_skill_script":
        # 脚本入参取 arguments.input
        input_data = arguments.get("input")
        if not isinstance(input_data, dict):
            input_data = {}
        try:
            run, artifacts, outcome = await run_skill(
                session, user, call.plugin_id, input_data,
                attachment_files or [], platform, ip,
                conversation_id=call.conversation_id,
                message_id=call.message_id,
            )
        except ApiError as error:
            # 运行失败落记录并抛人话
            call.status = "failed"
            call.error_message = error.message
            call.args_encrypted = None
            call.updated_at = _now()
            await session.commit()
            raise
        # 结果文本：stdout 若是含 categories/values 的 JSON
        # 摘要，格式化为表格，不把原始 JSON 倾倒给用户
        lines: list[str] = []
        stdout_text = outcome.stdout.strip()
        summary_data = None
        if stdout_text.startswith("{"):
            try:
                parsed = json.loads(stdout_text)
                if isinstance(parsed, dict) and parsed.get("categories"):
                    summary_data = parsed
            except ValueError:
                summary_data = None
        if summary_data:
            cats = summary_data.get("categories") or []
            vals = summary_data.get("values") or []
            pcts = summary_data.get("percents") or []
            # 脚本没给占比时服务端按数值算，不留空列
            if not pcts and vals and all(isinstance(v, (int, float)) for v in vals) and sum(vals):
                pcts = [round(v / sum(vals) * 100, 1) for v in vals]
            lines.append("| 分类 | 数值 | 占比 |")
            lines.append("| --- | ---: | ---: |")
            for i, (cat, val) in enumerate(zip(cats, vals)):
                pct = pcts[i] if i < len(pcts) else None
                lines.append(f"| {cat} | {val:,.2f} | {pct}% |" if isinstance(val, (int, float)) and pct is not None else f"| {cat} | {val} |  |")
        elif stdout_text:
            lines.append(stdout_text[:2000])
        if outcome.ok:
            lines.append("技能脚本已在沙箱执行完成。")
            embedded_image = False
            for artifact in artifacts:
                # 图片产物只内嵌第一张，避免同图多产物重复显示
                if not embedded_image and artifact.name.lower().endswith((".png", ".jpg", ".jpeg")):
                    embedded_image = True
                    lines.append(
                        f"![{artifact.name}]"
                        f"(/api/v1/plugins/artifacts/{artifact.id}/download)"
                    )
                lines.append(
                    f"- 产物 [{artifact.name}]"
                    f"(/api/v1/plugins/artifacts/{artifact.id}/download)"
                )
            if outcome.artifact_notice:
                lines.append(outcome.artifact_notice)
        else:
            lines.append(
                "技能脚本执行失败："
                + (outcome.error_message or outcome.stderr[:500])
            )
        result_text = "\n".join(lines)
        # 更新确认记录终态
        call.status = "succeeded" if outcome.ok else "failed"
        call.result_summary = truncate_text(result_text, 4000)
        call.error_message = None if outcome.ok else truncate_text(
            outcome.stderr, 1000
        )
        call.duration_ms = outcome.duration_ms
        call.executed_at = _now()
        call.args_encrypted = None
        call.updated_at = _now()
        await session.commit()
        return call, McpCallResult(
            ok=outcome.ok, text=result_text, structured=None
        )
    # 执行并复用同一记录行
    return await execute_tool_call(
        session, user, call.plugin_id, call.tool_name, arguments,
        platform, ip,
        conversation_id=call.conversation_id,
        message_id=call.message_id,
        pending_call_id=call.id,
    )


async def list_tool_calls(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 页码
    page: int,
    # 每页条数
    page_size: int,
    # 来源端
    platform: str,
) -> dict:
    """本人工具调用记录，管理员看全企业。

    入参：session、user、page、page_size、platform。
    返回值：分页字典，条目含插件名与脱敏摘要。
    """
    # 门禁
    _ensure_can_use(user)
    # 条件：员工限本人，管理员全企业
    conditions = []
    if user.role != "admin":
        conditions.append(PluginToolCall.user_id == user.id)
    # 总数
    total = (
        await session.execute(
            select(func.count(PluginToolCall.id)).where(*conditions)
        )
    ).scalar_one()
    # 分页查询最新在前
    size = normalize_page_size(page_size)
    current_page = max(1, page)
    result = await session.execute(
        select(PluginToolCall, Plugin.name)
        .join(Plugin, Plugin.id == PluginToolCall.plugin_id)
        .where(*conditions)
        .order_by(PluginToolCall.created_at.desc())
        .offset(page_offset(current_page, size))
        .limit(size)
    )
    # 组装出参
    items = [
        ToolCallOut(
            id=call.id,
            pluginId=call.plugin_id,
            pluginName=name,
            toolName=call.tool_name,
            riskLevel=call.risk_level,
            argsSummary=call.args_summary,
            confirmationStatus=call.confirmation_status,
            status=call.status,
            resultSummary=call.result_summary,
            errorMessage=call.error_message,
            durationMs=call.duration_ms,
            createdAt=_iso_utc(call.created_at),
            expiresAt=_iso_utc(call.expires_at),
            conversationId=call.conversation_id,
        )
        for call, name in result.all()
    ]
    return {
        "items": items,
        "total": int(total),
        "page": current_page,
        "pageSize": size,
    }


async def run_skill(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 技能插件 ID
    plugin_id: str,
    # 脚本输入参数
    input_data: dict[str, Any],
    # 输入文件：文件名到字节
    input_files: list[tuple[str, bytes]],
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 会话 ID，聊天编排传入
    conversation_id: str | None = None,
    # 回答消息 ID，聊天编排传入
    message_id: str | None = None,
) -> tuple[PluginSkillRun, list[PluginArtifact], Any]:
    """沙箱运行技能脚本并落产物。

    入参：session、user、plugin_id、input_data、
    input_files、platform、ip、conversation_id、message_id。
    返回值：(运行记录, 产物列表, 沙箱结果)。
    无脚本技能明确报错走说明注入；产物落存储与
    files 表，下载判权。内部接口：接口层与聊天共用。
    """
    # 可用性复检
    plugin, relation = await _usable_plugin_or_raise(session, user, plugin_id)
    # 必须是带脚本技能
    if plugin.plugin_type != "skill":
        raise _bad("只有 Skills 技能可以运行脚本", "type")
    package = plugin.skill_package or {}
    if not package.get("entryScript"):
        raise _bad(
            f"技能「{plugin.name}」是纯说明技能，没有可执行脚本。",
            "pluginId",
        )
    # 技能自动升级同步已装版本
    if relation.installed_version != plugin.skill_version:
        relation.installed_version = plugin.skill_version
    # 运行记录先落运行中
    now = _now()
    run = PluginSkillRun(
        id=_new_id("psr"),
        user_id=user.id,
        plugin_id=plugin_id,
        skill_version=plugin.skill_version,
        status="running",
        script_name=package.get("entryScript"),
        input_summary=summarize_arguments(input_data),
        output_summary=None,
        error_message=None,
        network_isolated=0,
        duration_ms=None,
        conversation_id=conversation_id,
        message_id=message_id,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    session.add(run)
    await session.commit()
    # 沙箱执行，子进程隔离；网络申请只许管理员市场技能
    outcome = await run_skill_script(
        package, input_data, input_files,
        admin_market=plugin.kind == "market",
    )
    # 产物落存储与记录
    artifacts: list[PluginArtifact] = []
    for artifact_data in outcome.artifacts:
        # 存储键按用户与运行分目录
        storage_key = (
            f"plugin-artifacts/{user.id}/{run.id}/{artifact_data.name}"
        )
        # 保存字节
        saved = save_bytes(storage_key, artifact_data.data)
        # files 表登记，分类 plugin_artifact
        file_row = FileRecord(
            id=_new_id("fil"),
            storage_type=saved.storage_type,
            storage_key=saved.storage_key,
            original_name=artifact_data.name,
            mime_type=mimetypes.guess_type(artifact_data.name)[0],
            size_bytes=len(artifact_data.data),
            sha256=saved.sha256,
            category="plugin_artifact",
            owner_user_id=user.id,
            quarantined=0,
            created_at=_now(),
            updated_at=_now(),
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        session.add(file_row)
        # 产物记录
        artifact = PluginArtifact(
            id=_new_id("par"),
            run_id=run.id,
            user_id=user.id,
            plugin_id=plugin_id,
            file_id=file_row.id,
            name=artifact_data.name,
            mime_type=mimetypes.guess_type(artifact_data.name)[0],
            size_bytes=len(artifact_data.data),
            created_at=_now(),
            updated_at=_now(),
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        session.add(artifact)
        artifacts.append(artifact)
    # 运行结果落库
    run.status = "succeeded" if outcome.ok else "failed"
    run.output_summary = truncate_text(outcome.stdout, 4000) or None
    run.error_message = (
        None if outcome.ok else truncate_text(outcome.stderr, 900)
    )
    run.network_isolated = 1 if outcome.network_isolated else 0
    run.duration_ms = outcome.duration_ms
    run.updated_at = _now()
    # 审计技能运行，不记输入全文
    _audit(session, user.id, "plugins.skill_run", platform, plugin_id, ip,
           {"name": plugin.name, "runId": run.id, "ok": outcome.ok,
            "artifactCount": len(artifacts)})
    await session.commit()
    # 返回运行、产物与原始结果
    return run, artifacts, outcome


async def get_artifact_for_download(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 产物 ID
    artifact_id: str,
) -> tuple[PluginArtifact, Path]:
    """产物下载判权，本人或管理员可下载。

    入参：session、user、artifact_id。
    返回值：(产物记录, 本地文件路径)。
    异常：不存在或无权 404，文件丢失 404 人话。
    """
    # 查产物与文件记录
    result = await session.execute(
        select(PluginArtifact, FileRecord)
        .join(FileRecord, FileRecord.id == PluginArtifact.file_id)
        .where(PluginArtifact.id == artifact_id)
    )
    row = result.first()
    if row is None:
        raise _not_found("产物")
    artifact, file_row = row
    # 判权：本人或管理员
    if artifact.user_id != user.id and user.role != "admin":
        raise _not_found("产物")
    # 本地路径，s3 未接入明确报错由存储层抛出
    path = local_path(file_row.storage_key)
    if not path.exists():
        raise _not_found("产物文件")
    return artifact, path


async def plugin_availability_summary(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
) -> dict:
    """聊天工具路线可用性摘要，定制未开通提示用。

    入参：session、user。返回值：含 hasUsable、
    usableCount、notice 的字典。无可用时按原因给
    人话：未添加、已停用、被管理员停用、全局关闭、
    OAuth 未授权。内部接口：聊天 send_message 调用。
    """
    # 本人已添加插件
    result = await session.execute(
        select(UserPlugin, Plugin)
        .join(Plugin, Plugin.id == UserPlugin.plugin_id)
        .where(
            UserPlugin.user_id == user.id,
            UserPlugin.deleted_at.is_(None),
            Plugin.deleted_at.is_(None),
        )
    )
    pairs = list(result.all())
    allow_personal = await allow_personal_plugins(session)
    # 逐个判定可用
    usable = [
        plugin
        for relation, plugin in pairs
        if unusable_reason(plugin, relation, user.id, allow_personal) is None
    ]
    # 有可用直接返回
    if usable:
        return {
            "hasUsable": True,
            "usableCount": len(usable),
            "notice": "",
        }
    # 无可用按状态定制提示
    if not pairs:
        notice = (
            "你还没有添加可用插件。请到插件市场添加连接器或技能，"
            "或添加个人插件后再让我执行。"
        )
    elif not allow_personal and all(
        plugin.kind == "personal" for _relation, plugin in pairs
    ):
        notice = "管理员已关闭个人插件，你的个人插件已立即停用，无法执行该任务。"
    elif any(plugin.disabled_at is not None for _relation, plugin in pairs):
        notice = "相关插件已被管理员停用，无法执行该任务，请联系管理员。"
    elif any(
        plugin.auth_type == "oauth" and relation.oauth_status != "authorized"
        for relation, plugin in pairs
    ):
        notice = "相关插件尚未完成 OAuth 授权，请先完成授权后再让我执行。"
    elif any(not relation.enabled for relation, _plugin in pairs):
        notice = "你已添加的插件处于停用状态，请先启用后再让我执行。"
    else:
        notice = "当前没有可用插件执行该任务，请到插件市场检查插件状态。"
    return {"hasUsable": False, "usableCount": 0, "notice": notice}


async def list_usable_plugins(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
) -> list[tuple[Plugin, UserPlugin]]:
    """本人当前可用插件清单，聊天编排收集工具用。

    入参：session、user。返回值：(插件, 关系) 列表。
    内部接口：orchestration 调用。
    """
    # 查已添加并逐个判定
    result = await session.execute(
        select(UserPlugin, Plugin)
        .join(Plugin, Plugin.id == UserPlugin.plugin_id)
        .where(
            UserPlugin.user_id == user.id,
            UserPlugin.deleted_at.is_(None),
            Plugin.deleted_at.is_(None),
        )
        .order_by(Plugin.plugin_type.asc(), Plugin.name.asc())
    )
    allow_personal = await allow_personal_plugins(session)
    return [
        (plugin, relation)
        for relation, plugin in result.all()
        if unusable_reason(plugin, relation, user.id, allow_personal) is None
    ]


async def create_skill_run_confirmation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 技能插件 ID
    plugin_id: str,
    # 脚本调用参数，含 input 字典
    arguments: dict[str, Any],
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 会话 ID
    conversation_id: str | None,
    # 回答消息 ID
    message_id: str | None,
) -> PluginToolCall:
    """创建技能脚本运行待确认记录。

    入参：session、user、plugin_id、arguments、platform、
    ip、conversation_id、message_id。
    返回值：待确认 PluginToolCall，工具名
    run_skill_script。确认前不运行脚本；附件字节不落库，
    确认时聊天层按原附件重新读取传入。
    内部接口：聊天编排调用。
    """
    # 可用性与脚本校验
    plugin, _relation = await _usable_plugin_or_raise(session, user, plugin_id)
    if plugin.plugin_type != "skill" or not (plugin.skill_package or {}).get(
        "entryScript"
    ):
        raise _bad("该技能没有可执行脚本", "pluginId")
    # 当前时间与过期
    now = _now()
    expires_at = now + timedelta(
        minutes=get_settings().plugin_confirmation_expire_minutes
    )
    # 待确认记录
    call = PluginToolCall(
        id=_new_id("ptc"),
        user_id=user.id,
        plugin_id=plugin_id,
        tool_name="run_skill_script",
        risk_level="high",
        args_summary=summarize_arguments(arguments),
        args_encrypted=encrypt_secret(
            json.dumps(arguments, ensure_ascii=False)
        ),
        confirmation_status="pending",
        status="pending_confirmation",
        result_summary=None,
        error_message=None,
        conversation_id=conversation_id,
        message_id=message_id,
        duration_ms=None,
        confirmed_at=None,
        executed_at=None,
        expires_at=expires_at,
        platform=platform,
        ip_address=ip,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    session.add(call)
    # 审计待确认创建
    _audit(session, user.id, "plugins.skill_run_confirmation_created",
           platform, plugin_id, ip, {"callId": call.id})
    await session.commit()
    return call

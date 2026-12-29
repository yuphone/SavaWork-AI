"""插件域出入参模型（plugins）。

请求与响应结构按契约 docs/api/paths/plugins.yaml 定义，
字段小驼峰、ID 字符串、时间 ISO 8601 带时区。密钥、
OAuth 客户端密钥与令牌永不出参：出参只下发是否已
配置密钥、OAuth 状态与 scopes。个人 MCP 可公网 https
也可企业内网，地址校验在业务层 url_guard；个人
Skills 开放仅本人用；技能版本自动升级，出参同时
下发当前版本与已装版本供界面提示。
"""

# typing.Any/Literal：任意 JSON 与枚举字段类型
from typing import Any, Literal

# pydantic 基础模型、字段约束与校验器
from pydantic import BaseModel, Field, field_validator


class _CamelModel(BaseModel):
    """插件域出入参基类，字段名即小驼峰契约名。"""


class OAuthConfigIn(_CamelModel):
    """OAuth 配置入参：授权码加 PKCE 的外部服务配置。

    客户端密钥服务端 Fernet 加密存储不回显；公开
    客户端可不填密钥，只靠 PKCE 校验。
    """

    # 授权地址，用户跳转授权的外部服务地址；前端可不填，
    # 服务端发起授权时校验必填并人话提示补齐
    authorizationUrl: str | None = Field(default=None, max_length=1000)
    # 令牌地址，服务端换令牌与刷新令牌的地址
    tokenUrl: str | None = Field(default=None, max_length=1000)
    # OAuth client_id，外部服务分配
    clientId: str | None = Field(default=None, max_length=200)
    # OAuth client_secret，可选，加密存储不回显；
    # 修改时不传不改、空串清除
    clientSecret: str | None = Field(default=None, max_length=500)
    # 申请的权限范围，前端传空格或逗号分隔字符串，
    # 也接受列表，业务层统一归一化为列表
    scopes: str | list[str] | None = None


class SkillPackageIn(_CamelModel):
    """技能包入参：入口脚本、文本文件与触发例句。

    脚本只在服务端沙箱执行；allowNetwork 申请网络
    只许管理员市场技能，个人技能传 true 服务端拒绝。
    """

    # 入口脚本相对路径，如 scripts/main.py；纯说明技能可空
    entryScript: str | None = Field(default=None, max_length=500)
    # 文本文件清单，路径到内容映射，扩展名白名单校验在业务层
    files: dict[str, str] | None = None
    # 是否申请沙箱网络，默认无网络；仅管理员技能可申请
    allowNetwork: bool = False
    # 语义触发例句，问题与例句向量相似时自动注入技能
    triggerExamples: list[str] | None = Field(default=None, max_length=20)
    # 脚本入参 schema，模型填参校验用
    inputSchema: dict[str, Any] | None = None


class PluginCreateIn(_CamelModel):
    """添加个人插件与管理员上架共用入参。

    type=mcp 时 endpointUrl 必填，transport 只许
    http/sse 不做 stdio，authType 决定 apiKey 与
    oauthConfig 填法；type=skill 时 skillContent
    必填，skillPackage 可带脚本。业务层按来源
    （个人/管理员）做地址与网络申请口径校验。
    """

    # 插件名称，市场或本人可见
    name: str = Field(min_length=1, max_length=50)
    # 插件说明，卡片展示与技能语义触发文本
    description: str | None = Field(default=None, max_length=500)
    # 类型：mcp MCP 连接器 / skill Skills 技能包；
    # 个人 MCP 接口前端不传 type，缺省 mcp
    type: Literal["mcp", "skill"] = "mcp"
    # MCP 服务地址，type=mcp 必填；公网 https、内网可 http
    endpointUrl: str | None = Field(default=None, max_length=1000)
    # 传输方式：http Streamable HTTP / sse 旧版 SSE；
    # stdio 本期不做，传 stdio 服务端明确拒绝
    transport: Literal["http", "sse"] = "http"
    # 鉴权方式：none 无 / api_key 密钥头 / oauth 授权码加 PKCE
    authType: Literal["none", "api_key", "oauth"] = "none"
    # API Key，可选，服务端加密存储不回显
    apiKey: str | None = Field(default=None, max_length=2000)
    # API Key 请求头名，默认 Authorization
    apiKeyHeader: str | None = Field(default=None, max_length=100)
    # API Key 方案前缀，默认 Bearer；填空串表示原样发送
    apiKeyScheme: str | None = Field(default=None, max_length=50)
    # OAuth 配置，authType=oauth 时必填，前端字段名 oauth
    oauth: OAuthConfigIn | None = None
    # OAuth 配置兼容别名，与 oauth 二选一，oauth 优先
    oauthConfig: OAuthConfigIn | None = None
    # 是否推荐，仅管理员上架有效，个人插件忽略
    recommended: bool = False
    # 是否上架，仅管理员上架有效，默认上架
    listed: bool = True
    # 技能说明正文，type=skill 必填
    skillContent: str | None = Field(default=None, max_length=100000)
    # 技能版本号，type=skill 时填，缺省 1.0.0
    skillVersion: str | None = Field(default=None, max_length=50)
    # 技能包，type=skill 时可选带脚本
    skillPackage: SkillPackageIn | None = None
    # 技能版本号前端字段名，与 skillVersion 二选一
    version: str | None = Field(default=None, max_length=50)
    # 脚本语言，前端扁平字段；当前沙箱只支持 python
    scriptLanguage: str | None = Field(default=None, max_length=50)
    # 脚本正文，前端扁平字段，业务层组装为技能包入口脚本
    scriptContent: str | None = Field(default=None, max_length=200000)
    # 工具风险覆盖，仅管理员市场插件有效，工具名到 read/high
    toolRiskOverrides: dict[str, Literal["read", "high"]] | None = None

    @field_validator("name")
    @classmethod
    def check_name(
        # 模型类
        cls,
        # 插件名称原始值
        value: str,
    ) -> str:
        """校验插件名称非空，入参 value，出参去空格名称。"""
        # 去空格后不能为空
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("插件名称不能为空")
        return cleaned


class PluginPatchIn(_CamelModel):
    """修改插件入参，个人插件与管理员上架共用。

    只传要改的字段；apiKey 不传不改、空串清除；
    技能内容或版本变更后员工自动升级用新版。
    type 不可改，换类型请删除后重新添加或上架。
    """

    # 插件名称
    name: str | None = Field(default=None, min_length=1, max_length=50)
    # 插件说明，空串清除
    description: str | None = Field(default=None, max_length=500)
    # MCP 服务地址，改地址后工具清单清空须重新连通
    endpointUrl: str | None = Field(default=None, max_length=1000)
    # 传输方式 http/sse
    transport: Literal["http", "sse"] | None = None
    # 鉴权方式 none/api_key/oauth
    authType: Literal["none", "api_key", "oauth"] | None = None
    # API Key，不传不改、空串清除
    apiKey: str | None = Field(default=None, max_length=2000)
    # API Key 请求头名
    apiKeyHeader: str | None = Field(default=None, max_length=100)
    # API Key 方案前缀
    apiKeyScheme: str | None = Field(default=None, max_length=50)
    # OAuth 配置前端字段名，传了整体替换，密钥不传保留旧值
    oauth: OAuthConfigIn | None = None
    # OAuth 配置兼容别名，与 oauth 二选一
    oauthConfig: OAuthConfigIn | None = None
    # 是否推荐，仅管理员有效
    recommended: bool | None = None
    # 是否上架，仅管理员有效；下架后已添加立即不可调用
    listed: bool | None = None
    # 技能说明正文
    skillContent: str | None = Field(default=None, max_length=100000)
    # 技能版本号
    skillVersion: str | None = Field(default=None, max_length=50)
    # 技能包整体替换
    skillPackage: SkillPackageIn | None = None
    # 技能版本号前端字段名
    version: str | None = Field(default=None, max_length=50)
    # 脚本语言前端扁平字段
    scriptLanguage: str | None = Field(default=None, max_length=50)
    # 脚本正文前端扁平字段，空串表示去掉脚本
    scriptContent: str | None = Field(default=None, max_length=200000)
    # 工具风险覆盖整体替换，仅管理员有效
    toolRiskOverrides: dict[str, Literal["read", "high"]] | None = None


class PluginEnabledIn(_CamelModel):
    """启用或停用插件入参。"""

    # true 启用，false 停用；停用后 AI 不再调用
    enabled: bool


class ToolOut(_CamelModel):
    """工具条目出参，展示能力范围与风险等级。"""

    # 工具名称
    name: str
    # 工具说明
    description: str = ""
    # 参数 schema，界面展示与调试用
    inputSchema: dict[str, Any] = Field(default_factory=dict)
    # 风险等级：read 只读直接执行 / high 逐次确认
    riskLevel: Literal["read", "high"] = "high"
    # 风险判定依据人话
    riskReason: str = ""


class OwnerOut(_CamelModel):
    """添加人出参，管理员个人插件清单用。"""

    # 添加人标识
    id: str
    # 添加人姓名
    name: str


class PluginOut(_CamelModel):
    """插件条目出参，市场、我的与管理员清单共用。

    source 区分 admin 上架与 personal 个人；密钥与
    令牌永不出参，只下发 hasApiKey、oauthStatus 与
    scopes。enabledByMe 为本人启停，usableByMe 为
    有效可用性（叠加下架、全局开关与管理员停用）。
    """

    # 插件唯一标识
    id: str
    # 插件名称
    name: str
    # 插件说明
    description: str | None = None
    # 类型：mcp / skill
    type: Literal["mcp", "skill"]
    # 来源：admin 管理员上架 / personal 个人添加
    source: Literal["admin", "personal"]
    # 是否管理员推荐，个人插件恒 false
    recommended: bool = False
    # 是否上架，个人插件恒 false
    listed: bool = False
    # MCP 服务地址，市场插件与本人个人插件下发，
    # 管理员清单只下发域名标签在 endpointHost
    endpointUrl: str | None = None
    # 服务主机标签，管理员清单展示域名不展示完整路径
    endpointHost: str | None = None
    # 传输方式 http/sse，技能为空
    transport: str | None = None
    # 鉴权方式 none/api_key/oauth
    authType: str = "none"
    # 是否已配置 API Key，只下发布尔不下发密钥与掩码
    hasApiKey: bool = False
    # OAuth 权限范围列表，未配置为空
    oauthScopes: list[str] = Field(default_factory=list)
    # 本人 OAuth 状态：none/connected/expired
    oauthStatus: str = "none"
    # 工具名称列表，展示能力范围
    toolNames: list[str] = Field(default_factory=list)
    # 工具条目列表含风险等级，详情与我的插件下发
    tools: list[ToolOut] = Field(default_factory=list)
    # 技能说明正文，详情下发，列表可省略
    skillContent: str | None = None
    # 技能当前版本号
    skillVersion: str | None = None
    # 技能版本号前端字段名，与 skillVersion 同值
    version: str | None = None
    # 脚本语言，带脚本时有，当前恒 python
    scriptLanguage: str | None = None
    # 脚本正文，仅本人个人技能或管理员视角下发
    scriptContent: str | None = None
    # 本人已装版本号，自动升级后与当前版本一致
    installedVersion: str | None = None
    # 是否带可执行脚本
    hasScript: bool = False
    # 我是否已添加
    addedByMe: bool = False
    # 我是否启用中，有效口径：本人停用、被管理员停用、
    # 下架或全局关闭时均为 false，与前端状态归类一致
    enabledByMe: bool = False
    # 本人启停开关原值，管控恢复后按此值自动可用
    enabledByUser: bool = False
    # 当前是否有效可用，叠加下架、全局开关与管理员停用
    usableByMe: bool = False
    # 不可用原因人话，可用时为空
    unusableReason: str | None = None
    # 添加人，个人插件在管理员清单里有
    owner: OwnerOut | None = None
    # 是否已被管理员单独停用
    disabledByAdmin: bool = False
    # 连通测试状态 ok/failed/untested
    lastTestStatus: str | None = None
    # 最近连通测试说明
    lastTestMessage: str | None = None
    # 创建时间，ISO 8601 带时区
    createdAt: str | None = None
    # 最近更新时间，ISO 8601 带时区
    updatedAt: str | None = None
    # 创建来源端 desktop/web/mobile
    platform: str | None = None


class PluginTestOut(_CamelModel):
    """连通测试结果出参，不落库。"""

    # 是否连通并成功拉到工具清单
    ok: bool
    # 连通时工具名称列表
    toolNames: list[str] = Field(default_factory=list)
    # 工具条目含风险等级，供添加前确认能力范围
    tools: list[ToolOut] = Field(default_factory=list)
    # 结果说明，失败时人话原因，截断明示
    message: str | None = None
    # 往返耗时毫秒
    latencyMs: int | None = None


class OAuthStartOut(_CamelModel):
    """OAuth 授权发起出参，前端跳转授权链接。"""

    # 待授权插件标识，前端轮询状态用
    pluginId: str | None = None
    # 外部服务授权链接，含 state 与 PKCE challenge
    authorizationUrl: str
    # 本次授权 state 原文，前端可核对，回调靠服务端哈希校验
    state: str | None = None
    # state 过期时间，ISO 8601 带时区
    expiresAt: str
    # 插件条目快照，含 oauthStatus=pending
    plugin: PluginOut | None = None


class OAuthStatusOut(_CamelModel):
    """OAuth 授权状态查询出参，前端轮询确认。"""

    # 当前状态 none/pending/authorized/expired/failed
    status: str
    # 状态说明，失败原因人话
    message: str | None = None
    # 插件条目快照
    plugin: PluginOut | None = None


class ToolCallConfirmIn(_CamelModel):
    """高风险工具确认入参，逐次确认不批量放行。"""

    # true 批准执行，false 拒绝不执行
    approved: bool


class ToolCallOut(_CamelModel):
    """工具调用审计出参，本人与管理员清单共用。

    参数只下发脱敏摘要，完整参数与密钥永不出参。
    """

    # 调用记录标识
    id: str
    # 插件标识
    pluginId: str
    # 插件名称，清单展示用
    pluginName: str | None = None
    # 工具名称
    toolName: str
    # 风险等级 read/high
    riskLevel: str
    # 确认状态 not_required/pending/approved/rejected/expired
    confirmationStatus: str
    # 执行状态 pending_confirmation/succeeded/failed/rejected/expired
    status: str
    # 参数脱敏摘要
    argsSummary: dict[str, Any] | None = None
    # 结果摘要
    resultSummary: str | None = None
    # 失败原因人话
    errorMessage: str | None = None
    # 关联会话标识
    conversationId: str | None = None
    # 执行耗时毫秒
    durationMs: int | None = None
    # 待确认过期时间，ISO 8601 带时区
    expiresAt: str | None = None
    # 创建时间，ISO 8601 带时区
    createdAt: str | None = None
    # 调用人，管理员清单下发
    owner: OwnerOut | None = None


class SkillRunIn(_CamelModel):
    """技能脚本运行入参，文件经 multipart 另传。"""

    # 脚本入参字典，写 input.json 供脚本读取
    input: dict[str, Any] = Field(default_factory=dict)


class ArtifactOut(_CamelModel):
    """沙箱产物出参，下载走产物下载接口。"""

    # 产物标识
    id: str
    # 产物文件名
    name: str
    # 产物 MIME 类型
    mimeType: str | None = None
    # 产物大小字节
    sizeBytes: int = 0


class SkillRunOut(_CamelModel):
    """技能沙箱运行结果出参。"""

    # 运行记录标识
    id: str
    # 技能插件标识
    pluginId: str
    # 运行时技能版本
    skillVersion: str | None = None
    # 运行状态 succeeded/failed
    status: str
    # 标准输出摘要
    outputSummary: str | None = None
    # 失败原因人话
    errorMessage: str | None = None
    # 是否实际启用网络命名空间隔离
    networkIsolated: bool = False
    # 运行耗时毫秒
    durationMs: int | None = None
    # 产物列表，下载走 /plugins/artifacts/{id}/download
    artifacts: list[ArtifactOut] = Field(default_factory=list)
    # 产物截断说明，超限未收时明示
    artifactNotice: str | None = None
    # 创建时间，ISO 8601 带时区
    createdAt: str | None = None

"""插件域数据层（plugins）。

表模型与 docs/sql/001_init.sql 插件域及增量
013_plugins.sql 一一对应：plugins 市场与个人插件一表
两用（kind=market 管理员上架、kind=personal 员工个人
添加仅本人可用），plugin_type 区分 mcp 连接器与 skill
技能包；user_plugins 添加与启停关系，同时承载本人
OAuth 令牌密文与技能已装版本；plugin_tool_calls 工具
调用审计与高风险待确认；plugin_skill_runs 技能沙箱
运行记录；plugin_artifacts 沙箱产物与 files 表关联；
plugin_oauth_states OAuth 授权码加 PKCE 的 state 与
code_verifier。User、EnterpriseSettings、AuditLog、
FileRecord 复用账号域模型，Notification 复用通知域
模型，均不重复映射同一张表。
全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC
存储（naive datetime，库表 datetime(3)），ID 字符串
不透明。密钥、OAuth 客户端密钥与令牌只存 Fernet 密文
（v1: 前缀），明文永不入库、永不出参、永不进审计。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class Plugin(Base):
    """插件表模型，对应 plugins 表：市场插件与个人插件一表两用。

    kind=market 为管理员上架进市场（owner_user_id 为空，
    listed 控制上下架）；kind=personal 为员工个人添加
    （owner_user_id 为本人，永不进市场、仅本人可用）。
    plugin_type=mcp 为远程 MCP 连接器（只做 HTTP/SSE，
    不做本地 stdio）；plugin_type=skill 为 Skills 技能包
    （说明加可选脚本，脚本只在服务端沙箱执行）。
    enabled 为全局启用开关，disabled_by_user_id 非空表示
    被管理员单独停用，两者任一停用都立即不可调用。
    """

    # 数据库表名
    __tablename__ = "plugins"

    # 主键，不透明字符串 ID，plg_ 加 32 位十六进制；
    # 内置技能为固定 ID 保证 013 种子幂等
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 插件展示名称，契约上限 50 字，库表 200
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 插件说明，市场卡片与技能语义触发的说明文本，契约上限 500 字
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 来源：market 管理员上架 / personal 员工个人添加（001 原列）
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # 类型：mcp MCP 连接器 / skill Skills 技能包（013 加列）
    plugin_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="mcp"
    )
    # 个人插件所有者 ID，关联 users.id；市场插件为空
    owner_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # MCP 服务地址，plugin_type=mcp 时必填；不含账号密码与查询串，
    # 密钥不拼进地址，地址本身可下发给添加人本人与管理员查看域名
    mcp_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 传输方式：http Streamable HTTP / sse 旧版 SSE；stdio 本期不做，
    # 服务端校验拒绝，技能插件为空
    transport: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 鉴权方式：none 无鉴权 / api_key API Key 或 Bearer 头 /
    # oauth OAuth 授权码加 PKCE；技能插件恒 none
    auth_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none"
    )
    # 插件配置与密钥 Fernet 密文 JSON：api_key 方式存 Key 与
    # 请求头名/方案，接口出参永不带明文、密文与掩码，删除时清空
    config_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # OAuth 配置 Fernet 密文 JSON：授权地址、令牌地址、client_id、
    # client_secret、scopes；出参只下发是否已配置与 scopes，不回显密钥
    oauth_config_encrypted: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    # 工具清单缓存 JSON：连通测试或刷新时拉取的工具名、说明、
    # 参数 schema 与 annotations，调用前以此校验，外部变更须刷新
    tools_cache: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 工具清单缓存时间，UTC；为空表示从未成功拉取
    tools_cached_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    # 工具风险等级管理员覆盖 JSON：工具名到 read/high 的映射，
    # 仅市场插件可由管理员设置，个人插件恒空走 annotations 口径
    tool_risk_overrides: Mapped[dict | None] = mapped_column(
        JSON, nullable=True
    )
    # 技能说明正文（SKILL.md）：适用场景、执行步骤与输出模板，
    # plugin_type=skill 时必填，命中后注入本轮工作流
    skill_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 技能版本号，如 1.0.0；管理员更新后员工自动升级用新版
    skill_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # 技能包 JSON：entryScript 入口脚本、files 文本文件清单、
    # allowNetwork 是否申请网络、triggerExamples 触发例句、
    # inputSchema 脚本入参 schema；脚本只进沙箱执行
    skill_package: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 内置插件键，如 weekly_report、excel_chart；013 种子幂等依据，
    # 普通插件为空，内置插件被管理员删除后重跑 013 不复活
    builtin_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 是否上架：1 上架市场可见可添加 / 0 下架不可添加且已添加
    # 立即不可调用；个人插件恒 0（不进市场）
    listed: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 市场推荐：1 推荐排前面带标记 / 0 普通；个人插件恒 0
    recommended: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 全局启用：1 启用 / 0 停用；停用后任何人不可调用
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 管理员单独停用人 ID，关联 users.id；非空即被管理员停用，
    # 与 enabled 分开记录以便恢复时只清停用标记
    disabled_by_user_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    # 管理员单独停用时间，UTC
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 连通测试状态：ok 连通 / failed 失败 / untested 未测试；
    # 技能插件恒 untested
    last_test_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, default="untested"
    )
    # 最近连通测试时间，UTC
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 最近连通测试结果说明，人话原因，不含密钥与完整响应
    last_test_message: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    # 创建时间，UTC，市场排序与清单排序依据
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不可调用
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile，出参 platform 取此值
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class UserPlugin(Base):
    """用户已添加插件表模型，对应 user_plugins 表。

    市场插件添加后建一行，enabled 为本人启停；个人插件
    创建时自动建所有者一行，统一走同一套可用性判定。
    OAuth 令牌按人存本表：市场插件共享上架配置但每人
    各自授权、各自令牌，只能以本人权限访问外部数据。
    移除只打 deleted_at，再添加时复活同一行保留 OAuth
    令牌与版本记录；唯一键 uk_up 保证一人一插件一行。
    """

    # 数据库表名
    __tablename__ = "user_plugins"

    # 主键，不透明字符串 ID，upl_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id，添加关系只归本人
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 插件 ID，关联 plugins.id
    plugin_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 本人启用：1 启用 / 0 停用；停用后 AI 不再调用，关系保留。
    # 下架与全局关闭不改本列，只影响有效可用性，恢复后自动可用
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 本人 OAuth 令牌 Fernet 密文 JSON：access_token、
    # refresh_token、expires_at、token_type、scope；
    # 出参永不回显，断开授权与移除时清空
    oauth_tokens_encrypted: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    # OAuth 状态：none 未授权 / pending 已发起待授权 /
    # authorized 已授权 / expired 已过期 / failed 授权失败
    oauth_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="none"
    )
    # 技能已装版本号：添加时记当时版本，管理员更新后自动
    # 升级同步为新版；MCP 插件为空
    installed_version: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )
    # 创建时间，UTC，添加时刻
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC，启停与令牌刷新时刷新
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未移除，非空已移除不可调用
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class PluginToolCall(Base):
    """插件工具调用审计表模型，对应 plugin_tool_calls 表（013 新建）。

    每次 MCP 工具调用一行：只读工具直接执行记 succeeded/
    failed；高风险工具先落 pending_confirmation 等用户
    逐次确认，确认后才执行，拒绝或过期不执行。参数只存
    脱敏摘要进审计，待确认的完整参数加密存放、执行或
    作废后立即清空。管理员可在审计清单查看，密钥与完整
    敏感参数永不进本表摘要与出参。
    """

    # 数据库表名
    __tablename__ = "plugin_tool_calls"

    # 主键，不透明字符串 ID，ptc_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 调用人用户 ID，关联 users.id，只能以本人权限调用
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 插件 ID，关联 plugins.id
    plugin_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 工具名称，外部 MCP 服务提供的工具名
    tool_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 风险等级：read 只读直接执行 / high 高风险逐次确认
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    # 确认状态：not_required 只读无需确认 / pending 待确认 /
    # approved 已批准 / rejected 已拒绝 / expired 已过期作废
    confirmation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_required"
    )
    # 执行状态：pending_confirmation 待确认未执行 /
    # succeeded 成功 / failed 失败 / rejected 已拒绝未执行 /
    # expired 已过期未执行
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    # 参数脱敏摘要 JSON：敏感键打码、长文本截断，供确认弹窗
    # 与审计展示，不含密钥明文
    args_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 待确认完整参数 Fernet 密文 JSON：确认后解密执行，
    # 执行、拒绝、过期后立即清空，不长期留存完整参数
    args_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 结果摘要，截断后的人话或文本摘要，不含完整外部响应
    result_summary: Mapped[str | None] = mapped_column(
        String(1000), nullable=True
    )
    # 失败原因人话，不透传外部服务原始响应与内部地址
    error_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 关联会话 ID，聊天调用时有，关联 conversations.id
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 关联回答消息 ID，聊天调用时有，关联 messages.id
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 执行耗时毫秒，未执行为空
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 用户确认或拒绝时间，UTC
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 实际执行时间，UTC，未执行为空
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 待确认过期时间，UTC；过期未确认自动作废
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 调用来源端：desktop / web / mobile
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 调用操作 IP，可为空，审计用
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 创建时间，UTC，调用发起时刻，审计列表倒序依据
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC，确认与执行状态变化时刷新
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除；审计记录不提供删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class PluginSkillRun(Base):
    """技能沙箱运行记录表模型，对应 plugin_skill_runs 表（013 新建）。

    每次技能脚本沙箱执行一行：入参只存脱敏摘要，输出
    只存截断摘要，产物文件另存 plugin_artifacts 与
    files 表。脚本在隔离子进程限时限资源执行，失败
    如实记 failed 与原因，不冒充成功。
    """

    # 数据库表名
    __tablename__ = "plugin_skill_runs"

    # 主键，不透明字符串 ID，psr_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 运行人用户 ID，关联 users.id，产物只归本人下载
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 技能插件 ID，关联 plugins.id
    plugin_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 运行时技能版本号，自动升级后记新版
    skill_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # 运行状态：succeeded 成功 / failed 失败含超时与超限
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # 入口脚本相对路径，如 scripts/main.py
    script_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 入参脱敏摘要 JSON：敏感键打码、长文本截断
    input_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 输出摘要：标准输出截断文本，超限标记已截断
    output_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 失败原因人话：超时、内存超限、脚本异常摘要等
    error_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 关联会话 ID，聊天触发时有，关联 conversations.id
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 关联回答消息 ID，聊天触发时有，关联 messages.id
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 是否实际启用网络命名空间隔离：1 已隔离 / 0 未隔离
    # （技能申请网络或环境不支持时如实记录）
    network_isolated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 运行耗时毫秒
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 创建时间，UTC，运行发起时刻
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除；运行记录不提供删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class PluginArtifact(Base):
    """沙箱产物表模型，对应 plugin_artifacts 表（013 新建）。

    沙箱 output 目录产物逐个落文件存储并记本表，文件
    元数据在 files 表（category=plugin_artifact），
    本表记归属与运行关联，下载时校验本人或管理员。
    """

    # 数据库表名
    __tablename__ = "plugin_artifacts"

    # 主键，不透明字符串 ID，par_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 产物所属运行 ID，关联 plugin_skill_runs.id
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 产物所有者用户 ID，关联 users.id，只本人可下载
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 技能插件 ID，关联 plugins.id
    plugin_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 文件元数据 ID，关联 files.id，存储键与哈希在该表
    file_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 产物文件名，沙箱 output 相对名，下载时作文件名
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    # 产物 MIME 类型，按扩展名推断
    mime_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 产物大小，字节
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空不可下载
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class PluginOAuthState(Base):
    """OAuth 授权状态表模型，对应 plugin_oauth_states 表（013 新建）。

    授权码加 PKCE 流程的服务端状态：state 只存哈希，
    code_verifier 加密存放，回调校验 state 未过期未
    使用后换令牌并立即标记 used_at 防重放。回调接口
    无登录态，靠本表把授权结果绑回发起用户与插件。
    """

    # 数据库表名
    __tablename__ = "plugin_oauth_states"

    # 主键，不透明字符串 ID，pos_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # state 的 sha256 哈希，唯一键防重复，原文只出现在授权链接
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 发起授权用户 ID，关联 users.id，令牌只归本人
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 插件 ID，关联 plugins.id
    plugin_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # PKCE code_verifier Fernet 密文，换令牌时解密，用后清空
    code_verifier_encrypted: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    # 本次授权使用的回调地址，换令牌时须与授权时一致
    redirect_uri: Mapped[str] = mapped_column(String(1000), nullable=False)
    # 过期时间，UTC；过期回调一律拒绝
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 使用时间，UTC；非空表示已回调过，防重放
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC，发起授权时刻
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

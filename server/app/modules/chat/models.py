"""聊天任务域数据层（chat）。

表模型与 001_init.sql 及增量 005_chat.sql 一一对应：
conversations 会话、messages 消息、message_sources 回答出处、
chat_attachments 聊天附件、conversation_context_summaries
长会话上下文摘要、usage_records 模型用量、low_score_reviews
低分复盘。User、FileRecord、AuditLog 复用账号域模型，
ModelConfig、PersonalMemory 复用模型域业务层接口，不重复映射。
全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC 存储
（naive datetime，库表 datetime(3)），ID 字符串不透明。
分享快照存 conversation_shares 表（009 增量），令牌只存哈希。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime
# decimal.Decimal：路由置信度与成本金额精确数值类型
from decimal import Decimal

# SQLAlchemy 列类型
from sqlalchemy import JSON, BigInteger, DateTime, Integer, Numeric, String, Text
# MySQL 长文本类型，消息正文与提取文本使用
from sqlalchemy.dialects.mysql import LONGTEXT

# 长文本列类型：MySQL 用 LONGTEXT，其他库回落 TEXT 便于测试
LongText = Text().with_variant(LONGTEXT(), "mysql")
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class Conversation(Base):
    """会话表模型，对应 conversations 表：聊天与任务同一实体。

    kind 区分 chat 聊天与 task 任务；task_status 只对任务会话
    有值，只反映回答进度，不代表外部工具已经执行。
    generating_message_id 指向当前生成中回答，供刷新恢复订阅；
    无生成中回答时为空。删除只打 deleted_at 逻辑标记。
    """

    # 数据库表名
    __tablename__ = "conversations"
    # 主键，不透明字符串 ID，conv_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 所属用户 ID，关联 users.id，本人隔离判权依据
    owner_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 类型：chat 聊天 / task 任务
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="chat")
    # 任务状态：pending/running/waiting_confirmation/completed/failed，聊天为 NULL；最长值 20 字符，字段须 32 宽
    task_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 会话标题，接口限制最长 100 字，首条提问后可自动生成
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 最近一次发送选用模型 ID，关联 models.id
    model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 当前生成中回答消息 ID，关联 messages.id，无生成中回答为 NULL
    generating_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 最近消息时间 UTC，列表排序优先依据
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 自动化来源 ID，关联 automations.id，定时执行会话写入；
    # 非空时抑制 task 通知只发 automation 通知防重复
    automation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不可检索
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class Message(Base):
    """消息表模型，对应 messages 表：用户提问与 AI 回答共用。

    回答状态 generating/completed/stopped/failed；score 可空，
    NULL 未评分、0 为真实评 0 分。superseded_at 非空表示已被
    重新生成或修改问题的新分支替代，默认历史不展示但保留追溯。
    client_request_id 与作用域组成幂等键防重复发送。路由、确认、
    发送选项只存业务代码与选项快照，不存内部提示词和密钥。
    """

    # 数据库表名
    __tablename__ = "messages"
    # 主键，不透明字符串 ID，msg_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 会话 ID，关联 conversations.id
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 角色：user 用户 / assistant 助手 / system 系统
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # 消息正文 Markdown 文本，渲染时转义显示不执行其中代码
    content: Mapped[str | None] = mapped_column(LongText, nullable=True)
    # 状态：generating/completed/stopped/failed/waiting_confirmation，
    # 用户消息为 completed；最长值 20 字符，字段须 32 宽（020）
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="completed")
    # 父消息 ID：回答指向提问，重新生成指向原回答，修改提问指向原提问
    parent_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 用户评分 0 到 10，NULL 未评分，0 表示真实评 0 分
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 可选纠错反馈，最长 500 字，低分引导但不强制填写
    feedback: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 生成模型 ID，关联 models.id，未调用模型时为空
    model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 意图主路线：general/attachment/knowledge/web/tool
    route: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 意图全部命中路线 JSON 数组，组合意图含多项
    route_routes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 意图路由置信度，0 到 1
    route_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    # 路线可用性：available/partially_available/not_available/needs_confirmation
    route_availability: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 路由判断依据代码 JSON 数组，只存代码不存内部提示词
    route_reason_codes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 待确认内容 JSON，含 prompt 与 options，模糊问题澄清时使用
    confirmation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 发送选项快照 JSON，含模型深度思考智能搜索权限档位工作区名，不含密钥
    send_options: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 客户端幂等键，同一会话内唯一，防重复发送重新生成与修改问题
    client_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 承接的待确认回答消息 ID，关联 messages.id
    reply_to_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 选中的待确认选项标识，如 answer_general 按通用知识回答
    confirmation_option_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 幂等键作用域：send 发送/regenerate 重新生成/edit 修改问题
    client_request_scope: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 输入 token 数
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 输出 token 数
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 语义缓存命中：1 是 0 否，第一版恒 0
    cache_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 生成失败错误码，如 MODEL_TIMEOUT，不透传供应商原始响应
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 可展示失败原因，不存供应商原始响应堆栈与密钥
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 被新分支替代时间 UTC，NULL 为当前分支，非空保留追溯但默认不展示
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 替代本消息的新消息 ID，关联 messages.id
    superseded_by_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 回答开始生成时间 UTC
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 回答进入完成停止或失败终态时间 UTC
    generation_finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 用户请求停止生成时间 UTC
    stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 该回答已发布的最大 SSE 事件序号，断线重连与恢复使用
    last_event_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不可检索
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile，回答记触发提问的端
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class MessageSource(Base):
    """回答出处表模型，对应 message_sources 表。

    第一版普通聊天不发送出处、不伪造来源；本模型供后续企业
    知识库与联网搜索接入时保存真实出处和引用片段。
    """

    # 数据库表名
    __tablename__ = "message_sources"
    # 主键，不透明字符串 ID，src_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 回答消息 ID，关联 messages.id
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 来源类型：document 企业资料 / web 联网网页
    source_type: Mapped[str] = mapped_column(String(16), nullable=False, default="document")
    # 来源资料 ID，关联 documents.id，联网出处为空
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 来源切片 ID，关联 document_chunks.id
    chunk_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 来源元素 ID，关联 document_elements.id
    element_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 出处标题快照
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 来源链接，联网网页出处填写
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 出处页码，分页文档填写，无页码为 NULL
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 引用片段快照，不得包含当前用户无权查看内容
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 出处展示顺序
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class ChatAttachment(Base):
    """聊天附件表模型，对应 chat_attachments 表：先上传后绑定。

    上传时 conversation_id 与 message_id 为空，发送时在同一事务
    绑定。文本、代码和脚本提取文本；图片视觉分析；Office、PDF
    发送时 MinerU 解析回填不自动入库；可执行隔离绝不执行。
    提取文本只供服务端组装上下文，不通过附件接口下发。
    """

    # 数据库表名
    __tablename__ = "chat_attachments"
    # 主键，不透明字符串 ID，att_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 会话 ID，关联 conversations.id，上传后未绑定时为 NULL
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 绑定用户消息 ID，关联 messages.id，上传后未发送时为 NULL
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 文件 ID，关联 files.id
    file_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 上传者 ID，关联 users.id，附件只归上传者
    uploader_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 附件类别：text/code/image/office/pdf/executable/other
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="other")
    # 解析状态：ready/pending_parse/not_parsed/failed
    parse_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_parse")
    # 分析方式：text/static_text/vision 图片视觉/mineru 解析/none
    analysis_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    # 附件提取文本，只供服务端组装上下文，不下发客户端
    extracted_text: Mapped[str | None] = mapped_column(LongText, nullable=True)
    # 提取文本字符数，第一版最多保存 500000 字
    extracted_text_chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 提取文本是否因超过上限被截断：0 否/1 是，只分析前一部分
    extracted_text_truncated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 附件解析失败或暂未解析原因代码
    parse_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 附件解析失败或暂未解析可展示原因
    parse_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 同一消息内附件展示顺序
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 附件绑定会话与消息时间 UTC
    bound_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 未绑定附件过期时间 UTC，绑定后为 NULL，过期逻辑删除并清理文件
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class ConversationContextSummary(Base):
    """上下文摘要表模型，对应 conversation_context_summaries 表。

    长会话较早轮次自动压缩成结构化核心摘要，原始消息完整保留。
    摘要只服务当前会话，不自动写入个人长期记忆；本人可经专用
    接口只读查看正文，他人不可见。分支变化时旧摘要失效。
    """

    # 数据库表名
    __tablename__ = "conversation_context_summaries"
    # 主键，不透明字符串 ID，ccs_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 会话 ID，关联 conversations.id
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 所属用户 ID，关联 users.id，供隔离校验
    owner_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 摘要版本号，同一会话内递增
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # 摘要状态：generating 生成中/ready 可用/stale 已失效/failed 失败
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ready")
    # 核心摘要正文，供服务端组装上下文；仅本人专用接口只读查看
    summary_text: Mapped[str | None] = mapped_column(LongText, nullable=True)
    # 结构化摘要 JSON，含目标决定约束偏好实体事实已完成与未完成事项
    structured_summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 摘要覆盖起始消息 ID，关联 messages.id
    covered_from_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 摘要覆盖截止消息 ID，关联 messages.id
    covered_through_message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 摘要覆盖的当前分支消息条数
    covered_message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 被压缩原文估算 token 数
    source_token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 摘要估算 token 数，目标不超过 2000
    summary_token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 生成摘要模型 ID，关联 models.id
    model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 是否含企业内部资料：1 是只能用公司指定模型生成 0 否
    contains_internal_data: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 摘要生成完成时间 UTC
    generated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 摘要失效时间 UTC，分支变化或人工失效时填写
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 摘要生成失败错误码
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class UsageRecord(Base):
    """用量记录表模型，对应 usage_records 表：每次模型调用一行。

    聊天生成与上下文摘要分别记 chat/context_summary；未开通
    路线不调用模型、不写用量。token 是否估算单独标记，不把
    估算值冒充供应商精确账单。
    """

    # 数据库表名
    __tablename__ = "usage_records"
    # 主键，不透明字符串 ID，use_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 模型 ID，关联 models.id
    model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 会话 ID，关联 conversations.id
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 消息 ID，关联 messages.id
    message_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 上下文摘要 ID，关联 conversation_context_summaries.id
    summary_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 来源端：desktop/web/mobile
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 输入 token 数
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 输出 token 数
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 估算成本金额，第一版无价格表时记 0
    cost_amount: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=Decimal("0"))
    # 语义缓存命中：1 是 0 否，第一版恒 0
    cache_hit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # token 是否估算：1 供应商未返回用量时估算，0 供应商真实用量
    token_estimated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 调用类型：chat/context_summary/route/embed/rerank
    call_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class LowScoreReview(Base):
    """低分复盘表模型，对应 low_score_reviews 表。

    一条回答至多一行；低于企业阈值进入 pending，改到阈值以上
    转 resolved 保留痕迹，再次低分可回到 pending。评分与反馈
    快照供管理统计复盘，不复制到重新生成的新回答。
    """

    # 数据库表名
    __tablename__ = "low_score_reviews"
    # 主键，不透明字符串 ID，lsr_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 低分回答消息 ID，关联 messages.id，唯一
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 复盘状态：pending 待复盘/resolved 已退出待复盘或已处理
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 最近一次进入或更新复盘时的评分快照 0 到 10
    score_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 最近一次低分纠错反馈快照
    feedback_snapshot: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 最近一次评分变更时间 UTC
    last_score_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 退出待复盘或复盘处理完成时间 UTC
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 复盘人 ID，关联 users.id
    reviewer_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 复盘备注
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 管理员复盘处理时间 UTC
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class ConversationShare(Base):
    """会话分享表模型，对应 conversation_shares 表（009 增量建表）。

    分享创建时刻冻结对话快照（标题与当前分支消息含出处）存
    snapshot JSON，之后的新消息与分支变化不影响已分享内容。
    visibility 分 internal 企业内部（查看须登录）与 public
    公开链接（无需登录）两档。令牌明文只在创建响应出现一次，
    库里只存 token_hash sha256 哈希，列表拼不出链接。
    状态不存冗余列：revoked_at 非空已撤销、expires_at 到期
    已过期、其余有效；撤销同时打 deleted_at 逻辑删除，
    行保留供列表展示已撤销状态与审计追溯。
    """

    # 数据库表名
    __tablename__ = "conversation_shares"
    # 主键，不透明字符串 ID，shr_ 加随机串
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 被分享会话 ID，关联 conversations.id
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 分享创建者 ID，关联 users.id，列表与撤销判权依据
    owner_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 可见范围：internal 企业内部须登录 / public 公开链接无需登录
    visibility: Mapped[str] = mapped_column(String(16), nullable=False)
    # 分享令牌 sha256 哈希，64 位十六进制，唯一；明文不落库
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 分享时刻会话标题快照，会话改名不影响分享页标题
    title_snapshot: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 对话快照 JSON：{title, messages[{role,content,createdAt,sources}]}
    snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 快照消息条数，列表与审计快速展示不解析 JSON
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 累计查看次数，成功打开一次加一
    view_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 最近一次成功查看时间 UTC，从未查看为 NULL
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 过期时间 UTC，NULL 长期有效；到期查看统一 404
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 撤销时间 UTC，NULL 未撤销；非空链接立即失效
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC 存储
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC 存储
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，撤销时填写，行保留供列表与审计
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop/web/mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop/web/mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

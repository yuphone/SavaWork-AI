"""管理统计域出入参模型（admin）。

对应契约 docs/api/paths/admin.yaml 本批六个接口：
用量总览、按员工统计、用量导出（文件响应无模型）、
低分回答列表、标记低分已复盘、操作审计日志。
字段小驼峰、ID 字符串不透明、时间 ISO 8601 带时区（UTC），
可选字段为空时由接口层 exclude_none 省略，与契约一致。
员工对话查看（应答审计）两个接口模型在本文件末尾。
"""

# pydantic 基础模型与字段约束
from pydantic import BaseModel, Field


class PlatformStatsOut(BaseModel):
    """按来源端拆分的一行：某端消息数。"""

    # 来源端：desktop 桌面端、web 网页端、mobile 手机端
    platform: str
    # 该端消息数（提问加回答，当前分支未删除）
    messageCount: int


class ModelStatsOut(BaseModel):
    """按模型拆分的一行：某模型回答数与用量。"""

    # 模型标识，历史用量无模型标识时为 unknown
    modelId: str
    # 模型名称，模型已删除时取库内留存名称，无记录为未知模型
    modelName: str
    # 该模型回答数（用量记录关联的不同回答消息数）
    messageCount: int
    # 该模型用量总 token 数（输入加输出，含摘要等全部调用类型）
    tokens: int


class DailyStatsOut(BaseModel):
    """按天趋势的一行：某天消息数与活跃员工数。"""

    # 日期，按 Asia/Shanghai 自然日，如 2026-12-25
    date: str
    # 当天消息数（提问加回答，当前分支未删除）
    messageCount: int
    # 当天活跃员工数（当天发过消息的不同员工数）
    activeUsers: int


class StatsOverviewOut(BaseModel):
    """用量总览：总量加按来源端、按模型、按天三种拆分。"""

    # 时间范围内活跃员工数（发过消息的不同员工数）
    activeUsers: int
    # 时间范围内新建会话数（未删除会话）
    conversationCount: int
    # 消息总数（提问加回答，当前分支未删除）
    messageCount: int
    # 模型用量总 token 数（输入加输出，全部调用类型）
    totalTokens: int
    # 平均评分（已评分回答，保留两位小数），无评分时省略
    averageRating: float | None = None
    # 低分回答数（评分低于企业低分阈值，默认低于 6 分）
    lowScoreCount: int
    # 按来源端拆分，桌面、网页、手机三端固定顺序含零值
    byPlatform: list[PlatformStatsOut]
    # 按模型拆分，按用量 token 倒序
    byModel: list[ModelStatsOut]
    # 按天趋势，范围内每一天一行含零值，按日期正序
    daily: list[DailyStatsOut]


class StatsUserOut(BaseModel):
    """用量统计里的员工简要信息。"""

    # 员工标识
    id: str
    # 员工姓名，无显示名时取邮箱
    name: str
    # 员工邮箱
    email: str


class UserStatsOut(BaseModel):
    """单个员工的用量统计一行。"""

    # 员工简要信息
    user: StatsUserOut
    # 时间范围内新建会话数（未删除会话）
    conversationCount: int
    # 消息数（提问加回答，当前分支未删除）
    messageCount: int
    # 用量总 token 数（输入加输出，全部调用类型）
    tokens: int
    # 平均评分（已评分回答，保留两位小数），无评分时省略
    averageRating: float | None = None
    # 最近活跃时间（范围内最后一条消息时间），无消息时省略
    lastActiveAt: str | None = None


class LowScoreUserOut(BaseModel):
    """低分回答提问员工简要信息。"""

    # 员工标识
    id: str
    # 员工姓名，无显示名时取邮箱
    name: str


class LowScoreMessageOut(BaseModel):
    """低分回答条目：问答、评分与复盘状态。"""

    # 回答消息标识，标记处理时以此定位
    messageId: str
    # 所属会话标识，可跳转看完整对话
    conversationId: str
    # 会话标题，无标题时为新对话或新任务
    conversationTitle: str
    # 提问员工
    user: LowScoreUserOut
    # 原提问全文，提问已不可见时为空字符串
    question: str
    # 低分回答全文
    answer: str
    # 当前评分，0 到 10 分，低于企业低分阈值
    score: int
    # 员工纠错反馈，有则展示，无则省略
    feedback: str | None = None
    # 处理状态：pending 待复盘、handled 已复盘
    status: str
    # 处理说明，已复盘且填写时有
    handleNote: str | None = None
    # 处理人姓名，已复盘时有
    handledBy: str | None = None
    # 处理时间，已复盘时有，ISO 8601 带时区
    handledAt: str | None = None
    # 回答时间，ISO 8601 带时区
    createdAt: str


class HandleLowScoreIn(BaseModel):
    """标记低分已复盘入参，整个请求体可省略。"""

    # 处理说明，可选，如已补充资料、已修正知识库，最长 500 字
    note: str | None = Field(default=None, max_length=500)


class AuditActorOut(BaseModel):
    """审计日志操作人简要信息。"""

    # 操作人标识，系统自动动作时为 system
    id: str
    # 操作人姓名，系统自动动作时为「系统」，无显示名时取邮箱
    name: str


class AuditLogOut(BaseModel):
    """审计日志条目：谁、在哪个端、做了什么。"""

    # 日志唯一标识
    id: str
    # 操作人
    actor: AuditActorOut
    # 动作编码，如 auth.login、document.delete、admin.stats_export
    action: str
    # 操作对象类型，如 document、user、message，无则省略
    targetType: str | None = None
    # 操作对象标识，无则省略
    targetId: str | None = None
    # 操作对象名称，详情里留存名称时展示，无则省略
    targetName: str | None = None
    # 补充说明，详情脱敏后拼成可读文本，无则省略
    detail: str | None = None
    # 来源端：desktop 桌面端、web 网页端、mobile 手机端
    platform: str
    # 操作时间，ISO 8601 带时区
    createdAt: str


class AdminConversationOwnerOut(BaseModel):
    """应答审计会话归属员工简要信息。"""

    # 员工标识
    id: str
    # 员工姓名，无显示名时取邮箱
    name: str
    # 员工邮箱
    email: str


class AdminConversationOut(BaseModel):
    """应答审计会话条目：归属员工、标题与删除状态。"""

    # 会话唯一标识
    id: str
    # 类型：chat 聊天、task 任务
    kind: str
    # 会话标题，无标题时为新对话或新任务
    title: str
    # 会话归属员工
    owner: AdminConversationOwnerOut
    # 是否已被员工逻辑删除，管理员仍可查看追溯
    deleted: bool
    # 当前分支未删除消息数
    messageCount: int
    # 最后消息时间，无消息时省略，ISO 8601 带时区
    lastMessageAt: str | None = None
    # 创建时间，ISO 8601 带时区
    createdAt: str
    # 最近更新时间，ISO 8601 带时区
    updatedAt: str
    # 创建来源端：desktop 桌面端、web 网页端、mobile 手机端
    createdPlatform: str


class AdminMessageOut(BaseModel):
    """应答审计消息条目：提问或回答正文与状态。"""

    # 消息唯一标识
    id: str
    # 所属会话标识
    conversationId: str
    # 发送方：user 员工、assistant 随应AI
    role: str
    # 消息正文，渲染时转义不执行
    content: str
    # 回答状态，仅 assistant 有
    status: str | None = None
    # 员工评分 0 到 10，未评分时省略
    rating: int | None = None
    # 员工纠错反馈，有则下发
    feedback: str | None = None
    # 实际生成模型标识，未调用模型时省略
    modelId: str | None = None
    # 消息时间，ISO 8601 带时区
    createdAt: str


class AdminConversationDetailOut(BaseModel):
    """应答审计会话详情：会话信息加全部当前分支消息。"""

    # 会话条目
    conversation: AdminConversationOut
    # 消息列表，按时间正序
    items: list[AdminMessageOut]

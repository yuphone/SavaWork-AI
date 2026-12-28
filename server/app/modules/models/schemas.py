"""模型设置域出入参模型（models）。

请求与响应结构按契约 docs/api/paths/models.yaml 定义，字段小驼峰、
ID 字符串、时间 ISO 8601 带时区。库表蛇形字段在业务层映射到本
模型，不直接暴露数据库字段名。只支持 OpenAI 兼容协议，不设协议
选择字段。所有 Key 只在入参出现，出参永不带 Key 明文、密文与
掩码（契约 Model 无掩码字段，不自行添加）。修改类入参全部可选，
业务层以 model_fields_set 区分「没传」与「传了空字符串」：
apiKey 没传不改、传空字符串清除为无 Key；defaultModelId 没传
不改、传空字符串清除偏好回落企业默认。
"""

# typing.Literal：模型类型枚举 chat/embedding/reranker/asr
from typing import Literal

# pydantic 基础模型、配置、字段定义与字段校验器
from pydantic import BaseModel, ConfigDict, Field, field_validator


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


def _strip_required(
    # 待校验的必填文本，如模型名称、模型名、服务地址
    value: str,
) -> str:
    """校验必填文本去空格后非空。

    入参：value 客户端传入的文本。
    返回值：去首尾空格后的文本，统一存储与比对口径。
    异常：全是空格抛 ValueError，由全局校验处理转 400 details。
    """
    # 去首尾空格，避免「空格名」绕过 minLength 入库
    stripped = value.strip()
    # 去空格后为空视为没填，拒绝
    if not stripped:
        raise ValueError("不能为空")
    # 返回去空格后的文本
    return stripped


class ModelRequestIn(_CamelModel):
    """添加模型入参，对应契约 ModelRequest，企业与个人共用。

    连通测试接口也复用本结构：用提交的地址与 Key 发最小对话
    请求验证，不落库。
    """

    # 展示名称，如「通义千问 Max」，1 到 50 字，同范围内不许重名
    name: str = Field(min_length=1, max_length=50)
    # 服务商处真实模型名，如 qwen-max，1 到 200 字
    modelName: str = Field(min_length=1, max_length=200)
    # 模型服务地址，OpenAI 兼容格式，最多 1000 字；
    # 企业模型可内网，个人模型只许公网 https，业务层再校验
    baseUrl: str = Field(min_length=1, max_length=1000)
    # 访问 Key，可选；不传或空字符串为无 Key 本地模型，
    # 服务端 Fernet 加密存储，接口不回显
    apiKey: str | None = None
    # 模型类型：chat 对话 / embedding 向量 / reranker 重排序 /
    # asr 语音，历史缺省 chat；个人模型只许 chat，企业 asr 供语音输入
    modelType: Literal["chat", "embedding", "reranker", "asr"] = "chat"
    # 向量维度，仅 embedding 模型可选；有值时连通与调用显式传 dimensions
    embeddingDimensions: int | None = Field(default=None, ge=1, le=65536)
    # 是否支持深度思考，决定输入框深度思考开关是否可用，默认不支持
    supportsDeepThinking: bool = False
    # 是否公司指定模型；企业自主设置，仅管理员添加企业模型时可设 true，
    # 个人模型传 true 由业务层返回 400，默认未指定
    companyDesignated: bool = False
    # 模型可用上下文窗口 token 数，可选；未填时聊天按服务端默认预算
    contextWindowTokens: int | None = Field(default=None, ge=1024)

    @field_validator("name", "modelName", "baseUrl")
    @classmethod
    def check_required_text(
        cls,
        # 待校验的必填文本字段值
        value: str,
    ) -> str:
        """校验必填文本去空格后非空，入参 value，出参去空格文本。"""
        # 复用统一必填文本校验
        return _strip_required(value)


class UpdateAdminModelIn(_CamelModel):
    """修改企业模型入参，对应 PATCH /admin/models/{modelId}。

    全部字段可选，只传要改的；apiKey 没传不改、传空字符串清除
    为无 Key。停用默认模型时业务层自动顺延下一个启用模型为默认。
    """

    # 新展示名称，1 到 50 字，未传不改
    name: str | None = Field(default=None, min_length=1, max_length=50)
    # 新服务商真实模型名，1 到 200 字，未传不改
    modelName: str | None = Field(default=None, min_length=1, max_length=200)
    # 新服务地址，最多 1000 字，未传不改；可内网，危险目标仍拦截
    baseUrl: str | None = Field(default=None, min_length=1, max_length=1000)
    # 新 Key，未传不改、传空字符串清除；加密存储不回显
    apiKey: str | None = None
    # 模型类型，未传不改；改类型时业务层按同类型重新处理默认隔离
    modelType: Literal["chat", "embedding", "reranker", "asr"] | None = None
    # 向量维度，未传不改；仅 embedding 模型使用
    embeddingDimensions: int | None = Field(default=None, ge=1, le=65536)
    # 是否支持深度思考，未传不改
    supportsDeepThinking: bool | None = None
    # 是否公司指定模型，未传不改；企业自主设置，在线或私有化均可
    companyDesignated: bool | None = None
    # 模型可用上下文窗口 token 数，未传不改，聊天压缩预算据此收紧
    contextWindowTokens: int | None = Field(default=None, ge=1024)
    # 是否启用，未传不改；停用后员工不能再选，正在生成的回答不受影响
    enabled: bool | None = None

    @field_validator("name", "modelName", "baseUrl")
    @classmethod
    def check_optional_text(
        cls,
        # 待校验的可选文本字段值，可为空表示未传
        value: str | None,
    ) -> str | None:
        """校验可选文本：传了就去空格且不能为空，入参 value，出参同口径。"""
        # 未传（None）原样返回，业务层按没传处理
        if value is None:
            return None
        # 传了文本走必填校验，全空格拒绝
        return _strip_required(value)


class UpdatePersonalModelIn(_CamelModel):
    """修改个人模型入参，对应 PATCH /me/models/{modelId}。

    全部字段可选，只传要改的；个人模型无启用开关（不用就删），
    地址只许公网 https。apiKey 没传不改、传空字符串清除。
    """

    # 新展示名称，1 到 50 字，未传不改
    name: str | None = Field(default=None, min_length=1, max_length=50)
    # 新服务商真实模型名，1 到 200 字，未传不改
    modelName: str | None = Field(default=None, min_length=1, max_length=200)
    # 新服务地址，最多 1000 字，未传不改；只许公网 https
    baseUrl: str | None = Field(default=None, min_length=1, max_length=1000)
    # 新 Key，未传不改、传空字符串清除；加密存储不回显
    apiKey: str | None = None
    # 是否支持深度思考，未传不改
    supportsDeepThinking: bool | None = None
    # 模型可用上下文窗口 token 数，未传不改
    contextWindowTokens: int | None = Field(default=None, ge=1024)

    @field_validator("name", "modelName", "baseUrl")
    @classmethod
    def check_optional_text(
        cls,
        # 待校验的可选文本字段值，可为空表示未传
        value: str | None,
    ) -> str | None:
        """校验可选文本：传了就去空格且不能为空，入参 value，出参同口径。"""
        # 未传（None）原样返回，业务层按没传处理
        if value is None:
            return None
        # 传了文本走必填校验，全空格拒绝
        return _strip_required(value)


class ModelOut(_CamelModel):
    """模型条目出参，对应契约 Model，企业与个人共用。

    baseUrl 只在管理员看企业模型、本人看个人模型时下发，员工看
    企业模型时不下发（接口层 exclude_none 省略该字段）；Key 明文、
    密文与掩码永不出现在出参。
    """

    # 模型唯一标识，发消息时以此引用，mdl_ 前缀
    id: str
    # 展示名称
    name: str
    # 服务商处真实模型名
    modelName: str
    # 模型服务地址；员工看企业模型时为空且被省略不下发
    baseUrl: str | None = None
    # 来源：company 企业统一配置 / personal 员工个人添加
    source: str
    # 是否企业默认模型，个人模型恒为 false
    isDefault: bool
    # 是否启用中，停用企业模型只在管理员列表出现
    enabled: bool
    # 模型类型：chat 对话 / embedding 向量 / reranker 重排序 /
    # asr 语音，历史模型缺省 chat，默认按类型隔离
    modelType: Literal["chat", "embedding", "reranker", "asr"]
    # 向量维度，未配置时省略
    embeddingDimensions: int | None = None
    # 是否支持深度思考
    supportsDeepThinking: bool
    # 是否公司指定模型；true 表示企业自主决定可处理公司内部资料，
    # 个人模型恒为 false
    companyDesignated: bool
    # 模型可用上下文窗口 token 数，未配置时省略
    contextWindowTokens: int | None = None
    # 创建来源端：desktop 桌面端 / web 网页端 / mobile 手机端
    platform: str


class ModelListOut(_CamelModel):
    """模型列表出参，对应 GET /models 与 GET /admin/models。"""

    # 模型条目列表，默认模型排第一
    items: list[ModelOut]


class ModelTestResultOut(_CamelModel):
    """连通测试结果出参，对应契约 ModelTestResult。

    失败原因只给归类后的人话，不透传服务商原始响应（可能含
    敏感信息）；耗时只在连通时有。
    """

    # 是否连通并成功返回
    ok: bool
    # 往返耗时毫秒，连通时有，失败时省略
    latencyMs: int | None = None
    # 结果提示：成功说明或失败原因人话，如 Key 无效、地址不可达
    message: str | None = None


class MemoryTextIn(_CamelModel):
    """保存个人记忆入参，对应 PUT /me/memory，整段保存。"""

    # 记忆整段文本，可按行写多条，最多 10000 字；空字符串清空
    content: str = Field(max_length=10000)


class MemoryTextOut(_CamelModel):
    """个人记忆文本框出参，对应契约 MemoryText。"""

    # 记忆整段文本，空字符串表示无记忆
    content: str
    # 最近更新时间，ISO 8601 带时区字符串；无记录时为空
    updatedAt: str | None = None


class MySettingsIn(_CamelModel):
    """修改个人设置入参，对应 PUT /me/settings，只传要改的字段。"""

    # 偏好的默认模型标识，未传不改、传空字符串清除回落企业默认；
    # 传了非空须是本人可用模型，业务层校验不通过返回 400
    defaultModelId: str | None = None
    # 是否启用个人记忆，未传不改；关闭后手动保存非空记忆被拦截
    memoryEnabled: bool | None = None
    # 是否接收任务完成通知，未传不改
    notifyTaskDone: bool | None = None
    # 是否接收审批结果通知，未传不改
    notifyApproval: bool | None = None


class MySettingsOut(_CamelModel):
    """个人设置出参，对应契约 MySettings，无记录时返回契约默认值。"""

    # 偏好的默认模型标识，空字符串表示未设、用企业默认
    defaultModelId: str
    # 是否启用个人记忆，默认 true
    memoryEnabled: bool
    # 是否接收任务完成通知，默认 true
    notifyTaskDone: bool
    # 是否接收审批结果通知，默认 true
    notifyApproval: bool


class AdminSettingsIn(_CamelModel):
    """修改企业设置入参，对应 PUT /admin/settings，只传要改的字段。"""

    # 企业名称，最多 100 字，展示在登录页与界面标题；未传不改
    companyName: str | None = Field(default=None, max_length=100)
    # 是否开放员工自注册，未传不改；关闭后只能管理员建号，立即生效
    allowSelfRegister: bool | None = None
    # 是否允许公开分享链接，未传不改；随聊天分享功能上线执行
    allowPublicShare: bool | None = None
    # 是否允许员工添加个人插件，未传不改；随插件域上线执行
    allowPersonalPlugins: bool | None = None
    # 是否允许员工添加个人模型，未传不改；关闭后不能新增且
    # 已有个人模型不再下发，立即生效
    allowPersonalModels: bool | None = None
    # 低分阈值，1 到 10，未传不改；随管理统计域低分复盘执行
    lowScoreThreshold: int | None = Field(default=None, ge=1, le=10)
    # 每人定时任务上限，1 到 1000，未传不改；默认 20，
    # 调低后存量保留只拦新建，自动化域执行
    automationLimitPerUser: int | None = Field(default=None, ge=1, le=1000)


class AdminSettingsOut(_CamelModel):
    """企业设置出参，对应契约 AdminSettings，无记录时返回契约默认值。"""

    # 企业名称，未设置时为空字符串
    companyName: str
    # 是否开放员工自注册，默认 true
    allowSelfRegister: bool
    # 是否允许公开分享链接，默认 true
    allowPublicShare: bool
    # 是否允许员工添加个人插件，默认 true
    allowPersonalPlugins: bool
    # 是否允许员工添加个人模型，默认 true
    allowPersonalModels: bool
    # 低分阈值，评分低于此值进复盘清单，默认 6
    lowScoreThreshold: int
    # 每人定时任务上限，默认 20，管理员可调
    automationLimitPerUser: int


class PublicSettingsOut(_CamelModel):
    """公开企业设置出参，对应契约 PublicSettings，未登录可读。

    只暴露企业名称与是否开放自注册两字段，供登录页展示企业名、
    决定是否显示注册入口；其余企业设置（公开分享、个人插件、
    个人模型、低分阈值）不公开，无记录时返回契约默认值。
    """

    # 企业名称，未设置时为空字符串，展示在登录页与界面标题
    companyName: str
    # 是否开放员工自注册，默认 true；关闭时登录页隐藏注册入口，
    # 注册接口同样拒绝，管理员建号不受影响
    allowSelfRegister: bool

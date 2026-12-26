"""模型设置域数据层（models）。

表模型与 docs/sql/001_init.sql 及增量 004_models.sql 一一对应：
models 模型配置（企业与个人一表两用，含 005 的公司指定模型
标记）、personal_memories 个人记忆单文本框、user_settings
个人设置。enterprise_settings 企业设置
已在账号域 models.py 定义，本域 import 复用不重复映射同一表
（与知识库域复用 AuditLog 的口径一致），004 新增的 company_name
与 allow_personal_model 两列已补进账号域 EnterpriseSettings 映射。
User、AuditLog 同样复用账号域模型。全表逻辑删除（deleted_at
标记）、来源端标记、时间 UTC 存储（naive datetime，库表
datetime(3)），ID 字符串不透明。模型 Key 只存 Fernet 密文
（v1: 前缀），明文永不入库、永不出参。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import JSON, DateTime, Integer, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class ModelConfig(Base):
    """模型配置表模型，对应 models 表：企业模型与个人模型一表两用。

    scope=company 为企业模型（owner_user_id 为空，管理员维护，
    全体员工可用）；scope=personal 为个人模型（owner_user_id 为
    本人，仅本人可用）。is_default 只对企业模型有意义，个人模型
    恒 0；enabled 只对企业模型开放修改，个人模型恒 1（不用就删）。
    只支持 OpenAI 兼容协议，provider 恒为 openai。
    supportsDeepThinking 与 contextWindowTokens 无专列，存
    params JSON 同名键。company_designated 是企业自主设置：
    管理员可把在线或私有化部署的企业模型标记为可处理公司
    内部资料，系统不按厂商、地址或部署方式写死；个人模型恒 0。
    """

    # 数据库表名
    __tablename__ = "models"

    # 主键，不透明字符串 ID，mdl_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 模型展示名称，如「通义千问 Max」，契约上限 50 字，库表 200
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 接口协议：只支持 OpenAI 兼容协议，恒为 openai（004 注释口径）
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 服务商处真实模型名，如 qwen-max，契约与库表上限 200 字
    model_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 模型服务地址，OpenAI 兼容格式；企业模型可内网，个人模型只许公网 https
    base_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # API Key 的 Fernet 密文，带 v1: 版本前缀；无 Key 本地模型为空，
    # 接口出参永不带明文、密文与掩码，删除时一并清空作废
    api_key_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 范围：company 企业模型 / personal 个人模型
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="company")
    # 个人模型所有者 ID，关联 users.id；企业模型为空
    owner_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 是否企业默认模型：1 是 0 否，企业模型同时至多一个，个人模型恒 0
    is_default: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 是否启用：1 启用 0 停用；停用后员工列表不再出现，个人模型恒 1
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 公司指定模型企业自主设置：1 企业决定可处理公司内部资料，
    # 0 未指定；在线或私有化均由企业决定，个人模型恒 0（005 加列）
    company_designated: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 模型参数 JSON，存 supportsDeepThinking 是否支持深度思考与
    # contextWindowTokens 可用上下文窗口，其余键不开放编辑
    params: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 连通测试状态：ok/failed/untested；测试接口不带模型 ID 无从落库，
    # 本期留空不写，界面不展示上次状态避免显示过期结论
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 最近测试时间，UTC；本期同 last_test_status 留空不写
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC，默认顺延与列表排序按它取最早
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不可用
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile，出参 platform 取此值
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class PersonalMemory(Base):
    """个人记忆表模型，对应 personal_memories 表：单文本框整段文本。

    一人一行整段文本，可按行写多条，与企业知识库分开、不进资料
    检索。清空是内容置空不删行，AI 立即不再使用旧内容；后期 AI
    自动记忆接入时再评估拆条目，本期不预留条目形态。
    """

    # 数据库表名
    __tablename__ = "personal_memories"

    # 主键，不透明字符串 ID，mem_ 加 32 位十六进制，不出现在出参
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id，记忆只归本人
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 记忆整段文本，可按行写多条，上限 10000 字；空字符串或 NULL 表示无记忆
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 来源：manual 手动 / auto 自动；本期恒为 manual，AI 自动写入随聊天域
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC，出参 updatedAt 取此值
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除；清空记忆不删行，本列本期不写
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class UserSettings(Base):
    """个人设置表模型，对应 user_settings 表：一人一行。

    default_model_id 有专列，逻辑关联 models.id 不建物理外键；
    模型被删或停用后该字段悬空，业务层选模型时回落企业默认，
    不自动改写用户设置。memoryEnabled、notifyTaskDone、
    notifyApproval 三个开关无专列，存 preferences JSON 同名键，
    缺省按契约默认值 true 读。language 列契约无字段，本期不读不写。
    """

    # 数据库表名
    __tablename__ = "user_settings"

    # 主键，不透明字符串 ID，ust_ 加 32 位十六进制，不出现在出参
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id，唯一键 uk_us_user 保证一人一行
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 界面语言，契约无字段界面语言存客户端本地，本期留空不读不写
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 偏好的默认模型 ID，关联 models.id；为空表示用企业默认
    default_model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 其他个人偏好 JSON，本期存 memoryEnabled/notifyTaskDone/
    # notifyApproval 三个开关，缺键按契约默认值 true
    preferences: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除；设置行不提供删除接口
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

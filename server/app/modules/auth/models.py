"""账号域数据层（auth）。

表模型与 docs/sql/001_init.sql 一一对应：users 用户、verification_codes 验证码、
refresh_tokens 刷新令牌、user_devices 登录设备，并引用 enterprise_settings
企业设置、files 文件、audit_logs 审计三张表（账号域读自注册开关、
写头像文件记录与审计）。全表逻辑删除（deleted_at 标记）、来源端标记、
时间 UTC 存储（naive datetime，库表 datetime(3)），ID 字符串不透明。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import JSON, BigInteger, DateTime, Integer, String
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class User(Base):
    """用户表模型，对应 users 表：管理员与员工账号，注销为停用保留对话审计。"""

    # 数据库表名
    __tablename__ = "users"

    # 主键，不透明字符串 ID，如 usr_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 登录邮箱，唯一，同时作为账号标识
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    # 密码加盐哈希，不存明文
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # 显示名，界面称呼用
    display_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 头像文件 ID，关联 files.id，未设置为空
    avatar_file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 固定身份：admin 管理员 / employee 员工
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="employee")
    # 账号状态：active 正常 / disabled 停用
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    # 首次登录须改密标记：1 是 0 否，管理员建号时置 1
    must_change_password: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 注册来源端：desktop / web / mobile，注册时按请求头记录
    registered_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 最近登录时间，UTC
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 停用时间，UTC，注销或管理员停用时写入
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不可检索
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class VerificationCode(Base):
    """邮箱验证码表模型，对应 verification_codes 表：注册与重置，6 位 10 分钟 60 秒重发。"""

    # 数据库表名
    __tablename__ = "verification_codes"

    # 主键，不透明字符串 ID
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 接收验证码的邮箱
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    # 验证码哈希，不存明文
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # 用途：register 注册 / reset_password 重置密码
    purpose: Mapped[str] = mapped_column(String(32), nullable=False, default="register")
    # 过期时间，UTC，签发后 10 分钟
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 使用时间，UTC，非空表示已消费不可再用
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 校验尝试次数，超限后作废防爆破
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 创建时间，UTC，重发间隔按它判断
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class RefreshToken(Base):
    """刷新令牌表模型，对应 refresh_tokens 表：30 天轮换，退出改密停用立即失效，只存哈希。"""

    # 数据库表名
    __tablename__ = "refresh_tokens"

    # 主键，不透明字符串 ID，同时写入令牌 jti 声明
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 刷新令牌哈希，原文只在客户端，服务端按哈希校验
    token_hash: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    # 设备 ID，关联 user_devices.id
    device_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 过期时间，UTC，签发后 30 天，轮换顺延
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 撤销时间，UTC，非空即失效
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 轮换后新令牌 ID，关联本表 id；已撤销且有后继者再被使用判定泄露
    replaced_by_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class UserDevice(Base):
    """登录设备表模型，对应 user_devices 表：常用设备与远程下线。"""

    # 数据库表名
    __tablename__ = "user_devices"

    # 主键，不透明字符串 ID，设备列表与移除以此定位
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 设备名称，登录时客户端上报，未上报为空
    device_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 来源端：desktop / web / mobile，登录时按请求头记录
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 最近登录 IP
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 最近活跃时间，UTC，登录与刷新时更新
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 远程下线时间，UTC，非空表示已移除
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，移除设备时打标记保留记录
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class EnterpriseSettings(Base):
    """企业设置表模型，对应 enterprise_settings 表：单企业一行。

    账号域只读自注册开关，模型设置域读写全部开关与企业名称，
    两域共用本映射不重复建模。company_name 与 allow_personal_model
    为增量 SQL 004 新增列，列序与 004 加列位置一致。
    """

    # 数据库表名
    __tablename__ = "enterprise_settings"

    # 主键，不透明字符串 ID，est_ 加 32 位十六进制，不出现在出参
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 企业名称，展示在登录页与界面标题，未设置为空（004 加列）
    company_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 允许自注册：1 开 0 关，无记录时业务层默认开放
    allow_self_register: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 允许公开分享：1 开 0 关，聊天域使用
    allow_public_share: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 允许个人插件：1 开 0 关，插件域使用
    allow_personal_plugin: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 允许个人模型：1 开 0 关，模型设置域使用；关后不能新增且
    # 已有个人模型停用下发，默认开（004 加列）
    allow_personal_model: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 低分阈值，默认 6 分以下，管理统计域使用
    low_score_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    # 每人定时任务上限，默认 20，管理员可调 1 到 1000，
    # 自动化域新建校验使用（012 加列）
    automation_limit_per_user: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20
    )
    # 其他企业设置 JSON，本期预留，企业名称与开关走专列
    extra: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class FileRecord(Base):
    """文件表模型，对应 files 表：头像等文件统一元数据，内容在文件存储。"""

    # 数据库表名
    __tablename__ = "files"

    # 主键，不透明字符串 ID
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 存储类型：local 本地 / s3 对象存储
    storage_type: Mapped[str] = mapped_column(String(16), nullable=False, default="local")
    # 存储键或相对路径，文件名用编号防冲突
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    # 原始文件名
    original_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 文件 MIME 类型
    mime_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 文件大小，字节
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # 文件内容哈希，去重与完整性校验
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 类别：document 资料 / attachment 附件 / avatar 头像 / export 导出 / element 解析原件
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 上传者用户 ID，关联 users.id
    owner_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 隔离标记：1 可执行等隔离不执行 0 正常
    quarantined: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AuditLog(Base):
    """审计日志表模型，对应 audit_logs 表：敏感操作全记录，含来源端。"""

    # 数据库表名
    __tablename__ = "audit_logs"

    # 主键，不透明字符串 ID
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 操作人 ID，关联 users.id，未登录操作可为空
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 操作类型，如 auth.login、auth.password_change
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    # 目标类型，如 user、device
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 目标 ID
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 来源端：desktop / web / mobile
    platform: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 操作 IP
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 操作详情 JSON，不记密钥明文
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，审计不删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

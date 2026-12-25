"""权限申请审批域数据层（permissions）。

表模型与 docs/sql/001_init.sql 及增量 002_permissions.sql 一一对应：
roles 部门角色、role_members 角色成员、access_requests 权限申请、
access_grants 个人授权，并引用 notifications 通知表（本域写通知记录，
推送与角标归通知域）。User、AuditLog 模型在账号域 models.py 已定义，
本域 import 复用不重复映射。全表逻辑删除（deleted_at 标记）、来源端
标记、时间 UTC 存储（naive datetime，库表 datetime(3)），ID 字符串不透明。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import DateTime, Integer, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class Role(Base):
    """部门角色表模型，对应 roles 表：管理员自建，资料可见范围按它圈人。"""

    # 数据库表名
    __tablename__ = "roles"

    # 主键，不透明字符串 ID，rol_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 角色名称，如销售部、财务部，未删除角色内唯一（业务层校验）
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # 角色说明，可为空
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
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


class RoleMember(Base):
    """角色成员表模型，对应 role_members 表：用户与部门角色多对多。

    唯一键 (role_id, user_id) 不含 deleted_at，移出后加回时复活旧行
    （清 deleted_at），不新插一行撞唯一键。
    """

    # 数据库表名
    __tablename__ = "role_members"

    # 主键，不透明字符串 ID
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 角色 ID，关联 roles.id
    role_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 创建时间，UTC，复活旧行时保留原创建时间
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 在角色内，非空已移出
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AccessRequest(Base):
    """权限申请表模型，对应 access_requests 表：员工申请查看无权对象。

    批准有效天数 grant_days：0 表示长期、7/30/90 表示天数；
    target_name 为提交时对象名称快照，资料改名不影响记录展示。
    """

    # 数据库表名
    __tablename__ = "access_requests"

    # 主键，不透明字符串 ID，req_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 申请人 ID，关联 users.id
    applicant_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 申请对象类型：document 资料 / database 数据库 / other 其他
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 目标 ID，申请资料且已知时关联 documents.id，可为空
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 申请对象名称快照，提交时名称，展示给管理员（增量 002 加列）
    target_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 申请理由，必填供管理员判断
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 审批状态：pending 待审批 / approved 已批准 / rejected 已驳回
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 审批人 ID，关联 users.id，未审批为空
    reviewer_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 审批意见，驳回理由必填存此，申请人可见
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 批准有效天数：0 长期、7/30/90 天数，未批准为 0
    grant_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 审批时间，UTC，未审批为空
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC，提交时间
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile，出参 platform 取此值
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AccessGrant(Base):
    """个人授权表模型，对应 access_grants 表：批准后生效，可撤销到期失效。

    状态不落库按时间算：revoked_at 非空为 revoked，expires_at 已过为
    expired，其余 active；到期不需要定时任务改状态。撤销时同步打
    deleted_at 逻辑删除保留审计，列表仍按状态展示已撤销记录。
    """

    # 数据库表名
    __tablename__ = "access_grants"

    # 主键，不透明字符串 ID，grt_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 被授权用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 授权对象类型：document 资料 / database 数据库 / other 其他
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 目标 ID，对象是资料时关联 documents.id，可为空
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 授权对象名称快照，批准时名称（增量 002 加列）
    target_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 来源申请 ID，关联 access_requests.id
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 到期时间，UTC，NULL 长期有效
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 撤销时间，UTC，非空即已撤销立即失效
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 撤销人 ID，关联 users.id
    revoked_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 创建时间，UTC，授权开始时间
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，撤销时同步打标记保留审计
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(String(16), nullable=False, default="desktop")
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class Notification(Base):
    """通知表模型，对应 notifications 表：本域只写记录，推送角标归通知域。"""

    # 数据库表名
    __tablename__ = "notifications"

    # 主键，不透明字符串 ID
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 接收用户 ID，关联 users.id
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 通知类型：access_request 申请 / access_approved 批准 /
    # access_rejected 驳回 / grant_revoked 授权撤销等，契约枚举见建表注释
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 通知标题
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    # 通知内容，可为空
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 关联对象类型，如 access_request / access_grant，可为空
    related_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 关联对象 ID，可为空
    related_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 已读时间，UTC，NULL 未读
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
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

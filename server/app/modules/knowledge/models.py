"""知识库资料域数据层（knowledge）。

表模型与 docs/sql/001_init.sql 及增量 003_knowledge.sql 一一对应：
document_categories 资料分类、documents 资料主记录、
document_versions 文件版本、document_visibility_roles 可见角色名单、
document_visibility_users 可见人员名单、ingestion_tasks 入库解析任务。
User、FileRecord、AuditLog 模型在账号域 models.py 已定义，本域 import
复用不重复映射；Role、AccessGrant 在权限域，本域经权限域业务层函数
判权不直查。全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC
存储（naive datetime，库表 datetime(3)），ID 字符串不透明。
版本族与生效/废止字段本期只留表不启用，解析切片表后期再建模。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import DateTime, Integer, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class DocumentCategory(Base):
    """资料分类表模型，对应 document_categories 表：自由文本分类，填写即建。"""

    # 数据库表名
    __tablename__ = "document_categories"
    # 主键，不透明字符串 ID，cat_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 分类名，如制度、产品、财务，未删除内按名称复用
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # 排序值，本期不启用恒为 0
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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

class Document(Base):
    """资料表模型，对应 documents 表：知识库文档主记录，MySQL 唯一事实来源。

    契约字段映射：name 对 title、category 经 category_id 查分类名、
    size 与 version 取当前版本文件、failureReason 对 process_error、
    platform 对 created_platform。处理状态 pending_parse 待解析 /
    processing 处理中 / ready 可引用 / failed 失败。"""

    # 数据库表名
    __tablename__ = "documents"
    # 主键，不透明字符串 ID，doc_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料名称，含扩展名，契约 name；更新版本时随新文件名变
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    # 分类 ID，关联 document_categories.id，可为空表示未分类
    category_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 版本族 ID，关联 document_families.id，本期不启用留空
    family_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 版本标识文本，本期不启用留空，版本号取当前版本 version_no
    version_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 生效时间 UTC，本期不启用留空
    effective_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 废止时间 UTC，本期不启用留空
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 是否当前有效版：1 是 0 否，本期不启用恒为 0
    is_current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 可见范围：company 全公司 / roles 指定角色 / users 指定人 / admin_only 仅管理员
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="company")
    # 处理状态：pending_parse 待解析 / processing 处理中 / ready 可引用 / failed 失败
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending_parse")
    # 处理失败原因，契约 failureReason，status 为 failed 时有
    process_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 上传者 ID，关联 users.id，出参 uploadedBy 取此人当前姓名
    uploader_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 当前文件版本 ID，关联 document_versions.id，下载下此版本
    current_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 当前版本内容 sha256 哈希，与 files.sha256 同值
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 文档级摘要，本期不启用留空，解析阶段写
    summary: Mapped[str | None] = mapped_column(String(2000), nullable=True)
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

class DocumentVersion(Base):
    """资料文件版本表模型，对应 document_versions 表：更新版本旧版保留追溯。"""

    # 数据库表名
    __tablename__ = "document_versions"
    # 主键，不透明字符串 ID，ver_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料 ID，关联 documents.id
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 原文件 ID，关联 files.id，每版一个原文件
    file_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 版本号，从 1 起递增，出参 version 取当前版本此值
    version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 本版处理状态：pending_parse / processing / ready / failed，与资料状态同步写
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending_parse")
    # 本版处理失败原因，与 documents.process_error 同步写，资料表为准
    process_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 处理完成时间 UTC，解析阶段写，本期为空
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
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

class DocumentVisibilityRole(Base):
    """资料可见角色表模型，对应 document_visibility_roles 表。

    visibility=roles 时生效，任一角色成员可见。唯一键
    (document_id, role_id) 不含 deleted_at，改范围移出后加回
    复活旧行（清 deleted_at），不新插一行撞唯一键。"""

    # 数据库表名
    __tablename__ = "document_visibility_roles"
    # 主键，不透明字符串 ID，dvr_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料 ID，关联 documents.id
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 角色 ID，关联 roles.id，角色被删后本行保留但不再匹配任何人
    role_id: Mapped[str] = mapped_column(String(36), nullable=False)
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

class DocumentVisibilityUser(Base):
    """资料可见人员表模型，对应 document_visibility_users 表。

    visibility=users 时生效，名单内本人可见。唯一键
    (document_id, user_id) 不含 deleted_at，移出后加回复活旧行。"""

    # 数据库表名
    __tablename__ = "document_visibility_users"
    # 主键，不透明字符串 ID，dvu_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料 ID，关联 documents.id
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 用户 ID，关联 users.id，停用员工在名单内恢复后生效
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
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

class IngestionTask(Base):
    """入库任务表模型，对应 ingestion_tasks 表：解析等异步任务排队记录。

    本期上传与重新处理只写 parse 排队任务（queued），消费端随解析
    流水线后期接入直接消费；隔离文件不排任务。"""

    # 数据库表名
    __tablename__ = "ingestion_tasks"
    # 主键，不透明字符串 ID，ing_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料 ID，关联 documents.id
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 资料版本 ID，关联 document_versions.id，任务针对的版本
    document_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 任务类型：parse 解析 / summarize 摘要 / embed 向量化 / graph 建图 / reprocess 重新处理
    task_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 任务状态：queued 排队 / running 执行 / succeeded 成功 / failed 失败
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    # 重试次数，消费端维护
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 失败原因，消费端写
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 开始执行时间 UTC，消费端写
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 执行完成时间 UTC，消费端写
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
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

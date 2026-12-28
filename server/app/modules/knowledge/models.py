"""知识库资料域数据层（knowledge）。

表模型与 docs/sql/001_init.sql 及增量 003_knowledge.sql、
006_parse.sql 一一对应：
document_categories 资料分类、documents 资料主记录、
document_versions 文件版本、document_visibility_roles 可见角色名单、
document_visibility_users 可见人员名单、ingestion_tasks 入库解析任务。
User、FileRecord、AuditLog 模型在账号域 models.py 已定义，本域 import
复用不重复映射；Role、AccessGrant 在权限域，本域经权限域业务层函数
判权不直查。全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC
存储（naive datetime，库表 datetime(3)），ID 字符串不透明。
版本族与生效/废止字段本期只留表不启用；解析元素表
DocumentElement 本期建模落库，切片表后期再建模。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import JSON, BigInteger, DateTime, Integer, String, Text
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
    # 解析失败代码共十项，契约 failureCode，status 为 failed 时有（006 加列）
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 当前版本实际解析档位 flash/basic/standard，契约 parseTier（006 加列）
    parse_tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 当前版本解析出页数，无分页为 0，未解析完成为空（006 加列）
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 当前版本解析元素总数，未解析完成为空（006 加列）
    element_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 图片表格摘要状态 pending/generating/done/failed，ready 后异步补（006 加列）
    summary_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )
    # 摘要已完成元素数，与总数构成徽标进度（006 加列）
    summary_done_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 需生成摘要元素总数（图片加表格），解析完成后确定（006 加列）
    summary_total_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 索引状态 pending/generating/done/failed（007 加列）
    index_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 索引已完成元素数（007 加列）
    index_done_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 索引元素总数（007 加列）
    index_total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 图谱状态 pending/extracting/done/failed（008 加列）
    graph_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 图谱已完成元素数（008 加列）
    graph_done_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 图谱需抽取元素总数（008 加列）
    graph_total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 当前版本解析完成时间 UTC，契约 parsedAt（006 加列）
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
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
    # 处理完成时间 UTC，解析成功回推时写
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 本版本解析失败代码，口径同 documents.failure_code（006 加列）
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 本版本实际解析档位 flash/basic/standard（006 加列）
    parse_tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 本版本解析出页数（006 加列）
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 本版本解析元素总数（006 加列）
    element_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 本版本图片表格摘要状态 pending/generating/done/failed（006 加列）
    summary_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )
    # 本版本摘要已完成元素数（006 加列）
    summary_done_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 本版本需生成摘要元素总数（006 加列）
    summary_total_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    # 本版本原文件内容哈希 SHA-256，回推核对防串包（006 加列）
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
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
    # 任务状态：queued 排队 / running 执行 / succeeded 成功 / failed 失败 / cancelled 已取消
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    # 自动重试次数，只计自动重试不含首次（006 口径）
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 本任务总尝试次数，含首次与自动重试，报开始时加一（006 加列）
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 任务协议版本，当前为 1（006 加列）
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 实际解析档位 flash/basic/standard，报开始时写（006 加列）
    tier: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 选档或升档原因，记审计（006 加列）
    tier_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # MinerU 本体版本，原生解析为 savawork-text-native（006 加列）
    mineru_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 本次解析出页数，成功回推时写（006 加列）
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 本次解析元素总数，成功回推时写（006 加列）
    element_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 本次解析耗时毫秒，回推时写（006 加列）
    duration_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 失败原因，回推失败或巡检超时时写
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 失败代码十项，决定可重试与否（006 加列）
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 下次自动重试时间 UTC，巡检按此派发（006 加列）
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 结果包清单 JSON（文件名/大小/哈希），下载地址不落库（006 加列）
    result_manifest: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 领任务解析节点标识，多节点排查用（006 加列）
    worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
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


class DocumentElement(Base):
    """解析元素表模型，对应 document_elements 表（001 建表、006 补列）。

    解析结果按 structured_content 拆元素整批换版落库：标题、段落、
    表格、图片、公式、列表，每元素记页码、章节、原文与原件引用。
    图片与表格摘要后台异步补，summary 供检索、原件供引用核对；
    文件更新未改元素按 content_hash 复用旧摘要不重复花模型费用。
    """

    # 数据库表名
    __tablename__ = "document_elements"
    # 主键，不透明字符串 ID，elm_ 加 32 位十六进制
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 资料 ID，关联 documents.id
    document_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 资料版本 ID，关联 document_versions.id，整批换版以版本为界
    document_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 元素类型：heading 标题/text 正文/table 表格/image 图片/formula 公式/list 列表
    element_type: Mapped[str] = mapped_column(String(16), nullable=False)
    # 父元素 ID，保图文对应，本期解析结果无父子时为空
    parent_element_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 页码，从 1 起；无分页格式为 0
    page_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 元素在版本内顺序，从 0 起
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 元素在版本内稳定编号，如 e000123，引用定位用（006 加列）
    element_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # 标题层级，element_type=heading 时有（006 加列）
    heading_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 所属章节路径，如「第一章/安装」，无章节为空
    section_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # 元素原文：正文为文本、表格为 HTML 或 Markdown、图片为图注兜底文本
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 图注或表题原文，空泛图注不单独作检索依据（006 加列）
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 元素摘要，供检索不作回答依据；图片表格由公司指定模型生成
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 摘要状态 pending/generating/done/failed，不需摘要元素直接 done（006 加列）
    summary_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )
    # 生成摘要所用模型标识，公司指定模型（006 加列）
    summary_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 摘要生成失败原因，不存供应商原始响应（006 加列）
    summary_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 摘要生成完成时间 UTC（006 加列）
    summarized_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 原件文件 ID，图片等原件关联 files.id（category=element）
    file_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 结果包内相对路径，如 images/img_001.png（006 加列）
    file_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 表格行数，element_type=table 时有（006 加列）
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 表格列数，element_type=table 时有（006 加列）
    column_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 元素内容哈希 SHA-256，未改元素按此复用旧摘要（006 加列）
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 版面坐标 JSON，如 bbox 四元组
    bbox: Mapped[dict | list | None] = mapped_column(JSON, nullable=True)
    # 索引状态 pending/generating/done/failed（007 加列）
    index_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 向量化所用模型标识（007 加列）
    index_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 向量化失败原因（007 加列）
    index_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 向量化完成时间 UTC（007 加列）
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 图谱抽取状态 pending/extracting/done/failed（008 加列）
    graph_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # 抽取所用公司指定大模型标识（008 加列）
    graph_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # 抽取 Schema 版本，升级按版本重抽（008 加列）
    graph_schema_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 图谱抽取失败原因（008 加列）
    graph_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 图谱抽取完成时间 UTC（008 加列）
    graph_extracted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 本元素抽出实体数（008 加列）
    graph_entity_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 本元素抽出关系数（008 加列）
    graph_relation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 图抽取已尝试次数，达到上限停在 failed 不再重试（014 加列）
    graph_attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 图抽取失败分类代码，如 OUTPUT_PARSE/MODEL_TIMEOUT（014 加列）
    graph_error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 图抽取下次可重试时间 UTC，退避未到 worker 不领取（014 加列）
    graph_next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 所属切片 ID，后续切片阶段写，本期为空
    chunk_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，整批换版时旧批打标记
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端，解析回推无来源端时记 desktop 占位口径
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

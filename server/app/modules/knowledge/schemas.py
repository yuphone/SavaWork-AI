"""知识库资料域出入参模型（knowledge）。

请求与响应结构按契约 docs/api/paths/knowledge.yaml 定义，字段小驼峰、
ID 字符串、时间 ISO 8601 带时区。库表蛇形字段在业务层映射到本模型，
不直接暴露数据库字段名。校验长度与枚举与契约一致。
上传为 multipart：file 文件、visibility JSON 字符串、category 分类，
在接口层接收后交业务层解析校验，故此处只定义 visibility 结构本身。
"""

# typing.Literal：可见范围与处理状态枚举取值约束
from typing import Literal

# pydantic 基础模型、配置与字段定义
from pydantic import BaseModel, ConfigDict, Field


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


class VisibilityScope(_CamelModel):
    """可见范围结构，对应契约 VisibilityScope，上传与修改共用。

    四档互斥：company 全公司、roles 指定部门角色、users 指定人、
    admin_only 仅管理员。roles 时 roleIds 必填非空，users 时
    userIds 必填非空，名单有效性由业务层校验并在 details 指出问题 ID；
    company/admin_only 带名单也忽略并清空旧名单。
    """

    # 范围类型：company / roles / users / admin_only
    type: Literal["company", "roles", "users", "admin_only"]
    # 角色标识列表，type 为 roles 时必填且非空
    roleIds: list[str] | None = None
    # 员工标识列表，type 为 users 时必填且非空
    userIds: list[str] | None = None


class UploadedByOut(_CamelModel):
    """上传人出参，对应契约 Document.uploadedBy。"""

    # 上传人标识
    id: str
    # 上传人当前姓名，改名后展示新名
    name: str


class DocumentOut(_CamelModel):
    """企业资料出参，对应契约 Document。"""

    # 资料唯一标识，回答出处以此定位
    id: str
    # 资料名称，含扩展名
    name: str
    # 当前版本文件大小，字节
    size: int
    # 分类，如制度、产品、财务，未分类省略
    category: str | None = None
    # 处理状态：pending_parse 待解析 / processing 处理中 / ready 可引用 / failed 失败
    status: str
    # 失败原因，status 为 failed 时有
    failureReason: str | None = None
    # 失败代码十项，status 为 failed 时有，前端按代码分支提示
    failureCode: str | None = None
    # 实际解析档位 flash/basic/standard，解析开始后有
    parseTier: str | None = None
    # 解析出页数，解析完成后有
    pageCount: int | None = None
    # 解析元素总数，解析完成后有
    elementCount: int | None = None
    # 图片表格摘要状态 pending/generating/done/failed，ready 后异步补
    summaryStatus: str = "pending"
    # 摘要已完成元素数，徽标 x/y 的 x
    summaryDoneCount: int = 0
    # 需生成摘要元素总数（图片加表格），徽标 x/y 的 y
    summaryTotalCount: int = 0
    # 索引状态 pending/generating/done/failed
    indexStatus: str = "pending"
    # 索引已完成元素数
    indexDoneCount: int = 0
    # 索引元素总数
    indexTotalCount: int = 0
    # 当前版本解析完成时间 ISO 8601，未完成省略
    parsedAt: str | None = None
    # 是否隔离：True 可执行等文件隔离存放，不解析、不进 AI 上下文，
    # 仅管理员可查看详情与下载，重新处理 409；False 正常资料
    quarantined: bool = False
    # 切分片段数，解析阶段统计，本期恒为 0
    chunkCount: int = 0
    # 版本号，从 1 起，每次更新内容加一
    version: int
    # 可见范围，含 roles/users 名单
    visibility: VisibilityScope
    # 上传人
    uploadedBy: UploadedByOut
    # 上传时间，ISO 8601 带时区字符串
    uploadedAt: str
    # 最近更新时间，改信息/更新版本/改范围都刷新
    updatedAt: str
    # 上传来源端：desktop / web / mobile
    platform: str


class CategoryListOut(_CamelModel):
    """资料分类列表出参，对应 GET /documents/categories。"""

    # 已有分类名称列表，去重并按名称排序
    items: list[str]


class UpdateDocumentIn(_CamelModel):
    """修改资料入参，对应 PATCH /documents/{documentId}，未传字段不改。

    category 传空字符串清空、不传不动，业务层以 model_fields_set
    区分传没传；visibility 传了整体替换名单并立即生效。
    """

    # 资料名称，未传不改，传了 1 到 500 字（与库表 title 一致）
    name: str | None = Field(default=None, min_length=1, max_length=500)
    # 分类，未传不动，传空字符串清空，最多 100 字（与库表一致）
    category: str | None = Field(default=None, max_length=100)
    # 可见范围，未传不动，传了整体替换
    visibility: VisibilityScope | None = None


class ReprocessIn(_CamelModel):
    """重新处理入参，对应 POST /documents/{documentId}/reprocess。

    scope 缺省 parse 重新解析；summary 只补图片表格摘要不重解析；
    both 两者都做（先重解析，摘要随解析完成自动补）。
    """

    # 重新处理范围：parse/summary/both，缺省 parse
    scope: Literal["parse", "summary", "both"] = "parse"


class DocumentParseStatusOut(_CamelModel):
    """资料解析与摘要进度出参，对应契约 DocumentParseStatus。"""

    # 资料唯一标识
    documentId: str
    # 当前版本号，从 1 起
    version: int
    # 解析状态 pending_parse/processing/ready/failed
    status: str
    # 实际解析档位，开始解析后有
    parseTier: str | None = None
    # 解析出页数，解析完成后有
    pageCount: int | None = None
    # 解析元素总数，解析完成后有
    elementCount: int | None = None
    # 本版本解析已尝试次数，含自动重试
    attemptCount: int = 0
    # 失败代码，status 为 failed 时有
    failureCode: str | None = None
    # 失败原因，status 为 failed 时有
    failureReason: str | None = None
    # 图片表格摘要状态 pending/generating/done/failed
    summaryStatus: str = "pending"
    # 摘要已完成元素数
    summaryDoneCount: int = 0
    # 需生成摘要元素总数（图片加表格）
    summaryTotalCount: int = 0
    # 本次解析开始时间 ISO 8601，未开始省略
    startedAt: str | None = None
    # 本次解析完成或失败时间 ISO 8601，未结束省略
    finishedAt: str | None = None
    # 最近更新时间 ISO 8601
    updatedAt: str | None = None


class RecycleBinDocumentOut(_CamelModel):
    """回收站资料出参，对应契约 RecycleBinDocument。

    删除进回收站保留 30 天（可配置），期满自动物理删除；
    管理员可恢复或手动立即物理删除。口径见
    docs/serve/recycle-bin-plan.md。
    """

    # 资料唯一标识
    id: str
    # 资料名称，含扩展名
    name: str
    # 当前版本原文件大小，字节
    size: int
    # 全部版本原文件加解析产物文件合计字节，物理删除预计释放空间
    totalSize: int
    # 分类，如制度、产品、财务，未分类省略
    category: str | None = None
    # 删除时的处理状态：pending_parse/processing/ready/failed
    status: str
    # 当前版本号，从 1 起
    version: int
    # 上传人
    uploadedBy: UploadedByOut
    # 删除（进回收站）时间，ISO 8601 带时区字符串
    deletedAt: str
    # 到期自动物理删除时间，删除时间加保留天数
    expiresAt: str
    # 剩余保留天数，向上取整且不小于 0
    remainingDays: int

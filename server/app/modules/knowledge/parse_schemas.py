"""MinerU 解析服务内部接口出入参模型。

结构按 docs/api/internal/parse-service.yaml 定义，协议版本 1：
字段小驼峰、ID 不透明字符串、时间 ISO 8601 带时区。内部接口
只走内网加共享密钥 X-Parse-Service-Key，不带员工令牌。
"""

# typing.Literal：档位与结果状态枚举取值约束
from typing import Literal

# pydantic 基础模型、配置与字段定义
from pydantic import BaseModel, ConfigDict, Field


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


class ParseTaskDetailOut(_CamelModel):
    """解析任务详情出参，对应契约 ParseTaskDetail。"""

    # 任务协议版本，当前为 1
    protocolVersion: int = 1
    # 解析任务标识，与 ingestion_tasks.id 一致
    taskId: str
    # 资料唯一标识，回推逐项核对防串包
    documentId: str
    # 资料版本号，从 1 起
    documentVersion: int
    # 原文件内容哈希 SHA-256，回推核对防串包
    contentHash: str
    # 原文件名含扩展名，预检选档用
    fileName: str
    # 文件类型标识，如 pdf、docx、txt
    fileType: str | None = None
    # 原文件大小，字节
    fileSize: int
    # 管理员全公司最高档位封顶
    tierCeiling: Literal["flash", "basic", "standard"]
    # 原文件短期签名下载地址，默认 30 分钟、支持 Range
    downloadUrl: str
    # 下载地址过期时间 ISO 8601 带时区
    downloadExpiresAt: str
    # 结果回推地址，解析完 POST 到这里
    callbackUrl: str


class ParseTaskStartedIn(_CamelModel):
    """报解析开始入参，对应契约 ParseTaskStarted。"""

    # 任务协议版本，当前为 1
    protocolVersion: int
    # 预检选定的实际档位，不超过封顶
    tier: Literal["flash", "basic", "standard"]
    # 选档或升档原因，记审计
    tierReason: str | None = Field(default=None, max_length=500)
    # MinerU 本体版本，原生解析填 savawork-text-native
    mineruVersion: str | None = Field(default=None, max_length=64)


class ResultManifestItemIn(_CamelModel):
    """结果包清单条目，对应契约 ResultManifestItem。"""

    # 包内相对路径，如 markdown.md、images/img_001.png
    fileName: str = Field(min_length=1, max_length=500)
    # 文件大小，字节
    size: int = Field(ge=0)
    # 文件内容哈希 SHA-256 十六进制
    sha256: str = Field(min_length=64, max_length=64)


class ParseTaskResultIn(_CamelModel):
    """回推解析结果入参，对应契约 ParseTaskResult。"""

    # 任务协议版本，当前为 1
    protocolVersion: int
    # 资料唯一标识，与任务详情核对
    documentId: str
    # 资料版本号，与任务详情核对
    documentVersion: int = Field(ge=1)
    # 原文件内容哈希，与任务详情核对
    contentHash: str
    # 结果状态：succeeded 成功、failed 失败
    status: Literal["succeeded", "failed"]
    # 实际解析档位
    tier: Literal["flash", "basic", "standard"]
    # MinerU 本体版本，原生解析填 savawork-text-native
    mineruVersion: str | None = Field(default=None, max_length=64)
    # 解析出页数，成功时有，无分页为 0
    pageCount: int | None = Field(default=None, ge=0)
    # 解析元素总数，成功时有
    elementCount: int | None = Field(default=None, ge=0)
    # 本次解析耗时，毫秒
    durationMs: int = Field(ge=0)
    # 失败代码十项，failed 时必填
    failureCode: str | None = Field(default=None, max_length=64)
    # 失败原因，failed 时必填，给管理员看
    failureReason: str | None = None
    # 是否可重试，failed 时必填，与失败代码口径一致
    retryable: bool | None = None
    # 结果包短期下载地址，succeeded 时必填
    resultPackageUrl: str | None = None
    # 结果包地址过期时间 ISO 8601
    resultPackageExpiresAt: str | None = None
    # 结果包清单，succeeded 时必填，逐项校验大小与哈希
    resultManifest: list[ResultManifestItemIn] | None = None


class ParseTaskAckOut(_CamelModel):
    """主服务回执出参，对应契约 ParseTaskAck，开始与回推共用。"""

    # 解析任务标识
    taskId: str
    # 是否已接收处理，重复回推也为 True
    accepted: bool = True
    # 是否重复回推：True 表示第一次结果已入库
    alreadyProcessed: bool = False
    # 是否被丢弃：资料已删除或已被新版本替代
    discarded: bool = False
    # 丢弃或重复原因，记审计用
    reason: str | None = None

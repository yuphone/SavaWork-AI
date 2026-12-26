"""MinerU 解析服务内部接口层。

对应内部契约 docs/api/internal/parse-service.yaml 主服务侧三件：
换任务详情、报开始、回推结果，外加签名下载地址指向的原文件
下载（Range 断点续传由 FileResponse 处理）。解析服务侧健康
检查与巡检查询由主服务 parse_service 客户端调用，不在本路由。
内部接口只走内网加共享密钥 X-Parse-Service-Key，不带员工令牌
与 X-Client-Platform，不挂 /api/v1 前缀。
"""

# typing.Annotated：依赖注入标注
from typing import Annotated

# FastAPI 路由、依赖、请求头与查询参数
from fastapi import APIRouter, Depends, Header, Query
# 文件流响应，签名下载原文件用，支持 Range
from fastapi.responses import FileResponse
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话依赖
from app.core.database import get_db_session
# 解析对接业务层
from app.modules.knowledge import parse_service
# 内部接口出入参模型
from app.modules.knowledge.parse_schemas import (
    ParseTaskAckOut,
    ParseTaskDetailOut,
    ParseTaskResultIn,
    ParseTaskStartedIn,
)

# 内部路由器，前缀 /internal 在 main 挂载时指定
router = APIRouter()


def _require_service_key(
    # 请求头 X-Parse-Service-Key，内部共享密钥
    x_parse_service_key: Annotated[
        str | None, Header(alias="X-Parse-Service-Key")
    ] = None,
) -> None:
    """内部接口共享密钥校验依赖。

    入参：x_parse_service_key 请求头密钥。
    出参：无，校验失败业务层抛 401 统一 Error。
    """
    # 交业务层常数时间校验，未配置密钥一律拒绝
    parse_service.verify_service_key(x_parse_service_key)


# 数据库会话依赖别名
DbSession = Annotated[AsyncSession, Depends(get_db_session)]
# 共享密钥校验依赖别名，内部接口共用
ServiceKey = Annotated[None, Depends(_require_service_key)]


@router.get(
    "/parse-tasks/{taskId}", response_model=ParseTaskDetailOut
)
async def get_parse_task_detail(
    # 路径参数：解析任务标识
    taskId: str,
    # 数据库会话
    session: DbSession,
    # 共享密钥校验
    _key: ServiceKey,
) -> ParseTaskDetailOut:
    """换解析任务详情与原文件短期签名下载地址。

    入参：taskId 任务标识、session 会话。
    返回值：ParseTaskDetail，下载地址默认 30 分钟有效；
    任务不存在、已取消或资料已删返回 404。
    """
    # 业务层组装详情
    detail = await parse_service.get_task_detail(session, taskId)
    # 转出参模型
    return ParseTaskDetailOut(**detail)


@router.get("/parse-tasks/{taskId}/download")
async def download_parse_task_file(
    # 路径参数：解析任务标识
    taskId: str,
    # 数据库会话
    session: DbSession,
    # 查询参数：签名过期时间戳
    expires: Annotated[int, Query()],
    # 查询参数：签名令牌
    token: Annotated[str, Query()],
) -> FileResponse:
    """签名下载原文件，支持 Range 断点续传。

    入参：taskId 任务标识、session 会话、expires/token 签名。
    返回值：原文件流；签名不对或过期 401，任务已丢弃 404。
    说明：签名即凭证，不再要求共享密钥头，适配层下载工具
    直接按地址取文件；地址短期有效且绑定任务。
    """
    # 业务层校验签名并取文件目标
    path, filename, media_type = await parse_service.get_download_target(
        session, taskId, expires, token
    )
    # 返回文件流，Starlette 自动处理 Range 请求
    return FileResponse(path, media_type=media_type, filename=filename)


@router.post(
    "/parse-tasks/{taskId}/started", response_model=ParseTaskAckOut
)
async def report_parse_task_started(
    # 路径参数：解析任务标识
    taskId: str,
    # 请求体：协议版本与实际档位
    body: ParseTaskStartedIn,
    # 数据库会话
    session: DbSession,
    # 共享密钥校验
    _key: ServiceKey,
) -> ParseTaskAckOut:
    """报解析开始，状态转 processing 并记实际档位。

    入参：taskId 任务标识、body 报开始入参、session 会话。
    返回值：ParseTaskAck；重复报开始幂等，已结束或被替代 409。
    """
    # 业务层记录开始
    ack = await parse_service.report_started(session, taskId, body)
    # 转出参模型
    return ParseTaskAckOut(**ack)


@router.post(
    "/parse-tasks/{taskId}/result", response_model=ParseTaskAckOut
)
async def report_parse_task_result(
    # 路径参数：解析任务标识
    taskId: str,
    # 请求体：成功带结果包地址清单，失败带失败代码原因
    body: ParseTaskResultIn,
    # 数据库会话
    session: DbSession,
    # 共享密钥校验
    _key: ServiceKey,
) -> ParseTaskAckOut:
    """回推解析结果，成功自取结果包入库、失败按规则重试。

    入参：taskId 任务标识、body 回推入参、session 会话。
    返回值：ParseTaskAck，重复回推与丢弃看标记字段；
    标识版本哈希对不上 409，结果包暂时取不到 503。
    """
    # 业务层处理回推
    ack = await parse_service.report_result(session, taskId, body)
    # 转出参模型
    return ParseTaskAckOut(**ack)

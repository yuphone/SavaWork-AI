"""随应AI SavaWork 服务端应用入口。

职责：创建 FastAPI 应用、挂载九域路由到 /api/v1、
统一 Error 异常处理、来源端中间件、健康检查接口。
启动：uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

# asyncio：解析巡检与摘要后台 worker 任务管理
import asyncio
# contextvars：请求级上下文，存来源端与请求编号，异步安全
import contextvars
# contextlib.asynccontextmanager：应用生命周期管理
from contextlib import asynccontextmanager
# logging：入口日志
import logging
# typing.Any：健康检查响应字典类型
from typing import Any

# FastAPI 应用与请求对象
from fastapi import FastAPI, Request
# 跨域中间件，桌面/网页端跨源请求需要
from fastapi.middleware.cors import CORSMiddleware
# 参数校验异常类型，转统一 Error 的 details
from fastapi.exceptions import RequestValidationError
# JSON 响应构造
from fastapi.responses import JSONResponse
# Starlette HTTP 异常，框架层 404/405 等也转统一 Error
from starlette.exceptions import HTTPException as StarletteHTTPException

# 全局配置
from app.core.config import get_settings
# MySQL 连通性检查与会话工厂（健康检查查 asr 登记用）
from app.core.database import async_session_factory, check_mysql
# 统一错误：业务异常、错误体构造、请求编号生成
from app.core.errors import ApiError, build_error_body, new_request_id
# 日志初始化
from app.core.logging_config import setup_logging
# Redis 连通性检查
from app.core.redis_client import check_redis
# 加密主密钥启动校验：模型 Key 与插件密钥 Fernet 加密的主密钥
from app.core.security import validate_encryption_key

# 九域路由器，逐域导入后统一挂载
from app.modules.admin.router import router as admin_router
from app.modules.auth.router import router as auth_router
from app.modules.automation.router import router as automation_router
# 自动化业务层：定时任务调度巡检后台 worker
from app.modules.automation import service as automation_service
from app.modules.chat.router import router as chat_router
# 聊天域语音健康探活：asr 项状态
from app.modules.chat import voice as chat_voice
from app.modules.knowledge.router import router as knowledge_router
# 知识库业务层：回收站自动清理后台 worker
from app.modules.knowledge import service as knowledge_service
# MinerU 解析内部接口路由与后台 worker
from app.modules.knowledge import parse_service
# 知识库检索：向量化 worker 与 Milvus 健康
from app.modules.knowledge import retrieval
from app.modules.knowledge.parse_router import router as parse_internal_router
from app.modules.models.router import router as models_router
from app.modules.notifications.router import router as notifications_router
# 通知域业务层：授权到期巡检后台 worker，补发 grant_expired 提醒
from app.modules.notifications import service as notifications_service
from app.modules.permissions.router import router as permissions_router
from app.modules.plugins.router import router as plugins_router

# 初始化日志格式
setup_logging()
# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()

# 启动校验加密主密钥：ENCRYPTION_KEY 未配置或格式非法时启动即失败，
# 日志写清缺什么、怎么生成，部署时当场发现；不带病运行、
# 不静默存明文、不生成临时密钥凑合（重启即变，已存 Key 全解不开）
try:
    validate_encryption_key()
except RuntimeError as exc:
    # 错误说明含生成方法与丢失后果，不含任何真实密钥值
    logger.error("服务端启动失败：%s", exc)
    # 重新抛出让进程退出，uvicorn 不会把半成品应用对外提供服务
    raise

# 请求来源端上下文变量：desktop / web / mobile，中间件写入，业务与审计读取
client_platform_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "client_platform", default=""
)
# 请求编号上下文变量：每请求一个，贯穿日志与 Error 响应
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default=""
)

# 允许的来源端取值集合，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}

@asynccontextmanager
async def lifespan(
    # FastAPI 应用实例
    _app: FastAPI,
):
    """应用生命周期：启动后台 worker，关闭时取消。

    入参：_app 应用实例。出参：异步上下文，yield 前启动
    后台任务、yield 后取消。PARSE_WORKER_ENABLED 关闭时
    不启动解析巡检与摘要 worker，DOCUMENT_RECYCLE_WORKER_
    ENABLED 关闭时不启动回收站自动清理（多实例只开一台）；
    授权到期巡检常开，补发到期通知幂等不重发；
    worker 异常不阻断主服务，存量 queued 任务由巡检启动
    恢复派发，到期回收站资料由清理 worker 物理删除。
    """
    # 后台任务列表，关闭时逐个取消
    tasks: list[asyncio.Task] = []
    if settings.parse_worker_enabled:
        # 巡检循环含启动恢复派发存量任务
        tasks.append(asyncio.create_task(parse_service.run_patrol_loop()))
        # 摘要循环后台补图片表格摘要
        tasks.append(asyncio.create_task(parse_service.run_summary_loop()))
        logger.info("解析巡检与摘要 worker 已启动")
        # 向量化 worker：存量 ready 资料自动补索引
        tasks.append(asyncio.create_task(retrieval.run_index_loop()))
        logger.info("向量化索引 worker 已启动")
        # 图抽取 worker：存量全量后台串行抽取
        tasks.append(asyncio.create_task(retrieval.run_graph_loop()))
        logger.info("图谱抽取 worker 已启动")
    if settings.document_recycle_worker_enabled:
        # 回收站清理循环：启动先跑一轮，之后按间隔巡检到期资料
        tasks.append(
            asyncio.create_task(
                knowledge_service.run_recycle_cleanup_loop()
            )
        )
        logger.info("回收站自动清理 worker 已启动")
    # 授权到期巡检：启动先扫一轮补齐停机期间到期授权，之后每小时一轮，
    # 给被授权人补发 grant_expired 通知，幂等不重发；多实例部署时
    # 各实例都会巡检靠已有通知去重，正式多实例应只在一台开启
    tasks.append(
        asyncio.create_task(notifications_service.run_grant_expiry_loop())
    )
    logger.info("授权到期巡检 worker 已启动")
    if settings.automation_worker_enabled:
        # 自动化巡检：启动先恢复存量到期与中断记录，之后按
        # 配置间隔捞到期执行；多实例只开一台，立即运行不受影响
        tasks.append(
            asyncio.create_task(automation_service.run_patrol_loop())
        )
        logger.info(
            "自动化调度巡检 worker 已启动 interval=%ss",
            settings.automation_patrol_interval_seconds,
        )
    else:
        # 开关关闭明示日志，定时任务到期不执行、立即运行可用
        logger.info("自动化调度巡检 worker 未启用（AUTOMATION_WORKER_ENABLED=false）")
    try:
        # 应用运行期间挂起
        yield
    finally:
        # 关闭时取消后台任务并等待收尾
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass


# FastAPI 应用实例，标题与版本供接口文档展示，带生命周期 worker
app = FastAPI(
    title="随应AI SavaWork 服务端", version="0.1.0", lifespan=lifespan
)

# 跨域配置：联调期允许全部来源，正式部署收紧为企业域名
# 允许请求头含 Authorization、Content-Type、X-Client-Platform 来源端标记
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def client_platform_middleware(
    # 当前 HTTP 请求对象
    request: Request,
    # 下一个处理环节的调用函数
    call_next: Any,
) -> Any:
    """来源端与请求编号中间件。

    入参：request 请求对象、call_next 下一环节。
    出参：下游响应，并回写 X-Request-Id 头便于客户端报障对齐。
    规则：读 X-Client-Platform 头，只认 desktop/web/mobile，
    缺失或非法记为空字符串并打日志，不拦截请求（登录等公开接口也要能走）。
    """
    # 读取来源端请求头，统一小写去空格
    platform = request.headers.get("X-Client-Platform", "").strip().lower()
    # 非法来源端清空并记录，后续审计能看出异常客户端
    if platform and platform not in ALLOWED_PLATFORMS:
        logger.warning("非法来源端标记: %s %s", platform, request.url.path)
        platform = ""
    # 生成本请求编号
    request_id = new_request_id()
    # 写入上下文变量，业务层与审计直接读取
    client_platform_var.set(platform)
    request_id_var.set(request_id)
    # 放行到下游接口处理
    response = await call_next(request)
    # 响应回写请求编号
    response.headers["X-Request-Id"] = request_id
    # 返回响应
    return response


@app.exception_handler(ApiError)
async def api_error_handler(
    # 当前请求对象
    request: Request,
    # 业务层抛出的 ApiError 异常
    exc: ApiError,
) -> JSONResponse:
    """业务异常统一处理，转契约 Error 响应。

    入参：request 请求、exc 业务异常。
    返回值：JSONResponse，状态码与错误体来自异常字段。
    """
    # 组装统一错误体，请求编号优先用上下文里的
    body = build_error_body(
        exc.code, exc.message, request_id_var.get() or None, exc.details
    )
    # 按异常状态码返回
    return JSONResponse(status_code=exc.status_code, content=body)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    # 当前请求对象
    request: Request,
    # FastAPI 参数校验异常
    exc: RequestValidationError,
) -> JSONResponse:
    """参数校验异常统一处理，details 逐字段列明。

    入参：request 请求、exc 校验异常。
    返回值：400 状态的统一 Error，details 每项含 field 与 message。
    """
    # 把校验错误逐条转成契约 details 结构
    details = [
        {
            # 字段路径拼成点分字符串，去掉 body/query 前缀段
            "field": ".".join(str(part) for part in error["loc"][1:]),
            # 该字段的校验失败说明
            "message": error["msg"],
        }
        for error in exc.errors()
    ]
    # 组装 400 统一错误体
    body = build_error_body(
        "invalid_argument", "请求参数不正确", request_id_var.get() or None, details
    )
    # 返回 400
    return JSONResponse(status_code=400, content=body)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(
    # 当前请求对象
    request: Request,
    # 框架层 HTTP 异常，如路由不存在 404
    exc: StarletteHTTPException,
) -> JSONResponse:
    """框架 HTTP 异常统一处理，保证所有出错都是契约 Error 结构。

    入参：request 请求、exc HTTP 异常。
    返回值：与异常状态码一致的统一 Error 响应。
    """
    # 状态码到错误码的映射，未列出的用通用码
    code_map = {401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "rate_limited"}
    # 组装统一错误体，说明优先用异常自带文本
    body = build_error_body(
        code_map.get(exc.status_code, "http_error"),
        str(exc.detail) if exc.detail else "请求处理失败",
        request_id_var.get() or None,
    )
    # 按异常状态码返回
    return JSONResponse(status_code=exc.status_code, content=body)


@app.exception_handler(Exception)
async def unhandled_error_handler(
    # 当前请求对象
    request: Request,
    # 未被上面三类捕获的异常
    exc: Exception,
) -> JSONResponse:
    """兜底异常处理，未预料错误转 500 统一 Error 且不泄露内部细节。

    入参：request 请求、exc 未捕获异常。
    返回值：500 统一 Error，内部细节只进日志。
    """
    # 完整异常进日志，带请求编号便于追溯
    logger.exception("未处理异常 requestId=%s path=%s", request_id_var.get(), request.url.path)
    # 对外只给通用说明
    body = build_error_body(
        "internal_error", "服务内部错误，请稍后重试", request_id_var.get() or None
    )
    # 返回 500
    return JSONResponse(status_code=500, content=body)


@app.get("/health")
async def health_check() -> dict[str, Any]:
    """健康检查接口，查 MySQL 与 Redis 连通性。

    入参：无。
    返回值：status 总状态（ok/degraded）及 mysql、redis、
    parseService、milvus、neo4j、asr 各自状态字符串；
    asr 未登记公司指定语音模型时为 not_configured。
    依赖连不上时返回 degraded 并如实标注，不抛错不崩进程。
    """
    # 分别探活两个基础依赖
    mysql_ok = await check_mysql()
    redis_ok = await check_redis()
    # 解析服务健康：连不上只标注不拖垮主服务健康口径
    parse_health = await parse_service.fetch_parse_service_health()
    # Milvus 健康，检索不可用时明示不拖垮主服务
    milvus_ok = await retrieval.milvus_health()
    # Neo4j 健康，图路降级明示不拖垮主服务
    neo4j_ok = await retrieval.neo4j_health()
    # 语音 asr 健康：未登记 not_configured、不可达 unavailable，
    # 不拖垮主服务健康口径；探活内部已兜底不抛错
    async with async_session_factory() as session:
        asr_status = await chat_voice.asr_health(session)
    # 两者都通才算 ok，否则 degraded
    overall = "ok" if (mysql_ok and redis_ok) else "degraded"
    # 组装健康状态响应，字段小驼峰与契约风格一致
    return {
        "status": overall,
        "mysql": "ok" if mysql_ok else "unavailable",
        "redis": "ok" if redis_ok else "unavailable",
        "parseService": "ok" if parse_health.get("ok") else "unavailable",
        "milvus": "ok" if milvus_ok else "unavailable",
        "neo4j": "ok" if neo4j_ok else "unavailable",
        "asr": asr_status,
        "appName": settings.app_name,
        "env": settings.app_env,
    }


# 九域路由统一挂载到 /api/v1 前缀，标签与契约九域对应
app.include_router(auth_router, prefix="/api/v1", tags=["账号"])
app.include_router(chat_router, prefix="/api/v1", tags=["聊天任务"])
app.include_router(knowledge_router, prefix="/api/v1", tags=["知识库资料"])
app.include_router(permissions_router, prefix="/api/v1", tags=["权限申请审批"])
app.include_router(admin_router, prefix="/api/v1", tags=["管理统计"])
app.include_router(plugins_router, prefix="/api/v1", tags=["插件"])
app.include_router(automation_router, prefix="/api/v1", tags=["自动化"])
app.include_router(models_router, prefix="/api/v1", tags=["模型设置"])
app.include_router(notifications_router, prefix="/api/v1", tags=["通知流式"])
# 解析内部接口挂 /internal，不进对外契约，只走内网加共享密钥
app.include_router(parse_internal_router, prefix="/internal", tags=["解析内部接口"])

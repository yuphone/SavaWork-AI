# 适配层入口：FastAPI 应用
# 正式对接接口（内部契约 docs/api/internal/parse-service.yaml）：
#   GET /health 健康检查、POST /attachments/parse 聊天附件同步解析、
#   GET /tasks/{taskId} 巡检查询、
#   GET /tasks/{taskId}/result-package 结果包短期地址下载（Range 断点续传）
# 队列消费：启动时按配置拉起 Redis 队列消费线程（密钥未配置时跳过并记日志）
# demo 接口保留：页面、/api/health、/api/parse、/api/jobs、/api/results，
# 正式环境经 SAVA_MINERU_DEMO_ENABLED=0 关闭
import logging
import secrets
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.config import Settings, load_settings
from app.demo_page import DEMO_HTML
from app.main_client import PARSE_SERVICE_KEY_HEADER, MainServiceClient
from app.mineru_client import MineruClient, MineruError
from app.pipeline import ParsePipeline
from app.preflight import PreflightResult, TIER_ORDER, cap_tier, preflight
from app.runtime_mode import detect_runtime_mode
from app.task_store import TaskStore, result_package_url, verify_result_package_token
from app.text_native import parse_plain_text
from app.worker import QueueWorker, create_redis_client

# 模块日志
logger = logging.getLogger(__name__)

# 纯文本扩展名：MinerU 不支持 txt，适配层原生转 Markdown，不进 MinerU
PLAIN_TEXT_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".markdown"})

# 全局配置：进程启动时加载一次
SETTINGS: Settings = load_settings()

# 阶段到进度百分比与中文说明：MinerU 单文件不报百分比，按阶段给诚实进度，不编造精确值
STAGE_PROGRESS: dict[str, tuple[int, str]] = {
    "preflight": (5, "预检选档"),
    "created": (15, "已提交 MinerU"),
    "uploaded": (25, "文件已送达 MinerU"),
    "waiting-file": (30, "MinerU 接收文件"),
    "pending": (40, "排队等待解析"),
    "running": (65, "MinerU 正在解析"),
    "downloading": (90, "下载解析结果"),
    "completed": (100, "解析完成"),
    "failed": (100, "解析失败"),
}


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    """组契约统一 Error 结构响应。

    入参 status_code: HTTP 状态码；code: 机器可读错误码；message: 提示文案。
    出参: JSONResponse，含 code、message、requestId。
    """
    return JSONResponse(
        {"code": code, "message": message, "requestId": f"req_{secrets.token_hex(8)}"},
        status_code=status_code,
    )


def create_app(
    settings: Settings,
    store: TaskStore | None = None,
    worker: QueueWorker | None = None,
    start_worker: bool = True,
) -> FastAPI:
    """创建适配层应用，依赖可注入便于测试。

    入参 settings: 配置；store: 任务记录存储，缺省按配置 work_dir 创建；
    worker: 队列消费器，缺省在启动时按配置创建（密钥未配置或关闭时不启动）；
    start_worker: 是否在应用启动时拉起队列消费，测试传 False。
    出参: FastAPI 应用。
    """
    # 任务记录存储：巡检应答与结果包落盘
    task_store = store if store is not None else TaskStore(settings.work_dir)
    # 队列消费器引用，启动时赋值、健康检查读积压
    worker_holder: dict[str, QueueWorker | None] = {"worker": worker}
    # demo 解析任务表：job_id 到任务状态，demo 阶段放内存，进程重启即清
    jobs: dict[str, dict[str, object]] = {}
    # 任务表锁：后台线程写、查询接口读，防并发读写冲突
    jobs_lock = threading.Lock()

    def mineru_client(timeout_seconds: int | None = None) -> MineruClient:
        """按当前配置创建 MinerU 客户端。

        入参 timeout_seconds: 等待上限秒数，缺省用配置下限。
        出参: MineruClient 实例。
        """
        return MineruClient(
            api_url=settings.mineru_api_url,
            api_key=settings.mineru_api_key,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else settings.parse_timeout_seconds,
            poll_interval_seconds=settings.poll_interval_seconds,
        )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """应用生命周期：启动拉起队列消费，退出时停消费等任务收尾。

        入参 _app: FastAPI 应用。
        出参: 异步上下文，yield 前启动、yield 后清理。
        """
        if start_worker and worker_holder["worker"] is None and settings.worker_enabled:
            if not settings.parse_service_key:
                # 密钥未配置 fail-closed：不领任务，避免领了也换不到详情把任务耗掉
                logger.warning("未配置 SAVA_MINERU_PARSE_SERVICE_KEY，队列消费不启动（demo 接口可用）")
            else:
                pipeline = ParsePipeline(
                    settings=settings,
                    store=task_store,
                    main_client=MainServiceClient(settings.main_service_url, settings.parse_service_key),
                    mineru_client_factory=lambda timeout: mineru_client(timeout),
                )
                queue_worker = QueueWorker(
                    settings=settings,
                    pipeline=pipeline,
                    store=task_store,
                    redis_client=create_redis_client(settings.redis_url),
                )
                worker_holder["worker"] = queue_worker
                queue_worker.start()
        elif start_worker and worker_holder["worker"] is not None:
            worker_holder["worker"].start()  # type: ignore[union-attr]
        yield
        if worker_holder["worker"] is not None:
            worker_holder["worker"].stop()  # type: ignore[union-attr]

    app = FastAPI(title="随应AI MinerU 独立解析服务", lifespan=lifespan)
    # 挂到 app.state 供测试与排查取用
    app.state.settings = settings
    app.state.store = task_store
    app.state.worker_holder = worker_holder

    def check_parse_service_key(request: Request) -> JSONResponse | None:
        """校验内部共享密钥请求头。

        入参 request: HTTP 请求。
        出参: 校验通过返回 None；失败返回 401 Error 响应。
        说明：密钥未配置时 fail-closed 一律拒绝，正式接口不裸奔。
        """
        provided = request.headers.get(PARSE_SERVICE_KEY_HEADER, "")
        if not settings.parse_service_key or not secrets.compare_digest(
            provided, settings.parse_service_key
        ):
            return _error_response(401, "UNAUTHORIZED", "内部共享密钥缺失或错误")
        return None

    def demo_disabled() -> JSONResponse | None:
        """demo 关闭时拦截 demo 接口。

        入参：无。
        出参: demo 开启返回 None；关闭返回 404。
        """
        if settings.demo_enabled:
            return None
        return _error_response(404, "NOT_FOUND", "demo 接口未开启")

    # ---------- 正式对接接口（内部契约） ----------

    @app.get("/health")
    def contract_health(request: Request) -> JSONResponse:
        """解析服务健康检查，契约 ParseServiceHealth。

        入参 request: HTTP 请求，须带 X-Parse-Service-Key。
        出参: JSON 含 ok、adapterVersion、mineruVersion、mineruOk、mineruMode
        （gpu 用 GPU、cpu 降级 CPU、unknown 未知）、tierCeiling、
        queueDepth、runningCount，异常时带 reason 与 lastFailureReason。
        """
        denied = check_parse_service_key(request)
        if denied is not None:
            return denied
        # MinerU 本体健康：短超时探活，本体挂了健康检查要快速报错不拖住主服务
        mineru_ok = True
        mineru_version = settings.mineru_version
        reasons: list[str] = []
        try:
            payload = mineru_client().health(timeout_seconds=5)
            reported = payload.get("version") or payload.get("mineru_version")
            if reported:
                mineru_version = str(reported)
        except MineruError as exc:
            mineru_ok = False
            reasons.append(f"MinerU 本体不可用：{exc.message}")
        # 队列积压：消费器在跑才查 Redis，没启动按 0 并在 reason 说明
        queue_depth = 0
        active_worker = worker_holder["worker"]
        if active_worker is not None:
            try:
                queue_depth = active_worker.queue_depth()
            except Exception as exc:
                reasons.append(f"Redis 队列不可用：{exc}")
        elif settings.worker_enabled:
            reasons.append("队列消费未启动（共享密钥未配置或启动失败）")
        payload_out: dict[str, object] = {
            "ok": mineru_ok and not reasons,
            "adapterVersion": settings.adapter_version,
            "mineruVersion": mineru_version,
            "mineruOk": mineru_ok,
            # 本体运行模式透出：有 GPU 用 GPU、无 GPU 降级 CPU，排障不用翻本体日志
            "mineruMode": detect_runtime_mode(),
            "tierCeiling": settings.tier_ceiling,
            "queueDepth": queue_depth,
            "runningCount": task_store.running_count(),
        }
        if task_store.last_failure_reason:
            payload_out["lastFailureReason"] = task_store.last_failure_reason
        if reasons:
            payload_out["reason"] = "；".join(reasons)
        return JSONResponse(payload_out)

    @app.post("/attachments/parse")
    def parse_attachment(request: Request, file: UploadFile = File(...)) -> JSONResponse:
        """聊天附件同步解析：Office/PDF 经 MinerU 转 Markdown。

        入参 request: HTTP 请求，须带共享密钥；file: 上传文件。
        出参: JSON 含 markdown、tier、durationMs、parserVersion；
        密钥错 401、文件过大 413、类型不支持 400、解析失败 422。
        说明：同步等待解析完成，结果只返回主服务供本会话分析，
        不落任务表、不入库、不建索引；预检选档与档位封顶、
        页数护栏与 demo/正式任务同一口径。
        """
        denied = check_parse_service_key(request)
        if denied is not None:
            return denied
        # 读入文件字节，聊天附件上限内整文件进内存
        data = file.file.read()
        if len(data) > settings.max_upload_bytes:
            return _error_response(
                413, "FILE_TOO_LARGE",
                f"文件超过解析上限 {settings.max_upload_bytes} 字节",
            )
        # 原始文件名，缺失时给占位名
        file_name = file.filename or "unnamed"
        try:
            # 预检定性与建议档位
            pre = preflight(file_name, data)
        except ValueError as exc:
            return _error_response(400, "FORMAT_UNSUPPORTED", str(exc))
        # 档位封顶与页数护栏，防小内存机器被大文件拖死
        requested_tier = cap_tier(pre.suggested_tier, settings.tier_ceiling)
        page_count = pre.signals.get("page_count", 0)
        if requested_tier != "flash" and page_count > settings.max_model_pages:
            return _error_response(
                422, "PAGE_LIMIT_EXCEEDED",
                f"这份文件 {page_count} 页，超过本机模型档上限 "
                f"{settings.max_model_pages} 页，请拆分后重新上传。",
            )
        try:
            # 同步调用 MinerU 本体解析，等待至完成或超时
            outcome = mineru_client().parse_file(file_name, data, requested_tier)
        except MineruError as exc:
            return _error_response(422, exc.code, exc.message)
        # 解析未完成按失败返回，不给空 Markdown 冒充
        if outcome.status != "completed":
            return _error_response(
                422, outcome.error_code or "PARSE_FAILED",
                outcome.error_message or "附件解析失败",
            )
        return JSONResponse({
            "markdown": outcome.markdown,
            "tier": outcome.actual_tier,
            "durationMs": outcome.duration_ms,
            "parserVersion": outcome.parser_version,
        })

    @app.get("/tasks/{task_id}")
    def patrol_task(task_id: str, request: Request) -> JSONResponse:
        """巡检查询任务状态与结果，契约 ParseServiceTask。

        入参 task_id: 任务标识；request: HTTP 请求，须带共享密钥。
        出参: 任务状态；succeeded 时带新签发的结果包短期下载地址与清单
        （地址过期经本接口换新，每次查询都发新地址）；无此任务 404。
        """
        denied = check_parse_service_key(request)
        if denied is not None:
            return denied
        record = task_store.get(task_id)
        if record is None:
            return _error_response(404, "TASK_NOT_FOUND", "解析服务无此任务（未领到或已清理）")
        payload: dict[str, object] = {"taskId": record.task_id, "status": record.status}
        if record.tier:
            payload["tier"] = record.tier
        if record.status in {"succeeded", "failed"}:
            payload["durationMs"] = record.duration_ms
        if record.status == "failed":
            payload["failureCode"] = record.failure_code
            payload["failureReason"] = record.failure_reason
        if record.status == "succeeded":
            # 结果包还在才发新地址，包已被清理则按无此任务处理、主服务重新排队
            if not record.result_package_path or not Path(record.result_package_path).is_file():
                return _error_response(404, "TASK_NOT_FOUND", "解析结果包已清理，请重新排队")
            url, expires_at = result_package_url(
                settings.public_base_url,
                settings.parse_service_key,
                task_id,
                settings.result_package_ttl_seconds,
            )
            payload["resultPackageUrl"] = url
            payload["resultPackageExpiresAt"] = expires_at
            payload["resultManifest"] = record.result_manifest
        return JSONResponse(payload)

    @app.get("/tasks/{task_id}/result-package", response_model=None)
    def download_result_package(
        task_id: str, request: Request, expires: int = 0, token: str = ""
    ) -> FileResponse | JSONResponse:
        """结果包短期地址下载，支持 Range 断点续传（FileResponse 原生支持）。

        入参 task_id: 任务标识；request: HTTP 请求；expires: 地址过期时间戳；
        token: 地址签名。带正确 X-Parse-Service-Key 也可下载（巡检后直取）。
        出参: 结果包 ZIP；签名过期或错误 401，任务或包不存在 404。
        """
        record = task_store.get(task_id)
        if record is None or record.status != "succeeded" or not record.result_package_path:
            return _error_response(404, "TASK_NOT_FOUND", "解析结果包不存在")
        # 鉴权二选一：短期签名地址，或内部共享密钥头
        key_ok = check_parse_service_key(request) is None
        token_ok = verify_result_package_token(settings.parse_service_key, task_id, expires, token)
        if not key_ok and not token_ok:
            return _error_response(401, "UNAUTHORIZED", "结果包下载地址已过期或签名错误，请经巡检换新地址")
        package_path = Path(record.result_package_path)
        if not package_path.is_file():
            return _error_response(404, "TASK_NOT_FOUND", "解析结果包已清理，请重新排队")
        return FileResponse(package_path, media_type="application/zip", filename=f"{task_id}-result.zip")

    # ---------- demo 接口（保留，正式环境可关） ----------

    @app.get("/", response_class=HTMLResponse, response_model=None)
    def demo_page() -> str | JSONResponse:
        """返回 demo 页面。

        入参：无。
        出参: demo 页面 HTML 全文；demo 关闭时 404。
        """
        disabled = demo_disabled()
        if disabled is not None:
            return disabled
        return DEMO_HTML

    @app.get("/api/health")
    def health() -> JSONResponse:
        """demo 健康检查：适配层自身状态加 MinerU 本体状态（demo 页面用，免密钥）。

        入参：无。
        出参: JSON，含适配层档位封顶与 MinerU 本体健康原文；本体连不上时 ok 为 false。
        """
        disabled = demo_disabled()
        if disabled is not None:
            return disabled
        payload: dict[str, object] = {
            "adapter": "ok",
            "tierCeiling": settings.tier_ceiling,
            "mineruApiUrl": settings.mineru_api_url,
        }
        try:
            payload["mineru"] = mineru_client().health(timeout_seconds=5)
            payload["ok"] = True
        except MineruError as exc:
            payload["ok"] = False
            payload["errorCode"] = exc.code
            payload["message"] = exc.message
        return JSONResponse(payload)

    def set_stage(job_id: str, stage: str) -> None:
        """更新 demo 任务阶段与进度。

        入参 job_id: 任务号；stage: 阶段名，见 STAGE_PROGRESS。
        出参：无。
        """
        percent, label = STAGE_PROGRESS.get(stage, (65, "MinerU 正在解析"))
        with jobs_lock:
            job = jobs.get(job_id)
            if job is not None:
                job["stage"] = stage
                job["percent"] = percent
                job["stageLabel"] = label

    def finish_job(
        job_id: str, result: dict[str, object] | None, error: dict[str, object] | None
    ) -> None:
        """把 demo 任务置为终态。

        入参 job_id: 任务号；result: 成功结果字典；error: 失败字典，二选一。
        出参：无。
        """
        with jobs_lock:
            job = jobs.get(job_id)
            if job is None:
                return
            job["done"] = True
            job["result"] = result
            job["error"] = error
            job["percent"] = 100
            job["stageLabel"] = "解析完成" if result else "解析失败"

    def run_job(
        job_id: str, file_name: str, data: bytes, pre: PreflightResult, requested_tier: str
    ) -> None:
        """后台线程执行 demo 解析，阶段变化实时写任务表供页面轮询。

        入参 job_id: 任务号；file_name: 文件名；data: 文件字节；pre: 预检结果；
        requested_tier: 请求档位。
        出参：无，结果或错误写进任务表。
        """
        try:
            # 纯文本走适配层原生解析，MinerU 不支持 txt
            if pre.extension in PLAIN_TEXT_EXTENSIONS:
                set_stage(job_id, "running")
                text_outcome = parse_plain_text(file_name, data)
                settings.result_dir.mkdir(parents=True, exist_ok=True)
                result_name = f"{secrets.token_hex(16)}.zip"
                (settings.result_dir / result_name).write_bytes(text_outcome.result_zip)
                finish_job(job_id, {
                    "fileName": file_name,
                    "preflight": {"documentKind": pre.document_kind, "suggestedTier": pre.suggested_tier,
                                  "signals": pre.signals,
                                  "reasons": pre.reasons + [f"纯文本由适配层原生解析，编码 {text_outcome.encoding}，不进 MinerU"]},
                    "requestedTier": requested_tier, "actualTier": "flash", "status": "completed",
                    "durationMs": 0, "parserVersion": "savawork-text-native",
                    "markdown": text_outcome.markdown, "zipEntries": text_outcome.zip_entries,
                    "resultZipUrl": f"/api/results/{result_name}",
                }, None)
                return
            # 调用 MinerU 本体解析，阶段回调写进度
            outcome = mineru_client().parse_file(
                file_name, data, requested_tier, on_stage=lambda stage: set_stage(job_id, stage)
            )
            if outcome.status != "completed":
                finish_job(job_id, None, {"code": outcome.error_code or "parse_failed",
                                          "message": outcome.error_message})
                return
            # 结果 ZIP 落临时目录供下载核对
            settings.result_dir.mkdir(parents=True, exist_ok=True)
            result_name = f"{secrets.token_hex(16)}.zip"
            result_path: Path = settings.result_dir / result_name
            result_path.write_bytes(outcome.result_zip)
            finish_job(job_id, {
                "fileName": file_name,
                "preflight": {"documentKind": pre.document_kind, "suggestedTier": pre.suggested_tier,
                              "signals": pre.signals, "reasons": pre.reasons},
                "requestedTier": requested_tier, "actualTier": outcome.actual_tier,
                "status": outcome.status, "durationMs": outcome.duration_ms,
                "parserVersion": outcome.parser_version, "markdown": outcome.markdown,
                "zipEntries": outcome.zip_entries, "resultZipUrl": f"/api/results/{result_name}",
            }, None)
        except MineruError as exc:
            finish_job(job_id, None, {"code": exc.code, "message": exc.message})
        except Exception as exc:  # 后台线程兜底，错误写回页面不静默丢失
            finish_job(job_id, None, {"code": "adapter_error", "message": f"适配层内部错误：{exc}"})

    @app.post("/api/parse")
    def parse(file: UploadFile = File(...), tier: str = Form("auto")) -> JSONResponse:
        """提交 demo 单文件解析任务，立即返回任务号，页面轮询进度。

        入参 file: 上传文件；tier: auto 或 flash/basic/standard/advanced。
        出参: JSON 含 jobId；文件过大、类型不支持、档位非法分别返回 413、400、400。
        """
        disabled = demo_disabled()
        if disabled is not None:
            return disabled
        # 读入文件字节，demo 阶段整文件进内存，大小由上限控制
        data = file.file.read()
        if len(data) > settings.max_upload_bytes:
            return JSONResponse(
                {"code": "file_too_large", "message": f"文件超过 demo 上限 {settings.max_upload_bytes} 字节"},
                status_code=413,
            )
        # 原始文件名，缺失时给占位名
        file_name = file.filename or "unnamed"
        try:
            # 预检：定性、信号与建议档位
            pre = preflight(file_name, data)
        except ValueError as exc:
            return JSONResponse({"code": "unsupported_file_type", "message": str(exc)}, status_code=400)
        # 定请求档位：auto 用预检建议，指定档位校验合法性，最后统一封顶
        if tier == "auto":
            requested_tier = cap_tier(pre.suggested_tier, settings.tier_ceiling)
        elif tier in TIER_ORDER:
            requested_tier = cap_tier(tier, settings.tier_ceiling)
        else:
            return JSONResponse({"code": "invalid_tier", "message": f"未知档位：{tier}"}, status_code=400)
        # 大文件模型档护栏：页数超限直接拒绝，防开发机内存耗尽把 MinerU 进程拖死
        page_count = pre.signals.get("page_count", 0)
        if requested_tier != "flash" and page_count > settings.max_model_pages:
            return JSONResponse(
                {"code": "too_many_pages_for_tier",
                 "message": f"这份文件 {page_count} 页，{requested_tier} 档在本机上限 {settings.max_model_pages} 页。"
                            "文字版 PDF 请选 flash 档；扫描件请拆分文件，或等更高规格机器再跑模型档。"},
                status_code=400,
            )
        # 建任务记录并起后台线程，页面靠 jobId 轮询进度条
        job_id = secrets.token_hex(16)
        with jobs_lock:
            jobs[job_id] = {"done": False, "stage": "preflight", "percent": 5,
                            "stageLabel": "预检选档", "startedAt": time.time(),
                            "result": None, "error": None}
        threading.Thread(target=run_job, args=(job_id, file_name, data, pre, requested_tier),
                         daemon=True).start()
        return JSONResponse({"jobId": job_id})

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: str) -> JSONResponse:
        """查 demo 解析任务进度。

        入参 job_id: 提交时返回的任务号。
        出参: JSON 含 done、percent、stageLabel、elapsedSeconds，终态带 result 或 error。
        """
        disabled = demo_disabled()
        if disabled is not None:
            return disabled
        with jobs_lock:
            job = jobs.get(job_id)
            snapshot = dict(job) if job is not None else None
        if snapshot is None:
            return JSONResponse({"code": "not_found", "message": "任务不存在"}, status_code=404)
        # 已等待秒数，页面计时显示
        snapshot["elapsedSeconds"] = round(time.time() - float(snapshot.pop("startedAt")), 1)  # type: ignore[arg-type]
        return JSONResponse(snapshot)

    @app.get("/api/results/{result_name}", response_model=None)
    def download_demo_result(result_name: str) -> FileResponse | JSONResponse:
        """下载 demo 解析结果 ZIP。

        入参 result_name: 结果文件名，只允许随机串加 .zip。
        出参: ZIP 文件响应；名称非法或文件不存在返回 404。
        """
        disabled = demo_disabled()
        if disabled is not None:
            return disabled
        # 名称白名单校验，防路径穿越
        if not result_name.endswith(".zip") or "/" in result_name or "\\" in result_name or ".." in result_name:
            return JSONResponse({"code": "not_found", "message": "结果不存在"}, status_code=404)
        result_path = settings.result_dir / result_name
        if not result_path.is_file():
            return JSONResponse({"code": "not_found", "message": "结果不存在"}, status_code=404)
        return FileResponse(result_path, media_type="application/zip", filename=result_name)

    return app


# 进程级应用：uvicorn app.main:app 直接可用
app = create_app(SETTINGS)

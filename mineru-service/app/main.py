# 适配层入口：FastAPI 应用，提供 demo 页面、健康检查、单文件解析与结果下载
# demo 阶段只测解析功能本身，不接主服务队列与权限；对接阶段再加任务契约接口
import secrets
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.config import Settings, load_settings
from app.demo_page import DEMO_HTML
from app.mineru_client import MineruClient, MineruError
from app.preflight import PreflightResult, TIER_ORDER, cap_tier, preflight
from app.text_native import parse_plain_text

# 纯文本扩展名：MinerU 不支持 txt，适配层原生转 Markdown，不进 MinerU
PLAIN_TEXT_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".markdown"})

# 全局配置：进程启动时加载一次
SETTINGS: Settings = load_settings()

# FastAPI 应用：标题写明独立解析服务 demo
app = FastAPI(title="随应AI MinerU 独立解析服务 demo")

# 解析任务表：job_id 到任务状态，demo 阶段放内存，进程重启即清
JOBS: dict[str, dict[str, object]] = {}
# 任务表锁：后台线程写、查询接口读，防并发读写冲突
JOBS_LOCK = threading.Lock()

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


def _client() -> MineruClient:
    """按当前配置创建 MinerU 客户端。

    入参：无。
    出参: MineruClient 实例。
    """
    return MineruClient(
        api_url=SETTINGS.mineru_api_url,
        api_key=SETTINGS.mineru_api_key,
        timeout_seconds=SETTINGS.parse_timeout_seconds,
        poll_interval_seconds=SETTINGS.poll_interval_seconds,
    )


@app.get("/", response_class=HTMLResponse)
def demo_page() -> str:
    """返回 demo 页面。

    入参：无。
    出参: demo 页面 HTML 全文。
    """
    return DEMO_HTML


@app.get("/api/health")
def health() -> JSONResponse:
    """健康检查：适配层自身状态加 MinerU 本体状态。

    入参：无。
    出参: JSON，含适配层档位封顶与 MinerU 本体健康原文；本体连不上时 ok 为 false。
    """
    # 先组适配层自身信息
    payload: dict[str, object] = {
        "adapter": "ok",
        "tierCeiling": SETTINGS.tier_ceiling,
        "mineruApiUrl": SETTINGS.mineru_api_url,
    }
    try:
        # 再查 MinerU 本体
        payload["mineru"] = _client().health()
        payload["ok"] = True
    except MineruError as exc:
        payload["ok"] = False
        payload["errorCode"] = exc.code
        payload["message"] = exc.message
    return JSONResponse(payload)


def _set_stage(job_id: str, stage: str) -> None:
    """更新任务阶段与进度。

    入参 job_id: 任务号；stage: 阶段名，见 STAGE_PROGRESS。
    出参：无。
    """
    # 阶段对应百分比与中文说明，未知阶段按解析中处理
    percent, label = STAGE_PROGRESS.get(stage, (65, "MinerU 正在解析"))
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is not None:
            job["stage"] = stage
            job["percent"] = percent
            job["stageLabel"] = label


def _finish_job(job_id: str, result: dict[str, object] | None, error: dict[str, object] | None) -> None:
    """把任务置为终态。

    入参 job_id: 任务号；result: 成功结果字典；error: 失败字典，二选一。
    出参：无。
    """
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return
        job["done"] = True
        job["result"] = result
        job["error"] = error
        job["percent"] = 100
        job["stageLabel"] = "解析完成" if result else "解析失败"


def _run_job(job_id: str, file_name: str, data: bytes, pre: PreflightResult, requested_tier: str) -> None:
    """后台线程执行解析，阶段变化实时写任务表供页面轮询。

    入参 job_id: 任务号；file_name: 文件名；data: 文件字节；pre: 预检结果；requested_tier: 请求档位。
    出参：无，结果或错误写进任务表。
    """
    try:
        # 纯文本走适配层原生解析，MinerU 不支持 txt
        if pre.extension in PLAIN_TEXT_EXTENSIONS:
            _set_stage(job_id, "running")
            text_outcome = parse_plain_text(file_name, data)
            SETTINGS.result_dir.mkdir(parents=True, exist_ok=True)
            result_name = f"{secrets.token_hex(16)}.zip"
            (SETTINGS.result_dir / result_name).write_bytes(text_outcome.result_zip)
            _finish_job(job_id, {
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
        outcome = _client().parse_file(file_name, data, requested_tier,
                                       on_stage=lambda stage: _set_stage(job_id, stage))
        if outcome.status != "completed":
            _finish_job(job_id, None, {"code": outcome.error_code or "parse_failed",
                                       "message": outcome.error_message})
            return
        # 结果 ZIP 落临时目录供下载核对
        SETTINGS.result_dir.mkdir(parents=True, exist_ok=True)
        result_name = f"{secrets.token_hex(16)}.zip"
        result_path: Path = SETTINGS.result_dir / result_name
        result_path.write_bytes(outcome.result_zip)
        _finish_job(job_id, {
            "fileName": file_name,
            "preflight": {"documentKind": pre.document_kind, "suggestedTier": pre.suggested_tier,
                          "signals": pre.signals, "reasons": pre.reasons},
            "requestedTier": requested_tier, "actualTier": outcome.actual_tier,
            "status": outcome.status, "durationMs": outcome.duration_ms,
            "parserVersion": outcome.parser_version, "markdown": outcome.markdown,
            "zipEntries": outcome.zip_entries, "resultZipUrl": f"/api/results/{result_name}",
        }, None)
    except MineruError as exc:
        _finish_job(job_id, None, {"code": exc.code, "message": exc.message})
    except Exception as exc:  # 后台线程兜底，错误写回页面不静默丢失
        _finish_job(job_id, None, {"code": "adapter_error", "message": f"适配层内部错误：{exc}"})


@app.post("/api/parse")
def parse(file: UploadFile = File(...), tier: str = Form("auto")) -> JSONResponse:
    """提交单文件解析任务，立即返回任务号，页面轮询进度。

    入参 file: 上传文件；tier: auto 或 flash/basic/standard/advanced。
    出参: JSON 含 jobId；文件过大、类型不支持、档位非法分别返回 413、400、400。
    """
    # 读入文件字节，demo 阶段整文件进内存，大小由上限控制
    data = file.file.read()
    if len(data) > SETTINGS.max_upload_bytes:
        return JSONResponse(
            {"code": "file_too_large", "message": f"文件超过 demo 上限 {SETTINGS.max_upload_bytes} 字节"},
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
        requested_tier = cap_tier(pre.suggested_tier, SETTINGS.tier_ceiling)
    elif tier in TIER_ORDER:
        requested_tier = cap_tier(tier, SETTINGS.tier_ceiling)
    else:
        return JSONResponse({"code": "invalid_tier", "message": f"未知档位：{tier}"}, status_code=400)
    # 大文件模型档护栏：页数超限直接拒绝，防开发机内存耗尽把 MinerU 进程拖死
    page_count = pre.signals.get("page_count", 0)
    if requested_tier != "flash" and page_count > SETTINGS.max_model_pages:
        return JSONResponse(
            {"code": "too_many_pages_for_tier",
             "message": f"这份文件 {page_count} 页，{requested_tier} 档在本机上限 {SETTINGS.max_model_pages} 页。"
                        "文字版 PDF 请选 flash 档；扫描件请拆分文件，或等更高规格机器再跑模型档。"},
            status_code=400,
        )
    # 建任务记录并起后台线程，页面靠 jobId 轮询进度条
    job_id = secrets.token_hex(16)
    with JOBS_LOCK:
        JOBS[job_id] = {"done": False, "stage": "preflight", "percent": 5,
                        "stageLabel": "预检选档", "startedAt": time.time(),
                        "result": None, "error": None}
    threading.Thread(target=_run_job, args=(job_id, file_name, data, pre, requested_tier),
                     daemon=True).start()
    return JSONResponse({"jobId": job_id})


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> JSONResponse:
    """查解析任务进度。

    入参 job_id: 提交时返回的任务号。
    出参: JSON 含 done、percent、stageLabel、elapsedSeconds，终态带 result 或 error。
    """
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        snapshot = dict(job) if job is not None else None
    if snapshot is None:
        return JSONResponse({"code": "not_found", "message": "任务不存在"}, status_code=404)
    # 已等待秒数，页面计时显示
    snapshot["elapsedSeconds"] = round(time.time() - float(snapshot.pop("startedAt")), 1)
    return JSONResponse(snapshot)


@app.get("/api/results/{result_name}", response_model=None)
def download_result(result_name: str) -> FileResponse | JSONResponse:
    """下载解析结果 ZIP。

    入参 result_name: 结果文件名，只允许随机串加 .zip。
    出参: ZIP 文件响应；名称非法或文件不存在返回 404。
    """
    # 名称白名单校验，防路径穿越
    if not result_name.endswith(".zip") or "/" in result_name or "\\" in result_name or ".." in result_name:
        return JSONResponse({"code": "not_found", "message": "结果不存在"}, status_code=404)
    # 结果文件路径
    result_path = SETTINGS.result_dir / result_name
    if not result_path.is_file():
        return JSONResponse({"code": "not_found", "message": "结果不存在"}, status_code=404)
    return FileResponse(result_path, media_type="application/zip", filename=result_name)

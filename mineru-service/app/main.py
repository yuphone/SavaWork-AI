# 适配层入口：FastAPI 应用，提供 demo 页面、健康检查、单文件解析与结果下载
# demo 阶段只测解析功能本身，不接主服务队列与权限；对接阶段再加任务契约接口
import secrets
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.config import Settings, load_settings
from app.demo_page import DEMO_HTML
from app.mineru_client import MineruClient, MineruError
from app.preflight import TIER_ORDER, cap_tier, preflight
from app.text_native import parse_plain_text

# 纯文本扩展名：MinerU 不支持 txt，适配层原生转 Markdown，不进 MinerU
PLAIN_TEXT_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".markdown"})

# 全局配置：进程启动时加载一次
SETTINGS: Settings = load_settings()

# FastAPI 应用：标题写明独立解析服务 demo
app = FastAPI(title="随应AI MinerU 独立解析服务 demo")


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


@app.post("/api/parse")
def parse(file: UploadFile = File(...), tier: str = Form("auto")) -> JSONResponse:
    """单文件解析：预检选档后调用 MinerU，返回 Markdown 与结果包下载地址。

    入参 file: 上传文件；tier: auto 或 flash/basic/standard/advanced。
    出参: JSON，含预检、请求与实际档位、耗时、Markdown、结果包清单与下载地址。
    错误：文件过大、类型不支持、MinerU 失败分别返回 413、400、502，带 code 与 message。
    """
    # 读入文件字节，demo 阶段整文件进内存，大小由上限控制
    data = file.file.read()
    # 大小上限检查，防大文件打满开发机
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
    # 纯文本走适配层原生解析，MinerU 不支持 txt，硬送会报 Unsupported file type
    if pre.extension in PLAIN_TEXT_EXTENSIONS:
        text_outcome = parse_plain_text(file_name, data)
        SETTINGS.result_dir.mkdir(parents=True, exist_ok=True)
        result_name = f"{secrets.token_hex(16)}.zip"
        (SETTINGS.result_dir / result_name).write_bytes(text_outcome.result_zip)
        return JSONResponse(
            {
                "fileName": file_name,
                "preflight": {
                    "documentKind": pre.document_kind,
                    "suggestedTier": pre.suggested_tier,
                    "signals": pre.signals,
                    "reasons": pre.reasons + [f"纯文本由适配层原生解析，编码 {text_outcome.encoding}，不进 MinerU"],
                },
                "requestedTier": requested_tier,
                "actualTier": "flash",
                "status": "completed",
                "durationMs": 0,
                "parserVersion": "savawork-text-native",
                "markdown": text_outcome.markdown,
                "zipEntries": text_outcome.zip_entries,
                "resultZipUrl": f"/api/results/{result_name}",
            }
        )
    try:
        # 调用 MinerU 本体解析并等终态
        outcome = _client().parse_file(file_name, data, requested_tier)
    except MineruError as exc:
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=502)
    # 任务内失败：返回 502 带 MinerU 错误码，页面直接展示
    if outcome.status != "completed":
        return JSONResponse(
            {"code": outcome.error_code or "parse_failed", "message": outcome.error_message},
            status_code=502,
        )
    # 结果 ZIP 落临时目录供下载核对，文件名用随机串防猜测
    SETTINGS.result_dir.mkdir(parents=True, exist_ok=True)
    result_name = f"{secrets.token_hex(16)}.zip"
    result_path: Path = SETTINGS.result_dir / result_name
    result_path.write_bytes(outcome.result_zip)
    return JSONResponse(
        {
            "fileName": file_name,
            "preflight": {
                "documentKind": pre.document_kind,
                "suggestedTier": pre.suggested_tier,
                "signals": pre.signals,
                "reasons": pre.reasons,
            },
            "requestedTier": requested_tier,
            "actualTier": outcome.actual_tier,
            "status": outcome.status,
            "durationMs": outcome.duration_ms,
            "parserVersion": outcome.parser_version,
            "markdown": outcome.markdown,
            "zipEntries": outcome.zip_entries,
            "resultZipUrl": f"/api/results/{result_name}",
        }
    )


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

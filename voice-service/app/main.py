"""随应AI SavaWork 语音识别服务入口。

职责：OpenAI 兼容转写接口 POST /v1/audio/transcriptions、
模型列表 GET /v1/models、健康检查 GET /health、Bearer Key 鉴权、录音大小护栏。
录音只在内存转写不落盘，转写后 finally 清缓冲；
监听地址由启动参数 --host 控制，只绑内网（如 10.66.0.2），
端口 8330。启动示例（GPU 机，绑 WireGuard 内网）：
uv run uvicorn app.main:app --host 10.66.0.2 --port 8330
"""

# asyncio：同步转写放线程池执行，不阻塞事件循环
import asyncio
# hmac：Key 常量时间比对，防时序侧信道
import hmac
# logging：入口日志，不记录音与转写文本
import logging
# typing.Any：健康检查响应字典类型
from typing import Any

# FastAPI 应用、文件、表单、请求头与 HTTP 异常
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
# 全局配置
from app.config import get_settings
# 转写引擎：内存转写、格式与时长护栏异常、模型加载状态
from app.engine import (
    AudioFormatError,
    AudioTooLongError,
    model_loaded,
    transcribe_audio,
)

# 日志格式初始化：时间、级别、模块、消息
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()

# FastAPI 应用实例，标题供接口文档展示
app = FastAPI(title="随应AI SavaWork 语音识别服务", version="1.0.0")


def _check_api_key(
    # Authorization 请求头原始值，可为空
    authorization: str | None,
) -> None:
    """校验 Bearer Key，未配置或不匹配一律 401。

    入参：authorization 请求头。出参：无，通过时正常返回。
    异常：服务端未配置 ASR_API_KEY 或请求 Key 不匹配抛 401，
    不静默放行无鉴权调用；比对用常量时间防时序侧信道。
    """
    # 服务端没配 Key 时拒绝一切转写调用，部署当场发现
    if not settings.asr_api_key:
        raise HTTPException(
            status_code=401,
            detail="语音服务未配置 ASR_API_KEY，拒绝无鉴权调用",
        )
    # 解析 Bearer 前缀后的 Key 部分
    presented = ""
    if authorization and authorization.startswith("Bearer "):
        presented = authorization[len("Bearer "):].strip()
    # 常量时间比对，不匹配 401，不透传期望值任何信息
    if not hmac.compare_digest(presented, settings.asr_api_key):
        raise HTTPException(status_code=401, detail="Key 无效")


@app.get("/health")
async def health_check() -> Any:
    """健康检查：报告模型名、量化与加载状态。

    入参：无（不鉴权，供主服务探活；只绑内网不对外）。
    返回值：status ok、model 模型名、device 设备、
    computeType 量化类型、modelLoaded 是否已加载进显存。
    说明：模型懒加载，首次转写才加载；未加载仍算 ok
    （服务活着），modelLoaded=false 如实标注不冒充已就绪。
    """
    # 组装健康状态，字段小驼峰与主服务风格一致
    return {
        "status": "ok",
        "model": settings.asr_model_name,
        "device": settings.asr_device,
        "computeType": settings.asr_compute_type,
        "modelLoaded": model_loaded(),
    }


@app.get("/v1/models")
async def list_models(
    # Bearer 鉴权头，与转写接口同口径
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """模型列表，OpenAI 兼容形态，供连通测试与登记核对。

    入参：authorization Bearer Key。
    返回值：object=list、data 含唯一模型 savawork-asr。
    异常：401 Key 无效（无 Key 调用应被拒，证明鉴权生效）。
    """
    # 先鉴权，无 Key 或 Key 错 401
    _check_api_key(authorization)
    # OpenAI 兼容模型列表：单模型服务只返回自己
    return {
        "object": "list",
        "data": [
            {
                "id": settings.asr_model_name,
                "object": "model",
                "owned_by": "savawork",
            }
        ],
    }


@app.post("/v1/audio/transcriptions")
async def create_transcription(
    # 录音文件，multipart 字段名 file（OpenAI 兼容）
    file: UploadFile = File(...),
    # 模型名表单字段：OpenAI 兼容必填，本服务单模型只校验非空不比对
    model: str = Form(...),
    # 指定语言，可选；不传或传 auto 表示自动识别（拍板默认）
    language: str | None = Form(default=None),
    # 响应格式，可选；只支持 json，其余明确报错不假装支持
    response_format: str | None = Form(default=None),
    # Bearer 鉴权头
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """转写录音为文本，OpenAI 兼容形态。

    入参：file 录音、model 模型名、language 语言（可选，
    缺省自动识别）、response_format 响应格式（只支持 json）、
    authorization Bearer Key。
    返回值：text 转写文本、language 识别语言、
    languageProbability 置信度、duration 录音时长秒数。
    异常：401 Key 无效、400 格式/时长/参数问题、
    413 文件过大、503 模型不可用。录音内存处理不落盘，
    finally 清缓冲并关闭上传文件。
    """
    # 先鉴权再读文件，防无鉴权大文件打满内存
    _check_api_key(authorization)
    # 响应格式只支持 json，verbose_json 等明确报错
    if response_format and response_format != "json":
        raise HTTPException(
            status_code=400,
            detail="response_format 只支持 json",
        )
    # 模型名须与对外模型名一致（savawork-asr），填错明确报错
    # 防登记错位时静默用别的权重冒充
    if model.strip() != settings.asr_model_name:
        raise HTTPException(
            status_code=400,
            detail=f"模型名不正确，本服务模型为 {settings.asr_model_name}",
        )
    # 语言归一化：auto 与空字符串都按自动识别处理
    normalized_language = (language or "").strip().lower()
    if normalized_language in ("", "auto"):
        normalized_language = None
    # 录音字节缓冲，finally 清空
    audio_bytes = b""
    try:
        # 分块读入并累计大小，超限立即 413 不读完整个文件
        max_bytes = settings.asr_max_upload_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            # 每块 1MB 读入
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            # 超过大小上限明确报错
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"录音文件超过上限 {settings.asr_max_upload_mb}MB"
                    ),
                )
            chunks.append(chunk)
        # 拼完整录音字节，只在内存
        audio_bytes = b"".join(chunks)
        # 空文件明确报错
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="录音文件为空")
        # 同步转写放线程池：模型推理是 CPU/GPU 密集同步调用
        result = await asyncio.to_thread(
            transcribe_audio, audio_bytes, normalized_language
        )
    except HTTPException:
        # 已归类的 HTTP 异常原样上抛
        raise
    except (AudioFormatError, AudioTooLongError) as exc:
        # 格式与时长护栏转 400，人话说明直接给调用方
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        # 模型加载失败、显存不足等转 503 明示不可用，
        # 细节只进日志不透传（可能含路径等内部信息）
        logger.exception("语音转写失败")
        raise HTTPException(
            status_code=503,
            detail="语音模型不可用，请检查语音服务状态后重试",
        ) from exc
    finally:
        # 清录音缓冲并关闭上传文件：录音不落盘、不留存
        audio_bytes = b""
        await file.close()
    # OpenAI 兼容响应：text 为核心字段，附语言与时长供主服务展示
    return {
        "text": result.text,
        "language": result.language,
        "languageProbability": result.language_probability,
        "duration": result.duration_seconds,
    }

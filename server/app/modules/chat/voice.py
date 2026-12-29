"""聊天域语音转写业务层（chat.voice）。

职责：POST /voice/transcriptions 的格式与大小校验、单用户
并发限流、内存转发公司指定 asr 模型、超时与不可用明示。
拍板口径（七项全 A）：点击录音、转写追加回填输入框（前端）、
单次上限 120 秒、语言自动识别、模型域登记 asr 类型。
录音不落盘：字节只在内存读入与转发，finally 清缓冲并关闭
上传文件；不写文件存储、不进知识库、不记转写文本日志。
未登记公司指定 asr 模型或语音开关关闭时明示未开通，
不自动改走在线模型、不假装识别。
"""

# asyncio：单用户并发计数锁
import asyncio
# logging：转写失败分类记录，不记录音与转写文本
import logging

# httpx：内存转发录音到 asr 模型服务
import httpx
# FastAPI 上传文件类型
from fastapi import UploadFile
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置：语音开关、上限、超时、并发
from app.core.config import get_settings
# 统一业务异常
from app.core.errors import ApiError
# 账号域用户模型，当前用户类型
from app.modules.auth.models import User
# 聊天域语音出参模型
from app.modules.chat.schemas import VoiceTranscriptionOut
# 模型域业务层：取默认公司指定 asr、拼转写地址、解密 Key、复检地址
from app.modules.models import service as models_service

# 本模块日志器
logger = logging.getLogger(__name__)

# 允许的录音容器格式与魔数判定：与 voice-service 同口径，
# 按文件头判定不信任后缀与 Content-Type，防改后缀绕过校验
SUPPORTED_FORMATS = ("webm", "ogg", "mp4", "wav", "mp3", "m4a", "flac")
# 格式到转发文件名的扩展名：asr 服务按魔数判定，文件名只作提示
_FORMAT_EXTENSIONS = {
    "webm": "webm", "ogg": "ogg", "mp4": "mp4", "wav": "wav",
    "mp3": "mp3", "m4a": "m4a", "flac": "flac",
}
# 格式到 Content-Type：转发 multipart 时标注
_FORMAT_CONTENT_TYPES = {
    "webm": "audio/webm", "ogg": "audio/ogg", "mp4": "audio/mp4",
    "wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4",
    "flac": "audio/flac",
}

# 单用户在途转写计数：进程内实现，单进程部署口径，
# 多进程部署时迁 Redis（与连通测试限流同口径）
_user_inflight: dict[str, int] = {}
# 计数增减锁：防并发请求竞态突破上限
_inflight_lock = asyncio.Lock()


def detect_audio_format(
    # 录音文件头字节，至少前 16 字节
    header: bytes,
) -> str | None:
    """按文件头魔数判定录音容器格式，与 voice-service 同口径。

    入参：header 文件头字节。返回值：格式名或 None 无法识别。
    说明：纯逻辑供单元测试复用；m4a 与 mp4 同容器统一判 mp4。
    """
    # WebM/Matroska：EBML 头
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    # OGG 容器
    if header[:4] == b"OggS":
        return "ogg"
    # WAV：RIFF 加 WAVE
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav"
    # FLAC
    if header[:4] == b"fLaC":
        return "flac"
    # MP3：ID3 标签或帧同步字
    if header[:3] == b"ID3" or (
        len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
    ):
        return "mp3"
    # MP4/M4A：ftyp 盒子
    if header[4:8] == b"ftyp":
        return "mp4"
    # 无法识别明确报错
    return None


async def _acquire_user_slot(
    # 当前用户 ID
    user_id: str,
    # 单用户同时转写上限，来自配置
    limit: int,
) -> None:
    """占一个单用户转写名额，超限抛 429 明示。

    入参：user_id 用户、limit 上限。出参：无。
    异常：已达上限抛 ApiError 429，不排队冒充处理中。
    """
    # 加锁增减计数防竞态
    async with _inflight_lock:
        # 当前在途数
        current = _user_inflight.get(user_id, 0)
        # 达上限拒绝，本次不计数
        if current >= max(1, limit):
            raise ApiError(
                429, "rate_limited",
                "上一段语音还在识别中，请稍后再录",
            )
        # 占名额
        _user_inflight[user_id] = current + 1


async def _release_user_slot(
    # 当前用户 ID
    user_id: str,
) -> None:
    """释放单用户转写名额，finally 调用保证不泄漏。

    入参：user_id 用户。出参：无；计数归零时删键防字典膨胀。
    """
    # 加锁减计数
    async with _inflight_lock:
        # 减一后归零删键
        remaining = _user_inflight.get(user_id, 1) - 1
        if remaining <= 0:
            _user_inflight.pop(user_id, None)
        else:
            _user_inflight[user_id] = remaining


async def transcribe_voice(
    # 数据库会话，取 asr 模型登记
    session: AsyncSession,
    # 当前登录用户，接口层已鉴权
    user: User,
    # 上传录音文件，multipart 字段名 file
    file: UploadFile,
) -> VoiceTranscriptionOut:
    """转写一段录音为文本，供前端追加回填输入框。

    入参：session 会话、user 当前用户、file 录音文件。
    返回值：VoiceTranscriptionOut，text 追加回填、language
    识别语言、durationSeconds 录音时长。
    异常：语音未开通或未登记公司指定 asr 模型 503 明示、
    格式不支持或超大小 400、并发超限 429、转写超时 504、
    asr 服务不可用 502。录音内存处理不落盘，finally 清缓冲。
    """
    # 读取语音配置
    settings = get_settings()
    # 总开关关闭明示未开通，文字聊天不受影响
    if not settings.voice_enabled:
        raise ApiError(
            503, "voice_not_enabled",
            "语音输入未开通，请使用文字输入",
        )
    # 取默认启用且公司指定的 asr 模型，未登记明示未开通
    model = await models_service.get_default_asr_model(session)
    if model is None:
        raise ApiError(
            503, "voice_not_configured",
            "语音输入未开通：管理员尚未登记公司指定语音模型，"
            "请使用文字输入",
        )
    # 占单用户并发名额，finally 释放
    await _acquire_user_slot(user.id, settings.voice_user_concurrency)
    # 录音字节缓冲，finally 清空
    audio_bytes = b""
    try:
        # 分块读入累计大小，超限立即报错不读完整个文件
        max_bytes = settings.voice_max_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            # 每块 1MB 读入，只在内存
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            # 超大小上限明确报错，details 指出字段
            if total > max_bytes:
                raise ApiError(
                    400, "invalid_argument",
                    f"录音文件超过上限 {settings.voice_max_mb}MB，"
                    "请缩短录音后重试",
                    [{"field": "file", "message": "录音文件过大"}],
                )
            chunks.append(chunk)
        # 拼完整录音字节
        audio_bytes = b"".join(chunks)
        # 空文件明确报错
        if not audio_bytes:
            raise ApiError(
                400, "invalid_argument", "录音文件为空，请重新录音",
                [{"field": "file", "message": "录音文件为空"}],
            )
        # 按魔数验格式，不支持明确报错不转发
        audio_format = detect_audio_format(audio_bytes[:16])
        if audio_format is None:
            raise ApiError(
                400, "invalid_argument",
                "录音格式不支持，请使用浏览器或客户端录音功能重试",
                [{"field": "file", "message": "录音格式不支持"}],
            )
        # 转发前复检已保存地址，防登记后 DNS 变化绕过 SSRF 护栏
        base_url = await models_service.validate_saved_model_base_url(model)
        # 拼转写地址并解密 Key（明文只在本函数内存，不出参不记日志）
        transcribe_url = models_service.model_audio_transcriptions_url(
            base_url
        )
        api_key = models_service.decrypt_model_key(model)
        # 请求头：有 Key 带 Bearer，无 Key 本地模型不带
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        # multipart 表单：model 填登记模型名，language 不传为自动识别
        form_data = {"model": model.model_name}
        # 文件字段：内存字节直传，文件名按判定格式生成不信任原名
        form_files = {
            "file": (
                f"voice.{_FORMAT_EXTENSIONS[audio_format]}",
                audio_bytes,
                _FORMAT_CONTENT_TYPES[audio_format],
            )
        }
        # 超时：连接 5 秒、总时长按配置，超时明示不无限等
        timeout = httpx.Timeout(
            settings.voice_timeout_seconds, connect=5.0
        )
        try:
            # 不跟随跳转防跳内网，不读环境代理防绕过地址校验
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=False, trust_env=False
            ) as client:
                # 内存转发录音，响应只在本函数分类不透传原始体
                response = await client.post(
                    transcribe_url, data=form_data,
                    files=form_files, headers=headers,
                )
        except httpx.TimeoutException:
            # 超时明示失败，前端保留输入框已有文字可重试
            raise ApiError(
                504, "voice_timeout",
                "语音识别超时，请稍后重试或使用文字输入",
            ) from None
        except httpx.HTTPError:
            # 连不上或传输失败：GPU 关机等场景明示不可用，
            # 不自动改走在线模型
            logger.info("语音服务连接失败 modelId=%s", model.id)
            raise ApiError(
                502, "voice_unavailable",
                "语音服务暂时不可用，请稍后重试或使用文字输入",
            ) from None
        # 状态码归类：200 且形态对才算成功，其余明示不可用，
        # 原始响应体不透传（可能含内部细节）
        if response.status_code != 200:
            logger.info(
                "语音服务返回异常 status=%s modelId=%s",
                response.status_code, model.id,
            )
            # 400 多为时长超限等录音问题，说明可直接给用户看的
            # 只有归类文案，不透传服务原始 detail
            if response.status_code == 400:
                raise ApiError(
                    400, "invalid_argument",
                    f"录音无法识别：请确认时长不超过 "
                    f"{settings.voice_max_seconds} 秒且录音清晰后重试",
                    [{"field": "file", "message": "录音无法识别"}],
                )
            raise ApiError(
                502, "voice_unavailable",
                "语音服务暂时不可用，请稍后重试或使用文字输入",
            )
        try:
            # 解析转写响应 JSON
            data = response.json()
        except ValueError:
            data = None
        # 形态校验：text 须为字符串，缺失按服务异常处理
        if not isinstance(data, dict) or not isinstance(
            data.get("text"), str
        ):
            raise ApiError(
                502, "voice_unavailable",
                "语音服务返回异常，请稍后重试或使用文字输入",
            )
        # 时长复核：服务返回时长超上限明示，不把超限转写当正常结果
        duration = data.get("duration")
        duration_seconds = (
            float(duration)
            if isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            else None
        )
        if (
            duration_seconds is not None
            and duration_seconds > settings.voice_max_seconds
        ):
            raise ApiError(
                400, "invalid_argument",
                f"录音时长超过上限 {settings.voice_max_seconds} 秒，"
                "请分段录音",
                [{"field": "file", "message": "录音时长超限"}],
            )
        # 语言字段：字符串才下发，其余省略
        language = data.get("language")
        # 组装出参：文本去首尾空格，空文本由前端提示没听清
        return VoiceTranscriptionOut(
            text=data["text"].strip(),
            language=language if isinstance(language, str) else None,
            durationSeconds=duration_seconds,
        )
    finally:
        # 清录音缓冲、关闭上传文件、释放并发名额：
        # 录音不落盘、不留存，成功失败取消都执行
        audio_bytes = b""
        await file.close()
        await _release_user_slot(user.id)


async def asr_health(
    # 数据库会话，取 asr 模型登记
    session: AsyncSession,
) -> str:
    """语音健康状态，供主服务健康检查 asr 项。

    入参：session 会话。返回值：ok 可达、unavailable 不可达、
    not_configured 未登记公司指定 asr 或开关关闭。
    说明：探活只请求模型服务根健康地址（登记地址剥 /v1 后
    加 /health），短超时不拖垮健康检查；在线供应商无 /health
    时任何 HTTP 响应都算可达，连接失败才算 unavailable，
    私有 voice-service 模型未加载仍返回 200 带 modelLoaded。
    """
    # 开关关闭按未配置报告，不探活
    settings = get_settings()
    if not settings.voice_enabled:
        return "not_configured"
    try:
        # 取默认公司指定 asr 模型
        model = await models_service.get_default_asr_model(session)
        # 未登记如实报告，不冒充 ok
        if model is None:
            return "not_configured"
        # 复检地址并拼健康地址：剥能力尾段与 /v1 后加 /health
        base_url = await models_service.validate_saved_model_base_url(model)
        health_root = base_url
        for suffix in (
            "/audio/transcriptions", "/chat/completions",
            "/embeddings", "/rerank", "/models", "/v1",
        ):
            if health_root.endswith(suffix):
                health_root = health_root[: -len(suffix)]
                break
        # 短超时探活，不跟随跳转、不读环境代理
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(3.0, connect=2.0),
            follow_redirects=False, trust_env=False,
        ) as client:
            response = await client.get(health_root + "/health")
        # 503 表示服务活着但模型不可用，其余 HTTP 响应算可达
        return "unavailable" if response.status_code == 503 else "ok"
    except Exception:
        # 数据库、地址校验或连接任何失败都如实 unavailable，
        # 健康检查不因语音探活抛错
        return "unavailable"

"""语音转写引擎模块（faster-whisper 封装）。

职责：模型懒加载单例、录音内存解码转写、时长与格式护栏。
录音字节只在内存流转：BytesIO 解码、不写任何临时文件，
转写结束由调用方清缓冲；本模块不保存录音与转写文本，
日志只记时长、语言与耗时，不记转写内容。
语言自动识别（拍板）：调用方不传 language 时模型自动判定，
中英文混说按主导语言转写；传了 language 则按指定语言。
"""

# io：录音字节包装成内存文件对象供解码，不落盘
import io
# logging：转写耗时与语言记录，不记转写文本
import logging
# threading：模型单例加载锁与转写串行锁
import threading
# time：转写耗时单调时钟
import time
# dataclasses：转写结果结构
from dataclasses import dataclass

# 全局配置
from app.config import get_settings

# 本模块日志器
logger = logging.getLogger(__name__)

# 允许的录音容器格式：浏览器 MediaRecorder 常见 webm/ogg/mp4，
# 桌面端与移动端常见 wav/mp3/m4a/flac；按文件头魔数判定不只看后缀
# 判定函数见 detect_audio_format，无法识别的格式明确报错不硬解
SUPPORTED_FORMATS = ("webm", "ogg", "mp4", "wav", "mp3", "m4a", "flac")


@dataclass
class TranscriptionResult:
    """单次转写结果。

    字段：text 转写文本（去首尾空格）、language 识别语言代码
    （如 zh/en）、language_probability 语言判定置信度 0-1、
    duration_seconds 录音时长秒数。
    """

    # 转写文本，纯静音或无语音时为空字符串
    text: str
    # 识别语言代码，如 zh、en；自动识别结果
    language: str
    # 语言判定置信度，0 到 1
    language_probability: float
    # 录音时长秒数，解码后音频总长
    duration_seconds: float


class AudioFormatError(ValueError):
    """录音格式不支持或文件损坏，调用方转 400 明确提示。"""


class AudioTooLongError(ValueError):
    """录音超过时长上限，调用方转 400 明确提示，不截断转写。"""


def detect_audio_format(
    # 录音文件头字节，至少前 16 字节
    header: bytes,
) -> str | None:
    """按文件头魔数判定录音容器格式。

    入参：header 文件头字节。返回值：格式名
    （webm/ogg/mp4/wav/mp3/m4a/flac）或 None 表示无法识别。
    说明：不信任客户端后缀与 Content-Type，防改后缀绕过校验；
    m4a 与 mp4 同为 ISO-BMFF 容器，按品牌区分不出来时统一 mp4，
    解码器按内容自适应，不影响转写。
    """
    # WebM/Matroska：EBML 头 1A 45 DF A3
    if header[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    # OGG 容器：OggS 标识
    if header[:4] == b"OggS":
        return "ogg"
    # WAV：RIFF 头加 WAVE 标识
    if header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return "wav"
    # FLAC：fLaC 标识
    if header[:4] == b"fLaC":
        return "flac"
    # MP3：ID3 标签头，或帧同步字 FF Fx
    if header[:3] == b"ID3" or (
        len(header) >= 2 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
    ):
        return "mp3"
    # MP4/M4A：偏移 4 处 ftyp 盒子标识
    if header[4:8] == b"ftyp":
        return "mp4"
    # 无法识别：明确报错，不硬解未知内容
    return None


# 模型单例：首次转写时加载，进程内共用一份省显存
_model = None
# 模型加载锁：防并发首次请求重复加载占满显存
_model_lock = threading.Lock()
# 转写并发信号量：上限由 ASR_MAX_CONCURRENCY 配置（默认 2），
# 小并发防与大模型抢显存峰值；首次转写时按配置创建
_transcribe_semaphore: threading.Semaphore | None = None
# 信号量创建锁：防并发首次请求重复创建
_semaphore_lock = threading.Lock()


def _get_semaphore() -> threading.Semaphore:
    """取转写并发信号量，首次按配置创建。

    返回值：threading.Semaphore，上限 ASR_MAX_CONCURRENCY
    （小于 1 时按 1 处理，防配置写错导致永远排队）。
    """
    # 全局信号量引用
    global _transcribe_semaphore
    # 已创建直接返回
    if _transcribe_semaphore is not None:
        return _transcribe_semaphore
    # 加锁防重复创建
    with _semaphore_lock:
        # 双重检查
        if _transcribe_semaphore is None:
            # 按配置创建，上限至少 1
            _transcribe_semaphore = threading.Semaphore(
                max(1, get_settings().asr_max_concurrency)
            )
        # 返回信号量
        return _transcribe_semaphore


def _load_model():
    """懒加载 faster-whisper 模型单例。

    返回值：WhisperModel 实例。异常：权重下载失败、设备或
    量化类型不支持时原样抛出，调用方转 503 明示服务不可用，
    不静默降级 CPU 或小模型冒充。
    """
    # 全局单例引用
    global _model
    # 已加载直接返回
    if _model is not None:
        return _model
    # 加锁防并发重复加载
    with _model_lock:
        # 双重检查：等锁期间可能已被别的线程加载
        if _model is not None:
            return _model
        # 延迟导入：健康检查与纯逻辑测试不依赖推理库安装
        from faster_whisper import WhisperModel

        # 读取配置：模型、设备、量化、缓存目录、离线开关
        settings = get_settings()
        # 加载日志只记模型名与设备，不记 Key
        logger.info(
            "加载语音模型 model=%s device=%s compute=%s",
            settings.asr_model_dir, settings.asr_device,
            settings.asr_compute_type,
        )
        # 构造模型：int8_float16 拍板量化，显存充分可改 float16
        _model = WhisperModel(
            settings.asr_model_dir,
            device=settings.asr_device,
            compute_type=settings.asr_compute_type,
            download_root=settings.asr_model_dir_cache_dir or None,
            local_files_only=settings.asr_local_files_only,
        )
        # 加载完成日志
        logger.info("语音模型加载完成")
        # 返回单例
        return _model


def model_loaded() -> bool:
    """模型是否已加载进显存，供健康检查如实报告。

    返回值：已加载 True；未加载 False（首次转写时才加载，
    健康检查不触发加载，避免探活把模型拉起占显存）。
    """
    # 单例非空即已加载
    return _model is not None


def transcribe_audio(
    # 录音完整字节，内存传入、不落盘
    audio_bytes: bytes,
    # 指定语言代码；None 或空字符串表示自动识别（拍板默认）
    language: str | None = None,
) -> TranscriptionResult:
    """转写一段录音字节为文本。

    入参：audio_bytes 录音字节、language 指定语言或 None 自动。
    返回值：TranscriptionResult，含文本、语言、置信度、时长。
    异常：格式不支持或损坏抛 AudioFormatError、超 120 秒抛
    AudioTooLongError、模型加载或推理失败原样抛出由调用方
    转 503。录音只经 BytesIO 内存解码，不写临时文件。
    """
    # 读取配置：时长上限、束宽、VAD 开关
    settings = get_settings()
    # 先按魔数验格式，无法识别直接报错不进解码器
    audio_format = detect_audio_format(audio_bytes[:16])
    if audio_format is None:
        raise AudioFormatError(
            "录音格式不支持，请使用 webm/ogg/mp4/wav/mp3/m4a/flac 录音"
        )
    # 空文件明确报错
    if not audio_bytes:
        raise AudioFormatError("录音文件为空")
    # 加载模型单例（首次含权重下载与显存分配，可能较慢）
    model = _load_model()
    # 计时起点，日志记转写耗时
    started = time.monotonic()
    # 并发受限转写：信号量限 ASR_MAX_CONCURRENCY，防显存峰值叠加
    with _get_semaphore():
        try:
            # 内存解码转写：BytesIO 不落盘；VAD 去长静音防幻听；
            # language 为 None 时自动识别语言（拍板）
            segments, info = model.transcribe(
                io.BytesIO(audio_bytes),
                # 请求语言优先，其次配置默认语言，两者都空为自动检测
                language=language or settings.asr_language or None,
                beam_size=settings.asr_beam_size,
                vad_filter=settings.asr_vad_filter,
                vad_parameters={
                    "min_silence_duration_ms": settings.asr_vad_min_silence_ms
                },
            )
            # 时长护栏：解码后总长超上限明确报错，不截断冒充完整转写；
            # segments 是惰性生成器，须先看 info.duration 再消费
            if info.duration > settings.asr_max_seconds:
                raise AudioTooLongError(
                    f"录音时长 {info.duration:.0f} 秒超过上限 "
                    f"{settings.asr_max_seconds:.0f} 秒，请分段录音"
                )
            # 消费分段拼全文：只拼文本不保存分段时间轴（本期不需要）
            text = "".join(segment.text for segment in segments).strip()
        except (AudioFormatError, AudioTooLongError):
            # 护栏异常原样上抛，调用方转 400
            raise
        except Exception as exc:
            # 解码失败多为文件损坏或格式与魔数不符，归类为格式错误；
            # 推理期显存不足等也走这里时由调用方按消息区分不透传细节
            raise AudioFormatError(
                "录音解码失败，文件可能损坏或格式不正确"
            ) from exc
    # 转写日志：只记格式、时长、语言、耗时，不记文本内容
    logger.info(
        "转写完成 format=%s duration=%.1fs language=%s elapsed=%.1fs",
        audio_format, info.duration, info.language,
        time.monotonic() - started,
    )
    # 组装结果返回
    return TranscriptionResult(
        text=text,
        language=info.language,
        language_probability=float(info.language_probability),
        duration_seconds=float(info.duration),
    )

"""语音识别服务配置模块。

用 pydantic-settings 从环境变量与 .env 文件读取配置，
所有密钥与模型参数都走配置，不写死在代码里。
拍板口径（七项全 A）：模型 Whisper large-v3-turbo、
单次录音上限 120 秒、语言自动识别、量化 int8_float16
（显存充分时可改 float16，见 asr_compute_type 注释）。
"""

# functools.lru_cache：配置单例缓存，避免重复解析环境变量
from functools import lru_cache

# pydantic-settings 基础配置类与配置字典类型
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """语音识别服务全局配置类。

    字段与 .env.example 一一对应，环境变量名即字段大写形式。
    """

    # pydantic 配置：从 .env 读取、忽略未声明变量、字段名不区分大小写
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", case_sensitive=False
    )

    # 应用名，用于日志与接口文档标题
    app_name: str = "SavaWork ASR"
    # 监听地址默认值只听本机；正式部署启动参数 --host 显式绑内网地址
    # （如 WireGuard 内网 10.66.0.2），绝不绑 0.0.0.0 对公网开放
    asr_host: str = "127.0.0.1"
    # 监听端口：8330，与三模型服务 8300/8310/8320 相邻排布
    asr_port: int = 8330

    # 调用鉴权 Key：主服务转发时带 Bearer 头；只放服务器 .env，
    # 与主服务模型域登记的 asr 模型 Key 同值；为空时转写接口一律 401，
    # 不静默放行无鉴权调用（健康检查除外，供主服务探活）
    asr_api_key: str = ""

    # Whisper 权重目录或模型名：拍板 large-v3-turbo，正式部署预下载
    # CTranslate2 格式权重到本地目录（如 /data/models/faster-whisper-
    # large-v3-turbo）填目录路径离线加载；填模型名则运行时下载
    asr_model_dir: str = "large-v3-turbo"
    # 对外模型名：模型域登记与转写请求的 model 字段填它，
    # 与三模型 savawork-llm/embedding/reranker 同形态
    asr_model_name: str = "savawork-asr"
    # 推理设备：cuda 用 GPU、cpu 用 CPU；GPU 机填 cuda，
    # 无 GPU 的机器填 cpu（速度慢，只作兜底验证）
    asr_device: str = "cuda"
    # 量化计算类型：拍板 int8_float16（省显存、精度接近 float16）；
    # 备注：显存充分时可改 float16 精度优先，改后须真实样本回归
    asr_compute_type: str = "int8_float16"
    # 模型下载缓存目录：填模型名时权重下载到此处；为空用默认缓存目录
    asr_model_cache_dir: str = ""
    # 是否只用本地已下载权重、不联网：正式部署预下载后设 true，
    # 防运行时偷偷联网下载与版本漂移
    asr_local_files_only: bool = False

    # 单次录音时长上限秒数：拍板 120 秒，超限明确报错不截断转写
    asr_max_seconds: float = 120.0
    # 单次录音文件大小上限 MB：120 秒压缩音频远小于此，
    # 主要防异常大文件打满内存（录音全程内存处理、不落盘）
    asr_max_upload_mb: int = 25
    # 解码束宽：5 为 Whisper 常用精度/速度平衡值
    asr_beam_size: int = 5
    # 是否启用 VAD 静音过滤：Silero VAD 去长静音防幻听，拍板开启
    asr_vad_filter: bool = True
    # VAD 最小静音时长毫秒：静音超过此值切段，faster-whisper 默认 2000
    asr_vad_min_silence_ms: int = 2000
    # 转写并发上限：小并发防与大模型抢显存峰值，默认 2，可配置；
    # 超出并发的请求排队等待，主服务超时兜底明示
    asr_max_concurrency: int = 2
    # 默认语言：留空为自动检测（拍板），不要写死 zh；
    # 请求带 language 时以请求为准
    asr_language: str = ""


@lru_cache
def get_settings() -> Settings:
    """获取全局配置单例。

    返回值：Settings 配置对象，全进程共用一份，
    lru_cache 保证只解析一次。
    """
    # 首次调用时从环境变量与 .env 构建配置
    return Settings()

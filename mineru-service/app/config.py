# 配置模块：集中读取环境变量，给出带注释的默认值
# 所有可调数字都放这里，开发机实测后改环境变量即可，不改代码
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """解析服务适配层配置。

    字段说明：
        mineru_api_url: MinerU 本体 V1 API 基地址，只监听本机或内网，不开公网。
        mineru_api_key: MinerU 本体访问密钥，空字符串表示本机未启用认证；正式环境必须设置且只放服务器环境配置。
        tier_ceiling: 本机开放的最高解析档位，开发机默认 basic，正式 GPU 机器再升 standard。
        parse_timeout_seconds: 单文件解析等待上限秒数，超时按临时故障处理。
        poll_interval_seconds: 轮询 MinerU 任务状态的间隔秒数。
        max_upload_bytes: demo 页面单文件大小上限字节数，防大文件把开发机内存打满。
        result_dir: 解析结果 ZIP 临时存放目录，demo 阶段保留供下载核对。
        max_model_pages: 模型档位单文件页数上限，超限拒绝并提示拆分或降 flash，防内存耗尽。
    """

    # MinerU 本体地址：默认本机 8100 端口，避开主服务 8000
    mineru_api_url: str = "http://127.0.0.1:8100"
    # MinerU 本体密钥：默认空，本机联调可不带，正式环境经环境变量注入
    mineru_api_key: str = ""
    # 最高档位：开发机 2 核约 1.9Gi 内存，先封顶 basic 实测
    tier_ceiling: str = "basic"
    # 单文件等待上限：默认 1800 秒即 30 分钟，demo 小文件足够
    parse_timeout_seconds: int = 1800
    # 轮询间隔：默认 2 秒，兼顾响应速度与本机开销
    poll_interval_seconds: float = 2.0
    # 上传上限：默认 50MB，知识库正式上限 200MB 在主服务侧控制
    max_upload_bytes: int = 50 * 1024 * 1024
    # 结果目录：默认项目下 data/results，不进 Git
    result_dir: Path = Path("data/results")
    # 模型档页数上限：开发机默认 120 页，正式 GPU 机器经环境变量调大
    max_model_pages: int = 120


def load_settings() -> Settings:
    """从环境变量加载配置。

    入参：无，读取进程环境变量。
    出参：Settings 配置对象，未设置的环境变量用默认值。
    """
    # 逐项读取环境变量，数字项做类型转换，转换失败直接抛错暴露配置问题
    return Settings(
        mineru_api_url=os.getenv("SAVA_MINERU_API_URL", "http://127.0.0.1:8100").rstrip("/"),
        mineru_api_key=os.getenv("SAVA_MINERU_API_KEY", ""),
        tier_ceiling=os.getenv("SAVA_MINERU_TIER_CEILING", "basic"),
        parse_timeout_seconds=int(os.getenv("SAVA_MINERU_PARSE_TIMEOUT_SECONDS", "1800")),
        poll_interval_seconds=float(os.getenv("SAVA_MINERU_POLL_INTERVAL_SECONDS", "2")),
        max_upload_bytes=int(os.getenv("SAVA_MINERU_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024))),
        result_dir=Path(os.getenv("SAVA_MINERU_RESULT_DIR", "data/results")),
        max_model_pages=int(os.getenv("SAVA_MINERU_MAX_MODEL_PAGES", "120")),
    )

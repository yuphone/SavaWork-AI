# 配置模块：集中读取环境变量，给出带注释的默认值
# 所有可调数字都放这里，开发机实测后改环境变量即可，不改代码
# 同机与独立 GPU 机两种部署只改配置：主服务地址、Redis 地址、共享密钥、
# 档位封顶、页数护栏都在本文件（见 docs/serve/mineru-integration-plan.md 八点五节）
import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv() -> None:
    """读取项目根目录 .env 文件补进进程环境，不覆盖已设置的环境变量。

    入参：无，固定读当前工作目录与本文件上两级目录下的 .env（先找到的生效）。
    出参：无。
    说明：不引入 python-dotenv 依赖，只解析 KEY=VALUE 行、# 注释与可选引号；
    共享密钥等敏感值只放服务器 .env，不进 Git（.env.example 是模板）。
    systemd 部署时也可用 EnvironmentFile 注入，两条路任选其一。
    """
    # 候选 .env 路径：工作目录优先，其次 mineru-service 项目根目录
    candidates = [Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        # 逐行解析，格式不对的行跳过不报错，避免一行写错拖垮启动
        for line in candidate.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            # 键值按第一个等号切分，值可带单双引号
            key, _, value = stripped.partition("=")
            key = key.strip()
            value = value.strip().strip("'\"")
            # 已有环境变量优先，.env 只补缺
            if key and key not in os.environ:
                os.environ[key] = value
        break


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量。

    入参 name: 环境变量名；default: 未设置时的默认值。
    出参: 布尔值，1/true/yes/on 视为真，0/false/no/off 视为假。
    """
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """解析服务适配层配置。

    字段说明：
        mineru_api_url: MinerU 本体 V1 API 基地址，只监听本机或内网，不开公网。
        mineru_api_key: MinerU 本体访问密钥，空字符串表示本机未启用认证；正式环境必须设置且只放服务器环境配置。
        mineru_version: MinerU 本体锁定版本，健康检查在本体未回报版本时用它兜底。
        adapter_version: 适配层自身版本，健康检查回报，与 pyproject.toml 版本一致。
        tier_ceiling: 本机开放的最高解析档位，开发机默认 basic，正式 GPU 机器再升 standard。
        parse_timeout_seconds: 单文件解析等待下限秒数，实际超时按页数动态放大、封顶 task_timeout_max_seconds。
        task_timeout_max_seconds: 单任务超时封顶秒数，默认 7200 即 2 小时（已拍板口径）。
        task_timeout_per_page_seconds: 动态超时每页预留秒数，页数越多等待越久。
        poll_interval_seconds: 轮询 MinerU 任务状态的间隔秒数。
        max_upload_bytes: demo 页面单文件大小上限字节数，防大文件把开发机内存打满。
        max_file_bytes: 正式任务单文件大小上限字节数，超限标 FILE_TOO_LARGE 不下载。
        result_dir: demo 解析结果 ZIP 临时存放目录，demo 阶段保留供下载核对。
        max_model_pages: 模型档位单文件页数上限，超限标 PAGE_LIMIT_EXCEEDED，防内存耗尽。
        main_service_url: 主服务基地址，换任务详情与相对回调地址都以它为根。
        parse_service_key: 与主服务共享的内部密钥，请求头 X-Parse-Service-Key；空表示未配置，正式接口 fail-closed 拒绝。
        redis_url: Redis 连接地址，队列在主服务侧，独立 GPU 机连主服务 Redis（内网带密码）。
        parse_queue: 解析任务队列名，与主服务约定 savawork:parse:queue。
        worker_enabled: 是否启动队列消费线程；关闭时只跑 demo 与巡检接口。
        worker_concurrency: 同时解析的任务数上限，GPU 机默认 2、开发机 1（经环境变量调）。
        public_base_url: 适配层对外基地址（主服务能访问到的地址），拼结果包短期下载地址用。
        result_package_ttl_seconds: 结果包下载地址有效期秒数，默认 1800 即 30 分钟。
        result_retention_seconds: 结果包与任务记录保留秒数，过期清理；保留期长于地址有效期，巡检可换新地址。
        work_dir: 正式任务工作目录，含 tmp 临时原文件、results 结果包、tasks 任务记录。
        download_max_attempts: 原文件下载最大尝试次数，含断点续传与换新签名地址。
        callback_max_attempts: 结果回调最大尝试次数，失败后靠主服务巡检查询兜底。
        demo_enabled: 是否开启页面 demo 接口，正式环境应关闭（只在内网测试环境开）。
    """

    # MinerU 本体地址：默认本机 8100 端口，避开主服务 8000
    mineru_api_url: str = "http://127.0.0.1:8100"
    # MinerU 本体密钥：默认空，本机联调可不带，正式环境经环境变量注入
    mineru_api_key: str = ""
    # MinerU 本体锁定版本：2026-12-26 拍板锁 4.5.4
    mineru_version: str = "4.5.4"
    # 适配层版本：正式对接版 1.0.0，与 pyproject.toml 同步
    adapter_version: str = "1.0.0"
    # 最高档位：开发机 2 核约 1.9Gi 内存，先封顶 basic 实测
    tier_ceiling: str = "basic"
    # 单文件等待下限：默认 1800 秒即 30 分钟，小文件足够
    parse_timeout_seconds: int = 1800
    # 单任务超时封顶：默认 7200 秒即 2 小时
    task_timeout_max_seconds: int = 7200
    # 动态超时每页秒数：默认每页 30 秒，494 页约 4.1 小时会被封顶到 2 小时
    task_timeout_per_page_seconds: int = 30
    # 轮询间隔：默认 2 秒，兼顾响应速度与本机开销
    poll_interval_seconds: float = 2.0
    # demo 上传上限：默认 50MB，知识库正式上限 200MB 在主服务侧控制
    max_upload_bytes: int = 50 * 1024 * 1024
    # 正式任务文件上限：默认 200MB，与知识库上传白名单上限一致
    max_file_bytes: int = 200 * 1024 * 1024
    # demo 结果目录：默认项目下 data/results，不进 Git
    result_dir: Path = Path("data/results")
    # 模型档页数上限：开发机默认 120 页，正式 GPU 机器经环境变量调大（如 1000）
    max_model_pages: int = 120
    # 主服务地址：同机默认本机 8000，独立 GPU 机改主服务内网地址
    main_service_url: str = "http://127.0.0.1:8000"
    # 内部共享密钥：默认空，未配置时正式接口一律 401、队列消费不启动
    parse_service_key: str = ""
    # Redis 地址：同机默认本机，独立 GPU 机改主服务 Redis 内网地址并带密码
    redis_url: str = "redis://127.0.0.1:6379/0"
    # 解析队列名：与主服务约定，改名两端必须同步
    parse_queue: str = "savawork:parse:queue"
    # 队列消费开关：默认开，密钥未配置时启动逻辑自动跳过并记日志
    worker_enabled: bool = True
    # 并发上限：默认 1 适配开发机，GPU 机经环境变量调 2
    worker_concurrency: int = 1
    # 适配层对外地址：同机默认本机 8200，独立 GPU 机改 GPU 机内网地址
    public_base_url: str = "http://127.0.0.1:8200"
    # 结果包地址有效期：默认 1800 秒即 30 分钟
    result_package_ttl_seconds: int = 1800
    # 结果包保留期：默认 86400 秒即 24 小时，巡检换新地址的前提
    result_retention_seconds: int = 86400
    # 正式任务工作目录：默认项目下 data/work，不进 Git
    work_dir: Path = Path("data/work")
    # 下载尝试次数：默认 3 次，断点续传不从头下
    download_max_attempts: int = 3
    # 回调尝试次数：默认 3 次，退避后仍失败靠巡检兜底
    callback_max_attempts: int = 3
    # demo 开关：默认开保开发联调，正式环境设 0 关闭
    demo_enabled: bool = True


def load_settings() -> Settings:
    """从环境变量（及 .env 文件）加载配置。

    入参：无，读取进程环境变量。
    出参：Settings 配置对象，未设置的环境变量用默认值。
    """
    # 先补 .env，再逐项读取；数字项做类型转换，转换失败直接抛错暴露配置问题
    _load_dotenv()
    return Settings(
        mineru_api_url=os.getenv("SAVA_MINERU_API_URL", "http://127.0.0.1:8100").rstrip("/"),
        mineru_api_key=os.getenv("SAVA_MINERU_API_KEY", ""),
        mineru_version=os.getenv("SAVA_MINERU_VERSION", "4.5.4"),
        adapter_version=os.getenv("SAVA_MINERU_ADAPTER_VERSION", "1.0.0"),
        tier_ceiling=os.getenv("SAVA_MINERU_TIER_CEILING", "basic"),
        parse_timeout_seconds=int(os.getenv("SAVA_MINERU_PARSE_TIMEOUT_SECONDS", "1800")),
        task_timeout_max_seconds=int(os.getenv("SAVA_MINERU_TASK_TIMEOUT_MAX_SECONDS", "7200")),
        task_timeout_per_page_seconds=int(os.getenv("SAVA_MINERU_TASK_TIMEOUT_PER_PAGE_SECONDS", "30")),
        poll_interval_seconds=float(os.getenv("SAVA_MINERU_POLL_INTERVAL_SECONDS", "2")),
        max_upload_bytes=int(os.getenv("SAVA_MINERU_MAX_UPLOAD_BYTES", str(50 * 1024 * 1024))),
        max_file_bytes=int(os.getenv("SAVA_MINERU_MAX_FILE_BYTES", str(200 * 1024 * 1024))),
        result_dir=Path(os.getenv("SAVA_MINERU_RESULT_DIR", "data/results")),
        max_model_pages=int(os.getenv("SAVA_MINERU_MAX_MODEL_PAGES", "120")),
        main_service_url=os.getenv("SAVA_MINERU_MAIN_SERVICE_URL", "http://127.0.0.1:8000").rstrip("/"),
        # 共享密钥认两个名字：本服务前缀名优先，通用名兜底，方便两端共用同一份 .env 片段
        parse_service_key=os.getenv("SAVA_MINERU_PARSE_SERVICE_KEY") or os.getenv("PARSE_SERVICE_KEY", ""),
        redis_url=os.getenv("SAVA_MINERU_REDIS_URL", "redis://127.0.0.1:6379/0"),
        parse_queue=os.getenv("SAVA_MINERU_PARSE_QUEUE", "savawork:parse:queue"),
        worker_enabled=_env_bool("SAVA_MINERU_WORKER_ENABLED", True),
        worker_concurrency=max(1, int(os.getenv("SAVA_MINERU_WORKER_CONCURRENCY", "1"))),
        public_base_url=os.getenv("SAVA_MINERU_PUBLIC_BASE_URL", "http://127.0.0.1:8200").rstrip("/"),
        result_package_ttl_seconds=int(os.getenv("SAVA_MINERU_RESULT_PACKAGE_TTL_SECONDS", "1800")),
        result_retention_seconds=int(os.getenv("SAVA_MINERU_RESULT_RETENTION_SECONDS", "86400")),
        work_dir=Path(os.getenv("SAVA_MINERU_WORK_DIR", "data/work")),
        download_max_attempts=max(1, int(os.getenv("SAVA_MINERU_DOWNLOAD_MAX_ATTEMPTS", "3"))),
        callback_max_attempts=max(1, int(os.getenv("SAVA_MINERU_CALLBACK_MAX_ATTEMPTS", "3"))),
        demo_enabled=_env_bool("SAVA_MINERU_DEMO_ENABLED", True),
    )

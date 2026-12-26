# 失败归类模块：内部契约十项 failureCode 与 retryable 口径的唯一出处
# 口径见 docs/api/internal/parse-service.yaml 与对接说明第十一节第 4 项（2026-12-26 拍板）
# 不可重试五项直接标 failed；可重试五项由主服务按共 3 次、退避 1/5 分钟自动重试
import re

# 不可重试失败代码集合：文件本身的问题，重试多少次都一样
NON_RETRYABLE_CODES: frozenset[str] = frozenset(
    {
        "FILE_CORRUPTED",  # 文件损坏：结构不合法、关键部件缺失、空文件
        "FILE_ENCRYPTED",  # 文件加密：带打开密码，解析服务无密码可解
        "FORMAT_UNSUPPORTED",  # 格式不支持：不在知识库上传白名单内
        "FILE_TOO_LARGE",  # 超大小：超过单文件上限
        "PAGE_LIMIT_EXCEEDED",  # 超页数护栏：模型档页数超本机上限，提示拆分或换大机器
    }
)

# 可重试失败代码集合：临时故障或资源问题，换时间、降并发或换机器可能成功
RETRYABLE_CODES: frozenset[str] = frozenset(
    {
        "PARSE_TIMEOUT",  # 超时：单任务等待超过动态上限
        "PARSE_SERVICE_UNAVAILABLE",  # 本体不可用：MinerU 本体连不上或返回 5xx
        "DOWNLOAD_FAILED",  # 原文件下载失败：网络、签名地址过期换新后仍失败、哈希对不上
        "RESOURCE_EXHAUSTED",  # 资源不足：内存耗尽进程被杀等，重试须降并发或换大机器
        "UNKNOWN_INTERNAL",  # 未知内部错误：兜底分类，可重试
    }
)

# 全部十项失败代码
ALL_FAILURE_CODES: frozenset[str] = NON_RETRYABLE_CODES | RETRYABLE_CODES


def is_retryable(code: str) -> bool:
    """判断失败代码是否可重试，与契约 retryable 字段口径一致。

    入参 code: 失败代码。
    出参: 可重试为 True；不可重试与未知代码为 False（未知代码先按不可重试防死循环，
    但本模块产出的代码必在十项之内，未知只可能来自外部传入）。
    """
    return code in RETRYABLE_CODES


class ParseFailure(RuntimeError):
    """带契约失败代码的解析失败，流水线各阶段统一抛它、统一回推。

    字段说明：
        code: 十项 failureCode 之一。
        message: 给管理员看的失败原因，不带堆栈与密钥。
    """

    def __init__(self, code: str, message: str) -> None:
        """初始化失败。

        入参 code: 十项失败代码之一，写错直接抛 ValueError 早暴露；
        message: 可读失败原因。
        出参：无。
        """
        if code not in ALL_FAILURE_CODES:
            raise ValueError(f"未知失败代码：{code}，只允许契约十项")
        super().__init__(message)
        # 失败代码
        self.code = code
        # 失败原因
        self.message = message

    @property
    def retryable(self) -> bool:
        """是否可重试，由代码决定，不单独存避免口径漂移。

        入参：无。
        出参: 可重试为 True。
        """
        return is_retryable(self.code)


# MinerU 本体错误码/说明关键词到契约代码的映射，按顺序匹配、先具体后宽泛
# 信号是本体返回的确定性错误标识，不是语义猜测；匹配不上落 UNKNOWN_INTERNAL
_MINERU_ERROR_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 加密：密码、加密相关标识
    ("FILE_ENCRYPTED", ("encrypt", "password", "加密", "密码")),
    # 格式不支持：本体明确说不支持该类型
    ("FORMAT_UNSUPPORTED", ("unsupported", "not supported", "不支持")),
    # 超大小：本体侧大小限制
    ("FILE_TOO_LARGE", ("too large", "file_too_large", "超过大小", "文件过大")),
    # 资源不足：内存耗尽、被系统杀、显存不足
    (
        "RESOURCE_EXHAUSTED",
        ("out of memory", "oom", "memoryerror", "killed", "cuda out of memory", "内存", "显存"),
    ),
    # 超时
    ("PARSE_TIMEOUT", ("timeout", "timed out", "超时")),
    # 文件损坏：结构非法、打不开、解析器报损坏
    (
        "FILE_CORRUPTED",
        ("corrupt", "damaged", "invalid file", "invalid pdf", "损坏", "无法打开"),
    ),
    # 本体不可用：连接被拒、服务不可用
    (
        "PARSE_SERVICE_UNAVAILABLE",
        ("unreachable", "connection refused", "service unavailable", "mineru_unreachable"),
    ),
    # 连接被重置：实测内存耗尽时 MinerU 进程被杀、适配层收到 Connection reset，
    # 归资源不足提示降并发或换大机器，而不是笼统的本体不可用
    ("RESOURCE_EXHAUSTED", ("connection reset", "server disconnected", "remoteprotocolerror", "连接被重置")),
)


def classify_mineru_error(error_code: str, error_message: str) -> str:
    """把 MinerU 本体错误码与说明归类到契约十项。

    入参 error_code: MinerU 本体错误码（适配层自有码如 parse_timeout 也可）；
    error_message: 本体或适配层的错误说明。
    出参: 契约 failureCode，匹配不上返回 UNKNOWN_INTERNAL。
    """
    # 适配层自有超时码直接归超时，不走关键词
    if error_code == "parse_timeout":
        return "PARSE_TIMEOUT"
    # 适配层自有不可达码：说明里带连接重置的归资源不足，其余归本体不可用
    if error_code == "mineru_unreachable":
        lowered_message = error_message.lower()
        if any(word in lowered_message for word in ("connection reset", "server disconnected", "连接被重置")):
            return "RESOURCE_EXHAUSTED"
        return "PARSE_SERVICE_UNAVAILABLE"
    # 合并错误码与说明小写后按映射表顺序匹配
    haystack = f"{error_code} {error_message}".lower()
    for contract_code, keywords in _MINERU_ERROR_PATTERNS:
        if any(keyword in haystack for keyword in keywords):
            return contract_code
    # 本体返回 5xx 的适配层码形如 http_500，归本体不可用
    if re.fullmatch(r"http_5\d\d", error_code):
        return "PARSE_SERVICE_UNAVAILABLE"
    return "UNKNOWN_INTERNAL"

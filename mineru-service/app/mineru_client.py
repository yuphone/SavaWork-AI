# MinerU 本体客户端：按 V1 Tasks 契约创建任务、上传、轮询、下载结果
# 契约要点：POST /v1/tasks 提交 JSON 清单，只 PUT 缺失文件，GET 轮询，完成后下载 result_url ZIP
# 本模块隔离 MinerU 接口细节，MinerU 升级只改这里，主服务契约不变
import hashlib
import io
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import httpx

# 任务终态集合：到这些状态停止轮询
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "partial", "failed", "canceled"})


class MineruError(RuntimeError):
    """MinerU 调用失败。

    字段说明：
        code: 稳定错误码，程序判断用。
        message: 可读错误说明，展示与记日志用。
    """

    def __init__(self, code: str, message: str) -> None:
        """初始化错误。

        入参 code: 错误码；message: 错误说明。
        出参：无。
        """
        super().__init__(message)
        # 稳定错误码
        self.code = code
        # 可读错误说明
        self.message = message


@dataclass
class ParseOutcome:
    """单文件解析结果。

    字段说明：
        task_id: MinerU 父任务号。
        file_id: MinerU 文件号，创建到下载保持不变。
        status: 文件终态，completed 表示成功。
        actual_tier: 实际执行档位，以 MinerU 回报为准。
        duration_ms: MinerU 回报耗时毫秒，未知为 None。
        parser_version: 执行 worker 版本，未知为空字符串。
        markdown: 解析出的 Markdown 全文，失败为空字符串。
        result_zip: 结果 ZIP 原始字节，含 Markdown、结构化 JSON 与图片。
        zip_entries: ZIP 内文件清单，名称与大小。
        error_code: 失败错误码，成功为空字符串。
        error_message: 失败说明，成功为空字符串。
    """

    # MinerU 父任务号
    task_id: str
    # MinerU 文件号
    file_id: str
    # 文件终态
    status: str
    # 实际执行档位
    actual_tier: str = ""
    # MinerU 回报耗时毫秒
    duration_ms: int | None = None
    # 执行 worker 版本
    parser_version: str = ""
    # Markdown 全文
    markdown: str = ""
    # 结果 ZIP 原始字节
    result_zip: bytes = b""
    # ZIP 内文件清单
    zip_entries: list[dict[str, object]] = field(default_factory=list)
    # 失败错误码
    error_code: str = ""
    # 失败说明
    error_message: str = ""


def extract_markdown(result_zip: bytes) -> tuple[str, list[dict[str, object]]]:
    """从结果 ZIP 提取 Markdown 与文件清单。

    入参 result_zip: MinerU 结果 ZIP 字节。
    出参: 二元组，第一项 Markdown 全文，第二项清单（每项含 name 与 size）。
    安全：只读内存不落盘解压，天然避开路径穿越；单文件大小有上限防膨胀。
    """
    # 打开内存 ZIP，损坏时抛 MineruError
    try:
        archive = zipfile.ZipFile(io.BytesIO(result_zip))
    except zipfile.BadZipFile as exc:
        raise MineruError("result_zip_invalid", "MinerU 结果包不是合法 ZIP") from exc
    # 清单：逐项记录名称与解压后大小
    entries: list[dict[str, object]] = []
    # Markdown 全文，优先 markdown.md，其次任意 .md
    markdown = ""
    # 候选 Markdown 名称，按优先级收集
    markdown_candidates: list[str] = []
    for info in archive.infolist():
        # 跳过目录项
        if info.is_dir():
            continue
        entries.append({"name": info.filename, "size": info.file_size})
        if info.filename.lower().endswith(".md"):
            markdown_candidates.append(info.filename)
    # 选 Markdown：markdown.md 优先
    chosen = ""
    for candidate in markdown_candidates:
        if PurePosixPath(candidate).name.lower() == "markdown.md":
            chosen = candidate
            break
    if not chosen and markdown_candidates:
        chosen = markdown_candidates[0]
    if chosen:
        # 读取并限制大小，超限截断并标注
        raw = archive.read(chosen)
        markdown = raw[: 5 * 1024 * 1024].decode("utf-8", errors="replace")
        if len(raw) > 5 * 1024 * 1024:
            markdown += "\n\n[Markdown 过长，demo 页面已截断展示，完整内容在结果 ZIP 内]"
    return markdown, entries


class MineruClient:
    """MinerU V1 Tasks 客户端。

    字段说明：
        api_url: MinerU 本体基地址，不带尾斜杠。
        api_key: 访问密钥，空表示不带认证头。
        timeout_seconds: 单文件总等待上限秒数。
        poll_interval_seconds: 轮询间隔秒数。
        transport: 可选 httpx 传输层，测试时注入 MockTransport，正式为空。
    """

    def __init__(
        self,
        api_url: str,
        api_key: str = "",
        timeout_seconds: int = 1800,
        poll_interval_seconds: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """初始化客户端。

        入参见类字段说明。
        出参：无。
        """
        # MinerU 本体基地址
        self.api_url = api_url.rstrip("/")
        # 访问密钥
        self.api_key = api_key
        # 总等待上限秒数
        self.timeout_seconds = timeout_seconds
        # 轮询间隔秒数
        self.poll_interval_seconds = poll_interval_seconds
        # 测试注入传输层
        self.transport = transport

    def _headers(self) -> dict[str, str]:
        """组装认证请求头。

        入参：无。
        出参: 请求头字典，无密钥时为空字典。
        """
        # 有密钥才带 Bearer 头，密钥只进请求头不进日志
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _client(self, timeout_seconds: float = 60.0) -> httpx.Client:
        """创建 HTTP 客户端。

        入参 timeout_seconds: 单次请求超时秒数，健康检查传短超时快速报错。
        出参: httpx.Client，总等待由轮询上限控制。
        """
        # trust_env=False：MinerU 只在本机或内网，绝不走系统代理
        return httpx.Client(
            timeout=timeout_seconds, transport=self.transport, follow_redirects=True, trust_env=False
        )

    @staticmethod
    def _raise_for_error(response: httpx.Response, action: str) -> None:
        """检查 HTTP 响应，非成功转 MineruError。

        入参 response: HTTP 响应；action: 动作名，写进错误说明。
        出参：无，成功直接返回。
        """
        if response.is_success:
            return
        # 尝试读统一错误结构 {"error": {"code", "message"}}
        code = f"http_{response.status_code}"
        message = f"{action}失败，HTTP {response.status_code}"
        try:
            payload = response.json()
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            if isinstance(error, dict):
                code = str(error.get("code") or code)
                message = str(error.get("message") or message)
        except ValueError:
            pass
        raise MineruError(code, message)

    def health(self, timeout_seconds: float = 5.0) -> dict[str, object]:
        """查 MinerU 本体健康状态。

        入参 timeout_seconds: 探活超时秒数，默认 5 秒快速报错不拖住调用方。
        出参: 健康检查 JSON 原样返回，连接失败抛 MineruError。
        """
        try:
            with self._client(timeout_seconds=timeout_seconds) as client:
                response = client.get(f"{self.api_url}/v1/health", headers=self._headers())
        except httpx.HTTPError as exc:
            raise MineruError("mineru_unreachable", f"连不上 MinerU 本体 {self.api_url}：{exc}") from exc
        self._raise_for_error(response, "健康检查")
        payload = response.json()
        return payload if isinstance(payload, dict) else {"raw": payload}

    def parse_file(self, file_name: str, data: bytes, tier: str, on_stage: Callable[[str], None] | None = None) -> ParseOutcome:
        """解析单个文件并等到终态。

        入参 file_name: 逻辑文件名，只取 basename；data: 文件字节；tier: 请求档位；on_stage: 可选进度回调，阶段变化时调用，传阶段名。
        出参: ParseOutcome，成功含 Markdown 与结果 ZIP，失败含错误码与说明。
        异常：连接、创建、上传、下载失败抛 MineruError；任务内失败不抛，写进结果。
        """
        # 逻辑文件名只取 basename 并替换 MinerU 拒绝的字符（冒号等，2026-12-27 三菱手册文件名带冒号实测被拒）
        logical_name = PurePosixPath(file_name.replace("\\", "/")).name.replace(":", "_") or "document"
        # 文件 SHA-256，供 MinerU 缓存预检与完整性校验
        sha256sum = hashlib.sha256(data).hexdigest()
        # 创建任务请求体：单文件清单加档位，输出只要 default ZIP
        create_payload = {
            "files": [{"file_name": logical_name, "bytes": len(data), "sha256sum": sha256sum}],
            "tier": tier,
            "output_formats": ["default"],
        }
        # 轮询截止时间
        deadline = time.monotonic() + self.timeout_seconds
        try:
            with self._client() as client:
                # 第一步：创建任务，拿 task_id 与上传动作
                create_response = client.post(
                    f"{self.api_url}/v1/tasks", json=create_payload, headers=self._headers()
                )
                self._raise_for_error(create_response, "创建解析任务")
                created = create_response.json()
                if on_stage:
                    on_stage("created")
                # 父任务号
                task_id = str(created.get("task_id", ""))
                # 创建回执文件列表，单文件取第一项
                created_files = created.get("files") or []
                if not task_id or not created_files:
                    raise MineruError("create_response_invalid", "MinerU 创建任务回执缺少 task_id 或 files")
                # 文件号，创建到下载保持不变
                file_id = str(created_files[0].get("file_id", ""))
                # 上传动作，缓存命中时没有 upload，不用传
                upload = created_files[0].get("upload")
                if isinstance(upload, dict) and upload.get("url"):
                    # 第二步：PUT 原始字节到返回地址，请求头原样使用
                    upload_headers = dict(upload.get("headers") or {})
                    # 本地上传同样需要认证头，签名地址带头无害
                    upload_headers.update(self._headers())
                    upload_response = client.put(str(upload["url"]), content=data, headers=upload_headers)
                    self._raise_for_error(upload_response, "上传文件到 MinerU")
                    if on_stage:
                        on_stage("uploaded")
                # 第三步：轮询任务详情直到文件终态或超时
                while True:
                    detail_response = client.get(
                        f"{self.api_url}/v1/tasks/{task_id}", headers=self._headers()
                    )
                    self._raise_for_error(detail_response, "查询解析任务")
                    detail = detail_response.json()
                    # 详情文件列表
                    detail_files = detail.get("files") or []
                    # 按 file_id 对应文件，找不到取第一项
                    current = next(
                        (item for item in detail_files if str(item.get("file_id")) == file_id),
                        detail_files[0] if detail_files else {},
                    )
                    # 文件当前状态
                    status = str(current.get("status", ""))
                    if on_stage and status:
                        on_stage(status)
                    if status in TERMINAL_STATUSES or str(detail.get("status", "")) in TERMINAL_STATUSES:
                        break
                    if time.monotonic() >= deadline:
                        raise MineruError("parse_timeout", f"解析超时，等待超过 {self.timeout_seconds} 秒")
                    time.sleep(self.poll_interval_seconds)
                # 解析统计：实际档位、耗时、版本
                parse_info = current.get("parse") or {}
                outcome = ParseOutcome(
                    task_id=task_id,
                    file_id=file_id,
                    status=status,
                    actual_tier=str(parse_info.get("tier", "")),
                    duration_ms=parse_info.get("duration_ms"),
                    parser_version=str(parse_info.get("parser_version", "")),
                )
                # 失败终态：把逐文件错误写进结果，不抛异常
                if status != "completed":
                    error = current.get("error") or {}
                    outcome.error_code = str(error.get("code", "parse_failed"))
                    outcome.error_message = str(error.get("message", f"解析未成功，状态 {status}"))
                    return outcome
                # 第四步：下载结果 ZIP
                result_url = str(current.get("result_url", ""))
                if not result_url:
                    raise MineruError("result_url_missing", "解析完成但 MinerU 未返回 result_url")
                if on_stage:
                    on_stage("downloading")
                download_response = client.get(result_url, headers=self._headers())
                self._raise_for_error(download_response, "下载解析结果")
                outcome.result_zip = download_response.content
                # 提取 Markdown 与清单供页面展示
                outcome.markdown, outcome.zip_entries = extract_markdown(outcome.result_zip)
                return outcome
        except httpx.HTTPError as exc:
            raise MineruError("mineru_unreachable", f"调用 MinerU 本体失败：{exc}") from exc

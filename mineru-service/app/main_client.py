# 主服务客户端模块：适配层调用主服务内部接口（换任务详情、报开始、回推结果）
# 与下载原文件（短期签名地址、Range 断点续传、大小与哈希校验）
# 接口口径以 docs/api/internal/parse-service.yaml 为唯一准绳，协议版本 1
import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

import httpx

from app.failures import ParseFailure

# 任务协议版本，当前为 1；主服务返回不认识的版本适配层拒绝处理不猜
PROTOCOL_VERSION: int = 1

# 内部共享密钥请求头名，两端约定
PARSE_SERVICE_KEY_HEADER: str = "X-Parse-Service-Key"


class MainServiceError(RuntimeError):
    """调用主服务内部接口失败。

    字段说明：
        status_code: HTTP 状态码，网络失败为 0。
        code: 主服务统一错误结构里的 code，读不到为空字符串。
        message: 可读错误说明。
    """

    def __init__(self, status_code: int, code: str, message: str) -> None:
        """初始化错误。

        入参 status_code: HTTP 状态码；code: 错误码；message: 错误说明。
        出参：无。
        """
        super().__init__(message)
        # HTTP 状态码，0 表示网络层失败
        self.status_code = status_code
        # 主服务错误码
        self.code = code
        # 错误说明
        self.message = message


@dataclass
class ParseTaskDetail:
    """主服务返回的解析任务详情，与契约 ParseTaskDetail 一一对应。

    字段说明：
        protocol_version: 任务协议版本。
        task_id: 解析任务标识。
        document_id: 资料唯一标识。
        document_version: 资料版本号。
        content_hash: 原文件 SHA-256 十六进制哈希。
        file_name: 原文件名含扩展名。
        file_type: 文件类型标识，如 pdf、docx。
        file_size: 原文件大小字节数。
        tier_ceiling: 管理员设定的最高档位封顶。
        download_url: 原文件短期签名下载地址。
        download_expires_at: 下载地址过期时间 ISO 8601。
        callback_url: 结果回推地址。
    """

    # 任务协议版本
    protocol_version: int
    # 解析任务标识
    task_id: str
    # 资料唯一标识
    document_id: str
    # 资料版本号
    document_version: int
    # 原文件内容哈希
    content_hash: str
    # 原文件名
    file_name: str
    # 文件类型标识
    file_type: str
    # 原文件大小字节数
    file_size: int
    # 管理员档位封顶
    tier_ceiling: str
    # 原文件签名下载地址
    download_url: str
    # 下载地址过期时间
    download_expires_at: str
    # 结果回推地址
    callback_url: str


class MainServiceClient:
    """主服务内部接口客户端。

    字段说明：
        base_url: 主服务基地址，不带尾斜杠。
        parse_service_key: 内部共享密钥，只进请求头不进日志。
        transport: 可选 httpx 传输层，测试注入 MockTransport，正式为空。
        request_timeout_seconds: 单次内部接口请求超时秒数。
    """

    def __init__(
        self,
        base_url: str,
        parse_service_key: str,
        transport: httpx.BaseTransport | None = None,
        request_timeout_seconds: float = 30.0,
    ) -> None:
        """初始化客户端。

        入参见类字段说明。
        出参：无。
        """
        # 主服务基地址
        self.base_url = base_url.rstrip("/")
        # 内部共享密钥
        self.parse_service_key = parse_service_key
        # 测试注入传输层
        self.transport = transport
        # 单次请求超时秒数
        self.request_timeout_seconds = request_timeout_seconds

    def _headers(self) -> dict[str, str]:
        """组装内部接口请求头。

        入参：无。
        出参: 含共享密钥的请求头字典。
        """
        return {PARSE_SERVICE_KEY_HEADER: self.parse_service_key}

    def _client(self, timeout_seconds: float | None = None) -> httpx.Client:
        """创建 HTTP 客户端。

        入参 timeout_seconds: 本次客户端超时，缺省用配置值；下载大文件单独放大。
        出参: httpx.Client。
        说明：trust_env=False，内部接口只走内网、绝不走系统代理。
        """
        return httpx.Client(
            timeout=timeout_seconds if timeout_seconds is not None else self.request_timeout_seconds,
            transport=self.transport,
            follow_redirects=True,
            trust_env=False,
        )

    def absolute_url(self, url: str) -> str:
        """把主服务返回的地址补成绝对地址。

        入参 url: 任务详情里的 downloadUrl 或 callbackUrl，可能是绝对或相对地址。
        出参: 绝对地址；相对地址以主服务基地址为根拼接。
        """
        if url.startswith(("http://", "https://")):
            return url
        return urljoin(f"{self.base_url}/", url.lstrip("/"))

    @staticmethod
    def _parse_error(response: httpx.Response, action: str) -> MainServiceError:
        """把主服务错误响应转成 MainServiceError。

        入参 response: HTTP 响应；action: 动作名，写进错误说明。
        出参: MainServiceError，尽量读统一 Error 结构的 code 与 message。
        """
        code = ""
        message = f"{action}失败，HTTP {response.status_code}"
        try:
            payload = response.json()
            if isinstance(payload, dict):
                code = str(payload.get("code") or "")
                message = str(payload.get("message") or message)
        except ValueError:
            pass
        return MainServiceError(response.status_code, code, message)

    def get_task_detail(self, task_id: str) -> ParseTaskDetail:
        """换解析任务详情，GET /internal/parse-tasks/{taskId}。

        入参 task_id: 解析任务标识。
        出参: ParseTaskDetail。
        异常：404（任务不存在/已取消/资料已删）、401、网络失败抛 MainServiceError；
        协议版本不是 1 抛 ParseFailure(UNKNOWN_INTERNAL)，拒绝猜测处理。
        """
        try:
            with self._client() as client:
                response = client.get(
                    f"{self.base_url}/internal/parse-tasks/{task_id}", headers=self._headers()
                )
        except httpx.HTTPError as exc:
            raise MainServiceError(0, "", f"连不上主服务换任务详情：{exc}") from exc
        if not response.is_success:
            raise self._parse_error(response, "换任务详情")
        payload = response.json()
        if not isinstance(payload, dict):
            raise MainServiceError(response.status_code, "", "任务详情不是 JSON 对象")
        # 协议版本先核对，不认识的版本拒绝并报错
        protocol_version = int(payload.get("protocolVersion") or 0)
        if protocol_version != PROTOCOL_VERSION:
            raise ParseFailure(
                "UNKNOWN_INTERNAL",
                f"任务协议版本 {protocol_version} 不受支持，适配层只认版本 {PROTOCOL_VERSION}",
            )
        return ParseTaskDetail(
            protocol_version=protocol_version,
            task_id=str(payload.get("taskId") or task_id),
            document_id=str(payload.get("documentId") or ""),
            document_version=int(payload.get("documentVersion") or 0),
            content_hash=str(payload.get("contentHash") or ""),
            file_name=str(payload.get("fileName") or "unnamed"),
            file_type=str(payload.get("fileType") or ""),
            file_size=int(payload.get("fileSize") or 0),
            tier_ceiling=str(payload.get("tierCeiling") or "standard"),
            download_url=self.absolute_url(str(payload.get("downloadUrl") or "")),
            download_expires_at=str(payload.get("downloadExpiresAt") or ""),
            callback_url=self.absolute_url(str(payload.get("callbackUrl") or "")),
        )

    def report_started(
        self, task_id: str, tier: str, tier_reason: str, mineru_version: str
    ) -> dict[str, object]:
        """报解析开始，POST /internal/parse-tasks/{taskId}/started。

        入参 task_id: 任务标识；tier: 预检选定的实际档位；tier_reason: 选档原因记审计；
        mineru_version: MinerU 版本，原生解析填 savawork-text-native。
        出参: 主服务回执字典（ParseTaskAck）。
        异常：409 表示任务已结束或被新版本替代，调用方应停止本次解析；
        其余失败抛 MainServiceError。
        """
        body = {
            "protocolVersion": PROTOCOL_VERSION,
            "tier": tier,
            "tierReason": tier_reason,
            "mineruVersion": mineru_version,
        }
        try:
            with self._client() as client:
                response = client.post(
                    f"{self.base_url}/internal/parse-tasks/{task_id}/started",
                    json=body,
                    headers=self._headers(),
                )
        except httpx.HTTPError as exc:
            raise MainServiceError(0, "", f"连不上主服务报开始：{exc}") from exc
        if not response.is_success:
            raise self._parse_error(response, "报解析开始")
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def report_result(
        self, callback_url: str, result_body: dict[str, object], max_attempts: int = 3
    ) -> dict[str, object]:
        """回推解析结果，POST 到任务详情给的 callbackUrl，失败退避重试。

        入参 callback_url: 回推地址（绝对地址）；result_body: 契约 ParseTaskResult 字典；
        max_attempts: 最大尝试次数。
        出参: 主服务回执字典，含 accepted/alreadyProcessed/discarded。
        异常：重试用尽抛 MainServiceError，调用方保留本地记录等巡检兜底。
        说明：4xx（401/404/409）重试无意义、立即抛；网络失败与 5xx 才退避重试。
        """
        # 最近一次错误，重试用尽时抛出
        last_error: MainServiceError | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                with self._client() as client:
                    response = client.post(callback_url, json=result_body, headers=self._headers())
            except httpx.HTTPError as exc:
                last_error = MainServiceError(0, "", f"连不上主服务回推结果：{exc}")
            else:
                if response.is_success:
                    payload = response.json()
                    return payload if isinstance(payload, dict) else {}
                last_error = self._parse_error(response, "回推解析结果")
                if 400 <= response.status_code < 500:
                    raise last_error
            # 退避：第 1 次失败等 2 秒、第 2 次等 5 秒，最后一次不等
            if attempt < max_attempts:
                time.sleep(2 if attempt == 1 else 5)
        assert last_error is not None
        raise last_error

    def download_original(
        self,
        detail: ParseTaskDetail,
        destination: Path,
        max_attempts: int = 3,
        refresh_detail: Callable[[], ParseTaskDetail] | None = None,
    ) -> Path:
        """下载原文件到临时目录，支持 Range 断点续传并校验大小与哈希。

        入参 detail: 任务详情（含签名下载地址、期望大小与哈希）；
        destination: 落盘路径；max_attempts: 最大尝试次数；
        refresh_detail: 可选回调，签名地址过期（401/403/404）时重新换任务详情取新地址。
        出参: 下载完成的文件路径。
        异常：重试用尽或校验对不上抛 ParseFailure(DOWNLOAD_FAILED，可重试)。
        """
        destination.parent.mkdir(parents=True, exist_ok=True)
        # 当前下载地址，过期换新后更新
        current_detail = detail
        # 最近一次失败原因
        last_reason = "下载未开始"
        for attempt in range(1, max_attempts + 1):
            try:
                self._download_once(current_detail, destination)
            except _DownloadExpired as exc:
                # 签名地址过期：换新地址再试，换不到就认失败
                last_reason = str(exc)
                if refresh_detail is None or attempt >= max_attempts:
                    break
                try:
                    current_detail = refresh_detail()
                except (MainServiceError, ParseFailure) as refresh_exc:
                    last_reason = f"下载地址过期且换新失败：{refresh_exc}"
                    break
                continue
            except _DownloadTransient as exc:
                # 网络抖动或 5xx：保留已下载部分，下次 Range 续传
                last_reason = str(exc)
                if attempt < max_attempts:
                    time.sleep(1 if attempt == 1 else 3)
                continue
            # 下载完成，校验大小与哈希，防串包与传输损坏
            if self._verify_file(destination, current_detail):
                return destination
            # 校验对不上：删掉重下一次，仍对不上按下载失败可重试回推
            last_reason = "原文件大小或哈希与任务详情对不上"
            destination.unlink(missing_ok=True)
            if attempt >= max_attempts:
                break
        raise ParseFailure("DOWNLOAD_FAILED", f"原文件下载失败：{last_reason}")

    def _download_once(self, detail: ParseTaskDetail, destination: Path) -> None:
        """单次下载尝试，已有部分文件时带 Range 头续传。

        入参 detail: 任务详情；destination: 落盘路径。
        出参：无，文件写到 destination。
        异常：地址过期抛 _DownloadExpired，网络或 5xx 抛 _DownloadTransient。
        """
        # 已下载字节数，续传起点
        existing_size = destination.stat().st_size if destination.is_file() else 0
        # 期望大小已知且已下满，直接返回交上层校验
        if detail.file_size > 0 and existing_size == detail.file_size:
            return
        # 已下超过期望大小说明文件已坏，删掉从头下
        if detail.file_size > 0 and existing_size > detail.file_size:
            destination.unlink(missing_ok=True)
            existing_size = 0
        headers: dict[str, str] = {}
        if existing_size > 0:
            headers["Range"] = f"bytes={existing_size}-"
        try:
            # 下载超时放大：连接与读间隔各 120 秒，总时长由任务超时兜底
            with self._client(timeout_seconds=120.0) as client:
                with client.stream("GET", detail.download_url, headers=headers) as response:
                    if response.status_code in {401, 403, 404}:
                        raise _DownloadExpired(f"签名下载地址已过期或无效，HTTP {response.status_code}")
                    if response.status_code == 416 and existing_size > 0:
                        # 服务器说范围不可满足且本地已有文件：可能已下满，交上层校验
                        return
                    if response.status_code >= 500:
                        raise _DownloadTransient(f"下载原文件失败，HTTP {response.status_code}")
                    if not response.is_success:
                        raise _DownloadTransient(f"下载原文件失败，HTTP {response.status_code}")
                    # 服务器忽略 Range 返回 200 全量时从头写，返回 206 才追加
                    append = existing_size > 0 and response.status_code == 206
                    mode = "ab" if append else "wb"
                    with destination.open(mode) as file_obj:
                        for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                            file_obj.write(chunk)
        except httpx.HTTPError as exc:
            raise _DownloadTransient(f"下载原文件网络失败：{exc}") from exc

    @staticmethod
    def _verify_file(path: Path, detail: ParseTaskDetail) -> bool:
        """校验已下载文件的大小与 SHA-256 哈希。

        入参 path: 文件路径；detail: 任务详情里的期望大小与哈希。
        出参: 大小与哈希都对得上（或详情未给期望值）为 True。
        """
        if not path.is_file():
            return False
        if detail.file_size > 0 and path.stat().st_size != detail.file_size:
            return False
        if detail.content_hash:
            digest = hashlib.sha256()
            with path.open("rb") as file_obj:
                for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest().lower() != detail.content_hash.lower():
                return False
        return True


class _DownloadExpired(RuntimeError):
    """签名下载地址过期或无效，需要换新地址的内部信号。"""


class _DownloadTransient(RuntimeError):
    """下载临时失败，可断点续传重试的内部信号。"""

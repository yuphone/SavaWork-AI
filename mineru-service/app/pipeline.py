# 任务流水线模块：单个解析任务从领任务到回推结果的完整编排
# 流程：换任务详情 -> 下载原文件（续传校验）-> 预检选档（封顶/页数护栏）
# -> 报开始 -> 调 MinerU 本体或原生解析 -> 质检升档 -> 打包结果 -> 回调回推
# 失败统一归类契约十项并回推；回调丢失时本地记录供主服务巡检查询兜底
import logging
import shutil
import time
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path, PurePosixPath

from pypdf import PdfReader

from app.config import Settings
from app.failures import ParseFailure, classify_mineru_error
from app.main_client import PROTOCOL_VERSION, MainServiceClient, MainServiceError, ParseTaskDetail
from app.mineru_client import MineruClient, MineruError
from app.preflight import TIER_ORDER, cap_tier, preflight
from app.result_package import ResultPackage, assess_quality, build_result_package
from app.task_store import TaskRecord, TaskStore, result_package_url
from app.text_native import parse_plain_text

# 模块日志：记任务号、档位、耗时与失败代码，不记密钥与文件内容
logger = logging.getLogger(__name__)

# 知识库上传白名单扩展名：白名单外格式直接 FORMAT_UNSUPPORTED，不进 MinerU
# 与知识库域口径一致（TXT/Word/PPT/PDF/Excel/Markdown）
SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".docx", ".pptx", ".xlsx", ".txt", ".md", ".markdown"}
)
# 纯文本扩展名：适配层原生解析，不进 MinerU（MinerU 4.5.4 不支持 txt）
PLAIN_TEXT_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".markdown"})
# Office Open XML 主部件：缺失说明文件损坏或伪装格式
OOXML_MAIN_PARTS: dict[str, str] = {
    ".docx": "word/document.xml",
    ".pptx": "ppt/presentation.xml",
    ".xlsx": "xl/workbook.xml",
}
# OLE 复合文档魔数：加密的 OOXML 文件是 OLE 容器，普通 OOXML 是 ZIP
OLE_MAGIC: bytes = bytes.fromhex("D0CF11E0A1B11AE1")
# 原生解析器标识，契约 mineruVersion 字段填它
TEXT_NATIVE_VERSION: str = "savawork-text-native"


def effective_ceiling(main_ceiling: str, local_ceiling: str) -> str:
    """算实际档位封顶：管理员封顶、本机封顶、契约上限 standard 三者取最低。

    入参 main_ceiling: 任务详情 tierCeiling；local_ceiling: 本机配置封顶。
    出参: 实际封顶档位（flash/basic/standard）。
    异常：任一封顶不是已知档位抛 ParseFailure(UNKNOWN_INTERNAL)。
    """
    try:
        # 先与契约上限 standard 取低，advanced 只在 demo 指定档位时可用、正式任务不用
        capped = cap_tier(main_ceiling, "standard")
        return cap_tier(capped, local_ceiling)
    except ValueError as exc:
        raise ParseFailure("UNKNOWN_INTERNAL", f"档位封顶配置不合法：{exc}") from exc


def task_timeout_seconds(settings: Settings, page_count: int) -> int:
    """算单任务解析等待上限：按下限与每页预留动态放大、封顶 2 小时。

    入参 settings: 配置；page_count: 预检页数，无分页为 0。
    出参: 等待上限秒数。
    """
    dynamic = max(settings.parse_timeout_seconds, page_count * settings.task_timeout_per_page_seconds)
    return min(dynamic, settings.task_timeout_max_seconds)


def check_file_integrity(extension: str, data: bytes) -> None:
    """解析前结构完整性检查，损坏与加密提前归类、不浪费 MinerU 算力。

    入参 extension: 小写扩展名；data: 原文件字节。
    出参：无，检查通过直接返回。
    异常：空文件/结构不合法抛 FILE_CORRUPTED，加密抛 FILE_ENCRYPTED。
    说明：信号全部是确定性文件结构信号；查不出的损坏由 MinerU 报错再归类。
    """
    if not data:
        raise ParseFailure("FILE_CORRUPTED", "文件为空，无法解析")
    if extension == ".pdf":
        # PDF 头应在文件前 1024 字节内出现
        if b"%PDF-" not in data[:1024]:
            raise ParseFailure("FILE_CORRUPTED", "文件不是合法 PDF，文件头缺失")
        # 带 /Encrypt 不等于需要打开密码：厂商手册常设所有者密码限制复制/打印，
        # 打开密码（用户密码）为空，普通阅读器与 MinerU 都能直接打开，
        # 必须试空密码解密后再定性，不能见 /Encrypt 就判死
        _check_pdf_open_password(data)
        return
    if extension in OOXML_MAIN_PARTS:
        # 加密 OOXML 是 OLE 容器而非 ZIP
        if data.startswith(OLE_MAGIC):
            raise ParseFailure("FILE_ENCRYPTED", "Office 文件已加密，需要打开密码才能解析")
        try:
            archive = zipfile.ZipFile(BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise ParseFailure("FILE_CORRUPTED", "Office 文件结构损坏，无法打开") from exc
        names = {name.lower() for name in archive.namelist()}
        if any("encryptioninfo" in name for name in names):
            raise ParseFailure("FILE_ENCRYPTED", "Office 文件已加密，需要打开密码才能解析")
        if OOXML_MAIN_PARTS[extension] not in names:
            raise ParseFailure("FILE_CORRUPTED", "Office 文件缺少主体部件，文件已损坏")
        return
    if extension in PLAIN_TEXT_EXTENSIONS:
        # 文本里大量 NUL 字节说明是二进制文件伪装成文本
        if data.count(b"\x00") > max(1, len(data) // 100):
            raise ParseFailure("FILE_CORRUPTED", "文本文件含大量二进制内容，文件已损坏")


def _check_pdf_open_password(data: bytes) -> None:
    """核查 PDF 是否真的需要打开密码。

    入参 data: PDF 文件字节。
    出参：无；无加密、空密码可解、或无法确证时直接返回，继续走 MinerU。
    异常：确证空密码解不开（真设了打开密码）时抛 ParseFailure(FILE_ENCRYPTED)。
    说明：所有者密码加密（限制复制/打印、打开密码为空）空密码解密成功，
    原文件直接送 MinerU 解析，不改写文件；pypdf 读不了或缺 AES 组件
    （AES-256 需 cryptography）无法确证时不误判，放行由 MinerU 尝试，
    MinerU 若报密码错误再由失败归类映射为 FILE_ENCRYPTED。
    """
    # 尾部字典无 /Encrypt 引用：未加密，直接通过
    if b"/Encrypt" not in data:
        return
    try:
        # strict=False 容忍厂商手册常见的交叉引用小毛病，只为读加密字典
        reader = PdfReader(BytesIO(data), strict=False)
        # /Encrypt 只是正文或元数据里的字样、实际未加密：通过
        if not reader.is_encrypted:
            return
        # 试空密码：返回值非零（用户密码或所有者密码命中）说明打开密码为空
        if reader.decrypt(""):
            logger.info("PDF 为所有者密码加密且打开密码为空，按可解析继续送 MinerU")
            return
    except Exception as exc:  # 无法确证不误判，交 MinerU 实测
        logger.warning("PDF 加密状态无法确证（%s），放行由 MinerU 尝试解析", exc)
        return
    # 空密码明确解不开：真设了打开密码，无密码无法解析
    raise ParseFailure("FILE_ENCRYPTED", "PDF 已加密，需要打开密码才能解析")


class ParsePipeline:
    """解析任务流水线，外部依赖全部注入便于单元测试 mock。

    字段说明：
        settings: 适配层配置。
        store: 任务记录存储，巡检应答与结果包落盘靠它。
        main_client: 主服务内部接口客户端。
        mineru_client_factory: 按超时秒数造 MinerU 客户端的工厂函数。
    """

    def __init__(
        self,
        settings: Settings,
        store: TaskStore,
        main_client: MainServiceClient,
        mineru_client_factory: Callable[[int], MineruClient],
    ) -> None:
        """初始化流水线。

        入参见类字段说明。
        出参：无。
        """
        # 配置
        self.settings = settings
        # 任务记录存储
        self.store = store
        # 主服务客户端
        self.main_client = main_client
        # MinerU 客户端工厂
        self.mineru_client_factory = mineru_client_factory

    def process_task(self, task_id: str) -> str:
        """处理一个解析任务，全程不抛异常，结果经回调或本地记录交主服务。

        入参 task_id: 从 Redis 队列领到的任务标识。
        出参: 处理结局字符串：succeeded/failed/discarded/callback_failed，
        队列消费据此确认消息（四种结局都确认，失败重试由主服务重新排队）。
        """
        # 任务开始时间，durationMs 按全程算
        started_at = time.monotonic()
        # 先落 queued 记录，巡检在处理全程都能查到
        record = TaskRecord(task_id=task_id, status="queued")
        self.store.save(record)
        # 任务详情，换不到时为 None、失败回推无从拼 documentId 等核对字段
        detail: ParseTaskDetail | None = None
        # 实际档位，未选档前占位 flash（下载前失败回推的 tier 口径，见 README 约定）
        tier = "flash"
        # 解析器版本，原生解析时换成 savawork-text-native
        parser_version = self.settings.mineru_version
        # 本任务临时目录，结束必清
        task_tmp_dir = self.store.tmp_dir / task_id
        try:
            detail = self._fetch_detail(task_id)
            if detail is None:
                # 任务不存在/已取消/资料已删：丢弃不解析、不回推
                self.store.remove(task_id)
                return "discarded"
            record.document_id = detail.document_id
            record.document_version = detail.document_version
            record.content_hash = detail.content_hash
            record.status = "running"
            self.store.save(record)
            # 下载前先查大小与格式，不合格不浪费带宽
            extension = PurePosixPath(detail.file_name.replace("\\", "/")).suffix.lower()
            if detail.file_size > self.settings.max_file_bytes:
                raise ParseFailure(
                    "FILE_TOO_LARGE",
                    f"文件 {detail.file_size} 字节超过上限 {self.settings.max_file_bytes} 字节",
                )
            if extension not in SUPPORTED_EXTENSIONS:
                raise ParseFailure("FORMAT_UNSUPPORTED", f"不支持的文件格式：{extension or '无扩展名'}")
            # 下载原文件：续传、过期换新地址、大小哈希校验都在客户端里
            task_tmp_dir.mkdir(parents=True, exist_ok=True)
            original_path = task_tmp_dir / f"original{extension}"
            self.main_client.download_original(
                detail,
                original_path,
                max_attempts=self.settings.download_max_attempts,
                refresh_detail=lambda: self.main_client.get_task_detail(task_id),
            )
            data = original_path.read_bytes()
            check_file_integrity(extension, data)
            # 预检选档：建议档位封顶到管理员与本机双封顶
            try:
                pre = preflight(detail.file_name, data)
            except ValueError as exc:
                raise ParseFailure("FORMAT_UNSUPPORTED", str(exc)) from exc
            ceiling = effective_ceiling(detail.tier_ceiling, self.settings.tier_ceiling)
            tier = cap_tier(pre.suggested_tier, ceiling)
            # 页数护栏：模型档超限直接失败提示拆分，不强制降 flash 牺牲质量
            page_count = int(pre.signals.get("page_count", 0))
            if tier != "flash" and page_count > self.settings.max_model_pages:
                raise ParseFailure(
                    "PAGE_LIMIT_EXCEEDED",
                    f"这份文件 {page_count} 页，{tier} 档在本机上限 {self.settings.max_model_pages} 页，"
                    "请拆分文件或换更高规格机器再解析",
                )
            # 无分页格式页数兜底：PPT 按幻灯片数，Excel 与文本为 0
            fallback_pages = page_count or int(pre.signals.get("slide_count", 0))
            is_plain_text = extension in PLAIN_TEXT_EXTENSIONS
            if is_plain_text:
                tier = "flash"
                parser_version = TEXT_NATIVE_VERSION
            record.tier = tier
            self.store.save(record)
            # 报开始：409 说明任务被新版本替代，停止并丢弃
            tier_reason = f"{pre.document_kind}；" + "；".join(pre.reasons)
            try:
                self.main_client.report_started(task_id, tier, tier_reason, parser_version)
            except MainServiceError as exc:
                if exc.status_code == 409:
                    self.store.remove(task_id)
                    return "discarded"
                raise ParseFailure("UNKNOWN_INTERNAL", f"向主服务报解析开始失败：{exc.message}") from exc
            # 执行解析，质检不过升一档重解析一次
            package, tier, parser_version = self._parse_with_quality_upgrade(
                detail=detail,
                data=data,
                tier=tier,
                ceiling=ceiling,
                is_plain_text=is_plain_text,
                fallback_pages=fallback_pages,
            )
            record.tier = tier
            # 结果包落盘并落记录，先于回调：回调丢失巡检也能查到并换新地址
            package_path = self.store.results_dir / task_id / "result.zip"
            package_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_package = package_path.with_suffix(".zip.tmp")
            tmp_package.write_bytes(package.zip_bytes)
            tmp_package.replace(package_path)
            record.status = "succeeded"
            record.duration_ms = int((time.monotonic() - started_at) * 1000)
            record.result_package_path = str(package_path)
            record.result_manifest = package.manifest
            self.store.save(record)
            # 回调回推：带短期下载地址与清单，主服务自取校验后落库
            url, expires_at = result_package_url(
                self.settings.public_base_url,
                self.settings.parse_service_key,
                task_id,
                self.settings.result_package_ttl_seconds,
            )
            body: dict[str, object] = {
                "protocolVersion": PROTOCOL_VERSION,
                "documentId": detail.document_id,
                "documentVersion": detail.document_version,
                "contentHash": detail.content_hash,
                "status": "succeeded",
                "tier": tier,
                "mineruVersion": parser_version,
                "pageCount": package.page_count,
                "elementCount": package.element_count,
                "durationMs": record.duration_ms,
                "resultPackageUrl": url,
                "resultPackageExpiresAt": expires_at,
                "resultManifest": package.manifest,
            }
            return self._callback(task_id, detail, body, record)
        except ParseFailure as failure:
            return self._fail(task_id, detail, record, tier, parser_version, started_at, failure)
        except Exception as exc:  # 兜底：任何未预见错误归 UNKNOWN_INTERNAL 可重试，不静默丢任务
            logger.exception("解析任务 %s 未预见错误", task_id)
            failure = ParseFailure("UNKNOWN_INTERNAL", f"适配层内部错误：{exc}")
            return self._fail(task_id, detail, record, tier, parser_version, started_at, failure)
        finally:
            # 临时原文件必清，结果包保留到保留期过期
            shutil.rmtree(task_tmp_dir, ignore_errors=True)

    def _fetch_detail(self, task_id: str) -> ParseTaskDetail | None:
        """换任务详情并处理换不到的情形。

        入参 task_id: 任务标识。
        出参: ParseTaskDetail；404 时返回 None 表示丢弃。
        异常：401 或网络/5xx 转 ParseFailure，调用方落失败记录等巡检回收。
        """
        try:
            return self.main_client.get_task_detail(task_id)
        except MainServiceError as exc:
            if exc.status_code == 404:
                logger.info("解析任务 %s 详情 404，丢弃", task_id)
                return None
            if exc.status_code == 401:
                raise ParseFailure(
                    "UNKNOWN_INTERNAL", "内部共享密钥校验失败，请核对两端 X-Parse-Service-Key 配置"
                ) from exc
            raise ParseFailure("DOWNLOAD_FAILED", f"换任务详情失败：{exc.message}") from exc

    def _parse_once(
        self,
        detail: ParseTaskDetail,
        data: bytes,
        tier: str,
        is_plain_text: bool,
        fallback_pages: int,
        timeout_seconds: int,
    ) -> tuple[ResultPackage, str]:
        """按指定档位解析一次并打包。

        入参 detail: 任务详情；data: 原文件字节；tier: 本次档位；
        is_plain_text: 是否原生文本解析；fallback_pages: 页数兜底；
        timeout_seconds: 本次等待上限秒数。
        出参: 二元组，第一项 ResultPackage，第二项解析器版本。
        异常：失败抛 ParseFailure，代码已归类契约十项。
        """
        if is_plain_text:
            outcome = parse_plain_text(detail.file_name, data)
            package = build_result_package(
                outcome.result_zip, detail.file_name, TEXT_NATIVE_VERSION, fallback_pages
            )
            return package, TEXT_NATIVE_VERSION
        client = self.mineru_client_factory(timeout_seconds)
        try:
            outcome = client.parse_file(detail.file_name, data, tier)
        except MineruError as exc:
            raise ParseFailure(classify_mineru_error(exc.code, exc.message), exc.message) from exc
        if outcome.status != "completed":
            code = classify_mineru_error(outcome.error_code, outcome.error_message)
            raise ParseFailure(code, outcome.error_message or f"MinerU 解析未成功，状态 {outcome.status}")
        parser_version = outcome.parser_version or self.settings.mineru_version
        package = build_result_package(outcome.result_zip, detail.file_name, parser_version, fallback_pages)
        return package, parser_version

    def _parse_with_quality_upgrade(
        self,
        detail: ParseTaskDetail,
        data: bytes,
        tier: str,
        ceiling: str,
        is_plain_text: bool,
        fallback_pages: int,
    ) -> tuple[ResultPackage, str, str]:
        """解析并做质量检查，不合格且未到封顶时升一档重解析一次。

        入参 detail: 任务详情；data: 原文件字节；tier: 首选档位；ceiling: 实际封顶；
        is_plain_text: 是否原生文本；fallback_pages: 页数兜底。
        出参: 三元组，结果包、实际档位、解析器版本。
        说明：升档重解析失败时保留首轮结果交付，不因升档失败丢掉已有结果；
        正文为空且升无可升时按 UNKNOWN_INTERNAL 失败可重试。
        """
        timeout_seconds = task_timeout_seconds(self.settings, fallback_pages)
        package, parser_version = self._parse_once(
            detail, data, tier, is_plain_text, fallback_pages, timeout_seconds
        )
        qualified, reason = assess_quality(package.markdown, package.page_count)
        if qualified or is_plain_text:
            if not package.markdown.strip():
                raise ParseFailure("UNKNOWN_INTERNAL", "解析结果正文为空")
            return package, tier, parser_version
        # 质检不过：算升档目标，未到封顶才升
        tier_index = TIER_ORDER.index(tier)
        ceiling_index = TIER_ORDER.index(ceiling)
        if tier_index >= ceiling_index:
            if not package.markdown.strip():
                raise ParseFailure("UNKNOWN_INTERNAL", f"解析结果正文为空（{reason}），已到档位封顶 {ceiling}")
            logger.warning("任务 %s 质检不过但已到封顶 %s：%s，按现有结果交付", detail.task_id, ceiling, reason)
            return package, tier, parser_version
        upgraded_tier = TIER_ORDER[tier_index + 1]
        # 升档后页数护栏复查，超限保留首轮结果不硬跑
        if fallback_pages > self.settings.max_model_pages:
            logger.warning("任务 %s 质检不过但升档超页数护栏，保留 %s 档结果", detail.task_id, tier)
            return package, tier, parser_version
        logger.info("任务 %s 质检不过（%s），由 %s 升 %s 重解析", detail.task_id, reason, tier, upgraded_tier)
        try:
            upgraded_package, upgraded_version = self._parse_once(
                detail, data, upgraded_tier, is_plain_text, fallback_pages, timeout_seconds
            )
        except ParseFailure as exc:
            logger.warning("任务 %s 升档重解析失败（%s），保留首轮结果", detail.task_id, exc.message)
            return package, tier, parser_version
        if not upgraded_package.markdown.strip():
            raise ParseFailure("UNKNOWN_INTERNAL", "升档重解析后正文仍为空")
        return upgraded_package, upgraded_tier, upgraded_version

    def _callback(
        self,
        task_id: str,
        detail: ParseTaskDetail,
        body: dict[str, object],
        record: TaskRecord,
    ) -> str:
        """回调主服务并处理回执。

        入参 task_id: 任务标识；detail: 任务详情（取 callbackUrl）；
        body: 回推结果字典；record: 本地任务记录。
        出参: succeeded/failed（回执 accepted）或 callback_failed（回调没送达、靠巡检）。
        说明：回执 discarded 说明资料已删或被新版本替代，清理本地记录与结果包。
        """
        try:
            ack = self.main_client.report_result(
                detail.callback_url, body, max_attempts=self.settings.callback_max_attempts
            )
        except MainServiceError as exc:
            # 回调没送达：本地记录保留，主服务巡检查询同一结果入库
            logger.warning("任务 %s 回调失败（%s），等主服务巡检查询", task_id, exc.message)
            self.store.last_failure_reason = f"回调主服务失败：{exc.message}"
            return "callback_failed"
        if ack.get("discarded"):
            logger.info("任务 %s 结果被主服务丢弃：%s", task_id, ack.get("reason", ""))
            self.store.remove(task_id)
            return "discarded"
        return str(body.get("status") or "succeeded")

    def _fail(
        self,
        task_id: str,
        detail: ParseTaskDetail | None,
        record: TaskRecord,
        tier: str,
        parser_version: str,
        started_at: float,
        failure: ParseFailure,
    ) -> str:
        """落失败记录并回推失败结果。

        入参 task_id: 任务标识；detail: 任务详情，换不到时为 None（无从回推、靠巡检）；
        record: 本地任务记录；tier: 实际或占位档位；parser_version: 解析器版本；
        started_at: 任务开始单调时间；failure: 已归类失败。
        出参: failed 或 callback_failed。
        """
        record.status = "failed"
        record.tier = tier
        record.failure_code = failure.code
        record.failure_reason = failure.message
        record.duration_ms = int((time.monotonic() - started_at) * 1000)
        self.store.save(record)
        logger.warning("任务 %s 解析失败 %s：%s", task_id, failure.code, failure.message)
        if detail is None:
            return "failed"
        body: dict[str, object] = {
            "protocolVersion": PROTOCOL_VERSION,
            "documentId": detail.document_id,
            "documentVersion": detail.document_version,
            "contentHash": detail.content_hash,
            "status": "failed",
            "tier": tier,
            "mineruVersion": parser_version,
            "durationMs": record.duration_ms,
            "failureCode": failure.code,
            "failureReason": failure.message,
            "retryable": failure.retryable,
        }
        outcome = self._callback(task_id, detail, body, record)
        return "failed" if outcome == "failed" else outcome

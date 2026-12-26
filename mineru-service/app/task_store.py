# 任务记录模块：适配层本地保存每个解析任务的状态与结果包位置，供巡检查询应答
# 主服务数据库仍是任务状态唯一事实源；本地记录只为回调丢失时巡检能查到结果、
# 结果包地址过期能换新地址，保留期过后清理。记录落盘，进程重启不丢巡检应答
import hashlib
import hmac
import json
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# 任务状态集合，与内部契约 ParseServiceTask.status 枚举一致
TASK_STATUSES: frozenset[str] = frozenset({"queued", "running", "succeeded", "failed"})


@dataclass
class TaskRecord:
    """单个解析任务在适配层侧的记录。

    字段说明：
        task_id: 解析任务标识，与主服务 ingestion_tasks.id 一致。
        status: queued 排队、running 解析中、succeeded 成功、failed 失败。
        tier: 实际解析档位，开始后有。
        duration_ms: 解析耗时毫秒，结束后有。
        failure_code: 失败代码，failed 时有，口径同契约十项。
        failure_reason: 失败原因，failed 时有。
        result_package_path: 结果包 ZIP 本地路径，succeeded 时有。
        result_manifest: 结果包清单（fileName/size/sha256），succeeded 时有。
        document_id: 资料标识，回推核对与排查用。
        document_version: 资料版本号。
        content_hash: 原文件内容哈希。
        created_at: 记录创建 Unix 时间戳秒。
        updated_at: 记录最近更新 Unix 时间戳秒，保留期清理按它算。
    """

    # 解析任务标识
    task_id: str
    # 任务状态
    status: str = "queued"
    # 实际解析档位
    tier: str = ""
    # 解析耗时毫秒，未结束为 0
    duration_ms: int = 0
    # 失败代码
    failure_code: str = ""
    # 失败原因
    failure_reason: str = ""
    # 结果包本地路径
    result_package_path: str = ""
    # 结果包清单
    result_manifest: list[dict[str, object]] = field(default_factory=list)
    # 资料标识
    document_id: str = ""
    # 资料版本号
    document_version: int = 0
    # 原文件内容哈希
    content_hash: str = ""
    # 创建时间戳
    created_at: float = field(default_factory=time.time)
    # 更新时间戳
    updated_at: float = field(default_factory=time.time)


class TaskStore:
    """任务记录存储：内存表加磁盘 JSON，线程安全。

    字段说明：
        work_dir: 工作目录，任务记录放 work_dir/tasks、结果包放 work_dir/results。
        records: task_id 到 TaskRecord 的内存表。
        lock: 保护内存表与落盘的互斥锁。
        last_failure_reason: 最近一次失败原因，健康检查回报。
    """

    def __init__(self, work_dir: Path) -> None:
        """初始化并加载磁盘上未过期的任务记录。

        入参 work_dir: 工作目录，不存在自动创建。
        出参：无。
        """
        # 工作目录
        self.work_dir = work_dir
        # 任务记录目录
        self.tasks_dir = work_dir / "tasks"
        # 结果包目录
        self.results_dir = work_dir / "results"
        # 临时原文件目录
        self.tmp_dir = work_dir / "tmp"
        for directory in (self.tasks_dir, self.results_dir, self.tmp_dir):
            directory.mkdir(parents=True, exist_ok=True)
        # 内存任务表
        self.records: dict[str, TaskRecord] = {}
        # 互斥锁
        self.lock = threading.Lock()
        # 最近失败原因
        self.last_failure_reason: str = ""
        self._load_from_disk()

    def _record_path(self, task_id: str) -> Path:
        """算任务记录文件路径，task_id 先做安全校验防路径穿越。

        入参 task_id: 解析任务标识。
        出参: 记录 JSON 路径；task_id 含路径分隔符等非法字符抛 ValueError。
        """
        if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
            raise ValueError(f"非法任务标识：{task_id}")
        return self.tasks_dir / f"{task_id}.json"

    def _load_from_disk(self) -> None:
        """启动时把磁盘任务记录读回内存，坏文件跳过不拖垮启动。

        入参：无。
        出参：无。
        """
        for path in self.tasks_dir.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                record = TaskRecord(**payload)
            except (ValueError, TypeError, OSError):
                continue
            # 重启后仍在 running 的任务实际已中断：标 failed 可重试，
            # 主服务巡检查到后按重试规则重新排队，不让资料卡死
            if record.status in {"queued", "running"}:
                record.status = "failed"
                record.failure_code = "UNKNOWN_INTERNAL"
                record.failure_reason = "解析服务重启，任务中断，请重试"
                record.updated_at = time.time()
            self.records[record.task_id] = record

    def save(self, record: TaskRecord) -> None:
        """保存任务记录到内存并原子落盘。

        入参 record: 任务记录。
        出参：无。
        """
        record.updated_at = time.time()
        with self.lock:
            self.records[record.task_id] = record
            if record.status == "failed" and record.failure_reason:
                self.last_failure_reason = record.failure_reason
            # 先写临时文件再改名，防写一半进程被杀留下坏 JSON
            path = self._record_path(record.task_id)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(asdict(record), ensure_ascii=False), encoding="utf-8")
            tmp_path.replace(path)

    def get(self, task_id: str) -> TaskRecord | None:
        """按任务号查记录。

        入参 task_id: 解析任务标识。
        出参: TaskRecord 或 None（未领到或已清理，巡检据此返回 404）。
        """
        with self.lock:
            return self.records.get(task_id)

    def remove(self, task_id: str) -> None:
        """删除任务记录与结果包（结果被主服务丢弃或保留期过期时）。

        入参 task_id: 解析任务标识。
        出参：无。
        """
        with self.lock:
            record = self.records.pop(task_id, None)
        # 删记录文件与结果包文件，删不掉不抛错、等下轮清理
        try:
            self._record_path(task_id).unlink(missing_ok=True)
        except (ValueError, OSError):
            pass
        if record is not None and record.result_package_path:
            try:
                Path(record.result_package_path).unlink(missing_ok=True)
            except OSError:
                pass

    def running_count(self) -> int:
        """统计正在解析的任务数，健康检查回报。

        入参：无。
        出参: status 为 running 的记录数。
        """
        with self.lock:
            return sum(1 for record in self.records.values() if record.status == "running")

    def cleanup_expired(self, retention_seconds: int, now: float | None = None) -> int:
        """清理保留期过期的任务记录、结果包与临时目录。

        入参 retention_seconds: 保留秒数；now: 当前时间戳，测试可注入，缺省取系统时间。
        出参: 清理掉的任务记录数。
        """
        # 当前时间戳
        current = now if now is not None else time.time()
        # 过期任务号列表，先收集再逐个删，避免边遍历边改表
        with self.lock:
            expired = [
                task_id
                for task_id, record in self.records.items()
                if record.status in {"succeeded", "failed"}
                and current - record.updated_at > retention_seconds
            ]
        for task_id in expired:
            self.remove(task_id)
        # 临时目录里超过保留期的残留一并清（进程被杀时 finally 没跑到的）
        for child in self.tmp_dir.iterdir() if self.tmp_dir.is_dir() else []:
            try:
                if current - child.stat().st_mtime > retention_seconds:
                    if child.is_dir():
                        for inner in child.rglob("*"):
                            if inner.is_file():
                                inner.unlink(missing_ok=True)
                        child.rmdir()
                    else:
                        child.unlink(missing_ok=True)
            except OSError:
                continue
        return len(expired)


def sign_result_package(secret: str, task_id: str, expires_at: int) -> str:
    """给结果包下载地址签名，HMAC-SHA256，密钥不出适配层。

    入参 secret: 内部共享密钥；task_id: 任务标识；expires_at: 过期 Unix 时间戳秒。
    出参: 十六进制签名串。
    """
    message = f"{task_id}.{expires_at}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_result_package_token(secret: str, task_id: str, expires_at: int, token: str) -> bool:
    """校验结果包下载签名与有效期。

    入参 secret: 内部共享密钥；task_id: 任务标识；expires_at: 过期时间戳秒；token: 待校验签名。
    出参: 签名正确且未过期为 True。
    """
    if not secret or not token or expires_at < int(time.time()):
        return False
    expected = sign_result_package(secret, task_id, expires_at)
    return hmac.compare_digest(expected, token)


def result_package_url(
    public_base_url: str, secret: str, task_id: str, ttl_seconds: int
) -> tuple[str, str]:
    """生成结果包短期下载地址与过期时间。

    入参 public_base_url: 适配层对外基地址；secret: 共享密钥；task_id: 任务标识；
    ttl_seconds: 地址有效期秒数，默认 1800。
    出参: 二元组，第一项完整下载地址，第二项 ISO 8601 带时区过期时间。
    说明：下载端点 GET /tasks/{taskId}/result-package 支持 Range 断点续传，
    地址过期经巡检 GET /tasks/{taskId} 重新换取（每次巡检都发新地址）。
    """
    # 过期时间戳与签名
    expires_at = int(time.time()) + ttl_seconds
    token = sign_result_package(secret, task_id, expires_at)
    url = f"{public_base_url.rstrip('/')}/tasks/{task_id}/result-package?expires={expires_at}&token={token}"
    expires_iso = datetime.fromtimestamp(expires_at, tz=timezone.utc).isoformat()
    return url, expires_iso

# 队列消费模块：从 Redis 解析队列领任务、限并发执行、处理完确认
# 队列约定（与主服务共同遵守，写在 README）：队列名 savawork:parse:queue，
# 主服务 LPUSH 推入，消息推荐 JSON {"taskId": "...", "protocolVersion": 1}，
# 适配层同时兼容裸 taskId 字符串；队列只放任务号、不放文件本体
# 可靠性：BRPOPLPUSH 把消息原子移到处理中队列 savawork:parse:queue:processing，
# 处理完 LREM 确认；进程崩溃时消息留在处理中队列不丢，
# 主服务巡检超时后重新排队（回推幂等，重复解析不会重复入库）
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from app.config import Settings
from app.pipeline import ParsePipeline
from app.task_store import TaskStore

# 模块日志：记领任务、确认与队列连接状态，不记密钥
logger = logging.getLogger(__name__)

# taskId 合法字符：不透明标识只允许字母数字与下划线连字符，防路径穿越与注入
TASK_ID_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def parse_queue_message(raw: object) -> str | None:
    """解析队列消息取出 taskId。

    入参 raw: Redis 取出的消息，str 或 bytes。
    出参: taskId；消息格式不合法返回 None（毒消息直接确认丢弃并记日志）。
    兼容两种格式：JSON 对象取 taskId（或 task_id），裸字符串即 taskId 本身。
    """
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    else:
        text = str(raw)
    text = text.strip()
    if not text:
        return None
    task_id = text
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        task_id = str(payload.get("taskId") or payload.get("task_id") or "")
    return task_id if TASK_ID_PATTERN.match(task_id) else None


class RedisLike(Protocol):
    """队列消费用到的 Redis 客户端最小接口，测试用假实现注入。

    方法说明：
        brpoplpush: 阻塞把队尾消息移到处理中队列，超时返回 None。
        lrem: 从处理中队列移除一条已确认消息。
        llen: 查队列积压数，健康检查用。
        ping: 连通性检查。
    """

    def brpoplpush(self, src: str, dst: str, timeout: int = 0) -> object:
        """阻塞移动一条消息，入参 src 源队列、dst 目标队列、timeout 秒，出参消息或 None。"""
        ...

    def lrem(self, name: str, count: int, value: object) -> int:
        """移除消息，入参 name 队列名、count 数量、value 消息，出参实际移除数。"""
        ...

    def llen(self, name: str) -> int:
        """查队列长度，入参 name 队列名，出参积压数。"""
        ...

    def ping(self) -> bool:
        """连通检查，入参无，出参 True 表示通。"""
        ...


def create_redis_client(redis_url: str) -> RedisLike:
    """按配置创建 Redis 客户端。

    入参 redis_url: 连接地址，可带密码，如 redis://:密码@127.0.0.1:6379/0。
    出参: redis 客户端（decode_responses 开启，消息直接是字符串）。
    说明：redis 包延迟导入，demo 模式不装队列依赖也能跑页面；
    客户端版本锁定 redis==5.2.1，兼容开发机 Redis 服务端 6.0.16
    （redis-py 6+ 只支持服务端 7.2+，升级服务端时再评估升客户端）。
    """
    import redis

    return redis.Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        # 阻塞取消息最长等 5 秒，socket 超时须大于它，否则误报断连
        socket_timeout=30,
        health_check_interval=30,
    )


class QueueWorker:
    """Redis 队列消费器：后台线程领任务，线程池限并发执行。

    字段说明：
        settings: 适配层配置（队列名、并发上限、保留期）。
        pipeline: 单任务流水线。
        store: 任务记录存储（清理过期记录用）。
        redis_client: Redis 客户端，正式由 create_redis_client 造、测试注入假实现。
        processing_queue: 处理中队列名，源队列名加 :processing 后缀。
        stop_event: 停止信号，进程退出时置位。
        thread: 领任务后台线程。
        executor: 执行解析的线程池，并发等于 worker_concurrency。
        slots: 并发信号量，满了先不领新任务、消息留在队列里排队。
    """

    def __init__(
        self,
        settings: Settings,
        pipeline: ParsePipeline,
        store: TaskStore,
        redis_client: RedisLike,
    ) -> None:
        """初始化消费器。

        入参见类字段说明。
        出参：无。
        """
        # 配置
        self.settings = settings
        # 单任务流水线
        self.pipeline = pipeline
        # 任务记录存储
        self.store = store
        # Redis 客户端
        self.redis_client = redis_client
        # 处理中队列名
        self.processing_queue = f"{settings.parse_queue}:processing"
        # 停止信号
        self.stop_event = threading.Event()
        # 领任务线程，start 时创建
        self.thread: threading.Thread | None = None
        # 执行线程池
        self.executor = ThreadPoolExecutor(
            max_workers=settings.worker_concurrency, thread_name_prefix="parse-worker"
        )
        # 并发信号量
        self.slots = threading.Semaphore(settings.worker_concurrency)

    def start(self) -> None:
        """启动后台领任务线程。

        入参：无。
        出参：无。
        """
        self.thread = threading.Thread(target=self._consume_loop, name="parse-queue-consumer", daemon=True)
        self.thread.start()
        logger.info(
            "队列消费已启动：队列 %s，并发 %d", self.settings.parse_queue, self.settings.worker_concurrency
        )

    def stop(self) -> None:
        """停止领新任务并等正在执行的任务收尾。

        入参：无。
        出参：无。
        """
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=10)
        self.executor.shutdown(wait=True)

    def queue_depth(self) -> int:
        """查队列积压任务数，健康检查回报。

        入参：无。
        出参: 积压数；Redis 连不上抛异常由调用方转不健康原因。
        """
        return int(self.redis_client.llen(self.settings.parse_queue))

    def redis_ok(self) -> bool:
        """查 Redis 连通性，健康检查回报。

        入参：无。
        出参: 通为 True。
        """
        try:
            return bool(self.redis_client.ping())
        except Exception:
            return False

    def _consume_loop(self) -> None:
        """领任务主循环：有空位才领，领到交线程池，Redis 断连退避重连。

        入参：无。
        出参：无，stop_event 置位后退出。
        """
        # 断连退避秒数，连续失败翻倍封顶 30 秒
        backoff_seconds = 1
        # 上次清理过期记录的时间戳，每小时清一次
        last_cleanup_at = 0.0

        while not self.stop_event.is_set():
            # 先抢并发空位，抢不到说明在忙、消息留队列排队
            if not self.slots.acquire(timeout=1):
                continue
            try:
                raw_message = self.redis_client.brpoplpush(
                    self.settings.parse_queue, self.processing_queue, timeout=2
                )
            except Exception as exc:
                # Redis 断连：释放空位、退避后重试，任务不丢（还在队列里）
                self.slots.release()
                logger.warning("队列连接失败（%s），%d 秒后重试", exc, backoff_seconds)
                self.stop_event.wait(backoff_seconds)
                backoff_seconds = min(backoff_seconds * 2, 30)
                continue
            backoff_seconds = 1
            if raw_message is None:
                # 队列空：释放空位，顺带每小时清理过期记录与结果包
                self.slots.release()
                if time.time() - last_cleanup_at > 3600:
                    last_cleanup_at = time.time()
                    removed = self.store.cleanup_expired(self.settings.result_retention_seconds)
                    if removed:
                        logger.info("清理过期任务记录 %d 条", removed)
                continue
            # 领到消息交线程池执行，空位由执行完的回调释放
            self.executor.submit(self._handle_message, raw_message)

    def _handle_message(self, raw_message: object) -> None:
        """处理一条队列消息并确认。

        入参 raw_message: Redis 原始消息。
        出参：无。
        说明：无论成功、失败、丢弃还是毒消息都确认移除——失败重试由主服务
        按 retryable 重新排队，适配层不自己无限重试同一条消息。
        """
        try:
            task_id = parse_queue_message(raw_message)
            if task_id is None:
                logger.warning("队列毒消息已丢弃：%r", raw_message)
                self.store.last_failure_reason = "队列消息格式不合法，已丢弃"
                return
            outcome = self.pipeline.process_task(task_id)
            logger.info("任务 %s 处理结局：%s", task_id, outcome)
        except Exception:
            # 流水线本身不抛异常，这里兜底防线程池任务静默死亡
            logger.exception("队列消息处理未预见错误：%r", raw_message)
        finally:
            try:
                self.redis_client.lrem(self.processing_queue, 1, raw_message)
            except Exception as exc:
                logger.warning("确认队列消息失败（%s），消息留在处理中队列等巡检回收", exc)
            self.slots.release()

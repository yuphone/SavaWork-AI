# 队列消费测试：消息格式兼容、可靠队列确认、毒消息丢弃、消费循环
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.config import Settings
from app.task_store import TaskStore
from app.worker import QueueWorker, parse_queue_message


class FakeRedis:
    """Redis 假实现，只实现消费用到的四个命令。"""

    def __init__(self, messages: list[str] | None = None) -> None:
        """初始化。

        入参 messages: 预置队列消息列表，队尾在列表末尾。
        出参：无。
        """
        # 队列存储：队列名到消息列表
        self.queues: dict[str, list[str]] = {"savawork:parse:queue": list(messages or [])}
        # 锁，消费线程与测试线程并发访问
        self.lock = threading.Lock()

    def brpoplpush(self, src: str, dst: str, timeout: int = 0) -> str | None:
        """阻塞移动一条消息，假实现最多等 timeout 秒轮询。

        入参 src: 源队列；dst: 处理中队列；timeout: 等待秒数。
        出参: 消息或 None。
        """
        deadline = time.time() + timeout
        while True:
            with self.lock:
                queue = self.queues.setdefault(src, [])
                if queue:
                    message = queue.pop()
                    self.queues.setdefault(dst, []).append(message)
                    return message
            if time.time() >= deadline:
                return None
            time.sleep(0.02)

    def lrem(self, name: str, count: int, value: object) -> int:
        """移除一条消息。

        入参 name: 队列名；count: 数量；value: 消息。
        出参: 实际移除数。
        """
        with self.lock:
            queue = self.queues.get(name, [])
            if value in queue:
                queue.remove(value)  # type: ignore[arg-type]
                return 1
            return 0

    def llen(self, name: str) -> int:
        """查队列长度。

        入参 name: 队列名。
        出参: 积压数。
        """
        with self.lock:
            return len(self.queues.get(name, []))

    def ping(self) -> bool:
        """连通检查。

        入参：无。
        出参: True。
        """
        return True


class FakePipeline:
    """流水线假实现，记录处理过的任务号。"""

    def __init__(self) -> None:
        """初始化。

        入参：无。
        出参：无。
        """
        # 处理过的任务号列表
        self.processed: list[str] = []
        # 处理完成事件，消费循环测试等待用
        self.done = threading.Event()

    def process_task(self, task_id: str) -> str:
        """模拟处理任务。

        入参 task_id: 任务标识。
        出参: succeeded。
        """
        self.processed.append(task_id)
        self.done.set()
        return "succeeded"


class WorkerTest(unittest.TestCase):
    """队列消息与消费行为测试。"""

    def make_worker(self, messages: list[str]) -> tuple[QueueWorker, FakeRedis, FakePipeline]:
        """造消费器与假依赖。

        入参 messages: 预置队列消息。
        出参: 三元组（消费器、假 Redis、假流水线）。
        """
        tmp_dir = Path(tempfile.mkdtemp())
        settings = Settings(work_dir=tmp_dir / "work", worker_concurrency=1)
        store = TaskStore(settings.work_dir)
        fake_redis = FakeRedis(messages)
        fake_pipeline = FakePipeline()
        worker = QueueWorker(settings, fake_pipeline, store, fake_redis)  # type: ignore[arg-type]
        return worker, fake_redis, fake_pipeline

    def test_parse_queue_message_formats(self) -> None:
        """JSON 与裸字符串两种消息格式都认，非法格式返回 None。"""
        self.assertEqual(parse_queue_message('{"taskId": "ing_1", "protocolVersion": 1}'), "ing_1")
        self.assertEqual(parse_queue_message('{"task_id": "ing_2"}'), "ing_2")
        self.assertEqual(parse_queue_message("ing_3"), "ing_3")
        self.assertEqual(parse_queue_message(b"ing_4"), "ing_4")
        self.assertIsNone(parse_queue_message(""))
        self.assertIsNone(parse_queue_message("{不是JSON"))
        self.assertIsNone(parse_queue_message("../etc/passwd"))
        self.assertIsNone(parse_queue_message('{"taskId": "a/b"}'))

    def test_handle_message_acks_processing_queue(self) -> None:
        """处理完消息应从处理中队列确认移除。"""
        worker, fake_redis, fake_pipeline = self.make_worker([])
        message = '{"taskId": "ing_9", "protocolVersion": 1}'
        fake_redis.queues[worker.processing_queue] = [message]
        worker.slots.acquire()
        worker._handle_message(message)
        self.assertEqual(fake_pipeline.processed, ["ing_9"])
        self.assertEqual(fake_redis.llen(worker.processing_queue), 0)

    def test_poison_message_dropped_and_acked(self) -> None:
        """毒消息丢弃并确认，不进流水线、不堵队列。"""
        worker, fake_redis, fake_pipeline = self.make_worker([])
        fake_redis.queues[worker.processing_queue] = ["../毒消息"]
        worker.slots.acquire()
        worker._handle_message("../毒消息")
        self.assertEqual(fake_pipeline.processed, [])
        self.assertEqual(fake_redis.llen(worker.processing_queue), 0)

    def test_consume_loop_processes_queue(self) -> None:
        """消费循环应领任务处理并确认，队列清空。"""
        worker, fake_redis, fake_pipeline = self.make_worker(['{"taskId": "ing_loop"}'])
        worker.start()
        try:
            self.assertTrue(fake_pipeline.done.wait(timeout=5))
        finally:
            worker.stop()
        self.assertEqual(fake_pipeline.processed, ["ing_loop"])
        self.assertEqual(fake_redis.llen("savawork:parse:queue"), 0)
        self.assertEqual(fake_redis.llen(worker.processing_queue), 0)
        self.assertEqual(worker.queue_depth(), 0)


if __name__ == "__main__":
    unittest.main()

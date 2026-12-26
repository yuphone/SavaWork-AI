"""聊天 SSE 事件短期保存与停止信号（chat.events）。

MySQL 保存消息正文、终态和最后事件序号，是恢复事实来源；
Redis 只短期保存事件列表供断线重连按序号补发，并承载停止
信号。Redis 不可用时读写降级为空，生成与终态落库不中断，
重连可凭 MySQL 快照校正。心跳注释行不占事件序号。
"""

# asyncio：Redis 操作超时保护，避免拖住生成
import asyncio
# json：事件字典序列化
import json
# logging：降级日志，只记消息标识不记正文
import logging

# 全局配置读取事件保留秒数
from app.core.config import get_settings
# 全局 Redis 异步客户端
from app.core.redis_client import redis_client

# 本模块日志器
logger = logging.getLogger(__name__)


def _events_key(
    # 回答消息标识
    message_id: str,
) -> str:
    """拼事件列表 Redis 键，入参 message_id，出参键名。"""
    # 键名含消息标识便于过期清理
    return f"chat:events:{message_id}"


def _stop_key(
    # 回答消息标识
    message_id: str,
) -> str:
    """拼停止信号 Redis 键，入参 message_id，出参键名。"""
    # 键名含消息标识
    return f"chat:stop:{message_id}"


def format_sse(
    # 事件字典，含 eventId、messageId、type
    event: dict,
) -> str:
    """把事件字典格式化为 SSE 文本帧。

    入参：event 事件字典。返回值：id、event、data 三行加
    空行的 SSE 帧；data 为单行 JSON，SSE id 与 eventId 一致。
    """
    # 事件序号转字符串
    event_id = str(event.get("eventId") or 0)
    # 事件类型转字符串
    event_type = str(event.get("type") or "delta")
    # 数据 JSON 单行序列化，中文不转义便于调试
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    # 组装 SSE 帧
    return f"id: {event_id}\nevent: {event_type}\ndata: {data}\n\n"


def heartbeat_frame() -> str:
    """生成 SSE 心跳注释帧。

    返回值：注释行加空行，不占事件序号，前端忽略。
    """
    # 注释行以冒号开头
    return ": heartbeat\n\n"


async def publish_event(
    # 回答消息标识
    message_id: str,
    # 事件字典，eventId 已由生成层分配
    event: dict,
) -> None:
    """短期保存一条 SSE 事件供断线重连补发。

    入参：message_id 回答标识、event 事件字典。
    返回值：无。Redis 失败只记日志降级，MySQL 正文与
    最后事件序号仍可恢复终态。
    """
    # 事件列表键
    key = _events_key(message_id)
    # 保留秒数配置
    ttl = max(60, get_settings().chat_event_retention_seconds)
    try:
        # 追加事件并刷新过期时间，超时保护防拖住生成
        await asyncio.wait_for(
            redis_client.rpush(
                key, json.dumps(event, ensure_ascii=False)
            ),
            timeout=2,
        )
        await asyncio.wait_for(redis_client.expire(key, ttl), timeout=2)
    except Exception:
        # 降级：只记标识不记正文
        logger.warning("chat event publish degraded message_id=%s", message_id)


async def read_events(
    # 回答消息标识
    message_id: str,
    # 只返回序号大于该值的事件
    after_event_id: int,
) -> list[dict]:
    """读取序号大于指定值的短期保存事件。

    入参：message_id 回答标识、after_event_id 已收到最大序号。
    返回值：按序号升序事件列表；Redis 不可用或无事件返回空。
    """
    try:
        # 读取全部短期事件，单回答事件量受生成长度约束
        raw_items = await asyncio.wait_for(
            redis_client.lrange(_events_key(message_id), 0, -1),
            timeout=2,
        )
    except Exception:
        # 降级为空，调用方用 MySQL 快照校正
        logger.warning("chat event read degraded message_id=%s", message_id)
        return []
    # 解析后事件列表
    events: list[dict] = []
    # 逐条解析，坏数据跳过不中断重连
    for raw in raw_items or []:
        try:
            # 解析事件 JSON
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            # 坏事件跳过
            continue
        # 只保留字典且序号更大的事件
        if isinstance(parsed, dict) and int(parsed.get("eventId") or 0) > after_event_id:
            events.append(parsed)
    # 按序号升序保证补发顺序
    events.sort(key=lambda item: int(item.get("eventId") or 0))
    # 返回补发事件
    return events


async def request_stop(
    # 回答消息标识
    message_id: str,
) -> None:
    """写入停止信号，生成层轮询感知。

    入参：message_id 回答标识。返回值：无。
    Redis 失败降级，业务层同时落库 stop_requested_at 兜底。
    """
    try:
        # 停止信号保留一小时，覆盖长生成
        await asyncio.wait_for(
            redis_client.set(_stop_key(message_id), "1", ex=3600),
            timeout=2,
        )
    except Exception:
        # 降级靠数据库停止时间兜底
        logger.warning("chat stop signal degraded message_id=%s", message_id)


async def is_stop_requested(
    # 回答消息标识
    message_id: str,
) -> bool:
    """检查停止信号是否存在。

    入参：message_id 回答标识。返回值：已请求停止为 True；
    Redis 不可用返回 False，调用方再查数据库兜底。
    """
    try:
        # 读取停止信号
        value = await asyncio.wait_for(
            redis_client.get(_stop_key(message_id)), timeout=2
        )
    except Exception:
        # 降级返回未停止，数据库检查兜底
        return False
    # 有值即已请求停止
    return value is not None


async def clear_stop(
    # 回答消息标识
    message_id: str,
) -> None:
    """清除停止信号，生成终态后调用。

    入参：message_id 回答标识。返回值：无，失败静默。
    """
    try:
        # 删除停止键
        await asyncio.wait_for(
            redis_client.delete(_stop_key(message_id)), timeout=2
        )
    except Exception:
        # 清理失败靠过期时间回收
        return

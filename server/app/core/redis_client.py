"""Redis 客户端模块。

Redis 承担缓存、限流、验证码与令牌状态、后台任务队列。
本模块提供全局异步客户端与连通性检查。
"""

# redis-py 异步客户端
from redis.asyncio import Redis

# 全局配置单例读取
from app.core.config import get_settings

# 读取配置，取 Redis 连接参数
settings = get_settings()

# 全局异步 Redis 客户端：decode_responses 让返回值直接是字符串
redis_client = Redis(
    # Redis 主机
    host=settings.redis_host,
    # Redis 端口
    port=settings.redis_port,
    # Redis 密码，无密码传 None
    password=settings.redis_password or None,
    # 逻辑库编号
    db=settings.redis_db,
    # 返回值解码为字符串而非字节
    decode_responses=True,
    # 连接超时秒数，避免健康检查长时间挂起
    socket_connect_timeout=3,
)


async def check_redis() -> bool:
    """检查 Redis 连通性，供健康检查接口调用。

    返回值：PING 成功返回 True，任何异常返回 False，不抛错。
    """
    try:
        # 发送 PING，正常返回 True
        return bool(await redis_client.ping())
    except Exception:
        # 连不上或超时算不健康，由健康检查如实报告
        return False

"""数据库连接模块。

MySQL 8.0 为唯一事实来源，SQLAlchemy 异步引擎 + aiomysql 驱动。
全表逻辑删除、来源端标记在各域数据层模型里落实，本模块只管连接池与会话。
"""

# collections.abc.AsyncGenerator：异步会话生成器类型标注
from collections.abc import AsyncGenerator

# SQLAlchemy 异步引擎与会话工厂
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
# SQLAlchemy 声明式基类，各域 models 继承
from sqlalchemy.orm import DeclarativeBase

# 全局配置单例读取
from app.core.config import get_settings

# 读取配置，取 MySQL 连接串
settings = get_settings()

# 异步引擎：连接池大小适配开发机与中小企业规模，pool_pre_ping 防失效连接
engine = create_async_engine(
    # MySQL 异步连接串，来自配置
    settings.mysql_async_url,
    # 连接池常驻连接数
    pool_size=10,
    # 连接池可临时超出的连接数
    max_overflow=20,
    # 取连接前先探活，断开的连接自动重建
    pool_pre_ping=True,
    # 连接回收秒数，避免 MySQL 主动断开空闲连接
    pool_recycle=1800,
)

# 异步会话工厂：业务层通过 get_db_session 拿会话
async_session_factory = async_sessionmaker(
    # 绑定的异步引擎
    bind=engine,
    # 会话类
    class_=AsyncSession,
    # 提交后不使对象过期，异步场景避免懒加载报错
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """所有数据层模型的声明式基类。

    各域 models.py 的表模型继承本类，统一元数据供迁移工具使用。
    """


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖：提供一个异步数据库会话。

    出参：异步生成器，产出 AsyncSession，请求结束自动关闭。
    用法：接口或业务层参数 Depends(get_db_session)。
    """
    # 打开会话，上下文结束自动归还连接池
    async with async_session_factory() as session:
        # 把会话交给调用方使用
        yield session


async def check_mysql() -> bool:
    """检查 MySQL 连通性，供健康检查接口调用。

    返回值：能执行 SELECT 1 返回 True，任何异常返回 False，不抛错。
    """
    # SQLAlchemy 原生 SQL 文本构造
    from sqlalchemy import text

    try:
        # 借一条连接执行最轻量探活查询
        async with engine.connect() as connection:
            # 执行探活语句
            await connection.execute(text("SELECT 1"))
        # 探活成功
        return True
    except Exception:
        # 连不上、超时、认证失败都算不健康，由健康检查如实报告
        return False

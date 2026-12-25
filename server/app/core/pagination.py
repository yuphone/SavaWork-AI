"""分页工具模块。

契约混合分页：普通列表页码分页（page 从 1 开始，
pageSize 可选 10/20/30/50/100 默认 10），聊天历史游标分页（cursor + limit）。
"""

# typing 泛型：分页响应 items 为任意业务对象列表
from typing import Any, Generic, TypeVar

# pydantic 基础模型：分页响应结构定义
from pydantic import BaseModel

# 列表元素类型变量，各域填自己的出参模型
ItemT = TypeVar("ItemT")

# 允许的每页条数集合，契约固定五档
ALLOWED_PAGE_SIZES = (10, 20, 30, 50, 100)
# 默认每页条数
DEFAULT_PAGE_SIZE = 10


def normalize_page_size(
    # 客户端传入的每页条数，可能不在允许集合内
    page_size: int,
) -> int:
    """校验并归一化每页条数。

    入参：page_size 客户端传入值。
    返回值：在允许集合内原样返回，否则返回默认值 10。
    """
    # 只接受契约五档，其余回落默认，避免任意大页拖垮查询
    return page_size if page_size in ALLOWED_PAGE_SIZES else DEFAULT_PAGE_SIZE


class PageResult(BaseModel, Generic[ItemT]):
    """页码分页响应模型。

    字段与契约一致：items 本页数据、total 总条数、page 当前页、pageSize 每页条数。
    """

    # 本页数据列表
    items: list[ItemT]
    # 符合条件的总条数
    total: int
    # 当前页码，从 1 开始
    page: int
    # 每页条数，五档之一
    pageSize: int


class CursorResult(BaseModel, Generic[ItemT]):
    """游标分页响应模型，聊天历史等按时间翻页场景用。

    字段与契约一致：items 本批数据、nextCursor 下一页游标、hasMore 是否还有更多。
    """

    # 本批数据列表
    items: list[ItemT]
    # 下一页游标，无更多时为 None
    nextCursor: str | None = None
    # 是否还有更多数据
    hasMore: bool = False


def page_offset(
    # 页码，从 1 开始
    page: int,
    # 每页条数
    page_size: int,
) -> int:
    """计算页码分页的数据库偏移量。

    入参：page 页码、page_size 每页条数。
    返回值：OFFSET 偏移量，页码小于 1 时按第 1 页处理。
    """
    # 页码下限保护后换算偏移
    return (max(page, 1) - 1) * page_size

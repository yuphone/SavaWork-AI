"""插件域接口层（plugins）。

对应契约 docs/api/paths/plugins.yaml，接口范围：插件市场、添加、启停、个人 MCP 测试、管理员上架下架与清单。
本批骨架仅挂空路由占位，后续按契约逐个填接口：
成功直接返回数据，出错抛 ApiError 走统一 Error，
每请求来源端由中间件记入请求上下文，删除均为逻辑删除。
"""

# FastAPI 路由器
from fastapi import APIRouter

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()

# TODO: 按契约 plugins.yaml 逐个实现接口，路径统一挂在 /api/v1 下

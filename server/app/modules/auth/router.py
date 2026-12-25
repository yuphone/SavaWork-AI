"""账号域接口层（auth）。

对应契约 docs/api/paths/auth.yaml，接口范围：初始化管理员、验证码、注册、登录、刷新、退出、重置密码、个人信息、改密码、头像、设备、注销。
本批骨架仅挂空路由占位，后续按契约逐个填接口：
成功直接返回数据，出错抛 ApiError 走统一 Error，
每请求来源端由中间件记入请求上下文，删除均为逻辑删除。
"""

# FastAPI 路由器
from fastapi import APIRouter

# 本域路由器，前缀与标签在 main 挂载时统一指定
router = APIRouter()

# TODO: 按契约 auth.yaml 逐个实现接口，路径统一挂在 /api/v1 下

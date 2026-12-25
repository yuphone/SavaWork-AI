"""通知流式域数据层（notifications）。

本域 MySQL 表模型定义处，继承 app.core.database.Base。
全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC 存储，
ID 字符串不透明。骨架阶段占位，建表时逐表补字段注释。
"""

# 声明式基类，各表模型继承
from app.core.database import Base  # noqa: F401  骨架占位引用，建表时使用

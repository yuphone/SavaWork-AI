"""通知域数据层（notifications）。

通知表模型 Notification 的唯一定义处，对应 docs/sql/001_init.sql
notifications 表（增量 010_notifications.sql 只补索引与类型注释，
不加列）。此前模型暂放在 permissions/models.py，本次迁回通知域；
permissions/models.py 改为 import 复用本模型，不重复映射同一张表。
全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC 存储
（naive datetime，库表 datetime(3)），ID 字符串不透明。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import DateTime, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class Notification(Base):
    """通知表模型，对应 notifications 表：站内通知服务端保存。

    离线错过回来也能看，在线经 SSE 推送并更新未读角标；
    已读状态以 read_at 为准全端同步，删除只打 deleted_at 逻辑删除。
    契约字段映射：content 出参为 body，related_type/related_id
    出参为 targetType/targetId，read 出参由 read_at 是否为空算出。
    """

    # 数据库表名
    __tablename__ = "notifications"

    # 主键，不透明字符串 ID，not_ 加 32 位十六进制，总长 36
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 接收用户 ID，关联 users.id，列表与角标只查本人
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 通知类型：access_request 新权限申请（给管理员）、
    # access_approved 申请已批准、access_rejected 申请已驳回、
    # grant_expired 授权到期、grant_revoked 授权被撤销、
    # automation_done 定时任务完成、automation_failed 定时任务失败、
    # task_done 任务会话完成、task_failed 任务会话失败、
    # low_score_review 低分回答待复盘（给管理员）、
    # plugin_disabled 插件被管理员停用、system 系统通知；
    # 枚举与契约 notifications.yaml 一致，业务层写入前校验
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    # 通知标题，一句话说清发生了什么，最长 300 字与库表一致
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    # 通知正文补充说明，可为空，出参字段名 body
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 跳转目标类型，如 access_request 申请、access_grant 授权、
    # conversation 会话、message 回答，可为空，出参 targetType
    related_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 跳转目标标识，点开通知定位对应页面，可为空，出参 targetId
    related_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 已读时间，UTC，NULL 未读，非空已读且保留首次已读时刻
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC，通知产生时刻，列表倒序与 SSE 补推游标依据
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC，标记已读与删除时刷新
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除列表与角标均不再出现
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile，后台巡检产生时记 desktop
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

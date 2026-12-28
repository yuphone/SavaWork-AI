"""自动化域数据层（automation）。

表模型与 docs/sql/001_init.sql 加增量 012_automation.sql
一一对应：automations 定时任务、automation_runs 执行记录。
全表逻辑删除（deleted_at 标记）、来源端标记、时间 UTC
存储（naive datetime，库表 datetime(3)），ID 字符串不透明。
排期时刻按 Asia/Shanghai 解释，next_run_at 存 UTC；
frequency 含 interval 每 N 分钟，weekdays 多选存 JSON。
"""

# datetime：时间字段类型，UTC 存储
from datetime import datetime

# SQLAlchemy 列类型
from sqlalchemy import JSON, DateTime, Integer, String, Text
# SQLAlchemy ORM 映射列与类型标注
from sqlalchemy.orm import Mapped, mapped_column

# 声明式基类，各表模型继承
from app.core.database import Base


class Automation(Base):
    """定时任务表模型，对应 automations 表。

    以创建者本人权限执行，结果只推本人；暂停期间到点不
    执行，恢复后按当前时刻重算下次执行；删除逻辑删除，
    历史执行记录保留。创建者账号停用后任务自动暂停。
    """

    # 数据库表名
    __tablename__ = "automations"

    # 主键，不透明字符串 ID，aut_ 加 32 位十六进制，总长 36
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 创建者 ID，关联 users.id，本人隔离与执行权限依据
    owner_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 任务名称，如「每日销售简报」，最长 100 字与契约一致
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # 执行指令：每次执行时发给 AI 的提示词全文
    prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 频率：daily 每天/weekdays 工作日/weekly 每周/
    # monthly 每月/interval 每 N 分钟
    frequency: Mapped[str] = mapped_column(String(16), nullable=False)
    # 执行时刻 HH:mm 按上海时间，interval 频率为空
    run_time: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # 每周几旧单选列 1 到 7，weekly 时存首个星期兼容旧数据，
    # 多选以 weekdays JSON 为准
    weekday: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 每月几号 1 到 31，monthly 用，其余为 0
    month_day: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 启用：1 启用 0 暂停，暂停到点不执行
    enabled: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # 下次执行时间 UTC，暂停或已删除时为空
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 最近一次执行开始时间 UTC，从未执行为空
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 执行用的模型 ID，关联 models.id，执行时再校验可用性（012 加列）
    model_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 是否联网搜索：1 联网 0 只搜内部资料（012 加列）
    smart_search: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 间隔分钟数，interval 频率用，5 到 10080（012 加列）
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 每周哪几天 JSON 数组，1 周一到 7 周日多选（012 加列）
    weekdays: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 上次执行状态：success 成功/failed 失败，未执行为空（012 加列）
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，非空已删除不可见不执行
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AutomationRun(Base):
    """执行记录表模型，对应 automation_runs 表。

    每次到期或立即执行一条记录，结果落任务会话并推一条
    automation_done/automation_failed 通知。失败自动重试
    一次仍是同一条记录（attempt_count 计数），第一次失败
    不发通知，最终成败只发一条。trigger_key 唯一键防同一
    排期时刻被多 worker 重复执行。
    """

    # 数据库表名
    __tablename__ = "automation_runs"

    # 主键，不透明字符串 ID，run_ 加 32 位十六进制，总长 36
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # 所属定时任务 ID，关联 automations.id
    automation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # 结果任务会话 ID，关联 conversations.id，执行开始后写入；
    # 重试时指向最新一次尝试的会话，旧失败会话保留可查
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 触发方式：schedule 定时到期/manual 立即执行
    trigger_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="schedule"
    )
    # 状态：running 执行中（含等待重试）/success 成功/failed 失败
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="running"
    )
    # 失败原因人话，不存供应商原始响应与密钥
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 开始时间 UTC，首次尝试开始时刻
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 结束时间 UTC，最终成败落定时刻，执行中为空
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 结果回答消息 ID，关联 messages.id，终态后写入（012 加列）
    assistant_message_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    # 结果摘要一句话，列表展示，成功取回答开头（012 加列）
    result_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # 触发唯一键：schedule 加排期时刻或 manual 加随机串，
    # 与 automation_id 组成唯一索引防重复执行（012 加列）
    trigger_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 已尝试次数：首次 1，自动重试后 2，上限 2（012 加列）
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 下次重试时刻 UTC，等待重试时有值，巡检到期重新执行（012 加列）
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 执行租约到期 UTC，执行中占用标记，过期判定进程已死可恢复（012 加列）
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 结果通知发出时间 UTC，非空表示 automation_done/failed
    # 已发，与通知同事务写入防重复通知（012 加列）
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建时间，UTC
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 更新时间，UTC
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # 逻辑删除时间，NULL 未删除，执行记录不主动删除
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 创建来源端：desktop / web / mobile，后台执行记 desktop
    created_platform: Mapped[str] = mapped_column(
        String(16), nullable=False, default="desktop"
    )
    # 最后更新来源端：desktop / web / mobile
    updated_platform: Mapped[str | None] = mapped_column(String(16), nullable=True)

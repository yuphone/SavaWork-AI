"""通知域出入参模型（notifications）。

请求与响应结构按契约 docs/api/paths/notifications.yaml 定义，
字段小驼峰、ID 字符串、时间 ISO 8601 带时区。库表蛇形字段
（content、related_type、related_id、read_at）在业务层映射到
本模型，不直接暴露数据库字段名。本域接口无请求体入参，
只有路径与查询参数，故只有出参模型。
"""

# pydantic 基础模型与模型配置
from pydantic import BaseModel, ConfigDict


class _CamelModel(BaseModel):
    """小驼峰出参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


class NotificationOut(_CamelModel):
    """通知条目出参，对应契约 Notification。

    标题加正文，带跳转目标，点开直达相关页面；
    SSE 推送 data 与列表条目同结构，客户端一套解析逻辑。
    """

    # 通知唯一标识，SSE 事件 id 与 Last-Event-ID 补推游标同用此值
    id: str
    # 通知类型：access_request/access_approved/access_rejected/
    # grant_expired/grant_revoked/automation_done/automation_failed/
    # task_done/task_failed/low_score_review/plugin_disabled/system
    type: str
    # 通知标题，一句话说清发生了什么
    title: str
    # 通知正文补充说明，无正文时省略
    body: str | None = None
    # 跳转目标类型，如 conversation 会话、access_request 申请、
    # access_grant 授权、message 回答，无跳转时省略
    targetType: str | None = None
    # 跳转目标标识，点开通知定位对应页面，无跳转时省略
    targetId: str | None = None
    # 是否已读，由库表 read_at 是否为空算出，全端同步
    read: bool
    # 通知时间，ISO 8601 带时区字符串（UTC，Z 结尾）
    createdAt: str


class UnreadCountOut(_CamelModel):
    """未读通知数出参，对应 GET /notifications/unread-count。

    界面角标数字；SSE 推送到达时客户端也可自行加一，
    重新登录或断线重连后以本接口为准校正。
    """

    # 未读通知条数，只数本人未删除且 read_at 为空的通知
    count: int

"""通知域业务层（notifications）。

承载契约 docs/api/paths/notifications.yaml 通知接口业务：
我的通知列表（页码分页、可只看未读）、未读数角标、
标记单条已读、全部已读、逻辑删除、SSE 实时推送流。
同时是全站写通知的唯一入口：审批（新申请通知管理员、
批准/驳回通知申请人、授权撤销/到期通知被授权人）、
聊天任务会话完成/失败、低分回答待复盘（通知管理员）
都经本层 create_notification / notify_admins 落库，
与触发方业务同一事务提交，通知不先于业务事实出现。

推送口径：SSE 长连接内以数据库为事实来源短轮询补推
（每 2 秒查本人新通知），不依赖进程内广播，跨进程、
服务重启、断线重连（Last-Event-ID 带通知 ID）都能补齐；
客户端断线期间也可轮询 unread-count 兜底校正角标。
本人隔离：列表、已读、删除只作用于本人通知，
他人通知统一 404 不暴露存在性。出错抛 ApiError 走统一 Error。
"""

# asyncio：SSE 轮询间隔与授权到期巡检循环等待
import asyncio
# json：SSE 事件 data 单行 JSON 序列化
import json
# logging：巡检与推送降级日志，只记标识不记通知正文
import logging
# uuid：不透明字符串 ID 生成
import uuid
# datetime/timezone：UTC 时间计算，库表存 naive UTC
from datetime import datetime, timezone
# typing.AsyncIterator：SSE 事件流类型标注
from typing import AsyncIterator

# SQLAlchemy 查询构造、聚合与条件更新
from sqlalchemy import func, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 数据库会话工厂，SSE 轮询与到期巡检独立短事务使用
from app.core.database import async_session_factory
# 统一业务异常
from app.core.errors import ApiError
# 分页工具：响应模型、每页条数归一化、偏移量
from app.core.pagination import PageResult, normalize_page_size, page_offset
# 本域数据层模型
from app.modules.notifications.models import Notification
# 本域出入参模型
from app.modules.notifications.schemas import NotificationOut, UnreadCountOut

# 本模块日志器，只记标识与计数不记通知正文
logger = logging.getLogger(__name__)

# 通知类型枚举，与契约 notifications.yaml type 枚举一一对应；
# low_score_review 低分待复盘、task_failed 任务失败为本次补齐，
# 其余为契约原有类型，写入前校验防拼写错误落库成孤儿类型
NOTIFICATION_TYPES = (
    "access_request",
    "access_approved",
    "access_rejected",
    "grant_expired",
    "grant_revoked",
    "automation_done",
    "automation_failed",
    "task_done",
    "task_failed",
    "low_score_review",
    "plugin_disabled",
    "system",
)
# 允许的来源端取值，契约固定三端
ALLOWED_PLATFORMS = {"desktop", "web", "mobile"}
# SSE 数据库轮询间隔秒数：新通知最迟约 2 秒推送到在线端，
# 查询只走本人索引小查询，多端长连接下数据库压力可控
STREAM_POLL_SECONDS = 2.0
# SSE 心跳间隔秒数：无新通知时定期发 heartbeat 事件保活，
# 防代理与客户端把空闲长连接误判超时断开
STREAM_HEARTBEAT_SECONDS = 15.0
# SSE 单轮补推上限条数：断线久了积压很多时分轮补齐，
# 避免一轮查出上万条堵住连接，下一轮继续按游标推进
STREAM_BATCH_LIMIT = 100
# 授权到期巡检间隔秒数：每小时扫一轮已到期未通知的授权，
# 到期提醒时效以小时计足够，不做秒级巡检增加数据库负担
GRANT_EXPIRY_SCAN_SECONDS = 3600.0


def _now() -> datetime:
    """取当前 UTC 时间（naive），与库表 datetime(3) 存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # 以 UTC 取当前时间后去掉时区，入库统一口径
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id() -> str:
    """生成通知不透明字符串 ID。

    返回值：not_ 加 32 位十六进制，总长 36 不超 varchar(36)，
    与权限域此前写通知的 ID 口径一致，存量与新通知同形态。
    """
    # uuid4 十六进制拼前缀
    return f"not_{uuid.uuid4().hex}"


def normalize_platform(
    # 请求头 X-Client-Platform 的原始值，可为空
    platform: str | None,
) -> str:
    """归一化来源端标记。

    入参：platform 原始来源端。
    返回值：desktop/web/mobile 之一，缺失或非法回落 desktop
    保证落库非空，后台巡检产生通知同样记 desktop。
    """
    # 统一小写去空格后校验
    value = (platform or "").strip().lower()
    # 合法原样返回，非法回落默认端
    return value if value in ALLOWED_PLATFORMS else "desktop"


def _iso_utc(
    # 库表 naive UTC 时间
    value: datetime,
) -> str:
    """把库表 UTC 时间转 ISO 8601 带时区字符串。

    入参：value naive UTC 时间（通知创建时间必填不为空）。
    返回值：毫秒精度 Z 结尾字符串，如 2026-12-28T05:00:00.000Z。
    """
    # 补 UTC 时区标记后输出，毫秒三位与聊天域口径一致
    aware = value.replace(tzinfo=timezone.utc)
    # +00:00 换 Z 结尾，契约 date-time 两种写法均可，统一 Z
    return aware.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def notification_out(
    # 通知数据层对象
    row: Notification,
) -> NotificationOut:
    """把通知数据层对象映射为契约 Notification 出参。

    入参：row 通知行。返回值：NotificationOut，库表 content
    映射 body、related_type/related_id 映射 targetType/targetId、
    read 由 read_at 是否为空算出、createdAt 转 ISO 带时区。
    """
    # 逐字段映射，空正文与空跳转目标由接口层 exclude_none 省略
    return NotificationOut(
        id=row.id,
        type=row.type,
        title=row.title,
        body=row.content,
        targetType=row.related_type,
        targetId=row.related_id,
        read=row.read_at is not None,
        createdAt=_iso_utc(row.created_at),
    )


def create_notification(
    # 数据库会话，与触发方业务同一事务
    session: AsyncSession,
    # 接收用户 ID，关联 users.id
    user_id: str,
    # 通知类型，须在 NOTIFICATION_TYPES 枚举内
    type_: str,
    # 通知标题，一句话说清发生了什么
    title: str,
    # 通知正文补充说明，可为空
    body: str | None,
    # 跳转目标类型，如 access_request/conversation/message，可为空
    target_type: str | None,
    # 跳转目标标识，可为空
    target_id: str | None,
    # 来源端标记，缺失或非法回落 desktop
    platform: str | None,
) -> Notification:
    """写一条通知记录，只 add 不提交，由调用方同一事务提交。

    入参：session 会话、user_id 接收人、type_ 类型、title/body 文案、
    target_type/target_id 跳转目标、platform 来源端。
    返回值：已加入会话的 Notification 对象，提交后在线端
    经 SSE 轮询在约 2 秒内收到，离线端回来查列表与角标。
    异常：类型不在契约枚举内抛 ValueError，属调用方编程错误，
    在开发期暴露，不落库成前端无法识别的孤儿类型。
    """
    # 类型校验：拼写错误当场暴露，不静默落库
    if type_ not in NOTIFICATION_TYPES:
        raise ValueError(f"未知通知类型: {type_}")
    # 当前时间，通知各时间字段共用
    now = _now()
    # 组装通知记录，标题按库表 varchar(300) 截断防严格模式拒绝
    row = Notification(
        id=_new_id(),
        user_id=user_id,
        type=type_,
        title=(title or "")[:300],
        content=body,
        related_type=target_type,
        related_id=target_id,
        read_at=None,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=normalize_platform(platform),
        updated_platform=None,
    )
    # 加入会话，提交时机归调用方与业务同一事务
    session.add(row)
    # 返回通知对象供调用方取 ID 记审计等
    return row


async def notify_admins(
    # 数据库会话，与触发方业务同一事务
    session: AsyncSession,
    # 通知类型，如 access_request、low_score_review
    type_: str,
    # 通知标题
    title: str,
    # 通知正文补充说明，可为空
    body: str | None,
    # 跳转目标类型，可为空
    target_type: str | None,
    # 跳转目标标识，可为空
    target_id: str | None,
    # 来源端标记
    platform: str | None,
) -> int:
    """给全部在职管理员各写一条通知，只 add 不提交。

    入参：session 会话、type_/title/body 文案、target_type/target_id
    跳转目标、platform 来源端。
    返回值：实际写入条数，即在职管理员人数；无管理员时为 0
    不抛错，业务本身不因通知无人接收而失败。
    口径：只通知 role=admin、status=active、未注销的管理员，
    与权限域新申请通知管理员的原口径一致。
    """
    # 账号域用户模型延迟导入，避免模块加载期跨域循环引用
    from app.modules.auth.models import User

    # 查全部在职管理员 ID
    result = await session.execute(
        select(User.id).where(
            User.role == "admin",
            User.status == "active",
            User.deleted_at.is_(None),
        )
    )
    # 写入计数
    count = 0
    # 逐个管理员写通知，同一事务提交
    for (admin_id,) in result.all():
        create_notification(
            session, admin_id, type_, title, body,
            target_type, target_id, platform,
        )
        # 计数加一
        count += 1
    # 返回写入条数
    return count


def should_notify_task_terminal(
    # 会话类型：chat 普通聊天 / task 任务会话
    conversation_kind: str | None,
    # 回答终态：completed/stopped/failed 或 waiting_confirmation
    status: str | None,
) -> bool:
    """判断聊天回答终态是否要发任务完成/失败提醒。

    入参：conversation_kind 会话类型、status 回答终态。
    返回值：仅任务会话且终态 completed 或 failed 时 True；
    普通聊天不打扰、用户自己停止（stopped）不提醒、
    等待确认（waiting_confirmation）未终态不提醒。
    """
    # 任务会话加完成或失败终态才提醒
    return conversation_kind == "task" and status in ("completed", "failed")


def add_task_terminal_notification(
    # 数据库会话，与回答终态落库同一事务
    session: AsyncSession,
    # 任务会话所属用户 ID，通知接收人
    user_id: str,
    # 会话类型：chat/task，非 task 直接不写
    conversation_kind: str | None,
    # 会话 ID，跳转目标定位到该任务会话
    conversation_id: str,
    # 会话标题快照，写进通知正文便于辨认哪个任务
    conversation_title: str | None,
    # 回答终态：completed/failed，其余不写
    status: str | None,
    # 来源端标记
    platform: str | None,
) -> bool:
    """任务会话回答终态时给本人写完成/失败提醒，只 add 不提交。

    入参：session 会话、user_id 接收人、conversation_kind 会话类型、
    conversation_id 会话 ID、conversation_title 标题、status 终态、
    platform 来源端。
    返回值：实际写入 True，非任务会话或非完成/失败终态 False。
    防重复：调用方须保证终态只落一次（生成终态条件更新、
    未调用模型同步完成路径各走一次），本函数不另查去重。
    """
    # 非任务终态不打扰，直接返回未写
    if not should_notify_task_terminal(conversation_kind, status):
        return False
    # 标题快照兜底，空标题用新任务占位文案
    title_snapshot = (conversation_title or "").strip() or "新任务"
    # 按终态选类型与文案，失败提醒明确可回会话重新生成
    if status == "completed":
        # 任务完成通知
        create_notification(
            session, user_id, "task_done", "任务已完成",
            f"任务「{title_snapshot}」已完成，点开查看结果。",
            "conversation", conversation_id, platform,
        )
    else:
        # 任务失败通知
        create_notification(
            session, user_id, "task_failed", "任务执行失败",
            f"任务「{title_snapshot}」执行失败，点开查看并可重新生成。",
            "conversation", conversation_id, platform,
        )
    # 已写入
    return True


def should_notify_low_score(
    # 本次评分，0 到 10 分
    score: int,
    # 企业低分阈值，低于阈值进复盘（模型设置域配置）
    threshold: int,
    # 评分前该回答是否已在待复盘状态
    was_pending_review: bool,
) -> bool:
    """判断本次评分是否要给管理员发低分复盘提醒。

    入参：score 本次评分、threshold 低分阈值、
    was_pending_review 评分前是否已待复盘。
    返回值：低于阈值且此前不在待复盘时 True，即首次跌入
    低分或改高退出后再次跌入才提醒；已在待复盘时重复低分
    只更新复盘快照不再刷屏通知管理员。
    """
    # 低分且新进入待复盘才提醒
    return score < threshold and not was_pending_review


async def list_notifications(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户，只看本人通知
    user_id: str,
    # 只看未读，False 看全部
    unread_only: bool,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一业务层归一化
    page_size: int,
) -> PageResult[NotificationOut]:
    """我的通知列表，按时间倒序页码分页，可只看未读。

    入参：session 会话、user_id 当前用户、unread_only 只看未读、
    page 页码、page_size 每页条数。
    返回值：PageResult，items 为 NotificationOut，
    total 为符合条件总条数，已逻辑删除通知不出现。
    """
    # 每页条数归一化，页码下限 1
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 基础条件：本人且未逻辑删除
    conditions = [
        Notification.user_id == user_id,
        Notification.deleted_at.is_(None),
    ]
    # 只看未读时追加 read_at 为空条件
    if unread_only:
        conditions.append(Notification.read_at.is_(None))
    # 查总数
    total_result = await session.execute(
        select(func.count()).select_from(Notification).where(*conditions)
    )
    # 总条数，无结果按 0
    total = total_result.scalar() or 0
    # 查本页，最新通知在前，同刻以 ID 倒序保证分页稳定
    result = await session.execute(
        select(Notification)
        .where(*conditions)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .offset(page_offset(page, page_size))
        .limit(page_size)
    )
    # 映射本页出参
    items = [notification_out(row) for row in result.scalars().all()]
    # 组装分页出参
    return PageResult(items=items, total=total, page=page, pageSize=page_size)


async def unread_count(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户
    user_id: str,
) -> UnreadCountOut:
    """未读通知数，供界面角标展示与断线后校正。

    入参：session 会话、user_id 当前用户。
    返回值：UnreadCountOut，count 只数本人未删除且未读通知。
    """
    # 聚合计数：本人、未删除、read_at 为空
    result = await session.execute(
        select(func.count())
        .select_from(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.deleted_at.is_(None),
            Notification.read_at.is_(None),
        )
    )
    # 组装出参，无结果按 0
    return UnreadCountOut(count=result.scalar() or 0)


async def _owned_notification(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户 ID
    user_id: str,
    # 通知 ID
    notification_id: str,
) -> Notification:
    """按 ID 查本人未删除通知，不存在或他人通知统一 404。

    入参：session 会话、user_id 当前用户、notification_id 通知 ID。
    返回值：Notification 对象。
    异常：不存在、已逻辑删除或属于他人均抛 404，
    不暴露他人通知存在性（本人隔离口径）。
    """
    # 按主键、本人、未删除三条件查询
    result = await session.execute(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
            Notification.deleted_at.is_(None),
        )
    )
    # 取通知对象
    row = result.scalars().first()
    # 不存在统一 404
    if row is None:
        raise ApiError(404, "not_found", "通知不存在")
    # 返回本人通知
    return row


async def mark_notification_read(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户 ID
    user_id: str,
    # 通知 ID
    notification_id: str,
    # 来源端标记
    platform: str | None,
) -> NotificationOut:
    """标记单条通知已读，重复标记幂等保留首次已读时刻。

    入参：session 会话、user_id 当前用户、notification_id 通知 ID、
    platform 来源端。
    返回值：标记后的 NotificationOut，read 为 True。
    异常：通知不存在或他人通知抛 404。
    """
    # 查本人通知，不存在 404
    row = await _owned_notification(session, user_id, notification_id)
    # 未读才写已读时刻，已读重复调用不刷新 read_at 保持幂等
    if row.read_at is None:
        # 当前时间
        now = _now()
        # 写已读时刻并刷新更新字段
        row.read_at = now
        row.updated_at = now
        row.updated_platform = normalize_platform(platform)
        # 提交已读状态，全端下次拉取即同步
        await session.commit()
    # 返回标记后通知
    return notification_out(row)


async def mark_all_notifications_read(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户 ID
    user_id: str,
    # 来源端标记
    platform: str | None,
) -> None:
    """本人全部未读通知标为已读，一条条件更新完成。

    入参：session 会话、user_id 当前用户、platform 来源端。
    出参：无，接口返回 204。无未读时同样成功，幂等。
    """
    # 当前时间，批量已读共用同一时刻
    now = _now()
    # 条件更新：本人、未删除、未读的全部标已读
    await session.execute(
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.deleted_at.is_(None),
            Notification.read_at.is_(None),
        )
        .values(
            read_at=now,
            updated_at=now,
            updated_platform=normalize_platform(platform),
        )
    )
    # 提交批量已读
    await session.commit()


async def delete_notification(
    # 数据库会话
    session: AsyncSession,
    # 当前登录用户 ID
    user_id: str,
    # 通知 ID
    notification_id: str,
    # 来源端标记
    platform: str | None,
) -> None:
    """删除通知：逻辑删除只打标记，列表与角标不再出现。

    入参：session 会话、user_id 当前用户、notification_id 通知 ID、
    platform 来源端。
    出参：无，接口返回 204。
    异常：通知不存在、已删除或他人通知抛 404，
    重复删除按不存在处理与全站逻辑删除口径一致。
    """
    # 查本人未删除通知，不存在 404
    row = await _owned_notification(session, user_id, notification_id)
    # 当前时间
    now = _now()
    # 打逻辑删除标记并刷新更新字段，行保留供审计追溯
    row.deleted_at = now
    row.updated_at = now
    row.updated_platform = normalize_platform(platform)
    # 提交删除
    await session.commit()


def format_notification_sse(
    # 通知出参，列表条目同结构
    out: NotificationOut,
) -> str:
    """把一条通知格式化为 SSE 事件帧。

    入参：out 通知出参。返回值：id 为通知 ID、event 为
    notification、data 为单行 JSON 的 SSE 帧；客户端断线
    重连带 Last-Event-ID 即最后收到的通知 ID 补推其后通知。
    """
    # data 单行 JSON，空字段省略与列表出参口径一致，中文不转义
    data = json.dumps(
        out.model_dump(exclude_none=True), ensure_ascii=False,
        separators=(",", ":"),
    )
    # 组装 SSE 帧：id、event、data 三行加空行
    return f"id: {out.id}\nevent: notification\ndata: {data}\n\n"


def heartbeat_frame() -> str:
    """生成 SSE 心跳事件帧。

    返回值：event 为 heartbeat、data 为空对象的 SSE 帧，
    不带 id 不推进补推游标，客户端收到忽略只保活连接。
    """
    # 心跳帧固定文本
    return "event: heartbeat\ndata: {}\n\n"


async def _stream_cursor(
    # 数据库会话，短事务查询
    session: AsyncSession,
    # 当前登录用户 ID
    user_id: str,
    # 断线重连带回的最后通知 ID，可为空
    last_event_id: str | None,
) -> tuple[datetime, set[str]]:
    """确定 SSE 补推游标：起始时刻与已推送通知 ID 集合。

    入参：session 会话、user_id 当前用户、last_event_id 最后通知 ID。
    返回值：(cursor_time 起始时刻, seen_ids 已推送集合)。
    口径：带 Last-Event-ID 且是本人通知时从该通知时刻起补推
    其后通知，该条本身计入已推送不重发；无头或 ID 无效时
    只推连接建立后的新通知，历史通知走列表接口拉取，
    避免每次登录把全部历史当新通知刷一遍角标。
    """
    # 有断点 ID 时查本人该条通知的创建时间作游标
    if last_event_id:
        # 按主键与本人查询，已删除通知同样认作断点位置
        result = await session.execute(
            select(Notification.created_at).where(
                Notification.id == last_event_id,
                Notification.user_id == user_id,
            )
        )
        # 断点通知创建时间
        cursor_time = result.scalars().first()
        # 找到断点：从其时刻起补推，本条不重发
        if cursor_time is not None:
            return cursor_time, {last_event_id}
    # 无断点或断点无效：只推连接后的新通知
    return _now(), set()


async def stream_notifications(
    # 当前登录用户 ID，接口层鉴权后传入
    user_id: str,
    # 断线重连带回的最后通知 ID，可为空
    last_event_id: str | None,
) -> AsyncIterator[str]:
    """订阅本人通知 SSE 流：数据库短轮询补推加心跳保活。

    入参：user_id 当前用户、last_event_id 最后收到的通知 ID。
    出参：异步迭代 SSE 文本帧，notification 事件 data 为
    Notification JSON，另有 heartbeat 心跳事件。
    口径：每轮独立短事务查本人游标后新通知（未删除，
    已读也推，客户端据 read 字段决定角标增减），
    同毫秒多条靠已推送 ID 集合去重不漏不重；多端各一条
    连接各自收到，已读状态以数据库为准全端同步。
    轮询兜底说明：SSE 断开时客户端可轮询 unread-count
    校正角标、重连带 Last-Event-ID 补推错过通知，
    服务端不依赖进程内广播，重启与多进程部署均可补齐。
    """
    # 游标起始时刻与已推送集合，短事务确定后释放连接
    async with async_session_factory() as session:
        cursor_time, seen_ids = await _stream_cursor(
            session, user_id, last_event_id
        )
    # 上次发帧时刻，心跳间隔判断依据
    last_frame_at = asyncio.get_running_loop().time()
    # 长连接循环，客户端断开时生成器被取消自然退出
    while True:
        # 本轮查到的新通知行
        rows: list[Notification] = []
        try:
            # 独立短事务查询，不长期占用连接池连接
            async with async_session_factory() as session:
                # 查游标时刻起本人未删除通知，按时间正序补推
                result = await session.execute(
                    select(Notification)
                    .where(
                        Notification.user_id == user_id,
                        Notification.deleted_at.is_(None),
                        Notification.created_at >= cursor_time,
                    )
                    .order_by(
                        Notification.created_at.asc(), Notification.id.asc()
                    )
                    .limit(STREAM_BATCH_LIMIT)
                )
                # 取本轮通知行
                rows = list(result.scalars().all())
        except Exception:
            # 数据库短暂不可用只记日志下一轮重试，不掐断长连接，
            # 恢复后按游标继续补推不丢通知
            logger.warning(
                "notification stream poll degraded user_id=%s", user_id
            )
        # 本轮实际推送条数
        pushed = 0
        # 逐条推送未推送过的新通知
        for row in rows:
            # 已推送集合内跳过，同毫秒重复查到不重发
            if row.id in seen_ids:
                continue
            # 记入已推送集合
            seen_ids.add(row.id)
            # 游标推进到本条创建时间，后续轮次从此起查
            if row.created_at > cursor_time:
                cursor_time = row.created_at
            # 推送计数加一
            pushed += 1
            # 产出通知事件帧
            yield format_notification_sse(notification_out(row))
        # 有推送时刷新发帧时刻
        if pushed:
            last_frame_at = asyncio.get_running_loop().time()
        # 已推送集合防无限增长：只保留游标时刻同刻的 ID，
        # 更早通知不会再被游标查询命中可安全丢弃
        if len(seen_ids) > STREAM_BATCH_LIMIT * 2:
            # 本轮行 ID 集合，游标同刻通知必在其中
            recent_ids = {row.id for row in rows}
            # 收缩已推送集合到最近一轮
            seen_ids = seen_ids & recent_ids
        # 空闲超过心跳间隔发心跳保活
        now_loop = asyncio.get_running_loop().time()
        if now_loop - last_frame_at >= STREAM_HEARTBEAT_SECONDS:
            # 刷新发帧时刻
            last_frame_at = now_loop
            # 产出心跳帧
            yield heartbeat_frame()
        # 等待下一轮轮询，客户端断开时此处被取消退出
        await asyncio.sleep(STREAM_POLL_SECONDS)


async def scan_expired_grants(
    # 数据库会话，巡检独立短事务
    session: AsyncSession,
    # 判断时刻，UTC naive，缺省取当前时间，测试可注入
    now: datetime | None = None,
) -> int:
    """扫描已到期授权并给被授权人补发到期通知，幂等不重发。

    入参：session 会话、now 判断时刻。
    返回值：本轮新写通知条数。
    口径：授权状态不落库按时间算（权限域口径），到期没有
    状态变更事件，故由本巡检发现 expires_at 已过、未撤销
    的授权；同一授权已有 grant_expired 通知（哪怕已被用户
    删除）不再重发，删除不等于没提醒过。
    """
    # 权限域授权模型延迟导入，避免模块加载期跨域循环引用
    from app.modules.permissions.models import AccessGrant

    # 判断时刻缺省当前 UTC
    now = now or _now()
    # 查已到期未撤销授权，撤销时已打 deleted_at 一并排除
    result = await session.execute(
        select(AccessGrant).where(
            AccessGrant.expires_at.is_not(None),
            AccessGrant.expires_at <= now,
            AccessGrant.revoked_at.is_(None),
            AccessGrant.deleted_at.is_(None),
        )
    )
    # 已到期授权列表
    grants = list(result.scalars().all())
    # 无到期授权直接返回 0，省后续查询
    if not grants:
        return 0
    # 批量查这些授权已有的到期通知关联 ID，含已删除通知
    notified_result = await session.execute(
        select(Notification.related_id).where(
            Notification.type == "grant_expired",
            Notification.related_type == "access_grant",
            Notification.related_id.in_([grant.id for grant in grants]),
        )
    )
    # 已通知过的授权 ID 集合
    notified_ids = {related_id for (related_id,) in notified_result.all()}
    # 本轮新写计数
    created = 0
    # 逐个未通知的到期授权写通知
    for grant in grants:
        # 已提醒过跳过，巡检重复跑不刷屏
        if grant.id in notified_ids:
            continue
        # 给被授权人写到期通知，名称快照随授权带出
        create_notification(
            session, grant.user_id, "grant_expired", "个人授权已到期",
            f"「{grant.target_name or ''}」查看授权已到期，"
            "如需继续查看请重新申请。",
            "access_grant", grant.id, "desktop",
        )
        # 计数加一
        created += 1
    # 有新通知才提交，无变化不开启写事务
    if created:
        await session.commit()
    # 返回本轮新写条数
    return created


async def run_grant_expiry_loop() -> None:
    """授权到期巡检后台循环，应用生命周期内常驻运行。

    入参：无。出参：无，循环运行直至应用关闭取消任务。
    口径：启动先扫一轮补齐停机期间到期授权，之后每小时
    一轮；单轮异常只记日志不退出循环，下一轮继续，
    通知幂等保证重复扫描不重发。多实例部署时各实例
    都会巡检，靠已有通知检查去重，极端并发下可能各写
    一条，正式多实例时应只在一台开启巡检。
    """
    # 常驻循环，应用关闭时任务被取消
    while True:
        try:
            # 独立短事务扫一轮到期授权
            async with async_session_factory() as session:
                # 本轮新写通知条数
                created = await scan_expired_grants(session)
            # 有新通知记日志便于运维确认巡检在工作
            if created:
                logger.info(
                    "grant expiry scan created %s notifications", created
                )
        except asyncio.CancelledError:
            # 应用关闭取消任务，向上抛出正常退出
            raise
        except Exception:
            # 单轮失败记日志，下一轮继续不拖垮主服务
            logger.exception("grant expiry scan failed")
        # 等待下一轮巡检
        await asyncio.sleep(GRANT_EXPIRY_SCAN_SECONDS)

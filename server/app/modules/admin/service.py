"""管理统计域业务层（admin）。

本批实现六个接口的业务规则：用量总览、按员工统计、
用量导出（CSV 与 XLSX）、低分回答列表、标记低分已复盘、
操作审计日志查询、应答审计员工对话列表与详情。
全部接口仅管理员可调用，判权在接口层复用权限域
CurrentAdmin（数据库当前 role 为 admin 才放行，403 口径一致），
本层只接收已判权的管理员对象做审计落款。

统计口径（与契约 admin.yaml 同步写明）：
- 日期参数 from/to 是 Asia/Shanghai 自然日，含首尾两天；
  缺省最近 30 天（今天往前 29 天到今天），单次最多 366 天。
  库内时间 UTC 存储，查询时把上海自然日换算成 UTC 区间。
- 消息数只算当前分支未删除消息（提问加回答），被重新生成
  或修改问题替代的旧分支不重复计；token 用量取
  usage_records 全部调用类型（含聊天、摘要、向量化、
  重排序），反映真实模型消耗，含重新生成的调用。
- 会话数只算未删除会话，避免空会话清理后仍虚增。
- 平均评分与低分只看已评分回答；低分是评分严格低于
  企业低分阈值（enterprise_settings.low_score_threshold，
  默认 6，即 0 到 5 分为低分），与聊天域评分进复盘口径一致。
- 导出与低分处理都写审计，与业务同一事务提交；
  审计详情不记正文、反馈与处理说明全文。
"""

# csv：用量导出 CSV 生成，标准库无需新增依赖
import csv
# io：CSV 文本缓冲
import io
# uuid：审计与复盘行不透明 ID 生成
import uuid
# zipfile：XLSX 本质是 OOXML 压缩包，标准库生成免新增依赖
import zipfile
# datetime：日期范围、上海自然日换算与时间格式化
from datetime import date, datetime, time, timedelta, timezone
# typing.Any：导出表格单元格与审计详情值的宽松类型
from typing import Any
# xml.sax.saxutils.escape：XLSX 单元格文本转义防 XML 破坏
from xml.sax.saxutils import escape as xml_escape

# SQLAlchemy 条件组合、聚合函数与查询构造
from sqlalchemy import and_, case, func, or_, select
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 统一业务异常，出错走契约 Error
from app.core.errors import ApiError
# 页码分页归一化、偏移计算与分页响应模型
from app.core.pagination import PageResult, normalize_page_size, page_offset
# 账号域数据层：审计、企业设置、用户三表复用不重复映射
from app.modules.auth.models import AuditLog, EnterpriseSettings, User
# 聊天域数据层：会话、消息、用量、低分复盘四表复用
from app.modules.chat.models import (
    Conversation,
    LowScoreReview,
    Message,
    UsageRecord,
)
# 模型域数据层：模型配置表，按模型拆分取名称
from app.modules.models.models import ModelConfig
# 本域出参模型
from app.modules.admin.schemas import (
    AuditActorOut,
    AuditLogOut,
    DailyStatsOut,
    LowScoreMessageOut,
    LowScoreUserOut,
    ModelStatsOut,
    PlatformStatsOut,
    StatsOverviewOut,
    StatsUserOut,
    UserStatsOut,
    AdminConversationDetailOut,
    AdminConversationOut,
    AdminConversationOwnerOut,
    AdminMessageOut,
)

# 上海时区，统计自然日口径，固定 UTC+8 无夏令时
SHANGHAI_TZ = timezone(timedelta(hours=8))
# 来源端固定顺序，总览按端拆分三端齐全含零值
PLATFORMS = ("desktop", "web", "mobile")
# 单次统计最大天数，防超大范围导出拖垮查询，含首尾
MAX_RANGE_DAYS = 366
# 缺省统计天数，不传日期时看最近 30 天含今天
DEFAULT_RANGE_DAYS = 30
# 企业低分阈值缺省值，无企业设置行时用，低于此分算低分
DEFAULT_LOW_SCORE_THRESHOLD = 6
# 导出表格表头，与按员工统计口径一致另带输入输出拆分
EXPORT_HEADERS = [
    "员工ID",
    "姓名",
    "邮箱",
    "会话数",
    "消息数",
    "输入Token",
    "输出Token",
    "总Token",
    "平均评分",
    "低分回答数",
    "最近活跃时间",
]
# 审计详情里视为敏感的键名片段，命中不拼进出参说明
_SENSITIVE_DETAIL_KEYS = (
    "password",
    "token",
    "secret",
    "key",
    "credential",
    "authorization",
    "cookie",
    "content",
    "feedback",
    "note",
    "memory",
    "prompt",
)
# 审计详情里可作操作对象名称的键，按优先级取第一个字符串值
_TARGET_NAME_KEYS = (
    "targetName",
    "name",
    "title",
    "fileName",
    "documentName",
    "userName",
    "conversationTitle",
    "modelName",
)


def _now() -> datetime:
    """取当前 UTC 时间并去掉时区信息落库。

    返回值：naive UTC datetime，与全站库表口径一致。
    """
    # 带时区 UTC 转 naive 存储
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 aud 审计、lsr 低分复盘
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀。
    返回值：前缀加下划线加十六进制随机串，总长不超过
    库表 36 字符，避免 MySQL 严格模式因 ID 超长拒绝插入。
    """
    # 随机串可用长度：总长 36 减前缀与下划线
    random_length = 36 - len(prefix) - 1
    # uuid4 十六进制按可用长度截取后拼前缀
    return f"{prefix}_{uuid.uuid4().hex[:random_length]}"


def _iso_utc(
    # 库内 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库内 UTC 时间转 ISO 8601 带时区字符串。

    入参：value 时间或 None。
    返回值：如 2026-12-28T05:00:00.000Z，空值返回 None
    由接口层省略。
    """
    # 空值不下发
    if value is None:
        return None
    # 补 UTC 时区后格式化，毫秒保留三位
    aware = value.replace(tzinfo=timezone.utc)
    # 去掉微秒尾零并以 Z 结尾
    return aware.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_platform(
    # 客户端上报来源端，可为空或非法
    platform: str | None,
) -> str:
    """归一化来源端，非法回落 desktop 保证落库非空。

    入参：platform 原始来源端。
    返回值：desktop/web/mobile 之一。
    """
    # 去空格转小写后校验枚举
    value = (platform or "").strip().lower()
    # 合法值原样返回，非法回落桌面端
    return value if value in PLATFORMS else "desktop"


def _user_name(
    # 用户行，可为空（已删除或系统动作）
    user: User | None,
) -> str:
    """取用户展示名。

    入参：user 用户行或 None。
    返回值：显示名优先，无显示名取邮箱，用户不存在取空串
    由调用方决定兜底文案。
    """
    # 用户不存在返回空串
    if user is None:
        return ""
    # 显示名去空格后非空才用，否则邮箱兜底保证非空
    return (user.display_name or "").strip() or user.email


def resolve_date_range(
    # 起始日期，上海自然日含当天，可为空
    from_date: date | None,
    # 结束日期，上海自然日含当天，可为空
    to_date: date | None,
    # 今天的上海日期，测试可注入，缺省取真实今天
    today: date | None = None,
) -> tuple[date, date, datetime, datetime]:
    """解析统计日期范围并换算 UTC 查询区间。

    入参：from_date 起始日、to_date 结束日、today 今天。
    返回值：(起始日, 结束日, UTC 起始时刻含, UTC 结束
    时刻不含)，库内 naive UTC 时间直接与后两项比较。
    异常：起始日晚于结束日或跨度超过 366 天抛 400。
    缺省规则：结束日缺省今天，起始日缺省结束日前 29 天，
    即最近 30 天含今天。
    """
    # 今天按上海自然日取，管理员看到的今天与统计口径一致
    current_day = today or datetime.now(SHANGHAI_TZ).date()
    # 结束日缺省今天
    end_day = to_date or current_day
    # 起始日缺省结束日往前 29 天
    start_day = from_date or (end_day - timedelta(days=DEFAULT_RANGE_DAYS - 1))
    # 起始日晚于结束日是参数错误，不静默交换掩盖前端传参问题
    if start_day > end_day:
        raise ApiError(400, "invalid_argument", "起始日期不能晚于结束日期")
    # 跨度封顶，导出与趋势查询都受此保护
    if (end_day - start_day).days + 1 > MAX_RANGE_DAYS:
        raise ApiError(
            400, "invalid_argument", f"统计范围最多 {MAX_RANGE_DAYS} 天"
        )
    # 上海起始日零点换算 UTC：减 8 小时
    start_utc = datetime.combine(start_day, time.min) - timedelta(hours=8)
    # 上海结束日次日零点换算 UTC，区间右开含结束日全天
    end_utc = datetime.combine(end_day + timedelta(days=1), time.min) - timedelta(
        hours=8
    )
    # 返回日期与 UTC 区间
    return start_day, end_day, start_utc, end_utc


async def _low_score_threshold(
    # 数据库会话
    session: AsyncSession,
) -> int:
    """读企业低分阈值。

    入参：session 会话。
    返回值：enterprise_settings.low_score_threshold，
    无设置行时返回缺省 6；评分严格低于此值算低分。
    """
    # 单企业一行，取未删除的第一行
    settings = (
        await session.execute(
            select(EnterpriseSettings)
            .where(EnterpriseSettings.deleted_at.is_(None))
            .order_by(EnterpriseSettings.created_at.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    # 无设置行用缺省阈值，与聊天域口径一致
    if settings is None:
        return DEFAULT_LOW_SCORE_THRESHOLD
    # 返回企业配置阈值
    return settings.low_score_threshold


def _audit(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 操作人管理员标识
    actor_user_id: str,
    # 审计动作，如 admin.stats_export、admin.low_score_handle
    action: str,
    # 来源端，已归一化
    platform: str,
    # 目标类型，如 stats、message
    target_type: str,
    # 目标标识，无具体对象时为空串
    target_id: str,
    # 操作 IP，可为空
    ip: str | None,
    # 审计详情，只记格式范围分数等，不记正文与说明全文
    detail: dict[str, Any] | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方同事务提交。

    入参：session 会话、actor_user_id 操作人、action 动作、
    platform 来源端、target_type 目标类型、target_id 目标
    标识、ip 操作 IP、detail 详情。返回值：无。
    """
    # 当前时间
    now = _now()
    # 审计行加入会话
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id or None,
            platform=platform,
            ip_address=(ip or "")[:64] or None,
            detail=detail or {},
            created_at=now,
            updated_at=now,
            created_platform=platform,
            updated_platform=platform,
        )
    )


def _message_range_conditions(
    # UTC 起始时刻，含
    start_utc: datetime,
    # UTC 结束时刻，不含
    end_utc: datetime,
) -> list:
    """组装消息统计共用过滤条件。

    入参：start_utc 起始、end_utc 结束。
    返回值：条件列表，当前分支未删除且创建时间在范围内，
    供总览、按员工、趋势共用保证口径一致。
    """
    # 当前分支未删除加时间范围
    return [
        Message.deleted_at.is_(None),
        Message.superseded_at.is_(None),
        Message.created_at >= start_utc,
        Message.created_at < end_utc,
    ]


def _average_rating_expr() -> Any:
    """构造平均评分聚合表达式。

    返回值：只对已评分回答求平均的 SQL 表达式，
    无已评分回答时结果为 NULL，出参省略 averageRating。
    """
    # 非回答或未评分行不进平均，避免 0 分误读未评分
    return func.avg(
        case(
            (
                and_(
                    Message.role == "assistant",
                    Message.score.is_not(None),
                ),
                Message.score,
            )
        )
    )


def _low_score_count_expr(
    # 企业低分阈值，严格低于算低分
    threshold: int,
) -> Any:
    """构造低分回答数聚合表达式。

    入参：threshold 低分阈值。
    返回值：已评分且低于阈值的回答计数 SQL 表达式，
    无低分时为 0 不为 NULL。
    """
    # 命中低分记 1 其余 0 求和
    return func.coalesce(
        func.sum(
            case(
                (
                    and_(
                        Message.role == "assistant",
                        Message.score.is_not(None),
                        Message.score < threshold,
                    ),
                    1,
                ),
                else_=0,
            )
        ),
        0,
    )


def _round_rating(
    # 数据库平均评分，可能是 Decimal 或 float，可为空
    value: Any,
) -> float | None:
    """把平均评分转保留两位小数的浮点数。

    入参：value 聚合结果或 None。
    返回值：两位小数 float，无评分返回 None 由出参省略。
    """
    # 无评分不下发假的 0 分
    if value is None:
        return None
    # Decimal 与 float 统一转 float 后四舍五入两位
    return round(float(value), 2)


async def stats_overview(
    # 数据库会话
    session: AsyncSession,
    # 起始日期，上海自然日，可为空
    from_date: date | None,
    # 结束日期，上海自然日，可为空
    to_date: date | None,
) -> StatsOverviewOut:
    """用量总览：总量加按端、按模型、按天拆分。

    入参：session 会话、from_date 起始日、to_date 结束日。
    返回值：StatsOverviewOut，口径见模块头说明；
    按天趋势范围内每天一行含零值，按端三端齐全含零值。
    """
    # 解析日期范围
    start_day, end_day, start_utc, end_utc = resolve_date_range(
        from_date, to_date
    )
    # 企业低分阈值
    threshold = await _low_score_threshold(session)
    # 消息共用条件
    message_conditions = _message_range_conditions(start_utc, end_utc)
    # 新建会话数：未删除且创建时间在范围内
    conversation_count = (
        await session.execute(
            select(func.count(Conversation.id)).where(
                Conversation.deleted_at.is_(None),
                Conversation.created_at >= start_utc,
                Conversation.created_at < end_utc,
            )
        )
    ).scalar_one()
    # 消息总量、平均评分、低分回答数一次聚合
    message_row = (
        await session.execute(
            select(
                func.count(Message.id),
                _average_rating_expr(),
                _low_score_count_expr(threshold),
            ).where(*message_conditions)
        )
    ).one()
    # 活跃员工数：范围内发过消息的不同会话归属人
    active_users = (
        await session.execute(
            select(func.count(func.distinct(Conversation.owner_user_id)))
            .join(Message, Message.conversation_id == Conversation.id)
            .where(*message_conditions)
        )
    ).scalar_one()
    # 总 token：用量记录全部调用类型输入加输出
    total_tokens = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        UsageRecord.input_tokens + UsageRecord.output_tokens
                    ),
                    0,
                )
            ).where(
                UsageRecord.deleted_at.is_(None),
                UsageRecord.created_at >= start_utc,
                UsageRecord.created_at < end_utc,
            )
        )
    ).scalar_one()
    # 按来源端消息数，非法或空来源端历史行归入 desktop 对账
    platform_rows = (
        await session.execute(
            select(Message.created_platform, func.count(Message.id))
            .where(*message_conditions)
            .group_by(Message.created_platform)
        )
    ).all()
    # 三端计数器先置零保证齐全
    platform_counts = {platform: 0 for platform in PLATFORMS}
    for platform, count in platform_rows:
        # 合法端记本端，历史非法值归 desktop 不丢数
        key = platform if platform in platform_counts else "desktop"
        platform_counts[key] += int(count)
    # 按模型用量：左连模型表取名称，已删除模型名称仍留存展示
    model_rows = (
        await session.execute(
            select(
                UsageRecord.model_id,
                ModelConfig.name,
                func.count(func.distinct(UsageRecord.message_id)),
                func.coalesce(
                    func.sum(
                        UsageRecord.input_tokens + UsageRecord.output_tokens
                    ),
                    0,
                ),
            )
            .outerjoin(ModelConfig, ModelConfig.id == UsageRecord.model_id)
            .where(
                UsageRecord.deleted_at.is_(None),
                UsageRecord.created_at >= start_utc,
                UsageRecord.created_at < end_utc,
            )
            .group_by(UsageRecord.model_id, ModelConfig.name)
            .order_by(
                func.coalesce(
                    func.sum(
                        UsageRecord.input_tokens + UsageRecord.output_tokens
                    ),
                    0,
                ).desc()
            )
        )
    ).all()
    # 按天趋势：取消息时间与归属人按上海自然日分组，
    # Python 分组避免 MySQL 与 SQLite 日期函数差异
    daily_rows = (
        await session.execute(
            select(Message.created_at, Conversation.owner_user_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(*message_conditions)
        )
    ).all()
    # 每天消息数与活跃员工集合，范围内每天预置零值
    daily_counts: dict[date, int] = {}
    daily_active: dict[date, set[str]] = {}
    cursor_day = start_day
    while cursor_day <= end_day:
        # 预置零值行，趋势图不断档
        daily_counts[cursor_day] = 0
        daily_active[cursor_day] = set()
        cursor_day += timedelta(days=1)
    for created_at, owner_user_id in daily_rows:
        # UTC naive 加 8 小时得上海自然日
        shanghai_day = (created_at + timedelta(hours=8)).date()
        # 理论上必在范围内，防御历史脏数据越界
        if shanghai_day in daily_counts:
            daily_counts[shanghai_day] += 1
            daily_active[shanghai_day].add(owner_user_id)
    # 组装总览出参
    return StatsOverviewOut(
        activeUsers=int(active_users),
        conversationCount=int(conversation_count),
        messageCount=int(message_row[0]),
        totalTokens=int(total_tokens),
        averageRating=_round_rating(message_row[1]),
        lowScoreCount=int(message_row[2]),
        byPlatform=[
            PlatformStatsOut(
                platform=platform, messageCount=platform_counts[platform]
            )
            for platform in PLATFORMS
        ],
        byModel=[
            ModelStatsOut(
                modelId=model_id or "unknown",
                modelName=name or "未知模型",
                messageCount=int(answer_count),
                tokens=int(tokens),
            )
            for model_id, name, answer_count, tokens in model_rows
        ],
        daily=[
            DailyStatsOut(
                date=day.isoformat(),
                messageCount=daily_counts[day],
                activeUsers=len(daily_active[day]),
            )
            for day in sorted(daily_counts)
        ],
    )


def _user_stats_select(
    # UTC 起始时刻，含
    start_utc: datetime,
    # UTC 结束时刻，不含
    end_utc: datetime,
    # 企业低分阈值
    threshold: int,
) -> tuple[Any, Any, Any, Any]:
    """构造按员工统计查询与三个聚合子查询。

    入参：start_utc 起始、end_utc 结束、threshold 阈值。
    返回值：(主查询, 会话子查询, 消息子查询, 用量子查询)，
    子查询供排序表达式引用列。会话、消息、用量分别聚合
    再左连员工表，避免多表直连行数相乘虚增；
    含零活动员工，每位未删除员工一行。
    """
    # 会话数子查询：按归属人聚合未删除新建会话
    conversation_sub = (
        select(
            Conversation.owner_user_id.label("user_id"),
            func.count(Conversation.id).label("conversation_count"),
        )
        .where(
            Conversation.deleted_at.is_(None),
            Conversation.created_at >= start_utc,
            Conversation.created_at < end_utc,
        )
        .group_by(Conversation.owner_user_id)
        .subquery()
    )
    # 消息子查询：按归属人聚合消息数、平均评分、低分数、最近活跃
    message_sub = (
        select(
            Conversation.owner_user_id.label("user_id"),
            func.count(Message.id).label("message_count"),
            _average_rating_expr().label("average_rating"),
            _low_score_count_expr(threshold).label("low_score_count"),
            func.max(Message.created_at).label("last_active_at"),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(*_message_range_conditions(start_utc, end_utc))
        .group_by(Conversation.owner_user_id)
        .subquery()
    )
    # 用量子查询：按用户聚合输入输出 token 全部调用类型
    usage_sub = (
        select(
            UsageRecord.user_id.label("user_id"),
            func.coalesce(func.sum(UsageRecord.input_tokens), 0).label(
                "input_tokens"
            ),
            func.coalesce(func.sum(UsageRecord.output_tokens), 0).label(
                "output_tokens"
            ),
        )
        .where(
            UsageRecord.deleted_at.is_(None),
            UsageRecord.created_at >= start_utc,
            UsageRecord.created_at < end_utc,
        )
        .group_by(UsageRecord.user_id)
        .subquery()
    )
    # 主查询：未删除员工左连三个子查询，零活动员工也在列
    statement = (
        select(
            User,
            func.coalesce(conversation_sub.c.conversation_count, 0),
            func.coalesce(message_sub.c.message_count, 0),
            message_sub.c.average_rating,
            func.coalesce(message_sub.c.low_score_count, 0),
            message_sub.c.last_active_at,
            func.coalesce(usage_sub.c.input_tokens, 0),
            func.coalesce(usage_sub.c.output_tokens, 0),
        )
        .outerjoin(
            conversation_sub, conversation_sub.c.user_id == User.id
        )
        .outerjoin(message_sub, message_sub.c.user_id == User.id)
        .outerjoin(usage_sub, usage_sub.c.user_id == User.id)
        .where(User.deleted_at.is_(None))
    )
    # 返回主查询与子查询供排序
    return statement, conversation_sub, message_sub, usage_sub


def _user_stats_order(
    # 排序方式：messages 消息数、tokens 用量、rating 平均评分
    sort: str,
    # 消息子查询，取消息数与平均评分列
    message_sub: Any,
    # 用量子查询，取输入输出列
    usage_sub: Any,
) -> list:
    """构造按员工统计排序表达式。

    入参：sort 排序方式、message_sub 消息子查询、
    usage_sub 用量子查询。
    返回值：排序表达式列表，主排序倒序，评分排序无评分
    员工排最后，同值按邮箱与标识稳定排序防分页跳动。
    """
    # 稳定次序：邮箱正序加标识正序
    tie_breakers = [User.email.asc(), User.id.asc()]
    if sort == "tokens":
        # 按总 token 倒序
        total_tokens = func.coalesce(usage_sub.c.input_tokens, 0) + func.coalesce(
            usage_sub.c.output_tokens, 0
        )
        return [total_tokens.desc(), *tie_breakers]
    if sort == "rating":
        # 有评分在前平均分倒序，无评分沉底
        return [
            case((message_sub.c.average_rating.is_(None), 1), else_=0).asc(),
            message_sub.c.average_rating.desc(),
            *tie_breakers,
        ]
    # 缺省与 messages 都按消息数倒序
    return [
        func.coalesce(message_sub.c.message_count, 0).desc(),
        *tie_breakers,
    ]


def _user_stats_out(
    # 查询行：员工、会话数、消息数、平均评分、低分数、
    # 最近活跃、输入 token、输出 token
    row: Any,
) -> UserStatsOut:
    """把按员工统计查询行转契约出参。

    入参：row _user_stats_select 的一行。
    返回值：UserStatsOut，tokens 为输入加输出，
    无评分与无消息时对应字段为 None 由接口层省略。
    """
    # 解包查询行
    (
        user,
        conversation_count,
        message_count,
        average_rating,
        _low_score_count,
        last_active_at,
        input_tokens,
        output_tokens,
    ) = row
    # 组装出参
    return UserStatsOut(
        user=StatsUserOut(id=user.id, name=_user_name(user), email=user.email),
        conversationCount=int(conversation_count),
        messageCount=int(message_count),
        tokens=int(input_tokens) + int(output_tokens),
        averageRating=_round_rating(average_rating),
        lastActiveAt=_iso_utc(last_active_at),
    )


async def list_user_stats(
    # 数据库会话
    session: AsyncSession,
    # 起始日期，上海自然日，可为空
    from_date: date | None,
    # 结束日期，上海自然日，可为空
    to_date: date | None,
    # 排序方式：messages、tokens、rating
    sort: str,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一业务层归一化
    page_size: int,
) -> PageResult[UserStatsOut]:
    """按员工统计列表，页码分页可按消息、用量、评分排序。

    入参：session 会话、from_date 起始日、to_date 结束日、
    sort 排序、page 页码、page_size 每页条数。
    返回值：PageResult，total 为未删除员工总数，
    含范围内零活动员工。
    """
    # 解析日期范围
    _start_day, _end_day, start_utc, end_utc = resolve_date_range(
        from_date, to_date
    )
    # 企业低分阈值，消息子查询低分数用
    threshold = await _low_score_threshold(session)
    # 每页条数归一化到契约五档
    page_size = normalize_page_size(page_size)
    # 页码下限保护
    page = max(page, 1)
    # 员工总数，分页控件显示共多少人
    total = (
        await session.execute(
            select(func.count(User.id)).where(User.deleted_at.is_(None))
        )
    ).scalar_one()
    # 构造查询并排序分页
    statement, _conv_sub, message_sub, usage_sub = _user_stats_select(
        start_utc, end_utc, threshold
    )
    rows = (
        await session.execute(
            statement.order_by(
                *_user_stats_order(sort, message_sub, usage_sub)
            )
            .limit(page_size)
            .offset(page_offset(page, page_size))
        )
    ).all()
    # 组装分页出参
    return PageResult(
        items=[_user_stats_out(row) for row in rows],
        total=int(total),
        page=page,
        pageSize=page_size,
    )


def _csv_safe_cell(
    # 导出单元格值，字符串、数字或空
    value: Any,
) -> Any:
    """防 CSV 公式注入处理单个单元格。

    入参：value 原始单元格值。
    返回值：以 =、+、-、@、制表符、回车开头的字符串
    前加单引号，Excel 打开时按文本显示不执行公式；
    数字与普通字符串原样返回。员工姓名邮箱可被员工
    自行设置，必须防公式注入。
    """
    # 只处理字符串单元格
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    # 其余原样
    return value


def build_csv(
    # 表格行，含表头行，单元格为字符串或数字
    rows: list[list[Any]],
) -> bytes:
    """把表格行生成 CSV 字节。

    入参：rows 表格行含表头。
    返回值：UTF-8 带 BOM 字节，Excel 直接打开中文不乱码；
    行尾 CRLF，含逗号引号换行的单元格由 csv 模块加引号，
    字符串单元格先防公式注入。
    """
    # 文本缓冲，newline 空串让 csv 模块控制行尾
    buffer = io.StringIO(newline="")
    # CSV 写入器，行尾 CRLF 兼容 Excel
    writer = csv.writer(buffer, lineterminator="\r\n")
    for row in rows:
        # 逐行写入，单元格先防公式注入
        writer.writerow([_csv_safe_cell(cell) for cell in row])
    # UTF-8 BOM 加正文
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")


def _column_letters(
    # 列序号，从 1 开始
    index: int,
) -> str:
    """把列序号转 Excel 列字母。

    入参：index 列序号从 1 开始。
    返回值：1 转 A、26 转 Z、27 转 AA。
    """
    # 字母串累积
    letters = ""
    # 剩余序号
    remaining = index
    while remaining > 0:
        # 26 进制逐位取字母，注意 Excel 列无零位
        remaining, offset = divmod(remaining - 1, 26)
        letters = chr(ord("A") + offset) + letters
    # 返回列字母
    return letters


def build_xlsx(
    # 表格行，含表头行，单元格为字符串或数字
    rows: list[list[Any]],
    # 工作表名
    sheet_name: str = "用量统计",
) -> bytes:
    """把表格行生成 XLSX 字节，标准库手写最小 OOXML。

    入参：rows 表格行含表头、sheet_name 工作表名。
    返回值：xlsx 文件字节，Excel 与 WPS 可直接打开；
    字符串用 inlineStr、数字用数值单元格，不引入
    openpyxl 等新依赖，版本锁定口径不被破坏。
    """
    # 列宽按每列最长内容估算，中文按双宽，封顶防过宽
    column_count = max((len(row) for row in rows), default=0)
    widths: list[int] = []
    for column_index in range(column_count):
        # 本列最长显示宽度
        widest = 8
        for row in rows:
            if column_index < len(row):
                # 单元格文本，中文字符按两倍宽估算
                text = str(row[column_index])
                display_width = sum(
                    2 if ord(char) > 127 else 1 for char in text
                )
                widest = max(widest, display_width + 2)
        # 列宽封顶 42
        widths.append(min(widest, 42))
    # 列宽定义 XML
    cols_xml = "".join(
        f'<col min="{index + 1}" max="{index + 1}" '
        f'width="{width}" customWidth="1"/>'
        for index, width in enumerate(widths)
    )
    # 行 XML 累积
    rows_xml_parts: list[str] = []
    for row_index, row in enumerate(rows, start=1):
        # 本行单元格 XML 累积
        cells_xml_parts: list[str] = []
        for column_index, value in enumerate(row, start=1):
            # 单元格引用如 B3
            reference = f"{_column_letters(column_index)}{row_index}"
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                # 数值单元格，Excel 里可求和排序
                cells_xml_parts.append(
                    f'<c r="{reference}"><v>{value}</v></c>'
                )
            else:
                # 文本单元格 inlineStr，保留首尾空格
                text = xml_escape("" if value is None else str(value))
                cells_xml_parts.append(
                    f'<c r="{reference}" t="inlineStr">'
                    f'<is><t xml:space="preserve">{text}</t></is></c>'
                )
        # 拼一行
        rows_xml_parts.append(
            f'<row r="{row_index}">{"".join(cells_xml_parts)}</row>'
        )
    # 工作表 XML，冻结首行表头方便滚动查看
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/'
        'spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
        'state="frozen"/></sheetView></sheetViews>'
        f"<cols>{cols_xml}</cols>"
        f'<sheetData>{"".join(rows_xml_parts)}</sheetData>'
        "</worksheet>"
    )
    # 工作簿 XML，单工作表
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/'
        'spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships">'
        f'<sheets><sheet name="{xml_escape(sheet_name, {chr(34): "&quot;"})}" '
        'sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    # 内容类型声明
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.'
        'worksheet+xml"/></Types>'
    )
    # 包关系，指向工作簿
    package_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
        'org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    # 工作簿关系，指向工作表
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
        'org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    # 打包成 zip 即 xlsx，固定时间戳保证可复现
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        # 逐个写入 OOXML 部件
        for part_name, part_xml in (
            ("[Content_Types].xml", content_types_xml),
            ("_rels/.rels", package_rels_xml),
            ("xl/workbook.xml", workbook_xml),
            ("xl/_rels/workbook.xml.rels", workbook_rels_xml),
            ("xl/worksheets/sheet1.xml", sheet_xml),
        ):
            # 固定日期的 zip 条目
            entry = zipfile.ZipInfo(part_name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, part_xml.encode("utf-8"))
    # 返回 xlsx 字节
    return buffer.getvalue()


async def export_user_stats(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员，审计落款
    admin: User,
    # 起始日期，上海自然日，可为空
    from_date: date | None,
    # 结束日期，上海自然日，可为空
    to_date: date | None,
    # 导出格式：csv 或 xlsx
    export_format: str,
    # 来源端请求头，可为空
    platform: str | None,
    # 操作 IP，可为空
    ip: str | None,
) -> tuple[bytes, str, str]:
    """导出按员工用量统计文件并记审计。

    入参：session 会话、admin 管理员、from_date 起始日、
    to_date 结束日、export_format 格式、platform 来源端、
    ip 操作 IP。
    返回值：(文件字节, 文件名, 媒体类型)，全量员工不分页
    按总 token 倒序，含零活动员工；导出动作写审计
    admin.stats_export 与本请求同一事务，审计失败则
    导出失败不静默放行。
    """
    # 解析日期范围
    start_day, end_day, start_utc, end_utc = resolve_date_range(
        from_date, to_date
    )
    # 企业低分阈值
    threshold = await _low_score_threshold(session)
    # 全量员工统计按总 token 倒序
    statement, _conv_sub, message_sub, usage_sub = _user_stats_select(
        start_utc, end_utc, threshold
    )
    rows = (
        await session.execute(
            statement.order_by(
                *_user_stats_order("tokens", message_sub, usage_sub)
            )
        )
    ).all()
    # 表格行先放表头
    table: list[list[Any]] = [list(EXPORT_HEADERS)]
    for row in rows:
        # 解包查询行
        (
            user,
            conversation_count,
            message_count,
            average_rating,
            low_score_count,
            last_active_at,
            input_tokens,
            output_tokens,
        ) = row
        # 平均评分无评分留空不写 0
        rating_value = _round_rating(average_rating)
        # 拼一行导出数据
        table.append(
            [
                user.id,
                _user_name(user),
                user.email,
                int(conversation_count),
                int(message_count),
                int(input_tokens),
                int(output_tokens),
                int(input_tokens) + int(output_tokens),
                rating_value if rating_value is not None else "",
                int(low_score_count),
                _iso_utc(last_active_at) or "",
            ]
        )
    # 按格式生成文件字节与媒体类型
    if export_format == "csv":
        content = build_csv(table)
        media_type = "text/csv; charset=utf-8"
        extension = "csv"
    else:
        content = build_xlsx(table)
        media_type = (
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet"
        )
        extension = "xlsx"
    # 文件名带日期范围，纯 ASCII 防下载文件名乱码
    filename = (
        f"savawork-usage-{start_day.strftime('%Y%m%d')}-"
        f"{end_day.strftime('%Y%m%d')}.{extension}"
    )
    # 导出记审计，只记格式范围与行数不记员工明细
    _audit(
        session,
        admin.id,
        "admin.stats_export",
        _normalize_platform(platform),
        "stats",
        "",
        ip,
        {
            "format": extension,
            "from": start_day.isoformat(),
            "to": end_day.isoformat(),
            "rowCount": len(rows),
        },
    )
    # 提交审计，失败则导出整体失败
    await session.commit()
    # 返回文件三元组
    return content, filename, media_type


async def _question_texts(
    # 数据库会话
    session: AsyncSession,
    # 低分回答行列表，取其父消息链找原提问
    answers: list[Message],
) -> dict[str, str]:
    """批量找低分回答的原提问全文。

    入参：session 会话、answers 回答行列表。
    返回值：回答标识到提问全文的字典，找不到为空串。
    回答父消息通常直指提问，重新生成的回答父消息指原
    回答，沿父链向上最多 20 层找第一条用户消息；
    按层批量查询避免逐条查库。
    """
    # 回答标识到提问全文，先全部置空
    questions: dict[str, str] = {answer.id: "" for answer in answers}
    # 待向上追溯的映射：父消息标识到回答标识列表
    pending: dict[str, list[str]] = {}
    for answer in answers:
        if answer.parent_message_id:
            pending.setdefault(answer.parent_message_id, []).append(answer.id)
    # 沿父链逐层向上，最多 20 层防脏数据成环
    for _depth in range(20):
        if not pending:
            break
        # 本层父消息批量取出
        parents = (
            await session.execute(
                select(Message).where(Message.id.in_(list(pending)))
            )
        ).scalars().all()
        # 下一层待追溯映射
        next_pending: dict[str, list[str]] = {}
        for parent in parents:
            # 本父消息对应的回答标识列表
            answer_ids = pending.pop(parent.id, [])
            if parent.role == "user":
                # 找到原提问，填给对应回答
                for answer_id in answer_ids:
                    questions[answer_id] = parent.content or ""
            elif parent.parent_message_id:
                # 还不是提问，继续向上追溯
                next_pending.setdefault(parent.parent_message_id, []).extend(
                    answer_ids
                )
        # 进入下一层
        pending = next_pending
    # 返回提问字典
    return questions


def _low_score_out(
    # 回答消息行
    message: Message,
    # 所属会话行
    conversation: Conversation,
    # 提问员工行，可为空（员工已删除）
    owner: User | None,
    # 复盘行，可为空（阈值上调后新纳入的低分尚无复盘行）
    review: LowScoreReview | None,
    # 原提问全文
    question: str,
    # 处理状态：pending 或 handled
    status: str,
    # 处理人姓名，已复盘时有
    handled_by_name: str | None,
) -> LowScoreMessageOut:
    """把低分查询行组装成契约出参。

    入参：message 回答、conversation 会话、owner 提问
    员工、review 复盘行、question 提问全文、status 状态、
    handled_by_name 处理人姓名。
    返回值：LowScoreMessageOut，待复盘不展示历史处理
    信息（改分再跌回低分时旧处理痕迹不冒充本次处理），
    评分与反馈取消息当前值，复盘快照只作反馈兜底。
    """
    # 会话标题兜底，任务会话与聊天会话文案不同
    title = (conversation.title or "").strip() or (
        "新任务" if conversation.kind == "task" else "新对话"
    )
    # 反馈取消息当前值，空时取复盘快照兜底
    feedback = message.feedback or (
        review.feedback_snapshot if review is not None else None
    )
    # 已复盘才展示处理信息
    is_handled = status == "handled" and review is not None
    # 组装出参
    return LowScoreMessageOut(
        messageId=message.id,
        conversationId=conversation.id,
        conversationTitle=title,
        user=LowScoreUserOut(
            id=conversation.owner_user_id,
            name=_user_name(owner) or "已删除用户",
        ),
        question=question,
        answer=message.content or "",
        score=int(message.score or 0),
        feedback=feedback or None,
        status=status,
        handleNote=(
            (review.review_note or None) if is_handled else None
        ),
        handledBy=handled_by_name if is_handled else None,
        handledAt=_iso_utc(review.reviewed_at) if is_handled else None,
        createdAt=_iso_utc(message.created_at) or "",
    )


async def list_low_score_messages(
    # 数据库会话
    session: AsyncSession,
    # 处理状态筛选：pending 待复盘、handled 已复盘
    status: str,
    # 起始日期，上海自然日按回答时间，可为空
    from_date: date | None,
    # 结束日期，上海自然日按回答时间，可为空
    to_date: date | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一业务层归一化
    page_size: int,
) -> PageResult[LowScoreMessageOut]:
    """低分回答列表，含提问、纠错反馈与处理状态。

    入参：session 会话、status 状态、from_date 起始日、
    to_date 结束日、page 页码、page_size 每页条数。
    返回值：PageResult，待复盘按评分升序、回答时间升序
    （最低分最久的先处理），已复盘按处理时间倒序。
    口径：以当前评分严格低于当前阈值为准，阈值上调后
    新纳入的低分即使尚无复盘行也进待复盘；评分改到
    阈值以上即退出列表；已复盘指管理员处理过
    （reviewed_at 非空），改分退出不冒充已复盘。
    """
    # 解析日期范围
    _start_day, _end_day, start_utc, end_utc = resolve_date_range(
        from_date, to_date
    )
    # 企业低分阈值
    threshold = await _low_score_threshold(session)
    # 每页条数与页码归一化
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 低分基础条件：当前分支未删除已评分回答且低于阈值
    conditions = [
        Message.role == "assistant",
        Message.score.is_not(None),
        Message.score < threshold,
        Message.deleted_at.is_(None),
        Message.superseded_at.is_(None),
        Message.created_at >= start_utc,
        Message.created_at < end_utc,
    ]
    # 状态条件：已复盘须管理员处理过，其余低分都算待复盘
    if status == "handled":
        conditions.append(
            and_(
                LowScoreReview.status == "resolved",
                LowScoreReview.reviewed_at.is_not(None),
            )
        )
    else:
        conditions.append(
            or_(
                LowScoreReview.id.is_(None),
                LowScoreReview.status == "pending",
                LowScoreReview.reviewed_at.is_(None),
            )
        )
    # 基础查询：回答连会话与提问员工，左连复盘行
    base_statement = (
        select(Message, Conversation, User, LowScoreReview)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(User, User.id == Conversation.owner_user_id)
        .outerjoin(
            LowScoreReview,
            and_(
                LowScoreReview.message_id == Message.id,
                LowScoreReview.deleted_at.is_(None),
            ),
        )
        .where(*conditions)
    )
    # 总条数，同一条件计数
    total = (
        await session.execute(
            select(func.count(Message.id))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .outerjoin(
                LowScoreReview,
                and_(
                    LowScoreReview.message_id == Message.id,
                    LowScoreReview.deleted_at.is_(None),
                ),
            )
            .where(*conditions)
        )
    ).scalar_one()
    # 排序：待复盘最低分最久优先，已复盘最近处理优先
    if status == "handled":
        order_by = [
            LowScoreReview.reviewed_at.desc(),
            Message.created_at.desc(),
            Message.id.desc(),
        ]
    else:
        order_by = [
            Message.score.asc(),
            Message.created_at.asc(),
            Message.id.asc(),
        ]
    # 分页取本页行
    rows = (
        await session.execute(
            base_statement.order_by(*order_by)
            .limit(page_size)
            .offset(page_offset(page, page_size))
        )
    ).all()
    # 本页回答的原提问批量查找
    questions = await _question_texts(
        session, [row[0] for row in rows]
    )
    # 处理人姓名批量查找，已复盘列表用
    reviewer_ids = {
        row[3].reviewer_user_id
        for row in rows
        if row[3] is not None and row[3].reviewer_user_id
    }
    # 处理人标识到姓名映射
    reviewer_names: dict[str, str] = {}
    if reviewer_ids:
        reviewers = (
            await session.execute(
                select(User).where(User.id.in_(list(reviewer_ids)))
            )
        ).scalars().all()
        reviewer_names = {
            reviewer.id: _user_name(reviewer) for reviewer in reviewers
        }
    # 组装本页出参
    items = [
        _low_score_out(
            message,
            conversation,
            owner,
            review,
            questions.get(message.id, ""),
            status,
            reviewer_names.get(review.reviewer_user_id)
            if review is not None and review.reviewer_user_id
            else None,
        )
        for message, conversation, owner, review in rows
    ]
    # 返回分页结果
    return PageResult(
        items=items, total=int(total), page=page, pageSize=page_size
    )


async def handle_low_score_message(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员，处理人与审计落款
    admin: User,
    # 低分回答消息标识
    message_id: str,
    # 处理说明，可为空最长 500 字接口层已校验
    note: str | None,
    # 来源端请求头，可为空
    platform: str | None,
    # 操作 IP，可为空
    ip: str | None,
) -> LowScoreMessageOut:
    """标记低分回答已复盘，可记处理说明。

    入参：session 会话、admin 管理员、message_id 回答
    标识、note 处理说明、platform 来源端、ip 操作 IP。
    返回值：处理后的 LowScoreMessageOut，status 为 handled。
    异常：回答不存在、不是回答、已删除、已被新分支替代、
    未评分或当前评分已不低于阈值，统一 404。
    重复处理更新处理人、说明与时间并再记一条审计；
    尚无复盘行（阈值上调新纳入）时新建复盘行。
    """
    # 企业低分阈值，判断当前是否仍在低分范围
    threshold = await _low_score_threshold(session)
    # 取回答与所属会话、提问员工
    row = (
        await session.execute(
            select(Message, Conversation, User)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .outerjoin(User, User.id == Conversation.owner_user_id)
            .where(
                Message.id == message_id,
                Message.role == "assistant",
                Message.deleted_at.is_(None),
                Message.superseded_at.is_(None),
            )
        )
    ).first()
    # 不存在或当前已不低分统一 404，不泄露无关消息细节
    if (
        row is None
        or row[0].score is None
        or row[0].score >= threshold
    ):
        raise ApiError(404, "not_found", "低分回答不存在或已不在低分范围")
    # 解包回答、会话、提问员工
    message, conversation, owner = row
    # 来源端归一化
    normalized_platform = _normalize_platform(platform)
    # 处理说明去空格，空串按未填写存空
    clean_note = (note or "").strip() or None
    # 当前时间，处理与审计共用
    now = _now()
    # 查已有复盘行
    review = (
        await session.execute(
            select(LowScoreReview).where(
                LowScoreReview.message_id == message_id,
                LowScoreReview.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if review is None:
        # 无复盘行新建，评分反馈快照取当前值
        review = LowScoreReview(
            id=_new_id("lsr"),
            message_id=message_id,
            status="resolved",
            score_snapshot=message.score,
            feedback_snapshot=message.feedback,
            last_score_at=now,
            resolved_at=now,
            reviewer_user_id=admin.id,
            review_note=clean_note,
            reviewed_at=now,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=normalized_platform,
            updated_platform=normalized_platform,
        )
        session.add(review)
    else:
        # 已有复盘行更新为已处理，重复处理覆盖处理信息
        review.status = "resolved"
        review.score_snapshot = message.score
        review.feedback_snapshot = message.feedback
        review.resolved_at = now
        review.reviewer_user_id = admin.id
        review.review_note = clean_note
        review.reviewed_at = now
        review.updated_at = now
        review.updated_platform = normalized_platform
    # 处理记审计，只记分数与会话不记处理说明全文
    _audit(
        session,
        admin.id,
        "admin.low_score_handle",
        normalized_platform,
        "message",
        message_id,
        ip,
        {"conversationId": conversation.id, "score": message.score},
    )
    # 提交复盘与审计同一事务
    await session.commit()
    # 原提问全文
    questions = await _question_texts(session, [message])
    # 返回处理后条目
    return _low_score_out(
        message,
        conversation,
        owner,
        review,
        questions.get(message.id, ""),
        "handled",
        _user_name(admin),
    )


def _audit_detail_text(
    # 审计详情 JSON，可为空或历史脏数据非字典
    detail: Any,
) -> tuple[str | None, str | None]:
    """把审计详情 JSON 转对象名称与可读说明。

    入参：detail 审计详情。
    返回值：(对象名称, 说明文本)，无可用内容为 None。
    敏感键（密码、令牌、密钥、正文、反馈、说明等）不拼
    进说明防二次泄露；只拼标量值，嵌套结构跳过；
    说明最长 500 字截断。
    """
    # 非字典详情无可读内容
    if not isinstance(detail, dict):
        return None, None
    # 对象名称按优先级取第一个非空字符串
    target_name: str | None = None
    for key in _TARGET_NAME_KEYS:
        value = detail.get(key)
        if isinstance(value, str) and value.strip():
            target_name = value.strip()[:200]
            break
    # 说明片段累积
    parts: list[str] = []
    for key, value in detail.items():
        # 键名小写后查敏感片段
        lowered_key = str(key).lower()
        if any(fragment in lowered_key for fragment in _SENSITIVE_DETAIL_KEYS):
            continue
        # 已用作对象名称的键不重复拼
        if target_name is not None and value == target_name:
            continue
        # 只拼标量，布尔转小写文本与 JSON 口径一致
        if isinstance(value, bool):
            parts.append(f"{key}={'true' if value else 'false'}")
        elif isinstance(value, (str, int, float)):
            parts.append(f"{key}={value}")
    # 拼说明并截断，空则 None
    detail_text = "；".join(parts)[:500] or None
    # 返回名称与说明
    return target_name, detail_text


async def list_audit_logs(
    # 数据库会话
    session: AsyncSession,
    # 按操作人筛选，可为空
    user_id: str | None,
    # 按动作精确筛选，如 document.delete，可为空
    action: str | None,
    # 按来源端筛选，可为空
    platform: str | None,
    # 起始日期，上海自然日按操作时间，可为空
    from_date: date | None,
    # 结束日期，上海自然日按操作时间，可为空
    to_date: date | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一业务层归一化
    page_size: int,
) -> PageResult[AuditLogOut]:
    """操作审计日志查询，页码分页按时间倒序。

    入参：session 会话、user_id 操作人、action 动作、
    platform 来源端、from_date 起始日、to_date 结束日、
    page 页码、page_size 每页条数。
    返回值：PageResult，审计只追加不修改，本接口只读；
    系统自动动作操作人姓名为「系统」，详情脱敏拼文本。
    """
    # 解析日期范围
    _start_day, _end_day, start_utc, end_utc = resolve_date_range(
        from_date, to_date
    )
    # 每页条数与页码归一化
    page_size = normalize_page_size(page_size)
    page = max(page, 1)
    # 基础条件：未删除审计且操作时间在范围内
    conditions = [
        AuditLog.deleted_at.is_(None),
        AuditLog.created_at >= start_utc,
        AuditLog.created_at < end_utc,
    ]
    # 操作人筛选
    if user_id:
        conditions.append(AuditLog.actor_user_id == user_id)
    # 动作精确筛选，去空格防前端误带
    if action and action.strip():
        conditions.append(AuditLog.action == action.strip())
    # 来源端筛选，接口层已校验枚举
    if platform:
        conditions.append(AuditLog.platform == platform)
    # 总条数
    total = (
        await session.execute(
            select(func.count(AuditLog.id)).where(*conditions)
        )
    ).scalar_one()
    # 本页审计连操作人，时间倒序同刻按标识倒序稳定分页
    rows = (
        await session.execute(
            select(AuditLog, User)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(*conditions)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(page_size)
            .offset(page_offset(page, page_size))
        )
    ).all()
    # 组装本页出参
    items: list[AuditLogOut] = []
    for log, actor in rows:
        # 详情转对象名称与说明，敏感键已过滤
        target_name, detail_text = _audit_detail_text(log.detail)
        # 操作人：有用户取姓名，有标识无用户是已删除，
        # 无标识是系统自动动作
        if actor is not None:
            actor_out = AuditActorOut(id=actor.id, name=_user_name(actor))
        elif log.actor_user_id:
            actor_out = AuditActorOut(
                id=log.actor_user_id, name="已删除用户"
            )
        else:
            actor_out = AuditActorOut(id="system", name="系统")
        # 来源端：平台列优先，历史空值取创建来源端再兜底
        log_platform = (
            log.platform
            if log.platform in PLATFORMS
            else _normalize_platform(log.created_platform)
        )
        # 拼一条审计出参
        items.append(
            AuditLogOut(
                id=log.id,
                actor=actor_out,
                action=log.action,
                targetType=log.target_type or None,
                targetId=log.target_id or None,
                targetName=target_name,
                detail=detail_text,
                platform=log_platform,
                createdAt=_iso_utc(log.created_at) or "",
            )
        )
    # 返回分页结果
    return PageResult(
        items=items, total=int(total), page=page, pageSize=page_size
    )


def _admin_conversation_out(
    # 会话行
    conv: Conversation,
    # 归属员工行，可为空（员工已删除）
    owner: User | None,
    # 当前分支未删除消息数
    message_count: int,
) -> AdminConversationOut:
    """组装应答审计会话出参。

    入参：conv 会话、owner 归属员工、message_count 消息数。
    返回值：AdminConversationOut，标题为空时按类型兜底。
    """
    # 标题兜底与聊天域一致：任务为新任务、聊天为新对话
    title = (conv.title or "").strip() or ("新任务" if conv.kind == "task" else "新对话")
    # 组装出参，员工已删除时姓名邮箱留空不编造
    return AdminConversationOut(
        id=conv.id,
        kind=conv.kind,
        title=title,
        owner=AdminConversationOwnerOut(
            id=conv.owner_user_id,
            name=_user_name(owner),
            email=owner.email if owner else "",
        ),
        deleted=conv.deleted_at is not None,
        messageCount=message_count,
        lastMessageAt=_iso_utc(conv.last_message_at),
        createdAt=_iso_utc(conv.created_at) or "",
        updatedAt=_iso_utc(conv.updated_at) or "",
        createdPlatform=conv.created_platform,
    )


async def list_admin_conversations(
    # 数据库会话
    session: AsyncSession,
    # 按员工标识筛选，可为空
    user_id: str | None,
    # 关键词：匹配标题、员工姓名或邮箱，可为空
    keyword: str | None,
    # 类型筛选 chat/task，可为空
    kind: str | None,
    # 起始日期上海自然日，可为空（与结束日都空时不限日期）
    from_date: date | None,
    # 结束日期上海自然日，可为空
    to_date: date | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一业务层归一化
    page_size: int,
) -> PageResult[AdminConversationOut]:
    """应答审计会话列表（管理员）：含已删除会话供追溯。

    入参：session 会话、user_id 员工、keyword 关键词、
    kind 类型、from_date/to_date 日期、page 页码、
    page_size 每页条数。返回值：分页会话，最近活跃倒序。
    """
    # 条件：含逻辑删除会话，不加 deleted 过滤
    conditions: list = []
    # 按员工精确筛选
    if user_id:
        conditions.append(Conversation.owner_user_id == user_id)
    # 按类型筛选
    if kind:
        conditions.append(Conversation.kind == kind)
    # 关键词匹配标题或员工姓名邮箱，方便按员工名搜索
    kw = (keyword or "").strip()
    if kw:
        like = f"%{kw}%"
        conditions.append(
            or_(
                Conversation.title.like(like),
                User.display_name.like(like),
                User.email.like(like),
            )
        )
    # 日期任一传了才按最近活跃时间过滤，口径同统计自然日
    if from_date is not None or to_date is not None:
        _, _, start_utc, end_utc = resolve_date_range(from_date, to_date)
        # 最近活跃时间为空时回落更新时间
        active_at = func.coalesce(Conversation.last_message_at, Conversation.updated_at)
        conditions.append(active_at >= start_utc)
        conditions.append(active_at < end_utc)
    # 总数：连员工表保证关键词条件可算
    total = (
        await session.execute(
            select(func.count(Conversation.id))
            .outerjoin(User, User.id == Conversation.owner_user_id)
            .where(*conditions)
        )
    ).scalar_one()
    # 每页条数归一化到五档
    size = normalize_page_size(page_size)
    # 本页会话连归属员工，最近活跃倒序
    rows = (
        await session.execute(
            select(Conversation, User)
            .outerjoin(User, User.id == Conversation.owner_user_id)
            .where(*conditions)
            .order_by(
                func.coalesce(Conversation.last_message_at, Conversation.updated_at).desc(),
                Conversation.id.desc(),
            )
            .offset(page_offset(page, size))
            .limit(size)
        )
    ).all()
    # 本页会话消息数一次聚合，避免逐条查询
    counts: dict[str, int] = {}
    if rows:
        count_rows = (
            await session.execute(
                select(Message.conversation_id, func.count(Message.id))
                .where(
                    Message.conversation_id.in_([c.id for c, _ in rows]),
                    Message.deleted_at.is_(None),
                    Message.superseded_at.is_(None),
                )
                .group_by(Message.conversation_id)
            )
        ).all()
        counts = {cid: int(n) for cid, n in count_rows}
    # 组装分页结果
    return PageResult(
        items=[_admin_conversation_out(c, u, counts.get(c.id, 0)) for c, u in rows],
        total=int(total),
        page=page,
        pageSize=size,
    )


async def get_admin_conversation_detail(
    # 数据库会话
    session: AsyncSession,
    # 当前管理员，查看审计落款
    admin: User,
    # 会话标识
    conversation_id: str,
    # 来源端请求头，可为空
    platform: str | None,
    # 操作 IP，可为空
    ip: str | None,
) -> AdminConversationDetailOut:
    """应答审计会话详情（管理员）：查看动作记审计。

    入参：session 会话、admin 管理员、conversation_id
    会话标识、platform 来源端、ip 操作 IP。
    返回值：会话加当前分支消息正序列表；会话不存在 404。
    审计详情只记归属员工与标题，不记消息正文。
    """
    # 查会话连归属员工，含已删除会话
    row = (
        await session.execute(
            select(Conversation, User)
            .outerjoin(User, User.id == Conversation.owner_user_id)
            .where(Conversation.id == conversation_id)
        )
    ).first()
    # 不存在返回 404，不泄露更多信息
    if row is None:
        raise ApiError(404, "not_found", "对话不存在")
    conv, owner = row
    # 当前分支未删除消息正序，封顶 500 条防超长会话拖垮响应
    messages = (
        await session.execute(
            select(Message)
            .where(
                Message.conversation_id == conv.id,
                Message.deleted_at.is_(None),
                Message.superseded_at.is_(None),
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(500)
        )
    ).scalars().all()
    # 查看留痕：谁看了谁的哪段对话，详情不记正文
    _audit(
        session,
        admin.id,
        "admin.conversation_view",
        _normalize_platform(platform),
        "conversation",
        conv.id,
        ip,
        {
            "conversationTitle": (conv.title or "").strip(),
            "ownerUserId": conv.owner_user_id,
            "ownerName": _user_name(owner),
            "messageCount": len(messages),
        },
    )
    # 审计与查看同事务提交
    await session.commit()
    # 组装详情出参
    return AdminConversationDetailOut(
        conversation=_admin_conversation_out(conv, owner, len(messages)),
        items=[
            AdminMessageOut(
                id=m.id,
                conversationId=m.conversation_id,
                role=m.role,
                content=m.content or "",
                status=m.status if m.role == "assistant" else None,
                rating=m.score,
                feedback=m.feedback,
                modelId=m.model_id,
                createdAt=_iso_utc(m.created_at) or "",
            )
            for m in messages
        ],
    )

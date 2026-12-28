"""自动化域业务层（automation）。

承载契约 docs/api/paths/automation.yaml 5 路径 7 接口业务：
我的定时任务列表、新建、修改、逻辑删除、启用暂停、立即
执行、执行记录；另含调度 worker 与聊天创建定时任务。
口径：每人上限默认 20 个、管理员在企业设置可调（启用与
暂停都计数、删除释放、超限 400 明示）；排期按
Asia/Shanghai 解释存 UTC，含 interval 每 N 分钟；暂停
到点不执行、恢复重算下次、删除逻辑删保留执行记录；
立即运行与定时执行同任务并发返回 409；执行以创建者
本人权限建任务会话（automation_id 关联）发指令，结果
只发一条 automation_done/automation_failed 通知，任务
会话自身的 task_done/task_failed 由聊天域对自动化会话
抑制，不重复通知；失败自动重试一次（同一执行记录、
第一次失败不通知），第二次失败才发失败通知；停机错过
的排期只补跑一次、其余跳过。防重复三层：到期推进
next_run_at 与建执行记录同一事务行锁、trigger_key 唯一
索引、执行租约 CAS 领取与终态 CAS 落定。跨域只走
auth/models/notifications/chat 业务层接口，chat 延迟
导入避免与聊天域聊天创建互相循环引用。
"""

# asyncio：调度巡检循环、执行任务与并发信号量
import asyncio
# logging：巡检与执行日志，只记标识与状态不记指令正文
import logging
# uuid：不透明字符串 ID 与手动触发唯一键
import uuid
# datetime/timedelta/timezone：UTC 时间计算
from datetime import datetime, timedelta, timezone

# SQLAlchemy 查询、计数、条件更新与组合条件
from sqlalchemy import func, or_, select, update
# SQLAlchemy 完整性异常：trigger_key 唯一冲突判定
from sqlalchemy.exc import IntegrityError
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置：worker 开关、巡检间隔、超时与重试延迟
from app.core.config import get_settings
# 数据库会话工厂，worker 与执行独立短事务使用
from app.core.database import async_session_factory
# 统一业务异常
from app.core.errors import ApiError
# 页码分页工具
from app.core.pagination import PageResult, normalize_page_size, page_offset
# 账号域模型：用户、企业设置（每人上限）、审计日志
from app.modules.auth.models import AuditLog, EnterpriseSettings, User
# 模型域内部接口：可用模型、公司指定判定、企业默认模型、
# Key 解密与地址复检（聊天抽取只用公司指定模型）
from app.modules.models.service import (
    decrypt_model_key,
    get_company_default_model,
    get_usable_model,
    model_company_designated,
    validate_saved_model_base_url,
)
# 通知域唯一写入口：结果通知与业务同一事务落库
from app.modules.notifications.service import create_notification
# 本域数据层模型
from app.modules.automation.models import Automation, AutomationRun
# 排期纯逻辑：计算、校验、上限、状态映射与抽取解析
from app.modules.automation.schedule import (
    advance_next_run,
    check_within_limit,
    compute_next_run,
    describe_schedule,
    format_local_time,
    normalize_limit,
    parse_extraction,
    run_status_out,
    validate_extraction,
    validate_schedule,
)
# 本域出入参模型
from app.modules.automation.schemas import (
    AutomationCreateIn,
    AutomationListOut,
    AutomationOut,
    AutomationRunOut,
    AutomationUpdateIn,
    ScheduleOut,
)

# 本模块日志器，只记标识状态不记指令与回答正文
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()
# 执行并发信号量，首次执行时按配置创建，防多任务同时打满模型
_execution_semaphore: asyncio.Semaphore | None = None
# 本进程执行任务集合，防任务被垃圾回收且便于日志追踪
_execution_tasks: set[asyncio.Task] = set()
# 单次执行最大尝试次数：首次加自动重试一次
MAX_ATTEMPTS = 2


class _RunFailure(Exception):
    """单次执行失败内部异常，携带重试与通知口径。

    retryable 为真且未用满尝试次数时自动重试一次且不发
    通知；notify 为假用于任务已删除、创建者停用等不应
    再打扰用户的终态。
    """

    def __init__(
        self,
        # 失败原因人话，落执行记录并进失败通知
        message: str,
        # 是否值得自动重试一次
        retryable: bool = True,
        # 最终失败是否发 automation_failed 通知
        notify: bool = True,
    ) -> None:
        """初始化执行失败，入参 message/retryable/notify，出参无。"""
        # 父类文本用失败原因
        super().__init__(message)
        # 保存失败原因
        self.message = message
        # 保存是否可重试
        self.retryable = retryable
        # 保存是否通知
        self.notify = notify


def _now() -> datetime:
    """取当前 UTC 时间 naive，与库表存储口径一致。

    返回值：去掉时区标记的 UTC 时间。
    """
    # UTC 取时后去时区标记落库
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀：aut 定时任务、run 执行记录、aud 审计
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀。返回值：前缀加下划线加十六进制
    随机串，总长不超过库表 36 字符。
    """
    # 随机串可用长度：总长 36 减前缀与下划线
    random_length = 36 - len(prefix) - 1
    return f"{prefix}_{uuid.uuid4().hex[:random_length]}"


def _normalize_platform(
    # 请求头来源端原始值，可为空
    platform: str | None,
) -> str:
    """归一化来源端，非法回落 desktop 保证落库非空。

    入参：platform 原始来源端。返回值：desktop/web/mobile。
    """
    # 去空格转小写校验枚举
    value = (platform or "").strip().lower()
    return value if value in ("desktop", "web", "mobile") else "desktop"


def _iso_utc(
    # 库内 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库内 UTC 时间转 ISO 8601 带时区字符串。

    入参：value 时间或 None。返回值：毫秒精度 Z 结尾
    字符串，空值返回 None 由接口层省略。
    """
    # 空值不下发
    if value is None:
        return None
    # 补 UTC 标记格式化，+00:00 换 Z
    aware = value.replace(tzinfo=timezone.utc)
    return aware.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _audit(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 操作人用户标识，后台执行为任务创建者
    actor_user_id: str,
    # 审计动作 automation. 前缀
    action: str,
    # 来源端
    platform: str,
    # 目标类型 automation/automation_run
    target_type: str,
    # 目标标识
    target_id: str,
    # 操作 IP，后台为空
    ip: str | None,
    # 审计详情，只记名称排期状态不记指令全文
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，调用方同事务提交。

    入参：session、actor_user_id、action、platform、
    target_type、target_id、ip、detail。返回值：无。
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
            target_id=target_id,
            platform=platform,
            ip_address=(ip or "")[:64] or None,
            detail=detail or {},
            created_at=now,
            updated_at=now,
            created_platform=platform,
            updated_platform=platform,
        )
    )


def _ensure_can_use(
    # 当前登录用户
    user: User,
) -> None:
    """校验用户可使用自动化业务接口。

    入参：user 当前用户。返回值：无。
    异常：首次强制改密未完成抛 403，与聊天域同一门禁。
    """
    # 首次改密标记未清拒绝
    if getattr(user, "must_change_password", 0):
        raise ApiError(403, "forbidden", "请先修改初始密码后再使用定时任务。")


def _not_found() -> ApiError:
    """构造统一定时任务 404，不泄露他人任务存在性。

    返回值：ApiError 404。
    """
    # 非本人与不存在同一响应
    return ApiError(404, "not_found", "定时任务不存在。")


def _schedule_dict(
    # 定时任务行
    row: Automation,
) -> dict:
    """把任务行排期列组装为归一化排期字典。

    入参：row 任务行。返回值：validate_schedule 同口径
    五键字典；旧数据 weekly 无 weekdays 时用旧 weekday
    单选列兜底，frequency 旧值 weekday 归一为 weekdays。
    """
    # 旧频率值兼容：001 注释曾写 weekday 单数
    frequency = "weekdays" if row.frequency == "weekday" else row.frequency
    # 每周多选：JSON 为准，旧单选列兜底
    weekdays = row.weekdays
    if frequency == "weekly" and not weekdays and 1 <= (row.weekday or 0) <= 7:
        weekdays = [int(row.weekday)]
    # 组装五键字典，不适用键为 None
    return {
        "frequency": frequency,
        "time": row.run_time,
        "weekdays": weekdays,
        "dayOfMonth": row.month_day if frequency == "monthly" else None,
        "intervalMinutes": row.interval_minutes if frequency == "interval" else None,
    }


def _apply_schedule(
    # 定时任务行，排期列将被覆盖
    row: Automation,
    # 已归一化排期字典
    schedule: dict,
) -> None:
    """把归一化排期写入任务行各列。

    入参：row 任务行、schedule 排期。返回值：无。
    旧 weekday 单选列同步写首个星期兼容旧查询。
    """
    # 频率与时刻
    row.frequency = schedule["frequency"]
    row.run_time = schedule.get("time")
    # 每周多选 JSON 与旧单选首项
    weekdays = schedule.get("weekdays") or []
    row.weekdays = list(weekdays) if weekdays else None
    row.weekday = int(weekdays[0]) if weekdays else 0
    # 每月几号与间隔分钟
    row.month_day = int(schedule["dayOfMonth"]) if schedule.get("dayOfMonth") else 0
    row.interval_minutes = schedule.get("intervalMinutes")


def _automation_out(
    # 定时任务行
    row: Automation,
) -> AutomationOut:
    """把任务行映射为契约 Automation 出参。

    入参：row 任务行。返回值：AutomationOut，暂停时
    nextRunAt 为 None 由接口层省略。
    """
    # 排期字典转出参结构
    schedule = _schedule_dict(row)
    return AutomationOut(
        id=row.id,
        name=row.name,
        prompt=row.prompt or "",
        schedule=ScheduleOut(**schedule),
        modelId=row.model_id or "",
        smartSearch=bool(row.smart_search),
        enabled=bool(row.enabled) and row.deleted_at is None,
        nextRunAt=_iso_utc(row.next_run_at) if row.enabled else None,
        lastRunAt=_iso_utc(row.last_run_at),
        lastStatus=run_status_out(row.last_status) if row.last_status else None,
        createdAt=_iso_utc(row.created_at) or "",
        platform=row.created_platform or "desktop",
    )


def _run_out(
    # 执行记录行
    row: AutomationRun,
) -> AutomationRunOut:
    """把执行记录行映射为契约 AutomationRun 出参。

    入参：row 执行记录。返回值：AutomationRunOut，状态
    经 run_status_out 映射历史 succeeded 为 success。
    """
    return AutomationRunOut(
        id=row.id,
        automationId=row.automation_id,
        status=run_status_out(row.status),
        conversationId=row.conversation_id,
        resultSummary=row.result_summary,
        errorMessage=row.error_message,
        startedAt=_iso_utc(row.started_at or row.created_at) or "",
        finishedAt=_iso_utc(row.finished_at),
    )


async def get_automation_limit(
    # 数据库会话
    session: AsyncSession,
) -> int:
    """取企业每人定时任务上限，管理员可调默认 20。

    入参：session 会话。返回值：上限整数；无企业设置行
    或值异常时回落默认 20（normalize_limit）。
    """
    # 查企业设置单行
    row = (
        await session.execute(
            select(EnterpriseSettings)
            .where(EnterpriseSettings.deleted_at.is_(None))
            .order_by(EnterpriseSettings.created_at.asc(), EnterpriseSettings.id.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    # 无行默认 20，有行归一化防脏数据
    return normalize_limit(row.automation_limit_per_user if row else None)


async def _owned_automation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，本人隔离依据
    user: User,
    # 定时任务标识
    automation_id: str,
    # 是否行锁，修改启停删除立即运行串行化用
    for_update: bool = False,
    # 是否含已逻辑删除，执行记录查询保留历史用
    include_deleted: bool = False,
) -> Automation:
    """取本人定时任务行，非本人或不存在统一 404。

    入参：session、user、automation_id、for_update、
    include_deleted。返回值：任务行。异常：404。
    """
    # 本人加标识条件，已删除默认排除
    conditions = [
        Automation.id == automation_id,
        Automation.owner_user_id == user.id,
    ]
    if not include_deleted:
        conditions.append(Automation.deleted_at.is_(None))
    # 组装查询，可选行锁
    query = select(Automation).where(*conditions)
    if for_update:
        query = query.with_for_update()
    # 执行取行
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise _not_found()
    return row


async def _validate_model(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，判个人模型归属
    user: User,
    # 选用模型标识
    model_id: str,
) -> None:
    """校验执行模型本人当前可用，不静默换模型。

    入参：session、user、model_id。返回值：无。
    异常：不可用抛 400 明示切换模型。
    """
    # 经模型域内部接口判定可用性（含类型与开关）
    model = await get_usable_model(session, user, model_id)
    if model is None:
        raise ApiError(
            400, "invalid_argument",
            "所选模型不可用，请切换模型后重试。",
            [{"field": "modelId", "message": "所选模型不可用"}],
        )


async def _create_row(
    # 数据库会话，调用方决定提交时机
    session: AsyncSession,
    # 创建者
    user: User,
    # 任务名称
    name: str,
    # 执行指令
    prompt: str,
    # 已归一化排期字典
    schedule: dict,
    # 执行模型标识
    model_id: str,
    # 是否联网搜索
    smart_search: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 创建来源：api 自动化页/chat 聊天创建，审计区分
    source: str,
) -> Automation:
    """创建定时任务行并记审计，只 add/flush 不提交。

    入参：session、user、name、prompt、schedule、model_id、
    smart_search、platform、ip、source。
    返回值：任务行，默认启用且下次执行已按上海排期算好。
    异常：超每人上限抛 400 明示上限、模型不可用抛 400；
    聊天创建与问答同一事务提交时复用本函数。
    """
    # 上限校验：未删除任务计数，启用暂停都计
    limit = await get_automation_limit(session)
    current_count = (
        await session.execute(
            select(func.count(Automation.id)).where(
                Automation.owner_user_id == user.id,
                Automation.deleted_at.is_(None),
            )
        )
    ).scalar_one()
    try:
        # 纯逻辑判定，超限 message 明示上限与出路
        check_within_limit(int(current_count or 0), limit)
    except ValueError as exc:
        raise ApiError(400, "invalid_argument", str(exc)) from None
    # 模型可用性校验
    await _validate_model(session, user, model_id)
    # 当前时间与任务行
    now = _now()
    row = Automation(
        id=_new_id("aut"),
        owner_user_id=user.id,
        name=name.strip()[:100],
        prompt=prompt.strip(),
        frequency=schedule["frequency"],
        run_time=schedule.get("time"),
        weekday=0,
        month_day=0,
        enabled=1,
        next_run_at=compute_next_run(schedule, now),
        last_run_at=None,
        model_id=model_id,
        smart_search=1 if smart_search else 0,
        interval_minutes=schedule.get("intervalMinutes"),
        weekdays=None,
        last_status=None,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 排期各列统一写入（含旧单选兼容列）
    _apply_schedule(row, schedule)
    # 加入会话并 flush 暴露约束问题，提交归调用方
    session.add(row)
    await session.flush()
    # 审计只记名称排期来源，不记指令全文
    _audit(
        session, user.id, "automation.create", platform,
        "automation", row.id, ip,
        {
            "name": row.name,
            "schedule": describe_schedule(schedule),
            "modelId": model_id,
            "smartSearch": bool(smart_search),
            "source": source,
        },
    )
    return row


async def list_automations(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 启用状态筛选，可为空看全部
    enabled: bool | None,
    # 页码从 1 开始
    page: int,
    # 每页条数五档之一
    page_size: int,
) -> AutomationListOut:
    """我的定时任务列表，页码分页。

    入参：session、user、enabled 筛选、page、page_size。
    返回值：AutomationListOut 分页加 automationLimitPerUser
    每人上限，启用中按下次执行升序在前、暂停在后，
    同组按创建时间倒序。
    """
    # 改密门禁
    _ensure_can_use(user)
    # 本人未删除条件加启用筛选
    conditions = [
        Automation.owner_user_id == user.id,
        Automation.deleted_at.is_(None),
    ]
    if enabled is not None:
        conditions.append(Automation.enabled == (1 if enabled else 0))
    # 总条数
    total = (
        await session.execute(
            select(func.count(Automation.id)).where(*conditions)
        )
    ).scalar_one()
    # 归一化分页参数
    normalized_size = normalize_page_size(page_size)
    normalized_page = max(1, page)
    # 本页查询：启用在前、下次执行近的在前、暂停沉底
    result = await session.execute(
        select(Automation)
        .where(*conditions)
        .order_by(
            Automation.enabled.desc(),
            Automation.next_run_at.is_(None).asc(),
            Automation.next_run_at.asc(),
            Automation.created_at.desc(),
            Automation.id.desc(),
        )
        .offset(page_offset(normalized_page, normalized_size))
        .limit(normalized_size)
    )
    # 组装分页出参，并下发每人上限供前端显示已用/上限
    return AutomationListOut(
        items=[_automation_out(row) for row in result.scalars().all()],
        total=int(total or 0),
        page=normalized_page,
        pageSize=normalized_size,
        automationLimitPerUser=await get_automation_limit(session),
    )


async def create_automation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 新建入参
    body: AutomationCreateIn,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> AutomationOut:
    """新建定时任务，默认启用，超上限 400 明示。

    入参：session、user、body、platform、ip。
    返回值：AutomationOut，含下次执行时间。
    """
    # 改密门禁与来源端归一化
    _ensure_can_use(user)
    platform_value = _normalize_platform(platform)
    # 建行与审计同一事务提交
    row = await _create_row(
        session, user, body.name, body.prompt, body.schedule.to_dict(),
        body.modelId, body.smartSearch, platform_value, ip, "api",
    )
    await session.commit()
    return _automation_out(row)


async def update_automation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 定时任务标识
    automation_id: str,
    # 修改入参，只传要改字段
    body: AutomationUpdateIn,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> AutomationOut:
    """修改定时任务名称指令排期模型或联网开关。

    入参：session、user、automation_id、body、platform、ip。
    返回值：修改后 AutomationOut。改排期后启用中重算下次
    执行，暂停中保持无下次时间、恢复时再算；改模型校验
    可用性；非本人 404。变更字段记审计。
    """
    # 改密门禁与来源端
    _ensure_can_use(user)
    platform_value = _normalize_platform(platform)
    # 行锁取本人任务串行化修改
    row = await _owned_automation(session, user, automation_id, for_update=True)
    # 本次传了的字段集合
    fields = body.model_fields_set
    # 变更字段名收集，审计用
    changed: list[str] = []
    if "name" in fields and body.name is not None:
        row.name = body.name
        changed.append("name")
    if "prompt" in fields and body.prompt is not None:
        row.prompt = body.prompt
        changed.append("prompt")
    if "modelId" in fields and body.modelId is not None:
        # 改模型先校验可用，不静默换
        await _validate_model(session, user, body.modelId)
        row.model_id = body.modelId
        changed.append("modelId")
    if "smartSearch" in fields and body.smartSearch is not None:
        row.smart_search = 1 if body.smartSearch else 0
        changed.append("smartSearch")
    if "schedule" in fields and body.schedule is not None:
        # 排期整体替换，启用中按当前时刻重算下次
        schedule = body.schedule.to_dict()
        _apply_schedule(row, schedule)
        row.next_run_at = (
            compute_next_run(schedule, _now()) if row.enabled else None
        )
        changed.append("schedule")
    # 有变更才刷更新标记并审计
    if changed:
        row.updated_at = _now()
        row.updated_platform = platform_value
        _audit(
            session, user.id, "automation.update", platform_value,
            "automation", row.id, ip, {"changedFields": changed},
        )
    # 提交并返回
    await session.commit()
    return _automation_out(row)


async def delete_automation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 定时任务标识
    automation_id: str,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> None:
    """逻辑删除定时任务，历史执行记录保留可查。

    入参：session、user、automation_id、platform、ip。
    返回值：无，接口返回 204。删除后不再执行并释放
    每人上限名额；正在执行的本次运行不强行中断，结果
    通知抑制（见执行终态口径）。非本人 404。
    """
    # 改密门禁与来源端
    _ensure_can_use(user)
    platform_value = _normalize_platform(platform)
    # 行锁取本人任务
    row = await _owned_automation(session, user, automation_id, for_update=True)
    # 逻辑删除并停用清下次时间，worker 不再捞取
    now = _now()
    row.deleted_at = now
    row.enabled = 0
    row.next_run_at = None
    row.updated_at = now
    row.updated_platform = platform_value
    # 审计记删除
    _audit(
        session, user.id, "automation.delete", platform_value,
        "automation", row.id, ip, {"name": row.name},
    )
    await session.commit()


async def set_automation_enabled(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 定时任务标识
    automation_id: str,
    # true 启用 false 暂停
    enabled: bool,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> AutomationOut:
    """启用或暂停定时任务。

    入参：session、user、automation_id、enabled、platform、ip。
    返回值：更新后 AutomationOut。暂停清下次时间到点不
    执行；恢复按当前时刻重算下次（错过的不补跑）；已是
    目标状态幂等返回不重算不刷审计。非本人 404。
    """
    # 改密门禁与来源端
    _ensure_can_use(user)
    platform_value = _normalize_platform(platform)
    # 行锁取本人任务
    row = await _owned_automation(session, user, automation_id, for_update=True)
    # 已是目标状态幂等返回
    if bool(row.enabled) == enabled:
        await session.commit()
        return _automation_out(row)
    # 切换状态：恢复重算下次，暂停清下次
    now = _now()
    row.enabled = 1 if enabled else 0
    row.next_run_at = (
        compute_next_run(_schedule_dict(row), now) if enabled else None
    )
    row.updated_at = now
    row.updated_platform = platform_value
    # 审计记启停
    _audit(
        session, user.id,
        "automation.enable" if enabled else "automation.pause",
        platform_value, "automation", row.id, ip, {"name": row.name},
    )
    await session.commit()
    return _automation_out(row)


async def list_automation_runs(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 定时任务标识
    automation_id: str,
    # 页码从 1 开始
    page: int,
    # 每页条数五档之一
    page_size: int,
) -> PageResult[AutomationRunOut]:
    """执行记录列表，时间倒序页码分页。

    入参：session、user、automation_id、page、page_size。
    返回值：PageResult。任务已逻辑删除仍可查历史记录；
    非本人或不存在 404。
    """
    # 改密门禁
    _ensure_can_use(user)
    # 校验本人任务，含已删除保留历史可查
    await _owned_automation(session, user, automation_id, include_deleted=True)
    # 本任务未删除执行记录条件
    conditions = [
        AutomationRun.automation_id == automation_id,
        AutomationRun.deleted_at.is_(None),
    ]
    # 总条数
    total = (
        await session.execute(
            select(func.count(AutomationRun.id)).where(*conditions)
        )
    ).scalar_one()
    # 归一化分页
    normalized_size = normalize_page_size(page_size)
    normalized_page = max(1, page)
    # 本页记录倒序
    result = await session.execute(
        select(AutomationRun)
        .where(*conditions)
        .order_by(
            AutomationRun.created_at.desc(), AutomationRun.id.desc()
        )
        .offset(page_offset(normalized_page, normalized_size))
        .limit(normalized_size)
    )
    return PageResult(
        items=[_run_out(row) for row in result.scalars().all()],
        total=int(total or 0),
        page=normalized_page,
        pageSize=normalized_size,
    )


async def _has_running_run(
    # 数据库会话
    session: AsyncSession,
    # 定时任务标识
    automation_id: str,
) -> bool:
    """判断任务是否已有执行中记录（含等待重试）。

    入参：session、automation_id。返回值：有 running
    记录为 True，立即运行据此 409、到期据此跳过本档。
    """
    # 查任一 running 记录
    found = (
        await session.execute(
            select(AutomationRun.id)
            .where(
                AutomationRun.automation_id == automation_id,
                AutomationRun.status == "running",
                AutomationRun.deleted_at.is_(None),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return found is not None


async def run_automation_now(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 定时任务标识
    automation_id: str,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> AutomationRunOut:
    """立即执行一次，不影响原排期，接口返回 202。

    入参：session、user、automation_id、platform、ip。
    返回值：AutomationRunOut，status 为 running。
    口径：暂停中的任务也可立即运行（用户显式触发）；
    已有执行中记录抛 409 防并发；worker 开关只管定时
    巡检，立即运行在本进程直接调度执行。非本人 404。
    """
    # 改密门禁与来源端
    _ensure_can_use(user)
    platform_value = _normalize_platform(platform)
    # 行锁取本人任务串行化触发判定
    row = await _owned_automation(session, user, automation_id, for_update=True)
    # 已有执行中拒绝重复触发
    if await _has_running_run(session, row.id):
        raise ApiError(
            409, "conflict", "该定时任务正在执行中，请等本次完成后再试。"
        )
    # 建手动执行记录，trigger_key 随机唯一
    now = _now()
    run = AutomationRun(
        id=_new_id("run"),
        automation_id=row.id,
        conversation_id=None,
        trigger_type="manual",
        status="running",
        error_message=None,
        started_at=now,
        finished_at=None,
        assistant_message_id=None,
        result_summary=None,
        trigger_key=f"manual:{uuid.uuid4().hex}",
        attempt_count=0,
        next_retry_at=None,
        lease_until=None,
        notified_at=None,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform_value,
        updated_platform=platform_value,
    )
    session.add(run)
    # 任务最近执行时间刷新，不动 next_run_at 原排期
    row.last_run_at = now
    row.updated_at = now
    row.updated_platform = platform_value
    # 审计记手动触发
    _audit(
        session, user.id, "automation.run_now", platform_value,
        "automation_run", run.id, ip, {"automationId": row.id},
    )
    await session.commit()
    # 本进程调度执行，租约 CAS 防与巡检重复领取
    start_execution(run.id)
    return _run_out(run)


def start_execution(
    # 执行记录标识
    run_id: str,
) -> None:
    """在本进程调度一次执行尝试。

    入参：run_id 执行记录。返回值：无。执行内部以租约
    CAS 领取，重复调度只有一处真正执行。
    """
    # 创建执行任务并登记集合防回收
    task = asyncio.create_task(execute_run(run_id))
    _execution_tasks.add(task)
    # 完成自动移除登记
    task.add_done_callback(_execution_tasks.discard)


async def _claim_run(
    # 执行记录标识
    run_id: str,
) -> tuple[AutomationRun, Automation, User] | None:
    """以租约 CAS 领取一次执行尝试。

    入参：run_id。返回值：(执行记录, 任务, 创建者)；
    已被领取、未到重试时间、尝试用满或记录不存在返回
    None。领取成功 attempt_count 加一、lease_until 设为
    当前加执行超时，进程死亡后巡检靠租约过期恢复。
    """
    # 当前时间与租约到期
    now = _now()
    lease_until = now + timedelta(
        seconds=max(60, settings.automation_run_timeout_seconds)
    )
    async with async_session_factory() as session:
        # CAS：仍 running、租约空或过期、重试已到期、未用满
        result = await session.execute(
            update(AutomationRun)
            .where(
                AutomationRun.id == run_id,
                AutomationRun.status == "running",
                AutomationRun.deleted_at.is_(None),
                AutomationRun.attempt_count < MAX_ATTEMPTS,
                or_(
                    AutomationRun.lease_until.is_(None),
                    AutomationRun.lease_until < now,
                ),
                or_(
                    AutomationRun.next_retry_at.is_(None),
                    AutomationRun.next_retry_at <= now,
                ),
            )
            .values(
                attempt_count=AutomationRun.attempt_count + 1,
                lease_until=lease_until,
                next_retry_at=None,
                updated_at=now,
            )
        )
        # 未领取到说明别处在跑或条件不满足
        if not result.rowcount:
            await session.rollback()
            return None
        await session.commit()
        # 重读执行记录、任务与创建者
        run = (
            await session.execute(
                select(AutomationRun).where(AutomationRun.id == run_id)
            )
        ).scalar_one()
        automation = (
            await session.execute(
                select(Automation).where(Automation.id == run.automation_id)
            )
        ).scalar_one_or_none()
        # 任务行不存在属数据异常，按失败终态处理由调用方兜底
        if automation is None:
            return None
        owner = (
            await session.execute(
                select(User).where(User.id == automation.owner_user_id)
            )
        ).scalar_one_or_none()
        if owner is None:
            return None
        # 返回三行快照，expire_on_commit=False 可跨会话读字段
        return run, automation, owner


def _summarize(
    # 回答全文
    content: str,
) -> str:
    """取回答开头作结果摘要。

    入参：content 回答全文。返回值：去空白合并后前
    200 字，空回答返回占位文案。
    """
    # 合并连续空白成单空格
    compact = " ".join((content or "").split())
    return compact[:200] or "任务已完成，点开会话查看结果。"


async def _execute_attempt(
    # 执行记录行快照
    run: AutomationRun,
    # 定时任务行快照
    automation: Automation,
    # 创建者行快照，以本人权限执行
    owner: User,
) -> tuple[str, str, str]:
    """执行一次尝试：建任务会话发指令并等回答终态。

    入参：run、automation、owner。返回值：(结果会话 ID,
    回答消息 ID, 结果摘要)。异常：_RunFailure 携带失败
    原因与重试通知口径。任务会话 automation_id 关联本
    任务，聊天域据此抑制 task 通知只留 automation 通知；
    指令本身即使像建定时任务也不会递归创建（聊天域对
    自动化会话不走聊天创建分支）。
    """
    # 任务已删除：不再执行不通知打扰
    if automation.deleted_at is not None:
        raise _RunFailure("定时任务已删除，本次执行已取消。", retryable=False, notify=False)
    # 创建者停用或注销：自动暂停任务且不通知
    if owner.status != "active" or owner.deleted_at is not None:
        async with async_session_factory() as session:
            # 暂停任务清下次时间，恢复账号后需手动启用
            await session.execute(
                update(Automation)
                .where(Automation.id == automation.id)
                .values(enabled=0, next_run_at=None, updated_at=_now())
            )
            await session.commit()
        raise _RunFailure(
            "创建者账号已停用，定时任务已自动暂停。",
            retryable=False, notify=False,
        )
    # 延迟导入聊天域，避免与聊天创建分支循环引用
    from app.modules.chat import service as chat_service
    from app.modules.chat.schemas import CreateConversationIn, SendMessageIn

    # 建任务会话并关联 automation_id，标题用任务名
    async with async_session_factory() as session:
        try:
            conversation = await chat_service.create_conversation(
                session, owner,
                CreateConversationIn(kind="task", title=automation.name[:100]),
                automation.created_platform or "desktop", None,
                automation_id=automation.id,
            )
        except ApiError as exc:
            # 创建者待改密等门禁失败不可重试，终态通知说明
            raise _RunFailure(exc.message, retryable=False) from None
    # 记录结果会话供失败时也能点开查看
    async with async_session_factory() as session:
        await session.execute(
            update(AutomationRun)
            .where(AutomationRun.id == run.id)
            .values(conversation_id=conversation.id, updated_at=_now())
        )
        await session.commit()
    # 以创建者本人权限发送执行指令，智能搜索按任务开关
    async with async_session_factory() as session:
        try:
            sent = await chat_service.send_message(
                session, owner, conversation.id,
                SendMessageIn(
                    content=automation.prompt or "",
                    modelId=automation.model_id or "",
                    clientRequestId=f"auto-{run.id[-20:]}-{run.attempt_count}",
                    deepThinking=False,
                    smartSearch=bool(automation.smart_search),
                    permissionMode="default",
                    workspaceName=None,
                    attachmentIds=None,
                    replyToMessageId=None,
                    confirmationOptionId=None,
                ),
                automation.created_platform or "desktop", None,
            )
        except ApiError as exc:
            # 模型不可用等发送前失败，可重试一次等配置恢复
            raise _RunFailure(exc.message, retryable=True) from None
    # 等回答终态，超时按执行超时配置
    terminal = await chat_service.wait_message_terminal(
        sent.assistantMessageId,
        timeout_seconds=max(60, settings.automation_run_timeout_seconds),
    )
    # 等待确认不是交付：如需联网未开智能搜索，明确失败
    if terminal.get("confirmation"):
        raise _RunFailure(
            "本次执行需要人工确认才能继续，请点开结果会话处理，"
            "或修改任务指令与智能搜索开关后重试。",
            retryable=False,
        )
    # 回答失败或被停止
    if terminal.get("status") != "completed":
        raise _RunFailure(
            terminal.get("errorMessage") or "模型生成失败，请稍后重试或切换模型。",
            retryable=True,
        )
    # 成功返回会话、回答与摘要
    return (
        conversation.id,
        sent.assistantMessageId,
        _summarize(str(terminal.get("content") or "")),
    )


async def _schedule_retry(
    # 执行记录标识
    run_id: str,
    # 失败原因人话
    error_message: str,
) -> bool:
    """把失败执行排入自动重试，第一次失败不发通知。

    入参：run_id、error_message。返回值：成功排入 True；
    已终态或尝试用满 False。重试到期由巡检或本进程
    延迟任务重新领取，同一记录 attempt_count 计数。
    """
    # 重试时刻：当前加配置延迟
    now = _now()
    retry_at = now + timedelta(
        seconds=max(5, settings.automation_retry_delay_seconds)
    )
    async with async_session_factory() as session:
        # CAS：仍 running 且未用满尝试才排重试并清租约
        result = await session.execute(
            update(AutomationRun)
            .where(
                AutomationRun.id == run_id,
                AutomationRun.status == "running",
                AutomationRun.attempt_count < MAX_ATTEMPTS,
            )
            .values(
                error_message=error_message[:1000],
                next_retry_at=retry_at,
                lease_until=None,
                updated_at=now,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def _finalize_run(
    # 执行记录标识
    run_id: str,
    # 是否成功
    success: bool,
    # 结果摘要，成功时有
    summary: str | None,
    # 失败原因，失败时有
    error_message: str | None,
    # 结果会话标识，可为空
    conversation_id: str | None,
    # 回答消息标识，可为空
    assistant_message_id: str | None,
    # 是否发结果通知，删除停用等场景为假
    notify: bool = True,
) -> None:
    """落定执行终态并只发一条结果通知。

    入参：run_id、success、summary、error_message、
    conversation_id、assistant_message_id、notify。
    返回值：无。终态 CAS 保证只落一次；通知与终态同一
    事务且 notified_at 标记防重复；任务 last_status 与
    last_run_at 同步更新；审计记最终成败。
    """
    # 当前时间
    now = _now()
    async with async_session_factory() as session:
        # 行锁取执行记录串行化终态
        run = (
            await session.execute(
                select(AutomationRun)
                .where(AutomationRun.id == run_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        # 不存在或已终态直接返回，防重复通知
        if run is None or run.status != "running":
            await session.rollback()
            return
        # 取任务行更新最近状态
        automation = (
            await session.execute(
                select(Automation)
                .where(Automation.id == run.automation_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        # 落终态字段
        run.status = "success" if success else "failed"
        run.result_summary = summary[:500] if summary else None
        run.error_message = error_message[:1000] if error_message else None
        if conversation_id:
            run.conversation_id = conversation_id
        if assistant_message_id:
            run.assistant_message_id = assistant_message_id
        run.finished_at = now
        run.next_retry_at = None
        run.lease_until = None
        run.updated_at = now
        # 任务最近执行状态同步
        if automation is not None:
            automation.last_status = run.status
            automation.last_run_at = run.started_at or now
            automation.updated_at = now
        # 结果通知只发一条：未发过、允许通知、任务存在且
        # 未被删除（执行中删除终态不打扰用户）
        if (
            notify and automation is not None
            and automation.deleted_at is None
            and run.notified_at is None
        ):
            # 跳转目标优先结果会话，无会话定位到任务本身
            target_type = "conversation" if run.conversation_id else "automation"
            target_id = run.conversation_id or automation.id
            if success:
                create_notification(
                    session, automation.owner_user_id, "automation_done",
                    f"定时任务已完成：{automation.name}",
                    summary or "点开查看执行结果。",
                    target_type, target_id, automation.created_platform,
                )
            else:
                create_notification(
                    session, automation.owner_user_id, "automation_failed",
                    f"定时任务执行失败：{automation.name}",
                    error_message or "点开查看失败原因。",
                    target_type, target_id, automation.created_platform,
                )
            # 标记已通知与通知同事务提交
            run.notified_at = now
        # 审计记最终成败，操作人记任务创建者
        if automation is not None:
            _audit(
                session, automation.owner_user_id,
                "automation.run_success" if success else "automation.run_failed",
                automation.created_platform or "desktop",
                "automation_run", run.id, None,
                {"automationId": automation.id, "attempts": run.attempt_count},
            )
        await session.commit()


async def execute_run(
    # 执行记录标识
    run_id: str,
) -> None:
    """执行一条执行记录的一次尝试，失败自动重试一次。

    入参：run_id。返回值：无，异常内部收口为执行失败
    终态或重试排期，不向上抛打断巡检循环。并发受配置
    信号量限制，防多任务同时打满模型服务。
    """
    # 全局信号量按配置懒创建
    global _execution_semaphore
    if _execution_semaphore is None:
        _execution_semaphore = asyncio.Semaphore(
            max(1, settings.automation_max_concurrency)
        )
    # 领取尝试，领不到说明别处在跑或未到期
    claimed = await _claim_run(run_id)
    if claimed is None:
        return
    run, automation, owner = claimed
    # 并发闸门内真正执行
    async with _execution_semaphore:
        try:
            # 执行尝试拿结果
            conversation_id, assistant_id, summary = await _execute_attempt(
                run, automation, owner
            )
        except _RunFailure as failure:
            # 可重试且未用满：排重试不通知，延迟后本进程再试
            if failure.retryable and run.attempt_count < MAX_ATTEMPTS:
                if await _schedule_retry(run.id, failure.message):
                    logger.info(
                        "自动化执行失败待重试 run_id=%s attempt=%s",
                        run.id, run.attempt_count,
                    )
                    # 延迟任务兜底：worker 关闭时手动运行也能重试，
                    # 与巡检重复调度靠租约 CAS 只跑一处
                    async def _delayed_retry() -> None:
                        """延迟后重新调度同一执行记录重试。"""
                        # 等重试延迟到期
                        await asyncio.sleep(
                            max(5, settings.automation_retry_delay_seconds) + 1
                        )
                        await execute_run(run.id)

                    # 登记延迟任务防回收
                    retry_task = asyncio.create_task(_delayed_retry())
                    _execution_tasks.add(retry_task)
                    retry_task.add_done_callback(_execution_tasks.discard)
                    return
            # 不可重试或已用满：落失败终态并通知一条
            await _finalize_run(
                run.id, False, None, failure.message,
                None, None, notify=failure.notify,
            )
            return
        except TimeoutError:
            # 等结果超时：可重试一次，生成本身不被取消，
            # 重试建新会话旧会话保留可查
            if run.attempt_count < MAX_ATTEMPTS and await _schedule_retry(
                run.id, "执行超时，已自动重试一次。"
            ):
                return
            await _finalize_run(
                run.id, False, None,
                "执行超时，自动重试后仍未完成，请简化指令或切换模型。",
                None, None,
            )
            return
        except Exception:  # noqa: BLE001 - 执行兜底不能打断巡检
            # 未预料异常只记日志类别，终态给人话原因
            logger.exception("自动化执行未预料异常 run_id=%s", run.id)
            if run.attempt_count < MAX_ATTEMPTS and await _schedule_retry(
                run.id, "执行出现内部错误，已自动重试一次。"
            ):
                return
            await _finalize_run(
                run.id, False, None,
                "执行出现内部错误，请稍后重试或联系管理员查看日志。",
                None, None,
            )
            return
    # 成功落终态并发完成通知一条
    await _finalize_run(
        run.id, True, summary, None, conversation_id, assistant_id
    )


async def _recover_stale_runs() -> list[str]:
    """恢复租约过期的执行中记录，重启后不卡死。

    返回值：排入重试待调度的执行记录标识列表。口径：
    租约过期判定原进程已死或超时，未用满尝试排立即
    重试，用满落失败终态并发失败通知；正常执行中租约
    未过期不打扰。
    """
    # 当前时间
    now = _now()
    # 待调度重试标识
    retry_ids: list[str] = []
    async with async_session_factory() as session:
        # 查租约过期仍 running 的记录
        result = await session.execute(
            select(AutomationRun)
            .where(
                AutomationRun.status == "running",
                AutomationRun.lease_until.is_not(None),
                AutomationRun.lease_until < now,
                AutomationRun.deleted_at.is_(None),
            )
            .order_by(AutomationRun.lease_until.asc())
            .limit(max(1, settings.automation_patrol_batch_size))
        )
        stale_runs = list(result.scalars().all())
        # 逐条恢复：未用满排重试，用满稍后落失败
        exhausted_ids: list[str] = []
        for run in stale_runs:
            if run.attempt_count < MAX_ATTEMPTS:
                run.next_retry_at = now
                run.lease_until = None
                run.error_message = "执行中断（服务重启或超时），已自动重试一次。"
                run.updated_at = now
                retry_ids.append(run.id)
            else:
                exhausted_ids.append(run.id)
        await session.commit()
    # 用满尝试的落失败终态并通知
    for run_id in exhausted_ids:
        await _finalize_run(
            run_id, False, None,
            "执行超时或服务重启中断，自动重试后仍未完成。",
            None, None,
        )
    return retry_ids


async def _claim_due_automations() -> list[str]:
    """捞取到期任务并建执行记录，推进下次排期。

    返回值：新建待执行记录标识列表。防重复：逐任务行锁
    复核到期、推进 next_run_at 与建记录同一事务、
    trigger_key 唯一索引兜底；已有执行中则跳过本档只
    推进排期不补跑；创建者停用自动暂停不执行。
    """
    # 当前时间与本轮批量上限
    now = _now()
    batch = max(1, settings.automation_patrol_batch_size)
    # 先查到期任务标识，逐个独立事务领取防一坏全坏
    async with async_session_factory() as session:
        result = await session.execute(
            select(Automation.id)
            .where(
                Automation.enabled == 1,
                Automation.deleted_at.is_(None),
                Automation.next_run_at.is_not(None),
                Automation.next_run_at <= now,
            )
            .order_by(Automation.next_run_at.asc())
            .limit(batch)
        )
        due_ids = list(result.scalars().all())
    # 新建执行记录标识
    claimed_ids: list[str] = []
    for automation_id in due_ids:
        try:
            async with async_session_factory() as session:
                # 行锁跳过被别处锁住的任务，多 worker 不重复
                automation = (
                    await session.execute(
                        select(Automation)
                        .where(Automation.id == automation_id)
                        .with_for_update(skip_locked=True)
                    )
                ).scalar_one_or_none()
                # 已被处理、暂停、删除或未到期则跳过
                if (
                    automation is None
                    or not automation.enabled
                    or automation.deleted_at is not None
                    or automation.next_run_at is None
                    or automation.next_run_at > now
                ):
                    await session.rollback()
                    continue
                # 本次排期时刻，推进与唯一键锚点
                scheduled_at = automation.next_run_at
                # 创建者停用自动暂停，不建执行记录
                owner = (
                    await session.execute(
                        select(User).where(User.id == automation.owner_user_id)
                    )
                ).scalar_one_or_none()
                if owner is None or owner.status != "active" or owner.deleted_at is not None:
                    automation.enabled = 0
                    automation.next_run_at = None
                    automation.updated_at = now
                    _audit(
                        session, automation.owner_user_id,
                        "automation.auto_pause", "desktop",
                        "automation", automation.id, None,
                        {"reason": "owner_disabled"},
                    )
                    await session.commit()
                    continue
                # 推进下次排期：错过整档跳过只补跑本次
                schedule = validate_schedule(_schedule_dict(automation))
                automation.next_run_at = advance_next_run(
                    schedule, scheduled_at, now
                )
                automation.last_run_at = scheduled_at
                automation.updated_at = now
                # 已有执行中跳过本档，只推进不建记录不补跑
                if await _has_running_run(session, automation.id):
                    logger.info(
                        "自动化到期但已有执行中，跳过本档 automation_id=%s",
                        automation.id,
                    )
                    await session.commit()
                    continue
                # 建执行记录，trigger_key 含排期时刻唯一
                run = AutomationRun(
                    id=_new_id("run"),
                    automation_id=automation.id,
                    conversation_id=None,
                    trigger_type="schedule",
                    status="running",
                    error_message=None,
                    started_at=now,
                    finished_at=None,
                    assistant_message_id=None,
                    result_summary=None,
                    trigger_key=f"schedule:{scheduled_at.isoformat()}",
                    attempt_count=0,
                    next_retry_at=None,
                    lease_until=None,
                    notified_at=None,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    created_platform="desktop",
                    updated_platform="desktop",
                )
                session.add(run)
                await session.commit()
                claimed_ids.append(run.id)
        except IntegrityError:
            # trigger_key 唯一冲突：别处已建同一档记录，跳过
            logger.info(
                "自动化到期记录已存在跳过 automation_id=%s", automation_id
            )
        except Exception:  # noqa: BLE001 - 单任务坏不拖垮整轮巡检
            logger.exception(
                "自动化到期领取失败 automation_id=%s", automation_id
            )
    return claimed_ids


async def _due_retry_ids() -> list[str]:
    """查重试到期且未被领取的执行记录标识。

    返回值：标识列表，执行时租约 CAS 再防重复。
    """
    # 当前时间
    now = _now()
    async with async_session_factory() as session:
        result = await session.execute(
            select(AutomationRun.id)
            .where(
                AutomationRun.status == "running",
                AutomationRun.next_retry_at.is_not(None),
                AutomationRun.next_retry_at <= now,
                AutomationRun.attempt_count < MAX_ATTEMPTS,
                AutomationRun.deleted_at.is_(None),
                or_(
                    AutomationRun.lease_until.is_(None),
                    AutomationRun.lease_until < now,
                ),
            )
            .order_by(AutomationRun.next_retry_at.asc())
            .limit(max(1, settings.automation_patrol_batch_size))
        )
        return list(result.scalars().all())


async def patrol_once() -> list[str]:
    """巡检一轮：恢复中断、捞到期、捞重试到期。

    返回值：待调度执行记录标识列表（去重）。服务重启后
    第一轮即恢复存量：到期任务补跑一次、租约过期记录
    重试或落失败、等待重试到期继续。
    """
    # 三类待执行标识合并去重保序
    claimed: list[str] = []
    for run_id in (
        await _recover_stale_runs()
        + await _claim_due_automations()
        + await _due_retry_ids()
    ):
        if run_id not in claimed:
            claimed.append(run_id)
    return claimed


async def run_patrol_loop() -> None:
    """调度巡检后台循环，main 生命周期启动。

    返回值：无，进程关闭时被取消。启动先巡检一轮恢复
    存量，之后按配置间隔巡检；单轮异常只记日志不退出。
    多实例部署只在一台开启 automation_worker_enabled，
    防重复另有行锁唯一键租约三层兜底。
    """
    # 巡检间隔下限保护
    interval = max(5, settings.automation_patrol_interval_seconds)
    logger.info("自动化调度巡检 worker 已启动 interval=%ss", interval)
    while True:
        try:
            # 巡检一轮并调度待执行记录
            for run_id in await patrol_once():
                start_execution(run_id)
        except asyncio.CancelledError:
            # 进程关闭正常取消，向上抛收尾
            raise
        except Exception:  # noqa: BLE001 - 巡检不能因一轮失败退出
            logger.exception("自动化巡检一轮失败，下一轮继续")
        # 等下一轮
        await asyncio.sleep(interval)


async def handle_chat_create(
    # 数据库会话，与聊天问答同一事务，建行不单独提交
    session: AsyncSession,
    # 当前用户，任务归本人
    user: User,
    # 用户原话，含排期与每次要做的事
    content: str,
    # 本轮聊天选用模型标识，抽取与执行模型候选
    model_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> str:
    """聊天里创建定时任务：语义命中后结构化抽取并创建。

    入参：session、user、content、model_id、platform、ip。
    返回值：聊天回复文案，创建成功确认名称排期下次执行，
    不确定追问补齐，超上限或无公司指定模型明示出路。
    口径：意图判定已由 Embedding 语义路由完成，本函数不
    做关键词判断；抽取只发给公司指定 chat 模型（本轮
    选用模型已指定优先，否则企业默认指定模型），无指定
    模型不外发原话、明示去自动化页手动建；抽取不确定
    只追问绝不乱建；创建与聊天问答同一事务提交。
    """
    # 选抽取模型：本轮选用且公司指定优先
    selected = await get_usable_model(session, user, model_id)
    extraction_model = None
    if selected is not None and model_company_designated(selected):
        extraction_model = selected
    else:
        # 企业默认模型已指定才可抽取
        default_model = await get_company_default_model(session)
        if default_model is not None and model_company_designated(default_model):
            extraction_model = default_model
    # 无公司指定模型不外发原话，明示手动建出路
    if extraction_model is None:
        return (
            "还没有可处理公司内部资料的公司指定模型，我不能把这句话"
            "发给未指定模型抽取排期，暂时没有创建定时任务。"
            "请去自动化页手动新建，或请管理员把一个企业模型标记为公司指定后再试。"
        )
    # 抽取系统指令：只输出 JSON，不确定自报并追问一句
    system_prompt = (
        "你是定时任务结构化抽取器。把用户一句话抽取为 JSON，"
        "只输出一个 JSON 对象，不要解释。字段：confident 布尔、"
        "name 任务名（100 字内）、prompt 每次执行时要 AI 做的事"
        "（必须去掉每天几点等排期表述，只保留到点要交付的事，"
        "如提醒类只写提醒我点外卖）、schedule 排期对象、"
        "smartSearch 布尔（用户明确要求联网查最新外部信息才 true）、"
        "question 不确定时的一句追问。schedule.frequency 只能是 "
        "daily（每天）、weekdays（工作日）、weekly（每周指定几天）、"
        "monthly（每月几号）、interval（每 N 分钟）；daily/weekdays/"
        "weekly/monthly 必须有 time（HH:mm，上海时间）；weekly 必须有 "
        "weekdays 数组（1 周一到 7 周日）；monthly 必须有 dayOfMonth；"
        "interval 必须有 intervalMinutes（5 到 10080，每小时为 60）。"
        "排期、时刻或每次要做的事任一不明确时 confident=false 并在 "
        "question 里只问缺失的一项，绝不猜测补齐。"
        f"当前上海时间：{format_local_time(_now())}。"
    )
    try:
        # 地址复检、Key 解密与非流式收集抽取文本
        base_url = await validate_saved_model_base_url(extraction_model)
        api_key = decrypt_model_key(extraction_model)
        # 延迟导入生成层，避免模块加载期跨域耦合
        from app.modules.chat.generation import collect_model_text

        text, _usage = await collect_model_text(
            extraction_model, base_url, api_key,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
        )
    except Exception:  # noqa: BLE001 - 抽取失败明示不乱建
        # 只记模型标识不记原话与 Key
        logger.info(
            "聊天创建定时任务抽取失败 model_id=%s", extraction_model.id
        )
        return (
            "抽取排期时模型调用失败，暂时没有创建定时任务。"
            "请稍后重试，或去自动化页手动新建。"
        )
    # 解析并校验抽取结果，不确定只追问
    fields, question = validate_extraction(parse_extraction(text))
    if fields is None:
        return f"{question}也可以去自动化页手动新建。"
    try:
        # 建行与聊天问答同一事务，执行模型用本轮选用模型
        row = await _create_row(
            session, user, fields["name"], fields["prompt"],
            fields["schedule"], model_id, fields["smartSearch"],
            platform, ip, "chat",
        )
    except ApiError as exc:
        # 超上限等业务拒绝明示，未创建
        return f"{exc.message}暂时没有创建定时任务。"
    # 成功确认：名称、排期人话、下次执行上海时间、联网口径
    return (
        f"已创建定时任务「{row.name}」：{describe_schedule(fields['schedule'])}"
        f"执行，下次执行 {format_local_time(row.next_run_at)}（上海时间），"
        f"{'会联网搜索' if fields['smartSearch'] else '只查内部资料不联网'}。"
        "到点结果会推送到聊天并通知你，可在自动化页暂停、修改或删除。"
    )

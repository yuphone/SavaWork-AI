"""自动化排期纯逻辑（automation.schedule）。

只依赖标准库，不查库、不调用模型，供业务层计算下次执行
时间、校验排期与聊天抽取结果，单元测试可直接验证。
时区口径：排期时刻按 Asia/Shanghai（企业所在时区）解释，
库表 next_run_at 等时间一律存 UTC naive datetime，与全站
口径一致；本模块入参出参均为 UTC naive datetime。
频率口径：daily 每天、weekdays 工作日（周一至周五）、
weekly 每周指定多天、monthly 每月指定日期（无此日期的
月份在月末执行）、interval 每 N 分钟（5 到 10080 分钟，
如每小时填 60）。停机错过的排期只补跑一次：推进下次
时间时跳过全部已错过时刻，不逐个补跑积压。
"""

# calendar：每月天数计算，monthly 月末钳制用
import calendar
# json：聊天抽取模型返回的 JSON 解析
import json
# re：执行时刻 HH:mm 格式校验
import re
# datetime/timedelta/timezone：UTC 与上海时区时间计算
from datetime import datetime, timedelta, timezone
# zoneinfo.ZoneInfo：Asia/Shanghai 时区规则
from zoneinfo import ZoneInfo

# 企业排期时区：全部排期时刻按上海时间解释
SCHEDULE_TIMEZONE = ZoneInfo("Asia/Shanghai")
# 全部频率取值，与契约 Schedule.frequency 枚举一致
FREQUENCIES = ("daily", "weekdays", "weekly", "monthly", "interval")
# interval 最小间隔分钟：防分钟级任务打满模型与通知
INTERVAL_MIN_MINUTES = 5
# interval 最大间隔分钟：7 天，更长周期用 weekly/monthly 表达
INTERVAL_MAX_MINUTES = 10080
# 每人定时任务上限默认值：管理员未调整时每人 20 个
DEFAULT_AUTOMATION_LIMIT_PER_USER = 20
# 管理员可调上限范围：1 到 1000，防误填 0 全员禁用或天文数字
AUTOMATION_LIMIT_MIN = 1
# 管理员可调上限最大值
AUTOMATION_LIMIT_MAX = 1000
# 执行时刻格式：24 小时制 HH:mm
_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# 星期中文名：1 周一到 7 周日，排期人话描述用
_WEEKDAY_NAMES = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}


def validate_schedule(
    # 待校验排期字典，键为 frequency/time/weekdays/dayOfMonth/intervalMinutes
    schedule: object,
) -> dict:
    """校验并归一化排期字典。

    入参：schedule 原始排期（接口入参或聊天抽取结果）。
    返回值：归一化排期字典，只含 frequency、time、weekdays、
    dayOfMonth、intervalMinutes 五键，不适用键为 None；
    weekdays 去重排序。异常：不合规抛 ValueError，message
    为可直接展示的人话原因，调用方转 400 或聊天追问。
    规则：interval 必填 intervalMinutes 且不看 time；
    其余频率必填 time；weekly 必填 weekdays 非空；
    monthly 必填 dayOfMonth 1 到 31。
    """
    # 排期必须是对象
    if not isinstance(schedule, dict):
        raise ValueError("排期不完整，请说明多久执行一次、几点执行。")
    # 频率归一化小写去空格
    frequency = str(schedule.get("frequency") or "").strip().lower()
    if frequency not in FREQUENCIES:
        raise ValueError("排期频率不明确，请说明是每天、工作日、每周、每月还是每隔一段时间。")
    # 归一化结果骨架，不适用键先置空
    normalized: dict = {
        "frequency": frequency,
        "time": None,
        "weekdays": None,
        "dayOfMonth": None,
        "intervalMinutes": None,
    }
    if frequency == "interval":
        # 间隔分钟数须为整数（布尔不算整数）
        minutes = schedule.get("intervalMinutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValueError("间隔排期需要说明每隔多少分钟执行一次。")
        if minutes < INTERVAL_MIN_MINUTES or minutes > INTERVAL_MAX_MINUTES:
            raise ValueError(
                f"间隔须在 {INTERVAL_MIN_MINUTES} 分钟到 {INTERVAL_MAX_MINUTES} 分钟之间。"
            )
        normalized["intervalMinutes"] = minutes
        return normalized
    # 非间隔频率必填执行时刻 HH:mm
    time_value = str(schedule.get("time") or "").strip()
    if not _TIME_PATTERN.match(time_value):
        raise ValueError("排期需要明确的执行时刻，如 09:00。")
    normalized["time"] = time_value
    if frequency == "weekly":
        # 每周哪几天：非空、每项 1 到 7 整数
        weekdays = schedule.get("weekdays")
        if not isinstance(weekdays, list) or not weekdays:
            raise ValueError("每周排期需要说明周几执行。")
        cleaned: list[int] = []
        for item in weekdays:
            if isinstance(item, bool) or not isinstance(item, int) or item < 1 or item > 7:
                raise ValueError("每周排期的星期须在周一到周日之间。")
            cleaned.append(item)
        # 去重排序后落库与出参同口径
        normalized["weekdays"] = sorted(set(cleaned))
    if frequency == "monthly":
        # 每月几号：1 到 31 整数
        day = schedule.get("dayOfMonth")
        if isinstance(day, bool) or not isinstance(day, int) or day < 1 or day > 31:
            raise ValueError("每月排期需要说明每月几号执行。")
        normalized["dayOfMonth"] = day
    return normalized


def _parse_time(
    # 执行时刻 HH:mm，已通过 validate_schedule 校验
    time_value: str,
) -> tuple[int, int]:
    """把 HH:mm 拆成小时与分钟。

    入参：time_value 时刻字符串。返回值：(小时, 分钟)。
    """
    # 按冒号拆分转整数
    hour_text, minute_text = time_value.split(":")
    return int(hour_text), int(minute_text)


def _to_utc_naive(
    # 带上海时区的本地时间
    local_value: datetime,
) -> datetime:
    """把上海本地时间转 UTC naive 落库口径。

    入参：local_value 带时区本地时间。
    返回值：UTC naive datetime，与库表 datetime(3) 一致。
    """
    # 转 UTC 后去掉时区标记
    return local_value.astimezone(timezone.utc).replace(tzinfo=None)


def _to_local(
    # UTC naive 时间（库表口径）
    utc_naive: datetime,
) -> datetime:
    """把 UTC naive 时间转上海本地带时区时间。

    入参：utc_naive 库表时间。返回值：Asia/Shanghai 时间。
    """
    # 补 UTC 标记后转上海时区
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(SCHEDULE_TIMEZONE)


def compute_next_run(
    # 已归一化排期字典，见 validate_schedule 出参
    schedule: dict,
    # 起算时刻 UTC naive：下次执行严格晚于此时刻
    after_utc: datetime,
) -> datetime:
    """计算严格晚于起算时刻的下一次执行时间。

    入参：schedule 归一化排期、after_utc 起算时刻 UTC。
    返回值：下次执行 UTC naive datetime。
    口径：daily/weekdays/weekly/monthly 按上海本地日期与
    时刻逐日或逐月推进；monthly 无此日期月份钳到月末；
    interval 为起算时刻加间隔分钟（锚点由调用方传入的
    起算时刻决定，创建时锚定创建时间、执行后锚定原排期
    时刻，见 advance_next_run）。
    """
    # 间隔排期：起算时刻加 N 分钟，与时区无关
    if schedule["frequency"] == "interval":
        return after_utc + timedelta(minutes=int(schedule["intervalMinutes"]))
    # 执行时刻小时分钟
    hour, minute = _parse_time(str(schedule["time"]))
    # 起算时刻的上海本地表示
    after_local = _to_local(after_utc)
    if schedule["frequency"] == "monthly":
        # 每月几号，逐月找第一个严格晚于起算的日期
        day_of_month = int(schedule["dayOfMonth"])
        # 从起算当月开始最多试 3 个月必然命中
        year, month = after_local.year, after_local.month
        for _ in range(3):
            # 当月最后一天，无此日期时钳到月末
            last_day = calendar.monthrange(year, month)[1]
            candidate = after_local.replace(
                year=year, month=month, day=min(day_of_month, last_day),
                hour=hour, minute=minute, second=0, microsecond=0,
            )
            if candidate > after_local:
                return _to_utc_naive(candidate)
            # 推进到下个月，跨年进位
            month += 1
            if month > 12:
                month = 1
                year += 1
        # 理论不可达：3 个月内必有下一次，兜底抛错暴露逻辑问题
        raise ValueError("每月排期下次执行时间计算失败。")
    # daily/weekdays/weekly：逐日推进找第一个命中日
    weekdays = set(schedule.get("weekdays") or [])
    # 最多试 8 天必然命中（weekly 至少一天、weekdays 五天）
    for offset in range(8):
        # 候选本地日期加执行时刻
        candidate = (after_local + timedelta(days=offset)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        # 必须严格晚于起算时刻，今天时刻已过则看明天起
        if candidate <= after_local:
            continue
        # ISO 星期：1 周一到 7 周日
        iso_weekday = candidate.isoweekday()
        if schedule["frequency"] == "daily":
            return _to_utc_naive(candidate)
        if schedule["frequency"] == "weekdays" and iso_weekday <= 5:
            return _to_utc_naive(candidate)
        if schedule["frequency"] == "weekly" and iso_weekday in weekdays:
            return _to_utc_naive(candidate)
    # 理论不可达，兜底抛错
    raise ValueError("排期下次执行时间计算失败。")


def advance_next_run(
    # 已归一化排期字典
    schedule: dict,
    # 本次原排期时刻 UTC naive，推进锚点
    scheduled_utc: datetime,
    # 当前时刻 UTC naive，跳过已错过时刻的界线
    now_utc: datetime,
) -> datetime:
    """到期执行后推进下次执行时间，错过时刻合并跳过。

    入参：schedule 排期、scheduled_utc 本次排期时刻、
    now_utc 当前时刻。返回值：下次执行 UTC naive，严格
    晚于当前时刻。口径：以原排期时刻为锚逐档推进（如
    每小时整点网格不因执行耗时漂移），停机期间错过的
    多档只补跑本次一档，其余跳过不积压。
    """
    # 从原排期时刻起算第一档
    candidate = compute_next_run(schedule, scheduled_utc)
    # 仍不晚于当前时刻说明错过整档，继续逐档跳过
    while candidate <= now_utc:
        candidate = compute_next_run(schedule, candidate)
    return candidate


def describe_schedule(
    # 已归一化排期字典
    schedule: dict,
) -> str:
    """把排期转人话描述，聊天确认与通知文案用。

    入参：schedule 归一化排期。返回值：如「工作日 09:00」
    「每周一、周三 18:30」「每月 1 日 09:00」「每 60 分钟」。
    """
    # 频率与时刻
    frequency = schedule["frequency"]
    time_value = schedule.get("time") or ""
    if frequency == "interval":
        return f"每 {int(schedule['intervalMinutes'])} 分钟"
    if frequency == "daily":
        return f"每天 {time_value}"
    if frequency == "weekdays":
        return f"工作日 {time_value}"
    if frequency == "weekly":
        # 星期列表转中文名顿号连接
        names = "、".join(
            _WEEKDAY_NAMES[int(day)] for day in (schedule.get("weekdays") or [])
        )
        return f"每{names} {time_value}"
    # monthly 每月几号
    return f"每月 {int(schedule['dayOfMonth'])} 日 {time_value}"


def format_local_time(
    # UTC naive 时间，可为空
    utc_naive: datetime | None,
) -> str:
    """把 UTC 时间格式化为上海本地人话时间。

    入参：utc_naive 库表时间或 None。
    返回值：如「2026-12-29 09:00」，空值返回空字符串。
    """
    # 空值无文案
    if utc_naive is None:
        return ""
    # 转上海本地后格式化到分钟
    return _to_local(utc_naive).strftime("%Y-%m-%d %H:%M")


def check_within_limit(
    # 本人现有未删除定时任务数（启用与暂停都计）
    current_count: int,
    # 企业每人上限，管理员可调，默认 20
    limit: int,
) -> None:
    """校验新建定时任务是否超过每人上限。

    入参：current_count 现有数量、limit 上限。
    返回值：无，未超限静默通过。
    异常：已达上限抛 ValueError，message 明示上限与出路，
    调用方转 400（接口）或聊天回复说明。
    口径：管理员调低上限后存量任务保留不删，只是新建被
    拦到数量降到上限以下；删除任务释放名额，暂停不释放。
    """
    # 已达或超过上限拒绝新建
    if current_count >= limit:
        raise ValueError(
            f"定时任务已达每人上限 {limit} 个，请先删除不再需要的任务，"
            "或联系管理员调高上限。"
        )


def normalize_limit(
    # 企业设置行里的上限原值，可为空或异常
    value: object,
) -> int:
    """归一化每人上限配置值。

    入参：value 库表原值。返回值：合法上限整数；为空、
    非整数或超出 1 到 1000 时回落默认值 20，防脏数据把
    全员锁死或放开到无上限。
    """
    # 布尔与非整数回落默认
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_AUTOMATION_LIMIT_PER_USER
    # 超出可调范围回落默认
    if value < AUTOMATION_LIMIT_MIN or value > AUTOMATION_LIMIT_MAX:
        return DEFAULT_AUTOMATION_LIMIT_PER_USER
    return value


def run_status_out(
    # 库表执行状态：running/success/failed（历史 succeeded 兼容）
    status: str | None,
) -> str:
    """把库表执行状态映射为契约状态。

    入参：status 库表状态。返回值：running/success/failed
    之一；历史 succeeded 映射 success，未知值按 failed
    暴露问题不冒充成功。
    """
    # 成功两种写法统一
    if status in ("success", "succeeded"):
        return "success"
    # 执行中原样
    if status == "running":
        return "running"
    # 其余含 failed 与未知值一律失败口径
    return "failed"


def parse_extraction(
    # 公司指定模型返回的抽取文本，期望单个 JSON 对象
    text: str,
) -> dict | None:
    """解析聊天创建定时任务的结构化抽取结果。

    入参：text 模型返回文本。返回值：抽取字典，含
    confident/name/prompt/schedule/smartSearch/question
    等键；无法解析出 JSON 对象时返回 None，调用方追问
    不乱建。容忍模型在 JSON 外包一层代码围栏或说明文字，
    只取第一个左花括号到最后一个右花括号的片段解析，
    这是确定性格式解析不是语义判断。
    """
    # 原始文本去空格
    raw = (text or "").strip()
    if not raw:
        return None
    # 定位 JSON 对象片段
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        # 解析片段，失败即不确定
        parsed = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    # 必须是对象
    return parsed if isinstance(parsed, dict) else None


def validate_extraction(
    # parse_extraction 出参，可为空
    extracted: dict | None,
) -> tuple[dict | None, str]:
    """校验抽取结果是否足以创建定时任务。

    入参：extracted 抽取字典或 None。
    返回值：(可创建字段字典或 None, 追问文案)。
    可创建时字段含 name/prompt/schedule（已归一化）/
    smartSearch；不确定、缺名称指令或排期不合规时返回
    None 与一句追问，调用方只追问绝不乱建。
    """
    # 解析失败或模型自报不确定：追问补齐信息
    if not extracted or extracted.get("confident") is not True:
        # 优先用模型给出的一句追问，截断防长篇
        question = str((extracted or {}).get("question") or "").strip()
        return None, question[:300] or (
            "我还不能确定这个定时任务的排期和内容，"
            "请补充：多久执行一次、几点执行、每次要我做什么？"
        )
    # 名称与指令去空格并限长，与契约一致
    name = str(extracted.get("name") or "").strip()[:100]
    prompt = str(extracted.get("prompt") or "").strip()
    if not name or not prompt:
        return None, "这个定时任务还缺名称或每次要做的内容，请补充说明后我再创建。"
    try:
        # 排期走同一校验归一化，不合规追问不乱建
        schedule = validate_schedule(extracted.get("schedule"))
    except ValueError as exc:
        return None, f"{exc}请补充后我再创建，暂时没有创建任务。"
    # 联网开关只认布尔 true，其余按不联网
    smart_search = extracted.get("smartSearch") is True
    # 组装可创建字段
    return {
        "name": name,
        "prompt": prompt,
        "schedule": schedule,
        "smartSearch": smart_search,
    }, ""

"""自动化域出入参模型（automation）。

请求与响应结构按契约 docs/api/paths/automation.yaml 定义，
字段小驼峰、ID 字符串、时间 ISO 8601 带时区。排期跨字段
校验复用 schedule.validate_schedule 纯逻辑，与聊天抽取
创建同一口径：interval 必填 intervalMinutes、weekly 必填
weekdays 多选、monthly 必填 dayOfMonth、其余必填 time。
"""

# typing.Literal：频率与状态枚举类型
from typing import Literal

# pydantic 基础模型、配置、字段与校验器
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 页码分页响应基类，列表出参在其上加每人上限字段
from app.core.pagination import PageResult
# 排期纯逻辑校验，与业务层和聊天抽取同一口径
from app.modules.automation.schedule import validate_schedule


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


def _strip_required(
    # 待校验的必填文本，如任务名称、执行指令、模型标识
    value: str,
) -> str:
    """校验必填文本去空格后非空。

    入参：value 客户端传入文本。
    返回值：去首尾空格后的文本。
    异常：全是空格抛 ValueError，全局处理转 400 details。
    """
    # 去首尾空格，防空格名绕过 minLength 入库
    stripped = value.strip()
    if not stripped:
        raise ValueError("不能为空")
    return stripped


class ScheduleIn(_CamelModel):
    """排期入参，对应契约 Schedule，人话频率不暴露 cron。

    frequency 为 interval 时只看 intervalMinutes 不看 time；
    weekly 的 weekdays 多选 1 周一到 7 周日；monthly 的
    dayOfMonth 无此日期月份在月末执行。跨字段必填由
    model_validator 调 validate_schedule 统一校验并归一化
    （weekdays 去重排序、不适用字段清为 None）。
    """

    # 频率：daily 每天/weekdays 工作日/weekly 每周/
    # monthly 每月/interval 每 N 分钟
    frequency: Literal["daily", "weekdays", "weekly", "monthly", "interval"]
    # 执行时刻 24 小时制 HH:mm 按上海时间，interval 时不填
    time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # 每周哪几天多选，weekly 必填，1 周一到 7 周日
    weekdays: list[int] | None = None
    # 每月几号，monthly 必填，1 到 31
    dayOfMonth: int | None = Field(default=None, ge=1, le=31)
    # 间隔分钟数，interval 必填，5 到 10080，如每小时填 60
    intervalMinutes: int | None = Field(default=None, ge=5, le=10080)

    @model_validator(mode="after")
    def check_schedule_fields(self) -> "ScheduleIn":
        """跨字段校验并归一化排期。

        入参：self 已做单字段校验的排期。
        返回值：归一化后的 self，不适用字段为 None、
        weekdays 去重排序。异常：缺必填组合抛 ValueError
        转 400，message 为人话原因。
        """
        # 转字典走纯逻辑统一校验，聊天抽取同一口径
        normalized = validate_schedule(self.model_dump())
        # 归一化结果写回各字段
        self.time = normalized["time"]
        self.weekdays = normalized["weekdays"]
        self.dayOfMonth = normalized["dayOfMonth"]
        self.intervalMinutes = normalized["intervalMinutes"]
        return self

    def to_dict(self) -> dict:
        """转归一化排期字典供纯逻辑计算下次执行。

        入参：self。返回值：frequency/time/weekdays/
        dayOfMonth/intervalMinutes 五键字典。
        """
        # 字段名与纯逻辑口径一致，直接导出
        return self.model_dump()


class ScheduleOut(_CamelModel):
    """排期出参，对应契约 Schedule，空字段由接口层省略。"""

    # 频率：daily/weekdays/weekly/monthly/interval
    frequency: str
    # 执行时刻 HH:mm，interval 时省略
    time: str | None = None
    # 每周哪几天多选，weekly 时有
    weekdays: list[int] | None = None
    # 每月几号，monthly 时有
    dayOfMonth: int | None = None
    # 间隔分钟数，interval 时有
    intervalMinutes: int | None = None


class AutomationCreateIn(_CamelModel):
    """新建定时任务入参，对应 POST /automations。

    每人上限默认 20 个、管理员可在企业设置调整，超限
    业务层返回 400 明示上限；启用与暂停都计数，删除释放。
    """

    # 任务名称，如「每日销售简报」，1 到 100 字
    name: str = Field(min_length=1, max_length=100)
    # 执行指令：每次执行时发给 AI 的话
    prompt: str = Field(min_length=1, max_length=10000)
    # 排期，结构见 ScheduleIn
    schedule: ScheduleIn
    # 执行用的模型标识，须本人可用，业务层校验
    modelId: str = Field(min_length=1, max_length=36)
    # 是否联网搜索，缺省 false 只搜内部资料
    smartSearch: bool = False

    @field_validator("name", "prompt", "modelId")
    @classmethod
    def check_required_text(
        cls,
        # 待校验必填文本字段值
        value: str,
    ) -> str:
        """校验必填文本非空，入参 value，出参去空格文本。"""
        # 复用统一必填文本校验
        return _strip_required(value)


class AutomationUpdateIn(_CamelModel):
    """修改定时任务入参，对应 PATCH /automations/{id}。

    只传要改的字段，业务层以 model_fields_set 区分没传；
    改排期后启用中任务下次执行重新计算，暂停中保持无
    下次时间、恢复时再算。
    """

    # 任务名称，未传不改
    name: str | None = Field(default=None, min_length=1, max_length=100)
    # 执行指令，未传不改
    prompt: str | None = Field(default=None, min_length=1, max_length=10000)
    # 排期整体替换，未传不改
    schedule: ScheduleIn | None = None
    # 执行用的模型标识，未传沿用原模型
    modelId: str | None = Field(default=None, min_length=1, max_length=36)
    # 是否联网搜索，未传不改
    smartSearch: bool | None = None

    @field_validator("name", "prompt", "modelId")
    @classmethod
    def check_optional_text(
        cls,
        # 待校验可选文本字段值，可为空表示没传
        value: str | None,
    ) -> str | None:
        """校验可选文本：传了须非空，入参 value，出参去空格或 None。"""
        # 没传原样返回，业务层按没传处理
        if value is None:
            return None
        return _strip_required(value)


class AutomationEnabledIn(_CamelModel):
    """启用或暂停入参，对应 PUT /automations/{id}/enabled。"""

    # true 启用并重算下次执行，false 暂停到点不执行
    enabled: bool


class AutomationOut(_CamelModel):
    """定时任务出参，对应契约 Automation，空字段接口层省略。"""

    # 任务唯一标识，aut_ 前缀
    id: str
    # 任务名称
    name: str
    # 执行指令全文
    prompt: str
    # 排期，结构见 ScheduleOut
    schedule: ScheduleOut
    # 执行用的模型标识
    modelId: str
    # 是否联网搜索
    smartSearch: bool
    # 是否启用中，false 为暂停
    enabled: bool
    # 下次执行时间 ISO 带时区，暂停时省略
    nextRunAt: str | None = None
    # 上次执行开始时间，从未执行时省略
    lastRunAt: str | None = None
    # 上次执行状态 success/failed，从未执行时省略
    lastStatus: str | None = None
    # 创建时间 ISO 带时区
    createdAt: str
    # 创建来源端 desktop/web/mobile
    platform: str


class AutomationListOut(PageResult[AutomationOut]):
    """定时任务列表出参，对应 GET /automations。

    在页码分页（items/total/page/pageSize）之外下发
    automationLimitPerUser 每人上限，前端据此显示
    已用/上限，不必猜管理员在企业设置里调的值。
    """

    # 每人定时任务上限，默认 20、管理员可调 1 到 1000
    automationLimitPerUser: int


class AutomationRunOut(_CamelModel):
    """执行记录出参，对应契约 AutomationRun，空字段省略。"""

    # 执行记录唯一标识，run_ 前缀
    id: str
    # 所属定时任务标识
    automationId: str
    # 状态：running 执行中/success 成功/failed 失败
    status: str
    # 结果任务会话标识，点开看完整结果
    conversationId: str | None = None
    # 结果摘要一句话，成功时有
    resultSummary: str | None = None
    # 失败原因人话，status 为 failed 时有
    errorMessage: str | None = None
    # 开始时间 ISO 带时区
    startedAt: str
    # 结束时间，执行中省略
    finishedAt: str | None = None

"""自动化域纯逻辑单元测试，不依赖数据库与外部服务。

覆盖排期计算（interval、工作日跨周末、每周多选、每月
跨月月末、上海时区换算、错过整档跳过）、每人上限判定、
执行状态映射、聊天抽取解析校验、语义路由自动化创建
标签与否定抑制及无 Embedding 降级文案。运行：
在 server 目录 python3 -m unittest tests.test_automation -v
"""

# unittest：标准库测试框架
import unittest
# datetime：构造 UTC 起算时刻
from datetime import datetime

# 排期纯逻辑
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
# 五路意图路由，自动化创建分支判定
from app.modules.chat.router_intent import route_intent


def schedule(**overrides):
    """构造归一化排期：默认每天 09:00，测试只覆盖目标字段。

    入参：overrides 覆盖字段。返回值：validate_schedule
    归一化排期字典。
    """
    # 基础排期字典
    base = {"frequency": "daily", "time": "09:00"}
    base.update(overrides)
    return validate_schedule(base)


def semantic_scores(**overrides):
    """构造语义分数：默认低分，测试只抬高目标标签。

    入参：overrides 标签分数覆盖。返回值：全标签分数字典。
    """
    # 全部标签默认低分，含自动化创建与否定标签
    scores = {
        "general": 0.1, "internal_reference": 0.1, "web_realtime": 0.1,
        "tool_action": 0.1, "immediate_tool": 0.1,
        "attachment_reference": 0.1,
        "injection": 0.1, "negated_tool": 0.1, "negated_web": 0.1,
        "negated_knowledge": 0.1, "automation_create": 0.1,
        "negated_automation": 0.1,
    }
    scores.update(overrides)
    return scores


class ScheduleComputeTest(unittest.TestCase):
    """排期下次执行计算测试，起算与结果均为 UTC naive。

    上海时间比 UTC 快 8 小时：上海 09:00 等于 UTC 01:00。
    2026-12-28 为周一，2026-12-25 为周五。
    """

    def test_daily_before_time_same_day(self) -> None:
        """每天：上海时刻未到时下次为今天。"""
        # 起算上海 2026-12-28 08:00（UTC 00:00）
        result = compute_next_run(schedule(), datetime(2026, 12, 28, 0, 0))
        # 下次上海同日 09:00（UTC 01:00）
        self.assertEqual(result, datetime(2026, 12, 28, 1, 0))

    def test_daily_after_time_next_day(self) -> None:
        """每天：上海时刻已过时下次为明天，严格晚于起算。"""
        # 起算上海 09:00 整（UTC 01:00），严格晚于故明天
        result = compute_next_run(schedule(), datetime(2026, 12, 28, 1, 0))
        self.assertEqual(result, datetime(2026, 12, 29, 1, 0))

    def test_weekdays_friday_evening_to_monday(self) -> None:
        """工作日：周五晚过时刻后跳过周末到周一。"""
        # 起算上海周五 2026-12-25 18:00（UTC 10:00）
        result = compute_next_run(
            schedule(frequency="weekdays"), datetime(2026, 12, 25, 10, 0)
        )
        # 下次上海周一 2026-12-28 09:00（UTC 01:00）
        self.assertEqual(result, datetime(2026, 12, 28, 1, 0))

    def test_weekly_multi_weekdays(self) -> None:
        """每周多选：周一三五，周二起算下次为周三。"""
        # 起算上海周二 2026-12-29 08:00（UTC 00:00）
        result = compute_next_run(
            schedule(frequency="weekly", weekdays=[5, 1, 3, 3]),
            datetime(2026, 12, 29, 0, 0),
        )
        # 下次上海周三 2026-12-30 09:00
        self.assertEqual(result, datetime(2026, 12, 30, 1, 0))

    def test_weekly_weekdays_normalized(self) -> None:
        """每周多选归一化：去重排序。"""
        # 乱序重复星期输入
        normalized = schedule(frequency="weekly", weekdays=[5, 1, 3, 3])
        self.assertEqual(normalized["weekdays"], [1, 3, 5])

    def test_monthly_month_end_clamp(self) -> None:
        """每月 31 号：1 月 31 日过后下次为 2 月月末。"""
        # 起算上海 2027-01-31 10:00（UTC 02:00），2027 非闰年
        result = compute_next_run(
            schedule(frequency="monthly", dayOfMonth=31),
            datetime(2027, 1, 31, 2, 0),
        )
        # 下次上海 2027-02-28 09:00（UTC 01:00）
        self.assertEqual(result, datetime(2027, 2, 28, 1, 0))

    def test_monthly_cross_year(self) -> None:
        """每月 1 号：12 月过后下次跨年到次年 1 月。"""
        # 起算上海 2026-12-02 08:00（UTC 00:00）
        result = compute_next_run(
            schedule(frequency="monthly", dayOfMonth=1),
            datetime(2026, 12, 2, 0, 0),
        )
        # 下次上海 2027-01-01 09:00
        self.assertEqual(result, datetime(2027, 1, 1, 1, 0))

    def test_interval_hourly(self) -> None:
        """interval 每小时：起算加 60 分钟与时区无关。"""
        # 起算 UTC 2026-12-28 00:30
        result = compute_next_run(
            validate_schedule({"frequency": "interval", "intervalMinutes": 60}),
            datetime(2026, 12, 28, 0, 30),
        )
        self.assertEqual(result, datetime(2026, 12, 28, 1, 30))

    def test_advance_skips_missed_slots(self) -> None:
        """停机错过整档跳过：每天任务停机三天只推进到未来。"""
        # 原排期上海 12-25 09:00（UTC 01:00），当前上海 12-28 10:00
        result = advance_next_run(
            schedule(), datetime(2026, 12, 25, 1, 0),
            datetime(2026, 12, 28, 2, 0),
        )
        # 下次上海 12-29 09:00，错过的三档不逐个补
        self.assertEqual(result, datetime(2026, 12, 29, 1, 0))

    def test_advance_interval_keeps_grid(self) -> None:
        """interval 推进保持网格：整点锚不因执行耗时漂移。"""
        # 原排期 UTC 09:00 每 60 分钟，当前 09:07 执行完推进
        result = advance_next_run(
            validate_schedule({"frequency": "interval", "intervalMinutes": 60}),
            datetime(2026, 12, 28, 9, 0), datetime(2026, 12, 28, 9, 7),
        )
        # 下次整点 10:00 不是 10:07
        self.assertEqual(result, datetime(2026, 12, 28, 10, 0))

    def test_describe_and_format_local(self) -> None:
        """排期人话与上海本地时间格式化。"""
        # 工作日与间隔描述
        self.assertEqual(
            describe_schedule(schedule(frequency="weekdays")), "工作日 09:00"
        )
        self.assertEqual(
            describe_schedule(
                validate_schedule({"frequency": "interval", "intervalMinutes": 60})
            ),
            "每 60 分钟",
        )
        # UTC 01:00 格式化为上海 09:00
        self.assertEqual(
            format_local_time(datetime(2026, 12, 28, 1, 0)),
            "2026-12-28 09:00",
        )


class ScheduleValidateTest(unittest.TestCase):
    """排期校验测试：缺组合字段拒绝不乱建。"""

    def test_interval_requires_minutes(self) -> None:
        """interval 缺分钟数拒绝。"""
        with self.assertRaises(ValueError):
            validate_schedule({"frequency": "interval"})

    def test_interval_range(self) -> None:
        """interval 小于 5 分钟拒绝。"""
        with self.assertRaises(ValueError):
            validate_schedule({"frequency": "interval", "intervalMinutes": 1})

    def test_weekly_requires_weekdays(self) -> None:
        """weekly 缺星期多选拒绝。"""
        with self.assertRaises(ValueError):
            validate_schedule({"frequency": "weekly", "time": "09:00"})

    def test_daily_requires_time(self) -> None:
        """daily 缺执行时刻拒绝。"""
        with self.assertRaises(ValueError):
            validate_schedule({"frequency": "daily"})

    def test_unknown_frequency(self) -> None:
        """未知频率拒绝。"""
        with self.assertRaises(ValueError):
            validate_schedule({"frequency": "hourly", "time": "09:00"})


class LimitAndStatusTest(unittest.TestCase):
    """每人上限与状态映射纯逻辑测试。"""

    def test_within_limit_passes(self) -> None:
        """未达上限静默通过，默认上限 20。"""
        # 19 个未达 20 通过不抛错
        check_within_limit(19, 20)

    def test_at_limit_rejected_with_message(self) -> None:
        """已达上限拒绝且明示上限数字。"""
        with self.assertRaises(ValueError) as caught:
            check_within_limit(20, 20)
        self.assertIn("20", str(caught.exception))

    def test_admin_lowered_limit_blocks_new(self) -> None:
        """管理员调低后存量超限同样拦新建。"""
        with self.assertRaises(ValueError):
            check_within_limit(25, 20)

    def test_normalize_limit_fallback(self) -> None:
        """上限脏数据回落默认 20，合法值原样。"""
        self.assertEqual(normalize_limit(None), 20)
        self.assertEqual(normalize_limit(0), 20)
        self.assertEqual(normalize_limit(1001), 20)
        self.assertEqual(normalize_limit(50), 50)

    def test_run_status_mapping(self) -> None:
        """状态映射：历史 succeeded 归一 success，未知按失败。"""
        self.assertEqual(run_status_out("succeeded"), "success")
        self.assertEqual(run_status_out("success"), "success")
        self.assertEqual(run_status_out("running"), "running")
        self.assertEqual(run_status_out("failed"), "failed")
        self.assertEqual(run_status_out("weird"), "failed")
        self.assertEqual(run_status_out(None), "failed")


class ExtractionTest(unittest.TestCase):
    """聊天抽取解析校验测试：不确定追问不乱建。"""

    def test_parse_json_with_fence(self) -> None:
        """容忍代码围栏包裹的 JSON。"""
        parsed = parse_extraction(
            '```json\n{"confident": true, "name": "日报"}\n```'
        )
        self.assertEqual(parsed["name"], "日报")

    def test_parse_garbage_returns_none(self) -> None:
        """无法解析返回 None。"""
        self.assertIsNone(parse_extraction("不是 JSON"))
        self.assertIsNone(parse_extraction(""))

    def test_validate_confident_interval(self) -> None:
        """确定抽取通过校验，排期归一化。"""
        fields, question = validate_extraction({
            "confident": True, "name": "每小时巡检",
            "prompt": "检查服务器状态并汇总异常",
            "schedule": {"frequency": "interval", "intervalMinutes": 60},
            "smartSearch": False,
        })
        self.assertEqual(question, "")
        self.assertEqual(fields["schedule"]["intervalMinutes"], 60)
        self.assertFalse(fields["smartSearch"])

    def test_validate_uncertain_asks_question(self) -> None:
        """不确定只追问不创建。"""
        fields, question = validate_extraction({
            "confident": False, "question": "请问每天几点执行？",
        })
        self.assertIsNone(fields)
        self.assertIn("几点", question)

    def test_validate_bad_schedule_asks(self) -> None:
        """排期不合规追问不乱建。"""
        fields, question = validate_extraction({
            "confident": True, "name": "日报", "prompt": "汇总销售",
            "schedule": {"frequency": "daily"},
            "smartSearch": False,
        })
        self.assertIsNone(fields)
        self.assertIn("时刻", question)


class AutomationRouteTest(unittest.TestCase):
    """语义路由自动化创建标签判定测试。"""

    def test_automation_create_hit(self) -> None:
        """排期表达命中走聊天创建分支。"""
        decision = route_intent(
            "每个工作日早上九点汇总昨天的销售数据",
            False, False, False, "chat",
            semantic_scores=semantic_scores(automation_create=0.9),
            semantic_status="available",
        )
        self.assertTrue(decision.automation_create)
        self.assertEqual(decision.action, "automation_create")

    def test_immediate_skill_not_automation(self) -> None:
        """立即调用周报技能写本篇周报，不误建定时任务。"""
        # 周期性产物会让排期标签也有分数，但立即执行明显更高
        decision = route_intent(
            "调用周报生成skills帮我写一篇周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.62, immediate_tool=0.78,
                tool_action=0.72, general=0.66,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)
        self.assertEqual(decision.primary, "tool")
        self.assertEqual(decision.action, "model")
        self.assertEqual(decision.status_label, "正在执行任务")

    def test_close_immediate_and_automation_not_created(self) -> None:
        """立即执行与排期分数接近时不猜测创建持久任务。"""
        decision = route_intent(
            "用报告技能生成周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.66, immediate_tool=0.64,
                tool_action=0.62,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)
        self.assertEqual(decision.primary, "tool")

    def test_scheduled_skill_still_automation(self) -> None:
        """明确以后每周调用技能，排期明显胜出仍创建任务。"""
        decision = route_intent(
            "以后每周五下午五点自动调用周报技能生成周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.82, immediate_tool=0.58,
                tool_action=0.66,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertTrue(decision.automation_create)
        self.assertEqual(decision.status_label, "正在创建定时任务")

    def test_near_threshold_automation_not_created(self) -> None:
        """近阈值保守保留的排期标签不直接进入创建抽取。"""
        decision = route_intent(
            "生成一篇周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.46, general=0.40,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)

    def test_below_calibrated_min_score_not_created(self) -> None:
        """排期分数未达校准高置信线，即使明显高于执行也不建。"""
        # 2026-12-28 真机误判校准：旧门槛 0.50 太低，
        # 周期性产物的本轮请求也能越过；现须达到 0.68
        decision = route_intent(
            "调用周报生成skills帮我写一篇周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.67, immediate_tool=0.40,
                tool_action=0.40,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)

    def test_margin_over_immediate_too_small_not_created(self) -> None:
        """排期只高出立即执行 0.08，未达校准间隔 0.12 不建。"""
        decision = route_intent(
            "用报告技能生成周报",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.78, immediate_tool=0.70,
                tool_action=0.60,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)
        self.assertEqual(decision.primary, "tool")

    def test_margin_over_tool_action_too_small_not_created(self) -> None:
        """排期与普通工具动作接近时同样不建，优先本轮执行。"""
        decision = route_intent(
            "调用技能生成报告",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.80, immediate_tool=0.50,
                tool_action=0.72,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)
        self.assertEqual(decision.primary, "tool")

    def test_automation_gate_score_log_without_content(self) -> None:
        """门槛判定记分数日志供校准，且不记问题正文。"""
        with self.assertLogs(
            "app.modules.chat.router_intent", level="INFO"
        ) as captured:
            route_intent(
                "调用周报生成skills帮我写一篇周报",
                False, False, False, "chat",
                semantic_scores=semantic_scores(
                    automation_create=0.62, immediate_tool=0.55,
                    tool_action=0.50,
                ),
                semantic_status="available", tool_available=True,
            )
        # 日志含各分数与判定结果，不含问题原文
        joined = "\n".join(captured.output)
        self.assertIn("automation=0.620", joined)
        self.assertIn("immediate=0.550", joined)
        self.assertIn("passed=False", joined)
        self.assertNotIn("周报生成skills", joined)

    def test_negated_tool_suppresses_immediate_skill(self) -> None:
        """明确不要执行时，立即调用技能标签也被抑制。"""
        decision = route_intent(
            "不要调用技能，只告诉我周报怎么写",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                immediate_tool=0.85, negated_tool=0.90,
                general=0.80,
            ),
            semantic_status="available", tool_available=True,
        )
        self.assertFalse(decision.automation_create)
        self.assertNotIn("tool", decision.routes)

    def test_negated_automation_suppresses(self) -> None:
        """否定建任务抑制创建，按普通问答处理。"""
        decision = route_intent(
            "不要建定时任务，只告诉我怎么设置",
            False, False, False, "chat",
            semantic_scores=semantic_scores(
                automation_create=0.85, negated_automation=0.9,
                general=0.8,
            ),
            semantic_status="available",
        )
        self.assertFalse(decision.automation_create)

    def test_automation_with_attachment_not_created(self) -> None:
        """带附件不建任务，先分析附件。"""
        decision = route_intent(
            "每天九点分析这个附件",
            True, True, False, "chat",
            semantic_scores=semantic_scores(automation_create=0.9),
            semantic_status="available",
        )
        self.assertFalse(decision.automation_create)

    def test_general_not_automation(self) -> None:
        """普通问题不误入创建分支，既有路由不受影响。"""
        decision = route_intent(
            "帮我润色这段文字",
            False, False, False, "chat",
            semantic_scores=semantic_scores(general=0.9),
            semantic_status="available",
        )
        self.assertFalse(decision.automation_create)
        self.assertEqual(decision.primary, "general")

    def test_degraded_notice_mentions_manual(self) -> None:
        """无 Embedding 降级明示去自动化页手动建。"""
        decision = route_intent(
            "每天九点汇总销售",
            False, False, False, "chat",
            semantic_scores=None, semantic_status="unavailable",
            semantic_reason="not_configured",
        )
        self.assertFalse(decision.automation_create)
        self.assertIn("自动化页手动新建", decision.notice)


if __name__ == "__main__":
    # 直接运行本文件执行全部纯逻辑测试
    unittest.main()

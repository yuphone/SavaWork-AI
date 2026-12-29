"""通知域纯逻辑测试（出参映射、SSE 帧、触发判定、写通知组装）。

不依赖数据库与真实服务：出参映射与 SSE 帧走纯逻辑，
任务终态与低分提醒判定走纯函数，create_notification 用
假会话捕获 add 的通知行校验字段组装；列表分页、未读数、
已读删除与 SSE 补推的真实数据库行为靠部署后联调验收。
"""

# json：解析 SSE data 行校验 JSON 内容
import json
# unittest：标准库测试框架
import unittest
# datetime：造通知行时间字段
from datetime import datetime

# 待测：通知数据层模型，造行与校验落库字段
from app.modules.notifications.models import Notification
# 待测：出参映射、SSE 帧、触发判定与写通知组装纯逻辑
from app.modules.notifications.service import (
    NOTIFICATION_TYPES,
    add_task_terminal_notification,
    create_notification,
    format_notification_sse,
    heartbeat_frame,
    notification_out,
    should_notify_low_score,
    should_notify_task_terminal,
)


class _FakeSession:
    """假数据库会话，只捕获 add 的对象不连真实数据库。"""

    def __init__(self) -> None:
        """初始化捕获列表，出参无。"""
        # 被 add 的对象列表，断言写入内容用
        self.added: list = []

    def add(
        self,
        # 待加入会话的对象
        obj: object,
    ) -> None:
        """捕获 add 对象，入参 obj，出参无。"""
        # 追加到捕获列表
        self.added.append(obj)


def _make_row(
    # 已读时间，None 未读
    read_at: datetime | None = None,
) -> Notification:
    """造一条通知行供出参映射测试。

    入参：read_at 已读时间。返回值：字段齐全的 Notification 行。
    """
    # 组装通知行，时间固定便于断言 ISO 输出
    return Notification(
        id="not_0123456789abcdef0123456789abcdef",
        user_id="usr_1",
        type="low_score_review",
        title="低分回答待复盘",
        content="评分 3 分，低于阈值 6 分",
        related_type="message",
        related_id="msg_1",
        read_at=read_at,
        created_at=datetime(2026, 12, 28, 5, 0, 0),
        updated_at=datetime(2026, 12, 28, 5, 0, 0),
        deleted_at=None,
        created_platform="desktop",
        updated_platform=None,
    )


class NotificationOutTest(unittest.TestCase):
    """通知行到契约出参的字段映射。"""

    def test_out_mapping_unread(self) -> None:
        """未读行映射：content 转 body、related 转 target、read False。"""
        # 映射未读通知行
        out = notification_out(_make_row())
        # 契约字段逐项正确
        self.assertEqual(out.id, "not_0123456789abcdef0123456789abcdef")
        self.assertEqual(out.type, "low_score_review")
        self.assertEqual(out.title, "低分回答待复盘")
        self.assertEqual(out.body, "评分 3 分，低于阈值 6 分")
        self.assertEqual(out.targetType, "message")
        self.assertEqual(out.targetId, "msg_1")
        self.assertFalse(out.read)
        # 时间 ISO 带时区 Z 结尾毫秒三位
        self.assertEqual(out.createdAt, "2026-12-28T05:00:00.000Z")

    def test_out_mapping_read(self) -> None:
        """已读行 read 为 True。"""
        # 映射已读通知行
        out = notification_out(_make_row(read_at=datetime(2026, 12, 28, 6, 0, 0)))
        # 已读标记正确
        self.assertTrue(out.read)


class SseFrameTest(unittest.TestCase):
    """SSE 通知帧与心跳帧格式。"""

    def test_notification_frame(self) -> None:
        """通知帧 id 为通知 ID、event 为 notification、data 为 JSON。"""
        # 生成通知 SSE 帧
        frame = format_notification_sse(notification_out(_make_row()))
        # 帧以空行结尾，SSE 规范要求
        self.assertTrue(frame.endswith("\n\n"))
        # 拆行校验三行结构
        lines = frame.strip().split("\n")
        self.assertEqual(
            lines[0], "id: not_0123456789abcdef0123456789abcdef"
        )
        self.assertEqual(lines[1], "event: notification")
        # data 行 JSON 可解析且字段与出参一致
        data = json.loads(lines[2][len("data: "):])
        self.assertEqual(data["type"], "low_score_review")
        self.assertEqual(data["targetId"], "msg_1")
        self.assertFalse(data["read"])

    def test_heartbeat_frame(self) -> None:
        """心跳帧不带 id，不推进补推游标。"""
        # 心跳帧固定形态
        self.assertEqual(heartbeat_frame(), "event: heartbeat\ndata: {}\n\n")


class CreateNotificationTest(unittest.TestCase):
    """写通知组装：字段、ID 形态、类型校验、标题截断。"""

    def test_create_adds_row(self) -> None:
        """正常写入捕获一行，字段与入参一致未读未删除。"""
        # 假会话捕获写入
        session = _FakeSession()
        # 写一条任务完成通知
        row = create_notification(
            session, "usr_1", "task_done", "任务已完成", "正文",
            "conversation", "conv_1", "mobile",
        )
        # 捕获一行且为返回对象
        self.assertEqual(session.added, [row])
        # ID 形态 not_ 加 32 位总长 36 不超库表
        self.assertTrue(row.id.startswith("not_"))
        self.assertEqual(len(row.id), 36)
        # 字段组装正确
        self.assertEqual(row.user_id, "usr_1")
        self.assertEqual(row.type, "task_done")
        self.assertEqual(row.content, "正文")
        self.assertEqual(row.related_type, "conversation")
        self.assertEqual(row.related_id, "conv_1")
        self.assertIsNone(row.read_at)
        self.assertIsNone(row.deleted_at)
        self.assertEqual(row.created_platform, "mobile")

    def test_create_rejects_unknown_type(self) -> None:
        """未知类型抛 ValueError，不落库成孤儿类型。"""
        # 假会话
        session = _FakeSession()
        # 拼写错误类型当场暴露
        with self.assertRaises(ValueError):
            create_notification(
                session, "usr_1", "task_finish", "标题", None,
                None, None, "desktop",
            )
        # 未写入任何行
        self.assertEqual(session.added, [])

    def test_create_truncates_title_and_platform(self) -> None:
        """标题超 300 字截断，非法来源端回落 desktop。"""
        # 假会话
        session = _FakeSession()
        # 写超长标题与非法来源端
        row = create_notification(
            session, "usr_1", "system", "题" * 400, None,
            None, None, "unknown-device",
        )
        # 标题截断到库表上限，来源端回落
        self.assertEqual(len(row.title), 300)
        self.assertEqual(row.created_platform, "desktop")

    def test_types_cover_contract(self) -> None:
        """类型枚举含契约原有类型加本次新增两类。"""
        # 契约原有十类与新增 low_score_review、task_failed 齐全
        for expected in (
            "access_request", "access_approved", "access_rejected",
            "grant_expired", "grant_revoked", "automation_done",
            "automation_failed", "task_done", "task_failed",
            "low_score_review", "plugin_disabled", "system",
        ):
            self.assertIn(expected, NOTIFICATION_TYPES)


class TaskTerminalNotifyTest(unittest.TestCase):
    """任务会话完成/失败提醒触发判定。"""

    def test_should_notify(self) -> None:
        """仅任务会话完成或失败提醒，聊天/停止/等待确认不提醒。"""
        # 任务完成与失败提醒
        self.assertTrue(should_notify_task_terminal("task", "completed"))
        self.assertTrue(should_notify_task_terminal("task", "failed"))
        # 普通聊天完成不打扰
        self.assertFalse(should_notify_task_terminal("chat", "completed"))
        # 用户自己停止不提醒
        self.assertFalse(should_notify_task_terminal("task", "stopped"))
        # 等待确认未终态不提醒
        self.assertFalse(
            should_notify_task_terminal("task", "waiting_confirmation")
        )
        # 类型缺失不提醒
        self.assertFalse(should_notify_task_terminal(None, "completed"))

    def test_add_task_done_and_failed(self) -> None:
        """完成写 task_done、失败写 task_failed，跳转到会话。"""
        # 假会话捕获完成通知
        session = _FakeSession()
        # 任务完成写入
        written = add_task_terminal_notification(
            session, "usr_1", "task", "conv_1", "周报", "completed",
            "desktop",
        )
        # 已写且类型与跳转正确，正文含任务标题
        self.assertTrue(written)
        self.assertEqual(session.added[0].type, "task_done")
        self.assertEqual(session.added[0].related_type, "conversation")
        self.assertEqual(session.added[0].related_id, "conv_1")
        self.assertIn("周报", session.added[0].content)
        # 假会话捕获失败通知，空标题兜底新任务
        session2 = _FakeSession()
        # 任务失败写入
        written2 = add_task_terminal_notification(
            session2, "usr_1", "task", "conv_2", "", "failed", "desktop",
        )
        # 已写且为失败类型
        self.assertTrue(written2)
        self.assertEqual(session2.added[0].type, "task_failed")
        self.assertIn("新任务", session2.added[0].content)

    def test_add_skips_chat(self) -> None:
        """普通聊天终态不写通知。"""
        # 假会话
        session = _FakeSession()
        # 聊天完成不写
        written = add_task_terminal_notification(
            session, "usr_1", "chat", "conv_1", "闲聊", "completed",
            "desktop",
        )
        # 未写且无捕获行
        self.assertFalse(written)
        self.assertEqual(session.added, [])


class LowScoreNotifyTest(unittest.TestCase):
    """低分复盘提醒触发判定，阈值口径低于才算低分。"""

    def test_should_notify_low_score(self) -> None:
        """首次跌入低分提醒，已待复盘重复低分不刷屏，等于阈值不算低。"""
        # 3 分低于阈值 6 且此前不在待复盘：提醒
        self.assertTrue(should_notify_low_score(3, 6, False))
        # 已在待复盘重复给低分：不重复提醒管理员
        self.assertFalse(should_notify_low_score(2, 6, True))
        # 等于阈值不算低分（与聊天域 score < threshold 口径一致）
        self.assertFalse(should_notify_low_score(6, 6, False))
        # 高于阈值不提醒
        self.assertFalse(should_notify_low_score(9, 6, False))
        # 0 分真实低分提醒
        self.assertTrue(should_notify_low_score(0, 6, False))


if __name__ == "__main__":
    # 直接运行本文件时执行全部用例
    unittest.main()

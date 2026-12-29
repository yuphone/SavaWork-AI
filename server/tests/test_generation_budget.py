"""企业证据问答生成预算回归测试（refuse-04 超时）。

覆盖：证据段结构标记识别、证据问答单次时限收紧、
输出 token 上限与重复惩罚只加在证据问答、普通聊天
不受影响、配置默认值短于整条生成总预算。领域无关：
只认证据段结构标记，不按问题词面判语义。
"""

# unittest：标准库测试框架
import unittest

# 全局配置类：核对预算默认值口径
from app.core.config import Settings
# 待测：证据段识别、预算计算与请求体组装
from app.modules.chat.generation import (
    KNOWLEDGE_EVIDENCE_MARKER,
    _payload,
    effective_total_timeout,
    is_knowledge_evidence_prompt,
)


# 假模型行：只带生成层读取的模型名与参数字段
class _FakeModel:
    """假模型配置行，供请求体组装测试。"""

    # 模型名
    model_name = "fake-model"
    # 模型参数 JSON，默认空
    params: dict = {}


# 证据问答消息：系统段带证据结构标记，用户段为问题
_KNOWLEDGE_MESSAGES = [
    {
        "role": "system",
        "content": KNOWLEDGE_EVIDENCE_MARKER
        + "，只依据这些资料回答。\n[1] 《资料》片段",
    },
    {"role": "user", "content": "资料里没有的问题"},
]
# 普通聊天消息：无证据段标记
_GENERAL_MESSAGES = [
    {"role": "system", "content": "你是企业办公助手。"},
    {"role": "user", "content": "写一首短诗"},
]


class KnowledgePromptDetectionTest(unittest.TestCase):
    """证据段标记识别：文本与多模态段两种形态。"""

    def test_detects_text_evidence_marker(self) -> None:
        """纯文本证据段命中，普通聊天不命中。"""
        # 证据问答判 True，普通聊天判 False
        self.assertTrue(
            is_knowledge_evidence_prompt(_KNOWLEDGE_MESSAGES)
        )
        self.assertFalse(
            is_knowledge_evidence_prompt(_GENERAL_MESSAGES)
        )

    def test_detects_multimodal_text_part(self) -> None:
        """多模态段列表中的文本段带标记同样命中。"""
        # 多模态消息：图片段加带标记的文本段
        messages = [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "x"}},
                {
                    "type": "text",
                    "text": KNOWLEDGE_EVIDENCE_MARKER + "片段",
                },
            ],
        }]
        # 文本段标记被识别
        self.assertTrue(is_knowledge_evidence_prompt(messages))

    def test_malformed_messages_do_not_raise(self) -> None:
        """形态异常消息按无标记处理，不抛错中断生成。"""
        # 空列表与异常形态均判 False
        self.assertFalse(is_knowledge_evidence_prompt([]))
        self.assertFalse(
            is_knowledge_evidence_prompt([{"content": None}])
        )


class EffectiveTimeoutTest(unittest.TestCase):
    """单次调用时限：证据问答收紧，普通聊天不变。"""

    def test_knowledge_prompt_capped_below_total_budget(self) -> None:
        """证据问答取知识上限，不耗满整条 270 秒预算。"""
        # 默认配置下证据问答上限为配置的知识问答上限
        settings = Settings()
        self.assertEqual(
            effective_total_timeout(settings, 270.0, True),
            settings.chat_knowledge_generation_timeout_seconds,
        )
        # 知识上限必须短于整条生成总预算，给重生成留量
        self.assertLess(
            settings.chat_knowledge_generation_timeout_seconds,
            settings.chat_generation_total_timeout_seconds,
        )

    def test_general_prompt_keeps_remaining_budget(self) -> None:
        """普通聊天只受单次上限与剩余预算约束。"""
        # 剩余 270 秒时普通聊天可用满剩余预算
        settings = Settings()
        self.assertEqual(
            effective_total_timeout(settings, 270.0, False),
            270.0,
        )

    def test_remaining_budget_wins_when_smaller(self) -> None:
        """剩余预算更小时证据问答同样服从剩余预算。"""
        # 已耗大半预算时只剩 30 秒，不被知识上限放大
        settings = Settings()
        self.assertEqual(
            effective_total_timeout(settings, 30.0, True),
            30.0,
        )


class KnowledgePayloadTest(unittest.TestCase):
    """请求体收紧：输出上限与重复惩罚只加证据问答。"""

    def test_knowledge_payload_has_output_cap(self) -> None:
        """证据问答请求体带 max_tokens 与重复惩罚。"""
        # 默认配置组装证据问答请求体
        settings = Settings()
        payload = _payload(
            _FakeModel(), _KNOWLEDGE_MESSAGES, False, settings
        )
        # 输出上限与配置一致，防复读证据耗满时限
        self.assertEqual(
            payload["max_tokens"],
            settings.chat_knowledge_max_output_tokens,
        )
        self.assertGreater(settings.chat_knowledge_max_output_tokens, 0)
        # 重复惩罚与配置一致，抑制逐字复读循环
        self.assertEqual(
            payload["frequency_penalty"],
            settings.chat_knowledge_frequency_penalty,
        )

    def test_general_payload_not_capped(self) -> None:
        """普通聊天不加输出上限，长文写作不受影响。"""
        # 默认配置组装普通聊天请求体
        payload = _payload(
            _FakeModel(), _GENERAL_MESSAGES, False, Settings()
        )
        # 无 max_tokens 与重复惩罚字段
        self.assertNotIn("max_tokens", payload)
        self.assertNotIn("frequency_penalty", payload)


if __name__ == "__main__":
    unittest.main()

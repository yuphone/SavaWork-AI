"""智能搜索联网纯逻辑测试（Serper 解析与未配 Key 明示）。"""

# unittest：标准库测试框架
import unittest
# unittest.mock.patch：替换配置读取，隔离真实 .env
from unittest.mock import patch

# 待测：Serper 结果解析与联网搜索入口
from app.modules.chat.web_search import parse_serper_results, search_web


class SerperParseTest(unittest.TestCase):
    """Serper 返回解析：答案框、自然结果、去重与协议过滤。"""

    def test_parse_organic_and_answer_box(self) -> None:
        """答案框优先，自然结果带标题链接摘要日期。"""
        # 模拟 Serper 返回
        payload = {
            "answerBox": {
                "title": "答案来源",
                "link": "https://example.com/answer",
                "answer": "直接答案",
            },
            "organic": [
                {
                    "title": "结果一",
                    "link": "https://example.com/a",
                    "snippet": "摘要一",
                    "date": "2026-12-28",
                },
                {
                    "title": "重复链接",
                    "link": "https://example.com/a",
                    "snippet": "重复",
                },
                {
                    "title": "危险协议",
                    "link": "javascript:alert(1)",
                    "snippet": "应过滤",
                },
            ],
        }
        # 解析上限 8 条
        hits = parse_serper_results(payload, 8)
        # 答案框加结果一共两条，重复与危险协议被过滤
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0]["url"], "https://example.com/answer")
        self.assertEqual(hits[1]["title"], "结果一")
        self.assertEqual(hits[1]["date"], "2026-12-28")


class SearchWebUnconfiguredTest(unittest.IsolatedAsyncioTestCase):
    """未配 Key 时明确返回 unconfigured，不假装联网。"""

    async def test_unconfigured_notice(self) -> None:
        """SERPER_API_KEY 为空明示填哪，不调用接口。"""
        # 假配置：Key 为空
        fake_settings = type(
            "FakeSettings", (), {"serper_api_key": ""}
        )()
        with patch(
            "app.modules.chat.web_search.get_settings",
            return_value=fake_settings,
        ):
            result = await search_web("今天有什么新闻")
        # 状态未配置且说明含变量名
        self.assertEqual(result["status"], "unconfigured")
        self.assertIn("SERPER_API_KEY", result["notice"])
        self.assertEqual(result["hits"], [])


if __name__ == "__main__":
    unittest.main()

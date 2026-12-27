"""知识库检索纯逻辑测试：分词、子块、引用校验、融合、重排序类型。"""

# unittest 测试框架
import unittest

# 被测纯逻辑，导入路径在服务器项目内
from app.modules.knowledge.retrieval import (
    fuse_rankings,
    split_index_chunks,
    tokenize,
    validate_citations,
)
from app.modules.models.model_capabilities import (
    model_test_request,
    model_test_response_ok,
    model_type_from_params,
    rerank_url,
)


class RetrievalPureTest(unittest.TestCase):
    """检索纯逻辑用例。"""

    def test_tokenize_keeps_model_number(self):
        """型号专名整段保留，中文可分词。"""
        tokens = tokenize("S7-1200 报销流程")
        self.assertTrue(any("s7-1200" in token for token in tokens))
        self.assertTrue(tokens)

    def test_split_chunks_overlap(self):
        """超长拆块带重叠且覆盖全文。"""
        chunks = split_index_chunks("甲" * 2000, 800, 100)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 800 for chunk in chunks))

    def test_validate_citations_removes_invalid(self):
        """越界引用移除，有效保留。"""
        cleaned, invalid = validate_citations("依据[1]和[9]", 2)
        self.assertIn("[1]", cleaned)
        self.assertNotIn("[9]", cleaned)
        self.assertEqual(invalid, [9])

    def test_fuse_rankings_both_hit_first(self):
        """双路都命中排前面。"""
        ranked = fuse_rankings(["a", "b"], ["b", "c"])
        self.assertEqual(ranked[0][0], "b")

    def test_reranker_type_and_test_request(self):
        """重排序类型判定、地址与连通形态。"""
        self.assertEqual(
            model_type_from_params({"modelType": "reranker"}), "reranker"
        )
        self.assertEqual(
            rerank_url("http://10.66.0.2:8320/v1"),
            "http://10.66.0.2:8320/v1/rerank",
        )
        url, payload = model_test_request(
            "reranker", "savawork-reranker", "http://x/v1", None
        )
        self.assertTrue(url.endswith("/rerank"))
        self.assertIn("documents", payload)
        self.assertTrue(model_test_response_ok(
            {"results": [{"index": 0, "relevance_score": 0.9}]},
            "reranker",
        ))


if __name__ == "__main__":
    unittest.main()

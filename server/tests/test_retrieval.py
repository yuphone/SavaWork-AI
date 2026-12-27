"""知识库检索纯逻辑测试：分词、子块、引用、融合、证据门槛。"""

# unittest 测试框架
import unittest

# 被测纯逻辑，导入路径在服务器项目内
from app.modules.knowledge.retrieval import (
    evidence_gate,
    fuse_rankings,
    milvus_search_ef,
    prefilter_candidates,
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

    def test_milvus_search_ef_adapts_to_limit(self):
        """ef 至少 128 且始终大于 k，防 Milvus 拒绝搜索。"""
        # 当前召回 top_k=40、子块搜索 k=80，旧固定 ef=64
        # 会触发 ef should be larger than k；自适应后为 160
        self.assertEqual(milvus_search_ef(80), 160)
        # 小召回保留 128 下限，大召回按 k 的两倍增长
        self.assertEqual(milvus_search_ef(10), 128)
        self.assertEqual(milvus_search_ef(200), 400)
        # 任意正数 k 都必须满足 Milvus 的 ef>k 硬约束
        for limit in (1, 40, 64, 80, 128, 500):
            self.assertGreater(milvus_search_ef(limit), limit)

    def test_prefilter_drops_irrelevant_candidates(self):
        """向量低且 BM25 弱的候选不送精排，字面强命中保留。"""
        candidates = [
            {"elementId": "a", "vectorScore": 0.2, "bm25Norm": 0.3},
            {"elementId": "b", "vectorScore": 0.6, "bm25Norm": 0.0},
            {"elementId": "c", "vectorScore": 0.28, "bm25Norm": 1.0},
        ]
        kept = prefilter_candidates(candidates, 0.35)
        self.assertEqual([item["elementId"] for item in kept], ["b", "c"])

    def test_evidence_gate_reranked_strong_weak_none(self):
        """精排逐条过滤：强证据用、弱相关不用、无相关通用。"""
        strong = [{"score": 0.4}, {"score": 0.02}, {"score": 0.2}]
        status, hits, level, _top = evidence_gate(
            strong, True, 0.10, 0.03, 0.50, 8
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(len(hits), 2)
        status, hits, level, _top = evidence_gate(
            [{"score": 0.05}], True, 0.10, 0.03, 0.50, 8
        )
        self.assertEqual((status, level, hits), ("no_evidence", "weak", []))
        status, hits, level, _top = evidence_gate(
            [{"score": 0.01}], True, 0.10, 0.03, 0.50, 8
        )
        self.assertEqual((status, level), ("no_evidence", "none"))

    def test_evidence_gate_degraded_uses_vector_threshold(self):
        """精排降级改用更高向量下限，不拿融合序冒充相关。"""
        candidates = [
            {"vectorScore": 0.62}, {"vectorScore": 0.4},
        ]
        status, hits, level, _top = evidence_gate(
            candidates, False, 0.10, 0.03, 0.50, 8
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(len(hits), 1)
        status, hits, level, _top = evidence_gate(
            [{"vectorScore": 0.4}], False, 0.10, 0.03, 0.50, 8
        )
        self.assertEqual((status, level, hits), ("no_evidence", "weak", []))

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

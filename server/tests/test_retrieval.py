"""知识库检索纯逻辑测试：分词、子块、引用、融合、证据门槛。"""

# unittest 测试框架
import unittest

# 被测纯逻辑，导入路径在服务器项目内
from app.modules.knowledge.retrieval import (
    STRONG_EVIDENCE_GENERATION_FAILED_ANSWER,
    WEAK_EVIDENCE_ANSWER,
    apply_document_quota,
    cited_source_hits,
    correct_knowledge_refusal,
    ensure_answer_citations,
    element_index_text,
    evidence_gate,
    fuse_rankings,
    milvus_search_ef,
    prefilter_candidates,
    qualify_numeric_claims,
    query_variants,
    rerank_batches,
    rerank_document_text,
    salvage_grounded_answer,
    split_index_chunks,
    top_hit_log_items,
    tokenize,
    validate_answer_claims,
    validate_citations,
)
from app.modules.chat.context import build_model_messages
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

    def test_rerank_document_truncated_and_batched(self):
        """重排序单条截断防超上下文，候选分小批防整批降级。"""
        # 超长候选只截送模型文本，长度不超过上限
        self.assertEqual(len(rerank_document_text("甲" * 5000)), 1200)
        # 短文本原样保留
        self.assertEqual(rerank_document_text("工作存储器"), "工作存储器")
        # 40 条候选切 5 批、每批 8 条且不丢不重
        candidates = [{"elementId": str(i)} for i in range(40)]
        batches = rerank_batches(candidates)
        self.assertEqual([len(batch) for batch in batches], [8] * 5)
        self.assertEqual(
            [item["elementId"] for batch in batches for item in batch],
            [str(i) for i in range(40)],
        )

    def test_prefilter_drops_irrelevant_candidates(self):
        """向量低且 BM25 弱的候选不送精排，字面强命中保留。"""
        candidates = [
            {"elementId": "a", "vectorScore": 0.2, "bm25Norm": 0.3},
            {"elementId": "b", "vectorScore": 0.6, "bm25Norm": 0.0},
            {"elementId": "c", "vectorScore": 0.38, "bm25Norm": 1.0},
            {"elementId": "d", "vectorScore": 0.28, "bm25Norm": 1.0},
        ]
        kept = prefilter_candidates(candidates, 0.45)
        self.assertEqual([item["elementId"] for item in kept], ["b", "c"])

    def test_evidence_gate_reranked_strong_weak_none(self):
        """精排逐条过滤：强证据用、弱相关不用、无相关通用。"""
        strong = [
            {"score": 0.4, "documentId": "doc-a", "elementId": "a1"},
            {"score": 0.02, "documentId": "doc-a", "elementId": "a2"},
            {"score": 0.2, "documentId": "doc-a", "elementId": "a3"},
        ]
        status, hits, level, _top = evidence_gate(
            strong, True, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level), ("ok", "strong"))
        # 已有强证据时 0.2 的支持片段一并进上下文补齐
        # 规格表行，0.02 的无关片段仍被滤掉
        self.assertEqual(len(hits), 2)
        status, hits, level, _top = evidence_gate(
            [{"score": 0.2}], True, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level, hits), ("no_evidence", "weak", []))
        status, hits, level, _top = evidence_gate(
            [{"score": 0.05}], True, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level), ("no_evidence", "none"))

    def test_document_quota_and_same_document_support(self):
        """单文档配额防挤满，支持片段只取同文档。

        候选配额：同一资料最多 8 条进精排，其余资料补位；
        最终配额：同一资料最多 4 条进上下文；支持片段只
        认与强证据同一资料，别家弱片段不进上下文串答。
        """
        # candidates：两份资料各 20 条，配额后各保留 8 条
        candidates = (
            [{"documentId": "doc-a", "elementId": f"a{i}"}
             for i in range(20)]
            + [{"documentId": "doc-b", "elementId": f"b{i}"}
               for i in range(20)]
        )
        kept = apply_document_quota(candidates, 16, 8)
        self.assertEqual(len(kept), 16)
        self.assertEqual(
            sum(1 for item in kept if item["documentId"] == "doc-a"), 8
        )
        # ranked：doc-a 强证据 6 条、doc-b 强证据 4 条，
        # 另有 doc-c 支持片段 0.2 分，最终 doc-a 只留 4 条、
        # doc-c 支持片段因与强证据不同文档被排除
        ranked = (
            [{"score": 0.9 - i * 0.01, "documentId": "doc-a",
              "elementId": f"a{i}"} for i in range(6)]
            + [{"score": 0.8 - i * 0.01, "documentId": "doc-b",
                "elementId": f"b{i}"} for i in range(4)]
            + [{"score": 0.2, "documentId": "doc-c",
                "elementId": "c1"}]
        )
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(len(hits), 8)
        self.assertEqual(
            sum(1 for item in hits if item["documentId"] == "doc-a"), 4
        )
        self.assertNotIn(
            "doc-c", [item["documentId"] for item in hits]
        )
        # 同文档支持片段保留：doc-a 强 1 条加支持 1 条，
        # doc-b 支持片段排除
        _status, hits, _level, _top = evidence_gate(
            [
                {"score": 0.4, "documentId": "doc-a",
                 "elementId": "a1"},
                {"score": 0.2, "documentId": "doc-b",
                 "elementId": "b1"},
                {"score": 0.2, "documentId": "doc-a",
                 "elementId": "a2"},
            ],
            True, 0.30, 0.10, 0.60, 8,
        )
        self.assertEqual(
            [item["elementId"] for item in hits], ["a1", "a2"]
        )

    def test_rerank_text_includes_title_and_section(self):
        """精排文本带文档标题与章节，截断优先保留。"""
        # 短文本：标题章节在前、正文随后
        text = rerank_document_text(
            "正文内容", title="财务部_报销办法.md",
            section_path="第一章 总则",
        )
        self.assertIn("文档标题：财务部_报销办法.md", text)
        self.assertIn("章节：第一章 总则", text)
        self.assertIn("正文内容", text)
        # 超长文本：总长不超上限且标题章节不被截掉
        long_text = rerank_document_text(
            "甲" * 5000, title="某资料.md", section_path="某章节",
        )
        self.assertLessEqual(len(long_text), 1200)
        self.assertTrue(long_text.startswith("文档标题：某资料.md"))

    def test_evidence_gate_degraded_uses_vector_threshold(self):
        """精排降级改用更高向量下限，不拿融合序冒充相关。"""
        candidates = [
            {"vectorScore": 0.62}, {"vectorScore": 0.4},
        ]
        status, hits, level, _top = evidence_gate(
            candidates, False, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level), ("ok", "strong"))
        # 降级同样纳入下限减 0.10 内的支持片段
        self.assertEqual(len(hits), 1)
        status, hits, level, _top = evidence_gate(
            [{"vectorScore": 0.5}], False, 0.30, 0.10, 0.60, 8
        )
        self.assertEqual((status, level, hits), ("no_evidence", "weak", []))

    def test_strong_refusal_corrected_weak_keeps_not_found(self):
        """strong 拒答纠正重答；weak 仍未找到且不调用模型。

        真机样本：probe strong（topScore 0.635）回答却为
        弱证据未找到文案。纠正后须采用带证据重答；weak
        时拒答与证据一致，保留未找到明示不硬凑。
        """
        # asyncio：运行异步纠正函数
        import asyncio

        # 重生成调用计数，weak 分支应为零
        calls = []

        async def regenerate(refusal_text):
            """模拟带证据重答：记录调用并返回引用作答。"""
            # 记录首答拒答正文供断言
            calls.append(refusal_text)
            return "按资料流程逐项办理并交接清单[1]。"

        # strong 加弱证据文案拒答：纠正成功采用重答
        final, corrected, still = asyncio.run(
            correct_knowledge_refusal(
                WEAK_EVIDENCE_ANSWER, "strong", 3, regenerate,
            )
        )
        self.assertTrue(corrected)
        self.assertFalse(still)
        self.assertIn("[1]", final)
        self.assertEqual(len(calls), 1)
        # weak 同一拒答：原样保留未找到，不再调用模型
        final, corrected, still = asyncio.run(
            correct_knowledge_refusal(
                WEAK_EVIDENCE_ANSWER, "weak", 0, regenerate,
            )
        )
        self.assertEqual(final, WEAK_EVIDENCE_ANSWER)
        self.assertFalse(corrected)
        self.assertFalse(still)
        self.assertEqual(len(calls), 1)

    def test_strong_refusal_still_refused_shows_generation_failed(self):
        """strong 重答仍拒答：明示生成失败，不谎称未找到。"""
        # asyncio：运行异步纠正函数
        import asyncio

        async def regenerate(refusal_text):
            """模拟重答仍拒答。"""
            return WEAK_EVIDENCE_ANSWER

        # 纠正失败返回已检索到依据但生成失败文案
        final, corrected, still = asyncio.run(
            correct_knowledge_refusal(
                WEAK_EVIDENCE_ANSWER, "strong", 2, regenerate,
            )
        )
        self.assertFalse(corrected)
        self.assertTrue(still)
        self.assertEqual(
            final, STRONG_EVIDENCE_GENERATION_FAILED_ANSWER
        )
        self.assertNotIn("未找到足够相关", final)

    def test_partial_answer_with_citation_not_treated_as_refusal(self):
        """带引用部分作答不误判拒答，不触发纠正重生成。"""
        # asyncio：运行异步纠正函数
        import asyncio

        # 重生成调用计数，部分作答应为零
        calls = []

        async def regenerate(refusal_text):
            """不应被调用的占位重答。"""
            calls.append(refusal_text)
            return "不应采用"

        # 开头明示子项未提及其余按证据作答带引用：原样保留
        partial = "资料未提及办理时限，其余流程如下[1]。"
        final, corrected, still = asyncio.run(
            correct_knowledge_refusal(
                partial, "strong", 2, regenerate,
            )
        )
        self.assertEqual(final, partial)
        self.assertFalse(corrected)
        self.assertFalse(still)
        self.assertEqual(calls, [])

    def test_top_hit_log_items_carry_title_and_element_id(self):
        """probe 日志摘要带文档名、元素标识与分数。"""
        # 命中列表：文档名、元素标识、相关性分
        hits = [
            {"title": "行政部_新员工工位开通与账号清单交接.md",
             "elementId": "elm_1", "score": 0.6354},
            {"title": "其他资料.md", "elementId": "elm_2",
             "score": 0.585},
        ]
        # 摘要保留文档名与元素标识，分数三位小数
        items = top_hit_log_items(hits)
        self.assertEqual(
            items[0]["title"],
            "行政部_新员工工位开通与账号清单交接.md",
        )
        self.assertEqual(items[0]["elementId"], "elm_1")
        self.assertEqual(items[0]["score"], 0.635)

    def test_validate_answer_claims_blocks_fabricated_numbers(self):
        """数字型号不在证据原文出现即判无依据，防硬凑。"""
        # 证据只有 I/O 模块 64 点，回答安到 CPU 型号上
        evidence = ["QX40 输入模块 64 点，Q06HCPU 见规格表"]
        invalid = validate_answer_claims(
            "Q06HCPU 可能有 64 个 I/O 点，Q12HCPU 也有 64 个[1]。",
            evidence, "Q系列CPU模块的I/O点数是多少？",
        )
        # Q12HCPU 不在证据与问题中，必须被拦
        self.assertIn("Q12HCPU", invalid)
        # 64 与 Q06HCPU 各自在证据里但不同片段对应，
        # 同句共现校验必须拦下组合编造
        invalid = validate_answer_claims(
            "Q06HCPU 有 64 个 I/O 点。",
            ["QX40 输入模块 64 点", "Q06HCPU 见规格表"],
            "I/O点数是多少？",
        )
        self.assertIn("Q06HCPU+64", invalid)
        # 编造数值 4096 不在证据中，必须被拦
        invalid = validate_answer_claims(
            "Q06HCPU 为 4096 点。", evidence, "I/O点数是多少？"
        )
        self.assertIn("4096", invalid)
        # 中文数字同样校验，六十四不在证据数字集合外放行
        invalid = validate_answer_claims(
            "该模块六十四点。", evidence, "多少点？"
        )
        self.assertEqual(invalid, [])

    def test_validate_answer_claims_allows_grounded(self):
        """证据与问题中出现的数字型号、千分位写法放行。"""
        evidence = ["Q06HCPU 的 I/O 点数为 4,096 点"]
        invalid = validate_answer_claims(
            "1. Q06HCPU 为 4096 点[1]。", evidence, "Q06HCPU 多少点？"
        )
        self.assertEqual(invalid, [])


    def test_validate_claims_spec_table_list_not_cross_paired(self):
        """规格表式多型号多数字按最近型号配对，不交叉误拦。"""
        # 证据按 CPU 型号拆成两个片段，回答一句列两型号
        evidence = [
            "S7-1200入门手册 CPU 1211C 工作存储器 50 KB",
            "S7-1200入门手册 CPU 1214C 工作存储器 100 KB",
        ]
        invalid = validate_answer_claims(
            "CPU 1211C工作存储器50KB，CPU 1214C工作存储器100KB[1]。",
            evidence, "S7-1200 CPU 的工作存储器有多大？",
        )
        self.assertEqual(invalid, [])
        # 页码定位不是数值声明，不误拦
        invalid = validate_answer_claims(
            "CPU 1211C工作存储器50KB，见第139页[1]。",
            evidence, "S7-1200 CPU 的工作存储器有多大？",
        )
        self.assertEqual(invalid, [])
        # 单位换算等价：50KB 写成 51200 字节放行
        invalid = validate_answer_claims(
            "CPU 1211C工作存储器51200字节。",
            evidence, "工作存储器有多大？",
        )
        self.assertEqual(invalid, [])
        # 挽救只保留有依据句，编造句被剔除
        salvaged = salvage_grounded_answer(
            "CPU 1211C工作存储器50KB。CPU 1217C工作存储器999KB。",
            evidence, "工作存储器有多大？",
        )
        self.assertIn("50KB", salvaged)
        self.assertNotIn("999", salvaged)

    def test_validate_claims_unit_magnitude(self):
        """数值连单位整体核对，单位量级写错不靠裸数字放行。"""
        # 实测教训：证据 128KB，回答 128M 字节差 1024 倍
        invalid = validate_answer_claims(
            "工作 RAM 的大小是 128M 字节。",
            ["S7-1200 工作存储器 128 KB"],
            "S7-1200 CPU 的工作存储器有多大？",
        )
        self.assertIn("128M字节", invalid)
        # 同量纲等价写法放行：MB、M字节、KB 换算互通
        for answer, evidence in (
            ("工作存储器128MB。", ["工作存储器128M字节"]),
            ("工作存储器128MB。", ["工作存储器131072KB"]),
            ("工作存储器0.05MB。", ["工作存储器50KB"]),
            ("耗时1.5小时。", ["耗时90分钟"]),
            ("长度2米。", ["长度200厘米"]),
        ):
            self.assertEqual(
                validate_answer_claims(answer, evidence, "多少？"), []
            )
        # 跨量纲或量级错误拦截：秒不冒充小时、毫米不冒充米
        for answer, evidence in (
            ("耗时1.5小时。", ["耗时90秒"]),
            ("长度2米。", ["长度200毫米"]),
            ("工作存储器一百二十八兆字节。", ["工作存储器128KB"]),
        ):
            self.assertTrue(
                validate_answer_claims(answer, evidence, "多少？")
            )

    def test_validate_claims_scoped_to_question_entity(self):
        """问题点名型号时依据只认含该型号片段，防跨文档串答。"""
        # 实测教训（2026-12-28）：问 S7-1200 工作存储器，
        # 证据池混入三菱手册且其中确有 128M 字节，旧校验
        # 拼池核对靠别家真数字放行；空格写法本身抽取无误
        evidence = [
            "S7-1200入门手册 工作存储器 50KB",
            "三菱C语言控制器 工作RAM 128M字节",
        ]
        question = "S7-1200 CPU 的工作存储器有多大？"
        invalid = validate_answer_claims(
            "工作 RAM 的大小是 128M 字节。", evidence, question
        )
        self.assertIn("128M字节", invalid)
        # 逐句挽救共用同一校验与问题作用域，不绕过
        self.assertEqual(
            salvage_grounded_answer(
                "工作 RAM 的大小是 128M 字节。", evidence, question
            ),
            "",
        )
        # 同文档错行：存储卡 128MB 不冒充工作存储器，
        # 上下文窗口只命中泛词「存储」不算同窗
        invalid = validate_answer_claims(
            "工作存储器128MB。",
            ["S7-1200手册 工作存储器50KB。" + "填充" * 250
             + " SIMATIC存储卡 128MB"],
            question,
        )
        self.assertIn("128MB", invalid)
        # 同义改写词证据里没有，不误拦有据数值
        self.assertEqual(
            validate_answer_claims(
                "内存为50KB。", ["S7-1200 工作存储器 50KB"], question
            ),
            [],
        )

    def test_table_content_enters_index_text(self):
        """表格整表原文入索引，数值行不再只靠摘要召回。"""
        # 假元素：摘要不含数值，整表原文含工作存储器行
        from types import SimpleNamespace

        element = SimpleNamespace(
            section_path="CPU 规格", element_type="table",
            summary="CPU 规格表", caption="表 1",
            content="1211C 工作存储器 50KB；1214C 工作存储器 100KB",
        )
        text = element_index_text(element)
        self.assertIn("50KB", text)
        self.assertIn("CPU 规格表", text)

    def test_query_variants_keyword_route(self):
        """查询改写保留型号指标词、去掉通用疑问虚词。"""
        variants = query_variants("S7-1200 CPU 的工作存储器有多大？")
        self.assertEqual(variants[0], "S7-1200 CPU 的工作存储器有多大？")
        self.assertTrue(any("工作" in item or "存储器" in item
                            for item in variants[1:]))
        self.assertTrue(all("多大" not in item for item in variants[1:]))
        # 多路融合：关键词路靠前命中也能进候选前列
        ranked = fuse_rankings(["a", "b"], ["c", "a"], ["c"])
        self.assertEqual(ranked[0][0], "c")

    def test_rerank_text_query_window_keeps_deep_row(self):
        """超长整表精排摘录含关键词深处行，不只取前段。"""
        text = "表头" * 1000 + "工作存储器 50KB" + "尾" * 1000
        excerpt = rerank_document_text(text, query="工作存储器多大")
        self.assertLessEqual(len(excerpt), 1200)
        self.assertIn("50KB", excerpt)

    def test_cited_source_hits_only_actual_citations(self):
        """出处只挂实际引用片段，无引用回答不挂出处。"""
        hits = [{"elementId": "a"}, {"elementId": "b"},
                {"elementId": "c"}]
        cited = cited_source_hits("结论[2]，补充[2][1]。", hits)
        self.assertEqual(
            [item["elementId"] for item in cited], ["b", "a"]
        )
        self.assertEqual(
            cited_source_hits("企业资料中未找到依据。", hits), []
        )


    def test_validate_claims_cross_fragment_same_document(self):
        """同资料表头与数值行分属片段时合法规格表不误拦。"""
        # 实测（2026-12-28）：索引全 done、精排 strong
        # topScore 0.913，仍 claims unsupported 明示无依据。
        # 表头型号与数值行被解析拆成相邻元素，逐片段共现
        # 与数字开头型号（1211C）旧正则抓不到是误拦根因
        evidence = [
            "S7-1200入门手册.PDF第139页CPU规格 1211C 1214C",
            "S7-1200入门手册.PDF第139页CPU规格 "
            "工作存储器 50KB 100KB",
        ]
        question = "S7-1200 CPU 的工作存储器有多大？"
        self.assertEqual(validate_answer_claims(
            "CPU1211C工作存储器50KB，CPU1214C工作存储器100KB[1]。",
            evidence, question,
        ), [])
        # 列表式回答逐行挽救，合法行保留、编造行剔除
        salvaged = salvage_grounded_answer(
            "1211C工作存储器50KB\n1217C工作存储器999KB\n",
            evidence, question,
        )
        self.assertIn("50KB", salvaged)
        self.assertNotIn("999", salvaged)
        # 跨资料串答仍拦：别家文档真数字不借用
        self.assertTrue(validate_answer_claims(
            "工作RAM大小128M字节。",
            evidence + ["三菱手册.pdf第2页 工作RAM 128M字节"],
            question,
        ))
        # Kbyte 单位写法等价放行
        self.assertEqual(validate_answer_claims(
            "工作存储器50KB。",
            ["S7-1200 工作存储器 50 Kbyte"], question,
        ), [])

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


    def test_ensure_citations_fills_missing(self):
        """漏标引用时按句匹配证据补编号，出处可落库。"""
        hits = [
            {"elementId": "a", "title": "三菱手册",
             "content": "工作RAM 128M字节"},
            {"elementId": "b", "title": "S7-1200入门手册",
             "content": "1211C 工作存储器 25KB，1214C 50KB"},
        ]
        answer = ensure_answer_citations(
            "S7-1200 工作存储器 1211C 为 25KB。", hits)
        self.assertIn("[2]", answer)
        self.assertEqual(
            [h["elementId"] for h in cited_source_hits(answer, hits)],
            ["b"])
        # 已有引用不重复补
        kept = ensure_answer_citations("结论 25KB[2]。", hits)
        self.assertEqual(kept.count("[2]"), 1)

    def test_qualify_numeric_claims_adds_model(self):
        """数值未写型号时按证据表格补型号限定。"""
        # 实测（2026-12-28）：回答只写 25KB 带出处，25KB
        # 是入门指南表格 CPU 1212C 一列的值，不写型号
        # 以偏概全；后处理须补成 25 KB（1212C）
        evidence = [
            "S7-1200入门指南.PDF第7页| 特征 | CPU 1212C |\n"
            "|---|---|\n| 工作存储器 | 25 KB |",
        ]
        question = "S7-1200 CPU 的工作存储器有多大？"
        answer = qualify_numeric_claims(
            "S7-1200 CPU 的工作存储器容量为 25 KB。[4]",
            evidence, question,
        )
        self.assertIn("25 KB（1212C）", answer)
        # 补完仍过数字型号校验，不串型号
        self.assertEqual(
            validate_answer_claims(answer, evidence, question), []
        )
        # 已写具体型号不重复补
        kept = qualify_numeric_claims(
            "1212C 工作存储器 25KB。", evidence, question,
        )
        self.assertEqual(kept.count("1212C"), 1)
        # 同一数值多个型号都成立时逐个列出
        both = qualify_numeric_claims(
            "S7-1200 工作存储器 25KB。",
            evidence + [
                "S7-1200入门指南.PDF第6页| 特征 | CPU 1211C |\n"
                "|---|---|\n| 工作存储器 | 25 KB |",
            ],
            question,
        )
        self.assertIn("1211C", both)
        self.assertIn("1212C", both)
        # 多列规格表按列对齐，不把别列型号补进来
        multi = qualify_numeric_claims(
            "S7-1200 工作存储器 50KB。",
            [
                "S7-1200手册第1页| 特征 | 1211C | 1214C |\n"
                "|---|---|---|\n| 工作存储器 | 25KB | 50KB |",
            ],
            question,
        )
        self.assertIn("50KB（1214C）", multi)
        self.assertNotIn("1211C", multi)
        # 证据无型号候选时原样保留，不猜
        plain = qualify_numeric_claims(
            "工作存储器 25KB。",
            ["S7-1200 工作存储器 25KB"], question,
        )
        self.assertEqual(plain, "工作存储器 25KB。")
        # 实测串错（2026-12-28）：摘要「分别为」列举曾把
        # 1214C（实际 50KB）补到 25KB 上；非表格文本不作
        # 归属依据，只认表格同列确证的 1211C、1212C
        summary = (
            "S7-1200 CPU 1211C、1212C、1214C 工作存储器"
            "分别为 25KB、25KB、50KB"
        )
        strict = qualify_numeric_claims(
            "S7-1200 CPU 的工作存储器容量为 25 KB。[4]",
            evidence + [
                "S7-1200入门指南.PDF第6页| 特征 | CPU 1211C |\n"
                "|---|---|\n| 工作存储器 | 25 KB |",
                summary,
            ],
            question,
        )
        self.assertIn("25 KB（1211C、1212C）", strict)
        self.assertNotIn("1214C", strict)
        # 只有摘要列举、无表格确证时不补，不猜
        summary_only = qualify_numeric_claims(
            "S7-1200 工作存储器 25KB。", [summary], question,
        )
        self.assertEqual(
            summary_only, "S7-1200 工作存储器 25KB。")
        # HTML 表格（MinerU 常见输出）同列确证，多列不串列
        html = qualify_numeric_claims(
            "S7-1200 工作存储器 25KB。",
            [
                "S7-1200<table><tr><th>特征</th><th>1211C</th>"
                "<th>1212C</th><th>1214C</th></tr>"
                "<tr><td>工作存储器</td><td>25KB</td>"
                "<td>25KB</td><td>50KB</td></tr></table>",
            ],
            question,
        )
        self.assertIn("25KB（1211C、1212C）", html)
        self.assertNotIn("1214C", html)
        # 无分隔行、表头格多型号、首列格多型号、错行数值
        # 都属不确定，一律不补
        for uncertain in (
            "S7-1200| 特征 | CPU 1212C |\n"
            "| 工作存储器 | 25 KB |",
            "S7-1200| 特征 | 1211C 1214C |\n"
            "|---|---|\n| 工作存储器 | 25 KB |",
            "S7-1200| 型号 | 工作存储器 |\n"
            "|---|---|\n| 1211C、1214C | 25 KB |",
            "S7-1200| 特征 | CPU 1214C |\n"
            "|---|---|\n| 电源电压 | 25 KB |",
        ):
            kept_uncertain = qualify_numeric_claims(
                "S7-1200 CPU 的工作存储器容量为 25 KB。",
                [uncertain], question,
            )
            self.assertNotIn("（", kept_uncertain)
        # 行首列单型号同行确证可补
        row_first = qualify_numeric_claims(
            "S7-1200 工作存储器 25KB。",
            [
                "S7-1200| 型号 | 工作存储器 |\n"
                "|---|---|\n| 1212C | 25 KB |",
            ],
            question,
        )
        self.assertIn("25KB（1212C）", row_first)

    def test_knowledge_prompt_lists_all_and_cites(self):
        """提示词要求分型号列全、逐行标注引用。"""
        messages = build_model_messages(
            personal_memory="", summary_text="", recent_rounds=[],
            current_content="工作存储器多大", attachment_text="",
            route_notice="", general_disclaimer=False,
            knowledge_text="[1] 证据")
        text = messages[-1]["content"]
        self.assertIn("逐行列全", text)
        self.assertIn("不得只取第一个", text)
        self.assertIn("标注出处编号", text)

if __name__ == "__main__":
    unittest.main()


class GraphPureTest(unittest.TestCase):
    """图谱纯逻辑用例：归一、校验、加权融合、图路预过滤。"""

    def test_normalize_and_validate(self):
        """归一合并写法；证据不在原文与低置信关系丢弃。"""
        from app.modules.knowledge.retrieval import (
            normalize_entity_name, validate_graph_extraction,
        )
        self.assertEqual(
            normalize_entity_name("S7-1200"), normalize_entity_name("s7 1200")
        )
        source = "CPU 1212C 支持 PROFINET 通信。"
        payload = {
            "entities": [
                {"name": "CPU 1212C", "type": "Product", "aliases": []},
                {"name": "PROFINET", "type": "Concept", "aliases": []},
                {"name": "不存在实体", "type": "Product", "aliases": []},
                {"name": "CPU 1212C", "type": "Wrong", "aliases": []},
            ],
            "relations": [
                {"subject": "CPU 1212C", "object": "PROFINET",
                 "relText": "支持", "evidence": "CPU 1212C 支持 PROFINET",
                 "confidence": 0.9},
                {"subject": "CPU 1212C", "object": "PROFINET",
                 "relText": "依赖", "evidence": "编造证据",
                 "confidence": 0.9},
                {"subject": "CPU 1212C", "object": "PROFINET",
                 "relText": "依赖", "evidence": "支持 PROFINET",
                 "confidence": 0.3},
            ],
        }
        entities, relations = validate_graph_extraction(payload, source)
        self.assertEqual(len(entities), 2)
        self.assertEqual(len(relations), 1)
        self.assertEqual(relations[0]["relType"], "支持")

    def test_skip_short_without_entity_signal(self):
        """无实体短元素跳过；型号词形与标题不跳过。"""
        from app.modules.knowledge.retrieval import graph_skip_reason
        self.assertEqual(graph_skip_reason("", "text"), "empty")
        self.assertEqual(graph_skip_reason("— 12 —", "text"),
                         "no_meaningful")
        self.assertEqual(graph_skip_reason("注意", "text"), "too_short")
        # 含型号词形的短元素可能是实体，不跳过
        self.assertIsNone(graph_skip_reason("CPU 1212C", "text"))
        self.assertIsNone(graph_skip_reason("PROFINET 接口", "text"))
        # 标题不按长度跳过
        self.assertIsNone(graph_skip_reason("安装", "heading"))
        # 正常长文本不跳过
        self.assertIsNone(graph_skip_reason(
            "报销流程需要部门负责人审批后提交财务。", "text"))

    def test_build_chunks_merges_adjacent_same_document(self):
        """相邻同资料合并；跨资料不合并；超长拆片。"""
        from types import SimpleNamespace

        from app.modules.knowledge.retrieval import build_graph_chunks

        def entry(doc, idx, text):
            """造条目：元素桩加文本。"""
            return {
                "element": SimpleNamespace(
                    id=f"elm_{doc}_{idx}", document_id=doc,
                    document_version_id="v1",
                ),
                "text": text,
            }

        chunks = build_graph_chunks(
            [entry("d1", 1, "甲" * 100), entry("d1", 2, "乙" * 100),
             entry("d2", 3, "丙" * 100)],
            max_chars=500, max_elements=20,
        )
        self.assertEqual([len(c) for c in chunks], [2, 1])
        # 元素数上限切块
        chunks = build_graph_chunks(
            [entry("d1", i, "甲") for i in range(5)],
            max_chars=500, max_elements=2,
        )
        self.assertEqual([len(c) for c in chunks], [2, 2, 1])
        # 超长元素拆片，每片独立成块
        chunks = build_graph_chunks(
            [entry("d1", 1, "甲" * 1200)],
            max_chars=500, max_elements=20,
        )
        self.assertEqual(len(chunks), 3)
        self.assertEqual(
            "".join(c[0]["text"] for c in chunks), "甲" * 1200)

    def test_attribute_to_containing_elements(self):
        """实体归属出现元素；关系归属证据元素不整块乱挂。"""
        from types import SimpleNamespace

        from app.modules.knowledge.retrieval import (
            attribute_graph_extraction,
        )

        def entry(idx, text):
            """造条目：元素桩加文本。"""
            return {
                "element": SimpleNamespace(id=f"elm_{idx}"),
                "text": text,
            }

        entries = [
            entry(1, "CPU 1212C 支持 PROFINET 通信。"),
            entry(2, "1214C 工作存储器 50 KB。"),
        ]
        entities = [
            {"name": "CPU 1212C", "type": "Product",
             "key": "cpu1212c", "aliases": []},
            {"name": "PROFINET", "type": "Concept",
             "key": "profinet", "aliases": []},
            {"name": "1214C", "type": "Product",
             "key": "1214c", "aliases": []},
        ]
        relations = [{
            "subject": "CPU 1212C", "object": "PROFINET",
            "relType": "支持", "relText": "支持",
            "evidence": "CPU 1212C 支持 PROFINET",
            "confidence": 0.9,
        }]
        result = attribute_graph_extraction(entities, relations, entries)
        self.assertEqual(
            {e["name"] for e in result["elm_1"][0]},
            {"CPU 1212C", "PROFINET"})
        self.assertEqual(
            {e["name"] for e in result["elm_2"][0]}, {"1214C"})
        self.assertEqual(len(result["elm_1"][1]), 1)
        self.assertEqual(len(result["elm_2"][1]), 0)

    def test_parse_payload_tolerates_fence_preamble_trailing_comma(self):
        """围栏、前后说明、尾随逗号宽容解析；无 JSON 抛分类错。"""
        from app.modules.knowledge.retrieval import parse_graph_payload
        payload = parse_graph_payload(
            "以下是抽取结果：\n```json\n"
            '{"entities": [{"name": "甲", "type": "Concept",'
            ' "aliases": [],}], "relations": [],}\n```\n完成')
        self.assertEqual(len(payload["entities"]), 1)
        # 缺键补空是合法无实体结果
        self.assertEqual(parse_graph_payload("{}"),
                         {"entities": [], "relations": []})
        with self.assertRaises(ValueError):
            parse_graph_payload("模型没有输出 JSON")

    def test_classify_graph_error(self):
        """超时/解析可重试；鉴权不可重试停领等修配置。"""
        import httpx

        from app.modules.knowledge.retrieval import classify_graph_error
        self.assertEqual(
            classify_graph_error(httpx.ReadTimeout("t")),
            ("MODEL_TIMEOUT", True))
        self.assertEqual(
            classify_graph_error(ValueError("OUTPUT_PARSE: x")),
            ("OUTPUT_PARSE", True))
        request = httpx.Request("POST", "http://model/v1")
        auth = httpx.HTTPStatusError(
            "401", request=request,
            response=httpx.Response(401, request=request))
        self.assertEqual(classify_graph_error(auth),
                         ("MODEL_AUTH", False))
        busy = httpx.HTTPStatusError(
            "429", request=request,
            response=httpx.Response(429, request=request))
        self.assertEqual(classify_graph_error(busy),
                         ("MODEL_HTTP_429", True))

    def test_chunk_split_keeps_successful_half(self):
        """拆半一半毒块失败，另一半成功元素不整块 failed。"""
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        import app.modules.knowledge.retrieval as retrieval

        async def fake_payload(model, text):
            """含毒标记文本模拟解析失败，其余返回空抽取。"""
            if "毒块" in text:
                raise ValueError("OUTPUT_PARSE: 模拟")
            return {"entities": [], "relations": []}

        def entry(idx, text):
            """造条目：元素桩加文本。"""
            return {"element": SimpleNamespace(id=f"elm_{idx}"),
                    "text": text}

        chunk = [entry(1, "正常元素一"), entry(2, "正常元素二"),
                 entry(3, "毒块元素"), entry(4, "正常元素四")]
        with patch.object(retrieval, "_extract_graph_payload",
                          fake_payload):
            results, failures = asyncio.run(
                retrieval._extract_graph_chunk(
                    None, chunk, asyncio.Semaphore(2)))
        # 成功三元素保留结果，只有毒块元素进失败字典
        self.assertEqual(set(results), {"elm_1", "elm_2", "elm_4"})
        self.assertEqual(set(failures), {"elm_3"})
        self.assertEqual(failures["elm_3"][0], "OUTPUT_PARSE")

    def test_weighted_fuse_and_graph_prefilter(self):
        """图路权重 0.8；图命中候选过预过滤送精排。"""
        from app.modules.knowledge.retrieval import fuse_weighted_rankings
        fused = fuse_weighted_rankings([(["a"], 1.0), (["b"], 0.8)])
        self.assertEqual(fused[0][0], "a")
        kept = prefilter_candidates(
            [{"vectorScore": 0.0, "bm25Norm": 0.0,
              "bm25Score": 0.0, "graphScore": 0.8}], 0.45,
        )
        self.assertEqual(len(kept), 1)

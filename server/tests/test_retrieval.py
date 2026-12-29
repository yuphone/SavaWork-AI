"""知识库检索纯逻辑测试：分词、子块、引用、融合、证据门槛。"""

# unittest 测试框架
import unittest

# 被测纯逻辑，导入路径在服务器项目内
from app.modules.knowledge.retrieval import (
    INDEX_TEXT_VERSION,
    STRONG_EVIDENCE_GENERATION_FAILED_ANSWER,
    WEAK_EVIDENCE_ANSWER,
    apply_document_quota,
    apply_literal_rerank_bonus,
    bm25_index_tokens,
    bm25_query_tokens,
    cited_source_hits,
    correct_knowledge_refusal,
    ensure_answer_citations,
    element_index_text,
    evidence_excerpt_text,
    evidence_gate,
    fuse_rankings,
    literal_match_scores,
    milvus_search_ef,
    prefilter_candidates,
    qualify_numeric_claims,
    query_variants,
    rerank_batches,
    retrieval_diagnostics,
    rerank_document_text,
    salvage_grounded_answer,
    sort_candidates_for_quota,
    split_index_chunks,
    top_hit_log_items,
    tokenize,
    validate_answer_claims,
    validate_citations,
    _focus_bearing_hits,
    _neighbor_cap,
    _order_hits_with_neighbors,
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


    def test_validate_claims_slash_speed_enumeration(self):
        """斜杠并列速率清单照抄放行，不当型号遮蔽。

        测评 tech14：规格表同一格斜杠连写五档速率，
        整串形似斜杠型号被遮蔽，格内数值在允许声明
        池中消失、回答照抄清单反被判无依据。只认数
        值加单位形态，领域无关。
        """
        # 证据规格行斜杠并列五档速率
        evidence = [
            "AB12-16CCL-M传输速度"
            "156kbps/625kbps/2.5Mbps/5Mbps/10Mbps，"
            "最大连接64站"
        ]
        invalid = validate_answer_claims(
            "传输速度为156kbps、625kbps、2.5Mbps、"
            "5Mbps、10Mbps，最大连接64站。",
            evidence,
            "AB12-16CCL-M支持哪些传输速度？最多连接多少站？",
        )
        self.assertEqual(invalid, [])
        # 清单外档位仍判无依据，防斜杠形态放行编造
        invalid = validate_answer_claims(
            "支持20Mbps。",
            evidence,
            "AB12-16CCL-M支持哪些传输速度？",
        )
        self.assertIn("20Mbps", invalid)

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

    def test_unit_variant_and_clause_salvage_tech01(self):
        """单位变体归一与多声明同句逐子句挽救。

        测评 tech-01 形态：stage=ok、hitCount 8 却零
        引用整题拒答。断点不在召回与证据门槛，而在生
        成后校验挽救：证据单位写微符号 µs、回答写希
        腊字母 μs/微秒时旧校验量纲对不上整句判无依
        据；速度与指令种数个数多声明写在同一句时一
        处无依据整句全弃、挽救为空走拒答。修复后单
        位 Unicode 变体同量纲核对，整句未通过逐子句
        保留有依据子项，量级错误子句仍被剥离。夹具
        只用通用系列码与单位形态，领域无关。
        """
        # 问题与证据：证据速度单位用微符号写法、电阻
        # 用欧姆符号写法，与回答希腊字母写法不同源
        question = (
            "AB1X系列的运算处理速度是多少？"
            "应用指令有多少种、多少个？"
        )
        evidence = [
            "AB1X系列硬件篇 第3页 运算处理速度 "
            "基本指令 0.065µs/指令 应用指令 "
            "219种 498个 电阻 10kΩ",
        ]
        # 回答用希腊字母 μs 与微秒写法：同量纲放行，
        # 不因单位符号变体整句判无依据
        for answer in (
            "AB1X系列运算处理速度为0.065μs，"
            "应用指令219种、498个[1]。",
            "运算处理速度0.065微秒，"
            "应用指令219种、498个[1]。",
            "电阻10kΩ，应用指令219种[1]。",
        ):
            self.assertEqual(
                validate_answer_claims(
                    answer, evidence, question
                ),
                [],
            )
        # 多声明同句一处编造：逐子句挽救保留速度与
        # 种数个数子项、剥离编造子句，引用不丢失，
        # 整答不因一句越界全弃走拒答
        salvaged = salvage_grounded_answer(
            "AB1X系列运算处理速度为0.065μs，"
            "应用指令219种、498个，"
            "另有999个扩展指令[1]。",
            evidence, question,
        )
        self.assertIn("0.065μs", salvaged)
        self.assertIn("219种", salvaged)
        self.assertIn("498个", salvaged)
        self.assertIn("[1]", salvaged)
        self.assertNotIn("999", salvaged)
        # 量级错误子句仍剥离：999μs 无依据不借子句
        # 挽救保留，有依据子句保留且引用保全
        salvaged = salvage_grounded_answer(
            "电阻10kΩ，运算处理速度999μs[1]。",
            evidence, question,
        )
        self.assertIn("10kΩ", salvaged)
        self.assertNotIn("999", salvaged)

    def test_bearing_clause_head_and_multi_subitem_salvage(self):
        """承载行置顶、多子项证据行挽救与单位变体补齐。

        测评 tech-01 形态：stage=ok、hitCount 8、
        neighborCount 2 多轮仍整题拒答零引用。断点不在
        召回与门槛：摘录按原行序呈现时泛称行在前、承
        载行埋尾部，模型拒答或回答校验未通过后逐句挽
        救为空即整答归零，证据池中各子项承载行齐全也
        无从补回；纳秒/μsec/μS/上标标签隔断的单位写
        法旧表不认，数值丢量纲整句被剥。修复后摘录逐
        子问承载行置顶（总长不超基础摘录）、多子项挽
        救为空时逐字抽取证据承载行逐行校验挂引用、单
        子项无依据仍返回空。夹具只用通用系列码与单位
        形态，领域无关。
        """
        question = (
            "AB1X系列的运算处理速度是多少？"
            "应用指令有多少种、多少个？"
        )
        # 摘录置顶：三十行泛称行在前、承载行在表尾，
        # 摘录开头即速度行与计数行，总长不膨胀
        rows = ["<table><tr><td>项目</td><td>规格</td></tr>"]
        for index in range(30):
            rows.append(
                f"<tr><td>应用指令说明{index} "
                "运算处理速度注意事项</td>"
                f"<td>{index}ms 通用说明填充文字</td></tr>"
            )
        rows.append(
            "<tr><td>运算处理速度</td>"
            "<td>基本指令 0.065μs/指令</td></tr>"
        )
        rows.append(
            "<tr><td>指令数</td>"
            "<td>应用指令 219种 498个</td></tr></table>"
        )
        excerpt = evidence_excerpt_text(
            "".join(rows), question, 4000
        )
        self.assertTrue(excerpt.startswith("运算处理速度"))
        self.assertIn("219种 498个", excerpt[:120])
        self.assertLessEqual(len(excerpt), 2000)
        # 单位变体同量纲：纳秒换算、μsec/μS 写法与上
        # 标标签隔断的证据单位都不误剥带单位声明
        for answer, evidence in (
            (
                "运算处理速度65纳秒，应用指令219种498个[1]。",
                ["AB1X 运算处理速度0.065μs 应用指令219种498个"],
            ),
            (
                "运算处理速度0.065μs，应用指令219种498个[1]。",
                ["AB1X 运算处理速度0.065μsec/指令 "
                 "应用指令219种498个"],
            ),
            (
                "运算处理速度0.065μs，应用指令219种498个[1]。",
                ["AB1X 运算处理速度0.065μS/指令 "
                 "应用指令219种498个"],
            ),
            (
                "运算处理速度0.065μs，应用指令219种498个[1]。",
                ["AB1X 运算处理速度0.065μ<sup>s</sup>/指令 "
                 "应用指令219种498个"],
            ),
        ):
            self.assertEqual(
                validate_answer_claims(
                    answer, evidence, question
                ),
                [],
            )
        # 多子项挽救：模型整答编造或显式拒答、逐句挽
        # 救为空时，逐字抽取证据承载行并挂引用，不整
        # 答归零走明示不知道
        evidence = [
            "AB1X系列硬件篇 第3页 运算处理速度 "
            "基本指令 0.065μs/指令 应用指令 219种 498个",
        ]
        for answer in (
            "运算处理速度999μs，应用指令888种777个[1]。",
            "企业资料中未找到足够依据，"
            "我不知道这个问题的企业资料结论。",
        ):
            salvaged = salvage_grounded_answer(
                answer, evidence, question
            )
            self.assertIn("0.065μs", salvaged)
            self.assertIn("219种", salvaged)
            self.assertIn("498个", salvaged)
            self.assertIn("[1]", salvaged)
            self.assertNotIn("999", salvaged)
        # 单子项无依据仍返回空：证据行挽救只认多子项
        # 形态，串答与骨架口径不变
        self.assertEqual(
            salvage_grounded_answer(
                "工作 RAM 的大小是 128M 字节。",
                [
                    "S7-1200入门手册 工作存储器 50KB",
                    "三菱C语言控制器 工作RAM 128M字节",
                ],
                "S7-1200 CPU 的工作存储器有多大？",
            ),
            "",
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

    def test_table_unit_inheritance_and_scope_fallback(self):
        """表格裸数值继承表头/行标签单位，不整行误剥。

        测评 tech 多题：宽度(mm)/重量(kg)/消耗功率(W)
        只标在表头或行标签，单元格写裸数值，回答带
        单位写法旧校验误判无依据只剩骨架。问题点名
        完整型号不在证据片段原文时作用域回落全池，
        问题型号与数值不再要求同片段共现。
        """
        # Markdown 表：行标签标单位，单元格裸数值
        evidence = [
            "硬件手册第1页| 型号 | FX3G-14M | FX3G-40M |\n"
            "|---|---|---|\n"
            "| 宽度(mm) | 90 | 130 |\n"
            "| 重量(kg) | 0.50 | 0.85 |",
        ]
        question = "FX3G-14M、40M的宽度和重量分别是多少？"
        self.assertEqual(validate_answer_claims(
            "FX3G-14M宽度90mm，重量0.50kg[1]。\n"
            "FX3G-40M宽度130mm，重量0.85kg[1]。",
            evidence, question,
        ), [])
        # HTML 表：同列表头标单位，数据行裸数值
        html_evidence = [
            "手册<table><tr><th>型号</th><th>消耗功率(W)</th></tr>"
            "<tr><td>FX3U-16M</td><td>30</td></tr>"
            "<tr><td>FX3U-64M</td><td>45</td></tr></table>",
        ]
        self.assertEqual(validate_answer_claims(
            "FX3U-16M消耗功率30W，FX3U-64M消耗功率45W。",
            html_evidence, "FX3U-16M、64M消耗功率是多少？",
        ), [])
        # 单位量级写错仍拦：90mm 不认 90cm 冒充
        self.assertTrue(validate_answer_claims(
            "FX3G-14M宽度90cm。", evidence, question,
        ))
        # 作用域为空回落：证据只写系列名，问题点名完整
        # 型号，数值仍按证据池核对不全剥
        scoped = validate_answer_claims(
            "FX3G-14M宽度90mm。",
            ["FX3G系列手册| 指标 | 数值 |\n|---|---|\n| 宽度(mm) | 90 |"],
            question,
        )
        self.assertEqual(scoped, [])
        # 挽救不保留骨架与编造值：只剩标签行加编造数
        # 值时，单句并列双指标按子项逐字抽取证据宽度/
        # 重量行挂引用（tech-07 修复），骨架与 999 不
        # 保留、不整答归零走明示
        salvaged = salvage_grounded_answer(
            "- FX3G-14M：\n- FX3G-40M：\n"
            "FX3G-14M宽度999mm。",
            evidence, question,
        )
        self.assertIn("宽度(mm) 90 130", salvaged)
        self.assertIn("重量(kg) 0.50 0.85", salvaged)
        self.assertIn("[1]", salvaged)
        self.assertNotIn("999", salvaged)

    def test_titled_document_weak_score_still_used(self):
        """点名资料标题时弱分片段按强证据用（fin-01）。

        问题按《某范例》点名提问，相关性已由字面确证，
        预过滤不挡、精排弱分不判弱证据拒答；未点名时
        弱分口径不变，只取点名资料片段防串答。
        """
        # 候选：点名资料弱分与别家资料弱分各一条
        candidates = [
            {"title": "财务部_原始凭证粘贴与报销单填写范例.md",
             "score": 0.18, "vectorScore": 0.40,
             "documentId": "doc_a", "elementId": "elm_a"},
            {"title": "其他资料.md", "score": 0.20,
             "vectorScore": 0.41, "documentId": "doc_b",
             "elementId": "elm_b"},
        ]
        question = "按《原始凭证粘贴与报销单填写范例》，谁签字？"
        # 预过滤：向量低于下限也因点名确证保留送精排
        kept = prefilter_candidates(candidates, 0.45, question)
        self.assertIn(candidates[0], kept)
        # 证据门槛：弱分但点名确证，按强证据只用该资料
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual(status, "ok")
        self.assertEqual(level, "strong")
        self.assertEqual(
            [hit["documentId"] for hit in hits], ["doc_a"]
        )
        # 未点名时弱分仍判 weak，不放松通用门槛
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 12,
            query="谁签字？",
        )
        self.assertEqual(status, "no_evidence")
        self.assertEqual(level, "weak")
        self.assertEqual(hits, [])

    def test_title_enters_index_text_bm25_weighted_v3(self):
        """标题入向量/BM25 索引、BM25 标题词元加权、版本 v3。

        模板化资料正文高度相似、系列名只在标题里时，标题
        不入索引两路都召不回目标资料；v3 版本后缀触发存量
        全元素重向量化，BM25 标题词元 3 倍词频防正文偶然
        同词反超点名命中。
        """
        # 假元素：正文不含资料名，标题含系列名
        from types import SimpleNamespace

        element = SimpleNamespace(
            section_path="第一章", element_type="text",
            summary=None, caption=None,
            content="宽度与重量见规格表",
        )
        # 向量/BM25 共用索引文本含标题在前、正文随后
        text = element_index_text(element, "AlphaGuide手册.pdf")
        self.assertIn("AlphaGuide手册.pdf", text)
        self.assertIn("宽度与重量见规格表", text)
        self.assertLess(
            text.index("AlphaGuide"), text.index("宽度")
        )
        # 无标题旧调用兼容：不拼空标题、正文照常
        self.assertNotIn(
            "AlphaGuide", element_index_text(element)
        )
        # 版本升 v3：worker 据后缀对存量全元素重向量化
        self.assertEqual(INDEX_TEXT_VERSION, "v3")
        # BM25 标题词元加权：标题词总词频为 3 份，
        # 正文词只出现 1 份量级（分词口径内比较）
        tokens = bm25_index_tokens(element, "AlphaGuide")
        self.assertEqual(tokens.count("alphaguide"), 3)
        # 无标题时不补词元，与索引文本分词一致
        self.assertEqual(
            bm25_index_tokens(element),
            bm25_index_tokens(element, ""),
        )

    def test_literal_match_scores_quota_prefilter_rerank(self):
        """实体字面命中参与配额前排序、预过滤放行、精排加成。

        问题点名型号时，含型号原文的片段融合名次靠后也
        应先过单文档配额进精排；向量双低不被预过滤挡；
        精排弱分加字面加成补一档，沾边片段加满仍有限。
        系列段部分命中半分，无实体问题全零不改原口径。
        """
        question = "FX3G-14M 的宽度是多少？"
        # 字面分：完整型号 1.0、只含系列段 0.5、无关 0.0
        probe = [
            {"elementId": "full", "title": "手册.pdf",
             "text": "FX3G-14M 宽度 90"},
            {"elementId": "series", "title": "FX3G系列手册.pdf",
             "text": "宽度见规格表"},
            {"elementId": "none", "title": "其他资料.pdf",
             "text": "报销流程说明"},
        ]
        scores = literal_match_scores(question, probe)
        self.assertEqual(scores["full"], 1.0)
        # 系列段标题命中按位置与稀有度折算（0.35 层级
        # 乘稀有度系数）加主题词宽度正文覆盖补分，合计
        # 约 0.60，仍明显低于正文完整型号确证。稀有度
        # 按保留分隔边界的实体出现计数：完整型号资料
        # 同样计入出现资料数，旧口径标题后缀与型号压
        # 紧粘连漏计、稀有度被高估
        self.assertAlmostEqual(scores["series"], 0.60, places=2)
        self.assertEqual(scores["none"], 0.0)
        # 纯虚词问题无字面信号全零，不冒充语义相关性；
        # 中文主题问题靠专名/主题词元命中（测评修复口
        # 径：旧实现不抽中文词、人名主题问题恒零分误拒）
        self.assertTrue(all(
            value == 0.0
            for value in literal_match_scores(
                "这是什么？", probe
            ).values()
        ))
        self.assertGreater(
            literal_match_scores("报销流程是什么？", probe)["none"],
            0.5,
        )
        # 配额前排序：20 条模板资料融合分更高排在前，
        # 目标型号行在末尾；字面排序后目标行居首，
        # 配额截 8 条时目标行保留、模板资料补其余
        candidates = (
            [{"documentId": "doc-a", "elementId": f"a{i}",
              "title": "模板制度.pdf", "text": "通用条款",
              "score": 0.03 - i * 0.0001}
             for i in range(20)]
            + [{"documentId": "doc-b", "elementId": "target",
                "title": "硬件手册.pdf",
                "text": "FX3G-14M 宽度 90", "score": 0.001}]
        )
        ranked = sort_candidates_for_quota(candidates, question)
        self.assertEqual(ranked[0]["elementId"], "target")
        self.assertEqual(ranked[0]["literalScore"], 1.0)
        kept = apply_document_quota(ranked, 8, 8)
        self.assertIn(
            "target", [item["elementId"] for item in kept]
        )
        # 预过滤放行：向量/BM25 双低但实体字面命中保留
        # 送精排，无命中同分候选仍被滤掉
        low = [
            {"elementId": "hit", "vectorScore": 0.10,
             "bm25Norm": 0.0, "text": "FX3G-14M 宽度 90"},
            {"elementId": "miss", "vectorScore": 0.10,
             "bm25Norm": 0.0, "text": "通用条款说明"},
        ]
        kept_ids = [
            item["elementId"]
            for item in prefilter_candidates(low, 0.45, question)
        ]
        self.assertEqual(kept_ids, ["hit"])
        # 精排加成：型号行弱分 0.20 加满 0.15 补到 0.35
        # 反超沾边片段 0.28；原分留 rerankScore，总分封顶
        bonused = apply_literal_rerank_bonus(
            [
                {"elementId": "hit", "score": 0.20,
                 "text": "FX3G-14M 宽度 90"},
                {"elementId": "miss", "score": 0.28,
                 "text": "通用条款说明"},
                {"elementId": "cap", "score": 0.95,
                 "text": "FX3G-14M 规格"},
            ],
            question,
        )
        self.assertEqual(bonused[0]["elementId"], "cap")
        self.assertEqual(bonused[0]["score"], 1.0)
        hit = next(
            item for item in bonused
            if item["elementId"] == "hit"
        )
        self.assertAlmostEqual(hit["score"], 0.35)
        self.assertAlmostEqual(hit["rerankScore"], 0.20)
        self.assertLess(
            [item["elementId"] for item in bonused].index("hit"),
            [item["elementId"] for item in bonused].index("miss"),
        )

    def test_literal_chinese_name_not_cross_person(self):
        """中文人名专名参与字面命中，串人片段明显低分。

        测评 hr 类失败：实体抽取只认字母数字型号，人名
        问题字面分为零，人名行被预过滤挡/精排弱分误拒，
        同名尾字他人片段串答。修复后人名 n 元组加候选集
        IDF 计分：本人片段满分、只沾尾字与岗位词的他人
        片段低分；预过滤放行本人行，精排加成拉开差距。
        人名只出现在测试夹具，代码不硬编码任何人名。
        """
        question = "王小明的岗位是什么？"
        # 候选：本人、尾字相同他人、无关他人、别家资料
        candidates = [
            {"elementId": "right", "documentId": "hr",
             "title": "人事档案.md",
             "text": "王小明 岗位：工程师 入职日期 2020年",
             "vectorScore": 0.10, "bm25Norm": 0.0, "score": 0.18},
            {"elementId": "wrong1", "documentId": "hr",
             "title": "人事档案.md",
             "text": "李小明 岗位：产品经理 入职日期 2021年",
             "vectorScore": 0.10, "bm25Norm": 0.0, "score": 0.18},
            {"elementId": "wrong2", "documentId": "hr",
             "title": "人事档案.md",
             "text": "张伟 岗位：设计师 入职日期 2019年",
             "vectorScore": 0.10, "bm25Norm": 0.0, "score": 0.18},
            {"elementId": "other", "documentId": "fin",
             "title": "财务办法.md", "text": "报销流程与审批权限",
             "vectorScore": 0.10, "bm25Norm": 0.0, "score": 0.18},
        ]
        scores = literal_match_scores(question, candidates)
        # 本人片段专名加岗位全覆盖满分，他人只沾尾字与
        # 岗位词明显低分，无关资料零分
        self.assertEqual(scores["right"], 1.0)
        self.assertLess(scores["wrong1"], 0.45)
        self.assertLess(scores["wrong2"], scores["wrong1"])
        self.assertEqual(scores["other"], 0.0)
        # 预过滤：向量双低也放行本人行送精排
        kept_ids = [
            item["elementId"]
            for item in prefilter_candidates(
                candidates, 0.45, question
            )
        ]
        self.assertIn("right", kept_ids)
        self.assertNotIn("other", kept_ids)
        # 精排加成：同弱分下本人行加满反超他人行，
        # 0.18 加 0.15 补到 0.33 过使用阈值量级
        bonused = apply_literal_rerank_bonus(candidates, question)
        self.assertEqual(bonused[0]["elementId"], "right")
        self.assertAlmostEqual(bonused[0]["score"], 0.33)
        wrong = next(
            item for item in bonused
            if item["elementId"] == "wrong1"
        )
        self.assertLess(wrong["score"], bonused[0]["score"] - 0.05)

    def test_literal_template_title_numeric_not_cross_doc(self):
        """模板同构资料靠标题主题与数值区间区分不串档。

        测评 fin/admin 类失败：金额区间审批串到行政模板
        文档、电子印章八步串到财务八步，正文结构与数值
        相同、标题主题词权重不足。修复后标题重叠双重加
        权、模板共有数值与套话经 IDF 降权，目标资料字
        面分明显高于同构模板资料，配额排序目标居首。
        主题词只出现在测试夹具，代码不硬编码主题词表。
        """
        # 金额区间：两份资料正文同构同区间，主题词与
        # 标题区分财务/行政
        fin_candidates = [
            {"elementId": "admin", "documentId": "admin",
             "title": "行政部_办公用品管理办法.md",
             "text": "采购金额 5000元至10000元 由部门经理审批",
             "score": 0.03},
            {"elementId": "fin", "documentId": "fin",
             "title": "财务部_费用报销管理办法.md",
             "text": "报销金额 5000元至10000元 由部门经理审批",
             "score": 0.001},
            {"elementId": "hr", "documentId": "hr",
             "title": "人事部_考勤管理办法.md",
             "text": "请假 3天以内由部门经理审批",
             "score": 0.02},
        ]
        fin_question = "报销金额5000元到10000元由谁审批？"
        fin_scores = literal_match_scores(
            fin_question, fin_candidates
        )
        self.assertGreater(fin_scores["fin"], 0.65)
        self.assertLess(
            fin_scores["admin"], fin_scores["fin"] - 0.3
        )
        # 配额前排序：融合名次靠后的目标资料凭字面分
        # 档优先居首，不被同构模板挤出候选池
        ranked = sort_candidates_for_quota(
            fin_candidates, fin_question
        )
        self.assertEqual(ranked[0]["elementId"], "fin")
        # 电子印章八步：三份资料正文同为申请八步，
        # 标题主题词区分目标资料
        seal_candidates = [
            {"elementId": "fin8", "documentId": "fin",
             "title": "财务部_费用报销管理办法.md",
             "text": "申请共八步：第一步提交申请，第二步部门审核"},
            {"elementId": "seal", "documentId": "admin",
             "title": "行政部_电子印章管理办法.md",
             "text": "申请共八步：第一步提交申请，第二步部门审核"},
            {"elementId": "hr8", "documentId": "hr",
             "title": "人事部_入职管理办法.md",
             "text": "办理共八步：第一步提交材料，第二步部门审核"},
        ]
        seal_scores = literal_match_scores(
            "电子印章申请需要哪八步？", seal_candidates
        )
        self.assertGreater(seal_scores["seal"], 0.45)
        self.assertLess(
            seal_scores["fin8"], seal_scores["seal"] - 0.3
        )
        self.assertLess(seal_scores["hr8"], seal_scores["fin8"])

    def test_literal_numeric_equivalence_and_threshold(self):
        """数值等价写法命中，套话小额字面分不放行预过滤。

        测评 fin05 类失败：发票 30 天问题误拒，数值与
        时限字面信号未参与加成。修复后阿拉伯/中文数字
        与单位等价归一（30天=三十日、0.5万元=5000元），
        主题词加数值确证高分；只沾通用词的片段字面分
        低于预过滤门槛，向量双低时不凭套话放行。
        """
        # 发票时限：问题阿拉伯数字、证据中文数字
        inv_candidates = [
            {"elementId": "inv", "documentId": "fin",
             "title": "财务部_发票管理办法.md",
             "text": "发票开具后三十日内提交报销",
             "vectorScore": 0.10, "bm25Norm": 0.0},
            {"elementId": "inv15", "documentId": "fin2",
             "title": "财务部_差旅管理办法.md",
             "text": "差旅结束后十五日内提交报销",
             "vectorScore": 0.10, "bm25Norm": 0.0},
        ]
        inv_question = "发票开具后30天内要做什么？"
        inv_scores = literal_match_scores(
            inv_question, inv_candidates
        )
        self.assertGreater(inv_scores["inv"], 0.55)
        self.assertEqual(inv_scores["inv15"], 0.0)
        kept_ids = [
            item["elementId"]
            for item in prefilter_candidates(
                inv_candidates, 0.45, inv_question
            )
        ]
        self.assertEqual(kept_ids, ["inv"])
        # 金额等价：问题万元写法、证据元写法同分命中
        amount_candidates = [
            {"elementId": "fin", "documentId": "fin",
             "title": "财务部_费用报销管理办法.md",
             "text": "报销金额 5000元至10000元 由部门经理审批"},
            {"elementId": "admin", "documentId": "admin",
             "title": "行政部_办公用品管理办法.md",
             "text": "采购金额 5000元至10000元 由部门经理审批"},
        ]
        wan_scores = literal_match_scores(
            "报销金额0.5万元到1万元由谁审批？", amount_candidates
        )
        yuan_scores = literal_match_scores(
            "报销金额5000元到10000元由谁审批？", amount_candidates
        )
        self.assertAlmostEqual(
            wan_scores["fin"], yuan_scores["fin"]
        )
        # 套话沾边：长问题只沾一个通用词的片段字面分
        # 低于预过滤门槛，向量双低不放行送精排
        weak = [
            {"elementId": "weak", "documentId": "other",
             "title": "通用制度.md", "text": "本流程适用于全体员工",
             "vectorScore": 0.10, "bm25Norm": 0.0},
            {"elementId": "right", "documentId": "fin",
             "title": "财务部_发票管理办法.md",
             "text": "发票开具后三十日内提交报销",
             "vectorScore": 0.10, "bm25Norm": 0.0},
        ]
        kept_ids = [
            item["elementId"]
            for item in prefilter_candidates(
                weak, 0.45, inv_question
            )
        ]
        self.assertEqual(kept_ids, ["right"])

    def test_literal_quota_bucket_keeps_fusion_order(self):
        """字面微差同档不打乱融合序，档差才优先。

        中文词元加入后字面分普遍非零，标题多沾一个词
        的微小字面差不应压过向量/BM25 融合序；每 0.05
        分档，档内按融合分排序。
        """
        question = "王小明的岗位和入职日期是什么？"
        candidates = [
            {"elementId": "a", "documentId": "d1",
             "title": "人事档案.md",
             "text": "王小明 岗位 工程师 入职日期 2020年",
             "score": 0.03},
            {"elementId": "b", "documentId": "d2",
             "title": "岗位档案.md",
             "text": "王小明 岗位 工程师 入职日期 2020年",
             "score": 0.001},
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        # b 字面分略高（标题沾岗位）但与 a 同档，
        # 融合序靠前的 a 仍居首
        self.assertGreater(
            ranked[1]["literalScore"], ranked[0]["literalScore"]
        )
        self.assertEqual(
            [item["elementId"] for item in ranked], ["a", "b"]
        )

    def test_rerank_window_numeric_and_name_keywords(self):
        """精排窗口摘录认数值与专名词元，深处行不被截掉。

        长表/长文档深处数值行与人名行靠字面词元窗口
        定位送精排，防只取前段精排判不相关误拒。
        """
        # 深处金额区间行：窗口摘录须包含数值行
        long_text = (
            "甲" * 3000
            + "报销金额 5000元至10000元 由经理审批"
            + "乙" * 3000
        )
        excerpt = rerank_document_text(
            long_text,
            query="报销金额5000元到10000元由谁审批？",
            title="财务部_费用报销管理办法.md",
        )
        self.assertIn("5000", excerpt)
        self.assertLessEqual(len(excerpt), 1200)
        # 深处人名行：窗口摘录须包含人名行
        long_hr = "甲" * 3000 + "王小明 岗位：工程师" + "乙" * 3000
        excerpt = rerank_document_text(
            long_hr, query="王小明的岗位是什么？",
            title="人事档案.md",
        )
        self.assertIn("王小明", excerpt)

    def test_title_anchor_name_fields_not_cross_person(self):
        """人名标题锚定：多字段弱片段聚合、他人强片段排除。

        测评 hr 类失败：问题问某人岗位/年限/学历专业，
        字段标签在所有同构档案中都有，逐片段字面分被
        问题措辞稀释到预过滤门槛以下，本人资料未召回
        或他人字段串答。修复后姓名在本人资料标题中确
        证锚定：本人字段行字面保底、他人降权，证据门
        槛只用锚定资料并聚合多字段弱片段。姓名只出现
        在测试夹具，代码不硬编码任何人名。
        """
        question = "甲小明的岗位是什么，工作年限和学历专业分别是什么？"
        # 候选：本人与他人同构字段片段各三条
        candidates = []
        for doc, name, job in (
            ("doc-a", "甲小明", "工程师"),
            ("doc-b", "乙小红", "设计师"),
        ):
            title = f"{name}档案-{job}.docx"
            for index, text in enumerate((
                f"求职岗位：{job}", "工作年限：4年",
                "学历：本科 专业：计算机",
            )):
                candidates.append({
                    "elementId": f"{doc}-{index}",
                    "documentId": doc, "title": title,
                    "content": text, "text": title + "\n" + text,
                    "vectorScore": 0.10, "bm25Norm": 0.0,
                    # 本人精排弱分、他人模板片段精排强分，
                    # 模拟小模型分不清同构档案的串人场景
                    "score": 0.18 if doc == "doc-a" else 0.60,
                })
        scores = literal_match_scores(question, candidates)
        # 本人字段行锚定保底过预过滤门槛，他人同字段
        # 行降权后明显更低
        self.assertGreater(scores["doc-a-0"], 0.55)
        self.assertLess(scores["doc-b-0"], scores["doc-a-0"] - 0.3)
        kept_ids = [
            item["elementId"]
            for item in prefilter_candidates(
                candidates, 0.45, question
            )
        ]
        self.assertIn("doc-a-0", kept_ids)
        # 证据门槛：锚定资料弱分聚合为强证据且只用本
        # 人资料三字段，他人强分片段不进上下文串答
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 8,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(
            {hit["documentId"] for hit in hits}, {"doc-a"}
        )
        self.assertEqual(len(hits), 3)
        # 查询聚焦路与 BM25 标题 n 元组：专名整段可召回
        self.assertTrue(any(
            "甲小明" in item for item in query_variants(question)
        ))
        self.assertIn("甲小明", bm25_query_tokens(question))

    def test_series_entity_rarity_spec_terms_distinguish(self):
        """系列名多手册共有时靠规格主题词区分目标片段。

        测评 tech 类失败：系列名出现在多份手册标题中，
        旧口径强实体对所有片段都满分，通用运算片段与
        规格数值行同档、目标行被挤出。修复后实体分按
        稀有度与命中位置折算，规格主题词完整覆盖的数
        值行明显高于只沾通用词的片段并居配额排序首位。
        型号只出现在测试夹具，代码不硬编码型号。
        """
        question = "AB1系列的运算处理速度是多少？应用指令有多少种？"
        candidates = [
            {"elementId": "generic", "documentId": "prog",
             "title": "AB1系列编程手册.pdf",
             "content": "1个运算周期", "score": 0.03},
            {"elementId": "spec", "documentId": "hw",
             "title": "AB1系列用户手册硬件篇.pdf",
             "content": "运算处理速度 0.065μs 应用指令 219种",
             "score": 0.001},
            {"elementId": "other", "documentId": "hw2",
             "title": "AB2-AB1系列硬件手册.pdf",
             "content": "请向销售商店询问", "score": 0.02},
        ]
        scores = literal_match_scores(question, candidates)
        self.assertGreater(scores["spec"], scores["generic"] + 0.25)
        ranked = sort_candidates_for_quota(candidates, question)
        self.assertEqual(ranked[0]["elementId"], "spec")

    def test_omitted_model_variants_anchor_evidence(self):
        """省略型号展开与系列锚定限定证据资料。

        测评 tech 类失败：并列型号只写全第一个、后续
        省略写法被当容量数值，规格行只命中一个型号；
        同系列别家手册的宽度重量行串答。修复后省略型
        号按同前缀展开为强实体，完整覆盖三型号的规格
        行满分，证据门槛限定在系列锚定资料内。
        """
        question = "AB3-14M、40M、60M的宽度和重量分别是多少？"
        candidates = [
            {"elementId": "spec", "documentId": "ab3",
             "title": "AB3系列硬件手册.pdf",
             "content": (
                 "AB3-14M 宽度90mm 重量0.35kg AB3-40M 宽度130mm "
                 "重量0.50kg AB3-60M 宽度175mm 重量0.85kg"
             ), "score": 0.20},
            {"elementId": "wrong", "documentId": "ab4",
             "title": "AB4系列硬件手册.pdf",
             "content": "AB4-16M 宽度90mm 重量0.40kg",
             "score": 0.60},
            {"elementId": "noise", "documentId": "misc",
             "title": "通用说明.pdf",
             "content": "宽度与重量见包装", "score": 0.55},
        ]
        scores = literal_match_scores(question, candidates)
        self.assertGreater(scores["spec"], 0.85)
        self.assertLess(scores["wrong"], scores["spec"] - 0.3)
        # 系列锚定：锚定资料弱分可用，别家强分不串答
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 8,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(
            [hit["elementId"] for hit in hits], ["spec"]
        )

    def test_topic_title_anchor_not_cross_doc(self):
        """主题词标题锚定：同构制度资料不串文档。

        测评 fin 类失败：问题主题词只在目标资料标题中
        确证，正文通用审批片段却来自别家资料。修复后
        目标资料字面保底、别家降权，证据只用锚定资料。
        主题词只出现在测试夹具，代码不硬编码主题。
        """
        question = "对公转账支付前要复核什么，审批通过后多久支付？"
        candidates = [
            {"elementId": "target", "documentId": "pay",
             "title": "财务部_对公转账审核流程.md",
             "content": "支付前复核收款人信息，审批通过后支付",
             "score": 0.18},
            {"elementId": "seal", "documentId": "seal",
             "title": "财务部_银行印鉴分管办法.md",
             "content": "付款申请审批通过后支付",
             "score": 0.60},
            {"elementId": "arch", "documentId": "arch",
             "title": "财务部_档案移交流程.md",
             "content": "单据审核后反馈", "score": 0.55},
        ]
        scores = literal_match_scores(question, candidates)
        self.assertGreater(scores["target"], 0.55)
        self.assertLess(scores["seal"], scores["target"] - 0.3)
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 8,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(
            [hit["elementId"] for hit in hits], ["target"]
        )

    def test_title_anchor_yields_to_numeric_clause(self):
        """标题锚定让位：锚定资料只有样板段时用数值条款。

        测评 fin02：问题主题词在住宿标准资料标题中确
        证、证据被限定在该资料，但其片段只有术语与职
        责样板段、无数值标准，数值条款在别家资料管理
        标准中。修复后锚定资料无答案承载段、别家强证
        据有问题词与数值同句条款时不限定锚定资料，数
        值条款片段居命中首位。主题词只在测试夹具。
        """
        # 数值型问题：问各档标准与上浮比例
        question = (
            "差旅住宿标准一线、二线和其他地区分别是多少，"
            "总监及以上如何上浮？"
        )
        candidates = [
            {"elementId": "duty", "documentId": "admin",
             "title": "行政部_住宿标准与协议酒店名录管理.md",
             "content": (
                 "第五条 岗位与职责分工：行政经理负责"
                 "服务标准制定与供应商考核。"
             ), "score": 0.80},
            {"elementId": "term", "documentId": "admin",
             "title": "行政部_住宿标准与协议酒店名录管理.md",
             "content": (
                 "第四条 术语 差旅住宿标准与协议酒店名录"
                 "管理：指按本制度规定的标准开展管理活动。"
             ), "score": 0.70},
            {"elementId": "clause", "documentId": "fin",
             "title": "财务部_差旅补助报销处理规定.md",
             "content": (
                 "第六条 管理标准：差旅住宿：一线城市不"
                 "超过400元/晚，二线不超过300元/晚，其他"
                 "地区不超过250元/晚，总监及以上上浮50%。"
             ), "score": 0.60},
            {"elementId": "noise", "documentId": "misc",
             "title": "行政部_会议室管理办法.md",
             "content": "会议室预订提前一天申请。",
             "score": 0.50},
        ]
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 8,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        # 数值条款进命中且居首，不被标题样板段限定排除
        self.assertEqual(hits[0]["elementId"], "clause")
        # 配额前排序：承载段优先于无数值样板段
        ranked = sort_candidates_for_quota(
            [dict(item, score=0.01) for item in candidates],
            question,
        )
        self.assertLess(
            [item["elementId"] for item in ranked].index(
                "clause"
            ),
            [item["elementId"] for item in ranked].index(
                "term"
            ),
        )

    def test_rerank_window_density_prefers_spec_row(self):
        """精排窗口按密度选：深处数值规格行不被通用词挤掉。

        长表前部多个通用词窗口、深处一行专名加指标加
        多个数值，旧口径按关键词顺序取前四窗口截掉规
        格行；修复后窗口分计不同关键词与数值密度，深
        处规格行必进精排摘录。
        """
        long_text = (
            "宽度说明与重量说明。" * 200
            + "AB3-14M 宽度90mm 重量0.35kg "
              "AB3-40M 宽度130mm 重量0.50kg"
            + "尾注说明。" * 200
        )
        excerpt = rerank_document_text(
            long_text,
            query="AB3-14M、40M的宽度和重量分别是多少？",
            title="AB3系列硬件手册.pdf",
        )
        self.assertIn("130mm", excerpt)
        self.assertLessEqual(len(excerpt), 1200)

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


class TechEvalRegressionTest(unittest.TestCase):
    """技术题测评回归：串档、碎片占位、深行截断。

    假数据用通用系列码形态，逻辑只认标识符与表格
    形态，换资料领域同法适用。
    """

    def test_query_variants_per_entity_and_numeric(self):
        """并列实体逐个聚焦、省略型号展开、数值限定保留。"""
        # 对比提问：每个系列单独一路，防第二系列被稀释
        variants = query_variants(
            "AB1X与AB1Y的程序容量初始值分别是多少步？"
        )
        self.assertTrue(any(
            variant.startswith("AB1X ") for variant in variants
        ))
        self.assertTrue(any(
            variant.startswith("AB1Y ") for variant in variants
        ))
        # 省略型号展开为完整压紧串进聚焦路
        variants = query_variants("AB1X-14M、40M的宽度分别是多少？")
        self.assertTrue(any("ab1x40m" in v for v in variants))
        # 数值限定进聚焦路，不被中文片段挤掉
        variants = query_variants(
            "AB1X的100ms定时器编号范围是什么？"
        )
        self.assertTrue(any(
            "100ms" in variant and "定时器" in variant
            for variant in variants[1:]
        ))

    def test_sibling_series_and_title_junk_demoted(self):
        """别家系列同构表与标题碎片不与本家规格表同档。"""
        question = "AB1X基本单元的输入阻抗是多少？"
        candidates = [
            {"elementId": "wrong", "documentId": "dy",
             "title": "AB1Y系列手册.pdf",
             "content": "输入阻抗 基本单元 3.3kΩ",
             "text": "输入阻抗 基本单元 3.3kΩ"},
            {"elementId": "right", "documentId": "dx",
             "title": "AB1X系列手册.pdf",
             "content": "输入阻抗 基本单元 3.9kΩ",
             "text": "输入阻抗 基本单元 3.9kΩ"},
            {"elementId": "junk", "documentId": "dw",
             "title": "AB1X系列输入接线注意事项.pdf",
             "content": "Source input wiring",
             "text": "Source input wiring"},
        ]
        scores = literal_match_scores(question, candidates)
        # 本家规格行最高，别家降权、标题碎片封顶
        self.assertGreater(scores["right"], scores["wrong"])
        self.assertLessEqual(scores["junk"], 0.45)
        # 对比提问同时点名两系列，别家不降权串档判定
        compare_scores = literal_match_scores(
            "AB1X与AB1Y的输入阻抗分别是多少？", candidates
        )
        self.assertGreater(compare_scores["wrong"], scores["wrong"])

    def test_anchored_literal_admission(self):
        """锚定资料精排弱分但字面确证时不回落别家强片段。"""
        question = "AB1X-14M的宽度和重量分别是多少？"
        candidates = [
            {"elementId": "a", "documentId": "dx",
             "title": "AB1X系列手册.pdf",
             "content": "AB1X-14M 宽度 90mm 重量 0.50kg",
             "score": 0.05, "literalScore": 0.8,
             "vectorScore": 0.4},
            {"elementId": "b", "documentId": "do",
             "title": "其他手册.pdf", "content": "宽度 重量",
             "score": 0.9, "literalScore": 0.2,
             "vectorScore": 0.8},
        ] + [
            {"elementId": f"o{i}", "documentId": f"do{i}",
             "title": f"资料{i}.pdf", "content": "无关",
             "score": 0.01, "literalScore": 0.0,
             "vectorScore": 0.1}
            for i in range(10)
        ]
        status, hits, level, _top = evidence_gate(
            candidates, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(
            [hit["documentId"] for hit in hits], ["dx"]
        )

    def test_evidence_excerpt_keeps_deep_table_row(self):
        """超长整表进上下文摘录保留深处所问行与表头。"""
        rows = [
            "<table><tr><td>合计</td><td>型号</td>"
            "<td>输出形式</td></tr>"
        ]
        for index in range(80):
            rows.append(
                f"<tr><td>{index}</td><td>AB1X-{index}M</td>"
                "<td>继电器</td></tr>"
            )
        rows.append(
            "<tr><td>128</td><td>AB1X-128MT/ESS</td>"
            "<td>晶体管(源型)</td></tr></table>"
        )
        excerpt = evidence_excerpt_text(
            "".join(rows),
            "AB1X-128MT/ESS的输出形式是什么？", 4000,
        )
        self.assertLessEqual(len(excerpt), 4000)
        self.assertIn("AB1X-128MT/ESS", excerpt)
        self.assertIn("输出形式", excerpt)

    def test_omitted_model_with_suffix_segment_expanded(self):
        """省略型号带后缀段展开，规格表不误拒。

        测评 tech-10：并列型号只写全第一个、后续省略
        系列前缀保留后缀段（40M-CM 形态），旧口径残缺
        实体嵌在完整型号串中部永不命中、字面分被稀释。
        修复后借完整型号前缀展开，聚焦路含展开串，锚定
        资料弱精排分凭字面确证准入。型号只在夹具中。
        """
        question = "AB9X-24M-CM、40M-CM、60M-CM的电量消耗分别是多少？"
        # 聚焦路含展开完整型号串，逐实体召回不稀释
        variants = query_variants(question)
        self.assertTrue(any("ab9x40mcm" in v for v in variants))
        self.assertTrue(any("ab9x60mcm" in v for v in variants))
        candidates = [
            {"elementId": "spec", "documentId": "dx",
             "title": "AB9X系列硬件手册.pdf",
             "content": (
                 "| 项目 | AB9X-24M□-CM | AB9X-40M□-CM |"
                 " AB9X-60M□-CM |\n| 消耗功率 | 32W | 37W | 40W |"
             ), "score": 0.08},
            {"elementId": "wrong", "documentId": "dy",
             "title": "AB9Y系列硬件手册.pdf",
             "content": "AB9Y-16M 消耗功率 30W", "score": 0.22},
        ] + [
            {"elementId": f"n{i}", "documentId": f"dn{i}",
             "title": f"资料{i}.pdf", "content": "无关说明",
             "score": 0.05}
            for i in range(8)
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "spec")

    def test_series_in_two_titles_still_anchors(self):
        """系列名在两份标题中仍锚定，弱分规格行不误拒。

        测评 tech-07/13：同一系列硬件册与编程册标题
        同含系列名，候选资料少时锚定上限算出一份、整
        组不锚定，字面确证规格行只剩精排弱分判弱证据。
        修复后上限下限两份，证据限定在锚定资料内。
        """
        question = "AB3-14M、40M、60M的宽度和重量分别是多少？"
        candidates = [
            {"elementId": "spec", "documentId": "hw",
             "title": "AB3系列硬件手册.pdf",
             "content": (
                 "| 项目 | AB3-14M□ | 40M□ | 60M□ |\n"
                 "| 宽度 | 90mm | 130mm | 175mm |\n"
                 "| 重量 | 0.35kg | 0.50kg | 0.85kg |"
             ), "score": 0.18},
            {"elementId": "prog", "documentId": "pg",
             "title": "AB2:AB3:AB4系列编程手册.pdf",
             "content": "AB3 指令说明", "score": 0.25},
            {"elementId": "wrong", "documentId": "dy",
             "title": "AB9系列硬件手册.pdf",
             "content": "AB9-16M 宽度 90mm 重量 0.40kg",
             "score": 0.22},
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "spec")
        # 证据只取锚定资料，别家强分片段不串答
        self.assertNotIn(
            "wrong", [hit["elementId"] for hit in hits]
        )

    def test_literal_confirmed_weak_rerank_admitted(self):
        """无锚定时字面确证加弱精排准入，近零分仍拒。

        测评 tech-13：系列名出现在三份以上标题中锚定
        失效，规格行字面确证但精排弱分旧口径整答误拒。
        修复后字面分达确证线且精排不低于弱阈值按强证
        据用；精排近零分仍判无足够依据，不架空精排。
        """
        question = "AB5高速计数器单相和双相响应频率规格是什么？"
        candidates = [
            {"elementId": "spec", "documentId": "pg",
             "title": "AB5:AB6:AB7系列编程手册.pdf",
             "content": "高速计数器 C235 单相 60kHz 双相 30kHz 响应频率",
             "score": 0.18},
            {"elementId": "hw", "documentId": "hw",
             "title": "AB5系列硬件手册.pdf",
             "content": "AB5 外形尺寸 安装", "score": 0.12},
            {"elementId": "cm", "documentId": "cm",
             "title": "AB5系列通信手册.pdf",
             "content": "AB5 通信设定", "score": 0.15},
            {"elementId": "wrong", "documentId": "dy",
             "title": "AB9系列硬件手册.pdf",
             "content": "高速计数器 单相 100kHz", "score": 0.22},
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "spec")
        # 精排近零分：字面确证也不放行，仍判弱证据
        near_zero = [
            dict(item, score=0.03)
            if item["elementId"] == "spec" else dict(item)
            for item in ranked
        ]
        status, hits, level, _top = evidence_gate(
            near_zero, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual(
            (status, level), ("no_evidence", "weak")
        )
        self.assertEqual(hits, [])


class SpecBearingRegressionTest(unittest.TestCase):
    """规格承载确证回归：测评 52/60 剩余整题拒答。

    假数据用通用系列码与专名形态，逻辑只认问法、共
    现与标识符形态，换资料领域同法适用，不硬编码型
    号/人名/数值/主题。
    """

    def test_spec_bearing_confirmed_forms(self):
        """数值/编号端点/英文清单承载确证，别家不确证。"""
        from app.modules.knowledge.retrieval import (
            _candidate_spec_confirmed,
            _spec_bearing_details,
        )

        # 无多少问法、实体只在标题、指标数值同行确证
        question = "AB1X继电器输出的最大负载和响应时间规格是什么？"
        item = {
            "elementId": "a", "documentId": "dx",
            "title": "AB1X系列手册.pdf",
            "content": "继电器输出 最大负载 每点2A "
                       "感应负载80VA 响应时间10ms",
        }
        self.assertTrue(
            _spec_bearing_details(question, item)["confirmed"]
        )
        # 编号端点分列两格、无区间分隔符同样确证
        range_item = {
            "elementId": "b", "documentId": "dx",
            "title": "AB1X系列编程手册.pdf",
            "content": "| 定时器 | 编号 |\n"
                       "| 100ms | T0 | T191 |\n"
                       "| 10ms | T200 | T245 |",
        }
        self.assertTrue(_spec_bearing_details(
            "AB1X的100ms和10ms定时器编号范围是什么？",
            range_item,
        )["confirmed"])
        # 英文专名清单段锚定标题专名确证
        enum_item = {
            "elementId": "c", "documentId": "dp",
            "title": "张三简历.pdf",
            "content": "技能：熟悉 Milvus 向量检索、FastAPI "
                       "服务、Docker 部署与 LangChain 应用",
        }
        self.assertTrue(_spec_bearing_details(
            "张三有哪些向量检索相关技能？", enum_item,
        )["confirmed"])
        # 兄弟系列同构规格行不借承载通道确证串答
        wrong = {
            "elementId": "w", "documentId": "dy",
            "title": "AB1Y系列手册.pdf",
            "content": "继电器输出 最大负载 每点3A 响应时间20ms",
        }
        self.assertFalse(
            _candidate_spec_confirmed(question, wrong)
        )

    def test_bearing_floor_prefilter_and_gate(self):
        """承载确证字面保底、预过滤放行、弱精排准入。"""
        question = "AB1X继电器输出的最大负载和响应时间规格是什么？"
        candidates = [
            {"elementId": "a", "documentId": "dx",
             "title": "AB1X系列手册.pdf",
             "content": "继电器输出 最大负载 每点2A "
                        "感应负载80VA 响应时间10ms",
             "score": 0.07, "vectorScore": 0.2,
             "bm25Norm": 0.1},
            {"elementId": "o", "documentId": "do",
             "title": "其他.pdf", "content": "无关说明",
             "score": 0.08, "vectorScore": 0.2},
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        # 承载段排前、字面分保底过确证线、标记下传
        self.assertEqual(ranked[0]["elementId"], "a")
        self.assertGreaterEqual(ranked[0]["literalScore"], 0.55)
        self.assertTrue(ranked[0]["specConfirmed"])
        # 向量与 BM25 双低仍凭承载确证送精排
        kept = prefilter_candidates(ranked, 0.45, question)
        self.assertIn("a", [item["elementId"] for item in kept])
        # 精排弱分（弱阈值以下）承载确证准入强证据
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "a")
        # 无锚定承载确证精排近零分仍拒，不架空精排
        many = [dict(ranked[0], score=0.03)] + [
            {"elementId": f"m{i}", "documentId": f"dm{i}",
             "title": f"AB1X系列资料{i}.pdf",
             "content": "无关说明", "score": 0.03,
             "literalScore": 0.0}
            for i in range(6)
        ]
        status, hits, level, _top = evidence_gate(
            many, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual(status, "no_evidence")
        self.assertEqual(hits, [])
        # 同构造精排弱分一半以上承载准入
        many[0] = dict(many[0], score=0.07)
        status, hits, level, _top = evidence_gate(
            many, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "a")

    def test_entity_quota_keeps_two_per_entity(self):
        """多实体配额每实体保两条，数值行不被挤出。"""
        question = "AB1X与AB1Y的程序容量分别是多少步？"
        items = []
        for prefix, doc, base in (
            ("x", "dx", 8000), ("y", "dy", 16000),
        ):
            for index in range(6):
                items.append({
                    "elementId": f"{prefix}{index}",
                    "documentId": doc,
                    "title": f"AB1{prefix.upper()}手册.pdf",
                    "content": (
                        f"AB1{prefix.upper()} 程序容量 "
                        f"{base + index}步"
                        if index < 2
                        else f"AB1{prefix.upper()} 说明"
                    ),
                    "literalScore": 0.9 - index * 0.01,
                    "bearingScore": 5 if index < 2 else 0,
                    "specConfirmed": index < 2,
                })
        kept = apply_document_quota(items, 6, 4, query=question)
        kept_ids = {item["elementId"] for item in kept}
        self.assertTrue({"x0", "x1", "y0", "y1"} <= kept_ids)

    def test_neighbor_prioritize_radius_two(self):
        """邻居半径二：表格邻居补、散文邻居不放大。"""
        from app.modules.knowledge.retrieval import (
            _prioritize_neighbor_candidates,
        )

        hits = [{
            "elementId": "h", "documentId": "d", "sortOrder": 10,
            "title": "AB1X手册.pdf", "content": "程序容量",
        }]
        neighbors = [
            {"elementId": "n8", "documentId": "d", "sortOrder": 8,
             "title": "AB1X手册.pdf", "elementType": "table",
             "content": "| AB1X | 程序容量 | 8000步 |"},
            {"elementId": "n9", "documentId": "d", "sortOrder": 9,
             "title": "AB1X手册.pdf", "elementType": "text",
             "content": "说明文字"},
            {"elementId": "n12", "documentId": "d",
             "sortOrder": 12, "title": "AB1X手册.pdf",
             "elementType": "text", "content": "无关散文段落"},
            {"elementId": "n11", "documentId": "d",
             "sortOrder": 11, "title": "AB1X手册.pdf",
             "elementType": "text",
             "content": "AB1X 程序容量 8000步"},
        ]
        selected = _prioritize_neighbor_candidates(
            neighbors, hits,
            "AB1X与AB1Y的程序容量分别是多少步？", 6,
        )
        selected_ids = [item["elementId"] for item in selected]
        # 距离二表格邻居入选，距离二散文邻居不入选
        self.assertIn("n8", selected_ids)
        self.assertNotIn("n12", selected_ids)
        # 封顶条数生效，防上下文膨胀
        capped = _prioritize_neighbor_candidates(
            neighbors, hits,
            "AB1X与AB1Y的程序容量分别是多少步？", 1,
        )
        self.assertEqual(len(capped), 1)

    def test_retrieval_diagnostics_scores(self):
        """诊断含阶段计数与候选分数摘要，不含正文。"""
        diagnostics = retrieval_diagnostics(
            {"stage": "gate", "recallCount": 40,
             "quotaCount": 12, "prefilterCount": 5},
            [{
                "title": "AB1X手册.pdf", "elementId": "a",
                "score": 0.07, "rerankScore": 0.02,
                "literalScore": 0.8, "bearingScore": 8.0,
                "specConfirmed": True, "vectorScore": 0.2,
                "bm25Norm": 0.1, "graphScore": 0.0,
                "content": "正文不进诊断",
            }],
        )
        self.assertEqual(diagnostics["stage"], "gate")
        self.assertEqual(diagnostics["recallCount"], 40)
        top = diagnostics["topItems"][0]
        self.assertTrue(top["specConfirmed"])
        self.assertEqual(top["bearingScore"], 8.0)
        self.assertNotIn("content", top)

    def test_rerank_excerpt_adjacent_and_endpoint_rows(self):
        """精排摘录保留端点行与命中行相邻标签行。"""
        rows = ["| 项目 | 编号 | 说明 |"]
        for index in range(60):
            rows.append(f"| 填充{index} | X{index} | 无关说明文字填充 |")
        rows.append("| 定时器标签行 |  |  |")
        rows.append("| 100ms定时器 | T0～T191 | 设定说明 |")
        excerpt = rerank_document_text(
            "\n".join(rows), max_chars=600,
            query="AB1X的100ms定时器编号范围是什么？",
            title="AB1X编程手册.pdf",
        )
        self.assertIn("T0～T191", excerpt)

    def test_bearing_colon_title_attribution_not_sibling(self):
        """冒号并列系列标题归属确证，不误判兄弟冲突。

        测评 tech-12/13 形态：编程手册标题冒号并列多
        系列，旧口径压紧后相邻系列码粘连、本家码边界
        全毁，承载归属与标题锚定失效且反被判兄弟冲突
        关闭确证通道。修复后保留分隔边界判定，承载段
        确证且弱精排分准入，锚定样板段不排除承载段。
        系列码只出现在测试夹具，代码不硬编码型号。
        """
        from app.modules.knowledge.retrieval import (
            _candidate_spec_confirmed,
            _spec_bearing_details,
        )

        question = "AB3的100ms定时器和10ms定时器编号范围分别是什么？"
        spec = {
            "elementId": "spec", "documentId": "pg",
            "title": "AB2:AB3:AB4系列编程手册.pdf",
            "content": (
                "| 定时器 | 编号范围 |\n"
                "| 100ms定时器 | T0～T191 |\n"
                "| 10ms定时器 | T200～T245 |"
            ),
            "score": 0.07, "vectorScore": 0.2,
        }
        self.assertTrue(
            _spec_bearing_details(question, spec)["confirmed"]
        )
        self.assertTrue(_candidate_spec_confirmed(question, spec))
        # 锚定资料样板强片段在场时承载段仍合并准入
        candidates = [
            dict(spec),
            {"elementId": "sample", "documentId": "hw",
             "title": "AB3系列硬件手册.pdf",
             "content": "AB3 外形尺寸与安装说明",
             "score": 0.60, "vectorScore": 0.7},
        ] + [
            {"elementId": f"n{i}", "documentId": f"dn{i}",
             "title": f"资料{i}.pdf", "content": "无关说明",
             "score": 0.05, "vectorScore": 0.1}
            for i in range(8)
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertIn(
            "spec", [hit["elementId"] for hit in hits]
        )

    def test_bearing_table_header_deep_row_and_bare_decimal(self):
        """表头上下文深行、单指标行与裸小数承载确证。

        测评 tech-03/07 形态：型号表数据行深埋表头之
        下、指标与单位只在表头，数据行只有型号与裸数
        值；宽度/重量指标行逐行单指标、重量裸小数单
        位在行标签。旧口径相邻三行窗口指标词与数值永
        不共现、裸小数按序号丢弃，整表永不确证。修复
        后表头加逐行核对、裸小数补计、单指标表格行确
        证；HTML 表行与表头拆分的数据行同口径。
        """
        from app.modules.knowledge.retrieval import (
            _spec_bearing_details,
        )

        # 型号表深行：表头指标词加深处数据行裸数值
        rows = ["| 型号 | 输入点数 | 输出点数 | 输出形式 |"]
        rows += [
            f"| AB1X-{index}M | 8 | 8 | 继电器 |"
            for index in range(10, 60, 10)
        ]
        rows += [
            "| AB1X-128MR/ES | 64 | 64 | 继电器 |",
            "| AB1X-128MT/ESS | 64 | 64 | 晶体管 |",
        ]
        deep = {
            "elementId": "deep", "documentId": "dx",
            "title": "AB1X系列硬件手册.pdf",
            "content": "\n".join(rows),
        }
        self.assertTrue(_spec_bearing_details(
            "AB1X-128MR/ES和AB1X-128MT/ESS的输入输出"
            "点数和输出形式分别是什么？",
            deep,
        )["confirmed"])
        # 表头拆分的数据行：完整型号加裸数值同行确证
        headerless = {
            "elementId": "row", "documentId": "dx",
            "title": "AB1X系列硬件手册.pdf",
            "content": (
                "| AB1X-128MR/ES | 64 | 64 | 继电器 |\n"
                "| AB1X-128MT/ESS | 64 | 64 | 晶体管 |"
            ),
        }
        self.assertTrue(_spec_bearing_details(
            "AB1X-128MR/ES和AB1X-128MT/ESS的输入输出"
            "点数和输出形式分别是什么？",
            headerless,
        )["confirmed"])
        # 指标行：单指标加裸整数/裸小数，单位在行标签
        dims = {
            "elementId": "dims", "documentId": "dy",
            "title": "AB3系列硬件手册.pdf",
            "content": (
                "| 型号 | AB3-14M | AB3-40M | AB3-60M |\n"
                "| 宽度mm | 90 | 130 | 175 |\n"
                "| 高度mm | 90 | 90 | 90 |\n"
                "| 深度mm | 86 | 86 | 86 |\n"
                "| 重量kg | 0.50 | 0.65 | 0.85 |"
            ),
        }
        self.assertTrue(_spec_bearing_details(
            "AB3-14M、40M、60M的宽度和重量分别是多少？",
            dims,
        )["confirmed"])
        # HTML 表格行：无竖线分隔同样按表格上下文确证
        html_dims = dict(
            dims,
            elementId="html",
            content=(
                "<table><tr><td>型号</td><td>AB3-14M</td>"
                "<td>AB3-60M</td></tr>"
                "<tr><td>宽度mm</td><td>90</td><td>175</td></tr>"
                "<tr><td>重量kg</td><td>0.50</td>"
                "<td>0.85</td></tr></table>"
            ),
        )
        self.assertTrue(_spec_bearing_details(
            "AB3-14M、40M、60M的宽度和重量分别是多少？",
            html_dims,
        )["confirmed"])

    def test_bearing_merged_into_strong_and_degraded_gate(self):
        """强片段提前返回不排除承载段，降级口径同理。

        测评剩余七题形态：别家片段精排强分或锚定样板
        段在场时门槛旧口径提前返回，弱分承载段被整段
        排除、模型看不到数值整题拒答。修复后各分支合
        并承载准入表且承载段居首过配额；已判 ok 时精
        排近零分承载段同样合并，单独准入近零护栏不变。
        """
        question = "AB1X继电器输出的最大负载和响应时间规格是什么？"
        spec = {
            "elementId": "spec", "documentId": "dx",
            "title": "AB1X系列手册.pdf",
            "content": (
                "继电器输出 最大负载 每点2A "
                "感应负载80VA 响应时间10ms"
            ),
            "score": 0.07, "vectorScore": 0.50,
        }
        strong_other = {
            "elementId": "other", "documentId": "do",
            "title": "其他手册.pdf",
            "content": "继电器输出说明与接线注意事项",
            "score": 0.60, "vectorScore": 0.70,
        }
        candidates = [dict(spec), dict(strong_other)] + [
            {"elementId": f"n{i}", "documentId": f"dn{i}",
             "title": f"资料{i}.pdf", "content": "无关说明",
             "score": 0.05, "vectorScore": 0.10}
            for i in range(8)
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        # 配额排序承载确证置顶，不被锚定样板段挤出
        self.assertEqual(ranked[0]["elementId"], "spec")
        kept = apply_document_quota(ranked, 4, 4, query=question)
        self.assertIn(
            "spec", [item["elementId"] for item in kept]
        )
        # 精排强片段分支合并承载段且居命中首位
        status, hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(hits[0]["elementId"], "spec")
        # 精排降级强片段分支同样合并承载段
        status, hits, level, _top = evidence_gate(
            ranked, False, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertIn(
            "spec", [hit["elementId"] for hit in hits]
        )
        # 非锚定承载段精排近零分在已判 ok 分支仍合并：
        # 系列名出现在多份标题中锚定失效、别家强片段已
        # 把门槛判 ok 时，再按近零下限排除承载段只会丢
        # 答案（tech-01/09/12/13 stage=ok 零引用拒答）；
        # 单独准入的近零护栏不变，见
        # test_bearing_floor_prefilter_and_gate 无强片段
        # 时仍判 no_evidence
        many = [dict(ranked[0], score=0.03)] + [
            {"elementId": f"m{i}", "documentId": f"dm{i}",
             "title": f"AB1X系列资料{i}.pdf",
             "content": "无关说明", "score": 0.60,
             "literalScore": 0.0, "vectorScore": 0.7}
            for i in range(6)
        ]
        _status, hits, _level, _top = evidence_gate(
            many, True, 0.30, 0.10, 0.60, 8, query=question,
        )
        self.assertEqual(hits[0]["elementId"], "spec")

    def test_anchored_bearing_near_zero_not_buried_by_quota(self):
        """锚定承载段精排近零不被单文档配额埋没。

        测评 tech-01/09/14 形态：diagnostics stage=ok、
        hitCount 18/14/18 却零引用整题拒答。锚定资料两
        份各有八条样板段字面确证、精排弱分在前，真正写
        明数值的承载段长表摘录精排近零分排在最后；旧口
        径合并表按分数下限排除承载段、锚定强证据按精排
        序排列，单文档配额六条被样板段占满，承载段整段
        丢弃。修复后锚定承载段合并置于命中首位；非锚定
        近零护栏不变（见上一用例）。夹具只用通用系列码
        形态，逻辑不硬编码型号，领域无关。
        """
        question = "AB1X系列的运算处理速度是多少？应用指令有多少种？"

        def cand(element_id, score, content, doc, title):
            # 候选夹具：标识、精排分、正文、资料与标题
            return {
                "elementId": element_id, "documentId": doc,
                "title": title, "content": content,
                "text": title + "\n" + content,
                "score": score, "vectorScore": 0.5,
                "bm25Norm": 0.5,
            }

        candidates = [
            cand(
                f"noise{i}", 0.25 - i * 0.01,
                "AB1X系列 运算处理 应用指令 说明",
                "hw", "AB1X系列用户手册硬件篇.pdf",
            ) for i in range(8)
        ] + [cand(
            "spec", 0.01, "运算处理速度 0.065μs 应用指令 219种",
            "hw", "AB1X系列用户手册硬件篇.pdf",
        )] + [
            cand(
                f"prog{i}", 0.24 - i * 0.01,
                "AB1X系列 运算处理 应用指令 编程",
                "prog", "AB1X系列编程手册.pdf",
            ) for i in range(8)
        ] + [
            cand(
                f"other{i}", 0.20, "无关说明",
                f"d{i}", f"资料{i}.pdf",
            ) for i in range(6)
        ]
        ranked = sort_candidates_for_quota(candidates, question)
        # 精排后候选按精排分降序进门槛，承载段排在最后
        ranked_by_score = sorted(
            ranked, key=lambda item: -item["score"]
        )
        status, hits, level, _top = evidence_gate(
            ranked_by_score, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        # 承载段居命中首位，不被锚定样板段配额挤出
        self.assertEqual(hits[0]["elementId"], "spec")

    def test_bearing_merge_near_zero_when_gate_already_ok(self):
        """已判 ok 时近零分承载段合并，单独准入仍拒。

        测评 tech-01/09/12/13 形态：diagnostics
        stage=ok、hitCount 十余条却零引用整题拒答。四题
        答案段分别为 HTML 整表、Markdown 对比表、编号
        区间表与响应频率表，承载确证成立，但长表摘录
        精排近零分，且系列名出现在多份资料标题中时标
        题锚定整组失效，旧口径合并表按近零下限（锚定
        外）把承载段排除，门槛凭样板强片段判 ok、模型
        看不到数值只能拒答。修复后已判 ok 分支合并承
        载段不设分数下限（精排与降级口径同理）；无强
        片段单独准入仍走近零下限判无证据，拒答口径不
        变。夹具只用通用系列码与表格形态，领域无关。
        """
        # 四种承载形态：(问题, 答案段正文)，数值均为夹具
        forms = [
            (
                "AB1X系列的运算处理速度是多少？"
                "应用指令有多少种、多少个？",
                "<table><tr><td>运算处理速度</td>"
                "<td>基本指令 0.065μs/指令</td></tr>"
                "<tr><td>应用指令</td>"
                "<td>219种 498个</td></tr></table>",
            ),
            (
                "AB1X系列高速计数器单相规格是什么？",
                "| 项目 | AB1X系列 | AB1Y系列 |\n"
                "| --- | --- | --- |\n"
                "| 高速计数器 | 单相60kHz×2点 "
                "单相10kHz×4点 | 单相60kHz×4点 |",
            ),
            (
                "AB1X的100ms定时器和10ms定时器"
                "编号范围分别是什么？",
                "| 100ms定时器 | T0～T191 192点 |\n"
                "| --- | --- |\n"
                "| 10ms定时器 | T200～T245 46点 |",
            ),
            (
                "AB1X高速计数器单相和双相"
                "响应频率规格是什么？",
                "<table><tr><td>单相单计数输入</td>"
                "<td>C235, C236</td><td>60kHz</td></tr>"
                "<tr><td>双相双计数输入</td>"
                "<td>C251</td><td>30kHz</td></tr></table>",
            ),
        ]
        for question, spec_content in forms:
            # 答案段：精排与向量双近零，标题含系列名
            spec = {
                "elementId": "spec", "documentId": "d-spec",
                "title": "AB1X系列用户手册.pdf",
                "content": spec_content,
                "text": "AB1X系列用户手册.pdf\n" + spec_content,
                "score": 0.01, "vectorScore": 0.05,
                "bm25Norm": 0.1,
            }
            # 样板强片段：同系列多份资料标题使锚定失效，
            # 精排强分把门槛判 ok 但正文无数值结论
            noise = [
                {
                    "elementId": f"noise{i}",
                    "documentId": f"d-noise{i}",
                    "title": f"AB1X系列资料{i}.pdf",
                    "content": "AB1X系列 说明 注意事项",
                    "text": f"AB1X系列资料{i}.pdf 说明",
                    "score": 0.60, "vectorScore": 0.70,
                    "literalScore": 0.0,
                }
                for i in range(6)
            ]
            ranked = sort_candidates_for_quota(
                [dict(spec)] + noise, question
            )
            # 前置条件：答案段承载确证成立
            spec_ranked = next(
                item for item in ranked
                if item["elementId"] == "spec"
            )
            self.assertTrue(spec_ranked["specConfirmed"])
            # 精排口径：已判 ok 时近零承载段居命中首位
            status, hits, level, _top = evidence_gate(
                ranked, True, 0.30, 0.10, 0.60, 12,
                query=question,
            )
            self.assertEqual((status, level), ("ok", "strong"))
            self.assertEqual(hits[0]["elementId"], "spec")
            # 降级口径：向量近零承载段同样合并进已判 ok
            status, hits, level, _top = evidence_gate(
                ranked, False, 0.30, 0.10, 0.60, 12,
                query=question,
            )
            self.assertEqual((status, level), ("ok", "strong"))
            self.assertEqual(hits[0]["elementId"], "spec")
            # 单独准入护栏：无强片段时近零承载段仍拒，
            # 不凭承载确证架空精排明显无关判定
            weak_only = [
                dict(item, score=0.01, vectorScore=0.05)
                for item in ranked
            ]
            status, hits, _level, _top = evidence_gate(
                weak_only, True, 0.30, 0.10, 0.60, 12,
                query=question,
            )
            self.assertEqual(status, "no_evidence")
            self.assertEqual(hits, [])

    def test_candidate_quota_backfills_concentrated_documents(self):
        """候选集中在少数资料时回填补满总池，不砍到零头。

        测评 2026-12-30（46/60，技术 6/15）形态：技术
        题候选集中在少数手册，单文档配额 8 把候选池从
        总上限 60 砍到 quotaCount 9~38，答案片段排在同
        资料第 9 条之后即被配额丢弃、进不了预过滤与精
        排整题拒答；财务/行政多文档题候选池则满 60。
        修复后候选阶段第一轮单文档上限保多样性、总池
        未满按原序回填补满总上限；多文档足够时回填不
        触发、配额口径不变；默认不回填，最终命中单文
        档硬上限不变。夹具只用通用文档标识，领域无关。
        """
        # 集中形态：主资料 30 条排前、次资料 2 条在后，
        # 总上限 20、单文档上限 8。旧口径只留 8+2=10
        # 条，主资料第 9 条之后的候选全被配额丢弃
        concentrated = (
            [{"documentId": "doc-main",
              "elementId": f"main{index}"}
             for index in range(30)]
            + [{"documentId": "doc-side",
                "elementId": f"side{index}"}
               for index in range(2)]
        )
        # 默认不回填：最终命中阶段单文档硬上限口径不变
        kept = apply_document_quota(concentrated, 20, 8)
        self.assertEqual(len(kept), 10)
        # 回填开启：补满总上限 20 条，次资料保底 2 条
        # 不被主资料挤出，主资料回填到 18 条且保持原序
        kept = apply_document_quota(
            concentrated, 20, 8, backfill=True
        )
        kept_ids = [item["elementId"] for item in kept]
        self.assertEqual(len(kept), 20)
        self.assertIn("side0", kept_ids)
        self.assertIn("side1", kept_ids)
        self.assertIn("main17", kept_ids)
        self.assertNotIn("main18", kept_ids)
        self.assertEqual(
            kept_ids,
            [f"main{index}" for index in range(18)]
            + ["side0", "side1"],
        )
        # 多文档足够时第一轮已填满总池，回填不触发：
        # 两份资料各 20 条、总上限 16、单文档上限 8，
        # 仍各保留 8 条，多样性口径与旧版一致
        spread = (
            [{"documentId": "doc-a", "elementId": f"a{index}"}
             for index in range(20)]
            + [{"documentId": "doc-b",
                "elementId": f"b{index}"}
               for index in range(20)]
        )
        kept = apply_document_quota(spread, 16, 8, backfill=True)
        self.assertEqual(len(kept), 16)
        self.assertEqual(
            sum(1 for item in kept
                if item["documentId"] == "doc-a"),
            8,
        )
        self.assertEqual(
            sum(1 for item in kept
                if item["documentId"] == "doc-b"),
            8,
        )
        # 候选总数不足总上限时回填全保留，不凭空造条目
        kept = apply_document_quota(
            concentrated[:5], 20, 8, backfill=True
        )
        self.assertEqual(len(kept), 5)

    def test_enumeration_category_coverage_quota_swap(self):
        """枚举并列类目整段缺失时同资料类目段换入配额。

        测评 hr-09：问题并列问技能和证书，同一简历
        技能类片段承载分与精排分普遍高于证书类片段，
        证书段排在同资料配额之外被丢弃，证据池根本没
        有证书条目，模型漏答两项证书甚至称文档未提证
        书，后续缺口判定与确定性补齐都无从补回。修复
        后配额选择逐类目核对已选正文覆盖：类目词整段
        缺失时从同资料未选候选换入含该类目的最佳片
        段、换出同资料最低优先片段，总上限与单文档上
        限都不突破；类目已覆盖、含类目候选只在别家资
        料、或非枚举问法时不换，原选择不变。夹具只用
        通用类目形态与占位条目，不硬编码证书条目本身，
        换医学/法律等并列类目枚举问题同法适用。
        """
        # 并列类目枚举问题：技能与证书两类目并列问
        question = "某人有哪些容器与监控相关技能和证书？"

        def build_items(
            # 证书段所属资料标识，别家形态传别家标识
            cert_document="doc-a",
            # 证书段标题，别家形态传别家标题
            cert_title="某人简历.docx",
            # 已选技能段是否已含证书类目词
            covered=False,
        ):
            """组装配额夹具：技能段占满同资料配额。

            入参：cert_document 证书段资料标识、
            cert_title 证书段标题、covered 已选是否已
            覆盖证书类目。返回值：候选列表，技能段六
            条在前、别家两条随后、证书段排最后。
            """
            # 候选收集：同资料技能段先占满单文档配额
            items = []
            for index in range(6):
                items.append({
                    "elementId": f"skill{index}",
                    "documentId": "doc-a",
                    "title": "某人简历.docx",
                    "content": (
                        "专业技能 容器 监控 Docker "
                        "Kubernetes Prometheus"
                        + (" 证书" if covered
                           and index == 0 else "")
                    ),
                    "bearingScore": 5,
                    "specConfirmed": True,
                    "literalScore": 0.9,
                })
            # 别家资料片段：填满总配额剩余名额
            for index in range(2):
                items.append({
                    "elementId": f"other{index}",
                    "documentId": f"doc-{index}",
                    "title": "其他资料.md",
                    "content": "容器 监控 说明",
                })
            # 证书类目段：同资料但排在配额之外，旧口
            # 径被同资料技能段挤出、证据池无此条目
            items.append({
                "elementId": "cert",
                "documentId": cert_document,
                "title": cert_title,
                "sectionPath": "证书与荣誉",
                "content": (
                    "- 甲级认证工程师\n"
                    "- 乙级管理员认证"
                ),
                "bearingScore": 3,
                "specConfirmed": True,
            })
            return items

        # 类目整段缺失：证书段换入、同资料最低优先
        # 技能段换出，总数与单文档计数都不突破上限
        kept = apply_document_quota(
            build_items(), 8, 6, query=question
        )
        kept_ids = [item["elementId"] for item in kept]
        self.assertIn("cert", kept_ids)
        self.assertNotIn("skill5", kept_ids)
        self.assertEqual(len(kept), 8)
        self.assertEqual(
            sum(1 for item in kept
                if item["documentId"] == "doc-a"),
            6,
        )
        # 类目已覆盖：已选正文含证书类目词时不换，
        # 原排序选择一字不动、证书段不硬塞
        kept = apply_document_quota(
            build_items(covered=True), 8, 6, query=question
        )
        self.assertNotIn(
            "cert", [item["elementId"] for item in kept]
        )
        # 别家类目段不串入：含证书类目的候选只在别
        # 家资料时不换，防别家条目冒充本资料类目
        kept = apply_document_quota(
            build_items(
                cert_document="doc-z",
                cert_title="别家简历.docx",
            ),
            8, 6, query=question,
        )
        self.assertNotIn(
            "cert", [item["elementId"] for item in kept]
        )
        # 非枚举问法不换：只问单类目时配额口径不变，
        # 不借类目覆盖把无关类目段换进证据
        kept = apply_document_quota(
            build_items(), 8, 6,
            query="某人的容器技能是什么？",
        )
        self.assertNotIn(
            "cert", [item["elementId"] for item in kept]
        )

    def test_enumeration_glued_category_two_item_lists(self):
        """粘连类目拆分与两项专名清单承载确证换入证据。

        测评 hr-09 复现形态：问题「容器与监控相关技能
        和证书」中修饰与类目粘连成「监控相关技能」整
        段，旧口径整段作类目、正文永不原样出现，且
        「容器/监控」已被经历类片段覆盖，技能清单段
        永不换入；技能/证书段又各只有两项英文专名条
        目、类目词只写在章节路径，旧枚举承载要求至
        少三个专名且窗口不看章节，两段承载分恒零、
        进不了承载合并表，精排弱分时不在强证据与支
        持池内，类目换入无候选可换，出处只剩经历段、
        条目全漏。修复后泛词拆分逐段核对、两项专名
        加类目词（正文或章节）即承载确证、清单段按
        条目丰富度换入。夹具只用占位专名与通用类目
        形态，不硬编码条目本身，换领域同法适用。
        """
        from app.modules.knowledge.retrieval import (
            _spec_bearing_details,
        )

        # 并列类目枚举问题：修饰与类目粘连、两类目并列
        question = "某人有哪些容器与监控相关技能和证书？"
        # 技能清单段：类目词只在章节、正文两项专名条目
        skill_item = {
            "elementId": "skill", "documentId": "doc-a",
            "title": "某人简历.docx", "sectionPath": "专业技能",
            "content": "熟悉 ToolAlpha、ToolBeta 容器编排",
            "sortOrder": 3, "score": 0.2, "literalScore": 0.4,
        }
        # 证书清单段：类目词只在章节、正文两项缩略条目
        cert_item = {
            "elementId": "cert", "documentId": "doc-a",
            "title": "某人简历.docx", "sectionPath": "证书",
            "content": "CertAlpha、CertBeta",
            "sortOrder": 30, "score": 0.15, "literalScore": 0.3,
        }
        # 两项清单加章节类目词即承载确证，进承载合并表
        self.assertTrue(_spec_bearing_details(
            question, skill_item,
        )["confirmed"])
        self.assertTrue(_spec_bearing_details(
            question, cert_item,
        )["confirmed"])
        # 无类目词无章节的两项专名不确证，防散文串答
        bare_item = {
            "elementId": "bare", "documentId": "doc-a",
            "title": "某人简历.docx",
            "content": "ToolAlpha、ToolBeta",
        }
        self.assertFalse(_spec_bearing_details(
            question, bare_item,
        )["confirmed"])
        # 单个专名加类目词不算清单，不借枚举通道确证
        single_item = {
            "elementId": "single", "documentId": "doc-a",
            "title": "某人简历.docx",
            "content": "证书 ToolAlpha",
        }
        self.assertFalse(_spec_bearing_details(
            question, single_item,
        )["confirmed"])
        # 经历类片段占满单文档配额：正文覆盖容器与监
        # 控、但不含技能与证书类目，旧口径技能段不换
        items = []
        work_bodies = [
            "熟悉云上服务器部署、容器化编排和监控告警建设",
            "搭建监控体系，覆盖主机资源与容器状态",
            "负责云主机和集群运维，保障服务稳定运行",
            "搭建发布流水线，实现打包与版本回滚",
            "处理线上故障，保障业务高可用与告警响应",
            "编写自动化脚本，配合完成发布与应急",
        ]
        for index, body in enumerate(work_bodies):
            items.append({
                "elementId": f"work{index}",
                "documentId": "doc-a",
                "title": "某人简历.docx", "content": body,
                "sortOrder": 10 + index,
                "score": 0.9 - index * 0.05,
                "literalScore": 0.8,
            })
        # 技能与证书清单段排在配额之外，靠类目覆盖换入
        items.extend([skill_item, cert_item])
        kept = apply_document_quota(
            items, 8, 6, query=question,
        )
        kept_ids = [item["elementId"] for item in kept]
        # 两类目清单段都进证据，单文档上限不突破
        self.assertIn("skill", kept_ids)
        self.assertIn("cert", kept_ids)
        self.assertEqual(len(kept), 6)
        self.assertNotIn("work4", kept_ids)
        self.assertNotIn("work5", kept_ids)

    def test_enumeration_heading_companion_entry_swap(self):
        """类目标题与条目拆元素时标题条目陪同换入。

        测评 hr-09 另一形态：类目词只在短标题元素、
        条目在紧邻下一元素且正文不重复类目词，旧口
        径只换标题段、证据里仍无条目内容。修复后标
        题段换入时同资料顺序号加一的条目段陪同换
        入，标题段受保护不被条目段顶掉，总上限与单
        文档上限不突破。只认顺序与清单形态，领域无关。
        """
        # 并列类目枚举问题，同上一用例问法形态
        question = "某人有哪些容器与监控相关技能和证书？"
        # 经历类片段占满单文档配额，不含技能与证书
        items = []
        for index in range(6):
            items.append({
                "elementId": f"work{index}",
                "documentId": "doc-a",
                "title": "某人简历.docx",
                "content": "容器监控运维经历说明文字",
                "sortOrder": 10 + index,
                "score": 0.9 - index * 0.05,
                "literalScore": 0.8,
            })
        # 类目短标题段与紧邻条目段：条目正文无类目词
        items.append({
            "elementId": "cert-head", "documentId": "doc-a",
            "title": "某人简历.docx", "content": "证书",
            "sortOrder": 30, "score": 0.3, "literalScore": 0.6,
        })
        items.append({
            "elementId": "cert-entry", "documentId": "doc-a",
            "title": "某人简历.docx",
            "content": "CertAlpha、CertBeta 两项认证",
            "sortOrder": 31, "score": 0.1, "literalScore": 0.1,
        })
        kept = apply_document_quota(
            items, 8, 6, query=question,
        )
        kept_ids = [item["elementId"] for item in kept]
        # 标题与条目都进证据，最低优先经历段换出两条
        self.assertIn("cert-head", kept_ids)
        self.assertIn("cert-entry", kept_ids)
        self.assertEqual(len(kept), 6)
        self.assertNotIn("work4", kept_ids)
        self.assertNotIn("work5", kept_ids)

    def test_threshold_row_and_half_duration_bearing(self):
        """阈值确切行字面分拉开区间行，半数词承载确证。

        测评 admin-10：五百元以上确切行与五百至三千
        元区间行数值同分、内容覆盖接近，区间行靠数值
        密度反超串答；admin-05：半个工作日中文分数时
        限不进数值 token，散文受理句承载分为零、邻居
        扩展排除。只认比较词与中文数量形态，领域无关。
        """
        from app.modules.knowledge.retrieval import (
            _numeric_literal_tokens,
            _spec_bearing_details,
        )

        # 半数词 token：半个工作日记零点五、量纲类个，
        # 半导体复合词无单位不登记
        half_tokens = _numeric_literal_tokens(
            "行政主管在半个工作日内受理，半导体器件另行说明"
        )
        self.assertEqual(len(half_tokens), 1)
        self.assertEqual(half_tokens[0]["value"], 0.5)
        self.assertEqual(half_tokens[0]["unit_class"], "个")
        # 散文受理句承载确证：内容词与中文时限共现
        prose = {
            "elementId": "prose", "documentId": "da",
            "title": "行政部_某管理办法.md",
            "content": (
                "1. 申请提交：通过行政工单提出需求，"
                "说明用途、时间、数量与期望标准；\n"
                "2. 受理派单：行政主管在半个工作日内"
                "受理，超额度按权限上报；"
            ),
        }
        self.assertTrue(_spec_bearing_details(
            "行政工单申请提交时要说明哪些内容，"
            "行政主管多久内受理？",
            prose,
        )["confirmed"])
        # 阈值确切行对区间行：字面分明显拉开差距
        question = (
            "500元以上行政采购的审核、批准和办理时限"
            "分别是什么？"
        )
        candidates = [
            {
                "elementId": "interval",
                "documentId": "df",
                "title": "财务部_某管理办法.md",
                "content": (
                    "| 事项类别 | 经办 | 审核 | 批准权限 "
                    "| 办理时限 |\n"
                    "| 单笔报销500元及以下 | 经办人 | "
                    "报销会计初审、财务经理复核 | "
                    "部门负责人签字 | 3个工作日内办结 |\n"
                    "| 500—3000元 | 经办人 | "
                    "报销会计、财务经理复核 | 分管副总审批 "
                    "| 3个工作日内办结 |\n"
                    "| 10000元以上重大支出 | 部门负责人 | "
                    "财务经理会签、法务把关 | 总经理批准 "
                    "| 按资金计划 |"
                ),
            },
            {
                "elementId": "threshold",
                "documentId": "da",
                "title": "行政部_某处理办法.md",
                "content": (
                    "| 事项类别 | 经办 | 审核 | 批准权限 "
                    "| 办理时限 |\n"
                    "| 常规领用、用车、会议室预订 | "
                    "使用人申请 | 行政主管派单 | "
                    "行政主管批准 | 半日响应、当日办结 |\n"
                    "| 500元以上行政采购或对外服务 | "
                    "使用部门 | 行政经理 | "
                    "采购部招采、财务付款 | 3个工作日内 |"
                ),
            },
        ]
        scores = literal_match_scores(question, candidates)
        self.assertGreater(
            scores["threshold"], scores["interval"] + 0.15
        )
        # 无确切行时区间行不降权：唯一依据不被打折，
        # 单独候选字面分高于与确切行同池时的降权分
        alone = literal_match_scores(
            question, candidates[:1]
        )
        self.assertGreater(
            alone["interval"], scores["interval"]
        )


    def test_neighbor_cap_order_and_anchored_bearing_priority(self):
        """邻居不翻倍稀释、紧跟命中、锚定承载优先。

        测评 tech-01/09/12/13 形态：diagnostics
        stage=ok、hitCount 18/14/18/18 却零引用整题
        拒答。门槛命中只有六至九条，邻居却补八至十
        二条整段追加在全部命中之后，承载数值行被样
        板证据与邻居稀释；非锚定承载段还可凭承载分
        压过锚定资料数值行先占配额；超长表摘录按关
        键词个数选行，只复述指标词的样板行占满预算、
        数值行被截掉。修复后邻居补入封顶六条且紧跟
        同资料最近命中，锚定承载段优先合并，摘录行
        评分认内容词与带单位数值共现的承载行。夹具
        只用通用系列码与表格形态，领域无关。
        """
        # 邻居上限：门槛命中六/九/十二条时邻居至多
        # 补六条，总数不超最终上限加额外上限；命中
        # 已达总数封顶时不再补邻居
        self.assertEqual(_neighbor_cap(6, 12), 6)
        self.assertEqual(_neighbor_cap(9, 12), 6)
        self.assertEqual(_neighbor_cap(12, 12), 6)
        self.assertEqual(_neighbor_cap(18, 12), 0)
        # 邻居呈现：同资料邻居紧跟最近命中并按资料
        # 内顺序排列，无同资料命中的邻居追加末尾
        hits = [
            {"elementId": "a", "documentId": "da",
             "sortOrder": 10},
            {"elementId": "b", "documentId": "db",
             "sortOrder": 5},
        ]
        neighbors = [
            {"elementId": "n12", "documentId": "da",
             "sortOrder": 12},
            {"elementId": "n9", "documentId": "da",
             "sortOrder": 9},
            {"elementId": "nc", "documentId": "dc",
             "sortOrder": 1},
        ]
        self.assertEqual(
            [item["elementId"] for item in
             _order_hits_with_neighbors(hits, neighbors)],
            ["a", "n9", "n12", "b", "nc"],
        )
        # 锚定承载优先：非锚定承载段承载分与字面分
        # 更高（正文含完整系列名与更多数值），锚定
        # 资料数值行仍居命中首位先过配额
        question = (
            "AB1X系列的运算处理速度是多少？"
            "应用指令有多少种、多少个？"
        )

        def cand(element_id, score, content, doc, title):
            # 候选夹具：标识、精排分、正文、资料与标题
            return {
                "elementId": element_id, "documentId": doc,
                "title": title, "content": content,
                "text": title + "\n" + content,
                "score": score, "vectorScore": 0.5,
                "bm25Norm": 0.5,
            }

        candidates = [
            cand(
                "spec", 0.01,
                "运算处理速度 0.065μs 应用指令 219种",
                "hw", "AB1X系列用户手册硬件篇.pdf",
            ),
            cand(
                "prog", 0.60, "AB1X系列 说明 注意事项",
                "prog", "AB1X系列编程手册.pdf",
            ),
            cand(
                "other", 0.01,
                "AB1X 运算处理速度 0.065μs 应用指令 "
                "219种 498个 响应时间 10ms",
                "other", "其他手册.pdf",
            ),
        ] + [
            cand(
                f"f{index}", 0.05, "无关说明",
                f"d{index}", f"资料{index}.pdf",
            )
            for index in range(8)
        ]
        ranked = sort_candidates_for_quota(
            candidates, question
        )
        status, gate_hits, level, _top = evidence_gate(
            ranked, True, 0.30, 0.10, 0.60, 12,
            query=question,
        )
        self.assertEqual((status, level), ("ok", "strong"))
        self.assertEqual(gate_hits[0]["elementId"], "spec")
        # 摘录承载行优先：二十行只复述指标词与系列
        # 名的样板行在前、数值行在表尾，摘录预算只
        # 够数行时数值行仍入摘录不被样板行挤出
        rows = ["| 项目 | 规格 | 说明 |", "| --- | --- | --- |"]
        for index in range(20):
            rows.append(
                "| AB1X系列 运算处理速度 应用指令 规格 "
                f"说明 注意事项{index} | 见下表 | "
                "通用说明文字填充 |"
            )
        rows.append(
            "| 运算处理速度 | 0.065μs | 应用指令 219种 |"
        )
        excerpt = evidence_excerpt_text(
            "\n".join(rows), question, 300
        )
        self.assertIn("0.065", excerpt)

    def test_bearing_focus_excerpt_and_single_term_row(self):
        """承载证据聚焦、摘录行聚焦与单指标纯文本行确证。

        测评 tech-01/09/12/13 形态：diagnostics
        stage=ok、hitCount 12~15、邻居六条却整题拒答
        零引用。承载段已合并进门槛命中，但最终证据十
        余条、每条整表摘录数千字且低分沾边行填满摘录
        预算、承载行埋在摘录尾部，列名行又只摘首行丢
        列归属，小模型看不到或不敢引用。修复后：已有
        承载确证时最终证据收敛八条（承载与同资料补齐
        优先，枚举与无承载不聚焦）；表格摘录只收行分
        达到最高行分比例的行并封顶行数、表头取前两行
        保列名，未超上下文上限的密集整表同样聚焦；纯
        文本单指标行（指标全称只在章节名）实体归属确
        证时单指标词与数值共现即承载确证，问法泛词行
        不冒充。夹具只用通用系列码与表格形态，领域无
        关，换医学/法律规格表同法适用。
        """
        from app.modules.knowledge.retrieval import (
            _spec_bearing_details,
        )

        question = "AB1X系列高速计数器单相规格是什么？"
        # 最终证据聚焦：承载段加同资料邻居在前，十三
        # 条别家样板证据收敛到八条且承载居首不被挤出
        hits = [
            {"elementId": "spec", "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "高速计数器 单相 60kHz",
             "specConfirmed": True},
            {"elementId": "nb", "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "项目 AB1X系列 AB1Y系列",
             "neighbor": True},
        ] + [
            {"elementId": f"f{index}",
             "documentId": f"d{index + 2}",
             "title": f"资料{index}.pdf",
             "content": "通用说明注意事项"}
            for index in range(13)
        ]
        focused = _focus_bearing_hits(hits, question)
        self.assertEqual(len(focused), 8)
        self.assertEqual(
            [hit["elementId"] for hit in focused[:2]],
            ["spec", "nb"],
        )
        # 枚举问法不聚焦：清单条目多，聚焦会砍条目
        self.assertEqual(
            len(_focus_bearing_hits(
                hits, "AB1X有哪些技能和证书？"
            )),
            len(hits),
        )
        # 无承载确证不聚焦：普通问答条数口径不变
        plain_hits = [
            dict(hit, specConfirmed=False, content="说明")
            for hit in hits
        ]
        self.assertEqual(
            len(_focus_bearing_hits(plain_hits, question)),
            len(hits),
        )
        # 摘录行聚焦：标题行加列名行加三十行沾问法泛
        # 词带数值的低分行、承载行在表尾，整表未超上
        # 限也聚焦，摘录只剩表头、相邻行与承载行
        rows = [
            "<tr><td colspan='3'>性能规格</td></tr>",
            "<tr><td>项目</td><td>AB1X系列</td>"
            "<td>AB1Y系列</td></tr>",
        ]
        for index in range(30):
            rows.append(
                f"<tr><td>其他项目{index} 规格说明文字"
                f"填充内容</td><td>{index}ms</td>"
                f"<td>{index + 1}ms</td></tr>"
            )
        rows.append(
            "<tr><td>高速计数器</td><td>单相60kHz</td>"
            "<td>单相10kHz</td></tr>"
        )
        html = "<table>" + "".join(rows) + "</table>"
        excerpt = evidence_excerpt_text(html, question, 4000)
        self.assertIn("AB1X系列</td>", excerpt)
        self.assertIn("单相60kHz", excerpt)
        self.assertLess(len(excerpt), len(html) // 3)
        self.assertNotIn("其他项目0 ", excerpt)
        # 枚举问法整表不聚焦，清单行完整呈现
        self.assertEqual(
            evidence_excerpt_text(
                html, "AB1X有哪些项目？", 4000
            ),
            html,
        )
        # 单指标纯文本行确证：指标全称只在章节名、数
        # 据行只写二字指标词与带单位数值，实体在标题
        # 确证归属时承载确证；只含问法泛词加数值的行
        # 不冒充承载
        single = {
            "elementId": "single", "documentId": "d1",
            "title": "AB1X系列硬件手册.pdf",
            "sectionPath": "高速计数器",
            "content": "单相 60kHz\n双相 30kHz",
            "text": "AB1X系列硬件手册.pdf 单相 60kHz",
        }
        self.assertTrue(
            _spec_bearing_details(question, single)["confirmed"]
        )
        ask_only = dict(
            single, content="规格 24V 10ms",
            text="AB1X系列硬件手册.pdf 规格 24V",
        )
        self.assertFalse(
            _spec_bearing_details(question, ask_only)["confirmed"]
        )

    def test_bearing_focus_coverage_keeps_each_subitem(self):
        """多子项承载覆盖优先：重复段不挤掉另一子项。

        测评 tech-01/13 形态：diagnostics stage=ok、
        hitCount 已收敛八条、neighborCount 二条却整题
        拒答零引用，两题均为多子项数值题。旧口径聚焦
        按原序保留前六条承载段加同资料支持，同一子项
        的重复承载段与同资料样板先填满八条，另一子项
        （或另一资料）的承载段被裁掉，模型只看到一半
        结论不敢作答；短密表整表未超一千二百字又不摘
        录聚焦，数十行沾边行叠加八条证据稀释承载行。
        修复后承载段按问题内容词覆盖贪心首选（各子项
        先各入选一条）、短密表与纯文本长证据同样聚焦
        摘录且预算收敛。夹具只用通用系列码与表格形
        态，逻辑不硬编码型号/数值，领域无关。
        """
        # 双子项问题：单相与双相各一承载段，重复单相
        # 承载段六条加同资料支持两条在前，双相承载段
        # 在另一资料排最后，旧口径聚焦后双相段被裁掉
        question = "AB1X高速计数器单相和双相响应频率规格是什么？"
        hits = [
            {"elementId": f"dup{index}", "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "高速计数器 单相 60kHz",
             "specConfirmed": True, "bearingScore": 9.0}
            for index in range(6)
        ] + [
            {"elementId": f"support{index}",
             "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "项目说明注意事项", "neighbor": True}
            for index in range(2)
        ] + [{
            "elementId": "spec-dual", "documentId": "d2",
            "title": "AB1X系列编程手册.pdf",
            "content": "高速计数器 双相 30kHz C251",
            "specConfirmed": True, "bearingScore": 5.0,
        }]
        focused = _focus_bearing_hits(hits, question)
        focused_ids = [hit["elementId"] for hit in focused]
        # 聚焦收敛八条且双子项承载段都保留、居前两条
        self.assertEqual(len(focused), 8)
        self.assertEqual(focused_ids[:2], ["dup0", "spec-dual"])
        # 运算速度加应用指令双子项同理：重复速度段不
        # 挤掉应用指令段，覆盖贪心先各选一条
        question_speed = (
            "AB1X系列的运算处理速度是多少？"
            "应用指令有多少种、多少个？"
        )
        speed_hits = [
            {"elementId": f"speed{index}",
             "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "运算处理速度 0.065μs",
             "specConfirmed": True, "bearingScore": 9.0}
            for index in range(6)
        ] + [
            {"elementId": f"note{index}", "documentId": "d1",
             "title": "AB1X系列硬件手册.pdf",
             "content": "通用说明注意事项", "neighbor": True}
            for index in range(2)
        ] + [{
            "elementId": "spec-instruction",
            "documentId": "d2",
            "title": "AB1X系列编程手册.pdf",
            "content": "应用指令 219种 498个",
            "specConfirmed": True, "bearingScore": 5.0,
        }]
        speed_ids = [
            hit["elementId"]
            for hit in _focus_bearing_hits(
                speed_hits, question_speed
            )
        ]
        self.assertEqual(
            speed_ids[:2], ["speed0", "spec-instruction"]
        )
        # 短密表摘录聚焦：整表未超一千二百字、十余行
        # 沾边行在前、承载行在表尾，摘录只剩表头与承
        # 载行一带，不再整表进上下文稀释
        rows = [
            "| 项目 | AB1X系列 | AB1Y系列 |",
            "| --- | --- | --- |",
        ] + [
            f"| 其他项目{index} 规格说明 | {index}ms "
            f"| {index + 1}ms |"
            for index in range(10)
        ] + [
            "| 高速计数器 | 单相60kHz 双相30kHz "
            "| 单相10kHz |",
        ]
        table = "\n".join(rows)
        self.assertLess(len(table), 1200)
        excerpt = evidence_excerpt_text(table, question, 4000)
        self.assertIn("单相60kHz", excerpt)
        self.assertIn("双相30kHz", excerpt)
        self.assertLess(len(excerpt), len(table) // 2)
        # 纯文本长证据摘录聚焦：逐行文本超聚焦预算时
        # 按窗口摘录，双子项数值行都入选且长度收敛
        plain = "\n".join(
            [
                f"其他项目{index} 规格说明填充文字 "
                f"{index}ms 注意事项通用说明文字填充"
                for index in range(60)
            ] + [
                "高速计数器 单相 60kHz",
                "双相 30kHz",
            ]
        )
        plain_excerpt = evidence_excerpt_text(
            plain, question, 4000
        )
        self.assertIn("60kHz", plain_excerpt)
        self.assertIn("30kHz", plain_excerpt)
        self.assertLessEqual(len(plain_excerpt), 2000)

    def test_asked_unit_count_segment_not_buried_by_generic_table(self):
        """所问单位计数段不被泛称 HTML 表挤出最终证据。

        测评 tech-01 形态：diagnostics stage=ok、recall
        136、quota 60、prefilter 59、rerank 59、hitCount
        8、neighborCount 2 却整题拒答零引用。根因三处：
        无换行 HTML 整表被当一个子句窗口，指标词与远
        处数值粘连共现，泛称表承载分反超计数段；种不
        在数值单位表，种数只剩裸数值与编号同档；聚焦
        覆盖按全文子串计，泛称段冒充覆盖全部子项，计
        数段无新增覆盖被邻居与样板填满八条裁掉。修复
        后 HTML 逐行窗口、种作计数单位、所问单位（多
        少种/多少个）命中加分且覆盖须数值局部共现，
        速度段与计数段都进最终八条、摘录保留计数行。
        夹具只用通用系列码与表格形态，领域无关。
        """
        from app.modules.knowledge.retrieval import (
            _asked_unit_classes,
            _spec_bearing_details,
        )

        # 双子项问题：速度子项加种数个数计数子项
        question = (
            "AB1X系列的运算处理速度是多少？"
            "应用指令有多少种、多少个？"
        )
        # 所问单位抽取：多少种/多少个两类量纲
        self.assertEqual(
            _asked_unit_classes(question),
            frozenset({"种", "个"}),
        )
        # 泛称 HTML 表：指标词与数值分处远行、无计数
        # 数值，旧口径整表粘连承载分反超计数段
        generic_html = "<table>" + "".join([
            "<tr><td>项目</td><td>规格</td></tr>",
            "<tr><td>应用指令</td><td>说明</td></tr>",
            "<tr><td>传送指令</td><td>编号 12</td></tr>",
            "<tr><td>比较指令</td><td>编号 24</td></tr>",
            "<tr><td>运算处理</td><td>注意事项</td></tr>",
            "<tr><td>速度设定</td><td>10ms</td></tr>",
        ]) + "</table>"
        generic = {
            "elementId": "generic", "documentId": "d2",
            "title": "AB1X系列编程手册.pdf",
            "content": generic_html,
        }
        count = {
            "elementId": "count", "documentId": "d2",
            "title": "AB1X系列编程手册.pdf",
            "content": "应用指令 219种 498个",
        }
        speed = {
            "elementId": "speed", "documentId": "d1",
            "title": "AB1X系列硬件手册.pdf",
            "content": "运算处理速度 0.065μs",
        }
        # 计数段承载分高于泛称表且所问单位两类全中，
        # 泛称表所问单位零命中不与计数段同档
        count_bearing = _spec_bearing_details(question, count)
        generic_bearing = _spec_bearing_details(
            question, generic
        )
        self.assertTrue(count_bearing["confirmed"])
        self.assertEqual(count_bearing["askedUnitHits"], 2)
        self.assertEqual(generic_bearing["askedUnitHits"], 0)
        self.assertGreater(
            count_bearing["score"], generic_bearing["score"]
        )
        # 聚焦最终八条：六条泛称承载段加速度段加两条
        # 邻居在前、计数段排最后，旧口径计数段被裁掉
        # 只剩八条含两邻居；修复后速度与计数段都保留
        hits = [
            dict(
                generic, elementId=f"g{index}",
                specConfirmed=True,
                bearingScore=generic_bearing["score"],
            )
            for index in range(6)
        ] + [
            dict(
                speed, specConfirmed=True,
                bearingScore=_spec_bearing_details(
                    question, speed
                )["score"],
            ),
            {"elementId": "nb1", "documentId": "d1",
             "title": speed["title"],
             "content": "项目说明", "neighbor": True},
            {"elementId": "nb2", "documentId": "d1",
             "title": speed["title"],
             "content": "项目说明", "neighbor": True},
            dict(
                count, specConfirmed=True,
                bearingScore=count_bearing["score"],
            ),
        ]
        focused_ids = [
            hit["elementId"]
            for hit in _focus_bearing_hits(hits, question)
        ]
        self.assertEqual(len(focused_ids), 8)
        self.assertIn("speed", focused_ids)
        self.assertIn("count", focused_ids)
        # 摘录计数行保留：泛称行复述全部指标词在前、
        # 计数行在表尾，摘录预算收紧时计数行仍入选
        rows = [
            "| 项目 | 规格 |", "| --- | --- |",
            "| 运算处理速度 | 0.065μs |",
        ] + [
            "| 应用指令 说明 | 传送比较运算处理速度"
            f"注意事项通用说明文字填充编号{index}点 |"
            for index in range(14)
        ] + ["| 应用指令 | 219种 498个 |"]
        excerpt = evidence_excerpt_text(
            "\n".join(rows), question, 4000
        )
        self.assertIn("0.065μs", excerpt)
        self.assertIn("219种", excerpt)
        self.assertIn("498个", excerpt)

    def test_parallel_metrics_single_sentence_bearing_and_salvage(self):
        """单句并列双指标三型号承载行置顶与挽救。

        测评 tech-07 波动形态：stage=ok、hitCount 8
        却零引用整题拒答，要点为三型号宽度
        90/130/175mm 与重量 0.50/0.85kg 一类数值。
        根因三处：宽度和重量写在同一句时旧口径只作
        一个子问且要求一行同含两指标词，指标逐行表
        永不入选、摘录无承载行置顶、多子项挽救因单
        子问返回空；选行不看问题实体，转置表只留表
        头加首个型号行、其余型号行不入选；拒答措辞
        换成无法确定一类时不触发纠正、挽救把拒答句
        当有依据句保留。修复后并列指标拆子项、单指
        标行门槛随子项收紧、表头上下文候选保列归
        属、按实体覆盖多选、维度记法行可匹配、拒答
        变体补齐。夹具只用通用系列码与表格形态，逻
        辑不硬编码型号/数值，领域无关。
        """
        from app.modules.knowledge.retrieval import (
            _bearing_evidence_clauses,
            is_knowledge_refusal,
        )

        # 三型号省略并列加双指标单句问题
        question = "ABX-14M、40M、60M的宽度和重量分别是多少？"
        # 形态一指标行表：型号表头加深处宽度/重量行，
        # 中间二十行沾边行稀释，整表超八百字触发置顶
        rows = [
            "| 型号 | ABX-14M | ABX-40M | ABX-60M |",
            "|---|---|---|---|",
        ] + [
            f"| 其他规格{index} 说明填充 | {index}mm "
            f"| {index + 1}mm | {index + 2}mm |"
            for index in range(20)
        ] + [
            "| 宽度(mm) | 90 | 130 | 175 |",
            "| 重量(kg) | 0.50 | 0.65 | 0.85 |",
        ]
        table = "\n".join(rows)
        self.assertGreater(len(table), 800)
        # 承载行两子项各一行且带型号表头保列归属
        clauses = _bearing_evidence_clauses([table], question)
        self.assertEqual(
            {item[2] for item in clauses}, {0, 1}
        )
        clause_text = "；".join(item[1] for item in clauses)
        for value in (
            "ABX-14M", "ABX-60M", "宽度(mm) 90 130 175",
            "重量(kg) 0.50 0.65 0.85",
        ):
            self.assertIn(value, clause_text)
        # 摘录开头即两承载行，模型先看到完整映射
        excerpt = evidence_excerpt_text(table, question, 4000)
        self.assertIn("宽度(mm) 90 130 175", excerpt[:220])
        self.assertIn("重量(kg) 0.50 0.65 0.85", excerpt[:220])
        # 拒答变体挽救：无法确定措辞触发拒答判定，逐
        # 字抽取两承载行挂引用，不整答归零零引用
        self.assertTrue(is_knowledge_refusal(
            "根据现有资料无法确定各型号的宽度和重量。"
        ))
        salvaged = salvage_grounded_answer(
            "根据现有资料无法确定各型号的宽度和重量。",
            [table], question,
        )
        for value in ("90", "130", "175", "0.50", "0.85", "[1]"):
            self.assertIn(value, salvaged)
        # 形态二尺寸记法表：宽度只写在宽×高×深维度
        # 序列与三元组首值，重量行同表，同样双子项入选
        dim_rows = [
            "| 项目 | ABX-14M | ABX-40M | ABX-60M |",
            "|---|---|---|---|",
        ] + [
            f"| 其他规格{index} 说明填充 | {index} "
            f"| {index + 1} | {index + 2} |"
            for index in range(20)
        ] + [
            "| 外形尺寸 宽×高×深(mm) | 90×90×86 "
            "| 130×90×86 | 175×90×86 |",
            "| 重量(kg) | 0.50 | 0.65 | 0.85 |",
        ]
        dim_table = "\n".join(dim_rows)
        dim_clauses = _bearing_evidence_clauses(
            [dim_table], question
        )
        self.assertEqual(
            {item[2] for item in dim_clauses}, {0, 1}
        )
        dim_salvaged = salvage_grounded_answer(
            "资料中未提供各型号宽度和重量的说明。",
            [dim_table], question,
        )
        for value in ("90×90×86", "175×90×86", "0.85", "[1]"):
            self.assertIn(value, dim_salvaged)
        # 形态三转置型号行表：指标只在表头、三型号数
        # 据行深埋别家型号行之后，按实体覆盖逐型号入
        # 选且每行带表头，不只留首个型号行
        model_rows = [
            "| 型号 | 宽度(mm) | 高度(mm) | 重量(kg) |",
            "|---|---|---|---|",
        ] + [
            f"| AB9-{index}M | {80 + index} | 90 | 0.40 |"
            for index in range(16)
        ] + [
            "| ABX-14M | 90 | 90 | 0.50 |",
            "| ABX-40M | 130 | 90 | 0.65 |",
            "| ABX-60M | 175 | 90 | 0.85 |",
        ]
        model_table = "\n".join(model_rows)
        model_clauses = _bearing_evidence_clauses(
            [model_table], question
        )
        model_text = "；".join(
            item[1] for item in model_clauses
        )
        for value in (
            "ABX-14M 90 90 0.50",
            "ABX-40M 130 90 0.65",
            "ABX-60M 175 90 0.85",
        ):
            self.assertIn(value, model_text)
        # 带引用部分作答不误判拒答，口径不变
        self.assertFalse(is_knowledge_refusal(
            "资料未提供重量说明，宽度为90mm[1]。"
        ))

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""随应AI问答测评指标计算脚本。

输入：eval_qa.py 生成的一份或多份 JSON 报告。
输出：Markdown 指标报告，并可同时输出 JSON 指标文件。

重要口径：
1. 现有报告保存的是最终回答引用的来源顺序，不保存检索候选池的完整排序。
   因此 Recall@k、Precision@k、Hit Rate@k、Coverage@k、MRR、nDCG@k、MAP
   在本脚本中是“最终引用来源口径”的近似值，不等同于候选池检索口径。
2. Faithfulness、幻觉率等断言级指标需要把答案拆成断言并逐条核对证据，
   现有报告没有断言级标注，本脚本只给明确标注为代理指标的结果。
3. 不能由现有报告计算的指标会在报告末尾列出，并说明还缺什么数据。
"""

from __future__ import annotations

# 标准库导入：只使用 Python 标准库，服务器无需额外安装依赖。
import argparse  # 解析命令行参数。
import json  # 读取测评报告、写出指标 JSON。
import math  # 计算对数、平方根等统计量。
import re  # 从题号中提取类别前缀。
import statistics  # 计算均值与分位数的基础统计。
from collections import Counter, defaultdict  # 计数与按类别分组。
from datetime import datetime  # 生成指标报告时间。
from pathlib import Path  # 处理文件路径。
from typing import Any  # 标注任意 JSON 数据类型。


# 默认计算的 k 值列表：覆盖首位、前三、前五与常见引用条数。
DEFAULT_KS: list[int] = [1, 3, 5, 8, 10]


def wilson_interval(success: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """计算二项比例的 Wilson 95% 置信区间。

    入参 success：成功次数。
    入参 total：总次数。
    入参 z：标准正态分位数，默认 1.96 对应约 95% 置信水平。
    出参：(下限, 上限)，均为 0 到 1 的比例；total 为 0 时返回 (0.0, 0.0)。
    """
    # 没有样本时不做推断，直接返回零区间，调用方会同时展示样本量。
    if total <= 0:
        return (0.0, 0.0)
    # p_hat 是样本比例。
    p_hat: float = success / total
    # denominator 是 Wilson 公式分母。
    denominator: float = 1.0 + z * z / total
    # center 是 Wilson 区间中心。
    center: float = (p_hat + z * z / (2.0 * total)) / denominator
    # margin 是 Wilson 区间半宽。
    margin: float = (
        z
        * math.sqrt(p_hat * (1.0 - p_hat) / total + z * z / (4.0 * total * total))
        / denominator
    )
    # 上下限裁剪到合法比例范围。
    return (max(0.0, center - margin), min(1.0, center + margin))


def percentile(values: list[float], q: float) -> float:
    """计算线性插值分位数。

    入参 values：数值列表。
    入参 q：分位点，范围 0 到 1，例如 0.95 表示 P95。
    出参：分位数值；空列表返回 0.0。
    """
    # 空列表没有可计算的分位数。
    if not values:
        return 0.0
    # sorted_values 是升序排列后的数值列表。
    sorted_values: list[float] = sorted(values)
    # 只有一个数值时所有分位数都是它本身。
    if len(sorted_values) == 1:
        return sorted_values[0]
    # position 是分位点在排序列表中的连续位置。
    position: float = q * (len(sorted_values) - 1)
    # lower 是位置下方的整数下标，upper 是位置上方的整数下标。
    lower: int = math.floor(position)
    upper: int = math.ceil(position)
    # 位置恰好落在某个元素上时直接返回该元素。
    if lower == upper:
        return sorted_values[lower]
    # fraction 是位置在相邻两个元素之间的比例。
    fraction: float = position - lower
    # 按比例在相邻元素之间线性插值。
    return sorted_values[lower] * (1.0 - fraction) + sorted_values[upper] * fraction


def mean(values: list[float]) -> float:
    """计算算术平均值，空列表返回 0.0。

    入参 values：数值列表。
    出参：平均值。
    """
    # 空列表返回 0，避免除零。
    return statistics.fmean(values) if values else 0.0


def ratio(numerator: float, denominator: float) -> float:
    """安全计算比例，分母为 0 时返回 0.0。

    入参 numerator：分子。
    入参 denominator：分母。
    出参：比例值。
    """
    # 分母为 0 时比例无定义，统一返回 0 并由样本量说明。
    return numerator / denominator if denominator else 0.0


def category_of(question_id: str) -> str:
    """从题号提取类别前缀，例如 tech-01 返回 tech。

    入参 question_id：题目编号。
    出参：类别名；无法识别时返回 unknown。
    """
    # match 是题号开头的字母类别匹配结果。
    match: re.Match[str] | None = re.match(r"^([A-Za-z]+)", question_id or "")
    # 匹配成功返回类别，否则返回 unknown。
    return match.group(1) if match else "unknown"


def gold_sources(item: dict[str, Any]) -> list[str]:
    """取一题的期望来源标题列表（gold）。

    入参 item：报告中的单题记录。
    出参：去重且保序的期望来源标题列表。
    """
    # judgement 是该题的判定结果字典。
    judgement: dict[str, Any] = item.get("judgement") or {}
    # titles 合并已命中与未命中的期望来源，得到完整 gold 集合。
    titles: list[str] = list(judgement.get("hitSources") or []) + list(
        judgement.get("missedSources") or []
    )
    # seen 记录已出现标题，result 是去重保序结果。
    seen: set[str] = set()
    result: list[str] = []
    # 逐个标题去重并保留原顺序。
    for title in titles:
        # title_text 是转成字符串后的标题。
        title_text: str = str(title)
        if title_text not in seen:
            seen.add(title_text)
            result.append(title_text)
    return result


def cited_titles(item: dict[str, Any]) -> list[str]:
    """取一题最终回答引用的来源标题，保持报告中的引用顺序。

    入参 item：报告中的单题记录。
    出参：引用标题列表；同一标题多次引用只保留首次出现位置。
    """
    # result 是该题的原始执行结果字典。
    result: dict[str, Any] = item.get("result") or {}
    # sources 是最终引用来源列表，顺序即引用顺序。
    sources: list[Any] = result.get("sources") or []
    # seen 记录已出现标题，titles 是去重保序的引用标题。
    seen: set[str] = set()
    titles: list[str] = []
    # 逐个引用来源提取标题。
    for source in sources:
        # source 可能是字典，也可能是字符串，两种都兼容。
        title: str = str(source.get("title") or "") if isinstance(source, dict) else str(source)
        # 空标题跳过，重复标题只保留首次位置以便计算排序指标。
        if title and title not in seen:
            seen.add(title)
            titles.append(title)
    return titles


def retrieval_metrics(items: list[dict[str, Any]], ks: list[int]) -> dict[str, Any]:
    """按最终引用来源顺序计算检索层近似指标。

    入参 items：单份报告的题目记录列表。
    入参 ks：要计算的 k 值列表。
    出参：指标字典，含样本量与各 k 的 Recall、Precision、Hit、Coverage、nDCG 及 MRR、MAP。
    """
    # scored 只保留有 gold 来源的题目，应拒答题不参与检索指标。
    scored: list[dict[str, Any]] = [item for item in items if gold_sources(item)]
    # per_k 保存每个 k 的逐题指标列表，后续取平均。
    per_k: dict[int, dict[str, list[float]]] = {
        k: {"recall": [], "precision": [], "hit": [], "coverage": [], "ndcg": []} for k in ks
    }
    # inclusive_recalls 保存片段命中上界口径的 Recall@5 逐题值。
    inclusive_recalls: list[float] = []
    # reciprocal_ranks 保存每题首个命中的倒数排名，用于 MRR。
    reciprocal_ranks: list[float] = []
    # average_precisions 保存每题平均精度，用于 MAP。
    average_precisions: list[float] = []
    # 逐题计算排序指标。
    for item in scored:
        # gold 是期望来源集合，cited 是引用标题的有序列表。
        gold: set[str] = set(gold_sources(item))
        cited: list[str] = cited_titles(item)
        # relevance 是引用列表逐位的二值相关性：命中 gold 为 1，否则为 0。
        relevance: list[int] = [1 if title in gold else 0 for title in cited]
        # judgement 是该题判定结果，用于片段命中上界口径。
        judgement: dict[str, Any] = item.get("judgement") or {}
        # inclusive_hits 是严格命中数；片段含全部要点但标题不符时按命中 1 个 gold 计上界。
        inclusive_hits: int = sum(relevance[:5])
        if judgement.get("sourceSnippetHit") and inclusive_hits == 0 and cited:
            inclusive_hits = 1
        inclusive_recalls.append(inclusive_hits / len(gold))
        # first_hit_rank 是首个命中位置（从 1 开始），未命中为 None。
        first_hit_rank: int | None = next(
            (index + 1 for index, rel in enumerate(relevance) if rel), None
        )
        # MRR 逐题值：命中取排名倒数，未命中取 0。
        reciprocal_ranks.append(1.0 / first_hit_rank if first_hit_rank else 0.0)
        # hit_so_far 是遍历引用列表时累计命中的 gold 数。
        hit_so_far: int = 0
        # precision_sum 累加每个命中位置的 Precision@该位置。
        precision_sum: float = 0.0
        # 遍历引用顺序计算平均精度。
        for index, rel in enumerate(relevance):
            # 当前位命中时更新累计命中与精度和。
            if rel:
                hit_so_far += 1
                precision_sum += hit_so_far / (index + 1)
        # AP 等于精度和除以 gold 总数。
        average_precisions.append(precision_sum / len(gold) if gold else 0.0)
        # 逐个 k 计算截断指标。
        for k in ks:
            # topk 是引用列表前 k 位的相关性。
            topk: list[int] = relevance[:k]
            # hits 是前 k 位命中的 gold 数（标题已去重，不会重复计数）。
            hits: int = sum(topk)
            # Recall@k：命中的 gold 占全部 gold 的比例。
            per_k[k]["recall"].append(hits / len(gold))
            # Precision@k：前 k 位中命中的比例，分母固定为 k。
            per_k[k]["precision"].append(hits / k)
            # Hit Rate@k：前 k 位至少命中一个 gold 记 1。
            per_k[k]["hit"].append(1.0 if hits else 0.0)
            # Coverage@k：全部 gold 都在前 k 位记 1。
            per_k[k]["coverage"].append(1.0 if hits == len(gold) else 0.0)
            # dcg 是前 k 位的折扣累积增益，二值相关性。
            dcg: float = sum(rel / math.log2(index + 2) for index, rel in enumerate(topk))
            # ideal_hits 是理想排序下前 k 位最多能放的 gold 数。
            ideal_hits: int = min(k, len(gold))
            # idcg 是理想排序的折扣累积增益。
            idcg: float = sum(1.0 / math.log2(index + 2) for index in range(ideal_hits))
            # nDCG@k 等于实际增益除以理想增益。
            per_k[k]["ndcg"].append(dcg / idcg if idcg else 0.0)
    # metrics 是汇总后的检索指标字典。
    metrics: dict[str, Any] = {
        # sampleSize 是参与检索指标计算的题目数。
        "sampleSize": len(scored),
        # mrr 是首个命中倒数排名的平均值。
        "mrr": mean(reciprocal_ranks),
        # map 是平均精度的平均值。
        "map": mean(average_precisions),
        # snippetInclusiveRecallAt5 是片段命中上界口径的 Recall@5。
        "snippetInclusiveRecallAt5": mean(inclusive_recalls),
        # byK 按 k 保存五项截断指标的平均值。
        "byK": {
            str(k): {name: mean(values) for name, values in per_k[k].items()} for k in ks
        },
    }
    return metrics


def generation_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """计算生成层与端到端指标。

    入参 items：单份报告的题目记录列表。
    出参：指标字典，含正确率、拒答三率、要点覆盖、引用覆盖与代理指标。
    """
    # total 是题目总数，passed 是通过题数。
    total: int = len(items)
    passed: int = sum(1 for item in items if (item.get("judgement") or {}).get("passed"))
    # expect_answer 是应作答题，应拒答题单独统计拒答指标。
    expect_answer: list[dict[str, Any]] = [
        item for item in items if not (item.get("judgement") or {}).get("expectRefusal")
    ]
    # expect_refusal 是应拒答题列表。
    expect_refusal: list[dict[str, Any]] = [
        item for item in items if (item.get("judgement") or {}).get("expectRefusal")
    ]
    # refused_of_answer 是应作答却拒答的题数（误拒）。
    refused_of_answer: int = sum(
        1 for item in expect_answer if (item.get("judgement") or {}).get("refused")
    )
    # refused_of_refusal 是应拒答且正确拒答的题数。
    refused_of_refusal: int = sum(
        1 for item in expect_refusal if (item.get("judgement") or {}).get("refused")
    )
    # answered 是实际作答的题目（未拒答）。
    answered: list[dict[str, Any]] = [
        item for item in items if not (item.get("judgement") or {}).get("refused")
    ]
    # answered_with_sources 是作答且带引用的题数。
    answered_with_sources: int = sum(1 for item in answered if cited_titles(item))
    # point_rates 是应作答题的要点命中率列表。
    point_rates: list[float] = [
        float((item.get("judgement") or {}).get("pointHitRate") or 0.0)
        for item in expect_answer
    ]
    # full_point_coverage 是要点全命中的应作答题数。
    full_point_coverage: int = sum(1 for rate in point_rates if rate >= 1.0)
    # citation_precisions 是逐题引用精确率：引用标题中命中 gold 的比例。
    citation_precisions: list[float] = []
    # 逐题计算引用精确率近似值。
    for item in items:
        # gold 是期望来源集合，cited 是引用标题列表。
        gold: set[str] = set(gold_sources(item))
        cited: list[str] = cited_titles(item)
        # 只对有 gold 且有引用的题目计算。
        if gold and cited:
            citation_precisions.append(
                sum(1 for title in cited if title in gold) / len(cited)
            )
    # route_correct 是实际路线与期望路线一致的题数。
    route_correct: int = sum(
        1
        for item in items
        if (item.get("judgement") or {}).get("actualRoute")
        == (item.get("judgement") or {}).get("expectedRoute")
    )
    # errors 是执行出错的题数（失败原因非空）。
    errors: int = sum(1 for item in items if (item.get("result") or {}).get("failureReason"))
    # ci_low、ci_high 是端到端正确率的 Wilson 95% 置信区间。
    ci_low, ci_high = wilson_interval(passed, total)
    # metrics 是生成层与端到端指标字典。
    metrics: dict[str, Any] = {
        # total、passed 是题目总数与通过数。
        "total": total,
        "passed": passed,
        # e2eAccuracy 是端到端正确率（通过题数除以总题数）。
        "e2eAccuracy": ratio(passed, total),
        # e2eAccuracyCI95 是正确率的 95% 置信区间。
        "e2eAccuracyCI95": [ci_low, ci_high],
        # correctRefusalRate 是正确拒答率：应拒答题中被拒的比例。
        "correctRefusalRate": ratio(refused_of_refusal, len(expect_refusal)),
        # falseRefusalRate 是误拒率：应作答题中被拒的比例。
        "falseRefusalRate": ratio(refused_of_answer, len(expect_answer)),
        # missedRefusalRate 是漏拒率：应拒答题中未被拒的比例。
        "missedRefusalRate": ratio(
            len(expect_refusal) - refused_of_refusal, len(expect_refusal)
        ),
        # refusalSampleSize 与 answerSampleSize 是拒答指标的两个分母。
        "refusalSampleSize": len(expect_refusal),
        "answerSampleSize": len(expect_answer),
        # completenessProxy 是完整性代理：应作答题要点命中率平均值。
        "completenessProxy": mean(point_rates),
        # fullPointCoverageRate 是要点全覆盖率。
        "fullPointCoverageRate": ratio(full_point_coverage, len(expect_answer)),
        # citationCoverageProxy 是引用覆盖代理：作答题中带引用的比例。
        "citationCoverageProxy": ratio(answered_with_sources, len(answered)),
        # citationPrecisionProxy 是引用精确率代理：引用标题命中 gold 的平均比例。
        "citationPrecisionProxy": mean(citation_precisions),
        # ungroundedAnswerRateProxy 是无引用作答率代理，不等于断言级幻觉率。
        "ungroundedAnswerRateProxy": ratio(
            len(answered) - answered_with_sources, len(answered)
        ),
        # routeAccuracy 是意图路线判定准确率。
        "routeAccuracy": ratio(route_correct, total),
        # errorRate 是执行错误率（含超时）。
        "errorRate": ratio(errors, total),
    }
    return metrics


def latency_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """计算端到端耗时指标。

    入参 items：单份报告的题目记录列表。
    出参：耗时均值与 P50、P90、P95、P99、最大值，单位秒。
    """
    # elapsed 是每题端到端耗时列表，单位秒。
    elapsed: list[float] = [float(item.get("elapsedSeconds") or 0.0) for item in items]
    # metrics 是耗时指标字典。
    metrics: dict[str, Any] = {
        # meanSeconds 是平均耗时。
        "meanSeconds": mean(elapsed),
        # p50Seconds、p90Seconds、p95Seconds、p99Seconds 是各分位耗时。
        "p50Seconds": percentile(elapsed, 0.50),
        "p90Seconds": percentile(elapsed, 0.90),
        "p95Seconds": percentile(elapsed, 0.95),
        "p99Seconds": percentile(elapsed, 0.99),
        # maxSeconds 是最大耗时。
        "maxSeconds": max(elapsed) if elapsed else 0.0,
    }
    return metrics


def diagnostics_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总检索 diagnostics 阶段计数。

    入参 items：单份报告的题目记录列表。
    出参：阶段分布与各阶段平均计数、阶段间收敛比例。
    """
    # stages 是每题证据阶段计数字典列表。
    stages: list[dict[str, Any]] = [
        (item.get("judgement") or {}).get("diagnostics") or {} for item in items
    ]
    # stages 只保留有阶段信息的题目。
    stages = [stage for stage in stages if stage]
    # stage_counter 是证据阶段分布计数。
    stage_counter: Counter[str] = Counter(str(stage.get("stage") or "unknown") for stage in stages)
    # count_fields 是要汇总平均值的阶段计数字段。
    count_fields: list[str] = [
        "recallCount",
        "lookupCount",
        "quotaCount",
        "prefilterCount",
        "rerankCount",
        "hitCount",
        "neighborCount",
    ]
    # averages 是各阶段计数的平均值字典。
    averages: dict[str, float] = {
        field: mean([float(stage.get(field) or 0.0) for stage in stages])
        for field in count_fields
    }
    # metrics 是 diagnostics 汇总字典。
    metrics: dict[str, Any] = {
        # sampleSize 是有 diagnostics 的题目数。
        "sampleSize": len(stages),
        # stageDistribution 是证据阶段分布。
        "stageDistribution": dict(stage_counter),
        # averageCounts 是各阶段平均计数。
        "averageCounts": averages,
        # quotaConvergence 是配额后候选占召回候选的平均比例，候选池收敛的近似观察。
        "quotaConvergence": ratio(averages["quotaCount"], averages["recallCount"]),
        # hitConvergence 是最终命中占召回候选的平均比例。
        "hitConvergence": ratio(averages["hitCount"], averages["recallCount"]),
        # emptyHitRate 是最终命中为 0 的题目比例（空结果率近似）。
        "emptyHitRate": ratio(
            sum(1 for stage in stages if not stage.get("hitCount")), len(stages)
        ),
    }
    return metrics


def category_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """按题号类别计算通过率。

    入参 items：单份报告的题目记录列表。
    出参：类别到 {total, passed, accuracy, ci95} 的字典。
    """
    # grouped 按类别收集题目记录。
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    # 逐题按类别前缀分组。
    for item in items:
        grouped[category_of(str(item.get("id") or ""))].append(item)
    # metrics 是各类别指标字典。
    metrics: dict[str, Any] = {}
    # 逐类别计算通过率与置信区间。
    for category, group in sorted(grouped.items()):
        # total 是该类别题数，passed 是通过数。
        total: int = len(group)
        passed: int = sum(
            1 for item in group if (item.get("judgement") or {}).get("passed")
        )
        # ci_low、ci_high 是该类别通过率的 Wilson 95% 置信区间。
        ci_low, ci_high = wilson_interval(passed, total)
        metrics[category] = {
            "total": total,
            "passed": passed,
            "accuracy": ratio(passed, total),
            "ci95": [ci_low, ci_high],
        }
    return metrics


def repeat_metrics(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """多份报告时计算重复运行稳定性与 pass^k。

    入参 reports：多份测评报告字典列表。
    出参：重复题数、各题通过次数分布、全部通过比例（pass^k 近似）与正确率方差。
    """
    # by_id 按题号收集多次运行的通过标记。
    by_id: dict[str, list[bool]] = defaultdict(list)
    # 逐份报告逐题登记通过标记。
    for report in reports:
        for item in report.get("items") or []:
            by_id[str(item.get("id") or "")].append(
                bool((item.get("judgement") or {}).get("passed"))
            )
    # repeated 只保留运行次数大于 1 的题目。
    repeated: dict[str, list[bool]] = {
        qid: marks for qid, marks in by_id.items() if len(marks) > 1
    }
    # accuracies 是每份报告的端到端正确率列表。
    accuracies: list[float] = []
    # 逐份报告计算正确率。
    for report in reports:
        # items 是该报告题目列表。
        items: list[dict[str, Any]] = report.get("items") or []
        accuracies.append(
            ratio(
                sum(1 for item in items if (item.get("judgement") or {}).get("passed")),
                len(items),
            )
        )
    # metrics 是重复运行指标字典。
    metrics: dict[str, Any] = {
        # reportCount 是报告份数。
        "reportCount": len(reports),
        # repeatedQuestionCount 是重复运行的题目数。
        "repeatedQuestionCount": len(repeated),
        # passAllRate 是重复题中每次都通过的比例，近似 pass^k。
        "passAllRate": ratio(
            sum(1 for marks in repeated.values() if all(marks)), len(repeated)
        ),
        # accuracyMean 与 accuracyStd 是多份报告正确率的均值与标准差。
        "accuracyMean": mean(accuracies),
        "accuracyStd": statistics.pstdev(accuracies) if len(accuracies) > 1 else 0.0,
    }
    return metrics


# UNAVAILABLE 是现有报告不能计算的指标清单：指标名到所缺数据说明。
UNAVAILABLE: list[tuple[str, str]] = [
    ("候选池 Recall@k / Precision@k（真口径）", "报告只存最终引用顺序，需服务端下发候选池排序与 gold 元素标识"),
    ("候选池收敛率 pool/total", "需资料库元素总数与过滤后候选数，报告只有阶段计数"),
    ("ANN 召回损失", "需同一查询的暴力检索结果做对照"),
    ("Context Precision / Context Recall（RAGAS）", "需 LLM judge 逐块判定相关性，并量化 judge 与人工一致率"),
    ("Faithfulness / 幻觉率（断言级）", "需答案断言拆分与逐条证据标注"),
    ("Answer Relevancy / Correctness（语义）", "需标准答案文本与语义判定（LLM judge 或人工）"),
    ("Citation Precision / Recall（断言级）", "需断言与引用的一一对应标注"),
    ("Noise / Counterfactual Robustness", "需构造混入无关块、错误信息的对抗题集"),
    ("否定式前提处理", "需专门题型标注"),
    ("多轮一致性 / 指代消解 / 长对话衰减", "需多轮会话题集，现有题集为单轮独立会话"),
    ("引用可验证率", "需点击引用打开原文的自动化校验结果"),
    ("Agent TSR / pass^k / 工具选择与参数准确率", "需任务题集与工具调用轨迹、参数标注"),
    ("安全类（注入、越狱、PII、越权）", "需安全攻击题集与权限矩阵用例"),
    ("TTFT / TPOT / QPS / 并发 P99", "需流式首字时间与压测数据，报告只有整题耗时"),
    ("成本类", "需 token 用量与模型单价，报告未记录 token"),
    ("用户体验类（采纳率、CSAT、留存）", "需真实用户行为与反馈数据"),
    ("数据与索引质量类", "需解析任务统计、元素表与索引状态查询"),
    ("鲁棒性类（改写、错别字、跨语言）", "需对同一题生成变体题集"),
    ("标注一致性 / dev-test gap", "需双人标注与独立测试集划分"),
]


def pct(value: float) -> str:
    """把比例格式化为百分比字符串。

    入参 value：0 到 1 的比例。
    出参：如 76.7% 的字符串。
    """
    # 保留一位小数。
    return f"{value * 100:.1f}%"


def render_markdown(
    report_paths: list[str],
    retrieval: dict[str, Any],
    generation: dict[str, Any],
    latency: dict[str, Any],
    diagnostics: dict[str, Any],
    categories: dict[str, Any],
    repeat: dict[str, Any],
    ks: list[int],
) -> str:
    """把指标字典渲染为 Markdown 报告。

    入参 report_paths：输入报告路径列表。
    入参 retrieval：检索层指标。
    入参 generation：生成层与端到端指标。
    入参 latency：耗时指标。
    入参 diagnostics：阶段计数汇总。
    入参 categories：分类别指标。
    入参 repeat：重复运行指标。
    入参 ks：k 值列表。
    出参：Markdown 文本。
    """
    # lines 逐行拼装报告。
    lines: list[str] = []
    lines.append("# 随应AI问答测评指标报告")
    lines.append("")
    lines.append(f"- 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"- 输入报告：{', '.join(report_paths)}")
    lines.append(
        "- 口径说明：检索排序指标按最终引用来源顺序计算，是近似口径；"
        "断言级指标为代理指标，见各表标注。"
    )
    lines.append("")
    lines.append("## 一、端到端与生成层")
    lines.append("")
    lines.append("| 指标 | 值 | 样本 |")
    lines.append("| --- | --- | --- |")
    # ci 是正确率置信区间下限与上限。
    ci: list[float] = generation["e2eAccuracyCI95"]
    lines.append(
        f"| E2E 正确率 | {pct(generation['e2eAccuracy'])}"
        f"（95% CI {pct(ci[0])}–{pct(ci[1])}） | {generation['passed']}/{generation['total']} |"
    )
    lines.append(
        f"| 正确拒答率 | {pct(generation['correctRefusalRate'])} | 应拒答 {generation['refusalSampleSize']} 题 |"
    )
    lines.append(
        f"| 误拒率 | {pct(generation['falseRefusalRate'])} | 应作答 {generation['answerSampleSize']} 题 |"
    )
    lines.append(
        f"| 漏拒率 | {pct(generation['missedRefusalRate'])} | 应拒答 {generation['refusalSampleSize']} 题 |"
    )
    lines.append(f"| 完整性代理（要点命中率均值） | {pct(generation['completenessProxy'])} | 应作答题 |")
    lines.append(f"| 要点全覆盖率 | {pct(generation['fullPointCoverageRate'])} | 应作答题 |")
    lines.append(f"| 引用覆盖代理（作答带引用） | {pct(generation['citationCoverageProxy'])} | 作答题 |")
    lines.append(f"| 引用精确率代理 | {pct(generation['citationPrecisionProxy'])} | 有引用题 |")
    lines.append(
        f"| 无引用作答率代理（非断言级幻觉率） | {pct(generation['ungroundedAnswerRateProxy'])} | 作答题 |"
    )
    lines.append(f"| 路线准确率 | {pct(generation['routeAccuracy'])} | 全部题 |")
    lines.append(f"| 执行错误率（含超时） | {pct(generation['errorRate'])} | 全部题 |")
    lines.append("")
    lines.append("## 二、检索层（最终引用顺序近似口径）")
    lines.append("")
    lines.append(f"参与计算题目：{retrieval['sampleSize']}（有期望来源的题目）")
    lines.append("")
    lines.append("| k | Recall@k | Precision@k | Hit Rate@k | Coverage@k | nDCG@k |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    # 逐个 k 输出一行截断指标。
    for k in ks:
        # row 是该 k 的五项指标。
        row: dict[str, float] = retrieval["byK"][str(k)]
        lines.append(
            f"| {k} | {pct(row['recall'])} | {pct(row['precision'])} | "
            f"{pct(row['hit'])} | {pct(row['coverage'])} | {pct(row['ndcg'])} |"
        )
    lines.append("")
    lines.append(
        f"- 片段命中上界 Recall@5：{pct(retrieval['snippetInclusiveRecallAt5'])}"
        "（引用片段含全部要点但标题与期望不符时按命中计，严格标题口径见上表）"
    )
    lines.append(f"- MRR：{retrieval['mrr']:.3f}")
    lines.append(f"- MAP：{retrieval['map']:.3f}")
    lines.append("")
    lines.append("## 三、分类别通过率")
    lines.append("")
    lines.append("| 类别 | 通过/总数 | 通过率 | 95% CI |")
    lines.append("| --- | --- | --- | --- |")
    # 逐类别输出一行。
    for category, metric in categories.items():
        # cat_ci 是该类别通过率置信区间。
        cat_ci: list[float] = metric["ci95"]
        lines.append(
            f"| {category} | {metric['passed']}/{metric['total']} | "
            f"{pct(metric['accuracy'])} | {pct(cat_ci[0])}–{pct(cat_ci[1])} |"
        )
    lines.append("")
    lines.append("## 四、延迟（整题端到端，秒）")
    lines.append("")
    lines.append(
        f"均值 {latency['meanSeconds']:.1f}，P50 {latency['p50Seconds']:.1f}，"
        f"P90 {latency['p90Seconds']:.1f}，P95 {latency['p95Seconds']:.1f}，"
        f"P99 {latency['p99Seconds']:.1f}，最大 {latency['maxSeconds']:.1f}。"
        "首字时间 TTFT 报告未记录，不能由此推出。"
    )
    lines.append("")
    lines.append("## 五、检索阶段计数（diagnostics 平均）")
    lines.append("")
    lines.append(f"有 diagnostics 的题目：{diagnostics['sampleSize']}")
    lines.append(f"阶段分布：{diagnostics['stageDistribution']}")
    # averages 是各阶段平均计数。
    averages: dict[str, float] = diagnostics["averageCounts"]
    lines.append(
        "平均计数：召回 {recallCount:.1f}，配额后 {quotaCount:.1f}，"
        "预过滤后 {prefilterCount:.1f}，精排 {rerankCount:.1f}，"
        "最终命中 {hitCount:.1f}，邻居补入 {neighborCount:.1f}。".format(**averages)
    )
    lines.append(
        f"配额收敛比（配额后/召回）{pct(diagnostics['quotaConvergence'])}，"
        f"命中收敛比（命中/召回）{pct(diagnostics['hitConvergence'])}，"
        f"空命中率 {pct(diagnostics['emptyHitRate'])}。"
    )
    lines.append("")
    # 多份报告时输出重复运行稳定性。
    if repeat["reportCount"] > 1:
        lines.append("## 六、重复运行稳定性")
        lines.append("")
        lines.append(
            f"报告 {repeat['reportCount']} 份，重复题 {repeat['repeatedQuestionCount']} 道，"
            f"每次都通过比例（pass^k 近似）{pct(repeat['passAllRate'])}，"
            f"正确率均值 {pct(repeat['accuracyMean'])}，标准差 {pct(repeat['accuracyStd'])}。"
        )
        lines.append("")
    lines.append("## 现有报告不能计算的指标")
    lines.append("")
    lines.append("| 指标 | 还缺什么数据 |")
    lines.append("| --- | --- |")
    # 逐项列出不能计算的指标与所缺数据。
    for name, missing in UNAVAILABLE:
        lines.append(f"| {name} | {missing} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    """脚本入口：读报告、算指标、写 Markdown 与可选 JSON。

    出参：进程退出码，0 表示成功。
    """
    # parser 是命令行参数解析器。
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description="从 eval_qa.py 的 JSON 报告计算测评指标"
    )
    # reports 是位置参数：一份或多份测评报告 JSON 路径。
    parser.add_argument("reports", nargs="+", help="eval 报告 JSON 路径，可多份")
    # --ks 指定要计算的 k 值，逗号分隔。
    parser.add_argument("--ks", default="1,3,5,8,10", help="k 值列表，逗号分隔")
    # --out 指定 Markdown 报告输出路径，默认打印到标准输出。
    parser.add_argument("--out", default="", help="Markdown 指标报告输出路径")
    # --json-out 指定 JSON 指标输出路径。
    parser.add_argument("--json-out", default="", help="JSON 指标文件输出路径")
    # args 是解析后的参数对象。
    args: argparse.Namespace = parser.parse_args()
    # ks 是解析后的 k 值列表，过滤非正数。
    ks: list[int] = [int(part) for part in args.ks.split(",") if int(part) > 0]
    # reports_data 是读入的报告字典列表。
    reports_data: list[dict[str, Any]] = []
    # 逐份读取报告 JSON。
    for path_text in args.reports:
        # path 是报告文件路径。
        path: Path = Path(path_text)
        reports_data.append(json.loads(path.read_text(encoding="utf-8")))
    # items 取最后一份报告的题目做主指标，多份时另算重复稳定性。
    items: list[dict[str, Any]] = reports_data[-1].get("items") or []
    # retrieval、generation、latency、diagnostics、categories、repeat 是六组指标。
    retrieval: dict[str, Any] = retrieval_metrics(items, ks)
    generation: dict[str, Any] = generation_metrics(items)
    latency: dict[str, Any] = latency_metrics(items)
    diagnostics: dict[str, Any] = diagnostics_metrics(items)
    categories: dict[str, Any] = category_metrics(items)
    repeat: dict[str, Any] = repeat_metrics(reports_data)
    # markdown 是渲染好的指标报告文本。
    markdown: str = render_markdown(
        args.reports, retrieval, generation, latency, diagnostics, categories, repeat, ks
    )
    # 指定输出路径时写文件，否则打印。
    if args.out:
        Path(args.out).write_text(markdown, encoding="utf-8")
        print(f"指标报告已生成：{args.out}")
    else:
        print(markdown)
    # 指定 JSON 输出时写结构化指标。
    if args.json_out:
        # payload 是结构化指标字典。
        payload: dict[str, Any] = {
            "reports": args.reports,
            "retrieval": retrieval,
            "generation": generation,
            "latency": latency,
            "diagnostics": diagnostics,
            "categories": categories,
            "repeat": repeat,
            "unavailable": [
                {"metric": name, "missingData": missing} for name, missing in UNAVAILABLE
            ],
        }
        Path(args.json_out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"指标 JSON 已生成：{args.json_out}")
    return 0


# 直接运行脚本时执行 main 并以其返回值退出。
if __name__ == "__main__":
    raise SystemExit(main())

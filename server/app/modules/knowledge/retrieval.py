"""知识库检索接入（knowledge.retrieval）。

依据 docs/serve/retrieval-plan.md 六项拍板与
docs/serve/knowledge-routing-arch.md 路由整改：聊天默认先
检索探测，企业资料是否相关只由本模块的相关性分数裁决，
不靠意图分类猜资料主题。Milvus 单独服务放 GPU 机、BM25
进程内 rank-bm25 加 jieba、重排序透明降级、双路各召回
40 精排取 8、语义缓存本期不做。MySQL 为唯一事实来源，
Milvus 与 BM25 为可重建派生索引；权限过滤在召回层前置，
无权内容不进大模型上下文；表格图片摘要供检索、原件供
引用。Neo4j 本期不用。
"""

# asyncio：同步 Milvus SDK 放线程池、worker 循环
import asyncio
# logging：检索与索引日志只记标识与计数，不记资料正文与密钥
import logging
# re：引用编号校验与分词兜底
import re
# datetime/timezone：UTC 时间
from datetime import datetime, timezone

# httpx：向量与重排序模型 HTTP 调用
import httpx
# SQLAlchemy 查询与更新
from sqlalchemy import func, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置：Milvus 地址与检索参数
from app.core.config import get_settings
# 数据库会话工厂，worker 独立短事务
from app.core.database import async_session_factory
# 账号域用户模型，判权入参类型
from app.modules.auth.models import User
# 本域数据模型
from app.modules.knowledge.models import (
    Document,
    DocumentElement,
    DocumentVisibilityRole,
    DocumentVisibilityUser,
)
# 模型类型判定与接口地址拼装纯逻辑
from app.modules.models.model_capabilities import (
    embedding_dimensions_from_params,
    embeddings_url,
    model_type_from_params,
    rerank_url,
)
# 模型域数据模型与 Key 解密、地址复检
from app.modules.models.models import ModelConfig
from app.modules.models.service import (
    decrypt_model_key,
    validate_saved_model_base_url,
)
# 权限域判权：员工角色与个人授权
from app.modules.permissions import service as permissions_service

# 本模块日志器
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()
# BM25 内存索引缓存：键为可见集合指纹，值为 (元素标识列表, BM25 对象, 文本列表)
_bm25_cache: dict = {}


def _now() -> datetime:
    """当前 UTC 时间，库表存 naive UTC。返回值：naive datetime。"""
    # 去时区与既有库表口径一致
    return datetime.now(timezone.utc).replace(tzinfo=None)


def tokenize(
    # 待分词文本
    text: str,
) -> list[str]:
    """中文分词：jieba 优先，缺失时字级加词级兜底。

    入参：text 原文。返回值：小写词元列表，过滤空白与单字
    标点；型号等字母数字串整段保留，保证专名精确召回。
    """
    # 空文本无词元
    if not text:
        return []
    try:
        # jieba 精确模式分词，锁版依赖
        import jieba

        # 分词并归一化
        tokens = [item.strip().lower() for item in jieba.lcut(text)]
    except Exception:
        # 兜底：字母数字串整段、中文逐字加双字组合
        tokens = re.findall(r"[a-z0-9][a-z0-9\-_./]*", text.lower())
        # 中文连续段
        for segment in re.findall(r"[\u4e00-\u9fff]+", text):
            tokens.extend(list(segment))
            tokens.extend(
                segment[index:index + 2]
                for index in range(len(segment) - 1)
            )
    # 过滤空与纯标点
    return [
        token for token in tokens
        if token and re.search(r"[a-z0-9\u4e00-\u9fff]", token)
    ]


def element_index_text(
    # 解析元素行
    element: DocumentElement,
) -> str:
    """组装元素向量化与 BM25 共用索引文本。

    入参：element 元素。返回值：章节路径加正文或摘要图注；
    表格图片用摘要加图注不向量化整表全部单元格，正文用
    原文。空文本返回空串，调用方跳过不建索引。
    """
    # 章节路径前缀，脱离上下文也能判相关性
    parts: list[str] = []
    if element.section_path:
        parts.append(element.section_path)
    # 表格图片：摘要加图注，摘要未就绪先用图注与原文兜底
    if element.element_type in ("table", "image"):
        if element.summary:
            parts.append(element.summary)
        if element.caption:
            parts.append(element.caption)
        if not element.summary and element.content:
            parts.append(element.content[:2000])
    else:
        # 正文标题列表公式：原文
        if element.content:
            parts.append(element.content)
        if element.caption:
            parts.append(element.caption)
    # 合并去空白
    return "\n".join(part.strip() for part in parts if part and part.strip())


def split_index_chunks(
    # 索引文本
    text: str,
    # 单块最大字符数
    max_chars: int = 800,
    # 相邻块重叠字符数
    overlap: int = 100,
) -> list[str]:
    """超长文本拆子块向量化，命中回查原元素。

    入参：text 文本、max_chars 单块上限、overlap 重叠。
    返回值：子块列表；短文本单块，长文本按字符窗口拆分
    并保留重叠防语义切断。
    """
    # 短文本直接单块
    if len(text) <= max_chars:
        return [text] if text else []
    # 子块列表与步长
    chunks: list[str] = []
    step = max(1, max_chars - overlap)
    # 窗口滑动拆分
    for start in range(0, len(text), step):
        chunk = text[start:start + max_chars]
        if chunk:
            chunks.append(chunk)
        if start + max_chars >= len(text):
            break
    return chunks


def validate_citations(
    # 模型回答正文，含 [1] 形式引用编号
    content: str,
    # 本次召回出处总数，编号从 1 起
    source_count: int,
) -> tuple[str, list[int]]:
    """引用校验：编号必须对应真实召回元素。

    入参：content 回答、source_count 出处数。
    返回值：(清洗后正文, 无效编号列表)；越界编号移除并
    记录，不原样输出指向不存在或无权资料的引用。
    """
    # 无效编号收集
    invalid: list[int] = []

    def _replace(
        # 正则匹配对象
        match: re.Match,
    ) -> str:
        """单个引用编号替换：有效保留、无效移除并记录。"""
        # 编号整数
        number = int(match.group(1))
        if 1 <= number <= source_count:
            return match.group(0)
        invalid.append(number)
        return ""

    # 逐个校验 [数字] 引用
    cleaned = re.sub(r"\[(\d+)\]", _replace, content)
    return cleaned, invalid


def _normalize_claim_number(
    # 原始数字文本，可带千分位逗号与小数
    raw: str,
) -> str:
    """归一化数字文本供证据比对。

    入参：raw 原始数字。返回值：去千分位、去多余前导零与
    小数尾零后的规范文本，如 4,096 与 4096.0 都归一为
    4096，避免同一数值因写法不同被误拦。
    """
    # 去千分位逗号
    text = raw.replace(",", "")
    if "." in text:
        # 小数去尾零，整数部分去前导零
        integer, fraction = text.split(".", 1)
        fraction = fraction.rstrip("0")
        integer = integer.lstrip("0") or "0"
        return integer + ("." + fraction if fraction else "")
    # 整数去前导零
    return text.lstrip("0") or "0"


def _chinese_number_value(
    # 中文数字文本，如六十四、四千零九十六
    text: str,
) -> int | None:
    """把简单中文整数转成阿拉伯整数，无法解析返回 None。

    入参：text 中文数字。返回值：整数或 None。只处理
    零到亿的常规写法，供「六十四点」这类中文数字声明与
    证据中的阿拉伯数字互相比对；解析不了不猜测。
    """
    # 中文数字字符映射
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2,
              "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9}
    # 小单位与大单位映射
    small_units = {"十": 10, "百": 100, "千": 1000}
    big_units = {"万": 10000, "亿": 100000000}
    # 累计结果、当前节值与待乘数字
    total = 0
    section = 0
    pending: int | None = None
    for char in text:
        if char in digits:
            pending = digits[char]
        elif char in small_units:
            # 十位省略一时按一十处理，如十四
            section += (pending if pending is not None else 1) * small_units[char]
            pending = None
        elif char in big_units:
            section += pending or 0
            total += (section or 1) * big_units[char]
            section = 0
            pending = None
        else:
            return None
    return total + section + (pending or 0)


def _extract_claim_numbers(
    # 待抽取文本，已移除型号串与引用编号
    text: str,
) -> list[str]:
    """抽取文本中的数字声明并归一化。

    入参：text 文本。返回值：归一化数字文本列表（保序去重
    由调用方处理）。阿拉伯数字全抽；中文数字只抽带量词
    的，如六十四点、三年，避免「一下、一般」等日常用语
    被误判为数值声明。
    """
    # 全角数字与小数点转半角，统一抽取口径
    normalized = text.translate(str.maketrans(
        "０１２３４５６７８９．％", "0123456789.%"
    ))
    # 阿拉伯数字：千分位写法优先整体匹配
    numbers = [
        _normalize_claim_number(raw)
        for raw in re.findall(
            r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", normalized
        )
    ]
    # 中文数字加量词：点个台条项倍页年月日元米秒分时
    for raw in re.findall(
        r"[零〇一二两三四五六七八九十百千万亿]+"
        r"(?=[点个台条项倍页年月日元米秒分时%])",
        normalized,
    ):
        value = _chinese_number_value(raw)
        if value is not None:
            numbers.append(str(value))
    return numbers



def _number_unit_variants(
    # 待抽取文本，可含 KB/MB/GB/字节等容量单位
    text: str,
) -> set[str]:
    """生成容量数字的单位等价变体集合供证据比对。

    入参：text 文本。返回值：归一化数字文本集合。证据写
    50KB、回答换算成 51200 字节是合法表达，不应误拦；
    故对带容量单位的数字同时生成字节、KB、MB 三种口径
    （1024 与 1000 两种进制都生成），比对时任一命中即
    视为同一数值。无单位数字不生成变体，防数值本身被
    放宽。
    """
    # 容量单位到字节的倍率，1024 进制为主
    factors = {"b": 1, "字节": 1, "kb": 1024, "k": 1024,
               "mb": 1024 ** 2, "m": 1024 ** 2,
               "gb": 1024 ** 3, "g": 1024 ** 3}
    # 变体集合
    variants: set[str] = set()
    for raw, unit in re.findall(
        r"(\d+(?:\.\d+)?)\s*(KB|MB|GB|字节|B|K|M|G)\b",
        text, flags=re.IGNORECASE,
    ):
        # 当前数值与单位倍率
        value = float(raw)
        factor = factors[unit.lower()]
        # 字节口径与 KB、MB 口径，两种进制各一份
        for base in (1024, 1000):
            scale = factor if base == 1024 else {
                "b": 1, "字节": 1, "kb": 1000, "k": 1000,
                "mb": 1000 ** 2, "m": 1000 ** 2,
                "gb": 1000 ** 3, "g": 1000 ** 3,
            }[unit.lower()]
            byte_value = value * scale
            for divisor in (1, base, base ** 2):
                converted = byte_value / divisor
                if converted == int(converted):
                    variants.add(str(int(converted)))
                else:
                    variants.add(
                        _normalize_claim_number(str(converted))
                    )
    return variants


def salvage_grounded_answer(
    # 模型回答正文，校验未通过的原文
    content: str,
    # 本次证据原文列表
    evidence_texts: list[str],
    # 用户问题原文
    question_text: str = "",
) -> str:
    """挽救回答中有依据的句子，整答不因一句无依据全弃。

    入参：content 回答、evidence_texts 证据、question_text
    问题。返回值：只保留逐句校验通过句子的文本，无可
    保留句子返回空串。规格表式回答常一句合法一句越界，
    全弃会把有资料的问题答成不知道；逐句挽救后由调用
    方明示部分内容已省略，出处只挂保留部分。
    """
    # 按句末标点切分并保留标点，逐句校验
    parts = re.split(r"(?<=[。；;])", content)
    # 保留句收集
    kept = [
        part.strip() for part in parts
        if part.strip()
        and not validate_answer_claims(
            part, evidence_texts, question_text
        )
    ]
    return "".join(kept)


def validate_answer_claims(
    # 模型回答正文
    content: str,
    # 本次证据原文列表，模型实际看到的出处文本
    evidence_texts: list[str],
    # 用户问题原文，问题里已给的数字型号允许复述
    question_text: str = "",
) -> list[str]:
    """校验回答中的数字与型号是否在证据或问题中出现。

    入参：content 回答、evidence_texts 证据原文列表、
    question_text 用户问题。返回值：无依据声明列表，空表
    示全部有据。规则：型号串（字母数字混合，如 Q06HCPU、
    S7-1200）与数字（含中文数字加量词）逐个与证据加问题
    比对；引用编号 [1] 与行首列表序号不算声明；型号比对
    忽略大小写与连字符空格，数字比对忽略千分位与尾零。
    这是防编造的确定性护栏：相关性分数只能保证召回沾边，
    保证不了模型不把沾边片段里的数字安到别的型号上，
    故回答落库前再逐个核对硬声明。
    """
    # 允许来源：问题加全部证据原文
    allowed_text = question_text + "\n" + "\n".join(evidence_texts)
    # 回答先去掉引用编号与行首列表序号，不算数值声明；
    # 「第N页」是出处定位不是资料数值声明，同样去掉，
    # 否则模型标注页码会被误拦（2026-12-28 实测）
    cleaned = re.sub(r"\[\d+\]", "", content)
    cleaned = re.sub(r"第\s*\d+\s*页", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*\d+[.、)]\s*", "", cleaned)
    # 型号串正则：字母开头、含字母数字与连字符斜杠
    model_pattern = r"[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*"
    # 允许文本压紧形态：小写去空格连字符斜杠下划线逗号，
    # 型号写法差异（Q06-CCPU-V 与 Q06CCPU-V）不误拦
    allowed_compact = re.sub(
        r"[\s\-/_ ,，]", "", allowed_text.lower()
    )
    # 无依据声明收集，保序去重
    invalid: list[str] = []
    for token in re.findall(model_pattern, cleaned):
        # 只校验含数字的型号串，纯英文词不算硬声明
        if not any(char.isdigit() for char in token):
            continue
        if len(token) < 3:
            continue
        compact = re.sub(r"[\s\-/_ ,，]", "", token.lower())
        if compact not in allowed_compact and token not in invalid:
            invalid.append(token)
    # 数字校验前移除型号串，型号里的数字不单独算声明，
    # 证据侧同样移除，防拿型号内数字冒充数值依据
    answer_numeric = re.sub(model_pattern, " ", cleaned)
    allowed_numeric = re.sub(model_pattern, " ", allowed_text)
    # 允许数字集合，含单位等价变体：证据写 50KB、回答写
    # 51200 字节或 0.05MB 是同一数值，不误拦；变体只做
    # 1024 与 1000 两种进制换算，不放宽数值本身
    allowed_numbers = set(_extract_claim_numbers(allowed_numeric))
    allowed_numbers |= _number_unit_variants(allowed_numeric)
    for number in _extract_claim_numbers(answer_numeric):
        variants = {number} | _number_unit_variants(answer_numeric)
        if not variants & allowed_numbers and number not in invalid:
            invalid.append(number)
    # 同句共现校验：型号与数字各自在证据里出现还不够，
    # 防把 I/O 模块的 64 点安到 CPU 型号上。配对按最近
    # 型号原则：每个数字只与同句中离它最近的前置型号
    # 配对（无前置型号时与最近的后置型号配对），不再把
    # 一句里多个型号与多个数字交叉配对——规格表式回答
    # 「1211C 为 50KB，1214C 为 100KB」交叉配对会把
    # 1211C+100、1214C+50 误判无依据（2026-12-28 实测
    # S7-1200 工作存储器有资料却被整答拦截）
    for sentence in re.split(r"[。；;\n]", cleaned):
        # 本句型号串位置表：(起始位置, 型号原文)
        model_spans = [
            (match.start(), match.group())
            for match in re.finditer(model_pattern, sentence)
            if any(char.isdigit() for char in match.group())
            and len(match.group()) >= 3
        ]
        if not model_spans:
            continue
        # 数字位置表：型号串先以等长空格遮蔽再抽数字，
        # 型号内数字不单独成声明，位置保持不变
        masked = re.sub(
            model_pattern,
            lambda match: " " * len(match.group()),
            sentence,
        )
        for match in re.finditer(
            r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?",
            masked,
        ):
            # 当前数字归一化文本与位置
            number = _normalize_claim_number(match.group())
            # 最近前置型号优先，无前置取最近后置型号
            preceding = [
                item for item in model_spans if item[0] < match.start()
            ]
            token = (
                preceding[-1][1] if preceding else model_spans[0][1]
            )
            compact = re.sub(r"[\s\-/_ ,，]", "", token.lower())
            # 任一证据片段同时含该型号与该数字（含单位
            # 等价变体）才放行；型号与数字分属不同片段的
            # 合法跨片段综合靠上方最近配对加下方整答挽救
            # 兜底，不在此放宽到同文档共现，防沾边数字安
            # 到别型号上
            grounded = any(
                compact in re.sub(r"[\s\-/_ ,，]", "", text.lower())
                and (
                    {number} | _number_unit_variants(sentence)
                ) & (
                    set(_extract_claim_numbers(
                        re.sub(model_pattern, " ", text)
                    )) | _number_unit_variants(text)
                )
                for text in evidence_texts
            )
            claim = token + "+" + number
            if not grounded and claim not in invalid:
                invalid.append(claim)
    return invalid


def fuse_rankings(
    # 向量召回元素标识有序列表
    vector_ids: list[str],
    # BM25 召回元素标识有序列表
    bm25_ids: list[str],
) -> list[tuple[str, float]]:
    """双路召回 RRF 融合排序，重排序降级时也用此序。

    入参：两路有序标识。返回值：(标识, 融合分) 按分降序；
    RRF 只看名次不看原始分数量纲，双路都命中自然靠前。
    """
    # 融合分累加表
    scores: dict[str, float] = {}
    # 两路分别按名次计分，常数 60 为 RRF 通用平滑值
    for ranking in (vector_ids, bm25_ids):
        for index, element_id in enumerate(ranking):
            scores[element_id] = scores.get(element_id, 0.0) + 1.0 / (
                60 + index + 1
            )
    # 按分降序返回
    return sorted(scores.items(), key=lambda item: item[1], reverse=True)


def milvus_search_ef(
    # Milvus 本次搜索返回条数上限，即 HNSW 的 k
    limit: int,
) -> int:
    """计算 Milvus HNSW 搜索参数 ef，随返回条数自适应。

    入参：limit 本次搜索 limit，也就是 Milvus 报错口径中的
    k。返回值：ef 整数。Milvus 要求 ef 必须大于 k；向量
    召回为子块去重会请求 top_k*2 条，若 ef 固定 64，k=80
    时直接报 ef should be larger than k 并使整路召回失败。
    因此 ef 取至少 128 与 limit*2 的较大值，召回规模调整
    时自动跟随，不再依赖人工同步改常量。
    """
    # 128 保证当前及较小召回有足够候选宽度，limit*2 保证
    # 大召回时 ef 始终严格大于 k
    return max(128, limit * 2)


def prefilter_candidates(
    # 候选命中字典列表，含 vectorScore 与 bm25Norm
    candidates: list[dict],
    # 向量余弦预过滤下限
    vector_min_score: float,
) -> list[dict]:
    """精排前预过滤：无关候选不送重排序模型。

    入参：candidates 候选、vector_min_score 向量下限。
    返回值：保留候选。规则：向量余弦达到下限保留；向量略
    低但 BM25 强命中（归一化不低于 0.5 且向量不低于 0.35）
    也保留，照顾型号、条款号等字面精确查询。默认检索探测
    下普通问题大多在此被滤掉，不产生精排调用成本。
    """
    # 逐条按向量与 BM25 强度保留
    return [
        item for item in candidates
        if float(item.get("vectorScore") or 0.0) >= vector_min_score
        or (
            float(item.get("bm25Norm") or 0.0) >= 0.5
            and float(item.get("vectorScore") or 0.0) >= 0.35
        )
    ]


def evidence_gate(
    # 候选命中字典列表，精排后 score 为相关性分
    candidates: list[dict],
    # 精排是否生效
    reranked: bool,
    # 精排使用阈值
    relevance_threshold: float,
    # 弱证据阈值
    weak_threshold: float,
    # 精排降级时向量余弦使用下限
    degraded_vector_min_score: float,
    # 进上下文条数上限
    final_top_k: int,
) -> tuple[str, list[dict], str, float]:
    """证据门槛裁决：相关性分数决定用不用企业资料。

    入参：candidates 候选、reranked 精排是否生效、三档阈
    值、final_top_k 条数上限。返回值：(status, hits,
    evidence_level, top_score)，status 为 ok/no_evidence，
    evidence_level 为 strong/weak/none。规则：精排生效时逐
    条过滤，达到使用阈值才进上下文；最高分只到弱阈值判
    weak；精排降级时改用更高的向量余弦下限逐条过滤，达
    不到不拿融合序冒充相关性。
    """
    # 无候选直接无证据
    if not candidates:
        return "no_evidence", [], "none", 0.0
    if reranked:
        # 精排最高分与逐条过滤后的强证据
        top_score = max(float(item.get("score") or 0.0) for item in candidates)
        strong = [
            item for item in candidates
            if float(item.get("score") or 0.0) >= relevance_threshold
        ]
        if strong:
            # 已有强证据时纳入略低于使用阈值的支持片段
            # （下限为使用阈值减 0.15 且不低于弱阈值）：
            # 规格表常拆成多个元素，关键行精排分可能只
            # 到 0.2，只取强片段会缺数值行、模型答完又被
            # 数字校验整答拦截。弱证据单独出现仍不用，
            # 门槛裁决不变，数字型号校验继续兜底防编造
            support_floor = max(
                weak_threshold, relevance_threshold - 0.15
            )
            hits = [
                item for item in candidates
                if float(item.get("score") or 0.0) >= support_floor
            ][:final_top_k]
            return "ok", hits, "strong", top_score
        # 弱相关：有点关系但不足以作答依据，明示不用
        if top_score >= weak_threshold:
            return "no_evidence", [], "weak", top_score
        return "no_evidence", [], "none", top_score
    # 精排降级：向量余弦逐条过滤，门槛高于预过滤下限
    top_score = max(
        float(item.get("vectorScore") or 0.0) for item in candidates
    )
    strong = [
        item for item in candidates
        if float(item.get("vectorScore") or 0.0)
        >= degraded_vector_min_score
    ]
    if strong:
        # 降级同理：已有强片段时纳入下限减 0.10 的支持
        # 片段补齐规格表行，单独弱片段仍判无足够依据
        hits = [
            item for item in candidates
            if float(item.get("vectorScore") or 0.0)
            >= degraded_vector_min_score - 0.10
        ][:final_top_k]
        return "ok", hits, "strong", top_score
    if top_score >= degraded_vector_min_score - 0.15:
        return "no_evidence", [], "weak", top_score
    return "no_evidence", [], "none", top_score


async def pick_company_model(
    # 数据库会话
    session: AsyncSession,
    # 目标类型 embedding/reranker/chat
    target_type: str,
) -> ModelConfig | None:
    """取公司指定模型，按类型隔离防选错。

    入参：session 会话、target_type 类型。
    返回值：启用企业模型中标记公司指定的同类型一个，
    默认优先；无则 None，调用方明示不冒充。
    """
    # 查启用公司指定企业模型，类型在 params 过滤
    result = await session.execute(
        select(ModelConfig)
        .where(
            ModelConfig.scope == "company",
            ModelConfig.company_designated == 1,
            ModelConfig.enabled == 1,
            ModelConfig.deleted_at.is_(None),
        )
        .order_by(ModelConfig.is_default.desc(), ModelConfig.created_at.asc())
    )
    # 只留同类型
    for candidate in result.scalars().all():
        if model_type_from_params(candidate.params) == target_type:
            return candidate
    return None


async def visible_document_ids(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
) -> list[str]:
    """算当前用户可见且已入库资料集合，权限前置过滤用。

    入参：session 会话、user 用户。返回值：资料标识列表。
    口径与知识库判权一致：管理员全可见；个人授权叠加含
    admin_only；company 全体；roles 角色交集；users 本人
    名单。只含 ready 且未删除资料，隔离资料无元素不入选。
    """
    # 查全部 ready 未删除资料的标识与可见范围
    result = await session.execute(
        select(Document.id, Document.visibility).where(
            Document.status == "ready",
            Document.deleted_at.is_(None),
        )
    )
    # 资料范围列表
    documents = result.all()
    # 管理员全可见
    if user.role == "admin":
        return [item[0] for item in documents]
    # 可见集合先收全公司档
    visible = {
        item[0] for item in documents if item[1] == "company"
    }
    # 全部资料标识，名单批量查询用
    all_ids = [item[0] for item in documents]
    if not all_ids:
        return []
    # 员工所属角色
    my_role_ids = await permissions_service.user_role_ids(session, user.id)
    # 可见角色名单批量查
    role_result = await session.execute(
        select(DocumentVisibilityRole.document_id, DocumentVisibilityRole.role_id)
        .where(
            DocumentVisibilityRole.document_id.in_(all_ids),
            DocumentVisibilityRole.deleted_at.is_(None),
        )
    )
    # 角色命中放行
    for document_id, role_id in role_result.all():
        if role_id in my_role_ids:
            visible.add(document_id)
    # 可见人员名单批量查，本人命中放行
    user_result = await session.execute(
        select(DocumentVisibilityUser.document_id).where(
            DocumentVisibilityUser.document_id.in_(all_ids),
            DocumentVisibilityUser.user_id == user.id,
            DocumentVisibilityUser.deleted_at.is_(None),
        )
    )
    visible.update(item[0] for item in user_result.all())
    # 个人授权叠加：未放行资料逐个查有效授权
    for document_id, _visibility in documents:
        if document_id not in visible and await (
            permissions_service.has_active_document_grant(
                session, user.id, document_id
            )
        ):
            visible.add(document_id)
    return sorted(visible)


def _milvus_client():
    """建 Milvus 客户端，同步 SDK 只在线程池里调用。

    返回值：MilvusClient；地址端口走配置，只绑内网。
    """
    # 延迟导入，Milvus 未启用时不拖累主服务启动
    from pymilvus import MilvusClient

    # 连接串拼装，鉴权账号密码配置了才带
    uri = f"http://{settings.milvus_host}:{settings.milvus_port}"
    if settings.milvus_user:
        return MilvusClient(
            uri=uri,
            user=settings.milvus_user,
            password=settings.milvus_password,
            timeout=settings.retrieval_milvus_timeout_seconds,
        )
    return MilvusClient(
        uri=uri, timeout=settings.retrieval_milvus_timeout_seconds
    )


def _collection_name(
    # 向量维度
    dimensions: int,
) -> str:
    """集合名带维度，换模型换维度走新集合重建。

    入参：dimensions 维度。返回值：集合名。
    """
    # 配置前缀加维度后缀
    return f"{settings.retrieval_collection_prefix}_{dimensions}"


def _ensure_collection_sync(
    # 向量维度
    dimensions: int,
) -> str:
    """确保 Milvus 集合与 HNSW 索引存在，同步执行。

    入参：dimensions 维度。返回值：集合名。字段含元素、
    资料、版本标识与向量，权限过滤按资料标识表达式前置。
    """
    # 客户端与集合名
    client = _milvus_client()
    name = _collection_name(dimensions)
    # 已存在直接用
    if client.has_collection(name):
        return name
    # 建集合：主键子块标识、元素资料版本元数据、向量
    from pymilvus import DataType

    schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=100)
    schema.add_field("element_id", DataType.VARCHAR, max_length=36)
    schema.add_field("document_id", DataType.VARCHAR, max_length=36)
    schema.add_field("version_id", DataType.VARCHAR, max_length=36)
    schema.add_field("vector", DataType.FLOAT_VECTOR, dim=dimensions)
    # HNSW 索引，余弦度量
    index_params = client.prepare_index_params()
    index_params.add_index(
        field_name="vector",
        index_type="HNSW",
        metric_type="COSINE",
        params={"M": 16, "efConstruction": 200},
    )
    client.create_collection(
        collection_name=name, schema=schema, index_params=index_params
    )
    return name


async def milvus_health() -> bool:
    """Milvus 健康检查，健康接口与问答前置用。返回值：可达 True。"""
    # 未启用直接不可达口径
    if not settings.retrieval_enabled:
        return False
    try:
        # 线程池里列集合探活
        await asyncio.to_thread(
            lambda: _milvus_client().list_collections()
        )
        return True
    except Exception:
        # 不可达记日志不抛错
        logger.warning("Milvus 健康检查失败")
        return False


async def embed_texts(
    # 公司指定向量模型行
    model: ModelConfig,
    # 待向量化文本列表
    texts: list[str],
) -> list[list[float]]:
    """批量调用向量模型，不传 dimensions 本地校验维度。

    入参：model 模型行、texts 文本。返回值：向量列表与
    输入同序。异常：服务不可达或形态不对抛 RuntimeError。
    """
    # 地址复检与 Key 解密：复检函数入参为模型行，内部按 scope 分口径
    base_url = await validate_saved_model_base_url(model)
    api_key = decrypt_model_key(model)
    # 请求头，有 Key 才带鉴权
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 发请求，维度绝不传供应商
    async with httpx.AsyncClient(
        timeout=settings.retrieval_model_timeout_seconds
    ) as client:
        response = await client.post(
            embeddings_url(base_url),
            json={"model": model.model_name, "input": texts},
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()
    # 按 index 排序取向量
    items = sorted(data.get("data") or [], key=lambda item: item.get("index", 0))
    vectors = [item.get("embedding") for item in items]
    # 形态与维度本地校验
    expected = embedding_dimensions_from_params(model.params)
    if len(vectors) != len(texts) or any(
        not isinstance(vector, list) or not vector for vector in vectors
    ):
        raise RuntimeError("向量模型返回形态不正确")
    if expected is not None and any(len(vector) != expected for vector in vectors):
        raise RuntimeError("向量维度与配置不一致")
    return vectors


async def _refresh_index_counts(
    # 数据库会话
    session: AsyncSession,
    # 资料标识
    document_id: str,
) -> None:
    """刷新资料索引计数与徽标状态。

    入参：session 会话、document_id 资料。返回值：无。
    当前版本元素全 done 为 done，有 failed 为 failed，
    其余 pending/generating 口径与摘要徽标一致。
    """
    # 查资料行
    document = await session.get(Document, document_id)
    if document is None or not document.current_version_id:
        return
    # 当前版本元素索引状态分组计数
    result = await session.execute(
        select(DocumentElement.index_status, func.count())
        .where(
            DocumentElement.document_id == document_id,
            DocumentElement.document_version_id == document.current_version_id,
            DocumentElement.deleted_at.is_(None),
        )
        .group_by(DocumentElement.index_status)
    )
    # 状态计数表
    counts = {row[0]: row[1] for row in result.all()}
    total = sum(counts.values())
    done = counts.get("done", 0)
    # 写回资料索引字段
    document.index_total_count = total
    document.index_done_count = done
    if total and done == total:
        document.index_status = "done"
    elif counts.get("failed"):
        document.index_status = "failed"
    elif counts.get("indexing"):
        document.index_status = "indexing"
    else:
        document.index_status = "pending"
    document.updated_at = _now()


async def process_index_batch(
    # 数据库会话
    session: AsyncSession,
) -> dict:
    """处理一批待向量化元素，索引 worker 每轮调用。

    入参：session 会话。返回值：统计字典。存量 ready 资料
    元素 index_status 默认 pending 自动补齐；批次内逐元素
    复查资料删除状态，已删跳过不烧算力；无公司指定向量
    模型或 Milvus 不可达保持 pending 明示不冒充。
    """
    # 未启用检索不处理
    if not settings.retrieval_enabled:
        return {"done": 0, "failed": 0, "skipped": 0}
    # 取公司指定向量模型
    model = await pick_company_model(session, "embedding")
    if model is None:
        return {"done": 0, "failed": 0, "skipped": 1}
    # 本轮待索引元素：当前版本、资料 ready 未删除
    result = await session.execute(
        select(DocumentElement)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            DocumentElement.index_status.in_(("pending", "failed")),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id == DocumentElement.document_version_id,
            Document.status == "ready",
            Document.deleted_at.is_(None),
        )
        .order_by(DocumentElement.document_id, DocumentElement.sort_order)
        .limit(max(1, settings.retrieval_index_batch_size))
    )
    elements = list(result.scalars().all())
    if not elements:
        return {"done": 0, "failed": 0, "skipped": 0}
    # 组装子块：元素标识到子块文本列表
    chunk_rows: list[tuple[DocumentElement, int, str]] = []
    for element in elements:
        text = element_index_text(element)
        if not text:
            # 空文本直接 done，不建向量
            element.index_status = "done"
            element.indexed_at = _now()
            continue
        for chunk_index, chunk in enumerate(split_index_chunks(
            text,
            settings.retrieval_chunk_max_chars,
            settings.retrieval_chunk_overlap_chars,
        )):
            chunk_rows.append((element, chunk_index, chunk))
    # 统计
    done_count = 0
    failed_count = 0
    try:
        # 批量向量化子块
        vectors = await embed_texts(
            model, [row[2] for row in chunk_rows]
        ) if chunk_rows else []
        # 写 Milvus 子块记录，主键元素加子块序号幂等覆盖
        if chunk_rows:
            dimensions = len(vectors[0])

            def _upsert_sync() -> None:
                """同步写 Milvus，线程池执行。"""
                name = _ensure_collection_sync(dimensions)
                records = [
                    {
                        "id": f"{element.id}:{chunk_index}",
                        "element_id": element.id,
                        "document_id": element.document_id,
                        "version_id": element.document_version_id,
                        "vector": vector,
                    }
                    for (element, chunk_index, _text), vector in zip(
                        chunk_rows, vectors
                    )
                ]
                _milvus_client().upsert(collection_name=name, data=records)

            await asyncio.to_thread(_upsert_sync)
        # 逐元素复查删除后回写状态
        indexed_ids = {row[0].id for row in chunk_rows}
        for element in elements:
            if element.id not in indexed_ids and element.index_status == "done":
                continue
            document = await session.get(Document, element.document_id)
            # 批次内删除复查：已删资料迟到结果丢弃
            if document is None or document.deleted_at is not None:
                continue
            element.index_status = "done"
            element.index_model = f"{model.id}:{model.model_name}"[:200]
            element.index_error = None
            element.indexed_at = _now()
            element.updated_at = _now()
            done_count += 1
    except Exception as exc:  # noqa: BLE001 单批失败不拖垮 worker
        # 失败标记待重试，原因不存供应商原始响应
        logger.warning("向量化批次失败：%s", exc)
        for element in elements:
            if element.index_status != "done":
                element.index_status = "failed"
                element.index_error = str(exc)[:500]
                failed_count += 1
    # 刷新涉及资料计数后提交
    for document_id in {element.document_id for element in elements}:
        await _refresh_index_counts(session, document_id)
    await session.commit()
    # BM25 缓存失效，下次查询重建
    _bm25_cache.clear()
    return {"done": done_count, "failed": failed_count, "skipped": 0}


async def run_index_loop() -> None:
    """向量化 worker 循环，启动先补存量再按间隔轮询。"""
    while True:
        try:
            # 独立短事务处理一批
            async with async_session_factory() as session:
                await process_index_batch(session)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("向量化 worker 本轮失败")
        # 轮询间隔可配置
        await asyncio.sleep(max(1, settings.retrieval_index_interval_seconds))


async def delete_document_index(
    # 资料标识
    document_id: str,
) -> bool:
    """删除资料全部向量，删除进回收站与物理删共用。

    入参：document_id 资料。返回值：成功或未启用 True，
    Milvus 不可达 False，调用方记日志靠权限复核兜底，
    恢复或重建时重新向量化。
    """
    if not settings.retrieval_enabled:
        return True
    try:
        def _delete_sync() -> None:
            """同步按资料标识删全部集合向量。"""
            client = _milvus_client()
            for name in client.list_collections():
                if name.startswith(settings.retrieval_collection_prefix):
                    client.delete(
                        collection_name=name,
                        filter=f'document_id == "{document_id}"',
                    )

        await asyncio.to_thread(_delete_sync)
        _bm25_cache.clear()
        return True
    except Exception:
        logger.warning("删除资料向量失败 documentId=%s", document_id)
        return False


async def _bm25_search(
    # 数据库会话
    session: AsyncSession,
    # 可见资料标识集合
    visible_ids: list[str],
    # 查询文本
    query: str,
    # 召回条数
    top_k: int,
) -> list[tuple[str, float]]:
    """BM25 关键词召回，只在可见集合内检索。

    入参：session、visible_ids、query、top_k。
    返回值：(元素标识, BM25 原始分) 有序列表，只含分数大
    于 0 的命中。内存索引按可见集合缓存，索引变更时清缓
    存重建。原始分量纲随语料变化，只作预过滤强度参考，
    不直接作证据门槛。
    """
    if not visible_ids:
        return []
    # 缓存键：可见集合指纹
    cache_key = hash(tuple(visible_ids))
    cached = _bm25_cache.get(cache_key)
    if cached is None:
        # 查可见资料当前版本全部元素
        result = await session.execute(
            select(DocumentElement)
            .join(Document, Document.id == DocumentElement.document_id)
            .where(
                DocumentElement.document_id.in_(visible_ids),
                DocumentElement.deleted_at.is_(None),
                Document.current_version_id
                == DocumentElement.document_version_id,
                Document.deleted_at.is_(None),
            )
            .order_by(DocumentElement.document_id, DocumentElement.sort_order)
        )
        elements = list(result.scalars().all())
        # 元素标识与分词文本
        element_ids = [item.id for item in elements]
        corpus = [tokenize(element_index_text(item)) for item in elements]
        # 建 BM25 索引，空语料不建
        bm25 = None
        if corpus and any(corpus):
            from rank_bm25 import BM25Okapi

            bm25 = BM25Okapi(corpus)
        cached = (element_ids, bm25)
        _bm25_cache.clear()
        _bm25_cache[cache_key] = cached
    element_ids, bm25 = cached
    if bm25 is None:
        return []
    # 查询分词打分取前 top_k 且分数大于 0
    scores = bm25.get_scores(tokenize(query))
    ranked = sorted(
        zip(element_ids, scores), key=lambda item: item[1], reverse=True
    )
    return [
        (item[0], float(item[1]))
        for item in ranked[:top_k] if item[1] > 0
    ]


async def _vector_search(
    # 公司指定向量模型
    model: ModelConfig,
    # 可见资料标识集合
    visible_ids: list[str],
    # 查询文本
    query: str,
    # 召回条数
    top_k: int,
) -> list[tuple[str, float]]:
    """Milvus 向量召回，权限过滤表达式前置。

    入参：model、visible_ids、query、top_k。
    返回值：(元素标识, 余弦相似度) 有序列表，子块命中回
    查原元素去重并保留该元素最高子块分。余弦分供预过滤
    与精排降级门槛使用，不在此处截断。
    """
    if not visible_ids:
        return []
    # 问题向量化
    vectors = await embed_texts(model, [query])
    vector = vectors[0]
    dimensions = len(vector)
    # 权限过滤表达式：只召回可见资料
    quoted = ", ".join(f'"{item}"' for item in visible_ids)
    filter_expr = f"document_id in [{quoted}]"

    def _search_sync() -> list[tuple[str, float]]:
        """同步 Milvus 检索，线程池执行。"""
        name = _ensure_collection_sync(dimensions)
        # 子块命中回原元素去重，搜索条数取目标元素数两倍；
        # 该值同时是 Milvus HNSW 的 k，ef 必须随它自适应
        search_limit = top_k * 2
        # ef 至少 128 且为 k 的两倍，避免 ef<=k 时 Milvus
        # 直接拒绝搜索、知识库整路召回失败
        search_ef = milvus_search_ef(search_limit)
        results = _milvus_client().search(
            collection_name=name,
            data=[vector],
            filter=filter_expr,
            limit=search_limit,
            output_fields=["element_id"],
            search_params={
                "metric_type": "COSINE",
                "params": {"ef": search_ef},
            },
        )
        # 子块命中去重回原元素，保留最高余弦分；COSINE 度量
        # 下 Milvus distance 即余弦相似度，越大越相关
        best: dict[str, float] = {}
        order: list[str] = []
        for hit in results[0] if results else []:
            element_id = hit.get("entity", {}).get("element_id")
            if not element_id:
                continue
            score = float(hit.get("distance") or 0.0)
            if element_id not in best:
                order.append(element_id)
                best[element_id] = score
            elif score > best[element_id]:
                best[element_id] = score
            if len(order) >= top_k and element_id in order[:top_k]:
                # 已凑够元素数，后续子块只可能更新已有元素分数
                continue
        return [(item, best[item]) for item in order[:top_k]]

    return await asyncio.to_thread(_search_sync)


# 重排序单条候选送模型的最大字符数：候选原文供引用不截断，
# 送精排只取前段判相关性，避免单条超模型上下文导致整批 400
RERANK_DOCUMENT_MAX_CHARS = 1200
# 重排序单批候选数：40 条整批一请求时任一条超长或整批超时
# 会全批降级，分小批并行后单批失败不拖垮其余批次
RERANK_BATCH_SIZE = 8


def rerank_document_text(
    # 候选索引文本，可能很长
    text: str,
    # 送重排序模型的最大字符数
    max_chars: int = RERANK_DOCUMENT_MAX_CHARS,
) -> str:
    """截断送重排序模型的候选文本，原文引用不受影响。

    入参：text 候选索引文本、max_chars 上限字符数。
    返回值：不超过上限的文本；章节路径在文本前部，截断
    后仍保留主题信息判相关性。
    """
    # 空文本原样返回，调用方候选本就有文本
    if not text:
        return ""
    # 超限只取前段，防单条超过重排序模型上下文整批被拒
    return text[:max_chars]


def rerank_batches(
    # 候选命中字典列表
    candidates: list[dict],
    # 单批候选数
    batch_size: int = RERANK_BATCH_SIZE,
) -> list[list[dict]]:
    """把重排序候选切小批，单批失败不拖垮整批精排。

    入参：candidates 候选、batch_size 单批条数。
    返回值：候选子列表的列表，保持原融合序切分。
    """
    # 批大小至少 1，防配置误传 0 死循环
    size = max(1, batch_size)
    # 按原序切分，批内 index 回填时以批为单位对齐
    return [
        candidates[start:start + size]
        for start in range(0, len(candidates), size)
    ]


async def _rerank(
    # 数据库会话
    session: AsyncSession,
    # 查询文本
    query: str,
    # 候选命中字典列表，含 text
    candidates: list[dict],
) -> tuple[list[dict], bool]:
    """重排序精排，失败透明降级回融合序。

    入参：session、query、candidates。
    返回值：(排序后候选, 是否精排生效)；无公司指定重
    排序模型或全部批次失败返回原序与 False，界面明示。
    候选分小批并行、单条文本截断后送模型，单批失败只
    丢该批并记日志原因，其余批次分数照常精排，避免
    一条超长候选或整批超时导致全部降级答非所问。
    """
    model = await pick_company_model(session, "reranker")
    if model is None:
        # 登记缺失与服务故障分开记日志，排查先看模型登记
        logger.warning(
            "重排序未生效：未找到公司指定重排序模型，"
            "请核对企业模型登记类型与公司指定标记"
        )
        return candidates, False
    if not candidates:
        return candidates, False
    try:
        # 地址复检入参为模型行，内部按 scope 分口径
        base_url = await validate_saved_model_base_url(model)
        api_key = decrypt_model_key(model)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    except Exception as exc:
        # 地址或 Key 配置问题同样透明降级，日志记类型不记密钥
        logger.warning(
            "重排序配置不可用，透明降级融合序：%s",
            type(exc).__name__,
        )
        return candidates, False

    async def _rerank_batch(
        # 本批候选子列表
        batch: list[dict],
    ) -> list[dict]:
        """单批重排序打分，失败抛异常由调用方记日志。

        入参：batch 本批候选。返回值：带相关性分的候选
        列表；HTTP 错误、超时与空结果都抛异常，不静默。
        """
        async with httpx.AsyncClient(
            timeout=settings.retrieval_model_timeout_seconds
        ) as client:
            response = await client.post(
                rerank_url(base_url),
                json={
                    "model": model.model_name,
                    "query": query,
                    # 单条截断防超上下文整批被拒，原文不改
                    "documents": [
                        rerank_document_text(item["text"])
                        for item in batch
                    ],
                },
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
        # 按批内 index 回填相关性分数
        scored: list[dict] = []
        for item in data.get("results") or []:
            index = item.get("index")
            if isinstance(index, int) and 0 <= index < len(batch):
                candidate = dict(batch[index])
                candidate["score"] = float(
                    item.get("relevance_score") or 0
                )
                scored.append(candidate)
        if not scored:
            # 空结果按失败处理，日志能区分接口形态异常
            raise ValueError("rerank results empty")
        return scored

    # 小批并行送模型，return_exceptions 让单批失败不取消其余批
    batches = rerank_batches(candidates)
    results = await asyncio.gather(
        *(_rerank_batch(batch) for batch in batches),
        return_exceptions=True,
    )
    # 汇总成功批次，失败批次记原因：状态码或异常类型与规模，
    # 只记计数不记问题与资料正文
    ranked: list[dict] = []
    for batch, result in zip(batches, results):
        if isinstance(result, Exception):
            # HTTP 错误记状态码，超时与连接错误记异常类型
            status = getattr(
                getattr(result, "response", None), "status_code", None
            )
            logger.warning(
                "重排序单批失败：type=%s status=%s batch=%s "
                "maxChars=%s，其余批次继续精排",
                type(result).__name__, status, len(batch),
                max((len(item["text"]) for item in batch), default=0),
            )
            continue
        ranked.extend(result)
    if not ranked:
        # 全部批次失败才整路降级，调用方明示精排未生效
        logger.warning(
            "重排序全部批次失败，透明降级融合序：candidates=%s",
            len(candidates),
        )
        return candidates, False
    # 跨批相关性分同口径，合并后统一降序
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return ranked, True

async def search_knowledge(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 查询文本
    query: str,
) -> dict:
    """企业知识库双路召回加精排，聊天问答入口。

    入参：session、user、query。
    返回值：字典含 status（ok/no_evidence/unavailable）、
    hits 命中列表（资料名页码章节原文分数）、reranked 是
    否精排、evidenceLevel 证据等级 strong/weak/none、
    topScore 最高相关性分、notice 明示文案。默认检索探测
    下由证据等级裁决用不用资料：strong 带引用回答，weak
    明示未找到足够相关依据，none 按通用知识回答不冒充。
    权限前置加召回后复核，无权内容不进上下文；服务不可
    达明确 unavailable，不降级为无依据回答。
    """
    # 未启用或无向量模型明确不可用
    if not settings.retrieval_enabled:
        return {"status": "unavailable", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "企业知识库检索尚未启用。"}
    model = await pick_company_model(session, "embedding")
    if model is None:
        return {"status": "unavailable", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "未配置公司指定向量模型，知识库检索暂不可用。"}
    # 权限前置：可见资料集合
    visible_ids = await visible_document_ids(session, user)
    if not visible_ids:
        return {"status": "no_evidence", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "当前账号没有可检索的企业资料。"}
    try:
        # 双路各召回 40，带各自原始分数供预过滤与门槛裁决
        vector_hits = await _vector_search(
            model, visible_ids, query, settings.retrieval_recall_top_k
        )
        bm25_hits = await _bm25_search(
            session, visible_ids, query, settings.retrieval_recall_top_k
        )
    except Exception:
        logger.exception("知识库召回失败")
        return {"status": "unavailable", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "知识库检索暂不可用，请稍后重试。"}
    # 两路原始分索引与 BM25 归一化（除以本路最高分）
    vector_scores = dict(vector_hits)
    bm25_scores = dict(bm25_hits)
    bm25_max = max(bm25_scores.values(), default=0.0)
    # 融合去重取候选上限，融合只看名次
    fused = fuse_rankings(
        [item[0] for item in vector_hits],
        [item[0] for item in bm25_hits],
    )
    candidate_ids = [
        item[0] for item in fused[:settings.retrieval_candidate_top_k]
    ]
    if not candidate_ids:
        return {"status": "no_evidence", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "企业资料中未找到相关依据。"}
    # 回查元素与资料，召回后复核可见与当前版本
    result = await session.execute(
        select(DocumentElement, Document)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            DocumentElement.id.in_(candidate_ids),
            DocumentElement.document_id.in_(visible_ids),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id == DocumentElement.document_version_id,
            Document.deleted_at.is_(None),
        )
    )
    # 按融合序组装候选，带两路原始分
    rows = {element.id: (element, document) for element, document in result.all()}
    candidates: list[dict] = []
    for element_id, score in fused:
        if element_id not in rows:
            continue
        element, document = rows[element_id]
        candidates.append({
            "elementId": element.id,
            "documentId": document.id,
            "title": document.title,
            "page": element.page_no or None,
            "sectionPath": element.section_path,
            "elementType": element.element_type,
            # 原件供引用：表格整表、图片摘要加图注、正文原文
            "content": element.content or element.summary or "",
            "summary": element.summary,
            "text": element_index_text(element),
            "score": score,
            # 向量余弦分与 BM25 归一化分，预过滤与降级门槛用
            "vectorScore": vector_scores.get(element_id, 0.0),
            "bm25Norm": (
                bm25_scores.get(element_id, 0.0) / bm25_max
                if bm25_max > 0 else 0.0
            ),
            "summaryComplete": document.summary_status == "done",
        })
    # 预过滤：无关候选不送精排，普通问题在此判无证据
    filtered = prefilter_candidates(
        candidates, settings.retrieval_vector_min_score
    )
    if not filtered:
        # 分数日志供阈值校准：只记分数不记资料正文
        logger.info(
            "knowledge probe prefiltered topVector=%.3f "
            "topBm25Norm=%.3f candidates=%s",
            max((item["vectorScore"] for item in candidates),
                default=0.0),
            max((item["bm25Norm"] for item in candidates),
                default=0.0),
            len(candidates),
        )
        # 最高向量分接近下限判弱相关，其余判无相关
        top_vector = max(
            (item["vectorScore"] for item in candidates), default=0.0
        )
        level = (
            "weak"
            if top_vector >= settings.retrieval_vector_min_score - 0.10
            else "none"
        )
        return {"status": "no_evidence", "hits": [], "reranked": False,
                "evidenceLevel": level, "topScore": top_vector,
                "notice": "企业资料中未找到足够相关的依据。"}
    # 重排序精排，失败透明降级回融合序
    ranked, reranked = await _rerank(session, query, filtered)
    # 证据门槛逐条过滤：分数决定用不用资料，不看问题主题
    status, hits, level, top_score = evidence_gate(
        ranked, reranked,
        settings.retrieval_relevance_threshold,
        settings.retrieval_weak_threshold,
        settings.retrieval_degraded_vector_min_score,
        settings.retrieval_final_top_k,
    )
    # 分数日志供阈值校准：等级、最高分与命中分数，
    # 只记分数不记问题与资料正文
    logger.info(
        "knowledge probe level=%s reranked=%s topScore=%.3f "
        "hitScores=%s hitVectorScores=%s",
        level, reranked, top_score,
        [round(float(hit.get("score") or 0.0), 3) for hit in hits],
        [round(float(hit.get("vectorScore") or 0.0), 3)
         for hit in hits],
    )
    if status != "ok":
        return {"status": "no_evidence", "hits": [], "reranked": reranked,
                "evidenceLevel": level, "topScore": top_score,
                "notice": "企业资料中未找到足够相关的依据。"}
    # 明示文案：精排降级与摘要未完整分别披露
    notices: list[str] = []
    if not reranked:
        notices.append("重排序未生效，本次按召回融合排序。")
    if any(not hit["summaryComplete"] for hit in hits):
        notices.append("部分资料摘要未完整，回答可能不完整。")
    return {
        "status": "ok",
        "hits": hits,
        "reranked": reranked,
        "evidenceLevel": level,
        "topScore": top_score,
        "notice": " ".join(notices),
    }

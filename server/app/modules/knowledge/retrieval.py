"""知识库检索接入（knowledge.retrieval）。

依据 docs/serve/retrieval-plan.md 六项拍板与
docs/serve/knowledge-routing-arch.md 路由整改：聊天默认先
检索探测，企业资料是否相关只由本模块的相关性分数裁决，
不靠意图分类猜资料主题。Milvus 单独服务放 GPU 机、BM25
进程内 rank-bm25 加 jieba、重排序透明降级、双路各召回
40 精排取 8、语义缓存本期不做。MySQL 为唯一事实来源，
Milvus 与 BM25 为可重建派生索引；权限过滤在召回层前置，
无权内容不进大模型上下文；表格图片摘要加整表原文入
索引、原件供引用，出处只挂实际引用片段。图谱八项拍板全 A：Neo4j 第三路召回、公司指定大模型抽取、通用七类实体、2 跳遍历权重 0.8、降级明示。
"""

# asyncio：同步 Milvus SDK 放线程池、worker 循环
import asyncio
# json：图抽取结构化输出解析
import json
# logging：检索与索引日志只记标识与计数，不记资料正文与密钥
import logging
# math：字面命中文档级 IDF 对数权重
import math
# unicodedata：实体名称归一全半角
import unicodedata
# re：引用编号校验与分词兜底
import re
# datetime/timezone：UTC 时间
from datetime import datetime, timedelta, timezone
# collections.abc：拒答纠正重生成回调的异步可调用类型
from collections.abc import Awaitable, Callable

# httpx：向量与重排序模型 HTTP 调用
import httpx
# SQLAlchemy 查询与更新
from sqlalchemy import and_, func, or_, select, update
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
# 索引文本组装版本：v2 起表格/图片整表原文入索引，v3 起
# 资料标题一并入索引（见 element_index_text），v4 起超长
# 表格按行分块且每块重复表头行（见 split_index_chunks）、
# BM25 语料补标识符压紧词元（见 bm25_index_tokens）；版本
# 写入元素 index_model 后缀，worker 据此自动重向量化全部
# 存量元素，不需人工清库；BM25 缓存键同样含版本号自动
# 失效重建。部署后须等存量重向量化完成再测评，否则深处
# 规格行仍是旧字符窗口子块、测评结论不代表新口径
INDEX_TEXT_VERSION = "v4"
# BM25 标题词元权重：标题词元在 BM25 语料中总计出现
# 3 次（索引文本本身含 1 次，bm25_index_tokens 再补 2
# 次）。模板化资料正文高度相似、只靠正文分不清是哪一份，
# 问题点名资料名/系列名时标题命中应明显强于正文偶然
# 出现同词；只加权 BM25 词频，不改向量文本与引用原文
BM25_TITLE_TOKEN_WEIGHT = 3
# 字面命中精排加成上限：问题强实体（型号串/引号内
# 名称）、中文专名/主题词、数值 token（金额区间/时限）
# 与文档标题主题重叠在候选原文中字面确证命中时，精排
# 分最多加 0.15（按 literal_match_scores 命中分折算、
# 总分封顶 1.0）。小模型精排对型号行、人名行与模板化
# 制度片段常给弱分或串档，字面确证是确定性信号应补
# 一档；加成有限不替代精排，沾边片段靠模板套话命中
# 的字面分经文档级 IDF 降权后加不满，证据门槛与数字
# 校验继续兜底，门槛不被字面命中架空
LITERAL_RERANK_BONUS = 0.15
# 字面分合成权重（无强实体时）：正文覆盖为主、文档
# 标题主题重叠强化。标题词已在正文覆盖的索引文本里
# 计过一次，标题分再计一次即双重加权，模板正文高度
# 相似时靠标题区分是哪一份资料；标题权重不过半，防
# 只沾标题词的无关片段压过正文确证片段
LITERAL_CONTENT_WEIGHT = 0.75
LITERAL_TITLE_WEIGHT = 0.25
# 强实体完全未命中的候选内容补分比例：问题点名型号
# 时，无型号片段只沾通用主题词（如宽度/重量）不得抬
# 到型号确证同档串答，内容合成只计三成；实体在标题
# 或正文命中时内容信号按命中层级放大（见
# literal_match_scores），系列名在多份资料标题中都
# 出现时实体分按稀有度打折、由规格主题词区分哪一份
LITERAL_STRONG_EXTRA_WEIGHT = 0.30
# 标题锚定资料占比上限：问题专名/主题词（至少三字）
# 或完整型号只出现在不超过 15% 候选资料的标题中时，
# 该资料被标题字面确证为问题所指资料（人名简历、主
# 题流程、型号手册同法），锚定片段字面分保底、非锚
# 定片段降权、证据门槛只用锚定资料，防模板同构资料
# 串人串文档；对比提问点名多份资料时锚定集合为并集
TITLE_ANCHOR_MAX_DOC_RATIO = 0.15
# 标题锚定片段字面分保底：锚定只证明资料对题、不证
# 明每个片段都相关，保底随片段内容覆盖上浮
# （0.55 加 0.45 乘内容合成），相关字段/规格行接近
# 满分、无关片段只到保底送精排裁决，不直接作证据
TITLE_ANCHOR_LITERAL_FLOOR = 0.55
# 非锚定片段字面分保留比例：已有标题确证资料时，别
# 家模板片段只沾通用字段词的字面分打四折，精排加成
# 与配额排序不再与确证资料同档竞争
NON_ANCHOR_LITERAL_FACTOR = 0.40
# 字面命中预过滤放行门槛：字面分达到此值才凭字面确
# 证送精排。中文词元加入后任意二元组沾边都会有小额
# 字面分，无门槛放行等于预过滤失效；0.30 要求专名/
# 主题/数值有实质覆盖（人名确证约 0.75、主题加标题
# 确证约 0.5 以上），只沾模板套话的片段在此被挡，
# 是否作证据仍由精排加成后分数与证据门槛裁决
LITERAL_PREFILTER_MIN_SCORE = 0.30
# 规格承载确证字面分保底：数值/编号/枚举型问题下，候选
# 正文窗口内问题内容词与带单位数值（或编号区间端点、
# 英文专名清单）同行/同句/相邻行共现，且实体/系列/
# 标题专名确证归属时，该片段是答案承载段而非沾边片段，
# 字面分保底到确证线以上送精排与证据准入。旧口径承载
# 分只认多少/几等少数问法、且只参与配额排序，规格行
# 字面分被标题沾边封顶压到 0.45 以下、精排弱分时整题
# 误拒（测评 52/60 剩余六题整题拒答）。保底不放行兄弟
# 系列冲突与非锚定别家片段，精排近零分仍由证据门槛
# 挡住，防字面确证架空相关性裁决。只认问法与共现形
# 态，不硬编码型号/人名/数值/主题，换领域同法适用
SPEC_BEARING_LITERAL_FLOOR = 0.55
# 规格承载证据准入精排下限比例：承载确证片段精排分
# 达到弱阈值一半即按强证据用。规格行精排弱分是常态，
# 但近零分说明精排判明显无关，仍不放行；一半弱阈值
# 区分弱相关规格行与明显无关片段，不架空精排
SPEC_BEARING_GATE_MIN_RATIO = 0.5
# 承载问法泛词：规格/参数/范围/编号/系列等只说明在
# 问数值结论、本身不区分哪一行是答案。承载共现核对
# 时剔除这类词，防整表每行都含规格二字加带单位数值
# 即冒充承载确证、把真正写明指标与数值的行淹没；指标
# 词本身（问题其余内容词）不受影响。只含通用问法词，
# 不含任何领域主题词，换资料领域同法适用
_SPEC_ASK_TERMS = {
    "规格", "参数", "范围", "编号", "系列", "指标",
    "数值", "数据",
}
# 计数单位量纲类：个/种/点等量词数值在通用说明行
# 随处可见，单指标词加计数数值不足以确证承载（通用
# 运算周期行会冒充规格行）；单指标纯文本行确证只认
# 技术/金额/时限等实测量纲数值或编号端点。只含通用
# 量词，不含领域单位表，换资料领域同法适用
_COUNT_UNIT_CLASSES = {
    "个", "种", "点", "项", "台", "人", "份", "步",
    "次", "级", "站",
}
# 表格摘录行分保留比例：摘录只收行分达到最高行分
# 此比例的行。旧口径预算内有多少沾边行收多少：整表
# 每行都沾问法泛词并带数值时，数十行低分行填满
# 4000 字证据摘录、真正承载行按原行序排在摘录尾部，
# 再叠加十余条证据，小模型看不到或不敢引用整题拒答
# 零引用（测评 tech-01/09/12/13 stage=ok、hitCount
# 12~15）。摘录是证据聚焦不是整表复刻，低分行不进
# 摘录不丢证据：原文仍在校验池，引用仍按元素挂出处
EXCERPT_ROW_MIN_SCORE_RATIO = 0.45
# 表格摘录入选行数上限：多子项问题每子项一行、枚举
# 清单逐行条目都需要保留，故上限不小于十二；枚举问
# 法清单行多，摘录时放宽到两倍（见 rerank_document_
# text）。上限与行分比例共同防摘录被沾边行填满
EXCERPT_MAX_SCORED_ROWS = 12
# 承载聚焦最终证据上限：已有承载确证命中时最终证据
# 收敛到至多八条（承载段、同资料支持与邻居优先）。
# 门槛命中六至九条再加六条邻居共十二至十五条、每条
# 摘录数千字，承载行被样板证据稀释是整题拒答的共同
# 形态；聚焦不改变证据门槛与拒答口径，只决定已判
# ok 后进上下文的条数与优先序。枚举问法需多条目不
# 聚焦，无承载确证时原口径不变
BEARING_FOCUS_MAX_HITS = 8
# 混合枚举聚焦最终证据上限：问题同时含枚举子问与
# 数值子问（如「支持哪些传输速度？最多连接多少
# 站？」）时聚焦上限放宽到十条。旧口径只要出现
# 「哪些」就整题不聚焦、不摘录聚焦，数值子问的承
# 载行与十余条未聚焦证据（每条摘录可达四千字）一
# 起进上下文被稀释，模型整题拒答零引用（测评
# tech-14 stage=ok、hitCount 18、neighborCount 6
# 仍拒答）；纯枚举问法清单条目多，仍不聚焦保条目
# 完整。十条比纯数值八条多留两条给清单条目段，
# 承载段居首与摘录聚焦共同防稀释。只认问法形态，
# 不看资料主题，换领域同法适用
MIXED_ENUMERATION_FOCUS_MAX_HITS = 10
# 枚举问法形态正则：清单型子问的确定性问法标记，
# 只决定聚焦与摘录口径，不判断资料主题与相关性
_ENUMERATION_ASK_PATTERN = re.compile(
    r"有哪些|哪些|列出|列举|包括什么|有什么"
)
# 数值问法形态正则：数量/规格型子问的确定性问法
# 标记，与枚举标记组合判定纯枚举还是混合问法；
# 只认通用问法词，不含领域主题词
_NUMERIC_ASK_PATTERN = re.compile(
    r"多少|几|多大|多长|多高|多重|多快|多久|何时"
    r"|最多|最少|最大|最小|上限|下限|范围|编号"
    r"|分别|规格|参数|是什么"
)


def _enumeration_ask_kind(
    # 用户问题原文，问法形态判定用
    query: str,
) -> str:
    """判定枚举问法种类：纯枚举、混合枚举或非枚举。

    入参：query 问题原文。返回值："pure" 纯枚举（只有
    清单子问）、"mixed" 混合枚举（清单子问与数值子
    问并存）、"" 非枚举。旧口径见「哪些」即整题按
    纯枚举处理：最终证据不聚焦、表格摘录不聚焦，
    混合问题中数值子问的承载行被十余条样板证据稀
    释整题拒答（测评 tech-14 hitCount 18 零引用）。
    纯枚举仍不聚焦保清单完整；混合枚举聚焦但上限
    放宽（见 MIXED_ENUMERATION_FOCUS_MAX_HITS），
    摘录行数上限仍按枚举放宽保条目。问法形态是确
    定性状态，不做主题语义分类，领域无关。
    """
    # 枚举标记命中与否：无标记即非枚举，原口径不变
    if not _ENUMERATION_ASK_PATTERN.search(query or ""):
        return ""
    # 同时含数值子问标记即混合枚举，否则纯枚举
    if _NUMERIC_ASK_PATTERN.search(query or ""):
        return "mixed"
    return "pure"
# 承载聚焦中承载段本身上限：多子项/多实体各子项承
# 载段都保留，至多六条，剩余名额给同资料支持/邻居
# 补表头与标签行，不让承载段把上下文补齐名额占满
BEARING_FOCUS_MAX_BEARING = 6
# 证据摘录聚焦行数下限：表格行数达到此值即属密集整
# 表，数值型问题下即使整表未超精排摘录预算也按行聚
# 焦。旧口径只认整表超过 1200 字才聚焦，八至三十行
# 的短密表整表原样进上下文、再叠加八条证据，承载行
# 被数十行沾边行稀释整题拒答零引用（测评
# tech-01/13 hitCount 已收敛到八条仍拒答）；行数少
# 于此值的短表原样呈现不丢行，枚举问法不聚焦
EVIDENCE_TABLE_FOCUS_MIN_ROWS = 8
# 证据摘录聚焦预算上限：承载型问题下单条证据摘录至
# 多此字符数。旧口径单条上限 4000 字、八条证据合计
# 可达三万字，小模型在样板行中找不到承载行只能拒
# 答；聚焦摘录只保留表头、高分承载行与相邻行，两千
# 字足够容纳多子项各一行加表头列义，原文仍在校验池
# 供数值核对与引用挂出处，不丢证据只收上下文
EVIDENCE_FOCUS_EXCERPT_MAX_CHARS = 2000
# 多实体配额每实体保底条数：并列实体问同一指标时每
# 实体至少保两条确证候选（表头/型号行与数值行常拆成
# 两个元素，只保一条仍缺数值行）；实体过多、总配额
# 不够分时按总配额均分下调，不挤掉其他实体
ENTITY_QUOTA_MAX_PER_ENTITY = 2
# 邻居扩展半径与额外条数上限：命中片段同资料前后两
# 个元素都可补（表头、型号行、数值行三段拆分时正负
# 一不够），但距离二只收表格/承载确证邻居且总数封顶，
# 防上下文膨胀。邻居按承载分优先入选、按资料内顺序
# 呈现，引用编号与模型实际看到的片段一致
NEIGHBOR_RADIUS = 2
NEIGHBOR_EXTRA_CAP = 6
# 规格承载问题信号缓存：同一问题对全部候选逐条算承
# 载时实体/内容词只抽一次，键为问题原文、至多保留
# 最近三十二题，防长驻进程缓存无限增长
_SPEC_BEARING_QUERY_CACHE: dict = {}


def _neighbor_cap(
    # 证据门槛通过的命中条数
    hit_count: int,
    # 进上下文条数上限（配置 retrieval_final_top_k）
    final_top_k: int,
) -> int:
    """算邻居扩展可补入条数上限，领域无关。

    入参：hit_count 门槛命中条数、final_top_k 进上下文
    上限。返回值：可补邻居条数，恒不超过
    NEIGHBOR_EXTRA_CAP，且命中加邻居不超 final_top_k
    加 NEIGHBOR_EXTRA_CAP。旧口径只按总数封顶：门槛
    命中只有六条时邻居可补十二条（测评 tech-12/13
    hitCount 18、neighborCount 12），距离二的表格/
    数值邻居整段进上下文，证据条数翻倍、每条摘录
    再占数千字，真正承载数值的片段被邻居稀释，模型
    看不到或不敢引用只能整题拒答、零引用。邻居是补
    齐表头/数值行的辅助，不是第二批命中：补入条数
    本身封顶 NEIGHBOR_EXTRA_CAP，优先序仍由
    _prioritize_neighbor_candidates 按承载确证裁决，
    表头与数值行邻居先补、无关邻居不进。只认条数，
    不看资料主题，换领域同法适用。
    """
    # 邻居上限：额外上限与总数缺口取较小者，下限零
    return max(
        0,
        min(
            NEIGHBOR_EXTRA_CAP,
            final_top_k + NEIGHBOR_EXTRA_CAP - hit_count,
        ),
    )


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


# 查询改写停用词：只含通用疑问与虚词，与资料领域无关；
# 型号、专名、指标词一律保留，换工业/医学/法律资料不改
_QUERY_STOPWORDS = {
    "的", "了", "是", "在", "有", "和", "与", "或", "吗", "呢",
    "什么", "怎么", "如何", "多少", "多大", "多长", "多高",
    "请问", "一下", "这个", "那个", "哪些", "哪个", "是否",
    "what", "how", "is", "are", "the", "a", "an", "of", "in",
    "please", "tell", "me",
}


def query_variants(
    # 用户问题原文
    query: str,
) -> list[str]:
    """生成多路召回查询：原文加关键词改写。

    入参：query 问题原文。返回值：去重后的查询列表，第一
    条恒为原文。关键词路去掉通用疑问虚词、只留型号专名
    与指标词（如「S7-1200 CPU 的工作存储器有多大」改写
    为型号加工作存储器），向量与 BM25 各跑一路再融合，
    避免疑问句式稀释专名权重、规格表行排不进候选。
    改写只做通用语言处理，不含任何领域词表。
    """
    # 原文路恒保留，语义完整性靠它
    variants = [query]
    # 关键词路：分词去停用词与单字虚词，保序去重
    keywords: list[str] = []
    for token in tokenize(query):
        if token in _QUERY_STOPWORDS or token in keywords:
            continue
        keywords.append(token)
    # 关键词拼接与原文不同且非空才加一路，防无谓重复调用
    keyword_query = " ".join(keywords)
    if keyword_query and keyword_query.lower() != query.strip().lower():
        variants.append(keyword_query)
    # 专名主题聚焦路：强实体原文加最长中文内容片段
    # （人名/主题短语、指标短语整段保留，不被分词切碎
    # 稀释）。人名加通用字段词、系列名加规格指标词的
    # 问题里，目标资料标题含专名、字段/数值行含指标，
    # 聚焦路让向量与 BM25 同时按专名加指标召回，防模
    # 板同构资料的通用字段片段挤满候选。片段只按通用
    # 虚词切分自动抽取，不含领域词表
    entities, _terms, numeric_tokens = _literal_query_parts(query)
    # 聚焦路切分词：通用虚词加疑问副词，防把疑问尾巴
    # 拼进聚焦查询稀释专名权重
    focus_splitter = re.compile(
        "|".join(
            re.escape(word)
            for word in sorted(
                set(_LITERAL_FUNCTION_WORDS)
                | {"分别", "多少", "多大", "多长", "多高",
                   "什么", "怎么", "如何", "哪些", "哪个",
                   "是否", "多久", "哪些"},
                key=len, reverse=True,
            )
        )
        + "|[" + "".join(
            re.escape(char) for char in _LITERAL_FUNCTION_CHARS
        ) + "]"
    )
    # 内容片段保序收集：至少两字，最长五段作聚焦主题
    segments: list[tuple[int, str]] = []
    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        for segment in focus_splitter.split(run):
            if len(segment) >= 2:
                segments.append((len(segments), segment))
    # 按长度取前五段再恢复原序，长片段多为专名与指标
    focused_segments = [
        segment for _order, segment in sorted(
            sorted(segments, key=lambda item: -len(item[1]))[:5]
        )
    ]
    # 实体展示形：完整型号用原文，省略型号展开实体
    # 原文只是尾缀（如 40M），须用展开压紧串（如
    # fx3g40m）才能命中规格表完整型号行；数值 token
    # 原文（100ms/10ms 一类规格限定）同样进聚焦路，
    # 旧口径只拼中文片段，定时器/频率类限定被丢掉，
    # 同系列多张规格表靠通用词同分竞争串档
    entity_parts = [
        raw if _compact_entity(raw) == compact else compact
        for compact, _series, raw in entities
    ]
    numeric_parts = [str(token["raw"]) for token in numeric_tokens]
    # 聚焦查询：实体原文在前、数值限定与内容片段随后
    focused_parts: list[str] = []
    for part in entity_parts + numeric_parts + focused_segments:
        if part and part not in focused_parts:
            focused_parts.append(part)
    focused_query = " ".join(focused_parts)
    if (
        focused_query
        and focused_query.lower() not in {
            item.strip().lower() for item in variants
        }
        and (entities or any(
            len(segment) >= 4 for segment in focused_segments
        ))
    ):
        variants.append(focused_query)
    # 逐实体聚焦路：并列点名多个实体问同一指标时，
    # 合并聚焦路里各实体互相稀释，某一实体的规格表
    # （如对比提问中第二个系列的容量表）召不进候选、
    # 回答把第一个实体的数值复制给第二个。每个实体
    # 单独加指标片段各跑一路召回，融合后配额覆盖
    # 优先再保证各实体片段都进精排；至多四个实体
    # 防长问题召回调用失控，只认实体形态领域无关
    if len(entity_parts) >= 2 and focused_segments:
        for entity_part in entity_parts[:4]:
            entity_query = " ".join(
                [entity_part] + numeric_parts + focused_segments
            )
            if entity_query.lower() not in {
                item.strip().lower() for item in variants
            }:
                variants.append(entity_query)
    return variants


def cited_source_hits(
    # 回答正文，含 [1] 形式引用编号
    content: str,
    # 本次进上下文的命中列表，编号从 1 起与正文对应
    hits: list[dict],
) -> list[dict]:
    """出处只挂回答实际引用的片段。

    入参：content 回答、hits 进上下文命中。返回值：被正文
    [n] 引用到的命中，按首次引用顺序去重。无引用（包括
    明示未找到依据的回答）返回空，出处不挂一堆未用片段
    冒充依据；逐句挽救后只剩保留句的引用，口径自动一致。
    """
    # 按首次出现顺序收集有效引用编号
    cited: list[dict] = []
    seen: set[str] = set()
    for match in re.finditer(r"\[(\d+)\]", content or ""):
        index = int(match.group(1)) - 1
        if 0 <= index < len(hits):
            element_id = str(hits[index].get("elementId") or index)
            if element_id not in seen:
                seen.add(element_id)
                cited.append(hits[index])
    return cited


def ensure_answer_citations(
    # 回答正文，可能漏标引用编号
    content: str,
    # 本次进上下文的命中列表，编号从 1 起
    hits: list[dict],
) -> str:
    """强证据回答兜底补引用编号，保证出处可落库显示。

    入参：content 回答、hits 进上下文命中。返回值：补齐
    [n] 引用后的正文。提示词已要求逐句标注，但小模型常
    漏标，漏标时 cited_source_hits 返回空、出处不显示，
    用户无从核对。兜底按句/行与证据片段做词面匹配：
    型号数字串精确命中权重最高，中文二元组重叠为辅，
    把最匹配片段编号补到该句末尾；整答仍无引用时补
    全文最匹配片段。只补编号不改结论，匹配不到任何
    片段的句子不硬挂；无依据明示类回答不调用本函数。
    """
    # 无命中或空正文原样返回
    if not hits or not (content or "").strip():
        return content
    # 证据片段文本：标题、章节与正文/摘要合并供匹配
    hit_texts = [
        ((hit.get("title") or "") + (hit.get("sectionPath") or "")
         + (hit.get("content") or hit.get("summary") or "")).lower()
        for hit in hits
    ]

    def _best_hit(
        # 待匹配的句子或全文
        text: str,
    ) -> int:
        """找与文本最匹配的证据下标，无匹配返回 -1。"""
        # 型号数字串：字母数字连字符组合，精确命中强信号
        tokens = re.findall(r"[a-z0-9][a-z0-9\-./]*", text.lower())
        # 中文二元组：无分词依赖的粗粒度重叠信号
        han = re.findall(r"[\u4e00-\u9fff]+", text)
        bigrams = {
            run[i:i + 2] for run in han for i in range(len(run) - 1)
        }
        # 逐片段计分：型号数字命中 3 分、二元组命中 1 分
        best_index, best_score = -1, 0
        for index, hit_text in enumerate(hit_texts):
            score = sum(3 for token in tokens if token in hit_text)
            score += sum(1 for gram in bigrams if gram in hit_text)
            if score > best_score:
                best_index, best_score = index, score
        return best_index

    # 逐行处理：已有引用的行、空行、省略披露行不补
    lines = []
    for line in content.split("\n"):
        stripped = line.strip()
        if (not stripped or re.search(r"\[\d+\]", line)
                or "已省略" in line):
            lines.append(line)
            continue
        # 该行最匹配片段编号补到行末（句号前不强求）
        best = _best_hit(line)
        lines.append(
            line.rstrip() + f"[{best + 1}]" if best >= 0 else line
        )
    result = "\n".join(lines)
    # 整答仍无引用：补全文最匹配片段，仍无匹配才原样
    if not re.search(r"\[\d+\]", result):
        best = _best_hit(result)
        if best >= 0:
            result = result.rstrip() + f"[{best + 1}]"
    return result


def element_index_text(
    # 解析元素行
    element: DocumentElement,
    # 资料标题（Document.title），无标题场景传空串兼容旧调用
    title: str = "",
) -> str:
    """组装元素向量化与 BM25 共用索引文本（v3 含资料标题）。

    入参：element 元素、title 资料标题。返回值：资料标题
    加章节路径、摘要、图注与原文。标题必须入向量与 BM25
    两路索引：模板化资料（各部门制度、各型号手册）正文
    高度相似，系列名/资料名常只出现在标题里、正文不重
    复，问题点名系列或资料时旧口径两路都召不回目标资料
    或被同模板别家资料挤满候选。表格/图片整表（整图
    OCR）原文同样必须入索引并拆子块：旧口径只索引摘要
    加图注，规格表数值行（如工作存储器 50KB）不在摘要
    里就永远召不回。标题、摘要图注作语义路牌，原文作
    数值与专名精确召回，互补不替代。空文本返回空串，
    调用方跳过不建索引；只有标题无正文时返回标题本身，
    该元素仍可被点名召回。
    """
    # 资料标题前缀：向量与 BM25 共用同一组装口径，标题
    # 只出现一次不堆词频（BM25 加权另见 bm25_index_tokens）
    parts: list[str] = []
    if (title or "").strip():
        parts.append(title.strip())
    # 章节路径前缀，脱离上下文也能判相关性
    if element.section_path:
        parts.append(element.section_path)
    # 表格图片：摘要、图注与整表原文全入索引，超长由
    # split_index_chunks 拆子块，不再截断丢数值行
    if element.element_type in ("table", "image"):
        if element.summary:
            parts.append(element.summary)
        if element.caption:
            parts.append(element.caption)
        if element.content:
            parts.append(element.content)
    else:
        # 正文标题列表公式：原文
        if element.content:
            parts.append(element.content)
        if element.caption:
            parts.append(element.caption)
    # 合并去空白
    return "\n".join(part.strip() for part in parts if part and part.strip())


# 标识符范围正则：字母前缀加数字编号到同前缀编号的区间
# 写法（如 X000~X005、T0～T191、A12~A20），右端可省略
# 前缀（X000~005）。只认形态不认具体编号体系，换工业/
# 医学/法律资料的编号范围同法适用；纯数值区间（500~3000）
# 不在此列，由数值 token 处理
_IDENTIFIER_RANGE_PATTERN = re.compile(
    r"([A-Za-z]{1,6})(\d{1,6})\s*[~～〜]\s*"
    r"(?:([A-Za-z]{1,6}))?(\d{1,6})"
)
# 连字符字母标识正则：无数字的连字符专名（如 CC-Link、
# PROFI-NET 一类协议/产品名形态）。至少两段、每段至少
# 两字母，防 I/O、A-B 一类过泛写法冒充强实体
_HYPHEN_ALPHA_PATTERN = re.compile(
    r"[A-Za-z]{2,}(?:-[A-Za-z]{2,})+"
)


def _identifier_range_compact(
    # 范围正则匹配对象，组为左前缀/左编号/右前缀/右编号
    match: re.Match,
) -> str:
    """把标识符范围匹配归一为压紧串，如 x000~x005。

    入参：match 范围正则匹配。返回值：左端压紧串加 ~ 加
    右端压紧串；右端省略前缀时补左前缀，右端前缀与左端
    不同时返回空串表示不是同一编号体系的范围（调用方
    跳过）。编号保留原文位数不补零：X005 与 X5 是资料里
    的不同写法，补零归一会把不同编号体系误判同范围。
    """
    # 左前缀与右前缀统一小写比对，右端省略时沿用左前缀
    left_prefix = match.group(1).lower()
    right_prefix = (match.group(3) or left_prefix).lower()
    if right_prefix != left_prefix:
        return ""
    return (
        f"{left_prefix}{match.group(2)}"
        f"~{right_prefix}{match.group(4)}"
    )


def _identifier_tokens(
    # 待抽取文本，问题或元素索引文本
    text: str,
) -> list[str]:
    """抽标识符压紧词元供 BM25 精确召回，保序去重。

    入参：text 文本。返回值：型号串压紧形、标识符范围
    压紧形、连字符专名压紧形的词元列表。分词口径下
    X000~X005 被切成 x000 与 x005 两词，X000~X007 的
    错误行同样命中 x000、BM25 分不清哪一行是问题所问
    范围；整段范围词元只命中确切范围行。型号同理：
    FX3G-14M 切成 fx3g 与 14m 后别家型号行也沾边，压紧
    词元 fx3g14m 只命中本型号行（通配符写法行靠字面分
    的通配匹配补，见 _entity_in_text）。只认标识符形态，
    不含任何领域词表。
    """
    # 词元收集表，保序去重
    tokens: list[str] = []
    # 范围词元优先登记，范围端点不再单独登记防错误行沾边
    range_spans: list[tuple[int, int]] = []
    for match in _IDENTIFIER_RANGE_PATTERN.finditer(text or ""):
        compact = _identifier_range_compact(match)
        if compact:
            range_spans.append((match.start(), match.end()))
            if compact not in tokens:
                tokens.append(compact)
    # 型号串压紧词元：范围内的端点跳过，已由范围词元覆盖
    for start, end, token in _specific_model_tokens(text or ""):
        if any(
            span_start <= start < span_end
            for span_start, span_end in range_spans
        ):
            continue
        compact = _compact_entity(token)
        if compact and compact not in tokens:
            tokens.append(compact)
    # 连字符专名压紧词元：分词会切成两段通用词，压紧形
    # 才区分得了同名协议/产品行与沾边片段
    for match in _HYPHEN_ALPHA_PATTERN.finditer(text or ""):
        compact = _compact_entity(match.group())
        if compact and compact not in tokens:
            tokens.append(compact)
    return tokens


def bm25_index_tokens(
    # 解析元素行
    element: DocumentElement,
    # 资料标题，与 element_index_text 同口径传入
    title: str = "",
) -> list[str]:
    """组装元素 BM25 语料词元，标题词元加权重复。

    入参：element 元素、title 资料标题。返回值：词元列表，
    正文部分与 element_index_text 分词一致（含标题 1 次），
    再补 (BM25_TITLE_TOKEN_WEIGHT - 1) 份标题词元，使标题
    词总词频为正文同词的 3 倍。BM25 按词频与文档长度
    打分，重复标题词元即标题命中加权：问题含资料名/系
    列名时目标资料片段排前，模板正文偶然含同词的别家
    片段不靠正文词频反超。向量路不重复标题，避免标题
    稀释正文语义；引用原文不含重复词，不受影响。
    """
    # 基础词元：标题加章节摘要原文，与向量索引文本同源
    tokens = tokenize(element_index_text(element, title))
    # 标题词元补份数：总权重减索引文本已含的一份
    title_tokens = tokenize(title or "")
    if title_tokens and BM25_TITLE_TOKEN_WEIGHT > 1:
        tokens = tokens + title_tokens * (
            BM25_TITLE_TOKEN_WEIGHT - 1
        )
    # 标题中文二/三元组补两份：分词口径下人名与资料
    # 名常被切碎（标题里专名与后缀连写、问题里专名与
    # 动词连写，切分结果不一致就召不回），n 元组让专
    # 名整段子串可被 BM25 精确命中；只加标题不加正文，
    # 语料规模可控，查询侧同口径见 bm25_query_tokens
    tokens = tokens + _chinese_ngrams(title or "") * 2
    # 标识符压紧词元补两份：型号/编号范围/连字符专名
    # 整段入语料，问题点名时确切规格行 BM25 排前；整表
    # 元素词元多、长度归一化惩罚重，深处规格行靠标识符
    # 词元的高 IDF 拉回候选。查询侧同口径见
    # bm25_query_tokens，两侧缺一侧都命中不了
    tokens = tokens + _identifier_tokens(
        element_index_text(element, title)
    ) * 2
    return tokens


def _chinese_ngrams(
    # 待切 n 元组的文本
    text: str,
) -> list[str]:
    """抽中文连续段的二/三元组，专名子串精确召回用。

    入参：text 文本。返回值：保序去重 n 元组列表。只
    做通用字面切分，不识别人名/主题词本身，换资料领
    域同法适用。
    """
    # n 元组收集表，保序去重
    grams: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        for size in (2, 3):
            for index in range(len(run) - size + 1):
                gram = run[index:index + size]
                if gram not in grams:
                    grams.append(gram)
    return grams


def bm25_query_tokens(
    # 用户问题或查询改写文本
    query: str,
) -> list[str]:
    """组装 BM25 查询词元：分词加中文二/三元组。

    入参：query 查询文本。返回值：词元列表。与语料侧
    bm25_index_tokens 的标题 n 元组同口径：问题专名
    与动词连写时三元组仍能命中标题中的专名整段，防
    模板资料通用字段词把目标资料挤出 BM25 召回。虚
    词 n 元组剔除，防通用片段稀释专名权重。
    """
    # 基础分词词元与已登记集合
    tokens = tokenize(query)
    seen = set(tokens)
    # 补中文 n 元组：虚词与泛词不补
    for gram in _chinese_ngrams(query):
        if gram in seen or gram in _QUERY_STOPWORDS:
            continue
        if gram in _LITERAL_FUNCTION_WORDS:
            continue
        seen.add(gram)
        tokens.append(gram)
    # 补标识符压紧词元：与语料侧 bm25_index_tokens 同
    # 口径，型号/编号范围/连字符专名整段命中确切行，
    # 范围端点单字词不再让相邻错误范围行同分竞争
    for token in _identifier_tokens(query):
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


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
    返回值：子块列表；短文本单块。超长表格（HTML 或
    Markdown）按行分块且每块重复表头行：旧字符窗口把
    深处规格行切成无表头、无行首标签的碎片，数值与所
    属型号/项目脱钩，向量语义被整表 HTML 标签稀释，
    规格行排不进召回（测评多题整表在库却未召回）。按
    行分块后每块是表头加若干完整行，行内型号、项目与
    数值同块共现。非表格长文本仍按字符窗口拆分并保留
    重叠防语义切断。只认表格形态，不看资料领域。
    """
    # 短文本直接单块
    if len(text) <= max_chars:
        return [text] if text else []
    # 表格行抽取：HTML 行或 Markdown 行，行数至少三行
    # （表头加两行数据）才按行分块，零星竖线文本不误判
    rows = _table_rows(text)
    if len(rows) >= 3:
        # 表头行：首行；Markdown 分隔行紧随表头一并带上
        header = rows[0]
        data_rows = rows[1:]
        if data_rows and _is_table_separator_row(data_rows[0]):
            header = header + "\n" + data_rows[0]
            data_rows = data_rows[1:]
        # 表格外前置文本（标题/章节/摘要）取前段作每块
        # 前缀，保资料与章节语义；过长只取前 200 字，
        # 预算优先给表头与数据行
        first_row_at = text.find(rows[0][:40])
        preamble = text[:first_row_at].strip()[-200:] \
            if first_row_at > 0 else ""
        # 逐行组块：前缀加表头为每块固定开销，数据行
        # 累积到上限换块；单行本身超上限时该行单独成块
        # 再按字符窗口切，防一行巨表整块超模型输入
        chunks: list[str] = []
        fixed = "\n".join(
            part for part in (preamble, header) if part
        )
        current: list[str] = []
        current_len = len(fixed)
        for row in data_rows:
            if current and current_len + len(row) + 1 > max_chars:
                chunks.append(
                    "\n".join([fixed] + current)
                    if fixed else "\n".join(current)
                )
                current = []
                current_len = len(fixed)
            current.append(row)
            current_len += len(row) + 1
        if current:
            chunks.append(
                "\n".join([fixed] + current)
                if fixed else "\n".join(current)
            )
        # 超上限块（单行巨表）再字符切分兜底，其余原样
        result: list[str] = []
        for chunk in chunks:
            if len(chunk) <= max_chars:
                result.append(chunk)
            else:
                step = max(1, max_chars - overlap)
                for start in range(0, len(chunk), step):
                    result.append(chunk[start:start + max_chars])
                    if start + max_chars >= len(chunk):
                        break
        return result
    # 非表格长文本：子块列表与步长，窗口滑动拆分
    chunks = []
    step = max(1, max_chars - overlap)
    for start in range(0, len(text), step):
        chunk = text[start:start + max_chars]
        if chunk:
            chunks.append(chunk)
        if start + max_chars >= len(text):
            break
    return chunks


def _table_rows(
    # 待抽取文本，可能含 HTML 或 Markdown 表格
    text: str,
) -> list[str]:
    """抽取文本中的表格行原文列表，保序。

    入参：text 文本。返回值：HTML 表格的 tr 行或
    Markdown 表格的竖线行列表；无表格返回空。HTML 行
    优先：MinerU 整表多为 HTML，行内标签保留原样供向
    量与精排理解列结构。Markdown 行只认以竖线起止的
    整行，防正文偶然竖线误判成表。只认形态不看领域。
    """
    # HTML 行：tr 起止整段，跨行匹配
    html_rows = re.findall(
        r"<tr\b.*?</tr>", text or "",
        flags=re.IGNORECASE | re.DOTALL,
    )
    if len(html_rows) >= 3:
        return [row.strip() for row in html_rows if row.strip()]
    # Markdown 行：整行竖线起止且至少两个竖线分隔列
    markdown_rows = [
        line.strip() for line in (text or "").splitlines()
        if line.strip().startswith("|")
        and line.strip().endswith("|")
        and line.count("|") >= 3
    ]
    return markdown_rows if len(markdown_rows) >= 3 else []


def _is_table_separator_row(
    # 表格行原文
    row: str,
) -> bool:
    """判 Markdown 分隔行（竖线加连字符冒号组成）。

    入参：row 行原文。返回值：整行只含竖线、连字符、
    冒号与空白且含连字符时 True。分块与精排摘录时分
    隔行随表头走，不单独占数据行预算。
    """
    stripped = (row or "").strip()
    return bool(stripped) and "-" in stripped and all(
        char in "|-: " for char in stripped
    )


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


# 通用单位等价表：别名 -> (量纲, 换算到基准单位的倍率,
# 备选倍率或 None)。数字校验按「数值加单位」整体核对，
# 不再只比裸数字：证据写 128KB、回答写 128M字节，裸数字
# 都是 128 却差 1024 倍，必须拦下（2026-12-28 实测
# S7-1200 工作存储器被答成 128M 字节）。等价只在同一
# 量纲内成立，容量、长度、质量、时间、百分比互不冒充；
# 容量保留 1024 与 1000 两种进制口径（50KB 既可写
# 51200 字节也可写 0.05MB），其余量纲倍率唯一。单字母
# 单位按大小写区分量纲：大写 K/M/G 为容量，小写 m 为
# 米、g 为克，避免同一字母跨量纲误配。新领域资料出现
# 新单位时只往本表加别名，不改校验逻辑。
# 单位 Unicode 变体归一表：逐字等长替换，位置与原文
# 对齐。解析产物与模型写法常混用微符号 µ（U+00B5）
# 与希腊字母 μ（U+03BC）、欧姆符号 Ω（U+2126）与
# 希腊大写 Ω、全角字母与半角字母：旧口径只认希腊
# 字母写法，证据写 µs 时数值只剩裸数 0.065，回答写
# 0.065μs/微秒按时间量纲换算后与裸数对不上，整句
# 被判无依据剥离、多声明同句时整答挽救为空走拒答
# （测评 tech-01 stage=ok、hitCount 8 却零引用）。
# 只归一同一符号的兼容变体，不改数值与量纲，换任
# 何资料领域同法适用
_UNIT_VARIANT_TRANSLATION = {
    # 微符号与数学斜体 mu 归一为希腊小写 mu
    ord("µ"): "μ", ord("𝜇"): "μ",
    # 欧姆符号归一为希腊大写 Omega
    ord("Ω"): "Ω",
    # 全角英文字母归一为半角，单位写法差异不误拦
    **{
        ord(chr(0xFF21 + offset)): chr(0x41 + offset)
        for offset in range(26)
    },
    **{
        ord(chr(0xFF41 + offset)): chr(0x61 + offset)
        for offset in range(26)
    },
}
_UNIT_EQUIVALENTS: dict[str, tuple[str, float, float | None]] = {
    # 容量，基准单位字节
    "b": ("capacity", 1, None), "byte": ("capacity", 1, None),
    "bytes": ("capacity", 1, None), "字节": ("capacity", 1, None),
    "kb": ("capacity", 1024, 1000), "kib": ("capacity", 1024, None),
    "kbyte": ("capacity", 1024, 1000), "kbytes": ("capacity", 1024, 1000),
    "mbyte": ("capacity", 1024 ** 2, 1000 ** 2),
    "mbytes": ("capacity", 1024 ** 2, 1000 ** 2),
    "gbyte": ("capacity", 1024 ** 3, 1000 ** 3),
    "gbytes": ("capacity", 1024 ** 3, 1000 ** 3),
    "千字节": ("capacity", 1024, 1000),
    "mb": ("capacity", 1024 ** 2, 1000 ** 2),
    "mib": ("capacity", 1024 ** 2, None),
    "兆字节": ("capacity", 1024 ** 2, 1000 ** 2),
    "gb": ("capacity", 1024 ** 3, 1000 ** 3),
    "gib": ("capacity", 1024 ** 3, None),
    "吉字节": ("capacity", 1024 ** 3, 1000 ** 3),
    "tb": ("capacity", 1024 ** 4, 1000 ** 4),
    "tib": ("capacity", 1024 ** 4, None),
    "太字节": ("capacity", 1024 ** 4, 1000 ** 4),
    # 容量口语写法：128M字节、50K字节等同 MB、KB
    "k字节": ("capacity", 1024, 1000),
    "m字节": ("capacity", 1024 ** 2, 1000 ** 2),
    "g字节": ("capacity", 1024 ** 3, 1000 ** 3),
    # 容量单字母缩写，仅大写
    "K": ("capacity", 1024, 1000),
    "M": ("capacity", 1024 ** 2, 1000 ** 2),
    "G": ("capacity", 1024 ** 3, 1000 ** 3),
    # 长度，基准单位米
    "mm": ("length", 0.001, None), "毫米": ("length", 0.001, None),
    "cm": ("length", 0.01, None), "厘米": ("length", 0.01, None),
    "m": ("length", 1, None), "米": ("length", 1, None),
    "km": ("length", 1000, None), "千米": ("length", 1000, None),
    "公里": ("length", 1000, None),
    # 质量，基准单位克
    "mg": ("mass", 0.001, None), "毫克": ("mass", 0.001, None),
    "g": ("mass", 1, None), "克": ("mass", 1, None),
    "kg": ("mass", 1000, None), "千克": ("mass", 1000, None),
    "公斤": ("mass", 1000, None),
    "t": ("mass", 1000000, None), "吨": ("mass", 1000000, None),
    # 时间，基准单位秒
    "ms": ("time", 0.001, None), "毫秒": ("time", 0.001, None),
    "s": ("time", 1, None), "sec": ("time", 1, None),
    "秒": ("time", 1, None),
    "min": ("time", 60, None), "分钟": ("time", 60, None),
    "h": ("time", 3600, None), "hr": ("time", 3600, None),
    "小时": ("time", 3600, None),
    # 百分比，基准为百分点本身
    "%": ("percent", 1, None),
    # 功率，基准单位瓦：规格表消耗功率常只在表头标 W、
    # 单元格写裸数值，单位继承见 _inherited_table_unit
    "w": ("power", 1, None), "kw": ("power", 1000, None),
    "瓦": ("power", 1, None), "千瓦": ("power", 1000, None),
    # 视在功率，基准单位伏安，与功率不同量纲不互冒充
    "va": ("apparent_power", 1, None),
    "kva": ("apparent_power", 1000, None),
    # 电压，基准单位伏；24VDC 这类后缀写法数值抽取只
    # 认裸数值 24，回答 24V 靠基准值相等放行不误拦
    "v": ("voltage", 1, None), "mv": ("voltage", 0.001, None),
    "kv": ("voltage", 1000, None), "伏": ("voltage", 1, None),
    # 电流，基准单位安
    "a": ("current", 1, None), "ma": ("current", 0.001, None),
    "安": ("current", 1, None), "毫安": ("current", 0.001, None),
    # 频率，基准单位赫兹
    "hz": ("frequency", 1, None),
    "khz": ("frequency", 1000, None),
    "mhz": ("frequency", 1000000, None),
    "赫兹": ("frequency", 1, None),
    # 电阻，基准单位欧姆，Ω 与千欧写法同量纲换算
    "Ω": ("resistance", 1, None), "欧姆": ("resistance", 1, None),
    "kΩ": ("resistance", 1000, None),
    "千欧": ("resistance", 1000, None),
    "mΩ": ("resistance", 1000000, None),
    # 微秒/纳秒并入时间量纲，运算速度类规格表常用
    "μs": ("time", 0.000001, None), "us": ("time", 0.000001, None),
    # 微秒英文全写与大写 S 写法：解析产物与模型写法
    # 常混用 μsec/usec/μS，旧表只认 μs 时证据侧数值
    # 只剩裸数、回答带单位声明量纲对不上整句被剥
    "μsec": ("time", 0.000001, None),
    "usec": ("time", 0.000001, None),
    "μS": ("time", 0.000001, None),
    "ns": ("time", 0.000000001, None),
    "微秒": ("time", 0.000001, None),
    # 纳秒/皮秒中文写法：回答把微秒级数值换算成纳秒
    # 写法时旧表无此单位、数值只剩裸数与证据带单位
    # 声明对不上，多声明同句时整句挽救为空走拒答
    "纳秒": ("time", 0.000000001, None),
    "皮秒": ("time", 0.000000000001, None),
    # 传输速率，基准 bit/s：通信规格表常用 kbps/Mbps
    # 写法，旧表缺此量纲时速率数值只剩裸数字、字面
    # 匹配与声明校验都分不清速率与其它同值数字
    "bps": ("rate", 1, None), "kbps": ("rate", 1000, None),
    "mbps": ("rate", 1000000, None),
    "gbps": ("rate", 1000000000, None),
}

# 单位别名正则：长别名优先，防 MB 被 M 先截走；英文别名
# 后不许再跟英文字母，防把普通英文词首字母当单位
_UNIT_PATTERN = (
    r"(?:千字节|兆字节|吉字节|太字节|K\s*字节|M\s*字节|G\s*字节|字节"
    r"|毫米|厘米|千米|公里|毫克|千克|公斤|毫秒|分钟|小时"
    r"|千瓦|千欧|欧姆|赫兹|微秒|纳秒|皮秒|毫安|瓦|伏|安|米|克|吨|秒|%"
    r"|KiB|MiB|GiB|TiB|Kbytes|Kbyte|Mbytes|Mbyte|Gbytes|Gbyte|KB|MB|GB|TB|bytes|byte|mm|cm|km"
    r"|kHz|MHz|Hz|kVA|VA|kW|mV|kV|mA|kΩ|MΩ|Ω|kΩ|MΩ|Ω"
    # 微秒变体长者优先：μsec/usec/μS 与上标标签隔断
    # 的 μ<sup>s</sup> 形态都认同一单位，防证据侧数值
    # 丢量纲后回答带单位声明被判无依据
    r"|μsec|µsec|usec|μ(?:<[^>]+>)+s|μs|µs|μS|µS|us|ns"
    r"|Gbps|Mbps|kbps|bps"
    r"|mg|kg|ms|min|sec|hr|[KMG]|[BbtshgmWVA])(?![A-Za-z])"
)


def _extract_numeric_claims(
    # 待抽取文本，型号串已由调用方移除或遮蔽
    text: str,
) -> list[dict]:
    """抽取数值声明，保留数值、单位与量纲供整体核对。

    入参：text 文本。返回值：声明字典列表，每项含 raw
    原文、start 起始位置、number 数值、unit 单位别名
    （无单位为 None）、dimension 量纲（无单位为 None）、
    base_values 换算到基准单位的数值集合（容量含两种
    进制口径）。阿拉伯数字与带量词或单位的中文数字都
    抽；无单位数字是裸声明，带单位数字必须连单位一起
    与证据核对，128M字节不得靠裸数字 128 命中 128KB。
    """
    # 全角数字与小数点、百分号转半角，单位 Unicode
    # 变体（µs/Ω/全角字母）同口径归一，逐字等长替
    # 换位置不变，证据与回答写法不同不误判无依据
    normalized = text.translate(str.maketrans(
        "０１２３４５６７８９．％", "0123456789.%"
    )).translate(_UNIT_VARIANT_TRANSLATION)
    # 声明收集，按出现顺序
    claims: list[dict] = []
    # 阿拉伯数字加可选单位：千分位写法优先整体匹配
    for match in re.finditer(
        r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        # 数值与单位间允许空白或 HTML 标签隔断：解析
        # 产物常把单位拆到相邻单元格或上标标签里，旧
        # 口径只认空白相邻时证据数值丢量纲、回答带单
        # 位声明整句被判无依据剥离
        r"(?:\s|<[^>]+>)*(" + _UNIT_PATTERN + r")?",
        normalized,
    ):
        claims.append(_make_numeric_claim(
            match.group(), match.start(),
            float(match.group(1).replace(",", "")),
            match.group(2),
        ))
    # 中文数字加量词或单位：六十四点、一百二十八兆字节；
    # 日常用语（一下、一般）无量词不抽，不误判声明
    for match in re.finditer(
        r"([零〇一二两三四五六七八九十百千万亿]+)"
        r"\s*(" + _UNIT_PATTERN + r"|[点个台条项倍页年月日元])",
        normalized,
    ):
        value = _chinese_number_value(match.group(1))
        if value is None:
            continue
        # 量词不是量纲单位时按裸声明处理
        unit = match.group(2)
        claims.append(_make_numeric_claim(
            match.group(), match.start(), float(value),
            unit if _unit_entry(unit) else None,
        ))
    # 按位置排序，中文与阿拉伯声明混排时顺序一致
    claims.sort(key=lambda item: item["start"])
    return claims


def _unit_entry(
    # 单位别名原文，可为 None
    unit: str | None,
) -> tuple[str, float, float | None] | None:
    """查单位等价表，返回 (量纲, 倍率, 备选倍率) 或 None。

    入参：unit 单位别名。返回值：表项或 None。单字母
    K/M/G 与 m/g 按大小写区分量纲，其余别名不分大小写。
    """
    if not unit:
        return None
    # 单位原文先归一 Unicode 变体（µs 与 μs、Ω 与
    # Ω、全角字母与半角），再查等价表，写法差异不
    # 把同一单位判成未知单位丢量纲
    # 去空白与 HTML 标签：μ<sup>s</sup> 一类标签隔断
    # 写法归一为 μs 再查表，量纲不因标签丢失
    compact = re.sub(r"<[^>]+>", "", unit).replace(
        " ", ""
    ).translate(
        _UNIT_VARIANT_TRANSLATION
    )
    if compact in _UNIT_EQUIVALENTS:
        return _UNIT_EQUIVALENTS[compact]
    return _UNIT_EQUIVALENTS.get(compact.lower())


def _make_numeric_claim(
    # 声明原文，如 128M字节
    raw: str,
    # 声明在文本中的起始位置
    start: int,
    # 声明数值部分
    number: float,
    # 单位别名原文，无单位为 None
    unit: str | None,
) -> dict:
    """组装单条数值声明字典。

    入参：raw 原文、start 位置、number 数值、unit 单位。
    返回值：声明字典。带单位时 base_values 为换算到
    基准单位的数值集合（容量两种进制各一份）；无单位
    时量纲为空、base_values 只含数值本身。
    """
    entry = _unit_entry(unit)
    if entry is None:
        return {
            "raw": raw, "start": start, "number": number,
            "unit": None, "dimension": None,
            "base_values": {number},
        }
    dimension, factor, alt_factor = entry
    base_values = {number * factor}
    if alt_factor is not None:
        base_values.add(number * alt_factor)
    return {
        "raw": raw, "start": start, "number": number,
        "unit": unit, "dimension": dimension,
        "base_values": base_values,
    }


def _numeric_claim_grounded(
    # 待核对的回答数值声明
    claim: dict,
    # 允许来源的数值声明列表（证据或问题）
    allowed_claims: list[dict],
) -> bool:
    """判断一条数值声明是否在允许来源中有依据。

    入参：claim 回答声明、allowed_claims 允许声明。
    返回值：是否有据。带单位声明只认同量纲且换算到
    基准单位后相等的允许声明（128MB 认 128M字节、
    131072KB，不认 128KB），或数值恰等于其基准换算值
    的裸声明（证据直接写字节数）；裸声明认同数值裸
    声明，也认数值部分或基准换算值相等的带单位声明
    （回答只写 51200、证据写 50KB 不误拦），但裸声明
    的宽松不反向放行带单位声明的单位错误。
    """
    # 数值相等判定：相对容差吸收浮点换算误差
    def _close(left: float, right: float) -> bool:
        return abs(left - right) <= 1e-6 * max(1.0, abs(left), abs(right))

    for allowed in allowed_claims:
        if claim["unit"] is not None:
            if allowed["unit"] is not None:
                if allowed["dimension"] != claim["dimension"]:
                    continue
                if any(
                    _close(mine, theirs)
                    for mine in claim["base_values"]
                    for theirs in allowed["base_values"]
                ):
                    return True
            elif any(
                _close(base, allowed["number"])
                for base in claim["base_values"]
            ):
                return True
        else:
            if _close(claim["number"], allowed["number"]):
                return True
            if any(
                _close(claim["number"], base)
                for base in allowed["base_values"]
            ):
                return True
    return False


def _is_numeric_unit_token(
    # 待判定词形，如 50KB、1211C
    token: str,
) -> bool:
    """判断词形是否为数值加单位而非型号串。

    入参：token 词形。返回值：50KB、128MB 这类数字加
    单位返回 True，1211C、Q06HCPU 这类型号返回 False。
    型号正则扩到数字开头后，数值加单位形似型号，须先
    排除，否则 50KB 被当型号遮蔽、数值校验无从下手。
    """
    # 斜杠数值枚举链：规格表同一格以斜杠并列多个
    # 带单位数值（速率档位逐档连写一类）时整串形
    # 似斜杠型号，旧口径当型号遮蔽、格内数值在允
    # 许声明池中全部消失，回答照抄该清单反被判无
    # 依据（测评 tech14）。各斜杠段都是数值加单位
    # 时整串是数值清单不是型号；含字母段的真斜杠
    # 型号不误伤。末段可能被小数点截断只剩纯数值
    # （档位链在小数档位处断开），纯数值段同样不
    # 算型号段
    slash_parts = token.split("/")
    if len(slash_parts) >= 2 and all(
        re.fullmatch(r"\d+(?:\.\d+)?", part)
        or (
            (
                part_match := re.fullmatch(
                    r"\d+(?:\.\d+)?(.+)", part
                )
            ) and _unit_entry(
                part_match.group(1)
            ) is not None
        )
        for part in slash_parts
    ):
        return True
    match = re.fullmatch(r"\d+(?:\.\d+)?(.+)", token)
    return bool(match and _unit_entry(match.group(1)) is not None)


def _mask_model_tokens(
    # 待遮蔽文本
    text: str,
    # 型号串正则，与 validate_answer_claims 共用口径
    model_pattern: str,
    # 是否以等长空格遮蔽（同句配对需保持位置不变）
    keep_length: bool = False,
) -> str:
    """遮蔽型号串但保留纯单位词，供数值声明抽取。

    入参：text 文本、model_pattern 型号正则、keep_length
    是否等长遮蔽。返回值：遮蔽后文本。KB、MB 这类纯
    单位词形似型号串，若一并遮蔽，128MB 只剩裸数字
    128，单位校验无从下手（2026-12-28 实测根因之一）；
    故单位等价表中的纯字母别名原样保留，含数字的真
    型号串才遮蔽，型号内数字不冒充数值依据。
    """
    def _replace(match: re.Match) -> str:
        # 当前词形：纯单位词保留，其余遮蔽
        token = match.group()
        if not any(char.isdigit() for char in token) \
                and _unit_entry(token) is not None:
            return token
        # 数值加单位（50KB）不是型号，不遮蔽
        if _is_numeric_unit_token(token):
            return token
        return " " * len(token) if keep_length else " "

    return re.sub(model_pattern, _replace, text)



def _claim_context_keywords(
    # 回答中含数值声明的句子原文
    sentence: str,
) -> set[str]:
    """抽取数值声明所在句的上下文关键词，供窗口核对。

    入参：sentence 回答句子。返回值：关键词集合，含英文词
    （小写、至少两字母）与中文二元词组；虚词参与的二元
    组剔除。只用于判断证据中与声明数值相邻的窗口是否在
    谈同一件事，不做语义分类：同义词改写靠调用方「关键词
    未在证据中出现则不核对」兜底，不硬编码领域同义词。
    """
    # 关键词集合，英文词与中文二元组统一小写存放
    keywords: set[str] = set()
    # 英文词：RAM、CPU 等缩写保留，单位词由数值抽取处理
    for word in re.findall(r"[A-Za-z]{2,}", sentence):
        if _unit_entry(word) is None:
            keywords.add(word.lower())
    # 中文二元组：工作存储器拆工作/作存/存储/储器，
    # 任一命中证据窗口即算上下文相关
    stop_chars = set("的是为有在和与及或了个之其该此")
    for run in re.findall(r"[\u4e00-\u9fff]+", sentence):
        for index in range(len(run) - 1):
            pair = run[index:index + 2]
            if not any(char in stop_chars for char in pair):
                keywords.add(pair)
    return keywords


# 型号串正则：可字母开头（Q06HCPU）也可数字开头（1211C），
# 数值加单位形似型号（50KB）由 _is_numeric_unit_token 排除。
# 校验与型号限定后处理共用同一口径，换资料领域不改代码。
_MODEL_TOKEN_PATTERN = (
    r"[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*"
    r"|\d+[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)*"
)


def _compact_entity(
    # 型号串原文
    token: str,
) -> str:
    """型号串压紧形态：小写去空格连字符等分隔符。

    入参：token 型号原文。返回值：压紧串，供写法差异
    （S7-1200 与 S71200）下判同与判已出现。全半角先
    NFKC 归一（全角字母数字、～波浪线），范围分隔符
    ～〜统一为 ~ 并保留：范围是实体范围本身，删掉就
    分不清 X000~X005 与 X000X005 拼接串；连字符仍删，
    型号写法差异靠压紧判同。表格通配符 □ 保留，供
    _entity_in_text 通配匹配。
    """
    normalized = unicodedata.normalize("NFKC", token or "")
    normalized = normalized.replace("～", "~").replace("〜", "~")
    return re.sub(r"[\s\-/_ ,，]", "", normalized.lower())


def _entity_in_text(
    # 实体压紧串，如 fx3g、fx3ga60mcm、x000~x005
    compact: str,
    # 候选压紧文本（标题/正文/全文，_compact_entity 口径）
    haystack: str,
) -> bool:
    """判实体是否在候选压紧文本中确证出现（带边界与通配）。

    入参：compact 实体压紧串、haystack 候选压紧文本。
    返回值：存在一处确证出现时 True。旧口径纯子串判
    定有两类误判：系列名是别家系列名前缀时子串误命中
    （问 FX3G、FX3GA 手册标题含 fx3g 子串即算正文确
    证，别家规格表与本家同档竞争串答）；表格通配写法
    （FX3GA-60M□-CM）与问题完整型号压紧串对不上、
    确切行反而不算命中。本判定：左邻为字母数字说明
    嵌在更长标识符内不算；实体以数字结尾且右邻为字
    母、或实体是字母加数字加单字母的系列码形态
    （fx3g 后跟 a 延续成另一系列 fx3ga）不算，含第
    二组数字的完整型号右邻字母是后缀变体写法
    （fx3u128m 后跟 r）仍算；候选中的 □/* 通配符可顶替
    实体任一字符、也可作为实体字符间多出的占位符
    （60M□-CM 对 60M-CM）。只认标识符形态，换资料
    领域同法适用。
    """
    if not compact or not haystack:
        return False

    def _boundary_ok(
        # 命中起始位置
        start: int,
        # 命中结束位置（不含）
        end: int,
    ) -> bool:
        """判一处命中的左右边界是否确证（见函数说明）。"""
        # 左边界：左邻字母数字即嵌在更长标识符内
        if start > 0 and haystack[start - 1].isascii() \
                and haystack[start - 1].isalnum():
            return False
        # 右边界：实体数字结尾且右邻字母、或系列码形态
        # （字母加数字加单字母，如 fx3g|a）右邻字母，
        # 标识符延续成另一编号/系列；含第二组数字的
        # 完整型号右邻字母是后缀变体，仍算确证
        if end < len(haystack) \
                and haystack[end].isascii() \
                and haystack[end].isalpha() and (
                    compact[-1].isdigit()
                    or re.fullmatch(r"[a-z]+\d+[a-z]", compact)
                ):
            return False
        return True

    # 快路径：精确子串逐处查边界，整表大文本不跑正则
    search_from = 0
    while True:
        found_at = haystack.find(compact, search_from)
        if found_at < 0:
            break
        if _boundary_ok(found_at, found_at + len(compact)):
            return True
        search_from = found_at + 1
    # 慢路径：候选含通配符才跑通配正则，无通配符时
    # 精确子串未命中即未出现，不做无谓全扫
    if "□" not in haystack and "*" not in haystack:
        return False
    # 通配正则：实体每字符可被候选通配符顶替，字符间
    # 允许候选多出一个通配占位符；其余字符精确匹配
    pattern = "[□*]?".join(
        f"(?:{re.escape(char)}|[□*])" for char in compact
    )
    for match in re.finditer(pattern, haystack):
        # 边界判定与快路径同口径，通配命中不放宽边界
        if _boundary_ok(match.start(), match.end()):
            return True
    return False


def _compact_with_boundaries(
    # 原始文本，标题/章节/正文均可
    text: str,
) -> str:
    """压紧文本但保留分隔符边界，供标识符确证匹配。

    入参：text 原始文本。返回值：小写压紧串，分隔符
    （空格/连字符/斜杠/冒号/分号/逗号/括号等）统一
    替换为边界占位符而非删除。旧口径 _compact_entity
    把分隔符全删，标题中冒号并列的系列清单（如
    「甲系列:乙系列:丙系列编程手册」压紧后相邻系列
    码首尾相连）里每个系列码左右邻都变成字母数字，
    _entity_in_text 边界判定全部失败：本家资料反被
    判兄弟系列冲突、标题锚定与承载归属确证全失效，
    数值规格行整题误拒（测评 tech-12/13）。保留边界
    后并列标识符各自独立，边界口径与原文一致。只认
    分隔符形态，不硬编码系列名，换领域同法适用。
    """
    # 全半角归一与范围分隔符统一，口径与 _compact_entity 一致
    normalized = unicodedata.normalize("NFKC", text or "")
    normalized = normalized.replace("～", "~").replace("〜", "~")
    # 分隔符替换为边界占位符：非字母数字，边界判定放行；
    # 连续分隔符合并为一个占位符，防占位符串干扰匹配
    return re.sub(
        r"[\s\-/_ ,，、:：;；()（）\[\]【】]+",
        "\x00",
        normalized.lower(),
    )


def _entity_in_raw_text(
    # 实体压紧串，如 fx3g、fx3u128mres
    compact: str,
    # 系列段压紧串，可为空串
    series: str,
    # 实体原文，如 FX3U-128MR/ES，供分隔符形态匹配
    raw: str,
    # 候选原始文本，标题/章节/正文未压紧形态
    text: str,
) -> bool:
    """判实体是否在候选原始文本中确证出现，保留分隔边界。

    入参：compact 实体压紧串、series 系列段、raw 实体
    原文、text 候选原始文本。返回值：任一形态确证出现
    时 True。三路并查：压紧串对压紧文本（写法差异判
    同、通配写法，旧口径）；压紧串与系列段对保留边界
    的压紧文本（冒号/斜杠并列标识符清单中各自独立，
    不被相邻标识符粘连毁边界）；实体原文的边界压紧
    形态对保留边界文本（完整型号分隔段逐段对齐）。
    边界判定仍走 _entity_in_text，别家系列名前缀子串
    不误命中。只认标识符与分隔符形态，领域无关。
    """
    # 无实体或无文本直接未确证
    if not compact or not text:
        return False
    # 保留边界的候选压紧文本：并列标识符各自独立
    bounded = _compact_with_boundaries(text)
    # 完整实体与系列段在边界文本中确证（清单形态）
    if _entity_in_text(compact, bounded):
        return True
    if series and _entity_in_text(series, bounded):
        return True
    # 实体原文分隔形态在边界文本中确证（逐段对齐）
    raw_bounded = _compact_with_boundaries(raw or "")
    if raw_bounded and raw_bounded != compact:
        if _entity_in_text(raw_bounded, bounded):
            return True
    # 旧口径兜底：压紧串对全压紧文本，通配写法在此命中
    compact_text = _compact_entity(text)
    if _entity_in_text(compact, compact_text):
        return True
    return bool(
        series and _entity_in_text(series, compact_text)
    )


def _range_overlap_in_text(
    # 问题范围实体压紧串，如 x000~x005
    compact: str,
    # 候选压紧文本
    haystack: str,
) -> bool:
    """判候选是否含与问题范围同前缀且区间重叠的范围。

    入参：compact 范围压紧串、haystack 候选压紧文本。
    返回值：候选有同字母前缀、编号区间与问题区间重叠
    的范围写法时 True。确切范围未命中时给部分信用：
    X000~X007 行与所问 X000~X005 同族相关、值得进精
    排裁决，但不得与确切行同档（调用方给低层级分）。
    只认编号区间形态，不看编号体系含义。
    """
    # 问题范围两端拆前缀与编号，形态不符直接 False
    query_match = re.fullmatch(
        r"([a-z]+)(\d+)~([a-z]+)(\d+)", compact or ""
    )
    if not query_match or query_match.group(1) != query_match.group(3):
        return False
    prefix = query_match.group(1)
    query_low = int(query_match.group(2))
    query_high = int(query_match.group(4))
    if query_low > query_high:
        query_low, query_high = query_high, query_low
    # 候选全部同前缀范围逐个判区间重叠
    for match in re.finditer(
        r"([a-z]+)(\d+)~([a-z]+)(\d+)", haystack or ""
    ):
        if match.group(1) != prefix or match.group(3) != prefix:
            continue
        low = int(match.group(2))
        high = int(match.group(4))
        if low > high:
            low, high = high, low
        if low <= query_high and query_low <= high:
            return True
    return False


def _specific_model_tokens(
    # 待抽取文本
    text: str,
) -> list[tuple[int, int, str]]:
    """抽取文本中的具体型号串位置表。

    入参：text 文本。返回值：(起始, 结束, 型号原文) 列表，
    只留含字母与数字、长度至少 3 且不是数值加单位词形
    （50KB）的串；纯英文词、纯数字、年份都不是型号限定。
    """
    return [
        (match.start(), match.end(), match.group())
        for match in re.finditer(_MODEL_TOKEN_PATTERN, text)
        if len(match.group()) >= 3
        and any(char.isdigit() for char in match.group())
        and any(char.isalpha() for char in match.group())
        and not _is_numeric_unit_token(match.group())
        # 单位每计数写法（2A/1点中的 A/1、5mA/2路中的
        # A/2）不是型号：旧口径把 A/1 当型号遮蔽，2A
        # 只剩裸数值 2，回答写 2A 反被判无依据剥离。
        # 首段为一至三字母、次段纯数字的斜杠串按单位
        # 每计数排除，型号斜杠后缀含字母不受影响
        and not re.fullmatch(
            r"(?:\d+(?:\.\d+)?)?[A-Za-z]{1,3}/\d+",
            match.group(),
        )
    ]


def _table_models_for_claim(
    # 证据片段原文，可能含 Markdown 或 HTML 表格
    fragment: str,
    # 数值声明在片段中的起始位置
    claim_start: int,
) -> tuple[list[str], str, str, str]:
    """从表格结构找数值所属型号，只认同列/同行确证。

    入参：fragment 证据片段、claim_start 数值位置。返回值：
    (型号原文列表, 行与表头上下文, 同列上表头格, 行首格)，
    后两项供表格单位继承（表头或行标签标单位、单元格
    写裸数值时补单位），结构不确定时四项皆空。只认两种
    确证表形：型号在表头同列、数值在该列数据行；型号在
    数据行首列、数值在同行后列。Markdown 表必须有分隔行
    且表头、分隔行、数据行列数一致；HTML 表（MinerU 常见
    输出）表头行与数据行列数一致。表头格或首列格含多个
    型号、表头与首列型号冲突、列数不一致、数值不在表格
    数据行内，一律返回空表示不确定，调用方不补型号。
    实测教训（2026-12-28）：摘要文本「1211C、1212C、
    1214C 工作存储器分别为 25KB、25KB、50KB」曾被就近
    型号簇把三个型号全补到 25KB 上，1214C 实际 50KB，
    串错严重；故非表格文本一律不作型号归属依据。不含
    任何领域词表，换资料领域不改代码。
    """
    # 型号格确证判定：格内恰好一个具体型号才算确证，
    # 多个型号同格无法判定数值归谁，返回 None 表不确定
    def _cell_model(
        # 单元格原文
        cell: str,
    ) -> str | None:
        """取单元格内唯一具体型号。

        入参：cell 单元格文本。返回值：唯一型号原文；
        无型号返回空串，多个型号返回 None 表不确定。
        """
        tokens = [
            token for _s, _e, token in _specific_model_tokens(cell)
        ]
        if len(tokens) > 1:
            return None
        return tokens[0] if tokens else ""

    # 表头同列与行首列两路合并：任一路不确定或两路冲突
    # 都判不确定不补，宁可不补不可串错
    def _merge_models(
        # 表头同列格文本
        header_cell: str,
        # 数据行首列格文本，数值在首列时传空串
        first_cell: str,
    ) -> list[str]:
        """合并表头同列与行首列的型号确证结果。

        入参：header_cell 表头同列格、first_cell 行首列格。
        返回值：确证型号列表，不确定或冲突返回空列表。
        """
        header_model = _cell_model(header_cell)
        first_model = _cell_model(first_cell)
        if header_model is None or first_model is None:
            return []
        models = [m for m in (header_model, first_model) if m]
        if len(models) == 2 and _compact_entity(models[0]) \
                != _compact_entity(models[1]):
            return []
        return models[:1]

    # HTML 表格：MinerU 表格元素常以 <table> 输出，逐行
    # 逐格定位数值所在格，表头取第一行
    if "<tr" in fragment.lower():
        # 全部行与其单元格（格内文本起止位置与原文）
        html_rows: list[list[tuple[int, int, str]]] = []
        for row_match in re.finditer(
            r"<tr\b[^>]*>(.*?)</tr>", fragment, re.I | re.S
        ):
            cells = [
                (
                    row_match.start(1) + cell_match.start(1),
                    row_match.start(1) + cell_match.end(1),
                    re.sub(r"<[^>]+>", "", cell_match.group(1)),
                )
                for cell_match in re.finditer(
                    r"<t[dh]\b[^>]*>(.*?)</t[dh]>",
                    row_match.group(1), re.I | re.S,
                )
            ]
            if cells:
                html_rows.append(cells)
        # 定位数值所在行列，数值不在任一格内即不确定
        for row_index, cells in enumerate(html_rows):
            for column, (cell_start, cell_end, _text) in \
                    enumerate(cells):
                if not cell_start <= claim_start < cell_end:
                    continue
                # 数值在表头行或列数不一致（疑似合并单元格）
                # 都无法确证归属，不补
                if row_index == 0 or len(cells) != len(html_rows[0]):
                    return [], "", "", ""
                header_cell = html_rows[0][column][2]
                first_cell = cells[0][2] if column > 0 else ""
                row_context = " ".join(
                    text for index, (_s, _e, text) in enumerate(cells)
                    if index != column
                ) + " " + " ".join(
                    # 表头数值列本身常是指标名（如工作存储器），
                    # 一并作行上下文核对
                    text for _s, _e, text in html_rows[0]
                )
                return _merge_models(header_cell, first_cell), \
                    row_context, header_cell, first_cell
        return [], "", "", ""

    # Markdown 表格：逐行计算偏移，定位数值所在行
    lines = fragment.splitlines(keepends=True)
    offset = 0
    row_index = -1
    row_offset = 0
    for index, line in enumerate(lines):
        if offset <= claim_start < offset + len(line):
            row_index, row_offset = index, offset
            break
        offset += len(line)
    if row_index < 0 or "|" not in lines[row_index]:
        return [], "", "", ""
    # 表格块：数值行上下连续含竖线的行，块外文本不算表内
    block_start = row_index
    while block_start > 0 and "|" in lines[block_start - 1]:
        block_start -= 1
    block_end = row_index
    while block_end + 1 < len(lines) \
            and "|" in lines[block_end + 1]:
        block_end += 1
    # 分隔行取数值行上方最近一行，表头紧贴其上；多表
    # 粘连时按最近分隔行分段，无分隔行结构不可信不补
    def _is_separator(
        # 待判行原文
        line: str,
    ) -> bool:
        """判一行是否为 Markdown 表格分隔行。

        入参：line 行原文。返回值：各格均为横线加可选
        对齐冒号时 True。
        """
        cells = [cell.strip() for cell in line.strip().split("|")]
        cells = [cell for cell in cells if cell]
        return bool(cells) and all(
            re.fullmatch(r":?-{1,}:?", cell) for cell in cells
        )

    separators = [
        index for index in range(block_start, row_index)
        if _is_separator(lines[index])
    ]
    if not separators:
        return [], "", "", ""
    separator_index = separators[-1]
    # 表头须紧贴分隔行上方且本身不是分隔行
    if separator_index - 1 < block_start \
            or _is_separator(lines[separator_index - 1]):
        return [], "", "", ""
    header_cells = lines[separator_index - 1].split("|")
    row_cells = lines[row_index].split("|")
    separator_cells = lines[separator_index].split("|")
    # 列数不一致说明表格结构已损坏或合并单元格，不补
    if not len(header_cells) == len(row_cells) \
            == len(separator_cells):
        return [], "", "", ""
    # 数值所在单元格序号：按竖线切分后逐格累加长度定位
    column = -1
    cursor = row_offset
    for index, cell in enumerate(row_cells):
        if cursor <= claim_start < cursor + len(cell) + 1:
            column = index
            break
        cursor += len(cell) + 1
    if column < 0:
        return [], "", "", ""
    # 首列序号：行首竖线切出的空串不算首列
    first_column = 1 if row_cells and not row_cells[0].strip() else 0
    header_cell = header_cells[column]
    first_cell = row_cells[first_column] \
        if column > first_column else ""
    row_context = " ".join(
        cell for index, cell in enumerate(row_cells)
        if index != column
    ) + " " + " ".join(
        # 表头数值列本身常是指标名，一并作行上下文核对
        cell for cell in header_cells
    )
    return _merge_models(header_cell, first_cell), row_context, \
        header_cell, first_cell

def _inherited_table_unit(
    # 证据片段原文，可能含表格
    fragment: str,
    # 裸数值声明在片段中的起始位置
    claim_start: int,
) -> str | None:
    """取表格裸数值继承的单位：同列表头或行标签所标单位。

    入参：fragment 证据片段、claim_start 数值位置。返回值：
    单位别名原文，无确证单位返回 None。规格表常把单位
    只写在表头或行标签（如宽度(mm)、消耗功率(W)），
    单元格只写裸数值 90、30；回答写 90mm、30W 时旧
    校验按裸数值与带单位声明比基准值（0.09 对 90）
    误判无依据，整行数字被剥只剩骨架（2026-12-29
    测评 tech 多题）。只认同列表头格与行首标签格中
    括号内或紧随指标名的单位，两处单位量纲冲突时不
    继承；非表格文本不继承，防正文裸数字借远处单位
    放行量级错误。领域无关，只认通用单位表。
    """
    # 表格结构定位：同列表头格与行首标签格
    _models, _context, header_cell, first_cell = \
        _table_models_for_claim(fragment, claim_start)
    # 两处候选单位：括号内优先，其次格内独立单位词
    candidates: list[str] = []
    for cell in (header_cell, first_cell):
        if not cell:
            continue
        # 括号内单位最确证，如宽度(mm)、重量(kg)
        bracketed = re.findall(
            r"[（(]\s*(" + _UNIT_PATTERN + r")\s*[）)]", cell
        )
        found = bracketed or re.findall(
            r"(?<![A-Za-z0-9])(" + _UNIT_PATTERN + r")(?![A-Za-z])",
            cell,
        )
        candidates.extend(found)
    if not candidates:
        return None
    # 量纲冲突不继承：表头与行标签标不同量纲属结构
    # 异常，宁可不补走重答，不猜单位放行
    dimensions = {
        entry[0] for entry in
        (_unit_entry(item) for item in candidates) if entry
    }
    if len(dimensions) != 1:
        return None
    return candidates[0]


def _allowed_claims_with_table_units(
    # 证据片段原文
    fragment: str,
) -> list[dict]:
    """抽取片段数值声明，表格裸数值补继承单位。

    入参：fragment 证据片段。返回值：声明字典列表，
    与 _extract_numeric_claims 同构；裸数值位于表格
    且表头/行标签标了单位时，按该单位组装声明，使
    回答的带单位写法能与证据裸数值同量纲核对。
    """
    # 型号串等长遮蔽后抽数值，位置与原文对齐供表格定位
    masked = _mask_model_tokens(
        fragment, _MODEL_TOKEN_PATTERN, keep_length=True
    )
    claims: list[dict] = []
    for claim in _extract_numeric_claims(masked):
        if claim["unit"] is None:
            inherited = _inherited_table_unit(
                fragment, claim["start"]
            )
            if inherited:
                claim = _make_numeric_claim(
                    claim["raw"], claim["start"],
                    claim["number"], inherited,
                )
        claims.append(claim)
    return claims


def qualify_numeric_claims(
    # 模型回答正文，可能数值未写明对应型号
    content: str,
    # 本次证据原文列表，模型实际看到的出处文本
    evidence_texts: list[str],
    # 用户问题原文，用于实体作用域收窄
    question_text: str = "",
) -> str:
    """给未写型号的数值声明确定性补型号限定。

    入参：content 回答、evidence_texts 证据、question_text
    问题。返回值：补限定后的正文。实测（2026-12-28）：
    问 S7-1200 工作存储器，回答只写「25 KB」并带出处，
    25KB 实际是表格中 CPU 1212C 一列的值，不写型号即
    以偏概全。提示词已要求列全，但小模型仍漏写，故在
    落库前做确定性后处理，不靠重答碰运气：数值句若已
    含具体型号（问题点名的系列名不算，如 S7-1200）则
    不动；否则只按证据表格同列/同行确证找所属型号，
    补成「25 KB（1212C）」。同一数值在多个型号下都
    成立时逐个列出（1211C、1212C）。非表格文本（摘要
    「分别为」列举等）、结构不完整或归属不确定时原样
    保留不补，宁可不补不可串错；候选过多（超过 6 个
    疑似整表罗列）同样不补。型号从证据原文抽取、无领域词表，换医学、法律
    等资料同法适用；补出的型号随后仍过数字型号校验，
    串型号会被校验拦下走重答/挽救。
    """
    if not content or not evidence_texts:
        return content
    # 问题实体作用域与校验一致：问题点名型号时只认含该
    # 型号的证据片段，防把别家文档的型号补进来
    question_entities = {
        _compact_entity(token)
        for _s, _e, token in _specific_model_tokens(question_text)
    }
    if question_entities:
        scoped_evidence = [
            text for text in evidence_texts
            if any(
                entity in _compact_entity(text)
                for entity in question_entities
            )
        ]
    else:
        scoped_evidence = list(evidence_texts)
    if not scoped_evidence:
        return content

    def _candidates(
        # 回答数值声明
        claim: dict,
        # 声明所在句可核对上下文关键词
        checkable: set[str],
        # 回答句中已出现的型号压紧形态集合
        present: set[str],
    ) -> list[str]:
        """找证据表格中与数值声明同列/同行确证的型号候选。

        入参：claim 数值声明、checkable 上下文关键词、
        present 句中已有型号。返回值：型号原文列表，
        按证据出现顺序去重，已在句中出现的型号不重复补。
        """
        found: dict[str, str] = {}
        for fragment in scoped_evidence:
            masked = _mask_model_tokens(
                fragment, _MODEL_TOKEN_PATTERN, keep_length=True
            )
            for allowed in _allowed_claims_with_table_units(fragment):
                if not _numeric_claim_grounded(claim, [allowed]):
                    continue
                # 上下文同窗与校验同口径：数值附近窗口须
                # 谈同一件事，防同文档错行数值借型号
                if checkable:
                    window = fragment[
                        max(0, allowed["start"] - 800):
                        allowed["start"] + 800
                    ].lower()
                    hits = sum(
                        1 for word in checkable if word in window
                    )
                    if hits < min(2, len(checkable)):
                        continue
                # 只认表格同列/同行确证：非表格文本的就近
                # 共现不作归属依据（摘要「分别为」列举曾把
                # 1214C 串到 25KB 上），不确定不补
                models, row_context, _header, _first = \
                    _table_models_for_claim(
                    fragment, allowed["start"]
                )
                if not models:
                    continue
                # 行上下文须与声明句谈同一指标：数值所在行
                # 与表头（除数值格外）至少命中一个可核对词，
                # 防同表错行数值借型号；对不上不补
                # 指标词优先认中文词，cpu 这类拉丁泛词在表头
                # 型号格里也会出现，不能算谈同一指标
                indicator_words = [
                    word for word in checkable
                    if any("\u4e00" <= char <= "\u9fff"
                           for char in word)
                ] or list(checkable)
                if indicator_words and not any(
                    word in row_context.lower()
                    for word in indicator_words
                ):
                    continue
                for token in models:
                    compact = _compact_entity(token)
                    # 问题点名的系列名（如 S7-1200）不是具体
                    # 型号限定，补了仍以偏概全，不作候选；
                    # 句中已出现的型号不重复补
                    if compact not in present \
                            and compact not in question_entities:
                        found.setdefault(compact, token)
        return list(found.values())

    # 逐句处理，保留句末标点与换行原样拼回
    pieces: list[str] = []
    for match in re.finditer(r"[^。；;\n]+[。；;]?|\n", content):
        sentence = match.group()
        if not sentence.strip():
            pieces.append(sentence)
            continue
        # 句中已有具体型号（问题系列名除外）则整句不动：
        # 已写型号的数值不再补，防重复与错配
        present = {
            _compact_entity(token)
            for _s, _e, token in _specific_model_tokens(sentence)
        }
        specific_present = present - question_entities
        if specific_present:
            pieces.append(sentence)
            continue
        # 引用编号、页码定位、行首序号等长遮蔽，不算数值
        masked_sentence = re.sub(
            r"\[\d+\]|第\s*\d+\s*页",
            lambda item: " " * len(item.group()),
            sentence,
        )
        masked_sentence = re.sub(
            r"^\s*\d+[.、)]\s*",
            lambda item: " " * len(item.group()),
            masked_sentence,
        )
        masked_sentence = _mask_model_tokens(
            masked_sentence, _MODEL_TOKEN_PATTERN, keep_length=True
        )
        claims = [
            claim
            for claim in _extract_numeric_claims(masked_sentence)
            # 裸年份不是规格数值，不补型号限定
            if not (
                claim["unit"] is None
                and 1900 <= claim["number"] <= 2099
                and claim["number"] == int(claim["number"])
            )
        ]
        if not claims:
            pieces.append(sentence)
            continue
        # 指标词不按证据过滤：证据里没有指标词说明该数值
        # 行谈的不是同一指标，不能只剩 cpu 等泛词放行
        checkable = _claim_context_keywords(sentence)
        # 自后向前插入限定，前面的声明位置不受影响
        qualified = sentence
        for claim in reversed(claims):
            candidates = _candidates(claim, checkable, present)
            if not candidates or len(candidates) > 6:
                continue
            insert_at = claim["start"] + len(claim["raw"])
            # 裸数值后跟量词（4096点）时限定补在量词之后，
            # 不拆开数值与量词
            if claim["unit"] is None and insert_at < len(qualified) \
                    and qualified[insert_at] in "点个台条项倍页年月日元":
                insert_at += 1
            qualified = (
                qualified[:insert_at]
                + "（" + "、".join(candidates) + "）"
                + qualified[insert_at:]
            )
            # 同句后续声明已补的型号记入 present 防重复
            present.update(
                _compact_entity(token) for token in candidates
            )
        pieces.append(qualified)
    return "".join(pieces)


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
    方明示部分内容已省略，出处只挂保留部分。整句校验
    未通过时再逐子句挽救：多子项结论常写在同一句里
    以逗号/顿号并列（如速度与指令种数个数同句），旧
    口径一处声明无依据整句全弃、其余有依据子项一并
    丢失，挽救为空整答走拒答零引用（测评 tech-01
    stage=ok、hitCount 8 仍拒答）；子句须含数值/型
    号声明或引用且逐子句校验通过才保留，无数值散文
    子句不借挽救保留，防未核对结论混入。
    """
    # 按句末标点切分并保留标点，逐句校验
    # 列表式回答常一行一条无句末标点，换行也切分挽救
    parts = re.split(r"(?<=[。；;\n])", content)
    # 骨架行不保留：纯标题行、只剩标签加冒号的行本身
    # 无结论，数字行被剥后只剩骨架比明示不知道更误导
    # （测评 tech 多题只剩型号标签与省略说明）
    def _is_skeleton(
        # 待判保留片段
        part: str,
    ) -> bool:
        """判片段是否为无结论骨架行。入参片段，出参布尔。"""
        text = part.strip().strip("#-*• ").strip()
        return (
            not text
            or text.endswith((":", "："))
            or part.strip().startswith("#")
        )
    # 保留片段收集：整句校验通过直接保留；整句未通
    # 过时逐子句挽救有依据子项，不整句全弃
    kept: list[str] = []
    for part in parts:
        # 空片段与骨架行不保留，口径同上；显式拒答句
        # 无数值声明、校验恒通过，旧口径被当作有依据
        # 句子原样保留，挽救永不触发下方证据行抽取，
        # 强证据下模型拒答整题零引用。拒答句不保留，
        # 带引用部分作答不算拒答（见 is_knowledge_
        # refusal）仍逐句挽救，口径不变
        if not part.strip() or _is_skeleton(part) \
                or is_knowledge_refusal(part):
            continue
        # 整句校验通过：原样保留，标点与引用不动
        if not validate_answer_claims(
            part, evidence_texts, question_text
        ):
            kept.append(part.strip())
            continue
        # 子句切分：逗号、顿号、冒号并列的多子项结
        # 论逐子句核对，保留子句去尾部分隔符后重组
        clauses = [
            clause.strip().rstrip("，、：:。；;")
            for clause in re.split(r"(?<=[，、：:])", part)
        ]
        # 可保留子句：含数值/型号声明或引用、非骨架、
        # 且逐子句校验通过；无数值散文子句不保留，
        # 防未核对的定性结论借数值子句混入挽救结果
        kept_clauses = [
            clause for clause in clauses
            if len(clause) >= 3
            and not _is_skeleton(clause)
            and re.search(r"\d|\[\d+\]", clause)
            and not validate_answer_claims(
                clause, evidence_texts, question_text
            )
        ]
        if not kept_clauses:
            continue
        # 引用保全：原句引用常挂在句末被剥子句上，
        # 保留子句无引用时把原句首个引用补到末子句，
        # 出处仍挂原句所引片段不凭空新增引用
        if not any(
            re.search(r"\[\d+\]", clause)
            for clause in kept_clauses
        ):
            citation = re.search(r"\[\d+\]", part)
            if citation:
                kept_clauses[-1] += citation.group()
        # 子句重组为一句：分号连接、句号收尾，调用
        # 方明示部分省略后可读性与出处口径不变
        kept.append("；".join(kept_clauses) + "。")
    if kept:
        return "".join(kept)
    # 多子项确定性证据行挽救：模型回答整答未通过校验
    # 且逐句逐子句挽救为空时，旧口径直接走明示不知道
    # 零引用，即使证据池中各子项承载行齐全（测评
    # tech-01 stage=ok、hitCount 8、neighborCount 2
    # 多轮仍整题拒答：摘录稀释、单位写法、额外声明任
    # 一处断裂都整答归零）。此时按子问从证据原文逐字
    # 抽取承载行（内容词与数值同行、所问单位优先，见
    # _bearing_evidence_clauses），逐行再过同一数字型
    # 号校验并挂原片段引用编号，只陈述证据原文不生成
    # 新结论。只认多子项形态（至少两个子问各有承载
    # 行）：单子项回答无依据仍返回空走明示，防串答与
    # 骨架挽救的既有口径不变；作用域只认含问题实体
    # 的片段（无此片段时回落全池，与校验同一口径），
    # 别家资料承载行不借挽救串入。只认问法与共现形
    # 态，不硬编码型号/数值/主题，换领域同法适用
    if not question_text or not evidence_texts:
        return ""
    # 问题实体作用域：与 validate_answer_claims 同口径
    question_entities = {
        _compact_entity(token)
        for _s, _e, token in _specific_model_tokens(
            question_text
        )
    }
    scoped_indexes = [
        index for index, text in enumerate(evidence_texts)
        if not question_entities or any(
            entity in _compact_entity(text)
            for entity in question_entities
        )
    ] or list(range(len(evidence_texts)))
    # 逐子问承载行：(片段下标, 行文, 子问下标)
    bearing_clauses = _bearing_evidence_clauses(
        [evidence_texts[index] for index in scoped_indexes],
        question_text,
    )
    # 至少两个子问各有承载行才挽救，单子项口径不变
    if len({item[2] for item in bearing_clauses}) < 2:
        return ""
    # 逐行校验通过才保留并挂原片段引用编号，出处与
    # 进上下文命中顺序一致；校验不过的行不借挽救放行
    extracted: list[str] = []
    for scoped_index, clause, _sub_index in bearing_clauses:
        if validate_answer_claims(
            clause, evidence_texts, question_text
        ):
            continue
        # 同一行承载多子问只呈现一次，引用编号相同
        rendered = (
            f"{clause}[{scoped_indexes[scoped_index] + 1}]"
        )
        if rendered not in extracted:
            extracted.append(rendered)
    # 子问覆盖已在上方把关至少两个子问有承载行，逐
    # 行校验后至少一行通过即部分挽救，不整答归零
    if not extracted:
        return ""
    return "；".join(extracted) + "。"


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
    忽略大小写与连字符空格，数字连单位整体比对
    （见 _UNIT_EQUIVALENTS 通用单位等价表），千分位
    与尾零归一化，单位写错量级不放行。
    这是防编造的确定性护栏：相关性分数只能保证召回沾边，
    保证不了模型不把沾边片段里的数字安到别的型号上，
    故回答落库前再逐个核对硬声明。
    """
    # 问题实体作用域：问题点名具体型号时，数值与型号
    # 依据只认含该型号的证据片段（标题/章节/正文任一
    # 处出现即可，证据文本已拼标题与章节）。实测教训
    # （2026-12-28）：问 S7-1200 工作存储器，证据池混入
    # 三菱 C 语言控制器手册，其中确有 128M 字节（其它
    # 型号工作 RAM），旧校验把全部证据拼成一池核对，
    # 空格写法 128M 字节本身抽取无误，却靠别家文档的
    # 真数字放行。逐句挽救与重答共用本函数、同样带
    # 问题原文，故三条路径一并受作用域约束，无旁路。
    # 问题未点名型号时不收窄，仍用全部证据；点名但无
    # 片段含该型号时依据只剩问题本身，数值声明判无
    # 依据走明示不知道，不借其它文档数字凑答。跨文档
    # 合法综合若数值片段未复述型号会被拦，防串答优先，
    # 靠重答只答有依据部分与逐句挽救兜底。
    # 型号可字母开头（Q06HCPU）也可数字开头（1211C），
    # 后者旧正则抓不到，回答 1211C 被拆成裸数字 1211
    # 误拦；数值加单位形似型号由 _is_numeric_unit_token
    # 在各使用处排除
    model_pattern = _MODEL_TOKEN_PATTERN
    question_entities = {
        re.sub(r"[\s\-/_ ,，]", "", token.lower())
        for token in re.findall(model_pattern, question_text)
        if any(char.isdigit() for char in token) and len(token) >= 3
        and not _is_numeric_unit_token(token)
    }
    if question_entities:
        scoped_evidence = [
            text for text in evidence_texts
            if any(
                entity in re.sub(r"[\s\-/_ ,，]", "", text.lower())
                for entity in question_entities
            )
        ]
        # 作用域为空时回落全部证据：表格表头常只写系列
        # 名或缩略型号，问题点名的完整型号不在任一片段
        # 原文里，旧口径依据只剩问题本身，回答数字全被
        # 剥只剩骨架。检索已判强证据才进校验，回落全池
        # 仍有数值连单位与上下文同窗校验兜底；作用域
        # 非空时不回落，跨文档串答防线不变
        if not scoped_evidence:
            scoped_evidence = list(evidence_texts)
    else:
        scoped_evidence = list(evidence_texts)
    # 允许来源：问题加作用域内证据原文
    allowed_text = question_text + "\n" + "\n".join(scoped_evidence)
    # 回答先去掉引用编号与行首列表序号，不算数值声明；
    # 「第N页」是出处定位不是资料数值声明，同样去掉，
    # 否则模型标注页码会被误拦（2026-12-28 实测）
    cleaned = re.sub(r"\[\d+\]", "", content)
    cleaned = re.sub(r"第\s*\d+\s*页", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*\d+[.、)]\s*", "", cleaned)
    # 型号串正则已在上方实体作用域处定义，共用口径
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
        if len(token) < 3 or _is_numeric_unit_token(token):
            continue
        compact = re.sub(r"[\s\-/_ ,，]", "", token.lower())
        # 型号带通用前缀或后缀写法不误拦：回答 CPU1211C、
        # 证据只写 1211C（规格表表头常见），或反之。只认
        # 证据中含数字的型号串与回答型号互为子串且较短者
        # 至少 4 字符，防短串偶然包含放行编造型号
        contained = compact in allowed_compact or any(
            len(other) >= 4 and (other in compact or compact in other)
            for other in {
                re.sub(r"[\s\-/_ ,，]", "", item.lower())
                # 证据型号可数字开头（1211C），字母开头
                # 正则抓不到，须用数字字母混合口径抽取
                for item in re.findall(
                    r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*",
                    allowed_text,
                )
                if any(char.isdigit() for char in item)
                and any(char.isalpha() for char in item)
            }
        )
        if not contained and token not in invalid:
            invalid.append(token)
    # 数字校验前移除型号串，型号里的数字不单独算声明，
    # 证据侧同样移除，防拿型号内数字冒充数值依据
    # 等长遮蔽保持字符位置不变，声明位置可回溯到原句
    answer_numeric = _mask_model_tokens(
        cleaned, model_pattern, keep_length=True
    )
    # 允许数值声明逐片段抽取并保留所属片段原文：数值
    # 连单位整体核对（50KB 与 51200 字节、0.05MB 等价，
    # 128M字节不认 128KB），且须与声明上下文同窗出现，
    # 防同文档里把存储卡容量安到工作存储器上。问题本
    # 身作为一个片段，问题已给数字允许复述
    allowed_entries: list[tuple[dict, str]] = []
    for fragment in [question_text] + scoped_evidence:
        # 表格裸数值补表头/行标签继承单位后再核对，
        # 回答带单位写法不因证据单元格省略单位误剥
        for allowed in _allowed_claims_with_table_units(fragment):
            allowed_entries.append((allowed, fragment))
    allowed_claims = [item[0] for item in allowed_entries]
    # 回答句子区间表：(起始, 结束, 句子原文)，供声明
    # 按位置找回上下文关键词
    sentence_spans = [
        (match.start(), match.end(), match.group())
        for match in re.finditer(r"[^。；;\n]+", cleaned)
    ]
    # 作用域证据小写全文：判断上下文关键词是否在证据
    # 中出现过，出现过才有资格做窗口核对；同义改写词
    # 证据里根本没有，不拿它误拦合法回答
    scoped_lower = allowed_text.lower()
    for claim in _extract_numeric_claims(answer_numeric):
        # 无依据声明带单位原文回报，如 128M字节，重答
        # 提示能明确指出错在数值还是单位
        label = claim["raw"].replace(" ", "")
        # 声明所在句与可核对上下文关键词
        sentence = next(
            (text for start, end, text in sentence_spans
             if start <= claim["start"] < end),
            cleaned,
        )
        checkable = {
            word for word in _claim_context_keywords(sentence)
            if word in scoped_lower
        }
        # 有据须同时满足：数值连单位在某片段成立，且该
        # 数值在片段中的相邻窗口（前后 800 字，容规格
        # 表表头与行值距离）含至少一个可核对上下文词；
        # 无可核对词时只看数值本身
        grounded = False
        for allowed, fragment in allowed_entries:
            if not _numeric_claim_grounded(claim, [allowed]):
                continue
            if not checkable:
                grounded = True
                break
            # 窗口 800 字：整表原文入证据后表头/行标签与
            # 深处数值距离常超 400，窗口太小合法数值被拦
            window = fragment[
                max(0, allowed["start"] - 800):
                allowed["start"] + 800
            ].lower()
            # 至少命中两个可核对词（只有一个时命中它）：
            # 单个二元组太泛，存储卡含「存储」不等于在谈
            # 工作存储器，防同文档错行数字借泛词过窗
            hits = sum(1 for word in checkable if word in window)
            if hits >= min(2, len(checkable)):
                grounded = True
                break
        if not grounded and label not in invalid:
            invalid.append(label)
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
            and not _is_numeric_unit_token(match.group())
        ]
        if not model_spans:
            continue
        # 数字位置表：型号串先以等长空格遮蔽再抽数字，
        # 型号内数字不单独成声明，位置保持不变
        masked = _mask_model_tokens(
            sentence, model_pattern, keep_length=True
        )
        for claim in _extract_numeric_claims(masked):
            # 当前声明原文（数值加单位）与位置
            number = claim["raw"].replace(" ", "")
            # 最近前置型号优先，无前置取最近后置型号
            preceding = [
                item for item in model_spans if item[0] < claim["start"]
            ]
            token = (
                preceding[-1][1] if preceding else model_spans[0][1]
            )
            compact = re.sub(r"[\s\-/_ ,，]", "", token.lower())
            # 任一证据片段同时含该型号与该数值声明（连
            # 单位整体核对，128M字节不认同片段的 128KB）
            # 才放行；型号与数字分属不同片段的合法跨片段
            # 综合靠上方最近配对加下方整答挽救兜底，不在
            # 此放宽到同文档共现，防沾边数字安到别型号上
            # 共现作用域：同一资料的相邻片段合并核对。规格
            # 表表头型号与数值行常被解析拆成不同元素、邻居
            # 扩展后分属不同证据片段，逐片段共现会把合法
            # 规格表回答整答拦下（2026-12-28 实测精排
            # strong 仍明示无依据）。证据文本以资料标题加
            # 页码开头，按标题分组即同资料；跨资料仍不合并，
            # 防别家文档数字串答。数值本身另有上下文同窗
            # 校验兜底，同资料错行数字仍会被拦
            def _doc_key(text: str) -> str:
                # 标题为页码标记前部分，无标记时整段为一组
                return re.split(r"第[^页]{0,6}页", text, maxsplit=1)[0]

            groups: dict[str, list[str]] = {}
            for text in scoped_evidence:
                groups.setdefault(_doc_key(text), []).append(text)
            grounded = any(
                any(
                    compact in re.sub(
                        r"[\s\-/_ ,，]", "", text.lower()
                    )
                    or any(
                        len(other) >= 4 and other in compact
                        for other in {
                            re.sub(
                                r"[\s\-/_ ,，]", "", item.lower()
                            )
                            for item in re.findall(
                                r"[A-Za-z0-9]+"
                                r"(?:[-/][A-Za-z0-9]+)*",
                                text,
                            )
                            if any(
                                char.isdigit() for char in item
                            )
                            and any(
                                char.isalpha() for char in item
                            )
                        }
                    )
                    for text in group
                )
                and _numeric_claim_grounded(
                    claim,
                    [
                        item
                        for text in group
                        for item in
                        _allowed_claims_with_table_units(text)
                    ],
                )
                for group in groups.values()
            )
            # 问题已点名的型号不要求再与数值同片段共现：
            # 表格列头常缩略型号，数值行与完整型号分属
            # 片段，数值本身已过连单位与上下文同窗校验，
            # 再要求共现只会把合法规格行整行剥掉。非问题
            # 型号（模型自行引入）仍须同资料共现防串答
            if compact in question_entities:
                grounded = True
            claim = token + "+" + number
            if not grounded and claim not in invalid:
                invalid.append(claim)
    return invalid


def fuse_rankings(
    # 各路召回元素标识有序列表（向量/BM25 × 查询改写多路）
    *rankings: list[str],
) -> list[tuple[str, float]]:
    """多路召回 RRF 融合排序，重排序降级时也用此序。

    入参：任意多路有序标识。返回值：(标识, 融合分) 按分
    降序；RRF 只看名次不看原始分数量纲，多路都命中自然
    靠前，单路靠前（如关键词路命中规格表行）也能进候选。
    """
    # 融合分累加表
    scores: dict[str, float] = {}
    return fuse_weighted_rankings([(ranking, 1.0) for ranking in rankings])


def fuse_weighted_rankings(
    # 各路召回及权重：向量/BM25 为 1.0，图路初值 0.8
    weighted_rankings: list[tuple[list[str], float]],
) -> list[tuple[str, float]]:
    """加权 RRF 融合，图路权重略低防噪声压过原文路。

    入参：(有序标识列表, 权重) 列表。返回值：(标识, 融合分)
    降序。权重可配置，测评集校准。
    """
    # 融合分累加表
    scores: dict[str, float] = {}
    # 各路按权重乘名次分计分，常数 60 为 RRF 平滑值
    for ranking, weight in weighted_rankings:
        for index, element_id in enumerate(ranking):
            scores[element_id] = scores.get(element_id, 0.0) + weight / (
                60 + index + 1
            )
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


def _title_matches_query(
    # 候选命中字典，含 title 资料名
    candidate: dict,
    # 用户问题原文
    query: str,
) -> bool:
    """判问题是否精确点名候选资料标题（确定性字面确证）。

    入参：candidate 候选、query 问题。返回值：标题核心
    名（去扩展名、去部门前缀段）长度至少 6 且完整出现
    在问题中时 True。用户按《某资料》点名提问时，资料
    相关性已由字面确证，不应再被向量预过滤或精排弱分
    判弱证据拒答（测评 fin-01 点名范例资料仍弱拒答）；
    只认完整核心名子串，不做主题猜测，换任意资料领域
    同法适用。权限仍在召回层前置，本判定不放行无权资料。
    """
    # 标题核心名：去扩展名后取下划线最后一段
    title = str(candidate.get("title") or "")
    core = re.sub(r"\.[A-Za-z0-9]+$", "", title).split("_")[-1]
    core = re.sub(r"[\s\-/_ ,，、:：]", "", core.lower())
    normalized_query = re.sub(
        r"[\s\-/_ ,，、:：《》]", "", (query or "").lower()
    )
    return len(core) >= 6 and core in normalized_query


# 字面命中通用虚词（多字）：只含疑问、指代与通用动词等
# 语言功能词，与资料领域无关；人名、部门、主题词一律
# 不进本表，靠连续汉字片段自动抽取加候选集 IDF 区分
# 专名与模板套话，换工业/医学/法律资料不改代码
_LITERAL_FUNCTION_WORDS = (
    "什么时候", "为什么", "怎么样", "有没有", "是不是",
    "能不能", "会不会", "什么", "怎么", "如何", "多少",
    "哪些", "哪个", "是否", "请问", "一下", "这个",
    "那个", "可以", "需要", "应该", "应当", "告诉",
    "介绍", "查询", "查看", "了解", "知道", "帮忙",
    "分别",
    "我们", "你们", "他们", "她们", "它们", "没有",
    "已经", "正在", "如果", "那么", "这样", "那样",
    "其他", "其它", "所有", "全部", "每个", "任何",
    "通过", "按照", "根据", "以及", "或者", "还是",
    "就是", "还有", "另外", "其中", "关于", "对于",
    "之后", "以后", "之前", "以前", "以内", "以上",
    "以下", "之间", "之内", "之外",
)
# 字面命中通用虚词（单字）：助词、介词、疑问与指代字，
# 作连续汉字片段的切分点；会议/重要/可靠等主题词内
# 含的会/要/可不切分，防把主题词切碎召不回
_LITERAL_FUNCTION_CHARS = set(
    "的了是在有和与及或吗呢么谁哪几为对从到把被让给"
    "向于之其这那我你他她它个由并而但若则就都也还又"
    "再很更最将已曾们"
)
# 字面命中通用泛词：分词片段里单独出现也不区分资料的
# 文档套话词，只按整词剔除不作切分点；管理/办法/制度
# 等标题套话不硬编码剔除，靠候选集文档级 IDF 自动降权
_LITERAL_GENERIC_TERMS = {
    "相关", "情况", "内容", "问题", "方面", "进行",
    "规定", "要求", "必须", "一定", "一般", "具体",
}
# 数值字面单位等价表：别名 -> (量纲类, 换算倍率)。只含
# 通用计量与量词（金额、时限、步数、条款号等），不含
# 任何领域主题词；容量/长度等技术单位复用既有
# _UNIT_EQUIVALENTS 量纲表，不另维护第二套口径。天/日、
# 周/星期、元/块、个/项等同义单位归一，1万元与
# 10000元、三十天与 30 日按同一数值 token 命中
_LITERAL_UNIT_CLASSES: dict[str, tuple[str, float]] = {
    # 金额，基准元：万元/千元/亿元先换算再比数值
    "元": ("yuan", 1.0), "块": ("yuan", 1.0),
    "千元": ("yuan", 1000.0), "万元": ("yuan", 10000.0),
    "亿元": ("yuan", 100000000.0),
    # 时限，基准天：周/星期换算为天，小时/分钟基准分钟
    "天": ("day", 1.0), "日": ("day", 1.0),
    "周": ("day", 7.0), "星期": ("day", 7.0),
    "小时": ("minute", 60.0), "分钟": ("minute", 1.0),
    "月": ("month", 1.0), "年": ("year", 1.0),
    # 百分比与倍数，基准为百分点/倍数本身
    "%": ("percent", 1.0), "倍": ("multiple", 1.0),
}
# 数值字面单位别名正则：长别名优先防万元被元截走；
# 后段复用既有技术单位正则（KB/mm/kg 等），量纲与
# 倍率查 _unit_entry；级/步/次/章等量词以别名本身
# 作量纲类，只认同量词数值相等不跨量词冒充
_LITERAL_UNIT_PATTERN = (
    r"(?:亿元|万元|千元|星期|小时|分钟|元|块|天|日|周"
    # 种是计数单位（指令种数一类）：旧表漏种时 219种
    # 只剩裸数值、与编号裸数同档，承载与摘录都分不清
    # 计数行与泛称行（见 _asked_unit_classes）
    r"|月|年|倍|级|步|次|人|个|种|项|条|页|份|台|章|节|款|点|站"
    r"|" + _UNIT_PATTERN + r")"
)
# 通用数量短语：一次/一个等日常量词短语不区分资料，
# 不作数值 token；第一步/一级等带序数义的保留
_LITERAL_GENERIC_QUANTITIES = {
    "一次", "一个", "一项", "一条", "一份", "一台",
    "一人", "一页",
}
# 中文内容词元权重：词元越长越专（人名三字、主题四字
# 比二元组更能定位资料），权重随长度递增；二元组保
# 底覆盖分词未知的专名子串，三/四元组拉开串人串档差
_LITERAL_NGRAM_WEIGHTS = {2: 1.0, 3: 1.6, 4: 2.2}
# 数值 token 权重：带单位数值（金额/时限/步数）是确定
# 性字面信号，权重高于单个二元组；裸数值（区间端点
# 省略单位）稍低，防页码序号等裸数字抢权重
_LITERAL_NUMERIC_UNIT_WEIGHT = 2.0
_LITERAL_NUMERIC_BARE_WEIGHT = 1.2
# 内容词元数量上限：长问题粘贴大段文本时只留权重最高
# 的前若干词元，防字面分被无关片段稀释、计算失控
_LITERAL_TERM_LIMIT = 60
# 数值 token 数量上限：区间两端加时限等足够定位，
# 超出部分多为粘贴文本里的无关数字
_LITERAL_NUMERIC_LIMIT = 8


def _numeric_literal_tokens(
    # 待抽取文本，问题或候选原文
    text: str,
) -> list[dict]:
    """抽取数值字面 token（金额/区间/时限/步数等）。

    入参：text 文本。返回值：token 字典列表，每项含
    value 换算后数值、unit_class 量纲类（裸数值为空串）、
    raw 原文、start/end 位置、weight 权重。阿拉伯数字与
    中文数字都抽，单位等价归一（1万元=10000元、三十天
    =30日、八步=8步、百分之三十=30%、半个工作日
    =0.5个）；型号串内数字
    先遮蔽不冒充数值，ISO 日期与时刻整体遮蔽防拆成
    裸数字误命中；裸数值只认不小于 10 者（区间端点），
    个位裸数字多为序号页码不作信号。只认通用计量形态，
    不含领域词表，换资料领域不改代码。
    """
    # 全角数字与小数点、百分号转半角，统一抽取口径；
    # translate 逐字等长替换，位置与原文对齐
    normalized = (text or "").translate(str.maketrans(
        "０１２３４５６７８９．％", "0123456789.%"
    )).translate(_UNIT_VARIANT_TRANSLATION)
    # 遮蔽型号串与 ISO 日期/时刻：等长空格保位置，
    # 型号内数字（1211C 的 1211）与日期拆分数字
    # （2024-01-30 的 01/30）不作数值 token
    masked = list(normalized)
    for start, end, _token in _specific_model_tokens(normalized):
        for index in range(start, end):
            masked[index] = " "
    for match in re.finditer(
        r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}:\d{2}",
        normalized,
    ):
        for index in range(match.start(), match.end()):
            masked[index] = " "
    masked_text = "".join(masked)
    # token 收集表：键为 (数值, 量纲类)，同值同类去重；
    # 裸数值与带单位同值并存时只留带单位者（更确定）
    tokens: dict[tuple[float, str], dict] = {}

    def _add_token(
        # token 原文
        raw: str,
        # 原文起始位置
        start: int,
        # 原文结束位置
        end: int,
        # 换算后数值
        value: float,
        # 量纲类，裸数值为空串
        unit_class: str,
    ) -> None:
        """登记一个数值 token，去重与裸/带单位合并。"""
        # 裸数值下限：个位裸数字多为序号，不作信号
        if not unit_class and abs(value) < 10:
            return
        # 同值已有带单位 token 时裸数值不再登记
        if not unit_class and any(
            known_value == value and known_class
            for known_value, known_class in tokens
        ):
            return
        # 带单位 token 登记时清掉同值裸数值，避免重复计权
        if unit_class:
            tokens.pop((value, ""), None)
        key = (value, unit_class)
        if key in tokens:
            return
        tokens[key] = {
            "value": value,
            "unit_class": unit_class,
            "raw": raw,
            "start": start,
            "end": end,
            "weight": (
                _LITERAL_NUMERIC_UNIT_WEIGHT if unit_class
                else _LITERAL_NUMERIC_BARE_WEIGHT
            ),
        }

    def _resolve_unit(
        # 单位别名原文，可为空
        alias: str | None,
        # 单位前原始数值
        value: float,
    ) -> tuple[float, str]:
        """单位别名归一为 (换算后数值, 量纲类)。"""
        if not alias:
            return value, ""
        compact = alias.replace(" ", "")
        # 通用计量表优先：金额/时限/百分比等
        if compact in _LITERAL_UNIT_CLASSES:
            unit_class, factor = _LITERAL_UNIT_CLASSES[compact]
            return value * factor, unit_class
        # 技术单位复用既有量纲表：KB/mm/kg 等换算到基准
        entry = _unit_entry(compact)
        if entry is not None:
            return value * entry[1], entry[0]
        # 量词以别名本身作量纲类：步/级/章等只认同量词
        return value, compact

    # 百分之写法：百分之三十/百分之30 归一为 30%
    for match in re.finditer(
        r"百分之\s*(\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿]+)",
        masked_text,
    ):
        raw_number = match.group(1)
        value = (
            float(raw_number) if raw_number[0].isdigit()
            else _chinese_number_value(raw_number)
        )
        if value is not None:
            _add_token(
                match.group(), match.start(), match.end(),
                float(value), "percent",
            )
    # 半数词加单位：半个工作日、半天、半小时一类中文
    # 分数时限旧口径不进数值 token，承载判定认不出散文
    # 条款是答案承载段（测评 admin-05 受理时限句承载分
    # 为零、邻居扩展距离二散文被排除），字面匹配也无从
    # 核对。只认半紧跟量词/通用单位的形态，半导体一类
    # 复合词后无单位不登记；数值记零点五再按单位换算，
    # 个工作日与阿拉伯写法同以个为量纲类可互比
    for match in re.finditer(
        r"半\s*(个)?\s*"
        r"(工作日|星期|小时|分钟|天|日|周|月|年|元|块"
        r"|步|次|点|站|项|条|份|台|人)?",
        masked_text,
    ):
        # 量词个与单位原文，至少其一存在才登记
        measure = match.group(1)
        unit_alias = match.group(2)
        if not measure and not unit_alias:
            continue
        # 换算口径：个工作日按个计与三个工作日同类，
        # 半小时/半天按时间单位换算，纯半个按个计
        if unit_alias == "工作日":
            resolve_alias = "个" if measure else "天"
        elif unit_alias:
            resolve_alias = unit_alias
        else:
            resolve_alias = "个"
        value, unit_class = _resolve_unit(resolve_alias, 0.5)
        _add_token(
            match.group(), match.start(), match.end(),
            value, unit_class,
        )
    # 阿拉伯数字加可选单位：5000元、1万元、30天、8步、
    # 5000（区间端点裸数值）；千分位写法整体匹配
    for match in re.finditer(
        r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        r"\s*(" + _LITERAL_UNIT_PATTERN + r")?",
        masked_text,
    ):
        # 百分之已登记的阿拉伯数字不重复登记裸数值
        if any(
            token["start"] <= match.start() < token["end"]
            for token in tokens.values()
        ):
            continue
        value, unit_class = _resolve_unit(
            match.group(2),
            float(match.group(1).replace(",", "")),
        )
        _add_token(
            match.group(), match.start(), match.end(),
            value, unit_class,
        )
    # 中文数字加单位：三十天、八步、五千元、一万元；
    # 无单位中文数字不抽（一下/一般等日常用语不误判），
    # 通用数量短语（一次/一个）不作信号
    for match in re.finditer(
        r"([零〇一二两三四五六七八九十百千万亿]+)"
        r"\s*(" + _LITERAL_UNIT_PATTERN + r")",
        masked_text,
    ):
        if match.group() in _LITERAL_GENERIC_QUANTITIES:
            continue
        # 百分之已登记区间内的中文数字不重复登记
        if any(
            token["start"] <= match.start() < token["end"]
            for token in tokens.values()
        ):
            continue
        chinese_value = _chinese_number_value(match.group(1))
        if chinese_value is None:
            continue
        value, unit_class = _resolve_unit(
            match.group(2), float(chinese_value)
        )
        _add_token(
            match.group(), match.start(), match.end(),
            value, unit_class,
        )
    # 按出现顺序返回并限量，问题侧超限截断、候选侧
    # 调用方只作匹配集合不受此限影响定位（候选数值
    # 通常远少于上限，超限时靠前数值优先）
    ordered = sorted(tokens.values(), key=lambda item: item["start"])
    return ordered


def _asked_unit_classes(
    # 用户问题原文，所问单位从问法形态抽取
    query: str,
) -> frozenset:
    """抽问题明示所问的单位量纲类集合，领域无关。

    入参：query 问题原文。返回值：量纲类集合，如问
    「有多少种、多少个」得 {"种", "个"}，问「多少
    天」得 {"day"}。机制：只认多少/几紧跟通用单位
    别名的问法形态，别名按与数值 token 相同的口径
    归一量纲类（金额/时限查 _LITERAL_UNIT_CLASSES、
    技术单位查 _unit_entry、量词以别名本身为类），
    与候选数值 token 的 unit_class 直接可比。所问单
    位是确定性问法信号：写明该单位数值的行才是该
    子项的答案行，只复述指标词或带其它单位数值的
    泛称行不得与之同档竞争承载分、摘录行分与聚焦
    覆盖（测评 tech-01：应用指令泛称表与写明种数
    个数的计数段同分，计数段被挤出最终八条整题拒
    答）。不硬编码指标/型号/数值，换医学/法律计数
    问题同法适用；问题未明示单位时返回空集，原口
    径不变。
    """
    # 所问量纲类集合，保序无关只作集合比对
    classes: set[str] = set()
    for match in re.finditer(
        r"(?:多少|几)\s*(" + _LITERAL_UNIT_PATTERN + r")",
        query or "",
    ):
        # 单位别名原文，去空白与数值 token 口径一致
        alias = match.group(1).replace(" ", "")
        if alias in _LITERAL_UNIT_CLASSES:
            classes.add(_LITERAL_UNIT_CLASSES[alias][0])
        else:
            # 技术单位归一量纲，量词以别名本身为类
            entry = _unit_entry(alias)
            classes.add(entry[0] if entry else alias)
    return frozenset(classes)


def _numeric_token_match(
    # 问题数值 token
    query_token: dict,
    # 候选数值 token 列表
    candidate_tokens: list[dict],
) -> float:
    """算问题数值 token 在候选中的命中系数 0/0.7/1。

    入参：query_token 问题 token、candidate_tokens 候选
    token。返回值：数值相等且量纲类相同得 1.0；数值
    相等但一方裸数值（表格列头标单位、单元格写裸数）
    得 0.7；量纲类不同（30天对 30元）或数值不等得 0，
    防裸数字跨量纲冒充。浮点换算用相对容差比对。
    """
    # 命中系数：先找同量纲全命中，再找裸数值部分命中
    best = 0.0
    for candidate in candidate_tokens:
        left = float(query_token["value"])
        right = float(candidate["value"])
        if abs(left - right) > 1e-6 * max(1.0, abs(left), abs(right)):
            continue
        query_class = str(query_token["unit_class"] or "")
        candidate_class = str(candidate["unit_class"] or "")
        if query_class == candidate_class:
            return 1.0
        if not query_class or not candidate_class:
            best = max(best, 0.7)
    return best


def _literal_content_terms(
    # 已遮蔽型号/引号/数值片段的问题文本
    masked_query: str,
) -> dict[str, float]:
    """抽取问题中文专名/主题候选词元与基础权重。

    入参：masked_query 遮蔽后问题。返回值：词元到基础
    权重字典（保序）。连续汉字先按通用虚词切分，剩余
    内容片段生成二/三/四元组：人名、部门名、主题词不
    靠词表识别，靠片段子串本身参与字面命中，再由调用
    方按候选集文档级 IDF 区分专名（只出现在目标资料）
    与模板套话（多份资料都有）。英文词（缩略语/专名）
    长度至少 3 或全大写缩略保留，通用英文虚词剔除。
    不含任何领域词表，换资料领域不改代码。
    """
    # 词元表：词元 -> (基础权重, 首次出现序号)
    terms: dict[str, tuple[float, int]] = {}
    # 出现序号计数，限量截断后恢复原序
    order = 0

    def _add_term(
        # 候选词元原文
        term: str,
        # 基础权重
        weight: float,
    ) -> None:
        """登记词元：泛词剔除，重复保留较高权重。"""
        nonlocal order
        if term in _LITERAL_GENERIC_TERMS:
            return
        if term not in terms or weight > terms[term][0]:
            terms[term] = (weight, order)
        order += 1

    # 英文专名/缩略语：PROFINET、CPU 等整词保留，
    # 单位别名与通用虚词不作内容词元
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]*", masked_query):
        lowered = word.lower()
        if lowered in _QUERY_STOPWORDS or _unit_entry(word):
            continue
        if len(word) >= 3 or word.isupper():
            _add_term(lowered, 1.6 if len(word) >= 4 else 1.0)
    # 虚词切分正则：多字虚词长者优先，单字虚词作切分点
    splitter = re.compile(
        "|".join(
            re.escape(word)
            for word in sorted(
                _LITERAL_FUNCTION_WORDS, key=len, reverse=True
            )
        )
        + "|[" + "".join(
            re.escape(char) for char in _LITERAL_FUNCTION_CHARS
        ) + "]"
    )
    # 连续汉字片段逐段切分后生成 n 元组
    for run in re.findall(r"[\u4e00-\u9fff]+", masked_query):
        for segment in splitter.split(run):
            if len(segment) < 2:
                continue
            # 四字片段四元组即整词保留；更长片段多为
            # 复合词拼接，四元组多跨词边界是垃圾权重，
            # 只生成二/三元组保核心主题词覆盖
            max_n = len(segment) if len(segment) <= 4 else 3
            for size in range(2, max_n + 1):
                if size > len(segment):
                    break
                for index in range(len(segment) - size + 1):
                    _add_term(
                        segment[index:index + size],
                        _LITERAL_NGRAM_WEIGHTS[size],
                    )
    # 限量：权重高者优先保留，再按出现顺序排列
    ranked = sorted(
        terms.items(),
        key=lambda item: (-item[1][0], item[1][1]),
    )[:_LITERAL_TERM_LIMIT]
    ranked.sort(key=lambda item: item[1][1])
    return {term: weight for term, (weight, _seq) in ranked}


def _literal_query_parts(
    # 用户问题原文
    query: str,
) -> tuple[list[tuple[str, str, str]], dict[str, float], list[dict]]:
    """拆问题为强实体、中文内容词元、数值 token 三路。

    入参：query 问题。返回值：(强实体列表, 内容词元表,
    数值 token 列表)。强实体为 (压紧全串, 系列段压紧串,
    原文)：标识符范围（X000~X005 一类编号区间整段为
    一个实体，端点不拆开）、连字符字母专名（CC-Link
    一类无数字协议/产品名）、具体型号串与引号/书名号
    内显式点名；内容词元与数值 token 从遮蔽强实体片
    段后的问题抽取，防型号数字与点名名称重复计权。
    三路均只从问题形态自动抽取，不靠领域词表。
    """
    text = query or ""
    # 强实体表与已登记压紧串，保序去重
    entities: list[tuple[str, str, str]] = []
    seen_entities: set[str] = set()
    # 待遮蔽片段位置表：型号与引号名称
    mask_spans: list[tuple[int, int]] = []

    def _add_entity(
        # 实体原文
        raw: str,
    ) -> None:
        """登记一个强实体：压紧全串与系列段，重复跳过。"""
        compact = _compact_entity(raw)
        if len(compact) < 3 or compact in seen_entities:
            return
        seen_entities.add(compact)
        # 系列段候选：分隔段中字母数字混合的最长一段，
        # 纯数字段太泛不作部分命中依据
        segments = [
            _compact_entity(part)
            for part in re.split(r"[-/\s]", raw)
        ]
        series = max(
            (
                part for part in segments
                if len(part) >= 3
                and any(char.isdigit() for char in part)
                and any(char.isalpha() for char in part)
                and part != compact
            ),
            key=len, default="",
        )
        entities.append((compact, series, raw))

    # 标识符范围实体：编号区间整段登记、端点不拆开。
    # 旧口径 X000～X005 拆成 X000 与 X005 两个实体，
    # X000~X007 的错误行命中左端点即拿满内容补分系数、
    # 与确切行同档甚至靠主题词覆盖反超串答；整段范围
    # 实体只认确切范围行，重叠范围只给部分信用（见
    # literal_match_scores）。系列段留空：范围本身即
    # 范围限定，不再用左端点作部分命中依据
    for match in _IDENTIFIER_RANGE_PATTERN.finditer(text):
        compact_range = _identifier_range_compact(match)
        if compact_range and compact_range not in seen_entities:
            seen_entities.add(compact_range)
            entities.append(
                (compact_range, "", match.group())
            )
            mask_spans.append((match.start(), match.end()))
    # 连字符字母专名实体：无数字的协议/产品名旧口径只
    # 被切成两段通用英文词（cc 与 link），字面分与标题
    # 锚定都认不出这是点名实体，规格表靠通用主题词与
    # 沾边片段同分竞争；整段登记后压紧串确证命中。只
    # 认含全大写段的写法（CC-Link、PROFI-NET 形态），
    # 普通英文连字符词（well-known）不冒充强实体
    for match in _HYPHEN_ALPHA_PATTERN.finditer(text):
        if not any(
            len(segment) >= 2 and segment.isupper()
            for segment in match.group().split("-")
        ):
            continue
        if any(
            start <= match.start() < end
            for start, end in mask_spans
        ):
            continue
        _add_entity(match.group())
        mask_spans.append((match.start(), match.end()))
    # 型号串实体：问题点名的具体型号/编号；范围与连字
    # 符专名已遮蔽片段内的端点/分段不重复登记
    for start, end, token in _specific_model_tokens(text):
        if any(
            span_start <= start < span_end
            for span_start, span_end in mask_spans
        ):
            continue
        _add_entity(token)
        mask_spans.append((start, end))
    # 省略型号带后缀段展开：并列型号只写全第一个、后续
    # 省略系列前缀但保留后缀段（如「ABC9X-24M-CM、
    # 40M-CM、60M-CM」）时，后续串本身也是型号词形、
    # 已被登记为数字开头的残缺实体（40mcm），规格表
    # 完整型号行里它嵌在完整串中部、左边界不成立永不
    # 命中，强实体分被残缺实体稀释、字面确证不过准入
    # 线误拒（测评 tech-10）。展开口径：残缺实体以数字
    # 开头、按分隔符分段后段数少于某在先完整实体，
    # 末段与完整实体对应段相同、首段同为数字加相同
    # 字母尾缀时，借完整实体前缀段拼回完整型号并原地
    # 替换残缺实体（不新增实体防重复计权）；系列段沿
    # 用完整实体的系列段。只认标识符分段形态，不认具
    # 体型号，换资料领域同法适用
    for entity_index, (compact, _series, raw) in enumerate(
        list(entities)
    ):
        # 只处理数字开头的残缺实体，完整型号不展开
        if not raw[:1].isdigit():
            continue
        # 残缺实体分段：首段数字加字母尾缀、其余后缀段
        omitted_parts = [
            part.lower()
            for part in re.split(r"[-/]", raw) if part
        ]
        if len(omitted_parts) < 2:
            continue
        # 首段形态：数字加字母尾缀，尾缀须与完整实体
        # 对应段尾缀相同才认定同系列省略
        omitted_head = re.fullmatch(
            r"\d+([a-z]*)", omitted_parts[0]
        )
        if not omitted_head:
            continue
        for full_compact, full_series, full_raw in entities:
            # 完整实体须字母开头且分段多于残缺实体，
            # 多出的前段即被省略的系列前缀
            if not full_raw[:1].isalpha():
                continue
            full_parts = [
                part.lower()
                for part in re.split(r"[-/]", full_raw) if part
            ]
            if len(full_parts) <= len(omitted_parts):
                continue
            # 对应段对齐：完整实体尾部与残缺实体同段数
            aligned = full_parts[-len(omitted_parts):]
            # 后缀段须逐段相同，首段尾缀须相同
            aligned_head = re.fullmatch(
                r"\d+([a-z]*)", aligned[0]
            )
            if (
                aligned[1:] != omitted_parts[1:]
                or not aligned_head
                or aligned_head.group(1)
                != omitted_head.group(1)
            ):
                continue
            # 展开压紧串：完整实体前缀段加残缺实体全段
            expanded = "".join(
                full_parts[:-len(omitted_parts)]
                + omitted_parts
            )
            if expanded in seen_entities:
                break
            # 原地替换残缺实体并更新已登记集合，原文保留
            # 省略写法供日志与聚焦路判展开（见 query_variants）
            seen_entities.discard(compact)
            seen_entities.add(expanded)
            entities[entity_index] = (
                expanded, full_series, raw
            )
            break
    # 省略型号展开：同系列并列提问常只写全第一个型号
    # （如「ABC-14M、40M、60M」），后续数字加字母尾缀
    # 是同前缀型号的省略写法，不展开会被当容量数值
    # token 误计、规格行只命中第一个型号。尾缀字母与
    # 已登记型号尾缀相同才展开，前缀取该型号压紧串去
    # 掉尾部数字字母段；只认形态不认具体型号，换领域
    # 同法适用
    if entities:
        # 已遮蔽区间集合，省略 token 不与完整型号重叠
        masked_spans = list(mask_spans)
        for match in re.finditer(
            r"(?<![A-Za-z0-9])(\d{1,4}[A-Za-z]{1,3})"
            r"(?![A-Za-z0-9])",
            text,
        ):
            if any(
                start <= match.start() < end
                for start, end in masked_spans
            ):
                continue
            # 省略尾缀的字母部分，须与某完整型号尾缀相同
            suffix_letters = re.search(
                r"[A-Za-z]+$", match.group(1)
            ).group().lower()
            for compact, series, _raw in list(entities):
                tail = re.search(r"(\d+)([a-z]+)$", compact)
                if not tail or tail.group(2) != suffix_letters:
                    continue
                # 展开压紧串：完整型号前缀加省略尾缀
                expanded = (
                    compact[:tail.start()]
                    + match.group(1).lower()
                )
                if expanded not in seen_entities:
                    seen_entities.add(expanded)
                    entities.append(
                        (expanded, series, match.group(1))
                    )
                    mask_spans.append(
                        (match.start(), match.end())
                    )
                break
    # 引号/书名号内名称：用户显式点名的资料名或专名，
    # 两字中文名压紧仍 2 字符，单独放宽登记下限
    for match in re.finditer(
        r"《([^》]{2,60})》|“([^”]{2,60})”|「([^」]{2,60})」",
        text,
    ):
        name = next(part for part in match.groups() if part)
        compact_name = re.sub(
            r"[\s\-/_ ,，、:：]", "", name.lower()
        )
        if len(compact_name) >= 2 \
                and compact_name not in seen_entities:
            seen_entities.add(compact_name)
            entities.append((compact_name, "", name))
        mask_spans.append((match.start(), match.end()))
    # 遮蔽强实体片段后抽数值，防型号数字冒充数值 token
    masked = list(text)
    for start, end in mask_spans:
        for index in range(start, min(end, len(masked))):
            masked[index] = " "
    numeric_tokens = _numeric_literal_tokens(
        "".join(masked)
    )[:_LITERAL_NUMERIC_LIMIT]
    # 再遮蔽数值片段及其后紧跟的内/后/前/中，防单位字
    # 与方位字拼出垃圾词元（如 30天内必须 的内必）
    for token in numeric_tokens:
        end = int(token["end"])
        if end < len(masked) and masked[end] in "内后前中":
            end += 1
        for index in range(int(token["start"]), min(end, len(masked))):
            masked[index] = " "
    content_terms = _literal_content_terms("".join(masked))
    return entities, content_terms, numeric_tokens


def _candidate_document_key(
    # 候选命中字典
    item: dict,
    # 候选在列表中的下标，无标识时兜底
    index: int,
) -> str:
    """取候选所属资料键，文档级统计统一口径。

    入参：item 候选、index 下标。返回值：资料标识，
    缺失时用标题、再缺失用元素标识或下标，各自独立
    不互相挤占（纯逻辑测试与旧数据兼容）。
    """
    return str(
        item.get("documentId") or item.get("title")
        or item.get("elementId") or index
    )


def _title_anchor_document_ids(
    # 用户问题原文，锚定词从问题自动抽取
    query: str,
    # 候选命中字典列表，含 title 与 documentId
    candidates: list[dict],
) -> tuple[set[str], set[str]]:
    """找问题专名/主题词在标题中确证的资料集合。

    入参：query 问题、candidates 候选。返回值：
    (boost_ids, restrict_ids) 两组资料键。boost 为中
    文专名/主题词（至少三字）或完整型号在少数资料标
    题中确证者，字面分保底与非锚定降权用；restrict
    再含系列段确证者，证据门槛限定资料范围用。判定
    只看标题字面与候选集文档频率：锚定词出现在不超
    过 TITLE_ANCHOR_MAX_DOC_RATIO 比例资料的标题中
    才算确证，系列名/套话词在多份标题中出现不锚定。
    人名简历靠姓名锚定、主题流程靠主题词锚定、型号
    手册靠型号锚定，机制与资料领域无关，不硬编码任
    何人名、型号或主题词。候选只有一份资料时无区分
    必要，返回空集不改变原口径。
    """
    # 资料键到标题原文：同资料多片段标题相同只记一；
    # 保留原文供分隔符边界匹配，冒号并列系列清单标题
    # 压紧后相邻系列码粘连、锚定判定会整组失效
    document_titles: dict[str, str] = {}
    for index, item in enumerate(candidates):
        key = _candidate_document_key(item, index)
        document_titles.setdefault(
            key, str(item.get("title") or "")
        )
    document_count = len(document_titles)
    if document_count < 2 or not query:
        return set(), set()
    # 问题三路信号：强实体与中文内容词元作锚定词候选
    entities, content_terms, _numeric = _literal_query_parts(
        query
    )
    # 确证资料数上限：比例随候选规模放大，下限两份。
    # 同一系列的硬件册与编程册等两份资料标题同含系列
    # 名是常态，预过滤后候选资料数少时比例上限算出
    # 一份、系列名在两份标题中出现即整组不锚定，字面
    # 确证的规格行只剩精排弱分被判弱证据误拒（测评
    # tech-07/13）；下限两份仍挡住在三份以上标题中
    # 出现的套话词，锚定集合为两份时证据限定在两份内
    # 再靠字面分与精排区分，不串到集合外资料
    max_anchor_docs = max(
        2, math.ceil(document_count * TITLE_ANCHOR_MAX_DOC_RATIO)
    )

    def _anchored_by(
        # 锚定词集合（压紧形态）
        terms: set[str],
    ) -> set[str]:
        """返回被任一锚定词在标题中确证的资料键集合。"""
        anchored: set[str] = set()
        for term in terms:
            # 命中该词的资料集合，超上限说明是套话不锚定；
            # 字母数字锚定词走边界匹配，系列名是别家系列
            # 名前缀时（FX3G 对 FX3GA 标题）不误锚定别家
            # 资料，中文专名/主题词仍子串确证
            hit_documents = {
                key for key, title in document_titles.items()
                if term and (
                    _entity_in_raw_text(term, "", term, title)
                    if term.isascii()
                    else term in title.lower()
                )
            }
            if 0 < len(hit_documents) <= max_anchor_docs:
                anchored.update(hit_documents)
        return anchored

    # boost 锚定词：完整型号（至少四字符）与三字以上
    # 中文专名/主题词、四字以上英文专名；二元组太泛
    # 不锚定，防通用词误锁资料
    boost_terms = {
        compact for compact, _series, _raw in entities
        if len(compact) >= 4
    }
    for term in content_terms:
        if re.search(r"[\u4e00-\u9fff]", term):
            if len(term) >= 3:
                boost_terms.add(term)
        elif len(term) >= 4:
            boost_terms.add(term)
    boost_ids = _anchored_by(boost_terms)
    # restrict 锚定词再加系列段：问题型号的系列只在
    # 少数手册标题中出现时，证据限定在该系列资料内，
    # 但系列确证不给字面保底（同系列多份资料仍靠规
    # 格主题词与精排区分）
    series_terms = {
        series for _compact, series, _raw in entities
        if len(series) >= 3
    }
    restrict_ids = boost_ids | _anchored_by(series_terms)
    return boost_ids, restrict_ids


# 兄弟系列冲突降权系数：问题点名系列码（如 fx3u）而
# 候选标题/章节只有同族兄弟系列码（如 fx3g）、正文
# 也无问题系列码时，字面分乘此系数。系列码形态为
# 字母加数字加字母尾缀，同前缀同数字不同尾缀即同族
# 不同系列；别家系列规格表与本家同构、主题词全同，
# 只靠主题覆盖会与本家同档甚至反超串答。降权不剔除：
# 对比提问同时点名两系列时两边都不冲突，候选正文含
# 问题系列码（对比表）同样不冲突。只认标识符形态，
# 换工业/医学/法律资料同法适用，不硬编码系列名
SIBLING_SERIES_LITERAL_FACTOR = 0.35
# 兄弟系列冲突精排保留比例：精排模型看标题章节本应
# 区分系列，但小模型对同构规格表常给别家高分；冲突
# 候选精排分乘此比例再加字面加成，本家弱分片段仍有
# 机会进证据，别家强分不直接占满最终命中串答
SIBLING_SERIES_RERANK_FACTOR = 0.60
# 系列码形态正则：字母前缀加数字加字母尾缀
_SERIES_CODE_PATTERN = re.compile(r"^([a-z]{1,6})(\d+)([a-z]{1,3})$")


def _sibling_series_conflict(
    # 问题强实体列表，(压紧串, 系列段, 原文)
    entities: list[tuple[str, str, str]],
    # 候选命中字典，含 title/sectionPath/content/summary
    candidate: dict,
) -> bool:
    """判候选是否与问题系列码同族冲突（别家系列资料）。

    入参：entities 问题强实体、candidate 候选。返回值：
    问题含系列码、候选标题/章节含同族兄弟系列码、且
    候选标题/章节/正文均无任一问题系列码时 True。
    问题同时点名兄弟系列（对比提问）时该系列码本身
    在问题集合内，不判冲突；候选正文含问题系列码
    （对比表/兼容说明）不判冲突。只认标识符形态，
    不看资料主题，领域无关。
    """
    # 问题系列码集合：实体压紧串与系列段中符合形态者
    query_codes = {
        code for compact, series, _raw in entities
        for code in (compact, series)
        if code and _SERIES_CODE_PATTERN.match(code)
    }
    if not query_codes:
        return False
    # 候选标题与章节文本：系列归属通常写在这里
    heading_text = " ".join(
        str(candidate.get(field) or "")
        for field in ("title", "sectionPath")
    )
    # 标题/章节已含问题系列码：本家资料不冲突。判定
    # 保留分隔边界：冒号并列系列清单标题压紧后相邻
    # 系列码粘连，旧口径本家码边界全毁、反被判兄弟
    # 冲突，承载确证通道被整段关闭（tech-12/13）
    if any(
        _entity_in_raw_text(code, "", code, heading_text)
        for code in query_codes
    ):
        return False
    # 标题/章节系列码集合：型号串中符合系列码形态者
    heading_codes = {
        _compact_entity(token)
        for _start, _end, token in _specific_model_tokens(
            heading_text
        )
        if _SERIES_CODE_PATTERN.match(_compact_entity(token))
    }
    # 同族兄弟判定：前缀与数字相同、尾缀不同
    has_sibling = False
    for heading_code in heading_codes:
        heading_match = _SERIES_CODE_PATTERN.match(heading_code)
        for query_code in query_codes:
            query_match = _SERIES_CODE_PATTERN.match(query_code)
            if (
                heading_match.group(1) == query_match.group(1)
                and heading_match.group(2) == query_match.group(2)
                and heading_match.group(3) != query_match.group(3)
            ):
                has_sibling = True
    if not has_sibling:
        return False
    # 正文含问题系列码（对比/兼容表）不冲突：正文口径
    # 与字面分一致，章节原文摘要、无原文退索引文本
    body_text = " ".join(
        str(candidate.get(field) or "")
        for field in ("sectionPath", "content", "summary")
    ).strip() or str(candidate.get("text") or "")
    # 正文实体判定同保留分隔边界，口径与标题一致
    return not any(
        _entity_in_raw_text(code, "", code, body_text)
        for code in query_codes
    )


def literal_match_scores(
    # 用户问题原文，实体与词元从问题自动抽取不靠领域词表
    query: str,
    # 候选命中字典列表，含 elementId 与 title/text/content
    candidates: list[dict],
) -> dict[str, float]:
    """算候选对问题的字面命中分（确定性确证信号）。

    入参：query 问题、candidates 候选。返回值：元素标识
    到命中分的字典，每条候选都有键（无 elementId 时用
    下标字符串兜底），分值 0.0 到 1.0。三路信号合成：
    强实体（型号串/引号点名，完整命中 1、系列段 0.5，
    口径不变）；中文内容词元与数值 token 的加权覆盖
    （专名/主题词/金额区间/时限字面命中，词元权重乘
    候选集 IDF：正文覆盖按片段计数、标题重叠按资料
    计数，只出现在目标片段/资料的专名权重高，模板共
    有套话与相同数值区间在多片段重复出现权重自动降
    低，防同构模板串档、串人）；文档标题主题重叠计分
    并与正文覆盖双重加权（标题词在正文覆盖里已计一
    次，标题分再计一次），模板正文相同时靠标题区分
    是哪一份资料。无强实体时总分 = 正文覆盖与标题
    重叠按 LITERAL_CONTENT_WEIGHT/TITLE_WEIGHT 合成
    （全部候选标题均未命中时标题分不稀释总分，退化
    为纯正文覆盖）；覆盖分母只计至少一个候选命中的
    词元/数值，问题措辞与跨词 n 元组无人命中不稀释
    确证片段。有强实体时实体分按命中位置（正文完整
    最高、标题完整次之、系列段更低）与资料稀有度折
    算：系列名在多份手册标题中都出现时实体分打折、
    由规格主题词覆盖区分哪一份，完整型号只在一份资
    料中确证时实体分接近满分；实体完全未命中的片段
    内容合成只计三成防串档。专名/主题词在少数资料标
    题中确证时锚定片段保底、非锚定片段降权（见
    _title_anchor_document_ids）；问题数值带以上/以下
    比较词时确切阈值行加档、同数值区间端点行降权。
    问题无字面信号时全
    为 0.0
    不改变原有口径。权限已在召回层前置，本判定不放行
    无权资料；不硬编码人名/部门/主题词，换工业/医学/
    法律资料同法适用，不改代码。
    """
    # 问题三路信号：强实体、内容词元、数值 token
    entities, content_terms, numeric_tokens = _literal_query_parts(
        query
    )
    # 无任何字面信号：全候选 0 分，调用方口径不变
    scores: dict[str, float] = {}
    if not entities and not content_terms and not numeric_tokens:
        for index, item in enumerate(candidates):
            scores[str(item.get("elementId") or index)] = 0.0
        return scores
    # 候选可核对文本：标题、章节、索引文本、原文与摘要
    # 合并压紧供词元/实体子串核对；原文拼接保留单位
    # 相邻关系供数值 token 抽取；标题单独压紧供标题分
    haystacks: list[str] = []
    # 正文压紧串：章节、原文与摘要，不含标题与索引文
    # 本的标题前缀，强实体命中位置（正文对标题）据此
    # 区分；无原文时退回索引文本（纯逻辑调用兼容）
    body_haystacks: list[str] = []
    title_haystacks: list[str] = []
    # 原始文本表：实体确证判定保留分隔边界用（冒号并
    # 列系列清单标题压紧后相邻系列码粘连毁边界，见
    # _entity_in_raw_text），与压紧串表同序对齐
    raw_texts: list[str] = []
    body_texts: list[str] = []
    title_texts: list[str] = []
    candidate_numerics: list[list[dict]] = []
    # 候选所属资料键：文档级 IDF 按资料计数，同一资料
    # 多个片段不把目标专名误判为高频套话；无资料标识
    # 时用标题兜底，再无用元素标识各自独立
    document_keys: list[str] = []
    for index, item in enumerate(candidates):
        raw_text = " ".join(
            str(item.get(field) or "")
            for field in (
                "title", "sectionPath", "text", "content",
                "summary",
            )
        )
        haystacks.append(_compact_entity(raw_text))
        raw_texts.append(raw_text)
        # 正文文本：原文优先，摘要与章节为辅；索引文本
        # 含标题前缀只在无原文时兜底，防标题命中冒充
        # 正文型号行确证
        body_text = " ".join(
            str(item.get(field) or "")
            for field in ("sectionPath", "content", "summary")
        ).strip() or str(item.get("text") or "")
        body_haystacks.append(_compact_entity(body_text))
        body_texts.append(body_text)
        title_text = str(item.get("title") or "")
        title_haystacks.append(_compact_entity(title_text))
        title_texts.append(title_text)
        # 数值 token 只抽正文：标题中的型号数字/页码
        # 不冒充正文数值命中，标题信号由标题分单独计
        candidate_numerics.append(_numeric_literal_tokens(
            " ".join(
                str(item.get(field) or "")
                for field in ("sectionPath", "content", "summary")
            ).strip() or str(item.get("text") or "")
        ))
        document_keys.append(
            _candidate_document_key(item, index)
        )
    # 资料总数与候选片段总数：两套 IDF 分母口径，
    # 至少 1 防除零。正文覆盖按片段计数：模板套话与
    # 相同数值区间在多片段重复出现自动降权，专名只
    # 出现在目标片段权重最高，防串人串档；标题重叠
    # 按资料计数：同资料多片段共享同一标题，不把目
    # 标资料标题主题词误判为高频套话降权
    document_count = max(1, len(set(document_keys)))
    candidate_count = max(1, len(candidates))

    def _idf_weight(
        # 词元或数值 token 的基础权重
        base_weight: float,
        # 命中该信号的计数单位数（片段数或资料数）
        hit_count: int,
        # 计数单位总数（候选片段数或资料数）
        total_count: int,
    ) -> float:
        """基础权重乘 IDF：越专有权重越高。

        入参：base_weight 基础权重、hit_count 命中数、
        total_count 总数。返回值：加权权重。全部命中
        的模板套话 IDF 为 1 只保留基础权重；只命中一
        处的专名/主题词权重放大数倍。无人命中的词元
        不进覆盖分母（调用方处理），问题措辞不稀释。
        """
        return base_weight * (
            1.0 + math.log(
                (total_count + 1) / (hit_count + 1)
            )
        )

    # 内容词元正文权重表：逐词元统计命中片段数
    term_weights: dict[str, float] = {}
    # 内容词元标题权重表：逐词元统计命中资料集合，
    # 同资料多片段标题相同只计一次
    title_term_weights: dict[str, float] = {}
    for term, base_weight in content_terms.items():
        # 正文覆盖按正文命中计数：旧口径用含标题与索引
        # 文本的全文，标题沾边、正文为空的短片段（接线
        # 图注、标题行）靠标题词拿满覆盖分，与规格表同
        # 档竞争甚至占满最终命中；标题词只进标题分，
        # 正文覆盖只认章节/原文/摘要
        hit_fragments = sum(
            1 for haystack in body_haystacks if term in haystack
        )
        # 无人命中的词元（问题措辞、跨词边界 n 元组）
        # 不进正文覆盖分母：旧口径按最高 IDF 计入，确
        # 证片段也被稀释到预过滤门槛以下误拒；能命中
        # 的核心词缺失仍由分母中其高权重惩罚
        if hit_fragments:
            term_weights[term] = _idf_weight(
                base_weight, hit_fragments, candidate_count
            )
        hit_documents = {
            document_keys[index]
            for index, haystack in enumerate(haystacks)
            if term in haystack
        }
        title_term_weights[term] = _idf_weight(
            base_weight, len(hit_documents), document_count
        )
    # 数值 token 加权权重表：与问题 token 同序对齐，
    # 按命中片段数计 IDF，模板相同区间多片段降权
    numeric_weights: list[float] = []
    for token in numeric_tokens:
        hit_fragments = sum(
            1 for tokens in candidate_numerics
            if _numeric_token_match(token, tokens) > 0
        )
        # 无人命中的数值 token 同样不进分母，权重记 0
        # 保持与问题 token 同序对齐
        numeric_weights.append(
            _idf_weight(
                float(token["weight"]), hit_fragments,
                candidate_count,
            ) if hit_fragments else 0.0
        )
    # 覆盖分母：内容词元与数值 token 权重总和；标题
    # 分母只含内容词元标题权重，数值不在标题里不
    # 稀释标题分
    content_total = sum(term_weights.values()) + sum(numeric_weights)
    title_total = sum(title_term_weights.values())
    # 强实体资料频率：实体（完整或系列段）在多少份资
    # 料中出现，稀有度据此折算。系列名在多份手册标
    # 题中都出现时频率接近资料总数、稀有度接近 0，实
    # 体分打折后由规格主题词区分；完整型号只在一份
    # 资料中出现时稀有度接近 1、实体确证接近满分
    entity_rarities: list[float] = []
    for compact, series, raw in entities:
        # 实体出现判定走边界/通配匹配并保留分隔边界：
        # 别家系列名前缀子串不算出现（稀有度不被误命
        # 中稀释），表格通配写法与冒号并列系列清单中
        # 的本家系列码都算出现（确切行稀有度不低估、
        # 本家资料不被误判未出现）
        hit_documents = {
            document_keys[index]
            for index in range(len(candidates))
            if _entity_in_raw_text(
                compact, series, raw, raw_texts[index]
            )
        }
        entity_rarities.append(
            1.0 - len(hit_documents) / document_count
            if document_count > 1 else 1.0
        )
    # 标题锚定资料：专名/主题词确证者保底、其余降权
    anchor_boost_ids, _anchor_restrict_ids = (
        _title_anchor_document_ids(query, candidates)
    )
    # 阈值比较词绑定：问题数值紧跟以上/以下/以内一类
    # 比较词时，所问是阈值行本身（五百元以上行政采购
    # 行），同数值仅作区间端点出现的行（五百至三千元
    # 行）是另一档位行。旧口径两行数值 token 同分、内
    # 容词覆盖接近，财务区间行靠数值密度反超确切行串
    # 答（测评 admin-10）。此处只认数值加比较词的通用
    # 形态：候选正文含确切阈值短语者标记确证，只含区
    # 间端点者标记区间行；合成时确证行加一档、且候选
    # 集确有确证行时区间行降权，无确证行时不降权（区
    # 间行可能就是唯一依据），不硬编码金额/部门/主题
    # 阈值短语表：(数值原文去空白, 比较词, 数值文本)
    threshold_phrases: list[tuple[str, str, str]] = []
    for token in numeric_tokens:
        # 数值 token 后紧跟的比较词，长者优先防及以上
        # 被以上截走；无比较词的普通数值不作阈值判定
        tail = query[int(token.get("end") or 0):]
        comparator = next(
            (
                word for word in (
                    "及以上", "及以下", "以上", "以下",
                    "以内", "之外", "起",
                )
                if tail.startswith(word)
            ),
            "",
        )
        if comparator:
            # 数值原文去空白与纯数值文本，候选核对用
            raw_compact = re.sub(
                r"\s+", "", str(token.get("raw") or "")
            )
            number_text = re.match(
                r"[\d,]+(?:\.\d+)?", raw_compact
            )
            if raw_compact and number_text:
                threshold_phrases.append((
                    raw_compact, comparator,
                    number_text.group(),
                ))
    # 逐候选阈值标记：确证标记与区间行标记同序对齐
    threshold_exact: list[bool] = []
    threshold_interval: list[bool] = []
    for body_text in body_texts:
        # 正文去空白形态，阈值短语跨空格仍可核对
        body_compact = re.sub(r"\s+", "", body_text)
        exact = False
        interval = False
        for raw_compact, comparator, number_text in (
            threshold_phrases
        ):
            if raw_compact + comparator in body_compact:
                exact = True
            # 区间端点形态：数值作区间左端或右端出现
            if re.search(
                r"(?<!\d)" + re.escape(number_text)
                + r"\s*[-—~～至]\s*\d"
                r"|\d\s*[-—~～至]\s*"
                + re.escape(number_text) + r"(?!\d)",
                body_text,
            ):
                interval = True
        threshold_exact.append(exact)
        threshold_interval.append(interval and not exact)
    # 候选集是否存在确切阈值行，区间行降权前提
    any_threshold_exact = any(threshold_exact)
    # 逐候选先算三路分量，标题是否激活需看全部候选
    # 标题命中情况，合成在第二遍统一做；分量含强实
    # 体分、内容补分系数、正文覆盖分与标题重叠分
    # 分量含强实体分、内容补分系数、正文覆盖、标题
    # 重叠、正文实体确证标记与规格承载明细（保底用）
    components: list[tuple] = []
    for index, item in enumerate(candidates):
        element_id = str(item.get("elementId") or index)
        haystack = haystacks[index]
        # 强实体分：按命中位置分层（正文完整 1、标题
        # 完整 0.7、正文系列段 0.5、标题系列段 0.35）
        # 再乘稀有度折算（0.35 加 0.65 乘稀有度），取
        # 各实体均值；内容补分系数取最高命中层级对应
        # 值（正文完整 1、标题完整 0.8、系列段 0.5、
        # 未命中三成），实体未命中的通用主题片段不与
        # 确证片段同档
        strong_score = 0.0
        combined_factor = LITERAL_STRONG_EXTRA_WEIGHT
        if entities:
            strong_total = 0.0
            for (compact, series, raw), rarity in zip(
                entities, entity_rarities
            ):
                # 本实体命中层级与内容补分系数；出现判定
                # 走边界/通配匹配并保留分隔边界（见
                # _entity_in_raw_text），系列名前缀子串
                # 不算确证、通配写法与并列清单算确证
                if _entity_in_raw_text(
                    compact, "", raw, body_texts[index]
                ):
                    level, factor = 1.0, 1.0
                elif _entity_in_raw_text(
                    compact, "", raw, title_texts[index]
                ):
                    level, factor = 0.7, 0.8
                elif series and _entity_in_raw_text(
                    series, "", series, body_texts[index]
                ):
                    level, factor = 0.5, 0.5
                elif series and _entity_in_raw_text(
                    series, "", series, title_texts[index]
                ):
                    level, factor = 0.35, 0.5
                elif _entity_in_raw_text(
                    compact, "", raw, raw_texts[index]
                ):
                    # 索引文本等其余字段完整命中，按标题层
                    level, factor = 0.7, 0.8
                elif series and _entity_in_raw_text(
                    series, "", series, raw_texts[index]
                ):
                    level, factor = 0.35, 0.5
                elif "~" in compact and _range_overlap_in_text(
                    compact, haystack
                ):
                    # 范围实体未确切命中但有同前缀重叠范
                    # 围行：同族相关给系列段档部分信用送
                    # 精排裁决，不与确切范围行同档串答
                    level, factor = 0.35, 0.5
                else:
                    level, factor = 0.0, (
                        LITERAL_STRONG_EXTRA_WEIGHT
                    )
                strong_total += level * (0.35 + 0.65 * rarity)
                combined_factor = max(combined_factor, factor)
            strong_score = strong_total / len(entities)
        # 正文覆盖分：内容词元命中权重加数值 token 命中
        # 系数折算权重，占总权重比例
        content_score = 0.0
        if content_total > 0:
            matched = sum(
                weight for term, weight in term_weights.items()
                if term in body_haystacks[index]
            )
            matched += sum(
                weight * _numeric_token_match(
                    token, candidate_numerics[index]
                )
                for token, weight in zip(
                    numeric_tokens, numeric_weights
                )
            )
            content_score = matched / content_total
        # 标题重叠分：问题内容词元在文档标题中的加权
        # 覆盖（资料级 IDF 权重），模板正文相同时靠
        # 标题主题词区分资料
        title_score = 0.0
        if title_total > 0:
            title_score = sum(
                weight
                for term, weight in title_term_weights.items()
                if term in title_haystacks[index]
            ) / title_total
        # 规格承载明细：数值/编号/枚举型问题下内容词
        # 与带单位数值/编号端点/英文专名清单共现确证，
        # 第二遍合成时给字面分保底（见常量说明）
        bearing = _spec_bearing_details(query, item)
        components.append((
            strong_score, combined_factor,
            content_score, title_score,
            combined_factor >= 1.0, bearing,
        ))
    # 标题信号是否激活：任一候选标题命中主题词才参与
    # 合成；全部未命中（如人名问题标题只是档案名）时
    # 标题分恒 0 只会等比稀释所有候选、压低确证片段
    # 加成，退化为纯正文覆盖不打折
    title_active = title_total > 0 and any(
        title_score > 0
        for _strong, _factor, _content, title_score, _body_hit,
        _bearing in components
    )
    # 第二遍合成总分并回填
    for index, item in enumerate(candidates):
        element_id = str(item.get("elementId") or index)
        (
            strong_score, combined_factor,
            content_score, title_score, body_entity_hit, bearing,
        ) = components[index]
        # 内容合成：正文覆盖为主、标题重叠强化双重计权
        if title_active:
            combined = (
                LITERAL_CONTENT_WEIGHT * content_score
                + LITERAL_TITLE_WEIGHT * title_score
            )
        else:
            combined = content_score
        # 总分合成：有强实体时实体分加内容补分（补分
        # 系数按实体命中层级，见上），无强实体时内容
        # 合成即总分；封顶 1.0 与阈值同量纲
        if entities:
            score = strong_score + (
                1.0 - strong_score
            ) * combined_factor * combined
        else:
            score = combined
        # 标题锚定保底与非锚定降权：专名/主题词确证
        # 的资料片段按内容覆盖保底（字段/规格行接近
        # 满分），别家模板片段打四折防串人串文档；实
        # 体正文完整确证的片段不降权（型号行本身即确
        # 证，不因标题未锚定被压）
        if anchor_boost_ids:
            if document_keys[index] in anchor_boost_ids:
                # 锚定保底只给正文有实质覆盖的片段：锚定
                # 只证明资料对题，标题沾边正文为空的短
                # 片段（图注/标题行）正文覆盖近零也保底
                # 到 0.55 以上会占满配额与最终命中，把同
                # 资料规格表挤出；正文覆盖不足百分之八不保底
                if content_score >= 0.08:
                    score = max(
                        score,
                        TITLE_ANCHOR_LITERAL_FLOOR
                        + (1.0 - TITLE_ANCHOR_LITERAL_FLOOR)
                        * combined,
                    )
            elif combined_factor < 1.0:
                score *= NON_ANCHOR_LITERAL_FACTOR
        # 标题沾边封顶：正文既无实体确证、正文覆盖又
        # 不足两成的片段（图注/标题行/接线示意短块）
        # 只靠标题实体与标题词拿分，封顶 0.45 不与规
        # 格表同档占配额与最终命中；正文有实体或指标
        # 覆盖的字段行/规格行不受影响
        if not body_entity_hit and content_score < 0.20 and not (
            document_keys[index] in anchor_boost_ids
            and content_score >= 0.08
        ):
            score = min(score, 0.45)
        # 规格承载确证保底：内容词与带单位数值/编号端
        # 点/英文专名清单在正文窗口共现且归属确证的
        # 片段，字面分保底过确证线，配额/预过滤/证据
        # 准入走确证通道，不被标题沾边封顶误压。已有
        # 标题锚定资料时，非锚定片段须正文或标题完整
        # 实体确证才保底，别家模板片段不借承载串答；
        # 兄弟系列冲突在下方继续降权，保底不放行别家
        if bearing.get("confirmed") and (
            not anchor_boost_ids
            or document_keys[index] in anchor_boost_ids
            or body_entity_hit
            or combined_factor >= 0.8
            # 承载归属已由实体/系列确证（entityHit）时
            # 同样保底：实体只在标题并列清单或章节中确
            # 证、正文规格行不重复系列名是常态，旧口径
            # 非锚定且正文无实体即不保底，字面分被封顶
            # 压低、精排加成不足整题误拒；兄弟系列冲突
            # 仍在下方降权，别家同构表不借保底串答
            or bearing.get("entityHit")
        ):
            score = max(
                score,
                SPEC_BEARING_LITERAL_FLOOR
                + min(0.25, float(bearing.get("score") or 0.0) / 40),
            )
        # 阈值行确证加档、区间端点行降权：确切阈值短
        # 语整段出现在正文是行标签确证，加零点一二拉
        # 开与同数值区间行的差距；候选集确有确证行时
        # 只含区间端点的行打八折，配额/预过滤/精排加
        # 成都不再与确切行同档竞争（admin-10 财务区间
        # 行串答）。无确证行时区间行不降权保唯一依据
        if threshold_exact[index]:
            score = min(1.0, score + 0.12)
        elif threshold_interval[index] and any_threshold_exact:
            score *= 0.8
        # 兄弟系列冲突降权：别家系列同构规格表主题词
        # 全同、字面分与本家同档，降权后配额/预过滤/
        # 精排加成都排在本家之后，防串答别家数值
        if _sibling_series_conflict(entities, item):
            score *= SIBLING_SERIES_LITERAL_FACTOR
        scores[element_id] = min(1.0, max(0.0, score))
    return scores


def sort_candidates_for_quota(
    # 融合序候选列表，含 score 融合分与 elementId
    candidates: list[dict],
    # 用户问题原文，实体字面命中参与配额前排序
    query: str,
) -> list[dict]:
    """配额前排序：字面命中分档优先，档内保持融合序。

    入参：candidates 融合序候选、query 问题。返回值：新
    列表，每条带 literalScore 字面命中分，按字面分档
    （每 0.05 一档）降序、融合分降序排列。单文档配额
    按列表顺序截取，目标资料的型号行/人名行若融合名
    次靠后，会在配额截取时被模板相似资料的片段挤出候
    选池、根本进不了精排；字面命中是确定性确证，命中
    片段先于未命中片段过配额。分档而非按字面分精确排
    序：中文词元加入后字面分普遍非零，微小字面差（如
    标题多沾一个套话词）不应打乱向量/BM25 融合序的
    召回质量，档内仍按融合序。无字面信号问题命中分
    全 0，排序退化为原融合序，口径不变。
    """
    # 逐条算字面命中分并回填候选，预过滤与精排加成复用
    literal_scores = literal_match_scores(query, candidates)
    # 标题锚定资料集合：确证资料片段先过配额，防目标
    # 资料字段/规格行融合名次靠后被模板资料挤出候选
    _boost_ids, anchor_ids = _title_anchor_document_ids(
        query, candidates
    )
    ranked: list[dict] = []
    for index, item in enumerate(candidates):
        copied = dict(item)
        copied["literalScore"] = literal_scores.get(
            str(item.get("elementId") or index), 0.0
        )
        # 锚定标记随候选下传，预过滤与日志复用
        copied["titleAnchor"] = (
            _candidate_document_key(item, index) in anchor_ids
        )
        # 答案承载分与确证标记随候选下传：数值/编号/
        # 枚举型问题真正写明数值条款、编号端点或专名
        # 清单的片段配额前优先，防标题样板段挤出数值
        # 段；预过滤与证据门槛复用确证标记不重算
        bearing = _spec_bearing_details(query, item)
        copied["bearingScore"] = bearing["score"]
        # 确证标记须过兄弟系列冲突判定：别家同构规格
        # 行承载形态成立也不标确证，配额/预过滤/门槛
        # 不借确证通道放行串答（见 _candidate_spec_confirmed）
        copied["specConfirmed"] = bool(
            bearing["confirmed"]
        ) and _candidate_spec_confirmed(
            query, dict(copied, specConfirmed=True)
        )
        ranked.append(copied)
    # 锚定让位判定：锚定资料自身无承载段、别家有承
    # 载段时承载档排在锚定档之前，与证据门槛让位同
    # 口径；锚定资料有承载段时仍锚定优先，防同构模
    # 板串档。旧排序锚定恒在承载之前，让位场景数值
    # 条款仍排在样板段之后、配额截取时被挤出
    anchored_bearing = max(
        (
            float(item.get("bearingScore") or 0.0)
            for item in ranked if item.get("titleAnchor")
        ),
        default=0.0,
    )
    bearing_first = anchored_bearing < 3 and any(
        float(item.get("bearingScore") or 0.0) >= 3
        for item in ranked if not item.get("titleAnchor")
    )
    # 锚定资料优先（让位时承载段优先），其后字面分
    # 分档降序（每 0.05 一档），档内按融合分降序
    # （稳定排序保原序），微小字面差不打乱召回序；
    # 单文档配额随后截取，锚定资料最多占配额上限、
    # 其余资料仍有机会进精排
    ranked.sort(
        key=lambda item: (
            # 承载确证档置顶：内容词与数值/端点共现且
            # 归属确证的答案承载段先过配额，旧口径锚定
            # 档恒在前，锚定资料样板段占满候选上限时非
            # 锚定承载段（答案在别册）被配额挤出、根本
            # 进不了预过滤与精排整题误拒；确证已过归属
            # 与兄弟冲突判定，别家同构表不在此档
            1 if item.get("specConfirmed") else 0,
            # 让位时承载档在前，否则锚定档在前：两档
            # 权重互换实现，档内口径不变
            (
                1 if float(
                    item.get("bearingScore") or 0.0
                ) >= 3 else 0
            ) if bearing_first else (
                1 if item.get("titleAnchor") else 0
            ),
            (
                1 if item.get("titleAnchor") else 0
            ) if bearing_first else (
                1 if float(
                    item.get("bearingScore") or 0.0
                ) >= 3 else 0
            ),
            int(float(item.get("literalScore") or 0.0) * 20),
            float(item.get("bearingScore") or 0.0),
            float(item.get("score") or 0.0),
        ),
        reverse=True,
    )
    return ranked


def apply_literal_rerank_bonus(
    # 精排后候选列表，含 score 精排分与 elementId
    candidates: list[dict],
    # 用户问题原文，实体字面命中折算加成
    query: str,
) -> list[dict]:
    """精排分加字面命中加成后重排，封顶 1.0。

    入参：candidates 精排候选、query 问题。返回值：新列
    表，score 为原精排分加 LITERAL_RERANK_BONUS 乘字面
    命中分（封顶 1.0），rerankScore 保留加成前原分供
    日志与阈值校准，literalScore 回填命中分；按加成后
    分数降序。小精排模型对型号数值行、人名行与模板化
    制度片段常给弱分或串档，强实体/专名/主题词/数值/
    标题重叠在原文中字面确证出现不应被弱分判弱证据拒
    答；加成上限 0.15 只补一档，精排判明显无关（近 0
    分）的沾边片段靠模板套话经 IDF 降权后加不满、仍过
    不了使用阈值，门槛不被字面命中架空。无字面信号问
    题命中分全 0，分数与顺序不变。
    """
    # 字面命中分：优先用候选已带值，缺失时现算补齐
    literal_scores = literal_match_scores(query, candidates)
    bonused: list[dict] = []
    for index, item in enumerate(candidates):
        copied = dict(item)
        literal_score = float(
            copied.get("literalScore")
            if copied.get("literalScore") is not None
            else literal_scores.get(
                str(item.get("elementId") or index), 0.0
            )
        )
        copied["literalScore"] = literal_score
        # 原精排分留档，加成后分封顶 1.0 与阈值同量纲
        raw_score = float(copied.get("score") or 0.0)
        copied["rerankScore"] = raw_score
        # 兄弟系列冲突候选精排分先打折再加成：别家
        # 同构规格表精排强分不直接占满证据，本家弱分
        # 片段靠字面加成仍可进门槛，防整答串别家数值
        entities = _literal_query_parts(query)[0]
        if _sibling_series_conflict(entities, copied):
            raw_score *= SIBLING_SERIES_RERANK_FACTOR
        copied["score"] = min(
            1.0, raw_score + LITERAL_RERANK_BONUS * literal_score
        )
        bonused.append(copied)
    # 按加成后分数降序，证据门槛逐条过滤口径不变
    bonused.sort(
        key=lambda item: float(item.get("score") or 0.0),
        reverse=True,
    )
    return bonused


def prefilter_candidates(
    # 候选命中字典列表，含 vectorScore 与 bm25Norm
    candidates: list[dict],
    # 向量余弦预过滤下限
    vector_min_score: float,
    # 用户问题原文，点名资料标题时字面确证放行送精排
    query: str = "",
) -> list[dict]:
    """精排前预过滤：无关候选不送重排序模型。

    入参：candidates 候选、vector_min_score 向量下限、
    query 问题。返回值：保留候选。规则：向量余弦达到下限
    保留；向量略低但 BM25 强命中（归一化不低于 0.5 且
    向量不低于 0.35）也保留，照顾型号、条款号等字面精
    确查询；BM25 原始分极强（专名加指标词精确命中）即
    使未进向量召回也保留送精排裁决，防规格表行被预过
    滤挡在门外；问题字面信号在候选原文中实质命中
    （literal_match_scores 达到 LITERAL_PREFILTER_MIN_
    SCORE，含型号系列段部分命中、人名/主题词/数值/
    标题重叠确证）同样放行送精排，型号行与人名行向量
    分常偏低、字面确证不应被向量下限挡住；只沾模板套
    话的小额字面分不放行，防预过滤被任意二元组架空。
    是否作证据仍由精排加成后分数与门槛裁决，放行不
    等于放证据。默认检索探测下普通问题大多在此被滤
    掉，不产生精排调用成本。
    """
    # 字面命中分：候选已带 literalScore 时直接用，缺失
    # （纯逻辑调用/旧候选）按问题现算，口径一致
    literal_scores = literal_match_scores(query, candidates)
    # 标题锚定资料：确证资料内有实质字面覆盖的片段送
    # 精排（系列锚定无字面保底，规格行靠此放行）
    _boost_ids, anchor_ids = _title_anchor_document_ids(
        query, candidates
    )
    # 逐条按向量、BM25、图路、点名标题与字面命中保留
    return [
        item for index, item in enumerate(candidates)
        if float(item.get("vectorScore") or 0.0) >= vector_min_score
        or (
            float(item.get("bm25Norm") or 0.0) >= 0.5
            and float(item.get("vectorScore") or 0.0) >= 0.35
        )
        or (
            float(item.get("bm25Norm") or 0.0) >= 0.9
            and float(item.get("bm25Score") or 0.0) >= 12.0
        )
        # 图路命中：实体链接加可见边遍历确证，送精排裁决
        or float(item.get("graphScore") or 0.0) > 0.0
        # 问题精确点名资料标题：字面确证送精排，不被
        # 向量下限挡在门外判弱证据
        or _title_matches_query(item, query)
        # 问题字面信号实质命中候选原文：确定性确证送
        # 精排，向量/BM25 双低也不挡型号/人名/数值行；
        # 小额套话字面分低于门槛不放行
        or float(
            item.get("literalScore")
            if item.get("literalScore") is not None
            else literal_scores.get(
                str(item.get("elementId") or index), 0.0
            )
        ) >= LITERAL_PREFILTER_MIN_SCORE
        # 规格承载确证片段：内容词与带单位数值/编号
        # 端点/英文专名清单共现且归属确证，向量与
        # BM25 双低也送精排裁决，规格行不被预过滤挡
        # 在门外；是否作证据仍由精排与门槛裁决
        or _candidate_spec_confirmed(query, item)
        # 标题锚定资料内片段：字面分达到 0.15 即送精
        # 排，确证资料的字段行/规格行向量分常偏低，不
        # 被向量下限挡住；完全无关片段字面近零仍被滤
        or (
            _candidate_document_key(item, index) in anchor_ids
            and float(
                item.get("literalScore")
                if item.get("literalScore") is not None
                else literal_scores.get(
                    str(item.get("elementId") or index), 0.0
                )
            ) >= 0.15
        )
    ]


# 弱证据确定性明示文案：只有证据等级 weak（沾边但不足以
# 作答）才允许使用；strong 证据绝不走此文案，见下方
# correct_knowledge_refusal 的矛盾纠正
WEAK_EVIDENCE_ANSWER = (
    "企业资料中未找到足够相关的依据，我不知道这个问题的"
    "企业资料结论，本次没有按通用知识冒充回答。"
    "你可以换个说法再问，或明确回复“按通用知识回答”。"
)
# 强证据但模型两次拒答后的明示文案：如实说已检索到依据
# 但生成失败，不再谎称未找到依据误导用户以为资料不存在
STRONG_EVIDENCE_GENERATION_FAILED_ANSWER = (
    "企业资料中已检索到相关依据，但模型本次未能基于依据"
    "生成可靠回答，本次不给出企业资料结论。"
    "请重新提问或换个说法再试。"
)
# 模型显式拒答的确定性状态护栏正则：只识别模型自己在
# 回答开头明确声称无依据/不知道的表述，与已由相关性
# 分数裁决的证据等级做矛盾核对；它不判断问题主题、不
# 决定资料是否相关（相关性只由检索分数裁决），因此不
# 是用关键词冒充语义分类，换任何资料领域口径不变
_KNOWLEDGE_REFUSAL_PATTERN = re.compile(
    r"未找到|没有找到|未查到|查不到|无足够依据|没有足够依据"
    r"|无法回答|不能回答|没有.{0,10}相关内容|与.{0,10}无关"
    r"|没有详细说明|未提及|没有提及|未说明|没有说明"
    # 无法确定一类同义拒答：小模型对同一强证据的拒答
    # 措辞随机波动，旧表只认未找到/未提及一类，换成
    # 无法确定/未提供即不触发纠正重生成、逐句挽救又
    # 把无数值声明的拒答句当有依据句保留，整题零引
    # 用拒答（测评 tech-07 stage=ok、hitCount 8 波动
    # 拒答）。仍只看开头且带引用部分作答不算拒答，
    # 只认拒答措辞形态不判断主题，领域无关
    r"|无法确定|不能确定|无法确认|不能确认"
    r"|未提供|没有提供|未给出|没有给出"
    r"|不知道这个问题的企业资料结论"
)


def is_knowledge_refusal(
    # 模型回答正文
    content: str,
) -> bool:
    """判定回答是否为显式无依据拒答（确定性状态护栏）。

    入参：content 回答正文。返回值：True 表示回答开头明确
    声称未找到依据/不知道且全文未引用任何证据编号。
    口径说明：本判定只核对模型自身表述与证据状态是否矛
    盾，不做主题语义分类、不决定相关性；带引用编号的部
    分作答（如某子项未提及、其余已按证据回答）不算拒答，
    不触发纠正重生成，防把合法的部分明示误判打回。
    """
    # 去空白后的正文，空正文不算拒答（由空响应分支处理）
    text = (content or "").strip()
    if not text:
        return False
    # 已引用证据编号说明模型实际使用了证据，属部分作答
    if re.search(r"\[\d+\]", text):
        return False
    # 只看开头一段：结论先行拒答在开头，正文后段提及某
    # 子项未说明不构成整答拒答
    return bool(_KNOWLEDGE_REFUSAL_PATTERN.search(text[:240]))


def knowledge_refusal_correction_needed(
    # 证据等级 strong/weak/none，由检索分数裁决
    evidence_level: str,
    # 进上下文的命中条数
    hit_count: int,
    # 模型回答正文
    content: str,
) -> bool:
    """判定强证据与模型拒答是否矛盾、需要纠正重生成。

    入参：evidence_level 证据等级、hit_count 命中条数、
    content 回答正文。返回值：仅 strong 且有命中且回答为
    显式拒答时 True；weak/none 时拒答与证据状态一致，
    返回 False 保留原明示分支，不调用模型硬凑答案。
    """
    # 三条件同时成立才矛盾：强证据、有命中、显式拒答
    return (
        evidence_level == "strong"
        and hit_count > 0
        and is_knowledge_refusal(content)
    )


async def correct_knowledge_refusal(
    # 模型首答正文
    content: str,
    # 证据等级 strong/weak/none
    evidence_level: str,
    # 进上下文的命中条数
    hit_count: int,
    # 纠正重生成回调：入参首答拒答正文，返回重答正文；
    # 由调用方带证据消息与纠正指令调用模型，本模块不直
    # 接依赖模型调用层
    regenerate: Callable[[str], Awaitable[str]],
) -> tuple[str, bool, bool]:
    """强证据下模型拒答时纠正重生成，仍拒答才明示。

    入参：content 首答、evidence_level 证据等级、hit_count
    命中条数、regenerate 重生成回调。返回值：(最终正文,
    是否纠正成功, 是否仍拒答)。weak/none 不触发重生成，
    原样返回保留未找到明示；strong 拒答最多纠正重生成
    两次，重答不再拒答才采用，两次仍拒答或重答为空则
    返回已检索到依据但生成失败的明示，绝不回落未找到
    文案。旧口径只重生成一次：小模型对同一证据的拒答
    带有随机性，一次纠正仍拒答即整题零引用（测评
    tech-01/02 stage=ok、hitCount 8 仍整题拒答）；
    第二次回调入参为上一次拒答正文，调用方可在纠正
    指令中据此加强约束。两次上限防拒答问题无限重试
    拖长响应，回调抛异常由调用方捕获并按仍拒答明示
    处理（不得回落首答拒答文案，见下方明示口径）。
    """
    # 不矛盾直接原样返回，不产生额外模型调用
    if not knowledge_refusal_correction_needed(
        evidence_level, hit_count, content
    ):
        return content, False, False
    # 上一次拒答正文：首轮为首答，次轮为首轮重答，
    # 供调用方组装逐轮加强的纠正指令
    last_refusal = content
    # 最多两轮纠正重生成，任一轮基于证据作答即采用
    for _attempt in range(2):
        # 带证据纠正重生成（回调内组装纠正指令）
        retry_text = (
            await regenerate(last_refusal) or ""
        ).strip()
        # 重答已基于证据作答才采用，不再继续重试
        if retry_text and not is_knowledge_refusal(retry_text):
            return retry_text, True, False
        # 仍拒答或为空：记下本轮正文供下一轮纠正，
        # 空正文时保留上一轮拒答原文作纠正依据
        if retry_text:
            last_refusal = retry_text
    # 两轮仍拒答：明示已检索到依据但生成失败，不谎
    # 称未找到，更不回落首答的未找到文案误导用户以
    # 为资料不存在
    return STRONG_EVIDENCE_GENERATION_FAILED_ANSWER, False, True


def top_hit_log_items(
    # 命中或候选字典列表，含 title/elementId/score
    hits: list[dict],
    # 日志保留条数上限
    limit: int = 3,
) -> list[dict]:
    """组装 probe 日志的 top 命中摘要：文档名与元素标识。

    入参：hits 命中列表、limit 条数上限。返回值：字典列表，
    每项含 title 文档名、elementId 元素标识、score 相关性
    分（保留三位小数）。只记文档名与标识供定位召回是否
    命中目标资料，不记问题与资料正文。
    """
    # 逐条取前 limit 条组装日志摘要
    return [
        {
            # 文档名：定位召回命中的是哪份资料
            "title": hit.get("title") or "",
            # 元素标识：定位具体片段，可回查元素表
            "elementId": hit.get("elementId") or "",
            # 相关性分：与 hitScores 同口径保留三位
            "score": round(float(hit.get("score") or 0.0), 3),
        }
        for hit in hits[:max(0, limit)]
    ]


def retrieval_diagnostics(
    # 阶段计数与等级等标量字段
    stage: dict,
    # 候选或命中列表，取前若干条分数摘要
    items: list[dict],
    # 摘要保留条数上限
    limit: int = 5,
) -> dict:
    """组装检索诊断：阶段计数加候选分数摘要，领域无关。

    入参：stage 阶段标量（召回/配额/预过滤条数、证据
    等级、是否精排等）、items 候选或命中、limit 条数。
    返回值：诊断字典，含 stage 原字段与 topItems 分数
    摘要（标题、元素标识、精排/字面/承载/向量/BM25/
    图路分与承载确证标记）。测评整题拒答时旧日志只有
    最终命中分数，无法区分召回漏块、配额挤出、预过滤
    挡住、精排弱分还是门槛拦截；诊断按阶段计数加候选
    分数即可定位断点。只记标题与标识分数，不记问题与
    资料正文，不含密钥。
    """
    # 诊断字典：阶段字段原样保留，摘要另列
    diagnostics = dict(stage or {})
    diagnostics["topItems"] = [
        {
            # 文档名与元素标识：定位候选属于哪份资料哪段
            "title": item.get("title") or "",
            "elementId": item.get("elementId") or "",
            # 相关性分与加成前精排原分，区分精排弱分
            "score": round(float(item.get("score") or 0.0), 3),
            "rerankScore": (
                round(float(item["rerankScore"]), 3)
                if item.get("rerankScore") is not None else None
            ),
            # 字面分与承载分/确证标记，区分门槛拦截
            "literalScore": round(
                float(item.get("literalScore") or 0.0), 3
            ),
            "bearingScore": round(
                float(item.get("bearingScore") or 0.0), 3
            ),
            "specConfirmed": bool(item.get("specConfirmed")),
            # 向量/BM25/图路原始分，区分召回与预过滤
            "vectorScore": round(
                float(item.get("vectorScore") or 0.0), 3
            ),
            "bm25Norm": round(
                float(item.get("bm25Norm") or 0.0), 3
            ),
            "graphScore": round(
                float(item.get("graphScore") or 0.0), 3
            ),
            # 邻居标记：区分门槛命中与邻居补齐片段
            "neighbor": bool(item.get("neighbor")),
        }
        for item in (items or [])[:max(0, limit)]
    ]
    return diagnostics


# 单文档候选配额：融合候选进预过滤/精排前，第一轮同一
# 资料至多保留 8 条。财务、行政等模板化资料彼此高度相
# 似，一份资料的多个片段曾挤满候选池，目标资料根本进
# 不了精排；配额保证候选池先容纳多份资料，由精排分数
# 再裁决。第一轮后总池未满时按原序回填同资料候选（见
# apply_document_quota 的 backfill）：手册类资料集中在少
# 数文档时旧口径候选池被单文档上限砍到总上限的零头
# （测评 2026-12-30 技术题 quotaCount 9~38、总上限 60，
# 财务/行政多文档则满 60），答案片段排在同资料第 9 条
# 之后即被配额丢弃、根本进不了预过滤与精排整题拒答。
# 回填只补满既定总上限、不突破精排预算。领域无关：只
# 按 documentId 计数，不看资料主题
CANDIDATE_PER_DOCUMENT_LIMIT = 8
# 单文档最终配额：进上下文的命中同一资料最多 4 条（最
# 终上限默认 8 条的一半）。防一份沾边资料的多个片段占
# 满上下文、把真正相关的其它资料挤出；规格表相邻行仍
# 可由邻居扩展补齐，不靠最终命中堆同一资料片段
FINAL_PER_DOCUMENT_LIMIT = 4
# 候选回查放大倍数：先按融合序回查候选上限 3 倍的元
# 素再做单文档配额，否则配额只能在已被挤满的候选池内
# 删条、补不回被挤出的目标资料。回查仍过权限与版本复核
CANDIDATE_LOOKUP_MULTIPLIER = 3


def apply_document_quota(
    # 候选或命中字典列表，已按相关性/融合序排列
    items: list[dict],
    # 保留总条数上限
    total_limit: int,
    # 同一资料保留条数上限
    per_document_limit: int,
    # 用户问题原文，多强实体时做实体覆盖优先（可选）
    query: str = "",
    # 是否回填：第一轮单文档配额后总池未满时，按原序
    # 放宽单文档上限补满总上限。候选池阶段开启（保多
    # 样性的同时不浪费精排预算），最终命中阶段关闭
    # （单文档条数上限是上下文防挤满的硬口径，不回填）
    backfill: bool = False,
) -> list[dict]:
    """按单文档配额截取已排序候选，保持原相对顺序。

    入参：items 已排序列表（含 documentId）、total_limit
    总上限、per_document_limit 单文档上限、query 问题
    原文。返回值：配额内条目列表。无 documentId 的条目
    各自独立计数不互相挤占（纯逻辑测试与旧数据兼容）；
    配额小于 1 时按 1 处理防误配置把证据全滤掉。问题含
    至少两个强实体（并列型号/编号范围分别问规格）时先
    做实体覆盖：每个实体确证出现的最佳候选先占保底名
    额（每实体至多 ENTITY_QUOTA_MAX_PER_ENTITY 条，
    表头/型号行与数值行常拆两元素、只保一条仍缺数值
    行；实体过多时按总配额均分），再按原序填满。旧口
    径纯按排序截取，
    同一资料多张规格表竞争单文档配额时，某一型号的表
    （如继电器输出表）会被另一型号表与通用表挤出候选
    池/最终命中，回答只剩一半实体。覆盖只换入选顺序、
    不放宽配额与证据门槛，入选后仍按原相对顺序返回。
    backfill 为 True 时第一轮配额后总池未满则按原序
    回填：单文档上限只保证多份资料先入选，不再把集
    中在少数资料的候选池砍到总上限的零头（手册类问
    题答案片段常排同资料第 9 条之后）；回填不突破总
    上限，多样性保底顺序不变。最终命中调用不开启，
    上下文单文档硬上限口径不变。枚举类问题再做类目
    覆盖换入：问题并列问多个类目（如技能和证书）时，
    某一类目词在已选片段正文中整段缺失、而同资料未
    选候选正文含该类目词，说明该类目片段被同资料其
    他类目片段挤出配额（测评 hr-09 证书段被技能段挤
    出、模型称文档未提证书），此时换入同资料含该类
    目的最佳候选、换出同资料最低优先且非其他类目唯
    一覆盖者的已选片段，总上限与单文档上限都不突破；
    类目已覆盖、或含类目词的候选只在别家资料时不换，
    防别家片段串入。修饰与类目粘连段先按通用泛词拆
    分逐段核对，换入优先含条目的清单段，换入段只是
    短标题时紧邻条目段陪同换入。只认问法形态、问题
    内容片段与资料标识，不硬编码类目词，换领域同法
    适用。
    """
    # 总上限非正直接返回空，调用方配置错误时不猜
    if total_limit <= 0:
        return []
    # 单文档上限至少 1
    per_doc = max(1, per_document_limit)
    # 每份资料已保留条数与已选下标集合
    counts: dict[str, int] = {}
    kept_indexes: set[int] = set()

    def _try_keep(
        # 候选下标
        index: int,
        # 是否放宽单文档上限（回填轮为 True，总上限
        # 仍硬性把关，多样性保底已在第一轮完成）
        relax_per_document: bool = False,
    ) -> bool:
        """配额允许时选入该候选，返回是否选入。

        入参：index 候选下标、relax_per_document 回填
        轮放宽单文档上限标记。返回值：是否选入。已选
        或总池已满恒不选；非回填轮同一资料达到单文档
        上限不选，回填轮只受总上限约束。
        """
        if index in kept_indexes or len(kept_indexes) >= total_limit:
            return False
        item = items[index]
        # 文档标识：缺失时用元素标识兜底，各自独立
        document_id = str(
            item.get("documentId") or item.get("elementId") or ""
        )
        if (
            document_id
            and not relax_per_document
            and counts.get(document_id, 0) >= per_doc
        ):
            return False
        if document_id:
            counts[document_id] = counts.get(document_id, 0) + 1
        kept_indexes.add(index)
        return True

    # 实体覆盖优先：多强实体时逐实体选最佳确证候选。
    # 正文口径与字面分一致（章节/原文/摘要，无原文退
    # 索引文本），标题命中不算覆盖，防同资料全部片段
    # 靠标题冒充每个实体的规格表
    entities = _literal_query_parts(query)[0] if query else []
    if len(entities) >= 2:
        # 每实体保底条数：至多两条，总配额不够均分时
        # 下调到一条，不让先列实体挤掉后列实体
        per_entity = max(
            1,
            min(
                ENTITY_QUOTA_MAX_PER_ENTITY,
                total_limit // len(entities),
            ),
        )
        # 正文与标题章节压紧串：实体在正文确证，或在
        # 标题/章节确证且本片段承载确证（规格行实体
        # 常只在标题、数值行本身不重复型号），都算覆
        # 盖；只靠标题沾边的样板段不算，防同资料全部
        # 片段冒充每个实体的规格表
        # 正文与标题原文表：实体判定保留分隔边界，标
        # 题并列系列清单中的本家系列码同样算覆盖确证
        body_texts = [
            " ".join(
                str(item.get(field) or "")
                for field in (
                    "sectionPath", "content", "summary",
                )
            ).strip() or str(item.get("text") or "")
            for item in items
        ]
        heading_texts = [
            " ".join(
                str(item.get(field) or "")
                for field in ("title", "sectionPath")
            )
            for item in items
        ]
        for compact, _series, raw in entities:
            # 本实体确证候选下标，按承载确证、承载分、
            # 字面分优先、原序兜底排序后逐条保底入选
            matched = [
                index for index in range(len(items))
                if _entity_in_raw_text(
                    compact, "", raw, body_texts[index]
                )
                or (
                    _entity_in_raw_text(
                        compact, "", raw, heading_texts[index]
                    )
                    and _candidate_spec_confirmed(
                        query, items[index]
                    )
                )
            ]
            matched.sort(
                key=lambda index: (
                    1 if items[index].get("specConfirmed")
                    else 0,
                    float(
                        items[index].get("bearingScore") or 0.0
                    ),
                    float(
                        items[index].get("literalScore") or 0.0
                    ),
                    -index,
                ),
                reverse=True,
            )
            # 保底入选至多 per_entity 条，已选与配额
            # 满时跳过，单文档配额仍由 _try_keep 把关
            kept_for_entity = 0
            for index in matched:
                if kept_for_entity >= per_entity:
                    break
                if _try_keep(index):
                    kept_for_entity += 1
                elif index in kept_indexes:
                    kept_for_entity += 1
    # 按原序填满剩余配额（第一轮：单文档上限把关，
    # 多份资料先各占保底名额，防一份资料挤满候选池）
    for index in range(len(items)):
        if len(kept_indexes) >= total_limit:
            break
        _try_keep(index)
    # 回填轮（仅候选池阶段开启）：第一轮后总池仍未
    # 满，说明候选集中在少数资料，单文档上限已完成
    # 多样性保底；再按原序放宽单文档上限补满总上限，
    # 同资料排在上限之后的答案片段仍进预过滤与精排
    # 裁决，不被配额直接丢弃。总上限不突破，精排预
    # 算与多文档问题同口径；最终命中不开启此轮，上
    # 下文单文档硬上限不变
    if backfill and len(kept_indexes) < total_limit:
        for index in range(len(items)):
            if len(kept_indexes) >= total_limit:
                break
            _try_keep(index, relax_per_document=True)
    # 枚举类目覆盖换入：问题并列问多个类目时逐类目
    # 核对已选正文覆盖，整段缺失的类目从同资料未选
    # 候选中换入最佳片段。旧口径只按排序与单文档配
    # 额截取，同一资料技能类片段承载分与精排分普遍
    # 高于证书类片段，证书段排在同资料配额之外被丢
    # 弃，证据池里根本没有证书条目，后续缺口判定与
    # 确定性补齐都无从补回（测评 hr-09 漏 RHCE/CKA，
    # 模型甚至称文档未提证书）。只在类目整段缺失时
    # 换入，已覆盖时原选择一字不动，防无关片段借类
    # 目词挤掉强证据；只换同资料（或同标题）候选，
    # 别家资料含同类目词不串入。类目词从问题按通用
    # 虚词切分自动抽取，不硬编码任何类目，领域无关
    if query and kept_indexes and re.search(
        r"有哪些|哪些|列出|列举|包括什么|有什么", query
    ):
        # 类目切分词：通用虚词加枚举问法词，防把疑问
        # 尾巴拼进类目片段稀释确切匹配；通用泛词（相
        # 关/情况/内容等）同样作切分点：问题把修饰词
        # 与类目词粘连成整段（如「监控相关技能」）时
        # 旧口径整段作类目、正文永不原样出现该整串，
        # 类目覆盖永不触发、技能清单段被工作经历类片
        # 段挤出配额（测评 hr-09 漏容器技能条目，出处
        # 只剩经历段）。泛词切分后修饰与类目各自成段
        # 逐段核对覆盖，只认通用语言形态、不硬编码类
        # 目词，换领域同法适用
        category_splitter = re.compile(
            "|".join(
                re.escape(word)
                for word in sorted(
                    set(_LITERAL_FUNCTION_WORDS)
                    | set(_LITERAL_GENERIC_TERMS)
                    | {"分别", "多少", "什么", "怎么", "如何",
                       "哪些", "哪个", "是否", "多久"},
                    key=len, reverse=True,
                )
            )
            + "|[" + "".join(
                re.escape(char)
                for char in _LITERAL_FUNCTION_CHARS
            ) + "]"
        )
        # 类目片段表：中文连续串切分后至少两字、非泛
        # 词、保序去重，至多八段防长问题换入失控；泛
        # 词拆分后修饰与类目各占一段，上限仍按六段会
        # 把排在问题末尾的类目（如证书）截掉、该类目
        # 永不核对覆盖，故放宽到八段，换入仍受总上限
        # 与单文档上限及唯一覆盖保护约束
        category_segments: list[str] = []
        for run in re.findall(r"[\u4e00-\u9fff]+", query):
            for segment in category_splitter.split(run):
                if (
                    len(segment) >= 2
                    and segment not in _LITERAL_GENERIC_TERMS
                    and segment not in category_segments
                ):
                    category_segments.append(segment)
        category_segments = category_segments[:8]
        # 候选正文表：章节、原文与摘要，不含标题。类
        # 目覆盖只认正文，标题含类目词不算该类目已有
        # 片段进证据（标题锚定资料全部片段标题相同）
        body_texts = [
            " ".join(
                str(item.get(field) or "")
                for field in (
                    "sectionPath", "content", "summary",
                )
            ).strip() or str(item.get("text") or "")
            for item in items
        ]
        # 候选标题表：主体片段判定与同标题换入判定用
        title_texts = [
            str(item.get("title") or "") for item in items
        ]

        def _document_key(
            # 候选下标，无资料标识时兜底键
            index: int,
        ) -> str:
            """取候选资料键，与配额计数同一口径。

            入参：index 候选下标。返回值：资料标识字
            符串，缺失时用元素标识兜底各自独立计数。
            """
            return str(
                items[index].get("documentId")
                or items[index].get("elementId") or ""
            )

        for segment in category_segments:
            # 主体片段跳过：片段出现在已选标题中说明
            # 它是点名主体（人名/资料名），不是待覆盖
            # 类目，不为它换入只含主体名的介绍段
            if any(
                segment in title_texts[index]
                for index in kept_indexes
            ):
                continue
            # 类目已覆盖：已选正文任一含该类目词即不
            # 动原选择，强证据排序口径不变
            if any(
                segment in body_texts[index]
                for index in kept_indexes
            ):
                continue
            # 已选资料与标题集合：换入只认同资料或同
            # 标题候选，别家同类目片段不串入冒充本资
            # 料类目条目
            kept_documents = {
                _document_key(index)
                for index in kept_indexes
                if _document_key(index)
            }
            kept_titles = {
                title_texts[index]
                for index in kept_indexes
                if title_texts[index]
            }
            # 换入候选：未选、正文含类目词、且同资料
            # 或同标题者，按承载确证、承载分、条目丰
            # 富度、字面分、精排分优先、原序兜底取最
            # 佳一条。条目丰富度认正文英文专名个数：
            # 类目词常只写在章节标题段、条目段靠章节
            # 路径带类目词进候选，标题段字面分再高也
            # 不含任何条目，旧口径按字面分选标题段换
            # 入、证据里只有类目名没有条目内容，模型
            # 仍答不出该类目条目（测评 hr-09 技能/证
            # 书段未入证据）；专名多的清单段优先换入，
            # 只认清单形态、不硬编码条目，领域无关
            incoming = [
                index for index in range(len(items))
                if index not in kept_indexes
                and segment in body_texts[index]
                and (
                    _document_key(index) in kept_documents
                    or title_texts[index] in kept_titles
                )
            ]
            if not incoming:
                continue
            incoming.sort(
                key=lambda index: (
                    1 if items[index].get("specConfirmed")
                    else 0,
                    float(
                        items[index].get("bearingScore")
                        or 0.0
                    ),
                    # 条目丰富度：正文英文专名个数封顶
                    # 四个，清单段压过只有类目词的标题段
                    min(
                        4,
                        len(_english_proper_names(
                            body_texts[index]
                        )),
                    ),
                    float(
                        items[index].get("literalScore")
                        or 0.0
                    ),
                    float(items[index].get("score") or 0.0),
                    -index,
                ),
                reverse=True,
            )
            # 换入下标：最佳同资料类目候选
            incoming_index = incoming[0]

            def _swap_in(
                # 待换入候选下标（类目段或其条目陪同段）
                swap_index: int,
                # 受保护下标：陪同换入时刚换入的标题段，
                # 不作换出候选，防条目段把标题段顶掉、
                # 证据只剩无类目上下文的条目
                protect_index: int = -1,
            ) -> bool:
                """换入候选并换出最低优先已选片段。

                入参：swap_index 待换入下标。返回值：
                是否完成换入。换出候选按原序倒序（最
                低优先在前），同资料者优先换出保单文
                档计数不变；其他类目唯一覆盖者不换
                出，防补一个类目又丢另一个类目；换入
                资料已达单文档上限且换出者不在同一资
                料时不换，防突破上限（回填轮除外，与
                既有口径一致）。无合格换出者返回假，
                原选择一字不动。
                """
                # 换入资料键：单文档上限核对用
                swap_document = _document_key(swap_index)
                # 换出候选：最低优先在前、同资料优先
                victims = sorted(
                    (
                        index for index in kept_indexes
                        if index != protect_index
                    ),
                    reverse=True,
                )
                victims.sort(
                    key=lambda index: (
                        0 if _document_key(index)
                        == swap_document else 1
                    )
                )
                # 换出下标：首个合格换出者，无则不换
                victim_index = -1
                for index in victims:
                    # 唯一覆盖核对：本片段是其他类目
                    # 片段在已选正文中的唯一覆盖时保留
                    sole_cover = any(
                        other != segment
                        and other in body_texts[index]
                        and not any(
                            other in body_texts[kept]
                            for kept in kept_indexes
                            if kept != index
                        )
                        for other in category_segments
                    )
                    if sole_cover:
                        continue
                    # 单文档上限核对：换入资料已达上
                    # 限且换出者不在同一资料时换入会
                    # 破上限，跳过
                    if (
                        swap_document
                        and _document_key(index)
                        != swap_document
                        and counts.get(swap_document, 0)
                        >= per_doc
                        and not backfill
                    ):
                        continue
                    victim_index = index
                    break
                if victim_index < 0:
                    return False
                # 执行换入换出并同步单文档计数：总
                # 数不变，同资料换入换出计数不变，
                # 异资料同标题换入时两边计数各增减一
                kept_indexes.discard(victim_index)
                kept_indexes.add(swap_index)
                victim_document = _document_key(victim_index)
                if victim_document:
                    counts[victim_document] = max(
                        0, counts.get(victim_document, 0) - 1
                    )
                if swap_document:
                    counts[swap_document] = (
                        counts.get(swap_document, 0) + 1
                    )
                return True

            # 类目段换入：无合格换出者时本类目不换，
            # 原选择不变，继续核对下一类目
            if not _swap_in(incoming_index):
                continue
            # 标题段陪同条目换入：换入段正文只是短标
            # 题（无英文专名条目）时，真正条目常在资
            # 料内紧邻的下一元素且正文不重复类目词，
            # 只换标题段证据里仍无条目内容（测评
            # hr-09 证书标题与条目拆元素、条目段未入
            # 证据）。同资料顺序号加一的未选元素正文
            # 够长或含专名条目时陪同换入，换出规则与
            # 类目段同一口径；条目已在已选、无顺序号
            # 或下一元素只是短标题时不陪同，不凭空扩
            # 大证据。只认顺序与清单形态，领域无关
            incoming_content = str(
                items[incoming_index].get("content") or ""
            ).strip()
            incoming_order = items[incoming_index].get(
                "sortOrder"
            )
            if (
                len(incoming_content) <= 12
                and not _english_proper_names(
                    incoming_content
                )
                and isinstance(incoming_order, int)
                and _document_key(incoming_index)
            ):
                # 陪同候选：同资料紧邻下一元素、未选、
                # 正文含条目形态者，取原序首个
                companions = [
                    index for index in range(len(items))
                    if index not in kept_indexes
                    and _document_key(index)
                    == _document_key(incoming_index)
                    and items[index].get("sortOrder")
                    == incoming_order + 1
                    and (
                        len(str(
                            items[index].get("content")
                            or ""
                        ).strip()) >= 6
                        or _english_proper_names(
                            body_texts[index]
                        )
                    )
                ]
                if companions:
                    _swap_in(
                        companions[0],
                        protect_index=incoming_index,
                    )
    # 按原相对顺序返回，排序口径不被覆盖优先打乱
    return [
        item for index, item in enumerate(items)
        if index in kept_indexes
    ]


def _select_hits_with_quota(
    # 强证据条目，已按相关性降序
    strong: list[dict],
    # 支持片段条目（低于使用阈值、高于支持下限），已排序
    support: list[dict],
    # 进上下文总条数上限
    final_top_k: int,
    # 同一资料条数上限
    per_document_limit: int,
    # 用户问题原文，多强实体覆盖优先用（可选）
    query: str = "",
) -> list[dict]:
    """强证据优先、支持片段只取同文档，按配额组装命中。

    入参：strong 强证据、support 支持片段、final_top_k
    总上限、per_document_limit 单文档上限。返回值：命中
    列表，强证据在前、支持片段随后，各自保持原序。支持
    片段只允许与已选强证据同一资料：规格表拆行靠同资料
    片段补齐数值行，别家资料的弱片段进上下文只会串答
    （借别家数字冒充本资料结论），一律不用。无强证据时
    返回空，弱证据单独出现仍判无足够依据，门槛不变。
    """
    # 先按单文档配额选强证据，多实体问题做覆盖优先
    selected = apply_document_quota(
        strong, final_top_k, per_document_limit, query=query
    )
    if not selected:
        return []
    # 已选强证据的资料集合：支持片段只认这些资料
    strong_document_ids = {
        str(item.get("documentId") or "")
        for item in selected
        if item.get("documentId")
    }
    # 同资料支持片段，排除已选元素本身
    selected_ids = {
        str(item.get("elementId") or "") for item in selected
    }
    same_document_support = [
        item for item in support
        if str(item.get("documentId") or "") in strong_document_ids
        and str(item.get("elementId") or "") not in selected_ids
    ]
    # 强证据加支持片段合并后再过一次配额：支持片段不能
    # 把单文档条数顶过上限，也不能挤掉已选强证据（强在前）
    return apply_document_quota(
        selected + same_document_support,
        final_top_k,
        per_document_limit,
        query=query,
    )




# 英文专名停用词：句首通用词与文档套话不是专名清单
# 条目，只含通用英文功能词，不含任何领域专名
_ENGLISH_PROPER_STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that",
    "page", "table", "figure", "note", "chapter", "section",
    "manual", "series", "model", "type", "input", "output",
    "power", "supply", "voltage", "current", "width",
    "height", "weight", "speed", "time", "data", "unit",
    "units", "item", "items", "value", "values", "range",
    "total", "maximum", "minimum", "general", "specification",
    "specifications", "description", "function", "functions",
}


def _english_proper_names(
    # 待抽取文本，候选正文或证据段落
    text: str,
) -> list[str]:
    """抽英文专名清单条目，保序去重，领域无关。

    入参：text 文本。返回值：专名原文列表。只认首字母
    大写词、驼峰词与全大写缩略（至少三字母），含数字
    的型号串与单位别名、通用英文功能词不算专名；技能/
    工具/产品清单条目靠此形态识别，不硬编码任何专名，
    换资料领域同法适用。
    """
    # 专名收集表与已登记小写集合
    names: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(
        r"[A-Z][A-Za-z+#.-]{2,}|[A-Z]{3,}", text or ""
    ):
        # 条目原文去尾部标点，至少三字母
        name = match.group().strip(".-")
        if len(name) < 3:
            continue
        lowered = name.lower()
        # 通用功能词、单位别名与全小写词不算专名；
        # 首字母大写或含内部大写/全大写才算专名形态
        if lowered in _ENGLISH_PROPER_STOPWORDS:
            continue
        if _unit_entry(name):
            continue
        if not (
            name[0].isupper()
            and (
                name.isupper()
                or any(char.isupper() for char in name[1:])
                or name[1:].islower()
            )
        ):
            continue
        if lowered not in seen:
            seen.add(lowered)
            names.append(name)
    return names


def _identifier_endpoint_signal(
    # 待核对文本窗口
    text: str,
) -> tuple[int, int]:
    """数编号区间与同前缀端点组，领域无关。

    入参：text 窗口文本。返回值：(区间个数, 端点组数)。
    区间认同字母前缀两端点以波浪/连字符/至连接的写
    法；端点组认同一短前缀（至多三字母）出现至少两个
    不同编号（如定时器表 T0 与 T191 分列两格、无区间
    分隔符）。型号串内编号（字母数字交替长串）不算端
    点，防型号表冒充编号范围。只认标识符形态，不看编
    号体系含义，换领域同法适用。
    """
    # 区间个数：同前缀两端点连接写法
    range_count = 0
    for match in re.finditer(
        r"([A-Za-z]{1,3})(\d{1,6})\s*(?:~|～|〜|-|—|至)\s*"
        r"([A-Za-z]{1,3})(\d{1,6})",
        text or "",
    ):
        if match.group(1).lower() == match.group(3).lower():
            range_count += 1
    # 端点组：短前缀到不同编号集合，独立编号才计数
    endpoint_numbers: dict[str, set[str]] = {}
    for match in re.finditer(
        r"(?<![A-Za-z0-9-])([A-Za-z]{1,3})(\d{1,6})"
        r"(?![A-Za-z0-9])",
        text or "",
    ):
        prefix = match.group(1).lower()
        endpoint_numbers.setdefault(prefix, set()).add(
            match.group(2)
        )
    # 至少两个不同编号才成端点组
    endpoint_groups = sum(
        1 for numbers in endpoint_numbers.values()
        if len(numbers) >= 2
    )
    return range_count, endpoint_groups


def _spec_bearing_details(
    # 用户问题原文，问法与内容词/实体自动抽取
    query: str,
    # 候选命中字典，含 title/sectionPath/content/summary
    item: dict,
) -> dict:
    """算候选对数值/编号/枚举型问题的答案承载明细。

    入参：query 问题、item 候选。返回值：明细字典，含
    score 承载分、confirmed 是否承载确证、termHits 问
    题内容词命中数、unitNumeric 带单位数值个数、
    rangeCount 编号区间/端点组数、englishNames 英文
    专名个数、entityHit 实体/系列/标题专名归属确证。
    机制：问题为数值型、编号范围型或枚举型问法时，逐
    正文窗口（单句/单行及相邻两三行，容表头与数值行、
    标签与数值分行拆分）核对问题内容词与带单位数值、
    编号区间端点或英文专名清单是否共现；共现且实体/
    系列/标题专名确证归属（无实体问题靠内容词本身）
    即承载确证。旧口径只认多少/几等少数问法、只看同
    句、且承载分只参与配额排序，规格/编号/清单行字
    面分被封顶、精排弱分时整题误拒。问法形态是确定性
    状态，不判断问题主题、不决定资料相关性，只决定是
    否核对正文有无答案承载段；内容词与实体从问题自动
    抽取，不硬编码型号/人名/数值/主题，换工业/医学/
    法律资料同法适用。非此类问法恒返回零分未确证，
    不改变原排序与门槛口径。
    """
    # 空明细：非承载型问法或无正文时返回
    empty = {
        "score": 0.0, "confirmed": False, "termHits": 0,
        "unitNumeric": 0, "rangeCount": 0,
        "englishNames": 0, "entityHit": False,
        # 所问单位命中数：窗口内写明问题所问单位
        # （多少种/多少个一类）数值的不同量纲类数
        "askedUnitHits": 0,
    }
    # 承载型问法：数值、编号范围、枚举三类通用问法形
    # 态。规格/参数/是什么一类问法同样在问数值结论，
    # 旧口径漏认时承载段与样板段同档竞争被挤出
    if not re.search(
        r"多少|几|多大|多长|多高|多重|多快|多久|何时"
        r"|上限|下限|范围|编号|分别|规格|参数|是什么"
        r"|有哪些|哪些|列出|列举|包括什么|有什么",
        query or "",
    ):
        return empty
    # 枚举型问法标记：英文专名清单承载只在此类启用
    enumeration = bool(re.search(
        r"有哪些|哪些|列出|列举|包括什么|有什么", query or ""
    ))
    # 问题三路信号：强实体与内容词元作共现核对口径，
    # 同一问题全部候选共用缓存不逐条重抽
    cached = _SPEC_BEARING_QUERY_CACHE.get(query or "")
    if cached is None:
        entities, content_terms, _numeric = (
            _literal_query_parts(query)
        )
        if len(_SPEC_BEARING_QUERY_CACHE) >= 32:
            _SPEC_BEARING_QUERY_CACHE.clear()
        asked_units = _asked_unit_classes(query)
        _SPEC_BEARING_QUERY_CACHE[query or ""] = (
            entities, content_terms, asked_units,
        )
    else:
        entities, content_terms, asked_units = cached
    # 内容词集合：至少两字，单字词共现无区分度；问法
    # 泛词（规格/参数/范围/编号/系列等）剔除，整表
    # 每行都含这类词加数值时不冒充指标共现（见
    # _SPEC_ASK_TERMS），指标词本身保留作共现口径
    terms = {
        term for term in content_terms
        if len(term) >= 2 and term not in _SPEC_ASK_TERMS
    }
    if not terms and not entities:
        return empty
    # 候选正文：原文优先、摘要次之，无正文退索引文本；
    # 章节路径作归属上下文，枚举问法下另作清单上下文
    # 与条目相邻窗口核对（见下方子句组装），单独章节
    # 名无条目不确证
    # 原文与摘要以换行拼接：摘要句不与原文末行粘成
    # 同一窗口，窗口共现口径与原文行结构一致
    body = "\n".join(
        str(item.get(field) or "")
        for field in ("content", "summary")
    ).strip() or str(item.get("text") or "")
    if not body:
        return empty
    # 归属确证：完整实体或系列段在标题/章节/正文任一
    # 处出现（规格行实体常只在标题），或长内容词（专
    # 名/主题至少三字）在标题中出现（人名简历形态）
    heading_text = " ".join(
        str(item.get(field) or "")
        for field in ("title", "sectionPath")
    )
    # 实体判定保留分隔边界：标题冒号并列系列清单压
    # 紧后相邻系列码粘连，旧口径本家系列码边界全毁、
    # 归属永不确证，承载段整题误拒（tech-12/13）
    entity_hit = any(
        _entity_in_raw_text(
            compact, series, raw, heading_text + " " + body
        )
        for compact, series, raw in entities
    )
    title_text = str(item.get("title") or "")
    # 标题专名命中：二字人名/主题词在标题中同样确证
    # 归属（简历标题含姓名），长词口径会漏掉二字专名
    title_term_hit = any(
        len(term) >= 2 and term in title_text.lower()
        for term in terms
    )
    # 归属口径：有实体时须实体/系列/标题专名确证，
    # 防别家同构规格行借通用指标词冒充承载；无实体
    # 问题（制度数值条款）靠内容词共现本身确证
    attributed = entity_hit or title_term_hit or not entities
    # 正文窗口：逐句逐行加相邻两三行拼接。表头与数值
    # 行、标签与数值常被解析拆成相邻行，只看同句会漏
    # 掉跨行共现；窗口至多三行防整表沾边冒充承载。
    # 窗口表元素为 (窗口文本, 是否表格上下文窗口)
    # HTML 表格行界先转行界再剥标签：MinerU 整表常
    # 是无换行的单行 HTML，旧口径整表成一个子句窗
    # 口，指标词在首行、数值在末行也算共现，泛称表
    # 承载分反超真正写明数值的计数段、把计数段挤出
    # 最终证据整题拒答（测评 tech-01 hitCount 8、
    # neighborCount 2 仍零引用）。剥标签后逐行窗口
    # 与 Markdown 表同口径，表头上下文另由下方表格
    # 窗口补列义，不靠整表粘连冒充共现
    clause_body = re.sub(
        r"</tr\s*>", "\n", body, flags=re.I
    )
    clause_body = re.sub(r"<[^>]+>", " ", clause_body)
    clauses = [
        clause.strip()
        for clause in re.split(r"[。；;\n]", clause_body)
        if clause.strip()
    ]
    # 枚举清单章节上下文：类目词常只写在章节名、条目
    # 段正文只有条目本身（如章节「证书」下只列两项
    # 英文缩略条目），旧口径窗口只看正文、内容词零
    # 命中整段跳过，清单段永不承载确证、被经历类片
    # 段挤出证据（测评 hr-09 漏两项证书条目）。枚举
    # 问法下章节路径作首个子句与条目拼相邻窗口核
    # 对，与表格表头作列义上下文同一道理；章节名单
    # 独成窗无条目形态不确证，非枚举问法口径不变。
    # 只认章节结构与清单形态，不硬编码类目，领域无关
    section_path = str(item.get("sectionPath") or "").strip()
    if enumeration and section_path:
        clauses.insert(0, section_path)
    windows: list[tuple[str, bool]] = []
    for index in range(len(clauses)):
        for size in (1, 2, 3):
            if index + size <= len(clauses):
                windows.append((
                    " ".join(clauses[index:index + size]), False,
                ))
    # 表格上下文窗口：表头行加逐数据行（及相邻行）。
    # 型号/规格表数据行常深埋表头十几行之下，指标词
    # 与单位只写在表头、数据行只有型号与裸数值，相邻
    # 三行窗口内指标词与数值永不共现，承载永不确证
    # （tech-03 型号表深行、tech-07 指标行）。表头是
    # 整表列义，逐行拼表头核对共现是表格结构本身，
    # 不是整表沾边；章节路径同作上下文拼入，指标词
    # 只写在章节名时深行同样可确证。Markdown 行与
    # HTML 行（解析产物两种表格形态）同口径，只认表
    # 格结构，不硬编码指标/型号，换领域同法适用
    table_rows: list[str] = []
    for line in body.splitlines():
        if "|" in line and not _is_table_separator_row(line):
            table_rows.append(line.strip())
    if len(table_rows) < 2:
        # HTML 表格：按行标签切分，剥标签留单元格文本，
        # 标签属性中的数字不冒充数值 token
        html_rows = [
            re.sub(r"<[^>]+>", " ", chunk).strip()
            for chunk in re.split(r"</tr\s*>", body, flags=re.I)
            if "<td" in chunk.lower() or "<th" in chunk.lower()
        ]
        table_rows = [row for row in html_rows if row]
    if len(table_rows) >= 2:
        # 表头上下文：首行加章节路径，逐数据行拼接核对
        # 表头上下文取前两行：首行常是合并标题行、次
        # 行才是列名行（各列所属系列/型号只写在次
        # 行），只拼首行时深处数据行数值列归属无从判
        # 定、承载归属与模型引用都缺列义。次行是数据
        # 行时一并拼入只多一行上下文，元素级确证口径
        # 不变，兄弟冲突与归属确证继续把关防串答
        header_context = " ".join(
            part for part in (
                str(item.get("sectionPath") or ""),
                table_rows[0],
                table_rows[1] if len(table_rows) > 1 else "",
            ) if part.strip()
        )
        # 首行本身也作表格窗口：表头拆到别的元素时首
        # 行就是数据行，只拼表头上下文会漏掉首行型号
        windows.append((
            " ".join(
                part for part in (
                    str(item.get("sectionPath") or ""),
                    table_rows[0],
                ) if part.strip()
            ),
            True,
        ))
        for index in range(1, len(table_rows)):
            windows.append((
                header_context + " " + table_rows[index], True,
            ))
            if index + 1 < len(table_rows):
                windows.append((
                    header_context + " " + table_rows[index]
                    + " " + table_rows[index + 1],
                    True,
                ))
    # 最佳承载明细：逐窗口算分，确证窗口优先于未确证
    best = dict(empty)
    best["entityHit"] = bool(entity_hit or title_term_hit)
    for window, table_context in windows:
        # 窗口小写形态，英文内容词与中文词同口径子串
        lowered = window.lower()
        # 内容词命中：不同词元个数与长词命中标记
        hit_terms = [term for term in terms if term in lowered]
        term_hits = len(hit_terms)
        # 内容词全缺的窗口先不丢弃：表头与数据行拆成
        # 两个元素时数据行只有完整型号与裸数值、指标
        # 词全在表头元素里，下方按完整实体行判定承载；
        # 普通窗口无内容词仍在数值判定后丢弃
        if not term_hits and not table_context:
            continue
        long_term_hit = any(len(term) >= 3 for term in hit_terms)
        # 数值 token：带单位数值与裸数值分开计。条款
        # 序数（第N条/章/节/款/页）是结构编号不是答
        # 案数值，样板段靠序数冒充承载必须排除；点/
        # 个/种/站等计数单位是合法规格数值保留
        unit_numeric = 0
        # 实测单位数值个数：量纲类非计数单位者，单指
        # 标纯文本行确证用，防计数数值通用行冒充承载
        measured_numeric = 0
        bare_numeric = 0
        # 数值 token 表先取一次，裸小数补计要查 token 区间
        window_tokens = _numeric_literal_tokens(window)
        for token in window_tokens:
            unit_class = str(token.get("unit_class") or "")
            if unit_class in ("条", "章", "节", "款", "页"):
                continue
            start = int(token.get("start") or 0)
            if start > 0 and window[start - 1] == "第":
                continue
            if unit_class:
                unit_numeric += 1
                if unit_class not in _COUNT_UNIT_CLASSES:
                    measured_numeric += 1
            else:
                bare_numeric += 1
        # 裸小数补计：小于 10 的裸数值旧口径按序号页码
        # 丢弃，但带小数点的裸数值（重量 0.50、速度
        # 0.065 一类，单位在表头/行标签）不是序号，
        # 是规格数值本身；不补计则整行无数值信号、承
        # 载永不确证（tech-07 重量行）。只补未被带单
        # 位 token 覆盖的小数，防同值重复计权
        for match in re.finditer(
            r"(?<![\d.])\d+\.\d+(?![\d])", window
        ):
            if float(match.group()) >= 10:
                continue
            if any(
                int(token.get("start") or 0) <= match.start()
                < int(token.get("end") or 0)
                for token in window_tokens
            ):
                continue
            bare_numeric += 1
        # 编号区间与端点组信号，问范围/编号时为答案形态
        range_count, endpoint_groups = _identifier_endpoint_signal(
            window
        )
        range_signal = range_count + endpoint_groups
        # 英文专名清单信号，枚举型问题才计
        english_names = (
            len(_english_proper_names(window))
            if enumeration else 0
        )
        # 数值承载：内容词与带单位数值/编号端点共现；
        # 表格裸数值（单位在表头/行标签）普通窗口须内
        # 容词至少两词，表格上下文窗口（表头加数据行）
        # 单个指标词即成立：问宽度与重量两指标时每行
        # 只写一个指标名，旧口径单行永不满两词、整表
        # 永不确证（tech-07）；HTML 表行无竖线分隔，
        # 表格上下文标记同认，不靠竖线判表格形态
        numeric_bearing = bool(
            unit_numeric or range_signal
            or (
                bare_numeric
                and (
                    table_context
                    or ("|" in window and term_hits >= 2)
                )
            )
        )
        # 枚举承载：内容词与至少两个英文专名同窗口，
        # 清单段与只沾字段词的样板段由此区分。旧口径
        # 要求至少三个专名：证书一类清单常只有两项
        # 条目、技能段也常只列两项工具，两项清单永不
        # 承载确证、进不了承载合并表，被同资料经历类
        # 片段挤出最终证据（测评 hr-09 两项证书与容
        # 器技能条目全漏）；两个专名并列已是清单形态，
        # 单个专名仍不算，防散文偶然提及一个工具名冒
        # 充清单段。只认专名并列形态，领域无关
        enum_bearing = bool(enumeration and english_names >= 2)
        if not numeric_bearing and not enum_bearing:
            continue
        # 完整实体数据行承载：表格上下文窗口含问题完
        # 整实体且同行带数值（或编号端点）时，
        # 即使指标词全在拆分的表头元素里、本行零内容
        # 词命中，该行也是所问型号的规格数据行。只认
        # 完整实体不认系列段，防同系列别型号行借数值
        # 密度冒充；归属确证仍在确证判定中把关
        entity_row_bearing = bool(
            table_context and not term_hits and entities
            and (unit_numeric + bare_numeric >= 1 or range_signal)
            and any(
                _entity_in_raw_text(compact, "", raw, window)
                for compact, _series, raw in entities
            )
        )
        if not term_hits and not entity_row_bearing:
            continue
        # 所问单位命中：窗口内数值量纲类与问题明示所
        # 问单位（多少种/多少个）相符的不同类数。计数
        # 段写明种数个数、泛称表只有指标词与其它单位
        # 数值时，旧口径两段承载分同档甚至泛称表靠词
        # 元覆盖反超，计数段在配额与聚焦中被挤出最终
        # 八条（测评 tech-01）；每命中一类所问单位加
        # 两分拉开差距，只认问法单位与数值量纲形态，
        # 不硬编码指标与数值，领域无关
        asked_unit_hits = len({
            str(token.get("unit_class") or "")
            for token in window_tokens
        } & set(asked_units))
        # 承载分：内容词覆盖为主（封顶防 n 元组刷分）、
        # 数值/端点/专名个数为辅、归属确证加一档、所
        # 问单位命中每类加两分
        score = min(4, term_hits) + 2.0 * asked_unit_hits + min(
            4,
            unit_numeric + bare_numeric + 2 * range_signal
            + (min(4, english_names) if enum_bearing else 0),
        ) + (1.0 if attributed and entities else 0.0)
        # 确证判定：内容词实质命中（至少两词或长词）、
        # 答案形态成立、归属确证三者同时满足。枚举清
        # 单例外：单个类目词与至少两项专名同窗口即确
        # 证——清单段正文常只有类目词加条目、第二个
        # 内容词无从出现，旧口径要求两词或长词时两项
        # 证书清单永不确证（测评 hr-09）；归属确证与
        # 锚定限制仍把关，别家同构清单不串入。编号范
        # 围问法下端点与单个指标词共现即确证，端点本
        # 身区分度高不要求多词覆盖；表格上下文窗口单
        # 个指标词与数值共现同样确证（指标行逐行只写
        # 一个指标名，表头已给列义与单位，归属另行确
        # 证防别家同构表借单指标词串答）。纯文本行同
        # 理：解析产物不是表格形态时数据行常只写一个
        # 二字指标词加带单位数值/编号端点（指标全称
        # 只在章节名），旧口径非表格窗口单指标词永不
        # 确证、承载段不进合并表整题拒答；实体已在标
        # 题/章节/正文确证归属且问法泛词已剔除时，单
        # 指标词与实测单位数值/编号端点共现即确证，
        # 计数单位数值通用行不冒充，兄弟冲突另行排除
        confirmed = bool(
            attributed
            and (
                term_hits >= 2 or long_term_hit
                or (enum_bearing and term_hits >= 1)
                or (table_context and term_hits >= 1)
                or (
                    entity_hit and term_hits >= 1
                    and (measured_numeric or range_signal)
                )
                or entity_row_bearing
            )
            and (numeric_bearing or enum_bearing)
        ) or bool(
            attributed and range_signal and term_hits >= 1
            and re.search(r"范围|编号", query or "")
        )
        # 保留最佳窗口：确证优先，其次承载分高者
        if (confirmed, score) > (
            bool(best["confirmed"]), float(best["score"])
        ):
            best = {
                "score": float(score),
                "confirmed": confirmed,
                "termHits": term_hits,
                "unitNumeric": unit_numeric,
                "rangeCount": range_signal,
                "englishNames": english_names,
                "entityHit": bool(entity_hit or title_term_hit),
                "askedUnitHits": asked_unit_hits,
            }
    return best


def _answer_bearing_score(
    # 用户问题原文，判数值型问法与内容词元
    query: str,
    # 候选命中字典，含 content/summary/sectionPath 正文
    item: dict,
) -> float:
    """算候选正文对数值型问题的答案承载分，领域无关。

    入参：query 问题、item 候选。返回值：承载分，零表
    示正文无问题内容词与数值/编号端点/专名清单共现
    的承载段。口径见 _spec_bearing_details，本函数为
    既有调用方保留的数值包装。
    """
    return float(_spec_bearing_details(query, item)["score"])


def _candidate_spec_confirmed(
    # 用户问题原文
    query: str,
    # 候选命中字典，可能已带 specConfirmed 标记
    item: dict,
) -> bool:
    """判候选是否规格承载确证，优先用随候选下传标记。

    入参：query 问题、item 候选。返回值：确证为 True。
    配额排序已算过承载明细并随候选下传标记时直接复
    用，缺失（纯逻辑调用/旧候选）按问题现算，口径与
    _spec_bearing_details 一致。兄弟系列冲突候选不确
    证，别家同构规格表不借承载通道串答。
    """
    # 兄弟系列冲突先排除，确证通道不放行别家系列
    entities = _literal_query_parts(query)[0] if query else []
    if entities and _sibling_series_conflict(entities, item):
        return False
    if item.get("specConfirmed") is not None:
        return bool(item.get("specConfirmed"))
    return bool(_spec_bearing_details(query, item)["confirmed"])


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
    # 同一资料进上下文条数上限，防单文档挤满最终命中
    per_document_limit: int = FINAL_PER_DOCUMENT_LIMIT,
    # 用户问题原文，点名资料标题时弱分片段按强证据用
    query: str = "",
) -> tuple[str, list[dict], str, float]:
    """证据门槛裁决：相关性分数决定用不用企业资料。

    入参：candidates 候选、reranked 精排是否生效、三档阈
    值、final_top_k 条数上限、per_document_limit 单文档
    上限。返回值：(status, hits, evidence_level,
    top_score)，status 为 ok/no_evidence，evidence_level
    为 strong/weak/none。规则：精排生效时逐条过滤，达到
    使用阈值才进上下文；最高分只到弱阈值判 weak；精排降
    级时改用更高的向量余弦下限逐条过滤，达不到不拿融合
    序冒充相关性。最终命中过单文档配额，支持片段只取与
    强证据同一资料的片段，防别家弱片段串答。问题专名/
    主题词/型号在少数资料标题中确证（标题锚定）且锚定
    资料有弱分以上片段时，证据只取锚定资料并按文档聚
    合补齐多字段/规格行：逐片段精排弱分不误拒整份确证
    资料，别家模板强片段不进上下文串人串文档；锚定资
    料无弱分片段时不启用限定，退回通用门槛防误锚定。
    """
    # 无候选直接无证据
    if not candidates:
        return "no_evidence", [], "none", 0.0
    # 标题锚定资料集合（restrict 口径含系列段确证）
    _boost_ids, anchor_ids = _title_anchor_document_ids(
        query, candidates
    )

    def _anchored(
        # 候选命中字典
        item: dict,
        # 候选下标，无资料标识时兜底键
        index: int,
    ) -> bool:
        """判候选是否属于标题锚定资料。"""
        return (
            _candidate_document_key(item, index) in anchor_ids
        )

    def _literal_confirmed(
        # 候选命中字典
        item: dict,
        # 候选下标，字面分字典兜底键
        index: int,
        # 字面分字典，候选未带 literalScore 时查
        literal_scores: dict,
    ) -> bool:
        """判候选是否字面确证（实体确证加正文内容词）。

        入参：item 候选、index 下标、literal_scores 字
        面分字典。返回值：字面分达到 0.5、问题强实体
        （完整或系列段）在标题/章节/正文任一处确证、
        且正文（章节/原文/摘要）含至少一个问题内容词
        时 True；问题无强实体时只查内容词、无内容词
        时只查实体。规格行常不重复系列名、实体只在资
        料标题中确证，故实体不强制进正文；但只靠系列
        名沾边、内容词全缺的同系列无关段（外形尺寸/
        通信设定一类）字面分也能过 0.5，正文内容词
        确证挡住这类碎片误放串答。只认实体与词元形
        态，领域无关。
        """
        # 字面分：候选已带优先，缺失查现算字典
        literal_score = float(
            item.get("literalScore")
            if item.get("literalScore") is not None
            else literal_scores.get(
                str(item.get("elementId") or index), 0.0
            )
        )
        if literal_score < 0.5:
            return False
        # 问题三路信号：强实体与内容词元作正文确证口径
        entities, content_terms, _numeric = (
            _literal_query_parts(query)
        )
        # 正文压紧串：章节、原文与摘要，不含标题
        body_compact = _compact_entity(
            " ".join(
                str(item.get(field) or "")
                for field in ("sectionPath", "content", "summary")
            ).strip() or str(item.get("text") or "")
        )
        # 全文原文：标题加正文，实体确证保留分隔边界
        # （规格行实体常只在标题并列清单中出现，压紧
        # 粘连会毁边界，见 _entity_in_raw_text）
        haystack_text = " ".join(
            str(item.get(field) or "")
            for field in (
                "title", "sectionPath", "content", "summary",
            )
        ).strip() or str(item.get("text") or "")
        # 实体确证：完整串或系列段任一在标题/正文出现
        if entities and not any(
            _entity_in_raw_text(
                compact, series, raw, haystack_text
            )
            for compact, series, raw in entities
        ):
            return False
        # 内容词正文确证：至少一个问题内容词在正文出现，
        # 防同系列无关段只靠系列名沾边过确证线
        if content_terms and not any(
            term in body_compact for term in content_terms
        ):
            return False
        return True

    # 锚定资料单文档配额：证据限定在锚定资料内时多字
    # 段/多规格行需要更多片段，配额放宽到至多 6 条，
    # 总条数仍受 final_top_k 约束不挤占上下文
    anchored_per_doc = min(
        final_top_k, max(per_document_limit, 6)
    ) if final_top_k > 0 else per_document_limit
    # 承载确证准入共用口径：锚定资料存在时非锚定承
    # 载段须完整实体在标题/正文确证才准入（保留分隔
    # 边界，并列系列清单标题中的完整系列码同样确
    # 证）；枚举清单类问题无强实体，别家同构清单不借
    # 承载弱分串人，数值条款让位场景实体确证的别家
    # 承载段仍可准入
    gate_entities = _literal_query_parts(query)[0]

    def _bearing_gate_allowed(
        # 候选下标，锚定判定兜底键
        index: int,
        # 候选命中字典
        item: dict,
    ) -> bool:
        """判承载确证候选是否过锚定限制。入参下标与候选，出参布尔。"""
        if not anchor_ids or _anchored(item, index):
            return True
        haystack_text = " ".join(
            str(item.get(field) or "")
            for field in (
                "title", "sectionPath", "content", "summary",
            )
        )
        return any(
            _entity_in_raw_text(compact, "", raw, haystack_text)
            for compact, _series, raw in gate_entities
        )

    def _collect_bearing_admissible(
        # True 按精排分下限、False 按向量分下限收集
        use_rerank_score: bool,
    ) -> list[dict]:
        """收集可准入的规格承载确证候选，承载分降序。

        入参：use_rerank_score 是否精排口径。返回值：
        承载确证、过锚定限制、且分数达到下限的候选
        列表。精排口径下限为弱阈值一半（近零分仍不
        放行，不架空精排明显无关判定）；降级口径下
        限为向量下限减 0.15 或图路强命中，与字面确
        证准入同口径。旧口径承载准入只在无强片段、
        无锚定、无字面确证的最后分支才启用：任一别
        家片段精排强分或锚定资料有样板段时门槛提前
        返回，真正写明数值的承载段被整段排除，模型
        看不到答案只能整题拒答（测评剩余七题）。现
        各分支统一合并本表，承载段与强证据同进上下
        文，配额与数字校验继续兜底防串答编造。
        """
        # 分数下限：精排弱阈值一半 / 降级向量弱区间
        bearing_floor = (
            weak_threshold * SPEC_BEARING_GATE_MIN_RATIO
        )
        vector_floor = degraded_vector_min_score - 0.15
        # 锚定承载段优先：标题锚定已确证问题所指资料
        # 时，非锚定承载段（实体只在正文偶然出现）不
        # 凭承载分/字面分压过锚定资料的数值行占配额；
        # 无锚定时此档恒零、原排序口径不变
        return [
            item for _index, item in sorted(
                (
                    (index, item)
                    for index, item in enumerate(candidates)
                    if _candidate_spec_confirmed(query, item)
                    and _bearing_gate_allowed(index, item)
                    and (
                        float(item.get("score") or 0.0)
                        >= bearing_floor
                        if use_rerank_score else (
                            float(item.get("vectorScore") or 0.0)
                            >= vector_floor
                            or float(item.get("graphScore") or 0.0)
                            >= 0.5
                        )
                    )
                ),
                key=lambda pair: (
                    1 if _anchored(pair[1], pair[0]) else 0,
                    float(pair[1].get("bearingScore") or 0.0),
                    float(pair[1].get("literalScore") or 0.0),
                    float(pair[1].get("score") or 0.0),
                ),
                reverse=True,
            )
        ]

    def _collect_bearing_merge() -> list[dict]:
        """收集已判 ok 分支合并用的承载确证候选，承载分降序。

        入参：无（闭包读 query/candidates）。返回值：承载
        确证且过锚定限制的候选列表，不再设精排/向量分数
        下限。本表只在证据门槛已凭强片段、锚定、点名或
        字面确证判 ok 的分支合并进上下文，不单独决定用不
        用资料：单独准入仍走 _collect_bearing_admissible
        的近零分下限，无强证据时承载段不架空精排明显无
        关判定、拒答口径不变。已判 ok 时再按分数下限排除
        承载段只会丢答案：长规格表摘录精排近零分是常态，
        且系列名出现在多份资料标题中时标题锚定整组失效
        （锚定上限两份），真正写明数值的承载段既非锚定又
        近零分，旧口径合并表把它排除、门槛凭样板段判 ok
        命中十余条，模型却看不到数值只能整题拒答零引用
        （测评 tech-01/09/12/13 diagnostics stage=ok、
        hitCount 18/14/18/18 却整题拒答）。承载确证本身
        已要求问题内容词与带单位数值/编号端点共现且实体
        归属确证，兄弟系列冲突与非锚定别家段仍由确证判
        定与锚定限制（完整实体须在标题/正文确证）挡住，
        合并后仍过单文档与总配额、数字型号校验继续兜底
        防串答编造。只认共现与实体形态，领域无关。
        """
        # 锚定承载段优先合并，理由同
        # _collect_bearing_admissible：锚定资料数值行
        # 先过单文档与总配额，非锚定承载段只补位不抢
        # 位，防实体在多份资料正文出现时别家承载段占
        # 满命中、锚定答案段被挤出整题拒答
        return [
            item for _index, item in sorted(
                (
                    (index, item)
                    for index, item in enumerate(candidates)
                    if _candidate_spec_confirmed(query, item)
                    and _bearing_gate_allowed(index, item)
                ),
                key=lambda pair: (
                    1 if _anchored(pair[1], pair[0]) else 0,
                    float(pair[1].get("bearingScore") or 0.0),
                    float(pair[1].get("literalScore") or 0.0),
                    float(pair[1].get("score") or 0.0),
                ),
                reverse=True,
            )
        ]

    def _merge_bearing(
        # 分支原强证据列表
        strong_items: list[dict],
        # 可准入承载确证候选列表
        bearing_items: list[dict],
    ) -> list[dict]:
        """承载确证段置于强证据之前合并，去重保序。

        入参：strong_items 分支强证据、bearing_items
        承载准入表。返回值：合并列表，承载段在前先
        过单文档与总配额，样板强片段不占满名额把数
        值行挤出；无承载段时原样返回，旧口径不变。
        """
        if not bearing_items:
            return strong_items
        bearing_ids = {id(item) for item in bearing_items}
        return list(bearing_items) + [
            item for item in strong_items
            if id(item) not in bearing_ids
        ]

    if reranked:
        # 承载确证准入表：各提前返回分支统一合并，承
        # 载段不被强片段/锚定样板/字面确证分支排除
        bearing_admissible = _collect_bearing_admissible(True)
        # 已判 ok 分支合并表：承载段不因精排近零被排除
        bearing_merge = _collect_bearing_merge()
        # 精排最高分与逐条过滤后的强证据
        top_score = max(float(item.get("score") or 0.0) for item in candidates)
        strong = [
            item for item in candidates
            if float(item.get("score") or 0.0) >= relevance_threshold
        ]
        # 标题锚定聚合：锚定资料有弱分以上片段时只用
        # 锚定资料。强片段优先，弱片段按字面分补齐同
        # 资料多字段/规格行（支持下限放宽到弱阈值减
        # 0.05 与使用阈值减 0.25 的较高者）；别家资料
        # 即使精排强分也不进上下文，防模板串人串文档
        if anchor_ids:
            anchored_items = [
                item for index, item in enumerate(candidates)
                if _anchored(item, index)
            ]
            # 锚定准入认字面确证：标题锚定资料内正文
            # 字面分达到 0.5 的片段（型号/指标行确证）
            # 即使精排弱分也准入。旧口径只认精排弱阈
            # 值，锚定资料全部弱分时整支跳过、回落到
            # 非锚定强片段，别家同构表串答或整答拒答
            anchored_admissible = [
                item for item in anchored_items
                if float(item.get("score") or 0.0)
                >= weak_threshold
                or float(item.get("literalScore") or 0.0) >= 0.5
                # 规格承载确证同样准入：内容词与数值/
                # 端点/专名清单共现的规格行精排弱分
                # 不误拒整份锚定资料
                or _candidate_spec_confirmed(query, item)
            ]
            # 锚定让位：锚定资料只有无数值样板段、别家
            # 强证据有问题词与数值同句的条款段时，不限定
            # 在锚定资料内，退回通用门槛让数值条款进上下
            # 文（fin02）；锚定资料自身有承载段时不让位，
            # 防模板串档的原口径不变
            anchored_bearing = max(
                (
                    _answer_bearing_score(query, item)
                    for item in anchored_items
                ),
                default=0.0,
            )
            outside_bearing = max(
                (
                    _answer_bearing_score(query, item)
                    for index, item in enumerate(candidates)
                    if not _anchored(item, index)
                    and float(item.get("score") or 0.0)
                    >= relevance_threshold
                ),
                default=0.0,
            )
            if anchored_admissible and not (
                anchored_bearing < 3 <= outside_bearing
            ):
                # 锚定强证据承载段优先排序：承载确证段排
                # 在样板段之前先过单文档配额，旧口径按精
                # 排序排列时长规格表承载段弱分排在配额之
                # 外被丢弃（见 _collect_bearing_merge）
                anchored_strong = sorted(
                    (
                        item for item in anchored_items
                        if float(item.get("score") or 0.0)
                        >= relevance_threshold
                        or float(
                            item.get("literalScore") or 0.0
                        ) >= 0.5
                        or _candidate_spec_confirmed(query, item)
                    ),
                    key=lambda item: (
                        1 if item.get("specConfirmed") else 0,
                        float(item.get("bearingScore") or 0.0),
                        float(item.get("literalScore") or 0.0),
                        float(item.get("score") or 0.0),
                    ),
                    reverse=True,
                ) or anchored_admissible
                # 支持下限：锚定资料内放宽，补齐字段行
                anchored_floor = max(
                    weak_threshold - 0.05,
                    relevance_threshold - 0.25,
                )
                # 支持片段按字面分优先排序：字段/规格行
                # 字面确证高、精排弱分靠后时仍先补齐
                anchored_support = sorted(
                    (
                        item for item in anchored_items
                        if id(item) not in {
                            id(strong_item)
                            for strong_item in anchored_strong
                        }
                        and float(item.get("score") or 0.0)
                        >= anchored_floor
                    ),
                    key=lambda item: (
                        1 if item.get("specConfirmed") else 0,
                        float(item.get("bearingScore") or 0.0),
                        float(item.get("literalScore") or 0.0),
                        float(item.get("score") or 0.0),
                    ),
                    reverse=True,
                )
                hits = _select_hits_with_quota(
                    _merge_bearing(
                        anchored_strong, bearing_merge
                    ),
                    anchored_support,
                    final_top_k, anchored_per_doc, query=query,
                )
                return "ok", hits, "strong", top_score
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
            # 支持片段：低于使用阈值但不低于支持下限，只取
            # 与强证据同一资料者（见 _select_hits_with_quota）
            support = sorted(
                (
                    item for item in candidates
                    if support_floor
                    <= float(item.get("score") or 0.0)
                    < relevance_threshold
                ),
                # 支持片段承载确证优先补规格行，样板段
                # 不占同资料支持名额
                key=lambda item: (
                    1 if item.get("specConfirmed") else 0,
                    float(item.get("bearingScore") or 0.0),
                    float(item.get("literalScore") or 0.0),
                    float(item.get("score") or 0.0),
                ),
                reverse=True,
            )
            # 数值型问题承载段优先：强证据内真正写明数值
            # 条款的片段排前先进上下文配额，无数值样板段
            # 不占最终命中名额；非数值型承载分恒零、原序
            # 不变，稳定排序保精排相对序
            strong = sorted(
                strong,
                key=lambda item: _answer_bearing_score(
                    query, item
                ),
                reverse=True,
            )
            hits = _select_hits_with_quota(
                _merge_bearing(strong, bearing_merge),
                support, final_top_k, per_document_limit,
                query=query,
            )
            return "ok", hits, "strong", top_score
        # 点名资料弱分确证：问题精确点名资料标题且该
        # 资料片段精排分达到弱阈值时，相关性已由字面
        # 确证，按强证据用该资料片段（只取点名资料，
        # 防别家弱片段串答）；未点名时弱分仍不用
        titled = [
            item for item in candidates
            if _title_matches_query(item, query)
            and float(item.get("score") or 0.0) >= weak_threshold
        ]
        if titled:
            hits = _select_hits_with_quota(
                _merge_bearing(titled, bearing_merge),
                [], final_top_k, per_document_limit,
                query=query,
            )
            return "ok", hits, "strong", top_score
        # 字面确证准入：无标题锚定、无精排强片段时，
        # 字面分达到 0.5（与锚定准入同一确证线）且精
        # 排分不低于弱阈值的片段按强证据用。型号/专名
        # 在正文中字面确证、精排只给弱分是规格表常态，
        # 旧口径只有标题锚定资料能凭字面确证准入，锚定
        # 因系列名出现在多份标题中失效时整答误拒（测评
        # tech-07/13）；精排近零分（低于弱阈值）仍不用，
        # 字面命中不架空精排的明显无关判定。支持片段只
        # 取确证片段同资料弱片段补规格行，别家弱片段不
        # 进上下文，数字型号校验继续兜底防编造
        literal_scores = literal_match_scores(query, candidates)
        confirmed = sorted(
            (
                item for index, item in enumerate(candidates)
                if float(item.get("score") or 0.0)
                >= weak_threshold
                and (
                    _literal_confirmed(
                        item, index, literal_scores
                    )
                    or _candidate_spec_confirmed(query, item)
                )
            ),
            key=lambda item: (
                float(item.get("literalScore") or 0.0),
                float(item.get("score") or 0.0),
            ),
            reverse=True,
        )
        if confirmed:
            # 支持下限与强证据分支同口径：使用阈值减
            # 0.15 且不低于弱阈值，只补同资料规格行
            support_floor = max(
                weak_threshold, relevance_threshold - 0.15
            )
            support = [
                item for item in candidates
                if support_floor
                <= float(item.get("score") or 0.0)
                < relevance_threshold
            ]
            hits = _select_hits_with_quota(
                _merge_bearing(confirmed, bearing_merge),
                support, final_top_k,
                per_document_limit, query=query,
            )
            return "ok", hits, "strong", top_score
        # 规格承载确证准入：无强片段、无字面确证时，
        # 内容词与带单位数值/编号端点/英文专名清单共
        # 现且归属确证的承载段，精排分达到弱阈值一半
        # 即按强证据用。规格行精排常只给弱分以下、字
        # 面分又被多指标词元稀释，旧口径整题误拒（测
        # 评剩余六题）；精排近零分（低于一半弱阈值）
        # 仍不用，明显无关判定不被承载确证架空。支持
        # 片段只取确证片段同资料弱片段补规格行，别家
        # 弱片段不进上下文，数字校验继续兜底防编造
        bearing_confirmed = bearing_admissible
        if bearing_confirmed:
            # 支持下限与强证据分支同口径，只补同资料行
            support_floor = max(
                weak_threshold, relevance_threshold - 0.15
            )
            support = [
                item for item in candidates
                if support_floor
                <= float(item.get("score") or 0.0)
                < relevance_threshold
            ]
            hits = _select_hits_with_quota(
                bearing_confirmed, support, final_top_k,
                per_document_limit, query=query,
            )
            return "ok", hits, "strong", top_score
        # 弱相关：有点关系但不足以作答依据，明示不用
        if top_score >= weak_threshold:
            return "no_evidence", [], "weak", top_score
        return "no_evidence", [], "none", top_score
    # 精排降级：向量余弦逐条过滤，门槛高于预过滤下限；
    # 承载确证准入表同精排口径合并各分支，强片段或
    # 锚定样板段提前返回不排除数值承载段
    bearing_admissible = _collect_bearing_admissible(False)
    # 已判 ok 分支合并表：承载段不因向量弱分被排除
    bearing_merge = _collect_bearing_merge()
    top_score = max(
        float(item.get("vectorScore") or 0.0) for item in candidates
    )
    strong = [
        item for item in candidates
        if float(item.get("vectorScore") or 0.0)
        >= degraded_vector_min_score
        or float(item.get("graphScore") or 0.0) >= 0.5
    ]
    # 精排降级同样认标题锚定聚合：锚定资料片段向量分
    # 达到下限减 0.20 即按强证据用且只用锚定资料，支
    # 持片段放宽到下限减 0.30 补齐同资料字段/规格行
    if anchor_ids:
        anchored_items = [
            item for index, item in enumerate(candidates)
            if _anchored(item, index)
        ]
        anchored_admissible = [
            item for item in anchored_items
            if float(item.get("vectorScore") or 0.0)
            >= degraded_vector_min_score - 0.20
            or float(item.get("graphScore") or 0.0) >= 0.5
            # 降级口径同认字面与承载确证，理由见精排分支
            or float(item.get("literalScore") or 0.0) >= 0.5
            or _candidate_spec_confirmed(query, item)
        ]
        # 精排降级同样认锚定让位：锚定资料无数值承载
        # 段、别家强证据有承载段时不限定锚定资料
        anchored_bearing = max(
            (
                _answer_bearing_score(query, item)
                for item in anchored_items
            ),
            default=0.0,
        )
        outside_bearing = max(
            (
                _answer_bearing_score(query, item)
                for index, item in enumerate(candidates)
                if not _anchored(item, index)
                and (
                    float(item.get("vectorScore") or 0.0)
                    >= degraded_vector_min_score
                    or float(item.get("graphScore") or 0.0)
                    >= 0.5
                )
            ),
            default=0.0,
        )
        if anchored_admissible and not (
            anchored_bearing < 3 <= outside_bearing
        ):
            anchored_support = sorted(
                (
                    item for item in anchored_items
                    if id(item) not in {
                        id(strong_item)
                        for strong_item in anchored_admissible
                    }
                    and float(item.get("vectorScore") or 0.0)
                    >= degraded_vector_min_score - 0.30
                ),
                key=lambda item: (
                    float(item.get("literalScore") or 0.0),
                    float(item.get("vectorScore") or 0.0),
                ),
                reverse=True,
            )
            hits = _select_hits_with_quota(
                _merge_bearing(
                    anchored_admissible, bearing_merge
                ),
                anchored_support,
                final_top_k, anchored_per_doc, query=query,
            )
            return "ok", hits, "strong", top_score
    if strong:
        # 降级同理：已有强片段时纳入下限减 0.10 的支持
        # 片段补齐规格表行，单独弱片段仍判无足够依据；
        # 支持片段同样只取与强证据同一资料并过单文档配额
        # 强证据对象标识集合，支持片段排除强证据本身
        strong_object_ids = {id(item) for item in strong}
        support = [
            item for item in candidates
            if id(item) not in strong_object_ids
            and (
                float(item.get("vectorScore") or 0.0)
                >= degraded_vector_min_score - 0.10
                or float(item.get("graphScore") or 0.0) >= 0.4
            )
        ]
        hits = _select_hits_with_quota(
            _merge_bearing(strong, bearing_merge),
            support, final_top_k, per_document_limit,
            query=query,
        )
        return "ok", hits, "strong", top_score
    # 精排降级同样认点名确证：点名资料片段向量分达到
    # 弱区间（下限减 0.15）即按强证据用，只取点名资料
    titled = [
        item for item in candidates
        if _title_matches_query(item, query)
        and float(item.get("vectorScore") or 0.0)
        >= degraded_vector_min_score - 0.15
    ]
    if titled:
        hits = _select_hits_with_quota(
            _merge_bearing(titled, bearing_merge),
            [], final_top_k, per_document_limit,
            query=query,
        )
        return "ok", hits, "strong", top_score
    # 精排降级同样认字面确证准入：字面分达到 0.5 且
    # 向量分在弱区间（下限减 0.15）以上按强证据用，
    # 口径与精排分支一致，向量近零仍不用
    literal_scores = literal_match_scores(query, candidates)
    confirmed = sorted(
        (
            item for index, item in enumerate(candidates)
            if float(item.get("vectorScore") or 0.0)
            >= degraded_vector_min_score - 0.15
            and (
                _literal_confirmed(
                    item, index, literal_scores
                )
                or _candidate_spec_confirmed(query, item)
            )
        ),
        key=lambda item: (
            float(item.get("literalScore") or 0.0),
            float(item.get("vectorScore") or 0.0),
        ),
        reverse=True,
    )
    if confirmed:
        hits = _select_hits_with_quota(
            _merge_bearing(confirmed, bearing_merge),
            [], final_top_k, per_document_limit,
            query=query,
        )
        return "ok", hits, "strong", top_score
    # 无强/锚定/点名/字面分支时承载确证单独准入，
    # 口径与精排最后分支一致，向量近零仍不放行
    if bearing_admissible:
        hits = _select_hits_with_quota(
            bearing_admissible, [], final_top_k,
            per_document_limit, query=query,
        )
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
    # 本轮待索引元素：当前版本、资料 ready 未删除；含
    # 索引文本版本过期（index_model 后缀非当前版）的全部
    # 存量元素。v2 整表原文只影响表格/图片曾限定类型，
    # v3 标题入索引影响所有元素类型，故版本过期不再限
    # 类型，存量全元素自动重向量化一轮后后缀记 v3 不再
    # 重复捞起；同时带出资料标题组装索引文本
    result = await session.execute(
        select(DocumentElement, Document.title)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            or_(
                DocumentElement.index_status.in_(
                    ("pending", "failed")
                ),
                DocumentElement.index_model.is_(None),
                ~DocumentElement.index_model.endswith(
                    ":" + INDEX_TEXT_VERSION
                ),
            ),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id == DocumentElement.document_version_id,
            Document.status == "ready",
            Document.deleted_at.is_(None),
        )
        .order_by(DocumentElement.document_id, DocumentElement.sort_order)
        .limit(max(1, settings.retrieval_index_batch_size))
    )
    # 元素行与资料标题成对取出，标题随元素入向量索引
    element_rows = list(result.all())
    elements = [row[0] for row in element_rows]
    # 元素标识到资料标题，组装索引文本时按元素取用
    title_by_element_id = {
        row[0].id: row[1] or "" for row in element_rows
    }
    if not elements:
        return {"done": 0, "failed": 0, "skipped": 0}
    # 组装子块：元素标识到子块文本列表
    chunk_rows: list[tuple[DocumentElement, int, str]] = []
    for element in elements:
        # v3 索引文本含资料标题，向量路可按资料名/系列名召回
        text = element_index_text(
            element, title_by_element_id.get(element.id, "")
        )
        if not text:
            # 空文本直接 done 并记索引版本，不建向量也不
            # 被版本过期条件反复捞起重跑
            element.index_status = "done"
            element.index_model = (
                f"{model.id}:{model.model_name}"
                f":{INDEX_TEXT_VERSION}"
            )[:200]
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
            element.index_model = (
                f"{model.id}:{model.model_name}"
                f":{INDEX_TEXT_VERSION}"
            )[:200]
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
    # 图谱同步删该资料节点边，失败靠权限过滤兜底
    await delete_document_graph(document_id)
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
    # 缓存键含索引文本版本，组装口径升级后旧缓存自动失效
    cache_key = hash((INDEX_TEXT_VERSION, tuple(visible_ids)))
    cached = _bm25_cache.get(cache_key)
    if cached is None:
        # 查可见资料当前版本全部元素并带资料标题，标题
        # 词元加权入 BM25 语料（bm25_index_tokens）
        result = await session.execute(
            select(DocumentElement, Document.title)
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
        # 元素与标题成对取出，顺序与元素标识列表对齐
        element_rows = list(result.all())
        # 元素标识与 BM25 语料：标题入索引且标题词元
        # 3 倍加权，点名资料名/系列名时目标片段排前
        element_ids = [row[0].id for row in element_rows]
        corpus = [
            bm25_index_tokens(row[0], row[1] or "")
            for row in element_rows
        ]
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
    scores = bm25.get_scores(bm25_query_tokens(query))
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
    # 查询文本，超长时按关键词命中窗口摘录
    query: str = "",
    # 文档标题：同名模板资料靠标题区分是哪一份
    title: str = "",
    # 章节路径：片段在资料内的位置主题
    section_path: str = "",
    # 表格聚焦标记：证据摘录用，文本未超上限也按行
    # 聚焦摘录，防整表进上下文稀释承载行；精排默认关
    focus_table: bool = False,
) -> str:
    """组装送重排序模型的候选文本，原文引用不受影响。

    入参：text 候选索引文本、max_chars 上限、query 查询、
    title 文档标题、section_path 章节路径、focus_table
    表格聚焦标记。返回值：不超
    过上限的文本，开头带文档标题与章节。模板化资料正文
    高度相似（各部门制度共用套话），只送正文精排分不清
    是哪一份资料，标题与章节是区分相关性的关键信息，必
    须随正文一起送且截断时优先保留。超长整表只取前段会
    把深处数值行截掉、精排判不相关；改为标题章节加前段
    （表头）加关键词命中窗口摘录，让精排看得到问题所问
    那一行。无关键词命中时退回取前段，防超模型上下文整
    批被拒。表格候选按行摘录（表头行加关键词命中行），
    行内型号/项目/数值不被字符窗口切散、列归属可判；
    非表格按命中窗口摘录且预算预先分配，旧口径前段加
    四个窗口拼完再整体截断，深处命中窗口常被截尾丢掉、
    精排根本看不到所问行。
    """
    # 标题章节前缀：非空才拼，索引文本已含章节时重复一
    # 次无妨，精排更易定位；前缀计入上限且截断时保留
    prefix_parts = []
    if (title or "").strip():
        prefix_parts.append(f"文档标题：{title.strip()}")
    if (section_path or "").strip():
        prefix_parts.append(f"章节：{section_path.strip()}")
    prefix = ("\n".join(prefix_parts) + "\n") if prefix_parts else ""
    # 正文预算：总上限减前缀长度，至少留一半给正文防标题
    # 过长把正文全挤掉
    body_budget = max(max_chars // 2, max_chars - len(prefix))
    # 聚焦模式下表格文本即使未超预算也走按行摘录：
    # 整表数千字进上下文、承载行埋在数十行沾边行之
    # 后与超长整表同理稀释模型（见 evidence_excerpt_
    # text）；非表格聚焦无行可摘，原样返回不丢上下文
    if not text or (
        len(text) <= body_budget
        and not (focus_table and len(_table_rows(text)) >= 3)
    ):
        return (prefix + (text or ""))[:max_chars]
    # 查询关键词：字面词元（中文专名/主题 n 元组、强
    # 实体原文、数值 token 原文与规范数值）优先，长词
    # 在前先摘最专的窗口；分词关键词兜底补充。数值行
    # 深埋长表时靠 5000/30 等数值原文定位窗口，专名行
    # 靠人名/主题词定位，防只取前段精排判不相关
    entities, content_terms, numeric_tokens = _literal_query_parts(
        query
    )
    # 所问单位类集：摘录行/窗口写明所问单位数值者
    # 优先，泛称行复述指标词不占摘录预算把计数行
    # 挤出（见 _asked_unit_classes）
    asked_units = _asked_unit_classes(query)
    literal_keywords = (
        [raw for _compact, _series, raw in entities]
        # 实体分段词：表格通配写法（60M□-CM）与范围
        # 写法差异下实体原文整段找不到，分段（60m、cm、
        # x000、x005）仍能定位到确切行附近
        + [
            segment
            for _compact, _series, raw in entities
            for segment in re.split(r"[-/～〜~]", raw)
            if len(segment) >= 2
        ]
        + sorted(
            content_terms,
            key=lambda term: (len(term), content_terms[term]),
            reverse=True,
        )[:10]
        + [
            keyword
            for token in numeric_tokens
            for keyword in (
                str(token["raw"]),
                str(int(token["value"]))
                if float(token["value"]).is_integer()
                else str(token["value"]),
            )
        ]
    )
    # 关键词保序去重：字面词在前，分词词随后补充
    keywords: list[str] = []
    for keyword in literal_keywords + [
        token for token in tokenize(query)
        if token not in _QUERY_STOPWORDS and len(token) >= 2
    ]:
        lowered_keyword = keyword.strip().lower() \
            .replace("～", "~").replace("〜", "~")
        if lowered_keyword and lowered_keyword not in keywords:
            keywords.append(lowered_keyword)
    # 搜索文本小写并归一范围分隔符，与关键词同口径；
    # 逐字等长替换，命中位置与原文一一对应
    lowered = text.lower().replace("～", "~").replace("〜", "~")
    # 表格候选按行摘录：表头行加命中行，行结构完整、
    # 数值列归属可判；字符窗口会把一行切成半截、精排
    # 分不清数值属于哪一列哪一型号
    table_rows = _table_rows(text)
    if len(table_rows) >= 3:
        # 行分表：(行分, 行序, 行原文, 命中关键词集)，
        # 只收有命中行；关键词集供覆盖优先选行，多子
        # 项问题各子项行先入选、同子项重复行不占预算
        scored_rows: list[tuple[float, int, str, frozenset]] = []
        for row_index, row in enumerate(table_rows):
            if row_index == 0 or _is_table_separator_row(row):
                continue
            lowered_row = row.lower() \
                .replace("～", "~").replace("〜", "~")
            # 本行命中的不同关键词集合，覆盖优先选行用
            hit_keywords = frozenset(
                keyword for keyword in keywords
                if keyword in lowered_row
            )
            keyword_hits = len(hit_keywords)
            # 编号端点信号：问编号范围时端点行本身即答
            # 案行，行内可能只有编号与设定值、无问题关
            # 键词，旧口径关键词未命中直接丢弃、精排看
            # 不到端点行判弱分。端点/区间行单独收录加权
            range_count, endpoint_groups = (
                _identifier_endpoint_signal(row)
            )
            range_signal = range_count + endpoint_groups
            # 英文专名清单信号：枚举问题下专名密集行是
            # 清单承载行，行内中文关键词可能只在表头
            english_hits = (
                len(_english_proper_names(row))
                if re.search(r"有哪些|哪些|列出|列举", query or "")
                else 0
            )
            if not keyword_hits and not range_signal \
                    and english_hits < 3:
                continue
            # 实体确证加权：确切型号/范围行优先于只沾
            # 主题词的行；数值密度为辅，封顶防纯数字行
            compact_row = _compact_entity(row)
            entity_hits = sum(
                1 for compact, _series, _raw in entities
                if _entity_in_text(compact, compact_row)
            )
            # 行内数值 token 表：带单位数值单独计数，
            # 承载加分只认带单位数值/编号端点与内容
            # 词共现，裸序号不冒充答案行
            row_tokens = _numeric_literal_tokens(row)
            numeric_hits = min(6, len(row_tokens))
            # 带单位数值个数：单位类非空的 token 数
            unit_numeric_hits = sum(
                1 for token in row_tokens
                if token.get("unit_class")
            )
            # 承载行加分：内容词与带单位数值/编号端
            # 点同行共现即答案承载形态。旧口径行分由
            # 关键词个数主导（中文 n 元组一词多计），
            # 只复述指标词的样板行分高于真正写明数
            # 值的行，摘录预算被样板行占满、数值行被
            # 截掉，精排弱分且模型看不到数值整题拒答
            # （测评 tech-01/09/12/13 stage=ok 零引
            # 用）。关键词贡献封顶四分、承载共现加两
            # 分，数值行先入摘录；只认共现形态，领域
            # 无关，换医学/法律表格同法适用
            bearing_bonus = (
                2.0
                if keyword_hits >= 2
                and (unit_numeric_hits or range_signal)
                else 0.0
            )
            # 所问单位行加分与覆盖标记：行内数值量纲类
            # 与问题明示所问单位相符的不同类数，每类加
            # 两分并登记 unit:类 覆盖标记。旧口径计数行
            # 与泛称行只比关键词个数：泛称行复述全部指
            # 标词行分更高先占摘录行数与预算，写明种数
            # 个数的计数行排在摘录尾部甚至被行数上限截
            # 掉，模型只看到一半结论整题拒答（测评
            # tech-01）；覆盖标记让计数行作为新增子项
            # 覆盖先入选，行分下限豁免口径不变
            asked_unit_hits = {
                str(token.get("unit_class") or "")
                for token in row_tokens
            } & set(asked_units)
            scored_rows.append((
                min(keyword_hits, 4) + 2.0 * entity_hits
                + 0.5 * numeric_hits
                + 2.0 * range_signal
                + 0.5 * min(6, english_hits)
                + bearing_bonus
                + 2.0 * len(asked_unit_hits),
                row_index, row,
                hit_keywords | {
                    f"unit:{unit_class}"
                    for unit_class in asked_unit_hits
                },
            ))
        if scored_rows:
            # 表头预算至多三分之一，剩余给命中行；命中
            # 行按行分降序装入预算、超长行截取关键词
            # 附近片段，最终按原行序拼接保表格可读性。
            # 表头取前两行：首行常是合并标题行、次行才
            # 是列名行（各列所属系列/型号只写在次行），
            # 只摘首行时数据行数值列归属无从判定、模型
            # 不敢引用整题拒答；次行是数据行时一并作表
            # 头上下文呈现、不重复入选。Markdown 分隔行
            # 同随表头走
            header_indexes = {0}
            header = table_rows[0]
            if len(table_rows) > 1:
                # 次行随表头呈现：列名行或分隔行或首个
                # 数据行都在摘录开头，列义不丢不重复
                header = header + "\n" + table_rows[1]
                header_indexes.add(1)
            header = header[:max(200, body_budget // 3)]
            remaining = body_budget - len(header) - 4
            # 行分聚焦：只收行分达到最高行分比例的行且
            # 入选行数封顶，预算有余也不填低分沾边行。
            # 旧口径整表每行沾问法泛词带数值即入选，数
            # 十行填满摘录、承载行按原行序埋在尾部被稀
            # 释（见 EXCERPT_ROW_MIN_SCORE_RATIO）。枚举
            # 问法清单行多，行数上限放宽两倍保条目完整
            top_row_score = max(
                score for score, _index, _row, _hits
                in scored_rows
            )
            row_score_floor = (
                top_row_score * EXCERPT_ROW_MIN_SCORE_RATIO
            )
            max_scored_rows = EXCERPT_MAX_SCORED_ROWS * (
                2 if re.search(
                    r"有哪些|哪些|列出|列举|包括什么|有什么",
                    query or "",
                ) else 1
            )
            chosen: list[tuple[int, str]] = []
            # 覆盖优先选行序：逐轮挑新增关键词覆盖最多
            # 的行（同覆盖比行分）。旧口径纯按行分降序，
            # 同一子项的重复高分行先填满行数与预算，另
            # 一子项的承载行排在后面被预算截掉，模型只
            # 看到一半结论不敢作答整题拒答（测评
            # tech-01/13 均为多子项数值题）；覆盖优先保
            # 证各子项行先各入选一行，重复行随后补位。
            # 只认关键词覆盖形态，领域无关
            # 有序行表保留命中关键词集：入选阶段据此判
            # 定本行是否带来新增子项覆盖（见下方行分
            # 下限豁免），只留行分与行文会丢覆盖信息
            ordered_rows: list[
                tuple[float, int, str, frozenset]
            ] = []
            # 已覆盖关键词集合，逐轮贪心更新
            covered_keywords: set[str] = set()
            # 待选行表，选一行移一行直至排完
            pending_rows = list(scored_rows)
            while pending_rows:
                # 本轮最佳行：新增覆盖最多、行分最高、
                # 行序最前者优先，口径确定可复现
                best_row = max(
                    pending_rows,
                    key=lambda item: (
                        len(item[3] - covered_keywords),
                        item[0], -item[1],
                    ),
                )
                pending_rows.remove(best_row)
                covered_keywords.update(best_row[3])
                ordered_rows.append(best_row)
            # 已入选行覆盖的关键词集合：行分下限豁免
            # 判定用，与上方排序阶段的覆盖集合分开计
            chosen_keywords: set[str] = set()
            for (
                row_score, row_index, row, row_keywords
            ) in ordered_rows:
                if remaining <= 80:
                    break
                if row_index in header_indexes:
                    continue
                # 行分下限只挡冗余低分行：带来新增关键
                # 词覆盖的行是另一子项的承载行（如第一
                # 子项行关键词密集行分极高、第二子项行
                # 只写二字指标名加计数数值行分偏低），
                # 旧口径一律按最高行分比例过滤，第二子
                # 项行被下限砍掉、模型只看到一半结论整
                # 题拒答。新增覆盖行豁免下限先入选，覆
                # 盖不再增长的低分沾边行仍被下限挡住，
                # 摘录聚焦口径不变。只认覆盖形态，领域
                # 无关，换医学/法律表格同法适用
                adds_coverage = bool(
                    row_keywords - chosen_keywords
                )
                if (
                    row_score < row_score_floor
                    and not adds_coverage
                ):
                    continue
                if len(chosen) >= max_scored_rows:
                    break
                # 本行入选即登记其关键词覆盖，后续同子
                # 项低分行不再凭新增覆盖豁免行分下限
                chosen_keywords.update(row_keywords)
                if len(row) <= remaining:
                    chosen.append((row_index, row))
                    remaining -= len(row) + 4
                else:
                    # 超长行：取首个关键词命中点附近片段，
                    # 预算内保住所问行核心而非整行丢弃
                    lowered_row = row.lower() \
                        .replace("～", "~").replace("〜", "~")
                    hit_at = min(
                        (
                            lowered_row.find(keyword)
                            for keyword in keywords
                            if keyword in lowered_row
                        ),
                        default=0,
                    )
                    start = max(0, hit_at - remaining // 3)
                    chosen.append((
                        row_index,
                        row[start:start + remaining],
                    ))
                    remaining = 0
            # 相邻行补齐：命中数值行的上一行常是型号/
            # 指标标签行、下一行是同组规格行，只摘命中
            # 行精排与模型都判不清数值归属。预算有余时
            # 按距离补前后各一行，超预算不补防膨胀
            # 已呈现行集合含表头行，相邻补齐不重复摘录
            chosen_indexes = (
                {index for index, _row in chosen}
                | header_indexes
            )
            for row_index in sorted(
                index for index, _row in chosen
            ):
                for neighbor_index in (
                    row_index - 1, row_index + 1,
                ):
                    if (
                        neighbor_index <= 0
                        or neighbor_index >= len(table_rows)
                        or neighbor_index in chosen_indexes
                        or _is_table_separator_row(
                            table_rows[neighbor_index]
                        )
                    ):
                        continue
                    neighbor_row = table_rows[neighbor_index]
                    if len(neighbor_row) + 4 > remaining:
                        continue
                    chosen.append((neighbor_index, neighbor_row))
                    chosen_indexes.add(neighbor_index)
                    remaining -= len(neighbor_row) + 4
            excerpt = header + " … " + " … ".join(
                row for _index, row in sorted(chosen)
            )
            return (prefix + excerpt[:body_budget])[:max_chars]
    # 聚焦模式无命中行且原文未超上限：原样返回整表，
    # 不用窗口摘录截断本可完整呈现的证据
    if focus_table and len(text) <= max_chars:
        return (prefix + text)[:max_chars]
    # 收集全部关键词命中点，按窗口密度选摘录：旧口径
    # 按关键词顺序取前四个窗口，长表前部通用词窗口占
    # 满预算、深处数值规格行被截掉精排判不相关。窗口
    # 分 = 窗口内不同关键词数加数值 token 数折算（规
    # 格行数值密集、字段行专名与字段词共现），密度高
    # 者优先且窗口不重叠，最终按原文顺序拼接保可读性
    hit_points: list[int] = []
    for keyword in keywords:
        start = lowered.find(keyword)
        # 每词至多记二十个命中点，防高频词计算失控
        for _ in range(20):
            if start < 0:
                break
            hit_points.append(start)
            start = lowered.find(keyword, start + len(keyword))
    # 窗口候选表：(窗口分, 命中点位置, 命中关键词
    # 集)，窗口文本在预算分配后按份额截取，评分仍看
    # 命中点前后 200 字；关键词集供覆盖优先选窗，多
    # 子项各子项窗口先入选、同子项重复窗口不占名额
    window_candidates: list[tuple[float, int, frozenset]] = []
    seen_starts: set[int] = set()
    for point in hit_points:
        window_start = max(0, point - 200)
        if window_start in seen_starts:
            continue
        seen_starts.add(window_start)
        window_text = text[window_start:point + 200]
        lowered_window = window_text.lower() \
            .replace("～", "~").replace("〜", "~")
        # 不同关键词命中集合：专名与指标共现的窗口优
        # 先，集合本身供覆盖优先选窗（见下方）
        hit_keywords = frozenset(
            keyword for keyword in keywords
            if keyword in lowered_window
        )
        keyword_hits = len(hit_keywords)
        # 数值密度：带单位数值越多越像规格/金额行，
        # 封顶六个防纯数字表挤掉专名窗口；token 表
        # 同时供所问单位命中判定
        window_tokens = _numeric_literal_tokens(window_text)
        numeric_hits = min(6, len(window_tokens))
        # 所问单位窗口命中：量纲类与问题明示所问单位
        # 相符的不同类数，计数窗口优先于泛称窗口，
        # 口径与表格行所问单位加分一致
        asked_unit_hits = {
            str(token.get("unit_class") or "")
            for token in window_tokens
        } & set(asked_units)
        # 编号端点与英文专名密度：编号范围/清单窗口
        # 与规格窗口同理优先，防深处端点/清单段被通
        # 用词窗口挤出摘录
        range_count, endpoint_groups = (
            _identifier_endpoint_signal(window_text)
        )
        english_hits = (
            len(_english_proper_names(window_text))
            if re.search(r"有哪些|哪些|列出|列举", query or "")
            else 0
        )
        # 窗口分同表格行口径：关键词贡献封顶、内容
        # 词与数值/编号端点共现的承载窗口加分，防
        # 只复述指标词的样板窗口占满四个摘录名额、
        # 深处数值窗口被挤出（见表格行承载加分）
        window_candidates.append((
            min(keyword_hits, 4) + 0.5 * numeric_hits
            + 2.0 * (range_count + endpoint_groups)
            + 0.5 * min(6, english_hits)
            + 2.0 * len(asked_unit_hits)
            + (
                2.0
                if keyword_hits >= 2
                and (numeric_hits or range_count
                     or endpoint_groups)
                else 0.0
            ),
            point,
            hit_keywords | {
                f"unit:{unit_class}"
                for unit_class in asked_unit_hits
            },
        ))
    if not window_candidates:
        # 无命中窗口退回前段，标题章节前缀保主题信息
        return (prefix + text[:body_budget])[:max_chars]
    # 覆盖优先选至多四个不重叠窗口（命中点差超过
    # 200 字才算不重叠），再按原文顺序排列。旧口径
    # 纯按窗口分降序，同一子项的重复高分窗口先占满
    # 四个名额，另一子项的数值窗口被挤出摘录，模型
    # 只看到一半结论整题拒答（测评 tech-01/13 多子
    # 项形态）；逐轮挑新增关键词覆盖最多的窗口，各
    # 子项先各入选一个，重复窗口随后补位。只认关键
    # 词覆盖形态，不硬编码主题，领域无关
    selected: list[tuple[float, int, frozenset]] = []
    # 已覆盖关键词集合，逐轮贪心更新
    covered_keywords: set[str] = set()
    # 待选窗口表，选一个移一个直至名额满或排完
    pending_windows = list(window_candidates)
    while pending_windows and len(selected) < 4:
        # 本轮最佳窗口：新增覆盖最多、窗口分最高者
        best_window = max(
            pending_windows,
            key=lambda item: (
                len(item[2] - covered_keywords), item[0],
            ),
        )
        pending_windows.remove(best_window)
        # 与已选窗口重叠者丢弃不占名额，继续下一轮
        if any(
            abs(best_window[1] - chosen[1]) <= 200
            for chosen in selected
        ):
            continue
        covered_keywords.update(best_window[2])
        selected.append(best_window)
    # 预算预先分配：前段至多占五分之一（保开头主题），
    # 剩余均分给每个选中窗口并以命中点为中心截取。
    # 旧口径前段 300 字加四个 400 字窗口拼完再整体截
    # 断到预算，深处窗口排在尾部被整段截掉，精排看不
    # 到所问行判弱分；预分配保证每个选中窗口都出现
    head_budget = min(200, body_budget // 5)
    window_budget = max(
        80,
        (body_budget - head_budget - 4 * len(selected))
        // max(1, len(selected)),
    )
    windows = []
    for _score, point, _hits in sorted(
        selected, key=lambda item: item[1]
    ):
        start = max(0, point - window_budget // 3)
        windows.append(text[start:start + window_budget])
    excerpt = text[:head_budget] + " … " + " … ".join(windows)
    return (prefix + excerpt[:body_budget])[:max_chars]



def _bearing_evidence_clauses(
    # 证据原文列表，单条摘录场景传单元素列表
    texts: list[str],
    # 用户问题原文，子问与内容词自动抽取
    query: str,
) -> list[tuple[int, str, int]]:
    """按子问抽取证据中逐字承载行，领域无关。

    入参：texts 证据原文列表、query 问题。返回值：
    (片段下标, 承载行文, 子问下标) 列表，按子问顺序，
    同一子问可多行覆盖不同问题实体。机制：问题按问
    号/分号拆子问（无内容词的尾随子问并入前一子问，
    如「多少种、多少个」的个数子问），单句内并列指
    标再按和/与/及/顿号拆子项，逐子问在证据行/句/
    相邻行对与表头上下文行中
    对中找内容词与数值同行共现的承载行，所问单位
    （多少种/多少个一类）命中加权、短行密度优先，
    只复述指标词的泛称行与只带无关数值的样板行不
    入选。旧口径摘录按关键词个数选行再按原行序呈现，
    泛称行填满摘录、承载行埋在尾部，八条证据叠加
    后模型看不到或不敢引用整题拒答（测评 tech-01
    hitCount 已收敛八条仍拒答）；承载行抽取供摘录置
    顶与多子项挽救共用，行文逐字来自证据（只剥
    HTML 标签与表格竖线），不生成新数值与结论。只
    认问法、共现与量纲形态，不硬编码型号/数值/主
    题，换工业/医学/法律资料同法适用。
    """
    # 子问切分：问号/分号/换行分段，无内容词段并入
    # 前段（尾随的多少个一类只带所问单位不带指标词）
    segments = [
        segment.strip()
        for segment in re.split(r"[？?；;\n]", query or "")
        if segment.strip()
    ]
    if not segments:
        return []
    # 问题实体压紧串表：完整型号与省略展开型号，供承
    # 载行实体覆盖判定（见下方选行）。旧口径选行完全
    # 不看问题实体：多型号并列问时别家型号行、表头加
    # 首个数据行都可能被选作承载行置顶/挽救，真正所
    # 问型号行反被埋没，模型看不到列归属整题拒答
    question_entities = [
        compact
        for compact, _series, _raw in _literal_query_parts(
            query or ""
        )[0]
        if len(compact) >= 3
    ]

    def _segment_terms(
        # 问题分段原文，整段或并列子项片段
        part: str,
    ) -> set[str]:
        """抽分段内容词集。入参分段，出参内容词集。

        内容词剔问法泛词与系列一类不区分行归属的词，
        与整段口径一致；并列子项片段只含单个指标词时
        返回单元素集，供单指标行门槛判定。
        """
        # 本段内容词元表，强实体已遮蔽不重复计权
        _part_entities, part_terms, _part_numeric = (
            _literal_query_parts(part)
        )
        return {
            term for term in part_terms
            if len(term) >= 2 and term not in _SPEC_ASK_TERMS
        }

    # 子问表：(内容词集, 所问单位类集)，内容词剔问法
    # 泛词与系列一类不区分行归属的词
    sub_questions: list[tuple[set[str], frozenset]] = []
    for segment in segments:
        terms = _segment_terms(segment)
        asked_units = _asked_unit_classes(segment)
        if not terms and sub_questions:
            # 无内容词尾随子问：所问单位并入前一子问，
            # 计数行靠单位命中区分、不单独成子问
            prev_terms, prev_units = sub_questions[-1]
            sub_questions[-1] = (
                prev_terms, prev_units | asked_units,
            )
            continue
        if not terms:
            continue
        # 单句并列指标拆子项：宽度和重量、温度与压力
        # 一类并列问法写在同一句时，旧口径整句只作一
        # 个子问且要求一行同时命中两指标词，指标逐行
        # 呈现的规格表（宽度行、重量行各一行）永不入
        # 选，摘录无承载行置顶、多子项挽救又因只有一个
        # 子问直接返回空，stage=ok、hitCount 8 仍波动
        # 整题拒答零引用（测评 tech-07 三型号宽度重量）。
        # 按并列连接词拆分后至少两段各有内容词才拆：
        # 型号并列段无内容词自动落选，多少种/多少个一
        # 类无指标词段同样不拆、原口径不变。只认并列
        # 问法形态，不硬编码指标名，换领域同法适用
        parallel_parts = [
            part.strip()
            for part in re.split(r"以及|和|与|及|、", segment)
            if part.strip()
        ]
        parallel_subs = [
            (_segment_terms(part), _asked_unit_classes(part))
            for part in parallel_parts
        ]
        parallel_subs = [
            item for item in parallel_subs if item[0]
        ]
        if len(parallel_subs) >= 2:
            sub_questions.extend(parallel_subs)
        else:
            sub_questions.append((terms, asked_units))
    if not sub_questions:
        return []

    def _clean_clause(
        # 原始行文，可能含 HTML 标签或表格竖线
        raw: str,
    ) -> str:
        """剥标签竖线得可读行文。入参行文，出参净行文。"""
        # 单元格界转空格保列义分隔，其余标签直接剥除
        # 使上标单位与数值重新相邻（μ<sup>s</sup>）
        text = re.sub(r"</t[dh]\s*>", " ", raw, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        text = text.replace("|", " ")
        return re.sub(r"\s+", " ", text).strip(" -—")

    # 候选行表：(片段下标, 行文)，HTML 行、文本行、
    # 句与相邻短行对都作候选，标签与数值拆行时靠
    # 相邻行对共现；同片段内行文去重防重复计分
    candidates: list[tuple[int, str]] = []
    for text_index, text in enumerate(texts):
        # 本片段原始行：HTML 表行优先，其余按换行切分
        html_rows = re.findall(
            r"<tr\b.*?</tr>", text or "",
            flags=re.I | re.S,
        )
        raw_lines = html_rows if len(html_rows) >= 2 else (
            (text or "").splitlines()
        )
        # 净行表：剥标签后非空行，超长行再按句切分，
        # 整段散文不整段作候选稀释承载行密度
        clean_lines: list[str] = []
        for raw_line in raw_lines:
            cleaned = _clean_clause(raw_line)
            if not cleaned:
                continue
            if len(cleaned) > 260:
                clean_lines.extend(
                    part.strip()
                    for part in re.split(r"[。；;]", cleaned)
                    if part.strip()
                )
            else:
                clean_lines.append(cleaned)
        # 表头上下文行：含至少两个问题实体（型号列名
        # 行）或覆盖至少两个子问内容词（指标列名行）
        # 的首个短行。转置规格表指标只在表头、数据行
        # 只有型号与裸数值，深处数据行与表头不相邻，
        # 旧口径相邻行对只拼到表头加首个数据行，其余
        # 所问型号行永不入选；指标行表同理，型号表头
        # 与深处指标行不相邻时承载行无列归属。表头加
        # 逐数据行作候选，列义与数值同行呈现。只认实
        # 体/内容词覆盖形态，不硬编码表头名，领域无关
        header_line = ""
        for line in clean_lines[:80]:
            if len(line) > 120:
                continue
            compact_line = _compact_entity(line)
            entity_count = sum(
                1 for compact in question_entities
                if compact in compact_line
            )
            covered_subs = sum(
                1 for sub_terms, _units in sub_questions
                if any(
                    term in line.lower() for term in sub_terms
                )
            )
            if entity_count >= 2 or covered_subs >= 2:
                header_line = line
                break
        # 候选收集：单行、相邻短行对与表头上下文行，
        # 去重保序；表头候选封顶八十行防长表计算失控
        seen_clauses: set[str] = set()
        clause_texts = list(clean_lines) + [
            clean_lines[index] + " " + clean_lines[index + 1]
            for index in range(len(clean_lines) - 1)
            if len(clean_lines[index]) <= 80
            and len(clean_lines[index + 1]) <= 80
        ] + (
            [
                header_line + " " + line
                for line in clean_lines[:80]
                if line != header_line and len(line) <= 120
            ]
            if header_line else []
        )
        for clause in clause_texts:
            if clause and clause not in seen_clauses:
                seen_clauses.add(clause)
                candidates.append((text_index, clause))
    # 逐子问选承载行：内容词加权覆盖、所问单位命中、
    # 问题实体覆盖与数值形态共同计分，短行密度作
    # tie-break；同一子问按实体覆盖贪心多选，所问多
    # 型号各一行时逐型号行都入选、不只留首个型号行
    selected: list[tuple[int, str, int]] = []
    selected_clauses: set[str] = set()
    for sub_index, (terms, asked_units) in enumerate(
        sub_questions
    ):
        # 本子问内容词总权重与入选门槛：并列拆出的单
        # 指标子项只有一个二字指标词，指标行命中该词
        # 加数值即实质承载，门槛随子项总权重收至一分；
        # 多词子项仍须两分，泛称行只沾一个短词不冒充
        terms_weight = sum(
            2.0 if len(term) >= 3 else 1.0 for term in terms
        )
        required_weight = min(2.0, terms_weight)
        # 本子问候选表：(分数, 片段下标, 行文, 实体集)
        scored: list[tuple[float, int, str, frozenset]] = []
        for text_index, clause in candidates:
            lowered = clause.lower()
            # 内容词覆盖权重：长词更专、权重更高，达到
            # 本子问门槛才算实质命中指标（见上）
            # 维度记法匹配：外形尺寸行常只写宽×高×深
            # 一类单字维度序列、不写宽度全称，旧口径宽
            # 度子项在该行零命中，承载行不置顶不挽救、
            # 模型面对尺寸三元组不敢拆宽度整题拒答。
            # 二字维度词（以度结尾）首字出现在乘号分
            # 隔的维度序列中即算命中该指标；只认维度记
            # 法形态，不硬编码具体指标表，领域无关
            matched = [
                term for term in terms
                if term in lowered or (
                    len(term) == 2 and term[1] == "度"
                    and re.search(
                        # 中文单字维度或英文维度字母（宽
                        # W/高 H/深 D/长 L/厚 T 通用记法）
                        # 出现在乘号分隔序列中
                        r"(?:"
                        + re.escape(term[0])
                        + r"|"
                        + {
                            "宽": "w", "高": "h", "深": "d",
                            "长": "l", "厚": "t",
                        }.get(term[0], term[0])
                        + r")\s*[×xX*]",
                        lowered,
                    )
                )
            ]
            term_weight = sum(
                2.0 if len(term) >= 3 else 1.0
                for term in matched
            )
            if term_weight < required_weight:
                continue
            # 数值形态：带单位/计数数值 token 或裸小数，
            # 无数值行只是复述指标词的泛称行不入选
            tokens = _numeric_literal_tokens(clause)
            if not tokens and not re.search(
                r"(?<![\d.])\d+\.\d+(?![\d])", clause
            ):
                continue
            # 所问单位命中类数：写明种数个数一类计数行
            # 优先于只带其它单位数值的泛称行
            asked_hits = len({
                str(token.get("unit_class") or "")
                for token in tokens
            } & set(asked_units))
            # 本行命中的问题实体集：压紧串包含判定与
            # 校验作用域同口径，省略展开型号同样命中
            compact_clause = _compact_entity(clause)
            entity_hits = frozenset(
                compact for compact in question_entities
                if compact in compact_clause
            )
            # 行分：覆盖权重封顶防 n 元组刷分，所问单
            # 位每类加三分，问题实体每个加一点五分（所
            # 问型号行优先于别家同指标行，表头上下文行
            # 含全部型号列名分最高保列归属），长度惩罚
            # 认短行密度（规格行短而密、样板行长而泛）
            score = (
                min(6.0, term_weight)
                + 3.0 * asked_hits
                + 1.5 * min(4, len(entity_hits))
                - min(2.0, len(clause) / 160.0)
            )
            scored.append(
                (score, text_index, clause, entity_hits)
            )
        if not scored:
            continue
        # 实体覆盖贪心多选：先选最高分行，再逐轮选带
        # 来新问题实体覆盖的最高分行，至多覆盖全部实
        # 体且封顶六行。旧口径每子问只选一行：转置表
        # 三型号各一行时只留一行、其余型号数值不进摘
        # 录置顶与挽救，模型只看到一个型号不敢整题作
        # 答；指标行表一行含全部型号列名时首选即覆盖
        # 全部实体、不多选。无实体问题只选最高分一行，
        # 原口径不变。只认实体覆盖形态，领域无关
        scored.sort(key=lambda item: -item[0])
        picked: list[tuple[float, int, str, frozenset]] = [
            scored[0]
        ]
        covered_entities = set(scored[0][3])
        while (
            question_entities
            and len(picked) < 6
            and len(covered_entities) < len(question_entities)
        ):
            # 下一覆盖行：带来新实体且分数最高者
            next_pick = next(
                (
                    item for item in scored
                    if item not in picked
                    and item[3] - covered_entities
                ),
                None,
            )
            if next_pick is None:
                break
            picked.append(next_pick)
            covered_entities.update(next_pick[3])
        for _score, text_index, clause, _hits in picked:
            # 超长行截取数值附近窗口保承载核心，指标
            # 词不在窗口内时以最长命中词作行首标签保
            # 归属可读
            if len(clause) > 260:
                numeric_at = re.search(r"\d", clause)
                start = max(
                    0,
                    (numeric_at.start() if numeric_at else 0)
                    - 80,
                )
                window = clause[start:start + 260]
                longest_term = max(
                    (term for term in terms if term in clause),
                    key=len, default="",
                )
                clause = (
                    window if longest_term in window
                    else f"{longest_term} {window}"
                )
            # 同一行同时承载多个子问时逐子问登记：摘要
            # 句一行写全速度与种数个数是常态，只登记一
            # 次会让多子问覆盖计数不足、挽救误判单子项
            # 返回空；呈现层（摘录置顶/挽救组装）按行
            # 文去重不重复
            selected_clauses.add(clause)
            selected.append((text_index, clause, sub_index))
    return selected


def evidence_excerpt_text(
    # 证据原文，可能为超长整表
    text: str,
    # 用户问题原文，摘录按问题关键词定位行/窗口
    query: str = "",
    # 送模型的最大字符数
    max_chars: int = 4000,
) -> str:
    """组装进模型上下文的证据摘录，超长按问题摘行。

    入参：text 证据原文、query 问题、max_chars 上限。
    返回值：不超上限的摘录文本。旧口径证据只截头部
    4000 字，整表深处规格行（型号表后段行、驱动电
    源行）被截掉，模型看不到所问行只能拒答或串行；
    校验池却含全文，完整性缺口重答也补不回。摘录复
    用精排摘录口径：表格取表头加关键词命中行、非表
    格取命中窗口，预算放大到上下文口径；短证据原样
    返回。摘录是原文子集，数值校验仍按全文证据池，
    不引入新数字。只认表格/关键词形态，领域无关。
    数值/编号型问题下超过精排摘录预算的整表即使未
    超上下文上限也聚焦摘行：整表数千字、承载行埋在
    数十行沾边行之后，再叠加十余条证据，小模型看不
    到数值整题拒答（测评 tech-01/09/12/13）；枚举问
    法清单条目多不聚焦，短表与非表格原样返回。
    """
    # 空证据原样返回
    if not text:
        return ""
    # 承载型问法判定：数值/编号/规格类问题才聚焦，
    # 纯枚举问法清单条目多不聚焦保条目完整。混合枚
    # 举（含数值子问，如「支持哪些传输速度？最多连
    # 接多少站？」）同样聚焦：旧口径见「哪些」整题
    # 不聚焦，每条证据整表四千字进上下文、十余条叠
    # 加稀释承载行整题拒答（测评 tech-14 hitCount
    # 18 零引用）；聚焦摘录行数上限仍按枚举放宽两
    # 倍（见 rerank_document_text），清单条目不因
    # 聚焦被砍。问法形态是确定性状态，不判断资料主
    # 题，领域无关
    bearing_ask = bool(
        _NUMERIC_ASK_PATTERN.search(query or "")
    ) and _enumeration_ask_kind(query) != "pure"
    # 表格聚焦判定：承载型问法且表格行数达到密集整
    # 表下限即聚焦摘行，不再只认整表超过精排摘录预
    # 算。旧口径八至三十行的短密表（整表一千字上下）
    # 原样进上下文、八条证据叠加数十行沾边行，承载
    # 行被稀释整题拒答零引用（测评 tech-01/13
    # hitCount 已收敛八条仍拒答）；短表行数不足下限
    # 原样呈现，摘录预算收至聚焦上限防单条占满上下文
    focus_table = bool(
        bearing_ask
        and len(_table_rows(text))
        >= EVIDENCE_TABLE_FOCUS_MIN_ROWS
    )
    # 基础摘录：短证据原样、长纯文本窗口摘录、超长
    # 或聚焦整表按行摘录，口径与旧版一致先算出再置顶
    if len(text) <= max_chars and not focus_table:
        # 纯文本长证据同样聚焦：非表格形态（解析产物
        # 逐行文本）超过聚焦预算时按关键词窗口摘录，
        # 旧口径四千字以内整段进上下文与短密表同理稀
        # 释承载行；窗口覆盖优先保多子项各段入选
        if (
            bearing_ask
            and len(text) > EVIDENCE_FOCUS_EXCERPT_MAX_CHARS
        ):
            excerpt = rerank_document_text(
                text,
                max_chars=min(
                    max_chars, EVIDENCE_FOCUS_EXCERPT_MAX_CHARS
                ),
                query=query,
            )
        else:
            excerpt = text
    else:
        # 超长或聚焦证据按问题摘录，标题章节由调用方
        # 拼接；聚焦摘录预算收至上限，超长非聚焦证据
        # 仍用调用方上限不改变原口径
        excerpt = rerank_document_text(
            text,
            max_chars=(
                min(max_chars, EVIDENCE_FOCUS_EXCERPT_MAX_CHARS)
                if focus_table else max_chars
            ),
            query=query,
            focus_table=focus_table,
        )
    # 承载行置顶：数值型问题且证据够长时，逐子问承载
    # 行逐字抽取后置于摘录开头。旧口径摘录按原行序呈
    # 现，泛称行在前、承载行埋在摘录尾部，再叠加八条
    # 证据小模型看不到或不敢引用整题拒答（测评
    # tech-01 hitCount 8、neighborCount 2 多轮仍零引
    # 用）；置顶只换呈现顺序与显著性，总长度不超基础
    # 摘录与上限的较小者（正文尾部让位），不新增数值
    # 与结论，引用仍按元素挂出处。短证据整段可见不置
    # 顶，纯枚举不聚焦口径不变。只认共现形态，领域无关
    if bearing_ask and len(text) > 800:
        bearing_clauses = _bearing_evidence_clauses(
            [text], query
        )
        # 置顶行文去重保序：同一行承载多子问只置顶一次
        head = "；".join(dict.fromkeys(
            clause for _index, clause, _sub in bearing_clauses
        ))
        if head and head not in excerpt[:len(head) + 50]:
            # 总长封顶：不超上限、不超基础摘录长度，置
            # 顶行完整保留、正文尾部截断让位
            total_cap = min(max_chars, len(excerpt))
            if len(head) + 1 < total_cap:
                # 正文预算保留首尾两段：表头列名在摘录
                # 开头、深处承载行常在摘录尾部，只截尾
                # 会把尾部数值行整段丢掉（纯文本双数值
                # 行在摘录末尾时次行被置顶挤出）；首段
                # 保表头、尾段保深行，中间样板行让位
                body_budget = total_cap - len(head) - 1
                if len(excerpt) <= body_budget:
                    excerpt = head + "\n" + excerpt
                else:
                    tail_budget = body_budget // 3
                    head_budget = body_budget - tail_budget - 3
                    excerpt = (
                        head + "\n"
                        + excerpt[:head_budget]
                        + " … "
                        + excerpt[len(excerpt) - tail_budget:]
                    )
            elif len(head) <= max_chars:
                excerpt = head
    return excerpt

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
                        # 标题与章节随正文送精排，模板化资料
                        # 靠标题区分是哪一份，见函数注释
                        rerank_document_text(
                            item["text"], query=query,
                            title=item.get("title") or "",
                            section_path=item.get("sectionPath") or "",
                        )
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
    # 跨批相关性分同口径，合并后统一降序；再加字面
    # 命中加成（上限 0.15、封顶 1.0，原分留
    # rerankScore），型号行弱精排分不被判弱证据，
    # 加成后重排供证据门槛逐条过滤
    ranked.sort(key=lambda item: item["score"], reverse=True)
    ranked = apply_literal_rerank_bonus(ranked, query)
    return ranked, True


def _prioritize_neighbor_candidates(
    # 邻居候选字典列表，含 documentId/sortOrder/content
    neighbors: list[dict],
    # 证据门槛通过的命中列表，距离判定基准
    hits: list[dict],
    # 用户问题原文，承载分判定用
    query: str,
    # 可补入的邻居条数上限，防上下文膨胀
    cap: int,
) -> list[dict]:
    """邻居候选优先入选：距离近、承载确证者先补。

    入参：neighbors 邻居候选、hits 原命中、query 问题、
    cap 条数上限。返回值：入选邻居列表，按资料标识与
    资料内顺序呈现（表格行序可读）。距离一邻居无条件
    可补（表头/数值行紧邻命中）；距离二只收表格元素、
    承载确证或含编号端点/带单位数值的邻居，普通散文
    段不因半径放大整段进上下文。入选优先序：承载确
    证、承载分、距离近、原顺序，封顶 cap 条防膨胀。
    只认元素类型与承载形态，领域无关。
    """
    if cap <= 0 or not neighbors or not hits:
        return []
    # 原命中坐标：资料标识到顺序号集合，距离判定用
    hit_orders: dict[str, list[int]] = {}
    for hit in hits:
        hit_orders.setdefault(
            str(hit.get("documentId") or ""), []
        ).append(int(hit.get("sortOrder") or 0))
    # 可入选邻居表：(优先序元组, 邻居字典)
    eligible: list[tuple[tuple, dict]] = []
    for neighbor in neighbors:
        # 与最近原命中的距离，同资料才计
        orders = hit_orders.get(
            str(neighbor.get("documentId") or ""), []
        )
        if not orders:
            continue
        distance = min(
            abs(int(neighbor.get("sortOrder") or 0) - order)
            for order in orders
        )
        if distance == 0 or distance > NEIGHBOR_RADIUS:
            continue
        # 承载明细：邻居内容与问题内容词/数值共现判定
        bearing = _spec_bearing_details(query, neighbor)
        neighbor = dict(neighbor)
        neighbor["bearingScore"] = bearing["score"]
        neighbor["specConfirmed"] = bool(bearing["confirmed"])
        # 距离二收紧：表格/图片元素、承载确证、编号
        # 端点或带单位数值行才补，散文邻居不放大半径
        if distance >= 2 and not (
            neighbor.get("elementType") in ("table", "image")
            or bearing["confirmed"]
            or bearing["rangeCount"]
            or bearing["unitNumeric"]
            or "|" in str(neighbor.get("content") or "")
        ):
            continue
        eligible.append((
            (
                1 if bearing["confirmed"] else 0,
                float(bearing["score"]),
                -distance,
            ),
            neighbor,
        ))
    # 按优先序取封顶条数，再按资料内顺序呈现保行序
    eligible.sort(key=lambda item: item[0], reverse=True)
    selected = [item[1] for item in eligible[:cap]]
    selected.sort(
        key=lambda item: (
            str(item.get("documentId") or ""),
            int(item.get("sortOrder") or 0),
        )
    )
    return selected


def _order_hits_with_neighbors(
    # 证据门槛通过的命中列表，承载段在前
    hits: list[dict],
    # 优先入选的邻居列表，含 documentId/sortOrder
    neighbors: list[dict],
) -> list[dict]:
    """邻居紧跟同资料最近命中呈现，领域无关。

    入参：hits 门槛命中、neighbors 入选邻居。返回值：
    命中与邻居合并列表，每条邻居插入同资料距离最近
    的命中之后、同命中下按资料内顺序排列；无同资料
    命中的邻居追加末尾不丢弃。旧口径邻居整段追加在
    全部命中之后：表头/数值行与命中拆成相邻元素时，
    真正写明数值的邻居排到第十余条、引用编号靠后，
    前面十余条样板证据先占模型注意力，数值邻居被
    稀释整题拒答零引用（测评 tech-01/09/12/13
    hitCount 十余条）。邻居的语义本就是补齐其命中
    的表头/数值行，紧跟呈现与引用编号都与资料内
    结构一致。只认资料标识与顺序号，不看主题。
    """
    # 无邻居原样返回命中，不改既有顺序口径
    if not neighbors:
        return list(hits)
    # 每条命中后待插入邻居表，下标与 hits 对齐
    attached: list[list[dict]] = [[] for _hit in hits]
    # 无同资料命中的邻居表，末尾追加保不丢证据
    unattached: list[dict] = []
    for neighbor in neighbors:
        # 邻居所属资料标识，空标识不与任何命中配对
        neighbor_document = str(
            neighbor.get("documentId") or ""
        )
        # 最近命中下标与距离，未找到时下标为负一
        best_index = -1
        best_distance: int | None = None
        for index, hit in enumerate(hits):
            # 只配同资料命中，异资料邻居不串位呈现
            if not neighbor_document or str(
                hit.get("documentId") or ""
            ) != neighbor_document:
                continue
            # 与该命中的资料内顺序距离
            distance = abs(
                int(neighbor.get("sortOrder") or 0)
                - int(hit.get("sortOrder") or 0)
            )
            if best_distance is None or distance < best_distance:
                best_index = index
                best_distance = distance
        # 配到命中则挂其后，否则进末尾追加表
        if best_index < 0:
            unattached.append(neighbor)
        else:
            attached[best_index].append(neighbor)
    # 合并呈现：命中后紧跟其邻居（资料内顺序），
    # 无配对邻居最后追加
    ordered: list[dict] = []
    for index, hit in enumerate(hits):
        ordered.append(hit)
        ordered.extend(sorted(
            attached[index],
            key=lambda item: int(item.get("sortOrder") or 0),
        ))
    ordered.extend(unattached)
    return ordered


def _covered_bearing_terms(
    # 命中字典，含 title/sectionPath/content/summary
    hit: dict,
    # 覆盖词集：问题内容词与强实体原文小写形态
    coverage_terms: set[str],
    # 问题明示所问单位量纲类集合，见 _asked_unit_classes
    asked_units: frozenset,
) -> set[str]:
    """算命中真正承载覆盖的问题词集，领域无关。

    入参：hit 命中、coverage_terms 覆盖词集、
    asked_units 所问单位类集。返回值：已覆盖词集，
    所问单位以 unit:量纲类 标记计入。机制：内容词
    只有与数值（带单位/裸数值/编号端点）在同一局
    部窗口（单行/单句及相邻两三行，或表头加数据
    行）共现才算覆盖该子项；只在标题或整表远处行
    复述指标词不算覆盖。旧口径按标题加全文子串计
    覆盖：泛称表全文含全部指标词即被判覆盖全部子
    项，贪心首选泛称段后真正写明种数个数的计数段
    因无新增覆盖落入剩余档、被同资料样板与邻居填
    满八条裁掉，模型只看到一半结论整题拒答（测评
    tech-01 hitCount 8、neighborCount 2 零引用）。
    强实体原文仍按标题/正文确证计覆盖（归属信号，
    不要求与数值同行）；所问单位只有正文数值量纲
    类相符才算覆盖，泛称段带其它单位数值不冒充计
    数子项。只认共现与量纲形态，不硬编码型号/指
    标/数值，换领域同法适用。
    """
    # 已覆盖词集：实体归属与局部共现覆盖合并
    covered: set[str] = set()
    # 全文小写：强实体原文覆盖判定用，标题确证即可
    haystack = " ".join(
        str(hit.get(field) or "")
        for field in (
            "title", "sectionPath", "content", "summary",
        )
    ).lower()
    # 实体词（字母数字形态）与中文内容词分开：实体
    # 只证归属、中文指标词须与数值局部共现才算覆盖
    entity_terms = {
        term for term in coverage_terms if term.isascii()
    }
    content_terms = coverage_terms - entity_terms
    covered.update(
        term for term in entity_terms if term in haystack
    )
    # 正文局部窗口：章节作首子句（指标全称常只在章
    # 节名），HTML 行界转行界并剥标签与 Markdown
    # 行同口径，逐句逐行加相邻两三行拼接
    body = "\n".join(
        str(hit.get(field) or "")
        for field in ("sectionPath", "content", "summary")
    )
    clause_body = re.sub(r"</tr\s*>", "\n", body, flags=re.I)
    clause_body = re.sub(r"<[^>]+>", " ", clause_body)
    clauses = [
        clause.strip()
        for clause in re.split(r"[。；;\n]", clause_body)
        if clause.strip()
    ]
    windows: list[str] = []
    for index in range(len(clauses)):
        for size in (1, 2, 3):
            if index + size <= len(clauses):
                windows.append(
                    " ".join(clauses[index:index + size])
                )
    # 表格表头窗口：指标词与单位只写在表头、深处数
    # 据行只有裸数值时，表头加逐数据行拼窗口核对，
    # 与 _spec_bearing_details 表格窗口同一口径
    table_rows = _table_rows(body)
    if len(table_rows) >= 2:
        # 表头上下文取前两行剥标签形态，列义不丢
        header_context = re.sub(
            r"<[^>]+>", " ",
            " ".join(table_rows[:2]),
        )
        for row in table_rows[1:]:
            windows.append(
                header_context + " "
                + re.sub(r"<[^>]+>", " ", row)
            )
    # 逐窗口核对：窗口含数值形态时其中内容词算覆盖，
    # 所问单位量纲类相符时单位标记算覆盖
    for window in windows:
        # 窗口数值 token 与编号端点信号：无数值窗口
        # 只是复述指标词，不覆盖任何子项
        window_tokens = _numeric_literal_tokens(window)
        range_count, endpoint_groups = (
            _identifier_endpoint_signal(window)
        )
        # 裸小数（单位在表头/行标签）同样是数值形态，
        # 与承载判定裸小数补计同一口径
        has_numeric = bool(
            window_tokens or range_count or endpoint_groups
            or re.search(r"(?<![\d.])\d+\.\d+(?![\d])", window)
        )
        if not has_numeric:
            continue
        lowered = window.lower()
        covered.update(
            term for term in content_terms if term in lowered
        )
        # 所问单位覆盖：正文数值量纲类相符才标记，标
        # 题中的单位字样不算写明数值
        for token in window_tokens:
            unit_class = str(token.get("unit_class") or "")
            if unit_class in asked_units:
                covered.add(f"unit:{unit_class}")
    return covered


def _focus_bearing_hits(
    # 门槛命中加邻居扩展后的最终证据列表，承载段在前
    hits: list[dict],
    # 用户问题原文，承载确证与枚举问法判定用
    query: str,
) -> list[dict]:
    """已有承载确证时聚焦最终证据，防样板证据稀释。

    入参：hits 最终证据、query 问题。返回值：聚焦后
    证据列表，承载段居首（引用编号与呈现一致）。
    机制：问题非纯枚举问法且命中中存在规格承载确证
    段（内容词与带单位数值/编号端点共现且归属确证，
    见 _spec_bearing_details）时，最终证据收敛到
    BEARING_FOCUS_MAX_HITS 条（混合枚举放宽到
    MIXED_ENUMERATION_FOCUS_MAX_HITS 条）：先按问题
    内容词覆盖贪心选承载段（多子项/多实体各子项承
    载段先各入选一条，同子项重复承载段不占首选名
    额，至多 BEARING_FOCUS_MAX_BEARING 条），其次
    同资料邻居补齐（补表头/标签行），再剩余承载段，
    再同资料非邻居支持，最后其他资料命中补位；条数
    已在上限内同样按此序呈现，承载段居首不被样板证
    据埋没。旧口径两处漏洞：其一见「哪些」整题不聚
    焦，混合枚举数值子问承载行被十余条证据稀释
    （测评 tech-14 hitCount 18 整题拒答）；其二同资
    料非承载支持段排在剩余承载段之前，首选承载段全
    文已覆盖全部问题词时另一子项承载段因无新增覆盖
    落入剩余档、被同资料样板填满上限裁掉，模型只看
    到一半结论不敢作答（测评 tech-01/02 hitCount 8
    仍拒答的多子项形态）。聚焦只决定已判 ok 后进上
    下文的条数与优先序，不改变证据门槛、拒答与数字
    校验口径；纯枚举问法需多条目不聚焦，无承载确证
    原样返回。覆盖词从问题自动抽取，不硬编码型号/
    数值/主题，领域无关。
    """
    # 纯枚举问法清单条目多，聚焦会砍条目，原样返回；
    # 混合枚举含数值子问，聚焦上限放宽见下方组装
    enumeration_kind = _enumeration_ask_kind(query)
    if enumeration_kind == "pure":
        return list(hits)
    # 承载确证命中下标：随候选下传标记优先，缺失时
    # 按问题现算，兄弟系列冲突在确证判定内排除
    bearing_indexes = [
        index for index, hit in enumerate(hits)
        if hit.get("specConfirmed")
        or _candidate_spec_confirmed(query, hit)
    ]
    # 无承载确证不聚焦：普通问答证据条数口径不变
    if not bearing_indexes:
        return list(hits)
    # 覆盖词表：问题内容词（剔问法泛词）加强实体原
    # 文，多子项靠内容词区分、并列实体靠实体原文区
    # 分；只认问题自动抽取信号，不看资料主题
    entities, content_terms, _numeric = _literal_query_parts(
        query
    )
    # 所问单位类集：计数子项靠单位标记区分覆盖，泛
    # 称段复述指标词不冒充写明种数个数（见
    # _covered_bearing_terms）
    asked_units = _asked_unit_classes(query)
    coverage_terms = {
        term for term in content_terms
        if len(term) >= 2 and term not in _SPEC_ASK_TERMS
    } | {
        raw.lower() for _compact, _series, raw in entities
        if raw
    } | {
        f"unit:{unit_class}" for unit_class in asked_units
    }

    def _covered_terms(
        # 命中下标，覆盖词判定用
        index: int,
    ) -> set[str]:
        """算命中承载覆盖的问题词集。入参下标，出参词集。

        内容词须与数值局部共现、所问单位须量纲相符才
        算覆盖，口径见 _covered_bearing_terms；旧口
        径全文子串覆盖让泛称表冒充全部子项、计数段
        被挤出最终八条（测评 tech-01）。
        """
        return _covered_bearing_terms(
            hits[index], coverage_terms, asked_units
        )

    # 承载段覆盖词预计算，贪心选段逐轮复用不重算
    bearing_coverage = {
        index: _covered_terms(index)
        for index in bearing_indexes
    }
    # 贪心选承载段：逐轮挑新增覆盖最多者（同覆盖比
    # 承载分、字面分、原序），覆盖不再增长即停，重复
    # 承载段留待补位不占首选名额；至多上限条数防占
    # 满同资料补齐名额
    greedy_bearing: list[int] = []
    # 已覆盖问题词集合，逐轮贪心更新
    covered: set[str] = set()
    # 待选承载段下标表，选一条移一条
    pending_bearing = list(bearing_indexes)
    while (
        pending_bearing
        and len(greedy_bearing) < BEARING_FOCUS_MAX_BEARING
    ):
        # 本轮最佳承载段：新增覆盖、承载分、字面分
        # 依次优先，原序靠前者最后 tie-break
        best_index = max(
            pending_bearing,
            key=lambda index: (
                len(bearing_coverage[index] - covered),
                float(hits[index].get("bearingScore") or 0.0),
                float(hits[index].get("literalScore") or 0.0),
                -index,
            ),
        )
        # 新增覆盖为零且已有首选：剩余承载段均为同子
        # 项重复段，不再首选占名额，留待支持段之后补
        if greedy_bearing and not (
            bearing_coverage[best_index] - covered
        ):
            break
        pending_bearing.remove(best_index)
        greedy_bearing.append(best_index)
        covered.update(bearing_coverage[best_index])
    # 首选承载段所属资料集合：同资料支持与邻居次优
    # 先，表头/标签行与承载行同资料补齐列义与归属
    bearing_documents = {
        str(hits[index].get("documentId") or "")
        for index in greedy_bearing
        if hits[index].get("documentId")
    }
    # 已首选下标集合，分档组装时去重用
    greedy_set = set(greedy_bearing)
    # 同资料邻居补齐：非承载、属首选承载资料且带邻
    # 居标记者按原序，表头与标签行紧随承载段呈现。
    # 邻居的语义是补齐其命中的列义与归属，优先于剩
    # 余承载段之外的普通支持段，但不挤承载段本身
    same_document_neighbors = [
        index for index in range(len(hits))
        if index not in greedy_set
        and index not in bearing_indexes
        and hits[index].get("neighbor")
        and str(hits[index].get("documentId") or "")
        in bearing_documents
    ]
    # 剩余承载段：无新增覆盖或超首选上限的承载确证
    # 段。旧口径排在全部同资料支持段之后：首选承载
    # 段全文覆盖全部问题词时，另一子项承载段无新增
    # 覆盖落入本档，同资料样板先填满上限将其裁掉，
    # 模型只看到一半结论整题拒答。承载确证段本身写
    # 明数值结论，优先序必须高于非承载支持段；同资
    # 料邻居补齐已在上一档保住表头/标签行不丢
    remaining_bearing = [
        index for index in pending_bearing
    ]
    # 同资料非邻居支持：非承载、属首选承载资料的普
    # 通命中，排在全部承载段之后补位，不再挤承载段
    same_document = [
        index for index in range(len(hits))
        if index not in greedy_set
        and index not in bearing_indexes
        and index not in same_document_neighbors
        and str(hits[index].get("documentId") or "")
        in bearing_documents
    ]
    # 其他命中：别家样板证据最后补位，不挤承载段
    others = [
        index for index in range(len(hits))
        if index not in greedy_set
        and index not in same_document_neighbors
        and index not in same_document
        and index not in remaining_bearing
    ]
    # 聚焦上限：混合枚举多留两条给清单条目段，纯数
    # 值问题维持既有上限，防上下文膨胀口径不变
    focus_cap = (
        MIXED_ENUMERATION_FOCUS_MAX_HITS
        if enumeration_kind == "mixed"
        else BEARING_FOCUS_MAX_HITS
    )
    # 按档组装并收敛到上限条数：承载首选、同资料邻
    # 居补齐、剩余承载、同资料支持、其他补位，引用
    # 编号与呈现一致
    ordered = (
        greedy_bearing + same_document_neighbors
        + remaining_bearing + same_document + others
    )
    return [
        hits[index] for index in ordered[:focus_cap]
    ]


async def _expand_neighbor_hits(
    # 数据库会话
    session: AsyncSession,
    # 可见资料标识集合，邻居同样权限前置
    visible_ids: list[str],
    # 证据门槛通过的命中列表
    hits: list[dict],
    # 用户问题原文，邻居承载优先判定用
    query: str = "",
) -> list[dict]:
    """命中片段邻居扩展：补同资料相邻元素。

    入参：session、visible_ids、hits、query。返回值：
    原命中加相邻元素后的列表，总数不超 final_top_k
    加 NEIGHBOR_EXTRA_CAP。规格表表头、型号行、数值
    行常被解析拆成三个相邻元素，只补前后各一仍缺一
    段；半径放宽到前后各二，距离二只收表格/承载确证
    邻居且总数封顶，防上下文膨胀（见
    _prioritize_neighbor_candidates）。邻居带 neighbor
    标记与原命中同口径组装，引用编号按扩展后顺序，
    模型实际看到什么出处就挂什么。权限与当前版本复
    核与召回同口径，无权邻居不进上下文。
    """
    if not hits:
        return hits
    # 已有元素集合与邻居坐标（资料标识加顺序号），
    # 半径内全部坐标一次查回再优先入选
    known = {hit["elementId"] for hit in hits}
    coords = {
        (hit["documentId"], (hit.get("sortOrder") or 0) + delta)
        for hit in hits
        for delta in range(-NEIGHBOR_RADIUS, NEIGHBOR_RADIUS + 1)
        if delta != 0
    }
    if not coords:
        return hits
    # 查邻居元素，权限与当前版本复核与召回同口径
    result = await session.execute(
        select(DocumentElement, Document)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            # 只查命中资料内邻居顺序号，不全表扫描可见元素
            DocumentElement.document_id.in_(
                [hit["documentId"] for hit in hits]
            ),
            DocumentElement.sort_order.in_(
                [order for _doc, order in coords]
            ),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id
            == DocumentElement.document_version_id,
            Document.deleted_at.is_(None),
        )
    )
    # 坐标精确匹配后组装候选，防同顺序号串到别家资料
    neighbors: list[dict] = []
    for element, document in result.all():
        if element.id in known:
            continue
        if (element.document_id, element.sort_order) not in coords:
            continue
        known.add(element.id)
        neighbors.append({
            "elementId": element.id,
            "documentId": document.id,
            "title": document.title,
            "page": element.page_no or None,
            "sectionPath": element.section_path,
            "elementType": element.element_type,
            "sortOrder": element.sort_order,
            "content": element.content or element.summary or "",
            "summary": element.summary,
            # 索引文本含资料标题，与候选组装同口径
            "text": element_index_text(element, document.title),
            # 邻居无独立相关性分，记 0 只作上下文补齐
            "score": 0.0,
            "vectorScore": 0.0,
            "bm25Norm": 0.0,
            "bm25Score": 0.0,
            "summaryComplete": document.summary_status == "done",
            "neighbor": True,
        })
    # 优先入选并封顶：邻居补入本身不超过额外上限
    # （见 _neighbor_cap），门槛命中少时不靠邻居把
    # 证据翻倍稀释承载段；入选邻居紧跟同资料最近
    # 命中呈现（见 _order_hits_with_neighbors），
    # 数值行邻居不排到全部命中之后被稀释
    selected = _prioritize_neighbor_candidates(
        neighbors, hits, query,
        _neighbor_cap(
            len(hits), settings.retrieval_final_top_k
        ),
    )
    return _order_hits_with_neighbors(hits, selected)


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
        # 查询改写多路：原文加关键词路，每路向量与 BM25
        # 各召回 top_k，带原始分数供预过滤与门槛裁决；
        # 关键词路照顾型号加指标词的规格表行精确命中
        rankings: list[list[str]] = []
        vector_scores: dict[str, float] = {}
        bm25_scores: dict[str, float] = {}
        graph_scores: dict[str, float] = {}
        graph_degraded = False
        for variant in query_variants(query):
            vector_hits = await _vector_search(
                model, visible_ids, variant,
                settings.retrieval_recall_top_k,
            )
            bm25_hits = await _bm25_search(
                session, visible_ids, variant,
                settings.retrieval_recall_top_k,
            )
            rankings.append([item[0] for item in vector_hits])
            rankings.append([item[0] for item in bm25_hits])
            # 同一元素多路命中保留最高原始分
            for element_id, score in vector_hits:
                vector_scores[element_id] = max(
                    score, vector_scores.get(element_id, 0.0)
                )
            for element_id, score in bm25_hits:
                bm25_scores[element_id] = max(
                    score, bm25_scores.get(element_id, 0.0)
                )
    except Exception:
        logger.exception("知识库召回失败")
        return {"status": "unavailable", "hits": [], "reranked": False,
                "evidenceLevel": "none", "topScore": 0.0,
                "notice": "知识库检索暂不可用，请稍后重试。"}
    # 图路召回：权限前置遍历，失败透明降级双路并明示
    graph_hits, graph_degraded = await _graph_search(visible_ids, query)
    for element_id, score in graph_hits:
        graph_scores[element_id] = max(score, graph_scores.get(element_id, 0.0))
    # BM25 归一化（除以全部路最高分）
    bm25_max = max(bm25_scores.values(), default=0.0)
    # 三路加权融合：向量/BM25 权重 1.0，图路 0.8
    fused = fuse_weighted_rankings(
        [(ranking, 1.0) for ranking in rankings]
        + [([item[0] for item in graph_hits], settings.graph_rrf_weight)]
    )
    # 回查放大：先取候选上限 3 倍元素回查资料归属，再做
    # 单文档配额收回候选上限。只回查候选上限时，一份模
    # 板资料的片段可能已挤满池子，配额删条也补不回目标
    candidate_ids = [
        item[0] for item in fused[
            :settings.retrieval_candidate_top_k
            * CANDIDATE_LOOKUP_MULTIPLIER
        ]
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
            # 元素在资料内顺序，邻居扩展补规格表相邻行用
            "sortOrder": element.sort_order,
            # 原件供引用：表格整表、图片摘要加图注、正文原文
            "content": element.content or element.summary or "",
            "summary": element.summary,
            # 索引文本含资料标题，字面命中与精排同口径核对
            "text": element_index_text(element, document.title),
            "score": score,
            # 向量余弦分与 BM25 归一化分，预过滤与降级门槛用
            "vectorScore": vector_scores.get(element_id, 0.0),
            "bm25Norm": (
                bm25_scores.get(element_id, 0.0) / bm25_max
                if bm25_max > 0 else 0.0
            ),
            # BM25 原始分，预过滤极强精确命中例外用
            "bm25Score": bm25_scores.get(element_id, 0.0),
            # 图路分数，预过滤与降级门槛用
            "graphScore": graph_scores.get(element_id, 0.0),
            "summaryComplete": document.summary_status == "done",
        })
    # 阶段诊断计数：召回融合条数与回查候选条数，整
    # 题拒答时区分召回漏块与后续阶段拦截（见
    # retrieval_diagnostics）
    recall_count = len(fused)
    lookup_count = len(candidates)
    # 配额前排序：字面命中（强实体/专名/主题/数值/
    # 标题重叠）分档优先过配额，防型号行/人名行融合
    # 名次靠后被模板相似资料挤出候选池；无字面信号时
    # 退化为原融合序，literalScore 随候选下传复用
    candidates = sort_candidates_for_quota(candidates, query)
    # 单文档候选配额：第一轮同一资料至多 8 条进预过
    # 滤/精排，总数收回候选上限，保证多份资料都有机
    # 会被精排裁决；多强实体问题先做实体覆盖，并列型
    # 号各自规格表不被同资料其它片段挤出候选池。候选
    # 集中在少数手册时第一轮后总池远未满（测评技术题
    # quotaCount 9~38/60），开启回填按原序补满总上限，
    # 答案片段不因同资料排名在 8 条之后被配额丢弃；
    # 是否作证据仍由预过滤、精排与证据门槛裁决
    # （见 apply_document_quota）
    candidates = apply_document_quota(
        candidates,
        settings.retrieval_candidate_top_k,
        CANDIDATE_PER_DOCUMENT_LIMIT,
        query=query,
        backfill=True,
    )
    # 配额后条数，诊断区分配额挤出与预过滤拦截
    quota_count = len(candidates)
    # 预过滤：无关候选不送精排，普通问题在此判无证据
    filtered = prefilter_candidates(
        candidates, settings.retrieval_vector_min_score, query
    )
    if not filtered:
        # 分数日志供阈值校准：记分数与 top 候选文档名/
        # 元素标识定位召回，不记问题与资料正文；候选按向
        # 量分降序取前三，score 字段此处为融合分仅作参考
        logger.info(
            "knowledge probe prefiltered topVector=%.3f "
            "topBm25Norm=%.3f candidates=%s topHits=%s",
            max((item["vectorScore"] for item in candidates),
                default=0.0),
            max((item["bm25Norm"] for item in candidates),
                default=0.0),
            len(candidates),
            top_hit_log_items(sorted(
                candidates,
                key=lambda item: float(
                    item.get("vectorScore") or 0.0
                ),
                reverse=True,
            )),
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
        # 阶段诊断：预过滤断点，候选分数摘要供测评定位
        diagnostics = retrieval_diagnostics(
            {
                "stage": "prefiltered",
                "recallCount": recall_count,
                "lookupCount": lookup_count,
                "quotaCount": quota_count,
                "prefilterCount": 0,
                "evidenceLevel": level,
                "reranked": False,
                "graphDegraded": graph_degraded,
            },
            candidates,
        )
        logger.info("knowledge diagnostics %s", diagnostics)
        return {"status": "no_evidence", "hits": [], "reranked": False,
                "evidenceLevel": level, "topScore": top_vector,
                "diagnostics": diagnostics,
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
        query=query,
    )
    # 分数日志供阈值校准：等级、最高分、命中分数与 top
    # 命中文档名/元素标识，定位召回是否命中目标资料；
    # 只记文档名与标识，不记问题与资料正文
    logger.info(
        "knowledge probe level=%s reranked=%s topScore=%.3f "
        "hitScores=%s hitVectorScores=%s topHits=%s",
        level, reranked, top_score,
        [round(float(hit.get("score") or 0.0), 3) for hit in hits],
        [round(float(hit.get("vectorScore") or 0.0), 3)
         for hit in hits],
        top_hit_log_items(hits),
    )
    # 阶段诊断：精排后候选分数摘要，区分精排弱分与
    # 门槛拦截；命中为空时摘要取精排候选前五
    diagnostics = retrieval_diagnostics(
        {
            "stage": "gate" if status != "ok" else "ok",
            "recallCount": recall_count,
            "lookupCount": lookup_count,
            "quotaCount": quota_count,
            "prefilterCount": len(filtered),
            "rerankCount": len(ranked),
            "hitCount": len(hits),
            "evidenceLevel": level,
            "reranked": reranked,
            "topScore": round(float(top_score or 0.0), 3),
            "graphDegraded": graph_degraded,
        },
        hits or ranked,
    )
    logger.info("knowledge diagnostics %s", diagnostics)
    if status != "ok":
        return {"status": "no_evidence", "hits": [], "reranked": reranked,
                "evidenceLevel": level, "topScore": top_score,
                "diagnostics": diagnostics,
                "notice": "企业资料中未找到足够相关的依据。"}
    # 邻居扩展：规格表常拆成表头、型号行与数值行等
    # 相邻元素，命中片段同资料前后各二元素按承载优
    # 先补入（上限 final_top_k 加 NEIGHBOR_EXTRA_CAP），
    # 防数值行与表头分家答不出；邻居仍过权限与当前
    # 版本复核，数字校验继续兜底，出处只挂实际引用
    hits = await _expand_neighbor_hits(
        session, visible_ids, hits, query=query
    )
    # 承载聚焦：已有承载确证段时最终证据收敛到上限
    # 条数，承载段与同资料补齐优先，样板证据不稀释
    # 数值行（见 _focus_bearing_hits）；枚举与无承载
    # 确证问题原样返回，门槛与拒答口径不变
    hits = _focus_bearing_hits(hits, query)
    # 邻居补齐与聚焦后更新诊断命中数，摘要含邻居标记
    diagnostics["hitCount"] = len(hits)
    diagnostics["neighborCount"] = sum(
        1 for hit in hits if hit.get("neighbor")
    )
    # 明示文案：精排降级与摘要未完整分别披露
    notices: list[str] = []
    if not reranked:
        notices.append("重排序未生效，本次按召回融合排序。")
    if graph_degraded:
        notices.append("图关系召回未生效，本次按向量与关键词双路召回。")
    if any(not hit["summaryComplete"] for hit in hits):
        notices.append("部分资料摘要未完整，回答可能不完整。")
    return {
        "status": "ok",
        "hits": hits,
        "reranked": reranked,
        "evidenceLevel": level,
        "topScore": top_score,
        "notice": " ".join(notices),
        "graphDegraded": graph_degraded,
        "diagnostics": diagnostics,
    }


# =====================================================================
# 图谱第三路（graph-plan 八项拍板全 A）
# =====================================================================
# 实体通用七类，换领域不改代码
GRAPH_ENTITY_TYPES = {
    "Person", "Organization", "Product", "Concept",
    "Process", "Location", "Event",
}
# 关系受控词表，自由短语存 relText
GRAPH_RELATION_TYPES = {
    "属于", "支持", "适用于", "位于", "负责", "依赖",
    "替代", "包含", "关联", "前置", "导致", "使用",
}
# 抽取 Schema 版本，升级按版本重抽
GRAPH_SCHEMA_VERSION = "v1"


def normalize_entity_name(
    # 实体原始名称
    name: str,
) -> str:
    """实体名称归一：全半角、大小写、空白连字符统一。

    入参：name 原始名。返回值：归一键，同名同类型合并用。
    """
    # NFKC 全半角归一后小写去空白与连字符
    text = unicodedata.normalize("NFKC", name or "").lower()
    return re.sub(r"[\s\-_·]+", "", text).strip()


def validate_graph_extraction(
    # 模型结构化输出字典
    payload: dict,
    # 元素原文，证据子串核对用
    source_text: str,
    # 置信度下限
    confidence_threshold: float = 0.6,
) -> tuple[list[dict], list[dict]]:
    """校验抽取结果：类型白名单、证据子串、置信度过滤。

    入参：payload 模型 JSON、source_text 原文、阈值。
    返回值：(实体列表, 关系列表)，不合格条目丢弃不整批失败。
    关系主体客体必须是已校验实体，证据必须逐字出自原文。
    """
    # 实体校验与归一键集合
    entities: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in payload.get("entities") or []:
        if not isinstance(item, dict):
            continue
        # 名称与类型
        name = str(item.get("name") or "").strip()
        entity_type = str(item.get("type") or "").strip()
        if not name or entity_type not in GRAPH_ENTITY_TYPES:
            continue
        if name not in source_text:
            continue
        key = (normalize_entity_name(name), entity_type)
        if key in seen:
            continue
        seen.add(key)
        # 别名只留原文出现过的
        aliases = [
            str(alias).strip()
            for alias in (item.get("aliases") or [])
            if str(alias).strip() and str(alias).strip() in source_text
        ]
        entities.append({
            "name": name, "type": entity_type,
            "key": key[0], "aliases": aliases,
        })
    # 实体名集合，关系端点校验用
    names = {item["name"] for item in entities}
    relations: list[dict] = []
    for item in payload.get("relations") or []:
        if not isinstance(item, dict):
            continue
        # 主体、客体、关系短语、证据、置信度
        subject = str(item.get("subject") or "").strip()
        obj = str(item.get("object") or "").strip()
        rel_text = str(item.get("relText") or item.get("relation") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        try:
            confidence = float(item.get("confidence") or 0)
        except (TypeError, ValueError):
            continue
        if subject not in names or obj not in names or subject == obj:
            continue
        if not evidence or evidence not in source_text:
            continue
        if confidence < confidence_threshold:
            continue
        # 受控类型：词表内用原值，否则归关联、短语保留
        rel_type = rel_text if rel_text in GRAPH_RELATION_TYPES else "关联"
        relations.append({
            "subject": subject, "object": obj,
            "relType": rel_type, "relText": rel_text or rel_type,
            "evidence": evidence, "confidence": confidence,
        })
    return entities, relations


# 型号类词形：字母与数字混排（如 1212C、S7-1200、Q06HCPU），
# 短元素含此类词形可能是实体，不按短文本跳过
_GRAPH_MODEL_TOKEN_RE = re.compile(
    r"(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9][A-Za-z0-9\-/]{2,}"
)
# 全大写缩略词（如 PROFINET、CC-Link 中的大写段），短元素实体信号
_GRAPH_ACRONYM_RE = re.compile(r"[A-Z]{3,}")


def graph_skip_reason(
    # 元素抽取文本
    text: str,
    # 元素类型：heading/text/table/image/formula/list
    element_type: str,
    # 有意义字符下限，少于此值且无实体信号才跳过
    min_chars: int = 12,
) -> str | None:
    """判断无实体短元素是否跳过抽取直接标记完成。

    入参：text 文本、element_type 类型、min_chars 下限。
    返回值：跳过原因字符串（empty/no_meaningful/too_short），
    不跳过返回 None。口径保守宁可多抽不可漏实体：空文本、
    纯符号页码、过短且无型号词形与大写缩略词才跳过；标题
    元素不按长度跳过（章节名本身常是概念实体，合并后成本
    可忽略）；表格图片有摘要图注时文本通常不短，同样适用。
    跳过不等于丢弃：调用方仍写空图清旧边并标记 done。
    """
    # 去空白后为空：无内容可抽
    stripped = (text or "").strip()
    if not stripped:
        return "empty"
    # 有意义字符：汉字、字母、数字；纯标点符号分隔线无实体
    meaningful = re.findall(r"[一-鿿A-Za-z0-9]", stripped)
    if not meaningful:
        return "no_meaningful"
    # 纯数字加标点（页码、序号、尺寸碎片）无实体
    if not re.search(r"[一-鿿A-Za-z]", stripped):
        return "no_meaningful"
    # 标题不按长度跳过
    if element_type == "heading":
        return None
    # 过短且无型号词形、无大写缩略词：注意/警告类标签碎片
    if len(meaningful) < max(1, min_chars):
        if _GRAPH_MODEL_TOKEN_RE.search(stripped):
            return None
        if _GRAPH_ACRONYM_RE.search(stripped):
            return None
        return "too_short"
    return None


def build_graph_chunks(
    # 待抽取条目：每条含 element 元素对象与 text 抽取文本
    entries: list[dict],
    # 合并块文本上限字符
    max_chars: int = 6000,
    # 合并块最多元素数
    max_elements: int = 20,
) -> list[list[dict]]:
    """同资料相邻元素合并成抽取块，一次模型调用抽多元素。

    入参：entries 按资料与顺序号排好的条目、块上限。
    返回值：块列表，每块为条目列表。只合并同一资料同一
    版本的相邻元素，跨资料不合并防权限与归属串扰；单元素
    超长拆成多片分属不同块（条目带 piece 序号），调用方
    按元素汇总各片结果后一次写图，不截断丢内容。
    """
    # 块上限钳制防配置误填
    max_chars = max(500, max_chars)
    max_elements = max(1, max_elements)
    chunks: list[list[dict]] = []
    # 当前块与当前块字符数
    current: list[dict] = []
    current_chars = 0

    def _flush() -> None:
        """收尾当前块。"""
        nonlocal current, current_chars
        if current:
            chunks.append(current)
        current = []
        current_chars = 0

    for entry in entries:
        # 元素对象与文本
        element = entry["element"]
        text = entry["text"] or ""
        # 超长元素拆片：每片独立成块，汇总时按元素合并
        if len(text) > max_chars:
            _flush()
            for piece_index, start in enumerate(
                range(0, len(text), max_chars)
            ):
                chunks.append([{
                    "element": element,
                    "text": text[start:start + max_chars],
                    "piece": piece_index,
                }])
            continue
        # 跨资料或跨版本先收尾，绝不跨资料合并
        if current:
            first = current[0]["element"]
            if (
                first.document_id != element.document_id
                or first.document_version_id
                != element.document_version_id
            ):
                _flush()
        # 块满（字符或元素数）先收尾
        if current and (
            current_chars + len(text) > max_chars
            or len(current) >= max_elements
        ):
            _flush()
        current.append(
            {"element": element, "text": text, "piece": 0}
        )
        current_chars += len(text)
    _flush()
    return chunks


def attribute_graph_extraction(
    # 校验后实体列表
    entities: list[dict],
    # 校验后关系列表
    relations: list[dict],
    # 本块条目：element 与 text
    entries: list[dict],
) -> dict[str, tuple[list[dict], list[dict]]]:
    """把合并块抽取结果按原文出现位置归属到具体元素。

    入参：entities、relations、entries。
    返回值：元素标识到 (实体列表, 关系列表) 的字典，块内
    每元素都有键。实体归属到名称或别名实际出现的每个元素
    （提及边准确，不整块乱挂）；关系归属到证据所在元素，
    证据跨元素时退到主体客体同现元素，再退主体所在元素，
    只挂一处防重复边。名称只出现在章节路径等块外文本的
    实体无归属直接丢弃，宁可漏不可串。
    """
    # 每元素结果与去重集合
    result: dict[str, tuple[list[dict], list[dict]]] = {
        entry["element"].id: ([], []) for entry in entries
    }
    seen_entities: dict[str, set] = {
        entry["element"].id: set() for entry in entries
    }
    seen_relations: dict[str, set] = {
        entry["element"].id: set() for entry in entries
    }
    # 实体按名称别名出现位置归属
    for entity in entities:
        # 名称与别名候选
        names = [entity["name"], *(entity.get("aliases") or [])]
        for entry in entries:
            element_id = entry["element"].id
            if not any(name and name in entry["text"] for name in names):
                continue
            key = (entity["key"], entity["type"])
            if key in seen_entities[element_id]:
                continue
            seen_entities[element_id].add(key)
            result[element_id][0].append(entity)
    # 关系按证据位置归属一处
    for relation in relations:
        # 归属候选按优先级：证据同现、主客同现、主体出现
        target_id: str | None = None
        for predicate in (
            lambda text: relation["evidence"] in text,
            lambda text: (
                relation["subject"] in text
                and relation["object"] in text
            ),
            lambda text: relation["subject"] in text,
        ):
            for entry in entries:
                if predicate(entry["text"]):
                    target_id = entry["element"].id
                    break
            if target_id:
                break
        if target_id is None:
            continue
        key = (
            relation["subject"], relation["object"],
            relation["relText"],
        )
        if key in seen_relations[target_id]:
            continue
        seen_relations[target_id].add(key)
        result[target_id][1].append(relation)
    return result


def _neo4j_driver():
    """建 Neo4j 同步驱动，只在线程池调用。

    返回值：GraphDatabase driver；密码只从配置读不记日志。
    """
    # 延迟导入，未启用图谱不拖累启动
    from neo4j import GraphDatabase

    return GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, settings.neo4j_password),
        connection_timeout=settings.graph_query_timeout_seconds,
    )


async def neo4j_health() -> bool:
    """Neo4j 健康检查，未启用返回 False 明示。

    返回值：连通 True，否则 False，不抛错。
    """
    if not settings.graph_enabled:
        return False
    try:
        def _check() -> bool:
            """同步探活，线程池执行。"""
            driver = _neo4j_driver()
            try:
                driver.verify_connectivity()
                return True
            finally:
                driver.close()

        return await asyncio.wait_for(
            asyncio.to_thread(_check),
            timeout=settings.graph_query_timeout_seconds + 1,
        )
    except Exception as exc:
        # 只记异常类型与地址不记密码，区分连不上/鉴权失败/超时
        logger.warning(
            "Neo4j 健康检查失败 uri=%s type=%s",
            settings.neo4j_uri, type(exc).__name__,
        )
        return False


def _write_graph_one_sync(
    # Neo4j 会话，调用方批量共用
    session,
    # 资料标识
    document_id: str,
    # 版本标识
    version_id: str,
    # 元素标识
    element_id: str,
    # 页码
    page_no: int,
    # 章节路径
    section_path: str | None,
    # 元素类型
    element_type: str,
    # 校验后实体
    entities: list[dict],
    # 校验后关系
    relations: list[dict],
) -> None:
    """在既有会话写单个元素图谱：先删旧边再建新边。

    入参：session 与资料/版本/元素标识、校验后实体关系。
    返回值：无。实体按归一键加类型合并，别名并入；边带
    documentId、elementId、versionId 供权限过滤与删除清理。
    空实体关系也写：清旧边并留元素节点，跳过元素同样适用。
    """
    # 删本元素旧提及与关系边，版本切换不留旧边
    session.run(
        "MATCH ()-[r:MENTIONS|RELATES]->() "
        "WHERE r.elementId = $elementId DELETE r",
        elementId=element_id,
    )
    # 资料与元素节点
    session.run(
        "MERGE (d:Document {id: $documentId}) "
        "SET d.versionId = $versionId "
        "MERGE (e:Element {id: $elementId}) "
        "SET e.documentId = $documentId, e.versionId = $versionId, "
        "e.page = $page, e.sectionPath = $sectionPath, "
        "e.elementType = $elementType "
        "MERGE (d)-[:CONTAINS {versionId: $versionId}]->(e)",
        documentId=document_id, versionId=version_id,
        elementId=element_id, page=page_no,
        sectionPath=section_path or "", elementType=element_type,
    )
    # 实体合并与提及边
    for entity in entities:
        session.run(
            "MERGE (n:Entity {key: $key, type: $type}) "
            "ON CREATE SET n.name = $name, n.aliases = $aliases "
            "ON MATCH SET n.aliases = "
            "[a IN coalesce(n.aliases, []) + $aliases "
            "WHERE a <> ''] "
            "WITH n MATCH (e:Element {id: $elementId}) "
            "MERGE (e)-[:MENTIONS {documentId: $documentId, "
            "elementId: $elementId, versionId: $versionId}]->(n)",
            key=entity["key"], type=entity["type"],
            name=entity["name"], aliases=entity["aliases"],
            elementId=element_id, documentId=document_id,
            versionId=version_id,
        )
    # 关系边，端点按名称匹配本元素实体
    by_name = {item["name"]: item for item in entities}
    for relation in relations:
        subject = by_name[relation["subject"]]
        obj = by_name[relation["object"]]
        session.run(
            "MATCH (a:Entity {key: $sKey, type: $sType}), "
            "(b:Entity {key: $oKey, type: $oType}) "
            "MERGE (a)-[r:RELATES {documentId: $documentId, "
            "elementId: $elementId, relText: $relText}]->(b) "
            "SET r.relType = $relType, r.versionId = $versionId, "
            "r.confidence = $confidence",
            sKey=subject["key"], sType=subject["type"],
            oKey=obj["key"], oType=obj["type"],
            documentId=document_id, elementId=element_id,
            relText=relation["relText"],
            relType=relation["relType"], versionId=version_id,
            confidence=relation["confidence"],
        )


def _write_graph_batch_sync(
    # 待写条目：每条为 _write_graph_one_sync 的入参元组
    # (资料, 版本, 元素, 页码, 章节, 类型, 实体, 关系)
    items: list[tuple],
) -> None:
    """批量写图：共用一个驱动与会话，约束只建一次。

    入参：items 条目列表。返回值：元素标识到错误消息的
    字典，空字典表示全成功。旧口径每元素新建驱动并重复
    建三条约束；批量共用连接。逐元素隔离失败：一个元素
    写图出错只标记该元素，不整批 256 个一起 failed。
    """
    if not items:
        return {}
    # 逐元素写图失败记录
    errors: dict[str, str] = {}
    driver = _neo4j_driver()
    try:
        with driver.session() as session:
            # 约束幂等创建，整批只建一次；约束失败整批不可写
            for statement in (
                "CREATE CONSTRAINT document_id IF NOT EXISTS "
                "FOR (d:Document) REQUIRE d.id IS UNIQUE",
                "CREATE CONSTRAINT element_id IF NOT EXISTS "
                "FOR (e:Element) REQUIRE e.id IS UNIQUE",
                "CREATE CONSTRAINT entity_key IF NOT EXISTS "
                "FOR (e:Entity) REQUIRE (e.key, e.type) IS UNIQUE",
            ):
                session.run(statement).consume()
            # 逐元素写边隔离失败，共用会话
            for item in items:
                try:
                    _write_graph_one_sync(session, *item)
                except Exception as exc:  # noqa: BLE001 单元素隔离
                    errors[item[2]] = str(exc)[:500]
    except Exception as exc:  # noqa: BLE001 连接或约束失败整批
        for item in items:
            errors.setdefault(item[2], str(exc)[:500])
    finally:
        driver.close()
    return errors


def _write_graph_sync(
    # 资料标识
    document_id: str,
    # 版本标识
    version_id: str,
    # 元素标识
    element_id: str,
    # 页码
    page_no: int,
    # 章节路径
    section_path: str | None,
    # 元素类型
    element_type: str,
    # 校验后实体
    entities: list[dict],
    # 校验后关系
    relations: list[dict],
) -> None:
    """写单个元素图谱，兼容入口转批量写。

    入参：资料/版本/元素标识与校验后实体关系。返回值：无。
    """
    _write_graph_batch_sync([(
        document_id, version_id, element_id, page_no,
        section_path, element_type, entities, relations,
    )])


async def delete_document_graph(
    # 资料标识
    document_id: str,
) -> bool:
    """删资料全部图谱节点边，孤立实体一并清理。

    入参：document_id。返回值：成功或未启用 True，
    不可达 False 靠权限过滤兜底。
    """
    if not settings.graph_enabled:
        return True
    try:
        def _delete() -> None:
            """同步删图，线程池执行。"""
            driver = _neo4j_driver()
            try:
                with driver.session() as session:
                    session.run(
                        "MATCH (d:Document {id: $id})-[:CONTAINS]->"
                        "(e:Element) DETACH DELETE e, d",
                        id=document_id,
                    )
                    session.run(
                        "MATCH ()-[r:MENTIONS|RELATES]->() "
                        "WHERE r.documentId = $id DELETE r",
                        id=document_id,
                    )
                    session.run(
                        "MATCH (n:Entity) WHERE NOT (n)<-[:MENTIONS]-() "
                        "DETACH DELETE n"
                    )
            finally:
                driver.close()

        await asyncio.to_thread(_delete)
        return True
    except Exception:
        logger.warning("删除资料图谱失败 documentId=%s", document_id)
        return False


async def _graph_search(
    # 可见资料集合，权限前置
    visible_ids: list[str],
    # 查询文本
    query: str,
) -> tuple[list[tuple[str, float]], bool]:
    """图路召回：实体链接加可见边遍历，权限前置过滤。

    入参：visible_ids、query。返回值：(元素标识与图分列表,
    是否降级)。遍历只走可见资料边，实体只能经可见提及
    到达；Neo4j 不可达降级双路并明示，链接不到实体图路
    自然为空不算降级。
    """
    if not settings.graph_enabled or not visible_ids:
        return [], False
    # 跳数钳制 1 到 3 防配置误填爆炸
    hops = max(1, min(3, settings.graph_traversal_hops))

    def _search() -> list[tuple[str, float]]:
        """同步遍历，线程池执行。"""
        driver = _neo4j_driver()
        try:
            with driver.session() as session:
                # 种子实体：问题含实体名或别名，且经可见资料提及
                records = session.run(
                    "MATCH (el:Element)-[m:MENTIONS]->(seed:Entity) "
                    "WHERE m.documentId IN $visible "
                    "AND ($query CONTAINS seed.name OR any(a IN "
                    "coalesce(seed.aliases, []) WHERE $query CONTAINS a)) "
                    "WITH DISTINCT seed "
                    f"OPTIONAL MATCH path = (seed)-[rels:RELATES*1..{hops}]"
                    "-(neighbor:Entity) "
                    "WHERE all(r IN rels WHERE r.documentId IN $visible) "
                    "WITH seed, neighbor, rels "
                    "OPTIONAL MATCH (el2:Element)-[m2:MENTIONS]->(neighbor) "
                    "WHERE m2.documentId IN $visible "
                    "RETURN collect(DISTINCT el2.id) AS elementIds, "
                    "collect(DISTINCT [r IN rels | r.elementId]) "
                    "AS relElementIds, "
                    "max(size(rels)) AS maxHops",
                    {"visible": visible_ids, "query": query},
                )
                # 汇总元素与衰减分：关系溯源元素优先
                scores: dict[str, float] = {}
                for record in records:
                    for element_id in record["elementIds"] or []:
                        if element_id:
                            scores[element_id] = max(
                                scores.get(element_id, 0.0), 0.6
                            )
                    for group in record["relElementIds"] or []:
                        for element_id in group or []:
                            if element_id:
                                scores[element_id] = max(
                                    scores.get(element_id, 0.0), 0.8
                                )
                # 种子提及元素本身也召回
                seed_records = session.run(
                    "MATCH (el:Element)-[m:MENTIONS]->(seed:Entity) "
                    "WHERE m.documentId IN $visible "
                    "AND ($query CONTAINS seed.name OR any(a IN "
                    "coalesce(seed.aliases, []) WHERE $query CONTAINS a)) "
                    "RETURN DISTINCT el.id AS elementId LIMIT $limit",
                    {"visible": visible_ids, "query": query,
                     "limit": settings.graph_recall_top_k},
                )
                for record in seed_records:
                    scores[record["elementId"]] = max(
                        scores.get(record["elementId"], 0.0), 1.0
                    )
                ranked = sorted(
                    scores.items(), key=lambda item: item[1], reverse=True
                )
                return ranked[:settings.graph_recall_top_k]
        finally:
            driver.close()

    try:
        hits = await asyncio.wait_for(
            asyncio.to_thread(_search),
            timeout=settings.graph_query_timeout_seconds + 1,
        )
        return hits, False
    except Exception:
        logger.warning("图路召回失败，透明降级双路", exc_info=True)
        return [], True



def parse_graph_payload(
    # 模型原始输出文本
    content: str,
) -> dict:
    """宽容解析模型抽取输出为 JSON 字典。

    入参：content 模型原文。返回值：含 entities/relations
    的字典，缺键补空列表（模型判定无实体是合法结果）。
    7B 模型常带代码围栏、前后说明文字或尾随逗号，严格
    json.loads 会整块失败；这里截取首个左花括号到末个右
    花括号并修复尾随逗号。仍解析不了抛 ValueError 且
    消息带 OUTPUT_PARSE 前缀，供失败分类与拆块重试。
    """
    # 去代码围栏后截取 JSON 对象主体
    text = re.sub(r"^```(?:json)?|```$", "", (content or "").strip(),
                  flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("OUTPUT_PARSE: 模型输出无 JSON 对象")
    candidate = text[start:end + 1]
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError:
        # 修复尾随逗号后重试一次，仍失败按解析失败分类
        repaired = re.sub(r",\s*([}\]])", r"\1", candidate)
        try:
            payload = json.loads(repaired)
        except json.JSONDecodeError as exc:
            raise ValueError(f"OUTPUT_PARSE: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("OUTPUT_PARSE: 模型输出不是 JSON 对象")
    # 缺键补空：无实体无关系是合法抽取结果，不算失败
    if not isinstance(payload.get("entities"), list):
        payload["entities"] = []
    if not isinstance(payload.get("relations"), list):
        payload["relations"] = []
    return payload


def classify_graph_error(
    # 抽取或写图异常
    exc: BaseException,
) -> tuple[str, bool]:
    """图抽取失败分类：返回 (分类代码, 是否值得重试)。

    入参：exc 异常。返回值：代码落 graph_error_code 供
    分组统计，是否重试决定退避重领还是直接停在 failed。
    输出解析/超时/连接/限流/服务端错误重试（重试时缩小
    合并块）；鉴权与请求被拒重试无意义，停下等管理员修
    配置，避免无限重试打爆模型服务。
    """
    # 模型调用超时：并发下 7B 生成慢，重试缩小块
    if isinstance(exc, httpx.TimeoutException):
        return "MODEL_TIMEOUT", True
    # 连接失败：模型服务未启动或网络不通，退避后重试
    if isinstance(exc, httpx.ConnectError):
        return "MODEL_UNAVAILABLE", True
    # HTTP 状态：429 限流与 5xx 重试，413 块太大缩小重试，
    # 401/403 鉴权与其它 4xx 配置问题重试无意义
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return "MODEL_AUTH", False
        if status == 413:
            return "MODEL_TOO_LARGE", True
        if status == 429 or status >= 500:
            return f"MODEL_HTTP_{status}", True
        return f"MODEL_HTTP_{status}", False
    # 输出解析失败：拆块缩小后重试
    if isinstance(exc, ValueError) and "OUTPUT_PARSE" in str(exc):
        return "OUTPUT_PARSE", True
    # 响应结构异常：choices 缺失等，按输出形态重试
    if isinstance(exc, (KeyError, IndexError, TypeError)):
        return "OUTPUT_SHAPE", True
    # 未知异常保守重试，但受最大尝试次数封顶
    return "UNKNOWN", True


async def _extract_graph_payload(
    # 公司指定大模型行
    model: ModelConfig,
    # 元素文本
    text: str,
) -> dict:
    """调用公司指定大模型结构化抽取实体关系。

    入参：model、text。返回值：解析后 JSON 字典。
    只抽原文明确出现内容，证据逐字出自原文。
    """
    base_url = await validate_saved_model_base_url(model)
    api_key = decrypt_model_key(model)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    # 对话接口地址拼装
    root = base_url.rstrip("/")
    url = root + "/chat/completions" if root.endswith("/v1") else root + "/v1/chat/completions"
    prompt = (
        "从以下企业资料片段抽取实体与关系，只抽原文明确出现的，"
        "不推测不补全。实体类型只能是 Person/Organization/Product/"
        "Concept/Process/Location/Event。关系短语用原文说法。"
        "只输出 JSON：{\"entities\":[{\"name\":\"\",\"type\":\"\","
        "\"aliases\":[]}],\"relations\":[{\"subject\":\"\","
        "\"object\":\"\",\"relText\":\"\",\"evidence\":\"逐字原文片段\","
        "\"confidence\":0.0}]}。\n\n" + text
    )
    async with httpx.AsyncClient(
        timeout=settings.retrieval_model_timeout_seconds
    ) as client:
        response = await client.post(
            url,
            json={
                "model": model.model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                # 输出上限防长篇拖慢整批，截断时拆块重试
                "max_tokens": max(
                    256, settings.graph_extract_max_output_tokens
                ),
            },
            headers=headers,
        )
        response.raise_for_status()
        # 响应结构守卫：缺 choices 按输出形态失败分类，不裸抛 KeyError
        choices = response.json().get("choices") or []
        if not choices:
            raise ValueError("OUTPUT_PARSE: 模型响应无 choices")
        content = choices[0]["message"]["content"] or ""
    # 宽容解析：围栏、前后说明、尾随逗号不整块失败
    return parse_graph_payload(content)


async def _refresh_graph_counts(
    # 数据库会话
    session: AsyncSession,
    # 资料标识
    document_id: str,
) -> None:
    """刷新资料图谱计数与徽标状态，口径同索引徽标。

    入参：session、document_id。返回值：无。
    """
    document = await session.get(Document, document_id)
    if document is None or not document.current_version_id:
        return
    result = await session.execute(
        select(DocumentElement.graph_status, func.count())
        .where(
            DocumentElement.document_id == document_id,
            DocumentElement.document_version_id == document.current_version_id,
            DocumentElement.deleted_at.is_(None),
        )
        .group_by(DocumentElement.graph_status)
    )
    counts = {row[0]: row[1] for row in result.all()}
    total = sum(counts.values())
    done = counts.get("done", 0)
    document.graph_total_count = total
    document.graph_done_count = done
    if total and done == total:
        document.graph_status = "done"
    elif counts.get("failed"):
        document.graph_status = "failed"
    elif counts.get("extracting"):
        document.graph_status = "extracting"
    else:
        document.graph_status = "pending"
    document.updated_at = _now()


async def _extract_graph_chunk(
    # 公司指定大模型行
    model: ModelConfig,
    # 合并块条目：element 与 text
    chunk: list[dict],
    # 并发信号量，限制同时调用模型数
    semaphore: asyncio.Semaphore,
) -> tuple[dict, dict]:
    """抽取一个合并块，失败拆半重试且保留成功一半。

    入参：model、chunk、semaphore。
    返回值：(归属结果字典, 失败字典)，失败字典为元素标识
    到 (分类代码, 错误消息, 是否可重试)。旧口径拆半用
    gather 不隔离，一半单元素毒块抛错会把另一半已成功
    的元素整块标记 failed（存量 1677 failed 的放大器）；
    现在一半成功一半失败只标记失败元素。不可重试失败
    （鉴权等）不拆块，直接标记整块等管理员修配置。
    """
    # 合并文本：相邻元素以空行分隔，证据子串校验对合并文本
    merged_text = "\n\n".join(entry["text"] for entry in chunk)
    try:
        async with semaphore:
            payload = await _extract_graph_payload(model, merged_text)
        entities, relations = validate_graph_extraction(
            payload, merged_text, settings.graph_confidence_threshold
        )
        return attribute_graph_extraction(entities, relations, chunk), {}
    except Exception as exc:  # noqa: BLE001 分类后决定拆或标记
        code, retryable = classify_graph_error(exc)
        # 单元素或不可重试：标记本块全部元素（同元素多片去重）
        if len(chunk) <= 1 or not retryable:
            failures = {
                entry["element"].id: (code, str(exc)[:500], retryable)
                for entry in chunk
            }
            return {}, failures
        # 拆半重试，两半隔离：一半失败不拖垮另一半成功结果
        middle = len(chunk) // 2
        outcomes = await asyncio.gather(
            _extract_graph_chunk(model, chunk[:middle], semaphore),
            _extract_graph_chunk(model, chunk[middle:], semaphore),
            return_exceptions=True,
        )
        merged: dict[str, tuple[list[dict], list[dict]]] = {}
        failures: dict[str, tuple[str, str, bool]] = {}
        for half, outcome in zip(
            (chunk[:middle], chunk[middle:]), outcomes
        ):
            if isinstance(outcome, Exception):
                # 理论上子调用已自理失败，这里兜底分类标记
                code, retryable = classify_graph_error(outcome)
                for entry in half:
                    failures[entry["element"].id] = (
                        code, str(outcome)[:500], retryable)
                continue
            part_results, part_failures = outcome
            failures.update(part_failures)
            for element_id, (entities, relations) in part_results.items():
                if element_id in merged:
                    merged[element_id][0].extend(entities)
                    merged[element_id][1].extend(relations)
                else:
                    merged[element_id] = (list(entities), list(relations))
        return merged, failures


async def process_graph_batch(
    # 数据库会话
    session: AsyncSession,
) -> dict:
    """处理一批待抽取元素：合并、跳过短元素、并发抽取。

    入参：session。返回值：统计字典，含 busy 标记供循环
    判断有无积压。优化口径（存量 13979 元素逐个串行太慢）：
    同资料相邻元素合并成块一次调用抽多元素；无实体短元素
    直接标记完成不调模型；多块并发调用与模型服务序列上限
    对齐；写图整批共用一个 Neo4j 连接。无公司指定大模型
    或 Neo4j 不可达保持 pending 明示；写图前复查删除，
    迟到结果丢弃不复活。
    """
    if not settings.graph_enabled:
        logger.warning("图抽取跳过：GRAPH_ENABLED 未启用")
        return {"done": 0, "failed": 0, "skipped": 0, "busy": False}
    model = await pick_company_model(session, "chat")
    if model is None:
        logger.warning("图抽取跳过：无公司指定对话模型")
        return {"done": 0, "failed": 0, "skipped": 1, "busy": False}
    if not await neo4j_health():
        logger.warning("图抽取跳过：Neo4j 不可达 uri=%s", settings.neo4j_uri)
        return {"done": 0, "failed": 0, "skipped": 1, "busy": False}
    # 领取口径：pending 全领；failed 只领未达尝试上限且
    # 退避到期的，达到上限停在 failed 不无限重试
    max_attempts = max(1, settings.graph_extract_max_attempts)
    result = await session.execute(
        select(DocumentElement)
        .join(Document, Document.id == DocumentElement.document_id)
        .where(
            or_(
                DocumentElement.graph_status == "pending",
                and_(
                    DocumentElement.graph_status == "failed",
                    DocumentElement.graph_attempt_count < max_attempts,
                    or_(
                        DocumentElement.graph_next_retry_at.is_(None),
                        DocumentElement.graph_next_retry_at <= _now(),
                    ),
                ),
            ),
            DocumentElement.deleted_at.is_(None),
            Document.current_version_id == DocumentElement.document_version_id,
            Document.status == "ready",
            Document.deleted_at.is_(None),
        )
        # pending 优先于 failed：失败元素不堵队头，存量先推进
        .order_by(
            DocumentElement.graph_status.desc(),
            DocumentElement.document_id,
            DocumentElement.sort_order,
        )
        .limit(max(1, settings.graph_extract_batch_size))
    )
    elements = list(result.scalars().all())
    if not elements:
        return {"done": 0, "failed": 0, "skipped": 0, "busy": False}
    # 分流：无实体短元素跳过，其余进合并块
    entries: list[dict] = []
    skipped_elements: list[tuple[DocumentElement, str]] = []
    for element in elements:
        # 抽取文本不截断，超长由合并拆片处理
        text = element_index_text(element)
        reason = graph_skip_reason(
            text, element.element_type,
            settings.graph_extract_min_chars,
        )
        if reason:
            skipped_elements.append((element, reason))
        else:
            entries.append({"element": element, "text": text})
    # 首次元素正常合并；失败重试元素按尝试次数缩小合并块
    # （字符与元素数逐次减半，下限 1000 字/1 元素），输出
    # 截断与解析失败类毒块越重试块越小，不原样重撞
    fresh_entries = [
        entry for entry in entries
        if not entry["element"].graph_attempt_count
    ]
    chunks = build_graph_chunks(
        fresh_entries,
        settings.graph_extract_chunk_max_chars,
        settings.graph_extract_chunk_max_elements,
    )
    retry_by_attempt: dict[int, list[dict]] = {}
    for entry in entries:
        attempts = entry["element"].graph_attempt_count or 0
        if attempts:
            retry_by_attempt.setdefault(attempts, []).append(entry)
    for attempts, retry_entries in sorted(retry_by_attempt.items()):
        shrink = 2 ** min(attempts, 3)
        chunks.extend(build_graph_chunks(
            retry_entries,
            max(1000, settings.graph_extract_chunk_max_chars // shrink),
            max(1, settings.graph_extract_chunk_max_elements // shrink),
        ))
    # 并发上限钳制 1 到 8，防配置误填打爆模型服务
    concurrency = max(1, min(8, settings.graph_extract_concurrency))
    logger.info(
        "图抽取本批元素数=%s 跳过短元素=%s 合并块=%s 并发=%s model=%s",
        len(elements), len(skipped_elements), len(chunks),
        concurrency, model.model_name,
    )
    # 并发抽块：信号量限流，单块失败只记该块元素
    semaphore = asyncio.Semaphore(concurrency)
    chunk_results = await asyncio.gather(
        *(
            _extract_graph_chunk(model, chunk, semaphore)
            for chunk in chunks
        ),
        return_exceptions=True,
    )
    # 按元素汇总各块各片结果；任一片失败整元素失败重试
    aggregated: dict[str, tuple[list[dict], list[dict]]] = {}
    # 失败字典：元素标识到 (分类代码, 错误消息, 是否可重试)
    failed_ids: dict[str, tuple[str, str, bool]] = {}
    for chunk, outcome in zip(chunks, chunk_results):
        if isinstance(outcome, Exception):
            code, retryable = classify_graph_error(outcome)
            logger.warning(
                "图抽取块失败 elements=%s code=%s %s",
                len(chunk), code, outcome,
            )
            for entry in chunk:
                failed_ids[entry["element"].id] = (
                    code, str(outcome)[:500], retryable)
            continue
        chunk_results_map, chunk_failures = outcome
        failed_ids.update(chunk_failures)
        for element_id, (entities, relations) in chunk_results_map.items():
            if element_id in aggregated:
                aggregated[element_id][0].extend(entities)
                aggregated[element_id][1].extend(relations)
            else:
                aggregated[element_id] = (
                    list(entities), list(relations)
                )
    # 汇总去重：超长元素多片结果实体关系可能重复
    for entities, relations in aggregated.values():
        seen_entity_keys: set = set()
        entities[:] = [
            item for item in entities
            if (item["key"], item["type"]) not in seen_entity_keys
            and not seen_entity_keys.add((item["key"], item["type"]))
        ]
        seen_relation_keys: set = set()
        relations[:] = [
            item for item in relations
            if (item["subject"], item["object"], item["relText"])
            not in seen_relation_keys
            and not seen_relation_keys.add(
                (item["subject"], item["object"], item["relText"])
            )
        ]
    # 写图前复查删除：资料已删迟到结果丢弃不写不标记
    document_ids = {element.document_id for element in elements}
    deleted_document_ids: set[str] = set()
    for document_id in document_ids:
        document = await session.get(Document, document_id)
        if document is None or document.deleted_at is not None:
            deleted_document_ids.add(document_id)
    # 组装批量写图条目：抽取成功元素加跳过元素（空图清旧边）
    write_items: list[tuple] = []
    element_by_id = {element.id: element for element in elements}
    for element_id, (entities, relations) in aggregated.items():
        element = element_by_id[element_id]
        if element.document_id in deleted_document_ids:
            continue
        if element_id in failed_ids:
            continue
        write_items.append((
            element.document_id, element.document_version_id,
            element.id, element.page_no or 0,
            element.section_path, element.element_type,
            entities, relations,
        ))
    for element, _reason in skipped_elements:
        if element.document_id in deleted_document_ids:
            continue
        write_items.append((
            element.document_id, element.document_version_id,
            element.id, element.page_no or 0,
            element.section_path, element.element_type,
            [], [],
        ))
    # 整批共用一个 Neo4j 连接写图；逐元素隔离写失败，
    # 一个元素写出错不整批标记 failed
    write_errors: dict[str, str] = {}
    try:
        write_errors = await asyncio.to_thread(
            _write_graph_batch_sync, write_items)
    except Exception as exc:  # noqa: BLE001 写图失败不拖垮 worker
        logger.warning("图抽取批量写图失败 %s", exc)
        write_errors = {
            item[2]: str(exc)[:500] for item in write_items
        }
    if write_errors:
        logger.warning(
            "图抽取写图失败 elements=%s", len(write_errors))
    # 回写元素状态
    done_count = 0
    failed_count = 0
    # 本批失败分类计数，日志与管理员分组统计对齐
    failure_codes: dict[str, int] = {}
    backoff_base = max(0, settings.graph_extract_retry_backoff_seconds)
    for element in elements:
        if element.document_id in deleted_document_ids:
            continue
        # 抽取失败优先，写图失败次之（分类 GRAPH_WRITE 可重试）
        failure = failed_ids.get(element.id)
        if failure is None and element.id in write_errors:
            failure = ("GRAPH_WRITE", write_errors[element.id], True)
        if failure is not None:
            code, message, retryable = failure
            failure_codes[code] = failure_codes.get(code, 0) + 1
            element.graph_status = "failed"
            element.graph_error_code = code
            element.graph_error = message
            # 尝试次数加一；不可重试直接封顶停领等修配置，
            # 可重试按指数退避排下次，达到上限不再领取
            element.graph_attempt_count = (
                (element.graph_attempt_count or 0) + 1
                if retryable else max_attempts
            )
            if retryable and element.graph_attempt_count < max_attempts:
                element.graph_next_retry_at = _now() + timedelta(
                    seconds=backoff_base
                    * (2 ** (element.graph_attempt_count - 1))
                )
            else:
                element.graph_next_retry_at = None
            element.updated_at = _now()
            failed_count += 1
            continue
        entities, relations = aggregated.get(element.id, ([], []))
        element.graph_status = "done"
        element.graph_model = f"{model.id}:{model.model_name}"[:200]
        element.graph_schema_version = GRAPH_SCHEMA_VERSION
        element.graph_error = None
        # 成功清失败分类与重试状态，后续重抽从零计
        element.graph_error_code = None
        element.graph_attempt_count = 0
        element.graph_next_retry_at = None
        element.graph_extracted_at = _now()
        element.graph_entity_count = len(entities)
        element.graph_relation_count = len(relations)
        element.updated_at = _now()
        done_count += 1
    # 跳过元素模型标识记跳过原因，便于审计为何无实体
    for element, reason in skipped_elements:
        if element.graph_status == "done":
            element.graph_model = f"skipped:{reason}"[:200]
    for document_id in document_ids - deleted_document_ids:
        await _refresh_graph_counts(session, document_id)
    await session.commit()
    logger.info(
        "图抽取本批完成 done=%s failed=%s skipped=%s failureCodes=%s",
        done_count, failed_count, len(skipped_elements),
        failure_codes or "-",
    )
    return {
        "done": done_count,
        "failed": failed_count,
        "skipped": len(skipped_elements),
        # 取满一批说明还有积压，循环不等间隔连续处理
        "busy": len(elements) >= max(
            1, settings.graph_extract_batch_size
        ),
    }


async def run_graph_loop() -> None:
    """图抽取 worker 循环：有积压连续处理，空闲才等间隔。"""
    while True:
        # 本轮是否有积压
        busy = False
        try:
            async with async_session_factory() as session:
                outcome = await process_graph_batch(session)
                busy = bool(outcome.get("busy"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("图抽取 worker 本轮失败")
        if not busy:
            await asyncio.sleep(
                max(1, settings.graph_extract_interval_seconds)
            )

"""聊天附件完善解析（chat.attachment_parse）。

图片走视觉模型多模态消息（见 context.build_model_messages
的 attachment_images）；Office/PDF 经 MinerU 独立解析服务
同步解析为 Markdown（含结构化表格），结果只回填本附件
extracted_text 供本会话分析，绝不自动入库企业资料库、
不进向量/图谱索引。长附件按问题做会话内临时检索：
切块后按词面相关性选块进上下文，不再只截头部。
本模块不执行任何附件内容。
"""

# csv：CSV/TSV 表格结构化解析
import csv
# io：文本流包装供 csv 读取
import io
# math：临时检索 IDF 计算
import math
# re：切块与分词
import re
# collections.Counter：词频统计
from collections import Counter
# dataclasses.dataclass：解析结果结构
from dataclasses import dataclass

# httpx：调用 MinerU 适配层内部接口
import httpx

# 全局配置：解析服务地址、共享密钥与超时
from app.core.config import get_settings


@dataclass
class MineruParseResult:
    """MinerU 同步解析结果，供业务层回填附件。"""

    # 是否解析成功
    ok: bool
    # 解析 Markdown 全文，失败为空
    markdown: str
    # 实际解析档位，失败为空
    tier: str
    # 失败原因代码，成功为空
    error_code: str
    # 可展示失败原因，成功为空
    error_message: str


async def parse_via_mineru(
    # 原始文件名，含扩展名供适配层预检选档
    filename: str,
    # 文件原始字节
    data: bytes,
    # 文件 MIME 类型
    mime_type: str,
) -> MineruParseResult:
    """经 MinerU 适配层同步解析 Office/PDF 附件。

    入参：filename 文件名、data 原始字节、mime_type MIME。
    返回值：MineruParseResult；服务不可达、未配密钥或解析
    失败时 ok=False 并给人话原因，绝不假装已解析。
    说明：只调用适配层 /attachments/parse 内部接口（共享
    密钥鉴权），结果不入库、不建索引，仅供本会话使用。
    """
    # 全局配置
    settings = get_settings()
    # 未配共享密钥明确失败，不裸奔调用
    if not settings.parse_service_key:
        return MineruParseResult(
            ok=False, markdown="", tier="",
            error_code="PARSE_SERVICE_NOT_CONFIGURED",
            error_message="解析服务未配置共享密钥，附件暂不能解析。",
        )
    # 适配层同步解析地址
    url = settings.parse_service_url.rstrip("/") + "/attachments/parse"
    try:
        # 同步解析可能较慢，超时按配置（默认 600 秒）
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                float(settings.chat_attachment_parse_timeout_seconds)
            )
        ) as client:
            # multipart 上传原文件，共享密钥走请求头
            response = await client.post(
                url,
                headers={"X-Parse-Service-Key": settings.parse_service_key},
                files={"file": (filename, data, mime_type)},
            )
    except httpx.HTTPError:
        # 连接失败或超时：明示不可用
        return MineruParseResult(
            ok=False, markdown="", tier="",
            error_code="PARSE_SERVICE_UNAVAILABLE",
            error_message="解析服务不可达或解析超时，附件暂未解析。",
        )
    # 非 200 取适配层错误码与文案，不透传原始响应细节
    if response.status_code != 200:
        try:
            # 适配层统一 Error 结构
            payload = response.json()
        except ValueError:
            payload = {}
        return MineruParseResult(
            ok=False, markdown="", tier="",
            error_code=str(payload.get("code") or "PARSE_FAILED"),
            error_message=str(
                payload.get("message") or "附件解析失败。"
            )[:500],
        )
    try:
        # 成功载荷：markdown 与实际档位
        payload = response.json()
    except ValueError:
        payload = {}
    # 解析 Markdown 全文
    markdown = str(payload.get("markdown") or "")
    # 空结果按失败处理，不写空文本冒充完成
    if not markdown.strip():
        return MineruParseResult(
            ok=False, markdown="", tier=str(payload.get("tier") or ""),
            error_code="PARSE_EMPTY",
            error_message="附件解析结果为空，暂不能分析其内容。",
        )
    return MineruParseResult(
        ok=True, markdown=markdown,
        tier=str(payload.get("tier") or ""),
        error_code="", error_message="",
    )


def structure_table_text(
    # 文件名，用于判定 csv/tsv
    filename: str,
    # 已提取文本
    text: str,
) -> str:
    """把 CSV/TSV 文本结构化为 Markdown 表格加规模说明。

    入参：filename 文件名、text 提取文本。
    返回值：结构化文本；非表格文件或解析失败原样返回。
    说明：表头、行列规模先行，数据行转 Markdown 表格，
    模型按行列对应关系读数，不靠逗号猜列。
    """
    # 扩展名小写
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    # 只处理 csv/tsv，其余原样
    if extension not in ("csv", "tsv") or not text.strip():
        return text
    # 分隔符按扩展名
    delimiter = "\t" if extension == "tsv" else ","
    try:
        # 解析全部行，跳过全空行
        rows = [
            row for row in csv.reader(io.StringIO(text), delimiter=delimiter)
            if any(cell.strip() for cell in row)
        ]
    except csv.Error:
        # 解析失败原样返回，不丢内容
        return text
    # 无数据行原样返回
    if not rows:
        return text
    # 列数取最大行宽，短行补空对齐
    width = max(len(row) for row in rows)
    # 单元格清洗：竖线与换行会破坏表格结构
    def clean(cell: str) -> str:
        """清洗单个单元格。入参 cell 原值，返回安全文本。"""
        return cell.strip().replace("|", "｜").replace("\n", " ")
    # 表头行（首行）
    header = [clean(cell) or f"列{i + 1}" for i, cell in enumerate(
        rows[0] + [""] * (width - len(rows[0]))
    )]
    # Markdown 表格行
    lines = [
        f"[表格结构化：共 {len(rows) - 1} 行数据、{width} 列，"
        f"表头为 {'、'.join(header)}]",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    # 数据行逐行转表格
    for row in rows[1:]:
        cells = [clean(cell) for cell in row + [""] * (width - len(row))]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def chunk_attachment_text(
    # 附件全文（Markdown 或提取文本）
    text: str,
    # 单块目标最大字符数
    max_chars: int = 1200,
) -> list[str]:
    """把附件全文切成可检索块，表格行与标题不切碎。

    入参：text 全文、max_chars 单块上限。
    返回值：块文本列表，顺序与原文一致。
    说明：按空行分段累积；Markdown 表格整表尽量同块，
    超长表格按行拆但每块保留表头行，防数值丢列名。
    """
    # 空文本无块
    if not text.strip():
        return []
    # 段落切分（空行分隔）
    paragraphs = re.split(r"\n\s*\n", text.strip())
    # 结果块与当前累积
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        # 段落本身超长：按行再拆（表格行级）
        pieces = (
            _split_long_block(paragraph, max_chars)
            if len(paragraph) > max_chars else [paragraph]
        )
        for piece in pieces:
            # 累积未超限则合并，减少碎块
            if current and len(current) + len(piece) + 2 <= max_chars:
                current = current + "\n\n" + piece
            else:
                # 当前块落盘， piece 起新块
                if current:
                    chunks.append(current)
                current = piece
    # 尾块落盘
    if current:
        chunks.append(current)
    return chunks


def _split_long_block(
    # 超长段落文本
    block: str,
    # 单块最大字符数
    max_chars: int,
) -> list[str]:
    """按行拆超长段落，Markdown 表格每块保留表头。

    入参：block 段落、max_chars 上限。返回值：子块列表。
    """
    # 逐行拆分
    lines = block.splitlines()
    # 表头识别：首行竖线表格且次行为分隔行
    header_lines: list[str] = []
    if (
        len(lines) >= 2
        and lines[0].strip().startswith("|")
        and re.fullmatch(r"[|\s:\-]+", lines[1].strip())
    ):
        header_lines = lines[:2]
        lines = lines[2:]
    # 表头占字符，子块预算扣除
    header_text = "\n".join(header_lines)
    budget = max(200, max_chars - len(header_text) - 1)
    # 子块累积
    pieces: list[str] = []
    current = ""
    for line in lines:
        # 单行超预算硬切（长行无结构可保）
        while len(line) > budget:
            if current:
                pieces.append(current)
                current = ""
            pieces.append(line[:budget])
            line = line[budget:]
        if current and len(current) + len(line) + 1 > budget:
            pieces.append(current)
            current = line
        else:
            current = current + "\n" + line if current else line
    if current:
        pieces.append(current)
    # 每块拼回表头，数值行不丢列名
    if header_text:
        return [header_text + "\n" + piece for piece in pieces]
    return pieces


def _tokens(
    # 待分词文本
    text: str,
) -> list[str]:
    """轻量分词：英文数字词加中文二元组。

    入参：text 文本。返回值：词元列表。
    说明：会话内临时检索不依赖分词模型，中文二元组
    足够区分主题词；型号等字母数字串整词保留。
    """
    # 小写后提取字母数字词（含连字符型号）
    words = re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", text.lower())
    # 中文连续串切二元组
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(run) == 1:
            words.append(run)
        else:
            words.extend(run[i:i + 2] for i in range(len(run) - 1))
    return words


def select_relevant_chunks(
    # 用户当前问题
    question: str,
    # 附件全文
    text: str,
    # 选块总字符预算
    budget_chars: int,
) -> tuple[str, bool]:
    """会话内临时检索：按问题相关性从长附件选块。

    入参：question 问题、text 附件全文、budget_chars 预算。
    返回值：(选块拼接文本, 是否只选了部分)。
    说明：全文在预算内原样返回；超预算时 BM25 式打分
    （词频饱和加 IDF）选块，首块（标题/表头上下文）
    必带，选中块按原文顺序拼接并标注省略；不入库、
    不建持久索引，会话外不可见。
    """
    # 全文不超预算直接用全文
    if len(text) <= budget_chars:
        return text, False
    # 切块：块大小随预算收紧，防首块吃满预算选不到相关块
    chunks = chunk_attachment_text(
        text, max_chars=max(300, min(1200, budget_chars // 4))
    )
    # 无块或单块超预算：头部截断兜底
    if len(chunks) <= 1:
        return text[:budget_chars], True
    # 问题词元集合
    query_tokens = set(_tokens(question))
    # 每块词频
    chunk_counts = [Counter(_tokens(chunk)) for chunk in chunks]
    # 文档频率：词出现在几块
    doc_freq: Counter = Counter()
    for counts in chunk_counts:
        doc_freq.update(counts.keys())
    # 块总数
    total = len(chunks)
    # 逐块打分：问题词命中按 IDF 加权、词频饱和
    scores: list[float] = []
    for counts in chunk_counts:
        score = 0.0
        for token in query_tokens:
            # 该词在本块词频
            freq = counts.get(token, 0)
            if freq:
                # IDF：越稀有越重要
                idf = math.log(1 + total / (1 + doc_freq[token]))
                score += idf * freq / (freq + 1.5)
        scores.append(score)
    # 选块：首块必带（标题与结构上下文），其余按分降序
    selected: set[int] = {0}
    used = len(chunks[0])
    for index in sorted(range(1, total), key=lambda i: -scores[i]):
        # 零分块不选，防无关内容占预算
        if scores[index] <= 0:
            break
        # 预算内才选
        if used + len(chunks[index]) + 2 <= budget_chars:
            selected.add(index)
            used += len(chunks[index]) + 2
    # 一块都没选中（问题与附件词面无关）：退回头部并标注
    if len(selected) == 1 and scores[0] <= 0:
        return text[:budget_chars], True
    # 按原文顺序拼接，块间标注省略
    parts: list[str] = []
    previous = -1
    for index in sorted(selected):
        if previous >= 0 and index > previous + 1:
            parts.append("[…中间部分与问题相关性较低，已省略…]")
        parts.append(chunks[index])
        previous = index
    return "\n\n".join(parts), len(selected) < total

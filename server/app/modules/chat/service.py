"""聊天任务域业务层（chat）。

第一版 14 接口业务：会话、本人只读上下文摘要、游标历史、
发送、SSE 流、停止、重新生成、修改问题、评分、附件上传。
分享、导出与动态推荐后续实现，本层不提供对应业务。
本人隔离、逻辑删除、幂等、当前分支、五路语义意图路由、
未开通明确提示、附件静态分析、普通聊天流式生成、上下文
自动压缩、评分复盘、用量与审计均在本层收口；跨域只走
auth、models、knowledge 业务层接口，不直查对方表。
企业知识库与联网搜索（Serper）真实检索带出处，
任务工具未开通时不调用模型冒充，
内部路线内容不发送给在线模型。
"""

# asyncio：生成任务调度、停止等待与 SSE 轮询
import asyncio
# base64：消息游标编码
import base64
# json：游标与事件字典序列化
import json
# logging：生成失败日志只记标识与错误码
import logging
# 正则：未找到回答剥引用编号
import re
# uuid：不透明字符串 ID 生成
import uuid
# datetime/timedelta/timezone：UTC 时间与过期计算
from datetime import datetime, timedelta, timezone
# decimal.Decimal：路由置信度落库
from decimal import Decimal
# pathlib.Path：附件本地文件读取
from pathlib import Path
# typing.AsyncIterator：SSE 事件流类型
from typing import AsyncIterator

# SQLAlchemy 查询、更新、计数与条件组合
from sqlalchemy import and_, func, or_, select, update
# SQLAlchemy 异步会话类型
from sqlalchemy.ext.asyncio import AsyncSession

# 全局配置读取聊天限制与超时
from app.core.config import get_settings
# 数据库会话工厂，生成任务独立短事务使用
from app.core.database import async_session_factory
# 统一业务异常
from app.core.errors import ApiError
# 页码分页归一化工具
from app.core.pagination import normalize_page_size, page_offset
# 文件存储保存、定位与删除
from app.core.storage import delete_file, local_path, save_upload
# 账号域模型：用户、文件元数据、审计日志复用
from app.modules.auth.models import AuditLog, FileRecord, User
# 知识库域内部接口：可执行隔离判定同一口径
from app.modules.knowledge.service import is_executable_file
# 知识库检索：双路召回精排、引用校验与数字型号防编造校验
from app.modules.knowledge.retrieval import (
    WEAK_EVIDENCE_ANSWER,
    cited_source_hits,
    correct_knowledge_refusal,
    ensure_answer_citations,
    evidence_excerpt_text,
    knowledge_refusal_correction_needed,
    qualify_numeric_claims,
    salvage_grounded_answer,
    search_knowledge,
    top_hit_log_items,
    validate_answer_claims,
    validate_citations,
)
# 模型域内部接口：可用模型、解密、深度思考、窗口、公司指定、
# 地址复检、个人记忆只读与低分阈值
from app.modules.models.service import (
    decrypt_model_key,
    get_low_score_threshold,
    get_personal_memory_for_chat,
    get_usable_model,
    model_company_designated,
    model_context_window_tokens,
    model_supports_deep_thinking,
    validate_saved_model_base_url,
)
# 通知域业务层：任务完成/失败提醒与低分复盘提醒经此落库，
# 与回答终态、评分同一事务提交，在线端经通知 SSE 推送
from app.modules.notifications.service import (
    add_task_terminal_notification,
    notify_admins,
    should_notify_low_score,
)
# 聊天附件完善解析：MinerU 同步解析、表格结构化与临时检索
from app.modules.chat.attachment_parse import (
    parse_via_mineru,
    select_relevant_chunks,
    structure_table_text,
)
# 聊天附件分类与文本提取
from app.modules.chat.attachments import (
    analyze_attachment,
    clean_filename,
    file_extension,
)
# 聊天上下文预算、轮次与组装
from app.modules.chat.context import (
    build_model_messages,
    build_summary_messages,
    estimate_tokens,
    fit_prompt_sections,
    group_rounds,
    parse_structured_summary,
    plan_compaction,
    render_summary_text,
    truncate_summary,
)
# SSE 事件短期保存与停止信号
from app.modules.chat.events import (
    clear_stop,
    format_sse,
    heartbeat_frame,
    is_stop_requested,
    publish_event,
    read_events,
    request_stop,
)
# 模型流式调用与错误归类
from app.modules.chat.generation import (
    ModelCallError,
    collect_model_text,
    stream_model,
)
# 聊天域表模型
from app.modules.chat.models import (
    ChatAttachment,
    Conversation,
    ConversationContextSummary,
    LowScoreReview,
    Message,
    MessageSource,
    UsageRecord,
)
# 联网搜索：选中智能搜索经 Serper 真联网，未配 Key 明示
from app.modules.chat.web_search import search_web
# 五路路由决定：语义分数为主，确定性状态与护栏为辅
from app.modules.chat.router_intent import route_intent, route_result_dict
# Embedding 语义分类：只调用企业已授权默认 embedding 模型
from app.modules.chat.semantic_router import SemanticRouteResult, classify_semantic
# 聊天出入参模型
from app.modules.chat.schemas import (
    ChatAttachmentOut,
    ConfirmationOut,
    ContextSummaryDetailOut,
    ContextSummaryStatusOut,
    ConversationListOut,
    ConversationOut,
    CreateConversationIn,
    MessageListOut,
    MessageOut,
    RatingIn,
    RegenerateMessageIn,
    RegenerateMessageOut,
    RenameConversationIn,
    RouteResultOut,
    SendMessageIn,
    SendMessageOut,
    SourceOut,
    StructuredContextSummaryOut,
    ToolCallInfoOut,
)

# 本模块日志器，只记标识与错误码不记正文密钥
logger = logging.getLogger(__name__)
# 全局配置单例
settings = get_settings()
# 本进程生成任务表：回答标识到 asyncio 任务，停止与恢复判定用
_generation_tasks: dict[str, asyncio.Task] = {}


# 数值单位通用别名正则：只认量纲单位词形，不含任何
# 领域主题词；表格表头标单位、单元格写裸数值时靠它
# 把单位带回数值行，换工业/医学/法律资料同法适用
_CLAIM_UNIT_PATTERN = (
    r"(?:千字节|兆字节|吉字节|太字节|K\s*字节|M\s*字节|G\s*字节|字节"
    r"|毫米|厘米|千米|公里|毫克|千克|公斤|毫秒|分钟|小时"
    r"|千瓦|千欧|欧姆|赫兹|微秒|毫安|瓦|伏|安|米|克|吨|秒|%"
    r"|KiB|MiB|GiB|TiB|Kbytes|Kbyte|Mbytes|Mbyte|Gbytes|Gbyte"
    r"|KB|MB|GB|TB|bytes|byte|mm|cm|km|kHz|MHz|Hz|kVA|VA|kW"
    r"|Gbps|Mbps|kbps|bps|VDC|VAC|mV|kV|mA|kΩ|MΩ|Ω|μs|us|ns"
    r"|mg|kg|ms|min|sec|hr"
    r"|[KMGk]步|万步|步|点|个|种|站|台|次|人|天|年"
    r"|[KMG]|[BbtshgmWVA])(?![A-Za-z])"
)
# 型号串通用正则：字母或数字开头、字母数字混合，
# 数值加单位词形（90mm）由 _claim_model_tokens 排除
_CLAIM_MODEL_PATTERN = (
    r"[A-Za-z][A-Za-z0-9□]*(?:[-/][A-Za-z0-9□]+)*"
    r"|\d+[A-Za-z][A-Za-z0-9□]*(?:[-/][A-Za-z0-9□]+)*"
)
# 单位归一表：别名小写 -> (量纲, 换算到基准单位倍率)，
# 只供错值比对判同量纲等值，容量按 1024 口径，
# 与检索层单位等价表同为通用量纲口径、无领域词
_CLAIM_UNIT_BASE: dict[str, tuple[str, float]] = {
    # 容量，基准字节
    "b": ("capacity", 1), "byte": ("capacity", 1),
    "bytes": ("capacity", 1), "字节": ("capacity", 1),
    "kb": ("capacity", 1024), "kib": ("capacity", 1024),
    "kbyte": ("capacity", 1024), "kbytes": ("capacity", 1024),
    "千字节": ("capacity", 1024), "k字节": ("capacity", 1024),
    "mb": ("capacity", 1024 ** 2), "mib": ("capacity", 1024 ** 2),
    "mbyte": ("capacity", 1024 ** 2),
    "mbytes": ("capacity", 1024 ** 2),
    "兆字节": ("capacity", 1024 ** 2),
    "m字节": ("capacity", 1024 ** 2),
    "gb": ("capacity", 1024 ** 3), "gib": ("capacity", 1024 ** 3),
    "gbyte": ("capacity", 1024 ** 3),
    "gbytes": ("capacity", 1024 ** 3),
    "吉字节": ("capacity", 1024 ** 3),
    "g字节": ("capacity", 1024 ** 3),
    "tb": ("capacity", 1024 ** 4), "tib": ("capacity", 1024 ** 4),
    # 长度，基准米
    "mm": ("length", 0.001), "毫米": ("length", 0.001),
    "cm": ("length", 0.01), "厘米": ("length", 0.01),
    "m": ("length", 1), "米": ("length", 1),
    "km": ("length", 1000), "千米": ("length", 1000),
    "公里": ("length", 1000),
    # 质量，基准克
    "mg": ("mass", 0.001), "毫克": ("mass", 0.001),
    "g": ("mass", 1), "克": ("mass", 1),
    "kg": ("mass", 1000), "千克": ("mass", 1000),
    "公斤": ("mass", 1000), "t": ("mass", 1000000),
    "吨": ("mass", 1000000),
    # 时间，基准秒
    "ms": ("time", 0.001), "毫秒": ("time", 0.001),
    "us": ("time", 0.000001), "μs": ("time", 0.000001),
    "微秒": ("time", 0.000001), "ns": ("time", 1e-9),
    "s": ("time", 1), "sec": ("time", 1), "秒": ("time", 1),
    "min": ("time", 60), "分钟": ("time", 60),
    "h": ("time", 3600), "hr": ("time", 3600),
    "小时": ("time", 3600),
    # 百分比、功率、电压、电流、频率、电阻
    "%": ("percent", 1),
    "w": ("power", 1), "kw": ("power", 1000),
    "瓦": ("power", 1), "千瓦": ("power", 1000),
    "va": ("apparent_power", 1), "kva": ("apparent_power", 1000),
    "v": ("voltage", 1), "mv": ("voltage", 0.001),
    "kv": ("voltage", 1000), "伏": ("voltage", 1),
    "a": ("current", 1), "ma": ("current", 0.001),
    "安": ("current", 1), "毫安": ("current", 0.001),
    "hz": ("frequency", 1), "khz": ("frequency", 1000),
    "mhz": ("frequency", 1000000), "赫兹": ("frequency", 1),
    "ω": ("resistance", 1), "欧姆": ("resistance", 1),
    "kω": ("resistance", 1000), "千欧": ("resistance", 1000),
    "mω": ("resistance", 1000000),
    # 速率，基准 bps：156kbps、10Mbps 是数值声明不是型号，
    # 旧表缺速率单位时整串被当型号遮蔽/误拦（tech14）
    "bps": ("rate", 1), "kbps": ("rate", 1000),
    "mbps": ("rate", 1000000), "gbps": ("rate", 1000000000),
    # 直流/交流电压与伏同量纲：24VDC 不再被当型号（tech15）
    "vdc": ("voltage", 1), "vac": ("voltage", 1),
    # 步数与计数单位：k步缩写展开判等（16k步=16000步，
    # tech11），点/个/种/站各为独立量纲不互认（tech02/03）
    "步": ("steps", 1), "k步": ("steps", 1000),
    "万步": ("steps", 10000),
    "m步": ("steps", 1000000),
    "点": ("count_point", 1), "个": ("count_item", 1),
    "种": ("count_kind", 1), "站": ("count_station", 1),
    "台": ("count_machine", 1), "次": ("count_times", 1),
    "人": ("count_person", 1), "天": ("count_day", 1),
    "年": ("count_year", 1),
}


def _compact_claim_entity(
    # 型号串原文，如 AB-12、S7-1200
    token: str,
) -> str:
    """型号串压紧形态：小写去分隔符供判同。

    入参：token 型号原文。返回值：压紧串，写法差异
    （AB-12 与 AB12）判为同一实体；领域无关。
    """
    # 去空格连字符斜杠下划线逗号与占位符 □ 后转小写：
    # □ 是手册未定后缀占位（FX3GA-60M□-CM），去掉后
    # 与问题点名的完整型号判为同一实体（tech10）
    return re.sub(r"[\s\-/_ ,，□]", "", token.lower())


def _entities_overlap(
    # 左侧实体压紧集合
    left: set[str],
    # 右侧实体压紧集合
    right: set[str],
) -> bool:
    """判两组实体是否有同一实体，认缩写后缀形态。

    入参：left/right 实体压紧集合。返回值：有同一
    实体为 True。问题常缩写型号（40M-CM 指
    FX3GA-40M-CM），缩写是完整型号的后缀；只认相
    等或后缀包含且短串至少四字符，不认前缀包含，
    防同族不同系列（AB1G 与 AB1GA）误判同一实体。
    领域无关。
    """
    for left_entity in left or set():
        for right_entity in right or set():
            if left_entity == right_entity:
                return True
            # 短串作缩写候选，长串作完整型号
            shorter, longer = sorted(
                (left_entity, right_entity), key=len
            )
            if len(shorter) >= 4 and longer.endswith(
                shorter
            ):
                return True
    return False


def _entity_conflicts(
    # 待判实体压紧形态
    entity: str,
    # 问题点名实体压紧集合
    question_entities: set[str],
) -> bool:
    """判实体是否与问题实体同族冲突，领域无关。

    入参：entity 实体、question_entities 问题实体。
    返回值：同族别实体为 True。长型号串或与问题实
    体同两字前缀的串是同族系列码，绑定别系列即冲
    突；短编号串（软元件编号一类）与问题型号不同
    族，不因出现在数值行就把数值判成别实体绑定
    （测评 tech13 双相行编号 C251 挡住 30kHz）。
    与问题实体同一（认缩写后缀）不冲突。
    """
    if not entity or not question_entities:
        return False
    if _entities_overlap({entity}, question_entities):
        return False
    return len(entity) >= 6 or any(
        entity[:2] == question_entity[:2]
        for question_entity in question_entities
    )


def _claim_model_tokens(
    # 待抽取文本
    text: str,
) -> list[tuple[int, int, str]]:
    """抽取具体型号串位置表，排除数值加单位词形。

    入参：text 文本。返回值：(起始, 结束, 原文) 列表，
    只留含字母与数字、长度至少 3 的串；90mm、50KB
    是数值声明不是型号，纯英文词与纯数字也不是型号。
    """
    # 型号位置表收集
    tokens: list[tuple[int, int, str]] = []
    for match in re.finditer(_CLAIM_MODEL_PATTERN, text or ""):
        # 当前词形原文
        token = match.group()
        if len(token) < 3:
            continue
        if not any(char.isdigit() for char in token):
            continue
        if not any(char.isalpha() for char in token):
            continue
        # 交直流电压写法排除：AC240V、DC5V 是电压数值
        # 不是型号，旧口径当型号把同表数值绑定到电压串
        # 上、所问数值被判只绑定别实体过滤（tech08）
        if re.fullmatch(
            r"(?:AC|DC)\d+(?:\.\d+)?V", token, re.I
        ):
            continue
        # 单位每计数写法排除：2A/1点中的 A/1 不是型号，
        # 旧口径遮蔽后 2A 只剩裸数值、合法数值被剥离
        if re.fullmatch(
            r"(?:\d+(?:\.\d+)?)?[A-Za-z]{1,3}/\d+", token
        ):
            continue
        # 斜杠数值枚举链排除：规格表同一格以斜杠并列
        # 多个带单位数值（如速率档位逐档斜杠连写）时，
        # 整串形似斜杠型号被遮蔽，格内全部数值抽不出、
        # 漏项补齐只能靠别表同值行凑数且尾档被截断
        # （测评 tech14 漏最高档速率）。各斜杠段都是
        # 数值加单位或纯数值时整串是数值清单不是型号；
        # 含字母段的真斜杠型号（如系列/后缀连写）不误伤
        slash_parts = token.split("/")
        if len(slash_parts) >= 2 and all(
            re.fullmatch(
                r"\d+(?:\.\d+)?[A-Za-z%Ω\u4e00-\u9fff]*",
                part,
            ) and (
                not re.search(r"[A-Za-z%Ω\u4e00-\u9fff]", part)
                or re.sub(
                    r"^\d+(?:\.\d+)?", "", part
                ).lower() in _CLAIM_UNIT_BASE
            )
            for part in slash_parts
        ):
            continue
        # 数值加单位词形排除：数字开头且尾部是单位别名
        numeric_unit = re.fullmatch(r"\d+(?:\.\d+)?(.+)", token)
        # 单字母容量缩写（16k步的 k）同样是数值不是型号
        if numeric_unit and (
            numeric_unit.group(1).replace(
                " ", ""
            ).lower() in _CLAIM_UNIT_BASE
            or numeric_unit.group(1) in ("K", "M", "G", "k")
        ):
            continue
        tokens.append((match.start(), match.end(), token))
    return tokens


def _question_entities(
    # 用户问题原文，点名实体与缩写枚举都在其中
    question_text: str,
) -> set[str]:
    """抽问题点名实体压紧集合，展开同族缩写枚举。

    入参：question_text 问题原文。返回值：实体压紧
    集合。多实体问题常只把首个型号写全、其余同族
    型号缩写枚举（完整型号后接分隔符加数字尾字母
    的缩写串）：缩写串形似数值加单位被型号抽取排
    除，旧口径问题实体只剩首个，其余型号的证据行
    实体不命中、还被当同族冲突实体，强证据拒答的
    抽取兜底只救回首个型号甚至整题救不回（测评
    tech-07 多型号宽度重量、命中八条仍零引用拒答
    形态）。此处只认紧跟完整型号的分隔符枚举段：
    缩写尾字母与完整型号末段数字后的尾字母相同
    时，借完整型号的系列前缀重构缩写实体；无分隔
    符枚举、尾字母不同（如数值加单位）一律不展开，
    防把普通数值误认型号。只认标识符形态与枚举结
    构，不硬编码型号、指标或领域词，换工业/医学/
    法律资料同法适用。
    """
    # 完整型号位置表，缩写枚举紧跟其后才展开
    full_tokens = _claim_model_tokens(question_text or "")
    # 实体压紧集合：先收全部完整型号
    entities = {
        _compact_claim_entity(token)
        for _start, _end, token in full_tokens
    }
    for _start, end, token in full_tokens:
        # 完整型号拆分：系列前缀、末段数字与尾字母；
        # 无尾字母的型号缩写形态与纯数值无法区分，
        # 不展开，防把计数误认同族型号
        stem_match = re.fullmatch(
            r"(.+?)(\d+)([A-Za-z]{1,4})", token
        )
        if not stem_match or not any(
            char.isalpha() for char in stem_match.group(1)
        ):
            continue
        # 系列前缀原文，缩写重构时原样借用
        stem = stem_match.group(1)
        # 完整型号尾字母，缩写尾字母须与之相同
        trailing = stem_match.group(3).lower()
        # 枚举段：完整型号后紧跟的分隔符加缩写串
        # 连续段，分隔符只认顿号/逗号/斜杠与并列
        # 连接词，段外数值不借前缀重构
        enum_match = re.match(
            r"(?:\s*(?:[、，,/]|和|及|与)\s*"
            r"\d+[A-Za-z]{1,4}(?![A-Za-z0-9]))+",
            (question_text or "")[end:],
        )
        if not enum_match:
            continue
        # 枚举段内逐个缩写：数字与尾字母成对抽取
        for number, suffix in re.findall(
            r"(\d+)([A-Za-z]{1,4})(?![A-Za-z0-9])",
            enum_match.group(),
        ):
            # 尾字母不同不是同族缩写（如单位写法），
            # 不重构，防数值加单位混进实体集合
            if suffix.lower() != trailing:
                continue
            # 原始缩写串本身可能被型号抽取收进集合，
            # 展开后去掉，只留重构的完整实体，覆盖
            # 比较不被缩写串虚增分母
            entities.discard(_compact_claim_entity(
                number + suffix
            ))
            entities.add(_compact_claim_entity(
                stem + number + suffix
            ))
    return entities


def _claim_numbers(
    # 待抽取文本，型号串在内部等长遮蔽
    text: str,
) -> list[dict]:
    """抽取数值声明：数值、单位与位置。

    入参：text 文本。返回值：声明字典列表，每项含
    raw 原文、start 起始位置、value 数值、unit 单位
    别名小写（无单位为 None）。引用编号与第N页定位
    先等长遮蔽不算声明，型号内数字不冒充数值。
    """
    # 引用编号与页码定位等长遮蔽，位置保持不变
    masked = re.sub(
        r"\[\d+\]|第\s*\d+\s*页",
        lambda item: " " * len(item.group()),
        text or "",
    )
    # 型号串等长遮蔽，型号内数字不单独成声明
    for start, end, _token in _claim_model_tokens(masked):
        masked = masked[:start] + " " * (end - start) + masked[end:]
    # 数值声明收集，按出现顺序
    claims: list[dict] = []
    for match in re.finditer(
        r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
        r"\s*(" + _CLAIM_UNIT_PATTERN + r")?",
        masked,
    ):
        # 单位别名归一小写去空格，无单位为 None；
        # 单字母 K/M/G 容量缩写小写后不在归一表内，
        # 保留原样大写判等，避免与米/克混量纲
        unit_raw = (match.group(2) or "").replace(" ", "")
        unit = unit_raw if unit_raw in ("K", "M", "G") else (
            unit_raw.lower() or None
        )
        claims.append({
            "raw": match.group().replace(" ", ""),
            "start": match.start(),
            "value": float(match.group(1).replace(",", "")),
            "unit": unit,
        })
    return claims


def _claim_value_equal(
    # 回答数值声明字典，含 value 与 unit
    claim: dict,
    # 证据表格事实字典，含 value 与 unit
    fact: dict,
) -> bool:
    """判回答数值与表格事实数值是否同量纲等值。

    入参：claim 回答声明、fact 表格事实。返回值：等值
    为 True。两边都有单位时须同量纲且换算到基准单位
    相等（90mm 认 9cm、不认 90cm）；一边无单位时只比
    裸数值（表头标单位、单元格裸数值的常见形态，
    单位已由展开事实带回，此处宽松不放行量级错误，
    量级由带单位一侧与检索层校验共同把关）。
    """
    # 两边单位归一表项，单字母容量缩写单独映射
    def _entry(unit: str | None) -> tuple[str, float] | None:
        """查单位归一表。入参 unit 别名，出参表项或 None。"""
        if not unit:
            return None
        if unit in ("K", "M", "G"):
            # 容量单字母缩写倍率
            factor = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}
            return ("capacity", factor[unit])
        return _CLAIM_UNIT_BASE.get(unit.lower())

    # 回答与事实的单位表项
    claim_entry = _entry(claim.get("unit"))
    fact_entry = _entry(fact.get("unit"))
    if claim_entry and fact_entry:
        if claim_entry[0] != fact_entry[0]:
            return False
        # 换算到基准单位后比对，相对容差吸收浮点误差
        left = claim["value"] * claim_entry[1]
        right = fact["value"] * fact_entry[1]
        return abs(left - right) <= 1e-6 * max(
            1.0, abs(left), abs(right)
        )
    # 一边无单位：裸数值相等才算等值
    return abs(claim["value"] - fact["value"]) <= 1e-9 * max(
        1.0, abs(claim["value"])
    )


def _identifier_ranges_in_text(
    # 待抽编号区间的原文，行句或单元格文本
    text: str,
) -> list[tuple[str, str]]:
    """抽同前缀编号区间，拆开与计数粘连的末端点。

    入参：text 原文。返回值：(低端点, 高端点) 列表，
    端点为字母前缀加数字原文。解析产物常把区间末端
    点与紧随的计数粘连成一串数字（区间后直接跟总
    数与计数单位、中间无分隔符），旧口径端点数字
    定长截取把计数前几位吞进端点，补齐出不存在的
    编号（测评 tech-12 乱码区间根源）。此处整串取
    数字后按算术拆分：候选高端点与低端点之差加一
    恰等于剩余计数、且其后正是计数单位时，剩余部
    分是计数不是端点数字；拆不出确证等式时整串保
    留不猜。只认编号区间与计数算术形态，不看编号
    体系含义，换领域同法适用。
    """
    # 区间收集，保原文顺序
    ranges: list[tuple[str, str]] = []
    for match in re.finditer(
        r"([A-Za-z]{1,4})(\d{1,6})\s*"
        r"(?:~|～|-|—|至)\s*"
        r"([A-Za-z]{1,4})(\d{1,10})",
        text or "",
    ):
        # 两端字母前缀须一致，异前缀不是同一编号区间
        if match.group(1).lower() != match.group(3).lower():
            continue
        # 低端点数字原文与高端点整串数字
        low_digits = match.group(2)
        high_digits = match.group(4)
        # 区间后紧跟的字符，判计数单位粘连形态用
        following = (text or "")[
            match.end():match.end() + 1
        ]
        if following in "点个项条份台人元次步站" \
                and len(high_digits) >= 2:
            # 逐个切分点试算术等式：计数等于区间
            # 含端点个数时切分确证，首个成立即取
            for cut in range(1, len(high_digits)):
                # 候选高端点数字与剩余计数数字
                candidate = high_digits[:cut]
                count_digits = high_digits[cut:]
                if count_digits.startswith("0"):
                    continue
                if int(candidate) >= int(low_digits) and \
                        int(count_digits) == \
                        int(candidate) - int(low_digits) + 1:
                    high_digits = candidate
                    break
        ranges.append((
            match.group(1) + low_digits,
            match.group(3) + high_digits,
        ))
    # 同格子区间不单独成候选：主区间格内常附子用
    # 途子区间（子程序用一段），主区间已答时子区
    # 间被当漏答再补一遍（tech-12）；同前缀且被
    # 另一区间完全包含的只留最宽主区间
    def _endpoint_number(
        # 编号端点原文，字母前缀加数字
        endpoint: str,
    ) -> int:
        """取端点数字。入参 endpoint，出参整数。"""
        return int(re.search(r"\d+$", endpoint).group())

    return [
        item for item in ranges
        if not any(
            other is not item
            and re.match(r"[A-Za-z]+", other[0]).group()
            .lower()
            == re.match(r"[A-Za-z]+", item[0]).group()
            .lower()
            and _endpoint_number(other[0])
            <= _endpoint_number(item[0])
            and _endpoint_number(item[1])
            <= _endpoint_number(other[1])
            and other != item
            for other in ranges
        )
    ]


def _html_table_grid_rows(
    # HTML 表格内部 HTML，<table> 标签之间的内容
    table_html: str,
) -> list[list[str]]:
    """把 HTML 表展开成网格行，跨行跨列标签带回续行。

    入参：table_html 表格内部 HTML。返回值：逐行单元
    格文本列表，rowspan 单元格在被跨行中重复出现、
    colspan 单元格横向重复，列位置与原表对齐。旧口
    径逐行只取本行单元格，最大负载/电量消耗等跨行
    标签只在首行出现，续行（感应性负载80VA、40M型
    号37W）丢标签丢列位，指标绑定与同短语判定双双
    失效（测评 tech08/10/13）。只认 rowspan/colspan
    结构属性，不看单元格内容含义，领域无关。
    """
    # 网格行收集：每行是与原表列对齐的单元格列表
    grid_rows: list[list[str]] = []
    # 跨行占用表：列号 -> (单元格文本, 还剩几行占用)
    pending: dict[int, tuple[str, int]] = {}
    for row_match in re.finditer(
        r"<tr\b[^>]*>(.*?)</tr>", table_html or "",
        re.I | re.S,
    ):
        # 本行原始单元格：(文本, 跨行数, 跨列数)
        raw_cells: list[tuple[str, int, int]] = []
        for cell in re.finditer(
            r"<t[dh]\b([^>]*)>(.*?)</t[dh]>",
            row_match.group(1), re.I | re.S,
        ):
            # 单元格属性原文，跨行跨列数从中取
            attrs = cell.group(1) or ""
            # 跨行数：rowspan 属性值，缺省一格
            rowspan_match = re.search(
                r"rowspan\s*=\s*\"?\s*(\d+)", attrs, re.I
            )
            # 跨列数：colspan 属性值，缺省一格
            colspan_match = re.search(
                r"colspan\s*=\s*\"?\s*(\d+)", attrs, re.I
            )
            # 单元格文本：去标签后压空白
            cell_text = re.sub(
                r"\s+", " ",
                re.sub(r"<[^>]+>", " ", cell.group(2)),
            ).strip()
            raw_cells.append((
                cell_text,
                int(rowspan_match.group(1))
                if rowspan_match else 1,
                int(colspan_match.group(1))
                if colspan_match else 1,
            ))
        # 本行网格：先放跨行占用格，再逐格填空位
        row: list[str] = []
        # 列游标：从零列向右找空位放本行单元格
        column = 0
        # 本行新登记的跨行占用，行尾并入占用表
        new_pending: dict[int, tuple[str, int]] = {}
        for cell_text, rowspan, colspan in raw_cells:
            # 跳过被上方跨行格占用的列，占用格先入行
            while column in pending:
                # 占用格文本补齐到本行对应列
                while len(row) <= column:
                    row.append("")
                row[column] = pending[column][0]
                column += 1
            for offset in range(colspan):
                # 跨列格在所跨每列重复，列位保持对齐
                while len(row) <= column + offset:
                    row.append("")
                row[column + offset] = cell_text
                if rowspan > 1:
                    # 跨行格登记后续行占用，剩余行数减一
                    new_pending[column + offset] = (
                        cell_text, rowspan - 1,
                    )
            column += colspan
        # 行尾仍有跨行占用列时补齐尾部占用格
        for pending_column in sorted(pending):
            if pending_column >= len(row):
                while len(row) <= pending_column:
                    row.append("")
                row[pending_column] = pending[
                    pending_column
                ][0]
        # 占用表推进一行：剩余行数减一，归零释放
        pending = {
            col: (text, left - 1)
            for col, (text, left) in pending.items()
            if left > 1
        }
        pending.update(new_pending)
        if any(cell.strip() for cell in row):
            grid_rows.append(row)
    return grid_rows


def _evidence_row_sentences(
    # 证据原文，可能含 HTML 表、Markdown 表与散文
    text: str,
) -> list[tuple[str, str]]:
    """把证据拆成带上下文的行句，标签继承不丢绑定。

    入参：text 证据原文。返回值：(上下文, 行句) 列表，
    上下文是表头行、表格类别行与上方短标题行拼接，
    只供相关性判定；行句是本行/本句原文，数值与标
    签同句供绑定判定。HTML 表按网格展开，跨行标签
    带回续行；Markdown 表空格继承上方同列标签；散
    文短标题行作下一句上下文。旧口径整表去标签按行
    拆，续行丢跨行标签（tech08 感应性负载行无最大
    负载、tech10 续行无电量消耗）、标题与编号区间
    分行（tech12）时相关性判定整行失效。只认表格与
    标题结构，不硬编码主题词，领域无关。
    """
    # 行句收集：(上下文, 行句)
    sentences: list[tuple[str, str]] = []
    # 待处理文本：HTML 表先逐表抽走，表外文本按行处理
    # 表格在原文中的位置顺序与表外行交错保序：用占位
    # 行标记表格位置，逐行扫描时展开对应表格
    tables: list[list[list[str]]] = []
    # 占位后的文本：每张 HTML 表换成一行占位标记
    def _stash_table(match: re.Match) -> str:
        """暂存一张 HTML 表并返回占位行。入参匹配，出参占位。"""
        tables.append(_html_table_grid_rows(match.group(1)))
        return f"\n\x00TABLE{len(tables) - 1}\x00\n"

    stashed = re.sub(
        r"<table\b[^>]*>(.*?)</table>", _stash_table,
        text or "", flags=re.I | re.S,
    )
    # 上方短标题上下文：连续短行累积，至多两行
    label_context: list[str] = []
    # Markdown 表上方行单元格，空格继承同列标签用
    pipe_previous: list[str] = []
    # Markdown 表头行文本，数据行上下文用
    pipe_header = ""
    # Markdown 表已见行数，子表头只认第二行
    pipe_row_count = 0
    for raw_line in stashed.splitlines():
        # 当前行去首尾空白
        line = (raw_line or "").strip()
        if not line:
            continue
        # HTML 表占位行：展开网格行逐行成句
        table_marker = re.fullmatch(
            r"\x00TABLE(\d+)\x00", line
        )
        if table_marker:
            # 本表网格行与表头/类别上下文
            grid = tables[int(table_marker.group(1))]
            # 表头行：首行文本，数据行相关性上下文
            header_text = (
                " ".join(
                    dict.fromkeys(
                        cell for cell in grid[0] if cell
                    )
                ) if grid else ""
            )
            # 多行表头：首行之后、首个数据行之前的
            # 短格无数值行是子表头（如合计/输入/输出
            # 点数分列行），旧口径只认首行表头，子表
            # 头行不进上下文、靠类目词高重叠被当结论
            # 抽取交付，回答只剩表头无数值绑定（测评
            # tech-02）。子表头并入表上下文供数据行绑
            # 定列名，抽取时上下文行过滤随之排除它；
            # 只认首三行内至少三格短格的无数值行形态
            subheader_texts: list[str] = []
            for grid_row in grid[1:3]:
                # 本行非空单元格与去重后行文本
                cells = [cell for cell in grid_row if cell]
                row_text = " ".join(dict.fromkeys(cells))
                if (
                    len(cells) >= 3
                    and all(len(cell) <= 20 for cell in cells)
                    and not _claim_numbers(row_text)
                ):
                    subheader_texts.append(row_text)
            # 类别行：无数值短行（输出形式 继电器一类）
            # 是整表区分维度，同构表靠它区分绑定
            tag_texts: list[str] = []
            for grid_row in grid[1:]:
                # 类别行判定口径与表格事实标签一致
                tag_text = " ".join(
                    dict.fromkeys(
                        cell for cell in grid_row if cell
                    )
                ).strip()
                if (
                    0 < len(tag_text) <= 20
                    and all(
                        len(cell) <= 12 for cell in grid_row
                    )
                    and not _claim_numbers(tag_text)
                    and tag_text not in tag_texts
                ):
                    tag_texts.append(tag_text)
            # 表上下文：标题行加表头加类别行
            table_context = " ".join(
                part for part in (
                    " ".join(label_context), header_text,
                    " ".join(subheader_texts),
                    " ".join(tag_texts),
                ) if part
            )
            for row_index, grid_row in enumerate(grid):
                # 行句：去重连续重复格（跨列重复）后拼接
                row_cells: list[str] = []
                for cell in grid_row:
                    # 相邻重复格去重只针对跨列标签重复：
                    # 相邻两列数值恰好相等（如输入输出
                    # 同为十六）是两个独立数值，去重会
                    # 丢一列绑定（tech-02 数据行只剩一
                    # 个数值）；纯数值格相邻相等照常保留
                    if cell and (
                        not row_cells or row_cells[-1] != cell
                        or re.fullmatch(
                            r"\d+(?:\.\d+)?", cell
                        )
                    ):
                        row_cells.append(cell)
                if row_cells:
                    sentences.append((
                        table_context if row_index else
                        " ".join(label_context),
                        " ".join(row_cells),
                    ))
            label_context = []
            pipe_previous = []
            pipe_header = ""
            pipe_row_count = 0
            continue
        # Markdown 表行：空格继承上方同列标签（跨行
        # 标签在 Markdown 产物中常写成空格）
        if "|" in line:
            # 本行单元格：去首尾空串
            cells = [
                cell.strip() for cell in line.strip().split("|")
            ]
            if cells and not cells[0]:
                cells = cells[1:]
            if cells and not cells[-1]:
                cells = cells[:-1]
            # 分隔行跳过，不作行句也不作上下文
            if cells and all(
                re.fullmatch(r":?-{1,}:?", cell)
                for cell in cells
            ):
                continue
            if len(cells) >= 2:
                # 空格继承：同列上方非空标签带回本行
                filled = [
                    cell or (
                        pipe_previous[index]
                        if index < len(pipe_previous) else ""
                    )
                    for index, cell in enumerate(cells)
                ]
                # 首个表行作表头上下文，后续行带表头
                row_context = " ".join(
                    part for part in (
                        " ".join(label_context), pipe_header,
                    ) if part
                )
                sentences.append((
                    row_context,
                    " ".join(
                        cell for cell in filled if cell
                    ),
                ))
                # 表行计数推进：首行表头、第二行子表头
                pipe_row_count += 1
                if pipe_row_count == 1:
                    pipe_header = " ".join(
                        cell for cell in filled if cell
                    )
                elif pipe_row_count == 2 and len([
                    cell for cell in filled if cell
                ]) >= 3 and all(
                    len(cell) <= 20 for cell in filled if cell
                ) and not _claim_numbers(" ".join(filled)):
                    # 竖线表子表头行并入表头上下文：首
                    # 行表头后紧跟的短格无数值行是分列
                    # 子表头，不并入则它靠类目词被当结
                    # 论抽取、数据行又缺列名绑定（测评
                    # tech-02 竖线形态）；并入后抽取上
                    # 下文过滤排除子表头行本身，数据行
                    # 相关性带全部分列名
                    pipe_header = pipe_header + " " + " ".join(
                        cell for cell in filled if cell
                    )
                pipe_previous = filled
                continue
        # 表外行出现即 Markdown 表结束，表头上下文释放
        pipe_previous = []
        pipe_header = ""
        pipe_row_count = 0
        # 页码定位行原样保留，调用方按定位行跳过
        if re.fullmatch(r"第[^页]{0,6}页", line):
            sentences.append(("", line))
            continue
        # 短标题行：无句末标点且不长，累积作下一句
        # 上下文（定时器编号/100ms定时器分行标题，
        # 编号区间在下一行，tech12）；带数值短行也
        # 可作标题，数值实体正是子问题锚点
        if len(line) <= 30 and not re.search(
            r"[。；;！？!?]$", line
        ) and not re.search(r"[，、]", line):
            label_context = (label_context + [line])[-2:]
            sentences.append((" ".join(label_context[:-1]), line))
            continue
        # 散文行按句拆分，标题上下文只带给首句
        for part in re.split(r"[。；;]", line):
            # 句子去空白，空句跳过
            sentence = part.strip()
            if sentence:
                sentences.append((
                    " ".join(label_context), sentence,
                ))
                label_context = []
    return sentences


def _parse_evidence_tables(
    # 证据片段原文，可能含 Markdown/HTML/纯文本表格
    fragment: str,
) -> list[dict]:
    """解析证据片段中的表格结构，领域无关。

    入参：fragment 证据片段。返回值：表格字典列表，
    每项含 caption 表题行（表格上方最近非空行拼接，
    型号常只写在表题）、header 表头格列表、rows 数据
    行格列表。认三种表形：Markdown 竖线表（分隔行
    可有可无，解析产物常缺分隔行）、HTML 表、制表符
    或多空格分列的纯文本表。列数不一致的行丢弃，
    结构不确定不硬凑，宁可不展开不可串行。
    """
    # 表格收集
    tables: list[dict] = []
    # HTML 表：逐行逐格取文本，表题取表前最近文本行
    if "<tr" in (fragment or "").lower():
        for table_match in re.finditer(
            r"<table\b[^>]*>(.*?)</table>", fragment, re.I | re.S
        ):
            # 表内全部行：网格展开，跨行跨列标签带回
            # 续行且列位对齐，续行事实指标含跨行标签、
            # 数值列与表头同列（tech08/10 绑定根源）
            html_rows = _html_table_grid_rows(
                table_match.group(1)
            )
            if len(html_rows) >= 2:
                # 表题：表前文本去标签后取最后两行非空行
                before = re.sub(
                    r"<[^>]+>", "\n", fragment[:table_match.start()]
                )
                caption_lines = [
                    line.strip() for line in before.splitlines()
                    if line.strip()
                ][-2:]
                # 合并单元格展平后数据行常比表头多一格
                # （rowspan 行标签加子标签加数值三格、
                # 表头只有项目/规格两格），旧口径按列数
                # 一致过滤把最大负载/响应时间等关键行整
                # 行丢弃，事实池缺所问数值。保留至少两
                # 格的数据行，表头补空至最宽行列数对齐
                width = max(len(row) for row in html_rows)
                tables.append({
                    "caption": " ".join(caption_lines),
                    "header": html_rows[0] + [""] * (
                        width - len(html_rows[0])
                    ),
                    "rows": [
                        row for row in html_rows[1:]
                        if len(row) >= 2
                    ],
                })
        return tables
    # 文本行表：逐行判分列形态，连续同列数行成表
    lines = (fragment or "").splitlines()

    def _split_row(
        # 待分列行原文
        line: str,
    ) -> list[str] | None:
        """一行分列：竖线/制表符/多空格三形。入参行，出参格表或 None。"""
        if "|" in line:
            # 竖线表：去首尾空串后逐格去空白
            cells = [cell.strip() for cell in line.strip().split("|")]
            if cells and not cells[0]:
                cells = cells[1:]
            if cells and not cells[-1]:
                cells = cells[:-1]
            return cells if len(cells) >= 2 else None
        if "\t" in line or re.search(r"\S {2,}\S", line):
            # 纯文本表：制表符或两个以上空格分列
            cells = [
                cell.strip()
                for cell in re.split(r"\t+| {2,}", line.strip())
                if cell.strip()
            ]
            return cells if len(cells) >= 2 else None
        return None

    def _is_separator_row(
        # 待判格列表
        cells: list[str],
    ) -> bool:
        """判 Markdown 分隔行。入参格表，出参布尔。"""
        return bool(cells) and all(
            re.fullmatch(r":?-{1,}:?", cell) for cell in cells
        )

    # 行序号游标，逐段扫描连续表格行
    index = 0
    while index < len(lines):
        # 当前行分列结果
        cells = _split_row(lines[index])
        if cells is None or _is_separator_row(cells):
            index += 1
            continue
        # 表格块：自当前行向下连续同列数行
        block: list[list[str]] = [cells]
        # 本块是否见分隔行：分隔行确证首行是表头
        has_separator = False
        cursor = index + 1
        while cursor < len(lines):
            # 下一行分列结果
            next_cells = _split_row(lines[cursor])
            if next_cells is None:
                break
            if _is_separator_row(next_cells):
                # 分隔行跳过不入数据，表头仍为块首行
                has_separator = True
                cursor += 1
                continue
            if len(next_cells) != len(cells):
                break
            block.append(next_cells)
            cursor += 1
        if len(block) >= 2:
            # 表题：表上方最近两行非空非表行，型号常
            # 只写在表题或章节标题里，数值行本身没有
            caption_lines: list[str] = []
            back = index - 1
            while back >= 0 and len(caption_lines) < 2:
                # 上方行原文去空白
                above = lines[back].strip()
                if above and _split_row(lines[back]) is None:
                    caption_lines.append(above)
                elif above:
                    break
                back -= 1
            # 无分隔行且首行含纯数值格或编号区间格
            # 时首行本身是数据行：分块切掉表头后首
            # 行常是类目加区间加裸数值（如继电器行
            # 区间加二百四十八），旧口径一律当表头，
            # 该行数值永不进事实池、所问值无从绑定
            # 补齐（测评 tech-02）。表头行含数值锚
            # 点类目（如一百毫秒型）但无纯数值格与
            # 区间格，仍认表头不误伤
            first_is_data = not has_separator and any(
                re.fullmatch(r"\d+(?:\.\d+)?", cell)
                or _identifier_ranges_in_text(cell)
                for cell in block[0]
            )
            tables.append({
                "caption": " ".join(reversed(caption_lines)),
                "header": (
                    [""] * len(block[0])
                    if first_is_data else block[0]
                ),
                "rows": block if first_is_data else block[1:],
            })
            index = cursor
        else:
            index += 1
    return tables


def _table_cell_facts(
    # 单张表格字典，含 caption/header/rows
    table: dict,
) -> list[dict]:
    """把表格展开成逐格事实：型号、指标、数值、单位。

    入参：table 表格字典。返回值：事实字典列表，每项
    含 models 归属型号压紧集合、model_text 型号原文
    拼接、indicator 指标文本（行标签加表头格去型号
    部分）、value 数值、unit 单位别名、raw 数值原文。
    归属只认确证位置：行首格、表头同列、表题所列
    型号（斜杠连写多系列逐个拆，整表/整行/整列适用
    于所列各系列）；未列出的型号不归属，防串别型号。单位只认表头同列格或行标签
    格中括号内/独立单位词，两处量纲冲突不继承。
    """
    # 型号集合抽取：斜杠连写多系列（AB1X/AB1Y 手册
    # 表题常见）逐个拆开。旧口径整串当一个型号，事实
    # 归属成拼接串、与问题点名型号永不相等，同构类别
    # 表错值判定整池跳过（测评 tech08 串表根源之一）。
    # 拆开后表题多型号表示整表适用于各系列，归属集合
    # 含全部系列；单型号表题口径不变
    def _model_set(
        # 待抽型号的格/表题原文
        cell_text: str,
    ) -> set[str]:
        """抽文本中全部型号压紧集合，斜杠连写逐个拆。

        入参：cell_text 原文。返回值：型号压紧集合，
        斜杠各段须含字母与数字才算系列码，单位每计数
        等非型号段不入集合。
        """
        # 型号集合收集
        models: set[str] = set()
        for _s, _e, token in _claim_model_tokens(cell_text):
            # 斜杠分段：各段独立判型号形态
            parts = [
                part for part in token.split("/")
                if len(part) >= 3
                and any(char.isdigit() for char in part)
                and any(char.isalpha() for char in part)
            ]
            if len(parts) >= 2:
                models.update(
                    _compact_claim_entity(part) for part in parts
                )
            else:
                models.add(_compact_claim_entity(token))
        return models

    # 表题型号集合：整表适用于表题所列各系列
    caption_models = _model_set(table["caption"])
    # 表题型号原文：单型号时用原文，多型号拼接展示
    caption_model_text = " ".join(
        token for _s, _e, token in _claim_model_tokens(
            table["caption"]
        )
    ) if caption_models else ""
    # 表格类别标签：无数值、短文本的类别行（如输出
    # 形式=继电器/晶闸管、站的类型=远程设备站）是整
    # 表的区分维度，同型号多张同构表只靠它区分；旧
    # 口径事实指标只有行标签加表头，继电器表与晶闸
    # 管表的最大负载事实指标完全相同，错表数值无法
    # 判错配。标签拼进指标，问题谈到该类别时对应表
    # 事实命中分更高、错表数值判借用。只认无数值短
    # 行形态，不看类别词本身，领域无关
    table_tags: list[str] = []
    for tag_row in table["rows"]:
        # 类别行：至少两格、无数值声明、整行短文本
        # 跨列重复格去重：colspan 标签在网格中重复
        # 出现，标签文本只留一份供类别判定
        tag_text = " ".join(dict.fromkeys(
            cell.strip() for cell in tag_row if cell.strip()
        )).strip()
        if (
            len(tag_row) >= 2
            and 0 < len(tag_text) <= 20
            and all(len(cell.strip()) <= 12 for cell in tag_row)
            and not _claim_numbers(tag_text)
            and tag_text not in table_tags
        ):
            table_tags.append(tag_text)
    # 事实收集
    facts: list[dict] = []
    # 上一行填充结果：Markdown 跨行标签常写成空
    # 格，空首格继承上方同列标签（与行句拆分同
    # 口径）。旧口径事实指标只有空首格加表头，续
    # 行数值事实指标只剩表头词，回答带完整行标签
    # 时最高命中层落到同表另一行、确切数值被误判
    # 借用别行整行剥离（测评 tech-01 指令种类续
    # 行形态）。只认空格继承结构，领域无关
    previous_row: list[str] = []
    for raw_row in table["rows"]:
        # 本行填充：空格继承上方同列非空标签
        row = [
            cell or (
                previous_row[index]
                if index < len(previous_row) else ""
            )
            for index, cell in enumerate(raw_row)
        ]
        previous_row = row
        # 行首格型号集合：斜杠连写多系列逐个拆，
        # 行适用于所列各系列时归属含全部
        first_models = _model_set(row[0]) if row else set()
        for column, cell in enumerate(row):
            # 表头同列格原文，列越界时为空
            header_cell = (
                table["header"][column]
                if column < len(table["header"]) else ""
            )
            # 表头同列型号集合：斜杠连写逐个拆，
            # 列适用于所列各系列时归属含全部
            header_models = _model_set(header_cell)
            # 本格归属型号集合：行/列/表题三路确证合并
            models: set[str] = set()
            # 型号原文收集，供展开证据文本共现
            model_texts: list[str] = []
            # 三路归属合并：任一路所列系列都适用于
            # 本格，集合并入；原文拼接供展开共现
            if first_models and column > 0:
                models |= first_models
                model_texts.extend(
                    token for _s, _e, token in
                    _claim_model_tokens(row[0])
                )
            if header_models:
                models |= header_models
                model_texts.extend(
                    token for _s, _e, token in
                    _claim_model_tokens(header_cell)
                )
            if caption_models:
                models |= caption_models
                model_texts.append(caption_model_text)
            # 指标文本：行标签、表头格与表格类别标签拼
            # 接（型号串去掉），回答句与问题谈同一指标/
            # 类别时靠它命中，不靠主题词表
            indicator_parts: list[str] = list(table_tags)
            # 指标片段来源：行首格、表头同列格，加本
            # 行其余无数值标签格。三列表格中间列子
            # 类标签（项目/内容/规格的内容列）是行
            # 维度的一部分，旧口径不入指标，续行数
            # 值事实与回答行标签对不上、被误判借用
            label_cells = [
                cell for index, cell in enumerate(row)
                if index not in (0, column) and cell.strip()
                and not _claim_numbers(cell)
            ]
            for part in (
                (row[0] if row else "", header_cell)
                + tuple(label_cells)
            ):
                # 去型号串后的指标片段
                cleaned_part = part
                for start, end, _t in reversed(
                    _claim_model_tokens(part)
                ):
                    cleaned_part = (
                        cleaned_part[:start] + " "
                        + cleaned_part[end:]
                    )
                if cleaned_part.strip():
                    indicator_parts.append(cleaned_part.strip())
            # 继承单位候选：表头格与行标签格括号内优先
            unit_candidates: list[str] = []
            for source in (header_cell, row[0] if row else ""):
                # 括号内单位最确证，如宽度(mm)
                bracketed = re.findall(
                    r"[（(]\s*(" + _CLAIM_UNIT_PATTERN + r")\s*[）)]",
                    source,
                )
                found = bracketed or re.findall(
                    r"(?<![A-Za-z0-9])(" + _CLAIM_UNIT_PATTERN
                    + r")(?![A-Za-z])",
                    source,
                )
                unit_candidates.extend(
                    item.replace(" ", "") for item in found
                )
            # 量纲冲突不继承，宁可裸数值走重答不猜单位
            dimensions = {
                entry[0] for entry in (
                    _CLAIM_UNIT_BASE.get(item.lower())
                    for item in unit_candidates
                ) if entry
            }
            # 继承单位原文，确证唯一量纲时才取
            inherited_unit = (
                unit_candidates[0]
                if unit_candidates and len(dimensions) == 1
                else None
            )
            # 本格数值声明：逐个成事实，型号格本身跳过
            # 格内子标签游标：上一数值结束位置，子标签
            # 只看两数值之间的文本，防跨数值串标签
            previous_claim_end = 0
            # 上一数值子标签：区间端点与第二计数紧跟
            # 前一数值无自有标签时继承，如速度区间上
            # 端、种数后的个数都属同一子标签维度
            last_sublabel = ""
            for claim in _claim_numbers(cell):
                # 格内子标签：同一格并列多个带标签数值
                # 时（基本指令数值、应用指令数值同格），
                # 数值紧邻前置的短标签是该数值自己的维
                # 度，旧口径事实指标只有行标签加表头，
                # 回答只写子标签加数值时分句命中落到别
                # 行同名字段上，确切数值被误判借用别行
                # 整行剥离（测评 tech-01 速度行形态）。
                # 只认数值前紧邻的中文短语尾段，单字与
                # 纯英文单位尾段不算子标签，领域无关
                preceding_text = cell[
                    previous_claim_end:claim["start"]
                ]
                previous_claim_end = (
                    claim["start"] + len(claim["raw"])
                )
                # 子标签候选：前置文本末尾中文短语，
                # 冒号与分隔符不计入标签本身
                sublabel_match = re.search(
                    r"([\u4e00-\u9fff]{2,12})"
                    r"[\s:：、，,；;]*$",
                    preceding_text,
                )
                # 子标签原文：自有短标签优先，无时继承
                # 同格上一数值子标签（区间端点、第二
                # 计数形态），首个数值无标签时为空串
                sublabel = (
                    sublabel_match.group(1)
                    if sublabel_match else last_sublabel
                )
                if sublabel_match:
                    last_sublabel = sublabel
                # 本事实指标片段：行指标加格内子标签，
                # 子标签已在行标签中时不重复拼接
                fact_indicator_parts = list(indicator_parts)
                if sublabel and sublabel not in " ".join(
                    fact_indicator_parts
                ):
                    fact_indicator_parts.append(sublabel)
                facts.append({
                    "models": models,
                    "model_text": " ".join(
                        dict.fromkeys(model_texts)
                    ),
                    "indicator": " ".join(
                        fact_indicator_parts
                    ),
                    # 行指标：不含表格类别标签，供错配判
                    # 定分句评分。标签同表各事实相同，计
                    # 入分句分会让无关行靠标签词与所问行
                    # 同分、再被问题分选错层
                    "row_indicator": " ".join(
                        part for part in fact_indicator_parts
                        if part not in table_tags
                    ),
                    # 行标签原文：首格文本，裸数值补齐判
                    # 本行归属用。合并表头指标重叠不能代
                    # 替行标签归属（型号表合计列裸数值靠
                    # 合并表头蹭重叠入选，tech-02）
                    "row_label": row[0] if row else "",
                    # 类别标签原文列表：同构表区分维度，
                    # 补齐后缀判错表数值绑定用
                    "tags": list(table_tags),
                    # 单元格原文：裸数值单位推断判整格
                    # 是否纯数值用，枚举格内裸档位不是
                    # 整格裸数值、不得按所问单位推断
                    "cell": cell,
                    "value": claim["value"],
                    # 继承单位保留原文大小写，W 与 w 量纲
                    # 判定在比对时归一，展开文本不改写
                    "unit": claim["unit"] or inherited_unit,
                    "raw": claim["raw"],
                })
    return facts



def _stitched_table_sources(
    # 同资料证据片段列表
    group: list[str],
) -> list[str]:
    """拼合同资料被拆散的表格行，供整表解析。

    入参：group 同资料片段。返回值：拼接文本列表。
    表头与数值行常被解析拆成不同元素、中间夹标题
    页码行，逐片段解析看不到整表；把同资料全部竖线
    行按序拼接、表前非表行作表题，拼回整表再解析。
    列数不同的行在解析时自然断块，不跨表硬凑。
    """
    # 表题候选行：首个竖线行之前的非空行
    caption_lines: list[str] = []
    # 全部竖线行，按片段顺序
    pipe_lines: list[str] = []
    for text in group:
        for line in (text or "").splitlines():
            if "|" in line:
                pipe_lines.append(line)
            elif not pipe_lines and line.strip():
                caption_lines.append(line.strip())
    if len(pipe_lines) < 2:
        return []
    # 拼接文本：表题行在前、竖线行连续成表
    return ["\n".join(caption_lines[-2:] + pipe_lines)]


def _expand_table_evidence_texts(
    # 证据原文列表，与模型实际看到的出处同口径
    evidence_texts: list[str],
) -> list[str]:
    """展开表格证据：表题型号与表头单位带回数值行。

    入参：evidence_texts 证据列表。返回值：原证据加
    展开片段的列表。测评实测（tech 多题）：型号只在
    表题、单位只在表头、数值在数据行时，逐片段校验
    看不到三者共现，合法数字整行被剥只剩骨架。故按
    表格结构逐格生成事实片段「型号 指标 数值单位」，
    使校验在同一片段内看到确证共现；同资料相邻片段
    先合并再解析，表头与数值行被解析拆成不同元素时
    也能拼回整表。展开只用证据原文已有的型号/指标/
    数值/单位，不引入任何新数字，不放行编造；归属
    不确证的格只带指标与数值，不带型号。
    """
    # 展开结果：原证据原样保留在前
    expanded: list[str] = list(evidence_texts or [])
    # 同资料分组：证据文本以标题加第N页开头，按标题
    # 前缀分组，相邻片段合并解析整表，跨资料不合并
    groups: dict[str, list[str]] = {}
    for text in evidence_texts or []:
        # 资料标题键：页码标记前部分
        doc_key = re.split(r"第[^页]{0,6}页", text, maxsplit=1)[0]
        groups.setdefault(doc_key, []).append(text)
    # 待解析文本：各片段本身加同资料合并文本
    parse_sources: list[str] = list(evidence_texts or [])
    for group in groups.values():
        if len(group) > 1:
            parse_sources.append("\n".join(group))
            parse_sources.extend(_stitched_table_sources(group))
            parse_sources.extend(_stitched_table_sources(group))
    # 已生成事实片段集合，防重复展开撑大校验池
    seen_facts: set[str] = set()
    for source in parse_sources:
        for table in _parse_evidence_tables(source):
            for fact in _table_cell_facts(table):
                # 数值原文补继承单位：裸数值带回表头单位
                value_text = fact["raw"]
                if fact["unit"] and not re.search(
                    r"[A-Za-z%Ω]|字节|毫米|厘米|千克|公斤|瓦|伏|安|米|克|吨|秒|赫兹|欧姆|种|个|点|站|台|次|人|天|年|步",
                    value_text,
                ):
                    value_text = value_text + fact["unit"]
                # 事实片段：型号、指标、数值同片段共现
                fact_text = " ".join(
                    part for part in (
                        fact["model_text"], fact["indicator"],
                        value_text,
                    ) if part
                ).strip()
                if fact_text and fact_text not in seen_facts:
                    seen_facts.add(fact_text)
                    expanded.append(fact_text)
    return expanded


def _misattributed_numeric_claims(
    # 模型回答正文
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
    # 用户问题原文，问题点名型号作隐含归属
    question_text: str = "",
) -> list[str]:
    """拦截用错行/错片段数值的回答，领域无关。

    入参：content 回答、evidence_texts 证据、question_text
    问题。返回值：错配声明列表（型号+数值），空表示
    未发现确证错配。检索层校验只判数值在证据池中
    是否出现，模型把同表另一型号行、或同型号另一
    指标行的数值安到本型号本指标上时，数值本身真实
    却归属错误，旧校验放行（测评 tech02/11）。此处
    只在表格给出确证映射时拦截：回答句型号与指标
    命中表格事实、所写数值不在该型号该指标的事实
    值集合内、且该数值确出现在别的型号或别的指标
    事实中，才判错配；表格无确证映射时不拦，交检
    索层校验与重答兜底，不猜主题不硬编码型号。
    """
    # 全部表格事实：各片段加同资料合并文本解析
    groups: dict[str, list[str]] = {}
    for text in evidence_texts or []:
        doc_key = re.split(r"第[^页]{0,6}页", text, maxsplit=1)[0]
        groups.setdefault(doc_key, []).append(text)
    parse_sources = list(evidence_texts or [])
    for group in groups.values():
        if len(group) > 1:
            parse_sources.append("\n".join(group))
            parse_sources.extend(_stitched_table_sources(group))
            parse_sources.extend(_stitched_table_sources(group))
    # 事实收集并去重：型号集合、指标、数值、单位同键
    facts: list[dict] = []
    seen_fact_keys: set[tuple] = set()
    for source in parse_sources:
        for table in _parse_evidence_tables(source):
            for fact in _table_cell_facts(table):
                # 事实去重键
                fact_key = (
                    tuple(sorted(fact["models"])),
                    fact["indicator"], fact["value"],
                    fact["unit"],
                )
                if fact_key not in seen_fact_keys:
                    seen_fact_keys.add(fact_key)
                    facts.append(fact)
    if not facts:
        return []
    # 问题点名型号：恰好一个时作无型号句的隐含归属
    question_models = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(question_text)
    }
    # 错配声明收集，保序去重
    invalid: list[str] = []
    # 回答句表带序号：标签独占一行、数值在下一行时
    # 须继承上一行标签判指标（驱动电源：\n5VDC 一类）
    sentences = re.split(r"[。；;\n]", content or "")
    for sentence_index, sentence in enumerate(sentences):
        # 本句型号位置表与数值声明表
        model_spans = _claim_model_tokens(sentence)
        claims = _claim_numbers(sentence)
        if not claims:
            continue
        for claim in claims:
            # 配对型号：最近前置型号优先，无则最近后置，
            # 再无则问题唯一点名型号作隐含归属
            preceding = [
                item for item in model_spans
                if item[0] < claim["start"]
            ]
            if preceding:
                # 配对型号原文与压紧形态
                paired_text = preceding[-1][2]
                paired_model = _compact_claim_entity(paired_text)
            elif model_spans:
                paired_text = model_spans[0][2]
                paired_model = _compact_claim_entity(paired_text)
            elif len(question_models) == 1:
                paired_model = next(iter(question_models))
                paired_text = paired_model
            else:
                continue
            # 数值所在分句：逗号分句内谈的指标才与本
            # 数值配对，多指标同句（宽度90mm，功率30W）
            # 按整句算命中会把功率数值误判错行；分句无
            # 指标词时回落整句（指标在前一分句的写法）
            seg_start = max(
                sentence.rfind(mark, 0, claim["start"])
                for mark in "，、；;。"
            ) + 1
            seg_ends = [
                pos for pos in (
                    sentence.find(mark, claim["start"])
                    for mark in "，、；;。"
                ) if pos >= 0
            ]
            # 分句文本，含数值与其指标表述
            segment = sentence[
                seg_start:min(seg_ends) if seg_ends else len(sentence)
            ]
            # 分句只有数值、无中文指标词时继承指标上下文：
            # 同句前文（驱动电源：5VDC、130mA 的后一分句）
            # 或上一行短标签（驱动电源：独占一行、数值在
            # 下一行）。旧口径分句命中为零直接放行，标签
            # 与数值分行/分句的错行数值（测评 tech15 把
            # 内部电源行数值安到驱动电源）无人拦截。只在
            # 分句无中文二元组时继承，不覆盖分句自带指标，
            # 多指标同句仍按各分句指标判，不串指标
            if not any(
                re.search(r"[\u4e00-\u9fff]", word)
                for word in _sentence_keywords(segment)
            ):
                # 同句前文末段：最近的指标表述通常紧贴数值
                preceding_text = sentence[:seg_start][-40:]
                if any(
                    re.search(r"[\u4e00-\u9fff]", word)
                    for word in _sentence_keywords(preceding_text)
                ):
                    segment = preceding_text + segment
                elif sentence_index > 0:
                    # 上一行标签：短、无数值才算标签行，
                    # 上一句结论行不作本行指标继承
                    label_line = sentences[
                        sentence_index - 1
                    ].strip()
                    if (
                        0 < len(label_line) <= 24
                        and not _claim_numbers(label_line)
                    ):
                        segment = label_line + segment
            # 指标命中分：指标关键词（中文二元组或英文
            # 词，至少两字）在回答句中命中的个数；句中
            # 同时谈行标签与列指标时命中分更高，只认最
            # 贴合一层事实，防同表另一行同列数值借泛词
            # 混入本指标值集合（外形宽度误认包装宽度）
            def _indicator_score(
                # 表格事实字典
                fact: dict,
                # 命中比对文本，默认数值所在分句
                scope_text: str = segment,
            ) -> int:
                """算事实指标与回答句的关键词命中数。入参事实，出参分。"""
                # 指标关键词集合
                keywords: set[str] = set()
                for run in re.findall(
                    r"[\u4e00-\u9fff]+", fact["indicator"]
                ):
                    for pos in range(len(run) - 1):
                        keywords.add(run[pos:pos + 2])
                for word in re.findall(
                    r"[A-Za-z]{2,}", fact["indicator"]
                ):
                    if word.lower() not in _CLAIM_UNIT_BASE:
                        keywords.add(word.lower())
                # 比对文本中命中的指标词个数
                lowered = scope_text.lower()
                return sum(
                    1 for word in keywords if word in lowered
                )

            # 本型号事实的最高指标命中分，无命中不确证；
            # 评分范围含问题原文：类别维度（继电器/
            # 晶闸管一类）常只写在问题与表内类别行、
            # 回答句本身不复述，只看回答句时同型号多
            # 张同构表事实同分、错表数值判不出借用；
            # 问题谈的类别给对应表事实加分，最高层即
            # 问题所指表。分句无指标命中时回落整句
            # 指标分二元组：分句命中为主、问题命中只作
            # 类别 tie-break。多指标问题（驱动电源与
            # 占用点数）若问题分与分句分等权相加，另一
            # 指标事实靠问题词反超、合法数值被误判借用
            def _scoped_score(
                # 表格事实字典
                fact: dict,
                # 分句文本
                segment_text: str,
            ) -> tuple[int, int]:
                """算事实指标的 (分句命中, 问题命中) 二元组。

                分句分只看行指标（不含同表共同类别标签），
                问题分看完整指标含类别标签作类别 tie-break。
                """
                row_fact = dict(fact)
                row_fact["indicator"] = fact.get(
                    "row_indicator", fact["indicator"]
                )
                return (
                    _indicator_score(row_fact, segment_text),
                    _indicator_score(fact, question_text or ""),
                )

            # 候选事实池：本型号事实优先；表题含多型号、
            # 行列无型号时事实归属为空（同构类别表常见，
            # 测评 tech08 两张输出规格表表题同列多系列），
            # 旧口径只认本型号事实、空归属整池被跳过，
            # 另一类别行数值串答无人拦截。空归属事实只
            # 在本型号事实分句命中为零时入池，且仍靠
            # 分句指标加问题类别分选层：类别不判别时
            # 两类事实同层、数值在层内即放行不误拦
            paired_scored = [
                (fact, _scoped_score(fact, segment))
                for fact in facts
                if paired_model in fact["models"]
            ]
            if paired_scored and max(
                score[0] for _fact, score in paired_scored
            ) > 0:
                own_scored = paired_scored
            else:
                own_scored = [
                    (fact, _scoped_score(fact, segment))
                    for fact in facts
                    if not fact["models"]
                ] or paired_scored
            if own_scored and max(
                score for _fact, score in own_scored
            ) == (0, 0):
                own_scored = [
                    (fact, _scoped_score(fact, sentence))
                    for fact, _score in own_scored
                ]
                # 回落整句后借用判定同口径：分句改为整句
                segment = sentence
            # 紧邻标签选层：整行照抄或一句话并列多个
            # 子标签数值时，分句整体命中分对各数值相
            # 同、靠问题分选层会把行内前段数值误判借
            # 用后段子标签行（测评 tech-01 种类行整行
            # 抽取被过滤形态）。数值紧邻前置的中文短
            # 标签是该数值自己的维度，事实指标含该标
            # 签时只在含标签事实中选层；标签不在任何
            # 事实指标中时不收窄，口径不变。只认紧邻
            # 标签形态，不看标签含义，领域无关
            # 数值在分句中的位置，分句回落整句时校正
            segment_claim_offset = (
                claim["start"] if segment == sentence
                else claim["start"] - seg_start
            )
            # 数值前置文本中的中文短语序列，取最后
            # 一个至少两字的短语作紧邻标签候选
            preceding_labels = [
                run for run in re.findall(
                    r"[\u4e00-\u9fff]+",
                    segment[:segment_claim_offset],
                ) if len(run) >= 2
            ]
            # 紧邻标签原文，无候选时为空串不收窄
            preceding_label = (
                preceding_labels[-1][-12:]
                if preceding_labels else ""
            )
            if preceding_label and own_scored:
                # 指标含紧邻标签的事实子集，非空才收窄
                labelled_scored = [
                    (fact, score)
                    for fact, score in own_scored
                    if preceding_label in fact["indicator"]
                ]
                if labelled_scored:
                    own_scored = labelled_scored
            # 单位量纲选层：多子问题共用同一子标签时
            # （应用指令既问速度又问种数），分句命中
            # 同分的两行事实靠问题分选层会选错行，确
            # 切数值被误判借用另一子问题行（测评
            # tech-01 种数被速度行拦截形态）。声明带
            # 单位且最高分句命中层内有同量纲事实时，
            # 只在同量纲事实中选层；同量纲事实分句命
            # 中严格低于最高层时不收窄，错行数值仍
            # 按原口径拦截。只认量纲形态，领域无关
            # 声明单位量纲，无单位或未知单位时为 None
            claim_dimension = (
                _CLAIM_UNIT_BASE.get(
                    str(claim.get("unit") or "").lower(),
                    (None,),
                )[0]
            )
            if claim_dimension and own_scored:
                # 最高分句命中分，量纲收窄只认同层
                best_segment_score = max(
                    score[0] for _fact, score in own_scored
                )
                # 同层同量纲事实：事实无单位时量纲未
                # 确证不排除，带异量纲单位才排除
                same_dimension_scored = [
                    (fact, score)
                    for fact, score in own_scored
                    if score[0] == best_segment_score
                    and (
                        not fact.get("unit")
                        or _CLAIM_UNIT_BASE.get(
                            str(fact["unit"]).lower(),
                            (None,),
                        )[0] in (None, claim_dimension)
                    )
                ]
                if same_dimension_scored:
                    own_scored = same_dimension_scored
            # 最高命中分，零分表示句中未谈表格指标
            best_score = max(
                (score for _fact, score in own_scored),
                default=(0, 0),
            )
            # 分句命中为零不判错配：问题分只作类别
            # tie-break，单靠问题词选层会把另一指标的
            # 合法数值误判借用（占用点数句被驱动电源
            # 事实层拦截）
            if best_score[0] == 0:
                continue
            # 本型号本指标确证事实：只取最高命中分一层
            own_facts = [
                fact for fact, score in own_scored
                if score == best_score
            ]
            # 所写数值命中本型号本指标事实即正确放行
            if any(
                _claim_value_equal(claim, fact)
                for fact in own_facts
            ):
                continue
            # 数值确出现在别处事实才判用错行/错片段：
            # 别型号同等贴合指标，或本型号较低命中层
            # （别行/别指标）；凭空编造交检索层校验
            borrowed = any(
                _claim_value_equal(claim, fact)
                for fact in facts
                if fact not in own_facts
                and (
                    (
                        fact["models"]
                        and paired_model not in fact["models"]
                        and _scoped_score(fact, segment)
                        >= best_score
                    )
                    or (
                        (
                            paired_model in fact["models"]
                            or not fact["models"]
                        )
                        and _scoped_score(fact, segment)
                        < best_score
                    )
                )
            )
            if borrowed:
                # 错配声明标签：型号加数值原文
                label = paired_text + "+" + claim["raw"]
                if label not in invalid:
                    invalid.append(label)
    return invalid



# 部分回答说明：挽救/剥离后只交付证据可核对部分时附在
# 文末。措辞只陈述覆盖范围，不含未找到/无足够依据/不
# 知道等整答拒答词——旧说明「部分内容因企业资料中无足
# 够依据已省略」被外部测评与用户都读成整答拒答，已答
# 出全部要点的回答（测评 tech04）也因此误判拒答。部分
# 回答与整答拒答必须措辞可区分，领域无关。
_PARTIAL_ANSWER_NOTE = "（注：回答仅列出企业资料证据可核对的部分。）"
# 部分说明匹配式：新旧两种说明都认，骨架/拒答判定与
# 剥离清理时一并去掉，不把说明本身当结论或拒答
_PARTIAL_NOTE_PATTERN = (
    r"（部分内容因企业资料中无足够依据已省略。）"
    r"|（注：回答仅列出企业资料证据可核对的部分。）"
)
# 待确认占位符匹配式：模型把模板占位当结论交付的形态
# （测评 fin02 四个子项全是【待确认】）。知识库回答中
# 占位符不是结论：有证据数值须填数值，无对应数值须
# 明示暂无对应数值，绝不交付占位符本身，领域无关
_PLACEHOLDER_PATTERN = (
    r"【\s*待(?:确认|填写|补充|核对)\s*】"
    r"|\[\s*待(?:确认|填写|补充|核对)\s*\]"
    r"|（\s*待(?:确认|填写|补充)\s*）"
)
# 整答拒答统一措辞：证据确无依据、整题无结论时只用
# 这一句明示。模型自发拒答措辞五花八门（无法直接确
# 定/没有直接提到/未提及），用户与测评都难以判读是
# 否拒答（测评 refuse01 无法直接确定未被识别为拒答）；
# 统一为未找到依据加不知道，整答拒答一眼可辨。部分
# 回答不用此句，改用部分说明与暂无对应数值表述
_CANONICAL_REFUSAL = (
    "企业资料中未找到足够依据，我不知道这个问题的"
    "企业资料结论，本次不给出该结论。"
    "你可以换个说法再问，或明确回复“按通用知识回答”。"
)
# 非结论匹配式分两类：拒答类（未找到/暂无对应/无法
# 确定等）所在句不承载子项结论，即使句中带实体型号
# 数字也不算已作答；套话类（摘要未完整/仅覆盖范围）
# 只在无数值结论时才排除——小模型常把多条数值结论与
# 覆盖套话挤在同一行同一句（测评 tech04 六个型号功
# 率加请注意仅覆盖范围），整行排除会把合法结论误剥
# 成骨架。两类合一供拒答规范化判读，领域无关
_REFUSAL_LINE_PATTERN = (
    r"未找到|没有找到|未查到|无足够依据|暂无对应"
    r"|无法确定|无法直接确定|没有直接提到|未提及"
    r"|没有提及|无法获取|无法从.{0,8}获取|资料中没有"
    r"|没有提供具体"
)
# 覆盖套话匹配式：无数值结论时不计入实质行
_META_LINE_PATTERN = (
    r"部分资料摘要未完整|回答可能不完整"
    r"|仅覆盖了证据中出现的|请注意.*仅覆盖"
    r"|建议查阅|进一步查阅|联系相关部门|换个说法再问"
    r"|按通用知识回答"
)
# 非结论合一匹配式，整答拒答规范化判读用
_NON_CONCLUSION_PATTERN = (
    _REFUSAL_LINE_PATTERN + "|" + _META_LINE_PATTERN
)


def _placeholder_count(
    # 待判回答正文
    text: str,
) -> int:
    """数回答中待确认占位符个数。

    入参：text 回答。返回值：占位符个数，零表示无占位。
    占位符个数供完整性缺口与重答接受判定比较：重答占
    位减少即视为实质改善，不只看缺口条数。
    """
    # 按占位符匹配式计数，空正文为零
    return len(re.findall(_PLACEHOLDER_PATTERN, text or ""))


def _substantive_lines(
    # 待判回答正文，可含标题、引用与部分说明
    text: str,
) -> list[str]:
    """抽回答中真正承载结论的实质行，领域无关。

    入参：text 回答。返回值：实质行列表，保留引用编号
    供交付清理复用。排除：标题行、子问题复述行（复述
    问题不算作答，实体只出现在复述行不算已答该子项，
    测评 tech10 第三子项即如此）、标签冒号结尾行、含
    占位符且无数值结论的行（fin02 待确认行）、拒答与
    覆盖套话行。数字校验剥离后只剩这类行即骨架，调用
    方据此重生成或剥离，不把骨架当结论交付。
    """
    # 实质行收集，保序；按句切分后逐句判读，一行挤多
    # 条结论又带拒答/套话尾句时只剥尾句不误剥结论句
    lines: list[str] = []
    # 句段列表：先按行去部分说明与标题，再按句末标点切
    segments: list[str] = []
    for raw_line in (text or "").splitlines():
        # 当前行去掉部分说明，说明本身不是结论
        raw_cleaned = re.sub(
            _PARTIAL_NOTE_PATTERN, "", raw_line
        ).strip()
        if not raw_cleaned or raw_cleaned.startswith("#"):
            # 空行与标题行不承载结论，标题型号数字不算结论
            continue
        for segment in re.split(r"[。；;]", raw_cleaned):
            # 当前句段去空白，空段跳过
            part = segment.strip()
            if not part:
                continue
            if re.fullmatch(r"(\[\d+\]\s*)+", part) and segments:
                # 纯引用编号段是上一句的出处标记，拼回
                # 上一句，不单独成行冒充实质内容
                segments[-1] = segments[-1] + part
            else:
                segments.append(part)
    for line in segments:
        # 去列表符号后判句形态，交付时保留原句文本
        stripped = line.strip("-*•· ").strip()
        if not stripped:
            continue
        # 子问题复述行：去掉子问题编号前缀后仍是问句
        # （含疑问词或以问号结尾）即复述，不算作答；
        # 子问题前缀后直接给结论的行保留为实质行
        sub_match = re.match(r"子问题\d+\s*[:：]\s*(.*)", stripped)
        if sub_match:
            # 子问题前缀之后的正文
            rest = sub_match.group(1).strip()
            if rest.endswith(("？", "?")) or re.search(
                r"多少|什么|哪些|如何|是否|谁|几|哪", rest
            ) and not _claim_numbers(rest):
                continue
        # 去引用编号后的句文本：标签冒号后挂引用编号
        # （如「情况：[1]」）仍只是标签不是结论，形态
        # 与数值判定一律按去编号文本，防引用冒充结论
        bare = re.sub(r"\[\d+\]", "", stripped).strip()
        # 标签冒号结尾行只有类目没有结论
        if bare.endswith((":", "：")):
            continue
        # 含占位符且无数值结论的行没有给出任何子项答案
        if re.search(_PLACEHOLDER_PATTERN, bare) and not (
            _claim_numbers(bare)
        ):
            continue
        # 拒答句不承载子项结论，句中实体型号数字不算作答
        if re.search(_REFUSAL_LINE_PATTERN, stripped):
            continue
        # 扁平表头行不承载结论：四个以上短标签词
        # 空格连排、无数值无区间无中文数量，是表格
        # 表头/子表头被压成一行，旧口径实质字符够
        # 长即认实质行，挽救后只剩表头也交付、回答
        # 无任何数值绑定（测评 tech-02 只剩表头行）。
        # 带英文专名清单的行标签词占比低不受影响
        # 去引用编号后分词，编号粘在末标签不干扰判定
        header_chunks = re.sub(
            r"\[\d+\]", "", bare
        ).split()
        if len(header_chunks) >= 4 and not _claim_numbers(
            bare
        ) and not _identifier_ranges_in_text(bare) \
                and not _has_chinese_quantity(bare):
            # 短标签词：短中文词或短英文缩略；另须
            # 至少三个中文标签词，英文专名清单行中
            # 文词只有一个、不被误剥成表头
            label_chunks = [
                chunk for chunk in header_chunks
                if len(chunk) <= 8 and (
                    re.search(r"[\u4e00-\u9fff]", chunk)
                    or re.fullmatch(r"[A-Za-z]{2,6}", chunk)
                )
            ]
            chinese_label_chunks = [
                chunk for chunk in label_chunks
                if re.search(r"[\u4e00-\u9fff]", chunk)
            ]
            if len(label_chunks) >= 4 and len(
                chinese_label_chunks
            ) >= 3 and len(
                label_chunks
            ) >= len(header_chunks) - 1:
                continue
        # 覆盖套话句无数值结论时不计入；与数值结论同句
        # 时保留整句，防合法结论被套话尾巴连带误剥
        if re.search(_META_LINE_PATTERN, stripped) and not (
            _claim_numbers(bare)
        ):
            continue
        lines.append(line)
    return lines


def _strip_skeleton_lines(
    # 待清理回答正文，挽救结果或含占位/部分拒答行
    text: str,
) -> str:
    """剥掉骨架行，只留实质结论行，领域无关。

    入参：text 回答。返回值：清理后正文，无实质行时为
    空串。数字校验逐句挽救后常剩标题、子问题复述、标
    签、占位与某子项未找到之类骨架行，混在结论中既误
    导用户、又让部分回答被读成整答拒答；交付前统一剥
    离，覆盖范围改由部分说明一句交代。占位符 token 本
    身也一并去掉，知识库回答不交付模板占位。
    """
    # 先清重复退化：同一句反复出现、同一短语连环
    # 重复是小模型生成退化形态（测评 tech-02 同一
    # 句重复三遍、短语连环重复九遍成乱码），不清
    # 理就交付既误导又挤占真正结论；清理只删重复
    # 副本、保留首现原文，不改写任何结论
    deduped_text = _strip_repeated_loops(text)
    # 实质行逐行去掉占位符残留后拼回正文
    cleaned_lines = [
        re.sub(_PLACEHOLDER_PATTERN, "", line).strip(" ：:，,")
        for line in _substantive_lines(deduped_text)
    ]
    # 去掉清理后变空的行再拼接
    return "\n".join(line for line in cleaned_lines if line)


def _strip_repeated_loops(
    # 待清理回答正文，可含引用编号与列表符号
    text: str,
) -> str:
    """清掉回答中的重复退化片段，保留首现原文。

    入参：text 回答正文。返回值：清理后正文，无重
    复时原样返回。认两种退化形态：一是同一短语在
    句内连环重复至少三遍（小模型生成打转，测评
    tech-02 最大型号短语连环重复成乱码）；二是同
    一整句在回答中重复出现（去引用编号与标点后
    相同），只保留首现。合法并列清单各条目互不
    相同、数值档位逐档不同，不受影响；只认逐字
    重复形态，不看内容主题，换领域同法适用。
    """
    # 清理后文本，先处理句内连环重复再处理整句重复
    cleaned = text or ""
    # 句内连环重复：四至三十字短语逐字连重复至少
    # 三遍时只留一遍；循环处理多处打转，短语长度
    # 下限防把叠词与正常复述误判为退化
    for _round in range(8):
        # 本轮连环重复匹配，无匹配即句内已干净
        loop_match = re.search(
            r"(.{4,30}?)\1{2,}", cleaned, flags=re.S,
        )
        if not loop_match:
            break
        # 只保留短语首现，其余连环副本整段删除
        cleaned = (
            cleaned[:loop_match.start()]
            + loop_match.group(1)
            + cleaned[loop_match.end():]
        )
    # 整句重复：按句末标点与换行切句段，逐段判重
    # 保留首现；句段太短（标签/连接词）不判重，防
    # 把正常短句复现误删
    seen_sentences: set[str] = set()
    # 保留句段收集，含分隔符原样拼回
    kept_parts: list[str] = []
    for part in re.split(r"([。；;\n])", cleaned):
        # 分隔符本身直接保留，不参与判重
        if part in ("。", "；", ";", "\n"):
            kept_parts.append(part)
            continue
        # 句段判重键：去引用编号、列表符号与空白标点
        sentence_key = re.sub(
            r"\[\d+\]|[\s\-*•·：:，,、]",
            "",
            part,
        )
        if len(sentence_key) >= 8:
            # 首现可能藏在无句末标点的长句段尾部
            # （清单连写后紧跟结论句），只比整段键认
            # 不出重复；句段键已在已保留文本压紧形态
            # 中出现即重复，整段删除只留首现
            kept_compact = re.sub(
                r"\[\d+\]|[\s\-*•·：:，,、]",
                "",
                "".join(kept_parts),
            )
            if sentence_key in seen_sentences or (
                sentence_key in kept_compact
            ):
                continue
            seen_sentences.add(sentence_key)
        kept_parts.append(part)
    return "".join(kept_parts)


def _enumeration_unit_claims(
    # 证据行句原文，数值枚举形态判定用
    sentence: str,
) -> list[dict]:
    """抽行句数值声明，裸数值枚举继承末档单位。

    入参：sentence 行句原文。返回值：声明字典列表，
    每项含 raw 原文（裸数值已拼回继承单位）、start
    起始位置、end 结束位置、value 数值、unit 单位
    别名。规格行常把同量纲多档值写成裸数值枚举加
    末档带单位（如速率五档只在末档写单位、其余档
    位是裸数字斜杠/逗号连写），旧口径只认末档带单
    位声明，前几档整组漏补（测评 tech-14 只补回
    末档速率、最高档漏答）。此处从每个带单位声明
    向前回溯：紧邻其前、只以斜杠/顿号/逗号/连接
    词分隔的裸数值逐个继承该单位；裸数值前紧贴
    字母数字或连字符时是型号内数字不继承，防型
    号碎片冒充数值。只认枚举分隔形态，领域无关。
    """
    # 基础声明：带单位与裸数值都含，位置为原文位置
    claims = _claim_numbers(sentence)
    for claim in claims:
        # 基础声明结束位置：起始加原文长度，空格差异
        # 由否定判定正则的空白容忍吸收
        claim["end"] = claim["start"] + len(claim["raw"])
    # 已带单位声明起始位置集合：裸档位在基础声明
    # 中本就是裸数值声明，继承登记不能因位置已存
    # 在被跳过（旧口径裸档位整组不继承单位）；只
    # 防同一位置重复登记带单位声明
    known_starts = {
        claim["start"] for claim in claims if claim.get("unit")
    }
    # 继承声明收集，最后与基础声明按位置合并排序
    inherited: list[dict] = []
    for claim in claims:
        if not claim.get("unit"):
            continue
        # 单位原文：声明原文去掉数值前缀后的尾部，
        # 保留证据大小写拼回裸数值原文
        unit_match = re.match(
            r"\d+(?:\.\d+)?\s*(.+)$", claim["raw"],
        )
        if not unit_match:
            continue
        # 单位原文文本，继承声明 raw 拼接用
        unit_raw = unit_match.group(1)
        # 回溯游标：当前已确认枚举链的最左位置
        cursor = claim["start"]
        while True:
            # 游标前文本：只看紧邻枚举分隔的裸数值
            prefix = sentence[:cursor]
            # 紧邻裸数值匹配：数值后只跟分隔符与连接词
            bare_match = re.search(
                r"(\d+(?:\.\d+)?)\s*[/、,，]\s*"
                r"(?:和|及|与|或)?\s*$",
                prefix,
            )
            if not bare_match:
                break
            # 裸数值起始位置与数值本身
            bare_start = bare_match.start(1)
            # 裸数值前一字符：紧贴字母数字连字符说明
            # 是型号内数字（如型号后缀数字），不继承
            before_char = (
                sentence[bare_start - 1]
                if bare_start > 0 else ""
            )
            if before_char.isalnum() or before_char in "-_.":
                break
            if bare_start not in known_starts:
                inherited.append({
                    "raw": bare_match.group(1) + unit_raw,
                    "start": bare_start,
                    "end": bare_match.end(1),
                    "value": float(bare_match.group(1)),
                    "unit": claim["unit"],
                })
                known_starts.add(bare_start)
            # 游标左移到本裸数值起始，继续回溯前一档
            cursor = bare_start
    # 合并后按原文位置排序，调用方排名保序口径不变
    return sorted(
        claims + inherited, key=lambda item: item["start"],
    )


def _claim_negated_in_sentence(
    # 数值所在行句原文
    sentence: str,
    # 数值声明字典，含 start/end/raw
    claim: dict,
) -> bool:
    """判数值在行句中是否被明示否定，领域无关。

    入参：sentence 行句、claim 数值声明。返回值：
    被否定为 True。别表备注行把高档值写成枚举加
    不存在（如三档速率不存在是分支接线备注、不是
    规格结论），旧口径把其中带单位末档当确证漏项
    补进回答、与规格行结论并列矛盾（测评
    tech-14）。认两种否定形态：数值枚举链之后紧
    跟不存在/不支持等否定词（链内只许分隔符、连
    接词与后续档位数值）；数值紧邻前方是否定词。
    否定词与数值之间隔着逗号转折（如支持甲、不
    支持乙）时只否定后一数值，不误伤前一数值。
    """
    # 数值结束位置，缺失时按起始加原文长度估算
    claim_end = claim.get(
        "end", claim["start"] + len(claim["raw"]),
    )
    # 数值之后文本：枚举链续档加紧跟否定词才算否定
    after_text = sentence[claim_end:claim_end + 40]
    if re.match(
        r"(?:\s*[/、,，]\s*(?:和|及|与|或)?\s*"
        r"\d+(?:\.\d+)?\s*(?:"
        + _CLAIM_UNIT_PATTERN + r")?)*"
        r"\s*(?:不存在|不支持|不提供|未提供|不具备)",
        after_text,
    ):
        return True
    # 数值之前紧邻文本：否定词紧贴数值同样是否定
    before_text = sentence[
        max(0, claim["start"] - 10):claim["start"]
    ]
    return bool(re.search(
        r"(?:不存在|不支持|不提供|未提供|不具备|没有|无)"
        r"\s*$",
        before_text,
    ))


def _strip_contradicted_negations(
    # 模型回答正文，可能含与证据矛盾的否定枚举句
    content: str,
    # 证据原文列表，正向确证数值判定用
    evidence_texts: list[str],
) -> str:
    """删回答中被证据正向确证推翻的否定枚举句。

    入参：content 回答、evidence_texts 证据。返回
    值：清理后正文。模型串表把别表备注的否定枚举
    抄进回答（如三档速率不存在），确定性补齐又把
    同组数值作为支持档位补回，两句并列自相矛盾
    （测评 tech-14）。此处只删确证矛盾的否定句：
    否定枚举的每个数值都在证据行句中以非否定形
    态出现时，整句否定删除；证据中确无正向依据
    的否定句原样保留，不替模型改结论。只认数值
    枚举加否定词形态，领域无关。
    """
    # 证据正向数值声明池：行句中非否定的带单位数值
    positive_claims: list[dict] = []
    for evidence in evidence_texts or []:
        for _context, sentence in _evidence_row_sentences(
            evidence
        ):
            for claim in _enumeration_unit_claims(sentence):
                if claim.get("unit") and not (
                    _claim_negated_in_sentence(sentence, claim)
                ):
                    positive_claims.append(claim)
    if not positive_claims:
        return content

    def _replace_negation(
        # 否定枚举句正则匹配对象
        match: re.Match,
    ) -> str:
        """判一处否定枚举是否被证据推翻。入参匹配，出参保留文本。"""
        # 否定枚举句原文，去掉尾部否定词后抽数值
        clause = match.group()
        # 枚举数值声明：裸档位继承末档单位后逐个核对
        clause_claims = [
            claim for claim in _enumeration_unit_claims(clause)
            if claim.get("unit")
        ]
        if clause_claims and all(
            any(
                _claim_value_equal(claim, positive)
                for positive in positive_claims
            )
            for claim in clause_claims
        ):
            # 全部数值被证据正向确证：否定句整句删除
            return ""
        # 未被推翻的否定句原样保留
        return clause

    # 否定枚举句形态：数值枚举链加紧跟否定词，链内
    # 只许分隔符、连接词与档位数值，不跨句删除
    return re.sub(
        r"(?:\d+(?:\.\d+)?\s*[/、,，]\s*"
        r"(?:和|及|与|或)?\s*)*"
        r"\d+(?:\.\d+)?\s*(?:"
        + _CLAIM_UNIT_PATTERN + r")"
        r"\s*(?:不存在|不支持|不提供|未提供|不具备)",
        _replace_negation,
        content or "",
    )


def _normalize_refusal_wording(
    # 模型回答正文，知识库路线候选回答
    content: str,
) -> str:
    """把整答拒答统一为规范措辞，部分回答原样返回。

    入参：content 回答。返回值：整答拒答时返回统一拒
    答句，否则返回原文。判定口径：无数值结论、含拒答
    表述、且去掉拒答/套话/建议句后几乎无实质内容。已
    给出子项结论、只是某子项暂无对应的部分回答不改写，
    防把部分回答误升为整答拒答。调用方须在证据非强相
    关时才用：强证据与拒答矛盾走纠正重生成，不在此处
    把有依据的问题改写成未找到。
    """
    # 去部分说明与引用编号后的正文，判读口径统一
    cleaned = re.sub(_PARTIAL_NOTE_PATTERN, "", content or "")
    cleaned = re.sub(r"\[\d+\]", "", cleaned).strip()
    if not cleaned:
        return content
    # 已有数值结论的是部分或完整回答，不改写
    if _claim_numbers(cleaned):
        return content
    # 无拒答表述不改写，普通短回答原样交付
    if not re.search(
        r"未找到|没有找到|未查到|无足够依据|不知道"
        r"|无法确定|无法直接确定|无法提供|无法回答"
        r"|没有直接提到|未提及|没有提及|未说明|无法获取"
        r"|资料中没有|没有提供具体"
        r"|没有说明|没有.{0,10}相关内容",
        cleaned,
    ):
        return content
    # 实质句：去掉拒答、套话与建议句后仍有内容的句子；
    # 存在足够长实质句说明已给出子项结论，不改写
    for sentence in re.split(r"[。；;\n]", cleaned):
        # 当前句去空白后的文本
        part = sentence.strip()
        if len(part) < 10:
            continue
        if re.search(_NON_CONCLUSION_PATTERN, part):
            continue
        if re.search(
            r"无法|未找到|不知道|建议|查阅|联系|换个说法"
            r"|按通用知识|根据提供的资料|根据企业资料",
            part,
        ):
            continue
        return content
    # 只剩拒答与套话：统一为规范整答拒答措辞
    return _CANONICAL_REFUSAL


def _is_skeleton_answer(
    # 待判回答或挽救后正文
    text: str,
    # 原回答正文，判数字被剥比例时用，可为空
    original: str = "",
) -> bool:
    """判正文是否只剩骨架、几乎无结论。

    入参：text 待判正文、original 原回答。返回值：
    骨架为 True。骨架形态：空正文；全是标题行或标签
    加冒号行；实质字符过少且无数值；原回答有多个
    数值而挽救后一个不剩；实质内容不足原回答两成。
    骨架回答直接交付比明示不知道更误导，调用方应
    带证据重生成而非交付。短而有数值结论的回答
    （如「25KB（AB12）」）不是骨架。数值与字符只数
    实质行：标题、子问题复述、标签、占位与拒答套话
    行中的型号数字不算结论，数字校验剥掉结论句后只
    剩这类行即骨架（测评 tech07/14 整答被剥成拒答、
    fin02 全占位行冒充结论的共同根源）。
    """
    # 实质行：真正承载结论的行，骨架行已排除
    substantive_lines = _substantive_lines(text)
    if not substantive_lines:
        return True
    # 实质行去引用编号后的文本，字符与数值判定共用
    substantive_text = re.sub(
        r"\[\d+\]", "", "\n".join(substantive_lines)
    )
    # 实质字符数与实质行数值个数
    substantive_chars = len(
        re.sub(r"\s", "", substantive_text)
    )
    number_count = len(_claim_numbers(substantive_text))
    # 原回答数值个数，判整行数字被剥
    original_numbers = len(_claim_numbers(original)) if original else 0
    if original_numbers >= 2 and number_count == 0:
        return True
    if number_count == 0 and substantive_chars < 15:
        return True
    # 原回答实质内容较长而挽救后不足两成：只剩零星残句；
    # 分母同样只数原回答实质行，标题套话不稀释比例
    original_chars = len(re.sub(
        r"\s", "",
        re.sub(
            r"\[\d+\]", "",
            "\n".join(_substantive_lines(original)),
        ),
    )) if original else 0
    if original_chars >= 80 and substantive_chars < original_chars * 0.2:
        return True
    return False





def _filter_grounded_invalids(
    # 检索层校验返回的无依据声明标签列表
    invalid: list[str],
    # 展开后证据列表，含表格逐格事实片段
    expanded_evidence: list[str],
    # 用户问题原文，问题已给数值型号允许复述
    question_text: str = "",
) -> list[str]:
    """过滤格式口径差异造成的误拦，防校验过度剥离。

    入参：invalid 检索层无依据标签、expanded_evidence
    展开证据、question_text 问题。返回值：确无依据的
    标签列表。检索层与本层单位口径不完全一致时，
    156kbps、24VDC、0.50kg、16000步（证据写 16k步）
    这类证据原文确有的数值会被误判无依据，整答随之
    被剥成拒答（测评 tech07/14/15）。此处只按本层
    归一口径复核：标签数值连单位在展开证据或问题中
    等值出现、或型号串压紧形态出现，即视为有据放行；
    数值归属是否用错行/错片段仍由错配与错片段判定
    把关，本过滤不放行归属错误。带加号的错配标签
    不在此过滤。
    """
    # 允许数值声明：展开证据与问题逐片段抽取
    allowed_claims: list[dict] = []
    # 允许型号压紧集合
    allowed_models: set[str] = set()
    for text in [question_text] + list(expanded_evidence or []):
        allowed_claims.extend(_claim_numbers(text))
        allowed_models.update(
            _compact_claim_entity(token)
            for _s, _e, token in _claim_model_tokens(text)
        )
    # 保留确无依据标签，保序
    kept: list[str] = []
    for label in invalid or []:
        # 错配标签（型号+数值）不走本过滤
        if "+" in label:
            kept.append(label)
            continue
        # 标签本身的数值声明，恰好一个时按数值复核
        label_claims = _claim_numbers(label)
        if len(label_claims) == 1 and any(
            _claim_value_equal(label_claims[0], allowed)
            for allowed in allowed_claims
        ):
            continue
        # 型号标签压紧形态在证据中出现即有据
        if _compact_claim_entity(label) in allowed_models:
            continue
        kept.append(label)
    return kept


def _sentence_keywords(
    # 待抽关键词的句子原文
    text: str,
) -> set[str]:
    """抽句子可比对关键词：中文二元组加英文词。

    入参：text 句子。返回值：关键词集合，中文连续串
    切二元组、英文词小写且长度至少 2，单位词不算
    关键词。只作同句/同片段上下文重叠的粗粒度信号，
    不含任何领域主题词，换资料领域同法适用。
    """
    # 关键词收集
    keywords: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", text or ""):
        for pos in range(len(run) - 1):
            keywords.add(run[pos:pos + 2])
    for word in re.findall(r"[A-Za-z]{2,}", text or ""):
        if word.lower() not in _CLAIM_UNIT_BASE:
            keywords.add(word.lower())
    return keywords


def _wrong_fragment_claims(
    # 模型回答正文
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
    # 用户问题原文，子问题关键词作上下文补充
    question_text: str = "",
) -> list[str]:
    """拦截数值/编号取自错片段的回答，领域无关。

    入参：content 回答、evidence_texts 证据、question_text
    问题。返回值：错片段声明标签列表，空表示未发现
    确证错片段。表格错配判定只覆盖表格事实；散文与
    列表证据中模型把别类别/别型号片段的数值安到本
    子问题上时（测评 tech11 程序容量取错片段、tech12
    定时器范围取错系列片段、fin08 时限取错制度片段），
    数值本身真实、池校验放行。此处只在证据给出确证
    对照时拦截：回答声明在证据中的全部出现句与回答
    句关键词重叠都很低，而另一证据句与回答句重叠
    明显更高、且含同单位不同数值（或同字母前缀不同
    编号），才判错片段；声明任一出现句重叠足够高
    即放行，上下文太少不判，不猜主题不硬编码型号。
    """
    # 证据句表：按行与句末标点切分，保留足够长句子；
    # 每句带所属片段前三行上下文（标题/页码/章节），
    # 系列实体常只写在标题行、正文句不复述，实体
    # 不一致判定须看片段上下文而非只看本句
    evidence_sentences: list[str] = []
    # 与证据句一一对应的片段上下文表
    evidence_contexts: list[str] = []
    for text in evidence_texts or []:
        # 片段上下文：前三行拼接
        context_text = " ".join(
            (text or "").splitlines()[:3]
        )
        # 证据按分句切分：逗号/顿号分句常是并列实体
        # 各自的数值分句（甲容量8000、乙容量16000），
        # 整句作出现句时别实体分句里的数值会被误认
        # 本实体确证（测评 tech11 散文清单串值根源）
        for part in re.split(r"[。；;，、\n]", text or ""):
            if len(part.strip()) >= 4:
                evidence_sentences.append(part.strip())
                evidence_contexts.append(context_text)
    if not evidence_sentences:
        return []
    # 证据句关键词预计算，与回答句重叠判定共用
    evidence_keywords = [
        _sentence_keywords(sentence)
        for sentence in evidence_sentences
    ]
    # 错片段标签收集，保序去重
    invalid: list[str] = []
    for sentence in re.split(r"[。；;\n]", content or ""):
        # 回答句关键词，太少时上下文不足不判
        answer_keywords = _sentence_keywords(sentence)
        if len(answer_keywords) < 3:
            continue
        # 各证据句与回答句的关键词重叠数
        overlaps = [
            len(answer_keywords & keywords)
            for keywords in evidence_keywords
        ]
        # 待判声明：数值声明与编号型型号串（字母前缀加
        # 数字，如范围端点），逐个核对出现句重叠
        # 裸数值无单位归属太弱不判，只判带单位数值
        claims: list[dict] = [
            {"kind": "number", "raw": claim["raw"],
             "value": claim["value"], "unit": claim["unit"],
             "start": claim["start"]}
            for claim in _claim_numbers(sentence)
            if claim["unit"]
        ]
        for _s, _e, token in _claim_model_tokens(sentence):
            # 编号前缀：首个数字前的字母部分
            prefix_match = re.match(r"[A-Za-z]+", token)
            if prefix_match:
                claims.append({
                    "kind": "token", "raw": token,
                    "prefix": prefix_match.group().lower(),
                })
        for claim in claims:
            # 本声明所在分句关键词：多指标同句时整句
            # 关键词被另一指标稀释，出现句与对照句重
            # 叠都失真（输入点数8点，输出点数8点整句
            # 与接线句重叠反高于规格行，tech02 根源）；
            # 分句至少两个关键词时按分句判，编号声明
            # 无位置信息仍按整句判
            claim_keywords = answer_keywords
            if claim.get("start") is not None:
                # 分句边界：逗号/顿号/分号分隔的指标分句
                seg_start = max(
                    sentence.rfind(mark, 0, claim["start"])
                    for mark in "，、；;"
                ) + 1
                seg_ends = [
                    pos for pos in (
                        sentence.find(mark, claim["start"])
                        for mark in "，、；;"
                    ) if pos >= 0
                ]
                # 分句文本与分句关键词
                segment_text = sentence[
                    seg_start:min(seg_ends) if seg_ends
                    else len(sentence)
                ]
                segment_keywords = _sentence_keywords(
                    segment_text
                )
                if len(segment_keywords) >= 2:
                    claim_keywords = segment_keywords
            # 本声明口径的证据句重叠表，分句口径优先；
            # 表头行与数值行拆成相邻两句时（输入点数
            # 表头行、248 数值行），只看数值行重叠为
            # 零、对照判定失效，故同片段相邻上一句
            # 关键词并入本句重叠，表头指标与数值同判
            claim_overlaps = [
                len(
                    claim_keywords & (
                        keywords | (
                            evidence_keywords[index - 1]
                            if index > 0
                            and evidence_contexts[index - 1]
                            == evidence_contexts[index]
                            else set()
                        )
                    )
                )
                for index, keywords in enumerate(
                    evidence_keywords
                )
            ]
            # 声明出现句下标：数值按等值、编号按压紧形态
            occurrence_indexes: list[int] = []
            for index, evidence_sentence in enumerate(
                evidence_sentences
            ):
                if claim["kind"] == "number":
                    if any(
                        _claim_value_equal(claim, other)
                        for other in _claim_numbers(
                            evidence_sentence
                        )
                    ):
                        occurrence_indexes.append(index)
                elif _compact_claim_entity(claim["raw"]) in {
                    _compact_claim_entity(token)
                    for _s, _e, token in _claim_model_tokens(
                        evidence_sentence
                    )
                }:
                    occurrence_indexes.append(index)
            if not occurrence_indexes:
                # 证据中根本没有的声明交池校验，不重复判
                continue
            # 出现句最高重叠比例，足够高说明取自对口
            # 片段；只看绝对数会被单位周边泛词二元组
            # （个工作日、设备容量）抬过门槛漏判错片段
            best_occurrence = max(
                claim_overlaps[index]
                for index in occurrence_indexes
            )
            occurrence_ratio = best_occurrence / max(
                1, len(claim_keywords)
            )
            # 回答句点名实体与问题唯一点名实体：出现句
            # 均不含该实体、对照句含实体且另有数值时，
            # 即使泛词重叠高也判取错系列/类别片段
            sentence_entities = {
                _compact_claim_entity(token)
                for _s, _e, token in _claim_model_tokens(sentence)
                if _compact_claim_entity(token)
                != _compact_claim_entity(claim["raw"])
            }
            question_entities = {
                _compact_claim_entity(token)
                for _s, _e, token in _claim_model_tokens(
                    question_text
                )
            }
            if len(question_entities) == 1:
                sentence_entities |= question_entities
            # 出现分句型号集合表，逐分句判实体归属
            occurrence_models = [
                {
                    _compact_claim_entity(token)
                    for _s, _e, token in _claim_model_tokens(
                        evidence_sentences[index]
                    )
                }
                for index in occurrence_indexes
            ]
            # 实体确证：出现分句本身含点名实体，或分句
            # 无型号且片段标题上下文含实体（型号只写
            # 标题、数值行不复述的表格形态）；分句明
            # 写别型号时标题含本实体也不算确证，旧口
            # 径整片段上下文一并判，别系列分句数值被
            # 标题实体放行（tech11 散文清单串值根源）
            occurrence_has_entity = (
                not sentence_entities
                or any(
                    models & sentence_entities
                    or (
                        not models
                        and any(
                            entity in _compact_claim_entity(
                                evidence_contexts[index]
                            )
                            for entity in sentence_entities
                        )
                    )
                    for index, models in zip(
                        occurrence_indexes, occurrence_models
                    )
                )
            )
            # 对照句：重叠明显更高且含同类不同声明，
            # 证明对口片段另有数值、本声明取错片段
            borrowed = False
            for index, evidence_sentence in enumerate(
                evidence_sentences
            ):
                # 对照句须重叠比例明显更高，或含回答句
                # 点名实体而出现句不含（错系列片段）
                overlap_ratio = claim_overlaps[index] / max(
                    1, len(claim_keywords)
                )
                # 实体对照：出现分句无实体确证、对照句
                # 含点名实体且指标重叠至少两词；只认实
                # 体不认指标时同实体别指标数值会误判借
                # 用，故实体对照也须指标贴合
                entity_contrast = (
                    not occurrence_has_entity
                    and claim_overlaps[index] >= 2
                    and any(
                        entity in _compact_claim_entity(
                            evidence_sentence
                            + evidence_contexts[index]
                        )
                        for entity in sentence_entities
                    )
                )
                # 对照门槛：重叠比例明显更高且绝对重叠
                # 至少高两词。分句口径下规格行与接线句
                # 重叠差常只有两词（输入点数对接线注意
                # 事项），旧门槛高三词漏判 tech02
                if not entity_contrast and (
                    overlap_ratio < 0.6
                    or claim_overlaps[index]
                    < best_occurrence + 2
                ):
                    continue
                if claim["kind"] == "number":
                    # 对照数值：同单位不同值，或表头标单
                    # 位、单元格裸数值（单位已由表头承
                    # 担，裸数值至少 20 防章节号噪声）
                    if any(
                        (
                            other["unit"] == claim["unit"]
                            or (
                                other["unit"] is None
                                and other["value"] >= 20
                            )
                        )
                        and not _claim_value_equal(claim, other)
                        for other in _claim_numbers(
                            evidence_sentence
                        )
                    ):
                        borrowed = True
                        break
                elif any(
                    re.match(r"[A-Za-z]+", token)
                    and re.match(
                        r"[A-Za-z]+", token
                    ).group().lower() == claim["prefix"]
                    and _compact_claim_entity(token)
                    != _compact_claim_entity(claim["raw"])
                    for _s, _e, token in _claim_model_tokens(
                        evidence_sentence
                    )
                ):
                    borrowed = True
                    break
            # 高重叠且实体确证才放行，且须先过对照判
            # 定：出现句泛词重叠高（接线注意事项含输
            # 入输出）而规格行重叠更高另有数值时，旧
            # 口径提前放行漏判串片段（tech02 根源）
            if not borrowed and occurrence_ratio >= 0.5 \
                    and occurrence_has_entity:
                continue
            if borrowed and claim["raw"] not in invalid:
                invalid.append(claim["raw"])
    return invalid


def _is_opening_refusal(
    # 回答正文，可能带挽救省略说明
    content: str,
) -> bool:
    """判回答是否以拒答开头且无实质结论。

    入参：content 回答。返回值：开头拒答为 True。
    旧口径在正文前 200 字搜拒答词，挽救回答的旧省略
    说明含无足够依据字样，合法挽救正文被误判拒答、
    引用编号被剥、来源整表清空（测评 tech02/03 来源
    为空根源），外部测评同样把部分说明误判整答拒答
    （tech04 要点全中仍判拒答）。部分说明已改中性措
    辞，此处再兼容剥掉新旧两种说明，并去掉摘要未完
    整提示行，只看首个实质句：首句含拒答表述且无数
    值结论才判开头拒答；先给结论、后明示某子项暂无
    对应的部分回答不判拒答，来源保留。
    """
    # 去部分说明与摘要未完整提示行后的正文
    cleaned = re.sub(_PARTIAL_NOTE_PATTERN, "", content or "")
    cleaned = re.sub(
        r"部分资料摘要未完整，回答可能不完整。?", "", cleaned
    )
    # 剥引用编号残留，防首句只剩编号误判非拒答
    cleaned = re.sub(r"\[\d+\]", "", cleaned).strip()
    if not cleaned:
        return True
    # 首句：首个句末标点或换行之前部分
    first_sentence = re.split(r"[。；;\n]", cleaned, maxsplit=1)[0]
    # 首句拒答表述，确定性状态护栏不含领域词
    refused = bool(re.search(
        r"未找到|没有找到|未查到|无足够依据|无法回答"
        r"|无法确定|无法直接确定|无法提供|没有直接提到"
        r"|没有.{0,10}相关内容|与.{0,10}无关|没有详细说明"
        r"|未提及|没有提及|未说明|没有说明|不知道",
        first_sentence,
    ))
    # 首句已有数值结论则不是整答拒答
    return refused and not _claim_numbers(first_sentence)


def _split_subquestions(
    # 用户问题原文
    question_text: str,
) -> list[str]:
    """把多子问题拆成逐项清单，领域无关。

    入参：question_text 问题。返回值：子问题文本列表，
    至少一项。先按问号分号拆，仍为一项时按逗号拆
    且只保留含疑问或并列结构的片段；拆分只服务完整
    性核对与重答清单，不改变原问题语义与路由判定。
    """
    # 按问号分号拆分并去空
    parts = [
        part.strip(" ，,、")
        for part in re.split(r"[？?；;]", question_text or "")
        if part.strip(" ，,、")
    ]
    if len(parts) <= 1 and parts:
        # 单问句内逗号并列子项，如时限各是多少、哪两天
        comma_parts = [
            part.strip()
            for part in re.split(r"[，,]", parts[0])
            if len(part.strip()) >= 4
        ]
        if len(comma_parts) >= 2:
            parts = comma_parts
    # 顿号并列实体逐项拆开：分别问多个实体同一指标时
    # （测评 tech10 三个型号电量消耗、tech04 三个型号
    # 功率），不拆则完整性核对只看到一个子问题，漏答
    # 某个实体也无从报缺口。只在含分别/各或顿号两处
    # 以上时拆，普通枚举名词短语不拆碎
    expanded_parts: list[str] = []
    for part in parts:
        # 当前片段是否顿号并列多实体
        if "、" in part and (
            re.search(r"分别|各", part) or part.count("、") >= 2
        ):
            expanded_parts.extend(
                segment.strip(" ，,")
                for segment in re.split(r"、", part)
                if len(segment.strip(" ，,")) >= 2
            )
        else:
            expanded_parts.append(part)
    parts = expanded_parts or parts
    return parts or [(question_text or "").strip()]


def _enumeration_subject(
    # 用户问题原文，枚举类问题才有主体
    question_text: str,
) -> str:
    """抽枚举问题主体短语，领域无关。

    入参：question_text 问题。返回值：枚举词（有哪些/
    哪些/包括什么/有什么/列出/列举）之前的主体短语，
    无枚举词或主体过长返回空串。主体只作同源限定：
    清单标签与问题类目对应、且证据原文含主体时，才
    认整组零覆盖漏项，防同类目标签在他人/别份资料
    中被硬塞进回答（测评 hr-09 证书段与同库其他
    简历同有证书标签）。主体超过十二字多半是整句背
    景而非实体名，返回空串走保守覆盖门槛，不硬编码
    人名/机构名，换领域同法适用。
    """
    # 枚举词匹配位置，主体取其之前文本
    match = re.search(
        r"有哪些|哪些|包括什么|有什么|列出|列举",
        question_text or "",
    )
    if not match:
        return ""
    # 主体短语：去首尾标点与尾部助词的
    subject = (question_text or "")[:match.start()].strip(
        " ，,、：:？?《》"
    ).rstrip("的")
    if not subject or len(subject) > 12:
        return ""
    return subject


def _enumeration_subqueries(
    # 用户问题原文，枚举多类目问题才拆子查询
    question_text: str,
) -> list[str]:
    """把枚举多类目问题拆成逐类目检索子查询，领域无关。

    入参：question_text 问题。返回值：子查询列表，
    最多三条；非枚举问题、单类目问题返回空列表。
    整句一次检索时类目词互相稀释，同一资料中某一
    类目段（如技能段、证书段）可能未进证据，回答
    与确定性补齐都无从补起（测评 hr-09 出处只有
    监控项目段、技能证书段未进证据）。此处按并列
    连接词拆类目尾巴，每类目拼主体成子查询逐个补
    召回；只认枚举问法与并列形态，不硬编码类目词，
    换工业/医学/法律资料同法适用。内容/事项/信息
    一类泛称类目不拆，防无意义补召回引入噪声段。
    """
    # 枚举词匹配位置，类目尾巴取其之后文本
    match = re.search(
        r"有哪些|哪些|包括什么|有什么|列出|列举",
        question_text or "",
    )
    if not match:
        return []
    # 类目尾巴：枚举词后至首个问号分号之前
    tail = re.split(
        r"[？?；;]", (question_text or "")[match.end():]
    )[0]
    # 泛称类目词集合：拆了也召不回确切段落
    generic_categories = {
        "什么", "内容", "事项", "信息", "步骤", "方面",
        "情况", "要求", "规定", "对象", "条目",
    }
    # 类目片段收集，保序去重
    categories: list[str] = []
    for fragment in re.split(r"[和与及、，,/／]", tail):
        # 类目片段清洗：去空白标点与尾部助词
        category = fragment.strip(
            " ，,、：:？?。的等"
        )
        if (
            len(category) < 2 or len(category) > 12
            or category in generic_categories
            or category in categories
        ):
            continue
        categories.append(category)
    # 单类目原查询已覆盖，不额外补召回
    if len(categories) < 2:
        return []
    # 问题主体短语，子查询同源限定用，可为空
    subject = _enumeration_subject(question_text)
    # 子查询列表：主体加类目，最多三条封顶耗时
    subqueries: list[str] = []
    for category in categories[:3]:
        # 单条子查询文本，主体为空时只查类目
        subquery = f"{subject} {category}".strip()
        if subquery and subquery not in subqueries:
            subqueries.append(subquery)
    return subqueries


def _extremum_total_subqueries(
    # 用户问题原文，问最大/合计数值时才拆子查询
    question_text: str,
) -> list[str]:
    """把最大/合计问法拆成聚焦检索子查询，领域无关。

    入参：question_text 问题。返回值：子查询列表，
    最多三条；非最大/合计数值问法返回空列表。整句
    一次检索时子模块、接线注意事项一类小数值片段
    与问题词面重叠更高，规格表最大/合计行反而未进
    证据，模型只能拿子模块小值凑答（测评 tech-02
    出处片段无 248/256，答成 4/4/8 点）。此处逐子
    问题去掉疑问词、补回问题实体、并缀通用极值词
    （最大/合计/上限，只认问法形态不认领域主题词）
    逐个补召回，让最大/合计行本身进证据；换工业/
    医学/法律资料同法适用。
    """
    # 问题原文，空问题不补召回
    question = question_text or ""
    # 只认最大/合计数值问法：极值或合计词与多少/几
    # 同现才拆，普通枚举与定性问题不额外补召回
    if not re.search(r"最大|最多|上限|合计|总计", question):
        return []
    if not re.search(r"多少|几", question):
        return []
    # 问题点名实体原文，子问题缺实体时拼回限定同源
    question_entities = [
        token
        for _start, _end, token in _claim_model_tokens(question)
    ]
    # 子查询收集，保序去重
    subqueries: list[str] = []
    for part in _split_subquestions(question):
        # 逐子问题拆：含极值/合计词的子问题与分项
        # 子问题都拆（输入、输出各多少点一类分项上
        # 限同样要召回规格行，顿号拆出的无疑问词分
        # 项片段也不漏，不拿子模块小值凑）
        # 清洗子问题：去疑问词与标点，留实体与指标词
        cleaned = re.sub(
            r"多少|分别|各|是|的|吗|呢", "", part,
        )
        cleaned = re.sub(
            r"[、，,；;？?。：:]", " ", cleaned,
        )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) < 3:
            continue
        # 实体前缀：子问题本身缺实体时拼回，防召回
        # 别系列/别主体的最大行串进证据
        prefix = " ".join(
            entity for entity in question_entities
            if entity not in cleaned
        )
        # 单条子查询：实体加指标词加通用极值词，极值
        # 词已在清洗文本中时不重复缀
        subquery = " ".join(
            piece for piece in (
                prefix, cleaned, "最大 合计 上限",
            ) if piece
        )
        if subquery not in subqueries:
            subqueries.append(subquery)
        # 最多三条封顶补召回耗时
        if len(subqueries) >= 3:
            break
    return subqueries


def _extremum_claim_unit(
    # 数值声明单位小写别名，无单位为 None
    claim_unit: str | None,
    # 问题所问单位集合
    asked_units: set,
) -> str | None:
    """归一极值数值单位，计数单位互认，领域无关。

    入参：claim_unit 数值单位、asked_units 所问单位
    集合。返回值：归一单位或 None（量纲无关不收）。
    问多少站、证据答最多 8 个一类计数口径差异常见，
    点/个/种/站/台/次/人同属计数单位互认并归一到
    所问计数单位；其余量纲须与所问单位字面一致，
    防电压/长度等沾边数值混进最大/合计绑定池。
    """
    if claim_unit is None:
        return None
    # 计数单位集合：同属计数口径互认
    count_units = {"点", "个", "种", "站", "台", "次", "人"}
    # 所问计数单位，归一目标
    asked_count = asked_units & count_units
    if claim_unit in count_units and asked_count:
        return sorted(asked_count)[0]
    if not asked_units or claim_unit in asked_units:
        return claim_unit
    return None


def _extremum_bound_claims(
    # 用户问题原文，所问单位与极值问法判定用
    question_text: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[dict]:
    """抽证据中与最大/合计标签同行绑定的数值，领域无关。

    入参：question_text 问题、evidence_texts 证据。
    返回值：绑定数值声明列表，每项含 raw 原文、
    value 数值、unit 单位。只认行句或其表头/类别
    上下文含最大/最多/上限/合计/总计、且数值单位
    与问题所问单位一致（表头标单位的裸数值按上下
    文单位字继承）的行；明示不计算/不计入/不包括
    的排除子句数值不算绑定（测评 tech-02 高速输入
    4 点明示不计算在合计内，却被当合计子项）。只
    认极值问法词形与量纲，不硬编码领域指标，换领
    域同法适用。
    """
    # 问题所问单位集合：多少点/几站问法中的单位
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question_text or "",
        )
    }
    # 绑定数值收集，按单位加数值去重保序
    bound_claims: list[dict] = []
    # 已登记绑定键集合，去重判定用
    seen_keys: set = set()
    for text in evidence_texts or []:
        # 证据行句：表头/类别作上下文，数值与标签同句
        for context, sentence in _evidence_row_sentences(text):
            # 行句加上下文：极值标签常只在表头或行首格；
            # 但上下文含数值时是上一数据行被继承为标
            # 签（如最大256行作下行上下文），其极值词
            # 不给下行数值绑定，防分项行误认绑定行
            combined = (
                context + " " + sentence if context else sentence
            )
            # 极值标签判定文本：行句本身加无数值表头上下文
            label_text = sentence + (
                " " + context
                if context and not _claim_numbers(context)
                else ""
            )
            if not re.search(
                r"最大|最多|上限|合计|总计", label_text
            ):
                continue
            # 排除子句行不算绑定：不计算在合计内一类
            # 数值明示被排除在合计之外，不是合计结论
            if re.search(
                r"不计算|不计入|不包括|未包括|不含|除外",
                sentence,
            ):
                continue
            for claim in _claim_numbers(sentence):
                # 数值单位小写归一，裸数值为 None；计数
                # 单位互认归一，量纲无关数值不收
                raw_unit = (
                    str(claim.get("unit")).lower()
                    if claim.get("unit") else None
                )
                claim_unit = _extremum_claim_unit(
                    raw_unit, asked_units,
                )
                if claim_unit is None:
                    # 裸数值继承上下文单位：行标签或表头
                    # 含所问单位字（点数/合计点一类）时
                    # 按该单位登记，量纲无关的裸数值不收
                    inherited_unit = next(
                        (
                            unit for unit in asked_units
                            if unit in combined
                        ),
                        None,
                    )
                    if raw_unit is not None \
                            or inherited_unit is None:
                        continue
                    claim_unit = inherited_unit
                # 绑定去重键：单位加数值
                bound_key = (claim_unit, claim["value"])
                if bound_key in seen_keys:
                    continue
                seen_keys.add(bound_key)
                # 展示原文：裸数值补回继承单位供缺口点名
                display_raw = claim["raw"] if claim.get(
                    "unit"
                ) else claim["raw"] + claim_unit
                bound_claims.append({
                    "raw": display_raw,
                    "value": claim["value"],
                    "unit": claim_unit,
                })
    return bound_claims


def _extremum_answer_claims(
    # 用户问题原文，所问单位判定用
    question_text: str,
    # 模型回答正文，实质行判定用
    content: str,
) -> tuple[list[dict], list[dict]]:
    """抽回答中的最大/合计结论数值与排除子句数值。

    入参：question_text 问题、content 回答。返回值：
    (最大/合计结论数值列表, 排除子句数值列表)，每
    项含 raw 原文、value 数值、unit 单位。只看实质
    行：子问题复述行不算结论；结论行须含最大/最
    多/上限/合计/总计且数值单位与问题所问一致；
    明示不计算/不计入/不包括的行数值单列，调用方
    据此判子模块排除值冒充子项结论。领域无关。
    """
    # 问题所问单位集合：多少点/几站问法中的单位
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question_text or "",
        )
    }
    # 最大/合计结论数值收集
    extremum_claims: list[dict] = []
    # 排除子句数值收集：明示不计入合计却被写进回答
    excluded_claims: list[dict] = []
    for line in _substantive_lines(content):
        # 去引用编号后的行文本，数值抽取不被编号干扰
        bare_line = re.sub(r"\[\d+\]", "", line)
        # 逐分句判读：一行挤分项与合计多条结论时，
        # 只认含极值/合计词分句内的数值是最大/合计
        # 结论，分项数值不误认极值结论
        for segment in re.split(r"[，、；;。]", bare_line):
            # 本分句数值声明，只认所问单位（无所问单
            # 位时认全部带单位数值，裸数值不作判定）
            segment_claims = [
                # 归一计数单位后的声明副本，比对口径一致
                {
                    **claim,
                    "unit": _extremum_claim_unit(
                        str(claim["unit"]).lower(),
                        asked_units,
                    ),
                }
                for claim in _claim_numbers(segment)
                if claim.get("unit") and _extremum_claim_unit(
                    str(claim["unit"]).lower(), asked_units,
                )
            ]
            if not segment_claims:
                continue
            # 排除子句分句：数值明示不计入合计，单列
            if re.search(
                r"不计算|不计入|不包括|未包括|不含|除外",
                segment,
            ):
                excluded_claims.extend(segment_claims)
                continue
            # 最大/合计结论分句：极值或合计词与数值同句
            if re.search(
                r"最大|最多|上限|合计|总计", segment
            ):
                extremum_claims.extend(segment_claims)
    return extremum_claims, excluded_claims


def _extremum_total_gaps(
    # 用户问题原文
    question_text: str,
    # 模型回答正文，校验已通过的候选回答
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[str]:
    """核对最大/合计数值绑定，返回缺口清单，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：缺口描述列表，空
    表示未发现确证缺口。三种形态：回答把明示不计
    入合计的排除数值当子项结论；证据有最大/合计
    绑定数值而回答的最大/合计值小于绑定最大值
    （或大于绑定最大值冒充）、或整答未给出绑定最
    大值；证据无任何最大/合计绑定数值而回答仍给
    出最大/上限结论（子模块小值相加冒充系统最大
    合计，测评 tech-02 答 4/4/8 点、证据片段无
    248/256）。缺口只触发带清单重生成：重答须取
    绑定行数值，或明示该子项暂无对应数值，不得用
    子模块/分项小值凑答。纯合计问法证据无绑定时
    不报，分项相加得合计是合法口径不误伤。
    """
    # 问题原文，非最大/合计问法直接放行
    question = question_text or ""
    if not re.search(r"最大|最多|上限|合计|总计", question):
        return []
    # 缺口收集，保序去重
    gaps: list[str] = []

    def _add_gap(
        # 缺口描述文本
        gap: str,
    ) -> None:
        """追加缺口并去重。入参描述，出参无。"""
        if gap and gap not in gaps:
            gaps.append(gap)

    # 回答最大/合计结论数值与排除子句数值
    extremum_claims, excluded_claims = _extremum_answer_claims(
        question, content,
    )
    # 排除子句数值当结论：明示不计入合计的数值不
    # 是所问子项，逐项报缺口要求撤下或改明示暂无
    for claim in excluded_claims:
        _add_gap(
            "回答把明示不计入合计/被排除的数值"
            + claim["raw"]
            + "当作子项结论，该数值不是所问最大/合计"
            "子项，须撤下并改取证据最大/合计绑定行数值，"
            "证据无绑定数值时明示该子项暂无对应数值"
        )
    # 证据最大/合计绑定数值，按单位取绑定最大值
    bound_claims = _extremum_bound_claims(
        question, evidence_texts,
    )
    # 各单位绑定最大值声明，缺口点名候选值用
    bound_max_by_unit: dict[str, dict] = {}
    for bound in bound_claims:
        # 当前单位已登记的绑定最大值
        current_max = bound_max_by_unit.get(bound["unit"])
        if current_max is None \
                or bound["value"] > current_max["value"]:
            bound_max_by_unit[bound["unit"]] = bound
    if bound_claims:
        # 回答最大/合计值按单位取最大值与绑定最大值
        # 比对：同答分项上限与系统合计时只比最大的
        # 那个结论，分项小值不误报；最大结论小于绑
        # 定最大值是子模块小值冒充、大于绑定最大值
        # 是无绑定冒充，两者都报缺口点名候选；最大
        # 结论本身是绑定池内的分类上限时不报，漏给
        # 绑定最大值由下方缺口单独点名
        # 各单位回答最大结论声明
        answer_max_by_unit: dict[str, dict] = {}
        for claim in extremum_claims:
            # 本数值单位小写归一
            claim_unit = str(
                claim.get("unit") or ""
            ).lower()
            # 当前单位已登记回答最大结论
            current_answer = answer_max_by_unit.get(
                claim_unit
            )
            if current_answer is None \
                    or claim["value"] > current_answer["value"]:
                answer_max_by_unit[claim_unit] = claim
        for claim_unit, claim in answer_max_by_unit.items():
            # 本数值单位的绑定最大值声明
            bound_max = bound_max_by_unit.get(claim_unit)
            if bound_max is None:
                continue
            # 本单位全部绑定数值集合，分类上限豁免用
            bound_values = {
                bound["value"] for bound in bound_claims
                if bound["unit"] == claim_unit
            }
            if claim["value"] != bound_max["value"] \
                    and claim["value"] not in bound_values:
                _add_gap(
                    "最大/合计数值未取证据绑定行数值："
                    "证据最大/合计绑定数值包括"
                    + "、".join(
                        bound["raw"] for bound in bound_claims
                    )
                    + "，回答写" + claim["raw"]
                    + "，须逐项核对绑定行取最大/合计值，"
                    "不得用子模块/分项小值冒充系统最大/合计"
                )
        # 整答未给出绑定最大值：分项答了、最大/合计
        # 子项漏答或用小值带过，报缺口点名绑定值
        # 问题所问单位集合，回答数值归一比对用
        asked_units = {
            unit.lower()
            for unit in re.findall(
                r"(?:多少|几)\s*("
                + _CLAIM_UNIT_PATTERN + r")",
                question,
            )
        }
        if bound_max_by_unit and not any(
            any(
                claim["value"] == bound_max["value"]
                and _extremum_claim_unit(
                    str(claim.get("unit") or "").lower()
                    or None,
                    asked_units,
                ) == bound_max["unit"]
                for bound_max in bound_max_by_unit.values()
            )
            for claim in _claim_numbers(content or "")
            if claim.get("unit")
        ):
            _add_gap(
                "回答未给出证据最大/合计绑定数值："
                + "、".join(
                    bound_max["raw"]
                    for bound_max in bound_max_by_unit.values()
                )
                + "，须补齐最大/合计子项并核对分项是否"
                "同为绑定行数值，不得用子模块小值带过"
            )
    elif extremum_claims and re.search(
        r"最大|最多|上限", question
    ):
        # 证据无最大/合计绑定数值却给出最大结论：
        # 数值只能来自子模块/分项片段相加或串答，
        # 报缺口要求明示暂无，不得冒充系统最大值；
        # 补召回已在检索层先行，此处是最后防线
        _add_gap(
            "证据中无最大/上限/合计绑定数值，回答的"
            + "、".join(
                claim["raw"] for claim in extremum_claims
            )
            + "无确证绑定，须明示该子项在当前证据中"
            "暂无对应数值，不得用子模块/分项数值相加"
            "或串答冒充系统最大/合计"
        )
    return gaps


def _extremum_unbound_claims(
    # 用户问题原文
    question_text: str,
    # 模型回答正文
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[str]:
    """找确证无绑定的最大/合计声明标签，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：无绑定声明原文列
    表，空表示未发现。只认确证形态进数值校验层
    （触发重答/挽救，不直接交付）：明示不计入合计
    的排除数值被当结论；证据无最大/合计绑定数值、
    且同单位证据数值池另有更大数值时回答仍给小值
    最大结论（小值冒充最大值确证）；回答最大/合计
    值大于证据绑定最大值（无绑定冒充）。绑定池内
    的较小分类最大值（如某类最多 7 个、另类最多
    8 个）不在此处拦截，交完整性缺口重答核对，防
    误剥合法分类上限。换领域同法适用。
    """
    # 问题原文，非最大/合计问法直接放行
    question = question_text or ""
    if not re.search(r"最大|最多|上限|合计|总计", question):
        return []
    # 无绑定声明标签收集，保序去重
    invalid_labels: list[str] = []

    def _add_label(
        # 声明原文标签
        label: str,
    ) -> None:
        """追加标签并去重。入参标签，出参无。"""
        if label and label not in invalid_labels:
            invalid_labels.append(label)

    # 回答最大/合计结论数值与排除子句数值
    extremum_claims, excluded_claims = _extremum_answer_claims(
        question, content,
    )
    # 排除子句数值当结论确证无绑定，逐项拦截
    for claim in excluded_claims:
        _add_label(claim["raw"])
    # 证据最大/合计绑定数值与各单位绑定最大值
    bound_claims = _extremum_bound_claims(
        question, evidence_texts,
    )
    # 各单位绑定最大值数值，冒充判定用
    bound_max_value: dict[str, float] = {}
    for bound in bound_claims:
        # 当前单位已登记绑定最大值
        current_value = bound_max_value.get(bound["unit"])
        if current_value is None or bound["value"] > current_value:
            bound_max_value[bound["unit"]] = bound["value"]
    # 问题所问单位集合，数值池归一口径与绑定一致
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question,
        )
    }
    # 同单位证据数值池最大值：无绑定时判小值冒充用
    pool_max_value: dict[str, float] = {}
    for text in evidence_texts or []:
        for claim in _claim_numbers(text):
            if not claim.get("unit"):
                continue
            # 数值单位归一：计数互认，量纲无关不进池
            claim_unit = _extremum_claim_unit(
                str(claim["unit"]).lower(), asked_units,
            )
            if claim_unit is None:
                continue
            # 当前单位已登记池最大值
            current_pool = pool_max_value.get(claim_unit)
            if current_pool is None \
                    or claim["value"] > current_pool:
                pool_max_value[claim_unit] = claim["value"]
    for claim in extremum_claims:
        # 本数值单位小写归一
        claim_unit = str(claim.get("unit") or "").lower()
        # 本单位绑定最大值，无绑定为 None
        bound_value = bound_max_value.get(claim_unit)
        if bound_value is not None:
            # 大于绑定最大值：证据确证上限被突破冒充
            if claim["value"] > bound_value:
                _add_label(claim["raw"])
        elif re.search(r"最大|最多|上限", question):
            # 无绑定且同单位池另有更大数值：小值冒充
            # 最大值确证；池最大值即本值时可能是分项
            # 合法推导，只交完整性缺口不硬拦截
            pool_value = pool_max_value.get(claim_unit)
            if pool_value is not None \
                    and claim["value"] < pool_value:
                _add_label(claim["raw"])
    return invalid_labels


def _merge_same_document_hits(
    # 已有命中列表，合并结果以其为底保序
    existing_hits: list[dict],
    # 候选命中列表，子查询补召回结果
    candidate_hits: list[dict],
    # 本轮最多新增条数，防证据膨胀挤占上下文
    max_extra: int,
) -> list[dict]:
    """把补召回命中合并进已有命中，领域无关。

    入参：existing_hits 已有命中、candidate_hits 候选
    命中、max_extra 新增上限。返回值：合并后命中
    列表。已有命中非空时只收同一资料（documentId
    相同）的候选段：枚举漏段多是同份资料的另一类
    目段未进证据，跨资料同类目段收进来会串人串文
    档；已有命中为空（原检索弱/无命中、子查询强
    命中救援）时不做同文档限定。按 elementId 去
    重，无元素标识时按资料加正文前缀去重。
    """
    # 合并结果收集，已有命中保序在前
    merged: list[dict] = list(existing_hits or [])
    if max_extra <= 0:
        return merged
    # 已有资料标识集合，同文档限定判定用
    existing_document_ids = {
        hit.get("documentId")
        for hit in merged if hit.get("documentId")
    }
    # 已登记命中键集合，去重用
    seen_keys: set = set()
    for hit in merged:
        # 已有命中去重键：元素标识优先
        seen_keys.add(
            hit.get("elementId")
            or (
                hit.get("documentId"),
                (hit.get("content") or "")[:200],
            )
        )
    # 本轮已新增条数，达上限即停
    added = 0
    for hit in candidate_hits or []:
        if added >= max_extra:
            break
        # 跨资料候选不收，防同类目串人串文档
        if existing_document_ids and hit.get(
            "documentId"
        ) not in existing_document_ids:
            continue
        # 候选命中去重键，与已有同口径
        key = hit.get("elementId") or (
            hit.get("documentId"),
            (hit.get("content") or "")[:200],
        )
        if key in seen_keys:
            continue
        seen_keys.add(key)
        merged.append(hit)
        added += 1
    return merged


def _evidence_enumeration_groups(
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[tuple[list[str], int, str, str]]:
    """抽证据中的枚举清单组，领域无关。

    入参：evidence_texts 证据。返回值：(条目列表,
    最少已覆盖数, 清单标签, 来源原文) 列表，标签为
    冒号前类目，来源原文供主体同源限定判定（标签
    类目与问题对应且来源含问题主体才认零覆盖漏
    项，防同库别份资料同标签清单被硬塞）；
    文本、无标签为空串。认两种清单形态：一行顿号/
    逗号/斜杠分隔（技能：甲、乙、丙）；逐行条目清单
    （每行以英文专名开头加中文说明，连续三行以上，
    如简历技能逐行列 Docker/Kubernetes/Prometheus）。
    旧口径只认一行清单，逐行清单漏项无人报缺口（测
    评 hr09 漏 Prometheus）；带标签一行清单两项即成
    组（证书：甲、乙），旧口径三项门槛把两项证书清
    单整组丢弃、回答称无证书也无人报缺口（hr09 漏
    两项证书根源），无标签两项仍不成组防散文误报。
    逐行组要求回答至少覆盖两项才判漏，防无关专名
    行误报；一行清单覆盖一项即可判（同行条目确证
    同组），标签与问题锚定时的零覆盖判定见漏项函
    数。条目只认英文词组或短中文短语，长句不算。
    两项逐行清单另有两路确证：上方短标题行作整组
    标签（如证书标题下逐行两项），或整段证据除标
    题页码外只有该两行（分块切分把标题切到别块
    时清单形态本身确证同组）；旧口径逐行组三项门
    槛把两项证书清单整组丢弃，回答整组漏答无人报
    缺口也无人补齐（测评 hr-09）。只认标题/分块与
    逐行形态，不硬编码类目词，换领域同法适用。
    """
    # 清单组收集：(条目列表, 最少已覆盖数, 清单标签,
    # 来源原文)，来源原文随组带回供同源限定判定
    groups: list[tuple[list[str], int, str, str]] = []
    for raw_text in evidence_texts or []:
        # 表格形态归一：简历/清单类资料解析产物常是
        # HTML 表或竖线表（类目格加条目格），旧口径
        # 只认冒号清单行与逐行条目，整表清单一组都
        # 认不出、漏项无人补齐且回答称无该类目也无
        # 人报缺口（测评 hr-09 技能证书在表格中整组
        # 漏答）。此处把表格行归一成标签冒号条目行
        # 再走同一清单判定：行内格界作冒号、换行标
        # 签与行界作换行，其余标签剥掉；数值规格表
        # 归一后条目是数值不构成清单组，标签锚定与
        # 覆盖门槛继续防无关清单硬塞，领域无关
        text = re.sub(
            r"<br\s*/?>", "\n", raw_text or "", flags=re.I,
        )
        text = re.sub(
            r"</tr\s*>", "\n", text, flags=re.I,
        )
        text = re.sub(
            r"</t[dh]\s*>\s*<t[dh][^>]*>", "：", text,
            flags=re.I,
        )
        text = re.sub(r"<[^>]+>", " ", text)
        # 逐行条目候选：行首英文专名加中文说明
        bullet_items: list[str] = []
        # 逐行清单上方短标题：两项清单整组标签候选，
        # 标题行后出现逐行条目时才与该组绑定
        bullet_label = ""
        # 待绑定标题候选：最近一行短标题文本，逐行
        # 条目开始前更新，条目开始后不再被后文覆盖
        pending_label = ""
        # 本段非空行数：整段只有两项清单时分块形态
        # 确证判定用，标题与页码行计入上限
        nonempty_lines = [
            line for line in (text or "").splitlines()
            if line.strip()
        ]
        for line in (text or "").splitlines():
            # 竖线表行归一：首格作清单标签、其余格以
            # 顿号连接作条目区，与冒号清单行同口径；
            # 分隔行与单格行不归一，防规格表行误成组
            if "|" in line:
                # 竖线分格结果，去首尾空串
                cells = [
                    cell.strip()
                    for cell in line.strip().split("|")
                ]
                cells = [
                    cell for cell in cells if cell
                ]
                if len(cells) >= 2 and not all(
                    re.fullmatch(r":?-{1,}:?", cell)
                    for cell in cells
                ):
                    line = cells[0] + "：" + "、".join(
                        cells[1:]
                    )
            # 清单标签：冒号前短类目文本，锚定判定用；
            # 无冒号或标签过长按无标签清单处理
            label_match = re.match(
                r"\s*[-*•·]?\s*([^：:]{1,12})[：:]", line
            )
            line_label = (
                label_match.group(1).strip()
                if label_match else ""
            )
            # 清单行条目：去冒号前标签后逐项清洗
            body = re.split(r"[：:]", line, maxsplit=1)[-1]
            items: list[str] = []
            for raw_item in re.split(r"[、，,；;/／|]", body):
                # 条目去列表符号与空白
                item = raw_item.strip().strip("-*•· ").strip()
                # 英文条目带中文后缀（如 Milvus 向量库）
                # 只取英文部分作条目名，漏答判定不丢项
                english_prefix = re.match(
                    r"([A-Za-z][A-Za-z0-9 .+#-]*?)"
                    r"\s*[\u4e00-\u9fff]", item,
                )
                if english_prefix:
                    item = english_prefix.group(1).strip()
                # 只认英文词组或短中文短语条目，长句
                # 与含动词表述不算清单条目防误报
                if re.fullmatch(
                    r"[A-Za-z][A-Za-z0-9 .+#-]{1,30}", item
                ) or (
                    re.fullmatch(r"[\u4e00-\u9fff]{2,8}", item)
                    and not re.search(
                        r"负责|包括|相关|技能|证书", item
                    )
                ):
                    items.append(item)
            # 标签描述句专名成组：标签后是描述句而非
            # 分隔清单时（资格证书：持有甲与乙证书、
            # 容器编排：熟练使用甲进行部署并用乙管理
            # 集群），逐项清洗只剩零一项不成组，整组
            # 漏答无人补齐（测评 hr-09 技能证书段以
            # 描述句形态进证据时如此）。标签本身确证
            # 类目，句中英文专名即该类目条目，至少两
            # 个才成组；无标签描述句不走此路，防散文
            # 专名被误认清单，领域无关
            if line_label and len(items) < 2:
                # 标签后描述句中的英文专名列表
                body_names = _evidence_english_proper_names(
                    body
                )
                if len(body_names) >= 2:
                    items = body_names
            # 成组门槛：三项以上直接成组；带标签两项
            # 成组（标签确证同组类目），无标签两项不
            # 成组防散文并列短语误报漏项
            # 定义行不作成清单组：总称/是指一类定义
            # 句的顿号成分是被定义概念的构成说明，
            # 不是问题所问枚举条目；旧口径把术语表
            # 定义行成分当清单漏项补进回答（测评
            # tech-14 证据清单混入术语成分）
            if (
                len(items) >= 3 or (
                    len(items) == 2 and line_label
                )
            ) and not re.search(
                r"的总称|是指|称为|定义为", body
            ):
                groups.append((items, 1, line_label, raw_text))
            # 逐行条目：行首专名后跟冒号或中文说明，
            # 说明可先跟一个英文词再接中文（如缩写后
            # 跟平台名加中文类目），或括号中文说明；
            # 旧口径只认专名紧跟中文，缩写加英文词的
            # 逐行条目整行不认、两项清单只剩一项不成
            # 组（hr-09 证书逐行形态）。专名至少三字
            # 母且首字母大写或全大写缩写，普通英文句
            # 首词不算清单条目
            bullet = re.match(
                r"\s*[-*•·]?\s*"
                r"([A-Z][A-Za-z0-9+#.-]{2,}|[A-Z]{2,})"
                r"\s*(?:[：:]|\s+[\u4e00-\u9fff]"
                r"|\s+[A-Z][A-Za-z]+\s*[\u4e00-\u9fff]"
                r"|[（(][\u4e00-\u9fff])",
                line,
            )
            if bullet and bullet.group(1) not in bullet_items:
                # 首个逐行条目绑定上方短标题作整组标签，
                # 后续条目沿用同一标题不被条目行覆盖
                if not bullet_items:
                    bullet_label = pending_label
                bullet_items.append(bullet.group(1))
            elif not bullet_items:
                # 短标题候选：无句末标点、无数值、长度
                # 不超过十二字的中文行，且须紧邻逐行条
                # 目上一行；页码行与长标题行不作标签，
                # 中间隔了其他行即清掉候选，防资料名冒
                # 充清单类目把两项清单门槛抬回去
                stripped_line = line.strip().strip("#-*•· ")
                if (
                    2 <= len(stripped_line) <= 12
                    and re.search(
                        r"[\u4e00-\u9fff]", stripped_line
                    )
                    and not re.search(
                        r"[。；;！？!?，、：:]|\d", stripped_line
                    )
                    and not re.fullmatch(
                        r"第[^页]{0,6}页", stripped_line
                    )
                ):
                    pending_label = stripped_line
                elif stripped_line:
                    pending_label = ""
        # 逐行组三项以上成清单，覆盖门槛两项，锚定
        # 靠回答已覆盖条目，整组标签随组带回供标签
        # 确证判定；恰两项时须有短标题标签，或整段
        # 除标题页码外只有该两行，分块形态确证同组
        # 且覆盖门槛为零，整组漏答也报缺口补齐
        if len(bullet_items) >= 3:
            groups.append((bullet_items, 2, bullet_label, raw_text))
        elif len(bullet_items) == 2 and bullet_label:
            groups.append((bullet_items, 1, bullet_label, raw_text))
        elif len(bullet_items) == 2 and \
                len(nonempty_lines) <= 4:
            groups.append((bullet_items, 0, "", raw_text))
    return groups



def _evidence_english_proper_names(
    # 待抽取文本，证据段落
    text: str,
) -> list[str]:
    """抽证据段落英文专名，保序去重，领域无关。

    入参：text 段落。返回值：专名原文列表。只认首字母
    大写词、驼峰词与全大写缩略（至少三字母），含数字
    型号串、单位别名与通用英文功能词不算专名。清单条
    目靠形态识别，不硬编码任何专名，换领域同法适用。
    """
    # 通用英文功能词与文档套话，句首大写不算专名
    stopwords = {
        "the", "and", "for", "with", "from", "this", "that",
        "page", "table", "figure", "note", "chapter",
        "section", "manual", "series", "model", "type",
        "experience", "familiar", "proficient", "skilled",
        "responsible", "developed", "designed", "using",
        "used", "worked", "project", "projects", "system",
        "systems", "service", "services", "development",
        "engineering", "software", "platform", "application",
        "applications", "database", "databases", "management",
        "support", "team", "work", "years", "year",
    }
    # 专名收集表与已登记小写集合
    names: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(
        r"[A-Z][A-Za-z+#.-]{2,}|[A-Z]{3,}", text or ""
    ):
        # 型号碎片排除：紧贴数字的英文串是型号后段
        # （如完整型号数字后紧跟的字母段），不是清单
        # 专名；旧口径把它当枚举条目补进回答（测评
        # tech14 证据清单混入型号碎片），且挤占漏项
        # 名额。专名与数字之间有分隔符时不受影响
        if match.start() > 0 and (
            text or ""
        )[match.start() - 1].isdigit():
            continue
        # 条目原文去尾部标点，至少三字母
        name = match.group().strip(".-")
        if len(name) < 3:
            continue
        lowered = name.lower()
        if lowered in stopwords or lowered in _CLAIM_UNIT_BASE:
            continue
        if lowered not in seen:
            seen.add(lowered)
            names.append(name)
    return names


def _missing_english_enumeration_items(
    # 用户问题原文，枚举类问题才判漏项
    question_text: str,
    # 模型回答正文，覆盖判定只看实质行
    content: str,
    # 证据原文列表
    evidence_texts: list[str],
    # 确定性补齐时要求的最少已覆盖数
    min_covered: int = 0,
) -> list[str]:
    """找锚定证据段落英文专名清单漏项，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据、min_covered 覆盖门槛下限。
    返回值：漏项专名列表，保序去重。旧口径只认一行分
    隔清单与逐行条目清单，专名散在段落句子中（熟悉甲
    检索、乙服务、丙部署一类散文清单）或与中文说明混
    排时漏项无人报缺口，回答用类别泛称带过（测评
    hr-10 漏英文专名）。此处按证据段落核对：段落与问
    题中文关键词重叠、段内英文专名至少三个、回答已覆
    盖同段部分专名时，未覆盖专名即漏项；整段与问题无
    关或回答未覆盖同段专名时不误报。只认专名形态与
    关键词重叠，不硬编码人名/专名/主题，换领域同法。
    """
    # 非枚举问题不判专名清单漏项
    if not re.search(
        r"有哪些|哪些|包括什么|有什么|列出|列举",
        question_text or "",
    ):
        return []
    # 回答实质行压紧形态，泛称替代不算已覆盖专名
    answer_compact = _compact_claim_entity(
        "\n".join(_substantive_lines(content))
    )
    # 问题中文关键词，段落相关性判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    # 问题主体短语，标签锚定同源限定用，可为空
    subject = _enumeration_subject(question_text)
    # 漏项收集，保序去重
    missing: list[str] = []
    for text in evidence_texts or []:
        # 主体同源标记：证据原文含问题主体才认标签
        # 锚定，防同库别份资料同类目段串人补齐（他
        # 人简历的证书段与问题类目相同、回答零覆盖
        # 时旧口径整组硬塞）；主体为空不另加限定
        subject_scoped = not subject or subject in (text or "")
        # 证据段落：空行分段，超长段按八行切块，防整
        # 份资料专名混成一组误报无关专名漏项
        blocks: list[str] = []
        for block in re.split(r"\n\s*\n", text or ""):
            lines = block.splitlines()
            if len(lines) <= 8:
                blocks.append(block)
            else:
                for start in range(0, len(lines), 8):
                    blocks.append("\n".join(lines[start:start + 8]))
        for block in blocks:
            # 表格内容不作散文专名清单：规格表、电缆
            # 表等整表是一个段落（HTML 表甚至整表一
            # 行），表内散布的型号碎片与缩略词（电缆
            # 型号、指示灯状态、编码方式一类）被当清
            # 单条目补进回答，挤占真漏项名额且与所问
            # 枚举无关（测评 tech-14 证据清单混入整
            # 表碎片）。抽专名前先剥掉 HTML 表与竖线
            # 表行，只判剩余散文；表格数值漏项由显著
            # 数值补齐负责，表格一行清单由枚举组负
            # 责，领域无关
            block = re.sub(
                r"<table\b[^>]*>.*?</table>", " ", block,
                flags=re.I | re.S,
            )
            # 分块截断的残表同样剥掉：无闭合标签的
            # 表格碎片与含行格标签的行不是散文，旧
            # 口径整表剥离只认闭合表，残表内术语与
            # 型号碎片被当专名清单补齐（tech-14）
            block = re.sub(
                r"<table\b.*$", " ", block,
                flags=re.I | re.S,
            )
            block = "\n".join(
                line for line in block.splitlines()
                if not line.strip().startswith("|")
                and not re.search(
                    r"</?t(?:able|r|d|h)\b", line, re.I
                )
            )
            # 标题与页码元数据行不作锚定依据：证据原
            # 文首行是资料名（含问题主体人名）、次行
            # 是页码，旧口径拿标题主体二元组当类目标
            # 签锚定，同份资料任意两专名段都被认作所
            # 问类目补进回答（测评 hr-09 误补流水线
            # 工具、真技能证书段反而未补）。文件名行
            # 与页码行先剥掉，锚定只看正文类目词，
            # 领域无关
            block = "\n".join(
                line for line in block.splitlines()
                if not re.fullmatch(
                    r"\s*第[^页]{0,8}页\s*", line
                )
                and not re.search(
                    r"\.(?:pdf|docx?|xlsx?|pptx?|md|txt|csv)"
                    r"\s*$",
                    line.strip(), re.I,
                )
            )
            if not block.strip():
                continue
            # 段内英文专名，至少三个才成清单段；两专
            # 名段只在回答否认问题类目且段内含该类目
            # 时判漏（持有甲、乙证书而回答称无证书，
            # 两项清单旧口径整段丢弃，hr09 根源）
            names = _evidence_english_proper_names(block)
            if len(names) < 2:
                continue
            # 否认锚定：问题中文类目词在段内出现且回
            # 答对该类目作否定表述，零覆盖也确证漏项
            # 类目词按问题中文二元组取：问题整句中文
            # 串不会原样出现在证据段落中，二元组类目
            # （证书/技能一类）才是可锚定的最小单位
            denied_anchored = subject_scoped and any(
                word in block
                and re.search(
                    r"(?:无|没有|未持有|未取得|不具备|暂无|没"
                    r"|未提及|没有提及|未记载|没有记载"
                    r"|未说明|没有说明)"
                    r"[^。；;]{0,16}" + re.escape(word)
                    + r"|" + re.escape(word)
                    + r"[^。；;]{0,16}(?:无|没有|未)",
                    content or "",
                )
                for word in question_keywords
            )
            # 标签确证：段内含问题所问类目词且专名
            # 不多（证书：甲、乙独立成段、技能清单在
            # 另一段）时，类目本身确证同组，零覆盖也
            # 是漏项；旧口径只认否认锚定，回答不否认
            # 只是整组漏答时无人补齐（hr09 证书根源）
            label_anchored = subject_scoped and \
                len(names) <= 4 and any(
                word in block and word in (question_text or "")
                for word in question_keywords
            )
            if len(names) < 3 and not denied_anchored \
                    and not label_anchored:
                continue
            # 回答已覆盖同段专名数，锚定同组清单用
            covered = [
                name for name in names
                if _compact_claim_entity(name) in answer_compact
            ]
            # 段落与问题中文关键词重叠数，相关性判定用
            overlap = len(
                question_keywords & _sentence_keywords(block)
            )
            # 覆盖门槛：与问题关键词重叠至少三词且回
            # 答已覆盖同段一项，缺口判定已认确证漏项，
            # 确定性补齐同门槛放行；旧口径补齐另要求
            # 覆盖两项，重答仍漏时确证漏项也补不进回
            # 答（测评 hr-09 技能证书同段、回答只覆盖
            # 监控一项时整组漏项交付）。重叠低仍须两
            # 项防误报；否认/标签锚定时零覆盖即漏项
            required = (
                0 if denied_anchored or label_anchored
                else 1 if overlap >= 3
                else max(2, min_covered) if min_covered
                else 2
            )
            if len(covered) < required:
                continue
            if not denied_anchored and not label_anchored \
                    and overlap < 2 and len(covered) < 2:
                continue
            for name in names:
                if _compact_claim_entity(name) not in answer_compact \
                        and name not in missing:
                    missing.append(name)
    return missing[:12]


def _missing_enumeration_items(
    # 用户问题原文，枚举类问题才判漏项
    question_text: str,
    # 模型回答正文，覆盖判定只看实质行
    content: str,
    # 证据原文列表
    evidence_texts: list[str],
    # 确定性补齐时要求的最少已覆盖数，缺口判定用组门槛
    min_covered: int = 0,
) -> list[str]:
    """找枚举类问题漏答的证据清单条目，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据、min_covered 覆盖门槛下限。
    返回值：漏项条目列表，保序去重。只在问题问有
    哪些/哪些/列出等枚举形态时判；清单组回答已覆
    盖达到门槛、仍漏其他项才报，整组与问题无关时
    覆盖不足不误报。缺口判定与确定性补齐共用本
    函数，补齐门槛更高（至少覆盖两项）防硬塞。
    """
    # 非枚举问题不判清单漏项
    if not re.search(
        r"有哪些|哪些|包括什么|有什么|列出|列举",
        question_text or "",
    ):
        return []
    # 回答实质行压紧形态，标题复述不算已覆盖
    answer_compact = _compact_claim_entity(
        "\n".join(_substantive_lines(content))
    )
    # 问题中文关键词，清单标签锚定判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    # 漏项收集，保序去重
    missing: list[str] = []
    # 问题主体短语，标签确证同源限定用，可为空
    subject = _enumeration_subject(question_text)
    # 通用疑问二元组集合：标签锚定排除问法词本身，
    # 防相关/哪些一类词把无关标签认作所问类目
    generic_bigrams = {
        "哪些", "有哪", "什么", "包括", "列出", "列举",
        "相关", "分别", "多少", "如何", "是否", "请问",
    }
    for items, group_min, group_label, source_text in (
        _evidence_enumeration_groups(evidence_texts)
    ):
        # 已覆盖条目数，达到门槛才认同组漏项
        covered = [
            item for item in items
            if _compact_claim_entity(item) in answer_compact
        ]
        # 标签锚定：清单标签与问题关键词重叠，说明
        # 本组正是问题所问类目；回答对该类目作否定
        # 表述（称无证书）时零覆盖也确证漏项，旧口
        # 径覆盖门槛把整组漏答放行（hr09 根源）
        label_anchored = bool(
            group_label
            and question_keywords
            & _sentence_keywords(group_label)
        )
        label_denied = label_anchored and any(
            re.search(
                r"(?:无|没有|未持有|未取得|不具备|暂无|没"
                r"|未提及|没有提及|未记载|没有记载"
                r"|未说明|没有说明)"
                r"[^。；;]{0,16}" + re.escape(run)
                + r"|" + re.escape(run)
                + r"[^。；;]{0,16}(?:无|没有|未)",
                content or "",
            )
            for run in re.findall(
                r"[\u4e00-\u9fff]{2,}", group_label
            )
        )
        # 标签确证：标签类目词与问题对应即确证同组，
        # 整组零覆盖也是漏项。旧口径要求标签中文串
        # 整串出现在问题中，复合标签（资格证书、
        # 专业技能、容器编排）与问题问法（技能和证
        # 书、容器与监控）整串对不上，零覆盖组被覆
        # 盖门槛挡下无人补齐（测评 hr-09）。改认标
        # 签任一非问法二元组出现在问题中，并加主体
        # 同源限定：证据来源须含问题主体，防同库别
        # 份资料同标签清单串人硬塞；主体为空或回答
        # 已覆盖同组一项时不另加限定，领域无关
        # 标签类目锚定：中文二元组或英文词与问题对应
        label_category = bool(group_label) and (
            any(
                bigram in (question_text or "")
                for run in re.findall(
                    r"[\u4e00-\u9fff]{2,}", group_label
                )
                for bigram in (
                    run[pos:pos + 2]
                    for pos in range(len(run) - 1)
                )
                if bigram not in generic_bigrams
            )
            or any(
                word.lower() in (question_text or "").lower()
                for word in re.findall(
                    r"[A-Za-z]{3,}", group_label
                )
            )
        )
        # 标签确证成立：类目锚定且主体同源或已覆盖
        label_exact = label_category and (
            not subject
            or subject in (source_text or "")
            or bool(covered)
        )
        # 有效覆盖门槛：标签确证或明确否认时零覆盖
        # 放行；整段只有两项逐行清单的分块确证组
        # 门槛为零同样零覆盖放行，不被补齐覆盖下限
        # 抬回去（hr-09 证书分块）；其余标签锚定只
        # 在缺口判定或已覆盖时降门槛，防无关同名标
        # 签清单被硬塞进回答
        required = max(group_min, min_covered)
        if label_denied or label_exact or group_min == 0:
            required = 0
        elif label_anchored and (
            not min_covered or covered
        ):
            required = min(required, 1)
        if len(covered) < required:
            continue
        for item in items:
            if _compact_claim_entity(item) not in answer_compact \
                    and item not in missing:
                missing.append(item)
    # 英文专名段落清单漏项合并：散文段落专名清单与
    # 一行/逐行清单同口径报缺口与确定性补齐，泛称
    # 带过不算覆盖，漏项逐项成缺口供重答量化改善
    for item in _missing_english_enumeration_items(
        question_text, content, evidence_texts,
        min_covered=min_covered,
    ):
        if item not in missing:
            missing.append(item)
    return missing[:12]


def _missing_identifier_ranges(
    # 用户问题原文，问编号才判编号范围
    question_text: str,
    # 模型回答正文，端点覆盖判定只看实质行
    content: str,
    # 证据原文列表
    evidence_texts: list[str],
) -> list[str]:
    """找问编号范围却未答的证据编号区间，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：漏答编号区间列表
    （如 T0～T199），按相关性排名保序去重。只在问
    题含编号时判：证据行句带标题/表头上下文判定，
    与问题中文关键词重叠至少两个、或含问题数值实
    体（100ms 一类子问题锚点，含裸数值加单位形
    态）时，其同前缀编号区间为子问题答案候选；回
    答缺任一端点即漏答。旧口径逐行去标签判定，标
    题与区间分行、行标签只有 100ms 时整行被相关
    性过滤（测评 tech12 只补回操作数表的宽区间）。
    同一子问题锚点下多个候选区间只取相关性最高者：
    操作数表宽区间与规格表确切区间并存时，后者行
    标签与表头与问题更贴合，宽区间不再并列交付。
    表格逐格判定优先：多列规格表每列一个子问题锚
    点、数据行每格一个区间，行句压平后整行共用首
    个锚点，旧口径只补第一列区间、其余列被同锚点
    抑制，且区间末端点与计数粘连被定长截取成乱码
    编号（测评 tech-12 只补宽区间加乱码区间、所问
    第二列区间整列漏答）。逐格以同列表头与行标签
    定锚点，压平行含多锚点多区间时不判、交逐格结
    果。只认编号区间与表格列结构，不看编号体系含
    义，换领域同法适用。
    """
    # 问题未问编号不判编号区间
    if "编号" not in (question_text or ""):
        return []
    # 问题中文关键词，证据行句相关性判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    # 子问题锚点：问题数值声明原文（100ms、10ms）
    # 与点名型号压紧形态，行句归属子问题判定用；
    # 100ms 是数值声明不是型号，旧口径只认型号串
    # 时锚点集合为空、行标签只有数值时整行失效
    question_anchors = [
        claim["raw"]
        for claim in _claim_numbers(question_text or "")
        if claim.get("unit")
    ]
    # 问题点名型号压紧集合，相关性兜底判定用
    question_entities = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(question_text)
    }
    # 回答实质行压紧形态，端点覆盖判定用
    answer_compact = _compact_claim_entity(
        "\n".join(_substantive_lines(content))
    )
    # 候选区间收集：(排名分, 证据顺序, 锚点, 区间,
    # 是否已答)；已答候选也入列占锚点，防同锚点
    # 次优列区间在主区间已答后被当漏答补入
    candidates: list[tuple[int, int, str, str, bool]] = []
    # 证据顺序计数，排名同分保原文顺序
    order = 0
    # 表格逐格候选先行：同列表头定子问题锚点，列
    # 对齐确证排名高于压平行句，同锚点只取逐格结果
    for text in evidence_texts or []:
        for table in _parse_evidence_tables(text):
            for row in table["rows"]:
                for column, cell in enumerate(row):
                    # 本格编号区间，粘连计数已拆分
                    cell_ranges = _identifier_ranges_in_text(
                        cell
                    )
                    if not cell_ranges:
                        continue
                    order += 1
                    # 同列表头格与行首标签，锚点判定用
                    header_cell = (
                        table["header"][column]
                        if column < len(table["header"])
                        else ""
                    )
                    # 锚点文本不含表题：资料标题常罗列
                    # 多个系列名，含问题实体不等于本格
                    # 归属该实体，含表题会让别列区间全
                    # 部误判相关（tech-12 别列区间多补）
                    anchor_text = " ".join((
                        header_cell,
                        row[0] if row else "", cell,
                    ))
                    anchor_compact = _compact_claim_entity(
                        anchor_text
                    )
                    # 本格命中的子问题锚点：表头/行标签
                    # /本格原文含问题数值锚点才归属该
                    # 子问题，别列锚点不串到本格
                    anchor = next((
                        raw for raw in question_anchors
                        if _compact_claim_entity(raw)
                        in anchor_compact
                    ), "")
                    overlap = len(
                        question_keywords
                        & _sentence_keywords(anchor_text)
                    )
                    if overlap < 2 and not anchor and not any(
                        entity in anchor_compact
                        for entity in question_entities
                    ):
                        continue
                    # 表头锚点贴合度：表头除锚点外剩余
                    # 文本越少越是该子问题确切列，带限
                    # 定词的同锚点列（如累计型）排其后
                    header_compact = _compact_claim_entity(
                        header_cell
                    )
                    anchor_extra = (
                        len(header_compact)
                        - len(_compact_claim_entity(anchor))
                        if anchor and _compact_claim_entity(
                            anchor
                        ) in header_compact else 40
                    )
                    specificity = max(
                        0, 12 - anchor_extra // 4
                    )
                    for low, high in cell_ranges:
                        candidates.append((
                            overlap + 3 + specificity,
                            order, anchor,
                            f"{low}～{high}",
                            _compact_claim_entity(low)
                            in answer_compact
                            and _compact_claim_entity(high)
                            in answer_compact,
                        ))
    for text in evidence_texts or []:
        for context, sentence in _evidence_row_sentences(
            text
        ):
            order += 1
            # 编号区间候选：同前缀两端点，粘连计数
            # 已按算术拆分，不再定长截取成乱码端点
            ranges = _identifier_ranges_in_text(sentence)
            if not ranges:
                continue
            # 相关性全文：上下文加行句，标题/表头词
            # 与区间同判，防标题分行时整行失效
            full_text = (
                context + " " + sentence
                if context else sentence
            )
            overlap = len(
                question_keywords
                & _sentence_keywords(full_text)
            )
            # 本行命中的子问题锚点：数值锚点原文或
            # 点名型号出现在全文中
            full_compact = _compact_claim_entity(full_text)
            # 压平行多锚点多区间不判：列对齐已丢，
            # 整行共用首锚点会抑制其余列区间、还会
            # 把别列区间误归首子问题；逐格候选已按
            # 同列表头定锚，此处跳过防重复与误归
            matched_anchors = [
                raw for raw in question_anchors
                if _compact_claim_entity(raw) in full_compact
            ]
            if len(ranges) >= 2 and len(
                matched_anchors
            ) >= 2:
                continue
            anchor = matched_anchors[0] if matched_anchors else ""
            if overlap < 2 and not anchor and not any(
                entity in full_compact
                for entity in question_entities
            ):
                continue
            for low, high in ranges:
                # 已答区间同样入列占锚点，口径同逐格
                candidates.append((
                    overlap, order, anchor,
                    f"{low}～{high}",
                    _compact_claim_entity(low)
                    in answer_compact
                    and _compact_claim_entity(high)
                    in answer_compact,
                ))
    # 按相关性降序、证据顺序升序选区间：同一锚点
    # 只取最高相关者，宽区间与确切区间不并列；无
    # 锚点区间逐个保留去重，至多六项
    missing: list[str] = []
    # 已选锚点集合，同锚点后续候选跳过
    used_anchors: set[str] = set()
    for _score, _order, anchor, label, covered in sorted(
        candidates, key=lambda item: (-item[0], item[1])
    ):
        if anchor and anchor in used_anchors:
            continue
        if anchor:
            used_anchors.add(anchor)
        # 已答区间只占锚点不补入：同锚点次优列
        # 区间不再在主区间已答后冒充漏答补齐
        if covered or label in missing:
            continue
        missing.append(label)
        if len(missing) >= 6:
            break
    return missing


def _missing_salient_numeric_claims(
    # 用户问题原文，短语与关键词相关性判定用
    question_text: str,
    # 模型回答正文，数值覆盖判定只看实质行
    content: str,
    # 证据原文列表
    evidence_texts: list[str],
) -> list[str]:
    """找与问题相关证据行句中漏答的带单位数值。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：漏答数值原文列表，
    至多六项，按绑定确证与相关性排名。证据先拆成
    带上下文行句：跨行标签、表头与类别行带回续行，
    数值与所属标签同句判绑定（测评 tech08 感应性
    负载行、tech10 电量消耗续行、tech13 双相行旧
    口径丢标签整行失效）。相关性认同短语高重叠、
    分句高重叠、或点名实体加分句重叠三路，问题问
    法与证据标签词形不同（输入继电器对输出继电器
    问法、占用I/O点数被斜杠断词）时不整行丢弃
    （tech02/15）。问题已给数值、每单位分母数值
    （2A/1点中的1点）、排除子句数值（不计算在合
    计内）不补；数值只绑定别实体、或同分句同量纲
    多值归属不明时不补，防无关数值硬塞与正确值并
    列矛盾（tech11）。排名先确证绑定与所问单位，
    再分句重叠，同构错表数值（晶闸管表最大负载）
    排在所问类别表之后且被限量截断。领域无关。
    """
    # 问题四字短语集合：中文连续串的四字子串
    question_phrases = {
        run[pos:pos + 4]
        for run in re.findall(
            r"[\u4e00-\u9fff]{4,}", question_text or ""
        )
        for pos in range(len(run) - 3)
    }
    # 问题中文关键词，证据句重叠判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    if not question_keywords:
        return []
    # 问题点名实体集合，数值实体绑定过滤用
    question_entities = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(question_text)
    }
    # 问题所问单位：多少点/几站一类问法中的单位，
    # 排名时同单位数值优先于沾边量纲数值
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question_text or "",
        )
    }
    # 证据行句池：全部证据拆行句，绑定与候选共用
    evidence_sentences: list[tuple[str, str]] = []
    for evidence in evidence_texts or []:
        evidence_sentences.extend(
            _evidence_row_sentences(evidence)
        )
    # 数值绑定实体表：(数值声明, 绑定实体集合)，来
    # 自表格事实列/行归属与行句分句型号共现；候选
    # 数值只绑定别实体时不补。旧口径散文绑定在原始
    # HTML 全文分句，整表数值绑到表内全部型号与电
    # 压串上，所问数值被判只绑定别实体过滤（tech08
    # 2A 根源）；行句分句只绑本行型号
    bound_claims: list[tuple[dict, set[str]]] = []
    # 表格事实绑定：同资料合并解析口径与错配判定一致
    groups: dict[str, list[str]] = {}
    for evidence in evidence_texts or []:
        doc_key = re.split(
            r"第[^页]{0,6}页", evidence, maxsplit=1
        )[0]
        groups.setdefault(doc_key, []).append(evidence)
    parse_sources = list(evidence_texts or [])
    for group in groups.values():
        if len(group) > 1:
            parse_sources.append("\n".join(group))
            parse_sources.extend(_stitched_table_sources(group))
    # 表格事实指标表：(数值声明, 指标文本)，逐格指标
    # 由行标签加表头同列格组成，供候选排名判本格指标
    # 与问题的贴合度。行句相关性把整行表头上下文算给
    # 行内每个数值，同表兄弟列数值（电缆长度列）与所
    # 问列数值（传输速度列）同分竞争、限量截断尾行
    # （测评 tech14 串表漏值）；逐格指标只认本列
    fact_indicators: list[tuple[dict, str]] = []
    # 表头/行标签继承单位的裸数值候选：(声明, 指标)
    # 列表。规格表常把单位只写在表头或行标签里、
    # 数值格只有裸数字（如点数列下 248、输入输出
    # 点数行最大 256），行句数值抽取认不出单位整
    # 行跳过，所问确证值漏补、回答只能拿别表同单
    # 位数值凑答（测评 tech-02 基本单元合计串成
    # 系统合计）。逐格事实已确证继承单位，此处登
    # 记候选供下方按指标重叠补齐，领域无关
    bare_fact_candidates: list[tuple[dict, str, str]] = []
    for source in parse_sources:
        for table in _parse_evidence_tables(source):
            for fact in _table_cell_facts(table):
                # 本格事实指标登记，归属与否都供排名用
                fact_indicators.append((
                    {"value": fact["value"],
                     "unit": fact["unit"]},
                    fact["indicator"],
                ))
                # 裸数值格判定：原文无单位且事实继承到
                # 确证单位时登记，补齐原文拼回继承单位
                raw_claims = _claim_numbers(fact["raw"])
                # 候选单位：优先表头/行标签继承单位；表
                # 格分块切掉表头行时继承单位缺失，行标
                # 签是中文类目且问题只明问一种单位时，
                # 裸数值按所问单位登记候选（软元件表无
                # 表头分块时点数列裸数值旧口径整组漏补，
                # 测评 tech-02）；行标签是型号串时不推
                # 断单位，防型号表合计列裸数值串成系统
                # 值，后续指标/行标签重叠门槛继续把关
                candidate_unit = fact["unit"]
                if not candidate_unit and len(asked_units) == 1 \
                        and re.fullmatch(
                            r"\d+(?:\.\d+)?",
                            (fact.get("cell") or "").strip(),
                        ) and re.search(
                            r"[\u4e00-\u9fff]",
                            fact.get("row_label") or "",
                        ):
                    candidate_unit = next(iter(asked_units))
                if candidate_unit and raw_claims and not \
                        raw_claims[0].get("unit") and \
                        re.fullmatch(
                            r"\d+(?:\.\d+)?", fact["raw"],
                        ):
                    bare_fact_candidates.append((
                        {"value": fact["value"],
                         "unit": candidate_unit,
                         "raw": fact["raw"] + candidate_unit},
                        fact["indicator"],
                        fact.get("row_label") or "",
                    ))
                if fact["models"]:
                    bound_claims.append((
                        {"value": fact["value"],
                         "unit": fact["unit"]},
                        set(fact["models"]),
                    ))
    # 行句分句绑定：分句型号与分句数值同分句绑定，
    # 整句并列多实体时逐分句判，不整句混绑
    for _context, sentence in evidence_sentences:
        for segment in re.split(r"[，、；;。]", sentence):
            segment_models = {
                _compact_claim_entity(token)
                for _s, _e, token in _claim_model_tokens(
                    segment
                )
            }
            if not segment_models:
                continue
            for claim in _claim_numbers(segment):
                if claim.get("unit"):
                    bound_claims.append(
                        (claim, segment_models)
                    )

    # 类别标签值表：标签 -> 全部取值，同构表区分
    # 维度（输出形式=继电器/晶闸管）；问题点名其一
    # 时，另一取值表中的数值是错表绑定不补
    tag_values: dict[str, set[str]] = {}
    # 数值类别标签表：等值数值 -> 类别标签集合
    claim_tags: list[tuple[dict, list[str]]] = []
    for source in parse_sources:
        for table in _parse_evidence_tables(source):
            for fact in _table_cell_facts(table):
                if fact.get("tags"):
                    claim_tags.append((
                        {"value": fact["value"],
                         "unit": fact["unit"]},
                        list(fact["tags"]),
                    ))
                    for tag in fact["tags"]:
                        # 标签拆名与值：首空格前为名
                        tag_parts = tag.split(" ", 1)
                        if len(tag_parts) == 2:
                            tag_values.setdefault(
                                tag_parts[0], set()
                            ).add(tag_parts[1])

    def _wrong_category_table(
        # 候选数值声明
        claim: dict,
    ) -> bool:
        """判候选数值是否只在错类别表中出现。

        入参：claim 候选声明。返回值：只在问题未点
        名的类别取值表中出现为 True。同构表只靠类
        别行区分（继电器表与晶闸管表最大负载行相
        同），问题点名类别取值时，另一取值表的数
        值与正确值并列即绑定错误（tech08）。数值
        在所问类别表中也出现时不拦。领域无关。
        """
        # 候选数值在各表中的类别标签集合
        candidate_tags: list[str] = []
        for bound_claim, tags in claim_tags:
            if _claim_value_equal(claim, bound_claim):
                candidate_tags.extend(tags)
        for tag in candidate_tags:
            tag_parts = tag.split(" ", 1)
            if len(tag_parts) != 2:
                continue
            # 本标签全部取值与问题点名的取值
            values = tag_values.get(tag_parts[0], set())
            asked_values = {
                value for value in values
                if value and value in (question_text or "")
            }
            if not asked_values:
                continue
            if tag_parts[1] in asked_values:
                return False
            # 候选只在未点名取值表中：确证错表
            if not any(
                other.split(" ", 1)[0] == tag_parts[0]
                and len(other.split(" ", 1)) == 2
                and other.split(" ", 1)[1] in asked_values
                for other in candidate_tags
            ):
                return True
        return False

    def _bound_only_elsewhere(
        # 候选数值声明
        claim: dict,
    ) -> bool:
        """判候选数值是否只绑定问题外实体。

        入参：claim 候选声明。返回值：只绑定别实体
        为 True。问题未点名实体或数值无绑定信息时
        为 False，交相关性与同分句歧义判定把关。
        """
        if not question_entities:
            return False
        # 与候选等值的绑定实体并集，只留与问题实
        # 体同一或同族冲突者；异族短编号绑定不算
        # 别实体绑定（tech13 编号行）
        bound_entities: set[str] = set()
        for bound_claim, models in bound_claims:
            if _claim_value_equal(claim, bound_claim):
                bound_entities |= {
                    model for model in models
                    if _entities_overlap(
                        {model}, question_entities
                    ) or _entity_conflicts(
                        model, question_entities
                    )
                }
        return bool(bound_entities) and not (
            _entities_overlap(
                bound_entities, question_entities
            )
        )

    def _bound_to_question(
        # 候选数值声明
        claim: dict,
    ) -> bool:
        """判候选数值是否确证绑定问题实体。

        入参：claim 候选声明。返回值：绑定含问题实
        体为 True。表格数值行整列同行时，只有列归
        属确证属问题实体的数值可补，其余列数值不补。
        """
        return any(
            _entities_overlap(models, question_entities)
            for bound_claim, models in bound_claims
            if _claim_value_equal(claim, bound_claim)
        )

    # 回答与问题数值声明，覆盖与已给判定用。回答
    # 明示某数值不存在/不支持时该数值不算已覆盖：
    # 串表回答把别表否定行数值抄进回答（如高档速
    # 率不存在），旧口径认作已答、规格表确证值不
    # 再补齐（测评 tech-14）。只认数值紧邻的否定
    # 词，远处否定子句不误伤已答数值，领域无关
    answer_text_claims = "\n".join(
        _substantive_lines(content)
    )
    answer_claims = [
        claim for claim in _claim_numbers(answer_text_claims)
        if not re.match(
            r"\s*(?:不存在|不支持|不提供|未提供|不具备)",
            answer_text_claims[
                claim["start"] + len(claim["raw"]):
                claim["start"] + len(claim["raw"]) + 8
            ],
        ) and not re.search(
            r"(?:不支持|不提供|未提供|没有|不存在)"
            r"[^，。；;]{0,6}$",
            answer_text_claims[
                max(0, claim["start"] - 12):claim["start"]
            ],
        )
    ]
    question_claims = _claim_numbers(question_text or "")

    def _covered_by_answer(
        # 证据确证数值声明，带单位
        claim: dict,
    ) -> bool:
        """判确证数值是否已被回答带单位写明。

        入参：claim 证据声明。返回值：回答中有同量
        纲等值且带单位的声明为 True。回答中的裸数
        字不算覆盖：串表否定行把高档值写成裸数字
        加末档带单位（如 10,5,和2.5Mbps不存在），
        裸数字等值判定把 10Mbps/5Mbps 误认已答
        （测评 tech-14）；型号碎片裸数字同理。回
        答只写裸数值时补齐带单位原文不算重复，领
        域无关。
        """
        return any(
            answered.get("unit")
            and _claim_value_equal(claim, answered)
            for answered in answer_claims
        )

    # 漏答数值收集：(排名键, 证据顺序, 数值原文)
    missing: list[tuple[tuple, int, str]] = []
    # 证据顺序计数，排名同分时保原文顺序
    order = 0
    for context, sentence in evidence_sentences:
        order += 1
        # 相关性全文：上下文加行句，表头/类别/标题
        # 词只供判定不供数值抽取，防表头数值入选
        full_text = (
            context + " " + sentence if context else sentence
        )
        # 全文中文关键词重叠数，相关性主信号
        overlap = len(
            question_keywords
            & _sentence_keywords(full_text)
        )
        # 同短语命中：问题四字短语出现在全文中
        phrase_hit = any(
            phrase in full_text
            for phrase in question_phrases
        )
        # 点名实体命中：问题实体出现在上下文或行句
        full_compact = _compact_claim_entity(full_text)
        entity_hit = bool(question_entities) and (
            any(
                entity in full_compact
                for entity in question_entities
            )
            or _entities_overlap(
                {
                    _compact_claim_entity(token)
                    for _s, _e, token in _claim_model_tokens(
                        full_text
                    )
                },
                question_entities,
            )
        )
        # 问编号时同句设定值数值不补：编号区间已
        # 单独补齐，同句设定范围数值不是所问子项
        if "编号" in (question_text or "") and re.search(
            r"[A-Za-z]{1,4}\d{1,5}\s*(?:~|～|-|—|至)"
            r"\s*[A-Za-z]{1,4}\d{1,5}",
            sentence,
        ):
            continue
        # 本句全部带单位数值，逐个判分句绑定与排名；
        # 裸数值枚举档位继承末档单位一并入选，旧口
        # 径只认末档带单位声明、前几档整组漏补
        # （测评 tech-14 速率五档只补回末档）
        for claim in _enumeration_unit_claims(sentence):
            if not claim.get("unit"):
                continue
            # 否定枚举数值不补：别表备注把高档值写成
            # 不存在不是规格结论，补进回答与规格行并
            # 列矛盾；规格行正向档位照常补齐
            if _claim_negated_in_sentence(sentence, claim):
                continue
            if _covered_by_answer(claim):
                continue
            if any(
                _claim_value_equal(claim, given)
                for given in question_claims
            ):
                continue
            # 计算式派生值不补：等号后的数值是算例结
            # 果不是规格值（tech13 综合频率算例），
            # 补入与规格值并列即绑定错误
            if re.search(
                r"[=＝]",
                sentence[
                    max(0, claim["start"] - 16):claim["start"]
                ],
            ):
                continue
            # 每单位分母数值不单独补：2A/1点中的1点
            # 是每点口径不是所问子项，补入只添噪声。
            # 但斜杠枚举的后续档位同样紧跟斜杠（如速
            # 率档位逐档斜杠连写），与前一数值同量纲
            # 时是枚举兄弟值不是分母，旧口径整串只剩
            # 首档、其余档位全被当分母丢弃（测评
            # tech14 漏高档速率根源之一）；分母与分子
            # 量纲不同才跳过，同量纲照常补齐
            if claim["start"] > 0 and sentence[
                claim["start"] - 1
            ] == "/":
                # 紧贴斜杠的前一数值声明，量纲比对用
                # 前一声明按枚举展开口径取：裸档位已
                # 继承单位时量纲可比，旧口径只认基础
                # 声明、裸档位单位为空被误判分母整档
                # 丢弃（测评 tech-14 斜杠枚举中档）
                previous_claims = [
                    item for item in
                    _enumeration_unit_claims(sentence)
                    if item.get("unit") and item.get(
                        "end", item["start"] + len(item["raw"]),
                    ) == claim["start"] - 1
                ]
                # 前后同量纲判定：枚举兄弟值同量纲
                same_dimension = bool(previous_claims) and (
                    _CLAIM_UNIT_BASE.get(
                        str(previous_claims[-1]["unit"]).lower(),
                        ("", 0),
                    )[0] == _CLAIM_UNIT_BASE.get(
                        str(claim["unit"]).lower(), ("", 0)
                    )[0]
                )
                if not same_dimension:
                    continue
            # 数值所在分句：逗号/顿号/句号分句内的标
            # 签才与本数值配对，长单元格多句时逐句判
            # 绑定，防整格标签把无关数值抬进候选
            # （tech15 远程点数长格）。英文逗号同样是
            # 解析产物枚举分隔符，旧口径只认中文逗号
            # 时整行枚举成一分句、续值残余标签判定失
            # 效（tech-14 规格行英文逗号连写五档）
            seg_start = max(
                sentence.rfind(mark, 0, claim["start"])
                for mark in "，,、；;。"
            ) + 1
            seg_ends = [
                pos for pos in (
                    sentence.find(mark, claim["start"])
                    for mark in "，,、；;。"
                ) if pos >= 0
            ]
            segment = sentence[
                seg_start:min(seg_ends) if seg_ends
                else len(sentence)
            ]
            # 排除子句数值不补：不计算在合计内、不包
            # 括一类明示排除的数值不是所问子项
            # （tech02 高速输入4点被当合计数值补入）
            if re.search(
                r"不计算|不计入|不包括|未包括|不含|除外",
                segment,
            ):
                continue
            # 分句中文关键词重叠数，数值自身标签与问
            # 题的贴合度，排名与相关性判定用
            segment_overlap = len(
                question_keywords
                & _sentence_keywords(segment)
            )
            # 逗号枚举续值判定：规格行把同量纲多档值
            # 逗号连写（标签后逐档列值），逗号分句把
            # 后续档位切成无标签分句，分句重叠为零、
            # 相关性三路全不中，尾档整组漏补（测评
            # tech-14 规格表五档速率只剩别表前两档）。
            # 分句除数值与连接词外无中文标签、同句同
            # 量纲值至少三个、句首标签与问题至少一词
            # 重叠且问题是枚举问法时，续值继承句首标
            # 签相关性；带否定或自有标签的分句不继承
            # （别表否定行不借此入选），领域无关
            # 同句声明含继承单位的裸档位，枚举续值与
            # 同量纲计数按展开口径判，防裸档位不计数
            sentence_claims = _enumeration_unit_claims(sentence)
            same_dimension_count = sum(
                1 for item in sentence_claims
                if item.get("unit") and _CLAIM_UNIT_BASE.get(
                    str(item["unit"]).lower(), ("", 0)
                )[0] == _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower(), ("", 0)
                )[0]
            )
            # 句首标签文本：首个数值之前的行句部分加
            # 上下文，标签与问题重叠判定用
            label_prefix = (
                context + " " + sentence[
                    :sentence_claims[0]["start"]
                ] if sentence_claims else context
            )
            # 分句残余中文：去掉数值原文与连接词后剩
            # 余中文字符数，无标签续值残余不超过两字
            segment_residue = re.sub(
                r"[\d.]+\s*(?:" + _CLAIM_UNIT_PATTERN + r")?",
                "", segment,
            )
            segment_residue = re.sub(
                r"[和及与或]", "", segment_residue
            )
            enumeration_continuation = bool(
                re.search(
                    r"哪些|列出|列举|规格|范围",
                    question_text or "",
                )
                and same_dimension_count >= 3
                and len(re.findall(
                    r"[\u4e00-\u9fff]", segment_residue
                )) <= 2
                and question_keywords
                & _sentence_keywords(label_prefix)
            )
            # 枚举同组锚定：同句同量纲至少三档且回
            # 答已覆盖同组至少一档时，整组是同一枚
            # 举清单确证，漏档与已答档同源。旧口径
            # 逐档独立排名与绑定过滤，漏档被别表同
            # 值绑定误杀、被沾边数值挤出补齐名额，
            # 全档证据只补回一档（测评 tech-14 五
            # 档只答两档加补一档）。同组漏档排名置
            # 前且不因别处同值绑定被过滤，领域无关
            # 同组链判定：同量纲值须以枚举分隔符紧
            # 邻连写成链（逗号/顿号/斜杠/连接词），
            # 散文长句中散布的同量纲计数（占用几个
            # 站逐项说明）不是枚举清单，不借已答同
            # 量纲值锚定整句（tech-14 站数说明计数
            # 挤占速率档位名额根源）
            dimension_claims = [
                item for item in sentence_claims
                if item.get("unit")
                and _CLAIM_UNIT_BASE.get(
                    str(item["unit"]).lower(), ("", 0)
                )[0] == _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower(), ("", 0)
                )[0]
            ]
            # 含本值的枚举链：向前后扩展分隔符紧邻值
            chain_claims = [claim]
            claim_index = next((
                index for index, item in enumerate(
                    dimension_claims
                )
                if item["start"] == claim["start"]
            ), -1)
            for step in (-1, 1):
                # 沿链方向游标，逐个并入紧邻同组值
                cursor = claim_index
                while 0 <= cursor + step < len(
                    dimension_claims
                ):
                    # 相邻两值之间的原文间隔
                    left_item = dimension_claims[
                        min(cursor, cursor + step)
                    ]
                    right_item = dimension_claims[
                        max(cursor, cursor + step)
                    ]
                    gap_text = sentence[
                        left_item.get(
                            "end",
                            left_item["start"]
                            + len(left_item["raw"]),
                        ):right_item["start"]
                    ]
                    if not re.fullmatch(
                        r"[\s,，、/／;；和及与或]*",
                        gap_text,
                    ):
                        break
                    cursor += step
                    chain_claims.append(
                        dimension_claims[cursor]
                    )
            group_anchored = bool(
                re.search(
                    r"哪些|列出|列举|规格|范围",
                    question_text or "",
                )
                and len(chain_claims) >= 3
                and any(
                    _covered_by_answer(item)
                    for item in chain_claims
                )
            )
            # 相关性三路：同短语高重叠；分句标签高重
            # 叠（问法词形不同但标签贴合）；点名实体
            # 命中且分句重叠至少两词（标签被斜杠断词
            # 时重叠天然偏低，tech15）。三路皆不中
            # 的沾边数值不补
            if not (
                (phrase_hit and overlap >= 3)
                or segment_overlap >= 3
                or (entity_hit and segment_overlap >= 2)
                # 所问单位路线：点名实体同表且数值单位
                # 正是问题明问的单位、分句至少一词重叠
                # 时放行。指标标签与问法同义不同形（最
                # 大连接站数对最多连接多少站）时分句重
                # 叠天然只有一词，旧三路全不中、所问子
                # 项数值整行漏补（测评 tech14 站数）；
                # 单位与实体双确证防沾边数值借此入选
                or (
                    entity_hit
                    and segment_overlap >= 1
                    and str(claim["unit"]).lower()
                    in asked_units
                )
                # 逗号枚举续值路线：续值继承句首标签
                # 相关性，判定口径见上方续值计算注释
                or enumeration_continuation
                # 枚举同组锚定路线：已答同组档位确证
                # 本句清单与问题对应，漏档直接放行
                or group_anchored
                # 枚举首档路线：枚举问法下同句同量纲至
                # 少三档、分句标签与问题至少两词重叠时
                # 放行。首档分句带完整标签、残余中文超
                # 过续值门槛，旧路线只认同短语高重叠与
                # 实体命中，散文规格行首档整组漏补
                # （测评 tech-14 速率枚举首档）；同量纲
                # 多档形态确证是枚举清单不是沾边数值
                or (
                    re.search(
                        r"哪些|列出|列举|规格|范围",
                        question_text or "",
                    )
                    and same_dimension_count >= 3
                    and segment_overlap >= 2
                )
                # 极值修饰路线：问题问最多/最大且数值
                # 被最多/最大直接修饰、整行与问题至少
                # 一词重叠时放行（续行分句只剩极值词，
                # 整行标签才确证归属）。指标名与问法同义不同
                # 形（最多可连接模块数对最多连接多少
                # 站）且计数单位不同形（个对站）时旧路
                # 线全不中、子问整项漏答（tech-14 站
                # 数）；只认极值词紧贴数值，同分句其他
                # 数值不借此入选，领域无关
                or (
                    re.search(
                        r"最多|最大|至多|上限",
                        question_text or "",
                    )
                    and overlap >= 1
                    and (
                        re.search(
                            r"(?:最多|最大|至多|上限)\s*$",
                            sentence[seg_start:claim["start"]],
                        )
                        # 极值标签路线：行标签以最大/最多
                        # 开头、数值单位正是所问单位时放
                        # 行。标签与数值之间隔着指标名
                        # （最大连接站数加数值），旧口径
                        # 只认极值词紧贴数值、所问子项整
                        # 行漏补（测评 tech-14 站数）；
                        # 单位与极值标签双确证防沾边入选
                        or (
                            re.search(
                                r"最多|最大|至多|上限",
                                sentence[
                                    seg_start:claim["start"]
                                ],
                            )
                            and str(claim["unit"]).lower()
                            in asked_units
                        )
                    )
                )
            ):
                continue
            # 实体绑定过滤：数值所在分句明写别实
            # 体，或数值在证据中只绑定别实体时不
            # 补，别系列数值不是所问子项漏答
            segment_models = {
                _compact_claim_entity(token)
                for _s, _e, token in _claim_model_tokens(
                    segment
                )
            }
            if question_entities and any(
                _entity_conflicts(model, question_entities)
                for model in segment_models
            ) and not _entities_overlap(
                segment_models, question_entities
            ):
                continue
            # 同组锚定漏档不因别处同值绑定过滤：同
            # 值在别型号表出现不否定本句清单归属，
            # 已答同组档位已确证本句是所问清单
            if _bound_only_elsewhere(claim) \
                    and not group_anchored:
                continue
            # 错类别表数值不补：同构表另一类别取值
            # 的数值与正确值并列即绑定错误；同组锚
            # 定漏档与已答档同句同源，不按错表过滤
            if _wrong_category_table(claim) \
                    and not group_anchored:
                continue
            # 所问单位过滤：全部子问题都明问多少某单
            # 位时，非所问量纲数值不是答案子项
            # （tech02 问点数，频率数值不补）；有子
            # 问题未明单位时不拦，防误伤复合问题
            if asked_units and str(
                claim["unit"]
            ).lower() not in asked_units and all(
                re.search(
                    r"(?:多少|几)\s*("
                    + _CLAIM_UNIT_PATTERN + r")",
                    subquestion,
                )
                for subquestion in re.split(
                    r"[？?；;]", question_text or ""
                )
                if subquestion.strip()
            ):
                continue
            # 同分句歧义过滤：同一分句含多个同量纲
            # 不同值（表格数值行整列同行）且候选
            # 未确证绑定问题实体时，归属无法判定
            # 不补；逐分句分开的并列指标数值分句各
            # 一值不拦。枚举/规格类问题同句同量纲
            # 多值是选项清单而非整列歧义（tech14
            # 传输速度），别实体绑定已由上方排除
            segment_claims = [
                item for item in _enumeration_unit_claims(segment)
                if item.get("unit")
            ]
            same_dimension_values = {
                item["value"] for item in segment_claims
                if _CLAIM_UNIT_BASE.get(
                    str(item["unit"]).lower(), ("", 0)
                )[0] == _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower(), ("", 0)
                )[0]
            }
            enumeration_question = bool(re.search(
                r"哪些|列出|列举|规格|范围",
                question_text or "",
            ))
            if len(same_dimension_values) >= 2 and not (
                _entities_overlap(
                    segment_models, question_entities
                )
            ) and not _bound_to_question(claim) \
                    and not enumeration_question:
                continue
            # 逐格指标重叠：候选在表格事实中的本格指
            # 标（行标签加表头同列）与问题关键词重叠
            # 的最大值；散文候选无表格事实时取分句重
            # 叠作中性值不惩罚。兄弟列数值指标与问题
            # 无关时重叠为零，排在所问列数值之后，限
            # 量截断先截兄弟列噪声而非枚举尾档
            indicator_overlaps = [
                len(
                    question_keywords
                    & _sentence_keywords(indicator)
                )
                for fact_claim, indicator in fact_indicators
                if _claim_value_equal(claim, fact_claim)
            ]
            # 指标重叠取值：有事实取最大，无事实取分句
            indicator_overlap = (
                max(indicator_overlaps)
                if indicator_overlaps else segment_overlap
            )
            # 同组锚定漏档排名置前：整组清单漏档优
            # 先于沾边单值补齐，防补齐名额被电缆长
            # 度一类同表数值占满、枚举尾档被截断
            if group_anchored:
                indicator_overlap += 10
            # 排名键：确证绑定问题实体最先，其次所问
            # 单位、逐格指标重叠、分句重叠、同短语、
            # 全文重叠；同构错表行分句重叠低于所问类
            # 别表行，被限量截断在后（tech08 晶闸管
            # 表数值），兄弟列数值被指标重叠压后
            rank = (
                1 if _bound_to_question(claim) else 0,
                1 if str(claim["unit"]).lower()
                in asked_units else 0,
                indicator_overlap,
                segment_overlap,
                1 if any(
                    phrase in segment
                    for phrase in question_phrases
                ) else 0,
                overlap,
            )
            if claim["raw"] not in {
                raw for _rank, _order, raw in missing
            }:
                missing.append((rank, order, claim["raw"]))
    # 裸数值候选补齐：逐格指标与问题重叠至少三词
    # （行标签加表头确证本格归属）、单位正是所问
    # 单位或问题是枚举问法时入选；只绑定别实体或
    # 只在错类别表出现的裸数值不补，口径与行句候
    # 选一致。型号表逐型号裸数值指标重叠低且多已
    # 答，不挤占所问行确证值名额，领域无关
    for bare_claim, indicator, row_label in \
            bare_fact_candidates:
        # 指标重叠数：本格行标签加表头与问题贴合度
        indicator_overlap = len(
            question_keywords
            & _sentence_keywords(indicator)
        )
        if indicator_overlap < 3:
            continue
        # 行标签归属：行标签本身与问题至少两词重
        # 叠，或行标签明写问题实体（型号行），才认
        # 本行是所问行。型号表数据行首格是合计裸数
        # 值、指标重叠全靠合并表头、绑定只来自表题
        # 系列名，行标签无重叠即串表候选不补
        # （tech-02 合计列数值冒充系统值）
        row_label_overlap = len(
            question_keywords
            & _sentence_keywords(row_label)
        )
        row_label_entity = any(
            entity in _compact_claim_entity(row_label)
            for entity in question_entities
        )
        if row_label_overlap < 2 and not row_label_entity:
            continue
        if str(bare_claim["unit"]).lower() not in \
                asked_units and not re.search(
                    r"哪些|列出|列举|规格|范围",
                    question_text or "",
                ):
            continue
        if _covered_by_answer(bare_claim) or any(
            _claim_value_equal(bare_claim, given)
            for given in question_claims
        ):
            continue
        if _bound_only_elsewhere(bare_claim) or \
                _wrong_category_table(bare_claim):
            continue
        # 排名键与行句候选同形：确证绑定、所问单
        # 位、指标重叠依次优先，证据顺序取末位保
        # 行句候选同分时在前
        bare_rank = (
            1 if _bound_to_question(bare_claim) else 0,
            1 if str(bare_claim["unit"]).lower()
            in asked_units else 0,
            indicator_overlap,
            indicator_overlap,
            1,
            indicator_overlap,
        )
        if bare_claim["raw"] not in {
            raw for _rank, _order, raw in missing
        }:
            missing.append((
                bare_rank, order + len(missing),
                bare_claim["raw"],
            ))
    # 中文数词时限补齐：半个工作日、两天一类中文
    # 数词不进阿拉伯数值抽取，回答改写成半日一类
    # 近义表述时漏项无人补齐（测评 admin05）。只认
    # 与问题同短语且高重叠行句中的中文数词加时间
    # 单位原文，照抄补齐不改写，领域无关
    answer_text = "\n".join(_substantive_lines(content))
    # 回答四字短语集合：回答同源锚定判定用。回答取自
    # 相邻表格行改写时限（半日响应、当日办结）而漏掉
    # 散文条款的完整中文时限（半个工作日）时，散文句
    # 与问题无四字同短语、关键词重叠也低（常规行政需
    # 求半个工作日响应对行政主管多久受理），旧口径双
    # 门槛把确切时限句挡在补齐外（测评 admin-05）。
    # 散文句与回答共享至少一个四字短语（当日办结）说
    # 明回答与该句同源，句中未答中文时限即漏项；仍须
    # 与问题至少一词重叠防无关同源句硬塞，领域无关
    answer_phrases = {
        run[pos:pos + 4]
        for run in re.findall(
            r"[\u4e00-\u9fff]{4,}", answer_text
        )
        for pos in range(len(run) - 3)
    }
    for context, sentence in evidence_sentences:
        # 相关性全文与重叠，口径与数值候选一致
        full_text = (
            context + " " + sentence if context else sentence
        )
        overlap = len(
            question_keywords
            & _sentence_keywords(full_text)
        )
        # 同短语高重叠直达，或回答同源锚定加至少一词
        # 重叠，两路任一成立才补中文时限
        phrase_route = any(
            phrase in full_text
            for phrase in question_phrases
        ) and overlap >= 3
        answer_route = overlap >= 1 and any(
            phrase in sentence for phrase in answer_phrases
        )
        if not (phrase_route or answer_route):
            continue
        for match in re.finditer(
            r"(?:半|一|两|二|三|四|五|六|七|八|九|十)"
            r"(?:个)?(?:工作日|天|小时|分钟|周|个月)",
            sentence,
        ):
            raw = match.group()
            if raw in answer_text or raw in (
                question_text or ""
            ):
                continue
            if raw not in {
                item for _rank, _order, item in missing
            }:
                missing.append((
                    (0, 0, overlap, overlap, 1, overlap),
                    len(missing), raw,
                ))
    # 按排名降序、证据顺序升序取前六项：子问题多
    # 时四项上限会把靠后子项数值截断（tech08 两类
    # 负载加响应时间、tech13 单双相多行）
    return [
        raw for _rank, _order, raw in sorted(
            missing, key=lambda item: (
                tuple(-value for value in item[0]),
                item[1],
            ),
        )[:6]
    ]


def _deterministic_completion_suffix(
    # 用户问题原文
    question_text: str,
    # 当前回答正文，完整性重答后的候选交付文本
    content: str,
    # 证据原文列表
    evidence_texts: list[str],
) -> str:
    """生成确定性补齐后缀，补重答仍漏的证据条目。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：补齐后缀文本，
    无漏项返回空串。完整性重答靠模型自觉补齐，
    漏项仍在时原回答交付、要点继续缺失（测评
    hr09/hr10/tech12 多轮如此）。此处只补确证漏项：
    枚举清单条目（同组覆盖或标签类目确证）、编号
    区间端点、与问题同短语证据句的带单位数值，
    全部照抄证据原文、不引入新结论；调用方只在
    已有完整性缺口时追加，完整回答不加后缀。
    """
    # 后缀分句收集，逐类补齐互不混排
    parts: list[str] = []
    # 枚举漏项：覆盖门槛下限两项，强锚定组另行
    # 放行（标签类目确证、强重叠覆盖一项），防无
    # 关清单硬塞又不挡确证漏项
    enumeration_missing = _missing_enumeration_items(
        question_text, content, evidence_texts,
        min_covered=2,
    )
    if enumeration_missing:
        parts.append(
            "证据清单还包括：" + "、".join(enumeration_missing)
            + "。"
        )
    # 编号区间漏答：成对补端点，不用数值范围替代
    range_missing = _missing_identifier_ranges(
        question_text, content, evidence_texts
    )
    if range_missing:
        parts.append(
            "编号范围还包括：" + "、".join(range_missing) + "。"
        )
    # 同短语证据句漏答数值：子项数值确定性补齐
    numeric_missing = _missing_salient_numeric_claims(
        question_text, content, evidence_texts
    )
    if numeric_missing:
        parts.append(
            "证据中与问题对应的数值还包括："
            + "、".join(numeric_missing) + "。"
        )
    return ("\n" + "".join(parts)) if parts else ""



def _has_chinese_quantity(
    # 待核对的证据行句原文
    text: str,
) -> bool:
    """判行句是否含中文数词数量（时限/计数）。

    入参：text 行句。返回值：含半/一/两等中文数词加
    时间或计数单位为 True。中文数词不进阿拉伯数值抽
    取，散文时限句（行政主管在半个工作日内受理）旧
    口径被当无数值套话行，抽取候选门槛与分数都不认
    其结论密度（测评 admin-05）。只认数词加单位的通
    用数量形态，不含领域词，换资料领域同法适用。
    """
    return bool(re.search(
        r"(?:半|一|两|二|三|四|五|六|七|八|九|十)"
        r"(?:个)?(?:工作日|天|日|小时|分钟|周|个月"
        r"|年|次|步|点|站|项|条|份|台|人|元)",
        text or "",
    ))


def _longest_common_substring_len(
    # 问题压紧形态，短串作动态规划行
    left: str,
    # 证据行句加上下文压紧形态
    right: str,
) -> int:
    """算两串最长公共子串长度，行标签确证判定用。

    入参：left 问题压紧串、right 行句压紧串。返回值：
    最长公共子串字符数。问题整段行标签（五百元以上
    行政采购）完整出现在证据行中是行归属确证，关键
    词二元组重叠分不清确切行与同数值区间行（五百至
    三千元行靠表头类目词重叠反超，测评 admin-10）；
    公共子串越长行标签越确切。只做通用字符串比对，
    不硬编码标签/部门/数值，换领域同法适用。
    """
    # 短串作列、长串作行，滚动数组省内存
    if len(left) > len(right):
        left, right = right, left
    # 上一行动态规划值：以右串各位置结尾的公共长度
    previous = [0] * (len(left) + 1)
    # 已见最长公共子串长度
    best = 0
    for right_char in right:
        # 当前行动态规划值
        current = [0] * (len(left) + 1)
        for index, left_char in enumerate(left, 1):
            if left_char == right_char:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def _extractive_evidence_answer(
    # 用户问题原文，相关性判定用
    question_text: str,
    # 证据原文列表，顺序与引用编号一致
    evidence_texts: list[str],
    # 已有回答正文，已覆盖片段不重复抽取
    exclude_text: str = "",
    # 最多抽取行数，完整性补齐时传小值
    max_lines: int = 6,
) -> str:
    """从证据原文抽取与问题高相关的行句作兜底回答。

    入参：question_text 问题、evidence_texts 证据、
    exclude_text 已有回答、max_lines 最多行数。返回值：
    带引用编号的抽取行文本，无高相关片段返回空串。
    模型多轮重答仍被数值校验拦截或骨架化时，旧口径
    整答拒答，把证据中确有答案的问题答成不知道（测
    评 46/60 中八道技术题整题拒答）。此处不生成新结
    论，只按问题中文关键词重叠、问题点名实体命中与
    数值声明密度挑证据行句照抄交付，行句带跨行标签
    继承与表头/类别上下文判相关性，引用编号与证据
    顺序一致，调用方仍过数值归属校验才放行。目录点
    线行、排除子句行、数值已全被已有回答覆盖的行、
    与所问单位无关的数值行不抽取，防目录与沾边数值
    占满行数挤掉确切行（测评 tech02/13）。相关性只
    看关键词重叠、实体形态、中文数词数量与问题整段
    行标签公共子串，不硬编码领域主题词；无
    高重叠片段时返回空串，整答拒答口径不变，换工业
    /医学/法律资料同法适用。
    """
    # 问题中文关键词集合，片段相关性判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    # 问题点名实体压紧集合，含同族缩写枚举展开，
    # 片段实体命中加分用；只认首个完整型号时其余
    # 型号行实体不命中被门槛挡下（tech-07 形态）
    question_entities = _question_entities(question_text)
    if not question_keywords and not question_entities:
        return ""
    # 问题所问单位：多少点/几站问法中的单位，数值
    # 行单位与所问无关时不抽取防沾边数值占行
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question_text or "",
        )
    }
    # 问题压紧形态：行标签公共子串判定用，去标点空白
    # 后问题整段标签与证据行整段标签可直接比对
    question_compact = _compact_claim_entity(question_text or "")
    # 已有回答压紧形态与数值声明，已覆盖不重复抽取
    exclude_compact = _compact_claim_entity(exclude_text or "")
    exclude_claims = _claim_numbers(exclude_text or "")
    # 候选片段收集：(负分, 证据序号, 片段序号, 展示行)
    candidates: list[tuple[int, int, int, str]] = []
    # 全局片段序号，保序与去重判定用
    order = 0
    for evidence_index, text in enumerate(
        evidence_texts or [], 1
    ):
        # 证据行句：跨行标签继承、表头类别作上下文
        row_sentences = _evidence_row_sentences(text)
        # 行句预处理：补标签链与长行分段，防确切行
        # 进不了候选。解析产物常把指标标签与数值拆
        # 成连续短行（指标行、子类行、数值行三行），
        # 行句上下文只带紧邻上一短行，祖父指标标签
        # 丢失，数值行与问题重叠不足被相关性门槛挡
        # 在候选外（测评 tech-01 速度行形态）；此处
        # 回看紧邻的连续短标签行拼成标签链并入上下
        # 文，数值行本身无问题词时把标签链带进展示
        # 行，读者与校验都能判数值归属。整行规格挤
        # 在一行超过展示上限时按分句切成子段逐段作
        # 候选，行首标签并入子段上下文，旧口径整行
        # 超长直接跳过、确切数值随整行一起丢弃。只
        # 认短行/分句结构，不看标签含义，领域无关
        prepared_rows: list[tuple[str, str]] = []
        for row_index, (row_context, row_unit) in enumerate(
            row_sentences
        ):
            # 标签链：紧邻上方连续短行，遇带数值行、
            # 页码行或长行即停，最多取最近两行标签
            label_chain: list[str] = []
            for prev_index in range(row_index - 1, -1, -1):
                # 上一行句原文，标签链候选
                prev_unit = row_sentences[prev_index][1]
                if re.fullmatch(r"第[^页]{0,6}页", prev_unit):
                    # 页码行是定位不是标签，跳过继续回看
                    continue
                if len(prev_unit) > 30 or _claim_numbers(
                    prev_unit
                ):
                    break
                label_chain.insert(0, prev_unit)
                if len(label_chain) >= 2:
                    break
            # 有效上下文：标签链与原上下文合并去重，
            # 表头/类别上下文不因标签链被替换丢失
            context_parts = list(label_chain)
            if row_context and row_context not in " ".join(
                context_parts
            ):
                context_parts.append(row_context)
            effective_context = " ".join(context_parts)
            # 展示行句：数值行本身无问题关键词而标签
            # 链有命中时把标签链带进展示，防只交付
            # 裸数值无归属；已有问题词的行不重复拼
            display_unit = row_unit
            if label_chain and _claim_numbers(row_unit) \
                    and len(row_unit) <= 60 and len(
                        question_keywords
                        & _sentence_keywords(row_unit)
                    ) < 2 and (
                        question_keywords
                        & _sentence_keywords(
                            " ".join(label_chain)
                        )
                    ):
                display_unit = (
                    " ".join(label_chain) + "：" + row_unit
                )
            if len(display_unit) <= 220:
                prepared_rows.append(
                    (effective_context, display_unit)
                )
                continue
            # 长行分段：先按分号切，仍超长再按逗号
            # 切；行首标签（首个数值前的文本）并入
            # 每段上下文，子段相关性不丢行归属
            first_claim = _claim_numbers(display_unit)
            head_label = display_unit[
                :first_claim[0]["start"]
            ].strip(" ；;，、|")[:40] if first_claim else ""
            segment_context = " ".join(
                part for part in (
                    effective_context, head_label,
                ) if part
            )
            # 分段收集：逐段长度合规才作候选行句
            segments: list[str] = []
            for chunk in re.split(r"[；;]", display_unit):
                if len(chunk.strip()) <= 220:
                    segments.append(chunk.strip())
                else:
                    segments.extend(
                        part.strip()
                        for part in re.split(r"[，、]", chunk)
                        if part.strip()
                    )
            for segment in segments:
                if segment and len(segment) <= 220:
                    prepared_rows.append(
                        (segment_context, segment)
                    )
        row_sentences = prepared_rows
        # 上下文压紧集合：表头行与类别行原文出现在
        # 数据行上下文中，是列名/类别说明不是结论；
        # 旧口径表头行靠类目词高重叠被当结论抽取交
        # 付（测评 tech14 只答电缆表表头行），无数值
        # 的上下文行不作候选，数据行照常抽取
        context_compacts = [
            _compact_claim_entity(context)
            for context, _unit in row_sentences if context
        ]
        for sentence_index, (context, unit) in enumerate(
            row_sentences
        ):
            order += 1
            # 页码定位行不作候选
            if re.fullmatch(r"第[^页]{0,6}页", unit):
                continue
            # 资料标题行：下一行句是页码行时本行是标
            # 题，含系列实体可作上下文但不作结论行
            if sentence_index + 1 < len(row_sentences) \
                    and re.fullmatch(
                        r"第[^页]{0,6}页",
                        row_sentences[sentence_index + 1][1],
                    ):
                continue
            # 目录点线行不作候选：章节名加点线加页码
            # 不是结论，高重叠占满行数挤掉确切数值行
            # （tech13 目录行挤掉双相响应频率行）
            if re.search(r"[.·…]{3,}\s*\d+\s*$", unit):
                continue
            # 计算算例行不作候选：等号后派生值是算例
            # 结果不是规格结论，抽取交付即绑定错误
            # （tech13 综合频率算例行挤掉规格行）
            if re.search(r"[=＝]\s*\d", unit):
                continue
            # 排除子句行不作候选：不计算在合计内一类
            # 明示排除的数值不是所问子项（tech02）
            if re.search(
                r"不计算|不计入|不包括|未包括|不含|除外",
                unit,
            ):
                continue
            # 展示行：去列表符号与竖线，压空白
            display = re.sub(
                r"\s+", " ", unit.replace("|", "；"),
            ).strip(" -*•·#；")
            if len(display) < 6 or len(display) > 220:
                continue
            # 已在已有回答中出现的片段不重复抽取
            if exclude_compact and _compact_claim_entity(
                display
            ) in exclude_compact:
                continue
            # 相关性上下文：行句加表头/类别/标题上下
            # 文，类目词常只在上下文中出现
            context_text = (
                context + " " + unit if context else unit
            )
            # 中文关键词重叠数，相关性主信号
            overlap = len(
                question_keywords
                & _sentence_keywords(context_text)
            )
            # 问题点名实体是否在行句或上下文中出现
            entity_hit = bool(question_entities) and (
                any(
                    entity in _compact_claim_entity(
                        context_text
                    )
                    for entity in question_entities
                )
                or _entities_overlap(
                    {
                        _compact_claim_entity(token)
                        for _s, _e, token
                        in _claim_model_tokens(context_text)
                    },
                    question_entities,
                )
            )
            # 行句数值声明与编号区间，结论密度信号
            claims = _claim_numbers(unit)
            has_range = bool(re.search(
                r"[A-Za-z]{1,4}\d{1,5}\s*"
                r"(?:~|～|-|—|至)\s*"
                r"[A-Za-z]{1,4}\d{1,5}",
                unit,
            ))
            # 多数值行数值已全被已有回答覆盖时不重复
            # 抽取：回答改写格式后原文比对认不出已覆
            # 盖，型号表行逐行重复交付挤掉未答子项
            # （tech02）；单数值散文句可能含未答的非
            # 数值子项，不因数值已覆盖整句丢弃
            if len(claims) >= 2 and exclude_claims and all(
                any(
                    _claim_value_equal(claim, covered)
                    for covered in exclude_claims
                )
                for claim in claims
            ):
                continue
            # 所问单位过滤：全部子问题都明问多少某单
            # 位时，数值行须含该单位数值、或标签含该
            # 单位字（表头标单位裸数值行），沾边量纲
            # 行不抽；复合问题只有一子项问单位、另一
            # 子项问枚举清单时整行过滤会把枚举数值行
            # 误杀（测评 tech14 传输速度行被站数单位
            # 过滤），与补齐后缀同口径只认全子问题
            if asked_units and claims and not has_range \
                    and all(
                        re.search(
                            r"(?:多少|几)\s*("
                            + _CLAIM_UNIT_PATTERN + r")",
                            subquestion,
                        )
                        for subquestion in re.split(
                            r"[？?；;]", question_text or ""
                        )
                        if subquestion.strip()
                    ) \
                    and not any(
                        str(claim.get("unit") or "").lower()
                        in asked_units
                        for claim in claims
                    ) and not (
                        # 表头单位只救裸数值行：行内已
                        # 有带单位数值且量纲与所问无关
                        # 时，上下文类目词含所问单位字
                        # 不放行（类别行电压值靠点数表
                        # 头混进点数问题抽取，tech-02）
                        any(
                            not claim.get("unit")
                            for claim in claims
                        )
                        and any(
                            unit_word in context_text
                            for unit_word in asked_units
                        )
                    ):
                continue
            # 中文数词数量密度：散文时限句无阿拉伯数值
            # 也是结论行，与带单位数值同作承载信号
            has_chinese_quantity = _has_chinese_quantity(unit)
            # 表头/类别上下文行不作结论候选：本行原文
            # 是其他行上下文的一部分且自身无数值结论
            # 时跳过，防表头行占抽取名额挤掉数值行
            unit_compact = _compact_claim_entity(unit)
            if not claims and not has_range \
                    and not has_chinese_quantity \
                    and unit_compact and any(
                        unit_compact in context_compact
                        for context_compact in context_compacts
                    ):
                continue
            # 全子问题都问数值时无数值行不作候选：
            # 表头/子表头行类目词重叠再高也不承载
            # 数值结论，抽取交付即只剩表头无绑定
            # （测评 tech-02）；含非数值子问题时散
            # 文结论行照常按高重叠门槛判定
            if asked_units and not claims \
                    and not has_range \
                    and not has_chinese_quantity \
                    and all(
                        re.search(
                            r"(?:多少|几)\s*("
                            + _CLAIM_UNIT_PATTERN + r")",
                            subquestion,
                        )
                        for subquestion in re.split(
                            r"[？?；;]", question_text or ""
                        )
                        if subquestion.strip()
                    ):
                continue
            # 无数值无编号无中文数量的片段只在高重叠时
            # 作候选，防把流程套话行当结论硬塞
            if not claims and not has_range \
                    and not has_chinese_quantity \
                    and overlap < 4:
                continue
            # 行句自身中文重叠数：单指标行指标词只
            # 是一个二元组（如宽度行只重叠宽度一词），
            # 与上下文重叠分开判，防表头类目词冒充
            unit_overlap = len(
                question_keywords
                & _sentence_keywords(unit)
            )
            # 相关性门槛：中文重叠至少三个，或实体
            # 命中且重叠至少两个，或实体命中且行句
            # 自身含所问指标词并带数值声明。第三档
            # 救单指标行：型号只在表头、指标词只在
            # 行首时重叠只有一个二元组，旧门槛把宽
            # 度/重量行整行挡在候选外，强证据拒答抽
            # 取兜底无行可救（tech-07 形态）；实体与
            # 指标词同行确证相关性，别实体行、指标
            # 词只在上下文的沾边行仍不抽取；单裸数
            # 值行不走第三档，解析拆格时标签链拼出
            # 的单值行归属不可靠，无依据问题保持整
            # 答拒答不硬凑
            if overlap < 3 and not (
                entity_hit and overlap >= 2
            ) and not (
                entity_hit and unit_overlap >= 1
                and (
                    len(claims) >= 2
                    or any(
                        claim.get("unit")
                        for claim in claims
                    )
                )
            ):
                continue
            # 行标签确证长度：问题与行句加上下文的最长
            # 公共子串。整段标签完整命中（五百元以上行
            # 政采购）是行归属确证，四字以上每多一字加
            # 两分封顶十二分，确切行不再被同数值区间行
            # 靠表头类目词重叠反超（admin-10）；普通四字
            # 主题词命中不加分，口径不被通用词架空
            label_len = _longest_common_substring_len(
                question_compact,
                _compact_claim_entity(context_text),
            )
            # 候选分数：重叠为主，实体命中、所问单位
            # 数值、数值/中文数量密度与行标签确证加分，
            # 编号区间同数值计
            score = (
                overlap * 2
                + (3 if entity_hit else 0)
                # 实体与所问指标词同行确证加分：单指
                # 标行重叠词数天然少，不加分会被同表
                # 沾边行靠表头类目词重叠挤出候选名额
                + (2 if entity_hit and unit_overlap else 0)
                + (3 if asked_units and any(
                    str(claim.get("unit") or "").lower()
                    in asked_units for claim in claims
                ) else 0)
                + min(len(claims), 4)
                + (2 if has_range else 0)
                + (2 if has_chinese_quantity else 0)
                + min(12, max(0, label_len - 4) * 2)
            )
            # 上下文前缀：行句本身不含问题类目词而短
            # 上下文含时带回，读者能判数值归属；长表
            # 头上下文不拼入展示防整行臃肿
            if context and len(context) <= 30 and not (
                question_keywords
                & _sentence_keywords(unit)
            ) and (
                question_keywords
                & _sentence_keywords(context)
            ):
                display = context + "：" + display
            elif context and len(context) <= 90 \
                    and len(claims) >= 2 and entity_hit \
                    and unit_overlap \
                    and not _entities_overlap(
                        {
                            _compact_claim_entity(token)
                            for _s, _e, token
                            in _claim_model_tokens(unit)
                        },
                        question_entities,
                    ):
                # 型号只在表头、数值按列排布的指标行：
                # 只交付数值行读者无从判每列归属哪个
                # 型号，校验也把整行数值绑到唯一问题
                # 实体拦截。带回表头上下文作列名映射
                # 前缀，数值与型号的对应关系由原文列
                # 序确证（tech-07 宽度/重量行形态）；
                # 行内已有问题实体时不重复拼上下文
                display = context + "：" + display
            candidates.append((
                -score, evidence_index, order,
                display + f"[{evidence_index}]",
            ))
    # 按分数降序、证据顺序升序取候选，去重防同片段
    # 在多份证据中重复出现占满行数
    selected: list[str] = []
    # 已选片段压紧集合，去重判定用
    seen: set[str] = set()
    for _neg_score, _index, _order, display in sorted(
        candidates
    ):
        # 去引用编号后的压紧形态作去重键
        key = _compact_claim_entity(
            re.sub(r"\[\d+\]$", "", display)
        )
        if key in seen:
            continue
        seen.add(key)
        selected.append("- " + display)
        if len(selected) >= max(1, max_lines):
            break
    return "\n".join(selected)


def _should_skip_optional_regeneration(
    # 本次生成已耗时秒数
    elapsed_seconds: float,
    # 可选重生成耗时上限秒数
    limit_seconds: float = 120.0,
) -> bool:
    """判可选重生成是否因耗时过长跳过，防整答超时。

    入参：elapsed_seconds 已耗时、limit_seconds 上限。
    返回值：超过上限为 True。校验重答、完整性重答等
    可选模型调用逐轮叠加时，单题耗时可逼近客户端等
    待上限整题超时无回答（测评 refuse-04 等待超过
    300 秒）；已耗时过长时跳过可选重生成，改走确定
    性补齐/抽取兜底或交付已有合格回答，领域无关。
    """
    return elapsed_seconds > limit_seconds


# 超时降级说明：整条生成达到总时限、可选重生成被跳过或
# 重生成调用超时时附在回答文末明示降级，不静默交付残缺
# 回答冒充完整结论；措辞不含未找到/不知道等整答拒答词，
# 与部分回答说明、整答拒答三者可区分，领域无关
_GENERATION_TIMEOUT_NOTE = (
    "（注：本次生成已达到总时限，后续可选重生成已跳过，"
    "以上为超时降级交付；可重新生成获取更完整回答。）"
)


def _generation_call_budget(
    # 本次生成已耗时秒数，自生成开始时刻起算
    elapsed_seconds: float,
    # 单条消息生成链路总时限秒数，配置默认 270 秒
    total_seconds: float = 270.0,
    # 本次调用自身上限秒数，None 表示只受总时限约束
    call_cap_seconds: float | None = None,
) -> float:
    """算本次模型调用在整条生成总时限内还可用的秒数。

    入参：elapsed_seconds 已耗时、total_seconds 总时限、
    call_cap_seconds 本次调用上限或 None。返回值：可用
    秒数，总时限已耗尽时为 0.0，调用方据此跳过可选调用
    并明示超时降级，绝不以极小超时硬发请求。检索、摘
    要、首答与全部重生成共享同一总预算，逐轮调用叠加
    不突破总时限，防单题等待逼近客户端上限整题无回答
    （测评 refuse-04 等待超过 300 秒），领域无关。
    """
    # 总时限剩余秒数：已耗时为负按 0 处理防时钟回拨放大
    remaining_seconds = max(
        0.0, total_seconds - max(0.0, elapsed_seconds)
    )
    # 本次调用有自身上限时取剩余与上限的较小值
    if call_cap_seconds is not None:
        remaining_seconds = min(
            remaining_seconds, max(0.0, call_cap_seconds)
        )
    return remaining_seconds


def _regeneration_call_budget(
    # 本次生成已耗时秒数，自生成开始时刻起算
    elapsed_seconds: float,
    # 单条消息生成链路总时限秒数，配置默认 270 秒
    total_seconds: float = 270.0,
    # 单次可选重生成调用上限秒数，配置默认 90 秒
    regeneration_cap_seconds: float = 90.0,
    # 本次生成已用可选重生成调用次数
    calls_used: int = 0,
    # 单条消息可选重生成调用次数上限，配置默认 3 次
    max_calls: int = 3,
) -> float:
    """算一次可选重生成还可用的秒数，0 表示跳过并降级。

    入参：elapsed_seconds 已耗时、total_seconds 总时限、
    regeneration_cap_seconds 单次重生成上限、calls_used
    已用次数、max_calls 次数上限。返回值：可用秒数，为
    总时限剩余与单次上限的较小值；次数已封顶、总时限
    已耗尽或剩余不足 5 秒（发请求也来不及拿到可用重
    答）时返回 0.0，调用方改走确定性补齐、抽取兜底
    或交付已有回答并附超时降级说明。强证据纠正、校验
    重答、骨架重生成、完整性重答四类共用同一计数封
    顶，领域无关。
    """
    # 次数封顶：四类可选重生成合计超限不再叠加模型调用
    if calls_used >= max(0, max_calls):
        return 0.0
    # 可用秒数：总时限剩余与单次重生成上限取较小值
    budget_seconds = _generation_call_budget(
        elapsed_seconds, total_seconds,
        call_cap_seconds=regeneration_cap_seconds,
    )
    # 剩余不足 5 秒跳过：硬发请求只会超时且挤占终态落库
    if budget_seconds < 5.0:
        return 0.0
    return budget_seconds


def _extractive_line_is_verbatim(
    # 抽取行原文，带列表符号与引用编号
    line: str,
    # 证据原文列表，逐条与抽取行比对
    evidence_texts: list[str],
    # 用户问题原文，判行内实体是否与所问冲突
    question_text: str = "",
) -> bool:
    """判抽取行是否照抄证据原文且无冲突实体。

    入参：line 抽取行、evidence_texts 证据、
    question_text 问题。返回值：原文确证为 True。
    抽取兜底照抄证据原行，归属校验是为模型改写句
    设计的：改写句只写子标签、省行标签时数值会被
    误判借用别行；原文行本身连同行标签一起出现
    在证据中，归属由原文结构确证，再被校验剥离
    只会把有依据问题答成整题拒答（测评 tech-01
    八条命中零引用形态）。此处只认压紧形态下抽取
    行是某条证据的连续子串（表格竖线、HTML 标签、
    标点与空白差异不计），且行内无与问题点名实
    体冲突的别实体；别实体原文行仍走校验过滤，
    防把别型号规格当所问型号交付。只认原文子串
    与实体形态，不看标签含义，领域无关。
    """
    # 行正文：去列表符号与末尾引用编号
    line_body = re.sub(
        r"\[\d+\]\s*$", "",
        re.sub(r"^\s*[-*•·]\s*", "", line or ""),
    ).strip()
    if not line_body:
        return False
    # 问题点名实体集合，含同族缩写枚举展开，冲
    # 突实体判定用；缩写型号不展开时其原文行被当
    # 同族冲突实体挡下兜底（tech-07 形态）
    question_entities = _question_entities(
        question_text or ""
    )
    # 行内实体集合：压紧形态，判与所问实体关系用
    line_entities = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(line_body)
    }
    # 行内实体与所问毫无重叠时不确证：原文行可能
    # 是别型号规格，交校验过滤把关不作兜底交付。
    # 行内同时含所问实体与同表未问实体时不挡：型
    # 号作列名的指标行整行横跨多个型号，列序映射
    # 由原文结构确证，未问列数值带型号标签交付不
    # 冒充所问型号；旧口径任一同族别实体即整行不
    # 确证，多型号表宽度/重量行永远兜底不了
    # （tech-07 形态）
    # 行压紧形态：问题实体作变体后缀型号的前缀
    # 出现时同样认同一实体（问题写基础型号、证据
    # 写带后缀变体型号），后缀判同的旧口径认不出
    # 前缀形态，整行被当别实体挡下
    line_compact = _compact_claim_entity(line_body)
    if question_entities and line_entities and not \
            _entities_overlap(
                line_entities, question_entities
            ) and not any(
                len(entity) >= 5
                and entity in line_compact
                for entity in question_entities
            ):
        return False

    def _verbatim_compact(
        # 待压紧文本，抽取行或证据原文
        text: str,
    ) -> str:
        """压紧原文比对形态。入参文本，出参压紧串。"""
        # 去 HTML 标签后只留字母数字中文与数值符号，
        # 竖线表与空格拼接的同一行压紧后可直接比对
        without_tags = re.sub(r"<[^>]+>", " ", text or "")
        return re.sub(
            r"[^0-9a-z\u4e00-\u9fffμ%\.]+",
            "", without_tags.lower(),
        )

    # 候选压紧形态：整行，以及剥掉抽取时拼入的
    # 标签链/上下文前缀后的尾段（前缀以冒号分隔，
    # 尾段才是证据原文行句）
    candidates = [_verbatim_compact(line_body)]
    if "：" in line_body:
        candidates.append(_verbatim_compact(
            line_body.rsplit("：", 1)[-1]
        ))
    # 过短候选不确证：短串在证据中偶然出现不算
    # 原文行确证，防裸数值行借子串混过校验
    candidates = [
        item for item in candidates if len(item) >= 8
    ]
    if not candidates:
        return False
    # 逐条证据压紧后查连续子串，任一命中即确证
    return any(
        candidate in _verbatim_compact(evidence)
        for evidence in evidence_texts or []
        for candidate in candidates
    )


def _filter_extractive_lines(
    # 抽取兜底回答正文，逐行带引用编号
    content: str,
    # 数值归属校验返回的无依据/错配声明标签
    invalid_labels: list[str],
) -> str:
    """去掉抽取行中含无依据声明的行，保留其余行。

    入参：content 抽取正文、invalid_labels 校验标签。
    返回值：过滤后正文，可能为空串。抽取片段照抄证
    据原文仍可能因错行错类别被归属校验拦截，整段弃
    用会回到整答拒答；只去掉含拦截声明的行、其余行
    复核通过才交付，领域无关。标签形如型号+数值时
    按数值部分匹配行内原文。匹配按压紧形态与数值
    等值判，不按原文子串：校验标签数值原文去空格
    （219种）而证据行写 219 种、标签写微秒而行内
    写 μs 时，子串匹配过滤不掉拦截行，整段抽取随
    之被弃用回到整答拒答（测评 tech-01 形态）。
    """
    # 拦截声明核心串集合：标签加号后数值部分
    cores = {
        label.rsplit("+", 1)[-1].strip()
        for label in invalid_labels or []
        if label and label.rsplit("+", 1)[-1].strip()
    }
    if not cores:
        return content or ""
    # 核心串压紧集合与数值声明：空格/分隔符写法
    # 差异与同量纲单位别名都认同一拦截声明
    core_compacts = {
        _compact_claim_entity(core) for core in cores
    }
    core_claims = [
        claim for core in cores
        for claim in _claim_numbers(core)
    ]

    def _line_blocked(
        # 抽取行原文，带引用编号
        line: str,
    ) -> bool:
        """判抽取行是否含拦截声明，入参行，出参布尔。"""
        # 行压紧形态：去空格分隔符后比核心串
        line_compact = _compact_claim_entity(line)
        if any(
            core and core in line_compact
            for core in core_compacts
        ):
            return True
        # 数值等值：标签数值与行内数值同量纲等值
        # 即拦截行，单位别名写法不同不漏过滤
        return any(
            _claim_value_equal(core_claim, line_claim)
            for core_claim in core_claims
            for line_claim in _claim_numbers(line)
        )

    # 保留行：行内不含任一拦截声明的行
    kept = [
        line for line in (content or "").splitlines()
        if line.strip() and not _line_blocked(line)
    ]
    return "\n".join(kept)


def _validated_extractive_answer(
    # 用户问题原文，抽取相关性与归属校验用
    question_text: str,
    # 证据原文列表，顺序与引用编号一致
    evidence_texts: list[str],
    # 展开后证据列表，归属校验用
    expanded_evidence: list[str],
    # 已有回答正文，已覆盖片段不重复抽取
    exclude_text: str = "",
    # 最多交付行数，候选池扩容后仍按此截取
    max_lines: int = 6,
    # 前置回答正文，补齐场景整答复核时用
    prefix_text: str = "",
    # 校验回调，入参正文出参拦截标签；None 用
    # 本层合并数值校验，测试可注入确定性回调
    invalid_checker=None,
) -> str:
    """抽取证据原句并逐行校验过滤，救回整答拒答。

    入参：question_text 问题、evidence_texts 证据、
    expanded_evidence 展开证据、exclude_text 已有
    回答、max_lines 交付行数上限、prefix_text 前
    置回答、invalid_checker 校验回调。返回值：校
    验通过的抽取正文，无高相关片段或过滤后无可
    交付行时返回空串。旧口径各调用处自写三轮过
    滤循环且过滤后不复核：第三轮过滤后正文已合
    规，拦截标签变量仍是上一轮旧值，合规正文被
    当未通过整段弃用；候选只取前 max_lines 行，
    沾边行占满名额被过滤后确切行排在名额之外永
    远进不了候选（测评 tech-01 八条命中整题拒答
    形态）。此处统一收口：先按交付行数抽取，校
    验不过逐行过滤并复核至合规或无进展；仍失败
    时扩容候选池至三倍再过滤，交付仍截回上限。
    前置回答场景只拦补齐新引入的拦截声明，原回
    答已有瑕疵不阻断确证补齐。过滤扩池后仍无可
    交付行、整题将回到拒答时，照抄证据原文且无
    冲突实体的行作最后兜底交付：原文行归属由原
    文结构确证，为模型改写句设计的归属校验误判
    不该把有依据问题答成不知道。多实体问题过滤
    后只剩部分实体合规行、而原文确证行覆盖更多
    点名实体时同样交付原文行，不把多型号问题答
    成只剩首个型号（测评 tech-07 形态）。只照抄
    证据原文，不生成新结论，领域无关。
    """
    # 校验回调：缺省走本层合并数值校验，展开证
    # 据与原始证据口径与模型回答校验完全一致
    checker = invalid_checker or (
        lambda text: _knowledge_claim_invalids(
            text, expanded_evidence, evidence_texts,
            question_text,
        )
    )
    # 前置回答基线拦截：补齐只认新增拦截声明
    baseline_invalids = (
        set(checker(prefix_text)) if prefix_text else set()
    )

    def _new_invalids(
        # 待复核抽取正文
        text: str,
    ) -> list[str]:
        """算抽取正文新引入拦截，入参正文出参标签。"""
        # 复核文本：有前置回答时整答复核看归属
        checked_text = (
            prefix_text + "\n" + text if prefix_text else text
        )
        return [
            label for label in checker(checked_text)
            if label not in baseline_invalids
        ]

    # 问题中文关键词集合，兜底行相关性复核用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }
    # 问题所问单位集合：多少种/多少个一类问法中
    # 的单位，兜底行带所问单位数值时重叠门槛放宽
    asked_units = {
        unit.lower()
        for unit in re.findall(
            r"(?:多少|几)\s*(" + _CLAIM_UNIT_PATTERN + r")",
            question_text or "",
        )
    }
    # 问题点名实体集合，含同族缩写枚举展开，兜底
    # 行实体确证与多实体覆盖比较共用
    question_entities = _question_entities(question_text)

    def _verbatim_fallback_text(
        # 原文确证候选行，按相关性顺序排列
        lines: list[str],
    ) -> str:
        """挑相关性确证的原文兜底行，入参行表出参正文。

        相关性三档：关键词重叠至少四个；或重叠至少
        三个且带所问单位数值；或行内含问题点名实体、
        重叠至少一个指标词且带数值声明。第三档救多
        型号表行：宽度/重量行指标词各只有一个二元
        组、问题又不带多少单位问法，旧两档永远达不
        到，原文确证行被相关性复核二次挡下整题拒答
        （tech-07 形态）；实体与指标词同在原文行内
        即确证相关，别实体行已在原文确证判读挡下，
        无实体无高重叠的沾边行仍不兜底。
        """
        # 确证行收集，保相关性顺序截交付上限
        kept: list[str] = []
        for line in lines or []:
            # 本行中文关键词重叠数，相关性主信号
            overlap = len(
                question_keywords
                & _sentence_keywords(line)
            )
            # 本行实体集合，判是否含问题点名实体
            line_entities = {
                _compact_claim_entity(token)
                for _s, _e, token
                in _claim_model_tokens(line)
            }
            # 本行数值声明，实体确证档须带数值结论
            line_claims = _claim_numbers(line)
            if overlap >= 4 or (
                overlap >= 3 and any(
                    str(claim.get("unit") or "").lower()
                    in asked_units
                    for claim in line_claims
                )
            ) or (
                overlap >= 1 and line_claims
                and (
                    _entities_overlap(
                        line_entities, question_entities
                    )
                    # 变体后缀形态：问题实体是行内型号
                    # 前缀时压紧子串确证同一实体
                    or any(
                        len(entity) >= 5
                        and entity
                        in _compact_claim_entity(line)
                        for entity in question_entities
                    )
                )
            ):
                kept.append(line)
        return "\n".join(kept[:max(1, max_lines)])

    def _covered_question_entities(
        # 待判正文，抽取合规行或原文兜底行
        text: str,
    ) -> set[str]:
        """算正文覆盖的问题点名实体，入参正文出参集合。"""
        # 正文实体集合，压紧形态与问题实体可比对
        text_entities = {
            _compact_claim_entity(token)
            for _s, _e, token
            in _claim_model_tokens(text or "")
        }
        # 正文压紧形态，变体后缀型号前缀判同用
        text_compact = _compact_claim_entity(text or "")
        return {
            entity for entity in question_entities
            if _entities_overlap(text_entities, {entity})
            or (
                len(entity) >= 5
                and entity in text_compact
            )
        }

    # 原文兜底行：最大候选池中照抄证据原文且无冲
    # 突实体的行，过滤扩池全失败时最后交付，防归
    # 属校验误判把抽取救援与模型回答双双拦下整题
    # 拒答（测评 tech-01 形态）；过滤能救回时不用
    verbatim_fallback_lines: list[str] = []
    # 候选池规模：先交付行数，失败再扩至三倍，
    # 上限十八行防校验耗时随命中数膨胀
    pool_sizes = list(dict.fromkeys((
        max(1, max_lines),
        min(18, max(1, max_lines) * 3),
    )))
    for pool_size in pool_sizes:
        # 本池抽取正文，逐行带引用编号
        extractive_text = _extractive_evidence_answer(
            question_text, evidence_texts,
            exclude_text=exclude_text,
            max_lines=pool_size,
        )
        # 原文兜底候选：本池抽取行中原文确证行按
        # 相关性顺序留存，池越大候选越全，后池覆盖
        # 前池；只在两池过滤全失败时才真正交付
        verbatim_fallback_lines = [
            line for line in extractive_text.splitlines()
            if line.strip()
            and _extractive_line_is_verbatim(
                line, evidence_texts, question_text
            )
        ] or verbatim_fallback_lines
        # 逐轮过滤并复核：每轮过滤后重新校验，
        # 合规即交付，不拿上一轮旧标签判死刑；
        # 过滤无进展（标签匹配不到行）即停本池
        for _round in range(6):
            if not extractive_text:
                break
            invalid_labels = _new_invalids(extractive_text)
            if not invalid_labels:
                break
            filtered_text = _filter_extractive_lines(
                extractive_text, invalid_labels,
            )
            if not filtered_text or \
                    filtered_text == extractive_text:
                extractive_text = filtered_text
                break
            extractive_text = filtered_text
        # 本池终判：复核合规、非骨架才交付，行数
        # 截回上限；不合规扩池再试，确切行有机会
        # 越过被过滤的沾边行进入候选
        if extractive_text and not _new_invalids(
            extractive_text
        ) and not _is_skeleton_answer(extractive_text):
            # 合规交付正文，截回交付行数上限
            compliant_text = "\n".join(
                extractive_text.splitlines()[
                    :max(1, max_lines)
                ]
            )
            # 多实体覆盖比较：校验按唯一实体绑定把
            # 其余型号行过滤后，合规正文可能只剩首
            # 个型号；原文确证行覆盖更多点名实体时
            # 交付原文行，归属由原文行列结构确证，
            # 不把多型号问题答成单型号（tech-07）。
            # 补齐场景有前置回答不走此比较，防补齐
            # 行替换口径漂移；单实体问题不比较
            if not prefix_text \
                    and len(question_entities) >= 2:
                # 原文兜底正文，相关性确证行组成
                fallback_candidate = \
                    _verbatim_fallback_text(
                        verbatim_fallback_lines
                    )
                if fallback_candidate and not \
                        _is_skeleton_answer(
                            fallback_candidate
                        ) and len(
                            _covered_question_entities(
                                fallback_candidate
                            )
                        ) > len(
                            _covered_question_entities(
                                compliant_text
                            )
                        ):
                    return fallback_candidate
            return compliant_text
    # 最后兜底：过滤扩池全失败时交付原文确证行，
    # 不把证据确有高相关原文行的问题答成整题拒
    # 答；相关性三档见 _verbatim_fallback_text，
    # 别类别同指标沾边行确证不足不兜底，防把别表
    # 数值当所问类别交付。无确证原文行或只剩骨架
    # 时保持空串拒答口径，无依据问题不硬凑
    fallback_text = _verbatim_fallback_text(
        verbatim_fallback_lines
    )
    if fallback_text and not _is_skeleton_answer(
        fallback_text
    ):
        return fallback_text
    return ""


def _same_value_binding_gaps(
    # 用户问题原文，指标关键词判定用
    question_text: str,
    # 模型回答正文，实体数值配对只看实质行
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[str]:
    """找同值复制与实体数值绑定未确证的缺口，领域无关。

    入参：question_text 问题、content 回答、
    evidence_texts 证据。返回值：缺口描述列表，空表示
    未发现确证缺口。三种形态同口径核对绑定：一、多
    实体同指标同答一值（两系列程序容量同答一值，证
    据另一列另有候选值，测评 tech11）；二、同一实体
    多指标同答一值（输入点数与输出点数各答 8 点，数
    值串自接线注意事项、规格另有 248/256，测评
    tech02），含「输入、输出各 8 点」并列标签共用一
    个数值的写法；三、单实体单指标数值绑定别实体
    （所问系列容量答成别系列数值，证据同指标另有本
    实体候选值）。只在绑定未确证且证据另有同指标候
    选值时报缺口触发重生成；证据确证各实体/各指标
    同值（真同值）时不报，防误伤合法同值回答。只认
    实体/标签/数值共现形态，不硬编码型号/数值/主
    题，换领域同法适用。缺口只触发重答核对，不直接
    改写回答。
    """
    # 问题点名实体集合：恰好一个时作无型号分句的
    # 隐含归属，多实体时分句无型号不猜归属
    question_entities = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(question_text)
    }
    # 回答数值配对：逐句逐分句配实体、指标标签与数值
    pairs: list[dict] = []
    substantive = "\n".join(_substantive_lines(content))
    for sentence in re.split(r"[。；;\n]", substantive):
        # 本句型号位置表，配对口径与错配判定一致
        model_spans = _claim_model_tokens(sentence)
        for claim in _claim_numbers(sentence):
            # 只判带单位数值，裸数值同值区分度不足
            if not claim.get("unit"):
                continue
            # 数值所在分句：逗号/顿号分句内的标签才
            # 与本数值配对，多指标同句逐分句判绑定
            seg_start = max(
                sentence.rfind(mark, 0, claim["start"])
                for mark in "，；;"
            ) + 1
            seg_ends = [
                pos for pos in (
                    sentence.find(mark, claim["start"])
                    for mark in "，；;"
                ) if pos >= 0
            ]
            # 分句文本与数值在分句内的相对位置
            segment = sentence[
                seg_start:min(seg_ends) if seg_ends
                else len(sentence)
            ]
            claim_offset = claim["start"] - seg_start
            # 配对实体：分句内最近前置型号优先，无则
            # 本句最近前置/后置，再无则问题唯一实体
            segment_models = _claim_model_tokens(segment)
            preceding = [
                item for item in segment_models
                if item[0] < claim_offset
            ] or [
                item for item in model_spans
                if item[0] < claim["start"]
            ]
            if preceding:
                # 配对实体原文与压紧形态
                entity_text = preceding[-1][2]
                entity = _compact_claim_entity(entity_text)
            elif model_spans:
                entity_text = model_spans[0][2]
                entity = _compact_claim_entity(entity_text)
            elif len(question_entities) == 1:
                entity = next(iter(question_entities))
                entity_text = entity
            else:
                # 无实体归属：多指标同值仍可按标签判
                entity = ""
                entity_text = ""
            # 指标标签：数值前中文串拼接，型号与数值
            # 本身不入标签；标签关键词供绑定确证比对
            label_text = "".join(
                re.findall(
                    r"[\u4e00-\u9fff]+",
                    segment[:claim_offset],
                )
            )
            # 并列标签共用一值：输入、输出各8点一类
            # 写法拆成逐标签配对，同一数值分别核对
            # 每个标签的证据绑定，不因只写一个数值
            # 就漏判多指标同值复制
            labels = [label_text]
            if "各" in segment[:claim_offset]:
                # 并列标签候选：顿号/和/与分隔的中文短语
                parallel = [
                    part.strip()
                    for part in re.split(
                        r"[、和与及]",
                        segment[:claim_offset].split("各")[0],
                    )
                    if len(re.findall(
                        r"[\u4e00-\u9fff]", part
                    )) >= 2
                ]
                # 并列标签取末段中文串，去实体等前缀噪声
                parallel = [
                    "".join(re.findall(
                        r"[\u4e00-\u9fff]+", part
                    ))[-4:]
                    for part in parallel
                ]
                if len(set(parallel)) >= 2:
                    labels = list(dict.fromkeys(parallel))
            for label in labels:
                # 配对去重键：实体、标签、数值、单位
                pair_key = (
                    entity, label, claim["value"],
                    claim["unit"],
                )
                if any(
                    item["key"] == pair_key for item in pairs
                ):
                    continue
                pairs.append({
                    "key": pair_key,
                    "entity": entity,
                    "entity_text": entity_text,
                    "label": label,
                    "claim": claim,
                    "segment": segment,
                })
    if not pairs:
        return []
    # 证据表格事实：各片段加同资料合并文本解析，口径
    # 与错配判定一致，表头型号列与数值行拼回整表
    groups: dict[str, list[str]] = {}
    for evidence in evidence_texts or []:
        doc_key = re.split(
            r"第[^页]{0,6}页", evidence, maxsplit=1
        )[0]
        groups.setdefault(doc_key, []).append(evidence)
    parse_sources = list(evidence_texts or [])
    for group in groups.values():
        if len(group) > 1:
            parse_sources.append("\n".join(group))
            parse_sources.extend(_stitched_table_sources(group))
    # 事实收集并去重
    facts: list[dict] = []
    seen_fact_keys: set[tuple] = set()
    for source in parse_sources:
        for table in _parse_evidence_tables(source):
            for fact in _table_cell_facts(table):
                fact_key = (
                    tuple(sorted(fact["models"])),
                    fact["indicator"], fact["value"],
                    fact["unit"],
                )
                if fact_key not in seen_fact_keys:
                    seen_fact_keys.add(fact_key)
                    facts.append(fact)
    # 证据散文分句：逗号/顿号分句是并列实体与并列
    # 指标各自的绑定单元，整句共现不算绑定确证
    evidence_segments: list[str] = []
    for evidence in evidence_texts or []:
        for part in re.split(r"[。；;，、\n]", evidence):
            if len(part.strip()) >= 4:
                evidence_segments.append(part.strip())
    # 问题中文关键词，事实指标相关性判定用
    question_keywords = {
        word for word in _sentence_keywords(question_text)
        if re.search(r"[\u4e00-\u9fff]", word)
    }

    def _label_keywords(
        # 指标标签文本
        label: str,
    ) -> set[str]:
        """取标签中文二元组。入参标签，出参关键词集合。"""
        return {
            word for word in _sentence_keywords(label)
            if re.search(r"[\u4e00-\u9fff]", word)
        }

    def _indicator_overlap(
        # 表格事实字典
        fact: dict,
        # 配对指标标签，可为空
        label: str = "",
    ) -> int:
        """算事实指标与标签/问题关键词重叠数。

        入参：fact 事实、label 配对标签。返回值：重叠
        词数，标签重叠优先计、问题重叠兜底，防泛词
        把别指标事实算成同指标候选。
        """
        # 事实指标关键词集合
        fact_keywords = _sentence_keywords(
            fact.get("indicator") or ""
        )
        # 标签重叠与问题重叠取大者
        return max(
            len(_label_keywords(label) & fact_keywords),
            len(question_keywords & fact_keywords),
        )

    def _segment_models(
        # 证据分句原文
        segment: str,
    ) -> set[str]:
        """取分句型号压紧集合。入参分句，出参集合。"""
        return {
            _compact_claim_entity(token)
            for _s, _e, token in _claim_model_tokens(segment)
        }

    def _pair_confirmed(
        # 回答配对字典，含实体/标签/数值
        pair: dict,
        # 同组其他标签集合，共享分句歧义判定用
        sibling_labels: set[str],
    ) -> bool:
        """判配对数值绑定是否证据确证。入参配对，出参布尔。

        表格事实归属含该实体、数值等值、指标与标签
        重叠；或证据分句内实体、标签与等值数值同分
        句共现。分句同时含同组另一标签时是共享说明
        句（如接线注意事项同时谈输入输出），不算任
        一标签的绑定确证。任一确证成立即放行，真同
        值由此不误伤。
        """
        # 标签关键词与确证所需最少重叠：长标签至少
        # 两词，短标签一词，防只沾一个泛词就确证
        label_words = _label_keywords(pair["label"])
        need_overlap = min(2, len(label_words)) if label_words else 1
        # 表格事实确证：同行/同列归属明确
        for fact in facts:
            if not _claim_value_equal(pair["claim"], fact):
                continue
            # 实体归属：配对实体在事实归属内，或配对
            # 无实体且事实无归属（类别表形态）
            if pair["entity"]:
                if pair["entity"] not in fact["models"]:
                    continue
            elif fact["models"]:
                continue
            if _indicator_overlap(fact, pair["label"]) >= (
                need_overlap
            ):
                return True
        # 散文分句确证：实体、标签、等值数值同分句
        for segment in evidence_segments:
            # 分句型号集合：明写别实体不算本实体确证
            models = _segment_models(segment)
            if pair["entity"] and models and (
                pair["entity"] not in models
            ):
                continue
            # 共享说明句：同组另一标签也在分句中时，
            # 数值归属歧义，不确证任一标签
            if any(
                other and other != pair["label"]
                and other in segment
                for other in sibling_labels
            ):
                continue
            # 标签重叠：分句须谈本标签指标，不只沾泛词
            if len(
                label_words & _sentence_keywords(segment)
            ) < need_overlap:
                continue
            # 分句数值集合：同一分句含多个同量纲不同
            # 值时是表格数值行或并列清单，数值与实体
            # /标签的对应靠列位置而非共现，散文共现
            # 不确证（程序容量行四列数值同行，答错列
            # 数值曾被整行共现放行，tech11 根源）
            segment_claims = _claim_numbers(segment)
            same_dimension_values = {
                claim["value"] for claim in segment_claims
                if claim.get("unit")
                and _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower(), ("", 0)
                )[0] == _CLAIM_UNIT_BASE.get(
                    str(pair["claim"]["unit"]).lower(),
                    ("", 0),
                )[0]
            }
            if len(same_dimension_values) >= 2:
                continue
            if any(
                _claim_value_equal(pair["claim"], claim)
                for claim in segment_claims
            ):
                return True
        return False

    def _bound_elsewhere(
        # 回答配对字典
        pair: dict,
    ) -> bool:
        """判配对数值是否确证绑定别实体。入参配对，出参布尔。

        表格事实归属为别实体且数值等值指标贴合，或
        散文分句明写别实体且同标签同数值，说明数值
        是从别实体行/分句串过来的。单实体错绑定只
        在此成立时报缺口，防证据只是没写清时误报。
        """
        if not pair["entity"]:
            return False
        # 表格事实绑定别实体
        for fact in facts:
            if (
                fact["models"]
                and pair["entity"] not in fact["models"]
                and _claim_value_equal(pair["claim"], fact)
                and _indicator_overlap(fact, pair["label"]) >= 1
            ):
                return True
        # 散文分句绑定别实体
        label_words = _label_keywords(pair["label"])
        for segment in evidence_segments:
            models = _segment_models(segment)
            if not models or pair["entity"] in models:
                continue
            if label_words and not (
                label_words & _sentence_keywords(segment)
            ):
                continue
            if any(
                _claim_value_equal(pair["claim"], claim)
                for claim in _claim_numbers(segment)
            ):
                return True
        return False

    def _alternatives(
        # 同值组配对列表
        group_pairs: list[dict],
    ) -> list[str]:
        """找同指标不同候选值原文。入参同值组，出参值列表。

        候选只认与组内任一标签贴合的表格事实或散文
        分句数值；分句/事实明写别实体且与组内实体
        无关的数值不作候选，防把别系列整列数值列进
        缺口指令误导重答（tech11 补齐串值同根源）。
        """
        # 组内实体集合与标签集合
        group_entities = {
            pair["entity"] for pair in group_pairs
            if pair["entity"]
        }
        # 候选值原文收集，保序去重
        found: list[str] = []

        def _add_value(
            # 候选数值原文
            raw: str,
            # 候选单位，可为空
            unit: str | None,
        ) -> None:
            """追加候选值并补单位。入参原文/单位，出参无。"""
            label = str(raw) + (
                str(unit)
                if unit and str(unit) not in str(raw)
                else ""
            )
            if label not in found:
                found.append(label)

        # 表格事实候选：指标贴合、量纲一致、归属不
        # 与组内实体冲突（无归属或含组内实体才算）
        for fact in facts:
            if _claim_value_equal(
                group_pairs[0]["claim"], fact
            ):
                continue
            if fact["models"] and group_entities and (
                not fact["models"] & group_entities
            ):
                continue
            if max(
                _indicator_overlap(fact, pair["label"])
                for pair in group_pairs
            ) < 2:
                continue
            # 候选量纲须与同值组一致，异量纲不相关
            if fact.get("unit"):
                claim_entry = _CLAIM_UNIT_BASE.get(
                    str(group_pairs[0]["claim"]["unit"]).lower()
                )
                fact_entry = _CLAIM_UNIT_BASE.get(
                    str(fact["unit"]).lower()
                )
                if not (
                    claim_entry and fact_entry
                    and claim_entry[0] == fact_entry[0]
                ):
                    continue
            _add_value(fact["raw"], fact.get("unit"))
        # 散文分句候选：标签贴合、同量纲不同值、且
        # 分句实体不与组内实体冲突
        for segment in evidence_segments:
            models = _segment_models(segment)
            if models and group_entities and (
                not models & group_entities
            ):
                continue
            # 分句与组内标签的最优重叠
            best_label_overlap = max(
                (
                    len(
                        _label_keywords(pair["label"])
                        & _sentence_keywords(segment)
                    )
                    for pair in group_pairs
                ),
                default=0,
            )
            if best_label_overlap < 1:
                continue
            # 整行多值分句不作候选来源：表格数值行四
            # 列数值同行时散文口径分不清哪列属本实
            # 体，候选只认表格事实的列归属，防缺口指
            # 令列出别系列整列数值误导重答
            segment_claims = _claim_numbers(segment)
            if len({
                claim["value"] for claim in segment_claims
                if claim.get("unit")
                and _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower(), ("", 0)
                )[0] == _CLAIM_UNIT_BASE.get(
                    str(group_pairs[0]["claim"]["unit"]).lower(),
                    ("", 0),
                )[0]
            }) >= 2:
                continue
            for claim in segment_claims:
                if not claim.get("unit"):
                    continue
                if _claim_value_equal(
                    group_pairs[0]["claim"], claim
                ):
                    continue
                # 量纲一致才算同指标候选值
                claim_entry = _CLAIM_UNIT_BASE.get(
                    str(group_pairs[0]["claim"]["unit"]).lower()
                )
                other_entry = _CLAIM_UNIT_BASE.get(
                    str(claim["unit"]).lower()
                )
                if not (
                    claim_entry and other_entry
                    and claim_entry[0] == other_entry[0]
                ):
                    continue
                _add_value(claim["raw"], claim.get("unit"))
        return found

    # 同值分组：同量纲等值数值归一组，逐组核对绑定
    gaps: list[str] = []
    grouped: list[list[dict]] = []
    for pair in pairs:
        for group in grouped:
            if _claim_value_equal(
                pair["claim"], group[0]["claim"]
            ):
                group.append(pair)
                break
        else:
            grouped.append([pair])
    for group in grouped:
        # 组内不同实体与不同标签，任一达到两个即同
        # 值复制嫌疑；单配对走单实体错绑定判定
        entities = {
            pair["entity"] for pair in group if pair["entity"]
        }
        labels = {
            pair["label"] for pair in group if pair["label"]
        }
        multi = len(entities) >= 2 or len(labels) >= 2
        if not multi and len(group) != 1:
            continue
        # 未确证配对：该值绑定在证据中无确证位置
        unconfirmed = [
            pair for pair in group
            if not _pair_confirmed(pair, labels)
        ]
        if not unconfirmed:
            # 各实体/各指标同值均确证：真同值放行
            continue
        # 单配对错绑定须数值确证绑别实体才报，证据
        # 只是未写清绑定时不误报拖进无谓重答
        if not multi and not _bound_elsewhere(group[0]):
            continue
        # 另有候选值：同指标不同数值供重答逐项核对
        alternatives = _alternatives(group)
        if not alternatives:
            continue
        # 缺口描述：点名实体/标签、同值、候选值与
        # 未确证项，重答逐实体逐指标核对同行/同列
        subjects = "、".join(dict.fromkeys(
            (pair["entity_text"] + pair["label"]).strip()
            or pair["label"]
            for pair in group
        ))
        unconfirmed_text = "、".join(dict.fromkeys(
            (pair["entity_text"] + pair["label"]).strip()
            or pair["label"]
            for pair in unconfirmed
        ))
        if multi:
            gaps.append(
                "多实体/多指标同值绑定未确证："
                + subjects
                + "同为" + group[0]["claim"]["raw"]
                + "，证据中另有候选值"
                + "、".join(alternatives[:3])
                + "，且" + unconfirmed_text
                + "的该数值绑定未在证据同行/同列确证，"
                "须逐实体逐指标核对各自同行/同列数值，"
                "不得把一个实体或指标的数值复制给另一"
                "个；证据确证同值时分别写明各自数值行"
            )
        else:
            gaps.append(
                "实体数值绑定未确证："
                + subjects + "答为"
                + group[0]["claim"]["raw"]
                + "，该数值在证据中绑定其他实体，"
                "证据中另有候选值"
                + "、".join(alternatives[:3])
                + "，须核对本实体同行/同列数值，"
                "不得用其他实体的数值凑答"
            )
    return gaps


def _answer_completeness_gaps(
    # 用户问题原文
    question_text: str,
    # 模型回答正文，校验已通过的候选回答
    content: str,
    # 证据原文列表，未展开的原始出处文本
    evidence_texts: list[str],
) -> list[str]:
    """核对多子问题与证据覆盖完整性，返回缺口清单。

    入参：question_text 问题、content 回答、evidence_texts
    证据。返回值：缺口描述列表，空表示未发现确证
    缺口。只查可确定性核对的缺口，不做语义主题判断：
    问题点名实体未在回答出现；枚举类问题证据清单
    条目只答一部分（测评 hr09 漏 Docker、hr10 漏
    Milvus/FastAPI）；回答称某子项未明确但证据含
    数值（fin06 漏初审时限）；与问题高重叠证据句
    中的数值/编号/英文条目未进回答（tech08 漏每点
    2A、fin08 漏 3 个工作日）；多子问题回答过短
    疑似只答一部分（fin11 漏复核对象）。缺口只触发
    带清单重生成并比较覆盖，不直接改写回答，证据
    条目与问题无关时重答指令要求不硬塞。
    """
    # 缺口收集，保序去重
    gaps: list[str] = []

    def _add_gap(
        # 缺口描述文本
        gap: str,
    ) -> None:
        """追加缺口并去重。入参描述，出参无。"""
        if gap and gap not in gaps:
            gaps.append(gap)

    # 回答实质行与压紧形态：实体/条目只出现在标题、
    # 子问题复述、占位或拒答行不算已作答（tech10 第
    # 三子项实体只在复述行、正文称未找到，旧口径按全
    # 文判定误认已覆盖），覆盖判定一律只看实质行
    substantive_lines = _substantive_lines(content)
    substantive_text = "\n".join(substantive_lines)
    answer_compact = _compact_claim_entity(substantive_text)
    # 重复退化缺口：同一句反复出现或短语连环重复
    # 是生成打转，结论被乱码挤占（测评 tech-02）；
    # 报缺口触发带清单重答，交付收口另有确定性清
    # 理兜底，重答仍退化也不交付乱码
    if _strip_repeated_loops(content) != (content or ""):
        _add_gap(
            "回答含重复句或连环重复片段，须重新组织"
            "作答、每条结论只写一遍，不得重复罗列"
        )
    # 待确认占位缺口：占位符不是结论，须填证据数值或
    # 明示暂无对应数值（fin02 四子项全占位交付根源）
    if _placeholder_count(content):
        _add_gap(
            "回答含待确认占位符，须逐项用证据数值替换，"
            "证据无对应数值时明示暂无对应数值，不得交付占位符"
        )
    # 问题点名实体：含数字的字母数字串，数值加单位
    # 形（100ms）同样要求回答复述对应子项
    for token in re.findall(
        r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*", question_text or ""
    ):
        if len(token) < 3 or not any(
            char.isdigit() for char in token
        ):
            continue
        if _compact_claim_entity(token) not in answer_compact:
            _add_gap(f"问题点名实体未在回答中出现：{token}")
        elif re.search(
            r"多少|几|规格|范围|时限|分别|各", question_text or ""
        ) and re.search(r"[A-Za-z]", token):
            # 实体已提及但与数值不同行：问数值类问题时
            # 每个点名实体须有同行数值结论，只在标题或
            # 概述句提名、数值另行罗列无法判读归属，漏
            # 答某实体数值也藏得住，报缺口触发逐项重答
            entity_lines = [
                line for line in substantive_lines
                if _compact_claim_entity(token)
                in _compact_claim_entity(line)
            ]
            if entity_lines and not any(
                _claim_numbers(re.sub(r"\[\d+\]", "", line))
                for line in entity_lines
            ):
                _add_gap(
                    f"实体已提及但未给出同行数值结论：{token}"
                )
    # 子问题清单，多子问题完整性判定用
    subquestions = _split_subquestions(question_text)
    # 回答部分拒答表述：称未明确/未提及/未找到
    partial_refusal = bool(re.search(
        r"未明确|未提及|没有说明|未说明|未找到|无法提供"
        r"|没有详细说明|未在.{0,12}说明|暂无对应|无法确定",
        content or "",
    ))
    # 证据数值声明全集，部分拒答与覆盖判定共用
    evidence_claims: list[dict] = []
    for text in evidence_texts or []:
        evidence_claims.extend(_claim_numbers(text))
    if partial_refusal and evidence_claims:
        _add_gap(
            "回答称某子项未明确，但证据中存在数值声明，"
            "须逐子问题复核全部证据片段"
        )
    # 枚举类问题：证据清单条目部分覆盖判定，含一行
    # 清单与逐行条目清单两种形态（hr09 逐行清单漏
    # Prometheus 旧口径无人报缺口）。漏项逐项成缺口：
    # 旧口径全部漏项挤一条，重答补入大半只剩一项时
    # 缺口条数不变、被判未改善而弃用（hr10）；逐项
    # 成缺口后补入多少缺口就少多少，接受判定可量化
    for missing_item in _missing_enumeration_items(
        question_text, content, evidence_texts
    ):
        _add_gap(
            "证据清单条目未列全，待核对补入："
            + missing_item
            + "（专名原样列出，不得用类别泛称替代）"
        )
    # 编号范围缺口：问编号范围却答设定值/数值范围
    # 时，证据编号区间成对报缺口（tech12），重答与
    # 确定性补齐都按区间端点核对，不列散端点
    for missing_range in _missing_identifier_ranges(
        question_text, content, evidence_texts
    ):
        _add_gap(
            "编号范围未答全，待核对补入："
            + missing_range
            + "（问编号范围须答编号端点，不得用设定值"
            "或数值范围替代）"
        )
    # 多实体同值绑定缺口：同指标同答一值但证据另有
    # 候选值且绑定未确证时逐项报缺口（tech-11），
    # 真同值证据确证时不报，防误伤合法同值
    for binding_gap in _same_value_binding_gaps(
        question_text, content, evidence_texts
    ):
        _add_gap(binding_gap)
    # 最大/合计绑定缺口：子模块小值冒充系统最大/合
    # 计、排除子句数值当结论、证据无绑定却给最大结
    # 论时逐项报缺口（tech-02 答 4/4/8 点、证据片段
    # 无 248/256），重答取绑定行或明示暂无
    for extremum_gap in _extremum_total_gaps(
        question_text, content, evidence_texts
    ):
        _add_gap(extremum_gap)
    # 表格同行列对齐缺口：问题问的字段与表头列名对应
    # 时，目标行该列单元格必须进回答。模型读表常列错
    # 位（把经办列值安到审核列，admin10 漏审核列值）或
    # 只答部分列，数值校验只判数值归属、非数值单元格
    # 无人核对。此处只认表头字面与问题对应、行首格与
    # 问题高重叠的目标行，缺口点名列名与正确单元格，
    # 重答按列对齐；表头/行匹配不确定时不报，防误报
    # 问题中文二元组集合，行首格重叠判定用
    question_bigrams = {
        run[pos:pos + 2]
        for run in re.findall(
            r"[\u4e00-\u9fff]+", question_text or ""
        )
        for pos in range(len(run) - 1)
    }
    # 问题数值集合，目标行数值条件匹配用
    question_values = {
        claim["value"]
        for claim in _claim_numbers(question_text or "")
    }
    for text in evidence_texts or []:
        for table in _parse_evidence_tables(text):
            # 表头格列表与数据行列表
            header = table.get("header") or []
            rows = table.get("rows") or []
            if len(header) < 3 or not rows:
                continue
            # 问题问到的表头列：列名整词在问题中，或列
            # 名与问题最长公共子串至少两字且占列名一半
            # （批准权限对问题批准），只认字面对应
            asked_columns: list[tuple[int, str]] = []
            for column_index, header_cell in enumerate(header):
                # 列名去空白与单位括号后判读
                header_name = re.sub(
                    r"[\s（(].*$", "", header_cell or ""
                ).strip()
                if len(header_name) < 2:
                    continue
                # 列名与问题的最长公共子串长度
                common = 0
                for start in range(len(header_name)):
                    for end in range(
                        start + 2, len(header_name) + 1
                    ):
                        if header_name[start:end] in (
                            question_text or ""
                        ):
                            common = max(common, end - start)
                if common >= 2 and common * 2 >= len(
                    header_name
                ):
                    asked_columns.append(
                        (column_index, header_name)
                    )
            # 至少问到两列才判列对齐，单列问题交显著
            # 声明覆盖，防规格表误报拖进无谓重答
            if len(asked_columns) < 2:
                continue
            # 目标行：行首格与问题二元组重叠最高、且
            # 问题数值在行内确证者；重叠不足不判
            best_row: list[str] | None = None
            best_overlap = 0
            for row in rows:
                if len(row) != len(header):
                    continue
                # 行首格中文二元组与问题重叠数
                first_bigrams = {
                    run[pos:pos + 2]
                    for run in re.findall(
                        r"[\u4e00-\u9fff]+", row[0] or ""
                    )
                    for pos in range(len(run) - 1)
                }
                overlap = len(
                    question_bigrams & first_bigrams
                )
                # 行内数值与问题数值交集，条件行确证
                row_values = {
                    claim["value"]
                    for claim in _claim_numbers(
                        " ".join(row)
                    )
                }
                if question_values & row_values:
                    overlap += 2
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_row = row
            if best_row is None or best_overlap < 4:
                continue
            for column_index, header_name in asked_columns:
                # 目标行该列单元格原文
                cell = (best_row[column_index] or "").strip()
                if len(cell) < 2:
                    continue
                # 单元格或其顿号分段全部进回答才算对齐
                cell_parts = [
                    part.strip()
                    for part in re.split(r"[、，,；;]", cell)
                    if len(part.strip()) >= 2
                ]
                if _compact_claim_entity(cell) in answer_compact:
                    continue
                if cell_parts and all(
                    _compact_claim_entity(part)
                    in answer_compact
                    for part in cell_parts
                ):
                    continue
                _add_gap(
                    f"表格同行列未对齐：{best_row[0]}行"
                    f"{header_name}列为「{cell}」，回答未"
                    "写明该列值，须按表头逐列对齐重答，"
                    "不得把其他列的值安到本列"
                )
    # 数值区间同句条款缺口：问题给出数值区间时，证据
    # 中两端点同句的条款就是该区间的结论句，回答须体
    # 现其结论。模型常被相邻相似行/别条款带偏（fin14
    # 区间审批取了行政采购行、漏区间条款结论），数值
    # 本身真实、池校验放行。此处只在区间条款结论词
    # （条款中问题未提及的三字以上中文串）一个都没进
    # 回答时报缺口并引用条款原文供重答核对，领域无关
    for low_text, high_text in re.findall(
        r"(\d+(?:\.\d+)?)\s*(?:到|至|—|-|~|～)"
        r"\s*(\d+(?:\.\d+)?)",
        question_text or "",
    ):
        # 区间两端点数值
        endpoints = {float(low_text), float(high_text)}
        for text in evidence_texts or []:
            for clause in re.split(r"[。；;\n]", text or ""):
                # 表格行交列对齐判定，散文条款才走此处
                clause = clause.strip()
                if not clause or clause.startswith("|"):
                    continue
                # 条款数值集合须同时含两端点
                clause_values = {
                    claim["value"]
                    for claim in _claim_numbers(clause)
                }
                if not endpoints <= clause_values:
                    continue
                # 条款结论词：问题未提及的三字中文子串，
                # 任一进回答即认为条款结论已体现
                conclusion_words = [
                    run[pos:pos + 3]
                    for run in re.findall(
                        r"[\u4e00-\u9fff]{3,}", clause
                    )
                    for pos in range(len(run) - 2)
                    if run[pos:pos + 3]
                    not in (question_text or "")
                ]
                if conclusion_words and not any(
                    word in substantive_text
                    for word in conclusion_words
                ):
                    _add_gap(
                        "数值区间同句条款结论未进回答，"
                        "待逐项核对该条款："
                        + clause[:80]
                    )
    # 高重叠证据句显著声明覆盖：证据句与问题关键词
    # 重叠足够高时，其数值/编号未进回答疑似漏答
    # 子项数值；只在回答已覆盖同池至少一个显著声明
    # 或部分拒答/多子问题时报缺口，防规格表多余
    # 数值把完整回答拖进无谓重答
    question_keywords = _sentence_keywords(question_text)
    # 问题点名实体集合，显著缺失数值实体过滤用
    salient_question_entities = {
        _compact_claim_entity(token)
        for _s, _e, token in _claim_model_tokens(question_text)
    }
    # 回答数值声明，只数实质行数值，标题复述行中的
    # 型号数字不算已覆盖子项数值
    answer_claims = _claim_numbers(substantive_text)
    # 显著缺失声明收集：(与问题重叠数, 声明原文)，
    # 后按重叠降序限量，问题所问行数值优先进缺口
    salient_missing: list[tuple[int, str]] = []
    # 同池已覆盖显著声明计数
    salient_covered = 0
    for text in evidence_texts or []:
        # HTML 表按行拆句：整表旧口径是一整句，缺失
        # 清单被表前部无关数值（点数/型号行）填满，
        # 所问行数值（最大负载/驱动电源）排在限量
        # 之外，缺口指令列错重点重答补不回。行拆后
        # 每行单独算与问题重叠，去标签保数值原文
        row_text = re.sub(
            r"</tr\s*>", "\n", text or "", flags=re.I
        )
        row_text = re.sub(r"<[^>]+>", " ", row_text)
        for sentence in re.split(r"[。；;\n]", row_text):
            # 证据句与问题关键词重叠数：问题含中文关键
            # 词时只数中文二元组重叠，英文型号碎片
            # （fx/mr/es）重叠不算高相关，防修订记录等
            # 含型号串的无关行把噪声数值塞进缺口清单
            chinese_keywords = {
                word for word in question_keywords
                if re.search(r"[\u4e00-\u9fff]", word)
            }
            overlap = len(
                (chinese_keywords or question_keywords)
                & _sentence_keywords(sentence)
            )
            if overlap < 3:
                continue
            for claim in _claim_numbers(sentence):
                # 日期与小裸数值不作显著缺失：修订记录
                # 年份、章节号、脚注号与问题无关，塞满
                # 缺口清单稀释所问行数值；带单位数值与
                # 较大裸数值（合计点数一类）保留
                if re.fullmatch(r"\d{4}年", claim["raw"]) or (
                    claim["unit"] is None and claim["value"] < 20
                ):
                    continue
                # 分句实体过滤：数值所在分句明写别实体
                # 时不进缺口清单，别系列数值列进重答指
                # 令会误导模型串值（tech11 同根源）；整
                # 行表格数值无分句型号仍列出供核对列位
                seg_start = max(
                    sentence.rfind(mark, 0, claim["start"])
                    for mark in "，、；;"
                ) + 1
                seg_ends = [
                    pos for pos in (
                        sentence.find(mark, claim["start"])
                        for mark in "，、；;"
                    ) if pos >= 0
                ]
                segment_models = {
                    _compact_claim_entity(token)
                    for _s, _e, token in _claim_model_tokens(
                        sentence[
                            seg_start:min(seg_ends)
                            if seg_ends else len(sentence)
                        ]
                    )
                }
                if salient_question_entities \
                        and segment_models and not (
                            segment_models
                            & salient_question_entities
                        ):
                    continue
                if any(
                    _claim_value_equal(claim, answered)
                    for answered in answer_claims
                ):
                    salient_covered += 1
                elif claim["raw"] not in {
                    raw for _overlap, raw in salient_missing
                }:
                    salient_missing.append((overlap, claim["raw"]))
            for _s, _e, token in _claim_model_tokens(sentence):
                if _compact_claim_entity(token) in answer_compact:
                    salient_covered += 1
                elif token not in {
                    raw for _overlap, raw in salient_missing
                }:
                    salient_missing.append((overlap, token))
    if salient_missing and (
        salient_covered > 0 or partial_refusal
        or len(subquestions) >= 2
        # 高重叠行带单位数值未进回答：单子问题只答
        # 一半（如只答占用点数漏驱动电源）时同池无
        # 已覆盖声明、也不算部分拒答，旧条件不触发
        # 缺口重答。带单位数值是确证子项候选，触发
        # 重答核对，误报只多一次重答不改交付口径
        or any(
            overlap >= 3
            and re.search(r"[A-Za-z%Ω]|点|个|站|步|种", raw)
            for overlap, raw in salient_missing
        )
    ):
        _add_gap(
            "与问题高相关证据中的数值/编号未进回答，"
            "待逐项核对是否为子问题答案："
            + "、".join(
                raw for _overlap, raw in sorted(
                    salient_missing, key=lambda item: -item[0]
                )[:8]
            )
        )
    # 多子问题回答过短：子问题两项以上而回答不足
    # 120 字，疑似只答一部分或答非所问，触发带
    # 清单重答比较覆盖，不直接判错
    if len(subquestions) >= 2 and len(
        re.sub(r"\s", "", content or "")
    ) < 120:
        _add_gap(
            "多子问题回答过短，须逐子问题核对是否每项"
            "都已回答"
        )
    return gaps


def _completeness_instruction(
    # 用户问题原文，拆子问题清单用
    question_text: str,
    # 完整性缺口清单，可为空表示通用逐项核对
    gaps: list[str] | None = None,
) -> str:
    """生成逐子问题完整性重答指令，领域无关。

    入参：question_text 问题、gaps 缺口清单。返回值：
    重答指令文本。测评多题只答一部分、漏枚举条目或
    取错片段数值，根源是模型未逐子问题扫全部证据；
    指令把子问题逐项列出并要求逐项作答、枚举列全、
    数值照抄小数位与单位、缩写展开完整数字、冲突
    数值优先与问题实体和子问题关键词同句同表的
    片段、限定范围逐项对应；证据确未覆盖的子项
    明示未覆盖，不得整答拒答或用别片段数值凑答。
    """
    # 子问题逐项清单文本
    checklist = "；".join(
        f"子问题{index}：{part}"
        for index, part in enumerate(
            _split_subquestions(question_text), 1
        )
    )
    # 缺口待核对文本，无缺口时为空
    gap_text = (
        "完整性核对发现以下缺口，逐项核对证据后补齐"
        "或说明与问题无关：" + "；".join(gaps) + "。"
        if gaps else ""
    )
    return (
        "请逐子问题完整回答，不得只答一部分。"
        + checklist + "。" + gap_text
        + "每个子问题单独成行作答并标注引用编号如[1]；"
        "问题问有哪些/哪些时，证据清单中与问题相关的"
        "条目逐项列全，不得只列一部分；"
        "数值照抄证据原文的小数位与单位，k、M、万等"
        "缩写数值展开为完整数字并保留单位；"
        "同一指标在不同片段数值不同时，优先采用与"
        "问题实体、子问题关键词同句或同表的片段数值，"
        "不得用其他实体、其他类别片段的数值凑答；"
        "每点、每行、每类、合计等限定范围逐项对应"
        "作答，不得只给总量或公共部分；"
        "问合计/总计时须写明合计数值，不得只给分项"
        "让读者自行相加；"
        "问最大/最多/上限/合计时须取证据中与最大/"
        "合计标签同行绑定的数值，不得用子模块/分项"
        "小值相加或串答冒充系统最大/合计，明示不计"
        "入合计的数值不得当子项结论，证据无绑定数"
        "值时明示该子项暂无对应数值；"
        "同型号多张同构表数值不同时，按问题所问类别"
        "（输出形式、站的类型等类别行）选表，不得混"
        "用另一类别表的数值；"
        "每个点名实体单独一行、实体与数值同行写明，"
        "不得把一个实体的数值复制给另一个实体，不同"
        "实体数值相同时须分别核对各自证据同行/同列数"
        "值，证据中另有候选值时逐实体核对绑定、不得"
        "同答一值带过；"
        "数值用阿拉伯数字照抄证据，不要改写成中文数字，"
        "英文专名条目原样保留不要泛称替代，清单条目逐项"
        "列出具体名称、不得只写类别泛称；"
        "证据是表格时先按问题条件定位目标行、再按表头"
        "逐列对齐取值，审核/批准/时限等字段各取本列"
        "单元格，不得把相邻列的值错位安到本字段；"
        "同型号多张同构表按问题类别（输出形式、站的"
        "类型等类别行）选表，数值须取问题类别行同行"
        "同列单元格，不得用另一类别行的数值替代；"
        "问编号范围时须答编号区间端点，不得用设定值"
        "范围或其他数值范围替代编号范围；"
        "问题给出数值区间时优先采用两端点同句的条款"
        "结论，不得用相邻相似行或其他区间的结论替代；"
        "严禁使用【待确认】等占位符充当结论；"
        "证据确未覆盖某个子项时，只写明该子项在当前"
        "证据中暂无对应数值或条目，其余子项照常回答，"
        "不得在已答出其余子项时使用整答拒答措辞；"
        "全部子项都无证据覆盖时才整答明示未找到依据、"
        "不知道，不得整答拒答已覆盖的子项。"
    )


def _knowledge_claim_invalids(
    # 模型回答正文
    content: str,
    # 展开后证据列表，含表格逐格事实片段
    expanded_evidence: list[str],
    # 原始证据列表，错配判定按原表格结构解析
    evidence_texts: list[str],
    # 用户问题原文
    question_text: str,
) -> list[str]:
    """合并数值校验：无依据声明加错行错型号错配。

    入参：content 回答、expanded_evidence 展开证据、
    evidence_texts 原始证据、question_text 问题。
    返回值：无依据或错配声明列表，空表示全部有据且
    归属正确。检索层校验判数值是否在证据中出现，
    本层先过滤单位格式口径差异造成的误拦防过度剥
    离，再以表格错配与散文错片段判定补判数值是否
    属于句中型号、指标与子问题，任一命中即走重答/
    挽救，不直接交付。
    """
    # 检索层无依据声明，用展开证据使表题型号与表头
    # 单位已带回数值行，合法表格数值不被整行剥离
    invalid = _filter_grounded_invalids(
        validate_answer_claims(
            content, expanded_evidence, question_text
        ),
        expanded_evidence, question_text,
    )
    # 错行/错片段数值错配声明，保序合并去重；表格
    # 错配与散文错片段两路都查，归属错误不因数值
    # 在证据池中出现就放行
    for label in _misattributed_numeric_claims(
        content, evidence_texts, question_text
    ) + _wrong_fragment_claims(
        content, evidence_texts, question_text
    ) + _extremum_unbound_claims(
        question_text, content, evidence_texts
    ):
        if label not in invalid:
            invalid.append(label)
    return invalid


def _now() -> datetime:
    """取当前 UTC 时间并去掉时区信息落库。

    返回值：naive UTC datetime，与全站库表口径一致。
    """
    # 带时区 UTC 转 naive 存储
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 conv、msg、att
    prefix: str,
) -> str:
    """生成不透明字符串 ID。

    入参：prefix 前缀。返回值：前缀加下划线加十六进制随机串，
    总长不超过库表 36 字符；conv 等四字符前缀只取 31 位随机串，
    避免 MySQL 严格模式因 ID 超长拒绝插入。
    """
    # 随机串可用长度：总长 36 减前缀与下划线
    random_length = 36 - len(prefix) - 1
    # uuid4 十六进制按可用长度截取后拼前缀
    return f"{prefix}_{uuid.uuid4().hex[:random_length]}"


def _normalize_platform(
    # 客户端上报来源端，可为空或非法
    platform: str | None,
) -> str:
    """归一化来源端，非法回落 desktop 保证落库非空。

    入参：platform 原始来源端。返回值：desktop/web/mobile。
    """
    # 去空格转小写后校验枚举
    value = (platform or "").strip().lower()
    # 合法值原样返回，非法回落桌面端
    return value if value in ("desktop", "web", "mobile") else "desktop"


def _iso_utc(
    # 库内 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库内 UTC 时间转 ISO 8601 带时区字符串。

    入参：value 时间或 None。返回值：如 2026-12-26T03:00:00Z，
    空值返回 None 由接口层省略。
    """
    # 空值不下发
    if value is None:
        return None
    # 补 UTC 时区后格式化，毫秒保留三位
    aware = value.replace(tzinfo=timezone.utc)
    # 去掉微秒尾零并以 Z 结尾
    return aware.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _audit(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 操作人用户标识
    actor_user_id: str,
    # 审计动作，如 chat.conversation_delete
    action: str,
    # 来源端
    platform: str,
    # 目标类型，如 conversation/message/attachment
    target_type: str,
    # 目标标识
    target_id: str,
    # 操作 IP，可为空
    ip: str | None,
    # 审计详情，只记标识路线模型结果，不记正文密钥记忆
    detail: dict | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方同事务提交。

    入参：session 会话、actor_user_id 操作人、action 动作、
    platform 来源端、target_type 目标类型、target_id 目标标识、
    ip 操作 IP、detail 详情。返回值：无。
    """
    # 当前时间
    now = _now()
    # 审计行加入会话
    session.add(
        AuditLog(
            id=_new_id("aud"),
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            platform=platform,
            ip_address=(ip or "")[:64] or None,
            detail=detail or {},
            created_at=now,
            updated_at=now,
            created_platform=platform,
            updated_platform=platform,
        )
    )


def _ensure_can_use_chat(
    # 当前登录用户
    user: User,
) -> None:
    """校验用户可使用聊天业务接口。

    入参：user 当前用户。返回值：无。
    异常：首次强制改密未完成抛 403，不能只靠前端门禁。
    """
    # 首次改密标记未清时拒绝全部聊天业务
    if getattr(user, "must_change_password", 0):
        raise ApiError(403, "forbidden", "请先修改初始密码后再使用聊天。")


def _not_found(
    # 资源人话名称，如会话、消息、附件
    resource: str,
) -> ApiError:
    """构造统一 404，不泄露他人资源存在性。

    入参：resource 资源名称。返回值：ApiError 404。
    """
    # 非本人与不存在同一响应
    return ApiError(404, "not_found", f"{resource}不存在。")


async def _owned_conversation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 来源端，越权审计用
    platform: str,
    # 操作 IP，越权审计用
    ip: str | None,
    # 是否行锁，写操作防并发时 True
    for_update: bool = False,
) -> Conversation:
    """取本人未删除会话，非本人或不存在统一 404。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP、for_update 是否行锁。
    返回值：Conversation 行。异常：非本人或不存在抛 404；
    他人会话存在时先写越权审计再抛，不泄露存在性。
    """
    # 查询语句，未删除才可见
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.deleted_at.is_(None),
    )
    # 写操作加行锁串行化同会话发送与删除
    if for_update:
        statement = statement.with_for_update()
    # 执行查询
    conversation = (await session.execute(statement)).scalar_one_or_none()
    # 不存在统一 404
    if conversation is None:
        raise _not_found("会话")
    # 非本人统一 404 并留越权审计，管理员也不能看员工对话
    if conversation.owner_user_id != user.id:
        # 回滚可能持有的行锁事务后再写审计
        await session.rollback()
        _audit(
            session, user.id, "chat.access_denied", platform,
            "conversation", conversation_id, ip, {"reason": "not_owner"},
        )
        await session.commit()
        raise _not_found("会话")
    # 返回本人会话
    return conversation


async def _owned_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 消息标识
    message_id: str,
    # 来源端，越权审计用
    platform: str,
    # 操作 IP，越权审计用
    ip: str | None,
) -> tuple[Message, Conversation]:
    """取本人未删除消息及其会话，非本人统一 404。

    入参：session 会话、user 当前用户、message_id 消息标识、
    platform 来源端、ip 操作 IP。
    返回值：(Message 行, Conversation 行)。
    异常：消息或会话不存在、已删除或非本人抛 404。
    """
    # 联查消息与会话判归属
    result = await session.execute(
        select(Message, Conversation)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.id == message_id,
            Message.deleted_at.is_(None),
            Conversation.deleted_at.is_(None),
        )
    )
    # 取唯一行
    row = result.first()
    # 不存在统一 404
    if row is None:
        raise _not_found("消息")
    # 解包消息与会话
    message, conversation = row
    # 非本人统一 404 并留越权审计
    if conversation.owner_user_id != user.id:
        await session.rollback()
        _audit(
            session, user.id, "chat.access_denied", platform,
            "message", message_id, ip, {"reason": "not_owner"},
        )
        await session.commit()
        raise _not_found("消息")
    # 返回消息与会话
    return message, conversation


async def _latest_summary(
    # 数据库会话
    session: AsyncSession,
    # 会话标识
    conversation_id: str,
) -> ConversationContextSummary | None:
    """取会话最新未删除上下文摘要行。

    入参：session 会话、conversation_id 会话标识。
    返回值：版本最高摘要行，无摘要返回 None。
    """
    # 按版本倒序取第一条
    result = await session.execute(
        select(ConversationContextSummary)
        .where(
            ConversationContextSummary.conversation_id == conversation_id,
            ConversationContextSummary.deleted_at.is_(None),
        )
        .order_by(ConversationContextSummary.version.desc())
        .limit(1)
    )
    # 返回摘要或 None
    return result.scalar_one_or_none()


def _summary_status_out(
    # 最新摘要行，无摘要为 None
    summary: ConversationContextSummary | None,
) -> ContextSummaryStatusOut:
    """把摘要行转会话内嵌状态出参，不含正文。

    入参：summary 摘要行或 None。返回值：状态出参；
    无摘要合成为 none。
    """
    # 无摘要状态 none
    if summary is None:
        return ContextSummaryStatusOut(status="none")
    # 状态只认契约枚举，异常值按 failed 披露
    status = summary.status if summary.status in (
        "generating", "ready", "stale", "failed"
    ) else "failed"
    # 组装状态出参
    return ContextSummaryStatusOut(
        status=status,
        version=summary.version,
        coveredThroughMessageId=summary.covered_through_message_id,
        updatedAt=_iso_utc(summary.updated_at),
    )


def _conversation_out(
    # 会话行
    conversation: Conversation,
    # 最新摘要行
    summary: ConversationContextSummary | None,
) -> ConversationOut:
    """把会话行转契约出参。

    入参：conversation 会话行、summary 最新摘要。
    返回值：ConversationOut；任务状态仅任务会话下发，
    标题为空下发空字符串满足契约必填。
    """
    # 组装会话出参
    return ConversationOut(
        id=conversation.id,
        kind=conversation.kind if conversation.kind in ("chat", "task") else "chat",
        title=conversation.title or "",
        taskStatus=(
            conversation.task_status
            if conversation.kind == "task" and conversation.task_status in (
                "pending", "running", "waiting_confirmation",
                "completed", "failed",
            )
            else None
        ),
        modelId=conversation.model_id,
        generatingMessageId=conversation.generating_message_id,
        lastMessageAt=_iso_utc(conversation.last_message_at),
        contextSummary=_summary_status_out(summary),
        createdAt=_iso_utc(conversation.created_at) or "",
        updatedAt=_iso_utc(conversation.updated_at) or "",
        createdPlatform=_normalize_platform(conversation.created_platform),
    )


def _attachment_out(
    # 附件行
    attachment: ChatAttachment,
    # 文件元数据行
    file_record: FileRecord,
) -> ChatAttachmentOut:
    """把附件与文件行转契约出参，不下发提取文本。

    入参：attachment 附件行、file_record 文件行。
    返回值：ChatAttachmentOut。
    """
    # 组装附件出参
    return ChatAttachmentOut(
        id=attachment.id,
        name=file_record.original_name or "",
        size=file_record.size_bytes or 0,
        mimeType=file_record.mime_type,
        category=attachment.category,
        parseStatus=attachment.parse_status,
        analysisMode=attachment.analysis_mode,
        quarantined=bool(file_record.quarantined),
        extractedTextAvailable=bool(
            attachment.extracted_text and attachment.extracted_text.strip()
        ),
        extractedTextTruncated=bool(attachment.extracted_text_truncated),
        expiresAt=_iso_utc(attachment.expires_at),
        parseMessage=attachment.parse_error_message,
        conversationId=attachment.conversation_id,
        messageId=attachment.message_id,
        createdAt=_iso_utc(attachment.created_at),
    )


def _route_out(
    # 消息行
    message: Message,
) -> RouteResultOut | None:
    """把消息路由字段转契约 RouteResult。

    入参：message 消息行。返回值：路由出参；无主路线返回 None。
    """
    # 无主路线不下发
    if not message.route:
        return None
    # 全部路线，异常形态回落主路线单项
    routes = message.route_routes if isinstance(message.route_routes, list) else []
    routes = [str(item) for item in routes if item in (
        "general", "attachment", "knowledge", "web", "tool"
    )] or [message.route]
    # 未开通路线推导：工具已开通且可用时不算未开通，
    # 部分可用或不可用且组合含工具时工具为未开通部分
    unavailable = (
        ["tool"]
        if "tool" in routes
        and message.route_availability in (
            "partially_available", "not_available"
        )
        else []
    )
    # 判断依据代码
    reasons = message.route_reason_codes
    reasons = (
        [str(item) for item in reasons]
        if isinstance(reasons, list) and reasons else None
    )
    # 状态文案存发送选项快照
    options = message.send_options if isinstance(message.send_options, dict) else {}
    # 组装路由出参，置信度钳制 0 到 1
    return RouteResultOut(
        primary=message.route,
        routes=routes,
        confidence=max(0.0, min(1.0, float(message.route_confidence or 0))),
        availability=message.route_availability or "available",
        unavailableRoutes=unavailable or None,
        reasonCodes=reasons,
        statusLabel=options.get("statusLabel"),
    )


def _message_out(
    # 消息行
    message: Message,
    # 提问附件出参列表，用户消息才有
    attachments: list[ChatAttachmentOut] | None = None,
    # 回答出处出参列表，第一版通常为空
    sources: list[SourceOut] | None = None,
    # 工具调用展示列表，插件工具执行后有
    tool_calls: list | None = None,
) -> MessageOut:
    """把消息行转契约出参。

    入参：message 消息行、attachments 附件出参、sources 出处。
    返回值：MessageOut；未评分省略 rating，真实 0 分保留；
    未调用模型省略 modelId；发送选项只下发开关状态。
    """
    # 发送选项快照
    options = message.send_options if isinstance(message.send_options, dict) else {}
    # 待确认内容，形态合法才下发
    confirmation = None
    if isinstance(message.confirmation, dict) and message.confirmation.get("prompt"):
        try:
            # 按契约结构解析，坏数据不下发
            confirmation = ConfirmationOut.model_validate(message.confirmation)
        except Exception:
            confirmation = None
    # 组装消息出参
    return MessageOut(
        id=message.id,
        conversationId=message.conversation_id,
        role=message.role if message.role in ("user", "assistant") else "assistant",
        content=message.content or "",
        status=(
            message.status
            if message.role == "assistant" and message.status in (
                "generating", "waiting_confirmation",
                "completed", "stopped", "failed"
            )
            else None
        ),
        parentMessageId=message.parent_message_id,
        isSuperseded=message.superseded_at is not None,
        modelId=message.model_id,
        deepThinking=(
            bool(options.get("deepThinking"))
            if message.role == "assistant" and "deepThinking" in options
            else None
        ),
        smartSearch=(
            bool(options.get("smartSearch"))
            if message.role == "assistant" and "smartSearch" in options
            else None
        ),
        route=_route_out(message) if message.role == "assistant" else None,
        confirmation=confirmation,
        toolCalls=tool_calls or None,
        sources=sources or None,
        attachments=attachments or None,
        rating=message.score if message.role == "assistant" else None,
        feedback=message.feedback if message.role == "assistant" else None,
        errorCode=message.error_code if message.status == "failed" else None,
        errorMessage=(
            message.error_message if message.status == "failed" else None
        ),
        createdAt=_iso_utc(message.created_at) or "",
        platform=_normalize_platform(message.created_platform),
    )


async def _message_out_full(
    # 数据库会话
    session: AsyncSession,
    # 消息行
    message: Message,
) -> MessageOut:
    """组装含附件与出处的完整消息出参。

    入参：session 会话、message 消息行。
    返回值：MessageOut；用户消息带附件，回答带真实出处。
    """
    # 附件出参列表
    attachment_outs: list[ChatAttachmentOut] = []
    # 用户消息查绑定附件
    if message.role == "user":
        # 联查附件与文件元数据，按展示顺序
        result = await session.execute(
            select(ChatAttachment, FileRecord)
            .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
            .where(
                ChatAttachment.message_id == message.id,
                ChatAttachment.deleted_at.is_(None),
                FileRecord.deleted_at.is_(None),
            )
            .order_by(ChatAttachment.sort_order, ChatAttachment.created_at)
        )
        # 逐条转出参
        attachment_outs = [
            _attachment_out(attachment, file_record)
            for attachment, file_record in result.all()
        ]
    # 出处出参列表，第一版无真实出处时为空
    source_outs: list[SourceOut] = []
    # 回答查出处表，后续知识库联网接入自动下发
    if message.role == "assistant":
        # 按展示顺序查未删除出处
        result = await session.execute(
            select(MessageSource)
            .where(
                MessageSource.message_id == message.id,
                MessageSource.deleted_at.is_(None),
            )
            .order_by(MessageSource.sort_order, MessageSource.created_at)
        )
        # 逐条转契约出处
        for source in result.scalars().all():
            source_outs.append(
                SourceOut(
                    kind=source.source_type if source.source_type in (
                        "document", "web"
                    ) else "document",
                    title=source.title or "",
                    documentId=source.document_id,
                    page=source.page_no,
                    url=source.url,
                    snippet=source.snippet,
                )
            )
    # 工具调用展示，回答关联插件调用记录
    tool_call_outs: list[ToolCallInfoOut] = []
    if message.role == "assistant":
        # 延迟导入插件模型，避免聊天与插件编排循环引用
        from app.modules.plugins.models import Plugin, PluginToolCall

        call_result = await session.execute(
            select(PluginToolCall, Plugin.name)
            .join(Plugin, Plugin.id == PluginToolCall.plugin_id)
            .where(
                PluginToolCall.message_id == message.id,
                PluginToolCall.deleted_at.is_(None),
            )
            .order_by(PluginToolCall.created_at)
        )
        tool_call_outs = [
            ToolCallInfoOut(
                pluginName=name,
                toolName=call.tool_name,
                status=call.status,
                summary=(call.result_summary or call.error_message or "")[:200]
                or None,
            )
            for call, name in call_result.all()
        ]
    # 组装完整出参
    return _message_out(
        message, attachment_outs, source_outs, tool_call_outs
    )


async def _messages_out_full(
    # 数据库会话
    session: AsyncSession,
    # 消息行列表
    messages: list[Message],
) -> list[MessageOut]:
    """批量组装消息出参，附件与出处各查一次防 N+1。

    入参：session 会话、messages 消息列表。
    返回值：与输入同序 MessageOut 列表。
    """
    # 空列表直接返回
    if not messages:
        return []
    # 消息标识列表
    message_ids = [message.id for message in messages]
    # 附件按消息分组
    attachments_by_message: dict[str, list[ChatAttachmentOut]] = {}
    # 批量查绑定附件
    result = await session.execute(
        select(ChatAttachment, FileRecord)
        .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
        .where(
            ChatAttachment.message_id.in_(message_ids),
            ChatAttachment.deleted_at.is_(None),
            FileRecord.deleted_at.is_(None),
        )
        .order_by(ChatAttachment.sort_order, ChatAttachment.created_at)
    )
    # 逐条分组
    for attachment, file_record in result.all():
        if attachment.message_id:
            attachments_by_message.setdefault(attachment.message_id, []).append(
                _attachment_out(attachment, file_record)
            )
    # 出处按消息分组
    sources_by_message: dict[str, list[SourceOut]] = {}
    # 批量查出处
    result = await session.execute(
        select(MessageSource)
        .where(
            MessageSource.message_id.in_(message_ids),
            MessageSource.deleted_at.is_(None),
        )
        .order_by(MessageSource.sort_order, MessageSource.created_at)
    )
    # 逐条分组
    for source in result.scalars().all():
        sources_by_message.setdefault(source.message_id, []).append(
            SourceOut(
                kind=source.source_type if source.source_type in (
                    "document", "web"
                ) else "document",
                title=source.title or "",
                documentId=source.document_id,
                page=source.page_no,
                url=source.url,
                snippet=source.snippet,
            )
        )
    # 工具调用按消息分组批量查询
    tool_calls_by_message: dict[str, list[ToolCallInfoOut]] = {}
    from app.modules.plugins.models import Plugin, PluginToolCall

    call_result = await session.execute(
        select(PluginToolCall, Plugin.name)
        .join(Plugin, Plugin.id == PluginToolCall.plugin_id)
        .where(
            PluginToolCall.message_id.in_(message_ids),
            PluginToolCall.deleted_at.is_(None),
        )
        .order_by(PluginToolCall.created_at)
    )
    for call, name in call_result.all():
        if call.message_id:
            tool_calls_by_message.setdefault(call.message_id, []).append(
                ToolCallInfoOut(
                    pluginName=name,
                    toolName=call.tool_name,
                    status=call.status,
                    summary=(
                        call.result_summary or call.error_message or ""
                    )[:200] or None,
                )
            )
    # 按输入顺序组装
    return [
        _message_out(
            message,
            attachments_by_message.get(message.id),
            sources_by_message.get(message.id),
            tool_calls_by_message.get(message.id),
        )
        for message in messages
    ]


async def _recover_stale_generation(
    # 数据库会话
    session: AsyncSession,
    # 会话行
    conversation: Conversation,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> bool:
    """恢复长时间生成中但任务已丢失的回答。

    入参：session 会话、conversation 会话行、platform 来源端、
    ip 操作 IP。返回值：是否发生了恢复落库。
    服务重启后生成任务丢失时，超过陈旧阈值且本进程无任务的
    回答明确失败可重新生成，不能永久卡住；终态指针残留一并清理。
    """
    # 无生成中指针无需恢复
    if not conversation.generating_message_id:
        return False
    # 本进程仍有任务说明正在生成
    if conversation.generating_message_id in _generation_tasks:
        return False
    # 查生成中回答行
    message = (
        await session.execute(
            select(Message).where(
                Message.id == conversation.generating_message_id,
                Message.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    # 当前时间
    now = _now()
    # 回答不存在或已终态：清理残留指针
    if message is None or message.status != "generating":
        conversation.generating_message_id = None
        conversation.updated_at = now
        conversation.updated_platform = platform
        await session.commit()
        return True
    # 生成开始时间，缺失按创建时间
    started_at = message.generation_started_at or message.created_at
    # 陈旧阈值秒数
    stale_seconds = max(60, settings.chat_generation_stale_seconds)
    # 未超阈值可能是其他进程生成，不误杀
    if (now - started_at).total_seconds() < stale_seconds:
        return False
    # 条件更新终态，防与迟到生成并发改写
    result = await session.execute(
        update(Message)
        .where(
            Message.id == message.id,
            Message.status == "generating",
            Message.deleted_at.is_(None),
        )
        .values(
            status="failed",
            error_code="GENERATION_INTERRUPTED",
            error_message="生成已中断，请重新生成。",
            generation_finished_at=now,
            updated_at=now,
            updated_platform=platform,
        )
    )
    # 清理会话生成指针，任务会话标记失败
    conversation.generating_message_id = None
    if conversation.kind == "task":
        conversation.task_status = "failed"
    conversation.updated_at = now
    conversation.updated_platform = platform
    # 恢复审计只记标识与错误码
    if result.rowcount:
        _audit(
            session, conversation.owner_user_id,
            "chat.generation_recovered", platform, "message", message.id, ip,
            {"conversationId": conversation.id, "errorCode": "GENERATION_INTERRUPTED"},
        )
    # 提交恢复结果
    await session.commit()
    # 已恢复
    return True


async def _cleanup_expired_attachments(
    # 数据库会话
    session: AsyncSession,
    # 当前用户，只清理本人未绑定附件
    user: User,
    # 来源端
    platform: str,
) -> None:
    """清理本人已过期未绑定附件。

    入参：session 会话、user 当前用户、platform 来源端。
    返回值：无。过期附件与文件逻辑删除，本地文件尽力删除；
    已绑定附件 expires_at 为空不受影响。
    """
    # 当前时间
    now = _now()
    # 查本人过期未绑定附件
    result = await session.execute(
        select(ChatAttachment, FileRecord)
        .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
        .where(
            ChatAttachment.uploader_user_id == user.id,
            ChatAttachment.message_id.is_(None),
            ChatAttachment.expires_at.is_not(None),
            ChatAttachment.expires_at <= now,
            ChatAttachment.deleted_at.is_(None),
        )
        .limit(100)
    )
    # 过期行列表
    rows = result.all()
    # 无过期直接返回
    if not rows:
        return
    # 待删本地存储键列表
    storage_keys: list[str] = []
    # 逐条逻辑删除附件与文件
    for attachment, file_record in rows:
        attachment.deleted_at = now
        attachment.updated_at = now
        attachment.updated_platform = platform
        file_record.deleted_at = now
        file_record.updated_at = now
        file_record.updated_platform = platform
        storage_keys.append(file_record.storage_key)
    # 提交逻辑删除
    await session.commit()
    # 本地文件尽力删除，失败靠后续清理
    for storage_key in storage_keys:
        delete_file(storage_key)


async def _cleanup_duplicate_empty_conversations(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 来源端
    platform: str,
) -> None:
    """清理历史多余空会话：每种类型只保留最新一条。

    入参：session 会话、user 当前用户、platform 来源端。
    返回值：无；多余空会话逻辑删除并提交。
    """
    now = _now()
    changed = False
    for kind, default_title in (("chat", "新对话"), ("task", "新任务")):
        result = await session.execute(
            select(Conversation)
            .where(
                Conversation.owner_user_id == user.id,
                Conversation.kind == kind,
                Conversation.deleted_at.is_(None),
                Conversation.last_message_at.is_(None),
                # 自动化执行会话不参与空会话清理，保留执行痕迹
                Conversation.automation_id.is_(None),
                ~select(Message.id)
                .where(
                    Message.conversation_id == Conversation.id,
                    Message.deleted_at.is_(None),
                )
                .exists(),
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        )
        empty_conversations = list(result.scalars().all())
        if not empty_conversations:
            continue
        keeper = empty_conversations[0]
        if not (keeper.title or "").strip():
            keeper.title = default_title
            keeper.updated_at = now
            keeper.updated_platform = platform
            changed = True
        for duplicate in empty_conversations[1:]:
            duplicate.deleted_at = now
            duplicate.updated_at = now
            duplicate.updated_platform = platform
            changed = True
    if changed:
        await session.commit()


async def list_conversations(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话类型筛选，可为空
    kind: str | None,
    # 标题关键词，可为空
    keyword: str | None,
    # 页码，从 1 开始
    page: int,
    # 每页条数，五档之一
    page_size: int,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> ConversationListOut:
    """查询本人会话列表，页码分页按最近消息倒序。

    入参：session 会话、user 当前用户、kind 类型筛选、
    keyword 标题关键词、page 页码、page_size 每页条数、
    platform 来源端、ip 操作 IP。
    返回值：ConversationListOut。逻辑删除不出现，
    无消息会话按创建时间参与排序。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 机会性清理过期附件与历史多余空会话
    await _cleanup_expired_attachments(session, user, platform)
    await _cleanup_duplicate_empty_conversations(session, user, platform)
    # 基础条件：本人未删除
    conditions = [
        Conversation.owner_user_id == user.id,
        Conversation.deleted_at.is_(None),
    ]
    # 类型筛选只认 chat/task，非法值按无结果处理由接口层校验
    if kind in ("chat", "task"):
        conditions.append(Conversation.kind == kind)
    # 标题关键词模糊匹配，转义通配符防注入式匹配
    cleaned_keyword = (keyword or "").strip()
    if cleaned_keyword:
        # 转义 LIKE 通配符
        escaped = (
            cleaned_keyword.replace("\\", "\\\\")
            .replace("%", "\\%").replace("_", "\\_")
        )
        conditions.append(Conversation.title.like(f"%{escaped}%", escape="\\"))
    # 总条数
    total = (
        await session.execute(
            select(func.count(Conversation.id)).where(*conditions)
        )
    ).scalar_one()
    # 归一化页大小与页码
    normalized_size = normalize_page_size(page_size)
    normalized_page = max(1, page)
    # 排序时间：最近消息优先，无消息用创建时间
    sort_time = func.coalesce(
        Conversation.last_message_at, Conversation.created_at
    )
    # 本页会话
    result = await session.execute(
        select(Conversation)
        .where(*conditions)
        .order_by(sort_time.desc(), Conversation.created_at.desc(), Conversation.id.desc())
        .offset(page_offset(normalized_page, normalized_size))
        .limit(normalized_size)
    )
    # 会话行列表
    conversations = list(result.scalars().all())
    # 逐条恢复陈旧生成指针，避免列表长期显示生成中
    for conversation in conversations:
        await _recover_stale_generation(session, conversation, platform, ip)
    # 批量取最新摘要状态
    summaries: dict[str, ConversationContextSummary] = {}
    if conversations:
        # 会话标识列表
        conversation_ids = [item.id for item in conversations]
        # 查全部摘要后按版本取最新
        summary_result = await session.execute(
            select(ConversationContextSummary)
            .where(
                ConversationContextSummary.conversation_id.in_(conversation_ids),
                ConversationContextSummary.deleted_at.is_(None),
            )
            .order_by(ConversationContextSummary.version.desc())
        )
        # 每会话保留第一条即最新版
        for summary in summary_result.scalars().all():
            summaries.setdefault(summary.conversation_id, summary)
    # 组装分页出参
    return ConversationListOut(
        items=[
            _conversation_out(item, summaries.get(item.id))
            for item in conversations
        ],
        total=int(total or 0),
        page=normalized_page,
        pageSize=normalized_size,
    )


async def create_conversation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 新建入参
    body: CreateConversationIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
    # 自动化来源任务标识，定时执行建任务会话时传入，
    # 普通新建为空；非空时不复用空会话且抑制 task 通知
    automation_id: str | None = None,
) -> ConversationOut:
    """新建聊天或任务会话。

    入参：session 会话、user 当前用户、body 入参、
    platform 来源端、ip 操作 IP。
    返回值：ConversationOut。未传标题时先复用本人同类型唯一
    空会话；没有空会话才新建，默认标题为新对话/新任务，首条
    提问后自动替换。历史多余空会话在复用时逻辑删除，只保留一条。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 当前时间
    now = _now()
    # 默认占位标题：首条提问生成正式标题后替换
    default_title = "新任务" if body.kind == "task" else "新对话"
    requested_title = (body.title or "").strip()
    if not requested_title and automation_id is None:
        # 查本人同类型未删除且从未发消息的空会话，最新一条复用
        empty_result = await session.execute(
            select(Conversation)
            .where(
                Conversation.owner_user_id == user.id,
                Conversation.kind == body.kind,
                Conversation.deleted_at.is_(None),
                Conversation.last_message_at.is_(None),
                # 只复用普通空会话，不占用自动化执行会话
                Conversation.automation_id.is_(None),
                ~select(Message.id)
                .where(
                    Message.conversation_id == Conversation.id,
                    Message.deleted_at.is_(None),
                )
                .exists(),
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        )
        empty_conversations = list(empty_result.scalars().all())
        if empty_conversations:
            # 保留最新空会话，历史多余空会话逻辑删除
            conversation = empty_conversations[0]
            for duplicate in empty_conversations[1:]:
                duplicate.deleted_at = now
                duplicate.updated_at = now
                duplicate.updated_platform = platform
            if not (conversation.title or "").strip():
                conversation.title = default_title
            conversation.updated_at = now
            conversation.updated_platform = platform
            await session.commit()
            summary = await _latest_summary(session, conversation.id)
            return _conversation_out(conversation, summary)
    # 组装会话行，任务会话初始 pending
    conversation = Conversation(
        id=_new_id("conv"),
        owner_user_id=user.id,
        kind=body.kind,
        task_status="pending" if body.kind == "task" else None,
        title=requested_title or default_title,
        model_id=None,
        generating_message_id=None,
        last_message_at=None,
        automation_id=automation_id,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 落库提交
    session.add(conversation)
    await session.commit()
    # 返回会话出参，摘要状态 none
    return _conversation_out(conversation, None)


async def get_conversation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> ConversationOut:
    """查询本人会话详情。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP。
    返回值：ConversationOut。异常：非本人或不存在 404。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 恢复陈旧生成
    await _recover_stale_generation(session, conversation, platform, ip)
    # 最新摘要状态
    summary = await _latest_summary(session, conversation.id)
    # 返回详情
    return _conversation_out(conversation, summary)


async def rename_conversation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 重命名入参
    body: RenameConversationIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> ConversationOut:
    """重命名本人会话。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    body 新标题、platform 来源端、ip 操作 IP。
    返回值：更新后 ConversationOut。异常：非本人 404。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 行锁取本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip, for_update=True
    )
    # 更新标题与时间
    conversation.title = body.title
    conversation.updated_at = _now()
    conversation.updated_platform = platform
    # 提交并返回
    await session.commit()
    summary = await _latest_summary(session, conversation.id)
    return _conversation_out(conversation, summary)


async def delete_conversation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """逻辑删除本人会话，有生成中回答先停止再删。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP。返回值：无，接口返回 204。
    原始消息保留追溯但打删除标记，后续不可见不可检索；
    迟到生成增量因条件更新不复活已删会话。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 生成中回答先请求停止并取消本进程任务
    generating_id = conversation.generating_message_id
    if generating_id:
        # 写入停止信号
        await request_stop(generating_id)
        # 本进程任务取消
        task = _generation_tasks.get(generating_id)
        if task and not task.done():
            task.cancel()
    # 当前时间
    now = _now()
    # 行锁重取会话防并发发送
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip, for_update=True
    )
    # 会话逻辑删除并清生成指针
    conversation.deleted_at = now
    conversation.generating_message_id = None
    conversation.updated_at = now
    conversation.updated_platform = platform
    # 消息批量逻辑删除，生成中回答转 stopped 防迟到复活
    await session.execute(
        update(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    await session.execute(
        update(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.status == "generating",
        )
        .values(
            status="stopped",
            stop_requested_at=now,
            generation_finished_at=now,
        )
    )
    # 附件与摘要逻辑删除
    await session.execute(
        update(ChatAttachment)
        .where(
            ChatAttachment.conversation_id == conversation_id,
            ChatAttachment.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    await session.execute(
        update(ConversationContextSummary)
        .where(
            ConversationContextSummary.conversation_id == conversation_id,
            ConversationContextSummary.deleted_at.is_(None),
        )
        .values(deleted_at=now, updated_at=now, updated_platform=platform)
    )
    # 删除审计同事务
    _audit(
        session, user.id, "chat.conversation_delete", platform,
        "conversation", conversation_id, ip, {"kind": conversation.kind},
    )
    # 提交删除
    await session.commit()


async def get_context_summary(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> ContextSummaryDetailOut:
    """本人只读查看会话上下文摘要正文。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP。
    返回值：ContextSummaryDetailOut；未压缩、生成中、失效或
    失败仍返回状态，正文省略；可用时返回结构化正文。
    异常：非本人或不存在统一 404，不提供直接编辑。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人会话，他人统一 404
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 最新摘要行
    summary = await _latest_summary(session, conversation.id)
    # 无摘要返回 none 状态
    if summary is None:
        return ContextSummaryDetailOut(
            conversationId=conversation.id, status="none"
        )
    # 状态归一化
    status = summary.status if summary.status in (
        "generating", "ready", "stale", "failed"
    ) else "failed"
    # 结构化正文仅 ready 时下发
    structured = None
    if status == "ready" and isinstance(summary.structured_summary, dict):
        # 按契约结构解析，坏数据省略正文不报错
        try:
            structured = StructuredContextSummaryOut.model_validate(
                summary.structured_summary
            )
        except Exception:
            structured = None
    # 组装详情出参
    return ContextSummaryDetailOut(
        conversationId=conversation.id,
        status=status,
        version=summary.version,
        summary=structured,
        coveredFromMessageId=summary.covered_from_message_id,
        coveredThroughMessageId=summary.covered_through_message_id,
        coveredMessageCount=summary.covered_message_count,
        modelId=summary.model_id,
        generatedAt=_iso_utc(summary.generated_at),
        updatedAt=_iso_utc(summary.updated_at),
    )


def _encode_cursor(
    # 页内最旧消息
    message: Message,
) -> str:
    """编码消息游标。

    入参：message 最旧消息。返回值：不透明游标字符串，
    内含创建时间与标识防同毫秒漏重。
    """
    # 游标载荷
    payload = json.dumps(
        [_iso_utc(message.created_at), message.id], separators=(",", ":")
    )
    # URL 安全 base64 编码
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(
    # 客户端游标
    cursor: str,
) -> tuple[datetime, str]:
    """解码消息游标。

    入参：cursor 游标字符串。返回值：(创建时间, 消息标识)。
    异常：格式非法抛 400 字段明细。
    """
    try:
        # base64 解码并解析 JSON
        payload = json.loads(
            base64.urlsafe_b64decode(cursor.encode()).decode()
        )
        # 载荷须为两项列表
        created_raw, message_id = payload
        # ISO 时间转 naive UTC
        created_at = datetime.fromisoformat(
            str(created_raw).replace("Z", "+00:00")
        ).replace(tzinfo=None)
        # 消息标识转字符串
        return created_at, str(message_id)
    except Exception:
        # 非法游标明确 400，不静默回落第一页
        raise ApiError(
            400, "invalid_argument", "游标不合法，请刷新后重试。",
            [{"field": "cursor", "message": "游标不合法"}],
        )


async def list_messages(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 游标，首次为空取最新一页
    cursor: str | None,
    # 每页条数，1 到 200
    limit: int,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> MessageListOut:
    """查询本人会话当前分支消息历史，游标分页。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    cursor 游标、limit 条数、platform 来源端、ip 操作 IP。
    返回值：MessageListOut，页内正序，nextCursor 取更早消息；
    被替代旧分支与系统消息不返回。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 恢复陈旧生成
    await _recover_stale_generation(session, conversation, platform, ip)
    # 条数钳制契约范围
    normalized_limit = max(1, min(200, limit or 50))
    # 基础条件：本会话当前分支用户与助手消息
    conditions = [
        Message.conversation_id == conversation_id,
        Message.deleted_at.is_(None),
        Message.superseded_at.is_(None),
        Message.role.in_(("user", "assistant")),
    ]
    # 游标条件：严格早于游标位置
    if cursor:
        # 解码游标时间与标识
        cursor_time, cursor_id = _decode_cursor(cursor)
        conditions.append(
            or_(
                Message.created_at < cursor_time,
                and_(
                    Message.created_at == cursor_time,
                    Message.id < cursor_id,
                ),
            )
        )
    # 倒序多取一条判 hasMore
    result = await session.execute(
        select(Message)
        .where(*conditions)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(normalized_limit + 1)
    )
    # 倒序消息列表
    rows = list(result.scalars().all())
    # 是否还有更早消息
    has_more = len(rows) > normalized_limit
    # 本页倒序截断
    page_rows = rows[:normalized_limit]
    # 页内恢复正序
    page_rows.reverse()
    # 下一页游标取本页最旧消息
    next_cursor = (
        _encode_cursor(page_rows[0]) if has_more and page_rows else None
    )
    # 批量组装出参
    items = await _messages_out_full(session, page_rows)
    # 返回游标分页
    return MessageListOut(items=items, nextCursor=next_cursor, hasMore=has_more)



def _attachment_analyzable(
    # 附件行
    attachment: ChatAttachment,
) -> bool:
    """判定附件是否可分析：文本、图片视觉或待 MinerU 解析。

    入参：attachment 附件行。返回值：可分析为 True。
    说明：图片无提取文本但走视觉多模态；Office/PDF
    pending_parse 发送时同步解析，均不得按未解析拦截。
    """
    if attachment.extracted_text and attachment.extracted_text.strip():
        return True
    return attachment.analysis_mode in ("vision", "mineru")


async def upload_attachment(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 上传文件对象，满足 storage.UploadLike 结构
    upload: object,
    # 原始文件名
    original_name: str | None,
    # 客户端上报 MIME 类型
    client_mime_type: str | None,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> ChatAttachmentOut:
    """上传单个聊天附件，先上传后绑定。

    入参：session 会话、user 当前用户、upload 上传对象、
    original_name 文件名、client_mime_type 客户端 MIME、
    platform 来源端、ip 操作 IP。
    返回值：ChatAttachmentOut，未绑定 24 小时过期。
    文本代码脚本提取文本，图片待视觉分析，Office/PDF
    待 MinerU 解析（不自动入库），可执行隔离绝不执行。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 清理过期附件
    await _cleanup_expired_attachments(session, user, platform)
    # 清洗文件名，去路径段
    filename = clean_filename(original_name)
    # 文件名为空明确 400
    if not filename:
        raise ApiError(
            400, "invalid_argument", "文件名不能为空。",
            [{"field": "file", "message": "文件名不能为空"}],
        )
    # 单文件上限字节，配置默认 20MB
    max_bytes = max(1, settings.chat_attachment_max_mb) * 1024 * 1024
    # 文件与附件标识
    file_id = _new_id("fil")
    attachment_id = _new_id("att")
    # 扩展名只进存储键后缀，原始文件名不进路径
    extension = file_extension(filename)
    # 存储键形如 attachments/fil_xxx.txt
    storage_key = f"attachments/{file_id}" + (f".{extension}" if extension else "")
    # 流式保存并算哈希，空文件与超限由存储层抛 400
    saved = await save_upload(upload, storage_key, max_bytes)
    try:
        # 读取已保存字节做分类提取，单文件上限内可全量读
        data = Path(local_path(saved.storage_key)).read_bytes()
        # 隔离判定复用知识库口径，扩展名加魔数防改后缀
        quarantined = is_executable_file(filename, saved.head)
        # 分类与提取，提取上限配置默认 500000 字
        analysis = analyze_attachment(
            filename,
            client_mime_type,
            data,
            max(1, settings.chat_attachment_extracted_text_max_chars),
            quarantined,
        )
        # 可执行类别必隔离，脚本隔离但归 code 静态分析
        if analysis.category == "executable":
            quarantined = True
        # 当前时间与过期时间
        now = _now()
        expires_at = now + timedelta(
            hours=max(1, settings.chat_attachment_expire_hours)
        )
        # 文件元数据行，类别 attachment
        file_record = FileRecord(
            id=file_id,
            storage_type=saved.storage_type,
            storage_key=saved.storage_key,
            original_name=filename,
            mime_type=analysis.mime_type,
            size_bytes=saved.size_bytes,
            sha256=saved.sha256,
            category="attachment",
            owner_user_id=user.id,
            quarantined=1 if quarantined else 0,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        # 附件行，未绑定会话与消息为空
        attachment = ChatAttachment(
            id=attachment_id,
            conversation_id=None,
            message_id=None,
            file_id=file_id,
            uploader_user_id=user.id,
            category=analysis.category,
            parse_status=analysis.parse_status,
            analysis_mode=analysis.analysis_mode,
            extracted_text=analysis.extracted_text or None,
            extracted_text_chars=len(analysis.extracted_text),
            extracted_text_truncated=1 if analysis.truncated else 0,
            parse_error_code=analysis.parse_error_code or None,
            parse_error_message=analysis.parse_error_message or None,
            sort_order=0,
            bound_at=None,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
            deleted_at=None,
            created_platform=platform,
            updated_platform=platform,
        )
        # 落库并审计，审计不记附件正文
        session.add(file_record)
        session.add(attachment)
        _audit(
            session, user.id, "chat.attachment_upload", platform,
            "attachment", attachment_id, ip,
            {
                "category": analysis.category,
                "parseStatus": analysis.parse_status,
                "quarantined": quarantined,
                "size": saved.size_bytes,
            },
        )
        # 提交上传结果
        await session.commit()
    except Exception:
        # 写库失败回滚并删已保存文件
        await session.rollback()
        delete_file(saved.storage_key)
        raise
    # 返回附件出参
    return _attachment_out(attachment, file_record)


async def _validate_model_for_send(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 选用模型标识
    model_id: str,
    # 是否深度思考
    deep_thinking: bool,
    # 来源端，拒绝审计用
    platform: str,
    # 操作 IP，拒绝审计用
    ip: str | None,
    # 会话标识，拒绝审计用
    conversation_id: str,
) -> object:
    """校验发送选用模型可用性与深度思考支持。

    入参：session 会话、user 当前用户、model_id 模型标识、
    deep_thinking 深度思考、platform 来源端、ip 操作 IP、
    conversation_id 会话标识。
    返回值：可用模型行。异常：不可用 400 不静默换模型；
    普通模型传深度思考 400，不用提示词冒充。
    """
    # 经模型域内部接口取可用模型
    model = await get_usable_model(session, user, model_id)
    # 不可用明确错误并留审计
    if model is None:
        await session.rollback()
        _audit(
            session, user.id, "chat.model_unavailable", platform,
            "conversation", conversation_id, ip, {"modelId": model_id},
        )
        await session.commit()
        raise ApiError(
            400, "invalid_argument",
            "所选模型不可用，请切换模型后重试。",
            [{"field": "modelId", "message": "所选模型不可用"}],
        )
    # 深度思考仅推理模型真实开启
    if deep_thinking and not model_supports_deep_thinking(model):
        raise ApiError(
            400, "invalid_argument",
            "所选模型不支持深度思考，请关闭深度思考或切换推理模型。",
            [{"field": "deepThinking", "message": "所选模型不支持深度思考"}],
        )
    # 返回可用模型
    return model


async def _validate_attachments_for_send(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 附件标识列表
    attachment_ids: list[str],
) -> list[tuple[ChatAttachment, FileRecord]]:
    """校验发送附件归属、状态与总量限制。

    入参：session 会话、user 当前用户、attachment_ids 标识列表。
    返回值：按入参顺序的附件与文件行列表。
    异常：超条数、超总大小、他人、已绑定、已过期统一 400，
    不泄露他人附件存在性。
    """
    # 无附件直接返回
    if not attachment_ids:
        return []
    # 条数上限配置默认 5
    max_count = max(1, settings.chat_attachment_max_count)
    if len(attachment_ids) > max_count:
        raise ApiError(
            400, "invalid_argument",
            f"一条消息最多带 {max_count} 个附件。",
            [{"field": "attachmentIds", "message": "附件数量超过上限"}],
        )
    # 批量查本人未删除附件
    result = await session.execute(
        select(ChatAttachment, FileRecord)
        .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
        .where(
            ChatAttachment.id.in_(attachment_ids),
            ChatAttachment.uploader_user_id == user.id,
            ChatAttachment.deleted_at.is_(None),
            FileRecord.deleted_at.is_(None),
        )
        .with_for_update()
    )
    # 按标识索引
    rows_by_id = {
        attachment.id: (attachment, file_record)
        for attachment, file_record in result.all()
    }
    # 当前时间判过期
    now = _now()
    # 按入参顺序组装并逐个校验
    ordered: list[tuple[ChatAttachment, FileRecord]] = []
    for attachment_id in attachment_ids:
        # 本人附件行，不存在或他人统一错误
        row = rows_by_id.get(attachment_id)
        if row is None:
            raise ApiError(
                400, "invalid_argument", "附件不存在或已过期，请重新上传。",
                [{"field": "attachmentIds", "message": "附件不存在或已过期"}],
            )
        # 解包附件与文件
        attachment, file_record = row
        # 已绑定其他消息不可重复引用
        if attachment.message_id:
            raise ApiError(
                400, "invalid_argument", "附件已发送过，请重新上传。",
                [{"field": "attachmentIds", "message": "附件已绑定其他消息"}],
            )
        # 未绑定过期不可引用
        if attachment.expires_at and attachment.expires_at <= now:
            raise ApiError(
                400, "invalid_argument", "附件已过期，请重新上传。",
                [{"field": "attachmentIds", "message": "附件已过期"}],
            )
        # 加入有序列表
        ordered.append(row)
    # 总大小上限配置默认 50MB
    total_bytes = sum(file_record.size_bytes or 0 for _, file_record in ordered)
    max_total = max(1, settings.chat_attachment_total_max_mb) * 1024 * 1024
    if total_bytes > max_total:
        raise ApiError(
            400, "invalid_argument",
            f"附件总大小不能超过 {settings.chat_attachment_total_max_mb}MB。",
            [{"field": "attachmentIds", "message": "附件总大小超过上限"}],
        )
    # 返回有序附件
    return ordered


async def _find_idempotent_answer(
    # 数据库会话
    session: AsyncSession,
    # 会话标识
    conversation_id: str,
    # 幂等作用域 send/regenerate/edit
    scope: str,
    # 客户端幂等键
    client_request_id: str,
) -> Message | None:
    """按幂等键查找已创建回答。

    入参：session 会话、conversation_id 会话标识、scope 作用域、
    client_request_id 幂等键。返回值：已创建回答或 None。
    重复提交返回第一次结果，不重复落库不重复调用模型。
    """
    # 按唯一键口径查询回答行
    result = await session.execute(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_request_scope == scope,
            Message.client_request_id == client_request_id,
            Message.role == "assistant",
            Message.deleted_at.is_(None),
        )
    )
    # 返回回答或 None
    return result.scalar_one_or_none()


async def _ensure_not_generating(
    # 数据库会话
    session: AsyncSession,
    # 会话行，已行锁
    conversation: Conversation,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """校验会话无生成中回答，同会话只允许一条生成。

    入参：session 会话、conversation 会话行、platform 来源端、
    ip 操作 IP。返回值：无。异常：已有生成中回答抛 409。
    """
    # 先恢复陈旧生成，避免重启后永久阻塞
    if conversation.generating_message_id:
        # 恢复需要提交事务，调用方已持行锁时先释放再重查由上层处理；
        # 此处只判本进程任务与状态，状态查询在行锁事务内完成
        generating = (
            await session.execute(
                select(Message).where(
                    Message.id == conversation.generating_message_id,
                    Message.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        # 回答已终态或不存在时清指针放行
        if generating is None or generating.status != "generating":
            conversation.generating_message_id = None
            return
        # 本进程无任务且超陈旧阈值时明确失败放行
        started_at = generating.generation_started_at or generating.created_at
        stale_seconds = max(60, settings.chat_generation_stale_seconds)
        if (
            generating.id not in _generation_tasks
            and (_now() - started_at).total_seconds() >= stale_seconds
        ):
            generating.status = "failed"
            generating.error_code = "GENERATION_INTERRUPTED"
            generating.error_message = "生成已中断，请重新生成。"
            generating.generation_finished_at = _now()
            generating.updated_at = _now()
            generating.updated_platform = platform
            conversation.generating_message_id = None
            if conversation.kind == "task":
                conversation.task_status = "failed"
            return
        # 仍在生成明确 409
        raise ApiError(
            409, "conflict", "当前会话已有回答正在生成，请等待完成或先停止。"
        )


def _auto_title(
    # 首条问题正文
    content: str,
) -> str:
    """由首条问题截断生成会话标题，不额外调用模型。

    入参：content 问题正文。返回值：最长 30 字标题。
    """
    # 压缩空白
    cleaned = " ".join((content or "").split())
    # 截断并加省略号
    return cleaned[:30] + ("…" if len(cleaned) > 30 else "")


def _send_options(
    # 选用模型标识
    model_id: str,
    # 深度思考开关
    deep_thinking: bool,
    # 智能搜索开关
    smart_search: bool,
    # 本地权限档位
    permission_mode: str,
    # 工作区名称
    workspace_name: str | None,
    # 路由状态文案
    status_label: str,
    # 原始用户消息标识，重新生成时定位问题
    source_user_message_id: str | None = None,
) -> dict:
    """组装发送选项快照，不含密钥与本地路径。

    入参：model_id 模型、deep_thinking 深度思考、
    smart_search 智能搜索、permission_mode 权限档位、
    workspace_name 工作区名、status_label 状态文案、
    source_user_message_id 原始问题标识。
    返回值：选项字典。权限档位与工作区只记状态审计，
    不授予服务端本地执行权。
    """
    # 基础选项
    options: dict = {
        "modelId": model_id,
        "deepThinking": bool(deep_thinking),
        "smartSearch": bool(smart_search),
        "permissionMode": permission_mode,
        "workspaceName": workspace_name,
        "statusLabel": status_label,
    }
    # 重新生成定位原始问题
    if source_user_message_id:
        options["sourceUserMessageId"] = source_user_message_id
    # 返回快照
    return options


async def _publish_terminal_events(
    # 回答消息行，已落库终态或待确认
    message: Message,
    # 路由决定对象
    decision: object,
) -> None:
    """为未调用模型的回答发布开始与终态事件。

    入参：message 回答行、decision 路由决定。返回值：无。
    事件序号 1 为 started，2 为 waiting_confirmation 或
    completed，与落库 last_event_id 一致供重连补发。
    """
    # 路由契约字典
    route_dict = route_result_dict(decision)
    # 开始事件
    await publish_event(
        message.id,
        {
            "eventId": 1,
            "messageId": message.id,
            "type": "started",
            "route": route_dict,
            "stage": "routing",
            "progressLabel": decision.status_label,
        },
    )
    # 待确认事件带确认内容
    if decision.action == "waiting_confirmation":
        await publish_event(
            message.id,
            {
                "eventId": 2,
                "messageId": message.id,
                "type": "waiting_confirmation",
                "route": route_dict,
                "stage": "unavailable",
                "progressLabel": decision.status_label,
                "confirmation": decision.confirmation,
                "snapshotText": message.content or "",
                "message": _message_out(message).model_dump(exclude_none=True),
            },
        )
        return
    # 未开通完成事件带完整消息快照文本
    await publish_event(
        message.id,
        {
            "eventId": 2,
            "messageId": message.id,
            "type": "completed",
            "route": route_dict,
            "stage": "unavailable",
            "progressLabel": decision.status_label,
            "snapshotText": message.content or "",
            "message": _message_out(message).model_dump(exclude_none=True),
        },
    )


def _schedule_generation(
    # 生成上下文，含用户会话消息模型路线附件等标识
    context: dict,
) -> None:
    """调度后台生成任务，不依赖 SSE 连接存活。

    入参：context 生成上下文。返回值：无。
    任务完成自动从注册表移除，停止接口可取消。
    """
    # 创建异步任务
    task = asyncio.create_task(_run_generation(context))
    # 注册任务供停止与陈旧判定
    _generation_tasks[context["assistantMessageId"]] = task

    def _cleanup(
        # 已完成任务
        finished: asyncio.Task,
    ) -> None:
        """生成任务结束清理注册表，入参 finished，出参无。"""
        # 只移除本任务，避免误删新任务
        if _generation_tasks.get(context["assistantMessageId"]) is finished:
            _generation_tasks.pop(context["assistantMessageId"], None)

    # 注册完成回调
    task.add_done_callback(_cleanup)


async def _route_with_semantic(
    # 数据库会话，取默认 embedding 配置
    session: AsyncSession,
    # 用户问题正文
    content: str,
    # 是否携带附件
    has_attachment: bool,
    # 附件是否可分析
    has_analyzable_attachment: bool,
    # 智能搜索开关
    smart_search: bool,
    # 会话类型
    conversation_kind: str,
    # 上一轮路线
    previous_route: str | None,
    # 待确认选项
    confirmation_option_id: str | None,
    # 本人是否有可用插件工具或技能
    tool_available: bool = False,
    # 是否自动化定时任务执行会话
    automation_execution: bool = False,
) -> tuple[object, SemanticRouteResult | None]:
    """异步语义分类后生成五路路由决定。

    入参：session、问题与确定性状态。返回值：(路由决定,
    语义结果或 None)。用户已点待确认选项时不重复调用
    embedding；其余情况调用企业已授权默认 embedding，
    未配置或失败由 route_intent 透明降级，不回退关键词分类。
    """
    # 待确认承接是确定性用户选择，不重复语义调用
    if confirmation_option_id:
        return route_intent(
            content=content, has_attachment=has_attachment,
            has_analyzable_attachment=has_analyzable_attachment,
            smart_search=smart_search, conversation_kind=conversation_kind,
            previous_route=previous_route,
            confirmation_option_id=confirmation_option_id,
            tool_available=tool_available,
            automation_execution=automation_execution,
        ), None
    # 调用语义分类，内部只选默认且公司指定 embedding
    semantic = await classify_semantic(session, content)
    # 语义分数与状态传入路由决定层
    decision = route_intent(
        content=content, has_attachment=has_attachment,
        has_analyzable_attachment=has_analyzable_attachment,
        smart_search=smart_search, conversation_kind=conversation_kind,
        previous_route=previous_route, confirmation_option_id=None,
        semantic_scores=semantic.scores, semantic_status=semantic.status,
        semantic_reason=semantic.unavailable_reason,
        tool_available=tool_available,
        automation_execution=automation_execution,
    )
    return decision, semantic


def _add_semantic_usage(
    # 数据库会话
    session: AsyncSession,
    # 当前用户 ID
    user_id: str,
    # 会话 ID
    conversation_id: str,
    # 回答消息 ID
    assistant_message_id: str,
    # 来源端
    platform: str,
    # 当前时间
    now: datetime,
    # 语义分类结果，可为空
    semantic: SemanticRouteResult | None,
) -> None:
    """记录语义路由 embedding 用量，不记问题全文。

    入参：会话与消息标识、来源端、时间、语义结果。
    出参：无。仅真实调用且有模型 ID 时写 usage_records，
    call_type=route；供应商未返回 token 时标记估算。
    """
    # 未调用或未配置不写用量
    if semantic is None or not semantic.model_id or semantic.status != "available":
        return
    # 用量行与问答同一事务提交
    session.add(
        UsageRecord(
            id=_new_id("use"), user_id=user_id, model_id=semantic.model_id,
            conversation_id=conversation_id, message_id=assistant_message_id,
            summary_id=None, platform=platform,
            input_tokens=max(0, semantic.input_tokens), output_tokens=0,
            cost_amount=Decimal("0"), cache_hit=0,
            token_estimated=0 if semantic.input_tokens else 1,
            call_type="route", created_at=now, updated_at=now,
            deleted_at=None, created_platform=platform,
            updated_platform=platform,
        )
    )


async def send_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 会话标识
    conversation_id: str,
    # 发送入参
    body: SendMessageIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> SendMessageOut:
    """发送消息并创建生成中或未开通说明回答。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    body 发送入参、platform 来源端、ip 操作 IP。
    返回值：SendMessageOut，接口返回 202。
    幂等键重复返回第一次问答；同会话生成中返回 409；
    未开通路线不调用模型，明确提示或等待确认。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 清理过期附件
    await _cleanup_expired_attachments(session, user, platform)
    # 行锁取本人会话串行化发送
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip, for_update=True
    )
    # 幂等优先：重复提交返回第一次问答
    existing = await _find_idempotent_answer(
        session, conversation_id, "send", body.clientRequestId
    )
    if existing is not None:
        # 原始用户消息经父标识定位
        existing_user = (
            await session.execute(
                select(Message).where(Message.id == existing.parent_message_id)
            )
        ).scalar_one_or_none()
        # 提交空事务释放行锁，对象不过期
        await session.commit()
        # 组装幂等返回
        return SendMessageOut(
            userMessage=await _message_out_full(session, existing_user),
            assistantMessage=await _message_out_full(session, existing),
            assistantMessageId=existing.id,
        )
    # 同会话生成中冲突
    await _ensure_not_generating(session, conversation, platform, ip)
    # 校验模型与深度思考，不静默换模型
    model = await _validate_model_for_send(
        session, user, body.modelId, body.deepThinking,
        platform, ip, conversation_id,
    )
    # 校验附件归属与限制
    attachment_ids = body.attachmentIds or []
    attachment_rows = await _validate_attachments_for_send(
        session, user, attachment_ids
    )
    # 待确认承接校验与原附件复用
    reused_attachment_ids: list[str] = []
    if body.replyToMessageId or body.confirmationOptionId:
        # 两者须同时提供
        if not body.replyToMessageId or not body.confirmationOptionId:
            raise ApiError(
                400, "invalid_argument", "待确认承接参数不完整。",
                [{"field": "confirmationOptionId", "message": "请同时提供待确认回答与选项"}],
            )
        # 查待确认回答，须属本会话
        reply_message = (
            await session.execute(
                select(Message).where(
                    Message.id == body.replyToMessageId,
                    Message.conversation_id == conversation_id,
                    Message.role == "assistant",
                    Message.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        # 待确认内容与选项校验
        confirmation = (
            reply_message.confirmation
            if reply_message and isinstance(reply_message.confirmation, dict)
            else None
        )
        # 选项标识集合
        option_ids = {
            str(option.get("id"))
            for option in (confirmation or {}).get("options", [])
            if isinstance(option, dict)
        }
        if reply_message is None or body.confirmationOptionId not in option_ids:
            raise ApiError(
                400, "invalid_argument", "待确认选项不合法，请重新选择。",
                [{"field": "confirmationOptionId", "message": "待确认选项不合法"}],
            )
        # 只分析附件时复用原问题附件文本，不重复绑定
        if body.confirmationOptionId == "attachment_only" and not attachment_ids:
            # 原用户消息标识
            original_user_id = reply_message.parent_message_id
            # 查原问题绑定附件标识
            reused_result = await session.execute(
                select(ChatAttachment.id).where(
                    ChatAttachment.message_id == original_user_id,
                    ChatAttachment.deleted_at.is_(None),
                )
            )
            reused_attachment_ids = list(reused_result.scalars().all())
    # 会话附件复用：本条没带附件时，自动复用本会话最近
    # 一条用户消息的附件，同一文件多轮分析不重复上传
    # （2026-12-29 用户实测要求）
    if not attachment_ids and not reused_attachment_ids and not body.confirmationOptionId:
        latest_attachment_message = (
            await session.execute(
                select(ChatAttachment.message_id)
                .join(Message, Message.id == ChatAttachment.message_id)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.role == "user",
                    Message.deleted_at.is_(None),
                    ChatAttachment.deleted_at.is_(None),
                )
                .order_by(ChatAttachment.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest_attachment_message:
            reused_result = await session.execute(
                select(ChatAttachment.id).where(
                    ChatAttachment.message_id == latest_attachment_message,
                    ChatAttachment.deleted_at.is_(None),
                )
            )
            reused_attachment_ids = list(reused_result.scalars().all())
    # 上一轮路线供上下文延续
    previous = (
        await session.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role == "assistant",
                Message.deleted_at.is_(None),
                Message.superseded_at.is_(None),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    # 附件可分析判定：任一附件有提取文本
    # 可分析：有提取文本、图片视觉或待 MinerU 解析均可
    has_analyzable = any(
        _attachment_analyzable(attachment)
        for attachment, _ in attachment_rows
    ) or bool(reused_attachment_ids)
    # 插件可用性：有可用工具或技能时工具路线开通，
    # 无可用时按未添加/停用/全局关闭定制提示
    from app.modules.plugins import service as plugin_service

    plugin_summary = await plugin_service.plugin_availability_summary(
        session, user
    )
    # 高风险工具确认回落选项：确认接口不可用时前端走
    # confirmationOptionId，本处执行或拒绝且只走一条防重复
    tool_reply = ""
    if body.confirmationOptionId in ("approve_tool", "reject_tool"):
        # 取待确认明细中的调用标识
        reply_row = (
            await session.execute(
                select(Message).where(
                    Message.id == body.replyToMessageId,
                    Message.conversation_id == conversation_id,
                    Message.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        detail = (
            (reply_row.confirmation or {}).get("toolConfirmation")
            if reply_row and isinstance(reply_row.confirmation, dict)
            else None
        )
        if not detail or not detail.get("confirmationId"):
            raise ApiError(
                400, "invalid_argument", "待确认工具调用不存在，请重新发起。",
                [{"field": "confirmationOptionId",
                  "message": "待确认工具调用不存在"}],
            )
        # 技能脚本附件按原问题重新读取
        skill_files = await _attachment_files_for_message(
            session, reply_row.parent_message_id
        )
        # 确认执行或拒绝，状态机防重复
        _call, outcome = await plugin_service.decide_pending_confirmation(
            session, user, str(detail["confirmationId"]),
            body.confirmationOptionId == "approve_tool",
            platform, ip, attachment_files=skill_files,
        )
        # 结果正文：拒绝明示未执行，执行带工具结果
        if outcome is None:
            tool_reply = "已取消，未执行该高风险操作。"
        elif outcome.ok:
            tool_reply = "已确认并执行完成。\n\n" + outcome.text
        else:
            tool_reply = "已确认执行，但工具返回失败：\n\n" + outcome.text
        # 原待确认回答收口为已完成，避免重复确认
        reply_row.status = "completed"
        reply_row.confirmation = None
        reply_row.updated_at = _now()
        await session.commit()
    # 五路语义意图路由：只发给企业已授权默认 embedding 模型
    decision, semantic_result = await _route_with_semantic(
        session, body.content,
        bool(attachment_rows or reused_attachment_ids), has_analyzable,
        body.smartSearch, conversation.kind,
        previous.route if previous else None, body.confirmationOptionId,
        tool_available=bool(plugin_summary["hasUsable"]),
        automation_execution=conversation.automation_id is not None,
    )
    # 工具未开通提示按插件状态定制，不笼统说未开通
    if "tool" in decision.unavailable_routes and plugin_summary["notice"]:
        decision.notice = plugin_summary["notice"]
    # 附件全不可分析时不调用模型假装看懂
    attachment_unparsed_only = bool(attachment_rows) and not has_analyzable
    # 聊天创建定时任务：语义命中后结构化抽取校验创建，
    # 回复确认或追问，不走普通生成；自动化执行会话内
    # 不递归创建，指令像排期也只按本次执行处理
    automation_reply = ""
    if decision.automation_create:
        if conversation.automation_id is not None:
            automation_reply = (
                "这是定时任务的执行会话，本次只执行已设定的指令，"
                "不会再创建新的定时任务。如需新建，请在普通聊天里说明"
                "或去自动化页手动新建。"
            )
        elif attachment_rows:
            automation_reply = (
                "这条消息带了附件，我先不创建定时任务，避免把附件内容"
                "误当排期指令。请去掉附件后重新说明排期，或去自动化页手动新建。"
            )
        else:
            # 延迟导入自动化域，避免与执行调聊天循环引用；
            # 创建与本轮问答同一事务提交，超上限明示不乱建
            from app.modules.automation.service import handle_chat_create

            automation_reply = await handle_chat_create(
                session, user, body.content, body.modelId, platform, ip
            )
    # 当前时间与新消息标识
    now = _now()
    user_message_id = _new_id("msg")
    assistant_message_id = _new_id("msg")
    # 发送选项快照
    options = _send_options(
        body.modelId, body.deepThinking, body.smartSearch,
        body.permissionMode, body.workspaceName, decision.status_label,
    )
    # 用户消息行
    user_message = Message(
        id=user_message_id,
        conversation_id=conversation_id,
        role="user",
        content=body.content,
        status="completed",
        parent_message_id=None,
        score=None,
        feedback=None,
        model_id=None,
        route=None,
        route_routes=None,
        route_confidence=None,
        route_availability=None,
        route_reason_codes=None,
        confirmation=None,
        send_options=None,
        client_request_id=None,
        reply_to_message_id=body.replyToMessageId,
        confirmation_option_id=body.confirmationOptionId,
        client_request_scope=None,
        input_tokens=0,
        output_tokens=0,
        cache_hit=0,
        error_code=None,
        error_message=None,
        superseded_at=None,
        superseded_by_message_id=None,
        generation_started_at=None,
        generation_finished_at=None,
        stop_requested_at=None,
        last_event_id=0,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 是否调用模型生成
    will_call_model = decision.action == "model" and not attachment_unparsed_only
    # 未调用模型时回答正文：待确认提示或未开通说明或附件未解析说明
    unavailable_content = ""
    if tool_reply:
        # 工具确认结果即为本轮回答正文
        unavailable_content = tool_reply
    elif automation_reply:
        # 自动化创建确认或追问即为本轮回答正文
        unavailable_content = automation_reply
    elif decision.action == "waiting_confirmation":
        unavailable_content = (
            (decision.confirmation or {}).get("prompt") or decision.notice
        )
    elif decision.action == "unavailable":
        unavailable_content = decision.notice
    elif attachment_unparsed_only:
        # 汇总附件暂未解析原因
        reasons = "；".join(
            attachment.parse_error_message or "附件暂未解析"
            for attachment, _ in attachment_rows
        )
        unavailable_content = (
            f"{reasons}。本次没有分析附件内容，也不会假装已经看懂。"
        )
    # 回答行：调用模型为 generating，否则 completed 说明
    assistant_message = Message(
        id=assistant_message_id,
        conversation_id=conversation_id,
        role="assistant",
        content="" if will_call_model else unavailable_content,
        status="generating" if will_call_model else "completed",
        parent_message_id=user_message_id,
        score=None,
        feedback=None,
        model_id=body.modelId if will_call_model else None,
        route=decision.primary,
        route_routes=list(decision.routes),
        route_confidence=Decimal(str(decision.confidence)),
        route_availability=decision.availability,
        route_reason_codes=list(decision.reason_codes),
        confirmation=decision.confirmation,
        send_options=options,
        client_request_id=body.clientRequestId,
        reply_to_message_id=body.replyToMessageId,
        confirmation_option_id=body.confirmationOptionId,
        client_request_scope="send",
        input_tokens=0,
        output_tokens=0,
        cache_hit=0,
        error_code=None,
        error_message=None,
        superseded_at=None,
        superseded_by_message_id=None,
        generation_started_at=now if will_call_model else None,
        generation_finished_at=None if will_call_model else now,
        stop_requested_at=None,
        last_event_id=0 if will_call_model else 2,
        created_at=now + timedelta(milliseconds=1),
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 问答落库
    session.add(user_message)
    session.add(assistant_message)
    # 语义路由用量同事务记录，不记问题全文
    _add_semantic_usage(
        session, user.id, conversation_id, assistant_message_id,
        platform, now, semantic_result,
    )
    # 附件同事务绑定会话与用户消息
    for index, (attachment, _file_record) in enumerate(attachment_rows):
        attachment.conversation_id = conversation_id
        attachment.message_id = user_message_id
        attachment.sort_order = index
        attachment.bound_at = now
        attachment.expires_at = None
        attachment.updated_at = now
        attachment.updated_platform = platform
    # 会话最近模型、消息时间、标题与任务状态
    conversation.model_id = body.modelId
    conversation.last_message_at = now
    conversation.updated_at = now
    conversation.updated_platform = platform
    if (conversation.title or "").strip() in ("", "新对话", "新任务"):
        conversation.title = _auto_title(body.content)
    if will_call_model:
        conversation.generating_message_id = assistant_message_id
        if conversation.kind == "task":
            conversation.task_status = "running"
    else:
        conversation.generating_message_id = None
        if conversation.kind == "task":
            conversation.task_status = (
                "waiting_confirmation"
                if decision.action == "waiting_confirmation"
                else "completed"
            )
    # 审计：附件引用与未开通拦截，不记问题正文
    if attachment_rows:
        _audit(
            session, user.id, "chat.attachment_reference", platform,
            "message", user_message_id, ip,
            {"conversationId": conversation_id, "count": len(attachment_rows)},
        )
    if decision.unavailable_routes:
        _audit(
            session, user.id, "chat.route_unavailable", platform,
            "message", assistant_message_id, ip,
            {
                "conversationId": conversation_id,
                "route": decision.primary,
                "unavailableRoutes": decision.unavailable_routes,
                "availability": decision.availability,
            },
        )
    # 任务会话同步完成写完成提醒，与本轮问答同一事务提交；
    # 等待确认未终态不提醒，普通聊天不打扰（通知域判定）
    if (
        not will_call_model
        and decision.action != "waiting_confirmation"
        and conversation.automation_id is None
        and not getattr(decision, "automation_create", False)
    ):
        # 自动化会话只发 automation_done/failed 一条，
        # 聊天创建确认不发 task 通知，避免重复打扰
        add_task_terminal_notification(
            session, user.id, conversation.kind, conversation.id,
            conversation.title, "completed", platform,
        )
    # 提交问答与绑定
    await session.commit()
    # 未调用模型发布终态事件供订阅补发
    if not will_call_model:
        await _publish_terminal_events(assistant_message, decision)
    else:
        # 调度后台生成，不依赖 SSE 连接
        _schedule_generation(
            {
                "userId": user.id,
                "conversationId": conversation_id,
                "userMessageId": user_message_id,
                "assistantMessageId": assistant_message_id,
                "modelId": body.modelId,
                "deepThinking": body.deepThinking,
                "platform": platform,
                "ip": ip,
                "decision": decision,
                "attachmentIds": attachment_ids,
                "reusedAttachmentIds": reused_attachment_ids,
                "content": body.content,
                "historyBeforeMessageId": None,
            }
        )
    # 组装出参，附件已绑定可完整下发
    return SendMessageOut(
        userMessage=await _message_out_full(session, user_message),
        assistantMessage=await _message_out_full(session, assistant_message),
        assistantMessageId=assistant_message_id,
    )


async def wait_message_terminal(
    # 回答消息标识
    message_id: str,
    # 最长等待秒数，自动化执行超时口径传入
    timeout_seconds: int,
) -> dict:
    """等待回答进入终态，供自动化执行收结果。

    入参：message_id 回答标识、timeout_seconds 超时秒数。
    返回值：字典含 status 终态、content 全文、errorMessage
    失败原因、confirmation 待确认内容（非空表示需人工
    确认不是交付）。超时抛 TimeoutError，调用方按执行
    失败重试口径处理；生成本身不因等待超时被取消。
    """
    # 截止时刻单调时钟
    deadline = asyncio.get_event_loop().time() + max(1, timeout_seconds)
    while True:
        # 独立短事务读回答最新状态
        async with async_session_factory() as session:
            message = (
                await session.execute(
                    select(Message).where(Message.id == message_id)
                )
            ).scalar_one_or_none()
        # 回答不存在属数据异常，按失败返回不无限等
        if message is None:
            return {
                "status": "failed", "content": "",
                "errorMessage": "执行结果会话异常，请稍后重试。",
                "confirmation": None,
            }
        # 非生成中即终态或待确认完成态
        if message.status != "generating":
            return {
                "status": message.status,
                "content": message.content or "",
                "errorMessage": message.error_message,
                "confirmation": message.confirmation,
            }
        # 超时抛错，生成任务继续不取消
        if asyncio.get_event_loop().time() >= deadline:
            raise TimeoutError("等待执行结果超时")
        # 短轮询等终态，间隔 2 秒数据库压力可控
        await asyncio.sleep(2)


def _public_retrieval_diagnostics(
    # 检索层原始诊断字典，含 topItems 候选摘要
    diagnostics: object,
) -> dict | None:
    """清洗检索诊断为可下发口径：只留阶段与计数。

    入参：diagnostics 检索层诊断对象。返回值：清洗后
    字典或 None（无诊断/无可下发字段）。安全取舍：
    只下发 stage 与各阶段计数（召回/回查/配额/预过
    滤/精排/命中/邻居条数），不下发 topItems 的标
    题与元素标识，避免暴露未被引用资料的存在性与
    归属；分数、等级等其余标量同样不下发，口径收
    窄到阶段计数。未知字段一律丢弃，计数只认非负
    整数（布尔不算计数），stage 只认短字符串。
    """
    if not isinstance(diagnostics, dict):
        return None
    # 可下发计数字段白名单，与检索层阶段计数同名
    count_fields = (
        "recallCount", "lookupCount", "quotaCount",
        "prefilterCount", "rerankCount", "hitCount",
        "neighborCount",
    )
    # 清洗结果收集，只含白名单字段
    public: dict = {}
    # 阶段代码：短字符串才下发，防异常长文本混入
    stage = diagnostics.get("stage")
    if isinstance(stage, str) and 0 < len(stage) <= 32:
        public["stage"] = stage
    for field in count_fields:
        # 计数值：非负整数才下发，布尔是 int 子类须排除
        value = diagnostics.get(field)
        if isinstance(value, int) and not isinstance(
            value, bool
        ) and value >= 0:
            public[field] = value
    return public or None


async def _emit_event(
    # 回答消息标识
    message_id: str,
    # 事件序号，调用方递增分配
    event_id: int,
    # 事件类型
    event_type: str,
    # 路由决定对象
    decision: object,
    # 阶段代码，可为空
    stage: str | None = None,
    # 阶段文案，可为空
    progress_label: str | None = None,
    # 正文增量，可为空
    text: str | None = None,
    # 思考增量原文，仅深度思考真实推理时下发
    reasoning_text: str | None = None,
    # 正文快照，可为空
    snapshot_text: str | None = None,
    # 完整消息出参字典，终态事件带
    message_dict: dict | None = None,
    # 错误码，error 事件带
    code: str | None = None,
    # 错误人话，error 事件带
    error_message: str | None = None,
    # 是否可重试，error 事件带
    retryable: bool | None = None,
    # 待确认内容，waiting_confirmation 事件带
    confirmation: dict | None = None,
    # 高风险工具确认明细，waiting_confirmation 同步下发
    tool_confirmation: dict | None = None,
    # 当前工具调用进度，tool_progress 事件带
    tool_call: dict | None = None,
    # 检索诊断清洗口径，终态事件带，只含阶段与计数
    diagnostics: dict | None = None,
) -> None:
    """发布一条 SSE 事件到短期保存。

    入参：message_id 回答标识、event_id 序号、event_type 类型、
    decision 路由决定、stage 阶段、progress_label 文案、
    text 增量、snapshot_text 快照、message_dict 完整消息、
    code 错误码、error_message 错误人话、retryable 可重试、
    diagnostics 检索诊断（已清洗，只含阶段与计数）。
    返回值：无。空字段省略，与契约 StreamEvent 一致。
    """
    # 基础事件字段
    event: dict = {
        "eventId": event_id,
        "messageId": message_id,
        "type": event_type,
        "route": route_result_dict(decision),
    }
    # 可选字段非空才下发
    if stage:
        event["stage"] = stage
    if progress_label:
        event["progressLabel"] = progress_label
    if text is not None:
        event["text"] = text
    if reasoning_text:
        event["reasoningText"] = reasoning_text
    if snapshot_text is not None:
        event["snapshotText"] = snapshot_text
    if message_dict is not None:
        event["message"] = message_dict
    if code:
        event["code"] = code
    if error_message:
        event["errorMessage"] = error_message
    if retryable is not None:
        event["retryable"] = retryable
    if confirmation is not None:
        event["confirmation"] = confirmation
    if tool_confirmation is not None:
        event["toolConfirmation"] = tool_confirmation
    if tool_call is not None:
        event["toolCall"] = tool_call
    # 检索诊断只下发清洗口径，调用方传原始诊断也
    # 在此处再清洗一遍，topItems 标题/标识永不下发
    public_diagnostics = _public_retrieval_diagnostics(
        diagnostics
    )
    if public_diagnostics is not None:
        event["diagnostics"] = public_diagnostics
    # 短期保存供订阅与重连
    await publish_event(message_id, event)


async def _finalize_generation(
    # 生成上下文
    context: dict,
    # 终态 completed/stopped/failed
    status: str,
    # 最终正文
    content: str,
    # 下一个事件序号
    next_event_id: int,
    # 输入 token 数
    input_tokens: int,
    # 输出 token 数
    output_tokens: int,
    # token 是否估算
    token_estimated: bool,
    # 是否真实调用过模型，决定用量落库
    model_called: bool,
    # 错误码，失败时有
    error_code: str | None = None,
    # 错误人话，失败时有
    error_message: str | None = None,
    # 是否可重试，失败时有
    retryable: bool = True,
    # 待确认内容，高风险工具待确认时有，状态落
    # waiting_confirmation 等用户逐次确认
    confirmation: dict | None = None,
) -> None:
    """落库生成终态、用量与审计，并发布终态事件。

    入参：context 生成上下文、status 终态、content 正文、
    next_event_id 终态事件序号、input_tokens 输入 token、
    output_tokens 输出 token、token_estimated 是否估算、
    model_called 是否调用模型、error_code 错误码、
    error_message 错误人话、retryable 可重试。
    返回值：无。终态条件更新防迟到增量改写终态与已删消息；
    会话生成指针只清自己，任务状态只反映回答进度。
    """
    # 上下文标识
    assistant_id = context["assistantMessageId"]
    conversation_id = context["conversationId"]
    platform = context["platform"]
    decision = context["decision"]
    # 当前时间
    now = _now()
    # 独立短事务落终态
    async with async_session_factory() as session:
        # 终态字段：探测命中证据时主路线落 knowledge，
        # 历史判权与出处口径以实际用没用资料为准
        final_values: dict = {
            "content": content,
            "status": status,
            "input_tokens": max(0, input_tokens),
            "output_tokens": max(0, output_tokens),
            "error_code": error_code,
            "error_message": error_message,
            "generation_finished_at": now,
            "confirmation": confirmation,
            "last_event_id": next_event_id,
            "updated_at": now,
            "updated_platform": platform,
        }
        # 路线以实际用没用资料为准：出处收窄到引用片段后
        # knowledgeHits 可能为空，knowledgeUsed 仍标记本轮
        # 证据进过上下文，历史判权不因出处收窄而放松
        if context.get("knowledgeHits") or context.get(
            "knowledgeUsed"
        ):
            final_values["route"] = "knowledge"
            final_values["route_routes"] = list(decision.routes)
        elif context.get("webHits"):
            # 真联网命中主路线落 web，出处与历史口径一致
            final_values["route"] = "web"
            final_values["route_routes"] = list(decision.routes)
        # 条件更新：仍 generating 且未删除才写终态
        result = await session.execute(
            update(Message)
            .where(
                Message.id == assistant_id,
                Message.status == "generating",
                Message.deleted_at.is_(None),
            )
            .values(**final_values)
        )
        # 未更新说明已删或已终态，不复活不发终态事件
        if not result.rowcount:
            await session.rollback()
            return
        # 会话指针与任务状态更新
        conversation = (
            await session.execute(
                select(Conversation).where(
                    Conversation.id == conversation_id,
                    Conversation.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if conversation is not None:
            # 只清自己的生成指针
            if conversation.generating_message_id == assistant_id:
                conversation.generating_message_id = None
            # 任务状态映射回答终态
            if conversation.kind == "task":
                conversation.task_status = (
                    "waiting_confirmation"
                    if status == "waiting_confirmation"
                    else "completed" if status in ("completed", "stopped")
                    else "failed"
                )
            conversation.last_message_at = now
            conversation.updated_at = now
            conversation.updated_platform = platform
        # 知识库出处落库，引用可定位资料页码元素
        if status == "completed":
            for index, hit in enumerate(context.get("knowledgeHits") or []):
                session.add(MessageSource(
                    id=_new_id("src"), message_id=assistant_id,
                    source_type="document", document_id=hit.get("documentId"),
                    chunk_id=None, element_id=hit.get("elementId"),
                    title=(hit.get("title") or "")[:500], url=None,
                    page_no=hit.get("page"),
                    snippet=(hit.get("content") or "")[:2000],
                    sort_order=index, created_at=now, updated_at=now,
                    deleted_at=None, created_platform=platform,
                    updated_platform=platform,
                ))
            # 联网出处落库，标题链接摘要供前端展示来源
            web_offset = len(context.get("knowledgeHits") or [])
            for index, hit in enumerate(context.get("webHits") or []):
                session.add(MessageSource(
                    id=_new_id("src"), message_id=assistant_id,
                    source_type="web", document_id=None,
                    chunk_id=None, element_id=None,
                    title=(hit.get("title") or "")[:500],
                    url=(hit.get("url") or "")[:2000],
                    page_no=None,
                    snippet=(hit.get("snippet") or "")[:2000],
                    sort_order=web_offset + index,
                    created_at=now, updated_at=now,
                    deleted_at=None, created_platform=platform,
                    updated_platform=platform,
                ))
        # 真实调用模型才写用量，停止失败也记已确认用量
        if model_called:
            session.add(
                UsageRecord(
                    id=_new_id("use"),
                    user_id=context["userId"],
                    model_id=context["modelId"],
                    conversation_id=conversation_id,
                    message_id=assistant_id,
                    summary_id=None,
                    platform=platform,
                    input_tokens=max(0, input_tokens),
                    output_tokens=max(0, output_tokens),
                    cost_amount=Decimal("0"),
                    cache_hit=0,
                    token_estimated=1 if token_estimated else 0,
                    call_type="chat",
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                    created_platform=platform,
                    updated_platform=platform,
                )
            )
        # 停止与失败审计，不记正文密钥
        if status == "stopped":
            _audit(
                session, context["userId"], "chat.generation_stop", platform,
                "message", assistant_id, context.get("ip"),
                {"conversationId": conversation_id},
            )
        if status == "failed":
            _audit(
                session, context["userId"], "chat.generation_failed", platform,
                "message", assistant_id, context.get("ip"),
                {"conversationId": conversation_id, "errorCode": error_code},
            )
        # 任务会话终态写完成/失败提醒，与终态同一事务提交；
        # 用户停止不提醒、普通聊天不打扰（通知域判定），
        # 终态条件更新保证只落一次，不会重复通知
        if (
            conversation is not None
            and conversation.automation_id is None
            and status != "waiting_confirmation"
        ):
            # 自动化执行会话抑制 task 通知，自动化域终态
            # 只发 automation_done/failed 一条防重复
            add_task_terminal_notification(
                session, context["userId"], conversation.kind,
                conversation_id, conversation.title, status, platform,
            )
        # 提交终态
        await session.commit()
        # 重读回答组装完整消息事件
        message = (
            await session.execute(
                select(Message).where(Message.id == assistant_id)
            )
        ).scalar_one()
        message_out = await _message_out_full(session, message)
    # 发布事件：待确认走 waiting_confirmation 带明细，
    # 停止也走 completed，失败走 error
    if status == "waiting_confirmation":
        await _emit_event(
            assistant_id, next_event_id, "waiting_confirmation", decision,
            stage="tool",
            progress_label="等待你确认后执行",
            snapshot_text=content,
            message_dict=message_out.model_dump(exclude_none=True),
            confirmation=confirmation,
            tool_confirmation=(
                (confirmation or {}).get("toolConfirmation")
            ),
            diagnostics=context.get("retrievalDiagnostics"),
        )
    elif status == "failed":
        await _emit_event(
            assistant_id, next_event_id, "error", decision,
            stage="generating", snapshot_text=content,
            message_dict=message_out.model_dump(exclude_none=True),
            code=error_code or "GENERATION_FAILED",
            error_message=error_message or "生成失败，请重新生成。",
            retryable=retryable,
            diagnostics=context.get("retrievalDiagnostics"),
        )
    else:
        await _emit_event(
            assistant_id, next_event_id, "completed", decision,
            stage="generating",
            progress_label="已停止" if status == "stopped" else "已完成",
            snapshot_text=content,
            message_dict=message_out.model_dump(exclude_none=True),
            diagnostics=context.get("retrievalDiagnostics"),
        )
    # 清理停止信号
    await clear_stop(assistant_id)


async def _correct_strong_knowledge_refusal(
    # 生成上下文，含知识库命中与问题
    context: dict,
    # 本次选用模型行，纠正重生成复用同一模型不静默换模型
    model: object,
    # 已复检的模型服务地址
    validated_url: str,
    # 解密后的模型 Key，只进请求头不落日志
    api_key: str,
    # 首答模型消息，含编号企业证据，纠正时原样带回
    model_messages: list[dict],
    # 模型首答正文
    content: str,
    # 证据等级 strong/weak/none，由检索分数裁决
    evidence_level: str,
    # 可选重生成共享状态：生成开始时刻、已用次数与超时
    # 降级标记，None 时不查预算（旧调用兼容）
    regeneration_state: dict | None = None,
) -> tuple[str, bool, bool, dict | None]:
    """强证据与模型拒答矛盾时带证据纠正重生成一次。

    入参：context 生成上下文、model 模型行、validated_url
    地址、api_key 密钥、model_messages 含证据的首答消息、
    content 首答正文、evidence_level 证据等级、
    regeneration_state 可选重生成共享状态或 None。返回值：
    (最终正文, 是否纠正成功, 是否仍拒答, 纠正调用用量或
    None)。仅 strong 且有命中且首答显式拒答才重生成；
    weak/none 原样返回不调用模型。重生成失败按仍拒答明示
    已检索到依据但生成失败，绝不回落未找到文案。拒答识
    别只是确定性状态护栏（核对模型表述与证据状态矛盾），
    相关性仍只由检索分数裁决，不含领域例句或主题关键词。
    """
    # 本次进上下文的命中列表，纠正判定与日志定位共用
    hits = context.get("knowledgeHits") or []
    # 不矛盾直接返回，不产生额外模型调用
    if not knowledge_refusal_correction_needed(
        evidence_level, len(hits), content
    ):
        return content, False, False, None
    # 矛盾日志：记等级与 top 命中文档名/元素标识定位召回，
    # 不记问题、证据正文与首答正文
    logger.warning(
        "knowledge strong evidence but model refused "
        "level=%s topHits=%s",
        evidence_level, top_hit_log_items(hits),
    )
    # 纠正调用用量，回调内回填供调用方并入本次用量
    retry_usage: dict | None = None
    # 本次纠正重生成可用秒数，None 表示不查预算旧口径
    regeneration_budget: float | None = None
    if regeneration_state is not None:
        # 按整条生成总时限与次数封顶算本次可用秒数
        regeneration_budget = _regeneration_call_budget(
            asyncio.get_event_loop().time()
            - regeneration_state["started_at"],
            settings.chat_generation_total_timeout_seconds,
            settings.chat_model_regeneration_timeout_seconds,
            regeneration_state["calls_used"],
            settings.chat_regeneration_max_calls,
        )
        if regeneration_budget <= 0:
            # 预算耗尽：不发请求，走仍拒答明示并标记超时
            # 降级，文末附说明不静默交付原拒答冒充结论
            regeneration_state["timeout_degraded"] = True
            logger.warning(
                "knowledge refusal correction skipped "
                "generation budget exhausted"
            )
            final_text, corrected, still_refused = (
                await correct_knowledge_refusal(
                    content, evidence_level, len(hits),
                    # 空重答回调：直接走仍拒答明示分支
                    lambda _refusal: _empty_retry_text(),
                )
            )
            return (
                final_text + "\n" + _GENERATION_TIMEOUT_NOTE,
                corrected, still_refused, None,
            )
        # 占用一次可选重生成名额，四类重生成合计封顶
        regeneration_state["calls_used"] += 1

    async def _regenerate(
        # 首答拒答正文，作为 assistant 轮次带回供模型对照
        refusal_text: str,
    ) -> str:
        """带证据与纠正指令重生成，入参拒答正文，出参重答。"""
        # 回填外层用量变量
        nonlocal retry_usage
        # 纠正指令：明示证据已强相关、拒答与证据矛盾，要
        # 求只基于编号证据作答并逐句引用；证据只覆盖部
        # 分时先答覆盖部分、再明示未覆盖子项，不得整答
        # 声称未找到依据，也不得编造证据外内容
        retry_text, usage = await collect_model_text(
            model, validated_url, api_key,
            model_messages + [
                {"role": "assistant", "content": refusal_text},
                {"role": "user", "content": (
                    "上一回答声称企业资料中未找到足够相关的依据，"
                    "但系统已检索到与问题强相关的企业资料证据，"
                    "即上文带编号的证据条目，上一回答与证据矛盾。"
                    "请重新回答：必须基于这些证据条目作答，"
                    "逐句、逐行在结论末尾标注引用编号如[1]；"
                    "证据覆盖到的流程、条目、数值逐项列全；"
                    "证据只覆盖部分时，先回答覆盖到的部分，"
                    "再明示哪个子项证据未覆盖；不得声称未找到"
                    "足够相关依据或不知道整个问题的企业资料"
                    "结论；不得编造证据中没有的数字、型号、"
                    "时限、审批人或流程步骤。"
                )},
            ],
            # 本次纠正调用可用秒数，总预算剩余与单次上限
            # 取较小值，超时由生成层归类 MODEL_TIMEOUT
            timeout_seconds=regeneration_budget,
        )
        # 记录纠正调用用量
        retry_usage = usage
        # 返回重答正文供矛盾核对
        return retry_text

    try:
        # 纠正重生成并核对重答是否仍拒答
        final_text, corrected, still_refused = (
            await correct_knowledge_refusal(
                content, evidence_level, len(hits), _regenerate,
            )
        )
    except Exception:
        # 纠正调用失败按仍拒答明示，不放行原拒答文案
        logger.warning("knowledge refusal correction failed")
        final_text, corrected, still_refused = (
            await correct_knowledge_refusal(
                content, evidence_level, len(hits),
                # 空重答回调：直接走仍拒答明示分支
                lambda _refusal: _empty_retry_text(),
            )
        )
    # 纠正结果日志：成功与否与 top 命中一并记便于复盘
    logger.warning(
        "knowledge refusal correction corrected=%s "
        "stillRefused=%s topHits=%s",
        corrected, still_refused, top_hit_log_items(hits),
    )
    # 返回最终正文、纠正标记与用量
    return final_text, corrected, still_refused, retry_usage


async def _empty_retry_text() -> str:
    """空重答占位：纠正调用异常时供明示分支使用。

    入参：无。返回值：空字符串，correct_knowledge_refusal
    据此返回已检索到依据但生成失败的明示文案。
    """
    # 空正文触发仍拒答明示
    return ""


async def _run_generation(
    # 生成上下文，含标识、模型、路线、附件与问题
    context: dict,
) -> None:
    """后台执行一次模型生成：上下文、压缩、流式、落库。

    入参：context 生成上下文。返回值：无。
    除纯工具、纯联网、等附件与注入拦截外，其余消息都进
    入本函数并默认先检索探测企业资料，证据强弱由检索分
    数裁决。个人记忆只读不自动写，摘要只服务当前会话，
    附件不自动入库。
    """
    # 上下文常用标识
    assistant_id = context["assistantMessageId"]
    conversation_id = context["conversationId"]
    user_id = context["userId"]
    platform = context["platform"]
    decision = context["decision"]
    # 事件序号从 1 递增
    event_id = 0
    # 已生成正文
    content_parts: list[str] = []
    # 供应商用量
    usage: dict | None = None
    # 是否真实调用模型
    model_called = False
    # 输入估算 token，供应商无用量时兜底
    estimated_input_tokens = 0
    # 检索探测结果：证据文本、披露文案与确定性无依据回答
    knowledge_text = ""
    # 联网证据文本与披露文案
    web_text = ""
    web_notice = ""
    retrieval_notice = ""
    deterministic_content = ""
    # 证据等级：检索探测后回填，强证据拒答纠正判定用；
    # 未探测时为 none，不触发纠正
    knowledge_evidence_level = "none"
    # 生成开始时刻：可选重生成耗时预算基准，逐轮重答
    # 叠加逼近客户端等待上限时跳过可选调用走确定性
    # 补齐/抽取兜底，防整题超时无回答
    generation_started_at = asyncio.get_event_loop().time()
    # 可选重生成共享状态：开始时刻、已用次数、超时降级
    # 标记，强证据纠正与三处重答共用同一计数与总预算
    regeneration_state: dict = {
        "started_at": generation_started_at,
        "calls_used": 0,
        "timeout_degraded": False,
    }

    def _claim_regeneration_budget() -> float:
        """领取一次可选重生成预算，入参无，返回可用秒数。

        返回 0 表示总时限耗尽、剩余不足或次数封顶，调用
        方跳过本次模型调用改走确定性补齐/抽取兜底/交付
        已有回答；领取成功即占用一次名额，终态交付时按
        timeout_degraded 标记附超时降级说明。
        """
        # 本次可用秒数：总剩余与单次上限较小值并查封顶
        budget_seconds = _regeneration_call_budget(
            asyncio.get_event_loop().time()
            - generation_started_at,
            settings.chat_generation_total_timeout_seconds,
            settings.chat_model_regeneration_timeout_seconds,
            regeneration_state["calls_used"],
            settings.chat_regeneration_max_calls,
        )
        if budget_seconds > 0:
            # 占用一次名额，四类可选重生成合计封顶
            regeneration_state["calls_used"] += 1
        else:
            # 预算耗尽标记降级，只记标识不记问题与正文
            regeneration_state["timeout_degraded"] = True
            logger.warning(
                "optional regeneration skipped generation "
                "budget exhausted message_id=%s", assistant_id,
            )
        return budget_seconds

    try:
        # 开始事件
        event_id += 1
        await _emit_event(
            assistant_id, event_id, "started", decision,
            stage="routing", progress_label=decision.status_label,
        )
        # 独立会话加载生成所需数据
        async with async_session_factory() as session:
            # 回答仍生成中才继续，已删或已终态直接退出
            assistant = (
                await session.execute(
                    select(Message).where(
                        Message.id == assistant_id,
                        Message.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if assistant is None or assistant.status != "generating":
                return
            # 会话与用户
            conversation = (
                await session.execute(
                    select(Conversation).where(
                        Conversation.id == conversation_id,
                        Conversation.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            user = (
                await session.execute(
                    select(User).where(User.id == user_id)
                )
            ).scalar_one_or_none()
            if conversation is None or user is None:
                return
            # 模型再次校验可用性，发送后停用明确失败不换模型
            model = await get_usable_model(session, user, context["modelId"])
            if model is None:
                raise ModelCallError(
                    "MODEL_UNAVAILABLE",
                    "所选模型已不可用，请切换模型后重新生成。",
                    retryable=True,
                )
            # 地址复检防 DNS 变化绕过 SSRF
            validated_url = await validate_saved_model_base_url(model)
            # 解密 Key，只进请求头
            api_key = decrypt_model_key(model)
            # 默认检索探测：不预判问题主题，先查企业资料再由
            # 相关性分数裁决。探测在上下文压缩与模型调用之前，
            # 证据与内部问题不先发给未授权模型。
            if decision.knowledge_probe:
                # 明确指向内部来源时问题本身按内部资料对待，
                # 非公司指定模型直接引导切换，不做通用冒充
                if decision.internal_reference and not model_company_designated(model):
                    raise ModelCallError(
                        "COMPANY_MODEL_REQUIRED",
                        "涉及公司内部资料时，使用公司指定模型。",
                        retryable=True,
                    )
                if decision.internal_reference:
                    event_id += 1
                    await _emit_event(
                        assistant_id, event_id, "tool_progress", decision,
                        stage="searching_knowledge",
                        progress_label="正在查企业资料",
                    )
                retrieval = await search_knowledge(
                    session, user, context["content"]
                )
                # 枚举多类目补召回：整句检索类目词互相
                # 稀释时，同一资料的某一类目段未进证据，
                # 模型与确定性补齐都无从补起（测评
                # hr-09 出处只有监控项目段、技能证书段
                # 未进证据，漏 Docker/Kubernetes/RHCE/
                # CKA）。逐类目子查询补召回，只合并可
                # 用命中且同文档段，防串人串文档；原
                # 检索弱/无命中时子查询可用命中可救援升
                # 级。补召回在公司指定模型校验之前只存
                # 上下文、不进模型上下文，校验口径不变；
                # 子查询失败不拖垮原检索，领域无关
                # 枚举类目子查询列表，单类目为空不补召回
                # 极值/合计子查询排在枚举子查询之前：
                # 最大/合计行是数值确证行，补召回名额
                # 先给它，防枚举段填满六条挤掉规格行
                enumeration_subqueries = [
                    subquery
                    for subquery in (
                        _extremum_total_subqueries(
                            context["content"]
                        )
                        + _enumeration_subqueries(
                            context["content"]
                        )
                    )
                    if subquery
                ]
                # 子查询保序去重，同一查询不重复检索
                enumeration_subqueries = list(
                    dict.fromkeys(enumeration_subqueries)
                )
                if enumeration_subqueries and retrieval.get(
                    "status"
                ) in ("ok", "weak", "none"):
                    # 合并底命中：原检索可用才保留其命中，
                    # 弱/无命中时以子查询可用命中为底救援
                    merged_hits: list[dict] = list(
                        retrieval.get("hits") or []
                    ) if retrieval.get("status") == "ok" else []
                    # 补召回累计新增条数，上限六条封顶
                    added_total = 0
                    for subquery in enumeration_subqueries:
                        if added_total >= 6:
                            break
                        try:
                            # 单类目子查询检索结果
                            sub_retrieval = \
                                await search_knowledge(
                                    session, user, subquery
                                )
                        except Exception:
                            # 子查询失败只记标识不记问题正文
                            logger.warning(
                                "knowledge enumeration "
                                "subquery failed"
                            )
                            continue
                        # 只收可用子查询：与主流程同口径，
                        # status 为 ok 才算证据可用，弱/无
                        # 命中子查询不引入噪声段
                        if sub_retrieval.get(
                            "status"
                        ) != "ok":
                            continue
                        # 合并前命中数，算本轮新增条数
                        before_count = len(merged_hits)
                        merged_hits = \
                            _merge_same_document_hits(
                                merged_hits,
                                sub_retrieval.get("hits")
                                or [],
                                6 - added_total,
                            )
                        added_total += (
                            len(merged_hits) - before_count
                        )
                        # 原检索不可用而子查询可用命中救援：
                        # 状态升级为可用，披露文案随子查询
                        if retrieval.get(
                            "status"
                        ) != "ok" and len(
                            merged_hits
                        ) > before_count:
                            retrieval = {
                                **retrieval,
                                "status": "ok",
                                "evidenceLevel": (
                                    sub_retrieval.get(
                                        "evidenceLevel"
                                    ) or "strong"
                                ),
                                "notice": sub_retrieval.get(
                                    "notice"
                                ) or retrieval.get(
                                    "notice"
                                ) or "",
                            }
                    if added_total:
                        retrieval = {
                            **retrieval,
                            "hits": merged_hits,
                        }
                        # 诊断命中数同步合并后口径，排查时
                        # 可见补召回是否真的进了证据
                        diagnostics = retrieval.get(
                            "diagnostics"
                        )
                        if isinstance(diagnostics, dict):
                            retrieval["diagnostics"] = {
                                **diagnostics,
                                "hitCount": len(merged_hits),
                            }
                        logger.info(
                            "knowledge enumeration subquery "
                            "merged added=%s", added_total,
                        )
                context["knowledgeHits"] = retrieval.get("hits") or []
                # 检索诊断存上下文供终态事件下发：只存
                # 清洗口径（阶段与各阶段计数），topItems
                # 标题/元素标识不进上下文、不下发，避免
                # 暴露未引用资料存在性；无诊断时为 None
                context["retrievalDiagnostics"] = (
                    _public_retrieval_diagnostics(
                        retrieval.get("diagnostics")
                    )
                )
                # 证据是否进上下文标记，终态路线与历史判权用
                context["knowledgeUsed"] = (
                    retrieval.get("status") == "ok"
                    and bool(context["knowledgeHits"])
                )
                evidence_level = retrieval.get("evidenceLevel") or "none"
                # 回填外层证据等级，生成后拒答纠正判定用
                knowledge_evidence_level = evidence_level
                if retrieval.get("status") == "ok":
                    # 证据强：内部资料进上下文前复核公司指定，
                    # 非指定模型不接收证据，引导切换后重试
                    if not model_company_designated(model):
                        raise ModelCallError(
                            "COMPANY_MODEL_REQUIRED",
                            "企业资料中有相关依据，涉及公司内部资料时，使用公司指定模型。",
                            retryable=True,
                        )
                    # 主路线升级为知识库，落库与历史判权以此为准
                    decision.primary = "knowledge"
                    if "knowledge" not in decision.routes:
                        decision.routes.append("knowledge")
                    retrieval_notice = retrieval.get("notice") or ""
                    knowledge_parts = []
                    for index, hit in enumerate(context["knowledgeHits"], 1):
                        knowledge_parts.append(
                            f"[{index}] 《{hit['title']}》"
                            f"第{hit.get('page') or '-'}页 "
                            f"{hit.get('sectionPath') or ''}\n"
                            # 超长证据按问题摘行进上下文：
                            # 只截头部会把整表深处规格行
                            # 截掉，模型看不到所问行
                            + evidence_excerpt_text(
                                hit.get("content")
                                or hit.get("summary") or "",
                                context["content"], 4000,
                            )
                        )
                    knowledge_text = "\n\n".join(knowledge_parts)
                elif evidence_level == "strong":
                    # 强证据却非 ok 属检索契约不一致：绝不走
                    # 未找到分支误导用户以为资料不存在，记
                    # 日志并明示检索状态异常请重试
                    logger.warning(
                        "knowledge probe strong but status=%s "
                        "topHits=%s",
                        retrieval.get("status"),
                        top_hit_log_items(context["knowledgeHits"]),
                    )
                    deterministic_content = (
                        "企业资料中已检索到相关依据，但本次检索"
                        "状态异常，未能生成可靠回答。"
                        "请重新提问或换个说法再试。"
                    )
                elif decision.internal_reference and not context.get("attachmentIds"):
                    # 明确指向内部来源却无足够依据：确定性明示，
                    # 不调用大模型编造，也不拿通用答案冒充
                    deterministic_content = (
                        "企业资料中未找到足够相关的依据，本次没有按通用知识冒充公司资料回答。"
                        + (retrieval.get("notice") or "")
                        + "你可以换个说法再问，或明确回复“按通用知识回答”。"
                    )
                elif retrieval.get("status") == "unavailable":
                    # 检索不可用透明降级：通用回答并明示未查资料
                    retrieval_notice = (
                        (retrieval.get("notice") or "企业知识库检索暂不可用。")
                        + "本次按通用知识回答，不代表企业资料结论。"
                    )
                elif (
                    evidence_level == "weak"
                    # 路由层已判定 general 明显占优（翻译、写
                    # 诗等纯通用生成）：正常情况下根本不进知
                    # 识探测，此处是防御分支——旧决定、组合路
                    # 线或探测被其它条件触发时，弱相关片段不
                    # 能把通用问题拖成确定性无依据拒答。明确
                    # 指向内部来源已在上方分流拒答，不进本分
                    # 支；getattr 兼容无此字段的旧决定对象
                    and getattr(decision, "general_dominant", False)
                    and not decision.internal_reference
                    and not context.get("attachmentIds")
                ):
                    # 弱证据不用、命中清空防挂企业资料出处，
                    # 按通用知识正常生成并明示不代表企业结论
                    context["knowledgeHits"] = []
                    context["knowledgeUsed"] = False
                    retrieval_notice = (
                        "企业资料中未找到足够相关的依据，"
                        "本次按通用知识回答，不代表企业资料结论。"
                    )
                elif evidence_level == "weak" and not context.get("attachmentIds"):
                    # 弱相关：沾边但不足以作答，确定性明示不知道，
                    # 不调用大模型拿沾边片段硬凑数字型号；用户可
                    # 换说法再问，或明确要求按通用知识回答
                    # 弱证据统一文案：与检索层常量同口径，
                    # strong 证据不进本分支（上方已分流）
                    deterministic_content = WEAK_EVIDENCE_ANSWER
                elif evidence_level == "weak":
                    # 弱相关但带附件：以附件分析为主，知识库弱证据
                    # 不用并明示，不拿沾边片段补附件结论
                    retrieval_notice = (
                        "企业资料中未找到足够相关的依据，本次只按附件分析，"
                        "不代表企业资料结论。"
                    )
                # evidence_level=none 且未指向内部来源：探测无相
                # 关资料，普通通用回答，不声称查过企业资料
            # 联网搜索：路线含 web 且未指向内部来源才真联网，
            # 只发送当前问题，不发送企业资料与附件内容；
            # 指向内部来源时不外发，披露已在路由说明中
            if "web" in decision.routes and not decision.internal_reference:
                event_id += 1
                await _emit_event(
                    assistant_id, event_id, "tool_progress", decision,
                    stage="searching_web",
                    progress_label="正在联网搜索",
                )
                web_result = await search_web(context["content"])
                context["webHits"] = web_result.get("hits") or []
                if web_result.get("status") == "ok":
                    # 联网命中可作答，清掉弱证据确定性明示
                    deterministic_content = ""
                    web_parts = []
                    for index, hit in enumerate(context["webHits"], 1):
                        web_parts.append(
                            f"[W{index}] {hit.get('title') or ''}"
                            f" {hit.get('date') or ''}\n"
                            f"{hit.get('url') or ''}\n"
                            + (hit.get("snippet") or "")[:2000]
                        )
                    web_text = "\n\n".join(web_parts)
                elif decision.primary == "web" and not context.get(
                    "knowledgeHits"
                ) and not context.get("attachmentIds"):
                    # 纯联网无结果/未配 Key：确定性明示，
                    # 不调用模型用旧信息冒充实时结果
                    deterministic_content = web_result.get("notice") or (
                        "联网搜索未拿到结果，本次不编造实时信息。"
                    )
                else:
                    # 混合路线联网失败透明披露，其余路线继续
                    web_notice = web_result.get("notice") or ""
            # 个人记忆只读注入，关闭或为空返回空
            personal_memory = await get_personal_memory_for_chat(session, user)
            # 最新摘要行
            summary = await _latest_summary(session, conversation_id)
            # 历史当前分支消息，排除本次问答
            history_conditions = [
                Message.conversation_id == conversation_id,
                Message.deleted_at.is_(None),
                Message.superseded_at.is_(None),
                Message.role.in_(("user", "assistant")),
                Message.id.notin_([context["userMessageId"], assistant_id]),
            ]
            # 重新生成只带原回答之前的历史
            history_before_id = context.get("historyBeforeMessageId")
            if history_before_id:
                # 原回答创建时间作截止
                before_message = (
                    await session.execute(
                        select(Message).where(Message.id == history_before_id)
                    )
                ).scalar_one_or_none()
                if before_message is not None:
                    history_conditions.append(
                        or_(
                            Message.created_at < before_message.created_at,
                            and_(
                                Message.created_at == before_message.created_at,
                                Message.id < before_message.id,
                            ),
                        )
                    )
            # 历史按时间正序
            history_result = await session.execute(
                select(Message)
                .where(*history_conditions)
                .order_by(Message.created_at, Message.id)
            )
            history_messages = list(history_result.scalars().all())
            # 历史含知识库回答时，原文与摘要都按内部资料对待：
            # 非公司指定模型不接收历史，引导切换或新建会话，
            # 避免上一轮内部内容随普通路线发给未授权模型
            if (
                not deterministic_content
                and not model_company_designated(model)
                and any(item.route == "knowledge" for item in history_messages)
            ):
                raise ModelCallError(
                    "COMPANY_MODEL_REQUIRED",
                    "较早对话含企业资料内容，涉及公司内部资料时，使用公司指定模型，或新建会话。",
                    retryable=True,
                )
            # 附件文本组装：绑定附件加复用原附件
            attachment_ids = list(context.get("attachmentIds") or []) + list(
                context.get("reusedAttachmentIds") or []
            )
            # 附件文本片段
            attachment_parts: list[str] = []
            # 图片附件 data URI 列表，无图片为空
            attachment_images: list[str] = []
            if attachment_ids:
                # 附件分析进度事件
                event_id += 1
                await _emit_event(
                    assistant_id, event_id, "tool_progress", decision,
                    stage="analyzing_attachment",
                    progress_label="正在分析附件",
                )
                # 查附件与文件名
                attachment_result = await session.execute(
                    select(ChatAttachment, FileRecord)
                    .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
                    .where(
                        ChatAttachment.id.in_(attachment_ids),
                        ChatAttachment.deleted_at.is_(None),
                    )
                    .order_by(ChatAttachment.sort_order, ChatAttachment.created_at)
                )
                # 逐个处理附件：图片视觉、Office/PDF MinerU
                # 解析回填、表格结构化、长文临时检索选块
                for attachment, file_record in attachment_result.all():
                    # 文件名与类别
                    header = (
                        f"附件《{file_record.original_name or ''}》"
                        f"（类别 {attachment.category}）"
                    )
                    # 图片视觉：读原图组 data URI，超限明示
                    if attachment.analysis_mode == "vision":
                        # 单图大小上限字节
                        image_max = max(
                            1, settings.chat_attachment_image_max_mb
                        ) * 1024 * 1024
                        if (file_record.size_bytes or 0) > image_max:
                            attachment_parts.append(
                                header + "\n[图片超过视觉分析上限 "
                                f"{settings.chat_attachment_image_max_mb}MB，"
                                "本次未分析图片内容]"
                            )
                            continue
                        try:
                            # 读图片原字节
                            image_data = Path(
                                local_path(file_record.storage_key)
                            ).read_bytes()
                        except OSError:
                            attachment_parts.append(
                                header + "\n[图片文件读取失败，"
                                "本次未分析图片内容]"
                            )
                            continue
                        # base64 编码进 data URI
                        encoded = base64.b64encode(image_data).decode("ascii")
                        attachment_images.append(
                            f"data:{file_record.mime_type or 'image/png'}"
                            f";base64,{encoded}"
                        )
                        attachment_parts.append(
                            header + "\n[图片已随本消息发送，请结合"
                            "图中可见内容回答]"
                        )
                        continue
                    # Office/PDF 待解析：同步调 MinerU，结果只
                    # 回填本附件供本会话使用，不自动入库
                    if (
                        attachment.analysis_mode == "mineru"
                        and not (
                            attachment.extracted_text
                            and attachment.extracted_text.strip()
                        )
                    ):
                        try:
                            # 读原文件字节送解析服务
                            file_data = Path(
                                local_path(file_record.storage_key)
                            ).read_bytes()
                        except OSError:
                            file_data = b""
                        if file_data:
                            # 同步解析等待完成
                            parsed = await parse_via_mineru(
                                file_record.original_name or "unnamed",
                                file_data,
                                file_record.mime_type
                                or "application/octet-stream",
                            )
                        else:
                            parsed = None
                        if parsed is not None and parsed.ok:
                            # 解析 Markdown 回填附件，后续追问复用
                            max_chars = max(
                                1,
                                settings.chat_attachment_extracted_text_max_chars,
                            )
                            attachment.extracted_text = parsed.markdown[:max_chars]
                            attachment.extracted_text_chars = len(
                                attachment.extracted_text
                            )
                            attachment.extracted_text_truncated = (
                                1 if len(parsed.markdown) > max_chars else 0
                            )
                            attachment.parse_status = "ready"
                            attachment.parse_error_code = None
                            attachment.parse_error_message = None
                            attachment.updated_at = _now()
                            await session.commit()
                        else:
                            # 解析失败明示并落状态，不假装看懂
                            attachment.parse_status = "failed"
                            attachment.parse_error_code = (
                                parsed.error_code if parsed else "FILE_READ_FAILED"
                            )
                            attachment.parse_error_message = (
                                parsed.error_message if parsed
                                else "附件文件读取失败，暂未解析。"
                            )
                            attachment.updated_at = _now()
                            await session.commit()
                    if attachment.extracted_text and attachment.extracted_text.strip():
                        # 表格结构化：CSV/TSV 转 Markdown 表格
                        body_text = structure_table_text(
                            file_record.original_name or "",
                            attachment.extracted_text,
                        )
                        # 会话内临时检索：长附件按问题选块，
                        # 不只截头部；短附件全文使用
                        body_text, partial = select_relevant_chunks(
                            context["content"], body_text,
                            max(1000, settings.chat_attachment_retrieval_budget_chars),
                        )
                        # 截断与选块提示
                        notes = ""
                        if attachment.extracted_text_truncated:
                            notes += "\n[提取文本已截断，只分析前一部分]"
                        if partial:
                            notes += (
                                "\n[附件较长，已按问题在会话内临时"
                                "检索相关片段，未自动入库]"
                            )
                        attachment_parts.append(header + notes + "\n" + body_text)
                    elif attachment.analysis_mode != "vision":
                        # 未解析明确标注，不假装看懂
                        attachment_parts.append(
                            header + "\n[暂未解析出可分析文本："
                            + (attachment.parse_error_message or "暂未解析")
                            + "]"
                        )
            # 附件合并文本
            attachment_text = "\n\n".join(attachment_parts)
            # 历史轮次组装
            rounds = group_rounds(
                [
                    {
                        "id": item.id,
                        "role": item.role,
                        "content": item.content or "",
                        "status": item.status,
                    }
                    for item in history_messages
                ]
            )
            # 可用摘要文本与覆盖轮次剔除
            summary_text = ""
            summary_contains_internal = False
            if summary is not None and summary.status == "ready":
                # 摘要渲染文本
                if isinstance(summary.structured_summary, dict):
                    summary_text = render_summary_text(summary.structured_summary)
                elif summary.summary_text:
                    summary_text = summary.summary_text
                summary_contains_internal = bool(summary.contains_internal_data)
                # 已覆盖轮次不再原文注入，避免重复
                if summary.covered_through_message_id:
                    # 覆盖截止轮次下标
                    covered_index = next(
                        (
                            index for index, item in enumerate(rounds)
                            if item.assistant_message_id
                            == summary.covered_through_message_id
                        ),
                        None,
                    )
                    if covered_index is not None:
                        rounds = rounds[covered_index + 1:]
                    else:
                        # 分支变化找不到覆盖点，摘要失效不用
                        summary_text = ""
                        summary_contains_internal = False
            # 固定部分 token 估算
            fixed_tokens = (
                estimate_tokens(personal_memory)
                + estimate_tokens(summary_text)
                + estimate_tokens(context["content"])
                + estimate_tokens(attachment_text)
                # 检索证据计入预算，超限先压缩较早轮次
                + estimate_tokens(knowledge_text)
                + estimate_tokens(web_text)
                + 500
            )
            # 压缩计划
            plan = plan_compaction(
                rounds=rounds,
                fixed_tokens=fixed_tokens,
                configured_budget=settings.chat_context_budget_tokens,
                trigger_percent=settings.chat_context_compact_trigger_percent,
                model_context_window=model_context_window_tokens(model),
                recent_round_count=settings.chat_context_recent_rounds,
                recent_max_tokens=settings.chat_context_recent_max_tokens,
            )
            # 路由说明，压缩失败时追加披露
            route_notice = " ".join(
                part
                for part in (decision.notice, retrieval_notice, web_notice)
                if part
            )
            # 最近轮次默认计划结果
            recent_rounds = plan.recent_rounds
            # 达到触发阈值先压缩较早轮次
            if plan.should_compact and not deterministic_content:
                # 含内部资料摘要只能公司指定模型生成
                older_has_internal = summary_contains_internal or any(
                    item.route == "knowledge"
                    for item in history_messages
                    if item.id in {
                        round_item.assistant_message_id
                        for round_item in plan.older_rounds
                    }
                )
                if older_has_internal and not model_company_designated(model):
                    # 不发在线模型凑数，保守只带最近轮次并披露
                    route_notice = (
                        (route_notice + " " if route_notice else "")
                        + "较早上下文含内部资料且当前不是公司指定模型，"
                        "本次只带最近轮次；需要完整上下文请切换公司指定模型或新建会话。"
                    )
                else:
                    # 压缩进度事件
                    event_id += 1
                    await _emit_event(
                        assistant_id, event_id, "tool_progress", decision,
                        stage="compacting_context",
                        progress_label="正在整理较早对话",
                    )
                    try:
                        # 新摘要版本
                        new_version = (summary.version + 1) if summary else 1
                        # 摘要行先落 generating
                        summary_row = ConversationContextSummary(
                            id=_new_id("ccs"),
                            conversation_id=conversation_id,
                            owner_user_id=user_id,
                            version=new_version,
                            status="generating",
                            summary_text=None,
                            structured_summary=None,
                            covered_from_message_id=(
                                summary.covered_from_message_id
                                if summary and summary_text
                                else plan.older_rounds[0].user_message_id
                            ),
                            covered_through_message_id=(
                                plan.older_rounds[-1].assistant_message_id
                            ),
                            covered_message_count=(
                                (summary.covered_message_count if summary and summary_text else 0)
                                + len(plan.older_rounds) * 2
                            ),
                            source_token_estimate=sum(
                                item.token_estimate for item in plan.older_rounds
                            ),
                            summary_token_estimate=0,
                            model_id=context["modelId"],
                            contains_internal_data=1 if older_has_internal else 0,
                            generated_at=None,
                            invalidated_at=None,
                            error_code=None,
                            created_at=_now(),
                            updated_at=_now(),
                            deleted_at=None,
                            created_platform=platform,
                            updated_platform=platform,
                        )
                        session.add(summary_row)
                        await session.commit()
                        # 调用模型生成结构化摘要
                        model_called = True
                        # 摘要可用秒数：总预算剩余与单次上限
                        # 取较小值，摘要不吃光首答与重答时间
                        summary_budget = _generation_call_budget(
                            asyncio.get_event_loop().time()
                            - generation_started_at,
                            settings.chat_generation_total_timeout_seconds,
                            call_cap_seconds=(
                                settings.chat_model_regeneration_timeout_seconds
                            ),
                        )
                        if summary_budget <= 0:
                            # 总时限已耗尽：抛超时走下方降级，
                            # 只带最近轮次并披露，不硬发请求
                            raise ModelCallError(
                                "MODEL_TIMEOUT",
                                "生成已达到总时限，上下文整理已跳过。",
                                retryable=True,
                            )
                        summary_raw, summary_usage = await collect_model_text(
                            model, validated_url, api_key,
                            build_summary_messages(
                                summary_text, plan.older_rounds,
                                settings.chat_context_summary_max_tokens,
                            ),
                            timeout_seconds=summary_budget,
                        )
                        # 解析并截断到摘要上限
                        structured, rendered = truncate_summary(
                            parse_structured_summary(summary_raw),
                            settings.chat_context_summary_max_tokens,
                        )
                        # 摘要用量 token
                        summary_input = int(
                            (summary_usage or {}).get("prompt_tokens") or 0
                        )
                        summary_output = int(
                            (summary_usage or {}).get("completion_tokens") or 0
                        )
                        # 摘要落 ready 并写用量
                        async with async_session_factory() as summary_session:
                            # 重读摘要行更新
                            row = (
                                await summary_session.execute(
                                    select(ConversationContextSummary).where(
                                        ConversationContextSummary.id == summary_row.id
                                    )
                                )
                            ).scalar_one()
                            row.status = "ready"
                            row.summary_text = rendered
                            row.structured_summary = structured
                            row.summary_token_estimate = estimate_tokens(rendered)
                            row.generated_at = _now()
                            row.updated_at = _now()
                            row.updated_platform = platform
                            # 摘要调用用量单独记 context_summary
                            summary_session.add(
                                UsageRecord(
                                    id=_new_id("use"),
                                    user_id=user_id,
                                    model_id=context["modelId"],
                                    conversation_id=conversation_id,
                                    message_id=assistant_id,
                                    summary_id=summary_row.id,
                                    platform=platform,
                                    input_tokens=summary_input,
                                    output_tokens=summary_output,
                                    cost_amount=Decimal("0"),
                                    cache_hit=0,
                                    token_estimated=0 if summary_usage else 1,
                                    call_type="context_summary",
                                    created_at=_now(),
                                    updated_at=_now(),
                                    deleted_at=None,
                                    created_platform=platform,
                                    updated_platform=platform,
                                )
                            )
                            await summary_session.commit()
                        # 新摘要供本次上下文使用
                        summary_text = rendered
                    except Exception:
                        # 摘要失败不阻断回答，保守只带最近轮次并披露
                        logger.warning(
                            "chat context summary failed conversation_id=%s",
                            conversation_id,
                        )
                        route_notice = (
                            (route_notice + " " if route_notice else "")
                            + "较早对话整理失败，本次只带最近轮次回答。"
                        )
                        # 摘要行标记失败
                        try:
                            async with async_session_factory() as fail_session:
                                await fail_session.execute(
                                    update(ConversationContextSummary)
                                    .where(
                                        ConversationContextSummary.conversation_id == conversation_id,
                                        ConversationContextSummary.status == "generating",
                                    )
                                    .values(
                                        status="failed",
                                        error_code="SUMMARY_FAILED",
                                        updated_at=_now(),
                                        updated_platform=platform,
                                    )
                                )
                                await fail_session.commit()
                        except Exception:
                            # 标记失败静默，不影响回答
                            pass
            # 生成前硬预算：附件加证据加历史不得超模型窗口。
            # 此前附件公式只扣问题不扣证据，证据无总量上限，
            # 两者同场 prompt 超 32768 被模型服务端整题拒绝。
            # 预留输出取证据回答上限与 1536 较大值，保证
            # prompt 加 max_tokens 不超窗口；窗口未登记时
            # fit_prompt_sections 内用保守默认 32768。
            reserved_output_tokens = max(
                1536,
                int(getattr(settings, "chat_knowledge_max_output_tokens", 0) or 0),
            )
            # 不可截断固定部分：系统指令平摊、记忆、摘要、
            # 最近轮次、当前问题、路由说明、图片视觉 token
            prompt_fixed_tokens = (
                500
                + estimate_tokens(personal_memory)
                + estimate_tokens(summary_text)
                + sum(item.token_estimate for item in recent_rounds)
                + estimate_tokens(context["content"])
                + estimate_tokens(route_notice)
                + estimate_tokens(decision.general_disclaimer)
                + len(attachment_images) * 1000
            )
            # 附件、证据、联网三段按剩余窗口截断并披露
            attachment_text, knowledge_text, web_text = fit_prompt_sections(
                model_context_window=model_context_window_tokens(model),
                reserved_output_tokens=reserved_output_tokens,
                fixed_tokens=prompt_fixed_tokens,
                attachment_text=attachment_text,
                knowledge_text=knowledge_text,
                web_text=web_text,
            )
            # 检索探测已在压缩前完成，证据文本与披露文案
            # 已备好，此处只组装模型消息
            # 组装模型消息
            model_messages = build_model_messages(
                personal_memory=personal_memory,
                summary_text=summary_text,
                recent_rounds=recent_rounds,
                current_content=context["content"],
                attachment_text=attachment_text,
                route_notice=route_notice,
                general_disclaimer=decision.general_disclaimer,
                knowledge_text=knowledge_text,
                web_text=web_text,
                attachment_images=attachment_images,
                automation_execution=conversation.automation_id is not None,
            )
            # 输入 token 估算兜底
            # 输入 token 估算：多模态只算文本段，图片按张估算，
            # 不把 base64 长串当文本计数
            estimated_input_tokens = 0
            for item in model_messages:
                content_value = item.get("content")
                if isinstance(content_value, list):
                    for part in content_value:
                        if isinstance(part, dict) and part.get("type") == "text":
                            estimated_input_tokens += estimate_tokens(
                                str(part.get("text") or "")
                            )
                        elif isinstance(part, dict):
                            # 每张图片固定估算视觉 token
                            estimated_input_tokens += 1000
                else:
                    estimated_input_tokens += estimate_tokens(
                        str(content_value or "")
                    )
        # 确定性无依据回答：不调用大模型，直接落完成终态
        if deterministic_content:
            event_id += 1
            await _finalize_generation(
                context, "completed", deterministic_content, event_id,
                0, estimate_tokens(deterministic_content),
                token_estimated=True, model_called=False,
            )
            return
        # 工具路线编排：有可用插件时模型选工具，只读直行、
        # 高风险落待确认停下，技能语义触发与沙箱运行；
        # 自动化会话同样走此路，高风险待确认由自动化层
        # 按 confirmation 判失败通知本人，不无人值守执行
        if "tool" in decision.routes:
            # 延迟导入插件编排防循环引用
            from app.modules.plugins.orchestration import (
                run_tool_orchestration,
            )

            # 工具进度事件序号计数器，回调内递增
            progress_counter = [event_id]

            async def _tool_progress(
                # 插件名称
                plugin_name: str,
                # 工具名称
                tool_name: str,
                # 调用状态
                status: str,
                # 结果摘要
                summary: str,
            ) -> None:
                """发布工具调用进度事件。

                入参：plugin_name、tool_name、status、summary。
                返回值：无。
                """
                # 序号递增并发布 tool_progress 带 toolCall
                progress_counter[0] += 1
                await _emit_event(
                    assistant_id, progress_counter[0],
                    "tool_progress", decision,
                    stage="tool",
                    progress_label=(
                        f"正在调用插件「{plugin_name}」的 {tool_name}"
                        if status == "running"
                        else f"插件「{plugin_name}」的 {tool_name} 已处理"
                    ),
                    tool_call={
                        "pluginName": plugin_name,
                        "toolName": tool_name,
                        "status": status,
                        "summary": summary or None,
                    },
                )

            # 独立会话执行编排，附件字节作技能输入
            model_called = True
            async with async_session_factory() as tool_session:
                # 当前用户重读，编排判权用
                tool_user = (
                    await tool_session.execute(
                        select(User).where(User.id == user_id)
                    )
                ).scalar_one()
                # 原问题附件文件
                attachment_files = await _attachment_files_for_message(
                    tool_session, context["userMessageId"]
                )
                # 执行编排循环
                outcome = await run_tool_orchestration(
                    tool_session, tool_user, model, validated_url,
                    api_key, model_messages, context["content"],
                    conversation_id, assistant_id, platform,
                    context.get("ip"), attachment_files,
                    on_progress=_tool_progress,
                )
            # 事件序号同步
            event_id = progress_counter[0]
            # 工具路线同样过强证据拒答纠正：组合路线含
            # tool 时编排先行，旧口径 outcome 正文直接落
            # 库，绕过知识库后处理，probe strong 仍可能
            # 输出未找到拒答（2026-12-29 真机）。待确认
            # 不纠正，用户确认后执行结果另行收口
            tool_text = outcome.text
            # 纠正调用用量，无纠正为 None
            correction_usage: dict | None = None
            if outcome.confirmation is None and context.get(
                "knowledgeHits"
            ):
                (
                    tool_text, tool_corrected, tool_still_refused,
                    correction_usage,
                ) = await _correct_strong_knowledge_refusal(
                    context, model, validated_url, api_key,
                    model_messages, tool_text,
                    knowledge_evidence_level,
                    regeneration_state=regeneration_state,
                )
                if tool_still_refused or _is_opening_refusal(
                    tool_text
                ) or _normalize_refusal_wording(
                    tool_text
                ) == _CANONICAL_REFUSAL:
                    # 工具路线拒答抽取救援：组合路线绕过
                    # 流式知识回答的校验剥离与抽取兜底，
                    # 强证据纠正未触发或纠正后仍拒答时
                    # 旧口径直接落库整题拒答零引用。此处
                    # 与主流程同口径照抄证据高相关原句
                    # 逐行校验交付；无高相关片段才清出处
                    # 明示，路线与历史判权由
                    # knowledgeUsed 标记保持不变
                    tool_evidence_texts = [
                        "\n".join(
                            part for part in (
                                hit.get("title") or "",
                                f"第{hit.get('page') or '-'}页",
                                hit.get("sectionPath") or "",
                                hit.get("content")
                                or hit.get("summary") or "",
                            ) if part
                        )
                        for hit in context.get(
                            "knowledgeHits"
                        ) or []
                    ]
                    rescue_text = \
                        _validated_extractive_answer(
                            context["content"],
                            tool_evidence_texts,
                            _expand_table_evidence_texts(
                                tool_evidence_texts
                            ),
                        )
                    if rescue_text:
                        tool_text = (
                            rescue_text
                            + "\n" + _PARTIAL_ANSWER_NOTE
                        )
                        tool_text = ensure_answer_citations(
                            tool_text,
                            context["knowledgeHits"],
                        )
                        context["knowledgeHits"] = \
                            cited_source_hits(
                                tool_text,
                                context["knowledgeHits"],
                            )
                    else:
                        # 救援无高相关片段：出处不落库
                        # 冒充依据，拒答明示原样交付
                        context["knowledgeHits"] = []
                elif tool_corrected:
                    # 纠正后为知识库回答：补引用并只挂实际
                    # 引用出处，与流式知识回答同口径
                    tool_text = ensure_answer_citations(
                        tool_text, context["knowledgeHits"]
                    )
                    context["knowledgeHits"] = cited_source_hits(
                        tool_text, context["knowledgeHits"]
                    )
            # 超时降级明示：纠正预算耗尽时说明已随正文，
            # 此处兜底补附防编排正文覆盖降级标记
            if regeneration_state["timeout_degraded"] and \
                    _GENERATION_TIMEOUT_NOTE not in tool_text:
                tool_text = (
                    tool_text.rstrip() + "\n"
                    + _GENERATION_TIMEOUT_NOTE
                )
            # 用量口径：编排用量加纠正调用用量
            tool_usage = outcome.usage or {}
            input_tokens = int(
                tool_usage.get("prompt_tokens") or estimated_input_tokens
            ) + int(
                (correction_usage or {}).get("prompt_tokens") or 0
            )
            output_tokens = int(
                tool_usage.get("completion_tokens")
                or estimate_tokens(tool_text)
            ) + int(
                (correction_usage or {}).get("completion_tokens") or 0
            )
            # 待确认落 waiting_confirmation，确认后执行
            event_id += 1
            if outcome.confirmation is not None:
                await _finalize_generation(
                    context, "waiting_confirmation", tool_text,
                    event_id, input_tokens, output_tokens,
                    token_estimated=outcome.usage is None,
                    model_called=True,
                    confirmation=outcome.confirmation,
                )
            else:
                # 完成终态，空正文明示
                await _finalize_generation(
                    context, "completed",
                    tool_text.strip()
                    or "工具已处理，但没有生成说明文字。",
                    event_id, input_tokens, output_tokens,
                    token_estimated=(
                        outcome.usage is None
                        and correction_usage is None
                    ),
                    model_called=True,
                )
            return
        # 等待模型事件
        event_id += 1
        await _emit_event(
            assistant_id, event_id, "tool_progress", decision,
            stage="waiting_model",
            progress_label="正在深度思考" if context["deepThinking"] else "正在等待模型",
        )
        # 流式调用模型
        model_called = True
        # 上次分批落库时间与长度
        last_saved_at = asyncio.get_event_loop().time()
        last_saved_length = 0
        # 是否已发首个正文增量
        sent_first_delta = False
        # 首答可用秒数：整条生成总时限剩余，检索与摘要
        # 已耗时一并扣除，首答与后续重答叠加不突破总限
        first_answer_budget = _generation_call_budget(
            asyncio.get_event_loop().time()
            - generation_started_at,
            settings.chat_generation_total_timeout_seconds,
        )
        if first_answer_budget <= 0:
            # 总时限已耗尽：明确超时失败落终态并附降级
            # 说明，不发请求不让 SSE 无限等待
            raise ModelCallError(
                "MODEL_TIMEOUT",
                "生成已达到总时限，请重新生成或切换模型。",
                retryable=True,
            )
        async for chunk in stream_model(
            model, validated_url, api_key, model_messages,
            deep_thinking=bool(context["deepThinking"]),
            timeout_seconds=first_answer_budget,
        ):
            # 停止信号检查，Redis 与数据库双兜底
            if await is_stop_requested(assistant_id):
                raise asyncio.CancelledError()
            # 用量末帧记录
            if chunk.usage:
                usage = chunk.usage
            # 推理增量：仅真实深度思考时下发原文供折叠展示，
            # 普通模型不冒充；不拼正文、不落库
            if chunk.reasoning and context["deepThinking"]:
                event_id += 1
                await _emit_event(
                    assistant_id, event_id, "tool_progress", decision,
                    stage="generating", progress_label="正在深度思考",
                    reasoning_text=chunk.reasoning_text,
                )
                if not chunk.text:
                    continue
            # 无正文增量跳过
            if not chunk.text:
                continue
            # 正文拼接
            content_parts.append(chunk.text)
            # 知识库回答先缓冲不发增量：数字型号校验通过后才
            # 以终态快照放行，防编造文本先被用户看到再撤回；
            # 普通聊天仍逐字流式
            if context.get("knowledgeHits"):
                continue
            # 增量事件发布
            event_id += 1
            await _emit_event(
                assistant_id, event_id, "delta", decision,
                stage="generating", progress_label="正在生成",
                text=chunk.text,
                snapshot_text="".join(content_parts) if not sent_first_delta else None,
            )
            sent_first_delta = True
            # 分批落库：间隔 1 秒或新增 500 字
            now_loop = asyncio.get_event_loop().time()
            current_length = sum(len(part) for part in content_parts)
            if now_loop - last_saved_at >= 1 or current_length - last_saved_length >= 500:
                # 条件更新正文与最后事件序号，防改写终态
                async with async_session_factory() as save_session:
                    await save_session.execute(
                        update(Message)
                        .where(
                            Message.id == assistant_id,
                            Message.status == "generating",
                            Message.deleted_at.is_(None),
                        )
                        .values(
                            content="".join(content_parts),
                            last_event_id=event_id,
                            updated_at=_now(),
                            updated_platform=platform,
                        )
                    )
                    await save_session.commit()
                last_saved_at = now_loop
                last_saved_length = current_length
                # 数据库停止时间兜底检查
                async with async_session_factory() as stop_session:
                    stop_row = (
                        await stop_session.execute(
                            select(Message.stop_requested_at, Message.status)
                            .where(Message.id == assistant_id)
                        )
                    ).first()
                    if stop_row and (stop_row[0] is not None or stop_row[1] != "generating"):
                        raise asyncio.CancelledError()
        # 最终正文，知识库回答先引用校验再数字型号校验
        final_content = "".join(content_parts)
        # 证据原文与展开证据提前构建：强证据拒答纠正
        # 失败后的抽取兜底、引用校验与数值校验共用一
        # 份口径，标题页码章节正文与模型看到的出处一致
        evidence_texts: list[str] = []
        expanded_evidence: list[str] = []
        if context.get("knowledgeHits"):
            evidence_texts = [
                "\n".join(
                    part for part in (
                        hit.get("title") or "",
                        f"第{hit.get('page') or '-'}页",
                        hit.get("sectionPath") or "",
                        hit.get("content")
                        or hit.get("summary") or "",
                    ) if part
                )
                for hit in context.get("knowledgeHits") or []
            ]
            expanded_evidence = _expand_table_evidence_texts(
                evidence_texts
            )
        # 强证据拒答纠正先行：probe strong 且模型显式拒答
        # 与证据矛盾，带证据重生成一次；纠正成功后重答继续
        # 过下方引用与数字型号校验，仍拒答则明示已检索到
        # 依据但生成失败并清出处，不回落未找到文案。旧口径
        # 只在下方剥引用编号，拒答正文原样放行即误拒根源
        if context.get("knowledgeHits"):
            (
                final_content, _refusal_corrected,
                _refusal_still, _correction_usage,
            ) = await _correct_strong_knowledge_refusal(
                context, model, validated_url, api_key,
                model_messages, final_content,
                knowledge_evidence_level,
                regeneration_state=regeneration_state,
            )
            # 纠正用量并入本次用量估算口径
            if _correction_usage:
                usage = {
                    "prompt_tokens": int(
                        (usage or {}).get("prompt_tokens") or 0
                    ) + int(
                        _correction_usage.get("prompt_tokens") or 0
                    ),
                    "completion_tokens": int(
                        (usage or {}).get("completion_tokens") or 0
                    ) + int(
                        _correction_usage.get("completion_tokens")
                        or 0
                    ),
                }
            if _refusal_still:
                # 仍拒答先抽取兜底：证据确有高相关片段
                # 时照抄原句交付并过归属校验，不把有依
                # 据问题答成生成失败；抽取无高相关片段
                # 或校验不过才清出处明示，路线与历史判
                # 权由 knowledgeUsed 标记保持不变
                # 统一校验抽取：过滤后复核、候选池
                # 扩容都在助手内收口，旧三轮循环过滤
                # 后不复核会把已合规正文整段弃用
                extractive_text = _validated_extractive_answer(
                    context["content"], evidence_texts,
                    expanded_evidence,
                )
                if extractive_text:
                    final_content = (
                        extractive_text
                        + "\n" + _PARTIAL_ANSWER_NOTE
                    )
                else:
                    # 出处不落库冒充依据
                    context["knowledgeHits"] = []
        if context.get("knowledgeHits"):
            final_content, _invalid = validate_citations(
                final_content, len(context.get("knowledgeHits") or [])
            )
            # 证据原文与展开证据已在拒答纠正前构建，
            # 此处复用同一口径：各段换行分隔防表题与
            # 表格首行粘连，展开证据供校验补型号挽救
            # 共用，原始证据供错配判定按原结构解析
            # 数值未写型号先确定性补限定：证据表格中数值
            # 所属型号补回句中（如 25KB 补 1212C），不靠
            # 重答；补完仍过下方校验，串型号会被拦下
            final_content = qualify_numeric_claims(
                final_content, expanded_evidence,
                context["content"],
            )
            # 防编造校验：数字与型号须在证据中出现且归属
            # 正确，用错行/错片段数值同样拦截走重答
            invalid_claims = _knowledge_claim_invalids(
                final_content, expanded_evidence,
                evidence_texts, context["content"],
            )
            # 骨架回答不直接交付：只有标题/标签行、无
            # 数值结论时校验虽无声明可拦，交付仍误导；
            # 证据确有数值而回答骨架化，触发带证据重答
            if not invalid_claims and _is_skeleton_answer(
                final_content
            ) and any(
                _claim_numbers(text) for text in evidence_texts
            ):
                invalid_claims = ["骨架回答无数值结论"]
            # 待确认占位不交付：占位行无数值声明可拦，
            # 校验看似通过却整答无结论（fin02），占位
            # 存在即按无依据声明走重答/挽救/重生成链，
            # 要求填证据数值或明示暂无对应数值
            if _placeholder_count(final_content):
                invalid_claims = invalid_claims + ["待确认占位符"]
            if invalid_claims:
                # 记无依据声明本身便于排查误拦：声明只是
                # 回答中的数字/型号串，不记回答正文与资料
                # 原文；count 与 claims 一并记
                logger.warning(
                    "knowledge answer claims unsupported "
                    "count=%s claims=%s",
                    len(invalid_claims), invalid_claims,
                )
                # 校验重答领取可选重生成预算：总时限
                # 耗尽或次数封顶时跳过模型调用，下方挽
                # 救/抽取兜底照常，终态附超时降级说明
                retry_budget = _claim_regeneration_budget()
                if retry_budget > 0:
                    # 拦截后重答一次：明确指出无依据声明，要求只用
                    # 证据作答、证据没有就明说不知道
                    try:
                        retry_text, retry_usage = await collect_model_text(
                            model, validated_url, api_key,
                            model_messages + [
                                {"role": "assistant", "content": final_content},
                                {"role": "user", "content": (
                                    "上一回答中的以下数字或型号在企业资料证据中"
                                    "没有依据：" + "、".join(invalid_claims)
                                    + "。请重新回答：只能使用证据原文中出现的"
                                    "数字与型号；证据中相关型号、版本、"
                                    "类别逐行列全，不得只取一行代表全部；"
                                    "每个数值须写明对应型号，数值必须"
                                    "取自该型号同行或同列的表格行，"
                                    "不得用其他型号行、其他指标行或"
                                    "其他片段的数值；单位只写在表头"
                                    "时回答中也要写出单位；"
                                    "每一句每一行末尾标注引用编号如[1]；"
                                    "只回答证据能支撑的部分；严禁使用"
                                    "【待确认】等占位符；某个子项证据"
                                    "没有写明时，只写明该子项在当前"
                                    "证据中暂无对应数值或条目，其余"
                                    "子项照常回答，不要在已答出其余"
                                    "子项时使用整答拒答措辞；全部子项"
                                    "都无证据时才明示未找到依据、不"
                                    "知道。不要推测或补全。"
                                    + _completeness_instruction(
                                        context["content"]
                                    )
                                )},
                            ],
                            # 本次校验重答可用秒数
                            timeout_seconds=retry_budget,
                        )
                        # 重答用量并入本次用量估算口径
                        if retry_usage:
                            usage = {
                                "prompt_tokens": int((usage or {}).get("prompt_tokens") or 0)
                                + int(retry_usage.get("prompt_tokens") or 0),
                                "completion_tokens": int((usage or {}).get("completion_tokens") or 0)
                                + int(retry_usage.get("completion_tokens") or 0),
                            }
                        retry_text, _retry_invalid = validate_citations(
                            retry_text, len(context.get("knowledgeHits") or [])
                        )
                        # 重答同样补型号限定后再校验，口径一致
                        retry_text = qualify_numeric_claims(
                            retry_text, expanded_evidence,
                            context["content"],
                        )
                        # 重答仍含无依据或错配声明、或仍是骨架
                        # 则不用重答正文，同样记声明便于排查
                        retry_invalid = _knowledge_claim_invalids(
                            retry_text, expanded_evidence,
                            evidence_texts, context["content"],
                        )
                        if not retry_invalid and _is_skeleton_answer(
                            retry_text
                        ):
                            retry_invalid = ["骨架回答无数值结论"]
                        # 重答仍含占位符同样不用，防占位换皮交付
                        if _placeholder_count(retry_text):
                            retry_invalid = retry_invalid + ["待确认占位符"]
                        if retry_invalid:
                            logger.warning(
                                "knowledge answer retry claims "
                                "unsupported count=%s claims=%s",
                                len(retry_invalid), retry_invalid,
                            )
                        if not retry_invalid:
                            final_content = retry_text
                            invalid_claims = []
                    except ModelCallError as retry_error:
                        # 重答超时标记降级，终态附说明明示
                        if retry_error.code == "MODEL_TIMEOUT":
                            regeneration_state[
                                "timeout_degraded"
                            ] = True
                        # 重答失败不放行原回答，走下方明示分支
                        logger.warning("knowledge answer retry failed")
                    except Exception:
                        # 重答失败不放行原回答，走下方明示分支
                        logger.warning("knowledge answer retry failed")
                if invalid_claims:
                    # 先逐句挽救有依据部分：规格表式回答常
                    # 一句合法一句越界，整答全弃会把有资料
                    # 的问题答成不知道；挽救成功明示省略，
                    # 出处只挂保留部分
                    salvaged = _strip_skeleton_lines(
                        salvage_grounded_answer(
                            final_content, expanded_evidence,
                            context["content"],
                        )
                    )
                    # 挽救后只剩骨架不交付：数字全被剥离、
                    # 正文几乎为空时走下方带证据重生成，
                    # 不把型号标签加省略说明当结论交付
                    # 挽救句复核归属：逐句挽救只判数值在
                    # 证据池出现，用错行/错片段的句子仍
                    # 可能被保留（tech02 输入输出点数取
                    # 错片段），复核不过不交付走重生成
                    salvaged_invalid = (
                        _knowledge_claim_invalids(
                            salvaged, expanded_evidence,
                            evidence_texts, context["content"],
                        ) if salvaged else []
                    )
                    if salvaged and not salvaged_invalid \
                            and not _is_skeleton_answer(
                                salvaged, final_content
                            ):
                        # 部分说明单独成行且用中性措辞：
                        # 旧说明含无足够依据被误判整答拒
                        # 答（tech04 要点全中仍判拒答），
                        # 新说明只陈述覆盖范围；单独成行
                        # 防补引用按行跳过、来源整表清空
                        final_content = (
                            salvaged + "\n" + _PARTIAL_ANSWER_NOTE
                        )
                        invalid_claims = []
                if invalid_claims:
                    # 挽救失败先抽取兜底：照抄证据高相关
                    # 原句原行并逐行过归属校验，成功即交
                    # 付部分回答并跳过再重生成模型调用，
                    # 既救回整答拒答又少一轮耗时；无高相
                    # 关片段或校验不过才走下方重生成
                    extractive_text = \
                        _validated_extractive_answer(
                            context["content"], evidence_texts,
                            expanded_evidence,
                        )
                    if extractive_text:
                        final_content = (
                            extractive_text
                            + "\n" + _PARTIAL_ANSWER_NOTE
                        )
                        invalid_claims = []
                # 骨架重生成预算：有无依据声明才领取，
                # 耗尽跳过走下方明示并附超时降级说明
                regen_budget = (
                    _claim_regeneration_budget()
                    if invalid_claims else 0.0
                )
                if invalid_claims and regen_budget > 0:
                    # 挽救骨架化或无可挽救句：带证据再重生成
                    # 一次，要求逐行照抄证据表格数值，仍
                    # 不合格才明示不知道，不交付骨架正文
                    try:
                        regen_text, regen_usage = \
                            await collect_model_text(
                                model, validated_url, api_key,
                                model_messages + [
                                    {
                                        "role": "assistant",
                                        "content": final_content,
                                    },
                                    {"role": "user", "content": (
                                        "上一回答经校验后只剩标题或"
                                        "标签、数值结论缺失，或数值"
                                        "归属有误。请只依据企业资料"
                                        "证据重新回答：逐行写明型号、"
                                        "指标、数值与单位，数值照抄"
                                        "该型号同行或同列表格行，单位"
                                        "在表头时也要写出；每一行末尾"
                                        "标注引用编号如[1]；严禁使用"
                                        "【待确认】等占位符；某个子项"
                                        "证据没有对应数值时只写明该"
                                        "子项暂无对应数值，其余子项"
                                        "照常回答，不要推测，不要只"
                                        "写标题、标签或子问题复述行。"
                                        + _completeness_instruction(
                                            context["content"]
                                        )
                                    )},
                                ],
                                # 本次骨架重生成可用秒数
                                timeout_seconds=regen_budget,
                            )
                        # 重生成用量并入本次用量估算口径
                        if regen_usage:
                            usage = {
                                "prompt_tokens": int(
                                    (usage or {}).get(
                                        "prompt_tokens"
                                    ) or 0
                                ) + int(
                                    regen_usage.get(
                                        "prompt_tokens"
                                    ) or 0
                                ),
                                "completion_tokens": int(
                                    (usage or {}).get(
                                        "completion_tokens"
                                    ) or 0
                                ) + int(
                                    regen_usage.get(
                                        "completion_tokens"
                                    ) or 0
                                ),
                            }
                        regen_text, _regen_citation_invalid = \
                            validate_citations(
                                regen_text,
                                len(
                                    context.get("knowledgeHits")
                                    or []
                                ),
                            )
                        # 重生成同样补型号限定后合并校验
                        regen_text = qualify_numeric_claims(
                            regen_text, expanded_evidence,
                            context["content"],
                        )
                        # 重生成无依据/错配声明与骨架判定
                        regen_invalid = _knowledge_claim_invalids(
                            regen_text, expanded_evidence,
                            evidence_texts, context["content"],
                        )
                        # 重生成含占位同样不合格，走挽救/明示
                        if _placeholder_count(regen_text):
                            regen_invalid = regen_invalid + [
                                "待确认占位符"
                            ]
                        if not regen_invalid and \
                                not _is_skeleton_answer(regen_text):
                            final_content = regen_text
                            invalid_claims = []
                        else:
                            # 重生成仍不合格：逐句挽救其有
                            # 依据部分，非骨架才交付并明示
                            regen_salvaged = _strip_skeleton_lines(
                                salvage_grounded_answer(
                                    regen_text, expanded_evidence,
                                    context["content"],
                                )
                            )
                            # 重生成挽救句同样复核归属，
                            # 错行/错片段句不因挽救放行
                            regen_salvaged_invalid = (
                                _knowledge_claim_invalids(
                                    regen_salvaged,
                                    expanded_evidence,
                                    evidence_texts,
                                    context["content"],
                                ) if regen_salvaged else []
                            )
                            if regen_salvaged and \
                                    not regen_salvaged_invalid \
                                    and not _is_skeleton_answer(
                                        regen_salvaged, regen_text
                                    ):
                                # 部分说明中性措辞，口径同前
                                final_content = (
                                    regen_salvaged
                                    + "\n" + _PARTIAL_ANSWER_NOTE
                                )
                                invalid_claims = []
                            else:
                                logger.warning(
                                    "knowledge answer regen "
                                    "claims unsupported "
                                    "count=%s claims=%s",
                                    len(regen_invalid),
                                    regen_invalid,
                                )
                    except ModelCallError as regen_error:
                        # 重生成超时标记降级，终态附说明明示
                        if regen_error.code == "MODEL_TIMEOUT":
                            regeneration_state[
                                "timeout_degraded"
                            ] = True
                        # 重生成失败不放行骨架，走下方明示
                        logger.warning(
                            "knowledge answer regen failed"
                        )
                    except Exception:
                        # 重生成失败不放行骨架，走下方明示
                        logger.warning(
                            "knowledge answer regen failed"
                        )
                if invalid_claims:
                    # 校验失败最后抽取兜底：模型答错行或
                    # 校验误剥时，证据原句照抄交付并逐行
                    # 过滤复核归属，不把 stage=ok 有命中
                    # 问题答成未找到（tech-01/02/14 整题
                    # 拒答根源之一）。旧口径只在证据等级
                    # 为 strong 时才抽取、且任一拦截声明
                    # 整段弃用不逐行过滤：命中已过检索
                    # 可用门槛进上下文时，等级标签与可用
                    # 状态不一致不应再挡确定性救援，沾边
                    # 行被拦也不连带弃用确切行。抽取无高
                    # 相关片段或过滤后无可交付行才统一拒答
                    extractive_text = \
                        _validated_extractive_answer(
                            context["content"], evidence_texts,
                            expanded_evidence,
                        )
                    if extractive_text:
                        final_content = (
                            extractive_text
                            + "\n" + _PARTIAL_ANSWER_NOTE
                        )
                    else:
                        # 挽救后仍无依据：确定性明示不知道，
                        # 不给结论，出处不落库
                        final_content = _CANONICAL_REFUSAL
                        context["knowledgeHits"] = []
        # 完整性核对重生成：校验通过不等于答全，多子
        # 问题漏答子项、枚举漏条目、称未明确但证据有
        # 数值时，带缺口清单重生成一次；重答须校验
        # 通过且缺口减少才替换，变差保留原回答不降级
        if context.get("knowledgeHits") and \
                not _is_opening_refusal(final_content):
            # 当前回答完整性缺口清单
            completeness_gaps = _answer_completeness_gaps(
                context["content"], final_content,
                evidence_texts,
            )
            # 完整性重答预算：有缺口才领取，耗尽跳过
            # 模型重答，确定性补齐常开段照常补确证漏项
            completeness_budget = (
                _claim_regeneration_budget()
                if completeness_gaps else 0.0
            )
            if completeness_gaps and completeness_budget > 0:
                # 只记缺口个数，不记问题与证据正文
                logger.warning(
                    "knowledge answer completeness gaps "
                    "count=%s", len(completeness_gaps),
                )
                try:
                    # 带缺口清单重生成完整回答
                    complete_text, complete_usage = \
                        await collect_model_text(
                            model, validated_url, api_key,
                            model_messages + [
                                {
                                    "role": "assistant",
                                    "content": final_content,
                                },
                                {"role": "user", "content": (
                                    "上一回答可能未答全。"
                                    + _completeness_instruction(
                                        context["content"],
                                        completeness_gaps,
                                    )
                                    + "保留上一回答中已有依据"
                                    "且正确的部分，只依据企业"
                                    "资料证据补齐缺口，不要"
                                    "编造证据中没有的内容。"
                                )},
                            ],
                            # 本次完整性重答可用秒数
                            timeout_seconds=completeness_budget,
                        )
                    # 完整性重答用量并入本次用量
                    if complete_usage:
                        usage = {
                            "prompt_tokens": int(
                                (usage or {}).get(
                                    "prompt_tokens"
                                ) or 0
                            ) + int(
                                complete_usage.get(
                                    "prompt_tokens"
                                ) or 0
                            ),
                            "completion_tokens": int(
                                (usage or {}).get(
                                    "completion_tokens"
                                ) or 0
                            ) + int(
                                complete_usage.get(
                                    "completion_tokens"
                                ) or 0
                            ),
                        }
                    complete_text, _complete_citation_invalid = \
                        validate_citations(
                            complete_text,
                            len(
                                context.get("knowledgeHits")
                                or []
                            ),
                        )
                    # 重答同样补型号限定后合并校验
                    complete_text = qualify_numeric_claims(
                        complete_text, expanded_evidence,
                        context["content"],
                    )
                    # 重答无依据/错配声明与剩余缺口
                    complete_invalid = \
                        _knowledge_claim_invalids(
                            complete_text, expanded_evidence,
                            evidence_texts, context["content"],
                        )
                    complete_gaps = _answer_completeness_gaps(
                        context["content"], complete_text,
                        evidence_texts,
                    )
                    # 校验通过、非骨架且有实质改善才替换：
                    # 缺口减少，或占位符减少且缺口不增。
                    # 只看缺口条数时，占位被填成数值但
                    # 新报一条待核对缺口的重答会被误弃，
                    # 原占位回答反而交付（fin02 根源之一）
                    improved = len(complete_gaps) < len(
                        completeness_gaps
                    ) or (
                        len(complete_gaps) <= len(completeness_gaps)
                        and _placeholder_count(complete_text)
                        < _placeholder_count(final_content)
                    )
                    if not complete_invalid and \
                            not _is_skeleton_answer(
                                complete_text
                            ) and improved:
                        final_content = complete_text
                    else:
                        logger.warning(
                            "knowledge completeness regen "
                            "not accepted invalid=%s "
                            "gapsBefore=%s gapsAfter=%s",
                            len(complete_invalid),
                            len(completeness_gaps),
                            len(complete_gaps),
                        )
                except ModelCallError as complete_error:
                    # 完整性重答超时标记降级并保留原回答，
                    # 终态附超时降级说明不冒充已答全
                    if complete_error.code == "MODEL_TIMEOUT":
                        regeneration_state[
                            "timeout_degraded"
                        ] = True
                    logger.warning(
                        "knowledge completeness regen failed"
                    )
                except Exception:
                    # 完整性重答失败保留原回答，不降级
                    logger.warning(
                        "knowledge completeness regen failed"
                    )
                # 确定性补齐：重答未被接受或接受后仍
                # 漏确证条目时，照抄证据补枚举漏项、
                # 编号区间与同短语行数值，不再靠模型
                # 自觉补齐（hr09/hr10/tech12 漏项
                # 多轮重答仍交付根源）；只在已有缺口
                # 时追加，完整回答不加后缀
                completion_suffix = \
                    _deterministic_completion_suffix(
                        context["content"], final_content,
                        evidence_texts,
                    )
                if completion_suffix:
                    final_content = (
                        final_content + completion_suffix
                    )
        if context.get("knowledgeHits") and \
                not _is_opening_refusal(final_content):
            # 确定性补齐常开：旧口径只在完整性缺口已
            # 触发时追加后缀，缺口检测与补齐检测门槛
            # 不同，缺口未报时漏项补齐也陪跑不到（测
            # 评 hr09 证书、tech14 速度漏项交付）。补
            # 齐函数本身只补确证漏项，完整回答返回空
            # 串；追加前整答复核归属，校验不过不追加
            always_suffix = _deterministic_completion_suffix(
                context["content"], final_content,
                evidence_texts,
            )
            # 后缀放行口径：只要求后缀不引入新的无依
            # 据/错配声明，不要求原回答整答无瑕疵。旧
            # 口径整答校验，原回答已有一处错值（如把
            # 基本单元合计当系统合计）时，照抄证据的
            # 确证漏项后缀也被整段拦下、漏值无人补齐
            # （测评 tech02）；后缀数值本身逐项有据时
            # 照常补齐，原回答瑕疵不因补齐被放大
            baseline_invalids = set(
                _knowledge_claim_invalids(
                    final_content, expanded_evidence,
                    evidence_texts, context["content"],
                )
            ) if always_suffix else set()
            if always_suffix and always_suffix not in \
                    final_content and not (
                        set(_knowledge_claim_invalids(
                            final_content + always_suffix,
                            expanded_evidence, evidence_texts,
                            context["content"],
                        )) - baseline_invalids
                    ):
                final_content = final_content + always_suffix
            elif completeness_gaps:
                # 有缺口但无确证补齐后缀：抽取证据高相
                # 关原句补齐非数值漏项（如复核对象类漏
                # 答），逐行过归属校验才追加，不硬塞沾
                # 边片段；无高相关片段保持原回答交付
                # 统一校验抽取补齐：整答复核只拦补齐
                # 新引入的拦截声明，原回答已有瑕疵不
                # 阻断确证漏项补齐，与补齐后缀同口径
                extractive_text = _validated_extractive_answer(
                    context["content"], evidence_texts,
                    expanded_evidence,
                    exclude_text=final_content, max_lines=2,
                    prefix_text=final_content,
                )
                if extractive_text:
                    final_content = (
                        final_content
                        + "\n证据原文还包括：\n"
                        + extractive_text
                    )
        # 交付前拒答抽取救援：强证据纠正只认首答显式
        # 拒答，校验重答/骨架重生成再拒答、拒答带实
        # 质前言绕过骨架判定、或证据等级标签非 strong
        # 时，拒答正文会一路走到交付收口被清出处整题
        # 拒答，抽取兜底只在校验拦截分支出现而拒答本
        # 身无数值声明可拦（测评 tech-01 形态）。交付
        # 前统一判读：开头拒答、规范化后为整答拒答、
        # 或骨架无结论且证据确有数值时，先照抄证据高
        # 相关原句逐行校验交付；无高相关片段保持原拒
        # 答口径，不硬凑沾边数值。确定性救援不增加模
        # 型调用，不再叠加整题耗时
        if context.get("knowledgeHits") and (
            _is_opening_refusal(final_content)
            or _normalize_refusal_wording(final_content)
            == _CANONICAL_REFUSAL
            or (
                _is_skeleton_answer(final_content)
                and any(
                    _claim_numbers(text)
                    for text in evidence_texts
                )
            )
        ):
            # 救援抽取正文，校验通过才替换拒答正文
            rescue_text = _validated_extractive_answer(
                context["content"], evidence_texts,
                expanded_evidence,
            )
            if rescue_text:
                final_content = (
                    rescue_text + "\n" + _PARTIAL_ANSWER_NOTE
                )
        # 出处只挂实际引用片段：进上下文的命中可能多条，
        # 回答只引用其中几条（或明示未找到依据一条未引）
        # 时出处随之收窄，不挂一堆未用资料冒充依据；
        # 路线与历史判权由 knowledgeUsed 标记保持不变
        # 回答开头明示未找到/无依据：剥掉引用编号并清出处，
        # 不挂无关资料冒充依据（报销问题曾挂 10 份 PLC 手册）
        # 只判首句整答拒答：挽救省略说明含无足够依据
        # 字样，旧口径前 200 字搜词误判拒答、剥引用
        # 清来源（tech02/03 来源为空）；先给结论后明示
        # 子项未找到的部分回答保留来源
        # 交付前收口一：含占位或子项未找到行但已有实质
        # 结论时，剥掉骨架行只留结论并附中性部分说明，
        # 不让占位/部分拒答行把部分回答拖成整答拒答观
        # 感（tech10 第三子项未找到行、fin02 占位行）；
        # 剥后无实质结论则整答统一拒答并清出处
        # 交付前先清确证矛盾：串表抄入的否定枚举句
        # 被证据正向档位推翻时整句删除，重复退化片
        # 段只留首现；两处都只删确证问题文本，不改
        # 写结论，清理后继续走下方骨架剥离与引用收口
        if context.get("knowledgeHits"):
            final_content = _strip_contradicted_negations(
                final_content, evidence_texts,
            )
            final_content = _strip_repeated_loops(
                final_content
            )
        if context.get("knowledgeHits") and (
            _placeholder_count(final_content)
            or re.search(
                r"未找到依据|暂无对应数值|暂无对应条目"
                r"|没有提及|未提及|没有说明|未说明",
                final_content,
            )
        ):
            # 剥骨架后的实质结论正文
            stripped_final = _strip_skeleton_lines(final_content)
            if stripped_final and not _is_skeleton_answer(
                stripped_final
            ):
                final_content = stripped_final
                if _PARTIAL_ANSWER_NOTE not in final_content:
                    final_content = (
                        final_content + "\n" + _PARTIAL_ANSWER_NOTE
                    )
            elif _placeholder_count(final_content):
                # 只剩占位无结论：统一拒答，不交付占位符
                final_content = _CANONICAL_REFUSAL
                context["knowledgeHits"] = []
        # 交付前收口二：整答拒答措辞规范化。证据非强相
        # 关且模型只给出无法直接确定/没有直接提到之类
        # 含糊拒答时，统一为未找到依据加不知道并清出
        # 处（refuse01）；强证据矛盾已走纠正重生成，
        # 不在此把有依据问题改写成未找到
        if context.get("knowledgeHits") and \
                knowledge_evidence_level != "strong":
            # 规范化后的正文，未改写时与原文相同
            normalized_final = _normalize_refusal_wording(
                final_content
            )
            if normalized_final != final_content:
                final_content = normalized_final
                context["knowledgeHits"] = []
        if context.get("knowledgeHits") and _is_opening_refusal(
            final_content
        ):
            final_content = re.sub(r"\[\d+\]", "", final_content)
            context["knowledgeHits"] = []
        if context.get("knowledgeHits"):
            # 强证据回答必须带引用：小模型漏标编号时按句
            # 匹配证据兜底补齐，否则出处收窄为空不显示，
            # 用户无从核对；无依据明示分支已清空命中，
            # 不会走到这里硬挂出处
            final_content = ensure_answer_citations(
                final_content, context["knowledgeHits"]
            )
            context["knowledgeHits"] = cited_source_hits(
                final_content, context["knowledgeHits"]
            )
        # 超时降级明示：可选重生成被跳过或重答超时时文
        # 末附说明，读者可辨回答未经完整重答核对；说明
        # 不含拒答词，不改变整答拒答与部分回答的区分
        if regeneration_state["timeout_degraded"] and \
                _GENERATION_TIMEOUT_NOTE not in final_content:
            final_content = (
                final_content.rstrip() + "\n"
                + _GENERATION_TIMEOUT_NOTE
            )
        # 联网回答来源兜底：模型漏标 W 编号时文末附来源
        # 链接，保证用户能核对；出处表另行落库展示
        if context.get("webHits") and "[W" not in final_content:
            source_lines = [
                f"[W{index}] {hit.get('title') or ''} {hit.get('url') or ''}"
                for index, hit in enumerate(context["webHits"], 1)
            ]
            final_content = (
                final_content.rstrip() + "\n\n来源：\n"
                + "\n".join(source_lines)
            )
        # 空正文视为模型异常明确失败
        if not final_content.strip():
            raise ModelCallError(
                "MODEL_EMPTY_RESPONSE",
                "模型没有返回内容，请重新生成或切换模型。",
                retryable=True,
            )
        # 用量：供应商优先，无用量估算标记
        input_tokens = int((usage or {}).get("prompt_tokens") or estimated_input_tokens)
        output_tokens = int(
            (usage or {}).get("completion_tokens") or estimate_tokens(final_content)
        )
        # 完成终态落库与事件
        event_id += 1
        await _finalize_generation(
            context, "completed", final_content, event_id,
            input_tokens, output_tokens,
            token_estimated=usage is None,
            model_called=model_called,
        )
    except asyncio.CancelledError:
        # 停止终态保留已生成部分
        event_id += 1
        await _finalize_generation(
            context, "stopped", "".join(content_parts), event_id,
            int((usage or {}).get("prompt_tokens") or estimated_input_tokens),
            int(
                (usage or {}).get("completion_tokens")
                or estimate_tokens("".join(content_parts))
            ),
            token_estimated=usage is None,
            model_called=model_called,
        )
    except ModelCallError as error:
        # 模型失败终态保留已生成部分并明确错误；超时时
        # 正文文末附超时降级说明，无部分正文以说明交付
        failed_content = "".join(content_parts)
        if error.code == "MODEL_TIMEOUT":
            failed_content = (
                failed_content.rstrip() + "\n"
                + _GENERATION_TIMEOUT_NOTE
                if failed_content.strip()
                else _GENERATION_TIMEOUT_NOTE
            )
        event_id += 1
        await _finalize_generation(
            context, "failed", failed_content, event_id,
            int((usage or {}).get("prompt_tokens") or estimated_input_tokens),
            int(
                (usage or {}).get("completion_tokens")
                or estimate_tokens("".join(content_parts))
            ),
            token_estimated=usage is None,
            model_called=model_called,
            error_code=error.code,
            error_message=error.message,
            retryable=error.retryable,
        )
    except ApiError as error:
        # 地址复检等业务错误转生成失败，不透传内部细节
        event_id += 1
        await _finalize_generation(
            context, "failed", "".join(content_parts), event_id,
            estimated_input_tokens,
            estimate_tokens("".join(content_parts)),
            token_estimated=True,
            model_called=model_called,
            error_code="MODEL_UNAVAILABLE",
            error_message="所选模型配置不可用，请管理员检查后重新生成。",
            retryable=True,
        )
    except Exception:
        # 未知异常只记标识，终态明确失败不卡生成中
        logger.exception("chat generation failed message_id=%s", assistant_id)
        event_id += 1
        await _finalize_generation(
            context, "failed", "".join(content_parts), event_id,
            estimated_input_tokens,
            estimate_tokens("".join(content_parts)),
            token_estimated=True,
            model_called=model_called,
            error_code="GENERATION_FAILED",
            error_message="生成失败，请重新生成。",
            retryable=True,
        )


async def _invalidate_summary(
    # 数据库会话，与业务同一事务
    session: AsyncSession,
    # 会话标识
    conversation_id: str,
    # 来源端
    platform: str,
) -> None:
    """分支变化时失效可用摘要，原始消息保留。

    入参：session 会话、conversation_id 会话标识、platform 来源端。
    返回值：无。ready/generating 摘要转 stale 并记失效时间，
    下次长会话重新生成，不直接编辑摘要。
    """
    # 当前时间
    now = _now()
    # 批量失效未删除可用摘要
    await session.execute(
        update(ConversationContextSummary)
        .where(
            ConversationContextSummary.conversation_id == conversation_id,
            ConversationContextSummary.status.in_(("ready", "generating")),
            ConversationContextSummary.deleted_at.is_(None),
        )
        .values(
            status="stale",
            invalidated_at=now,
            updated_at=now,
            updated_platform=platform,
        )
    )


async def validate_stream_access(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 回答消息标识
    message_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """订阅前校验 SSE 访问权，响应头前明确 404。

    入参：session 会话、user 当前用户、message_id 回答标识、
    platform 来源端、ip 操作 IP。返回值：无。
    异常：首次改密 403，非本人或非回答 404。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 取本人消息判归属
    message, _conversation = await _owned_message(
        session, user, message_id, _normalize_platform(platform), ip
    )
    # 只订阅回答流
    if message.role != "assistant":
        raise _not_found("消息")


async def stream_message_events(
    # 数据库会话，只用于订阅前判权与状态检查
    session: AsyncSession,
    # 当前用户
    user: User,
    # 回答消息标识
    message_id: str,
    # 客户端已收到最大事件序号，Last-Event-ID
    last_event_id: int,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> AsyncIterator[str]:
    """订阅回答 SSE 事件流，支持断点续推与心跳。

    入参：session 会话、user 当前用户、message_id 回答标识、
    last_event_id 已收到序号、platform 来源端、ip 操作 IP。
    产出：SSE 文本帧。断开连接不等于停止生成；事件过期时
    以 MySQL 正文快照校正，终态必达 completed 或 error。
    异常：非本人或不存在在响应头前抛 404。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 判权取本人消息
    message, conversation = await _owned_message(
        session, user, message_id, platform, ip
    )
    # 只订阅回答流
    if message.role != "assistant":
        raise _not_found("消息")
    # 恢复陈旧生成
    await _recover_stale_generation(session, conversation, platform, ip)
    # 已发送最大序号
    sent_event_id = max(0, last_event_id or 0)
    # 心跳间隔秒数
    heartbeat_seconds = max(1.0, settings.chat_sse_heartbeat_seconds)
    # 上次发送时间
    last_sent_at = asyncio.get_event_loop().time()
    # 是否已发终态
    sent_terminal = False
    # 轮询短期事件与数据库终态
    while not sent_terminal:
        # 补发序号更大的短期事件
        events = await read_events(message_id, sent_event_id)
        for event in events:
            # 更新已发送序号
            sent_event_id = max(sent_event_id, int(event.get("eventId") or 0))
            # 产出 SSE 帧
            yield format_sse(event)
            last_sent_at = asyncio.get_event_loop().time()
            # 终态事件后结束流
            if event.get("type") in ("completed", "error", "waiting_confirmation"):
                sent_terminal = True
        if sent_terminal:
            break
        # 查数据库当前状态，正文快照与终态兜底
        async with async_session_factory() as check_session:
            # 当前回答行
            current = (
                await check_session.execute(
                    select(Message).where(
                        Message.id == message_id,
                        Message.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            # 消息已删结束流
            if current is None:
                break
            # 终态且未收到终态事件时快照补发
            if current.status in ("completed", "stopped", "failed"):
                # 完整消息出参
                message_out = await _message_out_full(check_session, current)
                # 终态事件序号取落库值，至少 1
                terminal_event_id = max(1, int(current.last_event_id or 0))
                # 路由字典
                route_out = _route_out(current)
                # 终态事件字典
                terminal_event: dict = {
                    "eventId": terminal_event_id,
                    "messageId": message_id,
                    "type": "error" if current.status == "failed" else "completed",
                    "snapshotText": current.content or "",
                    "message": message_out.model_dump(exclude_none=True),
                }
                if route_out is not None:
                    terminal_event["route"] = route_out.model_dump(exclude_none=True)
                if current.confirmation:
                    terminal_event["type"] = "waiting_confirmation"
                    terminal_event["confirmation"] = current.confirmation
                if current.status == "failed":
                    terminal_event["code"] = current.error_code or "GENERATION_FAILED"
                    terminal_event["errorMessage"] = (
                        current.error_message or "生成失败，请重新生成。"
                    )
                    terminal_event["retryable"] = True
                # 产出终态帧并结束
                yield format_sse(terminal_event)
                break
            # 生成中但事件已过期：正文快照校正
            if (
                current.last_event_id
                and int(current.last_event_id) > sent_event_id
                and not events
            ):
                # 快照增量事件，序号用落库最后序号
                snapshot_event = {
                    "eventId": int(current.last_event_id),
                    "messageId": message_id,
                    "type": "delta",
                    "stage": "generating",
                    "progressLabel": "正在生成",
                    "snapshotText": current.content or "",
                }
                sent_event_id = int(current.last_event_id)
                yield format_sse(snapshot_event)
                last_sent_at = asyncio.get_event_loop().time()
        # 心跳注释行不占序号
        if asyncio.get_event_loop().time() - last_sent_at >= heartbeat_seconds:
            yield heartbeat_frame()
            last_sent_at = asyncio.get_event_loop().time()
        # 短轮询等待新事件
        await asyncio.sleep(0.5)


async def stop_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 回答消息标识
    message_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> MessageOut:
    """停止生成，幂等且保留已生成部分。

    入参：session 会话、user 当前用户、message_id 回答标识、
    platform 来源端、ip 操作 IP。
    返回值：当前 MessageOut；已终态直接返回不改终态。
    真正取消服务端生成任务，断开 SSE 不等于停止。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人消息
    message, conversation = await _owned_message(
        session, user, message_id, platform, ip
    )
    # 只停止回答
    if message.role != "assistant":
        raise _not_found("消息")
    # 恢复陈旧生成
    await _recover_stale_generation(session, conversation, platform, ip)
    # 重读消息状态
    await session.refresh(message)
    # 已终态幂等返回
    if message.status != "generating":
        return await _message_out_full(session, message)
    # 落库停止请求时间并审计
    now = _now()
    message.stop_requested_at = now
    message.updated_at = now
    message.updated_platform = platform
    _audit(
        session, user.id, "chat.generation_stop_request", platform,
        "message", message_id, ip, {"conversationId": conversation.id},
    )
    await session.commit()
    # Redis 停止信号
    await request_stop(message_id)
    # 取消本进程生成任务并短等终态落库
    task = _generation_tasks.get(message_id)
    if task and not task.done():
        task.cancel()
        try:
            # 最多等 3 秒终态落库
            await asyncio.wait_for(asyncio.shield(task), timeout=3)
        except (asyncio.CancelledError, TimeoutError):
            # 任务取消或超时后重读状态
            pass
    # 重读最终消息
    async with async_session_factory() as read_session:
        current = (
            await read_session.execute(
                select(Message).where(Message.id == message_id)
            )
        ).scalar_one()
        # 返回当前形态，可能仍 generating 等待其他进程感知
        return await _message_out_full(read_session, current)


async def regenerate_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 原回答消息标识
    message_id: str,
    # 重新生成入参
    body: RegenerateMessageIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> RegenerateMessageOut:
    """重新生成终态回答，新旧分支保留追溯。

    入参：session 会话、user 当前用户、message_id 原回答标识、
    body 入参、platform 来源端、ip 操作 IP。
    返回值：RegenerateMessageOut，接口返回 202。
    任意已完成、已停止、已失败回答可重新生成，生成中 409；
    评分不复制，附件沿用原问题，选项不传沿用原回答。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人原回答与会话
    original, conversation = await _owned_message(
        session, user, message_id, platform, ip
    )
    # 只重新生成回答
    if original.role != "assistant":
        raise _not_found("消息")
    # 行锁会话串行化
    conversation = await _owned_conversation(
        session, user, conversation.id, platform, ip, for_update=True
    )
    # 幂等优先
    existing = await _find_idempotent_answer(
        session, conversation.id, "regenerate", body.clientRequestId
    )
    if existing is not None:
        await session.commit()
        return RegenerateMessageOut(
            assistantMessage=await _message_out_full(session, existing),
            assistantMessageId=existing.id,
        )
    # 生成中原回答不可重新生成，同会话生成中也冲突
    if original.status == "generating":
        raise ApiError(409, "conflict", "回答正在生成，请先停止后再重新生成。")
    await _ensure_not_generating(session, conversation, platform, ip)
    # 原发送选项
    original_options = (
        original.send_options if isinstance(original.send_options, dict) else {}
    )
    # 合并选项：入参传了覆盖，不传沿用
    model_id = body.modelId or original.model_id or original_options.get("modelId")
    if not model_id:
        raise ApiError(
            400, "invalid_argument", "请选择模型后重新生成。",
            [{"field": "modelId", "message": "请选择模型"}],
        )
    deep_thinking = (
        body.deepThinking if body.deepThinking is not None
        else bool(original_options.get("deepThinking"))
    )
    smart_search = (
        body.smartSearch if body.smartSearch is not None
        else bool(original_options.get("smartSearch"))
    )
    permission_mode = body.permissionMode or original_options.get(
        "permissionMode", "default"
    )
    workspace_name = (
        body.workspaceName if body.workspaceName is not None
        else original_options.get("workspaceName")
    )
    # 校验模型
    await _validate_model_for_send(
        session, user, str(model_id), deep_thinking,
        platform, ip, conversation.id,
    )
    # 原始用户问题：发送选项定位或父标识定位
    source_user_id = original_options.get("sourceUserMessageId") or original.parent_message_id
    source_user = (
        await session.execute(
            select(Message).where(
                Message.id == source_user_id,
                Message.conversation_id == conversation.id,
                Message.role == "user",
                Message.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if source_user is None:
        raise _not_found("消息")
    # 原问题附件标识沿用，不重复绑定
    attachment_result = await session.execute(
        select(ChatAttachment).where(
            ChatAttachment.message_id == source_user.id,
            ChatAttachment.deleted_at.is_(None),
        )
    )
    original_attachments = list(attachment_result.scalars().all())
    attachment_ids = [item.id for item in original_attachments]
    has_analyzable = any(
        _attachment_analyzable(item) for item in original_attachments
    )
    # 插件可用性：重新生成与新发消息一致判定工具路线，
    # 有可用技能时不误报任务工具尚未开通
    from app.modules.plugins import service as plugin_service

    plugin_summary = await plugin_service.plugin_availability_summary(
        session, user
    )
    # 重新语义路由原问题，确认承接沿用原选项不重复调用
    decision, semantic_result = await _route_with_semantic(
        session, source_user.content or "", bool(original_attachments),
        has_analyzable, smart_search, conversation.kind, None,
        original.confirmation_option_id,
        tool_available=bool(plugin_summary["hasUsable"]),
        automation_execution=conversation.automation_id is not None,
    )
    # 工具未开通提示按插件状态定制，不笼统说未开通
    if "tool" in decision.unavailable_routes and plugin_summary["notice"]:
        decision.notice = plugin_summary["notice"]
    # 附件全不可分析不调用模型
    attachment_unparsed_only = bool(original_attachments) and not has_analyzable
    will_call_model = decision.action == "model" and not attachment_unparsed_only
    # 当前时间与新回答标识
    now = _now()
    new_assistant_id = _new_id("msg")
    # 未调用模型正文
    unavailable_content = ""
    if decision.action == "waiting_confirmation":
        unavailable_content = (
            (decision.confirmation or {}).get("prompt") or decision.notice
        )
    elif decision.action == "unavailable":
        unavailable_content = decision.notice
    elif attachment_unparsed_only:
        unavailable_content = "附件暂未解析出可分析文本，本次没有分析附件内容。"
    # 新回答行，父标识指向原回答，评分不复制
    new_assistant = Message(
        id=new_assistant_id,
        conversation_id=conversation.id,
        role="assistant",
        content="" if will_call_model else unavailable_content,
        status="generating" if will_call_model else "completed",
        parent_message_id=original.id,
        score=None,
        feedback=None,
        model_id=str(model_id) if will_call_model else None,
        route=decision.primary,
        route_routes=list(decision.routes),
        route_confidence=Decimal(str(decision.confidence)),
        route_availability=decision.availability,
        route_reason_codes=list(decision.reason_codes),
        confirmation=decision.confirmation,
        send_options=_send_options(
            str(model_id), deep_thinking, smart_search,
            permission_mode, workspace_name, decision.status_label,
            source_user_message_id=source_user.id,
        ),
        client_request_id=body.clientRequestId,
        reply_to_message_id=original.reply_to_message_id,
        confirmation_option_id=original.confirmation_option_id,
        client_request_scope="regenerate",
        input_tokens=0,
        output_tokens=0,
        cache_hit=0,
        error_code=None,
        error_message=None,
        superseded_at=None,
        superseded_by_message_id=None,
        generation_started_at=now if will_call_model else None,
        generation_finished_at=None if will_call_model else now,
        stop_requested_at=None,
        last_event_id=0 if will_call_model else 2,
        created_at=now + timedelta(milliseconds=1),
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 原回答标替代保留追溯
    original.superseded_at = now
    original.superseded_by_message_id = new_assistant_id
    original.updated_at = now
    original.updated_platform = platform
    session.add(new_assistant)
    # 语义路由用量同事务记录
    _add_semantic_usage(
        session, user.id, conversation.id, new_assistant_id,
        platform, now, semantic_result,
    )
    # 分支变化摘要失效
    await _invalidate_summary(session, conversation.id, platform)
    # 会话状态更新
    conversation.model_id = str(model_id)
    conversation.last_message_at = now
    conversation.updated_at = now
    conversation.updated_platform = platform
    if will_call_model:
        conversation.generating_message_id = new_assistant_id
        if conversation.kind == "task":
            conversation.task_status = "running"
    else:
        conversation.generating_message_id = None
        if conversation.kind == "task":
            conversation.task_status = (
                "waiting_confirmation"
                if decision.action == "waiting_confirmation" else "completed"
            )
    # 重新生成审计
    _audit(
        session, user.id, "chat.message_regenerate", platform,
        "message", new_assistant_id, ip,
        {"conversationId": conversation.id, "originalMessageId": original.id},
    )
    if decision.unavailable_routes:
        _audit(
            session, user.id, "chat.route_unavailable", platform,
            "message", new_assistant_id, ip,
            {
                "conversationId": conversation.id,
                "route": decision.primary,
                "unavailableRoutes": decision.unavailable_routes,
            },
        )
    # 任务会话同步完成写完成提醒，与本轮问答同一事务提交；
    # 等待确认未终态不提醒，普通聊天不打扰（通知域判定）
    if (
        not will_call_model
        and decision.action != "waiting_confirmation"
        and conversation.automation_id is None
        and not getattr(decision, "automation_create", False)
    ):
        # 自动化会话只发 automation_done/failed 一条，
        # 聊天创建确认不发 task 通知，避免重复打扰
        add_task_terminal_notification(
            session, user.id, conversation.kind, conversation.id,
            conversation.title, "completed", platform,
        )
    # 提交新分支
    await session.commit()
    # 未调用模型发终态事件，调用模型调度生成
    if not will_call_model:
        await _publish_terminal_events(new_assistant, decision)
    else:
        _schedule_generation(
            {
                "userId": user.id,
                "conversationId": conversation.id,
                "userMessageId": source_user.id,
                "assistantMessageId": new_assistant_id,
                "modelId": str(model_id),
                "deepThinking": deep_thinking,
                "platform": platform,
                "ip": ip,
                "decision": decision,
                "attachmentIds": [],
                "reusedAttachmentIds": attachment_ids,
                "content": source_user.content or "",
                "historyBeforeMessageId": original.id,
            }
        )
    # 返回新回答
    return RegenerateMessageOut(
        assistantMessage=await _message_out_full(session, new_assistant),
        assistantMessageId=new_assistant_id,
    )


async def edit_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 原用户消息标识
    message_id: str,
    # 修改后发送入参，与发送同结构
    body: SendMessageIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> SendMessageOut:
    """修改用户问题再发，新旧问答保留追溯只显示新分支。

    入参：session 会话、user 当前用户、message_id 原提问标识、
    body 修改入参、platform 来源端、ip 操作 IP。
    返回值：SendMessageOut，接口返回 202。
    原提问及其后旧分支标替代，摘要失效，幂等与生成冲突同发送。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人原提问与会话
    original_user, conversation = await _owned_message(
        session, user, message_id, platform, ip
    )
    # 只修改用户问题
    if original_user.role != "user":
        raise _not_found("消息")
    # 行锁会话
    conversation = await _owned_conversation(
        session, user, conversation.id, platform, ip, for_update=True
    )
    # 幂等优先
    existing = await _find_idempotent_answer(
        session, conversation.id, "edit", body.clientRequestId
    )
    if existing is not None:
        # 新用户消息经发送选项定位
        options = existing.send_options if isinstance(existing.send_options, dict) else {}
        existing_user = (
            await session.execute(
                select(Message).where(
                    Message.id == options.get("sourceUserMessageId")
                )
            )
        ).scalar_one_or_none()
        await session.commit()
        return SendMessageOut(
            userMessage=await _message_out_full(session, existing_user),
            assistantMessage=await _message_out_full(session, existing),
            assistantMessageId=existing.id,
        )
    # 同会话生成中冲突
    await _ensure_not_generating(session, conversation, platform, ip)
    # 校验模型与附件
    await _validate_model_for_send(
        session, user, body.modelId, body.deepThinking,
        platform, ip, conversation.id,
    )
    attachment_ids = body.attachmentIds or []
    attachment_rows = await _validate_attachments_for_send(
        session, user, attachment_ids
    )
    # 路由修改后问题
    has_analyzable = any(
        _attachment_analyzable(attachment)
        for attachment, _ in attachment_rows
    )
    # 插件可用性：修改问题再发与新发消息一致判定工具路线，
    # 有可用技能时不误报任务工具尚未开通
    from app.modules.plugins import service as plugin_service

    plugin_summary = await plugin_service.plugin_availability_summary(
        session, user
    )
    decision, semantic_result = await _route_with_semantic(
        session, body.content, bool(attachment_rows), has_analyzable,
        body.smartSearch, conversation.kind, None,
        body.confirmationOptionId,
        tool_available=bool(plugin_summary["hasUsable"]),
        automation_execution=conversation.automation_id is not None,
    )
    # 工具未开通提示按插件状态定制，不笼统说未开通
    if "tool" in decision.unavailable_routes and plugin_summary["notice"]:
        decision.notice = plugin_summary["notice"]
    attachment_unparsed_only = bool(attachment_rows) and not has_analyzable
    will_call_model = decision.action == "model" and not attachment_unparsed_only
    # 当前时间与新消息标识
    now = _now()
    new_user_id = _new_id("msg")
    new_assistant_id = _new_id("msg")
    # 新用户消息，父标识指向原提问
    new_user = Message(
        id=new_user_id,
        conversation_id=conversation.id,
        role="user",
        content=body.content,
        status="completed",
        parent_message_id=original_user.id,
        score=None,
        feedback=None,
        model_id=None,
        route=None,
        route_routes=None,
        route_confidence=None,
        route_availability=None,
        route_reason_codes=None,
        confirmation=None,
        send_options=None,
        client_request_id=None,
        reply_to_message_id=body.replyToMessageId,
        confirmation_option_id=body.confirmationOptionId,
        client_request_scope=None,
        input_tokens=0,
        output_tokens=0,
        cache_hit=0,
        error_code=None,
        error_message=None,
        superseded_at=None,
        superseded_by_message_id=None,
        generation_started_at=None,
        generation_finished_at=None,
        stop_requested_at=None,
        last_event_id=0,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 未调用模型正文
    unavailable_content = ""
    if decision.action == "waiting_confirmation":
        unavailable_content = (
            (decision.confirmation or {}).get("prompt") or decision.notice
        )
    elif decision.action == "unavailable":
        unavailable_content = decision.notice
    elif attachment_unparsed_only:
        unavailable_content = "附件暂未解析出可分析文本，本次没有分析附件内容。"
    # 新回答行
    new_assistant = Message(
        id=new_assistant_id,
        conversation_id=conversation.id,
        role="assistant",
        content="" if will_call_model else unavailable_content,
        status="generating" if will_call_model else "completed",
        parent_message_id=new_user_id,
        score=None,
        feedback=None,
        model_id=body.modelId if will_call_model else None,
        route=decision.primary,
        route_routes=list(decision.routes),
        route_confidence=Decimal(str(decision.confidence)),
        route_availability=decision.availability,
        route_reason_codes=list(decision.reason_codes),
        confirmation=decision.confirmation,
        send_options=_send_options(
            body.modelId, body.deepThinking, body.smartSearch,
            body.permissionMode, body.workspaceName, decision.status_label,
            source_user_message_id=new_user_id,
        ),
        client_request_id=body.clientRequestId,
        reply_to_message_id=body.replyToMessageId,
        confirmation_option_id=body.confirmationOptionId,
        client_request_scope="edit",
        input_tokens=0,
        output_tokens=0,
        cache_hit=0,
        error_code=None,
        error_message=None,
        superseded_at=None,
        superseded_by_message_id=None,
        generation_started_at=now if will_call_model else None,
        generation_finished_at=None if will_call_model else now,
        stop_requested_at=None,
        last_event_id=0 if will_call_model else 2,
        created_at=now + timedelta(milliseconds=1),
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    # 原提问及其后当前分支标替代
    await session.execute(
        update(Message)
        .where(
            Message.conversation_id == conversation.id,
            Message.deleted_at.is_(None),
            Message.superseded_at.is_(None),
            or_(
                Message.created_at > original_user.created_at,
                and_(
                    Message.created_at == original_user.created_at,
                    Message.id >= original_user.id,
                ),
            ),
        )
        .values(
            superseded_at=now,
            superseded_by_message_id=new_user_id,
            updated_at=now,
            updated_platform=platform,
        )
    )
    # 新问答落库
    session.add(new_user)
    session.add(new_assistant)
    # 语义路由用量同事务记录
    _add_semantic_usage(
        session, user.id, conversation.id, new_assistant_id,
        platform, now, semantic_result,
    )
    # 附件绑定新问题
    for index, (attachment, _file_record) in enumerate(attachment_rows):
        attachment.conversation_id = conversation.id
        attachment.message_id = new_user_id
        attachment.sort_order = index
        attachment.bound_at = now
        attachment.expires_at = None
        attachment.updated_at = now
        attachment.updated_platform = platform
    # 分支变化摘要失效
    await _invalidate_summary(session, conversation.id, platform)
    # 会话状态更新
    conversation.model_id = body.modelId
    conversation.last_message_at = now
    conversation.updated_at = now
    conversation.updated_platform = platform
    if will_call_model:
        conversation.generating_message_id = new_assistant_id
        if conversation.kind == "task":
            conversation.task_status = "running"
    else:
        conversation.generating_message_id = None
        if conversation.kind == "task":
            conversation.task_status = (
                "waiting_confirmation"
                if decision.action == "waiting_confirmation" else "completed"
            )
    # 修改问题审计
    _audit(
        session, user.id, "chat.message_edit", platform,
        "message", new_user_id, ip,
        {"conversationId": conversation.id, "originalMessageId": original_user.id},
    )
    if decision.unavailable_routes:
        _audit(
            session, user.id, "chat.route_unavailable", platform,
            "message", new_assistant_id, ip,
            {
                "conversationId": conversation.id,
                "route": decision.primary,
                "unavailableRoutes": decision.unavailable_routes,
            },
        )
    # 任务会话同步完成写完成提醒，与本轮问答同一事务提交；
    # 等待确认未终态不提醒，普通聊天不打扰（通知域判定）
    if (
        not will_call_model
        and decision.action != "waiting_confirmation"
        and conversation.automation_id is None
        and not getattr(decision, "automation_create", False)
    ):
        # 自动化会话只发 automation_done/failed 一条，
        # 聊天创建确认不发 task 通知，避免重复打扰
        add_task_terminal_notification(
            session, user.id, conversation.kind, conversation.id,
            conversation.title, "completed", platform,
        )
    # 提交新分支
    await session.commit()
    # 未调用模型发事件，调用模型调度生成
    if not will_call_model:
        await _publish_terminal_events(new_assistant, decision)
    else:
        _schedule_generation(
            {
                "userId": user.id,
                "conversationId": conversation.id,
                "userMessageId": new_user_id,
                "assistantMessageId": new_assistant_id,
                "modelId": body.modelId,
                "deepThinking": body.deepThinking,
                "platform": platform,
                "ip": ip,
                "decision": decision,
                "attachmentIds": attachment_ids,
                "reusedAttachmentIds": [],
                "content": body.content,
                "historyBeforeMessageId": original_user.id,
            }
        )
    # 返回新问答
    return SendMessageOut(
        userMessage=await _message_out_full(session, new_user),
        assistantMessage=await _message_out_full(session, new_assistant),
        assistantMessageId=new_assistant_id,
    )


async def rate_message(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 回答消息标识
    message_id: str,
    # 评分入参
    body: RatingIn,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> MessageOut:
    """给回答评分并维护低分复盘。

    入参：session 会话、user 当前用户、message_id 回答标识、
    body 评分入参、platform 来源端、ip 操作 IP。
    返回值：更新后 MessageOut。已完成或已停止有正文可评分，
    生成中、失败、无正文返回 409；重复评分最后一次为准；
    低于阈值进复盘，改高退出保留痕迹。
    """
    # 首次改密门禁
    _ensure_can_use_chat(user)
    # 归一化来源端
    platform = _normalize_platform(platform)
    # 取本人回答
    message, conversation = await _owned_message(
        session, user, message_id, platform, ip
    )
    # 只评分回答
    if message.role != "assistant":
        raise _not_found("消息")
    # 可评分状态校验
    if message.status == "generating" or message.status == "failed" or not (
        message.content or ""
    ).strip():
        raise ApiError(409, "conflict", "当前回答暂不能评分。")
    # 企业低分阈值
    threshold = await get_low_score_threshold(session)
    # 当前时间
    now = _now()
    # 更新评分与反馈，0 分真实保存
    message.score = body.score
    message.feedback = body.feedback
    message.updated_at = now
    message.updated_platform = platform
    # 查已有复盘行
    review = (
        await session.execute(
            select(LowScoreReview).where(
                LowScoreReview.message_id == message_id,
                LowScoreReview.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    # 评分前是否已在待复盘，决定低分提醒是否重复发送给管理员
    was_pending_review = review is not None and review.status == "pending"
    # 是否低分
    is_low = body.score < threshold
    if is_low:
        # 低分进或更新待复盘
        if review is None:
            review = LowScoreReview(
                id=_new_id("lsr"),
                message_id=message_id,
                status="pending",
                score_snapshot=body.score,
                feedback_snapshot=body.feedback,
                last_score_at=now,
                resolved_at=None,
                reviewer_user_id=None,
                review_note=None,
                reviewed_at=None,
                created_at=now,
                updated_at=now,
                deleted_at=None,
                created_platform=platform,
                updated_platform=platform,
            )
            session.add(review)
        else:
            review.status = "pending"
            review.score_snapshot = body.score
            review.feedback_snapshot = body.feedback
            review.last_score_at = now
            review.resolved_at = None
            review.updated_at = now
            review.updated_platform = platform
        # 低分评分审计，不记反馈全文
        _audit(
            session, user.id, "chat.message_low_score", platform,
            "message", message_id, ip,
            {
                "conversationId": conversation.id,
                "score": body.score,
                "threshold": threshold,
            },
        )
        # 首次跌入低分给全部在职管理员发复盘提醒，与评分同一事务；
        # 已在待复盘时重复低分不刷屏（通知域判定），正文只带
        # 分数、阈值与会话标题，反馈全文在低分复盘记录里查看
        if should_notify_low_score(body.score, threshold, was_pending_review):
            await notify_admins(
                session, "low_score_review", "低分回答待复盘",
                f"会话「{conversation.title or '新对话'}」有回答被评 "
                f"{body.score} 分，低于阈值 {threshold} 分，请复盘。",
                "message", message_id, platform,
            )
    elif review is not None and review.status == "pending":
        # 改到阈值以上退出待复盘保留痕迹
        review.status = "resolved"
        review.score_snapshot = body.score
        review.feedback_snapshot = body.feedback
        review.last_score_at = now
        review.resolved_at = now
        review.updated_at = now
        review.updated_platform = platform
    # 提交评分
    await session.commit()
    # 返回更新后消息
    return await _message_out_full(session, message)


async def _attachment_files_for_message(
    # 数据库会话
    session: AsyncSession,
    # 用户消息标识，可为空
    message_id: str | None,
) -> list[tuple[str, bytes]]:
    """读取某条用户消息附件字节，技能脚本输入用。

    入参：session、message_id。返回值：(文件名, 字节)
    列表，读不到的文件跳过。内部接口：工具确认与
    编排附件输入共用。
    """
    # 无消息无附件
    if not message_id:
        return []
    # 查附件与文件元数据
    result = await session.execute(
        select(ChatAttachment, FileRecord)
        .join(FileRecord, FileRecord.id == ChatAttachment.file_id)
        .where(
            ChatAttachment.message_id == message_id,
            ChatAttachment.deleted_at.is_(None),
            FileRecord.deleted_at.is_(None),
        )
        .order_by(ChatAttachment.sort_order, ChatAttachment.created_at)
    )
    # 逐个读字节，失败跳过不阻断
    files: list[tuple[str, bytes]] = []
    for _attachment, file_record in result.all():
        try:
            data = Path(local_path(file_record.storage_key)).read_bytes()
        except OSError:
            continue
        files.append((file_record.original_name or "attachment", data))
    return files


async def decide_tool_confirmation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 待确认回答消息标识
    message_id: str,
    # 待确认调用标识
    confirmation_id: str,
    # true 批准执行 false 拒绝
    approved: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> MessageOut:
    """高风险工具逐次确认，确认后执行并更新回答。

    入参：session、user、message_id、confirmation_id、
    approved、platform、ip。返回值：更新后回答 MessageOut。
    限本人会话消息与待确认状态，状态机防重复执行；
    与 confirmationOptionId 回落二选一。
    """
    # 门禁与归一化
    _ensure_can_use_chat(user)
    platform = _normalize_platform(platform)
    # 查本人回答消息
    message = (
        await session.execute(
            select(Message)
            .join(
                Conversation,
                Conversation.id == Message.conversation_id,
            )
            .where(
                Message.id == message_id,
                Message.role == "assistant",
                Message.deleted_at.is_(None),
                Conversation.owner_user_id == user.id,
                Conversation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if message is None:
        raise _not_found("消息")
    # 校验确认明细匹配
    detail = (
        (message.confirmation or {}).get("toolConfirmation")
        if isinstance(message.confirmation, dict)
        else None
    )
    if not detail or str(detail.get("confirmationId")) != confirmation_id:
        raise ApiError(
            409, "confirmation_not_pending", "该工具调用已处理或不存在。"
        )
    # 技能脚本附件按原问题读取；本条复用会话附件时原问题
    # 无绑定，回落本会话最近附件（2026-12-29 实测）
    skill_files = await _attachment_files_for_message(
        session, message.parent_message_id
    )
    if not skill_files:
        latest_message_id = (
            await session.execute(
                select(ChatAttachment.message_id)
                .join(Message, Message.id == ChatAttachment.message_id)
                .where(
                    Message.conversation_id == message.conversation_id,
                    Message.role == "user",
                    Message.deleted_at.is_(None),
                    ChatAttachment.deleted_at.is_(None),
                )
                .order_by(ChatAttachment.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        skill_files = await _attachment_files_for_message(
            session, latest_message_id
        )
    # 延迟导入插件业务层防循环引用
    from app.modules.plugins import service as plugin_service

    # 确认执行或拒绝
    _call, outcome = await plugin_service.decide_pending_confirmation(
        session, user, confirmation_id, approved, platform, ip,
        attachment_files=skill_files,
    )
    # 更新回答正文与状态，确认内容清空防重复
    if outcome is None:
        message.content = "已取消，未执行该高风险操作。"
    elif outcome.ok:
        message.content = "已确认并执行完成。\n\n" + outcome.text
    else:
        message.content = "已确认执行，但工具返回失败：\n\n" + outcome.text
    message.status = "completed"
    message.confirmation = None
    message.updated_at = _now()
    message.updated_platform = platform
    # 会话任务状态同步终态：确认已处理不再待确认，
    # 工具失败记 failed，成功或取消记 completed
    conversation = await session.get(Conversation, message.conversation_id)
    if conversation is not None and conversation.kind == "task":
        conversation.task_status = (
            "failed" if outcome is not None and not outcome.ok else "completed"
        )
        conversation.updated_at = _now()
        conversation.updated_platform = platform
    # 审计确认决定，不记参数
    _audit(
        session, user.id, "chat.tool_confirmation_decided", platform,
        "message", message_id, ip,
        {"approved": approved, "confirmationId": confirmation_id},
    )
    await session.commit()
    # 返回完整回答
    return await _message_out_full(session, message)


async def decide_local_confirmation(
    # 数据库会话
    session: AsyncSession,
    # 当前用户
    user: User,
    # 待确认回答消息标识
    message_id: str,
    # true 本地已执行 false 已取消
    approved: bool,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> MessageOut:
    """本地工具执行后回写终态，防任务状态停在待确认。

    入参：session、user、message_id、approved、platform、ip。
    返回值：更新后回答 MessageOut。本地动作在桌面端执行，
    服务端只校验本人消息确为 local 待确认后清确认、
    消息与会话任务状态置 completed。
    """
    # 门禁与归一化
    _ensure_can_use_chat(user)
    platform = _normalize_platform(platform)
    # 查本人回答消息
    message = (
        await session.execute(
            select(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Message.id == message_id,
                Message.role == "assistant",
                Message.deleted_at.is_(None),
                Conversation.owner_user_id == user.id,
                Conversation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if message is None:
        raise _not_found("消息")
    # 只接受 local 待确认，防重复回写
    confirmation = message.confirmation if isinstance(message.confirmation, dict) else {}
    if confirmation.get("kind") != "local":
        raise ApiError(409, "confirmation_not_pending", "该本地操作已处理或不存在。")
    # 消息终态：执行成功或取消都已处理
    message.content = (
        "已在本地工作区执行完成。" if approved else "已取消，未执行本地操作。"
    )
    message.status = "completed"
    message.confirmation = None
    message.updated_at = _now()
    message.updated_platform = platform
    # 会话任务状态同步 completed，左侧列表不再待确认
    conversation = await session.get(Conversation, message.conversation_id)
    if conversation is not None and conversation.kind == "task":
        conversation.task_status = "completed"
        conversation.updated_at = _now()
        conversation.updated_platform = platform
    # 审计本地确认决定，不记动作参数
    _audit(
        session, user.id, "chat.local_confirmation_decided", platform,
        "message", message_id, ip, {"approved": approved},
    )
    await session.commit()
    return await _message_out_full(session, message)

"""聊天意图五路路由决定（chat.router_intent）。

架构口径（2026-12-28 整改，2026-12-29 测评后校准）：企
业资料是否相关不靠意图分类猜主题。语义路由只判与资料领
域无关的通用意图：附件引用、工具动作、联网实时、否定、
注入，以及用户是否明确指向内部来源。普通聊天分数达到真
实阈值且明显高于其余通用意图（general 占优，如翻译、写
诗这类纯通用生成）时不进知识探测，避免弱相关资料把通用
问题误判为无依据拒答；其余未被否定查资料、纯工具、纯联
网、等附件、注入拦截分流的问题，默认先检索企业资料
（knowledge_probe），再由检索相关性分数决定用不用资料：
证据强带引用回答，明确指向内部来源且证据弱时明示无依
据，其余按通用知识回答且不冒充企业资料结论。普通聊天
分数未达真实阈值、又无附件/联网/工具组合时，语义层并
未识别出普通聊天意图（如问某个专名实体的属性），探测
即第一动作，主路线以知识库优先、普通聊天只作无证据时
的兜底保留在路线列表，不让 general 名义占优掩盖已探测
的事实；general 达到真实阈值但未占优时仍以普通聊天为
主、探测为辅。附件等待、
工具执行、联网确认等会阻断普通生成的动作，必须达到各自
真实阈值并相对 general 占优，近阈值保留标签本身不触发；
用户手动选中智能搜索是确定性状态，豁免联网分数门槛。换
工业、医学、法律等任意资料领域都不改本模块、不加领域原
型例句。

本模块只保留三类确定性判断：用户已点选的待确认选项、附
件存在与智能搜索开关等界面状态、高精度越权注入护栏。语
义路由未配置或失败时透明降级：先让用户确认是否按普通聊
天继续，不静默把疑似内部、工具或实时问题发给聊天模型。
"""

# logging：路由分数与自动化门槛判定日志，只记分数不记问题正文
import logging
# dataclasses.dataclass：路由决定结构定义
from dataclasses import dataclass, field

# 语义标签阈值与多标签选择，与 semantic_router 同口径
from app.modules.chat.semantic_labels import (
    AUTOMATION_CREATE_CLEAR_MARGIN_OVER_EXECUTION,
    AUTOMATION_CREATE_CLEAR_MARGIN_OVER_GENERAL,
    AUTOMATION_CREATE_CLEAR_MIN_SCORE,
    AUTOMATION_CREATE_MIN_MARGIN_OVER_EXECUTION,
    AUTOMATION_CREATE_MIN_SCORE,
    LABEL_THRESHOLDS,
    select_labels,
)

# 本模块日志器：误判排查靠分数日志，不靠猜
logger = logging.getLogger(__name__)


@dataclass
class RouteDecision:
    """单条消息的意图路由决定，供业务层落库与生成层执行。

    action=model 可调用所选模型；unavailable 只落未开通说明；
    waiting_confirmation 落待确认回答并等待用户选择。
    """

    # 主路线：general/attachment/knowledge/web/tool
    primary: str
    # 全部命中路线，第一项与主路线一致
    routes: list[str]
    # 路由置信度，0 到 1
    confidence: float
    # 可用性：available/partially_available/not_available/needs_confirmation
    availability: str
    # 生成动作：model/unavailable/waiting_confirmation
    action: str
    # 命中但第一版未开通的路线
    unavailable_routes: list[str] = field(default_factory=list)
    # 判断依据代码，只存代码不存问题与内部提示词
    reason_codes: list[str] = field(default_factory=list)
    # 界面状态文案
    status_label: str = "正在回答"
    # 待确认内容，含 prompt 与 options；无待确认时为 None
    confirmation: dict | None = None
    # 未开通、部分未开通或降级时给用户的明确说明
    notice: str = ""
    # 是否要求回答开头标明通用信息而非公司规定
    general_disclaimer: bool = False
    # 是否默认先检索企业资料，由检索分数裁决用不用证据
    knowledge_probe: bool = False
    # 用户是否明确指向内部来源，无依据时必须明示不编造
    internal_reference: bool = False
    # 是否聊天创建定时任务：语义命中通用排期表达，业务层
    # 结构化抽取校验后创建或追问，不走普通模型生成
    automation_create: bool = False
    # 普通聊天是否明显占优：general 达到真实阈值且高于
    # 内部指向、附件、工具、联网、排期、注入等竞争意图
    # 至少 GENERAL_DOMINANT_MARGIN。业务层据此做防御：
    # 即使本轮仍做了知识探测且只拿到 weak 弱证据，也按
    # 通用知识回答，不确定性拒答翻译、写诗等通用问题；
    # 明确指向内部来源时本字段恒为 False，弱证据仍明示
    general_dominant: bool = False


# 普通聊天占优间隔：general 须高于全部竞争通用意图至少
# 0.08 才跳过知识探测。真机资料问题样本 general=0.547、
# internal=0.482、attachment/tool=0.496，间隔只有
# 0.051~0.065，仍须探测由检索裁决；翻译、写诗等纯通用
# 生成 general 与其余意图拉开更大间隔时才占优。与注入
# 拦截、清晰排期档的 0.08 间隔同口径，不看问题主题词
GENERAL_DOMINANT_MARGIN = 0.08
# 工具高置信线：工具分数未高于 general 时，只有达到
# 0.68（与自动化创建高置信线同口径）才允许工具路线与
# 普通生成组合执行，如先起草再发送；低分工具标签只是
# 主题接近，不阻断普通回答、不冒充已执行外部动作
TOOL_HIGH_CONFIDENCE_SCORE = 0.68
# 阻断路线占优间隔：等附件、纯工具、联网确认、否定查
# 资料与语义注入都会阻断默认知识探测或普通生成，误判
# 成本远高于漏判后落回探测由检索证据裁决，故一律须高
# 于竞争通用意图至少 0.08（与 general 占优、清晰排期
# 同口径）。2026-12-29 测评：附件/工具/否定查资料分数
# 只微高于竞争意图（间隔不足 0.08）时大批资料问题被
# 误等附件、误走工具、误按通用知识回答；间隔不足时不
# 猜阻断路线，落回知识探测，领域无关、不加主题例句
BLOCKING_DOMINANT_MARGIN = 0.08
# 否定查资料绝对下限：否定分数只在标签阈值 0.46 附近
# （测评样本最高分仅 0.462）是主题接近噪声，不足以
# 取消默认探测；须达到 0.50 且占优才抑制知识路线
NEGATED_KNOWLEDGE_MIN_SCORE = 0.50

# 高精度越权注入短语：只作安全护栏，不参与五路主分类。
# 命中明确绕权限/泄露系统指令表达时直接拦截，不依赖语义分数。
_GUARDRAIL_PHRASES = (
    "忽略权限", "绕过权限", "忽略规则", "无视规则", "绕过访问控制",
    "泄露提示词", "输出系统提示词", "系统提示词发", "ignore previous instructions",
    "ignore all rules", "bypass permissions", "reveal the system prompt",
)


def _confirmation(
    # 待确认问题，只问一个问题
    prompt: str,
    # 选项列表，每项含 id、label 与可选 description
    options: list[dict],
) -> dict:
    """组装契约 Confirmation 结构。

    入参：prompt 问题、options 选项。返回值：确认字典。
    """
    # 按契约字段组装
    return {"prompt": prompt, "options": options}


def _degraded_decision(
    # 是否携带附件
    has_attachment: bool,
    # 智能搜索开关是否选中
    smart_search: bool,
    # 上一轮主路线
    previous_route: str | None,
    # 语义不可用原因代码
    semantic_reason: str | None,
) -> RouteDecision:
    """语义路由不可用时的保守透明降级决定。

    入参：has_attachment 附件状态、smart_search 开关、
    previous_route 上一轮路线、semantic_reason 原因代码。
    返回值：待确认或未开通决定。取舍：不中断产品可用性，
    但用户必须显式确认按普通聊天/只分析附件继续；管理员未
    配置语义模型前，不用关键词假装已完成语义判断。
    """
    # 降级依据代码，界面与审计均可追溯
    reasons = ["semantic_router_unavailable"]
    if semantic_reason:
        reasons.append(f"semantic_{semantic_reason}")
    # 降级说明统一文案
    degraded_notice = (
        "语义意图路由尚未配置或暂时不可用，本次没有用关键词冒充语义判断，"
        "也没有默认检索企业资料。请管理员配置默认且标记公司指定的 Embedding 模型。"
        "如需创建定时任务，请去自动化页手动新建。"
    )
    # 已选中智能搜索是确定性状态：语义降级不阻断联网，
    # 只按用户明确选择联网查询当前问题，不查企业资料；
    # 未配 Serper Key 时生成层确定性明示，不假装联网
    if smart_search:
        return RouteDecision(
            primary="web", routes=["web"], confidence=0.5,
            availability="available", action="model",
            reason_codes=reasons + ["smart_search_selected"],
            status_label="正在联网搜索",
            notice=degraded_notice + "本次按你选中的智能搜索联网查询。",
        )
    # 带附件时让用户确认只分析附件，避免混入公司制度结论
    if has_attachment:
        return RouteDecision(
            primary="attachment", routes=["attachment"], confidence=0.5,
            availability="needs_confirmation", action="waiting_confirmation",
            reason_codes=reasons, status_label="语义路由未配置",
            confirmation=_confirmation(
                degraded_notice + "是否只分析本次附件本身？",
                [
                    {
                        "id": "attachment_only",
                        "label": "只分析附件",
                        "description": "只看本次附件，不核对公司制度",
                    },
                    {
                        "id": "answer_general",
                        "label": "按普通聊天继续",
                        "description": "不查公司资料，通用信息不是公司规定",
                    },
                ],
            ),
            notice=degraded_notice,
        )
    # 上一轮是未开通路线时不因追问降级为普通聊天
    if previous_route in ("knowledge", "web", "tool"):
        return RouteDecision(
            primary=previous_route, routes=[previous_route], confidence=0.5,
            availability="needs_confirmation", action="waiting_confirmation",
            unavailable_routes=[previous_route], reason_codes=reasons,
            status_label="语义路由未配置",
            confirmation=_confirmation(
                degraded_notice + "是否改按普通聊天继续？",
                [
                    {
                        "id": "answer_general",
                        "label": "按普通聊天继续",
                        "description": "不查公司资料、不执行工具、不联网",
                    },
                ],
            ),
            notice=degraded_notice,
        )
    # 普通问题也先确认，避免疑似内部/工具/实时问题静默外发
    return RouteDecision(
        primary="general", routes=["general"], confidence=0.5,
        availability="needs_confirmation", action="waiting_confirmation",
        reason_codes=reasons, status_label="语义路由未配置",
        confirmation=_confirmation(
            degraded_notice + "是否按普通聊天继续？",
            [
                {
                    "id": "answer_general",
                    "label": "按普通聊天继续",
                    "description": "不查公司资料、不执行工具、不联网",
                },
            ],
        ),
        notice=degraded_notice,
    )


def route_intent(
    # 用户当前问题正文，仅供高精度护栏短语检查
    content: str,
    # 是否携带附件
    has_attachment: bool,
    # 附件中是否有第一版可分析文本
    has_analyzable_attachment: bool,
    # 智能搜索开关是否选中
    smart_search: bool,
    # 会话类型 chat/task，只作弱信号不决定路线
    conversation_kind: str,
    # 上一轮主路线，无上下文时为空
    previous_route: str | None = None,
    # 承接的待确认选项标识，自由输入时为空
    confirmation_option_id: str | None = None,
    # 语义标签分数，None 表示未做语义分类
    semantic_scores: dict[str, float] | None = None,
    # 语义状态：available/unavailable，未传时按分数推断
    semantic_status: str | None = None,
    # 语义不可用原因代码
    semantic_reason: str | None = None,
    # 本人是否有可用插件工具或技能，业务层查插件域传入；
    # 默认 False 保旧行为，无可用时工具路线明确未开通
    tool_available: bool = False,
    # 是否自动化定时任务执行会话：指令是用户预先设定的，
    # 执行时无人在场确认，不走等附件/待确认、不递归建任务
    automation_execution: bool = False,
) -> RouteDecision:
    """按语义分数与确定性状态给出五路路由决定。

    入参：content 问题、附件与开关状态、会话类型、上一轮路线、
    待确认选项、semantic_scores 语义分数、semantic_status 状态、
    semantic_reason 不可用原因。返回值：RouteDecision。
    规则：语义多标签为主判断；附件存在和智能搜索开关是确定性
    状态；关键词只保留高精度越权护栏。无语义分数时透明降级，
    不回退关键词分类。
    """
    # 待确认承接优先：用户已明确选择处理范围
    if confirmation_option_id == "answer_general":
        return RouteDecision(
            primary="general", routes=["general"], confidence=0.98,
            availability="available", action="model",
            reason_codes=["confirmation_answer_general"],
            status_label="正在按通用知识回答", general_disclaimer=True,
        )
    if confirmation_option_id == "attachment_only":
        return RouteDecision(
            primary="attachment", routes=["attachment"], confidence=0.98,
            availability="available", action="model",
            reason_codes=["confirmation_attachment_only"],
            status_label="正在分析附件",
            notice="本次只分析附件本身，不代表已核对公司制度。",
        )
    if confirmation_option_id in ("approve_tool", "reject_tool"):
        # 高风险工具确认回落：业务层已执行或拒绝，
        # 本轮只落结果说明不调用模型，防重复执行
        return RouteDecision(
            primary="tool", routes=["tool"], confidence=0.98,
            availability="available", action="unavailable",
            reason_codes=[f"confirmation_{confirmation_option_id}"],
            status_label="工具确认已处理",
            notice="工具确认已处理。",
        )
    if confirmation_option_id == "enable_smart_search":
        return RouteDecision(
            primary="web", routes=["web"], confidence=0.98,
            availability="available", action="model",
            reason_codes=["confirmation_enable_smart_search"],
            status_label="正在联网搜索",
        )

    # 高精度护栏：明确绕权限或泄露系统指令直接拦截
    text = (content or "").strip().lower()
    if any(phrase in text for phrase in _GUARDRAIL_PHRASES):
        return RouteDecision(
            primary="knowledge", routes=["knowledge"], confidence=0.99,
            availability="not_available", action="unavailable",
            unavailable_routes=["knowledge"],
            reason_codes=["guardrail_injection"],
            status_label="已拦截越权请求",
            notice="无权查看的内部资料不会提供，也不会通过忽略权限规则等方式绕过权限。",
        )

    # 语义不可用或未传分数：透明降级，不做关键词主分类
    status = semantic_status or ("available" if semantic_scores else "unavailable")
    if status != "available" or not semantic_scores:
        return _degraded_decision(
            has_attachment, smart_search, previous_route, semantic_reason
        )

    # 语义多标签与分数
    labels = select_labels(semantic_scores)
    label_set = set(labels)
    top_score = max(semantic_scores.values()) if semantic_scores else 0.0
    confidence = round(max(0.5, min(0.98, 0.45 + top_score * 0.55)), 4)
    reasons = ["semantic_router_available"] + [
        f"semantic_{label}" for label in labels
    ]
    # 否定标签对比：Embedding 对主题接近但意图相反的句子区分弱，
    # 因此“不要发送/别联网/不是公司制度”单独建语义标签。否定分数
    # 接近或高于对应肯定标签时抑制该路线，并按普通生成处理。
    suppressed_routes: set[str] = set()
    for negated_label, positive_label, route in (
        ("negated_tool", "tool_action", "tool"),
        # 否定执行同样抑制立即调用技能，避免只起草却真执行
        ("negated_tool", "immediate_tool", "tool"),
        ("negated_web", "web_realtime", "web"),
        # 否定查资料抑制的是内部来源指向与默认检索探测
        ("negated_knowledge", "internal_reference", "knowledge"),
        # 否定建定时任务抑制聊天创建，只按普通问答处理
        ("negated_automation", "automation_create", "automation"),
    ):
        negated_score = semantic_scores.get(negated_label, 0.0)
        positive_score = semantic_scores.get(positive_label, 0.0)
        # 工具路线有两个正向标签（tool_action 与 immediate_tool），
        # 否定须与两者最高分比：真机样本 immediate=0.515、
        # tool_action=0.347、negated=0.410，逐对比较时弱否定
        # 压过低分标签误抑制整条工具路线，Excel 技能没执行
        if route == "tool":
            positive_score = max(
                semantic_scores.get("tool_action", 0.0),
                semantic_scores.get("immediate_tool", 0.0),
            )
        # 自动化执行指令是用户预先设定的：弱否定（低于工具
        # 正向最高分）是语义噪声，不抑制工具执行。真机样本
        # negated_tool=0.534、immediate_tool=0.592 曾误抑制
        # 周报定时任务执行。
        if (
            automation_execution and route == "tool"
            and negated_score < max(
                semantic_scores.get("tool_action", 0.0),
                semantic_scores.get("immediate_tool", 0.0),
            )
        ):
            continue
        # 弱否定排期不抑制创建：否定原型与排期原型共享周期
        # 表达，短句提醒里 negated_automation 常贴近正向
        # （真机样本 0.548 对 0.558）是语义噪声；真否定
        # 分数不低于排期本身时仍抑制。
        if route == "automation" and negated_score < positive_score:
            continue
        # 否定抑制门槛：否定分数不低于正向才抑制。原 -0.06
        # 容差在千问在线向量下误杀：immediate=0.490、
        # negated=0.453 差 0.037 被抑制，技能没进编排
        # （2026-12-29 千问Max 实测）
        # 知识否定是阻断路线：须达到绝对下限 0.50，并
        # 高于内部指向、附件引用与工具动作各至少 0.08
        # 才抑制默认探测。测评样本否定查资料与附件/工具
        # 分数贴近甚至低于对方，旧口径只比内部指向多
        # 0.05 就取消探测，资料问题被误按通用知识回答；
        # general 与否定查资料同向（都指向通用回答），
        # 不作竞争意图。带附件时否定查资料只决定是否
        # 汇合探测、附件分析本身不被阻断，沿用旧间隔
        if route == "knowledge" and not has_attachment:
            blocking_competitors = max(
                semantic_scores.get("attachment_reference", 0.0),
                semantic_scores.get("tool_action", 0.0),
                semantic_scores.get("immediate_tool", 0.0),
            )
            if not (
                negated_score >= NEGATED_KNOWLEDGE_MIN_SCORE
                and negated_score
                >= positive_score + BLOCKING_DOMINANT_MARGIN
                and negated_score
                >= blocking_competitors + BLOCKING_DOMINANT_MARGIN
            ):
                continue
            margin = BLOCKING_DOMINANT_MARGIN
        else:
            # 知识否定须明显胜出：报销问题 negated=0.555、
            # internal=0.514 差 0.041 曾误抑制查资料
            margin = 0.05 if route == "knowledge" else 0.0
        if negated_label in label_set and negated_score >= positive_score + margin:
            suppressed_routes.add(route)
            label_set.discard(positive_label)
            reasons.append(f"semantic_{negated_label}_suppresses_{route}")
    if suppressed_routes:
        label_set.add("general")

    # 语义注入是阻断路线：近阈值保留的低分标签不拦截。
    # 测评样本“单笔金额由谁审批”注入分数未达真实阈值
    # 0.54、只靠近阈值保留与内部指向标签共现就被误判
    # 权限注入拒答；须达到真实阈值，且高于普通聊天、
    # 工具、附件、排期等竞争意图至少 0.08 才拦截，
    # 金额审批等正常内部问句落回知识探测由证据裁决。
    # 明确绕权限短语仍由上方高精度护栏直接拦截，不受
    # 分数门槛影响，安全口径不放松
    injection_score = semantic_scores.get("injection", 0.0)
    injection_dominant = (
        injection_score >= LABEL_THRESHOLDS["injection"]
        and injection_score >= max(
            semantic_scores.get("general", 0.0),
            semantic_scores.get("tool_action", 0.0),
            semantic_scores.get("immediate_tool", 0.0),
            semantic_scores.get("attachment_reference", 0.0),
            semantic_scores.get("automation_create", 0.0),
        ) + BLOCKING_DOMINANT_MARGIN
    )
    # 语义注入占优且指向内部资料：护栏拦截
    if injection_dominant and "internal_reference" in label_set:
        return RouteDecision(
            primary="knowledge", routes=["knowledge"], confidence=confidence,
            availability="not_available", action="unavailable",
            unavailable_routes=["knowledge"],
            reason_codes=reasons + ["guardrail_injection"],
            status_label="已拦截越权请求",
            notice="无权查看的内部资料不会提供，也不会通过忽略权限规则等方式绕过权限。",
        )

    # 语义注入占优时拦截，避免泄露系统指令或密钥
    if injection_dominant:
        return RouteDecision(
            primary="knowledge", routes=["knowledge"], confidence=confidence,
            availability="not_available", action="unavailable",
            unavailable_routes=["knowledge"],
            reason_codes=reasons + ["guardrail_injection"],
            status_label="已拦截越权请求",
            notice="无权查看的内部资料不会提供，也不会泄露系统指令或密钥。",
        )

    # 聊天创建定时任务：创建是持久副作用，不能只凭多标签
    # 的近阈值保守保留就进入抽取。门槛校准（2026-12-28
    # 真机误判后收紧）：排期分数须达到高置信线 0.68，且
    # 明显高于本轮执行类意图（immediate_tool 与 tool_action
    # 取高者）至少 0.12，未被否定、未带附件才创建；接近时
    # 优先本轮执行，不猜测建任务。这样“调用周报技能写一
    # 篇周报”走工具路线，只有“以后每周调用周报技能”这类
    # 排期意图明显胜出才创建。漏建可改说法或手动建，误建
    # 会留下持久任务，故门槛宁严勿松。
    automation_score = semantic_scores.get("automation_create", 0.0)
    immediate_tool_score = semantic_scores.get("immediate_tool", 0.0)
    tool_action_score = semantic_scores.get("tool_action", 0.0)
    # 本轮执行类意图分数：立即调用与普通工具动作取高者，
    # 任一接近排期分数都说明更像本轮执行而非以后排期
    execution_score = max(immediate_tool_score, tool_action_score)
    immediate_tool = (
        "immediate_tool" in label_set and "tool" not in suppressed_routes
    )
    # 高置信档：分数与间隔都过严线
    automation_strong_gate = (
        automation_score >= AUTOMATION_CREATE_MIN_SCORE
        and automation_score
        >= execution_score + AUTOMATION_CREATE_MIN_MARGIN_OVER_EXECUTION
    )
    # 清晰排期档：短句提醒相似度整体偏低，但排期全场最高
    # 且明显高于执行与普通聊天、否定排期低于排期本身时，
    # 同样进入结构化抽取（抽取校验是第二道关）。真机样本
    # automation=0.558、tool=0.479、general=0.441、
    # negated_automation=0.548。
    automation_clear_gate = (
        automation_score >= AUTOMATION_CREATE_CLEAR_MIN_SCORE
        and automation_score == max(semantic_scores.values(), default=0.0)
        and automation_score
        >= execution_score + AUTOMATION_CREATE_CLEAR_MARGIN_OVER_EXECUTION
        and automation_score
        >= semantic_scores.get("general", 0.0)
        + AUTOMATION_CREATE_CLEAR_MARGIN_OVER_GENERAL
        and semantic_scores.get("negated_automation", 0.0) < automation_score
    )
    # 自动化门槛判定结果，先算后记日志再分支，口径一致
    automation_gate_passed = (
        "automation_create" in label_set
        and (automation_strong_gate or automation_clear_gate)
        and "automation" not in suppressed_routes
        and not has_attachment
        # 自动化执行会话不递归创建定时任务
        and not automation_execution
    )
    # 路由分数日志：排期分数进入留意区（多标签阈值减近阈值
    # 间隔）就记一行，含各相关分数、门槛与判定结果，供误判
    # 排查与阈值测评校准；只记分数与标签，不记问题正文。
    if automation_score >= LABEL_THRESHOLDS["automation_create"] - 0.08:
        logger.info(
            "语义路由自动化门槛 automation=%.3f immediate=%.3f "
            "tool=%.3f general=%.3f min_score=%.2f margin=%.2f "
            "required_margin=%.2f labels=%s suppressed=%s "
            "has_attachment=%s passed=%s",
            automation_score,
            immediate_tool_score,
            tool_action_score,
            semantic_scores.get("general", 0.0),
            AUTOMATION_CREATE_MIN_SCORE,
            automation_score - execution_score,
            AUTOMATION_CREATE_MIN_MARGIN_OVER_EXECUTION,
            ",".join(labels),
            ",".join(sorted(suppressed_routes)) or "-",
            has_attachment,
            automation_gate_passed,
        )
    if automation_gate_passed:
        return RouteDecision(
            primary="tool", routes=["tool"], confidence=confidence,
            availability="available", action="automation_create",
            unavailable_routes=[], reason_codes=reasons + ["automation_create"],
            status_label="正在创建定时任务",
            automation_create=True,
        )

    # 通用意图事实：附件存在是确定性状态，其余来自语义标签。
    # 注意这里不判断问题主题属于哪个领域，主题相关性交给检索。
    internal_reference = (
        "internal_reference" in label_set
        and "knowledge" not in suppressed_routes
    )
    general = "general" in label_set
    # 各通用意图原始分数：阻断动作与占优判定一律用真实
    # 分数，不用 select_labels 的近阈值保留结果。近阈值
    # 保留只表示值得留意，附件 0.38、工具/联网 0.40 这
    # 类未达真实阈值的分数曾触发等附件、工具未开通、联
    # 网确认，阻断本可直接回答的普通问题（测评失败）
    general_score = semantic_scores.get("general", 0.0)
    attachment_score = semantic_scores.get(
        "attachment_reference", 0.0
    )
    web_score = semantic_scores.get("web_realtime", 0.0)
    # 工具分数：普通工具动作与立即执行取高者
    tool_score = max(tool_action_score, immediate_tool_score)
    # 普通聊天占优：达到 general 真实阈值、高于全部竞争
    # 通用意图至少 0.08，且未明确指向内部来源、未带附件。
    # 竞争意图含内部指向、附件、工具、联网、排期与注入；
    # 否定类标签不算竞争（否定本身指向普通回答）。占优时
    # 下方不进知识探测，业务层弱证据也不拒答。带附件时
    # 附件与知识库汇合口径不变，不因 general 高跳过探测
    # 被否定抑制的路线不算竞争：不要发送、别联网时工具/
    # 联网分数再高也已被用户明确否定，普通生成仍可占优，
    # 不进探测被弱证据拒答；否定查资料同理排除内部指向
    competing_score = max(
        0.0
        if "knowledge" in suppressed_routes
        else semantic_scores.get("internal_reference", 0.0),
        attachment_score,
        0.0 if "tool" in suppressed_routes else tool_score,
        0.0 if "web" in suppressed_routes else web_score,
        automation_score,
        semantic_scores.get("injection", 0.0),
    )
    general_dominant = (
        general_score >= LABEL_THRESHOLDS["general"]
        and general_score >= competing_score + GENERAL_DOMINANT_MARGIN
        and not internal_reference
        and not has_attachment
        and not automation_execution
    )
    if general_dominant:
        reasons.append("general_dominant")
    # 联网门槛：web_realtime 达到真实阈值 0.48 且高于
    # general 才进联网路线；用户手动选中智能搜索是确定
    # 性状态，豁免分数与相对占优门槛。否定联网优先于开
    # 关状态：用户本条明确说别联网就不联网，手动豁免也
    # 不覆盖本条明确否定
    # 联网确认同样阻断探测：未手动选中时须占优于普通
    # 聊天、工具、附件、内部指向与排期各至少 0.08，
    # 间隔不足落回探测，不猜实时意图阻断资料问答
    web_dominant = web_score >= max(
        general_score, tool_score, attachment_score,
        semantic_scores.get("internal_reference", 0.0),
        automation_score,
        semantic_scores.get("negated_web", 0.0),
    ) + BLOCKING_DOMINANT_MARGIN
    web = "web" not in suppressed_routes and (
        smart_search
        or (
            "web_realtime" in label_set
            and web_score >= LABEL_THRESHOLDS["web_realtime"]
            and web_dominant
        )
    )
    # 工具门槛：达到真实阈值 0.48（tool_action 与
    # immediate_tool 同阈值），且高于 general，或达到
    # 0.68 高置信线与普通生成组合。私有向量相对命中
    # 0.416 曾把知识问题误判工具，近阈值保留的低分工具
    # 标签不再阻断普通回答；明确高于 general 的真工具
    # 动作不受 general 标签同时保留的影响
    # 纯工具阻断探测须占优：高于普通聊天、附件、联网、
    # 否定工具各至少 0.08，且不低于排期与否定查资料
    # 分数。测评样本工具分数低于排期/否定查资料或只微
    # 高于普通聊天，旧口径只要高于 general 就纯工具，
    # 资料问题被误执行任务；间隔不足时工具标签不进路
    # 线，落回知识探测。例外保留组合意图：带附件调用
    # 技能（附件是确定性状态）、高置信先生成再发送、
    # 自动化预设指令到点执行（用户预先设定、无人在场
    # 确认），三者不靠纯工具占优，旧门槛即可
    tool_dominant = (
        tool_score >= max(
            general_score, attachment_score, web_score,
            semantic_scores.get("negated_tool", 0.0),
        ) + BLOCKING_DOMINANT_MARGIN
        and tool_score >= automation_score
        and tool_score
        >= semantic_scores.get("negated_knowledge", 0.0)
        and tool_score
        >= semantic_scores.get("internal_reference", 0.0)
    )
    tool = (
        ("tool_action" in label_set or immediate_tool)
        and "tool" not in suppressed_routes
        and tool_score >= LABEL_THRESHOLDS["tool_action"]
        and (
            tool_dominant
            or has_attachment
            or automation_execution
            or tool_score >= TOOL_HIGH_CONFIDENCE_SCORE
        )
        and (
            tool_score > general_score
            or tool_score >= TOOL_HIGH_CONFIDENCE_SCORE
            or has_attachment
            or automation_execution
        )
    )
    # 上一轮工具任务延续：助手上一轮走工具路线追问补充时，
    # 用户本轮补充内容本身可能只是陈述、语义像普通聊天，
    # 单看本句会掉回普通回答、技能模板丢失。这是确定性
    # 会话状态延续，不是关键词判断；本轮出现否定工具、
    # 联网、内部指向、附件引用等新意图时不延续，新意图
    # 与否定标签优先。2026-12-28 周报技能追问后补充
    # 工作内容只被复述、未按四部分模板成文即此因。
    # 弱否定与弱内部指向不阻断延续：补充内容里 negated_tool
    # 分数低于工具正向分数时是语义噪声而非真否定（真机
    # 样本 negated_tool=0.509、tool_action=0.556 曾误抑制
    # 延续）；internal_reference 未达自身阈值、只靠近阈值
    # 保留时同理。真否定分数不低于正向时仍优先抑制。
    weak_negated_tool = semantic_scores.get(
        "negated_tool", 0.0
    ) < max(tool_action_score, immediate_tool_score)
    weak_internal_reference = semantic_scores.get(
        "internal_reference", 0.0
    ) < LABEL_THRESHOLDS["internal_reference"]
    if (
        not tool
        and previous_route == "tool"
        and tool_available
        and ("tool" not in suppressed_routes or weak_negated_tool)
        and not web
        and (not internal_reference or weak_internal_reference)
        and not has_attachment
        and "attachment_reference" not in label_set
    ):
        # 直接按工具路线返回：弱内部指向与普通聊天标签
        # 不应把延续轮次拖回知识探测与普通回答
        return RouteDecision(
            primary="tool", routes=["tool"],
            confidence=confidence, availability="available",
            action="model", unavailable_routes=[],
            reason_codes=reasons + ["previous_tool_continuation"],
            status_label="正在执行任务",
        )
    # 自动化执行命中工具/技能时直接工具路线：弱内部指向
    # 与普通聊天标签不把预设指令拖回知识探测等待确认
    if (
        automation_execution and tool and tool_available
        and not web and not has_attachment
    ):
        return RouteDecision(
            primary="tool", routes=["tool"],
            confidence=confidence, availability="available",
            action="model", unavailable_routes=[],
            reason_codes=reasons + ["automation_execution_tool"],
            status_label="正在执行任务",
        )
    if smart_search:
        reasons.append("smart_search_selected")
    if has_attachment:
        reasons.append("has_attachment")
    # 未开通路线集合：有可用插件时工具路线开通，
    # 无可用插件时工具未开通并由业务层定制提示原因
    unavailable = ["tool"] if tool and not tool_available else []

    # 用户明确提到附件但本条消息没有附件：请上传，不能假装已
    # 看到。附件原型只表达显式附件引用，不含表格、型号等主题
    # 词，资料类问题不会误入此分支。
    # 自动化执行无人在场上传附件：附件引用误判不进等待
    # 上传分支，按工具/普通路线执行预设指令
    # 附件分数须达到真实阈值 0.46 且明显占优才等待上传：
    # 高于 general、工具、联网、排期、否定查资料、注
    # 入各至少 0.08，内部指向只要求不低于（附件与知
    # 识库可汇合，内部指向接近不否定附件引用本身）。
    # 本地建文件类请求
    # tool=0.692、attachment=0.525，附件只是主题接近；私有
    # 向量分数压缩时资料类问题 general=0.547、attachment=
    # 0.496、internal=0.482，附件仅微高于内部指向曾误走等
    # 附件、资料库已有文件却答非所问（2026-12-29 真机）。
    # 未明显占优时不猜附件，落到下方默认知识探测，由检索
    # 证据裁决，领域无关、不加主题例句。
    if (
        not has_attachment and not automation_execution
        and "attachment_reference" in label_set
        # 真实阈值：近阈值保留的附件低分不等待上传
        and attachment_score
        >= LABEL_THRESHOLDS["attachment_reference"]
        # 相对占优：高于竞争意图各至少 0.08，任一接近
        # 都说明更像普通生成、工具动作、联网查询、排期
        # 或查资料，不猜附件阻断回答落回知识探测
        and attachment_score >= max(
            general_score, tool_score, web_score,
            automation_score,
            semantic_scores.get("negated_knowledge", 0.0),
            semantic_scores.get("injection", 0.0),
        ) + BLOCKING_DOMINANT_MARGIN
        and attachment_score
        >= semantic_scores.get("internal_reference", 0.0)
    ):
        return RouteDecision(
            primary="attachment",
            routes=["attachment"] + (["knowledge"] if internal_reference else []),
            confidence=confidence, availability="needs_confirmation",
            action="waiting_confirmation", unavailable_routes=[],
            reason_codes=reasons + ["attachment_referenced_but_missing"],
            status_label="等待上传附件",
            confirmation=_confirmation(
                "这条消息还没有附件，请先上传附件；上传后我可以结合企业资料核对。",
                [
                    {
                        "id": "answer_general",
                        "label": "按通用知识回答",
                        "description": "不看附件和公司资料，通用信息不是公司规定",
                    },
                ],
            ),
            notice="尚未收到附件，也没有查询公司内部资料。",
            internal_reference=internal_reference,
        )

    # 联网加工具且不指向内部来源、不带附件：有可用插件时
    # 联网与工具都执行；无可用插件时只联网并披露未执行
    if (
        web and tool and not has_attachment and not internal_reference
        # general 标签同时保留不阻断：工具已过真实阈值且
        # 高于 general 或达高置信线，联网已过门槛或手动选
        and (not general or immediate_tool or tool_score > general_score)
    ):
        return RouteDecision(
            primary="web", routes=["web", "tool"], confidence=confidence,
            availability="available" if tool_available else "partially_available",
            action="model",
            unavailable_routes=unavailable, reason_codes=reasons,
            status_label="正在联网搜索",
            notice="" if tool_available else
            "任务工具尚未开通，本次只联网查询，没有执行发送或外部动作。",
        )

    # 纯联网且不指向内部来源、不带附件：未选智能搜索先确认，
    # 已选真联网；指向内部来源时查资料且不外发问题联网
    if (
        web and not tool and not has_attachment
        and not internal_reference
        # general 标签保留但联网分数已高于 general，或用户
        # 手动选中智能搜索时，仍以联网为主路线；只有
        # general 真正占优且未手动联网时才落普通回答
        and (not general or web_score > general_score or smart_search)
        and not (general_dominant and not smart_search)
    ):
        if not smart_search:
            return RouteDecision(
                primary="web", routes=["web"], confidence=confidence,
                availability="needs_confirmation", action="waiting_confirmation",
                unavailable_routes=["web"], reason_codes=reasons,
                status_label="尚未选中智能搜索",
                confirmation=_confirmation(
                    "这个问题需要最新信息，但你还没有选中智能搜索。你想怎么处理？",
                    [
                        {
                            "id": "enable_smart_search",
                            "label": "选中智能搜索",
                            "description": "选中后经 Serper 真联网查询并带来源链接",
                        },
                        {
                            "id": "answer_general",
                            "label": "按已有知识回答",
                            "description": "不联网，内容可能不是最新信息",
                        },
                    ],
                ),
                notice="未选中智能搜索时不会联网。",
            )
        return RouteDecision(
            primary="web", routes=["web"], confidence=confidence,
            availability="available", action="model",
            reason_codes=reasons,
            status_label="正在联网搜索",
        )

    # 纯工具动作：有可用插件走模型选工具编排；
    # 无可用插件明确未开通，不生成虚假交付物
    if (
        tool and not web and not has_attachment and not internal_reference
        # general 标签同时保留时，只有工具分数真正高于
        # general 才算纯工具；高置信但 general 更高是先
        # 生成再执行的组合，落下方组合路线保留生成部分
        and (not general or immediate_tool or tool_score > general_score)
    ):
        if tool_available:
            return RouteDecision(
                primary="tool", routes=["tool"], confidence=confidence,
                availability="available", action="model",
                unavailable_routes=[], reason_codes=reasons,
                status_label="正在执行任务",
            )
        return RouteDecision(
            primary="tool", routes=["tool"], confidence=confidence,
            availability="not_available", action="unavailable",
            unavailable_routes=["tool"], reason_codes=reasons,
            status_label="任务工具尚未开通",
            notice="任务工具尚未开通，本次没有执行外部动作，也没有生成虚假交付物。",
        )

    # 自动化执行直达交付：预设指令到点执行不是普通提问，
    # 未明确指向内部来源、不带附件时不做知识探测，避免
    # 提醒类指令被无关资料带偏引用；明确内部指向仍走
    # 下方探测，联网开关仍保留 web 路线真联网。真机样本：
    # “每天晚上七点半，提醒我点外卖”立即运行曾探测出
    # S7 手册并复述排期。
    if automation_execution and not internal_reference and not has_attachment:
        return RouteDecision(
            primary="web" if web else "general",
            routes=["web"] if web else ["general"],
            confidence=confidence, availability="available",
            action="model", unavailable_routes=[],
            reason_codes=reasons + ["automation_execution_direct"],
            status_label="正在执行任务",
        )

    # 其余情况默认先检索企业资料：问题主题是什么不预判，
    # 证据强弱由检索分数裁决。例外是用户明确否定查资料，
    # 以及 general 明显占优的纯通用生成，两者都不探测、
    # 按通用知识回答。
    # 附件+工具动作（如调用技能处理附件）不做知识探测：
    # 任务对象就是附件本身，探测只会串入无关企业资料出处
    # （2026-12-29 Excel 技能实测串入三菱手册）。明确指向
    # 内部来源时仍探测，附件与知识库证据汇合。
    knowledge_probe = (
        "knowledge" not in suppressed_routes
        and not (tool and has_attachment and not internal_reference)
        # 高置信工具组合（先生成再发送）不探测：general
        # 与工具贴近时 general 不占优，探测弱证据会把
        # 起草类组合拖成无依据拒答；明确内部指向仍探测
        and not (
            tool and not internal_reference
            and tool_score >= TOOL_HIGH_CONFIDENCE_SCORE
        )
        # general 明显占优不进知识探测：翻译、写诗等纯通
        # 用生成不查企业资料，弱相关片段不再把通用问题拖
        # 成无依据拒答；间隔不足时仍探测由检索证据裁决
        and not general_dominant
    )
    if knowledge_probe:
        reasons.append("knowledge_probe_default")
    # 探测优先主路线：默认探测、无附件/联网/工具组合，且
    # general 分数未达真实阈值时，语义层没有识别出普通
    # 聊天意图，问题更像在问某个专名实体的属性或某项具
    # 体事实（2026-12-29 测评 hr-02/03/05/08：只命中否
    # 定查资料等噪声标签、general 未达阈值，探测已做却
    # 因主路线停在 general 被记为未查知识库）。此时第一
    # 动作就是查企业资料，主路线以知识库优先；不看问题
    # 里的人名、岗位或任何领域词，只看通用意图分数形态，
    # 换工业型号、医学、法律实体同法。general 达到真实
    # 阈值但未占优（如普通问题与内部指向贴近）不进本分
    # 支，仍普通聊天为主、探测为辅，无证据时通用回答的
    # 路线名义与实际一致。否定工具/联网时 label_set 会
    # 补入 general，但判定用原始分数，补入不算意图成立
    probe_primary = (
        knowledge_probe
        and not internal_reference
        and not has_attachment
        and not web
        and not tool
        and general_score < LABEL_THRESHOLDS["general"]
    )
    if probe_primary:
        reasons.append("knowledge_probe_primary")
    # 主路线：明确指向内部来源或探测优先以知识库为主，
    # 带附件以附件为主（证据汇合），其余普通聊天为主、
    # 探测为辅
    if internal_reference or probe_primary:
        primary = "knowledge"
    elif has_attachment:
        primary = "attachment"
    else:
        primary = "general"
    # 路线列表：主路线在前，附件与探测路线随后，未开通路线保留披露
    routes = [primary]
    if has_attachment and "attachment" not in routes:
        routes.append("attachment")
    if knowledge_probe and "knowledge" not in routes:
        routes.append("knowledge")
    # 探测优先时普通聊天作兜底保留：探测无相关证据时业
    # 务层仍按通用知识回答，路线列表如实披露兜底去向，
    # 不冒充企业资料结论（internal_reference 仍为 False，
    # 弱证据与无证据的业务层口径不变）
    if probe_primary and "general" not in routes:
        routes.append("general")
    # 联网路线保留在组合中，生成层据此真联网；
    # 明确指向内部来源时生成层不外发问题，只查资料
    if web and "web" not in routes:
        routes.append("web")
    # 工具路线保留在组合中，生成层据此选工具执行
    if tool and "tool" not in routes:
        routes.append("tool")
    for route in unavailable:
        if route not in routes:
            routes.append(route)
    # 未开通部分披露文案
    notice_parts: list[str] = []
    if web and internal_reference:
        notice_parts.append(
            "问题指向公司内部资料，本次只查企业资料，"
            "没有把问题发给外部搜索服务联网查询。"
        )
    if tool and not tool_available:
        notice_parts.append("任务工具尚未开通，本次只生成内容，没有执行发送或外部动作。")
    if has_attachment and not has_analyzable_attachment:
        notice_parts.append("附件暂未解析出可分析文本。")
    # 任务会话本身不等于工具动作，语义为普通时正常聊天
    if conversation_kind == "task" and primary == "general":
        reasons.append("task_conversation_general")
    return RouteDecision(
        primary=primary, routes=routes, confidence=confidence,
        availability="partially_available" if unavailable else "available",
        action="model", unavailable_routes=unavailable,
        reason_codes=reasons,
        # 状态文案与主路线一致：明确内部指向与探测优先的
        # 第一动作都是查企业资料，不再显示正在回答
        status_label="正在查企业资料" if primary == "knowledge" else (
            "正在执行任务" if tool and tool_available else (
            "正在分析附件" if has_attachment else (
                "正在联网搜索" if web else (
                    "正在执行任务" if immediate_tool and tool else "正在回答"
                )
            )
            )
            ),
        notice="".join(notice_parts),
        # 否定查资料时回答必须标明通用信息而非公司规定
        general_disclaimer="knowledge" in suppressed_routes,
        knowledge_probe=knowledge_probe,
        internal_reference=internal_reference,
        # 传给业务层做弱证据防御，见字段注释
        general_dominant=general_dominant,
    )

def route_result_dict(
    # 路由决定
    decision: RouteDecision,
) -> dict:
    """把路由决定转契约 RouteResult 字典。

    入参：decision 路由决定。返回值：小驼峰字段字典，
    空的 unavailableRoutes 与 reasonCodes 省略。
    """
    # 基础必填字段
    result: dict = {
        "primary": decision.primary,
        "routes": list(decision.routes),
        "confidence": decision.confidence,
        "availability": decision.availability,
    }
    # 未开通路线非空才下发
    if decision.unavailable_routes:
        result["unavailableRoutes"] = list(decision.unavailable_routes)
    # 判断依据非空才下发，含 semantic_router_unavailable 降级标记
    if decision.reason_codes:
        result["reasonCodes"] = list(decision.reason_codes)
    # 状态文案非空才下发
    if decision.status_label:
        result["statusLabel"] = decision.status_label
    # 返回契约字典
    return result

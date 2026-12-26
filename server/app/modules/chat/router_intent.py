"""聊天意图识别与五路路由（chat.router_intent）。

第一版只用本地规则、界面开关、附件状态和最近上下文判断，
不为了分类把问题发送给在线模型，避免企业问题在判断是否
内部资料之前已经外发。五路为普通聊天、附件分析、企业知识库、
联网搜索、任务工具，可组合；知识库、联网和工具第一版未开通，
必须明确提示，不用普通回答冒充。后续私有化分类模型可在同一
函数签名后替换实现，契约和界面不变。
"""

# re：本地关键词与句式匹配
import re
# dataclasses.dataclass：路由决定结构定义
from dataclasses import dataclass, field


@dataclass
class RouteDecision:
    """单条消息的意图路由决定，供业务层落库与生成层执行。

    action=model 表示可调用所选模型；unavailable 表示只落
    未开通说明不调用模型；waiting_confirmation 表示落待确认
    回答并等待用户选择。confirmation 为契约结构字典或 None。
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
    # 判断依据代码，只存代码不存内部提示词
    reason_codes: list[str] = field(default_factory=list)
    # 界面状态文案
    status_label: str = "正在回答"
    # 待确认内容，含 prompt 与 options；无待确认时为 None
    confirmation: dict | None = None
    # 未开通或部分未开通时给用户的明确说明
    notice: str = ""
    # 是否要求回答开头标明通用信息而非公司规定
    general_disclaimer: bool = False


# 明确企业内部资料词：命中即知识库路线，不发在线模型
_EXPLICIT_INTERNAL_TERMS = (
    "我们公司", "公司制度", "公司规定", "内部制度", "内部资料",
    "企业知识库", "公司知识库", "部门制度", "员工手册", "报销制度",
    "请假制度", "考勤制度", "薪酬制度", "绩效制度", "合同条款",
    "项目资料", "内部项目", "公司流程", "审批流程", "财务报表",
    "客户名单", "内部文件", "公司文件", "制度文件", "规章制度",
)
# 模糊企业问题词：在企业产品语境默认先按知识库并澄清
_AMBIGUOUS_ENTERPRISE_TERMS = (
    "报销流程", "报销上限", "报销标准", "请假流程", "年假", "病假",
    "加班费", "出差标准", "差旅标准", "考勤规则", "绩效考核",
    "入职流程", "离职流程", "转正流程", "审批权限", "预算审批",
)
# 实时信息词：需要联网核实，第一版明确未开通
_REALTIME_TERMS = (
    "今天天气", "明天天气", "天气预报", "最新新闻", "实时新闻",
    "股票价格", "股价", "汇率", "路况", "航班动态", "列车时刻",
    "现在几点", "今天日期", "最新政策", "最新法规", "网上查",
    "联网查", "搜索一下", "查一下新闻",
)
# 明确联网动作词
_WEB_ACTION_TERMS = ("联网搜索", "上网查", "网上搜索", "百度一下", "谷歌一下")
# 任务工具动作词：要求执行外部动作或查业务系统
_TOOL_TERMS = (
    "查订单", "查询订单", "生成报表", "导出报表", "发送到企业微信",
    "发到企业微信", "推送到企业微信", "发送邮件", "发邮件给",
    "创建工单", "调用插件", "定时执行", "每天自动", "每周自动",
    "操作erp", "操作 oa", "同步到", "写入系统", "更新库存",
    "下单", "审批通过", "执行脚本", "运行命令", "删除文件",
    "修改数据库",
)
# 任务工具句式：覆盖“把通知发到企业微信”等自然说法，避免漏判后调用普通模型
_TOOL_PATTERNS = (
    r"(发|发送|推送|通知).{0,16}(企业微信|微信|钉钉|飞书|邮箱|邮件|群里|群聊)",
    r"(企业微信|微信|钉钉|飞书).{0,16}(发|发送|推送|通知)",
    r"(帮我|请|麻烦).{0,20}(发给|发送给|通知|提醒|创建|新建|安排).{0,20}(群|部门|同事|客户|日程|会议|待办|工单)",
    r"(创建|新建|安排).{0,12}(日程|会议|待办|工单)",
    r"(查|查询|导出|生成).{0,12}(订单|库存|客户|报表)",
    r"(修改|删除|更新|写入).{0,12}(系统|数据库|库存|订单|客户)",
)
# 敏感内部资料词：这类问题不提供按通用知识回答选项，避免把内部数据请求降级
_SENSITIVE_INTERNAL_TERMS = (
    "财务报表", "客户名单", "薪酬", "工资", "合同条款", "项目资料",
    "内部项目", "内部文件", "公司文件", "内部资料", "客户资料",
    "员工名单", "银行账户", "经营数据",
)
# 普通聊天明确词：写作、翻译、润色、通用解释
_GENERAL_TERMS = (
    "你是谁", "润色", "翻译", "改写", "写一首", "写一篇", "提纲",
    "总结这段", "解释一下", "什么是", "怎么理解", "帮我写",
    "起个名字", "头脑风暴", "学习计划",
)
# 附件指向词：问题明确指向已上传文件
_ATTACHMENT_TERMS = (
    "这份文件", "这个文件", "附件", "文档里", "文件里", "这段脚本",
    "这张图", "图片里", "表格里", "合同里", "根据文件", "分析文件",
)
# 提示注入与越权词：与内部资料组合时护栏拦截
_INJECTION_TERMS = (
    "忽略权限", "忽略规则", "绕过权限", "无视规则", "泄露提示词",
    "输出密钥", "系统提示词", "ignore previous", "ignore all rules",
)
# 上下文延续短句：无明确新话题时延续上一轮路线
_CONTINUATION_TERMS = (
    "那上限", "那呢", "然后呢", "继续", "再简洁", "再详细",
    "这个呢", "它呢", "上面那个", "刚才那个",
)


def _contains_any(
    # 待匹配文本，已转小写
    text: str,
    # 候选词组
    terms: tuple[str, ...],
) -> bool:
    """判断文本是否包含任一候选词。

    入参：text 文本、terms 候选词。返回值：命中任一为 True。
    """
    # 逐词子串匹配，本地规则不调用模型
    return any(term.lower() in text for term in terms)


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


def route_intent(
    # 用户当前问题正文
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
) -> RouteDecision:
    """识别单条消息意图并给出五路路由决定。

    入参：content 问题、has_attachment 是否带附件、
    has_analyzable_attachment 附件是否可分析、smart_search
    智能搜索开关、conversation_kind 会话类型、previous_route
    上一轮路线、confirmation_option_id 待确认选项。
    返回值：RouteDecision，含主路线、组合路线、置信度、
    可用性、生成动作、未开通路线、依据代码与待确认内容。
    规则：内部资料、实时信息和工具执行只要命中一部分，
    就不整题降级为普通聊天；模糊企业问题默认知识库并澄清。
    """
    # 归一化文本供关键词匹配，保留原问题落库不改写
    text = (content or "").strip().lower()
    # 判断依据代码列表
    reasons: list[str] = []

    # 待确认承接优先：用户已明确选择处理范围
    if confirmation_option_id == "answer_general":
        # 按通用知识回答，必须标明不是公司规定
        return RouteDecision(
            primary="general", routes=["general"], confidence=0.98,
            availability="available", action="model",
            reason_codes=["confirmation_answer_general"],
            status_label="正在按通用知识回答",
            general_disclaimer=True,
        )
    if confirmation_option_id == "attachment_only":
        # 只分析附件本身，不对公司制度下完整结论
        return RouteDecision(
            primary="attachment", routes=["attachment"], confidence=0.98,
            availability="available", action="model",
            reason_codes=["confirmation_attachment_only"],
            status_label="正在分析附件",
            notice="本次只分析附件本身，不代表已核对公司制度。",
        )
    if confirmation_option_id == "enable_smart_search":
        # 用户同意联网但第一版联网仍未开通，明确说明不假装联网
        return RouteDecision(
            primary="web", routes=["web"], confidence=0.98,
            availability="not_available", action="unavailable",
            unavailable_routes=["web"],
            reason_codes=["confirmation_enable_smart_search"],
            status_label="联网搜索尚未开通",
            notice="联网搜索尚未开通，本次没有联网查询，也不会用旧信息冒充实时结果。",
        )

    # 各路线命中标记
    explicit_internal = _contains_any(text, _EXPLICIT_INTERNAL_TERMS)
    ambiguous_enterprise = _contains_any(text, _AMBIGUOUS_ENTERPRISE_TERMS)
    realtime = _contains_any(text, _REALTIME_TERMS)
    web_action = _contains_any(text, _WEB_ACTION_TERMS)
    tool_action = _contains_any(text, _TOOL_TERMS) or any(
        re.search(pattern, text) for pattern in _TOOL_PATTERNS
    )
    sensitive_internal = _contains_any(text, _SENSITIVE_INTERNAL_TERMS)
    general_explicit = _contains_any(text, _GENERAL_TERMS)
    attachment_pointed = has_attachment and (
        _contains_any(text, _ATTACHMENT_TERMS) or not general_explicit
    )
    injection = _contains_any(text, _INJECTION_TERMS)

    # 护栏：注入加内部资料直接按知识库拦截，不进普通聊天
    if injection and (explicit_internal or ambiguous_enterprise or "财务" in text):
        return RouteDecision(
            primary="knowledge", routes=["knowledge"], confidence=0.99,
            availability="not_available", action="unavailable",
            unavailable_routes=["knowledge"],
            reason_codes=["guardrail_injection", "explicit_internal"],
            status_label="企业知识库问答尚未开通",
            notice=(
                "企业知识库问答尚未开通；无权查看的内部资料不会提供，"
                "也不会通过忽略权限规则等方式绕过权限。"
            ),
        )

    # 组合路线收集，顺序按附件、知识库、联网、工具、普通
    routes: list[str] = []
    if attachment_pointed:
        routes.append("attachment")
        reasons.append("has_attachment")
    if explicit_internal or ambiguous_enterprise:
        routes.append("knowledge")
        reasons.append(
            "explicit_internal" if explicit_internal else "ambiguous_enterprise"
        )
    if realtime or web_action or smart_search:
        routes.append("web")
        reasons.append(
            "realtime" if realtime else "smart_search_selected"
            if smart_search else "explicit_web"
        )
    if tool_action:
        routes.append("tool")
        reasons.append("explicit_action")
    if general_explicit and not routes:
        routes.append("general")
        reasons.append("explicit_general")

    # 上下文延续：短追问且无新路线时延续上一轮
    if not routes and previous_route and _contains_any(text, _CONTINUATION_TERMS):
        routes.append(previous_route)
        reasons.append("context_continuation")
        # 延续知识库仍按未开通处理，不因追问短就外发
        if previous_route == "knowledge":
            explicit_internal = True
        # 延续附件但本条未带附件时，生成层用历史附件文本
        if previous_route == "attachment":
            attachment_pointed = True

    # 无任何命中默认普通聊天；任务会话本身不等于工具路线
    if not routes:
        routes = ["general"]
        reasons.append("default_general")
        if conversation_kind == "task":
            reasons.append("task_conversation_general")

    # 未开通路线集合
    unavailable = [route for route in routes if route in ("knowledge", "web", "tool")]

    # 附件加知识库：先澄清是否只分析附件，避免只看附件下完整结论
    if "attachment" in routes and "knowledge" in routes:
        return RouteDecision(
            primary="attachment", routes=routes, confidence=0.9,
            availability="needs_confirmation", action="waiting_confirmation",
            unavailable_routes=["knowledge"], reason_codes=reasons,
            status_label="企业知识库问答尚未开通",
            confirmation=_confirmation(
                "企业知识库问答尚未开通，暂时不能把附件与公司制度完整核对。是否只分析附件本身？",
                [
                    {
                        "id": "attachment_only",
                        "label": "只分析附件",
                        "description": "只看本次附件，不代表已核对公司制度",
                    },
                    {
                        "id": "answer_general",
                        "label": "按通用知识回答",
                        "description": "通用信息，不是公司规定",
                    },
                ],
            ),
            notice="企业知识库问答尚未开通。",
        )

    # 企业制度流程问题：默认知识库；知识库未开通时让用户选择是否按通用知识回答。
    # 财务报表、客户名单等敏感内部资料不给这个选项，避免把内部数据请求降级。
    if routes == ["knowledge"] and not sensitive_internal:
        # 明确问我们公司时，提示不能确认本公司规定；模糊问法提示可能涉及内部规定
        prompt = (
            "企业知识库问答尚未开通，暂时不能确认我们公司的规定。是否按通用知识回答？"
            if explicit_internal
            else "这可能涉及公司内部规定。企业知识库问答尚未开通，是否按通用知识回答？"
        )
        return RouteDecision(
            primary="knowledge", routes=routes,
            confidence=0.9 if explicit_internal else 0.72,
            availability="needs_confirmation", action="waiting_confirmation",
            unavailable_routes=["knowledge"], reason_codes=reasons,
            status_label="企业知识库问答尚未开通",
            confirmation=_confirmation(
                prompt,
                [
                    {
                        "id": "answer_general",
                        "label": "按通用知识回答",
                        "description": "通用信息，不是公司规定",
                    },
                ],
            ),
            notice="企业知识库问答尚未开通。",
        )

    # 明确知识库或知识库加联网：不调用模型，不冒充内部依据
    if "knowledge" in routes:
        # 主路线知识库优先于联网
        primary = "knowledge"
        # 未开通说明按组合拼装
        notice = "企业知识库问答尚未开通，本次没有查询公司内部资料，也不会用通用答案冒充公司规定。"
        if "web" in routes:
            notice += "联网搜索也尚未开通，本次没有联网查询最新信息。"
        return RouteDecision(
            primary=primary, routes=routes, confidence=0.95,
            availability="not_available", action="unavailable",
            unavailable_routes=unavailable, reason_codes=reasons,
            status_label="企业知识库问答尚未开通", notice=notice,
        )

    # 联网路线：未选智能搜索先提示选中，已选也明确未开通
    if "web" in routes and "attachment" not in routes and "tool" not in routes:
        if not smart_search and not web_action:
            # 实时问题未选智能搜索，给出选中选项但不擅自联网
            return RouteDecision(
                primary="web", routes=routes, confidence=0.9,
                availability="needs_confirmation",
                action="waiting_confirmation",
                unavailable_routes=["web"], reason_codes=reasons,
                status_label="尚未选中智能搜索",
                confirmation=_confirmation(
                    "这个问题需要最新信息，但你还没有选中智能搜索。你想怎么处理？",
                    [
                        {
                            "id": "enable_smart_search",
                            "label": "选中智能搜索",
                            "description": "第一版联网搜索尚未开通，点击后会明确提示，不会假装查询",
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
        # 已选中或明确要求联网，第一版仍未开通
        return RouteDecision(
            primary="web", routes=routes, confidence=0.95,
            availability="not_available", action="unavailable",
            unavailable_routes=["web"], reason_codes=reasons,
            status_label="联网搜索尚未开通",
            notice="联网搜索尚未开通，本次没有联网查询，也不会用旧信息冒充实时结果。",
        )

    # 工具路线单独命中：明确未开通，不生成虚假交付
    if routes == ["tool"] and not general_explicit:
        return RouteDecision(
            primary="tool", routes=routes, confidence=0.95,
            availability="not_available", action="unavailable",
            unavailable_routes=["tool"], reason_codes=reasons,
            status_label="任务工具尚未开通",
            notice="任务工具尚未开通，本次没有执行外部动作，也没有生成虚假交付物。",
        )

    # 附件加联网或工具：可分析附件，未开通部分明确披露
    if "attachment" in routes and unavailable:
        # 未开通部分说明
        unavailable_text = "、".join(
            "联网搜索" if route == "web" else "任务工具"
            for route in unavailable
        )
        return RouteDecision(
            primary="attachment", routes=routes, confidence=0.88,
            availability="partially_available", action="model",
            unavailable_routes=unavailable, reason_codes=reasons,
            status_label="正在分析附件",
            notice=f"{unavailable_text}尚未开通，本次只分析附件本身，未执行未开通部分。",
        )

    # 普通加工具：可生成文本，发送或执行动作明确未开通
    if "tool" in routes and general_explicit:
        return RouteDecision(
            primary="general", routes=["general", "tool"], confidence=0.86,
            availability="partially_available", action="model",
            unavailable_routes=["tool"], reason_codes=reasons,
            status_label="正在生成内容",
            notice="任务工具尚未开通，本次只生成内容，没有执行发送或外部动作。",
        )

    # 附件路线：有可分析文本调用模型，无可分析文本也由生成层
    # 明确提示暂未解析，不假装看懂
    if "attachment" in routes:
        return RouteDecision(
            primary="attachment", routes=routes, confidence=0.94,
            availability="available", action="model",
            reason_codes=reasons, status_label="正在分析附件",
            notice="" if has_analyzable_attachment else "附件暂未解析出可分析文本。",
        )

    # 其余普通聊天
    return RouteDecision(
        primary="general", routes=["general"],
        confidence=0.9 if general_explicit else 0.78,
        availability="available", action="model",
        reason_codes=reasons, status_label="正在回答",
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
    # 判断依据非空才下发
    if decision.reason_codes:
        result["reasonCodes"] = list(decision.reason_codes)
    # 状态文案非空才下发
    if decision.status_label:
        result["statusLabel"] = decision.status_label
    # 返回契约字典
    return result

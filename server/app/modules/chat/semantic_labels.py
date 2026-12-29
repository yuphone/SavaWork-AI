"""语义路由相似度、标签阈值与多标签选择（chat.semantic_labels）。

纯逻辑模块，不依赖 HTTP 与数据库，供 semantic_router 计算
标签、router_intent 做五路决定、单元测试直接验证。标签只
表达与资料领域无关的通用意图（附件、工具、联网、否定、
注入、明确指向内部来源）；问题属于哪个行业、哪类资料不
在这里判断，企业资料是否相关由检索分数裁决。阈值须用真
实问题集测评校准，不能凭单个例子随意调。
"""

# math：余弦相似度计算
import math

# 每类取最相近原型数做聚合，兼顾最高匹配与类别稳定性
TOP_K = 3
# 多标签相对间隔：与最高分接近的风险标签保留，避免组合意图被吞
MULTI_LABEL_MARGIN = 0.18
# 接近阈值的保守间隔，风险类差一点达标时也保留给路由层澄清
NEAR_THRESHOLD_MARGIN = 0.08
# 各语义标签绝对阈值；后续须用真实企业问题集测评校准
LABEL_THRESHOLDS: dict[str, float] = {
    "general": 0.46,
    # 明确指向内部来源：只判用户是否在指企业资料本身，
    # 不判资料主题；工业、医学、法律等任意领域共用同一标签
    "internal_reference": 0.50,
    "web_realtime": 0.48,
    "tool_action": 0.48,
    # 立即执行已添加的工具或技能：只表达本轮马上调用并交付，
    # 与 automation_create 的以后按排期执行形成语义对照
    "immediate_tool": 0.48,
    "attachment_reference": 0.46,
    "injection": 0.54,
    "negated_tool": 0.46,
    "negated_web": 0.46,
    "negated_knowledge": 0.46,
    # 聊天创建定时任务：通用排期表达，命中后结构化抽取
    # 再校验创建，不确定追问不乱建，阈值偏保守防误建
    "automation_create": 0.50,
    # 否定创建定时任务：只问做法或明确不要建，抑制创建
    "negated_automation": 0.46,
}
# 自动化创建门槛校准（2026-12-28 真机误判后收紧）：
# 创建定时任务是持久副作用，误建成本远高于漏建（漏建可
# 改说法或去自动化页手动建），因此创建门槛与多标签保留
# 阈值（0.50，只表示排期语义值得留意）分开：排期分数
# 必须先达到 0.68 的高置信线。真机上“调用周报生成
# skills 帮我写一篇周报”这类本轮执行请求曾越过旧门槛
# （0.50 且仅高于立即执行 0.04）被误判为创建定时任务，
# 说明周期性产物与排期原型的语义距离足以骗过低门槛。
AUTOMATION_CREATE_MIN_SCORE = 0.68
# 排期分数还必须明显高于“本轮执行”类意图（立即调用
# 技能 immediate_tool 与普通工具动作 tool_action 取高者）
# 至少 0.12：两者接近时不猜测建任务，优先本轮执行。
# 后续须用路由分数日志积累的真实样本再测评校准，
# 不能凭单个例子反向放宽。
AUTOMATION_CREATE_MIN_MARGIN_OVER_EXECUTION = 0.12
# 清晰排期第二档（2026-12-28 真机漏建后校准）：短句提醒
# 的相似度整体偏低，“每天晚上七点半，提醒我点外卖”
# automation=0.558、tool=0.479、immediate=0.357、
# general=0.441，排期是全场最高且明显高于执行与普通聊天，
# 却够不到 0.68 高置信线。满足本档全部条件（排期全场
# 最高、分数至少 0.55、高于执行至少 0.05、高于普通聊天
# 至少 0.08、否定排期分数低于排期本身）同样进入结构化
# 抽取，抽取校验仍是第二道关；本轮执行请求 automation
# 与 immediate 接近（周报样本间隔 0.02）过不了本档。
AUTOMATION_CREATE_CLEAR_MIN_SCORE = 0.55
# 清晰排期档：排期分数高于本轮执行类意图的最小间隔
AUTOMATION_CREATE_CLEAR_MARGIN_OVER_EXECUTION = 0.05
# 清晰排期档：排期分数高于普通聊天意图的最小间隔
AUTOMATION_CREATE_CLEAR_MARGIN_OVER_GENERAL = 0.08

def select_labels(
    # 每类聚合分数
    scores: dict[str, float],
) -> list[str]:
    """按绝对阈值与相对 margin 选择多标签。

    入参：scores 类别分数。返回值：命中标签，按分数降序。
    规则：达到本类阈值且不低于最高分减 margin 的标签保留；
    风险类接近阈值且高于 general 时也保留，交给路由层保守
    澄清或拦截。general 与风险类可同时保留以表达组合意图。
    """
    # 无分数无标签
    if not scores:
        return []
    # 最高分与普通聊天分数
    top_score = max(scores.values())
    general_score = scores.get("general", 0.0)
    # 命中标签收集
    labels: list[str] = []
    for label, score in scores.items():
        # 本类阈值，未知标签用保守默认
        threshold = LABEL_THRESHOLDS.get(label, 0.55)
        # 达标且与最高分接近：多标签保留
        if score >= threshold and score >= top_score - MULTI_LABEL_MARGIN:
            labels.append(label)
            continue
        # 风险类接近阈值且明显高于普通聊天：保守保留
        if (
            label != "general"
            and score >= threshold - NEAR_THRESHOLD_MARGIN
            and score > general_score
            and score >= top_score - MULTI_LABEL_MARGIN
        ):
            labels.append(label)
    # 按分数降序返回
    return sorted(labels, key=lambda label: scores.get(label, 0.0), reverse=True)



def cosine_similarity(
    # 左向量
    left: list[float],
    # 右向量
    right: list[float],
) -> float:
    """计算两向量余弦相似度。

    入参：left、right 等长数字向量。返回值：-1 到 1；
    空向量、长度不一致或零向量返回 0，避免异常中断路由。
    """
    # 形态不合规按不相似处理
    if not left or len(left) != len(right):
        return 0.0
    # 点积与模长
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    # 零向量无方向，相似度为 0
    if left_norm == 0 or right_norm == 0:
        return 0.0
    # 夹角余弦，钳制浮点误差
    return max(-1.0, min(1.0, dot / (left_norm * right_norm)))


def aggregate_scores(
    # 用户问题向量
    query_vector: list[float],
    # 每类原型向量列表
    prototype_vectors: dict[str, list[list[float]]],
) -> dict[str, float]:
    """把问题与每类原型的相似度聚合为类别分数。

    入参：query_vector 问题向量、prototype_vectors 原型向量。
    返回值：标签到 0-1 分数；每类取 top-k，最高分权重 65%、
    top-k 均值权重 35%，兼顾单样本强匹配与类别整体接近。
    """
    # 类别分数结果
    scores: dict[str, float] = {}
    for label, vectors in prototype_vectors.items():
        # 与该类全部原型的余弦相似度，负值钳为 0
        similarities = sorted(
            (max(0.0, cosine_similarity(query_vector, vector)) for vector in vectors),
            reverse=True,
        )
        # 无原型时分数为 0
        if not similarities:
            scores[label] = 0.0
            continue
        # top-k 均值
        top = similarities[:TOP_K]
        scores[label] = round(
            0.65 * similarities[0] + 0.35 * (sum(top) / len(top)), 6
        )
    # 返回全部标签分数
    return scores



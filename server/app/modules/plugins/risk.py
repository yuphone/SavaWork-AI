"""插件工具风险分级与参数处理纯逻辑（plugins.risk）。

拍板口径：高风险工具逐次人工确认，只读工具直接执行。
分级只认确定性信号，不靠工具名关键词猜语义：MCP 工具
annotations 明确 readOnlyHint=true 且非 destructiveHint
才算只读；管理员对市场插件的逐工具覆盖优先；其余一律
按高风险处理（未知即确认，宁可多问一次不误执行发送、
写入、删除、审批、付款类动作）。本模块同时提供参数
schema 基本校验与参数脱敏摘要，确认弹窗、审计与模型
回填共用同一口径，敏感值永不进摘要与日志。
"""

# re：敏感键名匹配，确定性安全护栏不参与语义分类
import re
# typing.Any：参数与 schema 为任意 JSON 结构
from typing import Any

# 只读风险等级：直接执行
RISK_READ = "read"
# 高风险等级：逐次人工确认后才执行
RISK_HIGH = "high"

# 敏感参数键名模式：命中即打码，覆盖中英文常见密钥字段
_SENSITIVE_KEY_PATTERN = re.compile(
    r"(password|passwd|secret|token|api[_-]?key|access[_-]?key|"
    r"authorization|credential|private[_-]?key|密码|密钥|令牌)",
    re.IGNORECASE,
)
# 摘要中单个字符串保留上限字符，超限截断并标记
_SUMMARY_STRING_MAX = 200
# 摘要递归深度上限，防深层嵌套参数撑爆审计与弹窗
_SUMMARY_DEPTH_MAX = 4
# 摘要中列表保留元素上限
_SUMMARY_LIST_MAX = 20


def classify_tool_risk(
    # 工具清单条目，含 name 与 annotations
    tool: dict,
    # 管理员逐工具覆盖映射，工具名到 read/high，可为空
    overrides: dict | None = None,
) -> tuple[str, str]:
    """判定单个 MCP 工具的风险等级与判定依据。

    入参：tool 工具条目、overrides 管理员覆盖映射。
    返回值：(风险等级 read/high, 判定依据人话)。
    规则：管理员覆盖优先；annotations.readOnlyHint 为
    true 且 destructiveHint 不为 true 才只读；其余一律
    高风险，未知工具不默认放行。
    """
    # 工具名，覆盖映射按名匹配
    name = str(tool.get("name") or "")
    # 管理员覆盖优先，只认 read/high 两值
    if overrides and overrides.get(name) in (RISK_READ, RISK_HIGH):
        return overrides[name], "管理员已为该工具设定风险等级"
    # annotations 形态异常按无标注处理
    annotations = tool.get("annotations")
    annotations = annotations if isinstance(annotations, dict) else {}
    # 破坏性标注直接高风险，即使同时标了只读也不放行
    if annotations.get("destructiveHint") is True:
        return RISK_HIGH, "工具标注为破坏性操作"
    # 明确只读标注才直接执行
    if annotations.get("readOnlyHint") is True:
        return RISK_READ, "工具标注为只读"
    # 无明确只读标注一律逐次确认
    return RISK_HIGH, "工具未标注只读，按高风险逐次确认"


def validate_tool_arguments(
    # 工具参数 schema，MCP inputSchema，形态异常按无约束处理
    schema: Any,
    # 模型给出的参数字典
    arguments: Any,
) -> str | None:
    """按工具 inputSchema 做基本参数校验，调用前拦截乱填。

    入参：schema 参数 schema、arguments 参数字典。
    返回值：校验通过返回 None；不通过返回人话原因，
    调用方据此不执行并把原因回填模型修正，不乱调外部服务。
    校验范围：参数须为对象、required 必填齐全、properties
    中已声明字段的基本类型与 enum；未声明字段不拦截，
    完整 JSON Schema 校验留待后续，不冒充已全量校验。
    """
    # 参数必须是对象，模型给数组或标量直接拒绝
    if not isinstance(arguments, dict):
        return "工具参数必须是对象"
    # schema 不是对象时无从校验，按无约束放行
    if not isinstance(schema, dict):
        return None
    # 必填字段逐个检查，缺失或为空值都算未填
    required = schema.get("required")
    if isinstance(required, list):
        for field_name in required:
            # 必填字段名只认字符串
            if not isinstance(field_name, str):
                continue
            # 缺失或 None 视为未填
            if arguments.get(field_name) is None:
                return f"工具参数缺少必填项 {field_name}"
    # 已声明字段的基本类型与枚举校验
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for field_name, field_schema in properties.items():
            # 未传的选填字段跳过
            if field_name not in arguments or arguments[field_name] is None:
                continue
            # 字段 schema 形态异常跳过不误杀
            if not isinstance(field_schema, dict):
                continue
            # 取实际参数值
            value = arguments[field_name]
            # 枚举校验：值必须在声明集合内
            enum_values = field_schema.get("enum")
            if isinstance(enum_values, list) and value not in enum_values:
                return f"工具参数 {field_name} 不在允许取值内"
            # 基本类型校验，type 可为字符串或字符串列表
            declared = field_schema.get("type")
            declared_types = (
                [declared] if isinstance(declared, str)
                else declared if isinstance(declared, list) else []
            )
            # 有声明类型才校验，任一匹配即通过
            if declared_types and not any(
                _type_matches(value, str(item)) for item in declared_types
            ):
                return f"工具参数 {field_name} 类型不正确"
    # 全部基本校验通过
    return None


def _type_matches(
    # 参数实际值
    value: Any,
    # schema 声明类型名
    declared_type: str,
) -> bool:
    """判断参数值是否匹配 JSON Schema 基本类型。

    入参：value 实际值、declared_type 声明类型。
    返回值：匹配返回 True；未知类型名按放行处理不误杀。
    """
    # 字符串类型
    if declared_type == "string":
        return isinstance(value, str)
    # 整数类型，布尔是 int 子类须排除
    if declared_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    # 数值类型，整数与浮点都算，布尔排除
    if declared_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    # 布尔类型
    if declared_type == "boolean":
        return isinstance(value, bool)
    # 对象类型
    if declared_type == "object":
        return isinstance(value, dict)
    # 数组类型
    if declared_type == "array":
        return isinstance(value, list)
    # 空类型
    if declared_type == "null":
        return value is None
    # 未知类型名不拦截
    return True


def summarize_arguments(
    # 原始参数字典或任意 JSON 值
    value: Any,
    # 当前递归深度，内部使用
    _depth: int = 0,
) -> Any:
    """生成参数脱敏摘要，供确认弹窗、审计与出参展示。

    入参：value 原始参数、_depth 递归深度。
    返回值：脱敏后的 JSON 结构：敏感键值打码为 ***，
    长字符串截断，列表与嵌套深度封顶。完整参数只在
    待确认密文里短期存放，摘要永不含密钥明文。
    """
    # 深度封顶后只留占位，防深层结构撑爆
    if _depth > _SUMMARY_DEPTH_MAX:
        return "…"
    # 字典逐键脱敏，敏感键直接打码不递归看值
    if isinstance(value, dict):
        return {
            str(key): (
                "***"
                if _SENSITIVE_KEY_PATTERN.search(str(key))
                else summarize_arguments(item, _depth + 1)
            )
            for key, item in value.items()
        }
    # 列表逐项脱敏并封顶个数
    if isinstance(value, list):
        # 截取前若干项递归脱敏
        items = [
            summarize_arguments(item, _depth + 1)
            for item in value[:_SUMMARY_LIST_MAX]
        ]
        # 超限追加省略标记，明示摘要不完整
        if len(value) > _SUMMARY_LIST_MAX:
            items.append(f"…共 {len(value)} 项")
        return items
    # 长字符串截断并标记原长
    if isinstance(value, str) and len(value) > _SUMMARY_STRING_MAX:
        return value[:_SUMMARY_STRING_MAX] + f"…（共 {len(value)} 字）"
    # 其余标量原样保留
    return value


def truncate_text(
    # 待截断文本
    text: str,
    # 保留上限字符
    max_chars: int,
) -> str:
    """截断文本并标记已截断，结果摘要与模型回填共用。

    入参：text 原文、max_chars 上限。
    返回值：未超限原样返回；超限保留前段加截断标记。
    """
    # 未超限原样返回
    if len(text) <= max_chars:
        return text
    # 超限截断并明示原长，不假装完整
    return text[:max_chars] + f"\n…（已截断，原文共 {len(text)} 字）"

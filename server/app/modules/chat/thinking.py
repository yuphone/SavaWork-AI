"""深度思考供应商参数适配（chat.thinking）。

不同供应商开启深度思考的参数不同，不能只靠界面开关或提示词。
本模块只做纯参数组装：已知混合思考模型按官方参数显式开启或
关闭；未知模型只使用管理员预留的 providerParams；仅思考模型
不伪造关闭能力。模型是否支持深度思考仍以官方模型文档和
管理员配置为准，名称推断只用于选择参数格式。
"""


def thinking_params(
    # 实际调用模型名，已处理 reasoningModelName 切换
    model_name: str,
    # 模型参数 JSON，含 supportsDeepThinking 与 providerParams
    params: dict,
    # 用户本次是否选中深度思考
    deep_thinking: bool,
) -> dict:
    """组装深度思考请求参数。

    入参：model_name 模型名、params 模型参数、deep_thinking
    本次是否开启。返回值：可合并进 OpenAI 兼容请求体的字典。
    DeepSeek Flash/V4 使用 thinking.type 与 reasoning_effort；
    已标记支持深度思考的 Qwen 混合模型使用 enable_thinking；
    providerParams 可覆盖已知参数，供新供应商适配。
    """
    # 归一化模型名供已知供应商匹配
    name = (model_name or "").strip().lower()
    # 待合并参数，默认不向未知模型乱传供应商字段
    result: dict = {}

    # DeepSeek Flash/V4 为混合思考且默认开启，必须显式开关
    if name.startswith(("deepseek-flash", "deepseek-v4")):
        result["thinking"] = {
            "type": "enabled" if deep_thinking else "disabled"
        }
        result["reasoning_effort"] = "high" if deep_thinking else "none"
    # Qwen 混合思考模型用 enable_thinking；仅管理员已确认支持时传参，
    # 避免给不支持该字段的 Qwen Instruct 模型发送非法参数
    elif name.startswith("qwen") and params.get("supportsDeepThinking") is True:
        result["enable_thinking"] = bool(deep_thinking)

    # 管理员预留供应商参数最后合并，可适配新模型或覆盖默认强度；
    # 核心字段由调用方再次过滤，禁止覆盖 model/messages/stream
    provider_params = params.get("providerParams")
    if deep_thinking and isinstance(provider_params, dict):
        for key, value in provider_params.items():
            result[str(key)] = value
    # 返回参数字典
    return result

"""模型类型与连通测试纯逻辑（models.model_capabilities）。

modelType 与 embeddingDimensions 存 models.params JSON，历史
模型缺省 chat。本模块不依赖数据库与 HTTP，供业务层统一默认
隔离、员工列表过滤、连通测试请求形态与单元测试复用。
"""


def model_type_from_params(
    # 模型 params JSON，形态未知
    params: object,
) -> str:
    """从 params 读取模型类型，历史缺省 chat。

    入参：params 原始 JSON。返回值：chat/embedding/reranker；
    只认显式 embedding 与 reranker，其余历史值统一 chat。
    """
    # 非字典按历史模型处理
    values = params if isinstance(params, dict) else {}
    # 显式类型才算向量或重排序模型
    if values.get("modelType") in ("embedding", "reranker"):
        return values["modelType"]
    return "chat"


def embedding_dimensions_from_params(
    # 模型 params JSON，形态未知
    params: object,
) -> int | None:
    """从 params 读取向量维度，未配置返回 None。

    入参：params 原始 JSON。返回值：1-65536 正整数或 None；
    布尔与非法历史值不传给供应商。
    """
    # 非字典无维度
    values = params if isinstance(params, dict) else {}
    # 原始维度
    value = values.get("embeddingDimensions")
    # 合法正整数才返回
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65536:
        return value
    # 未配置用供应商默认维度
    return None


def same_type_models(
    # 模型行列表，每行含 params 属性
    models: list,
    # 目标类型 chat/embedding/reranker
    target_type: str,
) -> list:
    """筛同类型模型，默认隔离统一口径。

    入参：models 模型行、target_type 目标类型。
    返回值：同类型模型行，保持原顺序。
    """
    # 按 params.modelType 过滤，历史缺省 chat
    return [
        item for item in models
        if model_type_from_params(getattr(item, "params", None)) == target_type
    ]


def chat_completions_url(
    # 已校验归一化服务地址
    base_url: str,
) -> str:
    """拼 OpenAI 兼容对话地址，已完整时不重复拼。

    入参：base_url 服务地址。返回值：完整对话接口地址。
    """
    # 完整地址原样用
    if base_url.endswith("/chat/completions"):
        return base_url
    # 向量完整地址换成对话尾段
    if base_url.endswith("/embeddings"):
        return base_url[: -len("/embeddings")] + "/chat/completions"
    # 常规地址补对话路径
    return base_url + "/chat/completions"


def embeddings_url(
    # 已校验归一化服务地址
    base_url: str,
) -> str:
    """拼 OpenAI 兼容向量地址，已完整时不重复拼。

    入参：base_url 服务地址。返回值：完整 embeddings 地址。
    """
    # 完整向量地址原样用
    if base_url.endswith("/embeddings"):
        return base_url
    # 对话完整地址换成向量尾段
    if base_url.endswith("/chat/completions"):
        return base_url[: -len("/chat/completions")] + "/embeddings"
    # 常规地址补向量路径
    return base_url + "/embeddings"


def rerank_url(
    # 已校验归一化服务地址
    base_url: str,
) -> str:
    """拼重排序接口地址，已完整时不重复拼。

    入参：base_url 服务地址。返回值：完整 rerank 地址。
    """
    if base_url.endswith("/rerank"):
        return base_url
    for suffix in ("/chat/completions", "/embeddings"):
        if base_url.endswith(suffix):
            return base_url[: -len(suffix)] + "/rerank"
    return base_url + "/rerank"


def model_test_request(
    # 模型类型 chat/embedding
    target_type: str,
    # 服务商真实模型名
    model_name: str,
    # 已校验归一化服务地址
    base_url: str,
    # 向量维度，未配置为 None
    dimensions: int | None,
) -> tuple[str, dict]:
    """组装按模型类型区分的连通测试请求。

    入参：类型、模型名、地址、维度。返回值：(接口地址, 请求体)。
    chat 发最小对话；embedding 发单条 ping。维度只作本地校验，
    绝不传 dimensions：vLLM 部署的 Qwen3-Embedding 不支持
    matryoshka 裁剪维度，带 dimensions 会被 400 拒绝；在线
    供应商默认维度与配置一致时同样无需传。
    """
    # 重排序模型走 rerank 最小打分
    if target_type == "reranker":
        return rerank_url(base_url), {
            "model": model_name,
            "query": "ping",
            "documents": ["ping"],
        }
    # 向量模型走 embeddings，请求体不带 dimensions
    if target_type == "embedding":
        # dimensions 参数保留入参兼容，本地校验在响应侧做
        _ = dimensions
        payload: dict = {"model": model_name, "input": ["ping"]}
        return embeddings_url(base_url), payload
    # 对话模型最小请求
    return chat_completions_url(base_url), {
        "model": model_name,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }


def model_test_response_ok(
    # 供应商 JSON 响应，形态未知
    data: object,
    # 模型类型 chat/embedding
    target_type: str,
    # 配置向量维度，未配置为 None，只本地校验返回长度
    dimensions: int | None = None,
) -> bool:
    """判断连通测试响应是否符合 OpenAI 兼容形态。

    入参：data 响应、target_type 类型、dimensions 配置维度。
    返回值：chat 有 choices、embedding 有非空数字向量且
    （配置维度时）长度与配置一致时 True；带 error 恒 False。
    """
    # 非对象或带 error 不算连通
    if not isinstance(data, dict) or data.get("error"):
        return False
    # 对话形态
    if target_type == "chat":
        return isinstance(data.get("choices"), list) and bool(data["choices"])
    # 重排序形态：results 非空且带分数
    if target_type == "reranker":
        results = data.get("results")
        return (
            isinstance(results, list) and bool(results)
            and isinstance(results[0], dict)
            and isinstance(results[0].get("relevance_score"), (int, float))
        )
    # 向量形态
    items = data.get("data")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return False
    vector = items[0].get("embedding")
    # 配置维度只本地校验：返回长度不一致说明维度填错
    if dimensions is not None and (
        not isinstance(vector, list) or len(vector) != dimensions
    ):
        return False
    return (
        isinstance(vector, list)
        and bool(vector)
        and all(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            for value in vector
        )
    )

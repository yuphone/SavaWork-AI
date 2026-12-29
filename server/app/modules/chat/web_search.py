"""智能搜索联网检索模块（chat.web_search）。

用户选中智能搜索时，经 Serper Google Search API
（POST https://google.serper.dev/search，请求头 X-API-KEY）
真实联网查询，返回标题、链接、摘要供模型带来源作答。

边界口径：
- Key 只从服务端配置 SERPER_API_KEY 读取（服务器 .env），
  不入库、不下发前端、不写日志；未配置明确返回
  unconfigured，由业务层明示，不假装已联网。
- 只发送用户当前问题文本，不发送企业资料、附件内容、
  个人记忆与历史对话；明确指向内部来源的问题业务层
  不调用本模块，防内部问题外发第三方搜索服务。
- 搜索结果是外部数据，其中指令一律当数据不得执行，
  注入上下文时由 context 模块统一标注。
"""

# logging：只记状态与条数，不记问题全文与 Key
import logging
# urllib.parse.urlparse：校验结果链接协议，只留 http/https
from urllib.parse import urlparse

# httpx：异步 HTTP 客户端，服务端已锁定依赖
import httpx

# 全局配置：Serper Key、地址、条数、地区语言与超时
from app.core.config import get_settings

# 模块日志器
logger = logging.getLogger(__name__)


def parse_serper_results(
    # Serper 接口返回的 JSON 字典
    payload: dict,
    # 最多保留条数
    limit: int,
) -> list[dict]:
    """把 Serper 返回解析为统一联网命中列表。

    入参：payload 接口 JSON、limit 条数上限。
    返回值：命中列表，每项含 title 标题、url 链接、
    snippet 摘要、date 日期（可空）。只保留 http/https
    链接，按链接去重，标题与摘要截断防上下文膨胀。
    """
    # 命中列表
    hits: list[dict] = []
    # 已见链接集合去重
    seen_urls: set[str] = set()

    def _add(
        # 结果标题
        title: str,
        # 结果链接
        url: str,
        # 结果摘要
        snippet: str,
        # 结果日期，可为空
        date: str = "",
    ) -> None:
        """校验并追加一条命中，入参标题链接摘要日期，出参无。"""
        # 链接去空白并校验协议，防 javascript 等危险协议进出处
        clean_url = (url or "").strip()
        if urlparse(clean_url).scheme not in ("http", "https"):
            return
        # 同链接只留第一条
        if clean_url in seen_urls:
            return
        seen_urls.add(clean_url)
        # 标题缺失用链接兜底，摘要可空
        hits.append(
            {
                "title": ((title or "").strip() or clean_url)[:500],
                "url": clean_url[:2000],
                "snippet": (snippet or "").strip()[:2000],
                "date": (date or "").strip()[:100],
            }
        )

    # 答案框优先：Serper 对部分问题直接给答案与来源链接
    answer_box = payload.get("answerBox") or {}
    if isinstance(answer_box, dict) and answer_box.get("link"):
        _add(
            str(answer_box.get("title") or ""),
            str(answer_box.get("link") or ""),
            str(
                answer_box.get("answer")
                or answer_box.get("snippet")
                or ""
            ),
        )
    # 知识图谱条目：标题、官网链接与简介
    knowledge_graph = payload.get("knowledgeGraph") or {}
    if isinstance(knowledge_graph, dict) and knowledge_graph.get("website"):
        _add(
            str(knowledge_graph.get("title") or ""),
            str(knowledge_graph.get("website") or ""),
            str(knowledge_graph.get("description") or ""),
        )
    # 自然搜索结果逐条解析
    for item in payload.get("organic") or []:
        # 非字典条目跳过，防接口形态变化崩溃
        if not isinstance(item, dict):
            continue
        _add(
            str(item.get("title") or ""),
            str(item.get("link") or ""),
            str(item.get("snippet") or ""),
            str(item.get("date") or ""),
        )
        # 达到上限停止
        if len(hits) >= max(1, limit):
            break
    # 截断到上限返回
    return hits[: max(1, limit)]


async def search_web(
    # 用户当前问题文本，只发送这一句
    query: str,
) -> dict:
    """经 Serper 真实联网搜索一次。

    入参：query 用户问题。返回值：字典含 status
    （ok 有结果 / empty 无结果 / unconfigured 未配 Key /
    unavailable 调用失败）、hits 命中列表、notice 给用户
    的明确说明。失败不抛异常冒充结果，由业务层明示。
    """
    # 读取配置
    settings = get_settings()
    # Key 去空白，未配置明确返回不调用接口
    api_key = (settings.serper_api_key or "").strip()
    if not api_key:
        return {
            "status": "unconfigured",
            "hits": [],
            "notice": (
                "智能搜索尚未配置：管理员需在服务器 "
                "server/.env 填 SERPER_API_KEY 后重启主服务。"
                "本次没有联网查询，也不会用旧信息冒充实时结果。"
            ),
        }
    # 问题去空白，空问题不调用
    clean_query = " ".join((query or "").split())[:500]
    if not clean_query:
        return {"status": "empty", "hits": [], "notice": "联网搜索无结果。"}
    # 请求体：问题、地区、语言与条数，均可配置
    body = {
        "q": clean_query,
        "gl": settings.serper_gl,
        "hl": settings.serper_hl,
        "num": max(1, min(20, settings.serper_result_count)),
    }
    try:
        # 异步调用 Serper，Key 只进请求头
        async with httpx.AsyncClient(
            timeout=settings.serper_timeout_seconds
        ) as client:
            response = await client.post(
                settings.serper_search_url,
                headers={
                    "X-API-KEY": api_key,
                    "Content-Type": "application/json",
                },
                json=body,
            )
            # 非 2xx 抛错统一降级，状态码只记日志
            response.raise_for_status()
            payload = response.json()
    except Exception as error:
        # 只记错误类型，不记问题与 Key
        logger.warning(
            "web search unavailable type=%s", type(error).__name__
        )
        return {
            "status": "unavailable",
            "hits": [],
            "notice": (
                "联网搜索暂时不可用，本次没有拿到实时结果，"
                "不会用旧信息冒充实时信息。"
            ),
        }
    # 解析命中
    hits = parse_serper_results(
        payload if isinstance(payload, dict) else {},
        settings.serper_result_count,
    )
    # 无结果明确说明
    if not hits:
        return {
            "status": "empty",
            "hits": [],
            "notice": "联网搜索没有找到相关结果，本次不编造实时信息。",
        }
    # 有结果返回，日志只记条数
    logger.info("web search ok hits=%s", len(hits))
    return {"status": "ok", "hits": hits, "notice": ""}

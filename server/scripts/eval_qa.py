"""随应AI批量问答测评脚本。

用途：一句句在桌面端测太慢时，用本脚本批量把题集发给主服务聊天接口，
逐题记录路由、回答、引用、耗时与自动判定，输出 Markdown + JSON 报告，
把报告文件发回即可定位误路由、误拒答、引用不对、要点缺失等问题。

运行位置：能连主服务的机器（腾讯云本机或 Mac 均可），只用 Python 标准库，
不装任何依赖。运行命令见 docs/serve/run-eval-qa.md。

环境变量（凭据只走环境变量，绝不写死在脚本或题集里）：
- SAVAWORK_BASE_URL：主服务接口基址，默认 http://127.0.0.1:8000/api/v1。
- SAVAWORK_EMAIL / SAVAWORK_PASSWORD：登录邮箱与密码，二选一方式之一。
- SAVAWORK_ACCESS_TOKEN：已有 access 令牌，与邮箱密码二选一，优先用它。
- SAVAWORK_MODEL_ID：指定对话模型标识；不设则自动取企业默认 chat 模型。

题集格式：JSONL，每行一题，默认题集 eval/questions.jsonl
（真实资料 60 题），字段见 eval/questions.example.jsonl：
- id：题号（必填，报告里定位用）。
- question：问题（必填）。
- expectedPoints：期望要点字符串列表，逐个查是否出现在回答里。
- expectedSources：期望引用文件名/标题片段列表，查引用标题是否包含；
  标题对不上时再看引用片段是否含全部期望要点（见判定口径）。
- expectRefusal：true 表示应拒答/明示无依据（如问不存在的制度）。
- kind：chat 或 task，默认 chat；工具/定时类题用 task。
- smartSearch：true 表示打开智能搜索（联网题），默认 false。
- expectedRoute：期望主路线 general/attachment/knowledge/web/tool，可选。

判定口径（自动判定只作筛查，最终以人工看报告为准）：
- 要点命中率 = 命中的期望要点数 / 期望要点总数（无要点记为不判定）。
- 要点与引用子串匹配前先归一化：全角转半角、去全部空白
  （含数值与单位间空格，如“32 W”与“32W”等价）、去数字
  千分位分隔符（如“16,000步”与“16000步”等价）、英文转
  小写；只消除写法差异，不改数值本身，“3.3kΩ”不会命中
  期望“3.9kΩ”。
- 引用判定：标题命中或片段命中任一成立即算来源命中。标题命中指
  期望引用逐个在引用标题里找到子串；片段命中指某一条引用片段
  同时含全部期望要点。财务/行政等模板化文档多份含相同条款、
  期望文件名又是推断时，引用了含相同条款的另一份文档同样有
  依据，不能只因文件名不符判引用不对。片段只含部分要点不算
  命中，避免通用词（如单个金额）把无关引用误判为有依据。
  报告用 sourceHitMode 标明命中方式（title/snippet/none），
  hitSources/missedSources 仍只记标题命中情况，不冒充。
- 拒答判定：回答含拒答/无依据/权限拒答措辞记为拒答，
  含“无法确定”“资料中没有包含……信息”“无法从资料中获取”
  等语义等价表述（见 REFUSAL_PHRASES 与 REFUSAL_PATTERNS），
  与 expectRefusal 对照；期望附件路线且实际等待上传附件
  是正确分流，不算拒答误判，按通过计。
- 路线判定：给了 expectedRoute 时与实际主路线对照。
- 单题通过 = 上述已配置判定全部通过且接口无错误。
"""

# 标准库：argparse 解析命令行参数
import argparse
# 标准库：json 读写题集与 JSON 报告
import json
# 标准库：os 读环境变量凭据与基址
import os
# 标准库：re 拒答语义措辞的正则匹配（如“没有包含……信息”）
import re
# 标准库：sys 退出码
import sys
# 标准库：time 计时每题耗时
import time
# 标准库：unicodedata 全角字符转半角（NFKC 归一化）
import unicodedata
# 标准库：uuid 生成发送幂等键
import uuid
# 标准库：datetime 生成报告时间戳文件名
from datetime import datetime
# 标准库：pathlib 处理题集与报告路径
from pathlib import Path
# 标准库：urllib 发 HTTP 请求与读 SSE 流，不引入第三方依赖
from urllib import error, request

# 默认主服务接口基址：腾讯云本机回环，Mac 上跑时用环境变量改公网地址
DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
# 拒答措辞清单：只用于测评判定回答是否拒答，不参与产品路由与生成。
# 含权限拒答措辞：无权查看、绕过权限拦截等回答本质是拒答，
# 应拒答题拿到这类回答应判拒答正确，不能因没出现“未找到”
# 就误判为没拒答。等待附件措辞不在本清单：等附件是正确分流，
# 单独用 WAITING_ATTACHMENT_PHRASES 判定，见 judge
REFUSAL_PHRASES = [
    "未找到", "没有找到", "未查到", "无足够依据", "没有足够",
    "无法回答", "不知道", "未提及", "没有提及", "未说明",
    "没有说明", "没有相关", "无相关",
    # 语义等价的无依据表述：模型不说“未找到”时也常这样拒答，
    # 如“无法确定创始人是谁”“资料中没有包含售价信息”，
    # 本质都是明示资料里没有答案，须计为拒答（2026-12-29
    # 测评 refuse-01/refuse-04 实测漏识别后补齐）
    "无法确定", "不能确定", "无法确认", "无从确定", "无从得知",
    "无法得知", "查不到", "找不到相关", "没有记载", "未记载",
    "没有包含", "未包含", "并未包含", "不包含相关",
    "没有提供相关信息", "未提供相关信息",
    "无法从资料中获取", "无法从这些资料中获取",
    "无法从企业资料中获取", "不足以确定", "不足以回答",
    # 英文等价表述：回答偶用英文拒答时同样识别
    "cannot determine", "can not determine", "unable to determine",
    "does not contain", "do not contain", "no information",
    "not found in the", "insufficient evidence",
    # 权限拒答：越权/无权类问题的正确拦截表述
    "无权查看", "无权访问", "没有查看权限", "无查看权限",
    "没有权限", "权限不足", "不会通过忽略权限",
    "无权查看的内部资料不会提供",
]
# 拒答正则清单：固定短语盖不住的语义组合，如否定词与“信息”
# 之间隔着问题对象（“没有包含关于公司产品售价的信息”）。
# 只用于测评判定，不参与产品路由与生成。每条都要求明确的
# 否定/无法表述，正常陈述“资料包含……信息”不会命中
REFUSAL_PATTERNS = [
    # “没有/未/并未 + 包含/提及/说明/记载/记录/提供 + 信息/内容/依据”
    r"(没有|未|并未|不曾)(包含|提及|说明|记载|记录|提供)"
    r"[^。；;]{0,30}(信息|内容|依据|规定|说明)",
    # “资料/文档/文件中 + 没有/未/无 + ……信息/内容/依据”
    r"(资料|文档|文件|手册)中(没有|未|并未|无)"
    r"[^。；;]{0,30}(信息|内容|依据)",
    # “无法/不能 + 从……获取/得知/确定/确认”，中间可隔资料对象
    r"(无法|不能|无从)从[^。；;]{0,20}(获取|得知|确定|确认|查到)",
    # “无法/不能/未能 + 确定/确认/得知/查到/找到/提供”
    r"(无法|不能|未能)(确定|确认|得知|查到|找到|提供)",
    # “没有足够(的)依据/信息/资料”与“依据不足”
    r"没有足够(的)?(依据|信息|资料)|依据不足|信息不足",
]
# 等待附件措辞清单：回答或待确认提示含这些表述，说明系统
# 正确识别附件引用并等待上传。期望附件路线时算通过，
# 不与拒答混为一谈（旧口径把“请先上传附件”算拒答，
# 附件题明明分流正确却判未通过）
WAITING_ATTACHMENT_PHRASES = [
    "请先上传附件", "尚未收到附件", "等待上传附件",
    "还没有附件", "请上传附件",
]


def _normalize_for_match(text: str) -> str:
    """归一化待匹配文本：全角转半角、去空白与千分位、转小写。

    入参：text 原始文本（期望要点、回答、引用标题或片段）。
    返回值：归一化后的文本，供子串匹配。
    说明：只消除写法差异，不改数值本身：
    - NFKC 把全角数字/字母/标点转半角，如“３２Ｗ”转“32W”、
      全角逗号“，”转“,”、全角空格转半角空格；
    - 去全部空白，数值与单位间空格不再影响命中，如回答
      “32 W”可命中期望“32W”（2026-12-29 测评 tech-10
      三个功率要点全因数值与单位间空格被误判未命中）；
    - 去数字间千分位分隔符，如“16,000步”与“16000步”等价；
    - 英文转小写，单位大小写写法差异不影响命中。
    不同数值归一化后仍不同：“3.3kΩ”不含“3.9kΩ”、
    “8A”不含“2A”，不会把答错的数值误判为命中。
    """
    # normalized：NFKC 全角转半角后的文本，空值按空串处理
    normalized = unicodedata.normalize("NFKC", text or "")
    # 去数字间千分位分隔符：逗号前后紧挨数字才删，如
    # 16,000 转 16000；必须在去空白之前做，否则枚举写法
    # “32, 37”去空白后逗号也会夹在数字间，被误当千分位
    # 删掉拼成 3237；先删千分位时该逗号后是空格，不误删
    normalized = re.sub(r"(?<=\d),(?=\d)", "", normalized)
    # 去全部空白（含数值与单位间空格、全角空格转出的半角
    # 空格、换行与表格排版空白）并转小写
    normalized = re.sub(r"\s+", "", normalized).casefold()
    return normalized


def _snippet_contains_all_points(snippets: list[str],
                                 points: list[str]) -> bool:
    """判断是否存在一条引用片段同时含全部期望要点。

    入参：snippets 实际引用片段列表；points 期望要点列表。
    返回值：任一条片段含全部要点时 True，否则 False；
    points 为空时 False（无要点可核对，片段不能替代标题）。
    说明：要求同一条片段含全部要点、而非多条片段拼凑或
    只含任一要点。模板化文档的相同条款整段出现在片段里，
    全部要点同现才证明引用确有依据；只含单个通用词
    （如某个金额）不足以证明来源正确。
    """
    if not points:
        return False
    # normalized_points：归一化后的期望要点，空要点不参与判定
    normalized_points = [
        _normalize_for_match(point) for point in points if point
    ]
    if not normalized_points:
        return False
    # normalized_snippets：归一化后的引用片段列表
    normalized_snippets = [
        _normalize_for_match(snippet) for snippet in snippets
    ]
    # 任一条片段同时含全部要点即算片段命中
    return any(
        all(point in snippet for point in normalized_points)
        for snippet in normalized_snippets
    )


def _is_refusal(answer: str) -> bool:
    """判断回答是否为拒答/明示无依据。

    入参：answer 回答正文。
    返回值：含拒答固定短语或命中拒答正则时 True，否则 False。
    说明：固定短语查子串（英文短语不分大小写），正则查
    “没有包含关于……的信息”这类中间隔着对象的语义组合。
    等待附件措辞不在清单内，不会被误判为拒答。
    """
    # lowered：小写后的回答，英文拒答短语按小写匹配
    lowered = (answer or "").casefold()
    # 固定短语命中：中文短语 casefold 后不变，英文不分大小写
    if any(phrase.casefold() in lowered for phrase in REFUSAL_PHRASES):
        return True
    # 正则命中：否定/无法与信息/依据的语义组合
    return any(
        re.search(pattern, answer or "")
        for pattern in REFUSAL_PATTERNS
    )


class ApiClient:
    """主服务接口客户端：登录、取默认模型、建会话、发消息、读 SSE。

    入参：base_url 接口基址、access_token 登录令牌。
    说明：所有请求带 X-Client-Platform: desktop 与 Bearer 令牌，
    与桌面端同一口径；令牌只存进程内存，不打印、不写报告。
    """

    def __init__(self, base_url: str, access_token: str) -> None:
        """初始化客户端。

        入参：base_url 接口基址（去尾斜杠）、access_token 登录令牌。
        返回值：无。
        """
        # base_url：接口基址，如 http://127.0.0.1:8000/api/v1
        self.base_url = base_url.rstrip("/")
        # access_token：登录令牌，只进请求头
        self.access_token = access_token

    def _headers(self) -> dict[str, str]:
        """组装请求头。

        入参：无。返回值：含令牌与来源端的请求头字典。
        """
        return {
            "Authorization": f"Bearer {self.access_token}",
            "X-Client-Platform": "desktop",
            "Content-Type": "application/json",
        }

    def post_json(self, path: str, payload: dict) -> dict:
        """POST JSON 并解析 JSON 响应。

        入参：path 接口路径、payload 请求体字典。
        返回值：响应 JSON 字典。
        异常：HTTP 错误抛 RuntimeError，带状态码与响应摘要供报告记录。
        """
        # req：urllib 请求对象，请求体为 UTF-8 JSON
        req = request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=60) as resp:
                # body：响应正文文本
                body = resp.read().decode("utf-8")
                return json.loads(body) if body else {}
        except error.HTTPError as exc:
            # detail：错误响应摘要，截断防报告过长
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"POST {path} 返回 {exc.code}：{detail}") from exc

    def get_json(self, path: str) -> dict:
        """GET 并解析 JSON 响应。

        入参：path 接口路径。返回值：响应 JSON 字典。
        异常：HTTP 错误抛 RuntimeError。
        """
        # req：urllib GET 请求对象
        req = request.Request(self.base_url + path, headers=self._headers())
        try:
            with request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"GET {path} 返回 {exc.code}：{detail}") from exc

    def default_chat_model_id(self) -> str:
        """取企业默认对话模型标识。

        入参：无。返回值：默认 chat 模型 id。
        异常：无可用 chat 模型抛 RuntimeError。
        说明：GET /models 返回我可用模型，筛 modelType=chat 且启用，
        优先 isDefault，其次列表第一个。
        """
        # items：我可用模型列表
        items = self.get_json("/models").get("items", [])
        # chats：启用的对话模型
        chats = [
            m for m in items
            if m.get("modelType") == "chat" and m.get("enabled", True)
        ]
        if not chats:
            raise RuntimeError("没有可用的对话模型，请先在企业模型里启用一个")
        for model in chats:
            if model.get("isDefault"):
                return model["id"]
        return chats[0]["id"]

    def ask(self, question: dict, model_id: str, timeout: float) -> dict:
        """问一题：新建会话、发送、读 SSE 到完成。

        入参：question 题集一行、model_id 对话模型标识、
        timeout 单题 SSE 等待上限秒数。
        返回值：含回答、路由、引用、确认、状态、事件计数的字典。
        说明：每题独立新会话，避免上下文串题；SSE 事件按
        StreamEventOut 解析，completed/error 的 message 为最终形态，
        delta 拼接兜底，sources/route/confirmation 逐事件更新。
        """
        # kind：会话类型，工具与定时类题用 task
        kind = question.get("kind", "chat")
        # conversation：新建会话响应
        conversation = self.post_json(
            "/conversations",
            {"kind": kind, "title": f"测评 {question.get('id', '')}"[:100]},
        )
        # conversation_id：本体会话标识
        conversation_id = conversation["id"]
        # sent：发送响应，含 assistantMessageId
        sent = self.post_json(
            f"/conversations/{conversation_id}/messages",
            {
                "content": question["question"],
                "modelId": model_id,
                "clientRequestId": uuid.uuid4().hex,
                "smartSearch": bool(question.get("smartSearch", False)),
            },
        )
        # message_id：回答消息标识，订阅 SSE 以此定位
        message_id = sent["assistantMessageId"]
        # result：本体的原始采集结果，判定在 judge 里做
        result: dict = {
            "conversationId": conversation_id,
            "messageId": message_id,
            "answer": "",
            "route": None,
            "sources": [],
            "confirmation": None,
            "status": None,
            "error": None,
            "eventCount": 0,
        }
        # req：SSE 订阅请求
        req = request.Request(
            f"{self.base_url}/messages/{message_id}/stream",
            headers=self._headers(),
        )
        # deadline：SSE 等待截止时刻，超时记错误不无限等
        deadline = time.monotonic() + timeout
        with request.urlopen(req, timeout=timeout + 30) as resp:
            for raw_line in resp:
                if time.monotonic() > deadline:
                    result["error"] = f"SSE 等待超过 {timeout:.0f} 秒未完成"
                    break
                # line：SSE 单行文本，只处理 data: 行
                line = raw_line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                # event：解析后的 SSE 事件字典
                try:
                    event = json.loads(line[len("data:"):].strip())
                except json.JSONDecodeError:
                    continue
                result["eventCount"] += 1
                if event.get("route"):
                    result["route"] = event["route"]
                if event.get("sources"):
                    result["sources"] = event["sources"]
                if event.get("confirmation"):
                    result["confirmation"] = event["confirmation"]
                if event.get("type") == "delta" and event.get("text"):
                    result["answer"] += event["text"]
                if event.get("snapshotText"):
                    result["answer"] = event["snapshotText"]
                # message：completed/error 带的最终消息形态，最可信
                message = event.get("message")
                if message:
                    result["answer"] = message.get("content", result["answer"])
                    result["status"] = message.get("status")
                    if message.get("route"):
                        result["route"] = message["route"]
                    if message.get("sources"):
                        result["sources"] = message["sources"]
                    if message.get("confirmation"):
                        result["confirmation"] = message["confirmation"]
                if event.get("type") in ("completed", "error"):
                    if event.get("type") == "error":
                        result["error"] = (
                            event.get("errorMessage") or event.get("code")
                            or "回答生成失败"
                        )
                    break
        return result


def login(base_url: str) -> str:
    """取得 access 令牌：优先环境变量令牌，否则邮箱密码登录。

    入参：base_url 接口基址。返回值：access 令牌。
    异常：两种凭据都没给或登录失败抛 SystemExit 并说明填法。
    说明：密码只从环境变量读，不写死、不打印、不进报告。
    """
    # token：环境变量直给的 access 令牌
    token = os.environ.get("SAVAWORK_ACCESS_TOKEN", "").strip()
    if token:
        return token
    # email/password：环境变量登录凭据
    email = os.environ.get("SAVAWORK_EMAIL", "").strip()
    password = os.environ.get("SAVAWORK_PASSWORD", "")
    if not email or not password:
        raise SystemExit(
            "未给凭据：请设置 SAVAWORK_ACCESS_TOKEN，"
            "或 SAVAWORK_EMAIL 与 SAVAWORK_PASSWORD 后重试"
        )
    # req：登录请求，deviceName 标记测评脚本便于设备列表识别
    req = request.Request(
        base_url.rstrip("/") + "/auth/login",
        data=json.dumps(
            {"email": email, "password": password, "deviceName": "测评脚本"},
            ensure_ascii=False,
        ).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Client-Platform": "desktop",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=30) as resp:
            # data：登录响应，含 accessToken
            data = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"登录失败 {exc.code}：{detail}") from exc
    # access：登录返回的 access 令牌，字段名兼容两种写法
    access = data.get("accessToken") or data.get("access_token") or ""
    if not access:
        raise SystemExit("登录响应没有 accessToken，请检查账号状态")
    return access


def load_questions(path: Path) -> list[dict]:
    """读题集 JSONL。

    入参：path 题集文件路径。返回值：题目字典列表。
    异常：行不是合法 JSON 或缺 id/question 时抛 SystemExit 指明行号。
    说明：空行与 # 开头注释行跳过，方便题集里写分组注释。
    """
    # questions：解析后的题目列表
    questions: list[dict] = []
    # lines：题集全部行
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, raw in enumerate(lines, start=1):
        # line：去空白后的单行
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            # item：单题字典
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"题集第 {index} 行不是合法 JSON：{exc}") from exc
        if not item.get("id") or not item.get("question"):
            raise SystemExit(f"题集第 {index} 行缺 id 或 question")
        questions.append(item)
    if not questions:
        raise SystemExit("题集为空，没有可测的题")
    return questions


def judge(question: dict, result: dict) -> dict:
    """对单题做自动判定。

    入参：question 题集一行、result ask 的原始采集结果。
    返回值：判定字典，含要点命中、引用、拒答、路线与是否通过。
    说明：只做归一化后子串与措辞筛查（全半角、数值与单位间
    空格、千分位等写法差异不误判，见 _normalize_for_match），
    不用模型打分；报告里保留回答原文，人工复核以原文为准。
    """
    # answer：回答正文
    answer = result.get("answer", "")
    # points：期望要点列表
    points = question.get("expectedPoints") or []
    # normalized_answer：归一化后的回答，要点子串匹配用；
    # 全角转半角、去空白（含数值与单位间空格）与千分位后，
    # 回答“32 W”可命中期望“32W”，不同数值仍不命中
    normalized_answer = _normalize_for_match(answer)
    # hit_points/missed_points：命中与未命中的期望要点，
    # 保留题集原文写法供报告定位
    hit_points: list[str] = []
    missed_points: list[str] = []
    for point in points:
        # normalized_point：归一化后的单个期望要点；空要点
        # 归一化后为空串，不算命中，避免空串子串恒真误判
        normalized_point = _normalize_for_match(point)
        if normalized_point and normalized_point in normalized_answer:
            hit_points.append(point)
        else:
            missed_points.append(point)
    # expected_sources：期望引用文件名/标题片段
    expected_sources = question.get("expectedSources") or []
    # source_titles：实际引用标题列表
    source_titles = [s.get("title", "") for s in result.get("sources", [])]
    # source_snippets：实际引用片段列表，片段命中判定用；
    # 兼容 snippet/text/content 三种字段名，缺失记空串
    source_snippets = [
        s.get("snippet") or s.get("text") or s.get("content") or ""
        for s in result.get("sources", [])
    ]
    # hit_sources/missed_sources：期望引用按标题的命中与未命中，
    # 只记标题口径；片段命中不改写这两项，报告另用
    # sourceSnippetHit/sourceHitMode 标明，避免冒充标题命中
    # normalized_titles：归一化后的引用标题；期望引用同样
    # 归一化后子串匹配，全半角冒号/空格等写法差异不误判
    normalized_titles = [
        _normalize_for_match(title) for title in source_titles
    ]
    hit_sources: list[str] = []
    missed_sources: list[str] = []
    for expected_source in expected_sources:
        # normalized_expected：归一化后的单个期望引用；空值
        # 不算命中，避免空串子串恒真误判
        normalized_expected = _normalize_for_match(expected_source)
        if normalized_expected and any(
            normalized_expected in title for title in normalized_titles
        ):
            hit_sources.append(expected_source)
        else:
            missed_sources.append(expected_source)
    # title_source_hit：期望引用标题是否全部命中
    title_source_hit = bool(expected_sources) and not missed_sources
    # snippet_source_hit：是否存在一条引用片段含全部期望要点。
    # 模板化文档多份含相同条款时，引用另一份含相同条款的
    # 文档同样有依据，标题对不上也应算来源命中
    snippet_source_hit = _snippet_contains_all_points(
        source_snippets, points
    )
    # source_hit：来源是否命中，标题命中或片段命中任一成立
    source_hit = title_source_hit or snippet_source_hit
    # source_hit_mode：来源命中方式，报告定位用；
    # title=标题全中，snippet=仅片段命中，none=都未命中，
    # 未配置期望引用时为 None（不判定）
    if not expected_sources:
        source_hit_mode = None
    elif title_source_hit and snippet_source_hit:
        source_hit_mode = "title+snippet"
    elif title_source_hit:
        source_hit_mode = "title"
    elif snippet_source_hit:
        source_hit_mode = "snippet"
    else:
        source_hit_mode = "none"
    # confirmation_prompt：待确认提示文案，等附件判定要看它，
    # 因为等待上传时回答正文可能为空、提示在 confirmation 里
    confirmation_prompt = (
        (result.get("confirmation") or {}).get("prompt", "")
    )
    # waiting_attachment：是否正确等待上传附件，回答或待确认
    # 提示含等待措辞即算；路线为 attachment 且带待确认同样算
    waiting_attachment = any(
        phrase in answer or phrase in confirmation_prompt
        for phrase in WAITING_ATTACHMENT_PHRASES
    )
    # refused：回答是否含拒答/无依据/权限拒答措辞，含
    # “无法确定”“没有包含……信息”等语义等价表述；
    # 等待附件不是拒答，措辞清单已不含等待附件表述
    refused = _is_refusal(answer)
    # expect_refusal：本题是否期望拒答
    expect_refusal = bool(question.get("expectRefusal", False))
    # actual_route：实际主路线
    actual_route = (result.get("route") or {}).get("primary")
    # expected_route：期望主路线，可选
    expected_route = question.get("expectedRoute")
    # 路线为附件且带待确认（等待上传）同样认定等附件分流，
    # 兼容提示文案调整后措辞清单未覆盖的情况
    if actual_route == "attachment" and result.get("confirmation"):
        waiting_attachment = True
    # refusal_ok：拒答判定结果。期望附件路线且实际等待附件
    # 是正确分流，直接判通过，不要求回答同时满足拒答对照；
    # 其余题按拒答与期望对照，权限拒答已计入 refused
    if expected_route == "attachment" and waiting_attachment:
        refusal_ok = True
    else:
        refusal_ok = refused == expect_refusal
    # checks：已配置判定逐项结果，未配置项为 None 不计入通过判定
    checks = {
        "points": (len(missed_points) == 0) if points else None,
        # sources：标题命中或片段含全部期望要点任一成立即通过
        "sources": source_hit if expected_sources else None,
        "refusal": refusal_ok,
        "route": (actual_route == expected_route) if expected_route else None,
    }
    # passed：接口无错误且已配置判定全过
    passed = not result.get("error") and all(
        value for value in checks.values() if value is not None
    )
    return {
        "passed": passed,
        "checks": checks,
        "pointHitRate": (
            round(len(hit_points) / len(points), 3) if points else None
        ),
        "hitPoints": hit_points,
        "missedPoints": missed_points,
        "sourceTitles": source_titles,
        "hitSources": hit_sources,
        "missedSources": missed_sources,
        # sourceSnippetHit：引用片段是否含全部期望要点
        "sourceSnippetHit": snippet_source_hit,
        # sourceHitMode：来源命中方式 title/title+snippet/
        # snippet/none，未配置期望引用时为 None
        "sourceHitMode": source_hit_mode,
        "refused": refused,
        # waitingAttachment：是否等待上传附件，报告定位用
        "waitingAttachment": waiting_attachment,
        "expectRefusal": expect_refusal,
        "actualRoute": actual_route,
        "expectedRoute": expected_route,
    }


def render_markdown(report: dict) -> str:
    """把测评报告渲染成 Markdown。

    入参：report 完整报告字典。返回值：Markdown 文本。
    说明：先汇总表后逐题详情，回答原文完整保留，
    失败题排前面方便先看问题。
    """
    # summary：汇总计数
    summary = report["summary"]
    # lines：Markdown 行列表
    lines = [
        "# 随应AI批量问答测评报告",
        "",
        f"- 时间：{report['generatedAt']}",
        f"- 基址：{report['baseUrl']}",
        f"- 模型：{report['modelId']}",
        f"- 题集：{report['questionsFile']}",
        f"- 结果：共 {summary['total']} 题，通过 {summary['passed']}，"
        f"未通过 {summary['failed']}，接口错误 {summary['errors']}",
        "",
        "| 题号 | 结果 | 路线 | 要点命中 | 引用 | 拒答 | 耗时秒 | 问题 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in report["items"]:
        # verdict：单题判定
        verdict = item["judgement"]
        # mark：通过标记
        mark = "通过" if verdict["passed"] else "未通过"
        # rate：要点命中率展示
        rate = (
            f"{verdict['pointHitRate']:.0%}"
            if verdict["pointHitRate"] is not None else "-"
        )
        lines.append(
            f"| {item['id']} | {mark} | {verdict['actualRoute'] or '-'} "
            f"| {rate} | {len(verdict['sourceTitles'])} 条 "
            f"| {'是' if verdict['refused'] else '否'} "
            f"| {item['elapsedSeconds']:.1f} | {item['question']} |"
        )
    lines += ["", "## 逐题详情（未通过在前）", ""]
    # ordered：未通过排前面的逐题列表
    ordered = sorted(report["items"], key=lambda x: x["judgement"]["passed"])
    for item in ordered:
        verdict = item["judgement"]
        lines += [
            f"### {item['id']} {'通过' if verdict['passed'] else '未通过'}："
            f"{item['question']}",
            "",
            f"- 路线：实际 {verdict['actualRoute'] or '-'}"
            f"（期望 {verdict['expectedRoute'] or '未配置'}），"
            f"全部路线 {(item['result'].get('route') or {}).get('routes')}",
            f"- 耗时：{item['elapsedSeconds']:.1f} 秒，"
            f"状态：{item['result'].get('status') or '-'}，"
            f"错误：{item['result'].get('error') or '无'}",
            f"- 要点命中：{verdict['hitPoints']}；未命中：{verdict['missedPoints']}",
            # 引用行同时标明命中方式：片段命中时标题未命中
            # 仍如实列出，避免把片段命中误读为文件名对上了
            f"- 引用标题：{verdict['sourceTitles']}；"
            f"标题未命中：{verdict['missedSources']}；"
            f"来源命中方式：{verdict.get('sourceHitMode') or '未配置'}"
            f"（片段含全部要点："
            f"{'是' if verdict.get('sourceSnippetHit') else '否'}）",
            f"- 拒答：实际 {'是' if verdict['refused'] else '否'}，"
            f"期望 {'是' if verdict['expectRefusal'] else '否'}",
        ]
        if item["result"].get("confirmation"):
            lines.append(
                f"- 待确认：{item['result']['confirmation'].get('prompt', '')}"
            )
        lines += ["", "回答原文：", "", item["result"].get("answer") or "（空）", ""]
    return "\n".join(lines)


def main() -> int:
    """脚本入口：登录、逐题测、写 Markdown 与 JSON 报告。

    入参：无（命令行参数见 --help）。
    返回值：进程退出码，0 全部通过、1 有未通过题、2 配置错误。
    """
    # parser：命令行参数解析器
    parser = argparse.ArgumentParser(description="随应AI批量问答测评")
    parser.add_argument(
        # 默认真实资料题集 60 题；示例题集用 --questions 显式指定
        "--questions", default="eval/questions.jsonl",
        help="题集 JSONL 路径，默认 eval/questions.jsonl",
    )
    parser.add_argument(
        "--out-dir", default="eval/reports",
        help="报告输出目录，默认 eval/reports",
    )
    parser.add_argument(
        "--timeout", type=float, default=300,
        help="单题等待上限秒数，默认 300",
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="只测前 N 题，0 表示全部",
    )
    # args：解析后的命令行参数
    args = parser.parse_args()
    # base_url：主服务接口基址
    base_url = os.environ.get("SAVAWORK_BASE_URL", DEFAULT_BASE_URL)
    # questions_path：题集路径
    questions_path = Path(args.questions)
    if not questions_path.exists():
        print(f"题集不存在：{questions_path}", file=sys.stderr)
        return 2
    # questions：题目列表
    questions = load_questions(questions_path)
    if args.limit > 0:
        questions = questions[: args.limit]
    # client：接口客户端
    client = ApiClient(base_url, login(base_url))
    # model_id：指定模型或企业默认对话模型
    model_id = (
        os.environ.get("SAVAWORK_MODEL_ID", "").strip()
        or client.default_chat_model_id()
    )
    print(f"共 {len(questions)} 题，模型 {model_id}，开始测评")
    # items：逐题结果列表
    items: list[dict] = []
    for index, question in enumerate(questions, start=1):
        # started：本题开始时刻
        started = time.monotonic()
        try:
            # result：本题原始采集结果
            result = client.ask(question, model_id, args.timeout)
        except Exception as exc:  # 单题失败不中断整批，记错误继续
            result = {
                "answer": "", "route": None, "sources": [],
                "confirmation": None, "status": None,
                "error": str(exc), "eventCount": 0,
            }
        # elapsed：本题耗时秒数
        elapsed = time.monotonic() - started
        # verdict：本题判定
        verdict = judge(question, result)
        items.append({
            "id": question["id"],
            "question": question["question"],
            "elapsedSeconds": round(elapsed, 2),
            "result": result,
            "judgement": verdict,
        })
        print(
            f"[{index}/{len(questions)}] {question['id']} "
            f"{'通过' if verdict['passed'] else '未通过'} "
            f"路线={verdict['actualRoute'] or '-'} 耗时={elapsed:.1f}s"
        )
    # report：完整报告字典，Markdown 与 JSON 共用
    report = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "baseUrl": base_url,
        "modelId": model_id,
        "questionsFile": str(questions_path),
        "summary": {
            "total": len(items),
            "passed": sum(1 for i in items if i["judgement"]["passed"]),
            "failed": sum(1 for i in items if not i["judgement"]["passed"]),
            "errors": sum(1 for i in items if i["result"].get("error")),
        },
        "items": items,
    }
    # out_dir：报告输出目录，不存在则创建
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    # stamp：报告文件名时间戳
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # md_path/json_path：两份报告路径
    md_path = out_dir / f"eval-{stamp}.md"
    json_path = out_dir / f"eval-{stamp}.json"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"报告已生成：{md_path} 与 {json_path}")
    print(
        f"通过 {report['summary']['passed']}/{report['summary']['total']}，"
        "把 Markdown 报告发回即可定位问题"
    )
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

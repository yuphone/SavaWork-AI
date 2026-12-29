"""随应AI批量删除测评会话脚本。

用途：批量问答测评每题新建一个独立会话，跑多轮后聊天列表里
堆满「测评 题号」「新对话」「新任务」窗口。本脚本调主服务
接口列出本人全部会话，按标题或首问与测评题集匹配，列出待删
清单，人工输入确认词后逐个调用删除接口清理，不动正式对话。

匹配口径（任一成立即列入待删清单）：
- 标题恰为测评脚本建会话时的标题「测评 题号」；
- 标题与题集某题问题全文相同，或标题是问题的前缀截断
  （首条提问自动生成标题时常见）；
- 标题为通用名（新对话/新任务/空标题）时，再查该会话消息，
  首条用户消息与题集某题问题全文相同才算测评会话。
通用名但首问对不上题集的会话一律保留，避免误删正式对话；
空会话默认保留，加 --include-empty 才把通用名空会话一并列入。

运行位置：能连主服务的机器（腾讯云本机或 Mac 均可），只用
Python 标准库，不装任何依赖。运行命令见
docs/serve/run-clean-eval.md。

环境变量（凭据只走环境变量，绝不写死在脚本里）：
- SAVAWORK_BASE_URL：主服务接口基址，默认
  http://127.0.0.1:8000/api/v1，Mac 上跑改公网地址。
- SAVAWORK_EMAIL / SAVAWORK_PASSWORD：登录邮箱与密码，
  推荐用它，401 时可自动重新登录续命。
- SAVAWORK_ACCESS_TOKEN / SAVAWORK_REFRESH_TOKEN：已有
  双令牌，401 时先用 refresh 刷新、失败再用邮箱密码重登；
  只给 access 且已过期时无法续命，脚本报错退出不猜。

删除口径：服务端删除是逻辑删除（DELETE /conversations/{id}
返回 204），只删本人会话；逐个删除、逐个报结果，单个失败
不中断其余，结束汇总成功/失败数。默认先列清单再等人工输入
确认词 DELETE 才真删；--dry-run 只列清单不删。
"""

# 标准库：argparse 解析命令行参数
import argparse
# 标准库：json 读写题集与接口响应
import json
# 标准库：os 读环境变量凭据与基址
import os
# 标准库：sys 退出码
import sys
# 标准库：pathlib 处理题集路径
from pathlib import Path
# 标准库：urllib 发 HTTP 请求，不引入第三方依赖
from urllib import error, parse, request

# 默认主服务接口基址：腾讯云本机回环，Mac 上跑时用环境变量改公网地址
DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
# 通用会话标题集合：空会话与未自动生成标题时的默认名，
# 这类会话光看标题分不清是不是测评留下的，必须再查首问
GENERIC_TITLES = {"", "新对话", "新任务"}
# 确认词：列出待删清单后须原样输入才真删，防误触回车误删
CONFIRM_WORD = "DELETE"
# 会话列表每页条数：接口五档 10/20/30/50/100，取最大档少翻页
PAGE_SIZE = 100
# 查首问时拉取的消息条数上限：接口 limit 上限 200，
# 测评会话只有一问一答，取满档保证首问在页内
MESSAGE_LIMIT = 200


class ApiError(RuntimeError):
    """接口请求失败异常，带 HTTP 状态码供上层决定是否重登。

    字段：
    - status：HTTP 状态码；连接类错误没有响应，记 None。
    说明：401 由 ApiClient 自动重登后重试一次，其余状态码
    直接抛给调用方如实报告，不吞错、不猜结果。
    """

    def __init__(
        self,
        # message：异常消息，含方法、路径、状态码与响应摘要
        message: str,
        # status：HTTP 状态码，连接类错误为 None
        status: int | None = None,
    ) -> None:
        """初始化接口请求失败异常。

        入参：message 异常消息、status HTTP 状态码。
        返回值：无。
        """
        super().__init__(message)
        # status：HTTP 状态码，连接类错误为 None
        self.status = status


def _normalize_text(
    # text：待归一化文本，标题或问题原文
    text: str,
) -> str:
    """归一化标题/问题文本供相等与前缀比较。

    入参：text 原文。
    返回值：去掉全部空白后的文本。
    说明：只去空白不改字词，标题截断加的省略号由调用方
    在比较前单独摘掉，避免把不同问题误判成同一题。
    """
    # split 按任意空白切分再拼回，等价于删除全部空白字符
    return "".join(text.split())


def load_questions(
    # paths：题集文件路径列表，可多个题集合并匹配
    paths: list[Path],
) -> list[dict]:
    """读测评题集，返回题号与问题清单。

    入参：paths 题集 JSONL 路径列表，# 开头为注释行。
    返回值：字典列表，每项含 id 题号与 question 问题原文；
    缺 id 或 question 的行跳过，文件不存在直接报错退出。
    说明：默认同时读真实题集与示例题集，两套题跑出的
    会话都能清；同一题号重复出现只保留先读到的。
    """
    # questions：汇总后的题目清单，按读入顺序
    questions: list[dict] = []
    # seen_ids：已收录题号集合，防两套题集同题号重复
    seen_ids: set[str] = set()
    for path in paths:
        if not path.is_file():
            raise SystemExit(f"题集文件不存在：{path}")
        # lines：题集全部行，逐行解析 JSONL
        lines = path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            # stripped：去首尾空白后的行，空行与注释行跳过
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # row：单题 JSON 对象
            row = json.loads(stripped)
            # question_id/question_text：题号与问题原文
            question_id = str(row.get("id") or "").strip()
            question_text = str(row.get("question") or "").strip()
            if not question_id or not question_text:
                continue
            if question_id in seen_ids:
                continue
            seen_ids.add(question_id)
            questions.append(
                {"id": question_id, "question": question_text}
            )
    if not questions:
        raise SystemExit("题集里没有可用题目，已退出，未删除任何会话")
    return questions


class ApiClient:
    """主服务接口客户端：登录、401 自动重登、列会话、删会话。

    字段：
    - base_url：接口基址，去掉尾部斜杠。
    - email/password：邮箱密码凭据，只从环境变量读，
      只进登录请求体，不打印、不落盘。
    - access_token/refresh_token：双令牌，只存进程内存。
    说明：与测评脚本同一套凭据口径；access 令牌 30 分钟
    过期，清理量大时中途 401 自动续命后重试原请求一次。
    """

    def __init__(
        self,
        # base_url：接口基址
        base_url: str,
        # email：登录邮箱，可为空表示改用令牌
        email: str,
        # password：登录密码，可为空表示改用令牌
        password: str,
        # access_token：已有 access 令牌，可为空
        access_token: str,
        # refresh_token：已有 refresh 令牌，可为空
        refresh_token: str,
    ) -> None:
        """初始化接口客户端。

        入参：base_url 基址、email/password 邮箱密码、
        access_token/refresh_token 已有双令牌。
        返回值：无。
        说明：给了 access 令牌直接用；没给则首次请求前
        用邮箱密码登录；两者都没给在 main 里已报错退出。
        """
        # base_url：接口基址，去尾斜杠后拼路径
        self.base_url = base_url.rstrip("/")
        # email/password：登录凭据，只存内存
        self.email = email
        self.password = password
        # access_token/refresh_token：双令牌，只存内存
        self.access_token = access_token
        self.refresh_token = refresh_token

    def _post_auth(
        self,
        # path：鉴权接口路径，/auth/login 或 /auth/refresh
        path: str,
        # payload：请求体字典，含凭据，只进请求体不打印
        payload: dict,
        # source：来源说明（登录/刷新令牌），报错定位用
        source: str,
    ) -> None:
        """发鉴权请求并把新双令牌存回客户端。

        入参：path 鉴权路径、payload 请求体、source 来源说明。
        返回值：无，新令牌写入 self。
        异常：HTTP 或连接错误抛 ApiError。
        说明：刷新请求失败绝不重发同一 refresh 令牌——
        请求可能已到达服务端完成轮换，重发旧令牌会被
        判定泄露并全吊销；失败后由调用方改走密码重登。
        """
        # req：鉴权请求对象，凭据只进请求体
        req = request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Client-Platform": "desktop",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=30) as resp:
                # data：鉴权响应字典，含双令牌
                data = json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            # detail：错误响应摘要，截断防输出过长
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise ApiError(
                f"{source}失败 {exc.code}：{detail}", status=exc.code
            ) from exc
        except (error.URLError, ConnectionError, TimeoutError) as exc:
            raise ApiError(f"{source}连接失败：{exc}") from exc
        # access：响应里的 access 令牌，兼容两种字段名
        access = data.get("accessToken") or data.get("access_token") or ""
        if not access:
            raise ApiError(f"{source}响应没有 accessToken，请检查账号状态")
        self.access_token = access
        # refresh：轮换后的新 refresh 令牌，必须存新值，
        # 旧令牌再用会被服务端判定泄露；响应没带则保留旧值
        refresh = data.get("refreshToken") or data.get("refresh_token") or ""
        if refresh:
            self.refresh_token = refresh

    def _login(self) -> None:
        """用邮箱密码登录，deviceName 标记清理脚本。

        入参：无，凭据取 self.email/self.password。
        返回值：无，新令牌写入 self。
        异常：登录失败抛 ApiError。
        """
        self._post_auth(
            "/auth/login",
            {
                "email": self.email,
                "password": self.password,
                "deviceName": "测评会话清理脚本",
            },
            source="登录",
        )

    def _reauthenticate(self) -> bool:
        """401 后续命：先刷新令牌，失败再用邮箱密码重登。

        入参：无。
        返回值：续命成功 True；无可用凭据或都失败 False。
        说明：刷新失败不重发旧 refresh 令牌，直接改走
        密码登录；只给 access 令牌且已过期时无路可走，
        返回 False 让上层如实报错，不猜不硬闯。
        """
        if self.refresh_token:
            try:
                self._post_auth(
                    "/auth/refresh",
                    {"refreshToken": self.refresh_token},
                    source="刷新令牌",
                )
                return True
            except ApiError:
                # 刷新失败：旧令牌可能已轮换作废，清掉防再用
                self.refresh_token = ""
        if self.email and self.password:
            try:
                self._login()
                return True
            except ApiError:
                return False
        return False

    def request_json(
        self,
        # method：HTTP 方法，GET 或 DELETE
        method: str,
        # path：接口路径，如 /conversations
        path: str,
        # query：查询参数字典，可为空
        query: dict | None = None,
    ) -> dict:
        """发带登录态的接口请求并返回 JSON 字典。

        入参：method 方法、path 路径、query 查询参数。
        返回值：响应 JSON 字典；204 无响应体时返回空字典。
        异常：非 401 错误或重登后仍 401 抛 ApiError。
        说明：首次无 access 令牌时先邮箱密码登录；
        401 自动续命后原请求重试一次，删除接口逻辑删除
        幂等，重试不会误删别的会话。
        """
        if not self.access_token:
            self._login()
        # retried：是否已因 401 重登重试过，只重试一次防死循环
        retried = False
        while True:
            # url：完整请求地址，查询参数编码后拼上
            url = self.base_url + path
            if query:
                url += "?" + parse.urlencode(query)
            # req：接口请求对象，带 Bearer 登录态与来源端标记
            req = request.Request(
                url,
                headers={
                    "Authorization": f"Bearer {self.access_token}",
                    "X-Client-Platform": "desktop",
                },
                method=method,
            )
            try:
                with request.urlopen(req, timeout=30) as resp:
                    # body：响应体文本，204 时为空串
                    body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else {}
            except error.HTTPError as exc:
                # detail：错误响应摘要，截断防输出过长
                detail = exc.read().decode("utf-8", "replace")[:300]
                if exc.code == 401 and not retried:
                    retried = True
                    if self._reauthenticate():
                        continue
                    raise ApiError(
                        f"{method} {path} 返回 401 且自动重登失败，"
                        "请检查 SAVAWORK_EMAIL/SAVAWORK_PASSWORD "
                        "或双令牌环境变量",
                        status=401,
                    ) from exc
                raise ApiError(
                    f"{method} {path} 返回 {exc.code}：{detail}",
                    status=exc.code,
                ) from exc
            except (error.URLError, ConnectionError, TimeoutError) as exc:
                raise ApiError(
                    f"{method} {path} 连接失败：{exc}"
                ) from exc

    def list_all_conversations(self) -> list[dict]:
        """分页拉取本人全部会话（聊天与任务都含）。

        入参：无。
        返回值：会话条目字典列表，含 id/kind/title 等字段。
        说明：接口按最近消息倒序页码分页；翻页期间若有
        新会话进来可能重复，按 id 去重后返回。
        """
        # conversations：汇总的会话条目，按 id 去重
        conversations: list[dict] = []
        # seen_ids：已收录会话标识集合
        seen_ids: set[str] = set()
        # page：当前页码，从 1 开始逐页拉到拉满总数为止
        page = 1
        while True:
            # data：本页会话列表响应，含 items/total
            data = self.request_json(
                "GET",
                "/conversations",
                query={"page": page, "pageSize": PAGE_SIZE},
            )
            # items：本页会话条目
            items = data.get("items") or []
            for item in items:
                # conversation_id：会话唯一标识
                conversation_id = str(item.get("id") or "")
                if conversation_id and conversation_id not in seen_ids:
                    seen_ids.add(conversation_id)
                    conversations.append(item)
            # total：符合条件总条数，拉满或本页为空即停
            total = int(data.get("total") or 0)
            if not items or len(conversations) >= total:
                break
            page += 1
        return conversations

    def first_user_message(
        self,
        # conversation_id：会话标识
        conversation_id: str,
    ) -> str | None:
        """取会话首条用户消息原文，无用户消息返回 None。

        入参：conversation_id 会话标识。
        返回值：首条用户消息文本；空会话或无用户消息为 None。
        说明：消息接口游标分页、页内正序，limit 取上限
        200 一次拉回，测评会话一问一答足够；按创建时间
        取最早的用户消息，不依赖返回顺序细节。
        """
        # data：消息列表响应，含 items
        data = self.request_json(
            "GET",
            f"/conversations/{conversation_id}/messages",
            query={"limit": MESSAGE_LIMIT},
        )
        # user_messages：只留用户角色消息，回答不算首问
        user_messages = [
            item for item in (data.get("items") or [])
            if item.get("role") == "user"
        ]
        if not user_messages:
            return None
        # earliest：创建时间最早的用户消息即首问
        earliest = min(
            user_messages,
            key=lambda item: str(item.get("createdAt") or ""),
        )
        # content：首问原文，字段名兼容 content/text
        content = earliest.get("content") or earliest.get("text") or ""
        return str(content) if content else None

    def delete_conversation(
        self,
        # conversation_id：待删会话标识
        conversation_id: str,
    ) -> None:
        """删除本人单个会话，服务端逻辑删除返回 204。

        入参：conversation_id 会话标识。
        返回值：无。
        异常：删除失败抛 ApiError，由调用方逐个记录。
        """
        self.request_json(
            "DELETE", f"/conversations/{conversation_id}"
        )


def match_by_title(
    # title：会话标题原文
    title: str,
    # questions：题集题目清单，含 id 与 question
    questions: list[dict],
) -> dict | None:
    """按标题匹配测评题，命中返回题目字典否则 None。

    入参：title 会话标题、questions 题集清单。
    返回值：命中的题目字典（含 id/question 与 match 方式），
    未命中返回 None。
    说明：三种标题形态都认——测评脚本建的「测评 题号」、
    首问自动生成的全文标题、自动标题截断后的前缀标题
    （摘掉尾部省略号后须是问题前缀且长度至少 8 字，
    防短标题误撞正式对话）。
    """
    # normalized_title：去空白后的标题，比较统一口径
    normalized_title = _normalize_text(title)
    if not normalized_title:
        return None
    for question in questions:
        # eval_title：测评脚本建会话时的标题形态
        eval_title = _normalize_text(f"测评 {question['id']}")
        if normalized_title == eval_title:
            return {**question, "match": "标题为测评题号"}
        # normalized_question：去空白后的问题原文
        normalized_question = _normalize_text(question["question"])
        if normalized_title == normalized_question:
            return {**question, "match": "标题为问题全文"}
        # title_core：摘掉截断省略号后的标题主体
        title_core = normalized_title.rstrip("…").rstrip(".")
        if (
            len(title_core) >= 8
            and title_core != normalized_question
            and normalized_question.startswith(title_core)
        ):
            return {**question, "match": "标题为问题前缀"}
    return None


def find_eval_conversations(
    # client：已登录的接口客户端
    client: ApiClient,
    # conversations：本人全部会话条目
    conversations: list[dict],
    # questions：题集题目清单
    questions: list[dict],
    # include_empty：通用名空会话是否一并列入待删
    include_empty: bool,
) -> list[dict]:
    """从全部会话中挑出测评产生的待删会话。

    入参：client 接口客户端、conversations 全部会话、
    questions 题集清单、include_empty 是否含通用名空会话。
    返回值：待删清单，每项含 conversation 会话条目、
    question 命中的题目（空会话为 None）、match 匹配方式。
    说明：先按标题匹配，省接口调用；标题是通用名的再查
    首问与题集比对；查首问失败的会话保留并打印原因，
    宁可漏删不可误删正式对话。
    """
    # targets：待删清单，顺序与会话列表一致（最近在前）
    targets: list[dict] = []
    for conversation in conversations:
        # title：会话标题，空会话可能为空串
        title = str(conversation.get("title") or "")
        # matched：标题命中的题目，未命中为 None
        matched = match_by_title(title, questions)
        if matched:
            targets.append(
                {
                    "conversation": conversation,
                    "question": matched,
                    "match": matched["match"],
                }
            )
            continue
        if title.strip() not in GENERIC_TITLES:
            # 标题既不是测评形态也不是通用名：正式对话，保留
            continue
        # 通用名会话：查首问，首问与题集某题全文相同才删
        try:
            # first_message：首条用户消息原文，空会话为 None
            first_message = client.first_user_message(
                str(conversation.get("id") or "")
            )
        except ApiError as exc:
            print(f"跳过（查首问失败，保留）：{title or '（空标题）'}"
                  f" {conversation.get('id')}：{exc}")
            continue
        if first_message is None:
            if include_empty:
                targets.append(
                    {
                        "conversation": conversation,
                        "question": None,
                        "match": "通用名空会话",
                    }
                )
            continue
        # normalized_first：去空白后的首问，与问题同口径比较
        normalized_first = _normalize_text(first_message)
        for question in questions:
            if normalized_first == _normalize_text(question["question"]):
                targets.append(
                    {
                        "conversation": conversation,
                        "question": question,
                        "match": "首问与题集相同",
                    }
                )
                break
    return targets


def main() -> int:
    """脚本入口：列清单、等确认、逐个删除并汇总。

    入参：无，参数走命令行与环境变量。
    返回值：退出码，0 全部成功或无可删，1 有删除失败，
    2 凭据/题集等前置条件不满足。
    说明：--dry-run 只列清单；真删必须人工输入确认词
    DELETE，输错或直接回车一律取消，一条不删。
    """
    # parser：命令行参数解析器
    parser = argparse.ArgumentParser(
        description="批量删除测评产生的会话（标题/首问匹配题集）"
    )
    # server_dir：server 目录，默认题集相对它定位，
    # 在腾讯云 server 目录或任意目录跑都能找到题集
    server_dir = Path(__file__).resolve().parent.parent
    parser.add_argument(
        "--questions",
        action="append",
        default=None,
        help="题集 JSONL 路径，可多次传；不传默认真实题集加示例题集",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只列待删清单，不删除",
    )
    parser.add_argument(
        "--include-empty",
        action="store_true",
        help="通用名空会话（新对话/新任务且无消息）一并列入待删",
    )
    # args：解析后的命令行参数
    args = parser.parse_args()

    # question_paths：题集路径清单，默认真实加示例两套
    if args.questions:
        question_paths = [Path(p) for p in args.questions]
    else:
        question_paths = [
            server_dir / "eval" / "questions.jsonl",
            server_dir / "eval" / "questions.example.jsonl",
        ]
        # 示例题集不存在时只用真实题集，不因可选文件报错
        question_paths = [p for p in question_paths if p.is_file()]
    # questions：题集题目清单
    questions = load_questions(question_paths)

    # base_url/email/password/access/refresh：环境变量配置，
    # 凭据只走环境变量，绝不写死、不打印
    base_url = os.environ.get("SAVAWORK_BASE_URL", DEFAULT_BASE_URL)
    email = os.environ.get("SAVAWORK_EMAIL", "")
    password = os.environ.get("SAVAWORK_PASSWORD", "")
    access_token = os.environ.get("SAVAWORK_ACCESS_TOKEN", "")
    refresh_token = os.environ.get("SAVAWORK_REFRESH_TOKEN", "")
    if not access_token and not (email and password):
        print(
            "未给凭据：请设置 SAVAWORK_EMAIL 与 SAVAWORK_PASSWORD"
            "（推荐，401 可自动重登），或 SAVAWORK_ACCESS_TOKEN "
            "与 SAVAWORK_REFRESH_TOKEN 后重试",
            file=sys.stderr,
        )
        return 2

    # client：接口客户端，登录态与重登都在里面
    client = ApiClient(
        base_url, email, password, access_token, refresh_token
    )
    try:
        # conversations：本人全部会话
        conversations = client.list_all_conversations()
    except ApiError as exc:
        print(f"列会话失败：{exc}", file=sys.stderr)
        return 2
    print(f"本人会话共 {len(conversations)} 个，题集 {len(questions)} 题，"
          "正在按标题/首问匹配测评会话……")
    # targets：待删测评会话清单
    targets = find_eval_conversations(
        client, conversations, questions, args.include_empty
    )
    if not targets:
        print("没有匹配到测评会话，无需删除。")
        return 0

    print(f"\n待删测评会话 {len(targets)} 个：")
    for index, target in enumerate(targets, start=1):
        # conversation/question：会话条目与命中的题目
        conversation = target["conversation"]
        question = target["question"]
        # question_label：题号标注，空会话无题号
        question_label = question["id"] if question else "无题号"
        print(
            f"[{index}/{len(targets)}] "
            f"{conversation.get('kind')} "
            f"标题={conversation.get('title') or '（空标题）'} "
            f"题号={question_label} 匹配={target['match']} "
            f"id={conversation.get('id')}"
        )

    if args.dry_run:
        print("\n--dry-run 只列清单，未删除任何会话。")
        return 0

    # typed：人工输入的确认词，必须原样等于 CONFIRM_WORD
    typed = input(
        f"\n确认删除以上 {len(targets)} 个测评会话？"
        f"输入 {CONFIRM_WORD} 后回车执行，其余输入取消："
    ).strip()
    if typed != CONFIRM_WORD:
        print("已取消，未删除任何会话。")
        return 0

    # deleted/failed：删除成功与失败计数，逐个报结果
    deleted = 0
    failed = 0
    for index, target in enumerate(targets, start=1):
        # conversation：当前待删会话条目
        conversation = target["conversation"]
        # conversation_id：当前待删会话标识
        conversation_id = str(conversation.get("id") or "")
        try:
            client.delete_conversation(conversation_id)
            deleted += 1
            print(f"[{index}/{len(targets)}] 已删除 "
                  f"{conversation.get('title') or '（空标题）'} "
                  f"{conversation_id}")
        except ApiError as exc:
            if exc.status == 404:
                # 已不存在按已清理计，不算失败
                deleted += 1
                print(f"[{index}/{len(targets)}] 已不存在，跳过 "
                      f"{conversation_id}")
            else:
                failed += 1
                print(f"[{index}/{len(targets)}] 删除失败 "
                      f"{conversation_id}：{exc}")
    print(f"\n清理完成：成功 {deleted} 个，失败 {failed} 个，"
          f"保留正式会话 {len(conversations) - deleted} 个。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

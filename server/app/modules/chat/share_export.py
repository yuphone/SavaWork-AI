"""聊天分享与导出业务层（chat.share_export）。

分享分两档：internal 企业内部（打开须登录本企业账号）、
public 公开链接（无需登录，可发给客户沟通；管理员可用配置
SHARE_PUBLIC_ENABLED 全局关闭，关闭时创建 public 返回 403）。
分享的是创建时刻的对话快照（当前分支消息正文与出处标题、
链接、页码、片段一并冻结进快照），之后的新消息、重新生成
与删除都不影响已分享内容；链接可设 1/7/30 天有效期或长期
有效，可随时撤销，过期或撤销后查看统一 404 不泄露状态。
分享令牌只在创建响应里出现一次，库里只存 sha256 哈希，
因此分享列表无法再拼出完整链接（url 省略），丢了只能撤销
重建——这是刻意的安全取舍，不是缺陷。
导出支持 Markdown、PDF、DOCX 三种格式，纯标准库生成不引
新依赖：PDF 手写最小合法文件，正文 UTF-16BE 编码并引用
STSong-Light CID 字体显示中文；DOCX 用 zipfile 写 OOXML。
创建、撤销、查看（含被拒查看）、导出均记审计，审计详情
只记标识、档位、格式与条数，绝不记令牌、哈希与正文。
本模块纯逻辑函数（哈希、过期判定、三种格式渲染）不依赖
应用包，可被单元测试直接加载；业务函数内部延迟导入应用
模型与配置，避免纯逻辑测试被整站依赖拖住。
"""

# hashlib：分享令牌 sha256 哈希，库里只存哈希不存明文
import hashlib
# inspect：运行时查看 get_current_user 签名以适配可选鉴权调用
import inspect
# io：DOCX 在内存里拼 zip 包
import io
# re：导出文件名清洗与正文空白归一
import re
# secrets：密码学安全随机生成分享令牌
import secrets
# uuid：不透明字符串 ID 生成
import uuid
# zipfile：DOCX 本质是 OOXML 的 zip 包
import zipfile
# zlib：PDF 内容流压缩，减小文件体积
import zlib
# datetime/timedelta/timezone：UTC 时间与过期计算
from datetime import datetime, timedelta, timezone
# typing.Any：快照字典等松散结构的类型标注
from typing import Any
# urllib.parse.quote：导出文件名进响应头时做 UTF-8 百分号编码
from urllib.parse import quote
# xml.sax.saxutils.escape：DOCX 正文 XML 转义，防正文破坏包结构
from xml.sax.saxutils import escape as xml_escape


# ---------------------------------------------------------------------------
# 纯逻辑：令牌、状态、链接
# ---------------------------------------------------------------------------


def generate_share_token() -> str:
    """生成分享令牌明文，只在创建响应里出现一次。

    返回值：43 字符左右的 URL 安全随机串（32 字节熵）。
    说明：明文不落库、不记审计、不打日志，调用方拼进链接
    返回后即应丢弃；库里只保存 hash_share_token 的结果。
    """
    # token_urlsafe 生成可直接放进 URL 路径的随机串
    return secrets.token_urlsafe(32)


def hash_share_token(
    # 分享令牌明文，创建时生成或查看时从链接路径取得
    token: str,
) -> str:
    """计算分享令牌的 sha256 哈希，落库与查库都用它。

    入参：token 令牌明文。返回值：64 位小写十六进制哈希串。
    说明：查看时对路径令牌做同样哈希再按哈希查行，明文
    从不与库中数据直接比对，库泄露也拼不出可用链接。
    """
    # UTF-8 编码后取 sha256 十六进制摘要
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def share_status(
    # 撤销时间，None 表示未撤销
    revoked_at: datetime | None,
    # 过期时间，None 表示长期有效
    expires_at: datetime | None,
    # 当前时间，naive UTC，与库内时间口径一致
    now: datetime,
) -> str:
    """判定分享当前状态，供列表展示与查看判权共用。

    入参：revoked_at 撤销时间、expires_at 过期时间、
    now 当前时间。返回值：revoked 已撤销 / expired 已过期 /
    active 有效。撤销优先于过期；到期时刻本身即算过期。
    """
    # 已撤销最优先，撤销后立即失效
    if revoked_at is not None:
        return "revoked"
    # 到达或超过过期时间即过期，长期有效 expires_at 为空跳过
    if expires_at is not None and now >= expires_at:
        return "expired"
    # 其余情况链接有效
    return "active"


def is_share_expired(
    # 过期时间，None 表示长期有效
    expires_at: datetime | None,
    # 当前时间，naive UTC
    now: datetime,
) -> bool:
    """判定分享是否已过期，share_status 的过期分支单独暴露供测试。

    入参：expires_at 过期时间、now 当前时间。
    返回值：True 已过期（含到期时刻），长期有效恒 False。
    """
    # 长期有效永不过期；否则到达过期时刻即过期
    return expires_at is not None and now >= expires_at


def build_share_url(
    # 分享链接基址配置 SHARE_BASE_URL，如 https://chat.example.com
    base_url: str,
    # 分享令牌明文，只在创建时拼一次
    token: str,
) -> str:
    """拼分享链接完整地址。

    入参：base_url 配置基址、token 令牌明文。
    返回值：基址加 /shares/view/{token}；基址未配置时返回
    以 / 开头的相对路径，前端按当前站点域名补全，部署文档
    要求正式环境必须配置 SHARE_BASE_URL 才能直接复制发送。
    """
    # 去掉基址尾部斜杠，避免拼出双斜杠
    base = (base_url or "").strip().rstrip("/")
    # 基址为空返回相对路径，已配置返回完整地址
    return f"{base}/shares/view/{token}"


def safe_export_filename(
    # 会话标题，可能含路径分隔符等非法文件名字符
    title: str | None,
    # 扩展名，不带点：md/pdf/docx
    extension: str,
) -> str:
    """生成导出下载文件名，清洗非法字符并限长。

    入参：title 会话标题、extension 扩展名。
    返回值：如「报销流程.md」；标题为空或清洗后为空时
    回落「对话导出.md」。最长保留 60 字防响应头过长。
    """
    # 去掉 Windows 与路径非法字符及控制字符
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", title or "").strip()
    # 连续空白压成单个空格
    cleaned = re.sub(r"\s+", " ", cleaned)
    # 限长 60 字，清洗后为空回落默认名
    cleaned = cleaned[:60].strip() or "对话导出"
    # 拼扩展名返回
    return f"{cleaned}.{extension}"


# ---------------------------------------------------------------------------
# 纯逻辑：快照消息到三种导出格式
# 快照消息结构（创建分享与导出共用）：
# {"role": "user"|"assistant", "content": 正文,
#  "createdAt": ISO 时间串,
#  "sources": [{"kind","title","url","page","snippet","documentId"}]}
# ---------------------------------------------------------------------------


def _role_label(
    # 消息角色 user/assistant
    role: str,
) -> str:
    """把消息角色转展示称呼。

    入参：role 角色代码。返回值：用户 / 助手，未知角色按助手。
    """
    # 用户提问与助手回答两种称呼
    return "用户" if role == "user" else "助手"


def _source_line(
    # 单条出处快照字典
    source: dict[str, Any],
) -> str:
    """把一条出处拼成一行纯文本（标题、页码、链接）。

    入参：source 出处字典。返回值：如「报销制度（第 3 页）
    https://…」；标题为空回落「未命名出处」。
    """
    # 出处标题，空标题回落占位不编造
    title = (source.get("title") or "").strip() or "未命名出处"
    # 页码片段，分页文档才有
    page = source.get("page")
    # 链接片段，联网出处才有，企业资料出处通常无链接
    url = (source.get("url") or "").strip()
    # 依次拼标题、页码、链接，缺项跳过
    parts = [title]
    if page:
        parts.append(f"（第 {page} 页）")
    if url:
        parts.append(url)
    # 空格连接成一行
    return " ".join(parts)


def render_markdown(
    # 会话标题，导出文件一级标题
    title: str,
    # 快照消息列表，结构见本节注释
    messages: list[dict[str, Any]],
    # 导出或分享时间说明行，可为空不写
    meta_line: str | None = None,
) -> str:
    """把对话快照渲染成 Markdown 文本。

    入参：title 会话标题、messages 快照消息、meta_line
    时间说明行。返回值：Markdown 全文，含标题、逐条消息
    （角色加时间作二级标题、正文原样保留 Markdown）、
    出处列表（有链接用 Markdown 链接语法，片段用引用块）。
    """
    # 行缓冲，逐段追加后统一连接
    lines: list[str] = [f"# {title or '未命名对话'}", ""]
    # 时间说明行，导出时写导出时间、分享快照不写
    if meta_line:
        lines.extend([f"> {meta_line}", ""])
    # 逐条消息渲染
    for message in messages:
        # 角色与时间作二级标题，时间缺失只写角色
        created = (message.get("createdAt") or "").strip()
        heading = _role_label(message.get("role") or "")
        if created:
            heading = f"{heading} · {created}"
        lines.extend([f"## {heading}", ""])
        # 正文原样保留，本身即 Markdown
        lines.extend([(message.get("content") or "").strip(), ""])
        # 出处列表，有出处才写小节
        sources = message.get("sources") or []
        if sources:
            lines.extend(["**出处：**", ""])
            for source in sources:
                # 出处标题与链接
                src_title = (source.get("title") or "").strip() or "未命名出处"
                src_url = (source.get("url") or "").strip()
                page = source.get("page")
                # 页码后缀
                page_suffix = f"（第 {page} 页）" if page else ""
                # 有链接用 Markdown 链接，无链接只写标题
                if src_url:
                    lines.append(f"- [{src_title}]({src_url}){page_suffix}")
                else:
                    lines.append(f"- {src_title}{page_suffix}")
                # 引用片段用引用块缩进在条目下
                snippet = (source.get("snippet") or "").strip()
                if snippet:
                    lines.append(f"  > {snippet}")
            lines.append("")
    # 连接并保证文件以换行结尾
    return "\n".join(lines).rstrip() + "\n"


def _document_blocks(
    # 会话标题
    title: str,
    # 快照消息列表
    messages: list[dict[str, Any]],
    # 时间说明行，可为空
    meta_line: str | None,
) -> list[tuple[str, str]]:
    """把对话快照拆成带样式标记的文本块，PDF 与 DOCX 共用。

    入参：title 标题、messages 快照消息、meta_line 说明行。
    返回值：(样式, 文本) 列表，样式 title 标题 / meta 说明 /
    role 角色行 / body 正文 / source 出处行。
    说明：正文按原始换行拆行，Markdown 标记原样保留为文本，
    不做富文本解析，保证导出内容与对话原文一致不丢信息。
    """
    # 文本块缓冲
    blocks: list[tuple[str, str]] = [("title", title or "未命名对话")]
    # 时间说明行
    if meta_line:
        blocks.append(("meta", meta_line))
    # 逐条消息拆块
    for message in messages:
        # 角色行带时间
        created = (message.get("createdAt") or "").strip()
        heading = _role_label(message.get("role") or "")
        if created:
            heading = f"{heading} · {created}"
        blocks.append(("role", heading))
        # 正文逐行成块，空行保留为空块占行距
        for line in (message.get("content") or "").splitlines() or [""]:
            blocks.append(("body", line))
        # 出处逐条成块，片段单独一行缩进展示
        for source in message.get("sources") or []:
            blocks.append(("source", f"出处：{_source_line(source)}"))
            snippet = (source.get("snippet") or "").strip()
            if snippet:
                blocks.append(("source", f"　{snippet}"))
    # 返回全部文本块
    return blocks


def _char_width_units(
    # 单个字符
    char: str,
) -> int:
    """估算字符在 PDF 中的宽度单位（千分之一字号）。

    入参：char 单字符。返回值：全角字符 1000、半角 500，
    与 CID 字体默认宽度 DW 1000 的排版估算口径一致，
    只用于折行估算，不追求精确字宽。
    """
    # 码点大于等于 0x1100 的多为全角（中日韩、假名、全角符号）
    return 1000 if ord(char) >= 0x1100 else 500


def _wrap_line(
    # 待折行文本
    text: str,
    # 每行可用宽度，单位为千分之一字号乘字号后的点数
    max_width_points: float,
    # 字号，单位点
    font_size: float,
) -> list[str]:
    """按估算字宽把一行文本折成多行，超长单词硬切不断行溢出。

    入参：text 原文行、max_width_points 行宽点数、
    font_size 字号。返回值：折行后的文本行列表，空行返回
    一个空串占位保持段落间距。
    """
    # 空行原样返回占位
    if not text:
        return [""]
    # 折行结果与当前行缓冲、当前行已用宽度
    wrapped: list[str] = []
    current = ""
    current_width = 0.0
    # 逐字累加宽度，超宽先断行再放当前字
    for char in text:
        # 当前字宽度点数
        char_width = _char_width_units(char) / 1000.0 * font_size
        # 当前行放不下且非空时断行
        if current and current_width + char_width > max_width_points:
            wrapped.append(current)
            current = ""
            current_width = 0.0
        # 当前字进当前行
        current += char
        current_width += char_width
    # 收尾最后一行
    if current:
        wrapped.append(current)
    # 返回折行结果
    return wrapped


def render_pdf(
    # 会话标题
    title: str,
    # 快照消息列表
    messages: list[dict[str, Any]],
    # 时间说明行，可为空
    meta_line: str | None = None,
) -> bytes:
    """把对话快照渲染成最小合法 PDF 字节，纯标准库手写。

    入参：title 标题、messages 快照消息、meta_line 说明行。
    返回值：PDF 文件字节，以 %PDF 开头、%%EOF 结尾。
    说明：正文以 UTF-16BE 十六进制串写入内容流，字体引用
    Adobe-GB1 的 STSong-Light CID 字体（UniGB-UCS2-H 编码），
    阅读器自带该字体即可显示中文，无需嵌入字体文件；
    个别阅读器缺字体时可能回落替代字体，属已知取舍。
    A4 纵向、页边距 48 点，标题 16 点、角色行 12 点、
    正文 11 点、说明与出处 9.5 点，自动折行分页。
    """
    # 页面尺寸 A4 点数与页边距
    page_width, page_height, margin = 595.28, 841.89, 48.0
    # 正文可用宽度
    text_width = page_width - margin * 2
    # 各样式字号与行高（点）
    style_metrics = {
        "title": (16.0, 24.0),
        "meta": (9.5, 15.0),
        "role": (12.0, 20.0),
        "body": (11.0, 16.5),
        "source": (9.5, 14.5),
    }
    # 展开成逐行排版指令：(字号, 行高, 文本)
    layout_lines: list[tuple[float, float, str]] = []
    for style, text in _document_blocks(title, messages, meta_line):
        # 本样式字号与行高
        font_size, line_height = style_metrics[style]
        # 按可用宽度折行后逐行入列
        for wrapped in _wrap_line(text, text_width, font_size):
            layout_lines.append((font_size, line_height, wrapped))
        # 标题与角色行后加半行间距，段落更分明
        if style in ("title", "role"):
            layout_lines.append((font_size, line_height * 0.5, ""))
    # 按页高分页：每页是内容流操作串列表
    pages: list[list[str]] = []
    # 当前页操作串与当前纵坐标（PDF 原点在左下）
    current_ops: list[str] = []
    cursor_y = page_height - margin
    for font_size, line_height, text in layout_lines:
        # 本行放不下当前页则换页
        if cursor_y - line_height < margin:
            pages.append(current_ops)
            current_ops = []
            cursor_y = page_height - margin
        # 下移一行基线
        cursor_y -= line_height
        # 空行只占行距不写文字操作
        if not text:
            continue
        # 正文 UTF-16BE 十六进制串，配合 UniGB-UCS2-H 编码
        hex_text = text.encode("utf-16-be").hex().upper()
        # 写一行文字：设字体字号、定位、显示
        current_ops.append(
            f"BT /F1 {font_size:g} Tf {margin:g} {cursor_y:.2f} Td "
            f"<{hex_text}> Tj ET"
        )
    # 收尾最后一页，空对话也至少一页
    pages.append(current_ops)
    # 全文用字集合，ToUnicode 映射用（编码即 Unicode 码点）
    used_chars = sorted({char for _size, _height, text in layout_lines
                         for char in text})
    # ToUnicode CMap：bfchar 逐字映射，助阅读器复制与检索中文，
    # 每段最多 100 条符合 CMap 规范
    cmap_lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) "
        "/Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    # 分段写 bfchar 映射
    for start in range(0, len(used_chars), 100):
        chunk = used_chars[start:start + 100]
        cmap_lines.append(f"{len(chunk)} beginbfchar")
        for char in chunk:
            code = f"{ord(char):04X}"
            cmap_lines.append(f"<{code}> <{code}>")
        cmap_lines.append("endbfchar")
    cmap_lines.extend([
        "endcmap",
        "CMapName currentdict /CMap defineresource pop",
        "end",
        "end",
    ])
    # CMap 内容流压缩
    cmap_stream = zlib.compress("\n".join(cmap_lines).encode("ascii"))
    # 组装 PDF 对象：1 目录、2 页树、3 字体、4 后代字体、
    # 5 字体描述、6 ToUnicode，之后每页两个对象（页字典加内容流）
    objects: list[bytes] = []
    # 页对象编号列表，页树 Kids 引用
    page_object_ids: list[int] = []
    # 下一个对象编号，从 7 起给页面用
    next_id = 7
    # 页面对象字节暂存，编号与内容对应
    page_objects: dict[int, bytes] = {}
    for ops in pages:
        # 内容流原文并压缩
        stream = zlib.compress("\n".join(ops).encode("ascii"))
        # 页字典对象编号与内容流对象编号
        page_id, content_id = next_id, next_id + 1
        next_id += 2
        page_object_ids.append(page_id)
        # 页字典：A4 尺寸、引用字体与内容流
        page_objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page_width:g} {page_height:g}] "
            f"/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        # 内容流对象：声明长度与压缩过滤器
        page_objects[content_id] = (
            b"<< /Length " + str(len(stream)).encode("ascii")
            + b" /Filter /FlateDecode >>\nstream\n" + stream + b"\nendstream"
        )
    # 固定对象 1 到 5
    fixed_objects = {
        # 目录，指向页树
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        # 页树，列全部页对象
        2: (
            "<< /Type /Pages /Kids ["
            + " ".join(f"{pid} 0 R" for pid in page_object_ids)
            + f"] /Count {len(page_object_ids)} >>"
        ).encode("ascii"),
        # Type0 字体：STSong-Light 加 UniGB-UCS2-H 编码与 ToUnicode
        3: (
            b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light "
            b"/Encoding /UniGB-UCS2-H /DescendantFonts [4 0 R] "
            b"/ToUnicode 6 0 R >>"
        ),
        # CID 后代字体：Adobe-GB1 字符集，默认宽度 1000（全角），
        # ASCII 可见字符宽度表声明 500，与折行估算一致防溢出页边
        4: (
            b"<< /Type /Font /Subtype /CIDFontType0 "
            b"/BaseFont /STSong-Light "
            b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) "
            b"/Supplement 2 >> /FontDescriptor 5 0 R /DW 1000 "
            b"/W [32 [" + b" ".join([b"500"] * 95) + b"]] >>"
        ),
        # 字体描述：字框与斜体角等必填项，引用阅读器自带字体不嵌入
        5: (
            b"<< /Type /FontDescriptor /FontName /STSong-Light "
            b"/Flags 6 /FontBBox [0 -200 1000 900] /ItalicAngle 0 "
            b"/Ascent 880 /Descent -120 /CapHeight 700 /StemV 80 >>"
        ),
        # ToUnicode CMap 流对象，复制检索映射
        6: (
            b"<< /Length " + str(len(cmap_stream)).encode("ascii")
            + b" /Filter /FlateDecode >>\nstream\n" + cmap_stream
            + b"\nendstream"
        ),
    }
    # 合并全部对象并按编号排序输出
    all_objects = {**fixed_objects, **page_objects}
    # PDF 文件头，含二进制标记行防文本传输破坏
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    # 各对象在文件中的字节偏移，交叉引用表用
    offsets: dict[int, int] = {}
    for object_id in sorted(all_objects):
        # 记录偏移后写对象
        offsets[object_id] = len(output)
        output += f"{object_id} 0 obj\n".encode("ascii")
        output += all_objects[object_id]
        output += b"\nendobj\n"
    # 交叉引用表起始偏移
    xref_offset = len(output)
    # 对象总数含 0 号空闲对象
    object_count = max(all_objects) + 1
    output += f"xref\n0 {object_count}\n".encode("ascii")
    # 0 号空闲条目
    output += b"0000000000 65535 f \n"
    # 逐对象偏移条目，固定 20 字节一行
    for object_id in range(1, object_count):
        output += f"{offsets[object_id]:010d} 00000 n \n".encode("ascii")
    # 文件尾：指向目录与交叉引用表
    output += (
        f"trailer\n<< /Size {object_count} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")
    # 返回完整 PDF 字节
    return bytes(output)


def render_docx(
    # 会话标题
    title: str,
    # 快照消息列表
    messages: list[dict[str, Any]],
    # 时间说明行，可为空
    meta_line: str | None = None,
) -> bytes:
    """把对话快照渲染成 DOCX 字节，zipfile 写最小 OOXML 包。

    入参：title 标题、messages 快照消息、meta_line 说明行。
    返回值：DOCX 文件字节（zip 包，PK 魔数），含
    [Content_Types].xml、_rels/.rels、word/document.xml、
    word/styles.xml 四个部件，Word 与 WPS 均可打开；
    正文逐行成段、保留原文换行，标题与角色行用标题样式。
    """
    # 样式到段落样式标识的映射
    style_ids = {
        "title": "Title",
        "meta": "MetaText",
        "role": "Heading1",
        "body": "Normal",
        "source": "SourceText",
    }
    # 段落 XML 缓冲
    paragraphs: list[str] = []
    for style, text in _document_blocks(title, messages, meta_line):
        # 本块段落样式标识
        style_id = style_ids[style]
        # 正文 XML 转义，空行写空段落占行距
        run = (
            f'<w:r><w:t xml:space="preserve">{xml_escape(text)}</w:t></w:r>'
            if text else ""
        )
        # 拼段落：段落样式加文本运行
        paragraphs.append(
            f'<w:p><w:pPr><w:pStyle w:val="{style_id}"/></w:pPr>{run}</w:p>'
        )
    # 主文档 XML：段落加 A4 页面设置
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>'
        + "".join(paragraphs)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" '
        'w:left="1134"/></w:sectPr></w:body></w:document>'
    )
    # 样式表 XML：标题、角色行、正文、说明与出处五种样式，
    # 中文字体统一宋体、英文字体 Calibri，字号半点单位
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:rPr>'
        '<w:rFonts w:ascii="Calibri" w:eastAsia="宋体"/>'
        '<w:sz w:val="22"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Title">'
        '<w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:rPr>'
        '<w:b/><w:sz w:val="36"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1">'
        '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:rPr>'
        '<w:b/><w:sz w:val="26"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="MetaText">'
        '<w:name w:val="Meta Text"/><w:basedOn w:val="Normal"/><w:rPr>'
        '<w:color w:val="666666"/><w:sz w:val="19"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="SourceText">'
        '<w:name w:val="Source Text"/><w:basedOn w:val="Normal"/><w:rPr>'
        '<w:color w:val="555555"/><w:sz w:val="19"/></w:rPr></w:style>'
        "</w:styles>"
    )
    # 内容类型声明：主文档与样式表两个部件
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="'
        'application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="'
        'application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.styles+xml"/></Types>'
    )
    # 包关系：根指向主文档
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
        'org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    # 文档关系：主文档指向样式表
    document_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.'
        'org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/></Relationships>'
    )
    # 内存 zip 包缓冲
    buffer = io.BytesIO()
    # 逐部件写入，统一压缩
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types_xml)
        archive.writestr("_rels/.rels", rels_xml)
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/styles.xml", styles_xml)
        archive.writestr("word/_rels/document.xml.rels", document_rels_xml)
    # 返回 DOCX 字节
    return buffer.getvalue()


# 导出格式到扩展名与媒体类型的映射，接口层组响应头用
EXPORT_FORMATS: dict[str, tuple[str, str]] = {
    # Markdown 纯文本
    "markdown": ("md", "text/markdown; charset=utf-8"),
    # PDF 文档
    "pdf": ("pdf", "application/pdf"),
    # DOCX 文档
    "docx": (
        "docx",
        "application/vnd.openxmlformats-officedocument."
        "wordprocessingml.document",
    ),
}


def render_export(
    # 导出格式 markdown/pdf/docx
    export_format: str,
    # 会话标题
    title: str,
    # 快照消息列表
    messages: list[dict[str, Any]],
    # 导出时间说明行
    meta_line: str | None = None,
) -> bytes:
    """按格式分发渲染导出文件字节。

    入参：export_format 格式、title 标题、messages 快照消息、
    meta_line 说明行。返回值：文件字节。
    异常：格式不在三档内抛 ValueError，业务层转 400。
    """
    # Markdown 编码 UTF-8 字节
    if export_format == "markdown":
        return render_markdown(title, messages, meta_line).encode("utf-8")
    # PDF 手写渲染
    if export_format == "pdf":
        return render_pdf(title, messages, meta_line)
    # DOCX 打包渲染
    if export_format == "docx":
        return render_docx(title, messages, meta_line)
    # 未知格式明确报错，不静默回落某种格式
    raise ValueError(f"不支持的导出格式：{export_format}")


def content_disposition(
    # 下载文件名，含中文
    filename: str,
) -> str:
    """拼附件下载响应头，中文文件名用 RFC 5987 编码。

    入参：filename 文件名。返回值：Content-Disposition 头值，
    同时带 ASCII 回落名与 UTF-8 编码名，浏览器正确显示中文。
    """
    # ASCII 回落名，非 ASCII 字符替换为下划线
    fallback = filename.encode("ascii", "replace").decode("ascii")
    fallback = fallback.replace("?", "_").replace('"', "_")
    # UTF-8 百分号编码名
    encoded = quote(filename, safe="")
    # 双写文件名兼容新旧浏览器
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


# ---------------------------------------------------------------------------
# 业务层：判权、快照、审计与五个接口的业务函数
# 应用包依赖在函数内延迟导入，纯逻辑测试加载本文件不受影响。
# ---------------------------------------------------------------------------


def _now() -> datetime:
    """取当前 UTC 时间并去掉时区信息落库。

    返回值：naive UTC datetime，与全站库表口径一致。
    """
    # 带时区 UTC 转 naive 存储
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_id(
    # ID 前缀，如 shr、aud
    prefix: str,
) -> str:
    """生成不透明字符串 ID，总长不超过库表 36 字符。

    入参：prefix 前缀。返回值：前缀加下划线加十六进制随机串。
    """
    # 随机串可用长度：总长 36 减前缀与下划线
    random_length = 36 - len(prefix) - 1
    # uuid4 十六进制按可用长度截取后拼前缀
    return f"{prefix}_{uuid.uuid4().hex[:random_length]}"


def _iso_utc(
    # 库内 naive UTC 时间，可为空
    value: datetime | None,
) -> str | None:
    """把库内 UTC 时间转 ISO 8601 带时区字符串。

    入参：value 时间或 None。返回值：如 2026-12-28T03:00:00.000Z，
    空值返回 None 由接口层省略。
    """
    # 空值不下发
    if value is None:
        return None
    # 补 UTC 时区后格式化，毫秒保留三位并以 Z 结尾
    aware = value.replace(tzinfo=timezone.utc)
    return aware.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_platform(
    # 客户端上报来源端，可为空或非法
    platform: str | None,
    # 非法或缺失时的回落端，登录接口 desktop、分享查看 web
    fallback: str = "desktop",
) -> str:
    """归一化来源端，非法回落指定端保证落库非空。

    入参：platform 原始来源端、fallback 回落端。
    返回值：desktop/web/mobile。
    """
    # 去空格转小写后校验枚举
    value = (platform or "").strip().lower()
    # 合法值原样返回，非法回落
    return value if value in ("desktop", "web", "mobile") else fallback


def _audit(
    # 数据库会话，与业务同一事务
    session: Any,
    # 操作人用户标识，匿名查看记 anonymous
    actor_user_id: str,
    # 审计动作，如 chat.share_create
    action: str,
    # 来源端
    platform: str,
    # 目标类型，conversation 或 conversation_share
    target_type: str,
    # 目标标识
    target_id: str,
    # 操作 IP，可为空
    ip: str | None,
    # 审计详情，只记标识档位格式条数，不记令牌哈希正文
    detail: dict[str, Any] | None = None,
) -> None:
    """写一条审计日志，只 add 不提交，由调用方同事务提交。

    入参：session 会话、actor_user_id 操作人、action 动作、
    platform 来源端、target_type 目标类型、target_id 目标标识、
    ip 操作 IP、detail 详情。返回值：无。
    说明：复用账号域 AuditLog 模型，与聊天域 service._audit
    同一口径；匿名公开查看操作人记 anonymous 并在详情标明，
    不冒充分享创建人操作。
    """
    # 延迟导入账号域审计模型
    from app.modules.auth.models import AuditLog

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
    user: Any,
) -> None:
    """校验用户可使用聊天业务接口，与 service 同一口径。

    入参：user 当前用户。返回值：无。
    异常：首次强制改密未完成抛 403，不能只靠前端门禁。
    """
    # 延迟导入统一业务异常
    from app.core.errors import ApiError

    # 首次改密标记未清时拒绝分享与导出
    if getattr(user, "must_change_password", 0):
        raise ApiError(403, "forbidden", "请先修改初始密码后再使用聊天。")


async def _owned_conversation(
    # 数据库会话
    session: Any,
    # 当前用户
    user: Any,
    # 会话标识
    conversation_id: str,
    # 来源端，越权审计用
    platform: str,
    # 操作 IP，越权审计用
    ip: str | None,
) -> Any:
    """取本人未删除会话，非本人或不存在统一 404 重新判权。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP。返回值：Conversation 行。
    异常：非本人或不存在抛 404；他人会话存在时先写越权审计
    再抛，不泄露存在性，管理员也不能分享或导出员工对话。
    """
    # 延迟导入查询工具、异常与会话模型
    from sqlalchemy import select

    from app.core.errors import ApiError
    from app.modules.chat.models import Conversation

    # 查询未删除会话
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.deleted_at.is_(None),
    )
    conversation = (await session.execute(statement)).scalar_one_or_none()
    # 不存在统一 404
    if conversation is None:
        raise ApiError(404, "not_found", "会话不存在。")
    # 非本人统一 404 并留越权审计
    if conversation.owner_user_id != user.id:
        # 回滚当前事务后再写审计，避免审计被连带回滚
        await session.rollback()
        _audit(
            session, user.id, "chat.access_denied", platform,
            "conversation", conversation_id, ip, {"reason": "not_owner"},
        )
        await session.commit()
        raise ApiError(404, "not_found", "会话不存在。")
    # 返回本人会话
    return conversation


async def _snapshot_messages(
    # 数据库会话
    session: Any,
    # 会话标识
    conversation_id: str,
) -> list[dict[str, Any]]:
    """冻结会话当前分支消息为快照字典列表，含出处。

    入参：session 会话、conversation_id 会话标识。
    返回值：快照消息列表，时间正序；只含当前分支
    （未被新分支替代）、未删除、非生成中的用户与助手消息，
    每条带出处标题、链接、页码、片段与资料标识。
    说明：生成中回答内容未定型不进快照；失败与停止回答
    按当时正文冻结，查看者看到的与创建者当时所见一致。
    """
    # 延迟导入查询工具与消息、出处模型
    from sqlalchemy import select

    from app.modules.chat.models import Message, MessageSource

    # 查当前分支消息，时间正序、同刻按标识稳定排序
    statement = (
        select(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            Message.superseded_at.is_(None),
            Message.role.in_(("user", "assistant")),
            Message.status != "generating",
        )
        .order_by(Message.created_at, Message.id)
    )
    messages = list((await session.execute(statement)).scalars().all())
    # 无消息直接返回空快照
    if not messages:
        return []
    # 批量查全部消息出处，按消息分组防逐条查询
    message_ids = [message.id for message in messages]
    source_statement = (
        select(MessageSource)
        .where(
            MessageSource.message_id.in_(message_ids),
            MessageSource.deleted_at.is_(None),
        )
        .order_by(MessageSource.sort_order, MessageSource.created_at)
    )
    sources = list((await session.execute(source_statement)).scalars().all())
    # 出处按消息标识分组
    sources_by_message: dict[str, list[dict[str, Any]]] = {}
    for source in sources:
        sources_by_message.setdefault(source.message_id, []).append(
            {
                # 来源类型 document 企业资料 / web 联网网页
                "kind": source.source_type
                if source.source_type in ("document", "web")
                else "document",
                # 出处标题快照
                "title": source.title or "",
                # 企业资料标识，联网出处为空
                "documentId": source.document_id,
                # 出处页码
                "page": source.page_no,
                # 来源链接，联网出处有
                "url": source.url,
                # 引用片段快照
                "snippet": source.snippet,
            }
        )
    # 组装快照消息字典
    return [
        {
            # 消息角色
            "role": message.role,
            # 消息正文 Markdown
            "content": message.content or "",
            # 发送时间 ISO 串
            "createdAt": _iso_utc(message.created_at) or "",
            # 出处列表，无出处为空列表
            "sources": sources_by_message.get(message.id, []),
        }
        for message in messages
    ]


def _share_out(
    # 分享行
    share: Any,
    # 当前时间，判定状态用
    now: datetime,
    # 完整链接，仅创建响应传入，列表省略
    url: str | None = None,
) -> Any:
    """把分享行转契约出参。

    入参：share 分享行、now 当前时间、url 完整链接（可选）。
    返回值：ShareOut；列表调用不传 url，响应省略该字段，
    因为库里只有令牌哈希拼不出链接。
    """
    # 延迟导入分享出参模型
    from app.modules.chat.schemas import ShareOut

    # 组装出参，状态按撤销与过期实时判定不存冗余状态
    return ShareOut(
        id=share.id,
        conversationId=share.conversation_id,
        visibility=share.visibility,
        url=url,
        status=share_status(share.revoked_at, share.expires_at, now),
        expiresAt=_iso_utc(share.expires_at),
        createdAt=_iso_utc(share.created_at) or "",
        platform=_normalize_platform(share.created_platform),
        viewCount=share.view_count or 0,
    )


async def create_share(
    # 数据库会话
    session: Any,
    # 当前登录用户，分享创建者
    user: Any,
    # 被分享会话标识
    conversation_id: str,
    # 创建入参，可见范围与有效期天数
    body: Any,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> Any:
    """创建分享链接，冻结创建时刻对话快照并记审计。

    入参：session 会话、user 创建者、conversation_id 会话标识、
    body 创建入参、platform 来源端、ip 操作 IP。
    返回值：ShareOut，含完整链接 url，令牌明文仅此一次出现。
    异常：非本人会话 404；管理员关闭公开分享时创建 public
    抛 403；首次强制改密未完成抛 403。
    """
    # 延迟导入配置、异常与分享模型
    from app.core.config import get_settings
    from app.core.errors import ApiError
    from app.modules.chat.models import ConversationShare

    # 来源端归一化
    platform = _normalize_platform(platform)
    # 强制改密门禁
    _ensure_can_use_chat(user)
    # 全局配置，公开分享开关与链接基址
    settings = get_settings()
    # 公开分享被管理员关闭时明确 403，internal 不受影响
    if body.visibility == "public" and not settings.share_public_enabled:
        raise ApiError(
            403, "forbidden",
            "管理员已关闭公开分享，只能创建企业内部分享。",
        )
    # 重新判权：只能分享本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 冻结创建时刻快照消息与标题
    messages = await _snapshot_messages(session, conversation_id)
    title_snapshot = (conversation.title or "").strip() or "未命名对话"
    # 生成令牌明文，库里只存哈希
    token = generate_share_token()
    # 当前时间与过期时间，不传有效期为长期有效
    now = _now()
    expires_at = (
        now + timedelta(days=body.expiresInDays)
        if body.expiresInDays else None
    )
    # 分享行落库
    share = ConversationShare(
        id=_new_id("shr"),
        conversation_id=conversation_id,
        owner_user_id=user.id,
        visibility=body.visibility,
        token_hash=hash_share_token(token),
        title_snapshot=title_snapshot[:500],
        snapshot={"title": title_snapshot, "messages": messages},
        message_count=len(messages),
        view_count=0,
        last_viewed_at=None,
        expires_at=expires_at,
        revoked_at=None,
        created_at=now,
        updated_at=now,
        deleted_at=None,
        created_platform=platform,
        updated_platform=platform,
    )
    session.add(share)
    # 记审计：只记档位、有效期与条数，不记令牌与哈希
    _audit(
        session, user.id, "chat.share_create", platform,
        "conversation_share", share.id, ip,
        {
            "conversationId": conversation_id,
            "visibility": body.visibility,
            "expiresInDays": body.expiresInDays,
            "messageCount": len(messages),
        },
    )
    # 同事务提交
    await session.commit()
    # 拼完整链接仅本次返回
    url = build_share_url(settings.share_base_url, token)
    return _share_out(share, now, url=url)


async def list_shares(
    # 数据库会话
    session: Any,
    # 当前登录用户
    user: Any,
    # 会话标识
    conversation_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> Any:
    """列出本人会话的全部分享，含已过期与已撤销状态。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    platform 来源端、ip 操作 IP。返回值：ShareListOut，
    创建时间倒序；条目不含 url（库里只有令牌哈希）。
    异常：非本人会话 404。
    """
    # 延迟导入查询工具、分享模型与列表出参
    from sqlalchemy import select

    from app.modules.chat.models import ConversationShare
    from app.modules.chat.schemas import ShareListOut

    # 来源端归一化
    platform = _normalize_platform(platform)
    # 强制改密门禁
    _ensure_can_use_chat(user)
    # 重新判权：只能看本人会话的分享
    await _owned_conversation(session, user, conversation_id, platform, ip)
    # 查本会话全部分享，含已撤销（逻辑删除标记）行供展示状态
    statement = (
        select(ConversationShare)
        .where(
            ConversationShare.conversation_id == conversation_id,
            ConversationShare.owner_user_id == user.id,
        )
        .order_by(ConversationShare.created_at.desc())
    )
    shares = list((await session.execute(statement)).scalars().all())
    # 当前时间统一判定各条状态
    now = _now()
    return ShareListOut(items=[_share_out(share, now) for share in shares])


async def revoke_share(
    # 数据库会话
    session: Any,
    # 当前登录用户
    user: Any,
    # 分享标识
    share_id: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> None:
    """撤销分享链接，立即失效并记审计，重复撤销幂等。

    入参：session 会话、user 当前用户、share_id 分享标识、
    platform 来源端、ip 操作 IP。返回值：无，接口层回 204。
    异常：分享不存在或非本人创建统一 404。
    说明：撤销打 revoked_at 并逻辑删除，行保留供列表展示
    已撤销状态与审计追溯，快照不物理清除。
    """
    # 延迟导入查询工具、异常与分享模型
    from sqlalchemy import select

    from app.core.errors import ApiError
    from app.modules.chat.models import ConversationShare

    # 来源端归一化
    platform = _normalize_platform(platform)
    # 强制改密门禁
    _ensure_can_use_chat(user)
    # 按标识查分享行，含已撤销行以便幂等处理
    statement = select(ConversationShare).where(
        ConversationShare.id == share_id
    )
    share = (await session.execute(statement)).scalar_one_or_none()
    # 不存在或非本人创建统一 404，不泄露他人分享存在性
    if share is None or share.owner_user_id != user.id:
        raise ApiError(404, "not_found", "分享不存在。")
    # 已撤销重复调用直接成功，不重复记审计
    if share.revoked_at is not None:
        return
    # 打撤销与逻辑删除标记，链接立即失效
    now = _now()
    share.revoked_at = now
    share.deleted_at = now
    share.updated_at = now
    share.updated_platform = platform
    # 记审计
    _audit(
        session, user.id, "chat.share_revoke", platform,
        "conversation_share", share.id, ip,
        {"conversationId": share.conversation_id,
         "visibility": share.visibility},
    )
    # 同事务提交
    await session.commit()


async def _resolve_viewer(
    # 数据库会话，传给账号域鉴权校验
    session: Any,
    # Authorization 请求头原文，如 Bearer xxx
    authorization: str | None,
    # 当前 HTTP 请求对象，鉴权函数需要时传入
    request: Any,
) -> Any:
    """经账号域 get_current_user 校验查看者登录态。

    入参：session 会话、authorization 授权头、request 请求。
    返回值：登录用户对象。
    异常：无授权头、令牌无效或账号不可用抛 401 明示。
    说明：查看接口不能挂强制登录依赖（public 无需登录），
    故在此按 get_current_user 的实际签名适配调用：参数名
    命中 session/db 传会话、authorization 传授权头原文、
    token/access_token 传去掉 Bearer 前缀的令牌、request
    传请求对象；其余带默认值的参数不传走默认。校验逻辑
    本身完全复用账号域，不在此自研令牌解析。
    """
    # 延迟导入异常与账号域当前用户依赖
    from app.core.errors import ApiError
    from app.modules.auth.router import get_current_user

    # 无授权头直接 401，不进校验函数
    if not authorization or not authorization.strip():
        raise ApiError(401, "unauthorized", "企业内部分享须先登录。")
    # 去掉 Bearer 前缀的令牌本体，个别签名直接收令牌时用
    token = authorization.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    # 按参数名组装调用实参
    kwargs: dict[str, Any] = {}
    for name, parameter in inspect.signature(get_current_user).parameters.items():
        # 会话类参数名
        if name in ("session", "db", "db_session"):
            kwargs[name] = session
        # 授权头类参数名，传原文
        elif name in ("authorization", "auth_header"):
            kwargs[name] = authorization
        # 令牌类参数名，传令牌本体
        elif name in ("token", "access_token"):
            kwargs[name] = token
        # 请求对象参数名
        elif name == "request":
            kwargs[name] = request
        # HTTPBearer 凭据类参数名，构造凭据对象传入
        elif name in ("credentials", "auth", "authorization_credentials"):
            try:
                # FastAPI 安全凭据类型，服务端环境必有
                from fastapi.security import HTTPAuthorizationCredentials

                kwargs[name] = HTTPAuthorizationCredentials(
                    scheme="Bearer", credentials=token
                )
            except Exception:
                # 构造失败回落传令牌本体，由校验函数自行判定
                kwargs[name] = token
        # 其余无默认值参数无法适配，明确 401 不猜测调用
        elif parameter.default is inspect.Parameter.empty:
            raise ApiError(
                401, "unauthorized",
                "企业内部分享须先登录（登录校验不可用，请重新登录后重试）。",
            )
    # 调用账号域校验，同步异步两种形态都兼容
    try:
        result = get_current_user(**kwargs)
        if inspect.isawaitable(result):
            result = await result
    except ApiError:
        # 账号域已给出明确错误原样上抛
        raise
    except Exception:
        # 其余校验失败统一 401，不透传内部细节
        raise ApiError(
            401, "unauthorized", "登录状态无效，请重新登录后查看分享。"
        ) from None
    # 返回值兼容 (用户, 设备标识) 元组与直接用户两种形态
    if isinstance(result, tuple):
        return result[0]
    return result


async def view_share(
    # 数据库会话
    session: Any,
    # 分享链接中的令牌明文
    share_token: str,
    # Authorization 请求头，可为空（public 无需登录）
    authorization: str | None,
    # 当前 HTTP 请求对象，鉴权适配与取 IP 用
    request: Any,
    # 来源端
    platform: str | None,
    # 操作 IP
    ip: str | None,
) -> Any:
    """打开分享链接查看对话快照，按档位重新判权并记审计。

    入参：session 会话、share_token 链接令牌、
    authorization 授权头（可空）、request 请求、
    platform 来源端、ip 操作 IP。
    返回值：ShareViewOut，含标题、档位、快照消息与分享时间。
    异常：令牌不存在、已撤销或已过期统一 404；internal 且
    未登录或登录无效 401。public 带无效令牌不拦截查看，
    只影响审计操作人记录。
    """
    # 延迟导入查询工具、异常、分享模型与查看出参
    from sqlalchemy import select

    from app.core.errors import ApiError
    from app.modules.chat.models import ConversationShare
    from app.modules.chat.schemas import (
        ShareMessageOut,
        ShareSourceOut,
        ShareViewOut,
    )

    # 查看来源端默认网页端
    platform = _normalize_platform(platform, fallback="web")
    # 按令牌哈希查分享行，明文不落库不比对
    statement = select(ConversationShare).where(
        ConversationShare.token_hash == hash_share_token(share_token)
    )
    share = (await session.execute(statement)).scalar_one_or_none()
    # 令牌不存在统一 404，不记审计防刷日志
    if share is None:
        raise ApiError(404, "not_found", "分享不存在、已过期或已撤销。")
    # 当前时间与分享状态
    now = _now()
    status = share_status(share.revoked_at, share.expires_at, now)
    # 已撤销或已过期统一 404，并记被拒查看审计
    if status != "active":
        _audit(
            session, "anonymous", "chat.share_view_denied", platform,
            "conversation_share", share.id, ip,
            {"reason": status, "visibility": share.visibility},
        )
        await session.commit()
        raise ApiError(404, "not_found", "分享不存在、已过期或已撤销。")
    # 查看者用户，public 可为 None
    viewer = None
    if share.visibility == "internal":
        # 企业内部档必须登录，校验失败在此抛 401
        try:
            viewer = await _resolve_viewer(session, authorization, request)
        except ApiError:
            # 记被拒查看审计后原样上抛 401
            await session.rollback()
            _audit(
                session, "anonymous", "chat.share_view_denied", platform,
                "conversation_share", share.id, ip,
                {"reason": "login_required", "visibility": share.visibility},
            )
            await session.commit()
            raise
    elif authorization:
        # public 带了登录态则尽量识别查看者供审计，失败不拦截
        try:
            viewer = await _resolve_viewer(session, authorization, request)
        except Exception:
            viewer = None
    # 查看计数与最近查看时间更新
    share.view_count = (share.view_count or 0) + 1
    share.last_viewed_at = now
    share.updated_at = now
    # 记查看审计：登录记本人，匿名记 anonymous 并标明
    _audit(
        session,
        viewer.id if viewer is not None else "anonymous",
        "chat.share_view", platform,
        "conversation_share", share.id, ip,
        {
            "visibility": share.visibility,
            "anonymous": viewer is None,
            "viewCount": share.view_count,
        },
    )
    # 同事务提交计数与审计
    await session.commit()
    # 快照字典，坏数据回落空快照不报错
    snapshot = share.snapshot if isinstance(share.snapshot, dict) else {}
    # 快照消息转出参，出处逐条转出参
    message_outs = []
    for message in snapshot.get("messages") or []:
        # 本条出处出参列表
        source_outs = [
            ShareSourceOut(
                kind=source.get("kind")
                if source.get("kind") in ("document", "web") else "document",
                title=source.get("title") or "",
                documentId=source.get("documentId"),
                page=source.get("page"),
                url=source.get("url"),
                snippet=source.get("snippet"),
            )
            for source in message.get("sources") or []
        ]
        # 本条消息出参
        message_outs.append(
            ShareMessageOut(
                role=message.get("role")
                if message.get("role") in ("user", "assistant")
                else "assistant",
                content=message.get("content") or "",
                createdAt=message.get("createdAt") or "",
                sources=source_outs or None,
            )
        )
    # 组装查看出参
    return ShareViewOut(
        title=snapshot.get("title") or share.title_snapshot or "未命名对话",
        visibility=share.visibility,
        messages=message_outs,
        sharedAt=_iso_utc(share.created_at) or "",
        expiresAt=_iso_utc(share.expires_at),
    )


async def export_conversation(
    # 数据库会话
    session: Any,
    # 当前登录用户
    user: Any,
    # 被导出会话标识
    conversation_id: str,
    # 导出格式 markdown/pdf/docx
    export_format: str,
    # 来源端
    platform: str,
    # 操作 IP
    ip: str | None,
) -> tuple[bytes, str, str]:
    """导出本人对话为 Markdown、PDF 或 DOCX 并记审计。

    入参：session 会话、user 当前用户、conversation_id 会话标识、
    export_format 格式、platform 来源端、ip 操作 IP。
    返回值：(文件字节, 媒体类型, 下载文件名)。
    异常：格式不支持 400；非本人会话 404 重新判权。
    说明：导出的是导出时刻当前分支全量消息含出处，
    与分享快照同一组装口径；纯标准库生成不引新依赖。
    """
    # 延迟导入异常
    from app.core.errors import ApiError

    # 来源端归一化
    platform = _normalize_platform(platform)
    # 强制改密门禁
    _ensure_can_use_chat(user)
    # 格式先校验，未知格式明确 400 不静默回落
    if export_format not in EXPORT_FORMATS:
        raise ApiError(
            400, "bad_request",
            "导出格式只支持 markdown、pdf、docx。",
        )
    # 重新判权：只能导出本人会话
    conversation = await _owned_conversation(
        session, user, conversation_id, platform, ip
    )
    # 组装导出时刻消息快照
    messages = await _snapshot_messages(session, conversation_id)
    title = (conversation.title or "").strip() or "未命名对话"
    # 导出时间说明行，UTC 标注避免时区误读
    meta_line = f"导出时间：{_iso_utc(_now())}（UTC）"
    # 按格式渲染文件字节
    content = render_export(export_format, title, messages, meta_line)
    # 记导出审计：格式与条数，不记正文
    _audit(
        session, user.id, "chat.conversation_export", platform,
        "conversation", conversation_id, ip,
        {"format": export_format, "messageCount": len(messages)},
    )
    # 审计落库
    await session.commit()
    # 扩展名与媒体类型
    extension, media_type = EXPORT_FORMATS[export_format]
    # 返回字节、媒体类型与清洗后的下载文件名
    return content, media_type, safe_export_filename(title, extension)

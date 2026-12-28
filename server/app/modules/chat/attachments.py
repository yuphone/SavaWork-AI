"""聊天附件分类与文本提取（chat.attachments）。

文本、Markdown、代码和脚本提取文本后分析；图片经视觉
模型多模态分析；Office、PDF 上传后待 MinerU 解析（发送时
同步解析回填，只供本会话、不自动入库）；可执行文件隔离，
只作静态文本解读，绝不执行、绝不调用系统解释器。本模块
只读字节做分类与提取，不落库、不执行任何附件内容；
隔离判定同时复用知识库域业务层公开接口防改后缀。
"""

# mimetypes：按扩展名推断 MIME 类型
import mimetypes
# re：扩展名清洗与二进制可打印字符串提取
import re
# dataclasses.dataclass：附件分析结果结构
from dataclasses import dataclass
# pathlib.Path：文件名扩展名提取
from pathlib import Path

# 文本扩展名集合：提取后可分析
TEXT_EXTENSIONS = {
    "txt", "md", "markdown", "csv", "tsv", "log", "json", "xml",
    "yaml", "yml", "toml", "ini", "cfg", "conf", "env.example",
}
# 代码与脚本扩展名集合：静态文本分析，脚本绝不执行
CODE_EXTENSIONS = {
    "py", "js", "ts", "tsx", "jsx", "vue", "java", "c", "h", "cpp",
    "hpp", "cs", "go", "rs", "rb", "php", "swift", "kt", "scala",
    "sh", "bash", "zsh", "ps1", "bat", "cmd", "sql", "html", "css",
    "scss", "less",
}
# 图片扩展名集合：视觉模型可分析（bmp/ico/svg 除外见下）
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico"}
# Office 扩展名集合：发送时经 MinerU 解析
OFFICE_EXTENSIONS = {
    "doc", "docx", "ppt", "pptx", "xls", "xlsx", "odt", "odp", "ods",
}
# PDF 扩展名集合：发送时经 MinerU 解析
PDF_EXTENSIONS = {"pdf"}
# 二进制可执行扩展名集合：隔离且只静态解读
EXECUTABLE_EXTENSIONS = {
    "exe", "dll", "com", "scr", "msi", "jar", "war", "class", "apk",
    "ipa", "dmg", "pkg", "deb", "rpm", "appimage", "bin", "run",
    "elf", "so", "dylib", "sys", "drv", "ocx", "cpl",
}


@dataclass
class AttachmentAnalysis:
    """附件分类与提取结果，供业务层落库。"""

    # 附件类别：text/code/image/office/pdf/executable/other
    category: str
    # 解析状态：ready/not_parsed/failed
    parse_status: str
    # 分析方式：text/static_text/vision/mineru/none
    analysis_mode: str
    # 提取文本，无可分析文本时为空字符串
    extracted_text: str
    # 提取文本是否因超过上限截断
    truncated: bool
    # 解析失败或暂未解析原因代码，无时为空字符串
    parse_error_code: str
    # 可展示原因，无时为空字符串
    parse_error_message: str
    # 服务端识别 MIME 类型
    mime_type: str


def clean_filename(
    # 上传原始文件名，可为空
    original_name: str | None,
) -> str:
    """清洗上传文件名。

    入参：original_name 原始文件名。
    返回值：去路径段与首尾空格后的名称，超长截到 500 字；
    清洗后为空返回空字符串，由业务层抛 400。
    """
    # 统一路径分隔符后取末段，防客户端带路径
    name = (original_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    # 截到库表与展示上限
    return name[:500]


def file_extension(
    # 清洗后的文件名
    filename: str,
) -> str:
    """取小写扩展名不带点。

    入参：filename 文件名。返回值：扩展名或空字符串；
    只认字母数字后缀，原始文件名不进存储路径。
    """
    # 取最后一个点后的后缀并转小写
    suffix = Path(filename).suffix.lower().lstrip(".")
    # 合法扩展名原样返回
    if re.fullmatch(r"[a-z0-9]{1,10}", suffix):
        return suffix
    # 无合法扩展名
    return ""


def _is_binary_head(
    # 文件头采样字节
    head: bytes,
) -> bool:
    """判断文件头是否为二进制可执行形态。

    入参：head 文件头。返回值：PE/ELF/Mach-O/class 为 True。
    """
    # PE 可执行文件头
    if head.startswith(b"MZ"):
        return True
    # ELF 可执行文件头
    if head.startswith(b"\x7fELF"):
        return True
    # Mach-O 与 Java class 文件头
    return head[:4] in (
        b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
        b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    )


def decode_text(
    # 文件原始字节
    data: bytes,
) -> str | None:
    """把文本字节解码为字符串，失败返回 None。

    入参：data 原始字节。返回值：解码文本或 None。
    顺序：UTF-8（含 BOM）、GB18030；含大量 NUL 视为二进制。
    """
    # 空数据返回空文本
    if not data:
        return ""
    # NUL 占比过高视为二进制，不冒充文本
    if data.count(b"\x00") > max(4, len(data) // 100):
        return None
    # 依次尝试常见文本编码
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            # 严格解码，失败换下一种
            return data.decode(encoding)
        except UnicodeDecodeError:
            # 继续尝试下一种编码
            continue
    # 无法解码为文本
    return None


def extract_printable_strings(
    # 二进制文件原始字节
    data: bytes,
    # 最多提取字符数
    max_chars: int,
) -> str:
    """从二进制中静态提取可打印字符串，绝不执行。

    入参：data 原始字节、max_chars 字符上限。
    返回值：可打印片段逐行拼接文本，可能为空。
    """
    # 提取长度至少 4 的 ASCII 可打印片段
    fragments = re.findall(rb"[\x20-\x7e]{4,}", data)
    # 解码片段并逐行拼接
    text = "\n".join(
        fragment.decode("ascii", errors="ignore") for fragment in fragments
    )
    # 截到上限，截断标记由调用方按原长判断
    return text[:max_chars]


def analyze_attachment(
    # 清洗后的文件名
    filename: str,
    # 客户端上报 MIME 类型，可为空
    client_mime_type: str | None,
    # 文件原始字节，第一版单文件上限内全量读取提取
    data: bytes,
    # 提取文本最多保存字符数
    max_chars: int,
    # 知识库域隔离判定结果，防改后缀
    quarantined: bool,
) -> AttachmentAnalysis:
    """分类附件并提取第一版可分析文本。

    入参：filename 文件名、client_mime_type 客户端 MIME、
    data 原始字节、max_chars 提取上限、quarantined 隔离标记。
    返回值：AttachmentAnalysis。图片 ready+vision 待视觉
    分析；Office、PDF pending_parse+mineru 待发送时解析；
    可执行只 static_text；脚本归 code 且静态分析。
    """
    # 扩展名小写不带点
    extension = file_extension(filename)
    # MIME 优先按扩展名推断，客户端值只作兜底并截长
    mime_type = (
        mimetypes.guess_type(filename)[0]
        or (client_mime_type or "application/octet-stream")
    )[:200]
    # 文件头采样供二进制形态判定
    head = data[:8192]
    # 二进制可执行形态或可执行扩展名归 executable
    if extension in EXECUTABLE_EXTENSIONS or _is_binary_head(head):
        # 静态提取可打印字符串，不执行不调用解释器
        full_text = extract_printable_strings(data, max_chars + 1)
        # 是否超过提取上限
        truncated = len(full_text) > max_chars
        # 保存文本截到上限
        saved = full_text[:max_chars]
        return AttachmentAnalysis(
            category="executable",
            parse_status="ready" if saved else "failed",
            analysis_mode="static_text",
            extracted_text=saved,
            truncated=truncated,
            parse_error_code="" if saved else "STATIC_TEXT_EMPTY",
            parse_error_message=(
                "" if saved else "可执行文件已隔离，未提取到可静态解读文本，绝不执行。"
            ),
            mime_type=mime_type,
        )
    # 图片经视觉模型分析：常见位图 ready+vision，发送时以
    # 多模态消息送模型；svg 是文本标记走文本提取；bmp/ico
    # 视觉模型普遍不支持，明确暂未解析不假装看懂
    if extension in IMAGE_EXTENSIONS or mime_type.startswith("image/"):
        if extension in ("png", "jpg", "jpeg", "gif", "webp"):
            return AttachmentAnalysis(
                category="image", parse_status="ready",
                analysis_mode="vision", extracted_text="",
                truncated=False, parse_error_code="",
                parse_error_message="", mime_type=mime_type,
            )
        if extension == "svg":
            # SVG 文本解码后静态分析标记结构
            decoded_svg = decode_text(data)
            if decoded_svg is not None:
                return AttachmentAnalysis(
                    category="image", parse_status="ready",
                    analysis_mode="static_text",
                    extracted_text=decoded_svg[:max_chars],
                    truncated=len(decoded_svg) > max_chars,
                    parse_error_code="", parse_error_message="",
                    mime_type=mime_type,
                )
        return AttachmentAnalysis(
            category="image", parse_status="not_parsed",
            analysis_mode="none", extracted_text="", truncated=False,
            parse_error_code="IMAGE_FORMAT_UNSUPPORTED",
            parse_error_message="该图片格式暂不支持视觉分析，请转成 PNG/JPG/WebP 后重新上传。",
            mime_type=mime_type,
        )
    # Office 待 MinerU 解析：上传只登记，发送时同步解析
    # 回填 extracted_text，只供本会话、不自动入库
    if extension in OFFICE_EXTENSIONS:
        return AttachmentAnalysis(
            category="office", parse_status="pending_parse",
            analysis_mode="mineru", extracted_text="", truncated=False,
            parse_error_code="", parse_error_message="",
            mime_type=mime_type,
        )
    # PDF 待 MinerU 解析，同 Office 口径
    if extension in PDF_EXTENSIONS or mime_type == "application/pdf":
        return AttachmentAnalysis(
            category="pdf", parse_status="pending_parse",
            analysis_mode="mineru", extracted_text="", truncated=False,
            parse_error_code="", parse_error_message="",
            mime_type=mime_type,
        )
    # 文本与代码脚本提取文本；未知类型尝试文本解码
    if extension in TEXT_EXTENSIONS or extension in CODE_EXTENSIONS or not extension:
        # 解码原始字节
        decoded = decode_text(data)
        # 解码失败按其他类型暂未解析
        if decoded is None:
            return AttachmentAnalysis(
                category="other", parse_status="not_parsed",
                analysis_mode="none", extracted_text="", truncated=False,
                parse_error_code="BINARY_NOT_PARSED",
                parse_error_message="该附件不是可识别文本，暂未解析。",
                mime_type=mime_type,
            )
        # 类别：代码脚本归 code，其余文本归 text
        category = "code" if extension in CODE_EXTENSIONS else "text"
        # 是否超过提取上限
        truncated = len(decoded) > max_chars
        # 保存文本截到上限
        saved = decoded[:max_chars]
        return AttachmentAnalysis(
            category=category, parse_status="ready",
            analysis_mode="static_text" if quarantined else "text",
            extracted_text=saved, truncated=truncated,
            parse_error_code="", parse_error_message="",
            mime_type=mime_type,
        )
    # 其余未知类型明确暂未解析
    return AttachmentAnalysis(
        category="other", parse_status="not_parsed",
        analysis_mode="none", extracted_text="", truncated=False,
        parse_error_code="TYPE_NOT_PARSED",
        parse_error_message="该附件类型暂未解析。",
        mime_type=mime_type,
    )

# 纯文本原生解析模块：TXT 与 Markdown 不进 MinerU，适配层直接转 Markdown
# 原因：MinerU 4.5.4 不支持 .txt，报 Unsupported file type；纯文本本就不需要版面模型
# 知识库上传白名单含 TXT 与 Markdown，必须在适配层补齐，不能让员工文件解析失败
import io
import json
import zipfile
from dataclasses import dataclass


@dataclass
class TextParseOutcome:
    """纯文本解析结果，字段与 MinerU 结果对齐，页面与主服务统一处理。

    字段说明：
        markdown: 转出的 Markdown 全文。
        result_zip: 结果 ZIP 字节，含 markdown.md 与 structured_content.json。
        zip_entries: ZIP 内文件清单，名称与大小。
        encoding: 实际解码用的编码名。
    """

    # Markdown 全文
    markdown: str
    # 结果 ZIP 字节
    result_zip: bytes
    # ZIP 内文件清单
    zip_entries: list[dict[str, object]]
    # 实际解码编码
    encoding: str


def decode_text(data: bytes) -> tuple[str, str]:
    """解码纯文本字节。

    入参 data: 文件字节。
    出参: 二元组，第一项文本，第二项实际编码名。
    顺序：UTF-8 带 BOM、UTF-8、GB18030，国内企业文件常见 GBK 编码必须兜住。
    """
    # 依次尝试编码，严格模式，失败换下一个
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # 全部失败用 UTF-8 替换错误字符，保证不丢文件
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def parse_plain_text(file_name: str, data: bytes) -> TextParseOutcome:
    """把 TXT 或 Markdown 转成统一解析结果。

    入参 file_name: 原始文件名；data: 文件字节。
    出参: TextParseOutcome，Markdown 全文加结果 ZIP。
    说明：Markdown 原样保留；TXT 原样作为正文，不猜标题层级，结构化 JSON 只记来源与编码。
    """
    # 解码文本与实际编码
    text, encoding = decode_text(data)
    # Markdown 全文：原文即正文，统一换行符
    markdown = text.replace("\r\n", "\n").replace("\r", "\n")
    # 结构化内容：最小结构，标明原生文本来源，后续切片按段落处理
    structured = {
        "source_file": file_name,
        "parser": "savawork-text-native",
        "encoding": encoding,
        "blocks": [
            {"type": "text", "text": paragraph}
            for paragraph in markdown.split("\n\n")
            if paragraph.strip()
        ],
    }
    # 组结果 ZIP，与 MinerU default 输出同名文件，主服务一套代码处理
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("markdown.md", markdown)
        archive.writestr("structured_content.json", json.dumps(structured, ensure_ascii=False))
    # ZIP 字节与清单
    result_zip = buffer.getvalue()
    entries = [
        {"name": "markdown.md", "size": len(markdown.encode("utf-8"))},
        {"name": "structured_content.json", "size": len(json.dumps(structured, ensure_ascii=False).encode("utf-8"))},
    ]
    return TextParseOutcome(markdown=markdown, result_zip=result_zip, zip_entries=entries, encoding=encoding)

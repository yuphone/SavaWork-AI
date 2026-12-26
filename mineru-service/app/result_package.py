# 结果包模块：把 MinerU 结果 ZIP 或原生文本结果规范化成主服务认的结果包
# 包内固定文件名：markdown.md、structured_content.json、middle_json.json（有才带）、images/
# 清单逐项记 fileName/size/sha256 随回调与巡检返回，主服务下载后逐项校验
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from app.failures import ParseFailure

# 单个结果文件解压后大小上限，防膨胀包打满磁盘（图片再大也远小于此）
MAX_ENTRY_BYTES: int = 200 * 1024 * 1024
# 结果包文件总数上限，494 页大部头图片量级千张以内
MAX_ENTRY_COUNT: int = 10000


@dataclass
class ResultPackage:
    """规范化后的结果包。

    字段说明：
        zip_bytes: 结果包 ZIP 字节，落盘后供主服务短期地址下载。
        manifest: 清单列表，每项含 fileName、size、sha256。
        markdown: Markdown 全文，质检与元素计数用。
        page_count: 解析出页数，无分页格式为 0。
        element_count: 解析元素总数，与结构化内容计数口径一致。
    """

    # 结果包 ZIP 字节
    zip_bytes: bytes
    # 结果包清单
    manifest: list[dict[str, object]] = field(default_factory=list)
    # Markdown 全文
    markdown: str = ""
    # 页数
    page_count: int = 0
    # 元素总数
    element_count: int = 0


def _safe_entry_name(name: str) -> str | None:
    """清洗 ZIP 内路径，拒绝绝对路径与路径穿越。

    入参 name: ZIP 内原始路径。
    出参: 安全相对路径；不安全返回 None 跳过该条目。
    """
    pure = PurePosixPath(name.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        return None
    cleaned = "/".join(part for part in pure.parts if part not in {"", "."})
    return cleaned or None


def _normalize_name(name: str) -> str:
    """把 MinerU 输出文件名规范化到约定名。

    入参 name: 安全相对路径。
    出参: 规范化路径：主 Markdown 统一 markdown.md，结构化与中间 JSON 统一名，
    图片统一进 images/，其余文件保留原相对路径。
    """
    pure = PurePosixPath(name)
    lower_name = pure.name.lower()
    # 主 Markdown：任意 .md 且不在 images 下的，统一到根目录 markdown.md
    if lower_name.endswith(".md"):
        return "markdown.md"
    if "structured" in lower_name and lower_name.endswith(".json"):
        return "structured_content.json"
    if "middle" in lower_name and lower_name.endswith(".json"):
        return "middle_json.json"
    # 图片文件统一进 images/，只取文件名防深层目录散落
    if lower_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff", ".tif")):
        return f"images/{pure.name}"
    return name


def count_elements(structured: object, markdown: str) -> int:
    """统计解析元素总数。

    入参 structured: structured_content.json 解析后的对象，可能是列表或字典；
    markdown: Markdown 全文，结构化缺失时按段落兜底计数。
    出参: 元素总数。
    口径：列表取长度；字典优先 blocks/elements/content 列表长度，
    其次 pages 内元素求和；都没有按 Markdown 非空段落数。
    """
    if isinstance(structured, list):
        return len(structured)
    if isinstance(structured, dict):
        for key in ("blocks", "elements", "content"):
            value = structured.get(key)
            if isinstance(value, list) and value:
                return len(value)
        pages = structured.get("pages")
        if isinstance(pages, list) and pages:
            total = 0
            for page in pages:
                if isinstance(page, dict):
                    for key in ("blocks", "elements", "content"):
                        value = page.get(key)
                        if isinstance(value, list):
                            total += len(value)
                            break
                    else:
                        total += 1
                else:
                    total += 1
            return total
    # 兜底：Markdown 非空段落数，保证 elementCount 与包内内容大致对应
    return sum(1 for paragraph in markdown.split("\n\n") if paragraph.strip())


def extract_page_count(structured: object, fallback: int) -> int:
    """从结构化内容里提取页数，提取不到用预检页数兜底。

    入参 structured: structured_content.json 对象；fallback: 预检页数（PDF 页数/PPT 页数）。
    出参: 页数，无分页格式为 0。
    """
    # 元素列表里带 page_idx/page_no 时取最大值加一
    max_page = -1
    items: list[object] = []
    if isinstance(structured, list):
        items = structured
    elif isinstance(structured, dict):
        for key in ("blocks", "elements", "content"):
            value = structured.get(key)
            if isinstance(value, list):
                items = value
                break
        pages = structured.get("pages")
        if isinstance(pages, list) and pages:
            return len(pages)
    for item in items:
        if isinstance(item, dict):
            for key in ("page_idx", "page_no", "page"):
                value = item.get(key)
                if isinstance(value, int) and value > max_page:
                    max_page = value
    if max_page >= 0:
        # page_idx 从 0 起、page_no 从 1 起，统一加一后与预检页数取大防少报
        return max(max_page + 1, fallback) if fallback else max_page + 1
    return fallback


def build_result_package(
    source_zip: bytes,
    source_file_name: str,
    parser_name: str,
    fallback_page_count: int = 0,
) -> ResultPackage:
    """把 MinerU 或原生解析的结果 ZIP 规范化打包并生成清单。

    入参 source_zip: 原始结果 ZIP 字节；source_file_name: 原文件名，合成结构化内容时记来源；
    parser_name: 解析器标识（MinerU 版本或 savawork-text-native）；
    fallback_page_count: 预检页数，结构化内容提取不到页数时兜底。
    出参: ResultPackage，含规范化 ZIP、清单、Markdown、页数与元素数。
    异常：ZIP 损坏或没有 Markdown 抛 ParseFailure(UNKNOWN_INTERNAL)。
    说明：缺 structured_content.json 时按 Markdown 段落合成最小结构，
    主服务一套落元素代码处理，不因 MinerU 某档位少给文件而整单失败。
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(source_zip))
    except zipfile.BadZipFile as exc:
        raise ParseFailure("UNKNOWN_INTERNAL", "解析结果包不是合法 ZIP") from exc
    # 规范化后的文件表：路径到字节，同名后到覆盖先到（主 Markdown 以 markdown.md 优先单独处理）
    files: dict[str, bytes] = {}
    # 候选 Markdown：优先原名 markdown.md，其次任意 .md
    markdown_bytes: bytes | None = None
    markdown_fallback: bytes | None = None
    for info in archive.infolist():
        if info.is_dir():
            continue
        if len(files) >= MAX_ENTRY_COUNT:
            raise ParseFailure("RESOURCE_EXHAUSTED", "解析结果文件数过多，已中止打包")
        if info.file_size > MAX_ENTRY_BYTES:
            raise ParseFailure("RESOURCE_EXHAUSTED", f"解析结果单文件过大：{info.filename}")
        safe_name = _safe_entry_name(info.filename)
        if safe_name is None:
            continue
        data = archive.read(info)
        normalized = _normalize_name(safe_name)
        if normalized == "markdown.md":
            if PurePosixPath(safe_name).name.lower() == "markdown.md":
                markdown_bytes = data
            elif markdown_fallback is None:
                markdown_fallback = data
            continue
        files[normalized] = data
    chosen_markdown = markdown_bytes if markdown_bytes is not None else markdown_fallback
    if chosen_markdown is None:
        raise ParseFailure("UNKNOWN_INTERNAL", "解析结果缺少 Markdown 内容")
    files["markdown.md"] = chosen_markdown
    markdown = chosen_markdown.decode("utf-8", errors="replace")
    # 结构化内容：有就解析计数，没有就合成最小结构补进包里
    structured: object = None
    if "structured_content.json" in files:
        try:
            structured = json.loads(files["structured_content.json"].decode("utf-8", errors="replace"))
        except ValueError:
            structured = None
    if structured is None:
        structured = {
            "source_file": source_file_name,
            "parser": parser_name,
            "blocks": [
                {"type": "text", "text": paragraph}
                for paragraph in markdown.split("\n\n")
                if paragraph.strip()
            ],
        }
        files["structured_content.json"] = json.dumps(structured, ensure_ascii=False).encode("utf-8")
    # 组规范化 ZIP 并逐项算清单哈希，顺序固定 markdown 在前便于排查
    ordered_names = sorted(files, key=lambda name: (name != "markdown.md", name))
    buffer = io.BytesIO()
    manifest: list[dict[str, object]] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out_archive:
        for name in ordered_names:
            data = files[name]
            out_archive.writestr(name, data)
            manifest.append(
                {"fileName": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            )
    return ResultPackage(
        zip_bytes=buffer.getvalue(),
        manifest=manifest,
        markdown=markdown,
        page_count=extract_page_count(structured, fallback_page_count),
        element_count=count_elements(structured, markdown),
    )


def assess_quality(markdown: str, page_count: int) -> tuple[bool, str]:
    """解析后质量检查，判断是否需要升一档重解析。

    入参 markdown: 解析出的 Markdown 全文；page_count: 页数，无分页为 0。
    出参: 二元组，第一项是否合格，第二项不合格原因（合格为空字符串）。
    规则（确定性文本信号）：正文为空、乱码替换符比例过高、
    有页数时每页平均文字过少，都判不合格触发升档一次。
    """
    stripped = markdown.strip()
    if not stripped:
        return False, "解析结果正文为空"
    # 乱码比例：Unicode 替换符占全文比例，超过 2% 说明解码或 OCR 出了问题
    replacement_ratio = markdown.count("\ufffd") / max(len(markdown), 1)
    if replacement_ratio > 0.02:
        return False, f"解析结果乱码比例过高（{replacement_ratio:.1%}）"
    # 每页文字量：扫描件 OCR 与文字版都应有可观文字，平均每页不足 20 字大概率漏检
    if page_count > 0 and len(stripped) / page_count < 20:
        return False, f"每页平均文字过少（{len(stripped) / page_count:.0f} 字/页）"
    return True, ""

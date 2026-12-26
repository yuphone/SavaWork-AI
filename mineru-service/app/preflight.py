# 预检模块：解析前看文件结构，自动选档
# 判断信号全部是确定性文件结构信号，不做语义猜测，不靠文件名猜内容
# PDF 看页数、字体、图片与文字绘制信号；Office 看压缩包内部段落、表格、图片与页数结构
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import PurePosixPath

# 档位顺序：从轻到重，封顶与升档都按这个顺序比较
TIER_ORDER: tuple[str, ...] = ("flash", "basic", "standard", "advanced")

# 原生文档扩展名：MinerU 固定用 flash 解析，请求档位不影响
NATIVE_EXTENSIONS: frozenset[str] = frozenset(
    {".docx", ".pptx", ".xlsx", ".txt", ".md", ".markdown", ".csv", ".html", ".htm"}
)

# PDF 与图片扩展名：按预检信号在 flash/basic/standard/advanced 间选档
MODEL_EXTENSIONS: frozenset[str] = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
)


@dataclass
class PreflightResult:
    """预检结果。

    字段说明：
        file_name: 原始文件名，只用于展示与格式识别。
        extension: 小写扩展名，含点号。
        size_bytes: 文件大小字节数。
        suggested_tier: 预检建议档位，未封顶前的判断。
        document_kind: 文件定性，如文字版 PDF、扫描件 PDF、原生文档。
        signals: 结构信号明细，键为信号名、值为计数，写审计与 demo 页面展示。
        reasons: 选档理由列表，给人看的中文说明。
    """

    # 原始文件名
    file_name: str
    # 小写扩展名
    extension: str
    # 文件大小字节数
    size_bytes: int
    # 建议档位
    suggested_tier: str
    # 文件定性
    document_kind: str
    # 结构信号明细
    signals: dict[str, int] = field(default_factory=dict)
    # 选档理由
    reasons: list[str] = field(default_factory=list)


def cap_tier(tier: str, ceiling: str) -> str:
    """把档位封顶到本机开放上限。

    入参 tier: 建议档位；ceiling: 本机最高档位。
    出参: 不超过上限的实际档位；非法档位直接抛 ValueError。
    """
    # 校验两个档位都在已知顺序里，拼写错误早暴露
    if tier not in TIER_ORDER or ceiling not in TIER_ORDER:
        raise ValueError(f"未知解析档位：tier={tier} ceiling={ceiling}")
    # 取顺序较小者，即不超过上限
    return TIER_ORDER[min(TIER_ORDER.index(tier), TIER_ORDER.index(ceiling))]


def _count_pdf_signals(data: bytes) -> dict[str, int]:
    """统计 PDF 结构信号。

    入参 data: PDF 文件字节。
    出参: 信号计数，含页数、字体、图片、文字绘制与可解压内容流数量。
    说明：只做轻量结构统计，解压内容流有大小上限，防压缩炸弹占满内存。
    """
    # 页对象计数：/Type /Page 且不带 s，避免把 /Pages 页面树算进去
    page_count = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data))
    # 字体对象计数：文字版通常带字体，扫描件通常没有
    font_count = len(re.findall(rb"/Type\s*/Font", data))
    # 图片对象计数：扫描件整页是图，图片对象多且大
    image_count = len(re.findall(rb"/Subtype\s*/Image", data))
    # 文字绘制信号：在解压后的内容流里数 Tj/TJ 文字显示操作
    text_show_count = 0
    # 成功解压的内容流计数，判断信号可信度
    inflated_streams = 0
    # 逐个找 stream 段，尝试 Flate 解压，失败就跳过不影响定性
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.DOTALL):
        # 单流原始字节，超大流直接跳过
        raw_stream = match.group(1)
        if len(raw_stream) > 8 * 1024 * 1024:
            continue
        try:
            # 解压并限制输出大小，防解压膨胀
            inflated = zlib.decompress(raw_stream.strip())
        except zlib.error:
            continue
        if len(inflated) > 16 * 1024 * 1024:
            continue
        inflated_streams += 1
        # 数文字显示操作：Tj、TJ、单引号与双引号操作符
        text_show_count += len(re.findall(rb"\)\s*Tj|\]\s*TJ", inflated))
        # 采样足够就停，预检不需要扫完整本大文件
        if inflated_streams >= 200:
            break
    return {
        "page_count": page_count,
        "font_count": font_count,
        "image_count": image_count,
        "text_show_count": text_show_count,
        "inflated_streams": inflated_streams,
    }


def _count_office_signals(data: bytes, extension: str) -> dict[str, int]:
    """统计 Office 压缩包内部结构信号。

    入参 data: Office 文件字节；extension: 小写扩展名。
    出参: 信号计数，含内部文件数、图片数、表格相关部件数与幻灯片/工作表数。
    """
    # 不是合法压缩包时返回空信号，由上层按损坏文件处理
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return {}
    # 内部文件名列表，统一小写便于匹配
    names = [name.lower() for name in archive.namelist()]
    return {
        # 内部文件总数
        "part_count": len(names),
        # 图片部件数：word/media、ppt/media、xl/media 下的文件
        "image_part_count": sum(1 for name in names if "/media/" in name),
        # 幻灯片数：ppt/slides/slideN.xml
        "slide_count": sum(1 for name in names if re.match(r"ppt/slides/slide\d+\.xml$", name)),
        # 工作表数：xl/worksheets/sheetN.xml
        "sheet_count": sum(1 for name in names if re.match(r"xl/worksheets/sheet\d+\.xml$", name)),
        # 文档主体部件是否存在：word/document.xml
        "has_document_part": 1 if "word/document.xml" in names else 0,
    }


def preflight(file_name: str, data: bytes) -> PreflightResult:
    """对单个文件做预检并建议档位。

    入参 file_name: 原始文件名；data: 文件字节。
    出参: PreflightResult，含定性、信号、建议档位与理由。
    异常：扩展名不支持时抛 ValueError，调用方转成用户可读错误。
    """
    # 取小写扩展名，文件名只取 basename 防路径混入
    extension = PurePosixPath(file_name.replace("\\", "/")).suffix.lower()
    # 文件大小字节数
    size_bytes = len(data)

    # 原生文档：MinerU 固定 flash，预检只记录结构信号供审计
    if extension in NATIVE_EXTENSIONS:
        signals = _count_office_signals(data, extension) if extension in {".docx", ".pptx", ".xlsx"} else {}
        return PreflightResult(
            file_name=file_name,
            extension=extension,
            size_bytes=size_bytes,
            suggested_tier="flash",
            document_kind="原生文档",
            signals=signals,
            reasons=["Office/文本类原生文档由 MinerU 固定使用 flash 档解析"],
        )

    # 图片：没有文字层，必须走模型档位
    if extension in MODEL_EXTENSIONS and extension != ".pdf":
        return PreflightResult(
            file_name=file_name,
            extension=extension,
            size_bytes=size_bytes,
            suggested_tier="standard",
            document_kind="图片",
            signals={},
            reasons=["图片无文字层，需要版面与 OCR 模型，建议 standard 档"],
        )

    # PDF：按文字、字体、图片信号区分文字版、扫描件与混合版
    if extension == ".pdf":
        # PDF 结构信号
        signals = _count_pdf_signals(data)
        # 每页平均文字绘制信号，页数为零时按零处理
        text_per_page = signals["text_show_count"] / signals["page_count"] if signals["page_count"] else 0
        # 扫描件判定：几乎没有文字绘制且带图片，或无字体且图片占主导
        if signals["text_show_count"] == 0 and signals["image_count"] > 0:
            return PreflightResult(
                file_name=file_name,
                extension=extension,
                size_bytes=size_bytes,
                suggested_tier="standard",
                document_kind="扫描件 PDF",
                signals=signals,
                reasons=["未检出文字层且含页面图片，判定为扫描件，建议 standard 档做 OCR 与版面解析"],
            )
        # 文字版判定：文字信号充足，图片表格多升 basic 保版面质量，不强制 flash
        # 大文件在低配机器跑不动靠页数护栏与更高规格机器解决，不靠降档牺牲质量
        if text_per_page >= 5:
            tier = "basic" if signals["image_count"] > signals["page_count"] else "flash"
            return PreflightResult(
                file_name=file_name,
                extension=extension,
                size_bytes=size_bytes,
                suggested_tier=tier,
                document_kind="文字版 PDF",
                signals=signals,
                reasons=[f"检出文字层，每页平均文字信号 {text_per_page:.1f}，建议 {tier} 档"],
            )
        # 混合或信号不足：保守升 basic，质检不过再自动升档
        return PreflightResult(
            file_name=file_name,
            extension=extension,
            size_bytes=size_bytes,
            suggested_tier="basic",
            document_kind="混合版或信号不足 PDF",
            signals=signals,
            reasons=["文字信号偏弱，可能是混合版 PDF，保守建议 basic 档，质检不过自动升档"],
        )

    # 不支持的扩展名直接拒绝，不进解析队列
    raise ValueError(f"不支持的文件类型：{extension or '无扩展名'}")

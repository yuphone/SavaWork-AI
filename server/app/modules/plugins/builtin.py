"""内置 Skills 技能定义（plugins.builtin）。

拍板口径：首批一个真实 MCP 加周报技能验证。真实 MCP
由管理员按企业环境上架配置，本模块不冒充已连外部
服务；内置技能由 013 增量 SQL 种子上架市场：周报
生成（纯说明工作流）与 Excel 批量处理与图表（沙箱
脚本，批量改 Excel 并生成图表产物）。本模块是内置
技能内容的单一定义处，013 种子与本文一致，管理员
可在市场下架、删除或更新版本，删除后重跑 013 不
复活。技能说明是公司上架内容按指令对待，技能内
引用的外部资料与工具返回仍当数据。
"""

# 内置周报技能固定 ID，013 种子幂等依据
WEEKLY_REPORT_ID = "plg_builtin_weekly_report"
# 内置周报技能键
WEEKLY_REPORT_KEY = "weekly_report"
# 内置 Excel 技能固定 ID
EXCEL_CHART_ID = "plg_builtin_excel_chart"
# 内置 Excel 技能键
EXCEL_CHART_KEY = "excel_chart"

# 周报生成技能说明正文：适用场景、步骤与输出模板
WEEKLY_REPORT_CONTENT = """# 周报生成

## 适用场景
用户要写周报、周工作总结、本周进展汇报时使用。

## 执行步骤
1. 先确认周报周期与汇报对象；用户已说明的不重复追问，缺失时按本周与直属上级处理并在开头标明假设。
2. 汇总用户提供的工作内容；可结合企业资料与已启用 MCP 工具拉取的本人工作记录，拉不到时明示只按用户提供内容整理，不编造进展与数字。用户没有提供具体工作事项、工具也没有拉到记录时，禁止编造项目 A、项目 B 等示例进展冒充真实周报；先请用户补充本周完成、进行中与下周计划，或输出四部分待填写模板、每条标注【待确认】并明示缺什么。示例只能明确标注示例，不得写成用户已经完成。用户已在当前或最近消息中提供具体工作事项时，必须直接按四部分模板成文，缺失部分标注【待确认】，不得重复追问已经提供过的内容。
3. 按模板成文：本周完成、进行中与风险、下周计划、需要支持四部分，每条写清事项、结果与时间，不写空话。
4. 数字、日期、客户与项目名称只用来源中出现的，未确认的标注待确认，不推测补全。
5. 结尾给出可直接复制发送的完整周报正文，并提示用户核对后再发送；未经用户确认不调用发送类工具。

## 输出模板
【本周完成】逐条列事项与结果。
【进行中与风险】逐条列进度、卡点与预计完成时间。
【下周计划】逐条列计划事项与目标。
【需要支持】列需要协调的事项，无则写无。
"""

# Excel 批量处理脚本：读 inputs 第一个 xlsx，按入参
# 批量变换数值列、生成图表图片与修改后工作簿到 output。
EXCEL_CHART_SCRIPT = '''"""Excel 批量处理与图表脚本，沙箱内运行。

入参 input.json 约定：
- fileName 输入文件名，缺省取 inputs 目录第一个 xlsx；
- sheet 工作表名，缺省第一个工作表；
- transforms 批量变换列表，每项 column 列名、
  operation multiply/add、value 数值；
- categoryColumn 分类列名、valueColumn 数值列名；
- chartType 图表类型 bar/line/pie，缺省 bar；
- title 图表标题，outputName 输出工作簿名。
产物：修改后工作簿、chart.png 图表、summary.json 汇总。
"""

# json：入参与汇总读写
import json
# sys：脚本参数 argv[1] 入参文件、argv[2] 产物目录
import sys
# pathlib.Path：输入输出路径拼装
from pathlib import Path

# matplotlib 无头后端，沙箱环境已设 Agg 这里再固定
import matplotlib

matplotlib.use("Agg")
# pyplot：图表绘制
import matplotlib.pyplot as plt
# openpyxl：Excel 读写
from openpyxl import load_workbook

# 入参文件与产物目录
input_path = Path(sys.argv[1])
output_dir = Path(sys.argv[2])
# 读取入参
params = json.loads(input_path.read_text(encoding="utf-8"))
# 输入目录由沙箱注入
inputs_dir = Path(params.get("_inputsDir") or ".")
# 定位输入工作簿：指定文件名优先，否则第一个 xlsx
file_name = params.get("fileName")
if file_name:
    source = inputs_dir / Path(str(file_name)).name
else:
    candidates = sorted(inputs_dir.glob("*.xlsx"))
    if not candidates:
        raise SystemExit("inputs 目录没有 xlsx 文件，请先上传 Excel 附件")
    source = candidates[0]
# 打开工作簿（公式原样保留供批量变换与保存）
workbook = load_workbook(source)
# 缓存值工作簿：公式单元格的已计算值，无缓存时为 None
values_book = load_workbook(source, data_only=True)
# 定位工作表
sheet_name = params.get("sheet")
# 表名模糊匹配：模型常多写「表」字或少字，按去表后缀
# 与包含关系找真实工作表（2026-12-29 实测渠道汇总表）
if sheet_name and sheet_name not in workbook.sheetnames:
    wanted = str(sheet_name).removesuffix("表")
    for name in workbook.sheetnames:
        if name.removesuffix("表") == wanted or wanted in name or name in wanted:
            sheet_name = name
            break
# 标题含真实表名时以标题为准，模型常沿用上一轮表名
_title_for_sheet = str(params.get("title") or "")
for _name in workbook.sheetnames:
    if _name in _title_for_sheet:
        sheet_name = _name
        break
sheet = workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.active
# 表头行列名到列号映射
headers = {}
for cell in sheet[1]:
    if cell.value is not None:
        headers[str(cell.value).strip()] = cell.column
# 批量变换数值列
changed = 0
for transform in params.get("transforms") or []:
    column = headers.get(str(transform.get("column") or ""))
    if column is None:
        continue
    operation = transform.get("operation")
    value = float(transform.get("value") or 0)
    for row in range(2, sheet.max_row + 1):
        cell = sheet.cell(row=row, column=column)
        if isinstance(cell.value, (int, float)):
            if operation == "multiply":
                cell.value = cell.value * value
                changed += 1
            elif operation == "add":
                cell.value = cell.value + value
                changed += 1
# 保存修改后工作簿
output_name = Path(str(params.get("outputName") or "result.xlsx")).name
if not output_name.lower().endswith(".xlsx"):
    output_name = Path(output_name).stem + ".xlsx"
workbook.save(output_dir / output_name)
# 生成图表：分类列与数值列齐全才画
categories = []
values = []
second_values = []
category_column = headers.get(str(params.get("categoryColumn") or ""))
# 月度趋势标题自动用月份列作分类
if "月" in str(params.get("title") or "") and "月份" in headers:
    category_column = headers["月份"]
value_column = headers.get(str(params.get("valueColumn") or ""))
# 列名模糊匹配：成交金额 对 成交金额（元）
if value_column is None:
    _want = str(params.get("valueColumn") or "")
    for _h, _c in headers.items():
        if _want and (_want in _h or _h in _want):
            value_column = _c
            break
if category_column is None:
    _want = str(params.get("categoryColumn") or "")
    for _h, _c in headers.items():
        if _want and (_want in _h or _h in _want):
            category_column = _c
            break
# 公式求值：汇总表常用 SUMIF 且文件可能没有缓存值，
# 直接读会读到公式字符串出空图；支持 =SUMIF(条件区,条件,求和区)
import re as _re
from openpyxl.utils import column_index_from_string as _col_idx

def _cell_number(cell, values_sheet):
    # 数值直接返回
    if isinstance(cell.value, (int, float)):
        return float(cell.value)
    # 公式先取缓存值
    cached = values_sheet.cell(row=cell.row, column=cell.column).value
    if isinstance(cached, (int, float)):
        return float(cached)
    # 无缓存时求值 SUMIF：条件区与求和区同表或跨表
    if isinstance(cell.value, str) and cell.value.upper().startswith("=SUMIF("):
        match = _re.match(
            r"=SUMIF\((?:([^!]+)!)?\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+),"
            r"\$?([A-Z]+)\$?(\d+),"
            r"(?:([^!]+)!)?\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)\)",
            cell.value, _re.IGNORECASE,
        )
        if match:
            crit_sheet = workbook[match.group(1)] if match.group(1) else sheet
            sum_sheet = workbook[match.group(8)] if match.group(8) else sheet
            crit_col = _col_idx(match.group(2).upper())
            crit_value = sheet.cell(
                row=int(match.group(7)),
                column=_col_idx(match.group(6).upper()),
            ).value
            sum_col = _col_idx(match.group(9).upper())
            total = 0.0
            for r in range(int(match.group(3)), int(match.group(5)) + 1):
                if crit_sheet.cell(row=r, column=crit_col).value == crit_value:
                    v = sum_sheet.cell(row=r, column=sum_col).value
                    if isinstance(v, (int, float)):
                        total += float(v)
            return total
    # SUMPRODUCT 月份公式：=SUMPRODUCT((MONTH(表!$A$2:$A$217)=7)*表!$I$2:$I$217)
    if isinstance(cell.value, str) and "SUMPRODUCT" in cell.value.upper() and "MONTH" in cell.value.upper():
        match = _re.search(r"MONTH\(([^!]+)!\$?([A-Z]+)\$?(\d+):\$?[A-Z]+\$?(\d+)\)=(\d+)\)\*([^!]+)!\$?([A-Z]+)", cell.value, _re.IGNORECASE)
        if match:
            src = workbook[match.group(1)]
            date_col = _col_idx(match.group(2).upper())
            sum_col = _col_idx(match.group(7).upper())
            month = int(match.group(5))
            total = 0.0
            for r in range(int(match.group(3)), int(match.group(4)) + 1):
                d = src.cell(row=r, column=date_col).value
                m = getattr(d, "month", None)
                if m is None and isinstance(d, str) and len(d) >= 7:
                    try: m = int(d[5:7])
                    except Exception: m = None
                if m == month:
                    v = src.cell(row=r, column=sum_col).value
                    if isinstance(v, (int, float)): total += float(v)
            return total
    # IF 除法公式：=IF(B2=0,"",C2/B2)
    if isinstance(cell.value, str) and cell.value.upper().startswith("=IF("):
        match = _re.search(r"([A-Z]+)(\d+)/([A-Z]+)(\d+)", cell.value, _re.IGNORECASE)
        if match:
            num = _cell_number(sheet.cell(row=int(match.group(2)), column=_col_idx(match.group(1).upper())), values_sheet)
            den = _cell_number(sheet.cell(row=int(match.group(4)), column=_col_idx(match.group(3).upper())), values_sheet)
            if num is not None and den:
                return num / den
    return None

if category_column and value_column:
    values_sheet = values_book[sheet.title]
    for row in range(2, sheet.max_row + 1):
        category = sheet.cell(row=row, column=category_column).value
        value = _cell_number(
            sheet.cell(row=row, column=value_column), values_sheet
        )
        # 合计行不进图表，避免与分项重复
        if category is not None and str(category).strip() not in ("合计", "总计") and value is not None:
            categories.append(str(category))
            _second_col = headers.get(str(params.get("secondValueColumn") or ""))
            if _second_col is None and str(params.get("valueColumn") or "") in ("访客数",) and "转化率" in headers:
                _second_col = headers.get("转化率")
            if _second_col:
                _sv = _cell_number(sheet.cell(row=row, column=_second_col), values_book[sheet.title])
                second_values.append(_sv if _sv is not None else 0)
            values.append(value)
# 同名分类求和聚合：明细表逐行画会出几百根柱，
# 按分类汇总后才是对比图（2026-12-29 实测）
if categories:
    merged = {}
    for c, v in zip(categories, values):
        merged[c] = merged.get(c, 0.0) + v
    categories = list(merged.keys())
    values = list(merged.values())
# 按数值降序：用户常要求从高到低，饼图顺序不影响占比
# 图表类型：标题明说饼图/占比/折线/趋势/雷达时以标题为准，
# 模型 chartType 常填错（2026-12-29 实测饼图画成柱状）
_title_text = str(params.get("title") or "")
_chart_type = str(params.get("chartType") or "bar")
if "饼" in _title_text or "占比" in _title_text:
    _chart_type = "pie"
elif "折线" in _title_text or "趋势" in _title_text:
    _chart_type = "line"
elif "雷达" in _title_text:
    _chart_type = "radar"
elif "条形" in _title_text:
    _chart_type = "hbar"
if categories and _chart_type not in ("pie", "line"):
    paired = sorted(zip(categories, values), key=lambda x: -x[1])
    # 前五/Top5 截取
    import re as _re2
    _m = _re2.search(r"(?:前|Top\s*)(\d+|五|十)", _title_text, _re2.IGNORECASE)
    if _m:
        _n = {"五": 5, "十": 10}.get(_m.group(1), None)
        if _n is None:
            _n = int(_m.group(1))
        paired = paired[:_n]
        _chart_type = "hbar"
    categories = [x[0] for x in paired]
    values = [x[1] for x in paired]
chart_path = None
if categories and values:
    chart_type = _chart_type
    # 中文字体：直接指定系统字体文件，字体名匹配在
    # TTC 集合上不可靠（2026-12-29 实测方框）
    from matplotlib.font_manager import FontProperties
    _font = None
    for _candidate in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                       "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"):
        try:
            _font = FontProperties(fname=_candidate)
            break
        except Exception:
            continue
    # 带字号的中文字体：FontProperties 默认 10 号会覆盖
    # fontsize 参数，必须把字号写进字体对象本身
    def _fp(_size):
        # 入参 _size 字号，出参对应字号的中文字体对象
        if _font is None:
            return None
        from matplotlib.font_manager import FontProperties as _FP
        return _FP(fname=_font.get_file(), size=_size)
    # 视觉规格（2026-12-30 用户反馈图表太小看不清）：
    # 大画布 14x8 英寸、220 DPI，聊天区缩放后仍清晰；
    # 标题 22、轴名 16、刻度 14、数值标注 13 加粗，
    # 高对比配色、浅色网格、去上右边框。
    # 配色表：橙蓝绿红紫棕粉灰青黄，循环取用
    _colors = ["#E86A17", "#2563EB", "#16A34A", "#DC2626",
               "#7C3AED", "#92400E", "#DB2777", "#475569",
               "#0891B2", "#CA8A04"]
    # 数值格式化：千分位整数，小数保留两位去尾零
    def _fmt(_v):
        # 入参 _v 数值，出参带千分位的标注文本
        if abs(_v) >= 100 or float(_v).is_integer():
            return f"{_v:,.0f}"
        return f"{_v:,.2f}".rstrip("0").rstrip(".")
    # 轴名：优先用入参列名（中文），缺省中文兜底
    _x_label = str(params.get("categoryColumn") or "分类")
    _y_label = str(params.get("valueColumn") or "数值")
    _title = str(params.get("title") or "数据图表")
    # 全局字号：刻度与图例大字体
    plt.rcParams.update({"font.size": 14, "axes.titlesize": 22,
                         "axes.labelsize": 16, "xtick.labelsize": 14,
                         "ytick.labelsize": 14, "legend.fontsize": 14})
    # 饼图/雷达用近方形画布，其余宽幅
    _figsize = (12, 9) if chart_type in ("pie", "radar") else (14, 8)
    fig, ax = plt.subplots(figsize=_figsize)
    fig.patch.set_facecolor("white")
    if second_values and len(second_values) == len(values):
        # 双轴：柱状主指标 + 折线次指标，各带轴名与标注
        _bars = ax.bar(categories, values, color=_colors[0],
                       edgecolor="white", linewidth=1.2, label=_y_label)
        ax.bar_label(_bars, labels=[_fmt(v) for v in values],
                     fontsize=13, fontweight="bold", padding=4,
                     fontproperties=_fp(16))
        ax2 = ax.twinx()
        _second_label = str(params.get("secondValueColumn") or "次指标")
        ax2.plot(categories, second_values, color=_colors[1],
                 linewidth=3.5, marker="o", markersize=10,
                 markerfacecolor="white", markeredgewidth=2.5,
                 label=_second_label)
        for _x, _v in zip(categories, second_values):
            ax2.annotate(_fmt(_v), (_x, _v), textcoords="offset points",
                         xytext=(0, 10), ha="center", fontsize=13,
                         fontweight="bold", color=_colors[1],
                         fontproperties=_fp(16))
        ax.set_ylabel(_y_label, fontproperties=_fp(16))
        ax2.set_ylabel(_second_label, fontproperties=_fp(16))
        ax2.tick_params(labelsize=14)
        # 合并双轴图例放左上
        _h1, _l1 = ax.get_legend_handles_labels()
        _h2, _l2 = ax2.get_legend_handles_labels()
        ax.legend(_h1 + _h2, _l1 + _l2, loc="upper left",
                  prop=_fp(14), framealpha=0.95)
    elif chart_type == "line":
        # 折线：粗线大标记，每点标数值
        ax.plot(categories, values, color=_colors[0], linewidth=3.5,
                marker="o", markersize=11, markerfacecolor="white",
                markeredgewidth=3)
        ax.fill_between(range(len(values)), values, alpha=0.12,
                        color=_colors[0])
        for _x, _v in zip(categories, values):
            ax.annotate(_fmt(_v), (_x, _v), textcoords="offset points",
                        xytext=(0, 12), ha="center", fontsize=13,
                        fontweight="bold", fontproperties=_fp(16))
        ax.set_xlabel(_x_label, fontproperties=_fp(16))
        ax.set_ylabel(_y_label, fontproperties=_fp(16))
    elif chart_type in ("hbar", "horizontal_bar"):
        # 横条：每类一色，条端标数值，最大值在上
        _bars = ax.barh(categories, values,
                        color=[_colors[i % len(_colors)]
                               for i in range(len(values))],
                        edgecolor="white", linewidth=1.2)
        ax.bar_label(_bars, labels=[_fmt(v) for v in values],
                     fontsize=13, fontweight="bold", padding=6,
                     fontproperties=_fp(16))
        ax.invert_yaxis()
        ax.set_xlabel(_y_label, fontproperties=_fp(16))
        ax.set_ylabel(_x_label, fontproperties=_fp(16))
    elif chart_type == "pie":
        # 饼图：大字标签与百分比，白边分隔
        _wedges, _texts, _auto = ax.pie(
            values, labels=categories, autopct="%1.1f%%",
            startangle=90, counterclock=False,
            colors=[_colors[i % len(_colors)] for i in range(len(values))],
            wedgeprops={"edgecolor": "white", "linewidth": 2.5},
            textprops={"fontproperties": _fp(15)})
        for _t in _auto:
            _t.set_fontsize(15)
            _t.set_fontweight("bold")
            _t.set_color("white")
        ax.axis("equal")
    elif chart_type == "radar":
        # 雷达：关普通轴重建极坐标轴，粗线大字
        import math
        fig.delaxes(ax)
        ax = fig.add_subplot(111, polar=True)
        angles = [i * 2 * math.pi / len(categories)
                  for i in range(len(categories))]
        ax.plot(angles + angles[:1], values + values[:1],
                color=_colors[0], linewidth=3.5, marker="o",
                markersize=9)
        ax.fill(angles + angles[:1], values + values[:1],
                color=_colors[0], alpha=0.22)
        ax.set_xticks(angles)
        ax.set_xticklabels(categories, fontproperties=_fp(16), fontsize=15)
        ax.tick_params(labelsize=13)
        ax.grid(color="#94A3B8", alpha=0.45, linewidth=1)
    else:
        # 柱状：每类一色，柱顶标数值
        _bars = ax.bar(categories, values,
                       color=[_colors[i % len(_colors)]
                              for i in range(len(values))],
                       edgecolor="white", linewidth=1.2, width=0.68)
        ax.bar_label(_bars, labels=[_fmt(v) for v in values],
                     fontsize=13, fontweight="bold", padding=4,
                     fontproperties=_fp(16))
        ax.set_xlabel(_x_label, fontproperties=_fp(16))
        ax.set_ylabel(_y_label, fontproperties=_fp(16))
    # 标题：大字加粗
    ax.set_title(_title, fontproperties=_fp(16), fontsize=22,
                 fontweight="bold", pad=18)
    if chart_type not in ("pie", "radar"):
        # 网格：横向浅虚线辅助读数，置于数据之下
        ax.grid(axis="y" if chart_type not in ("hbar", "horizontal_bar")
                else "x", color="#94A3B8", alpha=0.35,
                linestyle="--", linewidth=1)
        ax.set_axisbelow(True)
        # 去上右边框，左下边框加深
        for _side in ("top", "right"):
            ax.spines[_side].set_visible(False)
        for _side in ("left", "bottom"):
            ax.spines[_side].set_color("#334155")
            ax.spines[_side].set_linewidth(1.4)
        # 纵轴刻度千分位，避免科学计数法小字
        from matplotlib.ticker import FuncFormatter
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, pos: f"{v:,.0f}"))
        # 分类刻度：中文大字，横条图不旋转
        if chart_type in ("hbar", "horizontal_bar"):
            ax.tick_params(axis="y", labelsize=14)
            for _label in ax.get_yticklabels():
                _label.set_fontproperties(_fp(14))
            for _label in ax.get_xticklabels():
                _label.set_fontproperties(_fp(14))
        else:
            plt.setp(ax.get_xticklabels(), rotation=25, ha="right",
                     fontproperties=_fp(16), fontsize=14)
            for _label in ax.get_yticklabels():
                _label.set_fontproperties(_fp(14))
        # 数值轴留白：标注不贴边
        if chart_type in ("hbar", "horizontal_bar"):
            ax.set_xlim(0, max(values) * 1.18 if max(values) > 0 else 1)
        elif min(values) >= 0:
            ax.set_ylim(0, max(values) * 1.18 if max(values) > 0 else 1)
    plt.tight_layout()
    chart_path = output_dir / "chart.png"
    # 高 DPI 保存：220，紧边距白底
    plt.savefig(chart_path, dpi=220, bbox_inches="tight",
                facecolor="white")
    plt.close()
# 汇总结果
summary = {
    "sourceFile": source.name,
    "sheet": sheet.title,
    "rows": sheet.max_row - 1,
    "changedCells": changed,
    "outputFile": output_name,
    "chartFile": chart_path.name if chart_path else None,
    "categories": categories,
    "values": values,
    "percents": [round(v / sum(values) * 100, 1) if values and sum(values) else 0 for v in values],
}
(output_dir / "summary.json").write_text(
    json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(summary, ensure_ascii=False))
'''

# Excel 技能说明正文
EXCEL_CHART_CONTENT = """# Excel 批量处理与图表

## 适用场景
用户要批量修改 Excel 数值、汇总表格数据或根据表格生成图表时使用。

## 执行步骤
1. 确认用户已上传 xlsx 附件；没有附件时请用户先上传，不假装已看到表格。
2. 从用户说明中确定工作表、分类列、数值列、批量变换（乘/加）与图表类型；不明确时先追问列名，不猜列。
3. 调用本技能脚本在沙箱执行：入参 fileName、sheet、transforms、categoryColumn、valueColumn、secondValueColumn、chartType、title、outputName。双轴组合图必须传 secondValueColumn（如转化率），title 必须含两个指标名。
4. 把脚本汇总与产物下载信息告诉用户：修改后工作簿、图表图片与 summary.json；数字只引用脚本实际输出，不自行估算。
5. 脚本失败时如实说明原因与需要补充的信息，不编造处理结果。
"""

# 内置技能清单：013 种子、015 周报正文增量与测试共用同一定义
BUILTIN_SKILLS = [
    {
        # 固定 ID 与内置键
        "id": WEEKLY_REPORT_ID,
        "builtinKey": WEEKLY_REPORT_KEY,
        # 展示名称与说明
        "name": "周报生成",
        "description": "按本周完成、风险、下周计划模板生成可直接发送的周报",
        # 技能说明与版本
        "skillContent": WEEKLY_REPORT_CONTENT,
        "skillVersion": "1.1.8",
        # 纯说明技能包：触发例句供语义触发
        "skillPackage": {
            "triggerExamples": [
                "帮我写一份本周周报",
                "把这周的工作整理成周工作总结",
                "Write my weekly report for this week",
            ],
        },
        # 推荐标记
        "recommended": True,
    },
    {
        # 固定 ID 与内置键
        "id": EXCEL_CHART_ID,
        "builtinKey": EXCEL_CHART_KEY,
        # 展示名称与说明
        "name": "Excel 批量处理与图表",
        "description": "沙箱批量修改 Excel 数值并生成图表图片与汇总",
        # 技能说明与版本
        "skillContent": EXCEL_CHART_CONTENT,
        "skillVersion": "1.1.9",
        # 带脚本技能包：入口脚本与文件清单
        "skillPackage": {
            "entryScript": "scripts/excel_chart.py",
            "aliases": ["Excel 图表技能", "Excel图表技能", "图表技能"],
            "files": {"scripts/excel_chart.py": EXCEL_CHART_SCRIPT},
            "allowNetwork": False,
            "triggerExamples": [
                "把这个 Excel 的金额列批量乘以汇率并画柱状图",
                "根据上传的表格生成图表",
                "Batch update this spreadsheet and make a chart",
            ],
            "inputSchema": {
                "type": "object",
                "properties": {
                    "fileName": {"type": "string"},
                    "sheet": {"type": "string"},
                    "categoryColumn": {"type": "string"},
                    "valueColumn": {"type": "string"},
                    "chartType": {
                        "type": "string",
                        "enum": ["bar", "line", "pie"],
                    },
                    "title": {"type": "string"},
                    "outputName": {"type": "string"},
                    "transforms": {"type": "array"},
                },
            },
        },
        # 推荐标记
        "recommended": True,
    },
]

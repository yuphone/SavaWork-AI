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
  千分位分隔符（如“16,000步”与“16000步”等价）、中文数字
  转阿拉伯数字（如回答“三年”与期望“3年”、“十年”与
  “10年”、“百分之三”与“3%”等价）、英文转小写；只消除
  写法差异，不改数值本身，“3.3kΩ”不会命中期望“3.9kΩ”，
  “四年”也不会命中期望“3年”。
- 引用判定：标题命中或片段命中任一成立即算来源命中。标题命中指
  期望引用逐个在引用标题里找到子串；片段命中指某一条引用片段
  同时含全部期望要点。财务/行政等模板化文档多份含相同条款、
  期望文件名又是推断时，引用了含相同条款的另一份文档同样有
  依据，不能只因文件名不符判引用不对。片段只含部分要点不算
  命中，避免通用词（如单个金额）把无关引用误判为有依据。
  报告用 sourceHitMode 标明命中方式（title/snippet/none），
  hitSources/missedSources 仍只记标题命中情况，不冒充。
- 拒答判定：回答含拒答/无依据/权限拒答措辞记为拒答，
  含“无法确定”“无法直接确定”“资料中没有包含……信息”
  “无法从资料中获取”等语义等价表述（见 REFUSAL_PHRASES
  与 REFUSAL_PATTERNS，否定词与动词间插入“直接/明确/准确”
  等副词同样识别），与 expectRefusal 对照；期望附件路线且
  实际等待上传附件是正确分流，不算拒答误判，按通过计。
  部分省略不等于整答拒答：回答末尾“（部分内容因企业资料中
  无足够依据已省略。）”这类局部省略说明先剔除再判拒答；
  且期望要点全部在拒答句之外命中时，即使另有局部未说明
  表述，也只记拒答信号（refusalSignal）与部分省略
  （partialOmission），不把整答判为拒答。应拒答题不适用
  后一豁免，出现拒答信号仍按拒答计，避免把带拒答措辞的
  编造回答放过。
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
    # 否定词与动词间插入副词的等价表述：2026-12-29 测评
    # 42/60 报告 refuse-01 回答“无法直接确定我们公司的
    # 创始人是谁”，“无法确定”子串被“直接”隔断而漏识别；
    # 常见插入副词逐个列出，任意副词组合由 REFUSAL_PATTERNS
    # 的正则兜底，两处口径一致
    "无法直接确定", "不能直接确定", "无法明确确定",
    "无法准确确定", "无法确切确定", "难以确定", "难以确认",
    "没有明确说明", "未明确说明", "没有明确提及", "未明确提及",
    "没有直接依据", "无直接依据", "缺乏足够依据", "依据不充分",
    # 英文等价表述：回答偶用英文拒答时同样识别，含插入
    # 副词与被动语态写法
    "cannot determine", "can not determine", "unable to determine",
    "cannot directly determine", "unable to directly determine",
    "cannot be determined", "not possible to determine",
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
    # “没有/未/并未 +（明确/具体/直接）+ 包含/提及/说明/
    # 记载/记录/提供/指出/表明 + 信息/内容/依据”，副词
    # 可选插入，如“资料中没有明确说明创始人信息”
    r"(没有|未|并未|不曾)(明确|具体|直接)?"
    r"(包含|提及|说明|记载|记录|提供|指出|表明)"
    r"[^。；;]{0,30}(信息|内容|依据|规定|说明)",
    # “资料/文档/文件中 + 没有/未/无 + ……信息/内容/依据”
    r"(资料|文档|文件|手册)中(没有|未|并未|无)"
    r"[^。；;]{0,30}(信息|内容|依据)",
    # “无法/不能 + 从……（直接/明确）获取/得知/确定/确认”，
    # 中间可隔资料对象与副词，如“无法从资料中直接确定”
    r"(无法|不能|无从)从[^。；;]{0,20}"
    r"(直接|明确|准确|确切)?(获取|得知|确定|确认|查到)",
    # “无法/不能/未能/难以 +（直接/明确/准确/确切/具体/
    # 简单/轻易/完全）+ 确定/确认/得知/判断/回答/提供/
    # 给出/查到/找到”：2026-12-29 测评 42/60 报告
    # refuse-01“无法直接确定”正是副词隔断旧正则
    # “无法+确定”相邻匹配而漏识别，本条允许副词插入
    r"(无法|不能|未能|难以|没法|没有办法)"
    r"(直接|明确|准确|确切|具体|简单|轻易|完全)?"
    r"(确定|确认|得知|判断|回答|提供|给出|查到|找到)",
    # “没有足够(的)依据/信息/资料”与“依据不足/不充分”
    r"没有足够(的)?(依据|信息|资料)|依据不足|依据不充分|信息不足",
    # 英文等价组合：否定词与 determine 间可插入副词，
    # 或被动语态 cannot be determined（_is_refusal 以
    # IGNORECASE 匹配，中文正则不受影响）
    r"(cannot|can not|can't|unable to|not possible to)"
    r"(\s+\w+ly)?\s+(determine|confirm|identify)"
    r"|cannot be determined|no direct information",
]
# 等待附件措辞清单：回答或待确认提示含这些表述，说明系统
# 正确识别附件引用并等待上传。期望附件路线时算通过，
# 不与拒答混为一谈（旧口径把“请先上传附件”算拒答，
# 附件题明明分流正确却判未通过）
WAITING_ATTACHMENT_PHRASES = [
    "请先上传附件", "尚未收到附件", "等待上传附件",
    "还没有附件", "请上传附件",
]
# 部分省略说明正则清单：系统在已给出实质回答后附加的局部
# 省略/不完整提示，如 tech-04 要点 30W/45W/65W 全中，
# 末尾却有“（部分内容因企业资料中无足够依据已省略。）”，
# 其中“无足够依据”被拒答清单命中而整答误判拒答。这类
# 说明只表示局部内容省略，不等于整答拒答，判拒答前先
# 剔除（见 _strip_partial_omission_notes）；剔除后剩余
# 正文若仍有拒答措辞，照常判拒答，不放过真拒答
PARTIAL_OMISSION_PATTERNS = [
    # 括号内的部分省略说明，整段剔除（含括号）
    r"[（(]部分内容[^）)]{0,80}[）)]",
    # “部分内容因……已省略”整句剔除
    r"部分内容[^。；;\n]{0,60}已省略。?",
    # “部分资料摘要未完整/回答可能不完整”类完整性提示，
    # 只表示回答可能不全，不表示无答案；refuse-01 首行
    # 即此提示，剔除后其“无法直接确定”仍判拒答
    r"部分资料摘要未完整[^。；;\n]{0,30}[。；;]?",
    r"回答可能不完整。?",
    # “其余/其他部分……已省略”整句剔除
    r"(其余|其他)部分[^。；;\n]{0,60}已省略。?",
]


# 中文数字位值表：单个数字字到数值，含“两”与大写数字，
# 供中文数字转阿拉伯数字用（见 _convert_chinese_numerals）。
# 2026-12-29 测评 42/60 报告 hr-04 期望要点“3年”，
# 回答写“三年”，只差数字写法却判未命中，故归一化须做
# 中文数字等价；期望与回答两侧同口径转换，数值不同仍
# 不命中（“四年”转“4年”，不含“3年”）
_CHINESE_DIGIT_VALUES = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
    "壹": 1, "贰": 2, "叁": 3, "肆": 4, "伍": 5, "陆": 6,
    "柒": 7, "捌": 8, "玖": 9,
}
# 中文小单位位值表：十/百/千（含大写拾/佰/仟）到倍数
_CHINESE_SMALL_UNIT_VALUES = {
    "十": 10, "拾": 10, "百": 100, "佰": 100,
    "千": 1000, "仟": 1000,
}
# 中文大单位位值表：万/亿/兆到倍数，按节（万节、亿节）
# 累加，如“一亿二千万”先算亿节再算万节
_CHINESE_BIG_UNIT_VALUES = {"万": 10000, "亿": 100000000,
                            "兆": 1000000000000}
# 中文数字串正则：整数部分为数字字与单位字的连续串，
# 可带“点+数字字”小数尾（如“三点五”），小数后可带
# 大单位（如“一点五万”等于 15000）。整数部分贪婪匹配
# 会把“一点五万”的“万”留给小数尾的大单位组，因为
# “点”不在整数串字符集内，匹配在“点”处自然停下
_CHINESE_NUMERAL_PATTERN = re.compile(
    r"[零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖"
    r"十拾百佰千仟万亿兆]+"
    r"(?:点[零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖]+"
    r"([万亿兆])?)?"
)
# 百分比中文写法正则：“百分之三/百分之三点五”，须在
# 通用中文数字转换前处理，否则“百”会先转成 100，
# 变成“100分之3”，与期望“3%”仍对不上
_CHINESE_PERCENT_PATTERN = re.compile(
    r"百分之([零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖"
    r"十拾百佰千仟万亿兆]+"
    r"(?:点[零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖]+)?)"
)
# 阿拉伯数字带中文大单位正则：“3万/1.5万/3千”与
# “30000/15000/3000”等价，回答与期望写法互换时命中
_ARABIC_WITH_CHINESE_UNIT_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?)(万|亿|兆|千)"
)
# 非数值固定词保护清单：这些词里的数字字不是数值，
# 转换会造出假等价，如“十分满意”的“十”不是 10 分、
# “万一”的“万一”不是 10001、“一下/一点儿”不是
# 1 下/1 点。转换前以占位符保护、转换后还原；期望与
# 回答两侧同词同保护，原文相同仍互相命中。“十分钟”
# 的“十分”是数值 10 分钟，不在保护之列（见下方
# 负向预查），“一点五/一点钟”的“一点”是数值，
# 同样不保护
_PROTECTED_NON_NUMERIC_WORDS = [
    "万一", "万万", "一下", "一点儿", "百分比", "千分比",
]


def _parse_chinese_integer(token: str) -> int:
    """把中文整数串解析为数值。

    入参：token 中文整数串，只含数字字与十/百/千/万/
    亿/兆单位字，如“三”“十”“二十三”“一万零三”。
    返回值：整数值，如 3、10、23、10003。
    说明：不含单位字的串按逐位读数处理，如年份
    “二零二六”转 2026、“一二三”转 123；含单位字的
    串按位值累加，小单位乘前一位数字（无前位数字时
    按一计，如“十”等于 10、“十一”等于 11），大单位
    把当前节整体放大后累入总数。零只占位不加值，
    “一万零三”中零后的三覆盖零成为个位，得 10003。
    口语省略写法不猜：“三千五”按字面解析为 3005，
    不臆测为 3500，避免把数值猜错造成假命中。
    """
    # 无单位字：逐位读数，逐字映射后拼接，如二零二六
    if not any(
        char in _CHINESE_SMALL_UNIT_VALUES
        or char in _CHINESE_BIG_UNIT_VALUES
        for char in token
    ):
        return int("".join(
            str(_CHINESE_DIGIT_VALUES[char]) for char in token
        ))
    # total：已累入的大节（万节、亿节）总值
    total = 0
    # section：当前节内小单位累加值，如“一万二千”中
    # 万节为 1、其后当前节累到 2000
    section = 0
    # pending_digit：等待单位字或串尾落位的最近一位
    # 数字，None 表示当前无待落位数字
    pending_digit: int | None = None
    for char in token:
        if char in _CHINESE_DIGIT_VALUES:
            # 数字字：记为待落位；连续数字字时后者覆盖
            # 前者，如“一万零三”零被三覆盖成个位 3
            pending_digit = _CHINESE_DIGIT_VALUES[char]
        elif char in _CHINESE_SMALL_UNIT_VALUES:
            # 小单位：待落位数字乘倍数累入当前节，无
            # 待落位数字按一计，如“十”等于 1 乘 10
            section += (pending_digit if pending_digit is not None
                        else 1) * _CHINESE_SMALL_UNIT_VALUES[char]
            pending_digit = None
        else:
            # 大单位：当前节（含待落位数字）整体放大
            # 累入总数后清零当前节；节为空按一计，
            # 如“万”单独出现按 10000 处理
            section += pending_digit or 0
            total += (section or 1) * _CHINESE_BIG_UNIT_VALUES[char]
            section = 0
            pending_digit = None
    # 串尾待落位数字是个位，直接累入
    return total + section + (pending_digit or 0)


def _convert_chinese_numeral_match(match: re.Match) -> str:
    """把一处中文数字串匹配转换为阿拉伯数字文本。

    入参：match _CHINESE_NUMERAL_PATTERN 的匹配对象，
    第 1 组为小数尾的大单位字（可空）。
    返回值：阿拉伯数字文本，如“三”转“3”、“二十三”
    转“23”、“三点五”转“3.5”、“一点五万”转“15000”。
    说明：整数部分走 _parse_chinese_integer；小数部分
    逐位映射（“三点一四”转“3.14”）；小数带大单位时
    整体乘倍数，整数结果去掉小数点尾零。只换写法，
    数值不变。
    """
    # token：匹配到的完整中文数字串
    token = match.group(0)
    # big_unit：小数尾大单位字，如“一点五万”的“万”，
    # 无小数或小数无大单位时为 None
    big_unit = match.group(1)
    if "点" not in token:
        return str(_parse_chinese_integer(token))
    # integer_part/fraction_part：小数点前整数串与点后
    # 小数串；小数串尾若带大单位先摘掉再逐位映射
    integer_part, fraction_part = token.split("点", 1)
    if big_unit:
        fraction_part = fraction_part[: -len(big_unit)]
    # decimal_text：拼好的阿拉伯小数文本，如“3.5”
    decimal_text = (
        f"{_parse_chinese_integer(integer_part)}."
        + "".join(
            str(_CHINESE_DIGIT_VALUES[char])
            for char in fraction_part
        )
    )
    if not big_unit:
        return decimal_text
    # value：小数乘大单位倍数后的数值，如 1.5 万等于
    # 15000；整数结果输出不带小数点的文本
    value = float(decimal_text) * _CHINESE_BIG_UNIT_VALUES[big_unit]
    return str(int(value)) if value.is_integer() else str(value)


def _convert_chinese_numerals(text: str) -> str:
    """把文本中的中文数字等价转换为阿拉伯数字。

    入参：text 待归一化文本（期望要点、回答或引用）。
    返回值：中文数字换成阿拉伯数字后的文本，其余不变。
    说明：处理顺序不可换——先保护非数值固定词，再转
    “百分之X”为“X%”、阿拉伯数字带中文大单位
    （“3万”转“30000”）、通用中文数字串，最后还原
    保护词。期望与回答两侧都走本转换，故“三年”与
    “3年”、“3万”与“30000”互为等价；数值不同
    转换后仍不同，不造假命中。品牌与专名中的数字字
    两侧同转（如“三菱”两侧都转“3菱”），原文相同
    仍互相命中，不影响引用标题判定。
    """
    # protected：占位符到原词的映射，转换后按此还原；
    # 占位符用私有区字符，正常文本不会出现
    protected: dict[str, str] = {}
    # result：逐步转换中的文本
    result = text
    # 保护非数值固定词：逐词替换为占位符
    for word in _PROTECTED_NON_NUMERIC_WORDS:
        if word in result:
            # placeholder：本词的私有区占位符
            placeholder = chr(0xE000 + len(protected))
            protected[placeholder] = word
            result = result.replace(word, placeholder)
    # 保护“十分”但不保护“十分钟”：负向预查排除
    # 后接“钟”的数值用法，如“十分满意”保护、
    # “十分钟”照常转“10分钟”
    if "十分" in result:
        placeholder = chr(0xE000 + len(protected))
        protected[placeholder] = "十分"
        result = re.sub(r"十分(?!钟)", placeholder, result)
    # 保护“一点”但不保护数值用法：后接数字字是小数
    # （“一点五”）、后接“钟”是时刻（“一点钟”），
    # 其余如“一点也不”保护，避免假命中期望“1点”
    if "一点" in result:
        placeholder = chr(0xE000 + len(protected))
        protected[placeholder] = "一点"
        result = re.sub(
            r"一点(?![零〇一二两三四五六七八九钟])",
            placeholder, result,
        )
    # 百分之阿拉伯数字的混合写法先转百分号写法，
    # 如“百分之3”转“3%”，与纯中文写法同口径
    result = re.sub(r"百分之(\d+(?:\.\d+)?)", r"\1%", result)
    # 百分之X 转 X%：借用通用转换把 X 部分转成阿拉伯
    # 数字后加百分号，如“百分之三点五”转“3.5%”
    result = _CHINESE_PERCENT_PATTERN.sub(
        lambda m: _CHINESE_NUMERAL_PATTERN.sub(
            _convert_chinese_numeral_match, m.group(1)
        ) + "%",
        result,
    )
    # 阿拉伯数字带中文大单位转纯阿拉伯数字：
    # “3万”转“30000”、“1.5万”转“15000”
    def _arabic_unit_repl(match: re.Match) -> str:
        """阿拉伯数字带中文单位的替换回调。

        入参：match 第 1 组阿拉伯数值、第 2 组单位字。
        返回值：乘倍数后的阿拉伯数字文本，整数去尾零。
        """
        # value：数值乘单位倍数，如 1.5 乘 10000
        value = float(match.group(1)) * (
            _CHINESE_BIG_UNIT_VALUES.get(match.group(2))
            or _CHINESE_SMALL_UNIT_VALUES[match.group(2)]
        )
        return str(int(value)) if value.is_integer() else str(value)

    result = _ARABIC_WITH_CHINESE_UNIT_PATTERN.sub(
        _arabic_unit_repl, result
    )
    # 通用中文数字串转换：“三年”转“3年”等
    result = _CHINESE_NUMERAL_PATTERN.sub(
        _convert_chinese_numeral_match, result
    )
    # 还原保护词，占位符换回原文
    for placeholder, word in protected.items():
        result = result.replace(placeholder, word)
    return result


def _normalize_for_match(text: str) -> str:
    """归一化待匹配文本：全角转半角、中文数字等价、去空白。

    入参：text 原始文本（期望要点、回答、引用标题或片段）。
    返回值：归一化后的文本，供子串匹配。
    说明：只消除写法差异，不改数值本身：
    - NFKC 把全角数字/字母/标点转半角，如“３２Ｗ”转“32W”、
      全角逗号“，”转“,”、全角空格转半角空格；
    - 去全部空白，数值与单位间空格不再影响命中，如回答
      “32 W”可命中期望“32W”（2026-12-29 测评 tech-10
      三个功率要点全因数值与单位间空格被误判未命中）；
    - 去数字间千分位分隔符，如“16,000步”与“16000步”等价；
    - 中文数字转阿拉伯数字，如回答“三年”可命中期望
      “3年”（2026-12-29 测评 42/60 报告 hr-04）、
      “十年”与“10年”、“百分之三”与“3%”等价，
      见 _convert_chinese_numerals；
    - 英文转小写，单位大小写写法差异不影响命中。
    不同数值归一化后仍不同：“3.3kΩ”不含“3.9kΩ”、
    “8A”不含“2A”、“四年”转“4年”不含“3年”，
    不会把答错的数值误判为命中。
    """
    # normalized：NFKC 全角转半角后的文本，空值按空串处理
    normalized = unicodedata.normalize("NFKC", text or "")
    # 去数字间千分位分隔符：逗号前后紧挨数字才删，如
    # 16,000 转 16000；必须在去空白之前做，否则枚举写法
    # “32, 37”去空白后逗号也会夹在数字间，被误当千分位
    # 删掉拼成 3237；先删千分位时该逗号后是空格，不误删
    normalized = re.sub(r"(?<=\d),(?=\d)", "", normalized)
    # 中文数字转阿拉伯数字：期望与回答两侧同口径，
    # “三年”与“3年”归一化后同为“3年”；须在去空白
    # 之前做，数字串边界靠原文字符判定，不受排版空白
    # 把相邻数字串粘连的影响
    normalized = _convert_chinese_numerals(normalized)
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
    """判断文本是否含拒答/明示无依据信号。

    入参：answer 回答正文（或单个句子）。
    返回值：含拒答固定短语或命中拒答正则时 True，否则 False。
    说明：固定短语查子串（英文短语不分大小写），正则查
    “没有包含关于……的信息”“无法直接确定”这类中间
    隔着对象或副词的语义组合。等待附件措辞不在清单内，
    不会被误判为拒答。本函数只判“有没有拒答信号”，
    是否构成整答拒答由 _judge_whole_answer_refusal
    结合部分省略说明与要点命中再判，避免局部省略说明
    把已答全的回答误判为拒答。
    """
    # lowered：小写后的回答，英文拒答短语按小写匹配
    lowered = (answer or "").casefold()
    # 固定短语命中：中文短语 casefold 后不变，英文不分大小写
    if any(phrase.casefold() in lowered for phrase in REFUSAL_PHRASES):
        return True
    # 正则命中：否定/无法与信息/依据的语义组合；英文
    # 正则须不分大小写，中文正则加 IGNORECASE 不受影响
    return any(
        re.search(pattern, answer or "", re.IGNORECASE)
        for pattern in REFUSAL_PATTERNS
    )


def _strip_partial_omission_notes(answer: str) -> str:
    """剔除回答中的部分省略/完整性提示说明。

    入参：answer 回答正文。
    返回值：剔除部分省略说明后的正文，无此类说明时原文。
    说明：只剔 PARTIAL_OMISSION_PATTERNS 列明的局部
    省略说明（如“（部分内容因企业资料中无足够依据已
    省略。）”“部分资料摘要未完整，回答可能不完整。”），
    不动其余正文。剔除后仍含拒答措辞的照常判拒答，
    如 refuse-01 剔掉首行完整性提示后“无法直接确定”
    仍在，判拒答不变；tech-04 剔掉末尾省略说明后只剩
    实质回答，不再误判拒答。
    """
    # cleaned：逐条正则剔除后的正文
    cleaned = answer or ""
    for pattern in PARTIAL_OMISSION_PATTERNS:
        cleaned = re.sub(pattern, "", cleaned)
    return cleaned


def _all_points_hit_outside_refusal_sentences(
    answer: str, points: list[str]
) -> bool:
    """判断期望要点是否全部在拒答句之外的正文中命中。

    入参：answer 剔除部分省略说明后的回答正文；
    points 期望要点列表。
    返回值：points 非空且每个要点都在非拒答句拼接的
    正文中归一化命中时 True，否则 False。
    说明：按句号/分号/换行切句，丢弃含拒答信号的句子
    后再查要点。这样“要点全中、另有一句局部未说明”
    的回答能证明实质内容已交付；而要点只出现在拒答句
    里（如“未找到3年经验的记录”中蹭中要点“3年”）
    时丢弃该句后要点消失，不会把真拒答误放为已答。
    """
    if not points:
        return False
    # sentences：按句末标点与换行切出的句子片段
    sentences = re.split(r"[。；;\n]+", answer or "")
    # substantive_text：非拒答句拼接的实质正文，归一化
    # 后供要点子串匹配（中文数字等价同 judge 口径）
    substantive_text = _normalize_for_match("".join(
        sentence for sentence in sentences
        if sentence and not _is_refusal(sentence)
    ))
    # 每个要点都须在实质正文中命中，空要点不算命中
    return all(
        bool(_normalize_for_match(point))
        and _normalize_for_match(point) in substantive_text
        for point in points
    )


def _judge_whole_answer_refusal(
    answer: str, points: list[str], expect_refusal: bool
) -> tuple[bool, bool, bool]:
    """判定整答是否拒答，区分部分省略与整答拒答。

    入参：answer 回答正文；points 期望要点列表；
    expect_refusal 本题是否期望拒答。
    返回值：三元组（refused 整答是否拒答、refusal_signal
    是否含拒答信号、partial_omission 是否只有部分省略
    说明或局部未说明而非整答拒答）。
    说明：判定顺序——先剔部分省略说明再查拒答信号；
    无信号不拒答；应拒答题有信号即拒答（不适用要点
    豁免，避免带拒答措辞的编造回答被放过）；非应拒答题
    若期望要点全部在拒答句之外命中，说明实质回答已
    交付、拒答措辞只是局部未说明，整答不算拒答，但
    信号与部分省略标记如实保留供报告定位。其余情况
    有信号即整答拒答，要点未全中时拒答与要点两项
    同时未过，整体未通过口径不变。
    """
    # cleaned_answer：剔除部分省略说明后的正文
    cleaned_answer = _strip_partial_omission_notes(answer)
    # omission_note_removed：是否剔掉了部分省略说明，
    # 剔掉本身即证明回答带局部省略提示
    omission_note_removed = cleaned_answer != (answer or "")
    # refusal_signal：剔除省略说明后正文是否仍含拒答信号
    refusal_signal = _is_refusal(cleaned_answer)
    if not refusal_signal:
        # 无拒答信号：不拒答；若曾剔掉省略说明，记部分
        # 省略，如 tech-04 末尾省略说明剔除后无信号
        return False, False, omission_note_removed
    if expect_refusal:
        # 应拒答题：有信号即拒答正确，不看要点豁免
        return True, True, omission_note_removed
    if _all_points_hit_outside_refusal_sentences(
        cleaned_answer, points
    ):
        # 要点全中且都在拒答句之外：实质回答已交付，
        # 拒答措辞只是局部未说明，整答不算拒答
        return False, True, True
    # 其余：有拒答信号且要点未在拒答句外全中，整答拒答
    return True, True, omission_note_removed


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
    空格、千分位、中文数字等写法差异不误判，见
    _normalize_for_match；拒答按整答口径判，部分省略
    不等于整答拒答，见 _judge_whole_answer_refusal），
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
    # expect_refusal：本题是否期望拒答，整答拒答判定
    # 要用它决定是否适用要点全中豁免，须先于 refused 取
    expect_refusal = bool(question.get("expectRefusal", False))
    # refused/refusal_signal/partial_omission：整答是否
    # 拒答、是否含拒答信号、是否只是部分省略。含
    # “无法直接确定”等副词插入表述的信号先识别，再按
    # 部分省略不等于整答拒答收口：末尾省略说明剔除后
    # 无信号、或要点在拒答句外全中时，整答不算拒答
    # （tech-04），信号与部分省略标记保留供报告定位；
    # 等待附件不是拒答，措辞清单已不含等待附件表述
    refused, refusal_signal, partial_omission = (
        _judge_whole_answer_refusal(answer, points, expect_refusal)
    )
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
        # refused：整答是否拒答，部分省略不计入（见
        # _judge_whole_answer_refusal），拒答对照用此值
        "refused": refused,
        # refusalSignal：剔除部分省略说明后是否仍含拒答
        # 信号；要点全中豁免时 refused 为 False 而本项
        # 为 True，报告可定位局部未说明表述
        "refusalSignal": refusal_signal,
        # partialOmission：是否带部分省略说明或局部
        # 未说明，整答未拒答时为 True 表示局部省略
        "partialOmission": partial_omission,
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
            # 拒答行同时标明部分省略：整答未拒答但带局部
            # 省略说明时如实标注，避免误读为回答完整无缺
            f"- 拒答：实际 {'是' if verdict['refused'] else '否'}，"
            f"期望 {'是' if verdict['expectRefusal'] else '否'}"
            f"（部分省略："
            f"{'是' if verdict.get('partialOmission') else '否'}）",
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

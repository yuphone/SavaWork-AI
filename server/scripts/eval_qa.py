"""随应AI批量问答测评脚本。

用途：一句句在桌面端测太慢时，用本脚本批量把题集发给主服务聊天接口，
逐题记录路由、回答、引用、耗时与自动判定，输出 Markdown + JSON 报告，
把报告文件发回即可定位误路由、误拒答、引用不对、要点缺失等问题。

运行位置：能连主服务的机器（腾讯云本机或 Mac 均可），只用 Python 标准库，
不装任何依赖。运行命令见 docs/serve/run-eval-qa.md。

环境变量（凭据只走环境变量，绝不写死在脚本或题集里）：
- SAVAWORK_BASE_URL：主服务接口基址，默认 http://127.0.0.1:8000/api/v1。
- SAVAWORK_EMAIL / SAVAWORK_PASSWORD：登录邮箱与密码，长测评推荐
  用它：access 令牌只有 30 分钟有效期，60 题通常跑 30 分钟以上，
  脚本靠 refresh 令牌提前刷新、401 自动重登续命，刷新失败还能
  用邮箱密码重新登录。
- SAVAWORK_ACCESS_TOKEN / SAVAWORK_REFRESH_TOKEN：已有双令牌，
  过期靠 refresh 刷新续命；只给 access 不给 refresh、也不给
  邮箱密码时，过期后无法自动重登，剩余题目会整批 401，
  失败原因会写进报告说明补哪组变量。
- SAVAWORK_MODEL_ID：指定对话模型标识；不设则自动取企业默认 chat 模型。

容错口径：
- 401 登录过期：自动重登（先刷新令牌、再邮箱密码登录）后
  重发原请求一次；发消息带 clientRequestId 幂等键，重发不重复。
- 连接错误、429 限流、502/503/504：退避 2/5/10 秒重试，
  429 带 Retry-After 时按服务端要求等待（封顶 60 秒）；
  刷新令牌请求连接失败绝不重发同一 refresh 令牌，
  防轮换重放触发服务端全吊销，改走密码重登。
- 每题失败原因写入报告 failureReason（汇总表、逐题详情与
  JSON 都有），并记本题重试次数与自动重登次数，
  路线为空、耗时为 0 时能直接看出是过期、限流还是连接问题。

排序、阶段报告与只测未通过：
- 默认先读报告目录（--out-dir，默认 eval/reports）最新
  一份报告（最终报告与阶段报告都算，同批次最终报告
  优先），上一轮未通过题排前面先测、不在上一轮报告中
  的题居中、已通过题排后面，同档保持题集原顺序；
  --no-failed-first 关掉、按题集原顺序测。损坏或题集
  不一致的历史报告跳过并说明原因，继续找更旧的可用
  报告。--limit 在排序后截取，先测问题题。
- 每测完 10 题写一份阶段报告（eval-时间戳-stage-0010
  .md/.json，与最终报告同结构），长测评中途就能看
  结果；Ctrl+C 中断时已测部分同样落盘阶段报告，
  下一轮默认按它排顺序。最终报告 eval-时间戳.md/.json。
- --failed-only 只测最新报告里未通过的题，修完问题
  快速复测不用全跑；没有历史报告时报错退出不猜名单，
  上一轮全部通过时提示无题可测且不写新报告。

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
  “10年”、“百分之三”与“3%”等价）、数字后计数单位“点”
  可省略（如回答“输入/输出64/64”与期望“64点”等价）、
  英文转小写；只消除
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
# 阶段报告间隔题数：每测完这么多题落盘一份阶段报告，
# 60 题长测评中途就能看结果，中断也不丢已测进度；
# 最后一题不写阶段报告，最终报告即完整结果
STAGE_REPORT_EVERY = 10
# 历史报告文件名正则：最终报告 eval-YYYYMMDD-HHMMSS.json，
# 阶段报告 eval-YYYYMMDD-HHMMSS-stage-已完成题数.json；
# 第一组是批次时间戳、第二组是阶段已完成题数（最终
# 报告无第二组），find_latest_report 靠它判新旧，
# 不符合命名的文件不算测评报告、直接忽略
_REPORT_FILENAME_PATTERN = re.compile(
    r"^eval-(\d{8}-\d{6})(?:-stage-(\d+))?\.json$"
)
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
    - 数字后计数单位“点”可省略，如回答“输入/输出
      64/64”可命中期望“64点”（2026-12-29 测评
      tech-03 回答写 64/64、未写“64点”字面被误判）；
      只删紧跟数字且后不接数字的“点”，小数写法
      “3点5”不删、不拼成 35；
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
    # 空格、换行与表格排版空白）并转小写；先去空白再删
    # “点”单位，“64 点”这类数值与单位间带空格的写法
    # 去空白后同为“64点”，一并归一化
    normalized = re.sub(r"\s+", "", normalized).casefold()
    # 删数字后计数单位“点”：期望“64点”与回答“64/64”
    # 中省略单位的 64 等价（tech-03 误判，见函数说明）。
    # 只删紧跟数字且后不接数字的“点”：小数口语写法
    # “3点5”后接数字不删，避免拼成 35 造假命中；
    # “一点也不”等非数值用法不紧跟阿拉伯数字，不受影响。
    # 期望与回答两侧同口径删，数值不同仍不命中，如
    # 回答“32/32”归一化后仍不含期望“64点”归一化的 64
    normalized = re.sub(r"(?<=\d)点(?!\d)", "", normalized)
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


# 连接类错误重试退避秒数：依次等待 2、5、10 秒后重试，
# 加首次尝试共最多尝试 4 次；主服务重启、网络抖动这类
# 瞬时故障等一等通常就恢复，不必整批测评作废
CONNECTION_RETRY_BACKOFF_SECONDS = (2.0, 5.0, 10.0)
# 可重试的 HTTP 状态码：429 限流、502/503/504 网关或
# 服务暂时不可用；其余 4xx 是请求本身的问题，重试无用，
# 500 多为服务端确定性错误，同样不重试以免掩盖问题
RETRYABLE_HTTP_STATUSES = frozenset({429, 502, 503, 504})
# 令牌提前刷新窗口秒数：access 令牌有效期 30 分钟
# （服务端 access_token_expire_minutes=30），到期前
# 2 分钟就主动刷新，避免一题问到一半令牌过期；
# 主动刷新失败还有 401 后自动重登兜底
TOKEN_REFRESH_AHEAD_SECONDS = 120.0
# 429 响应 Retry-After 等待上限秒数：服务端给的等待
# 再长也封顶，避免单题把整批测评拖住太久
RETRY_AFTER_MAX_SECONDS = 60.0


class ApiRequestError(RuntimeError):
    """接口请求失败：带状态码与失败原因，供报告如实记录。

    字段：
    - status：HTTP 状态码；连接类错误没有响应，记 None。
    - path：失败的接口路径，如 /conversations。
    - failure_reason：人话失败原因，如“登录已过期（401）
      且自动重登失败：……”，写入报告的 failureReason，
      让看报告的人不用猜路线为空、耗时为 0 是怎么回事。
    说明：继承 RuntimeError，旧代码按 RuntimeError 捕获
    的行为不变；异常消息保持“POST /conversations 返回
    401：……”原格式，历史报告口径一致。
    """

    def __init__(
        self,
        # message：异常消息，含方法、路径、状态码与响应摘要
        message: str,
        # status：HTTP 状态码，连接类错误为 None
        status: int | None = None,
        # path：失败的接口路径
        path: str = "",
        # failure_reason：人话失败原因，写入报告
        failure_reason: str = "",
    ) -> None:
        """初始化接口请求失败异常。

        入参：message 异常消息、status HTTP 状态码、
        path 接口路径、failure_reason 人话失败原因。
        返回值：无。
        """
        super().__init__(message)
        # status：HTTP 状态码，连接类错误为 None
        self.status = status
        # path：失败的接口路径
        self.path = path
        # failure_reason：人话失败原因，未给时用消息本身兜底，
        # 保证报告里 failureReason 永远有内容可看
        self.failure_reason = failure_reason or message


def _session_from_response(data: dict, source: str) -> dict:
    """从登录/刷新响应里提取双令牌会话。

    入参：data 登录或刷新接口的响应字典，
    source 来源说明（“登录”或“刷新令牌”），报错定位用。
    返回值：含 accessToken、refreshToken、expiresIn 的字典；
    refreshToken/expiresIn 缺失时分别记空字符串与 None。
    异常：响应没有 accessToken 时抛 ApiRequestError。
    说明：字段名兼容 accessToken 与 access_token 两种写法；
    令牌只进进程内存，不打印、不写报告。
    """
    # access：响应里的 access 令牌，两种字段名都认
    access = data.get("accessToken") or data.get("access_token") or ""
    if not access:
        raise ApiRequestError(
            f"{source}响应没有 accessToken，请检查账号状态",
            failure_reason=f"{source}失败：响应没有 accessToken",
        )
    # refresh：响应里的 refresh 令牌，轮换后必须存新值，
    # 旧 refresh 再用会被服务端判定泄露并全吊销
    refresh = data.get("refreshToken") or data.get("refresh_token") or ""
    # expires_in：access 有效秒数，服务端现为 1800（30 分钟），
    # 用来算提前刷新时刻；不是正数时记 None，只靠 401 兜底
    expires_in = data.get("expiresIn") or data.get("expires_in")
    if not isinstance(expires_in, (int, float)) or expires_in <= 0:
        expires_in = None
    return {
        "accessToken": access,
        "refreshToken": refresh,
        "expiresIn": expires_in,
    }


def _post_auth(
    # base_url：接口基址
    base_url: str,
    # path：鉴权接口路径，/auth/login 或 /auth/refresh
    path: str,
    # payload：请求体字典，含凭据，只进请求体不打印
    payload: dict,
    # source：来源说明（“登录”或“刷新令牌”），报错定位用
    source: str,
    # retry_connection：连接类错误是否退避重试；
    # 登录可重试，刷新绝不可重试（见下方说明）
    retry_connection: bool,
    # sleep：等待函数，默认 time.sleep，测试注入假等待
    sleep=time.sleep,
    # backoff：退避秒数序列，测试可注入短序列
    backoff: tuple = CONNECTION_RETRY_BACKOFF_SECONDS,
) -> dict:
    """发鉴权请求（登录/刷新）并返回双令牌会话。

    入参：base_url 接口基址、path 鉴权路径、payload 请求体、
    source 来源说明、retry_connection 连接错误是否重试、
    sleep 等待函数、backoff 退避秒数序列。
    返回值：_session_from_response 提取的会话字典。
    异常：HTTP 错误或连接错误重试耗尽抛 ApiRequestError，
    带人话失败原因。
    说明：刷新请求连接失败时绝不重发同一 refresh 令牌——
    请求可能已到达服务端并完成轮换，只是响应丢了，
    重发旧令牌会被服务端判定令牌泄露、吊销全部设备；
    此时应改走邮箱密码重新登录（见 ApiClient 重登逻辑）。
    登录请求没有轮换问题，连接错误与 502/503/504 可
    退避重试；429 登录锁定不重试，避免越锁越久。
    """
    # attempt：已失败的尝试次数，从 0 起，
    # 小于 len(backoff) 时还能再重试一次
    attempt = 0
    while True:
        # req：鉴权请求对象，凭据只进请求体
        req = request.Request(
            base_url.rstrip("/") + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Client-Platform": "desktop",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=30) as resp:
                # data：鉴权响应字典，含双令牌与有效秒数
                data = json.loads(resp.read().decode("utf-8"))
            return _session_from_response(data, source)
        except error.HTTPError as exc:
            # detail：错误响应摘要，截断防报告过长
            detail = exc.read().decode("utf-8", "replace")[:300]
            # 网关类瞬时错误且允许重试时退避再试；
            # 401/403/429 是凭据或锁定问题，重试无用直接报
            if (
                retry_connection
                and exc.code in (502, 503, 504)
                and attempt < len(backoff)
            ):
                sleep(backoff[attempt])
                attempt += 1
                continue
            raise ApiRequestError(
                f"{source}失败 {exc.code}：{detail}",
                status=exc.code,
                path=path,
                failure_reason=f"{source}失败（HTTP {exc.code}）：{detail}",
            ) from exc
        except (error.URLError, ConnectionError, TimeoutError) as exc:
            # 连接类错误：允许重试且还有次数时退避再试
            if retry_connection and attempt < len(backoff):
                sleep(backoff[attempt])
                attempt += 1
                continue
            # attempts_done：实际尝试总次数，失败原因里写明
            attempts_done = attempt + 1
            raise ApiRequestError(
                f"{source}连接失败（已尝试 {attempts_done} 次）：{exc}",
                path=path,
                failure_reason=(
                    f"{source}连接失败，已尝试 {attempts_done} 次"
                    f"仍无法连接主服务：{exc}"
                ),
            ) from exc


def login_with_password(
    # base_url：接口基址
    base_url: str,
    # email：登录邮箱，只从环境变量读
    email: str,
    # password：登录密码，只从环境变量读，不打印不写报告
    password: str,
    # sleep：等待函数，测试注入假等待
    sleep=time.sleep,
    # backoff：退避秒数序列
    backoff: tuple = CONNECTION_RETRY_BACKOFF_SECONDS,
) -> dict:
    """邮箱密码登录，返回双令牌会话。

    入参：base_url 接口基址、email 邮箱、password 密码、
    sleep 等待函数、backoff 退避秒数序列。
    返回值：含 accessToken、refreshToken、expiresIn 的字典。
    异常：登录失败抛 ApiRequestError。
    说明：deviceName 标记测评脚本，便于设备列表识别；
    连接错误退避重试（登录无轮换重放风险）。
    """
    return _post_auth(
        base_url,
        "/auth/login",
        {"email": email, "password": password, "deviceName": "测评脚本"},
        source="登录",
        retry_connection=True,
        sleep=sleep,
        backoff=backoff,
    )


def refresh_session(
    # base_url：接口基址
    base_url: str,
    # refresh_token：当前 refresh 令牌，轮换后即作废
    refresh_token: str,
    # sleep：等待函数，测试注入假等待
    sleep=time.sleep,
    # backoff：退避秒数序列（刷新不重试，实际用不到）
    backoff: tuple = CONNECTION_RETRY_BACKOFF_SECONDS,
) -> dict:
    """用 refresh 令牌换新双令牌会话。

    入参：base_url 接口基址、refresh_token 当前 refresh 令牌、
    sleep 等待函数、backoff 退避秒数序列。
    返回值：含新 accessToken、新 refreshToken、expiresIn 的字典。
    异常：刷新失败抛 ApiRequestError。
    说明：连接失败绝不重发同一 refresh 令牌（轮换重放会
    触发服务端全吊销），失败后由调用方改走密码重登。
    """
    return _post_auth(
        base_url,
        "/auth/refresh",
        {"refreshToken": refresh_token},
        source="刷新令牌",
        retry_connection=False,
        sleep=sleep,
        backoff=backoff,
    )


# 诊断字段名候选：服务端检索诊断在 SSE 事件或最终消息里
# 可能用的键名。2026-12-30 排查确认：检索层
# search_knowledge 返回 diagnostics，但聊天层从未把它
# 放进事件或消息（_emit_event 无此参数、StreamEventOut
# 与 MessageOut 无此字段），60 题报告 diagnostics 全
# 为 null 不是脚本漏读，而是服务端根本没下发。脚本仍
# 按全部候选名递归捕获，服务端补下发后无需再改脚本，
# 且无论诊断嵌在事件顶层、message、route 还是
# data/payload 里都能拿到
DIAGNOSTICS_KEYS = (
    "diagnostics",
    "knowledgeDiagnostics",
    "retrievalDiagnostics",
)


def _find_diagnostics(
    # node：待搜索的事件或其子结构（字典/列表/标量）
    node: object,
    # depth：当前递归深度，防异常嵌套无限递归
    depth: int = 0,
) -> tuple[dict | None, bool]:
    """递归查找事件里的检索诊断字典。

    入参：node 事件或子结构、depth 递归深度。
    返回值：(诊断字典或 None, 是否出现过诊断键名)。
    说明：键出现但值为 null/空字典时返回 (None, True)，
    与键根本没出现 (None, False) 区分，报告据此写明
    是服务端下发为空还是压根没下发；深度上限 6 层，
    覆盖事件/message/route/data 等合理嵌套即可。
    """
    # 超深或标量：无诊断可找
    if depth > 6 or not isinstance(node, (dict, list)):
        return None, False
    # 列表：逐项找，任一命中即返回，键出现标记合并
    if isinstance(node, list):
        # key_seen：列表任一项出现过诊断键名
        key_seen = False
        for item in node:
            # found/seen：单项查找结果
            found, seen = _find_diagnostics(item, depth + 1)
            key_seen = key_seen or seen
            if found:
                return found, True
        return None, key_seen
    # 字典：先看本层诊断键，非空字典直接命中
    # key_seen：本层或子层出现过诊断键名
    key_seen = any(key in node for key in DIAGNOSTICS_KEYS)
    for key in DIAGNOSTICS_KEYS:
        # value：本层该诊断键的值
        value = node.get(key)
        if isinstance(value, dict) and value:
            return value, True
    # 本层没有可用诊断：递归子结构（message/route 等）
    for value in node.values():
        # found/seen：子结构查找结果
        found, seen = _find_diagnostics(value, depth + 1)
        key_seen = key_seen or seen
        if found:
            return found, True
    return None, key_seen


def _record_event_diagnostics(
    # result：本题原始采集结果，原地更新诊断相关字段
    result: dict,
    # event：解析后的单条 SSE 事件字典
    event: dict,
) -> None:
    """记录单条 SSE 事件的诊断与事件形态证据。

    入参：result 本题采集结果、event 单条事件。
    返回值：无，结果写进 result。
    说明：除捕获 diagnostics 本体外，还累计 eventTypes
    （事件类型计数）与 eventKeys（事件顶层键名并集，
    message 子键加 message. 前缀），并维护
    diagnosticsStatus：captured 已捕获、sent_empty
    服务端发了诊断键但为空、not_sent_by_server 已收到
    事件但从未出现诊断键、no_events 还没收到事件。
    2026-12-30 报告全 null 时无从区分脚本漏读与服务
    端没发，今后凭这三项即可当场定性，不必再翻代码。
    """
    # event_types：事件类型计数，旧结果无此字段时新建
    event_types = result.setdefault("eventTypes", {})
    # event_type：本条事件类型，缺失记 unknown
    event_type = str(event.get("type") or "unknown")
    event_types[event_type] = event_types.get(event_type, 0) + 1
    # event_keys：已见键名集合，报告里存排序后列表
    event_keys = set(result.get("eventKeys") or [])
    event_keys.update(str(key) for key in event)
    # message：终态事件的最终消息，其子键一并记录，
    # 诊断若只放在消息里也能从键名清单看出来
    message = event.get("message")
    if isinstance(message, dict):
        event_keys.update(f"message.{key}" for key in message)
    result["eventKeys"] = sorted(event_keys)
    # found/key_seen：本条事件的诊断查找结果
    found, key_seen = _find_diagnostics(event)
    if found:
        result["diagnostics"] = found
        result["diagnosticsStatus"] = "captured"
    elif result.get("diagnostics"):
        # 已捕获过诊断，后续事件没带不回退状态
        result["diagnosticsStatus"] = "captured"
    elif key_seen or result.get("diagnosticsStatus") == "sent_empty":
        result["diagnosticsStatus"] = "sent_empty"
    else:
        result["diagnosticsStatus"] = "not_sent_by_server"



class ApiClient:
    """主服务接口客户端：登录、取默认模型、建会话、发消息、读 SSE。

    入参：base_url 接口基址、access_token 登录令牌，
    其余为自动重登与重试配置（见 __init__）。
    说明：所有请求带 X-Client-Platform: desktop 与 Bearer 令牌，
    与桌面端同一口径；令牌与密码只存进程内存，不打印、
    不写报告。access 令牌有效期只有 30 分钟，60 题测评
    通常跑 30 分钟以上，所以必须能自动续命：到期前主动
    刷新，请求撞上 401 时自动重登后重发原请求一次；
    连接错误与 429/502/503/504 退避重试。2026-12-29
    两轮测评都在第 51 题后（累计正好 1800 秒）因令牌
    过期整批 401，就是旧版只登录一次、不续命所致。
    """

    def __init__(
        self,
        # base_url：接口基址，如 http://127.0.0.1:8000/api/v1
        base_url: str,
        # access_token：当前 access 令牌，只进请求头
        access_token: str,
        # refresh_token：当前 refresh 令牌，可为空；
        # 有它时 401 先刷新换新双令牌，不必输密码
        refresh_token: str = "",
        # email：登录邮箱，可为空；refresh 不可用时
        # 用邮箱密码重新登录兜底
        email: str = "",
        # password：登录密码，可为空，只存内存不打印
        password: str = "",
        # expires_in：access 有效秒数，可为 None（环境变量
        # 直给令牌时不知道剩余有效期，只靠 401 兜底）
        expires_in: float | None = None,
        # sleep：等待函数，默认 time.sleep，测试注入假等待
        sleep=time.sleep,
        # backoff：连接错误退避秒数序列
        backoff: tuple = CONNECTION_RETRY_BACKOFF_SECONDS,
    ) -> None:
        """初始化客户端。

        入参：base_url 接口基址（去尾斜杠）、access_token
        登录令牌、refresh_token 刷新令牌、email/password
        重登兜底凭据、expires_in access 有效秒数、
        sleep 等待函数、backoff 退避秒数序列。
        返回值：无。
        """
        # base_url：接口基址，如 http://127.0.0.1:8000/api/v1
        self.base_url = base_url.rstrip("/")
        # access_token：登录令牌，只进请求头
        self.access_token = access_token
        # refresh_token：刷新令牌，轮换后存新值；
        # 刷新失败后清空，绝不重放旧令牌
        self.refresh_token = refresh_token
        # email/password：重登兜底凭据，只存内存
        self.email = email
        self.password = password
        # token_expires_at：access 到期时刻（monotonic 时钟），
        # 不知道有效期时为 None，不做主动刷新
        self.token_expires_at = (
            time.monotonic() + expires_in if expires_in else None
        )
        # sleep：等待函数，重试退避时调用
        self.sleep = sleep
        # backoff：退避秒数序列，总尝试次数为其长度加一
        self.backoff = tuple(backoff)
        # reauth_count：本进程已自动重登成功次数，报告定位用
        self.reauth_count = 0
        # retry_count：本进程已退避重试次数，报告定位用
        self.retry_count = 0
        # last_reauth_error：最近一次自动重登失败原因，
        # 401 且重登失败时拼进失败原因写报告
        self.last_reauth_error = ""
        # _proactive_attempted_for：已主动刷新过的到期时刻，
        # 同一令牌主动刷新失败后不反复试，避免登录锁定；
        # 令牌换新后到期时刻变化，自然重新允许主动刷新
        self._proactive_attempted_for: float | None = None

    def _headers(self) -> dict[str, str]:
        """组装请求头。

        入参：无。返回值：含令牌与来源端的请求头字典。
        说明：每次请求现组装，自动重登换了令牌后
        重发的请求自然带新令牌。
        """
        return {
            "Authorization": f"Bearer {self.access_token}",
            "X-Client-Platform": "desktop",
            "Content-Type": "application/json",
        }

    def _apply_session(self, session: dict) -> None:
        """把新会话的双令牌与到期时刻存进客户端。

        入参：session 登录/刷新返回的会话字典。
        返回值：无。
        说明：refresh 令牌轮换后必须存新值，旧值再用
        会被服务端判定泄露并全吊销；响应没带新 refresh
        时清空旧值，宁可改走密码重登也不重放。
        """
        # access_token：新 access 令牌
        self.access_token = session["accessToken"]
        # refresh_token：新 refresh 令牌，缺失记空字符串
        self.refresh_token = session.get("refreshToken") or ""
        # expires_in：新 access 有效秒数，可能为 None
        expires_in = session.get("expiresIn")
        # token_expires_at：新到期时刻，不知道有效期记 None
        self.token_expires_at = (
            time.monotonic() + expires_in if expires_in else None
        )

    def _reauthenticate(self) -> bool:
        """自动重登：先刷新令牌，刷新不可用再邮箱密码登录。

        入参：无。返回值：True 重登成功、令牌已换新；
        False 没有可用凭据或重登失败，原因记在
        last_reauth_error。
        说明：刷新请求只发一次，失败（无论 401 还是连接
        错误）都清空 refresh 令牌绝不重放——连接错误时
        请求可能已在服务端完成轮换，重放旧令牌会触发
        全吊销。密码登录可退避重试连接错误。两者都不可用
        时如实记录原因，报告里写明该补什么环境变量。
        """
        # errors：各重登方式的失败原因，汇总后记一处
        errors: list[str] = []
        if self.refresh_token:
            # current_refresh：本次要用的 refresh 令牌，
            # 先取走并清空，无论成败都不再重放它
            current_refresh = self.refresh_token
            self.refresh_token = ""
            try:
                # session：刷新换来的新双令牌会话
                session = refresh_session(
                    self.base_url, current_refresh,
                    sleep=self.sleep, backoff=self.backoff,
                )
            except ApiRequestError as exc:
                errors.append(exc.failure_reason)
            else:
                self._apply_session(session)
                self.reauth_count += 1
                self.last_reauth_error = ""
                return True
        if self.email and self.password:
            try:
                # session：密码重新登录得到的新会话
                session = login_with_password(
                    self.base_url, self.email, self.password,
                    sleep=self.sleep, backoff=self.backoff,
                )
            except ApiRequestError as exc:
                errors.append(exc.failure_reason)
            else:
                self._apply_session(session)
                self.reauth_count += 1
                self.last_reauth_error = ""
                return True
        if not errors:
            # 没有任何重登凭据：只给了 access 令牌且已过期，
            # 明确告诉使用者补哪组环境变量才能自动重登
            errors.append(
                "未提供 SAVAWORK_REFRESH_TOKEN，"
                "也未提供 SAVAWORK_EMAIL 与 SAVAWORK_PASSWORD，"
                "无法自动重登"
            )
        self.last_reauth_error = "；".join(errors)
        return False

    def _ensure_token_fresh(self) -> None:
        """到期前主动刷新令牌，避免问到一半过期。

        入参：无。返回值：无。
        说明：知道到期时刻且距到期不足
        TOKEN_REFRESH_AHEAD_SECONDS 时主动重登一次；
        同一令牌只主动试一次，失败不拦当前请求——
        令牌可能还没真过期，请求撞上 401 时还有
        自动重登兜底，失败原因也会写进报告。
        """
        if self.token_expires_at is None:
            return
        if time.monotonic() < self.token_expires_at - TOKEN_REFRESH_AHEAD_SECONDS:
            return
        if self._proactive_attempted_for == self.token_expires_at:
            return
        # 先记下已试过的到期时刻，防止失败后每题都重试登录
        self._proactive_attempted_for = self.token_expires_at
        self._reauthenticate()

    def _retry_wait_seconds(
        self,
        # exc：HTTP 错误异常，429 时读 Retry-After 头
        exc: error.HTTPError,
        # attempt：已失败的尝试次数，选退避档位用
        attempt: int,
    ) -> float:
        """算本次重试等待秒数：优先听服务端的 Retry-After。

        入参：exc HTTP 错误异常、attempt 已失败尝试次数。
        返回值：等待秒数，封顶 RETRY_AFTER_MAX_SECONDS。
        说明：429 带 Retry-After 时按服务端要求等；
        没带或不是数字时用退避序列对应档位。
        """
        # retry_after：服务端要求的等待秒数原文
        retry_after = ""
        if exc.headers is not None:
            retry_after = exc.headers.get("Retry-After", "") or ""
        try:
            # wait：解析出的等待秒数，封顶防拖住整批
            wait = float(retry_after)
        except (TypeError, ValueError):
            wait = self.backoff[attempt]
        return min(max(wait, 0.0), RETRY_AFTER_MAX_SECONDS)

    def _request_json(
        self,
        # method：HTTP 方法，GET 或 POST
        method: str,
        # path：接口路径，如 /conversations
        path: str,
        # payload：请求体字典，GET 时为 None；
        # 重试与重登重发时原样重发，含 clientRequestId
        # 幂等键，发消息重试不会重复创建回答
        payload: dict | None,
        # timeout：单次请求等待上限秒数
        timeout: float = 60,
    ) -> dict:
        """发 JSON 请求：401 自动重登、连接错误退避重试。

        入参：method HTTP 方法、path 接口路径、
        payload 请求体字典（GET 为 None）、timeout 超时秒数。
        返回值：响应 JSON 字典。
        异常：重试与重登都救不回来时抛 ApiRequestError，
        带状态码与人话失败原因供报告记录。
        说明：401 只自动重登一次后重发原请求，再 401
        说明新令牌也无效，如实报错不死循环；连接错误与
        429/502/503/504 按退避序列重试，总尝试次数为
        退避档位加一。重发 payload 不变，发消息的
        clientRequestId 幂等键保证不重复创建。
        """
        self._ensure_token_fresh()
        # attempt：已失败的连接/限流尝试次数
        attempt = 0
        # reauthed：本请求是否已自动重登过，只重登一次
        reauthed = False
        while True:
            # req：urllib 请求对象，每次尝试现组装，
            # 保证带的是最新令牌
            req = request.Request(
                self.base_url + path,
                data=(
                    json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    if payload is not None else None
                ),
                headers=self._headers(),
                method=method,
            )
            try:
                with request.urlopen(req, timeout=timeout) as resp:
                    # body：响应正文文本
                    body = resp.read().decode("utf-8")
                return json.loads(body) if body else {}
            except error.HTTPError as exc:
                # detail：错误响应摘要，截断防报告过长
                detail = exc.read().decode("utf-8", "replace")[:500]
                if exc.code == 401 and not reauthed:
                    # 令牌过期：自动重登一次后重发原请求
                    reauthed = True
                    if self._reauthenticate():
                        continue
                    raise ApiRequestError(
                        f"{method} {path} 返回 401：{detail}",
                        status=401,
                        path=path,
                        failure_reason=(
                            "登录已过期（401）且自动重登失败："
                            f"{self.last_reauth_error}"
                        ),
                    ) from exc
                if exc.code in RETRYABLE_HTTP_STATUSES and attempt < len(self.backoff):
                    # 限流或网关瞬时错误：退避后重试
                    self.sleep(self._retry_wait_seconds(exc, attempt))
                    self.retry_count += 1
                    attempt += 1
                    continue
                # reason：按状态码分类的人话失败原因
                if exc.code == 401:
                    reason = (
                        "自动重登后仍返回 401，新令牌仍无效："
                        f"{detail}"
                    )
                elif exc.code == 429:
                    reason = (
                        f"接口限流（429），退避重试 {attempt} 次"
                        f"后仍被限流：{detail}"
                    )
                elif exc.code >= 500:
                    reason = f"服务端错误（HTTP {exc.code}）：{detail}"
                else:
                    reason = f"接口返回 HTTP {exc.code}：{detail}"
                raise ApiRequestError(
                    f"{method} {path} 返回 {exc.code}：{detail}",
                    status=exc.code,
                    path=path,
                    failure_reason=reason,
                ) from exc
            except (error.URLError, ConnectionError, TimeoutError) as exc:
                if attempt < len(self.backoff):
                    # 连接类错误：退避后重试同一请求
                    self.sleep(self.backoff[attempt])
                    self.retry_count += 1
                    attempt += 1
                    continue
                # attempts_done：实际尝试总次数
                attempts_done = attempt + 1
                raise ApiRequestError(
                    f"{method} {path} 连接失败"
                    f"（已尝试 {attempts_done} 次）：{exc}",
                    path=path,
                    failure_reason=(
                        f"连接主服务失败，退避重试后共尝试 "
                        f"{attempts_done} 次仍不通：{exc}"
                    ),
                ) from exc
            except json.JSONDecodeError as exc:
                raise ApiRequestError(
                    f"{method} {path} 响应不是合法 JSON：{exc}",
                    path=path,
                    failure_reason=f"接口响应不是合法 JSON：{exc}",
                ) from exc

    def post_json(self, path: str, payload: dict) -> dict:
        """POST JSON 并解析 JSON 响应。

        入参：path 接口路径、payload 请求体字典。
        返回值：响应 JSON 字典。
        异常：失败抛 ApiRequestError，带失败原因供报告记录；
        401 自动重登、连接错误退避重试见 _request_json。
        """
        return self._request_json("POST", path, payload)

    def get_json(self, path: str) -> dict:
        """GET 并解析 JSON 响应。

        入参：path 接口路径。返回值：响应 JSON 字典。
        异常：失败抛 ApiRequestError，带失败原因供报告记录。
        """
        return self._request_json("GET", path, None)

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

    def _stream_answer(
        self,
        # message_id：回答消息标识，订阅 SSE 以此定位
        message_id: str,
        # timeout：单题 SSE 等待上限秒数
        timeout: float,
        # result：本体的原始采集结果，边读边填
        result: dict,
    ) -> None:
        """订阅 SSE 读回答到完成，断线退避重连、401 自动重登。

        入参：message_id 回答消息标识、timeout 等待上限秒数、
        result 原始采集结果字典（原地填充）。
        返回值：无，结果写进 result。
        异常：重连与重登都救不回来时抛 ApiRequestError，
        由 ask 把失败原因写进 result 不丢已建会话信息。
        说明：SSE 事件按 StreamEventOut 解析，
        completed/error 的 message 为最终形态，delta 拼接
        兜底，sources/route/confirmation 逐事件更新。
        断线重连时清空已拼回答等服务端重放快照，避免
        delta 重复拼接；总等待不超过 timeout 加退避时间。
        """
        # path：SSE 订阅路径，报错定位用
        path = f"/messages/{message_id}/stream"
        # deadline：SSE 等待截止时刻，超时记错误不无限等；
        # 退避等待不计入，断线重试后顺延对应秒数
        deadline = time.monotonic() + timeout
        # attempt：已失败的连接尝试次数
        attempt = 0
        # reauthed：本订阅是否已自动重登过，只重登一次
        reauthed = False
        while True:
            # req：SSE 订阅请求，每次重连现组装带最新令牌
            req = request.Request(
                self.base_url + path,
                headers=self._headers(),
            )
            # data_buffer：同一 SSE 帧的多行 data: 累积，
            # 服务端若把 JSON 拆多行下发，拼齐再解析；
            # 单行 JSON 解析即成功，行为与旧版一致
            data_buffer: list[str] = []
            try:
                with request.urlopen(req, timeout=timeout + 30) as resp:
                    for raw_line in resp:
                        if time.monotonic() > deadline:
                            result["error"] = (
                                f"SSE 等待超过 {timeout:.0f} 秒未完成"
                            )
                            result["failureReason"] = (
                                f"回答生成超时：SSE 等待超过 "
                                f"{timeout:.0f} 秒未完成"
                            )
                            return
                        # line：SSE 单行文本，只处理 data: 行；
                        # 空行是帧结束，丢弃拼不齐的残帧，
                        # 注释心跳与 event:/id: 行直接忽略
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line:
                            data_buffer.clear()
                            continue
                        if not line.startswith("data:"):
                            continue
                        # 累积本帧 data 行，拼齐后解析 JSON；
                        # 解析失败说明 JSON 还没收全，等下一行
                        data_buffer.append(line[len("data:"):].strip())
                        # event：解析后的 SSE 事件字典
                        try:
                            event = json.loads("\n".join(data_buffer))
                        except json.JSONDecodeError:
                            continue
                        data_buffer.clear()
                        if not isinstance(event, dict):
                            continue
                        result["eventCount"] += 1
                        # 记录事件形态并递归捕获诊断，区分
                        # 服务端没下发与脚本漏读（见
                        # _record_event_diagnostics）
                        _record_event_diagnostics(result, event)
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
                            result["answer"] = message.get(
                                "content", result["answer"]
                            )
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
                                    event.get("errorMessage")
                                    or event.get("code")
                                    or "回答生成失败"
                                )
                                result["failureReason"] = (
                                    f"回答生成失败：{result['error']}"
                                )
                            return
                # 流正常结束却没收到 completed/error：
                # 服务端可能提前关流，按连接中断处理可重连，
                # 重连后服务端重放快照或最终消息
                raise ConnectionError("SSE 流提前结束，未收到完成事件")
            except error.HTTPError as exc:
                # detail：错误响应摘要，截断防报告过长
                detail = exc.read().decode("utf-8", "replace")[:500]
                if exc.code == 401 and not reauthed:
                    # 订阅时令牌已过期：自动重登后重新订阅
                    reauthed = True
                    if self._reauthenticate():
                        continue
                    raise ApiRequestError(
                        f"GET {path} 返回 401：{detail}",
                        status=401,
                        path=path,
                        failure_reason=(
                            "登录已过期（401）且自动重登失败："
                            f"{self.last_reauth_error}"
                        ),
                    ) from exc
                if exc.code in RETRYABLE_HTTP_STATUSES and attempt < len(self.backoff):
                    # wait：本次退避等待秒数，截止时刻顺延
                    wait = self._retry_wait_seconds(exc, attempt)
                    self.sleep(wait)
                    deadline += wait
                    self.retry_count += 1
                    attempt += 1
                    # 清空已拼回答，等重连后服务端重放
                    result["answer"] = ""
                    continue
                raise ApiRequestError(
                    f"GET {path} 返回 {exc.code}：{detail}",
                    status=exc.code,
                    path=path,
                    failure_reason=f"订阅回答流失败（HTTP {exc.code}）：{detail}",
                ) from exc
            except (error.URLError, ConnectionError, TimeoutError) as exc:
                if attempt < len(self.backoff):
                    # wait：本次退避等待秒数，截止时刻顺延
                    wait = self.backoff[attempt]
                    self.sleep(wait)
                    deadline += wait
                    self.retry_count += 1
                    attempt += 1
                    # 清空已拼回答，避免重连重放 delta 后重复拼接；
                    # 路由与引用保留，重连事件会覆盖更新
                    result["answer"] = ""
                    continue
                # attempts_done：实际尝试总次数
                attempts_done = attempt + 1
                raise ApiRequestError(
                    f"GET {path} 连接失败"
                    f"（已尝试 {attempts_done} 次）：{exc}",
                    path=path,
                    failure_reason=(
                        f"订阅回答流连接失败，退避重试后共尝试 "
                        f"{attempts_done} 次仍不通：{exc}"
                    ),
                ) from exc

    def ask(self, question: dict, model_id: str, timeout: float) -> dict:
        """问一题：新建会话、发送、读 SSE 到完成。

        入参：question 题集一行、model_id 对话模型标识、
        timeout 单题 SSE 等待上限秒数。
        返回值：含回答、路由、引用、确认、状态、事件计数、
        失败原因、本题重试与自动重登次数的字典。
        说明：每题独立新会话，避免上下文串题。建会话与
        发消息失败抛 ApiRequestError 由调用方记失败原因；
        订阅流失败则把失败原因写进结果返回，不丢已建的
        会话与消息标识，方便报告定位。
        """
        # retry_start/reauth_start：本题开始时的累计计数，
        # 本题次数等于结束时累计减开始时累计
        retry_start = self.retry_count
        reauth_start = self.reauth_count
        # kind：会话类型，工具与定时类题用 task
        kind = question.get("kind", "chat")
        # conversation：新建会话响应
        conversation = self.post_json(
            "/conversations",
            {"kind": kind, "title": f"测评 {question.get('id', '')}"[:100]},
        )
        # conversation_id：本体会话标识
        conversation_id = conversation["id"]
        # sent：发送响应，含 assistantMessageId；
        # clientRequestId 是幂等键，连接重试原样重发
        # 不会重复创建回答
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
        # result：本体的原始采集结果，判定在 judge 里做；
        # failureReason 失败原因、retryCount 本题重试次数、
        # reauthCount 本题自动重登次数，一并写报告
        result: dict = {
            "conversationId": conversation_id,
            "messageId": message_id,
            "answer": "",
            "route": None,
            "sources": [],
            "confirmation": None,
            "status": None,
            "error": None,
            "failureReason": None,
            "retryCount": 0,
            "reauthCount": 0,
            "eventCount": 0,
            # diagnostics：服务端检索诊断，未下发为空
            "diagnostics": None,
            # diagnosticsStatus：诊断捕获状态，区分服务
            # 端没下发（not_sent_by_server）与下发为空
            # （sent_empty），初始还没收到事件
            "diagnosticsStatus": "no_events",
            # eventTypes/eventKeys：已收事件类型计数与
            # 键名并集，diagnostics 为空时凭此定性
            "eventTypes": {},
            "eventKeys": [],
        }
        try:
            self._stream_answer(message_id, timeout, result)
        except ApiRequestError as exc:
            # 订阅失败：失败原因写进结果，会话信息保留
            result["error"] = str(exc)
            result["failureReason"] = exc.failure_reason
        # 本题重试与自动重登次数：累计差值
        result["retryCount"] = self.retry_count - retry_start
        result["reauthCount"] = self.reauth_count - reauth_start
        return result


def create_client(
    # base_url：接口基址
    base_url: str,
    # sleep：等待函数，测试注入假等待
    sleep=time.sleep,
    # backoff：退避秒数序列
    backoff: tuple = CONNECTION_RETRY_BACKOFF_SECONDS,
) -> ApiClient:
    """按环境变量凭据建客户端，带自动重登所需的全部凭据。

    入参：base_url 接口基址、sleep 等待函数、
    backoff 退避秒数序列。
    返回值：可自动重登与退避重试的 ApiClient。
    异常：没给任何凭据或首次登录失败抛 SystemExit 并说明填法。
    说明：凭据组合与优先级——
    - SAVAWORK_EMAIL + SAVAWORK_PASSWORD：推荐长测评用，
      令牌过期可刷新、刷新失败还能密码重登；
    - SAVAWORK_ACCESS_TOKEN + SAVAWORK_REFRESH_TOKEN：
      过期靠刷新续命；
    - 只给 SAVAWORK_ACCESS_TOKEN：过期后无法自动重登，
      30 分钟后整批 401，失败原因会写明补哪组变量；
    - 只给 SAVAWORK_REFRESH_TOKEN：先刷新换 access 再测。
    密码与令牌只从环境变量读，不写死、不打印、不进报告。
    """
    # access_token：环境变量直给的 access 令牌
    access_token = os.environ.get("SAVAWORK_ACCESS_TOKEN", "").strip()
    # refresh_token：环境变量直给的 refresh 令牌
    refresh_token = os.environ.get("SAVAWORK_REFRESH_TOKEN", "").strip()
    # email/password：环境变量登录凭据，自动重登兜底也用它
    email = os.environ.get("SAVAWORK_EMAIL", "").strip()
    password = os.environ.get("SAVAWORK_PASSWORD", "")
    # expires_in：access 有效秒数，环境变量直给令牌时未知
    expires_in = None
    if not access_token and refresh_token:
        # 只给 refresh：先刷新换 access，轮换后的新
        # refresh 存进客户端继续续命
        try:
            # session：刷新得到的会话
            session = refresh_session(
                base_url, refresh_token, sleep=sleep, backoff=backoff
            )
        except ApiRequestError as exc:
            raise SystemExit(
                f"用 SAVAWORK_REFRESH_TOKEN 刷新失败：{exc}；"
                "请改用 SAVAWORK_EMAIL 与 SAVAWORK_PASSWORD 登录"
            ) from exc
        access_token = session["accessToken"]
        refresh_token = session.get("refreshToken") or ""
        expires_in = session.get("expiresIn")
    if not access_token:
        if not email or not password:
            raise SystemExit(
                "未给凭据：请设置 SAVAWORK_EMAIL 与 "
                "SAVAWORK_PASSWORD（推荐，长测评可自动重登），"
                "或 SAVAWORK_ACCESS_TOKEN 与 "
                "SAVAWORK_REFRESH_TOKEN 后重试"
            )
        try:
            # session：邮箱密码登录得到的会话，
            # 双令牌与有效秒数都存进客户端续命用
            session = login_with_password(
                base_url, email, password, sleep=sleep, backoff=backoff
            )
        except ApiRequestError as exc:
            raise SystemExit(str(exc)) from exc
        access_token = session["accessToken"]
        # 登录返回的 refresh 优先于环境变量里可能已轮换的旧值
        refresh_token = session.get("refreshToken") or refresh_token
        expires_in = session.get("expiresIn")
    return ApiClient(
        base_url,
        access_token,
        refresh_token=refresh_token,
        email=email,
        password=password,
        expires_in=expires_in,
        sleep=sleep,
        backoff=backoff,
    )


def login(base_url: str) -> str:
    """取得 access 令牌：优先环境变量令牌，否则邮箱密码登录。

    入参：base_url 接口基址。返回值：access 令牌。
    异常：两种凭据都没给或登录失败抛 SystemExit 并说明填法。
    说明：保留旧入口兼容已有调用；新代码请用 create_client，
    它把 refresh 令牌与重登凭据一并带上，长测评过期能续命，
    只拿 access 令牌跑 30 分钟以上必然整批 401。
    """
    return create_client(base_url).access_token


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
    # source_diagnostics：出处分数摘要，出处带分数
    # 字段时保存（score/literalScore/bearingScore 等），
    # 整题拒答时区分证据未进出处与出处片段不含答案；
    # 出处无分数时只记标题页码，不编造分数
    source_diagnostics = [
        {
            # title/page：出处定位
            "title": source.get("title", ""),
            "page": source.get("page"),
            # 分数字段：服务端下发才有，缺失记 None
            "score": source.get("score"),
            "literalScore": source.get("literalScore"),
            "bearingScore": source.get("bearingScore"),
            "specConfirmed": source.get("specConfirmed"),
            "vectorScore": source.get("vectorScore"),
            "rerankScore": source.get("rerankScore"),
        }
        for source in result.get("sources", [])
    ]
    return {
        "passed": passed,
        "checks": checks,
        # 检索诊断透传与出处分数摘要进 JSON 报告；
        # diagnosticsStatus 同步透传，诊断为空时写明
        # 是服务端没下发还是下发为空，旧结果无此字段
        # 时按有无诊断本体兜底推导
        "diagnostics": result.get("diagnostics"),
        "diagnosticsStatus": result.get("diagnosticsStatus") or (
            "captured" if result.get("diagnostics") else "unknown"
        ),
        "sourceDiagnostics": source_diagnostics,
        "sourceCount": len(result.get("sources", [])),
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


def _failure_reason_of(item: dict) -> str:
    """取单题失败原因：优先 failureReason，旧结果用 error 兜底。

    入参：item 报告里的一题，含 result 与 judgement。
    返回值：人话失败原因；无错误时返回空字符串。
    说明：2026-12-29 旧报告只有 error 原文、汇总表看不到
    原因，路线为空耗时 0 还要翻详情才知道是 401；
    现在 failureReason 进汇总表与详情，这里统一取法，
    兼容没有 failureReason 字段的旧结果字典。
    """
    # result：本题原始采集结果
    result = item.get("result") or {}
    # reason：人话失败原因，缺失时用错误原文兜底
    reason = result.get("failureReason") or result.get("error") or ""
    return str(reason)


def render_markdown(report: dict) -> str:
    """把测评报告渲染成 Markdown。

    入参：report 完整报告字典。返回值：Markdown 文本。
    说明：先汇总表后逐题详情，回答原文完整保留，
    失败题排前面方便先看问题。接口错误题在汇总表与
    详情都写明失败原因，并汇总错误原因分布，
    路线为空、耗时为 0 时不用翻 JSON 猜是过期还是断线。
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
    ]
    # stage：进度信息，阶段报告标明已完成/计划题数，
    # 看报告的人不会把阶段结果误读为全集结果；
    # 旧报告没有 stage 字段时不渲染这一行
    stage = report.get("stage") or {}
    if stage and not stage.get("isFinal", True):
        lines.append(
            f"- 阶段报告：已完成 {stage.get('done')}/"
            f"{stage.get('planned')} 题，每 {STAGE_REPORT_EVERY} "
            "题自动落盘；中断后下一轮默认按本报告"
            "未通过题排前面（--failed-only 只测未通过）"
        )
    # previous_report：本轮排序/筛选依据的上一轮报告，
    # 报告里可追溯顺序为什么是这样；未用历史报告
    # （首轮或 --no-failed-first）时不渲染
    previous_report = report.get("previousReport")
    if previous_report:
        lines.append(
            f"- 上一轮报告：{previous_report}"
            "（未通过题已排前面）"
        )
    if report.get("failedOnly"):
        # 只测未通过的子集报告单独标明，通过率不是
        # 全集通过率，避免误读
        lines.append("- 本轮范围：只测上一轮未通过题（--failed-only）")
    # error_reasons：接口错误原因到题数的分布，
    # 整批同因失败（如令牌过期）一眼能看出来
    error_reasons = summary.get("errorReasons") or {}
    for reason, count in error_reasons.items():
        lines.append(f"- 接口错误原因（{count} 题）：{reason}")
    lines += [
        "",
        "| 题号 | 结果 | 路线 | 要点命中 | 引用 | 拒答 | 耗时秒 | 失败原因 | 问题 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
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
        # reason：单题失败原因，汇总表里截断展示，
        # 竖线与换行转义防撑破表格；全文在逐题详情
        reason = _failure_reason_of(item)
        reason_cell = (
            reason.replace("|", "｜").replace("\n", " ")[:80]
            if reason else "-"
        )
        lines.append(
            f"| {item['id']} | {mark} | {verdict['actualRoute'] or '-'} "
            f"| {rate} | {len(verdict['sourceTitles'])} 条 "
            f"| {'是' if verdict['refused'] else '否'} "
            f"| {item['elapsedSeconds']:.1f} | {reason_cell} "
            f"| {item['question']} |"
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
            # 失败原因行：人话原因加本题重试与自动重登次数，
            # 过期/限流/连接问题直接定位，不用猜
            f"- 失败原因：{_failure_reason_of(item) or '无'}"
            f"（本题退避重试 {item['result'].get('retryCount', 0)} 次，"
            f"自动重登 {item['result'].get('reauthCount', 0)} 次）",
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


def _report_sort_key(path: Path) -> tuple | None:
    """算历史报告文件的新旧排序键，非测评报告返回 None。

    入参：path 报告目录下的一个文件路径。
    返回值：(时间戳, 是否最终报告, 阶段已完成题数) 元组，
    越大越新；文件名不符合 eval-时间戳[-stage-题数].json
    约定时返回 None，调用方直接忽略该文件。
    说明：按文件名里的时间戳判新旧，不看文件修改时间，
    报告被复制、回传后修改时间会变，生成时间不会变。
    同一批次最终报告与阶段报告时间戳相同，最终报告含
    全部题目，排序键里排在阶段报告前面；同批次多个
    阶段报告按已完成题数取最大的，即进度最靠后的。
    """
    # match：文件名与报告命名约定的匹配结果
    match = _REPORT_FILENAME_PATTERN.match(path.name)
    if not match:
        return None
    # stamp：报告批次时间戳，格式 YYYYMMDD-HHMMSS，
    # 字符串字典序与时间先后一致，可直接比较
    stamp = match.group(1)
    # stage_done_text：阶段报告已完成题数的文本，
    # 最终报告没有这一段，为 None
    stage_done_text = match.group(2)
    if stage_done_text is None:
        # 最终报告：第二项 1 保证同批次排在阶段报告前
        return (stamp, 1, 0)
    # 阶段报告：第二项 0，同批次按已完成题数比进度
    return (stamp, 0, int(stage_done_text))


def find_latest_report(
    out_dir: Path, questions_path: Path | None = None
) -> dict:
    """在报告目录里找最新一份可用历史报告。

    入参：out_dir 报告目录（默认 eval/reports）；
    questions_path 本轮题集路径，给了才校验历史报告
    是不是同一题集跑的，只比文件名，相对/绝对路径
    写法不同不误判。
    返回值：字典含 path（选中的报告路径，无可用为
    None）、report（解析后的报告字典，无可用为 None）、
    skipped（跳过清单，每项为 (路径, 跳过原因)）。
    说明：从新到旧逐份尝试，损坏的 JSON、没有题目的
    空报告、题集不一致的报告都跳过并记原因，继续找
    更旧的可用报告；绝不因一份坏报告让整轮测评跑不
    起来，也绝不拿别的题集的未通过名单排本轮顺序。
    阶段报告同样可用：上一轮中断时只有阶段报告，
    其中未通过题照样排前面，没测到的题按不在报告中
    处理（见 order_questions）。
    """
    # skipped：跳过的历史报告清单，(路径, 原因)，
    # 主流程打印出来，用户知道为什么没用最新那份
    skipped: list[tuple[Path, str]] = []
    if not out_dir.is_dir():
        # 报告目录还不存在（首轮测评）：无历史报告，
        # 不是错误，主流程按题集原顺序测
        return {"path": None, "report": None, "skipped": skipped}
    # candidates：符合命名约定的报告文件及其排序键，
    # 目录里其他文件（如人工备注）不参与
    candidates: list[tuple[tuple, Path]] = []
    for path in out_dir.glob("eval-*.json"):
        # sort_key：本文件的新旧排序键，非报告为 None
        sort_key = _report_sort_key(path)
        if sort_key is not None:
            candidates.append((sort_key, path))
    # 从新到旧排序：时间戳大优先，同批次最终报告优先，
    # 同批次阶段报告已完成题数大优先；文件名作最后
    # 决胜项，保证结果确定不随目录遍历顺序变
    candidates.sort(key=lambda entry: (entry[0], entry[1].name),
                    reverse=True)
    for _sort_key, path in candidates:
        try:
            # report：解析后的历史报告字典
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            # 读不了或 JSON 损坏（如中断时写了一半的旧
            # 报告）：跳过找更旧的，不中断本轮测评
            skipped.append((path, f"无法读取或 JSON 损坏：{exc}"))
            continue
        # items：历史报告逐题结果，结构不对视为不可用
        items = report.get("items") if isinstance(report, dict) else None
        if not isinstance(items, list) or not items:
            # 空报告不采用：它不含任何通过/未通过信息，
            # 采用会把上一轮未通过名单洗掉
            skipped.append((path, "报告里没有题目结果"))
            continue
        if questions_path is not None:
            # report_questions_name：历史报告记录的题集
            # 文件名；只比文件名不比全路径，同一题集在
            # 不同机器/目录下跑路径写法不同仍认同一题集
            report_questions_name = Path(
                str(report.get("questionsFile") or "")
            ).name
            if report_questions_name != questions_path.name:
                skipped.append((
                    path,
                    f"题集不一致（报告为 {report_questions_name or '未记录'}，"
                    f"本轮为 {questions_path.name}）",
                ))
                continue
        # 找到最新可用报告：连同跳过清单一起返回
        return {"path": path, "report": report, "skipped": skipped}
    # 全部候选都不可用：无历史报告，跳过原因照样返回
    return {"path": None, "report": None, "skipped": skipped}


def order_questions(
    questions: list[dict],
    previous_report: dict | None,
    failed_only: bool = False,
) -> tuple[list[dict], dict]:
    """按上一轮报告给本轮题目排序，或只留未通过题。

    入参：questions 题集原顺序题目列表；previous_report
    上一轮报告字典（find_latest_report 选中的），无
    历史报告时为 None；failed_only 为 True 时只保留
    上一轮未通过题（--failed-only）。
    返回值：(排好序的题目列表, 统计字典)。统计含
    failedCount（本轮题集中上一轮未通过题数）、
    unknownCount（不在上一轮报告中的题数）、
    passedCount（上一轮已通过题数）、
    failedInReportCount（上一轮报告未通过总数）、
    missingFailedIds（上一轮未通过但已不在本轮题集
    的题号列表，题集改版删题时出现）。
    说明：默认三档排序——上一轮未通过排前面、不在
    上一轮报告中的居中（新题或上一轮中断没测到的
    题）、上一轮已通过排后面；同档保持题集原顺序，
    结果确定可预期。只测未通过的上一轮报告（如
    --failed-only 跑出的报告）作历史时，没出现在
    报告里的题进居中档，不会被误当已通过沉底。
    failed_only 且无历史报告时返回空列表，由主流程
    报错说明先完整跑一轮，这里不猜未通过名单。
    """
    # passed_by_id：上一轮题号到是否通过的映射；
    # 报告条目结构异常（缺 id/judgement）直接忽略，
    # 不让一份手改过的报告把排序带偏
    passed_by_id: dict[str, bool] = {}
    if previous_report:
        for item in previous_report.get("items") or []:
            if not isinstance(item, dict):
                continue
            # item_id/judgement：单题题号与判定字典
            item_id = item.get("id")
            judgement = item.get("judgement")
            if item_id and isinstance(judgement, dict) \
                    and isinstance(judgement.get("passed"), bool):
                passed_by_id[str(item_id)] = judgement["passed"]
    # failed_ids_in_report：上一轮报告里未通过的题号集合
    failed_ids_in_report = {
        item_id for item_id, passed in passed_by_id.items()
        if not passed
    }
    # question_ids：本轮题集全部题号集合，算缺失题用
    question_ids = {str(question["id"]) for question in questions}
    # failed_questions：本轮题集中上一轮未通过的题，
    # 保持题集原顺序
    failed_questions = [
        question for question in questions
        if passed_by_id.get(str(question["id"])) is False
    ]
    # unknown_questions：不在上一轮报告中的题（新题、
    # 上一轮中断没测到的题），保持题集原顺序
    unknown_questions = [
        question for question in questions
        if str(question["id"]) not in passed_by_id
    ]
    # passed_questions：上一轮已通过的题，保持题集原顺序
    passed_questions = [
        question for question in questions
        if passed_by_id.get(str(question["id"])) is True
    ]
    # stats：排序统计，主流程打印与报错判断用
    stats = {
        "failedCount": len(failed_questions),
        "unknownCount": len(unknown_questions),
        "passedCount": len(passed_questions),
        "failedInReportCount": len(failed_ids_in_report),
        # missingFailedIds：上一轮未通过但本轮题集已无
        # 此题的题号，排序保证提示顺序确定
        "missingFailedIds": sorted(
            failed_ids_in_report - question_ids
        ),
    }
    if failed_only:
        # 只测未通过：无历史报告时 failed_questions
        # 自然为空，主流程据此报错，不在这里猜名单
        return failed_questions, stats
    # 默认排序：未通过在前、不在报告中居中、已通过在后
    return (
        failed_questions + unknown_questions + passed_questions,
        stats,
    )


def build_report(
    items: list[dict],
    *,
    base_url: str,
    model_id: str,
    questions_path: Path,
    planned_total: int,
    previous_report_path: Path | None,
    failed_only: bool,
    reauth_count: int,
    retry_count: int,
    is_final: bool,
) -> dict:
    """组装一份测评报告字典，阶段报告与最终报告共用。

    入参：items 已测完的逐题结果列表；base_url 接口
    基址；model_id 本轮模型标识；questions_path 题集
    路径；planned_total 本轮计划测的题数（排序/筛选/
    --limit 之后）；previous_report_path 本轮排序依据
    的上一轮报告路径，未用历史报告时为 None；
    failed_only 本轮是否只测未通过题；reauth_count/
    retry_count 截至现在的自动重登与退避重试总次数；
    is_final 是否最终报告（False 为阶段报告）。
    返回值：完整报告字典，Markdown 与 JSON 共用；
    summary 只统计 items 里已测完的题，阶段报告的
    total 是已完成题数，计划题数看 stage.planned。
    说明：阶段报告与最终报告同结构，下一轮
    find_latest_report 能直接读阶段报告排顺序，
    上一轮中断也不丢未通过名单。
    """
    # error_reasons：接口错误原因到题数的分布，
    # 整批同因失败（如令牌过期）一眼能看出来
    error_reasons: dict[str, int] = {}
    for item in items:
        if item["result"].get("error"):
            # reason：本题失败原因
            reason = _failure_reason_of(item)
            error_reasons[reason] = error_reasons.get(reason, 0) + 1
    return {
        # generatedAt：本份报告生成时刻，阶段报告每次
        # 落盘都刷新，能看出进度更新到几点
        "generatedAt": datetime.now().astimezone().isoformat(
            timespec="seconds"
        ),
        "baseUrl": base_url,
        "modelId": model_id,
        "questionsFile": str(questions_path),
        # previousReport：本轮排序/筛选依据的上一轮
        # 报告路径，未用历史报告时为 None，报告可追溯
        "previousReport": (
            str(previous_report_path) if previous_report_path else None
        ),
        # failedOnly：本轮是否只测上一轮未通过题，
        # 看报告时不把子集结果误读为全集通过率
        "failedOnly": failed_only,
        # stage：进度信息，done 已完成题数、planned
        # 计划题数、isFinal 是否最终报告；阶段报告
        # 靠它标明还没测完
        "stage": {
            "done": len(items),
            "planned": planned_total,
            "isFinal": is_final,
        },
        "summary": {
            "total": len(items),
            "passed": sum(
                1 for i in items if i["judgement"]["passed"]
            ),
            "failed": sum(
                1 for i in items if not i["judgement"]["passed"]
            ),
            "errors": sum(
                1 for i in items if i["result"].get("error")
            ),
            # errorReasons：接口错误原因到题数的分布
            "errorReasons": error_reasons,
            # reauthCount/retryCount：截至现在的自动重登
            # 与退避重试总次数，续命是否生效、连接是否
            # 抖动，报告里有据可查
            "reauthCount": reauth_count,
            "retryCount": retry_count,
        },
        "items": items,
    }


def write_report_files(
    report: dict,
    out_dir: Path,
    stamp: str,
    stage_done: int | None = None,
) -> tuple[Path, Path]:
    """把报告写成 Markdown 与 JSON 两份文件。

    入参：report build_report 组装的报告字典；
    out_dir 报告输出目录，不存在则创建；stamp 本轮
    批次时间戳，阶段报告与最终报告共用同一个，
    下一轮按时间戳认批次；stage_done 阶段报告已
    完成题数，最终报告传 None。
    返回值：(Markdown 路径, JSON 路径)。
    说明：文件名最终报告 eval-时间戳.md/.json，
    阶段报告 eval-时间戳-stage-已完成题数.md/.json
    （题数补零到 4 位，如 stage-0010）。先写临时
    文件再原子替换落盘，中断在写一半时不会留下
    损坏的报告文件，上一份完整报告仍可读。
    """
    # out_dir 不存在则创建，首轮测评不用手工建目录
    out_dir.mkdir(parents=True, exist_ok=True)
    # base_name：报告文件名前缀，最终与阶段命名见上
    if stage_done is None:
        base_name = f"eval-{stamp}"
    else:
        base_name = f"eval-{stamp}-stage-{stage_done:04d}"
    # md_path/json_path：两份报告的最终路径
    md_path = out_dir / f"{base_name}.md"
    json_path = out_dir / f"{base_name}.json"
    # contents：路径到文件内容的映射，逐份原子落盘
    contents = {
        md_path: render_markdown(report),
        json_path: json.dumps(report, ensure_ascii=False, indent=2),
    }
    for path, content in contents.items():
        # tmp_path：同目录临时文件，先写它再替换，
        # 替换是同文件系统原子操作，读者不会读到半份
        tmp_path = out_dir / f".{path.name}.tmp"
        tmp_path.write_text(content, encoding="utf-8")
        # 原子替换到最终路径，覆盖同名旧文件
        tmp_path.replace(path)
    return md_path, json_path


def _unique_stamp(out_dir: Path) -> str:
    """生成本轮报告批次时间戳，避免与已有报告重名。

    入参：out_dir 报告输出目录。返回值：YYYYMMDD-HHMMSS
    时间戳字符串。
    说明：同一秒内重跑测评时，新最终报告会覆盖上一轮
    同名报告、阶段报告也会互相覆盖；发现同名最终
    报告已存在就等到下一秒再取时间戳，保证每轮
    报告独立留档、历史排序依据不被本轮冲掉。
    """
    while True:
        # stamp：当前时刻的时间戳
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if not (out_dir / f"eval-{stamp}.json").exists():
            return stamp
        # 同名报告已存在：等一秒换新时间戳再试
        time.sleep(1)


def main(argv: list[str] | None = None) -> int:
    """脚本入口：读历史报告排序、逐题测、写阶段与最终报告。

    入参：argv 命令行参数列表，None 时读 sys.argv
    （命令行直接运行）；测试传显式列表。
    返回值：进程退出码，0 全部通过（或 --failed-only
    时上一轮已全部通过、无题可测）、1 有未通过题、
    2 配置错误（题集不存在、--failed-only 无历史
    报告等）、130 用户中断（已落盘阶段报告）。
    说明：默认先读报告目录最新报告，上一轮未通过题
    排前面先测（--no-failed-first 关掉，--failed-only
    只测未通过题）；每测完 STAGE_REPORT_EVERY 题写
    一份阶段报告，中断（Ctrl+C）时把已测部分也落盘，
    长测评不用等全跑完才看到结果。客户端带 refresh
    令牌与重登凭据，测评跑过 30 分钟令牌过期时自动
    重登续命；单题失败不中断整批，失败原因、重试与
    重登次数都写进报告。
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
        help="报告输出目录，默认 eval/reports；"
        "默认也从这里读最新报告给题目排序",
    )
    parser.add_argument(
        "--timeout", type=float, default=300,
        help="单题等待上限秒数，默认 300",
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="只测排序后前 N 题（上一轮未通过在前），"
        "0 表示全部",
    )
    parser.add_argument(
        "--failed-only", action="store_true",
        help="只测报告目录最新报告里未通过的题；"
        "没有历史报告时报错退出，不猜名单",
    )
    parser.add_argument(
        "--no-failed-first", action="store_true",
        help="不读历史报告，按题集原顺序测全部题",
    )
    # args：解析后的命令行参数
    args = parser.parse_args(argv)
    if args.failed_only and args.no_failed_first:
        # 两开关语义冲突：一个只测未通过、一个不读
        # 历史报告，同时给必然有一方被误解，直接报错
        parser.error("--failed-only 与 --no-failed-first 不能同时使用")
    # base_url：主服务接口基址
    base_url = os.environ.get("SAVAWORK_BASE_URL", DEFAULT_BASE_URL)
    # questions_path：题集路径
    questions_path = Path(args.questions)
    if not questions_path.exists():
        print(f"题集不存在：{questions_path}", file=sys.stderr)
        return 2
    # questions：题集原顺序题目列表
    questions = load_questions(questions_path)
    # out_dir：报告输出目录，也是默认读最新报告的目录
    out_dir = Path(args.out_dir)
    # previous：最新可用历史报告的查找结果，含选中
    # 路径、报告字典与跳过清单；--no-failed-first 时
    # 不读历史报告，保持题集原顺序
    if args.no_failed_first:
        previous = {"path": None, "report": None, "skipped": []}
    else:
        previous = find_latest_report(out_dir, questions_path)
    # 跳过的历史报告逐份说明原因，用户知道为什么
    # 没用最新那份（如损坏或题集不一致）
    for skipped_path, skipped_reason in previous["skipped"]:
        print(
            f"跳过历史报告 {skipped_path}：{skipped_reason}",
            file=sys.stderr,
        )
    if args.failed_only and previous["report"] is None:
        # 只测未通过却没有历史报告：不知道哪些题未
        # 通过，报错退出且不登录、不发请求，先完整
        # 跑一轮或去掉 --failed-only
        print(
            f"--failed-only 需要 {out_dir} 下有历史报告，"
            "当前没有可用报告；请先完整跑一轮，"
            "或去掉 --failed-only 测全部题",
            file=sys.stderr,
        )
        return 2
    # ordered_questions/order_stats：按上一轮结果排好
    # 的题目与排序统计；--failed-only 时只剩未通过题
    ordered_questions, order_stats = order_questions(
        questions, previous["report"], failed_only=args.failed_only
    )
    if args.failed_only and not ordered_questions:
        if order_stats["failedInReportCount"] == 0:
            # 上一轮全部通过：无题可测是好事，不写新
            # 报告，免得空报告成为最新报告洗掉历史
            print(
                f"上一轮报告 {previous['path']} 全部通过，"
                "--failed-only 无题可测"
            )
            return 0
        # 上一轮未通过题已不在本轮题集：题集改版删题
        # 或拿错题集，报错并列题号，不静默测 0 题
        print(
            "上一轮未通过题已不在本轮题集中："
            f"{order_stats['missingFailedIds']}，"
            "请核对 --questions 题集",
            file=sys.stderr,
        )
        return 2
    if previous["report"] is not None:
        # 打印排序依据：哪份报告、未通过多少排前面，
        # 跑之前就能核对顺序对不对
        if args.failed_only:
            print(
                f"已读上一轮报告 {previous['path']}："
                f"只测未通过 {order_stats['failedCount']} 题"
                "（--failed-only）"
            )
        else:
            print(
                f"已读上一轮报告 {previous['path']}："
                f"未通过 {order_stats['failedCount']} 题排前面，"
                f"不在报告中 {order_stats['unknownCount']} 题居中，"
                f"已通过 {order_stats['passedCount']} 题排后面"
            )
        if order_stats["missingFailedIds"]:
            # 上一轮未通过但本轮题集已删的题单独提示，
            # 不让它们无声消失
            print(
                "上一轮未通过但已不在本轮题集的题："
                f"{order_stats['missingFailedIds']}"
            )
    elif not args.no_failed_first:
        # 首轮测评无历史报告：明说按原顺序，不装有依据
        print(f"{out_dir} 下没有可用历史报告，按题集原顺序测评")
    # questions 本轮实际要测的题目：排序/筛选后，
    # --limit 再截前 N 题（未通过在前，先测问题题）
    questions = ordered_questions
    if args.limit > 0:
        questions = questions[: args.limit]
    # planned_total：本轮计划题数，阶段报告进度分母
    planned_total = len(questions)
    # client：接口客户端，带双令牌与重登凭据，
    # 长测评令牌过期自动重登，不再整批 401
    client = create_client(base_url)
    # model_id：指定模型或企业默认对话模型
    model_id = (
        os.environ.get("SAVAWORK_MODEL_ID", "").strip()
        or client.default_chat_model_id()
    )
    # stamp：本轮批次时间戳，阶段与最终报告共用；
    # 同一秒重跑时自动避开已有报告文件名
    stamp = _unique_stamp(out_dir)
    print(f"共 {planned_total} 题，模型 {model_id}，开始测评")
    # items：逐题结果列表
    items: list[dict] = []

    def _write_stage_report() -> tuple[Path, Path]:
        """把已测部分写成阶段报告并返回两份路径。

        入参：无（闭包读 items 等本轮状态）。
        返回值：(Markdown 路径, JSON 路径)。
        说明：每 STAGE_REPORT_EVERY 题与用户中断时
        共用同一落盘口径，阶段报告与最终报告同结构，
        下一轮能直接读它排顺序。
        """
        # stage_report：已测部分的阶段报告字典
        stage_report = build_report(
            items,
            base_url=base_url,
            model_id=model_id,
            questions_path=questions_path,
            planned_total=planned_total,
            previous_report_path=previous["path"],
            failed_only=args.failed_only,
            reauth_count=client.reauth_count,
            retry_count=client.retry_count,
            is_final=False,
        )
        return write_report_files(
            stage_report, out_dir, stamp, stage_done=len(items)
        )

    try:
        for index, question in enumerate(questions, start=1):
            # started：本题开始时刻
            started = time.monotonic()
            # retry_start/reauth_start：本题开始时的累计计数，
            # 建会话阶段失败时也能算出本题重试与重登次数
            retry_start = client.retry_count
            reauth_start = client.reauth_count
            try:
                # result：本题原始采集结果
                result = client.ask(question, model_id, args.timeout)
            except Exception as exc:  # 单题失败不中断整批，记错误继续
                # failure_reason：人话失败原因，接口错误自带，
                # 未预期异常写明类型与消息，报告里不留空白
                failure_reason = (
                    exc.failure_reason
                    if isinstance(exc, ApiRequestError)
                    else f"未预期异常（{type(exc).__name__}）：{exc}"
                )
                result = {
                    "answer": "", "route": None, "sources": [],
                    "confirmation": None, "status": None,
                    "error": str(exc), "failureReason": failure_reason,
                    "retryCount": client.retry_count - retry_start,
                    "reauthCount": client.reauth_count - reauth_start,
                    "eventCount": 0,
                    # 建会话阶段就失败：没收到事件，诊断状态
                    # 与事件形态字段与正常结果同口径补齐
                    "diagnostics": None,
                    "diagnosticsStatus": "no_events",
                    "eventTypes": {},
                    "eventKeys": [],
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
            # reason_suffix：本题失败时控制台也打失败原因，
            # 跑测评时当场就能看到是过期、限流还是连接问题
            reason_suffix = (
                f" 失败原因={result['failureReason']}"
                if result.get("failureReason") else ""
            )
            print(
                f"[{index}/{planned_total}] {question['id']} "
                f"{'通过' if verdict['passed'] else '未通过'} "
                f"路线={verdict['actualRoute'] or '-'} 耗时={elapsed:.1f}s"
                f"{reason_suffix}"
            )
            if len(items) % STAGE_REPORT_EVERY == 0 \
                    and len(items) < planned_total:
                # 每测完 STAGE_REPORT_EVERY 题落盘阶段
                # 报告：长测评中途就能看结果，中断也有
                # 进度可依；最后一题不写阶段报告，
                # 紧接着的最终报告即完整结果
                stage_md_path, stage_json_path = _write_stage_report()
                print(
                    f"阶段报告已生成（已完成 {len(items)}/"
                    f"{planned_total} 题）：{stage_md_path} "
                    f"与 {stage_json_path}"
                )
    except KeyboardInterrupt:
        # 用户中断（Ctrl+C）：已测部分落盘阶段报告再
        # 退出，下一轮默认按这份报告未通过题排前面；
        # 一题都没测完时不写空报告，免得洗掉历史
        if items:
            stage_md_path, stage_json_path = _write_stage_report()
            print(
                f"\n已中断，已完成 {len(items)}/{planned_total} 题，"
                f"阶段报告已生成：{stage_md_path} 与 {stage_json_path}",
                file=sys.stderr,
            )
        else:
            print("\n已中断，尚未测完任何题，未写报告", file=sys.stderr)
        # 130：128+SIGINT，命令行惯例的中断退出码
        return 130
    # report：完整最终报告字典，Markdown 与 JSON 共用
    report = build_report(
        items,
        base_url=base_url,
        model_id=model_id,
        questions_path=questions_path,
        planned_total=planned_total,
        previous_report_path=previous["path"],
        failed_only=args.failed_only,
        reauth_count=client.reauth_count,
        retry_count=client.retry_count,
        is_final=True,
    )
    # md_path/json_path：两份最终报告路径
    md_path, json_path = write_report_files(report, out_dir, stamp)
    print(f"报告已生成：{md_path} 与 {json_path}")
    print(
        f"通过 {report['summary']['passed']}/{report['summary']['total']}，"
        "把 Markdown 报告发回即可定位问题"
    )
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

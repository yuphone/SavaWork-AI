from pathlib import Path

ROOT = Path(__file__).resolve().parent
SLIDES = ROOT / "slides"

BG = "#F7F5F2"
SURFACE = "#FFFFFF"
INK = "#171717"
MUTED = "#6B6660"
LINE = "#E7E1D9"
ACCENT = "#F36B21"
ACCENT_DEEP = "#B9430D"
TINT = "#FDEBDD"
DARK = "#171412"
DARK2 = "#24201D"
WHITE = "#FFFFFF"
FONT = "Microsoft YaHei"
LATIN = "Microsoft YaHei"


def footer(page, dark=False):
    c = "#B9B1A9" if dark else MUTED
    l = "#3A342F" if dark else LINE
    return f"""
      <Box style={{{{ width: '100%', height: 32, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', borderTop: '1px solid {l}', paddingTop: 12 }}}}>
        <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 14, color: '{c}' }}}}>随应AI SavaWork · 产品发布</Text>
        <Text style={{{{ fontFamily: '{LATIN}', eaFontFamily: '{FONT}', fontSize: 14, color: '{c}' }}}}>{page:02d}</Text>
      </Box>
    """


def header(title, kicker, page, dark=False):
    ink = WHITE if dark else INK
    muted = "#C8BFB6" if dark else MUTED
    line = "#3A342F" if dark else LINE
    kicker_color = ACCENT if dark else ACCENT_DEEP
    return f"""
      <Box style={{{{ width: '100%', height: 88, justifyContent: 'flex-start' }}}}>
        <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 14, fontWeight: 'bold', color: '{kicker_color}', letterSpacing: 1 }}}}>{kicker}</Text>
        <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 36, fontWeight: 'bold', color: '{ink}', marginTop: 8 }}}}>{title}</Text>
        <Box style={{{{ width: '100%', height: 1, background: '{line}', marginTop: 16 }}}} />
      </Box>
    """


def content_slide(title, kicker, page, body, dark=False, body_height=440):
    bg = DARK if dark else BG
    return f"""<Slide style={{{{ width: '1280px', height: '720px', background: '{bg}', padding: 60, fontFamily: '{FONT}', eaFontFamily: '{FONT}' }}}}>
  {header(title, kicker, page, dark)}
  <Box style={{{{ width: '100%', height: {body_height}, marginTop: 24 }}}}>
    {body}
  </Box>
  <Box style={{{{ width: '100%', height: 32, marginTop: 12 }}}}>
    {footer(page, dark)}
  </Box>
</Slide>
"""


def img(src, w, h, fit="cover", extra=""):
    return f"""<Image src="assets/{src}" style={{{{ width: {w}, height: {h}, objectFit: '{fit}', borderRadius: 8, border: '1px solid {LINE}', {extra} }}}} />"""


def icon(name, size=28, color=ACCENT):
    return f"""<FAIcon name="{name}" style={{{{ fill: '{color}', width: {size}, height: {size} }}}} />"""


def toggle(on=True):
    bg = ACCENT if on else "#D8D1C9"
    justify = "flex-end" if on else "flex-start"
    return f"""<Box style={{{{ width: 46, height: 26, borderRadius: 13, background: '{bg}', flexDirection: 'row', alignItems: 'center', justifyContent: '{justify}', padding: 3 }}}}><Box style={{{{ width: 20, height: 20, borderRadius: 10, background: '{WHITE}' }}}} /></Box>"""


slides = {}

# 01 封面
slides["01.slide"] = f"""<Slide style={{{{ width: '1280px', height: '720px', padding: 0, background: '{DARK}', fontFamily: '{FONT}', eaFontFamily: '{FONT}' }}}}>
  <Image src="assets/app_main.png" style={{{{ position: 'absolute', top: 0, left: 0, width: 1280, height: 720, objectFit: 'cover', opacity: 0.16, filter: 'blur(3px)' }}}} />
  <Box style={{{{ position: 'absolute', top: 0, left: 0, width: 1280, height: 720, background: 'linear-gradient(135deg, rgba(23,20,18,0.96) 0%, rgba(23,20,18,0.82) 58%, rgba(179,67,13,0.55) 100%)' }}}} />
  <Box style={{{{ width: '100%', height: '100%', alignItems: 'center', justifyContent: 'center', position: 'relative' }}}}>
    <Text style={{{{ fontFamily: '{LATIN}', eaFontFamily: '{LATIN}', fontSize: 116, fontWeight: 'bold', color: '{ACCENT}', letterSpacing: -6, lineHeight: 1 }}}}>SW</Text>
    <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 64, fontWeight: 'bold', color: '{WHITE}', marginTop: 24 }}}}>随应AI SavaWork</Text>
    <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 28, color: '{WHITE}', marginTop: 20 }}}}>随叫随应，事事有回应</Text>
    <Box style={{{{ width: 72, height: 4, background: '{ACCENT}', marginTop: 32, borderRadius: 2 }}}} />
    <Text style={{{{ fontFamily: '{FONT}', eaFontFamily: '{FONT}', fontSize: 18, color: '#D8D0C8', marginTop: 24 }}}}>面向中小企业的多 Agent 企业办公智能助手</Text>
  </Box>
</Slide>
"""

# 02 三道坎
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 24 }}}}>
  <Box style={{{{ width: 352, height: '100%', background: '{SURFACE}', borderRadius: 8, padding: 32, border: '1px solid {LINE}', justifyContent: 'space-between' }}}}>
    <Text style={{{{ fontFamily: '{LATIN}', fontSize: 88, fontWeight: 'bold', color: '{ACCENT}', lineHeight: 1 }}}}>01</Text>
    <Box><Text style={{{{ fontSize: 30, fontWeight: 'bold', color: '{INK}' }}}}>不敢用</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16, lineHeight: 1.55 }}}}>制度、图纸、客户资料往公有云发，心里没底。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('shield', 30)}<Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>数据安全</Text></Box>
  </Box>
  <Box style={{{{ width: 408, height: '100%', background: '{TINT}', borderRadius: 8, padding: 32, justifyContent: 'space-between' }}}}>
    <Text style={{{{ fontFamily: '{LATIN}', fontSize: 88, fontWeight: 'bold', color: '{ACCENT_DEEP}', lineHeight: 1 }}}}>02</Text>
    <Box><Text style={{{{ fontSize: 30, fontWeight: 'bold', color: '{INK}' }}}}>用不好</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16, lineHeight: 1.55 }}}}>通用大模型不懂公司自己的资料，答得似是而非。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('search', 30, ACCENT_DEEP)}<Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>知识贴合</Text></Box>
  </Box>
  <Box style={{{{ width: 352, height: '100%', background: '{SURFACE}', borderRadius: 8, padding: 32, border: '1px solid {LINE}', justifyContent: 'space-between' }}}}>
    <Text style={{{{ fontFamily: '{LATIN}', fontSize: 88, fontWeight: 'bold', color: '{ACCENT}', lineHeight: 1 }}}}>03</Text>
    <Box><Text style={{{{ fontSize: 30, fontWeight: 'bold', color: '{INK}' }}}}>管不住</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16, lineHeight: 1.55 }}}}>谁问了什么、看了哪份资料，事后无从查起。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('lock', 30)}<Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>权限与审计</Text></Box>
  </Box>
</Box>
"""
slides["02.slide"] = content_slide("企业用 AI 的三道坎", "问题 / PROBLEM", 2, body)

# 03 私有化答案
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', alignItems: 'center', gap: 48 }}}}>
  <Box style={{{{ width: 420, justifyContent: 'center' }}}}>
    <Text style={{{{ fontSize: 66, fontWeight: 'bold', color: '{WHITE}', lineHeight: 1.15 }}}}>装进企业<br/>自己的 AI</Text>
    <Text style={{{{ fontSize: 22, color: '#D8D0C8', marginTop: 24, lineHeight: 1.55 }}}}>代码可审查、可二次开发。<br/>模型、资料、权限都在企业边界内。</Text>
  </Box>
  <Box style={{{{ width: 692, height: 400, border: '1px dashed #6E5A4C', borderRadius: 8, padding: 32, position: 'relative' }}}}>
    <Box style={{{{ position: 'absolute', top: 8, left: 32, background: '{DARK}', padding: '0 12px', flexDirection: 'row', alignItems: 'center', gap: 8 }}}}>{icon('lock', 18)}<Text style={{{{ fontSize: 16, color: '{ACCENT}', fontWeight: 'bold' }}}}>企业边界</Text></Box>
    <Box style={{{{ width: '100%', height: '100%', flexDirection: 'column', justifyContent: 'space-between' }}}}>
      <Box style={{{{ flexDirection: 'row', gap: 16, alignItems: 'stretch' }}}}>
        <Box style={{{{ flex: 1, height: 104, background: '{DARK2}', borderRadius: 8, padding: 20, justifyContent: 'center' }}}}>{icon('server', 26)}<Text style={{{{ fontSize: 20, color: '{WHITE}', marginTop: 12, fontWeight: 'bold' }}}}>企业服务器</Text></Box>
        <Box style={{{{ flex: 1, height: 104, background: '{DARK2}', borderRadius: 8, padding: 20, justifyContent: 'center' }}}}>{icon('folder', 26)}<Text style={{{{ fontSize: 20, color: '{WHITE}', marginTop: 12, fontWeight: 'bold' }}}}>企业资料库</Text></Box>
        <Box style={{{{ flex: 1, height: 104, background: '{DARK2}', borderRadius: 8, padding: 20, justifyContent: 'center' }}}}>{icon('database', 26)}<Text style={{{{ fontSize: 20, color: '{WHITE}', marginTop: 12, fontWeight: 'bold' }}}}>私有化模型</Text></Box>
      </Box>
      <Box style={{{{ height: 1, background: '#3A342F' }}}} />
      <Box style={{{{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}}}>
        <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('desktop', 28)}<Text style={{{{ fontSize: 18, color: '#D8D0C8' }}}}>员工在自己电脑上使用</Text></Box>
        <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 8, background: '{ACCENT}', borderRadius: 20, padding: '10px 18px' }}}}>{icon('check', 16, WHITE)}<Text style={{{{ fontSize: 16, color: '{WHITE}', fontWeight: 'bold' }}}}>数据不出企业</Text></Box>
      </Box>
    </Box>
  </Box>
</Box>
"""
slides["03.slide"] = content_slide("私有化自托管，数据不出企业", "答案 / ANSWER", 3, body, dark=True)

# 04 产品全景
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 352, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold' }}}}>一个入口</Text><Text style={{{{ fontSize: 30, fontWeight: 'bold', color: '{INK}', marginTop: 8 }}}}>四件事</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 16, alignItems: 'flex-start' }}}}>{icon('search', 28)}<Box><Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>问资料</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 6 }}}}>内部知识问答，带出处</Text></Box></Box>
    <Box style={{{{ flexDirection: 'row', gap: 16, alignItems: 'flex-start' }}}}>{icon('comment', 28)}<Box><Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>办任务</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 6 }}}}>聊天与多 Agent 协作</Text></Box></Box>
    <Box style={{{{ flexDirection: 'row', gap: 16, alignItems: 'flex-start' }}}}>{icon('plug', 28)}<Box><Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>连系统</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 6 }}}}>MCP 连接器与 Skills</Text></Box></Box>
    <Box style={{{{ flexDirection: 'row', gap: 16, alignItems: 'flex-start' }}}}>{icon('shield', 28)}<Box><Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>守规矩</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 6 }}}}>权限、审计、用量管理</Text></Box></Box>
  </Box>
  <Box style={{{{ width: 768, height: 440, position: 'relative' }}}}>
    {img('app_main.png', 768, 440)}
    <Box style={{{{ position: 'absolute', top: 18, right: 18, background: '{ACCENT}', borderRadius: 20, padding: '8px 14px' }}}}><Text style={{{{ fontSize: 14, color: '{WHITE}', fontWeight: 'bold' }}}}>桌面端当前主交付形态</Text></Box>
  </Box>
</Box>
"""
slides["04.slide"] = content_slide("一个入口，四件事", "产品全景 / OVERVIEW", 4, body)

# 05 知识问答
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 760, height: 440 }}}}>{img('chat_qa.png', 760, 440)}</Box>
  <Box style={{{{ width: 360, justifyContent: 'space-between', padding: '16px 0' }}}}>
    <Box><Text style={{{{ fontSize: 54, fontWeight: 'bold', color: '{ACCENT}', lineHeight: 1.1 }}}}>有据<br/>可查</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16 }}}}>问公司自己的资料，回答逐条标注来源。</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('check-circle', 24)}<Text style={{{{ fontSize: 18, color: '{INK}', lineHeight: 1.5 }}}}>引用编号对应文件与页码，可点开核对</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('check-circle', 24)}<Text style={{{{ fontSize: 18, color: '{INK}', lineHeight: 1.5 }}}}>资料里没有的，明确说没找到</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('check-circle', 24)}<Text style={{{{ fontSize: 18, color: '{INK}', lineHeight: 1.5 }}}}>表格、图片内容也能检索引用</Text></Box>
  </Box>
</Box>
"""
slides["05.slide"] = content_slide("内部知识问答：答得准，还带出处", "核心能力 / KNOWLEDGE", 5, body)

# 06 权限
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 32, alignItems: 'center' }}}}>
  <Box style={{{{ width: 500, height: 420, background: '{SURFACE}', borderRadius: 8, border: '1px solid {LINE}', padding: 20 }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 10, marginBottom: 16 }}}}>{icon('lock', 22)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>上传时设定可见范围</Text></Box>
    {img('permission_modal.png', 460, 330, 'contain')}
  </Box>
  <Box style={{{{ width: 628, height: 420, background: '{SURFACE}', borderRadius: 8, border: '1px solid {LINE}', padding: 20 }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 10, marginBottom: 16 }}}}>{icon('shield', 22)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>临时访问走申请审批</Text></Box>
    {img('approval_list.png', 588, 250, 'cover')}
    <Box style={{{{ flexDirection: 'row', gap: 12, marginTop: 20, alignItems: 'center' }}}}>{icon('check-circle', 22)}<Text style={{{{ fontSize: 18, color: '{MUTED}' }}}}>批准限时生效，撤销立即失效</Text></Box>
  </Box>
</Box>
"""
slides["06.slide"] = content_slide("没权限的资料，不进 AI 的脑子", "企业级权限 / ACCESS", 6, body)

# 07 资料解析
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 760, height: 440 }}}}>{img('library_list.png', 760, 440)}</Box>
  <Box style={{{{ width: 360, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold' }}}}>整本入库</Text><Text style={{{{ fontSize: 52, fontWeight: 'bold', color: '{INK}', marginTop: 8, lineHeight: 1.1 }}}}>几百页<br/>也能吃透</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('file', 24)}<Text style={{{{ fontSize: 18, lineHeight: 1.5 }}}}>PDF、Word、PPT、Excel、Markdown、TXT</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('table', 24)}<Text style={{{{ fontSize: 18, lineHeight: 1.5 }}}}>表格整表保留，图片保留原件供引用</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'flex-start' }}}}>{icon('chart-bar', 24)}<Text style={{{{ fontSize: 18, lineHeight: 1.5 }}}}>自动生成图片与表格摘要供检索</Text></Box>
    <Text style={{{{ fontSize: 14, color: '{MUTED}', lineHeight: 1.4 }}}}>解析耗时与硬件相关，不承诺固定时长。</Text>
  </Box>
</Box>
"""
slides["07.slide"] = content_slide("资料解析：几百页手册也能吃透", "核心能力 / PARSING", 7, body)

# 08 聊天与任务
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 32 }}}}>
  <Box style={{{{ width: 760, height: 440 }}}}>{img('task_exec.png', 760, 440)}</Box>
  <Box style={{{{ width: 368, height: 440, justifyContent: 'space-between' }}}}>
    <Box style={{{{ height: 208 }}}}>{img('attachment_analysis.png', 368, 208)}</Box>
    <Box style={{{{ background: '{TINT}', borderRadius: 8, padding: 24 }}}}>
      <Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>一个输入框，自动分流</Text>
      <Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 12, lineHeight: 1.55 }}}}>普通聊天、附件分析、企业知识、联网搜索、任务工具，不用先选模式。</Text>
    </Box>
    <Box style={{{{ flexDirection: 'row', gap: 10, alignItems: 'center' }}}}>{icon('check-circle', 20)}<Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>每条消息有状态，任务有进度</Text></Box>
  </Box>
</Box>
"""
slides["08.slide"] = content_slide("聊天与任务：随叫随应", "核心能力 / AGENT", 8, body)

# 09 技能
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 720, height: 440 }}}}>{img('skill_market.png', 720, 440)}</Box>
  <Box style={{{{ width: 400, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 48, fontWeight: 'bold', color: '{INK}', lineHeight: 1.15 }}}}>把公司的<br/>做法沉淀下来</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 16 }}}}>Skills 规定流程与口径，AI 照着做。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}><Box style={{{{ width: 36, height: 36, borderRadius: 18, background: '{ACCENT}', alignItems: 'center', justifyContent: 'center' }}}}><Text style={{{{ color: '{WHITE}', fontWeight: 'bold' }}}}>1</Text></Box><Text style={{{{ fontSize: 18 }}}}>没给数据，先追问</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}><Box style={{{{ width: 36, height: 36, borderRadius: 18, background: '{ACCENT}', alignItems: 'center', justifyContent: 'center' }}}}><Text style={{{{ color: '{WHITE}', fontWeight: 'bold' }}}}>2</Text></Box><Text style={{{{ fontSize: 18 }}}}>按企业模板与口径执行</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}><Box style={{{{ width: 36, height: 36, borderRadius: 18, background: '{ACCENT}', alignItems: 'center', justifyContent: 'center' }}}}><Text style={{{{ color: '{WHITE}', fontWeight: 'bold' }}}}>3</Text></Box><Text style={{{{ fontSize: 18 }}}}>不编数字，产出可复核</Text></Box>
    <Box style={{{{ height: 96, borderRadius: 8, overflow: 'hidden' }}}}>{img('analysis_chart.png', 400, 96)}</Box>
  </Box>
</Box>
"""
slides["09.slide"] = content_slide("技能：把公司的做法沉淀下来", "核心能力 / SKILLS", 9, body)

# 10 连接器
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 48, alignItems: 'center' }}}}>
  <Box style={{{{ width: 472, justifyContent: 'space-between', height: 400 }}}}>
    <Box><Text style={{{{ fontSize: 52, fontWeight: 'bold', color: '{INK}', lineHeight: 1.12 }}}}>AI 能调用<br/>企业已有工具</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16 }}}}>MCP 连接器是扩展机制。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('plus-circle', 24)}<Text style={{{{ fontSize: 18 }}}}>管理员上架到市场</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('check-circle', 24)}<Text style={{{{ fontSize: 18 }}}}>员工添加并启用后才会调用</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('shield', 24)}<Text style={{{{ fontSize: 18 }}}}>敏感动作执行前确认</Text></Box>
    <Text style={{{{ fontSize: 14, color: '{MUTED}', lineHeight: 1.4 }}}}>具体对接系统取决于企业部署的连接器，不承诺开箱打通所有 OA / ERP。</Text>
  </Box>
  <Box style={{{{ width: 640, height: 400, background: '{SURFACE}', borderRadius: 8, border: '1px solid {LINE}', padding: 20 }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 10, marginBottom: 16 }}}}>{icon('plug', 22)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>MCP 连接器市场</Text></Box>
    {img('connectors.png', 600, 310, 'cover')}
  </Box>
</Box>
"""
slides["10.slide"] = content_slide("连接器：连上企业已有的系统", "扩展能力 / CONNECTORS", 10, body)

# 11 定时任务
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 360, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold' }}}}>一句话创建</Text><Text style={{{{ fontFamily: '{LATIN}', fontSize: 92, fontWeight: 'bold', color: '{INK}', lineHeight: 1, marginTop: 12 }}}}>17:00</Text><Text style={{{{ fontSize: 22, color: '{MUTED}', marginTop: 12 }}}}>到点自动执行并通知</Text></Box>
    <Box style={{{{ background: '{TINT}', borderRadius: 8, padding: 20 }}}}><Text style={{{{ fontSize: 18, lineHeight: 1.55 }}}}>“每周一下午五点生成上周周报。”</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('clock', 22)}<Text style={{{{ fontSize: 18 }}}}>每日提醒、周期报表都能排</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('check-circle', 22)}<Text style={{{{ fontSize: 18 }}}}>结果进聊天，推送系统通知</Text></Box>
  </Box>
  <Box style={{{{ width: 760, height: 440 }}}}>{img('scheduled_tasks.png', 760, 440)}</Box>
</Box>
"""
slides["11.slide"] = content_slide("定时任务：到点自动干活", "自动化 / SCHEDULE", 11, body)

# 12 本地能力
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 48, alignItems: 'center' }}}}>
  <Box style={{{{ width: 600, height: 400, background: '{SURFACE}', borderRadius: 8, border: '1px solid {LINE}', padding: 32, position: 'relative' }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('desktop', 30)}<Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>员工自己的电脑</Text></Box>
    <Box style={{{{ height: 1, background: '{LINE}', marginTop: 24 }}}} />
    <Box style={{{{ flexDirection: 'row', gap: 20, marginTop: 28 }}}}>
      <Box style={{{{ width: 160, height: 130, background: '{TINT}', borderRadius: 8, padding: 20, alignItems: 'center', justifyContent: 'center' }}}}>{icon('folder', 36)}<Text style={{{{ fontSize: 18, marginTop: 14, fontWeight: 'bold' }}}}>工作区文件</Text></Box>
      <Box style={{{{ width: 160, height: 130, background: '{BG}', borderRadius: 8, padding: 20, alignItems: 'center', justifyContent: 'center' }}}}>{icon('cog', 36)}<Text style={{{{ fontSize: 18, marginTop: 14, fontWeight: 'bold' }}}}>系统命令</Text></Box>
      <Box style={{{{ width: 160, height: 130, background: '{BG}', borderRadius: 8, padding: 20, alignItems: 'center', justifyContent: 'center' }}}}>{icon('file', 36)}<Text style={{{{ fontSize: 18, marginTop: 14, fontWeight: 'bold' }}}}>附件解读</Text></Box>
    </Box>
    <Box style={{{{ marginTop: 28, background: '{DARK}', borderRadius: 8, padding: 18, flexDirection: 'row', alignItems: 'center', gap: 12 }}}}>{icon('shield', 22, ACCENT)}<Text style={{{{ fontSize: 18, color: '{WHITE}' }}}}>写文件、执行命令前，必须先确认</Text></Box>
  </Box>
  <Box style={{{{ width: 512, height: 400, justifyContent: 'space-between' }}}}>
    <Box><Text style={{{{ fontSize: 48, fontWeight: 'bold', lineHeight: 1.15 }}}}>经授权，<br/>才操作你的电脑</Text><Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 16 }}}}>本地能力逐项授权，员工自己决定开什么。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid #E7E1D9', paddingBottom: 18 }}}}><Text style={{{{ fontSize: 20 }}}}>读写工作区文件</Text>{toggle(True)}</Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid #E7E1D9', paddingBottom: 18 }}}}><Text style={{{{ fontSize: 20 }}}}>执行系统命令</Text>{toggle(False)}</Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', borderBottom: '1px solid #E7E1D9', paddingBottom: 18 }}}}><Text style={{{{ fontSize: 20 }}}}>访问工作区范围</Text>{toggle(True)}</Box>
    <Text style={{{{ fontSize: 14, color: '{MUTED}' }}}}>不要求安装开发环境，不乱翻整台电脑。</Text>
  </Box>
</Box>
"""
slides["12.slide"] = content_slide("本地能力：经授权才操作员工电脑", "安全边界 / LOCAL", 12, body)

# 13 模型自主
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 360, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 50, fontWeight: 'bold', lineHeight: 1.12 }}}}>企业自己<br/>决定用什么模型</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 16 }}}}>在线或私有化部署均可，系统不绑定厂商。</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('comment', 22)}<Text style={{{{ fontSize: 18 }}}}>对话模型</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('search', 22)}<Text style={{{{ fontSize: 18 }}}}>语义向量模型</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('chart-bar', 22)}<Text style={{{{ fontSize: 18 }}}}>重排序模型</Text></Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('microphone', 22)}<Text style={{{{ fontSize: 18 }}}}>语音识别模型</Text></Box>
    <Text style={{{{ fontSize: 14, color: '{MUTED}', lineHeight: 1.4 }}}}>Key 服务端加密存储、不回显；内部资料只走公司指定模型。</Text>
  </Box>
  <Box style={{{{ width: 760, height: 440 }}}}>{img('models.png', 760, 440)}</Box>
</Box>
"""
slides["13.slide"] = content_slide("模型自主：企业自己决定用什么模型", "企业级能力 / MODELS", 13, body)

# 14 管理与审计
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 32 }}}}>
  <Box style={{{{ width: 740, height: 440 }}}}>{img('audit.png', 740, 440)}</Box>
  <Box style={{{{ width: 388, height: 440, justifyContent: 'space-between' }}}}>
    <Box style={{{{ height: 220 }}}}>{img('usage.png', 388, 220)}</Box>
    <Box style={{{{ background: '{TINT}', borderRadius: 8, padding: 24 }}}}>
      <Text style={{{{ fontSize: 22, fontWeight: 'bold' }}}}>AI 不是黑箱</Text>
      <Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 12, lineHeight: 1.55 }}}}>问答可审计，操作有日志，用量可统计，低分回答可复盘。</Text>
    </Box>
    <Box style={{{{ flexDirection: 'row', gap: 12, alignItems: 'center' }}}}>{icon('eye', 22)}<Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>管理员查看审计本身也留痕</Text></Box>
  </Box>
</Box>
"""
slides["14.slide"] = content_slide("管理与审计：管得住，查得清", "企业级能力 / GOVERNANCE", 14, body)

# 15 组织权限
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 40 }}}}>
  <Box style={{{{ width: 400, justifyContent: 'space-between', padding: '8px 0' }}}}>
    <Box><Text style={{{{ fontSize: 48, fontWeight: 'bold', lineHeight: 1.15 }}}}>部门、角色、<br/>员工三层管理</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 16 }}}}>授权按角色走，调岗离职改角色即可。</Text></Box>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('users', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>部门</Text></Box>
    <Box style={{{{ width: 1, height: 28, background: '{LINE}', marginLeft: 12 }}}} />
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('user', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>角色</Text></Box>
    <Box style={{{{ width: 1, height: 28, background: '{LINE}', marginLeft: 12 }}}} />
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 14 }}}}>{icon('check-circle', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold' }}}}>员工权限自动跟随</Text></Box>
    <Text style={{{{ fontSize: 14, color: '{MUTED}', lineHeight: 1.4 }}}}>停用、恢复、唯一管理员保护等企业级细节齐全。</Text>
  </Box>
  <Box style={{{{ width: 720, height: 440 }}}}>{img('org.png', 720, 440)}</Box>
</Box>
"""
slides["15.slide"] = content_slide("组织与权限：授权按角色走", "企业级能力 / ORGANIZATION", 15, body)

# 16 三端形态
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', alignItems: 'center', gap: 48 }}}}>
  <Box style={{{{ width: 690 }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 10, marginBottom: 16 }}}}>{icon('desktop', 24)}<Text style={{{{ fontSize: 22, fontWeight: 'bold', color: '{WHITE}' }}}}>桌面客户端</Text><Box style={{{{ background: '{ACCENT}', borderRadius: 16, padding: '5px 12px' }}}}><Text style={{{{ fontSize: 14, color: '{WHITE}', fontWeight: 'bold' }}}}>当前交付</Text></Box></Box>
    <Box style={{{{ width: 690, height: 360, border: '10px solid #4A423C', borderRadius: 12, padding: 8, background: '{DARK2}' }}}}>{img('app_main.png', 654, 334, 'cover', "border: 'none'")}</Box>
    <Text style={{{{ fontSize: 16, color: '#C8BFB6', marginTop: 14 }}}}>Windows · macOS · Linux</Text>
  </Box>
  <Box style={{{{ width: 422, flexDirection: 'row', gap: 24 }}}}>
    <Box style={{{{ width: 210, alignItems: 'center' }}}}>
      <Box style={{{{ width: 198, height: 270, border: '2px solid #6E6259', borderRadius: 8, padding: 14 }}}}>
        <Box style={{{{ height: 18, background: '#3A342F', borderRadius: 4 }}}} />
        <Box style={{{{ height: 74, background: '#2B2622', borderRadius: 6, marginTop: 14 }}}} />
        <Box style={{{{ height: 12, background: '#3A342F', borderRadius: 4, marginTop: 18 }}}} />
        <Box style={{{{ height: 12, background: '#3A342F', borderRadius: 4, marginTop: 10, width: '80%' }}}} />
        <Box style={{{{ height: 12, background: '#3A342F', borderRadius: 4, marginTop: 10, width: '60%' }}}} />
      </Box>
      <Text style={{{{ fontSize: 20, color: '{WHITE}', marginTop: 18, fontWeight: 'bold' }}}}>浏览器网页端</Text><Text style={{{{ fontSize: 16, color: '{ACCENT}', marginTop: 8 }}}}>规划中</Text>
    </Box>
    <Box style={{{{ width: 188, alignItems: 'center' }}}}>
      <Box style={{{{ width: 150, height: 286, border: '2px solid #6E6259', borderRadius: 22, padding: 16 }}}}>
        <Box style={{{{ width: 50, height: 6, background: '#6E6259', borderRadius: 3, alignSelf: 'center' }}}} />
        <Box style={{{{ height: 72, background: '#2B2622', borderRadius: 8, marginTop: 20 }}}} />
        <Box style={{{{ height: 10, background: '#3A342F', borderRadius: 4, marginTop: 20 }}}} />
        <Box style={{{{ height: 10, background: '#3A342F', borderRadius: 4, marginTop: 10, width: '75%' }}}} />
        <Box style={{{{ height: 10, background: '#3A342F', borderRadius: 4, marginTop: 10, width: '55%' }}}} />
      </Box>
      <Text style={{{{ fontSize: 20, color: '{WHITE}', marginTop: 18, fontWeight: 'bold' }}}}>手机 App</Text><Text style={{{{ fontSize: 16, color: '{ACCENT}', marginTop: 8 }}}}>规划中</Text>
    </Box>
  </Box>
</Box>
"""
slides["16.slide"] = content_slide("桌面端先行，三端是方向", "产品形态 / ROADMAP", 16, body, dark=True)

# 17 部署方式
body = f"""
<Box style={{{{ width: '100%', height: '100%', border: '1px dashed #C9B8AA', borderRadius: 8, padding: 32, position: 'relative' }}}}>
  <Box style={{{{ position: 'absolute', top: 8, left: 32, background: '{BG}', padding: '0 12px', flexDirection: 'row', alignItems: 'center', gap: 8 }}}}>{icon('server', 18)}<Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold' }}}}>企业内网 / 自有服务器</Text></Box>
  <Box style={{{{ width: '100%', height: '100%', flexDirection: 'column', justifyContent: 'space-between' }}}}>
    <Box style={{{{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}}}>
      <Box style={{{{ width: 220, height: 92, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 18 }}}}>{icon('desktop', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 10 }}}}>桌面客户端</Text></Box>
      <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 8 }}}}>{icon('arrow-right', 24)}</Box>
      <Box style={{{{ width: 260, height: 92, background: '{TINT}', borderRadius: 8, padding: 18 }}}}>{icon('server', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 10 }}}}>主服务</Text></Box>
      <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 8 }}}}>{icon('arrow-right', 24)}</Box>
      <Box style={{{{ width: 260, height: 92, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 18 }}}}>{icon('database', 24)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 10 }}}}>模型服务</Text></Box>
    </Box>
    <Box style={{{{ height: 1, background: '{LINE}', width: '100%' }}}} />
    <Box style={{{{ flexDirection: 'row', gap: 20 }}}}>
      <Box style={{{{ flex: 1, height: 118, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 20 }}}}>{icon('folder', 26)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 12 }}}}>资料库</Text><Text style={{{{ fontSize: 16, color: '{MUTED}', marginTop: 6 }}}}>原始文件与解析结果</Text></Box>
      <Box style={{{{ flex: 1, height: 118, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 20 }}}}>{icon('file', 26)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 12 }}}}>独立解析服务</Text><Text style={{{{ fontSize: 16, color: '{MUTED}', marginTop: 6 }}}}>文档、表格、图片</Text></Box>
      <Box style={{{{ flex: 1, height: 118, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 20 }}}}>{icon('search', 26)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 12 }}}}>向量与图谱检索</Text><Text style={{{{ fontSize: 16, color: '{MUTED}', marginTop: 6 }}}}>权限过滤后进入模型</Text></Box>
      <Box style={{{{ flex: 1, height: 118, background: '{SURFACE}', border: '1px solid {LINE}', borderRadius: 8, padding: 20 }}}}>{icon('database', 26)}<Text style={{{{ fontSize: 20, fontWeight: 'bold', marginTop: 12 }}}}>数据存储</Text><Text style={{{{ fontSize: 16, color: '{MUTED}', marginTop: 6 }}}}>业务数据与审计日志</Text></Box>
    </Box>
    <Box style={{{{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}}}>
      <Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>无 GPU：小文件解析 + 在线模型降级运行</Text>
      <Text style={{{{ fontSize: 16, color: '{MUTED}' }}}}>有 GPU：私有化全栈跑通</Text>
      <Box style={{{{ flexDirection: 'row', alignItems: 'center', gap: 8 }}}}>{icon('check-circle', 18)}<Text style={{{{ fontSize: 16, color: '{INK}' }}}}>版本锁定 · 升级可控 · 代码可审计</Text></Box>
    </Box>
  </Box>
</Box>
"""
slides["17.slide"] = content_slide("部署方式：模型与数据都在企业边界内", "技术底座 / DEPLOYMENT", 17, body)

# 18 适合谁
rows = [
    ("file", "制度流程多的企业", "知识问答先行", True),
    ("cog", "手册图纸多的制造企业", "解析与引用", False),
    ("chart-line", "报表周报多的团队", "技能与定时任务", False),
    ("shield", "对数据敏感的企业", "私有化部署", False),
]
row_html = ""
for i, (ic, title, value, hi) in enumerate(rows):
    bg = TINT if hi else SURFACE
    border = "none" if hi else f"1px solid {LINE}"
    row_html += f"""<Box style={{{{ width: '100%', height: 88, background: '{bg}', border: '{border}', borderRadius: 8, padding: '0 28px', flexDirection: 'row', alignItems: 'center', gap: 24 }}}}>{icon(ic, 30, ACCENT_DEEP if hi else ACCENT)}<Text style={{{{ width: 420, fontSize: 22, fontWeight: 'bold' }}}}>{title}</Text><Text style={{{{ fontSize: 18, color: '{MUTED}' }}}}>{value}</Text><Box style={{{{ flex: 1 }}}} /><Text style={{{{ fontFamily: '{LATIN}', fontSize: 20, color: '{ACCENT}', fontWeight: 'bold' }}}}>0{i+1}</Text></Box>"""
body = f"""<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 48 }}}}>
  <Box style={{{{ width: 330, justifyContent: 'center' }}}}>
    <Text style={{{{ fontSize: 56, fontWeight: 'bold', lineHeight: 1.15 }}}}>有资料、<br/>有保密要求、<br/>想提效</Text>
    <Text style={{{{ fontSize: 20, color: '{MUTED}', marginTop: 24, lineHeight: 1.55 }}}}>中小企业可以从一个部门、一批常用资料开始。</Text>
  </Box>
  <Box style={{{{ width: 782, height: 440, justifyContent: 'space-between' }}}}>{row_html}</Box>
</Box>"""
slides["18.slide"] = content_slide("适合谁：有内部资料、有保密要求的企业", "应用场景 / FIT", 18, body)

# 19 路线图
body = f"""
<Box style={{{{ width: '100%', height: '100%', flexDirection: 'column', justifyContent: 'center' }}}}>
  <Box style={{{{ width: '100%', height: 2, background: '{LINE}', position: 'relative' }}}} />
  <Box style={{{{ width: '100%', flexDirection: 'row', gap: 32, marginTop: 24 }}}}>
    <Box style={{{{ width: 360, height: 330, flexDirection: 'column' }}}}>
      <Box style={{{{ width: 28, height: 28, borderRadius: 14, background: '{ACCENT}', border: '4px solid {BG}' }}}} />
      <Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold', marginTop: 28 }}}}>现在</Text>
      <Text style={{{{ fontSize: 28, fontWeight: 'bold', marginTop: 10 }}}}>把核心能力做扎实</Text>
      <Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 18, lineHeight: 1.65 }}}}>桌面端<br/>知识问答与文件解析<br/>技能、连接器、自动化<br/>管理审计</Text>
    </Box>
    <Box style={{{{ width: 360, height: 330, flexDirection: 'column' }}}}>
      <Box style={{{{ width: 28, height: 28, borderRadius: 14, background: '{ACCENT_DEEP}', border: '4px solid {BG}' }}}} />
      <Text style={{{{ fontSize: 16, color: '{ACCENT_DEEP}', fontWeight: 'bold', marginTop: 28 }}}}>下一步</Text>
      <Text style={{{{ fontSize: 28, fontWeight: 'bold', marginTop: 10 }}}}>完善多端与协作</Text>
      <Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 18, lineHeight: 1.65 }}}}>浏览器网页端<br/>手机 App 端<br/>分享与协作能力</Text>
    </Box>
    <Box style={{{{ width: 376, height: 330, border: '1px dashed #C9B8AA', borderRadius: 8, padding: 24, flexDirection: 'column' }}}}>
      <Box style={{{{ width: 28, height: 28, borderRadius: 14, background: '{BG}', border: '2px solid #C9B8AA' }}}} />
      <Text style={{{{ fontSize: 16, color: '{MUTED}', fontWeight: 'bold', marginTop: 28 }}}}>后期探索</Text>
      <Text style={{{{ fontSize: 28, fontWeight: 'bold', marginTop: 10 }}}}>数据问答与跨系统聚合</Text>
      <Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 18, lineHeight: 1.65 }}}}>ChatBI<br/>跨系统数据聚合<br/><span style={{{{ fontSize: 14, color: '{MUTED}' }}}}>需语义目录与对账，不承诺接上就准</span></Text>
    </Box>
  </Box>
</Box>
"""
slides["19.slide"] = content_slide("路线图：先把核心能力做扎实", "产品路线 / ROADMAP", 19, body)

# 20 为什么选
claims = [
    ("01", "数据不出企业", "资料与模型都在企业内"),
    ("02", "回答带出处", "没依据不编造"),
    ("03", "权限管得住", "前置过滤 + 全程审计"),
    ("04", "代码看得见", "可审查、可二次开发"),
]
claim_html = ""
for num, title, desc in claims:
    claim_html += f"""<Box style={{{{ width: '100%', flexDirection: 'row', alignItems: 'center', borderBottom: '1px solid #3A342F', padding: '18px 0' }}}}><Text style={{{{ fontFamily: '{LATIN}', fontSize: 20, color: '{ACCENT}', width: 64 }}}}>{num}</Text><Text style={{{{ fontSize: 34, fontWeight: 'bold', color: '{WHITE}', width: 360 }}}}>{title}</Text><Text style={{{{ fontSize: 18, color: '#C8BFB6' }}}}>{desc}</Text></Box>"""
body = f"""<Box style={{{{ width: '100%', height: '100%', flexDirection: 'row', gap: 56, alignItems: 'center' }}}}>
  <Box style={{{{ width: 300 }}}}><Text style={{{{ fontSize: 58, fontWeight: 'bold', color: '{WHITE}', lineHeight: 1.18 }}}}>四个<br/>记忆点</Text><Box style={{{{ width: 64, height: 5, background: '{ACCENT}', marginTop: 28, borderRadius: 2 }}}} /></Box>
  <Box style={{{{ width: 804 }}}}>{claim_html}</Box>
</Box>"""
slides["20.slide"] = content_slide("为什么选随应AI", "价值收束 / WHY SAVAWORK", 20, body, dark=True)

# 21 行动号召
steps = [
    ("1", "选一个部门", "导入一批常用资料", "folder"),
    ("2", "用真实问题验收", "引用准确率与权限", "search"),
    ("3", "逐步推广", "扩展全公司与更多技能", "arrow-right"),
]
step_html = ""
for i, (num, title, desc, ic) in enumerate(steps):
    step_html += f"""<Box style={{{{ width: 336, height: 240, background: '{WHITE}', borderRadius: 8, padding: 24, justifyContent: 'space-between' }}}}>
      <Box style={{{{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}}}><Text style={{{{ fontFamily: '{LATIN}', fontSize: 56, fontWeight: 'bold', color: '{ACCENT}', lineHeight: 1 }}}}>{num}</Text>{icon(ic, 34, ACCENT_DEEP)}</Box>
      <Box><Text style={{{{ fontSize: 26, fontWeight: 'bold', color: '{INK}' }}}}>{title}</Text><Text style={{{{ fontSize: 18, color: '{MUTED}', marginTop: 12, lineHeight: 1.5 }}}}>{desc}</Text></Box>
    </Box>"""
    if i < 2:
        step_html += f"""<Box style={{{{ width: 40, alignItems: 'center', justifyContent: 'center' }}}}>{icon('arrow-right', 26, WHITE)}</Box>"""
body = f"""<Box style={{{{ width: '100%', height: '100%', background: '{ACCENT}', borderRadius: 8, padding: 32, flexDirection: 'column', justifyContent: 'center' }}}}>
  <Text style={{{{ fontSize: 40, fontWeight: 'bold', color: '{WHITE}', lineHeight: 1.2 }}}}>从一份资料、一个部门开始试点</Text>
  <Text style={{{{ fontSize: 18, color: '{WHITE}', marginTop: 12 }}}}>低门槛开始，用真实业务问题验收，再逐步扩大。</Text>
  <Box style={{{{ flexDirection: 'row', alignItems: 'center', marginTop: 24 }}}}>{step_html}</Box>
</Box>"""
slides["21.slide"] = content_slide("行动号召：从一个部门开始试点", "下一步 / GET STARTED", 21, body)

# 22 结尾
slides["22.slide"] = f"""<Slide style={{{{ width: '1280px', height: '720px', padding: 0, background: '{DARK}', fontFamily: '{FONT}', eaFontFamily: '{FONT}' }}}}>
  <Box style={{{{ position: 'absolute', top: 0, left: 0, width: 1280, height: 720, background: 'linear-gradient(135deg, #171412 0%, #24201D 62%, #B9430D 130%)' }}}} />
  <Box style={{{{ width: '100%', height: '100%', alignItems: 'center', justifyContent: 'center', position: 'relative' }}}}>
    <Text style={{{{ fontFamily: '{LATIN}', eaFontFamily: '{LATIN}', fontSize: 116, fontWeight: 'bold', color: '{ACCENT}', letterSpacing: -6, lineHeight: 1 }}}}>SW</Text>
    <Text style={{{{ fontSize: 58, fontWeight: 'bold', color: '{WHITE}', marginTop: 28 }}}}>随叫随应，事事有回应</Text>
    <Text style={{{{ fontSize: 22, color: '#D8D0C8', marginTop: 20 }}}}>随应AI SavaWork</Text>
    <Box style={{{{ width: 72, height: 4, background: '{ACCENT}', marginTop: 36, borderRadius: 2 }}}} />
    <Text style={{{{ fontFamily: '{LATIN}', fontSize: 28, fontWeight: 'bold', color: '{WHITE}', marginTop: 32, letterSpacing: 2 }}}}>Q&amp;A</Text>
  </Box>
</Slide>
"""

for name, source in slides.items():
    (SLIDES / name).write_text(source, encoding="utf-8")

print(f"Wrote {len(slides)} slide sources to {SLIDES}")

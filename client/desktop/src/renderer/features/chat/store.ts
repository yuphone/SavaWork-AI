/**
 * 聊天 / 任务 store：管理会话列表、当前会话、消息流与流式生成状态。
 *
 * 当前为演示实现：会话与历史消息是内置样例数据，发送后按关键词匹配出
 * 预置回答，再用定时器逐字吐出模拟流式输出。正式版接入服务端后，
 * 这里应改为调用接口拉会话/消息、订阅 SSE 流式回答，
 * 对外暴露的状态与 action 接口尽量保持不变，页面层无需改动。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { i18n } from '@/i18n'

/** 会话列表中的一条会话（聊天或任务），左侧列表与当前会话切换都以它为单位。 */
export interface Conv {
  /** 会话唯一标识；演示数据为 c1~c5，新建会话用时间戳生成，列表渲染与选中态都靠它对齐。 */
  id: string
  /** 会话类型：「聊天」为随问随答，「任务」为多 Agent 执行并交付，决定输入框与任务状态条的形态。 */
  kind: '聊天' | '任务'
  /** 会话标题，显示在左侧列表；新建时为占位名，用户可双击重命名。 */
  title: string
  /** 最近活跃时间的展示文案（如「今天 14:32:08」「刚刚」），仅用于列表显示，不参与排序。 */
  time: string
}
/** 消息流中的一条消息，用户提问与 AI 回答共用同一结构，靠 who 区分左右气泡。 */
export interface Msg {
  /** 消息唯一标识，消息列表渲染的 key；由模块级自增序号 seq 分配。 */
  id: number
  /** 发送方：me 为当前用户，ai 为随应AI，决定气泡方向、头像与底部操作区。 */
  who: 'me' | 'ai'
  /** 发送方显示名（「我」/「随应AI」），显示在气泡上方。 */
  name: string
  /** 消息正文；AI 回答生成中会被定时器逐字追加，生成结束即为完整回答。 */
  text: string
  /** 回答出处/来源说明（如引用文件页码、联网来源）；有值时气泡下方显示出处并出现评分行，无值不显示。 */
  src?: string
  /** 特殊消息类型：apply 为无权限需申请（气泡内带一键申请按钮），modelerr 为模型超时（带重试/切换模型按钮）；普通消息不设。 */
  kind?: 'apply' | 'modelerr'
  /** 用户对该回答的评分（0~10 分）；未评分时不设，评分行据此高亮已选分数。 */
  rating?: number
}
/** 消息 id 自增序号，模块级共享，保证同一会话内每条消息 id 不重复。 */
let seq = 1
/**
 * 构造一条消息的快捷函数，统一分配 id 并按发送方填显示名。
 * @param who 发送方：me 为用户，ai 为随应AI。
 * @param text 消息正文；AI 流式回答先传空串，之后逐字填充。
 * @param src 可选的出处说明，传入才写入消息（不传则消息无 src 字段）。
 * @returns 组装好的 Msg 对象。
 */
const m = (who: 'me' | 'ai', text: string, src?: string): Msg => ({
  id: seq++,
  who,
  // 显示名按创建时的当前语言取词；页面展示层另按 who 映射，切换语言后也随之变化
  name: who === 'me' ? i18n.global.t('chat.meName') : i18n.global.t('chat.aiName'),
  text,
  ...(src ? { src } : {}),
})

/**
 * 按会话类型与标题生成演示用的历史消息，打开已有会话时填充消息流。
 * 靠标题关键词区分场景（会议纪要、创始人、年假等），未命中时回落到报销咨询样例。
 * @param kind 会话类型：「聊天」或「任务」。
 * @param title 会话标题，用于匹配预置场景。
 * @returns 该会话的历史消息数组（每次调用重新生成，id 重新分配）。
 */
function demoMessages(kind: string, title: string): Msg[] {
  if (kind === '任务' && title.includes('会议纪要'))
    return [
      m('me', '帮我把昨天的产品评审会录音整理成会议纪要，待办单独列出来。'),
      m(
        'ai',
        '好的，我先拆一下这个任务：\n① 转写会议录音\n② 提炼议题与结论\n③ 提取待办事项和负责人\n④ 生成纪要文档',
        '状态：执行中 · 主 Agent 调度 2 个子 Agent 协作',
      ),
      m(
        'ai',
        '任务完成 ✅\n交付物：产品评审会纪要.md（已保存到工作区）\n结论：新版首页方案通过；待办 4 项，已标注负责人和截止时间。',
        '事事有回应：状态、过程、交付物都在这里',
      ),
    ]
  if (kind === '任务')
    return [
      m('me', '帮我把上季度的销售数据整理成汇总表，再做一页汇报要点。'),
      m(
        'ai',
        '好的，我先拆一下这个任务：\n① 读取销售数据（工作区内）\n② 按月份和产品线汇总\n③ 生成汇总表文件\n④ 提炼一页汇报要点',
        '状态：执行中 · 主 Agent 调度 2 个子 Agent 协作',
      ),
      m(
        'ai',
        '处理进度：\n✓ 数据整理完成：读取《销售数据.xlsx》1,248 条记录，已按月份和产品线汇总\n✓ 文档生成完成：汇总表和汇报要点已生成',
      ),
      m(
        'ai',
        '任务完成 ✅\n交付物：上季度销售汇总.xlsx、汇报要点.md（已保存到工作区）\n要点：总销售额环比 +12%，华东区增长最快，A 产品线占比最高。',
        '事事有回应：状态、过程、交付物都在这里',
      ),
    ]
  if (title.includes('创始人'))
    return [
      m('me', '我们公司的创始人是谁？'),
      m(
        'ai',
        '公司创始人是王建国先生，2015 年创办公司，现任董事长。',
        '出处：《公司简介.pdf》第 1 页 · 确定性问题，可读缓存加速',
      ),
    ]
  if (title.includes('年假'))
    return [
      m('me', '年假怎么申请？需要提前多久？'),
      m(
        'ai',
        '年假在 OA 系统里提交申请，直属领导审批即可；连续休 3 天以上需提前一周申请。您今年还剩 6 天年假。',
        '出处：《考勤制度.docx》第 4 页',
      ),
    ]
  return [
    m('me', '公司报销流程是什么？单笔超过 5000 元怎么办？'),
    m(
      'ai',
      '报销流程：1）填写报销单并附发票；2）直属领导审批；3）财务复核；4）每月 15 日统一打款。\n单笔超过 5000 元，需要部门负责人加签后才能进入财务复核。',
      '出处：《报销制度.docx》第 2 页',
    ),
    m('me', '那发票丢了能报吗？'),
    m(
      'ai',
      '制度里没有写发票丢失的处理办法，我不能编造。建议您问财务同事确认，或者我帮您把问题转给财务。',
      '查不到时明确说明，不编造',
    ),
  ]
}

export const useChatStore = defineStore('chat', () => {
  /** 全部会话列表（聊天与任务混排，左侧列表再按 kind 分组展示）；初始为 5 条演示会话，新建会话插到最前。 */
  const convs = ref<Conv[]>([
    { id: 'c1', kind: '聊天', title: '报销流程咨询', time: '今天 14:32:08' },
    { id: 'c2', kind: '任务', title: '上季度销售汇总', time: '今天 11:05:41' },
    { id: 'c3', kind: '聊天', title: '公司创始人是谁', time: '昨天 16:20:35' },
    { id: 'c4', kind: '任务', title: '整理会议纪要', time: '昨天 10:08:12' },
    { id: 'c5', kind: '聊天', title: '年假怎么申请', time: '2026-12-21 09:15:42' },
  ])
  /** 当前打开的会话 id，左侧列表据此高亮选中项；初始选中第一条演示会话。 */
  const currentId = ref('c1')
  /** 当前会话模式（随当前会话的 kind 切换）：决定顶栏标语、输入框占位文案与任务状态条是否显示。 */
  const mode = ref<'聊天' | '任务'>('聊天')
  /** 当前会话的消息流，按发送顺序排列；切换会话时整体替换，发送时在末尾追加。 */
  const messages = ref<Msg[]>([])
  /** 是否显示欢迎区（问候语+快捷问题）；空会话时为 true，一旦有消息或打开已有会话即隐藏。 */
  const showWelcome = ref(true)
  /** AI 是否正在流式生成回答；为 true 时输入框出现「停止生成」，且未出字的新回答不显示底部操作区。 */
  const generating = ref(false)
  /** 最近一次发送的问题原文，供「重新生成」与模型超时重试时原样重发。 */
  const lastQ = ref('')
  /** 流式输出的定时器句柄；生成中持有，停止/完成时清除并置空，避免多条回答同时吐字。 */
  let timer: ReturnType<typeof setInterval> | undefined

  /**
   * 打开一条已有会话：切换选中态与模式，并载入该会话的历史消息。
   * @param c 被点击的会话对象（来自左侧列表）。
   */
  function openConv(c: Conv): void {
    currentId.value = c.id
    mode.value = c.kind
    showWelcome.value = false
    messages.value = demoMessages(c.kind, c.title)
  }
  /**
   * 新建一条空会话并立即打开：插入列表最前，消息清空并回到欢迎区。
   * @param kind 新会话类型：「聊天」或「任务」，决定占位标题与当前模式。
   */
  function newConv(kind: '聊天' | '任务'): void {
    /** 新建的会话对象；id 用当前时间戳保证不与演示数据重复，时间为「刚刚」。 */
    const c: Conv = {
      id: `c${Date.now()}`,
      kind,
      // 默认标题与相对时间是界面生成的文案，按新建时的当前语言取词；标题之后即用户数据可重命名
      title:
        kind === '任务' ? i18n.global.t('chat.newTaskTitle') : i18n.global.t('chat.newChatTitle'),
      time: i18n.global.t('chat.justNow'),
    }
    convs.value.unshift(c)
    currentId.value = c.id
    mode.value = kind
    messages.value = []
    showWelcome.value = true
  }
  /** 往当前消息流追加一条自动化定时任务的执行结果通知（演示：每日销售汇总），并隐藏欢迎区。 */
  function pushAutoMsg(): void {
    showWelcome.value = false
    // 系统通知句式按当前语言取词（其中的演示数字随句式一并维护在语言包）
    messages.value.push(
      m('ai', i18n.global.t('chat.autoTaskMsg'), i18n.global.t('chat.autoTaskSrc')),
    )
  }
  /** 停止流式生成：清掉吐字定时器并复位生成状态；已吐出的部分回答保留在消息中。 */
  function stopGen(): void {
    if (timer) clearInterval(timer)
    timer = undefined
    generating.value = false
  }
  /**
   * 发送一条问题并生成回答（演示实现）：
   * 先把问题（含附件名）追加进消息流，再按关键词与选项匹配预置回答，
   * 最后用定时器每 24ms 吐 3 个字模拟流式输出，吐完才补上出处与特殊类型标记。
   * 匹配顺序即优先级：模型超时 > 需联网未开智能搜索 > 天气 > 无权限 > 已知知识 > 需澄清 > 兜底。
   * @param q 问题原文（输入框已去首尾空格）。
   * @param opts 本次发送的选项：web 是否选中智能搜索（联网），deep 是否选中深度思考，attachments 附件文件名列表。
   */
  function send(q: string, opts: { web: boolean; deep: boolean; attachments: string[] }): void {
    lastQ.value = q
    showWelcome.value = false
    messages.value.push(
      m(
        'me',
        q +
          (opts.attachments.length
            ? i18n.global.t('chat.attachmentsSuffix', {
                names: opts.attachments.join(i18n.global.t('chat.attachmentSep')),
              })
            : ''),
      ),
    )
    /** 匹配出的完整回答正文，流式吐字的数据源。 */
    let ans: string
    /** 回答出处说明，生成结束后才写入消息，避免吐字途中先露出出处。 */
    let src = ''
    /** 回答的特殊类型（申请权限/模型超时），生成结束后才写入消息以便按钮随完整回答出现。 */
    let kind: Msg['kind']
    if (/模型连不上|超时|timed out|timeout/i.test(q)) {
      ans = '模型响应超时，已停止等待。您可以重试，或切换其他模型。'
      kind = 'modelerr'
    } else if (/天气|新闻|股票|路况|weather|news|stock|traffic/i.test(q) && !opts.web)
      ans =
        '这个问题需要实时信息，当前未选中智能搜索、不能联网。请先选中下方「智能搜索」，我再继续为您处理。'
    else if (/天气|weather/i.test(q)) {
      ans = '今天多云，18–26℃，适合出行。（联网实时数据，原型演示）'
      src = '来源：联网搜索结果链接'
    } else if (/财务报表|financial report/i.test(q)) {
      ans = '当前该信息您没有权限读取，您可以先向管理员进行权限申请。'
      kind = 'apply'
    } else if (/创始人|founder|founded/i.test(q)) {
      ans =
        '我们公司的创始人是王建国，2015 年创办公司，现任董事长。（确定性问题，可读缓存快速回答）'
      src = '出处：《公司简介.pdf》第 1 页'
    } else if (/报销|reimburs/i.test(q)) {
      ans =
        '报销流程：1）填写报销单并附发票；2）直属领导审批；3）财务复核；4）每月 15 日统一打款。单笔超过 5000 元需部门负责人加签。'
      src = '出处：《报销制度.docx》第 2 页'
    } else if (/订单|退换|order|return/i.test(q))
      ans =
        '我先帮您确认一下：您说的是哪一笔订单？可以告诉我订单号，或者从最近订单里选：1）上周的办公用品订单；2）本月的设备订单。'
    else {
      ans =
        '已收到。我先在您有权限的内部资料里检索；如果查不到，我会明确告诉您，不会编造。' +
        (opts.deep ? '（深度思考模式）' : '')
      src = '出处：企业资料库检索结果'
    }
    /** 占位 AI 消息：先以空正文入列，定时器往它的 text 里逐字填充，页面靠响应式自动刷新。 */
    const ai = m('ai', '')
    messages.value.push(ai)
    generating.value = true
    /** 已吐出的字符数，定时器每拍加 3，直到覆盖完整回答。 */
    let i = 0
    timer = setInterval(() => {
      i += 3
      ai.text = ans.slice(0, i)
      if (i >= ans.length) {
        stopGen()
        if (src) ai.src = src
        if (kind) ai.kind = kind
      }
    }, 24)
  }
  return {
    convs,
    currentId,
    mode,
    messages,
    showWelcome,
    generating,
    lastQ,
    openConv,
    newConv,
    pushAutoMsg,
    stopGen,
    send,
  }
})

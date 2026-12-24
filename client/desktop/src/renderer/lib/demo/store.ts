/**
 * 演示数据层（Pinia store）：在正式服务端接口接通前，用本地内存数据
 * 撑起全部页面的演示与评审——聊天、资料库、审批、审计、自动化等状态都在这里。
 * 数据为写死的示例（人名、文档、时间均为演示内容），交互只改内存、不落盘、
 * 刷新即还原；正式接口接入后由 lib/api 的 REST 调用逐项替换，
 * 页面组件只认这里暴露的字段名，不感知数据来源。
 *
 * 国际化约定：演示数据本身（人名、文档名、消息正文、模型名等）保持中文不译；
 * 状态类枚举值（待审批/已入库/在职等）被多处逻辑按中文比较，数据值同样不改，
 * 其译文维护在 i18n 语言包的 demo 命名空间，展示层按值映射取词。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { nowStamp } from '@/lib/format'

/** 可选模型条目：模型选择器与管理页模型列表共用。 */
export interface ModelItem {
  /** 模型显示名，也是 currentModel 选中态的比对键。 */
  name: string
  /** 接入方式说明，如「私有化部署」或「OpenAI 协议」，仅作展示。 */
  proto: string
  /** 模型服务地址；公司私有模型写「公司服务器」表示走企业内网、不填公网地址。 */
  url: string
}

/** 一条权限申请：员工申请查看无权文档，管理员在审批列表处理。 */
export interface ApplyItem {
  /** 申请人姓名。 */
  who: string
  /** 申请人所属部门/角色，帮管理员判断申请是否合理。 */
  dept: string
  /** 申请查看的目标文档，带书名号的展示文本。 */
  target: string
  /** 申请理由，申请人填写、管理员审批时查看。 */
  reason: string
  /** 申请提交时间，展示文本（年月日 时分）。 */
  time: string
  /** 审批状态展示文本：待审批 / 已批准（可带有效期）/ 已驳回；pendingCount 按「待审批」计数。 */
  status: string
}

/** 企业资料库中的一份文档：管理员维护可见范围，入库后供知识问答检索。 */
export interface LibItem {
  /** 文档文件名（含扩展名），列表与引用出处中展示。 */
  name: string
  /** 文档类型展示名，如 PDF、Word、Excel，决定图标。 */
  type: string
  /** 可见范围：全公司 / 某部门 / 仅管理员等，权限过滤以此为准（演示为文本）。 */
  scope: string
  /** 入库处理状态展示文本：已入库 / 处理中 / 处理失败（含原因），带状态图标前缀。 */
  state: string
}

/** 员工名册条目：管理员维护角色与在职状态，角色决定资料可见范围。 */
export interface StaffItem {
  /** 员工姓名。 */
  name: string
  /** 员工邮箱，账号标识，离职停用等操作以此定位。 */
  email: string
  /** 所属角色/部门名，取值来自 roles 列表。 */
  role: string
  /** 账号状态展示文本，如「在职」；离职后变为停用并收回权限。 */
  status: string
}

/** 一条自动化任务：按周期自动执行的例行工作（如每日汇总、周报草稿）。 */
export interface AutoItem {
  /** 任务名称，列表展示。 */
  name: string
  /** 执行周期与时刻的展示文本，如「每天 09:00」。 */
  time: string
  /** 是否启用；关闭后保留配置但不再按周期执行。 */
  on: boolean
}

/** 一条低分回答记录：员工评分偏低的 AI 回答，供管理员复盘补知识。 */
export interface LowItem {
  /** 提问员工姓名。 */
  who: string
  /** 原始问题文本。 */
  q: string
  /** 当时 AI 给出的回答摘要，帮管理员判断是知识缺失还是答错。 */
  ans: string
  /** 员工评分（分值越低越不满意），列表按此筛选/排序。 */
  score: number
  /** 提问日期（年月日），按日筛选复盘范围时用。 */
  date: string
  /** 提问完整时间（年月日 时分），列表展示。 */
  time: string
  /** 管理员是否已补充知识处理过；未处理时省略，处理后置 true 并移出待办。 */
  supplemented?: boolean
}

/**
 * 演示 store 本体：组合式写法，ref 即 state、computed 即 getter、普通函数即 action，
 * 最后 return 的成员才对外暴露；未 return 的（如 toastTimer）为 store 内部私有。
 */
export const useDemoStore = defineStore('demo', () => {
  /** 左侧主菜单是否收起为窄图标列；标题栏的收起/展开按钮切换它，全局布局共用。 */
  const sidebarMini = ref(false)
  /** 全局轻提示（toast）当前文案；为空串表示不显示，由 toast() 写入并自动清空。 */
  const toastText = ref('')
  /** toast 自动消失的定时器句柄；新提示到来时先清掉旧定时器，避免旧计时提前关掉新提示。 */
  let toastTimer: ReturnType<typeof setTimeout> | undefined
  /**
   * 弹出一条全局轻提示，2.6 秒后自动消失；连续调用以最后一条为准、重新计时。
   * @param t 提示文案，如操作成功/失败的简短反馈。
   */
  function toast(t: string): void {
    toastText.value = t
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => (toastText.value = ''), 2600)
  }

  /** 可选模型列表：首项为公司私有模型，其余为公网模型示例，供模型选择与管理页展示。 */
  const models = ref<ModelItem[]>([
    { name: '公司私有模型', proto: '私有化部署', url: '公司服务器' },
    { name: 'DeepSeek', proto: 'OpenAI 协议', url: 'https://api.deepseek.com' },
    { name: 'Qwen', proto: 'OpenAI 协议', url: 'https://dashscope.aliyuncs.com' },
    { name: 'GPT（API）', proto: 'OpenAI 协议', url: 'https://api.openai.com' },
  ])
  /** 当前选中的模型名（与 models 中某项的 name 对应）；默认公司私有模型，体现数据不出企业。 */
  const currentModel = ref('公司私有模型')

  /** 角色列表：部门与职级混合的权限分组，资料可见范围与员工归属都从中取值。 */
  const roles = ref(['销售部', '财务部', '人事部', '高管', '普通员工'])
  /**
   * 员工名册演示数据：原始写法为 [姓名, 邮箱, 角色] 三元组数组，
   * map 时补齐 status 为「在职」，凑成 StaffItem；用三元组只是让演示数据紧凑易改。
   * 非空断言（name! 等）因三元组解构类型推断可能为 undefined，实际每行都齐全。
   */
  const staff = ref<StaffItem[]>(
    [
      ['张伟', 'zhangwei@company.com', '销售部'],
      ['李娜', 'lina@company.com', '人事部'],
      ['王强', 'wangqiang@company.com', '销售部'],
      ['赵敏', 'zhaomin@company.com', '财务部'],
      ['刘洋', 'liuyang@company.com', '普通员工'],
      ['陈静', 'chenjing@company.com', '财务部'],
      ['杨帆', 'yangfan@company.com', '销售部'],
      ['周杰', 'zhoujie@company.com', '普通员工'],
      ['吴磊', 'wulei@company.com', '人事部'],
      ['郑爽', 'zhengshuang@company.com', '普通员工'],
      ['孙鹏', 'sunpeng@company.com', '销售部'],
      ['胡雪', 'huxue@company.com', '普通员工'],
    ].map(([name, email, role]) => ({ name: name!, email: email!, role: role!, status: '在职' })),
  )

  /**
   * 企业资料库演示数据：原始写法为 [文件名, 类型, 可见范围, 入库状态] 四元组数组，
   * map 成 LibItem；特意混入处理中、处理失败与不同可见范围，
   * 让资料库页的状态展示与权限范围在演示时一次看全。
   */
  const library = ref<LibItem[]>(
    [
      ['员工手册.pdf', 'PDF', '全公司', '✅ 已入库'],
      ['报销制度.docx', 'Word', '全公司', '✅ 已入库'],
      ['销售数据.xlsx', 'Excel', '销售部', '✅ 已入库'],
      ['财务报表.pdf', 'PDF', '财务部 / 高管', '✅ 已入库'],
      ['考勤制度.docx', 'Word', '全公司', '✅ 已入库'],
      ['公司简介.pdf', 'PDF', '全公司', '✅ 已入库'],
      ['产品手册.pdf', 'PDF', '全公司', '✅ 已入库'],
      ['客户名单.xlsx', 'Excel', '销售部', '✅ 已入库'],
      ['劳动合同模板.docx', 'Word', '人事部', '✅ 已入库'],
      ['Q3经营分析.pptx', 'PPT', '高管', '✅ 已入库'],
      ['入职培训.md', 'Markdown', '全公司', '✅ 已入库'],
      ['采购流程.docx', 'Word', '普通员工', '⏳ 处理中'],
      ['品牌规范.pdf', 'PDF', '销售部', '✅ 已入库'],
      ['服务器运维手册.md', 'Markdown', '普通员工', '✅ 已入库'],
      ['薪酬制度.pdf', 'PDF', '人事部 / 高管', '✅ 已入库'],
      ['会议室使用说明.txt', 'TXT', '全公司', '✅ 已入库'],
      ['年度预算.xlsx', 'Excel', '财务部 / 高管', '✅ 已入库'],
      ['销售话术.docx', 'Word', '销售部', '✅ 已入库'],
      ['数据安全规范.pdf', 'PDF', '全公司', '✅ 已入库'],
      ['供应商合同.pdf', 'PDF', '仅管理员', '✅ 已入库'],
      ['培训课程表.xlsx', 'Excel', '全公司', '✅ 已入库'],
      ['出差标准.docx', 'Word', '全公司', '✅ 已入库'],
      ['产品路线图.pptx', 'PPT', '普通员工', '⏳ 处理中'],
      ['旧版合同扫描件.pdf', 'PDF', '仅管理员', '❌ 处理失败：文件损坏'],
    ].map(([name, type, scope, state]) => ({
      name: name!,
      type: type!,
      scope: scope!,
      state: state!,
    })),
  )

  /**
   * 权限申请演示数据：原始写法为 [申请人, 部门, 目标文档, 理由, 时间, 状态] 六元组数组，
   * map 成 ApplyItem；待审批/已批准（长期与限期）/已驳回各状态都有，
   * 供审批列表与状态筛选演示。
   */
  const applies = ref<ApplyItem[]>(
    [
      [
        '张伟',
        '销售部',
        '《财务报表.pdf》',
        '跟进客户回款，需要核对到账情况',
        '2026-12-24 16:02',
        '待审批',
      ],
      ['李娜', '人事部', '《销售数据.xlsx》', '做销售岗位编制分析', '2026-12-24 15:18', '待审批'],
      ['王强', '销售部', '《薪酬制度.pdf》', '想确认提成计算口径', '2026-12-24 14:41', '待审批'],
      [
        '赵敏',
        '财务部',
        '《客户名单.xlsx》',
        '核对客户开票信息',
        '2026-12-23 17:26',
        '已批准 · 长期',
      ],
      ['刘洋', '普通员工', '《年度预算.xlsx》', '好奇看看', '2026-12-23 11:09', '已驳回'],
      [
        '陈静',
        '人事部',
        '《供应商合同.pdf》',
        '核对劳务派遣条款',
        '2026-12-22 16:33',
        '已批准 · 至 2027-06-22',
      ],
      ['周杰', '普通员工', '《Q3经营分析.pptx》', '准备部门汇报材料', '2026-12-22 10:15', '待审批'],
      ['吴婷', '销售部', '《财务报表.pdf》', '查客户欠款', '2026-12-21 15:52', '已驳回'],
      ['郑凯', '普通员工', '《薪酬制度.pdf》', '确认年终奖规则', '2026-12-21 09:47', '待审批'],
      [
        '孙悦',
        '人事部',
        '《客户名单.xlsx》',
        '校招联系人整理',
        '2026-12-20 14:20',
        '已批准 · 至 2027-01-19',
      ],
    ].map(([who, dept, target, reason, time, status]) => ({
      who: who!,
      dept: dept!,
      target: target!,
      reason: reason!,
      time: time!,
      status: status!,
    })),
  )
  /** 待审批申请数（getter）：随 applies 状态变化自动重算，供菜单角标提醒管理员处理。 */
  const pendingCount = computed(() => applies.value.filter((a) => a.status === '待审批').length)

  /**
   * 审计日志演示数据：每条为 [时间, 操作人, 操作类型, 操作对象] 四元组，
   * 按时间倒序（最新在前）；演示中管理员的审批、上传、改角色等操作
   * 经 addAudit 往头部追加，与真实审计「只追加、可追溯」的形态一致。
   */
  const audits = ref<string[][]>([
    ['2026-12-24 15:20:11', '李经理（管理员）', '批准权限申请', '李娜 查看《销售数据.xlsx》'],
    ['2026-12-24 14:02:47', '李经理（管理员）', '上传资料', '报销制度.docx（增量入库）'],
    ['2026-12-24 11:36:05', '李经理（管理员）', '调整员工角色', '王强：普通员工 → 销售部'],
    [
      '2026-12-23 17:41:52',
      '李经理（管理员）',
      '修改资料可见范围',
      '客户名单.xlsx：全公司 → 销售部',
    ],
    ['2026-12-23 16:08:19', '李经理（管理员）', '驳回权限申请', '刘洋 查看《年度预算.xlsx》'],
    ['2026-12-23 10:24:37', '李经理（管理员）', '新建角色', '法务部'],
    [
      '2026-12-22 15:57:44',
      '李经理（管理员）',
      '员工离职',
      '刘洋（liuyang@company.com）账号停用、权限收回',
    ],
    [
      '2026-12-22 09:13:26',
      '李经理（管理员）',
      '上传资料',
      '考勤制度.docx、员工手册.pdf（可见范围：全公司）',
    ],
    ['2026-12-21 14:48:03', '李经理（管理员）', '忽略低分回答', '王强：出差住宿标准是多少'],
    [
      '2026-12-21 10:31:58',
      '李经理（管理员）',
      '批准权限申请',
      '孙悦 查看《客户名单.xlsx》，有效期 1 个月',
    ],
  ])
  /**
   * 追加一条审计记录到列表头部（最新在前）：时间取当前时刻，
   * 操作人固定为演示管理员，真实环境应由登录态决定。
   * @param op 操作类型，如「批准权限申请」「上传资料」。
   * @param obj 操作对象与细节，如「李娜 查看《销售数据.xlsx》」。
   */
  function addAudit(op: string, obj: string): void {
    audits.value.unshift([nowStamp(), '李经理（管理员）', op, obj])
  }

  /** 自动化任务演示数据：两条均启用，展示周期任务的开关形态。 */
  const autoTasks = ref<AutoItem[]>([
    { name: '每日销售数据汇总', time: '每天 09:00', on: true },
    { name: '周五生成周报草稿', time: '每周五 17:00', on: true },
  ])
  /** 低分回答演示数据：分值 2~4 分各一条，供管理员复盘页展示与补充知识操作。 */
  const lowAnswers = ref<LowItem[]>([
    {
      who: '张伟',
      q: '发票丢了能报销吗？',
      ans: '制度里没有写，建议问财务确认',
      score: 2,
      date: '2026-12-24',
      time: '2026-12-24 14:35',
    },
    {
      who: '李娜',
      q: '病假要提前多久请？',
      ans: '按考勤制度，提前一天申请',
      score: 3,
      date: '2026-12-23',
      time: '2026-12-23 10:12',
    },
    {
      who: '王强',
      q: '出差住宿标准是多少？',
      ans: '一线城市每晚不超过 500 元',
      score: 4,
      date: '2026-12-23',
      time: '2026-12-23 16:40',
    },
  ])
  /** 个人记忆演示文本：员工自述偏好与工作背景，设置页可编辑，回答时作为个性化上下文。 */
  const memoryText = ref(
    '偏好简洁的回答。\n常用工作区：默认工作区。\n负责华东区销售，每周五要交周报。',
  )
  /** 已添加的插件名列表：插件页点「添加」后记入，初始为空表示尚未添加任何插件。 */
  const addedPlugins = ref<string[]>([])

  // 对外暴露的 state / getter / action 清单；页面只能通过这些成员读写演示状态
  return {
    sidebarMini,
    toastText,
    toast,
    models,
    currentModel,
    roles,
    staff,
    library,
    applies,
    pendingCount,
    audits,
    addAudit,
    autoTasks,
    lowAnswers,
    memoryText,
    addedPlugins,
  }
})

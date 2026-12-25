<script setup lang="ts">
// 文件职责：管理员「管理」页面（仅管理员可见），单页内按 sec 切换多个子页面：管理首页（用量统计入口）、
// 企业资料库、低分回答、操作记录（审计）、员工对话、管人（角色与员工）、权限审批。
// 数据全部来自演示 store（demo），所有管理动作都通过 demo.addAudit 留痕；正式版应改为服务端接口且审计不可删。
// 初始子页面由路由 query.sec 决定，便于从其它入口直达（如直达资料库）。
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import Pager from '@/components/Pager.vue'
import { useDemoStore, type ApplyItem } from '@/lib/demo/store'
import { confirmDialog } from '@/components/confirm'

// 演示数据 store：资料库、角色、员工、申请、低分回答、审计记录与 toast/addAudit 等共享状态与动作。
const demo = useDemoStore()
// 国际化取词函数：界面框架文案统一走 admin 语言包（通用词走 common），切语言即时生效。
const { t } = useI18n()
// 当前路由：读 query.sec 决定进入管理页时先打开哪个子页面。
const route = useRoute()
// 当前子页面标识：home 管理首页 / lib 资料库 / low 低分回答 / audit 操作记录 / emp 员工对话列表 /
// empConv 员工对话详情 / people 管人 / apply 权限审批（模板 v-else 兜底）；缺省 home。
const sec = ref((route.query.sec as string) || 'home')
// 切换到指定子页面。参数 s：子页面标识（见 sec 说明）。无返回值。
function show(s: string): void {
  sec.value = s
}

// 以下为枚举展示映射：状态/类型/角色等数据值被筛选与逻辑比较依赖，保持中文原值不变，
// 仅在展示层按值取当前语言文案；未收录的值（演示部门名、未知状态等）原样返回。
// 角色展示名：系统角色「普通员工/高管」按语言取词，部门等演示角色名原样展示。
// 参数 role：角色数据值；返回值：展示文案。
function roleLabel(role: string): string {
  if (role === '普通员工') return t('admin.roleRegular')
  if (role === '高管') return t('admin.roleExec')
  return role
}
// 单个可见范围段的展示名：「全公司/仅管理员」取词，其余按角色展示名处理。
// 参数 seg：可见范围的一段数据值；返回值：展示文案。
function scopeLabel(seg: string): string {
  if (seg === '全公司') return t('admin.scopeAll')
  if (seg === '仅管理员') return t('admin.scopeAdminOnly')
  return roleLabel(seg)
}
// 整串可见范围的展示名：按「 / 」拆段逐段映射后再拼回，与数据值格式一致。
// 参数 scope：可见范围数据值（如「财务部 / 高管」）；返回值：展示文案。
function scopeText(scope: string): string {
  return scope.split(' / ').map(scopeLabel).join(' / ')
}
// 可见范围筛选下拉选项的展示名：含「全部可见范围」这一不过滤选项，其余同 scopeLabel。
// 参数 opt：选项数据值；返回值：展示文案。
function scopeOptionLabel(opt: string): string {
  return opt === '全部可见范围' ? t('admin.lib.allScopes') : scopeLabel(opt)
}
// 资料处理状态的展示名：已知四种状态取词，未知状态原样展示。
// 参数 state：处理状态数据值；返回值：展示文案。
function libStateLabel(state: string): string {
  const map: Record<string, string> = {
    '✅ 已入库': 'admin.lib.stateIndexed',
    '⏳ 处理中': 'admin.lib.stateProcessing',
    '⏳ 处理中（新版本）': 'admin.lib.stateProcessingNew',
    '❌ 处理失败：文件损坏': 'admin.lib.stateFailed',
  }
  const key = map[state]
  return key ? t(key) : state
}
// 审计操作类型的展示名：已知操作类型取词，未收录的原样展示。
// 参数 op：操作类型数据值；返回值：展示文案。
function auditOpLabel(op: string): string {
  const map: Record<string, string> = {
    全部操作: 'admin.audit.allOps',
    批准权限申请: 'admin.audit.opApprove',
    驳回权限申请: 'admin.audit.opReject',
    上传资料: 'admin.audit.opUpload',
    修改资料可见范围: 'admin.audit.opModifyScope',
    调整员工角色: 'admin.audit.opAdjustRole',
    新建角色: 'admin.audit.opCreateRole',
    角色改名: 'admin.audit.opRenameRole',
    删除角色: 'admin.audit.opDeleteRole',
    员工离职: 'admin.audit.opQuit',
    员工恢复入职: 'admin.audit.opRehire',
    忽略低分回答: 'admin.audit.opIgnoreLow',
    删除资料: 'admin.audit.opDeleteDoc',
    更新资料版本: 'admin.audit.opUpdateDoc',
    重新处理资料: 'admin.audit.opRetryDoc',
    低分回答补资料: 'admin.audit.opSupplementLow',
    低分回答已解决: 'admin.audit.opResolveLow',
    撤销个人授权: 'admin.audit.opRevoke',
    导出用量报表: 'admin.audit.opExport',
  }
  const key = map[op]
  return key ? t(key) : op
}
// 员工在职状态的展示名：「已离职」与默认「在职」取词。
// 参数 status：员工状态数据值；返回值：展示文案。
function staffStatusLabel(status: string): string {
  return status === '已离职' ? t('admin.people.statusLeft') : t('admin.people.statusActive')
}
// 权限申请状态的展示名：解析带后缀的状态（已批准·长期/至日期、已驳回：理由）后组装，
// 理由等演示内容原样保留；未知状态原样展示。参数 status：申请状态数据值；返回值：展示文案。
function applyStatusLabel(status: string): string {
  if (status === '待审批') return t('admin.apply.statusPending')
  if (status === '已批准 · 长期') return t('admin.apply.statusApprovedLong')
  if (status.startsWith('已批准 · 至 '))
    return t('admin.apply.statusApprovedUntil', { date: status.slice('已批准 · 至 '.length) })
  if (status === '已批准') return t('admin.apply.statusApproved')
  if (status.startsWith('已驳回：'))
    return t('admin.apply.statusRejectedReason', { reason: status.slice('已驳回：'.length) })
  if (status === '已驳回') return t('admin.apply.statusRejected')
  if (status === '已撤销') return t('admin.apply.statusRevoked')
  return status
}
// 员工对话类型的展示名：「聊天/任务」取词，其余原样展示。
// 参数 kind：对话类型数据值；返回值：展示文案。
function convKindLabel(kind: string): string {
  if (kind === '聊天') return t('admin.emp.kindChat')
  if (kind === '任务') return t('admin.emp.kindTask')
  return kind
}
// 授权有效期的展示名：已知档位取词，未知档位原样展示。
// 参数 v：有效期数据值；返回值：展示文案。
function validityLabel(v: string): string {
  const map: Record<string, string> = {
    '1 天': 'admin.apply.validity1d',
    '3 天': 'admin.apply.validity3d',
    '7 天': 'admin.apply.validity7d',
    '1 个月': 'admin.apply.validity1m',
    '3 个月': 'admin.apply.validity3m',
    半年: 'admin.apply.validity6m',
    '1 年': 'admin.apply.validity1y',
    长期: 'admin.apply.validityLong',
  }
  const key = map[v]
  return key ? t(key) : v
}
// 对话发送者的展示名：AI 发送者数据值「随应AI」按品牌名取词，员工姓名原样展示。
// 参数 name：发送者数据值；返回值：展示文案。
function senderLabel(name: string): string {
  return name === '随应AI' ? t('app.name') : name
}
// 对话头像首字：AI 取品牌名首字，员工取姓名首字，随语言切换。
// 参数 name：发送者数据值；返回值：单个字符（无名时为空串）。
function avatarChar(name: string): string {
  return senderLabel(name)[0] ?? ''
}

// 以下为企业资料库子页面：搜索/筛选/分页、上传、设置可见范围、更新版本、重新处理、删除。
/* ---------- 企业资料库 ---------- */
// 资料库筛选条件：libSearch 名称关键词；libType 类型筛选（全部类型/PDF/Word/Excel/PPT/Markdown/TXT/数据库）；
// libScope 可见范围筛选（全部可见范围/全公司/各角色/仅管理员）。任一变化都应回到第一页（模板里已处理）。
const libSearch = ref('')
const libType = ref('全部类型')
const libScope = ref('全部可见范围')
// 资料库分页：libPage 当前页码（从 1 起）；libPer 每页条数，默认 10（可选 10/20/30/50/100），与分页组件双向绑定。
const libPage = ref(1)
const libPer = ref(10)
// 计算属性：可见范围筛选下拉的全部选项，即「全部可见范围、全公司、现有全部角色、仅管理员」；角色增删后自动跟随。
const scopeOptions = computed(() => ['全部可见范围', '全公司', ...demo.roles, '仅管理员'])
// 计算属性：按名称关键词、类型、可见范围三重过滤后的资料全集，是表格总数与分页的共同数据源；
// 可见范围按「 / 」拆分后精确匹配，避免角色名互为子串时误命中。
const libList = computed(() =>
  demo.library.filter(
    (x) =>
      x.name.includes(libSearch.value.trim()) &&
      (libType.value === '全部类型' || x.type === libType.value) &&
      (libScope.value === '全部可见范围' || x.scope.split(' / ').includes(libScope.value)),
  ),
)
// 计算属性：当前页要渲染的资料行，即 libList 按 libPage/libPer 切片的结果。
const libRows = computed(() =>
  libList.value.slice((libPage.value - 1) * libPer.value, libPage.value * libPer.value),
)
// 删除一份资料：先弹应用内确认框（删除后 AI 无法再检索），确认后移除、写审计并 toast。
// 参数 name：资料名（唯一标识）。返回 Promise，确认框等待期间挂起。
async function delLib(name: string): Promise<void> {
  if (!(await confirmDialog({ message: t('admin.lib.delConfirm', { name }), danger: true }))) return
  demo.library = demo.library.filter((x) => x.name !== name)
  demo.addAudit('删除资料', name)
  demo.toast(t('admin.lib.delToast', { name }))
}
// 上传资料新版本：状态置为处理中并写审计，演示版用定时器模拟重新入库完成、旧版本暂时保留。
// 参数 name：资料名。无返回值。
function updateLib(name: string): void {
  // 目标资料对象（名称来自表格行，必然存在）；直接改其 state 驱动表格状态列刷新。
  const x = demo.library.find((y) => y.name === name)!
  x.state = '⏳ 处理中（新版本）'
  demo.addAudit('更新资料版本', name)
  demo.toast(t('admin.lib.updateToast', { name }))
  setTimeout(() => {
    x.state = '✅ 已入库'
    demo.toast(t('admin.lib.updateDoneToast', { name }))
  }, 2500)
}
// 对处理失败的资料重新处理：状态置为处理中，演示版定时模拟处理成功后置为已入库、写审计并 toast。
// 参数 name：资料名。无返回值。
function retryLib(name: string): void {
  // 目标资料对象（名称来自表格行，必然存在）；直接改其 state 驱动表格状态列刷新。
  const x = demo.library.find((y) => y.name === name)!
  x.state = '⏳ 处理中'
  demo.toast(t('admin.lib.retryToast', { name }))
  setTimeout(() => {
    x.state = '✅ 已入库'
    demo.addAudit('重新处理资料', `${name} 处理成功`)
    demo.toast(t('admin.lib.retryDoneToast', { name }))
  }, 2000)
}
// 以下为「设置可见范围」弹框的状态与动作：多选部门/角色，「全公司」与其它选项互斥。
/* 设置可见范围弹框 */
// 设置可见范围弹框是否打开。
const scopeOpen = ref(false)
// 正在设置可见范围的资料名，弹框标题与保存定位都以它为准。
const scopeName = ref('')
// 弹框中当前勾选的可见范围集合；打开时以资料现有范围初始化，保存时以「 / 」拼接落回。
const scopeSel = ref<string[]>([])
// 计算属性：可见范围可勾选项（全公司、现有全部角色、仅管理员）；设置范围与上传资料两个弹框共用。
const scopeOpts = computed(() => ['全公司', ...demo.roles, '仅管理员'])
// 打开设置可见范围弹框并回填现有范围。参数 name：资料名；cur：当前可见范围文案（以「 / 」分隔）。无返回值。
function openScope(name: string, cur: string): void {
  scopeName.value = name
  scopeSel.value = cur.split(' / ')
  scopeOpen.value = true
}
// 勾选/取消一个可见范围：勾「全公司」时清空其它选项，勾其它选项时先去掉「全公司」，保证互斥语义。
// 参数 opt：被操作的选项；checked：勾选后状态。无返回值。
function scopeToggle(opt: string, checked: boolean): void {
  if (checked && opt === '全公司') scopeSel.value = ['全公司']
  else if (checked) scopeSel.value = [...scopeSel.value.filter((x) => x !== '全公司'), opt]
  else scopeSel.value = scopeSel.value.filter((x) => x !== opt)
}
// 保存可见范围：未选任何范围时 toast 拦截；否则写回资料、关弹框、把新旧范围写入审计并 toast。无参数；无返回值。
function saveScope(): void {
  if (!scopeSel.value.length) return demo.toast(t('admin.lib.scopeRequiredToast'))
  // 目标资料对象（scopeName 来自表格行，必然存在）。
  const item = demo.library.find((x) => x.name === scopeName.value)!
  // 修改前的可见范围文案，写入审计以便追溯变更前后。
  const old = item.scope
  item.scope = scopeSel.value.join(' / ')
  scopeOpen.value = false
  demo.addAudit('修改资料可见范围', `${item.name}：${old} → ${item.scope}`)
  demo.toast(t('admin.lib.scopeSavedToast', { name: item.name, scope: scopeText(item.scope) }))
}
// 以下为「上传资料」弹框的状态与动作：先选文件、必选可见范围，提交后逐份进入处理中状态。
/* 上传资料弹框 */
// 上传资料弹框是否打开。
const uploadOpen = ref(false)
// 已选择待上传的文件名列表（演示版只记文件名，不读文件内容）。
const upFiles = ref<string[]>([])
// 上传时勾选的可见范围集合，必选；互斥规则与设置范围弹框一致。
const upSel = ref<string[]>([])
// 打开上传弹框并清空上次的文件与范围选择，避免残留误提交。无参数；无返回值。
function openUpload(): void {
  upFiles.value = []
  upSel.value = []
  uploadOpen.value = true
}
// 记录用户所选文件的文件名。参数 e：隐藏 file input 的 change 事件。无返回值。
function pickFiles(e: Event): void {
  upFiles.value = [...((e.target as HTMLInputElement).files ?? [])].map((f) => f.name)
}
// 勾选/取消上传可见范围，互斥规则同 scopeToggle。参数 opt：被操作的选项；checked：勾选后状态。无返回值。
function upToggle(opt: string, checked: boolean): void {
  if (checked && opt === '全公司') upSel.value = ['全公司']
  else if (checked) upSel.value = [...upSel.value.filter((x) => x !== '全公司'), opt]
  else upSel.value = upSel.value.filter((x) => x !== opt)
}
// 提交上传：每份文件按扩展名推断类型、以所选范围插入资料库顶部并置为处理中，写审计、关弹框、回到第一页并 toast。
// 无参数（读 upFiles/upSel）；无返回值。按钮在未选文件或未选范围时已禁用，这里不再重复校验。
function submitUpload(): void {
  // 拼接好的可见范围文案，同时用于新资料的 scope、审计记录与 toast。
  const v = upSel.value.join(' / ')
  for (const n of upFiles.value) {
    // 由文件扩展名推断的资料类型（大写）；无扩展名时为空字符串。
    const ext = (n.split('.').pop() ?? '').toUpperCase()
    demo.library.unshift({ name: n, type: ext, scope: v, state: '⏳ 处理中' })
  }
  demo.addAudit('上传资料', `${upFiles.value.join('、')}（可见范围：${v}）`)
  uploadOpen.value = false
  libPage.value = 1
  demo.toast(t('admin.lib.uploadToast', { count: upFiles.value.length, scope: scopeText(v) }))
}

// 以下为低分回答子页面：管理员查看 ≤4 分回答原文，补资料、核对或忽略，处理结果都留痕。
/* ---------- 低分回答 ---------- */
// 低分回答筛选条件：lowEmp 员工姓名关键词；lowScore 评分筛选（空为全部，'2' 表示 ≤2 分，'3'/'4' 为精确分）；
// lowFrom/lowTo 时间段起止日期（YYYY-MM-DD，空为不限）。
const lowEmp = ref('')
const lowScore = ref('')
const lowFrom = ref('')
const lowTo = ref('')
// 计算属性：按员工、评分、时间段过滤后的低分回答列表，表格直接渲染它，处理动作也以它为下标基准。
const lowList = computed(() =>
  demo.lowAnswers.filter(
    (r) =>
      (!lowEmp.value.trim() || r.who.includes(lowEmp.value.trim())) &&
      (!lowScore.value ||
        (lowScore.value === '2' ? r.score <= 2 : r.score === Number(lowScore.value))) &&
      (!lowFrom.value || r.date >= lowFrom.value) &&
      (!lowTo.value || r.date <= lowTo.value),
  ),
)
// 忽略一条低分回答：从列表移除并写审计。参数 i：该行在 lowList 中的下标。无返回值。
function ignoreLow(i: number): void {
  // 目标低分记录（下标来自表格行渲染，必然存在）。
  const r = lowList.value[i]!
  demo.lowAnswers = demo.lowAnswers.filter((x) => x !== r)
  demo.addAudit('忽略低分回答', `${r.who}：${r.q}`)
  demo.toast(t('admin.low.ignoreToast'))
}
// 为低分问题补资料：标记已补资料待核对并写审计，行内按钮随之变为待核对状态。
// 参数 i：该行在 lowList 中的下标。无返回值。
function supplementLow(i: number): void {
  // 目标低分记录（下标来自表格行渲染，必然存在）。
  const r = lowList.value[i]!
  r.supplemented = true
  demo.addAudit('低分回答补资料', `${r.who}：${r.q}`)
  demo.toast(t('admin.low.supplementToast'))
}
// 核对补资料后的回答：通过则移除该低分记录并写审计（注明补资料后核对通过）。
// 参数 i：该行在 lowList 中的下标。无返回值。
function verifyLow(i: number): void {
  // 目标低分记录（下标来自表格行渲染，必然存在）。
  const r = lowList.value[i]!
  demo.lowAnswers = demo.lowAnswers.filter((x) => x !== r)
  demo.addAudit('低分回答已解决', `${r.who}：${r.q}（补资料后核对通过）`)
  demo.toast(t('admin.low.verifyToast'))
}

// 以下为操作记录（审计日志）子页面：按操作人、操作类型、对象关键词、时间段查询，只读不可删。
/* ---------- 操作记录 ---------- */
// 审计筛选条件（其一）：auditWho 操作人关键词；auditOp 操作类型（全部操作或具体类型）；auditObj 对象关键词。
const auditWho = ref('')
const auditOp = ref('全部操作')
const auditObj = ref('')
// 审计筛选条件（其二）：auditFrom/auditTo 时间段起止日期（YYYY-MM-DD，空为不限）。
const auditFrom = ref('')
const auditTo = ref('')
// 审计列表分页：auditPage 当前页码（从 1 起）；auditPer 每页条数，默认 10（可选 10/20/30/50/100）。
const auditPage = ref(1)
const auditPer = ref(10)
// 操作类型筛选下拉的选项清单：首项「全部操作」为不过滤，其余为可筛选的管理员操作类型。
const auditOps = [
  '全部操作',
  '批准权限申请',
  '驳回权限申请',
  '上传资料',
  '修改资料可见范围',
  '调整员工角色',
  '新建角色',
  '角色改名',
  '删除角色',
  '员工离职',
  '员工恢复入职',
  '忽略低分回答',
]
// 计算属性：按操作人、操作类型、对象、时间段过滤后的审计记录全集；每条记录为元组 [时间, 操作人, 操作, 对象]，
// 时间比较取日期部分（前 10 位）与筛选日期做字符串比较即可。表格总数与分页以它为准。
const auditList = computed(() =>
  demo.audits.filter(
    (x) =>
      (!auditWho.value.trim() || x[1]!.includes(auditWho.value.trim())) &&
      (auditOp.value === '全部操作' || x[2] === auditOp.value) &&
      (!auditObj.value.trim() || x[3]!.includes(auditObj.value.trim())) &&
      (!auditFrom.value || x[0]!.slice(0, 10) >= auditFrom.value) &&
      (!auditTo.value || x[0]!.slice(0, 10) <= auditTo.value),
  ),
)
// 计算属性：当前页要渲染的审计记录行，即 auditList 按 auditPage/auditPer 切片的结果。
const auditRows = computed(() =>
  auditList.value.slice((auditPage.value - 1) * auditPer.value, auditPage.value * auditPer.value),
)

// 以下为员工对话子页面：管理员可查看所有员工对话（办公场景），列表筛选后点开看详情。
/* ---------- 员工对话 ---------- */
// 员工对话筛选条件：empName 员工姓名关键词；empFrom/empTo 时间段起止日期（YYYY-MM-DD，空为不限）。
const empName = ref('')
const empFrom = ref('')
const empTo = ref('')
// 员工对话目录（演示数据）：每条含 who 员工、title 对话标题（点开详情的查找键）、kind 类型（聊天/任务）、
// time 最后消息时间（展示用）、date 日期（时间段筛选比较用）。
const empConvs = [
  {
    who: '张伟',
    title: '报销流程咨询',
    kind: '聊天',
    time: '2026-12-24 14:32:08',
    date: '2026-12-24',
  },
  {
    who: '李娜',
    title: '年假怎么申请',
    kind: '聊天',
    time: '2026-12-24 11:05:41',
    date: '2026-12-24',
  },
  {
    who: '王强',
    title: '上季度销售汇总',
    kind: '任务',
    time: '2026-12-23 16:20:35',
    date: '2026-12-23',
  },
  {
    who: '张伟',
    title: '公司创始人是谁',
    kind: '聊天',
    time: '2026-12-23 10:08:12',
    date: '2026-12-23',
  },
]
// 计算属性：按员工与时间段过滤后的对话列表，表格直接渲染它。
const empList = computed(() =>
  empConvs.filter(
    (r) =>
      (!empName.value.trim() || r.who.includes(empName.value.trim())) &&
      (!empFrom.value || r.date >= empFrom.value) &&
      (!empTo.value || r.date <= empTo.value),
  ),
)
// 对话详情的员工姓名与对话标题：分开保存，详情页标题在模板里按当前语言组装。
const empConvWho = ref('')
const empConvName = ref('')
// 对话详情的消息列表：每条为 [发送者, 内容] 元组，发送者为「随应AI」时靠左、为员工时靠右渲染。
const empMsgs = ref<Array<[string, string]>>([])
// 打开某员工的对话详情：按标题查演示对话内容填入 empMsgs 并切到详情子页面，未收录的标题给占位对话。
// 参数 who：员工姓名；title：对话标题。无返回值。
function openEmpConv(who: string, title: string): void {
  empConvWho.value = who
  empConvName.value = title
  // 演示对话内容表：以对话标题为键、[发送者, 内容] 列表为值；正式版应按对话 id 向服务端拉取消息。
  const demoMap: Record<string, Array<[string, string]>> = {
    报销流程咨询: [
      [who, '公司报销流程是什么？单笔超过 5000 元怎么办？'],
      [
        '随应AI',
        '报销流程：1）填写报销单并附发票；2）直属领导审批；3）财务复核；4）每月 15 日统一打款。单笔超过 5000 元需部门负责人加签。（出处：《报销制度.docx》第 2 页）',
      ],
      [who, '那发票丢了能报吗？'],
      ['随应AI', '制度里没有写发票丢失的处理办法，我不能编造。建议问财务同事确认。'],
    ],
    年假怎么申请: [
      [who, '年假怎么申请？需要提前多久？'],
      [
        '随应AI',
        '年假在 OA 系统提交申请，直属领导审批；连续休 3 天以上提前一周。您今年还剩 6 天。（出处：《考勤制度.docx》第 4 页）',
      ],
    ],
    上季度销售汇总: [
      [who, '帮我把上季度的销售数据整理成汇总表。'],
      ['随应AI', '任务完成 ✅ 交付物：上季度销售汇总.xlsx、汇报要点.md。总销售额环比 +12%。'],
    ],
    公司创始人是谁: [
      [who, '我们公司的创始人是谁？'],
      [
        '随应AI',
        '创始人是王建国先生，2015 年创办公司，现任董事长。（出处：《公司简介.pdf》第 1 页）',
      ],
    ],
  }
  empMsgs.value = demoMap[title] ?? [
    [who, title],
    ['随应AI', '（演示对话）'],
  ]
  show('empConv')
}

// 以下为管人子页面：先建部门/角色再把员工放进角色，授权按角色走；含角色增删改名与员工调岗、离职、恢复入职。
/* ---------- 管人 ---------- */
// 管人页当前页签：role 角色管理 / staff 员工角色调整。
const peopleTab = ref<'role' | 'staff'>('role')
// 新建角色的名称输入框值。
const newRole = ref('')
// 员工列表状态：staffSearch 姓名搜索关键词；staffPage 当前页码（从 1 起）；staffPer 每页条数，默认 10（可选 10/20/30/50/100）。
const staffSearch = ref('')
const staffPage = ref(1)
const staffPer = ref(10)
// 取某角色的在职成员姓名列表（已离职不计入），供角色表展示成员与人数、删除角色前判空。
// 参数 r：角色名；返回值：成员姓名数组。
const roleMembers = (r: string) =>
  demo.staff.filter((x) => x.role === r && x.status !== '已离职').map((x) => x.name)
// 计算属性：按姓名关键词过滤后的员工全集，表格总数与分页以它为准。
const staffList = computed(() =>
  demo.staff.filter((x) => x.name.includes(staffSearch.value.trim())),
)
// 计算属性：当前页要渲染的员工行，即 staffList 按 staffPage/staffPer 切片的结果。
const staffRows = computed(() =>
  staffList.value.slice((staffPage.value - 1) * staffPer.value, staffPage.value * staffPer.value),
)
// 正在改名的角色名；为 null 表示没有行处于改名编辑态。点击角色名进入编辑，失焦/回车保存，Esc 取消。
const editingRole = ref<string | null>(null)
// 角色改名输入框的编辑值，进入编辑时以原角色名初始化。
const roleEditText = ref('')
// 新建角色：名称为空时 toast 拦截；否则追加角色、清空输入、写审计并 toast。无参数（读 newRole）；无返回值。
function addRole(): void {
  // 去首尾空格后的新角色名，作为实际创建与审计的值。
  const v = newRole.value.trim()
  if (!v) return demo.toast(t('admin.people.enterRoleToast'))
  demo.roles.push(v)
  newRole.value = ''
  demo.addAudit('新建角色', v)
  demo.toast(t('admin.people.roleCreatedToast', { role: v }))
}
// 保存角色改名：空名/未改动直接放弃，重名 toast 拦截；改名需同步三处——角色清单、员工所属角色、资料可见范围，
// 保证授权关系不因改名断裂，最后写审计。参数 old：原角色名。无返回值。
function saveRoleRename(old: string): void {
  if (editingRole.value !== old) return
  // 去首尾空格后的新角色名。
  const n = roleEditText.value.trim()
  editingRole.value = null
  if (!n || n === old) return
  if (demo.roles.includes(n)) return demo.toast(t('admin.people.roleExistsToast'))
  demo.roles = demo.roles.map((x) => (x === old ? n : x))
  demo.staff.forEach((x) => {
    if (x.role === old) x.role = n
  })
  demo.library.forEach((x) => {
    x.scope = x.scope
      .split(' / ')
      .map((y) => (y === old ? n : y))
      .join(' / ')
  })
  demo.addAudit('角色改名', `${old} → ${n}`)
  demo.toast(t('admin.people.roleRenamedToast', { role: n }))
}
// 删除角色：仍有在职成员时 toast 拦截（先把人挪走）；系统角色在模板层已禁用删除。应用内确认后移除、写审计并 toast。
// 参数 r：角色名。返回 Promise，确认框等待期间挂起。
async function delRole(r: string): Promise<void> {
  // 该角色的在职成员，用于判空与提示人数。
  const mem = roleMembers(r)
  if (mem.length)
    return demo.toast(t('admin.people.roleNotEmptyToast', { role: r, count: mem.length }))
  if (!(await confirmDialog({ message: t('admin.people.delRoleConfirm', { role: r }), danger: true }))) return
  demo.roles = demo.roles.filter((x) => x !== r)
  demo.addAudit('删除角色', r)
  demo.toast(t('admin.people.roleDeletedToast', { role: r }))
}
// 调整员工角色（调岗）：权限随角色变化，写审计并 toast。参数 name：员工姓名；role：目标角色。无返回值。
function setStaffRole(name: string, role: string): void {
  // 目标员工对象（姓名来自表格行，必然存在）。
  const s = demo.staff.find((x) => x.name === name)!
  // 调整前的角色，写入审计以便追溯。
  const old = s.role
  s.role = role
  demo.addAudit('调整员工角色', `${name}：${old} → ${role}`)
  demo.toast(t('admin.people.staffRoleToast', { name, role: roleLabel(role) }))
}
// 办理员工离职：应用内确认后账号停用、权限全部收回（状态置已离职），对话记录保留供审计；写审计并 toast。
// 参数 name：员工姓名。返回 Promise，确认框等待期间挂起。
async function quitStaff(name: string): Promise<void> {
  // 目标员工对象（姓名来自表格行，必然存在）。
  const s = demo.staff.find((x) => x.name === name)!
  if (!(await confirmDialog({ message: t('admin.people.quitConfirm', { name }), danger: true }))) return
  s.status = '已离职'
  demo.addAudit('员工离职', `${name}（${s.email}）账号停用、权限收回`)
  demo.toast(t('admin.people.quitToast', { name }))
}
// 恢复员工入职：应用内确认后账号重新启用，角色先恢复为普通员工（最基础权限），需要其它权限再重新分配；写审计并 toast。
// 参数 name：员工姓名。返回 Promise，确认框等待期间挂起。
async function rehireStaff(name: string): Promise<void> {
  // 目标员工对象（姓名来自表格行，必然存在）。
  const s = demo.staff.find((x) => x.name === name)!
  if (!(await confirmDialog({ message: t('admin.people.rehireConfirm', { name }) }))) return
  s.status = '在职'
  s.role = '普通员工'
  demo.addAudit('员工恢复入职', `${name}（${s.email}）账号重新启用，角色为普通员工`)
  demo.toast(t('admin.people.rehireToast', { name }))
}

// 以下为权限审批子页面：批准（选有效期）/驳回（填理由）/撤销员工的资料查看申请，全部留审计。
/* ---------- 权限审批 ---------- */
// 审批列表筛选条件：applySearch 员工姓名关键词；applyStatus 状态筛选（全部状态/待审批/已批准/已驳回/已撤销，
// 按状态文案前缀匹配，兼容「已批准 · 至 日期」「已驳回：理由」等带后缀的状态）。
const applySearch = ref('')
const applyStatus = ref('全部状态')
// 审批列表分页：applyPage 当前页码（从 1 起）；applyPer 每页条数，默认 10（可选 10/20/30/50/100）。
const applyPage = ref(1)
const applyPer = ref(10)
// 计算属性：按员工与状态过滤后的申请全集，表格总数与分页以它为准。
const applyList = computed(() =>
  demo.applies.filter(
    (a) =>
      a.who.includes(applySearch.value.trim()) &&
      (applyStatus.value === '全部状态' || a.status.startsWith(applyStatus.value)),
  ),
)
// 计算属性：当前页要渲染的申请行，即 applyList 按 applyPage/applyPer 切片的结果。
const applyRows = computed(() =>
  applyList.value.slice((applyPage.value - 1) * applyPer.value, applyPage.value * applyPer.value),
)
// 按申请状态返回文字颜色：待审批橙色、已批准绿色、其余（已驳回/已撤销）红色。
// 参数 s：状态文案；返回值：十六进制颜色字符串。
const statusColor = (s: string) =>
  s === '待审批' ? '#d97706' : s.startsWith('已批准') ? '#16a34a' : '#dc2626'
// 批准弹框状态：approveOpen 是否打开；approveItem 正在批准的申请；validity 所选授权有效期（默认 7 天）。
const approveOpen = ref(false)
const approveItem = ref<ApplyItem | null>(null)
const validity = ref('7 天')
// 驳回弹框状态：rejectOpen 是否打开；rejectItem 正在驳回的申请；rejectReason 驳回理由（必填，将通知员工）。
const rejectOpen = ref(false)
const rejectItem = ref<ApplyItem | null>(null)
const rejectReason = ref('')
// 确认批准：按所选有效期算出到期日写入申请状态（长期则记长期），关弹框、写审计并 toast；
// 个人授权只针对这一份资料、不改变员工部门，到期自动收回。无参数（读 approveItem/validity）；无返回值。
function confirmApprove(): void {
  // 正在批准的申请对象（打开弹框时已赋值，必然存在）。
  const a = approveItem.value!
  // 有效期选项到天数的换算表，用于计算到期日期；「长期」不在表内，单独处理。
  const days: Record<string, number> = {
    '1 天': 1,
    '3 天': 3,
    '7 天': 7,
    '1 个月': 30,
    '3 个月': 90,
    半年: 182,
    '1 年': 365,
  }
  a.status =
    validity.value === '长期'
      ? '已批准 · 长期'
      : `已批准 · 至 ${new Date(Date.now() + (days[validity.value] ?? 7) * 864e5).toISOString().slice(0, 10)}`
  approveOpen.value = false
  demo.addAudit('批准权限申请', `${a.who}（${a.dept}）查看${a.target}，有效期 ${validity.value}`)
  demo.toast(t('admin.apply.approveToast', { who: a.who, validity: validityLabel(validity.value) }))
}
// 确认驳回：把理由拼进申请状态（员工在「我的申请」可见），关弹框、写审计并 toast。无参数（读 rejectItem/rejectReason）；无返回值。
function confirmReject(): void {
  // 正在驳回的申请对象（打开弹框时已赋值，必然存在）。
  const a = rejectItem.value!
  // 去首尾空格后的驳回理由，写入状态与审计。
  const r = rejectReason.value.trim()
  a.status = `已驳回：${r}`
  rejectOpen.value = false
  demo.addAudit('驳回权限申请', `${a.who} 查看${a.target}，理由：${r}`)
  demo.toast(t('admin.apply.rejectToast', { who: a.who }))
}
// 撤销已批准的个人授权：应用内确认后立即失效，写审计并 toast。
// 参数 a：要撤销的申请对象。返回 Promise，确认框等待期间挂起。
async function revokeApply(a: ApplyItem): Promise<void> {
  if (!(await confirmDialog({ message: t('admin.apply.revokeConfirm', { who: a.who, target: a.target }), danger: true }))) return
  a.status = '已撤销'
  demo.addAudit('撤销个人授权', `${a.who} 查看${a.target}`)
  demo.toast(t('admin.apply.revokeToast', { who: a.who }))
}
// 导出用量报表为 CSV 并触发浏览器下载（演示数据），写审计并 toast。无参数；无返回值。
function exportReport(): void {
  // 报表 CSV 内容：员工提问次数/平均评分与问题类型占比两段。
  const csv =
    '员工,本周提问次数,平均评分\n张伟,86,8.6\n李娜,74,8.2\n王强,61,7.9\n\n问题类型,占比\n制度问答,42%\n数据查询,31%\n文档整理,27%'
  // 临时下载链接元素：指向 CSV 的 Blob 地址并指定文件名，点击后即下载；CSV 头加 BOM 避免 Excel 打开中文乱码。
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv' }))
  a.download = '随应AI-用量报表.csv'
  a.click()
  demo.addAudit('导出用量报表', '本周用量统计')
  demo.toast(t('admin.home.exportDoneToast'))
}
</script>

<template>
  <!-- 管理首页 -->
  <section v-if="sec === 'home'" class="page adminHome">
    <!-- 用量统计与各管理功能入口表：每行一个功能，右侧按钮进入对应子页面，权限审批带待处理角标 -->
    <table>
      <thead>
        <tr>
          <th style="width: 170px">{{ t('admin.home.colFeature') }}</th>
          <th>{{ t('admin.home.colContent') }}</th>
          <!-- 操作列加宽：英文按钮文案（如 View conversations）较长，150px 会被裁切 -->
          <th style="width: 196px; text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>
            <b>{{ t('admin.home.usageTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.usageDesc') }}</td>
          <td style="text-align: right">
            <button @click="exportReport">{{ t('admin.home.exportReport') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.lowTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.lowDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('low')">{{ t('admin.home.viewAnswers') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.empTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.empDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('emp')">{{ t('admin.home.viewConvs') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.auditTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.auditDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('audit')">{{ t('admin.home.viewRecords') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.applyTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.applyDesc') }}</td>
          <td style="text-align: right">
            <span class="badgeWrap">
              <button @click="show('apply')">{{ t('admin.home.viewApplies') }}</button>
              <span v-if="demo.pendingCount" class="cornerBadge">{{ demo.pendingCount }}</span>
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 权限管理分组：人员管理与资料管理入口 -->
    <div class="permTitle">{{ t('admin.home.permTitle') }}</div>
    <!-- 权限管理入口表：人员管理、资料管理 -->
    <table>
      <tbody>
        <tr>
          <td style="width: 170px">
            <b>{{ t('admin.home.peopleTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.peopleDesc') }}</td>
          <!-- 操作列与上方功能表一致加宽，英文按钮（如 Document settings）不被裁切 -->
          <td style="width: 196px; text-align: right">
            <button @click="show('people')">{{ t('admin.home.peopleBtn') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.libTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.libDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('lib')">{{ t('admin.home.libBtn') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
  </section>

  <!-- 企业资料库 -->
  <section v-else-if="sec === 'lib'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.lib.title') }}</h2>
    <!-- 资料库工具栏：名称搜索 + 上传资料入口 -->
    <div class="libBar">
      <span class="filterRow" style="margin: 0">
        <input
          v-model="libSearch"
          :placeholder="t('admin.lib.searchPlaceholder')"
          style="width: 260px"
          @input="libPage = 1"
        >
        <button @click="libPage = 1">{{ t('common.search') }}</button>
      </span>
      <button class="primary" @click="openUpload">{{ t('admin.lib.uploadBtn') }}</button>
    </div>
    <!-- 资料库筛选行：类型、可见范围下拉，及权限说明 -->
    <div class="filterRow">
      <select v-model="libType" @change="libPage = 1">
        <option value="全部类型">{{ t('admin.lib.allTypes') }}</option>
        <option>PDF</option>
        <option>Word</option>
        <option>Excel</option>
        <option>PPT</option>
        <option>Markdown</option>
        <option>TXT</option>
        <option value="数据库">{{ t('admin.lib.typeDatabase') }}</option>
      </select>
      <select v-model="libScope" @change="libPage = 1">
        <option v-for="o in scopeOptions" :key="o" :value="o">{{ scopeOptionLabel(o) }}</option>
      </select>
      <span class="muted">{{ t('admin.lib.scopeHint') }}</span>
    </div>
    <!-- 资料列表表格：资料、类型、可见范围、处理状态与行内操作（设置范围/更新版本/重新处理/删除） -->
    <table>
      <thead>
        <tr>
          <th style="width: 27%">{{ t('admin.lib.colDoc') }}</th>
          <th style="width: 9%">{{ t('admin.colType') }}</th>
          <th style="width: 15%">{{ t('admin.lib.colScope') }}</th>
          <th style="width: 15%">{{ t('admin.lib.colState') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="x in libRows" :key="x.name">
          <td>{{ x.name }}</td>
          <td>{{ x.type }}</td>
          <td>
            <b>{{ scopeText(x.scope) }}</b>
          </td>
          <td>{{ libStateLabel(x.state) }}</td>
          <!-- 操作按钮允许折行：窄窗口下堆叠显示，不溢出表格 -->
          <td class="libBtns" style="text-align: right">
            <button @click="openScope(x.name, x.scope)">{{ t('admin.lib.setScope') }}</button>
            <button style="margin-left: 6px" @click="updateLib(x.name)">
              {{ t('admin.lib.updateVersion') }}
            </button>
            <button
              v-if="x.state.startsWith('❌')"
              style="margin-left: 6px"
              @click="retryLib(x.name)"
            >
              {{ t('admin.lib.retry') }}
            </button>
            <button style="margin-left: 6px" @click="delLib(x.name)">
              {{ t('common.delete') }}
            </button>
          </td>
        </tr>
        <tr v-if="!libRows.length">
          <td colspan="5" class="muted">{{ t('admin.lib.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <Pager
      v-model:page="libPage"
      v-model:per="libPer"
      :total="libList.length"
      :unit="t('admin.lib.unit')"
    />
  </section>

  <!-- 低分回答 -->
  <section v-else-if="sec === 'low'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.low.title') }}</h2>
    <!-- 低分回答筛选行：员工、评分、时间段与条数统计 -->
    <div class="filterRow">
      <input
        v-model="lowEmp"
        :placeholder="t('admin.searchEmployeePlaceholder')"
        style="width: 200px"
      >
      <label class="muted">{{ t('admin.low.scoreLabel') }}</label>
      <select v-model="lowScore">
        <option value="">{{ t('admin.low.allScores') }}</option>
        <option value="2">{{ t('admin.low.scoreLte2') }}</option>
        <option value="3">{{ t('admin.low.scoreValue', { score: 3 }) }}</option>
        <option value="4">{{ t('admin.low.scoreValue', { score: 4 }) }}</option>
      </select>
      <label class="muted">{{ t('admin.dateRange') }}</label>
      <input v-model="lowFrom" type="date"><span class="muted">{{ t('admin.dateTo') }}</span><input v-model="lowTo" type="date">
      <span class="muted">{{ t('admin.totalItems', { count: lowList.length }) }}</span>
    </div>
    <!-- 低分回答表格：员工、问题、回答摘要、评分、时间与处理动作（补资料/核对/忽略） -->
    <!-- 列宽按内容定死：英文操作按钮较长，等分列宽会把第二个按钮挤出表格右边缘 -->
    <table class="lowTable">
      <thead>
        <tr>
          <th style="width: 90px">{{ t('admin.colEmployee') }}</th>
          <th style="width: 19%">{{ t('admin.low.colQuestion') }}</th>
          <th>{{ t('admin.low.colAnswer') }}</th>
          <th style="width: 76px">{{ t('admin.low.scoreLabel') }}</th>
          <th style="width: 150px">{{ t('admin.colTime') }}</th>
          <th style="width: 252px; text-align: right">{{ t('admin.low.colHandle') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(r, i) in lowList" :key="r.who + r.q">
          <td>{{ r.who }}</td>
          <td>{{ r.q }}</td>
          <td class="muted">{{ r.ans }}</td>
          <td :style="{ color: r.score <= 3 ? '#dc2626' : '#ea580c', fontWeight: 700 }">
            {{ t('admin.low.scoreValue', { score: r.score }) }}
          </td>
          <td>{{ r.time }}</td>
          <!-- 操作按钮允许折行：窄窗口下按钮换到下一行，不溢出表格 -->
          <td style="text-align: right">
            <button v-if="!r.supplemented" @click="supplementLow(i)">
              {{ t('admin.low.supplement') }}
            </button>
            <button v-else disabled>{{ t('admin.low.supplemented') }}</button>
            <button
              v-if="r.supplemented || r.score === 4"
              style="margin-left: 6px"
              @click="verifyLow(i)"
            >
              {{ t('admin.low.verify') }}
            </button>
            <button style="margin-left: 6px" @click="ignoreLow(i)">
              {{ t('admin.low.ignore') }}
            </button>
          </td>
        </tr>
      </tbody>
    </table>
    <p class="muted">{{ t('admin.low.footer') }}</p>
  </section>

  <!-- 操作记录 -->
  <section v-else-if="sec === 'audit'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.audit.title') }}</h2>
    <!-- 操作记录筛选行：操作人、操作类型、对象关键词、时间段与条数统计 -->
    <div class="filterRow">
      <input
        v-model="auditWho"
        :placeholder="t('admin.audit.whoPlaceholder')"
        style="width: 150px"
        @input="auditPage = 1"
      >
      <select v-model="auditOp" @change="auditPage = 1">
        <option v-for="o in auditOps" :key="o" :value="o">{{ auditOpLabel(o) }}</option>
      </select>
      <input
        v-model="auditObj"
        :placeholder="t('admin.audit.objPlaceholder')"
        style="width: 180px"
        @input="auditPage = 1"
      >
      <input v-model="auditFrom" type="date" @change="auditPage = 1"><span class="muted">{{
        t('admin.dateTo')
      }}</span>
      <input v-model="auditTo" type="date" @change="auditPage = 1">
      <span class="muted">{{ t('admin.totalItems', { count: auditList.length }) }}</span>
    </div>
    <!-- 操作记录表格：时间、操作人、操作、对象（只读审计） -->
    <table>
      <thead>
        <tr>
          <th style="width: 20%">{{ t('admin.colTime') }}</th>
          <th style="width: 15%">{{ t('admin.audit.colOperator') }}</th>
          <th style="width: 22%">{{ t('admin.audit.colOp') }}</th>
          <th>{{ t('admin.audit.colTarget') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="x in auditRows" :key="`${x[0]}-${x[3]}`">
          <td class="muted" style="white-space: nowrap">{{ x[0] }}</td>
          <td>{{ x[1] }}</td>
          <td>
            <b>{{ auditOpLabel(x[2]!) }}</b>
          </td>
          <td>{{ x[3] }}</td>
        </tr>
        <tr v-if="!auditRows.length">
          <td colspan="4" class="muted">{{ t('admin.audit.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="auditPage" v-model:per="auditPer" :total="auditList.length" />
    <p class="muted">{{ t('admin.audit.footer') }}</p>
  </section>

  <!-- 员工对话 -->
  <section v-else-if="sec === 'emp'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.emp.title') }}</h2>
    <!-- 员工对话筛选行：员工、时间段与条数统计 -->
    <div class="filterRow">
      <input
        v-model="empName"
        :placeholder="t('admin.searchEmployeePlaceholder')"
        style="width: 200px"
      >
      <label class="muted">{{ t('admin.dateRange') }}</label>
      <input v-model="empFrom" type="date"><span class="muted">{{ t('admin.dateTo') }}</span><input v-model="empTo" type="date">
      <span class="muted">{{ t('admin.totalItems', { count: empList.length }) }}</span>
    </div>
    <!-- 员工对话列表表格：员工、对话标题、类型、最后消息时间与查看入口 -->
    <table>
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.emp.colConvTitle') }}</th>
          <th>{{ t('admin.colType') }}</th>
          <th>{{ t('admin.emp.colLastTime') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in empList" :key="r.who + r.title">
          <td>{{ r.who }}</td>
          <td>{{ r.title }}</td>
          <td>{{ convKindLabel(r.kind) }}</td>
          <td>{{ r.time }}</td>
          <td style="text-align: right">
            <button @click="openEmpConv(r.who, r.title)">{{ t('admin.view') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
  <section v-else-if="sec === 'empConv'" class="page">
    <button class="backBtn" :title="t('admin.emp.backToList')" @click="show('emp')">‹</button>
    <h2>{{ t('admin.emp.convTitle', { who: empConvWho, title: empConvName }) }}</h2>
    <!-- 对话详情消息流：员工消息靠右、随应AI 回复靠左 -->
    <div style="max-width: 760px">
      <div v-for="(msg, i) in empMsgs" :key="i" class="msg" :class="{ me: msg[0] !== '随应AI' }">
        <div class="mav">{{ avatarChar(msg[0]!) }}</div>
        <div class="msgCol">
          <div class="who">{{ senderLabel(msg[0]!) }}</div>
          <div class="body">{{ msg[1] }}</div>
        </div>
      </div>
    </div>
  </section>

  <!-- 管人 -->
  <section v-else-if="sec === 'people'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.people.title') }}</h2>
    <p class="muted">{{ t('admin.people.intro') }}</p>
    <!-- 管人页签：角色 / 员工角色调整 -->
    <div class="peopleTabs">
      <button :class="{ on: peopleTab === 'role' }" @click="peopleTab = 'role'">
        {{ t('admin.people.tabRole') }}
      </button>
      <button :class="{ on: peopleTab === 'staff' }" @click="peopleTab = 'staff'">
        {{ t('admin.people.tabStaff') }}
      </button>
    </div>
    <!-- 角色页签：新建角色输入 + 角色表（点击角色名改名、系统角色不可删） -->
    <div v-if="peopleTab === 'role'">
      <div style="display: flex; gap: 10px; margin-bottom: 14px">
        <input
          v-model="newRole"
          :placeholder="t('admin.people.newRolePlaceholder')"
          style="width: 240px"
        >
        <button class="primary" @click="addRole">{{ t('admin.people.createRoleBtn') }}</button>
      </div>
      <table>
        <thead>
          <tr>
            <th>{{ t('admin.people.colRole') }}</th>
            <th>{{ t('admin.people.colMembers') }}</th>
            <th>{{ t('admin.people.colCount') }}</th>
            <th style="text-align: right">{{ t('admin.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in demo.roles" :key="r">
            <td>
              <input
                v-if="editingRole === r"
                v-model="roleEditText"
                class="roleRename"
                @blur="saveRoleRename(r)"
                @keydown.enter="($event.target as HTMLInputElement).blur()"
                @keydown.escape="editingRole = null"
              >
              <b
                v-else
                :title="t('admin.people.clickRename')"
                style="cursor: text"
                @click="editingRole = r; roleEditText = r"
              >{{ roleLabel(r) }}</b>
              <!-- 系统角色小字与角色名之间留间距，英文下不粘连成一个词 -->
              <span
                v-if="r === '普通员工' || r === '高管'"
                class="muted"
                style="font-size: 11px; margin-left: 6px"
              >
                {{ t('admin.people.systemRole') }}</span>
            </td>
            <td class="muted">
              {{
                roleMembers(r).join(t('admin.people.memberSeparator')) ||
                  (r === '普通员工' ? t('admin.people.defaultMembers') : t('admin.people.noMembers'))
              }}
            </td>
            <td>{{ roleMembers(r).length }}</td>
            <td style="text-align: right; white-space: nowrap">
              <button
                :disabled="r === '普通员工' || r === '高管'"
                :title="
                  r === '普通员工' || r === '高管' ? t('admin.people.systemRoleNoDelete') : ''
                "
                @click="delRole(r)"
              >
                {{ t('common.delete') }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <!-- 员工页签：姓名搜索 + 员工表（角色下拉调整、离职/恢复入职）与分页 -->
    <div v-else>
      <div style="margin-bottom: 12px">
        <input
          v-model="staffSearch"
          :placeholder="t('admin.searchEmployeePlaceholder')"
          style="width: 240px"
          @input="staffPage = 1"
        >
      </div>
      <!-- 列宽按内容定死：操作列含角色下拉+按钮，英文较宽，等分会溢出表格右边缘 -->
      <table class="staffTable">
        <thead>
          <tr>
            <th style="width: 90px">{{ t('admin.colEmployee') }}</th>
            <th style="width: 220px">{{ t('admin.people.colEmail') }}</th>
            <th style="width: 150px">{{ t('admin.people.colCurrentRole') }}</th>
            <th style="width: 90px">{{ t('admin.colStatus') }}</th>
            <th style="text-align: right">{{ t('admin.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="s in staffRows"
            :key="s.email"
            :style="{ opacity: s.status === '已离职' ? 0.5 : 1 }"
          >
            <td>{{ s.name }}</td>
            <td class="muted">{{ s.email }}</td>
            <td>
              <b>{{ roleLabel(s.role) }}</b>
            </td>
            <td>
              <span :style="{ color: s.status === '已离职' ? '#dc2626' : '#16a34a' }">{{
                staffStatusLabel(s.status)
              }}</span>
            </td>
            <!-- 角色下拉与按钮允许折行：窄窗口下堆叠，不溢出 -->
            <td style="text-align: right">
              <select
                :value="s.role"
                :disabled="s.status === '已离职'"
                @change="setStaffRole(s.name, ($event.target as HTMLSelectElement).value)"
              >
                <option v-for="r in demo.roles" :key="r" :value="r">{{ roleLabel(r) }}</option>
              </select>
              <button
                v-if="s.status === '已离职'"
                style="margin-left: 8px"
                @click="rehireStaff(s.name)"
              >
                {{ t('admin.people.rehireBtn') }}
              </button>
              <button v-else style="margin-left: 8px" @click="quitStaff(s.name)">
                {{ t('admin.people.quitBtn') }}
              </button>
            </td>
          </tr>
          <tr v-if="!staffRows.length">
            <td colspan="5" class="muted">{{ t('admin.people.emptyStaff') }}</td>
          </tr>
        </tbody>
      </table>
      <Pager
        v-model:page="staffPage"
        v-model:per="staffPer"
        :total="staffList.length"
        :unit="t('admin.people.unit')"
      />
    </div>
  </section>

  <!-- 权限审批 -->
  <section v-else class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.apply.title') }}</h2>
    <p class="muted">{{ t('admin.apply.intro') }}</p>
    <!-- 权限审批筛选行：员工、状态下拉与条数统计 -->
    <div class="filterRow">
      <input
        v-model="applySearch"
        :placeholder="t('admin.searchEmployeePlaceholder')"
        style="width: 220px"
        @input="applyPage = 1"
      >
      <select v-model="applyStatus" @change="applyPage = 1">
        <option value="全部状态">{{ t('admin.apply.allStatus') }}</option>
        <option value="待审批">{{ t('admin.apply.statusPending') }}</option>
        <option value="已批准">{{ t('admin.apply.statusApproved') }}</option>
        <option value="已驳回">{{ t('admin.apply.statusRejected') }}</option>
        <option value="已撤销">{{ t('admin.apply.statusRevoked') }}</option>
      </select>
      <span class="muted">{{ t('admin.totalItems', { count: applyList.length }) }}</span>
    </div>
    <!-- 权限申请表格：员工、部门、申请查看、理由、时间、状态与审批操作（批准/驳回/撤销授权） -->
    <table class="applyTable">
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.apply.colDept') }}</th>
          <th>{{ t('admin.apply.colTarget') }}</th>
          <th>{{ t('admin.apply.colReason') }}</th>
          <th>{{ t('admin.apply.colApplyTime') }}</th>
          <th>{{ t('admin.colStatus') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="a in applyRows" :key="a.who + a.target + a.time">
          <td>{{ a.who }}</td>
          <td>{{ roleLabel(a.dept) }}</td>
          <td>{{ a.target }}</td>
          <td class="muted reasonCell" :title="a.reason">
            {{ a.reason.length > 4 ? a.reason.slice(0, 4) + '…' : a.reason }}
          </td>
          <td class="muted">{{ a.time }}</td>
          <td :style="{ color: statusColor(a.status), fontWeight: 700, whiteSpace: 'normal' }">
            {{ applyStatusLabel(a.status) }}
          </td>
          <!-- 审批按钮允许折行：窄窗口下堆叠显示，不溢出表格 -->
          <td style="text-align: right">
            <template v-if="a.status === '待审批'">
              <button
                class="primary"
                @click="approveItem = a; approveOpen = true"
              >
                {{ t('admin.apply.approveBtn') }}
              </button>
              <button
                style="margin-left: 6px"
                @click="rejectItem = a; rejectReason = ''; rejectOpen = true"
              >
                {{ t('admin.apply.rejectBtn') }}
              </button>
            </template>
            <button v-else-if="a.status.startsWith('已批准')" @click="revokeApply(a)">
              {{ t('admin.apply.revokeBtn') }}
            </button>
            <span v-else class="muted">{{ t('admin.apply.handled') }}</span>
          </td>
        </tr>
        <tr v-if="!applyRows.length">
          <td colspan="7" class="muted">{{ t('admin.apply.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="applyPage" v-model:per="applyPer" :total="applyList.length" />
  </section>

  <!-- 弹框 -->
  <!-- 设置可见范围弹框：多选部门/角色，「全公司」与其它选项互斥 -->
  <Modal v-if="scopeOpen" @close="scopeOpen = false">
    <b>{{ t('admin.lib.scopeModalTitle', { name: scopeName }) }}</b>
    <p class="muted" style="margin: 6px 0 10px">{{ t('admin.lib.scopeModalHint') }}</p>
    <div class="checkRow">
      <label v-for="o in scopeOpts" :key="o">
        <input
          type="checkbox"
          :checked="scopeSel.includes(o)"
          @change="scopeToggle(o, ($event.target as HTMLInputElement).checked)"
        >
        {{ scopeLabel(o) }}
      </label>
    </div>
    <div class="modalBtns">
      <button class="primary" @click="saveScope">{{ t('common.save') }}</button>
      <button @click="scopeOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 上传资料弹框：选择文件 + 必选可见范围，齐备才可提交 -->
  <Modal v-if="uploadOpen" @close="uploadOpen = false">
    <b>{{ t('admin.lib.uploadModalTitle') }}</b>
    <p class="muted" style="margin: 6px 0 12px">{{ t('admin.lib.uploadHint') }}</p>
    <p>
      <label class="uploadPick">{{ t('admin.lib.pickFiles')
      }}<input type="file" multiple style="display: none" @change="pickFiles"></label>
      <span class="muted" style="margin-left: 8px">{{
        upFiles.length
          ? t('admin.lib.filesChosen', { count: upFiles.length })
          : t('admin.lib.noFiles')
      }}</span>
    </p>
    <div style="margin: 8px 0; font-size: 13px">
      <div v-for="n in upFiles" :key="n">📄 {{ n }}</div>
    </div>
    <p style="margin: 12px 0 8px">
      <b>{{ t('admin.lib.colScope') }}</b>
      <span style="color: #dc2626">{{ t('admin.lib.requiredMark') }}</span>
    </p>
    <div class="checkRow">
      <label v-for="o in scopeOpts" :key="o">
        <input
          type="checkbox"
          :checked="upSel.includes(o)"
          @change="upToggle(o, ($event.target as HTMLInputElement).checked)"
        >
        {{ scopeLabel(o) }}
      </label>
    </div>
    <div class="modalBtns">
      <button class="primary" :disabled="!(upFiles.length && upSel.length)" @click="submitUpload">
        {{ t('admin.lib.submitUpload') }}
      </button>
      <button @click="uploadOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 批准申请弹框：确认申请信息并选择授权有效期 -->
  <Modal v-if="approveOpen && approveItem" @close="approveOpen = false">
    <b>{{ t('admin.apply.approveModalTitle') }}</b>
    <p style="margin: 10px 0">
      {{
        t('admin.apply.applyLine', {
          who: approveItem.who,
          dept: roleLabel(approveItem.dept),
          target: approveItem.target,
        })
      }}
    </p>
    <p class="muted">{{ t('admin.apply.reasonLine', { reason: approveItem.reason }) }}</p>
    <p style="margin: 14px 0 8px">
      <b>{{ t('admin.apply.validityLabel') }}</b>
    </p>
    <div class="checkRow">
      <label
        v-for="o in ['1 天', '3 天', '7 天', '1 个月', '3 个月', '半年', '1 年', '长期']"
        :key="o"
      >
        <input v-model="validity" type="radio" :value="o"> {{ validityLabel(o) }}
      </label>
    </div>
    <p class="muted" style="margin-top: 10px">{{ t('admin.apply.approveHint') }}</p>
    <div class="modalBtns">
      <button class="primary" @click="confirmApprove">{{ t('admin.apply.confirmApprove') }}</button>
      <button @click="approveOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 驳回申请弹框：必填驳回理由，将通知员工 -->
  <Modal v-if="rejectOpen && rejectItem" @close="rejectOpen = false">
    <b>{{ t('admin.apply.rejectModalTitle') }}</b>
    <p style="margin: 10px 0">
      {{
        t('admin.apply.applyLine', {
          who: rejectItem.who,
          dept: roleLabel(rejectItem.dept),
          target: rejectItem.target,
        })
      }}
    </p>
    <p style="margin: 12px 0 8px">
      <b>{{ t('admin.apply.rejectReasonLabel') }}</b>
      <span style="color: #dc2626">{{ t('admin.apply.rejectRequired') }}</span>
    </p>
    <textarea v-model="rejectReason" rows="3" :placeholder="t('admin.apply.rejectPlaceholder')" />
    <div class="modalBtns">
      <button class="primary" :disabled="!rejectReason.trim()" @click="confirmReject">
        {{ t('admin.apply.confirmReject') }}
      </button>
      <button @click="rejectOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
.libBtns button {
  padding: 8px 12px;
  // 折行堆叠时上下留间距
  margin-bottom: 4px;
}
.adminHome td button {
  min-width: 128px;
  // 英文长文案按钮收窄左右内边距，保证完整落在操作列内
  padding: 8px 12px;
}
// 低分回答表：操作按钮折行时上下留一点间距，不贴在一起
.lowTable td:last-child button {
  margin-bottom: 4px;
}
// 员工角色表：角色下拉限宽，英文长角色名（如 Regular employees）在框内截断显示，
// 避免把右侧离职/复职按钮挤出表格
.staffTable td select {
  // 不超过所在单元格宽度，极窄窗口下随列宽收缩
  max-width: min(200px, 100%);
  // 窄窗口折行堆叠时与下方按钮留间距
  margin-bottom: 4px;
}
.permTitle {
  font-weight: 700;
  color: #374151;
  padding: 26px 14px 10px;
  font-size: 14px;
}
.badgeWrap {
  position: relative;
  display: inline-block;
}
.cornerBadge {
  position: absolute;
  top: -9px;
  right: -9px;
  background: var(--sw-danger);
  color: #fff;
  border-radius: 999px;
  padding: 0 7px;
  font-size: 11px;
  font-weight: 700;
  line-height: 18px;
}
.libBar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.peopleTabs {
  display: flex;
  gap: 0;
  margin-bottom: 14px;
  border-bottom: 2px solid #e5e7eb;
  button {
    padding: 9px 22px;
    border: 0;
    border-radius: 0;
    background: none;
    font-size: 14px;
    height: auto;
    color: var(--sw-muted);
    box-shadow: inset 0 -2px 0 transparent;
    &.on {
      font-weight: 600;
      color: var(--sw-accent);
      box-shadow: inset 0 -2px 0 var(--sw-accent);
    }
  }
}
.roleRename {
  width: 140px;
  padding: 3px 8px;
  height: auto;
  border: 1px solid var(--sw-accent);
  border-radius: 6px;
  font-size: 14px;
  font-weight: 700;
}
.applyTable th:nth-child(1) {
  width: 8%;
}
.applyTable th:nth-child(2) {
  width: 10%;
}
.applyTable th:nth-child(3) {
  width: 15%;
}
.applyTable th:nth-child(4) {
  width: 12%;
}
.applyTable th:nth-child(5) {
  width: 14%;
}
.applyTable th:nth-child(6) {
  width: 18%;
}
.applyTable th:nth-child(7) {
  width: 23%;
}
.checkRow {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  label {
    cursor: pointer;
  }
}
.uploadPick {
  display: inline-flex;
  align-items: center;
  padding: 8px 16px;
  border-radius: 8px;
  cursor: pointer;
  background: var(--sw-accent);
  color: #fff;
  height: 36px;
}
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
.msg {
  display: flex;
  gap: 10px;
  margin: 0 0 18px;
  line-height: 1.7;
  align-items: flex-start;
  &.me {
    flex-direction: row-reverse;
    .who {
      text-align: right;
    }
    .mav {
      background: var(--sw-blue);
    }
    .body {
      background: var(--sw-sidebar-hover);
      border-color: var(--sw-selected);
    }
  }
  .mav {
    width: 36px;
    height: 36px;
    flex: none;
    border-radius: 50%;
    background: var(--sw-accent);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 14px;
  }
  .msgCol {
    max-width: 78%;
    min-width: 0;
  }
  .who {
    font-size: 12px;
    color: var(--sw-faint);
    margin-bottom: 4px;
  }
  .body {
    background: #f7f6f3;
    border: 1px solid #f0eee9;
    border-radius: 16px;
    padding: 12px 15px;
    white-space: pre-wrap;
  }
}
</style>

<script setup lang="ts">
// 文件职责：「自动化定时任务」页面，管理到点自动执行的任务（启停、删除、新建），并可模拟一次到点推送。
// 任务列表存放在演示 store（demo.autoTasks）中，本页直接增删改该列表；正式版应改为服务端调度、结果推送聊天并发送系统通知。
// 界面文案经 vue-i18n 取词（automation.* 片段，删除/取消走 common.*）；任务名是演示数据本身，不翻译；
// 任务时间文案里的中文频率（每天/每周一/…）是数据值，展示时经 timeLabel 映射取词，数据值不改。
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import Modal from '@/components/Modal.vue'
import { useChatStore } from '@/features/chat/store'
import { useDemoStore } from '@/lib/demo/store'
import { confirmDialog } from '@/components/confirm'

// 国际化取词函数：标题、表头、按钮、弹框与 toast 都经它按当前语言取词。
const { t } = useI18n()
// 演示数据 store：提供定时任务列表 autoTasks 与全局 toast 提示。
const demo = useDemoStore()
// 聊天 store：模拟到点推送时往聊天里追加一条任务完成消息。
const chat = useChatStore()
// 路由实例：模拟推送时先跳回聊天首页，让用户看到刚推送的结果消息。
const router = useRouter()
// 新建定时任务弹框是否打开；点「新建」置 true，创建成功或取消时置 false。
const formOpen = ref(false)
// 执行频率枚举值：daily 每天、monday 每周一、friday 每周五、monthly 每月1日。
// 表单下拉框绑定枚举值而非中文文案，保存时再映射回数据里的中文频率，保证两种语言下展示一致。
type Freq = 'daily' | 'monday' | 'friday' | 'monthly'
// 新建表单字段：name 任务名称（必填）；freq 执行频率枚举；time 执行时刻（HH:mm）。
// 保存时频率的中文数据值与 time 拼成任务的展示用时间文案。
const name = ref('')
const freq = ref<Freq>('daily')
const time = ref('09:00')
// 频率枚举到演示数据中文频率值的映射：新建任务落数据时用中文值，与既有演示任务格式一致，
// 展示时再由 timeLabel 映射回当前语言文案。
const freqDataValue: Record<Freq, string> = {
  daily: '每天',
  monday: '每周一',
  friday: '每周五',
  monthly: '每月1日',
}
// 频率下拉框选项：value 为频率枚举，labelKey 为当前语言文案的取词键，模板渲染时取词。
const freqOptions: { value: Freq; labelKey: string }[] = [
  { value: 'daily', labelKey: 'automation.freqDaily' },
  { value: 'monday', labelKey: 'automation.freqMonday' },
  { value: 'friday', labelKey: 'automation.freqFriday' },
  { value: 'monthly', labelKey: 'automation.freqMonthly' },
]
// 把任务时间文案（如「每天 09:00」）里的中文频率映射为当前语言文案，时刻部分原样保留。
// 参数 raw：演示数据里的时间文案；返回值：当前语言的展示文案；频率未识别时原样返回。
function timeLabel(raw: string): string {
  // 中文频率值到取词键的映射，与 freqDataValue 互为反向。
  const keyByDataValue: Record<string, string> = {
    每天: 'automation.freqDaily',
    每周一: 'automation.freqMonday',
    每周五: 'automation.freqFriday',
    每月1日: 'automation.freqMonthly',
  }
  // 逐个匹配频率前缀，命中则把前缀换成当前语言文案、保留其后的空格与时刻。
  for (const [dataValue, key] of Object.entries(keyByDataValue)) {
    if (raw.startsWith(dataValue)) return t(key) + raw.slice(dataValue.length)
  }
  return raw
}

// 启用/暂停第 i 个定时任务，并 toast 告知新状态。参数 i：任务在 demo.autoTasks 中的下标。无返回值。
function toggle(i: number): void {
  // 目标任务对象（下标来自表格行渲染，必然存在）；直接翻转其 on 字段即完成启停。
  const task = demo.autoTasks[i]!
  task.on = !task.on
  demo.toast(t(task.on ? 'automation.taskEnabled' : 'automation.taskPaused', { name: task.name }))
}
// 删除第 i 个定时任务：先弹应用内确认框，用户确认后才从列表移除并 toast。
// 参数 i：任务下标。返回 Promise，确认框等待期间挂起。
async function del(i: number): Promise<void> {
  if (await confirmDialog({ message: t('automation.deleteConfirm', { name: demo.autoTasks[i]!.name }), danger: true })) {
    demo.autoTasks.splice(i, 1)
    demo.toast(t('automation.deleted'))
  }
}
// 提交新建表单：名称为空时 toast 拦截；否则把新任务（默认启用）追加进列表、关弹框、清空名称输入。
// 无参数（读表单字段 name/freq/time）；无返回值。
function save(): void {
  if (!name.value.trim()) return demo.toast(t('automation.enterTaskName'))
  demo.autoTasks.push({
    name: name.value.trim(),
    time: `${freqDataValue[freq.value]} ${time.value}`,
    on: true,
  })
  formOpen.value = false
  demo.toast(t('automation.taskCreated', { name: name.value.trim() }))
  name.value = ''
}
// 模拟一次到点推送：跳回聊天首页、往聊天追加任务完成消息、再发一条系统通知样式的 toast，便于演示完整链路。
// 无参数；无返回值。toast 里的任务名是演示数据本身，不翻译。
function simulate(): void {
  void router.push('/')
  chat.pushAutoMsg()
  demo.toast(t('automation.simulateToast', { name: '每日销售数据汇总' }))
}
</script>

<template>
  <!-- 页面主体：标题、说明、任务表格、操作按钮与新建弹框 -->
  <section class="page">
    <h2>{{ t('automation.title') }}</h2>
    <p class="muted">{{ t('automation.subtitle') }}</p>
    <!-- 定时任务表格：任务名、执行时间、启用状态徽标、启停/删除操作 -->
    <table>
      <thead>
        <tr>
          <th>{{ t('automation.colTask') }}</th>
          <th>{{ t('automation.colTime') }}</th>
          <th>{{ t('automation.colStatus') }}</th>
          <th style="text-align: right">{{ t('automation.colActions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(a, i) in demo.autoTasks" :key="a.name">
          <td>
            <b>{{ a.name }}</b>
          </td>
          <td>{{ timeLabel(a.time) }}</td>
          <td>
            <span :class="a.on ? 'badgeOn' : 'badgeOff'">
              {{ a.on ? t('automation.enabled') : t('automation.paused') }}
            </span>
          </td>
          <td style="text-align: right">
            <button class="ghostBtn" @click="toggle(i)">
              {{ a.on ? t('automation.pause') : t('automation.enable') }}
            </button>
            <button class="ghostBtn danger" style="margin-left: 8px" @click="del(i)">
              {{ t('common.delete') }}
            </button>
          </td>
        </tr>
        <tr v-if="!demo.autoTasks.length">
          <td colspan="4" class="muted">{{ t('automation.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 表格下方操作区：新建定时任务、模拟到点推送 -->
    <p style="display: flex; gap: 10px; margin-top: 16px">
      <button class="primary" @click="formOpen = true">{{ t('automation.newTaskButton') }}</button>
      <button class="ghostBtn" @click="simulate">{{ t('automation.simulate') }}</button>
    </p>
    <!-- 新建定时任务弹框：任务名称 + 频率/时刻选择，创建走 save，取消直接关闭 -->
    <Modal v-if="formOpen" :title="t('automation.newTaskTitle')" @close="formOpen = false">
      <label class="flab">{{ t('automation.taskName') }}</label>
      <input v-model="name" :placeholder="t('automation.taskNamePlaceholder')">
      <label class="flab">{{ t('automation.execTime') }}</label>
      <div style="display: flex; gap: 8px">
        <select v-model="freq" style="width: auto">
          <option v-for="opt in freqOptions" :key="opt.value" :value="opt.value">
            {{ t(opt.labelKey) }}
          </option>
        </select>
        <input v-model="time" type="time">
      </div>
      <div class="modalBtns">
        <button class="primary" @click="save">{{ t('automation.create') }}</button>
        <button @click="formOpen = false">{{ t('common.cancel') }}</button>
      </div>
    </Modal>
  </section>
</template>

<style scoped>
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>

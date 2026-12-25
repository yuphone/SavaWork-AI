<script setup lang="ts">
/**
 * 聊天输入框组件：消息流下方的输入区，含附件标签、自适应高度文本框与工具行。
 *
 * 职责：收集问题文本与本次发送选项（深度思考、智能搜索联网、附件），
 * 点发送或按 Enter 时通过 send 事件交给父组件处理，本组件不直接发消息；
 * 任务模式下工具行额外出现工作区与权限选择。
 * 模型下拉接真实接口 GET /models（经 modelStore，与设置页同一份数据），
 * 默认选中个人偏好或企业默认，深度思考可用性按所选模型 supportsDeepThinking；
 * 聊天发送本期仍是演示，只换模型数据来源。
 * 上传文件、语音录入属本地能力，调用前先查设置里的授权开关，未授权只提示不执行。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import AppIcon from '@/components/AppIcon.vue'
import { useSettingsStore } from '@/features/settings/store'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import { useModelsStore } from '../modelStore'
import { useChatStore } from '../store'

/**
 * 组件事件：
 * - send：用户确认发送时触发。q 为问题文本（已去首尾空格）；
 *   opts.web 是否选中智能搜索（选中才联网，未选中只查内部资料库）；
 *   opts.deep 是否选中深度思考；opts.attachments 本次附件文件名列表。
 */
const emit = defineEmits<{
  send: [q: string, opts: { web: boolean; deep: boolean; attachments: string[] }]
}>()
/** 国际化取词函数与当前语言：界面文案经 t() 取词，语音识别语言跟随 locale。 */
const { t, locale } = useI18n()
/** 演示 store：本组件只用其 toast 做操作反馈（模型已接真实接口）。 */
const demo = useDemoStore()
/** 可用模型 store：GET /models 列表与当前选中，默认个人偏好或企业默认。 */
const modelsStore = useModelsStore()
/** 设置 store：读取本地能力授权开关（选择文件、麦克风），未授权时拦截对应操作。 */
const settingsStore = useSettingsStore()
/** 聊天 store：读取当前模式（聊天/任务）决定工具行形态，并读取生成状态决定是否显示停止按钮。 */
const chat = useChatStore()
/** 输入框当前文本，与文本框双向绑定；发送后清空。 */
const text = ref('')
/** 「深度思考」开关是否选中，发送时随 opts.deep 一起上报。 */
const deep = ref(false)
/** 「智能搜索」开关是否选中；选中才允许联网搜索，未选中只能查内部资料库。 */
const web = ref(false)
/** 任务模式的工作区选择（默认工作区/选择本地文件夹），仅任务模式显示。 */
const workspace = ref('默认工作区')
/** 任务模式的权限选择（默认权限/完全访问/只读权限），切换时 toast 提示，仅任务模式显示。 */
const permission = ref('默认权限')
/** 已添加的附件文件名列表，以标签形式显示在输入框上方，可逐个移除，发送后清空。 */
const attachments = ref<string[]>([])
/** 是否正在语音录入；为 true 时话筒按钮显示红色波纹，再点一次结束。 */
const recording = ref(false)
/** 隐藏的文件选择 input 的 DOM 引用，点「上传文件」时程序化触发它打开系统文件选择框。 */
const fileInput = ref<HTMLInputElement | null>(null)
/** 文本框 DOM 引用，用于自适应高度与回填问题后聚焦。 */
const area = ref<HTMLTextAreaElement | null>(null)
/** 当前所选模型是否支持深度思考：不支持时深度思考按钮禁用并自动取消选中。 */
const deepSupported = computed(() => modelsStore.selected?.supportsDeepThinking ?? false)
/**
 * 拉取可用模型列表（挂载与切语言时）：失败 toast 服务端 message，
 * 下拉显示暂无可用模型，不假装有演示模型可选。
 */
async function loadModels(): Promise<void> {
  try {
    await modelsStore.load()
  } catch (err) {
    demo.toast(t('chat.modelLoadFailed', { message: apiErrorMessage(err, t) }))
  }
}
// 挂载即拉模型列表：默认选中个人偏好或企业默认（modelStore 内口径）
onMounted(() => void loadModels())
// 切语言重拉模型列表：错误文案按新语言刷新，选中仍可用时保留不空
watch(locale, () => void loadModels())
// 所选模型不支持深度思考时自动取消深度思考选中，避免带着不可用选项发送
watch(deepSupported, (supported) => {
  if (!supported) deep.value = false
})
/** 是否可发送：文本去空格后非空才允许，发送按钮据此置灰。 */
const canSend = computed(() => text.value.trim().length > 0)
/** 输入框占位文案：任务模式引导描述任务，聊天模式说明发送快捷键与拖文件提问；随当前语言取词。 */
const placeholder = computed(() =>
  chat.mode === '任务' ? t('chat.placeholderTask') : t('chat.placeholderChat'),
)
/**
 * 把权限档位的数据值（中文枚举，逻辑与 v-model 以此为准）映射为当前语言的展示文案，
 * 供切换权限的 toast 使用；选项本身的展示文案在模板里直接 t() 取词。
 * @param v 权限数据值：「默认权限」/「完全访问」/「只读权限」。
 * @returns 当前语言下的权限档位名称。
 */
function permLabel(v: string): string {
  if (v === '完全访问') return t('chat.permFull')
  if (v === '只读权限') return t('chat.permReadonly')
  return t('chat.permDefault')
}

/** 自绘下拉菜单标识：模型/工作区/权限三处共用一套弹出列表，不用原生 select 列表。 */
type MenuKind = 'model' | 'workspace' | 'permission'
/** 当前展开的自绘下拉；为 null 时全部收起，同一时刻最多展开一个。 */
const openMenu = ref<MenuKind | null>(null)
/** 键盘高亮的选项下标（上下键移动、Enter 选中）；鼠标悬停时同步到悬停项。 */
const highlighted = ref(0)
/** 工具行 DOM 引用：点工具行之外关闭下拉时靠它判断点击位置。 */
const toolsRef = ref<HTMLElement | null>(null)
/** 下拉选项的统一形态：value 为数据值，label 为主文案，sub 为辅助文案（模型服务名称等）。 */
interface MenuOption {
  /** 选项数据值：模型标识或工作区/权限的中文枚举值。 */
  value: string
  /** 选项主文案：模型名或工作区/权限展示名。 */
  label: string
  /** 选项辅助文案：模型服务名称与个人标记；无辅助时为空串。 */
  sub: string
}
/** 工作区下拉选项：数据值保持中文枚举，展示文案随语言取词。 */
const workspaceOptions = computed<MenuOption[]>(() => [
  { value: '默认工作区', label: t('chat.workspaceDefault'), sub: '' },
  { value: '选择本地文件夹…', label: t('chat.workspacePick'), sub: '' },
])
/** 权限下拉选项：数据值保持中文枚举，展示文案随语言取词。 */
const permissionOptions = computed<MenuOption[]>(() => [
  { value: '默认权限', label: t('chat.permDefault'), sub: '' },
  { value: '完全访问', label: t('chat.permFull'), sub: '' },
  { value: '只读权限', label: t('chat.permReadonly'), sub: '' },
])
/** 模型下拉选项：模型名为主，服务名称辅助，个人模型再标来源。 */
const modelOptions = computed<MenuOption[]>(() =>
  modelsStore.items.map((md) => ({
    value: md.id,
    label: md.modelName,
    sub: md.source === 'personal' ? `${md.name} · ${t('chat.modelSourcePersonal')}` : md.name,
  })),
)
/**
 * 取某下拉的选项列表。
 * @param kind 下拉标识。
 * @returns 该下拉当前选项列表。
 */
function optionsOf(kind: MenuKind): MenuOption[] {
  if (kind === 'model') return modelOptions.value
  if (kind === 'workspace') return workspaceOptions.value
  return permissionOptions.value
}
/**
 * 取某下拉当前选中值。
 * @param kind 下拉标识。
 * @returns 当前选中数据值；模型无可用时为空串。
 */
function selectedOf(kind: MenuKind): string {
  if (kind === 'model') return modelsStore.selectedId
  if (kind === 'workspace') return workspace.value
  return permission.value
}
/**
 * 下拉按钮展示文案：模型显模型名（无可用模型显加载/暂无），工作区/权限显当前档位名。
 * @param kind 下拉标识。
 * @returns 按钮上显示的文案。
 */
function triggerLabel(kind: MenuKind): string {
  if (kind === 'model') {
    if (!modelsStore.items.length)
      return modelsStore.loading ? t('chat.modelLoading') : t('chat.modelNone')
    return modelsStore.selected?.modelName ?? t('chat.modelNone')
  }
  return optionsOf(kind).find((o) => o.value === selectedOf(kind))?.label ?? ''
}
/**
 * 展开或收起某下拉：展开时键盘高亮落在当前选中项；模型无可用选项时不展开。
 * @param kind 下拉标识。
 */
function toggleMenu(kind: MenuKind): void {
  if (openMenu.value === kind) {
    openMenu.value = null
    return
  }
  if (!optionsOf(kind).length) return
  openMenu.value = kind
  highlighted.value = Math.max(
    0,
    optionsOf(kind).findIndex((o) => o.value === selectedOf(kind)),
  )
}
/**
 * 选中某下拉的一项并收起：权限档位变化时 toast 提示（与原原生 select 的 change 口径一致）。
 * @param kind 下拉标识。
 * @param value 选中的数据值。
 */
function pickOption(kind: MenuKind, value: string): void {
  openMenu.value = null
  if (kind === 'model') {
    modelsStore.selectedId = value
  } else if (kind === 'workspace') {
    workspace.value = value
  } else if (permission.value !== value) {
    permission.value = value
    demo.toast(t('chat.permissionSwitchedToast', { permission: permLabel(value) }))
  }
}
/**
 * 下拉按钮键盘操作：上下键展开并移动高亮，Enter/空格在展开时选中高亮项，Esc 收起。
 * @param kind 下拉标识。
 * @param e 键盘事件。
 */
function onMenuKey(kind: MenuKind, e: KeyboardEvent): void {
  /** 该下拉选项总数，键盘移动时取模循环。 */
  const total = optionsOf(kind).length
  if (!total) return
  if (e.key === 'Escape') {
    openMenu.value = null
    return
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (openMenu.value !== kind) {
      toggleMenu(kind)
    } else {
      highlighted.value = (highlighted.value + (e.key === 'ArrowDown' ? 1 : -1) + total) % total
    }
    return
  }
  if ((e.key === 'Enter' || e.key === ' ') && openMenu.value === kind) {
    e.preventDefault()
    /** 高亮项数据值，存在才选中。 */
    const value = optionsOf(kind)[highlighted.value]?.value
    if (value) pickOption(kind, value)
  }
}
/**
 * 文档级点击监听：点工具行之外收起下拉（点按钮与选项本身在工具行内，不误关）。
 * @param e 文档点击事件。
 */
function onDocClick(e: MouseEvent): void {
  if (openMenu.value && toolsRef.value && !toolsRef.value.contains(e.target as Node)) {
    openMenu.value = null
  }
}
// 挂载注册点外关闭监听，卸载移除，避免监听泄漏
onMounted(() => document.addEventListener('click', onDocClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocClick))

/** 文本框高度自适应：先复位再按内容高度撑开，上限 160px，超出后框内滚动。 */
function autogrow(): void {
  /** 文本框 DOM 元素，未挂载时直接返回。 */
  const el = area.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 160)}px`
}
/**
 * 把一段文本填回输入框并聚焦，供「修改问题再发」把原问题回填后编辑。
 * 通过 defineExpose 暴露给父组件经模板引用调用。
 * @param t 要填入的文本（原问题正文）。
 */
function setText(t: string): void {
  text.value = t
  autogrow()
  area.value?.focus()
}
defineExpose({ setText })
/** 点「上传文件」：先查「选择 / 拖入文件」本地能力授权，未授权只提示；已授权才打开系统文件选择框。 */
function pickFiles(): void {
  if (settingsStore.settings && !settingsStore.settings.capabilities['pick-files']) {
    demo.toast(t('chat.pickFilesDeniedToast'))
    return
  }
  fileInput.value?.click()
}
/**
 * 文件选择框选完文件后的回调：把文件名追加进附件列表并提示总数。
 * 选完即清空 input 的值，保证下次选同名文件也能再次触发 change。
 * @param e 文件 input 的 change 事件。
 */
function onFiles(e: Event): void {
  /** 触发事件的文件 input 元素，从它读取用户选中的文件。 */
  const inp = e.target as HTMLInputElement
  /** 本次选中的文件名列表（只取名字展示与上报，不读文件内容）。 */
  const names = [...(inp.files ?? [])].map((f) => f.name)
  attachments.value.push(...names)
  inp.value = ''
  if (attachments.value.length)
    demo.toast(t('chat.filesAddedToast', { count: attachments.value.length }))
}
/** 停止生成：停掉当前生成并 toast 提示，供工具行停止按钮调用。 */
function stopGenerating(): void {
  chat.stopGen()
  demo.toast(t('chat.stoppedToast'))
}
/** 确认发送：校验可发送后把文本与选项经 send 事件上报父组件，随后清空文本与附件并复位高度。 */
function submit(): void {
  if (!canSend.value) return
  emit('send', text.value.trim(), {
    web: web.value,
    deep: deep.value,
    attachments: [...attachments.value],
  })
  text.value = ''
  attachments.value = []
  autogrow()
}
/**
 * 浏览器语音识别对象（Web Speech API）的最小类型声明：
 * 标准 TS 类型库未完整覆盖 SpeechRecognition，这里只声明本组件用到的成员。
 */
interface Recog {
  /** 识别语言，设为当前界面语言（locale）做对应语言识别。 */
  lang: string
  /** 是否返回中间结果；为 true 时边说边把已识别文本填入输入框。 */
  interimResults: boolean
  /** 开始识别。 */
  start(): void
  /** 停止识别。 */
  stop(): void
  /** 识别结果回调，results 为历次识别片段，每段取第一个候选的 transcript 拼接。 */
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null
  /** 识别自然结束（说完停顿）回调，用于复位录入状态。 */
  onend: (() => void) | null
  /** 识别出错（如无麦克风权限）回调，用于复位状态并提示。 */
  onerror: (() => void) | null
}
/** 当前语音识别实例；未录入或环境不支持时为 null，再点话筒结束时靠它 stop。 */
let recog: Recog | null = null
/**
 * 话筒按钮的开关逻辑：录入中再点为结束；开始前先查「麦克风」本地能力授权，未授权只提示。
 * 环境支持 Web Speech API 时真识别并实时回填文本；不支持时走演示兜底，
 * 延时填入一句示例问题，让评审能走通语音录入流程。
 */
function voiceIn(): void {
  if (
    !recording.value &&
    settingsStore.settings &&
    !settingsStore.settings.capabilities.microphone
  ) {
    demo.toast(t('chat.micDeniedToast'))
    return
  }
  if (recording.value) {
    recording.value = false
    try {
      recog?.stop()
    } catch {
      /* 已停止 */
    }
    return
  }
  recording.value = true
  demo.toast(t('chat.voiceRecordingToast'))
  /** window 的宽松视图，用于探测标准与 webkit 前缀两种语音识别构造器。 */
  const w = window as unknown as {
    /** 标准语音识别构造器（部分浏览器提供）。 */
    SpeechRecognition?: new () => Recog
    /** webkit 前缀语音识别构造器（Chromium 系提供）。 */
    webkitSpeechRecognition?: new () => Recog
  }
  /** 实际可用的语音识别构造器，标准优先、其次 webkit 前缀；都无则走演示兜底。 */
  const SR = w.SpeechRecognition ?? w.webkitSpeechRecognition
  if (SR) {
    recog = new SR()
    recog.lang = locale.value
    recog.interimResults = true
    /** 开始录入前输入框已有的文本，识别结果追加在它后面，不覆盖用户已输入内容。 */
    const base = text.value
    recog.onresult = (e) => {
      /** 本次回调里全部识别片段拼接成的文本。 */
      let t = ''
      for (const r of Array.from(e.results)) t += r[0]?.transcript ?? ''
      text.value = base + t
    }
    recog.onend = () => (recording.value = false)
    recog.onerror = () => {
      recording.value = false
      demo.toast(t('chat.voiceUnavailableToast'))
    }
    try {
      recog.start()
    } catch {
      recording.value = false
    }
  } else {
    setTimeout(() => {
      if (recording.value) {
        text.value = t('chat.voiceDemoText')
        recording.value = false
        demo.toast(t('chat.voiceDoneToast'))
      }
    }, 2500)
  }
}
</script>

<template>
  <div class="composer">
    <!-- 附件标签条：已添加的文件逐个成标签，点 ✕ 移除单个 -->
    <div v-if="attachments.length" class="attachBar">
      <span v-for="(n, i) in attachments" :key="i" class="attachTag">
        {{ n }}<a href="#" @click.prevent="attachments.splice(i, 1)">✕</a>
      </span>
    </div>
    <!-- 隐藏的文件选择框，由「上传文件」按钮程序化触发 -->
    <input ref="fileInput" type="file" multiple style="display: none" @change="onFiles">
    <!-- 问题文本框：Enter 发送、Shift+Enter 换行，高度随内容自适应 -->
    <textarea
      ref="area"
      v-model="text"
      :placeholder="placeholder"
      @input="autogrow"
      @keydown.enter.exact.prevent="submit"
    />
    <!-- 工具行：任务模式的工作区/权限、深度思考、模型选择、上传、智能搜索、语音、停止生成与发送 -->
    <div ref="toolsRef" class="tools">
      <!-- 工作区/权限/模型三处自绘下拉（按钮+向上弹出列表），不用原生 select 列表；
           数据值保持中文枚举/模型标识不变，展示文案随语言取词，选中项橙色勾选 -->
      <div v-if="chat.mode === '任务'" class="menuWrap">
        <button
          class="tbtn menuBtn"
          :class="{ open: openMenu === 'workspace' }"
          :title="t('chat.workspace')"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'workspace'"
          @click="toggleMenu('workspace')"
          @keydown="onMenuKey('workspace', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('workspace') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'workspace' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'workspace'" class="menuList" role="listbox">
          <button
            v-for="(o, i) in workspaceOptions"
            :key="o.value"
            class="menuItem"
            :class="{ selected: o.value === workspace, highlighted: i === highlighted }"
            role="option"
            :aria-selected="o.value === workspace"
            @mouseenter="highlighted = i"
            @click="pickOption('workspace', o.value)"
          >
            <span class="menuCheck">{{ o.value === workspace ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
          </button>
        </div>
      </div>
      <div v-if="chat.mode === '任务'" class="menuWrap">
        <button
          class="tbtn menuBtn"
          :class="{ open: openMenu === 'permission' }"
          :title="t('chat.permission')"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'permission'"
          @click="toggleMenu('permission')"
          @keydown="onMenuKey('permission', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('permission') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'permission' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'permission'" class="menuList" role="listbox">
          <button
            v-for="(o, i) in permissionOptions"
            :key="o.value"
            class="menuItem"
            :class="{ selected: o.value === permission, highlighted: i === highlighted }"
            role="option"
            :aria-selected="o.value === permission"
            @mouseenter="highlighted = i"
            @click="pickOption('permission', o.value)"
          >
            <span class="menuCheck">{{ o.value === permission ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
          </button>
        </div>
      </div>
      <button
        class="tbtn"
        :class="{ on: deep }"
        :disabled="!deepSupported"
        :title="deepSupported ? t('chat.deepThink') : t('chat.deepThinkUnsupported')"
        @click="deep = !deep"
      >
        {{ t('chat.deepThink') }}
      </button>
      <!-- 模型下拉：自绘列表，选项只来自 GET /models，模型名为主、服务名称辅助、
           个人模型标来源；无可用模型时按钮禁用显占位 -->
      <div class="menuWrap">
        <button
          class="tbtn menuBtn modelBtn"
          :class="{ open: openMenu === 'model' }"
          :title="t('chat.modelLabel')"
          :disabled="!modelsStore.items.length"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'model'"
          @click="toggleMenu('model')"
          @keydown="onMenuKey('model', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('model') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'model' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'model'" class="menuList modelList" role="listbox">
          <button
            v-for="(o, i) in modelOptions"
            :key="o.value"
            class="menuItem"
            :class="{
              selected: o.value === modelsStore.selectedId,
              highlighted: i === highlighted,
            }"
            role="option"
            :aria-selected="o.value === modelsStore.selectedId"
            @mouseenter="highlighted = i"
            @click="pickOption('model', o.value)"
          >
            <span class="menuCheck">{{ o.value === modelsStore.selectedId ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
            <span class="menuItemSub">{{ o.sub }}</span>
          </button>
        </div>
      </div>
      <button class="tbtn" @click="pickFiles">
        <AppIcon name="clip" /> {{ t('chat.upload') }}
      </button>
      <button
        class="tbtn"
        :class="{ on: web }"
        :title="t('chat.smartSearchTip')"
        @click="web = !web"
      >
        {{ t('chat.smartSearch') }}
      </button>
      <button
        class="tbtn voiceBtn"
        :class="{ rec: recording }"
        :title="t('chat.voiceInput')"
        @click="voiceIn"
      >
        <AppIcon name="mic" />
      </button>
      <button
        v-if="chat.generating"
        class="tbtn"
        @click="stopGenerating"
      >
        <AppIcon name="stop" /> {{ t('chat.stopGen') }}
      </button>
      <button class="send" :title="t('chat.sendTitle')" :disabled="!canSend" @click="submit">
        ↑
      </button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.composer {
  margin: 0 20px 18px;
  background: #fff;
  border: 1px solid #e8e6e1;
  border-radius: 24px;
  padding: 18px 18px 12px;
  box-shadow: 0 12px 36px #1f293714;
  textarea {
    width: 100%;
    border: 0;
    resize: none;
    outline: none;
    min-height: 56px;
    max-height: 160px;
    line-height: 1.6;
    font-size: 15px;
    color: var(--sw-text-strong);
    background: transparent;
    &::placeholder {
      color: #b6bcc7;
    }
    &:focus {
      border: 0;
      box-shadow: none;
    }
  }
  .attachBar {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    padding: 2px 4px 8px;
  }
  .attachTag {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #f3f1ed;
    border: 1px solid #e5e0d8;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 12.5px;
    a {
      color: var(--sw-faint);
      text-decoration: none;
    }
  }
  .tools {
    display: flex;
    gap: 2px;
    align-items: center;
    // 正常宽度一行排完；窗口收窄/英文文案较长时允许折到第二行，不溢出输入框
    flex-wrap: wrap;
    white-space: nowrap;
    margin-top: 6px;
  }
  .tools .tbtn {
    height: 32px;
    padding: 0 10px;
    font-size: 12.5px;
    border: 0;
    background: transparent;
    color: var(--sw-muted);
    border-radius: 9px;
    line-height: 32px;
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
  .tools .tbtn:hover {
    background: #f3f1ed;
    color: var(--sw-text-strong);
  }
  // 自绘下拉（模型/工作区/权限同口径）：按钮复用 tbtn 工具按钮样式，
  // 弹出列表向上展开（输入框在窗口底部，向下会溢出），白底圆角阴影与既有卡片同口径；
  // 选中项浅橙底+橙色勾选，悬停/键盘高亮浅底，不用原生 select 的蓝色高亮列表
  .menuWrap {
    position: relative;
    flex: 0 1 auto;
    min-width: 0;
  }
  .tools .menuBtn {
    max-width: 150px;
    .menuBtnLabel {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .chev {
      width: 12px;
      height: 12px;
      flex: none;
      transition: transform 0.15s;
      &.up {
        transform: rotate(180deg);
      }
    }
    // 展开态：浅底加深字色，与 tbtn 选中态同口径
    &.open {
      background: var(--sw-sidebar-hover);
      color: var(--sw-text-strong);
    }
  }
  // 模型名通常较长，按钮上限比工作区/权限放宽，超出仍省略
  .tools .modelBtn {
    max-width: 190px;
  }
  .menuList {
    position: absolute;
    bottom: calc(100% + 6px);
    left: 0;
    z-index: 50;
    min-width: 200px;
    max-width: 300px;
    max-height: 280px;
    overflow-y: auto;
    background: #fff;
    border: 1px solid var(--sw-border);
    border-radius: 12px;
    box-shadow: 0 12px 36px #1f293714;
    padding: 6px;
  }
  .tools .menuItem {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    height: auto;
    padding: 8px 10px;
    border: 0;
    border-radius: 8px;
    background: transparent;
    font-size: 13px;
    line-height: 1.4;
    color: var(--sw-text);
    text-align: left;
    justify-content: flex-start;
    white-space: nowrap;
    // 悬停/键盘高亮：浅底，与工具按钮 hover 同口径
    &:hover,
    &.highlighted {
      background: #f3f1ed;
    }
    // 选中项：浅橙底，勾选与主文案橙色系
    &.selected {
      background: var(--sw-accent-soft);
      .menuCheck {
        color: var(--sw-accent);
      }
      .menuItemMain {
        color: var(--sw-accent-hover);
        font-weight: 600;
      }
    }
    .menuCheck {
      width: 14px;
      flex: none;
      font-size: 12px;
      font-weight: 700;
    }
    .menuItemMain {
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .menuItemSub {
      color: var(--sw-faint);
      font-size: 12px;
      overflow: hidden;
      text-overflow: ellipsis;
    }
  }
  .tbtn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  .tbtn.on {
    background: var(--sw-sidebar-hover);
    color: var(--sw-text-strong);
    font-weight: 700;
  }
  .voiceBtn {
    position: relative;
  }
  .voiceBtn.rec {
    color: var(--sw-danger);
    background: #fef2f2;
  }
  .voiceBtn.rec::before,
  .voiceBtn.rec::after {
    content: '';
    position: absolute;
    inset: 2px;
    border: 1.5px solid #f87171;
    border-radius: 50%;
    animation: vpulse 1.4s ease-out infinite;
  }
  .voiceBtn.rec::after {
    animation-delay: 0.7s;
  }
  @keyframes vpulse {
    0% {
      transform: scale(0.55);
      opacity: 0.9;
    }
    100% {
      transform: scale(1.25);
      opacity: 0;
    }
  }
  .send {
    margin-left: auto;
    width: 36px;
    height: 36px;
    border-radius: 50%;
    padding: 0;
    font-size: 17px;
    line-height: 1;
    background: var(--sw-accent);
    border-color: var(--sw-accent);
    color: #fff;
    &:hover {
      background: var(--sw-accent-hover);
    }
    &:disabled {
      background: #d1d5db;
      border-color: #d1d5db;
      color: #fff;
      cursor: not-allowed;
      opacity: 1;
    }
  }
}
</style>

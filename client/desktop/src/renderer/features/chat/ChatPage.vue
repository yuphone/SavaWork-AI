<script setup lang="ts">
/**
 * 聊天页：登录后的主界面，左侧服务端会话列表 + 右侧消息流与输入框。
 *
 * 职责：初始化真实会话、游标历史与生成恢复；渲染 Markdown 回答、出处、
 * 路线/阶段、待确认选项、附件状态、评分与可选反馈；固定推荐问题只填入
 * 输入框；分享/导出第一版隐藏入口；上下文摘要本人只读查看。
 * 数据与接口动作都在 chat store，本页只做展示、滚动与交互转发。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import { useAuthStore } from '@/features/auth/store'
import { useDemoStore } from '@/lib/demo/store'
import { desktop } from '@/lib/desktop'
import { renderMarkdown } from '@/lib/markdown'
import { apiErrorMessage } from '@/lib/api/permissions'
import type {
  ChatAttachment,
  ChatMessage,
  ConfirmationOption,
  ContextSummaryDetail,
} from '@/lib/api/chat'
import ChatInput from './components/ChatInput.vue'
import ConversationList from './components/ConversationList.vue'
import { useChatStore } from './store'
import { isThinkingOpen, isThinkingVisible } from './thinking'
import { useModelsStore } from './modelStore'

/** 国际化取词函数与当前语言：切换语言刷新列表文案但不丢会话与消息。 */
const { t, locale } = useI18n()
/** 聊天 store：服务端会话、消息、生成与全部动作来源。 */
const chat = useChatStore()
/** 全局 toast store：操作反馈。 */
const demo = useDemoStore()
/** 可用模型 store：失败消息切换模型与当前模型状态。 */
const modelsStore = useModelsStore()
/** 登录态 store：当前用户姓名首字头像。 */
const auth = useAuthStore()
/** 消息列表滚动容器引用：自动滚动与上滚加载保持位置。 */
const msgsEl = ref<HTMLElement | null>(null)
/** 输入框组件引用：推荐问题填入、修改问题与确认选项承接。 */
const inputRef = ref<InstanceType<typeof ChatInput> | null>(null)
/** 是否贴近消息底部：贴近时流式增量自动滚动，用户上看历史时不强制拉回。 */
const nearBottom = ref(true)
/** 评分反馈草稿：按消息标识保存，点分后展开可选填写。 */
const feedbackDrafts = ref<Record<string, string>>({})
/** 思考区块手动展开状态：未切换时生成中展开、完成自动折叠。 */
const thinkingOpen = ref<Record<string, boolean>>({})
/** 正在展开反馈输入的回答标识集合。 */
const feedbackOpen = ref<Record<string, boolean>>({})
/** 上下文摘要弹窗是否打开。 */
const summaryOpen = ref(false)
/** 上下文摘要加载中标记。 */
const summaryLoading = ref(false)
/** 上下文摘要详情；未加载或加载失败时为 null。 */
const summary = ref<ContextSummaryDetail | null>(null)
/** 欢迎区固定推荐问题：点击只填入输入框，不直接发送、不调动态推荐接口。 */
const chips = computed(() => [t('chat.chip1'), t('chat.chip2'), t('chat.chip3'), t('chat.chip4')])

/**
 * 初始化聊天页：拉服务端会话并打开最近一条、恢复生成订阅；
 * 失败 toast 服务端原因，不展示演示会话。
 */
async function initialize(): Promise<void> {
  try {
    await chat.initialize()
    await scrollToBottom()
  } catch (err) {
    demo.toast(t('chat.loadFailed', { message: apiErrorMessage(err, t) }))
  }
}
onMounted(() => void initialize())
// 切语言只刷新会话列表与模型文案，store 保留当前会话和消息不丢
watch(locale, () => void initialize())
// 消息正文变化时贴近底部才自动滚动；用户上看历史不强制拉回
watch(
  () => chat.messages.map((m) => `${m.id}:${m.content.length}:${m.reasoningContent?.length ?? 0}:${m.status ?? ''}`).join('|'),
  async () => {
    if (nearBottom.value) await scrollToBottom()
  },
)
/** 滚到消息底部：等 DOM 更新后设置滚动位置。 */
async function scrollToBottom(): Promise<void> {
  await nextTick()
  if (msgsEl.value) msgsEl.value.scrollTop = msgsEl.value.scrollHeight
}
/**
 * 消息区滚动回调：记录是否贴近底部；滚到顶部且有更早消息时游标加载，
 * 加载后按新增高度补偿 scrollTop，保持阅读位置不跳动。
 */
async function onMessagesScroll(): Promise<void> {
  /** el：消息滚动容器。 */
  const el = msgsEl.value
  if (!el) return
  nearBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 120
  if (el.scrollTop > 40 || !chat.hasMore || chat.olderLoading) return
  /** beforeHeight：加载前内容总高度。 */
  const beforeHeight = el.scrollHeight
  try {
    /** loaded：是否实际加载了更早消息。 */
    const loaded = await chat.loadOlder()
    if (loaded) {
      await nextTick()
      el.scrollTop += el.scrollHeight - beforeHeight
    }
  } catch (err) {
    demo.toast(t('chat.loadFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 点击固定推荐问题：只填入输入框并聚焦，用户确认后再发送。
 * @param question 推荐问题文案。
 */
function fillQuestion(question: string): void {
  inputRef.value?.setText(question)
}
/**
 * 切换到另一个可用模型：失败消息入口，成功 toast 新模型名。
 */
function switchModel(): void {
  /** next：切换后的模型条目。 */
  const next = modelsStore.switchToAnother()
  demo.toast(
    next ? t('chat.switchedModelToast', { model: next.modelName }) : t('chat.noOtherModelToast'),
  )
}
/**
 * 切换思考区块展开状态：记录用户手动选择，覆盖自动折叠默认。
 * @param msg 回答消息。
 */
function toggleThinking(msg: ChatMessage): void {
  thinkingOpen.value[msg.id] = !isThinkingOpen(msg, thinkingOpen.value[msg.id])
}
/**
 * 判断回答是否可评分：已完成，或已停止且有正文；生成中/失败不可评分。
 * @param msg 回答消息。
 * @returns 是否显示评分行。
 */
function canRate(msg: ChatMessage): boolean {
  return (
    msg.role === 'assistant' &&
    (msg.status === 'completed' || (msg.status === 'stopped' && Boolean(msg.content.trim())))
  )
}
/**
 * 给回答评分并展开可选反馈：先保存分数，低分重点引导但不强制填写。
 * @param msg 被评分回答。
 * @param score 分数 0–10。
 */
async function rate(msg: ChatMessage, score: number): Promise<void> {
  feedbackOpen.value[msg.id] = true
  if (feedbackDrafts.value[msg.id] === undefined) {
    feedbackDrafts.value[msg.id] = msg.feedback ?? ''
  }
  try {
    await chat.rate(msg, score, feedbackDrafts.value[msg.id])
    demo.toast(t('chat.ratedToast', { score }))
  } catch (err) {
    demo.toast(t('chat.rateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 保存评分反馈：沿用当前分数提交可选一句话纠错，未评分时不提交。
 * @param msg 已评分回答。
 */
async function saveFeedback(msg: ChatMessage): Promise<void> {
  if (msg.rating === undefined) return
  try {
    await chat.rate(msg, msg.rating, feedbackDrafts.value[msg.id] ?? '')
    demo.toast(t('chat.feedbackSaved'))
  } catch (err) {
    demo.toast(t('chat.rateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 复制回答正文到剪贴板；未授权本地能力时提示开启。
 * @param msg 要复制的回答。
 */
async function copyAns(msg: ChatMessage): Promise<void> {
  /** ok：剪贴板是否写入成功。 */
  const ok = await desktop.clipboardWrite(msg.content)
  demo.toast(ok ? t('chat.copiedToast') : t('chat.clipboardDeniedToast'))
}
/**
 * 重新生成指定回答：沿用输入框当前模型与工具行选项，新回答原位替换。
 * @param msg 要重新生成的回答。
 */
async function regen(msg: ChatMessage): Promise<void> {
  /** options：输入框当前发送选项；组件未挂载时无法组装。 */
  const options = inputRef.value?.currentOptions()
  if (!options?.modelId) {
    demo.toast(t('chat.noModelSelected'))
    return
  }
  try {
    await chat.regenerate(msg, options)
  } catch (err) {
    demo.toast(t('chat.regenerateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 修改指定问题：原问题填回输入框并记录原消息，发送走 edit 接口。
 * @param msg 要修改的用户消息。
 */
function editQ(msg: ChatMessage): void {
  inputRef.value?.setText(msg.content, msg.id)
  demo.toast(t('chat.filledBackToast'))
}
/**
 * 点选待确认选项：经输入框当前模型与工具行承接发送。
 * @param msg 带待确认内容的回答。
 * @param option 被点选选项。
 */
async function chooseConfirmation(msg: ChatMessage, option: ConfirmationOption): Promise<void> {
  await inputRef.value?.submitConfirmation(msg.id, option.id, option.label)
}
/**
 * 附件状态文案：解析状态、静态解读、截断与服务端说明组合展示。
 * @param attachment 服务端附件。
 * @returns 标签辅助文案。
 */
function attachmentStatus(attachment: ChatAttachment): string {
  /** parts：状态文案片段。 */
  const parts: string[] = []
  if (attachment.parseStatus === 'ready') parts.push(t('chat.attachmentReady'))
  else if (attachment.parseStatus === 'pending_parse') parts.push(t('chat.attachmentPendingParse'))
  else if (attachment.parseStatus === 'not_parsed') parts.push(t('chat.attachmentNotParsed'))
  else parts.push(t('chat.attachmentFailed'))
  if (attachment.analysisMode === 'static_text') parts.push(t('chat.attachmentStaticText'))
  if (attachment.analysisMode === 'vision') parts.push(t('chat.attachmentVision'))
  if (attachment.analysisMode === 'mineru') parts.push(t('chat.attachmentMineru'))
  if (attachment.extractedTextTruncated) parts.push(t('chat.attachmentTruncated'))
  if (attachment.parseMessage) parts.push(attachment.parseMessage)
  return parts.join(' · ')
}
/**
 * 路线文案：五路名称按当前语言展示，未开通状态由服务端 statusLabel 优先。
 * @param msg 回答消息。
 * @returns 路线展示文案；无路线为空串。
 */
function routeLabel(msg: ChatMessage): string {
  if (!msg.route) return ''
  // 待确认消息正文已经说明状态，不再重复显示路线小字
  if (msg.confirmation) return ''
  if (msg.route.statusLabel) {
    // 正文已包含同一状态文案时不重复展示
    return msg.content?.includes(msg.route.statusLabel)
      ? ''
      : msg.route.statusLabel
  }
  if (msg.route.primary === 'attachment') return t('chat.routeAttachment')
  if (msg.route.primary === 'knowledge') return t('chat.routeKnowledge')
  if (msg.route.primary === 'web') return t('chat.routeWeb')
  if (msg.route.primary === 'tool') return t('chat.routeTool')
  return t('chat.routeGeneral')
}
/**
 * 摘要未完成不完整提示文案：回答用到图片/表格摘要尚未生成完的资料时
 * 明示回答可能不完整，不冒充完整（MinerU 对接双透明口径）。
 * 判定看回答级 summaryIncomplete 或任一出处级 summaryIncomplete；
 * 出处带资料名时点名提示。知识库检索未接入、服务端未下发字段时
 * 返回空串，界面不显示，不假装有提示机制已生效。
 * @param msg 回答消息。
 * @returns 提示文案；无需提示时为空串。
 */
function summaryIncompleteLabel(msg: ChatMessage): string {
  if (msg.role !== 'assistant') return ''
  // names：摘要未完成出处资料名，去重后点名展示
  const names = [
    ...new Set((msg.sources ?? []).filter((src) => src.summaryIncomplete).map((src) => src.title)),
  ]
  if (!msg.summaryIncomplete && !names.length) return ''
  return names.length
    ? t('chat.summaryIncompleteNoticeNamed', { names: names.join(t('chat.sourceSeparator')) })
    : t('chat.summaryIncompleteNotice')
}
/**
 * 任务状态文案：以服务端 taskStatus 为准，只反映回答进度。
 * @returns 当前任务状态文案。
 */
function taskStatusLabel(): string {
  /** status：当前会话任务状态。 */
  const status = chat.currentConversation?.taskStatus
  if (chat.generating || status === 'running') return t('chat.taskRunning')
  if (status === 'waiting_confirmation') return t('chat.taskWaiting')
  if (status === 'completed') return t('chat.taskCompleted')
  if (status === 'failed') return t('chat.taskFailed')
  return t('chat.taskPendingState')
}
/**
 * 打开上下文摘要弹窗并拉本人只读详情：未压缩等状态也如实展示。
 */
async function openSummary(): Promise<void> {
  summaryOpen.value = true
  summaryLoading.value = true
  summary.value = null
  try {
    summary.value = await chat.loadContextSummary()
  } catch (err) {
    demo.toast(t('chat.summaryLoadFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    summaryLoading.value = false
  }
}
/**
 * 摘要状态文案：正文不可用时按状态说明，不编造摘要。
 * @returns 状态说明；摘要可用时为空串。
 */
function summaryStateLabel(): string {
  if (!summary.value) return ''
  if (summary.value.status === 'none') return t('chat.summaryNone')
  if (summary.value.status === 'generating') return t('chat.summaryGenerating')
  if (summary.value.status === 'stale') return t('chat.summaryStale')
  if (summary.value.status === 'failed') return t('chat.summaryFailed')
  return ''
}
</script>

<template>
  <!-- 顶栏：模式标语、本人摘要入口与用户头像；分享/导出第一版隐藏 -->
  <header class="chatHeader">
    <span class="modeTip">{{ chat.mode === 'chat' ? t('chat.title') : t('chat.taskTitle') }}</span>
    <div class="spacer" />
    <button v-if="chat.currentConversation" class="headBtn" @click="openSummary">
      {{ t('chat.summaryView') }}
    </button>
    <div class="avatar">{{ auth.user?.name?.[0] ?? t('chat.userAvatarFallback') }}</div>
  </header>
  <section class="chatSec">
    <ConversationList />
    <div class="chatMain">
      <div ref="msgsEl" class="msgs" @scroll="onMessagesScroll">
        <div v-if="chat.messagesLoading" class="msgsState">{{ t('chat.messagesLoading') }}</div>
        <div v-else-if="chat.hasMore" class="msgsState">
          {{ chat.olderLoading ? t('chat.loadingOlder') : t('chat.loadOlder') }}
        </div>
        <!-- 欢迎区：固定推荐问题点击只填入输入框 -->
        <div v-if="chat.showWelcome" class="welcome">
          <h1>{{ t('chat.welcomeTitle') }}</h1>
          <p>{{ t('chat.welcomeDesc') }}</p>
          <div class="chips">
            <button v-for="c in chips" :key="c" class="chip" @click="fillQuestion(c)">
              {{ c }}
            </button>
          </div>
        </div>
        <div
          v-for="msg in chat.messages"
          :key="msg.id"
          class="msg"
          :class="{ me: msg.role === 'user' }"
        >
          <div class="mav">
            {{
              msg.role === 'user'
                ? (auth.user?.name?.[0] ?? t('chat.userAvatarFallback'))
                : t('chat.aiAvatar')
            }}
          </div>
          <div class="msgCol">
            <div class="who">{{ msg.role === 'user' ? t('chat.meName') : t('chat.aiName') }}</div>
            <div class="body">
              <!-- 思考过程：真实深度思考才显示，生成中展开、完成自动折叠留入口 -->
              <div v-if="isThinkingVisible(msg)" class="thinkingBox">
                <button class="ghostBtn thinkingHead" @click="toggleThinking(msg)">
                  {{
                    msg.status === 'generating' ? t('chat.thinking') : t('chat.thinkingDone')
                  }}
                  ·
                  {{
                    isThinkingOpen(msg, thinkingOpen[msg.id])
                      ? t('chat.thinkingCollapse')
                      : t('chat.thinkingExpand')
                  }}
                </button>
                <div
                  v-if="isThinkingOpen(msg, thinkingOpen[msg.id]) && msg.reasoningContent"
                  class="thinkingBody"
                >
                  {{ msg.reasoningContent }}
                </div>
              </div>
              <!-- Markdown 安全渲染：renderMarkdown 已转义原始 HTML 并消毒，代码只显示不执行 -->
              <!-- eslint-disable-next-line vue/no-v-html -->
              <div v-if="msg.content" class="mdBody" v-html="renderMarkdown(msg.content)" />
              <div v-else-if="msg.status === 'generating'" class="genState">
                {{ chat.progressLabel || t('chat.generating') }}
              </div>
              <!-- 用户附件真实状态 -->
              <div v-if="msg.attachments?.length" class="msgAttachments">
                <span v-for="att in msg.attachments" :key="att.id" class="msgAttachment">
                  {{ att.name }} · {{ attachmentStatus(att) }}
                </span>
              </div>
              <!-- 路线/阶段状态：未开通路线如实展示，不伪造出处或交付 -->
              <div v-if="msg.role === 'assistant' && routeLabel(msg)" class="routeState">
                {{ routeLabel(msg) }}
              </div>
              <div
                v-if="msg.status === 'generating' && msg.content && chat.progressLabel"
                class="genState"
              >
                {{ chat.progressLabel }}
              </div>
              <!-- 出处：服务端真实下发才显示 -->
              <div v-if="msg.sources?.length" class="src">
                {{ t('chat.sourcesTitle') }}：
                <span v-for="(src, i) in msg.sources" :key="`${src.title}-${i}`">
                  {{ src.title }}<template v-if="src.page"> · {{ src.page }}</template>
                  <template v-if="i < msg.sources.length - 1">；</template>
                </span>
              </div>
              <!-- 摘要未完成不完整提示：服务端下发标记才显示，无数据不占位 -->
              <div v-if="summaryIncompleteLabel(msg)" class="summaryIncompleteNotice" role="note">
                {{ summaryIncompleteLabel(msg) }}
              </div>
              <!-- 待确认选项：点选承接发送，也可自由输入 -->
              <div v-if="msg.confirmation" class="confirmation">
                <!-- 正文与待确认问题相同时只显示一次，避免同一句话出现两遍 -->
                <div
                  v-if="(msg.content || '').trim() !== (msg.confirmation.prompt || '').trim()"
                  class="confirmationPrompt"
                >
                  {{ msg.confirmation.prompt || t('chat.confirmationTitle') }}
                </div>
                <div class="confirmationBtns">
                  <button
                    v-for="option in msg.confirmation.options"
                    :key="option.id"
                    class="ghostBtn"
                    :disabled="chat.generating || chat.sending"
                    :title="option.description"
                    @click="chooseConfirmation(msg, option)"
                  >
                    {{ option.label }}
                  </button>
                </div>
              </div>
              <!-- 失败状态：保留问题与失败原因，提供重新生成/切换模型 -->
              <div v-if="msg.status === 'failed'" class="errBox">
                <div>{{ msg.errorMessage || t('chat.answerFailed') }}</div>
                <div class="errBtns">
                  <button class="primary" @click="regen(msg)">{{ t('chat.retry') }}</button>
                  <button class="ghostBtn" @click="switchModel">{{ t('chat.switchModel') }}</button>
                </div>
              </div>
            </div>
            <div v-if="msg.role === 'user'" class="msgActions">
              <button class="actBtn" :disabled="chat.generating" @click="editQ(msg)">
                {{ t('chat.editQuestion') }}
              </button>
            </div>
            <div v-else-if="msg.status !== 'generating'" class="msgFoot">
              <span class="footBtns">
                <button class="actBtn ico" :title="t('chat.copyAnswer')" @click="copyAns(msg)">
                  ⧉
                </button>
                <button
                  class="actBtn ico"
                  :title="t('chat.regenerate')"
                  :disabled="chat.generating || chat.sending"
                  @click="regen(msg)"
                >
                  ↻
                </button>
              </span>
              <span v-if="canRate(msg)" class="rate">
                {{ t('chat.rateLabel') }}
                <button
                  v-for="i in 11"
                  :key="i - 1"
                  :class="{ sel: msg.rating === i - 1 }"
                  @click="rate(msg, i - 1)"
                >
                  {{ i - 1 }}
                </button>
              </span>
            </div>
            <!-- 可选纠错反馈：点分后展开，低分重点引导但不强制 -->
            <div v-if="canRate(msg) && feedbackOpen[msg.id]" class="feedbackRow">
              <input
                v-model="feedbackDrafts[msg.id]"
                maxlength="500"
                :placeholder="t('chat.feedbackPlaceholder')"
              >
              <button class="ghostBtn" @click="saveFeedback(msg)">
                {{ t('chat.feedbackSave') }}
              </button>
            </div>
          </div>
        </div>
      </div>
      <!-- 任务状态条：服务端任务状态与当前阶段，不冒充工具交付 -->
      <div v-if="chat.mode === 'task'" class="taskBar">
        <b>{{ t('chat.taskMode') }}</b> · {{ t('chat.statusLabel') }}
        <span style="color: #1d4ed8">{{ taskStatusLabel() }}</span>
        <template v-if="chat.progressLabel"> · {{ chat.progressLabel }}</template>
        <div class="steps">{{ t('chat.taskSteps') }}</div>
      </div>
      <ChatInput ref="inputRef" />
    </div>
  </section>
  <!-- 上下文摘要只读弹窗：本人查看结构化正文，第一版不提供编辑 -->
  <Modal v-if="summaryOpen" :title="t('chat.summaryTitle')" @close="summaryOpen = false">
    <div v-if="summaryLoading" class="summaryState">{{ t('chat.summaryLoading') }}</div>
    <template v-else-if="summary">
      <p v-if="summary.version" class="summaryMeta">
        {{
          t('chat.summaryMeta', {
            version: summary.version,
            count: summary.coveredMessageCount ?? 0,
          })
        }}
      </p>
      <div v-if="summary.summary" class="summaryBody">
        <h4>{{ t('chat.summaryGoal') }}</h4>
        <p>{{ summary.summary.goal || t('chat.summaryEmptyItem') }}</p>
        <h4>{{ t('chat.summaryDecisions') }}</h4>
        <ul>
          <li v-for="item in summary.summary.confirmedDecisions" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.confirmedDecisions.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryConstraints') }}</h4>
        <ul>
          <li v-for="item in summary.summary.constraintsAndPreferences" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.constraintsAndPreferences.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryFacts') }}</h4>
        <ul>
          <li v-for="item in summary.summary.keyEntitiesAndFacts" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.keyEntitiesAndFacts.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryCompleted') }}</h4>
        <ul>
          <li v-for="item in summary.summary.completedItems" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.completedItems.length">{{ t('chat.summaryEmptyItem') }}</li>
        </ul>
        <h4>{{ t('chat.summaryOpen') }}</h4>
        <ul>
          <li v-for="item in summary.summary.openItems" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.openItems.length">{{ t('chat.summaryEmptyItem') }}</li>
        </ul>
      </div>
      <div v-else class="summaryState">{{ summaryStateLabel() }}</div>
    </template>
    <div class="modalBtns">
      <button class="primary" @click="summaryOpen = false">{{ t('common.close') }}</button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
.chatHeader {
  height: 54px;
  background: #fff;
  border-bottom: 1px solid #f0f1f4;
  flex: none;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 0 20px;
  .modeTip {
    color: var(--sw-muted);
    font-size: 14px;
  }
  .spacer {
    flex: 1;
  }
  .headBtn {
    border: 1px solid #e5e7eb;
    background: #fff;
    border-radius: 8px;
    padding: 7px 11px;
    height: auto;
    font-size: 13px;
  }
  .avatar {
    width: 32px;
    height: 32px;
    border-radius: 50%;
    background: #ffedd5;
    color: var(--sw-accent);
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
  }
}
.chatSec {
  display: flex;
  flex-direction: row;
  flex: 1;
  min-height: 0;
  background: #fff;
}
.chatMain {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.msgs {
  flex: 1;
  overflow: auto;
  padding: 20px 16px;
  background: #fff;
}
.welcome {
  margin: 28px 4px 0;
  h1 {
    font-size: 22px;
    color: var(--sw-text-strong);
  }
  p {
    color: var(--sw-muted);
  }
  .chips {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 22px;
  }
  .chip {
    background: var(--sw-sidebar-bg);
    border: 1px solid var(--sw-border);
    color: #374151;
    border-radius: 999px;
    padding: 8px 15px;
    height: auto;
    &:hover {
      border-color: #d8d5cf;
      color: var(--sw-text-strong);
      background: var(--sw-sidebar-hover);
    }
  }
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
    word-break: break-word;
  }
  .src {
    font-size: 12px;
    color: var(--sw-blue);
    margin-top: 9px;
  }
  .thinkingBox {
    margin-bottom: 8px;
  }
  .thinkingHead {
    font-size: 12px;
    padding: 4px 10px;
  }
  .thinkingBody {
    margin-top: 6px;
    padding: 8px 10px;
    border-left: 3px solid var(--sw-border);
    color: var(--sw-muted);
    font-size: 13px;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .applyBtn {
    margin-top: 8px;
  }
  .errBtns {
    margin-top: 8px;
    display: flex;
    gap: 8px;
  }
  .msgActions {
    margin-top: 6px;
  }
  .msgFoot {
    display: flex;
    align-items: center;
    gap: 24px;
    margin-top: 6px;
  }
  .footBtns {
    display: flex;
    gap: 6px;
  }
  .actBtn {
    border: 0;
    background: transparent;
    color: #9aa3b2;
    font-size: 12px;
    padding: 5px 10px;
    border-radius: 8px;
    height: auto;
    &:hover {
      background: #f3f1ed;
      color: #374151;
    }
    &.ico {
      font-size: 15px;
      padding: 4px 7px;
      color: #8a94a6;
      &:hover {
        color: var(--sw-text-strong);
      }
    }
  }
  .rate {
    font-size: 12px;
    color: #b6bcc7;
    button {
      width: 22px;
      height: 20px;
      padding: 0;
      font-size: 11px;
      color: #9aa3b2;
      border: 1px solid var(--sw-border);
      background: transparent;
      border-radius: 6px;
      margin-left: 2px;
      &:hover {
        background: #f3f1ed;
        color: #374151;
      }
      &.sel {
        background: #374151;
        border-color: #374151;
        color: #fff;
      }
    }
  }
}
.taskBar {
  margin: 0 16px 10px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 12px;
  padding: 12px 16px;
  font-size: 13px;
  .steps {
    margin-top: 8px;
    color: #374151;
  }
}
.msgsState {
  text-align: center;
  color: var(--sw-faint);
  font-size: 12.5px;
  padding: 4px 0 14px;
}
.mdBody {
  white-space: normal;
  :deep(p) {
    margin: 0 0 8px;
    &:last-child {
      margin-bottom: 0;
    }
  }
  :deep(pre) {
    overflow-x: auto;
    background: #fff;
    border: 1px solid #f0eee9;
    border-radius: 10px;
    padding: 10px 12px;
  }
  :deep(code) {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
  }
}
.genState,
.routeState {
  color: var(--sw-faint);
  font-size: 12.5px;
  margin-top: 8px;
}
// 摘要未完成不完整提示：出处下方小字警示，与路线状态同字号、橙色提醒不抢正文
.summaryIncompleteNotice {
  color: var(--sw-accent);
  font-size: 12.5px;
  margin-top: 8px;
  line-height: 1.5;
}
.msgAttachments {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
  .msgAttachment {
    background: #fff;
    border: 1px solid #e5e0d8;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 12px;
    color: var(--sw-muted);
  }
}
.confirmation {
  margin-top: 12px;
  .confirmationPrompt {
    font-weight: 600;
    margin-bottom: 8px;
  }
  .confirmationBtns {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
}
.errBox {
  margin-top: 10px;
  color: #b91c1c;
}
.feedbackRow {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  input {
    flex: 1;
    min-width: 0;
    padding: 7px 10px;
    height: auto;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    background: #fff;
  }
}
.summaryState,
.summaryMeta {
  color: var(--sw-muted);
  line-height: 1.7;
}
.summaryBody {
  max-height: 55vh;
  overflow-y: auto;
  line-height: 1.7;
  h4 {
    margin: 16px 0 6px;
    font-size: 14px;
  }
  p,
  ul {
    margin: 0;
  }
  ul {
    padding-left: 20px;
  }
}
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>

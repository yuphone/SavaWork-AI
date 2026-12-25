<script setup lang="ts">
/**
 * 聊天页：登录后的主界面，左侧会话列表 + 右侧消息流与输入框。
 *
 * 职责：渲染当前会话的消息（含出处、评分、复制、重新生成、修改问题再发），
 * 空会话时显示欢迎区与快捷问题；任务模式额外显示任务状态条；
 * 回答涉及无权限资料时，提供「一键申请权限」弹窗并提交到演示申请列表。
 * 消息数据与发送逻辑都在 chat store，本页只做展示与交互转发。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import { useAuthStore } from '@/features/auth/store'
import { useDemoStore } from '@/lib/demo/store'
import { desktop } from '@/lib/desktop'
import { nowStamp } from '@/lib/format'
import ChatInput from './components/ChatInput.vue'
import ConversationList from './components/ConversationList.vue'
import { useChatStore, type Msg } from './store'
import { useModelsStore } from './modelStore'

/** 国际化取词函数：本页全部界面文案经 t() 按当前语言取词，切换语言即时生效。 */
const { t } = useI18n()
/** 聊天 store：当前会话、消息流、模式与发送/重新生成等状态和 action 的来源。 */
const chat = useChatStore()
/** 演示 store：toast 反馈与权限申请列表等演示数据（模型已接真实接口）。 */
const demo = useDemoStore()
/** 可用模型 store：模型超时消息「切换模型」时切到另一个真实可用模型。 */
const modelsStore = useModelsStore()
/** 登录态 store：取当前用户姓名首字做顶栏与消息头像。 */
const auth = useAuthStore()
/** 消息列表滚动容器的 DOM 引用，新消息/流式吐字时靠它自动滚到底部。 */
const msgsEl = ref<HTMLElement | null>(null)
/** 输入框组件实例引用，「修改问题再发」时调用它暴露的 setText 把原问题填回输入框。 */
const inputRef = ref<InstanceType<typeof ChatInput> | null>(null)
/** 「申请查看权限」弹窗是否打开。 */
const applyOpen = ref(false)
/** 权限申请弹窗里填写的申请理由，必填，提交后清空。 */
const applyReason = ref('')
/** 欢迎区的快捷问题文案（随当前语言取词），点击即以默认选项（不联网、非深度思考、无附件）直接发送。 */
const chips = computed(() => [t('chat.chip1'), t('chat.chip2'), t('chat.chip3'), t('chat.chip4')])

// 监听全部消息正文拼接成的字符串：新消息入列或流式吐字都会触发，
// 等 DOM 更新后把消息列表滚到底部，保证最新内容始终可见。
watch(
  () => chat.messages.map((x) => x.text).join('|'),
  async () => {
    await nextTick()
    if (msgsEl.value) msgsEl.value.scrollTop = msgsEl.value.scrollHeight
  },
)
/**
 * 输入框 send 事件的回调：把问题与发送选项原样转交 chat store 生成回答。
 * @param q 问题文本（输入框已去首尾空格）。
 * @param opts 发送选项：web 是否联网智能搜索，deep 是否深度思考，attachments 附件文件名列表。
 */
function onSend(q: string, opts: { web: boolean; deep: boolean; attachments: string[] }): void {
  chat.send(q, opts)
}
/**
 * 模型超时消息点「切换模型」：切到另一个可用模型（企业默认优先），
 * 成功 toast 新模型名；没有其他可用模型时 toast 说明，不假装已切换。
 */
function switchModel(): void {
  // next：切换后的模型条目，无其他可用模型时为 null
  const next = modelsStore.switchToAnother()
  demo.toast(
    next ? t('chat.switchedModelToast', { model: next.modelName }) : t('chat.noOtherModelToast'),
  )
}
/**
 * 点击欢迎区快捷问题时直接发送，选项取默认（不联网、非深度思考、无附件）。
 * @param q 快捷问题文案。
 */
function ask(q: string): void {
  chat.send(q, { web: false, deep: false, attachments: [] })
}
/**
 * 给一条 AI 回答评分（0~10 分），分数写回消息并 toast 反馈；低分会被统计用于改进。
 * @param msg 被评分的回答消息。
 * @param i 分数，0~10。
 */
function rate(msg: Msg, i: number): void {
  msg.rating = i
  demo.toast(t('chat.ratedToast', { score: i }))
}
/**
 * 复制一条 AI 回答正文到剪贴板；剪贴板写入属本地能力，未授权时提示先去开启。
 * @param msg 要复制的回答消息。
 */
async function copyAns(msg: Msg): Promise<void> {
  /** 剪贴板是否写入成功；false 多为本地能力未授权，据此给出不同提示。 */
  const ok = await desktop.clipboardWrite(msg.text)
  demo.toast(ok ? t('chat.copiedToast') : t('chat.clipboardDeniedToast'))
}
/** 重新生成最近一次回答：原样重发上一问；从未发过问题时只提示。模型超时消息的「重试」也走这里。 */
function regen(): void {
  if (!chat.lastQ) return demo.toast(t('chat.noRegenToast'))
  chat.send(chat.lastQ, { web: false, deep: false, attachments: [] })
}
/**
 * 「修改问题再发」：把已发送的问题填回输入框并聚焦，用户改完再发送。
 * @param msg 要修改的用户消息。
 */
function editQ(msg: Msg): void {
  inputRef.value?.setText(msg.text)
  demo.toast(t('chat.filledBackToast'))
}
/**
 * 提交权限申请：把申请（申请人、部门、目标文件、理由、时间、待审批状态）
 * 插入演示申请列表最前，关闭弹窗并清空理由，再延时模拟一条管理员待审批通知。
 */
function submitApply(): void {
  /** 去首尾空格后的申请理由；为空不提交（提交按钮也已按此置灰）。 */
  const r = applyReason.value.trim()
  if (!r) return
  demo.applies.unshift({
    who: '张伟',
    dept: '销售部',
    target: '《财务报表.pdf》',
    reason: r,
    time: nowStamp().slice(0, 16),
    status: '待审批',
  })
  applyOpen.value = false
  applyReason.value = ''
  demo.toast(t('chat.applySubmittedToast'))
  setTimeout(
    () =>
      // 申请人与目标文件为演示数据原样插值，通知句式本身按当前语言取词
      demo.toast(
        t('chat.applyAdminNotify', {
          name: '张伟',
          target: '《财务报表.pdf》',
          count: demo.pendingCount,
        }),
      ),
    900,
  )
}
</script>

<template>
  <!-- 顶栏：当前模式标语（聊天随问随答/任务事事有回应）、导出/分享对话与用户头像 -->
  <header class="chatHeader">
    <span class="modeTip">{{ chat.mode === '聊天' ? t('chat.title') : t('chat.taskTitle') }}</span>
    <div class="spacer" />
    <button class="headBtn" @click="demo.toast(t('chat.exportedToast'))">
      {{ t('chat.exportChat') }}
    </button>
    <button class="headBtn" @click="demo.toast(t('chat.shareCopiedToast'))">
      {{ t('chat.shareChat') }}
    </button>
    <div class="avatar">{{ auth.user?.name?.[0] ?? t('chat.userAvatarFallback') }}</div>
  </header>
  <!-- 主体：左侧会话列表 + 右侧聊天区 -->
  <section class="chatSec">
    <ConversationList />
    <div class="chatMain">
      <!-- 消息列表滚动区 -->
      <div ref="msgsEl" class="msgs">
        <!-- 欢迎区：空会话时显示问候语与快捷问题 -->
        <div v-if="chat.showWelcome" class="welcome">
          <h1>{{ t('chat.welcomeTitle') }}</h1>
          <p>{{ t('chat.welcomeDesc') }}</p>
          <div class="chips">
            <button v-for="c in chips" :key="c" class="chip" @click="ask(c)">{{ c }}</button>
          </div>
        </div>
        <!-- 消息气泡：用户消息靠右、AI 回答靠左，含头像、显示名与正文 -->
        <div
          v-for="msg in chat.messages"
          :key="msg.id"
          class="msg"
          :class="{ me: msg.who === 'me' }"
        >
          <div class="mav">
            {{
              msg.who === 'me'
                ? (auth.user?.name?.[0] ?? t('chat.userAvatarFallback'))
                : t('chat.aiAvatar')
            }}
          </div>
          <div class="msgCol">
            <!-- 发送方显示名按 who 在展示层取词，切换语言后历史消息的「我/随应AI」也随之变化 -->
            <div class="who">{{ msg.who === 'me' ? t('chat.meName') : t('chat.aiName') }}</div>
            <div class="body">
              {{ msg.text }}
              <!-- 回答出处/来源说明，无出处时不显示 -->
              <div v-if="msg.src" class="src">{{ msg.src }}</div>
              <!-- 无权限消息：一键申请权限入口 -->
              <template v-if="msg.kind === 'apply'">
                <br><button class="primary applyBtn" @click="applyOpen = true">
                  {{ t('chat.applyBtn') }}
                </button>
              </template>
              <!-- 模型超时消息：重试或切换模型 -->
              <div v-if="msg.kind === 'modelerr'" class="errBtns">
                <button class="primary" @click="regen">{{ t('chat.retry') }}</button>
                <button class="ghostBtn" @click="switchModel">
                  {{ t('chat.switchModel') }}
                </button>
              </div>
            </div>
            <!-- 用户消息底部操作：修改问题再发 -->
            <div v-if="msg.who === 'me'" class="msgActions">
              <button class="actBtn" @click="editQ(msg)">{{ t('chat.editQuestion') }}</button>
            </div>
            <!-- AI 回答底部操作：复制、重新生成；有出处时另有 0~10 分评分行。生成中且尚无正文时不显示 -->
            <div v-else-if="!chat.generating || msg.text" class="msgFoot">
              <span class="footBtns">
                <button class="actBtn ico" :title="t('chat.copyAnswer')" @click="copyAns(msg)">
                  ⧉
                </button>
                <button class="actBtn ico" :title="t('chat.regenerate')" @click="regen">↻</button>
              </span>
              <span v-if="msg.src" class="rate">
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
          </div>
        </div>
      </div>
      <!-- 任务模式状态条：任务状态、工作区、权限与执行步骤 -->
      <div v-if="chat.mode === '任务'" class="taskBar">
        <b>{{ t('chat.taskMode') }}</b> · {{ t('chat.statusLabel')
        }}<span style="color: #1d4ed8">{{ t('chat.taskPending') }}</span> ·
        {{ t('chat.workspaceLabel') }}~/SavaWork · {{ t('chat.permissionLabel')
        }}{{ t('chat.permDefault') }}
        <div class="steps">{{ t('chat.taskSteps') }}</div>
      </div>
      <!-- 输入框：发送事件由 onSend 转交 chat store -->
      <ChatInput ref="inputRef" @send="onSend" />
    </div>
  </section>
  <!-- 申请查看权限弹窗：填写必填的申请理由后提交 -->
  <Modal v-if="applyOpen" :title="t('chat.applyTitle')" @close="applyOpen = false">
    <!-- 目标文件名为演示数据，原样插值进按语言取词的句式 -->
    <p style="margin: 10px 0">{{ t('chat.applyTarget', { target: '《财务报表.pdf》' }) }}</p>
    <p style="margin: 12px 0 8px">
      <b>{{ t('chat.applyReasonLabel') }}</b>
      <span style="color: #dc2626">{{ t('chat.requiredMark') }}</span>
    </p>
    <textarea v-model="applyReason" rows="3" :placeholder="t('chat.applyReasonPlaceholder')" />
    <div class="modalBtns">
      <button class="primary" :disabled="!applyReason.trim()" @click="submitApply">
        {{ t('chat.submitApply') }}
      </button>
      <button @click="applyOpen = false">{{ t('common.cancel') }}</button>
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
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>

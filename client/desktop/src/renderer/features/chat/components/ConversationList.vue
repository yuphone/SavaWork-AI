<script setup lang="ts">
/**
 * 会话列表组件：聊天页左侧栏，按「聊天 / 任务」分组展示服务端会话。
 *
 * 职责：新建聊天/任务、标题搜索（防抖后服务端 keyword 查询）、打开会话、
 * 双击重命名、删除确认；数据与接口动作都在 chat store，本组件只维护
 * 搜索词、重命名编辑态与防抖定时器。切语言不重拉列表，标题与时间
 * 按当前语言格式化展示，列表本身不丢。
 */
import { onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useChatStore, type Conv } from '../store'
import { useDemoStore } from '@/lib/demo/store'
import { confirmDialog } from '@/components/confirm'
import { apiErrorMessage } from '@/lib/api/permissions'
import { formatListTime } from '@/lib/format'
import type { ConversationKind } from '@/lib/api/chat'

/** 国际化取词函数：界面文案经 t() 按当前语言取词。 */
const { t } = useI18n()
/** 聊天 store：服务端会话列表与全部会话动作来源。 */
const chat = useChatStore()
/** 全局 toast store：操作成功/失败反馈。 */
const demo = useDemoStore()
/** 搜索框关键词：输入防抖后传服务端 keyword，只按标题匹配。 */
const query = ref('')
/** 正在重命名的会话标识；为 null 表示无编辑态。 */
const editingId = ref<string | null>(null)
/** 重命名编辑文本，进入编辑时以原标题填充。 */
const editText = ref('')
/** 搜索防抖定时器句柄；连续输入只发最后一次查询。 */
let searchTimer: ReturnType<typeof setTimeout> | undefined

// 搜索词变化防抖 300ms 后服务端查询；清空恢复完整列表，当前会话不被清空
watch(query, (value) => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    void chat.search(value).catch((err: unknown) => {
      demo.toast(t('chat.loadFailed', { message: apiErrorMessage(err, t) }))
    })
  }, 300)
})
onBeforeUnmount(() => {
  if (searchTimer) clearTimeout(searchTimer)
})

/**
 * 打开一条会话：拉详情与消息并恢复生成订阅，失败 toast 服务端原因。
 * @param c 被点击的会话。
 */
async function open(c: Conv): Promise<void> {
  if (c.id === chat.currentId) return
  try {
    await chat.openConv(c)
  } catch (err) {
    demo.toast(t('chat.openFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 新建并打开空会话：服务端创建，创建中按钮禁用防重复。
 * @param kind 会话类型 chat/task。
 */
async function newConv(kind: ConversationKind): Promise<void> {
  try {
    await chat.newConv(kind)
    query.value = ''
    demo.toast(t(kind === 'task' ? 'chat.createdTaskToast' : 'chat.createdChatToast'))
  } catch (err) {
    demo.toast(t('chat.createFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 进入重命名编辑态。
 * @param c 被双击标题的会话。
 */
function startRename(c: Conv): void {
  editingId.value = c.id
  editText.value = c.title
}
/**
 * 保存重命名：非空且有变化才调服务端，失败保留原标题并提示；Esc 取消不保存。
 * @param c 正在编辑的会话。
 */
async function saveRename(c: Conv): Promise<void> {
  if (editingId.value !== c.id) return
  editingId.value = null
  /** title：去首尾空格后的新标题，截到契约 100 字上限。 */
  const title = editText.value.trim().slice(0, 100)
  if (!title || title === c.title) return
  try {
    await chat.renameConv(c, title)
    demo.toast(t('chat.renamedToast'))
  } catch (err) {
    demo.toast(t('chat.renameFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 删除会话：应用内确认后服务端逻辑删除，删当前会话由 store 打开下一条。
 * @param c 点了删除叉号的会话。
 */
async function del(c: Conv): Promise<void> {
  if (
    !(await confirmDialog({ message: t('chat.deleteConfirm', { title: displayTitle(c) }), danger: true }))
  ) {
    return
  }
  try {
    await chat.deleteConv(c)
    demo.toast(t('chat.deletedToast'))
  } catch (err) {
    demo.toast(t('chat.deleteFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 会话显示标题：服务端新会话默认新对话/新任务，历史空标题前端兜底。
 * @param c 会话条目。
 * @returns 可见标题，不出现空白行。
 */
function displayTitle(c: Conv): string {
  return c.title.trim() || t(c.kind === 'task' ? 'chat.newTaskTitle' : 'chat.newChatTitle')
}

/**
 * 会话列表时间文案：最近消息时间优先，无消息用创建时间，按当前语言相对日格式化。
 * @param c 会话条目。
 * @returns 列表时间文本；时间解析失败回落原始字符串。
 */
function convTime(c: Conv): string {
  /** iso：参与排序与展示的时间。 */
  const iso = c.lastMessageAt ?? c.createdAt
  /** date：解析后的本地时刻。 */
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : formatListTime(date)
}
/**
 * 任务状态文案：只反映回答进度，不冒充外部工具交付。
 * @param c 会话条目。
 * @returns 任务状态文案；聊天或无状态为空串。
 */
function taskStatusLabel(c: Conv): string {
  if (c.kind !== 'task' || !c.taskStatus) return ''
  if (c.taskStatus === 'running') return t('chat.taskRunning')
  if (c.taskStatus === 'waiting_confirmation') return t('chat.taskWaiting')
  if (c.taskStatus === 'completed') return t('chat.taskCompleted')
  if (c.taskStatus === 'failed') return t('chat.taskFailed')
  return t('chat.taskPendingState')
}
</script>

<template>
  <div class="convList">
    <!-- 列表头部：标题、新建聊天/任务按钮与服务端标题搜索框 -->
    <div class="clHead">
      <b>{{ t('chat.convListTitle') }}</b>
      <div class="clBtns">
        <button :disabled="chat.creating" @click="newConv('chat')">
          {{ t('chat.newChatBtn') }}
        </button>
        <button :disabled="chat.creating" @click="newConv('task')">
          {{ t('chat.newTaskBtn') }}
        </button>
      </div>
      <input v-model="query" :placeholder="t('chat.searchPlaceholder')">
    </div>
    <!-- 会话分组列表：先聊天后任务，数据为服务端列表/搜索结果 -->
    <div class="convItems">
      <div v-if="chat.listLoading && !chat.convs.length" class="listState">
        {{ t('chat.listLoading') }}
      </div>
      <div v-else-if="!chat.convs.length" class="listState">
        {{ query.trim() ? t('chat.searchEmpty') : t('chat.listEmpty') }}
      </div>
      <template v-for="g in ['chat', 'task'] as const" :key="g">
        <div class="group">{{ g === 'chat' ? t('chat.groupChat') : t('chat.groupTask') }}</div>
        <div
          v-for="c in chat.convs.filter((x) => x.kind === g)"
          :key="c.id"
          class="conv"
          :class="{ on: c.id === chat.currentId }"
          @click="open(c)"
        >
          <div class="t">
            <input
              v-if="editingId === c.id"
              v-model="editText"
              class="renameInput"
              maxlength="100"
              @click.stop
              @blur="saveRename(c)"
              @keydown.enter="($event.target as HTMLInputElement).blur()"
              @keydown.escape="editingId = null"
            >
            <span
              v-else
              class="title"
              :title="t('chat.renameTip')"
              @dblclick.stop="startRename(c)"
            >{{ displayTitle(c) }}</span>
            <span class="del" :title="t('common.delete')" @click.stop="del(c)">✕</span>
          </div>
          <div class="m">
            <span>{{ convTime(c) }}</span>
            <span v-if="c.generatingMessageId" class="genDot">{{ t('chat.generating') }}</span>
            <span v-else-if="taskStatusLabel(c)">{{ taskStatusLabel(c) }}</span>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped lang="scss">
.convList {
  width: 262px;
  flex: none;
  background: var(--sw-conv-bg);
  border-right: 1px solid #f0eee9;
  display: flex;
  flex-direction: column;
  .clHead {
    padding: 14px 14px 10px;
    border-bottom: 1px solid #f0f0f0;
    b {
      font-size: 14px;
    }
    input {
      width: 100%;
      margin-top: 10px;
      padding: 8px 10px;
      height: auto;
      border: 1px solid #e5e7eb;
      border-radius: 8px;
      background: #f9fafb;
    }
  }
  .clBtns {
    display: flex;
    gap: 8px;
    margin-top: 10px;
    button {
      flex: 1;
      border: 1px solid var(--sw-accent-border);
      background: var(--sw-accent-soft);
      color: #9a3412;
      border-radius: 8px;
      padding: 8px 0;
      font-weight: 700;
      height: auto;
    }
  }
  .listState {
    padding: 18px 14px;
    color: var(--sw-faint);
    font-size: 13px;
    line-height: 1.6;
  }
  .convItems {
    flex: 1;
    overflow: auto;
    padding: 8px;
  }
  .group {
    padding: 10px 14px 4px;
    font-size: 12px;
    font-weight: 700;
    color: var(--sw-faint);
  }
  .conv {
    padding: 10px 11px;
    border-radius: 11px;
    cursor: pointer;
    margin-bottom: 2px;
    &:hover {
      background: #f3f1ed;
    }
    &.on {
      background: var(--sw-sidebar-hover);
    }
    .t {
      font-size: 13px;
      font-weight: 600;
      display: flex;
      justify-content: space-between;
      align-items: center;
      .title {
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .del {
        color: #d1d5db;
        padding: 0 4px;
        &:hover {
          color: var(--sw-danger);
        }
      }
    }
    .m {
      font-size: 12px;
      color: var(--sw-faint);
      margin-top: 3px;
      display: flex;
      justify-content: space-between;
    }
    .genDot {
      color: var(--sw-accent);
      font-weight: 700;
    }
    .renameInput {
      width: 150px;
      padding: 2px 6px;
      height: auto;
      border: 1px solid var(--sw-accent);
      border-radius: 6px;
      font-size: 13px;
    }
  }
}
</style>

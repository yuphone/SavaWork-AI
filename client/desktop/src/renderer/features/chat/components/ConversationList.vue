<script setup lang="ts">
/**
 * 会话列表组件：聊天页左侧栏，按「聊天 / 任务」分组展示全部会话。
 *
 * 职责：新建聊天/任务、按标题搜索过滤、点击打开会话、双击重命名、删除会话。
 * 数据全部来自 chat store，本组件只维护搜索词与重命名编辑态两个局部状态；
 * 操作结果通过 demo store 的 toast 给用户反馈。
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useChatStore, type Conv } from '../store'
import { useDemoStore } from '@/lib/demo/store'
import { confirmDialog } from '@/components/confirm'

/** 国际化取词函数：本组件全部界面文案经 t() 按当前语言取词。 */
const { t } = useI18n()
/** 聊天 store：会话列表数据与打开/新建会话的 action 都来自这里。 */
const chat = useChatStore()
/** 演示 store：仅用它的 toast 做操作反馈提示。 */
const demo = useDemoStore()
/** 搜索框输入的关键词，按标题包含关系过滤列表；为空时不过滤。 */
const query = ref('')
/** 正在重命名的会话 id；为 null 表示没有会话处于编辑态，同一时刻最多编辑一条。 */
const editingId = ref<string | null>(null)
/** 重命名输入框的编辑文本，进入编辑时以原标题填充，失焦保存。 */
const editText = ref('')

/**
 * 打开一条会话：切换 chat store 的当前会话并载入其消息，同时 toast 提示。
 * @param c 被点击的会话对象。
 */
function open(c: Conv): void {
  chat.openConv(c)
  // kind 为中文枚举数据值，据此选对应句式；会话标题为演示/用户数据原样插值
  demo.toast(
    t(c.kind === '任务' ? 'chat.openedTaskToast' : 'chat.openedChatToast', { title: c.title }),
  )
}
/**
 * 新建并打开一条空会话。
 * @param kind 新会话类型：「聊天」或「任务」，由顶部两个新建按钮分别传入。
 */
function newConv(kind: '聊天' | '任务'): void {
  chat.newConv(kind)
  demo.toast(t(kind === '任务' ? 'chat.createdTaskToast' : 'chat.createdChatToast'))
}
/**
 * 进入重命名编辑态：记录目标会话并把原标题填入输入框。
 * @param c 被双击标题的会话对象。
 */
function startRename(c: Conv): void {
  editingId.value = c.id
  editText.value = c.title
}
/**
 * 保存重命名（输入框失焦时触发）：非空才写回标题，随后退出编辑态。
 * 先校验 editingId 仍指向该会话，避免按 Esc 取消后失焦又误保存。
 * @param c 正在编辑的会话对象。
 */
function saveRename(c: Conv): void {
  if (editingId.value !== c.id) return
  /** 去首尾空格后的新标题；为空表示用户清空了输入，此时保留原标题。 */
  const n = editText.value.trim()
  if (n) {
    c.title = n
    demo.toast(t('chat.renamedToast'))
  }
  editingId.value = null
}
/**
 * 删除一条会话：先弹应用内确认框，用户确认后从 chat store 列表中移除。
 * @param c 点了删除叉号的会话对象。
 * @returns 无返回值；确认框等待期间以 Promise 挂起。
 */
async function del(c: Conv): Promise<void> {
  if (await confirmDialog({ message: t('chat.deleteConfirm', { title: c.title }), danger: true })) {
    chat.convs = chat.convs.filter((x) => x.id !== c.id)
    demo.toast(t('chat.deletedToast'))
  }
}
/**
 * 判断会话标题是否命中当前搜索词，供模板按分组过滤时叠加使用。
 * @param c 待判断的会话对象。
 * @returns 标题包含搜索词（去空格后）为 true；搜索词为空时恒为 true。
 */
const visible = (c: Conv) => c.title.includes(query.value.trim())
</script>

<template>
  <div class="convList">
    <!-- 列表头部：标题、新建聊天/任务按钮与搜索框 -->
    <div class="clHead">
      <b>{{ t('chat.convListTitle') }}</b>
      <div class="clBtns">
        <button @click="newConv('聊天')">{{ t('chat.newChatBtn') }}</button>
        <button @click="newConv('任务')">{{ t('chat.newTaskBtn') }}</button>
      </div>
      <input v-model="query" :placeholder="t('chat.searchPlaceholder')">
    </div>
    <!-- 会话分组列表：先「聊天」后「任务」，组内再按搜索词过滤 -->
    <div class="convItems">
      <template v-for="g in ['聊天', '任务'] as const" :key="g">
        <!-- 分组名按枚举值映射取词，g 本身仍是中文数据值供过滤比较 -->
        <div class="group">{{ g === '聊天' ? t('chat.groupChat') : t('chat.groupTask') }}</div>
        <div
          v-for="c in chat.convs.filter((x) => x.kind === g && visible(x))"
          :key="c.id"
          class="conv"
          :class="{ on: c.id === chat.currentId }"
          @click="open(c)"
        >
          <div class="t">
            <!-- 重命名编辑态：输入框替代标题，回车失焦保存、Esc 取消，点击不触发打开会话 -->
            <input
              v-if="editingId === c.id"
              v-model="editText"
              class="renameInput"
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
            >{{ c.title }}</span>
            <span class="del" :title="t('common.delete')" @click.stop="del(c)">✕</span>
          </div>
          <div class="m">
            <span>{{ c.time }}</span>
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

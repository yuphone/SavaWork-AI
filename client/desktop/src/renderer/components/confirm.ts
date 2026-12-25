/**
 * 应用内确认弹窗服务：替代 window.confirm 原生弹窗。
 *
 * 原生弹窗的图标是 Electron 默认标志，与产品 SW 标志不一致，
 * 故全应用统一走这里：调用方 await confirmDialog(...) 拿到
 * 用户是否确认，弹窗本体由根组件挂载的 ConfirmDialog.vue 渲染，
 * 样式复用既有 Modal 面板与 primary/ghostBtn 按钮一套。
 *
 * 同一时刻只展示一个确认框；并发调用按先来后到排队，
 * 前一个有了结果才展示下一个，避免弹窗互相覆盖丢失回调。
 */
import { ref } from 'vue'

/** 确认弹窗入参：调用方只传业务文案，标题与按钮文案可缺省走语言包。 */
export interface ConfirmOptions {
  /** 正文：要用户确认的事项说明，必填，由调用方按当前语言取词后传入。 */
  message: string
  /** 标题：缺省时弹窗用语言包 common.confirmTitle。 */
  title?: string
  /** 确认按钮文案：缺省时用语言包 common.confirm。 */
  confirmText?: string
  /** 取消按钮文案：缺省时用语言包 common.cancel。 */
  cancelText?: string
  /** 是否危险操作（删除、移除、停用等）：确认按钮改用既有 danger 样式。 */
  danger?: boolean
}

/** 队列中的一项：入参加上把结果交回调用方的 resolve 回调。 */
interface QueuedConfirm {
  /** 本次弹窗的入参。 */
  options: ConfirmOptions
  /** 用户点确认传 true、取消/关弹窗传 false。 */
  resolve: (ok: boolean) => void
}

/** 当前正在展示的确认项；为 null 表示没有弹窗，ConfirmDialog 据此显隐。 */
export const activeConfirm = ref<QueuedConfirm | null>(null)

/** 等待展示的确认队列：当前弹窗关闭后依次取出。 */
const queue: QueuedConfirm[] = []

/**
 * 弹出应用内确认框并等待用户选择。
 * @param options 正文、标题、按钮文案与是否危险操作，见 ConfirmOptions。
 * @returns 用户点确认返回 true；取消、点遮罩或按 Esc 返回 false。
 */
export function confirmDialog(options: ConfirmOptions): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    // 入队后尝试展示：已有弹窗时排队等待，不覆盖正在展示的那个
    queue.push({ options, resolve })
    showNext()
  })
}

/** 若当前无弹窗且队列非空，把队首一项设为正在展示。无参数、无返回值。 */
function showNext(): void {
  if (activeConfirm.value || queue.length === 0) return
  activeConfirm.value = queue.shift() ?? null
}

/**
 * 结束当前弹窗并把结果交回调用方，随后展示队列中的下一个。
 * 仅供 ConfirmDialog.vue 的按钮、遮罩与 Esc 处理调用。
 * @param ok 用户是否确认：确认 true，取消 false。
 */
export function settleConfirm(ok: boolean): void {
  // 当前项先摘下再回调，避免回调里又调 confirmDialog 时状态错乱
  const current = activeConfirm.value
  activeConfirm.value = null
  current?.resolve(ok)
  showNext()
}

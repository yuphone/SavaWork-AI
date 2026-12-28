/**
 * 语音录音纯逻辑工具：录音时长上限、时长展示、转写文本追加回填、
 * MediaRecorder 编码格式挑选与上传文件名推导。
 * 与浏览器录音对象（getUserMedia / MediaRecorder）和接口调用解耦，
 * 组件只负责状态机与提示，本文件函数可独立单测，不访问 DOM 与网络。
 */

/** 单次录音时长上限（秒）：到时组件自动结束并转写，服务端仍做最终校验。 */
export const VOICE_MAX_DURATION_SECONDS = 120

/**
 * 录音编码候选（按优先序）：webm/opus 优先（体积小、服务端转写兼容），
 * 其次 webm、ogg/opus，最后 mp4（部分环境只支持 mp4 容器）。
 */
export const VOICE_MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/mp4',
] as const

/**
 * 挑选当前环境支持的录音编码格式。
 * @param isTypeSupported 格式支持判断函数，组件传 MediaRecorder.isTypeSupported 的绑定版；
 *                        单测可注入替身，不依赖真实浏览器。
 * @returns 第一个被支持的候选格式；都不支持时返回空串，组件据此让
 *          MediaRecorder 用浏览器默认格式（仍可能录制成功）。
 */
export function pickVoiceMimeType(isTypeSupported: (mimeType: string) => boolean): string {
  // candidate：逐个试候选格式，命中即返回，保持 webm/opus 优先序
  for (const candidate of VOICE_MIME_CANDIDATES) {
    if (isTypeSupported(candidate)) return candidate
  }
  return ''
}

/**
 * 按录音实际 MIME 类型推导上传文件名：扩展名与容器一致，
 * 服务端可据此与内容类型双重判断格式，不把 mp4 录音伪装成 webm。
 * @param mimeType 录音 Blob 的 MIME 类型，如 audio/webm;codecs=opus，可为空串。
 * @returns 上传文件名：voice.webm / voice.ogg / voice.mp4；未知类型回落 voice.webm
 *          （与首选编码一致，服务端仍按内容校验）。
 */
export function voiceFileName(mimeType: string): string {
  // normalized：小写化后匹配，忽略 codecs 等参数部分的影响
  const normalized = mimeType.toLowerCase()
  if (normalized.includes('ogg')) return 'voice.ogg'
  if (normalized.includes('mp4') || normalized.includes('m4a')) return 'voice.mp4'
  return 'voice.webm'
}

/**
 * 把录音秒数格式化为 m:ss 展示（如 0:07、1:05、2:00），供录音状态条显示已录时长。
 * @param totalSeconds 已录秒数，可为小数；负数按 0 处理。
 * @returns m:ss 格式时长文本。
 */
export function formatVoiceDuration(totalSeconds: number): string {
  // safeSeconds：向下取整且不为负，避免显示 -0:01 或小数秒
  const safeSeconds = Math.max(0, Math.floor(totalSeconds))
  // minutes / seconds：拆分分与秒，秒补零到两位
  const minutes = Math.floor(safeSeconds / 60)
  const seconds = safeSeconds % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

/**
 * 把转写文本追加回填到输入框已有文字之后，不覆盖、不自动发送：
 * 已有文字为空时直接用转写文本；已有文字以空白结尾或转写以标点开头时直接拼接；
 * 两侧边界都是英文字母/数字时补一个空格防粘连，中文相接不加空格。
 * @param existing 输入框当前已有文字（转写完成时刻的值，用户录音期间新打的字也保留）。
 * @param transcript 服务端返回的转写文本，首尾空白会被去掉。
 * @returns 追加后的完整输入框文本；转写为空时原样返回已有文字。
 */
export function appendTranscript(existing: string, transcript: string): string {
  // trimmed：去掉转写首尾空白，空转写不改动已有文字
  const trimmed = transcript.trim()
  if (!trimmed) return existing
  if (!existing) return trimmed
  // 已有文字以空白/换行结尾，或转写以标点开头：直接拼接不补空格
  if (/\s$/.test(existing) || /^[，。！？、；：,.!?;:]/.test(trimmed)) {
    return existing + trimmed
  }
  // 两侧都是英文字母或数字才补空格（如 hello + world）；中文相接直接拼
  if (/[A-Za-z0-9]$/.test(existing) && /^[A-Za-z0-9]/.test(trimmed)) {
    return `${existing} ${trimmed}`
  }
  return existing + trimmed
}

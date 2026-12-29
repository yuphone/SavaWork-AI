/**
 * 语音转写 API 封装：聊天输入框录音上传转写。
 *
 * 接口 POST /api/v1/voice/transcriptions，multipart 字段名固定为 file（与契约、后端一致），
 * 响应 { text, language, durationSeconds }；语言由服务端自动识别，
 * 前端不传语言参数。录音只用于本次转写，服务端转写后删除（界面提示口径）。
 * 统一经 apiFetch 发出（自动带 access 令牌与 X-Client-Platform 来源端标记，
 * FormData 不手动设 Content-Type，浏览器自动带 multipart 边界）；
 * 出错按统一 Error 结构抛 ApiError，调用方保留输入框已有文字并明确提示。
 */
import { apiFetch, ApiError } from './client'
import { voiceFileName } from '../voiceRecording'

/** 语音转写结果（契约 POST /voice/transcriptions 响应）。 */
export interface VoiceTranscription {
  /** 转写文本：追加回填到输入框，不自动发送；可能为空串（未识别到语音）。 */
  text: string
  /** 服务端自动识别出的语言代码，如 zh、en；未识别时可能为空串。 */
  language: string
  /** 录音时长（秒），服务端按音频实际长度返回。 */
  durationSeconds: number
}

/**
 * 上传一段录音并转写（POST /voice/transcriptions）。
 * @param audio 录音 Blob，类型为实际编码格式（如 audio/webm;codecs=opus）；
 *              上传文件名按类型推导（voice.webm / voice.ogg / voice.mp4）。
 * @returns 转写结果，含文本、自动识别语言与录音时长。
 * @throws ApiError：统一 Error 结构（无可用语音模型、音频不合法、超长、
 *         登录失效等以服务端 code/message 为准）；status 0 为网络不可达；
 *         响应缺 text 字段时抛 ApiError 明确报转写结果异常，不假装成功。
 */
export async function transcribeVoice(audio: Blob): Promise<VoiceTranscription> {
  /** form：multipart 表单，契约字段名固定为 file，带文件名供服务端判格式。 */
  const form = new FormData()
  form.append('file', audio, voiceFileName(audio.type))
  /** result：服务端转写响应，先校验 text 为字符串再交给调用方回填。 */
  const result = await apiFetch<VoiceTranscription>('/voice/transcriptions', {
    method: 'POST',
    body: form,
  })
  if (!result || typeof result.text !== 'string') {
    throw new ApiError(0, '', 'voice transcription response missing text')
  }
  return result
}

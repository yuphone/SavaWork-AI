/**
 * 语音录音前端测试：钉死录音纯逻辑与转写接口口径——
 * 120 秒上限、webm/opus 优先编码、时长 m:ss 展示、转写追加回填不覆盖已有文字、
 * 上传 POST /voice/transcriptions 的 multipart 字段名为 file（契约口径）且文件名随格式，
 * 响应缺 text 时明确抛错不假装成功。接口层以 mock 替身注入，不发真实请求。
 */
import { describe, expect, it, vi } from 'vitest'

/**
 * 接口替身状态：calls 记录 apiFetch 调用（路径与入参），
 * response 为替身返回值，测试中按场景改写。用 vi.hoisted 保证 mock 工厂执行时已就绪。
 */
const api = vi.hoisted(() => ({
  /** apiFetch 调用记录：每项含 path 与 init（method/body）。 */
  calls: [] as { path: string; init?: RequestInit }[],
  /** apiFetch 替身返回值：转写响应或缺 text 的异常响应。 */
  response: { text: '你好', language: 'zh', durationSeconds: 3 } as unknown,
}))

// 只替身 voice.ts 用到的 apiFetch 与 ApiError，口径与真实 client 一致（带 status/code）
vi.mock('@/lib/api/client', () => ({
  /** apiFetch 替身：记录调用并返回当前场景响应。 */
  apiFetch: (path: string, init?: RequestInit) => {
    api.calls.push({ path, init })
    return Promise.resolve(api.response)
  },
  /** ApiError 替身：与真实类同签名，保留 status/code/message。 */
  ApiError: class ApiError extends Error {
    /** HTTP 状态码；0 表示网络层或响应异常。 */
    status: number
    /** 服务端错误码，无则为空串。 */
    code: string
    /**
     * @param status HTTP 状态码。
     * @param code 服务端错误码。
     * @param message 错误说明。
     */
    constructor(status: number, code: string, message: string) {
      super(message)
      this.status = status
      this.code = code
    }
  },
}))

import { transcribeVoice } from '../src/renderer/lib/api/voice'
import {
  appendTranscript,
  formatVoiceDuration,
  pickVoiceMimeType,
  voiceFileName,
  VOICE_MAX_DURATION_SECONDS,
} from '../src/renderer/lib/voiceRecording'

describe('语音录音纯逻辑', () => {
  it('单次录音上限为 120 秒', () => {
    expect(VOICE_MAX_DURATION_SECONDS).toBe(120)
  })

  it('编码优先 webm/opus，不支持时逐级回落，都不支持返回空串用默认格式', () => {
    expect(pickVoiceMimeType(() => true)).toBe('audio/webm;codecs=opus')
    expect(pickVoiceMimeType((m) => m === 'audio/webm')).toBe('audio/webm')
    expect(pickVoiceMimeType((m) => m === 'audio/mp4')).toBe('audio/mp4')
    expect(pickVoiceMimeType(() => false)).toBe('')
  })

  it('上传文件名随实际格式，mp4 不伪装成 webm', () => {
    expect(voiceFileName('audio/webm;codecs=opus')).toBe('voice.webm')
    expect(voiceFileName('audio/ogg;codecs=opus')).toBe('voice.ogg')
    expect(voiceFileName('audio/mp4')).toBe('voice.mp4')
    expect(voiceFileName('')).toBe('voice.webm')
  })

  it('时长按 m:ss 展示，负数与小数秒钳制', () => {
    expect(formatVoiceDuration(0)).toBe('0:00')
    expect(formatVoiceDuration(7.9)).toBe('0:07')
    expect(formatVoiceDuration(65)).toBe('1:05')
    expect(formatVoiceDuration(120)).toBe('2:00')
    expect(formatVoiceDuration(-3)).toBe('0:00')
  })

  it('转写追加回填：不覆盖已有文字，中文直拼、英文补空格、标点直拼、空转写不改', () => {
    expect(appendTranscript('', '你好')).toBe('你好')
    expect(appendTranscript('帮我查', '报销流程')).toBe('帮我查报销流程')
    expect(appendTranscript('hello', 'world')).toBe('hello world')
    expect(appendTranscript('你好', '，请问')).toBe('你好，请问')
    expect(appendTranscript('已有文字 ', '后续')).toBe('已有文字 后续')
    expect(appendTranscript('已有文字', '  ')).toBe('已有文字')
    expect(appendTranscript('已有文字', '  转写  ')).toBe('已有文字转写')
  })
})

describe('transcribeVoice 转写接口', () => {
  it('以 multipart 字段 file 上传到 /voice/transcriptions，文件名随格式', async () => {
    api.calls = []
    api.response = { text: '你好', language: 'zh', durationSeconds: 3 }
    /** audio：模拟 webm/opus 录音 Blob。 */
    const audio = new Blob(['fake-audio'], { type: 'audio/webm;codecs=opus' })
    await expect(transcribeVoice(audio)).resolves.toEqual({
      text: '你好',
      language: 'zh',
      durationSeconds: 3,
    })
    expect(api.calls).toHaveLength(1)
    expect(api.calls[0].path).toBe('/voice/transcriptions')
    expect(api.calls[0].init?.method).toBe('POST')
    /** form：实际发送的 multipart 表单，字段名必须为 file（曾误写 audio 致服务端 400）。 */
    const form = api.calls[0].init?.body as FormData
    expect(form).toBeInstanceOf(FormData)
    expect(form.get('audio')).toBeNull()
    /** sent：表单中 file 字段的文件，文件名应为 voice.webm。 */
    const sent = form.get('file') as File
    expect(sent).toBeInstanceOf(File)
    expect(sent.name).toBe('voice.webm')
  })

  it('响应缺 text 时抛错，不假装转写成功', async () => {
    api.response = { language: 'zh', durationSeconds: 3 }
    await expect(transcribeVoice(new Blob(['x'], { type: 'audio/webm' }))).rejects.toThrow(
      'missing text',
    )
  })
})

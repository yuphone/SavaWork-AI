/**
 * 聊天可用模型 store 偏好同步测试：钉死「个人偏好变化即同步聊天选中、
 * 偏好不变的普通重拉保留手动选择」口径——设置页保存/清除默认模型后
 * load() 按「个人偏好→企业默认→第一项」重选，切语言等重拉不覆盖手动选中，
 * 个人设置拉取失败不误判偏好被清除；embedding 语义向量模型、reranker
 * 重排序模型与 asr 语音识别模型不进入聊天选择（员工不显示）。
 * 接口层以 mock 替身注入，不发真实请求。
 */
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ModelEntry, MySettings } from '../src/renderer/lib/api/models'

/**
 * 接口替身状态：list 为 GET /models 返回的可用模型列表，
 * settings 为 GET /me/settings 返回的个人设置，settingsError 为真时设置拉取抛错。
 * 用 vi.hoisted 声明，保证 vi.mock 工厂执行时已就绪。
 */
const api = vi.hoisted(() => ({
  /** GET /models 替身返回值，测试中按场景改写。 */
  list: [] as ModelEntry[],
  /** GET /me/settings 替身返回值，defaultModelId 为个人偏好。 */
  settings: {} as MySettings,
  /** 为真时 GET /me/settings 替身抛错，模拟设置拉取失败。 */
  settingsError: false,
}))

// 只替身 modelStore 用到的两个接口函数，其余导出不参与本测试
vi.mock('@/lib/api/models', () => ({
  /** GET /models 替身：返回当前场景的可用模型列表。 */
  listModels: () => Promise.resolve(api.list),
  /** GET /me/settings 替身：按场景返回个人设置或抛错。 */
  getMySettings: () =>
    api.settingsError
      ? Promise.reject(new Error('settings unreachable'))
      : Promise.resolve(api.settings),
}))

import { useModelsStore } from '../src/renderer/features/chat/modelStore'

/**
 * 造一条可用模型条目：只填选中逻辑关心的字段，其余给固定值。
 * @param id 模型标识。
 * @param isDefault 是否企业默认模型，缺省 false。
 * @returns 模型条目。
 */
function model(
  id: string,
  isDefault = false,
  modelType: ModelEntry['modelType'] = 'chat',
): ModelEntry {
  return {
    id,
    name: id,
    modelName: id,
    source: 'company',
    modelType,
    ...(modelType === 'embedding' ? { embeddingDimensions: 1024 } : {}),
    isDefault,
    enabled: true,
    supportsDeepThinking: false,
    companyDesignated: false,
  }
}

beforeEach(() => {
  // 每个用例独立 Pinia 与替身状态：企业默认 b、偏好指向 c，手动可选 a
  setActivePinia(createPinia())
  api.list = [model('a'), model('b', true), model('c')]
  api.settings = { defaultModelId: 'c' }
  api.settingsError = false
})

describe('useModelsStore 偏好同步', () => {
  it('首次加载按个人偏好选中，优先于企业默认', async () => {
    const store = useModelsStore()
    await store.load()
    expect(store.selectedId).toBe('c')
  })

  it('embedding 不进入聊天选择，偏好误指向 embedding 时回落企业默认', async () => {
    api.list = [model('emb', false, 'embedding'), model('b', true), model('c')]
    api.settings = { defaultModelId: 'emb' }
    const store = useModelsStore()
    await store.load()
    expect(store.items.map((m) => m.id)).toEqual(['b', 'c'])
    expect(store.selectedId).toBe('b')
    store.select('emb')
    expect(store.selectedId).toBe('b')
  })

  it('reranker 不进入聊天选择，偏好误指向 reranker 时回落企业默认', async () => {
    api.list = [model('rerank', false, 'reranker'), model('b', true), model('c')]
    api.settings = { defaultModelId: 'rerank' }
    const store = useModelsStore()
    await store.load()
    expect(store.items.map((m) => m.id)).toEqual(['b', 'c'])
    expect(store.selectedId).toBe('b')
    store.select('rerank')
    expect(store.selectedId).toBe('b')
  })

  it('asr 不进入聊天选择，偏好误指向 asr 时回落企业默认', async () => {
    api.list = [model('asr1', false, 'asr'), model('b', true), model('c')]
    api.settings = { defaultModelId: 'asr1' }
    const store = useModelsStore()
    await store.load()
    expect(store.items.map((m) => m.id)).toEqual(['b', 'c'])
    expect(store.selectedId).toBe('b')
    store.select('asr1')
    expect(store.selectedId).toBe('b')
  })

  it('无偏好首次加载回落企业默认；无企业默认回落第一项', async () => {
    api.settings = { defaultModelId: '' }
    const store = useModelsStore()
    await store.load()
    expect(store.selectedId).toBe('b')

    setActivePinia(createPinia())
    api.list = [model('a'), model('c')]
    const store2 = useModelsStore()
    await store2.load()
    expect(store2.selectedId).toBe('a')
  })

  it('偏好不变的重拉保留手动选中（切语言不覆盖）', async () => {
    const store = useModelsStore()
    await store.load()
    // 模拟聊天下拉手动改选 a（模板直接绑 selectedId）
    store.selectedId = 'a'
    await store.load()
    expect(store.selectedId).toBe('a')
  })

  it('偏好保存为新模型后重拉同步选中，即使手动选的仍可用', async () => {
    const store = useModelsStore()
    await store.load()
    store.selectedId = 'a'
    // 设置页把偏好改成 b 后触发 load 同步
    api.settings = { defaultModelId: 'b' }
    await store.load()
    expect(store.selectedId).toBe('b')
  })

  it('偏好清除后重拉回落企业默认', async () => {
    const store = useModelsStore()
    await store.load()
    expect(store.selectedId).toBe('c')
    api.settings = { defaultModelId: '' }
    await store.load()
    expect(store.selectedId).toBe('b')
  })

  it('偏好指向已不可用模型时回落企业默认', async () => {
    api.settings = { defaultModelId: 'gone' }
    const store = useModelsStore()
    await store.load()
    expect(store.selectedId).toBe('b')
  })

  it('当前选中消失且偏好不变时按默认口径回落', async () => {
    const store = useModelsStore()
    await store.load()
    store.selectedId = 'a'
    // a 被停用/删除后不在列表里
    api.list = [model('b', true), model('c')]
    await store.load()
    // 偏好 c 仍可用，按默认口径选回偏好
    expect(store.selectedId).toBe('c')
  })

  it('个人设置拉取失败不误判偏好清除，手动选中保留；恢复后新偏好仍应用', async () => {
    const store = useModelsStore()
    await store.load()
    store.selectedId = 'a'
    api.settingsError = true
    await store.load()
    expect(store.selectedId).toBe('a')
    // 设置恢复且偏好已变为 b：与上次已应用的 c 不同，同步重选
    api.settingsError = false
    api.settings = { defaultModelId: 'b' }
    await store.load()
    expect(store.selectedId).toBe('b')
  })

  it('首次加载设置拉取失败先用企业默认，下一轮拉到偏好再应用', async () => {
    api.settingsError = true
    const store = useModelsStore()
    await store.load()
    expect(store.selectedId).toBe('b')
    api.settingsError = false
    await store.load()
    expect(store.selectedId).toBe('c')
  })
})

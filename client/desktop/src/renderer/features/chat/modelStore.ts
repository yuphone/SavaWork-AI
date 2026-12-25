/**
 * 聊天可用模型 store（Pinia）：GET /models 的同一份数据供聊天输入框模型下拉、
 * 底部状态栏当前模型、设置页与管理页变更后刷新共用，避免各处各拉一份不一致。
 *
 * 默认选中口径：首次加载优先个人偏好（GET /me/settings 的 defaultModelId，
 * 须仍在可用列表里），其次企业默认（isDefault），再其次列表第一项；
 * 之后重拉（切语言、模型增删改、停用）时当前选中仍可用就保留，
 * 已停用/已删除则回落企业默认或第一项，下拉同步消失不留悬空选项。
 * 聊天发送本期仍是演示，这里只管模型数据来源与选中态。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { getMySettings, listModels, type ModelEntry, type MySettings } from '@/lib/api/models'

/**
 * 可用模型 store 本体：组合式写法，ref 即 state、computed 即 getter、
 * 普通函数即 action，最后 return 的成员才对外暴露。
 */
export const useModelsStore = defineStore('models', () => {
  /** 我可用的模型列表（启用的企业模型加我的个人模型，默认排第一）；未加载或加载失败时为空。 */
  const items = ref<ModelEntry[]>([])
  /** 当前选中的模型标识；为空串表示无可用模型或尚未加载。 */
  const selectedId = ref('')
  /** 模型列表加载进行中标记：下拉据此显示加载占位、防重复拉取。 */
  const loading = ref(false)
  /** 是否已成功加载过一次：区分「还没拉」与「拉过但没有可用模型」，决定默认选中口径。 */
  const loaded = ref(false)

  /** 当前选中的模型条目；未选中或选中已不在列表时为 null。 */
  const selected = computed<ModelEntry | null>(
    () => items.value.find((m) => m.id === selectedId.value) ?? null,
  )
  /** 当前选中模型展示名：状态栏与切换提示用；无可用模型时为空串，由展示层取词兜底。 */
  const selectedName = computed(() => selected.value?.name ?? '')

  /**
   * 按默认口径挑选中模型：个人偏好（仍可用时）优先，其次企业默认，再其次第一项。
   * @param list 本次拉到的可用模型列表。
   * @param preferredId 个人偏好默认模型标识；无偏好或拉取失败时传空串。
   * @returns 应选中的模型标识；列表为空时为空串。
   */
  function pickDefault(list: ModelEntry[], preferredId: string): string {
    if (preferredId && list.some((m) => m.id === preferredId)) return preferredId
    return list.find((m) => m.isDefault)?.id ?? list[0]?.id ?? ''
  }

  /**
   * 拉取可用模型并校正选中态：并行拉 GET /models 与个人设置（偏好默认模型）；
   * 个人设置拉取失败不拖垮模型列表，按无偏好回落企业默认。
   * 首次加载按默认口径选中；重拉时当前选中仍可用则保留，
   * 已消失（停用/删除/开关关闭）则回落默认口径。
   * @returns 无返回值；模型列表拉取失败时抛 ApiError，由调用方提示（列表保持原样不清空）。
   * @throws ApiError：401 登录失效、status 0 服务端不可达等，文案经 apiErrorMessage 展示。
   */
  async function load(): Promise<void> {
    if (loading.value) return
    loading.value = true
    try {
      // [list, settings]：可用模型与个人设置并行拉取；设置失败降级为空对象不阻塞列表
      const [list, settings] = await Promise.all([
        listModels(),
        getMySettings().catch((): MySettings => ({})),
      ])
      items.value = list
      // preferredId：个人偏好默认模型标识，无偏好时为空串
      const preferredId = settings.defaultModelId ?? ''
      if (!loaded.value || !list.some((m) => m.id === selectedId.value)) {
        selectedId.value = pickDefault(list, preferredId)
      }
      loaded.value = true
    } finally {
      loading.value = false
    }
  }

  /**
   * 手动选中某个可用模型（聊天下拉切换、超时消息「切换模型」、设置页改默认偏好后同步）。
   * @param modelId 目标模型标识；不在可用列表里时忽略，不留悬空选中。
   */
  function select(modelId: string): void {
    if (items.value.some((m) => m.id === modelId)) selectedId.value = modelId
  }

  /**
   * 切到另一个可用模型（模型超时消息的「切换模型」入口）：
   * 优先企业默认（与当前不同时），否则列表里第一个与当前不同的模型。
   * @returns 切换后的模型条目；没有其他可用模型时为 null，调用方据此提示。
   */
  function switchToAnother(): ModelEntry | null {
    // next：目标模型，企业默认优先、其次第一个非当前模型
    const next =
      items.value.find((m) => m.isDefault && m.id !== selectedId.value) ??
      items.value.find((m) => m.id !== selectedId.value) ??
      null
    if (next) selectedId.value = next.id
    return next
  }

  // 对外暴露的 state / getter / action 清单
  return {
    items,
    selectedId,
    loading,
    loaded,
    selected,
    selectedName,
    load,
    select,
    switchToAnother,
  }
})

/**
 * 聊天可用模型 store（Pinia）：GET /models 的同一份数据供聊天输入框模型下拉、
 * 底部状态栏当前模型、设置页与管理页变更后刷新共用，避免各处各拉一份不一致。
 * 本 store 只保留 chat 对话模型：embedding 语义向量模型只供服务端意图识别与
 * 知识检索，reranker 重排序模型只供服务端对召回片段重排序，asr 语音识别
 * 模型只供服务端转写聊天录音；三者绝不进入
 * 聊天选择、个人默认偏好或切换模型候选，员工界面不显示。
 *
 * 默认选中口径：首次加载优先个人偏好（GET /me/settings 的 defaultModelId，
 * 须仍在可用列表里），其次企业默认（isDefault），再其次列表第一项；
 * 之后重拉时先比对偏好与上次已应用的偏好（appliedPreferredId）：
 * 偏好变了（设置页保存新偏好或清除偏好）就按「个人偏好→企业默认→第一项」
 * 重新选，聊天选中随偏好同步；偏好没变（切语言、模型增删改等重拉）
 * 且当前选中仍可用就保留，手动在聊天下拉选的模型不被重拉覆盖；
 * 当前选中已停用/已删除则回落默认口径，下拉同步消失不留悬空选项。
 * 聊天发送已接真实接口，这里只管模型数据来源与选中态。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { getMySettings, listModels, type ModelEntry, type MySettings } from '@/lib/api/models'

/**
 * 可用模型 store 本体：组合式写法，ref 即 state、computed 即 getter、
 * 普通函数即 action，最后 return 的成员才对外暴露。
 */
export const useModelsStore = defineStore('models', () => {
  /** 我可用的 chat 模型列表（启用的企业对话模型加我的个人模型，默认排第一）；embedding / reranker / asr 已过滤。 */
  const items = ref<ModelEntry[]>([])
  /** 当前选中的模型标识；为空串表示无可用模型或尚未加载。 */
  const selectedId = ref('')
  /** 模型列表加载进行中标记：下拉据此显示加载占位、防重复拉取。 */
  const loading = ref(false)
  /** 是否已成功加载过一次：区分「还没拉」与「拉过但没有可用模型」，决定默认选中口径。 */
  const loaded = ref(false)
  /**
   * 上次已应用到选中态的个人偏好默认模型标识；为空串表示上次应用时无偏好，
   * 为 null 表示还没成功应用过（首次加载，或此前个人设置一直拉取失败）。
   * 每次 load 成功拉到个人设置后与本次偏好比对：不同说明偏好刚被保存/清除，
   * 须按默认口径重选；相同说明只是切语言等普通重拉，保留手动选中。
   * 个人设置拉取失败时不更新本值，避免把「拉不到」误判成「偏好被清除」。
   */
  const appliedPreferredId = ref<string | null>(null)
  /**
   * 加载进行中又收到 load 请求的排队标记：如设置页保存偏好时恰有一轮加载在飞，
   * 本轮结束后自动再拉一轮，保证新偏好最终被应用，不被在飞的旧请求吞掉。
   */
  let reloadQueued = false

  /** 当前选中的模型条目；未选中或选中已不在列表时为 null。 */
  const selected = computed<ModelEntry | null>(
    () => items.value.find((m) => m.id === selectedId.value) ?? null,
  )
  /** 当前选中模型展示名：状态栏用，显示模型名（modelName）而非服务名称；
   * 无可用模型时为空串，由展示层取词兜底。 */
  const selectedName = computed(() => selected.value?.modelName ?? '')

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
   * 拉取一轮可用模型并校正选中态：并行拉 GET /models 与个人设置（偏好默认模型）。
   * 个人设置拉取失败不拖垮模型列表：本轮按上次已应用的偏好（从未应用过则无偏好）
   * 处理，且不更新 appliedPreferredId，下一轮拉到设置时再比对应用。
   * 重选条件（任一成立即按「个人偏好→企业默认→第一项」重选）：
   * 首次加载、偏好与上次已应用的不同（保存/清除偏好后）、当前选中已不在列表
   * （停用/删除/开关关闭）；都不成立时保留当前选中，手动选择不被普通重拉覆盖。
   * @returns 无返回值；模型列表拉取失败时抛 ApiError，由调用方提示（列表保持原样不清空）。
   * @throws ApiError：401 登录失效、status 0 服务端不可达等，文案经 apiErrorMessage 展示。
   */
  async function loadOnce(): Promise<void> {
    // [list, settingsResult]：可用模型与个人设置并行拉取；设置结果带成功标记，
    // 失败降级为 null（与「成功但无偏好」的空串区分），不阻塞模型列表
    const [list, settingsResult] = await Promise.all([
      listModels(),
      getMySettings().then(
        // settings：成功拉到的个人设置，defaultModelId 为空串/缺省表示无偏好
        (settings: MySettings) => settings,
        // 拉取失败返回 null：本轮不据此判断偏好变化
        () => null,
      ),
    ])
    // chatList：只保留对话模型；embedding / reranker / asr 即使被服务端下发也不进入聊天选择，
    // 个人偏好若误指向它们，也会因不在 chatList 中而回落企业默认
    const chatList = list.filter((m) => m.modelType === 'chat')
    items.value = chatList
    // preferredId：本轮应按之选中的偏好；设置拉取失败时沿用上次已应用值
    // （从未应用过则为空串，即按企业默认），避免误判偏好被清除而覆盖手动选中
    const preferredId =
      settingsResult !== null
        ? (settingsResult.defaultModelId ?? '')
        : (appliedPreferredId.value ?? '')
    // preferenceChanged：本次成功拉到的偏好与上次已应用的不同（含首次应用），
    // 说明偏好刚保存/清除，聊天选中须随之同步；设置拉取失败时恒为 false
    const preferenceChanged = settingsResult !== null && appliedPreferredId.value !== preferredId
    if (!loaded.value || preferenceChanged || !chatList.some((m) => m.id === selectedId.value)) {
      selectedId.value = pickDefault(chatList, preferredId)
    }
    // 只有成功拉到个人设置才记为已应用；失败保持原值，待下一轮成功时再比对
    if (settingsResult !== null) appliedPreferredId.value = preferredId
    loaded.value = true
  }

  /**
   * 拉取可用模型并校正选中态（对外入口，口径见 loadOnce）。
   * 已有一轮在飞时不并发再发请求，只记排队标记，本轮结束后自动再拉一轮：
   * 设置页保存偏好后触发的同步即使撞上在飞的旧加载，新偏好也不会丢。
   * @returns 无返回值；本轮模型列表拉取失败时抛 ApiError，由调用方提示；
   * 排队的那轮在后台执行，其失败不抛给本次调用方（下次重拉仍会校正）。
   * @throws ApiError：401 登录失效、status 0 服务端不可达等，文案经 apiErrorMessage 展示。
   */
  async function load(): Promise<void> {
    if (loading.value) {
      reloadQueued = true
      return
    }
    loading.value = true
    try {
      // 至少拉一轮；期间有排队请求就再拉一轮，直到无人排队为止
      do {
        reloadQueued = false
        await loadOnce()
      } while (reloadQueued)
    } finally {
      loading.value = false
      reloadQueued = false
    }
  }

  /**
   * 手动选中某个可用模型（超时消息「切换模型」等程序化切换；聊天下拉直接绑 selectedId）。
   * 只改当前选中、不动 appliedPreferredId：之后偏好不变的普通重拉保留本次手动选择，
   * 偏好被保存/清除后则按新偏好重选。设置页改默认偏好走 load() 同步，不走这里，
   * 因为列表可能还没加载、select 会因不在列表里被忽略。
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

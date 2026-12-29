<script setup lang="ts">
/**
 * 模型添加/编辑弹框（设置页个人模型与管理页企业模型共用）：
 * 服务名称、模型名、API 地址、API Key（密码框）与测试连通；
 * 管理员新增企业模型时可选择 chat 对话模型、embedding 语义向量模型、
 * reranker 重排序模型或 asr 语音识别模型，编辑已有模型时类型只展示不可改；
 * 个人模型固定 chat、不展示类型选择，员工不显示 embedding / reranker / asr。
 * chat 模型显示深度思考与上下文窗口，embedding 改为显示向量维度与用途说明，
 * reranker 与 asr 只显示用途说明（无向量维度、深度思考与上下文窗口）；
 * 企业模型另有公司指定模型开关（企业自主设置），个人模型不展示且恒为非公司指定。
 * 只支持 OpenAI 兼容协议，不设协议选择。Key 编辑时留空表示不修改，
 * 勾选「清除已保存的 Key」才传空字符串清除；新增时留空为无 Key 模型。
 * 组件只收集表单并经 submit 事件交回父级调接口（个人/企业接口不同），
 * 测试连通经父级传入的 testFn 调对应测试接口，结果常驻显示在弹框内，
 * 失败不关弹框，用户改完可再测。保存失败（重名 409 等）由父级经 saveError
 * 入参回传，同样常驻显示在弹框内，不靠被弹框遮挡的页面错误条。
 * 个人口径（labelPrefix=settings.model）保存与测试前先做地址前端预校验
 * （只许公网 https，见 lib/personalModelUrl），不合规常驻弹框内拦下不发请求；
 * 企业口径可填内网不预校验。服务端仍是最终校验。
 * 按钮复用既有 ghostBtn/primary 样式。
 * 文案按 labelPrefix 取词（settings.model 与 admin.models 键名一致）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import CapSwitch from '@/components/CapSwitch.vue'
import Modal from '@/components/Modal.vue'
import { apiErrorMessage } from '@/lib/api/permissions'
import { validatePersonalModelUrl } from '@/lib/personalModelUrl'
import type { ModelEntry, ModelRequest, ModelTestResult, ModelType } from '@/lib/api/models'

/** 组件入参：标题、编辑对象、文案前缀、测试函数与保存中标记。 */
const props = defineProps<{
  /** 弹框标题，由父级按当前语言与新增/编辑取词后传入。 */
  title: string
  /** 正在编辑的模型；为 null 表示新增模式，表单清空。 */
  initial: ModelEntry | null
  /** 文案键前缀：settings.model（个人模型）或 admin.models（企业模型），两处键名一致。 */
  labelPrefix: 'settings.model' | 'admin.models'
  /** 测试连通函数：父级传个人或企业测试接口，入参为当前表单组装的 ModelRequest。 */
  testFn: (input: ModelRequest) => Promise<ModelTestResult>
  /** 保存请求进行中标记：父级调保存接口期间为 true，禁用保存按钮防重复提交。 */
  saving: boolean
  /** 保存失败文案：父级调保存接口失败（重名 409 等服务端 message）时传入，
   * 常驻显示在弹框内；为空不显示。打开弹框与再次提交时由父级清空。 */
  saveError?: string
}>()
/** 组件事件：close 关闭弹框；submit 提交表单（父级调保存接口，成功后自行关闭）。 */
const emit = defineEmits<{
  /** 用户点取消或遮罩时发出，无参数。 */
  close: []
  /** 用户点保存且本地校验通过时发出，input 为组装好的模型入参（Key 语义见文件头）。 */
  submit: [input: ModelRequest]
}>()
/** 国际化取词函数：表单文案按 labelPrefix 前缀取词，切语言即时生效。 */
const { t } = useI18n()

/** 表单：服务名称，必填 1–50 字，聊天模型下拉里作模型名的辅助标注。 */
const name = ref(props.initial?.name ?? '')
/** 表单：服务商处真实模型名，必填 1–200 字。 */
const modelName = ref(props.initial?.modelName ?? '')
/** 表单：API 地址，必填 ≤1000 字；企业模型可内网，个人模型只许公网 https（服务端校验）。 */
const baseUrl = ref(props.initial?.baseUrl ?? '')
/** 表单：API Key（密码框）；编辑时留空不修改，填写则更换，新增时留空为无 Key。 */
const apiKey = ref('')
/** 表单：是否清除已保存的 Key（仅编辑模式）：勾选后保存传空字符串，Key 输入框禁用。 */
const clearKey = ref(false)
/** 是否企业模型口径：只有管理员企业模型可选择 embedding / reranker / asr，个人模型固定 chat。 */
const isAdmin = computed(() => props.labelPrefix === 'admin.models')
/**
 * 表单：模型类型。管理员新增时可切换；编辑时取已有模型类型且按钮禁用；
 * 个人模型无论入参如何都固定 chat，避免把向量/重排序/语音识别模型加成个人聊天模型。
 */
const modelType = ref<ModelType>(
  props.labelPrefix === 'admin.models' ? (props.initial?.modelType ?? 'chat') : 'chat',
)
/** 是否语义向量模型：决定隐藏深度思考/上下文窗口并显示向量维度与数据边界说明。 */
const isEmbedding = computed(() => isAdmin.value && modelType.value === 'embedding')
/** 是否重排序模型：决定隐藏深度思考/上下文窗口/向量维度，只显示重排序用途说明。 */
const isReranker = computed(() => isAdmin.value && modelType.value === 'reranker')
/** 是否语音识别模型：决定隐藏深度思考/上下文窗口/向量维度，只显示语音转写用途说明。 */
const isAsr = computed(() => isAdmin.value && modelType.value === 'asr')
/** 是否对话模型：只有 chat 显示深度思考与上下文窗口；个人模型恒为 chat。 */
const isChat = computed(() => modelType.value === 'chat')
/** 表单：向量维度文本，仅 embedding 使用；新增默认 1024，编辑回填已有维度。 */
const embeddingDimensions = ref(
  props.initial?.embeddingDimensions ? String(props.initial.embeddingDimensions) : '1024',
)
/** 表单：是否支持深度思考，决定聊天输入框深度思考开关可用性；embedding / reranker / asr 恒为 false。 */
const deepThinking = ref(props.initial?.supportsDeepThinking ?? false)
/** 表单：是否公司指定模型，仅企业口径展示；企业自主决定在线或私有化模型均可标记。 */
const companyDesignated = ref(props.initial?.companyDesignated ?? false)
/** 表单：上下文窗口 token 文本，留空不传按服务端默认预算；填写须为至少 1024 的整数。 */
const contextWindowTokens = ref(
  props.initial?.contextWindowTokens ? String(props.initial.contextWindowTokens) : '',
)
/** 测试连通进行中标记：禁用测试按钮防重复发最小对话/向量/重排序/语音识别请求。 */
const testing = ref(false)
/** 测试结果文案：成功带耗时、失败带服务端归类原因，常驻显示在弹框内；为空不显示。 */
const testResult = ref('')
/** 测试结果是否成功：决定结果文案颜色（成功绿、失败红）。 */
const testOk = ref(false)
/** 表单本地校验/测试接口错误文案：常驻显示在弹框内，不靠几秒 toast；为空不显示。 */
const formError = ref('')

/**
 * 组装当前表单为模型入参并做本地校验：必填（名称/模型名/地址），
 * 个人口径再做 API 地址预校验（只许公网 https，非 https、localhost、
 * 单标签主机名、内网后缀、非公网字面 IP 先拦下），企业口径不拦（可填内网）。
 * 保存与测试连通共用本函数，两条路径口径一致；校验失败把文案写进
 * formError 常驻提示并返回 null，不发请求。服务端仍是最终校验。
 * Key 语义：勾选清除传空字符串；填写了传填写值；编辑留空不传（不修改）；
 * 新增留空不传（无 Key 模型）。类型语义：管理员按所选类型组装，个人固定 chat；
 * embedding 只发送向量维度且深度思考恒 false，不发送上下文窗口；
 * reranker 与 asr 不发送向量维度与上下文窗口、深度思考恒 false；
 * chat 不发送向量维度。编辑保存时父级会剥掉 modelType（后端不支持改类型），
 * 但连通测试保留 modelType 以走正确的对话/向量/重排序/语音识别测试。
 * @returns 组装好的 ModelRequest；校验未通过时为 null。
 */
function buildInput(): ModelRequest | null {
  formError.value = ''
  // trimmedName/trimmedModelName/trimmedBaseUrl：去首尾空格后的实际提交值
  const trimmedName = name.value.trim()
  const trimmedModelName = modelName.value.trim()
  const trimmedBaseUrl = baseUrl.value.trim()
  if (!trimmedName) {
    formError.value = t(`${props.labelPrefix}.enterName`)
    return null
  }
  if (!trimmedModelName) {
    formError.value = t(`${props.labelPrefix}.enterModelName`)
    return null
  }
  if (!trimmedBaseUrl) {
    formError.value = t(`${props.labelPrefix}.enterApiUrl`)
    return null
  }
  // 个人模型地址预校验：仅个人口径执行，按失败分类取 settings.model 下文案；
  // 企业口径（admin.models）可填内网地址，直接放行交服务端校验
  if (props.labelPrefix === 'settings.model') {
    // urlError：预校验失败分类，通过为 null
    const urlError = validatePersonalModelUrl(trimmedBaseUrl)
    if (urlError) {
      formError.value = t(`settings.model.apiUrlError.${urlError}`)
      return null
    }
  }
  // parsedEmbeddingDimensions：embedding 向量维度，须为正整数；
  // chat 模型不校验也不发送，避免旧表单残留值污染对话模型入参
  const parsedEmbeddingDimensions = isEmbedding.value
    ? Number(embeddingDimensions.value.trim())
    : undefined
  if (
    isEmbedding.value &&
    (!Number.isInteger(parsedEmbeddingDimensions) || (parsedEmbeddingDimensions ?? 0) <= 0)
  ) {
    formError.value = t(`${props.labelPrefix}.enterEmbeddingDimensions`)
    return null
  }
  // trimmedContextWindow：去空格后的上下文窗口文本，留空表示不传；embedding / reranker / asr 不使用
  const trimmedContextWindow = contextWindowTokens.value.trim()
  // parsedContextWindow：解析后的整数 token 数；留空或非 chat 时为 undefined
  const parsedContextWindow =
    isChat.value && trimmedContextWindow ? Number(trimmedContextWindow) : undefined
  if (
    parsedContextWindow !== undefined &&
    (!Number.isInteger(parsedContextWindow) || parsedContextWindow < 1024)
  ) {
    formError.value = t(`${props.labelPrefix}.enterContextWindow`)
    return null
  }
  return {
    name: trimmedName,
    modelName: trimmedModelName,
    baseUrl: trimmedBaseUrl,
    ...(clearKey.value ? { apiKey: '' } : apiKey.value ? { apiKey: apiKey.value } : {}),
    // 管理员发送所选类型；个人模型固定 chat。编辑保存由父级剥掉本字段，
    // 连通测试保留本字段以区分对话、向量、重排序与语音识别接口
    modelType: isAdmin.value ? modelType.value : 'chat',
    // 上面已校验 embedding 维度为正整数，这里用非空断言满足严格可选字段类型
    ...(isEmbedding.value ? { embeddingDimensions: parsedEmbeddingDimensions! } : {}),
    // embedding / reranker / asr 不参与聊天生成，深度思考恒 false；chat 才使用表单开关
    supportsDeepThinking: isChat.value ? deepThinking.value : false,
    // 公司指定只在企业口径发送；个人模型不展示、不发送，服务端恒定为 false
    ...(isAdmin.value ? { companyDesignated: companyDesignated.value } : {}),
    ...(parsedContextWindow !== undefined ? { contextWindowTokens: parsedContextWindow } : {}),
  }
}

/**
 * 点「测试连通」：用当前表单值调父级传入的测试接口（不落库），
 * 结果常驻显示在弹框内：成功带耗时毫秒，失败显示服务端归类原因；
 * 测试接口本身报错（400 地址不合规等）显示服务端 message。
 * 编辑时 Key 留空按无 Key 测试，弹框内有文案提醒重新填写已保存 Key。
 */
async function runTest(): Promise<void> {
  if (testing.value) return
  // 先清上次测试结果：本次若被本地校验（含个人地址预校验）拦下，
  // 弹框里只留常驻校验错误，不残留上次的成功/失败文案误导
  testResult.value = ''
  // input：当前表单组装的测试入参，校验未通过为 null 不发请求
  const input = buildInput()
  if (!input) return
  testing.value = true
  try {
    // result：服务端连通测试结果（ok/耗时/失败原因）
    const result = await props.testFn(input)
    testOk.value = result.ok
    testResult.value = result.ok
      ? result.latencyMs !== undefined
        ? t(`${props.labelPrefix}.testOk`, { ms: result.latencyMs })
        : t(`${props.labelPrefix}.testOkNoLatency`)
      : result.message
        ? t(`${props.labelPrefix}.testFail`, { message: result.message })
        : t(`${props.labelPrefix}.testFailNoMessage`)
  } catch (err) {
    testOk.value = false
    testResult.value = apiErrorMessage(err, t)
  } finally {
    testing.value = false
  }
}

/** 点「保存」：本地校验通过后经 submit 事件交回父级调保存接口；失败由父级常驻提示且不关弹框。 */
function submit(): void {
  // input：组装好的模型入参，校验未通过为 null 不提交
  const input = buildInput()
  if (input) emit('submit', input)
}
</script>

<template>
  <!-- 模型表单弹框：复用既有 Modal 面板，字段与按钮样式与既有弹框一致 -->
  <Modal :title="title" @close="emit('close')">
    <!-- 模型类型：仅管理员企业模型展示；新增可切换，编辑只展示不可改。
         按钮复用既有 ghostBtn，选中态复用设置页模式按钮的浅色选中底 -->
    <template v-if="isAdmin">
      <label class="flab">{{ t(`${labelPrefix}.formModelType`) }}</label>
      <div class="modelTypeRow" role="group" :aria-label="t(`${labelPrefix}.formModelType`)">
        <button
          type="button"
          class="ghostBtn modelTypeBtn"
          :class="{ on: modelType === 'chat' }"
          :disabled="!!initial"
          :aria-pressed="modelType === 'chat'"
          @click="modelType = 'chat'"
        >
          {{ t(`${labelPrefix}.modelTypeChat`) }}
        </button>
        <button
          type="button"
          class="ghostBtn modelTypeBtn"
          :class="{ on: modelType === 'embedding' }"
          :disabled="!!initial"
          :aria-pressed="modelType === 'embedding'"
          @click="modelType = 'embedding'"
        >
          {{ t(`${labelPrefix}.modelTypeEmbedding`) }}
        </button>
        <button
          type="button"
          class="ghostBtn modelTypeBtn"
          :class="{ on: modelType === 'reranker' }"
          :disabled="!!initial"
          :aria-pressed="modelType === 'reranker'"
          @click="modelType = 'reranker'"
        >
          {{ t(`${labelPrefix}.modelTypeReranker`) }}
        </button>
        <button
          type="button"
          class="ghostBtn modelTypeBtn"
          :class="{ on: modelType === 'asr' }"
          :disabled="!!initial"
          :aria-pressed="modelType === 'asr'"
          @click="modelType = 'asr'"
        >
          {{ t(`${labelPrefix}.modelTypeAsr`) }}
        </button>
      </div>
      <p v-if="initial" class="muted formHint">
        {{ t(`${labelPrefix}.formModelTypeLockedHint`) }}
      </p>
      <!-- embedding 用途与数据边界：在线向量模型会收到待判断问题，
           开发期可先用在线模型，正式期可换私有部署 -->
      <p v-if="isEmbedding" class="muted formHint">
        {{ t(`${labelPrefix}.formEmbeddingDesc`) }}
      </p>
      <!-- reranker 用途与数据边界：在线重排序模型会收到问题与候选片段，
           开发期可先用在线模型，正式期可换私有部署 -->
      <p v-if="isReranker" class="muted formHint">
        {{ t(`${labelPrefix}.formRerankerDesc`) }}
      </p>
      <!-- asr 用途与数据边界：聊天录音上传转写、语言自动识别、转写后删除录音，
           开发期可先用在线模型，正式期可换私有部署 -->
      <p v-if="isAsr" class="muted formHint">
        {{ t(`${labelPrefix}.formAsrDesc`) }}
      </p>
    </template>
    <label class="flab">{{ t(`${labelPrefix}.formName`) }}</label>
    <input v-model="name" maxlength="50" :placeholder="t(`${labelPrefix}.formNamePlaceholder`)">
    <label class="flab">{{ t(`${labelPrefix}.formModelName`) }}</label>
    <input
      v-model="modelName"
      maxlength="200"
      :placeholder="
        isEmbedding
          ? t(`${labelPrefix}.formEmbeddingModelNamePlaceholder`)
          : isReranker
            ? t(`${labelPrefix}.formRerankerModelNamePlaceholder`)
            : isAsr
              ? t(`${labelPrefix}.formAsrModelNamePlaceholder`)
              : t(`${labelPrefix}.formModelNamePlaceholder`)
      "
    >
    <label class="flab">{{ t(`${labelPrefix}.formApiUrl`) }}</label>
    <input v-model="baseUrl" maxlength="1000" placeholder="https://…">
    <p class="muted formHint">{{ t(`${labelPrefix}.formApiUrlHint`) }}</p>
    <label class="flab">{{ t(`${labelPrefix}.formApiKey`) }}</label>
    <input
      v-model="apiKey"
      type="password"
      :disabled="clearKey"
      :placeholder="initial ? t(`${labelPrefix}.apiKeyPlaceholderEdit`) : '••••••••'"
    >
    <p class="muted formHint">{{ t(`${labelPrefix}.formApiKeyHint`) }}</p>
    <!-- 编辑模式才有清除 Key 选项：勾选后保存传空字符串，改为无 Key 模型 -->
    <label v-if="initial" class="clearKeyRow">
      <input v-model="clearKey" type="checkbox">
      {{ t(`${labelPrefix}.clearApiKey`) }}
    </label>
    <!-- 深度思考开关：仅 chat 模型展示，复用既有 CapSwitch 胶囊开关 -->
    <div v-if="isChat" class="deepRow">
      <span>
        <span class="deepName">{{ t(`${labelPrefix}.formDeepThinking`) }}</span>
        <span class="muted formHint">{{ t(`${labelPrefix}.formDeepThinkingDesc`) }}</span>
      </span>
      <CapSwitch
        :on="deepThinking"
        :label="t(`${labelPrefix}.formDeepThinking`)"
        @toggle="deepThinking = !deepThinking"
      />
    </div>
    <!-- 公司指定模型开关：仅企业模型展示，复用 CapSwitch；企业自主决定，在线或私有化均可 -->
    <div v-if="labelPrefix === 'admin.models'" class="deepRow">
      <span>
        <span class="deepName">{{ t(`${labelPrefix}.formCompanyDesignated`) }}</span>
        <span class="muted formHint">{{ t(`${labelPrefix}.formCompanyDesignatedDesc`) }}</span>
      </span>
      <CapSwitch
        :on="companyDesignated"
        :label="t(`${labelPrefix}.formCompanyDesignated`)"
        @toggle="companyDesignated = !companyDesignated"
      />
    </div>
    <!-- 向量维度：仅 embedding 展示，默认 1024，须与服务商实际输出维度一致 -->
    <template v-if="isEmbedding">
      <label class="flab">{{ t(`${labelPrefix}.formEmbeddingDimensions`) }}</label>
      <input
        v-model="embeddingDimensions"
        inputmode="numeric"
        :placeholder="t(`${labelPrefix}.formEmbeddingDimensionsPlaceholder`)"
      >
      <p class="muted formHint">{{ t(`${labelPrefix}.formEmbeddingDimensionsHint`) }}</p>
    </template>
    <!-- 上下文窗口：仅 chat 模型展示，企业与个人都可填，留空按服务端默认预算；
         reranker / asr 无此字段，不展示 -->
    <template v-else-if="isChat">
      <label class="flab">{{ t(`${labelPrefix}.formContextWindow`) }}</label>
      <input
        v-model="contextWindowTokens"
        inputmode="numeric"
        :placeholder="t(`${labelPrefix}.formContextWindowPlaceholder`)"
      >
      <p class="muted formHint">{{ t(`${labelPrefix}.formContextWindowHint`) }}</p>
    </template>
    <!-- 编辑时测试 Key 口径提醒：留空按无 Key 测，已保存 Key 需重新填写 -->
    <p v-if="initial" class="muted formHint">{{ t(`${labelPrefix}.testEditKeyHint`) }}</p>
    <!-- 本地校验错误常驻提示 -->
    <p v-if="formError" class="formError" role="alert">{{ formError }}</p>
    <!-- 保存失败常驻提示：浅红底错误条（与页面 errorBar 同口径），在弹框内看得见，
         不靠被弹框遮挡的背景页面提示条；改完再保存由父级清空 -->
    <div v-if="saveError" class="saveErrorBar" role="alert">{{ saveError }}</div>
    <!-- 测试结果常驻提示：成功绿、失败红，改完可再测 -->
    <p v-if="testResult" class="testResult" :class="{ ok: testOk }" role="status">
      {{ testResult }}
    </p>
    <div class="modalBtns">
      <button class="ghostBtn" :disabled="testing || saving" @click="runTest">
        {{
          testing
            ? t(`${labelPrefix}.testing`)
            : isEmbedding
              ? t(`${labelPrefix}.testEmbeddingConnection`)
              : isReranker
                ? t(`${labelPrefix}.testRerankerConnection`)
                : isAsr
                  ? t(`${labelPrefix}.testAsrConnection`)
                  : t(`${labelPrefix}.testConnection`)
        }}
      </button>
      <button class="primary" :disabled="saving || testing" @click="submit">
        {{ saving ? t(`${labelPrefix}.saving`) : t('common.save') }}
      </button>
      <button class="ghostBtn" :disabled="saving" @click="emit('close')">
        {{ t('common.cancel') }}
      </button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
// 模型类型选择行：复用 ghostBtn，选中态与设置页模式按钮一致（浅色选中底+加粗）
.modelTypeRow {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  .modelTypeBtn {
    min-width: 128px;
    &.on {
      background: var(--sw-selected);
      font-weight: 700;
      border-color: #d6d3cd;
    }
  }
}
// 字段说明小字：紧贴输入框下方，不撑大弹框
.formHint {
  font-size: 12px;
  line-height: 1.5;
  margin: 6px 0 0;
}
// 清除 Key 勾选行：勾选框与文案同行可点
.clearKeyRow {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 10px;
  font-size: 13px;
  cursor: pointer;
}
// 深度思考开关行：左侧名称+说明、右侧胶囊开关，与设置页开关行口径一致
.deepRow {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-top: 16px;
  .deepName {
    display: block;
    font-weight: 600;
    font-size: 14px;
  }
}
// 本地校验错误：红色常驻文案
.formError {
  color: #b91c1c;
  font-size: 13px;
  line-height: 1.5;
  margin: 12px 0 0;
}
// 保存失败错误条：浅红底红字，与设置页/管理页 errorBar 同口径，常驻到再次提交或关弹框
.saveErrorBar {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  border-radius: 10px;
  padding: 10px 14px;
  margin-top: 12px;
  font-size: 13px;
  line-height: 1.5;
}
// 测试结果：失败红色、成功绿色，常驻到下次测试或关弹框
.testResult {
  color: #b91c1c;
  font-size: 13px;
  line-height: 1.5;
  margin: 12px 0 0;
  &.ok {
    color: #15803d;
  }
}
// 弹框底部按钮行：居中横排，按钮复用既有 ghostBtn/primary
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
  flex-wrap: wrap;
}
</style>

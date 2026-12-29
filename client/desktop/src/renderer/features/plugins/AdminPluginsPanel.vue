<script setup lang="ts">
/**
 * 管理员插件管理面板（管理页 sec=plugins 子页面本体）：
 * 市场插件上架 MCP/Skills、编辑、上下架、删除；全企业个人
 * 插件清单（添加人、类型、域名、状态，不含密钥）与单独停用/
 * 恢复；个人插件全局开关（关闭立即停用已有个人插件、重开
 * 恢复，由服务端执行，本面板保存后如实提示）。
 * 数据接真实接口（lib/api/plugins 管理员接口与 lib/api/models
 * 企业设置）；管理员全量列表接口未实现时回落市场列表并明示
 * 已下架项不可见，不假装全量。技能保存新版本后员工自动
 * 升级（拍板第 8 项），表单内明示。
 * 按钮复用既有 primary/ghostBtn，下拉用自绘 PluginDropdown，
 * 开关用既有 CapSwitch；文案经 vue-i18n 取词（plugins.*）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import Pager from '@/components/Pager.vue'
import CapSwitch from '@/components/CapSwitch.vue'
import { confirmDialog } from '@/components/confirm'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import { getAdminSettings, updateAdminSettings } from '@/lib/api/models'
import {
  buildPersonalMcpRequest,
  buildPersonalSkillRequest,
  createAdminPlugin,
  deleteAdminPlugin,
  disableAdminPersonalPlugin,
  enableAdminPersonalPlugin,
  listAdminPersonalPlugins,
  listAdminPlugins,
  pluginStatusKind,
  testPersonalMcp,
  updateAdminPlugin,
  validateMcpForm,
  validateSkillForm,
  type PersonalMcpFormInput,
  type PluginAuthType,
  type PluginEntry,
  type PluginFormError,
  type PluginType,
  type SkillFormInput,
} from '@/lib/api/plugins'
import PluginDropdown from './PluginDropdown.vue'

// 国际化取词函数：面板全部文案经它取词
const { t } = useI18n()
// 演示 store：只借全局 toast 反馈操作结果
const demo = useDemoStore()

// tab：管理页签，market 市场插件、personal 个人插件清单
const tab = ref<'market' | 'personal'>('market')
// typeFilter：类型筛选，all 全部、mcp 连接器、skill 技能
const typeFilter = ref<'all' | PluginType>('all')
// keyword：市场名称搜索关键词
const keyword = ref('')
// page/per：当前页签分页（可选 10/20/30/50/100，默认 10）
const page = ref(1)
const per = ref(10)
// items/total：当前页签本页条目与总条数
const items = ref<PluginEntry[]>([])
const total = ref(0)
// loading：列表加载中标记
const loading = ref(false)
// busyId：正在上下架/删除/停用恢复的插件标识
const busyId = ref('')
// fellBack：管理员全量列表回落市场列表标记，已下架项不可见时明示
const fellBack = ref(false)
// allowPersonal：个人插件全局开关当前值，未拉到时为 null
const allowPersonal = ref<boolean | null>(null)
// switchSaving：全局开关保存中标记
const switchSaving = ref(false)
// typeOptions：类型筛选自绘下拉选项
const typeOptions = computed(() => [
  { value: 'all', label: t('plugins.adminTabMarket') },
  { value: 'mcp', label: t('plugins.kindMcp') },
  { value: 'skill', label: t('plugins.kindSkill') },
])

/**
 * 拉取当前页签列表：市场走管理员全量（回落市场并标记），
 * 个人清单走全企业个人插件接口；失败 toast 准确提示。
 */
async function load(): Promise<void> {
  loading.value = true
  try {
    // params：类型/关键词/分页查询参数
    const params = {
      ...(typeFilter.value === 'all' ? {} : { type: typeFilter.value }),
      keyword: keyword.value,
      page: page.value,
      pageSize: per.value,
    }
    if (tab.value === 'market') {
      // result：管理员市场列表，可能为回落结果
      const result = await listAdminPlugins(params)
      items.value = result.items
      total.value = result.total
      fellBack.value = result.fellBack
    } else {
      // result：全企业个人插件清单
      const result = await listAdminPersonalPlugins(params)
      // 服务端未按类型筛选时前端再过滤展示（总数仍以服务端为准）
      items.value =
        typeFilter.value === 'all'
          ? result.items
          : result.items.filter((item) => item.type === typeFilter.value)
      total.value = result.total
      fellBack.value = false
    }
  } catch (err) {
    demo.toast(t('plugins.loadFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    loading.value = false
  }
}

/** 拉取个人插件全局开关当前值；失败保留未知状态不编造。 */
async function loadSwitch(): Promise<void> {
  try {
    // settings：企业设置，含 allowPersonalPlugins
    const settings = await getAdminSettings()
    allowPersonal.value = settings.allowPersonalPlugins ?? true
  } catch {
    allowPersonal.value = null
  }
}

/**
 * 保存个人插件全局开关：关闭立即停用已有个人插件、
 * 重开恢复（服务端执行）；保存失败回滚本地显示并提示。
 */
async function toggleSwitch(): Promise<void> {
  if (allowPersonal.value === null || switchSaving.value) return
  // next：目标开关值
  const next = !allowPersonal.value
  switchSaving.value = true
  try {
    // settings：保存后的企业设置，以服务端回值为准
    const settings = await updateAdminSettings({ allowPersonalPlugins: next })
    allowPersonal.value = settings.allowPersonalPlugins ?? next
    demo.toast(t('plugins.adminGlobalSwitchSaved'))
    void load()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    switchSaving.value = false
  }
}

// 切页签/筛选回第一页重拉；分页变化重拉
watch([tab, typeFilter], () => {
  page.value = 1
  void load()
})
watch([page, per], () => void load())
// 进入面板拉列表与全局开关
onMounted(() => {
  void load()
  void loadSwitch()
})

/**
 * 插件状态文案：市场看上架状态，个人看管控/启停状态。
 * @param plugin 插件条目。
 * @returns 当前语言状态文案。
 */
function statusLabel(plugin: PluginEntry): string {
  if (tab.value === 'market') {
    return plugin.listed === false ? t('plugins.adminUnlisted') : t('plugins.adminListed')
  }
  // kind：状态归类代码
  const kind = pluginStatusKind(plugin)
  if (kind === 'disabledByAdmin') return t('plugins.statusDisabledByAdmin')
  if (kind === 'oauthPending') return t('plugins.statusOauthPending')
  if (kind === 'oauthExpired') return t('plugins.statusOauthExpired')
  if (kind === 'enabled') return t('plugins.statusEnabled')
  return t('plugins.statusAddedDisabled')
}

/**
 * 上架/下架市场插件：下架先确认（已添加自动停用）。
 * @param plugin 市场插件条目。
 * @param listed true 上架、false 下架。
 */
async function setListed(plugin: PluginEntry, listed: boolean): Promise<void> {
  if (!listed) {
    // ok：用户是否确认下架
    const ok = await confirmDialog({
      message: t('plugins.adminUnlistConfirm', { name: plugin.name }),
      danger: true,
    })
    if (!ok) return
  }
  busyId.value = plugin.id
  try {
    await updateAdminPlugin(plugin.id, { listed })
    demo.toast(t('plugins.updatedToast', { name: plugin.name }))
    void load()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 删除上架插件：先确认，逻辑删除并下架、记录保留审计。
 * @param plugin 市场插件条目。
 */
async function deletePlugin(plugin: PluginEntry): Promise<void> {
  // ok：用户是否确认删除
  const ok = await confirmDialog({
    message: t('plugins.adminDeleteConfirm', { name: plugin.name }),
    danger: true,
  })
  if (!ok) return
  busyId.value = plugin.id
  try {
    await deleteAdminPlugin(plugin.id)
    demo.toast(t('plugins.deletedToast', { name: plugin.name }))
    void load()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 单独停用个人插件：先确认，立即生效并通知添加人。
 * @param plugin 个人插件条目。
 */
async function disablePersonal(plugin: PluginEntry): Promise<void> {
  // ok：用户是否确认单独停用
  const ok = await confirmDialog({
    message: t('plugins.adminDisablePersonalConfirm', { name: plugin.name }),
    danger: true,
  })
  if (!ok) return
  busyId.value = plugin.id
  try {
    await disableAdminPersonalPlugin(plugin.id)
    demo.toast(t('plugins.adminDisabledToast', { name: plugin.name }))
    void load()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 恢复被单独停用的个人插件。
 * @param plugin 个人插件条目。
 */
async function enablePersonal(plugin: PluginEntry): Promise<void> {
  busyId.value = plugin.id
  try {
    await enableAdminPersonalPlugin(plugin.id)
    demo.toast(t('plugins.adminEnabledToast', { name: plugin.name }))
    void load()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 表单校验原因到文案的映射。
 * @param error 校验失败原因。
 * @returns 当前语言提示文案。
 */
function formErrorLabel(error: PluginFormError): string {
  const keys: Record<PluginFormError, string> = {
    name: 'plugins.errorName',
    description: 'plugins.errorDescription',
    endpoint: 'plugins.errorEndpoint',
    apiKey: 'plugins.errorApiKey',
    skillContent: 'plugins.errorSkillContent',
    scriptLanguage: 'plugins.errorScriptLanguage',
    version: 'plugins.errorVersion',
  }
  return t(keys[error])
}

// ---- 上架/编辑表单（MCP 与技能共用弹窗，按类型切换字段） ----
/** 空的 MCP 表单快照。 */
function emptyMcpForm(): PersonalMcpFormInput {
  return {
    name: '',
    description: '',
    endpointUrl: '',
    authType: 'api_key',
    apiKey: '',
    oauthAuthorizationUrl: '',
    oauthTokenUrl: '',
    oauthClientId: '',
    oauthClientSecret: '',
    oauthScopes: '',
  }
}
/** 空的技能表单快照。 */
function emptySkillForm(): SkillFormInput {
  return {
    name: '',
    description: '',
    version: '',
    skillContent: '',
    scriptLanguage: '',
    scriptContent: '',
  }
}
// formOpen：上架/编辑弹窗是否打开
const formOpen = ref(false)
// formType：表单插件类型，编辑时固定不可改
const formType = ref<PluginType>('mcp')
// editingId：正在编辑的插件标识，上架时为空串
const editingId = ref('')
// mcpForm/skillForm：两类表单快照，按 formType 取用
const mcpForm = ref<PersonalMcpFormInput>(emptyMcpForm())
const skillForm = ref<SkillFormInput>(emptySkillForm())
// recommended：是否推荐
const recommended = ref(false)
// formError：校验或提交失败文案
const formError = ref('')
// saving/testing：保存与连通测试进行中标记
const saving = ref(false)
const testing = ref(false)
// testResult：连通测试结果文案
const testResult = ref('')
// authOptions：鉴权方式下拉选项
const authOptions = computed(() => [
  { value: 'none', label: t('plugins.authNone') },
  { value: 'api_key', label: t('plugins.authApiKey') },
  { value: 'oauth', label: t('plugins.authOauth') },
])
// scriptLanguageOptions：脚本语言下拉选项
const scriptLanguageOptions = computed(() => [
  { value: '', label: t('plugins.scriptLanguageNone') },
  { value: 'python', label: t('plugins.scriptPython') },
  { value: 'javascript', label: t('plugins.scriptJavascript') },
])
// formTitle：弹窗标题，编辑/上架 MCP/上架技能三态
const formTitle = computed(() => {
  if (editingId.value) return t('plugins.adminFormTitleEdit')
  return formType.value === 'mcp'
    ? t('plugins.adminFormTitleAddMcp')
    : t('plugins.adminFormTitleAddSkill')
})

/**
 * 打开上架弹窗并重置表单。
 * @param type 上架类型 mcp 或 skill。
 */
function openCreate(type: PluginType): void {
  formType.value = type
  editingId.value = ''
  mcpForm.value = emptyMcpForm()
  skillForm.value = emptySkillForm()
  recommended.value = false
  formError.value = ''
  testResult.value = ''
  formOpen.value = true
}

/**
 * 打开编辑弹窗：回填名称/说明/推荐/地址鉴权或技能正文版本，
 * 密钥不回显（留空不改）。
 * @param plugin 市场插件条目。
 */
function openEdit(plugin: PluginEntry): void {
  formType.value = plugin.type
  editingId.value = plugin.id
  recommended.value = plugin.recommended
  mcpForm.value = {
    ...emptyMcpForm(),
    name: plugin.name,
    description: plugin.description ?? '',
    endpointUrl: plugin.endpointUrl ?? '',
    authType: (plugin.authType as PluginAuthType) || 'none',
  }
  skillForm.value = {
    name: plugin.name,
    description: plugin.description ?? '',
    version: plugin.version ?? '',
    skillContent: plugin.skillContent ?? '',
    scriptLanguage: plugin.scriptLanguage ?? '',
    scriptContent: plugin.scriptContent ?? '',
  }
  formError.value = ''
  testResult.value = ''
  formOpen.value = true
}

/** 测试上架 MCP 连通性：先本地校验，测试不落库。 */
async function testMcp(): Promise<void> {
  // error：本地校验首个失败原因，编辑时允许密钥留空
  const error = validateMcpForm(mcpForm.value, { allowEmptyApiKey: Boolean(editingId.value) })
  if (error) {
    formError.value = formErrorLabel(error)
    return
  }
  formError.value = ''
  testing.value = true
  try {
    // result：连通测试结果（复用个人测试接口口径，管理员地址含内网）
    const result = await testPersonalMcp(buildPersonalMcpRequest(mcpForm.value))
    if (result.ok) {
      // names：工具名称清单
      const names = result.tools?.map((tool) => tool.name) ?? result.toolNames ?? []
      testResult.value = names.length
        ? t('plugins.testOk', { tools: names.join('、') })
        : t('plugins.testOkNoTools')
    } else {
      testResult.value = t('plugins.testFailed', { message: result.message ?? '' })
    }
  } catch (err) {
    testResult.value = t('plugins.testFailed', { message: apiErrorMessage(err, t) })
  } finally {
    testing.value = false
  }
}

/** 保存上架/编辑：按类型组装请求，技能新版本员工自动升级。 */
async function saveForm(): Promise<void> {
  formError.value = ''
  if (formType.value === 'mcp') {
    // error：MCP 表单校验结果
    const error = validateMcpForm(mcpForm.value, { allowEmptyApiKey: Boolean(editingId.value) })
    if (error) {
      formError.value = formErrorLabel(error)
      return
    }
  } else {
    // error：技能表单校验结果
    const error = validateSkillForm(skillForm.value)
    if (error) {
      formError.value = formErrorLabel(error)
      return
    }
  }
  saving.value = true
  try {
    if (formType.value === 'mcp') {
      // base：MCP 请求体基础字段
      const base = buildPersonalMcpRequest(mcpForm.value)
      if (editingId.value) {
        await updateAdminPlugin(editingId.value, { ...base, recommended: recommended.value })
      } else {
        await createAdminPlugin({ ...base, type: 'mcp', recommended: recommended.value })
      }
      demo.toast(
        editingId.value
          ? t('plugins.updatedToast', { name: base.name })
          : t('plugins.createdToast', { name: base.name }),
      )
    } else {
      // base：技能请求体基础字段
      const base = buildPersonalSkillRequest(skillForm.value)
      if (editingId.value) {
        await updateAdminPlugin(editingId.value, {
          ...base,
          scriptContent: base.scriptContent ?? '',
          scriptLanguage: base.scriptLanguage ?? '',
          recommended: recommended.value,
        })
      } else {
        await createAdminPlugin({ ...base, type: 'skill', recommended: recommended.value })
      }
      demo.toast(
        editingId.value
          ? t('plugins.updatedToast', { name: base.name })
          : t('plugins.createdToast', { name: base.name }),
      )
    }
    formOpen.value = false
    void load()
  } catch (err) {
    formError.value = apiErrorMessage(err, t)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <!-- 管理员插件管理面板：全局开关、两页签列表与上架/编辑弹窗 -->
  <div>
    <p class="muted">{{ t('plugins.adminSubtitle') }}</p>

    <!-- 个人插件全局开关：关闭立即停用已有个人插件、重开恢复 -->
    <div class="switchRow">
      <div>
        <div>{{ t('plugins.adminGlobalSwitch') }}</div>
        <span class="muted metaText">{{ t('plugins.adminGlobalSwitchDesc') }}</span>
      </div>
      <CapSwitch
        :on="allowPersonal === true"
        :label="t('plugins.adminGlobalSwitch')"
        @toggle="toggleSwitch"
      />
    </div>

    <!-- 页签：市场插件 / 个人插件清单 -->
    <div class="tabRow" role="tablist">
      <button
        class="ghostBtn tabBtn"
        :class="{ on: tab === 'market' }"
        role="tab"
        :aria-selected="tab === 'market'"
        @click="tab = 'market'"
      >
        {{ t('plugins.adminTabMarket') }}
      </button>
      <button
        class="ghostBtn tabBtn"
        :class="{ on: tab === 'personal' }"
        role="tab"
        :aria-selected="tab === 'personal'"
        @click="tab = 'personal'"
      >
        {{ t('plugins.adminTabPersonal') }}
      </button>
    </div>

    <!-- 工具行：类型筛选（自绘下拉）、搜索、上架入口与刷新 -->
    <div class="filterRow">
      <PluginDropdown
        :model-value="typeFilter"
        :options="typeOptions"
        :label="t('plugins.adminTabMarket')"
        @update:model-value="typeFilter = $event as 'all' | PluginType"
      />
      <input
        v-model="keyword"
        type="text"
        :placeholder="t('plugins.searchPlaceholder')"
        @keyup.enter="page = 1; load()"
      />
      <button class="primary" @click="page = 1; load()">{{ t('plugins.search') }}</button>
      <template v-if="tab === 'market'">
        <button class="primary" @click="openCreate('mcp')">{{ t('plugins.adminAddMcp') }}</button>
        <button class="primary" @click="openCreate('skill')">{{ t('plugins.adminAddSkill') }}</button>
      </template>
      <button class="ghostBtn" :disabled="loading" @click="load()">
        {{ t('plugins.refresh') }}
      </button>
    </div>
    <div v-if="tab === 'market' && fellBack" class="noticeBar" role="note">
      {{ t('plugins.adminFallbackNotice') }}
    </div>

    <p v-if="loading" class="muted">{{ t('plugins.loading') }}</p>
    <p v-else-if="!items.length" class="muted">
      {{ tab === 'market' ? t('plugins.adminEmptyMarket') : t('plugins.adminEmptyPersonal') }}
    </p>
    <table v-else>
      <thead>
        <tr>
          <th>{{ t('plugins.fieldName') }}</th>
          <th style="width: 220px">{{ t('plugins.adminTabMarket') }}</th>
          <th style="width: 300px; text-align: right">{{ t('plugins.edit') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="plugin in items" :key="plugin.id">
          <td>
            <b>{{ plugin.name }}</b>
            <span v-if="plugin.recommended" class="badgeOn" style="margin-left: 6px">
              {{ t('plugins.recommended') }}
            </span>
            <div v-if="plugin.description" class="muted metaText">{{ plugin.description }}</div>
            <div class="muted metaText">
              {{ plugin.type === 'mcp' ? t('plugins.kindMcp') : t('plugins.kindSkill') }}
              <span v-if="plugin.version">
                · {{ t('plugins.versionLabel', { version: plugin.version }) }}
              </span>
              <span v-if="plugin.hasScript"> · {{ t('plugins.hasScript') }}</span>
              <span v-if="plugin.owner">
                · {{ t('plugins.ownerLabel', { name: plugin.owner.name }) }}
              </span>
              <span v-if="plugin.endpointHost">
                · {{ t('plugins.endpointHostLabel', { host: plugin.endpointHost }) }}
              </span>
            </div>
          </td>
          <td>
            <span
              :class="
                plugin.listed === false || plugin.disabledByAdmin ? 'badgeOff' : 'badgeOn'
              "
            >
              {{ statusLabel(plugin) }}
            </span>
          </td>
          <td style="text-align: right">
            <div class="rowActions">
              <template v-if="tab === 'market'">
                <button class="ghostBtn" :disabled="busyId === plugin.id" @click="openEdit(plugin)">
                  {{ t('plugins.edit') }}
                </button>
                <button
                  v-if="plugin.listed === false"
                  class="ghostBtn"
                  :disabled="busyId === plugin.id"
                  @click="setListed(plugin, true)"
                >
                  {{ t('plugins.adminList') }}
                </button>
                <button
                  v-else
                  class="ghostBtn"
                  :disabled="busyId === plugin.id"
                  @click="setListed(plugin, false)"
                >
                  {{ t('plugins.adminUnlist') }}
                </button>
                <button
                  class="ghostBtn danger"
                  :disabled="busyId === plugin.id"
                  @click="deletePlugin(plugin)"
                >
                  {{ t('plugins.delete') }}
                </button>
              </template>
              <template v-else>
                <button
                  v-if="!plugin.disabledByAdmin"
                  class="ghostBtn danger"
                  :disabled="busyId === plugin.id"
                  @click="disablePersonal(plugin)"
                >
                  {{ t('plugins.adminDisablePersonal') }}
                </button>
                <button
                  v-else
                  class="ghostBtn"
                  :disabled="busyId === plugin.id"
                  @click="enablePersonal(plugin)"
                >
                  {{ t('plugins.adminEnablePersonal') }}
                </button>
              </template>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="page" v-model:per="per" :total="total" />

    <!-- 上架/编辑弹窗：按类型切换 MCP 与技能字段 -->
    <Modal v-if="formOpen" :title="formTitle" @close="formOpen = false">
      <template v-if="formType === 'mcp'">
        <label class="flab">{{ t('plugins.fieldName') }}</label>
        <input v-model="mcpForm.name" type="text" :placeholder="t('plugins.fieldNamePlaceholder')" />
        <label class="flab">{{ t('plugins.fieldDescription') }}</label>
        <input
          v-model="mcpForm.description"
          type="text"
          :placeholder="t('plugins.fieldDescriptionPlaceholder')"
        />
        <label class="flab">{{ t('plugins.fieldEndpoint') }}</label>
        <input
          v-model="mcpForm.endpointUrl"
          type="text"
          :placeholder="t('plugins.fieldEndpointPlaceholder')"
        />
        <p class="muted metaText">{{ t('plugins.fieldEndpointHint') }}</p>
        <label class="flab">{{ t('plugins.fieldAuthType') }}</label>
        <PluginDropdown
          :model-value="mcpForm.authType"
          :options="authOptions"
          :label="t('plugins.fieldAuthType')"
          @update:model-value="mcpForm.authType = $event as PluginAuthType"
        />
        <template v-if="mcpForm.authType === 'api_key'">
          <label class="flab">{{ t('plugins.fieldApiKey') }}</label>
          <input
            v-model="mcpForm.apiKey"
            type="password"
            :placeholder="
              editingId ? t('plugins.fieldApiKeyEditPlaceholder') : t('plugins.fieldApiKeyPlaceholder')
            "
          />
        </template>
        <template v-if="mcpForm.authType === 'oauth'">
          <p class="muted metaText">{{ t('plugins.oauthHint') }}</p>
          <label class="flab">{{ t('plugins.fieldOauthAuthorizationUrl') }}</label>
          <input v-model="mcpForm.oauthAuthorizationUrl" type="text" />
          <label class="flab">{{ t('plugins.fieldOauthTokenUrl') }}</label>
          <input v-model="mcpForm.oauthTokenUrl" type="text" />
          <label class="flab">{{ t('plugins.fieldOauthClientId') }}</label>
          <input v-model="mcpForm.oauthClientId" type="text" />
          <label class="flab">{{ t('plugins.fieldOauthClientSecret') }}</label>
          <input v-model="mcpForm.oauthClientSecret" type="password" />
          <label class="flab">{{ t('plugins.fieldOauthScopes') }}</label>
          <input v-model="mcpForm.oauthScopes" type="text" />
        </template>
        <p v-if="testResult" class="muted metaText" role="status">{{ testResult }}</p>
      </template>
      <template v-else>
        <label class="flab">{{ t('plugins.fieldName') }}</label>
        <input v-model="skillForm.name" type="text" :placeholder="t('plugins.fieldNamePlaceholder')" />
        <label class="flab">{{ t('plugins.fieldDescription') }}</label>
        <input
          v-model="skillForm.description"
          type="text"
          :placeholder="t('plugins.fieldDescriptionPlaceholder')"
        />
        <label class="flab">{{ t('plugins.fieldVersion') }}</label>
        <input
          v-model="skillForm.version"
          type="text"
          :placeholder="t('plugins.fieldVersionPlaceholder')"
        />
        <label class="flab">{{ t('plugins.fieldSkillContent') }}</label>
        <textarea
          v-model="skillForm.skillContent"
          rows="8"
          :placeholder="t('plugins.fieldSkillContentPlaceholder')"
        />
        <label class="flab">{{ t('plugins.fieldScriptLanguage') }}</label>
        <PluginDropdown
          :model-value="skillForm.scriptLanguage"
          :options="scriptLanguageOptions"
          :label="t('plugins.fieldScriptLanguage')"
          @update:model-value="skillForm.scriptLanguage = $event"
        />
        <label class="flab">{{ t('plugins.fieldScriptContent') }}</label>
        <textarea
          v-model="skillForm.scriptContent"
          rows="6"
          :placeholder="t('plugins.fieldScriptPlaceholder')"
        />
        <p class="muted metaText">
          {{ t('plugins.skillScriptHint') }} {{ t('plugins.adminSkillAutoUpgradeHint') }}
        </p>
      </template>
      <div class="switchRow">
        <div>
          <div>{{ t('plugins.fieldRecommended') }}</div>
          <span class="muted metaText">{{ t('plugins.fieldRecommendedDesc') }}</span>
        </div>
        <CapSwitch
          :on="recommended"
          :label="t('plugins.fieldRecommended')"
          @toggle="recommended = !recommended"
        />
      </div>
      <p v-if="formError" class="formError" role="alert">{{ formError }}</p>
      <div class="modalBtns">
        <button
          v-if="formType === 'mcp'"
          class="ghostBtn"
          :disabled="testing || saving"
          @click="testMcp"
        >
          {{ testing ? t('plugins.testing') : t('plugins.testConnection') }}
        </button>
        <button class="ghostBtn" :disabled="saving" @click="formOpen = false">
          {{ t('plugins.cancel') }}
        </button>
        <button class="primary" :disabled="saving" @click="saveForm">
          {{ t('plugins.save') }}
        </button>
      </div>
    </Modal>
  </div>
</template>

<style scoped lang="scss">
// 页签行：选中态浅橙底，与插件页页签一致
.tabRow {
  display: flex;
  gap: 10px;
  margin: 14px 0;
  flex-wrap: wrap;
}
.tabBtn.on {
  background: #fff3e8;
  border-color: var(--sw-accent);
  font-weight: 600;
}
// 开关行：文案与胶囊开关两端对齐（全局开关与推荐标记共用）
.switchRow {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 12px;
  padding: 14px 16px;
  margin: 12px 0;
}
// 元信息小字
.metaText {
  font-size: 13px;
  line-height: 1.6;
}
// 行内操作：右对齐横排，按钮复用 ghostBtn
.rowActions {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
  flex-wrap: wrap;
}
// 提示条：回落列表等常驻说明
.noticeBar {
  background: #fff3e8;
  border: 1px solid #f3d9c2;
  border-radius: 12px;
  padding: 10px 14px;
  margin-bottom: 12px;
  font-size: 13px;
}
// 表单错误文案
.formError {
  color: var(--sw-danger);
  font-size: 13px;
}
</style>

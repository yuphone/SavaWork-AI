<script setup lang="ts">
/**
 * 登录页：左右分栏铺满窗口，左侧品牌区、右侧表单区。
 *
 * 表单区多态切换：登录、注册、忘记密码、初始化管理员都走真实接口（带来源端标记）；
 * 进页面先查 GET /setup/status，未初始化时引导创建首个管理员，已初始化不显示；
 * 同时拉 GET /public/settings（登录前可读，只含企业名称与是否开放自注册）：
 * 关自注册时隐藏「前往注册」入口并提示联系管理员，已在注册表单则切回登录，
 * 企业名称有值时展示在副标题处；拉取失败按开放自注册处理，不误藏入口；
 * 验证码邮件未接通时服务端发码返回成功但用户收不到，界面如实提示收不到联系管理员；
 * 企业服务端地址与通用设置共用同一配置，登录时保存、进页面时回填。
 * 登录成功后跳回首页；管理员登录且有待审批申请时，延时弹托盘提示。
 * 界面文案全部经 vue-i18n 取词（auth.* 片段，品牌名/标语走 app.*），切换语言即时生效。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useAuthStore } from './store'
import { useSettingsStore } from '@/features/settings/store'
import { useDemoStore } from '@/lib/demo/store'
import { ApiError } from '@/lib/api/client'
import { getPublicSettings } from '@/lib/api/models'
import { DEFAULT_SETTINGS } from '@shared/settings'

/** 国际化取词函数：模板与脚本里的界面文案、校验与 toast 提示都经它按当前语言取词。 */
const { t } = useI18n()
/** 路由实例，登录成功后跳回首页。 */
const router = useRouter()
/** 登录态 store：写入当前用户并判断是否为管理员。 */
const auth = useAuthStore()
/** 演示 store：toast 反馈（待审批数走 auth store 真实接口计数）。 */
const demo = useDemoStore()
/** 设置 store：企业服务端地址的读取与保存，与通用设置共用同一配置。 */
const settingsStore = useSettingsStore()
/** 企业服务端地址输入值；先给演示默认值，挂载后以已保存的设置为准回填。 */
const serverAddr = ref(DEFAULT_SETTINGS.serverUrl)
// 进页面先加载已保存设置，把服务端地址回填到输入框，避免每次登录都要重填；
// 未保存过时设置默认值为开发联调地址（shared/settings 唯一配置处）。
// 地址回填后（API 层已指向该服务端）再查初始化状态与公开设置，
// 避免打到默认地址误判；两项互不依赖，并行拉取。
onMounted(async () => {
  await settingsStore.load()
  if (settingsStore.settings) serverAddr.value = settingsStore.settings.serverUrl
  await Promise.all([checkSetup(), loadPublicSettings()])
})
/** 组件卸载时清掉验证码重发倒计时定时器，避免离开页面后还跑。 */
onUnmounted(() => {
  if (countdownTimer) clearInterval(countdownTimer)
})
/**
 * 查系统初始化状态：未初始化切到创建首个管理员表单，已初始化保持登录表单；
 * 服务端不可达时不误导创建，保持登录表单，登录时再准确报连不上。
 */
async function checkSetup(): Promise<void> {
  try {
    if (!(await auth.setupStatus())) tab.value = 'setup'
  } catch {
    // 查不到状态按已初始化处理，不显示初始化入口
  }
}
/**
 * 拉公开企业设置（GET /public/settings，登录前可读）：企业名称展示在副标题处；
 * allowSelfRegister 为 false 时隐藏注册入口，若用户已点进注册表单则切回登录表单，
 * 避免对着已关闭的注册表单填半天才被服务端 403 拒绝。
 * 拉取失败（服务端不可达、旧服务端无此接口等）按开放自注册处理，不误藏入口，
 * 注册提交时服务端仍会做最终校验。
 */
async function loadPublicSettings(): Promise<void> {
  try {
    // publicSettings：只含 companyName 与 allowSelfRegister 两项
    const publicSettings = await getPublicSettings()
    companyName.value = publicSettings.companyName?.trim() ?? ''
    // 只有明确为 false 才关入口；缺省/为 true 都按开放处理
    allowSelfRegister.value = publicSettings.allowSelfRegister !== false
    if (!allowSelfRegister.value && tab.value === 'reg') tab.value = 'login'
  } catch {
    // 拉不到公开设置保持默认开放，不误藏注册入口、不打扰用户
  }
}
/** 右侧表单当前形态：login 登录、reg 注册、reset 忘记密码重置、setup 初始化，互斥切换。 */
const tab = ref<'login' | 'reg' | 'reset' | 'setup'>('login')
/**
 * 企业是否开放自注册（公开设置 allowSelfRegister）：默认 true，
 * 拉到明确 false 才隐藏注册入口并显示已关闭提示；拉取失败保持 true 不误藏。
 */
const allowSelfRegister = ref(true)
/** 企业名称（公开设置 companyName）：有值时展示在表单副标题处，为空不展示。 */
const companyName = ref('')
/** 登录邮箱输入值，不预填演示账号，须用真实企业账号登录。 */
const email = ref('')
/** 登录密码输入值，提交时发给企业服务端校验，不落盘。 */
const pwd = ref('')
/** 登录请求进行中标记：禁用提交按钮并显示登录中文案，防重复提交。 */
const loggingIn = ref(false)
/** 注册邮箱输入值。 */
const regEmail = ref('')
/** 注册显示姓名输入值，契约必填。 */
const regName = ref('')
/** 注册请求进行中标记：禁用提交按钮防重复提交。 */
const registering = ref(false)
/** 重置请求进行中标记：禁用提交按钮防重复提交。 */
const resetting = ref(false)
/** 初始化令牌输入值：服务端启动日志打印的一次性令牌。 */
const setupToken = ref('')
/** 初始化管理员邮箱输入值。 */
const setupEmail = ref('')
/** 初始化管理员密码输入值，至少 8 位。 */
const setupPwd = ref('')
/** 初始化管理员显示姓名输入值。 */
const setupName = ref('')
/** 初始化创建请求进行中标记：禁用提交按钮防重复提交。 */
const setupCreating = ref(false)
/** 验证码重发倒计时剩余秒数；大于 0 时发送按钮禁用并显示倒计时（注册与重置共用）。 */
const resendIn = ref(0)
/** 倒计时定时器句柄；组件卸载时清除。 */
let countdownTimer: ReturnType<typeof setInterval> | null = null
/** 注册时用户填写的邮箱验证码（邮件接通后与服务端校验）。 */
const regCode = ref('')
/** 注册时设置的新密码，至少 8 位。 */
const regPwd = ref('')
/** 注册时再次输入的确认密码，须与 regPwd 一致。 */
const regPwd2 = ref('')
/** 忘记密码重置的邮箱输入值。 */
const resetEmail = ref('')
/** 重置时用户填写的邮箱验证码（邮件接通后与服务端校验）。 */
const resetCode = ref('')
/** 重置时设置的新密码，至少 8 位。 */
const resetPwd = ref('')
/**
 * 邮箱格式的粗校验（本地正则，只拦明显写错的地址，不保证邮箱真实存在）。
 * @param e 待校验的邮箱字符串。
 * @returns 形如 名字@域名.后缀 为 true。
 */
const validEmail = (e: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e)

/**
 * 登录成功后的统一入口：登录态已由 auth.login 写入，这里跳首页；
 * 管理员且有待审批申请时延时弹托盘提示。
 */
function enter(): void {
  // 首次强制改密：标记未清先去改密页，守卫也会拦，这里显式跳避免闪一下主界面
  if (auth.mustChangePassword) {
    void router.push('/change-password')
    return
  }
  void router.push('/')
  if (auth.isAdmin) {
    // 先拉真实待审批数再提示，拉不到或为 0 不弹
    void auth.refreshPendingApplyCount().then(() => {
      if (auth.pendingApplyCount) {
        setTimeout(() => demo.toast(t('auth.pendingTray', { count: auth.pendingApplyCount })), 600)
      }
    })
  }
}
/**
 * 提交登录：校验邮箱、密码、服务端地址非空，保存服务端地址后调真实登录接口。
 * 失败按服务端状态码给准确提示：401 邮箱或密码不正确、403 账号停用、
 * 429 失败锁定、网络不可达提示检查地址与服务端是否启动；绝不静默假登录。
 */
async function doLogin(): Promise<void> {
  if (!validEmail(email.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (!pwd.value) return demo.toast(t('auth.enterPassword'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  if (loggingIn.value) return
  loggingIn.value = true
  try {
    // 服务端地址与通用设置共用同一配置，登录时保存（保存后 API 层立即走新地址）
    await settingsStore.update({ serverUrl: serverAddr.value.trim() })
    // persisted：refresh 令牌是否已交主进程加密保管，未保管成功要明确提示
    const persisted = await auth.login(email.value.trim(), pwd.value, t('auth.deviceName'))
    if (!persisted) demo.toast(t('auth.sessionNotPersisted'))
    enter()
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) demo.toast(t('auth.invalidCredentials'))
    else if (err instanceof ApiError && err.status === 403) demo.toast(t('auth.accountDisabled'))
    else if (err instanceof ApiError && err.status === 429) demo.toast(t('auth.loginLocked'))
    else if (err instanceof ApiError && err.status === 0)
      demo.toast(t('auth.serverUnreachable', { server: serverAddr.value.trim() }))
    else
      demo.toast(
        t('auth.loginFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  } finally {
    loggingIn.value = false
  }
}
/**
 * 启动验证码重发倒计时：按服务端返回的 resendAfter 秒数逐秒递减，
 * 归零后发送按钮恢复可点。参数 seconds：服务端给的重发间隔。
 */
function startCountdown(seconds: number): void {
  resendIn.value = seconds
  if (countdownTimer) clearInterval(countdownTimer)
  countdownTimer = setInterval(() => {
    resendIn.value -= 1
    if (resendIn.value <= 0 && countdownTimer) {
      clearInterval(countdownTimer)
      countdownTimer = null
    }
  }, 1000)
}
/**
 * 发送验证码共用逻辑：保存服务端地址后调真实发码接口，成功提示查收邮箱、
 * 收不到联系管理员（邮件未接通时如实说明），并按 resendAfter 启动倒计时；
 * 429 提示太频繁，其余失败带服务端消息提示，不假装已发送。
 * @param emailValue 接收验证码的邮箱输入值。
 * @param purpose 用途：register 注册，reset_password 忘记密码重置。
 */
async function sendCodeCommon(
  emailValue: string,
  purpose: 'register' | 'reset_password',
): Promise<void> {
  if (!validEmail(emailValue.trim())) return demo.toast(t('auth.enterValidEmailFirst'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  if (resendIn.value > 0) return
  try {
    await settingsStore.update({ serverUrl: serverAddr.value.trim() })
    // result：发码结果，resendAfter 决定倒计时秒数
    const result = await auth.sendVerificationCode(emailValue.trim(), purpose)
    startCountdown(result.resendAfter)
    demo.toast(t('auth.codeSent'))
  } catch (err) {
    if (err instanceof ApiError && err.status === 429) demo.toast(t('auth.codeSendTooFrequent'))
    else if (err instanceof ApiError && err.status === 0)
      demo.toast(t('auth.serverUnreachable', { server: serverAddr.value.trim() }))
    else
      demo.toast(
        t('auth.codeSendFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  }
}
/** 注册发送验证码：走真实发码接口，用途 register。 */
async function sendCode(): Promise<void> {
  await sendCodeCommon(regEmail.value, 'register')
}
/**
 * 提交注册：本地先校验邮箱、姓名、6 位验证码、密码长度与两次一致，
 * 再调真实注册接口，成功直接登录进主界面；失败按状态码准确提示：
 * 400 验证码错误或过期、403 自注册已关闭、409 邮箱已注册。
 */
async function doRegister(): Promise<void> {
  if (!validEmail(regEmail.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (!regName.value.trim()) return demo.toast(t('auth.enterName'))
  if (!/^\d{6}$/.test(regCode.value.trim())) return demo.toast(t('auth.enterCode'))
  if (regPwd.value.length < 8) return demo.toast(t('auth.passwordMin'))
  if (regPwd.value !== regPwd2.value) return demo.toast(t('auth.passwordMismatch'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  if (registering.value) return
  registering.value = true
  try {
    await settingsStore.update({ serverUrl: serverAddr.value.trim() })
    // persisted：refresh 令牌是否已交主进程加密保管，未保管成功要明确提示
    const persisted = await auth.register(
      regEmail.value.trim(),
      regCode.value.trim(),
      regPwd.value,
      regName.value.trim(),
      t('auth.deviceName'),
    )
    if (!persisted) demo.toast(t('auth.sessionNotPersisted'))
    demo.toast(t('auth.registerSuccess'))
    enter()
  } catch (err) {
    if (err instanceof ApiError && err.status === 400) demo.toast(t('auth.codeInvalid'))
    else if (err instanceof ApiError && err.status === 403) demo.toast(t('auth.registerClosed'))
    else if (err instanceof ApiError && err.status === 409) demo.toast(t('auth.emailRegistered'))
    else if (err instanceof ApiError && err.status === 0)
      demo.toast(t('auth.serverUnreachable', { server: serverAddr.value.trim() }))
    else
      demo.toast(
        t('auth.registerFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  } finally {
    registering.value = false
  }
}
/** 重置发送验证码：走真实发码接口，用途 reset_password。 */
async function sendResetCode(): Promise<void> {
  await sendCodeCommon(resetEmail.value, 'reset_password')
}
/**
 * 提交重置：本地校验邮箱、6 位验证码、新密码长度后调真实重置接口；
 * 成功后全部设备令牌失效，回登录表单并预填邮箱，用新密码重新登录，不自动登录。
 * 失败按状态码提示：400 验证码错误或过期。
 */
async function doReset(): Promise<void> {
  if (!validEmail(resetEmail.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (!/^\d{6}$/.test(resetCode.value.trim())) return demo.toast(t('auth.enterCode'))
  if (resetPwd.value.length < 8) return demo.toast(t('auth.newPasswordMin'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  if (resetting.value) return
  resetting.value = true
  try {
    await settingsStore.update({ serverUrl: serverAddr.value.trim() })
    await auth.resetPassword(resetEmail.value.trim(), resetCode.value.trim(), resetPwd.value)
    demo.toast(t('auth.resetSuccess'))
    email.value = resetEmail.value.trim()
    pwd.value = ''
    tab.value = 'login'
  } catch (err) {
    if (err instanceof ApiError && err.status === 400) demo.toast(t('auth.codeInvalid'))
    else if (err instanceof ApiError && err.status === 0)
      demo.toast(t('auth.serverUnreachable', { server: serverAddr.value.trim() }))
    else
      demo.toast(
        t('auth.resetFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  } finally {
    resetting.value = false
  }
}
/**
 * 提交初始化创建首个管理员：本地校验令牌、邮箱、密码、姓名后调真实接口，
 * 成功直接登录进主界面；失败按状态码提示：403 令牌不正确、
 * 409 已初始化（切回登录表单）。
 */
async function doSetup(): Promise<void> {
  if (!setupToken.value.trim()) return demo.toast(t('auth.enterSetupToken'))
  if (!validEmail(setupEmail.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (setupPwd.value.length < 8) return demo.toast(t('auth.passwordMin'))
  if (!setupName.value.trim()) return demo.toast(t('auth.enterName'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  if (setupCreating.value) return
  setupCreating.value = true
  try {
    await settingsStore.update({ serverUrl: serverAddr.value.trim() })
    // persisted：refresh 令牌是否已交主进程加密保管，未保管成功要明确提示
    const persisted = await auth.setupAdmin(
      setupToken.value.trim(),
      setupEmail.value.trim(),
      setupPwd.value,
      setupName.value.trim(),
      t('auth.deviceName'),
    )
    if (!persisted) demo.toast(t('auth.sessionNotPersisted'))
    enter()
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) demo.toast(t('auth.setupTokenInvalid'))
    else if (err instanceof ApiError && err.status === 409) {
      demo.toast(t('auth.setupAlreadyDone'))
      tab.value = 'login'
    } else if (err instanceof ApiError && err.status === 0)
      demo.toast(t('auth.serverUnreachable', { server: serverAddr.value.trim() }))
    else
      demo.toast(
        t('auth.setupFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  } finally {
    setupCreating.value = false
  }
}
</script>

<template>
  <div class="login">
    <!-- 左侧品牌区：SW 标志、产品名、标语与卖点 -->
    <div class="brandPanel">
      <div class="brandRow">
        <div class="swMark">SW</div>
        <div class="brandText">
          <h1>{{ t('app.name') }}</h1>
          <div class="en">SAVAWORK</div>
        </div>
      </div>
      <p class="slogan2">{{ t('app.slogan') }}<br>{{ t('auth.brandTagline') }}</p>
      <div class="brandFeat">
        <span><i />{{ t('auth.featPrivate') }}</span>
        <span><i />{{ t('auth.featKnowledge') }}</span>
        <span><i />{{ t('auth.featPermission') }}</span>
      </div>
    </div>
    <!-- 右侧表单区：登录/重置/注册三态切换 -->
    <div class="card">
      <div class="logo">{{ tab === 'setup' ? t('auth.setupTitle') : t('auth.welcome') }}</div>
      <!-- 副标题：初始化时为初始化说明；公开设置带企业名称时带上企业名，
           未配置企业名称则用通用副标题，不留空位、不破坏布局 -->
      <div class="sub">
        {{
          tab === 'setup'
            ? t('auth.setupSubtitle')
            : companyName
              ? t('auth.subtitleWithCompany', { company: companyName })
              : t('auth.subtitle')
        }}
      </div>
      <!-- 初始化表单：仅未初始化时显示，填一次性令牌创建首个管理员 -->
      <form v-if="tab === 'setup'" @submit.prevent="doSetup">
        <label>{{ t('auth.server') }}</label><input v-model="serverAddr">
        <label>{{ t('auth.setupTokenLabel') }}</label>
        <input v-model="setupToken" :placeholder="t('auth.setupTokenPlaceholder')">
        <label>{{ t('auth.email') }}</label><input v-model="setupEmail" type="email">
        <label>{{ t('auth.nameLabel') }}</label>
        <input v-model="setupName" :placeholder="t('auth.namePlaceholder')">
        <label>{{ t('auth.setPassword') }}</label>
        <input v-model="setupPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <button class="primary submit" type="submit" :disabled="setupCreating">
          {{ setupCreating ? t('auth.setupCreating') : t('auth.setupSubmit') }}
        </button>
        <p class="hint">
          <a href="#" @click.prevent="tab = 'login'">{{ t('auth.backToLogin') }}</a>
        </p>
      </form>
      <!-- 登录表单：邮箱、密码与企业服务端地址 -->
      <form v-else-if="tab === 'login'" @submit.prevent="doLogin">
        <label>{{ t('auth.email') }}</label><input v-model="email" type="email">
        <label>{{ t('auth.password') }}</label><input v-model="pwd" type="password">
        <label>{{ t('auth.server') }}</label><input v-model="serverAddr">
        <p class="muted" style="font-size: 12px; margin: 6px 0 0">
          {{ t('auth.serverHint') }}
        </p>
        <button class="primary submit" type="submit" :disabled="loggingIn">
          {{ loggingIn ? t('auth.loggingIn') : t('auth.login') }}
        </button>
        <p class="hint">
          {{ t('auth.realAccountHint') }}<br>
          <!-- 开放自注册才显示「前往注册」入口；已关闭则换成联系管理员提示，
               不留点了才被服务端拒绝的入口。忘记密码入口两种情况都保留 -->
          <template v-if="allowSelfRegister">
            {{ t('auth.noAccount')
            }}<a href="#" @click.prevent="tab = 'reg'">{{ t('auth.toRegister') }}</a>
          </template>
          <template v-else>{{ t('auth.selfRegisterClosedHint') }}</template>
          ·
          <a href="#" @click.prevent="tab = 'reset'">{{ t('auth.forgot') }}</a>
        </p>
      </form>
      <!-- 忘记密码表单：邮箱验证码校验后设置新密码 -->
      <form v-else-if="tab === 'reset'" @submit.prevent="doReset">
        <label>{{ t('auth.email') }}</label>
        <input v-model="resetEmail" type="email" :placeholder="t('auth.emailPlaceholder')">
        <label>{{ t('auth.codeLabel') }}</label>
        <div class="codeRow">
          <input v-model="resetCode" :placeholder="t('auth.codePlaceholder')">
          <button type="button" class="ghostBtn" :disabled="resendIn > 0" @click="sendResetCode">
            {{ resendIn > 0 ? t('auth.codeResendIn', { seconds: resendIn }) : t('auth.sendCode') }}
          </button>
        </div>
        <label>{{ t('auth.newPassword') }}</label>
        <input v-model="resetPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <button class="primary submit" type="submit" :disabled="resetting">
          {{ resetting ? t('auth.resetting') : t('auth.resetAndLogin') }}
        </button>
        <p class="hint">
          {{ t('auth.rememberedPassword') }}
          <a href="#" @click.prevent="tab = 'login'">{{ t('auth.backToLogin') }}</a>
        </p>
      </form>
      <!-- 注册表单：邮箱验证码校验后设置密码，注册即登录 -->
      <form v-else @submit.prevent="doRegister">
        <label>{{ t('auth.email') }}</label>
        <input v-model="regEmail" type="email" :placeholder="t('auth.companyEmailPlaceholder')">
        <label>{{ t('auth.nameLabel') }}</label>
        <input v-model="regName" :placeholder="t('auth.namePlaceholder')">
        <label>{{ t('auth.codeLabel') }}</label>
        <div class="codeRow">
          <input v-model="regCode" :placeholder="t('auth.codePlaceholder')">
          <button type="button" class="ghostBtn" :disabled="resendIn > 0" @click="sendCode">
            {{ resendIn > 0 ? t('auth.codeResendIn', { seconds: resendIn }) : t('auth.sendCode') }}
          </button>
        </div>
        <label>{{ t('auth.setPassword') }}</label>
        <input v-model="regPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <label>{{ t('auth.confirmPassword') }}</label>
        <input
          v-model="regPwd2"
          type="password"
          :placeholder="t('auth.confirmPasswordPlaceholder')"
        >
        <button class="primary submit" type="submit" :disabled="registering">
          {{ registering ? t('auth.registering') : t('auth.registerAndLogin') }}
        </button>
        <p class="hint">{{ t('auth.registerHint') }}</p>
        <p class="hint">
          {{ t('auth.haveAccount') }}
          <a href="#" @click.prevent="tab = 'login'">{{ t('auth.backToLogin') }}</a>
        </p>
      </form>
    </div>
  </div>
</template>

<style scoped lang="scss">
/* 左右分栏铺满窗口，无外层灰背景（与原型一致） */
.login {
  flex: 1;
  display: flex;
  background: #fff;
  min-height: 0;
}
.brandPanel {
  flex: 1.25;
  position: relative;
  padding: 64px 72px;
  color: #fff;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  justify-content: center;
  background: linear-gradient(150deg, #431407 0%, #9a3412 45%, #ea580c 100%);
  &::before {
    content: '';
    position: absolute;
    inset: 0;
    background-image:
      linear-gradient(#ffffff14 1px, transparent 1px),
      linear-gradient(90deg, #ffffff14 1px, transparent 1px);
    background-size: 36px 36px;
    mask-image: radial-gradient(600px 500px at 30% 20%, #000 30%, transparent 75%);
  }
  &::after {
    content: '';
    position: absolute;
    width: 420px;
    height: 420px;
    border-radius: 50%;
    right: -140px;
    bottom: -160px;
    background: radial-gradient(circle, #fdba7466, transparent 65%);
  }
  > * {
    position: relative;
    z-index: 1;
  }
  .brandRow {
    display: flex;
    align-items: stretch;
    gap: 18px;
    height: 76px;
  }
  .swMark {
    width: 76px;
    height: 76px;
    flex: none;
    border-radius: 18px;
    background: #ffffff1f;
    border: 1px solid #ffffff40;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 26px;
    font-weight: 900;
    letter-spacing: 1px;
    backdrop-filter: blur(6px);
  }
  .brandText {
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    padding: 2px 0;
    h1 {
      margin: 0;
      font-size: 38px;
      line-height: 1;
      letter-spacing: 1px;
    }
    .en {
      font-size: 15px;
      line-height: 1;
      letter-spacing: 4px;
      opacity: 0.85;
    }
  }
  .slogan2 {
    margin: 36px 0 44px;
    font-size: 20px;
    line-height: 1.7;
    opacity: 0.95;
  }
  .brandFeat {
    display: flex;
    flex-direction: column;
    gap: 20px;
    font-size: 15px;
    span {
      display: flex;
      gap: 10px;
      align-items: center;
      opacity: 0.95;
    }
    i {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #fdba74;
      box-shadow: 0 0 12px #fdba74;
      flex: none;
    }
  }
}
.card {
  flex: none;
  width: 480px;
  background: #fff;
  padding: 56px 64px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  overflow: auto;
  .logo {
    font-size: 24px;
    font-weight: 800;
    color: var(--sw-text-strong);
  }
  .sub {
    color: var(--sw-muted);
    margin: 8px 0 24px;
    // 企业名称可能较长：允许任意位置断行，不撑破表单卡片
    line-height: 1.5;
    overflow-wrap: anywhere;
  }
  label {
    display: block;
    font-size: 13px;
    color: var(--sw-muted);
    margin: 14px 0 6px;
  }
  input {
    width: 100%;
    height: 44px;
    padding: 11px 14px;
    border: 1px solid #9ca3af;
    border-radius: 10px;
  }
  .submit {
    width: 100%;
    margin-top: 22px;
    height: 46px;
    font-size: 15px;
    font-weight: 700;
    background: var(--sw-accent);
    border: 0;
    color: #fff;
    justify-content: center;
    &:hover {
      background: var(--sw-accent-hover);
    }
  }
  .codeRow {
    display: flex;
    gap: 8px;
    align-items: stretch;
    input {
      flex: 1;
    }
    button {
      white-space: nowrap;
      height: 44px;
    }
  }
  .hint {
    font-size: 12px;
    text-align: center;
    margin-top: 12px;
    color: var(--sw-muted);
    line-height: 1.7;
    a {
      color: var(--sw-accent);
      text-decoration: none;
    }
  }
}
</style>

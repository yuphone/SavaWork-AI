<script setup lang="ts">
/**
 * 登录页：左右分栏铺满窗口，左侧品牌区、右侧表单区。
 *
 * 表单区三态切换：登录走真实接口（POST /auth/login，带来源端标记），
 * 注册 / 忘记密码依赖邮箱验证码，邮件服务未接通前明确提示未开通、不假装成功；
 * 企业服务端地址与通用设置共用同一配置，登录时保存、进页面时回填。
 * 登录成功后跳回首页；管理员登录且有待审批申请时，延时弹托盘提示。
 * 界面文案全部经 vue-i18n 取词（auth.* 片段，品牌名/标语走 app.*），切换语言即时生效。
 */
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useAuthStore } from './store'
import { useSettingsStore } from '@/features/settings/store'
import { useDemoStore } from '@/lib/demo/store'
import { ApiError } from '@/lib/api/client'
import { DEFAULT_SETTINGS } from '@shared/settings'

/** 国际化取词函数：模板与脚本里的界面文案、校验与 toast 提示都经它按当前语言取词。 */
const { t } = useI18n()
/** 路由实例，登录成功后跳回首页。 */
const router = useRouter()
/** 登录态 store：写入当前用户并判断是否为管理员。 */
const auth = useAuthStore()
/** 演示 store：toast 反馈与待审批申请数（管理员登录提示用）。 */
const demo = useDemoStore()
/** 设置 store：企业服务端地址的读取与保存，与通用设置共用同一配置。 */
const settingsStore = useSettingsStore()
/** 企业服务端地址输入值；先给演示默认值，挂载后以已保存的设置为准回填。 */
const serverAddr = ref(DEFAULT_SETTINGS.serverUrl)
// 进页面先加载已保存设置，把服务端地址回填到输入框，避免每次登录都要重填；
// 未保存过时设置默认值为开发联调地址（shared/settings 唯一配置处）。
onMounted(async () => {
  await settingsStore.load()
  if (settingsStore.settings) serverAddr.value = settingsStore.settings.serverUrl
})
/** 右侧表单当前形态：login 登录、reg 注册、reset 忘记密码重置，三者互斥切换。 */
const tab = ref<'login' | 'reg' | 'reset'>('login')
/** 登录邮箱输入值，不预填演示账号，须用真实企业账号登录。 */
const email = ref('')
/** 登录密码输入值，提交时发给企业服务端校验，不落盘。 */
const pwd = ref('')
/** 登录请求进行中标记：禁用提交按钮并显示登录中文案，防重复提交。 */
const loggingIn = ref(false)
/** 注册邮箱输入值。 */
const regEmail = ref('')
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
  void router.push('/')
  if (auth.isAdmin && demo.pendingCount) {
    setTimeout(() => demo.toast(t('auth.pendingTray', { count: demo.pendingCount })), 600)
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
 * 注册发送验证码：邮箱验证码邮件服务未接通，明确提示未开通，
 * 不本地生成假验证码、不假装已发送。邮件接通后在此调 /auth/verification-codes。
 */
function sendCode(): void {
  demo.toast(t('auth.registerUnavailable'))
}
/** 提交注册：同上，邮件未接通前不走假注册流程，提示联系管理员建号。 */
function doRegister(): void {
  demo.toast(t('auth.registerUnavailable'))
}
/** 重置发送验证码：邮件未接通，明确提示未开通。 */
function sendResetCode(): void {
  demo.toast(t('auth.resetUnavailable'))
}
/** 提交重置：邮件未接通，不走假重置流程，提示联系管理员。 */
function doReset(): void {
  demo.toast(t('auth.resetUnavailable'))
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
      <div class="logo">{{ t('auth.welcome') }}</div>
      <div class="sub">{{ t('auth.subtitle') }}</div>
      <!-- 登录表单：邮箱、密码与企业服务端地址 -->
      <form v-if="tab === 'login'" @submit.prevent="doLogin">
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
          {{ t('auth.noAccount')
          }}<a href="#" @click.prevent="tab = 'reg'">{{ t('auth.toRegister') }}</a>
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
          <button type="button" @click="sendResetCode">{{ t('auth.sendCode') }}</button>
        </div>
        <label>{{ t('auth.newPassword') }}</label>
        <input v-model="resetPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <button class="primary submit" type="submit">{{ t('auth.resetAndLogin') }}</button>
        <p class="hint">
          {{ t('auth.rememberedPassword') }}
          <a href="#" @click.prevent="tab = 'login'">{{ t('auth.backToLogin') }}</a>
        </p>
      </form>
      <!-- 注册表单：邮箱验证码校验后设置密码，注册即登录 -->
      <form v-else @submit.prevent="doRegister">
        <label>{{ t('auth.email') }}</label>
        <input v-model="regEmail" type="email" :placeholder="t('auth.companyEmailPlaceholder')">
        <label>{{ t('auth.codeLabel') }}</label>
        <div class="codeRow">
          <input v-model="regCode" :placeholder="t('auth.codePlaceholder')">
          <button type="button" @click="sendCode">{{ t('auth.sendCode') }}</button>
        </div>
        <label>{{ t('auth.setPassword') }}</label>
        <input v-model="regPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <label>{{ t('auth.confirmPassword') }}</label>
        <input
          v-model="regPwd2"
          type="password"
          :placeholder="t('auth.confirmPasswordPlaceholder')"
        >
        <button class="primary submit" type="submit">{{ t('auth.registerAndLogin') }}</button>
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

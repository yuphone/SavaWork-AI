<script setup lang="ts">
/**
 * 登录页：左右分栏铺满窗口，左侧品牌区、右侧表单区。
 *
 * 表单区三态切换：登录 / 注册 / 忘记密码重置，均走演示逻辑（不连服务端校验）；
 * 企业服务端地址与通用设置共用同一配置，登录时保存、进页面时回填。
 * 登录成功后跳回首页；管理员登录且有待审批申请时，延时弹托盘提示。
 * 界面文案全部经 vue-i18n 取词（auth.* 片段，品牌名/标语走 app.*），切换语言即时生效。
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useAuthStore } from './store'
import { useSettingsStore } from '@/features/settings/store'
import { useDemoStore } from '@/lib/demo/store'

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
const serverAddr = ref('https://ai.company.local')
// 进页面先加载已保存设置，把服务端地址回填到输入框，避免每次登录都要重填。
onMounted(async () => {
  await settingsStore.load()
  if (settingsStore.settings) serverAddr.value = settingsStore.settings.serverUrl
})
/** 右侧表单当前形态：login 登录、reg 注册、reset 忘记密码重置，三者互斥切换。 */
const tab = ref<'login' | 'reg' | 'reset'>('login')
/** 登录邮箱输入值，预填普通员工演示账号方便评审直接登录。 */
const email = ref('zhangwei@company.com')
/** 登录密码输入值，预填演示密码；演示登录不校验密码，任意输入均可。 */
const pwd = ref('12345678')
/** 注册邮箱输入值。 */
const regEmail = ref('')
/** 注册时用户填写的邮箱验证码，与 demoCode 比对。 */
const regCode = ref('')
/** 注册时设置的新密码，至少 8 位。 */
const regPwd = ref('')
/** 注册时再次输入的确认密码，须与 regPwd 一致。 */
const regPwd2 = ref('')
/** 忘记密码重置的邮箱输入值。 */
const resetEmail = ref('')
/** 重置时用户填写的邮箱验证码，与 resetCodeVal 比对。 */
const resetCode = ref('')
/** 重置时设置的新密码，至少 8 位。 */
const resetPwd = ref('')
/** 注册验证码重发倒计时剩余秒数；为 0 表示可发送，大于 0 时按钮置灰并显示倒计时文案。 */
const codeCountdown = ref(0)
/** 注册表单「发送验证码」按钮文案：倒计时中显示剩余秒数，否则显示发送文案；随语言切换即时重算。 */
const codeBtnText = computed(() =>
  codeCountdown.value > 0
    ? t('auth.codeResendIn', { seconds: codeCountdown.value })
    : t('auth.sendCode'),
)
/** 本次注册已发送的演示验证码（本地生成并经 toast 明示）；为空表示尚未发送，注册时先拦。 */
let demoCode = ''
/** 本次重置已发送的演示验证码（本地生成并经 toast 明示）；为空表示尚未发送。 */
let resetCodeVal = ''
/**
 * 邮箱格式的粗校验（本地正则，只拦明显写错的地址，不保证邮箱真实存在）。
 * @param e 待校验的邮箱字符串。
 * @returns 形如 名字@域名.后缀 为 true。
 */
const validEmail = (e: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e)

/**
 * 登录成功后的统一入口：写入登录态并跳首页；管理员且有待审批申请时延时弹托盘提示。
 * 登录、注册、重置三条路径校验通过后都汇到这里。
 * @param e 登录邮箱（已去首尾空格），决定演示身份是员工还是管理员。
 */
function enter(e: string): void {
  auth.mockLogin(e)
  void router.push('/')
  if (auth.isAdmin && demo.pendingCount) {
    setTimeout(() => demo.toast(t('auth.pendingTray', { count: demo.pendingCount })), 600)
  }
}
/** 提交登录：依次校验邮箱、密码、服务端地址非空，保存服务端地址后进入应用。 */
async function doLogin(): Promise<void> {
  if (!validEmail(email.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (!pwd.value) return demo.toast(t('auth.enterPassword'))
  if (!serverAddr.value.trim()) return demo.toast(t('auth.enterServer'))
  // 服务端地址与通用设置共用同一配置，登录时保存
  await settingsStore.update({ serverUrl: serverAddr.value.trim() })
  enter(email.value.trim())
}
/**
 * 注册表单发送邮箱验证码（演示）：本地生成 6 位码并经 toast 明示，
 * 同时按钮进入 60 秒倒计时防重复发送，倒计时结束恢复可点。
 */
function sendCode(): void {
  if (!validEmail(regEmail.value.trim())) return demo.toast(t('auth.enterValidEmailFirst'))
  demoCode = String(Math.floor(100000 + Math.random() * 900000))
  demo.toast(t('auth.codeSentTo', { email: regEmail.value.trim(), code: demoCode }))
  codeCountdown.value = 60
  /** 倒计时定时器句柄，每秒递减剩余秒数，归零时清除并恢复按钮可点。 */
  const timer = setInterval(() => {
    codeCountdown.value--
    if (codeCountdown.value <= 0) clearInterval(timer)
  }, 1000)
}
/** 提交注册：依次校验邮箱、验证码已发送且填对、密码长度与两次一致，通过后直接登录（最基础权限）。 */
function doRegister(): void {
  if (!validEmail(regEmail.value.trim())) return demo.toast(t('auth.invalidEmail'))
  if (!demoCode) return demo.toast(t('auth.sendCodeFirst'))
  if (regCode.value.trim() !== demoCode) return demo.toast(t('auth.codeIncorrectRetry'))
  if (regPwd.value.length < 8) return demo.toast(t('auth.passwordMin'))
  if (regPwd.value !== regPwd2.value) return demo.toast(t('auth.passwordMismatch'))
  demo.toast(t('auth.registerSuccess'))
  enter(regEmail.value.trim())
}
/** 重置表单发送邮箱验证码（演示）：校验邮箱后本地生成 6 位码并经 toast 明示。 */
function sendResetCode(): void {
  if (!validEmail(resetEmail.value.trim())) return demo.toast(t('auth.enterEmail'))
  resetCodeVal = String(Math.floor(100000 + Math.random() * 900000))
  demo.toast(t('auth.codeSentDemo', { code: resetCodeVal }))
}
/** 提交重置：校验验证码填对、新密码至少 8 位，通过后回填登录邮箱并直接登录。 */
function doReset(): void {
  if (!resetCodeVal || resetCode.value.trim() !== resetCodeVal)
    return demo.toast(t('auth.codeIncorrect'))
  if (resetPwd.value.length < 8) return demo.toast(t('auth.newPasswordMin'))
  email.value = resetEmail.value.trim()
  demo.toast(t('auth.passwordResetLoggingIn'))
  enter(email.value)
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
        <button class="primary submit" type="submit">{{ t('auth.login') }}</button>
        <p class="hint">
          {{
            t('auth.demoAccount', {
              employee: 'zhangwei@company.com',
              admin: 'admin@company.com',
            })
          }}<br>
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
          <button type="button" :disabled="codeCountdown > 0" @click="sendCode">
            {{ codeBtnText }}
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

<script setup lang="ts">
/**
 * 首次强制改密页：管理员建号的员工首次登录（mustChangePassword 为真）被
 * 路由守卫拦到这里，改完初始密码才进主界面。复用登录页左右分栏形态与
 * primary/ghostBtn 按钮样式；也可退出登录回登录页，不强留。
 * 改密走 auth.changePassword（PUT /me/password），成功后服务端清标记、
 * 本地登录态同步刷新，再跳首页。
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useAuthStore } from './store'
import { useDemoStore } from '@/lib/demo/store'
import { ApiError } from '@/lib/api/client'

/** 国际化取词函数：标题、字段、校验与 toast 都经它按当前语言取词。 */
const { t } = useI18n()
/** 路由实例：改密成功跳首页，退出登录跳登录页。 */
const router = useRouter()
/** 登录态 store：当前用户与改密、退出动作。 */
const auth = useAuthStore()
/** 演示 store：全局 toast 反馈。 */
const demo = useDemoStore()
/** 初始密码输入值：管理员建号时设定的密码，改密时作当前密码校验。 */
const currentPwd = ref('')
/** 新密码输入值，至少 8 位且不能与初始密码相同。 */
const newPwd = ref('')
/** 确认新密码输入值，须与 newPwd 一致。 */
const newPwd2 = ref('')
/** 改密请求进行中标记：禁用提交按钮防重复提交。 */
const changing = ref(false)

/**
 * 提交改密：本地先校验初始密码非空、新密码长度、两次一致、与初始密码不同，
 * 再调真实改密接口；成功清门禁跳首页。失败按状态码准确提示：
 * 401 初始密码不正确、400 新密码不合法（服务端文案）、网络不可达单独提示。
 */
async function doChange(): Promise<void> {
  if (!currentPwd.value) return demo.toast(t('auth.enterPassword'))
  if (newPwd.value.length < 8) return demo.toast(t('auth.newPasswordMin'))
  if (newPwd.value !== newPwd2.value) return demo.toast(t('auth.passwordMismatch'))
  if (newPwd.value === currentPwd.value) return demo.toast(t('auth.forceSamePassword'))
  if (changing.value) return
  changing.value = true
  try {
    await auth.changePassword(currentPwd.value, newPwd.value)
    demo.toast(t('auth.forceSuccess'))
    await router.push('/')
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) demo.toast(t('auth.forceCurrentWrong'))
    else if (err instanceof ApiError && err.status === 0) demo.toast(t('common.errorNetwork'))
    else
      demo.toast(
        t('auth.forceFailed', { message: err instanceof Error ? err.message : String(err) }),
      )
  } finally {
    changing.value = false
  }
}

/** 退出登录回登录页：不想现在改密可先退出，标记不清、下次登录仍会拦到本页。 */
async function doLogout(): Promise<void> {
  await auth.logout()
  await router.push('/login')
}
</script>

<template>
  <div class="login">
    <!-- 左侧品牌区：与登录页一致的 SW 标志、产品名与标语 -->
    <div class="brandPanel">
      <div class="brandRow">
        <div class="swMark">SW</div>
        <div class="brandText">
          <h1>{{ t('app.name') }}</h1>
          <div class="en">SAVAWORK</div>
        </div>
      </div>
      <p class="slogan2">{{ t('app.slogan') }}<br>{{ t('auth.brandTagline') }}</p>
    </div>
    <!-- 右侧改密表单：初始密码、新密码、确认新密码 -->
    <div class="card">
      <div class="logo">{{ t('auth.forceTitle') }}</div>
      <div class="sub">{{ t('auth.forceSubtitle') }}</div>
      <form @submit.prevent="doChange">
        <label>{{ t('auth.currentPassword') }}</label>
        <input
          v-model="currentPwd"
          type="password"
          :placeholder="t('auth.currentPasswordPlaceholder')"
        >
        <label>{{ t('auth.newPassword') }}</label>
        <input v-model="newPwd" type="password" :placeholder="t('auth.passwordMinPlaceholder')">
        <label>{{ t('auth.confirmPassword') }}</label>
        <input
          v-model="newPwd2"
          type="password"
          :placeholder="t('auth.confirmPasswordPlaceholder')"
        >
        <button class="primary submit" type="submit" :disabled="changing">
          {{ changing ? t('auth.forceChanging') : t('auth.forceSubmit') }}
        </button>
        <p class="hint">
          <a href="#" @click.prevent="doLogout">{{ t('common.logout') }}</a>
        </p>
      </form>
    </div>
  </div>
</template>

<style scoped lang="scss">
/* 左右分栏铺满窗口，与登录页同一形态 */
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
    margin: 36px 0 0;
    font-size: 20px;
    line-height: 1.7;
    opacity: 0.95;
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
    line-height: 1.7;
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
  .hint {
    font-size: 12px;
    text-align: center;
    margin-top: 12px;
    color: var(--sw-muted);
    a {
      color: var(--sw-accent);
      text-decoration: none;
    }
  }
}
</style>

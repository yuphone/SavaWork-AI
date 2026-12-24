/**
 * 登录态 store：保存当前登录用户，并提供演示登录与退出登录。
 *
 * 当前为演示实现：不校验密码，靠邮箱识别身份——zhangwei 为普通员工、
 * admin 为管理员，评审时靠换演示账号登录切换身份，界面不放身份切换控件。
 * 正式版接入服务端后，这里应改为保存服务端返回的用户信息与登录态，
 * 对外暴露的 user / isAdmin / mockLogin / logout 接口尽量保持不变。
 * 本文件无 toast 等提示文案，仅演示显示名需按语言取词，经 i18n.global.t 完成；
 * i18n/index 只 import 语言包片段、不 import 本 store，无循环引用。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { i18n } from '@/i18n'
import type { User } from '@/lib/api/types'

/** 登录态：演示账号 zhangwei 普通员工 / admin 管理员，密码任意；界面不放身份切换控件 */
export const useAuthStore = defineStore('auth', () => {
  /** 当前登录用户；为 null 表示未登录（应用启动、退出登录后均为此状态），路由守卫据此决定是否跳登录页。 */
  const user = ref<User | null>(null)
  /** 当前用户是否为管理员；企业资料库、管理入口等管理员专属界面据此显隐，未登录时为 false。 */
  const isAdmin = computed(() => user.value?.role === 'admin')
  /**
   * 演示登录：按邮箱拼装一个用户写入登录态，不做任何密码校验。
   * 邮箱含 admin / boss / chairman（不分大小写）视为管理员，其余为普通员工；
   * 显示名：管理员与 zhangwei 两个演示账号按当前语言取词（auth.demoAdminName /
   * auth.demoEmployeeName，登录时写入，之后切换语言不回改），其他邮箱取 @ 前缀。
   * @param email 登录页提交的邮箱（已去首尾空格）。
   */
  function mockLogin(email: string): void {
    /** 是否命中管理员邮箱规则，决定下面拼装的用户 id、显示名与角色。 */
    const admin = /admin|boss|chairman/i.test(email)
    user.value = {
      id: admin ? 'u-admin' : 'u1',
      email,
      // 演示显示名经 i18n.global.t 按当前语言取词（store 非组件，不能用 useI18n）
      name: admin
        ? i18n.global.t('auth.demoAdminName')
        : email.startsWith('zhangwei@')
          ? i18n.global.t('auth.demoEmployeeName')
          : (email.split('@')[0] ?? email),
      role: admin ? 'admin' : 'employee',
    }
  }
  /** 退出登录：清空登录态，之后由调用方负责跳回登录页。 */
  function logout(): void {
    user.value = null
  }
  return { user, isAdmin, mockLogin, logout }
})

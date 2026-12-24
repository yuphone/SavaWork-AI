/**
 * 英文语言包：分组与键名与 zh-CN.ts 严格一一对应，
 * 新增词条时两边同步添加，缺失的词条会回退显示简体中文。
 * 取词方式如 t('nav.settings')。
 */
export default {
  // 应用品牌：名称与标语
  app: { name: 'SavaWork', slogan: 'Always responsive' },
  // 左侧主菜单导航项
  nav: {
    newChat: 'New task / Chat',
    plugins: 'Plugins / Connectors / Skills',
    automation: 'Scheduled automation',
    applications: 'My applications',
    admin: 'Admin',
    settings: 'Settings',
  },
  // 聊天页：标题、会话分组、输入框工具行与权限档位
  chat: {
    title: 'SavaWork • Ask anything',
    taskTitle: 'SavaWork • Everything answered',
    groupChat: 'Chats',
    groupTask: 'Tasks',
    placeholder: 'Ask anything',
    workspace: 'Workspace',
    permission: 'Permission',
    deepThink: 'Deep think',
    upload: 'Upload',
    smartSearch: 'Smart search',
    send: 'Send',
    permReadonly: 'Read only',
    permDefault: 'Default',
    permFull: 'Full access',
  },
  // 登录页：表单字段与辅助入口
  auth: {
    login: 'Log in',
    email: 'Email',
    password: 'Password',
    server: 'Enterprise server',
    toRegister: 'Register',
    forgot: 'Forgot password',
  },
  // 通用文案：跨页面复用的占位提示与账号操作
  common: { comingSoon: 'Placeholder, under construction', logout: 'Log out' },
}

/**
 * 简体中文语言包：界面文案按功能分组，键名与 en-US.ts 一一对应，
 * 新增词条时两边同步添加。取词方式如 t('nav.settings')。
 * 本包同时是兜底语言：其他语言包缺词条时回退到这里的文案。
 */
export default {
  // 应用品牌：名称与标语
  app: { name: '随应AI', slogan: '随叫随应，事事有回应' },
  // 左侧主菜单导航项
  nav: {
    newChat: '新建任务 / 聊天',
    plugins: '插件 / 连接器 / 技能',
    automation: '自动化定时任务',
    applications: '我的申请',
    admin: '管理',
    settings: '设置',
  },
  // 聊天页：标题、会话分组、输入框工具行与权限档位
  chat: {
    title: '随应AI • 随问随答',
    taskTitle: '随应AI • 事事有回应',
    groupChat: '聊天',
    groupTask: '任务',
    placeholder: '有问题，尽管问',
    workspace: '工作区',
    permission: '权限',
    deepThink: '深度思考',
    upload: '上传文件',
    smartSearch: '智能搜索',
    send: '发送',
    permReadonly: '只读权限',
    permDefault: '默认权限',
    permFull: '完全访问',
  },
  // 登录页：表单字段与辅助入口
  auth: {
    login: '登录',
    email: '邮箱',
    password: '密码',
    server: '企业服务端地址',
    toRegister: '前往注册',
    forgot: '忘记密码',
  },
  // 通用文案：跨页面复用的占位提示与账号操作
  common: { comingSoon: '骨架占位，功能开发中', logout: '退出登录' },
}

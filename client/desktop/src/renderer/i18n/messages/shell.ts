/**
 * 语言包片段（第 1 组：外壳与通用组件）。
 *
 * 覆盖范围：App.vue（标题栏、状态栏）、MainLayout.vue（品牌区与
 * 主菜单导航）、Pager.vue（分页器）、UpdatePrompt.vue（新版本
 * 提醒弹框）、ConfirmDialog.vue（应用内确认弹窗，标题与按钮
 * 缺省文案走 common）。AppIcon / CapSwitch / Modal 三个组件自身没有写死
 * 的用户可见文案（图标无文字、开关 label 与弹框 title 均由调用方
 * 传入），故不在本片段内出现，调用方各自抽取。
 *
 * 本文件只导出片段，由父级统一合并进 i18n 实例；zh-CN 与 en-US
 * 的键名严格一一对应，带 {xxx} 的为具名插值占位。
 * common 命名空间为多组共用、合并时后者覆盖前者，这里只放
 * 标准译法的最通用词条，避免与其他组冲突。
 */
export default {
  'zh-CN': {
    // 外壳文案：品牌、标题栏、状态栏、主菜单、分页器与更新弹框
    shell: {
      // 品牌区：展开态品牌名、收起态单字、标题栏完整品牌名与标语
      brand: '随应AI',
      brandShort: '随',
      brandFull: '随应AI SavaWork',
      // 左栏品牌下副标：英文产品名（右侧顶栏已有“随应AI • 事事有回应”）
      slogan: 'SavaWork',
      // 标题栏：侧栏开关与 Windows/Linux 自绘窗口按钮（关闭走 common.close）
      toggleSidebar: '收起/展开左侧菜单',
      minimize: '最小化',
      maximizeRestore: '最大化/还原',
      // 底部状态栏：连接状态、工作区路径、当前模型与快捷键提示
      statusConnected: '● 已连接公司服务器',
      statusWorkspace: '工作区：{path}（本地文件夹）',
      statusModel: '模型：{model}',
      statusShortcuts: '快捷键：⌘N 新建任务 · ⌘K 搜索会话',
      // 左侧主菜单导航项
      navNewChat: '新建任务 / 聊天',
      navPlugins: '插件 / 连接器 / 技能',
      navAutomation: '定时任务',
      navApplications: '我的申请',
      navNotifications: '通知',
      navAdmin: '管理',
      navSettings: '设置',
      // 当前用户行：姓名（演示数据）与角色拼装，角色文案随语言切换
      roleAdmin: '管理员',
      roleEmployee: '普通员工',
      userWithRole: '{name}（{role}）',
      // 分页器：总条数、默认单位、每页条数选项、页码与翻页按钮
      pagerTotal: '共 {total} {unit} · 每页',
      pagerUnitDefault: '条',
      pagerPerOption: '{n} 条',
      pagerPageInfo: '第 {page} / {pages} 页',
      pagerPrev: '上一页',
      pagerNext: '下一页',
      // 新版本提醒弹框：标题、更新说明、签名说明与三个操作按钮
      updateTitle: '发现新版本 v{version}',
      updateNotes: '更新说明：{notes}',
      updateNotesFallback: '修复已知问题，提升流式回答稳定性。',
      updateSignedNote: '更新包已通过签名校验；升级后保留企业服务端地址，依然连接企业内网。',
      updateNow: '立即更新',
      updateDownloading: '正在下载更新… {percent}%，完成后自动重启升级', 
      updateLater: '稍后再说',
      updateSkip: '跳过此版本',
      // 新版本提醒的 toast 反馈
      toastUpdateDownloading: '开始下载更新，完成后重启升级',
      toastUpdateDownloadFailed: '更新下载失败，请稍后重试或联系管理员手动升级',
      toastUpdateLater: '稍后再说，下次打开应用再提醒',
      toastUpdateSkipped: '已跳过此版本，不再提醒 v{version}',
    },
    // 跨页通用词条：只放标准译法，供各组复用同名 key
    common: {
      confirmTitle: '请确认',
      confirm: '确定',
      cancel: '取消',
      save: '保存',
      delete: '删除',
      edit: '编辑',
      close: '关闭',
      search: '搜索',
      loading: '加载中…',
      logout: '退出登录',
      // 接口错误按状态码提示：网络/登录失效/无权限/不存在/太频繁/服务端错误
      errorNetwork: '连不上企业服务端，请检查地址与网络，或确认服务端已启动',
      errorUnauthorized: '登录已失效，请重新登录',
      errorForbidden: '没有权限执行此操作',
      errorNotFound: '要操作的对象不存在，可能已被删除，请刷新后重试',
      errorTooMany: '操作太频繁，请稍后再试',
      errorServer: '服务端出错，请稍后重试或联系管理员',
      retry: '重新加载',
    },
    // 应用品牌：登录页与管理页发送者名等处复用（与 shell.brand 同值）
    app: { name: '随应AI', slogan: '随叫随应，事事有回应' },
  },
  'en-US': {
    // Shell copy: brand, title bar, status bar, main nav, pager and update prompt
    shell: {
      // Brand area: expanded brand name, collapsed mark, full title-bar name and slogan
      brand: 'SavaWork',
      brandShort: 'S',
      brandFull: 'SavaWork',
      // 左栏品牌下副标：英文产品名（中英文一致）
      slogan: 'SavaWork',
      // Title bar: sidebar toggle and Windows/Linux window buttons (close uses common.close)
      toggleSidebar: 'Collapse/expand sidebar',
      minimize: 'Minimize',
      maximizeRestore: 'Maximize/Restore',
      // Bottom status bar: connection state, workspace path, current model, shortcut hints
      statusConnected: '● Connected to company server',
      statusWorkspace: 'Workspace: {path} (local folder)',
      statusModel: 'Model: {model}',
      statusShortcuts: 'Shortcuts: ⌘N New task · ⌘K Search chats',
      // Left main-menu navigation items
      navNewChat: 'New task / Chat',
      navPlugins: 'Plugins / Connectors / Skills',
      navAutomation: 'Scheduled tasks',
      navApplications: 'My applications',
      navNotifications: 'Notifications',
      navAdmin: 'Admin',
      navSettings: 'Settings',
      // Current-user row: name (demo data) combined with the localized role
      roleAdmin: 'Administrator',
      roleEmployee: 'Employee',
      userWithRole: '{name} ({role})',
      // Pager: total count, default unit, per-page options, page info and prev/next
      pagerTotal: '{total} {unit} total · Per page',
      pagerUnitDefault: 'items',
      pagerPerOption: '{n} items',
      pagerPageInfo: 'Page {page} of {pages}',
      pagerPrev: 'Previous',
      pagerNext: 'Next',
      // Update prompt dialog: title, release notes, signature note and the three actions
      updateTitle: 'New version available: v{version}',
      updateNotes: 'Release notes: {notes}',
      updateNotesFallback: 'Bug fixes and improved streaming response stability.',
      updateSignedNote:
        'The update package has passed signature verification. Your enterprise server address is kept after upgrading, so you stay connected to the company network.',
      updateNow: 'Update now',
      updateDownloading: 'Downloading update… {percent}%. The app will restart to upgrade when done',
      updateLater: 'Remind me later',
      updateSkip: 'Skip this version',
      // Toast feedback for the update prompt actions
      toastUpdateDownloading: 'Downloading update; the app will restart to upgrade when done',
      toastUpdateDownloadFailed:
        'Update download failed. Please try again later or contact your administrator to upgrade manually',
      toastUpdateLater: "OK, we'll remind you next time you open the app",
      toastUpdateSkipped: "Skipped. You won't be reminded about v{version} again",
    },
    // Shared copy across pages: standard translations only, reused by every group
    common: {
      confirmTitle: 'Please confirm',
      confirm: 'Confirm',
      cancel: 'Cancel',
      save: 'Save',
      delete: 'Delete',
      edit: 'Edit',
      close: 'Close',
      search: 'Search',
      loading: 'Loading…',
      logout: 'Log out',
      // API errors by status code: network / session expired / forbidden / not found / throttled / server
      errorNetwork:
        'Cannot reach the enterprise server. Check the address and network, or confirm the server is running',
      errorUnauthorized: 'Your session has expired, please log in again',
      errorForbidden: 'You do not have permission to do this',
      errorNotFound: 'The item no longer exists and may have been deleted. Refresh and try again',
      errorTooMany: 'Too many requests, please try again later',
      errorServer: 'Server error, please try again later or contact an admin',
      retry: 'Reload',
    },
    // App brand: reused by login page and admin sender labels (same as shell.brand)
    app: { name: 'SavaWork', slogan: 'Always there when you call, every request answered' },
  },
}

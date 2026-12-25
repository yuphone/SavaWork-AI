/**
 * 登录与账号相关文案片段：登录页品牌区、登录/注册/忘记密码三态表单，
 * 以及校验与 toast 提示。由 i18n/index.ts 统一合并进中英文语言包，
 * 本文件只导出片段，不直接创建 i18n 实例。
 * 品牌名与标语复用语言包已有的 app.name / app.slogan，这里不重复定义。
 */
export default {
  // 简体中文：与原界面文案逐字一致
  'zh-CN': {
    auth: {
      // 左侧品牌区：定位语与三条卖点（品牌名、标语走 app.name / app.slogan）
      brandTagline: '面向中小企业的多 Agent 办公智能助手',
      featPrivate: '企业私有化部署，数据不出企业',
      featKnowledge: '内部知识问答，回答带出处',
      featPermission: '权限精细管控，全程审计',
      // 右侧表单区标题
      welcome: '欢迎回来',
      subtitle: '登录您的企业工作台',
      // 公开设置带企业名称时的副标题（{company} 为企业名称）
      subtitleWithCompany: '登录 {company} 的企业工作台',
      // 表单字段标签
      email: '邮箱',
      password: '密码',
      server: '企业服务端地址',
      serverHint: '管理员可预置，员工也可本地修改；一期只连一家企业，换企业改地址重新登录。',
      codeLabel: '邮箱验证码',
      newPassword: '新密码',
      setPassword: '设置密码',
      confirmPassword: '确认密码',
      // 输入框占位符
      emailPlaceholder: '请输入注册邮箱',
      // 注意：@ 在 vue-i18n 消息语法里是链接引用符，必须写成 {'@'} 字面量转义，否则渲染抛错整页空白
      companyEmailPlaceholder: "请输入公司邮箱，如 name{'@'}company.com",
      codePlaceholder: '6 位验证码',
      passwordMinPlaceholder: '至少 8 位',
      confirmPasswordPlaceholder: '再输入一次密码',
      // 按钮与辅助入口链接
      login: '登录',
      sendCode: '发送验证码',
      codeResendIn: '{seconds} 秒后重发',
      resetAndLogin: '重置密码并登录',
      registerAndLogin: '注册并登录',
      toRegister: '前往注册',
      forgot: '忘记密码',
      backToLogin: '返回登录',
      // 表单下方提示句（链接前的引导语，英文版带尾随空格与链接隔开）
      realAccountHint: '使用管理员分配或已注册的企业账号登录',
      noAccount: '还没有账号？',
      // 管理员关闭自注册时替代「前往注册」入口的提示
      selfRegisterClosedHint: '自注册已关闭，请联系管理员创建账号',
      rememberedPassword: '想起密码了？',
      haveAccount: '已有账号？',
      registerHint: '注册后只有最基础权限，更多资料权限需向管理员申请。',
      // 登录设备名：上报服务端记入登录设备列表
      deviceName: '桌面客户端',
      // 校验与操作反馈 toast
      pendingTray: '🔔 托盘提示：您有 {count} 条权限申请待审批',
      invalidEmail: '请输入正确的邮箱地址',
      enterPassword: '请输入密码',
      enterServer: '请输入企业服务端地址',
      enterValidEmailFirst: '请先输入正确的邮箱地址',
      codeSentTo: '验证码已发送到 {email}（原型演示，验证码是 {code}）',
      sendCodeFirst: '请先点击发送验证码',
      codeIncorrectRetry: '验证码不正确，请重新输入',
      passwordMin: '密码至少 8 位',
      passwordMismatch: '两次输入的密码不一致',
      registerSuccess: '注册成功，已为您登录（最基础权限）',
      enterEmail: '请输入正确的邮箱',
      codeSentDemo: '验证码已发送（原型演示：{code}）',
      codeIncorrect: '验证码不正确',
      newPasswordMin: '新密码至少 8 位',
      passwordResetLoggingIn: '密码已重置，正在登录',
      // 真实登录反馈：进行中、凭据错误、账号停用、锁定、服务端不可达、会话未持久化
      loggingIn: '登录中…',
      invalidCredentials: '邮箱或密码不正确，请检查后重试',
      accountDisabled: '账号已停用，请联系管理员',
      loginLocked: '登录失败次数过多，已暂时锁定，请稍后再试',
      serverUnreachable: '连不上企业服务端（{server}），请检查地址与网络，或确认服务端已启动',
      loginFailed: '登录失败：{message}',
      sessionNotPersisted: '已登录，但本机加密存储不可用，重启后需重新登录',
      // 注册/验证码/重置真实接口反馈：邮件未接通时如实提示收不到联系管理员，不假装
      nameLabel: '姓名',
      namePlaceholder: '请输入您的姓名',
      enterName: '请输入姓名',
      codeSent: '验证码已发送，请查收邮箱；如收不到，请联系管理员',
      codeSendTooFrequent: '验证码发送太频繁，请稍后再试',
      codeSendFailed: '验证码发送失败：{message}',
      enterCode: '请输入 6 位验证码',
      codeInvalid: '验证码不正确或已过期，请重新获取',
      registerClosed: '管理员已关闭自注册，请联系管理员创建账号',
      emailRegistered: '该邮箱已注册，请直接登录',
      registerFailed: '注册失败：{message}',
      registering: '注册中…',
      resetSuccess: '密码已重置，请用新密码登录',
      resetFailed: '重置失败：{message}',
      resetting: '重置中…',
      // 初始化首个管理员：未初始化时登录页引导创建，已初始化不显示
      setupTitle: '初始化企业服务端',
      setupSubtitle: '系统尚未初始化，请创建第一个管理员账号',
      setupTokenLabel: '初始化令牌',
      setupTokenPlaceholder: '服务端启动日志中打印的一次性令牌',
      enterSetupToken: '请输入初始化令牌',
      setupSubmit: '创建管理员并登录',
      setupCreating: '创建中…',
      setupTokenInvalid: '初始化令牌不正确，请核对服务端启动日志',
      setupAlreadyDone: '系统已初始化，请直接登录',
      setupFailed: '创建管理员失败：{message}',
      // 首次强制改密门禁：管理员建号后首次登录必须改密，改完才进主界面
      forceTitle: '请先修改初始密码',
      forceSubtitle: '管理员为您创建了账号，首次登录必须修改初始密码后才能进入工作台',
      currentPassword: '初始密码',
      currentPasswordPlaceholder: '请输入管理员给的初始密码',
      forceSubmit: '修改密码并进入',
      forceChanging: '修改中…',
      forceSuccess: '密码已修改，欢迎进入工作台',
      forceCurrentWrong: '初始密码不正确，请核对后重试',
      forceSamePassword: '新密码不能与初始密码相同',
      forceFailed: '修改密码失败：{message}',
    },
  },
  // 英文：与中文片段键名严格一一对应
  'en-US': {
    auth: {
      // 左侧品牌区：定位语与三条卖点
      brandTagline: 'A multi-agent office assistant for small and mid-sized businesses',
      featPrivate: 'Self-hosted in your company — data never leaves',
      featKnowledge: 'Internal knowledge Q&A with cited sources',
      featPermission: 'Fine-grained access control, fully audited',
      // 右侧表单区标题
      welcome: 'Welcome back',
      subtitle: 'Log in to your company workspace',
      // Subtitle when public settings carry a company name ({company} is the name)
      subtitleWithCompany: 'Log in to the {company} workspace',
      // 表单字段标签
      email: 'Email',
      password: 'Password',
      server: 'Enterprise server address',
      serverHint:
        'Admins can preset this, and employees can change it locally. Phase one connects to a single company; to switch companies, change the address and log in again.',
      codeLabel: 'Email verification code',
      newPassword: 'New password',
      setPassword: 'Set password',
      confirmPassword: 'Confirm password',
      // 输入框占位符
      emailPlaceholder: 'Enter your registered email',
      // 注意：@ 在 vue-i18n 消息语法里是链接引用符，必须写成 {'@'} 字面量转义，否则渲染抛错整页空白
      companyEmailPlaceholder: "Enter your company email, e.g. name{'@'}company.com",
      codePlaceholder: '6-digit code',
      passwordMinPlaceholder: 'At least 8 characters',
      confirmPasswordPlaceholder: 'Enter the password again',
      // 按钮与辅助入口链接
      login: 'Log in',
      sendCode: 'Send code',
      codeResendIn: 'Resend in {seconds}s',
      resetAndLogin: 'Reset password and log in',
      registerAndLogin: 'Register and log in',
      toRegister: 'Register',
      forgot: 'Forgot password',
      backToLogin: 'Back to log in',
      // 表单下方提示句（链接前的引导语，带尾随空格与链接隔开）
      realAccountHint:
        'Log in with your company account assigned by an admin or already registered',
      noAccount: "Don't have an account? ",
      // Shown instead of the register link when self-registration is closed
      selfRegisterClosedHint: 'Self-registration is closed — ask an admin to create your account',
      rememberedPassword: 'Remembered your password? ',
      haveAccount: 'Already have an account? ',
      registerHint:
        'New accounts get basic access only; ask an admin for access to more materials.',
      // Login device name reported to the server for the device list
      deviceName: 'Desktop client',
      // 校验与操作反馈 toast
      pendingTray: '🔔 Tray alert: you have {count} access requests awaiting approval',
      invalidEmail: 'Please enter a valid email address',
      enterPassword: 'Please enter your password',
      enterServer: 'Please enter the enterprise server address',
      enterValidEmailFirst: 'Please enter a valid email address first',
      codeSentTo: 'Code sent to {email} (demo: the code is {code})',
      sendCodeFirst: 'Please send a verification code first',
      codeIncorrectRetry: 'Incorrect code, please try again',
      passwordMin: 'Password must be at least 8 characters',
      passwordMismatch: 'The two passwords do not match',
      registerSuccess: 'Registered — you are now logged in (basic access)',
      enterEmail: 'Please enter a valid email',
      codeSentDemo: 'Code sent (demo: {code})',
      codeIncorrect: 'Incorrect code',
      newPasswordMin: 'New password must be at least 8 characters',
      passwordResetLoggingIn: 'Password reset — logging you in',
      // Real login feedback: in progress, bad credentials, disabled, locked, unreachable, not persisted
      loggingIn: 'Logging in…',
      invalidCredentials: 'Incorrect email or password, please check and try again',
      accountDisabled: 'This account has been disabled, please contact an admin',
      loginLocked: 'Too many failed attempts — temporarily locked, please try again later',
      serverUnreachable:
        'Cannot reach the enterprise server ({server}). Check the address and network, or confirm the server is running',
      loginFailed: 'Login failed: {message}',
      sessionNotPersisted:
        'Logged in, but secure storage is unavailable on this device — you will need to log in again after restart',
      // Register/code/reset real API feedback; if mail is not connected, say so honestly
      nameLabel: 'Name',
      namePlaceholder: 'Enter your name',
      enterName: 'Please enter your name',
      codeSent:
        'Verification code sent — check your inbox. If it does not arrive, contact an admin',
      codeSendTooFrequent: 'Codes are being sent too frequently, please try again later',
      codeSendFailed: 'Failed to send code: {message}',
      enterCode: 'Please enter the 6-digit code',
      codeInvalid: 'Incorrect or expired code, please request a new one',
      registerClosed:
        'Self-registration is closed by the admin. Ask an admin to create your account',
      emailRegistered: 'This email is already registered, please log in',
      registerFailed: 'Registration failed: {message}',
      registering: 'Registering…',
      resetSuccess: 'Password reset — please log in with the new password',
      resetFailed: 'Reset failed: {message}',
      resetting: 'Resetting…',
      // First-admin setup: shown only when the server is not initialized yet
      setupTitle: 'Initialize the enterprise server',
      setupSubtitle: 'The system is not initialized yet. Create the first admin account',
      setupTokenLabel: 'Setup token',
      setupTokenPlaceholder: 'One-time token printed in the server startup log',
      enterSetupToken: 'Please enter the setup token',
      setupSubmit: 'Create admin and log in',
      setupCreating: 'Creating…',
      setupTokenInvalid: 'Incorrect setup token, please check the server startup log',
      setupAlreadyDone: 'The system is already initialized, please log in',
      setupFailed: 'Failed to create admin: {message}',
      // Forced first-login password change: admin-created accounts must change the initial password first
      forceTitle: 'Change your initial password first',
      forceSubtitle:
        'An admin created this account for you. You must change the initial password before entering the workspace',
      currentPassword: 'Initial password',
      currentPasswordPlaceholder: 'Enter the initial password from your admin',
      forceSubmit: 'Change password and continue',
      forceChanging: 'Changing…',
      forceSuccess: 'Password changed — welcome to your workspace',
      forceCurrentWrong: 'Incorrect initial password, please check and try again',
      forceSamePassword: 'The new password must differ from the initial password',
      forceFailed: 'Failed to change password: {message}',
    },
  },
}

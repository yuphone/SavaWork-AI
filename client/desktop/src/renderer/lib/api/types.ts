/**
 * API 类型占位：正式类型由 OpenAPI 契约生成（契约先行，见 front-arch.md 8.2）。
 * 生成命令预留：openapi-typescript <contract> -o src/renderer/lib/api/schema.d.ts
 * 在契约落地前，本文件手写最小字段集供界面与 mock 先行开发；
 * 字段命名与取值范围按契约预期约定，生成类型到位后以生成结果为准替换。
 */

/** 当前登录用户：登录成功后由服务端返回，决定界面可见范围（如管理入口仅管理员可见）。 */
export interface User {
  /** 用户唯一标识，服务端生成，前端只作引用、不解析其格式。 */
  id: string
  /** 登录邮箱，同时作为账号标识展示（如设置页个人信息）。 */
  email: string
  /** 显示姓名，用于界面称呼与消息归属展示。 */
  name: string
  /** 账号角色：admin 为管理员（可见企业资料库与管理入口），employee 为普通员工。 */
  role: 'admin' | 'employee'
  /** 注册来源端（契约 User.registeredPlatform）：desktop/web/mobile，服务端按请求头记录，可能缺省。 */
  registeredPlatform?: 'desktop' | 'web' | 'mobile'
  /** 头像地址（契约 User.avatarUrl）：未设置时为 null 或缺省，界面显示姓名首字默认头像。 */
  avatarUrl?: string | null
  /**
   * 是否必须先改密码（契约 User.mustChangePassword）：管理员建号首次登录为 true，
   * 前端门禁强制改密后才进主界面；旧服务端未返回时缺省按 false 处理。
   */
  mustChangePassword?: boolean
}

/**
 * 登录会话（契约 AuthSession）：登录成功后服务端返回的双令牌与用户信息。
 * accessToken 只存渲染进程内存；refreshToken 交主进程加密保管，渲染层不落盘。
 */
export interface AuthSession {
  /** 短期访问令牌（30 分钟），请求时放 Authorization 头。 */
  accessToken: string
  /** 刷新令牌（30 天、每次使用轮换），只交主进程加密保存。 */
  refreshToken: string
  /** accessToken 有效期秒数，前端据此提前刷新，避免用到过期令牌。 */
  expiresIn: number
  /** 当前登录用户，决定界面可见范围。 */
  user: User
}

/**
 * 登录设备（契约 Device）：常用设备列表条目，一台设备一条，移除即吊销其令牌。
 * 来源端按登录时的 X-Client-Platform 请求头记录。
 */
export interface Device {
  /** 设备标识，移除设备时以此定位。 */
  id: string
  /** 设备名称，登录时客户端上报，未上报时缺省。 */
  name?: string
  /** 来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: 'desktop' | 'web' | 'mobile'
  /** 最近活跃时间，ISO 8601 带时区，界面格式化后展示。 */
  lastActiveAt: string
  /** 是否为当前请求所在的设备，界面标注「当前设备」且不可移除自己。 */
  current: boolean
}

/** 系统初始化状态（契约 GET /setup/status）：false 表示尚无人可用，须先创建首个管理员。 */
export interface SetupStatus {
  /** 是否已创建第一个管理员。 */
  initialized: boolean
}

/** 发送验证码结果（契约 POST /auth/verification-codes）：前端据此做重发倒计时。 */
export interface VerificationCodeResult {
  /** 验证码有效期秒数（契约 600）。 */
  expiresIn: number
  /** 距下次可重发的秒数（契约 60）。 */
  resendAfter: number
}

/** 左侧列表中的一条会话条目：普通对话与自动化任务共用同一列表形态。 */
export interface Conversation {
  /** 会话唯一标识，打开会话、拉取消息时以此定位。 */
  id: string
  /** 条目类型：chat 为普通对话，task 为任务型会话，决定列表图标与打开方式。 */
  kind: 'chat' | 'task'
  /** 会话标题，列表中展示，通常取首问摘要或任务名。 */
  title: string
  /** 最近更新时间，ISO 8601 字符串；列表按它排序并格式化为今天/昨天/日期展示。 */
  updatedAt: string
}

/** 会话中的一条消息：用户提问与 AI 回答共用，AI 回答可附带出处与评分。 */
export interface ChatMessage {
  /** 消息唯一标识，用于渲染 key、评分提交等定位。 */
  id: string
  /** 发送方：user 为员工本人，assistant 为 AI，决定气泡左右与样式。 */
  role: 'user' | 'assistant'
  /** 消息正文，Markdown 文本；渲染时走转义+消毒管线，不直接当 HTML 注入。 */
  content: string
  /**
   * 回答引用出处（仅 assistant 且命中知识库时有）：逐条标明来源文档，
   * 让员工能核对答案依据；无出处时省略该字段而非给空数组。
   */
  sources?: {
    /** 来源文档标题，展示在回答下方供点击/核对。 */
    title: string
    /** 出处所在页码（PDF 等分页文档才有），无分页概念时省略。 */
    page?: number
  }[]
  /** 员工对该回答的评分；未评分时省略，低分回答会进入管理员复盘清单。 */
  rating?: number
}

/** 模型选择器中的一个可选模型：公司统一配置与员工个人 Key 两种来源并列展示。 */
export interface ModelOption {
  /** 模型唯一标识，发起对话时以此告知服务端用哪个模型。 */
  id: string
  /** 模型显示名，如「公司默认模型」或员工自填的别名。 */
  name: string
  /** 模型归属：company 为管理员统一配置，personal 为员工用个人 Key 添加。 */
  scope: 'company' | 'personal'
}

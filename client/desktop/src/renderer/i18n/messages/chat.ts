/**
 * 语言包片段（第 3 组：聊天与演示数据层提示）。
 *
 * 覆盖范围：聊天页（ChatPage）、输入框（ChatInput）、会话列表
 * （ConversationList）、聊天 store 与演示 store 中界面生成的提示、
 * 状态标签与默认标题，以及 format.ts 的相对日、desktop.ts 的
 * 浏览器预览诊断提示。演示数据本身（演示会话标题、演示消息正文、
 * 演示人名与模型名等）不进语言包，保持中文原样。
 *
 * 本文件只导出片段，由父级统一合并进 i18n 实例；zh-CN 与 en-US
 * 的键名严格一一对应，带 {xxx} 的为具名插值占位。通用词
 * （取消、删除等）走 shell 组定义的 common 命名空间，这里不重复。
 * chat 命名空间中 title / groupChat 等词条与语言包原有词条同名同值，
 * 合并时以本片段为准，保证聊天页用到的词条自包含。
 */
export default {
  // 简体中文：与原界面文案逐字一致
  'zh-CN': {
    // 聊天页与输入框：标题、会话分组、工具行、消息操作与各类提示
    chat: {
      // 顶栏模式标语：聊天模式与任务模式各一句
      title: '随应AI • 随问随答',
      taskTitle: '随应AI • 事事有回应',
      // 顶栏导出/分享按钮及其 toast 反馈
      exportChat: '导出对话',
      shareChat: '分享对话',
      exportedToast: '对话已导出为文档',
      shareCopiedToast: '分享链接已复制，同事打开即可查看这段对话',
      // 头像占位字：未取到用户姓名时的首字、AI 头像单字
      userAvatarFallback: '张',
      aiAvatar: '随',
      // 空会话欢迎区：问候语、说明与四个快捷问题
      welcomeTitle: '你好，我是随应AI',
      welcomeDesc: '可以问公司制度、查内部资料，也可以联网查实时信息。',
      chip1: '公司报销流程是什么？',
      chip2: '我们公司的创始人是谁？',
      chip3: '今天的天气怎么样？',
      chip4: '财务报表在哪里看？',
      // 消息气泡内的特殊入口：无权限申请、模型超时重试/切换
      applyBtn: '一键申请权限',
      retry: '重试',
      switchModel: '切换模型',
      switchedModelToast: '已切换到 {model} 模型',
      // 消息底部操作：修改问题再发、复制、重新生成与评分行
      editQuestion: '✎ 修改问题再发',
      copyAnswer: '复制回答',
      regenerate: '重新生成',
      rateLabel: '给这次回答评分：',
      ratedToast: '已评分 {score} 分，低分回答会被统计改进',
      copiedToast: '回答已复制',
      clipboardDeniedToast: '未授权「剪贴板写入」，请先在本地能力授权中开启',
      noRegenToast: '暂无可重新生成的回答',
      filledBackToast: '已填回输入框，改完再发',
      // 权限申请弹窗：标题、目标、理由标签/占位与提交按钮（取消走 common.cancel）
      applyTitle: '申请查看权限',
      applyTarget: '申请查看{target}',
      applyReasonLabel: '申请理由',
      requiredMark: '* 必填',
      applyReasonPlaceholder: '说明为什么需要查看，管理员将据此审批',
      submitApply: '提交申请',
      applySubmittedToast: '申请已提交，审批结果会通知您',
      applyAdminNotify: '🔔 系统通知（管理员）：{name} 申请查看{target}，待审批 {count} 条',
      // 任务模式状态条：模式名、状态/工作区/权限标签与执行步骤
      taskMode: '任务模式',
      statusLabel: '状态：',
      taskPending: '待开始',
      workspaceLabel: '工作区：',
      permissionLabel: '权限：',
      taskSteps:
        '执行步骤：① 理解目标 → ② 主 Agent 拆解 → ③ 子 Agent 协作 → ④ 交付物生成 → ⑤ 完成汇报（事事有回应）',
      // 会话列表：标题、新建按钮、搜索占位与分组名
      convListTitle: '聊天 / 任务列表',
      newChatBtn: '＋ 新建聊天',
      newTaskBtn: '＋ 新建任务',
      searchPlaceholder: '搜索聊天和任务…',
      groupChat: '聊天',
      groupTask: '任务',
      // 会话列表操作反馈：打开/新建/重命名/删除与删除确认（删除按钮 title 走 common.delete）
      openedChatToast: '已打开聊天：{title}',
      openedTaskToast: '已打开任务：{title}',
      createdChatToast: '已新建聊天',
      createdTaskToast: '已新建任务',
      renamedToast: '已重命名',
      deletedToast: '已删除',
      deleteConfirm: '确定删除「{title}」吗？删除后不可恢复。',
      renameTip: '双击重命名',
      // 输入框占位文案：聊天模式与任务模式各一句；placeholder 为语言包原有通用占位
      placeholder: '有问题，尽管问',
      placeholderChat:
        '输入你的问题，Enter 发送，Shift+Enter 换行。可以把 Word / Excel / PDF 拖进来针对文件提问。',
      placeholderTask: '描述要完成的任务，如：整理上季度销售数据并生成汇总表。Enter 发送。',
      // 输入框工具行：工作区/权限/模型选择、深度思考、上传、智能搜索与发送
      workspace: '工作区',
      workspaceDefault: '默认工作区',
      workspacePick: '选择本地文件夹…',
      permission: '权限',
      permDefault: '默认权限',
      permFull: '完全访问',
      permReadonly: '只读权限',
      permissionSwitchedToast: '权限已切换为：{permission}',
      deepThink: '深度思考',
      deepThinkUnsupported: '当前模型不支持深度思考',
      modelLabel: '模型',
      modelLoading: '模型加载中…',
      modelNone: '暂无可用模型',
      modelSourcePersonal: '个人',
      modelLoadFailed: '模型列表加载失败：{message}',
      noOtherModelToast: '没有其他可用模型可切换',
      upload: '上传文件',
      smartSearch: '智能搜索',
      smartSearchTip: '选中可联网搜索；未选中只能搜索内部资料库',
      send: '发送',
      sendTitle: '发送（Enter）',
      stopGen: '停止生成',
      stoppedToast: '已停止生成',
      // 上传文件：未授权提示与添加成功提示
      pickFilesDeniedToast: '未授权「选择 / 拖入文件」，请先在本地能力授权中开启',
      filesAddedToast: '已添加 {count} 个文件，可针对文件提问',
      // 语音录音：点击开始/再点结束、状态条时长与取消、转写回填与失败提示；
      // 语言服务端自动识别，录音转写后删除，文本追加回填不自动发送
      voiceInput: '语音录入（点击开始录音）',
      voiceStop: '结束录音并转写',
      voiceCancel: '取消录音',
      voiceRecording: '正在录音 {duration} / {max}',
      voiceRecordingHint: '再点一次话筒结束；语言自动识别；录音转写后删除',
      voiceTranscribing: '正在转写录音…转写后录音将被删除',
      micDeniedToast: '未授权「麦克风」，请先在本地能力授权中开启',
      voiceRecordingToast: '正在录音，再点一次话筒结束并转写',
      voiceMaxDurationToast: '已达到 {max} 秒录音上限，自动结束并转写',
      voiceCancelledToast: '已取消录音，未上传',
      voiceEmptyToast: '未识别到语音内容，输入框文字未改动',
      voiceUnavailableToast: '当前环境不支持录音，输入框文字未改动',
      voicePermissionDeniedToast: '无法使用麦克风，请检查系统麦克风权限后重试',
      voiceTranscribeFailed: '语音转写失败：{message}。输入框已有文字已保留',
      voiceDoneToast: '语音已转写并填入输入框（未自动发送），录音已删除',
      // 聊天 store 界面生成文案：默认会话标题、相对时间、发送方显示名与附件后缀
      newChatTitle: '新对话',
      newTaskTitle: '新任务',
      justNow: '刚刚',
      meName: '我',
      aiName: '随应AI',
      attachmentsSuffix: '\n（附件：{names}）',
      attachmentSep: '、',
      // 自动化定时任务执行结果通知（系统提示，正文与出处行）
      autoTaskMsg:
        '⏰ 定时任务已执行：每日销售数据汇总\n昨日销售额 128 万元，环比 +6%，华东区最高。汇总表已保存到工作区。',
      autoTaskSrc: '自动化定时任务 · 每天 09:00',
      // format.ts 列表时间的相对日说法
      timeToday: '今天',
      timeYesterday: '昨天',
      // 真实接口状态：列表/消息加载、空列表、生成阶段与任务状态
      listLoading: '会话加载中…',
      listEmpty: '暂无会话，点击上方新建聊天或任务',
      searchEmpty: '没有找到匹配的会话',
      messagesLoading: '消息加载中…',
      loadOlder: '加载更早消息',
      loadingOlder: '正在加载更早消息…',
      generating: '正在生成…',
      thinking: '正在思考…',
      thinkingDone: '思考过程',
      thinkingExpand: '展开',
      thinkingCollapse: '折叠',
      taskRunning: '处理中',
      taskWaiting: '待确认',
      taskCompleted: '已完成',
      taskFailed: '失败',
      taskPendingState: '待处理',
      taskToolUnavailable: '任务工具执行尚未开通，未向聊天注入演示结果',
      // 公司指定模型提示与在线标识：文案按拍板原文，企业自主设置决定是否显示
      companyDesignatedHint: '涉及公司内部资料时，使用公司指定模型',
      onlineModel: '在线模型',
      companyDesignatedModel: '公司指定模型',
      // 附件真实上传与解析状态
      attachmentUploading: '上传中 {percent}%',
      attachmentUploadingUnknown: '上传中…',
      attachmentReady: '可分析',
      attachmentPendingParse: '待解析',
      attachmentNotParsed: '暂未解析',
      attachmentFailed: '解析失败',
      attachmentStaticText: '静态文本解读，不执行',
      attachmentVision: '视觉分析',
      attachmentMineru: '发送时解析，不自动入库',
      attachmentTruncated: '内容过长，只分析前一部分',
      attachmentTooMany: '一条消息最多添加 5 个附件',
      attachmentTooLarge: '单个附件不能超过 20MB',
      attachmentTotalTooLarge: '附件总大小不能超过 50MB',
      attachmentUploadFailed: '附件上传失败：{message}',
      attachmentRemove: '移除附件',
      // 发送、停止、重新生成、修改与评分反馈
      sendFailed: '发送失败：{message}',
      noModelSelected: '请先选择可用模型',
      generatingSendBlocked: '当前回答生成中，请先停止或等待完成',
      stopFailed: '停止生成失败：{message}',
      regenerateFailed: '重新生成失败：{message}',
      editCancel: '取消修改',
      editingQuestion: '正在修改已发送的问题，发送后将生成新问答',
      feedbackPlaceholder: '可选：一句话说明哪里不对（不填也可以）',
      feedbackSave: '保存反馈',
      feedbackSaved: '评分与反馈已保存',
      rateFailed: '评分失败：{message}',
      answerFailed: '回答生成失败',
      // 待确认选项与上下文摘要只读查看
      confirmationTitle: '请选择下一步',
      summaryView: '查看上下文摘要',
      summaryTitle: '上下文摘要（只读）',
      summaryLoading: '摘要加载中…',
      summaryNone: '尚未压缩，长会话接近上下文上限时会自动生成摘要。',
      summaryGenerating: '摘要正在生成…',
      summaryStale: '摘要已失效，将在需要时重新生成。',
      summaryFailed: '摘要生成失败，原始消息仍完整保留。',
      summaryGoal: '当前目标',
      summaryDecisions: '已确认决定',
      summaryConstraints: '约束与偏好',
      summaryFacts: '关键实体和事实',
      summaryCompleted: '已完成事项',
      summaryOpen: '未完成事项',
      summaryEmptyItem: '暂无',
      summaryMeta: '版本 {version} · 覆盖 {count} 条消息',
      summaryLoadFailed: '摘要加载失败：{message}',
      // 路线与出处状态
      routeGeneral: '普通聊天',
      routeAttachment: '附件分析',
      routeKnowledge: '企业知识库',
      routeWeb: '联网搜索',
      routeTool: '任务工具',
      sourcesTitle: '出处',
      // 摘要未完成不完整提示：回答用到摘要生成中资料时明示，不冒充完整
      summaryIncompleteNotice: '该资料图片/表格摘要生成中，回答可能不完整',
      sourceSeparator: '、',
      summaryIncompleteNoticeNamed: '《{names}》图片/表格摘要生成中，回答可能不完整',
      // 操作失败统一提示
      loadFailed: '加载失败：{message}',
      createFailed: '新建失败：{message}',
      renameFailed: '重命名失败：{message}',
      deleteFailed: '删除失败：{message}',
      openFailed: '打开会话失败：{message}',
    },
    // 演示数据层状态标签：数据值保持中文供逻辑比较，展示层按此映射取词
    demo: {
      // 权限申请状态：待审批/已批准（长期与限期）/已驳回
      statusPending: '待审批',
      statusApprovedLong: '已批准 · 长期',
      statusApprovedUntil: '已批准 · 至 {date}',
      statusRejected: '已驳回',
      // 企业资料库入库状态（含状态图标前缀）
      libIndexed: '✅ 已入库',
      libProcessing: '⏳ 处理中',
      libProcessingNew: '⏳ 处理中（新版本）',
      libFailedCorrupt: '❌ 处理失败：文件损坏',
      // 员工账号状态
      staffActive: '在职',
      // desktop.ts 浏览器预览发送诊断报告的失败原因
      webNoDiagReceiver: '浏览器预览无诊断接收端，报告未发送。',
    },
  },
  // English: same keys as zh-CN, brand name is SavaWork
  'en-US': {
    // Chat page and composer: titles, groups, toolbar, message actions and toasts
    chat: {
      // Header mode tagline for chat mode and task mode
      title: 'SavaWork • Ask anything',
      taskTitle: 'SavaWork • Everything answered',
      // Header export/share buttons and their toast feedback
      exportChat: 'Export chat',
      shareChat: 'Share chat',
      exportedToast: 'Chat exported as a document',
      shareCopiedToast: 'Share link copied — colleagues can open it to view this chat',
      // Avatar placeholder initials: user fallback and AI avatar
      userAvatarFallback: 'Z',
      aiAvatar: 'S',
      // Empty-state welcome: greeting, description and four quick questions
      welcomeTitle: "Hi, I'm SavaWork",
      welcomeDesc:
        'Ask about company policies, look up internal documents, or search the web for real-time information.',
      chip1: 'What is the company reimbursement process?',
      chip2: 'Who founded our company?',
      chip3: "What's the weather like today?",
      chip4: 'Where can I see the financial report?',
      // In-bubble special actions: permission request, model timeout retry/switch
      applyBtn: 'Request access',
      retry: 'Retry',
      switchModel: 'Switch model',
      switchedModelToast: 'Switched to the {model} model',
      // Message footer actions: edit and resend, copy, regenerate and rating row
      editQuestion: '✎ Edit and resend',
      copyAnswer: 'Copy answer',
      regenerate: 'Regenerate',
      rateLabel: 'Rate this answer: ',
      ratedToast: 'Rated {score}/10 — low-rated answers are tracked for improvement',
      copiedToast: 'Answer copied',
      clipboardDeniedToast:
        '“Clipboard write” is not authorized yet — enable it in Local capability permissions first',
      noRegenToast: 'No answer to regenerate yet',
      filledBackToast: 'Filled back into the input box — edit and send again',
      // Permission request dialog: title, target, reason label/placeholder and submit (cancel uses common.cancel)
      applyTitle: 'Request view permission',
      applyTarget: 'Request to view {target}',
      applyReasonLabel: 'Reason',
      requiredMark: '* Required',
      applyReasonPlaceholder: 'Explain why you need access; the admin will review it',
      submitApply: 'Submit request',
      applySubmittedToast: 'Request submitted — you will be notified of the result',
      applyAdminNotify:
        '🔔 System notice (admin): {name} requested to view {target}; {count} pending',
      // Task mode status bar: mode name, status/workspace/permission labels and steps
      taskMode: 'Task mode',
      statusLabel: 'Status: ',
      taskPending: 'Not started',
      workspaceLabel: 'Workspace: ',
      permissionLabel: 'Permission: ',
      taskSteps:
        'Steps: ① Understand the goal → ② Lead agent breaks it down → ③ Sub-agents collaborate → ④ Deliverables generated → ⑤ Completion report (everything answered)',
      // Conversation list: title, new buttons, search placeholder and group names
      convListTitle: 'Chats / Tasks',
      newChatBtn: '＋ New chat',
      newTaskBtn: '＋ New task',
      searchPlaceholder: 'Search chats and tasks…',
      groupChat: 'Chats',
      groupTask: 'Tasks',
      // Conversation list feedback: open/create/rename/delete and delete confirm (delete title uses common.delete)
      openedChatToast: 'Opened chat: {title}',
      openedTaskToast: 'Opened task: {title}',
      createdChatToast: 'New chat created',
      createdTaskToast: 'New task created',
      renamedToast: 'Renamed',
      deletedToast: 'Deleted',
      deleteConfirm: 'Delete “{title}”? This cannot be undone.',
      renameTip: 'Double-click to rename',
      // Composer placeholders for chat mode and task mode; placeholder is the pre-existing generic one
      placeholder: 'Ask anything',
      placeholderChat:
        'Type your question. Enter to send, Shift+Enter for a new line. You can drag in Word / Excel / PDF files to ask about them.',
      placeholderTask:
        'Describe the task, e.g. summarize last quarter’s sales data into a table. Enter to send.',
      // Composer toolbar: workspace/permission/model selects, deep think, upload, smart search and send
      workspace: 'Workspace',
      workspaceDefault: 'Default workspace',
      workspacePick: 'Choose a local folder…',
      permission: 'Permission',
      permDefault: 'Default',
      permFull: 'Full access',
      permReadonly: 'Read only',
      permissionSwitchedToast: 'Permission switched to: {permission}',
      deepThink: 'Deep think',
      deepThinkUnsupported: 'The current model does not support deep thinking',
      modelLabel: 'Model',
      modelLoading: 'Loading models…',
      modelNone: 'No models available',
      modelSourcePersonal: 'Personal',
      modelLoadFailed: 'Failed to load models: {message}',
      noOtherModelToast: 'No other model available to switch to',
      upload: 'Upload',
      smartSearch: 'Smart search',
      smartSearchTip: 'When selected, searches the web; otherwise only the internal library',
      send: 'Send',
      sendTitle: 'Send (Enter)',
      stopGen: 'Stop generating',
      stoppedToast: 'Generation stopped',
      // File upload: unauthorized hint and added confirmation
      pickFilesDeniedToast:
        '“Pick / drop files” is not authorized yet — enable it in Local capability permissions first',
      filesAddedToast: '{count} file(s) added — you can now ask about them',
      // Voice recording: click to start / click again to finish, duration and cancel
      // in the status bar, transcription fill-in and failure hints; language is
      // auto-detected by the server, the recording is deleted after transcription,
      // and text is appended without auto-sending
      voiceInput: 'Voice input (click to start recording)',
      voiceStop: 'Stop recording and transcribe',
      voiceCancel: 'Cancel recording',
      voiceRecording: 'Recording {duration} / {max}',
      voiceRecordingHint:
        'Click the microphone again to finish; language is auto-detected; the recording is deleted after transcription',
      voiceTranscribing: 'Transcribing recording… it will be deleted afterwards',
      micDeniedToast:
        '“Microphone” is not authorized yet — enable it in Local capability permissions first',
      voiceRecordingToast: 'Recording… click the microphone again to finish and transcribe',
      voiceMaxDurationToast: 'Reached the {max}-second recording limit; stopped and transcribing',
      voiceCancelledToast: 'Recording cancelled, nothing uploaded',
      voiceEmptyToast: 'No speech recognized; your input text was left unchanged',
      voiceUnavailableToast: 'Recording is not supported here; your input text was left unchanged',
      voicePermissionDeniedToast:
        'Cannot use the microphone. Check the system microphone permission and retry',
      voiceTranscribeFailed: 'Voice transcription failed: {message}. Your existing text was kept',
      voiceDoneToast:
        'Voice transcribed into the input box (not sent automatically); recording deleted',
      // Chat store generated copy: default titles, relative time, sender names and attachment suffix
      newChatTitle: 'New conversation',
      newTaskTitle: 'New task',
      justNow: 'Just now',
      meName: 'Me',
      aiName: 'SavaWork',
      attachmentsSuffix: '\n(Attachments: {names})',
      attachmentSep: ', ',
      // Scheduled automation result notice (system message body and source line)
      autoTaskMsg:
        '⏰ Scheduled task ran: daily sales summary\nYesterday’s sales were ¥1.28M, up 6% day over day, highest in East China. The summary table was saved to the workspace.',
      autoTaskSrc: 'Scheduled automation · Daily 09:00',
      // Relative-day labels for list times in format.ts
      timeToday: 'Today',
      timeYesterday: 'Yesterday',
      // Real API states: list/message loading, empty states, generation and task status
      listLoading: 'Loading conversations…',
      listEmpty: 'No conversations yet. Create a chat or task above.',
      searchEmpty: 'No matching conversations',
      messagesLoading: 'Loading messages…',
      loadOlder: 'Load earlier messages',
      loadingOlder: 'Loading earlier messages…',
      generating: 'Generating…',
      thinking: 'Thinking…',
      thinkingDone: 'Thought process',
      thinkingExpand: 'Expand',
      thinkingCollapse: 'Collapse',
      taskRunning: 'Running',
      taskWaiting: 'Waiting for confirmation',
      taskCompleted: 'Completed',
      taskFailed: 'Failed',
      taskPendingState: 'Pending',
      taskToolUnavailable:
        'Task tool execution is not available yet; no demo result was added to chat',
      // Company-designated model hint and online badge; visibility follows the company setting
      companyDesignatedHint: 'For company-internal materials, use the company-designated model',
      onlineModel: 'Online model',
      companyDesignatedModel: 'Company-designated model',
      // Real attachment upload and parsing states
      attachmentUploading: 'Uploading {percent}%',
      attachmentUploadingUnknown: 'Uploading…',
      attachmentReady: 'Ready to analyze',
      attachmentPendingParse: 'Pending parsing',
      attachmentNotParsed: 'Not parsed yet',
      attachmentFailed: 'Parsing failed',
      attachmentStaticText: 'Static text review; never executed',
      attachmentVision: 'Vision analysis',
      attachmentMineru: 'Parsed on send; not added to the library',
      attachmentTruncated: 'Too long; only the first part will be analyzed',
      attachmentTooMany: 'A message can include at most 5 attachments',
      attachmentTooLarge: 'Each attachment must be 20MB or smaller',
      attachmentTotalTooLarge: 'Attachments must total 50MB or less',
      attachmentUploadFailed: 'Attachment upload failed: {message}',
      attachmentRemove: 'Remove attachment',
      // Send, stop, regenerate, edit and rating feedback
      sendFailed: 'Failed to send: {message}',
      noModelSelected: 'Select an available model first',
      generatingSendBlocked: 'An answer is generating. Stop it or wait for it to finish.',
      stopFailed: 'Failed to stop generation: {message}',
      regenerateFailed: 'Failed to regenerate: {message}',
      editCancel: 'Cancel edit',
      editingQuestion: 'Editing a sent question; sending creates a new Q&A branch',
      feedbackPlaceholder: 'Optional: briefly say what was wrong',
      feedbackSave: 'Save feedback',
      feedbackSaved: 'Rating and feedback saved',
      rateFailed: 'Failed to save rating: {message}',
      answerFailed: 'Answer generation failed',
      // Confirmation options and read-only context summary
      confirmationTitle: 'Choose the next step',
      summaryView: 'View context summary',
      summaryTitle: 'Context summary (read-only)',
      summaryLoading: 'Loading summary…',
      summaryNone:
        'Not compacted yet. A summary is generated automatically for long conversations.',
      summaryGenerating: 'Summary is being generated…',
      summaryStale: 'Summary is stale and will be regenerated when needed.',
      summaryFailed: 'Summary generation failed; original messages are still kept.',
      summaryGoal: 'Current goal',
      summaryDecisions: 'Confirmed decisions',
      summaryConstraints: 'Constraints and preferences',
      summaryFacts: 'Key entities and facts',
      summaryCompleted: 'Completed items',
      summaryOpen: 'Open items',
      summaryEmptyItem: 'None',
      summaryMeta: 'Version {version} · Covers {count} messages',
      summaryLoadFailed: 'Failed to load summary: {message}',
      // Route and source states
      routeGeneral: 'General chat',
      routeAttachment: 'Attachment analysis',
      routeKnowledge: 'Company knowledge base',
      routeWeb: 'Web search',
      routeTool: 'Task tools',
      sourcesTitle: 'Sources',
      // Incomplete-answer notice when a cited document's summaries are still generating
      summaryIncompleteNotice:
        'Image/table summaries for a cited document are still generating; this answer may be incomplete',
      summaryIncompleteNoticeNamed:
        'Image/table summaries for "{names}" are still generating; this answer may be incomplete',
      sourceSeparator: ', ',
      // Operation failure messages
      loadFailed: 'Failed to load: {message}',
      createFailed: 'Failed to create: {message}',
      renameFailed: 'Failed to rename: {message}',
      deleteFailed: 'Failed to delete: {message}',
      openFailed: 'Failed to open conversation: {message}',
    },
    // Demo-layer status labels: data values stay Chinese for logic comparisons; display layers map via these keys
    demo: {
      // Permission request statuses: pending / approved (long-term and dated) / rejected
      statusPending: 'Pending',
      statusApprovedLong: 'Approved · Long-term',
      statusApprovedUntil: 'Approved · Until {date}',
      statusRejected: 'Rejected',
      // Library ingestion states (with status icon prefixes)
      libIndexed: '✅ Indexed',
      libProcessing: '⏳ Processing',
      libProcessingNew: '⏳ Processing (new version)',
      libFailedCorrupt: '❌ Processing failed: file corrupted',
      // Staff account status
      staffActive: 'Active',
      // Failure reason when sending a diagnostic report from the browser preview (desktop.ts)
      webNoDiagReceiver: 'No diagnostic receiver in browser preview; report not sent.',
    },
  },
}

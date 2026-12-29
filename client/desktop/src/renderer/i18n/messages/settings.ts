/**
 * 设置页语言包片段：个人信息、添加模型、个人记忆、本地能力授权、通用设置
 * 五个分区的全部界面文案（标题、行标签/说明、按钮、占位符、toast、确认弹窗）。
 * 结构为 { 语言: { settings: {...} } }，由 i18n/index.ts 合并进总语言包；
 * zh-CN 与 en-US 键名严格一一对应，新增词条两边同步添加。
 * 其中 caps / authMode / updateChannel 的键与共享层清单（CAPABILITY_META、
 * AUTH_MODES、UPDATE_CHANNELS）的 id/key 一一对应，页面按 id 取词，
 * 共享层本身不存展示文案。模型名、记忆文本等服务端数据不在此翻译。
 */
export default {
  'zh-CN': {
    settings: {
      // 页面标题
      title: '设置',
      // 左侧设置导航：五个分区，顺序即导航顺序
      tabs: {
        profile: '个人信息',
        model: '添加模型',
        memory: '个人记忆数据管理',
        capability: '本地能力授权',
        general: '通用设置',
      },
      // 跨分区复用的操作按钮
      actions: {
        save: '保存',
        cancel: '取消',
        edit: '编辑',
        delete: '删除',
      },
      // 跨分区复用的 toast：{name} 为能力名称（取自 caps.<id>.name）
      toast: {
        notAuthorizedCap: '未授权「{name}」，请先在本地能力授权中开启',
      },
      // 分区：个人信息（头像、登录账号、邮箱、常用设备，及改密/注销入口；退出登录用 common.logout）
      profile: {
        title: '个人信息',
        avatar: '头像',
        changeAvatar: '更换头像',
        changeAvatarTitle: '点击更换头像',
        avatarChanged: '头像已更换',
        loginAccount: '登录账号',
        name: '姓名',
        role: '角色',
        email: '邮箱',
        commonDevice: '常用设备',
        thisDevice: 'MacBook Pro（本机）',
        changePassword: '修改密码',
        deleteAccount: '注销账号',
        confirmDelete:
          '注销后账号立即停用、不能再登录；对话记录与操作审计保留供管理员追溯，不删除数据。确定注销吗？',
        deletePasswordLabel: '输入当前密码确认注销',
        deleteSubmit: '确认注销',
        deleteDone: '账号已注销',
        deleteOnlyAdmin: '您是唯一管理员，不能注销自己，请先把管理员交给他人',
        deletePasswordWrong: '密码不正确，未注销',
        deleteFailed: '注销失败：{message}',
        nameSaved: '姓名已保存',
        nameSaveFailed: '姓名保存失败：{message}',
        enterName: '姓名不能为空',
        avatarUploadFailed: '头像上传失败：{message}',
        avatarTooLarge: '头像图片不能超过 5MB',
        avatarNotImage: '请选择图片文件作为头像',
        deviceThisMachine: '（本机）',
        deviceRemove: '移除',
        deviceRemoved: '设备已移除，该设备需重新登录',
        deviceRemoveFailed: '移除设备失败：{message}',
        deviceConfirmRemove: '移除后该设备将被要求重新登录，确定移除吗？',
        devicesLoadFailed: '常用设备加载失败：{message}',
        devicesEmpty: '暂无设备记录',
        platformDesktop: '桌面端',
        platformWeb: '网页端',
        platformMobile: '手机端',
      },
      // 修改密码弹框：字段、校验提示与结果 toast
      password: {
        title: '修改密码',
        current: '当前密码',
        newWithHint: '新密码（至少 8 位）',
        confirm: '确认新密码',
        submit: '确认修改',
        enterCurrent: '请输入当前密码',
        tooShort: '新密码至少 8 位',
        mismatch: '两次新密码不一致',
        sameAsOld: '新密码不能与当前密码相同',
        changed: '密码已修改',
        currentWrong: '当前密码不正确',
        changeFailed: '修改密码失败：{message}',
        changing: '修改中…',
      },
      // 分区：添加模型（真实模型列表表格与个人模型添加/编辑表单；模型名等服务端数据不译）
      model: {
        listTitle: '模型列表',
        add: '添加个人模型',
        edit: '编辑个人模型',
        hint: '企业模型由管理员统一配置，只读展示；个人模型用自己的 Key 添加，仅本人可用。只支持 OpenAI 兼容协议。',
        colModel: '模型',
        colSource: '来源',
        colApiUrl: 'API 地址',
        colDeepThinking: '深度思考',
        colActions: '操作',
        sourceCompany: '企业模型',
        sourceCompanyReadOnly: '企业模型 · 只读',
        sourcePersonal: '个人模型',
        defaultBadge: '默认',
        readOnly: '只读',
        deepSupported: '支持',
        deepUnsupported: '不支持',
        empty: '暂无可用模型',
        loading: '加载中…',
        personalDisabled: '企业已关闭个人模型，不能添加；已有个人模型已停用，重新开启后恢复。',
        formModelType: '模型类型',
        modelTypeChat: '对话模型',
        modelTypeEmbedding: '语义向量模型',
        modelTypeReranker: '重排序模型',
        modelTypeAsr: '语音识别模型',
        formModelTypeLockedHint: '模型类型创建后不可修改；如需换类型，请新建模型。',
        formEmbeddingDesc:
          '用于意图语义识别与知识检索。开发阶段可先用在线模型跑通流程，正式部署可切换为私有模型。',
        formEmbeddingModelNamePlaceholder: '服务商处真实向量模型名，如 text-embedding-v4',
        formEmbeddingDimensions: '向量维度',
        formEmbeddingDimensionsPlaceholder: '如 1024',
        formEmbeddingDimensionsHint: '默认 1024，须与服务商实际输出维度一致',
        enterEmbeddingDimensions: '向量维度须为正整数',
        testEmbeddingConnection: '测试向量连通',
        formRerankerDesc:
          '用于对知识检索召回的候选片段按相关性重新排序，提升引用质量。开发阶段可先用在线模型跑通流程，正式部署可切换为私有模型。',
        formRerankerModelNamePlaceholder: '服务商处真实重排序模型名，如 Qwen3-Reranker-0.6B',
        testRerankerConnection: '测试重排序连通',
        formAsrDesc:
          '用于聊天语音录音转写，语言自动识别，录音转写后删除。开发阶段可先用在线模型跑通流程，正式部署可切换为私有模型。',
        formAsrModelNamePlaceholder: '服务商处真实语音识别模型名，如 whisper-1',
        testAsrConnection: '测试语音识别连通',
        formName: '服务名称',
        formNamePlaceholder: '如：我的通义千问',
        formModelName: '模型名',
        formModelNamePlaceholder: '服务商处真实模型名，如 qwen-max',
        formApiUrl: 'API 地址',
        formApiUrlHint: '个人模型只许公网 https 地址',
        formApiKey: 'API Key',
        formApiKeyHint: '可留空（无 Key 模型）；服务端加密存储，不回显',
        apiKeyPlaceholderEdit: '已保存，留空不修改，填写则更换',
        clearApiKey: '清除已保存的 API Key（改为无 Key）',
        formDeepThinking: '支持深度思考',
        formDeepThinkingDesc: '开启后聊天输入框可对该模型使用深度思考',
        formCompanyDesignated: '公司指定模型',
        formCompanyDesignatedDesc:
          '企业自主设置：由企业决定该模型可处理公司内部资料，在线或私有化部署均可',
        formContextWindow: '上下文窗口（token）',
        formContextWindowPlaceholder: '可选，如 128000；不填按服务端默认预算',
        formContextWindowHint: '至少 1024；长会话自动压缩会按此窗口收紧预算',
        enterContextWindow: '上下文窗口须为至少 1024 的整数，或留空',
        testConnection: '测试连通',
        testing: '测试中…',
        testOk: '连通成功，耗时 {ms} 毫秒',
        testOkNoLatency: '连通成功',
        testFail: '连通失败：{message}',
        testFailNoMessage: '连通失败，请检查地址、模型名与 API Key',
        testEditKeyHint:
          '编辑时测试用的是表单里填写的 Key；留空则按无 Key 测试，如已保存 Key 请重新填写再测。',
        enterName: '请先填写服务名称',
        enterModelName: '请先填写模型名',
        enterApiUrl: '请先填写 API 地址',
        // 个人模型 API 地址前端预校验错误（保存/测试前常驻弹框内提示，服务端仍最终校验）
        apiUrlError: {
          invalid: 'API 地址格式不正确，请填写完整的 https 地址，如 https://api.example.com/v1',
          notHttps: '个人模型只许 https 地址，请把地址改成 https:// 开头',
          localHost: '个人模型不能使用本机或内网地址，请填写公网 https 地址',
          privateIp: '个人模型不能使用内网或保留 IP 地址，请填写公网 https 地址',
        },
        updated: '模型已更新',
        updatedWithKey: '模型已更新，API Key 已更换',
        saved: '模型已保存，已加入聊天模型下拉框',
        saving: '保存中…',
        confirmDelete: '确定删除个人模型「{name}」吗？删除后 Key 一并作废。',
        deleted: '已删除模型：{name}',
      },
      // 分区：个人记忆数据管理（记忆文本本身为用户数据，不译；只译框架文案）
      memory: {
        title: '个人记忆数据管理',
        desc: '这是 AI 记住的关于你的信息，就是一个文本框，可以直接改，改完保存。可按行写多条，最多 10000 字。',
        preview: '预览',
        saved: '记忆已保存',
        saving: '保存中…',
        previewToast: '预览：{text}…',
        enabled: '启用个人记忆',
        enabledDesc:
          '关闭后 AI 不再读写记忆；已有内容保留，重新开启恢复使用。关闭时不能保存非空内容，清空仍可。',
        enabledOn: '个人记忆已开启',
        enabledOff: '个人记忆已关闭',
        disabledSaveHint: '个人记忆已关闭，请先开启再保存',
        clear: '清空',
        confirmClear: '确定清空个人记忆吗？清空后 AI 立即不再使用旧内容。',
        cleared: '个人记忆已清空',
        charCount: '{count} / 10000 字',
        updatedAt: '最近更新：{time}',
        loading: '加载中…',
      },
      // 分区：本地能力授权（说明文案、默认授权模式标题与变更 toast；
      // {name} 为能力名或模式名）
      capability: {
        title: '本地能力授权',
        intro:
          '以下为随应AI可调用的全部本地能力。您可逐项开启或关闭，授权状态随时可查看与撤销，所有变更均记录审计日志。未列出的能力，系统无权调用。',
        defaultMode: '默认授权模式',
        capOn: '{name}已开启（变更已写入审计）',
        capOff: '{name}已关闭（变更已写入审计）',
        modeSwitched: '默认授权模式已切换为：{name}（变更已写入审计）',
      },
      // 16 项本地能力：键为能力 id（与共享层 CAPABILITY_META 对应），
      // name 名称、desc 说明；高风险两项（run-command、local-network）另有
      // risk 开启前确认文案。中文与改造前共享层原文逐字一致。
      caps: {
        'pick-workspace': {
          name: '选择工作区文件夹',
          desc: '任务工作区、默认工作目录；读写限于所选目录',
        },
        'pick-files': {
          name: '选择 / 拖入文件',
          desc: '上传提问、资料入库',
        },
        'read-workspace': {
          name: '读取工作区文件',
          desc: 'AI 读取授权目录内文件回答',
        },
        'write-workspace': {
          name: '写入工作区文件',
          desc: 'AI 生成交付物写入授权目录',
        },
        'run-command': {
          name: '运行本地命令',
          desc: 'AI 执行脚本、处理文件；默认关闭，每次执行记录审计',
          risk: '运行本地命令后，AI 可以在你的电脑上执行脚本。确定开启吗？',
        },
        'local-network': {
          name: '访问本地网络',
          desc: 'AI 经这台电脑访问你所在局域网的其他设备/服务（如打印机、NAS、本地开发服务）；不影响连接企业服务端与公司模型。默认关闭',
          risk: '访问本地网络后，AI 可以连接你所在内网的服务。确定开启吗？',
        },
        notification: {
          name: '系统通知 + 角标',
          desc: '审批、自动化结果提醒',
        },
        tray: {
          name: '托盘驻留',
          desc: '关窗后缩小进托盘，后台继续接收通知',
        },
        'auto-launch': {
          name: '开机自启',
          desc: '登录系统自动启动随应AI',
        },
        'global-shortcut': {
          name: '全局快捷键',
          desc: '快速唤起窗口，快捷键可在设置中修改',
        },
        'download-export': {
          name: '下载 / 导出',
          desc: '对话导出、用量报表、交付物',
        },
        'open-external': {
          name: '打开外链 / 文件',
          desc: '外链用系统浏览器打开；文件用系统默认程序，可执行文件不直接运行',
        },
        'clipboard-write': {
          name: '剪贴板写入',
          desc: '复制回答；只写不读',
        },
        'clipboard-read': {
          name: '剪贴板读取',
          desc: '粘贴图片 / 文件提问',
        },
        microphone: {
          name: '麦克风',
          desc: '语音录入，录音上传企业服务端识别，识别后删除',
        },
        'check-update': {
          name: '检查更新',
          desc: '更新源可配置，签名校验，可手动升级（见通用设置）',
        },
      },
      // 三档默认授权模式（键与共享层 AUTH_MODES 对应）+ custom 自定义授权；
      // tip 为模式提示文案，{name} 为当前模式名，custom 时用 tipCustom。
      authMode: {
        readonly: {
          name: '只读',
          desc: '只读 = 只开读取工作区文件',
        },
        default: {
          name: '默认权限',
          desc: '默认权限 = 读取 + 写入授权目录',
        },
        full: {
          name: '完全访问',
          desc: '完全访问 = 读取 + 写入 + 运行命令 + 访问网络',
        },
        custom: {
          name: '自定义授权',
        },
        tip: '当前模式：{name}，下方开关即该模式实际开启的能力，可逐项调整。',
        tipCustom: '当前为自定义授权（逐项调整后与三档预设不一致）',
      },
      // 个人偏好（服务端个人设置）：默认模型与通知开关，放通用设置分区顶部
      personal: {
        title: '个人偏好',
        defaultModel: '我的默认模型',
        defaultModelDesc: '新会话默认使用该模型；选企业默认则跟随管理员设置的默认模型',
        followCompanyDefault: '企业默认',
        defaultModelStale: '已失效的默认模型（将回落企业默认）',
        defaultModelSaved: '默认模型已保存',
        notifyTaskDone: '任务完成通知',
        notifyTaskDoneDesc: '自动化或长任务完成时通知我',
        notifyApproval: '审批结果通知',
        notifyApprovalDesc: '我的权限申请有审批结果时通知我',
        saved: '个人偏好已保存',
      },
      // 分区：通用设置（语言、工作目录、全局快捷键、服务端地址、客户端更新、诊断与日志）
      general: {
        title: '通用设置',
        language: '界面语言',
        languageDesc: '默认跟随系统语言，一期内置中文、英文',
        followSystem: '跟随系统',
        // 语言选项用语言自身名称展示，两种界面语言下写法相同
        languageZh: '简体中文',
        languageEn: 'English',
        languageSwitched: '语言已切换',
        workDir: '默认工作目录',
        chooseFolder: '选择文件夹',
        workDirSet: '默认工作目录已设为：{dir}',
        shortcut: '全局快捷键',
        shortcutDesc: '在任何软件里按组合键快速唤起随应AI窗口；需先在本地能力授权里开启',
        pressKeys: '请按组合键…',
        modify: '修改',
        shortcutConflict: '快捷键 {combo} 注册失败，可能与其它软件冲突',
        shortcutChanged: '全局快捷键已改为 {combo}',
        serverAddr: '企业服务端地址',
        serverAddrDesc: '管理员预置或员工本地填写，支持内网域名/IP+端口；证书走企业 CA，不关闭校验',
        enterServerAddr: '请输入企业服务端地址',
        serverAddrSaved: '服务端地址已保存，下次打开自动连接',
        clientUpdate: '客户端更新',
        currentVersion: '当前版本',
        updateChannel: '更新通道',
        updateChannelDesc:
          '企业有管理员走内网更新源；没有维护人员可走服务方公网通道帮忙升级。不强制更新，更新包签名校验，升级后保留企业服务端地址',
        channelSwitched: '更新通道已切换',
        checkUpdate: '检查更新',
        checkUpdateDesc: '有新版本时每次新打开应用提醒一次，没有新版不打扰',
        checkFailed: '检查更新失败，请检查网络或更新源配置',
        upToDate: '当前已是最新版本',
        diagnostics: '诊断与日志',
        sendDiagnostic: '发送诊断报告',
        sendDiagnosticDesc: '日志默认只存本地、不外传；点此按钮后脱敏日志才发给服务方排查',
        diagnosticSent: '诊断报告已发送（脱敏）',
        diagnosticNotSent: '诊断报告未发送',
        autoReport: '自动上报异常（管理员）',
        autoReportDesc: '管理员同意后异常自动上报；未同意只能手动发送或导出',
        autoReportLabel: '自动上报异常',
        autoReportOn: '自动上报已开启',
        autoReportOff: '自动上报已关闭',
        localLogs: '本地日志',
        localLogsDesc: '保留最近 30 天且总量上限 100MB，超限自动删除最旧的，不会越积越多',
        exportLogs: '导出日志',
        logsExported: '日志已导出',
        exportCancelled: '已取消导出',
      },
      // 更新通道选项：键与共享层 UPDATE_CHANNELS 对应
      updateChannel: {
        intranet: '企业内网更新源',
        public: '服务方公网通道',
        off: '关闭自动更新（手动升级）',
      },
    },
  },
  'en-US': {
    settings: {
      // Page title
      title: 'Settings',
      // Left settings navigation: five sections, in display order
      tabs: {
        profile: 'Profile',
        model: 'Add model',
        memory: 'Personal memory',
        capability: 'Local capabilities',
        general: 'General',
      },
      // Action buttons shared across sections
      actions: {
        save: 'Save',
        cancel: 'Cancel',
        edit: 'Edit',
        delete: 'Delete',
      },
      // Toast shared across sections: {name} is the capability name (caps.<id>.name)
      toast: {
        notAuthorizedCap: '"{name}" is not authorized. Turn it on under Local capabilities first.',
      },
      // Section: profile (avatar, account, email, device, password/delete entries; log out uses common.logout)
      profile: {
        title: 'Profile',
        avatar: 'Avatar',
        changeAvatar: 'Change avatar',
        changeAvatarTitle: 'Click to change avatar',
        avatarChanged: 'Avatar updated',
        loginAccount: 'Account',
        name: 'Name',
        role: 'Role',
        email: 'Email',
        commonDevice: 'Frequent device',
        thisDevice: 'MacBook Pro (this device)',
        changePassword: 'Change password',
        deleteAccount: 'Delete account',
        confirmDelete:
          'After deletion the account is disabled immediately and cannot log in again. Conversations and audit logs are kept for admin review — data is not erased. Delete anyway?',
        deletePasswordLabel: 'Enter your current password to confirm',
        deleteSubmit: 'Delete account',
        deleteDone: 'Account deleted',
        deleteOnlyAdmin:
          'You are the only admin and cannot delete yourself. Hand admin rights to someone else first',
        deletePasswordWrong: 'Incorrect password — account not deleted',
        deleteFailed: 'Deletion failed: {message}',
        nameSaved: 'Name saved',
        nameSaveFailed: 'Failed to save name: {message}',
        enterName: 'Name cannot be empty',
        avatarUploadFailed: 'Avatar upload failed: {message}',
        avatarTooLarge: 'Avatar image must be at most 5MB',
        avatarNotImage: 'Please choose an image file as your avatar',
        deviceThisMachine: ' (this device)',
        deviceRemove: 'Remove',
        deviceRemoved: 'Device removed — it will need to log in again',
        deviceRemoveFailed: 'Failed to remove device: {message}',
        deviceConfirmRemove: 'This device will be required to log in again. Remove it?',
        devicesLoadFailed: 'Failed to load devices: {message}',
        devicesEmpty: 'No device records yet',
        platformDesktop: 'Desktop',
        platformWeb: 'Web',
        platformMobile: 'Mobile',
      },
      // Change-password dialog: fields, validation hints and result toast
      password: {
        title: 'Change password',
        current: 'Current password',
        newWithHint: 'New password (at least 8 characters)',
        confirm: 'Confirm new password',
        submit: 'Change password',
        enterCurrent: 'Enter your current password',
        tooShort: 'New password must be at least 8 characters',
        mismatch: 'The two new passwords do not match',
        sameAsOld: 'New password cannot be the same as the current one',
        changed: 'Password changed',
        currentWrong: 'Current password is incorrect',
        changeFailed: 'Failed to change password: {message}',
        changing: 'Changing…',
      },
      // Section: add model (real model table and personal-model add/edit form; server data is not translated)
      model: {
        listTitle: 'Models',
        add: 'Add personal model',
        edit: 'Edit personal model',
        hint: 'Company models are configured by admins and shown read-only; personal models use your own key and are only available to you. Only OpenAI-compatible APIs are supported.',
        colModel: 'Model',
        colSource: 'Source',
        colApiUrl: 'API URL',
        colDeepThinking: 'Deep thinking',
        colActions: 'Actions',
        sourceCompany: 'Company model',
        sourceCompanyReadOnly: 'Company model · Read only',
        sourcePersonal: 'Personal model',
        defaultBadge: 'Default',
        readOnly: 'Read only',
        deepSupported: 'Supported',
        deepUnsupported: 'Not supported',
        empty: 'No models available yet',
        loading: 'Loading…',
        personalDisabled:
          'Personal models are turned off for this company, so you cannot add one. Existing personal models are disabled and will return if this is turned back on.',
        formModelType: 'Model type',
        modelTypeChat: 'Chat model',
        modelTypeEmbedding: 'Semantic embedding model',
        modelTypeReranker: 'Reranker model',
        modelTypeAsr: 'Speech recognition (ASR) model',
        formModelTypeLockedHint:
          'Model type cannot be changed after creation. Create a new model to use another type.',
        formEmbeddingDesc:
          'Used for semantic intent recognition and knowledge retrieval. An online model can be used during development, then replaced with a private deployment for production.',
        formEmbeddingModelNamePlaceholder:
          'The real embedding model name at the provider, e.g. text-embedding-v4',
        formEmbeddingDimensions: 'Embedding dimensions',
        formEmbeddingDimensionsPlaceholder: 'e.g. 1024',
        formEmbeddingDimensionsHint: 'Default 1024; must match the provider output dimensions',
        enterEmbeddingDimensions: 'Embedding dimensions must be a positive integer',
        testEmbeddingConnection: 'Test embedding connection',
        formRerankerDesc:
          'Re-ranks candidate passages recalled by knowledge retrieval by relevance to improve citation quality. An online model can be used during development, then replaced with a private deployment for production.',
        formRerankerModelNamePlaceholder:
          'The real reranker model name at the provider, e.g. Qwen3-Reranker-0.6B',
        testRerankerConnection: 'Test reranker connection',
        formAsrDesc:
          'Used to transcribe voice recordings in chat; language is auto-detected and recordings are deleted after transcription. An online model can be used during development, then replaced with a private deployment for production.',
        formAsrModelNamePlaceholder:
          'The real speech recognition model name at the provider, e.g. whisper-1',
        testAsrConnection: 'Test speech recognition connection',
        formName: 'Service name',
        formNamePlaceholder: 'e.g. My Qwen',
        formModelName: 'Model name',
        formModelNamePlaceholder: 'The real model name at the provider, e.g. qwen-max',
        formApiUrl: 'API URL',
        formApiUrlHint: 'Personal models must use a public https URL',
        formApiKey: 'API Key',
        formApiKeyHint:
          'Optional (keyless models allowed); stored encrypted on the server, never shown back',
        apiKeyPlaceholderEdit: 'Saved. Leave blank to keep, or enter a new key',
        clearApiKey: 'Clear the saved API Key (switch to no key)',
        formDeepThinking: 'Supports deep thinking',
        formDeepThinkingDesc: 'When on, deep thinking can be used with this model in chat',
        formCompanyDesignated: 'Company-designated model',
        formCompanyDesignatedDesc:
          'A company setting: the company decides this model may handle internal materials, online or privately deployed',
        formContextWindow: 'Context window (tokens)',
        formContextWindowPlaceholder: 'Optional, e.g. 128000; blank uses the server default budget',
        formContextWindowHint:
          'At least 1024; long-conversation compaction tightens its budget to this window',
        enterContextWindow: 'Context window must be an integer of at least 1024, or blank',
        testConnection: 'Test connection',
        testing: 'Testing…',
        testOk: 'Connected in {ms} ms',
        testOkNoLatency: 'Connected',
        testFail: 'Connection failed: {message}',
        testFailNoMessage: 'Connection failed. Check the URL, model name and API Key',
        testEditKeyHint:
          'Testing while editing uses the key typed in this form; leave it blank to test without a key. Re-enter a saved key to test with it.',
        enterName: 'Enter a service name first',
        enterModelName: 'Enter a model name first',
        enterApiUrl: 'Enter an API URL first',
        // Personal model API URL pre-check errors (shown in the dialog before save/test; server still validates)
        apiUrlError: {
          invalid:
            'The API URL is not valid. Enter a full https URL, e.g. https://api.example.com/v1',
          notHttps: 'Personal models must use https. Change the URL to start with https://',
          localHost:
            'Personal models cannot use a local or intranet address. Enter a public https URL',
          privateIp:
            'Personal models cannot use a private or reserved IP address. Enter a public https URL',
        },
        updated: 'Model updated',
        updatedWithKey: 'Model updated, API Key replaced',
        saved: 'Model saved and added to the chat model list',
        saving: 'Saving…',
        confirmDelete: 'Delete personal model "{name}"? Its key will be invalidated too.',
        deleted: 'Deleted model: {name}',
      },
      // Section: personal memory (the memory text itself is user data, not translated)
      memory: {
        title: 'Personal memory',
        desc: 'This is what the AI remembers about you. It is just a text box — edit it directly, then save. One item per line, up to 10,000 characters.',
        preview: 'Preview',
        saved: 'Memory saved',
        saving: 'Saving…',
        previewToast: 'Preview: {text}…',
        enabled: 'Enable personal memory',
        enabledDesc:
          'When off, the AI no longer reads or writes memory. Existing content is kept and restored when turned back on. Non-empty content cannot be saved while off; clearing still works.',
        enabledOn: 'Personal memory turned on',
        enabledOff: 'Personal memory turned off',
        disabledSaveHint: 'Personal memory is off. Turn it on before saving',
        clear: 'Clear',
        confirmClear:
          'Clear your personal memory? The AI will stop using the old content immediately.',
        cleared: 'Personal memory cleared',
        charCount: '{count} / 10,000 characters',
        updatedAt: 'Last updated: {time}',
        loading: 'Loading…',
      },
      // Section: local capability authorization (intro, default-mode heading, change
      // toasts; {name} is a capability or mode name)
      capability: {
        title: 'Local capabilities',
        intro:
          'These are all the local capabilities SavaWork can use. Turn each one on or off individually; authorization status can be reviewed and revoked at any time, and every change is written to the audit log. Capabilities not listed here cannot be used by the system.',
        defaultMode: 'Default authorization mode',
        capOn: '{name} turned on (change written to audit log)',
        capOff: '{name} turned off (change written to audit log)',
        modeSwitched:
          'Default authorization mode switched to: {name} (change written to audit log)',
      },
      // The 16 local capabilities: keys are capability ids (matching CAPABILITY_META
      // in the shared layer); name/desc per capability, plus a risk confirmation
      // prompt for the two high-risk ones (run-command, local-network).
      caps: {
        'pick-workspace': {
          name: 'Choose workspace folder',
          desc: 'Task workspace and default working directory; read/write limited to the selected folder',
        },
        'pick-files': {
          name: 'Choose / drop files',
          desc: 'Upload files to ask questions or add to the knowledge base',
        },
        'read-workspace': {
          name: 'Read workspace files',
          desc: 'AI reads files in authorized folders to answer',
        },
        'write-workspace': {
          name: 'Write workspace files',
          desc: 'AI writes generated deliverables into authorized folders',
        },
        'run-command': {
          name: 'Run local commands',
          desc: 'AI runs scripts and processes files; off by default, every run is audit-logged',
          risk: 'With local commands enabled, the AI can run scripts on your computer. Turn it on?',
        },
        'local-network': {
          name: 'Access local network',
          desc: 'AI accesses other devices/services on your LAN through this computer (e.g. printers, NAS, local dev services); this does not affect connections to the enterprise server or company models. Off by default',
          risk: 'With local network access enabled, the AI can connect to services on your internal network. Turn it on?',
        },
        notification: {
          name: 'System notifications + badge',
          desc: 'Alerts for approvals and automation results',
        },
        tray: {
          name: 'Stay in tray',
          desc: 'Closing the window minimizes to the tray; notifications keep arriving in the background',
        },
        'auto-launch': {
          name: 'Launch at login',
          desc: 'Start SavaWork automatically when you sign in',
        },
        'global-shortcut': {
          name: 'Global shortcut',
          desc: 'Quickly bring up the window; the shortcut can be changed in Settings',
        },
        'download-export': {
          name: 'Download / export',
          desc: 'Chat exports, usage reports, deliverables',
        },
        'open-external': {
          name: 'Open external links / files',
          desc: 'Links open in the system browser; files open with the default app, and executables are never run directly',
        },
        'clipboard-write': {
          name: 'Clipboard write',
          desc: 'Copy answers; write-only, never reads',
        },
        'clipboard-read': {
          name: 'Clipboard read',
          desc: 'Paste images / files to ask questions',
        },
        microphone: {
          name: 'Microphone',
          desc: 'Voice input; recordings are uploaded to the enterprise server for recognition and deleted afterwards',
        },
        'check-update': {
          name: 'Check for updates',
          desc: 'Configurable update source with signature verification; manual upgrade available (see General settings)',
        },
      },
      // The three default authorization modes (keys matching AUTH_MODES in the shared
      // layer) plus custom; tip is the mode hint with {name} as the current mode,
      // tipCustom is used when the switches match no preset.
      authMode: {
        readonly: {
          name: 'Read only',
          desc: 'Read only = read workspace files only',
        },
        default: {
          name: 'Default permissions',
          desc: 'Default permissions = read + write authorized folders',
        },
        full: {
          name: 'Full access',
          desc: 'Full access = read + write + run commands + network access',
        },
        custom: {
          name: 'Custom authorization',
        },
        tip: 'Current mode: {name}. The switches below are the capabilities this mode actually enables; you can adjust them individually.',
        tipCustom:
          'Custom authorization (individual switches no longer match any of the three presets)',
      },
      // Personal preferences (server-side personal settings): default model and
      // notification switches, at the top of the General section
      personal: {
        title: 'Personal preferences',
        defaultModel: 'My default model',
        defaultModelDesc:
          'New conversations use this model by default; choose Company default to follow the admin-set default',
        followCompanyDefault: 'Company default',
        defaultModelStale: 'Unavailable default model (falls back to company default)',
        defaultModelSaved: 'Default model saved',
        notifyTaskDone: 'Task completion notifications',
        notifyTaskDoneDesc: 'Notify me when automation or long tasks finish',
        notifyApproval: 'Approval result notifications',
        notifyApprovalDesc: 'Notify me when my access requests are reviewed',
        saved: 'Personal preferences saved',
      },
      // Section: general settings (language, working directory, global shortcut,
      // server address, client updates, diagnostics & logs)
      general: {
        title: 'General',
        language: 'Interface language',
        languageDesc: 'Follows the system language by default; Chinese and English are built in',
        followSystem: 'Follow system',
        // Language options are shown in their own language, same in both UI languages
        languageZh: '简体中文',
        languageEn: 'English',
        languageSwitched: 'Language switched',
        workDir: 'Default working directory',
        chooseFolder: 'Choose folder',
        workDirSet: 'Default working directory set to: {dir}',
        shortcut: 'Global shortcut',
        shortcutDesc:
          'Press the key combination in any app to quickly bring up the SavaWork window; enable it under Local capabilities first',
        pressKeys: 'Press a key combination…',
        modify: 'Change',
        shortcutConflict:
          'Shortcut {combo} could not be registered; it may conflict with another app',
        shortcutChanged: 'Global shortcut changed to {combo}',
        serverAddr: 'Enterprise server address',
        serverAddrDesc:
          'Preset by an admin or entered locally; intranet domains and IP:port are supported. Certificates use the enterprise CA and verification stays on',
        enterServerAddr: 'Enter the enterprise server address',
        serverAddrSaved: 'Server address saved; it will connect automatically next launch',
        clientUpdate: 'Client updates',
        currentVersion: 'Current version',
        updateChannel: 'Update channel',
        updateChannelDesc:
          'With an admin, use the intranet update source; without maintenance staff, the vendor public channel can handle upgrades. Updates are never forced, packages are signature-verified, and the enterprise server address is kept after upgrading',
        channelSwitched: 'Update channel switched',
        checkUpdate: 'Check for updates',
        checkUpdateDesc:
          'When a new version is available, you are reminded once each time the app opens; otherwise you are not disturbed',
        checkFailed: 'Update check failed. Check your network or update source settings',
        upToDate: 'You are on the latest version',
        diagnostics: 'Diagnostics & logs',
        sendDiagnostic: 'Send diagnostic report',
        sendDiagnosticDesc:
          'Logs stay on this device by default and are not sent anywhere; only when you click this button are anonymized logs sent to the vendor for troubleshooting',
        diagnosticSent: 'Diagnostic report sent (anonymized)',
        diagnosticNotSent: 'Diagnostic report not sent',
        autoReport: 'Auto-report errors (admin)',
        autoReportDesc:
          'With admin consent, errors are reported automatically; without it, reports can only be sent or exported manually',
        autoReportLabel: 'Auto-report errors',
        autoReportOn: 'Auto-report turned on',
        autoReportOff: 'Auto-report turned off',
        localLogs: 'Local logs',
        localLogsDesc:
          'Kept for the last 30 days with a 100MB total cap; the oldest are deleted automatically when over the limit',
        exportLogs: 'Export logs',
        logsExported: 'Logs exported',
        exportCancelled: 'Export cancelled',
      },
      // Update channel options: keys matching UPDATE_CHANNELS in the shared layer
      updateChannel: {
        intranet: 'Enterprise intranet update source',
        public: 'Vendor public channel',
        off: 'Disable automatic updates (manual upgrade)',
      },
    },
  },
}

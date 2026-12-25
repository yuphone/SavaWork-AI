/**
 * 三个功能页文案片段：「我的申请」「自动化定时任务」「插件 / 连接器 / 技能市场」。
 * 由 i18n/index.ts 统一合并进中英文语言包，本文件只导出片段。
 * 通用词（删除、取消等）走 common.*，不在这里重复定义；
 * 演示数据本身（申请目标、理由、任务名等）不进语言包，状态/频率等枚举
 * 在页面展示时映射到这里的词条，数据里的中文值保持不变。
 */
export default {
  // 简体中文：与原界面文案逐字一致
  'zh-CN': {
    // 我的申请页：标题、说明、表头、空状态与申请状态标签
    applications: {
      title: '我的申请',
      subtitle: '我提交的权限申请及审批进度；批准后在有效期内可查看对应资料。',
      colTarget: '申请查看',
      colReason: '申请理由',
      colTime: '申请时间',
      colStatus: '状态',
      empty: '暂无申请记录',
      // 申请状态枚举（演示数据里的中文状态值展示时映射到这些词条）
      statusPending: '待审批',
      statusApproved: '已批准',
      statusApprovedLong: '已批准 · 长期',
      statusApprovedUntil: '已批准 · 至 {date}',
      statusRejected: '已驳回',
      statusRevoked: '已撤销',
      statusRejectedReason: '已驳回：{reason}',
      allStatus: '全部状态',
      loading: '加载中…',
    },
    // 自动化定时任务页：标题、说明、表头、启停状态、新建弹框与 toast
    automation: {
      title: '自动化定时任务',
      subtitle: '到设定的时间自动执行，结果推送到聊天里，并发系统通知。',
      colTask: '任务',
      colTime: '时间',
      colStatus: '状态',
      colActions: '操作',
      enabled: '已启用',
      paused: '已暂停',
      pause: '暂停',
      enable: '启用',
      empty: '暂无定时任务',
      newTaskButton: '＋ 新建定时任务',
      simulate: '模拟到点推送',
      // 新建定时任务弹框
      newTaskTitle: '新建定时任务',
      taskName: '任务名称',
      taskNamePlaceholder: '如：每日库存检查',
      execTime: '执行时间',
      create: '创建',
      // 执行频率枚举（任务时间文案里的中文频率展示时映射到这些词条）
      freqDaily: '每天',
      freqMonday: '每周一',
      freqFriday: '每周五',
      freqMonthly: '每月1日',
      // 操作反馈 toast 与删除确认框
      taskEnabled: '{name} 已启用',
      taskPaused: '{name} 已暂停',
      deleteConfirm: '删除定时任务「{name}」？',
      deleted: '已删除',
      enterTaskName: '请填写任务名称',
      taskCreated: '定时任务已创建：{name}',
      simulateToast: '🔔 系统通知：定时任务「{name}」已完成',
    },
    // 插件 / 连接器 / 技能市场页：标题、说明、类别、添加按钮与目录条目
    plugins: {
      title: '插件 / 连接器 / 技能市场',
      subtitle: '选择并添加 MCP 连接器与 Skill 技能。',
      kindMcp: 'MCP 连接器',
      kindSkill: 'Skill 技能',
      add: '添加',
      added: '已添加',
      addedToast: '已添加：{name}',
      // 市场目录条目：名称与一句话说明（按条目稳定 id 取词，添加状态也记 id）
      items: {
        wecom: { name: '企业微信', desc: '读取企业微信消息与通讯录' },
        dingtalk: { name: '钉钉', desc: '读取钉钉审批与日程' },
        database: { name: '公司数据库（只读）', desc: '按权限查询公司数据' },
        meetingNotes: { name: '会议纪要整理', desc: '录音转纪要、提取待办' },
        weeklyReport: { name: '周报生成', desc: '汇总一周工作生成周报' },
        ppt: { name: 'PPT 制作', desc: '根据大纲生成幻灯片' },
      },
    },
  },
  // 英文：与中文片段键名严格一一对应
  'en-US': {
    // 我的申请页
    applications: {
      title: 'My applications',
      subtitle:
        'Access requests you submitted and their approval progress; once approved, you can view the material while access is valid.',
      colTarget: 'Requested access',
      colReason: 'Reason',
      colTime: 'Requested at',
      colStatus: 'Status',
      empty: 'No applications yet',
      // 申请状态枚举
      statusPending: 'Pending approval',
      statusApproved: 'Approved',
      statusApprovedLong: 'Approved · Long-term',
      statusApprovedUntil: 'Approved · Until {date}',
      statusRejected: 'Rejected',
      statusRevoked: 'Revoked',
      statusRejectedReason: 'Rejected: {reason}',
      allStatus: 'All statuses',
      loading: 'Loading…',
    },
    // 自动化定时任务页
    automation: {
      title: 'Scheduled automation',
      subtitle:
        'Runs automatically at the set time; results are pushed to chat with a system notification.',
      colTask: 'Task',
      colTime: 'Schedule',
      colStatus: 'Status',
      colActions: 'Actions',
      enabled: 'Enabled',
      paused: 'Paused',
      pause: 'Pause',
      enable: 'Enable',
      empty: 'No scheduled tasks yet',
      newTaskButton: '＋ New scheduled task',
      simulate: 'Simulate scheduled push',
      // 新建定时任务弹框
      newTaskTitle: 'New scheduled task',
      taskName: 'Task name',
      taskNamePlaceholder: 'e.g. Daily inventory check',
      execTime: 'Run time',
      create: 'Create',
      // 执行频率枚举
      freqDaily: 'Daily',
      freqMonday: 'Every Monday',
      freqFriday: 'Every Friday',
      freqMonthly: 'Monthly on the 1st',
      // 操作反馈 toast 与删除确认框
      taskEnabled: '{name} enabled',
      taskPaused: '{name} paused',
      deleteConfirm: 'Delete scheduled task "{name}"?',
      deleted: 'Deleted',
      enterTaskName: 'Please enter a task name',
      taskCreated: 'Scheduled task created: {name}',
      simulateToast: '🔔 System notification: Scheduled task "{name}" completed',
    },
    // 插件 / 连接器 / 技能市场页
    plugins: {
      title: 'Plugins / Connectors / Skills marketplace',
      subtitle: 'Choose and add MCP connectors and Skills.',
      kindMcp: 'MCP connector',
      kindSkill: 'Skill',
      add: 'Add',
      added: 'Added',
      addedToast: 'Added: {name}',
      // 市场目录条目
      items: {
        wecom: { name: 'WeCom', desc: 'Read WeCom messages and contacts' },
        dingtalk: { name: 'DingTalk', desc: 'Read DingTalk approvals and schedules' },
        database: {
          name: 'Company database (read-only)',
          desc: 'Query company data within your access rights',
        },
        meetingNotes: {
          name: 'Meeting notes',
          desc: 'Turn recordings into notes and extract action items',
        },
        weeklyReport: {
          name: 'Weekly report',
          desc: "Summarize the week's work into a weekly report",
        },
        ppt: { name: 'PPT creation', desc: 'Generate slides from an outline' },
      },
    },
  },
}

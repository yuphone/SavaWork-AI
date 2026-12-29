/**
 * 语言包片段：站内通知（侧栏入口在 shell.navNotifications，
 * 本片段是通知页 notifications.*）。
 *
 * 由 i18n/index.ts 统一合并进中英文语言包，本文件只导出片段；
 * zh-CN 与 en-US 键名严格一一对应。通知标题/正文是服务端数据本身，
 * 不进语言包、原样展示；这里只放界面文案与通知类型标签。
 */
export default {
  'zh-CN': {
    // 通知页：标题、说明、筛选、操作按钮、空状态与类型标签
    notifications: {
      title: '通知',
      subtitle: '权限申请、授权变化、任务与系统消息都在这里；点开通知直达相关页面。',
      // 表头：类型、内容、时间、状态与操作
      colType: '类型',
      colContent: '内容',
      colTime: '时间',
      colStatus: '状态与操作',
      // 筛选：全部 / 只看未读
      filterAll: '全部通知',
      filterUnread: '只看未读',
      // 顶部操作：全部标为已读、刷新列表
      markAllRead: '全部标为已读',
      refresh: '刷新',
      // 行内操作：标记已读（未读行）、删除
      markRead: '标为已读',
      // 状态与空状态
      unread: '未读',
      read: '已读',
      empty: '暂无通知',
      emptyUnread: '没有未读通知',
      loading: '加载中…',
      // 操作反馈 toast
      markedAllRead: '已全部标为已读',
      deleted: '通知已删除',
      // 无跳转目标时的提示（系统通知等点开只标记已读）
      noTarget: '这条通知没有可打开的页面，已标为已读',
      // 通知类型标签：与契约 type 枚举一一对应，另含 low_score_review 低分复盘；
      // 未知新类型回落 typeSystem
      typeAccessRequest: '权限申请',
      typeAccessApproved: '申请已批准',
      typeAccessRejected: '申请已驳回',
      typeGrantExpired: '授权到期',
      typeGrantRevoked: '授权被撤销',
      typeAutomationDone: '定时任务完成',
      typeAutomationFailed: '定时任务失败',
      typeTaskDone: '任务完成',
      typePluginDisabled: '插件被停用',
      typeSystem: '系统通知',
      typeLowScoreReview: '低分复盘',
    },
  },
  'en-US': {
    // Notifications page: title, subtitle, filters, actions, empty states and type labels
    notifications: {
      title: 'Notifications',
      subtitle:
        'Access requests, grant changes, task updates and system messages. Open a notification to go straight to the related page.',
      // Table headers: type, content, time, status and actions
      colType: 'Type',
      colContent: 'Content',
      colTime: 'Time',
      colStatus: 'Status & actions',
      // Filter: all / unread only
      filterAll: 'All notifications',
      filterUnread: 'Unread only',
      // Header actions: mark all read, refresh list
      markAllRead: 'Mark all as read',
      refresh: 'Refresh',
      // Row actions: mark read (unread rows), delete
      markRead: 'Mark as read',
      // Status and empty states
      unread: 'Unread',
      read: 'Read',
      empty: 'No notifications yet',
      emptyUnread: 'No unread notifications',
      loading: 'Loading…',
      // Action feedback toasts
      markedAllRead: 'All notifications marked as read',
      deleted: 'Notification deleted',
      // Hint when there is no target page (system notices only get marked read)
      noTarget: 'This notification has no page to open; marked as read',
      // Type labels: one per contract type, plus low_score_review;
      // unknown future types fall back to typeSystem
      typeAccessRequest: 'Access request',
      typeAccessApproved: 'Request approved',
      typeAccessRejected: 'Request rejected',
      typeGrantExpired: 'Grant expired',
      typeGrantRevoked: 'Grant revoked',
      typeAutomationDone: 'Scheduled task done',
      typeAutomationFailed: 'Scheduled task failed',
      typeTaskDone: 'Task done',
      typePluginDisabled: 'Plugin disabled',
      typeSystem: 'System notice',
      typeLowScoreReview: 'Low-score review',
    },
  },
}

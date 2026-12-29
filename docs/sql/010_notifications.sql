-- 随应AI SavaWork 增量 SQL 010：通知域 notifications 表补齐
-- 用途：通知域后端上线（列表/未读角标/已读/删除/SSE 推送，
--       审批、低分复盘、任务完成/失败、授权到期提醒落库）。
-- 背景：notifications 表已在 001_init.sql 建好，字段齐全，
--       本次不加列；只做三件幂等补齐：
--       1) 表不存在时按 001 口径建表（新装环境单独跑本脚本也齐）；
--       2) type 列注释补新增类型 low_score_review 低分待复盘、
--          task_failed 任务失败（类型为 varchar 无枚举约束，
--          新类型写入本身不依赖本脚本，注释只为可读性）；
--       3) 补两个索引：本人未删除未读列表与角标查询、
--          按关联对象去重查询（授权到期巡检防重发）。
-- 幂等：建表 IF NOT EXISTS、改注释 MODIFY 重复执行结果一致、
--       加索引先查 information_schema 不存在才加，可重复执行。
-- 执行前：先备份数据库，确认当前库为 savawork 且 001 已执行。
-- 口径：ID 字符串不透明、时间 UTC 存储 datetime(3)、逻辑删除、
--       来源端标记，与全站口径一致；每表每字段 COMMENT 全覆盖。

-- 通知表：服务端保存加 SSE 推送，未读角标，已读全端同步
CREATE TABLE IF NOT EXISTS notifications (
    -- 主键，不透明字符串 ID，not_ 加 32 位十六进制
    id VARCHAR(36) NOT NULL COMMENT '主键，不透明字符串ID，not_加32位十六进制',
    -- 接收用户 ID，关联 users.id，列表与角标只查本人
    user_id VARCHAR(36) NOT NULL COMMENT '接收用户ID，关联users.id',
    -- 通知类型，枚举见列注释，业务层写入前校验
    type VARCHAR(32) NOT NULL COMMENT '类型：access_request申请/access_approved批准/access_rejected驳回/grant_expired授权到期/grant_revoked授权撤销/automation_done自动化完成/automation_failed自动化失败/task_done任务完成/task_failed任务失败/low_score_review低分待复盘/plugin_disabled插件停用/system系统',
    -- 通知标题，一句话说清发生了什么
    title VARCHAR(300) NOT NULL COMMENT '通知标题',
    -- 通知正文补充说明，出参字段名 body
    content TEXT NULL COMMENT '通知内容，出参body',
    -- 跳转目标类型，如 access_request/conversation/message
    related_type VARCHAR(64) NULL COMMENT '关联对象类型，出参targetType',
    -- 跳转目标标识，点开通知定位对应页面
    related_id VARCHAR(36) NULL COMMENT '关联对象ID，出参targetId',
    -- 已读时间 UTC，NULL 未读，保留首次已读时刻
    read_at DATETIME(3) NULL COMMENT '已读时间UTC，NULL未读',
    -- 创建时间 UTC，列表倒序与 SSE 补推游标依据
    created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
    -- 更新时间 UTC，标记已读与删除时刷新
    updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
    -- 逻辑删除时间，NULL 未删除，非空列表与角标不再出现
    deleted_at DATETIME(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见',
    -- 创建来源端：desktop/web/mobile，后台巡检记 desktop
    created_platform VARCHAR(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
    -- 最后更新来源端：desktop/web/mobile
    updated_platform VARCHAR(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
    -- 主键约束
    PRIMARY KEY (id),
    -- 本人通知按已读与时间查询（001 原有索引）
    KEY idx_noti_user (user_id, read_at, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='通知表：服务端保存加SSE推送，未读角标，已读全端同步';

-- type 列注释补新增类型：表已存在时 MODIFY 只改注释不改数据，
-- 列定义与 001 一致（varchar(32) 非空），重复执行结果一致
ALTER TABLE notifications
    MODIFY COLUMN type VARCHAR(32) NOT NULL
    COMMENT '类型：access_request申请/access_approved批准/access_rejected驳回/grant_expired授权到期/grant_revoked授权撤销/automation_done自动化完成/automation_failed自动化失败/task_done任务完成/task_failed任务失败/low_score_review低分待复盘/plugin_disabled插件停用/system系统';

-- 索引一：本人未删除通知列表与未读角标查询
-- (user_id, deleted_at, read_at, created_at) 覆盖列表倒序、
-- 只看未读与 unread-count 计数，避免回表过滤已删除行。
-- MySQL 8 不支持 ADD INDEX IF NOT EXISTS，先查再加保证幂等。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'notifications'
      AND INDEX_NAME = 'idx_noti_user_unread'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE notifications ADD INDEX idx_noti_user_unread (user_id, deleted_at, read_at, created_at)',
    'SELECT ''idx_noti_user_unread 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引二：按关联对象查通知去重
-- (related_type, related_id, type) 供授权到期巡检批量查
-- 哪些授权已发过 grant_expired 通知，防重复提醒刷屏。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'notifications'
      AND INDEX_NAME = 'idx_noti_related'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE notifications ADD INDEX idx_noti_related (related_type, related_id, type)',
    'SELECT ''idx_noti_related 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 执行后核对（手动运行，应返回 13 行列定义且注释非空）：
-- SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_COMMENT
-- FROM information_schema.COLUMNS
-- WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'notifications'
-- ORDER BY ORDINAL_POSITION;
-- 核对索引（应含主键、idx_noti_user、idx_noti_user_unread、
-- idx_noti_related 共四个索引）：
-- SHOW INDEX FROM notifications;

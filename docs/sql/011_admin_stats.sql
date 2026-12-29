-- 随应AI SavaWork 增量 SQL 011：管理统计查询索引
-- 用途：管理统计后端上线（用量总览、按员工统计、用量导出、
--       低分复盘列表处理、审计查询，契约 admin.yaml 六接口）。
-- 背景：usage_records、low_score_reviews、audit_logs、
--       conversations、messages 表与字段已由 001_init.sql
--       建好，005_chat.sql 已补低分状态/评分快照与用量
--       token 估算列，本次不加表不加列不改数据；
--       只补五个统计查询索引，避免按时间范围聚合全表扫描。
-- 前提：001 与 005 已执行；未执行时先按序执行再跑本脚本。
-- 幂等：加索引先查 information_schema 不存在才加，
--       可重复执行；MySQL 8 不支持 ADD INDEX IF NOT EXISTS。
-- 执行前：先备份数据库，确认当前库为 savawork。
-- 口径：ID 字符串不透明、时间 UTC 存储 datetime(3)、逻辑删除、
--       来源端标记，与全站口径一致；本脚本无新表新字段，
--       每表每字段 COMMENT 沿用 001/005 不变。
-- 回滚：见文件末尾注释，逐个 DROP INDEX 即可，不影响数据。

-- 索引一：messages idx_msg_created_stats
-- 用量总览与按员工统计按时间范围聚合当前分支消息、
-- 平均评分与低分计数，先按创建时间收窄再过滤分支与评分。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'messages'
      AND INDEX_NAME = 'idx_msg_created_stats'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE messages ADD INDEX idx_msg_created_stats (created_at, deleted_at, superseded_at, role, score)',
    'SELECT ''idx_msg_created_stats 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引二：conversations idx_conv_created_stats
-- 总览新建会话数与按员工会话数按创建时间范围聚合，
-- 归属人列供按员工分组。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'conversations'
      AND INDEX_NAME = 'idx_conv_created_stats'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE conversations ADD INDEX idx_conv_created_stats (created_at, deleted_at, owner_user_id)',
    'SELECT ''idx_conv_created_stats 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引三：usage_records idx_usage_created_stats
-- 总 token、按模型与按员工用量按创建时间范围聚合，
-- 用户与模型列供两种分组；001 已有按用户/模型/来源端
-- 的时间索引，本索引补纯时间范围入口。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'usage_records'
      AND INDEX_NAME = 'idx_usage_created_stats'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE usage_records ADD INDEX idx_usage_created_stats (created_at, deleted_at, user_id, model_id)',
    'SELECT ''idx_usage_created_stats 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引四：audit_logs idx_audit_created_platform
-- 审计列表按操作时间倒序分页与按来源端筛选，
-- 001 已有按操作人/动作的时间索引，本索引补无筛选
-- 与来源端筛选的时间入口。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'audit_logs'
      AND INDEX_NAME = 'idx_audit_created_platform'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE audit_logs ADD INDEX idx_audit_created_platform (created_at, platform)',
    'SELECT ''idx_audit_created_platform 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引五：low_score_reviews idx_lsr_status_reviewed
-- 已复盘列表按状态过滤后按处理时间倒序，
-- 005 已有 (status, created_at) 供待复盘，本索引补处理序。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'low_score_reviews'
      AND INDEX_NAME = 'idx_lsr_status_reviewed'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE low_score_reviews ADD INDEX idx_lsr_status_reviewed (status, reviewed_at)',
    'SELECT ''idx_lsr_status_reviewed 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 执行后核对（手动运行，应返回 5 行五个新索引）：
-- SELECT TABLE_NAME, INDEX_NAME, GROUP_CONCAT(COLUMN_NAME
--        ORDER BY SEQ_IN_INDEX) AS columns_in_index
-- FROM information_schema.STATISTICS
-- WHERE TABLE_SCHEMA = DATABASE()
--   AND INDEX_NAME IN ('idx_msg_created_stats',
--       'idx_conv_created_stats', 'idx_usage_created_stats',
--       'idx_audit_created_platform', 'idx_lsr_status_reviewed')
-- GROUP BY TABLE_NAME, INDEX_NAME
-- ORDER BY TABLE_NAME, INDEX_NAME;
--
-- 回滚（需要时手动逐条执行，只删索引不删数据）：
-- ALTER TABLE messages DROP INDEX idx_msg_created_stats;
-- ALTER TABLE conversations DROP INDEX idx_conv_created_stats;
-- ALTER TABLE usage_records DROP INDEX idx_usage_created_stats;
-- ALTER TABLE audit_logs DROP INDEX idx_audit_created_platform;
-- ALTER TABLE low_score_reviews DROP INDEX idx_lsr_status_reviewed;

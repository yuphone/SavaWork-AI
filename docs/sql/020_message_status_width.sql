-- 随应AI SavaWork 增量 SQL 020：messages.status 加宽
-- 待确认状态 waiting_confirmation 共 20 字符，旧 varchar(16)
-- 写入报错（2026-12-29 Excel 技能确认实测）。加宽到 32，
-- 与 conversations.task_status（017）一致。可重复执行。
ALTER TABLE messages
  MODIFY COLUMN status varchar(32) NOT NULL COMMENT '消息状态：generating/completed/stopped/failed/waiting_confirmation';
SELECT COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'messages'
  AND COLUMN_NAME = 'status';

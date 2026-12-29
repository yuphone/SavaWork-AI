-- 随应AI SavaWork 增量 SQL 017：任务状态字段加宽
--
-- 变更原因：2026-12-28 自动化立即运行实测，路由进入
-- waiting_confirmation 待确认状态时写 conversations.task_status
-- 报错 Data too long：该状态值共 20 字符，005 建字段时
-- 只给了 varchar(16)。本增量把字段加宽到 varchar(32)，
-- 与 server/app/modules/chat/models.py 的 String(32) 一致。
--
-- 执行口径：本地 Mac 先写好并提交 Git，服务器 git pull
-- 后执行，不直接在服务器改文件。可重复执行：重复执行
-- 只是把同一字段定义再写一次，结果不变。
-- 回滚：确认无 waiting_confirmation 数据后可改回
-- varchar(16)，但不建议，待确认是合法任务状态。

-- 一、加宽任务状态字段，注释与 005 原定义一致
ALTER TABLE conversations
  MODIFY COLUMN task_status varchar(32) NULL
    COMMENT '任务状态：pending待处理/running处理中/waiting_confirmation待确认/completed已完成/failed失败，聊天会话为NULL';

-- 二、验证：应返回一行，类型 varchar(32)
SELECT
  COLUMN_NAME,
  COLUMN_TYPE,
  COLUMN_COMMENT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = 'conversations'
  AND COLUMN_NAME = 'task_status';

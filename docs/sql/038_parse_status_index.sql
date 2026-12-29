-- 增量 SQL 038：入库任务表补按版本取最新任务复合索引
-- 背景：parse-status 按 document_version_id + task_type 过滤、
-- deleted_at IS NULL、created_at 倒序取最新一条；原表只有
-- idx_it_status(status, created_at) 与 idx_it_doc(document_id, task_type)，
-- 无版本维度索引，排序需 filesort，叠加 result_manifest 大 JSON
-- 全字段查询触发 Out of sort memory（1038）。
-- 本索引让过滤与倒序都走索引；代码侧已改为只查三列 LIMIT 1，
-- 双保险。索引列说明：
--   document_version_id 资料版本ID，parse-status 主过滤条件
--   task_type           任务类型，固定 parse
--   deleted_at          逻辑删除时间，NULL 未删除
--   created_at          创建时间，倒序取最新一条
-- 幂等：先查 information_schema，已存在则跳过，可重复执行。
SET @idx_exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'ingestion_tasks'
    AND INDEX_NAME = 'idx_it_version_type_created'
);
SET @ddl := IF(@idx_exists = 0,
  'ALTER TABLE ingestion_tasks ADD KEY idx_it_version_type_created (document_version_id, task_type, deleted_at, created_at)',
  'SELECT ''idx_it_version_type_created 已存在，跳过'' AS message');
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
-- 验证：应看到该索引四列，Seq_in_index 依次 1/2/3/4
SELECT INDEX_NAME, SEQ_IN_INDEX, COLUMN_NAME
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = 'ingestion_tasks'
  AND INDEX_NAME = 'idx_it_version_type_created'
ORDER BY SEQ_IN_INDEX;

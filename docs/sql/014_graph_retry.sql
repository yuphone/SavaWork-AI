-- =====================================================================
-- 随应AI SavaWork 增量 SQL 014：图抽取失败分类与重试退避
-- =====================================================================
-- 变更原因：存量图抽取 12302 done、1677 failed（2026-12-28 实测），
-- 旧口径 failed 无分类、无尝试上限、无退避，worker 会无限重试
-- 打爆模型；拆块一半失败还会整块标记 failed 放大失败数。
-- 本增量加尝试次数、失败分类代码、下次重试时间三列，代码按
-- 分类退避重试、达到上限停在 failed，分类可分组统计定位根因。
-- 执行：本地提交推送后腾讯云 git pull 再执行（先备份）：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/014_graph_retry.sql
-- 幂等：加列加索引先查 information_schema，重复执行不重置计数。
-- 回滚：末尾注释语句，执行前备份。
-- =====================================================================
USE savawork;
SET NAMES utf8mb4;
DROP PROCEDURE IF EXISTS _savawork_014_add_column;
DELIMITER $$
CREATE PROCEDURE _savawork_014_add_column(
  IN p_table_name varchar(64), IN p_column_name varchar(64), IN p_definition text
)
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table_name
      AND COLUMN_NAME = p_column_name) THEN
    SET @savawork_014_sql = CONCAT('ALTER TABLE `', p_table_name,
      '` ADD COLUMN `', p_column_name, '` ', p_definition);
    PREPARE savawork_014_stmt FROM @savawork_014_sql;
    EXECUTE savawork_014_stmt;
    DEALLOCATE PREPARE savawork_014_stmt;
  END IF;
END$$
DELIMITER ;
DROP PROCEDURE IF EXISTS _savawork_014_add_index;
DELIMITER $$
CREATE PROCEDURE _savawork_014_add_index(
  IN p_table_name varchar(64), IN p_index_name varchar(64), IN p_definition text
)
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table_name
      AND INDEX_NAME = p_index_name) THEN
    SET @savawork_014_sql = CONCAT('ALTER TABLE `', p_table_name, '` ADD ', p_definition);
    PREPARE savawork_014_stmt FROM @savawork_014_sql;
    EXECUTE savawork_014_stmt;
    DEALLOCATE PREPARE savawork_014_stmt;
  END IF;
END$$
DELIMITER ;
-- document_elements 图抽取重试字段
CALL _savawork_014_add_column('document_elements','graph_attempt_count',
  'int NOT NULL DEFAULT 0 COMMENT ''图抽取已尝试次数，达到GRAPH_EXTRACT_MAX_ATTEMPTS停在failed不再重试'' AFTER graph_relation_count');
CALL _savawork_014_add_column('document_elements','graph_error_code',
  'varchar(32) NULL COMMENT ''图抽取失败分类：OUTPUT_PARSE输出解析/MODEL_TIMEOUT超时/MODEL_UNAVAILABLE连接失败/MODEL_AUTH鉴权/MODEL_TOO_LARGE块太大/GRAPH_WRITE写图/UNKNOWN未知'' AFTER graph_attempt_count');
CALL _savawork_014_add_column('document_elements','graph_next_retry_at',
  'datetime(3) NULL COMMENT ''图抽取下次可重试时间UTC，退避未到worker不领取'' AFTER graph_error_code');
CALL _savawork_014_add_index('document_elements','idx_de_graph_retry',
  'KEY idx_de_graph_retry (graph_status, graph_attempt_count, graph_next_retry_at)');
-- 存量 failed 旧口径无分类无计数：保持 failed，尝试次数从 0 起
-- 按新口径缩小合并块退避重试，旧 graph_error 保留供对照
UPDATE document_elements
SET graph_attempt_count = 0, graph_next_retry_at = NULL
WHERE graph_status = 'failed' AND deleted_at IS NULL
  AND graph_error_code IS NULL;
DROP PROCEDURE IF EXISTS _savawork_014_add_column;
DROP PROCEDURE IF EXISTS _savawork_014_add_index;
-- 验证：
--   SHOW FULL COLUMNS FROM document_elements LIKE 'graph%';
--   SELECT graph_status, COUNT(*) FROM document_elements WHERE deleted_at IS NULL GROUP BY graph_status;
--   SELECT graph_error_code, graph_attempt_count, COUNT(*) FROM document_elements
--     WHERE graph_status='failed' AND deleted_at IS NULL
--     GROUP BY graph_error_code, graph_attempt_count;
--   SELECT LEFT(graph_error, 80) AS err, COUNT(*) FROM document_elements
--     WHERE graph_status='failed' AND deleted_at IS NULL
--     GROUP BY err ORDER BY COUNT(*) DESC LIMIT 20;
-- 回滚（手动，执行前备份）：
--   ALTER TABLE document_elements DROP INDEX idx_de_graph_retry,
--     DROP COLUMN graph_next_retry_at, DROP COLUMN graph_error_code,
--     DROP COLUMN graph_attempt_count;

-- =====================================================================
-- 随应AI SavaWork 增量 SQL 008：图谱抽取状态
-- =====================================================================
-- 变更原因：图谱八项拍板全 A（docs/serve/graph-plan.md 第十一节）：
-- documents/document_elements 加 graph_* 状态字段，存量 ready
-- 资料默认 pending，图抽取 worker 后台全量串行抽取。
-- 图本体存 Neo4j（docs/serve/run-neo4j-deploy.md），MySQL 只存状态。
-- 执行：本地提交推送后腾讯云 git pull 再执行：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/008_graph.sql
-- 幂等：加列加索引先查 information_schema，重复执行不重置 done。
-- 回滚：末尾注释语句，执行前备份。
-- =====================================================================
USE savawork;
SET NAMES utf8mb4;
DROP PROCEDURE IF EXISTS _savawork_008_add_column;
DELIMITER $$
CREATE PROCEDURE _savawork_008_add_column(
  IN p_table_name varchar(64), IN p_column_name varchar(64), IN p_definition text
)
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table_name
      AND COLUMN_NAME = p_column_name) THEN
    SET @savawork_008_sql = CONCAT('ALTER TABLE `', p_table_name,
      '` ADD COLUMN `', p_column_name, '` ', p_definition);
    PREPARE savawork_008_stmt FROM @savawork_008_sql;
    EXECUTE savawork_008_stmt;
    DEALLOCATE PREPARE savawork_008_stmt;
  END IF;
END$$
DELIMITER ;
DROP PROCEDURE IF EXISTS _savawork_008_add_index;
DELIMITER $$
CREATE PROCEDURE _savawork_008_add_index(
  IN p_table_name varchar(64), IN p_index_name varchar(64), IN p_definition text
)
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table_name
      AND INDEX_NAME = p_index_name) THEN
    SET @savawork_008_sql = CONCAT('ALTER TABLE `', p_table_name, '` ADD ', p_definition);
    PREPARE savawork_008_stmt FROM @savawork_008_sql;
    EXECUTE savawork_008_stmt;
    DEALLOCATE PREPARE savawork_008_stmt;
  END IF;
END$$
DELIMITER ;
-- documents 图谱汇总徽标字段
CALL _savawork_008_add_column('documents','graph_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''图谱状态：pending待抽取/extracting抽取中/done已完成/failed抽取失败，存量ready默认pending后台全量抽取'' AFTER index_total_count');
CALL _savawork_008_add_column('documents','graph_done_count',
  'int NOT NULL DEFAULT 0 COMMENT ''图谱已完成元素数，与graph_total_count组成徽标'' AFTER graph_status');
CALL _savawork_008_add_column('documents','graph_total_count',
  'int NOT NULL DEFAULT 0 COMMENT ''需图抽取元素总数，worker领取时按当前版本确定'' AFTER graph_done_count');
CALL _savawork_008_add_index('documents','idx_doc_graph',
  'KEY idx_doc_graph (graph_status, status, deleted_at)');
-- document_elements 图抽取状态字段
CALL _savawork_008_add_column('document_elements','graph_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''图抽取状态：pending待抽取/extracting抽取中/done已完成/failed抽取失败，图本体存Neo4j'' AFTER indexed_at');
CALL _savawork_008_add_column('document_elements','graph_model',
  'varchar(200) NULL COMMENT ''抽取所用公司指定大模型标识'' AFTER graph_status');
CALL _savawork_008_add_column('document_elements','graph_schema_version',
  'varchar(32) NULL COMMENT ''抽取Schema版本，升级按版本重抽'' AFTER graph_model');
CALL _savawork_008_add_column('document_elements','graph_error',
  'text NULL COMMENT ''图抽取失败原因，不存供应商原始响应'' AFTER graph_schema_version');
CALL _savawork_008_add_column('document_elements','graph_extracted_at',
  'datetime(3) NULL COMMENT ''图抽取完成时间UTC'' AFTER graph_error');
CALL _savawork_008_add_column('document_elements','graph_entity_count',
  'int NOT NULL DEFAULT 0 COMMENT ''本元素抽出实体数'' AFTER graph_extracted_at');
CALL _savawork_008_add_column('document_elements','graph_relation_count',
  'int NOT NULL DEFAULT 0 COMMENT ''本元素抽出关系数'' AFTER graph_entity_count');
CALL _savawork_008_add_index('document_elements','idx_de_graph',
  'KEY idx_de_graph (graph_status, document_id, deleted_at)');
-- 存量兜底空状态，不重置 done
UPDATE documents SET graph_status='pending' WHERE graph_status='' AND deleted_at IS NULL;
UPDATE document_elements SET graph_status='pending' WHERE graph_status='' AND deleted_at IS NULL;
DROP PROCEDURE IF EXISTS _savawork_008_add_column;
DROP PROCEDURE IF EXISTS _savawork_008_add_index;
-- 验证：
--   SHOW FULL COLUMNS FROM documents LIKE 'graph%';
--   SHOW FULL COLUMNS FROM document_elements LIKE 'graph%';
--   SELECT graph_status, COUNT(*) FROM documents WHERE deleted_at IS NULL GROUP BY graph_status;
--   SELECT graph_status, COUNT(*) FROM document_elements WHERE deleted_at IS NULL GROUP BY graph_status;
-- 回滚（手动，执行前备份）：
--   ALTER TABLE documents DROP INDEX idx_doc_graph, DROP COLUMN graph_total_count,
--     DROP COLUMN graph_done_count, DROP COLUMN graph_status;
--   ALTER TABLE document_elements DROP INDEX idx_de_graph, DROP COLUMN graph_relation_count,
--     DROP COLUMN graph_entity_count, DROP COLUMN graph_extracted_at, DROP COLUMN graph_error,
--     DROP COLUMN graph_schema_version, DROP COLUMN graph_model, DROP COLUMN graph_status;

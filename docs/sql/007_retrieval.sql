-- =====================================================================
-- 随应AI SavaWork 增量 SQL 007：知识库检索接入（向量索引状态）
-- =====================================================================
-- 变更原因：知识库检索接入（docs/serve/retrieval-plan.md）写代码前
-- 补齐向量化索引状态字段，与 006 摘要状态同表同口径：
--   1. document_elements 加 index_status / index_model / index_error /
--      indexed_at，能查出每个元素是否已向量化、用哪个向量模型向量化、
--      何时完成、失败原因，支撑全量重建与换向量模型迁移；
--   2. documents 加 index_status / index_done_count /
--      index_total_count，资料库列表直接读本表显示索引徽标，
--      不逐份聚合元素表，与摘要进度徽标同口径。
-- 向量本体不进 MySQL：元素向量存 Milvus（部署见
-- docs/serve/run-milvus-deploy.md），MySQL 只存索引状态与进度。
-- 重排序模型登记走模型域 modelType=reranker（契约
-- docs/api/paths/models.yaml），模型表类型列为字符串、无需本文件改表。
-- 执行方式：本地 Mac 写好并提交 Git、推送后，服务器 git pull 再执行：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/007_retrieval.sql
-- 本文件只是待评审增量，评审确认前不要在服务器执行；执行步骤与核对
-- 查询见 docs/serve/run-retrieval-sql.md。
-- 可重复执行（幂等）：加列、加索引先查 information_schema，列或索引
-- 已存在则跳过；存量修正只兜底空值、不重置已完成状态，重复执行
-- 结果一致，不会把已索引完成的 done 改回 pending。
-- 存量口径：新增列默认值即 pending / 0，存量已 ready 资料与已有
-- 元素自动落为 index_status=pending、计数为 0，等向量化 worker
-- 上线后自动排队全量补一轮，不用人工逐份触发；总数
-- （index_total_count）待 worker 领取时按当前版本元素数确定。
-- 未 ready（待解析/处理中/失败）资料同样默认 pending，但 worker
-- 只处理 ready 资料，解析完成转 ready 后自然进入索引队列。
-- 回滚说明：文件末尾给出注释掉的回滚语句。回滚会删除本文件新增列与
-- 索引，已写入的索引状态、进度计数、模型标识与失败原因会丢失；
-- Milvus 中已写入的向量不受影响，但失去 MySQL 侧状态对照。执行
-- 回滚前必须备份并确认无业务数据依赖。
-- =====================================================================

USE savawork;
SET NAMES utf8mb4;

-- ---------------------------------------------------------------------
-- 辅助存储过程：列不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_007_add_column;
DELIMITER $$
CREATE PROCEDURE _savawork_007_add_column(
  -- p_table_name 目标表名，p_column_name 目标列名，p_definition 列定义
  IN p_table_name varchar(64),
  IN p_column_name varchar(64),
  IN p_definition text
)
BEGIN
  -- 先查列是否存在，不存在才执行动态加列语句
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = p_table_name
      AND COLUMN_NAME = p_column_name
  ) THEN
    SET @savawork_007_sql = CONCAT(
      'ALTER TABLE `', p_table_name, '` ADD COLUMN `', p_column_name, '` ', p_definition
    );
    PREPARE savawork_007_stmt FROM @savawork_007_sql;
    EXECUTE savawork_007_stmt;
    DEALLOCATE PREPARE savawork_007_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 辅助存储过程：索引不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_007_add_index;
DELIMITER $$
CREATE PROCEDURE _savawork_007_add_index(
  -- p_table_name 目标表名，p_index_name 目标索引名，p_definition 索引定义
  IN p_table_name varchar(64),
  IN p_index_name varchar(64),
  IN p_definition text
)
BEGIN
  -- 先查索引是否存在，不存在才执行动态加索引语句
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = p_table_name
      AND INDEX_NAME = p_index_name
  ) THEN
    SET @savawork_007_sql = CONCAT('ALTER TABLE `', p_table_name, '` ADD ', p_definition);
    PREPARE savawork_007_stmt FROM @savawork_007_sql;
    EXECUTE savawork_007_stmt;
    DEALLOCATE PREPARE savawork_007_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 第一步：documents 补当前版本向量索引汇总字段
-- 资料库列表直接读本表显示索引徽标，不逐份聚合元素表；
-- 与 006 摘要状态字段相邻，口径一致
-- ---------------------------------------------------------------------
CALL _savawork_007_add_column('documents', 'index_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''向量索引状态：pending待索引/indexing索引中/done已完成/failed索引失败，ready后后台异步向量化，存量ready资料默认pending等worker补一轮'' AFTER parsed_at');
CALL _savawork_007_add_column('documents', 'index_done_count',
  'int NOT NULL DEFAULT 0 COMMENT ''向量索引已完成元素数，与index_total_count组成索引中x/y徽标'' AFTER index_status');
CALL _savawork_007_add_column('documents', 'index_total_count',
  'int NOT NULL DEFAULT 0 COMMENT ''需向量化元素总数，worker领取时按当前版本元素数确定，未领取为0'' AFTER index_done_count');

-- 资料列表按索引状态筛选与巡检索引积压走索引
CALL _savawork_007_add_index('documents', 'idx_doc_index',
  'KEY idx_doc_index (index_status, status, deleted_at)');

-- ---------------------------------------------------------------------
-- 第二步：document_elements 补向量索引状态字段
-- 元素表已在 001 建好、006 补摘要状态；本步补向量化队列与
-- 换模型迁移所需字段，与摘要状态字段相邻，口径一致
-- ---------------------------------------------------------------------
CALL _savawork_007_add_column('document_elements', 'index_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''向量索引状态：pending待索引/indexing索引中/done已完成/failed索引失败，向量本体存Milvus，本表只存状态'' AFTER summarized_at');
CALL _savawork_007_add_column('document_elements', 'index_model',
  'varchar(200) NULL COMMENT ''向量化所用向量模型标识，公司指定embedding模型生成，换模型可按此全量重建'' AFTER index_status');
CALL _savawork_007_add_column('document_elements', 'index_error',
  'text NULL COMMENT ''向量索引失败原因，index_status=failed时有，不存供应商原始响应'' AFTER index_model');
CALL _savawork_007_add_column('document_elements', 'indexed_at',
  'datetime(3) NULL COMMENT ''向量索引完成时间UTC，未索引完成为NULL'' AFTER index_error');

-- 向量化队列按状态捞待索引元素，走索引不扫全表
CALL _savawork_007_add_index('document_elements', 'idx_de_index',
  'KEY idx_de_index (index_status, document_id, deleted_at)');

-- ---------------------------------------------------------------------
-- 第三步：存量数据修正（重复执行结果一致）
-- 存量已 ready 资料与已有元素靠新增列默认值即落为 pending / 0，
-- 等向量化 worker 上线后自动排队补一轮（不用人工逐份），本步不
-- 再批量改写。以下两条只兜底早期口径可能写入的空状态：只修正
-- index_status 为空串的行，已 indexing / done / failed 的行一律
-- 不动，重复执行本文件不会把已索引完成的 done 改回 pending。
-- ---------------------------------------------------------------------
UPDATE documents
SET index_status = 'pending'
WHERE index_status = ''
  AND deleted_at IS NULL;

UPDATE document_elements
SET index_status = 'pending'
WHERE index_status = ''
  AND deleted_at IS NULL;

-- ---------------------------------------------------------------------
-- 第四步：清理辅助存储过程
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_007_add_column;
DROP PROCEDURE IF EXISTS _savawork_007_add_index;

-- ---------------------------------------------------------------------
-- 验证：执行后核对新增列与索引（详见 docs/serve/run-retrieval-sql.md）
--   SHOW FULL COLUMNS FROM documents LIKE 'index%';
--   SHOW FULL COLUMNS FROM document_elements LIKE 'index%';
--   SHOW INDEX FROM documents;
--   SHOW INDEX FROM document_elements;
--   SELECT index_status, COUNT(*) AS cnt FROM documents
--     WHERE deleted_at IS NULL GROUP BY index_status;
--   SELECT index_status, COUNT(*) AS cnt FROM document_elements
--     WHERE deleted_at IS NULL GROUP BY index_status;
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行；执行前必须备份）：
--   ALTER TABLE documents DROP INDEX idx_doc_index,
--     DROP COLUMN index_total_count, DROP COLUMN index_done_count,
--     DROP COLUMN index_status;
--   ALTER TABLE document_elements DROP INDEX idx_de_index,
--     DROP COLUMN indexed_at, DROP COLUMN index_error,
--     DROP COLUMN index_model, DROP COLUMN index_status;
-- ---------------------------------------------------------------------

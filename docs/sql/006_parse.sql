-- =====================================================================
-- 随应AI SavaWork 增量 SQL 006：MinerU 解析对接（元素摘要与任务字段）
-- =====================================================================
-- 变更原因：MinerU 独立解析服务与主服务对接四项拍板（2026-12-26）后，
-- 写代码前补齐数据库字段，依据 docs/serve/mineru-integration-plan.md
-- 与 docs/api/paths/knowledge.yaml、docs/api/internal/parse-service.yaml：
--   1. 结果包短期下载地址主服务自取、Range 断点续传（地址不落库，
--      只存结果包清单与哈希供校验）；
--   2. 图片/表格摘要先 ready 后台异步补，资料与元素都带摘要状态与
--      进度计数，资料库徽标与问答不完整提示以此为准；
--   3. 开发期开发机 CPU 小文件联调，字段与部署跑法无关；
--   4. 本期建元素表落库：document_elements 与 ingestion_tasks 已在
--      001_init.sql 建好，本文件不重建，只补解析对接缺失字段与索引。
-- 复用原则：不新建资料、版本、元素、任务主表；图片原件走 files 表
-- （category=element），向量后续走 Milvus，都不进本文件。
-- 执行方式：本地 Mac 写好并提交 Git、推送后，服务器 git pull 再执行：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/006_parse.sql
-- 本文件只是待评审增量，评审确认前不要在服务器执行；执行步骤与核对
-- 查询见 docs/serve/run-parse-sql.md。
-- 可重复执行：加列、加索引先查 information_schema；MODIFY 与数据
-- 修正重复执行结果一致。
-- 回滚说明：文件末尾给出注释掉的回滚语句。回滚会删除本文件新增列与
-- 索引，已写入的摘要状态、进度计数、档位与任务明细会丢失；执行回滚
-- 前必须备份并确认无业务数据依赖。
-- 容量与分区预留：元素表查询一律按 document_id / id 走索引点查，
-- 图片只存 files 引用不存 BLOB；资料量到十万份、元素数千万行时，
-- 按 document_id 哈希分区或分表，旧版本元素定期归档清理。本文件
-- 索引均以 document_id 或状态打头，分区时可直接沿用。
-- =====================================================================

USE savawork;
SET NAMES utf8mb4;

-- ---------------------------------------------------------------------
-- 辅助存储过程：列不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_006_add_column;
DELIMITER $$
CREATE PROCEDURE _savawork_006_add_column(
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
    SET @savawork_006_sql = CONCAT(
      'ALTER TABLE `', p_table_name, '` ADD COLUMN `', p_column_name, '` ', p_definition
    );
    PREPARE savawork_006_stmt FROM @savawork_006_sql;
    EXECUTE savawork_006_stmt;
    DEALLOCATE PREPARE savawork_006_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 辅助存储过程：索引不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_006_add_index;
DELIMITER $$
CREATE PROCEDURE _savawork_006_add_index(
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
    SET @savawork_006_sql = CONCAT('ALTER TABLE `', p_table_name, '` ADD ', p_definition);
    PREPARE savawork_006_stmt FROM @savawork_006_sql;
    EXECUTE savawork_006_stmt;
    DEALLOCATE PREPARE savawork_006_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 第一步：documents 补当前版本解析与摘要汇总字段
-- 资料库列表直接读本表显示状态徽标，不逐份聚合元素表
-- ---------------------------------------------------------------------
CALL _savawork_006_add_column('documents', 'failure_code',
  'varchar(64) NULL COMMENT ''解析失败代码共十项：FILE_CORRUPTED/FILE_ENCRYPTED/FORMAT_UNSUPPORTED/FILE_TOO_LARGE/PAGE_LIMIT_EXCEEDED不可重试，PARSE_TIMEOUT/PARSE_SERVICE_UNAVAILABLE/DOWNLOAD_FAILED/RESOURCE_EXHAUSTED/UNKNOWN_INTERNAL可重试，status=failed时有'' AFTER process_error');
CALL _savawork_006_add_column('documents', 'parse_tier',
  'varchar(16) NULL COMMENT ''当前版本实际解析档位：flash快速/basic基础/standard标准，TXT与Markdown原生解析为flash'' AFTER failure_code');
CALL _savawork_006_add_column('documents', 'page_count',
  'int NULL COMMENT ''当前版本解析出页数，无分页格式为0，未解析完成为NULL'' AFTER parse_tier');
CALL _savawork_006_add_column('documents', 'element_count',
  'int NULL COMMENT ''当前版本解析元素总数，含标题段落表格图片公式，未解析完成为NULL'' AFTER page_count');
CALL _savawork_006_add_column('documents', 'summary_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''图片表格摘要状态：pending待生成/generating生成中/done已完成/failed生成失败，ready后后台异步补'' AFTER element_count');
CALL _savawork_006_add_column('documents', 'summary_done_count',
  'int NOT NULL DEFAULT 0 COMMENT ''摘要已完成元素数，与summary_total_count组成摘要生成中x/y徽标'' AFTER summary_status');
CALL _savawork_006_add_column('documents', 'summary_total_count',
  'int NOT NULL DEFAULT 0 COMMENT ''需生成摘要元素总数，图片加表格，解析完成后确定，无图片表格为0'' AFTER summary_done_count');
CALL _savawork_006_add_column('documents', 'parsed_at',
  'datetime(3) NULL COMMENT ''当前版本解析完成时间UTC，未解析完成为NULL'' AFTER summary_total_count');

-- 资料列表按摘要状态筛选与巡检摘要积压走索引
CALL _savawork_006_add_index('documents', 'idx_doc_summary',
  'KEY idx_doc_summary (summary_status, status, deleted_at)');

-- ---------------------------------------------------------------------
-- 第二步：document_versions 补每版本解析与摘要字段
-- 旧版本保留自己的档位页数与摘要进度，更新版本不覆盖旧版记录
-- 解析完成时间沿用既有 processed_at，不再重复加列
-- ---------------------------------------------------------------------
CALL _savawork_006_add_column('document_versions', 'failure_code',
  'varchar(64) NULL COMMENT ''本版本解析失败代码，口径同documents.failure_code，status=failed时有'' AFTER process_error');
CALL _savawork_006_add_column('document_versions', 'parse_tier',
  'varchar(16) NULL COMMENT ''本版本实际解析档位：flash快速/basic基础/standard标准'' AFTER failure_code');
CALL _savawork_006_add_column('document_versions', 'page_count',
  'int NULL COMMENT ''本版本解析出页数，无分页格式为0，未解析完成为NULL'' AFTER parse_tier');
CALL _savawork_006_add_column('document_versions', 'element_count',
  'int NULL COMMENT ''本版本解析元素总数，未解析完成为NULL'' AFTER page_count');
CALL _savawork_006_add_column('document_versions', 'summary_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''本版本图片表格摘要状态：pending待生成/generating生成中/done已完成/failed生成失败'' AFTER element_count');
CALL _savawork_006_add_column('document_versions', 'summary_done_count',
  'int NOT NULL DEFAULT 0 COMMENT ''本版本摘要已完成元素数'' AFTER summary_status');
CALL _savawork_006_add_column('document_versions', 'summary_total_count',
  'int NOT NULL DEFAULT 0 COMMENT ''本版本需生成摘要元素总数，图片加表格'' AFTER summary_done_count');
CALL _savawork_006_add_column('document_versions', 'content_hash',
  'varchar(64) NULL COMMENT ''本版本原文件内容哈希SHA-256，回推核对防串包与去重'' AFTER summary_total_count');

-- ---------------------------------------------------------------------
-- 第三步：document_elements 补图注、摘要状态与内容哈希
-- 元素表已在 001 建好：正文、摘要、原件 files 引用、版面坐标齐全；
-- 本步补异步摘要队列与哈希复用所需字段
-- ---------------------------------------------------------------------
CALL _savawork_006_add_column('document_elements', 'element_key',
  'varchar(100) NULL COMMENT ''元素在所属版本内稳定编号，如e000123，整批换版与引用定位用'' AFTER sort_order');
CALL _savawork_006_add_column('document_elements', 'heading_level',
  'int NULL COMMENT ''标题层级，element_type=heading时有，1为一级标题'' AFTER element_key');
CALL _savawork_006_add_column('document_elements', 'caption',
  'text NULL COMMENT ''图注或表题原文，空泛图注不单独作检索依据，与摘要配合使用'' AFTER content');
CALL _savawork_006_add_column('document_elements', 'file_ref',
  'varchar(500) NULL COMMENT ''结果包内相对路径，如images/img_001.png，落files表后以file_id为准'' AFTER file_id');
CALL _savawork_006_add_column('document_elements', 'row_count',
  'int NULL COMMENT ''表格行数，element_type=table时有'' AFTER file_ref');
CALL _savawork_006_add_column('document_elements', 'column_count',
  'int NULL COMMENT ''表格列数，element_type=table时有'' AFTER row_count');
CALL _savawork_006_add_column('document_elements', 'content_hash',
  'varchar(64) NULL COMMENT ''元素内容哈希SHA-256，文件更新未改元素按哈希复用旧摘要不重复花模型费用'' AFTER column_count');
CALL _savawork_006_add_column('document_elements', 'summary_status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''摘要状态：pending待生成/generating生成中/done已完成/failed生成失败，正文标题等不需摘要元素直接done'' AFTER summary');
CALL _savawork_006_add_column('document_elements', 'summary_model',
  'varchar(200) NULL COMMENT ''生成摘要所用模型标识，公司指定模型生成，换模型可按此重跑'' AFTER summary_status');
CALL _savawork_006_add_column('document_elements', 'summary_error',
  'text NULL COMMENT ''摘要生成失败原因，summary_status=failed时有，不存供应商原始响应'' AFTER summary_model');
CALL _savawork_006_add_column('document_elements', 'summarized_at',
  'datetime(3) NULL COMMENT ''摘要生成完成时间UTC'' AFTER summary_error');

-- 元素类型注释补公式与列表，与解析结果 structured_content 口径一致
ALTER TABLE document_elements
  MODIFY COLUMN element_type varchar(16) NOT NULL
    COMMENT '元素类型：heading标题/text正文/table表格/image图片/formula公式/list列表';

-- 摘要队列按状态捞待生成元素、哈希复用按内容哈希查旧摘要、
-- 引用定位按资料加页码加顺序查，均走索引不扫全表
CALL _savawork_006_add_index('document_elements', 'idx_de_summary',
  'KEY idx_de_summary (summary_status, document_id, deleted_at)');
CALL _savawork_006_add_index('document_elements', 'idx_de_hash',
  'KEY idx_de_hash (content_hash)');
CALL _savawork_006_add_index('document_elements', 'idx_de_doc_page',
  'KEY idx_de_doc_page (document_id, page_no, sort_order, deleted_at)');
CALL _savawork_006_add_index('document_elements', 'idx_de_version_key',
  'KEY idx_de_version_key (document_version_id, element_key, deleted_at)');

-- ---------------------------------------------------------------------
-- 第四步：ingestion_tasks 补解析任务明细字段
-- 任务表已在 001 建好：状态、重试次数、开始结束时间齐全；
-- 本步补档位、版本、耗时、失败代码与巡检重试所需字段
-- ---------------------------------------------------------------------
CALL _savawork_006_add_column('ingestion_tasks', 'protocol_version',
  'int NOT NULL DEFAULT 1 COMMENT ''任务协议版本，当前为1，任一侧升级先核对兼容'' AFTER task_type');
CALL _savawork_006_add_column('ingestion_tasks', 'tier',
  'varchar(16) NULL COMMENT ''实际解析档位：flash快速/basic基础/standard标准，报开始时写入'' AFTER protocol_version');
CALL _savawork_006_add_column('ingestion_tasks', 'tier_reason',
  'varchar(500) NULL COMMENT ''选档或升档原因，如扫描件未检出文字层，记审计'' AFTER tier');
CALL _savawork_006_add_column('ingestion_tasks', 'mineru_version',
  'varchar(64) NULL COMMENT ''MinerU本体版本，精确锁定如4.5.4，原生解析为savawork-text-native'' AFTER tier_reason');
CALL _savawork_006_add_column('ingestion_tasks', 'page_count',
  'int NULL COMMENT ''本次解析出页数，成功回推时写入'' AFTER mineru_version');
CALL _savawork_006_add_column('ingestion_tasks', 'element_count',
  'int NULL COMMENT ''本次解析元素总数，成功回推时写入'' AFTER page_count');
CALL _savawork_006_add_column('ingestion_tasks', 'duration_ms',
  'bigint NULL COMMENT ''本次解析耗时毫秒，回推时写入'' AFTER element_count');
CALL _savawork_006_add_column('ingestion_tasks', 'attempt_count',
  'int NOT NULL DEFAULT 0 COMMENT ''本任务总尝试次数，含首次与自动重试，retry_count只计自动重试次数'' AFTER retry_count');
CALL _savawork_006_add_column('ingestion_tasks', 'failure_code',
  'varchar(64) NULL COMMENT ''失败代码，口径同documents.failure_code，决定可重试与否'' AFTER error_message');
CALL _savawork_006_add_column('ingestion_tasks', 'next_retry_at',
  'datetime(3) NULL COMMENT ''下次自动重试时间UTC，退避1分钟与5分钟，巡检按此捞任务'' AFTER failure_code');
CALL _savawork_006_add_column('ingestion_tasks', 'result_manifest',
  'json NULL COMMENT ''结果包清单JSON，含文件名大小与哈希，下载校验与审计用，下载地址不落库'' AFTER next_retry_at');
CALL _savawork_006_add_column('ingestion_tasks', 'worker_id',
  'varchar(64) NULL COMMENT ''领任务解析节点标识，多解析节点排查与防重复领取用'' AFTER result_manifest');

-- 任务状态注释补 cancelled：资料删除或被新版本替代时取消未完成任务
ALTER TABLE ingestion_tasks
  MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'queued'
    COMMENT '状态：queued排队/running执行/succeeded成功/failed失败/cancelled已取消';

-- 巡检按状态加下次重试时间捞超时与待重试任务
CALL _savawork_006_add_index('ingestion_tasks', 'idx_it_retry',
  'KEY idx_it_retry (status, next_retry_at)');

-- ---------------------------------------------------------------------
-- 第五步：存量数据修正（重复执行结果一致）
-- 存量已 ready 资料不置 done：摘要状态保持 pending、总数为 0，等对接
-- 代码上线后自动排队补一轮（有元素补摘要、无元素先重解析再补，不用
-- 人工逐份），总数待解析/补齐时确定。首次加列时 summary_status 默认
-- 即 pending，本修正主要兜底早期口径已置 done 的存量行。
-- 幂等护栏：只修正 summary_total_count = 0 且 element_count IS NULL
-- （documents 另要求 parsed_at IS NULL）的行，即从未被新解析流程处理
-- 过的存量行；补齐完成后 element_count/parsed_at 必有值、或总数大于
-- 0，重复执行本文件不会把已补完的 done 改回 pending。无图片表格的
-- 资料补齐后总数仍为 0，但 element_count/parsed_at 已写入，同样受护栏
-- 保护。已有图片表格待补摘要的资料 summary_total_count 大于 0，不受
-- 本修正影响。
-- ---------------------------------------------------------------------
UPDATE documents
SET summary_status = 'pending'
WHERE status = 'ready'
  AND summary_status = 'done'
  AND summary_total_count = 0
  AND element_count IS NULL
  AND parsed_at IS NULL
  AND deleted_at IS NULL;

UPDATE document_versions
SET summary_status = 'pending'
WHERE status = 'ready'
  AND summary_status = 'done'
  AND summary_total_count = 0
  AND element_count IS NULL
  AND deleted_at IS NULL;

-- 已有摘要正文的元素摘要状态置 done；不需摘要的正文标题元素同样置
-- done，只有图片与表格元素留在 pending 等后台异步补
UPDATE document_elements
SET summary_status = 'done'
WHERE summary_status = 'pending'
  AND deleted_at IS NULL
  AND (summary IS NOT NULL OR element_type NOT IN ('image', 'table'));

-- ---------------------------------------------------------------------
-- 第六步：清理辅助存储过程
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_006_add_column;
DROP PROCEDURE IF EXISTS _savawork_006_add_index;

-- ---------------------------------------------------------------------
-- 验证：执行后核对新增列与索引（详见 docs/serve/run-parse-sql.md）
--   SHOW FULL COLUMNS FROM documents LIKE 'summary%';
--   SHOW FULL COLUMNS FROM document_elements LIKE 'summary%';
--   SHOW INDEX FROM document_elements;
--   SHOW INDEX FROM ingestion_tasks;
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行；执行前必须备份）：
--   ALTER TABLE documents DROP INDEX idx_doc_summary,
--     DROP COLUMN parsed_at, DROP COLUMN summary_total_count,
--     DROP COLUMN summary_done_count, DROP COLUMN summary_status,
--     DROP COLUMN element_count, DROP COLUMN page_count,
--     DROP COLUMN parse_tier, DROP COLUMN failure_code;
--   ALTER TABLE document_versions DROP COLUMN content_hash,
--     DROP COLUMN summary_total_count, DROP COLUMN summary_done_count,
--     DROP COLUMN summary_status, DROP COLUMN element_count,
--     DROP COLUMN page_count, DROP COLUMN parse_tier,
--     DROP COLUMN failure_code;
--   ALTER TABLE document_elements DROP INDEX idx_de_version_key,
--     DROP INDEX idx_de_doc_page, DROP INDEX idx_de_hash,
--     DROP INDEX idx_de_summary, DROP COLUMN summarized_at,
--     DROP COLUMN summary_error, DROP COLUMN summary_model,
--     DROP COLUMN summary_status, DROP COLUMN content_hash,
--     DROP COLUMN column_count, DROP COLUMN row_count,
--     DROP COLUMN file_ref, DROP COLUMN caption,
--     DROP COLUMN heading_level, DROP COLUMN element_key;
--   ALTER TABLE document_elements MODIFY COLUMN element_type varchar(16) NOT NULL COMMENT '元素类型：text正文/table表格/image图片/heading标题';
--   ALTER TABLE ingestion_tasks DROP INDEX idx_it_retry,
--     DROP COLUMN worker_id, DROP COLUMN result_manifest,
--     DROP COLUMN next_retry_at, DROP COLUMN failure_code,
--     DROP COLUMN attempt_count, DROP COLUMN duration_ms,
--     DROP COLUMN element_count, DROP COLUMN page_count,
--     DROP COLUMN mineru_version, DROP COLUMN tier_reason,
--     DROP COLUMN tier, DROP COLUMN protocol_version;
--   ALTER TABLE ingestion_tasks MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'queued' COMMENT '状态：queued排队/running执行/succeeded成功/failed失败';
-- ---------------------------------------------------------------------

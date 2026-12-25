-- =====================================================================
-- 随应AI SavaWork 增量 SQL 003：知识库/资料域处理状态加待解析档
-- =====================================================================
-- 变更原因：知识库域拍板上传后状态为 pending_parse（待解析），表示
-- 原文件已入库可管理、可下载，但还没解析向量化、不能被问答引用；
-- 后期解析流水线接上后转 processing（处理中）/ready（可检索）/
-- failed（失败）。001_init.sql 中 documents.status 与
-- document_versions.status 注释只有 processing/ready/failed 三档，
-- 本文件把两处注释补齐 pending_parse，与契约
-- docs/api/paths/knowledge.yaml 的 status 枚举一致。
-- 只改注释：status 是 varchar(16)，pending_parse 共 13 个字符放得下，
-- 不改类型、不改默认值、不动数据。上传时由服务端显式写入
-- pending_parse，不依赖列默认值。
-- 执行方式：本地提交 Git 后服务器 git pull，再执行本文件：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/003_knowledge.sql
-- 可重复执行：MODIFY 只改注释，重复执行结果一致、不报错。
-- 回滚说明：如需回滚，执行文件末尾注释掉的回滚语句，把两处注释改回
-- 001 口径；已写入的 pending_parse 数据不受影响，回滚前先确认服务端
-- 不再写入该状态。
-- =====================================================================

-- ---------------------------------------------------------------------
-- 第一步：documents.status 注释加 pending_parse 待解析
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE documents
  MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'processing'
    COMMENT '处理状态：pending_parse待解析/processing处理中/ready可检索/failed失败';

-- ---------------------------------------------------------------------
-- 第二步：document_versions.status 注释加 pending_parse 待解析
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE document_versions
  MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'processing'
    COMMENT '处理状态：pending_parse待解析/processing处理中/ready可检索/failed失败';

-- ---------------------------------------------------------------------
-- 验证：执行后查看两表 status 列，确认注释含 pending_parse
--   SHOW FULL COLUMNS FROM documents LIKE 'status';
--   SHOW FULL COLUMNS FROM document_versions LIKE 'status';
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行）：
--   ALTER TABLE documents MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'processing' COMMENT '处理状态：processing处理中/ready可检索/failed失败';
--   ALTER TABLE document_versions MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'processing' COMMENT '处理状态：processing/ready/failed';
-- ---------------------------------------------------------------------

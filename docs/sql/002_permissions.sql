-- =====================================================================
-- 随应AI SavaWork 增量 SQL 002：权限/申请/审批域契约对齐
-- =====================================================================
-- 变更原因：核对契约 docs/api/paths/permissions.yaml 与 001_init.sql
-- 发现三处不一致，动服务端代码前先补齐：
--   1. access_requests、access_grants 缺 target_name 列，契约入参出参
--      都有 targetName（提交时快照，资料改名不影响申请记录展示）；
--   2. 两表 target_type 注释写 document/scope，契约枚举是
--      document/database/other，注释对齐契约；
--   3. access_requests.grant_days 是 NOT NULL DEFAULT 0，注释却写
--      「NULL 长期」自相矛盾，口径定为 0 表示长期、7/30/90 表示天数。
-- 执行方式：本地提交 Git 后服务器 git pull，再执行本文件：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/002_permissions.sql
-- 可重复执行：加列用存储过程先查 information_schema 再决定是否执行，
-- 改注释的 MODIFY 重复执行结果一致。
-- 回滚说明：如需回滚，执行文件末尾注释掉的回滚语句（删两列、注释改回
-- 001 口径）；target_name 已写入的数据会随删列丢失，回滚前先确认无
-- 业务数据依赖。
-- =====================================================================

-- ---------------------------------------------------------------------
-- 第一步：access_requests 加 target_name 列（不存在才加）
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_002_add_target_name_requests;
DELIMITER $$
CREATE PROCEDURE _savawork_002_add_target_name_requests()
BEGIN
  -- 查列是否已存在，不存在才加，保证重复执行不报错
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'access_requests'
      AND COLUMN_NAME = 'target_name'
  ) THEN
    ALTER TABLE access_requests
      ADD COLUMN target_name varchar(200) NULL
        COMMENT '申请目标名称快照：提交时资料或范围名称，改名不影响记录展示'
        AFTER target_id;
  END IF;
END$$
DELIMITER ;
CALL _savawork_002_add_target_name_requests();
DROP PROCEDURE IF EXISTS _savawork_002_add_target_name_requests;

-- ---------------------------------------------------------------------
-- 第二步：access_grants 加 target_name 列（不存在才加）
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_002_add_target_name_grants;
DELIMITER $$
CREATE PROCEDURE _savawork_002_add_target_name_grants()
BEGIN
  -- 查列是否已存在，不存在才加，保证重复执行不报错
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'access_grants'
      AND COLUMN_NAME = 'target_name'
  ) THEN
    ALTER TABLE access_grants
      ADD COLUMN target_name varchar(200) NULL
        COMMENT '授权目标名称快照：批准时资料或范围名称，改名不影响记录展示'
        AFTER target_id;
  END IF;
END$$
DELIMITER ;
CALL _savawork_002_add_target_name_grants();
DROP PROCEDURE IF EXISTS _savawork_002_add_target_name_grants;

-- ---------------------------------------------------------------------
-- 第三步：target_type 注释对齐契约枚举 document/database/other
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE access_requests
  MODIFY COLUMN target_type varchar(32) NOT NULL
    COMMENT '申请目标类型：document资料/database数据库/other其他，与契约枚举一致';

ALTER TABLE access_grants
  MODIFY COLUMN target_type varchar(32) NOT NULL
    COMMENT '授权目标类型：document资料/database数据库/other其他，与契约枚举一致';

-- ---------------------------------------------------------------------
-- 第四步：grant_days 注释定口径 0=长期
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE access_requests
  MODIFY COLUMN grant_days int NOT NULL DEFAULT 0
    COMMENT '批准有效天数：7/30/90天，0表示长期';

-- ---------------------------------------------------------------------
-- 验证：执行后查看两表结构，确认 target_name 列与注释
--   SHOW FULL COLUMNS FROM access_requests;
--   SHOW FULL COLUMNS FROM access_grants;
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行）：
--   ALTER TABLE access_requests DROP COLUMN target_name;
--   ALTER TABLE access_grants DROP COLUMN target_name;
--   ALTER TABLE access_requests MODIFY COLUMN target_type varchar(32) NOT NULL COMMENT '申请目标类型：document资料/scope范围';
--   ALTER TABLE access_grants MODIFY COLUMN target_type varchar(32) NOT NULL COMMENT '授权目标类型：document资料/scope范围';
--   ALTER TABLE access_requests MODIFY COLUMN grant_days int NOT NULL DEFAULT 0 COMMENT '批准有效天数：7/30/90，NULL长期';
-- ---------------------------------------------------------------------

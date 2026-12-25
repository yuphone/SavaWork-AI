-- =====================================================================
-- 随应AI SavaWork 增量 SQL 004：模型/设置域契约对齐
-- =====================================================================
-- 变更原因：模型/设置域八条拍板后核对契约 docs/api/paths/models.yaml
-- 与 001_init.sql，动服务端代码前先补齐：
--   1. enterprise_settings 缺 company_name 列，契约 AdminSettings 有
--      companyName（企业名称，登录页展示），拍板加列不存 extra JSON；
--   2. enterprise_settings 缺 allow_personal_model 列，契约
--      AdminSettings 有 allowPersonalModels（个人模型企业开关，
--      默认开，关后不能新增、已有个人模型停用下发）；
--   3. models.provider 注释对齐只支持 OpenAI 兼容协议口径；
--   4. models.params 注释补 supportsDeepThinking 本期用法；
--   5. personal_memories 表与 content 注释对齐单文本框口径
--      （一人一行整段文本，可按行写多条，空字符串清空）；
--   6. user_settings.preferences、enterprise_settings.extra 注释
--      补本期 JSON 用法。
-- 执行方式：本地提交 Git 后服务器 git pull，再执行本文件：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/004_models.sql
-- 可重复执行：加列用存储过程先查 information_schema 再决定是否执行，
-- 改注释的 MODIFY 重复执行结果一致，不动已有数据。
-- 回滚说明：如需回滚，执行文件末尾注释掉的回滚语句（删两列、注释改回
-- 001 口径）；company_name 与 allow_personal_model 已写入的数据会随
-- 删列丢失，回滚前先确认无业务数据依赖。
-- =====================================================================

-- ---------------------------------------------------------------------
-- 第一步：enterprise_settings 加 company_name 列（不存在才加）
-- 企业名称，契约 companyName，登录页与界面标题展示
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_004_add_company_name;
DELIMITER $$
CREATE PROCEDURE _savawork_004_add_company_name()
BEGIN
  -- 查列是否已存在，不存在才加，保证重复执行不报错
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'enterprise_settings'
      AND COLUMN_NAME = 'company_name'
  ) THEN
    ALTER TABLE enterprise_settings
      ADD COLUMN company_name varchar(100) NULL
        COMMENT '企业名称，展示在登录页与界面标题'
        AFTER id;
  END IF;
END$$
DELIMITER ;
CALL _savawork_004_add_company_name();
DROP PROCEDURE IF EXISTS _savawork_004_add_company_name;

-- ---------------------------------------------------------------------
-- 第二步：enterprise_settings 加 allow_personal_model 列（不存在才加）
-- 个人模型企业开关，契约 allowPersonalModels，默认开
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_004_add_allow_personal_model;
DELIMITER $$
CREATE PROCEDURE _savawork_004_add_allow_personal_model()
BEGIN
  -- 查列是否已存在，不存在才加，保证重复执行不报错
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'enterprise_settings'
      AND COLUMN_NAME = 'allow_personal_model'
  ) THEN
    ALTER TABLE enterprise_settings
      ADD COLUMN allow_personal_model tinyint NOT NULL DEFAULT 1
        COMMENT '允许个人模型：1开0关，关后不能新增且已有个人模型停用下发'
        AFTER allow_personal_plugin;
  END IF;
END$$
DELIMITER ;
CALL _savawork_004_add_allow_personal_model();
DROP PROCEDURE IF EXISTS _savawork_004_add_allow_personal_model;

-- ---------------------------------------------------------------------
-- 第三步：models.provider 注释对齐只 OpenAI 兼容协议
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE models
  MODIFY COLUMN provider varchar(100) NULL
    COMMENT '接口协议：只支持OpenAI兼容协议，恒为openai';

-- ---------------------------------------------------------------------
-- 第四步：models.params 注释补 supportsDeepThinking 本期用法
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE models
  MODIFY COLUMN params json NULL
    COMMENT '模型参数JSON，本期存supportsDeepThinking是否支持深度思考，其余键不开放';

-- ---------------------------------------------------------------------
-- 第五步：personal_memories 表与 content 注释对齐单文本框口径
-- 一人一行整段文本，可按行写多条；只改注释，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE personal_memories
  COMMENT='个人记忆表：单文本框整段文本，一人一行，与企业知识库分开';

ALTER TABLE personal_memories
  MODIFY COLUMN content text NULL
    COMMENT '记忆整段文本，可按行写多条，空字符串或NULL表示无记忆';

-- ---------------------------------------------------------------------
-- 第六步：user_settings.preferences 注释补本期开关用法
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE user_settings
  MODIFY COLUMN preferences json NULL
    COMMENT '其他个人偏好JSON，本期存memoryEnabled/notifyTaskDone/notifyApproval开关';

-- ---------------------------------------------------------------------
-- 第七步：enterprise_settings.extra 注释补本期用法
-- 只改注释不改类型与数据，重复执行结果一致
-- ---------------------------------------------------------------------
ALTER TABLE enterprise_settings
  MODIFY COLUMN extra json NULL
    COMMENT '其他企业设置JSON，本期预留，企业名称与开关走专列';

-- ---------------------------------------------------------------------
-- 验证：执行后查看企业设置表结构，确认两列与注释
--   SHOW FULL COLUMNS FROM enterprise_settings;
--   SHOW FULL COLUMNS FROM models LIKE 'provider';
--   SHOW FULL COLUMNS FROM personal_memories LIKE 'content';
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行）：
--   ALTER TABLE enterprise_settings DROP COLUMN company_name;
--   ALTER TABLE enterprise_settings DROP COLUMN allow_personal_model;
--   ALTER TABLE models MODIFY COLUMN provider varchar(100) NULL COMMENT '供应商标识';
--   ALTER TABLE models MODIFY COLUMN params json NULL COMMENT '模型参数JSON，如温度上下文长度';
--   ALTER TABLE personal_memories COMMENT='个人记忆表：长期记忆，与企业知识库分开，可查看删除';
--   ALTER TABLE personal_memories MODIFY COLUMN content text NULL COMMENT '记忆内容';
--   ALTER TABLE user_settings MODIFY COLUMN preferences json NULL COMMENT '其他个人偏好JSON';
--   ALTER TABLE enterprise_settings MODIFY COLUMN extra json NULL COMMENT '其他企业设置JSON';
-- ---------------------------------------------------------------------

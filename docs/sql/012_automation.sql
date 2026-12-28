-- 随应AI SavaWork 增量 SQL 012：自动化定时任务
-- 用途：自动化后端上线（聊天建定时任务、每人上限 20
--       管理员可调、暂停恢复删除立即运行、结果通知，
--       契约 automation.yaml 5 路径 7 接口）。
-- 背景：automations、automation_runs 表已由 001_init.sql
--       建好，但缺执行模型、联网开关、interval 间隔、
--       weekdays 多选、上次状态与执行防重复字段；
--       enterprise_settings 缺每人上限列。本脚本只加列
--       加索引改注释，不删表不删数据。
-- 前提：001 已执行；未执行时先按序执行再跑本脚本。
-- 幂等：加列加索引先查 information_schema 不存在才加，
--       改列注释重复执行结果一致，可重复执行；
--       MySQL 8 不支持 ADD COLUMN IF NOT EXISTS。
-- 执行前：先备份数据库，确认当前库为 savawork。
-- 口径：ID 字符串不透明、时间 UTC 存储 datetime(3)、
--       排期时刻按 Asia/Shanghai 解释、逻辑删除、来源端
--       标记；每新字段带 COMMENT 与全站口径一致。
-- 回滚：见文件末尾注释，删列删索引即可，上限列删除后
--       自动化域回落默认 20，存量任务不受影响。

-- ---------------------------------------------------------------------
-- 一、automations 加列：模型、联网、间隔、星期多选、上次状态
-- ---------------------------------------------------------------------

-- 列一：automations.model_id 执行模型，关联 models.id，
-- 执行时再校验本人可用性，不可用失败通知不静默换模型。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND COLUMN_NAME = 'model_id'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automations ADD COLUMN model_id varchar(36) NULL COMMENT ''执行模型ID，关联models.id，执行时校验可用性'' AFTER last_run_at',
    'SELECT ''automations.model_id 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列二：automations.smart_search 是否联网搜索，
-- 1 联网经智能搜索查询，0 只搜内部资料，缺省 0。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND COLUMN_NAME = 'smart_search'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automations ADD COLUMN smart_search tinyint NOT NULL DEFAULT 0 COMMENT ''是否联网搜索：1联网0只搜内部资料'' AFTER model_id',
    'SELECT ''automations.smart_search 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列三：automations.interval_minutes 间隔分钟数，
-- frequency=interval 时用，5 到 10080，如每小时 60。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND COLUMN_NAME = 'interval_minutes'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automations ADD COLUMN interval_minutes int NULL COMMENT ''间隔分钟数，interval频率用，5到10080'' AFTER smart_search',
    'SELECT ''automations.interval_minutes 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列四：automations.weekdays 每周哪几天多选 JSON 数组，
-- 1 周一到 7 周日，frequency=weekly 时用，旧 weekday
-- 单选列保留兼容并同步首项。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND COLUMN_NAME = 'weekdays'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automations ADD COLUMN weekdays json NULL COMMENT ''每周哪几天JSON数组，1周一到7周日多选'' AFTER interval_minutes',
    'SELECT ''automations.weekdays 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列五：automations.last_status 上次执行状态，
-- success 成功、failed 失败，从未执行为空，列表展示用。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND COLUMN_NAME = 'last_status'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automations ADD COLUMN last_status varchar(16) NULL COMMENT ''上次执行状态：success成功/failed失败'' AFTER weekdays',
    'SELECT ''automations.last_status 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 存量 weekly 任务 weekdays 回填：旧单选 weekday 1 到 7
-- 转 JSON 数组，只补空值，重复执行不覆盖已有多选。
UPDATE automations
SET weekdays = JSON_ARRAY(weekday)
WHERE frequency = 'weekly'
  AND weekdays IS NULL
  AND weekday BETWEEN 1 AND 7;

-- 排期列注释更新：frequency 补 interval 与 weekdays 口径，
-- run_time 改可空（interval 无执行时刻），weekday 说明
-- 旧单选兼容。MODIFY 重复执行结果一致。
ALTER TABLE automations
    MODIFY COLUMN frequency varchar(16) NOT NULL
        COMMENT '频率：daily每天/weekdays工作日/weekly每周/monthly每月/interval每N分钟',
    MODIFY COLUMN run_time varchar(8) NULL
        COMMENT '执行时刻HH:mm上海时间，interval为空',
    MODIFY COLUMN weekday int NOT NULL DEFAULT 0
        COMMENT '每周几旧单选1到7兼容列，多选以weekdays为准',
    MODIFY COLUMN month_day int NOT NULL DEFAULT 0
        COMMENT '每月几号1到31，monthly用，无此日期月末执行';

-- 索引：到期巡检按启用与下次时间捞取，删除标记前置
-- 排除逻辑删除任务，001 已有 idx_auto_due 本索引补删除维度。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automations'
      AND INDEX_NAME = 'idx_auto_due_alive'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE automations ADD INDEX idx_auto_due_alive (deleted_at, enabled, next_run_at)',
    'SELECT ''idx_auto_due_alive 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---------------------------------------------------------------------
-- 二、enterprise_settings 加列：每人定时任务上限
-- ---------------------------------------------------------------------

-- 列：automation_limit_per_user 每人上限默认 20，
-- 管理员在企业设置可调 1 到 1000，调低存量保留只拦新建，
-- 启用暂停都计数、删除释放名额，超限新建 400 明示。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'enterprise_settings'
      AND COLUMN_NAME = 'automation_limit_per_user'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE enterprise_settings ADD COLUMN automation_limit_per_user int NOT NULL DEFAULT 20 COMMENT ''每人定时任务上限默认20，管理员可调1到1000'' AFTER low_score_threshold',
    'SELECT ''enterprise_settings.automation_limit_per_user 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 存量企业设置行上限为空或越界时归一为默认 20，
-- 与业务层 normalize_limit 同口径，重复执行无副作用。
UPDATE enterprise_settings
SET automation_limit_per_user = 20
WHERE automation_limit_per_user IS NULL
   OR automation_limit_per_user < 1
   OR automation_limit_per_user > 1000;

-- ---------------------------------------------------------------------
-- 三、automation_runs 加列：结果定位、摘要、防重复、重试、租约、通知
-- ---------------------------------------------------------------------

-- 列一：assistant_message_id 结果回答消息，关联
-- messages.id，终态后写入点开定位回答。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'assistant_message_id'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN assistant_message_id varchar(36) NULL COMMENT ''结果回答消息ID，关联messages.id'' AFTER finished_at',
    'SELECT ''automation_runs.assistant_message_id 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列二：result_summary 结果摘要一句话，成功取回答开头，
-- 执行记录列表展示，点开会话看全文。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'result_summary'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN result_summary varchar(500) NULL COMMENT ''结果摘要一句话，列表展示'' AFTER assistant_message_id',
    'SELECT ''automation_runs.result_summary 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列三：trigger_key 触发唯一键，定时为 schedule 加排期
-- 时刻、手动为 manual 加随机串，与 automation_id 组成
-- 唯一索引防同一档被多 worker 重复执行。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'trigger_key'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN trigger_key varchar(64) NULL COMMENT ''触发唯一键防同一排期重复执行'' AFTER result_summary',
    'SELECT ''automation_runs.trigger_key 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列四：attempt_count 已尝试次数，首次 1、自动重试后 2，
-- 上限 2 即失败自动重试一次，第一次失败不发通知。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'attempt_count'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN attempt_count int NOT NULL DEFAULT 0 COMMENT ''已尝试次数，首次1重试后2上限2'' AFTER trigger_key',
    'SELECT ''automation_runs.attempt_count 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列五：next_retry_at 下次重试时刻 UTC，等待重试时有值，
-- 巡检到期重新领取执行，同一记录不新建。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'next_retry_at'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN next_retry_at datetime(3) NULL COMMENT ''下次重试时刻UTC，等待重试时有值'' AFTER attempt_count',
    'SELECT ''automation_runs.next_retry_at 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列六：lease_until 执行租约到期 UTC，执行中占用标记，
-- 过期判定原进程已死或超时，巡检恢复重试或落失败。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'lease_until'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN lease_until datetime(3) NULL COMMENT ''执行租约到期UTC，过期可恢复重试'' AFTER next_retry_at',
    'SELECT ''automation_runs.lease_until 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 列七：notified_at 结果通知发出时间 UTC，非空表示
-- automation_done 或 automation_failed 已发，与通知
-- 同事务写入防重复通知，最终成败只发一条。
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND COLUMN_NAME = 'notified_at'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE automation_runs ADD COLUMN notified_at datetime(3) NULL COMMENT ''结果通知发出时间UTC，防重复通知'' AFTER lease_until',
    'SELECT ''automation_runs.notified_at 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 状态列注释更新：status 成功口径统一 success，
-- 与契约 AutomationRun.status 枚举一致。
ALTER TABLE automation_runs
    MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'running'
        COMMENT '状态：running执行中含等待重试/success成功/failed失败',
    MODIFY COLUMN trigger_type varchar(16) NOT NULL DEFAULT 'schedule'
        COMMENT '触发：schedule定时到期/manual立即执行';

-- 唯一索引：同一任务同一触发键只一条执行记录，
-- 定时档防多 worker 重复建记录，手动随机键不冲突。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND INDEX_NAME = 'uk_run_trigger'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE automation_runs ADD UNIQUE INDEX uk_run_trigger (automation_id, trigger_key)',
    'SELECT ''uk_run_trigger 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引：重试到期巡检按状态与重试时刻捞取。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND INDEX_NAME = 'idx_run_retry'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE automation_runs ADD INDEX idx_run_retry (status, next_retry_at)',
    'SELECT ''idx_run_retry 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 索引：租约过期恢复巡检按状态与租约时刻捞取。
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'automation_runs'
      AND INDEX_NAME = 'idx_run_lease'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE automation_runs ADD INDEX idx_run_lease (status, lease_until)',
    'SELECT ''idx_run_lease 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 执行后核对（手动运行，应返回新列与新索引）：
-- SELECT TABLE_NAME, COLUMN_NAME, COLUMN_COMMENT
-- FROM information_schema.COLUMNS
-- WHERE TABLE_SCHEMA = DATABASE()
--   AND ((TABLE_NAME = 'automations' AND COLUMN_NAME IN
--         ('model_id','smart_search','interval_minutes','weekdays','last_status'))
--     OR (TABLE_NAME = 'enterprise_settings'
--         AND COLUMN_NAME = 'automation_limit_per_user')
--     OR (TABLE_NAME = 'automation_runs' AND COLUMN_NAME IN
--         ('assistant_message_id','result_summary','trigger_key',
--          'attempt_count','next_retry_at','lease_until','notified_at')))
-- ORDER BY TABLE_NAME, ORDINAL_POSITION;
-- SELECT TABLE_NAME, INDEX_NAME FROM information_schema.STATISTICS
-- WHERE TABLE_SCHEMA = DATABASE()
--   AND INDEX_NAME IN ('idx_auto_due_alive','uk_run_trigger',
--                      'idx_run_retry','idx_run_lease')
-- GROUP BY TABLE_NAME, INDEX_NAME;
-- SELECT automation_limit_per_user FROM enterprise_settings;
--
-- 回滚（需要时手动逐条执行，先停自动化 worker 再删）：
-- ALTER TABLE automation_runs DROP INDEX idx_run_lease;
-- ALTER TABLE automation_runs DROP INDEX idx_run_retry;
-- ALTER TABLE automation_runs DROP INDEX uk_run_trigger;
-- ALTER TABLE automation_runs DROP COLUMN notified_at;
-- ALTER TABLE automation_runs DROP COLUMN lease_until;
-- ALTER TABLE automation_runs DROP COLUMN next_retry_at;
-- ALTER TABLE automation_runs DROP COLUMN attempt_count;
-- ALTER TABLE automation_runs DROP COLUMN trigger_key;
-- ALTER TABLE automation_runs DROP COLUMN result_summary;
-- ALTER TABLE automation_runs DROP COLUMN assistant_message_id;
-- ALTER TABLE enterprise_settings DROP COLUMN automation_limit_per_user;
-- ALTER TABLE automations DROP INDEX idx_auto_due_alive;
-- ALTER TABLE automations DROP COLUMN last_status;
-- ALTER TABLE automations DROP COLUMN weekdays;
-- ALTER TABLE automations DROP COLUMN interval_minutes;
-- ALTER TABLE automations DROP COLUMN smart_search;
-- ALTER TABLE automations DROP COLUMN model_id;

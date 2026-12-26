-- =====================================================================
-- 随应AI SavaWork 增量 SQL 005：聊天/任务域第一版契约对齐
-- =====================================================================
-- 变更原因：聊天/任务域九项拍板后，核对 docs/api/paths/chat.yaml、
-- docs/api/paths/models.yaml 与 001_init.sql，写服务端和前端代码前补齐：
--   1. 会话任务状态、生成中回答恢复、长会话上下文摘要表；
--   2. 消息分支替代、幂等键、意图路由、待确认承接、生成状态与错误码；
--   3. 评分可空与可选纠错反馈，低分复盘可退出待复盘并保留痕迹；
--   4. 附件先上传后绑定、解析状态、文本提取与可执行文件静态解读标记；
--   5. 公司指定模型标记 company_designated，个人模型恒为 0；
--   6. 用量区分聊天与上下文摘要调用，并标记 token 是否估算；
--   7. 回答出处补来源类型与链接，页码改为可空。
-- 复用原则：不新建会话、消息、附件、出处、分享、用量、低分复盘主表，
-- 只补第一版确实缺失的字段、索引和上下文摘要表。
-- 执行方式：本地 Mac 写好并提交 Git、推送后，服务器 git pull 再执行：
--   cd ~/savawork && mysql -u savawork -p savawork < docs/sql/005_chat.sql
-- 本文件只是待评审增量，评审确认前不要在服务器执行。
-- 可重复执行：加列、加索引先查 information_schema；建表用
-- CREATE TABLE IF NOT EXISTS；MODIFY 与数据修正重复执行结果一致。
-- 执行前检查：确认已执行 001 至 004，备份 savawork 库，并按
-- docs/serve/run-chat-sql.md 查询 pending 状态、score=0、个人模型数量；
-- 旧 score=0 且无低分复盘记录的改为 NULL（未评分），已有低分复盘记录的
-- 保留 0 分；只在 score 首次由不可空改为可空时转换，重复执行不改新评分。
-- 回滚说明：文件末尾给出注释掉的回滚语句。回滚会删除本文件新增列、
-- 索引和上下文摘要表，已写入的路由、反馈、附件提取文本、摘要与公司
-- 指定标记会丢失；执行回滚前必须备份并确认无业务数据依赖。
-- =====================================================================

USE savawork;
SET NAMES utf8mb4;

-- ---------------------------------------------------------------------
-- 辅助存储过程：列不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_005_add_column;
DELIMITER $$
CREATE PROCEDURE _savawork_005_add_column(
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
    SET @savawork_005_sql = CONCAT(
      'ALTER TABLE `', p_table_name, '` ADD COLUMN `', p_column_name, '` ', p_definition
    );
    PREPARE savawork_005_stmt FROM @savawork_005_sql;
    EXECUTE savawork_005_stmt;
    DEALLOCATE PREPARE savawork_005_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 辅助存储过程：索引不存在才加，保证本文件可重复执行
-- 参数只由本文件字面量传入，不接收外部输入
-- ---------------------------------------------------------------------
DROP PROCEDURE IF EXISTS _savawork_005_add_index;
DELIMITER $$
CREATE PROCEDURE _savawork_005_add_index(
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
    SET @savawork_005_sql = CONCAT('ALTER TABLE `', p_table_name, '` ADD ', p_definition);
    PREPARE savawork_005_stmt FROM @savawork_005_sql;
    EXECUTE savawork_005_stmt;
    DEALLOCATE PREPARE savawork_005_stmt;
  END IF;
END$$
DELIMITER ;

-- ---------------------------------------------------------------------
-- 第一步：conversations 补任务状态与生成中回答恢复字段
-- task_status 只对任务会话有值；generating_message_id 供并发控制与刷新恢复
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('conversations', 'task_status',
  'varchar(16) NULL COMMENT ''任务状态：pending待处理/running处理中/waiting_confirmation待确认/completed已完成/failed失败，聊天会话为NULL'' AFTER kind');
CALL _savawork_005_add_column('conversations', 'generating_message_id',
  'varchar(36) NULL COMMENT ''当前生成中回答消息ID，关联messages.id，无生成中回答为NULL'' AFTER model_id');

-- 会话标题与最近模型注释对齐契约；不缩短 title，避免截断已有标题
ALTER TABLE conversations
  MODIFY COLUMN title varchar(500) NULL
    COMMENT '会话标题，接口限制最长100字，首条提问后可自动生成';
ALTER TABLE conversations
  MODIFY COLUMN model_id varchar(36) NULL
    COMMENT '最近一次发送选用模型ID，关联models.id';

-- ---------------------------------------------------------------------
-- 第二步：messages 补评分反馈、路由、幂等、分支与生成状态字段
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('messages', 'feedback',
  'varchar(500) NULL COMMENT ''可选纠错反馈，最长500字，低分引导但不强制填写'' AFTER score');
CALL _savawork_005_add_column('messages', 'route',
  'varchar(32) NULL COMMENT ''意图主路线：general普通聊天/attachment附件/knowledge企业知识库/web联网/tool任务工具'' AFTER model_id');
CALL _savawork_005_add_column('messages', 'route_routes',
  'json NULL COMMENT ''意图全部命中路线JSON数组，组合意图含多项'' AFTER route');
CALL _savawork_005_add_column('messages', 'route_confidence',
  'decimal(4,3) NULL COMMENT ''意图路由置信度，0到1'' AFTER route_routes');
CALL _savawork_005_add_column('messages', 'route_availability',
  'varchar(32) NULL COMMENT ''路线可用性：available可用/partially_available部分未开通/not_available未开通/needs_confirmation需用户选择'' AFTER route_confidence');
CALL _savawork_005_add_column('messages', 'route_reason_codes',
  'json NULL COMMENT ''路由判断依据代码JSON数组，只存代码不存内部提示词'' AFTER route_availability');
CALL _savawork_005_add_column('messages', 'confirmation',
  'json NULL COMMENT ''待确认内容JSON，含prompt与options，模糊问题澄清时使用'' AFTER route_reason_codes');
CALL _savawork_005_add_column('messages', 'send_options',
  'json NULL COMMENT ''发送选项快照JSON，含模型深度思考智能搜索权限档位工作区名，不含密钥'' AFTER confirmation');
CALL _savawork_005_add_column('messages', 'client_request_id',
  'varchar(64) NULL COMMENT ''客户端幂等键，同一会话内唯一，防重复发送重新生成与修改问题'' AFTER send_options');
CALL _savawork_005_add_column('messages', 'client_request_scope',
  'varchar(32) NULL COMMENT ''幂等键作用域：send发送/regenerate重新生成/edit修改问题'' AFTER client_request_id');
CALL _savawork_005_add_column('messages', 'reply_to_message_id',
  'varchar(36) NULL COMMENT ''承接的待确认回答消息ID，关联messages.id'' AFTER client_request_id');
CALL _savawork_005_add_column('messages', 'confirmation_option_id',
  'varchar(64) NULL COMMENT ''选中的待确认选项标识，如answer_general按通用知识回答'' AFTER reply_to_message_id');
CALL _savawork_005_add_column('messages', 'error_code',
  'varchar(64) NULL COMMENT ''生成失败错误码，如MODEL_TIMEOUT，不透传供应商原始响应'' AFTER cache_hit');
CALL _savawork_005_add_column('messages', 'superseded_at',
  'datetime(3) NULL COMMENT ''被新分支替代时间UTC，NULL为当前分支，非空保留追溯但默认不展示'' AFTER error_message');
CALL _savawork_005_add_column('messages', 'superseded_by_message_id',
  'varchar(36) NULL COMMENT ''替代本消息的新消息ID，关联messages.id'' AFTER superseded_at');
CALL _savawork_005_add_column('messages', 'generation_started_at',
  'datetime(3) NULL COMMENT ''回答开始生成时间UTC'' AFTER superseded_by_message_id');
CALL _savawork_005_add_column('messages', 'generation_finished_at',
  'datetime(3) NULL COMMENT ''回答进入完成停止或失败终态时间UTC'' AFTER generation_started_at');
CALL _savawork_005_add_column('messages', 'stop_requested_at',
  'datetime(3) NULL COMMENT ''用户请求停止生成时间UTC'' AFTER generation_finished_at');
CALL _savawork_005_add_column('messages', 'last_event_id',
  'bigint NOT NULL DEFAULT 0 COMMENT ''该回答已发布的最大SSE事件序号，断线重连与恢复使用'' AFTER stop_requested_at');

-- 消息既有字段注释与类型对齐契约
ALTER TABLE messages
  MODIFY COLUMN content longtext NULL
    COMMENT '消息正文Markdown文本，渲染时转义显示不执行其中代码';
ALTER TABLE messages
  MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'completed'
    COMMENT '状态：generating生成中/completed已完成/stopped已停止/failed失败，用户消息为completed';
ALTER TABLE messages
  MODIFY COLUMN parent_message_id varchar(36) NULL
    COMMENT '父消息ID：回答指向提问，重新生成指向原回答，修改提问指向原提问';
-- 记录 score 是否仍是旧的不可空结构；只有首次迁移才转换旧默认值 0，
-- 避免以后重复执行本文件时误改用户真实评出的 0 分
SET @savawork_005_score_was_not_null = (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'messages'
    AND COLUMN_NAME = 'score'
    AND IS_NULLABLE = 'NO'
);
ALTER TABLE messages
  MODIFY COLUMN score int NULL DEFAULT NULL
    COMMENT '用户评分0到10，NULL未评分，0表示真实评0分';
-- 旧结构默认写入的 0 改为未评分；已有低分复盘记录证明是真实低分，保留 0
UPDATE messages AS m
LEFT JOIN low_score_reviews AS r ON r.message_id = m.id
SET m.score = NULL
WHERE @savawork_005_score_was_not_null = 1
  AND m.score = 0
  AND r.id IS NULL;
ALTER TABLE messages
  MODIFY COLUMN error_message text NULL
    COMMENT '可展示失败原因，不存供应商原始响应堆栈与密钥';

-- 旧状态 pending 对齐契约 generating；重复执行时无 pending 数据，结果一致
UPDATE messages SET status = 'generating' WHERE status = 'pending';

-- 任务会话补初始任务状态；聊天会话保持 NULL
UPDATE conversations
SET task_status = 'pending'
WHERE kind = 'task' AND task_status IS NULL AND deleted_at IS NULL;

-- ---------------------------------------------------------------------
-- 第三步：新建 conversation_context_summaries 长会话上下文摘要表
-- 原始消息完整保留；摘要只服务当前会话，不自动写入个人长期记忆
-- 会话列表与详情只暴露摘要状态、版本与覆盖范围；本人可经专用接口只读查看正文
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS conversation_context_summaries (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  conversation_id varchar(36) NOT NULL COMMENT '会话ID，关联conversations.id',
  owner_user_id varchar(36) NOT NULL COMMENT '所属用户ID，关联users.id，供隔离校验',
  version int NOT NULL COMMENT '摘要版本号，同一会话内递增',
  status varchar(16) NOT NULL DEFAULT 'ready' COMMENT '摘要状态：generating生成中/ready可用/stale已失效/failed失败',
  summary_text longtext NULL COMMENT '核心摘要正文，供服务端组装上下文；仅会话本人可经专用接口只读查看',
  structured_summary json NULL COMMENT '结构化摘要JSON，含目标决定约束偏好实体事实已完成与未完成事项',
  covered_from_message_id varchar(36) NULL COMMENT '摘要覆盖起始消息ID，关联messages.id',
  covered_through_message_id varchar(36) NULL COMMENT '摘要覆盖截止消息ID，关联messages.id',
  covered_message_count int NOT NULL DEFAULT 0 COMMENT '摘要覆盖的当前分支消息条数',
  source_token_estimate int NOT NULL DEFAULT 0 COMMENT '被压缩原文估算token数',
  summary_token_estimate int NOT NULL DEFAULT 0 COMMENT '摘要估算token数，目标不超过2000',
  model_id varchar(36) NULL COMMENT '生成摘要模型ID，关联models.id',
  contains_internal_data tinyint NOT NULL DEFAULT 0 COMMENT '是否含企业内部资料：1是只能用公司指定模型生成0否',
  generated_at datetime(3) NULL COMMENT '摘要生成完成时间UTC',
  invalidated_at datetime(3) NULL COMMENT '摘要失效时间UTC，分支变化或人工失效时填写',
  error_code varchar(64) NULL COMMENT '摘要生成失败错误码',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除，非空已删除不可见不可检索',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_ccs_conv_version (conversation_id, version),
  KEY idx_ccs_conv_status (conversation_id, status, version),
  KEY idx_ccs_owner (owner_user_id, deleted_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='会话上下文摘要表：长会话自动压缩核心摘要，原始消息保留';

-- ---------------------------------------------------------------------
-- 第四步：chat_attachments 改为先上传后绑定并补解析状态
-- 文本类提取后分析；图片Office与PDF第一版暂未解析；可执行文件静态解读
-- ---------------------------------------------------------------------
ALTER TABLE chat_attachments
  MODIFY COLUMN conversation_id varchar(36) NULL
    COMMENT '会话ID，关联conversations.id，上传后未绑定时为NULL';
ALTER TABLE chat_attachments
  MODIFY COLUMN message_id varchar(36) NULL
    COMMENT '绑定用户消息ID，关联messages.id，上传后未发送时为NULL';

CALL _savawork_005_add_column('chat_attachments', 'category',
  'varchar(32) NOT NULL DEFAULT ''other'' COMMENT ''附件类别：text文本/code代码脚本/image图片/office办公文档/pdf文档/executable可执行文件/other其他'' AFTER uploader_user_id');
CALL _savawork_005_add_column('chat_attachments', 'parse_status',
  'varchar(32) NOT NULL DEFAULT ''pending_parse'' COMMENT ''解析状态：ready可分析/pending_parse待解析/not_parsed第一版暂未解析/failed解析失败'' AFTER category');
CALL _savawork_005_add_column('chat_attachments', 'analysis_mode',
  'varchar(32) NOT NULL DEFAULT ''none'' COMMENT ''分析方式：text文本提取/static_text静态文本解读/none第一版不分析'' AFTER parse_status');
CALL _savawork_005_add_column('chat_attachments', 'extracted_text',
  'longtext NULL COMMENT ''附件提取文本，只供服务端组装上下文，不通过附件接口下发'' AFTER analysis_mode');
CALL _savawork_005_add_column('chat_attachments', 'extracted_text_chars',
  'int NOT NULL DEFAULT 0 COMMENT ''提取文本字符数，第一版最多保存500000字'' AFTER extracted_text');
CALL _savawork_005_add_column('chat_attachments', 'extracted_text_truncated',
  'tinyint NOT NULL DEFAULT 0 COMMENT ''提取文本是否因超过500000字被截断：0否/1是，只分析前一部分'' AFTER extracted_text_chars');
CALL _savawork_005_add_column('chat_attachments', 'parse_error_code',
  'varchar(64) NULL COMMENT ''附件解析失败或暂未解析原因代码'' AFTER extracted_text_truncated');
CALL _savawork_005_add_column('chat_attachments', 'parse_error_message',
  'text NULL COMMENT ''附件解析失败或暂未解析可展示原因'' AFTER parse_error_code');
CALL _savawork_005_add_column('chat_attachments', 'sort_order',
  'int NOT NULL DEFAULT 0 COMMENT ''同一消息内附件展示顺序'' AFTER parse_error_message');
CALL _savawork_005_add_column('chat_attachments', 'bound_at',
  'datetime(3) NULL COMMENT ''附件绑定会话与消息时间UTC'' AFTER sort_order');
CALL _savawork_005_add_column('chat_attachments', 'expires_at',
  'datetime(3) NULL COMMENT ''未绑定附件过期时间UTC，绑定后为NULL，过期逻辑删除并清理文件'' AFTER bound_at');

-- files.quarantined 注释明确可执行文件只隔离静态解读
ALTER TABLE files
  MODIFY COLUMN quarantined tinyint NOT NULL DEFAULT 0
    COMMENT '隔离标记：1可执行等文件隔离只静态解读绝不执行，0正常';

-- ---------------------------------------------------------------------
-- 第五步：models 补公司指定模型标记
-- 公司指定模型是企业自主设置：管理员决定标记哪个企业模型，在线或私有化均可；
-- 数据库只保存企业选择，不按厂商、地址或部署方式写死，新模型默认未标记为0
-- 个人模型恒为0，服务端创建与修改时拒绝传true，本文件再修正存量数据
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('models', 'company_designated',
  'tinyint NOT NULL DEFAULT 0 COMMENT ''公司指定模型企业自主设置：1企业决定可处理公司内部资料，0未指定，个人模型恒为0'' AFTER enabled');

UPDATE models SET company_designated = 0 WHERE scope = 'personal';

ALTER TABLE models
  MODIFY COLUMN params json NULL
    COMMENT '模型参数JSON，存supportsDeepThinking与contextWindowTokens，其余键不开放';

-- ---------------------------------------------------------------------
-- 第六步：usage_records 补摘要关联与 token 估算标记
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('usage_records', 'summary_id',
  'varchar(36) NULL COMMENT ''上下文摘要ID，关联conversation_context_summaries.id，摘要调用时填写'' AFTER message_id');
CALL _savawork_005_add_column('usage_records', 'token_estimated',
  'tinyint NOT NULL DEFAULT 0 COMMENT ''token是否估算：1供应商未返回用量时估算，0供应商返回真实用量'' AFTER cache_hit');

ALTER TABLE usage_records
  MODIFY COLUMN call_type varchar(32) NULL
    COMMENT '调用类型：chat聊天/context_summary上下文摘要/route路由/embed向量化/rerank重排序';

-- ---------------------------------------------------------------------
-- 第七步：low_score_reviews 补待复盘状态与评分快照
-- 改分到阈值以上退出待复盘但保留记录，再次低分可回到待复盘
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('low_score_reviews', 'status',
  'varchar(16) NOT NULL DEFAULT ''pending'' COMMENT ''复盘状态：pending待复盘/resolved已退出待复盘或已处理'' AFTER message_id');
CALL _savawork_005_add_column('low_score_reviews', 'score_snapshot',
  'int NULL COMMENT ''最近一次进入或更新复盘时的评分快照0到10'' AFTER status');
CALL _savawork_005_add_column('low_score_reviews', 'feedback_snapshot',
  'varchar(500) NULL COMMENT ''最近一次低分纠错反馈快照'' AFTER score_snapshot');
CALL _savawork_005_add_column('low_score_reviews', 'last_score_at',
  'datetime(3) NULL COMMENT ''最近一次评分变更时间UTC'' AFTER feedback_snapshot');
CALL _savawork_005_add_column('low_score_reviews', 'resolved_at',
  'datetime(3) NULL COMMENT ''退出待复盘或复盘处理完成时间UTC'' AFTER last_score_at');

ALTER TABLE low_score_reviews
  MODIFY COLUMN reviewed_at datetime(3) NULL
    COMMENT '管理员复盘处理时间UTC';

-- 存量已复盘记录转 resolved；重复执行结果一致
UPDATE low_score_reviews
SET status = 'resolved', resolved_at = COALESCE(resolved_at, reviewed_at)
WHERE reviewed_at IS NOT NULL;

-- ---------------------------------------------------------------------
-- 第八步：message_sources 补来源类型与链接，页码改为可空
-- 第一版不发送出处，后续知识库与联网接入时复用本表
-- ---------------------------------------------------------------------
CALL _savawork_005_add_column('message_sources', 'source_type',
  'varchar(16) NOT NULL DEFAULT ''document'' COMMENT ''来源类型：document企业资料/web联网网页'' AFTER message_id');
CALL _savawork_005_add_column('message_sources', 'url',
  'varchar(1000) NULL COMMENT ''来源链接，联网网页出处填写'' AFTER title');

ALTER TABLE message_sources
  MODIFY COLUMN page_no int NULL DEFAULT NULL
    COMMENT '出处页码，分页文档填写，无页码为NULL';
ALTER TABLE message_sources
  MODIFY COLUMN snippet text NULL
    COMMENT '引用片段快照，不得包含当前用户无权查看内容';

-- ---------------------------------------------------------------------
-- 第九步：补聊天第一版查询、幂等与并发索引
-- ---------------------------------------------------------------------
CALL _savawork_005_add_index('conversations', 'idx_conv_owner_list',
  'KEY idx_conv_owner_list (owner_user_id, deleted_at, kind, last_message_at, created_at)');
CALL _savawork_005_add_index('messages', 'uk_msg_conv_client',
  'UNIQUE KEY uk_msg_conv_client (conversation_id, client_request_scope, client_request_id)');
CALL _savawork_005_add_index('messages', 'idx_msg_conv_current',
  'KEY idx_msg_conv_current (conversation_id, superseded_at, deleted_at, created_at, id)');
CALL _savawork_005_add_index('messages', 'idx_msg_conv_status',
  'KEY idx_msg_conv_status (conversation_id, status, deleted_at)');
CALL _savawork_005_add_index('messages', 'idx_msg_parent',
  'KEY idx_msg_parent (parent_message_id)');
CALL _savawork_005_add_index('messages', 'idx_msg_superseded_by',
  'KEY idx_msg_superseded_by (superseded_by_message_id)');
CALL _savawork_005_add_index('chat_attachments', 'idx_ca_uploader_state',
  'KEY idx_ca_uploader_state (uploader_user_id, deleted_at, expires_at)');
CALL _savawork_005_add_index('chat_attachments', 'idx_ca_message_sort',
  'KEY idx_ca_message_sort (message_id, sort_order)');
CALL _savawork_005_add_index('chat_attachments', 'idx_ca_parse',
  'KEY idx_ca_parse (parse_status, deleted_at)');
CALL _savawork_005_add_index('models', 'idx_model_designated',
  'KEY idx_model_designated (scope, company_designated, enabled, deleted_at)');
CALL _savawork_005_add_index('usage_records', 'idx_usage_message_type',
  'KEY idx_usage_message_type (message_id, call_type)');
CALL _savawork_005_add_index('usage_records', 'idx_usage_summary',
  'KEY idx_usage_summary (summary_id)');
CALL _savawork_005_add_index('low_score_reviews', 'idx_lsr_status',
  'KEY idx_lsr_status (status, created_at)');
CALL _savawork_005_add_index('message_sources', 'idx_ms_type',
  'KEY idx_ms_type (message_id, source_type, sort_order)');

-- 辅助过程用完即删，不在业务库保留
DROP PROCEDURE IF EXISTS _savawork_005_add_column;
DROP PROCEDURE IF EXISTS _savawork_005_add_index;

-- ---------------------------------------------------------------------
-- 验证：执行后按 docs/serve/run-chat-sql.md 查看表、列、注释与索引
--   SHOW FULL COLUMNS FROM conversations;
--   SHOW FULL COLUMNS FROM messages;
--   SHOW FULL COLUMNS FROM chat_attachments;
--   SHOW FULL COLUMNS FROM conversation_context_summaries;
--   SHOW FULL COLUMNS FROM models LIKE 'company_designated';
--   SHOW INDEX FROM messages;
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- 回滚语句（需要时手动执行，默认不执行；先备份并停用聊天域新代码）：
--   ALTER TABLE conversations DROP INDEX idx_conv_owner_list;
--   ALTER TABLE messages DROP INDEX uk_msg_conv_client;
--   ALTER TABLE messages DROP INDEX idx_msg_conv_current;
--   ALTER TABLE messages DROP INDEX idx_msg_conv_status;
--   ALTER TABLE messages DROP INDEX idx_msg_parent;
--   ALTER TABLE messages DROP INDEX idx_msg_superseded_by;
--   ALTER TABLE chat_attachments DROP INDEX idx_ca_uploader_state;
--   ALTER TABLE chat_attachments DROP INDEX idx_ca_message_sort;
--   ALTER TABLE chat_attachments DROP INDEX idx_ca_parse;
--   ALTER TABLE models DROP INDEX idx_model_designated;
--   ALTER TABLE usage_records DROP INDEX idx_usage_message_type;
--   ALTER TABLE usage_records DROP INDEX idx_usage_summary;
--   ALTER TABLE low_score_reviews DROP INDEX idx_lsr_status;
--   ALTER TABLE message_sources DROP INDEX idx_ms_type;
--   DROP TABLE conversation_context_summaries;
--   ALTER TABLE conversations DROP COLUMN generating_message_id;
--   ALTER TABLE conversations DROP COLUMN task_status;
--   ALTER TABLE messages DROP COLUMN last_event_id;
--   ALTER TABLE messages DROP COLUMN stop_requested_at;
--   ALTER TABLE messages DROP COLUMN generation_finished_at;
--   ALTER TABLE messages DROP COLUMN generation_started_at;
--   ALTER TABLE messages DROP COLUMN superseded_by_message_id;
--   ALTER TABLE messages DROP COLUMN superseded_at;
--   ALTER TABLE messages DROP COLUMN error_code;
--   ALTER TABLE messages DROP COLUMN confirmation_option_id;
--   ALTER TABLE messages DROP COLUMN reply_to_message_id;
--   ALTER TABLE messages DROP COLUMN client_request_scope;
--   ALTER TABLE messages DROP COLUMN client_request_id;
--   ALTER TABLE messages DROP COLUMN send_options;
--   ALTER TABLE messages DROP COLUMN confirmation;
--   ALTER TABLE messages DROP COLUMN route_reason_codes;
--   ALTER TABLE messages DROP COLUMN route_availability;
--   ALTER TABLE messages DROP COLUMN route_confidence;
--   ALTER TABLE messages DROP COLUMN route_routes;
--   ALTER TABLE messages DROP COLUMN route;
--   ALTER TABLE messages DROP COLUMN feedback;
--   ALTER TABLE chat_attachments DROP COLUMN expires_at;
--   ALTER TABLE chat_attachments DROP COLUMN bound_at;
--   ALTER TABLE chat_attachments DROP COLUMN sort_order;
--   ALTER TABLE chat_attachments DROP COLUMN parse_error_message;
--   ALTER TABLE chat_attachments DROP COLUMN parse_error_code;
--   ALTER TABLE chat_attachments DROP COLUMN extracted_text_truncated;
--   ALTER TABLE chat_attachments DROP COLUMN extracted_text_chars;
--   ALTER TABLE chat_attachments DROP COLUMN extracted_text;
--   ALTER TABLE chat_attachments DROP COLUMN analysis_mode;
--   ALTER TABLE chat_attachments DROP COLUMN parse_status;
--   ALTER TABLE chat_attachments DROP COLUMN category;
--   ALTER TABLE models DROP COLUMN company_designated;
--   ALTER TABLE usage_records DROP COLUMN token_estimated;
--   ALTER TABLE usage_records DROP COLUMN summary_id;
--   ALTER TABLE low_score_reviews DROP COLUMN resolved_at;
--   ALTER TABLE low_score_reviews DROP COLUMN last_score_at;
--   ALTER TABLE low_score_reviews DROP COLUMN feedback_snapshot;
--   ALTER TABLE low_score_reviews DROP COLUMN score_snapshot;
--   ALTER TABLE low_score_reviews DROP COLUMN status;
--   ALTER TABLE message_sources DROP COLUMN url;
--   ALTER TABLE message_sources DROP COLUMN source_type;
--   ALTER TABLE conversations MODIFY COLUMN title varchar(500) NULL COMMENT '会话标题';
--   ALTER TABLE conversations MODIFY COLUMN model_id varchar(36) NULL COMMENT '使用模型ID，关联models.id';
--   ALTER TABLE messages MODIFY COLUMN content longtext NULL COMMENT '消息内容';
--   ALTER TABLE messages MODIFY COLUMN status varchar(16) NOT NULL DEFAULT 'completed' COMMENT '状态：pending生成中/completed完成/stopped停止/failed失败';
--   ALTER TABLE messages MODIFY COLUMN parent_message_id varchar(36) NULL COMMENT '父消息ID，重新生成改问关联本表id';
--   ALTER TABLE messages MODIFY COLUMN score int NOT NULL DEFAULT 0 COMMENT '用户评分0到10，NULL未评分';
--   ALTER TABLE messages MODIFY COLUMN error_message text NULL COMMENT '失败原因';
--   ALTER TABLE chat_attachments MODIFY COLUMN conversation_id varchar(36) NOT NULL COMMENT '会话ID，关联conversations.id';
--   ALTER TABLE chat_attachments MODIFY COLUMN message_id varchar(36) NULL COMMENT '消息ID，关联messages.id';
--   ALTER TABLE files MODIFY COLUMN quarantined tinyint NOT NULL DEFAULT 0 COMMENT '隔离标记：1可执行等隔离不执行0正常';
--   ALTER TABLE models MODIFY COLUMN params json NULL COMMENT '模型参数JSON，本期存supportsDeepThinking是否支持深度思考，其余键不开放';
--   ALTER TABLE usage_records MODIFY COLUMN call_type varchar(32) NULL COMMENT '调用类型：chat聊天/embed向量化/summarize摘要/rerank重排序';
--   ALTER TABLE low_score_reviews MODIFY COLUMN reviewed_at datetime(3) NULL COMMENT '复盘时间UTC';
--   ALTER TABLE message_sources MODIFY COLUMN page_no int NOT NULL DEFAULT 0 COMMENT '页码';
--   ALTER TABLE message_sources MODIFY COLUMN snippet text NULL COMMENT '引用片段快照';
-- 注意：回滚 score 前须先处理 NULL；回滚 chat_attachments.conversation_id
-- 前须先处理未绑定附件；status 中 generating 数据不会自动改回 pending。
-- ---------------------------------------------------------------------

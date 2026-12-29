-- 随应AI SavaWork 增量 SQL 013：插件域 MCP 与 Skills
-- 用途：插件后端上线（市场/我的/个人 MCP 与 Skills、
--       管理员上架下架删除与个人管控、API Key 与 OAuth
--       授权码加 PKCE、聊天工具调用高风险逐次确认、
--       Skills 语义触发与沙箱脚本产物，契约
--       plugins.yaml 与 chat.yaml 工具确认扩展）。
-- 九项拍板：1A MCP 仅远程 HTTP/SSE 不做 stdio；
--       2B 个人 MCP 可公网 https 也可企业内网，仍防
--       SSRF 到云元数据与本机敏感端口，管理员管控；
--       3A 高风险逐次确认只读直行；4A 关个人插件
--       全局开关已有立即停用；5B 个人 Skills 开放
--       仅本人；6 API Key 与 OAuth 都要；7B Skills
--       脚本沙箱支持批量 Excel 与图表；8A 技能自动
--       升级；9A 首批真实 MCP 管理员上架连通加内置
--       周报与 Excel 技能验证，不冒充已连外部服务。
-- 背景：plugins、user_plugins、enterprise_settings
--       已由 001 建好，缺插件类型/上架/鉴权/工具缓存/
--       技能正文包/OAuth 按人令牌等列；工具调用、技能
--       运行、产物、OAuth 状态四表新建；内置两技能
--       种子上架，固定 ID 幂等，管理员删除后重跑不复活。
-- 前提：001 至 012 已执行；先备份，确认当前库 savawork。
-- 幂等：加列加索引先查 information_schema，建表
--       IF NOT EXISTS，种子 INSERT IGNORE，可重复执行。
-- 口径：ID 字符串不透明、时间 UTC datetime(3)、逻辑
--       删除、来源端标记、每字段 COMMENT；密钥与令牌
--       只存 Fernet 密文，完整待确认参数加密、执行后清空。
-- 回滚：见文件末尾注释。

-- 一、plugins 加列：类型、上架、鉴权、工具缓存、技能

-- plugins.plugin_type 插件类型
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'plugin_type'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN plugin_type varchar(16) NOT NULL DEFAULT ''mcp'' COMMENT ''插件类型：mcp连接器/skill技能'' AFTER kind',
    'SELECT ''plugins.plugin_type 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.listed 上架标记
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'listed'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN listed tinyint NOT NULL DEFAULT 1 COMMENT ''是否上架：1上架0下架，下架已添加立即不可调用'' AFTER recommended',
    'SELECT ''plugins.listed 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.auth_type 鉴权方式
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'auth_type'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN auth_type varchar(16) NOT NULL DEFAULT ''none'' COMMENT ''鉴权方式：none无/api_key密钥/oauth授权'' AFTER transport',
    'SELECT ''plugins.auth_type 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.oauth_config_encrypted OAuth 配置密文
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'oauth_config_encrypted'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN oauth_config_encrypted text NULL COMMENT ''OAuth配置加密文本含client_secret，不回显'' AFTER config_encrypted',
    'SELECT ''plugins.oauth_config_encrypted 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.tools_cache 工具缓存
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'tools_cache'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN tools_cache json NULL COMMENT ''MCP工具清单缓存含名称说明参数标注'' AFTER oauth_config_encrypted',
    'SELECT ''plugins.tools_cache 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.tools_cached_at 缓存时间
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'tools_cached_at'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN tools_cached_at datetime(3) NULL COMMENT ''工具清单缓存时间UTC'' AFTER tools_cache',
    'SELECT ''plugins.tools_cached_at 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.tool_risk_overrides 风险覆盖
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'tool_risk_overrides'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN tool_risk_overrides json NULL COMMENT ''管理员工具风险覆盖：工具名到read/high'' AFTER tools_cached_at',
    'SELECT ''plugins.tool_risk_overrides 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.skill_content 技能正文
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'skill_content'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN skill_content text NULL COMMENT ''技能说明正文，skill类型用'' AFTER tool_risk_overrides',
    'SELECT ''plugins.skill_content 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.skill_version 技能版本
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'skill_version'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN skill_version varchar(50) NULL COMMENT ''技能版本号，自动升级依据'' AFTER skill_content',
    'SELECT ''plugins.skill_version 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.skill_package 技能包
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'skill_package'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN skill_package json NULL COMMENT ''技能包：入口脚本文件触发例句网络申请'' AFTER skill_version',
    'SELECT ''plugins.skill_package 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.builtin_key 内置键
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'builtin_key'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN builtin_key varchar(64) NULL COMMENT ''内置技能键，种子幂等与识别用'' AFTER skill_package',
    'SELECT ''plugins.builtin_key 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins.last_test_message 测试说明
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND COLUMN_NAME = 'last_test_message'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE plugins ADD COLUMN last_test_message varchar(1000) NULL COMMENT ''最近连通测试结果说明人话'' AFTER last_test_at',
    'SELECT ''plugins.last_test_message 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- user_plugins.oauth_tokens_encrypted 本人令牌密文
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'user_plugins'
      AND COLUMN_NAME = 'oauth_tokens_encrypted'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE user_plugins ADD COLUMN oauth_tokens_encrypted text NULL COMMENT ''本人OAuth令牌加密文本，按人保存不回显'' AFTER enabled',
    'SELECT ''user_plugins.oauth_tokens_encrypted 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- user_plugins.oauth_status 授权状态
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'user_plugins'
      AND COLUMN_NAME = 'oauth_status'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE user_plugins ADD COLUMN oauth_status varchar(16) NOT NULL DEFAULT ''none'' COMMENT ''OAuth状态：none/pending/authorized/expired/failed'' AFTER oauth_tokens_encrypted',
    'SELECT ''user_plugins.oauth_status 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- user_plugins.installed_version 已装版本
SET @col_exists = (
    SELECT COUNT(*) FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'user_plugins'
      AND COLUMN_NAME = 'installed_version'
);
SET @ddl = IF(@col_exists = 0,
    'ALTER TABLE user_plugins ADD COLUMN installed_version varchar(50) NULL COMMENT ''已装技能版本，自动升级同步'' AFTER oauth_status',
    'SELECT ''user_plugins.installed_version 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- transport 注释更新：只远程 HTTP/SSE，不做 stdio
ALTER TABLE plugins MODIFY COLUMN transport varchar(32) NULL
  COMMENT '传输方式：http远程StreamableHTTP/sse远程SSE，不做stdio';
-- files.category 注释补充插件产物类别
ALTER TABLE files MODIFY COLUMN category varchar(32) NULL
  COMMENT '类别：document资料/attachment附件/avatar头像/export导出/element解析原件/plugin_artifact插件产物';

-- 二、新表：工具调用、技能运行、产物、OAuth 状态


-- 表：plugin_tool_calls，工具调用审计与高风险待确认
CREATE TABLE IF NOT EXISTS plugin_tool_calls (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '调用人ID，关联users.id',
  plugin_id varchar(36) NOT NULL COMMENT '插件ID，关联plugins.id',
  tool_name varchar(200) NOT NULL COMMENT '工具名称，技能脚本为run_skill_script',
  risk_level varchar(16) NOT NULL COMMENT '风险等级：read只读/high高风险',
  confirmation_status varchar(16) NOT NULL DEFAULT 'not_required' COMMENT '确认状态：not_required/pending/approved/rejected/expired',
  status varchar(32) NOT NULL COMMENT '执行状态：pending_confirmation/running/succeeded/failed/rejected/expired',
  args_summary json NULL COMMENT '参数脱敏摘要，敏感值打码',
  args_encrypted text NULL COMMENT '待确认完整参数加密文本，执行后清空',
  result_summary text NULL COMMENT '结果摘要截断',
  error_message varchar(1000) NULL COMMENT '失败原因人话',
  conversation_id varchar(36) NULL COMMENT '关联会话ID',
  message_id varchar(36) NULL COMMENT '关联回答消息ID',
  duration_ms int NULL COMMENT '执行耗时毫秒',
  confirmed_at datetime(3) NULL COMMENT '确认或拒绝时间UTC',
  executed_at datetime(3) NULL COMMENT '执行完成时间UTC',
  expires_at datetime(3) NULL COMMENT '待确认过期时间UTC',
  platform varchar(16) NULL COMMENT '来源端：desktop/web/mobile',
  ip_address varchar(64) NULL COMMENT '操作IP',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_ptc_user (user_id, created_at),
  KEY idx_ptc_message (message_id),
  KEY idx_ptc_plugin (plugin_id, created_at),
  KEY idx_ptc_pending (confirmation_status, expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='插件工具调用表：审计与高风险逐次确认';

-- 表：plugin_skill_runs，技能沙箱运行记录
CREATE TABLE IF NOT EXISTS plugin_skill_runs (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  user_id varchar(36) NOT NULL COMMENT '运行人ID，关联users.id',
  plugin_id varchar(36) NOT NULL COMMENT '技能插件ID，关联plugins.id',
  skill_version varchar(50) NULL COMMENT '运行时技能版本',
  status varchar(16) NOT NULL COMMENT '运行状态：running/succeeded/failed',
  script_name varchar(500) NULL COMMENT '入口脚本包内路径',
  input_summary json NULL COMMENT '脚本入参脱敏摘要',
  output_summary text NULL COMMENT '标准输出摘要截断',
  error_message varchar(1000) NULL COMMENT '失败原因人话与标准错误摘要',
  conversation_id varchar(36) NULL COMMENT '关联会话ID',
  message_id varchar(36) NULL COMMENT '关联回答消息ID',
  network_isolated tinyint NOT NULL DEFAULT 0 COMMENT '是否实际网络命名空间隔离：1是0仅socket封堵',
  duration_ms int NULL COMMENT '运行耗时毫秒',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_psr_user (user_id, created_at),
  KEY idx_psr_plugin (plugin_id, created_at),
  KEY idx_psr_message (message_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='技能沙箱运行表：脚本隔离执行审计';

-- 表：plugin_artifacts，沙箱产物与文件记录关联
CREATE TABLE IF NOT EXISTS plugin_artifacts (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  run_id varchar(36) NOT NULL COMMENT '技能运行ID，关联plugin_skill_runs.id',
  user_id varchar(36) NOT NULL COMMENT '产物所有人ID，关联users.id',
  plugin_id varchar(36) NOT NULL COMMENT '技能插件ID，关联plugins.id',
  file_id varchar(36) NOT NULL COMMENT '文件ID，关联files.id',
  name varchar(500) NOT NULL COMMENT '产物文件名',
  mime_type varchar(200) NULL COMMENT '产物MIME类型',
  size_bytes bigint NOT NULL DEFAULT 0 COMMENT '产物大小字节',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  KEY idx_par_run (run_id),
  KEY idx_par_user (user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='插件产物表：沙箱产物下载判权';

-- 表：plugin_oauth_states，OAuth 授权状态防 CSRF 与重放
CREATE TABLE IF NOT EXISTS plugin_oauth_states (
  id varchar(36) NOT NULL COMMENT '主键，不透明字符串ID',
  state_hash varchar(64) NOT NULL COMMENT 'state的sha256哈希，原值不落库',
  user_id varchar(36) NOT NULL COMMENT '授权用户ID，关联users.id',
  plugin_id varchar(36) NOT NULL COMMENT '插件ID，关联plugins.id',
  code_verifier_encrypted text NULL COMMENT 'PKCE校验器加密文本',
  redirect_uri varchar(1000) NOT NULL COMMENT '回调地址，与授权请求一致',
  expires_at datetime(3) NOT NULL COMMENT '过期时间UTC',
  used_at datetime(3) NULL COMMENT '已用时间UTC，非空防重放',
  created_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) COMMENT '创建时间，UTC存储',
  updated_at datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3) COMMENT '更新时间，UTC存储',
  deleted_at datetime(3) NULL COMMENT '逻辑删除时间，NULL未删除',
  created_platform varchar(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
  updated_platform varchar(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
  PRIMARY KEY (id),
  UNIQUE KEY uk_pos_state (state_hash),
  KEY idx_pos_user_plugin (user_id, plugin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='插件OAuth状态表：授权码加PKCE回调校验';

-- 三、索引：市场列表、个人清单、内置键

-- plugins 市场列表索引
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND INDEX_NAME = 'idx_plugin_market'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE plugins ADD INDEX idx_plugin_market (kind, listed, plugin_type, deleted_at)',
    'SELECT ''plugins.idx_plugin_market 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- plugins 内置键索引
SET @idx_exists = (
    SELECT COUNT(*) FROM information_schema.STATISTICS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME = 'plugins'
      AND INDEX_NAME = 'idx_plugin_builtin'
);
SET @ddl = IF(@idx_exists = 0,
    'ALTER TABLE plugins ADD INDEX idx_plugin_builtin (builtin_key)',
    'SELECT ''plugins.idx_plugin_builtin 已存在，跳过'' AS message'
);
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- 四、内置技能种子：周报生成与 Excel 批量处理与图表

-- 固定 ID 加 INSERT IGNORE，管理员删除后重跑不复活；
-- 内容与 server/app/modules/plugins/builtin.py 一致。

INSERT IGNORE INTO plugins (
  id, name, description, kind, plugin_type, owner_user_id,
  mcp_url, transport, auth_type, config_encrypted,
  oauth_config_encrypted, tools_cache, tools_cached_at,
  tool_risk_overrides, skill_content, skill_version,
  skill_package, builtin_key, listed, recommended, enabled,
  disabled_by_user_id, disabled_at, last_test_status,
  last_test_at, last_test_message, created_at, updated_at,
  deleted_at, created_platform, updated_platform
) VALUES (
  'plg_builtin_weekly_report', '周报生成',
  '按本周完成、风险、下周计划模板生成可直接发送的周报', 'market', 'skill', NULL,
  NULL, NULL, 'none', NULL,
  NULL, NULL, NULL,
  NULL, '# 周报生成

## 适用场景
用户要写周报、周工作总结、本周进展汇报时使用。

## 执行步骤
1. 先确认周报周期与汇报对象；用户已说明的不重复追问，缺失时按本周与直属上级处理并在开头标明假设。
2. 汇总用户提供的工作内容；可结合企业资料与已启用 MCP 工具拉取的本人工作记录，拉不到时明示只按用户提供内容整理，不编造进展与数字。
3. 按模板成文：本周完成、进行中与风险、下周计划、需要支持四部分，每条写清事项、结果与时间，不写空话。
4. 数字、日期、客户与项目名称只用来源中出现的，未确认的标注待确认，不推测补全。
5. 结尾给出可直接复制发送的完整周报正文，并提示用户核对后再发送；未经用户确认不调用发送类工具。

## 输出模板
【本周完成】逐条列事项与结果。
【进行中与风险】逐条列进度、卡点与预计完成时间。
【下周计划】逐条列计划事项与目标。
【需要支持】列需要协调的事项，无则写无。
',
  '1.0.0',
  '{"triggerExamples": ["帮我写一份本周周报", "把这周的工作整理成周工作总结", "Write my weekly report for this week"]}', 'weekly_report', 1, 1, 1,
  NULL, NULL, 'untested',
  NULL, NULL, UTC_TIMESTAMP(3), UTC_TIMESTAMP(3),
  NULL, 'desktop', 'desktop'
);

INSERT IGNORE INTO plugins (
  id, name, description, kind, plugin_type, owner_user_id,
  mcp_url, transport, auth_type, config_encrypted,
  oauth_config_encrypted, tools_cache, tools_cached_at,
  tool_risk_overrides, skill_content, skill_version,
  skill_package, builtin_key, listed, recommended, enabled,
  disabled_by_user_id, disabled_at, last_test_status,
  last_test_at, last_test_message, created_at, updated_at,
  deleted_at, created_platform, updated_platform
) VALUES (
  'plg_builtin_excel_chart', 'Excel 批量处理与图表',
  '沙箱批量修改 Excel 数值并生成图表图片与汇总', 'market', 'skill', NULL,
  NULL, NULL, 'none', NULL,
  NULL, NULL, NULL,
  NULL, '# Excel 批量处理与图表

## 适用场景
用户要批量修改 Excel 数值、汇总表格数据或根据表格生成图表时使用。

## 执行步骤
1. 确认用户已上传 xlsx 附件；没有附件时请用户先上传，不假装已看到表格。
2. 从用户说明中确定工作表、分类列、数值列、批量变换（乘/加）与图表类型；不明确时先追问列名，不猜列。
3. 调用本技能脚本在沙箱执行：入参 fileName、sheet、transforms、categoryColumn、valueColumn、chartType、title、outputName。
4. 把脚本汇总与产物下载信息告诉用户：修改后工作簿、图表图片与 summary.json；数字只引用脚本实际输出，不自行估算。
5. 脚本失败时如实说明原因与需要补充的信息，不编造处理结果。
',
  '1.0.0',
  '{"entryScript": "scripts/excel_chart.py", "files": {"scripts/excel_chart.py": "\\"\\"\\"Excel 批量处理与图表脚本，沙箱内运行。\\n\\n入参 input.json 约定：\\n- fileName 输入文件名，缺省取 inputs 目录第一个 xlsx；\\n- sheet 工作表名，缺省第一个工作表；\\n- transforms 批量变换列表，每项 column 列名、\\n  operation multiply/add、value 数值；\\n- categoryColumn 分类列名、valueColumn 数值列名；\\n- chartType 图表类型 bar/line/pie，缺省 bar；\\n- title 图表标题，outputName 输出工作簿名。\\n产物：修改后工作簿、chart.png 图表、summary.json 汇总。\\n\\"\\"\\"\\n\\n# json：入参与汇总读写\\nimport json\\n# sys：脚本参数 argv[1] 入参文件、argv[2] 产物目录\\nimport sys\\n# pathlib.Path：输入输出路径拼装\\nfrom pathlib import Path\\n\\n# matplotlib 无头后端，沙箱环境已设 Agg 这里再固定\\nimport matplotlib\\n\\nmatplotlib.use(\\"Agg\\")\\n# pyplot：图表绘制\\nimport matplotlib.pyplot as plt\\n# openpyxl：Excel 读写\\nfrom openpyxl import load_workbook\\n\\n# 入参文件与产物目录\\ninput_path = Path(sys.argv[1])\\noutput_dir = Path(sys.argv[2])\\n# 读取入参\\nparams = json.loads(input_path.read_text(encoding=\\"utf-8\\"))\\n# 输入目录由沙箱注入\\ninputs_dir = Path(params.get(\\"_inputsDir\\") or \\".\\")\\n# 定位输入工作簿：指定文件名优先，否则第一个 xlsx\\nfile_name = params.get(\\"fileName\\")\\nif file_name:\\n    source = inputs_dir / Path(str(file_name)).name\\nelse:\\n    candidates = sorted(inputs_dir.glob(\\"*.xlsx\\"))\\n    if not candidates:\\n        raise SystemExit(\\"inputs 目录没有 xlsx 文件，请先上传 Excel 附件\\")\\n    source = candidates[0]\\n# 打开工作簿\\nworkbook = load_workbook(source)\\n# 定位工作表\\nsheet_name = params.get(\\"sheet\\")\\nsheet = workbook[sheet_name] if sheet_name else workbook.active\\n# 表头行列名到列号映射\\nheaders = {}\\nfor cell in sheet[1]:\\n    if cell.value is not None:\\n        headers[str(cell.value).strip()] = cell.column\\n# 批量变换数值列\\nchanged = 0\\nfor transform in params.get(\\"transforms\\") or []:\\n    column = headers.get(str(transform.get(\\"column\\") or \\"\\"))\\n    if column is None:\\n        continue\\n    operation = transform.get(\\"operation\\")\\n    value = float(transform.get(\\"value\\") or 0)\\n    for row in range(2, sheet.max_row + 1):\\n        cell = sheet.cell(row=row, column=column)\\n        if isinstance(cell.value, (int, float)):\\n            if operation == \\"multiply\\":\\n                cell.value = cell.value * value\\n                changed += 1\\n            elif operation == \\"add\\":\\n                cell.value = cell.value + value\\n                changed += 1\\n# 保存修改后工作簿\\noutput_name = Path(str(params.get(\\"outputName\\") or \\"result.xlsx\\")).name\\nworkbook.save(output_dir / output_name)\\n# 生成图表：分类列与数值列齐全才画\\ncategories = []\\nvalues = []\\ncategory_column = headers.get(str(params.get(\\"categoryColumn\\") or \\"\\"))\\nvalue_column = headers.get(str(params.get(\\"valueColumn\\") or \\"\\"))\\nif category_column and value_column:\\n    for row in range(2, sheet.max_row + 1):\\n        category = sheet.cell(row=row, column=category_column).value\\n        value = sheet.cell(row=row, column=value_column).value\\n        if category is not None and isinstance(value, (int, float)):\\n            categories.append(str(category))\\n            values.append(float(value))\\nchart_path = None\\nif categories and values:\\n    chart_type = str(params.get(\\"chartType\\") or \\"bar\\")\\n    plt.figure(figsize=(10, 6))\\n    if chart_type == \\"line\\":\\n        plt.plot(categories, values, marker=\\"o\\")\\n    elif chart_type == \\"pie\\":\\n        plt.pie(values, labels=categories, autopct=\\"%1.1f%%\\")\\n    else:\\n        plt.bar(categories, values)\\n    plt.title(str(params.get(\\"title\\") or \\"数据图表\\"))\\n    if chart_type != \\"pie\\":\\n        plt.xticks(rotation=30, ha=\\"right\\")\\n    plt.tight_layout()\\n    chart_path = output_dir / \\"chart.png\\"\\n    plt.savefig(chart_path, dpi=150)\\n    plt.close()\\n# 汇总结果\\nsummary = {\\n    \\"sourceFile\\": source.name,\\n    \\"sheet\\": sheet.title,\\n    \\"rows\\": sheet.max_row - 1,\\n    \\"changedCells\\": changed,\\n    \\"outputFile\\": output_name,\\n    \\"chartFile\\": chart_path.name if chart_path else None,\\n    \\"categories\\": categories,\\n    \\"values\\": values,\\n}\\n(output_dir / \\"summary.json\\").write_text(\\n    json.dumps(summary, ensure_ascii=False, indent=2), encoding=\\"utf-8\\"\\n)\\nprint(json.dumps(summary, ensure_ascii=False))\\n"}, "allowNetwork": false, "triggerExamples": ["把这个 Excel 的金额列批量乘以汇率并画柱状图", "根据上传的表格生成图表", "Batch update this spreadsheet and make a chart"], "inputSchema": {"type": "object", "properties": {"fileName": {"type": "string"}, "sheet": {"type": "string"}, "categoryColumn": {"type": "string"}, "valueColumn": {"type": "string"}, "chartType": {"type": "string", "enum": ["bar", "line", "pie"]}, "title": {"type": "string"}, "outputName": {"type": "string"}, "transforms": {"type": "array"}}}}', 'excel_chart', 1, 1, 1,
  NULL, NULL, 'untested',
  NULL, NULL, UTC_TIMESTAMP(3), UTC_TIMESTAMP(3),
  NULL, 'desktop', 'desktop'
);


-- 五、执行后验证查询（人工核对，不改数据）
SELECT COUNT(*) AS plugin_new_columns
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'plugins'
  AND COLUMN_NAME IN (
    'plugin_type','listed','auth_type','oauth_config_encrypted',
    'tools_cache','tools_cached_at','tool_risk_overrides',
    'skill_content','skill_version','skill_package',
    'builtin_key','last_test_message'
  );
SELECT COUNT(*) AS user_plugin_new_columns
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user_plugins'
  AND COLUMN_NAME IN (
    'oauth_tokens_encrypted','oauth_status','installed_version'
  );
SELECT TABLE_NAME FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN (
    'plugin_tool_calls','plugin_skill_runs',
    'plugin_artifacts','plugin_oauth_states'
  );
SELECT id, name, plugin_type, listed, skill_version
FROM plugins WHERE builtin_key IS NOT NULL;

-- 回滚说明（人工执行，不自动跑）：
-- 1. 先停插件相关流量并备份四张新表与 plugins、
--    user_plugins 新增列数据，密钥令牌密文删除不可恢复。
-- 2. DROP TABLE plugin_oauth_states、plugin_artifacts、
--    plugin_skill_runs、plugin_tool_calls。
-- 3. ALTER TABLE user_plugins DROP COLUMN
--    installed_version、oauth_status、oauth_tokens_encrypted。
-- 4. ALTER TABLE plugins DROP COLUMN last_test_message、
--    builtin_key、skill_package、skill_version、
--    skill_content、tool_risk_overrides、tools_cached_at、
--    tools_cache、oauth_config_encrypted、auth_type、
--    listed、plugin_type，并删 idx_plugin_market、
--    idx_plugin_builtin 索引；内置技能行随列删除清理
--    或先 DELETE WHERE builtin_key IS NOT NULL。
-- 5. 回滚后插件后端不可用，须同步回退 server 代码。
